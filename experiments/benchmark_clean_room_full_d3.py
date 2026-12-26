"""Full 677-Board Official PCBWorld-Bench D3 Evaluation of Zero-KiCad C++17 (`octi_engine`).

Runs our 100% Apache-2.0 clean-room C++17 octilinear push-and-shove router (`clean_router.py`)
across ALL 677 official `PCBWorld-Bench` `D3` boards (99 D3-A, 286 D3-B, 292 D3-C) using
process-isolated subprocess workers, independently scored by unmodified KiCad 9.0.8
`eval.metrics.evaluate_one(..., reward_config_name="pcbworld_reward", check_angle=45)`.
Every error or timeout counts as 0 in the full-tier denominator.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PCBWORLD_ROOT = Path(os.environ.get("PCBWORLD_ROOT", ROOT / "vendor" / "PCBWorld")).resolve()
DS_ROOT = PCBWORLD_ROOT / "var" / "datasets" / "PCBench" / "exacad_sorted_dsn"

V32_SUMMARIES = {
    "D3-A": ROOT / "experiments" / "full_d3a_99_v32" / "summary.json",
    "D3-B": ROOT / "experiments" / "full_d3b_286_v32" / "summary.json",
    "D3-C": ROOT / "experiments" / "full_d3c_292_v32" / "summary.json",
}
BUDGETS = {"D3-A": 15.0, "D3-B": 25.0, "D3-C": 45.0}


def _worker_cmd(tier: str, bname: str, pcb: Path, pro: Path, out_pcb: Path, budget: float, pns_t: float, pns_cp: bool) -> dict:
    """Run one board in a completely isolated Python subprocess (zero KiCadEngine state leak)."""
    code = f"""
import json, sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(PCBWORLD_ROOT)!r})
import clean_router
from eval.metrics import evaluate_one

res = clean_router.solve_clean_room(Path({str(pcb)!r}), Path({str(out_pcb)!r}), pro_path=Path({str(pro)!r}), time_budget_s={budget})
ev = evaluate_one({str(out_pcb)!r}, {str(pro)!r}, reward_config_name="pcbworld_reward", check_angle=45)
rout = float(ev.get("routability", 0.0))
err = int(ev.get("drv_errors_only_count", 999))
ep = int(ev.get("drv_errors_and_promoted_count", 999))
wl = float(ev.get("wirelength_mm", 0.0))
vias = int(ev.get("via_count", res.get("vias", 0)))
print(json.dumps({{
    "ok": True,
    "layers": res["layers"],
    "clean_elapsed_s": res["elapsed_s"],
    "pf_ms": res["pf_ms"],
    "routability": round(rout, 4),
    "drv_err": err,
    "drv_ep": ep,
    "clean_pass": bool(rout >= 1.0 and ep == 0),
    "vias": vias,
    "wirelength_mm": round(wl, 2),
    "segments": res["segments"],
}}))
"""
    env = os.environ.copy()
    env["KICAD_ENGINE_IPC"] = "0"
    env["PYTHONPATH"] = os.pathsep.join(map(str, [PCBWORLD_ROOT / "build_rl/pcbnew/python/rl", PCBWORLD_ROOT, ROOT]))
    if sys.platform == "darwin":
        env["DYLD_LIBRARY_PATH"] = str(PCBWORLD_ROOT / "build_rl/kicad/KiCad.app/Contents/Frameworks")
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=int(budget + 90),
        )
        if proc.returncode != 0:
            return {
                "tier": tier, "board_id": bname, "ok": False, "clean_pass": False,
                "routability": 0.0, "clean_elapsed_s": budget, "pns_elapsed_s": round(pns_t, 3),
                "pns_pass": pns_cp, "error": (proc.stderr or proc.stdout)[-400:],
            }
        # Parse last JSON line (in case KiCad prints anything to stdout)
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
        payload = json.loads(lines[-1])
        payload.update({
            "tier": tier, "board_id": bname,
            "pns_elapsed_s": round(pns_t, 3), "pns_pass": pns_cp,
        })
        return payload
    except Exception as exc:
        return {
            "tier": tier, "board_id": bname, "ok": False, "clean_pass": False,
            "routability": 0.0, "clean_elapsed_s": budget, "pns_elapsed_s": round(pns_t, 3),
            "pns_pass": pns_cp, "error": str(exc)[:300],
        }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out-dir", type=Path, default=ROOT / "experiments" / "full_d3_677_clean_room")
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    boards_out = args.out_dir / "boards"
    boards_out.mkdir(parents=True, exist_ok=True)

    # Index dataset folders
    ds_map = {}
    for d in DS_ROOT.iterdir():
        if d.is_dir():
            pcb = d / "processed_v9_guide_v3_unrouted.kicad_pcb"
            pro = d / "processed_v9_guide_v3_unrouted.kicad_pro"
            if pcb.is_file() and pro.is_file():
                ds_map[d.name] = (pcb, pro)

    # Build full 677-board task list
    tasks = []
    for tier in ("D3-A", "D3-B", "D3-C"):
        raw = json.loads(V32_SUMMARIES[tier].read_text())
        for ent in raw["results"]:
            bname = ent["board_id"]
            if bname not in ds_map:
                m = [k for k in ds_map if k.startswith(bname[:5])]
                if len(m) != 1:
                    raise ValueError(f"Missing or ambiguous input board {bname}")
                bname = m[0]
            pcb, pro = ds_map[bname]
            out_pcb = boards_out / f"{tier}_{bname}_clean.kicad_pcb"
            pns_t = float(ent.get("elapsed_s", 0.0))
            pns_cp = bool((ent.get("eval") or {}).get("clean_pass_ep", False))
            tasks.append((tier, bname, pcb, pro, out_pcb, BUDGETS[tier], pns_t, pns_cp))

    print(f"Starting Full 677-Board Zero-KiCad C++17 Benchmark ({len(tasks)} boards, {args.workers} workers)...", flush=True)
    t0 = time.monotonic()
    results = []
    done = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = [ex.submit(_worker_cmd, *t) for t in tasks]
        for fut in concurrent.futures.as_completed(futs):
            r = fut.result()
            results.append(r)
            done += 1
            if done % 25 == 0 or done == len(tasks):
                cp_so_far = sum(1 for x in results if x.get("clean_pass"))
                ok_so_far = sum(1 for x in results if x.get("ok"))
                print(f"  [{done}/{len(tasks)}] elapsed={time.monotonic()-t0:.1f}s | ok={ok_so_far} | clean_pass={cp_so_far} ({100*cp_so_far/done:.1f}%)", flush=True)

    # Aggregate strict full-tier stats
    tier_stats = {}
    for tier in ("D3-A", "D3-B", "D3-C"):
        sub = [r for r in results if r["tier"] == tier]
        n = len(sub)
        n_ok = sum(1 for r in sub if r.get("ok"))
        cp = sum(1 for r in sub if r.get("clean_pass"))
        pns_cp = sum(1 for r in sub if r.get("pns_pass"))
        m_rout = sum(r.get("routability", 0.0) for r in sub) / max(1, n)
        m_time = sum(r.get("clean_elapsed_s", 0.0) for r in sub) / max(1, n)
        p_time = sum(r.get("pns_elapsed_s", 0.0) for r in sub) / max(1, n)
        both = [r for r in sub if r.get("clean_pass") and r.get("pns_pass") and r.get("clean_elapsed_s", 0) > 0]
        spd = (sum(r["pns_elapsed_s"] for r in both) / max(1e-6, sum(r["clean_elapsed_s"] for r in both))) if both else 0.0
        solved = [r for r in sub if r.get("clean_pass")]
        m_wl = sum(r.get("wirelength_mm", 0.0) for r in solved) / max(1, len(solved))
        m_vias = sum(r.get("vias", 0) for r in solved) / max(1, len(solved))
        by_layer = {}
        for l in sorted({r.get("layers", 2) for r in sub if r.get("ok")}):
            lsub = [r for r in sub if r.get("layers") == l]
            lcp = sum(1 for r in lsub if r.get("clean_pass"))
            by_layer[str(l)] = {"n": len(lsub), "cp": lcp, "cp_pct": round(100 * lcp / max(1, len(lsub)), 2)}
        tier_stats[tier] = {
            "n_boards": n, "n_ok": n_ok, "clean_pass": cp, "clean_pass_pct": round(100 * cp / max(1, n), 2),
            "pns_clean_pass": pns_cp, "pns_clean_pass_pct": round(100 * pns_cp / max(1, n), 2),
            "mean_routability": round(m_rout, 4), "mean_time_s": round(m_time, 3),
            "pns_mean_time_s": round(p_time, 3), "speedup_both_solved_x": round(spd, 2),
            "mean_wl_mm_solved": round(m_wl, 1), "mean_vias_solved": round(m_vias, 2),
            "by_layer": by_layer,
        }

    tot_n = len(results)
    tot_ok = sum(1 for r in results if r.get("ok"))
    tot_cp = sum(1 for r in results if r.get("clean_pass"))
    summary = {
        "total_boards": tot_n,
        "total_ok": tot_ok,
        "total_clean_pass": tot_cp,
        "total_clean_pass_pct": round(100 * tot_cp / max(1, tot_n), 2),
        "wall_clock_s": round(time.monotonic() - t0, 1),
        "tiers": tier_stats,
        "results": sorted(results, key=lambda x: (x["tier"], x["board_id"])),
    }
    (args.out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    print("\n=== FULL 677-BOARD ZERO-KICAD C++17 SUMMARY ===")
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}, indent=2))


if __name__ == "__main__":
    main()
