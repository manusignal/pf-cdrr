"""Private copies of newer KiCad boards in the KiCad 9 file format, for the routing engine.

The engine is built from KiCad 9 and refuses later files. This keeps what routing
needs, which is layers, setup, nets, pads, copper, outlines and rule areas, and
drops the rest. The copy never leaves the temporary directory. Routed copper goes
back onto the original board, and the user's own KiCad judges that board.
"""
from pathlib import Path
import re

FORMAT = 20241229
TOKEN = re.compile(r'"(?:[^"\\]|\\.)*"|[()]|[^\s()"]+')
BOARD = {"generator", "generator_version", "general", "paper", "layers", "setup", "net", "footprint", "segment",
         "via", "arc", "zone"}
SHAPES = {"line", "arc", "circle", "rect", "poly", "curve"}
FOOTPRINT = {"locked", "layer", "uuid", "at", "attr", "pad", "zone", "clearance", "solder_mask_margin",
             "solder_paste_margin", "solder_paste_ratio", "solder_paste_margin_ratio", "zone_connect",
             "net_tie_pad_groups"}
NEWER = {"tenting", "covering", "plugging", "capping", "filling", "duplicate_pad_numbers_are_jumpers", "backdrill",
         "tertiary_drill", "front_post_machining", "back_post_machining", "filled_polygon"}


def version(path):
    with open(path, encoding="utf-8") as stream:
        found = re.search(r"\(version\s+(\d+)\)", stream.read(400))
    return int(found[1]) if found else 0


def parse(text):
    stack = [[]]
    for token in TOKEN.findall(text):
        if token == "(":
            stack.append([])
        elif token == ")":
            done = stack.pop()
            if not stack:
                raise ValueError("Unbalanced board file.")
            stack[-1].append(done)
        else:
            stack[-1].append(token)
    if len(stack) != 1 or len(stack[0]) != 1:
        raise ValueError("Unbalanced board file.")
    return stack[0][0]


def dump(node):
    parts, pending = [], [node]
    while pending:
        item = pending.pop()
        if isinstance(item, list):
            parts.append("(")
            pending.append(")\n")
            pending.extend(reversed(item))
        else:
            parts.append(item)
    return " ".join(parts)


def child(node, name):
    return next((c for c in node[1:] if isinstance(c, list) and c and c[0] == name), None)


def matters(node):
    """Outline, copper and courtyard graphics take part in routing or its checks."""
    layers = " ".join(str(v) for name in ("layer", "layers") for v in (child(node, name) or [])[1:])
    return "Edge.Cuts" in layers or ".Cu" in layers or "CrtYd" in layers


def convert(text):
    root = parse(text)
    if root[0] != "kicad_pcb":
        raise ValueError("Not a KiCad board.")
    codes = {'""': 0}

    def code(name):
        return str(codes.setdefault(name if name.startswith('"') else f'"{name}"', len(codes)))

    def renet(node, style):
        """KiCad 10 names nets. KiCad 9 numbers them, with the name repeated on pads and zones."""
        result = []
        for item in node:
            if not isinstance(item, list) or not item:
                result.append(item)
            elif item[0] in NEWER:
                continue
            elif item[0] == "net" and len(item) == 2 and not re.fullmatch(r"\d+", item[1]):
                name = item[1] if item[1].startswith('"') else f'"{item[1]}"'
                result.append(["net", code(name), name] if style == "pad" else ["net", code(name)])
                if style == "zone":
                    result.append(["net_name", name])
            else:
                result.append(item)
        if style == "zone" and not any(isinstance(c, list) and c[:1] == ["net"] for c in result):
            result[1:1] = [["net", "0"], ["net_name", '""']]
        return result

    body, nets = [], []
    for node in root[1:]:
        if not isinstance(node, list):
            continue
        kind = node[0]
        if kind == "net" and len(node) == 3:
            codes[node[2]] = int(node[1])
            nets.append(node)
        elif kind == "setup":
            body.append([c for c in node if not (isinstance(c, list) and c[0] in NEWER | {"pcbplotparams"})])
        elif kind in ("segment", "arc", "via"):
            body.append(renet(node, "track"))
        elif kind == "zone":
            body.append(renet(node, "zone"))
        elif kind == "footprint":
            kept = node[:2]
            for item in node[2:]:
                if not isinstance(item, list):
                    kept.append(item)
                elif item[0] == "pad":
                    kept.append(renet(item, "pad"))
                elif item[0] == "zone":
                    kept.append(renet(item, "zone"))
                elif item[0] in FOOTPRINT or (item[0] == "property" and item[1] == '"Reference"') or (
                        item[0].startswith("fp_") and item[0][3:] in SHAPES and matters(item)):
                    kept.append(item)
            body.append(kept)
        elif kind in BOARD:
            body.append(node)
        elif kind.startswith("gr_") and kind[3:] in SHAPES and matters(node):
            body.append(renet(node, "track"))
    if not nets:
        nets = [["net", str(number), name] for name, number in codes.items()]
    first = next((i for i, n in enumerate(body) if n[0] not in ("generator", "generator_version", "general", "paper",
                                                                "layers", "setup")), len(body))
    return dump(["kicad_pcb", ["version", str(FORMAT)], *body[:first], *nets, *body[first:]]) + "\n"


def readable(path):
    """The board itself when the engine can open it, otherwise a converted sibling."""
    path = Path(path)
    if version(path) <= FORMAT:
        return path
    copy = path.with_name(path.stem + "_v9.kicad_pcb")
    copy.write_text(convert(path.read_text(encoding="utf-8")), encoding="utf-8")
    project = path.with_suffix(".kicad_pro")
    if project.is_file():
        copy.with_suffix(".kicad_pro").write_bytes(project.read_bytes())
    return copy
