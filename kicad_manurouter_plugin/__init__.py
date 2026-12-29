"""ManuRouter button for the KiCad PCB editor."""
import json
import os
from pathlib import Path

import pcbnew

from . import bridge

TITLE = "ManuRouter"
HERE = Path(__file__).resolve().parent


def launcher():
    try:
        return json.loads((HERE / "location.json").read_text())["launcher"]
    except (OSError, ValueError, KeyError):
        return ""


def kicad_app():
    """The KiCad this plugin runs in, so ManuRouter checks boards with the same version."""
    return next((p for p in Path(pcbnew.__file__).resolve().parents if p.suffix == ".app"), None)


class RoutePlugin(pcbnew.ActionPlugin):
    def defaults(self):
        self.name = "ManuRouter"
        self.category = "Routing"
        self.description = "Repair the routing after a change, checked by KiCad"
        self.show_toolbar_button = True
        self.icon_file_name = str(HERE / "icon.png")

    def tell(self, text):
        import wx
        wx.MessageBox(text, TITLE, wx.OK)

    def ask(self, text):
        import wx
        return wx.MessageBox(text, TITLE, wx.YES_NO) == wx.YES

    def Run(self):
        try:
            self.work(pcbnew.GetBoard())
        except bridge.Problem as exc:
            self.tell(str(exc))
        except Exception as exc:  # KiCad would otherwise show a raw traceback
            self.tell("ManuRouter could not finish. %s" % exc)

    def saved(self, board):
        """The board file, or a reason why ManuRouter cannot work with what is on screen."""
        path = board.GetFileName()
        if not path or not os.path.isfile(path):
            raise bridge.Problem("Save the board first.")
        if bridge.unsaved(board, pcbnew, path):
            raise bridge.Problem("Save the board first. ManuRouter works on the saved file, and tracks or parts have changed.")
        return path

    def work(self, board):
        path = self.saved(board)
        bridge.start(launcher(), kicad_app())
        found = bridge.call("/api/session", dict(path=path))
        change = found.get("change")
        if change and self.ask("Apply the approved repair R%02d to this board?\n\n%d tracks and vias removed, %d added." % (
                change["revision"], len(change["remove"]), len(change["tracks"]) + len(change["vias"]))):
            self.removed = bridge.place(board, pcbnew, change)
            pcbnew.Refresh()
            self.tell("The repair is on the board. Press B to refill zones, run the design rules check, then save.")
            return
        self.open(board, found["id"])

    def open(self, board, project):
        """Our own window in KiCad. The browser stays one click away for the full review."""
        import wx
        from . import panel
        if getattr(self, "window", None):
            self.window.Close()
        parent = next((w for w in wx.GetTopLevelWindows() if "PCB Editor" in w.GetTitle()), None)
        self.window = panel.Window(parent, board, project, bridge.selected(board), self.saved)
        self.window.Show()


RoutePlugin().register()
