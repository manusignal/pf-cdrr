"""Assemble a self-contained ManuRouter folder for macOS.

    python3 packaging/build_macos.py --out dist

The folder holds the app, a private Python and the routing engine with its
libraries. It holds no part of the user's KiCad, which the app finds at run time.
Every library reference is made relative, so the folder works from any location.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import specctra_eco as eco  # noqa: E402

WORLD, PREFIX = eco.PCBWORLD_ROOT, Path(sys.prefix).resolve()
APP = ["route", "kicad_manurouter_plugin", "board_v9.py", "specctra_eco.py", "pf_cdrr.py", "cdrr_solver.py", "pf_core", "LICENSE", "NOTICE.md"]
PACKAGES = ["numpy", "gymnasium", "farama_notifications", "yaml", "cloudpickle", "typing_extensions.py"]
WORLD_PARTS = ["pcb_world", "eval", "configs", "methods/__init__.py", "methods/_shared", "LICENSE", "Notice.md"]
SKIP = shutil.ignore_patterns("__pycache__", "*.pyc", "tests", "test", "*.a", "*.cpp", "*.h", "idlelib", "ensurepip",
                              "site-packages", "CMakeFiles", "*.o", "*.cmake", "Makefile", "tkinter", "turtledemo", "lib2to3", "config-3*", "*.sqlite3")


def run(*command, **options):
    return subprocess.run([str(c) for c in command], check=True, capture_output=True, text=True, **options).stdout


def copy(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    if source.is_dir():
        shutil.copytree(source, target, ignore=SKIP, dirs_exist_ok=True)
    else:
        shutil.copy2(source, target)


def is_macho(path):
    with open(path, "rb") as stream:
        return stream.read(4) in (b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def references(path):
    return [line.split(" (compat")[0].strip() for line in run("otool", "-L", path).splitlines()[1:]]


def rpaths(path):
    lines = run("otool", "-l", path).splitlines()
    return [lines[i + 2].split("path ", 1)[1].rsplit(" (offset", 1)[0] for i, l in enumerate(lines) if "LC_RPATH" in l]


def build(out):
    out = out.resolve()
    if out.exists():
        shutil.rmtree(out)
    engine, home = out / "engine", out / "engine/python"
    for name in APP:
        copy(ROOT / name, out / "app" / name)
    version = f"python{sys.version_info.major}.{sys.version_info.minor}"
    copy(Path(sys.executable).resolve(), home / "bin/python3")
    copy(PREFIX / "lib" / version, home / "lib" / version)
    for name in PACKAGES:
        source = PREFIX / "lib" / version / "site-packages" / name
        if source.exists():
            copy(source, home / "lib" / version / "site-packages" / name)
    world = engine / "pcbworld"
    for name in WORLD_PARTS:
        copy(WORLD / name, world / name)
    for name in ("pcbnew.py", "_pcbnew.so"):
        copy(WORLD / "build_rl/pcbnew" / name, world / "build_rl/pcbnew" / name)
    copy(WORLD / "build_rl/pcbnew/python/rl", world / "build_rl/pcbnew/python/rl")

    # Follow every library reference from the copied binaries and gather what they need.
    libraries, frameworks = home / "lib", WORLD / "build_rl/kicad/KiCad.app/Contents/Frameworks"
    pending = [p for p in out.rglob("*") if p.is_file() and not p.is_symlink() and is_macho(p)]
    seen, missing = set(), set()
    while pending:
        binary = pending.pop()
        if binary in seen:
            continue
        seen.add(binary)
        for ref in references(binary):
            name = Path(ref).name
            if ref.startswith(("/usr/lib/", "/System/")) or name == binary.name:
                continue
            target = libraries / name
            if not target.exists():
                source = next((d / name for d in (PREFIX / "lib", frameworks) if (d / name).exists()), None)
                if source is None:
                    missing.add(name)
                    continue
                shutil.copy2(source.resolve(), target)
            pending.append(target)
    if missing:
        raise SystemExit("Libraries not found: " + ", ".join(sorted(missing)))
    for binary in sorted(seen):
        os.chmod(binary, 0o755)
        edits = []
        for ref in references(binary):
            if not ref.startswith(("/usr/lib/", "/System/")) and Path(ref).name != binary.name:
                edits += ["-change", ref, "@rpath/" + Path(ref).name]
        for old in dict.fromkeys(rpaths(binary)):
            edits += ["-delete_rpath", old]
        if binary.suffix == ".dylib":
            edits += ["-id", "@rpath/" + binary.name]
        edits += ["-add_rpath", "@loader_path/" + os.path.relpath(libraries, binary.parent)]
        run("install_name_tool", *edits, binary)
        run("codesign", "--force", "--sign", "-", binary)
    for name in ("manurouter", "install-plugin"):
        copy(ROOT / "packaging" / name, out / name)
        os.chmod(out / name, 0o755)

    # Nothing may point back at the machine that built it.
    leaks = [str(p.relative_to(out)) for p in sorted(seen)
             if any(r.startswith("/") and not r.startswith(("/usr/lib/", "/System/")) for r in references(p) + rpaths(p))]
    size = sum(p.stat().st_size for p in out.rglob("*") if p.is_file())
    print(json.dumps(dict(folder=str(out), megabytes=round(size / 1e6), binaries=len(seen), absolute_references=leaks)))
    if leaks:
        raise SystemExit(1)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--out", type=Path, default=ROOT / "dist/ManuRouter")
    build(ap.parse_args().out)
