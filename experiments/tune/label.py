"""Turn written requests into training examples for the request reader.

    python3 experiments/tune/label.py --boards DIR --requests FILE... --llm-url URL --out DIR

The meaning of each request is known, because it was drawn before the request was written. A larger
model supplies the quotes. An example is kept only when the larger model, after ManuRouter's checks,
reads exactly the intended meaning. Every field is then set from the known meaning, not from the model.
"""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import re
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bench_intent import intent, load


def prompt(text, scene):
    names, layers = intent.labels(text, scene), [n for _, n in scene["cu_layers"]]
    return names, layers, [dict(role="system", content=intent.SYSTEM), dict(role="user", content="Names found, in order: " + (", ".join(names) or "none")
                           + "\nCopper layers, top to bottom: " + ", ".join(layers) + "\n\nRequest:\n" + text)]


def roles(case):
    """The role each name was given when the request was drawn."""
    told, want = " ".join(case["told"]), case["want"]
    if case.get("answer"):
        return case["answer"]["roles"]
    out = {}
    for name in case["names"]:
        if want is None or re.search(rf"looking at component {re.escape(name)}\.", told):
            out[name] = "mentioned"
        elif name in want["protected"]:
            out[name] = "keep"
        elif name in want["guide"].get("avoid", []):
            out[name] = "avoid"
        else:
            out[name] = "reroute"
    return out


def target(case, answer, names):
    """The full answer in the order of the schema, or None when a quote is missing."""
    want, role, text = case["want"], roles(case), case["text"]
    quote = lambda words: words if isinstance(words, str) and len(words) >= 2 and words in text else None
    listed = {}
    for label, (_, name) in names.items():
        words = quote((answer["names"].get(label) or {}).get("words"))
        if words is None:
            return None
        listed[label] = dict(words=words[:90], role=role[name])
    limits, guide = (want or {}).get("limits", {}), (want or {}).get("guide", {})
    fields = dict(layer=guide.get("layers"), objective=(want or {}).get("objective"), limit=limits or None)
    said = {}
    for key, value in fields.items():
        said[key] = quote(answer.get(key + "_words")) if value else None
        if value and said[key] is None:
            return None
    given = case.get("answer")
    missing = quote(answer.get("missing")) if given and given["missing"] else None
    if given and given["missing"] and missing is None:
        return None
    return dict(task_words=quote(answer.get("task_words")), task="reroute" if want or given else "other", names=listed, missing=missing,
                layer_words=said["layer"], layer=guide.get("layers", []), objective_words=said["objective"], objective=fields["objective"],
                limit_words=said["limit"], max_added_vias=limits.get("vias"), max_added_length_mm=limits.get("length_mm"))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boards", type=Path, required=True)
    ap.add_argument("--requests", type=Path, nargs="+", required=True)
    ap.add_argument("--llm-url", required=True)
    ap.add_argument("--llm-model")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    cases = [r for f in args.requests for r in json.loads(f.read_text())["requests"]]
    why = Counter()

    def one(case):
        try:
            scene = load(args.boards / case["board"] / "processed.kicad_pcb")
            names, layers, messages = prompt(case["text"], scene)
            body = dict(temperature=0, max_tokens=1500, messages=messages, model=args.llm_model, **intent.strict(names, layers))
            headers = {"Content-Type": "application/json", "Authorization": "Bearer " + os.environ.get("ROUTE_LLM_KEY", "none")}
            call = urllib.request.Request(args.llm_url + "/chat/completions", json.dumps(body).encode(), headers)
            answer = json.loads(json.load(urllib.request.urlopen(call, timeout=600))["choices"][0]["message"]["content"])
            got, want = intent.resolve(case["text"], intent.as_draft(answer, names, scene), scene), case["want"]
            read = dict(nets=sorted(e["net"] for e in got["editable"]), protected=sorted(got["protected"]), objective=got["objective"],
                        limits=got["limits"], guide=got["guide"]) if got["ready"] else None
            if read != want:
                return "meaning differs", None
            done = target(case, answer, names)
            if done is None:
                return "no quote", None
            again = intent.resolve(case["text"], intent.as_draft(done, names, scene), scene)
            if again["ready"] != (want is not None):
                return "target fails the checks", None
            return "kept", dict(messages=[dict(role="system", content=intent.SHORT), messages[1]] + [dict(role="assistant", content=json.dumps(done, ensure_ascii=False))])
        except (ValueError, KeyError, OSError) as exc:
            return "error " + type(exc).__name__, None

    rows = []
    with ThreadPoolExecutor(args.workers) as pool:
        for n, (reason, row) in enumerate(pool.map(one, cases), 1):
            why[reason] += 1
            if row:
                rows.append(row)
            if n % 200 == 0:
                print(n, dict(why), flush=True)
    random.Random(7).shuffle(rows)
    held = max(1, len(rows) // 20)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, part in (("valid", rows[:held]), ("train", rows[held:])):
        (args.out / f"{name}.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in part))
    print(dict(why), "train", len(rows) - held, "valid", held)


if __name__ == "__main__":
    main()
