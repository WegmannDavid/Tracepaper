#!/usr/bin/env python3
"""Example: a small cabinet as a scene (SPEC.md §2), with two doors, each on a slider, and
their knob as a part to 3D print.

Writes, in folders next to this file:
- cabinet/cabinet.step (the assembly, exact, with nested groups for the viewer's tree: Carcass / top,
  Shelves / shelf 1, Doors / left door / panel, ...) and its cabinet.tp.json: two named sections
  with their dimensions, a vertical one through the left door and a plan through the knobs,
  and a slider for each door that swings it open;
- knob/knob.step and its knob.tp.json: one door knob as it is printed, base down, with a section
  through its axis. Its cap overhangs its stem, and upside down its base would: it can't be
  printed without supports.
- experimental (tracepaper/components.py), for the project page's graph: cabinet/cabinet.vars.json, the
  values the cabinet is built from; knob/knob.component.json, the knob as a parametric
  component, with two examples beside it, knob/small.step and knob/large.step.
Needs CadQuery.
"""
import json
import os
import sys
from pathlib import Path

import cadquery as cq

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))  # run from a checkout without installing

from tracepaper.views import save_scene  # noqa: E402

HERE = Path(__file__).resolve().parent
SOURCE = "examples/cabinet/make_views.py"
REGENERATE = "python3 examples/cabinet/make_views.py"

# The model, in mm: x across, y from the front (y = 0) to the back, z up.
W, D, H = 600, 350, 800
T = 18                      # board thickness
BACK = 6                    # back panel, behind the carcass
SHELVES = (270, 530)        # height of each shelf's underside
SHELF_DEPTH = D - 20        # shelves stop short of the back
GAP = 2                     # around each door, and between the two
HINGES = (100, 660)         # height of each hinge's underside
OPEN = 110                  # how far the doors swing, in degrees
SECTION_X = W / 4           # section A-A: through the left door
PLAN_Z = H / 2              # the plan: through the knobs
# The door knobs, printed: a base against the door, a stem, and a cap to hold, on one axis.
KNOB_BASE_D, KNOB_BASE_H = 32, 4
KNOB_STEM_D, KNOB_STEM_H = 14, 18
KNOB_CAP_D, KNOB_CAP_H = 38, 10
KNOB_ROUND = 4              # the cap's top edge
KNOB_HOLE_D, KNOB_HOLE = 4, 16  # for the screw through the door, from the base
KNOB_H = KNOB_BASE_H + KNOB_STEM_H + KNOB_CAP_H
KNOB_INSET = 40             # each knob's axis from the middle of the cabinet

BIRCH, SHELF, HARDBOARD = cq.Color(0.86, 0.74, 0.55), cq.Color(0.9, 0.82, 0.66), cq.Color(0.55, 0.5, 0.45)
PAINT, STEEL = cq.Color(0.25, 0.42, 0.55), cq.Color(0.7, 0.72, 0.75)
PRINTED = cq.Color(0.93, 0.55, 0.2)


def box(x0, y0, z0, x1, y1, z1) -> cq.Workplane:
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


# The knob's parameters, as the component's file lists them: name, default, range, what it is.
KNOB_PARAMETERS = (
    ("cap", KNOB_CAP_D, (24, 50), "diameter of the cap, which the hand holds"),
    ("cap height", KNOB_CAP_H, (6, 16), "height of the cap"),
    ("stem", KNOB_STEM_D, (8, 20), "diameter of the stem"),
    ("stem height", KNOB_STEM_H, (10, 30), "from the base to the cap: room for the fingers"),
    ("base", KNOB_BASE_D, (16, 40), "diameter of the base, against the door"),
)
KNOB_USED = {name: default for name, default, _, _ in KNOB_PARAMETERS}  # as the cabinet uses it
KNOB_EXAMPLES = {
    "small": {"cap": 24, "cap height": 8, "stem": 10, "stem height": 12, "base": 20},
    "large": {"cap": 50, "cap height": 14, "stem": 18, "stem height": 26, "base": 40},
}


def knob(cap=KNOB_CAP_D, cap_height=KNOB_CAP_H, stem=KNOB_STEM_D, stem_height=KNOB_STEM_H,
         base=KNOB_BASE_D) -> cq.Workplane:
    """A door knob as it is printed: its axis along z, its base on z = 0, the cap on top."""
    return (cq.Workplane("XY").circle(base / 2).extrude(KNOB_BASE_H)
            .faces(">Z").workplane().circle(stem / 2).extrude(stem_height)
            .faces(">Z").workplane().circle(cap / 2).extrude(cap_height)
            .faces(">Z").edges().fillet(min(KNOB_ROUND, cap_height / 2 - 0.5))
            .faces("<Z").workplane().hole(KNOB_HOLE_D, KNOB_HOLE))


def assembly() -> cq.Assembly:
    cabinet = cq.Assembly(name="cabinet")

    carcass = cq.Assembly(name="Carcass")
    carcass.add(box(0, 0, 0, T, D, H), name="left side", color=BIRCH)
    carcass.add(box(W - T, 0, 0, W, D, H), name="right side", color=BIRCH)
    carcass.add(box(T, 0, H - T, W - T, D, H), name="top", color=BIRCH)
    carcass.add(box(T, 0, 0, W - T, D, T), name="bottom", color=BIRCH)
    cabinet.add(carcass)

    shelves = cq.Assembly(name="Shelves")
    for i, z in enumerate(SHELVES, 1):
        shelves.add(box(T, 0, z, W - T, SHELF_DEPTH, z + T), name=f"shelf {i}", color=SHELF)
    cabinet.add(shelves)

    cabinet.add(box(0, D, 0, W, D + BACK, H), name="back panel", color=HARDBOARD)

    # The doors lie on the carcass's front, closed. Each swings about its outer front edge
    # (MOVES below), so it clears the carcass at every opening.
    doors = cq.Assembly(name="Doors")
    y0, y1 = -T - GAP, -GAP
    for name, x0, x1, knob_x in (("left door", GAP, W / 2 - GAP / 2, W / 2 - KNOB_INSET),
                                 ("right door", W / 2 + GAP / 2, W - GAP, W / 2 + KNOB_INSET)):
        door = cq.Assembly(name=name)
        door.add(box(x0, y0, GAP, x1, y1, H - GAP), name="panel", color=PAINT)
        # The knob's base on the door's front, its axis towards the person (-y).
        fitted = knob().rotate((0, 0, 0), (1, 0, 0), 90).translate((knob_x, y0, H / 2))
        door.add(fitted, name="knob", color=PRINTED)
        doors.add(door)
    cabinet.add(doors)

    hardware = cq.Assembly(name="Hardware")
    hinges = cq.Assembly(name="Hinges")
    n = 0
    for x0 in (T, W - T - 12):  # on the inside of each side
        for z in HINGES:
            n += 1
            hinges.add(box(x0, 0, z, x0 + 12, 35, z + 40), name=f"hinge {n}", color=STEEL)
    screws = cq.Assembly(name="Screws")
    n = 0
    for z in SHELVES:
        for y in (60, SHELF_DEPTH - 60):
            for x0 in (0, W - 30):  # through each side into the shelf's end
                n += 1
                pin = cq.Workplane("YZ").circle(2.5).extrude(30).translate((x0, y, z + T / 2))
                screws.add(pin, name=f"screw {n}", color=STEEL)
    hardware.add(hinges)
    hardware.add(screws)
    cabinet.add(hardware)
    return cabinet


def write_json(path: Path, data: dict) -> None:
    """Under another name first, so that the viewer never reads half a file."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def linear(id, p1, p2, dir, offset, source, **more) -> dict:
    return {"id": id, "dim": "linear", "type": "distance", "p1": list(p1), "p2": list(p2), "dir": dir,
            "offset": offset, "source": source, **more}


def meta() -> dict:
    """The scene's .tp.json: where it comes from, the doors' sliders, and the named views."""
    front = -T - GAP  # the doors' outer face, closed
    return {
        "title": "Cabinet",
        "source": SOURCE,
        "pipeline": "CadQuery",
        "regenerate": REGENERATE,
        "uses": [{"component": "../knob/knob.component.json", "with": KNOB_USED, "count": 2}],
        "reads": ["cabinet.vars.json"],
        "sliders": [{"name": "left", "unit": "°", "range": [0, OPEN]},
                    {"name": "right", "unit": "°", "range": [0, OPEN]}],
        "moves": [  # seen from above, the left door swings clockwise and the right one counter-clockwise
            {"node": "Doors / left door", "turn": {"axis": [0, 0, -1], "through": [GAP, front, 0], "by": "left"}},
            {"node": "Doors / right door",
             "turn": {"axis": [0, 0, 1], "through": [W - GAP, front, 0], "by": "right"}},
        ],
        "views": [
            # Seen from the right: the drawing's (x, y) is the model's (y, z), the front on the left.
            {"name": "section-a", "title": "section A-A", "kind": "section",
             "origin": [SECTION_X, 0, 0], "normal": [1, 0, 0], "xdir": [0, 1, 0],
             "annotations": [
                 linear("d-height", (0, 0), (0, H), "y", 90, "H", value=H),
                 linear("d-depth", (0, H), (D, H), "x", 50, "D", value=D),
                 *(linear(f"d-shelf-{i}", (D + BACK, 0), (D + BACK, z), "y", -50 * i, f"SHELVES[{i - 1}]", value=z)
                   for i, z in enumerate(SHELVES, 1)),
             ]},
            # Seen from above: the drawing's (x, y) is the model's.
            {"name": "plan", "title": "plan, through the knobs", "kind": "section",
             "origin": [0, 0, PLAN_Z], "normal": [0, 0, 1], "xdir": [1, 0, 0],
             "annotations": [
                 linear("d-width", (0, D + BACK), (W, D + BACK), "x", 50, "W", value=W),
                 linear("d-plan-depth", (W, 0), (W, D), "y", -50, "D", value=D),
             ]},
        ],
    }


def knob_meta() -> dict:
    """The knob's .tp.json: a section through its axis, where (x, y) is the model's (x, z)."""
    base, stem, cap = KNOB_BASE_D / 2, KNOB_STEM_D / 2, KNOB_CAP_D / 2
    under = KNOB_BASE_H + KNOB_STEM_H  # the cap's underside
    left = -cap - 6  # the heights, in one line left of the knob
    return {
        "title": "Door knob",
        "source": SOURCE,
        "pipeline": "CadQuery",
        "regenerate": REGENERATE,
        "uses": [{"component": "knob.component.json", "with": KNOB_USED}],
        "notes": [
            "Printed, two for the cabinet, standing as shown: base on the plate.",
            f"Needs supports: the cap overhangs the stem by {cap - stem:g} mm all round, {under:g} mm above the plate.",
            f"Base up instead, the base overhangs by {base - stem:g} mm; lying down, both do.",
        ],
        "views": [
            {"name": "section", "title": "section through the axis", "kind": "section",
             "origin": [0, 0, 0], "normal": [0, -1, 0], "xdir": [1, 0, 0],
             "annotations": [
                 linear("d-base", (-base, 0), (base, 0), "x", -6, "KNOB_BASE_D", label=f"⌀{KNOB_BASE_D:g}"),
                 linear("d-stem", (-stem, KNOB_BASE_H + KNOB_STEM_H / 2), (stem, KNOB_BASE_H + KNOB_STEM_H / 2), "x", 0,
                        "KNOB_STEM_D", label=f"⌀{KNOB_STEM_D:g}", **{"text-at": 2.1}),
                 linear("d-cap", (-cap, KNOB_H), (cap, KNOB_H), "x", 6, "KNOB_CAP_D", label=f"⌀{KNOB_CAP_D:g}"),
                 linear("d-base-h", (-base, 0), (-base, KNOB_BASE_H), "y", -base - left, "KNOB_BASE_H", **{"text-at": -1.2}),
                 linear("d-stem-h", (-stem, KNOB_BASE_H), (-stem, under), "y", -stem - left, "KNOB_STEM_H"),
                 linear("d-cap-h", (-cap, under), (-cap, KNOB_H), "y", -cap - left, "KNOB_CAP_H"),
                 linear("d-height", (cap, 0), (cap, KNOB_H), "y", -8, "KNOB_H"),
                 linear("d-overhang", (stem, under), (cap, under), "x", -5, "(KNOB_CAP_D - KNOB_STEM_D) / 2"),
             ]},
        ],
    }


if __name__ == "__main__":
    (HERE / "cabinet").mkdir(exist_ok=True)
    (HERE / "knob").mkdir(exist_ok=True)
    print(save_scene(assembly(), HERE / "cabinet" / "cabinet.step", meta()))
    printed = cq.Assembly(name="print")
    printed.add(knob(), name="knob", color=PRINTED)
    print(save_scene(printed, HERE / "knob" / "knob.step", knob_meta()))

    # Experimental: what the project is built from, for the project page's graph.
    write_json(HERE / "cabinet" / "cabinet.vars.json", {
        "title": "Cabinet", "about": "The values the cabinet is built from, in mm.", "source": SOURCE,
        "variables": [{"name": name, "value": value, "unit": "mm", "about": about} for name, value, about in (
            ("W", W, "width"), ("D", D, "depth, without the back panel"), ("H", H, "height"),
            ("T", T, "board thickness"), ("BACK", BACK, "back panel, behind the carcass"),
            ("GAP", GAP, "around each door, and between the two"),
            ("KNOB_INSET", KNOB_INSET, "each knob's axis from the middle of the cabinet"))]})
    write_json(HERE / "knob" / "knob.component.json", {
        "title": "Door knob", "about": "A base against the door, a stem, and a cap to hold, on one axis. Printed.",
        "source": SOURCE,
        "parameters": [{"name": name, "unit": "mm", "default": default, "range": list(span), "about": about}
                       for name, default, span, about in KNOB_PARAMETERS]})
    for name, values in KNOB_EXAMPLES.items():
        example = cq.Assembly(name="example")
        example.add(knob(**{k.replace(" ", "_"): v for k, v in values.items()}), name="knob", color=PRINTED)
        print(save_scene(example, HERE / "knob" / f"{name}.step", {
            "title": f"Door knob, {name}", "source": SOURCE, "pipeline": "CadQuery", "regenerate": REGENERATE,
            "uses": [{"component": "knob.component.json", "with": values}]}))
