"""Swap only the routing step, so other routers can be judged on the same repairs.

``use(name)`` replaces the call to PF-CDRR. The copper removed beforehand, the
retries, the fallback to whole nets, the KiCad checks and the acceptance rule
stay those of ManuRouter.

ours         PF-CDRR as shipped.
single       The same engine with guidance, conflict search and restarts switched off.
             Each open connection is tried in turn with KiCad's push-and-shove router.
freerouting  Freerouting 2.6 on a Specctra export. Copper outside the repair is protected,
             and so is the good copper kept on broken nets. Its output gets the same
             track cleanup as ours. Set FREEROUTING_JAVA and FREEROUTING_JAR.
             FREEROUTING_EDGE=1 also pulls the outline in by the board's copper to edge rule,
             which KiCad's export leaves out.
"""
import os
from pathlib import Path
import re
import subprocess
import time

import specctra_eco as eco

BUDGET = 45


def freerouting(source, target, project, locked, keep):
    began = time.monotonic()
    folder = Path(target).parent
    dsn, ses, merged = folder / "fr.dsn", folder / "fr.ses", folder / "fr_board.kicad_pcb"
    # The project carries the clearances the router should honor, as it does for PF-CDRR.
    copy = folder / "fr_in.kicad_pcb"
    copy.write_bytes(Path(source).read_bytes())
    copy.with_suffix(".kicad_pro").write_bytes(Path(project).read_bytes())
    eco._run_py_isolated(f"""
import json, pcbnew
b = pcbnew.LoadBoard({str(copy)!r})
fixed = set({sorted(locked)!r})
for t in b.GetTracks():
    t.SetLocked({bool(keep)!r} or t.GetNetname() in fixed)
pcbnew.SaveBoard({str(copy)!r}, b)
if {bool(os.environ.get("FREEROUTING_EDGE"))!r}:
    # The export carries no copper to edge distance. Pull the outline in, on the exported copy only.
    setup, shape = b.GetDesignSettings(), pcbnew.SHAPE_POLY_SET()
    gap = setup.m_CopperEdgeClearance - setup.m_NetSettings.GetDefaultNetclass().GetClearance() + 1000
    if gap > 0 and b.GetBoardPolygonOutlines(shape) and shape.OutlineCount():
        shape.Inflate(-int(gap), pcbnew.CORNER_STRATEGY_CHAMFER_ALL_CORNERS, 5000)
        old = [d for d in b.GetDrawings() if d.GetLayer() == pcbnew.Edge_Cuts]
        old += [d for f in b.GetFootprints() for d in f.GraphicalItems() if d.GetLayer() == pcbnew.Edge_Cuts]
        for d in old:
            d.SetLayer(pcbnew.Dwgs_User)
        for i in range(shape.OutlineCount()):
            for ring in [shape.Outline(i)] + [shape.Hole(i, j) for j in range(shape.HoleCount(i))]:
                n = ring.PointCount()
                for k in range(n):
                    line = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_SEGMENT)
                    line.SetLayer(pcbnew.Edge_Cuts); line.SetWidth(1000)
                    line.SetStart(pcbnew.VECTOR2I(ring.CPoint(k))); line.SetEnd(pcbnew.VECTOR2I(ring.CPoint((k + 1) % n)))
                    b.Add(line)
if not pcbnew.ExportSpecctraDSN(b, {str(dsn)!r}):
    raise RuntimeError("Could not export the board for Freerouting.")
print(json.dumps(True))
""", engine=True)
    command = [os.environ["FREEROUTING_JAVA"], "-Djava.awt.headless=true", f"-Djava.io.tmpdir={folder}", "-Xmx2g",
               "-jar", os.environ["FREEROUTING_JAR"], "-de", str(dsn), "-do", str(ses), "-mt", "1", "-mp", "100",
               "--gui.enabled=false", "--api_server.enabled=false", f"--router.job_timeout=00:00:{BUDGET}",
               "--usage_and_diagnostic_data.disable_analytics=true"]
    if os.environ.get("FREEROUTING_FULL_WIDTH"):
        command.append("--router.automatic_neckdown=false")
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=BUDGET + 30, cwd=folder)
    except subprocess.TimeoutExpired:
        raise RuntimeError("PNS could not complete the native board. Freerouting ran out of time.") from None
    if not ses.is_file():
        raise RuntimeError("PNS could not complete the native board. Freerouting wrote no session. " + done.stdout[-300:])
    eco._run_py_isolated(f"""
import json, pcbnew
from pcb_world.engine.kicad_engine import KiCadEngine
import cdrr_solver as cs
fixed = set({sorted(locked)!r})
def key(t):
    if isinstance(t, pcbnew.PCB_VIA):
        p = t.GetPosition()
        return ("v", t.GetNetname(), round(p.x / 100), round(p.y / 100))
    a, z = t.GetStart(), t.GetEnd()
    return ("t", t.GetNetname(), t.GetLayer(), *sorted([(round(a.x / 100), round(a.y / 100)), (round(z.x / 100), round(z.y / 100))]))
routed = pcbnew.LoadBoard({str(copy)!r})
if not pcbnew.ImportSpecctraSES(routed, {str(ses)!r}):
    raise RuntimeError("Could not import the Freerouting session.")
# Protected copper comes from the input, exactly. Only new copper on the repaired nets is taken over.
board = pcbnew.LoadBoard({str(source)!r})
have = set(key(t) for t in board.GetTracks())
kept = set()
nets = {{n.GetNetname(): n for n in board.GetNetsByName().values()}}
# A session is rounded to 0.1 micrometer. Put its ends back on the exact pads and tracks they meet.
points = {{}}
def anchor(net, p):
    points.setdefault((net, p.x // 2000, p.y // 2000), []).append((p.x, p.y))
for t in board.GetTracks():
    anchor(t.GetNetname(), t.GetStart()); anchor(t.GetNetname(), t.GetEnd())
for f in board.GetFootprints():
    for q in f.Pads():
        anchor(q.GetNetname(), q.GetPosition())
def snap(net, p):
    near = [(abs(x - p.x) + abs(y - p.y), x, y) for i in (-1, 0, 1) for j in (-1, 0, 1)
            for x, y in points.get((net, p.x // 2000 + i, p.y // 2000 + j), ())]
    best = min(near, default=None)
    return pcbnew.VECTOR2I(best[1], best[2]) if best and best[0] <= 1000 else p
for t in list(routed.GetTracks()):
    k = key(t)
    if t.GetNetname() in fixed or not t.GetNetname():
        continue
    kept.add(k)
    if k in have:
        continue
    have.add(k)
    if isinstance(t, pcbnew.PCB_VIA):
        n = pcbnew.PCB_VIA(board); n.SetPosition(snap(t.GetNetname(), t.GetPosition())); n.SetWidth(t.GetWidth(pcbnew.F_Cu)); n.SetDrill(t.GetDrillValue())
        n.SetLayerPair(t.TopLayer(), t.BottomLayer())
    else:
        n = pcbnew.PCB_TRACK(board); n.SetStart(snap(t.GetNetname(), t.GetStart())); n.SetEnd(snap(t.GetNetname(), t.GetEnd())); n.SetWidth(t.GetWidth()); n.SetLayer(t.GetLayer())
    n.SetNet(nets[t.GetNetname()]); board.Add(n)
held = []
if not {bool(keep)!r}:
    held = [t for t in board.GetTracks() if t.GetNetname() not in fixed and key(t) not in kept]
    for t in held:
        board.Remove(t)
# Freerouting may join a track partway along. Split it there, as KiCad's router does, so that
# the cleanup can drop an unused half without losing the half in use.
def on_line(p, a, b):
    dx, dy = b.x - a.x, b.y - a.y
    size = dx * dx + dy * dy
    if not size:
        return None
    if abs(dx) == abs(dy):
        sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
        n = round(((p.x - a.x) * sx + (p.y - a.y) * sy) / 2)
        q = (a.x + sx * n, a.y + sy * n)
    else:
        f = ((p.x - a.x) * dx + (p.y - a.y) * dy) / size
        q = (round(a.x + f * dx), round(a.y + f * dy))
    inside = min(a.x, b.x) <= q[0] <= max(a.x, b.x) and min(a.y, b.y) <= q[1] <= max(a.y, b.y)
    ends = q in ((a.x, a.y), (b.x, b.y))
    return q if inside and not ends and abs(q[0] - p.x) + abs(q[1] - p.y) <= 1000 else None
live = [t for t in board.GetTracks() if t.GetNetname() not in fixed]
pending = [t for t in live if not isinstance(t, pcbnew.PCB_VIA)]
joints = [(t, end) for t in live for end in (("GetPosition",) if isinstance(t, pcbnew.PCB_VIA) else ("GetStart", "GetEnd"))]
for item, end in joints:
    for t in list(pending):
        if t is item or t.GetNetname() != item.GetNetname() or (
                not isinstance(item, pcbnew.PCB_VIA) and item.GetLayer() != t.GetLayer()):
            continue
        q = on_line(getattr(item, end)(), t.GetStart(), t.GetEnd())
        if q is None:
            continue
        at = pcbnew.VECTOR2I(*q)
        getattr(item, end.replace("Get", "Set"))(at)
        half = pcbnew.PCB_TRACK(board)
        half.SetStart(at); half.SetEnd(t.GetEnd()); half.SetWidth(t.GetWidth()); half.SetLayer(t.GetLayer()); half.SetNet(t.GetNet())
        t.SetEnd(at); board.Add(half); pending.append(half)
pcbnew.SaveBoard({str(merged)!r}, board)
e = KiCadEngine.for_board_file({str(merged)!r}, project_path={str(project)!r})
codes = [c for c, n in e.get_net_names().items() if n and n not in fixed]
e.build_connectivity()
if codes:
    cs._try_cleanup(e, net_codes=codes)
e.save({str(target)!r})
e.close()
print(json.dumps(True))
""")
    return dict(clean_pass=True, elapsed_seconds=round(time.monotonic() - began, 1), final={})


def use(name):
    if name == "ours":
        return
    run = eco._run_py_isolated

    def routed(code, **options):
        if "pf_cdrr.solve_standalone(" not in code:
            return run(code, **options)
        if name == "single":
            return run(code.replace("    strip_existing=False,", "    strip_existing=False, enable_stage1=False, "
                                    "enable_stage3=False, enable_restarts=False,"), **options)
        paths = re.findall(r"Path\('([^']+)'\)", code)
        locked = eval(re.search(r"lock_net_names=(\[.*?\]),\n", code)[1])  # our own generated text
        return freerouting(paths[0], paths[1], paths[2], locked, "keep_routing=True" in code)

    eco._run_py_isolated = routed
