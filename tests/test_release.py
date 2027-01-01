"""Release checks. Set ECO_TEST_BOARD to enable the routed D3 0400 regression."""
import base64
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import shutil
import subprocess
import unittest
from unittest.mock import patch

from appliance import server
import clean_router
import dsn_to_kicad
import specctra_eco as eco
from kicad_pfcdrr_plugin import pfcdrr_action_plugin as plugin

ROOT = Path(__file__).resolve().parents[1]
SAMPLE = ROOT / "examples/0400_sample.dsn"


class Crashes(unittest.TestCase):
    def test_a_crashed_script_is_repeated_and_an_error_is_not(self):
        with tempfile.TemporaryDirectory() as d:
            count = Path(d) / "count"
            script = f"""
import json, os, signal
from pathlib import Path
p = Path({str(count)!r}); n = len(p.read_text()) if p.exists() else 0; p.write_text("x" * (n + 1))
if n < 2:
    os.kill(os.getpid(), signal.SIGSEGV)
print(json.dumps(n))
"""
            self.assertEqual(eco._run_py_isolated(script), 2)
            count.unlink()
            with self.assertRaisesRegex(RuntimeError, "crashed 4 times"):
                eco._run_py_isolated(script.replace("n < 2", "True"))
            count.unlink()
            with self.assertRaisesRegex(RuntimeError, "no such net"):
                eco._run_py_isolated(script.replace("if n < 2:", "if True:").replace("os.kill(os.getpid(), signal.SIGSEGV)", "raise ValueError('no such net')"))
            self.assertEqual(len(count.read_text()), 1)


class Videos(unittest.TestCase):
    @unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
    def test_every_video_decodes(self):
        """A damaged file downloads fine and still plays nowhere."""
        root = Path(__file__).resolve().parents[1]
        videos = [*root.glob("visuals/*.mp4"), *root.glob("site/**/*.mp4")]
        self.assertTrue(videos)
        for path in videos:
            with self.subTest(path.name):
                done = subprocess.run(["ffmpeg", "-v", "error", "-i", str(path), "-f", "null", "-"], capture_output=True, text=True)
                self.assertEqual((done.returncode, done.stderr[:200]), (0, ""))


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.pcb = self.folder / "input.kicad_pcb"
        self.pro = self.pcb.with_suffix(".kicad_pro")
        self.out = self.folder / "preview.kicad_pcb"
        self.ses = self.folder / "candidate.ses"
        dsn_to_kicad.convert_dsn_to_kicad(SAMPLE, self.pcb, self.pro)

    def test_no_ignored_eco_requests(self):
        for key, value in dict(lock_existing=True, lock_nets=["GNDPWR"],
                               lock_patterns=["GND"], eco_rip_nets=["/DATA"],
                               in_ses_path=self.folder / "partial.ses").items():
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, "PNS|pns"):
                eco.run_specctra_eco(None, self.ses, engine="clean", dsn_path=SAMPLE, **{key: value})
        self.assertFalse(self.ses.exists())

    def test_clean_rejects_unsupported_dsn_wiring_before_conversion(self):
        design = self.folder / "routed.dsn"
        design.write_text(SAMPLE.read_text().replace("(wiring", "(wiring (wire (unsupported))"))
        with self.assertRaisesRegex(ValueError, "unrouted DSN"):
            eco.run_specctra_eco(None, self.ses, dsn_path=design, engine="clean")
        self.assertFalse(self.ses.exists())

    def test_existing_routes_refused(self):
        bare = self.pcb.read_text().rstrip()
        for kind in ("segment", "arc", "via"):
            self.pcb.write_text(bare[:-1] + f"({kind} (net 1)))")
            with self.subTest(kind=kind), self.assertRaisesRegex(ValueError, "unrouted"):
                clean_router.solve_clean_room(self.pcb, self.out, pro_path=self.pro)
        self.assertFalse(self.out.exists())

    def test_input_alias(self):
        original = self.pcb.read_bytes()
        with self.assertRaises(ValueError):
            eco.run_specctra_eco(self.pcb, self.pcb, engine="clean")
        self.assertEqual(original, self.pcb.read_bytes())

    def test_failed_audit_never_publishes(self):
        ok = dict(import_ses_ok=True, clean_pass_ep=True,
                  native_0nm_lock_preservation=True, ses_0p1um_lock_preservation=True)
        self.ses.write_text("previous")
        for k in ok:
            with self.subTest(key=k), self.assertRaises(RuntimeError):
                eco._publish_candidate(self.pcb, self.ses, self.pcb, self.out, {**ok, k: False})
            self.assertEqual(self.ses.read_text(), "previous")
            self.assertFalse(self.out.exists())

    def test_via_drill_and_span_are_checked(self):
        def sig(drill, bottom):
            return eco._copper_signature({"tracks": [], "vias": [["GND", 0, 0, 600000, drill, 0, bottom]]}, {"GND"})
        self.assertNotEqual(sig(300000, 31), sig(250000, 31))
        self.assertNotEqual(sig(300000, 31), sig(300000, 2))

    def test_plugin_real_cli(self):
        with patch.dict(os.environ, PFCDRR_PYTHON=sys.executable):
            result = plugin._run_clean_router_cli(ROOT, self.pcb, self.out, pro_path=self.pro,
                                                  budget_s=15, hdi_blind_vias=False, eco_intent="")
        self.assertEqual(result["edges_total"], 79)
        self.assertTrue(self.out.is_file())

    def test_plugin_timeout_keeps_input(self):
        original = self.pcb.read_bytes()
        with patch.object(plugin.subprocess, "run", side_effect=plugin.subprocess.TimeoutExpired("router", 1)):
            with self.assertRaises(plugin.subprocess.TimeoutExpired):
                plugin._run_clean_router_cli(ROOT, self.pcb, self.out, pro_path=self.pro,
                                             budget_s=1, hdi_blind_vias=False, eco_intent="")
        self.assertEqual(original, self.pcb.read_bytes())
        self.assertFalse(self.out.exists())

    def request(self, route, **kw):
        req = object.__new__(server.ApplianceHandler)
        req.path = "/api/v1/" + route
        buf = json.dumps(kw).encode()
        req.rfile = io.BytesIO(buf)
        req.headers = {"Content-Length": str(len(buf))}
        with patch.object(server, "JOBS_DIR", self.folder), patch.object(server, "_JOBS", {}), \
                patch.object(req, "_send_json") as send:
            req.do_POST()
            return send.call_args.args

    def test_preview_and_appliance(self):
        design = base64.b64encode(SAMPLE.read_bytes()).decode()
        status, plan = self.request("parse-intent", dsn_b64=design, intent="Lock GNDPWR")
        self.assertEqual(status, 200, plan)
        self.assertIn("resolved_locked_nets", plan)
        for constraints in [dict(intent="lock GND"), dict(lock_existing=True)]:
            status, body = self.request("route", dsn_b64=design, engine="clean", **constraints)
            self.assertEqual(status, 400, body)
            self.assertNotIn("download_url", body)
        status, body = self.request("route", dsn_b64=design, engine="clean")
        self.assertEqual(status, 200, body.get("error"))
        self.assertEqual(body["status"], "unverified_preview")
        self.assertTrue(body["ses_b64"])

    @unittest.skipUnless(os.environ.get("ECO_TEST_BOARD"), "requires routed 0400 and KiCad")
    def test_routed_0400(self):
        board = Path(os.environ["ECO_TEST_BOARD"]).resolve()
        original = board.read_bytes()
        args = dict(project_path=board.with_suffix(".kicad_pro"), out_pcb_path=self.out,
                    time_budget_s=15, lock_existing=True, eco_rip_nets=["/DATA"])
        with self.assertRaises(ValueError):
            eco.run_specctra_eco(board, self.ses, **args, engine="clean")
        with self.assertRaisesRegex(RuntimeError, "explicitly locked"):
            eco.run_specctra_eco(board, self.ses, **args, lock_nets=["/DATA"])
        with self.assertRaisesRegex(RuntimeError, "Unknown exact"):
            eco.run_specctra_eco(board, self.ses, **args, lock_nets=["missing-net"])
        self.assertFalse(self.out.exists())
        self.assertFalse(self.ses.exists())
        unchanged = eco.run_specctra_eco(board, self.ses, **{**args, "eco_rip_nets": []})
        self.assertEqual(unchanged["changed_since_rip"], [])
        self.assertEqual(unchanged["roundtrip_audit"]["locked_nets_checked"], 27)
        result = eco.run_specctra_eco(board, self.ses, **args)
        audit = result["roundtrip_audit"]
        self.assertTrue(audit["clean_pass_ep"])
        self.assertEqual(audit["locked_nets_checked"], 26)
        self.assertEqual(audit["locked_tracks_preserved"], 265)
        self.assertEqual(audit["locked_vias_preserved"], 33)
        self.assertEqual(result["changed_since_rip"], ["/DATA"])
        self.assertTrue(self.ses.exists() and self.out.exists())
        self.assertEqual(original, board.read_bytes())
