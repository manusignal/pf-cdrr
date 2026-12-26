"""Conflict-Directed Local Rip-Up & Selective Search (CD-RR v2) PCB Route Finisher.

Targets two core open problems from LG AI Research's 2026 PCBWorld / CADET /
PW-MCTS / RouteDiff papers:
  1. Irreversibility & scale on large multi-layer boards (D3-C, 100-2000+ pads,
     2-8 layers): adds cluster-to-cluster multi-layer 2.5D A*, surgical local
     segment rip-up for large power nets, and conflict-directed net-level rip-up.
  2. PW-MCTS's 17.9x wall-clock overhead: spends search compute selectively at
     the failure frontier over macro-actions (via bridges + minimal blocking-net
     rip-up sets) rather than segment-by-segment tree search from step 0.

Runs 100% locally via KiCadEngine (IPC-separated C++ KiCad 9.0.8 PNS + DRC),
supports locking critical/verified nets (`--lock-nets`), and verifies every
accepted state with KiCad DRC.
"""

from __future__ import annotations

import argparse
import heapq
import json
import math
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Iterable

ROOT = Path(__file__).resolve().parent
PCBWORLD_ROOT = ROOT / "vendor" / "PCBWorld"
if str(PCBWORLD_ROOT) not in sys.path:
    sys.path.insert(0, str(PCBWORLD_ROOT))

from pcb_world.engine.kicad_engine import (  # noqa: E402
    CLEANUP_FINALIZE,
    KiCadEngine,
)

# Matches eval/metrics.py canonical scoring constants.
SEV_ERROR = 0x20
PROMOTED_CODES = frozenset({12, 13, 37})  # DANGLING_VIA, DANGLING_TRACK, NET_CONFLICT


def _is_unconnected_violation(v) -> bool:
    et = (getattr(v, "error_type", "") or "").lower()
    return "unconnected" in et or "missing connection" in et


def measure(engine: KiCadEngine, *, incremental: bool = False) -> dict:
    """Measure board state using KiCad's exact connectivity and DRC."""
    engine.build_connectivity()
    ratsnest = engine.get_ratsnest()
    tracks = engine.get_tracks()
    viols = engine.run_drc_incremental() if incremental else engine.run_drc()
    err_only = 0
    err_and_prom = 0
    non_unconn_err = 0
    dangling = 0
    for v in viols:
        sev = int(v.severity)
        code = int(v.error_code)
        is_err = sev == SEV_ERROR
        is_prom = is_err or (code in PROMOTED_CODES)
        if is_err:
            err_only += 1
            if not _is_unconnected_violation(v):
                non_unconn_err += 1
        if is_prom:
            err_and_prom += 1
            if code in (12, 13):
                dangling += 1
    return {
        "unrouted_edges": len(ratsnest),
        "drc_errors": err_only,
        "drc_errors_and_promoted": err_and_prom,
        "non_unconnected_errors": non_unconn_err,
        "dangling_violations": dangling,
        "vias": engine.get_via_count(),
        "wire_mm": sum(
            math.hypot(t.x2_mm - t.x1_mm, t.y2_mm - t.y1_mm) for t in tracks
        ),
    }


def score_tuple(m: dict) -> tuple:
    """Lexicographic objective: Clean Pass first, then fewer violations/vias/wire."""
    return (
        m["non_unconnected_errors"],
        m["unrouted_edges"],
        m["drc_errors_and_promoted"],
        m["vias"],
        round(m["wire_mm"], 2),
    )


def is_clean(m: dict) -> bool:
    return m["unrouted_edges"] == 0 and m["drc_errors_and_promoted"] == 0


def _ensure_idle(engine: KiCadEngine) -> None:
    if engine.is_routing():
        engine.cancel_route()
    if engine.is_dragging():
        engine.cancel_drag()


class BoardGeometryCache:
    """Static board data (pads, thru-holes, outline bbox, layers, rules)."""

    def __init__(self, engine: KiCadEngine):
        self.engine = engine
        self.n_layers = max(engine.get_copper_layer_count(), 2)
        self.bbox = engine.get_board_bbox()
        self.pads = list(engine.get_pads())
        self.keepouts = list(engine.get_keepouts())
        self.rules = engine.get_design_rules()
        self.default_clearance = max(
            float(self.rules.min_clearance_mm or 0.15),
            float(self.rules.default_netclass.clearance_mm or 0.15),
            0.12,
        )
        self.default_width = max(
            float(self.rules.min_track_width_mm or 0.15),
            float(self.rules.default_netclass.track_width_mm or 0.15),
            0.12,
        )
        self.default_via_dia = max(
            float(self.rules.min_via_diameter_mm or 0.5),
            float(self.rules.default_netclass.via_diameter_mm or 0.5),
            0.4,
        )
        self.net_names = engine.get_net_names()
        self.pads_by_net: dict[int, list] = defaultdict(list)
        self.thru_xy_by_net: dict[int, list[tuple[float, float, float]]] = defaultdict(list)
        for p in self.pads:
            self.pads_by_net[p.net_code].append(p)
            if p.pad_type in ("thru_hole", "np_thru_hole"):
                r = max(p.width_mm, p.height_mm) / 2.0 + 0.05
                self.thru_xy_by_net[p.net_code].append((p.x_mm, p.y_mm, r))

    def net_clearance_width_via(self, net_code: int) -> tuple[float, float, float]:
        nc = self.engine.get_netclass_for_net(net_code)
        cl = nc.clearance_mm if nc and nc.clearance_mm > 0 else self.default_clearance
        tw = nc.track_width_mm if nc and nc.track_width_mm > 0 else self.default_width
        vd = nc.via_diameter_mm if nc and nc.via_diameter_mm > 0 else self.default_via_dia
        return cl, tw, vd

    def is_thru_point(self, net_code: int, x: float, y: float, vias: list) -> bool:
        for px, py, r in self.thru_xy_by_net.get(net_code, ()):
            if math.hypot(x - px, y - py) <= max(r, 0.15):
                return True
        for v in vias:
            if v.net_code == net_code and math.hypot(x - v.x_mm, y - v.y_mm) <= 0.15:
                return True
        return False

    def valid_human_layers(
        self, net_code: int, x: float, y: float, board_layer: int, vias: list
    ) -> list[int]:
        if board_layer < 0 or self.is_thru_point(net_code, x, y, vias):
            return list(range(1, self.n_layers + 1))
        try:
            h = self.engine.layer_map.board_to_human(board_layer)
        except KeyError:
            h = None
        if h is not None and 1 <= h <= self.n_layers:
            return [h]
        return list(range(1, self.n_layers + 1))


def _dist_point_to_segment(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _rasterize_segment(
    grid: list,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
    ox: float,
    oy: float,
    step: float,
    nx: int,
    ny: int,
    value: int,
) -> None:
    ix0 = max(0, int(math.floor((min(x1, x2) - radius - ox) / step)))
    ix1 = min(nx - 1, int(math.ceil((max(x1, x2) + radius - ox) / step)))
    iy0 = max(0, int(math.floor((min(y1, y2) - radius - oy) / step)))
    iy1 = min(ny - 1, int(math.ceil((max(y1, y2) + radius - oy) / step)))
    if ix0 > ix1 or iy0 > iy1:
        return
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    r2 = radius * radius
    for iy in range(iy0, iy1 + 1):
        py = oy + (iy + 0.5) * step
        row_off = iy * nx
        for ix in range(ix0, ix1 + 1):
            px = ox + (ix + 0.5) * step
            if l2 <= 1e-12:
                d2 = (px - x1) ** 2 + (py - y1) ** 2
            else:
                t = ((px - x1) * dx + (py - y1) * dy) / l2
                if t < 0.0:
                    t = 0.0
                elif t > 1.0:
                    t = 1.0
                cx = x1 + t * dx
                cy = y1 + t * dy
                d2 = (px - cx) ** 2 + (py - cy) ** 2
            if d2 <= r2:
                grid[row_off + ix] = value


def _rasterize_rect(
    grid: list,
    cx: float,
    cy: float,
    hw: float,
    hh: float,
    ox: float,
    oy: float,
    step: float,
    nx: int,
    ny: int,
    value: int,
) -> None:
    ix0 = max(0, int(math.floor((cx - hw - ox) / step)))
    ix1 = min(nx - 1, int(math.ceil((cx + hw - ox) / step)))
    iy0 = max(0, int(math.floor((cy - hh - oy) / step)))
    iy1 = min(ny - 1, int(math.ceil((cy + hh - oy) / step)))
    if ix0 > ix1 or iy0 > iy1:
        return
    for iy in range(iy0, iy1 + 1):
        row_off = iy * nx
        for ix in range(ix0, ix1 + 1):
            grid[row_off + ix] = value


def _dedup_anchors(
    pts: list[tuple[float, float, int]], *, min_sep_mm: float = 0.6, max_pts: int = 120
) -> list[tuple[float, float, int]]:
    """Sparsify anchor list while keeping spatially distinct (x, y, layer) points."""
    out: list[tuple[float, float, int]] = []
    for x, y, l in pts:
        if all(
            ol != l or (x - ox) ** 2 + (y - oy) ** 2 >= min_sep_mm * min_sep_mm
            for ox, oy, ol in out
        ):
            out.append((x, y, l))
            if len(out) >= max_pts:
                break
    return out


def _get_edge_clusters(
    engine: KiCadEngine,
    cache: BoardGeometryCache,
    edge,
    vias: list,
) -> tuple[list[tuple[float, float, int]], list[tuple[float, float, int]]]:
    """Return spatially deduplicated anchor sets (C1, C2) for the two sides of `edge`."""
    l1s = cache.valid_human_layers(edge.net_code, edge.x1_mm, edge.y1_mm, edge.layer1, vias)
    l2s = cache.valid_human_layers(edge.net_code, edge.x2_mm, edge.y2_mm, edge.layer2, vias)
    c1 = [(edge.x1_mm, edge.y1_mm, l) for l in l1s]
    c2 = [(edge.x2_mm, edge.y2_mm, l) for l in l2s]
    # Fast path: 2-pad nets have no other pads to bridge to; skip IPC cluster queries
    if len(cache.pads_by_net.get(edge.net_code, ())) <= 2:
        return c1, c2
    try:
        c1.extend(engine.get_connected_points(edge.x1_mm, edge.y1_mm, l1s[0]))
    except Exception:
        pass
    try:
        c2.extend(engine.get_connected_points(edge.x2_mm, edge.y2_mm, l2s[0]))
    except Exception:
        pass
    c1_dedup = _dedup_anchors(c1, min_sep_mm=0.5, max_pts=200)
    c2_dedup = _dedup_anchors(c2, min_sep_mm=0.5, max_pts=200)
    return c1_dedup, c2_dedup


def _closest_cluster_pairs(
    c1: list[tuple[float, float, int]],
    c2: list[tuple[float, float, int]],
    *,
    k: int = 10,
) -> list[tuple[float, tuple[float, float, int], tuple[float, float, int]]]:
    """Return top-k closest diverse pairs between C1 and C2 (preferring same layer)."""
    pairs: list[tuple[float, tuple[float, float, int], tuple[float, float, int]]] = []
    for p1 in c1[:100]:
        for p2 in c2[:100]:
            d = math.hypot(p1[0] - p2[0], p1[1] - p2[1])
            # Slight bonus for same-layer pairs
            rank = d + (0.0 if p1[2] == p2[2] else 2.0)
            pairs.append((rank, p1, p2))
    pairs.sort(key=lambda t: t[0])
    chosen: list[tuple[float, tuple[float, float, int], tuple[float, float, int]]] = []
    for rank, p1, p2 in pairs:
        if all(
            math.hypot(p1[0] - q1[0], p1[1] - q1[1]) >= 1.0
            or math.hypot(p2[0] - q2[0], p2[1] - q2[1]) >= 1.0
            or p1[2] != q1[2]
            or p2[2] != q2[2]
            for _, q1, q2 in chosen
        ):
            chosen.append((rank, p1, p2))
            if len(chosen) >= k:
                break
    return chosen


def _build_local_grid(
    cache: BoardGeometryCache,
    net_code: int,
    anchors_a: list[tuple[float, float, int]],
    anchors_b: list[tuple[float, float, int]],
    tracks: list,
    vias: list,
    *,
    pad_margin_mm: float = 10.0,
    max_dim: int = 150,
    tight_pads: bool = False,
) -> dict:
    """Build a local 2.5D occupancy & soft-blocker grid covering the top anchor bridge region."""
    bbox = cache.bbox
    top_pairs = _closest_cluster_pairs(anchors_a, anchors_b, k=6)
    xs = [p[0] for _, p, _ in top_pairs] + [q[0] for _, _, q in top_pairs]
    ys = [p[1] for _, p, _ in top_pairs] + [q[1] for _, _, q in top_pairs]
    if not xs:
        xs = [anchors_a[0][0], anchors_b[0][0]]
        ys = [anchors_a[0][1], anchors_b[0][1]]

    span = max(max(xs) - min(xs), max(ys) - min(ys), 4.0)
    pad = max(pad_margin_mm, 0.30 * span)
    x0 = max(bbox.x_mm, min(xs) - pad)
    y0 = max(bbox.y_mm, min(ys) - pad)
    x1 = min(bbox.x_mm + bbox.width_mm, max(xs) + pad)
    y1 = min(bbox.y_mm + bbox.height_mm, max(ys) + pad)
    w = max(x1 - x0, 2.0)
    h = max(y1 - y0, 2.0)

    cl, tw, vd = cache.net_clearance_width_via(net_code)
    # Finer resolution on smaller windows so fine-pitch 0.4-0.5mm IC pins stay separated!
    step = max(0.15, min(0.45, max(w, h) / float(max_dim)))
    nx = max(10, min(max_dim + 6, int(math.ceil(w / step))))
    ny = max(10, min(max_dim + 6, int(math.ceil(h / step))))
    n_layers = cache.n_layers
    size2d = nx * ny

    hard = [bytearray(size2d) for _ in range(n_layers)]
    soft = [[0] * size2d for _ in range(n_layers)]
    via_block = bytearray(size2d)

    # Keep pad hard halo modest so fine-pitch IC pins never fuse into fake walls;
    # KiCad's exact C++ PNS router enforces exact clearance during execution.
    pad_halo = 0.0 if tight_pads else (cl * 0.45)
    track_halo = cl * 0.75 + tw * 0.45
    via_halo = cl * 0.75 + vd * 0.45

    for p in cache.pads:
        if p.net_code == net_code:
            continue
        if (
            p.x_mm + p.width_mm < x0 - 2.0
            or p.x_mm - p.width_mm > x1 + 2.0
            or p.y_mm + p.height_mm < y0 - 2.0
            or p.y_mm - p.height_mm > y1 + 2.0
        ):
            continue
        hw = max(0.05, p.width_mm * 0.45 + pad_halo)
        hh = max(0.05, p.height_mm * 0.45 + pad_halo)
        if p.pad_type in ("thru_hole", "np_thru_hole") or p.layer < 0:
            for li in range(n_layers):
                _rasterize_rect(hard[li], p.x_mm, p.y_mm, hw, hh, x0, y0, step, nx, ny, 1)
        else:
            try:
                hl = cache.engine.layer_map.board_to_human(p.layer)
            except KeyError:
                hl = None
            if hl is not None and 1 <= hl <= n_layers:
                _rasterize_rect(hard[hl - 1], p.x_mm, p.y_mm, hw, hh, x0, y0, step, nx, ny, 1)
        _rasterize_rect(
            via_block,
            p.x_mm,
            p.y_mm,
            p.width_mm * 0.5 + via_halo,
            p.height_mm * 0.5 + via_halo,
            x0,
            y0,
            step,
            nx,
            ny,
            1,
        )

    # Same-net thru-hole pads block via placement
    for px, py, pr in cache.thru_xy_by_net.get(net_code, ()):
        if x0 - 2.0 <= px <= x1 + 2.0 and y0 - 2.0 <= py <= y1 + 2.0:
            _rasterize_rect(via_block, px, py, pr + vd * 0.35, pr + vd * 0.35, x0, y0, step, nx, ny, 1)

    for t in tracks:
        if t.net_code == net_code or t.net_code <= 0:
            continue
        if (
            max(t.x1_mm, t.x2_mm) < x0 - 2.0
            or min(t.x1_mm, t.x2_mm) > x1 + 2.0
            or max(t.y1_mm, t.y2_mm) < y0 - 2.0
            or min(t.y1_mm, t.y2_mm) > y1 + 2.0
        ):
            continue
        hl = cache.engine.layer_map.board_to_human(t.layer)
        if hl is None or not (1 <= hl <= n_layers):
            continue
        rad = t.width_mm * 0.45 + track_halo
        _rasterize_segment(
            soft[hl - 1], t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, rad, x0, y0, step, nx, ny, t.net_code
        )

    for v in vias:
        if v.net_code == net_code or v.net_code <= 0:
            continue
        if not (x0 - 2.0 <= v.x_mm <= x1 + 2.0 and y0 - 2.0 <= v.y_mm <= y1 + 2.0):
            continue
        rad = v.diameter_mm * 0.45 + track_halo
        for li in range(n_layers):
            _rasterize_rect(soft[li], v.x_mm, v.y_mm, rad, rad, x0, y0, step, nx, ny, v.net_code)

    return {
        "x0": x0,
        "y0": y0,
        "step": step,
        "nx": nx,
        "ny": ny,
        "n_layers": n_layers,
        "hard": hard,
        "soft": soft,
        "via_block": via_block,
        "via_dia": vd,
        "track_width": tw,
    }


def _astar_25d_clusters(
    grid: dict,
    anchors_src: list[tuple[float, float, int]],
    anchors_dst: list[tuple[float, float, int]],
    *,
    allow_soft: bool = False,
    net_track_counts: dict[int, int] | None = None,
    locked_nets: frozenset[int] = frozenset(),
    via_cost: float = 16.0,
    max_expansions: int = 35000,
) -> tuple[list[tuple[float, float, int]] | None, Counter, list[tuple[float, float, int]]]:
    """Multi-source, multi-target 8-connected 2.5D A* from cluster A to cluster B.

    Returns:
      - simplified waypoints [(x_mm, y_mm, human_layer), ...] or None
      - Counter of crossed soft-blocker net_codes
      - list of conflict points (x_mm, y_mm, human_layer) where soft blockers were crossed
    """
    x0, y0, step = grid["x0"], grid["y0"], grid["step"]
    nx, ny, nl = grid["nx"], grid["ny"], grid["n_layers"]
    hard, soft, via_block = grid["hard"], grid["soft"], grid["via_block"]
    size2d = nx * ny

    def to_cell_in_bounds(x: float, y: float) -> tuple[int, int] | None:
        ix = int((x - x0) / step)
        iy = int((y - y0) / step)
        if 0 <= ix < nx and 0 <= iy < ny:
            return ix, iy
        return None

    src_map: dict[int, tuple[float, float, int]] = {}
    dst_map: dict[int, tuple[float, float, int]] = {}
    clear_cells: set[tuple[int, int]] = set()

    clear_r = max(1, int(math.ceil(0.45 / step)))
    for x, y, hl in anchors_src:
        c = to_cell_in_bounds(x, y)
        if c is None or not (1 <= hl <= nl):
            continue
        ix, iy = c
        idx = (hl - 1) * size2d + iy * nx + ix
        src_map[idx] = (x, y, hl)
        for dy in range(-clear_r, clear_r + 1):
            for dx in range(-clear_r, clear_r + 1):
                if dx * dx + dy * dy <= clear_r * clear_r:
                    clear_cells.add((ix + dx, iy + dy))

    dst_cells_xy: list[tuple[int, int]] = []
    for x, y, hl in anchors_dst:
        c = to_cell_in_bounds(x, y)
        if c is None or not (1 <= hl <= nl):
            continue
        ix, iy = c
        idx = (hl - 1) * size2d + iy * nx + ix
        if idx in src_map:
            continue
        dst_map[idx] = (x, y, hl)
        dst_cells_xy.append((ix, iy))
        for dy in range(-clear_r, clear_r + 1):
            for dx in range(-clear_r, clear_r + 1):
                if dx * dx + dy * dy <= clear_r * clear_r:
                    clear_cells.add((ix + dx, iy + dy))

    if not src_map or not dst_map:
        return None, Counter(), []

    # Fast heuristic to nearest target cell (sample up to 16 diverse targets for O(1) heuristic)
    h_targets = dst_cells_xy[:16]

    def h_func(ix: int, iy: int) -> float:
        best = 1e9
        for tx, ty in h_targets:
            dx = abs(ix - tx)
            dy = abs(iy - ty)
            d = max(dx, dy) + 0.41421356 * min(dx, dy)
            if d < best:
                best = d
        return best

    inf = 1e18
    g_score = [inf] * (nl * size2d)
    parent = [-1] * (nl * size2d)
    pq: list[tuple[float, int]] = []

    for idx in src_map:
        li = idx // size2d
        rem = idx - li * size2d
        iy = rem // nx
        ix = rem - iy * nx
        g_score[idx] = 0.0
        heapq.heappush(pq, (h_func(ix, iy), idx))

    dirs = (
        (1, 0, 1.0),
        (-1, 0, 1.0),
        (0, 1, 1.0),
        (0, -1, 1.0),
        (1, 1, 1.41421356),
        (1, -1, 1.41421356),
        (-1, 1, 1.41421356),
        (-1, -1, 1.41421356),
    )

    goal_idx = -1
    expansions = 0
    while pq and expansions < max_expansions:
        f_cur, idx = heapq.heappop(pq)
        expansions += 1
        if idx in dst_map:
            goal_idx = idx
            break
        li = idx // size2d
        rem = idx - li * size2d
        iy = rem // nx
        ix = rem - iy * nx
        g_cur = g_score[idx]
        if f_cur > g_cur + h_func(ix, iy) + 1e-6:
            continue

        hard_l = hard[li]
        soft_l = soft[li]
        for dx, dy, dc in dirs:
            nx_i = ix + dx
            ny_i = iy + dy
            if not (0 <= nx_i < nx and 0 <= ny_i < ny):
                continue
            cell = ny_i * nx + nx_i
            in_end = (nx_i, ny_i) in clear_cells
            if hard_l[cell] and not in_end:
                continue
            extra = 0.0
            bnet = soft_l[cell]
            if bnet != 0 and not in_end:
                if not allow_soft or bnet in locked_nets:
                    continue
                sz = net_track_counts.get(bnet, 5) if net_track_counts else 5
                extra = 55.0 + min(sz, 80) * 1.2
            nidx = li * size2d + cell
            ng = g_cur + dc + extra
            if ng < g_score[nidx]:
                g_score[nidx] = ng
                parent[nidx] = idx
                heapq.heappush(pq, (ng + h_func(nx_i, ny_i), nidx))

        cell_here = iy * nx + ix
        if not via_block[cell_here] and idx not in src_map:
            for nli in range(nl):
                if nli == li:
                    continue
                if hard[nli][cell_here]:
                    continue
                extra = 0.0
                bnet = soft[nli][cell_here]
                if bnet != 0:
                    if not allow_soft or bnet in locked_nets:
                        continue
                    sz = net_track_counts.get(bnet, 5) if net_track_counts else 5
                    extra = 55.0 + min(sz, 80) * 1.2
                nidx = nli * size2d + cell_here
                ng = g_cur + via_cost + extra
                if ng < g_score[nidx]:
                    g_score[nidx] = ng
                    parent[nidx] = idx
                    heapq.heappush(pq, (ng + h_func(ix, iy), nidx))

    if goal_idx < 0:
        return None, Counter(), []

    raw_idxs: list[int] = []
    cur = goal_idx
    while cur >= 0:
        raw_idxs.append(cur)
        cur = parent[cur]
    raw_idxs.reverse()

    start_anchor = src_map[raw_idxs[0]]
    end_anchor = dst_map[raw_idxs[-1]]

    raw_cells: list[tuple[int, int, int]] = []
    for idx in raw_idxs:
        li = idx // size2d
        rem = idx - li * size2d
        iy = rem // nx
        ix = rem - iy * nx
        raw_cells.append((ix, iy, li + 1))

    blockers: Counter = Counter()
    conflict_pts: list[tuple[float, float, int]] = []
    if allow_soft:
        for ix, iy, hl in raw_cells:
            bnet = soft[hl - 1][iy * nx + ix]
            if bnet != 0:
                blockers[bnet] += 1
                conflict_pts.append((x0 + (ix + 0.5) * step, y0 + (iy + 0.5) * step, hl))

    # Build clean simplified waypoints:
    # Keep ONLY layer-change points + major turn points (>= 2.0mm spacing) so PNS
    # walkaround/shove can draw smooth octilinear paths without micro-waypoint stalls!
    waypoints: list[tuple[float, float, int]] = [start_anchor]
    for k in range(1, len(raw_cells) - 1):
        px, py, pl = raw_cells[k - 1]
        cx, cy, cl_ = raw_cells[k]
        nx_, ny_, nl_ = raw_cells[k + 1]
        if cl_ != pl or nl_ != cl_:
            wx = x0 + (cx + 0.5) * step
            wy = y0 + (cy + 0.5) * step
            waypoints.append((wx, wy, cl_))
            continue
        d1 = (cx - px, cy - py)
        d2 = (nx_ - cx, ny_ - cy)
        if d1 != d2:
            wx = x0 + (cx + 0.5) * step
            wy = y0 + (cy + 0.5) * step
            lx, ly, ll = waypoints[-1]
            if ll != cl_ or math.hypot(wx - lx, wy - ly) >= 2.2:
                waypoints.append((wx, wy, cl_))
    waypoints.append(end_anchor)
    return waypoints, blockers, conflict_pts


def _find_new_copper_anchor(
    engine: KiCadEngine,
    net_code: int,
    target_xy: tuple[float, float],
    target_layer: int,
    prev_track_uuids: set[str],
    prev_via_uuids: set[str],
    *,
    prefer_via: bool = False,
) -> tuple[float, float] | None:
    """Locate the ACTUAL committed via center or track endpoint nearest `target_xy`."""
    if prefer_via:
        new_vias = [v for v in engine.get_vias() if v.net_code == net_code and v.uuid not in prev_via_uuids]
        if new_vias:
            best = min(new_vias, key=lambda v: math.hypot(v.x_mm - target_xy[0], v.y_mm - target_xy[1]))
            return best.x_mm, best.y_mm

    # Otherwise check newly added tracks on target_layer
    b_layer = engine.layer_map.human_to_board(target_layer)
    best_pt = None
    best_d = 1e9
    for t in engine.get_tracks():
        if t.net_code != net_code or t.layer != b_layer or t.uuid in prev_track_uuids:
            continue
        for px, py in ((t.x1_mm, t.y1_mm), (t.x2_mm, t.y2_mm)):
            d = math.hypot(px - target_xy[0], py - target_xy[1])
            if d < best_d:
                best_d = d
                best_pt = (px, py)
    return best_pt


def _execute_waypoints_pns(
    engine: KiCadEngine,
    net_code: int,
    waypoints: list[tuple[float, float, int]],
    mode: int,
    via_dia: float,
    *,
    override_width: float | None = None,
    override_via_dia: float | None = None,
    override_via_drill: float | None = None,
    allow_finish_fallback: bool = False,
) -> bool:
    """Execute a multi-layer waypoint chain in KiCad PNS using exact committed-head tracking.

    Fixes two critical bugs from v1:
      1. `arrive_tol_mm = max(via_dia * 0.65, 0.55)` so 0.8mm+ vias are never falsely
         rejected as stuck (matching PCBWorld action.py's via-radius tolerance rule).
      2. After every committed via or intermediate segment, queries the ACTUAL placed
         via/track coordinates from KiCad before starting the next segment, instead of
         passing the quantized grid cell center.
    """
    if len(waypoints) < 2:
        return False
    _ensure_idle(engine)
    engine.set_routing_mode(mode)
    eff_vd = override_via_dia if override_via_dia is not None else via_dia
    via_tol = max(eff_vd * 0.75, 0.55)
    line_tol = max(eff_vd * 0.65, 0.65)

    def _apply_overrides() -> None:
        if override_width is not None:
            engine.set_track_width(override_width)
        if override_via_dia is not None:
            engine.set_via_diameter(override_via_dia)
        if override_via_drill is not None:
            engine.set_via_drill(override_via_drill)

    # Collapse waypoints into legs: (target_x, target_y, target_layer, is_via_to_layer)
    legs: list[tuple[float, float, int, int | None]] = []
    cur_l = waypoints[0][2]
    i = 1
    while i < len(waypoints):
        wx, wy, wl = waypoints[i]
        if wl != cur_l:
            # Layer change at (wx, wy) from cur_l -> wl
            legs.append((wx, wy, cur_l, wl))
            cur_l = wl
            i += 1
        elif (
            i + 1 < len(waypoints)
            and waypoints[i + 1][2] != cur_l
            and math.hypot(waypoints[i + 1][0] - wx, waypoints[i + 1][1] - wy) <= 0.8
        ):
            nxt_l = waypoints[i + 1][2]
            legs.append((wx, wy, cur_l, nxt_l))
            cur_l = nxt_l
            i += 2
        else:
            legs.append((wx, wy, cur_l, None))
            i += 1

    head_x, head_y, head_l = waypoints[0]
    try:
        for leg_idx, (wx, wy, leg_l, via_to_layer) in enumerate(legs):
            is_last = leg_idx == len(legs) - 1
            _ensure_idle(engine)
            engine.set_routing_mode(mode)
            if not engine.start_route(head_x, head_y, head_l):
                return False
            _apply_overrides()

            prev_t = {t.uuid for t in engine.get_tracks() if t.net_code == net_code}
            prev_v = {v.uuid for v in engine.get_vias() if v.net_code == net_code}

            if via_to_layer is not None:
                # Route to (wx, wy) on head_l and place a through-via -> continue on via_to_layer
                via_placed = False
                # Try exact spot + 4 small jitter offsets if pad/obstacle clips the grid center
                offsets = ((0.0, 0.0), (0.4, 0.0), (-0.4, 0.0), (0.0, 0.4), (0.0, -0.4))
                for ox, oy in offsets:
                    vx, vy = wx + ox, wy + oy
                    if engine.pad_block_reason(vx, vy, item_radius_mm=eff_vd * 0.5, for_via=True):
                        continue
                    if not engine.is_routing():
                        if not engine.start_route(head_x, head_y, head_l):
                            break
                        _apply_overrides()
                    v_before = engine.get_via_count()
                    engine.set_via_placement(True)
                    ok = engine.fix_route(
                        vx,
                        vy,
                        force_finish=True,
                        reject_if_stuck=True,
                        arrive_tol_mm=via_tol,
                        require_via=True,
                    )
                    if engine.is_routing():
                        engine.set_via_placement(False)
                        engine.cancel_route()
                    if ok and engine.get_via_count() > v_before:
                        via_placed = True
                        break
                if not via_placed:
                    _ensure_idle(engine)
                    return False
                actual = _find_new_copper_anchor(
                    engine, net_code, (wx, wy), head_l, prev_t, prev_v, prefer_via=True
                )
                if actual is None:
                    return False
                head_x, head_y = actual
                head_l = via_to_layer
            else:
                # Same-layer route leg
                ok = engine.fix_route(
                    wx,
                    wy,
                    force_finish=True,
                    reject_if_stuck=is_last,
                    expected_layer=head_l,
                    arrive_tol_mm=line_tol,
                )
                if not ok:
                    if is_last and allow_finish_fallback:
                        # Try finish() from current head as a fallback to snap into target pad
                        _ensure_idle(engine)
                        if engine.start_route(head_x, head_y, head_l):
                            _apply_overrides()
                            if engine.finish(max_attempts=2):
                                _ensure_idle(engine)
                                return True
                    _ensure_idle(engine)
                    return False
                _ensure_idle(engine)
                if not is_last:
                    actual = _find_new_copper_anchor(
                        engine, net_code, (wx, wy), head_l, prev_t, prev_v, prefer_via=False
                    )
                    if actual is not None:
                        head_x, head_y = actual
                    else:
                        head_x, head_y = wx, wy
        _ensure_idle(engine)
        return True
    except Exception:
        _ensure_idle(engine)
        return False


def _attempt_direct_cluster_pns(
    engine: KiCadEngine,
    cache: BoardGeometryCache,
    edge,
    c1: list[tuple[float, float, int]],
    c2: list[tuple[float, float, int]],
    baseline_non_unconn_err: int,
) -> bool:
    """Tier 0: fast single-layer PNS across top closest cluster-to-cluster anchor pairs."""
    pairs = _closest_cluster_pairs(c1, c2, k=8)
    engine.build_connectivity()
    u0 = engine.get_unrouted_count()
    cp = engine.checkpoint()
    best_cp = None
    best_sc = None
    try:
        for _, p1, p2 in pairs:
            # Same-layer direct fix_route
            if p1[2] == p2[2]:
                for mode in (2, 1):
                    for (sx, sy, sl, dx, dy) in (
                        (p1[0], p1[1], p1[2], p2[0], p2[1]),
                        (p2[0], p2[1], p2[2], p1[0], p1[1]),
                    ):
                        engine.restore_incremental(cp)
                        _ensure_idle(engine)
                        engine.set_routing_mode(mode)
                        if not engine.start_route(sx, sy, sl):
                            continue
                        if not engine.fix_route(
                            dx, dy, force_finish=True, reject_if_stuck=True,
                            expected_layer=sl, arrive_tol_mm=0.35,
                        ):
                            _ensure_idle(engine)
                            continue
                        _ensure_idle(engine)
                        m_now = measure(engine, incremental=True)
                        if (
                            m_now["unrouted_edges"] < u0
                            and m_now["non_unconnected_errors"] <= baseline_non_unconn_err
                        ):
                            sc = score_tuple(m_now)
                            if best_sc is None or sc < best_sc:
                                if best_cp is not None:
                                    engine.release_checkpoint(best_cp)
                                best_sc = sc
                                best_cp = engine.checkpoint()
                                if mode == 2 and m_now["dangling_violations"] == 0:
                                    engine.restore_incremental(best_cp)
                                    return True
            # Also try finish() from both anchors on top 4 pairs
            if len(pairs) <= 4 or p1 == pairs[0][1]:
                for sx, sy, sl in (p1, p2):
                    for mode in (2, 1):
                        engine.restore_incremental(cp)
                        _ensure_idle(engine)
                        engine.set_routing_mode(mode)
                        if not engine.start_route(sx, sy, sl):
                            continue
                        if not engine.finish():
                            _ensure_idle(engine)
                            continue
                        _ensure_idle(engine)
                        m_now = measure(engine, incremental=True)
                        if (
                            m_now["unrouted_edges"] < u0
                            and m_now["non_unconnected_errors"] <= baseline_non_unconn_err
                        ):
                            sc = score_tuple(m_now)
                            if best_sc is None or sc < best_sc:
                                if best_cp is not None:
                                    engine.release_checkpoint(best_cp)
                                best_sc = sc
                                best_cp = engine.checkpoint()
                                if mode == 2 and m_now["dangling_violations"] == 0:
                                    engine.restore_incremental(best_cp)
                                    return True
        if best_cp is not None:
            engine.restore_incremental(best_cp)
            return True
        engine.restore_incremental(cp)
        return False
    finally:
        engine.release_checkpoint(cp)
        if best_cp is not None:
            engine.release_checkpoint(best_cp)


def _attempt_multilayer_cluster_guided(
    engine: KiCadEngine,
    cache: BoardGeometryCache,
    edge,
    c1: list[tuple[float, float, int]],
    c2: list[tuple[float, float, int]],
    tracks: list,
    vias: list,
    baseline_non_unconn_err: int,
    *,
    grid: dict | None = None,
) -> tuple[bool, dict]:
    """Tier 1: Multi-source/multi-target cluster 2.5D A* -> exact-head PNS execution."""
    if grid is None:
        grid = _build_local_grid(cache, edge.net_code, c1, c2, tracks, vias)
    vd = grid["via_dia"]

    engine.build_connectivity()
    u0 = engine.get_unrouted_count()
    cp = engine.checkpoint()
    try:
        # 1a. Multi-source / multi-target obstacle-free 2.5D A* (try both directions + two via costs)
        for (src_c, dst_c) in ((c1, c2), (c2, c1)):
            for via_c in (16.0, 4.0):
                wps, _, _ = _astar_25d_clusters(
                    grid, src_c, dst_c, allow_soft=False, via_cost=via_c
                )
                if not wps:
                    continue
                for mode in (2, 1):
                    engine.restore_incremental(cp)
                    if _execute_waypoints_pns(engine, edge.net_code, wps, mode, vd):
                        m_now = measure(engine, incremental=True)
                        if (
                            m_now["unrouted_edges"] < u0
                            and m_now["non_unconnected_errors"] <= baseline_non_unconn_err
                        ):
                            return True, grid
                # Only retry with low via_cost if first path failed to execute
                if via_c == 16.0 and wps and len({w[2] for w in wps}) > 1:
                    break

        # 1b. Direct 1-via and 2-via bridge search for top-3 closest cluster pairs
        if cache.n_layers >= 2:
            x0, y0, step = grid["x0"], grid["y0"], grid["step"]
            nx, ny = grid["nx"], grid["ny"]
            via_block = grid["via_block"]
            hard = grid["hard"]
            soft = grid["soft"]

            def nearest_free_via(ax: float, ay: float, need_layers: tuple[int, int]) -> tuple[float, float] | None:
                cix = max(1, min(nx - 2, int((ax - x0) / step)))
                ciy = max(1, min(ny - 2, int((ay - y0) / step)))
                for r in range(0, 10):
                    best_pt = None
                    best_d = 1e9
                    for dy in range(-r, r + 1):
                        for dx in range(-r, r + 1):
                            if abs(dx) != r and abs(dy) != r:
                                continue
                            ix, iy = cix + dx, ciy + dy
                            if not (0 <= ix < nx and 0 <= iy < ny):
                                continue
                            cell = iy * nx + ix
                            if via_block[cell]:
                                continue
                            if all(
                                not hard[l - 1][cell] and soft[l - 1][cell] == 0
                                for l in need_layers
                            ):
                                wx = x0 + (ix + 0.5) * step
                                wy = y0 + (iy + 0.5) * step
                                d = math.hypot(wx - ax, wy - ay)
                                if d < best_d:
                                    best_d = d
                                    best_pt = (wx, wy)
                    if best_pt is not None:
                        return best_pt
                return None

            for _, p1, p2 in _closest_cluster_pairs(c1, c2, k=3):
                sx, sy, sl = p1
                dx, dy, dl = p2
                if sl != dl:
                    # 1-via bridge between different layers
                    for frac in (0.15, 0.5, 0.85):
                        ax = sx + frac * (dx - sx)
                        ay = sy + frac * (dy - sy)
                        vpt = nearest_free_via(ax, ay, (sl, dl))
                        if vpt is None:
                            continue
                        wps = [(sx, sy, sl), (vpt[0], vpt[1], sl), (vpt[0], vpt[1], dl), (dx, dy, dl)]
                        for mode in (2, 1):
                            engine.restore_incremental(cp)
                            if _execute_waypoints_pns(engine, edge.net_code, wps, mode, vd):
                                m_now = measure(engine, incremental=True)
                                if (
                                    m_now["unrouted_edges"] < u0
                                    and m_now["non_unconnected_errors"] <= baseline_non_unconn_err
                                ):
                                    return True, grid
                else:
                    # 2-via overpass jump onto another copper layer
                    for mid_l in range(1, cache.n_layers + 1):
                        if mid_l == sl:
                            continue
                        v1 = nearest_free_via(sx + 0.15 * (dx - sx), sy + 0.15 * (dy - sy), (sl, mid_l))
                        v2 = nearest_free_via(sx + 0.85 * (dx - sx), sy + 0.85 * (dy - sy), (sl, mid_l))
                        if v1 is None or v2 is None or math.hypot(v1[0] - v2[0], v1[1] - v2[1]) < 0.8:
                            continue
                        wps = [
                            (sx, sy, sl),
                            (v1[0], v1[1], sl),
                            (v1[0], v1[1], mid_l),
                            (v2[0], v2[1], mid_l),
                            (v2[0], v2[1], sl),
                            (dx, dy, sl),
                        ]
                        for mode in (2, 1):
                            engine.restore_incremental(cp)
                            if _execute_waypoints_pns(engine, edge.net_code, wps, mode, vd):
                                m_now = measure(engine, incremental=True)
                                if (
                                    m_now["unrouted_edges"] < u0
                                    and m_now["non_unconnected_errors"] <= baseline_non_unconn_err
                                ):
                                    return True, grid

        engine.restore_incremental(cp)
        return False, grid
    finally:
        engine.release_checkpoint(cp)


def _route_edge_any(
    engine: KiCadEngine,
    cache: BoardGeometryCache,
    edge,
    baseline_non_unconn_err: int,
) -> tuple[bool, dict | None, list, list]:
    """Try Tier 0 (cluster direct PNS) then Tier 1 (multi-source 2.5D A* guided PNS)."""
    vias = engine.get_vias()
    c1, c2 = _get_edge_clusters(engine, cache, edge, vias)
    if _attempt_direct_cluster_pns(engine, cache, edge, c1, c2, baseline_non_unconn_err):
        return True, None, c1, c2
    tracks = engine.get_tracks()
    ok, grid = _attempt_multilayer_cluster_guided(
        engine, cache, edge, c1, c2, tracks, vias, baseline_non_unconn_err
    )
    return ok, grid, c1, c2


def _route_all_edges_of_net(
    engine: KiCadEngine,
    cache: BoardGeometryCache,
    net_code: int,
    baseline_non_unconn_err: int,
    *,
    max_edges: int = 30,
) -> bool:
    """Attempt to completely route all currently unrouted ratsnest edges of `net_code`."""
    for _ in range(max_edges):
        engine.build_connectivity()
        edges = [e for e in engine.get_ratsnest() if e.net_code == net_code]
        if not edges:
            return True
        edges.sort(key=lambda e: math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm))
        progressed = False
        for e in edges[:6]:
            ok, _, _, _ = _route_edge_any(engine, cache, e, baseline_non_unconn_err)
            if ok:
                progressed = True
                break
        if not progressed:
            return False
    engine.build_connectivity()
    return not any(e.net_code == net_code for e in engine.get_ratsnest())


def _identify_blocking_nets(
    cache: BoardGeometryCache,
    edge,
    c1: list[tuple[float, float, int]],
    c2: list[tuple[float, float, int]],
    tracks: list,
    vias: list,
    grid: dict | None,
    locked_nets: frozenset[int],
) -> tuple[list[int], list[int], list[tuple[float, float, int]], Counter]:
    """Identify minimal blocking net set via soft-obstacle cluster 2.5D A* + local proximity."""
    net_counts: Counter = Counter(t.net_code for t in tracks if t.net_code > 0)

    # Use tight_pads=True grid if needed so fine-pitch IC pins never block min-cut discovery!
    if grid is None:
        grid = _build_local_grid(cache, edge.net_code, c1, c2, tracks, vias, tight_pads=True)

    _, path_blockers, conflict_pts = _astar_25d_clusters(
        grid,
        c1,
        c2,
        allow_soft=True,
        net_track_counts=net_counts,
        locked_nets=locked_nets,
        via_cost=14.0,
    )
    if not path_blockers:
        # Retry with zero pad halo to guarantee finding soft blockers through fine-pitch regions
        tight_grid = _build_local_grid(cache, edge.net_code, c1, c2, tracks, vias, tight_pads=True)
        _, path_blockers, conflict_pts = _astar_25d_clusters(
            tight_grid,
            c1,
            c2,
            allow_soft=True,
            net_track_counts=net_counts,
            locked_nets=locked_nets,
            via_cost=10.0,
        )

    # Local proximity around top-3 closest anchor pairs (3.0mm radius)
    prox: Counter = Counter()
    probe_pts = [(edge.x1_mm, edge.y1_mm), (edge.x2_mm, edge.y2_mm)]
    for _, p1, p2 in _closest_cluster_pairs(c1, c2, k=3):
        probe_pts.append((p1[0], p1[1]))
        probe_pts.append((p2[0], p2[1]))
    for t in tracks:
        if t.net_code == edge.net_code or t.net_code <= 0 or t.net_code in locked_nets:
            continue
        d = min(_dist_point_to_segment(px, py, t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm) for px, py in probe_pts)
        if d <= 3.0:
            prox[t.net_code] += max(1, int(round((3.0 - d) * 4)))
    for v in vias:
        if v.net_code == edge.net_code or v.net_code <= 0 or v.net_code in locked_nets:
            continue
        d = min(math.hypot(px - v.x_mm, py - v.y_mm) for px, py in probe_pts)
        if d <= 3.0:
            prox[v.net_code] += max(1, int(round((3.0 - d) * 4)))

    min_cut = [
        n
        for n, _ in path_blockers.most_common()
        if n != edge.net_code and n not in locked_nets
    ]
    all_cands = set(min_cut) | {n for n, _ in prox.most_common(12)}
    ranked = sorted(
        all_cands,
        key=lambda n: (
            0 if n in path_blockers else 1,
            net_counts.get(n, 999),
            -path_blockers.get(n, 0),
            -prox.get(n, 0),
        ),
    )
    return min_cut, ranked, conflict_pts, net_counts


def _delete_local_copper_of_net(
    engine: KiCadEngine,
    net_code: int,
    center_pts: list[tuple[float, float]],
    radius_mm: float = 3.5,
) -> int:
    """Surgical local segment/via rip-up for large nets (e.g. GND/+3V3) instead of whole-net wipe."""
    removed = 0
    tracks = [t for t in engine.get_tracks() if t.net_code == net_code]
    for t in tracks:
        d = min(
            _dist_point_to_segment(cx, cy, t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm)
            for cx, cy in center_pts
        )
        if d <= radius_mm:
            hl = engine.layer_map.board_to_human(t.layer)
            if hl is not None and engine.delete_track_near(
                t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, hl, net_code, tol_mm=0.15
            ):
                removed += 1
    vias = [v for v in engine.get_vias() if v.net_code == net_code]
    for v in vias:
        d = min(math.hypot(cx - v.x_mm, cy - v.y_mm) for cx, cy in center_pts)
        if d <= radius_mm:
            if engine.delete_via_near(v.x_mm, v.y_mm, net_code, tol_mm=0.15):
                removed += 1
    if removed > 0:
        engine.build_connectivity()
    return removed


def _try_cleanup(engine: KiCadEngine, *, net_codes=None) -> bool:
    """Apply CLEANUP_FINALIZE guarded by a checkpoint so connectivity never worsens."""
    _ensure_idle(engine)
    before = measure(engine, incremental=True)
    cp = engine.checkpoint()
    try:
        res = engine.cleanup_tracks(dry_run=False, net_codes=net_codes, **CLEANUP_FINALIZE)
        if not res.changed:
            return False
        after = measure(engine, incremental=True)
        if (
            after["unrouted_edges"] <= before["unrouted_edges"]
            and after["non_unconnected_errors"] <= before["non_unconnected_errors"]
            and after["drc_errors_and_promoted"] <= before["drc_errors_and_promoted"]
        ):
            return True
        engine.restore_incremental(cp)
        return False
    finally:
        engine.release_checkpoint(cp)


def _conflict_directed_ripup_for_edge(
    engine: KiCadEngine,
    cache: BoardGeometryCache,
    edge,
    c1: list[tuple[float, float, int]],
    c2: list[tuple[float, float, int]],
    grid: dict | None,
    baseline_non_unconn_err: int,
    locked_nets: frozenset[int],
    deadline: float,
    *,
    max_depth: int = 2,
    depth: int = 0,
    taboo_nets: frozenset[int] = frozenset(),
) -> dict | None:
    """Selective macro-action search at the failure frontier for one blocked edge.

    Uses whole-net rip-up for normal nets (<= 45 tracks) and SURGICAL LOCAL
    SEGMENT RIP-UP for large power/bus nets (> 45 tracks) so huge GND/+3V3
    trees stay intact except right at the conflict crossing!
    """
    if time.monotonic() >= deadline:
        return None

    tracks = engine.get_tracks()
    vias = engine.get_vias()
    eff_locked = locked_nets | taboo_nets
    min_cut, ranked, conflict_pts, net_counts = _identify_blocking_nets(
        cache, edge, c1, c2, tracks, vias, grid, eff_locked
    )
    if not ranked:
        return None

    local_centers = [(x, y) for x, y, _ in conflict_pts[:20]] or [
        (edge.x1_mm, edge.y1_mm),
        (edge.x2_mm, edge.y2_mm),
    ]

    rip_sets: list[list[int]] = []
    seen_sets: set[frozenset[int]] = set()

    def add_set(s: Iterable[int]) -> None:
        lst = list(dict.fromkeys(s))
        fs = frozenset(lst)
        if lst and fs not in seen_sets and len(lst) <= 4:
            seen_sets.add(fs)
            rip_sets.append(lst)

    # 1. Singletons of top blockers
    for b in ranked[:8]:
        add_set([b])
    # 2. Exact min-cut set (size 2..4)
    if 2 <= len(min_cut) <= 4:
        add_set(min_cut)
    # 3. Top pairs among top 6 blockers
    top_pair_pool = ranked[:6]
    for i in range(len(top_pair_pool)):
        for j in range(i + 1, len(top_pair_pool)):
            add_set([top_pair_pool[i], top_pair_pool[j]])
            if len(rip_sets) >= 18:
                break
        if len(rip_sets) >= 18:
            break

    before = measure(engine, incremental=True)
    before_sc = score_tuple(before)
    cp_base = engine.checkpoint()
    best_cp = None
    best_sc = before_sc
    best_info = None

    try:
        for rip_list in rip_sets:
            if time.monotonic() >= deadline:
                break
            engine.restore_incremental(cp_base)
            _ensure_idle(engine)

            # Surgical local rip for giant power nets (>45 tracks); full rip for smaller nets
            full_rip = [n for n in rip_list if net_counts.get(n, 0) <= 45]
            local_rip = [n for n in rip_list if net_counts.get(n, 0) > 45]
            removed = 0
            if full_rip:
                removed += engine.delete_routing_of_nets(full_rip)
            for ln in local_rip:
                removed += _delete_local_copper_of_net(engine, ln, local_centers, radius_mm=4.0)
            if removed <= 0:
                continue

            # Route the previously blocked edge FIRST
            ok_u, _, _, _ = _route_edge_any(engine, cache, edge, baseline_non_unconn_err)
            if not ok_u:
                continue

            engine.lock_net(edge.net_code, True)
            try:
                orders = [rip_list]
                if len(rip_list) == 2:
                    orders.append([rip_list[1], rip_list[0]])

                cp_after_u = engine.checkpoint()
                try:
                    for order in orders:
                        if time.monotonic() >= deadline:
                            break
                        engine.restore_incremental(cp_after_u)
                        all_reconnected = True
                        for bnet in order:
                            if not _route_all_edges_of_net(
                                engine, cache, bnet, baseline_non_unconn_err
                            ):
                                if depth + 1 < max_depth and time.monotonic() < deadline:
                                    engine.build_connectivity()
                                    rem_edges = [
                                        e for e in engine.get_ratsnest() if e.net_code == bnet
                                    ]
                                    if rem_edges:
                                        sub_vias = engine.get_vias()
                                        sc1, sc2 = _get_edge_clusters(engine, cache, rem_edges[0], sub_vias)
                                        sub_ok = _conflict_directed_ripup_for_edge(
                                            engine,
                                            cache,
                                            rem_edges[0],
                                            sc1,
                                            sc2,
                                            None,
                                            baseline_non_unconn_err,
                                            locked_nets,
                                            min(deadline, time.monotonic() + 8.0),
                                            max_depth=max_depth,
                                            depth=depth + 1,
                                            taboo_nets=taboo_nets | {edge.net_code} | set(rip_list),
                                        )
                                        if sub_ok is None:
                                            all_reconnected = False
                                            break
                                    else:
                                        continue
                                else:
                                    all_reconnected = False
                                    break
                        touched = [edge.net_code, *order]
                        _try_cleanup(engine, net_codes=touched)
                        m_cand = measure(engine, incremental=True)
                        sc = score_tuple(m_cand)
                        if (
                            m_cand["non_unconnected_errors"] <= baseline_non_unconn_err
                            and sc < best_sc
                        ):
                            if best_cp is not None:
                                engine.release_checkpoint(best_cp)
                            best_sc = sc
                            best_cp = engine.checkpoint()
                            best_info = {
                                "action": "conflict_ripup_reroute",
                                "target_net": edge.net_code,
                                "target_net_name": cache.net_names.get(edge.net_code, ""),
                                "ripped_nets": list(order),
                                "ripped_net_names": [cache.net_names.get(n, "") for n in order],
                                "local_ripped_nets": [cache.net_names.get(n, "") for n in local_rip],
                                "all_ripped_reconnected": all_reconnected,
                                "metrics": m_cand,
                            }
                            if is_clean(m_cand) or (
                                all_reconnected
                                and m_cand["unrouted_edges"] < before["unrouted_edges"]
                            ):
                                engine.lock_net(edge.net_code, False)
                                engine.release_checkpoint(best_cp)
                                best_cp = engine.checkpoint()
                                engine.restore_incremental(best_cp)
                                return best_info
                finally:
                    engine.release_checkpoint(cp_after_u)
            finally:
                engine.lock_net(edge.net_code, False)

        if best_cp is not None:
            engine.restore_incremental(best_cp)
            engine.lock_net(edge.net_code, False)
            return best_info
        engine.restore_incremental(cp_base)
        return None
    finally:
        engine.release_checkpoint(cp_base)
        if best_cp is not None:
            engine.release_checkpoint(best_cp)


def _repair_drc_violating_nets(
    engine: KiCadEngine,
    cache: BoardGeometryCache,
    locked_nets: frozenset[int],
    deadline: float,
) -> list[dict]:
    actions = []
    if _try_cleanup(engine):
        actions.append({"action": "cleanup_finalize", "metrics": measure(engine, incremental=True)})

    m_cur = measure(engine, incremental=True)
    if is_clean(m_cur) or m_cur["drc_errors_and_promoted"] == 0:
        return actions

    viols = engine.get_drc_violations()
    name_to_code = {name: code for code, name in cache.net_names.items()}
    bad_nets = []
    for v in viols:
        sev = int(v.severity)
        code = int(v.error_code)
        if (sev == SEV_ERROR or code in PROMOTED_CODES) and not _is_unconnected_violation(v):
            for nm in v.net_names:
                nc = name_to_code.get(nm)
                if nc and nc not in locked_nets and nc not in bad_nets:
                    bad_nets.append(nc)

    for nc in bad_nets[:6]:
        if time.monotonic() >= deadline:
            break
        before = measure(engine, incremental=True)
        cp = engine.checkpoint()
        try:
            engine.delete_routing_of_nets([nc])
            if _route_all_edges_of_net(engine, cache, nc, before["non_unconnected_errors"]):
                _try_cleanup(engine, net_codes=[nc])
                after = measure(engine, incremental=True)
                if score_tuple(after) < score_tuple(before):
                    actions.append(
                        {
                            "action": "reroute_drc_net",
                            "net": nc,
                            "net_name": cache.net_names.get(nc, ""),
                            "metrics": after,
                        }
                    )
                    continue
            engine.restore_incremental(cp)
        finally:
            engine.release_checkpoint(cp)
    return actions


def solve_board(
    input_path: Path,
    output_path: Path,
    *,
    project_path: Path | None = None,
    time_budget_s: float = 90.0,
    max_rounds: int = 35,
    lock_net_names: list[str] | None = None,
    optimize_final: bool = True,
) -> dict:
    """Run Conflict-Directed Rip-Up & Selective Search (v2) on a partially routed board."""
    started = time.monotonic()
    deadline = started + time_budget_s
    engine = KiCadEngine.for_board_file(
        str(input_path),
        project_path=str(project_path) if project_path else None,
    )
    decisions: list[dict] = []
    try:
        cache = BoardGeometryCache(engine)
        name_to_code = {name: code for code, name in cache.net_names.items()}
        locked_nets = frozenset(
            name_to_code[nm] for nm in (lock_net_names or []) if nm in name_to_code
        )
        for nc in locked_nets:
            engine.lock_net(nc, True)

        initial = measure(engine, incremental=False)
        current = initial
        baseline_non_unconn = initial["non_unconnected_errors"]

        # Stage 0: Clean up stray dangling tracks/vias left by prior router
        if _try_cleanup(engine):
            current = measure(engine, incremental=True)
            decisions.append({"action": "pre_cleanup_finalize", "metrics": current})

        failed_edge_keys: set[tuple] = set()
        for round_idx in range(max_rounds):
            if is_clean(current) or time.monotonic() >= deadline:
                break
            engine.build_connectivity()
            ratsnest = list(engine.get_ratsnest())
            if not ratsnest:
                break

            ratsnest.sort(key=lambda e: math.hypot(e.x2_mm - e.x1_mm, e.y2_mm - e.y1_mm))

            round_progress = False
            guided_cache: dict[tuple, tuple[dict | None, list, list]] = {}
            for edge in ratsnest:
                if time.monotonic() >= deadline:
                    break
                ekey = (
                    edge.net_code,
                    round(edge.x1_mm, 2),
                    round(edge.y1_mm, 2),
                    round(edge.x2_mm, 2),
                    round(edge.y2_mm, 2),
                )
                ok, grid, c1, c2 = _route_edge_any(engine, cache, edge, baseline_non_unconn)
                if ok:
                    _try_cleanup(engine, net_codes=[edge.net_code])
                    current = measure(engine, incremental=True)
                    decisions.append(
                        {
                            "action": "direct_or_guided_multilayer",
                            "round": round_idx,
                            "net": edge.net_code,
                            "net_name": cache.net_names.get(edge.net_code, ""),
                            "metrics": current,
                        }
                    )
                    round_progress = True
                    failed_edge_keys.clear()
                    break
                guided_cache[ekey] = (grid, c1, c2)

            if round_progress:
                continue

            for edge in ratsnest:
                if time.monotonic() >= deadline:
                    break
                ekey = (
                    edge.net_code,
                    round(edge.x1_mm, 2),
                    round(edge.y1_mm, 2),
                    round(edge.x2_mm, 2),
                    round(edge.y2_mm, 2),
                )
                if ekey in failed_edge_keys:
                    continue
                grid, c1, c2 = guided_cache.get(ekey, (None, [], []))
                if not c1 or not c2:
                    c1, c2 = _get_edge_clusters(engine, cache, edge, engine.get_vias())
                edge_deadline = min(
                    deadline, time.monotonic() + max(15.0, (deadline - time.monotonic()) * 0.6)
                )
                info = _conflict_directed_ripup_for_edge(
                    engine,
                    cache,
                    edge,
                    c1,
                    c2,
                    grid,
                    baseline_non_unconn,
                    locked_nets,
                    edge_deadline,
                    max_depth=2,
                )
                if info is not None:
                    current = info["metrics"]
                    info["round"] = round_idx
                    decisions.append(info)
                    round_progress = True
                    failed_edge_keys.clear()
                    break
                failed_edge_keys.add(ekey)

            if not round_progress:
                break

        if time.monotonic() < deadline and not is_clean(current):
            rep_actions = _repair_drc_violating_nets(engine, cache, locked_nets, deadline)
            if rep_actions:
                decisions.extend(rep_actions)
                current = measure(engine, incremental=True)

        if _try_cleanup(engine):
            current = measure(engine, incremental=True)
            decisions.append({"action": "post_cleanup_finalize", "metrics": current})

        if optimize_final and time.monotonic() < deadline:
            cp_opt = engine.checkpoint()
            try:
                before_opt = measure(engine, incremental=False)
                replaced = engine.optimize_all_lines(passes=2)
                if replaced > 0:
                    after_opt = measure(engine, incremental=False)
                    if score_tuple(after_opt) <= score_tuple(before_opt):
                        decisions.append(
                            {
                                "action": "optimize_all_lines",
                                "lines_replaced": replaced,
                                "metrics": after_opt,
                            }
                        )
                    else:
                        engine.restore_incremental(cp_opt)
            finally:
                engine.release_checkpoint(cp_opt)

        final = measure(engine, incremental=False)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        engine.save(str(output_path))
        return {
            "input": str(input_path),
            "output": str(output_path),
            "copper_layers": cache.n_layers,
            "locked_nets": sorted(lock_net_names or []),
            "initial": initial,
            "final": final,
            "clean_pass": is_clean(final),
            "decisions": decisions,
            "elapsed_seconds": round(time.monotonic() - started, 3),
        }
    finally:
        engine.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input", type=Path)
    ap.add_argument("output", type=Path)
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--time-budget", type=float, default=90.0)
    ap.add_argument("--max-rounds", type=int, default=35)
    ap.add_argument("--lock-net", action="append", default=[])
    ap.add_argument("--no-optimize", action="store_true")
    args = ap.parse_args()
    res = solve_board(
        args.input,
        args.output,
        project_path=args.project,
        time_budget_s=args.time_budget,
        max_rounds=args.max_rounds,
        lock_net_names=args.lock_net,
        optimize_final=not args.no_optimize,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
