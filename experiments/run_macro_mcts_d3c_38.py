"""Full 38-Board Deadlocked D3-C Near-Miss Rescue Benchmark for MACRO-MCTS.

Runs process-isolated Reversible Macro-Action Conflict-Graph UCB1 MCTS (`macro_mcts.py`)
starting directly from the stalled `PF-CDRR v3.2` (`<=420 s`) checkpoints on ALL 38
unresolved `D3-C` near-miss boards (`routability >= 0.95` and `clean_pass_ep == False`).

Every output board is independently verified with unmodified KiCad 9.0.8:
`eval.metrics.evaluate_one(..., reward_config_name="pcbworld_reward", check_angle=45)`.
Also saves step-by-step copper snapshots for rescued multi-step boards!
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PCBWORLD_ROOT = Path(os.environ.get("PCBWORLD_ROOT", ROOT / "vendor" / "PCBWorld")).resolve()


def _run_one(board_id: str, inp_pcb: Path, proj: Path, out_dir: Path, budget_s: float, max_depth: int, max_nodes: int) -> dict:
    out_pcb = out_dir / "boards" / f"{board_id}_mcts.kicad_pcb"
    out_pcb.parent.mkdir(parents=True, exist_ok=True)
    snap_dir = out_dir / "snapshots" / board_id
    if proj.exists():
        shutil.copy2(proj, out_pcb.with_suffix(".kicad_pro"))

    code = f"""
import json, sys
from pathlib import Path
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(PCBWORLD_ROOT)!r})
import macro_mcts
from eval.metrics import evaluate_one

res = macro_mcts.rescue_with_macro_mcts(
    Path({str(inp_pcb)!r}),
    Path({str(out_pcb)!r}),
    project_path=Path({str(proj)!r}) if Path({str(proj)!r}).exists() else None,
    time_budget_s={budget_s},
    max_depth={max_depth},
    max_nodes={max_nodes},
    snapshot_dir=Path({str(snap_dir)!r}),
)
ev = evaluate_one(
    {str(out_pcb)!r},
    {str(proj)!r} if Path({str(proj)!r}).exists() else None,
    reward_config_name="pcbworld_reward",
    check_angle=45,
)
rout = float(ev.get("routability", 0.0))
err = int(ev.get("drv_errors_only_count", 999))
ep = int(ev.get("drv_errors_and_promoted_count", 999))
res["eval"] = {{
    "clean_pass_ep": bool(rout >= 1.0 and ep == 0),
    "clean_pass_err": bool(rout >= 1.0 and err == 0),
    "routability": round(rout, 4),
    "drv_errors_only": err,
    "drv_ep": ep,
    "vias": int(ev.get("via_count", 0)),
    "wirelength_mm": round(float(ev.get("wirelength_mm", 0.0)), 2),
}}
res["ok"] = True
print(json.dumps(res))
"""
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(map(str, [PCBWORLD_ROOT / "build_rl/pcbnew/python/rl", PCBWORLD_ROOT, ROOT, ROOT / "pf_core"]))
    if sys.platform == "darwin":
        env["DYLD_LIBRARY_PATH"] = str(PCBWORLD_ROOT / "build_rl/kicad/KiCad.app/Contents/Frameworks")
    env["KICAD_ENGINE_IPC"] = "0"
    try:
        proc = subprocess.run(
            [sys.executable, "-c", code],
            env=env,
            capture_output=True,
            text=True,
            timeout=int(budget_s + 180),
        )
        if proc.returncode != 0:
            return {
                "board_id": board_id, "ok": False, "rescued_clean_pass": False,
                "eval": {"clean_pass_ep": False, "routability": 0.0, "drv_ep": 999},
                "error": (proc.stderr or proc.stdout)[-400:],
            }
        lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("{")]
        payload = json.loads(lines[-1])
        payload["board_id"] = board_id
        return payload
    except Exception as exc:
        return {
            "board_id": board_id, "ok": False, "rescued_clean_pass": False,
            "eval": {"clean_pass_ep": False, "routability": 0.0, "drv_ep": 999},
            "error": str(exc)[:300],
        }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--budget", type=float, default=90.0)
    ap.add_argument("--max-depth", type=int, default=4)
    ap.add_argument("--max-nodes", type=int, default=48)
    ap.add_argument("--out-dir", type=Path, default=ROOT / "experiments" / "macro_mcts_d3c_38")
    ap.add_argument("--runs", type=Path, default=ROOT / "experiments", help="Directory containing the previous stages")
    args = ap.parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    base = json.loads((args.runs / "full_d3c_292_v32/summary.json").read_text())
    esc = json.loads((args.runs / "d3c_v32_300s_escalation/summary.json").read_text())
    esc_map = {r["board_id"]: r for r in esc["results"]}

    tasks = []
    meta_by_id = {}
    for r in base["results"]:
        bid = r["board_id"]
        er = esc_map.get(bid, r)
        ev = er["eval"]
        if not ev["clean_pass_ep"] and ev["routability"] >= 0.95:
            p_esc = args.runs / "d3c_v32_300s_escalation/boards" / f"{bid}_pfcdrr.kicad_pcb"
            p_base = args.runs / "full_d3c_292_v32/boards" / f"{bid}_pfcdrr.kicad_pcb"
            inp = p_esc if bid in esc_map else p_base
            if not inp.is_file():
                raise FileNotFoundError(f"Missing selected checkpoint: {inp}")
            proj = inp.with_suffix(".kicad_pro")
            tasks.append((bid, inp, proj))
            meta_by_id[bid] = {
                "layers": r["layers"], "pins": r["pins"], "nets": r["nets"],
                "prev_rout": ev["routability"], "prev_drv_ep": ev["drv_ep"],
            }

    print(f"Launching MACRO-MCTS on ALL {len(tasks)} deadlocked D3-C near-miss boards "
          f"(workers={args.workers}, budget={args.budget}s, depth={args.max_depth})...", flush=True)
    t0 = time.monotonic()
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as ex:
        futs = {
            ex.submit(_run_one, bid, inp, proj, args.out_dir, args.budget, args.max_depth, args.max_nodes): bid
            for bid, inp, proj in tasks
        }
        for idx, fut in enumerate(concurrent.futures.as_completed(futs), 1):
            r = fut.result()
            r.update(meta_by_id[r["board_id"]])
            results.append(r)
            cp = bool((r.get("eval") or {}).get("clean_pass_ep", False))
            tag = "RESCUED CLEAN PASS!" if cp else f"rem=({r.get('final_unrouted','?')}u,{r.get('final_dangling','?')}d)"
            seq_len = len(r.get("winning_sequence") or [])
            print(f"  [{idx:2d}/{len(tasks)}] {r['board_id']:38s} {r['layers']}L {r['pins']:4d}p | "
                  f"{tag:22s} | depth={seq_len} nodes={r.get('nodes_created',0)} exp={r.get('expansions',0)} "
                  f"t={r.get('elapsed_s',0)}s", flush=True)

    results.sort(key=lambda x: x["board_id"])
    n_rescued = sum(1 for r in results if (r.get("eval") or {}).get("clean_pass_ep"))
    n_rescued_multistep = sum(
        1 for r in results
        if (r.get("eval") or {}).get("clean_pass_ep") and len(r.get("winning_sequence") or []) >= 2
    )
    n_ok = sum(1 for r in results if r.get("ok"))
    prev = sum(esc_map.get(r["board_id"], r)["eval"]["clean_pass_ep"] for r in base["results"])
    new_d3c_cp = prev + n_rescued
    # Only report an overall score when the corresponding A and B runs exist.
    others = [args.runs / name / "summary.json" for name in ("full_d3a_99_v32", "full_d3b_286_v32")]
    new_all_cp = None
    if all(p.is_file() for p in others):
        new_all_cp = new_d3c_cp + sum(json.loads(p.read_text())["cp_ep_count"] for p in others)

    summary = {
        "n_near_miss_tested": len(results),
        "n_ok": n_ok,
        "rescued_clean_pass": n_rescued,
        "rescued_pct_of_near_misses": round(100.0 * n_rescued / max(1, len(results)), 2),
        "rescued_multistep_depth_ge2": n_rescued_multistep,
        "prev_d3c_clean_pass": prev,
        "new_d3c_clean_pass": new_d3c_cp,
        "new_d3c_clean_pass_pct": round(100.0 * new_d3c_cp / 292, 2),
        "new_all_d3_677_clean_pass": new_all_cp,
        "new_all_d3_677_clean_pass_pct": round(100.0 * new_all_cp / 677, 2) if new_all_cp is not None else None,
        "wall_clock_s": round(time.monotonic() - t0, 1),
        "results": results,
    }
    (args.out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    print("\n=== MACRO-MCTS 38-BOARD D3-C DEADLOCK RESCUE SUMMARY ===")
    print(f"Rescued: {n_rescued}/{len(results)} ({summary['rescued_pct_of_near_misses']}%) "
          f"| multi-step (depth>=2): {n_rescued_multistep}")
    print(f"D3-C Clean Pass: {prev}/292 -> {new_d3c_cp}/292 ({summary['new_d3c_clean_pass_pct']}%)")
    if new_all_cp is not None:
        print(f"All D3 (677) Clean Pass: {new_all_cp}/677 ({summary['new_all_d3_677_clean_pass_pct']}%)")


if __name__ == "__main__":
    main()
