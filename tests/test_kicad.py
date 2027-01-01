"""KiCad project integration. Custom rules, zones, native DRC and writing back to the project."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from test_route import app, board, scene, track
from test_comparison import result
import hints
import native
import search

RULES = b"""(version 1)
# comment with (parentheses)
(rule "sense" (condition "A.NetName == 'A'") (constraint clearance (min 0.3mm)))
(rule "hv" (condition "A.NetClass == 'HV'") (constraint clearance (min 20mil)))
(rule "pair" (condition "A.NetName == 'A' && B.NetName == 'B'") (constraint clearance (min 1mm)))
(rule "width" (condition "A.NetName == 'A'") (constraint track_width (min 0.4mm)))
"""
PROJECT = json.dumps({"net_settings": {
    "classes": [{"name": "Default", "clearance": 0.2, "track_width": 0.25}, {"name": "HV", "clearance": 0.4}],
    "netclass_patterns": [{"netclass": "HV", "pattern": "B"}, {"netclass": "Default", "pattern": "A"}],
}}).encode()


def zoned(area=10, outline=4):
    """A scene with one pour and one keepout in the shape produced by board.snapshot."""
    square = [[[[0, 0], [outline, 0], [outline, outline], [0, outline]]]]
    return dict(scene(track(0, 2)),
                zones=[["k", "No routing", "", [0], True, [True, True, False, True, False], 0, [], square],
                       ["z", "Ground pour", "B", [31], False, [], 0, [200000, 1, 500000, 500000, 0, 0, 0, False], square]],
                fills=[["z", 31, area * board.NM**2, 1, square]])


class Pairs(unittest.TestCase):
    def test_pair_names(self):
        nets = ["USB_D+", "USB_D-", "CLK_P", "CLK_N", "D0P", "D0N", "+5V", "-5V", "STOP", "STON", "GND"]
        self.assertEqual(board.pairs(nets), [("CLK_P", "CLK_N"), ("D0P", "D0N"), ("USB_D+", "USB_D-")])

    def test_a_pair_pulled_apart_is_reported(self):
        mm = 10 ** 6
        line = lambda net, *way: [[net, 0, "F.Cu", mm // 5, *(int(v * mm) for v in (*a, *b))] for a, b in zip(way, way[1:])]
        scene = lambda *tracks: dict(nets=["D+", "D-"], tracks=[t for group in tracks for t in group], vias=[])
        before = scene(line("D+", (0, 0), (20, 0)), line("D-", (0, .4), (20, .4)))
        kept = scene(line("D+", (0, 0), (20, 0)), line("D-", (0, .4), (19, .4), (20, .6)))
        apart = scene(line("D+", (0, 0), (20, 0)), line("D-", (0, .4), (0, 6), (20, 6), (20, .4)))
        self.assertFalse(board.pair_changes(before, kept, ["D-"])[0]["damaged"])
        found, = board.pair_changes(before, apart, ["D-"])
        self.assertTrue(found["damaged"])
        self.assertAlmostEqual(found["skew"][1], 11.2)
        self.assertEqual(board.pair_changes(before, apart, ["GND"]), [])


class RuleHintTest(unittest.TestCase):
    def test_only_simple_clearances_reach_the_router(self):
        data, passed = hints.project(PROJECT, RULES.decode())
        self.assertEqual(passed, dict(solver=["sense", "hv"], verifier_only=["pair", "width"]))
        settings = json.loads(data)["net_settings"]
        classes = {c["name"]: c for c in settings["classes"]}
        self.assertEqual(settings["netclass_patterns"][0], dict(netclass="route_rule_0", pattern="A"))
        self.assertEqual([p["pattern"] for p in settings["netclass_patterns"]].count("A"), 1)
        self.assertEqual(classes["route_rule_0"], dict(name="route_rule_0", clearance=0.3, track_width=0.25))
        self.assertAlmostEqual(classes["HV"]["clearance"], 0.508)
        self.assertEqual(json.loads(PROJECT)["net_settings"]["classes"][1]["clearance"], 0.4)

    def test_a_smaller_rule_never_loosens_the_class(self):
        loose = b'(version 1)\n(rule "r" (condition "A.NetClass == \'HV\'") (constraint clearance (min 0.1mm)))'
        data, _ = hints.project(PROJECT, loose.decode())
        self.assertEqual(json.loads(data)["net_settings"]["classes"][1]["clearance"], 0.4)

    def test_unbalanced_file(self):
        with self.assertRaises(ValueError):
            hints.project(PROJECT, "(version 1)\n(rule broken (condition")


class RuleLoadTest(unittest.TestCase):
    """KiCad exits zero with no violations when it rejects a rule file. ManuRouter must not."""

    def check(self, probe, real=()):
        runs = []

        def fake(path):
            runs.append(path.with_suffix(".kicad_dru").read_text() if path.with_suffix(".kicad_dru").is_file() else None)
            found = probe if len(runs) == 1 else real
            return dict(violations=[dict(type="t", description=text, items=[]) for text in found],
                        unconnected_items=[], kicad_version="9.0.8")

        with tempfile.TemporaryDirectory() as d, patch.object(native, "run", side_effect=fake):
            path = board.stage(d, "b", b"(kicad_pcb)", b"{}", RULES)
            return native.check(path), runs

    def test_rejected_rule_file_fails_closed(self):
        with self.assertRaisesRegex(native.RuleError, "could not load"):
            self.check(probe=[])

    def test_loaded_rules_are_recorded(self):
        probe = [f"Track width (board setup constraints min width {native.CANARY} mm; actual 0.2 mm)"]
        outcome, runs = self.check(probe, real=["Clearance violation (rule 'sense')"])
        self.assertEqual(outcome["errors"], 1)
        self.assertEqual(outcome["rules"]["rules"], ["sense", "hv", "pair", "width"])
        self.assertEqual(outcome["rules"]["sha256"], native.digest(RULES))
        self.assertIn("__route_probe__", runs[0])
        self.assertEqual(runs[1], RULES.decode())

    def test_missing_project(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "b.kicad_pcb"
            path.write_bytes(b"(kicad_pcb)")
            with self.assertRaisesRegex(native.RuleError, "project file is missing"):
                native.check(path)


class GeometryTest(unittest.TestCase):
    def test_via_sizes_survive_the_session_name(self):
        for nm in (330200, 355600, 609600, 300000, 400000, 381000, 330201, 1, 999):
            self.assertEqual(int(float(board.eco._micrometers(nm)) * 1000), nm)
        self.assertEqual((board.eco._micrometers(300000), board.eco._micrometers(355600)), ("300", "355.6"))

    def test_outline_may_start_at_another_corner(self):
        mm = lambda *points: [[int(x * board.NM), int(y * board.NM)] for x, y in points]
        square, hole = mm((0, 0), (9, 0), (9, 9), (0, 9)), mm((2, 2), (3, 2), (3, 3))
        before, after = scene(track(0, 2)), scene(track(0, 3))
        before["outlines"] = [square, hole]
        for same in ([square[2:] + square[:2], hole], [hole, square[::-1]], [mm((0.002, 0), (9, 0), (9, 9), (0, 8.998)), hole]):
            after["outlines"] = same
            self.assertIn("A", board.compare(before, after, ["A"])["changes"])
        for other in ([square], [square, hole, hole], [mm((0, 0), (9, 0), (9, 8.98), (0, 9)), hole],
                      [mm((0, 0), (9, 9), (9, 0), (0, 9)), hole]):
            after["outlines"] = other
            with self.assertRaisesRegex(ValueError, "outlines"):
                board.compare(before, after, ["A"])

    def test_zero_length_segments_do_not_stop_a_comparison(self):
        dot = track(1, 1)
        report = board.compare(scene(track(0, 2), dot), scene(track(0, 3), dot), ["A"])
        self.assertEqual(report["changes"]["A"]["added"], 1)
        with self.assertRaisesRegex(ValueError, "protected net changed"):
            board.compare(scene(track(0, 2), track(1, 1, "B")), scene(track(0, 3)), ["A"])


class ZoneTest(unittest.TestCase):
    def test_refill_is_reported_and_definitions_are_protected(self):
        before, after = zoned(10), dict(zoned(8), tracks=[track(0, 3)])
        report = board.compare(before, after, ["A"])
        self.assertEqual(report["zones"], [dict(name="Ground pour", net="B", layer=31, before=10, after=8, islands=[1, 1])])
        self.assertEqual(report["keepouts"], 1)
        with self.assertRaisesRegex(ValueError, "zone or keepout definition"):
            board.compare(before, zoned(10, outline=5), ["A"])
        with self.assertRaisesRegex(ValueError, "zone or keepout definition"):
            board.compare(before, scene(track(0, 2)), ["A"])

    def test_boards_without_zones_keep_the_earlier_report_shape(self):
        self.assertNotIn("zones", board.compare(scene(track(0, 2)), scene(track(0, 3)), ["A"]))


class CarryOverTest(unittest.TestCase):
    """Existing boards carry violations. A repair may keep those and add none."""

    def board(self, keys=(), nets=(), unconnected=0, shorts=0, router=0):
        return dict(scene(track(0, 2)), drc=dict(errors=router, connectivity=1),
                    native=dict(errors=len(keys), unconnected=unconnected, shorts=shorts,
                                keys=[list(k) for k in keys], key_nets=[list(n) for n in nets]))

    def test_same_items_only(self):
        mask, edge = ("solder_mask_bridge", "pad1", "pad2"), ("copper_edge_clearance", "edge", "trackB")
        before = self.board([mask, mask, edge], [[], [], ["B"]], router=2)
        self.assertTrue(board.acceptable(before, self.board([mask, edge], [[], ["B"]], router=2)))
        self.assertTrue(board.acceptable(before, self.board()))
        # A third bridge on the same pads, another item, or another kind is new.
        for keys in ([mask, mask, mask], [("solder_mask_bridge", "pad1", "new")], [("clearance", "pad1", "pad2")]):
            self.assertFalse(board.acceptable(before, self.board(keys, [[]] * len(keys), router=2)))
            self.assertEqual(sum(board.objections(before, self.board(keys, [[]] * len(keys), router=2)).values()), 1)

    def test_never_carried(self):
        short = ("shorting_items", "pad1", "trackB")
        before = self.board([short], [["B"]], unconnected=1, shorts=1, router=3)
        self.assertFalse(board.acceptable(before, self.board([short], [["B"]], shorts=1, router=1)))
        self.assertFalse(board.acceptable(before, self.board(unconnected=1)))
        self.assertFalse(board.acceptable(before, self.board([], [], router=4)))
        loose = self.board()
        loose["drc"]["connectivity"] = 0.9
        self.assertFalse(board.acceptable(before, loose))

    def test_selected_nets_must_come_out_clean(self):
        edge = ("copper_edge_clearance", "edge", "trackB")
        before = self.board([edge], [["B"]], router=1)
        after = self.board([edge], [["B"]], router=1)
        self.assertTrue(board.acceptable(before, after, ["A"]))
        self.assertFalse(board.acceptable(before, after, ["A", "B"]))

    def test_loose_end_on_a_selected_net_is_unfinished(self):
        before, after = self.board(unconnected=1, router=2), self.board()
        after["native"]["loose_nets"] = ["B"]
        self.assertTrue(board.acceptable(before, after, ["A"]))
        self.assertFalse(board.acceptable(before, after, ["A", "B"]))

    def test_without_item_records_only_a_clean_board_passes(self):
        old = scene(track(0, 2))
        dirty = self.board([("clearance", "a", "b")], [[]])
        self.assertFalse(board.acceptable(old, dirty))
        self.assertFalse(board.acceptable(None, dirty))
        self.assertTrue(board.acceptable(None, scene(track(0, 2))))
        del dirty["native"]["keys"]
        self.assertFalse(board.acceptable(self.board([("clearance", "a", "b")], [[]]), dirty))

    def test_selected_nets_with_track_violations_join_every_search(self):
        flagged = scene(track(0, 2))
        flagged["native"].update(nets=[], suggested=["B"])
        self.assertEqual({scope for scope, _ in search.plan(flagged, ["A", "B"])}, {("B",), ("A", "B")})
        self.assertEqual({scope for scope, _ in search.plan(flagged, ["A"])}, {("A",)})


class ProjectTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.pcb = b"(kicad_pcb original)\n"
        self.path = board.stage(self.root / "project", "demo", self.pcb, b"{}", RULES)
        self.store = app.Workspace(self.root / "route.sqlite3")
        with patch.object(board, "prepare", return_value=scene(track(0, 2))) as prepare:
            self.pid = self.store.open(str(self.path))
            self.assertEqual(prepare.call_args.args, (self.pcb, b"{}", RULES))

    def state(self):
        return self.store.state(self.pid)

    def approve(self, errors=0):
        def candidate(pcb, pro, before, names, goal, dru=None):
            self.assertEqual(dru, RULES)
            after = scene(track(0, 3))
            after["native"]["errors"] = errors
            return pcb + b"+", after, result(before, after, names)

        with patch.object(board, "repair", side_effect=candidate):
            self.store.propose(self.pid, self.state()["version"], ["A"])
        state = self.state()
        self.store.decide(self.pid, state["version"], state["rid"], "approve")
        return self.state()

    def write(self, rid):
        self.store.apply(self.pid, self.state()["version"], rid)

    def test_write_reopen_and_restore_byte_for_byte(self):
        self.assertEqual(self.state()["source"], dict(path=str(self.path.resolve()), written=None, changed=None))
        approved = self.approve()
        self.assertEqual(self.path.read_bytes(), self.pcb)
        self.write(approved["head"])
        self.assertEqual(self.path.read_bytes(), self.pcb + b"+")
        self.assertEqual(self.state()["source"]["written"], approved["head"])
        self.store = app.Workspace(self.store.path)
        self.write(approved["original"])
        self.assertEqual(self.path.read_bytes(), self.pcb)
        self.assertEqual(self.path.with_suffix(".kicad_dru").read_bytes(), RULES)
        self.assertEqual([e["action"] for e in self.state()["history"]][:2], ["apply", "apply"])
        self.assertEqual(sorted(p.name for p in self.path.parent.iterdir()),
                         ["demo.kicad_dru", "demo.kicad_pcb", "demo.kicad_pro"])

    def test_refuses_when_the_project_changed_during_review(self):
        approved = self.approve()
        for name, data in (("demo.kicad_pcb", b"(kicad_pcb edited in KiCad)"), ("demo.kicad_pro", b'{"x": 1}'),
                           ("demo.kicad_dru", b"(version 1)")):
            target = self.path.with_name(name)
            saved = target.read_bytes()
            target.write_bytes(data)
            self.assertEqual(self.state()["source"]["changed"], name)
            with self.assertRaisesRegex(app.Conflict, name + " changed on disk"):
                self.write(approved["head"])
            self.assertEqual(target.read_bytes(), data)
            target.write_bytes(saved)
        self.path.with_suffix(".kicad_dru").unlink()
        with self.assertRaisesRegex(app.Conflict, "demo.kicad_dru changed"):
            self.write(approved["head"])
        self.assertEqual(self.path.read_bytes(), self.pcb)

    def test_refuses_while_open_in_kicad_or_pending_or_stale(self):
        approved = self.approve()
        lock = self.path.with_name("~demo.kicad_pcb.lck")
        lock.write_text("{}")
        with self.assertRaisesRegex(app.Conflict, "open in KiCad"):
            self.write(approved["head"])
        lock.unlink()
        with self.assertRaises(app.Conflict):
            self.store.apply(self.pid, approved["version"] - 1, approved["head"])
        self.store.decide(self.pid, approved["version"], approved["head"], "rollback")
        with self.assertRaisesRegex(app.Conflict, "Only the working board or the original"):
            self.write(approved["head"])
        self.assertEqual(self.path.read_bytes(), self.pcb)

    def test_candidate_failing_native_drc_never_reaches_review(self):
        before = self.state()
        with self.assertRaisesRegex(ValueError, "No distinct verified"):
            self.approve(errors=1)
        self.assertEqual(self.state(), before)
        self.assertEqual(self.path.read_bytes(), self.pcb)

    def test_stored_native_failure_blocks_approval(self):
        def candidate(pcb, pro, before, names, goal, dru=None):
            after = scene(track(0, 3))
            return pcb + b"+", after, result(before, after, names)

        with patch.object(board, "repair", side_effect=candidate):
            self.store.propose(self.pid, 1, ["A"])
        state = self.state()
        for native_result, check in ((dict(errors=0, unconnected=1), None), (None, dict(errors=2, unconnected=0))):
            with self.store.db() as db:
                data = json.loads(db.execute("SELECT scene FROM revision WHERE id=?", (state["rid"],)).fetchone()[0])
                data.pop("native", None)
                if native_result:
                    data["native"] = native_result
                db.execute("UPDATE revision SET scene=? WHERE id=?", (json.dumps(data), state["rid"]))
            # A revision stored without a native result is checked from its bytes at approval.
            with patch.object(board, "native_check", return_value=check) as late:
                with self.assertRaisesRegex(ValueError, "failed verification"):
                    self.store.decide(self.pid, state["version"], state["rid"], "approve")
                self.assertEqual(late.call_count, 0 if native_result else 1)
        self.assertEqual(self.state()["head"], state["original"])

    def test_search_retries_with_pour_connections_protected(self):
        calls = []

        def candidate(pcb, pro, before, names, goal, dru=None, spokes=False):
            calls.append((goal, spokes))
            if not spokes:
                raise ValueError("KiCad checks failed. The working board has not changed.")
            after = scene(track(0, 3 + len(calls)))
            return pcb + goal.encode(), after, dict(result(before, after, names), spokes=4)

        poured = dict(scene(track(0, 2)), fills=[["z", 31, 1, 1, []]])
        with patch.object(board, "repair", side_effect=candidate):
            pool = search.generate(self.pcb, b"{}", poured, ["A"])
            # The first rejection triggers one protected retry. Later searches start protected.
            self.assertEqual(calls, [("balanced", False), ("balanced", True), ("length", True), ("vias", True)])
            self.assertEqual([(a["result"], a.get("spokes", False)) for a in pool[0][2]["attempts"]],
                             [("native", False), ("verified", True), ("verified", True), ("verified", True)])
            calls.clear()
            # Without pours there is nothing to protect.
            with self.assertRaisesRegex(ValueError, "No distinct verified"):
                search.generate(self.pcb, b"{}", scene(track(0, 2)), ["A"])
            self.assertEqual(calls, [("balanced", False), ("length", False), ("vias", False)])

    def test_pilot_report_has_measurements_and_no_project_data(self):
        approved = self.approve()
        self.write(approved["head"])
        self.store.decide(self.pid, self.state()["version"], approved["head"], "rollback")
        self.write(approved["original"])
        text = json.dumps(self.store.pilot())
        for private in (str(self.root), "demo", '"A"', "sense", "kicad_pcb"):
            self.assertNotIn(private, text)
        (entry,) = self.store.pilot()["boards"]
        self.assertEqual((entry["from_project"], entry["custom_rules"], entry["originals_restored"]), (True, 0, 1))
        (review,) = entry["reviews"]
        self.assertEqual((review["decision"], review["candidates"], review["editable_nets"]), ("approved", 1, 1))
        self.assertEqual([a["result"] for a in review["attempts"]], ["verified", "duplicate", "duplicate"])
        self.assertTrue(all(a["seconds"] is not None for a in review["attempts"]))
        self.assertGreaterEqual(review["proposal_to_decision_s"], 0)
        self.assertEqual(review["chosen"], dict(review["chosen"], changed_nets=1, rolled_back=True, written_to_project=1))

    def test_broken_nets_are_first_reconnected_from_good_copper(self):
        calls = []

        def candidate(pcb, pro, before, names, goal, dru=None, **aids):
            calls.append((goal, sorted(aids)))
            if aids.get("keep") and not aids.get("mask"):
                raise board.Rejected({"solder_mask_bridge": 1})
            after = scene(track(0, 3 + len(calls)))
            return pcb + goal.encode(), after, result(before, after, names)

        broken = dict(scene(track(0, 2)), open_nets=["A"], mask=200000)
        broken["native"].update(keys=[], unconnected=1)
        with patch.object(board, "repair", side_effect=candidate):
            search.generate(self.pcb, b"{}", broken, ["A"])
            # The aid that rescued the first search carries over. Keeping the copper does not.
            self.assertEqual(calls, [("balanced", ["keep"]), ("balanced", ["keep", "mask"]),
                                     ("balanced", ["mask"]), ("length", ["mask"])])
            calls.clear()
            clean = scene(track(0, 2))
            clean["native"]["keys"] = []
            search.generate(self.pcb, b"{}", clean, ["A"])
            self.assertEqual(calls[0], ("balanced", []))

    def test_smallest_repair_is_recommended_unless_the_request_says_otherwise(self):
        def candidate(pcb, pro, before, names, goal, dru=None, keep=False):
            # Keeping copper changes 1 mm. Rerouting shortens the net by 1.5 mm but redraws it elsewhere.
            after = scene(track(0, 3)) if keep else scene([*track(0, 0.5)[:6], board.NM // 2, 0])
            return pcb + goal.encode(), after, dict(result(before, after, names), **({"kept": True} if keep else {}))

        broken = dict(scene(track(0, 2)), open_nets=["A"], drc=dict(errors=1, connectivity=.5))
        broken["native"].update(keys=[], unconnected=1)
        with patch.object(board, "repair", side_effect=candidate):
            for prefer, kept in ((None, True), ("length", False)):
                pool = search.generate(self.pcb, b"{}", broken, ["A"], prefer=prefer)
                (best,) = [r for _, _, r in pool if r["recommended"]]
                self.assertEqual((best.get("kept", False), best["ranked_by"]), (kept, prefer or "minimal"))

    def test_short_between_pads_is_reported_without_searching(self):
        shorted = scene(track(0, 2))
        shorted["native"].update(keys=[["shorting_items", "p1", "p2"]], shorts=1, pad_shorts=1)
        with patch.object(board, "repair", side_effect=AssertionError("must not route")):
            with self.assertRaisesRegex(search.NoRepair, "between pads"):
                search.generate(self.pcb, b"{}", shorted, ["A"])

    def test_guidance_covers_every_selected_net_and_is_validated(self):
        calls, reach = [], []

        def candidate(pcb, pro, before, names, goal, dru=None, **extra):
            calls.append((names, goal, extra.get("keep", False), extra["guide"]["layers"]))
            reach.append(extra["guide"].get("reach"))
            raise board.Rejected({"against_guidance": 2})

        two = dict(scene(track(0, 2), track(4, 6, "B")))
        two["native"]["keys"] = []
        with patch.object(board, "repair", side_effect=candidate):
            with self.assertRaisesRegex(search.NoRepair, "follows the guidance"):
                search.generate(self.pcb, b"{}", two, ["A", "B"], guide=dict(layers=["B.Cu"]))
            # First the wanted layer alone, then with longer pieces elsewhere.
            self.assertEqual(calls, [(["A", "B"], goal, False, ["B.Cu"]) for goal in ("balanced", "length", "vias") + ("balanced", "length") * 2])
            self.assertEqual(reach, [None] * 3 + [5.0] * 2 + [12.0] * 2)
            calls.clear()
            with self.assertRaises(search.NoRepair):
                search.generate(self.pcb, b"{}", dict(two, open_nets=["A"]), ["A"], guide=dict(layers=["B.Cu"]))
            self.assertTrue(calls[0][2])
        pad = ["U1", "1", "A", 10, 10, 2, 2, 0, 0, 0, 0, 10, 10, [0], 0]
        placed = dict(two, pads=[pad], parts=[["U1", 0, 0, 0, 0]])
        self.assertIsNone(board.guidance(dict(layers=["F.Cu", "B.Cu"]), placed, ["A"]))
        self.assertEqual(board.guidance(dict(avoid=["U1"], margin=0), placed, ["B"])["boxes"], [[9, 9, 11, 11]])
        for bad, reason in ((dict(layers=["In1.Cu"]), "no copper layer"), (dict(avoid=["U9"]), "no single component"),
                            (dict(avoid=["U1"]), "cannot stay away"), (dict(areas=[[0, 0, 20, 20]]), "cannot stay away"),
                            (dict(areas=[[5, 5, 1, 1]]), "two corners"), (dict(margin="1"), "not usable"), (dict(layers=["B.Cu"], reach=99), "not usable")):
            with self.assertRaisesRegex(ValueError, reason):
                board.guidance(bad, placed, ["A"])

    def test_failed_search_reports_every_attempt(self):
        with patch.object(board, "repair", side_effect=RuntimeError("PNS could not complete the native board.")):
            with self.assertRaises(search.NoRepair) as caught:
                search.generate(self.pcb, b"{}", scene(track(0, 2)), ["A"])
        self.assertEqual([a["why"] for a in caught.exception.attempts], ["unrouted"] * 3)

    def test_uploaded_board_cannot_be_written(self):
        with patch.object(board, "prepare", return_value=scene(track(0, 2))):
            pid = self.store.add("upload.kicad_pcb", self.pcb, b"{}", RULES)
        self.assertIsNone(self.store.state(pid)["source"])
        self.assertEqual(self.store.download(pid, self.store.state(pid)["head"], "rules")[1], RULES)
        with self.assertRaisesRegex(ValueError, "Use Export"):
            self.store.apply(pid, 1, self.store.state(pid)["head"])

    def test_open_requires_a_full_project(self):
        for location in ("demo.kicad_pcb", str(self.path.with_suffix(".kicad_pro")), str(self.root / "none.kicad_pcb"), "", None):
            with self.assertRaisesRegex(ValueError, "full path"):
                self.store.open(location)
        lone = self.root / "lone.kicad_pcb"
        lone.write_bytes(self.pcb)
        with self.assertRaisesRegex(ValueError, "kicad_pro file is missing"):
            self.store.open(str(lone))

    def test_required_nets_include_native_errors(self):
        flagged = scene(track(0, 2))
        flagged["native"]["nets"] = ["B"]
        with self.assertRaisesRegex(ValueError, "Missing B"):
            search.plan(flagged, ["A"])
        self.assertEqual(search.plan(flagged, ["A", "B"])[0], (("B",), "balanced"))


class MigrationTest(unittest.TestCase):
    def test_earlier_workspace_opens(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "route.sqlite3"
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE project(id INTEGER PRIMARY KEY, name TEXT, pro BLOB, head INTEGER, version INTEGER DEFAULT 0);
                CREATE TABLE revision(id INTEGER PRIMARY KEY, pid INTEGER, parent INTEGER, status TEXT,
                    pcb BLOB, scene TEXT, report TEXT, created TEXT);
                CREATE TABLE event(id INTEGER PRIMARY KEY, pid INTEGER, rid INTEGER, action TEXT, at TEXT);
            """)
            old = scene(track(0, 2))
            del old["native"]
            db.execute("INSERT INTO project VALUES(1,'old.kicad_pcb',?,1,1)", (b"{}",))
            db.execute("INSERT INTO revision VALUES(1,1,NULL,'original',?,?,NULL,'t')", (b"(kicad_pcb)", json.dumps(old)))
            db.commit()
            db.close()
            for _ in range(2):
                state = app.Workspace(path).state(1)
            self.assertIsNone(state["source"])
            self.assertFalse(state["rules"])
            self.assertIsNone(state["prior"]["native"])


@unittest.skipUnless(os.getenv("ROUTE_TEST_BOARD"), "Requires PCBWorld, KiCad 9 and D3 0520")
class NativeProject(unittest.TestCase):
    """A moved component, a ground pour and a larger clearance rule through real KiCad."""

    def test_engineering_change(self):
        sample = Path(os.environ["ROUTE_TEST_BOARD"])
        project = sample.with_suffix(".kicad_pro").read_bytes()
        with tempfile.TemporaryDirectory() as d:
            pcb, rules = board.demo_eco(sample)
            path = board.stage(Path(d) / "project", "change", pcb, project, rules)
            store = app.Workspace(Path(d) / "route.sqlite3")
            pid = store.open(str(path))
            start = store.state(pid)
            found = start["layout"]["native"]
            self.assertEqual(found["rules"]["rules"], ["photo sense clearance"])
            self.assertGreater(found["errors"], 0)
            self.assertGreater(found["unconnected"], 0)
            # The moved part leaves opens and shorts, which must be repaired. Tracks that only
            # break the new clearance rule are offered and may be left alone.
            self.assertIn("+5V", found["nets"])
            self.assertIn("/PHOTO", found["suggested"])
            self.assertFalse(set(found["nets"]) & set(found["suggested"]))
            affected = sorted(set(found["nets"]) | set(found["suggested"]) | set(start["layout"]["open_nets"]))
            self.assertEqual([z[1] for z in start["layout"]["zones"]], ["Ground pour"])

            # The pour and rule file alone make the unmoved sample invalid. It passes without the rules.
            still, _ = board.demo_eco(sample, shift=(0, 0))
            self.assertEqual(board.native_check(still, project)["errors"], 0)
            invalid = board.prepare(still, project, rules)
            self.assertGreater(invalid["native"]["errors"], 0)
            self.assertIn("photo sense clearance", invalid["native"]["shown"][0]["text"])
            audit = dict(clean_pass_ep=True, import_ses_ok=True, native_0nm_lock_preservation=True,
                         ses_0p1um_lock_preservation=True)
            self.assertFalse(board.verified(invalid, audit))
            with patch.object(board, "repair", return_value=(still, invalid, dict(audit=audit))):
                with self.assertRaisesRegex(ValueError, "No distinct verified"):
                    store.propose(pid, 1, affected)
            with self.assertRaises(native.RuleError):
                board.prepare(pcb, project, b"(version 1)\n(rule broken (condition")
            self.assertEqual(store.state(pid), start)

            store.propose(pid, 1, affected)
            review = store.state(pid)
            for choice in review["choices"]:
                checks, report = choice["checks"], choice["report"]
                self.assertEqual((checks["native"]["errors"], checks["native"]["unconnected"]), (0, 0))
                self.assertEqual(checks["native"]["rules"]["sha256"], native.digest(rules))
                self.assertEqual(report["rules"], dict(solver=["photo sense clearance"], verifier_only=[]))
                self.assertEqual([z["name"] for z in report["zones"]], ["Ground pour"])
                self.assertGreater(report["zones"][0]["after"], 0)
            store.decide(pid, review["version"], review["rid"], "approve")
            approved = store.state(pid)
            store.apply(pid, approved["version"], approved["head"])
            written = path.read_bytes()
            self.assertEqual(written, store.download(pid, approved["head"], "board")[1])

            # Reopen what is on disk as a new project and check it again from scratch.
            again = store.state(store.open(str(path)))["layout"]
            self.assertEqual(again["drc"], {"errors": 0, "connectivity": 1})
            self.assertEqual((again["native"]["errors"], again["native"]["unconnected"]), (0, 0))
            self.assertEqual(again["zones"], start["layout"]["zones"])
            self.assertEqual(again["parts"], start["layout"]["parts"])

            store.apply(pid, store.state(pid)["version"], approved["original"])
            self.assertEqual(path.read_bytes(), pcb)
            self.assertEqual(path.with_suffix(".kicad_pro").read_bytes(), project)
            self.assertEqual(path.with_suffix(".kicad_dru").read_bytes(), rules)

    def test_move_that_starves_a_thermal_relief(self):
        """Moving Q1 leads the plain search through a ground pad's spokes. KiCad rejects that."""
        sample = Path(os.environ["ROUTE_TEST_BOARD"])
        project = sample.with_suffix(".kicad_pro").read_bytes()
        pcb, rules = board.demo_eco(sample, "Q1", (-2.0, 1.2))
        before = board.prepare(pcb, project, rules)
        names = sorted(set(before["native"]["nets"]) | set(before["native"]["suggested"]) | set(before["open_nets"]))
        with self.assertRaisesRegex(ValueError, "KiCad checks failed"):
            board.repair(pcb, project, before, names, dru=rules)
        pool = search.generate(pcb, project, before, names, rules)
        attempts = pool[0][2]["attempts"]
        # Reconnecting from the good copper avoids the spokes altogether. Whole nets need the protection.
        self.assertEqual((attempts[0]["result"], attempts[0]["keep"]), ("verified", True))
        self.assertIn(("native", False), [(a["result"], a.get("spokes", False)) for a in attempts])
        self.assertIn(("verified", True), [(a["result"], a.get("spokes", False)) for a in attempts])
        kept, whole = pool[0][2], pool[1][2]
        self.assertTrue(kept["kept"] and kept["recommended"])
        self.assertLess(kept["metrics"]["removed"], whole["metrics"]["removed"] / 2)
        self.assertGreater(whole["spokes"], 0)
        for data, after, report in pool:
            self.assertEqual(sorted(report["changes"]), names)
            again = board.prepare(data, project, rules)
            self.assertEqual((again["native"]["errors"], again["native"]["unconnected"]), (0, 0))
            # The stand-in copper stays in the router's copy. Ground is identical to the input.
            ground = lambda s: sorted(map(tuple, (t for t in s["tracks"] if t[0] == "GND")))
            self.assertEqual(ground(again), ground(before))

    def test_curved_tracks_survive_a_repair_of_another_net(self):
        """The router works on straight pieces. The board the user gets keeps its curves."""
        sample = Path(os.environ["ROUTE_TEST_BOARD"])
        project = sample.with_suffix(".kicad_pro").read_bytes()
        with tempfile.TemporaryDirectory() as d:
            path = board.stage(d, "b", sample.read_bytes(), project)
            board.eco._run_py_isolated(f"""
import json, math, pcbnew as k
b = k.LoadBoard({str(path)!r})
t = max((t for t in b.GetTracks() if t.GetClass() == "PCB_TRACK" and t.GetNetname() == "/TCK"), key=lambda t: t.GetLength())
a, e = t.GetStart(), t.GetEnd()
dx, dy, n = e.x - a.x, e.y - a.y, math.hypot(e.x - a.x, e.y - a.y)
arc = k.PCB_ARC(b)
arc.SetStart(a); arc.SetEnd(e); arc.SetMid(k.VECTOR2I(int((a.x + e.x) / 2 - dy / n * 150000), int((a.y + e.y) / 2 + dx / n * 150000)))
arc.SetWidth(t.GetWidth()); arc.SetLayer(t.GetLayer()); arc.SetNet(t.GetNet())
b.Remove(t); b.Add(arc)
k.SaveBoard({str(path)!r}, b)
print(json.dumps(True))
""")
            pcb = path.read_bytes()
        before = board.prepare(pcb, project)
        self.assertEqual(len(before["arcs"]), 1)
        self.assertEqual(before["arcs"][0][0], "/TCK")
        data, after, report = board.repair(pcb, project, before, ["/TMS"])
        self.assertEqual(after["arcs"], before["arcs"])
        self.assertEqual(data.count(b"(arc\n"), pcb.count(b"(arc\n"))
        # Rerouting the curved net itself replaces the curve by straight track.
        data, after, report = board.repair(pcb, project, before, ["/TCK"])
        self.assertNotIn("arcs", after)
        change = board.difference(pcb, data)
        self.assertEqual(len(change["tracks"]) > 0, True)

    def test_guided_routing_is_judged_by_kicad(self):
        sample = Path(os.environ["ROUTE_TEST_BOARD"])
        pcb, project = sample.read_bytes(), sample.with_suffix(".kicad_pro").read_bytes()
        before = board.prepare(pcb, project)
        for data, after, report in search.generate(pcb, project, before, ["/TMS"], guide=dict(layers=["B.Cu"], avoid=["C10"])):
            added = report["geometry"]["added"]["tracks"]
            top = sum(abs(t[5] - t[3]) + abs(t[6] - t[4]) for t in added if t[1] == 0) / board.NM
            self.assertLess(top, 8)
            x, y, u, v = report["guided"]["boxes"][0]
            self.assertFalse([t for t in added for a, b in (t[3:5], t[5:7]) if x < a < u and y < b < v])
            # No trace of the temporary areas on the board the user gets.
            self.assertNotIn(board.GUIDE.encode(), data)
            self.assertNotIn("zones", board.prepare(data, project))
        # The check itself notices a track on the wrong side.
        with tempfile.TemporaryDirectory() as d:
            source = board.stage(d, "s", pcb, project)
            areas = board.guide_areas(source, board.guidance(dict(layers=["B.Cu"]), before, ["/TMS"]), ["/TMS"], None)
            bottom = [t for t in before["tracks"] if t[0] == "/TMS" and t[1] == 2]
            on = lambda layer: dict(vias=[], tracks=[[t[0], layer, *t[3:]] for t in bottom])
            self.assertEqual(board.strays(source, areas, on(2)), 0)
            self.assertGreater(board.strays(source, areas, on(0)), 0)
            # An area to avoid counts on every layer.
            t = max(bottom, key=lambda t: abs(t[4] - t[6]) + abs(t[5] - t[7]))
            x, y = (t[4] + t[6]) // 2, (t[5] + t[7]) // 2
            spot = [[[0, 2], [[x - 10**6, y - 10**6], [x + 10**6, y - 10**6], [x + 10**6, y + 10**6], [x - 10**6, y + 10**6]], True]]
            self.assertGreater(board.strays(source, spot, on(2)), 0)

    def test_pads_joined_only_by_the_pour(self):
        """Ground tracks on the pour layer are removed, so the pour is the only connection."""
        sample = Path(os.environ["ROUTE_TEST_BOARD"])
        project = sample.with_suffix(".kicad_pro").read_bytes()
        poured, _ = board.demo_eco(sample, shift=(0, 0))
        with tempfile.TemporaryDirectory() as d:
            path = board.stage(d, "pour", poured, project)
            removed = board.eco._run_py_isolated(f"""
import json, pcbnew as k
b = k.LoadBoard({str(path)!r})
held = [t for t in b.GetTracks() if t.GetNetname() == "GND" and t.GetClass() == "PCB_TRACK" and t.GetLayer() == k.B_Cu]
for t in held:
    b.Remove(t)
if not k.ZONE_FILLER(b).Fill(b.Zones()) or not k.SaveBoard({str(path)!r}, b):
    raise ValueError("Could not build the pour sample.")
print(json.dumps(len(held)))
""")
            self.assertGreater(removed, 0)
            pcb = path.read_bytes()
            before = board.prepare(pcb, project)
            self.assertTrue(board.clean(before))
            # Without the fill those pads are open, which is what the router is given.
            bare = board.stage(d, "bare", pcb, project)
            board.refill(path, bare, strip=True)
            self.assertGreater(native.check(bare)["unconnected"], 0)
            data, after, report = board.repair(pcb, project, before, ["/TMS"])
            self.assertTrue(board.verified(after, report["audit"]))
            self.assertEqual(list(report["changes"]), ["/TMS"])
            self.assertIn("GND", report["protected"])
            again = board.prepare(data, project)
            self.assertEqual((again["native"]["errors"], again["native"]["unconnected"]), (0, 0))
