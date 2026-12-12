"""Example: machine code for a CNC router (SPEC.md §2.14), written by hand in Python.

Writes cabinet/pull.cnc and its pull.cnc.tp.json, in the cabinet's folder next to this file: a finger pull routed into a block
of birch, as a test piece for the cabinet's doors. Three tools: an end mill clears the
recess in two passes and runs round its wall, a ball nose cuts a groove to grip behind it,
and a V bit chamfers the recess's edge. The viewer cuts the block as the code says.
"""

from pathlib import Path

from tracepaper.cnc import save_cnc

HERE = Path(__file__).resolve().parent
SOURCE = "examples/cabinet/make_cnc.py"

# The block, in mm: x along it, y across, its top at z = 0, and the code's origin at its front left top corner.
L, W, T = 150, 100, 18
SAFE = 10                   # how high the tool travels above the block
# The recess: a slot with round ends, along x in the middle of the block.
SLOT_L, SLOT_W, DEPTH, PASSES = 90, 30, 8, 2
MILL = 6                    # T1, an end mill
STEPOVER = 0.4              # of the end mill's width, between its rings
BALL = 8                    # T2, a ball nose
VEE, VEE_ANGLE = 12, 90     # T3, a V bit
GROOVE_Y, GROOVE_DEPTH = 82, 3
CHAMFER = 1.5               # how deep the V bit runs along the recess's edge
FEED, PLUNGE = 900, 300     # mm/min

TOOLS = {"1": {"shape": "flat", "diameter": MILL}, "2": {"shape": "ball", "diameter": BALL},
         "3": {"shape": "vee", "diameter": VEE, "angle": VEE_ANGLE}}


def f(v: float) -> str:
    return f"{v:.3f}".rstrip("0").rstrip(".")


def slot(inset: float, z: float, feed: int) -> list:
    """Once round the slot, `inset` inside its wall, at height z: two lines and two half circles."""
    r = SLOT_W / 2 - inset
    x0, x1, y = L / 2 - SLOT_L / 2 + SLOT_W / 2, L / 2 + SLOT_L / 2 - SLOT_W / 2, W / 2
    return [f"G0 X{f(x0)} Y{f(y - r)}", f"G1 Z{f(z)} F{PLUNGE}", f"G1 X{f(x1)} F{feed}",
            f"G3 X{f(x1)} Y{f(y + r)} I0 J{f(r)}", f"G1 X{f(x0)}", f"G3 X{f(x0)} Y{f(y - r)} I0 J{f(-r)}"]


def code() -> str:
    out = ["%", "(finger pull, test piece)", "G21 G90 G17", f"G0 Z{SAFE}"]
    out += ["(T1: the recess)", "T1 M6", "S16000 M3"]
    for k in range(1, PASSES + 1):
        z = -DEPTH * k / PASSES
        # Rings from the middle outwards, overlapping (0.4 of the tool apart), the last along the wall.
        inset = SLOT_W / 2 - MILL / 3
        while inset > MILL / 2:
            out += slot(inset, z, FEED) + [f"G0 Z{SAFE}"]
            inset -= MILL * STEPOVER
        out += slot(MILL / 2, z, FEED) + [f"G0 Z{SAFE}"]
    out += ["(T2: a groove to grip)", "T2 M6", "S14000 M3",
            f"G0 X20 Y{GROOVE_Y}", f"G1 Z{f(-GROOVE_DEPTH)} F{PLUNGE}", f"X{L - 20} F{FEED}", f"G0 Z{SAFE}"]
    out += ["(T3: the recess's edge)", "T3 M6", "S12000 M3"] + slot(0, -CHAMFER, FEED) + [f"G0 Z{SAFE}"]
    out += ["M5", "G0 X0 Y0", "M30", "%"]
    return "\n".join(out) + "\n"


def meta() -> dict:
    return {
        "title": "Finger pull, test piece",
        "source": SOURCE,
        "regenerate": f"python3 {SOURCE}",
        "stock": {"box": [0, 0, -T, L, W, 0]},
        "tools": TOOLS,
    }


if __name__ == "__main__":
    (HERE / "cabinet").mkdir(exist_ok=True)
    print(save_cnc(HERE / "cabinet" / "pull.cnc", code(), meta()))
