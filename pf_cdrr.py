"""PF-CDRR v3: PathFinder-Guided Engine-Grounded Routing with Conflict-Directed Rip-Up.

100% standalone PCB router (zero FreeRouting / KRT dependency) operating natively
on KiCad 9.0.8 via KiCadEngine + our clean-room C++17 2.5D PathFinder kernel
(pf_core.cpp v3):

  Stage 1 (Global Planning, ~0.2-1.5s in C++):
      Multi-layer Negotiated-Congestion PathFinder produces globally de-congested
      multi-layer guide corridors and bottleneck-first + wide-net-boosted net ordering.
  Stage 2 (Fast Pass-1 Native KiCad PNS Realization):
      Executes Stage 1 guides natively in KiCad's gridless Push-and-Shove engine
      with O(new) incremental copper rasterization, Mode-0 fast straight probing,
      per-net wide-track/via inflation, and track-only fine-pitch pad escape.
  Stage 3 (Closed-Loop Conflict-Directed Rip-Up, Localized Re-Solve & Multi-Restart):
      Deferred-DRC conflict-directed rip-up (5x-10x faster candidate filtering),
      wide-net & pad-escape blocker discovery, localized multi-net PathFinder
      tangle re-solve, and closed-loop history-preserving global restarts when
      stalled early with time remaining.
  Stage 4 (Cleanup, Dangling Pad-Graze Repair, Line Opt & Via Polish):
      Checkpoint-guarded KiCad track cleanup, multi-pass dangling-stub / full-net
      re-route repair, PNS line optimization, and targeted high-via net trimming.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent
PCBWORLD_ROOT = ROOT / "vendor" / "PCBWorld"
PF_CORE_DIR = ROOT / "pf_core"
for p in (str(ROOT), str(PF_CORE_DIR), str(PCBWORLD_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import pf_core  # noqa: E402
from pcb_world.engine.kicad_engine import CLEANUP_FINALIZE, KiCadEngine  # noqa: E402

import cdrr_solver as cs  # noqa: E402


class CopperSyncer:
    """Tracks live KiCad copper rasterized into the C++ GridRouter with O(new) incremental updates."""

    def __init__(self, grid: pf_core.GridRouter, clearance_scale: float = 0.72):
        self.grid = grid
        self.clearance_scale = clearance_scale
        self._track_uuids: set[str] = set()
        self._via_uuids: set[str] = set()
        self._need_full = True

    def invalidate(self) -> None:
        """Force a full re-rasterization on the next sync (call after deletes/restores)."""
        self._need_full = True

    def sync_full(self, engine: KiCadEngine) -> tuple[list, list]:
        tracks = engine.get_tracks()
        vias = engine.get_vias()
        t_recs = []
        b2h = engine.layer_map.board_to_human
        t_uuids: set[str] = set()
        for t in tracks:
            t_uuids.add(t.uuid)
            if t.layer < 0:
                continue
            try:
                hl = b2h(t.layer)
            except KeyError:
                continue
            if hl is not None:
                t_recs.append((t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, t.width_mm, int(hl), int(t.net_code)))
        v_recs = [(v.x_mm, v.y_mm, v.diameter_mm, int(v.net_code)) for v in vias]
        self.grid.set_committed_copper(t_recs, v_recs, clearance_scale=self.clearance_scale)
        self._track_uuids = t_uuids
        self._via_uuids = {v.uuid for v in vias}
        self._need_full = False
        return tracks, vias

    def sync_incremental(self, engine: KiCadEngine) -> tuple[list, list]:
        if self._need_full:
            return self.sync_full(engine)
        tracks = engine.get_tracks()
        vias = engine.get_vias()
        if len(tracks) < len(self._track_uuids) or len(vias) < len(self._via_uuids):
            return self.sync_full(engine)
        new_t = []
        b2h = engine.layer_map.board_to_human
        for t in tracks:
            if t.uuid in self._track_uuids:
                continue
            self._track_uuids.add(t.uuid)
            if t.layer < 0:
                continue
            try:
                hl = b2h(t.layer)
            except KeyError:
                continue
            if hl is not None:
                new_t.append((t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, t.width_mm, int(hl), int(t.net_code)))
        new_v = []
        for v in vias:
            if v.uuid in self._via_uuids:
                continue
            self._via_uuids.add(v.uuid)
            new_v.append((v.x_mm, v.y_mm, v.diameter_mm, int(v.net_code)))
        if new_t or new_v:
            self.grid.add_committed_copper(new_t, new_v, clearance_scale=self.clearance_scale)
        return tracks, vias


def _make_cpp_grid(engine: KiCadEngine, cache: cs.BoardGeometryCache) -> pf_core.GridRouter:
    """Create a whole-board C++ GridRouter populated with all static pads."""
    bb = cache.bbox
    pad_m = 2.0
    x0 = bb.x_mm - pad_m
    y0 = bb.y_mm - pad_m
    w = max(bb.width_mm + 2.0 * pad_m, 4.0)
    h = max(bb.height_mm + 2.0 * pad_m, 4.0)
    # Adaptive step: ~0.16-0.40mm; use finer 360-cell cap on dense >=4L BGA boards
    max_cells = 360.0 if (cache.n_layers >= 4 and len(cache.pads) >= 350) else 260.0
    step = max(0.15, min(0.40, max(w, h) / max_cells))
    grid = pf_core.GridRouter(
        x0, y0, w, h,
        cache.n_layers, step,
        cache.default_clearance, cache.default_width, cache.default_via_dia,
    )
    pad_tuples = []
    for p in cache.pads:
        is_thru = p.pad_type in ("thru_hole", "np_thru_hole") or p.layer < 0
        if is_thru:
            hl = 0
        else:
            try:
                hl = engine.layer_map.board_to_human(p.layer) or 0
            except KeyError:
                hl = 0
                is_thru = True
        pad_tuples.append((p.x_mm, p.y_mm, p.width_mm, p.height_mm, int(p.net_code), int(hl), is_thru))
    pad_tuples += _keepout_strips(engine, cache, x0, y0, step)
    grid.set_pads(pad_tuples, pad_halo_scale=0.40)
    return grid


def _keepout_strips(engine, cache, x0: float, y0: float, step: float) -> list[tuple]:
    """Rule areas that forbid tracks, as blocked strips on the planning grid, one per row and span."""
    strips, halo = [], cache.default_clearance * 0.40
    for area in cache.keepouts:
        if not area.keepout_tracks or len(area.pts) < 3:
            continue
        try:
            layer = engine.layer_map.board_to_human(area.layer) or 0
        except KeyError:
            continue
        edges = list(zip(area.pts, [*area.pts[1:], area.pts[0]]))
        low, high = min(p[1] for p in area.pts), max(p[1] for p in area.pts)
        row = y0 + (math.floor((low - y0) / step) + 0.5) * step
        while row < high:
            cuts = sorted(a[0] + (row - a[1]) * (b[0] - a[0]) / (b[1] - a[1])
                          for a, b in edges if (a[1] <= row) != (b[1] <= row))
            for left, right in zip(cuts[::2], cuts[1::2]):
                width = (right - left - 2 * halo) / 0.9
                if width > 0:
                    strips.append(((left + right) / 2, row, width, step * 0.2, 0, int(layer), False))
            row += step
    return strips


def _net_params(
    cache: cs.BoardGeometryCache,
    grid: pf_core.GridRouter,
    net_code: int,
    memo: dict[int, tuple[float, float, float, int, int]],
) -> tuple[float, float, float, int, int]:
    """Return (clearance, track_width, via_dia, extra_track_r, extra_via_r) for `net_code`."""
    res = memo.get(net_code)
    if res is not None:
        return res
    cl, tw, vd = cache.net_clearance_width_via(net_code)
    extra_tw_mm = max(0.0, tw - cache.default_width) * 0.5 + max(0.0, cl - cache.default_clearance)
    extra_vd_mm = max(0.0, vd - cache.default_via_dia) * 0.5 + max(0.0, cl - cache.default_clearance)
    extra_track_r = min(2, int(round(extra_tw_mm / grid.step))) if extra_tw_mm > 0.08 else 0
    extra_via_r = min(4, int(round(extra_vd_mm / grid.step))) if extra_vd_mm > 0.08 else 0
    res = (cl, tw, vd, extra_track_r, extra_via_r)
    memo[net_code] = res
    return res


def _endpoint_clear_mm(
    cache: cs.BoardGeometryCache,
    net_code: int,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
) -> float:
    """Compute endpoint pad-clearing radius from actual pad geometry."""
    clear = 0.55
    for p in cache.pads_by_net.get(net_code, ()):
        if math.hypot(p.x_mm - x1, p.y_mm - y1) <= 0.35 or math.hypot(p.x_mm - x2, p.y_mm - y2) <= 0.35:
            clear = max(clear, max(p.width_mm, p.height_mm) * 0.5 + 0.15)
    return min(clear, 2.0)


def _pad_escape_dirs(
    cache: cs.BoardGeometryCache,
    net_code: int,
    px: float,
    py: float,
    tx: float,
    ty: float,
) -> list[tuple[float, float]]:
    """Order 8 cardinal/diagonal escape directions, preferring pad long-axis outward + target."""
    dirs = [
        (1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0),
        (0.7071, 0.7071), (0.7071, -0.7071), (-0.7071, 0.7071), (-0.7071, -0.7071),
    ]
    ux, uy = tx - px, ty - py
    norm = math.hypot(ux, uy) + 1e-9
    ux, uy = ux / norm, uy / norm

    # Check if this is an elongated fine-pitch SMD pad (e.g., TQFP/QFN pin)
    axis_bonus = (0.0, 0.0)
    for p in cache.pads_by_net.get(net_code, ()):
        if math.hypot(p.x_mm - px, p.y_mm - py) <= 0.25:
            if p.width_mm > p.height_mm * 1.4:
                axis_bonus = (1.0, 0.0)
            elif p.height_mm > p.width_mm * 1.4:
                axis_bonus = (0.0, 1.0)
            break

    def score(d: tuple[float, float]) -> float:
        dot_t = d[0] * ux + d[1] * uy
        dot_a = abs(d[0] * axis_bonus[0] + d[1] * axis_bonus[1])
        return -(dot_t + 0.65 * dot_a)

    return sorted(dirs, key=score)


def _try_waypoints_fast(
    engine: KiCadEngine,
    net_code: int,
    waypoints: list[tuple[float, float, int]],
    via_dia: float,
    *,
    u_before: int,
    modes: tuple[int, ...] = (2, 1),
    verify_drc: bool = False,
    baseline_non_unconn: int = 0,
    grid: pf_core.GridRouter | None = None,
    allow_finish_fallback: bool = False,
) -> bool:
    """Execute waypoints in KiCad PNS; fast mode checks connectivity only (no per-edge DRC)."""
    if len(waypoints) < 2:
        return False
    cp = engine.checkpoint()
    try:
        for mode in modes:
            engine.restore_incremental(cp)
            if cs._execute_waypoints_pns(
                engine, net_code, waypoints, mode, via_dia,
                allow_finish_fallback=allow_finish_fallback,
            ):
                engine.build_connectivity()
                if engine.get_unrouted_count() < u_before:
                    if not verify_drc:
                        return True
                    m = cs.measure(engine, incremental=True)
                    if m["non_unconnected_errors"] <= baseline_non_unconn:
                        return True
        # Closed-loop failure feedback: record mild congestion where guided waypoints stalled
        if grid is not None and len(waypoints) >= 3:
            mid = waypoints[len(waypoints) // 2]
            grid.add_failure_penalty(mid[0], mid[1], int(mid[2]), radius_mm=1.2, amount=3.0)
        engine.restore_incremental(cp)
        return False
    finally:
        engine.release_checkpoint(cp)


def _try_direct_fast(
    engine: KiCadEngine,
    c1: list[tuple[float, float, int]],
    c2: list[tuple[float, float, int]],
    *,
    u_before: int,
    verify_drc: bool = False,
    baseline_non_unconn: int = 0,
    max_pairs: int = 3,
) -> bool:
    """Fast single-layer direct PNS check (Walkaround/Shove only; no slow finish() in Stage 2)."""
    k_pairs = max_pairs if verify_drc else min(max_pairs, 2)
    pairs = cs._closest_cluster_pairs(c1, c2, k=k_pairs)
    if not pairs:
        return False
    track_count = engine.get_track_count()
    cp = engine.checkpoint()
    try:
        for idx, (_, p1, p2) in enumerate(pairs):
            dist = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
            if p1[2] == p2[2]:
                if dist > 15.0 and track_count > 35:
                    continue
                if verify_drc:
                    attempts = (
                        (2, p1[0], p1[1], p1[2], p2[0], p2[1]),
                        (2, p2[0], p2[1], p2[2], p1[0], p1[1]),
                        (1, p1[0], p1[1], p1[2], p2[0], p2[1]),
                    ) if idx == 0 else (
                        (2, p1[0], p1[1], p1[2], p2[0], p2[1]),
                    )
                else:
                    attempts = (
                        (2, p1[0], p1[1], p1[2], p2[0], p2[1]),
                        (1, p1[0], p1[1], p1[2], p2[0], p2[1]),
                    ) if idx == 0 else (
                        (2, p1[0], p1[1], p1[2], p2[0], p2[1]),
                    )
                for mode, sx, sy, sl, dx, dy in attempts:
                    engine.restore_incremental(cp)
                    cs._ensure_idle(engine)
                    engine.set_routing_mode(mode)
                    if not engine.start_route(sx, sy, sl):
                        continue
                    if not engine.fix_route(
                        dx, dy, force_finish=True, reject_if_stuck=True,
                        expected_layer=sl, arrive_tol_mm=0.35,
                    ):
                        cs._ensure_idle(engine)
                        continue
                    cs._ensure_idle(engine)
                    engine.build_connectivity()
                    if engine.get_unrouted_count() < u_before:
                        if not verify_drc:
                            return True
                        m = cs.measure(engine, incremental=True)
                        if m["non_unconnected_errors"] <= baseline_non_unconn:
                            return True
            if verify_drc and idx == 0 and dist <= 10.0:
                for sx, sy, sl in (p1, p2):
                    engine.restore_incremental(cp)
                    cs._ensure_idle(engine)
                    engine.set_routing_mode(2)
                    if not engine.start_route(sx, sy, sl):
                        continue
                    if not engine.finish(max_attempts=2):
                        cs._ensure_idle(engine)
                        continue
                    cs._ensure_idle(engine)
                    engine.build_connectivity()
                    if engine.get_unrouted_count() < u_before:
                        m = cs.measure(engine, incremental=True)
                        if m["non_unconnected_errors"] <= baseline_non_unconn:
                            return True
        engine.restore_incremental(cp)
        return False
    finally:
        engine.release_checkpoint(cp)


def _try_pad_escape_fanout(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    grid: pf_core.GridRouter,
    edge,
    c1: list[tuple[float, float, int]],
    c2: list[tuple[float, float, int]],
    *,
    net_memo: dict[int, tuple[float, float, float, int, int]],
    u_before: int,
    verify_drc: bool,
    baseline_non_unconn: int,
    fast: bool = False,
) -> bool:
    """Two-phase escape for trapped fine-pitch SMD pads (cluster size <= 2):
      Phase A: Pull a TRACK-ONLY escape stub on the pad's own layer (no via inside IC pin row!),
               then run C++ cluster A* from the stub tip (can stay on-layer or via out in open space).
      Phase B: Fallback stub + immediate breakout via to an open layer.
    """
    _, _, vd, extra_tr, extra_vr = _net_params(cache, grid, edge.net_code, net_memo)
    via_tol = max(vd * 0.75, 0.55)
    sides = []
    if len(c1) <= 2:
        sides.append((c1[0], c2))
    if len(c2) <= 2:
        sides.append((c2[0], c1))
    if not sides:
        return False

    cp = engine.checkpoint()
    try:
        # ---- Phase A: Track-only escape stub (crucial for 0.4-0.5mm pitch QFP/QFN pins!) ----
        stub_radii = (1.8,) if fast else (1.1, 2.1, 3.3)
        n_dirs_a = 4 if fast else 6
        allow_pe_opts = (False,) if fast else (False, True)
        for (px, py, pl), target_cluster in sides:
            tx = sum(p[0] for p in target_cluster[:8]) / max(len(target_cluster[:8]), 1)
            ty = sum(p[1] for p in target_cluster[:8]) / max(len(target_cluster[:8]), 1)
            sorted_dirs = _pad_escape_dirs(cache, edge.net_code, px, py, tx, ty)

            for rad in stub_radii:
                for dx, dy in sorted_dirs[:n_dirs_a]:
                    ex, ey = px + dx * rad, py + dy * rad
                    engine.restore_incremental(cp)
                    cs._ensure_idle(engine)
                    engine.set_routing_mode(2)
                    if not engine.start_route(px, py, pl):
                        continue
                    prev_t = {t.uuid for t in engine.get_tracks() if t.net_code == edge.net_code}
                    ok_s = engine.fix_route(
                        ex, ey, force_finish=True, reject_if_stuck=True,
                        expected_layer=pl, arrive_tol_mm=max(0.45, rad * 0.35),
                    )
                    cs._ensure_idle(engine)
                    if not ok_s:
                        continue
                    # Did the stub alone already connect?
                    engine.build_connectivity()
                    if engine.get_unrouted_count() < u_before:
                        if not verify_drc:
                            return True
                        m = cs.measure(engine, incremental=True)
                        if m["non_unconnected_errors"] <= baseline_non_unconn:
                            return True
                    # Find actual tip of newly placed escape segment(s) farthest from (px, py)
                    new_t = [t for t in engine.get_tracks() if t.net_code == edge.net_code and t.uuid not in prev_t]
                    if not new_t:
                        continue
                    best_tip = None
                    best_d = 0.35
                    for t in new_t:
                        for ax, ay in ((t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm)):
                            d = math.hypot(ax - px, ay - py)
                            if d > best_d:
                                best_d = d
                                best_tip = (ax, ay, pl)
                    if best_tip is None:
                        continue
                    # Route from the escaped stub tip using C++ cluster A*
                    for allow_pe in allow_pe_opts:
                        ares = grid.route_cluster_astar(
                            int(edge.net_code), [best_tip], target_cluster,
                            allow_soft=False, via_cost=10.0,
                            extra_track_r=extra_tr, extra_via_r=extra_vr,
                            endpoint_clear_mm=0.90 if not allow_pe else 1.20,
                            allow_pad_escape=allow_pe,
                        )
                        if not ares.found:
                            continue
                        if cs._execute_waypoints_pns(engine, edge.net_code, ares.waypoints, 2, vd) or \
                           cs._execute_waypoints_pns(engine, edge.net_code, ares.waypoints, 1, vd):
                            engine.build_connectivity()
                            if engine.get_unrouted_count() < u_before:
                                if not verify_drc:
                                    return True
                                m = cs.measure(engine, incremental=True)
                                if m["non_unconnected_errors"] <= baseline_non_unconn:
                                    return True
                        break

        # ---- Phase B: Breakout stub + immediate via to another layer ----
        if cache.n_layers < 2:
            engine.restore_incremental(cp)
            return False
        via_radii = (1.2,) if fast else (1.0, 1.8, 2.8)
        n_dirs_b = 3 if fast else 6
        for (px, py, pl), target_cluster in sides:
            tx = sum(p[0] for p in target_cluster[:8]) / max(len(target_cluster[:8]), 1)
            ty = sum(p[1] for p in target_cluster[:8]) / max(len(target_cluster[:8]), 1)
            sorted_dirs = _pad_escape_dirs(cache, edge.net_code, px, py, tx, ty)

            for rad in via_radii:
                for dx, dy in sorted_dirs[:n_dirs_b]:
                    vx, vy = px + dx * rad, py + dy * rad
                    if engine.pad_block_reason(vx, vy, item_radius_mm=vd * 0.5, for_via=True):
                        continue
                    engine.restore_incremental(cp)
                    cs._ensure_idle(engine)
                    engine.set_routing_mode(2)
                    if not engine.start_route(px, py, pl):
                        continue
                    prev_v = {v.uuid for v in engine.get_vias() if v.net_code == edge.net_code}
                    v_before = engine.get_via_count()
                    engine.set_via_placement(True)
                    ok_v = engine.fix_route(
                        vx, vy, force_finish=True, reject_if_stuck=True,
                        arrive_tol_mm=via_tol, require_via=True,
                    )
                    if engine.is_routing():
                        engine.set_via_placement(False)
                        engine.cancel_route()
                    if not (ok_v and engine.get_via_count() > v_before):
                        continue
                    new_v = [v for v in engine.get_vias() if v.net_code == edge.net_code and v.uuid not in prev_v]
                    if not new_v:
                        continue
                    ax, ay = new_v[-1].x_mm, new_v[-1].y_mm
                    src_from_via = [(ax, ay, l) for l in range(1, cache.n_layers + 1) if l != pl]
                    ares = grid.route_cluster_astar(
                        int(edge.net_code), src_from_via, target_cluster,
                        allow_soft=False, via_cost=10.0,
                        extra_track_r=extra_tr, extra_via_r=extra_vr,
                        endpoint_clear_mm=0.90,
                    )
                    if not ares.found:
                        continue
                    if cs._execute_waypoints_pns(engine, edge.net_code, ares.waypoints, 2, vd) or \
                       cs._execute_waypoints_pns(engine, edge.net_code, ares.waypoints, 1, vd):
                        engine.build_connectivity()
                        if engine.get_unrouted_count() < u_before:
                            if not verify_drc:
                                return True
                            m = cs.measure(engine, incremental=True)
                            if m["non_unconnected_errors"] <= baseline_non_unconn:
                                return True
        engine.restore_incremental(cp)
        return False
    finally:
        engine.release_checkpoint(cp)


def _connect_edge_cpp(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer: CopperSyncer,
    edge,
    *,
    net_memo: dict[int, tuple[float, float, float, int, int]],
    guided_wps: list[tuple[float, float, int]] | None = None,
    sync_grid: bool = True,
    verify_drc: bool = False,
    baseline_non_unconn: int = 0,
    try_fanout: bool = False,
    u_before_hint: int | None = None,
    max_expansions: int = 45000,
) -> tuple[bool, list, list]:
    """Connect one ratsnest edge using:
      1. Optional Stage-1 PathFinder waypoints
      2. Fast direct cluster PNS
      3. C++ multi-source cluster 2.5D A* (per-net inflation + pad-escape retry) -> KiCad PNS
      4. Optional two-phase fine-pitch pad-escape fanout
    """
    grid = syncer.grid
    if u_before_hint is not None:
        u_before = u_before_hint
    else:
        engine.build_connectivity()
        u_before = engine.get_unrouted_count()
    _, _, vd, extra_tr, extra_vr = _net_params(cache, grid, edge.net_code, net_memo)

    # 1. Pre-computed PathFinder global guide (fastest when valid!)
    if guided_wps and len(guided_wps) >= 2:
        if _try_waypoints_fast(
            engine, edge.net_code, guided_wps, vd,
            u_before=u_before, modes=(2, 1),
            verify_drc=verify_drc, baseline_non_unconn=baseline_non_unconn,
            grid=grid,
        ):
            return True, [], []

    vias = engine.get_vias()
    c1, c2 = cs._get_edge_clusters(engine, cache, edge, vias)

    # 2. Direct single-layer PNS
    if _try_direct_fast(
        engine, c1, c2, u_before=u_before,
        verify_drc=verify_drc, baseline_non_unconn=baseline_non_unconn,
    ):
        return True, c1, c2

    # 3. C++ 2.5D cluster A* (obstacle-free, per-net inflated)
    if sync_grid:
        syncer.sync_incremental(engine)
    ep_clear = _endpoint_clear_mm(cache, edge.net_code, edge.x1_mm, edge.y1_mm, edge.x2_mm, edge.y2_mm)
    any_found = False
    for d_idx, (src_c, dst_c) in enumerate(((c1, c2), (c2, c1))):
        for v_idx, via_c in enumerate((14.0, 4.0)):
            ares = grid.route_cluster_astar(
                int(edge.net_code), src_c, dst_c,
                allow_soft=False, via_cost=via_c, history_weight=1.0,
                max_expansions=max_expansions,
                extra_track_r=extra_tr, extra_via_r=extra_vr,
                endpoint_clear_mm=ep_clear, allow_pad_escape=False,
            )
            if not ares.found:
                break
            any_found = True
            use_modes = (2, 1) if (verify_drc or (d_idx == 0 and v_idx == 0)) else (2,)
            if _try_waypoints_fast(
                engine, edge.net_code, ares.waypoints, vd,
                u_before=u_before, modes=use_modes,
                verify_drc=verify_drc, baseline_non_unconn=baseline_non_unconn,
                grid=grid,
                allow_finish_fallback=verify_drc,
            ):
                return True, c1, c2
            if via_c == 14.0 and len({w[2] for w in ares.waypoints}) > 1:
                break

    # 3b. Fine-pitch SMD pad-wall escape retry (lets A* softly step through fused pad cells;
    # KiCad PNS still enforces 100% exact DRC geometry!)
    if not any_found:
        for (src_c, dst_c) in ((c1, c2), (c2, c1)):
            ares = grid.route_cluster_astar(
                int(edge.net_code), src_c, dst_c,
                allow_soft=False, via_cost=8.0, history_weight=1.0,
                extra_track_r=0, extra_via_r=extra_vr,
                endpoint_clear_mm=max(ep_clear, 1.15), allow_pad_escape=True,
            )
            if ares.found and _try_waypoints_fast(
                engine, edge.net_code, ares.waypoints, vd,
                u_before=u_before, modes=(2, 1),
                verify_drc=verify_drc, baseline_non_unconn=baseline_non_unconn,
                grid=grid,
            ):
                return True, c1, c2

    # 4. Two-phase fine-pitch pad-escape fanout
    if try_fanout:
        if _try_pad_escape_fanout(
            engine, cache, grid, edge, c1, c2,
            net_memo=net_memo,
            u_before=u_before, verify_drc=verify_drc,
            baseline_non_unconn=baseline_non_unconn,
            fast=not verify_drc,
        ):
            return True, c1, c2

    # 5. DRC-verified wide-net neck-down fallback (Stage 3 only: when a wide power netclass
    # like 1.125mm track / 3.0mm via physically cannot fit a tight SMD pad corridor at full width)
    if verify_drc:
        _, tw, vd_net, _, _ = _net_params(cache, grid, edge.net_code, net_memo)
        min_w = max(cache.default_width, float(getattr(cache.rules, "min_track_width_mm", 0.15) or 0.15))
        min_vd = max(cache.default_via_dia, float(getattr(cache.rules, "min_via_diameter_mm", 0.5) or 0.5))
        min_drill = max(
            float(getattr(cache.rules, "min_through_hole_diameter_mm", 0.3) or 0.3),
            float(getattr(cache.rules.default_netclass, "via_drill_mm", 0.3) or 0.3),
        )
        if tw > min_w * 1.25 or vd_net > min_vd * 1.25:
            neck_w = min_w
            neck_vd = min_vd
            neck_drill = min(min_drill, max(neck_vd - 0.15, 0.2))
            cp_n = engine.checkpoint()
            try:
                for (src_c, dst_c) in ((c1, c2), (c2, c1)):
                    ares = grid.route_cluster_astar(
                        int(edge.net_code), src_c, dst_c,
                        allow_soft=False, via_cost=10.0, history_weight=1.0,
                        extra_track_r=0, extra_via_r=0,
                        endpoint_clear_mm=max(ep_clear, 0.90), allow_pad_escape=True,
                    )
                    if not ares.found:
                        continue
                    for mode in (2, 1):
                        engine.restore_incremental(cp_n)
                        if cs._execute_waypoints_pns(
                            engine, edge.net_code, ares.waypoints, mode, neck_vd,
                            override_width=neck_w, override_via_dia=neck_vd, override_via_drill=neck_drill,
                        ):
                            engine.build_connectivity()
                            if engine.get_unrouted_count() < u_before:
                                m = cs.measure(engine, incremental=True)
                                if m["non_unconnected_errors"] <= baseline_non_unconn:
                                    return True, c1, c2
                engine.restore_incremental(cp_n)
            finally:
                engine.release_checkpoint(cp_n)

    return False, c1, c2


def _route_all_edges_of_net_cpp(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer: CopperSyncer,
    net_code: int,
    *,
    net_memo: dict[int, tuple[float, float, float, int, int]],
    verify_drc: bool = False,
    baseline_non_unconn: int = 0,
    max_edges: int = 35,
    try_fanout: bool = False,
) -> bool:
    for _ in range(max_edges):
        engine.build_connectivity()
        edges = [e for e in engine.get_ratsnest() if e.net_code == net_code]
        if not edges:
            return True
        edges.sort(key=lambda e: math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm))
        progressed = False
        for e in edges[:6]:
            ok, _, _ = _connect_edge_cpp(
                engine, cache, syncer, e,
                net_memo=net_memo,
                sync_grid=True, verify_drc=verify_drc,
                baseline_non_unconn=baseline_non_unconn,
                try_fanout=try_fanout,
            )
            if ok:
                progressed = True
                break
        if not progressed:
            return False
    engine.build_connectivity()
    return not any(e.net_code == net_code for e in engine.get_ratsnest())


def _conflict_ripup_cpp(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer: CopperSyncer,
    edge,
    c1: list,
    c2: list,
    *,
    net_memo: dict[int, tuple[float, float, float, int, int]],
    baseline_non_unconn: int,
    locked_nets: frozenset[int],
    rip_history: Counter,
    deadline: float,
    max_depth: int = 2,
    depth: int = 0,
    taboo_nets: frozenset[int] = frozenset(),
) -> dict | None:
    """Fast C++-guided Conflict-Directed Rip-Up with deferred DRC & wide-net/pad-escape discovery."""
    if time.monotonic() >= deadline:
        return None
    grid = syncer.grid
    tracks, vias = syncer.sync_full(engine)
    net_counts: dict[int, int] = dict(Counter(t.net_code for t in tracks if t.net_code > 0))
    eff_sizes = {n: cnt + rip_history[n] * 12 for n, cnt in net_counts.items()}
    eff_locked = set(locked_nets | taboo_nets)

    _, tw, vd, extra_tr, extra_vr = _net_params(cache, grid, edge.net_code, net_memo)
    ep_clear = max(
        _endpoint_clear_mm(cache, edge.net_code, edge.x1_mm, edge.y1_mm, edge.x2_mm, edge.y2_mm),
        1.0,
    )

    ares = grid.route_cluster_astar(
        int(edge.net_code), c1, c2,
        allow_soft=True,
        locked_nets=eff_locked,
        net_sizes=eff_sizes,
        via_cost=12.0,
        soft_base_cost=55.0,
        history_weight=1.0,
        extra_track_r=extra_tr,
        extra_via_r=extra_vr,
        endpoint_clear_mm=ep_clear,
        allow_pad_escape=True,
    )
    path_blockers = Counter(ares.blockers)
    conflict_pts = list(ares.conflict_pts)

    # Also collect immediate local proximity blockers around closest pairs
    prox: Counter = Counter()
    prox_rad = max(3.0, tw * 2.0 + vd * 1.2)
    probe_pts = [(edge.x1_mm, edge.y1_mm), (edge.x2_mm, edge.y2_mm)]
    for _, p1, p2 in cs._closest_cluster_pairs(c1, c2, k=3):
        probe_pts.append((p1[0], p1[1]))
        probe_pts.append((p2[0], p2[1]))
    for t in tracks:
        if t.net_code == edge.net_code or t.net_code <= 0 or t.net_code in eff_locked:
            continue
        d = min(cs._dist_point_to_segment(px, py, t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm) for px, py in probe_pts)
        if d <= prox_rad:
            prox[t.net_code] += max(1, int(round((prox_rad - d) * 4)))
    for v in vias:
        if v.net_code == edge.net_code or v.net_code <= 0 or v.net_code in eff_locked:
            continue
        d = min(math.hypot(px - v.x_mm, py - v.y_mm) for px, py in probe_pts)
        if d <= prox_rad:
            prox[v.net_code] += max(1, int(round((prox_rad - d) * 4)))

    min_cut = [n for n, _ in path_blockers.most_common() if n != edge.net_code and n not in eff_locked]
    all_cands = set(min_cut) | {n for n, _ in prox.most_common(12)}
    if not all_cands:
        return None
    ranked = sorted(
        all_cands,
        key=lambda n: (
            0 if n in path_blockers else 1,
            eff_sizes.get(n, 999),
            -path_blockers.get(n, 0),
            -prox.get(n, 0),
        ),
    )

    local_centers = [(x, y) for x, y, _ in conflict_pts[:20]] or [
        (edge.x1_mm, edge.y1_mm), (edge.x2_mm, edge.y2_mm),
    ]
    local_rad = max(4.2, vd * 2.5 + 2.0)

    rip_sets: list[list[int]] = []
    seen_sets: set[frozenset[int]] = set()

    def add_set(s: Iterable[int]) -> None:
        lst = list(dict.fromkeys(s))
        fs = frozenset(lst)
        if lst and fs not in seen_sets and len(lst) <= 4:
            seen_sets.add(fs)
            rip_sets.append(lst)

    for b in ranked[:7]:
        add_set([b])
    if 2 <= len(min_cut) <= 4:
        add_set(min_cut)
    pool = ranked[:5]
    for i in range(len(pool)):
        for j in range(i + 1, len(pool)):
            add_set([pool[i], pool[j]])
            if len(rip_sets) >= 16:
                break
        if len(rip_sets) >= 16:
            break
    if len(ranked) >= 3 and len(rip_sets) < 18:
        add_set(ranked[:3])

    before = cs.measure(engine, incremental=True)
    before_sc = cs.score_tuple(before)
    before_u = before["unrouted_edges"]
    cp_base = engine.checkpoint()
    best_cp = None
    best_sc = before_sc
    best_info = None

    try:
        for rip_list in rip_sets:
            if time.monotonic() >= deadline:
                break
            engine.restore_incremental(cp_base)
            cs._ensure_idle(engine)

            full_rip = [n for n in rip_list if net_counts.get(n, 0) <= 45]
            local_rip = [n for n in rip_list if net_counts.get(n, 0) > 45]
            removed = 0
            if full_rip:
                removed += engine.delete_routing_of_nets(full_rip)
            for ln in local_rip:
                removed += cs._delete_local_copper_of_net(engine, ln, local_centers, radius_mm=local_rad)
            if removed <= 0:
                continue

            syncer.invalidate()
            ok_u, _, _ = _connect_edge_cpp(
                engine, cache, syncer, edge,
                net_memo=net_memo,
                sync_grid=True, verify_drc=False,
                baseline_non_unconn=baseline_non_unconn,
                try_fanout=True,
            )
            if not ok_u:
                continue

            engine.lock_net(edge.net_code, True)
            try:
                orders = [rip_list]
                if len(rip_list) == 2:
                    orders.append([rip_list[1], rip_list[0]])
                cp_u = engine.checkpoint()
                try:
                    for order in orders:
                        if time.monotonic() >= deadline:
                            break
                        engine.restore_incremental(cp_u)
                        syncer.invalidate()
                        all_ok = True
                        for bnet in order:
                            if not _route_all_edges_of_net_cpp(
                                engine, cache, syncer, bnet,
                                net_memo=net_memo,
                                verify_drc=False, baseline_non_unconn=baseline_non_unconn,
                                try_fanout=False,
                            ):
                                if depth + 1 < max_depth and time.monotonic() < deadline:
                                    engine.build_connectivity()
                                    rem = [e for e in engine.get_ratsnest() if e.net_code == bnet]
                                    if rem:
                                        sc1, sc2 = cs._get_edge_clusters(engine, cache, rem[0], engine.get_vias())
                                        sub = _conflict_ripup_cpp(
                                            engine, cache, syncer, rem[0], sc1, sc2,
                                            net_memo=net_memo,
                                            baseline_non_unconn=baseline_non_unconn,
                                            locked_nets=locked_nets,
                                            rip_history=rip_history,
                                            deadline=min(deadline, time.monotonic() + 5.5),
                                            max_depth=max_depth,
                                            depth=depth + 1,
                                            taboo_nets=taboo_nets | {edge.net_code} | set(rip_list),
                                        )
                                        if sub is None:
                                            all_ok = False
                                            break
                                else:
                                    all_ok = False
                                    break

                        # Deferred DRC filter (5x-10x speedup): reject non-improving branches
                        # purely via cheap build_connectivity() before paying cleanup + DRC!
                        engine.build_connectivity()
                        u_cand = engine.get_unrouted_count()
                        if u_cand > before_u or (u_cand == before_u and u_cand > 0):
                            continue

                        touched = [edge.net_code, *order]
                        cs._try_cleanup(engine, net_codes=touched)
                        m_cand = cs.measure(engine, incremental=True)
                        sc = cs.score_tuple(m_cand)
                        if m_cand["non_unconnected_errors"] <= baseline_non_unconn and sc < best_sc:
                            if best_cp is not None:
                                engine.release_checkpoint(best_cp)
                            best_sc = sc
                            best_cp = engine.checkpoint()
                            best_info = {
                                "action": "conflict_ripup_reroute",
                                "target_net": edge.net_code,
                                "target_net_name": cache.net_names.get(edge.net_code, ""),
                                "ripped_nets": list(order),
                                "all_ripped_reconnected": all_ok,
                                "metrics": m_cand,
                            }
                            if cs.is_clean(m_cand) or (all_ok and m_cand["unrouted_edges"] < before_u):
                                for n in order:
                                    rip_history[n] += 1
                                engine.lock_net(edge.net_code, False)
                                engine.release_checkpoint(best_cp)
                                best_cp = engine.checkpoint()
                                engine.restore_incremental(best_cp)
                                syncer.invalidate()
                                return best_info
                finally:
                    engine.release_checkpoint(cp_u)
            finally:
                engine.lock_net(edge.net_code, False)

        if best_cp is not None:
            engine.restore_incremental(best_cp)
            engine.lock_net(edge.net_code, False)
            syncer.invalidate()
            return best_info
        # Feed failure site back into C++ history!
        for cx, cy, cl in conflict_pts[:5]:
            grid.add_failure_penalty(cx, cy, int(cl), radius_mm=1.5, amount=4.0)
        engine.restore_incremental(cp_base)
        syncer.invalidate()
        return None
    finally:
        engine.release_checkpoint(cp_base)
        if best_cp is not None:
            engine.release_checkpoint(best_cp)


def _localized_region_pathfinder_resolve(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer: CopperSyncer,
    blocked_edges: list,
    *,
    net_memo: dict[int, tuple[float, float, float, int, int]],
    baseline_non_unconn: int,
    locked_nets: frozenset[int],
    deadline: float,
) -> dict | None:
    """When single/pair rip-ups stall on a multi-net deadlock, rip the local tangle
    (up to 10 nearby non-locked nets), run C++ PathFinder ONLY on the unrouted nets
    with elevated failure history, and re-realize them in bottleneck-first order."""
    if not blocked_edges or time.monotonic() >= deadline:
        return None
    grid = syncer.grid
    tracks = engine.get_tracks()
    net_counts = Counter(t.net_code for t in tracks if t.net_code > 0)

    e0 = blocked_edges[0]
    cx = 0.5 * (e0.x1_mm + e0.x2_mm)
    cy = 0.5 * (e0.y1_mm + e0.y2_mm)
    rad = max(5.0, min(14.0, math.hypot(e0.x2_mm - e0.x1_mm, e0.y2_mm - e0.y1_mm) * 0.6))

    grid.add_failure_penalty(cx, cy, 0, radius_mm=2.0, amount=6.0)

    near_nets: Counter = Counter()
    for t in tracks:
        if t.net_code <= 0 or t.net_code in locked_nets or net_counts[t.net_code] > 45:
            continue
        d = cs._dist_point_to_segment(cx, cy, t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm)
        if d <= rad:
            near_nets[t.net_code] += 1
    tangle_nets = [n for n, _ in near_nets.most_common(10)]
    if len(tangle_nets) < 2:
        return None

    before = cs.measure(engine, incremental=True)
    before_sc = cs.score_tuple(before)
    cp = engine.checkpoint()
    try:
        engine.delete_routing_of_nets(tangle_nets)
        engine.build_connectivity()
        sub_edges = list(engine.get_ratsnest())
        if not sub_edges:
            engine.restore_incremental(cp)
            syncer.invalidate()
            return None

        vias = engine.get_vias()
        pf_in = [
            (
                int(e.net_code), e.x1_mm, e.y1_mm,
                cache.valid_human_layers(e.net_code, e.x1_mm, e.y1_mm, e.layer1, vias),
                e.x2_mm, e.y2_mm,
                cache.valid_human_layers(e.net_code, e.x2_mm, e.y2_mm, e.layer2, vias),
            )
            for e in sub_edges
        ]
        pf_res = grid.run_pathfinder(pf_in, max_iters=16, via_cost=12.0)

        priority_nets = list(dict.fromkeys([e.net_code for e in blocked_edges] + list(pf_res.net_order)))
        syncer.sync_full(engine)
        for nc in priority_nets:
            if time.monotonic() >= deadline:
                break
            _route_all_edges_of_net_cpp(
                engine, cache, syncer, nc,
                net_memo=net_memo,
                verify_drc=False, baseline_non_unconn=baseline_non_unconn,
                try_fanout=True,
            )

        # Quick connectivity gate before cleanup+DRC
        engine.build_connectivity()
        if engine.get_unrouted_count() > before["unrouted_edges"]:
            engine.restore_incremental(cp)
            syncer.invalidate()
            return None

        cs._try_cleanup(engine)
        after = cs.measure(engine, incremental=True)
        if (
            after["non_unconnected_errors"] <= baseline_non_unconn
            and cs.score_tuple(after) < before_sc
        ):
            syncer.invalidate()
            return {
                "action": "localized_region_pathfinder_resolve",
                "tangle_nets": tangle_nets,
                "pf_iters": pf_res.iters_run,
                "pf_overused": [pf_res.initial_overused, pf_res.final_overused],
                "metrics": after,
            }
        engine.restore_incremental(cp)
        syncer.invalidate()
        return None
    finally:
        engine.release_checkpoint(cp)


def _polish_vias(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer: CopperSyncer,
    net_memo: dict[int, tuple[float, float, float, int, int]],
    locked_nets: frozenset[int],
    deadline: float,
    max_nets: int = 5,
) -> int:
    """After Clean Pass, try re-routing the top highest-via nets one by one to trim via count."""
    vias_by_net = Counter(v.net_code for v in engine.get_vias() if v.net_code > 0 and v.net_code not in locked_nets)
    trimmed = 0
    for nc, vc in vias_by_net.most_common(max_nets):
        if vc < 2 or time.monotonic() >= deadline:
            break
        before = cs.measure(engine, incremental=True)
        cp = engine.checkpoint()
        try:
            engine.delete_routing_of_nets([nc])
            syncer.invalidate()
            if _route_all_edges_of_net_cpp(
                engine, cache, syncer, nc,
                net_memo=net_memo, verify_drc=True, baseline_non_unconn=0, try_fanout=False,
            ):
                cs._try_cleanup(engine, net_codes=[nc])
                after = cs.measure(engine, incremental=True)
                if cs.is_clean(after) and after["vias"] < before["vias"]:
                    trimmed += before["vias"] - after["vias"]
                    continue
            engine.restore_incremental(cp)
            syncer.invalidate()
        finally:
            engine.release_checkpoint(cp)
    return trimmed


def _build_prioritized_net_order(
    cache: cs.BoardGeometryCache,
    grid: pf_core.GridRouter,
    net_memo: dict[int, tuple[float, float, float, int, int]],
    pf_net_order: list[int],
    init_edges: list,
    stuck_nets: list[int],
) -> list[int]:
    """Order nets: previously-stuck nets -> wide-track/wide-via non-giant nets -> PathFinder bottleneck order."""
    edge_counts = Counter(e.net_code for e in init_edges)
    wide_nets = []
    for nc in pf_net_order:
        _, tw, vd, _, _ = _net_params(cache, grid, nc, net_memo)
        if edge_counts[nc] <= 25 and (
            tw > cache.default_width * 1.45 or vd > cache.default_via_dia * 1.45
        ):
            wide_nets.append((max(tw / cache.default_width, vd / cache.default_via_dia), nc))
    wide_nets.sort(reverse=True)
    wide_ordered = [nc for _, nc in wide_nets]
    return list(dict.fromkeys([*stuck_nets, *wide_ordered, *pf_net_order]))


def solve_standalone(
    input_path: Path,
    output_path: Path,
    *,
    project_path: Path | None = None,
    time_budget_s: float = 120.0,
    strip_existing: bool = False,
    lock_net_names: list[str] | None = None,
    enable_stage1: bool = True,
    enable_stage3: bool = True,
    enable_restarts: bool = True,
    enable_highspeed: bool = True,
    tune_skew: bool = True,
    routing_goal: str = "balanced",
    pour_net_names: list[str] | None = None,
    pour_gaps: list | None = None,
    inherit_violations: bool = False,
    keep_routing: bool = False,
) -> dict:
    """Run full standalone PF-CDRR v3 (Stages 1-3 with Closed-Loop Multi-Restart -> Stage 4 Polish).

    ``pour_net_names`` lists nets joined by copper pours whose fills were cleared
    for routing. Their open connections and dangling copper are left to the
    caller, who must refill the pours and verify the result.

    ``pour_gaps`` lists places on those nets, as [net, x, y] in nanometers, that
    the pour does not reach. Each is routed until it meets a pad or via of its
    net that was not cut off with it.

    ``inherit_violations`` accepts the DRC violations already present between
    the same items when routing starts, such as pad spacing on an existing
    board. Only violations that appear during routing count against a result.

    ``keep_routing`` extends the copper already on the unlocked nets and skips the
    passes that would redraw finished lines. Loose ends on those nets are not
    inherited, so an unused tail has to be connected or removed.
    """
    started = time.monotonic()
    deadline = started + time_budget_s
    engine = KiCadEngine.for_board_file(
        str(input_path),
        project_path=str(project_path) if project_path else None,
    )
    decisions: list[dict] = []
    bare_cp = None
    best_cp = None
    try:
        cache = cs.BoardGeometryCache(engine)
        name_to_code = {name: code for code, name in cache.net_names.items()}
        locked_nets = frozenset(
            name_to_code[nm] for nm in (lock_net_names or []) if nm in name_to_code
        )
        poured = frozenset(pour_net_names or [])
        inherited: Counter = Counter()
        # Names unique to this block. The stages below rebind common ones such as ratsnest.
        raw_ratsnest, raw_drc, raw_quick_drc = engine.get_ratsnest, engine.run_drc, engine.run_drc_incremental

        def violation_key(v):
            return int(v.error_code), frozenset((str(v.item_a), str(v.item_b)))

        if poured or inherit_violations:
            held = frozenset(name_to_code[nm] for nm in poured if nm in name_to_code)

            gaps = [(name_to_code[nm], x / 1e6, y / 1e6) for nm, x, y in (pour_gaps or []) if nm in name_to_code]

            def island(code, x, y):
                """Pads, vias and track ends joined by track to a point, without any pour."""
                lines = [t for t in engine.get_tracks() if t.net_code == code]
                spots = [(v.x_mm, v.y_mm, v.diameter_mm / 2, True) for v in engine.get_vias() if v.net_code == code]
                spots += [(p.x_mm, p.y_mm, max(p.width_mm, p.height_mm) / 2, True) for p in cache.pads_by_net.get(code, ())]
                todo, seen, used = [(x, y)], {(round(x, 3), round(y, 3))}, set()
                stops = set()
                while todo:
                    a, b = todo.pop()
                    reach = .01
                    for i, (u, v, r, _) in enumerate(spots):
                        if math.hypot(a - u, b - v) <= r + .01:
                            stops.add((round(u, 3), round(v, 3)))
                            if (round(u, 3), round(v, 3)) not in seen:
                                seen.add((round(u, 3), round(v, 3)))
                                todo.append((u, v))
                            reach = max(reach, r)
                    for i, t in enumerate(lines):
                        if i in used:
                            continue
                        ends = ((t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm))
                        if any(math.hypot(a - u, b - v) <= reach + t.width_mm / 2 for u, v in ends):
                            used.add(i)
                            for u, v in ends:
                                if (round(u, 3), round(v, 3)) not in seen:
                                    seen.add((round(u, 3), round(v, 3)))
                                    todo.append((u, v))
                return seen, stops

            cut_off = {code: set() for code, *_ in gaps}
            for code, x, y in gaps:
                cut_off[code] |= island(code, x, y)[1]

            def pending():
                edges = raw_ratsnest()
                left = [e for e in edges if e.net_code not in held]
                for code, x, y in gaps:
                    points, stops = island(code, x, y)
                    if stops - cut_off[code]:
                        continue
                    near = [e for e in edges if e.net_code == code and any(
                        math.hypot(e.x1_mm - u, e.y1_mm - v) < .02 or math.hypot(e.x2_mm - u, e.y2_mm - v) < .02 for u, v in points)]
                    if near:
                        left.append(min(near, key=lambda e: math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm)))
                return left

            def on_pour(v):
                nets = set(v.net_names)
                return bool(nets) and nets <= poured and (
                    cs._is_unconnected_violation(v) or int(v.error_code) in (12, 13))

            def counted(found):
                left, kept = Counter(inherited), []
                for v in found:
                    if on_pour(v):
                        continue
                    key = violation_key(v)
                    if left[key] > 0:
                        left[key] -= 1
                    else:
                        kept.append(v)
                return kept

            # Without the fills a stitching via looks loose and a whole pour looks unrouted. Nothing that is
            # already on a poured net may be cleaned up or ripped here. What was in the way is gone by now.
            raw_cleanup, raw_rip = engine.cleanup_tracks, engine.delete_routing_of_nets
            raw_cut, raw_pull = engine.delete_track_near, engine.delete_via_near

            def cleanup(*a, net_codes=None, **k):
                wanted = [n for n in (net_codes or sorted(cache.net_names)) if n > 0 and n not in held]
                if not wanted:
                    k["dry_run"], wanted = True, sorted(held)[:1]
                return raw_cleanup(*a, net_codes=wanted, **k)

            def rip(codes, *a, **k):
                codes = [n for n in codes if n not in held]
                return raw_rip(codes, *a, **k) if codes else 0

            if held:
                engine.cleanup_tracks, engine.delete_routing_of_nets = cleanup, rip
                engine.delete_track_near = lambda x1, y1, x2, y2, layer, net, *a, **k: (
                    False if net in held else raw_cut(x1, y1, x2, y2, layer, net, *a, **k))
                engine.delete_via_near = lambda x, y, net, *a, **k: False if net in held else raw_pull(x, y, net, *a, **k)
            engine.get_ratsnest = pending
            engine.get_unrouted_count = lambda: len(pending())
            engine.run_drc = lambda *a, **k: counted(raw_drc(*a, **k))
            engine.run_drc_incremental = lambda *a, **k: counted(raw_quick_drc(*a, **k))
        if strip_existing:
            all_nets = sorted(
                (
                    {t.net_code for t in engine.get_tracks()}
                    | {v.net_code for v in engine.get_vias()}
                    | {nc for nc in cache.pads_by_net if nc > 0}
                )
                - set(locked_nets)
            )
            if all_nets:
                engine.delete_routing_of_nets(all_nets)
            if not locked_nets:
                while engine.get_track_count() > 0:
                    if not engine.delete_track_by_index(0):
                        break
                while engine.get_via_count() > 0:
                    if not engine.delete_via_by_index(0):
                        break
            engine.build_connectivity()
        for nc in locked_nets:
            engine.lock_net(nc, True)

        if inherit_violations:
            # Open connections are never inherited. Every net left open must still be routed.
            engine.build_connectivity()
            # Dangling copper (codes 12 and 13) reads "unconnected end" and is a violation, not an open.
            inherited.update(violation_key(v) for v in raw_drc()
                             if (int(v.error_code) in (12, 13) and not (keep_routing and any(
                                 name_to_code.get(nm) not in locked_nets for nm in v.net_names)))
                             or (int(v.error_code) not in (12, 13) and not cs._is_unconnected_violation(v)))
        initial = cs.measure(engine, incremental=False)
        baseline_non_unconn = initial["non_unconnected_errors"]
        bare_cp = engine.checkpoint()

        grid = _make_cpp_grid(engine, cache)
        syncer = CopperSyncer(grid, clearance_scale=0.72)
        net_memo: dict[int, tuple[float, float, float, int, int]] = {}

        # ---- STAGE 0 (v4 High-Speed / Multi-Layer BGA Pre-Pass) ----
        hs_stats: dict | None = None
        if enable_highspeed and cache.n_layers >= 4 and time.monotonic() + 20.0 < deadline:
            import hs_router  # noqa: E402

            bga_res = hs_router.execute_bga_dogbone_fanout(
                engine, cache,
                locked_nets=locked_nets,
                deadline=min(deadline, time.monotonic() + min(12.0, time_budget_s * 0.10)),
            )
            dp_res = hs_router.route_diff_pairs(
                engine, cache, syncer,
                locked_nets=locked_nets,
                deadline=min(deadline, time.monotonic() + min(15.0, time_budget_s * 0.12)),
                tune_skew=tune_skew,
                max_skew_mm=0.25,
                baseline_non_unconn=baseline_non_unconn,
            )
            if dp_res.get("locked_net_codes"):
                locked_nets = locked_nets | frozenset(dp_res["locked_net_codes"])
            if bga_res["bgas_detected"] > 0 or dp_res["pairs_detected"] > 0:
                hs_stats = {"bga_fanout": bga_res, "diff_pairs": dp_res}
                # Update bare_cp so global restarts keep BGA dog-bones and locked diff pairs intact!
                engine.release_checkpoint(bare_cp)
                bare_cp = engine.checkpoint()
                syncer.invalidate()

        best_metrics = initial
        best_sc = cs.score_tuple(initial)
        pf_stats = None
        stage2_stats = None
        t_s3_total = 0.0
        restarts_run = 0
        stuck_nets: list[int] = []
        # Pathfinder costs bias the guide. Rank actual, verified copper separately.
        via_cost_schedule = {
            "balanced": (14.0, 8.5, 22.0),
            "length": (1.5, 4.0, 8.5),
            "vias": (90.0, 48.0, 22.0),
        }[routing_goal]

        for restart_idx in range(len(via_cost_schedule)):
            if restart_idx > 0:
                if time.monotonic() + 20.0 >= deadline:
                    break
                engine.restore_incremental(bare_cp)
                cs._ensure_idle(engine)
                for nc in locked_nets:
                    engine.lock_net(nc, True)
                restarts_run += 1

            # ---- STAGE 1: C++ 2.5D Negotiated-Congestion PathFinder ----
            engine.build_connectivity()
            init_edges = list(engine.get_ratsnest())
            init_vias = engine.get_vias()
            net_order: list[int] = []
            edge_guides_by_net: dict[int, list[tuple[tuple[float, float, float, float], list]]] = defaultdict(list)

            if init_edges and enable_stage1:
                pf_in = [
                    (
                        int(e.net_code), e.x1_mm, e.y1_mm,
                        cache.valid_human_layers(e.net_code, e.x1_mm, e.y1_mm, e.layer1, init_vias),
                        e.x2_mm, e.y2_mm,
                        cache.valid_human_layers(e.net_code, e.x2_mm, e.y2_mm, e.layer2, init_vias),
                    )
                    for e in init_edges
                ]
                is_large = len(init_edges) >= 450
                pf_res = grid.run_pathfinder(
                    pf_in,
                    max_iters=14 if is_large else (22 if restart_idx == 0 else 18),
                    via_cost=via_cost_schedule[restart_idx],
                    h_inc=0.65,
                    max_exp_per_edge=6000 if is_large else 12000,
                )
                net_order = _build_prioritized_net_order(
                    cache, grid, net_memo, list(pf_res.net_order), init_edges, stuck_nets
                )
                for ei, e in enumerate(init_edges):
                    wps = pf_res.edge_waypoints[ei]
                    if wps:
                        edge_guides_by_net[e.net_code].append(
                            ((e.x1_mm, e.y1_mm, e.x2_mm, e.y2_mm), list(wps))
                        )
                if restart_idx == 0:
                    pf_stats = {
                        "grid": [grid.nl, grid.nx, grid.ny, round(grid.step, 3)],
                        "edges": len(init_edges),
                        "iters": pf_res.iters_run,
                        "overused_init": pf_res.initial_overused,
                        "overused_final": pf_res.final_overused,
                        "elapsed_ms": round(pf_res.elapsed_ms, 1),
                    }
            elif init_edges:
                # Stage 1 ablated: simple shortest-total-HPWL net order with no global PathFinder guides
                by_net_len: dict[int, float] = defaultdict(float)
                for e in init_edges:
                    by_net_len[e.net_code] += math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm)
                net_order = sorted(by_net_len.keys(), key=lambda nc: by_net_len[nc])

            # ---- STAGE 2: Fast Pass-1 Native KiCad PNS Realization ----
            t_s2 = time.monotonic()
            rem_total = max(1.0, deadline - t_s2)
            s2_frac = 0.54 if (restart_idx > 0 or len(init_edges) <= 250) else 0.62
            stage2_budget = t_s2 + rem_total * s2_frac
            routed_pass1 = 0

            def match_guide(e) -> list | None:
                best_g = None
                best_d = 1.5
                for (gx1, gy1, gx2, gy2), wps in edge_guides_by_net.get(e.net_code, ()):
                    d1 = math.hypot(e.x1_mm - gx1, e.y1_mm - gy1) + math.hypot(e.x2_mm - gx2, e.y2_mm - gy2)
                    d2 = math.hypot(e.x1_mm - gx2, e.y1_mm - gy2) + math.hypot(e.x2_mm - gx1, e.y2_mm - gy1)
                    d = min(d1, d2)
                    if d < best_d:
                        best_d = d
                        best_g = wps if d1 <= d2 else list(reversed(wps))
                return best_g

            syncer.sync_full(engine)
            copper_dirty = False
            s2_max_exp = 18000 if len(init_edges) >= 400 else 45000
            for nc in net_order:
                if time.monotonic() >= stage2_budget:
                    break
                for _ in range(80):
                    if time.monotonic() >= stage2_budget:
                        break
                    engine.build_connectivity()
                    all_rn = engine.get_ratsnest()
                    u_cur = len(all_rn)
                    n_edges = [e for e in all_rn if e.net_code == nc]
                    if not n_edges:
                        break
                    n_edges.sort(key=lambda e: math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm))
                    progressed = False
                    for e in n_edges:
                        if time.monotonic() >= stage2_budget:
                            break
                        ok, _, _ = _connect_edge_cpp(
                            engine, cache, syncer, e,
                            net_memo=net_memo,
                            guided_wps=match_guide(e),
                            sync_grid=copper_dirty,
                            verify_drc=False,
                            try_fanout=False,
                            u_before_hint=u_cur,
                            max_expansions=s2_max_exp,
                        )
                        if ok:
                            routed_pass1 += 1
                            copper_dirty = True
                            progressed = True
                            break
                        copper_dirty = False
                    if not progressed:
                        break

            # ---- STAGE 2B: Fast Pass-2 Fanout & Detour Sweep ----
            pass2_budget = t_s2 + rem_total * (s2_frac + 0.09)
            if time.monotonic() < pass2_budget:
                engine.build_connectivity()
                rem2 = list(engine.get_ratsnest())
                rem2.sort(key=lambda e: math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm))
                syncer.sync_full(engine)
                dirty2 = False
                for e in rem2:
                    if time.monotonic() >= pass2_budget:
                        break
                    ok, _, _ = _connect_edge_cpp(
                        engine, cache, syncer, e,
                        net_memo=net_memo,
                        sync_grid=dirty2, verify_drc=False, try_fanout=True,
                    )
                    if ok:
                        routed_pass1 += 1
                        dirty2 = True
                    else:
                        dirty2 = False

            cs._try_cleanup(engine)
            after_s2 = cs.measure(engine, incremental=False)
            if restart_idx == 0:
                stage2_stats = {
                    "routed_edges": routed_pass1,
                    "remaining_edges": after_s2["unrouted_edges"],
                    "non_unconn_err": after_s2["non_unconnected_errors"],
                    "vias": after_s2["vias"],
                    "elapsed_s": round(time.monotonic() - t_s2, 2),
                }

            if after_s2["non_unconnected_errors"] > baseline_non_unconn and time.monotonic() < deadline:
                rep = cs._repair_drc_violating_nets(engine, cache, locked_nets, min(deadline, time.monotonic() + 12.0))
                decisions.extend(rep)
                after_s2 = cs.measure(engine, incremental=True)
            current = after_s2

            # ---- STAGE 3: Closed-Loop Conflict-Directed Rip-Up & Localized Re-Solve ----
            t_s3 = time.monotonic()
            rip_history: Counter = Counter()
            failed_keys: set[tuple] = set()
            region_attempts = 0
            stalled_early = False

            for round_idx in range(500 if enable_stage3 else 0):
                if cs.is_clean(current) or time.monotonic() >= deadline:
                    break
                engine.build_connectivity()
                ratsnest = list(engine.get_ratsnest())
                if not ratsnest:
                    break
                ratsnest.sort(key=lambda e: math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm))

                # Pass 3A: Direct + C++ A* + two-phase fine-pitch fanout
                progressed = False
                cluster_cache: dict[tuple, tuple[list, list]] = {}
                syncer.sync_full(engine)
                for edge in ratsnest:
                    if time.monotonic() >= deadline:
                        break
                    ekey = (edge.net_code, round(edge.x1_mm, 2), round(edge.y1_mm, 2), round(edge.x2_mm, 2), round(edge.y2_mm, 2))
                    ok, c1, c2 = _connect_edge_cpp(
                        engine, cache, syncer, edge,
                        net_memo=net_memo,
                        sync_grid=True, verify_drc=True,
                        baseline_non_unconn=baseline_non_unconn,
                        try_fanout=True,
                    )
                    if ok:
                        cs._try_cleanup(engine, net_codes=[edge.net_code])
                        current = cs.measure(engine, incremental=True)
                        decisions.append({
                            "action": "frontier_guided_or_fanout",
                            "restart": restart_idx,
                            "round": round_idx,
                            "net": edge.net_code,
                            "net_name": cache.net_names.get(edge.net_code, ""),
                            "metrics": current,
                        })
                        progressed = True
                        failed_keys.clear()
                        syncer.invalidate()
                        break
                    cluster_cache[ekey] = (c1, c2)

                if progressed:
                    continue

                # Pass 3B: C++ Min-Cut Conflict-Directed Rip-Up (deferred DRC)
                for edge in ratsnest:
                    if time.monotonic() >= deadline:
                        break
                    ekey = (edge.net_code, round(edge.x1_mm, 2), round(edge.y1_mm, 2), round(edge.x2_mm, 2), round(edge.y2_mm, 2))
                    if ekey in failed_keys:
                        continue
                    c1, c2 = cluster_cache.get(ekey, ([], []))
                    if not c1 or not c2:
                        c1, c2 = cs._get_edge_clusters(engine, cache, edge, engine.get_vias())
                    e_dead = min(deadline, time.monotonic() + max(10.0, (deadline - time.monotonic()) * 0.45))
                    info = _conflict_ripup_cpp(
                        engine, cache, syncer, edge, c1, c2,
                        net_memo=net_memo,
                        baseline_non_unconn=baseline_non_unconn,
                        locked_nets=locked_nets,
                        rip_history=rip_history,
                        deadline=e_dead,
                        max_depth=2,
                    )
                    if info is not None:
                        info["restart"] = restart_idx
                        info["round"] = round_idx
                        decisions.append(info)
                        current = info["metrics"]
                        progressed = True
                        failed_keys.clear()
                        break
                    failed_keys.add(ekey)

                if progressed:
                    continue

                # Pass 3C: Localized Multi-Net PathFinder Re-Solve on stalled tangle
                if region_attempts < 3 and time.monotonic() + 8.0 < deadline:
                    region_attempts += 1
                    reg = _localized_region_pathfinder_resolve(
                        engine, cache, syncer, ratsnest,
                        net_memo=net_memo,
                        baseline_non_unconn=baseline_non_unconn,
                        locked_nets=locked_nets,
                        deadline=min(deadline, time.monotonic() + 15.0),
                    )
                    if reg is not None:
                        reg["restart"] = restart_idx
                        reg["round"] = round_idx
                        decisions.append(reg)
                        current = reg["metrics"]
                        failed_keys.clear()
                        continue
                stalled_early = True
                break

            t_s3_total += time.monotonic() - t_s3

            # Record best checkpoint across restarts
            cur_sc = cs.score_tuple(current)
            if best_cp is None or cur_sc < best_sc:
                if best_cp is not None:
                    engine.release_checkpoint(best_cp)
                best_cp = engine.checkpoint()
                best_sc = cur_sc
                best_metrics = current

            if cs.is_clean(current):
                break

            # If stalled early with >= 22s left, feed failure sites into C++ history and restart!
            if enable_restarts and enable_stage3 and stalled_early and time.monotonic() + 22.0 < deadline and restart_idx + 1 < len(via_cost_schedule):
                engine.build_connectivity()
                rem_stuck = list(engine.get_ratsnest())
                stuck_nets = list(dict.fromkeys([e.net_code for e in rem_stuck] + stuck_nets))[:20]
                for e in rem_stuck[:12]:
                    grid.add_failure_penalty(e.x1_mm, e.y1_mm, 0, radius_mm=2.4, amount=8.0)
                    grid.add_failure_penalty(e.x2_mm, e.y2_mm, 0, radius_mm=2.4, amount=8.0)
                decisions.append({
                    "action": "closed_loop_global_restart",
                    "after_restart": restart_idx,
                    "remaining_edges": len(rem_stuck),
                    "promoted_nets": stuck_nets[:10],
                })
                continue
            break

        # Restore best state across restarts before Stage 4
        if best_cp is not None and cs.score_tuple(current) > best_sc:
            engine.restore_incremental(best_cp)
            current = best_metrics

        # ---- STAGE 4: Final Cleanup, Dangling Pad-Graze Repair, Line Opt & Via Polish ----
        if time.monotonic() < deadline and not cs.is_clean(current):
            rep = cs._repair_drc_violating_nets(engine, cache, locked_nets, deadline)
            decisions.extend(rep)
        cs._try_cleanup(engine)

        if time.monotonic() < deadline and not keep_routing:
            cp_opt = engine.checkpoint()
            try:
                b_opt = cs.measure(engine, incremental=False)
                replaced = engine.optimize_all_lines(passes=2)
                if replaced > 0:
                    cs._try_cleanup(engine)
                    a_opt = cs.measure(engine, incremental=False)
                    if cs.score_tuple(a_opt) <= cs.score_tuple(b_opt):
                        decisions.append({"action": "optimize_all_lines", "lines_replaced": replaced})
                    else:
                        engine.restore_incremental(cp_opt)
            finally:
                engine.release_checkpoint(cp_opt)

        # Multi-pass dangling-stub / pad-graze repair (fixes r=1.0 boards with 1 dangling warning)
        final = cs.measure(engine, incremental=False)
        for dang_pass in range(2):
            if final["dangling_violations"] <= 0 or time.monotonic() >= deadline:
                break
            dang_nets = []
            for v in engine.get_drc_violations():
                if int(v.error_code) in (12, 13):
                    for nm in v.net_names:
                        nc = name_to_code.get(nm)
                        if nc and nc not in locked_nets and nc not in dang_nets:
                            dang_nets.append(nc)
            if not dang_nets:
                break
            cp_d = engine.checkpoint()
            try:
                if dang_pass == 0:
                    engine.cleanup_tracks(dry_run=False, net_codes=dang_nets, **CLEANUP_FINALIZE)
                else:
                    # Pass 2 fallback: cleanly rip & re-route small dangling nets
                    t_cnts = Counter(t.net_code for t in engine.get_tracks())
                    small_dang = [nc for nc in dang_nets if t_cnts[nc] <= 35]
                    if not small_dang:
                        break
                    engine.delete_routing_of_nets(small_dang)
                engine.build_connectivity()
                syncer.sync_full(engine)
                for nc in dang_nets:
                    _route_all_edges_of_net_cpp(
                        engine, cache, syncer, nc,
                        net_memo=net_memo,
                        verify_drc=False, baseline_non_unconn=baseline_non_unconn,
                        try_fanout=True,
                    )
                engine.cleanup_tracks(dry_run=False, net_codes=dang_nets, **CLEANUP_FINALIZE)
                after_d = cs.measure(engine, incremental=False)
                if cs.score_tuple(after_d) < cs.score_tuple(final):
                    final = after_d
                    decisions.append({"action": f"dangling_repair_p{dang_pass}", "nets": dang_nets})
                else:
                    engine.restore_incremental(cp_d)
            finally:
                engine.release_checkpoint(cp_d)

        # Optional via trimming once Clean Pass is reached
        if cs.is_clean(final) and not keep_routing and time.monotonic() + 5.0 < deadline:
            syncer.invalidate()
            trimmed = _polish_vias(
                engine, cache, syncer, net_memo, locked_nets, min(deadline, time.monotonic() + 8.0)
            )
            if trimmed > 0:
                decisions.append({"action": "via_polish", "vias_trimmed": trimmed})
                final = cs.measure(engine, incremental=False)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        engine.save(str(output_path))
        return {
            "input": str(input_path),
            "output": str(output_path),
            "copper_layers": cache.n_layers,
            "stage0_highspeed": hs_stats,
            "stage1_pathfinder": pf_stats,
            "stage2_pns": stage2_stats,
            "stage3_elapsed_s": round(t_s3_total, 2),
            "restarts_run": restarts_run,
            "initial": initial,
            "final": final,
            "clean_pass": cs.is_clean(final),
            "n_stage3_decisions": len(decisions),
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
    finally:
        if bare_cp is not None:
            engine.release_checkpoint(bare_cp)
        if best_cp is not None:
            engine.release_checkpoint(best_cp)
        engine.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--time-budget", type=float, default=120.0)
    ap.add_argument("--strip", action="store_true")
    ap.add_argument("--lock-net", action="append", default=[])
    args = ap.parse_args()
    res = solve_standalone(
        args.input, args.output,
        project_path=args.project,
        time_budget_s=args.time_budget,
        strip_existing=args.strip,
        lock_net_names=args.lock_net,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
