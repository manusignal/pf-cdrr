"""Clean-room standalone Specctra `.dsn` -> KiCad 9 `.kicad_pcb` + `.kicad_pro` converter.

Enables PF-CDRR and `specctra_eco.py` to accept pure Specctra `.dsn` exports directly
from Altium Designer, Cadence Allegro/OrCAD, Siemens PADS/Xpedition, or KiCad
WITHOUT requiring a `.kicad_pcb` input file.

Parses:
  - `(unit ...)` / `(resolution ...)` (um, mm, mil, inch)
  - `(structure (layer ...) (boundary ...) (via ...) (rule ...))`
  - `(library (image ...) (padstack ...))` (circle, rect, path/oblong, polygon; SMD & THT)
  - `(placement (component ... (place ref x y side rot)))` (front & back mirror/rotation)
  - `(network (net ...) (class ...))` (per-netclass track width, clearance, via size)
  - `(wiring (wire ...) (via ...))` (pre-routed copper for partial/ECO `.dsn` inputs)

Also returns the exact `kicad_to_dsn_layer` name mapping so exported `.ses` files
preserve the host CAD's original copper layer names (e.g., `Top`/`Bottom`, `Front`/`Back`).
"""

from __future__ import annotations

import json
import math
import re
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any


_UNIT_TO_MM = {
    "mm": 1.0,
    "um": 1e-3,
    "mil": 0.0254,
    "inch": 25.4,
    "in": 25.4,
    "cm": 10.0,
}


def parse_sexpr(text: str) -> list:
    """Fast iterative S-expression parser supporting Specctra string quotes."""
    # Detect custom string_quote (default '"')
    quote_char = '"'
    m = re.search(r"\(\s*string_quote\s+(\S)\s*\)", text[:1500])
    if m:
        quote_char = m.group(1)

    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
        elif ch == "(" or ch == ")":
            tokens.append(ch)
            i += 1
        elif ch == quote_char:
            j = i + 1
            buf = []
            while j < n:
                c = text[j]
                if c == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                elif c == quote_char:
                    j += 1
                    break
                else:
                    buf.append(c)
                    j += 1
            tokens.append("".join(buf))
            i = j
        else:
            j = i
            while j < n and not text[j].isspace() and text[j] not in "()":
                j += 1
            tokens.append(text[i:j])
            i = j

    stack: list[list] = [[]]
    for tok in tokens:
        if tok == "(":
            lst: list = []
            stack[-1].append(lst)
            stack.append(lst)
        elif tok == ")":
            if len(stack) > 1:
                stack.pop()
        else:
            stack[-1].append(tok)
    return stack[0][0] if stack[0] else []


def _find_children(node: list, head: str) -> list[list]:
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == head]


def _find_child(node: list, head: str) -> list | None:
    for c in node[1:]:
        if isinstance(c, list) and c and c[0] == head:
            return c
    return None


def _f(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except Exception:
        return default


def _kicad_quote(s: str) -> str:
    esc = str(s).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{esc}"'


def _parse_via_dims_mm(name: str, default_dia: float, default_drill: float) -> tuple[float, float]:
    """Extract (dia_mm, drill_mm) from Specctra via padstack names like `Via[0-3]_889:635_um`."""
    m = re.search(r"([0-9.]+):([0-9.]+)_(um|mm|mil)", name, re.IGNORECASE)
    if m:
        scale = _UNIT_TO_MM.get(m.group(3).lower(), 1e-3)
        dia = float(m.group(1)) * scale
        drill = float(m.group(2)) * scale
        if dia > 0.05 and drill > 0.02:
            return dia, min(drill, dia - 0.05)
    return default_dia, default_drill


def convert_dsn_to_kicad(
    dsn_path: Path,
    out_pcb_path: Path,
    out_pro_path: Path,
    *,
    require_unrouted: bool = False,
) -> dict:
    """Convert a Specctra `.dsn` file into a KiCad 9 `.kicad_pcb` + `.kicad_pro` pair."""
    raw = dsn_path.read_text(errors="replace")
    root = parse_sexpr(raw)
    if not root or root[0] != "pcb":
        raise ValueError(f"Not a valid Specctra DSN file: {dsn_path}")

    # 1. Units & resolution
    unit_scale_mm = 1e-3  # default um
    res_node = _find_child(root, "resolution")
    if res_node and len(res_node) >= 3:
        r_unit = str(res_node[1]).lower()
        r_mult = max(_f(res_node[2], 1.0), 1e-9)
        unit_scale_mm = _UNIT_TO_MM.get(r_unit, 1e-3) / r_mult
    unit_node = _find_child(root, "unit")
    if unit_node and len(unit_node) >= 2:
        u_name = str(unit_node[1]).lower()
        if u_name in _UNIT_TO_MM:
            unit_scale_mm = _UNIT_TO_MM[u_name]

    def to_mm(v: Any) -> float:
        return _f(v) * unit_scale_mm

    # 2. Structure: layers, boundary, default rules, default vias
    struct = _find_child(root, "structure") or ["structure"]
    layer_entries: list[tuple[int, str, str]] = []
    for idx_fallback, ln in enumerate(_find_children(struct, "layer")):
        lname = str(ln[1])
        ltype = "signal"
        tnode = _find_child(ln, "type")
        if tnode and len(tnode) >= 2:
            ltype = str(tnode[1]).lower()
        lidx = idx_fallback
        pnode = _find_child(ln, "property")
        if pnode:
            inode = _find_child(pnode, "index")
            if inode and len(inode) >= 2:
                lidx = int(_f(inode[1], idx_fallback))
        layer_entries.append((lidx, lname, ltype))
    layer_entries.sort(key=lambda x: x[0])
    if len(layer_entries) < 2:
        layer_entries = [(0, "F.Cu", "signal"), (1, "B.Cu", "signal")]

    n_cu = len(layer_entries)
    dsn_to_kicad_layer: dict[str, str] = {}
    kicad_to_dsn_layer: dict[str, str] = {}
    kicad_cu_defs: list[tuple[int, str, str]] = []
    for pos, (_lidx, dsn_name, ltype) in enumerate(layer_entries):
        if pos == 0:
            kid, kname = 0, "F.Cu"
        elif pos == n_cu - 1:
            kid, kname = 31, "B.Cu"
        else:
            kid, kname = pos, f"In{pos}.Cu"
        dsn_to_kicad_layer[dsn_name] = kname
        kicad_to_dsn_layer[kname] = dsn_name
        kicad_cu_defs.append((kid, kname, "power" if ltype == "power" else "signal"))

    # Board boundary polygon(s)
    edge_segments: list[tuple[float, float, float, float]] = []
    for bnode in _find_children(struct, "boundary"):
        for pnode in _find_children(bnode, "path"):
            # (path pcb 0 x1 y1 x2 y2 ...)
            coords = [_f(v) for v in pnode[3:]]
            pts = [(coords[k] * unit_scale_mm, -coords[k + 1] * unit_scale_mm) for k in range(0, len(coords) - 1, 2)]
            for k in range(len(pts)):
                x1, y1 = pts[k]
                x2, y2 = pts[(k + 1) % len(pts)]
                if math.hypot(x2 - x1, y2 - y1) > 1e-4:
                    edge_segments.append((x1, y1, x2, y2))
        for rnode in _find_children(bnode, "rect"):
            # (rect pcb x1 y1 x2 y2)
            if len(rnode) >= 6:
                x1, y1 = to_mm(rnode[2]), -to_mm(rnode[3])
                x2, y2 = to_mm(rnode[4]), -to_mm(rnode[5])
                edge_segments.extend([
                    (x1, y1, x2, y1), (x2, y1, x2, y2), (x2, y2, x1, y2), (x1, y2, x1, y1),
                ])

    # Global structure rules
    def_width_mm = 0.25
    def_clear_mm = 0.20
    for rnode in _find_children(struct, "rule"):
        wnode = _find_child(rnode, "width")
        if wnode and len(wnode) >= 2:
            w_val = to_mm(wnode[1])
            if w_val > 0.05:
                def_width_mm = w_val
        for cnode in _find_children(rnode, "clearance"):
            if len(cnode) >= 2:
                c_val = to_mm(cnode[1])
                if c_val > 0.05:
                    def_clear_mm = min(def_clear_mm, c_val) if def_clear_mm > 0.2 else c_val

    struct_vias: list[str] = []
    for vnode in _find_children(struct, "via"):
        for tok in vnode[1:]:
            if isinstance(tok, str):
                struct_vias.append(tok)

    # 3. Library: padstacks & images
    lib = _find_child(root, "library") or ["library"]
    padstacks: dict[str, dict] = {}
    for ps in _find_children(lib, "padstack"):
        ps_name = str(ps[1])
        shapes = _find_children(ps, "shape")
        cu_layers_hit: set[str] = set()
        shape_kind = "circle"
        w_mm = 0.8
        h_mm = 0.8
        off_x = 0.0
        off_y = 0.0
        for sh in shapes:
            if len(sh) < 2 or not isinstance(sh[1], list):
                continue
            geom = sh[1]
            gtype = str(geom[0]).lower()
            glayer = str(geom[1])
            klayer = dsn_to_kicad_layer.get(glayer)
            if klayer:
                cu_layers_hit.add(klayer)
            if gtype == "circle" and len(geom) >= 3:
                d = max(to_mm(geom[2]), 0.05)
                w_mm, h_mm = d, d
                shape_kind = "circle"
                if len(geom) >= 5:
                    off_x, off_y = to_mm(geom[3]), -to_mm(geom[4])
            elif gtype == "rect" and len(geom) >= 6:
                x1, y1, x2, y2 = to_mm(geom[2]), to_mm(geom[3]), to_mm(geom[4]), to_mm(geom[5])
                w_mm = max(abs(x2 - x1), 0.05)
                h_mm = max(abs(y2 - y1), 0.05)
                off_x = 0.5 * (x1 + x2)
                off_y = -0.5 * (y1 + y2)
                shape_kind = "rect"
            elif gtype == "path" and len(geom) >= 7:
                pw = max(to_mm(geom[2]), 0.05)
                coords = [_f(v) for v in geom[3:]]
                xs = [coords[k] * unit_scale_mm for k in range(0, len(coords) - 1, 2)]
                ys = [coords[k + 1] * unit_scale_mm for k in range(0, len(coords) - 1, 2)]
                w_mm = max((max(xs) - min(xs)) + pw, pw)
                h_mm = max((max(ys) - min(ys)) + pw, pw)
                off_x = 0.5 * (min(xs) + max(xs))
                off_y = -0.5 * (min(ys) + max(ys))
                shape_kind = "oval"
            elif gtype == "polygon" and len(geom) >= 7:
                coords = [_f(v) for v in geom[3:]]
                xs = [coords[k] * unit_scale_mm for k in range(0, len(coords) - 1, 2)]
                ys = [coords[k + 1] * unit_scale_mm for k in range(0, len(coords) - 1, 2)]
                w_mm = max(max(xs) - min(xs), 0.05)
                h_mm = max(max(ys) - min(ys), 0.05)
                off_x = 0.5 * (min(xs) + max(xs))
                off_y = -0.5 * (min(ys) + max(ys))
                shape_kind = "rect"

        is_tht = len(cu_layers_hit) > 1 or ("[A]" in ps_name)
        pad_layer = "*.Cu" if is_tht else (next(iter(cu_layers_hit)) if cu_layers_hit else "F.Cu")
        drill_mm = 0.0
        if is_tht:
            _, parsed_drill = _parse_via_dims_mm(ps_name, min(w_mm, h_mm), min(w_mm, h_mm) * 0.55)
            drill_mm = max(0.2, min(parsed_drill, min(w_mm, h_mm) * 0.72))
        padstacks[ps_name] = {
            "is_tht": is_tht,
            "layer": pad_layer,
            "shape": shape_kind,
            "w": w_mm,
            "h": h_mm,
            "drill": drill_mm,
            "off_x": off_x,
            "off_y": off_y,
        }

    # Default via from structure via list or padstacks
    def_via_dia = 0.6
    def_via_drill = 0.3
    for vn in struct_vias:
        ps = padstacks.get(vn)
        if ps:
            def_via_dia = max(ps["w"], 0.3)
            def_via_dia, def_via_drill = _parse_via_dims_mm(vn, def_via_dia, def_via_dia * 0.55)
            break

    images: dict[str, dict] = {}
    for img in _find_children(lib, "image"):
        img_name = str(img[1])
        pins: list[dict] = []
        keepouts: list[dict] = []
        for pin in _find_children(img, "pin"):
            # (pin <padstack> [(rotate <deg>)] <pin_id> <x> <y>)
            ps_name = str(pin[1])
            idx = 2
            pin_rot = 0.0
            if idx < len(pin) and isinstance(pin[idx], list) and pin[idx][0] == "rotate":
                pin_rot = _f(pin[idx][1])
                idx += 1
            if idx + 2 < len(pin):
                pin_id = str(pin[idx])
                px = to_mm(pin[idx + 1])
                py = -to_mm(pin[idx + 2])  # DSN +Y up -> KiCad +Y down
                pins.append({"padstack": ps_name, "id": pin_id, "x": px, "y": py, "rot": pin_rot})
        for ko in _find_children(img, "keepout"):
            # (keepout <name> (circle|rect|polygon <layer> ...))
            for sub in ko[1:]:
                if not isinstance(sub, list) or len(sub) < 3:
                    continue
                gtype = str(sub[0]).lower()
                klayer = dsn_to_kicad_layer.get(str(sub[1]))
                if not klayer:
                    continue
                if gtype == "circle":
                    d = max(to_mm(sub[2]), 0.1)
                    ox = to_mm(sub[3]) if len(sub) >= 5 else 0.0
                    oy = -to_mm(sub[4]) if len(sub) >= 5 else 0.0
                    keepouts.append({"layer": klayer, "shape": "circle", "x": ox, "y": oy, "w": d, "h": d})
                elif gtype == "rect" and len(sub) >= 6:
                    x1, y1, x2, y2 = to_mm(sub[2]), to_mm(sub[3]), to_mm(sub[4]), to_mm(sub[5])
                    keepouts.append({
                        "layer": klayer, "shape": "rect",
                        "x": 0.5 * (x1 + x2), "y": -0.5 * (y1 + y2),
                        "w": max(abs(x2 - x1), 0.1), "h": max(abs(y2 - y1), 0.1),
                    })
        images[img_name] = {"pins": pins, "keepouts": keepouts}

    # 4. Network: nets & netclasses
    net_node = _find_child(root, "network") or ["network"]
    net_names_ordered: list[str] = []
    pin_to_net: dict[tuple[str, str], tuple[int, str]] = {}
    for net in _find_children(net_node, "net"):
        nname = str(net[1])
        ncode = len(net_names_ordered) + 1
        net_names_ordered.append(nname)
        pnode = _find_child(net, "pins")
        if pnode:
            for ref_pin in pnode[1:]:
                rp = str(ref_pin)
                if "-" in rp:
                    ref, pid = rp.rsplit("-", 1)
                    pin_to_net[(ref, pid)] = (ncode, nname)

    netclasses: list[dict] = []
    netclass_assign: dict[str, str] = {}
    min_width_seen = def_width_mm
    min_clear_seen = def_clear_mm
    min_via_seen = def_via_dia
    min_drill_seen = def_via_drill

    for cnode in _find_children(net_node, "class"):
        cname = str(cnode[1])
        c_nets = [str(tok) for tok in cnode[2:] if isinstance(tok, str)]
        c_w = def_width_mm
        c_cl = def_clear_mm
        c_vd = def_via_dia
        c_vdr = def_via_drill
        circ = _find_child(cnode, "circuit")
        if circ:
            uv = _find_child(circ, "use_via")
            if uv and len(uv) >= 2:
                vname = str(uv[1])
                vps = padstacks.get(vname)
                base_d = vps["w"] if vps else def_via_dia
                c_vd, c_vdr = _parse_via_dims_mm(vname, base_d, base_d * 0.55)
        rnode = _find_child(cnode, "rule")
        if rnode:
            wn = _find_child(rnode, "width")
            if wn and len(wn) >= 2 and to_mm(wn[1]) > 0.05:
                c_w = to_mm(wn[1])
            for cn in _find_children(rnode, "clearance"):
                if len(cn) >= 2 and to_mm(cn[1]) > 0.05:
                    c_cl = to_mm(cn[1])
                    break
        min_width_seen = min(min_width_seen, c_w)
        min_clear_seen = min(min_clear_seen, c_cl)
        min_via_seen = min(min_via_seen, c_vd)
        min_drill_seen = min(min_drill_seen, c_vdr)
        netclasses.append({
            "name": cname,
            "clearance": round(c_cl, 4),
            "track_width": round(c_w, 4),
            "via_diameter": round(c_vd, 4),
            "via_drill": round(c_vdr, 4),
        })
        if cname != "Default":
            for nm in c_nets:
                netclass_assign[nm] = cname

    if not any(nc["name"] == "Default" for nc in netclasses):
        netclasses.insert(0, {
            "name": "Default",
            "clearance": round(def_clear_mm, 4),
            "track_width": round(def_width_mm, 4),
            "via_diameter": round(def_via_dia, 4),
            "via_drill": round(def_via_drill, 4),
        })

    # 5. Placement: components -> KiCad footprints with exact world-transformed pads
    place_node = _find_child(root, "placement") or ["placement"]
    footprints_sexpr: list[str] = []
    pad_count = 0
    for comp in _find_children(place_node, "component"):
        img_name = str(comp[1])
        img_data = images.get(img_name, {"pins": [], "keepouts": []})
        img_pins = img_data["pins"]
        img_kos = img_data["keepouts"]
        for pl in _find_children(comp, "place"):
            if len(pl) < 6:
                continue
            ref = str(pl[1])
            cx = to_mm(pl[2])
            cy = -to_mm(pl[3])
            side = str(pl[4]).lower()
            rot_deg = _f(pl[5])
            is_back = side == "back"
            fp_layer = "B.Cu" if is_back else "F.Cu"

            # Specctra placement transform:
            # On front: CCW rot_deg in DSN (+Y up) => in KiCad (+Y down), rotate by -rot_deg!
            # On back: mirror X first (x -> -x), then rotate by rot_deg in DSN.
            rad = math.radians(rot_deg)
            cos_r, sin_r = math.cos(rad), math.sin(rad)

            pad_lines: list[str] = []
            for pin in img_pins:
                ps = padstacks.get(pin["padstack"])
                if ps is None:
                    continue
                # Pin local coords in DSN (+Y up)
                lx_dsn = pin["x"] + ps["off_x"]
                ly_dsn = -(pin["y"] + ps["off_y"])
                if is_back:
                    lx_dsn = -lx_dsn
                rx_dsn = lx_dsn * cos_r - ly_dsn * sin_r
                ry_dsn = lx_dsn * sin_r + ly_dsn * cos_r
                # Convert relative offset back to KiCad (+Y down)
                dx_k = rx_dsn
                dy_k = -ry_dsn

                # Pad layer
                if ps["is_tht"]:
                    ptype = "thru_hole"
                    layers_str = '"*.Cu" "*.Mask"'
                else:
                    ptype = "smd"
                    pl_name = ps["layer"]
                    if is_back:
                        pl_name = "B.Cu" if pl_name == "F.Cu" else ("F.Cu" if pl_name == "B.Cu" else pl_name)
                    layers_str = f'"{pl_name}"'

                # Effective pad orientation in KiCad
                pad_angle = (rot_deg + pin["rot"]) % 360.0
                if is_back:
                    pad_angle = (-rot_deg - pin["rot"]) % 360.0

                ncode, nname = pin_to_net.get((ref, pin["id"]), (0, ""))
                net_clause = f' (net {ncode} {_kicad_quote(nname)})' if ncode > 0 else ""
                drill_clause = f' (drill {ps["drill"]:.4f})' if ps["is_tht"] else ""
                at_clause = f'{dx_k:.5f} {dy_k:.5f} {pad_angle:.2f}' if abs(pad_angle) > 1e-3 else f'{dx_k:.5f} {dy_k:.5f}'
                pad_lines.append(
                    f'    (pad {_kicad_quote(pin["id"])} {ptype} {ps["shape"]} '
                    f'(at {at_clause}) (size {ps["w"]:.4f} {ps["h"]:.4f}){drill_clause} '
                    f'(layers {layers_str}){net_clause} (uuid "{uuid.uuid4()}"))'
                )
                pad_count += 1

            # Emit image keepouts (e.g. mounting holes / copper obstacles) as un-netted pads so PNS respects clearance!
            ko_by_pos: dict[tuple[float, float, float, float], set[str]] = defaultdict(set)
            for ko in img_kos:
                lx_dsn, ly_dsn = ko["x"], -ko["y"]
                if is_back:
                    lx_dsn = -lx_dsn
                dx_k = lx_dsn * cos_r - ly_dsn * sin_r
                dy_k = -(lx_dsn * sin_r + ly_dsn * cos_r)
                kl = ko["layer"]
                if is_back:
                    kl = "B.Cu" if kl == "F.Cu" else ("F.Cu" if kl == "B.Cu" else kl)
                ko_by_pos[(round(dx_k, 4), round(dy_k, 4), round(ko["w"], 4), round(ko["h"], 4))].add(kl)
            for (dx_k, dy_k, kw, kh), klayers in ko_by_pos.items():
                if len(klayers) > 1:
                    pad_lines.append(
                        f'    (pad "" np_thru_hole circle (at {dx_k:.5f} {dy_k:.5f}) '
                        f'(size {kw:.4f} {kh:.4f}) (drill {min(kw, kh):.4f}) '
                        f'(layers "*.Cu" "*.Mask") (uuid "{uuid.uuid4()}"))'
                    )
                else:
                    kl = next(iter(klayers))
                    pad_lines.append(
                        f'    (pad "" smd circle (at {dx_k:.5f} {dy_k:.5f}) '
                        f'(size {kw:.4f} {kh:.4f}) (layers "{kl}") (uuid "{uuid.uuid4()}"))'
                    )

            fp_block = (
                f'  (footprint {_kicad_quote(img_name)}\n'
                f'    (layer "{fp_layer}")\n'
                f'    (uuid "{uuid.uuid4()}")\n'
                f'    (at {cx:.5f} {cy:.5f})\n'
                f'    (property "Reference" {_kicad_quote(ref)} (at 0 0 0) (layer "F.SilkS") (uuid "{uuid.uuid4()}"))\n'
                + "\n".join(pad_lines)
                + "\n  )"
            )
            footprints_sexpr.append(fp_block)

    # 6. Pre-routed copper from `(wiring ...)` (if present in partial/ECO DSN)
    name_to_code = {nm: idx + 1 for idx, nm in enumerate(net_names_ordered)}
    wiring = _find_child(root, "wiring")
    if require_unrouted and any(len(block) > 1 for block in _find_children(root, "wiring")):
        raise ValueError("OctiEngine requires an unrouted DSN. Use PNS for existing wiring.")
    seg_lines: list[str] = []
    via_lines: list[str] = []
    if wiring:
        for wnode in _find_children(wiring, "wire"):
            pnode = _find_child(wnode, "path")
            nnode = _find_child(wnode, "net")
            if not pnode or not nnode or len(nnode) < 2:
                continue
            ncode = name_to_code.get(str(nnode[1]), 0)
            klayer = dsn_to_kicad_layer.get(str(pnode[1]))
            if not klayer:
                continue
            w_mm = to_mm(pnode[2])
            coords = [_f(v) for v in pnode[3:]]
            pts = [(coords[k] * unit_scale_mm, -coords[k + 1] * unit_scale_mm) for k in range(0, len(coords) - 1, 2)]
            for k in range(len(pts) - 1):
                x1, y1 = pts[k]
                x2, y2 = pts[k + 1]
                if math.hypot(x2 - x1, y2 - y1) > 1e-4:
                    seg_lines.append(
                        f'  (segment (start {x1:.5f} {y1:.5f}) (end {x2:.5f} {y2:.5f}) '
                        f'(width {w_mm:.4f}) (layer "{klayer}") (net {ncode}) (uuid "{uuid.uuid4()}"))'
                    )
        for vnode in _find_children(wiring, "via"):
            if len(vnode) < 4:
                continue
            vname = str(vnode[1])
            vx, vy = to_mm(vnode[2]), -to_mm(vnode[3])
            nnode = _find_child(vnode, "net")
            ncode = name_to_code.get(str(nnode[1]), 0) if (nnode and len(nnode) >= 2) else 0
            vps = padstacks.get(vname)
            base_d = vps["w"] if vps else def_via_dia
            vd, vdr = _parse_via_dims_mm(vname, base_d, base_d * 0.55)
            via_lines.append(
                f'  (via (at {vx:.5f} {vy:.5f}) (size {vd:.4f}) (drill {vdr:.4f}) '
                f'(layers "F.Cu" "B.Cu") (net {ncode}) (uuid "{uuid.uuid4()}"))'
            )

    # 7. Emit KiCad 9 `.kicad_pcb`
    pcb_lines = [
        '(kicad_pcb',
        '  (version 20241229)',
        '  (generator "pf_cdrr_dsn_loader")',
        '  (generator_version "9.0")',
        '  (general',
        '    (thickness 1.6)',
        '    (legacy_teardrops no)',
        '  )',
        '  (paper "A4")',
        '  (layers',
    ]
    for kid, kname, ktype in kicad_cu_defs:
        pcb_lines.append(f'    ({kid} "{kname}" {ktype})')
    pcb_lines.extend([
        '    (36 "B.SilkS" user "B.Silkscreen")',
        '    (37 "F.SilkS" user "F.Silkscreen")',
        '    (38 "B.Mask" user)',
        '    (39 "F.Mask" user)',
        '    (44 "Edge.Cuts" user)',
        '  )',
        '  (setup',
        '    (pad_to_mask_clearance 0)',
        '  )',
        '  (net 0 "")',
    ])
    for idx, nm in enumerate(net_names_ordered, 1):
        pcb_lines.append(f'  (net {idx} {_kicad_quote(nm)})')

    pcb_lines.extend(footprints_sexpr)
    for x1, y1, x2, y2 in edge_segments:
        pcb_lines.append(
            f'  (gr_line (start {x1:.5f} {y1:.5f}) (end {x2:.5f} {y2:.5f}) '
            f'(stroke (width 0.1) (type default)) (layer "Edge.Cuts") (uuid "{uuid.uuid4()}"))'
        )
    pcb_lines.extend(seg_lines)
    pcb_lines.extend(via_lines)
    pcb_lines.append(')')

    out_pcb_path.parent.mkdir(parents=True, exist_ok=True)
    out_pcb_path.write_text("\n".join(pcb_lines) + "\n")

    # 8. Emit KiCad 9 `.kicad_pro` with exact netclasses & design rules
    pro_classes = []
    for nc in netclasses:
        pro_classes.append({
            "bus_width": 12.0,
            "clearance": nc["clearance"],
            "diff_pair_gap": 0.25,
            "diff_pair_via_gap": 0.25,
            "diff_pair_width": 0.2,
            "line_style": 0,
            "microvia_diameter": 0.3,
            "microvia_drill": 0.1,
            "name": nc["name"],
            "pcb_color": "rgba(0, 0, 0, 0.000)",
            "priority": 2147483647,
            "schematic_color": "rgba(0, 0, 0, 0.000)",
            "track_width": nc["track_width"],
            "via_diameter": nc["via_diameter"],
            "via_drill": nc["via_drill"],
            "wire_width": 6.0,
        })
    pro_obj = {
        "board": {
            "design_settings": {
                "rules": {
                    "min_clearance": round(max(0.08, min_clear_seen * 0.9), 4),
                    "min_copper_edge_clearance": 0.2,
                    "min_hole_clearance": 0.2,
                    "min_hole_to_hole": 0.2,
                    "min_through_hole_diameter": round(max(0.15, min_drill_seen * 0.9), 4),
                    "min_track_width": round(max(0.08, min_width_seen * 0.9), 4),
                    "min_via_annular_width": 0.05,
                    "min_via_diameter": round(max(0.25, min_via_seen * 0.9), 4),
                }
            }
        },
        "meta": {"filename": out_pro_path.name, "version": 1},
        "net_settings": {
            "classes": pro_classes,
            "meta": {"version": 4},
            "netclass_assignments": netclass_assign,
        },
    }
    out_pro_path.parent.mkdir(parents=True, exist_ok=True)
    out_pro_path.write_text(json.dumps(pro_obj, indent=2) + "\n")

    return {
        "dsn_path": str(dsn_path),
        "out_pcb": str(out_pcb_path),
        "out_pro": str(out_pro_path),
        "copper_layers": n_cu,
        "kicad_to_dsn_layer": kicad_to_dsn_layer,
        "dsn_to_kicad_layer": dsn_to_kicad_layer,
        "nets": len(net_names_ordered),
        "netclasses": len(netclasses),
        "footprints": len(footprints_sexpr),
        "pads": pad_count,
        "prerouted_segments": len(seg_lines),
        "prerouted_vias": len(via_lines),
    }


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("dsn", type=Path)
    ap.add_argument("out_pcb", type=Path)
    ap.add_argument("out_pro", type=Path)
    args = ap.parse_args()
    print(json.dumps(convert_dsn_to_kicad(args.dsn, args.out_pcb, args.out_pro), indent=2))
