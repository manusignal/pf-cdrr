"""The ManuRouter window inside the KiCad PCB editor. Describe, search, compare and apply without a browser."""
import threading
import webbrowser

import pcbnew
import wx

from . import bridge

GREEN, RED, GREY, GOLD = wx.Colour(20, 165, 120), wx.Colour(226, 84, 58), wx.Colour(168, 178, 190), wx.Colour(205, 160, 60)
HELP = "Example: Reroute /SDA on the bottom layer, stay away from U3 and keep /SCL as it is."


def guide_text(guide):
    parts = []
    if guide.get("layers"):
        where = ", ".join(guide["layers"])
        parts.append("new tracks on " + where if "share" not in guide else
                     "only %d%% of the new track is on %s, no route was found that stays closer to it" % (100 * guide["share"], where))
    if guide.get("avoid"):
        parts.append("away from " + ", ".join(guide["avoid"]))
    return "; ".join(parts)


def pair_text(pair):
    return "Check by hand: the pair %s was pulled apart. Length difference %.2f to %.2f mm, side by side %d%% to %d%%." % (
        " and ".join(pair["nets"]), *pair["skew"], *(100 * v for v in pair["beside"]))


class Preview(wx.Panel):
    """The board with one candidate. Red was removed, green was added."""

    def __init__(self, parent):
        super().__init__(parent, size=(420, 300), style=wx.BORDER_SIMPLE | wx.FULL_REPAINT_ON_RESIZE)
        self.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.layout = self.report = None
        self.Bind(wx.EVT_PAINT, self.paint)

    def show(self, layout, report):
        self.layout, self.report = layout, report
        self.Refresh()

    def paint(self, _):
        dc = wx.AutoBufferedPaintDC(self)
        dc.SetBackground(wx.Brush(wx.Colour(248, 249, 250)))
        dc.Clear()
        if not self.layout:
            return
        xs = [p[0] for ring in self.layout["outlines"] for p in ring]
        ys = [p[1] for ring in self.layout["outlines"] for p in ring]
        w, h = self.GetClientSize()
        scale = min((w - 20) / (max(xs) - min(xs)), (h - 20) / (max(ys) - min(ys)))
        ox, oy = (w - (max(xs) + min(xs)) * scale) / 2, (h - (max(ys) + min(ys)) * scale) / 2
        gc = wx.GraphicsContext.Create(dc)
        gc.SetPen(wx.Pen(wx.Colour(90, 100, 112), 1))
        for ring in self.layout["outlines"]:
            path = gc.CreatePath()
            path.MoveToPoint(ring[0][0] * scale + ox, ring[0][1] * scale + oy)
            for x, y in ring[1:]:
                path.AddLineToPoint(x * scale + ox, y * scale + oy)
            path.CloseSubpath()
            gc.StrokePath(path)
        gc.SetPen(wx.TRANSPARENT_PEN)
        gc.SetBrush(wx.Brush(wx.Colour(214, 203, 178)))
        for pad in self.layout["pads"]:
            pw, ph = max(1, pad[5] * scale), max(1, pad[6] * scale)
            gc.PushState()
            gc.Translate(pad[3] * scale + ox, pad[4] * scale + oy)
            gc.Rotate(-pad[7] * 3.14159265 / 180)
            gc.DrawRectangle(-pw / 2, -ph / 2, pw, ph)
            gc.PopState()
        for box in (self.report.get("guided") or {}).get("boxes", []) if self.report else []:
            gc.SetPen(wx.Pen(GOLD, 1, wx.PENSTYLE_SHORT_DASH))
            gc.SetBrush(wx.Brush(wx.Colour(205, 160, 60, 40)))
            gc.DrawRectangle(box[0] * scale + ox, box[1] * scale + oy, (box[2] - box[0]) * scale, (box[3] - box[1]) * scale)
        for kind, colour, least in (("same", GREY, 1), ("removed", RED, 2.2), ("added", GREEN, 2.6)) if self.report else ():
            shapes = self.report["geometry"][kind]
            for _, _, width, x, y, u, v in shapes["tracks"]:
                pen = wx.Pen(colour, max(1, int(round(max(least, width * scale)))))
                pen.SetCap(wx.CAP_ROUND)
                gc.SetPen(pen)
                gc.StrokeLine(x * scale + ox, y * scale + oy, u * scale + ox, v * scale + oy)
            gc.SetPen(wx.TRANSPARENT_PEN)
            gc.SetBrush(wx.Brush(colour))
            for via in shapes["vias"]:
                r = max(1.5, via[3] * scale / 2)
                gc.DrawEllipse(via[1] * scale + ox - r, via[2] * scale + oy - r, 2 * r, 2 * r)


class Window(wx.Frame):
    def __init__(self, parent, board, project, nets, prepare):
        super().__init__(parent, title="ManuRouter", size=(880, 640), style=wx.DEFAULT_FRAME_STYLE | wx.FRAME_FLOAT_ON_PARENT)
        self.board, self.project, self.prepare = board, project, prepare
        self.state = self.token = None
        self.removed, self.shown = [], []
        body, whole = wx.Panel(self), wx.BoxSizer(wx.HORIZONTAL)
        left, right = wx.BoxSizer(wx.VERTICAL), wx.BoxSizer(wx.VERTICAL)
        self.body = body

        def label(text, bold=False):
            item = wx.StaticText(body, label=text)
            if bold:
                item.SetFont(item.GetFont().Bold())
            return item

        def push(text, action):
            item = wx.Button(body, label=text)
            item.Bind(wx.EVT_BUTTON, lambda _: action())
            return item

        self.ask_title = label("Say what you want", True)
        self.text = wx.TextCtrl(body, style=wx.TE_MULTILINE, size=(390, 66))
        self.text.SetHint(HELP)
        self.read = push("Read request", self.draft)
        self.model = push("Language model...", self.choose_model)
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(self.read, 0, wx.RIGHT, 8)
        row.Add(self.model)
        left.Add(self.ask_title, 0, wx.BOTTOM, 4)
        left.Add(self.text, 0, wx.EXPAND)
        left.Add(row, 0, wx.TOP | wx.BOTTOM, 8)
        left.Add(label("Nets to reroute", True), 0, wx.BOTTOM, 4)
        self.nets = wx.CheckListBox(body, size=(390, 150))
        left.Add(self.nets, 1, wx.EXPAND)
        self.layers, line = {}, wx.BoxSizer(wx.HORIZONTAL)
        self.layer_row = line
        line.Add(label("New tracks on"), 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 8)
        left.Add(line, 0, wx.TOP, 9)
        line = wx.BoxSizer(wx.HORIZONTAL)
        line.Add(label("Stay away from"), 0, wx.RIGHT | wx.ALIGN_CENTER_VERTICAL, 8)
        self.avoid = wx.TextCtrl(body)
        self.avoid.SetHint("U3, ANT1")
        line.Add(self.avoid, 1)
        left.Add(line, 0, wx.EXPAND | wx.TOP, 7)
        self.find = push("Find routes", self.search)
        left.Add(self.find, 0, wx.EXPAND | wx.TOP, 11)

        right.Add(label("Routes that passed KiCad's checks", True), 0, wx.BOTTOM, 4)
        self.list = wx.ListBox(body, size=(420, 84))
        self.list.Bind(wx.EVT_LISTBOX, lambda _: self.look())
        right.Add(self.list, 0, wx.EXPAND)
        self.view = Preview(body)
        right.Add(self.view, 1, wx.EXPAND | wx.TOP, 8)
        self.about = label("Green is new track, red is removed.")
        right.Add(self.about, 0, wx.TOP, 5)
        row = wx.BoxSizer(wx.HORIZONTAL)
        self.apply = push("Apply to board", self.use)
        self.drop = push("Discard", self.reject)
        for item in (self.apply, self.drop, push("Open in browser", lambda: webbrowser.open("%s/?board=%d" % (bridge.ADDRESS, self.project)))):
            row.Add(item, 0, wx.RIGHT, 8)
        right.Add(row, 0, wx.TOP, 9)
        self.message = label(" ", True)
        self.message.SetForegroundColour(wx.SystemSettings.GetColour(wx.SYS_COLOUR_WINDOWTEXT))
        whole.Add(left, 5, wx.EXPAND | wx.ALL, 12)
        whole.Add(right, 6, wx.EXPAND | wx.TOP | wx.BOTTOM | wx.RIGHT, 12)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(whole, 1, wx.EXPAND)
        self.pulse = wx.Gauge(body, range=100, size=(-1, 6))
        outer.Add(self.pulse, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)
        outer.Add(self.message, 0, wx.EXPAND | wx.ALL, 12)
        body.SetSizer(outer)
        self.pulse.Hide()
        self.used = False
        self.clock = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, lambda _: self.pulse.Pulse(), self.clock)
        self.Bind(wx.EVT_CLOSE, self.leave)
        self.wanted = set(nets)
        self.busy("Reading the board...", lambda: (bridge.call("/api/board/%d" % project), bridge.call("/api/assistant", {})), self.fill)

    # Work happens beside the editor, so KiCad stays usable. Results come back on the main thread.
    def busy(self, words, work, done):
        self.working = True
        self.enable()
        self.say(words)
        self.pulse.Show()
        self.body.Layout()
        self.clock.Start(80)

        def run():
            try:
                result, problem = work(), None
            except Exception as exc:
                result, problem = None, str(exc) or "ManuRouter did not answer."
            wx.CallAfter(finish, result, problem)

        def finish(result, problem):
            if not self:
                return   # The window was closed meanwhile.
            self.working = False
            self.clock.Stop()
            self.pulse.Hide()
            self.say(" ")
            if problem:
                self.tell(problem)
            else:
                done(result)
            self.enable()

        threading.Thread(target=run, daemon=True).start()

    def tell(self, text):
        wx.MessageBox(text, "ManuRouter", wx.OK, self)

    def say(self, text):
        self.message.SetLabel(text)
        self.message.Wrap(self.GetClientSize().width - 28)
        self.body.Layout()

    def enable(self):
        idle, pending = not self.working and not self.used, bool(self.state and self.state["status"] == "pending")
        smart = bool(self.state and self.state.get("assistant"))
        for item, on in ((self.text, idle and smart and not pending), (self.read, idle and smart and not pending), (self.model, idle),
                         (self.nets, idle and not pending), (self.avoid, idle and not pending), (self.find, idle and not pending and bool(self.state)),
                         (self.apply, idle and pending), (self.drop, idle and pending), (self.list, idle)):
            item.Enable(on)
        for box in self.layers.values():
            box.Enable(idle and not pending)

    def fill(self, result):
        self.state, about = result
        self.about_model = about
        layout = self.state["layout"]
        found = layout.get("native") or {}
        needed = set(layout.get("open_nets", [])) | set(found.get("nets", [])) | set(found.get("suggested", []))
        names = sorted(layout["nets"], key=lambda n: (n not in needed | self.wanted, n))
        self.nets.Set(names)
        self.nets.SetCheckedItems([i for i, n in enumerate(names) if n in needed | self.wanted and n not in layout["locked"]])
        if not self.layers:
            for _, name in layout["cu_layers"]:
                self.layers[name] = box = wx.CheckBox(self.body, label=name)
                box.SetValue(True)
                self.layer_row.Add(box, 0, wx.RIGHT, 10)
            self.body.Layout()
        if self.state.get("assistant"):
            self.ask_title.SetLabel("Say what you want")
            self.say("Requests are read by %s%s" % (about["model"] or about["endpoint"], " on this computer" if about["local"] else ""))
        else:
            self.ask_title.SetLabel("Say what you want (choose a language model first)")
            self.say("Everything except written requests works without a language model.")
        self.offer()

    def offer(self):
        choices = self.state["choices"] if self.state["status"] == "pending" else []
        self.shown = sorted(choices, key=lambda c: not c["report"]["recommended"])
        lines = []
        for item in self.shown:
            m, checks = item["report"]["metrics"], item["checks"].get("native") or {}
            lines.append("R%02d%s   removes %.1f mm, length %+.1f mm, vias %+d, %s" % (
                item["rid"], "  recommended" if item["report"]["recommended"] else "", m["removed"], m["delta"], m["vias"],
                "0 errors" if not checks.get("errors") else "%d earlier errors kept" % checks["errors"]))
        self.list.Set(lines)
        if self.shown:
            self.list.SetSelection(0)
        self.look()

    def look(self):
        i = self.list.GetSelection()
        report = self.shown[i]["report"] if 0 <= i < len(self.shown) else None
        self.view.show(self.state["layout"], report or dict(geometry=dict(same=self.state["report"]["geometry"]["same"],
                       removed=dict(tracks=[], vias=[]), added=dict(tracks=[], vias=[]))))
        words = guide_text(report["guided"]) if report and report.get("guided") else ""
        self.about.SetLabel("Green is new track, red is removed." + ("\nChecked by KiCad: " + words + "." if words else "")
                            + "".join("\n" + pair_text(p) for p in (report or {}).get("pairs", []) if p["damaged"]))
        self.body.Layout()

    def draft(self):
        text = self.text.GetValue().strip()
        if not text:
            return self.tell("Write what you want first.")

        def done(got):
            if not got["ready"]:
                self.token = None
                return self.tell("Not clear enough to start:\n\n- " + "\n- ".join(got["problems"]) + "\n\nReword it, or choose the nets by hand.")
            self.token = got["token"]
            chosen = [e["net"] for e in got["editable"]]
            names = sorted(self.state["layout"]["nets"], key=lambda n: (n not in chosen, n))
            self.nets.Set(names)
            self.nets.SetCheckedItems(list(range(len(chosen))))
            guide = got.get("guide") or {}
            for name, box in self.layers.items():
                box.SetValue(name in guide.get("layers", self.layers))
            self.avoid.SetValue(", ".join(guide.get("avoid", [])))
            said = ["reroute " + ", ".join(chosen)]
            if got["protected"]:
                said.append("keep " + ", ".join(got["protected"]))
            if guide:
                said.append(guide_text(guide))
            if got["objective"]:
                said.append(dict(minimal="change little", length="keep it short", vias="use few vias")[got["objective"]])
            if "vias" in got["limits"]:
                said.append("at most %d new vias" % got["limits"]["vias"])
            if "length_mm" in got["limits"]:
                said.append("at most %g mm longer" % got["limits"]["length_mm"])
            self.say("Understood: " + "; ".join(said) + ". Check it, then find routes.")

        self.busy("Reading your request...", lambda: bridge.call("/api/draft", dict(id=self.project, version=self.state["version"], text=text)), done)

    def search(self):
        layout = self.state["layout"]
        nets = [self.nets.GetString(i) for i in self.nets.GetCheckedItems()]
        layers = [name for name, box in self.layers.items() if box.GetValue()]
        if not nets or not layers:
            return self.tell("Choose at least one net and one layer.")
        avoid = [ref for ref in self.avoid.GetValue().replace(",", " ").split() if ref]
        data = dict(id=self.project, version=self.state["version"], nets=nets)
        if self.token:
            data["draft"] = self.token
        if len(layers) < len(self.layers) or avoid:
            data["guide"] = dict(layers=layers if len(layers) < len(self.layers) else [], avoid=avoid)

        def done(state):
            self.state, self.token = state, None
            self.offer()
            self.say("%d route%s passed. Nothing on your board has changed yet." % (len(self.shown), "" if len(self.shown) == 1 else "s"))

        self.busy("Searching. KiCad checks every route. This can take a minute...", lambda: bridge.call("/api/repair", data, timeout=1200), done)

    def decide(self, action, done):
        rid = self.shown[max(0, self.list.GetSelection())]["rid"]
        data = dict(id=self.project, version=self.state["version"], rid=rid, action=action)
        self.busy("One moment...", lambda: bridge.call("/api/decision", data), done)

    def reject(self):
        def done(state):
            self.state = state
            self.offer()
            self.say("Discarded. Your board has not changed.")
        self.decide("reject", done)

    def use(self):
        try:
            path = self.prepare(self.board)   # Refuses when the board differs from the file that was checked.
        except bridge.Problem as exc:
            return self.tell(str(exc))

        def placed(found):
            if not found.get("change"):
                return self.tell("This board file is no longer the one ManuRouter checked. Nothing was changed.")
            try:
                self.removed += bridge.place(self.board, pcbnew, found["change"])
            except bridge.Problem as exc:
                return self.tell(str(exc))
            pcbnew.Refresh()
            self.state["status"], self.used = "approved", True
            self.say("The route is on your board. Press B to refill zones, run the rules check and save. "
                     "For another change, press the ManuRouter button again after saving.")

        def approved(state):
            self.state = state
            self.busy("Placing the tracks...", lambda: bridge.call("/api/session", dict(path=path)), placed)
        self.decide("approve", approved)

    def choose_model(self):
        dialog = ModelDialog(self, self.about_model)
        dialog.ShowModal()
        dialog.Destroy()
        self.busy("Reading the settings...", lambda: (bridge.call("/api/board/%d" % self.project), bridge.call("/api/assistant", {})), self.fill)

    def leave(self, event):
        self.clock.Stop()
        event.Skip()


class ModelDialog(wx.Dialog):
    """None, one on this computer, or a service with the user's own key."""

    def __init__(self, parent, now):
        super().__init__(parent, title="Language model", size=(520, 330))
        self.now = now
        grid, whole = wx.FlexGridSizer(cols=2, hgap=8, vgap=8), wx.BoxSizer(wx.VERTICAL)
        grid.AddGrowableCol(1)
        whole.Add(wx.StaticText(self, label="Only written requests need a model. It sees your message and the names in it, never the board.\n"
                                "Leave the address empty to work without one."), 0, wx.ALL, 12)
        self.address = wx.ComboBox(self, value=now["endpoint"])
        self.name = wx.ComboBox(self, value=now["model"])
        self.key = wx.TextCtrl(self, style=wx.TE_PASSWORD)
        self.key.SetHint("saved" if now["has_key"] else "only for services that need one")
        for text, field in (("Address", self.address), ("Model", self.name), ("Key", self.key)):
            grid.Add(wx.StaticText(self, label=text), 0, wx.ALIGN_CENTER_VERTICAL)
            grid.Add(field, 1, wx.EXPAND)
        whole.Add(grid, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 12)
        self.note = wx.StaticText(self, label="Names in your message go to that address. The key is stored on this computer, readable by you only.")
        self.note.Wrap(490)
        whole.Add(self.note, 0, wx.ALL, 12)
        row = wx.BoxSizer(wx.HORIZONTAL)
        for text, action in (("Look on this computer", self.look), ("Save and test", self.test), ("Close", lambda: self.EndModal(wx.ID_OK))):
            item = wx.Button(self, label=text)
            item.Bind(wx.EVT_BUTTON, lambda _, act=action: act())
            row.Add(item, 0, wx.RIGHT, 8)
        whole.Add(row, 0, wx.LEFT | wx.BOTTOM, 12)
        self.SetSizer(whole)
        self.CentreOnParent()

    def say(self, text):
        self.note.SetLabel(text)
        self.note.Wrap(490)
        self.Layout()
        self.Update()

    def look(self):
        found = bridge.call("/api/assistant", dict(do="find"))
        if not found:
            return self.say("No model server answered. Start one, for example Ollama or LM Studio, and look again.")
        ready = [f for f in found if f["models"]]
        if not ready:
            return self.say(found[0]["name"] + " is running but has no model yet. Add one there, for example a Qwen or Gemma model of 4 to 12 "
                            "billion parameters, and look again.")
        found = ready
        self.address.Set([f["endpoint"] for f in found])
        self.address.SetValue(found[0]["endpoint"])
        self.name.Set(found[0]["models"])
        self.name.SetValue(next(iter(found[0]["models"]), ""))
        self.say("Found " + ", ".join("%s with %d models" % (f["name"], len(f["models"])) for f in found) + ".")

    def test(self):
        wait = wx.BusyCursor()
        try:
            self.say("Asking the model...")
            bridge.call("/api/assistant", dict(do="save", endpoint=self.address.GetValue().strip(), model=self.name.GetValue().strip() or None,
                                               key=self.key.GetValue() or None))
            self.say(bridge.call("/api/assistant", dict(do="test"))["message"] if self.address.GetValue().strip() else "Working without a model.")
        except (bridge.Problem, OSError) as exc:
            self.say(str(exc))
        del wait
