"""Give the router a conservative view of simple custom clearance rules.

PNS reads net classes and never reads the .kicad_dru file. Rules of the form
``A.NetName == 'X'`` or ``A.NetClass == 'C'`` with a minimum clearance become
net class clearances in the solver's private project copy. Everything else is
left to KiCad's own DRC after routing, which always uses the unmodified files.
"""
from fnmatch import fnmatchcase
import json
import re

UNITS = {"mm": 1.0, "mil": 0.0254, "in": 25.4, "um": 0.001}
SIMPLE = re.compile(r"\s*A\.(NetName|NetClass)\s*==\s*'([^']*)'\s*")


def parse(text):
    """Minimal s-expression reader for the KiCad rule grammar."""
    tokens = re.findall(r'\(|\)|"(?:[^"\\]|\\.)*"|#[^\n]*|[^\s()"]+', text)
    stack = [[]]
    for token in tokens:
        if token.startswith("#"):
            continue
        if token == "(":
            stack.append([])
        elif token == ")":
            if len(stack) == 1:
                raise ValueError("Unbalanced rule file.")
            done = stack.pop()
            stack[-1].append(done)
        else:
            stack[-1].append(token[1:-1].replace('\\"', '"') if token.startswith('"') else token)
    if len(stack) != 1:
        raise ValueError("Unbalanced rule file.")
    return stack[0]


def clearances(text):
    """Return (kind, name, mm) for each rule the solver can honor, and the names of the rest."""
    hinted, other = [], []
    for node in parse(text):
        if not isinstance(node, list) or not node or node[0] != "rule":
            continue
        name = node[1] if len(node) > 1 and isinstance(node[1], str) else "?"
        parts = [p for p in node[2:] if isinstance(p, list) and p]
        conditions = [p[1] for p in parts if p[0] == "condition" and len(p) == 2]
        constraints = [p for p in parts if p[0] == "constraint"]
        match = SIMPLE.fullmatch(conditions[0]) if len(conditions) == 1 else None
        value = None
        if match and len(constraints) == 1 and len(parts) == 2 and constraints[0][1:2] == ["clearance"]:
            for arg in constraints[0][2:]:
                unit = re.fullmatch(r"([0-9.]+)(mm|mil|in|um)", arg[1]) if (
                    isinstance(arg, list) and len(arg) == 2 and arg[0] == "min") else None
                if unit:
                    value = float(unit[1]) * UNITS[unit[2]]
        if value is None:
            other.append(name)
        else:
            hinted.append((match[1], match[2], value, name))
    return hinted, other


def widen(pro, clearance):
    """Raise every net class to at least this clearance in mm, for the router's copy only."""
    data = json.loads(pro)
    for item in data.setdefault("net_settings", {}).setdefault("classes", []):
        item["clearance"] = max(item.get("clearance", 0), clearance)
    return json.dumps(data, indent=2).encode()


def project(pro, rules):
    """Return the solver project bytes and a summary of which rules were passed on."""
    hinted, other = clearances(rules)
    data = json.loads(pro)
    settings = data.setdefault("net_settings", {})
    classes = settings.setdefault("classes", [])
    patterns = settings.get("netclass_patterns") or []
    by_name = {c.get("name"): c for c in classes}
    for index, (kind, target, value, _) in enumerate(hinted):
        if kind == "NetClass":
            if target in by_name:
                by_name[target]["clearance"] = max(by_name[target].get("clearance", 0), value)
            continue
        current = next((p["netclass"] for p in patterns if fnmatchcase(target, p["pattern"])), "Default")
        base = dict(by_name.get(current) or by_name.get("Default") or {})
        base.update(name=f"route_rule_{index}", clearance=max(base.get("clearance", 0), value))
        classes.append(base)
        by_name[base["name"]] = base
        patterns = [dict(netclass=base["name"], pattern=target)] + [p for p in patterns if p["pattern"] != target]
    settings["netclass_patterns"] = patterns
    return json.dumps(data, indent=2).encode(), dict(
        solver=[rule for *_, rule in hinted], verifier_only=other)
