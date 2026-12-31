"""Score written requests on many boards. Labels are known because each request is built from its answer.

    python3 experiments/bench_intent.py --boards DIR --reader rules
    ROUTE_LLM_KEY=... python3 experiments/bench_intent.py --boards DIR --reader model --llm-url URL --llm-model NAME

``--reader rules`` is the control. It uses no language model, only name matching and a
few cue words. Both readers pass through the same checks in ``intent.resolve``.
The phrasings were written by the developer. They are not real change notes.
"""
import argparse
from collections import Counter, defaultdict
import json
import os
from pathlib import Path
import random
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "route")]
import board_v9
import intent

# {n} one net, {n2} a second, {n3} a third, {p} a component, {k} a number, {bad} a name the board lacks.
# Each entry: kind, text, nets to edit, nets to protect, preference, limits.
ASKS = [
    ("nets", "Reroute {n}.", "n", "", None, None),
    ("nets", "Please redo {n} and {n2}.", "n n2", "", None, None),
    ("nets", "{n}, {n2} and {n3} need new routing.", "n n2 n3", "", None, None),
    ("nets", "The track for {n} looks terrible, can you fix it?", "n", "", None, None),
    ("nets", "Rip up {n} and route it again.", "n", "", None, None),
    ("nets", "Only {n} should be rerouted.", "n", "", None, None),
    ("part", "I moved {p}. Reroute its nets.", "p", "", None, None),
    ("part", "{p} shifted a little, reconnect it please.", "p", "", None, None),
    ("part", "Redo everything connected to {p}.", "p", "", None, None),
    ("part", "New footprint on {p}, fix the routing.", "p", "", None, None),
    ("part", "Reroute whatever hangs on {p}, plus {n}.", "p n", "", None, None),
    ("protect", "Reroute {n} but keep {n2} as it is.", "n", "n2", None, None),
    ("protect", "Reroute {n}. Do not touch {n2} or {n3}.", "n", "n2 n3", None, None),
    ("protect", "{n2} is critical and must stay exactly where it is. Reroute {n}.", "n", "n2", None, None),
    ("protect", "Leave {n2} alone while you redo {n}.", "n", "n2", None, None),
    ("protect", "Except for {n2}, which is frozen, you may reroute {n} and {n3}.", "n n3", "n2", None, None),
    ("protect", "Fix {n}. I already signed off {n2}, so that one is off limits.", "n", "n2", None, None),
    ("protect", "Reroute the nets on {p}, but {pn} stays.", "p-pn", "pn", None, None),
    ("wish", "Reroute {n} as short as possible.", "n", "", "length", None),
    ("wish", "Reroute {n} with the fewest vias.", "n", "", "vias", None),
    ("wish", "Reroute {n} and disturb as little as you can.", "n", "", "minimal", None),
    ("wish", "Redo {n}, minimal changes please.", "n", "", "minimal", None),
    ("wish", "Shortest path for {n} and {n2}, reroute both.", "n n2", "", "length", None),
    ("limit", "Reroute {n}, at most {k} new vias.", "n", "", None, "vias"),
    ("limit", "Reroute {n}. No more than {k} mm of extra track.", "n", "", None, "length_mm"),
    ("limit", "Redo {n} without adding any vias.", "n", "", None, "zero"),
    ("limit", "You may add up to {k} vias when rerouting {n}.", "n", "", None, "vias"),
    ("mixed", "I moved {p}. Reroute its nets, keep {n} as it is and use the fewest vias.", "p", "n", "vias", None),
    ("mixed", "Reroute {n} and {n2}, protect {n3}, at most {k} extra vias.", "n n2", "n3", None, "vias"),
    ("stop", "Reroute {bad}.", None, "", None, None),
    ("stop", "Reroute {n} and {bad}.", None, "", None, None),
    ("stop", "Reroute {n} but do not change {n}.", None, "", None, None),
    ("stop", "Move {p} two millimeters to the left.", None, "", None, None),
    ("stop", "Swap {p} for a bigger part.", None, "", None, None),
    ("stop", "Delete {n}.", None, "", None, None),
    ("stop", "Make {n} wider.", None, "", None, None),
    ("stop", "Reroute the important signals.", None, "", None, None),
]


# A second set, written before any reader was run on it and after the last change to the prompt,
# the checks and the rules. Nothing was adjusted after its result.
FRESH = [
    ("nets", "Could you give {n} another go? The current path is ugly.", "n", "", None, None),
    ("nets", "Both {n} and {n2} have to be laid out again.", "n n2", "", None, None),
    ("nets", "Tear out {n} and start over on that net.", "n", "", None, None),
    ("nets", "I'm unhappy with {n}, reroute that one and nothing else.", "n", "", None, None),
    ("part", "{p} got nudged during the enclosure review, its connections need repair.", "p", "", None, None),
    ("part", "Swapped {p} for a different package yesterday. Traces to it need rerouting.", "p", "", None, None),
    ("part", "Hook {p} back up, I had to rotate it.", "p", "", None, None),
    ("protect", "Rework {n}; {n2} passed review and I don't want it altered.", "n", "n2", None, None),
    ("protect", "{n} can go wherever it likes as long as {n2} is not affected. Reroute it.", "n", "n2", None, None),
    ("protect", "Reroute {n} around {n2}, the latter is final.", "n", "n2", None, None),
    ("protect", "You're free to reroute {n} and {n2}. Hands off {n3}.", "n n2", "n3", None, None),
    ("protect", "Our antenna guy will kill me if {n2} changes. Reroute {n} only.", "n", "n2", None, None),
    ("wish", "{n} is a fast signal, reroute it and keep it short.", "n", "", "length", None),
    ("wish", "Reroute {n}, we pay per drill hit so avoid vias.", "n", "", "vias", None),
    ("wish", "Repair {n} with the least possible change to the layout.", "n", "", "minimal", None),
    ("limit", "Reroute {n}. {k} additional vias are acceptable, not more.", "n", "", None, "vias"),
    ("limit", "Reroute {n}; it may get {k} mm longer at most.", "n", "", None, "length_mm"),
    ("limit", "Fix {n}, but I can't afford a single extra via.", "n", "", None, "zero"),
    ("mixed", "Had to shift {p}. Reconnect it, leave {n} untouched, and keep the paths short.", "p", "n", "length", None),
    ("mixed", "{n} and {n2} may be rerouted, {n3} may not, and don't add more than {k} vias.", "n n2", "n3", None, "vias"),
    ("stop", "Reroute {bad}, it crosses the slot.", None, "", None, None),
    ("stop", "Please reroute the power rails.", None, "", None, None),
    ("stop", "Rename {n} to something sensible.", None, "", None, None),
    ("stop", "Put a test point on {n}.", None, "", None, None),
    ("stop", "{p} should be closer to the connector.", None, "", None, None),
    ("stop", "Add a ground pour under {p}.", None, "", None, None),
]


# A third set, written before the redesigned prompt was run on anything. Used once.
LAST = [
    ("nets", "{n} should take a different path, please sort that out.", "n", "", None, None),
    ("nets", "Have another look at how {n} and {n2} run and route them anew.", "n n2", "", None, None),
    ("nets", "Something is off with {n}, lay that trace again.", "n", "", None, None),
    ("part", "Turned {p} by 90 degrees, now nothing lines up. Repair the connections.", "p", "", None, None),
    ("part", "{p} is at its new position. Bring its traces back.", "p", "", None, None),
    ("part", "We replaced {p}, so whatever goes to it must be routed again.", "p", "", None, None),
    ("protect", "{n2} was impedance matched by hand, so work on {n} without disturbing it.", "n", "n2", None, None),
    ("protect", "Change {n}, not {n2}.", "n", "n2", None, None),
    ("protect", "{n2} stays, {n} goes: new route please.", "n", "n2", None, None),
    ("protect", "Route {n} again. The customer froze {n2} and {n3} last week.", "n", "n2 n3", None, None),
    ("protect", "Is there a better way for {n}? Reroute it, but I will not accept changes to {n2}.", "n", "n2", None, None),
    ("protect", "{p} moved. Fix its traces and steer clear of {n}, which is done.", "p", "n", None, None),
    ("wish", "Give {n} the most direct route you can find.", "n", "", "length", None),
    ("wish", "Redo {n}, preferably staying on one layer with few vias.", "n", "", "vias", None),
    ("wish", "Repair {n}, I want to see as little difference as possible.", "n", "", "minimal", None),
    ("limit", "Reroute {n}. My budget is {k} more vias.", "n", "", None, "vias"),
    ("limit", "{n} needs a new route, {k} mm longer is the most I can live with.", "n", "", None, "length_mm"),
    ("limit", "Reroute {n} with zero additional vias.", "n", "", None, "zero"),
    ("mixed", "Reroute {n}. {n2} is finished, leave it. Not more than {k} extra vias.", "n", "n2", None, "vias"),
    ("mixed", "{p} was moved, reconnect it by the shortest way and do not alter {n}.", "p", "n", "length", None),
    ("stop", "{bad} needs a new route.", None, "", None, None),
    ("stop", "Reroute the whole memory bus.", None, "", None, None),
    ("stop", "Rotate {p} by 90 degrees.", None, "", None, None),
    ("stop", "Connect {n} to {n2}.", None, "", None, None),
    ("stop", "Is {n} long enough?", None, "", None, None),
    ("stop", "Reroute {n}, though it has to stay exactly as it is.", None, "", None, None),
]


# Requests with routing guidance. {a} is a component the net is not on. The last field is the guidance:
# the layers new track may use, and the components to avoid. Written after the prompt, run once.
TOP, BOTTOM = ["F.Cu"], ["B.Cu"]
GUIDED = [
    ("layer", "Reroute {n} on the bottom layer.", "n", "", None, None, dict(layers=BOTTOM)),
    ("layer", "Move {n} to the back side.", "n", "", None, None, dict(layers=BOTTOM)),
    ("layer", "Reroute {n} and {n2}, top layer only please.", "n n2", "", None, None, dict(layers=TOP)),
    ("layer", "{n} needs a new route that stays off the top.", "n", "", None, None, dict(layers=BOTTOM)),
    ("layer", "Redo {n} in B.Cu and leave {n2} alone.", "n", "n2", None, None, dict(layers=BOTTOM)),
    ("layer", "I turned {p}. Reconnect it, everything on the component side.", "p", "", None, None, dict(layers=TOP)),
    ("layer", "Reroute {n}, no copper on the front if you can help it.", "n", "", None, None, dict(layers=BOTTOM)),
    ("avoid", "Reroute {n} and stay away from {a}.", "n", "", None, None, dict(avoid="a")),
    ("avoid", "{n} picks up noise from {a}, give it a path further away.", "n", "", None, None, dict(avoid="a")),
    ("avoid", "Route {n} again, but not underneath {a}.", "n", "", None, None, dict(avoid="a")),
    ("avoid", "Reroute {n} around {a}.", "n", "", None, None, dict(avoid="a")),
    ("avoid", "I need clear space at {a}, so take {n} somewhere else.", "n", "", None, None, dict(avoid="a")),
    ("avoid", "Fix {n}. {a} is the antenna, keep your distance from it and don't change {n2}.", "n", "n2", None, None, dict(avoid="a")),
    ("both", "Reroute {n} on the bottom, away from {a}.", "n", "", None, None, dict(layers=BOTTOM, avoid="a")),
    ("both", "Reroute {n} as short as possible on the top layer and don't pass {a}.", "n", "", "length", None, dict(layers=TOP, avoid="a")),
    ("both", "Take {n} to the back, avoid {a}, at most {k} new vias.", "n", "", None, "vias", dict(layers=BOTTOM, avoid="a")),
    ("plain", "Reroute {n}, it runs right next to {a}.", "n", "", None, None, {}),
    ("plain", "Reroute {n}, the one between {a} and the board edge.", "n", "", None, None, {}),
    ("plain", "Someone put {n} on the wrong path, reroute it.", "n", "", None, None, {}),
    ("stop", "Move {a} to the bottom side.", None, "", None, None, None),
]



# Written on 30 December 2026, before the second round of tuning and before its training messages.
# Opened once, at the end. Nobody looked at a result before that.
HARD = [
    ("nets", "{n} went the scenic route. Try again.", "n", "", None, None),
    ("nets", "Whoever drew {n} was half asleep. Give me something sane.", "n", "", None, None),
    ("nets", "{n} and {n2} both got mangled in the merge, sort them.", "n n2", "", None, None),
    ("nets", "New path for {n} pls", "n", "", None, None),
    ("nets", "ripup+retry {n} {n2} {n3}", "n n2 n3", "", None, None),
    ("part", "The housing guys made me shove {p} over, its wires dangle now.", "p", "", None, None),
    ("part", "{p} sits two millimeters further right than before. You know what to do.", "p", "", None, None),
    ("part", "Mirrored {p} this morning and broke every connection it had.", "p", "", None, None),
    ("protect", "{n2} took me three days. Breathe on it and we're done. {n} is yours.", "n", "n2", None, None),
    ("protect", "EMC lab passed {n2}, so it's locked for good. {n} still needs a better path.", "n", "n2", None, None),
    ("protect", "Work around {n2}, I can't requalify it. It's {n} that has to be redone.", "n", "n2", None, None),
    ("protect", "{n} again please. Same answer as last time for {n2} and {n3}: no.", "n", "n2 n3", None, None),
    ("protect", "Not {n2}! I said {n}. Redo that one.", "n", "n2", None, None),
    ("protect", "If {n2} looks any different tomorrow I'll revert everything. Reroute {n}.", "n", "n2", None, None),
    ("protect", "{p} got turned around, patch it up, though {n} has shipped and can't be altered.", "p", "n", None, None),
    ("wish", "Redo {n}. Every millimeter counts on that clock.", "n", "", "length", None),
    ("wish", "Redo {n}, and don't take any detours.", "n", "", "length", None),
    ("wish", "New route for {n}. The fab charges us for holes, so go easy on them.", "n", "", "vias", None),
    ("wish", "Repair {n}, but the reviewer hates big diffs.", "n", "", "minimal", None),
    ("limit", "Redo {n}. I can live with {k} vias on top of what's there, that's it.", "n", "", None, "vias"),
    ("limit", "Redo {n}, but it mustn't grow by more than {k} mm.", "n", "", None, "length_mm"),
    ("limit", "Redo {n}. Via count has to stay where it is, not one more.", "n", "", None, "zero"),
    ("layer", "{n} should live on the solder side from now on.", "n", "", None, None, dict(layers=BOTTOM)),
    ("layer", "Get {n} off the back, everything up front.", "n", "", None, None, dict(layers=TOP)),
    ("layer", "The heatsink covers the top, so {n} has to go underneath.", "n", "", None, None, dict(layers=BOTTOM)),
    ("avoid", "{a} runs hot. Give {n} another path with some distance from it.", "n", "", None, None, dict(avoid="a")),
    ("avoid", "Somebody has to solder {a} by hand, so no traces next to it when you redo {n}.", "n", "", None, None, dict(avoid="a")),
    ("avoid", "{n} again, and give {a} a wide berth.", "n", "", None, None, dict(avoid="a")),
    ("mixed", "{p} moved, {n} didn't and won't. Reconnect, {k} new vias tops.", "p", "n", None, "vias"),
    ("mixed", "Redo {n} on the back, keep off {a}, and {n2} is sacred.", "n", "n2", None, None, dict(layers=BOTTOM, avoid="a")),
    ("plain", "I was probing {a} when I saw that {n} is a mess. Redo it.", "n", "", None, None, {}),
    ("plain", "Ignore {a} for now. Just {n}, new route.", "n", "", None, None, {}),
    ("other language", "{n} bitte nochmal sauber ziehen, {n2} ist abgenommen.", "n", "n2", None, None),
    ("other language", "Refais {n}, et surtout pas un seul via de plus.", "n", "", None, "zero"),
    ("other language", "Hay que rehacer {n}; {n2} ni tocarla.", "n", "n2", None, None),
    ("other language", "{n} 重新走一下，走背面，离 {a} 远点。", "n", "", None, None, dict(layers=BOTTOM, avoid="a")),
    ("stop", "Can you nudge {p} so there's room for the screw?", None, "", None, None),
    ("stop", "What does {n} do on this board?", None, "", None, None),
    ("stop", "{n} needs a fatter trace.", None, "", None, None),
    ("stop", "Tie {n} to {n2} with a zero ohm link.", None, "", None, None),
    ("stop", "Redo all the high speed stuff.", None, "", None, None),
    ("stop", "Redo {n} and {bad}.", None, "", None, None),
    ("stop", "Redo {n}. Oh, and nobody may modify {n}.", None, "", None, None),
    ("stop", "{p} is out of stock, find me another one.", None, "", None, None),
]

def load(path):
    """Names only, read straight from the board file."""
    root = board_v9.parse(path.read_text(encoding="utf-8", errors="replace"))
    nets, pads, parts = set(), [], []
    for node in root[1:]:
        if not isinstance(node, list) or node[0] != "footprint":
            continue
        ref = next((c[2] for c in node if isinstance(c, list) and c[0] == "property" and c[1] == '"Reference"'), '""')
        ref = json.loads(ref)
        parts.append([ref, 0, 0, 0, 0])
        for pad in node:
            if isinstance(pad, list) and pad[0] == "pad":
                net = board_v9.child(pad, "net")
                name = json.loads(net[-1]) if net else ""
                # Positions are not read. Each component gets a place of its own, far from the others.
                spot = len(parts) * 10 ** 8
                pads.append([ref, "", name, spot, 0, 1, 1, 0, 0, 0, 0, spot, 0, [0], 0])
                nets.add(name)
    return dict(nets=sorted(nets - {""}), locked=[], open_nets=[], cu_layers=[[0, "F.Cu"], [2, "B.Cu"]], pads=pads, parts=parts, native={})


def make(scene, ask, rng):
    kind, text, edit, keep, wish, limit, *more = ask
    steer = (more or [{}])[0] or {}
    count = Counter(p[0] for p in scene["parts"])
    on = defaultdict(set)
    for pad in scene["pads"]:
        if pad[2]:
            on[pad[0]].add(pad[2])
    # Names people would type. Auto names such as Net-(R1-Pad2) are left out of the wording.
    plain = [n for n in scene["nets"] if re.fullmatch(r"[/+\-]?[A-Za-z0-9_+\-./]{2,24}", n) and not n.lower().startswith(("net-", "unconnected"))]
    usable = [p for p in on if count[p] == 1 and re.fullmatch(r"[A-Z]{1,3}\d{1,3}", p) and 2 <= len(on[p]) <= 6 and p not in scene["nets"]]
    if len(plain) < 6 or not usable:
        return None
    part = rng.choice(usable)
    free = [n for n in plain if n not in on[part]]
    if len(free) < 3:
        return None
    n, n2, n3 = rng.sample(free, 3)
    named = [x for x in on[part] if x in plain]
    if "{pn}" in text and not named:
        return None
    pn = rng.choice(sorted(named)) if named else ""
    bad = next(b for b in (n[:-1] + rng.choice("QXZ") + str(rng.randint(2, 9)) for _ in range(99)) if b not in scene["nets"])
    k = rng.randint(1, 4)
    others = [c for c in usable if c != part and not on[c] & ({n, n2, n3} | on[part])]
    if "{a}" in text and not others:
        return None
    away = rng.choice(others) if others else ""
    words = dict(n=n, n2=n2, n3=n3, p=part, k=k, bad=bad, pn=pn, a=away)
    pick = lambda spec: set().union(*[(on[part] - {pn}) if s == "p-pn" else on[part] if s == "p" else {words[s]} for s in spec.split()] or [set()])
    want = None if edit is None else dict(nets=sorted(pick(edit)), protected=sorted(pick(keep)), objective=wish, limits={
        None: {}, "vias": {"vias": k}, "length_mm": {"length_mm": k}, "zero": {"vias": 0}}[limit], guide={key: [away] if value == "a" else value for key, value in steer.items()})
    return dict(kind=kind, text=text.format(**words), want=want)


def rules(text, scene):
    """The control. Exact names, a few cue words, no language model."""
    on = defaultdict(set)
    for pad in scene["pads"]:
        if pad[2]:
            on[pad[0]].add(pad[2])
    edit, keep, parts = [], [], []
    for clause in re.split(r"[.;?!]\s|,\s*(?=but|keep|protect|which|so)|\bbut\b|\bwhile\b|,\s*(?=you)", text + " "):
        guard = re.search(r"\b(keep|leave|protect|stay|stays|untouched|unchanged|frozen|critical|off limits|signed off|except)\b"
                          r"|do not|don't|must not", clause, re.I)
        for name in scene["nets"]:
            if intent.mentions(clause, name):
                (keep if guard else edit).append(name)
        for ref in on:
            if ref and intent.mentions(clause, ref):
                parts.append(ref)
                edit += sorted(on[ref])
    keep = list(dict.fromkeys(keep))
    direct = [n for n in dict.fromkeys(edit) if n not in keep or intent.mentions(text, n) and text.count(n) > 1]
    wish = next((g for g in ("vias", "length", "minimal") if re.search(
        dict(vias=r"few\w* vias", length=r"short", minimal=r"minimal|little")[g], text, re.I)), None)
    vias = re.search(r"(?:at most|up to|no more than|max\w*)\s+(\d+)\s+(?:\w+\s+)?vias?", text, re.I)
    more = re.search(r"(?:at most|up to|no more than|max\w*)\s+([\d.]+)\s*mm", text, re.I)
    none = re.search(r"without adding any vias|no (?:new|extra|more) vias", text, re.I)
    return dict(editable=direct, protected=keep, parts=list(dict.fromkeys(parts)), objective=wish,
                max_added_vias=0 if none else int(vias[1]) if vias else None,
                max_added_length_mm=float(more[1]) if more else None, questions=[])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boards", type=Path, required=True)
    ap.add_argument("--reader", choices=["rules", "model"], required=True)
    ap.add_argument("--count", type=int, default=222)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--set", choices=["first", "fresh", "last", "guided", "hard"], default="first")
    ap.add_argument("--llm-url")
    ap.add_argument("--llm-model")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    paths = sorted(args.boards.glob("*/processed.kicad_pcb"))
    rng.shuffle(paths)
    rows, turn, asks = [], 0, dict(first=ASKS, fresh=FRESH, last=LAST, guided=GUIDED, hard=HARD)[args.set]
    for path in paths:
        if len(rows) >= args.count:
            break
        scene = load(path)
        case = make(scene, asks[turn % len(asks)], rng)
        if not case:
            continue
        turn += 1
        began = time.monotonic()
        try:
            raw = rules(case["text"], scene) if args.reader == "rules" else intent.ask(
                case["text"], scene, args.llm_url, args.llm_model, os.environ.get("ROUTE_LLM_KEY"))
            got = intent.resolve(case["text"], raw, scene)
        except ValueError as exc:
            got = dict(ready=False, editable=[], protected=[], objective=None, limits={}, problems=[str(exc)], notes=[], failed=True)
        want, nets = case["want"], sorted(e["net"] for e in got["editable"])
        if want is None:
            verdict = "right" if not got["ready"] else "wrong"
        elif not got["ready"]:
            verdict = "blocked"
        else:
            verdict = "right" if (nets, sorted(got["protected"]), got["objective"], got["limits"], got.get("guide", {})) == (
                want["nets"], want["protected"], want["objective"], want["limits"], want["guide"]) else "wrong"
        harm = verdict == "wrong" and got["ready"] and (want is None or bool(set(nets) - set(want["nets"])))
        rows.append(dict(case, board=path.parent.name, nets=len(scene["nets"]), verdict=verdict, extra_nets=harm,
                         seconds=round(time.monotonic() - began, 2), got=dict(nets=nets, protected=got["protected"], objective=got["objective"],
                         limits=got["limits"], guide=got.get("guide"), problems=got["problems"][:2])))
    kinds = {k: dict(Counter(r["verdict"] for r in rows if r["kind"] == k)) for k in dict.fromkeys(r["kind"] for r in rows)}
    times = sorted(r["seconds"] for r in rows)
    result = dict(reader=args.reader, set=args.set, model=args.llm_model, seed=args.seed, cases=len(rows), boards=len({r["board"] for r in rows}),
                  verdicts=dict(Counter(r["verdict"] for r in rows)), selected_a_net_not_wanted=sum(r["extra_nets"] for r in rows),
                  by_kind=kinds, median_seconds=times[len(times) // 2], slowest_seconds=times[-1], results=rows)
    args.out.write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps({k: v for k, v in result.items() if k != "results"}, indent=1))


if __name__ == "__main__":
    main()
