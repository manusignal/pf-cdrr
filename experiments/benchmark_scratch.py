"""Route whole boards from nothing, on published test splits and on boards never used in development.

    python3 experiments/benchmark_scratch.py --set d3b_test --router ours --out DIR [--run 2]

Sets: synthetic (made by the generator of arXiv:2611.16913), d3a (99) and d3b_test (141, the split of arXiv:2611.16913), d3c (292), and unseen, the PCBench
boards outside D3 whose parts alone break no rule. Each result is scored by PCBWorld's evaluator, then
audited: parts, pads, outline and rules must equal the input, no human track may remain, and KiCad's
command line DRC may report no open connection and no error that the bare board did not already have.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "route"), str(ROOT / "experiments")]
import specctra_eco as eco  # noqa: E402

DATA = eco.PCBWORLD_ROOT / "var/datasets"


def boards(name, split):
    if name == "synthetic":
        return [("%s_%s" % (p.parent.name, p.stem), p) for p in sorted(Path(split).glob("*/board_*.kicad_pcb"))]
    d3 = json.loads((eco.PCBWORLD_ROOT / "configs/datasets/d3.json").read_text())
    tier = dict(d3a="easy", d3b="medium", d3c="hard").get(name)
    if tier or name == "d3b_test":
        ids = d3[tier]["train"] if tier else json.loads(Path(split).read_text())["medium"]["test"]
        return [(b, DATA / "PCBench/exacad_sorted" / b / "processed_v9_guide_v3.kicad_pcb") for b in ids]
    known = {b.split("_", 1)[1] for t in ("easy", "medium", "hard") for b in d3[t]["train"]}
    return [(p.parent.name, p) for p in sorted((DATA / "pcbench_work/v9").glob("*/processed.kicad_pcb")) if p.parent.name not in known]


def one(name, path, router, budget, unseen):
    import board
    import native
    path = Path(path)
    project = path.with_suffix(".kicad_pro")
    row = dict(board=name, router=router)
    with tempfile.TemporaryDirectory() as d:
        bare, out = board.stage(d, "bare", b"", project.read_bytes()), board.stage(d, "out", b"", project.read_bytes())
        eco._run_py_isolated(f"""
import json, pcbnew
b = pcbnew.LoadBoard({str(path)!r})
held = list(b.GetTracks())
for t in held:
    b.Remove(t)
pcbnew.SaveBoard({str(bare)!r}, b)
print(json.dumps(len(held)))
""", engine=True)
        bare.with_suffix(".kicad_pro").write_bytes(project.read_bytes())
        start = native.run(bare)
        key = lambda v: (v["type"], *sorted(i["uuid"] for i in v["items"]))
        own = Counter(map(key, start["violations"]))
        row["bare_errors"], row["open"] = sum(own.values()), len(start["unconnected_items"])
        if unseen:
            layers = len(board.snapshot(bare)["cu_layers"])
            if own or not start["unconnected_items"] or layers != 2:
                return dict(row, status="not_eligible")
        began = time.monotonic()
        if router == "freerouting":
            import routers
            routers.BUDGET = budget
            eco._run_py_isolated  # The adapter exports, routes, imports and cleans up.
            try:
                routers.freerouting(str(bare), str(out), str(project), [], False)
            except RuntimeError as exc:
                return dict(row, status="failed", seconds=round(time.monotonic() - began, 1), reason=str(exc)[-160:], clean=False, routability=0)
        else:
            off = "enable_stage1=False, enable_stage3=False, enable_restarts=False, " if router == "single" else ""
            got = eco._run_py_isolated(f"""
import json
from pathlib import Path
import pf_cdrr
r = pf_cdrr.solve_standalone(Path({str(bare)!r}), Path({str(out)!r}), project_path=Path({str(project)!r}), time_budget_s={float(budget)!r}, {off}strip_existing=False)
print(json.dumps(dict(seconds=r["elapsed_seconds"])))
""", timeout=int(budget) + 240)
            row["solver_seconds"] = got["seconds"]
        row["seconds"] = round(time.monotonic() - began, 2)
        out.with_suffix(".kicad_pro").write_bytes(project.read_bytes())
        ev = eco._run_py_isolated(f"""
import json
from eval.metrics import evaluate_one
r = evaluate_one({str(out)!r}, {str(project)!r}, reward_config_name="pcbworld_reward", check_angle=45)
print(json.dumps(dict(routability=float(r["routability"]), errors=int(r["drv_errors_only_count"]), strict=int(r["drv_errors_and_promoted_count"]),
                      vias=int(r["via_count"]), wire=float(r["wirelength_mm"]))))
""")
        row.update(ev, clean=ev["routability"] >= 1 and ev["errors"] == 0, clean_strict=ev["routability"] >= 1 and ev["strict"] == 0)
        a, b, done = board.snapshot(bare), board.snapshot(out), native.run(out)
        same = all(a[k] == b[k] for k in ("cu_layers", "parts", "pads", "nets")) and board.same_outline(a["outlines"], b["outlines"])
        row["audit"] = dict(only_copper_changed=same, bare_had_no_track=not a["tracks"] and not a["vias"], open=len(done["unconnected_items"]),
                            new_errors=dict(Counter(k[0] for k in (Counter(map(key, done["violations"])) - own).elements())))
        return dict(row, status="ok")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--set", dest="name", choices=["d3a", "d3b", "d3b_test", "d3c", "unseen", "synthetic"])
    ap.add_argument("--split", help="d3_medium_half.json from the CADET repository, or the folder its generator wrote for synthetic")
    ap.add_argument("--router", choices=["ours", "single", "freerouting"], default="ours")
    ap.add_argument("--budget", type=int, default=45)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--only", type=Path, help="board names or paths, one per line, such as the lists of arXiv:2611.08175")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--one", nargs=3)
    args = ap.parse_args()
    if args.one:
        print("RESULT " + json.dumps(one(args.one[0], args.one[1], args.router, args.budget, args.one[2] in ("unseen", "synthetic"))))
        return
    args.out.parent.mkdir(parents=True, exist_ok=True)
    wanted = {Path(l.strip()).parent.name or l.strip() for l in args.only.read_text().splitlines()} if args.only else None

    def run(item):
        try:
            p = subprocess.run([sys.executable, "-B", __file__, "--router", args.router, "--budget", str(args.budget), "--one", item[0], str(item[1]), args.name],
                               capture_output=True, text=True, timeout=args.budget + 700)
            line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
            return json.loads(line[7:]) if line else dict(board=item[0], status="error", clean=False, routability=0, reason=p.stderr[-200:])
        except subprocess.TimeoutExpired:
            return dict(board=item[0], status="timeout", clean=False, routability=0)

    rows = []
    with ThreadPoolExecutor(args.workers) as pool, args.out.open("w") as stream:
        for row in pool.map(run, [b for b in boards(args.name, args.split) if wanted is None or b[0] in wanted]):
            rows.append(row)
            stream.write(json.dumps(row) + "\n")
            stream.flush()
    use = [r for r in rows if r["status"] != "not_eligible"]
    good = [r for r in use if r.get("clean")]
    print(json.dumps(dict(set=args.name, router=args.router, boards=len(use), clean=len(good), percent=round(100 * len(good) / len(use), 1),
          routability=round(100 * sum(r["routability"] for r in use) / len(use), 2), mean_seconds=round(sum(r.get("seconds", args.budget) for r in use) / len(use), 1),
          statuses=dict(Counter(r["status"] for r in rows)),
          audit_failures=sum(not (r["audit"]["only_copper_changed"] and r["audit"]["bare_had_no_track"]) for r in use if "audit" in r),
          clean_but_kicad_disagrees=[(r["board"], r["audit"]["open"], r["audit"]["new_errors"]) for r in good if r["audit"]["open"] or r["audit"]["new_errors"]][:8],
          vias=round(sum(r.get("vias", 0) for r in use) / len(use), 1), wire=round(sum(r.get("wire", 0) for r in use) / len(use)))))


if __name__ == "__main__":
    main()
