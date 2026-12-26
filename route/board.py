"""Read KiCad geometry and compare straight tracks and through vias in integer nanometers."""
from collections import Counter, defaultdict
from math import dist, gcd
import json
from pathlib import Path
import tempfile
import specctra_eco as eco

NM = 1_000_000


def snapshot(path):
    copper = eco._extract_board_copper_isolated(path)
    # SWIG and the evaluator use different KiCad runtimes. Keep them isolated.
    layout = eco._run_py_isolated(f"""
import pcbnew as k, json
board = k.LoadBoard({str(path)!r})
if board.GetAreaCount():
    raise ValueError("Zones and keepouts require separate review. Use a board without zones for this preview.")
layers = list(board.GetEnabledLayers().CuStack())
if len(layers) not in (2, 4):
    raise ValueError("This preview supports two or four copper layers.")
poly = k.SHAPE_POLY_SET()
if not board.GetBoardPolygonOutlines(poly) or not poly.OutlineCount():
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
print(json.dumps(dict(outlines=outlines, parts=sorted(parts), pads=sorted(pads), nets=names, locked=locked)))
""")
    return {**layout, **copper}


def evaluate(path, project):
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
            raise ValueError("Remove zero-length segments before repair.")
        dx, dy = (u-x)//g, (v-y)//g
        yield (name, layer, w, dx, dy, dy*x-dx*y), (x, y), (u, v)


def compare(a, b, allowed):
    for field in ("cu_layers", "parts", "pads", "nets", "locked", "outlines"):
        if a[field] != b[field]:
            raise ValueError(f"Candidate changed {field}. Original preserved.")
    # Preserve multiplicity and exact segmentation on every non-editable net.
    protected = {t[0] for x in (a, b) for k in ("tracks", "vias") for t in x[k]} - set(allowed)
    if eco._copper_signature(a, protected) != eco._copper_signature(b, protected):
        raise ValueError("A protected net changed. Original preserved.")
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
    return dict(geometry=groups, changes=changes, protected=sorted(protected))


def prepare(pcb, pro):
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "board.kicad_pcb"
        path.write_bytes(pcb)
        project = path.with_suffix(".kicad_pro")
        project.write_bytes(pro)
        scene = snapshot(path)
        scene["drc"] = evaluate(path, project)
        scene["open_nets"] = []
        if scene["drc"]["connectivity"] < 1:
            scene["open_nets"] = eco._run_py_isolated(f"""
import json
from pcb_world.engine.kicad_engine import KiCadEngine
e = KiCadEngine.for_board_file({str(path)!r}, project_path={str(project)!r})
e.build_connectivity()
names = e.get_net_names()
print(json.dumps(sorted(names[k] for k, n in e.get_pad_groups().items() if n > 1 and k in names)))
""")
        return scene


def verified(scene, audit):
    flags = ("clean_pass_ep", "import_ses_ok", "native_0nm_lock_preservation",
             "ses_0p1um_lock_preservation")
    return (all(audit.get(key) is True for key in flags)
            and scene["drc"] == {"errors": 0, "connectivity": 1.0})


def repair(pcb, pro, before, names, goal="balanced"):
    if not names or not set(names) <= set(before["nets"]) - set(before["locked"]):
        raise ValueError("Choose editable nets present on this board.")
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        src, dst = root/"source.kicad_pcb", root/"proposal.kicad_pcb"
        project = src.with_suffix(".kicad_pro")
        project.write_bytes(pro)
        src.write_bytes(pcb)
        result = eco.run_specctra_eco(
            src, root/"proposal.ses", project_path=project, out_pcb_path=dst,
            engine="pns", lock_existing=True, eco_rip_nets=names,
            enable_highspeed=False, verify_roundtrip=True, time_budget_s=45, routing_goal=goal,
        )
        # PNS sets temporary item locks. Transplant only the permitted copper
        # onto the original, then verify the actual board the user will export.
        proposal = eco._extract_board_copper_isolated(dst)
        final = root / "review.kicad_pcb"
        transfer = root / "copper.json"
        editable = set(names)
        transfer.write_text(json.dumps({
            key: [row for row in proposal[key] if row[0] in editable]
            for key in ("tracks", "vias")
        }))
        eco._run_py_isolated(f"""
import json, pcbnew as k
with open({str(transfer)!r}) as stream:
    selected = json.load(stream)
original = k.LoadBoard({str(src)!r})

allowed = set({names!r})
nets = {{n.GetNetname(): n for n in original.GetNetsByName().values()}}
for t in list(original.GetTracks()):
    if t.GetNetname() in allowed:
        if t.IsLocked():
            raise ValueError("Cannot change locked copper.")
        original.Remove(t)
for net, layer, _, width, x, y, u, v in selected["tracks"]:
    if net in allowed:
        t = k.PCB_TRACK(original)
        t.SetStart(k.VECTOR2I(x, y))
        t.SetEnd(k.VECTOR2I(u, v))
        t.SetWidth(width)
        t.SetLayer(layer)
        t.SetNet(nets[net])
        original.Add(t)
for net, x, y, width, drill, top, bottom in selected["vias"]:
    if net in allowed:
        t = k.PCB_VIA(original)
        t.SetPosition(k.VECTOR2I(x, y))
        t.SetWidth(width)
        t.SetDrill(drill)
        t.SetLayerPair(top, bottom)
        t.SetNet(nets[net])
        original.Add(t)
if not k.SaveBoard({str(final)!r}, original):
    raise ValueError("Could not save the review board.")
print(json.dumps(dict(saved=True)))
""")
        dst = final
        after = snapshot(dst)
        if eco._copper_signature(proposal, set(names)) != eco._copper_signature(after, set(names)):
            raise ValueError("Exported geometry differs from the checked session.")
        after["drc"] = evaluate(dst, project)
        audit = result["roundtrip_audit"]
        if not verified(after, audit):
            raise ValueError("KiCad checks failed. The working board has not changed.")
        comparison = compare(before, after, names)
        if not comparison["changes"]:
            raise ValueError("The solver reproduced the existing copper. Try a different selection.")
        report = {**comparison, "selected": names, "audit": audit, "seconds": result["total_elapsed_s"]}
        return dst.read_bytes(), after, report


def demo_gap(source):
    """Simulate an open clock connection without saving to the source project."""
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "demo.kicad_pcb"
        eco._run_py_isolated(f"""
import json, pcbnew as k
b = k.LoadBoard({str(source)!r})
removed = 0
for t in list(b.GetTracks()):
    if t.GetNetname() == "/TCK":
        if t.IsLocked():
            raise ValueError("Demo needs an editable /TCK net.")
        b.Remove(t)
        removed += 1
if not removed or not k.SaveBoard({str(path)!r}, b):
    raise ValueError("Could not generate a test gap on the sample.")
print(json.dumps(dict(removed=removed)))
""")
        return path.read_bytes()
