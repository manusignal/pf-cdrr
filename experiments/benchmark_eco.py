"""Replay one synthetic engineering change per board through ManuRouter.

For each routed board, move one small component by 1 to 2 mm, then ask ManuRouter for
verified repairs exactly as the product does. Every board is counted, including
boards ManuRouter refuses and searches that find nothing.

    python3 experiments/benchmark_eco.py --boards /path/to/dir --out /path/to/run --workers 6

``--boards`` holds either ``<name>/processed.kicad_pcb`` folders (PCBench as
prepared by PCBWorld) or ``*.kicad_pcb`` files, each with its project file.
"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import random
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "route"))
MM = 1_000_000
SHIFTS = [(dx * m, dy * m) for m in (1.0, 2.0) for dx, dy in
          ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1))]


def discover(folder):
    found = {}
    for path in sorted(folder.glob("*/processed.kicad_pcb")):
        found[path.parent.name] = path
    for path in sorted(folder.glob("*.kicad_pcb")):
        found[path.stem] = path
    return {name: path for name, path in found.items() if path.with_suffix(".kicad_pro").is_file()}


def box(pads, grow):
    xs = [p[3] for p in pads] + [p[11] for p in pads]
    ys = [p[4] for p in pads] + [p[12] for p in pads]
    reach = max(max(p[5], p[6]) for p in pads) / 2 + grow
    return min(xs) - reach, min(ys) - reach, max(xs) + reach, max(ys) + reach


def moves(scene, seed):
    """Small routed parts and shifts that keep them clear of other parts and inside the board."""
    by_part, routed = {}, {t[0] for t in scene["tracks"]}
    for pad in scene["pads"]:
        by_part.setdefault(pad[0], []).append(pad)
    names = Counter(part[0] for part in scene["parts"])
    edge = [pt for ring in scene["outlines"] for pt in ring]
    left, top = min(x for x, _ in edge), min(y for _, y in edge)
    right, bottom = max(x for x, _ in edge), max(y for _, y in edge)
    boxes = {ref: box(pads, 0.25 * MM) for ref, pads in by_part.items()}
    options = []
    for ref, pads in sorted(by_part.items()):
        if names[ref] != 1 or not 2 <= len(pads) <= 6 or not any(p[2] in routed for p in pads):
            continue
        a, b, c, d = boxes[ref]
        for dx, dy in SHIFTS:
            x, y, u, v = a + dx * MM, b + dy * MM, c + dx * MM, d + dy * MM
            if x < left or y < top or u > right or v > bottom:
                continue
            if any(other != ref and x < q[2] and q[0] < u and y < q[3] and q[1] < v for other, q in boxes.items()):
                continue
            options.append((ref, (dx, dy), len(pads)))
    random.Random(seed).shuffle(options)
    seen, picked = set(), []
    for ref, shift, count in options:
        if ref not in seen:
            seen.add(ref)
            picked.append((ref, shift, count))
    return picked


def one(name, path):
    import board
    import search
    record = dict(board=name)
    pcb, pro = path.read_bytes(), path.with_suffix(".kicad_pro").read_bytes()
    started = time.monotonic()
    try:
        scene = board.prepare(pcb, pro)
    except Exception as exc:
        return dict(record, status="out_of_scope", reason=str(exc).strip().splitlines()[-1][:160])
    record.update(layers=len(scene["cu_layers"]), pads=len(scene["pads"]), nets=len(scene["nets"]),
                  tracks=len(scene["tracks"]), vias=len(scene["vias"]),
                  pours=sum(1 for z in scene.get("zones", []) if not z[4]),
                  keepouts=sum(1 for z in scene.get("zones", []) if z[4]),
                  input=dict(router=scene["drc"], errors=scene["native"]["errors"],
                             unconnected=scene["native"]["unconnected"],
                             kinds=dict(Counter(v["type"] for v in scene["native"]["shown"]))))
    known = Counter(map(tuple, scene["native"]["keys"]))
    seed = int(hashlib.sha256(name.encode()).hexdigest()[:8], 16)
    for ref, shift, count in moves(scene, seed)[:4]:
        try:
            changed = board.move_part(pcb, pro, ref, shift)
            before = board.prepare(changed, pro)
        except Exception as exc:
            record["move_error"] = str(exc).strip().splitlines()[-1][:160]
            continue
        # Edit what the move broke. Nets with an open or a short, plus nets whose tracks take
        # part in a violation the original did not have.
        left, caused = Counter(known), set()
        for key, nets in zip(map(tuple, before["native"]["keys"]), before["native"]["key_nets"]):
            if left[key] > 0:
                left[key] -= 1
            else:
                caused.update(nets)
        names = sorted(set(before["native"]["nets"]) | set(before["open_nets"]) | caused)
        if board.acceptable(scene, before):
            continue
        locked = sorted(set(names) & set(before["locked"]))
        if not names or locked:
            continue
        record.update(move=dict(pads=count, shift_mm=shift), affected_nets=len(names),
                      changed=dict(errors=before["native"]["errors"], unconnected=before["native"]["unconnected"]),
                      setup_s=round(time.monotonic() - started, 1))
        searching = time.monotonic()
        try:
            pool = search.generate(changed, pro, before, names)
        except ValueError as exc:
            return dict(record, status="no_candidate", reason=str(exc)[:160],
                        attempts=[{k: v for k, v in a.items() if k != "scope"} for a in getattr(exc, "attempts", [])],
                        search_s=round(time.monotonic() - searching, 1))
        best = next((report for _, _, report in pool if report["recommended"]), pool[0][2])
        m = best["metrics"]
        return dict(record, status="repaired", candidates=len(pool), search_s=round(time.monotonic() - searching, 1),
                    carried=best.get("carried", 0),
                    attempts=[dict(result=a["result"], seconds=a.get("seconds"), pour_protected=a.get("spokes", False),
                                   kept=a.get("keep", False))
                              for a in best["attempts"]],
                    best=dict(kept=best.get("kept", False), added_mm=round(m["added"], 1), changed_nets=m["nets"], removed_mm=round(m["removed"], 1),
                              length_change_mm=round(m["delta"], 1), via_change=m["vias"]))
    return dict(record, status="no_effective_move")


def summarize(rows):
    status = Counter(r["status"] for r in rows)
    eligible = [r for r in rows if r["status"] in ("repaired", "no_candidate", "error", "timeout")]
    done = [r for r in eligible if r["status"] == "repaired"]
    middle = lambda values: sorted(values)[len(values) // 2] if values else None
    part = lambda group: dict(changes=len(group), repaired=sum(r["status"] == "repaired" for r in group))
    return dict(
        boards=len(rows), status=dict(status), changes_attempted=len(eligible), repaired=len(done),
        repaired_pct=round(100 * len(done) / len(eligible), 1) if eligible else None,
        with_pours=part([r for r in eligible if r.get("pours")]),
        without_pours=part([r for r in eligible if not r.get("pours")]),
        four_layer=part([r for r in eligible if r.get("layers") == 4]),
        candidates=dict(Counter(str(r["candidates"]) for r in done)),
        median_search_s=middle([r["search_s"] for r in eligible if "search_s" in r]),
        median_changed_nets=middle([r["best"]["changed_nets"] for r in done]),
        median_removed_mm=middle([r["best"]["removed_mm"] for r in done]),
        clean_input=part([r for r in eligible if "input" in r and r["input"]["errors"] == 0]),
        input_with_violations=part([r for r in eligible if "input" in r and r["input"]["errors"] > 0]),
        input_error_kinds=dict(Counter(k for r in rows if "input" in r for k in r["input"]["kinds"]).most_common(8)))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boards", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--router", choices=["ours", "single", "freerouting"], default="ours")
    ap.add_argument("--only", type=Path, help="Text file with one board name per line")
    ap.add_argument("--timeout", type=int, default=1200)
    ap.add_argument("--one", nargs=2, metavar=("NAME", "PATH"), help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.one:
        sys.path.insert(0, str(ROOT / "experiments"))
        import routers
        routers.use(args.router)
        print("RESULT " + json.dumps(one(args.one[0], Path(args.one[1]))))
        return
    args.out.mkdir(parents=True, exist_ok=True)
    log = args.out / "boards.jsonl"
    rows = [json.loads(line) for line in log.read_text().splitlines()] if log.is_file() else []
    finished = {r["board"] for r in rows}
    wanted = set(args.only.read_text().splitlines()) if args.only else None
    todo = [(n, p) for n, p in discover(args.boards).items()
            if n not in finished and (wanted is None or n in wanted)][:args.limit]

    def run(item):
        name, path = item
        began = time.monotonic()
        try:
            proc = subprocess.run([sys.executable, "-B", __file__, "--out", str(args.out), "--router", args.router, "--one", name, str(path)],
                                  capture_output=True, text=True, timeout=args.timeout)
            line = next((l for l in proc.stdout.splitlines() if l.startswith("RESULT ")), None)
            row = json.loads(line[7:]) if line else dict(
                board=name, status="error", reason=(proc.stderr.strip().splitlines() or ["no output"])[-1][:200])
        except subprocess.TimeoutExpired:
            row = dict(board=name, status="timeout")
        row["wall_s"] = round(time.monotonic() - began, 1)
        return row

    with ThreadPoolExecutor(args.workers) as pool, log.open("a") as stream:
        for row in pool.map(run, todo):
            rows.append(row)
            stream.write(json.dumps(row) + "\n")
            stream.flush()
            print(f"{len(rows):5d} {row['status']:18s} {row.get('wall_s', 0):7.1f}s  {row['board']}", flush=True)
    (args.out / "summary.json").write_text(json.dumps(summarize(rows), indent=2) + "\n")
    print(json.dumps(summarize(rows), indent=2))


if __name__ == "__main__":
    main()
