"""A written request may propose a scope. It may never widen one or route on a guess."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_route import app, board, scene, track
from test_comparison import three
import intent
import search


def layout():
    """Four nets. R1 joins SIG and VCC, U1 touches all of them. CLK has an open connection."""
    base = scene(track(0, 2, "SIG"))
    pad = lambda ref, net: [ref, "1", net, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0, [0], 0]
    base.update(nets=["CLK", "GND", "SIG", "SIG_N", "VCC"], open_nets=["CLK"], locked=[],
                parts=[["R1", 0, 0, 0, 0], ["U1", 0, 0, 0, 0], ["C*", 0, 0, 0, 0], ["C*", 0, 0, 0, 0]],
                pads=[pad("R1", "SIG"), pad("R1", "VCC"), pad("U1", "CLK"), pad("U1", "GND"), pad("U1", "SIG_N")])
    return base


def model(**fields):
    return dict(dict(editable=[], protected=[], parts=[], objective=None, max_added_vias=None,
                     max_added_length_mm=None, questions=[]), **fields)


class ResolveTest(unittest.TestCase):
    def check(self, text, **fields):
        return intent.resolve(text, model(**fields), layout())

    def scope(self, result):
        return {item["net"]: item["because"] for item in result["editable"]}

    def test_every_net_has_a_reason(self):
        got = self.check("I moved R1. Reroute SIG and keep GND as it is. At most 2 new vias, shortest routing.",
                         editable=["SIG", "VCC"], protected=["GND"], parts=["R1"], objective="length", max_added_vias=2)
        self.assertTrue(got["ready"], got["problems"])
        self.assertEqual(self.scope(got), {
            "SIG": "named in the request", "VCC": "connects to R1, named in the request",
            "CLK": "has an open connection or a short, which must be repaired"})
        self.assertEqual((got["protected"], got["objective"], got["limits"]), (["GND"], "length", {"vias": 2}))

    def test_scope_expansion_is_left_out_and_reported(self):
        got = self.check("Reroute SIG.", editable=["SIG", "VCC", "GND"], parts=["U1"])
        self.assertEqual(set(self.scope(got)), {"SIG", "CLK"})
        self.assertEqual(sum("Left out" in note for note in got["notes"]), 2)
        # A component counts only when the request itself names it.
        got = self.check("Reroute SIG.", editable=["SIG", "GND"], parts=["U1"])
        self.assertNotIn("GND", self.scope(got))

    def test_a_longer_name_is_not_a_mention(self):
        got = self.check("Reroute SIG_N.", editable=["SIG", "SIG_N"])
        self.assertEqual(set(self.scope(got)), {"SIG_N", "CLK"})
        self.assertTrue(intent.mentions("fix /A-1 now", "/A-1"))
        self.assertFalse(intent.mentions("fix /A-10 now", "/A-1"))
        self.assertFalse(intent.mentions("fix X/A now", "/A"))

    def test_wrong_case_is_never_corrected_silently(self):
        got = self.check("Reroute sig.", editable=["SIG"])
        self.assertEqual(got["problems"], ["The request says sig. The board has SIG. Use the exact name."])
        self.assertTrue(self.check("Reroute SIG.", editable=["SIG"])["ready"])
        mixed = layout()
        mixed["nets"] = mixed["nets"] + ["sig"]
        self.assertTrue(intent.resolve("Reroute sig.", model(editable=["sig"]), mixed)["ready"])

    def test_preferences_and_limits_must_be_stated(self):
        got = self.check("Reroute SIG.", editable=["SIG"], objective="minimal", max_added_vias=2, max_added_length_mm=5)
        self.assertEqual((got["ready"], got["objective"], got["limits"], len(got["notes"])), (True, None, {}, 3))
        for text, field, value, kept in (
                ("Reroute SIG with as little disruption as possible.", "objective", "minimal", "minimal"),
                ("Reroute SIG, shortest routing.", "objective", "length", "length"),
                ("Reroute SIG with the fewest vias.", "objective", "vias", "vias"),
                ("Reroute SIG. Don't touch GND.", "objective", "minimal", None),
                ("R1 shifted a little. Reroute SIG.", "objective", "minimal", None),
                ("Reroute SIG with the fewest vias.", "objective", "length", None)):
            self.assertEqual(self.check(text, editable=["SIG"], **{field: value})["objective"], kept, text)
        for text, fields, kept in (
                ("Reroute SIG. At most two new vias.", dict(max_added_vias=2), {"vias": 2}),
                ("Reroute SIG. Add no vias.", dict(max_added_vias=0), {"vias": 0}),
                ("Reroute SIG without adding any vias.", dict(max_added_vias=0), {"vias": 0}),
                ("Reroute SIG. Up to 2.5 mm more track.", dict(max_added_length_mm=2.5), {"length_mm": 2.5}),
                ("Reroute SIG. Up to 2.5 mm more track.", dict(max_added_length_mm=2), {}),
                ("Reroute SIG on layer 2.", dict(max_added_vias=12), {})):
            self.assertEqual(self.check(text, editable=["SIG"], **fields)["limits"], kept, text)

    def test_unknown_names_block(self):
        got = self.check("Reroute SGI near R9.", editable=["SGI"], parts=["R9"])
        self.assertFalse(got["ready"])
        self.assertIn("There is no net named SGI. Closest: SIG.", got["problems"])
        self.assertIn("There is no single component named R9.", got["problems"])
        self.assertFalse(self.check("Reroute around C*.", editable=["SIG"], parts=["C*"])["ready"])

    def test_conflicts_block(self):
        got = self.check("Reroute SIG but do not touch SIG.", editable=["SIG"], protected=["SIG"])
        self.assertIn("SIG is listed both as editable and as protected.", got["problems"])
        got = self.check("Reroute SIG. Leave CLK alone.", editable=["SIG"], protected=["CLK"])
        self.assertIn("CLK has an open connection or a short and cannot stay protected.", got["problems"])
        locked = layout()
        locked["locked"] = ["SIG"]
        self.assertFalse(intent.resolve("Reroute SIG.", model(editable=["SIG"]), locked)["ready"])

    def test_questions_and_empty_requests_block(self):
        got = self.check("Fix the signal.", questions=["Which net is the signal: SIG or SIG_N?"])
        self.assertEqual((got["ready"], got["problems"]), (False, ["Unclear: Which net is the signal: SIG or SIG_N?"]))
        for text, reason in (("Fix it.", "names no net to reroute"), ("Make it better.", "does not ask for rerouting")):
            got = self.check(text)
            self.assertFalse(got["ready"])
            self.assertIn(reason, got["problems"][0])
            self.assertEqual(set(self.scope(got)), {"CLK"})

    def test_requests_for_other_work_and_whole_large_parts_block(self):
        got = self.check("Move R1 to the left.", editable=["SIG", "VCC"], parts=["R1"])
        self.assertIn("does not ask for rerouting", got["problems"][0])
        self.assertTrue(self.check("R1 moved. Please fix the routing.", editable=["SIG", "VCC"], parts=["R1"])["ready"])
        big = layout()
        pad = lambda net: ["U1", "1", net, 0, 0, 1, 1, 0, 0, 0, 0, 0, 0, [0], 0]
        more = [f"N{i}" for i in range(9)]
        big.update(nets=sorted(big["nets"] + more), pads=big["pads"] + [pad(n) for n in more])
        got = intent.resolve("Reroute the nets on U1.", model(editable=more, parts=["U1"]), big)
        self.assertEqual(got["problems"], ["U1 connects 12 nets. Name the nets to reroute."])
        got = intent.resolve("Reroute N1 and N2 on U1.", model(editable=["N1", "N2"]), big)
        self.assertEqual(set(self.scope(got)), {"N1", "N2", "CLK"})

    def test_only_questions_about_words_in_the_request_hold_a_draft(self):
        ask = lambda kind, term: dict(kind=kind, term=term, question=f"What about {term}?")
        fine = dict(editable=["SIG", "VCC"], parts=["R1"])
        text = "I moved R1. Reroute its nets."
        # R1 matches the board exactly, and "the stackup" is not in the request.
        got = self.check(text, questions=[ask("ambiguous_name", "R1"), ask("unknown_name", "the stackup")], **fine)
        self.assertTrue(got["ready"], got["problems"])
        self.assertEqual(sum("Set aside a question" in note for note in got["notes"]), 2)
        for kind, term, request in (("ambiguous_name", "the clock", "I moved R1. Reroute its nets and the clock."),
                                    ("unknown_name", "SGI", "I moved R1. Reroute its nets and SGI."),
                                    ("contradiction", "SIG", "I moved R1. Reroute SIG but leave SIG.")):
            got = intent.resolve(request, model(questions=[ask(kind, term)], **fine), layout())
            self.assertEqual(got["problems"], [f"Unclear: What about {term}?"], request)
        for bad in ([dict(kind="other", term="R1", question="?")], [dict(kind="unknown_name")], [7], "why"):
            self.assertFalse(self.check(text, questions=bad, **fine)["ready"], bad)

    def test_malformed_drafts_block(self):
        for bad in (None, [], dict(editable="SIG"), model(editable=[1]), model(max_added_vias=-1),
                    model(max_added_vias=True), model(max_added_vias=1.5), model(objective="cheapest"),
                    model(max_added_length_mm="5")):
            self.assertFalse(intent.resolve("Reroute SIG.", bad, layout())["ready"], bad)

    def test_code_finds_the_names_and_looks_up_the_nets(self):
        told = intent.facts(layout(), "I moved R1. Keep GND. Look at SIG_N.")
        self.assertEqual((told["nets_named_in_the_request"], told["components_named_in_the_request"]), (["GND", "SIG_N"], ["R1"]))
        # The model names the component only. Its nets come from the board, minus the protected one.
        got = self.check("I moved R1. Reroute it but keep SIG.", parts=["R1"], protected=["SIG"])
        self.assertEqual(self.scope(got)["VCC"], "connects to R1, named in the request")
        self.assertNotIn("SIG", self.scope(got))
        # A component the request does not mention brings in nothing.
        self.assertEqual(set(self.scope(self.check("Reroute GND.", editable=["GND"], parts=["R1"]))), {"GND", "CLK"})

    def test_every_name_needs_a_role(self):
        text = "R1 moved. Reroute SIG and keep GND."
        names = intent.labels(text, layout())
        self.assertEqual(list(names), ["component R1", "net SIG", "net GND"])
        self.assertEqual(intent.shape(names)["properties"]["names"]["required"], list(names))
        answer = dict(task="reroute", missing=None, objective=None, max_added_vias=None, max_added_length_mm=None, names={
            "component R1": dict(words="moved", role="reroute"), "net SIG": dict(words="", role="reroute"),
            "net GND": dict(words="keep", role="keep")})
        got = intent.resolve(text, intent.as_draft(answer, names, layout()), layout())
        self.assertEqual((got["ready"], set(self.scope(got)), got["protected"]), (True, {"SIG", "VCC", "CLK"}, ["GND"]))
        for change in (dict(names={}), dict(task="other"), dict(missing="Reroute"),
                       dict(names=dict(answer["names"], **{"net SIG": dict(words="", role="unclear")}))):
            got = intent.resolve(text, intent.as_draft(dict(answer, **change), names, layout()), layout())
            self.assertFalse(got["ready"], change)
        # A component to keep protects the nets on it.
        kept = dict(answer["names"], **{"component R1": dict(words="leave", role="keep")})
        self.assertEqual(intent.as_draft(dict(answer, names=kept), names, layout())["protected"], ["SIG", "VCC", "GND"])

    def test_zero_needs_its_unit_and_unknown_words_are_noticed(self):
        for text, kept in (("Reroute SIG. Do not touch GND.", {}), ("Reroute SIG, I can't afford a single extra via.", {"vias": 0}),
                           ("Reroute SIG with zero additional vias.", {"vias": 0})):
            self.assertEqual(self.check(text, editable=["SIG"], max_added_vias=0)["limits"], kept, text)
        for text in ("Reroute SIG and SIQ_7.", "Reroute SIG near R99."):
            self.assertIn("Nothing on this board is named", self.check(text, editable=["SIG"])["problems"][0])
        for text in ("Reroute SIG by 2mm, max 3 vias.", "Turned R1 by 90 degrees. Reroute SIG for the 2nd time."):
            self.assertTrue(self.check(text, editable=["SIG"])["ready"], text)
        self.assertFalse(intent.mentions("Reroute CLK/Z6.", "CLK"))
        odd = layout()
        odd["nets"] = odd["nets"] + ["/USB_D+", "P0.21"]
        self.assertTrue(intent.resolve("Reroute /USB_D+ and P0.21.", model(editable=["/USB_D+", "P0.21"]), odd)["ready"])

    def test_guidance_is_checked_against_words_and_board(self):
        names = intent.labels("Reroute SIG on the bottom, stay clear of U1.", layout())
        self.assertNotIn("avoid", intent.shape(names)["properties"]["names"]["properties"]["net SIG"]["properties"]["role"]["enum"])
        self.assertIn("avoid", intent.shape(names)["properties"]["names"]["properties"]["component U1"]["properties"]["role"]["enum"])
        far = layout()
        far["cu_layers"] = [[0, "F.Cu"], [2, "B.Cu"]]
        far["open_nets"] = []
        got = intent.resolve("Reroute SIG on the bottom layer.", model(editable=["SIG"], layers=["B.Cu"]), far)
        self.assertEqual((got["ready"], got["guide"]), (True, {"layers": ["B.Cu"]}))
        got = intent.resolve("Reroute SIG.", model(editable=["SIG"], layers=["B.Cu"]), far)
        self.assertEqual((got["guide"], len(got["notes"])), ({}, 1))
        # SIG has a pad on R1 itself.
        got = intent.resolve("Reroute SIG, stay away from R1.", model(editable=["SIG"], avoid=["R1"]), far)
        self.assertIn("cannot stay away", got["problems"][0])

    def test_other_languages_need_a_quote_from_the_request(self):
        text = "Bitte SIG neu verlegen, möglichst kurz und nur unten, höchstens eine Durchkontaktierung."
        board_ = dict(layout(), cu_layers=[[0, "F.Cu"], [2, "B.Cu"]], open_nets=[])
        draft = dict(model(editable=["SIG"], objective="length", max_added_vias=1), layers=["B.Cu"], task="reroute")
        words = dict(layer="nur unten", objective="möglichst kurz", limit="höchstens eine Durchkontaktierung")
        got = intent.resolve(text, dict(draft, words=words), board_)
        self.assertEqual((got["objective"], got["limits"], got["guide"]), ("length", {"vias": 1}, {"layers": ["B.Cu"]}))
        for fake in (None, dict(layer="only bottom", objective="as short as possible", limit="one via"), dict(layer="SIG", objective="SIG", limit="")):
            got = intent.resolve(text, dict(draft, words=fake), board_)
            self.assertEqual((got["objective"], got["limits"], got["guide"], len(got["notes"])), (None, {}, {}, 3))

    def test_a_limit_is_not_a_preference(self):
        got = self.check("Reroute SIG, at most 2 new vias.", editable=["SIG"], objective="vias", max_added_vias=2)
        self.assertEqual((got["objective"], got["limits"]), (None, {"vias": 2}))
        self.assertEqual(self.check("Reroute SIG with as few vias as possible.", editable=["SIG"], objective="vias")["objective"], "vias")

    def test_the_model_sees_names_only(self):
        told = json.dumps(intent.facts(layout()))
        self.assertIn('"R1"', told)
        self.assertNotIn("tracks", told)
        self.assertNotIn("outlines", told)

    def test_unreachable_or_rambling_model(self):
        with self.assertRaisesRegex(ValueError, "did not answer"):
            intent.ask("Reroute SIG.", layout(), "http://127.0.0.1:9/v1", timeout=2)
        with self.assertRaisesRegex(ValueError, "Describe the change"):
            intent.draft("  ", layout(), "http://127.0.0.1:9/v1")
        with self.assertRaisesRegex(ValueError, "under 2000"):
            intent.draft("x" * 2001, layout(), "http://127.0.0.1:9/v1")


class RequestFlowTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.store = app.Workspace(Path(d.name) / "db", dict(endpoint="http://model.invalid/v1", model="test-model"))
        start = layout()
        start.update(nets=["A", "B"], open_nets=["A"], pads=[], parts=[], tracks=[track(0, 2)],
                     drc=dict(errors=1, connectivity=.5))
        with patch.object(board, "prepare", return_value=start):
            self.pid = self.store.add("demo.kicad_pcb", b"(kicad_pcb x)", b"{}")

    def draft(self, text, **fields):
        with patch.object(intent, "ask", return_value=model(**fields)):
            return self.store.draft(self.pid, 1, text)

    def run_repair(self, nets, token):
        with patch.object(board, "repair", side_effect=three):
            self.store.propose(self.pid, 1, nets, token)
        return self.store.state(self.pid)

    def test_request_is_recorded_with_the_repair(self):
        drafted = self.draft("Reroute A with the fewest vias. Add at most 2 vias.", editable=["A"], objective="vias",
                             max_added_vias=2)
        self.assertEqual(self.store.state(self.pid)["version"], 1)
        state = self.run_repair(["A", "B"], drafted["token"])
        reports = [c["report"] for c in state["choices"]]
        # The three stand-in routes add 2, 3 and 1 vias. The one with 3 is over the limit.
        self.assertEqual(sorted(r["metrics"]["vias"] for r in reports), [1, 2])
        self.assertEqual([a["result"] for a in reports[0]["attempts"]][:3], ["verified", "over_limit", "verified"])
        chosen = next(r for r in reports if r["recommended"])
        self.assertEqual((chosen["metrics"]["vias"], chosen["prefer"], chosen["limits"]), (1, "vias", {"vias": 2}))
        asked = chosen["request"]
        self.assertEqual((asked["text"], asked["model"]), ("Reroute A with the fewest vias. Add at most 2 vias.", "test-model"))
        self.assertEqual((asked["added_by_reviewer"], asked["removed_by_reviewer"]), (["B"], []))
        self.store.decide(self.pid, state["version"], state["rid"], "approve")

    def test_open_questions_cannot_route(self):
        drafted = self.draft("Fix it.", questions=["Which net?"])
        self.assertFalse(drafted["ready"])
        with patch.object(board, "repair", side_effect=AssertionError("must not route")):
            with self.assertRaisesRegex(ValueError, "open questions"):
                self.store.propose(self.pid, 1, ["A"], drafted["token"])
        self.assertEqual(self.store.state(self.pid)["status"], "original")

    def test_protected_stale_and_unknown_drafts_cannot_route(self):
        drafted = self.draft("Reroute A, keep B.", editable=["A"], protected=["B"])
        with patch.object(board, "repair", side_effect=AssertionError("must not route")):
            with self.assertRaisesRegex(ValueError, "protects B"):
                self.store.propose(self.pid, 1, ["A", "B"], drafted["token"])
            with self.assertRaises(app.Conflict):
                self.store.propose(self.pid, 1, ["A"], "not-a-token")
        self.run_repair(["A"], drafted["token"])
        state = self.store.state(self.pid)
        self.store.decide(self.pid, state["version"], state["rid"], "reject")
        with self.assertRaises(app.Conflict):
            self.store.propose(self.pid, self.store.state(self.pid)["version"], ["A"], drafted["token"])

    def test_limit_that_nothing_meets(self):
        drafted = self.draft("Reroute A. Add no vias.", editable=["A"], max_added_vias=0)
        with patch.object(board, "repair", side_effect=three):
            with self.assertRaisesRegex(ValueError, "within the stated limits"):
                self.store.propose(self.pid, 1, ["A"], drafted["token"])

    def test_stored_limit_is_checked_again_at_approval(self):
        drafted = self.draft("Reroute A. Add at most 3 vias.", editable=["A"], max_added_vias=3)
        state = self.run_repair(["A"], drafted["token"])
        with self.store.db() as db:
            report = state["choices"][0]["report"]
            report["limits"] = {"vias": 0}
            db.execute("UPDATE revision SET report=? WHERE id=?", (json.dumps(report), state["choices"][0]["rid"]))
        with self.assertRaisesRegex(ValueError, "metrics or scope"):
            self.store.decide(self.pid, state["version"], state["choices"][0]["rid"], "approve")

    def test_net_named_like_a_word(self):
        """A net called A must not turn the word "a" into a misspelled name."""
        board_scene = scene(track(0, 2), track(4, 6, "B"))
        got = intent.resolve("Reroute B, just a small change.", dict(editable=["B"], protected=[], parts=[], task="reroute"), board_scene)
        self.assertEqual((got["ready"], [e["net"] for e in got["editable"]], got["problems"]), (True, ["B"], []))

    def test_one_phrase_cannot_prove_two_things(self):
        text, where = "Reroute A auf der Unterseite.", scene(track(0, 2), track(4, 6, "B"))
        draft = dict(editable=["A"], protected=[], parts=[], task="reroute", objective="minimal", layers=["B.Cu"])
        got = intent.resolve(text, dict(draft, words=dict(layer="Unterseite", objective="auf der Unterseite")), where)
        self.assertIsNone(got["objective"])
        got = intent.resolve("Reroute A, so wenig wie möglich ändern.", dict(draft, layers=[], words=dict(objective="so wenig wie möglich")), where)
        self.assertEqual(got["objective"], "minimal")

    def test_no_model_configured(self):
        plain = app.Workspace(self.store.path)
        self.assertFalse(plain.state(self.pid)["assistant"])
        with self.assertRaisesRegex(ValueError, "No language model"):
            plain.draft(self.pid, 1, "Reroute A.")
