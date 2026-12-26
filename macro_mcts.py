"""MACRO-MCTS: Multi-Step Strategic Search over Reversible Macro-Actions & Conflict Graphs.

Breaks coupled multi-net topological deadlocks that trap BOTH irreversible RL/LLM policies
and greedy 1-step deterministic rip-up (PF-CDRR v3.2):

  - Formal Reversible Macro-Action MDP (S, A_macro, T, R):
      * State s: DRC-valid copper checkpoint + exact Topological Conflict Graph G_c(s)
        (directed blocker edges u -> v extracted via soft-obstacle ghost A* in pf_core).
      * Value Potential V(s): combines unrouted edge count u(s), promoted dangling count,
        conflict-graph min-cut cost, and blocker-set cardinality.
      * 6 Transactionally Reversible Macro-Actions:
          1. SWAP_CHAIN_STEP(u, v)      -- Non-monotonic Kempe-chain transfer: moves a
                                           trapped edge from tight pin u to an easier
                                           blocker v (allowing u(s') == u(s) so depth-2/3
                                           search can clear v!).
          2. LAYER_FLIP_BLOCKER(u, v)   -- Re-routes blocker v onto opposite copper layer(s)
                                           via temporary layer penalty to open a planar
                                           bridge for u.
          3. CONFLICT_2HOP_SOLVE(u, K)  -- 2-hop BFS in Conflict Graph G_c(s) (u -> v -> w)
                                           + joint C++ PathFinder re-negotiation with
                                           UCB-selected via cost & net permutation.
          4. LOCAL_PATCH_CARVE(u, r)    -- Surgical multi-net copper excision within radius r
                                           around u's trapped terminals, routes u straight
                                           through, then heals all severed neighbor patches.
          5. NECKDOWN_SWAP(u, v)        -- Combines DRC-verified fine-pitch neck-down on u
                                           with ripping blocker v.
          6. DANGLING_SURGERY(net)      -- Targeted rip & clean re-route of nets carrying
                                           promoted dangling-copper warnings {12, 13, 37}.
      * UCB1 Tree Search (depth <= 4) with tabu unrouted-net-set hashing to prevent cycles,
        plus optional OpenAI-compatible LLM strategic macro-action scoring.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import sys
import time
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PCBWORLD_ROOT = ROOT / "vendor" / "PCBWorld"
for p in (str(ROOT), str(ROOT / "pf_core"), str(PCBWORLD_ROOT)):
    if p not in sys.path:
        sys.path.insert(0, p)

import cdrr_solver as cs  # noqa: E402
import pf_cdrr  # noqa: E402
import pf_core  # noqa: E402
from pcb_world.engine.kicad_engine import CLEANUP_FINALIZE, KiCadEngine  # noqa: E402


@dataclass
class MacroAction:
    kind: str  # SWAP_CHAIN_STEP | LAYER_FLIP_BLOCKER | CONFLICT_2HOP_SOLVE | LOCAL_PATCH_CARVE | NECKDOWN_SWAP | DANGLING_SURGERY
    target_net: int
    aux_nets: tuple[int, ...] = ()
    param: float = 0.0
    prior: float = 1.0

    def key(self) -> tuple:
        return (self.kind, self.target_net, self.aux_nets, round(self.param, 2))


@dataclass
class SearchNode:
    node_id: int
    parent_id: int | None
    action_from_parent: MacroAction | None
    depth: int
    # Exact copper snapshot (saved as lightweight (tracks, vias) or checkpoint id)
    cp_id: int
    unrouted: int
    dangling: int
    non_unconn: int
    vias: int
    conflict_edges: int
    potential: float
    unrouted_sig: frozenset[int]
    actions: list[MacroAction] = field(default_factory=list)
    visits: int = 0
    total_value: float = 0.0
    children: dict[tuple, int] = field(default_factory=dict)
    tried_actions: set[tuple] = field(default_factory=set)


def _discover_blockers_for_edge(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer: pf_cdrr.CopperSyncer,
    grid: pf_core.GridRouter,
    edge,
    net_memo: dict,
    tracks: list,
    vias: list,
    net_counts: Counter,
) -> tuple[Counter, Counter, list]:
    """Run soft-obstacle ghost A* in C++ pf_core to extract directed blocker weights u -> v.

    Returns `(astar_blks, prox_blks, conflict_pts)` so true topological min-cut walls
    are never drowned out by nearby unrelated short nets.
    """
    c1, c2 = cs._get_edge_clusters(engine, cache, edge, vias)
    _, tw, vd, extra_tr, extra_vr = pf_cdrr._net_params(cache, grid, edge.net_code, net_memo)
    ep_clear = max(
        pf_cdrr._endpoint_clear_mm(cache, edge.net_code, edge.x1_mm, edge.y1_mm, edge.x2_mm, edge.y2_mm),
        1.0,
    )
    eff_sizes = {int(n): int(cnt) for n, cnt in net_counts.items()}
    ares = grid.route_cluster_astar(
        int(edge.net_code),
        c1,
        c2,
        allow_soft=True,
        locked_nets=set(),
        net_sizes=eff_sizes,
        via_cost=12.0,
        soft_base_cost=55.0,
        history_weight=1.0,
        extra_track_r=extra_tr,
        extra_via_r=extra_vr,
        endpoint_clear_mm=ep_clear,
        allow_pad_escape=True,
    )
    astar_blks: Counter = Counter()
    for bnc, cnt in ares.blockers.items():
        if bnc > 0 and bnc != edge.net_code:
            astar_blks[int(bnc)] += max(1, int(cnt))

    # Immediate local proximity blockers around both endpoints (captures pad-cage walls)
    prox_blks: Counter = Counter()
    prox_rad = max(2.2, tw * 2.0 + vd * 1.1)
    probe_pts = [(edge.x1_mm, edge.y1_mm), (edge.x2_mm, edge.y2_mm)]
    for t in tracks:
        if t.net_code <= 0 or t.net_code == edge.net_code:
            continue
        d = min(
            cs._dist_point_to_segment(px, py, t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm)
            for px, py in probe_pts
        )
        if d <= prox_rad:
            prox_blks[int(t.net_code)] += max(1, int(round((prox_rad - d) * 3.0)))
    for v in vias:
        if v.net_code <= 0 or v.net_code == edge.net_code:
            continue
        d = min(math.hypot(px - v.x_mm, py - v.y_mm) for px, py in probe_pts)
        if d <= prox_rad:
            prox_blks[int(v.net_code)] += max(1, int(round((prox_rad - d) * 3.0)))
    return astar_blks, prox_blks, list(ares.conflict_pts)


def _extract_conflict_graph(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer: pf_cdrr.CopperSyncer,
    grid: pf_core.GridRouter,
    net_memo: dict,
    max_edges_probe: int = 10,
) -> tuple[list, dict[int, Counter], dict[int, Counter], dict[int, list], dict[int, list]]:
    """Build exact Topological Conflict Graph G_c(s): u -> {blocker_net: weight} + conflict_pts."""
    tracks, vias = syncer.sync_full(engine)
    edges = list(engine.get_ratsnest())
    if not edges:
        return [], {}, {}, {}, {}

    edges_by_net: dict[int, list] = defaultdict(list)
    for e in edges:
        edges_by_net[int(e.net_code)].append(e)
    net_counts = Counter(int(t.net_code) for t in tracks if t.net_code > 0)

    # Probe soft-obstacle min-cut ghost paths on up to max_edges_probe unrouted edges
    adj_astar: dict[int, Counter] = defaultdict(Counter)
    adj_prox: dict[int, Counter] = defaultdict(Counter)
    conflict_pts_by_net: dict[int, list] = defaultdict(list)
    probed = 0
    for nc, elist in sorted(edges_by_net.items(), key=lambda kv: len(kv[1])):
        for e in elist[:2]:
            if probed >= max_edges_probe:
                break
            probed += 1
            try:
                ab, pb, cpts = _discover_blockers_for_edge(
                    engine, cache, syncer, grid, e, net_memo, tracks, vias, net_counts
                )
                for bnc, cnt in ab.items():
                    if bnc > 0 and bnc != nc:
                        adj_astar[nc][bnc] += int(cnt)
                for bnc, cnt in pb.items():
                    if bnc > 0 and bnc != nc:
                        adj_prox[nc][bnc] += int(cnt)
                if cpts:
                    conflict_pts_by_net[nc].extend(cpts[:12])
            except Exception:
                pass
    return edges, adj_astar, adj_prox, edges_by_net, conflict_pts_by_net


def _compute_potential(unrouted: int, dangling: int, non_unconn: int, conflict_edges: int, vias: int) -> float:
    return -100.0 * unrouted - 40.0 * non_unconn - 15.0 * dangling - 1.5 * conflict_edges - 0.02 * vias


def _propose_macro_actions(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    edges: list,
    adj_astar: dict[int, Counter],
    adj_prox: dict[int, Counter],
    edges_by_net: dict[int, list],
    dangling_nets: list[int],
    seg_counts: Counter,
    *,
    llm_url: str | None = None,
    llm_model: str = "llama3.1",
) -> list[MacroAction]:
    """Generate compact, high-leverage reversible macro-actions (<= 18 per state)."""
    actions: list[MacroAction] = []

    # 1. If board is 100% routed (u==0) with only promoted dangling warnings -> DANGLING_SURGERY!
    if not edges and dangling_nets:
        for dnc in dangling_nets[:8]:
            actions.append(MacroAction("DANGLING_SURGERY", dnc, (), 0.0, prior=3.0))
        return actions

    # Prioritize nets with fewest remaining edges (closest to clearing!)
    target_nets = sorted(edges_by_net.keys(), key=lambda n: len(edges_by_net[n]))[:4]

    for u in target_nets:
        ab = adj_astar.get(u, Counter())
        pb = adj_prox.get(u, Counter())
        all_b = set(ab.keys()) | set(pb.keys())
        # Rank TRUE soft-A* min-cut blockers FIRST by blocker weight / log(size), THEN proximity walls!
        ranked_blks = sorted(
            all_b,
            key=lambda b: (
                0 if b in ab else 1,
                -(ab[b] * 4.0 + pb[b]) / math.log2(3.0 + seg_counts[b]),
                seg_counts[b],
            ),
        )
        # Pure min-cut set (ordered by raw A* crossing count)
        min_cut = [b for b, _ in ab.most_common(6)]

        # Action 1: Exact min-cut joint PathFinder solve (if >= 2 A* blockers — highest leverage!)
        if len(min_cut) >= 2:
            actions.append(MacroAction("CONFLICT_2HOP_SOLVE", u, tuple(min_cut[:2]), 10.0, prior=2.55))
        if len(min_cut) >= 3:
            actions.append(MacroAction("CONFLICT_2HOP_SOLVE", u, tuple(min_cut[:3]), 14.0, prior=2.45))

        # Action 2: Non-monotonic Kempe-chain swap transfers on top true blockers
        for idx, v in enumerate(ranked_blks[:4]):
            actions.append(MacroAction("SWAP_CHAIN_STEP", u, (v,), 0.0, prior=2.40 - 0.12 * idx))

        # Action 3: Layer-flip blocker (push true blocker to opposite copper layer!)
        for idx, v in enumerate(ranked_blks[:3]):
            actions.append(MacroAction("LAYER_FLIP_BLOCKER", u, (v,), 1.0, prior=2.25 - 0.12 * idx))

        # Action 4: Surgical multi-net local patch carve around u's trapped terminals (all nearby copper!)
        actions.append(MacroAction("LOCAL_PATCH_CARVE", u, tuple(ranked_blks[:8]), 3.5, prior=2.30))
        actions.append(MacroAction("LOCAL_PATCH_CARVE", u, tuple(ranked_blks[:12]), 5.8, prior=2.05))
        actions.append(MacroAction("LOCAL_PATCH_CARVE", u, tuple(ranked_blks[:16]), 8.5, prior=1.80))

        # Action 5: Expanded 2-hop regional tangle solve (4, 6, and 10 nets with perturbed via costs)
        if len(ranked_blks) >= 2:
            actions.append(MacroAction("CONFLICT_2HOP_SOLVE", u, tuple(ranked_blks[:4]), 7.5, prior=2.0))
        if len(ranked_blks) >= 5:
            actions.append(MacroAction("CONFLICT_2HOP_SOLVE", u, tuple(ranked_blks[:7]), 16.0, prior=1.75))

        # Action 6: Neck-down + blocker swap (for wide nets entering tight pins)
        if ranked_blks:
            actions.append(MacroAction("NECKDOWN_SWAP", u, tuple(ranked_blks[:2]), 0.0, prior=1.65))

    # Optional Live LLM Strategic Prior Re-Ranking (when llm_url is configured)
    if llm_url and actions:
        try:
            prompt = {
                "unrouted_nets": [cache.net_names.get(n, str(n)) for n in target_nets],
                "conflict_graph": {
                    cache.net_names.get(u, str(u)): {cache.net_names.get(v, str(v)): c for v, c in adj_astar[u].most_common(4)}
                    for u in target_nets
                },
                "actions": [{"idx": i, "kind": a.kind, "u": cache.net_names.get(a.target_net, str(a.target_net)), "aux": [cache.net_names.get(x, str(x)) for x in a.aux_nets[:3]]} for i, a in enumerate(actions[:12])],
            }
            req = urllib.request.Request(
                llm_url,
                data=json.dumps({
                    "model": llm_model, "temperature": 0.0,
                    "messages": [
                        {"role": "system", "content": "Return JSON list of top 5 action indices most likely to break this PCB routing deadlock."},
                        {"role": "user", "content": json.dumps(prompt)},
                    ],
                }).encode(),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=8) as r:
                txt = json.loads(r.read().decode())["choices"][0]["message"]["content"]
                chosen = json.loads(txt[txt.find("["):txt.rfind("]")+1])
                for rank, idx in enumerate(chosen):
                    if isinstance(idx, int) and 0 <= idx < len(actions):
                        actions[idx].prior += (3.0 - 0.4 * rank)
        except Exception:
            pass

    # Deduplicate & sort by prior
    seen = set()
    dedup = []
    for a in sorted(actions, key=lambda x: -x.prior):
        if a.key() not in seen:
            seen.add(a.key())
            dedup.append(a)
    return dedup[:18]


def _find_dangling_nets(engine: KiCadEngine) -> list[int]:
    """Identify net codes currently carrying promoted dangling-copper DRC warnings {12, 13, 37}.

    KiCad 9 often leaves `v.net_names` empty on error codes 12/13, so we match BOTH
    UUID (`item_a`/`item_b`) AND spatial proximity to `(viol.x_mm, viol.y_mm)`!
    """
    drc = engine.run_drc()
    name_to_code = {p.net_name: int(p.net_code) for p in engine.get_pads() if p.net_code > 0 and p.net_name}
    tracks = engine.get_tracks()
    vias = engine.get_vias()
    uuid_to_code: dict[str, int] = {}
    for t in tracks:
        if getattr(t, "uuid", None):
            uuid_to_code[str(t.uuid).lower()] = int(t.net_code)
    for v in vias:
        if getattr(v, "uuid", None):
            uuid_to_code[str(v.uuid).lower()] = int(v.net_code)

    out: list[int] = []
    for viol in drc:
        if int(viol.error_code) in (12, 13, 37):
            matched = False
            for nm in (viol.net_names or []):
                nc = name_to_code.get(nm)
                if nc is not None:
                    matched = True
                    if nc not in out:
                        out.append(nc)
            for item_id in (getattr(viol, "item_a", None), getattr(viol, "item_b", None)):
                if item_id:
                    nc = uuid_to_code.get(str(item_id).lower())
                    if nc is not None:
                        matched = True
                        if nc not in out:
                            out.append(nc)
            if not matched:
                vx = float(getattr(viol, "x_mm", 0.0))
                vy = float(getattr(viol, "y_mm", 0.0))
                best_d = 1.0
                best_nc = None
                for t in tracks:
                    d = min(math.hypot(t.x1_mm - vx, t.y1_mm - vy), math.hypot(t.x2_mm - vx, t.y2_mm - vy))
                    if d < best_d:
                        best_d = d
                        best_nc = int(t.net_code)
                for v in vias:
                    d = math.hypot(v.x_mm - vx, v.y_mm - vy)
                    if d < best_d:
                        best_d = d
                        best_nc = int(v.net_code)
                if best_nc is not None and best_nc not in out:
                    out.append(best_nc)
    return out


def _execute_macro_action(
    engine: KiCadEngine,
    cache: cs.BoardGeometryCache,
    syncer: pf_cdrr.CopperSyncer,
    grid: pf_core.GridRouter,
    net_memo: dict,
    action: MacroAction,
    baseline_non_unconn: int,
    deadline: float,
    conflict_pts: list | None = None,
) -> tuple[bool, bool, dict]:
    """Execute one reversible macro-action on current engine state.

    Returns `(valid_state, target_cleared, metrics_after)`:
      - `valid_state`: True iff board stays DRC-clean (`non_unconn <= baseline_non_unconn`)
        and actually changed state cleanly!
      - `target_cleared`: True iff `action.target_net` now has 0 unrouted edges!
    """
    u = action.target_net
    seg_counts = Counter(t.net_code for t in engine.get_tracks() if t.net_code > 0)

    def _route_net_fast(nc: int, *, verify_drc: bool = False) -> bool:
        if time.monotonic() >= deadline:
            return False
        syncer.sync_incremental(engine)
        ok = pf_cdrr._route_all_edges_of_net_cpp(
            engine,
            cache,
            syncer,
            nc,
            net_memo=net_memo,
            verify_drc=verify_drc,
            baseline_non_unconn=baseline_non_unconn,
            max_edges=28,
            try_fanout=True,
        )
        return ok

    def _u_edges(nc: int) -> list:
        return [e for e in engine.get_ratsnest() if int(e.net_code) == nc]

    try:
        grid.clear_history()

        if action.kind == "DANGLING_SURGERY":
            # Step 1: surgical deletion of exact dangling track/via (including net_code==0 orphans!)
            drc_now = engine.run_drc()
            tracks_now = engine.get_tracks()
            vias_now = engine.get_vias()
            surg_del = 0
            for viol in drc_now:
                if int(viol.error_code) not in (12, 13, 37):
                    continue
                vx = float(getattr(viol, "x_mm", 0.0))
                vy = float(getattr(viol, "y_mm", 0.0))
                uid = str(getattr(viol, "item_a", "")).lower()
                for t in tracks_now:
                    if int(t.net_code) not in (u, 0):
                        continue
                    hit = (uid and str(getattr(t, "uuid", "")).lower() == uid) or (
                        min(math.hypot(t.x1_mm - vx, t.y1_mm - vy), math.hypot(t.x2_mm - vx, t.y2_mm - vy)) <= 0.45
                    )
                    if hit:
                        hl = engine.layer_map.board_to_human(t.layer)
                        if hl is not None and engine.delete_track_near(t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm, hl, int(t.net_code), tol_mm=0.45):
                            surg_del += 1
                for vv in vias_now:
                    if int(vv.net_code) not in (u, 0):
                        continue
                    hit = (uid and str(getattr(vv, "uuid", "")).lower() == uid) or (
                        math.hypot(vv.x_mm - vx, vv.y_mm - vy) <= 0.45
                    )
                    if hit:
                        if engine.delete_via_near(vv.x_mm, vv.y_mm, int(vv.net_code), tol_mm=0.45):
                            surg_del += 1
            if surg_del > 0:
                syncer.invalidate()
                engine.build_connectivity()
                if u > 0 and engine.get_unrouted_count() > 0:
                    _route_net_fast(u, verify_drc=True)
                cs._try_cleanup(engine, net_codes=[u] if u > 0 else None)
            elif u > 0:
                engine.delete_routing_of_nets([u])
                syncer.invalidate()
                engine.build_connectivity()
                _route_net_fast(u, verify_drc=True)
                cs._try_cleanup(engine, net_codes=[u])

        elif action.kind == "SWAP_CHAIN_STEP":
            v = action.aux_nets[0]
            ue = _u_edges(u)
            if not ue:
                return False, False, {}
            if seg_counts[v] <= 55:
                engine.delete_routing_of_nets([v])
            else:
                pts = [(ue[0].x1_mm, ue[0].y1_mm), (ue[0].x2_mm, ue[0].y2_mm)] + [(float(c[0]), float(c[1])) for c in (conflict_pts or [])[:4]]
                cs._delete_local_copper_of_net(engine, v, pts, radius_mm=4.5)
            syncer.invalidate()
            engine.build_connectivity()
            u_ok = _route_net_fast(u, verify_drc=True)
            if not u_ok:
                return False, False, {}
            _route_net_fast(v, verify_drc=False)

        elif action.kind == "LAYER_FLIP_BLOCKER":
            v = action.aux_nets[0]
            ue = _u_edges(u)
            if not ue:
                return False, False, {}
            v_layers = Counter(t.layer for t in engine.get_tracks() if t.net_code == v)
            dom_layer = v_layers.most_common(1)[0][0] if v_layers else -1
            try:
                dom_hl = int(engine.layer_map.board_to_human(dom_layer)) if dom_layer >= 0 else 1
            except Exception:
                dom_hl = 1
            if seg_counts[v] <= 60:
                engine.delete_routing_of_nets([v])
            else:
                pts = [(ue[0].x1_mm, ue[0].y1_mm), (ue[0].x2_mm, ue[0].y2_mm)] + [(float(c[0]), float(c[1])) for c in (conflict_pts or [])[:4]]
                cs._delete_local_copper_of_net(engine, v, pts, radius_mm=5.0)
            syncer.invalidate()
            engine.build_connectivity()
            mx = 0.5 * (ue[0].x1_mm + ue[0].x2_mm)
            my = 0.5 * (ue[0].y1_mm + ue[0].y2_mm)
            grid.add_failure_penalty(mx, my, dom_hl, radius_mm=4.5, amount=22.0)
            grid.add_failure_penalty(ue[0].x1_mm, ue[0].y1_mm, dom_hl, radius_mm=3.0, amount=22.0)
            grid.add_failure_penalty(ue[0].x2_mm, ue[0].y2_mm, dom_hl, radius_mm=3.0, amount=22.0)
            for c in (conflict_pts or [])[:4]:
                grid.add_failure_penalty(float(c[0]), float(c[1]), dom_hl, radius_mm=3.5, amount=22.0)
            _route_net_fast(v, verify_drc=False)
            u_ok = _route_net_fast(u, verify_drc=True)
            if not u_ok:
                engine.delete_routing_of_nets([u, v])
                syncer.invalidate()
                engine.build_connectivity()
                if not _route_net_fast(u, verify_drc=True):
                    return False, False, {}
                _route_net_fast(v, verify_drc=False)

        elif action.kind == "LOCAL_PATCH_CARVE":
            ue = _u_edges(u)
            if not ue:
                return False, False, {}
            rad = float(action.param) if action.param > 0 else 3.5
            pts = [
                (ue[0].x1_mm, ue[0].y1_mm),
                (ue[0].x2_mm, ue[0].y2_mm),
                (0.5 * (ue[0].x1_mm + ue[0].x2_mm), 0.5 * (ue[0].y1_mm + ue[0].y2_mm)),
            ] + [(float(c[0]), float(c[1])) for c in (conflict_pts or [])[:6]]
            cand_nets = list(action.aux_nets)
            for t in engine.get_tracks():
                if t.net_code <= 0 or int(t.net_code) == u or int(t.net_code) in cand_nets:
                    continue
                d = min(cs._dist_point_to_segment(px, py, t.x1_mm, t.y1_mm, t.x2_mm, t.y2_mm) for px, py in pts)
                if d <= rad * 0.75:
                    cand_nets.append(int(t.net_code))
                    if len(cand_nets) >= 14:
                        break
            carved_nets = []
            for v in cand_nets:
                if v == u:
                    continue
                if seg_counts[v] <= 24:
                    engine.delete_routing_of_nets([v])
                    carved_nets.append(v)
                else:
                    n_del = cs._delete_local_copper_of_net(engine, v, pts, radius_mm=rad)
                    if n_del > 0:
                        carved_nets.append(v)
            if not carved_nets:
                return False, False, {}
            syncer.invalidate()
            engine.build_connectivity()
            if not _route_net_fast(u, verify_drc=True):
                return False, False, {}
            carved_nets.sort(key=lambda n: seg_counts[n])
            for v in carved_nets:
                if time.monotonic() >= deadline:
                    break
                _route_net_fast(v, verify_drc=False)

        elif action.kind == "CONFLICT_2HOP_SOLVE":
            sub_nets = [u] + [v for v in action.aux_nets if v != u and seg_counts[v] <= 90]
            if len(sub_nets) < 2:
                return False, False, {}
            engine.delete_routing_of_nets(sub_nets)
            syncer.invalidate()
            engine.build_connectivity()
            vc = float(action.param) if action.param > 0 else 10.0
            _, vias = syncer.sync_full(engine)
            sub_set = set(sub_nets)
            sub_edges = [e for e in engine.get_ratsnest() if int(e.net_code) in sub_set]
            if not sub_edges:
                return False, False, {}
            pf_edges = [
                (
                    int(e.net_code),
                    e.x1_mm,
                    e.y1_mm,
                    cache.valid_human_layers(e.net_code, e.x1_mm, e.y1_mm, e.layer1, vias),
                    e.x2_mm,
                    e.y2_mm,
                    cache.valid_human_layers(e.net_code, e.x2_mm, e.y2_mm, e.layer2, vias),
                )
                for e in sub_edges
            ]
            pf_sub = grid.run_pathfinder(pf_edges, max_iters=14, via_cost=vc)
            order = [u] + [int(n) for n in pf_sub.net_order if int(n) != u and int(n) in sub_set]
            for n in sub_nets:
                if n not in order:
                    order.append(n)
            u_ok = _route_net_fast(u, verify_drc=True)
            if not u_ok:
                return False, False, {}
            for v in order[1:]:
                if time.monotonic() >= deadline:
                    break
                _route_net_fast(v, verify_drc=False)

        elif action.kind == "NECKDOWN_SWAP":
            ue = _u_edges(u)
            if not ue:
                return False, False, {}
            ripped = []
            for v in action.aux_nets[:2]:
                if seg_counts[v] <= 55:
                    engine.delete_routing_of_nets([v])
                    ripped.append(v)
                else:
                    if cs._delete_local_copper_of_net(
                        engine,
                        v,
                        [(ue[0].x1_mm, ue[0].y1_mm), (ue[0].x2_mm, ue[0].y2_mm)],
                        radius_mm=4.0,
                    ) > 0:
                        ripped.append(v)
            if not ripped:
                return False, False, {}
            syncer.invalidate()
            engine.build_connectivity()
            # Force fine-pitch pad-escape + DRC-verified neck-down inside _connect_edge_cpp(verify_drc=True)
            if not _route_net_fast(u, verify_drc=True):
                return False, False, {}
            for v in ripped:
                _route_net_fast(v, verify_drc=False)

        else:
            return False, False, {}

        # Verify strict DRC legality ONCE at end of macro-action!
        engine.build_connectivity()
        m = cs.measure(engine, incremental=True)
        if m["non_unconnected_errors"] > baseline_non_unconn:
            # Try a quick guarded cleanup (can remove accidental zero-length/coincident artifacts)
            cs._try_cleanup(engine, net_codes=None)
            m = cs.measure(engine, incremental=True)
            if m["non_unconnected_errors"] > baseline_non_unconn:
                return False, False, m
        target_cleared = not any(int(e.net_code) == u for e in engine.get_ratsnest())
        return True, target_cleared, m
    except Exception:
        return False, False, {}


def rescue_with_macro_mcts(
    input_pcb: Path,
    output_pcb: Path,
    *,
    project_path: Path | None = None,
    time_budget_s: float = 90.0,
    max_depth: int = 3,
    max_nodes: int = 24,
    ucb_c: float = 18.0,
    llm_url: str | None = None,
    snapshot_dir: Path | None = None,
) -> dict:
    """Run UCB1 Multi-Step Reversible Macro-Action MCTS from a stalled (or fresh) board."""
    t0 = time.monotonic()
    deadline = t0 + time_budget_s

    engine = KiCadEngine.for_board_file(
        str(input_pcb),
        project_path=str(project_path) if project_path else None,
    )
    nodes: dict[int, SearchNode] = {}
    trace: list[dict] = []
    try:
        cache = cs.BoardGeometryCache(engine)
        grid = pf_cdrr._make_cpp_grid(engine, cache)
        syncer = pf_cdrr.CopperSyncer(grid, clearance_scale=0.72)
        net_memo: dict = {}

        init_m = cs.measure(engine, incremental=False)
        baseline_non_unconn = init_m["non_unconnected_errors"]
        init_edges, init_adj_a, init_adj_p, init_ebn, init_cpts = _extract_conflict_graph(engine, cache, syncer, grid, net_memo)
        init_dang_nets = _find_dangling_nets(engine) if init_m["dangling_violations"] > 0 else []
        init_seg_counts = Counter(t.net_code for t in engine.get_tracks() if t.net_code > 0)

        root_cp = engine.checkpoint()
        root_pot = _compute_potential(
            init_m["unrouted_edges"], init_m["dangling_violations"],
            max(0, init_m["non_unconnected_errors"] - baseline_non_unconn),
            sum(len(v) for v in init_adj_a.values()), init_m["vias"],
        )
        root = SearchNode(
            node_id=0, parent_id=None, action_from_parent=None, depth=0,
            cp_id=root_cp, unrouted=init_m["unrouted_edges"], dangling=init_m["dangling_violations"],
            non_unconn=init_m["non_unconnected_errors"], vias=init_m["vias"],
            conflict_edges=sum(len(v) for v in init_adj_a.values()),
            potential=root_pot, unrouted_sig=frozenset(init_ebn.keys()),
            actions=_propose_macro_actions(engine, cache, init_edges, init_adj_a, init_adj_p, init_ebn, init_dang_nets, init_seg_counts, llm_url=llm_url),
        )
        nodes[0] = root
        node_cpts: dict[int, dict[int, list]] = {0: init_cpts}
        best_node_id = 0
        visited_sigs: dict[frozenset[int], float] = {root.unrouted_sig: root.potential}
        next_id = 1
        expansions = 0

        def _is_solved(nd: SearchNode) -> bool:
            return nd.unrouted == 0 and nd.dangling == 0 and nd.non_unconn <= baseline_non_unconn

        while time.monotonic() < deadline and len(nodes) < max_nodes:
            if _is_solved(nodes[best_node_id]):
                break

            # 1. Progressive-Widening UCB1 Selection down tree!
            # Allows immediate depth-2/depth-3 Kempe-chain exploration on newly discovered
            # lateral/improved states instead of burning the entire budget at depth-0!
            def _has_expandable(nd: SearchNode) -> bool:
                if nd.depth < max_depth and any(a.key() not in nd.tried_actions for a in nd.actions):
                    return True
                return any(_has_expandable(nodes[cid]) for cid in nd.children.values())

            cur = nodes[0]
            while True:
                untried = [a for a in cur.actions if a.key() not in cur.tried_actions]
                expandable_children = [nodes[cid] for cid in cur.children.values() if _has_expandable(nodes[cid])]
                # Progressive widening gate: widen current node only if it has no expandable
                # children yet OR its child count is below 1 + floor(visits^0.55)
                can_widen = bool(untried) and cur.depth < max_depth
                should_descend = bool(expandable_children) and (
                    not can_widen
                    or len(cur.children) >= max(1, int((cur.visits + 1) ** 0.55))
                )
                if not should_descend:
                    if can_widen:
                        break
                    cur = None
                    break
                # Pick expandable child with highest UCB1 score!
                best_ch = None
                best_ucb = -1e18
                for ch in expandable_children:
                    mean_q = ch.total_value / max(1, ch.visits)
                    u_term = ucb_c * math.sqrt(math.log(cur.visits + 2.0) / (1.0 + ch.visits))
                    sc = mean_q + u_term
                    if sc > best_ucb:
                        best_ucb = sc
                        best_ch = ch
                if best_ch is None:
                    cur = None
                    break
                cur = best_ch

            if cur is None:
                break

            # Pick highest-prior untried macro-action
            untried = [a for a in cur.actions if a.key() not in cur.tried_actions]
            action = untried[0]
            cur.tried_actions.add(action.key())
            expansions += 1

            # 2. Lossless full restore of parent checkpoint & execute reversible macro-action
            engine.restore(cur.cp_id)
            engine.build_connectivity()
            syncer.invalidate()
            valid, cleared, m_after = _execute_macro_action(
                engine, cache, syncer, grid, net_memo, action, baseline_non_unconn, deadline,
                conflict_pts=node_cpts.get(cur.node_id, {}).get(action.target_net, []),
            )

            if not valid:
                # Backpropagate failure penalty
                val = cur.potential - 50.0
                p = cur
                while p is not None:
                    p.visits += 1
                    p.total_value += val
                    p = nodes[p.parent_id] if p.parent_id is not None else None
                continue

            # Guarded cleanup polish if u==0!
            if m_after["unrouted_edges"] == 0 and m_after["dangling_violations"] > 0:
                cs._try_cleanup(engine, net_codes=None)
                m_after = cs.measure(engine, incremental=True)

            edges_a, adj_aa, adj_ap, ebn_a, cpts_a = _extract_conflict_graph(engine, cache, syncer, grid, net_memo, max_edges_probe=8)
            sig_a = frozenset(ebn_a.keys())
            pot_a = _compute_potential(
                m_after["unrouted_edges"], m_after["dangling_violations"],
                max(0, m_after["non_unconnected_errors"] - baseline_non_unconn),
                sum(len(v) for v in adj_aa.values()), m_after["vias"],
            )

            # Accept state if strictly improved OR novel non-monotonic Kempe-chain state!
            improved_best = (
                (m_after["unrouted_edges"] < nodes[best_node_id].unrouted)
                or (m_after["unrouted_edges"] == nodes[best_node_id].unrouted and m_after["dangling_violations"] < nodes[best_node_id].dangling)
                or (m_after["unrouted_edges"] == nodes[best_node_id].unrouted and pot_a > nodes[best_node_id].potential + 2.0)
            )
            novel_lateral = (
                m_after["unrouted_edges"] <= cur.unrouted + 1
                and cleared
                and (sig_a not in visited_sigs or pot_a > visited_sigs[sig_a] + 1.0)
            )

            if improved_best or novel_lateral:
                cp_new = engine.checkpoint()
                dang_a = _find_dangling_nets(engine) if (m_after["unrouted_edges"] == 0 and m_after["dangling_violations"] > 0) else []
                sc_a = Counter(t.net_code for t in engine.get_tracks() if t.net_code > 0)
                child_actions = (
                    [] if (m_after["unrouted_edges"] == 0 and m_after["dangling_violations"] == 0)
                    else _propose_macro_actions(engine, cache, edges_a, adj_aa, adj_ap, ebn_a, dang_a, sc_a, llm_url=llm_url)
                )
                ch = SearchNode(
                    node_id=next_id, parent_id=cur.node_id, action_from_parent=action,
                    depth=cur.depth + 1, cp_id=cp_new,
                    unrouted=m_after["unrouted_edges"], dangling=m_after["dangling_violations"],
                    non_unconn=m_after["non_unconnected_errors"], vias=m_after["vias"],
                    conflict_edges=sum(len(v) for v in adj_aa.values()),
                    potential=pot_a, unrouted_sig=sig_a, actions=child_actions,
                    visits=1, total_value=pot_a,
                )
                nodes[next_id] = ch
                node_cpts[next_id] = cpts_a
                cur.children[action.key()] = next_id
                visited_sigs[sig_a] = max(visited_sigs.get(sig_a, -1e18), pot_a)
                trace.append({
                    "step": expansions, "depth": ch.depth, "action": action.kind,
                    "target": cache.net_names.get(action.target_net, str(action.target_net)),
                    "unrouted_before": cur.unrouted, "unrouted_after": ch.unrouted,
                    "dangling_after": ch.dangling, "novel_lateral": novel_lateral and not improved_best,
                })
                if improved_best:
                    best_node_id = next_id
                next_id += 1

            # Backpropagate value up tree
            p = cur
            while p is not None:
                p.visits += 1
                p.total_value += pot_a
                p = nodes[p.parent_id] if p.parent_id is not None else None

        # Optionally export step-by-step copper snapshots along winning path!
        win_node_ids = []
        nid_w = best_node_id
        while nid_w is not None:
            win_node_ids.append(nid_w)
            nid_w = nodes[nid_w].parent_id
        win_node_ids.reverse()
        if snapshot_dir is not None and len(win_node_ids) > 1:
            snapshot_dir.mkdir(parents=True, exist_ok=True)
            for idx_s, snid in enumerate(win_node_ids):
                nd_s = nodes[snid]
                engine.restore(nd_s.cp_id)
                engine.build_connectivity()
                act_tag = nd_s.action_from_parent.kind if nd_s.action_from_parent else "INIT"
                engine.save(str(snapshot_dir / f"step_{idx_s}_{act_tag}.kicad_pcb"))

        # Restore best state with lossless full restore, guarded cleanup polish if solved, and save!
        best_nd = nodes[best_node_id]
        engine.restore(best_nd.cp_id)
        engine.build_connectivity()
        if best_nd.unrouted == 0 and best_nd.dangling > 0:
            cs._try_cleanup(engine, net_codes=None)
        final_m = cs.measure(engine, incremental=False)
        output_pcb.parent.mkdir(parents=True, exist_ok=True)
        engine.save(str(output_pcb))

        # Reconstruct winning macro-action sequence from root -> best_node_id
        win_seq = []
        nid = best_node_id
        while nid is not None and nodes[nid].action_from_parent is not None:
            a = nodes[nid].action_from_parent
            win_seq.append({
                "depth": nodes[nid].depth,
                "action": a.kind,
                "target": cache.net_names.get(a.target_net, str(a.target_net)),
                "aux": [cache.net_names.get(x, str(x)) for x in a.aux_nets[:4]],
                "unrouted_after": nodes[nid].unrouted,
                "dangling_after": nodes[nid].dangling,
            })
            nid = nodes[nid].parent_id
        win_seq.reverse()

        return {
            "rescued_clean_pass": bool(final_m["unrouted_edges"] == 0 and final_m["dangling_violations"] == 0 and final_m["non_unconnected_errors"] <= baseline_non_unconn),
            "init_unrouted": root.unrouted,
            "init_dangling": root.dangling,
            "final_unrouted": final_m["unrouted_edges"],
            "final_dangling": final_m["dangling_violations"],
            "final_non_unconn": final_m["non_unconnected_errors"],
            "nodes_created": len(nodes),
            "expansions": expansions,
            "winning_sequence": win_seq,
            "elapsed_s": round(time.monotonic() - t0, 2),
        }
    finally:
        for nd in nodes.values():
            try:
                engine.release_checkpoint(nd.cp_id)
            except Exception:
                pass
        engine.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("input_pcb", type=Path)
    ap.add_argument("output_pcb", type=Path)
    ap.add_argument("--project", type=Path, default=None)
    ap.add_argument("--time-budget", type=float, default=90.0)
    ap.add_argument("--max-depth", type=int, default=3)
    ap.add_argument("--llm-url", type=str, default=None)
    args = ap.parse_args()
    res = rescue_with_macro_mcts(
        args.input_pcb, args.output_pcb,
        project_path=args.project,
        time_budget_s=args.time_budget,
        max_depth=args.max_depth,
        llm_url=args.llm_url,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
