"""Can the router follow guidance on boards it was not tried on?

    python3 experiments/benchmark_guide.py --boards DIR --out DIR --count 200

One net per board, two instructions that its current route breaks:
layer   Use only the layer that now carries less of the net.
avoid   Stay 1 mm away from a component the net now passes and has no pad on.
As a control the same net is rerouted without guidance and checked against it.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from math import dist
from pathlib import Path
import random
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "route")]


def one(name, path):
    import board
    import search
    pcb, pro = path.read_bytes(), path.with_suffix(".kicad_pro").read_bytes()
    scene = board.prepare(pcb, pro)
    if len(scene["cu_layers"]) != 2 or scene["native"]["unconnected"] or scene["native"]["shorts"]:
        return dict(board=name, status="skipped")
    rng, pads, length = random.Random(name), Counter(p[2] for p in scene["pads"]), Counter()
    for t in scene["tracks"]:
        length[t[0], t[1]] += dist(t[4:6], t[6:8]) / board.NM
    nets = [n for n in sorted(pads) if n and 2 <= pads[n] <= 5 and sum(v for (net, _), v in length.items() if net == n) > 10]
    rng.shuffle(nets)
    front, back = scene["cu_layers"][0], scene["cu_layers"][1]
    for net in nets[:12]:
        most, least = sorted((front, back), key=lambda l: -length[net, l[0]])
        runs = [t for t in scene["tracks"] if t[0] == net]
        near = []
        for ref, count in Counter(p[0] for p in scene["parts"]).items():
            own = [p for p in scene["pads"] if p[0] == ref]
            if count != 1 or not own or any(p[2] == net for p in own):
                continue
            try:
                (x, y, u, v), = board.guidance(dict(avoid=[ref]), scene, [net])["boxes"]
            except ValueError:
                continue
            crossed = any(x < t[4] + (t[6] - t[4]) * k / 20 < u and y < t[5] + (t[7] - t[5]) * k / 20 < v for t in runs for k in range(21))
            if crossed and (u - x) * (v - y) < 400 * board.NM ** 2:
                near.append(ref)
        if near and length[net, most[0]] > 8:
            break
    else:
        return dict(board=name, status="skipped")
    out = dict(board=name, status="run", net=net, pads=len(scene["pads"]), before=[round(length[net, l[0]], 1) for l in (front, back)])
    tasks = dict(layer=dict(layers=[least[1]]), avoid=dict(avoid=[rng.choice(near)]))
    free = None
    try:
        free = search.generate(pcb, pro, scene, [net])[0]
    except ValueError as exc:
        out["free"] = str(exc)[:80]
    import tempfile
    for kind, guide in tasks.items():
        began = time.monotonic()
        try:
            pool = search.generate(pcb, pro, scene, [net], guide=guide)
            best = next((c for c in pool if c[2]["recommended"]), pool[0])[2]
            got = Counter()
            for t in best["geometry"]["added"]["tracks"]:
                got[t[1]] += dist(t[3:5], t[5:7]) / board.NM
            out[kind] = dict(result="followed" if "share" not in best["guided"] else "mostly", share=best["guided"].get("share"), guide=guide, seconds=round(time.monotonic() - began, 1), candidates=len(pool),
                             added=[round(got[l[0]], 1) for l in (front, back)], delta=round(best["metrics"]["delta"], 1), vias=best["metrics"]["vias"])
        except ValueError as exc:
            out[kind] = dict(result="none", guide=guide, seconds=round(time.monotonic() - began, 1), attempts=[
                {k: a.get(k) for k in ("result", "why", "rejected")} for a in getattr(exc, "attempts", [])], reason=str(exc)[:100])
        if free:
            with tempfile.TemporaryDirectory() as d:
                source = board.stage(d, "s", pcb, pro)
                full = board.guidance(guide, scene, [net])
                # The whole net as it stands after a free reroute, kept pieces included.
                tracks = [[t[0], t[1], *t[3:]] for t in free[1]["tracks"] if t[0] == net]
                vias = [v for v in free[1]["vias"] if v[0] == net]
                out[kind]["free_would_comply"] = not board.strays(source, board.guide_areas(source, full, [net], None), dict(tracks=tracks, vias=vias))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boards", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--count", type=int, default=200)
    ap.add_argument("--workers", type=int, default=9)
    ap.add_argument("--only", type=Path, help="board names, one per line")
    ap.add_argument("--one", nargs=2)
    args = ap.parse_args()
    if args.one:
        print("RESULT " + json.dumps(one(args.one[0], Path(args.one[1]))))
        return
    paths = sorted(args.boards.glob("*/processed.kicad_pcb"))
    random.Random(2028).shuffle(paths)
    if args.only:
        chosen = set(args.only.read_text().splitlines())
        paths = [p for p in paths if p.parent.name in chosen]
    args.out.mkdir(parents=True, exist_ok=True)
    rows = []

    def run(path):
        if sum(r["status"] == "run" for r in rows) >= args.count:
            return None
        try:
            p = subprocess.run([sys.executable, "-B", __file__, "--one", path.parent.name, str(path)], capture_output=True, text=True, timeout=900)
            line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
            return json.loads(line[7:]) if line else dict(board=path.parent.name, status="error", reason=p.stderr[-200:])
        except subprocess.TimeoutExpired:
            return dict(board=path.parent.name, status="timeout")

    with ThreadPoolExecutor(args.workers) as pool, (args.out / "boards.jsonl").open("w") as stream:
        for row in pool.map(run, paths):
            if row:
                rows.append(row)
                stream.write(json.dumps(row) + "\n")
                stream.flush()
    done = [r for r in rows if r["status"] == "run"]
    summary = dict(status=dict(Counter(r["status"] for r in rows)))
    for kind in ("layer", "avoid"):
        ok = [r[kind] for r in done if r[kind]["result"] == "followed"]
        summary[kind] = dict(asked=len(done), followed=len(ok), mostly=sum(r[kind]["result"] == "mostly" for r in done), free_reroute_would_comply=sum(bool(r[kind].get("free_would_comply")) for r in done),
                             free_reroute_worked=sum("free" not in r for r in done), median_seconds=sorted(r[kind]["seconds"] for r in done)[len(done) // 2])
    (args.out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    main()
