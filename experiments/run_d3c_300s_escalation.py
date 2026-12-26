"""Two-stage anytime escalation experiment on D3-C:
Boards that did not reach Clean Pass in the 120s initial pass are escalated to a 300s
pass (total combined budget <= 420s, still 4.3x shorter than FreeRouting's 1,800s cap!).

Evaluates every board with the exact PCBWorld post-hoc KiCad 9.0.8 evaluator.
"""

from __future__ import annotations

import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "experiments"))
import benchmark_full_d3 as bfd  # noqa: E402


def main() -> None:
    base_sum = json.loads((ROOT / "experiments/full_d3c_292_v32/summary.json").read_text())
    unresolved = sorted(
        r["board_id"]
        for r in base_sum["results"]
        if not r["eval"]["clean_pass_ep"] and r["eval"]["routability"] >= 0.85
    )
    print(
        f"=== PF-CDRR v3.2 300s Anytime Escalation on {len(unresolved)} unresolved D3-C boards (r>=0.85) ===",
        flush=True,
    )
    out_dir = ROOT / "experiments/d3c_v32_300s_escalation"
    out_dir.mkdir(parents=True, exist_ok=True)

    t0 = time.monotonic()
    done = 0
    rescued = 0
    results = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(bfd._run_one_isolated, bid, str(out_dir), 300.0): bid for bid in unresolved}
        for fut in as_completed(futs):
            r = fut.result()
            results.append(r)
            done += 1
            ev = r["eval"]
            if ev["clean_pass_ep"]:
                rescued += 1
            if ev["clean_pass_ep"] or done % 10 == 0 or done == len(unresolved):
                print(
                    f"  [{done:2d}/{len(unresolved)}] ESCALATION RESCUED=+{rescued} "
                    f"(D3-C total={214+rescued}/292 = {100*(214+rescued)/292:.2f}%) | "
                    f"{r['board_id'][:34]:34s} CP={str(ev['clean_pass_ep']):5s} r={ev['routability']:.3f} "
                    f"drv={ev['drv_ep']} t={r['elapsed_s']:.1f}s",
                    flush=True,
                )

    out = {
        "base_cp": base_sum["cp_ep_count"],
        "n_escalated": len(unresolved),
        "rescued_at_300s": rescued,
        "combined_cp": base_sum["cp_ep_count"] + rescued,
        "combined_cp_pct": round(100.0 * (base_sum["cp_ep_count"] + rescued) / 292.0, 2),
        "wall_s": round(time.monotonic() - t0, 1),
        "results": sorted(results, key=lambda x: x["board_id"]),
    }
    (out_dir / "summary.json").write_text(json.dumps(out, indent=2))
    print(
        f"\nDONE 300s Escalation in {out['wall_s']}s: +{rescued}/{len(unresolved)} rescued -> "
        f"{out['combined_cp']}/292 ({out['combined_cp_pct']}%) Clean Pass (<=420s total, 4.3x under FreeRouting 1,800s)!",
        flush=True,
    )


if __name__ == "__main__":
    main()
