"""Running on the user's own KiCad, including boards newer than the engine can open."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from test_route import board
import board_v9
import specctra_eco as eco

TEN = r'''(kicad_pcb (version 20260206) (generator "pcbnew") (layers (0 "F.Cu" signal) (2 "B.Cu" signal) (25 "Edge.Cuts" user))
 (setup (pad_to_mask_clearance 0) (tenting (front yes) (back yes)) (capping no))
 (footprint "R:R1" (layer "F.Cu") (duplicate_pad_numbers_are_jumpers no) (property "Reference" "R \"1\" (x)" (at 0 0))
  (property "Value" "10k") (fp_line (start 0 0) (end 1 1) (layer "F.SilkS")) (fp_line (start 0 0) (end 1 1) (layer "F.CrtYd"))
  (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "A B")) (pad "2" smd rect (at 2 0) (size 1 1) (layers "F.Cu")))
 (gr_text "note" (layer "F.SilkS")) (gr_rect (start 0 0) (end 9 9) (layer "Edge.Cuts")) (barcode (text "x"))
 (segment (start 0 0) (end 1 0) (width 0.2) (layer "F.Cu") (net "A B") (uuid "s1"))
 (via (at 1 0) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (capping no) (covering (front no) (back no)) (net "GND") (uuid "v1"))
 (zone (net "GND") (layer "B.Cu") (uuid "z1") (polygon (pts (xy 0 0) (xy 9 0) (xy 9 9))) (filled_polygon (layer "B.Cu") (pts (xy 0 0))))
 (zone (layer "F.Cu") (uuid "k1") (keepout (tracks not_allowed)) (polygon (pts (xy 0 0) (xy 1 0) (xy 1 1)))))'''


class ConvertTest(unittest.TestCase):
    def setUp(self):
        self.root = board_v9.parse(board_v9.convert(TEN))
        self.get = lambda name: [n for n in self.root[1:] if n[0] == name]

    def test_nets_are_numbered_consistently(self):
        table = {n[2]: n[1] for n in self.get("net")}
        self.assertEqual(set(table), {'""', '"A B"', '"GND"'})
        self.assertEqual(table['""'], "0")
        self.assertEqual(board_v9.child(self.get("segment")[0], "net"), ["net", table['"A B"']])
        self.assertEqual(board_v9.child(self.get("via")[0], "net"), ["net", table['"GND"']])
        pad = board_v9.child(self.get("footprint")[0], "pad")
        self.assertEqual(board_v9.child(pad, "net"), ["net", table['"A B"'], '"A B"'])
        pour, area = self.get("zone")
        self.assertEqual((board_v9.child(pour, "net"), board_v9.child(pour, "net_name")),
                         (["net", table['"GND"']], ["net_name", '"GND"']))
        self.assertEqual(board_v9.child(area, "net"), ["net", "0"])

    def test_routing_geometry_stays_and_newer_options_go(self):
        self.assertEqual(self.root[1], ["version", str(board_v9.FORMAT)])
        self.assertEqual((len(self.get("gr_rect")), len(self.get("gr_text")), len(self.get("barcode"))), (1, 0, 0))
        text = board_v9.dump(self.root)
        for gone in ("covering", "capping", "tenting", "duplicate_pad", "filled_polygon", "SilkS"):
            self.assertNotIn(gone, text)
        self.assertIn(r'"R \"1\" (x)"', text)
        self.assertIn("F.CrtYd", text)

    def test_older_boards_are_used_as_they_are(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "b.kicad_pcb"
            path.write_text("(kicad_pcb (version 20241229))")
            self.assertEqual(board_v9.readable(path), path)
            path.write_text(TEN)
            self.assertEqual(board_v9.readable(path).name, "b_v9.kicad_pcb")
            self.assertEqual(path.read_text(), TEN)

    def test_damaged_file(self):
        for text in ("(kicad_pcb (version 1)", "(kicad_pcb))", "(other)"):
            with self.assertRaises(ValueError):
                board_v9.convert(text)


class HostTest(unittest.TestCase):
    def test_only_routing_scripts_use_the_engine(self):
        with tempfile.TemporaryDirectory() as d:
            python = Path(d) / "Contents/Frameworks/Python.framework/Versions/Current/bin/python3"
            python.parent.mkdir(parents=True)
            python.touch()
            with patch.dict(os.environ, ROUTE_KICAD_APP=d, PYTHONPATH="/x", DYLD_LIBRARY_PATH="/y"):
                chosen, env = eco._interpreter("import json, pcbnew")
                self.assertEqual(chosen, str(python))
                self.assertFalse({"PYTHONPATH", "DYLD_LIBRARY_PATH"} & set(env))
                for code in ("import json\nimport pf_cdrr\n", "\nfrom eval.metrics import x", "from pcb_world.engine import y"):
                    self.assertNotEqual(eco._interpreter(code)[0], str(python))
                self.assertNotEqual(eco._interpreter("import pcbnew", engine=True)[0], str(python))
                python.unlink()
                with self.assertRaisesRegex(RuntimeError, "No Python found"):
                    eco._interpreter("import pcbnew")

    def test_project_file_survives_a_save(self):
        with tempfile.TemporaryDirectory() as d:
            path = board.stage(d, "b", b"", b'{"ours": 1}')
            with self.assertRaises(RuntimeError), board.project_kept(path):
                path.with_suffix(".kicad_pro").write_bytes(b"rewritten")
                raise RuntimeError
            self.assertEqual(path.with_suffix(".kicad_pro").read_bytes(), b'{"ours": 1}')
