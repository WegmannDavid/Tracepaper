#!/usr/bin/env python3
"""Example: a small cabinet as a scene (SPEC.md §2), with two doors, each on a slider.

Writes cabinet.step (the assembly, exact, with nested groups for the viewer's tree:
Carcass / top, Shelves / shelf 1, Doors / left door / panel, ...) and cabinet.tp.json
next to this file: two named sections with their dimensions, a vertical one through the
left door and a plan through the handles, and a slider for each door that swings it open.
Needs CadQuery.
"""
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
PLAN_Z = H / 2              # the plan: through the handles

BIRCH, SHELF, HARDBOARD = cq.Color(0.86, 0.74, 0.55), cq.Color(0.9, 0.82, 0.66), cq.Color(0.55, 0.5, 0.45)
PAINT, STEEL = cq.Color(0.25, 0.42, 0.55), cq.Color(0.7, 0.72, 0.75)


def box(x0, y0, z0, x1, y1, z1) -> cq.Workplane:
    return cq.Workplane("XY").box(x1 - x0, y1 - y0, z1 - z0, centered=False).translate((x0, y0, z0))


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
    for name, x0, x1, handle_x in (("left door", GAP, W / 2 - GAP / 2, W / 2 - 40),
                                   ("right door", W / 2 + GAP / 2, W - GAP, W / 2 + 28)):
        door = cq.Assembly(name=name)
        door.add(box(x0, y0, GAP, x1, y1, H - GAP), name="panel", color=PAINT)
        door.add(box(handle_x, y0 - 25, H / 2 - 60, handle_x + 12, y0, H / 2 + 60), name="handle", color=STEEL)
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
            {"name": "plan", "title": "plan, through the handles", "kind": "section",
             "origin": [0, 0, PLAN_Z], "normal": [0, 0, 1], "xdir": [1, 0, 0],
             "annotations": [
                 linear("d-width", (0, D + BACK), (W, D + BACK), "x", 50, "W", value=W),
                 linear("d-plan-depth", (W, 0), (W, D), "y", -50, "D", value=D),
             ]},
        ],
    }


if __name__ == "__main__":
    print(save_scene(assembly(), HERE / "cabinet.step", meta()))
