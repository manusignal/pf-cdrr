"""Let one language model write requests in many voices, so that neither the developer nor the tested model wrote them.

    python3 experiments/write_requests.py --boards DIR --llm-url URL --count 400 --out FILE

The meaning is drawn at random on a real board and handed to the writer as plain facts. A
sentence is kept only when code finds exactly the intended names in it. The writer can still
get the meaning wrong, so misses need a look by eye.
"""
import argparse
import json
import os
from pathlib import Path
import random
import re
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_intent import intent, load
from tune import wide

VOICES = ["a terse senior PCB designer", "a chatty hardware intern", "an engineer whose first language is not English, with small grammar mistakes",
          "someone typing fast on a phone, lower case and abbreviations, but names copied exactly", "a formal project lead", "an annoyed engineer late at night",
          "a hobbyist who explains the background first", "an engineer writing in German", "an engineer writing in Spanish", "an engineer writing in French",
          "an engineer writing in simplified Chinese", "a polite customer who puts the request at the end of a longer message"]
OTHER = ["move component {p} a bit to the left", "delete net {n}", "make net {n} wider", "add a test point to net {n}", "replace component {p} with a cheaper part",
         "tell them how long net {n} is", "rename net {n}", "rotate component {p}"]
# Held back from development. Used only for the final set.
OTHER_NEW = ["swap components {p} and {q}", "flip component {p} to the other side of the board", "pour copper on net {n}", "check whether component {p} is in stock",
             "put component {p} closer to component {q}", "change the value of component {p}", "say which components are on net {n}", "make the clearance of net {n} larger",
             "remove component {p}", "lock net {n}"]


# Training only. More voices and languages than the tests have.
MORE = ["an engineer writing in Italian", "an engineer writing in Brazilian Portuguese", "an engineer writing in Japanese", "an engineer writing in Vietnamese",
        "an engineer writing in Polish", "an engineer writing in Korean", "someone dictating a voice message without punctuation", "a test engineer reporting a fault first",
        "a manager who is not technical", "a colleague answering an earlier message", "someone who writes one short line", "someone who writes a numbered list"]


def invent(scene, rng, share=.15, tasks=OTHER, silent=0.0, rich=False):
    on = {}
    for pad in scene["pads"]:
        if pad[2]:
            on.setdefault(pad[0], set()).add(pad[2])
    plain = [n for n in scene["nets"] if re.fullmatch(r"[/+]?[A-Za-z][A-Za-z0-9_/.]{2,18}", n) and not n.lower().startswith(("net-", "unconnected", "n-"))]
    parts = [p for p in on if re.fullmatch(r"[A-Z]{1,3}\d{1,3}", p) and 2 <= len(on[p]) <= 6 and p not in scene["nets"]]
    rng.shuffle(plain)
    rng.shuffle(parts)
    if len(plain) < 6 or len(parts) < 3:
        return None
    if rng.random() < share:
        words = rng.choice(tasks)
        names = [value for key, value in (("{n}", plain[0]), ("{p}", parts[0]), ("{q}", parts[1])) if key in words]
        quiet = rng.random() < silent  # Otherwise the writer tends to state that no routing is wanted, which gives the answer away.
        return dict(want=None, names=names, told=["They want you to " + words.format(n=plain[0], p=parts[0], q=parts[1]) + "." + ("" if quiet else " They do not ask for rerouting.")])
    want, told, names = dict(nets=set(), protected=[], objective=None, limits={}, guide={}), [], []
    if rng.random() < .35:
        part = parts[0]
        want["nets"] |= on[part]
        names.append(part)
        told.append(f"Component {part} was {rng.choice(['moved', 'rotated', 'replaced', 'shifted'])} and its connections must be rerouted.")
    else:
        nets = plain[:rng.choice([1, 1, 2])]
        want["nets"] |= set(nets)
        names += nets
        told.append(" and ".join(f"Net {n}" for n in nets) + " must be rerouted.")
    if rng.random() < .4:
        keep = next((n for n in plain[2:] if n not in want["nets"]), None)
        if keep:
            want["protected"] = [keep]
            names.append(keep)
            told.append(f"Net {keep} must not be changed.")
    if rng.random() < .3:
        side = rng.choice(["top", "bottom"])
        want["guide"]["layers"] = ["F.Cu" if side == "top" else "B.Cu"]
        told.append(f"New tracks may only run on the {side} side of the board.")
    if rng.random() < .3:
        away = next((p for p in parts[1:] if not on[p] & want["nets"]), None)
        if away:
            want["guide"]["avoid"] = [away]
            names.append(away)
            told.append(f"New tracks must stay away from component {away}.")
    if rng.random() < .25:
        want["objective"] = rng.choice(["length", "vias", "minimal"])
        told.append(dict(length="The tracks should be as short as possible.", vias="They want as few vias as possible.",
                         minimal="As little as possible should change.")[want["objective"]])
    elif rng.random() < .25:
        k = rng.randint(1, 4)
        want["limits"] = {"vias": k}
        told.append(f"At most {k} vias may be added.")
    if rich and rng.random() < .15:
        near = next((p for p in reversed(parts) if p not in names and not on[p] & want["nets"]), None)
        if near:
            names.append(near)
            told.append(f"As background only: you noticed the problem while looking at component {near}. Nothing has to happen to {near}.")
    want["nets"] = sorted(want["nets"] - set(want["protected"]))
    return dict(want=want, names=names, told=told)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boards", type=Path, required=True)
    ap.add_argument("--llm-url", required=True)
    ap.add_argument("--count", type=int, default=400)
    ap.add_argument("--seed", type=int, default=41)
    ap.add_argument("--other", type=float, default=.15, help="share of requests for something else than routing")
    ap.add_argument("--silent", type=float, default=0.0, help="share of those that do not say that no routing is wanted")
    ap.add_argument("--new-tasks", action="store_true")
    ap.add_argument("--rich", action="store_true", help="more voices, languages and background remarks, for training")
    ap.add_argument("--skip-boards", type=Path, nargs="*", default=[], help="request files whose boards must not be used")
    ap.add_argument("--wide", action="store_true", help="cases and manners of the second tuning round")
    ap.add_argument("--verbs", action="store_true", help="with --wide, ask for routing in other verbs")
    ap.add_argument("--llm-model")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    rng, rows, dropped = random.Random(args.seed), [], 0
    paths = sorted(args.boards.glob("*/processed.kicad_pcb"))
    used = {r["board"] for f in args.skip_boards for r in json.loads(f.read_text())["requests"]}
    paths = [p for p in paths if p.parent.name not in used]
    voices, headers = VOICES + MORE if args.rich or args.wide else VOICES, {"Content-Type": "application/json"}
    if os.environ.get("ROUTE_LLM_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["ROUTE_LLM_KEY"]
    rng.shuffle(paths)
    for path in paths * (60 if args.rich or args.wide else 1):
        if len(rows) >= args.count:
            break
        scene = load(path)
        case = wide.invent(scene, rng, args.verbs) if args.wide else invent(scene, rng, args.other, OTHER_NEW if args.new_tasks else OTHER, args.silent, args.rich)
        if not case:
            continue
        voice = voices[(len(rows) + dropped) % len(voices)]
        prompt = (f"You are {voice}. Write one chat message to a colleague who lays out circuit boards. The message must say all of this and nothing that "
                  "contradicts it:\n- " + "\n- ".join(case["told"]) + "\n\nUse your own words and vary them. Copy these names exactly, character by character, "
                  "without quotes: " + (", ".join([*case["names"], *([case["extra"]] if case.get("extra") else [])]) or "none") + ". Mention no other net, component or number. Answer with the message only."
                  + (" " + rng.choice(wide.MANNERS) if args.wide else ""))
        body = dict(temperature=1.0, max_tokens=300, messages=[dict(role="user", content=prompt)], chat_template_kwargs=dict(enable_thinking=False))
        if args.llm_model:
            body["model"] = args.llm_model
        call = urllib.request.Request(args.llm_url + "/chat/completions", json.dumps(body).encode(), headers)
        text = json.load(urllib.request.urlopen(call, timeout=300))["choices"][0]["message"]["content"].strip().strip('"')
        found = intent.facts(scene, text)
        if case.get("extra") and case["extra"] not in text or set(found["nets_named_in_the_request"]) | set(found["components_named_in_the_request"]) != set(case["names"]):
            dropped += 1
            continue
        rows.append(dict(board=path.parent.name, voice=voice, text=text, **case))
        if len(rows) % 50 == 0:
            print(len(rows), "kept", dropped, "dropped", flush=True)
            args.out.write_text(json.dumps(dict(writer=args.llm_url, dropped=dropped, requests=rows), indent=1, ensure_ascii=False) + "\n")
    args.out.write_text(json.dumps(dict(writer=args.llm_url, dropped=dropped, requests=rows), indent=1, ensure_ascii=False) + "\n")
    print(len(rows), "requests,", dropped, "dropped because a name was missing or added")


if __name__ == "__main__":
    main()
