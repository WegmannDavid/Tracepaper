"""Machine code for a CNC machine (SPEC.md §2.14): its .tp.json, and what the viewer reads
from the code and cuts with it (viewer/cnc.js); this needs gjs."""

import json
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from tracepaper import cnc as C

CNC_JS = Path(__file__).resolve().parent.parent / "tracepaper" / "viewer" / "cnc.js"
META = {"title": "test", "stock": {"box": [0, 0, -10, 40, 30, 0]},
        "tools": {"1": {"shape": "flat", "diameter": 6}, "2": {"shape": "ball", "diameter": 8},
                  "3": {"shape": "vee", "diameter": 10, "angle": 90}}}
# A slot with the end mill, a quarter circle with the ball nose, a line with the V bit, with what
# posts write around them: a program number, comments both ways, line numbers, words that stay in force.
CODE = """%
O1000 (TEST)
N10 G21 G90 G17 ; mm, absolute
N20 T1 M6
N30 S12000 M3
N40 G0 Z5
N50 G0 X10 Y10
N60 G1 Z-2 F200
N70 X30 F600
N80 G0 Z5
N90 T2 M6
N100 G0 X10 Y20
N110 G1 Z-1
N120 G3 X20 Y30 R10
N130 G0 Z5
N140 T3 M6
N150 G0 X35 Y5
N160 G1 Z-3
N170 Y25
N180 G0 Z5
N190 G28 Z0
N200 M30
%
"""


class MachineCodeFiles(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_save_and_read(self):
        path = C.save_cnc(self.dir / "jobs" / "slot.cnc", CODE, META)
        self.assertEqual(path.read_text(), CODE)  # as it goes to the machine
        self.assertEqual(C.meta_path(path).name, "slot.cnc.tp.json")
        self.assertEqual(C.read_meta(path), META)
        self.assertEqual(sorted(f.name for f in path.parent.iterdir()), ["slot.cnc", "slot.cnc.tp.json"])
        # The model the page starts from: the block, hidden, since the page shows it cut.
        glb = C.stock_glb(path)
        self.assertEqual(glb[:4], b"glTF")
        gltf = json.loads(glb[20:20 + struct.unpack("<I", glb[12:16])[0]])
        self.assertEqual([n["name"] for n in gltf["nodes"] if "mesh" in n], ["Stock"])
        with self.assertRaisesRegex(ValueError, "saved as <name>.cnc"):
            C.save_cnc(self.dir / "slot.nc", CODE, META)

    def test_what_is_wrong_in_the_tp_json(self):
        code = self.dir / "a.cnc"
        code.write_text(CODE)
        with self.assertRaisesRegex(ValueError, "a.cnc.tp.json is missing"):
            C.read_meta(code)
        C.meta_path(code).write_text("{")
        with self.assertRaisesRegex(ValueError, "a.cnc.tp.json: "):
            C.read_meta(code)
        for change, message in (
            ({"stock": None}, '"stock" must be'),
            ({"stock": {"box": [0, 0, 0, 40, 30, -10]}}, "its z goes from 0 to -10"),
            ({"stock": {"box": [0, 0, "a", 40, 30, 0]}}, r'"stock" "box"\[2\] must be a number'),
            ({"tools": {}}, '"tools" must give each tool'),
            ({"tools": {"T1": {"shape": "flat", "diameter": 6}}}, "named by its number"),
            ({"tools": {"1": {"shape": "drill", "diameter": 6}}}, '"shape" must be one of flat, ball, vee'),
            ({"tools": {"1": {"shape": "flat", "diameter": 0}}}, '"diameter" must be more than 0'),
            ({"tools": {"1": {"shape": "vee", "diameter": 6}}}, '"angle"'),
            ({"tools": {"1": {"shape": "vee", "diameter": 6, "angle": 180}}}, "less than 180"),
        ):
            with self.assertRaisesRegex(ValueError, message):
                C.check({**META, **change})


class ViewerReadsMachineCode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which("gjs"):
            raise unittest.SkipTest("gjs not installed")
        script = f"""
import {{ parseCnc, Cut, piecesBefore, profile }} from '{CNC_JS.as_uri()}';
const plain = (m) => ({{ count: m.count, from: [...m.from], to: [...m.to], rapid: [...m.rapid], tool: [...m.tool],
  line: [...m.line], tools: m.tools, notRead: m.notRead }});
const meta = {json.dumps(META)};
const moves = parseCnc({json.dumps(CODE)});
const cut = new Cut(meta.stock, meta.tools, 81);  // a point every 0.5 mm
const at = (x, y) => cut.heights[Math.round((y - cut.y0) / cut.dy) * cut.nx + Math.round((x - cut.x0) / cut.dx)];
const probe = () => ({{ slot: at(20, 10), slotEdge: at(20, 12.5), beside: at(20, 14), slotEnd: at(32.5, 10), pastEnd: at(34, 10),
  ball: at(10, 20), ballSide: at(7, 20), vee: at(35, 15), veeSide: at(37, 15), veeEdge: at(38.5, 15), far: at(2, 28) }});
cut.run(moves, piecesBefore(moves, 9));  // the slot only
const afterSlot = probe();
cut.run(moves, moves.count);
const all = probe(), done = cut.done;
cut.run(moves, piecesBefore(moves, 9));  // back: from the uncut block again
const back = probe();
const wrong = parseCnc('T1 M6\\nG90 G0 Z5\\nG0 X5 Y5\\nG0 Z-1\\nG0 X20\\nG1 Z-12\\nG1 X25\\nT9 M6\\nG1 X30\\n');
const bad = new Cut(meta.stock, meta.tools, 81);
bad.run(wrong, wrong.count);
print(JSON.stringify({{
  moves: plain(moves), grid: [cut.nx, cut.ny, cut.dx, cut.dy], afterSlot, all, back, done,
  bad: {{ rapids: [...bad.rapidsInStock], through: [...bad.through], unknown: [...bad.unknownTools] }},
  profile: [['flat', 2.9], ['flat', 3.1], ['ball', 0], ['ball', 4], ['vee', 2], ['vee', 5.1]].map(([shape, r]) =>
    profile(Object.values(meta.tools).find((t) => t.shape === shape), r)),
  inches: plain(parseCnc('G20 G90\\nG0 X0 Y0 Z1\\nG1 Z-0.1\\nG91\\nG1 X1\\n')),
  noM6: plain(parseCnc('G90 G0 X0 Y0 Z1\\nT2\\nG1 Z0\\nT3\\nG1 X1\\n')).tool,
  cycles: plain(parseCnc('G90 G0 X0 Y0 Z5\\nG81 X10 Y10 Z-5 R1 F100\\nX20\\nG80\\nG1 X0\\nG18\\nG41 D1\\nG53 G0 Z0\\nG1 X5\\nG0 X1 Y1 Z1\\nG1 X2\\n')),
  arcs: [parseCnc('G90 G0 X10 Y0 Z0\\nG2 X0 Y-10 I-10 J0\\n'), parseCnc('G90 G0 X10 Y0 Z0\\nG3 X10 Y0 I-10 J0 Z-4\\n'),
         parseCnc('G90 G0 X10 Y0 Z0\\nG3 X0 Y10 R-10\\n')].map((m) => {{
    const r = [], n = m.count;
    for (let k = 0; k < n; k++) r.push(Math.hypot(m.to[3 * k], m.to[3 * k + 1]));
    const mid = Math.floor(n / 2) * 3 - 3;
    return {{ n, rMin: Math.min(...r), rMax: Math.max(...r), mid: [m.to[mid], m.to[mid + 1], m.to[mid + 2]], end: [...m.to.slice(-3)] }};
  }}),
}}));
"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "harness.js"
            path.write_text(script)
            run = subprocess.run(["gjs", "-m", str(path)], capture_output=True, text=True)
            if run.returncode:
                raise AssertionError(run.stderr)
        cls.js = json.loads(run.stdout)

    def test_moves(self):
        m = self.js["moves"]
        ends = lambda k: [round(v, 4) for v in m["from"][3 * k: 3 * k + 3] + m["to"][3 * k: 3 * k + 3]]  # noqa: E731
        # From where the tool's place is first known in x, y and z: the plunge, then the slot,
        # which only gives where it goes ("X30"): it moves as the line before it did.
        self.assertEqual(ends(0), [10, 10, 5, 10, 10, -2])
        self.assertEqual(ends(1), [10, 10, -2, 30, 10, -2])
        self.assertEqual((m["rapid"][:3], m["tool"][:3], m["line"][:3]), ([0, 0, 1], [1, 1, 1], [7, 8, 9]))
        self.assertEqual(m["tools"], [1, 2, 3])
        self.assertEqual(m["notRead"], [["G28", 1]])  # to the machine's own place: not followed
        # The arc with a radius: a quarter circle round (10, 30), counter-clockwise, in pieces that join.
        arc = [k for k in range(m["count"]) if m["line"][k] == 13]
        self.assertGreater(len(arc), 8)
        self.assertEqual((ends(arc[0])[:3], ends(arc[-1])[3:]), ([10, 20, -1], [20, 30, -1]))
        for k in arc:
            x, y = m["to"][3 * k: 3 * k + 2]
            self.assertAlmostEqual(((x - 10) ** 2 + (y - 30) ** 2) ** 0.5, 10, places=4)
        self.assertEqual({m["tool"][k] for k in arc}, {2})

    def test_units_tools_and_what_is_not_read(self):
        inches = self.js["inches"]
        self.assertEqual([round(v, 4) for v in inches["to"]], [0, 0, -2.54, 25.4, 0, -2.54])  # the second one relative
        self.assertEqual(self.js["noM6"], [2, 3])  # a file without M6 changes tools at T
        cycles = self.js["cycles"]
        # A drilling cycle's holes, another plane, cutter compensation and a move to the machine's
        # own place are counted, not shown; after that move, where the tool is has to be said again.
        self.assertEqual(sorted(cycles["notRead"]), [["G18", 1], ["G41", 1], ["G53", 1], ["G81", 2]])
        self.assertEqual([round(v, 4) for v in cycles["to"]], [0, 10, 5, 2, 1, 1])  # on from over the last hole
        self.assertEqual(cycles["line"], [4, 10])

    def test_arcs(self):
        quarter, helix, long_way = self.js["arcs"]
        for a in (quarter, helix):  # round the origin
            self.assertAlmostEqual(a["rMin"], 10, places=3)
            self.assertAlmostEqual(a["rMax"], 10, places=3)
        self.assertEqual([round(v, 4) for v in quarter["end"]], [0, -10, 0])  # clockwise, a quarter
        self.assertLess(quarter["mid"][1], 0)
        self.assertEqual([round(v, 4) for v in helix["end"]], [10, 0, -4])  # once round, going down
        for got, want in zip(helix["mid"], [-10, 0, -2]):  # half way round, to within a piece
            self.assertAlmostEqual(got, want, delta=0.5)
        self.assertEqual([round(v, 4) for v in long_way["end"]], [0, 10, 0])  # a negative radius: the long way round
        self.assertAlmostEqual(long_way["rMax"], 10 + 10 * 2 ** 0.5, delta=0.05)  # round (10, 10), over its far side

    def test_tool_shapes(self):
        flat_in, flat_out, ball_tip, ball_edge, vee, vee_out = self.js["profile"]
        self.assertEqual((flat_in, flat_out, ball_tip, vee_out), (0, None, 0, None))  # None: past its edge (Infinity)
        self.assertAlmostEqual(ball_edge, 4)  # a ball nose reaches its full width its radius above the tip
        self.assertAlmostEqual(vee, 2)  # 90° between the edges: as high as far out

    def test_cutting(self):
        self.assertEqual(self.js["grid"], [81, 61, 0.5, 0.5])
        near = lambda got, want: self.assertEqual({k: round(v, 3) for k, v in got.items()}, want)  # noqa: E731
        uncut = {"ball": 0, "ballSide": 0, "vee": 0, "veeSide": 0, "veeEdge": 0, "far": 0}
        slot = {"slot": -2, "slotEdge": -2, "beside": 0, "slotEnd": -2, "pastEnd": 0}
        near(self.js["afterSlot"], {**slot, **uncut})
        # The ball nose 1 mm deep: its tip there, and 3 mm to the side its curve is above the block.
        # The V bit 3 mm deep: a point at the bottom, 2 mm out 1 mm deep, and nothing past 3 mm out.
        # (The V bit also passes 1 mm from the point past the slot's end.)
        near(self.js["all"], {**slot, "pastEnd": -2, "ball": -1, "ballSide": 0, "vee": -3, "veeSide": -1, "veeEdge": 0, "far": 0})
        self.assertEqual(self.js["done"], self.js["moves"]["count"])
        near(self.js["back"], {**slot, **uncut})

    def test_what_goes_wrong(self):
        # A rapid move through the block, a cut below it, and a tool the .tp.json doesn't give: by line, from 0.
        self.assertEqual(self.js["bad"], {"rapids": [3, 4], "through": [5, 6], "unknown": [9]})


if __name__ == "__main__":
    unittest.main()
