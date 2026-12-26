"""Full official PCBWorld-Bench evaluation runner for standalone PF-CDRR.

Runs 100% standalone PF-CDRR (zero FreeRouting, zero ML training) over an entire
official D3 tier (`easy` = 99 D3-A, `medium` = 286 D3-B, `hard` = 292 D3-C) from
bare unrouted boards, scoring EVERY board with PCBWorld's exact `eval.metrics.evaluate_one`
post-hoc KiCad 9.0.8 evaluator (45-deg angle check, promoted dangling checks).
Every failure/crash counts as 0 in the full-tier denominator (matching Table 30).
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PCBWORLD_ROOT = Path(os.environ.get("PCBWORLD_ROOT", ROOT / "vendor" / "PCBWorld")).resolve()


def _run_one_isolated(board_id: str, out_dir_str: str, budget_s: float) -> dict:
    """Run each board in its own fresh subprocess so a rare C++ KiCad crash on one
    board can NEVER bring down the worker pool or corrupt global KiCad state."""
    out_dir = Path(out_dir_str)
    rec_path = out_dir / "logs" / f"{board_id}.json"
    if rec_path.is_file():
        try:
            return json.loads(rec_path.read_text())
        except Exception:
            pass

    rec_path.parent.mkdir(parents=True, exist_ok=True)
    out_pcb = out_dir / "boards" / f"{board_id}_pfcdrr.kicad_pcb"
    out_pcb.parent.mkdir(parents=True, exist_ok=True)

    worker_code = f"""
import json, sys, time
from pathlib import Path
for p in ({str(ROOT)!r}, {str(ROOT / 'pf_core')!r}, {str(PCBWORLD_ROOT)!r}):
    if p not in sys.path:
        sys.path.insert(0, p)
import pf_cdrr
from eval import metrics as eval_metrics

bid = {board_id!r}
data_root = Path({str(PCBWORLD_ROOT / 'var/datasets/PCBench')!r})
dsn_dir = data_root / 'exacad_sorted_dsn' / bid
sorted_dir = data_root / 'exacad_sorted' / bid
if (dsn_dir / 'processed_v9_guide_v3_unrouted.kicad_pcb').is_file():
    in_pcb = dsn_dir / 'processed_v9_guide_v3_unrouted.kicad_pcb'
    pro = dsn_dir / 'processed_v9_guide_v3_unrouted.kicad_pro'
    strip = False
else:
    in_pcb = sorted_dir / 'processed_v9_guide_v3.kicad_pcb'
    pro = sorted_dir / 'processed_v9_guide_v3.kicad_pro'
    strip = True

out_pcb = Path({str(out_pcb)!r})
res = pf_cdrr.solve_standalone(in_pcb, out_pcb, project_path=pro, time_budget_s={float(budget_s)}, strip_existing=strip)
ev = eval_metrics.evaluate_one(str(out_pcb), str(pro), reward_config_name='pcbworld_reward', check_angle=45)
cp_err = bool(ev.get('routability', 0) >= 1.0 and ev.get('drv_errors_only_count', 99) == 0)
cp_ep = bool(ev.get('routability', 0) >= 1.0 and ev.get('drv_errors_and_promoted_count', 99) == 0)
rec = {{
    'board_id': bid,
    'status': 'ok',
    'copper_layers': res['copper_layers'],
    'elapsed_s': res['elapsed_seconds'],
    'pf_ms': (res['stage1_pathfinder'] or {{}}).get('elapsed_ms', 0.0),
    's2_routed': (res['stage2_pns'] or {{}}).get('routed_edges', 0),
    's2_rem': (res['stage2_pns'] or {{}}).get('remaining_edges', 0),
    'n_s3': res['n_stage3_decisions'],
    'eval': {{
        'clean_pass_ep': cp_ep,
        'clean_pass_err': cp_err,
        'routability': float(ev.get('routability', 0.0)),
        'drv_errors_only': int(ev.get('drv_errors_only_count', 999)),
        'drv_ep': int(ev.get('drv_errors_and_promoted_count', 999)),
        'vias': int(ev.get('via_count', 0)),
        'wirelength_mm': float(ev.get('wirelength_mm', 0.0)),
        'final_potential': float(ev.get('final_potential', 0.0)),
    }},
}}
Path({str(rec_path)!r}).write_text(json.dumps(rec, indent=2))
"""
    env = os.environ.copy()
    env["KICAD_ENGINE_IPC"] = "0"
    env["DYLD_LIBRARY_PATH"] = str(PCBWORLD_ROOT / "build_rl/kicad/KiCad.app/Contents/Frameworks")
    env["PYTHONPATH"] = f"{PCBWORLD_ROOT / 'build_rl/pcbnew/python/rl'}:{PCBWORLD_ROOT}:{ROOT}:{ROOT / 'pf_core'}"
    hard_timeout = int(budget_s + 90)
    t0 = time.monotonic()
    try:
        proc = subprocess.run(
            [sys.executable, "-c", worker_code],
            env=env,
            capture_output=True,
            text=True,
            timeout=hard_timeout,
        )
        if proc.returncode == 0 and rec_path.is_file():
            return json.loads(rec_path.read_text())
        err_tail = (proc.stderr or proc.stdout or "")[-400:].strip()
        rec = {
            "board_id": board_id,
            "status": f"rc={proc.returncode}: {err_tail}",
            "elapsed_s": round(time.monotonic() - t0, 2),
            "eval": {"clean_pass_ep": False, "clean_pass_err": False, "routability": 0.0, "drv_errors_only": None, "drv_ep": None, "vias": None, "wirelength_mm": None},
        }
    except subprocess.TimeoutExpired:
        rec = {
            "board_id": board_id,
            "status": f"hard_timeout_{hard_timeout}s",
            "elapsed_s": float(hard_timeout),
            "eval": {"clean_pass_ep": False, "clean_pass_err": False, "routability": 0.0, "drv_errors_only": None, "drv_ep": None, "vias": None, "wirelength_mm": None},
        }
    rec_path.write_text(json.dumps(rec, indent=2))
    return rec


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--tier", choices=("easy", "medium", "hard"), required=True)
    ap.add_argument("--budget", type=float, default=60.0)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--out-dir", type=Path, required=True)
    args = ap.parse_args()

    d3 = json.loads((PCBWORLD_ROOT / "configs/datasets/d3.json").read_text())
    boards = sorted(d3[args.tier]["train"])
    test_set = set(d3[args.tier]["test"])

    # Load board metadata (layers, pins, nets)
    meta_by_suffix = {}
    csv_path = PCBWORLD_ROOT / "var/datasets/PCBench/exacad_sorted/pcb_characteristics_exacad_sorted.csv"
    with open(csv_path) as f:
        for row in csv.DictReader(f):
            meta_by_suffix[row["sample"].strip()] = {
                "layers": int(row["layers"]),
                "pins": int(row["pins"]),
                "nets": int(row["nets"]),
            }

    args.out_dir.mkdir(parents=True, exist_ok=True)
    t_start = time.monotonic()
    print(f"=== FULL STANDALONE PF-CDRR on D3 tier={args.tier} ({len(boards)} boards, budget={args.budget}s, workers={args.workers}) ===", flush=True)

    results = []
    done = 0
    cp_ep_running = 0
    cp_err_running = 0
    with ProcessPoolExecutor(max_workers=args.workers) as ex:
        futs = {ex.submit(_run_one_isolated, b, str(args.out_dir), args.budget): b for b in boards}
        for fut in as_completed(futs):
            r = fut.result()
            bid = r["board_id"]
            m = meta_by_suffix.get(bid) or meta_by_suffix.get(bid.split("_", 1)[1], {"layers": 2, "pins": 0, "nets": 0})
            r["layers"] = m["layers"]
            r["pins"] = m["pins"]
            r["nets"] = m["nets"]
            r["in_official_test"] = bid in test_set
            results.append(r)
            done += 1
            ev = r["eval"]
            if ev["clean_pass_ep"]:
                cp_ep_running += 1
            if ev["clean_pass_err"]:
                cp_err_running += 1
            if done % 10 == 0 or done == len(boards) or r["status"] != "ok":
                print(
                    f"  [{done:3d}/{len(boards)}] CP[ep]={cp_ep_running}/{done} ({100*cp_ep_running/done:5.1f}%) "
                    f"CP[err]={cp_err_running}/{done} ({100*cp_err_running/done:5.1f}%) | "
                    f"last={bid[:35]:35s} L={r['layers']} p={r['pins']:4d} r={ev['routability']:.3f} drv={ev['drv_ep']} t={r['elapsed_s']:.1f}s st={r['status'][:20]}",
                    flush=True,
                )

    results.sort(key=lambda x: x["board_id"])
    n = len(results)
    n_ok = sum(1 for r in results if r["status"] == "ok")
    n_cp_ep = sum(1 for r in results if r["eval"]["clean_pass_ep"])
    n_cp_err = sum(1 for r in results if r["eval"]["clean_pass_err"])
    mean_r = sum(r["eval"]["routability"] for r in results) / max(n, 1)
    ok_rows = [r for r in results if r["status"] == "ok"]
    mean_vias = sum(r["eval"]["vias"] for r in ok_rows) / max(len(ok_rows), 1)
    mean_wl = sum(r["eval"]["wirelength_mm"] for r in ok_rows) / max(len(ok_rows), 1)
    mean_t = sum(r["elapsed_s"] for r in results) / max(n, 1)

    # Layer breakdown
    by_layer = {}
    for l_val in sorted({r["layers"] for r in results}):
        sub = [r for r in results if r["layers"] == l_val]
        by_layer[str(l_val)] = {
            "n": len(sub),
            "cp_ep": sum(1 for r in sub if r["eval"]["clean_pass_ep"]),
            "cp_err": sum(1 for r in sub if r["eval"]["clean_pass_err"]),
            "cp_ep_pct": round(100.0 * sum(1 for r in sub if r["eval"]["clean_pass_ep"]) / len(sub), 2),
            "cp_err_pct": round(100.0 * sum(1 for r in sub if r["eval"]["clean_pass_err"]) / len(sub), 2),
            "mean_routability": round(sum(r["eval"]["routability"] for r in sub) / len(sub), 4),
            "mean_time_s": round(sum(r["elapsed_s"] for r in sub) / len(sub), 2),
        }

    summary = {
        "tier": args.tier,
        "n_boards": n,
        "n_ok": n_ok,
        "budget_s": args.budget,
        "wall_clock_total_s": round(time.monotonic() - t_start, 1),
        "cp_ep_count": n_cp_ep,
        "cp_ep_pct": round(100.0 * n_cp_ep / n, 2),
        "cp_err_count": n_cp_err,
        "cp_err_pct": round(100.0 * n_cp_err / n, 2),
        "mean_routability": round(mean_r, 4),
        "mean_vias_ok": round(mean_vias, 2),
        "mean_wirelength_mm_ok": round(mean_wl, 1),
        "mean_time_s": round(mean_t, 2),
        "by_layer": by_layer,
        "results": results,
    }
    (args.out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    print("\n" + "=" * 72, flush=True)
    print(f"DONE tier={args.tier} ({n} boards, ok={n_ok}) in {summary['wall_clock_total_s']}s wall-clock:", flush=True)
    print(f"  Clean Pass (err+prom, strict): {n_cp_ep}/{n} ({summary['cp_ep_pct']}%)", flush=True)
    print(f"  Clean Pass (error-only, CADET): {n_cp_err}/{n} ({summary['cp_err_pct']}%)", flush=True)
    print(f"  Mean Routability: {summary['mean_routability']:.4f} | Mean Vias: {summary['mean_vias_ok']} | Mean WL: {summary['mean_wirelength_mm_ok']}mm | Mean Time: {summary['mean_time_s']}s", flush=True)
    for lv, st in by_layer.items():
        print(f"    {lv}-Layer ({st['n']:3d}): CP[ep]={st['cp_ep']}/{st['n']} ({st['cp_ep_pct']}%) | CP[err]={st['cp_err']}/{st['n']} ({st['cp_err_pct']}%) | Rout={st['mean_routability']:.4f} | t={st['mean_time_s']}s", flush=True)


if __name__ == "__main__":
    main()
