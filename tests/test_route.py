"""Exercise the review contract without a KiCad install, plus an optional native round trip."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "route"))
import app
import board


def track(start, end, net="A", width=100000, layer=0):
    return [net, layer, "F.Cu" if layer == 0 else "B.Cu", width, start*board.NM, 0, end*board.NM, 0]


def scene(*rows):
    return dict(tracks=list(rows), vias=[], nets=["A", "B"], locked=[], parts=[], outlines=[],
                pads=[], cu_layers=[[0, "F.Cu"], [31, "B.Cu"]], drc=dict(errors=0, connectivity=1),
                native=dict(errors=0, unconnected=0, rules=None, nets=[], shown=[]))


class CopperTest(unittest.TestCase):
    def test_split_and_reversed(self):
        a = scene(track(0, 12))
        b = scene(track(12, 8), track(0, 8))
        self.assertFalse(board.compare(a, b, ["A"])["changes"])
        with self.assertRaisesRegex(ValueError, "protected"):
            board.compare(a, b, [])

    def test_partial_overlap(self):
        result = board.compare(scene(track(0, 9)), scene(track(12, 4)), ["A"])
        self.assertEqual(result["changes"]["A"], {"added": 3, "removed": 4, "vias": 0})
        self.assertEqual(result["geometry"]["same"]["tracks"][0][3:], [4000000, 0, 9000000, 0])

    def test_layer_width_and_via_drill(self):
        for change in [track(0, 9, layer=31), track(0, 9, width=100001)]:
            result = board.compare(scene(track(0, 9)), scene(change), ["A"])
            self.assertEqual(result["changes"]["A"], {"added": 9, "removed": 9, "vias": 0})
        a, b = scene(), scene()
        a["vias"] = [["A", 0, 0, 600000, 300000, 0, 31]]
        b["vias"] = [["A", 0, 0, 600000, 300001, 0, 31]] * 2
        result = board.compare(a, b, ["A"])
        self.assertEqual(len(result["geometry"]["added"]["vias"]), 2)
        self.assertEqual(result["changes"]["A"]["vias"], 1)
        with self.assertRaisesRegex(ValueError, "protected"):
            board.compare(a, b, [])

    def test_out_of_scope_and_locks(self):
        a = scene(track(0, 1, "B"))
        with self.assertRaisesRegex(ValueError, "protected"):
            board.compare(a, scene(track(0, 2, "B")), ["A"])
        for key in ("parts", "pads", "nets", "outlines", "locked", "cu_layers"):
            with self.assertRaisesRegex(ValueError, key):
                board.compare(a, {**a, key: ["changed"]}, ["A"])
        with self.assertRaisesRegex(ValueError, "editable"):
            board.repair(b"", b"", {**a, "locked": ["A"]}, ["A"])


class WorkspaceTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.store = app.Workspace(Path(d.name) / "route.sqlite3")
        self.pcb = b"(kicad_pcb original)\n"
        with patch.object(board, "prepare", return_value=scene(track(0, 2))):
            self.pid = self.store.add("demo.kicad_pcb", self.pcb, b"{}")

    def state(self):
        return self.store.state(self.pid)

    def current_bytes(self):
        return self.store.download(self.pid, self.state()["head"], "board")[1]

    def propose(self, fail=False):
        def candidate(pcb, pro, before, names, goal):
            after = scene(track(0, 1 + before["tracks"][0][6] // board.NM))
            audit = dict(clean_pass_ep=True, native_0nm_lock_preservation=True,
                         ses_0p1um_lock_preservation=not fail, import_ses_ok=True)
            return pcb+b"+", after, dict(board.compare(before, after, names), selected=names, audit=audit)

        with patch.object(board, "repair", side_effect=candidate):
            self.store.propose(self.pid, self.state()["version"], ["A"])
        return self.state()

    def decide(self, state, action):
        self.store.decide(self.pid, state["version"], state["rid"], action)

    def test_rejection_and_stale_tab(self):
        proposal = self.propose()
        with self.assertRaises(app.Conflict):
            self.propose()
        with self.assertRaises(app.Conflict):
            self.store.download(self.pid, proposal["rid"], "board")
        self.decide(proposal, "reject")
        with self.assertRaises(app.Conflict):
            self.decide(proposal, "approve")
        self.assertEqual(self.current_bytes(), self.pcb)
        with self.assertRaises(app.Conflict):
            self.store.download(self.pid, proposal["rid"], "board")
        report = json.loads(self.store.download(self.pid, proposal["rid"], "audit")[1])
        self.assertEqual(report["status"], "rejected")

    def test_chain_rollback_survives_restart(self):
        for count in (1, 2):
            self.decide(self.propose(), "approve")
            self.assertEqual(self.current_bytes(), self.pcb+b"+"*count)
        self.store = app.Workspace(self.store.path)
        for count in (1, 0):
            self.decide(self.state(), "rollback")
            self.assertEqual(self.current_bytes(), self.pcb+b"+"*count)
        with self.assertRaises(app.Conflict):
            self.decide(self.state(), "rollback")

    def test_solver_failure_creates_no_revision(self):
        original = self.state()
        with patch.object(board, "repair", side_effect=RuntimeError("Candidate failed verification")):
            with self.assertRaisesRegex(ValueError, "No distinct verified"):
                self.store.propose(self.pid, original["version"], ["A"])
        self.assertEqual(self.state(), original)
        self.assertEqual(self.current_bytes(), self.pcb)

    def test_failed_verification_cannot_advance(self):
        with self.assertRaisesRegex(ValueError, "No distinct verified"):
            self.propose(fail=True)
        self.assertEqual(self.current_bytes(), self.pcb)

    def test_inconsistent_preview_cannot_advance(self):
        proposal = self.propose()
        report = proposal["report"]
        report["geometry"]["added"]["tracks"].clear()
        with self.store.db() as db:
            db.execute("UPDATE revision SET report=? WHERE id=?", (json.dumps(report), proposal["rid"]))
        with self.assertRaisesRegex(ValueError, "no longer matches"):
            self.decide(proposal, "approve")
        self.assertEqual(self.current_bytes(), self.pcb)


@unittest.skipUnless(os.getenv("ROUTE_TEST_BOARD"), "Requires the routed D3 0520 board and PCBWorld")
class NativeTest(unittest.TestCase):
    def test_approve_and_restore(self):
        src = Path(os.environ["ROUTE_TEST_BOARD"])
        pcb, project = src.read_bytes(), src.with_suffix(".kicad_pro").read_bytes()
        with tempfile.TemporaryDirectory() as d:
            store = app.Workspace(Path(d) / "route.sqlite3")
            pid = store.add(src.name, pcb, project)
            store.propose(pid, 1, ["/TMS"])
            candidate = store.state(pid)
            self.assertEqual(candidate["status"], "pending")
            self.assertEqual(len(candidate["report"]["protected"]), 33)
            self.assertEqual(candidate["layout"]["drc"], {"errors": 0, "connectivity": 1})
            store.decide(pid, 2, candidate["rid"], "approve")
            out = store.download(pid, candidate["rid"], "board")[1]
            self.assertNotEqual(out, pcb)
            self.assertEqual(board.prepare(out, project)["drc"], candidate["layout"]["drc"])
            store.decide(pid, 3, candidate["rid"], "rollback")
            self.assertEqual(store.download(pid, store.state(pid)["head"], "board")[1], pcb)
            self.assertEqual(src.read_bytes(), pcb)
