"""KiCad's own DRC on a project directory, with the custom rule file and a load check."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import specctra_eco as eco

APP = eco.PCBWORLD_ROOT / "build_rl/kicad/KiCad.app/Contents"
CANARY = "1987.6543"
SHOWN = 40
# Faults that make a board non-functional. They are never carried over from the input.
ELECTRICAL = {"unconnected_items", "shorting_items", "tracks_crossing"}
LOOSE = {"track_dangling", "via_dangling"}


class RuleError(ValueError):
    """The native verifier could not prove that the custom rules were in force."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def run(board):
    """Counted errors for one board. KiCad reads the sibling project and rule file."""
    app = eco.kicad_app()
    home = app / "Contents" if app else APP
    cli = Path(os.environ.get("KICAD_CLI", home / "MacOS/kicad-cli"))
    if not cli.is_file():
        raise RuleError("KiCad command line DRC is unavailable. No result can be trusted.")
    # KiCad's own application finds its libraries. Only the unpackaged engine build needs the hint.
    env = dict(os.environ) if app else {**os.environ, "DYLD_LIBRARY_PATH": str(APP / "Frameworks")}
    out = board.with_suffix(".drc.json")
    proc = subprocess.run(
        [str(cli), "pcb", "drc", "--format", "json", "--severity-error", "--severity-warning", "--all-track-errors",
         "-o", str(out), str(board)], env=env, capture_output=True, text=True, timeout=240)
    if proc.returncode or not out.is_file():
        raise RuleError("KiCad DRC did not complete. " + (proc.stderr or proc.stdout)[-200:])
    try:
        result = json.loads(out.read_text())
    finally:
        out.unlink()
    # Loose track ends and vias are warnings by default. Keep those, and drop every other warning.
    found = result["violations"]
    result["loose"] = [v for v in found if v["type"] in LOOSE and v["severity"] != "error"]
    result["violations"] = [v for v in found if v["severity"] == "error"]
    return result


def rule_names(text):
    return [name.strip('"') for name in re.findall(r'\(\s*rule\s+("(?:[^"\\]|\\.)*"|[^\s()]+)', text)]


def check(board):
    """Run native DRC. With a rule file, first prove that KiCad accepts the file.

    KiCad 9 reports zero custom violations and exit code zero when the rule file
    fails to parse. A probe run appends one rule that every track or drilled hole
    violates. A missing probe violation means the file was rejected.
    """
    board = Path(board)
    project, rules = board.with_suffix(".kicad_pro"), board.with_suffix(".kicad_dru")
    if not project.is_file():
        raise RuleError("The matching project file is missing.")
    loaded = None
    if rules.is_file():
        text = rules.read_text(errors="strict")
        with tempfile.TemporaryDirectory() as d:
            probe = Path(d) / board.name
            shutil.copyfile(board, probe)
            shutil.copyfile(project, probe.with_suffix(".kicad_pro"))
            probe.with_suffix(".kicad_dru").write_text(
                text + f'\n(rule "__route_probe__" (constraint track_width (min {CANARY}mm))'
                       f' (constraint hole_size (min {CANARY}mm)))\n')
            seen = run(probe)["violations"]
        if not any(CANARY in v["description"] for v in seen):
            raise RuleError("KiCad could not load the custom rule file. Fix the rules and reopen the project.")
        loaded = dict(sha256=digest(rules.read_bytes()), rules=rule_names(text))
    result = run(board)
    items = result["violations"] + result["unconnected_items"]
    ids = lambda v: sorted(i["uuid"] for i in v["items"])
    broken = [v for v in items if v["type"] in ELECTRICAL]
    shown = [dict(type=v["type"], text=v["description"],
                  items=[i["description"] for i in v["items"]],
                  at=[v["items"][0]["pos"]["x"], v["items"][0]["pos"]["y"]] if v["items"] else None)
             for v in items[:SHOWN]]
    return dict(errors=len(result["violations"]), unconnected=len(result["unconnected_items"]),
                rules=loaded, kicad=result["kicad_version"], shown=shown,
                shorts=sum(1 for v in result["violations"] if v["type"] in ELECTRICAL),
                # One entry per violation, naming its kind and the items involved.
                keys=sorted([v["type"], *ids(v)] for v in result["violations"]),
                loose=sorted({u for v in result.get("loose", []) for u in ids(v)}),
                electrical=sorted({u for v in broken for u in ids(v)}),
                other=sorted({u for v in items if v["type"] not in ELECTRICAL for u in ids(v)}))
