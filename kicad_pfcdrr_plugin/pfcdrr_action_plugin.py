"""KiCad 8/9 Action Plugin for PF-CDRR + Zero-KiCad C++17 OctiEngine.

Install:
  Copy `kicad_pfcdrr_plugin/` into your KiCad scripting plugins directory
  (e.g., `~/Documents/KiCad/9.0/scripting/plugins/pfcdrr_plugin/` on macOS/Windows
   or `~/.local/share/kicad/9.0/scripting/plugins/pfcdrr_plugin/` on Linux),
  then click Tools -> External Plugins -> PF-CDRR Autorouter inside KiCad PCB Editor.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

try:
    import pcbnew
    import wx
except ImportError:  # Allows headless syntax/unit testing outside KiCad
    pcbnew = None
    wx = None


def _locate_solver_root() -> Path | None:
    """Find PF-CDRR repository root via env var, sibling path, or bundled plugin dir."""
    env_root = os.environ.get("PFCDRR_ROOT")
    if env_root and (Path(env_root) / "clean_router.py").is_file():
        return Path(env_root)
    here = Path(__file__).resolve().parent
    for cand in (here, here.parent, here.parent.parent):
        if (cand / "clean_router.py").is_file():
            return cand
    return None


def _locate_python(solver_root: Path) -> str:
    """Prefer conda pcbworld python if available, else current sys.executable."""
    for cand in (
        solver_root / ".tools" / "miniforge" / "envs" / "pcbworld" / "bin" / "python3",
        Path(os.environ.get("PFCDRR_PYTHON", "")),
        Path(shutil.which("python3") or sys.executable),
    ):
        if cand and str(cand) and cand.is_file():
            return str(cand)
    return sys.executable


def _run_clean_router_cli(
    solver_root: Path,
    in_pcb: Path,
    out_pcb: Path,
    *,
    pro_path: Path | None,
    budget_s: float,
    hdi_blind_vias: bool,
    eco_intent: str,
) -> dict:
    """Run the bare-board preview. Never ignore an ECO instruction."""
    if eco_intent.strip():
        raise ValueError("The preview cannot process ECO instructions. Use the PNS CLI.")
    py = _locate_python(solver_root)
    cmd = [
        py,
        str(solver_root / "clean_router.py"),
        str(in_pcb),
        str(out_pcb),
        "--time-budget",
        str(float(budget_s)),
    ]
    if pro_path and pro_path.is_file():
        cmd += ["--project", str(pro_path)]
    if hdi_blind_vias:
        cmd += ["--hdi-blind-vias"]

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=int(budget_s + 90))
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout)[-800:])
    result = json.loads(proc.stdout)
    if not isinstance(result, dict) or not out_pcb.is_file():
        raise RuntimeError("The router did not return a preview board.")
    return result


if wx is not None and pcbnew is not None:
    class PFCDRRDialog(wx.Dialog):
        def __init__(self, parent, board):
            super().__init__(parent, title="PF-CDRR + OctiEngine Autorouter", size=(520, 390))
            self.board = board
            self.solver_root = _locate_solver_root()

            vbox = wx.BoxSizer(wx.VERTICAL)

            hdr = wx.StaticText(
                self,
                label="PF-CDRR + Zero-KiCad C++17 OctiEngine (Apache-2.0)\n"
                      "Unrouted boards only. Saves a separate copy for DRC review.",
            )
            f = hdr.GetFont()
            f.MakeBold()
            hdr.SetFont(f)
            vbox.Add(hdr, 0, wx.ALL | wx.EXPAND, 12)

            grid = wx.FlexGridSizer(2, 2, 8, 10)
            grid.AddGrowableCol(1, 1)

            grid.Add(wx.StaticText(self, label="Time Budget (s):"), 0, wx.ALIGN_CENTER_VERTICAL)
            self.budget_ctrl = wx.SpinCtrl(self, min=5, max=300, initial=25)
            grid.Add(self.budget_ctrl, 1, wx.EXPAND)

            grid.Add(wx.StaticText(self, label="HDI Blind Microvias (4L+):"), 0, wx.ALIGN_CENTER_VERTICAL)
            self.hdi_chk = wx.CheckBox(self, label="Enable adjacent-layer blind/buried vias")
            grid.Add(self.hdi_chk, 1, wx.EXPAND)

            vbox.Add(grid, 0, wx.LEFT | wx.RIGHT | wx.EXPAND, 12)

            self.log_box = wx.TextCtrl(self, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 110))
            vbox.Add(self.log_box, 1, wx.ALL | wx.EXPAND, 12)

            btns = wx.BoxSizer(wx.HORIZONTAL)
            self.run_btn = wx.Button(self, label="Create Preview")
            self.close_btn = wx.Button(self, wx.ID_CLOSE, label="Close")
            btns.AddStretchSpacer(1)
            btns.Add(self.run_btn, 0, wx.RIGHT, 8)
            btns.Add(self.close_btn, 0)
            vbox.Add(btns, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM | wx.EXPAND, 12)

            self.SetSizer(vbox)
            self.run_btn.Bind(wx.EVT_BUTTON, self._on_run)
            self.Bind(wx.EVT_CLOSE, self._on_close)
            self.close_btn.Bind(wx.EVT_BUTTON, lambda _e: self.EndModal(wx.ID_CLOSE))

        def _on_close(self, evt):
            if not self.run_btn.IsEnabled():
                evt.Veto()
                return
            evt.Skip()

        def _log(self, msg: str) -> None:
            wx.CallAfter(self.log_box.AppendText, msg + "\n")

        def _on_run(self, _evt) -> None:
            if not self.solver_root:
                wx.MessageBox(
                    "Could not find `clean_router.py`. Set PFCDRR_ROOT environment variable to your PF-CDRR repo folder.",
                    "PF-CDRR Setup Required",
                    wx.OK | wx.ICON_WARNING,
                )
                return
            if list(self.board.GetTracks()):
                wx.MessageBox("Existing routing detected. Use the PNS ECO workflow.", "Preview unavailable")
                return
            self.run_btn.Disable()
            self.close_btn.Disable()
            budget = float(self.budget_ctrl.GetValue())
            hdi = bool(self.hdi_chk.GetValue())

            # Save snapshot of current live board into a temp directory
            tmp_dir = Path(tempfile.mkdtemp(prefix="kicad_pfcdrr_"))
            src_file = Path(self.board.GetFileName()) if self.board.GetFileName() else None
            in_pcb = tmp_dir / "live_board.kicad_pcb"
            out_pcb = tmp_dir / "routed_board.kicad_pcb"
            if not pcbnew.SaveBoard(str(in_pcb), self.board):
                self._log("Unable to save preview input.")
                self.run_btn.Enable()
                self.close_btn.Enable()
                return
            pro_src = src_file.with_suffix(".kicad_pro") if src_file else None
            pro_tmp = None
            if pro_src and pro_src.is_file():
                pro_tmp = in_pcb.with_suffix(".kicad_pro")
                shutil.copy2(pro_src, pro_tmp)
                shutil.copy2(pro_src, out_pcb.with_suffix(".kicad_pro"))

            self._log(f"Exported live board -> running C++17 OctiEngine ({budget:.0f}s budget)...")

            def _worker():
                t0 = time.monotonic()
                try:
                    res = _run_clean_router_cli(
                        self.solver_root, in_pcb, out_pcb,
                        pro_path=pro_tmp, budget_s=budget,
                        hdi_blind_vias=hdi, eco_intent="",
                    )
                    dt = time.monotonic() - t0
                    self._log(
                        f"Done in {dt:.2f}s | edges={res.get('edges_routed')}/{res.get('edges_total')} "
                        f"\nPreview only. Open in KiCad and run DRC before use.\n{out_pcb}"
                    )
                except Exception as exc:
                    self._log(f"ERROR: {exc}")
                finally:
                    wx.CallAfter(self.run_btn.Enable)
                    wx.CallAfter(self.close_btn.Enable)

            threading.Thread(target=_worker, daemon=True).start()


    class PFCDRRActionPlugin(pcbnew.ActionPlugin):
        def defaults(self):
            self.name = "PF-CDRR + OctiEngine Autorouter"
            self.category = "Routing"
            self.description = "Create a separate routing preview for a bare board."
            self.show_toolbar_button = True
            icon = Path(__file__).resolve().parent / "icon.png"
            if icon.is_file():
                self.icon_file_name = str(icon)

        def Run(self):
            board = pcbnew.GetBoard()
            dlg = PFCDRRDialog(None, board)
            dlg.ShowModal()
            dlg.Destroy()


    PFCDRRActionPlugin().register()
