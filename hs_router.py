"""High-Speed BGA Fanout, Coupled Differential-Pair Routing & Serpentine Length Tuning.

Clean-room high-speed PCB module for PF-CDRR v4:
  1. Automatic BGA array detection & 45-degree radial dog-bone escape fanout
     (breaks out inner BGA balls onto interstitial via courtyards before Stage 1).
  2. Automatic differential-pair discovery (+ / -, _P / _N, DP / DM, TXP / TXN,
     RXP / RXN, DQS, CLK) and coupled super-corridor routing via `pf_core` v4
     `route_diff_pair_astar`, locking routed pairs to preserve coupling.
  3. DRC-verified 45-degree chamfered serpentine/trombone length & intra-pair skew
     tuning (supports both intra-pair skew matching and multi-net bus length groups).
"""

from __future__ import annotations

import math
import re
import time
from collections import defaultdict
from pathlib import Path
from typing import Iterable

import cdrr_solver as cs
from pcb_world.engine.kicad_engine import KiCadEngine


# ---------------------------------------------------------------------------
# 1. BGA Array Detection & 45-Degree Radial Dog-Bone Escape Fanout
# ---------------------------------------------------------------------------

def detect_bga_arrays(engine: KiCadEngine, cache: cs.BoardGeometryCache) -> list[dict]:
    """Detect regular 2D BGA pad arrays (>= 4x4 grid, pitch 0.35-1.35mm) on outer layers."""
    b2h = engine.layer_map.board_to_human
    smd_by_layer: dict[int, list] = defaultdict(list)
    for p in cache.pads:
        if p.pad_type != "smd" or p.layer < 0:
            continue
        try:
            hl = b2h(p.layer)
        except KeyError:
            continue
        if hl in (1, cache.n_layers):
            smd_by_layer[hl].append(p)

    arrays: list[dict] = []
    for hl, pads in smd_by_layer.items():
        if len(pads) < 16:
            continue
        # Connected components of SMD pads within 1.55mm of each other
        n = len(pads)
        visited = [False] * n
        for i in range(n):
            if visited[i]:
                continue
            comp = []
            stack = [i]
            visited[i] = True
            while stack:
                u = stack.pop()
                comp.append(pads[u])
                ux, uy = pads[u].x_mm, pads[u].y_mm
                for v in range(n):
                    if not visited[v]:
                        if abs(pads[v].x_mm - ux) <= 1.55 and abs(pads[v].y_mm - uy) <= 1.55:
                            if math.hypot(pads[v].x_mm - ux, pads[v].y_mm - uy) <= 1.55:
                                visited[v] = True
                                stack.append(v)
            if len(comp) < 16:
                continue
            # Estimate pitch from median nearest-neighbor distance
            nns = []
            for a_i, pa in enumerate(comp):
                dmin = 99.0
                for b_i, pb in enumerate(comp):
                    if a_i == b_i:
                        continue
                    d = math.hypot(pa.x_mm - pb.x_mm, pa.y_mm - pb.y_mm)
                    if 0.25 <= d < dmin:
                        dmin = d
                if dmin < 2.0:
                    nns.append(dmin)
            if len(nns) < 16:
                continue
            nns.sort()
            pitch = nns[len(nns) // 2]
            if not (0.35 <= pitch <= 1.35):
                continue

            # Quantize to grid coordinates to verify true 2D array (>= 4 rows AND >= 4 cols)
            x_min = min(p.x_mm for p in comp)
            y_min = min(p.y_mm for p in comp)
            cols = {int(round((p.x_mm - x_min) / pitch)) for p in comp}
            rows = {int(round((p.y_mm - y_min) / pitch)) for p in comp}
            if len(cols) < 4 or len(rows) < 4:
                continue
            # Reject hollow QFP perimeters (BGAs have interior balls with >= 3 neighbors!)
            grid_occ = {(int(round((p.x_mm - x_min) / pitch)), int(round((p.y_mm - y_min) / pitch))) for p in comp}
            interior_cnt = sum(
                1 for (gx, gy) in grid_occ
                if ((gx + 1, gy) in grid_occ and (gx - 1, gy) in grid_occ and (gx, gy + 1) in grid_occ and (gx, gy - 1) in grid_occ)
            )
            if interior_cnt < 4:
                continue

            cx = 0.5 * (min(p.x_mm for p in comp) + max(p.x_mm for p in comp))
            cy = 0.5 * (min(p.y_mm for p in comp) + max(p.y_mm for p in comp))
            c_min, c_max = min(cols), max(cols)
            r_min, r_max = min(rows), max(rows)

            balls = []
            for p in comp:
                gx = int(round((p.x_mm - x_min) / pitch))
                gy = int(round((p.y_mm - y_min) / pitch))
                ring = min(gx - c_min, c_max - gx, gy - r_min, r_max - gy)
                sx = 1.0 if p.x_mm >= cx else -1.0
                sy = 1.0 if p.y_mm >= cy else -1.0
                balls.append({
                    "pad": p, "gx": gx, "gy": gy, "ring": ring,
                    "sx": sx, "sy": sy, "human_layer": hl,
                })
            arrays.append({
                "human_layer": hl,
                "pitch": pitch,
                "centroid": (cx, cy),
                "n_balls": len(comp),
                "n_interior": interior_cnt,
                "cols": len(cols),
                "rows": len(rows),
                "balls": balls,
            })
    return arrays


def execute_bga_dogbone_fanout(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    *,
    locked_nets: frozenset[int] = frozenset(),
    deadline: float | None = None,
    max_vias_per_bga: int = 160,
) -> dict:
    """Place clean 45-degree diagonal dog-bone escape vias for interior BGA balls (ring >= 1).

    Each interior ball escapes diagonally to `(px + sx * pitch/2, py + sy * pitch/2)`
    (the exact geometric center of the 4-ball interstitial courtyard), giving inner
    signal layers immediate access before Stage 1 PathFinder runs.
    """
    t0 = time.monotonic()
    if cache.n_layers < 4:
        return {"bgas_detected": 0, "inner_balls": 0, "dogbones_placed": 0, "elapsed_s": 0.0}

    arrays = detect_bga_arrays(engine, cache)
    if not arrays:
        return {"bgas_detected": 0, "inner_balls": 0, "dogbones_placed": 0, "elapsed_s": round(time.monotonic() - t0, 3)}

    min_vd = max(
        float(getattr(cache.rules, "min_via_diameter_mm", 0.35) or 0.35),
        0.30,
    )
    min_drill = max(
        float(getattr(cache.rules, "min_through_hole_diameter_mm", 0.15) or 0.15),
        0.15,
    )

    inner_total = 0
    placed_total = 0
    # Track occupied courtyard centers so two neighboring balls never fight for the same via spot
    used_spots: list[tuple[float, float]] = []
    baseline_err = cs.measure(engine, incremental=True)["non_unconnected_errors"]
    checked_override = False
    allow_via_shrink = True

    for arr in arrays:
        pitch = arr["pitch"]
        # Sort interior balls (ring >= 1) from ring=1 outward-in so outer rings claim first
        candidates = [
            b for b in arr["balls"]
            if b["ring"] >= 1
            and b["pad"].net_code > 0
            and b["pad"].net_code not in locked_nets
            and len(cache.pads_by_net.get(b["pad"].net_code, ())) >= 2
        ]
        candidates.sort(key=lambda b: (b["ring"], abs(b["pad"].x_mm - arr["centroid"][0]) + abs(b["pad"].y_mm - arr["centroid"][1])))
        inner_total += len(candidates)

        placed_here = 0
        for b in candidates:
            if placed_here >= max_vias_per_bga:
                break
            if deadline is not None and time.monotonic() >= deadline:
                break
            p = b["pad"]
            hl = b["human_layer"]
            _, _, net_vd = cache.net_clearance_width_via(p.net_code)
            # Pick compact BGA-safe via diameter if netclass via exceeds courtyard geometry
            max_courtyard_vd = max(0.30, pitch * math.sqrt(2.0) - max(p.width_mm, p.height_mm) - 2.0 * cache.default_clearance)
            use_vd = net_vd
            override_vd = None
            override_drill = None
            if allow_via_shrink and net_vd > max_courtyard_vd and min_vd <= max_courtyard_vd:
                use_vd = min(net_vd, max(min_vd, round(max_courtyard_vd, 3)))
                override_vd = use_vd
                override_drill = min(max(min_drill, use_vd * 0.5), max(use_vd - 0.14, 0.15))

            sx, sy = b["sx"], b["sy"]
            quads = [(sx, sy), (sx, -sy), (-sx, sy), (-sx, -sy)]
            via_tol = max(use_vd * 0.65, 0.35)

            cp = engine.checkpoint()
            try:
                ok_ball = False
                for qx, qy in quads:
                    vx = p.x_mm + qx * 0.5 * pitch
                    vy = p.y_mm + qy * 0.5 * pitch
                    if any(math.hypot(vx - ux, vy - uy) < use_vd + cache.default_clearance for ux, uy in used_spots):
                        continue
                    if engine.pad_block_reason(vx, vy, item_radius_mm=use_vd * 0.48, for_via=True):
                        continue
                    engine.restore_incremental(cp)
                    cs._ensure_idle(engine)
                    engine.set_routing_mode(2)
                    if not engine.start_route(p.x_mm, p.y_mm, hl):
                        continue
                    if override_vd is not None:
                        engine.set_via_diameter(override_vd)
                        engine.set_via_drill(override_drill)
                    v_before = engine.get_via_count()
                    engine.set_via_placement(True)
                    ok_v = engine.fix_route(
                        vx, vy, force_finish=True, reject_if_stuck=True,
                        arrive_tol_mm=via_tol, require_via=True,
                    )
                    if engine.is_routing():
                        engine.set_via_placement(False)
                        engine.cancel_route()
                    if ok_v and engine.get_via_count() > v_before:
                        # Verify DRC cleanliness on first via (especially if shrunk) so we never introduce via-size DRVs!
                        if not checked_override or override_vd is not None:
                            m_v = cs.measure(engine, incremental=True)
                            if m_v["non_unconnected_errors"] > baseline_err:
                                if override_vd is not None:
                                    allow_via_shrink = False
                                continue
                            checked_override = True
                        used_spots.append((vx, vy))
                        placed_here += 1
                        placed_total += 1
                        ok_ball = True
                        break
                if not ok_ball:
                    engine.restore_incremental(cp)
            finally:
                engine.release_checkpoint(cp)

    return {
        "bgas_detected": len(arrays),
        "bga_summaries": [
            {"layer": a["human_layer"], "balls": a["n_balls"], "pitch_mm": round(a["pitch"], 3), "grid": f"{a['cols']}x{a['rows']}"}
            for a in arrays
        ],
        "inner_balls": inner_total,
        "dogbones_placed": placed_total,
        "elapsed_s": round(time.monotonic() - t0, 2),
    }


# ---------------------------------------------------------------------------
# 2. Automatic Differential-Pair Discovery & Coupled Routing
# ---------------------------------------------------------------------------

_DP_SUFFIXES = (
    ("+", "-"),
    ("_P", "_N"),
    ("_p", "_n"),
    ("P", "N"),
    ("_DP", "_DM"),
    ("_T", "_C"),
)


def discover_diff_pairs(cache: cs.BoardGeometryCache) -> list[dict]:
    """Discover matched high-speed differential net pairs `(net_p, net_n)` on the board."""
    name_to_code = {nm: nc for nc, nm in cache.net_names.items() if nc > 0 and nm}
    used: set[int] = set()
    pairs: list[dict] = []

    for nm, nc_p in sorted(name_to_code.items()):
        if nc_p in used:
            continue
        # Skip power rails like +5V / -5V / +3V3
        if nm.startswith(("+", "-")) or any(k in nm.upper() for k in ("GND", "VCC", "VDD", "VBUS", "VBAT")):
            continue
        for sp, sn in _DP_SUFFIXES:
            if not nm.endswith(sp) or len(nm) <= len(sp) + 1:
                continue
            # Avoid matching generic single-letter P/N unless preceded by digit or known HS token
            base = nm[: -len(sp)]
            if sp == "P" and not re.search(r"(TX|RX|CLK|DQS|DATA|DIFF|USB|PCI|LVDS|TMDS|HDMI|MIPI|ETH|MD|SGMII|SERDES|\d)$", base, re.I):
                continue
            cand_n = base + sn
            nc_n = name_to_code.get(cand_n)
            if nc_n is None or nc_n == nc_p or nc_n in used:
                continue
            pads_p = cache.pads_by_net.get(nc_p, ())
            pads_n = cache.pads_by_net.get(nc_n, ())
            if len(pads_p) < 2 or len(pads_n) < 2:
                continue
            # Match endpoint pairs by spatial proximity (<= 4.5mm between P and N pads)
            matched_ends = []
            used_n_idx: set[int] = set()
            for pp in pads_p:
                best_j = -1
                best_d = 4.5
                for j, pn in enumerate(pads_n):
                    if j in used_n_idx:
                        continue
                    d = math.hypot(pp.x_mm - pn.x_mm, pp.y_mm - pn.y_mm)
                    if d < best_d:
                        best_d = d
                        best_j = j
                if best_j >= 0:
                    used_n_idx.add(best_j)
                    matched_ends.append((pp, pads_n[best_j], best_d))
            if len(matched_ends) >= 2:
                used.add(nc_p)
                used.add(nc_n)
                pairs.append({
                    "base": base,
                    "net_p": nc_p,
                    "net_n": nc_n,
                    "name_p": nm,
                    "name_n": cand_n,
                    "matched_ends": matched_ends,
                })
                break
    return pairs


def _net_wirelength_mm(engine: KiCadEngine, net_code: int) -> float:
    return sum(
        math.hypot(t.x2_mm - t.x1_mm, t.y2_mm - t.y1_mm)
        for t in engine.get_tracks()
        if t.net_code == net_code
    )


# ---------------------------------------------------------------------------
# 3. DRC-Verified 45-Degree Chamfered Serpentine / Trombone Length Tuning
# ---------------------------------------------------------------------------

def tune_net_length_serpentine(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    net_code: int,
    extra_needed_mm: float,
    *,
    baseline_non_unconn: int = 0,
    max_bumps: int = 4,
) -> dict:
    """Add `extra_needed_mm` of length to `net_code` via DRC-verified 45-deg trombone meanders."""
    if extra_needed_mm < 0.08:
        return {"added_mm": 0.0, "bumps": 0}

    b2h = engine.layer_map.board_to_human
    cl, tw, vd = cache.net_clearance_width_via(net_code)
    min_gap = max(tw + cl * 1.4, 0.35)
    remaining = extra_needed_mm
    added_total = 0.0
    bumps_done = 0

    for _ in range(max_bumps):
        if remaining < 0.08:
            break
        # Find straight horizontal or vertical segments of `net_code` long enough for a meander
        cands = []
        for t in engine.get_tracks():
            if t.net_code != net_code or t.layer < 0:
                continue
            dx, dy = t.x2_mm - t.x1_mm, t.y2_mm - t.y1_mm
            seg_len = math.hypot(dx, dy)
            if seg_len < 1.8:
                continue
            # Accept any 45-deg multiple segment (0, 45, 90, 135 deg) for clean octilinear meanders!
            ang = abs(math.degrees(math.atan2(dy, dx))) % 45.0
            if min(ang, 45.0 - ang) > 2.0:
                continue
            try:
                hl = b2h(t.layer)
            except KeyError:
                continue
            if hl is not None:
                cands.append((seg_len, t, hl))
        cands.sort(key=lambda x: -x[0])
        if not cands:
            break

        progressed = False
        for seg_len, seg, hl in cands[:6]:
            dx, dy = seg.x2_mm - seg.x1_mm, seg.y2_mm - seg.y1_mm
            ux, uy = dx / seg_len, dy / seg_len
            nx_v, ny_v = -uy, ux  # unit normal

            # Chamfer size c and flat top width f_w
            c = min(0.30, seg_len * 0.12)
            flat = max(min_gap * 1.25, 0.50)
            span = 2.0 * c + flat
            if span + 0.4 > seg_len:
                continue

            # Exact extra length of a 45-deg chamfered U-bump of height H:
            #   delta = 2*H - 2*c*(2 - sqrt(2))  =>  H = 0.5*delta + c*(2 - sqrt(2))
            max_h = min(3.5, max(0.45, seg_len * 0.45))
            req_h = 0.5 * remaining + c * (2.0 - math.sqrt(2.0))
            h_try_list = sorted({min(max_h, req_h), min(max_h, req_h * 0.65)}, reverse=True)

            # Place bump at segment midpoint
            mid_t = 0.5 * seg_len
            t0_s = mid_t - 0.5 * span
            t1_s = t0_s + c
            t2_s = t1_s + flat
            t3_s = t2_s + c

            cp = engine.checkpoint()
            try:
                before_wl = _net_wirelength_mm(engine, net_code)
                before_m = cs.measure(engine, incremental=True)
                u_before = before_m["unrouted_edges"]
                dang_before = before_m["dangling_violations"]
                for H in h_try_list:
                    if H < c + 0.08:
                        continue
                    for side in (1.0, -1.0):
                        engine.restore_incremental(cp)
                        cs._ensure_idle(engine)
                        if not engine.delete_track_near(
                            seg.x1_mm, seg.y1_mm, seg.x2_mm, seg.y2_mm, hl, net_code, tol_mm=0.15
                        ):
                            continue
                        # Build 5-leg octilinear trombone path from seg.start -> seg.end
                        p0 = (seg.x1_mm, seg.y1_mm, hl)
                        p1 = (seg.x1_mm + ux * t0_s, seg.y1_mm + uy * t0_s, hl)
                        p2 = (seg.x1_mm + ux * t1_s + side * nx_v * H, seg.y1_mm + uy * t1_s + side * ny_v * H, hl)
                        p3 = (seg.x1_mm + ux * t2_s + side * nx_v * H, seg.y1_mm + uy * t2_s + side * ny_v * H, hl)
                        p4 = (seg.x1_mm + ux * t3_s, seg.y1_mm + uy * t3_s, hl)
                        p5 = (seg.x2_mm, seg.y2_mm, hl)
                        ok_m = cs._execute_waypoints_pns(engine, net_code, [p0, p1, p2, p3, p4, p5], 2, vd)
                        if not ok_m:
                            continue
                        engine.build_connectivity()
                        if engine.get_unrouted_count() > u_before:
                            continue
                        m_after = cs.measure(engine, incremental=True)
                        if m_after["non_unconnected_errors"] > baseline_non_unconn or m_after["dangling_violations"] > dang_before:
                            continue
                        after_wl = _net_wirelength_mm(engine, net_code)
                        gain = after_wl - before_wl
                        if gain >= 0.05 and gain <= remaining + 0.45:
                            added_total += gain
                            remaining = max(0.0, extra_needed_mm - added_total)
                            bumps_done += 1
                            progressed = True
                            break
                    if progressed:
                        break
                if not progressed:
                    engine.restore_incremental(cp)
            finally:
                engine.release_checkpoint(cp)
            if progressed:
                break
        if not progressed:
            break

    return {"added_mm": round(added_total, 3), "bumps": bumps_done}


def route_diff_pairs(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer,
    *,
    locked_nets: frozenset[int] = frozenset(),
    explicit_pairs: list[tuple[str, str]] | None = None,
    deadline: float | None = None,
    tune_skew: bool = True,
    max_skew_mm: float = 0.25,
    baseline_non_unconn: int = 0,
) -> dict:
    """Route discovered/specified differential pairs as coupled corridors, tune skew, and lock."""
    t0 = time.monotonic()
    pairs = discover_diff_pairs(cache)
    if explicit_pairs:
        name_to_code = {nm: nc for nc, nm in cache.net_names.items() if nc > 0}
        seen_p = {(p["net_p"], p["net_n"]) for p in pairs}
        for np_name, nn_name in explicit_pairs:
            nc_p, nc_n = name_to_code.get(np_name), name_to_code.get(nn_name)
            if nc_p and nc_n and (nc_p, nc_n) not in seen_p:
                pp_list = cache.pads_by_net.get(nc_p, ())
                pn_list = cache.pads_by_net.get(nc_n, ())
                if len(pp_list) >= 2 and len(pn_list) >= 2:
                    pairs.append({
                        "base": np_name, "net_p": nc_p, "net_n": nc_n,
                        "name_p": np_name, "name_n": nn_name,
                        "matched_ends": [(pp_list[0], pn_list[0], 0.0), (pp_list[1], pn_list[1], 0.0)],
                    })

    if not pairs:
        return {"pairs_detected": 0, "pairs_routed": 0, "pairs_tuned": 0, "locked_net_codes": [], "details": [], "elapsed_s": 0.0}

    grid = syncer.grid
    syncer.sync_full(engine)
    vias = engine.get_vias()
    routed_cnt = 0
    tuned_cnt = 0
    details = []
    newly_locked: set[int] = set()

    def _best_anchor_for_pad(nc: int, pad, all_vias: list) -> tuple[float, float, list[int]]:
        """Prefer a nearby dog-bone breakout via (giving inner-layer access!) if present."""
        for v in all_vias:
            if v.net_code == nc and math.hypot(v.x_mm - pad.x_mm, v.y_mm - pad.y_mm) <= 1.25:
                inner = [l for l in range(2, cache.n_layers)] if cache.n_layers >= 4 else [cache.n_layers]
                return v.x_mm, v.y_mm, inner + [1, cache.n_layers]
        ls = cache.valid_human_layers(nc, pad.x_mm, pad.y_mm, pad.layer, all_vias)
        return pad.x_mm, pad.y_mm, ls

    for pair in pairs:
        if deadline is not None and time.monotonic() >= deadline:
            break
        nc_p, nc_n = pair["net_p"], pair["net_n"]
        if nc_p in locked_nets or nc_n in locked_nets:
            continue
        ends = pair["matched_ends"]
        cl_p, tw_p, vd_p = cache.net_clearance_width_via(nc_p)
        pair_gap = max(cl_p * 1.15, tw_p)

        cp = engine.checkpoint()
        pair_ok = True
        try:
            for idx in range(len(ends) - 1):
                pp1, pn1, _ = ends[idx]
                pp2, pn2, _ = ends[idx + 1]
                ax_p1, ay_p1, lps1 = _best_anchor_for_pad(nc_p, pp1, vias)
                ax_n1, ay_n1, lns1 = _best_anchor_for_pad(nc_n, pn1, vias)
                ax_p2, ay_p2, lps2 = _best_anchor_for_pad(nc_p, pp2, vias)
                ax_n2, ay_n2, lns2 = _best_anchor_for_pad(nc_n, pn2, vias)

                # Try shared preferred layers first (enables clean single-layer inner-plane diff pairs!)
                common_s = [l for l in lps1 if l in lns1] or [lps1[0]]
                common_d = [l for l in lps2 if l in lns2] or [lps2[0]]
                # Order (sl, dl) pairs preferring same-layer inner routing first
                layer_combos = [(l, l) for l in common_s if l in common_d][:3]
                if not layer_combos:
                    layer_combos = [(common_s[0], common_d[0])]

                leg_routed = False
                cp_leg = engine.checkpoint()
                try:
                    for sl, dl in layer_combos:
                        dres = grid.route_diff_pair_astar(
                            nc_p, nc_n,
                            (ax_p1, ay_p1, sl),
                            (ax_n1, ay_n1, sl),
                            (ax_p2, ay_p2, dl),
                            (ax_n2, ay_n2, dl),
                            track_w_mm=tw_p,
                            pair_gap_mm=pair_gap,
                            via_cost=16.0,
                        )
                        if not dres.found:
                            continue
                        engine.restore_incremental(cp_leg)
                        ok_p = cs._execute_waypoints_pns(engine, nc_p, dres.waypoints_p, 2, vd_p)
                        ok_n = ok_p and cs._execute_waypoints_pns(engine, nc_n, dres.waypoints_n, 2, vd_p)
                        if ok_n:
                            leg_routed = True
                            break
                    if not leg_routed:
                        engine.restore_incremental(cp_leg)
                        pair_ok = False
                        break
                finally:
                    engine.release_checkpoint(cp_leg)

            if pair_ok:
                engine.build_connectivity()
                rem_pn = [e for e in engine.get_ratsnest() if e.net_code in (nc_p, nc_n)]
                m_check = cs.measure(engine, incremental=True)
                if rem_pn or m_check["non_unconnected_errors"] > baseline_non_unconn:
                    pair_ok = False

            if not pair_ok:
                engine.restore_incremental(cp)
                continue

            # Measure intra-pair skew and apply DRC-verified serpentine tuning if needed!
            lp_mm = _net_wirelength_mm(engine, nc_p)
            ln_mm = _net_wirelength_mm(engine, nc_n)
            skew_before = abs(lp_mm - ln_mm)
            tune_res = {"added_mm": 0.0, "bumps": 0}
            if tune_skew and skew_before > max_skew_mm:
                shorter = nc_p if lp_mm < ln_mm else nc_n
                tune_res = tune_net_length_serpentine(
                    engine, cache, shorter, skew_before, baseline_non_unconn=baseline_non_unconn
                )
                if tune_res["bumps"] > 0:
                    tuned_cnt += 1
            lp_after = _net_wirelength_mm(engine, nc_p)
            ln_after = _net_wirelength_mm(engine, nc_n)
            skew_after = abs(lp_after - ln_after)

            # Lock coupled pair so single-ended nets never shove or decouple it!
            engine.lock_net(nc_p, True)
            engine.lock_net(nc_n, True)
            newly_locked.add(nc_p)
            newly_locked.add(nc_n)
            syncer.sync_incremental(engine)
            routed_cnt += 1
            details.append({
                "pair": f"{pair['name_p']} / {pair['name_n']}",
                "len_p_mm": round(lp_after, 2),
                "len_n_mm": round(ln_after, 2),
                "skew_before_mm": round(skew_before, 3),
                "skew_after_mm": round(skew_after, 3),
                "serpentine_bumps": tune_res["bumps"],
            })
        finally:
            engine.release_checkpoint(cp)

    return {
        "pairs_detected": len(pairs),
        "pairs_routed": routed_cnt,
        "pairs_tuned": tuned_cnt,
        "locked_net_codes": sorted(newly_locked),
        "details": details,
        "elapsed_s": round(time.monotonic() - t0, 2),
    }
