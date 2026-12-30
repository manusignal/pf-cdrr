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

import board

GOALS = ("minimal", "length", "vias")
# Words that must appear in a request before a preference is taken from it.
SIGNS = dict(minimal=r"minim|disrupt|disturb|least|as little|little (change|impact)|few\w* (net|change)",
             length=r"short|length", vias=r"(few|least|less|minimi[sz]|reduc|avoid)\w*\s+(\w+\s+){0,2}vias?\b")
COUNTS = "zero one two three four five six seven eight nine ten eleven twelve".split()
# The only things a model may hold a draft up for.
DOUBTS = ("unknown_name", "ambiguous_name", "contradiction")
# Used when the draft does not say whether routing is wanted at all. ManuRouter does nothing else.
ASKS = r"rout|redo|rework|redraw|repair|reconnect|\bconnect|\bfix|clean up"
# Naming a component brings in its nets. Beyond this many, the nets must be named.
PART_NETS = 8
TEXT_LIMIT = 2000
WORD = r"A-Za-z0-9_"

SYSTEM = """You read an engineer's request to a PCB tool that can do one thing: reroute nets. Software has already found every net and component name in the request.
First decide the "task", and copy into "task_words" the few words that ask for it:
- "reroute": the engineer wants tracks routed, redone or reconnected, in any wording. This includes a component that has already been moved, turned or replaced and now needs its connections back.
- "other": the engineer asks for anything else, such as to turn, move, swap, add, remove, rename or widen something, to pour or fill copper, or asks a question. Turning or moving a component is not routing. It stays "other" when the request adds that no rerouting is needed.
Then for each name, in order, first copy the few words of the request that decide what should happen to it, then give its role:
- "reroute": the engineer wants this net rerouted, or wants this component reconnected because it was moved, turned, replaced or changed.
- "keep": the engineer says this must not change, is final, approved, frozen, critical or off limits.
- "avoid": only for a component. The new tracks should stay away from it, go around it or not pass near it.
- "mentioned": it only says where something is. Nothing should happen to it.
- "unclear": the request says both that it should change and that it should stay.
A request often names one net to reroute and another to keep. Read which is which with care.
Then fill in the rest:
- "missing": the words for anything the engineer wants rerouted that is not in the list of names, such as an unknown name or a group of signals. Otherwise null.
- "layer": the copper layers from the list below on which the engineer wants the new tracks. "Top" or "front" means the first, "bottom" or "back" the last, "inner" the ones between. When told to stay off a layer, give the others. An empty list when no layer is mentioned.
- "objective": "length" for short paths, "vias" for few or no unnecessary vias, "minimal" for little change to the layout, null when no wish is stated. A stated maximum is a limit, not an objective.
- "max_added_vias" and "max_added_length_mm": the stated maximum. Zero when no extra via is allowed. Otherwise null.
- "layer_words", "objective_words" and "limit_words": the exact words of the request that say so, copied in the language of the request, or null when there are none. Without such words the matching answer must be empty or null.
The request may be in any language.
Answer with one JSON object and nothing else."""

# A model tuned on this task has learned the instructions. It only needs to know which task it is.
TUNED = "manurouter"
SHORT = "Read a request for a PCB routing tool. Decide the task, give every listed name a role, and quote the words for each answer. Reply with one JSON object."


def system(model):
    return SHORT if (model or "").lower().startswith(TUNED) else SYSTEM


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


ROLES = ("reroute", "keep", "avoid", "mentioned", "unclear")


def labels(text, scene):
    """Every name in the request, in the order it appears, with what it is."""
    found = facts(scene, text)
    names = [("net", n) for n in found["nets_named_in_the_request"]] + [
        ("component", c) for c in found["components_named_in_the_request"]]
    return {f"{kind} {name}": (kind, name) for kind, name in sorted(names, key=lambda item: (text.find(item[1]), item[0]))}


def shape(names, layers=()):
    """The answer must give a role for each name, so none can be skipped or invented."""
    role = lambda label: dict(type="object", additionalProperties=False, required=["words", "role"], properties=dict(
        words=dict(type="string", maxLength=90),
        role=dict(enum=[r for r in ROLES if r != "avoid" or label.startswith("component ")])))
    first = dict(task_words=dict(type=["string", "null"], maxLength=90), task=dict(enum=["reroute", "other"]))
    rest = dict(missing=dict(type=["string", "null"]),
                layer_words=dict(type=["string", "null"]), layer=dict(type="array", items=dict(enum=list(layers) or [""])),
                objective_words=dict(type=["string", "null"]), objective=dict(enum=[*GOALS, None]),
                limit_words=dict(type=["string", "null"]), max_added_vias=dict(type=["integer", "null"]),
                max_added_length_mm=dict(type=["number", "null"]))
    listed = dict(type="object", additionalProperties=False, required=list(names), properties={n: role(n) for n in names})
    return dict(type="object", additionalProperties=False, required=[*first, "names", *rest], properties=dict(**first, names=listed, **rest))


def strict(names, layers=()):
    """Sent first. The answer is held to the shape above and the model skips its reasoning pass.
    A server that rejects these options gets the plain request instead."""
    return dict(response_format=dict(type="json_schema", json_schema=dict(name="roles", strict=True, schema=shape(names, layers))),
                chat_template_kwargs=dict(enable_thinking=False))


def as_draft(answer, names, scene):
    """Turn roles into the draft that ``resolve`` checks."""
    draft = dict(editable=[], protected=[], parts=[], questions=[], avoid=[], layers=answer.get("layer") or [], task=answer.get("task"),
                 **{k: answer.get(k) for k in ("objective", "max_added_vias", "max_added_length_mm")},
                 words={k: answer.get(k + "_words") for k in ("layer", "objective", "limit")})
    given = answer.get("names")
    draft["words"]["names"] = [v.get("words") for v in given.values() if isinstance(v, dict)] if isinstance(given, dict) else []
    for label, (kind, name) in names.items():
        item = given.get(label) if isinstance(given, dict) else None
        role = item.get("role") if isinstance(item, dict) else None
        if role == "reroute":
            draft["editable" if kind == "net" else "parts"].append(name)
        elif role == "keep":
            draft["protected"] += [name] if kind == "net" else sorted({p[2] for p in scene["pads"] if p[0] == name and p[2]})
        elif role == "avoid" and kind == "component":
            draft["avoid"].append(name)
        elif role != "mentioned":
            draft["questions"].append(dict(kind="contradiction", term=name, question=f"Should {name} change or stay?"))
    if answer.get("missing"):
        draft["questions"].append(dict(kind="unknown_name", term=str(answer["missing"]),
                                       question=f"Which nets are meant by “{str(answer['missing'])[:80]}”?"))
    return draft


def ask(text, scene, endpoint, model=None, key=None, timeout=None):
    """One chat completion against an OpenAI-compatible endpoint. Returns a draft for ``resolve``.

    ROUTE_LLM_TIMEOUT sets the wait in seconds. ROUTE_LLM_EXTRA holds a JSON object merged into
    the request and replaces the default options above.
    """
    names, layers = labels(text, scene), [name for _, name in scene["cu_layers"]]
    timeout = timeout or float(os.environ.get("ROUTE_LLM_TIMEOUT", 300))
    body = dict(temperature=0, max_tokens=1500, messages=[
        dict(role="system", content=system(model)),
        dict(role="user", content="Names found, in order: " + (", ".join(names) or "none") + "\nCopper layers, top to bottom: " + ", ".join(layers) + "\n\nRequest:\n" + text)])
    if model:
        body["model"] = model
    chosen = os.environ.get("ROUTE_LLM_EXTRA")
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = "Bearer " + key
    answer = None
    for extra in ([json.loads(chosen)] if chosen else [strict(names, layers), {}]):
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
        return as_draft(json.loads(match[0]), names, scene)
    except (TypeError, ValueError, AttributeError):
        raise ValueError("The language model answered without a usable draft. Select the nets by hand.") from None


def mentions(text, name):
    """True when the request contains this exact name, not as part of a longer one."""
    return re.search(rf"(?<![{WORD}/+\-]){re.escape(name)}(?![{WORD}+\-]|/\w)", text) is not None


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
    # Words that look like names and match nothing on the board. Better to ask than to skip one.
    left = text
    for name in sorted((n for n in nets | set(counts) if n and mentions(text, n)), key=len, reverse=True):
        left = left.replace(name, " ")
    for word in dict.fromkeys(re.findall(r"(?<![\w/+\-.])[/+\-]?[A-Za-z0-9_][\w/+\-]*\w", left)):
        if (re.search(r"[A-Za-z]", word) and re.search(r"[\d_/]", word) and word not in nets and word not in counts
                and not re.fullmatch(r"\d+(?:\.\d+)?(?:mm|mils?|um|in|x|nd|rd|th|st|k|v|a)?", word, re.I)
                and not any(word.lower() == n.lower() for n in nets) and not any(word in p for p in problems)):
            close = get_close_matches(word, sorted(nets), 3, 0.6)
            problems.append(f"Nothing on this board is named {word}." + (" Closest: " + ", ".join(close) + "." if close else ""))
    # A name spelled in another case is a different name to KiCad. Never correct it silently.
    for name in sorted(nets):
        loose = re.search(rf"(?<![{WORD}/+\-]){re.escape(name)}(?![{WORD}+\-])", text, re.I)
        # A net called A is not meant by the word "a".
        if len(name) > 1 and loose and loose[0] != name and loose[0] not in nets and not mentions(text, name):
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
    # Preferences, limits and layers must rest on words of the request. English is recognized
    # directly. For any other wording or language the model has to quote it, and code finds the quote.
    names_used = [n for n in nets | set(counts) if n and mentions(text, n)]
    plain = lambda words: re.sub(r"\s+", " ", words).strip(" .,;:!?\"'“”。，；：！？").lower()

    def quoted(kind):
        words = (draft.get("words") or {}).get(kind)
        if not isinstance(words, str) or len(plain(words)) < 2 or plain(words) not in plain(text):
            return False
        if kind == "objective":
            # One phrase cannot prove two things. Small models give the words for a layer, a limit
            # or a net to keep as the reason for a preference nobody stated.
            said = draft.get("words") or {}
            others = [said.get("layer"), said.get("limit"), *(said.get("names") or [])]
            if any(isinstance(o, str) and len(plain(o)) >= 2 and (plain(o) in plain(words) or plain(words) in plain(o)) for o in others):
                return False
        for name in names_used:
            words = words.replace(name, "")
        return len(plain(words)) >= 2

    objective = draft.get("objective")
    if objective is not None and objective not in GOALS:
        problems.append("The stated objective is not one ManuRouter offers.")
        objective = None
    elif objective == "vias" and draft.get("max_added_vias") is not None and not re.search(SIGNS["vias"], text, re.I):
        objective = None  # A maximum was stated, and the model counted it twice.
    elif objective and not re.search(SIGNS[objective], text, re.I) and not quoted("objective"):
        # Models tend to fill in a preference. Keep one only when the request words support it.
        notes.append(f"Dropped the preference for {objective}. The request states none.")
        objective = None
    guide = {}
    order = [name for _, name in scene.get("cu_layers", [])]
    layers = [n for n in (draft.get("layers") or []) if n in order]
    if layers and set(layers) != set(order):
        # Keep a layer only when the request speaks of one.
        if re.search(r"\b(top|bottom|front|back|inner|inside|outer|component side|solder side|layers?|side)\b|\.Cu\b", text, re.I) or quoted("layer"):
            guide["layers"] = sorted(set(layers), key=order.index)
        else:
            notes.append("Dropped a layer. The request mentions none.")
    away = [ref for ref in names("avoid") if counts.get(ref) == 1 and mentions(text, ref)] if draft.get("avoid") else []
    if away:
        guide["avoid"] = away
    if guide and not problems:
        try:
            board.guidance(guide, scene, {item["net"] for item in scope})
        except ValueError as exc:
            problems.append(str(exc))
    limits = {}
    for key, value in (("vias", number("max_added_vias", True)), ("length_mm", number("max_added_length_mm", False))):
        if value is None:
            continue
        spelled = [f"{value:g}"] + ([COUNTS[int(value)]] if value == int(value) and value < len(COUNTS) else [])
        # "No vias" and "without adding any vias" mean zero. A "not" elsewhere in the request does not.
        unit = r"vias?\b" if key == "vias" else r"(?:track|trace|length|longer|mm)\b"
        none = value == 0 and re.search(rf"(?:\b(?:no|zero|without|not|none|single)\b|n't)[^.;,]{{0,30}}?\b{unit}", text, re.I)
        if none or quoted("limit") or any(re.search(rf"(?<![\w.]){re.escape(word)}(?![\w]|\.\d)", text, re.I) for word in spelled):
            limits[key] = value
        else:
            notes.append(f"Dropped a limit of {value:g}. The request does not state that number.")
    if not problems and (draft.get("task") == "other" or draft.get("task") is None and not re.search(ASKS, text, re.I)):
        problems.append("The request does not ask for rerouting. ManuRouter reroutes nets. It does not move parts, "
                        "add parts or change the netlist.")
    if not problems and not any("request" in item["because"] for item in scope):
        problems.append("The request names no net to reroute. ManuRouter reroutes nets. It does not move parts or change rules."
                        + (" Nets that need repair anyway are preselected below." if scope else ""))
    return dict(text=text, editable=scope, protected=[n for n in protected if n in nets],
                objective=objective, limits=limits, guide=guide, problems=problems, notes=notes, ready=not problems)


def draft(text, scene, endpoint, model=None, key=None):
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Describe the change first.")
    if len(text) > TEXT_LIMIT:
        raise ValueError(f"Keep the request under {TEXT_LIMIT} characters.")
    text = text.strip()
    return resolve(text, ask(text, scene, endpoint, model, key), scene)
