import json
import tempfile
import unittest
from pathlib import Path

from tracepaper import components

SHEET = '<svg xmlns="http://www.w3.org/2000/svg" width="10mm" height="10mm" viewBox="0 -10 10 10"/>'


class GraphTest(unittest.TestCase):
    """What a build folder says is built from what (SPEC.md §2.15)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.views = {}

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name, data):
        path = self.dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        return path

    def view(self, name, **meta):
        """An older view, which says what it is built from in <file name>.tp.json beside it."""
        self.views[name] = self.write(name, SHEET)
        if meta:
            self.write(name + ".tp.json", meta)

    def graph(self):
        return components.graph(self.dir, self.views)

    def test_kinds_by_name(self):
        self.assertEqual(components.kind_of("window/window.component.json"), "component")
        self.assertEqual(components.kind_of("wall.vars.json"), "variables")
        self.assertIsNone(components.kind_of("window.tp.json"))

    def test_nodes_and_edges(self):
        self.write("knob/knob.component.json", {"title": "Knob", "about": "to hold", "source": "make.py", "parameters": [
            {"name": "cap", "unit": "mm", "default": 38, "range": [24, 50], "about": "diameter"}, {"unit": "mm"}, "cap"]})
        self.write("cabinet/cabinet.vars.json", {"title": "Cabinet", "variables": [{"name": "W", "value": 600}]})
        self.write(".cache/old.vars.json", {"variables": []})  # a dot folder: not shown
        self.view("cabinet/cabinet.svg", uses=[{"component": "../knob/knob.component.json", "with": {"cap": 38}, "count": 2}],
                  reads=["cabinet.vars.json"])
        self.view("knob/small.svg", uses=[{"component": "knob.component.json"}])
        self.view("plain.svg")
        got = self.graph()
        self.assertEqual(got["problems"], [])
        self.assertEqual([(n["name"], n["kind"], n["title"]) for n in got["nodes"]],
                         [("cabinet/cabinet.vars.json", "variables", "Cabinet"), ("knob/knob.component.json", "component", "Knob")])
        knob = got["nodes"][1]
        self.assertEqual((knob["about"], knob["source"]), ("to hold", "make.py"))
        self.assertEqual(knob["rows"], [{"name": "cap", "unit": "mm", "default": 38, "range": [24, 50], "about": "diameter"}])
        self.assertEqual(got["edges"], [
            {"from": "cabinet/cabinet.svg", "to": "knob/knob.component.json", "kind": "uses", "with": {"cap": 38}, "count": 2},
            {"from": "cabinet/cabinet.svg", "to": "cabinet/cabinet.vars.json", "kind": "reads"},
            {"from": "knob/small.svg", "to": "knob/knob.component.json", "kind": "uses", "with": {}, "count": 1}])

    def test_components_and_tables_are_built_from_others_too(self):
        self.write("hinge.component.json", {"parameters": []})
        self.write("wall.vars.json", {"variables": []})
        self.write("window/window.component.json", {"parameters": [], "uses": [{"component": "../hinge.component.json"}],
                                                    "reads": ["../wall.vars.json"]})
        got = self.graph()
        self.assertEqual(got["problems"], [])
        self.assertEqual([(e["from"], e["to"], e["kind"]) for e in got["edges"]], [
            ("window/window.component.json", "hinge.component.json", "uses"),
            ("window/window.component.json", "wall.vars.json", "reads")])

    def test_says_what_is_wrong(self):
        self.write("a.component.json", {"parameters": [], "uses": [{"component": "b.component.json"}]})
        self.write("b.component.json", {"parameters": [], "uses": [{"component": "a.component.json"}]})
        self.write("broken.vars.json", "{")
        self.write("list.vars.json", "[]")
        self.view("gone.svg", uses=[{"component": "nowhere.component.json"}, "a.component.json"], reads=["../outside.vars.json", 3])
        self.view("bad.svg")
        self.write("bad.svg.tp.json", "{")
        got = self.graph()
        problems = "\n".join(got["problems"])
        self.assertIn("broken.vars.json: ", problems)
        self.assertIn("list.vars.json: not an object", problems)
        self.assertIn("bad.svg.tp.json: ", problems)
        self.assertIn('gone.svg: each of "uses" is', problems)
        self.assertIn('gone.svg: "reads" lists the paths', problems)
        self.assertIn("gone.svg: uses nowhere.component.json, which isn't in the build folder", problems)
        self.assertIn("gone.svg: reads ../outside.vars.json, which isn't in the build folder", problems)
        self.assertIn("built from itself, which can't be: a.component.json → b.component.json → a.component.json", problems)
        # What can be drawn still is: the edges between files that are there.
        self.assertEqual({(e["from"], e["to"]) for e in got["edges"]},
                         {("a.component.json", "b.component.json"), ("b.component.json", "a.component.json")})


if __name__ == "__main__":
    unittest.main()
