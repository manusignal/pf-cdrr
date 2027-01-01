"""Read KiCad geometry and compare straight tracks and through vias in integer nanometers."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from math import dist, gcd
import json
from pathlib import Path
import tempfile
import specctra_eco as eco
import board_v9
import hints
import native

NM = 1_000_000
CLEAN = {"errors": 0, "connectivity": 1.0}


def snapshot(path):
    copper = eco._extract_board_copper_isolated(path)
    # SWIG and the evaluator use different KiCad runtimes. Keep them isolated.
    layout = eco._run_py_isolated(f"""
import pcbnew as k, json
board = k.LoadBoard({str(path)!r})
layers = list(board.GetEnabledLayers().CuStack())
if len(layers) not in (2, 4):
    raise ValueError("This preview supports two or four copper layers.")
poly = k.SHAPE_POLY_SET()
try:
    closed = board.GetBoardPolygonOutlines(poly)
except TypeError:
    closed = board.GetBoardPolygonOutlines(poly, False)  # KiCad 10 asks whether to infer a missing outline
if not closed or not poly.OutlineCount():
    raise ValueError("The board needs a closed Edge.Cuts outline.")
def xy(v):
    return [v.x, v.y]
def points(chain):
    return [xy(chain.CPoint(i)) for i in range(chain.PointCount())]
outlines = []
for i in range(poly.OutlineCount()):
    outlines.append(points(poly.Outline(i)))
    for j in range(poly.HoleCount(i)):
        outlines.append(points(poly.Hole(i, j)))
pads, parts = [], []
for f in board.GetFootprints():
    ref = f.GetReference()
    parts.append([ref, *xy(f.GetPosition()), f.GetOrientationDegrees(), f.GetLayer()])
    for p in f.Pads():
        ids = [int(l) for l in layers if p.IsOnLayer(l)]
        if not ids:
            continue
        lid = ids[0]
        shape = p.GetShape(lid)
        size = xy(p.GetSize(lid))
        radius = min(size)//2 if shape in (k.PAD_SHAPE_CIRCLE, k.PAD_SHAPE_OVAL) else (
            p.GetRoundRectCornerRadius(lid) if shape == k.PAD_SHAPE_ROUNDRECT else 0)
        pads.append([ref, p.GetNumber(), p.GetNetname(), *xy(p.ShapePos(lid)),
                     *size, p.GetOrientationDegrees(), radius, *xy(p.GetDrillSize()),
                     *xy(p.GetPosition()), ids, int(shape)])
names = sorted(set(n.GetNetname() for n in board.GetNetsByName().values() if n.GetNetname()))
locked = sorted(set(t.GetNetname() for t in board.GetTracks() if t.IsLocked()))
setup = board.GetDesignSettings()
mask = int(setup.m_SolderMaskExpansion) + int(setup.m_SolderMaskToCopperClearance)
owners = {{t.m_Uuid.AsString(): t.GetNetname() for t in board.GetTracks()}}
routable = sorted(owners)
for f in board.GetFootprints():
    for p in f.Pads():
        owners[p.m_Uuid.AsString()] = p.GetNetname()
def rings(shape):
    return [[points(shape.Outline(i))] + [points(shape.Hole(i, j)) for j in range(shape.HoleCount(i))]
            for i in range(shape.OutlineCount())]
zones, fills = [], []
for z in board.Zones():
    uid = z.m_Uuid.AsString()
    ids = [int(l) for l in z.GetLayerSet().Seq()]
    area = z.GetIsRuleArea()
    # KiCad 10 renamed the ban on pours.
    pour = getattr(z, "GetDoNotAllowCopperPour", None) or getattr(z, "GetDoNotAllowZoneFills", None)
    bans = [bool(f()) for f in (z.GetDoNotAllowTracks, z.GetDoNotAllowVias, z.GetDoNotAllowPads,
                                pour, z.GetDoNotAllowFootprints)] if area else []
    setup = [int(z.GetMinThickness()), int(z.GetPadConnection()), int(z.GetThermalReliefGap()),
             int(z.GetThermalReliefSpokeWidth()), int(z.GetFillMode()), int(z.GetIslandRemovalMode()),
             int(z.GetMinIslandArea()), bool(z.IsLocked())]
    zones.append([uid, z.GetZoneName(), z.GetNetname(), ids, bool(area), bans,
                  int(z.GetAssignedPriority()), setup, rings(z.Outline())])
    if not area:
        for l in ids:
            if l in layers:
                done = z.GetFilledPolysList(l)
                fills.append([uid, l, int(round(done.Area())), done.OutlineCount(), rings(done)])
print(json.dumps(dict(outlines=outlines, parts=sorted(parts), pads=sorted(pads), nets=names, locked=locked,
                      zones=sorted(zones), fills=sorted(fills), owners=owners, routable=routable, mask=mask)))
""")
    if not layout["zones"]:
        # Boards without zones keep the scene shape used by earlier revisions.
        del layout["zones"], layout["fills"]
    return {**layout, **copper}


@contextmanager
def project_kept(target):
    """KiCad 10 rewrites the project file whenever a script saves a board. Put ours back."""
    project = Path(target).with_suffix(".kicad_pro")
    data = project.read_bytes() if project.is_file() else None
    try:
        yield
    finally:
        if data is not None:
            project.write_bytes(data)


def refill(source, target, strip=False):
    """Recompute every copper pour, or clear the fills for the router."""
    with project_kept(target):
        eco._run_py_isolated(f"""
import json, pcbnew as k
board = k.LoadBoard({str(source)!r})
if {strip!r}:
    for z in board.Zones():
        z.UnFill()
elif not k.ZONE_FILLER(board).Fill(board.Zones()):
    raise ValueError("KiCad could not refill the zones.")
if not k.SaveBoard({str(target)!r}, board):
    raise ValueError("Could not save the refilled board.")
print(json.dumps(dict(saved=True)))
""")


def guard(source, target, nets, clearance):
    """Clear the pours for the router and stand locked copper in for their thermal spokes.

    The router cannot see a pour, so it may run a track through the spokes that tie a pad to
    it. Each spoke present in the current fill becomes a short track on the pour net. The
    router keeps clear of it and the stand-in never reaches the review board, because only
    copper on the editable nets is taken from the router's result.
    """
    with project_kept(target):
        return eco._run_py_isolated(f"""
import json, math, pcbnew as k
board = k.LoadBoard({str(source)!r})
layers = set(int(l) for l in board.GetEnabledLayers().CuStack())
stubs = []
for z in board.Zones():
    if z.GetIsRuleArea() or z.GetNetname() not in {sorted(nets)!r}:
        continue
    gap, drawn, body = z.GetThermalReliefGap(), z.GetThermalReliefSpokeWidth(), z.GetMinThickness()
    # A fill recedes further from a new track than the router's clearance. Widen to match.
    spoke = drawn + 2 * max(0, int(z.GetLocalClearance() or 0) - {int(clearance)!r})
    for layer in [int(l) for l in z.GetLayerSet().Seq() if int(l) in layers]:
        fill = z.GetFilledPolysList(layer)
        for f in board.GetFootprints():
            for pad in f.Pads():
                if pad.GetNetCode() != z.GetNetCode() or not pad.IsOnLayer(layer):
                    continue
                at, size = pad.GetPosition(), pad.GetSize(layer)
                turn = math.radians(pad.GetOrientationDegrees())
                for index, half in enumerate((size.x / 2, size.y / 2, size.x / 2, size.y / 2)):
                    angle = turn + index * math.pi / 2
                    dx, dy = math.cos(angle), -math.sin(angle)
                    reach = half + gap + body
                    # The whole stand-in, edges and rounded end included, must lie in today's fill.
                    # Copper of other nets then stays a legal distance from it.
                    far = reach + drawn / 2
                    inside = all(fill.Contains(k.VECTOR2I(int(at.x + dx * d - dy * side), int(at.y + dy * d + dx * side)))
                                 for d in (half + (far - half) * step / 12 for step in range(1, 13))
                                 for side in (-0.49 * drawn, 0, 0.49 * drawn))
                    if inside:
                        stubs.append((layer, z.GetNetCode(), at.x, at.y,
                                      int(at.x + dx * reach), int(at.y + dy * reach), spoke))
for z in board.Zones():
    z.UnFill()
for layer, net, x, y, u, v, width in stubs:
    t = k.PCB_TRACK(board)
    t.SetStart(k.VECTOR2I(x, y))
    t.SetEnd(k.VECTOR2I(u, v))
    t.SetWidth(width)
    t.SetLayer(layer)
    t.SetNetCode(net)
    board.Add(t)
if not k.SaveBoard({str(target)!r}, board):
    raise ValueError("Could not save the routing copy.")
print(json.dumps(dict(spokes=len(stubs))))
""")["spokes"]


GUIDE = "__guide__"
ESCAPE = 2.0   # mm of track allowed on an unwanted layer around each pad or remaining track end
MARGIN = 1.0   # mm kept free around a component to avoid
MOSTLY = .75   # share of the new track that must be on the wanted layers when longer pieces elsewhere are allowed


def guidance(guide, scene, names):
    """Check guidance against the board. Return it complete, or raise with the reason."""
    if not guide:
        return None
    known, order = {name: lid for lid, name in scene["cu_layers"]}, [name for _, name in scene["cu_layers"]]
    layers, avoid, areas = guide.get("layers") or [], guide.get("avoid") or [], guide.get("areas") or []
    margin, escape = guide.get("margin", MARGIN), guide.get("reach", ESCAPE)
    if isinstance(escape, bool) or not isinstance(escape, (int, float)) or not ESCAPE <= escape <= 20:
        raise ValueError("The routing guidance is not usable.")
    if (not isinstance(layers, list) or not isinstance(avoid, list) or not isinstance(areas, list)
            or isinstance(margin, bool) or not isinstance(margin, (int, float)) or not 0 <= margin <= 50):
        raise ValueError("The routing guidance is not usable.")
    for name in layers:
        if name not in known:
            raise ValueError(f"There is no copper layer named {name}. This board has {', '.join(order)}.")
    if set(layers) == set(order):
        layers = []
    boxes = []
    for ref in avoid:
        pads = [p for p in scene["pads"] if p[0] == ref]
        if not pads or sum(part[0] == ref for part in scene["parts"]) != 1:
            raise ValueError(f"There is no single component named {ref} to stay away from.")
        reach = [max(p[5], p[6]) / 2 + margin * NM for p in pads]
        boxes.append((ref, [int(min(p[3] - r for p, r in zip(pads, reach))), int(min(p[4] - r for p, r in zip(pads, reach))),
                            int(max(p[3] + r for p, r in zip(pads, reach))), int(max(p[4] + r for p, r in zip(pads, reach)))]))
    for area in areas:
        if not isinstance(area, list) or len(area) != 4 or not all(type(v) is int for v in area) or (
                area[2] <= area[0] or area[3] <= area[1]):
            raise ValueError("An area to avoid needs two corners.")
        boxes.append(("the marked area", area))
    for label, (x, y, u, v) in boxes:
        inside = sorted({p[2] for p in scene["pads"] if p[2] in names and x < p[3] < u and y < p[4] < v})
        if inside:
            raise ValueError(f"{', '.join(inside[:4])} has a pad inside {label}, so it cannot stay away from it.")
    if not layers and not boxes:
        return None
    return dict(layers=sorted(set(layers), key=order.index), avoid=list(avoid), margin=margin, areas=[list(a) for a in areas],
                boxes=[box for _, box in boxes], **({"reach": escape} if layers and escape > ESCAPE else {}))


def guide_areas(source, guide, names, rip):
    """The areas new copper must stay out of, as [layers, outline points, forbid vias].

    They are fixed once, from the board before routing. On an unwanted layer short pieces stay
    possible around the pads of the edited nets and the ends of the track that remains.
    ``rip`` lists the removed items, or None when the nets are cleared completely.
    """
    return eco._run_py_isolated(f"""
import json, pcbnew as k
board = k.LoadBoard({str(source)!r})
names, use, boxes, rip = set({sorted(names)!r}), {guide["layers"]!r}, {guide["boxes"]!r}, {rip!r}
copper = [int(l) for l in board.GetEnabledLayers().CuStack()]
areas = [[copper, [[x, y], [u, y], [u, v], [x, v]], True] for x, y, u, v in boxes]
if use:
    edge = board.GetBoardEdgesBoundingBox(); grow = 1000000
    left, top, right, bottom = edge.GetLeft() - grow, edge.GetTop() - grow, edge.GetRight() + grow, edge.GetBottom() + grow
    for layer in copper:
        if board.GetLayerName(layer) in use:
            continue
        poly = k.SHAPE_POLY_SET(); poly.NewOutline()
        for x, y in ((left, top), (right, top), (right, bottom), (left, bottom)):
            poly.Append(int(x), int(y))
        spots = []
        for f in board.GetFootprints():
            for p in f.Pads():
                if p.GetNetname() in names and p.IsOnLayer(layer):
                    size, at = p.GetSize(layer), p.ShapePos(layer)
                    spots.append((at.x, at.y, max(size.x, size.y) // 2))
        for t in board.GetTracks():
            if (rip is not None and t.GetNetname() in names and not isinstance(t, k.PCB_VIA)
                    and t.GetLayer() == layer and t.m_Uuid.AsString() not in rip):
                spots += [(e.x, e.y, 0) for e in (t.GetStart(), t.GetEnd())]
        for x, y, half in spots:
            r = half + int({guide.get("reach", ESCAPE)!r} * 1e6)
            hole = k.SHAPE_POLY_SET(); hole.NewOutline()
            for dx, dy in ((1, .414), (.414, 1), (-.414, 1), (-1, .414), (-1, -.414), (-.414, -1), (.414, -1), (1, -.414)):
                hole.Append(int(x + dx * r), int(y + dy * r))
            poly.BooleanSubtract(hole)
        poly.Fracture()
        for i in range(poly.OutlineCount()):
            ring = poly.Outline(i)
            areas.append([[layer], [[ring.CPoint(n).x, ring.CPoint(n).y] for n in range(ring.PointCount())], False])
print(json.dumps(areas))
""")


def add_guide(source, target, areas, only=None):
    """Write the areas onto a private copy as KiCad rule areas. The user's board never gets them.

    With ``only`` the copy holds no other track than that, for checking new copper by itself.
    """
    data = Path(target).with_suffix(".guide.json")
    data.write_text(json.dumps(dict(areas=areas, only=only)))
    with project_kept(target):
        eco._run_py_isolated(f"""
import json, pcbnew as k
board = k.LoadBoard({str(source)!r})
with open({str(data)!r}) as stream:
    task = json.load(stream)
held = []
if task["only"]:
    held = list(board.GetTracks())
    for t in held:
        board.Remove(t)
    nets = {{n.GetNetname(): n for n in board.GetNetsByName().values()}}
    for net, layer, width, x, y, u, v in task["only"]["tracks"]:
        t = k.PCB_TRACK(board)
        t.SetStart(k.VECTOR2I(x, y)); t.SetEnd(k.VECTOR2I(u, v)); t.SetWidth(width); t.SetLayer(layer); t.SetNet(nets[net])
        board.Add(t)
    for net, x, y, width, drill, top, bottom in task["only"]["vias"]:
        t = k.PCB_VIA(board)
        t.SetPosition(k.VECTOR2I(x, y)); t.SetWidth(width); t.SetDrill(drill); t.SetLayerPair(top, bottom); t.SetNet(nets[net])
        board.Add(t)
for layers, points, vias in task["areas"]:
    zone = k.ZONE(board)
    zone.SetIsRuleArea(True)
    zone.SetZoneName({GUIDE!r})
    zone.SetDoNotAllowTracks(True); zone.SetDoNotAllowVias(vias)
    for setter in ("SetDoNotAllowPads", "SetDoNotAllowFootprints", "SetDoNotAllowCopperPour", "SetDoNotAllowZoneFills"):
        if hasattr(zone, setter):
            getattr(zone, setter)(False)
    wanted = k.LSET()
    for l in layers:
        wanted.AddLayer(l)
    zone.SetLayerSet(wanted)
    zone.Outline().NewOutline()
    for x, y in points:
        zone.Outline().Append(x, y)
    board.Add(zone)
if not k.SaveBoard({str(target)!r}, board):
    raise ValueError("Could not save the guided copy.")
print(json.dumps(True))
""")


def strays(source, areas, added):
    """How many new tracks and vias KiCad finds inside an area the guidance rules out."""
    copy = Path(source).with_name("guided.kicad_pcb")
    copy.with_suffix(".kicad_pro").write_bytes(Path(source).with_suffix(".kicad_pro").read_bytes())
    add_guide(source, copy, areas, added)
    return sum(1 for v in native.run(copy)["violations"] if v["type"] == "items_not_allowed"
               and any(item["description"].startswith(("Track", "Via")) for item in v["items"]))


def pour_gaps(source, names, rip):
    """Pads and track ends on poured nets that the pours miss, once the items in the way are gone.

    KiCad refills a private copy and lists what is open. Of each open pair, the end that touches no
    pour needs a track. Returned as [net, x, y] in nanometers.
    """
    path = Path(source).with_name("gaps.kicad_pcb")
    path.with_suffix(".kicad_pro").write_bytes(Path(source).with_suffix(".kicad_pro").read_bytes())
    with project_kept(path):
        eco._run_py_isolated(f"""
import json, pcbnew as k
board = k.LoadBoard({str(source)!r})
held = [t for t in board.GetTracks() if t.m_Uuid.AsString() in set({sorted(rip or [])!r})]
for t in held:
    board.Remove(t)
if not k.ZONE_FILLER(board).Fill(board.Zones()) or not k.SaveBoard({str(path)!r}, board):
    raise ValueError("KiCad could not refill the zones.")
print(json.dumps(True))
""")
    found = [[item["uuid"] for item in row["items"]] for row in native.run(path)["unconnected_items"]]
    if not found:
        return []
    return eco._run_py_isolated(f"""
import json, pcbnew as k
board = k.LoadBoard({str(path)!r})
board.BuildConnectivity()
links, names = board.GetConnectivity(), set({sorted(names)!r})
things = {{t.m_Uuid.AsString(): t for t in board.GetTracks()}}
for f in board.GetFootprints():
    for p in f.Pads():
        things[p.m_Uuid.AsString()] = p
gaps = []
for pair in {found!r}:
    ends = [things[u] for u in pair if u in things]
    alone = [t for t in ends if not any(x.GetClass() == "ZONE" for x in links.GetConnectedItems(t))]
    for t in alone or ends[:1]:
        at = t.GetPosition()
        if t.GetNetname() in names and [t.GetNetname(), at.x, at.y] not in gaps:
            gaps.append([t.GetNetname(), at.x, at.y])
print(json.dumps(gaps))
""")


def straighten(source, target):
    """Write a private copy with every curved track as short straight pieces. Return the pieces by identifier."""
    with project_kept(target):
        return eco._run_py_isolated(eco.CHORDS + f"""
import json, pcbnew as k
board = k.LoadBoard({str(source)!r})
held, pieces = [t for t in board.GetTracks() if t.GetClass() == "PCB_ARC"], {{}}
for arc in held:
    way = chords(*bend(arc))
    made = pieces[arc.m_Uuid.AsString()] = []
    for (x, y), (u, v) in zip(way, way[1:]):
        t = k.PCB_TRACK(board)
        t.SetStart(k.VECTOR2I(x, y)); t.SetEnd(k.VECTOR2I(u, v)); t.SetWidth(arc.GetWidth()); t.SetLayer(arc.GetLayer()); t.SetNet(arc.GetNet())
        t.SetLocked(arc.IsLocked())
        board.Add(t)
        made.append(t.m_Uuid.AsString())
    board.Remove(arc)
if not k.SaveBoard({str(target)!r}, board):
    raise ValueError("Could not save the routing copy.")
print(json.dumps(pieces))
""")


def inspect(path):
    """Snapshot one board file with its sibling project and optional rule file."""
    scene = snapshot(path)
    owners, routable = scene.pop("owners"), set(scene.pop("routable"))
    scene["drc"] = evaluate(path, path.with_suffix(".kicad_pro"))
    found = scene["native"] = native.check(path)
    # Opens and shorts must be repaired, so their nets are required. Other violations on
    # tracks and vias are offered for repair and may be left as they are.
    found["nets"] = sorted({owners[u] for u in found.pop("electrical") if owners.get(u)})
    found["suggested"] = sorted({owners[u] for u in found.pop("other") if u in routable and owners.get(u)}
                                - set(found["nets"]))
    found["loose_nets"] = sorted({owners[u] for u in found["loose"] if owners.get(u)})
    # A short between pads alone, as in a solder jumper or a printed antenna, is beyond any router.
    found["pad_shorts"] = sum(1 for key in found["keys"] if key[0] in native.ELECTRICAL
                              and all(uid in owners and uid not in routable for uid in key[1:]))
    # For each violation, the nets whose tracks or vias take part in it.
    found["key_nets"] = [sorted({owners[u] for u in key[1:] if u in routable and owners.get(u)}) for key in found["keys"]]
    return scene


def stage(folder, stem, pcb, pro, dru=None):
    path = Path(folder) / (stem + ".kicad_pcb")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pcb)
    path.with_suffix(".kicad_pro").write_bytes(pro)
    if dru is not None:
        path.with_suffix(".kicad_dru").write_bytes(dru)
    return path


def native_check(pcb, pro, dru=None):
    """Native result for stored bytes. Used for revisions saved before native checks existed."""
    with tempfile.TemporaryDirectory() as d:
        path = stage(d, "board", pcb, pro, dru)
        if b"(zone" in pcb:
            refill(path, path)
        result = native.check(path)
        del result["electrical"], result["other"]
        return result


def evaluate(path, project):
    path = eco.for_engine(path)
    return eco._run_py_isolated(f"""
import json
from eval.metrics import evaluate_one
r = evaluate_one({str(path)!r}, {str(project)!r}, reward_config_name="pcbworld_reward", check_angle=45)
print(json.dumps(dict(errors=int(r['drv_errors_and_promoted_count']), connectivity=float(r['routability']))))
""")


def tracks(rows):
    """Key by infinite line, width, layer and net. Split coincident spans at all endpoints."""
    for name, layer, _, w, x, y, u, v in rows:
        (x, y), (u, v) = sorted(((x, y), (u, v)))
        g = gcd(u-x, v-y)
        if not g:
            # A zero-length segment has no span to compare. Protected nets still match it exactly.
            continue
        dx, dy = (u-x)//g, (v-y)//g
        yield (name, layer, w, dx, dy, dy*x-dx*y), (x, y), (u, v)


def same_ring(a, b, slack=10_000):
    """Same corners in the same sequence, from any start and in either direction.

    Hand-drawn outlines have corners whose lines miss each other by a micrometer or two.
    KiCad picks one of the two ends, and not always the same one, whenever it loads a board.
    """
    near = lambda p, q: abs(p[0] - q[0]) <= slack and abs(p[1] - q[1]) <= slack
    return len(a) == len(b) and (not a or any(
        near(a[0], way[i]) and all(near(p, way[(i + k) % len(way)]) for k, p in enumerate(a))
        for way in (b, b[::-1]) for i in range(len(way))))


def same_outline(a, b):
    left = list(b)
    for ring in a:
        match = next((other for other in left if same_ring(ring, other)), None)
        if match is None:
            return False
        left.remove(match)
    return not left


SIDE = 600_000        # nm between the edges of two tracks that still count as running side by side
SKEW, APART = 0.5, .1  # mm of extra length difference and lost share of shared run that count as damage


def pairs(nets):
    """Differential pairs by KiCad's naming, such as USB_D+ and USB_D-, or CLK_P and CLK_N."""
    have = set(nets)
    return sorted((n, n[:-1] + other) for n in have for end, other in (("+", "-"), ("P", "N"), ("p", "n"))
                  if n.endswith(end) and n[:-1] + other in have and (end == "+" or len(n) > 2 and n[-2] in "_-./D0123456789"))


def pair_state(scene, one, two):
    """Length of both nets, vias on both, and the share of the shorter one that runs beside the other."""
    rows = [[t for t in scene["tracks"] if t[0] == net] for net in (one, two)]
    length = [sum(dist(t[4:6], t[6:8]) for t in side) / NM for side in rows]
    first, second = rows if length[0] <= length[1] else rows[::-1]
    total = beside = 0
    for _, layer, _, width, x, y, u, v in first:
        steps = max(1, int(dist((x, y), (u, v)) / 200_000))
        for i in range(steps):
            f = (i + .5) / steps
            px, py = x + f * (u - x), y + f * (v - y)
            total += 1
            for _, other, _, wide, a, b, c, d in second:
                span = (c - a) ** 2 + (d - b) ** 2
                g = max(0, min(1, ((px - a) * (c - a) + (py - b) * (d - b)) / span)) if other == layer and span else 0
                if other == layer and dist((px, py), (a + g * (c - a), b + g * (d - b))) <= SIDE + (width + wide) / 2:
                    beside += 1
                    break
    return dict(length=[round(v, 3) for v in length], vias=[sum(v[0] == net for v in scene["vias"]) for net in (one, two)],
                beside=round(beside / total, 3) if total else 0)


def pair_changes(before, after, changed):
    """What a repair did to each differential pair it touched. KiCad's standard check does not look at this."""
    out = []
    for one, two in pairs(before["nets"]):
        if not {one, two} & set(changed):
            continue
        a, b = pair_state(before, one, two), pair_state(after, one, two)
        skew = [round(abs(s["length"][0] - s["length"][1]), 3) for s in (a, b)]
        ran = min(a["length"]) > 0 and a["beside"] >= .5
        out.append(dict(nets=[one, two], skew=skew, beside=[a["beside"], b["beside"]], vias=[a["vias"], b["vias"]],
                        damaged=ran and (skew[1] - skew[0] > SKEW or a["beside"] - b["beside"] > APART
                                         or abs(b["vias"][0] - b["vias"][1]) > abs(a["vias"][0] - a["vias"][1]))))
    return out


def compare(a, b, allowed):
    for field in ("cu_layers", "parts", "pads", "nets", "locked", "outlines"):
        if a[field] != b[field] and not (field == "outlines" and same_outline(a[field], b[field])):
            raise ValueError(f"Candidate changed {field}. Original preserved.")
    if a.get("zones", []) != b.get("zones", []):
        raise ValueError("Candidate changed a zone or keepout definition. Original preserved.")
    # Preserve multiplicity and exact segmentation on every non-editable net.
    protected = {t[0] for x in (a, b) for k in ("tracks", "vias") for t in x[k]} - set(allowed)
    if eco._copper_signature(a, protected) != eco._copper_signature(b, protected):
        raise ValueError("A protected net changed. Original preserved.")
    bends = [sorted(t for t in x.get("arcs", []) if t[0] in protected) for x in (a, b)]
    if bends[0] != bends[1]:
        raise ValueError("A curved track on a protected net changed. Original preserved.")
    events = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for side, scene in enumerate((a, b)):
        for key, start, end in tracks(scene["tracks"]):
            events[key][start][side] += 1
            events[key][end][side] -= 1
    # Each display primitive carries net, layer, width and coordinates or via dimensions.
    groups = {kind: {"tracks": [], "vias": []} for kind in ("same", "removed", "added")}
    for (net, layer, width, *_), pts in events.items():
        old, new = 0, 0
        ordered = sorted(pts)
        for start, end in zip(ordered, ordered[1:]):
            old += pts[start][0]
            new += pts[start][1]
            for kind, count in (("same", min(old, new)), ("removed", old-new), ("added", new-old)):
                if count > 0:
                    groups[kind]["tracks"].extend([[net, layer, width, *start, *end]] * count)
    old, new = [Counter(map(tuple, x["vias"])) for x in (a, b)]
    for kind, counter in zip(groups, (old & new, old-new, new-old)):
        groups[kind]["vias"] = [list(row) for row in counter.elements()]
    changes = {}
    for side in ("removed", "added"):
        for kind, rows in groups[side].items():
            for row in rows:
                item = changes.setdefault(row[0], {"added": 0, "removed": 0, "vias": 0})
                if kind == "tracks":
                    item[side] += dist(row[3:5], row[5:7])/NM
                else:
                    item["vias"] += 1 if side == "added" else -1
    if set(changes) - set(allowed):
        raise ValueError("Unexpected change outside selected nets.")
    result = dict(geometry=groups, changes=changes, protected=sorted(protected))
    if "zones" in a:
        # Pours are refilled around the new copper. Report the effect on every fill.
        labels = {z[0]: (z[1] or "Unnamed zone", z[2]) for z in a["zones"]}
        old, new = [{(f[0], f[1]): f[2:4] for f in x["fills"]} for x in (a, b)]
        if set(old) != set(new):
            raise ValueError("Candidate changed the filled zone layers. Original preserved.")
        result["zones"] = [dict(name=labels[uid][0], net=labels[uid][1], layer=layer,
                                before=old[uid, layer][0] / NM**2, after=new[uid, layer][0] / NM**2,
                                islands=[old[uid, layer][1], new[uid, layer][1]])
                           for uid, layer in sorted(old)]
        result["keepouts"] = sum(1 for z in a["zones"] if z[4])
    return result


def prepare(pcb, pro, dru=None):
    with tempfile.TemporaryDirectory() as d:
        path = stage(d, "board", pcb, pro, dru)
        project = path.with_suffix(".kicad_pro")
        if b"(zone" in pcb:
            # Stored fills can be stale. Check the board the way KiCad would after a refill.
            refill(path, path)
        scene = inspect(path)
        scene["open_nets"] = []
        if scene["drc"]["connectivity"] < 1:
            path = eco.for_engine(path)
            scene["open_nets"] = eco._run_py_isolated(f"""
import json
from pcb_world.engine.kicad_engine import KiCadEngine
e = KiCadEngine.for_board_file({str(path)!r}, project_path={str(project)!r})
e.build_connectivity()
names = e.get_net_names()
print(json.dumps(sorted(names[k] for k, n in e.get_pad_groups().items() if n > 1 and k in names)))
""")
        return scene


class Rejected(ValueError):
    """KiCad or the router's evaluator refused the finished board. ``kinds`` counts what was new."""

    def __init__(self, kinds):
        super().__init__("KiCad checks failed. The working board has not changed.")
        self.kinds = kinds


def objections(before, after):
    """Count what a finished board adds to its input, by kind."""
    found, known = after["native"], (before.get("native") or {})
    new = Counter(map(tuple, found["keys"])) - Counter(map(tuple, known.get("keys", [])))
    kinds = Counter(key[0] for key in new.elements())
    if found["unconnected"]:
        kinds["unconnected_items"] = found["unconnected"]
    if found.get("shorts"):
        kinds["shorts_remaining"] = found["shorts"]
    extra = after["drc"]["errors"] - before["drc"]["errors"]
    if extra > 0 or after["drc"]["connectivity"] != 1:
        kinds["router_evaluator"] = max(extra, 1)
    return dict(kinds)


def difference(before, after):
    """Tracks and vias to remove, by identifier, and to add, to turn one board file into the other."""
    sides, curves = [], []
    for data in (before, after):
        root = board_v9.parse(data.decode())
        table = {n[1]: n[2] for n in root[1:] if isinstance(n, list) and n[0] == "net" and len(n) == 3}
        items = {}
        for node in root[1:]:
            if isinstance(node, list) and node[0] in ("segment", "arc", "via"):
                get = lambda name: (board_v9.child(node, name) or [None])[1:]
                net = get("net")[0]
                text = table.get(net, net if net.startswith('"') else f'"{net}"')
                nm = lambda values: [round(float(v) * NM) for v in values[:2]]
                uid = get("uuid")[0].strip('"')
                name = json.loads(text)
                if node[0] == "arc" and data is after:
                    curves.append(uid)
                items[uid] = (dict(net=name, layer=get("layer")[0].strip('"'), width=nm(get("width"))[0],
                                   start=nm(get("start")), end=nm(get("end"))) if node[0] != "via" else
                              dict(net=name, at=nm(get("at")), size=nm(get("size"))[0], drill=nm(get("drill"))[0]))
        sides.append(items)
    old, new = sides
    if any(uid not in old or new[uid] != old[uid] for uid in curves):
        raise ValueError("A repair cannot add a curved track.")
    added = [new[uid] for uid in new if uid not in old or new[uid] != old[uid]]
    return dict(remove=[uid for uid in old if uid not in new or new[uid] != old[uid]],
                tracks=[item for item in added if "start" in item], vias=[item for item in added if "at" in item])


def verified(scene, audit, before=None, names=()):
    flags = ("clean_pass_ep", "import_ses_ok", "native_0nm_lock_preservation",
             "ses_0p1um_lock_preservation")
    return all(audit.get(key) is True for key in flags) and acceptable(before, scene, names)


def acceptable(before, after, names=()):
    """A repair may carry over violations the input already had on the same items. Nothing else.

    New copper has new identifiers, so any violation touching it is new by construction.
    Open connections and shorts are never carried over, and neither is a violation on a
    track or via of a net named in ``names``, the nets the reviewer asked to have repaired.
    With a clean input this is the same test as clean().
    """
    found = after.get("native") or {}
    if found.get("unconnected") != 0 or after["drc"]["connectivity"] != 1:
        return False
    # KiCad only warns about a loose track end. On a net the repair was allowed to edit it is unfinished work.
    if set(found.get("loose_nets", [])) & set(names):
        return False
    if clean(after):
        return True
    known = (before or {}).get("native") or {}
    if "keys" not in known or "keys" not in found or found.get("shorts") != 0:
        return False
    if after["drc"]["errors"] > before["drc"]["errors"]:
        return False
    if any(set(nets) & set(names) for nets in found.get("key_nets", [[None]] if names else [])):
        return False
    return not Counter(map(tuple, found["keys"])) - Counter(map(tuple, known["keys"]))


def clean(scene):
    """Both evaluators must agree. A scene without a native result is never clean."""
    result = scene.get("native") or {}
    return scene["drc"] == CLEAN and result.get("errors") == 0 and result.get("unconnected") == 0


def repair(pcb, pro, before, names, goal="balanced", dru=None, spokes=False, mask=False, keep=False, guide=None, poured=False):
    if not names or not set(names) <= set(before["nets"]) - set(before["locked"]):
        raise ValueError("Choose editable nets present on this board.")
    # Keep mode removes only the items that take part in a violation and reconnects the rest.
    rip = None
    if keep:
        if "keys" not in (before.get("native") or {}):
            raise ValueError("This board has no item records. Reroute the whole net.")
        rip = sorted({uid for key in before["native"]["keys"] for uid in key[1:]})
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src, dst = stage(root, "source", pcb, pro, dru), root/"proposal.kicad_pcb"
        zoned = bool(before.get("zones"))
        # The router gets cleared pours and a project carrying the clearances it can honor.
        work, passed, guarded = src, None, 0
        # Pads joined only by a pour look open once the fill is cleared. The router leaves those
        # nets alone and KiCad judges them after the refill.
        pours = sorted({z[2] for z in before.get("zones", []) if not z[4] and z[2]} - (set() if poured else set(names)))
        hinted = pro
        opening = before.get("mask", 0) / NM if mask else 0
        guide = guidance(guide, before, names)
        areas = guide_areas(src, guide, names, rip) if guide else None
        curved, routed_rip = bool(before.get("arcs")), rip
        if zoned or dru is not None or opening or guide or curved:
            hinted, passed = hints.project(pro, dru.decode()) if dru is not None else (pro, None)
            if opening:
                # A track inside a pad's solder mask opening would be exposed next to that pad.
                # Keep the router one micrometer beyond the opening.
                hinted = hints.widen(hinted, opening + 0.001)
            work = stage(root, "solve", pcb, hinted)
            if zoned and spokes and pours:
                classes = json.loads(hinted).get("net_settings", {}).get("classes", [])
                guarded = guard(src, work, pours, min((c.get("clearance", 0) for c in classes), default=0) * NM)
            elif zoned:
                refill(src, work, strip=True)
            if curved:
                pieces = straighten(work, work)
                if rip is not None:
                    routed_rip = sorted({p for uid in rip for p in pieces.get(uid, [uid])})
            if guide:
                add_guide(work, work, areas)
        gaps = pour_gaps(src, set(names) & set(pours), rip) if poured else []
        # Copper that stays may lie inside an area. The audit counts it, the final check does not.
        allowed = before["drc"]["errors"]
        if guide or curved:
            allowed = max(allowed, evaluate(work, work.with_suffix(".kicad_pro"))["errors"])
        result = eco.run_specctra_eco(
            work, root/"proposal.ses", project_path=work.with_suffix(".kicad_pro"), out_pcb_path=dst,
            engine="pns", lock_existing=True, eco_rip_nets=names,
            enable_highspeed=False, verify_roundtrip=True, time_budget_s=45, routing_goal=goal,
            inherit_violations=True, allowed_errors=allowed, eval_project_path=src.with_suffix(".kicad_pro"),
            **({"pour_nets": pours} if pours else {}), **({"pour_gaps": gaps} if gaps else {}), eco_rip_items=routed_rip,
        )
        # PNS sets temporary item locks. Transplant only the permitted copper
        # onto the original, then verify the actual board the user will export.
        proposal = eco._extract_board_copper_isolated(dst)
        final = stage(root, "review", b"", pro, dru)
        transfer = root / "copper.json"
        editable = set(names)
        transfer.write_text(json.dumps({
            key: [row for row in proposal[key] if row[0] in editable]
            for key in ("tracks", "vias")
        }))
        with project_kept(final):
            eco._run_py_isolated(eco.CHORDS + f"""
import collections, json, pcbnew as k
with open({str(transfer)!r}) as stream:
    selected = json.load(stream)
original = k.LoadBoard({str(src)!r})

allowed = set({names!r})
nets = {{n.GetNetname(): n for n in original.GetNetsByName().values()}}
# Keep the removed items referenced until exit. Freeing them early corrupts
# memory on boards with zones.
held = [t for t in original.GetTracks() if t.GetNetname() in allowed]
if any(t.IsLocked() for t in held):
    raise ValueError("Cannot change locked copper.")
# Items the router left alone stay as they are, with their identifiers.
wanted = collections.Counter()
for net, layer, _, width, x, y, u, v in selected["tracks"]:
    wanted[(net, layer, width, *sorted(((x, y), (u, v))))] += 1
for net, x, y, width, drill, top, bottom in selected["vias"]:
    wanted[(net, x, y, width, drill, top, bottom)] += 1
present = collections.Counter()
for t in held:
    if t.GetClass() == "PCB_ARC":
        # A curve stays when the router kept all of its pieces. Otherwise the kept pieces become tracks.
        way = chords(*bend(t))
        parts = collections.Counter((t.GetNetname(), int(t.GetLayer()), t.GetWidth(), *sorted(((x, y), (u, v)))) for (x, y), (u, v) in zip(way, way[1:]))
        if all(present[key] + n <= wanted[key] for key, n in parts.items()):
            present.update(parts)
        else:
            original.Remove(t)
        continue
    if isinstance(t, k.PCB_VIA):
        at = t.GetPosition()
        key = (t.GetNetname(), at.x, at.y, t.GetWidth(k.F_Cu), t.GetDrill(), int(t.TopLayer()), int(t.BottomLayer()))
    else:
        a, b = t.GetStart(), t.GetEnd()
        key = (t.GetNetname(), int(t.GetLayer()), t.GetWidth(), *sorted(((a.x, a.y), (b.x, b.y))))
    if present[key] < wanted[key]:
        present[key] += 1
    else:
        original.Remove(t)
def is_new(key):
    if present[key] > 0:
        present[key] -= 1
        return False
    return True
for net, layer, _, width, x, y, u, v in selected["tracks"]:
    if net in allowed and is_new((net, layer, width, *sorted(((x, y), (u, v))))):
        t = k.PCB_TRACK(original)
        t.SetStart(k.VECTOR2I(x, y))
        t.SetEnd(k.VECTOR2I(u, v))
        t.SetWidth(width)
        t.SetLayer(layer)
        t.SetNet(nets[net])
        original.Add(t)
for net, x, y, width, drill, top, bottom in selected["vias"]:
    if net in allowed and is_new((net, x, y, width, drill, top, bottom)):
        t = k.PCB_VIA(original)
        t.SetPosition(k.VECTOR2I(x, y))
        t.SetWidth(width)
        t.SetDrill(drill)
        t.SetLayerPair(top, bottom)
        t.SetNet(nets[net])
        original.Add(t)
if {zoned!r} and not k.ZONE_FILLER(original).Fill(original.Zones()):
    raise ValueError("KiCad could not refill the zones.")
if not k.SaveBoard({str(final)!r}, original):
    raise ValueError("Could not save the review board.")
print(json.dumps(dict(saved=True)))
""")
        dst = final
        after = inspect(dst)
        if eco._copper_signature(proposal, set(names)) != eco._copper_signature(after, set(names)):
            raise ValueError("Exported geometry differs from the checked session.")
        audit = result["roundtrip_audit"]
        if not verified(after, audit, before, names):
            loose = len(set(after["native"].get("loose_nets", [])) & set(names))
            raise Rejected({**objections(before, after), **({"loose_ends": loose} if loose else {})}
                           or {"left_on_selected_nets": 1})
        comparison = compare(before, after, names)
        if not comparison["changes"]:
            raise ValueError("The solver reproduced the existing copper. Try a different selection.")
        if guide:
            found = strays(src, areas, comparison["geometry"]["added"])
            if found:
                raise Rejected({"against_guidance": found})
            if "reach" in guide:
                # Longer pieces on another layer were allowed. Measure how much of the new track is where it was wanted.
                ids, total, there = {lid for lid, name in before["cu_layers"] if name in guide["layers"]}, 0, 0
                for t in comparison["geometry"]["added"]["tracks"]:
                    span = dist(t[3:5], t[5:7])
                    total, there = total + span, there + span * (t[1] in ids)
                share = there / total if total else 0
                if share < MOSTLY:
                    raise Rejected({"against_guidance": 1})
                guide = dict(guide, share=round(share, 3))
        report = {**comparison, "selected": names, "audit": audit, "seconds": result["total_elapsed_s"]}
        touched = pair_changes(before, after, comparison["changes"])
        if touched:
            report["pairs"] = touched
        if after["native"]["errors"]:
            report["carried"] = after["native"]["errors"]
        if passed:
            report["rules"] = passed
        if keep:
            report["kept"] = True
        if poured:
            report["poured"] = True
        if guide:
            report["guide_areas"], report["guided"] = areas, guide
        if guarded:
            report["spokes"] = guarded
        if opening:
            report["mask_opening"] = opening
        return dst.read_bytes(), after, report


def demo_gap(source):
    """Simulate an open clock connection without saving to the source project."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "demo.kicad_pcb"
        eco._run_py_isolated(f"""
import json, pcbnew as k
b = k.LoadBoard({str(source)!r})
held = [t for t in b.GetTracks() if t.GetNetname() == "/TCK"]
for t in held:
    if t.IsLocked():
        raise ValueError("Demo needs an editable /TCK net.")
    b.Remove(t)
removed = len(held)
if not removed or not k.SaveBoard({str(path)!r}, b):
    raise ValueError("Could not generate a test gap on the sample.")
print(json.dumps(dict(removed=removed)))
""")
        return path.read_bytes()


def move_part(pcb, pro, part, shift, dru=None):
    """Return the board with one uniquely named component shifted by (dx, dy) mm and pours refilled."""
    with tempfile.TemporaryDirectory() as d:
        path = stage(d, "move", pcb, pro, dru)
        with project_kept(path):
            eco._run_py_isolated(f"""
import json, pcbnew as k
b = k.LoadBoard({str(path)!r})
moved = [f for f in b.GetFootprints() if f.GetReference() == {part!r}]
if len(moved) != 1 or moved[0].IsLocked():
    raise ValueError("Choose one unlocked component.")
moved[0].Move(k.VECTOR2I(int({float(shift[0])!r} * 1e6), int({float(shift[1])!r} * 1e6)))
if b.GetAreaCount() and not k.ZONE_FILLER(b).Fill(b.Zones()):
    raise ValueError("KiCad could not refill the zones.")
if not k.SaveBoard({str(path)!r}, b):
    raise ValueError("Could not save the moved board.")
print(json.dumps(dict(saved=True)))
""")
        return path.read_bytes()


ECO_RULES = b"""(version 1)
# The photodiode sense line is high impedance. Keep other copper further away.
(rule "photo sense clearance"
  (condition "A.NetName == '/PHOTO'")
  (constraint clearance (min 0.3mm)))
"""


def demo_eco(source, part="D1", shift=(2.0, 0.0)):
    """Build an engineering change on a copy. Add a ground pour and move one component."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "demo.kicad_pcb"
        eco._run_py_isolated(f"""
import json, pcbnew as k
b = k.LoadBoard({str(source)!r})
box = b.GetBoardEdgesBoundingBox()
zone = k.ZONE(b)
zone.SetLayer(k.B_Cu)
zone.SetNet(b.GetNetsByName()["GND"])
zone.SetZoneName("Ground pour")
outline = zone.Outline()
outline.NewOutline()
for x, y in ((box.GetLeft(), box.GetTop()), (box.GetRight(), box.GetTop()),
             (box.GetRight(), box.GetBottom()), (box.GetLeft(), box.GetBottom())):
    outline.Append(x, y)
zone.SetLocalClearance(254000)
zone.SetMinThickness(200000)
b.Add(zone)
moved = [f for f in b.GetFootprints() if f.GetReference() == {part!r}]
if len(moved) != 1:
    raise ValueError("Demo component not found.")
moved[0].Move(k.VECTOR2I(int({shift[0]!r} * 1e6), int({shift[1]!r} * 1e6)))
if not k.ZONE_FILLER(b).Fill(b.Zones()) or not k.SaveBoard({str(path)!r}, b):
    raise ValueError("Could not build the engineering change sample.")
print(json.dumps(dict(saved=True)))
""")
        return path.read_bytes(), ECO_RULES
