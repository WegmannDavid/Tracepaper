"""End-to-end test of the viewer in headless Firefox, driven over Marionette.

Skipped when Firefox isn't installed. Set TRACEPAPER_SCREENSHOT=path.png to keep a
screenshot of the viewer with a sketch on it.
"""
import base64
import json
import math
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

from tracepaper import plate
from tracepaper.cnc import save_cnc
from tracepaper.model import mark_hidden, write_glb
from tracepaper.pen import screen_size, tablet_size
from tracepaper.server import make_server
from tracepaper.sheet import PathBuilder, Sheet
from tracepaper.report import inspect
from tracepaper.views import save_plot

try:
    from test_plate import write_3mf  # run by `unittest discover tests`, which puts tests/ on the path
    from test_gcode import GCODE
except ImportError:
    from tests.test_plate import write_3mf
    from tests.test_gcode import GCODE

EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "bracket"
GEOMETRY = Path(__file__).resolve().parent / "geometry"
try:
    import OCP  # noqa: F401
    HAVE_OCP = True
except ImportError:
    HAVE_OCP = False
SVG = "{http://www.w3.org/2000/svg}"
INK = "{http://www.inkscape.org/namespaces/inkscape}"
TP = "{urn:tracepaper:0}"

PREFS = {
    "browser.shell.checkDefaultBrowser": False,
    "browser.startup.page": 0,
    "browser.startup.homepage_override.mstone": "ignore",
    "browser.aboutwelcome.enabled": False,
    "datareporting.policy.dataSubmissionEnabled": False,
    "toolkit.telemetry.reportingpolicy.firstRun": False,
    "app.update.disabledForTesting": True,
}

# Pointer helpers available to every script below.
HELPERS = """
const tp = window.tracepaper;
const stage = document.getElementById('tpv-stage');
const screen = (el, x, y) => new DOMPoint(x, y).matrixTransform(el.getScreenCTM());
const fire = (type, p, pointerType) => stage.dispatchEvent(new PointerEvent(type, {
  bubbles: true, cancelable: true, pointerId: 7, pointerType, isPrimary: true, clientX: p.x, clientY: p.y,
  button: type === 'pointermove' ? -1 : 0, buttons: type === 'pointerup' ? 0 : 1 }));
const stroke = (pts) => {
  tp.setTool('pen');
  fire('pointerdown', screen(tp.state.ref, ...pts[0]), 'pen');
  for (const p of pts.slice(1)) fire('pointermove', screen(tp.state.ref, ...p), 'pen');
  fire('pointerup', screen(tp.state.ref, ...pts[pts.length - 1]), 'pen');
};
const until = (cond, done, ms = 8000) => {
  const t0 = Date.now();
  (function check() {
    let v = null;
    try { v = cond(); } catch (e) { /* not ready yet */ }
    if (v) done(v); else if (Date.now() - t0 > ms) done(null); else setTimeout(check, 50);
  })();
};
const done = arguments[arguments.length - 1];
"""


def boxes_glb(path, boxes):
    """A .glb of named boxes, (name, (x0, y0, z0), (x1, y1, z1), (r, g, b)) in mm with z up,
    each face a mesh of its own as in CAD exports, under a root turning z up into glTF's y up."""
    data, views, accessors, meshes, materials, nodes = bytearray(), [], [], [], [], []

    def add(values, fmt, target, kind, count, **extra):
        views.append({"buffer": 0, "byteOffset": len(data), "byteLength": len(values) * struct.calcsize(fmt),
                      "target": target})
        data.extend(struct.pack(f"<{len(values)}{fmt}", *values))
        data.extend(b"\0" * (-len(data) % 4))
        accessors.append({"bufferView": len(views) - 1, "componentType": 5126 if fmt == "f" else 5123,
                          "count": count, "type": kind, **extra})
        return len(accessors) - 1

    for name, lo, hi, color in boxes:
        materials.append({"pbrMetallicRoughness": {"baseColorFactor": [*color, 1]}})
        children = []
        for axis in range(3):
            for side in (0, 1):
                u, v = [a for a in range(3) if a != axis]
                corners = []
                for cu, cv in ((0, 0), (1, 0), (1, 1), (0, 1)):
                    c = [0, 0, 0]
                    c[axis] = (lo, hi)[side][axis]
                    c[u], c[v] = (lo, hi)[cu][u], (lo, hi)[cv][v]
                    corners.append(c)
                normal = [0, 0, 0]
                normal[axis] = 1 if side else -1
                flat = [x for c in corners for x in c]
                position = add(flat, "f", 34962, "VEC3", 4, min=[min(flat[i::3]) for i in range(3)],
                               max=[max(flat[i::3]) for i in range(3)])
                normals = add(normal * 4, "f", 34962, "VEC3", 4)
                # Wound counterclockwise seen from outside, as CAD exports are: the corners go
                # round u then v, which faces +x and +z but -y.
                outward = (1 if side else -1) == (-1 if axis == 1 else 1)
                indices = add([0, 1, 2, 0, 2, 3] if outward else [0, 2, 1, 0, 3, 2], "H", 34963, "SCALAR", 6)
                meshes.append({"primitives": [{"attributes": {"POSITION": position, "NORMAL": normals},
                                               "indices": indices, "material": len(materials) - 1}]})
                nodes.append({"mesh": len(meshes) - 1})
                children.append(len(nodes) - 1)
        nodes.append({"name": name, "children": children})
    root = {"name": "assembly", "rotation": [-0.5 ** 0.5, 0, 0, 0.5 ** 0.5],
            "children": [i for i, n in enumerate(nodes) if "name" in n]}
    nodes.append(root)
    gltf = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": [len(nodes) - 1]}], "nodes": nodes,
            "meshes": meshes, "materials": materials, "accessors": accessors, "bufferViews": views,
            "buffers": [{"byteLength": len(data)}]}
    write_glb(path, gltf, bytes(data))


class FakePen:
    """A tablet that connects at once, and whose frames the test publishes itself."""
    size_mm = tablet_size(90)
    pixels = screen_size(90)
    running = False
    hub = None  # the server's, set when it is made

    def __init__(self):
        self.shown = []  # pictures sent to its screen

    def connect(self, hub):
        hub.publish_status("connected", "test tablet")

    def disconnect(self):
        self.hub.publish_status("off")

    def show(self, png, done=0):
        self.shown.append(png)
        self.done = done
        return True


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Marionette:
    """Just enough of Firefox's Marionette protocol for these tests."""

    def __init__(self, port: int, timeout: float = 30):
        deadline = time.time() + timeout
        while True:
            try:
                self.sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
                break
            except OSError:
                if time.time() > deadline:
                    raise
                time.sleep(0.2)
        self.buf = b""
        self.next_id = 0
        self._read()  # greeting

    def _read(self):
        while b":" not in self.buf:
            self.buf += self.sock.recv(65536)
        size, rest = self.buf.split(b":", 1)
        while len(rest) < int(size):
            rest += self.sock.recv(65536)
        self.buf = rest[int(size):]
        return json.loads(rest[: int(size)])

    def call(self, command: str, params=None):
        self.next_id += 1
        data = json.dumps([0, self.next_id, command, params or {}]).encode()
        self.sock.sendall(str(len(data)).encode() + b":" + data)
        while True:
            kind, msg_id, error, result = self._read()
            if kind == 1 and msg_id == self.next_id:
                if error:
                    raise RuntimeError(f"{command}: {error}")
                return result

    def run(self, script: str):
        return self.call("WebDriver:ExecuteAsyncScript", {"script": HELPERS + script, "args": []})["value"]


@unittest.skipUnless(shutil.which("firefox"), "firefox not installed")
class ViewerInFirefox(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name) / "sheets"
        cls.dir.mkdir()
        for f in [*EXAMPLE.glob("*.svg"), *EXAMPLE.glob("*.glb")]:
            if not f.name.endswith(".sketch.svg"):
                shutil.copy(f, cls.dir)
        tree = Sheet("Layer tree")
        tree.layer("Outline").path("box", PathBuilder().move(0, 0).line(40, 0).line(40, 20).line(0, 20).close())
        dims = tree.layer("Dimensions")
        dims.sublayer("Overall").linear("d-w", (0, 0), (40, 0), "40", dir="x", offset=-8)
        dims.sublayer("Details", visible=False).linear("d-h", (40, 0), (40, 20), "20", dir="y", offset=-8)
        root = tree.to_element()
        outline = root.find(f"{SVG}g[@id='layer-outline']")
        wrapper = ET.SubElement(outline, f"{SVG}g")  # an unnamed group: not a node, its named one is
        bolt = ET.SubElement(wrapper, f"{SVG}g", {f"{INK}label": "Bolt"})
        ET.SubElement(bolt, f"{SVG}circle", {"id": "bolt", "cx": "20", "cy": "10", "r": "3"})
        ET.ElementTree(root).write(cls.dir / "tree.svg", encoding="unicode")
        # A wedge, its angle dimensioned at the tip.
        wedge = Sheet("Wedge")
        wedge.layer("Outline").polyline("wedge", [(0, 0), (60, 0), (60, 35)], closed=True)
        wedge.layer("Dimensions").angular("d-tip", (0, 0), (60, 0), (60, 35), offset=30)
        wedge.save(cls.dir / "wedge.svg")
        # A floor plan in mm, as large as a house: far more than a window's pixels across.
        house = Sheet("House")
        house.layer("Outline").polyline("walls", [(0, 0), (24000, 0), (24000, 18000), (0, 18000)], closed=True)
        house.layer("Dimensions").linear("d-w", (0, 0), (24000, 0), "24000", dir="x", offset=-1500)
        house.save(cls.dir / "house.svg")
        # A sheet from elsewhere, with scripts in it and a picture from another host.
        (cls.dir / "hostile.svg").write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="20mm" viewBox="0 0 40 20" '
            'onload="document.title = \'ran onload\'"><script>document.title = "ran script";</script>'
            '<a href="javascript:document.title = \'ran link\'"><rect id="link" width="40" height="20" fill="#ccc"/></a>'
            '<image href="http://127.0.0.1:9/away.png" width="5" height="5"/></svg>')
        # A veneer 1 mm thick, and 0.5 mm under it a part whose edges must stay hidden.
        boxes_glb(cls.dir / "veneer.glb", [("veneer", (0, 0, 0), (100, 100, 1), (0.85, 0.85, 0.85)),
                                           ("under", (40, 40, -1), (60, 60, -0.5), (0.85, 0.85, 0.85))])
        # A white block with a red one sealed inside it, for slicing.
        boxes_glb(cls.dir / "core.glb", [("block", (0, 0, 0), (100, 100, 100), (0.9, 0.9, 0.9)),
                                        ("core", (20, 40, 40), (30, 60, 60), (0.9, 0.1, 0.1))])
        # The bracket again, with its screw hidden at first.
        shutil.copy(cls.dir / "bracket.glb", cls.dir / "hidden-screw.glb")
        mark_hidden(cls.dir / "hidden-screw.glb", ["screw"])
        # A slicer's project: two pieces on the plate, in the first and the second filament.
        write_3mf(cls.dir / "plate.3mf", [("left.stl", (60, 60, 10), 20, 1), ("right.stl", (180, 120, 15), 30, 2)])
        # One with the G-code of a trial slice beside it.
        write_3mf(cls.dir / "sliced.3mf", [("square.stl", (110, 110, 0.2), 20, 1)])
        (cls.dir / "sliced.3mf.plate_1.gcode").write_text(GCODE)
        # Machine code: a slot with an end mill, then a line with a V bit; and a rapid move through the block.
        save_cnc(cls.dir / "slot.cnc", "G21 G90\nT1 M6\nG0 X10 Y15 Z5\nG1 Z-2 F200\nG1 X30\nG0 Z5\nT2 M6\n"
                 "G0 X10 Y25\nG1 Z-1\nG1 X30\nG0 Z5\nG81 X5 Y5 Z-3 R1\nG80\nG0 X20 Y5 Z-1\nM30\n",
                 {"stock": {"box": [0, 0, -10, 40, 30, 0]},
                  "tools": {"1": {"shape": "flat", "diameter": 6}, "2": {"shape": "vee", "diameter": 8, "angle": 90}}})
        # A model whose parts are a single mesh each, as many programs write them: a slab and a block on it.
        single = plate._Glb()
        for name, box in (("slab", plate._box(0, 0, -2, 200, 200, 0)), ("block", plate._box(50, 50, 0, 60, 60, 10))):
            single.node(name, [single.primitive(*box, single.material("#9ca3af"))])
        (cls.dir / "single.glb").write_bytes(single.bytes())
        # Parts in a group and beside it, each in a colour of its own.
        nested = plate._Glb()
        for name, x, colour in (("a", 0, "#ff0000"), ("b", 20, "#00ff00"), ("c", 40, "#0000ff")):
            nested.node(name, [nested.primitive(*plate._box(x, 0, 0, x + 10, 10, 10), nested.material(colour))])
        nodes = nested.gltf["nodes"]
        nodes.append({"name": "group", "children": [1, 2]})
        nodes[0]["children"] = [len(nodes) - 1, 3]
        (cls.dir / "nested.glb").write_bytes(nested.bytes())
        cls.server = make_server(cls.dir / "section-A.svg", 0, FakePen())
        cls.server.pen.hub = cls.server.pen_hub
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

        profile = Path(cls.tmp.name) / "profile"
        profile.mkdir()
        port = free_port()
        prefs = {**PREFS, "marionette.port": port}
        (profile / "user.js").write_text("".join(f"user_pref({json.dumps(k)}, {json.dumps(v)});\n"
                                                 for k, v in prefs.items()))
        cls.firefox = subprocess.Popen(
            ["firefox", "--headless", "--marionette", "--no-remote", "--profile", str(profile)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            cls.m = Marionette(port)
            cls.m.call("WebDriver:NewSession", {"capabilities": {"alwaysMatch": {}}})
            cls.m.call("WebDriver:SetWindowRect", {"width": 1400, "height": 900})
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            cls.m.call("Marionette:Quit", {"flags": ["eForceQuit"]})
        except Exception:
            pass
        try:
            cls.firefox.wait(timeout=10)
        except subprocess.TimeoutExpired:
            cls.firefox.kill()
        cls.server.pen_hub.close()
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def open_viewer(self, view=None):
        """Open the server's first page, or the given view, and wait until it shows."""
        # Leave without the "unsaved changes" prompt.
        self.m.call("WebDriver:ExecuteScript", {"script": "for (const t of [window.tracepaper, window.tracepaper3d]) "
                                                          "if (t) t.state.dirty = false;",
                                                "args": []})
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.m.call("WebDriver:Navigate", {"url": f"{base}/view/{quote(view)}" if view else self.server.url})
        if view and view.endswith((".glb", ".3mf", ".cnc")):
            self.assertTrue(self.m.run("until(() => !!window.tracepaper3d?.state.model, done);"))
        else:
            self.assertTrue(self.m.run(f"until(() => window.tracepaper && tp.state.root && tp.state.name"
                                       f"{f' === {json.dumps(view)}' if view else ''}, done);"))

    def wait_for(self, condition, timeout=8):
        deadline = time.monotonic() + timeout
        while not condition():
            if time.monotonic() > deadline:
                self.fail("timed out")
            time.sleep(0.05)

    def sketch(self) -> ET.Element:
        return ET.parse(self.dir / "section-A.sketch.svg").getroot()

    def test_colour_picker(self):
        self.open_viewer()
        got = self.m.run("""
            const pick = (p) => {
              tp.setTool('pick');
              fire('pointerdown', p, 'mouse');
              fire('pointerup', p, 'mouse');
              return { color: tp.state.color, from: tp.state.colorFrom, tool: tp.state.tool };
            };
            const g = document.getElementById('d-length');
            const c = tp.A.geometry(tp.A.read(g), tp.fontSizeOf(g)).box.center;
            const dim = pick(screen(g.parentNode, c[0], c[1]));  // a dimension, by its label
            stroke([[30, 50], [35, 52]]);
            const s = tp.state.ink.lastElementChild;
            const ink = { stroke: s.getAttribute('stroke'), from: s.getAttributeNS(tp.A.TP_NS, 'color-from') };
            const e = screen(tp.state.ref, 20, 0);
            const beside = pick({ x: e.x, y: e.y + 3 });  // beside a thin outline edge: not the edge
            const edge = pick(e);  // on it: its outline's colour
            const i = screen(tp.state.ref, 20, 3);
            const inside = pick(i);  // inside the part it bounds: only hatching, which has no one colour
            tp.setTool('move');
            tp.setColor(1);
            const toolAfterColour = tp.state.tool;
            stroke([[30, 55], [35, 57]]);
            done({ dim, ink, edge, beside, inside, classes: document.querySelectorAll('#tpv-host [class=""]').length, swatch: !document.querySelector('.tpv-picked').hidden, toolAfterColour,
                   plain: tp.state.ink.lastElementChild.hasAttributeNS(tp.A.TP_NS, 'color-from') });
        """)
        # Picking returns the mouse to its tool, Move by default; the tablet's pen draws anyway.
        self.assertEqual(got["dim"], {"color": "#475569", "from": {"id": "d-length", "layer": "Dimensions"},
                                      "tool": "move"})
        self.assertEqual(got["ink"], {"stroke": "#475569", "from": "d-length"})
        self.assertEqual(got["edge"]["color"], "#1a1a1a")
        self.assertEqual(got["edge"]["from"], {"id": "cut-upright", "layer": "Outline"})
        # Exactly what is under the pointer, as in the 3D view: nothing 3 px beside the edge, nor
        # inside the part, where the outline isn't.
        self.assertEqual(got["beside"]["color"], "#475569")  # still the dimension's
        self.assertEqual((got["inside"]["color"], got["inside"]["from"]), (got["edge"]["color"], got["edge"]["from"]))  # still the edge's
        self.assertEqual(got["classes"], 0)  # asking leaves the sheet as it was
        self.assertTrue(got["swatch"])
        self.assertEqual(got["toolAfterColour"], "move")  # choosing a colour doesn't switch the mouse to Pen
        self.assertFalse(got["plain"])  # a fixed colour names no source

    def test_layer_tree(self):
        self.open_viewer("tree.svg")
        got = self.m.run("""
            const rows = () => [...document.querySelectorAll('#tpv-layers .tpv-layer')].map((r) => [
              r.querySelector('.tpv-node-name').textContent, r.querySelector('.tpv-eye').dataset.state]);
            const row = (name) => [...document.querySelectorAll('#tpv-layers .tpv-layer')]
              .find((r) => r.querySelector('.tpv-node-name').textContent === name);
            const eye = (name) => row(name).querySelector('.tpv-eye').click();
            const click = (name, keys) => row(name).querySelector('.tpv-node-name')
              .dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, ...keys }));
            const shows = (id) => { const el = document.getElementById(id);
              return el.getClientRects().length > 0 && getComputedStyle(el).visibility === 'visible'; };
            const node = (label) => [...tp.state.root.querySelectorAll('g')]
              .find((g) => g.getAttributeNS('http://www.inkscape.org/namespaces/inkscape', 'label') === label);
            const folded = rows();  // the tree starts folded
            // Its heading folds the whole tree away, and out again.
            const head = document.getElementById('tpv-tree-fold'), list = document.getElementById('tpv-layers');
            const away = [list.getClientRects().length, head.getAttribute('aria-expanded')];
            head.click();
            away.push(list.getClientRects().length, head.getAttribute('aria-expanded'));
            head.click();
            away.push(list.getClientRects().length);
            for (let t; (t = document.querySelector('#tpv-layers .tpv-twisty[aria-label^="Unfold"]'));) t.click();
            const before = rows();
            // The eye beside the heading hides everything, and shows it again.
            const top = document.getElementById('tpv-tree-eye'), states = () => rows().map((r) => r[1]);
            const whole = [top.dataset.state];
            top.click();  // partly shown: all of it
            whole.push(top.dataset.state, new Set(states()).size);
            top.click();
            whole.push(top.dataset.state, [...new Set(states())].join());
            eye('Bolt');  // then just the one node
            whole.push(top.dataset.state, shows('bolt'), shows('box'));
            top.click(); eye('Details');  // as it was
            // The node the pointer is on lights up in the drawing, and only while it is.
            row('Bolt').dispatchEvent(new PointerEvent('pointerenter'));
            const lit = [node('Bolt').classList.contains('tpv-lit'), getComputedStyle(document.getElementById('bolt')).stroke];
            document.getElementById('tpv-layers').dispatchEvent(new PointerEvent('pointerleave'));
            lit.push(node('Bolt').classList.contains('tpv-lit'), node('Bolt').hasAttribute('class'));
            eye('Dimensions');  // partly shown: shows all of it
            const all = rows();
            eye('Dimensions');  // hides all of it
            const none = { rows: rows(), width: shows('d-w') };
            eye('Overall');  // shows just that, inside the hidden layer
            const overall = { rows: rows(), width: shows('d-w'), height: shows('d-h'),
                              saved: ['Dimensions', 'Overall', 'Details'].map((l) => node(l).getAttribute('visibility')) };
            click('Bolt', { ctrlKey: true });  // only the bolt
            const bolt = { rows: rows(), box: shows('box'), bolt: shows('bolt') };
            click('Bolt', { ctrlKey: true });  // once more: everything
            const again = rows();
            click('Outline', { altKey: true });  // hides it
            const outline = rows();
            document.querySelector('.tpv-twisty:not([disabled])').click();  // fold Dimensions again
            done({ folded, before, all, none, overall, bolt, again, outline, lit, away, whole, refolded: rows() });
        """)
        self.assertEqual([r[0] for r in got["folded"]], ["Sketch", "Dimensions", "Outline"])
        self.assertEqual(got["lit"], [True, "rgb(234, 88, 12)", False, False])
        self.assertEqual(got["away"], [1, "true", 0, "false", 1])
        self.assertEqual(got["whole"], ["partial", "visible", 1, "hidden", "hidden", "partial", True, False])
        self.assertEqual(got["before"], [["Sketch", "visible"], ["Dimensions", "partial"], ["Details", "hidden"],
                                         ["Overall", "visible"], ["Outline", "visible"], ["Bolt", "visible"]])
        self.assertEqual(got["all"][1:4], [["Dimensions", "visible"], ["Details", "visible"], ["Overall", "visible"]])
        self.assertEqual(got["none"]["rows"][1:4], [["Dimensions", "hidden"], ["Details", "hidden"],
                                                    ["Overall", "hidden"]])
        self.assertFalse(got["none"]["width"])
        # A sublayer shown on its own inside its hidden layer, as the sketch file saves it.
        self.assertEqual(got["overall"]["rows"][1:4], [["Dimensions", "partial"], ["Details", "hidden"],
                                                       ["Overall", "visible"]])
        self.assertEqual((got["overall"]["width"], got["overall"]["height"]), (True, False))
        self.assertEqual(got["overall"]["saved"], ["hidden", "visible", None])
        self.assertEqual(got["bolt"]["rows"], [["Sketch", "hidden"], ["Dimensions", "hidden"], ["Details", "hidden"],
                                               ["Overall", "hidden"], ["Outline", "partial"], ["Bolt", "visible"]])
        self.assertEqual((got["bolt"]["box"], got["bolt"]["bolt"]), (False, True))
        self.assertEqual({state for _, state in got["again"]}, {"visible"})
        self.assertEqual(got["outline"][4:], [["Outline", "hidden"], ["Bolt", "hidden"]])
        self.assertEqual([r[0] for r in got["refolded"]], ["Sketch", "Dimensions", "Outline", "Bolt"])

    def test_a_sheet_as_large_as_a_house_fits_the_window(self):
        self.open_viewer("house.svg")
        got = self.m.run("""
            const r = stage.getBoundingClientRect();
            const box = () => {  // the sheet's margins in the window
              const { s, x, y } = tp.state.cam, w = tp.state.root.width.baseVal.value, h = tp.state.root.height.baseVal.value;
              return [x, y, r.width - x - w * s, r.height - y - h * s].map((v) => Math.round(v * 100) / 100);
            };
            const out = { opened: box(), s: tp.state.cam.s };
            const wheel = (deltaY) => stage.dispatchEvent(new WheelEvent('wheel', { deltaY, bubbles: true, cancelable: true,
              clientX: r.left + r.width / 2, clientY: r.top + r.height / 2 }));
            wheel(300);
            out.further = tp.state.cam.s;
            for (let i = 0; i < 40; i++) wheel(1000);
            out.least = tp.state.cam.s;
            document.getElementById('tpv-fit').click();
            out.fitted = [box(), tp.state.cam.s];
            done(out);
        """)
        self.assertLess(got["s"], 0.05)  # below the least zoom of a sheet the size of a part
        self.assertGreaterEqual(min(got["opened"]), 31)  # the whole sheet, within the window's margin
        self.assertLess(min(got["opened"]), 33)
        self.assertLess(got["further"], got["s"])  # and out from there, to sketch beside it
        self.assertAlmostEqual(got["least"], got["s"] / 4)
        self.assertEqual(got["fitted"], [got["opened"], got["s"]])

    def test_a_sheet_runs_no_script(self):
        # Neither in the viewer's page, which also loads nothing from another host for it,
        self.open_viewer("hostile.svg")
        got = self.m.run("""
            const blocked = [];
            document.addEventListener('securitypolicyviolation', (e) => blocked.push(e.effectiveDirective));
            const title = document.title;
            const link = document.querySelector('#link'), image = tp.state.root.querySelector('image');
            image.after(image.cloneNode());  // asks for the picture again, now that we listen
            link.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window }));
            setTimeout(() => done({ same: document.title === title, title: document.title, blocked: [...new Set(blocked)].sort(),
                                    drawn: !!link }), 300);
        """)
        self.assertTrue(got["same"], got["title"])
        self.assertTrue(got["drawn"])
        self.assertIn("img-src", got["blocked"])
        # nor opened as a file in a tab of its own, where it would be a document of the viewer's.
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.m.call("WebDriver:Navigate", {"url": f"{base}/api/file/hostile.svg"})
        time.sleep(0.5)
        title = self.m.call("WebDriver:ExecuteScript", {"script": "return document.title;", "args": []})["value"]
        self.assertEqual(title, "")

    def test_lines_keep_their_width_on_screen(self):
        self.open_viewer("tree.svg")
        self.m.run("tp.setLayerVisible('Dimensions', false); done(true);")

        def thickness(zoom):
            """Zoom about the top of the bolt's circle, then how many pixels its line covers there."""
            at = self.m.run(f"""
                const p = screen(tp.state.ref, 20, 13);
                stage.dispatchEvent(new WheelEvent('wheel', {{ deltaY: {-math.log(zoom) / 0.0015}, bubbles: true,
                                                               cancelable: true, clientX: p.x, clientY: p.y }}));
                requestAnimationFrame(() => requestAnimationFrame(() => {{
                  const q = screen(tp.state.ref, 20, 13);
                  done([Math.round(q.x), Math.round(q.y)]);
                }}));
            """)
            png = self.m.call("WebDriver:TakeScreenshot", {"full": False, "hash": False})["value"]
            return self.m.run(f"""
                const img = new Image();
                img.src = 'data:image/png;base64,{png}';
                img.decode().then(() => {{
                  const c = Object.assign(document.createElement('canvas'), {{ width: img.width, height: img.height }});
                  const ctx = c.getContext('2d');
                  ctx.drawImage(img, 0, 0);
                  const d = ctx.getImageData({at[0]}, {at[1]} - 12, 1, 25).data;
                  let dark = 0;
                  for (let i = 0; i < d.length; i += 4) dark += d[i] + d[i + 1] + d[i + 2] < 384;
                  done(dark);
                }});
            """)

        # The circle doesn't give its width, nor say it's on screen: the Outline's 1.5 pixels.
        near, close = thickness(1), thickness(20)
        self.assertTrue(1 <= near <= 3, near)
        self.assertLessEqual(abs(close - near), 1)

    def test_machine_code(self):
        self.open_viewer("slot.cnc")
        got = self.m.run("""
            const t = window.tracepaper3d, $ = (id) => document.getElementById(id);
            const row = (name) => [...document.querySelectorAll('#tpv-layers .tpv-layer')].find(
              (r) => r.querySelector('.tpv-node-name').textContent === name);
            const rows = () => [...document.querySelectorAll('#tpv-layers .tpv-layer')].map((r) => [
              r.querySelector('.tpv-node-name').textContent, r.querySelector('.tpv-eye').dataset.state]);
            const view = () => t.cnc.view;
            const at = (x, y) => { const c = view().cut; return c.heights[Math.round((y - c.y0) / c.dy) * c.nx + Math.round((x - c.x0) / c.dx)]; };
            const shown = () => ({ line: $('tpv-cnc-line').value, max: $('tpv-cnc-line').max,
              now: document.querySelector('#tpv-cnc-source .now')?.textContent.trim() ?? null, tool: $('tpv-cnc-tool').textContent,
              warnings: [...document.querySelectorAll('#tpv-cnc-warnings p')].map((p) => p.textContent),
              slot: at(20, 15), vee: at(20, 25), drawn: view().paths.map((p) => p.object.geometry.drawRange.count / 2),
              toolAt: view().tool.children.map((o) => o.position.toArray()) });
            (async () => {
              await t.ready;
              const out = { rows: rows(), panel: $('tpv-cnc').hidden, all: shown(), block: view().block.visible,
                            upright: [t.controls.upright, $('tpv-upright').getAttribute('aria-pressed')] };
              $('tpv-cnc-line').value = 5;  // the slot only
              $('tpv-cnc-line').dispatchEvent(new Event('input'));
              out.slot = shown();
              window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
              out.next = shown().line;
              $('tpv-cnc-line').value = 0;
              $('tpv-cnc-line').dispatchEvent(new Event('input'));
              out.none = shown();
              t.showCode(10);
              row('Rapid moves').querySelector('.tpv-eye').click();
              out.hid = [view().paths.map((p) => p.object.visible), rows().filter((r) => r[1] !== 'visible')];
              const canvas = $('tpv-canvas'), r = canvas.getBoundingClientRect();
              const send = (type, x, y) => canvas.dispatchEvent(new PointerEvent(type, {
                bubbles: true, pointerId: 1, pointerType: 'mouse', button: 0, buttons: type === 'pointerup' ? 0 : 1,
                clientX: r.left + r.width * x, clientY: r.top + r.height * y }));
              t.setTool('pen');
              send('pointerdown', 0.4, 0.4); send('pointermove', 0.5, 0.45); send('pointermove', 0.6, 0.5); send('pointerup', 0.6, 0.5);
              t.setTool('move');
              await t.save();
              return out;
            })().then(done, (e) => done({ error: String(e) }));
        """)
        self.assertNotIn("error", got)
        self.assertEqual(got["rows"], [["Stock", "hidden"], ["Cut stock", "visible"], ["Path", "visible"],
                                       ["T1 · 6 mm end mill", "visible"], ["T2 · 8 mm V bit, 90°", "visible"],
                                       ["Rapid moves", "visible"], ["Tool", "visible"]])
        self.assertEqual((got["panel"], got["block"]), (False, True))
        self.assertEqual(got["upright"], [True, "true"])  # machine code starts with z kept up
        near = lambda got, want: self.assertEqual([round(v, 3) for v in got], want)  # noqa: E731
        # All of it carried out: both cuts, and what is wrong in it.
        all_ = got["all"]
        self.assertEqual((all_["line"], all_["max"], all_["tool"]), ("16", "16", "T2 · 8 mm V bit, 90°"))
        near([all_["slot"], all_["vee"]], [-2, -1])
        self.assertEqual(all_["drawn"], [2, 2, 4])
        self.assertEqual(all_["warnings"], ["Rapid moves go through the stock: line 14.", "Not shown: G81 (1×)."])
        near(all_["toolAt"][0], [20, -1, -5])  # where the last move ends; the view is y up
        # Up to a line: the slot is cut, the V bit's line not yet, and no rapid move has gone wrong.
        slot = got["slot"]
        self.assertEqual((slot["line"], slot["now"], slot["tool"], slot["drawn"]), ("5", "G1 X30", "T1 · 6 mm end mill", [2, 0, 0]))
        near([slot["slot"], slot["vee"]], [-2, 0])
        self.assertEqual(slot["warnings"], ["Not shown: G81 (1×)."])
        self.assertEqual(got["next"], "6")
        none = got["none"]
        self.assertEqual((none["now"], none["tool"], none["drawn"], none["toolAt"]), (None, "", [0, 0, 0], []))
        near([none["slot"], none["vee"]], [0, 0])
        self.assertEqual(got["hid"], [[True, True, False], [["Stock", "hidden"], ["Path", "partial"], ["Rapid moves", "hidden"]]])
        # A sketch over it says how far the code was carried out, and what was hidden.
        view = ET.parse(self.dir / "slot.cnc.sketch.svg").getroot().find(f"{SVG}metadata/{TP}view")
        self.assertEqual(view.get("code"), "up to line 10 of 16")
        self.assertEqual(view.get("hidden"), "Stock; Path / Rapid moves")
        (self.dir / "slot.cnc.sketch.svg").unlink()

    def test_gcode_of_a_slicer_project(self):
        self.open_viewer("plate.3mf")
        rows = """[...document.querySelectorAll('#tpv-layers .tpv-layer')].map((r) => r.querySelector('.tpv-node-name').textContent)"""
        # None beside it: no G-code in its tree.
        self.assertEqual(self.m.run(f"window.tracepaper3d.ready.then(() => done({rows}));"),
                         ["Plate", "Pieces", "left", "right", "Build volume"])
        self.open_viewer("sliced.3mf")
        got = self.m.run("""
            const t = window.tracepaper3d, $ = (id) => document.getElementById(id);
            const row = (name) => [...document.querySelectorAll('#tpv-layers .tpv-layer')].find(
              (r) => r.querySelector('.tpv-node-name').textContent === name);
            const rows = () => [...document.querySelectorAll('#tpv-layers .tpv-layer')].map((r) => [
              r.querySelector('.tpv-node-name').textContent, r.querySelector('.tpv-node-note')?.textContent ?? null,
              r.querySelector('.tpv-eye').dataset.state]);
            const piece = () => t.flatten(t.state.tree).find((n) => n.key === 'Pieces / square').obj.userData.own.visible;
            const counts = () => t.gcode.sets[0].path.kinds.map((k) => [k.mesh.count, k.mesh.visible]);
            const shown = () => ({ layer: $('tpv-gcode-layer').value, line: $('tpv-gcode-line').value,
              max: $('tpv-gcode-line').max, counts: counts(),
              now: document.querySelector('#tpv-gcode-source .now')?.textContent.trim() ?? null,
              values: [...document.querySelectorAll('#tpv-gcode .tpv-frame-value')].map((v) => v.textContent) });
            (async () => {
              await t.ready;  // the page has read the G-code by then
              // Shown from the start, folded.
              const out = { before: { rows: rows(), piece: piece(), panel: $('tpv-gcode').hidden, made: !!t.gcode.sets[0].path } };
              // A slicer project starts transparent; the button turns it off as anywhere.
              out.transparent = [t.state.transparent, $('tpv-transparent').getAttribute('aria-pressed')];
              out.upright = [t.controls.upright, $('tpv-upright').getAttribute('aria-pressed')];  // and with z kept up
              $('tpv-transparent').click();
              out.transparent.push(t.state.transparent);
              $('tpv-transparent').click();
              row('G-code').querySelector('.tpv-twisty').click();
              out.on = { rows: rows(), piece: piece(), panel: $('tpv-gcode').hidden, slices: $('tpv-slices').hidden,
                         group: t.gcode.sets[0].path.group.visible,
                         notes: [...document.querySelectorAll('.tpv-gcode-note')].map((n) => n.textContent), ...shown() };
              // A rod of each kind, where the line is: the first wall runs from (100, 100) to (120, 100), 0.1 mm up.
              const wall = t.gcode.sets[0].path.kinds[1].mesh, m = new t.THREE.Matrix4();
              wall.getMatrixAt(0, m);
              const e = m.elements;
              out.rod = { at: [e[12], e[13], e[14]], along: [e[0], e[1], e[2]], up: [e[4], e[5], e[6]], across: [e[8], e[9], e[10]],
                          color: wall.material.color.getHexString() };
              // The first layer only, then two lines into it.
              $('tpv-gcode-layer').value = 1;
              $('tpv-gcode-layer').dispatchEvent(new Event('input'));
              out.first = shown();
              $('tpv-gcode-line').value = 2;
              $('tpv-gcode-line').dispatchEvent(new Event('input'));
              out.two = shown();
              window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight' }));
              out.three = shown();
              window.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowUp' }));
              out.up = shown();
              // Hide a kind of line, and the pieces, in the tree.
              row('Outer wall').querySelector('.tpv-eye').click();
              row('Pieces').querySelector('.tpv-eye').click();
              out.hidden = { counts: counts(), rows: rows().filter((r) => r[2] !== 'visible').map((r) => [r[0], r[2]]),
                             piece: piece() };
              const canvas = $('tpv-canvas'), r = canvas.getBoundingClientRect();
              const send = (type, x, y) => canvas.dispatchEvent(new PointerEvent(type, {
                bubbles: true, pointerId: 1, pointerType: 'mouse', button: 0, buttons: type === 'pointerup' ? 0 : 1,
                clientX: r.left + r.width * x, clientY: r.top + r.height * y }));
              t.setTool('pen');
              send('pointerdown', 0.4, 0.4); send('pointermove', 0.5, 0.45); send('pointermove', 0.6, 0.5); send('pointerup', 0.6, 0.5);
              t.setTool('move');
              await t.save();
              row('G-code').querySelector('.tpv-eye').click();  // partly shown: all of it again
              row('G-code').querySelector('.tpv-eye').click();  // and none
              out.off = { rows: rows().map((r) => r[2]), panel: $('tpv-gcode').hidden, slices: $('tpv-slices').hidden,
                          group: t.gcode.sets[0].path.group.visible };
              done(out);
            })().catch((e) => done({ error: `${e} ${e.stack}`, status: t.state.message }));
        """)
        self.assertNotIn("error", got)
        # Two nodes beside the plate: the pieces, listed, and the G-code, hidden and folded.
        self.assertEqual(got["before"], {"rows": [["Plate", None, "visible"], ["Pieces", None, "visible"], ["square", None, "visible"],
                                                  ["Build volume", None, "hidden"], ["G-code", None, "visible"]],
                                         "piece": True, "panel": False, "made": True})
        on = got["on"]
        # Its kinds of line, with the filament each takes; the pieces stay as they are.
        self.assertEqual(on["rows"][4:], [["G-code", None, "visible"], ["Custom", "0.02 m", "visible"],
                                          ["Outer wall", "0 m", "visible"], ["Sparse infill", "0 m", "visible"]])
        self.assertEqual((on["piece"], on["panel"], on["slices"], on["group"]), (True, False, False, True))
        # All of it at first: the last layer, to its end.
        walls = on["counts"][1][0]
        self.assertEqual((on["layer"], on["line"], on["max"]), ("2", "2", "2"))
        self.assertEqual(on["counts"], [[1, True], [walls, True], [2, True]])
        self.assertEqual(on["values"], ["2 / 2 · z 0.4 mm", "2 / 2"])
        self.assertEqual(on["now"], "G1 X119 Y101 E.9")
        self.assertIn("Print time 3m 4s · 0.02 m of filament, 0.1 g", on["notes"])
        self.assertTrue(any(n.startswith("Sliced by the build on ") and "print differently" in n for n in on["notes"]))
        rod = got["rod"]
        near = lambda a, b: self.assertEqual([round(v, 3) for v in a], b)  # noqa: E731
        near(rod["at"], [110, 0.1, -100])  # the scene is y up: CAD (x, y, z) is (x, z, -y)
        near(rod["along"], [20.42, 0, 0])  # the line and half the bead's width past each end
        near(rod["up"], [0, 0.2, 0])
        near(rod["across"], [0, 0, 0.42])
        self.assertEqual(rod["color"], "ff7d38")
        self.assertEqual((got["first"]["layer"], got["first"]["line"], got["first"]["max"]), ("1", str(walls + 1), str(walls + 1)))
        self.assertEqual(got["transparent"], [True, "true", False])
        self.assertEqual(got["upright"], [True, "true"])
        self.assertEqual(got["first"]["counts"], [[1, True], [walls, True], [0, True]])
        self.assertEqual(got["two"]["counts"], [[1, True], [1, True], [0, True]])
        self.assertEqual(got["two"]["now"], "G1 X120 Y100 E.7")
        self.assertEqual(got["three"]["counts"], [[1, True], [2, True], [0, True]])
        self.assertEqual((got["up"]["layer"], got["up"]["counts"]), ("2", [[1, True], [walls, True], [2, True]]))
        self.assertEqual(got["hidden"], {"counts": [[1, True], [walls, False], [2, True]], "piece": False,
                                         "rows": [["Pieces", "hidden"], ["square", "hidden"], ["Build volume", "hidden"],
                                                  ["G-code", "partial"], ["Outer wall", "hidden"]]})
        self.assertEqual(got["off"], {"rows": ["visible", "hidden", "hidden", "hidden", "hidden", "hidden", "hidden", "hidden"],
                                      "panel": True, "slices": False, "group": False})
        # A sketch over it says what was hidden, and what of the G-code was on screen.
        view = ET.parse(self.dir / "sliced.3mf.sketch.svg").getroot().find(f"{SVG}metadata/{TP}view")
        self.assertEqual(view.get("gcode"), "plate 1, layer 2 of 2 (z 0.4 mm), only Custom, Sparse infill")
        self.assertEqual(view.get("hidden"), "Pieces; Build volume")
        (self.dir / "sliced.3mf.sketch.svg").unlink()

    def test_slicer_project(self):
        self.open_viewer("plate.3mf")
        got = self.m.run("""
            const t = window.tracepaper3d;
            const rows = [...document.querySelectorAll('#tpv-layers .tpv-layer')].map((r) => [
              r.querySelector('.tpv-node-name').textContent, r.querySelector('.tpv-eye').dataset.visible === 'true']);
            const piece = (name) => {
              const node = t.flatten(t.state.tree).find((n) => n.key === `Pieces / ${name}`).obj;
              const meshes = [];
              // Its surface: not the node (emptied, holding the rest), its edges, or the slice planes' meshes.
              node.traverse((o) => {
                if (o.isMesh && o !== node && !o.userData.slice && !o.material.isShaderMaterial) meshes.push(o);
              });
              const box = new t.THREE.Box3().setFromObject(meshes[0]);
              return { color: meshes[0].material.color.getHexString(), flat: meshes[0].material.flatShading,
                       min: box.min.toArray().map(Math.round), max: box.max.toArray().map(Math.round) };
            };
            done({ rows, left: piece('left'), right: piece('right') });
        """)
        self.assertEqual(got["rows"], [["Plate", True], ["Pieces", True], ["left", True], ["right", True], ["Build volume", False]])
        self.assertEqual(got["right"]["color"], "ff0000")  # the second filament's colour
        self.assertEqual(got["left"]["color"], "00ff00")
        self.assertTrue(got["right"]["flat"])  # shaded flat, as a slicer shows a mesh
        # Where the slicer put it, 30 mm wide around (180, 120, 15); the scene is y up, so CAD (x, y, z) is (x, z, -y).
        self.assertEqual((got["right"]["min"], got["right"]["max"]), ([165, 0, -135], [195, 30, -105]))
        # Cut through the middle: the plate's cap is a thin strip, and the left piece, behind
        # the cut, still shows in its own colour, also with the build volume shown, which is
        # transparent and no solid, so it isn't capped.
        pixel = """
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            t.frame(t.LOOKS[$look]);  // renders
            const p = t.toScene($point).project(t.camera);
            const x = Math.round((p.x + 1) / 2 * canvas.width), y = Math.round((1 - p.y) / 2 * canvas.height);
            const img = new Image();
            img.onload = () => {
              const c = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
              c.getContext('2d').drawImage(img, 0, 0);
              done([...c.getContext('2d').getImageData(x, y, 1, 1).data.slice(0, 3)]);
            };
            img.src = canvas.toDataURL();
        """
        cut = self.m.run("""
            window.tracepaper3d.setTransparent(false);  // a slicer project starts transparent
            const row = document.querySelector('.tpv-slice[data-axis="x"]');
            const at = row.querySelector('input[type="number"]');
            at.value = '128';  // also turns the plane on
            at.dispatchEvent(new Event('change'));
        """ + pixel.replace("$look", "'iso'").replace("$point", "[60, 60, 20]"))  # the left piece's top
        volume = self.m.run("""
            [...document.querySelectorAll('#tpv-layers .tpv-layer')].find((r) => r.textContent.includes('Build volume'))
              .querySelector('.tpv-eye').click();
        """ + pixel.replace("$look", "'right'").replace("$point", "[70, 60, 10]"))  # its side, behind the cut
        for colour in (cut, volume):
            r, g, b = colour
            self.assertGreater(g, max(r, b) + 60, colour)  # green, the first filament's

    def test_fit_frames_what_is_shown(self):
        self.open_viewer("single.glb")
        half = self.m.run("""
            const t = window.tracepaper3d;
            [...document.querySelectorAll('#tpv-layers .tpv-layer')].find((r) => r.textContent.includes('slab'))
              .querySelector('.tpv-eye').click();
            t.frame();
            done(t.state.half);
        """)
        # Just the block, not the slab, nor the slice planes the block's part holds.
        self.assertAlmostEqual(half, (10 ** 2 + 10 ** 2 + 10 ** 2) ** 0.5 / 2 * 1.08, delta=0.1)

    def test_model_tree(self):
        self.open_viewer("hidden-screw.glb")
        rows = """
            const t = window.tracepaper3d;
            const rows = () => [...document.querySelectorAll('#tpv-layers .tpv-layer')].map((r) => [
              r.querySelector('.tpv-node-name').textContent, r.querySelector('.tpv-eye').dataset.visible === 'true']);
            const shown = () => Object.fromEntries(t.flatten(t.state.tree).map((n) => [n.key, n.obj.userData.own.visible]));
            const click = (name) => [...document.querySelectorAll('#tpv-layers .tpv-layer')]
              .find((r) => r.querySelector('.tpv-node-name').textContent === name).querySelector('.tpv-eye').click();
        """
        first = self.m.run(rows + "done({ rows: rows(), shown: shown() });")
        self.assertEqual(first, {"rows": [["body", True], ["screw", False]],  # the file hides the screw
                                 "shown": {"body": True, "screw": False}})
        clicked = self.m.run(rows + "click('screw'); click('body'); done({ rows: rows(), shown: shown() });")
        self.assertEqual(clicked, {"rows": [["body", False], ["screw", True]], "shown": {"body": False, "screw": True}})

        # The node the pointer is on in the tree lights up in the view, a hidden one too.
        lit = self.m.run(rows + """
            const row = (name) => [...document.querySelectorAll('#tpv-layers .tpv-layer')]
              .find((r) => r.querySelector('.tpv-node-name').textContent === name);
            const over = (el, type) => el.dispatchEvent(new PointerEvent(type, { bubbles: false }));
            const out = {};
            over(row('body'), 'pointerenter');
            out.body = t.lit.children.length;
            out.same = t.lit.children[0].geometry === t.state.tree[0].obj.userData.own.userData.meshes[0].geometry;
            over(document.getElementById('tpv-layers'), 'pointerleave');
            out.left = t.lit.children.length;
            done(out);
        """)
        self.assertGreater(lit["body"], 0)
        self.assertTrue(lit["same"])
        self.assertEqual(lit["left"], 0)

        # The build writes the model again: this window's choices stay.
        model = self.dir / "hidden-screw.glb"
        model.write_bytes(model.read_bytes())
        self.assertTrue(self.m.run("until(() => window.tracepaper3d.state.loads === 2, done);"))
        self.assertEqual(self.m.run(rows + "done(shown());"), {"body": False, "screw": True})

    def test_model_tree_as_in_the_ocp_viewer(self):
        self.open_viewer("nested.glb")
        tree = """
            const t = window.tracepaper3d;
            for (let tw; (tw = document.querySelector('#tpv-layers .tpv-twisty[aria-label^="Unfold"]'));) tw.click();
            const row = (name) => [...document.querySelectorAll('#tpv-layers .tpv-layer')]
              .find((r) => r.querySelector('.tpv-node-name').textContent === name);
            const eye = (name) => row(name).querySelector('.tpv-eye').click();
            const click = (name, keys) => row(name).querySelector('.tpv-node-name')
              .dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, ...keys }));
            const look = () => ({
              rows: [...document.querySelectorAll('#tpv-layers .tpv-layer')].map((r) => [
                r.querySelector('.tpv-node-name').textContent, r.querySelector('.tpv-eye').dataset.state,
                r.querySelector('.tpv-node-color')?.style.getPropertyValue('--c') ?? null]),
              shown: t.flatten(t.state.tree).filter((n) => n.obj.userData.own?.visible).map((n) => n.key) });
        """
        got = self.m.run(tree + """
            const first = look();
            eye('group');  // hides it, with what's inside
            const hidden = look();
            eye('a');  // shows just a, inside the hidden group
            const a = look();
            click('c', { ctrlKey: true });  // only c
            const c = look();
            click('c', { ctrlKey: true });  // once more: everything
            const again = look();
            click('b', { altKey: true });  // hides b
            done({ first, hidden, a, c, again, b: look() });
        """)
        # Each part shows its colour; the group, which draws nothing itself, doesn't.
        self.assertEqual(got["first"]["rows"], [["group", "visible", None], ["a", "visible", "#ff0000"],
                                                ["b", "visible", "#00ff00"], ["c", "visible", "#0000ff"]])
        self.assertEqual(got["hidden"]["shown"], ["c"])
        self.assertEqual([r[1] for r in got["hidden"]["rows"]], ["hidden", "hidden", "hidden", "visible"])
        self.assertEqual(got["a"]["shown"], ["group / a", "c"])
        self.assertEqual([r[1] for r in got["a"]["rows"]], ["partial", "visible", "hidden", "visible"])
        self.assertEqual(got["c"]["shown"], ["c"])
        self.assertEqual(got["again"]["shown"], ["group / a", "group / b", "c"])
        self.assertEqual(got["b"]["shown"], ["group / a", "c"])
        self.assertEqual(got["b"]["rows"][0][1], "partial")

    def test_perspective_view(self):
        self.open_viewer("single.glb")  # a slab 200 mm wide, and a block on it
        got = self.m.run("""
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            const button = document.getElementById('tpv-perspective');
            const onScreen = (cad, cam) => {
              const v = t.toScene(cad).project(cam);
              return [(v.x + 1) / 2 * canvas.width, (1 - v.y) / 2 * canvas.height];
            };
            // 10 mm along x at the slab's corner nearest to the viewer, and at the one furthest.
            const lengths = (cam) => [[[200, 0, 0], [190, 0, 0]], [[0, 200, 0], [10, 200, 0]]].map(([p, q]) => {
              const a = onScreen(p, cam), b = onScreen(q, cam);
              return Math.hypot(a[0] - b[0], a[1] - b[1]);
            });
            t.frame(t.LOOKS.iso);
            const ortho = lengths(t.viewCamera());
            button.click();  // renders
            const cam = t.viewCamera();
            // The block's top front edge, drawn where the perspective camera sees it, its width on screen.
            const [x, y] = onScreen([55, 50, 10], cam).map(Math.round);
            const url = canvas.toDataURL();
            const persp = lengths(cam), pressed = button.getAttribute('aria-pressed');
            t.setDrawing(true);
            const drawing = { perspective: t.state.perspective, disabled: button.disabled };
            t.setDrawing(false);
            const img = new Image();
            img.onload = () => {
              const c = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
              c.getContext('2d').drawImage(img, 0, 0);
              const d = c.getContext('2d').getImageData(x - 3, y - 3, 7, 7).data;
              let darkest = 765;
              for (let i = 0; i < d.length; i += 4) darkest = Math.min(darkest, d[i] + d[i + 1] + d[i + 2]);
              done({ ortho, persp, pressed, drawing, darkest, camera: cam.type });
            };
            img.src = url;
        """)
        self.assertAlmostEqual(got["ortho"][0], got["ortho"][1], delta=0.01)  # orthographic: alike
        self.assertGreater(got["persp"][0], 1.2 * got["persp"][1], got)  # in perspective, the near end larger
        self.assertEqual((got["pressed"], got["camera"]), ("true", "PerspectiveCamera"))
        self.assertLess(got["darkest"], 3 * 100, got)  # an edge there, a set width on screen
        # Sketching is done in the orthographic view.
        self.assertEqual(got["drawing"], {"perspective": False, "disabled": True})

    def test_transparent_view(self):
        self.open_viewer("core.glb")  # a white block with a red core sealed inside
        pixel = """
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            t.frame(t.LOOKS.iso);  // renders
            const p = t.toScene([25, 40, 50]).project(t.camera);  // the middle of the core's front, away from edges
            const x = Math.round((p.x + 1) / 2 * canvas.width), y = Math.round((1 - p.y) / 2 * canvas.height);
            const img = new Image();
            img.onload = () => {
              const c = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
              c.getContext('2d').drawImage(img, 0, 0);
              done({ rgb: [...c.getContext('2d').getImageData(x, y, 1, 1).data.slice(0, 3)],
                     pressed: document.getElementById('tpv-transparent').getAttribute('aria-pressed') });
            };
            img.src = canvas.toDataURL();
        """
        solid = self.m.run(pixel)
        seen = self.m.run("document.getElementById('tpv-transparent').click();" + pixel)
        back = self.m.run("window.tracepaper3d.setTransparent(false);" + pixel)
        self.assertLess(abs(solid["rgb"][0] - solid["rgb"][1]), 20, solid)  # the block's grey
        # The red core through it, with the block and the core both half see-through, as in the OCP viewer.
        self.assertGreater(seen["rgb"][0] - seen["rgb"][1], solid["rgb"][0] - solid["rgb"][1] + 15, (solid, seen))
        self.assertEqual((solid["pressed"], seen["pressed"]), ("false", "true"))
        self.assertEqual(back, solid)

    def test_model_view(self):
        self.open_viewer("bracket.glb")
        look = """
            const t = window.tracepaper3d;
            let meshes = 0, edges = 0, faces = 0;
            const names = [];
            t.state.model.traverse((o) => {
              if (o.isMesh && o.visible && o.layers.isEnabled(0)) meshes++;
              if (o.isMesh && o.layers.isEnabled(2)) edges++;
              if (o.isMesh && o.geometry.attributes.face) faces += new Set(o.geometry.attributes.face.array).size;
              if (o.name) names.push(o.name);
            });
            const dir = t.camera.position.clone().sub(t.controls.target).normalize();
        """
        first = self.m.run(look + "done({ meshes, edges, faces, names, dir: dir.toArray(), loads: t.state.loads });")
        # The faces are drawn merged, one mesh per part and colour, each part with its edges.
        self.assertEqual((first["meshes"], first["edges"]), (2, 2))  # the body and the screw
        self.assertEqual(first["faces"], 23)  # every face in the file, numbered for the outline of a cut
        self.assertTrue({"bracket", "body", "screw"} <= set(first["names"]))
        for got in first["dir"]:  # isometric: CAD (1, -1, 1) is (1, 1, 1) in the y-up scene
            self.assertAlmostEqual(got, 3 ** -0.5, places=6)
        if os.environ.get("TRACEPAPER_SCREENSHOT"):
            png = self.m.call("WebDriver:TakeScreenshot", {"full": False, "hash": False})["value"]
            Path(os.environ["TRACEPAPER_SCREENSHOT"]).with_suffix(".3d.png").write_bytes(base64.b64decode(png))

        # Scrolling with the mouse off centre zooms about the middle: the rotation centre stays.
        zoomed = self.m.run("""
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            const r = canvas.getBoundingClientRect(), target = t.controls.target.toArray();
            for (let i = 0; i < 3; i++) canvas.dispatchEvent(new WheelEvent('wheel', { deltaY: -100, bubbles: true,
              cancelable: true, clientX: r.left + r.width * 0.85, clientY: r.top + r.height * 0.2 }));
            until(() => t.camera.zoom > 1.1 && { target, after: t.controls.target.toArray(), zoom: t.camera.zoom }, done);
        """)
        self.assertTrue(zoomed)
        self.assertEqual(zoomed["after"], zoomed["target"])

        # The mouse works much as in the OCP viewer. Rotating is its trackball: a drag through the
        # middle tips the model over about a horizontal axis, one along the edge turns it about
        # the line of sight, and Ctrl keeps only the up/down part. The rotation centre stays in
        # the middle of the view. That is the right button's. Panning moves the model with the
        # pointer, at OCP's 0.88: the middle button, or Shift or Space with the left. The left
        # button alone is for the pen and the eraser: it never turns or moves the view.
        moves = self.m.run("""
            const t = window.tracepaper3d, THREE = t.THREE, canvas = document.getElementById('tpv-canvas');
            canvas.setPointerCapture = () => {};  // synthetic pointers can't be captured
            const r = canvas.getBoundingClientRect();
            const drag = (button, x0, y0, x1, y1, keys = {}) => {  // in fractions of the view
              const fire = (type, x, y) => canvas.dispatchEvent(new PointerEvent(type, { bubbles: true,
                cancelable: true, pointerId: 1, pointerType: 'mouse', isPrimary: true, button,
                clientX: r.left + r.width * x, clientY: r.top + r.height * y, ...keys }));
              fire('pointerdown', x0, y0);
              for (let i = 1; i <= 4; i++) fire('pointermove', x0 + (x1 - x0) * i / 4, y0 + (y1 - y0) * i / 4);
              fire('pointerup', x1, y1);
            };
            // What a drag turned, as an axis of the view before it: x right, y up, z towards you.
            const turnOf = (...args) => {
              const q0 = t.camera.quaternion.clone(), target = t.controls.target.clone();
              drag(2, ...args);
              const turn = t.camera.quaternion.clone().multiply(q0.clone().invert());
              const axis = new THREE.Vector3(turn.x, turn.y, turn.z).normalize().applyQuaternion(q0.invert());
              const look = new THREE.Vector3(0, 0, -1).applyQuaternion(t.camera.quaternion);
              const toTarget = t.controls.target.clone().sub(t.camera.position).normalize();
              return { axis: axis.toArray().map(Math.abs), angle: 2 * Math.acos(Math.min(1, Math.abs(turn.w))),
                       centred: look.dot(toTarget) > 1 - 1e-9 && t.controls.target.equals(target) };
            };
            const tip = turnOf(0.5, 0.45, 0.5, 0.6);
            const roll = turnOf(0.97, 0.5, 0.97, 0.35);
            const ctrl = turnOf(0.4, 0.4, 0.6, 0.6, { ctrlKey: true });
            const q = t.camera.quaternion.clone();
            t.frame(null);
            const fitKeepsRoll = t.camera.quaternion.angleTo(q) < 1e-9;
            const point = t.controls.target.clone();
            const onScreen = () => { const v = point.clone().project(t.camera);
                                     return [(v.x + 1) / 2 * r.width, (1 - v.y) / 2 * r.height]; };
            const panned = {};
            const still = [t.camera.quaternion.clone(), t.camera.position.clone()];
            drag(0, 0.5, 0.45, 0.6, 0.7);
            const leftIdle = t.camera.quaternion.equals(still[0]) && t.camera.position.equals(still[1]);
            for (const [name, button, keys, space, tool] of [['middle', 1, {}], ['shift', 0, { shiftKey: true }],
                                                             ['space', 0, {}, true], ['shift right', 2, { shiftKey: true }]]) {
              if (tool) document.querySelector(`[data-tool=${tool}]`).click();
              if (space) window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ' }));
              const before = onScreen(), zoom = t.camera.zoom, turn = t.camera.quaternion.clone();
              drag(button, 0.5, 0.5, 0.6, 0.7, keys);
              const after = onScreen();
              if (space) window.dispatchEvent(new KeyboardEvent('keyup', { key: ' ' }));
              if (tool) document.querySelector(`[data-tool=${tool}]`).click();  // off again
              panned[name] = [after[0] - before[0], after[1] - before[1], t.camera.zoom / zoom,
                              t.camera.quaternion.angleTo(turn)];
            }
            // Z up, above the cube: a turntable. A rolled view stands upright at once; drags keep CAD's z up on
            // screen (the view's right stays level), sideways ones turning about it, and up/down ones stop
            // looking straight down; the quarter turns do nothing meanwhile.
            const startsOff = t.controls.upright;  // a scene or model starts as a trackball
            const upright = {}, zOnScreen = () => { const { right, up } = t.viewAxes(); return [right.y, up.y]; };
            t.frame(t.LOOKS.iso);
            t.roll(1);
            upright.rolled = zOnScreen();
            document.getElementById('tpv-upright').dispatchEvent(new MouseEvent('click', { bubbles: true }));
            upright.on = [t.controls.upright, document.getElementById('tpv-upright').getAttribute('aria-pressed'), ...zOnScreen()];
            const eye = () => t.camera.position.clone().sub(t.controls.target).normalize();
            const e0 = eye();
            drag(2, 0.3, 0.5, 0.55, 0.5);  // sideways
            const e1 = eye();
            upright.sideways = [e1.y - e0.y, Math.atan2(e0.x, e0.z) - Math.atan2(e1.x, e1.z), ...zOnScreen()];
            t.roll(1);
            upright.noRoll = zOnScreen();
            drag(2, 0.5, 0.1, 0.5, 0.95);  // far down: over the top, and no further
            drag(2, 0.5, 0.1, 0.5, 0.95);
            upright.top = eye().toArray();
            drag(2, 0.5, 0.6, 0.5, 0.5);  // and back off it: upright again
            upright.back = [eye().y, ...zOnScreen()];
            document.getElementById('tpv-upright').dispatchEvent(new MouseEvent('click', { bubbles: true }));
            upright.off = t.controls.upright;
            t.frame(t.LOOKS.iso);
            done({ tip, roll, ctrl, fitKeepsRoll, leftIdle, panned, upright, startsOff, width: r.width / r.height, pointer: [r.width * 0.1, r.height * 0.2] });
        """)
        up = moves["upright"]
        near = lambda got, want: [self.assertAlmostEqual(g, w, places=5, msg=(got, want)) for g, w in zip(got, want)]  # noqa: E731
        self.assertAlmostEqual(abs(up["rolled"][0]), 0.8165, places=3)  # rolled: z lies sideways on screen
        self.assertEqual(up["on"][:2], [True, "true"])
        near(up["on"][2:], [0, 0.8165])
        near(up["sideways"][:1], [0])  # no higher or lower
        # A quarter of the view's width to the right: the eye goes left round z, the view's height being half a turn.
        self.assertAlmostEqual(up["sideways"][1], math.pi * 0.25 * moves["width"], delta=0.01)
        near(up["sideways"][2:], [0, 0.8165])
        near(up["noRoll"], [0, 0.8165])
        near(up["top"], [0, 1, 0])
        self.assertLess(up["back"][0], 0.999)
        self.assertAlmostEqual(up["back"][1], 0, places=6)
        self.assertGreater(up["back"][2], 0)
        self.assertFalse(up["off"])
        self.assertFalse(moves["startsOff"])
        for name, axis in (("tip", 0), ("roll", 2), ("ctrl", 0)):
            turn = moves[name]
            self.assertGreater(turn["angle"], 0.05, name)
            self.assertTrue(turn["centred"], name)
        self.assertGreater(moves["tip"]["axis"][0], 0.999)
        self.assertGreater(moves["roll"]["axis"][2], 0.85)  # a stock trackball has no roll at all
        self.assertGreater(moves["ctrl"]["axis"][0], 0.999)  # the sideways part of the drag is ignored
        self.assertTrue(moves["fitKeepsRoll"])
        self.assertTrue(moves["leftIdle"])
        for name, (dx, dy, zoom, turn) in moves["panned"].items():
            for got, pointer in zip((dx, dy), moves["pointer"]):
                self.assertAlmostEqual(got, 0.88 * pointer, delta=0.5, msg=name)
            self.assertEqual((zoom, turn), (1, 0), name)
        self.m.run("window.tracepaper3d.frame(window.tracepaper3d.LOOKS.iso); done(true);")

        # The axes in the bottom left turn with the camera.
        axes = self.m.run("""
            const t = window.tracepaper3d, seen = {};
            const lines = () => Object.fromEntries([...document.querySelectorAll('#tpv-axes line')].map((l) => [
              l.dataset.axis, [l.getAttribute('x2') - l.getAttribute('x1'), l.getAttribute('y2') - l.getAttribute('y1')]]));
            for (const look of ['front', 'top']) { t.frame(t.LOOKS[look]); seen[look] = lines(); }
            done(seen);
        """)
        for look, want in (("front", {"x": [72.8, 0], "y": [0, 0], "z": [0, -72.8]}),  # y points into the screen
                           ("top", {"x": [72.8, 0], "y": [0, -72.8], "z": [0, 0]})):
            for axis, along in want.items():
                for got, c in zip(axes[look][axis], along):
                    self.assertAlmostEqual(got, c, places=1, msg=(look, axis))

        # The view cube there: a face, an edge or a corner looks from that side, upright.
        cube = self.m.run("""
            const t = window.tracepaper3d, svg = document.getElementById('tpv-axes'), seen = {};
            const names = () => [...svg.querySelectorAll('.tpv-cube-name')].map((e) => e.textContent).sort();
            const from = () => {
              const back = new t.THREE.Vector3(0, 0, 1).applyQuaternion(t.camera.quaternion);
              const up = new t.THREE.Vector3(0, 1, 0).applyQuaternion(t.camera.quaternion);
              const cad = (v) => [v.x, -v.z, v.y].map((c) => +c.toFixed(4) + 0);
              return [cad(back), cad(up)];
            };
            const click = (dir, iso = false) => {
              if (iso) t.frame(t.LOOKS.iso);
              const el = svg.querySelector(`[data-dir="${dir}"]`);
              for (const type of ['pointerdown', 'pointerup']) {
                svg.querySelector(`[data-dir="${dir}"]`).dispatchEvent(new PointerEvent(type, { bubbles: true, button: 0 }));
              }
              return el.querySelector('title').textContent;
            };
            t.frame(t.LOOKS.iso);
            seen.iso = names();
            seen.regions = svg.querySelectorAll('[data-dir]').length;
            seen.titles = [click('1,0,0'), click('0,0,1', true), click('1,-1,1', true), click('0,-1,1', true)];
            seen.edge = from();  // the edge between front and top
            click('0,0,1');  // of the two faces in view now
            seen.top = from();
            seen.onTop = names();
            click('0,1,1');  // an edge of the top face, as seen from above: on to the back
            click('0,1,0');
            seen.back = from();
            // The arrows beside it turn the view a quarter about the line of sight.
            const turn = (by) => document.querySelector(`[data-roll="${by}"] .tpv-roll-hit`).dispatchEvent(new MouseEvent('click', { bubbles: true }));
            t.frame(t.LOOKS.front);
            turn(1);
            seen.clockwise = from();
            turn(-1); turn(-1);
            seen.counter = from();
            t.frame(t.LOOKS.iso);
            done(seen);
        """)
        self.assertEqual(cube["iso"], ["Front", "Right", "Top"])
        self.assertEqual(cube["regions"], 27)  # nine on each of the three faces in view
        self.assertEqual(cube["titles"], ["From the right (3)", "From above (7)", "Isometric (0)", "From the front and above"])
        self.assertEqual(cube["edge"], [[0, -0.7071, 0.7071], [0, 0.7071, 0.7071]])
        self.assertEqual(cube["top"], [[0, 0, 1], [0, 1, 0]])
        self.assertEqual(cube["onTop"], ["Top"])
        self.assertEqual(cube["back"], [[0, 1, 0], [0, 0, 1]])
        self.assertEqual(cube["clockwise"], [[0, -1, 0], [-1, 0, 0]])  # the picture clockwise: what was left is up
        self.assertEqual(cube["counter"], [[0, -1, 0], [1, 0, 0]])

        # The build writes the model again: it reloads and keeps the camera.
        before = self.m.run("const t = window.tracepaper3d; t.frame(t.LOOKS.top);"
                            "done([...t.camera.position.toArray(), ...t.camera.quaternion.toArray()]);")
        model = self.dir / "bracket.glb"
        model.write_bytes(model.read_bytes())
        self.assertTrue(self.m.run("until(() => window.tracepaper3d.state.loads === 2, done);"))
        after = self.m.run("const c = window.tracepaper3d.camera;"
                           "done([...c.position.toArray(), ...c.quaternion.toArray()]);")
        self.assertEqual(after, before)

    def pen_ui(self):
        """The toolbar's tablet button: its label and the state its dot shows, or None if hidden."""
        return self.m.run("""
            const button = document.getElementById('tpv-pen-button');
            done(button.hidden ? null : [button.textContent, button.dataset.state]);
        """)

    def test_edges_under_a_surface_stay_hidden(self):
        # Edges are tested against depth, with the faces pushed back a fraction of a pixel's
        # depth. Zoomed far out, that push grows past the 0.5 mm, and the part's edges show.
        self.open_viewer("veneer.glb")
        got = self.m.run("""
            const t = window.tracepaper3d, THREE = t.THREE, canvas = document.getElementById('tpv-canvas');
            const results = [];
            const next = (zooms) => {
              if (!zooms.length) { done(results); return; }
              t.frame(t.LOOKS.iso);
              t.controls.zoomBy(1 / zooms[0]);  // renders
              const url = canvas.toDataURL();  // before the picture is shown, while it is still there
              // Where the hidden part's outline is on screen, and a little around it.
              const r = canvas.getBoundingClientRect(), ratio = canvas.width / r.width;
              const corners = [[40, 40], [60, 40], [60, 60], [40, 60]].map(([x, y]) => {
                const p = t.toScene([x, y, -0.5]).project(t.camera);
                return [(p.x + 1) / 2 * canvas.width, (1 - p.y) / 2 * canvas.height];
              });
              const xs = corners.map((c) => c[0]), ys = corners.map((c) => c[1]);
              const box = [Math.min(...xs) - 3 * ratio, Math.min(...ys) - 3 * ratio,
                           Math.max(...xs) + 3 * ratio, Math.max(...ys) + 3 * ratio];
              const img = new Image();
              img.onload = () => {
                const c = document.createElement('canvas');
                Object.assign(c, { width: canvas.width, height: canvas.height });
                const ctx = c.getContext('2d');
                ctx.drawImage(img, 0, 0);
                const px = ctx.getImageData(0, 0, c.width, c.height).data;
                let dark = 0, under = 0;
                for (let y = 0; y < c.height; y++) {
                  for (let x = 0; x < c.width; x++) {
                    const i = 4 * (y * c.width + x);
                    if (px[i] + px[i + 1] + px[i + 2] > 3 * 120) continue;
                    dark++;
                    if (x >= box[0] && x <= box[2] && y >= box[1] && y <= box[3]) under++;
                  }
                }
                results.push({ zoom: zooms[0], dark, under, size: Math.round(box[2] - box[0]) });
                next(zooms.slice(1));
              };
              img.src = url;
            };
            next([1, 0.2]);
        """)
        for r in got:
            self.assertGreater(r["size"], 8, r)  # the part covers some pixels
            self.assertGreater(r["dark"], 20, r)  # the veneer's own edges are drawn
            self.assertEqual(r["under"], 0, r)

    def test_edges_can_be_hidden(self):
        self.open_viewer("bracket.glb")
        got = self.m.run("""
            const canvas = document.getElementById('tpv-canvas'), button = document.getElementById('tpv-edges');
            const dark = (url) => new Promise((resolve) => {  // pixels as dark as the edges
              const img = new Image();
              img.onload = () => {
                const c = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
                c.getContext('2d').drawImage(img, 0, 0);
                const px = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                let n = 0;
                for (let i = 0; i < px.length; i += 4) if (px[i] + px[i + 1] + px[i + 2] < 3 * 80) n++;
                resolve(n);
              };
              img.src = url;
            });
            const shot = () => canvas.toDataURL();  // right after the click's render
            (async () => {
              window.tracepaper3d.showEdges(true);  // renders
              const on = shot();
              button.click();
              const off = shot(), pressed = button.getAttribute('aria-pressed');
              button.click();
              const again = shot();
              done({ on: await dark(on), off: await dark(off), again: await dark(again), pressed });
            })();
        """)
        self.assertEqual(got["pressed"], "false")
        self.assertLess(got["off"] * 5, got["on"])  # the edges were most of the dark pixels
        self.assertEqual(got["again"], got["on"])

    def test_slice_planes_cut_and_cap(self):
        self.open_viewer("core.glb")
        got = self.m.run("""
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            const row = document.querySelector('.tpv-slice[data-axis="x"]');
            const number = row.querySelector('input[type="number"]');
            t.frame(t.LOOKS.right);  // looking at the cut, from +x
            const at = (x) => { number.value = x; number.dispatchEvent(new Event('change')); };  // also turns it on
            const look = () => new Promise((resolve) => {
              const url = canvas.toDataURL();  // right after the render the change caused
              const img = new Image();
              img.onload = () => {
                const c = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
                c.getContext('2d').drawImage(img, 0, 0);
                const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                let red = 0, dark = 0;
                // The middle of the view, where the block's cut face is.
                const x0 = Math.round(c.width * 0.4), x1 = Math.round(c.width * 0.6);
                const y0 = Math.round(c.height * 0.3), y1 = Math.round(c.height * 0.7);
                for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
                  const i = 4 * (y * c.width + x), [r, g, b] = [d[i], d[i + 1], d[i + 2]];
                  if (r > 150 && r - g > 80 && r - b > 80) red++;
                  if (r + g + b < 3 * 100) dark++;
                }
                const i = 4 * (Math.round(c.height / 2) * c.width + Math.round(c.width / 2));
                resolve({ red, dark, middle: [d[i], d[i + 1], d[i + 2]] });
              };
              img.src = url;
            });
            (async () => {
              const whole = await look();  // nothing cut yet: the block's side
              at(50);
              const beyond = await look();  // cut, in front of the red one: the block's cap hides it
              at(25);
              const through = await look();  // through the red one: its cap shows
              done({ whole, beyond, through, on: t.slices.planes[0].on && !row.hidden });
            })();
        """)
        self.assertTrue(got["on"])
        for name in ("whole", "beyond"):
            self.assertEqual((got[name]["red"], got[name]["dark"]), (0, 0), (name, got))  # no red, no edges behind
            self.assertTrue(all(v > 150 for v in got[name]["middle"]), (name, got))  # the block's colour, not empty
        self.assertGreater(got["through"]["red"], 100)

    def test_section_only(self):
        self.open_viewer("core.glb")
        got = self.m.run("""
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            const row = document.querySelector('.tpv-slice[data-axis="x"]');
            const number = row.querySelector('input[type="number"]');
            const section = document.querySelector('[data-option="section"]');
            const look = () => new Promise((resolve) => {  // what is drawn over the background, and how much is red
              const img = new Image();
              img.onload = () => {
                const c = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
                c.getContext('2d').drawImage(img, 0, 0);
                const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                let drawn = 0, red = 0;
                for (let i = 0; i < d.length; i += 4) {
                  const [r, g, b] = [d[i], d[i + 1], d[i + 2]];
                  drawn += Math.abs(r - 244) + Math.abs(g - 243) + Math.abs(b - 239) > 30;
                  red += r > 150 && r - g > 80 && r - b > 80;
                }
                resolve({ drawn, red });
              };
              img.src = canvas.toDataURL();
            });
            (async () => {
              t.frame(t.LOOKS.iso);
              number.value = '25';
              number.dispatchEvent(new Event('change'));  // typed in: through the red core
              const cut = await look();
              section.click();
              const facing = t.camera.getWorldDirection(new t.THREE.Vector3()).toArray();
              const straight = await look();
              t.frame(t.LOOKS.iso);
              const only = await look();
              section.click();
              const back = await look();
              const p = t.slices.planes[0];
              // The slice cube: the plane's knob, dragged along its edge, moves the plane; a click switches it off.
              const knob = () => document.querySelector('#tpv-slicecube [data-axis="x"]');
              const press = (type, on, dx = 0, dy = 0) => {
                const r = knob().getBoundingClientRect(), x = r.left + r.width / 2, y = r.top + r.height / 2;
                on.dispatchEvent(new PointerEvent(type, { bubbles: true, button: 0, clientX: x + dx, clientY: y + dy }));
                return [x, y];
              };
              const cube = { at: p.at, on: knob().dataset.on, row: row.hidden, cuts: document.querySelectorAll('.tpv-slice-cut').length };
              t.frame(t.LOOKS.front);  // x runs to the right
              const [x0, y0] = press('pointerdown', knob());
              window.dispatchEvent(new PointerEvent('pointermove', { clientX: x0 + 13, clientY: y0 }));  // a quarter of the edge
              window.dispatchEvent(new PointerEvent('pointerup', {}));
              cube.dragged = p.at;
              cube.shown = Number(number.value);
              cube.span = [p.lo, p.hi];
              press('pointerdown', knob());
              window.dispatchEvent(new PointerEvent('pointerup', {}));
              Object.assign(cube, { off: p.on, offRow: row.hidden, offKnob: knob().dataset.on });
              done({ at: p.at, on: cube.on, facing, cut, straight, only, back, cube });
            })();
        """)
        cube = got["cube"]
        self.assertEqual((cube["at"], cube["on"], cube["row"], cube["cuts"]), (25, "true", False, 1))
        lo, hi = cube["span"]
        self.assertAlmostEqual(cube["dragged"], 25 + (hi - lo) / 4, places=3)
        self.assertAlmostEqual(cube["shown"], cube["dragged"], places=1)
        self.assertEqual((cube["off"], cube["offRow"], cube["offKnob"]), (False, True, "false"))
        for v, want in zip(got["facing"], (-1, 0, 0)):  # from +x, straight at the plane
            self.assertAlmostEqual(v, want, places=6)
        self.assertGreater(got["straight"]["red"], 100)  # the core's section
        # From the side, only the cut face is left of the block's remaining slab: its top
        # and front are gone.
        self.assertGreater(got["only"]["red"], 100)
        self.assertLess(got["only"]["drawn"], 0.8 * got["cut"]["drawn"], got)
        self.assertLess(abs(got["back"]["drawn"] - got["cut"]["drawn"]), 0.01 * got["cut"]["drawn"], got)

    def test_cut_holds_still_while_panning(self):
        # Looking straight at a cut, the faces beside its outline are seen edge on. Edges
        # there used to come and go with every fraction of a pixel the view moved.
        self.open_viewer("bracket.glb")
        got = self.m.run("""
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            const number = document.querySelector('.tpv-slice[data-axis="x"] input[type="number"]');
            t.frame(t.LOOKS.right);
            number.value = (t.slices.planes[0].lo + t.slices.planes[0].hi) / 2;
            number.dispatchEvent(new Event('change'));
            const ink = () => new Promise((resolve) => {  // how dark the view is, in all
              const img = new Image();
              img.onload = () => {
                const c = Object.assign(document.createElement('canvas'), { width: img.width, height: img.height });
                c.getContext('2d').drawImage(img, 0, 0);
                const d = c.getContext('2d').getImageData(0, 0, c.width, c.height).data;
                let n = 0;
                for (let i = 0; i < d.length; i += 4) n += 765 - d[i] - d[i + 1] - d[i + 2];
                resolve(n);
              };
              img.src = canvas.toDataURL();
            });
            (async () => {
              const edges = [];
              for (let i = 0; i < 12; i++) {
                t.controls.pan(0.1, 0.07);  // renders
                const on = await ink();
                t.showEdges(false);
                const off = await ink();
                t.showEdges(true);
                edges.push(on - off);  // the edges' own ink
              }
              const mean = edges.reduce((a, b) => a + b) / edges.length;
              done({ mean, spread: Math.sqrt(edges.reduce((a, b) => a + (b - mean) ** 2, 0) / edges.length) });
            })();
        """)
        self.assertGreater(got["mean"], 0)
        self.assertLess(got["spread"] / got["mean"], 0.06, got)  # was 0.17

    def test_pen_follows_last_used_window(self):
        hub = self.server.pen_hub
        hub.publish_status("off")
        self.open_viewer()
        main = self.m.call("WebDriver:GetWindowHandle")["value"]
        client = {"a": self.m.run("done(tp.CLIENT);")}
        self.assertEqual(self.pen_ui(), ["Connect reMarkable", "off"])  # nothing connects by itself
        self.m.run("document.getElementById('tpv-pen-button').click(); "
                   "until(() => tp.tablet.status?.state === 'connected', done);")
        self.assertEqual(hub.status["active"], client["a"])
        other = self.m.call("WebDriver:NewWindow", {"type": "window"})["handle"]
        window = {"a": main, "b": other}
        try:
            self.m.call("WebDriver:SwitchToWindow", {"handle": other})
            self.open_viewer("top.svg")
            client["b"] = self.m.run("done(tp.CLIENT);")
            self.wait_for(lambda: hub.status["active"] == client["b"])  # the window opened last

            def use(name):  # click into a window's sheet with the mouse
                self.m.call("WebDriver:SwitchToWindow", {"handle": window[name]})
                self.m.run("const p = screen(tp.state.ref, 0, 0); fire('pointerdown', p, 'mouse');"
                           "fire('pointerup', p, 'mouse'); done(true);")
                self.wait_for(lambda: hub.status["active"] == client[name])

            def strokes():
                counts = {}
                for name in ("a", "b"):
                    self.m.call("WebDriver:SwitchToWindow", {"handle": window[name]})
                    counts[name] = self.m.run("done(tp.state.ink.children.length);")
                return counts

            def draw_and_wait(name):
                before = strokes()
                w, h = tablet_size(90)
                for x in range(10):
                    hub.publish_frame({"x": w / 2 + x, "y": h / 2, "p": 0.5, "tool": "pen", "touch": True})
                hub.publish_frame({"x": w / 2 + 10, "y": h / 2, "p": 0, "tool": "pen", "touch": False})
                self.m.call("WebDriver:SwitchToWindow", {"handle": window[name]})
                self.assertTrue(self.m.run(f"until(() => !tp.pen.down && tp.state.ink.children.length === "
                                           f"{before[name] + 1}, done);"))
                return before, strokes()

            use("a")
            before, after = draw_and_wait("a")
            self.assertEqual(after, {"a": before["a"] + 1, "b": before["b"]})
            self.m.call("WebDriver:SwitchToWindow", {"handle": window["b"]})
            self.assertEqual(self.pen_ui(), ["Connect here", "connected"])  # the pen draws in another window
            use("b")
            before, after = draw_and_wait("b")
            self.assertEqual(after, {"a": before["a"], "b": before["b"] + 1})

            # Connect here, in the other window, brings the pen back; Disconnect lets it go.
            self.m.call("WebDriver:SwitchToWindow", {"handle": window["a"]})
            self.assertEqual(self.pen_ui(), ["Connect here", "connected"])
            self.m.run("document.getElementById('tpv-pen-button').click(); done(true);")
            self.wait_for(lambda: hub.status["active"] == client["a"])
            before, after = draw_and_wait("a")
            self.assertEqual(after, {"a": before["a"] + 1, "b": before["b"]})
            self.m.call("WebDriver:SwitchToWindow", {"handle": window["a"]})
            self.assertTrue(self.m.run("until(() => document.getElementById('tpv-pen-button').textContent"
                                       " === 'Disconnect', done);"))
            self.m.run("document.getElementById('tpv-pen-button').click(); "
                       "until(() => tp.tablet.status?.state === 'off', done);")
            self.assertEqual(self.pen_ui(), ["Connect reMarkable", "off"])
        finally:
            self.m.call("WebDriver:SwitchToWindow", {"handle": other})
            self.m.call("WebDriver:CloseWindow")
            self.m.call("WebDriver:SwitchToWindow", {"handle": main})

    def test_sketch_over_a_model(self):
        sketch = self.dir / "core.glb.sketch.svg"
        self.addCleanup(lambda: sketch.unlink(missing_ok=True))
        self.open_viewer("core.glb")
        model3d = """
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            const layer = document.getElementById('tp-sketch');
            const at = (cad) => {  // a CAD point on the screen
              const v = t.toScene(cad).project(t.camera), r = canvas.getBoundingClientRect();
              return { x: r.left + (v.x + 1) / 2 * r.width, y: r.top + (1 - v.y) / 2 * r.height };
            };
            const send = (type, p, button) => canvas.dispatchEvent(new PointerEvent(type, {
              bubbles: true, cancelable: true, pointerId: 9, pointerType: 'mouse', isPrimary: true, clientX: p.x,
              clientY: p.y, button: type === 'pointermove' ? -1 : button, buttons: type === 'pointerup' ? 0 : 1 << button }));
            const drag = (a, b, button = 0) => {
              send('pointerdown', a, button);
              for (let i = 1; i <= 10; i++) send('pointermove', { x: a.x + (b.x - a.x) * i / 10, y: a.y + (b.y - a.y) * i / 10 }, button);
              send('pointerup', b, button);
            };
            const direction = () => t.camera.getWorldDirection(new t.THREE.Vector3()).toArray();
            const offModel = (x, y, cad) => {  // how far ink at (x, y) is from where the CAD point is on screen
              const p = new DOMPoint(x, y).matrixTransform(layer.getScreenCTM()), q = at(cad);
              return Math.hypot(p.x - q.x, p.y - q.y);
            };
        """
        # From the right, CAD y goes right on screen and z up: the ink's coordinates.
        got = self.m.run(model3d + """
            t.frame(t.LOOKS.right);
            document.querySelector('[data-tool=pen]').click();  // Pen: the mouse draws
            // The cube is locked while there is ink, not while Pen is on: the lock shows over it, the cube faded.
            const axes = document.getElementById('tpv-axes');
            const lock = () => [axes.classList.contains('locked'), getComputedStyle(axes.querySelector('.tpv-lock')).display,
                                getComputedStyle(document.getElementById('tpv-cube')).opacity];
            const locks = [lock()];
            drag(at([100, 20, 30]), at([100, 80, 70]));
            locks.push(lock());
            const d = layer.lastElementChild.getAttribute('d');
            // While there is ink, turning the view asks first; saying no keeps both.
            document.querySelector('[data-tool=pen]').click();  // Pen off again
            let asked = 0;
            window.confirm = () => { asked++; return false; };
            const before = t.camera.quaternion.toArray();
            drag(at([100, 50, 50]), at([100, 70, 50]), 2);  // the right button turns the view
            t.frame(t.LOOKS.iso);
            const kept = t.camera.quaternion.toArray().every((v, i) => v === before[i]);
            // Panning and zooming keep the ink on the model.
            drag(at([100, 50, 50]), at([100, 60, 40]), 1);
            const w = at([100, 50, 50]);
            canvas.dispatchEvent(new WheelEvent('wheel', { deltaY: -300, bubbles: true, cancelable: true, clientX: w.x, clientY: w.y }));
            const status = () => document.getElementById('tpv-status').textContent;
            const unsaved = status(), off = offModel(20, 30, [100, 20, 30]);
            t.save().then(() => done({ d, asked, kept, locks, strokes: layer.children.length, off, zoom: t.camera.zoom,
                                       unsaved, saved: status(), dirty: t.state.dirty }));
        """)
        pts = [float(v) for v in got["d"].replace("M", " ").replace("L", " ").split()]
        for got_xy, want in ((pts[:2], (20, 30)), (pts[-2:], (80, 70))):
            for g, w in zip(got_xy, want):
                self.assertAlmostEqual(g, w, delta=0.3)
        self.assertEqual((got["asked"], got["kept"], got["strokes"]), (2, True, 1))
        self.assertEqual(got["locks"], [[False, "none", "1"], [True, "block", "0.3"]])
        self.assertGreater(got["zoom"], 1.1)  # zoomed in
        self.assertLess(got["off"], 0.5)
        self.assertEqual((got["unsaved"], got["saved"], got["dirty"]),
                         ("Unsaved changes", "Saved core.glb.sketch.svg, ready for the AI", False))

        # The file: a picture of the view and the ink over it, in mm on the plane, placed in 3D.
        root = ET.parse(sketch).getroot()
        view = root.find(f"{SVG}metadata/{TP}view")
        self.assertEqual(root.get(f"{TP}sketch-of"), "core.glb")
        self.assertEqual({k: view.get(k) for k in ("title", "kind", "origin", "normal", "xdir")},
                         {"title": "core.glb, from the right", "kind": "model view", "origin": "50 0 0",
                          "normal": "1 0 0", "xdir": "0 1 0"})
        layers = {g.get(f"{INK}label"): g for g in root.findall(f"{SVG}g")}
        self.assertEqual(list(layers), ["View", "Sketch"])
        self.assertTrue(layers["View"].find(f"{SVG}image").get("{http://www.w3.org/1999/xlink}href")
                        .startswith("data:image/png;base64,"))
        self.assertEqual(layers["Sketch"].find(f"{SVG}path").get("d"), got["d"])

        # Opened again before the AI has handled it, the window shows the ink where it was drawn.
        self.open_viewer("core.glb")
        again = self.m.run(model3d + """
            until(() => layer.children.length === 1 && t.state.sketchMtime
              && { direction: direction(), off: offModel(20, 30, [100, 20, 30]), dirty: t.state.dirty }, done);
        """)
        for c, want in zip(again["direction"], (-1, 0, 0)):
            self.assertAlmostEqual(c, want, places=6)
        self.assertLess(again["off"], 0.5)
        self.assertFalse(again["dirty"])

        # The AI deletes the file once it has acted on it: the ink goes.
        sketch.unlink()
        self.assertTrue(self.m.run(model3d + "until(() => layer.children.length === 0 && !t.state.sketchMtime, done);"))

        # Agreeing to wipe the ink turns the view.
        turned = self.m.run(model3d + """
            t.setDrawing(true);
            drag(at([100, 20, 30]), at([100, 80, 70]));
            const drawn = layer.children.length;
            window.confirm = () => true;
            t.frame(t.LOOKS.iso);
            done({ drawn, strokes: layer.children.length, direction: direction(), dirty: t.state.dirty });
        """)
        self.assertEqual((turned["drawn"], turned["strokes"], turned["dirty"]), (1, 0, False))
        for c, want in zip(turned["direction"], (-1, -1, -1)):  # isometric: towards -(1, 1, 1) in the scene
            self.assertAlmostEqual(c, want * 3 ** -0.5, places=5)

        # A sketch file holds one direction's ink: once turning the view has wiped the ink of one
        # still waiting for the AI, saving other ink asks before it replaces the file.
        replaced = self.m.run(model3d + """
            drag(at([100, 20, 30]), at([100, 80, 70]));  // from the isometric direction
            t.save().then(() => {
              window.confirm = () => true;
              t.frame(t.LOOKS.right);  // wipes it, the file stays
              drag(at([100, 20, 30]), at([100, 50, 50]));
              const d = layer.lastElementChild.getAttribute('d');
              let asked = '';
              window.confirm = (text) => { asked = text; return false; };
              t.save().then(() => {
                const kept = t.state.dirty;
                window.confirm = () => true;
                t.save().then(() => done({ asked, kept, d, dirty: t.state.dirty, wiped: t.state.sketchWiped }));
              });
            });
        """)
        self.assertIn("core.glb.sketch.svg still waits for the AI, with ink drawn from another direction",
                      replaced["asked"])
        self.assertEqual((replaced["kept"], replaced["dirty"], replaced["wiped"]), (True, False, False))
        root = ET.parse(sketch).getroot()
        self.assertEqual(root.find(f"{SVG}metadata/{TP}view").get("normal"), "1 0 0")  # from the right
        self.assertEqual([p.get("d") for p in root.iter(f"{SVG}path")
                          if p.get("d") and p.get("d").startswith("M")][-1:], [replaced["d"]])

    def test_tablet_pen_on_a_model(self):
        hub, pen = self.server.pen_hub, self.server.pen
        self.open_viewer("bracket.glb")
        self.m.run("window.tracepaper3d.ready.then(() => { window.tracepaper3d.setPerspective(true); done(true); });")
        hub.set_active(self.m.run("done(window.tracepaper3d.CLIENT);"))
        hub.publish_status("connected", "test tablet", screen=True)
        self.assertTrue(self.m.run(
            "until(() => / \\d+ × \\d+ mm /.test(document.getElementById('tpv-pen-button').title), done);"))
        self.assertEqual(self.pen_ui(), ["Disconnect", "connected"])
        # The pen draws on the orthographic view, so the tablet shows that one.
        self.assertEqual(self.m.run("done([window.tracepaper3d.state.perspective,"
                                    " document.getElementById('tpv-perspective').disabled]);"), [False, True])
        tw, th = tablet_size(90)
        shaded = """
            const shaded = (canvas) => {
              const { data } = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height);
              let n = 0;
              for (let i = 0; i < data.length; i += 4) if (data[i] + data[i + 1] + data[i + 2] < 700) n++;
              return n / (data.length / 4);
            };
        """
        # Until the person sketches, the tablet shows only the frame of where the pen draws.
        self.assertLess(self.m.run(shaded + "window.tracepaper3d.renderScreen().then((c) => done(shaded(c)));"), 0.01)
        sent = len(pen.shown)
        for i in range(11):
            hub.publish_frame({"x": tw / 2 - 5 + i, "y": th / 2, "p": 0.5, "tool": "pen", "touch": True, "done": 0})
        hub.publish_frame({"x": tw / 2 + 5, "y": th / 2, "p": 0, "tool": "pen", "touch": False, "done": 1700000000654321})
        self.assertTrue(self.m.run("until(() => document.getElementById('tp-sketch').children.length === 1"
                                   " && !window.tracepaper3d.pen.down, done);"))
        # The tablet's screen gets the view with the stroke on it, which takes its own drawing of
        # the stroke away.
        self.wait_for(lambda: len(pen.shown) > sent and pen.done == 1700000000654321)
        width, height = struct.unpack(">II", pen.shown[-1][16:24])
        self.assertEqual((width, height), screen_size(90))
        k = width / tw  # screen pixels per tablet mm
        got = self.m.run(shaded + f"""
            window.tracepaper3d.renderScreen().then((canvas) => {{
              const ctx = canvas.getContext('2d');
              const at = (x, y) => [...ctx.getImageData(x, y, 1, 1).data];
              const inked = (x, y) => [-2, -1, 0, 1, 2].some((d) => {{ const [r, g, b] = at(x, y + d); return r - g > 60; }});
              done({{ shaded: shaded(canvas), on: inked({round(tw / 2 * k)}, {round(th / 2 * k)}),
                      above: inked({round(tw / 2 * k)}, {round((th / 2 - 5) * k)}) }});
            }});
        """)
        self.assertGreater(got["shaded"], 0.02)  # the model now, not a blank page
        self.assertEqual((got["on"], got["above"]), (True, False))
        self.m.run("window.tracepaper3d.state.dirty = false; document.getElementById('tpv-pen-button').click();"
                   "until(() => document.getElementById('tpv-pen-button').textContent === 'Connect reMarkable', done);")
        self.assertEqual(hub.status["state"], "off")

    def test_toolbar_wraps_when_narrow(self):
        hub = self.server.pen_hub
        hub.publish_status("off", "")  # with Connect reMarkable shown
        measure = """
            const bar = document.getElementById('tpv-bar'), inner = window.innerWidth;
            const items = [...bar.querySelectorAll('a, select, button, .tpv-text-size')]
              .filter((el) => el.getClientRects().length && getComputedStyle(el).visibility !== 'hidden')
              .map((el) => ({ name: el.textContent.trim() || el.ariaLabel || el.id, r: el.getBoundingClientRect() }));
            const cut = items.filter(({ r }) => r.left < -0.5 || r.right > inner + 0.5).map((i) => i.name);
            const overlaps = [];
            for (let i = 0; i < items.length; i++) for (let j = i + 1; j < items.length; j++) {
              const a = items[i].r, b = items[j].r;
              if (a.left < b.right - 0.5 && b.left < a.right - 0.5 && a.top < b.bottom - 0.5 && b.top < a.bottom - 0.5)
                overlaps.push([items[i].name, items[j].name]);
            }
            done({ cut, overlaps, rows: new Set(items.map(({ r }) => Math.round(r.top))).size });
        """
        try:
            for view in (None, "bracket.glb"):
                self.open_viewer(view)
                self.assertTrue(self.m.run("until(() => !document.getElementById('tpv-pen-button').hidden, done);"))
                for width in (1400, 1000, 700, 500, 360):
                    with self.subTest(view=view, width=width):
                        self.m.call("WebDriver:SetWindowRect", {"width": width, "height": 900})
                        got = self.m.run("requestAnimationFrame(() => requestAnimationFrame(() => {" + measure + "}));")
                        self.assertEqual((got["cut"], got["overlaps"]), ([], []))
        finally:
            self.m.call("WebDriver:SetWindowRect", {"width": 1400, "height": 900})
            hub.publish_status("connected", "test tablet")

    def test_project_page_lists_the_views(self):
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.m.call("WebDriver:ExecuteScript", {"script": "for (const t of [window.tracepaper, window.tracepaper3d]) "
                                                          "if (t) t.state.dirty = false;",
                                                "args": []})
        self.m.call("WebDriver:Navigate", {"url": f"{base}/"})
        views = self.m.run("""
            until(() => document.querySelectorAll('.tpv-view-link').length > 3
              && [...document.querySelectorAll('.tpv-view-link')].map((a) => [
                   a.querySelector('.tpv-kind').textContent, a.querySelector('.tpv-view-name').textContent,
                   new URL(a.href).pathname]), done);
        """)
        self.assertIn(["3D", "bracket.glb", "/view/bracket.glb"], views)
        self.assertIn(["2D", "section-A.svg", "/view/section-A.svg"], views)

    def test_project_page_shows_the_folders_tree(self):
        parts = self.dir / "parts"
        nested = parts / "brackets"
        nested.mkdir(parents=True)
        (parts / "empty").mkdir()  # shown too, so the build's layout is seen before it has views
        for name in ("part 10.svg", "part 2.svg"):
            shutil.copy(self.dir / "section-A.svg", nested / name)
        shutil.copy(self.dir / "bracket.glb", parts / "assembly.glb")
        (nested / "part 2.sketch.svg").write_text((self.dir / "section-A.svg").read_text())  # waiting for the AI
        describe = """
            const describe = (ul) => [...ul.children].map((li) => {
              const row = li.querySelector(':scope > .tpv-folder');
              if (!row) return li.querySelector('.tpv-view-name').textContent;
              const waiting = row.querySelector('.tpv-waiting');
              return { folder: row.querySelector('.tpv-view-name').textContent,
                       open: row.getAttribute('aria-expanded') === 'true',
                       shown: !li.querySelector(':scope > ul').hidden,
                       waiting: !!waiting && getComputedStyle(waiting).display !== 'none',
                       items: describe(li.querySelector(':scope > ul')) };
            });
            const folder = (name) => [...document.querySelectorAll('.tpv-folder')]
              .find((b) => b.querySelector('.tpv-view-name').textContent === name);
        """
        try:
            self.open_viewer()
            base = f"http://127.0.0.1:{self.server.server_address[1]}"
            self.m.call("WebDriver:Navigate", {"url": f"{base}/"})
            self.m.run("try { localStorage.clear(); } catch {} done();")
            self.m.call("WebDriver:Navigate", {"url": f"{base}/"})
            got = self.m.run(describe + """
                until(() => folder('brackets') && describe(document.getElementById('tpv-list')), done);
            """)
            # Folders start folded, saying how much is in them.
            self.assertEqual({k: got[0][k] for k in ("folder", "open", "shown", "waiting")},
                             {"folder": "parts", "open": False, "shown": False, "waiting": True})
            got = self.m.run(describe + """
                for (const name of ['parts', 'brackets', 'empty']) folder(name).click();
                done(describe(document.getElementById('tpv-list')));
            """)
            # Folders first, then the views, in the order of their names with numbers counted.
            self.assertEqual(got[0], {
                "folder": "parts", "open": True, "shown": True, "waiting": False, "items": [
                    {"folder": "brackets", "open": True, "shown": True, "waiting": False,
                     "items": ["part 2.svg", "part 10.svg"]},
                    {"folder": "empty", "open": True, "shown": True, "waiting": False, "items": []},
                    "assembly.glb"]})
            self.assertEqual(self.m.run(describe + "done(folder('empty').querySelector('.tpv-view-info').textContent);"),
                             "no views")
            self.assertIn("section-A.svg", got[1:])
            href = self.m.run("done(new URL([...document.querySelectorAll('.tpv-view-link')]"
                              ".find((a) => a.textContent.includes('part 10')).href).pathname);")
            self.assertEqual(href, "/view/parts/brackets/part%2010.svg")
            # Folded, a folder says a sketch inside it waits; folding is remembered.
            got = self.m.run(describe + """
                folder('brackets').click();
                done(describe(document.getElementById('tpv-list'))[0].items[0]);
            """)
            self.assertEqual({k: got[k] for k in ("open", "shown", "waiting")},
                             {"open": False, "shown": False, "waiting": True})
            self.m.call("WebDriver:Navigate", {"url": f"{base}/"})
            got = self.m.run(describe + """
                until(() => folder('brackets') && describe(document.getElementById('tpv-list'))[0], done);
            """)
            self.assertEqual((got["waiting"], got["items"][0]["open"], got["items"][0]["shown"]), (False, False, False))
            # A view's window groups the menu of views by folder.
            self.open_viewer("section-A.svg")
            menu = self.m.run("""
                until(() => document.querySelector('#tpv-sheet optgroup')
                  && [...document.getElementById('tpv-sheet').children].map((el) => el.tagName === 'OPTGROUP'
                       ? [el.label, [...el.children].map((o) => [o.textContent, o.value])] : el.value), done);
            """)
            self.assertIn("section-A.svg", menu)
            self.assertEqual(menu[-2:], [
                ["parts", [["assembly.glb  (3D)", "parts/assembly.glb"]]],
                ["parts/brackets", [["part 2.svg ✎", "parts/brackets/part 2.svg"],
                                    ["part 10.svg", "parts/brackets/part 10.svg"]]]])
        finally:
            shutil.rmtree(parts)
            self.m.run("try { localStorage.clear(); } catch {} done();")

    def test_project_page_as_a_graph(self):
        lib, asm = self.dir / "lib", self.dir / "asm"
        lib.mkdir()
        asm.mkdir()
        (lib / "part.component.json").write_text(json.dumps({"title": "Part", "parameters": [
            {"name": "w", "unit": "mm", "default": 3, "range": [1, 5], "about": "its width"}]}))
        (lib / "dims.vars.json").write_text(json.dumps({"title": "Dims", "variables": [
            {"name": "GAP", "value": 2, "unit": "mm"}, {"name": "SIDES", "value": {"left": 1}}]}))
        shutil.copy(self.dir / "section-A.svg", lib / "example.svg")
        (lib / "example.svg.tp.json").write_text(json.dumps({"uses": [{"component": "part.component.json", "with": {"w": 1}}]}))
        shutil.copy(self.dir / "section-A.svg", asm / "assembly.svg")
        (asm / "assembly.svg.tp.json").write_text(json.dumps({
            "uses": [{"component": "../lib/part.component.json", "with": {"w": 3}, "count": 2}], "reads": ["../lib/dims.vars.json"]}))
        tools = """
            const graph = document.getElementById('tpv-graph'), wait = () => new Promise((r) => setTimeout(r, 150));
            const box = (el) => { const r = el.getBoundingClientRect(); return [Math.round(r.left), Math.round(r.top), Math.round(r.right)]; };
            const name = (name) => [...graph.querySelectorAll('.tpv-gfolder-name')]
              .find((b) => b.querySelector('.tpv-view-name').textContent === name);
            const card = (text) => [...graph.querySelectorAll('.tpv-gnode')]
              .find((c) => c.querySelector('.tpv-view-name').textContent === text);
            const arrows = () => graph.querySelectorAll('.tpv-garrows:not(.over) .tpv-gedge').length;
            const lit = () => graph.querySelectorAll('.tpv-garrows.over .tpv-gedge').length;
        """
        try:
            self.m.call("WebDriver:ExecuteScript", {"script": "for (const t of [window.tracepaper, window.tracepaper3d]) "
                                                              "if (t) t.state.dirty = false;", "args": []})
            base = f"http://127.0.0.1:{self.server.server_address[1]}"
            self.m.call("WebDriver:Navigate", {"url": f"{base}/"})
            self.m.run("try { localStorage.clear(); } catch {} done();")
            self.m.call("WebDriver:Navigate", {"url": f"{base}/"})
            # The list has the tables among their folders' views; the graph takes its place.
            got = self.m.run(tools + """
                until(() => document.querySelector('#tpv-list .tpv-gnode.component'), async () => {
                  const listed = [...document.querySelectorAll('#tpv-list .tpv-gnode .tpv-view-name')].map((e) => e.textContent);
                  document.getElementById('tpv-mode').click();
                  await wait();
                  const folded = { lib: box(name('lib').parentElement), asm: box(name('asm').parentElement), arrows: arrows(),
                                   cards: graph.querySelectorAll('.tpv-gfolder.folded .tpv-gnode').length,
                                   fit: !document.getElementById('tpv-viewtools').hidden };
                  name('lib').dispatchEvent(new PointerEvent('pointerenter'));
                  folded.lit = lit();
                  folded.hot = name('asm').parentElement.classList.contains('hot');
                  name('lib').dispatchEvent(new PointerEvent('pointerleave'));
                  folded.unlit = lit();
                  done({ listed, folded });
                });
            """)
            self.assertEqual(sorted(got["listed"]), ["Dims", "Part"])
            folded = got["folded"]
            # Folded: one box each, the one that is built from the other right of it, one arrow between them.
            self.assertGreaterEqual(folded["asm"][0], folded["lib"][2])
            self.assertEqual((folded["arrows"], folded["cards"], folded["fit"]), (1, 0, True))
            self.assertEqual((folded["lit"], folded["hot"], folded["unlit"]), (1, True, 0))
            got = self.m.run(tools + """
                (async () => {
                  const before = box(name('lib'));
                  name('lib').click(); await wait();
                  const after = box(name('lib'));
                  name('asm').click(); await wait();
                  const part = card('Part'), dims = card('Dims');
                  const out = { before, after, kinds: [part, dims].map((c) => c.querySelector('.tpv-kind').textContent),
                                info: [part, dims].map((c) => c.querySelector('.tpv-view-info').textContent),
                                part: box(part), dims: box(dims), example: box(card('example.svg')), assembly: box(card('assembly.svg')),
                                lib: box(name('lib').parentElement), arrows: arrows(), tableHidden: part.querySelector('.tpv-gbody').hidden };
                  // A table unfolds from its head: names, values, and what each is under the pointer.
                  part.querySelector('.tpv-ghead').click();
                  dims.querySelector('.tpv-ghead').click();
                  await wait();
                  out.rows = [...graph.querySelectorAll('.tpv-gtable tr')].map((tr) => [...tr.children].map((c) => c.textContent).concat(tr.title));
                  out.within = [part, dims].map((c) => c.querySelector('.tpv-gtable').getBoundingClientRect().right <= c.getBoundingClientRect().right);
                  // A view's card unfolds to what it is built from.
                  const assembly = card('assembly.svg');
                  out.usesHidden = assembly.querySelector('.tpv-gbody').hidden;
                  assembly.querySelector('button.tpv-gtwisty').click();
                  out.uses = [...assembly.querySelectorAll('.tpv-guses')].map((e) => e.textContent);
                  // The pointer on a card: its arrows drawn again over everything, the cards at their ends marked.
                  part.dispatchEvent(new PointerEvent('pointerenter'));
                  out.lit = lit();
                  out.hot = [card('example.svg'), assembly, dims].map((c) => c.classList.contains('hot'));
                  part.dispatchEvent(new PointerEvent('pointerleave'));
                  // The graph is a canvas: the wheel zooms about the pointer, Fit brings it back.
                  const t = window.tracepaperProject, stage = document.getElementById('tpv-project');
                  stage.dispatchEvent(new WheelEvent('wheel', { deltaY: -300, clientX: 400, clientY: 300, bubbles: true, cancelable: true }));
                  out.zoomed = t.canvas.k;
                  await wait();
                  out.arrowsZoomed = arrows();
                  document.getElementById('tpv-fit').click();
                  out.fitted = [t.canvas.k, t.canvas.x, t.canvas.y];
                  out.problems = document.getElementById('tpv-problems').textContent;
                  done(out);
                })();
            """)
            self.assertEqual(got["before"][:2], got["after"][:2])  # a folder's name stays where it is as it unfolds
            self.assertEqual((got["kinds"], got["info"], got["tableHidden"]), (["ƒ(x)", "Vars"], ["1 parameter", "2 variables"], True))
            # What a file is built from stands to its left, in its folder and across folders.
            self.assertGreaterEqual(got["example"][0], got["part"][2])
            self.assertGreaterEqual(got["assembly"][0], got["lib"][2])
            self.assertEqual(got["arrows"], 3)  # example → Part, assembly → Part, assembly → Dims
            self.assertEqual(got["rows"], [["GAP", "2 mm", ""], ["SIDES", '{"left":1}', ""],  # Dims, above Part by its file's name
                                           ["", "default", "range", ""], ["w", "3 mm", "1 – 5", "its width"]])
            self.assertEqual(got["within"], [True, True])
            self.assertTrue(got["usesHidden"])
            self.assertEqual(got["uses"], ["2 × Part: w 3"])
            self.assertEqual((got["lit"], got["hot"]), (2, [True, True, False]))
            self.assertGreater(got["zoomed"], 1)
            self.assertEqual(got["arrowsZoomed"], 3)
            self.assertLessEqual(got["fitted"][0], 1)
            self.assertEqual(got["fitted"][1:], [0, 0])
            self.assertEqual(got["problems"].strip(), "")
            # Something built from itself is said under the graph.
            (lib / "part.component.json").write_text(json.dumps({"title": "Part", "parameters": [],
                                                                 "uses": [{"component": "part.component.json"}]}))
            problems = self.m.run("until(() => document.getElementById('tpv-problems').textContent.includes('built from itself') "
                                  "&& document.getElementById('tpv-problems').textContent, done);")
            self.assertIn("lib/part.component.json → lib/part.component.json", problems)
        finally:
            shutil.rmtree(lib)
            shutil.rmtree(asm)
            self.m.run("try { localStorage.clear(); } catch {} done();")

    @unittest.skipUnless(HAVE_OCP, "needs OCP")
    def test_scenes(self):
        scenes = self.dir / "scenes"
        shutil.copytree(GEOMETRY, scenes, ignore=shutil.ignore_patterns("*.py", "*.sketch.svg"))
        try:
            # A 2D scene with frames and a field: step through them, draw, and save.
            self.open_viewer("scenes/clip.step")
            got = self.m.run("""
                until(() => tp.frames.on && tp.fieldView.on && tp.state.frameTexts.size === 13, () => {
                  const slider = document.querySelector('.tpv-frame-axis input[type="range"]');
                  for (let i = 0; i < 5; i++) tp.frames.step(1);
                  until(() => tp.state.root.querySelector('metadata').innerHTML.includes('insertion=2.5'), () => {
                    stroke([[-5, 10], [-8, 12]]);
                    const t = tp.fieldView.fields[0].tris[0].el.getBoundingClientRect();
                    done({ label: tp.frames.label, ticks: document.querySelectorAll('.tpv-frame-ticks line').length,
                           kept: slider.isConnected && slider.value === '5', // dragging it goes on
                           over: document.querySelectorAll('.tpv-frame-ticks line.over').length,
                           frame: tp.state.ink.lastElementChild.getAttributeNS('urn:tracepaper:0', 'frame'),
                           value: tp.fieldView.valueAt(t.x + t.width / 2, t.y + t.height / 2) });
                  });
                });
            """)
            self.assertEqual({k: got[k] for k in ("label", "ticks", "over", "frame", "kept")},
                             {"label": "insertion=2.5", "ticks": 13, "over": 8, "frame": "insertion=2.5", "kept": True})
            self.assertRegex(got["value"], r"^strain -?\d")
            self.m.run("tp.save().then(() => done());")
            sketch = ET.parse(scenes / "clip.step.sketch.svg").getroot()
            self.assertEqual(sketch.find(f"{SVG}metadata/{TP}view").get("frame"), "insertion=2.5")
            # A trail of one part: only that, in every other frame.
            trail = self.m.run("""
                const sel = document.querySelector('.tpv-frame-against select[aria-label="Trail"]');
                sel.value = 'centre line'; sel.dispatchEvent(new Event('change'));
                until(() => document.querySelector('.tpv-trail')?.children.length, () => {
                  const t = document.querySelector('.tpv-trail');
                  const shown = [...t.querySelectorAll('g[*|label]')].filter((g) => getComputedStyle(g).visibility === 'visible'
                    && g.querySelector('path') && !g.querySelector('g[*|label]'));
                  done([...new Set(shown.map((g) => g.getAttributeNS('http://www.inkscape.org/namespaces/inkscape', 'label')))].sort());
                });
            """)
            self.assertEqual(trail, ["curve", "ends", "handles"])
            # Measuring on a 2D scene: snapped to a hole's centre and a corner, then an angle.
            self.open_viewer("scenes/profile.step")
            got = self.m.run("""
                tp.setTool('measure');
                const pick = (x, y) => {
                  const p = screen(tp.state.ref, x, y);
                  tp.measure.move(p.x, p.y);
                  const kind = tp.measure.hover.kind;
                  tp.measure.pick(p.x, p.y);
                  return kind;
                };
                const kinds = [pick(16.3, 0.2), pick(41.8, 11.9), pick(42.1, -11.8)];
                const near = screen(tp.state.ref, 0, 12.2);
                const edge = tp.measure.snap(near.x, near.y);
                done({ kinds, text: tp.measure.readout(), edge: [edge.kind, +edge.x.toFixed(3), +edge.y.toFixed(3)],
                       drawn: !!document.querySelector('.tpv-measure text') });
            """)
            self.assertEqual(got["kinds"], ["centre", "vertex", "vertex"])
            self.assertIn("AB 28.636 mm", got["text"])
            self.assertIn("∠ABC 65.22°", got["text"])
            self.assertEqual(got["edge"], ["curve", 0, 12])
            self.assertTrue(got["drawn"])
            # A named section, its dimensions draggable.
            self.open_viewer("scenes/bracket.step#section-a")
            moved = self.m.run("""
                tp.setTool('move');
                const g = document.getElementById('d-length');
                const c = tp.A.geometry(tp.A.read(g), tp.fontSizeOf(g)).box.center;
                fire('pointerdown', screen(g.parentNode, c[0], c[1]), 'mouse');
                fire('pointermove', screen(g.parentNode, c[0], c[1] - 6), 'mouse');
                fire('pointerup', screen(g.parentNode, c[0], c[1] - 6), 'mouse');
                tp.save().then(() => done(tp.A.read(g).offset));
            """)
            self.assertEqual(moved, -22)
            saved = ET.parse(scenes / "bracket.step#section-a.sketch.svg").getroot()
            self.assertEqual(saved.find(f".//{SVG}g[@id='d-length']").get(f"{TP}offset"), "-22")
        finally:
            shutil.rmtree(scenes)

    @unittest.skipUnless(HAVE_OCP, "needs OCP")
    def test_a_part_following_a_path(self):
        bending = self.dir / "bending"
        bending.mkdir()
        for name in ("band.step", "band.tp.json"):
            shutil.copy(GEOMETRY / name, bending / name)
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        try:
            # In the 3D view the band bends round the corner as its slider moves, faces and edges, and
            # goes along with the carrier it is on.
            self.m.call("WebDriver:Navigate", {"url": f"{base}/view/{quote('bending/band.step')}"})
            cases = (Path(__file__).resolve().parent / "paths.json").read_text()
            got = self.m.run(f"""
                until(() => window.tracepaper3d?.state.model && window.tracepaper3d.sliders.on && window.tracepaper3d, (t) => {{
                  const own = t.flatten(t.state.tree).find((n) => n.key === 'Carrier / band').obj.userData.own;
                  const box = (attribute) => {{  // of its faces, or of its edges' starts, in CAD's coordinates
                    t.state.model.updateMatrixWorld(true);
                    const b = new t.THREE.Box3();
                    for (const o of own.children) {{
                      const a = o.geometry?.attributes[attribute];
                      if (!a || o.userData.slice || (attribute === 'position' && (o.geometry.attributes.start || !o.layers.isEnabled(0)))) continue;
                      b.union(new t.THREE.Box3().setFromBufferAttribute(a).applyMatrix4(o.matrixWorld));
                    }}
                    return [b.min.x, -b.max.z, b.min.y, b.max.x, -b.min.z, b.max.y].map((v) => Math.round(v * 100) / 100);
                  }};
                  const out = {{ rest: box('position') }};
                  t.sliders.setValues({{ rod: 40 }});
                  out.bent = box('position');
                  out.edges = box('start');
                  t.sliders.setValues({{ rod: 40, swing: 90 }});
                  out.swung = box('position');
                  t.sliders.setValues({{ rod: 0, swing: 0 }});
                  out.back = box('position');
                  import('/viewer/bend.js').then((B) => {{
                    const cases = {cases}, bad = [];
                    for (const [points, round, by, point, want] of cases.places) {{
                      const got = new B.Path(points, round).place(point, by);
                      if (got.some((v, i) => Math.abs(v - want[i]) > 1e-8)) bad.push([points, by, point, got]);
                    }}
                    for (const [points, round, want] of cases.errors) {{
                      try {{ new B.Path(points, round); bad.push([want, 'no error']); }} catch (e) {{ if (!e.message.startsWith(want)) bad.push([want, e.message]); }}
                    }}
                    out.bad = bad;
                    done(out);
                  }});
                }});
            """)
            up = round(10 + 40 - 5 * math.pi, 2)
            self.assertEqual(got["rest"], [20, -3, -0.5, 90, 3, 0.5])
            for name, want in (("bent", [60, -3, -0.5, 100.5, 3, up]), ("edges", [60, -3, -0.5, 100.5, 3, up]),
                               ("swung", [-3, 60, -0.5, 3, 100.5, up]), ("back", [20, -3, -0.5, 90, 3, 0.5])):
                for a, b in zip(got[name], want):
                    self.assertAlmostEqual(a, b, delta=0.02, msg=(name, got[name]))
            self.assertEqual(got["bad"], [])

            # In its section, the band is cut live, bent, while the slider moves, and exactly once it rests.
            self.open_viewer("bending/band.step#side")
            got = self.m.run("""
                until(() => tp.sliders.on && tp.state.sheetPose === 'rod=0 swing=0', () => {
                  const band = () => [...tp.state.root.querySelectorAll('g')].find((g) =>
                    g.getAttributeNS('http://www.inkscape.org/namespaces/inkscape', 'label') === 'band');
                  tp.sliders.setValues({ rod: 40 }, false);  // dragging
                  until(() => tp.state.root.querySelector('.tpv-live path'), () => {
                    const live = band().querySelector('.tpv-live path:last-child'), liveBox = live.getBBox();
                    const out = { pose: tp.state.sheetPose, closed: (live.getAttribute('d').match(/Z/g) ?? []).length,
                                  lines: (live.getAttribute('d').match(/M/g) ?? []).length };
                    until(() => tp.state.sheetPose === 'rod=40 swing=0', () => {
                      const cuts = [...band().querySelectorAll(':scope > path[id*="-cut-"]')].map((c) => c.getBBox());
                      const exact = { x: Math.min(...cuts.map((b) => b.x)), y: Math.min(...cuts.map((b) => b.y)) };
                      exact.width = Math.max(...cuts.map((b) => b.x + b.width)) - exact.x;
                      exact.height = Math.max(...cuts.map((b) => b.y + b.height)) - exact.y;
                      out.exact = exact;
                      out.off = Math.max(...['x', 'y', 'width', 'height'].map((k) => Math.abs(exact[k] - liveBox[k])));
                      done(out);
                    });
                  });
                });
            """)
            self.assertEqual((got["pose"], got["closed"], got["lines"]), ("rod=0 swing=0", 2, 2))  # either side of its hole
            self.assertLess(got["off"], 0.05)
            self.assertAlmostEqual(got["exact"]["width"], 40.5, delta=0.01)
        finally:
            shutil.rmtree(bending)

    @unittest.skipUnless(HAVE_OCP, "needs OCP")
    def test_sliders(self):
        moving = self.dir / "moving"
        moving.mkdir()
        for name in ("sash.step", "sash.tp.json", "profile.step", "profile.stress.vtu"):
            shutil.copy(GEOMETRY / name, moving / name)
        meta = json.loads((GEOMETRY / "profile.tp.json").read_text())
        meta.update({"sliders": [{"name": "shift", "unit": "mm", "range": [0, 20]}],
                     "moves": [{"node": "pin", "slide": {"along": [1, 0, 0], "by": "shift"}}]})
        (moving / "profile.tp.json").write_text(json.dumps(meta))
        base = f"http://127.0.0.1:{self.server.server_address[1]}"
        try:
            # In the 3D view, the window's track and a value for each slider on it, moving the parts
            # live: the sash about its hinge, the bolt up as the handle turns.
            self.m.call("WebDriver:Navigate", {"url": f"{base}/view/{quote('moving/sash.step')}"})
            got = self.m.run("""
                until(() => window.tracepaper3d?.state.model && window.tracepaper3d.sliders.on && window.tracepaper3d, (t) => {
                  const box = (key) => {  // of its faces, not its slice planes' meshes
                    t.state.model.updateMatrixWorld(true);
                    const b = new t.THREE.Box3();
                    t.flatten(t.state.tree).find((n) => n.key === key).obj.traverse((o) => {
                      if (!o.isMesh || o.userData.slice || !o.layers.isEnabled(0) || !o.geometry.attributes.position) return;
                      o.geometry.computeBoundingBox();
                      b.union(o.geometry.boundingBox.clone().applyMatrix4(o.matrixWorld));
                    });
                    return [b.min.x, -b.max.z, b.min.y, b.max.x, -b.min.z, b.max.y].map((v) => Math.round(v)); // CAD's
                  };
                  const out = { sliders: [...document.querySelectorAll('#tpv-motion .tpv-slider')].map((r) => r.dataset.slider),
                                lines: document.querySelectorAll('#tpv-motion .tpv-track-line').length,
                                rest: box('Sash / profile') };
                  t.sliders.setValues({ handle: 90, opening: 90 });
                  out.open = box('Sash / profile');
                  t.sliders.setValues({ handle: 90, opening: 0 });
                  out.bolt = box('Sash / bolt');
                  out.label = t.sliders.label;
                  // Dragging the knob: it stays on the track, and passes onto a branch only at its
                  // joint, putting the handle there; typing a branch's value does the same.
                  const svg = document.querySelector('.tpv-track-svg'), { track } = t.sliders.tracks[0];
                  const screen = (name, v) => {
                    const [x, y] = track.point(name, v);
                    return new DOMPoint(x, -y).matrixTransform(svg.getScreenCTM());
                  };
                  const drag = (to) => {
                    const p = screen(...to), opts = (type) => ({ bubbles: true, pointerId: 3, clientX: p.x, clientY: p.y, buttons: type === 'pointerup' ? 0 : 1 });
                    svg.setPointerCapture = () => {};
                    svg.hasPointerCapture = () => true;
                    for (const type of ['pointerdown', 'pointermove', 'pointerup']) svg.dispatchEvent(new PointerEvent(type, opts(type)));
                    return { ...t.sliders.values };
                  };
                  t.sliders.setValues({ handle: 0, opening: 0 });
                  out.dragged = [drag(['opening', 60]), drag(['tilt', 12]), drag(['handle', 30])];
                  const typed = document.querySelector('.tpv-slider[data-slider="opening"] input');
                  typed.value = '45';
                  typed.dispatchEvent(new Event('change'));
                  out.typed = { ...t.sliders.values };
                  t.sliders.setValues({ handle: 90, opening: 0, tilt: 0 });
                  done(out);
                });
            """)
            self.assertEqual((got["sliders"], got["lines"]), (["handle", "tilt", "opening"], 3))
            self.assertEqual(got["rest"], [2, 5, 2, 598, 55, 798])
            self.assertEqual(got["open"], [2, 55, 2, 52, 651, 798])  # turned a quarter about (2, 55)
            self.assertEqual(got["bolt"], [590, 20, 612, 598, 40, 652])  # 12 mm up
            self.assertEqual(got["label"], "handle=90 tilt=0 opening=0")
            rounded = [{k: round(v, 3) for k, v in d.items()} for d in got["dragged"]]
            self.assertEqual(rounded, [{"handle": 90, "tilt": 0, "opening": 60},  # round the handle, then out
                                       {"handle": 180, "tilt": 12, "opening": 0},  # back, on round, and up
                                       {"handle": 30, "tilt": 0, "opening": 0}])
            self.assertEqual(got["typed"], {"handle": 90, "tilt": 0, "opening": 45})

            # The formulas work out here as in Python: tests/formulas.json.
            cases = (Path(__file__).resolve().parent / "formulas.json").read_text()
            bad = self.m.run(f"""
                import('/viewer/motion.js').then((M) => {{
                  const cases = {cases}, bad = [];
                  for (const [text, values, want] of cases.values) {{
                    const v = M.evaluate(M.parse(text), values), got = Number.isFinite(v) ? v : null;
                    if ((got === null) !== (want === null)
                        || (want !== null && Math.abs(got - want) > 1e-9 * Math.max(1, Math.abs(want)))) bad.push([text, got, want]);
                  }}
                  for (const [text, want] of cases.errors) {{
                    try {{ M.parse(text); bad.push([text, 'no error']); }} catch (e) {{ if (!e.message.includes(want)) bad.push([text, e.message]); }}
                  }}
                  done(bad);
                }});
            """)
            self.assertEqual(bad, [])

            # The plan, with the sliders where they start: no other window of the scene is open to say
            # where they are. While one moves, the moving parts are cut live from the 3D view's
            # triangles; once it rests, the exact drawing comes.
            self.open_viewer("moving/sash.step#plan")
            got = self.m.run("""
                until(() => tp.sliders.on && tp.state.sheetPose === 'handle=0 tilt=0 opening=0', () => {
                  const groups = () => Object.fromEntries(tp.state.root.querySelectorAll('g').values()
                    .filter((g) => g.getAttributeNS('http://www.inkscape.org/namespaces/inkscape', 'label'))
                    .map((g) => [g.getAttributeNS('http://www.inkscape.org/namespaces/inkscape', 'label'), g]));
                  tp.sliders.setValues({ handle: 90, opening: 60 }, false);  // dragging
                  until(() => tp.state.root.querySelector('.tpv-live path'), () => {
                    const profile = groups().profile, live = profile.querySelector('.tpv-live path:last-child');
                    const liveBox = live.getBBox();
                    const out = { hidden: [...profile.querySelectorAll(':scope > path')].every((p) => p.classList.contains('tpv-live-off')),
                                  frameLive: !!groups().frame.querySelector('.tpv-live'), pose: tp.state.sheetPose };
                    until(() => tp.state.sheetPose === 'handle=90 tilt=0 opening=60', () => {
                      const cuts = [...groups().profile.querySelectorAll(':scope > path[id*="-cut-"]')].map((c) => c.getBBox());
                      const exact = { x: Math.min(...cuts.map((b) => b.x)), y: Math.min(...cuts.map((b) => b.y)) };  // both stiles
                      exact.width = Math.max(...cuts.map((b) => b.x + b.width)) - exact.x;
                      exact.height = Math.max(...cuts.map((b) => b.y + b.height)) - exact.y;
                      out.off = Math.max(...['x', 'y', 'width', 'height'].map((k) => Math.abs(exact[k] - liveBox[k])));
                      out.left = tp.state.root.querySelectorAll('.tpv-live, .tpv-live-off').length;
                      out.view = tp.state.root.querySelector('metadata').innerHTML.match(/pose="([^"]*)"/)[1];
                      // Another window moving the sliders moves them here too.
                      new BroadcastChannel('tracepaper-motion').postMessage(
                        { scene: 'moving/sash.step', values: { handle: 90, tilt: 0, opening: 30 }, settled: true });
                      until(() => tp.state.sheetPose === 'handle=90 tilt=0 opening=30', () => {
                        out.heard = tp.sliders.values;
                        stroke([[100, 100], [140, 120]]);
                        tp.save().then(() => done(out));
                      });
                    });
                  });
                });
            """)
            self.assertEqual((got["hidden"], got["frameLive"], got["pose"]), (True, False, "handle=0 tilt=0 opening=0"))
            self.assertLess(got["off"], 0.2)  # the live section, to within the 3D view's triangles
            self.assertEqual((got["left"], got["view"]), (0, "handle=90 tilt=0 opening=60"))
            self.assertEqual(got["heard"], {"handle": 90, "tilt": 0, "opening": 30})
            view = ET.parse(moving / "sash.step#plan.sketch.svg").getroot().find(f"{SVG}metadata/{TP}view")
            self.assertEqual(view.get("pose"), "handle=90 tilt=0 opening=30")

            # A 2D scene's parts move in the drawing as they are.
            self.open_viewer("moving/profile.step")
            moved = self.m.run("""
                until(() => tp.sliders.on, () => {
                  tp.sliders.setValues({ shift: 10 }, false);
                  const pin = [...tp.state.root.querySelectorAll('g')].find((g) => g.getAttributeNS(
                    'http://www.inkscape.org/namespaces/inkscape', 'label') === 'pin');
                  done(pin.getAttribute('transform'));
                });
            """)
            self.assertEqual(moved, "scale(1,-1) matrix(1 0 0 1 10 0)")
        finally:
            self.m.run("for (const t of [window.tracepaper, window.tracepaper3d]) if (t) t.state.dirty = false; done();")
            shutil.rmtree(moving)

    def test_fields_arrows_and_mesh(self):
        scenes = self.dir / "fields"
        shutil.copytree(GEOMETRY, scenes, ignore=shutil.ignore_patterns("*.py", "*.sketch.svg"))
        try:
            # The cantilever: stress on quadrilaterals, the displacement as arrows, the load along a
            # line and the support's reactions at the nodes of another.
            self.open_viewer("fields/beam.step")
            got = self.m.run("""
                until(() => tp.fieldView.fields.length === 4, () => {
                  const fv = tp.fieldView, by = Object.fromEntries(fv.fields.map((f) => [f.name, f]));
                  const set = (name, key, value) => { fv.settings.get(name)[key] = value; fv.update(by[name]); };
                  const shown = (el) => !el.closest('[display="none"]');
                  const out = { names: fv.fields.map((f) => f.name),
                                colours: Object.fromEntries(fv.fields.map((f) => [f.name, shown(f.colours)])),
                                arrows: Object.fromEntries(fv.fields.map((f) => [f.name, f.arrows.length])),
                                pivot: by.reaction.pivot, lines: by.load.lines.length };
                  set('stress', 'mesh', true);
                  const mesh = by.stress.layer.querySelector('.tpv-field-extra');
                  out.sides = (mesh.getAttribute('d').match(/M/g) || []).length;
                  set('reaction', 'values', true);
                  out.labels = [...by.reaction.arrowGroup.querySelectorAll('text')].map((t) => t.textContent);
                  const a = by.reaction.arrows.find((r) => r.v === Math.max(...by.reaction.arrows.map((q) => q.v)));
                  const long = () => Math.hypot(a.ends[1][0] - a.ends[0][0], a.ends[1][1] - a.ends[0][1]);
                  const before = long();
                  set('reaction', 'length', 2);
                  out.longer = long() / before;
                  out.tipAtNode = a.ends[1].map((c) => +c.toFixed(4)).join(' ') === a.at.map((c) => +c.toFixed(4)).join(' ');
                  const m = by.reaction.arrowGroup.getScreenCTM();
                  const tip = new DOMPoint(...a.ends[1]).matrixTransform(m);
                  out.atArrow = fv.valueAt(tip.x - 1, tip.y);
                  const band = by.load.lines[by.load.lines.length - 1].el.getBoundingClientRect();
                  out.onBand = fv.valueAt(band.x + band.width / 2, band.y + band.height / 2);
                  set('displacement', 'scale', 0);
                  const d = by.displacement.arrows[0];
                  out.unmoved = d.ends[0].map((c) => +c.toFixed(4)).join(' ') === d.at.map((c) => +c.toFixed(4)).join(' ');
                  out.panel = [...document.querySelectorAll('.tpv-field[data-field="displacement"] input[type="checkbox"]')]
                    .map((c) => c.parentNode.textContent.trim());
                  done(out);
                });
            """)
            self.assertEqual(got["names"], ["stress", "displacement", "load", "reaction"])
            self.assertEqual(got["colours"], {"stress": True, "displacement": False, "load": True, "reaction": False})
            self.assertEqual(got["arrows"]["stress"], 0)
            self.assertTrue(10 < got["arrows"]["displacement"] < 155)  # thinned out
            self.assertEqual(got["arrows"]["reaction"], 5)
            self.assertEqual((got["pivot"], got["lines"]), ("tip", 30))
            self.assertEqual(got["sides"], 30 * 5 + 31 * 4)  # quadrilaterals, not their triangles
            self.assertEqual(len(got["labels"]), 5)
            self.assertAlmostEqual(got["longer"], 2, places=3)
            self.assertTrue(got["tipAtNode"])  # a force on the fixed end, pushing on it
            self.assertRegex(got["atArrow"], r"^reaction \d+(\.\d+)? N \(-?\d")
            self.assertRegex(got["onBand"], r"^load 1\.9\d* N/mm$")
            self.assertTrue(got["unmoved"])
            self.assertEqual(got["panel"], ["Arrows", "Values", "Colours", "Mesh"])
            if os.environ.get("TRACEPAPER_SCREENSHOT"):
                png = self.m.call("WebDriver:TakeScreenshot", {"full": False, "hash": False})["value"]
                Path(os.environ["TRACEPAPER_SCREENSHOT"]).with_suffix(".fields.png").write_bytes(base64.b64decode(png))
            # The clip's contact: forces at bare points, in the frames where the hook touches the bump.
            self.open_viewer("fields/clip.step")
            got = self.m.run("""
                until(() => tp.frames.on && tp.fieldView.on, () => {
                  const names = () => tp.fieldView.fields.map((f) => f.name);
                  const first = names();
                  for (let i = 0; i < 5; i++) tp.frames.step(1);
                  until(() => names().length === 2, () => {
                    const f = tp.fieldView.fields[1];
                    done({ first, then: names(), arrows: f.arrows.length, pivot: f.pivot });
                  });
                });
            """)
            self.assertEqual(got, {"first": ["strain"], "then": ["strain", "contact force"], "arrows": 3, "pivot": "tip"})
        finally:
            shutil.rmtree(scenes)

    def test_tree_panel_width(self):
        drag = """
            const main = document.querySelector('main'), divider = document.querySelector('.tpv-splitter');
            const panel = () => Math.round(document.querySelector('.tpv-panel').getBoundingClientRect().width);
            const view = () => Math.round(document.querySelector('.tpv-stage-wrap').getBoundingClientRect().width);
            const press = (type, x) => divider.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true,
              pointerId: 1, pointerType: 'mouse', isPrimary: true, button: 0, clientX: x,
              clientY: main.getBoundingClientRect().top + 100 }));
        """
        for view in ("section-A.svg", "bracket.glb"):  # sheets and models alike
            with self.subTest(view):
                self.open_viewer(view)
                got = self.m.run(drag + """
                    const before = { panel: panel(), view: view() };
                    const x = divider.getBoundingClientRect().left + 4;
                    press('pointerdown', x); press('pointermove', x - 150); press('pointerup', x - 150);
                    done({ before, after: { panel: panel(), view: view() } });
                """)
                self.assertEqual(got["after"]["panel"], got["before"]["panel"] + 150)
                self.assertEqual(got["after"]["view"], got["before"]["view"] - 150)
        self.open_viewer("section-A.svg")  # another window: the width is remembered
        self.assertEqual(self.m.run(drag + "done(panel());"), got["after"]["panel"])
        self.assertEqual(self.m.run(drag + "divider.dispatchEvent(new MouseEvent('dblclick', { bubbles: true }));"
                                           "done(panel());"), 220)  # the usual width again

    def test_mouse_starts_with_neither_tool(self):
        # Pen and Erase are off at first: the left button only moves labels. Each switches on
        # and off, with its button or its key, and Esc switches off whichever is on.
        self.open_viewer()
        got = self.m.run("""
            const pressed = () => ['pen', 'erase'].map((t) => document.querySelector(`[data-tool=${t}]`).getAttribute('aria-pressed'));
            const key = (k) => window.dispatchEvent(new KeyboardEvent('keydown', { key: k }));
            const seen = [[tp.state.tool, ...pressed(), !!document.querySelector('[data-tool=move]')]];
            document.querySelector('[data-tool=pen]').click();
            seen.push([tp.state.tool, ...pressed()]);
            document.querySelector('[data-tool=pen]').click();
            key('x');
            seen.push([tp.state.tool, ...pressed()]);
            key('Escape');
            seen.push([tp.state.tool, ...pressed()]);
            done(seen);
        """)
        self.assertEqual(got, [["move", "false", "false", False], ["pen", "true", "false"],
                               ["erase", "false", "true"], ["move", "false", "false"]])

    def test_angular_dimension(self):
        # An angle's arc and label can be grabbed. Dragging the label moves the arc out or in
        # with it, and the label along the arc, even past a leg; undo puts it back.
        self.open_viewer("wedge.svg")
        got = self.m.run("""
            tp.setTool('move');
            const g = document.getElementById('d-tip');
            const at = (r, t) => screen(g.parentNode, r * Math.cos(t), r * Math.sin(t));  // round the tip
            const sweep = Math.atan2(35, 60);
            const grabs = (p) => { fire('pointermove', p, 'mouse'); return g.classList.contains('tpv-hover'); };
            const hover = { arc: grabs(at(30, 0.1 * sweep)), inside: grabs(at(20, 0.1 * sweep)) };
            const drag = (from, to) => {
              fire('pointerdown', from, 'mouse'); fire('pointermove', to, 'mouse'); fire('pointerup', to, 'mouse');
              const a = tp.A.read(g);
              return { offset: a.offset, textAt: a.textAt, d: g.querySelector('path').getAttribute('d') };
            };
            const out = drag(at(30, 0.5 * sweep), at(40, 0.5 * sweep));
            const round = drag(at(40, 0.5 * sweep), at(40, 1.3 * sweep));
            const undone = [tp.undo(), tp.undo()].length && tp.A.read(g);
            done({ hover, out, round, undone: [undone.offset, undone.textAt, g.getAttributeNS(tp.A.TP_NS, 'text-at')] });
        """)
        self.assertEqual(got["hover"], {"arc": True, "inside": False})
        self.assertEqual((got["out"]["offset"], got["out"]["textAt"]), (40, 0.5))
        self.assertIn(" A40 40 0 0 1 ", got["out"]["d"])
        self.assertEqual((got["round"]["offset"], got["round"]["textAt"]), (40, 1.3))
        # The arc goes on past the leg to the label, and the leg reaches out to the arc.
        end = got["round"]["d"].split(" A40 40 0 0 1 ")[1].split()[:2]
        self.assertGreater(math.degrees(math.atan2(float(end[1]), float(end[0]))), 1.3 * math.degrees(math.atan2(35, 60)))
        self.assertEqual(got["undone"], [30, 0.5, None])

    def test_panning(self):
        # The middle button, or Shift or Space with the left, pans, whatever the tool. The right
        # button doesn't (in the 3D view it turns the model); in Measure a right click starts again.
        self.open_viewer("tree.svg")
        got = self.m.run("""
            const drag = (button, from, to, keys = {}) => {
              const send = (type, p) => stage.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true,
                pointerId: 3, pointerType: 'mouse', isPrimary: true, clientX: p.x, clientY: p.y, ...keys,
                button: type === 'pointermove' ? -1 : button, buttons: type === 'pointerup' ? 0 : 1 << button }));
              send('pointerdown', from);
              for (let i = 1; i <= 4; i++) send('pointermove', { x: from.x + (to.x - from.x) * i / 4, y: from.y + (to.y - from.y) * i / 4 });
              send('pointerup', to);
            };
            const panned = (button, keys, space) => {
              if (space) window.dispatchEvent(new KeyboardEvent('keydown', { key: ' ' }));
              const p = screen(tp.state.ref, 20, 10), { x, y, s } = tp.state.cam;
              drag(button, p, { x: p.x + 30, y: p.y + 20 }, keys);
              if (space) window.dispatchEvent(new KeyboardEvent('keyup', { key: ' ' }));
              return [tp.state.cam.x - x, tp.state.cam.y - y, tp.state.cam.s / s];
            };
            const out = {};
            for (const tool of ['move', 'pen', 'measure']) {
              tp.setTool(tool);
              out[tool] = { middle: panned(1), shift: panned(0, { shiftKey: true }), space: panned(0, {}, true) };
            }
            out.ink = tp.state.ink.children.length;
            out.right = panned(2);
            tp.setTool('move');
            out.left = panned(0);  // the left button alone doesn't move the sheet
            out.shiftRight = [panned(2, { shiftKey: true }), !!document.querySelector('[data-tool=pan]')];  // without a middle button
            tp.setTool('measure');
            const pick = (x, y) => { const p = screen(tp.state.ref, x, y); tp.measure.pick(p.x, p.y); };
            pick(0, 0); pick(40, 0);
            const p = screen(tp.state.ref, 20, 10);
            out.picked = tp.measure.picks.length;
            drag(2, p, { x: p.x + 1, y: p.y });
            out.clearedByClick = tp.measure.picks.length;
            tp.setTool('move');
            done(out);
        """)
        for tool in ("move", "pen", "measure"):
            for way, moved in got[tool].items():
                self.assertEqual(moved, [30, 20, 1], (tool, way))
        self.assertEqual(got["ink"], 0)
        self.assertEqual(got["left"], [0, 0, 1])
        self.assertEqual(got["shiftRight"], [[30, 20, 1], False])
        self.assertEqual(got["right"], [0, 0, 1])
        self.assertEqual((got["picked"], got["clearedByClick"]), (2, 0))

    def test_plot(self):
        # A plot is drawn as a sheet: its series are nodes of the tree, the pointer reads the
        # data's values and the nearest point of a series shown, and a sketch is saved next to it.
        bands = [50, 100, 200, 400, 800, 1600, 3200]
        save_plot(self.dir / "loss.plot.json", {
            "title": "Loss", "x": {"label": "frequency", "unit": "Hz", "scale": "log"},
            "y": {"label": "loss", "unit": "dB"},
            "series": [{"name": "pane", "kind": "values", "x": bands, "y": [20 + 5 * k for k in range(7)],
                        "low": [19 + 5 * k for k in range(7)], "high": [22 + 5 * k for k in range(7)]},
                       {"name": "pane fine", "detail-of": "pane", "x": [50, 3200], "y": [20, 50]},
                       {"name": "laminated", "x": bands, "y": [30 + 5 * k for k in range(7)]}]})
        self.open_viewer("loss.plot.json")
        got = self.m.run("""
            const tree = [...document.querySelectorAll('#tpv-layers .tpv-node-name')].map((n) => n.textContent);
            const at = (x, y) => screen(tp.state.ref, x, y);
            const panel = tp.state.plot.panels[0];
            const point = (f, db) => at(panel.x.at(f), panel.y.at(db));
            const read = (p) => { fire('pointermove', p, 'mouse'); return document.getElementById('tpv-coords').textContent; };
            const onPoint = read(point(200, 30));
            const between = read(point(300, 40));
            tp.setLayerVisible('pane', false);
            const hidden = read(point(200, 30));
            tp.setLayerVisible('pane', true);
            stroke([[panel.x.at(400), panel.y.at(38)], [panel.x.at(800), panel.y.at(44)]]);
            tp.save().then(() => done({ tree, onPoint, between, hidden }));
        """)
        self.assertEqual(got["tree"], ["Sketch", "laminated", "pane", "Axes"])  # topmost first, as on drawings
        self.assertEqual(got["onPoint"], "frequency 200 Hz   loss 30 dB   pane: 200 Hz, 30 dB (29 … 32)")
        self.assertTrue(got["between"].startswith("frequency 300 Hz   loss 40 dB"), got["between"])
        self.assertNotIn("pane:", got["between"])  # no point near
        self.assertEqual(got["hidden"], "frequency 200 Hz   loss 30 dB")
        sketch = self.dir / "loss.plot.json.sketch.svg"
        self.assertTrue(sketch.is_file())
        report = inspect(sketch, Path(self.tmp.name) / "images")
        self.assertIn("frequency 400 Hz..800 Hz, loss 38 dB..44 dB", report)
        sketch.unlink()

    def test_dimension_text_smaller_or_larger(self):
        # The toolbar steps the dimensions' text through the ISO heights, and their arrowheads
        # with it; the notes keep the drawing's. This browser remembers it for the view, and
        # a sketch saved meanwhile shows the dimensions as they were seen.
        sheet = Sheet("Text sizes")
        sheet.layer("Outline").path("box", PathBuilder().move(0, 0).line(40, 0).line(40, 20).line(0, 20).close())
        sheet.layer("Dimensions").linear("d-w", (0, 0), (40, 0), "40", dir="x", offset=-8)
        sheet.layer("Notes").text("note-1", (0, -20), "A note")
        sheet.save(self.dir / "text-sizes.svg")
        self.open_viewer("text-sizes.svg")
        look = """
            const g = document.getElementById('d-w');
            const heads = g.querySelectorAll('path')[1].getAttribute('d');
            return { fs: tp.fontSizeOf(g), own: g.getAttribute('font-size'), heads,
                     note: tp.fontSizeOf(document.getElementById('note-1')),
                     shown: document.getElementById('tpv-text').textContent,
                     smaller: !document.getElementById('tpv-text-smaller').disabled };
        """
        before = self.m.run(f"done((() => {{ {look} }})());")
        self.assertEqual((before["fs"], before["own"], before["note"], before["shown"]), (3.5, None, 3.5, "3.5 mm"))
        smaller = self.m.run(f"""
            for (let i = 0; i < 3; i++) document.getElementById('tpv-text-smaller').click();
            done((() => {{ {look} }})());
        """)
        self.assertEqual((smaller["fs"], smaller["own"], smaller["note"], smaller["shown"]), (1.25, "1.25", 3.5, "1.25 mm"))
        self.assertNotEqual(smaller["heads"], before["heads"])
        self.open_viewer("text-sizes.svg")  # again: remembered
        again = self.m.run(f"done((() => {{ {look} }})());")
        self.assertEqual((again["fs"], again["heads"]), (1.25, smaller["heads"]))
        self.m.run("tp.state.dirty = true; tp.save().then(() => done(true));")
        saved = ET.parse(self.dir / "text-sizes.sketch.svg").getroot()
        self.assertEqual(saved.find(f".//{SVG}g[@id='d-w']").get("font-size"), "1.25")
        self.assertEqual(saved.find(f".//{SVG}text[@id='note-1']").get("font-size"), None)
        smallest = self.m.run(f"""
            for (let i = 0; i < 10; i++) document.getElementById('tpv-text-smaller').click();
            done((() => {{ {look} }})());
        """)
        self.assertEqual((smallest["fs"], smallest["smaller"]), (0.4375, False))  # an eighth: six steps
        back = self.m.run(f"""
            for (let i = 0; i < 6; i++) document.getElementById('tpv-text-larger').click();
            done({{ ...(() => {{ {look} }})(), kept: localStorage.getItem('tpv-text:text-sizes.svg') }});
        """)
        self.assertEqual((back["fs"], back["own"], back["heads"], back["kept"]), (3.5, None, before["heads"], None))
        (self.dir / "text-sizes.sketch.svg").unlink()

    def test_pick_a_colour_in_3d(self):
        # The pipette, as on a drawing: click a part, and the ink has its colour and says which
        # node's it is; the tool before comes back. Off the model there is nothing to pick.
        self.open_viewer("nested.glb")
        got = self.m.run("""
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            canvas.setPointerCapture = () => {};
            const r = canvas.getBoundingClientRect();
            const send = (type, x, y) => canvas.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true,
              pointerId: 1, pointerType: 'mouse', isPrimary: true, button: type === 'pointermove' ? -1 : 0,
              buttons: type === 'pointerup' ? 0 : 1, clientX: r.left + r.width * x, clientY: r.top + r.height * y }));
            const pressed = () => [...document.querySelectorAll('[data-tool][aria-pressed=true]')].map((b) => b.dataset.tool);
            t.ready.then(() => {
              t.frame(t.LOOKS.iso);
              const nodes = t.flatten(t.state.tree);
              // A point of the window with a part under it, found by looking.
              let at = null, hit = null;
              for (let i = 1; i < 20 && !hit; i++) for (let j = 1; j < 20 && !hit; j++) {
                hit = t.partAt(r.left + r.width * i / 20, r.top + r.height * j / 20);
                if (hit) at = [i / 20, j / 20];
              }
              const node = nodes.find((n) => n.key === hit.from);
              document.querySelector('[data-tool=pen]').click();
              document.querySelector('[data-tool=pick]').click();
              const picking = pressed();
              send('pointerdown', 0.001, 0.001);  // the corner: no part there
              const missed = [pressed(), document.querySelector('.tpv-picked').hidden];
              send('pointerdown', ...at);
              send('pointerup', ...at);
              const after = pressed(), swatch = document.querySelector('.tpv-picked');
              send('pointerdown', 0.3, 0.3);
              send('pointermove', 0.5, 0.4);
              send('pointerup', 0.5, 0.4);
              const stroke = document.getElementById('tp-sketch').lastElementChild;
              const out = { hit, known: !!node, own: node.obj.userData.own.userData.materials.map((m) => '#' + m.color.getHexString()),
                            picking, missed, after, shown: [swatch.hidden, swatch.dataset.color, swatch.getAttribute('aria-pressed')],
                            stroke: [stroke.getAttribute('stroke'), stroke.getAttributeNS('urn:tracepaper:0', 'color-from')] };
              document.querySelector('[data-color]').click();  // a pen colour again: no longer a part's
              send('pointerdown', 0.3, 0.5);
              send('pointermove', 0.5, 0.6);
              send('pointerup', 0.5, 0.6);
              out.plain = document.getElementById('tp-sketch').lastElementChild.getAttributeNS('urn:tracepaper:0', 'color-from');
              t.ink.clear();
              t.setTool('move');
              t.state.dirty = false;
              done(out);
            });
        """)
        hit = got["hit"]
        self.assertTrue(got["known"])
        self.assertIn(hit["color"], got["own"])
        self.assertEqual((got["picking"], got["missed"], got["after"]), (["pick"], [["pick"], True], ["pen"]))
        self.assertEqual(got["shown"], [False, hit["color"], "true"])
        self.assertEqual(got["stroke"], [hit["color"], hit["from"]])
        self.assertIsNone(got["plain"])

    def test_line_arrow_and_text_tools(self):
        # The mouse's exact tools (SPEC.md §3.2), on a sheet. Line and Arrow draw one graph: a
        # click puts a vertex, joined to the one started from; edges that end at a point share
        # its vertex, which a drag moves with all of them. Text is typed. The eraser takes
        # each edge and text whole, and each step undoes.
        self.open_viewer()
        got = self.m.run("""
            const at = (x, y) => screen(tp.state.ref, x, y);
            const click = (x, y) => { fire('pointerdown', at(x, y), 'mouse'); fire('pointerup', at(x, y), 'mouse'); };
            const drag = (a, b) => { fire('pointerdown', at(...a), 'mouse'); fire('pointermove', at(...b), 'mouse'); fire('pointerup', at(...b), 'mouse'); };
            const TP = 'urn:tracepaper:0', ink = () => [...tp.state.ink.children];
            const edges = () => ink().filter((p) => p.localName === 'path').map((p) => p.getAttributeNS(TP, 'tool') + ' ' + p.getAttribute('d').split(' M')[0]);
            const tool = (name) => document.querySelector(`[data-tool="${name}"]`).click();
            const key = (k) => window.dispatchEvent(new KeyboardEvent('keydown', { key: k }));
            tool('line');
            click(10, 5); click(30, 5); click(30, 20);
            fire('pointermove', at(20, 30), 'mouse');
            const rubber = ink().at(-1).getAttribute('d'); // from the vertex started from to the pointer
            click(10, 5); // onto the first vertex: a triangle, and on from there
            key('Enter'); // stops
            const triangle = edges();
            click(30, 20); click(50, 20); // from a vertex, a branch
            stage.dispatchEvent(new PointerEvent('pointerdown', { bubbles: true, cancelable: true, pointerId: 7, pointerType: 'mouse',
              button: 2, buttons: 2, clientX: at(70, 30).x, clientY: at(70, 30).y })); // a right click stops going on
            const stopped = tp.shapes.start;
            click(80, 30); // a start with nothing to follow
            key('Escape');
            const still = tp.state.tool, started = tp.shapes.start; // Esc stopped going on, kept the tool
            tool('arrow');
            click(60, 5); click(30, 5); // an arrow onto a vertex, going on from there as a line does
            const afresh = tp.shapes.start && tp.shapes.start.at.join(' ');
            key('Enter');
            const graph = edges();
            drag([30, 5], [35, 0]); // a vertex of three edges
            const moved = edges();
            tp.undo();
            const unmoved = edges();
            drag([50, 20], [30, 20]); // dropped on another vertex: its edge is gone
            const merged = edges().length;
            tp.undo();
            // Text: a vertex's text. On empty space, a new vertex with one; on a vertex, its own.
            const typed = (value) => new Promise((resolve) => setTimeout(() => {
              const input = document.querySelector('.tpv-textentry');
              input.value = value;
              input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
              resolve();
            }, 50));
            const frames = () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve)));
            tool('text');
            (async () => {
              click(20, 40);
              await typed(' R5, 2 mm deeper ');
              const t = ink().at(-1);
              const text = [t.localName, t.getAttributeNS(TP, 'tool'), t.textContent, t.getAttribute('transform'),
                            t.getAttribute('fill'), !document.querySelector('.tpv-textentry')];
              click(30, 5); // a vertex of the graph, without a text yet
              await typed('corner');
              const corner = ink().at(-1);
              const onVertex = [corner.textContent, corner.getAttribute('transform')];
              click(30, 5); // again: folded away
              const folded = [corner.textContent, corner.getAttributeNS(TP, 'note')];
              click(30, 5); // and back out
              const unfolded = [corner.textContent, corner.getAttributeNS(TP, 'note')];
              const r0 = t.getBoundingClientRect();
              const on = { x: r0.left + r0.width / 2, y: r0.top + r0.height / 2 };
              fire('pointerdown', on, 'mouse'); fire('pointerup', on, 'mouse'); // on the text itself: typed again
              await typed('R6');
              const retyped = t.textContent;
              tp.undo();
              // An edge takes a text by a click on it: at its middle, folded by another click.
              click(20, 5);
              await typed('top');
              const top = ink().at(-1);
              const onEdge = [top.textContent, top.getAttributeNS(TP, 'on'), top.getAttribute('transform')];
              click(20, 5);
              const edgeFolded = [top.textContent, top.getAttributeNS(TP, 'note')];
              click(20, 5);
              drag([30, 5], [35, 0]); // the vertex, with its edges, its text and its edges' texts
              const together = [edges()[0], corner.getAttribute('transform'), top.getAttribute('transform')];
              tp.undo();
              const apart = top.getAttribute('transform');
              const steps = tp.state.undo.length;
              await frames();
              const dots = document.querySelectorAll('.tpv-node').length;
              // With no tool, a click on a text folds it away, and one on its "…" brings it back.
              tp.setTool('move');
              const onText = () => { const b = t.getBoundingClientRect(); return { x: b.left + b.width / 2, y: b.top + b.height / 2 }; };
              let q = onText(); fire('pointerdown', q, 'mouse'); fire('pointerup', q, 'mouse');
              const noTool = [t.textContent];
              q = onText(); fire('pointerdown', q, 'mouse'); fire('pointerup', q, 'mouse');
              noTool.push(t.textContent);
              click(20, 40); // or one on its vertex, as with Text on
              noTool.push(t.textContent);
              click(20, 40);
              tool('erase');
              const r = t.getBoundingClientRect();
              const over = { x: r.left + r.width / 2, y: r.top + r.height / 2 };
              fire('pointerdown', over, 'mouse'); fire('pointerup', over, 'mouse');
              fire('pointerdown', at(20, 4), 'mouse'); fire('pointermove', at(20, 5), 'mouse'); fire('pointerup', at(20, 5), 'mouse');
              const erased = [edges().length, ink().filter((p) => p.localName === 'text').map((p) => p.textContent)];
              tp.undo(); tp.undo();
              await frames();
              done({ rubber, triangle, still, started, stopped, afresh, graph, moved, unmoved, merged, text, onVertex, folded,
                     unfolded, retyped, noTool, onEdge, edgeFolded, together, apart, steps, dots, erased, back: ink().length,
                     hidden: document.querySelectorAll('.tpv-node').length });
            })();
        """)
        self.assertEqual(got["rubber"], "M30 20 L20 30")
        self.assertEqual(got["triangle"], ["line M10 5 L30 5", "line M30 5 L30 20", "line M30 20 L10 5"])
        self.assertEqual([got["still"], got["started"], got["stopped"], got["afresh"]], ["line", None, None, "30 5"])
        self.assertEqual(got["graph"], got["triangle"] + ["line M30 20 L50 20", "arrow M60 5 L30 5"])
        # (30, 5) is one vertex of two of the triangle's edges and of the arrow.
        self.assertEqual(got["moved"], ["line M10 5 L35 0", "line M35 0 L30 20", "line M30 20 L10 5", "line M30 20 L50 20",
                                        "arrow M60 5 L35 0"])
        self.assertEqual(got["unmoved"], got["graph"])
        self.assertEqual(got["merged"], 4)
        self.assertEqual(got["text"], ["text", "text", "R5, 2 mm deeper", "translate(20 40) scale(1,-1)", "#e11d48", True])
        self.assertEqual(got["onVertex"], ["corner", "translate(30 5) scale(1,-1)"])
        self.assertEqual(got["folded"], ["…", "corner"])
        self.assertEqual(got["unfolded"], ["corner", None])
        self.assertEqual(got["retyped"], "R6")
        self.assertEqual(got["noTool"], ["…", "R5, 2 mm deeper", "…"])
        self.assertEqual(got["onEdge"], ["top", "edge", "translate(20 5) scale(1,-1) rotate(0)"])  # along its edge
        self.assertEqual(got["edgeFolded"], ["…", "top"])
        self.assertEqual(got["together"], ["line M10 5 L35 0", "translate(35 0) scale(1,-1)",
                                           "translate(22.5 2.5) scale(1,-1) rotate(11.3)"])
        self.assertEqual(got["apart"], "translate(20 5) scale(1,-1) rotate(0)")
        self.assertEqual(got["steps"], 8)  # five edges and three texts
        self.assertEqual(got["dots"], 6)  # the graph's vertices, shared ones once, and the text's own: an edge's text has none
        self.assertEqual(got["erased"], [4, ["corner"]])  # a text, and the one edge the eraser crossed, with its text
        self.assertEqual(got["back"], 8)
        self.assertEqual(got["hidden"], 0)  # with the eraser on, no dots

        # Over a 3D view, the same tools, beside the pen.
        self.open_viewer("core.glb")
        got = self.m.run("""
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            const layer = document.getElementById('tp-sketch'), r = canvas.getBoundingClientRect();
            const send = (type, fx, fy) => canvas.dispatchEvent(new PointerEvent(type, {
              bubbles: true, cancelable: true, pointerId: 9, pointerType: 'mouse', isPrimary: true,
              clientX: r.left + fx * r.width, clientY: r.top + fy * r.height,
              button: type === 'pointermove' ? -1 : 0, buttons: type === 'pointerup' ? 0 : 1 }));
            const click = (fx, fy) => { send('pointerdown', fx, fy); send('pointerup', fx, fy); };
            const ends = (p) => p.getAttribute('d').split(' M')[0].slice(1).split(' L');
            t.ready.then(() => {
              document.querySelector('[data-tool="line"]').click();
              click(0.3, 0.3); click(0.5, 0.3); click(0.5, 0.5); click(0.5, 0.5); // the vertex started from again: stops
              document.querySelector('[data-tool="arrow"]').click();
              const pressed = [...document.querySelectorAll('[data-tool][aria-pressed="true"]')].map((b) => b.dataset.tool);
              click(0.7, 0.7); click(0.5, 0.5); // onto the line's last vertex
              const [a, b, arrow] = [...layer.children];
              send('pointerdown', 0.5, 0.5); send('pointermove', 0.55, 0.6); send('pointerup', 0.55, 0.6);
              // The arrow goes on from the vertex it ended on: the line to the pointer is no edge.
              done({ pressed, tools: [...layer.children].map((p) => p.getAttributeNS('urn:tracepaper:0', 'tool')).filter(Boolean),
                     shared: ends(a)[1] === ends(b)[0], onto: ends(arrow)[1] === ends(b)[1], together: ends(arrow)[1] === ends(b)[1] });
            });
        """)
        self.assertEqual(got["pressed"], ["arrow"])
        self.assertEqual(got["tools"], ["line", "line", "arrow"])
        self.assertTrue(got["shared"] and got["onto"] and got["together"], got)

    def test_erase_with_the_mouse(self):
        # On a sheet: Erase takes the strokes the mouse drags over, whole, and Undo brings them back.
        self.open_viewer()
        got = self.m.run("""
            stroke([[10, 5], [20, 5]]);
            stroke([[10, 15], [20, 15]]);
            document.querySelector('[data-tool="erase"]').click();
            const cursor = stage.style.cursor;
            fire('pointerdown', screen(tp.state.ref, 15, 0), 'mouse');
            fire('pointermove', screen(tp.state.ref, 15, 5), 'mouse');
            fire('pointerup', screen(tp.state.ref, 15, 8), 'mouse');
            const left = [...tp.state.ink.children].map((p) => p.getAttribute('d'));
            tp.undo();
            const ring = new Image();
            ring.src = cursor.match(/url\\("(.*)"\\)/)[1];
            ring.decode().then(() => done({ cursor: [ring.width, ring.height], left, back: tp.state.ink.children.length }),
                               () => done({ cursor: null, left, back: tp.state.ink.children.length }));
        """)
        self.assertEqual(got["cursor"], [22, 22])  # the eraser's ring, as far as it reaches
        self.assertEqual(got["left"], ["M10 15 L20 15"])
        self.assertEqual(got["back"], 2)

        # Over a 3D view: Erase beside Sketch, each switching the other off.
        self.open_viewer("core.glb")
        got = self.m.run("""
            const t = window.tracepaper3d, canvas = document.getElementById('tpv-canvas');
            const layer = document.getElementById('tp-sketch'), r = canvas.getBoundingClientRect();
            const p = (fx, fy) => ({ x: r.left + fx * r.width, y: r.top + fy * r.height });
            const send = (type, q) => canvas.dispatchEvent(new PointerEvent(type, {
              bubbles: true, cancelable: true, pointerId: 9, pointerType: 'mouse', isPrimary: true, clientX: q.x,
              clientY: q.y, button: type === 'pointermove' ? -1 : 0, buttons: type === 'pointerup' ? 0 : 1 }));
            const drag = (a, b) => {
              send('pointerdown', a);
              for (let i = 1; i <= 10; i++) send('pointermove', { x: a.x + (b.x - a.x) * i / 10, y: a.y + (b.y - a.y) * i / 10 });
              send('pointerup', b);
            };
            document.querySelector('[data-tool=pen]').click();
            drag(p(0.3, 0.3), p(0.7, 0.3));
            drag(p(0.3, 0.7), p(0.7, 0.7));
            document.querySelector('[data-tool=erase]').click();
            const pressed = ['pen', 'erase'].map((tool) => document.querySelector(`[data-tool=${tool}]`).getAttribute('aria-pressed'));
            const turn = t.camera.quaternion.toArray();
            drag(p(0.5, 0.2), p(0.5, 0.4));
            const still = t.camera.quaternion.toArray().every((v, i) => v === turn[i]);
            done({ pressed, still, left: layer.children.length });
            t.setMouse(null);
            t.state.dirty = false;
        """)
        self.assertEqual(got, {"pressed": ["false", "true"], "still": True, "left": 1})

    def test_sketch_round_trip(self):
        self.open_viewer()

        # Draw, drag the height dimension 6 mm to the left, show a hidden layer, save.
        result = self.m.run("""
            stroke([[52, 9], [56, 13], [60, 16], [64, 17]]);
            tp.setTool('move');
            const g = document.getElementById('d-height');
            const c = tp.A.geometry(tp.A.read(g), tp.fontSizeOf(g)).box.center;
            fire('pointerdown', screen(g.parentNode, c[0], c[1]), 'mouse');
            fire('pointermove', screen(g.parentNode, c[0] - 6, c[1]), 'mouse');
            fire('pointerup', screen(g.parentNode, c[0] - 6, c[1]), 'mouse');
            tp.setLayerVisible('Construction', true);
            const before = { undo: tp.state.undo.length, dirty: tp.state.dirty };
            tp.save().then(() => done({ ...before, saved: !tp.state.dirty,
              status: document.getElementById('tpv-status').textContent }));
        """)
        self.assertEqual(result["undo"], 2)
        self.assertTrue(result["dirty"])
        self.assertTrue(result["saved"])
        self.assertIn("section-A.sketch.svg", result["status"])

        if os.environ.get("TRACEPAPER_SCREENSHOT"):
            png = self.m.call("WebDriver:TakeScreenshot", {"full": False, "hash": False})["value"]
            Path(os.environ["TRACEPAPER_SCREENSHOT"]).write_bytes(base64.b64decode(png))

        root = self.sketch()
        self.assertEqual(root.get(f"{TP}sketch-of"), "section-A.svg")
        layers = {g.get(f"{INK}label"): g for g in root.findall(f"{SVG}g")}
        self.assertEqual(list(layers)[-1], "Sketch")
        strokes = layers["Sketch"].findall(f"{SVG}path")
        self.assertEqual(len(strokes), 1)
        self.assertEqual((strokes[0].get("stroke-width"), strokes[0].get("vector-effect")),
                         ("2.2", "non-scaling-stroke"))  # pixels on screen, at any zoom
        xs = [float(v) for v in strokes[0].get("d").replace("M", "").replace("L", "").split()]
        self.assertEqual(len(xs), 8)
        for got, want in zip(xs, [52, 9, 56, 13, 60, 16, 64, 17]):
            self.assertAlmostEqual(got, want, delta=0.05)
        self.assertNotIn("display", layers["Construction"].get("style") or "")
        dim = root.find(f".//{SVG}g[@id='d-height']")
        self.assertEqual(dim.get(f"{TP}offset"), "15")
        self.assertIsNone(root.find(f".//*[@id='tpv-ref']"))
        self.assertIsNone(root.find(".//*[@class]"))

        # Reopening the viewer while the sketch is unhandled shows it again.
        self.open_viewer()
        reopened = self.m.run("until(() => tp.state.ink.children.length === 1 && tp.state.sketchMtime, done);")
        self.assertTrue(reopened)

        # The AI handles it: deletes the sketch file and regenerates the sheet.
        (self.dir / "section-A.sketch.svg").unlink()
        sheet = self.dir / "section-A.svg"
        sheet.write_text(sheet.read_text().replace('tp:offset="9"', 'tp:offset="15"'))
        cleared = self.m.run("""
            until(() => tp.state.ink.children.length === 0 && !tp.state.sketchMtime && !tp.state.dirty
              && document.getElementById('d-height').getAttributeNS(tp.A.TP_NS, 'offset') === '15', done);
        """)
        self.assertTrue(cleared)

        # Unsaved ink survives the sheet being regenerated underneath it.
        self.m.run("stroke([[20, 20], [25, 25]]); done(true);")
        sheet.write_text(sheet.read_text().replace('font-size="3.5"', 'font-size="3.5" '))
        kept = self.m.run("""
            const old = tp.state.root;
            until(() => tp.state.root !== old && tp.state.ink.children.length === 1 && tp.state.dirty, done);
        """)
        self.assertTrue(kept)

    def test_tablet_shows_the_view(self):
        self.open_viewer()
        hub, pen = self.server.pen_hub, self.server.pen
        hub.set_active(self.m.run("done(tp.CLIENT);"))
        hub.publish_status("connected", "test tablet", screen=True)
        self.wait_for(lambda: pen.shown)  # the view, as soon as the tablet can show it
        width, height = struct.unpack(">II", pen.shown[-1][16:24])  # from the PNG's header
        self.assertEqual((width, height), screen_size(90))

        # A stroke drawn with the pen shows on the tablet where the pen drew it.
        tw, th = tablet_size(90)
        cx, cy = tw / 2 + 10, th / 2 + 5
        sent = len(pen.shown)
        for i in range(21):
            hub.publish_frame({"x": cx - 10 + i, "y": cy, "p": 0.5, "tool": "pen", "touch": True, "done": 0})
        hub.publish_frame({"x": cx + 10, "y": cy, "p": 0, "tool": "pen", "touch": False, "done": 1700000000123456})
        self.wait_for(lambda: len(pen.shown) > sent)
        self.assertEqual(pen.done, 1700000000123456)  # the tablet can drop its own drawing of the stroke
        k = width / tw  # screen pixels per tablet mm
        ink = self.m.run(f"""
            tp.renderScreen().then((canvas) => {{
              const ctx = canvas.getContext('2d');
              const dark = (x, y) => {{ const [r, g, b] = ctx.getImageData(x, y, 1, 1).data; return r + g + b < 600; }};
              const near = (x, y) => [-2, -1, 0, 1, 2].some((d) => dark(x, y + d));  // the stroke is a few pixels wide
              done({{ on: near({round(cx * k)}, {round(cy * k)}), left: near({round((cx - 8) * k)}, {round(cy * k)}),
                      above: near({round(cx * k)}, {round((cy - 5) * k)}) }});
            }});
        """)
        self.assertEqual(ink, {"on": True, "left": True, "above": False})

        # So do zooming and panning.
        sent = len(pen.shown)
        self.m.run("tp.state.cam = { ...tp.state.cam, s: tp.state.cam.s * 1.5 }; tp.fit(); done(true);")
        self.wait_for(lambda: len(pen.shown) > sent)
        hub.publish_status("connected", "test tablet")

    def test_tablet_pen(self):
        self.open_viewer()
        hub = self.server.pen_hub
        hub.publish_status("connected", "test tablet")
        view = self.m.run("""
            tp.setTool('move');  // the pen draws whatever the mouse's tool
            until(() => tp.tablet.status?.state === 'connected' && (() => {
              const r = document.getElementById('tpv-stage').getBoundingClientRect();
              const m = tp.state.ref.getScreenCTM();
              return { w: r.width, h: r.height, left: r.left, top: r.top, a: m.a, d: m.d, e: m.e, f: m.f,
                       strokes: tp.state.ink.children.length, label: document.getElementById('tpv-pen-button').title };
            })(), done);
        """)
        self.assertTrue(view)
        tw, th = tablet_size(90)
        k = min(tw / view["w"], th / view["h"])  # tablet mm per screen px
        ax, ay = (tw - view["w"] * k) / 2, (th - view["h"] * k) / 2  # the unused strips
        self.assertIn(f"{round(view['w'] * k)} × {round(view['h'] * k)} mm", view["label"])

        def frame(x, y, touch=False, tool="pen"):
            hub.publish_frame({"x": x, "y": y, "p": 0.5 if touch else 0, "tool": tool, "touch": touch})

        def hover(x, y):
            """Hover at (x, y) on the tablet and wait for the cursor there: all frames before are handled."""
            frame(x, y)
            sx, sy = (x - ax) / k, (y - ay) / k
            self.assertTrue(self.m.run(f"""
                until(() => {{ const c = document.getElementById('tpv-pen-cursor');
                  return !c.hasAttribute('visibility') && Math.abs(c.getAttribute('cx') - {sx}) < 0.01
                    && Math.abs(c.getAttribute('cy') - {sy}) < 0.01; }}, done);"""))

        strokes = lambda: self.m.run("done(tp.state.ink.children.length);")
        cx, cy = tw / 2, th / 2
        hover(cx, cy)

        # A 20 x 20 mm square on the tablet arrives as a square, centred in the view.
        corners = [(cx - 10, cy - 10), (cx + 10, cy - 10), (cx + 10, cy + 10), (cx - 10, cy + 10), (cx - 10, cy - 10)]
        points = [(x0 + (x1 - x0) * i / 10, y0 + (y1 - y0) * i / 10)
                  for (x0, y0), (x1, y1) in zip(corners, corners[1:]) for i in range(10)] + [corners[-1]]
        for p in points:
            frame(*p, touch=True)
        hover(cx + 3, cy + 3)
        self.assertEqual(strokes(), view["strokes"] + 1)
        d = self.m.run("done(tp.state.ink.lastElementChild.getAttribute('d'));")
        nums = [float(v) for v in d.replace("M", " ").replace("L", " ").split()]
        xs, ys = nums[0::2], nums[1::2]
        side = 20 / k / abs(view["a"])  # model mm: tablet mm -> screen px -> model mm
        self.assertAlmostEqual(max(xs) - min(xs), side, delta=side * 0.01)
        self.assertAlmostEqual(max(ys) - min(ys), side, delta=side * 0.01)
        mid_x = (view["left"] + view["w"] / 2 - view["e"]) / view["a"]
        mid_y = (view["top"] + view["h"] / 2 - view["f"]) / view["d"]
        self.assertAlmostEqual((max(xs) + min(xs)) / 2, mid_x, delta=0.02)
        self.assertAlmostEqual((max(ys) + min(ys)) / 2, mid_y, delta=0.02)

        # The eraser end removes it; undo brings it back.
        frame(*corners[1], tool="eraser")
        frame(*corners[1], touch=True, tool="eraser")
        frame(*corners[1], tool="eraser")
        hover(cx, cy)
        self.assertEqual(strokes(), view["strokes"])
        self.assertEqual(self.m.run("tp.undo(); done(tp.state.ink.children.length);"), view["strokes"] + 1)

        # Touching down on the unused strip of the tablet draws nothing, even when moving into the view.
        if max(ax, ay) > 0.5:
            start = (cx, ay / 2) if ay > ax else (ax / 2, cy)
            frame(*start, touch=True)
            frame(cx, cy, touch=True)
            frame(cx, cy)
            hover(cx + 1, cy + 1)
            self.assertEqual(strokes(), view["strokes"] + 1)


if __name__ == "__main__":
    unittest.main()
