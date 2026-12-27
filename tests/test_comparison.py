"""Tests for independent alternatives, review boundaries and measured ranking."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_route import app, board, scene, track
import search


def result(before, after, scope):
    audit = dict(clean_pass_ep=True, import_ses_ok=True, native_0nm_lock_preservation=True,
                 ses_0p1um_lock_preservation=True)
    return dict(board.compare(before, after, scope), selected=scope, audit=audit, seconds=1)


def three(pcb, pro, before, names, goal):
    size, count = {"balanced": (4, 2), "length": (3, 3), "vias": (8, 1)}[goal]
    after = scene(track(0, size))
    after["vias"] = [["A", i, 0, 300000, 150000, 0, 31] for i in range(count)]
    return pcb + goal.encode(), after, result(before, after, names)


class ComparisonTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.w = app.Workspace(Path(d.name)/"db")
        self.src = b"(kicad_pcb source)"
        self.before = dict(scene(), open_nets=["A"], drc=dict(errors=1, connectivity=.5))
        with patch.object(board, "prepare", return_value=self.before):
            self.pid = self.w.add("input.kicad_pcb", self.src, b"{}")

    def compare(self):
        with patch.object(board, "repair", side_effect=three) as calls:
            self.w.propose(self.pid, 1, ["A"])
            self.assertEqual([c.args[0] for c in calls.call_args_list], [self.src]*3)
        return self.w.state(self.pid)["choices"]

    def test_choose_alternative_and_rollback(self):
        choices = self.compare()
        self.assertEqual(len(choices), 3)
        self.assertEqual([c["report"]["recommended"] for c in choices], [False, False, True])
        first, second, third = [c["rid"] for c in choices]
        for rid in (first, second, third):
            with self.assertRaises(app.Conflict):
                self.w.download(self.pid, rid, "board")
        self.w.decide(self.pid, 2, second, "approve")
        self.assertEqual(self.w.download(self.pid, second, "board")[1], self.src+b"length")
        self.assertFalse(self.w.state(self.pid)["choices"])
        for rid in (first, third):
            audit = json.loads(self.w.download(self.pid, rid, "audit")[1])
            self.assertEqual(audit["status"], "not_selected")
            self.assertEqual(audit["decisions"][-1]["action"], "not_selected")
            with self.assertRaises(app.Conflict):
                self.w.decide(self.pid, 2, rid, "approve")
        self.w.decide(self.pid, 3, second, "rollback")
        self.assertEqual(self.w.download(self.pid, 1, "board")[1], self.src)
        with self.assertRaises(app.Conflict):
            self.w.decide(self.pid, 4, first, "approve")

    def test_reject_set(self):
        choices = self.compare()
        self.w.decide(self.pid, 2, choices[-1]["rid"], "reject")
        self.assertEqual(self.w.state(self.pid)["head"], 1)
        for c in choices:
            self.assertEqual(json.loads(self.w.download(self.pid, c["rid"], "audit")[1])["status"], "rejected")

    def test_clean_baseline_can_win(self):
        with patch.object(board, "repair", side_effect=three):
            pool = search.generate(self.src, b"{}", scene(), ["A"])
        self.assertTrue(all(r["keep"] and not r["recommended"] for _, _, r in pool))

    def test_partial_failure_and_deduplication(self):
        def solve(pcb, pro, before, names, goal):
            if goal == "length":
                raise RuntimeError("Candidate failed verification")
            out = scene(track(0, 4)) if goal == "balanced" else scene(track(0, 2), track(4, 2))
            return b"same", out, result(before, out, names)

        with patch.object(board, "repair", side_effect=solve):
            pool = search.generate(self.src, b"{}", self.before, ["A"])
        self.assertEqual(len(pool), 1)
        report = pool[0][2]
        self.assertEqual(report["goals"], ["minimal", "length", "vias"])
        self.assertEqual([a["result"] for a in report["attempts"]], ["verified", "failed", "duplicate"])

    def test_required_nets_and_scopes(self):
        with self.assertRaisesRegex(ValueError, "open connection or a short"):
            search.plan(self.before, ["B"])
        plan = search.plan(self.before, ["A", "B"])
        self.assertEqual(plan[0][0], ("A",))
        self.assertTrue(all("A" in scope and set(scope) <= {"A", "B"} for scope, _ in plan))

    def test_metrics_mismatch_blocks_approval(self):
        selected = self.compare()[1]
        selected["report"]["metrics"]["vias"] = 0
        with self.w.db() as db:
            db.execute("UPDATE revision SET report=? WHERE id=?", (json.dumps(selected["report"]), selected["rid"]))
        with self.assertRaisesRegex(ValueError, "metrics"):
            self.w.decide(self.pid, 2, selected["rid"], "approve")
        self.assertEqual(self.w.state(self.pid)["head"], 1)


@unittest.skipUnless(os.getenv("ROUTE_TEST_BOARD"), "Requires PCBWorld and D3 0520")
class NativeComparison(unittest.TestCase):
    def test_open_clock(self):
        path = Path(os.environ["ROUTE_TEST_BOARD"])
        original = path.read_bytes()
        pcb, project = board.demo_gap(path), path.with_suffix(".kicad_pro").read_bytes()
        before = board.prepare(pcb, project)
        self.assertEqual(before["open_nets"], ["/TCK"])
        pool = search.generate(pcb, project, before, ["/TCK", "/IRDA", "/TMS"])
        self.assertEqual(sum(report["recommended"] for _, _, report in pool), 1)
        self.assertEqual({g for _, _, report in pool for g in report["goals"]}, {"minimal", "length", "vias"})
        for data, scene_after, report in pool:
            self.assertTrue(board.verified(scene_after, report["audit"]))
            self.assertEqual(board.prepare(data, project)["drc"], {"errors": 0, "connectivity": 1})
            self.assertIn("/TCK", report["changes"])
        self.assertEqual(path.read_bytes(), original)
