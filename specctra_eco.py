"""KiCad routing and experimental Specctra exchange.

Use clean for bare boards only. PNS repairs can lock specified nets. ECO jobs
require reimport and compare tracks and through vias on the SES 100 nm grid.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import defaultdict
from pathlib import Path

import board_v9

ROOT = Path(__file__).resolve().parent
PCBWORLD_ROOT = Path(os.environ.get("PCBWORLD_ROOT", ROOT / "vendor" / "PCBWorld")).resolve()
PF_CORE_DIR = ROOT / "pf_core"
PCBNEW_DIR = PCBWORLD_ROOT / "build_rl" / "pcbnew"


def _pcbnew_env() -> dict[str, str]:
    env = os.environ.copy()
    env["KICAD_ENGINE_IPC"] = "0"
    env["DYLD_LIBRARY_PATH"] = str(PCBWORLD_ROOT / "build_rl/kicad/KiCad.app/Contents/Frameworks")
    env["PYTHONPATH"] = f"{PCBNEW_DIR}:{PCBWORLD_ROOT / 'build_rl/pcbnew/python/rl'}:{PCBWORLD_ROOT}:{ROOT}:{PF_CORE_DIR}"
    return env


# Modules that exist only in the routing engine. Every other script needs nothing beyond KiCad.
ENGINE_MODULES = re.compile(r"^\s*(?:import|from)\s+(?:pf_cdrr|eval|pcb_world)\b", re.M)


def kicad_app() -> Path | None:
    """The user's own KiCad, when ROUTE_KICAD_APP names one. Otherwise the build that carries the engine."""
    chosen = os.environ.get("ROUTE_KICAD_APP")
    return Path(chosen) if chosen else None


def for_engine(path: Path, *, filled: bool = True) -> Path:
    """A board the engine can open. A converted copy loses its fills, so the engine computes its own."""
    copy = board_v9.readable(path)
    if filled and copy != Path(path) and "(zone" in copy.read_text().replace("( ", "("):
        _run_py_isolated(f"""
import json, pcbnew
board = pcbnew.LoadBoard({str(copy)!r})
ok = pcbnew.ZONE_FILLER(board).Fill(board.Zones()) and pcbnew.SaveBoard({str(copy)!r}, board)
print(json.dumps(bool(ok)))
""", engine=True)
    return copy


def _interpreter(code: str, engine: bool = False) -> tuple[str, dict[str, str]]:
    """Run plain pcbnew scripts in the user's KiCad and routing scripts in the engine."""
    app = kicad_app()
    if app is None or engine or ENGINE_MODULES.search(code):
        return sys.executable, _pcbnew_env()
    python = app / "Contents/Frameworks/Python.framework/Versions/Current/bin/python3"
    if not python.is_file():
        raise RuntimeError(f"No Python found in {app}. Set ROUTE_KICAD_APP to the KiCad application.")
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTHON", "DYLD_", "CONDA"))}
    return str(python), env


CRASH_RETRIES = 3


def _run_py_isolated(code: str, *, timeout: int = 240, engine: bool = False) -> dict:
    with tempfile.NamedTemporaryFile("w+", suffix=".json", delete=False) as tf:
        out_json = Path(tf.name)
    try:
        wrapped = f"__OUT_JSON__ = {str(out_json)!r}\n" + code.replace(
            "print(json.dumps(", "open(__OUT_JSON__, 'w').write(json.dumps("
        )
        python, env = _interpreter(code, engine)
        # KiCad's zone filler crashes at random on some boards, about once in ten runs on One Air Max.
        # The scripts read one file and write another, so a run that was killed can be repeated.
        for attempt in range(CRASH_RETRIES + 1):
            out_json.write_text("")
            proc = subprocess.run(
                [python, "-c", wrapped],
                env=env,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            if proc.returncode >= 0 or out_json.read_text().strip():
                break
        finished = proc.returncode < 0 and out_json.read_text().strip()  # It crashed while closing, after its work was done.
        if proc.returncode != 0 and not finished:
            said = "\n".join(line for line in (proc.stderr or proc.stdout).splitlines() if "create wxApp before calling this" not in line)
            if proc.returncode < 0:
                said = (said + f"\nKiCad crashed {CRASH_RETRIES + 1} times on this board.").strip()
            raise RuntimeError(f"Subprocess failed (rc={proc.returncode}):\n{said[-1200:]}")
        text = out_json.read_text().strip()
        if not text:
            raise RuntimeError(f"Empty JSON payload from subprocess.\nstderr: {proc.stderr[-600:]}")
        return json.loads(text)
    finally:
        out_json.unlink(missing_ok=True)


def _ses_quote(token: str) -> str:
    if not token:
        return '""'
    if re.search(r'[\s()"\\;,:/\-+]', token):
        escaped = token.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return token


def _extract_dsn_placement_block(dsn_path: Path | None) -> str | None:
    if dsn_path is None or not dsn_path.is_file():
        return None
    text = dsn_path.read_text(errors="replace")
    m = re.search(r"\(\s*placement\b", text)
    if not m:
        return None
    start = m.start()
    depth = 0
    in_str = False
    i = start
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == '"' and (i == 0 or text[i - 1] != "\\"):
            in_str = not in_str
        elif not in_str:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    return text[start : i + 1]
        i += 1
    return None


# A curved track is read as short straight pieces that stay within 0.4 micrometers of it, which is inside KiCad's own tolerance of 0.5. The router
# works on such pieces. The board the user gets keeps its curves, and KiCad judges that board.
CHORDS = """
import math
def chords(s, m, e):
    (ax, ay), (bx, by), (cx, cy) = s, m, e
    bx, by, cx, cy = bx - ax, by - ay, cx - ax, cy - ay
    d = 2 * (bx * cy - by * cx)
    if not d:
        return [s, e]
    b2, c2 = bx * bx + by * by, cx * cx + cy * cy
    ux, uy = (cy * b2 - by * c2) / d, (bx * c2 - cx * b2) / d
    r, turn = math.hypot(ux, uy), 2 * math.pi
    at = lambda x, y: math.atan2(y - uy, x - ux)
    first, middle, last = at(0, 0), at(bx, by), at(cx, cy)
    sweep = (last - first) % turn
    if (middle - first) % turn > sweep:
        sweep -= turn
    step = 2 * math.acos(max(0.0, 1 - 400 / r)) if r > 2000 else math.pi / 4
    n = max(1, math.ceil(abs(sweep) / step))
    inner = [(round(ax + ux + r * math.cos(first + sweep * i / n)), round(ay + uy + r * math.sin(first + sweep * i / n))) for i in range(1, n)]
    return [s, *inner, e]
def bend(t):
    return [(int(p.x), int(p.y)) for p in (t.GetStart(), t.GetMid(), t.GetEnd())]
"""


def _extract_board_copper_isolated(board_pcb_path: Path) -> dict:
    """Extract copper layers, tracks, and vias (exact integer nm) in a clean pcbnew subprocess."""
    code = CHORDS + f"""
import json, pcbnew
arcs = []
board = pcbnew.LoadBoard({str(board_pcb_path)!r})
cu_layers = [(int(lid), board.GetLayerName(int(lid))) for lid in board.GetEnabledLayers().CuStack()]
lmap = dict(cu_layers)
tracks = []
vias = []
for item in board.GetTracks():
    nm = item.GetNetname()
    if not nm:
        raise ValueError("Unassigned copper cannot be represented in this session.")
    if isinstance(item, pcbnew.PCB_VIA):
        if int(item.TopLayer()) != cu_layers[0][0] or int(item.BottomLayer()) != cu_layers[-1][0]:
            raise ValueError("Only through vias are supported for audited SES export.")
        pos = item.GetPosition()
        vias.append([nm, int(pos.x), int(pos.y), int(item.GetWidth(pcbnew.F_Cu)), int(item.GetDrill()), int(item.TopLayer()), int(item.BottomLayer())])
    elif item.GetClass() == "PCB_ARC":
        lid, width, way = int(item.GetLayer()), int(item.GetWidth()), bend(item)
        if lid in lmap:
            arcs.append([nm, lid, width, *(v for p in way for v in p)])
            for (x, y), (u, v) in zip(chords(*way), chords(*way)[1:]):
                tracks.append([nm, lid, lmap[lid], width, x, y, u, v])
    elif item.GetClass() != "PCB_TRACK":
        raise ValueError("Only tracks and through vias are supported.")
    elif isinstance(item, pcbnew.PCB_TRACK):
        lid = int(item.GetLayer())
        if lid not in lmap:
            continue
        st, en = item.GetStart(), item.GetEnd()
        tracks.append([nm, lid, lmap[lid], int(item.GetWidth()), int(st.x), int(st.y), int(en.x), int(en.y)])
print(json.dumps({{"cu_layers": cu_layers, "tracks": tracks, "vias": vias, **({{"arcs": arcs}} if arcs else {{}})}}))
"""
    return _run_py_isolated(code)


def _copper_signature(copper_data: dict, target_nets: set[str], *, quant_nm: int = 1) -> dict[str, dict]:
    def q(v: int) -> int:
        return int(round(v / quant_nm)) if quant_nm > 1 else int(v)

    tracks_sig: dict[str, list[tuple]] = defaultdict(list)
    vias_sig: dict[str, list[tuple]] = defaultdict(list)
    for nm, lid, _lname, w, x1, y1, x2, y2 in copper_data["tracks"]:
        if nm not in target_nets:
            continue
        p1 = (q(x1), q(y1))
        p2 = (q(x2), q(y2))
        if p2 < p1:
            p1, p2 = p2, p1
        tracks_sig[nm].append((lid, q(w), p1, p2))
    for nm, x, y, dia, drill, top, bottom in copper_data["vias"]:
        if nm not in target_nets:
            continue
        vias_sig[nm].append((q(x), q(y), q(dia), q(drill), top, bottom))
    return {
        nm: {"tracks": sorted(tracks_sig[nm]), "vias": sorted(vias_sig[nm])}
        for nm in sorted(target_nets)
    }


def _micrometers(nm: int) -> str:
    """Exact text KiCad reads back to the same nanometers. Its importer truncates after scaling."""
    text = f"{max(nm, 1) / 1000:.3f}".rstrip("0").rstrip(".")
    return text if int(float(text) * 1000) == nm else f"{nm / 1000:.3f}1"


def export_copper_to_specctra_ses(
    copper_data: dict,
    ses_output_path: Path,
    *,
    design_name: str,
    dsn_path: Path | None = None,
    protected_net_names: set[str] | None = None,
    layer_name_map: dict[str, str] | None = None,
) -> dict:
    """Clean-room pure-Python Specctra `.ses` writer (Altium/Allegro/OrCAD/PADS/KiCad compatible)."""
    protected = protected_net_names or set()
    lmap_out = layer_name_map or {}
    cu_layers: list[tuple[int, str]] = [
        (int(lid), lmap_out.get(str(nm), str(nm))) for lid, nm in copper_data["cu_layers"]
    ]
    n_cu = len(cu_layers)

    def u(nm_val: int) -> int:
        # `(resolution um 10)` -> 1 unit = 100 nm = 0.1 um
        return int(round(nm_val / 100.0))

    tracks_by_net: dict[str, list[tuple[str, int, int, int, int, int]]] = defaultdict(list)
    vias_by_net: dict[str, list[tuple[str, int, int]]] = defaultdict(list)
    via_padstacks: dict[str, tuple[int, int]] = {}

    for nm, _lid, lname, w, x1, y1, x2, y2 in copper_data["tracks"]:
        out_lname = lmap_out.get(lname, lname)
        tracks_by_net[nm].append((out_lname, u(w), u(x1), -u(y1), u(x2), -u(y2)))

    for nm, x, y, dia, drill, _top, _bottom in copper_data["vias"]:
        dia_um, drill_um = _micrometers(dia), _micrometers(drill)
        ps_name = f"Via[0-{max(n_cu - 1, 1)}]_{dia_um}:{drill_um}_um"
        via_padstacks[ps_name] = (u(dia), u(drill))
        vias_by_net[nm].append((ps_name, u(x), -u(y)))

    lines: list[str] = [
        f"(session {_ses_quote(design_name)}",
        f"  (base_design {_ses_quote(design_name)})",
        "  (placement",
        "    (resolution um 10)",
        "  )",
        "  (was_is",
        "  )",
        "  (routes",
        "    (resolution um 10)",
        "    (parser",
        '      (host_cad "PF-CDRR Specctra ECO")',
        '      (host_version "3.2")',
        "    )",
        "    (library_out",
    ]
    for ps_name, (dia_u, _drill_u) in sorted(via_padstacks.items()):
        lines.append(f"      (padstack {_ses_quote(ps_name)}")
        for _lid, lname in cu_layers:
            lines.append("        (shape")
            lines.append(f"          (circle {_ses_quote(lname)} {dia_u} 0 0)")
            lines.append("        )")
        lines.append("        (attach off)")
        lines.append("      )")
    lines.append("    )")
    lines.append("    (network_out")

    all_nets = sorted(set(tracks_by_net.keys()) | set(vias_by_net.keys()))
    for net_name in all_nets:
        is_prot = net_name in protected
        lines.append(f"      (net {_ses_quote(net_name)}")
        for lname, w_u, x1_u, y1_u, x2_u, y2_u in tracks_by_net.get(net_name, ()):
            lines.append("        (wire")
            lines.append(f"          (path {_ses_quote(lname)} {w_u} {x1_u} {y1_u} {x2_u} {y2_u})")
            if is_prot:
                lines.append("          (type protect)")
            lines.append("        )")
        for ps_name, x_u, y_u in vias_by_net.get(net_name, ()):
            lines.append(f"        (via {_ses_quote(ps_name)} {x_u} {y_u})")
        lines.append("      )")
    lines.extend(["    )", "  )", ")", ""])
    ses_output_path.parent.mkdir(parents=True, exist_ok=True)
    ses_output_path.write_text("\n".join(lines))
    return {
        "ses_path": str(ses_output_path),
        "nets_exported": len(all_nets),
        "protected_nets_exported": sum(1 for n in all_nets if n in protected),
        "tracks_exported": len(copper_data["tracks"]),
        "vias_exported": len(copper_data["vias"]),
        "via_padstacks": len(via_padstacks),
    }


def _publish_candidate(session, destination, board, out_board, audit):
    """Keep the candidate private until all requested checks have succeeded."""
    if audit is not None and not (
        audit["import_ses_ok"] and audit["clean_pass_ep"]
        and audit.get("native_0nm_lock_preservation", True)
        and audit.get("ses_0p1um_lock_preservation", True)
    ):
        raise RuntimeError("Candidate failed verification: " + json.dumps(audit))
    for src, dst in ((board, out_board), (session, destination)):
        if dst is None:
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dst.parent) as folder:
            staged = Path(folder) / "candidate"
            shutil.copyfile(src, staged)
            staged.replace(dst)


def run_specctra_eco(
    board_path: Path | None,
    out_ses_path: Path,
    *,
    project_path: Path | None = None,
    dsn_path: Path | None = None,
    in_ses_path: Path | None = None,
    out_pcb_path: Path | None = None,
    lock_nets: list[str] | None = None,
    lock_patterns: list[str] | None = None,
    eco_rip_nets: list[str] | None = None,
    lock_existing: bool = False,
    time_budget_s: float = 120.0,
    verify_roundtrip: bool = False,
    engine: str = "pns",
    enable_highspeed: bool = True,
    allow_hdi_blind_vias: bool = False,
    routing_goal: str = "balanced",
    pour_nets: list[str] | None = None,
    pour_gaps: list | None = None,
    inherit_violations: bool = False,
    allowed_errors: int = 0,
    eval_project_path: Path | None = None,
    eco_rip_items: list[str] | None = None,
) -> dict:
    """Execute end-to-end Specctra DSN/SES ECO routing/repair + optional DRC & lock verification.

    Supports BOTH native `.kicad_pcb` inputs AND standalone `.dsn`-only inputs (Altium,
    Cadence Allegro/OrCAD, Siemens PADS/Xpedition) when `board_path` is None and `dsn_path` is provided.
    With `engine="clean"`, runs 100% in clean-room Apache-2.0 C++17 (`pf_core` + `octi_engine`)
    with ZERO KiCad / GPLv3 runtime dependency during routing and `.ses` export!
    """
    if board_path is None and dsn_path is None:
        raise ValueError("Provide either --board <file.kicad_pcb> or --dsn <file.dsn>.")
    if engine not in {"clean", "pns"}:
        raise ValueError("Unknown routing engine.")
    eco = bool(in_ses_path or lock_existing or lock_nets or lock_patterns or eco_rip_nets)
    if engine == "clean" and eco:
        raise ValueError("OctiEngine cannot honor ECO constraints or partial sessions. Use --engine pns.")
    if engine == "pns" and allow_hdi_blind_vias:
        raise ValueError("PNS SES export supports through vias only.")
    verify_roundtrip = verify_roundtrip or eco
    destinations = [path.resolve() for path in (out_pcb_path, out_ses_path) if path is not None]
    if len(set(destinations)) != len(destinations) or any(
        path.resolve() in destinations for path in (board_path, project_path, dsn_path, in_ses_path) if path
    ):
        raise ValueError("Use distinct input and output paths.")
    t0 = time.monotonic()

    # 100% Clean-Room Zero-KiCad fast path (`--engine clean`)
    if engine == "clean":
        import clean_router  # noqa: E402
        with tempfile.TemporaryDirectory(prefix="pfcdrr_clean_") as tmp:
            tmp_dir = Path(tmp)
            dsn_meta = None
            layer_name_map: dict[str, str] | None = None
            eff_board_path = board_path
            eff_project_path = project_path
            if eff_board_path is None:
                import dsn_to_kicad  # noqa: E402
                eff_board_path = tmp_dir / f"{dsn_path.stem}_from_dsn.kicad_pcb"
                eff_project_path = tmp_dir / f"{dsn_path.stem}_from_dsn.kicad_pro"
                dsn_meta = dsn_to_kicad.convert_dsn_to_kicad(
                    dsn_path, eff_board_path, eff_project_path, require_unrouted=True
                )
                layer_name_map = dsn_meta["kicad_to_dsn_layer"]
            work_out = tmp_dir / "clean_out.kicad_pcb"
            session = tmp_dir / "candidate.ses"
            cres = clean_router.solve_clean_room(
                eff_board_path, work_out,
                pro_path=eff_project_path,
                out_ses_path=session,
                layer_name_map=layer_name_map,
                time_budget_s=time_budget_s,
                allow_hdi_blind_vias=allow_hdi_blind_vias,
            )
            roundtrip_audit = None
            if verify_roundtrip:
                rt_pcb = tmp_dir / "roundtrip_from_ses.kicad_pcb"
                imp_res = _run_py_isolated(f"""
import json, pcbnew
board = pcbnew.LoadBoard({str(eff_board_path)!r})
for it in list(board.GetTracks()):
    board.Remove(it)
ok = pcbnew.ImportSpecctraSES(board, {str(session)!r})
pcbnew.SaveBoard({str(rt_pcb)!r}, board)
print(json.dumps({{"import_ses_ok": bool(ok)}}))
""")
                ev = _run_py_isolated(f"""
import json
from eval import metrics as eval_metrics
ev = eval_metrics.evaluate_one(
    {str(rt_pcb)!r},
    {str(eff_project_path) if eff_project_path else None!r},
    reward_config_name="pcbworld_reward",
    check_angle=45,
)
print(json.dumps({{
    "routability": float(ev.get("routability", 0.0)),
    "drv_errors_only": int(ev.get("drv_errors_only_count", 999)),
    "drv_errors_and_promoted": int(ev.get("drv_errors_and_promoted_count", 999)),
    "vias": int(ev.get("via_count", 0)),
    "wirelength_mm": float(ev.get("wirelength_mm", 0.0)),
}}))
""")
                roundtrip_audit = {
                    "import_ses_ok": imp_res["import_ses_ok"],
                    "clean_pass_ep": bool(ev["routability"] >= 1.0 and ev["drv_errors_and_promoted"] == 0),
                    **ev,
                }
            _publish_candidate(session, out_ses_path, work_out, out_pcb_path, roundtrip_audit)
            cres["output"] = str(out_pcb_path) if out_pcb_path else None
            return {
                "engine": "clean_room_cpp17_zero_kicad",
                "mode": "dsn_only" if board_path is None else "kicad_pcb",
                "board": str(board_path) if board_path else None,
                "dsn": str(dsn_path) if dsn_path else None,
                "dsn_conversion": dsn_meta,
                "out_ses": str(out_ses_path),
                "clean_solver": cres,
                "roundtrip_audit": roundtrip_audit,
                "total_elapsed_s": round(time.monotonic() - t0, 3),
            }
    with tempfile.TemporaryDirectory(prefix="pfcdrr_eco_") as tmp:
        tmp_dir = Path(tmp)
        dsn_meta = None
        layer_name_map: dict[str, str] | None = None
        eff_board_path = board_path
        eff_project_path = project_path
        if eff_board_path is None:
            import dsn_to_kicad  # noqa: E402

            eff_board_path = tmp_dir / f"{dsn_path.stem}_from_dsn.kicad_pcb"
            eff_project_path = tmp_dir / f"{dsn_path.stem}_from_dsn.kicad_pro"
            dsn_meta = dsn_to_kicad.convert_dsn_to_kicad(dsn_path, eff_board_path, eff_project_path)
            layer_name_map = dsn_meta["kicad_to_dsn_layer"]

        work_in = tmp_dir / "work_in.kicad_pcb"
        work_out = tmp_dir / "work_out.kicad_pcb"
        session = tmp_dir / "candidate.ses"
        auto_dsn = tmp_dir / f"{eff_board_path.stem}.dsn"

        # Step 1 (isolated pcbnew): load board, import optional partial .ses, apply ECO rip/lock selection
        prep = _run_py_isolated(f"""
import json, re, pcbnew
board = pcbnew.LoadBoard({str(eff_board_path)!r})
in_ses = {str(in_ses_path) if in_ses_path else None!r}
if in_ses:
    if not pcbnew.ImportSpecctraSES(board, in_ses):
        raise RuntimeError("ImportSpecctraSES failed on " + in_ses)
all_nets = {{n.GetNetname() for n in board.GetNetsByName().values() if n.GetNetname()}}
routed_nets = {{it.GetNetname() for it in board.GetTracks() if it.GetNetname()}}
rip_set = set({list(eco_rip_nets or [])!r})
locked_set = set({list(lock_nets or [])!r})
unknown = (locked_set | rip_set) - all_nets
if unknown:
    raise ValueError("Unknown exact net names: " + repr(sorted(unknown)))
for pat in {list(lock_patterns or [])!r}:
    rx = re.compile(pat)
    matches = {{nm for nm in all_nets if rx.search(nm)}}
    if not matches:
        raise ValueError("Lock pattern matched no nets: " + pat)
    locked_set.update(matches)
if locked_set & rip_set:
    raise ValueError("Cannot rip explicitly locked nets: " + repr(sorted(locked_set & rip_set)))
if {bool(lock_existing)!r}:
    locked_set |= (routed_nets - rip_set)
original_tracks = len(list(board.GetTracks()))

# Keep the removed items referenced until exit. Freeing them early corrupts
# memory on boards with zones.
# With eco_rip_items only those tracks and vias go. The rest of the net stays for the router to extend.
rip_items = {None if eco_rip_items is None else sorted(eco_rip_items)!r}
ripped = [x for x in board.GetTracks() if x.GetNetname() in rip_set
          and (rip_items is None or x.m_Uuid.AsString() in rip_items)]
for it in ripped:
    board.Remove(it)
pcbnew.SaveBoard({str(work_in)!r}, board)
if {dsn_path is None!r}:
    pcbnew.ExportSpecctraDSN(board, {str(auto_dsn)!r})
print(json.dumps({{"locked_nets": sorted(locked_set), "ripped_nets": sorted(rip_set), "input_items": original_tracks}}))
""")
        if prep["input_items"]:
            verify_roundtrip = True
        locked_set = set(prep["locked_nets"])
        rip_set = set(prep["ripped_nets"])
        eff_dsn = dsn_path if dsn_path is not None else auto_dsn

        # Snapshot locked-net copper BEFORE routing (exact 1nm + 0.1um SES grid)
        copper_before = _extract_board_copper_isolated(work_in) if prep["input_items"] else {"tracks": [], "vias": []}
        locked_before_nm = _copper_signature(copper_before, locked_set, quant_nm=1) if locked_set else {}
        locked_before_ses = _copper_signature(copper_before, locked_set, quant_nm=100) if locked_set else {}

        # Step 2 (isolated KiCadEngine): run PF-CDRR v3.2 with locked nets frozen
        solve_res = _run_py_isolated(f"""
import json
from pathlib import Path
import pf_cdrr
res = pf_cdrr.solve_standalone(
    Path({str(for_engine(work_in, filled=False))!r}),
    Path({str(work_out)!r}),
    project_path=Path({str(eff_project_path)!r}) if {eff_project_path is not None!r} else None,
    time_budget_s={float(time_budget_s)},
    strip_existing=False,
    lock_net_names={sorted(locked_set)!r},
    enable_highspeed={bool(enable_highspeed)!r},
    routing_goal={routing_goal!r},
    pour_net_names={sorted(pour_nets or [])!r},
    pour_gaps={list(pour_gaps or [])!r},
    inherit_violations={bool(inherit_violations)!r},
    keep_routing={eco_rip_items is not None!r},
)
print(json.dumps({{"clean_pass": res["clean_pass"], "elapsed_seconds": res["elapsed_seconds"], "final": res["final"]}}))
""", timeout=int(time_budget_s + 120))

        # Step 3: Extract routed copper, verify 0nm solver lock preservation, and export Specctra .ses
        copper_after = _extract_board_copper_isolated(work_out)
        locked_after_nm = _copper_signature(copper_after, locked_set, quant_nm=1) if locked_set else {}
        compared_nets = {item[0] for copper in (copper_before, copper_after)
                         for kind in ("tracks", "vias") for item in copper[kind]}
        before = _copper_signature(copper_before, compared_nets)
        after = _copper_signature(copper_after, compared_nets)
        changed = sorted(n for n in compared_nets if before[n] != after[n])
        native_mismatch = [nm for nm in sorted(locked_set) if locked_before_nm.get(nm) != locked_after_nm.get(nm)]
        if native_mismatch:
            raise RuntimeError("Protected geometry changed: " + repr(native_mismatch))
        ses_stats = export_copper_to_specctra_ses(
            copper_after,
            session,
            design_name=(dsn_path.stem if dsn_path else eff_board_path.stem),
            dsn_path=eff_dsn,
            protected_net_names=locked_set,
            layer_name_map=layer_name_map,
        )

        # Step 4 (optional): Round-trip verify .ses via pcbnew.ImportSpecctraSES + official KiCad 9.0.8 DRC + lock audit
        roundtrip_audit = None
        if verify_roundtrip:
            rt_pcb = tmp_dir / "roundtrip_from_ses.kicad_pcb"
            imp_res = _run_py_isolated(f"""
import json, pcbnew
board = pcbnew.LoadBoard({str(eff_board_path)!r})
held = list(board.GetTracks())
for it in held:
    board.Remove(it)
ok = pcbnew.ImportSpecctraSES(board, {str(session)!r})
if {bool(pour_nets)!r}:
    # Pours were cleared for routing. Score the session with them refilled.
    ok = ok and pcbnew.ZONE_FILLER(board).Fill(board.Zones())
pcbnew.SaveBoard({str(rt_pcb)!r}, board)
print(json.dumps({{"import_ses_ok": bool(ok)}}))
""")
            rt_copper = _extract_board_copper_isolated(rt_pcb)
            locked_after_ses = _copper_signature(rt_copper, locked_set, quant_nm=100) if locked_set else {}
            ses_mismatch = [nm for nm in sorted(locked_set) if locked_before_ses.get(nm) != locked_after_ses.get(nm)]
            locked_tracks_total = sum(len(v["tracks"]) for v in locked_before_nm.values())
            locked_vias_total = sum(len(v["vias"]) for v in locked_before_nm.values())

            ev = _run_py_isolated(f"""
import json
from eval import metrics as eval_metrics
ev = eval_metrics.evaluate_one(
    {str(for_engine(rt_pcb))!r},
    {str(eval_project_path or eff_project_path) if (eval_project_path or eff_project_path) else None!r},
    reward_config_name="pcbworld_reward",
    check_angle=45,
)
print(json.dumps({{
    "routability": float(ev.get("routability", 0.0)),
    "drv_errors_only": int(ev.get("drv_errors_only_count", 999)),
    "drv_errors_and_promoted": int(ev.get("drv_errors_and_promoted_count", 999)),
    "vias": int(ev.get("via_count", 0)),
    "wirelength_mm": float(ev.get("wirelength_mm", 0.0)),
}}))
""")
            roundtrip_audit = {
                "import_ses_ok": imp_res["import_ses_ok"],
                # allowed_errors is the count on the input. The caller compares violations item by item.
                "clean_pass_ep": bool(ev["routability"] >= 1.0 and ev["drv_errors_and_promoted"] <= int(allowed_errors)),
                **ev,
                "locked_nets_checked": len(locked_set),
                "locked_tracks_preserved": locked_tracks_total if not native_mismatch else -1,
                "locked_vias_preserved": locked_vias_total if not native_mismatch else -1,
                "native_0nm_lock_preservation": len(native_mismatch) == 0,
                "ses_0p1um_lock_preservation": len(ses_mismatch) == 0,
                "mismatched_locked_nets": ses_mismatch[:10],
            }

        if verify_roundtrip and not solve_res["clean_pass"]:
            raise RuntimeError("PNS could not complete the native board. No candidate exported. "
                               + json.dumps(solve_res["final"]))
        _publish_candidate(session, out_ses_path, work_out, out_pcb_path, roundtrip_audit)
        ses_stats["ses_path"] = str(out_ses_path)
        return {
            "mode": "dsn_only" if board_path is None else "kicad_pcb",
            "board": str(board_path) if board_path else None,
            "dsn": str(dsn_path) if dsn_path else None,
            "dsn_conversion": dsn_meta,
            "out_ses": str(out_ses_path),
            "locked_nets_count": len(locked_set),
            "eco_ripped_nets": sorted(rip_set),
            "changed_since_rip": changed,
            "protected_nets": sorted(locked_set),
            "solver_clean_pass": solve_res["clean_pass"],
            "solver_elapsed_s": solve_res["elapsed_seconds"],
            "ses_export": ses_stats,
            "roundtrip_audit": roundtrip_audit,
            "total_elapsed_s": round(time.monotonic() - t0, 2),
        }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--board", type=Path, default=None, help="Input .kicad_pcb board file (optional if --dsn is given)")
    ap.add_argument("--project", type=Path, default=None, help="Optional .kicad_pro design rules file")
    ap.add_argument("--dsn", type=Path, default=None, help="Specctra .dsn file (standalone input when --board omitted)")
    ap.add_argument("--in-ses", type=Path, default=None, help="Optional partial Specctra .ses to import first")
    ap.add_argument("--out-ses", type=Path, required=True, help="Output Specctra .ses file path")
    ap.add_argument("--out-pcb", type=Path, default=None, help="Optional output .kicad_pcb file path")
    ap.add_argument("--lock-net", action="append", default=[], help="Exact net name to lock bit-exact (repeatable)")
    ap.add_argument("--lock-net-pattern", action="append", default=[], help="Regex matching net names to lock")
    ap.add_argument("--eco-rip-net", action="append", default=[], help="Net name to strip & re-route for ECO")
    ap.add_argument("--lock-existing", action="store_true", help="Lock all already-routed nets except --eco-rip-net")
    ap.add_argument("--time-budget", type=float, default=120.0)
    ap.add_argument("--engine", choices=["pns", "clean"], default="pns", help="Routing backend: 'pns' (KiCad PNS) or 'clean' (100% Apache-2.0 zero-KiCad C++17)")
    ap.add_argument("--no-highspeed", action="store_true", help="Disable Stage-0 BGA dog-bone & differential-pair high-speed pre-pass")
    ap.add_argument("--hdi-blind-vias", action="store_true", help="Enable HDI blind/buried microvia spans (clean engine, 4L+ boards)")
    ap.add_argument("--verify-roundtrip", action="store_true", help="Re-import .ses into clean board and verify DRC + locks")
    args = ap.parse_args()

    res = run_specctra_eco(
        args.board,
        args.out_ses,
        project_path=args.project,
        dsn_path=args.dsn,
        in_ses_path=args.in_ses,
        out_pcb_path=args.out_pcb,
        lock_nets=args.lock_net,
        lock_patterns=args.lock_net_pattern,
        eco_rip_nets=args.eco_rip_net,
        lock_existing=args.lock_existing,
        time_budget_s=args.time_budget,
        verify_roundtrip=args.verify_roundtrip,
        engine=args.engine,
        enable_highspeed=(not args.no_highspeed),
        allow_hdi_blind_vias=args.hdi_blind_vias,
    )
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
