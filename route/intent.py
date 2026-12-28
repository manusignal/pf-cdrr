"""Turn a written change request into a draft repair scope that a person confirms.

A language model proposes. Everything it proposes is then checked against the
board and against the words of the request by plain code. The model never
selects copper to change. A draft with any open question cannot start a repair.
"""
from difflib import get_close_matches
import json
import os
import re
from urllib import request as http
from urllib.error import HTTPError, URLError

GOALS = ("minimal", "length", "vias")
# Words that must appear in a request before a preference is taken from it.
SIGNS = dict(minimal=r"minim|disrupt|disturb|least|as little|little (change|impact)|few\w* (net|change)",
             length=r"short|length", vias=r"(few|least|less|minimi[sz]|reduc|avoid)\w*\s+(\w+\s+){0,2}vias?\b")
COUNTS = "zero one two three four five six seven eight nine ten eleven twelve".split()
# The only things a model may hold a draft up for.
DOUBTS = ("unknown_name", "ambiguous_name", "contradiction")
# A request must ask for routing work in so many words. ManuRouter does nothing else.
ASKS = r"rout|redo|rework|redraw|repair|reconnect|\bconnect|\bfix|clean up"
# Naming a component brings in its nets. Beyond this many, the nets must be named.
PART_NETS = 8
TEXT_LIMIT = 2000
WORD = r"A-Za-z0-9_"

SYSTEM = """You sort the names in an engineer's routing request for a PCB review tool. You never route anything.
You get the request and the net and component names that software found in it. Decide what the engineer wants done with each, then answer with one JSON object and nothing else:
{
  "editable": [nets the engineer wants rerouted],
  "protected": [nets the engineer says must not change],
  "parts": [components whose connections the engineer wants rerouted],
  "objective": "minimal" | "length" | "vias" | null,
  "max_added_vias": integer or null,
  "max_added_length_mm": number or null,
  "questions": [{"kind": "unknown_name" | "ambiguous_name" | "contradiction",
                 "term": the exact words from the request that the question is about,
                 "question": one short question}]
}
Rules:
- Use only the names listed, spelled exactly. Put nets under "editable" or "protected" and components under "parts".
- List a component under "parts" when the engineer moved, replaced or changed it and wants it reconnected, or asks to reroute its nets. Do not look up its nets. Software does that.
- When the request names both nets and a component only to say where they are, list the nets and not the component.
- "objective" is "minimal" for least disruption, "length" for shortest routing, "vias" for fewest vias. A maximum number of vias or millimeters is a limit, not an objective. Use null when no preference is stated.
- A limit needs a number, or words such as "without adding any vias", which mean 0.
- When the request asks to reroute something whose name is not listed, ask with "unknown_name". Do not guess.
- When the request names a group of signals instead of nets, ask with "ambiguous_name".
- When the same net must both change and stay, ask with "contradiction".
- Ask about nothing else."""


def facts(scene, text=None):
    """What the model is told. Names only, no geometry.

    Code finds the names the request uses, so the model never has to search a long board.
    It is left with the part that needs language: what the engineer wants done with each.
    """
    parts = {}
    for pad in scene["pads"]:
        if pad[0] and pad[2]:
            parts.setdefault(pad[0], set()).add(pad[2])
    found = scene.get("native") or {}
    seen = (lambda name: True) if text is None else (lambda name: mentions(text, name))
    return dict(
        nets_named_in_the_request=[n for n in scene["nets"] if seen(n)],
        components_named_in_the_request=[ref for ref in sorted(parts) if seen(ref)],
        locked_nets=[n for n in scene["locked"] if seen(n)],
        nets_that_must_be_repaired_anyway=sorted(set(scene.get("open_nets", [])) | set(found.get("nets", []))))


SHAPE = dict(type="object", additionalProperties=False,
             required=["editable", "protected", "parts", "objective", "max_added_vias", "max_added_length_mm", "questions"],
             properties=dict(
                 editable=dict(type="array", items=dict(type="string")),
                 protected=dict(type="array", items=dict(type="string")),
                 parts=dict(type="array", items=dict(type="string")),
                 objective=dict(enum=[*GOALS, None]),
                 max_added_vias=dict(type=["integer", "null"]),
                 max_added_length_mm=dict(type=["number", "null"]),
                 questions=dict(type="array", items=dict(
                     type="object", additionalProperties=False, required=["kind", "term", "question"],
                     properties=dict(kind=dict(enum=list(DOUBTS)), term=dict(type="string"),
                                     question=dict(type="string"))))))
# Sent first. The answer is held to the draft shape and the model skips its reasoning pass.
# A server that rejects these options gets the plain request instead.
STRICT = dict(response_format=dict(type="json_schema", json_schema=dict(name="draft", strict=True, schema=SHAPE)),
              chat_template_kwargs=dict(enable_thinking=False))


def ask(text, scene, endpoint, model=None, key=None, timeout=None):
    """One chat completion against an OpenAI-compatible endpoint. Returns the model's JSON object.

    ROUTE_LLM_TIMEOUT sets the wait in seconds. ROUTE_LLM_EXTRA holds a JSON object merged into
    the request and replaces the default options above.
    """
    timeout = timeout or float(os.environ.get("ROUTE_LLM_TIMEOUT", 300))
    body = dict(temperature=0, max_tokens=1500, messages=[
        dict(role="system", content=SYSTEM),
        dict(role="user", content="Board facts:\n" + json.dumps(facts(scene, text)) + "\n\nRequest:\n" + text)])
    if model:
        body["model"] = model
    chosen = os.environ.get("ROUTE_LLM_EXTRA")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    answer = None
    for extra in ([json.loads(chosen)] if chosen else [STRICT, {}]):
        call = http.Request(endpoint.rstrip("/") + "/chat/completions", json.dumps({**body, **extra}).encode(), headers)
        try:
            with http.urlopen(call, timeout=timeout) as reply:
                answer = json.load(reply)["choices"][0]["message"]["content"]
            break
        except HTTPError as exc:
            if exc.code == 400 and extra and not chosen:
                continue
            raise ValueError(f"The language model did not answer. Select the nets by hand. HTTP {exc.code}") from None
        except (URLError, OSError, KeyError, IndexError, TypeError, ValueError) as exc:
            raise ValueError("The language model did not answer. Select the nets by hand. " + str(exc)[:120]) from None
    match = re.search(r"\{.*\}", answer or "", re.S)
    try:
        return json.loads(match[0])
    except (TypeError, ValueError):
        raise ValueError("The language model answered without a usable draft. Select the nets by hand.") from None


def mentions(text, name):
    """True when the request contains this exact name, not as part of a longer one."""
    return re.search(rf"(?<![{WORD}/+\-]){re.escape(name)}(?![{WORD}+\-])", text) is not None


def resolve(text, draft, scene):
    """Check a model draft. Keep only what the board and the request text support."""
    problems, notes = [], []
    nets, locked = set(scene["nets"]), set(scene["locked"])
    found = scene.get("native") or {}
    required = set(scene.get("open_nets", [])) | set(found.get("nets", []))
    parts = {}
    for pad in scene["pads"]:
        parts.setdefault(pad[0], set()).add(pad[2])
    counts = {}
    for part in scene["parts"]:
        counts[part[0]] = counts.get(part[0], 0) + 1

    def names(field):
        value = draft.get(field, []) if isinstance(draft, dict) else None
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            problems.append(f"The draft has no usable list of {field}.")
            return []
        return list(dict.fromkeys(value))

    def number(field, whole):
        value = draft.get(field) if isinstance(draft, dict) else None
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int if whole else (int, float)) or value < 0:
            problems.append(f"The limit {field} is not a usable number.")
            return None
        return value

    if not isinstance(draft, dict):
        draft = {}
        problems.append("The language model returned no draft.")
    editable, protected, named = names("editable"), names("protected"), names("parts")
    asked = draft.get("questions", [])
    if not isinstance(asked, list):
        problems.append("The draft has no usable list of questions.")
        asked = []
    for item in asked:
        if isinstance(item, str):
            problems.append("Unclear: " + item[:200])
            continue
        if not (isinstance(item, dict) and item.get("kind") in DOUBTS
                and all(isinstance(item.get(key), str) for key in ("term", "question"))):
            problems.append("The draft holds a question ManuRouter cannot read.")
            continue
        term, exact = item["term"].strip(), item["term"].strip() in nets or counts.get(item["term"].strip()) == 1
        quoted = bool(term) and term.lower() in text.lower()
        # A question holds the draft only when it is about words the request really uses.
        # A doubt about a name that matches the board exactly is no doubt.
        if quoted and (item["kind"] == "contradiction" or not exact):
            problems.append("Unclear: " + item["question"][:200])
        else:
            notes.append("Set aside a question from the model: " + item["question"][:160])
    for name in editable + protected:
        if name not in nets:
            close = get_close_matches(name, sorted(nets), 3, 0.6)
            problems.append(f"There is no net named {name}." + (" Closest: " + ", ".join(close) + "." if close else ""))
    for ref in named:
        if counts.get(ref) != 1:
            problems.append(f"There is no single component named {ref}.")
    named = [ref for ref in named if counts.get(ref) == 1 and mentions(text, ref)]
    # A name spelled in another case is a different name to KiCad. Never correct it silently.
    for name in sorted(nets):
        loose = re.search(rf"(?<![{WORD}/+\-]){re.escape(name)}(?![{WORD}+\-])", text, re.I)
        if loose and loose[0] != name and loose[0] not in nets and not mentions(text, name):
            problems.append(f"The request says {loose[0]}. The board has {name}. Use the exact name.")
    for name in sorted(set(editable) & set(protected)):
        problems.append(f"{name} is listed both as editable and as protected.")

    # The model says which components are meant. Code looks up their nets, so none is missed.
    whole = {}
    for ref in named:
        joined = parts.get(ref, set()) - {""}
        if len(joined) > PART_NETS:
            problems.append(f"{ref} connects {len(joined)} nets. Name the nets to reroute.")
        else:
            whole.update({name: ref for name in sorted(joined - set(protected))})
    scope = []
    for name in list(dict.fromkeys(editable + list(whole))):
        if name not in nets or name in protected:
            continue
        if name in locked:
            problems.append(f"{name} has locked copper and cannot be rerouted.")
        elif mentions(text, name):
            scope.append(dict(net=name, because="named in the request"))
        elif name in whole:
            scope.append(dict(net=name, because=f"connects to {whole[name]}, named in the request"))
        else:
            # The model reached beyond the words of the request. Leave it out and say so.
            notes.append(f"Left out {name}. The request names neither it nor a component on it.")
    for name in sorted(required - {item["net"] for item in scope}):
        if name in protected:
            problems.append(f"{name} has an open connection or a short and cannot stay protected.")
        elif name in locked:
            problems.append(f"{name} has an open connection or a short and locked copper.")
        else:
            scope.append(dict(net=name, because="has an open connection or a short, which must be repaired"))
    for name in protected:
        if name in nets and not mentions(text, name):
            notes.append(f"{name} is marked protected by the model. The request does not name it.")
    objective = draft.get("objective")
    if objective is not None and objective not in GOALS:
        problems.append("The stated objective is not one ManuRouter offers.")
        objective = None
    elif objective and not re.search(SIGNS[objective], text, re.I):
        # Models tend to fill in a preference. Keep one only when the request words support it.
        notes.append(f"Dropped the preference for {objective}. The request states none.")
        objective = None
    limits = {}
    for key, value in (("vias", number("max_added_vias", True)), ("length_mm", number("max_added_length_mm", False))):
        if value is None:
            continue
        spelled = [f"{value:g}"] + ([COUNTS[int(value)]] if value == int(value) and value < len(COUNTS) else [])
        if value == 0:
            spelled += ["no", "without", "not", "none"]
        if any(re.search(rf"(?<![\w.]){re.escape(word)}(?![\w]|\.\d)", text, re.I) for word in spelled):
            limits[key] = value
        else:
            notes.append(f"Dropped a limit of {value:g}. The request does not state that number.")
    if not problems and not re.search(ASKS, text, re.I):
        problems.append("The request does not ask for rerouting. ManuRouter reroutes nets. It does not move parts, "
                        "add parts or change the netlist.")
    if not problems and not any("request" in item["because"] for item in scope):
        problems.append("The request names no net to reroute. ManuRouter reroutes nets. It does not move parts or change rules."
                        + (" Nets that need repair anyway are preselected below." if scope else ""))
    return dict(text=text, editable=scope, protected=[n for n in protected if n in nets],
                objective=objective, limits=limits, problems=problems, notes=notes, ready=not problems)


def draft(text, scene, endpoint, model=None, key=None):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Describe the change first.")
    if len(text) > TEXT_LIMIT:
        raise ValueError(f"Keep the request under {TEXT_LIMIT} characters.")
    text = text.strip()
    return resolve(text, ask(text, scene, endpoint, model, key), scene)
