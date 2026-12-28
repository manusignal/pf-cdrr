"""The KiCad button. What it reads, what it refuses, and what it puts on the board."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_route import app, board, scene, track

spec = importlib.util.spec_from_file_location(
    "bridge", Path(__file__).resolve().parents[1] / "kicad_manurouter_plugin/bridge.py")
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)

OLD = '''(kicad_pcb
\t(net 1 "A (x)")
\t(footprint "R"
\t\t(at 5 5 90)
\t\t(uuid "p1")
\t\t(pad "1" (at 1 1) (uuid "pad"))
\t)
\t(segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net 1) (uuid "s1"))
\t(segment (start 1 0) (end 2 0) (width 0.2) (layer "F.Cu") (net 1) (uuid "s2"))
\t(via (at 2 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1) (uuid "v1"))
)'''
NEW = OLD.replace("(net 1)", '(net "A (x)")').replace('(end 2 0) (width 0.2) (layer "F.Cu") (net "A (x)") (uuid "s2")',
                                                      '(end 1 3.3302) (width 0.2) (layer "B.Cu") (net "A (x)") (uuid "s9")')


class DifferenceTest(unittest.TestCase):
    def test_numbered_and_named_nets_compare_equal(self):
        change = board.difference(OLD.encode(), NEW.encode())
        self.assertEqual(change["remove"], ["s2"])
        self.assertEqual(change["vias"], [])
        self.assertEqual(change["tracks"], [dict(net="A (x)", layer="B.Cu", width=200000, start=[1000000, 0], end=[1000000, 3330200])])
        self.assertEqual(board.difference(OLD.encode(), OLD.encode()), dict(remove=[], tracks=[], vias=[]))

    def test_saved_positions(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "b.kicad_pcb"
            path.write_text(OLD)
            self.assertEqual(bridge.saved_state(path), dict(
                p1=[5000000, 5000000], s1=[0, 0, 1000000, 0], s2=[1000000, 0, 2000000, 0], v1=[2000000, 0]))


class PlaceTest(unittest.TestCase):
    def test_mismatch_changes_nothing(self):
        class Item:
            def __init__(self, uid, locked=False):
                self.m_Uuid, self.locked = self, locked
                self.uid = uid
            AsString = lambda self: self.uid
            IsLocked = lambda self: self.locked

        class Net:
            GetNetname = lambda self: "A"

        class Board:
            items = [Item("s1"), Item("s2", locked=True)]
            GetTracks = lambda self: self.items
            GetNetsByName = lambda self: {"A": Net()}
            def Remove(self, item):
                raise AssertionError("must not change the board")

        for change, reason in ((dict(remove=["gone"], tracks=[], vias=[]), "no longer matches"),
                               (dict(remove=["s1"], tracks=[dict(net="B")], vias=[]), "net"),
                               (dict(remove=["s2"], tracks=[], vias=[]), "locked")):
            with self.assertRaisesRegex(bridge.Problem, reason):
                bridge.place(Board(), None, change)


class SessionTest(unittest.TestCase):
    def test_same_file_same_project_until_it_changes(self):
        with tempfile.TemporaryDirectory() as d, patch.object(board, "prepare", return_value=scene(track(0, 2))):
            path = board.stage(d, "b", OLD.encode(), b"{}")
            store = app.Workspace(Path(d) / "route.sqlite3")
            first = store.session(str(path))
            self.assertEqual(first, dict(id=1, change=None))
            self.assertEqual(store.session(str(path)), first)
            with store.db() as db:
                rid = db.execute("INSERT INTO revision VALUES(NULL,1,1,'approved',?,?,NULL,'t')",
                                 (NEW.encode(), json.dumps(scene(track(0, 2))))).lastrowid
                db.execute("UPDATE project SET head=? WHERE id=1", (rid,))
            change = store.session(str(path))["change"]
            self.assertEqual((change["revision"], change["remove"], len(change["tracks"])), (rid, ["s2"], 1))
            store.apply(1, 1, rid)
            self.assertIsNone(store.session(str(path))["change"])
            path.write_text(OLD.replace("5 5", "6 5"))
            self.assertEqual(store.session(str(path)), dict(id=2, change=None))
