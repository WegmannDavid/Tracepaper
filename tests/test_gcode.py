"""A slicer project's G-code (SPEC.md §2.9): which files beside the project count, where each
plate's origin is, and what the viewer's parser (viewer/gcode.js) reads from one; this
needs gjs."""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tracepaper import plate as P

try:
    from test_plate import write_3mf  # run by `unittest discover tests`, which puts tests/ on the path
except ImportError:
    from tests.test_plate import write_3mf

GCODE_JS = Path(__file__).resolve().parent.parent / "tracepaper" / "viewer" / "gcode.js"

# Two layers of a 20 mm square with a rounded corner, as OrcaSlicer writes them: the start's
# purge line with absolute E, then relative E, walls, a wipe, and infill in the second layer.
GCODE = """; HEADER_BLOCK_START
; model printing time: 1m 2s; total estimated time: 3m 4s
; filament_density: 1.25
; filament_diameter: 1.75
; HEADER_BLOCK_END
; nozzle_diameter = 0.4
; FEATURE: Custom
G90
G92 E0
G1 X10 Y20 Z0.3 F5000
G1 X10 Y120 E15 ;Draw the first line
G92 E0
M83 ; use relative distances for extrusion
; CHANGE_LAYER
; Z_HEIGHT: 0.2
; LAYER_HEIGHT: 0.2
G1 E-.8 F1800
G1 X100 Y100 Z.6 F30000
G1 Z.2
G1 E.8 F1800
; FEATURE: Outer wall
; LINE_WIDTH: 0.42
G1 X120 Y100 E.7
G1 X120 Y115 E.5
G3 X115 Y120 I-5 J0 E.3
G1 X100 Y120 E.5
G1 X100 Y100 E.7
; WIPE_START
G1 X102 Y100 E-.2
; WIPE_END
; CHANGE_LAYER
; Z_HEIGHT: 0.4
; LAYER_HEIGHT: 0.2
G1 Z.8
G1 X101 Y101
G1 Z.4
; FEATURE: Sparse infill
; LINE_WIDTH: 0.45
G1 X119 Y119 E.9
G1 X101 Y119 F30000
G1 X119 Y101 E.9
"""


class GcodeBesideAProject(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_which_files_count(self):
        project = write_3mf(self.dir / "print [1].3mf", [("piece", (50, 50, 5), 10, 1)])
        for name in ("print [1].3mf.plate_2.gcode", "print [1].3mf.plate_1.gcode", "print [1].3mf.plate_x.gcode",
                     "print [1].plate_1.gcode", "other.3mf.plate_1.gcode", "print [1].3mf.plate_3.gcode.tmp"):
            (self.dir / name).write_text(GCODE)
        self.assertEqual([(n, f.name) for n, f in P.gcode_files(project)],
                         [(1, "print [1].3mf.plate_1.gcode"), (2, "print [1].3mf.plate_2.gcode")])
        self.assertEqual(P.gcode_files(self.dir / "none.3mf"), [])

    def test_each_plate_counts_from_its_own_origin(self):
        one = write_3mf(self.dir / "one.3mf", [("piece", (50, 50, 5), 10, 1)])
        self.assertEqual(P.origins(one), [(0.0, 0.0)])
        three = write_3mf(self.dir / "three.3mf", [("piece", (50, 50, 5), 10, 1)], plates=3)
        # Side by side as the slicer lays them out: a fifth of a plate apart, two in a row.
        got = P.origins(three)
        self.assertEqual([tuple(round(v, 6) for v in o) for o in got], [(0, 0), (307.2, 0), (0, -307.2)])
        self.assertEqual([p.area[:2] for p in P.read(three).plates], [(x, y) for x, y in got])
        (self.dir / "bad.3mf").write_text("not a zip")
        with self.assertRaisesRegex(ValueError, "bad.3mf is not a 3MF file"):
            P.origins(self.dir / "bad.3mf")


class ViewerReadsGcode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("gjs"):
            raise unittest.SkipTest("gjs not installed")
        prusa = (GCODE.replace("; FEATURE: ", ";TYPE:").replace("; LINE_WIDTH: ", ";WIDTH:")
                 .replace("; LAYER_HEIGHT: ", ";HEIGHT:").replace("; CHANGE_LAYER", ";LAYER_CHANGE")
                 .replace("; Z_HEIGHT: ", ";Z:"))
        script = f"""
import {{ parseGcode, layerOf }} from '{GCODE_JS.as_uri()}';
const plain = (p) => ({{ count: p.count, from: [...p.from], to: [...p.to], width: [...p.width], height: [...p.height],
  type: [...p.type], line: [...p.line], types: p.types, layers: p.layers, about: p.about, lines: p.lines.length }});
const orca = parseGcode({json.dumps(GCODE)}, [300, -50]);
print(JSON.stringify({{
  orca: plain(orca), prusa: plain(parseGcode({json.dumps(prusa)}, [300, -50])),
  layerOf: [0, 6, 7, 8].map((i) => layerOf(orca.layers, i)),
  bare: plain(parseGcode('G1 X10 Y0 E1\\nG1 X10 Y10 E2\\nG1 X0 Y10 E1.5\\nG91\\nG1 X5 E1\\n')),
  empty: plain(parseGcode('')),
  // A printer whose nozzle sits 2 mm behind where its head is said to be: among the settings, here at the end.
  offset: plain(parseGcode('G1 X10 Y0 Z0.2 E1\\n; extruder_offset = 0.5x2,0x0\\n', [100, 0])),
}}));
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harness.js"
            path.write_text(script)
            out = subprocess.run(["gjs", "-m", str(path)], capture_output=True, text=True, check=True).stdout
        cls.js = json.loads(out)

    def test_lines_laid_down(self):
        g = self.js["orca"]
        # The purge line, four straight walls and the corner's arc in pieces, two lines of infill:
        # no travel, no retraction, no wipe.
        self.assertEqual([(t["name"], t["count"]) for t in g["types"]],
                         [("Custom", 1), ("Outer wall", g["count"] - 3), ("Sparse infill", 2)])
        self.assertGreater(g["types"][1]["count"], 4 + 8)  # the arc: a quarter of a 5 mm circle, within 0.01 mm
        self.assertEqual([round(t["filament"], 6) for t in g["types"]], [15, 2.7, 1.8])
        self.assertAlmostEqual(g["about"]["filament"], 19.5)
        self.assertEqual(g["about"]["time"], "3m 4s")
        self.assertAlmostEqual(g["about"]["grams"], 19.5 * 3.141592653589793 * 0.875 ** 2 * 1.25 / 1000)

    def test_where_and_how_big(self):
        g = self.js["orca"]
        ends = lambda k: [round(v, 4) for v in g["from"][3 * k: 3 * k + 3] + g["to"][3 * k: 3 * k + 3]]  # noqa: E731
        # Moved to its plate's origin, at the middle of the bead's height.
        self.assertEqual(ends(0), [310, -30, 0.15, 310, 70, 0.15])  # before the first layer: as high as it is
        self.assertEqual(ends(1), [400, 50, 0.1, 420, 50, 0.1])
        self.assertEqual(ends(g["count"] - 1), [401, 69, 0.3, 419, 51, 0.3])
        self.assertEqual([round(w, 2) for w in (g["width"][0], g["width"][1], g["width"][-1])], [0.4, 0.42, 0.45])
        self.assertEqual([round(h, 2) for h in (g["height"][0], g["height"][1], g["height"][-1])], [0.3, 0.2, 0.2])
        self.assertEqual(g["line"][0], 10)  # "G1 X10 Y120 E15", counting the file's lines from 0
        # The arc's pieces join up, on its circle round (415, 65), counter-clockwise from (420, 65) to (415, 70).
        arc = [k for k in range(g["count"]) if g["line"][k] == 24]
        self.assertEqual(ends(arc[0])[:2], [420, 65])
        self.assertEqual(ends(arc[-1])[3:5], [415, 70])
        for a, b in zip(arc, arc[1:]):
            self.assertEqual(g["to"][3 * a: 3 * a + 3], g["from"][3 * b: 3 * b + 3])
        for k in arc:
            x, y = g["to"][3 * k: 3 * k + 2]
            self.assertAlmostEqual(((x - 415) ** 2 + (y - 65) ** 2) ** 0.5, 5, places=4)
            self.assertTrue(x >= 415 - 1e-6 and y >= 65 - 1e-6)

    def test_layers(self):
        g = self.js["orca"]
        # What comes before the slicer's first layer joins it.
        self.assertEqual(g["layers"], [{"first": 0, "z": 0.2}, {"first": g["count"] - 2, "z": 0.4}])
        self.assertEqual(self.js["layerOf"][0], 0)
        self.assertEqual(g["type"][-2:], [2, 2])

    def test_other_slicers_comments(self):
        self.assertEqual(self.js["prusa"], self.js["orca"])

    def test_without_comments(self):
        g = self.js["bare"]
        # Absolute E: the third line pulls back, so it lays nothing; then relative moves.
        self.assertEqual((g["count"], g["types"]), (3, [{"name": "Other", "count": 3, "filament": 3}]))
        self.assertEqual([round(v, 4) for v in g["to"][6:9]], [5, 10, -0.025])
        self.assertEqual(g["layers"], [{"first": 0, "z": 0}])
        self.assertEqual(self.js["empty"]["count"], 0)

    def test_where_the_filament_lands(self):
        # The slicer took the nozzle's offset off every point: the pieces are where it is added back.
        g = self.js["offset"]
        self.assertEqual([round(v, 4) for v in g["from"] + g["to"]], [100.5, 2, -0.1, 110.5, 2, 0.1])  # it comes down from z = 0 on the way


if __name__ == "__main__":
    unittest.main()
