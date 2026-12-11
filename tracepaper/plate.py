"""Slicer projects as models for the 3D view (SPEC.md §2.9): ``to_glb(path)``, and seen
from above, to check one without a browser: ``draw(read(path), name)``, ``check(read(path))``.

OrcaSlicer and Bambu Studio save a project as a 3MF file: the pieces' meshes where
the slicer put them, and under Metadata/ the printer's settings and each piece's name
and filament. to_glb() turns such a file into a .glb like tracepaper.model's, which the
3D view shows: the plate, the pieces on it in their filaments' colours, and the
printer's build volume, hidden at first. Coordinates stay the slicer's, in mm. A 3MF
file from anything else shows its objects, without a plate. Standard library only.
"""
from __future__ import annotations

import glob
import json
import math
import re
import sys
import xml.etree.ElementTree as ET
import zipfile
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional, Union

from .model import glb_bytes
from .sheet import Sheet, fmt, font_size

CORE = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
PRODUCTION = "{http://schemas.microsoft.com/3dmanufacturing/production/2015/06}"
RELATIONSHIPS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
START_PART = "http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"
UNITS = {"micron": 0.001, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}
Y_UP = [-math.sqrt(0.5), 0.0, 0.0, math.sqrt(0.5)]  # the slicer's z up to glTF's y up, as CadQuery turns it
PLATE_GAP = 0.2  # between a project's plates, of a plate's size (Bambu Studio's LOGICAL_PART_PLATE_GAP)
BED = 2.0  # mm: how thick the plate is drawn, under z = 0
EXCLUDED = 0.2  # mm: how high the part of the plate the printer keeps for itself is drawn
COLORS = {"bed": "#5b5f66", "excluded": "#c2410c", "volume": "#93c5fd", "piece": "#9ca3af"}
VOLUME_OPACITY = 0.08
FOLD = math.cos(math.radians(25))  # triangles folding sharper than the 3D view's EDGE_ANGLE are on different faces
NOT_PRINTED = {"modifier_part", "negative_part", "support_blocker", "support_enforcer"}
MESH_SUFFIXES = (".stl", ".obj", ".step", ".stp", ".3mf", ".amf")
IDENTITY = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0)
UP = 1e-6  # a triangle faces up, seen from above, if its normal's z is more than this
PLATE_FILL = "#eef0f2"  # the plate seen from above
SLACK = 0.01  # mm: how far a piece may reach past where it must stay


def to_glb(path: Union[str, Path]) -> bytes:
    """The .glb file showing the 3MF file at path. Raises ValueError if it can't be read."""
    layout = read(path)
    glb = _Glb()
    for plate in layout.plates:
        x0, y0, x1, y1 = plate.area
        parts = [(_box(x0, y0, -BED, x1, y1, 0), COLORS["bed"])]
        if plate.excluded:
            ex0, ey0, ex1, ey1 = plate.excluded
            parts.append((_box(ex0, ey0, 0, ex1, ey1, EXCLUDED), COLORS["excluded"]))
        glb.node(plate.name, [f for mesh, colour in parts for f in glb.faces(*mesh, glb.material(colour))])
    pieces = glb.group("Pieces") if layout.pieces else None
    for piece in layout.pieces:
        glb.node(piece.name, [f for positions, indices, colour in piece.meshes
                              for f in glb.faces(positions, indices, glb.material(colour))], under=pieces)
    if layout.plates and layout.height:
        volumes = [_box(*p.area[:2], 0, *p.area[2:], layout.height) for p in layout.plates]
        glb.node("Build volume", [f for mesh in volumes
                                  for f in glb.faces(*mesh, glb.material(COLORS["volume"], VOLUME_OPACITY))],
                 hidden=True)
    return glb.bytes()


GCODE = re.compile(r"\.plate_(\d+)\.gcode$")  # after the project's whole name: print.3mf.plate_1.gcode


def gcode_files(path: Union[str, Path]) -> list:
    """The G-code files beside the slicer project at path, [(plate number from 1, file)] in the
    plates' order: a trial slice of each plate, as the slicer wrote it (SPEC.md §2.9)."""
    path = Path(path)
    found = []
    for f in path.parent.glob(f"{glob.escape(path.name)}.plate_*.gcode"):
        m = GCODE.fullmatch(f.name[len(path.name):])
        if m and f.is_file():
            found.append((int(m[1]), f))
    return sorted(found)


def origins(path: Union[str, Path]) -> list:
    """Where each plate's own origin is among the project's plates, [(x, y)] in mm: what to add
    to a plate's G-code, which counts from its own plate. Raises ValueError as read does."""
    try:
        with zipfile.ZipFile(path) as zf:
            bed = _bounds(_points(_json(zf, "Metadata/project_settings.config").get("printable_area")))
            count = _slicer_objects(zf)[1]
    except (zipfile.BadZipFile, KeyError, ET.ParseError, TypeError) as e:
        raise ValueError(f"{Path(path).name} is not a 3MF file this viewer can read: {e}") from e
    if not bed:
        return [(0.0, 0.0)]
    cols, w, h = _columns(count), bed[2] - bed[0], bed[3] - bed[1]
    return [((i % cols) * w * (1 + PLATE_GAP), -(i // cols) * h * (1 + PLATE_GAP)) for i in range(count)]


@dataclass
class Plate:
    """A plate, where the slicer shows it: its printable area (x0, y0, x1, y1), mm, and the
    part of it the printer keeps for itself, or None."""
    name: str
    area: tuple
    excluded: Optional[tuple]


@dataclass
class Piece:
    """A piece where the slicer put it: its printed meshes, [(positions, indices, colour)],
    positions in mm, three to a vertex, and indices three to a triangle."""
    name: str
    meshes: list


@dataclass
class Layout:
    """A slicer project: its plates, side by side as the slicer shows them (none for a 3MF
    file without a printer's settings), the printable height, if it says, and the pieces."""
    plates: list
    height: Optional[float]
    pieces: list


def read(path: Union[str, Path]) -> Layout:
    """The slicer project at path. Raises ValueError if it can't be read."""
    try:
        with zipfile.ZipFile(path) as zf:
            return _layout(zf)
    except (zipfile.BadZipFile, KeyError, ET.ParseError, TypeError) as e:
        raise ValueError(f"{Path(path).name} is not a 3MF file this viewer can read: {e}") from e


def _layout(zf: zipfile.ZipFile) -> Layout:
    package = _Package(zf)
    settings = _json(zf, "Metadata/project_settings.config")
    objects, count = _slicer_objects(zf)
    colours = settings.get("filament_colour") or []
    plates, height = [], None

    bed = _bounds(_points(settings.get("printable_area")))
    if bed:
        excluded = _bounds(_points(settings.get("bed_exclude_area")))
        height = _number(settings.get("printable_height"))
        x0, y0, x1, y1 = bed
        cols = _columns(count)
        for i in range(count):
            dx, dy = (i % cols) * (x1 - x0) * (1 + PLATE_GAP), -(i // cols) * (y1 - y0) * (1 + PLATE_GAP)
            plates.append(Plate("Plate" if count == 1 else f"Plate {i + 1}", (x0 + dx, y0 + dy, x1 + dx, y1 + dy),
                                (excluded[0] + dx, excluded[1] + dy, excluded[2] + dx, excluded[3] + dy)
                                if excluded else None))

    pieces, names = [], {}
    root, _, scale = package.model(package.start)
    for item in root.iterfind(f"{CORE}build/{CORE}item"):
        oid = item.get("objectid")
        about = objects.get(oid, {})
        name = about.get("name") or package.object(package.start, oid).get("name") or f"object {oid}"
        for suffix in MESH_SUFFIXES:
            if name.lower().endswith(suffix) and len(name) > len(suffix):
                name = name[: -len(suffix)]
        names[name] = names.get(name, 0) + 1
        if names[name] > 1:
            name = f"{name} ({names[name]})"
        meshes = []
        for part_id, positions, indices in package.meshes(package.start, oid, _transform(item.get("transform"), scale)):
            part = about.get("parts", {}).get(part_id, {})
            if part.get("subtype") in NOT_PRINTED or not indices:
                continue
            extruder = int(part.get("extruder") or about.get("extruder") or 1)
            meshes.append((positions, indices, colours[extruder - 1] if 0 < extruder <= len(colours)
                           else COLORS["piece"]))
        if meshes:
            pieces.append(Piece(name, meshes))
    return Layout(plates, height, pieces)


# ---- Seen from above: tracepaper render's drawing, and what it says is wrong ------------

def draw(layout: Layout, name: str) -> Sheet:
    """A slicer project, the file name, seen from above, as a sheet: each plate, with the part
    the printer keeps for itself in orange, and the pieces on it filled in their filaments'
    colours (what of them faces up), with their outlines and folds, and their names."""
    tops = {piece.name: _tops(piece) for piece in layout.pieces}
    corners = [c for p in layout.plates for c in (p.area[:2], p.area[2:])] + [
        c for t in tops.values() if t.box for c in (t.box[:2], t.box[2:])]
    xs, ys = [c[0] for c in corners] or [0, 100], [c[1] for c in corners] or [0, 100]
    fs = font_size(max(max(xs) - min(xs), max(ys) - min(ys)))
    sheet = Sheet(f"{name}, from above", kind="plate", origin=(0, 0, 0), normal=(0, 0, 1),
                  xdir=(1, 0, 0), font_size=fs, margin=3 * fs)
    sheet._grow(zip(xs, ys))
    for plate in layout.plates:
        layer = sheet.layer(plate.name, style={"stroke": COLORS["bed"], "fill": "none"})
        x0, y0, x1, y1 = plate.area
        layer.polyline(f"{_slug(plate.name)}-area", [(x0, y0), (x1, y0), (x1, y1), (x0, y1)], closed=True,
                       fill=PLATE_FILL)
        if plate.excluded:
            ex0, ey0, ex1, ey1 = plate.excluded
            layer.polyline(f"{_slug(plate.name)}-excluded", [(ex0, ey0), (ex1, ey0), (ex1, ey1), (ex0, ey1)],
                           closed=True, fill=COLORS["excluded"], fill_opacity="0.6", stroke=COLORS["excluded"])
        if len(layout.plates) > 1:
            layer.text(f"{_slug(plate.name)}-name", (x0, y1 + fs * 0.6), plate.name, fill=COLORS["bed"],
                       stroke="none")
    for piece in layout.pieces:
        top, slug = tops[piece.name], _slug(piece.name)
        layer = sheet.layer(piece.name, style={"stroke": "#1a1a1a", "fill": "none"})
        for k, (colour, triangles) in enumerate(top.fills):
            d = " ".join(f"M{_xy(a)} L{_xy(b)} L{_xy(c)} Z" for a, b, c in triangles)
            # Each triangle's own outline too, in its colour: else hairline gaps show between them.
            layer.path(f"{slug}-top-{k + 1}", d, fill=colour, stroke=colour, stroke_width="0.5",
                       stroke_linejoin="round")
        if top.lines:
            layer.path(f"{slug}-lines", " ".join(f"M{_xy(a)} L{_xy(b)}" for a, b in top.lines),
                       stroke_width="1.5", stroke_linecap="round")
        if top.box:
            x0, y0, x1, y1 = top.box
            layer.text(f"{slug}-name", ((x0 + x1) / 2, (y0 + y1) / 2 - fs * 0.35), piece.name, anchor="middle",
                       fill="#1a1a1a", stroke="#ffffff", stroke_width=fmt(fs * 0.25), stroke_linejoin="round",
                       paint_order="stroke")  # a halo, in mm: text has no non-scaling stroke
    return sheet


def check(layout: Layout) -> list:
    """What tracepaper render says about each piece of a slicer project: how big it is, which
    plate it is on, and what is wrong: off its plate, over the part the printer keeps for
    itself, or taller than the printer prints. [line]"""
    out = []
    for piece in layout.pieces:
        top = _tops(piece)
        if not top.box:
            continue
        x0, y0, x1, y1 = top.box
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        plate = next((p for p in layout.plates if p.area[0] <= cx <= p.area[2] and p.area[1] <= cy <= p.area[3]),
                     None)
        line = f"{piece.name}: {_mm(x1 - x0)} × {_mm(y1 - y0)} mm, {_mm(top.high)} mm high"
        wrong = []
        if layout.plates:
            line += f", on {plate.name}" if plate else ""
            a = plate.area if plate else None
            if a is None or x0 < a[0] - SLACK or y0 < a[1] - SLACK or x1 > a[2] + SLACK or y1 > a[3] + SLACK:
                wrong.append("off the plate's printable area")
            if plate and plate.excluded and any(_overlaps(t, plate.excluded)
                                                for _, triangles in top.fills for t in triangles):
                wrong.append("over the part of the plate the printer keeps for itself")
        if layout.height and top.high > layout.height + SLACK:
            wrong.append(f"taller than the printer prints, {_mm(layout.height)} mm")
        out.append(line + "".join(f"; {w}" for w in wrong))
    return out


@dataclass
class _Top:
    """A piece seen from above: its triangles that face up, by colour, [(colour, [(a, b, c)])]
    with (x, y) corners; the lines to draw over them, [(a, b)]: their outlines and folds; its
    extent (x0, y0, x1, y1) or None; and how high it reaches, mm."""
    fills: list
    lines: list
    box: Optional[tuple]
    high: float


def _tops(piece: Piece) -> _Top:
    fills, lines, xs, ys, high = [], [], [], [], 0.0
    for positions, indices, colour in piece.meshes:
        xs += positions[0::3]
        ys += positions[1::3]
        high = max(high, max(positions[2::3], default=0.0))
        places = {}  # triangles meet where they share a vertex, even as copies
        place = [places.setdefault((positions[k], positions[k + 1], positions[k + 2]), len(places))
                 for k in range(0, len(positions), 3)]
        up, normals, edges = [], {}, {}
        for t in range(len(indices) // 3):
            a, b, c = (indices[3 * t + k] for k in range(3))
            pa, pb, pc = (positions[3 * v: 3 * v + 3] for v in (a, b, c))
            ux, uy, uz = pb[0] - pa[0], pb[1] - pa[1], pb[2] - pa[2]
            vx, vy, vz = pc[0] - pa[0], pc[1] - pa[1], pc[2] - pa[2]
            n = (uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx)
            length = math.sqrt(n[0] ** 2 + n[1] ** 2 + n[2] ** 2)
            if length == 0 or n[2] <= UP * length:
                continue  # on edge or facing down: not seen from above
            normals[t] = (n[0] / length, n[1] / length, n[2] / length)
            up.append(((pa[0], pa[1]), (pb[0], pb[1]), (pc[0], pc[1])))
            for p, q, pp, qq in ((a, b, pa, pb), (b, c, pb, pc), (c, a, pc, pa)):
                key = (min(place[p], place[q]), max(place[p], place[q]))
                edges.setdefault(key, []).append((t, (pp[0], pp[1]), (qq[0], qq[1])))
        fills.append((colour, up))
        for found in edges.values():
            # An outline where only one triangle facing up meets the edge; a fold where two do
            # at an angle sharper than the 3D view's.
            if len(found) == 1 or (len(found) == 2 and _dot(normals[found[0][0]], normals[found[1][0]]) < FOLD):
                lines.append(found[0][1:])
    box = (min(xs), min(ys), max(xs), max(ys)) if xs else None
    return _Top(fills, lines, box, high)


def _dot(n, m) -> float:
    return n[0] * m[0] + n[1] * m[1] + n[2] * m[2]


def _overlaps(triangle, box) -> bool:
    """Whether a triangle [(x, y)] and a box (x0, y0, x1, y1) overlap by an area: they do unless
    one of the box's sides or the triangle's has them on either side of it."""
    x0, y0, x1, y1 = box
    xs, ys = [p[0] for p in triangle], [p[1] for p in triangle]
    if max(xs) <= x0 or min(xs) >= x1 or max(ys) <= y0 or min(ys) >= y1:
        return False
    corners = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    for i in range(3):
        (ax, ay), (bx, by), (cx, cy) = triangle[i], triangle[(i + 1) % 3], triangle[(i + 2) % 3]
        nx, ny = by - ay, ax - bx
        side = nx * (cx - ax) + ny * (cy - ay)
        if side == 0:
            continue
        if all((nx * (px - ax) + ny * (py - ay)) * side <= 0 for px, py in corners):
            return False
    return True


def _xy(p) -> str:
    return f"{fmt(p[0], 3)} {fmt(p[1], 3)}"


def _mm(v: float) -> str:
    return fmt(v, 1)


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "piece"


class _Package:
    """The model parts of a 3MF file, read when first needed."""

    def __init__(self, zf: zipfile.ZipFile):
        self.zip = zf
        self.parts = {}
        self.start = "3D/3dmodel.model"
        if "_rels/.rels" in zf.namelist():
            for rel in ET.fromstring(zf.read("_rels/.rels")).iter(f"{RELATIONSHIPS}Relationship"):
                if rel.get("Type") == START_PART:
                    self.start = rel.get("Target", self.start).lstrip("/")

    def model(self, part: str) -> tuple:
        """(root element, {object id: object element}, mm per unit) of a model part."""
        if part not in self.parts:
            root = ET.fromstring(self.zip.read(part))
            objects = {o.get("id"): o for o in root.iter(f"{CORE}object")}
            self.parts[part] = (root, objects, UNITS.get(root.get("unit", "millimeter"), 1.0))
        return self.parts[part]

    def object(self, part: str, oid: str) -> ET.Element:
        found = self.model(part)[1].get(oid)
        if found is None:
            raise ValueError(f"{part} has no object {oid}")
        return found

    def meshes(self, part: str, oid: str, transform: tuple, depth: int = 0) -> Iterator[tuple]:
        """(id, positions, indices) of each mesh that object oid of part is made of, placed by
        transform: positions in mm, three to a vertex, and indices three to a triangle."""
        if depth > 32:
            raise ValueError("components nested too deep")
        obj, scale = self.object(part, oid), self.model(part)[2]
        mesh = obj.find(f"{CORE}mesh")
        if mesh is not None:
            yield (oid, *_place(mesh, scale, transform))
        for c in obj.iterfind(f"{CORE}components/{CORE}component"):
            sub = (c.get(f"{PRODUCTION}path") or "").lstrip("/") or part
            placed = _compose(_transform(c.get("transform"), scale), transform)
            yield from self.meshes(sub, c.get("objectid"), placed, depth + 1)


def _slicer_objects(zf: zipfile.ZipFile) -> tuple:
    """({object id: {"name", "extruder", "parts": {id: {"name", "subtype", "extruder"}}}}, number
    of plates) from OrcaSlicer's and Bambu Studio's Metadata/model_settings.config."""
    if "Metadata/model_settings.config" not in zf.namelist():
        return {}, 1
    root = ET.fromstring(zf.read("Metadata/model_settings.config"))
    meta = lambda el: {m.get("key"): m.get("value") for m in el.findall("metadata")}  # noqa: E731
    objects = {}
    for obj in root.findall("object"):
        parts = {p.get("id"): {**meta(p), "subtype": p.get("subtype")} for p in obj.findall("part")}
        objects[obj.get("id")] = {**meta(obj), "parts": parts}
    return objects, max(1, len(root.findall("plate")))


def _json(zf: zipfile.ZipFile, name: str) -> dict:
    if name not in zf.namelist():
        return {}
    try:
        found = json.loads(zf.read(name))
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _points(values) -> list:
    """[(x, y)] of a slicer's list of points, ["0x0", "256x0", ...] or "0x0,256x0,..."."""
    if isinstance(values, str):
        values = values.split(",")
    out = []
    for p in values or []:
        try:
            x, y = (float(v) for v in str(p).split("x"))
        except ValueError:
            continue
        out.append((x, y))
    return out


def _bounds(points: list) -> Optional[tuple]:
    """(x0, y0, x1, y1) around the points, if they cover an area."""
    if not points:
        return None
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    box = (min(xs), min(ys), max(xs), max(ys))
    return box if box[2] > box[0] and box[3] > box[1] else None


def _number(value) -> Optional[float]:
    try:
        return float(value[0] if isinstance(value, list) else value)
    except (TypeError, ValueError, IndexError):
        return None


def _columns(plates: int) -> int:
    """How many plates the slicer lays out side by side, before starting another row."""
    root = math.sqrt(plates)
    return int(round(root) + (1 if root > round(root) else 0))


def _transform(text: Optional[str], scale: float = 1.0) -> tuple:
    """A 3MF transform, "m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32": a point (x, y, z)
    goes to (x y z 1) times those as four rows of three. Its move is scaled to mm."""
    if not text:
        return IDENTITY
    m = tuple(float(v) for v in text.split())
    if len(m) != 12:
        raise ValueError(f"not a 3MF transform: {text!r}")
    return m[:9] + tuple(v * scale for v in m[9:])


def _compose(a: tuple, b: tuple) -> tuple:
    """Transform a, then b."""
    rows = [a[0:3], a[3:6], a[6:9], a[9:12]]
    return tuple(sum(row[k] * b[3 * k + j] for k in range(3)) + (b[9 + j] if i == 3 else 0.0)
                 for i, row in enumerate(rows) for j in range(3))


def _place(mesh: ET.Element, scale: float, t: tuple) -> tuple:
    a, b, c, d, e, f, g, h, i, x0, y0, z0 = t
    positions = array("f")
    for v in mesh.iterfind(f"{CORE}vertices/{CORE}vertex"):
        x, y, z = float(v.get("x")) * scale, float(v.get("y")) * scale, float(v.get("z")) * scale
        positions.extend((x * a + y * d + z * g + x0, x * b + y * e + z * h + y0, x * c + y * f + z * i + z0))
    indices = array("I")
    for tri in mesh.iterfind(f"{CORE}triangles/{CORE}triangle"):
        indices.extend((int(tri.get("v1")), int(tri.get("v2")), int(tri.get("v3"))))
    if indices and max(indices) >= len(positions) // 3:
        raise ValueError("a triangle refers to a vertex that isn't there")
    return positions, indices


def _box(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float) -> tuple:
    """(positions, indices) of a box, its triangles facing out."""
    corners = [(x, y, z) for z in (z0, z1) for y in (y0, y1) for x in (x0, x1)]  # corner 4z + 2y + x
    # Each side counter-clockwise seen from outside: slice caps count front and back faces.
    sides = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    return (array("f", [v for corner in corners for v in corner]),
            array("I", [k for p, q, r, s in sides for k in (p, q, r, p, r, s)]))


def _faces(positions: array, indices: array) -> list:
    """The mesh split into faces, [(positions, indices)], as a CAD model is (SPEC-v0.md §2.8):
    triangles that meet at a fold sharper than the 3D view's EDGE_ANGLE are on different
    faces. The 3D view draws the edges between faces, and those of a face where it is in
    front, so a mesh as one face would show its hidden edges through itself."""
    count = len(indices) // 3
    places = {}  # where vertices are: triangles meet where they share one, even as copies
    place = [places.setdefault((positions[k], positions[k + 1], positions[k + 2]), len(places))
             for k in range(0, len(positions), 3)]
    normals = []
    for t in range(count):
        a, b, c = (3 * indices[3 * t + k] for k in range(3))
        ax, ay, az = positions[a], positions[a + 1], positions[a + 2]
        ux, uy, uz = positions[b] - ax, positions[b + 1] - ay, positions[b + 2] - az
        vx, vy, vz = positions[c] - ax, positions[c + 1] - ay, positions[c + 2] - az
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        length = math.sqrt(nx * nx + ny * ny + nz * nz)
        normals.append((nx / length, ny / length, nz / length) if length else None)  # None: no area, any face's

    face = list(range(count))  # union-find: a triangle's face is face[...] followed to its end

    def find(t: int) -> int:
        while face[t] != t:
            face[t] = face[face[t]]
            t = face[t]
        return t

    first, stride = {}, len(places)
    for t in range(count):
        a, b, c = (place[indices[3 * t + k]] for k in range(3))
        for p, q in ((a, b), (b, c), (c, a)):
            s = first.setdefault(p * stride + q if p < q else q * stride + p, t)
            if s == t:
                continue
            n, m = normals[s], normals[t]
            if n is None or m is None or n[0] * m[0] + n[1] * m[1] + n[2] * m[2] >= FOLD:
                face[find(s)] = find(t)

    groups = {}
    for t in range(count):
        groups.setdefault(find(t), []).append(t)
    out = []
    for triangles in groups.values():
        own, pos, idx = {}, array("f"), array("I")
        for t in triangles:
            for v in indices[3 * t: 3 * t + 3]:
                if v not in own:
                    own[v] = len(own)
                    pos.extend(positions[3 * v: 3 * v + 3])
                idx.append(own[v])
        out.append((pos, idx))
    return out


def _linear(colour: str) -> list:
    """An sRGB colour "#rrggbb" as glTF's linear red, green and blue."""
    text = colour.lstrip("#")
    try:
        rgb = [int(text[k:k + 2], 16) / 255 for k in (0, 2, 4)]
    except ValueError:
        return _linear(COLORS["piece"])
    return [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in rgb]


class _Glb:
    """A glTF scene being put together: named nodes under a root that turns z up into y up."""

    def __init__(self):
        self.gltf = {"asset": {"version": "2.0", "generator": "tracepaper.plate"}, "scene": 0,
                     "scenes": [{"nodes": [0]}], "nodes": [{"rotation": Y_UP, "children": []}],
                     "meshes": [], "materials": [], "accessors": [], "bufferViews": []}
        self.binary = bytearray()
        self.materials = {}

    def _data(self, values: array, target: int) -> int:
        if sys.byteorder != "little":  # glTF is little-endian
            values = array(values.typecode, values)
            values.byteswap()
        self.binary += b"\0" * (-len(self.binary) % 4)
        self.gltf["bufferViews"].append({"buffer": 0, "byteOffset": len(self.binary),
                                         "byteLength": len(values) * values.itemsize, "target": target})
        self.binary += values.tobytes()
        return len(self.gltf["bufferViews"]) - 1

    def material(self, colour: str, opacity: float = 1.0) -> int:
        key = (colour.lower(), opacity)
        if key not in self.materials:
            m = {"pbrMetallicRoughness": {"baseColorFactor": [*_linear(colour), opacity]}, "doubleSided": True}
            if opacity < 1:
                m["alphaMode"] = "BLEND"
            self.gltf["materials"].append(m)
            self.materials[key] = len(self.gltf["materials"]) - 1
        return self.materials[key]

    def faces(self, positions: array, indices: array, material: int) -> list:
        """The primitives of a mesh, one for each of its faces (_faces)."""
        return [self.primitive(*face, material) for face in _faces(positions, indices)]

    def primitive(self, positions: array, indices: array, material: int) -> dict:
        """A mesh's part without normals, which the viewer then shades flat, as slicers do."""
        accessors = self.gltf["accessors"]
        accessors.append({"bufferView": self._data(positions, 34962), "componentType": 5126,
                          "count": len(positions) // 3, "type": "VEC3",
                          "min": [min(positions[k::3]) for k in range(3)],
                          "max": [max(positions[k::3]) for k in range(3)]})
        accessors.append({"bufferView": self._data(indices, 34963), "componentType": 5125,
                          "count": len(indices), "type": "SCALAR"})
        return {"attributes": {"POSITION": len(accessors) - 2}, "indices": len(accessors) - 1, "material": material}

    def group(self, name: str) -> int:
        """A named node for others to go under: its number."""
        self.gltf["nodes"].append({"name": name, "children": []})
        self.gltf["nodes"][0]["children"].append(len(self.gltf["nodes"]) - 1)
        return len(self.gltf["nodes"]) - 1

    def node(self, name: str, primitives: list, hidden: bool = False, under: int = 0) -> None:
        """A named node of faces, at the top or under a group."""
        self.gltf["meshes"].append({"primitives": primitives})
        node = {"name": name, "mesh": len(self.gltf["meshes"]) - 1}
        if hidden:
            node["extras"] = {"tracepaper": {"hidden": True}}
        self.gltf["nodes"].append(node)
        self.gltf["nodes"][under or 0]["children"].append(len(self.gltf["nodes"]) - 1)

    def bytes(self) -> bytes:
        self.gltf["buffers"] = [{"byteLength": len(self.binary)}]
        return glb_bytes(self.gltf, bytes(self.binary))
