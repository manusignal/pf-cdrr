"""Choosing a language model. Optional, private by default and never over an open connection."""
import json
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from test_route import app, board, scene, track
import assistant
import intent


class SettingsTest(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.folder = Path(d.name)
        self.store = app.Workspace(self.folder / "route.sqlite3")

    def test_works_without_and_can_be_turned_off(self):
        self.assertIsNone(self.store.assistant)
        self.store.settings.save("http://127.0.0.1:11434/v1/", "small", "")
        self.assertEqual(self.store.assistant, dict(endpoint="http://127.0.0.1:11434/v1", model="small", key=None))
        self.store.settings.save("")
        self.assertIsNone(self.store.assistant)
        (self.folder / "assistant.json").write_text("broken")
        self.assertIsNone(self.store.assistant)

    def test_key_stays_private(self):
        self.store.settings.save("https://models.example/v1", "big", "secret")
        path = self.folder / "assistant.json"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        told = self.store.settings.describe()
        self.assertEqual((told["has_key"], told["local"]), (True, False))
        self.assertNotIn("secret", json.dumps(told))
        self.assertNotIn("secret", json.dumps(self.store.pilot()))
        # The key is kept for the same address only.
        self.store.settings.save("https://models.example/v1", "other")
        self.assertEqual(self.store.assistant["key"], "secret")
        self.store.settings.save("https://elsewhere.example/v1", "other")
        self.assertIsNone(self.store.assistant["key"])

    def test_addresses(self):
        for good in ("http://localhost:1/v1", "http://192.168.1.4:8080/v1", "http://172.20.0.2/v1", "https://a.example/v1"):
            self.assertEqual(assistant.check(good), good)
        for bad in ("http://a.example/v1", "http://127.0.0.1.evil.example/v1", "ftp://127.0.0.1", "", None, "https://u:p@a.example/v1", "http://172.40.0.2/v1"):
            with self.assertRaises(ValueError):
                assistant.check(bad)

    def test_command_line_choice_wins(self):
        fixed = app.Workspace(self.folder / "other.sqlite3", dict(endpoint="http://127.0.0.1:1/v1", model="m"))
        self.assertTrue(fixed.settings.describe()["fixed"])
        with self.assertRaisesRegex(ValueError, "Restart"):
            fixed.settings.save("")

    def test_trial_request(self):
        self.store.settings.save("http://127.0.0.1:1/v1")
        def answer(role):
            return lambda text, sample, *a, **k: intent.as_draft(dict(task="reroute", missing=None, layer=["B.Cu"], names={
                "net CLK": dict(role="reroute"), "component U7": dict(role="avoid"), "net DATA": dict(role=role)}), intent.labels(text, sample), sample)
        with patch.object(intent, "ask", side_effect=answer("keep")):
            self.assertTrue(self.store.try_assistant()["works"])
        with patch.object(intent, "ask", side_effect=answer("reroute")):
            self.assertFalse(self.store.try_assistant()["works"])


if __name__ == "__main__":
    unittest.main()
