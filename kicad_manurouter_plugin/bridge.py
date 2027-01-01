"""Talk to ManuRouter and move approved copper onto the open board. No user interface here."""
import json
import os
from pathlib import Path
import re
import subprocess
import time
import urllib.error
import urllib.request

ADDRESS = os.environ.get("ROUTE_ADDRESS", "http://127.0.0.1:8740")
NM = 1000000


class Problem(Exception):
    """A message for the person at the keyboard."""


def call(path, data=None, timeout=300):
    body = None if data is None else json.dumps(data).encode()
    request = urllib.request.Request(ADDRESS + path, body, {"Content-Type": "application/json", "Origin": ADDRESS})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return json.load(reply)
    except urllib.error.HTTPError as exc:
        try:
            message = json.loads(exc.read().decode())["error"]
        except (ValueError, KeyError):
            message = "HTTP %d" % exc.code
        raise Problem(message)


def running():
    try:
        call("/api/projects", timeout=2)
        return True
    except (OSError, ValueError, Problem):
        return False


def start(launcher, kicad_app, wait=90):
    """Start ManuRouter when it is not running yet. The first start can take a minute."""
    if running():
        return
    if not Path(launcher).is_file():
        raise Problem("ManuRouter was not found at %s. Run install-plugin again." % launcher)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "DYLD_"))}
    if kicad_app:
        env["ROUTE_KICAD_APP"] = str(kicad_app)
    subprocess.Popen([str(launcher)], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True)
    end = time.time() + wait
    while time.time() < end:
        if running():
            return
        time.sleep(0.5)
    raise Problem("ManuRouter did not start.")


def blocks(text, kind):
    """Top-level items of one kind in a board file, as text."""
    for match in re.finditer(r"^[\t ]{1,2}\(%s\b" % kind, text, re.M):
        depth, quoted, i = 0, False, match.start()
        while i < len(text):
            c = text[i]
            if quoted:
                if c == "\\":
                    i += 1
                elif c == '"':
                    quoted = False
            elif c == '"':
                quoted = True
            elif c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
                if not depth:
                    break
            i += 1
        yield text[match.start():i + 1]


def field(block, name):
    found = re.search(r"\(%s\s+([^()]*)\)" % name, block)
    return found[1].split() if found else []


def nm(value):
    return int(round(float(value) * NM))


def saved_state(path):
    """Position of every footprint, track and via in the saved file, by identifier."""
    text, state = Path(path).read_text(encoding="utf-8"), {}
    for kind in ("segment", "arc", "via", "footprint"):
        for block in blocks(text, kind):
            uid = field(block, "uuid")
            if not uid:
                continue
            if kind in ("segment", "arc"):
                spot = [nm(v) for v in field(block, "start")[:2] + field(block, "end")[:2]]
            else:
                spot = [nm(v) for v in field(block, "at")[:2]]
            state[uid[0].strip('"')] = spot
    return state


def live_state(board, pcbnew):
    state = {}
    for item in board.GetTracks():
        if isinstance(item, pcbnew.PCB_VIA):
            spot = [item.GetPosition().x, item.GetPosition().y]
        elif item.GetClass() in ("PCB_TRACK", "PCB_ARC"):
            spot = [item.GetStart().x, item.GetStart().y, item.GetEnd().x, item.GetEnd().y]
        else:
            continue
        state[item.m_Uuid.AsString()] = spot
    for part in board.GetFootprints():
        state[part.m_Uuid.AsString()] = [part.GetPosition().x, part.GetPosition().y]
    return state


def selected(board):
    """Nets of whatever is selected in the editor, so a click on a track is enough to choose it."""
    nets = {t.GetNetname() for t in board.GetTracks() if t.IsSelected()}
    for part in board.GetFootprints():
        nets |= {p.GetNetname() for p in part.Pads() if p.IsSelected() or part.IsSelected()}
    return sorted(n for n in nets if n)


def unsaved(board, pcbnew, path):
    """True when tracks, vias or parts on screen differ from the saved file."""
    saved, live = saved_state(path), live_state(board, pcbnew)
    return set(saved) != set(live) or any(
        abs(a - b) > 1 for uid, spot in saved.items() for a, b in zip(spot, live[uid]))


def place(board, pcbnew, change):
    """Apply one approved repair. Check everything first, so a mismatch changes nothing."""
    tracks = {t.m_Uuid.AsString(): t for t in board.GetTracks()}
    nets = {str(n.GetNetname()): n for n in board.GetNetsByName().values()}
    if any(uid not in tracks for uid in change["remove"]):
        raise Problem("The board no longer matches the approved repair. Nothing was changed.")
    if any(item["net"] not in nets for item in change["tracks"] + change["vias"]):
        raise Problem("A net in the approved repair is missing from this board. Nothing was changed.")
    if any(tracks[uid].IsLocked() for uid in change["remove"]):
        raise Problem("A track in the approved repair is locked. Nothing was changed.")
    layers = {str(board.GetLayerName(i)): i for i in board.GetEnabledLayers().CuStack()}
    layers.update({str(pcbnew.BOARD.GetStandardLayerName(i)): i for i in board.GetEnabledLayers().CuStack()})
    removed = [tracks[uid] for uid in change["remove"]]
    for item in removed:
        board.Remove(item)
    for item in change["tracks"]:
        track = pcbnew.PCB_TRACK(board)
        track.SetStart(pcbnew.VECTOR2I(*item["start"]))
        track.SetEnd(pcbnew.VECTOR2I(*item["end"]))
        track.SetWidth(item["width"])
        track.SetLayer(layers[item["layer"]])
        track.SetNet(nets[item["net"]])
        board.Add(track)
    for item in change["vias"]:
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(*item["at"]))
        via.SetWidth(item["size"])
        via.SetDrill(item["drill"])
        via.SetNet(nets[item["net"]])
        board.Add(via)
    return removed
