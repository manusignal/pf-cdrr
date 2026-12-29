"""Score a model on the requests from write_requests.py, before and after ManuRouter's checks."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bench_intent import intent, load, rules


def reading(draft, scene):
    """What the model alone understood, with component nets looked up."""
    on = lambda ref: {p[2] for p in scene["pads"] if p[0] == ref and p[2]}
    keep = set(draft["protected"])
    nets = (set(draft["editable"]) | set().union(*[on(p) for p in draft["parts"]] or [set()])) - keep
    guide = {k: v for k, v in (("layers", [l for l in draft.get("layers") or [] if l]), ("avoid", draft.get("avoid"))) if v}
    if set(guide.get("layers", [])) == {"F.Cu", "B.Cu"}:
        del guide["layers"]
    limits = {k: draft[f] for k, f in (("vias", "max_added_vias"), ("length_mm", "max_added_length_mm")) if draft.get(f) is not None}
    return dict(nets=sorted(nets), protected=sorted(keep), objective=draft["objective"], limits=limits, guide=guide)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--boards", type=Path, required=True)
    ap.add_argument("--requests", type=Path, required=True)
    ap.add_argument("--llm-url")
    ap.add_argument("--llm-model")
    ap.add_argument("--label", required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    rows = []
    for case in json.loads(args.requests.read_text())["requests"]:
        scene, want, began = load(args.boards / case["board"] / "processed.kicad_pcb"), case["want"], time.monotonic()
        row = dict(board=case["board"], voice=case["voice"], text=case["text"], want=want)
        try:
            draft = rules(case["text"], scene) if not args.llm_url else intent.ask(case["text"], scene, args.llm_url, args.llm_model, os.environ.get("ROUTE_LLM_KEY"))
            row["model"] = None if draft.get("task") == "other" or draft["questions"] else reading(draft, scene)
            got = intent.resolve(case["text"], draft, scene)
            row["checked"] = dict(nets=sorted(e["net"] for e in got["editable"]), protected=sorted(got["protected"]), objective=got["objective"],
                                  limits=got["limits"], guide=got["guide"]) if got["ready"] else None
            row["problems"], row["notes"] = got["problems"], got["notes"]
        except ValueError as exc:
            row.update(model=None, checked=None, problems=[str(exc)], notes=[], failed=True)
        row["seconds"] = round(time.monotonic() - began, 2)
        for stage in ("model", "checked"):
            got = row[stage]
            row[stage + "_right"] = got == want
            # Rerouting something the engineer did not ask for, or wanted kept.
            row[stage + "_harm"] = got is not None and (want is None or bool(set(got["nets"]) - set(want["nets"])))
        rows.append(row)
    asked = [r for r in rows if r["want"]]
    english = [r for r in rows if "writing in" not in r["voice"]]
    times = sorted(r["seconds"] for r in rows)
    count = lambda group, key: f"{sum(r[key] for r in group)}/{len(group)}"
    field = lambda name: f"{sum(r['checked'] is not None and r['checked'][name] == r['want'][name] for r in asked)}/{len(asked)}"
    summary = dict(label=args.label, requests=len(rows), model_right=count(rows, "model_right"), checked_right=count(rows, "checked_right"),
                   model_harm=sum(r["model_harm"] for r in rows), checked_harm=sum(r["checked_harm"] for r in rows),
                   refused_valid=sum(r["checked"] is None for r in asked), unusable=sum(bool(r.get("failed")) for r in rows),
                   english=[count(english, "model_right"), count(english, "checked_right")],
                   other_languages=[count([r for r in rows if r not in english], k) for k in ("model_right", "checked_right")],
                   by_part={k: field(k) for k in ("nets", "protected", "objective", "limits", "guide")}, median_seconds=times[len(times) // 2])
    args.out.write_text(json.dumps(dict(summary=summary, results=rows), indent=1, ensure_ascii=False) + "\n")
    print(json.dumps(summary))


if __name__ == "__main__":
    main()
