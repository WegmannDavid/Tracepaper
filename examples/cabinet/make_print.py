"""Example: the cabinet's two door knobs laid out for the 3D printer, as a slicer project.

Writes print/knobs.3mf next to this file (SPEC.md §2.9): OrcaSlicer's command line arranges
two knobs on the plate of a Bambu Lab P1S, base down as knob/knob.step has them, with supports
switched on, since the cap overhangs the stem. Beside it, print/knobs.3mf.plate_1.gcode: the
G-code of a trial slice, which the viewer shows as the lines the printer lays down, supports
and all. The viewer shows the plate; open the .3mf in OrcaSlicer to slice and print. Needs
CadQuery and OrcaSlicer (its Flatpak, or `orca-slicer` on the path).
"""

import json
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

import cadquery as cq

from make_views import KNOB_USED, knob, write_json

HERE = Path(__file__).resolve().parent
WORK = HERE / ".slicer"  # a dot folder, which the viewer skips
FLATPAK = "com.orcaslicer.OrcaSlicer"
MACHINE = "Bambu Lab P1S 0.4 nozzle"
PROCESS = "0.20mm Standard @BBL X1C"
FILAMENT = "Bambu PLA Basic @BBL X1C"
SUPPORTS = {"enable_support": "1", "support_type": "tree(auto)"}


def slicer() -> tuple:
    """OrcaSlicer's command and the folder of its presets."""
    if shutil.which("orca-slicer"):
        root = Path(shutil.which("orca-slicer")).resolve().parent.parent
        return ["orca-slicer"], root / "share/OrcaSlicer/profiles/BBL"
    where = subprocess.run(["flatpak", "info", "--show-location", FLATPAK], capture_output=True, text=True, check=True)
    return (["flatpak", "run", f"--filesystem={HERE}", FLATPAK],
            Path(where.stdout.strip()) / "files/share/OrcaSlicer/profiles/BBL")


def preset(folder: Path, name: str) -> dict:
    """A preset with its parents' settings: the command line doesn't follow `inherits`."""
    own = json.loads((folder / f"{name}.json").read_text())
    parent = own.pop("inherits", "")
    merged = preset(folder, parent) if parent else {}
    merged.update(own)
    return merged


def main() -> Path:
    command, presets = slicer()
    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir()
    settings = {"machine": preset(presets / "machine", MACHINE),
                "process": {**preset(presets / "process", PROCESS), **SUPPORTS},
                "filament": preset(presets / "filament", FILAMENT)}
    for kind, values in settings.items():
        (WORK / f"{kind}.json").write_text(json.dumps({**values, "from": "system"}, indent=1))
    pieces = []
    for name in ("left knob", "right knob"):  # the file's name is the piece's, in the viewer's tree
        cq.exporters.export(knob(), str(WORK / f"{name}.stl"), tolerance=0.01, angularTolerance=0.1)
        pieces.append(f"{name}.stl")
    def orca(*args) -> None:
        subprocess.run([*command, *args], cwd=WORK, check=True, capture_output=True)
        result = json.loads((WORK / "result.json").read_text())
        if result.get("return_code"):
            raise SystemExit(f"OrcaSlicer: {result.get('error_string')}")

    orca("--load-settings", "machine.json;process.json", "--load-filaments", "filament.json",
         "--arrange", "1", "--orient", "0", "--export-3mf", "knobs.3mf", *pieces)
    # A trial slice of the project as laid out, for its G-code: the project itself stays unsliced.
    orca("--slice", "0", "--export-3mf", "sliced.3mf", "knobs.3mf")
    with zipfile.ZipFile(WORK / "sliced.3mf") as sliced:
        (WORK / "plate_1.gcode").write_bytes(sliced.read("Metadata/plate_1.gcode"))
    out = HERE / "print" / "knobs.3mf"
    out.parent.mkdir(exist_ok=True)
    os.replace(WORK / "knobs.3mf", out)
    os.replace(WORK / "plate_1.gcode", out.with_name(f"{out.name}.plate_1.gcode"))  # after the project: not older than it
    uses(out)
    return out


def uses(project: Path) -> None:
    """Experimental (tracepaper/components.py): what the plate is made of, for the project page's graph."""
    write_json(project.with_name(f"{project.name}.tp.json"),
               {"uses": [{"component": "../knob/knob.component.json", "with": KNOB_USED, "count": 2}]})


if __name__ == "__main__":
    print(main())
