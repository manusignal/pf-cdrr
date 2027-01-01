"""Move small parts on one real board, one at a time, and repair each move.

    ROUTE_KICAD_APP=/Applications/KiCad/KiCad.app python3 experiments/benchmark_moves.py BOARD.kicad_pcb --count 10 --out FILE

Prints what KiCad says before and after, what happened to curved tracks and to differential pairs.
An independent count of the saved file backs the numbers: every curve outside the edited nets must still be there.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import random
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "route")]
import board  # noqa: E402
import board_v9  # noqa: E402
import search  # noqa: E402


def curves(data):
    """Curved tracks straight from the file text, by net."""
    root = board_v9.parse(data.decode())
    table = {n[1]: n[2] for n in root[1:] if isinstance(n, list) and n[0] == "net" and len(n) == 3}
    rows = []
    for n in root[1:]:
        if isinstance(n, list) and n[0] == "arc":
            net = board_v9.child(n, "net")[1]
            rows.append((json.loads(table.get(net, net if net.startswith('"') else f'"{net}"')), *(tuple(board_v9.child(n, k)[1:]) for k in ("start", "mid", "end", "layer", "width"))))
    return Counter(rows)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("board", type=Path)
    ap.add_argument("--count", type=int, default=10)
    ap.add_argument("--near", help="only parts on a net that matches this pattern")
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    pcb, pro = args.board.read_bytes(), args.board.with_suffix(".kicad_pro").read_bytes()
    rules = args.board.with_suffix(".kicad_dru")
    dru = rules.read_bytes() if rules.exists() else None
    began = time.monotonic()
    base = board.prepare(pcb, pro, dru)
    head = dict(board=args.board.stem, opened_s=round(time.monotonic() - began), layers=len(base["cu_layers"]), parts=len(base["parts"]), pads=len(base["pads"]),
                tracks=len(base["tracks"]), curves=len(base.get("arcs", [])), zones=len(base.get("zones", [])), pairs=len(board.pairs(base["nets"])),
                errors=base["native"]["errors"], open=base["native"]["unconnected"])
    print(json.dumps(head), flush=True)
    size, on = Counter(p[0] for p in base["pads"]), {}
    for p in base["pads"]:
        if p[2]:
            on.setdefault(p[0], set()).add(p[2])
    parts = sorted(r for r in on if 2 <= size[r] <= 8 and sum(q[0] == r for q in base["parts"]) == 1 and not on[r] & set(base["locked"])
                   and (not args.near or any(re.search(args.near, n, re.I) for n in on[r])))
    rng, rows = random.Random(args.seed), []
    rng.shuffle(parts)
    known = Counter(map(tuple, base["native"]["keys"]))
    for part in parts:
        if len(rows) >= args.count:
            break
        ways = [(1.0, 0), (0, 1.0), (-1.0, 0), (0, -1.0)]
        rng.shuffle(ways)
        for way in ways:
            try:
                moved = board.move_part(pcb, pro, part, way, dru)
                scene = board.prepare(moved, pro, dru)
            except (ValueError, RuntimeError):
                continue
            found = scene["native"]
            must = set(found["nets"]) | set(scene.get("open_nets", []))
            names = sorted((must | set(found["suggested"]) - set(base["native"]["suggested"])) - set(scene["locked"]))
            new = Counter(map(tuple, found["keys"])) - known
            # A moved pad too close to another pad is beyond any router.
            fixed = any(tuple(key) in new and not nets for key, nets in zip(found["keys"], found["key_nets"]))
            if names and not fixed and not found["pad_shorts"] and not any(k[0] == "courtyards_overlap" for k in new):
                break
        else:
            continue
        row = dict(part=part, move=way, nets=names)
        began = time.monotonic()
        try:
            pool = search.generate(moved, pro, scene, names, **({"dru": dru} if dru else {}))
            data, after, report = next((c for c in pool if c[2]["recommended"]), pool[0])
            was, now = curves(moved), curves(data)
            lost = was - now
            row.update(result="repaired", removed=round(report["metrics"]["removed"], 1), vias=report["metrics"]["vias"], errors=[found["errors"], after["native"]["errors"]],
                       open=after["native"]["unconnected"], curves=[sum(was.values()), sum(now.values())], curves_added=sum((now - was).values()),
                       curves_lost_elsewhere=sum(n for k, n in lost.items() if k[0] not in names), pairs=report.get("pairs", []))
        except (ValueError, RuntimeError) as exc:
            row.update(result="none", reason=str(exc)[:160], attempts=Counter((a["result"] + ":" + str(a.get("why") or a.get("rejected") or ""))[:90] for a in getattr(exc, "attempts", [])))
        row["seconds"] = round(time.monotonic() - began)
        rows.append(row)
        print(json.dumps(row)[:600], flush=True)
    args.out.write_text(json.dumps(dict(head, moves=rows), indent=1) + "\n")
    print("repaired", sum(r["result"] == "repaired" for r in rows), "of", len(rows))


if __name__ == "__main__":
    main()
