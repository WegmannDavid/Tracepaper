"""Machine code for a CNC machine (SPEC.md §2.14): a `<name>.cnc` file, exactly as it goes to
the machine, and beside it `<name>.cnc.tp.json`, which says what the code alone doesn't:
the block of stock it cuts and the tools it calls by number.

The viewer's 3D page reads the code and cuts the stock itself (viewer/cnc.js). Here: the
`.tp.json`, checked, and the stock as the model the page starts from.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Union

from .plate import _Glb, _box

SUFFIX = ".cnc"
META_SUFFIX = ".tp.json"  # after the code's whole name: part.cnc.tp.json
SHAPES = {"flat": "an end mill, flat below", "ball": "a ball nose", "vee": "a V bit, to a point"}
STOCK_COLOR = "#d6b98c"


def is_cnc(path: Union[str, Path]) -> bool:
    return Path(path).suffix.lower() == SUFFIX


def meta_path(code: Union[str, Path]) -> Path:
    code = Path(code)
    return code.with_name(code.name + META_SUFFIX)


def read_meta(code: Union[str, Path]) -> dict:
    """The code's `.tp.json`, checked. Raises ValueError saying what is wrong and where."""
    path = meta_path(code)
    try:
        meta = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ValueError(f"{path.name} is missing: it says what stock {Path(code).name} cuts, and with which tools") from None
    except json.JSONDecodeError as err:
        raise ValueError(f"{path.name}: {err}") from None
    if not isinstance(meta, dict):
        raise ValueError(f"{path.name}: not a JSON object")
    return check(meta, path.name)


def check(meta: dict, name: str = "the .tp.json") -> dict:
    """meta if it is as SPEC.md §2.14 has it. Raises ValueError otherwise."""
    def number(value, where: str, positive: bool = False) -> float:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or abs(value) == float("inf"):
            raise ValueError(f"{name}: {where} must be a number, not {value!r}")
        if positive and value <= 0:
            raise ValueError(f"{name}: {where} must be more than 0, not {value!r}")
        return float(value)

    stock = meta.get("stock")
    if not isinstance(stock, dict) or not isinstance(stock.get("box"), list) or len(stock["box"]) != 6:
        raise ValueError(f'{name}: "stock" must be {{"box": [x0, y0, z0, x1, y1, z1]}}: the block, in the code\'s coordinates')
    box = [number(v, f'"stock" "box"[{k}]') for k, v in enumerate(stock["box"])]
    for k, axis in enumerate("xyz"):
        if box[k] >= box[k + 3]:
            raise ValueError(f'{name}: "stock" "box" must run from its lowest corner to its highest: its {axis} goes '
                             f"from {box[k]:g} to {box[k + 3]:g}")
    tools = meta.get("tools")
    if not isinstance(tools, dict) or not tools:
        raise ValueError(f'{name}: "tools" must give each tool the code calls, by its number: {{"1": {{"shape": "flat", "diameter": 6}}}}')
    for number_, tool in tools.items():
        where = f'"tools" "{number_}"'
        if not str(number_).isdigit():
            raise ValueError(f"{name}: {where}: a tool is named by its number in the code, such as \"1\" for T1")
        if not isinstance(tool, dict) or tool.get("shape") not in SHAPES:
            raise ValueError(f'{name}: {where} "shape" must be one of {", ".join(SHAPES)}')
        number(tool.get("diameter"), f'{where} "diameter"', positive=True)
        if tool["shape"] == "vee":
            angle = number(tool.get("angle"), f'{where} "angle" (between its edges, in degrees)', positive=True)
            if angle >= 180:
                raise ValueError(f'{name}: {where} "angle" must be less than 180, not {angle:g}')
    return meta


def stock_glb(code: Union[str, Path]) -> bytes:
    """The model the page starts from: the stock as a block, hidden at first, since the page
    shows it cut. Raises ValueError as read_meta does."""
    box = read_meta(code)["stock"]["box"]
    glb = _Glb()
    glb.node("Stock", [f for f in glb.faces(*_box(*box), glb.material(STOCK_COLOR))], hidden=True)
    return glb.bytes()


def save_cnc(path: Union[str, Path], code: str, meta: dict) -> Path:
    """Write machine code as path, a `<name>.cnc`, and meta as its `.tp.json`, each under
    another name first and renamed into place. Raises ValueError if meta isn't right."""
    path = Path(path)
    if not is_cnc(path):
        raise ValueError(f"{path.name}: machine code is saved as <name>{SUFFIX}")
    check(meta, meta_path(path).name)
    path.parent.mkdir(parents=True, exist_ok=True)
    for target, text in ((meta_path(path), json.dumps(meta, indent=1) + "\n"), (path, code)):
        tmp = target.with_name(f".tracepaper-{target.name}.tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(target)
    return path
