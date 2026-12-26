"""Causal ablation study on a stratified 30-board D3-C benchmark (including all 10 official D3-C test boards).

Evaluates 4 cleanly isolated configurations with the exact PCBWorld post-hoc evaluator:
  1. greedy_pns         (no Stage 1 PathFinder, no Stage 3 CD-RR, no restarts)
  2. pf_plus_pns        (Stage 1 PathFinder + Stage 2 PNS only; no Stage 3 CD-RR)
  3. pf_cdrr_no_restart (Stage 1 + Stage 2 + Stage 3 CD-RR; no closed-loop restarts)
  4. pf_cdrr_v32_full   (Full PF-CDRR v3.2; read from clean full_d3c_292_v32 run)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PCBWORLD_ROOT = Path(os.environ.get("PCBWORLD_ROOT", ROOT / "vendor" / "PCBWorld")).resolve()


def run_variant_board(board_id: str, variant: str, flags: dict, out_dir: Path, budget_s: float = 120.0) -> dict:
    rec_path = out_dir / variant / "logs" / f"{board_id}.json"
    if rec_path.is_file():
        return json.loads(rec_path.read_text())
    rec_path.parent.mkdir(parents=True, exist_ok=True)
    out_pcb = out_dir / variant / "boards" / f"{board_id}.kicad_pcb"
    out_pcb.parent.mkdir(parents=True, exist_ok=True)

    code = f"""
import json, sys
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
res = pf_cdrr.solve_standalone(
    in_pcb, out_pcb, project_path=pro,
    time_budget_s={float(budget_s)}, strip_existing=strip,
    enable_stage1={bool(flags['enable_stage1'])},
    enable_stage3={bool(flags['enable_stage3'])},
    enable_restarts={bool(flags['enable_restarts'])},
)
ev = eval_metrics.evaluate_one(str(out_pcb), str(pro), reward_config_name='pcbworld_reward', check_angle=45)
rec = {{
    'board_id': bid,
    'variant': {variant!r},
    'status': 'ok',
    'elapsed_s': res['elapsed_seconds'],
    'restarts_run': res.get('restarts_run', 0),
    'eval': {{
        'clean_pass_ep': bool(ev.get('routability', 0) >= 1.0 and ev.get('drv_errors_and_promoted_count', 99) == 0),
        'routability': float(ev.get('routability', 0.0)),
        'drv_ep': int(ev.get('drv_errors_and_promoted_count', 999)),
        'vias': int(ev.get('via_count', 0)),
        'wirelength_mm': float(ev.get('wirelength_mm', 0.0)),
    }},
}}
Path({str(rec_path)!r}).write_text(json.dumps(rec, indent=2))
"""
    env = os.environ.copy()
    env["KICAD_ENGINE_IPC"] = "0"
    env["DYLD_LIBRARY_PATH"] = str(PCBWORLD_ROOT / "build_rl/kicad/KiCad.app/Contents/Frameworks")
    env["PYTHONPATH"] = f"{PCBWORLD_ROOT / 'build_rl/pcbnew/python/rl'}:{PCBWORLD_ROOT}:{ROOT}:{ROOT / 'pf_core'}"
    t0 = time.monotonic()
    try:
        proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=int(budget_s + 90))
        if proc.returncode == 0 and rec_path.is_file():
            return json.loads(rec_path.read_text())
        rec = {"board_id": board_id, "variant": variant, "status": f"rc={proc.returncode}", "elapsed_s": round(time.monotonic() - t0, 2), "eval": {"clean_pass_ep": False, "routability": 0.0, "drv_ep": 999, "vias": 0, "wirelength_mm": 0.0}}
    except subprocess.TimeoutExpired:
        rec = {"board_id": board_id, "variant": variant, "status": "timeout", "elapsed_s": budget_s + 90, "eval": {"clean_pass_ep": False, "routability": 0.0, "drv_ep": 999, "vias": 0, "wirelength_mm": 0.0}}
    rec_path.write_text(json.dumps(rec, indent=2))
    return rec


def main() -> None:
    full_v32 = json.loads((ROOT / "experiments/full_d3c_292_v32/summary.json").read_text())
    by_id = {r["board_id"]: r for r in full_v32["results"]}

    # Deterministic 30-board D3-C ablation split:
    # 10 official D3-C test boards + 20 evenly spaced boards across the remaining 282 D3-C boards (includes 2L & 4L)
    test_ids = sorted(r["board_id"] for r in full_v32["results"] if r.get("in_official_test"))
    non_test = sorted(r["board_id"] for r in full_v32["results"] if not r.get("in_official_test"))
    step = len(non_test) // 20
    extra_ids = [non_test[i * step] for i in range(20)]
    boards = sorted(set(test_ids + extra_ids))
    print(f"Ablation split: {len(boards)} D3-C boards ({len(test_ids)} official test + {len(extra_ids)} stratified across D3-C)", flush=True)

    out_dir = ROOT / "experiments/ablation_d3c_30"
    out_dir.mkdir(parents=True, exist_ok=True)

    variants = [
        ("greedy_pns", {"enable_stage1": False, "enable_stage3": False, "enable_restarts": False}),
        ("pf_plus_pns", {"enable_stage1": True, "enable_stage3": False, "enable_restarts": False}),
        ("pf_cdrr_no_restart", {"enable_stage1": True, "enable_stage3": True, "enable_restarts": False}),
    ]

    summary = {"boards": boards, "variants": {}}
    t0 = time.monotonic()
    for vname, flags in variants:
        vt0 = time.monotonic()
        recs = []
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = [ex.submit(run_variant_board, b, vname, flags, out_dir, 120.0) for b in boards]
            for fut in as_completed(futs):
                recs.append(fut.result())
        n = len(recs)
        cp = sum(1 for r in recs if r["eval"]["clean_pass_ep"])
        mr = sum(r["eval"]["routability"] for r in recs) / n
        mt = sum(r["elapsed_s"] for r in recs) / n
        mv = sum(r["eval"]["vias"] for r in recs) / n
        mwl = sum(r["eval"]["wirelength_mm"] for r in recs) / n
        summary["variants"][vname] = {
            "cp": cp, "n": n, "cp_pct": round(100.0 * cp / n, 2),
            "mean_routability": round(mr, 4), "mean_time_s": round(mt, 2),
            "mean_vias": round(mv, 2), "mean_wl_mm": round(mwl, 1),
            "wall_s": round(time.monotonic() - vt0, 1),
        }
        print(f"  {vname:20s}: CP={cp:2d}/{n} ({100*cp/n:5.1f}%) | Rout={mr:.4f} | Vias={mv:5.1f} | WL={mwl:7.1f}mm | MeanT={mt:5.1f}s (wall {time.monotonic()-vt0:.1f}s)", flush=True)

    # Full v3.2 from clean full_d3c_292_v32 run
    full_recs = [by_id[b] for b in boards]
    n = len(full_recs)
    cp = sum(1 for r in full_recs if r["eval"]["clean_pass_ep"])
    mr = sum(r["eval"]["routability"] for r in full_recs) / n
    mt = sum(r["elapsed_s"] for r in full_recs) / n
    mv = sum(r["eval"]["vias"] for r in full_recs) / n
    mwl = sum(r["eval"]["wirelength_mm"] for r in full_recs) / n
    summary["variants"]["pf_cdrr_v32_full"] = {
        "cp": cp, "n": n, "cp_pct": round(100.0 * cp / n, 2),
        "mean_routability": round(mr, 4), "mean_time_s": round(mt, 2),
        "mean_vias": round(mv, 2), "mean_wl_mm": round(mwl, 1),
    }
    print(f"  {'pf_cdrr_v32_full':20s}: CP={cp:2d}/{n} ({100*cp/n:5.1f}%) | Rout={mr:.4f} | Vias={mv:5.1f} | WL={mwl:7.1f}mm | MeanT={mt:5.1f}s", flush=True)
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2))
    print(f"\nAblation complete in {time.monotonic()-t0:.1f}s!", flush=True)


if __name__ == "__main__":
    main()
