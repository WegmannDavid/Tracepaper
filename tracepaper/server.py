"""Local HTTP server behind the viewer.

It lists a project's views (scenes, .step, with the sheets drawn from them; plots,
.plot.json, drawn as sheets; and 2D sheets, .svg, and 3D models, .glb) and serves them
with the pages that show them,
writes sketch files when the person presses Save (SPEC.md §3, §5), and connects a
tablet (pen.py) when a page asks, passing its pen input to the view the person last
used. Scenes need OpenCascade's Python binding (OCP); everything else, only Python.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import uuid
import webbrowser
import xml.etree.ElementTree as ET
from collections import OrderedDict
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import cnc, components, motion, plate, plots
from . import views as scenes
from .pen import PenHub

SVG_NS = "http://www.w3.org/2000/svg"
SKETCH_SUFFIX = ".sketch.svg"
# A slicer's project (.3mf) is shown as a model: its plate and pieces (plate.py). A scene
# (.step) is shown as a model, or as a sheet if it is 2D, and its views as sheets. Machine
# code (.cnc) is shown as a model: its stock, which the page cuts (cnc.py).
KINDS = {".svg": "sheet", ".glb": "model", ".3mf": "model", ".cnc": "model", ".step": "scene", ".stp": "scene"}
MODEL_SUFFIXES = {suffix for suffix, kind in KINDS.items() if kind != "sheet"}
SKIP_DIRS = {"node_modules", "__pycache__", "venv"}
MAX_SKETCH_BYTES = 50 * 1024 * 1024
MAX_VIEW_BYTES = 8 * 1024 * 1024  # a picture of the view for the tablet's screen
MODELS_KEPT = 4  # slicer projects kept converted, for windows reloading them
SCENES_KEPT = 4  # scenes kept read, and
DRAWN_KEPT = 32  # their views kept drawn
KEEPALIVE = 5  # seconds between keep-alives on the pen stream, which notice closed windows
LAST_WINDOW = 10  # seconds after the last window closed that the tablet is let go
LOCAL = "127.0.0.1"  # where the viewer listens, and where its pages are
VIEWER_DIR = Path(__file__).resolve().parent / "viewer"
PAGES = {"sheet": "index.html", "model": "model.html"}
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8"}
VIEW_TYPES = {"sheet": "image/svg+xml", "model": "model/gltf-binary"}
# What a page may load and run (Content-Security-Policy): this server's own files and what the
# page makes of them itself, so that nothing in a view's file runs as script or reaches another
# host; {inline} are the page's own inline scripts. Sheets style their shapes inline.
PAGE_POLICY = ("default-src 'none'; script-src 'self'{inline}; style-src 'self' 'unsafe-inline'; "
               "img-src 'self' data: blob:; connect-src 'self' data: blob:; font-src 'self' data:; "
               "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
# And everything else the server sends, a view's file above all: opened in a tab of its own, an
# SVG is a document of this server's, so its scripts would be the viewer's. Nothing in it runs.
FILE_POLICY = "sandbox; default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
INLINE_SCRIPT = re.compile(rb"<script\b[^>]*>(.+?)</script>", re.DOTALL)


@dataclass
class View:
    """A view the project page lists. name is its path from the build folder, with "/"
    between folders, and for a scene's sheets the view after "#" ("a/b.step#front"); kind
    is the page that shows it, "sheet" or "model"; path is its file, the scene's for its
    views; view is the scene's view, or None."""
    name: str
    kind: str
    path: Path
    view: Optional[str] = None

    @property
    def scene(self) -> bool:
        return scenes.is_scene(self.path)

    @property
    def plot(self) -> bool:
        return plots.is_plot(self.path)

    def files(self) -> list:
        """The files it is drawn from: a scene's views change when its .tp.json or its frames do,
        a slicer project when the G-code beside it does."""
        if self.path.suffix.lower() == ".3mf":
            return [self.path, *(f for _, f in plate.gcode_files(self.path))]
        if cnc.is_cnc(self.path):
            return [self.path, cnc.meta_path(self.path)]
        if not self.scene:
            return [self.path]
        try:
            framed = scenes.frames(self.path, scenes.read_meta(self.path)).get("frames", [])
        except ValueError:
            framed = []
        return [self.path, scenes.meta_path(self.path), *(f["step"] for f in framed)]

    def mtime(self) -> Optional[str]:
        """When it last changed, or None if its file is gone."""
        times = [_mtime(f) for f in self.files()]
        if times[0] is None:
            return None
        return str(max(int(t) for t in times if t is not None))

    def sketch(self) -> Path:
        return sketch_path(self.path if self.view is None else self.path.with_name(f"{self.path.name}#{self.view}"))


def sketch_path(view: Path) -> Path:
    """Where a view's sketch file goes: name.sketch.svg for a sheet name.svg, and
    name.glb.sketch.svg for a model name.glb, name.3mf.sketch.svg, name.step.sketch.svg or
    name.step#front.sketch.svg (SPEC.md §3)."""
    stem = view.name[: -len(".svg")] if view.suffix.lower() == ".svg" else view.name
    return view.with_name(stem + SKETCH_SUFFIX)


def view_of_sketch(name: str) -> str:
    """The view a sketch file's name is for: the inverse of sketch_path."""
    stem = name[: -len(SKETCH_SUFFIX)]
    if "#" in stem or Path(stem).suffix.lower() in MODEL_SUFFIXES or plots.is_plot(Path(stem)):
        return stem
    return stem + ".svg"


_solid_scans: dict = {}  # path -> (mtime, size, has solids)


def has_solids(path: Path) -> bool:
    """Whether a STEP file holds any solid, else it is a 2D scene: a quick look at its text,
    kept until the file changes."""
    stat = path.stat()
    cached = _solid_scans.get(path)
    if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
        return cached[2]
    data = path.read_bytes().upper()
    found = any(word in data for word in (b"MANIFOLD_SOLID_BREP", b"BREP_WITH_VOIDS", b"FACETED_BREP"))
    _solid_scans[path] = (stat.st_mtime_ns, stat.st_size, found)
    return found


def _scene_views(rel: Path, path: Path, sketches: set) -> list:
    """The views of the scene at path: itself (in 3D, or the drawing of a 2D scene), the
    views its .tp.json names, and views drawn on the fly that have a sketch waiting."""
    name = rel.as_posix()
    try:
        kind = "model" if has_solids(path) else "sheet"
    except OSError:
        return []
    out = [View(name, kind, path)]
    try:
        meta = scenes.read_meta(path)
        named = [v["name"] for v in scenes.named_views(meta)]
    except ValueError:
        meta, named = {}, []  # opening the scene says what is wrong
    out += [View(f"{name}#{v}", "sheet", path, v) for v in named]
    for sketch in sketches:
        if sketch.startswith(path.name + "#"):
            v = sketch[len(path.name) + 1: -len(SKETCH_SUFFIX)]
            if v not in named and scenes.view_spec(meta, v) is not None:
                out.append(View(f"{name}#{v}", "sheet", path, v))
    return out


def _walk(directory: Path):
    """os.walk over directory, leaving out the folders the viewer skips: dot folders and SKIP_DIRS."""
    for root, dirs, files in os.walk(directory):
        dirs[:] = [d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS]
        yield root, dirs, files


def list_folders(directory: Path) -> list:
    """All the folders below directory that the viewer shows, empty ones too: their paths
    from it, with "/" between folders, in order."""
    return sorted((Path(root) / d).relative_to(directory).as_posix()
                  for root, dirs, _ in _walk(directory) for d in dirs)


def list_views(directory: Path) -> list:
    """The views in directory and all the folders below it, which the project page shows as
    a tree: [View], in order of their names."""
    found = []
    for root, dirs, files in _walk(directory):
        rel = Path(root).relative_to(directory)
        sketches = {f for f in files if f.endswith(SKETCH_SUFFIX)}
        for f in files:
            kind = "sheet" if plots.is_plot(Path(f)) else KINDS.get(Path(f).suffix.lower())
            if not kind or f.startswith(".") or f.endswith(SKETCH_SUFFIX):
                continue
            if kind == "scene":
                found += _scene_views(rel / f, Path(root) / f, sketches)
            else:
                found.append(View((rel / f).as_posix(), kind, Path(root) / f))
    return sorted(found, key=lambda v: v.name)


def view_url(name: str) -> str:
    return "/view/" + quote(name)


def _mtime(path: Path) -> Optional[str]:
    try:
        return str(path.stat().st_mtime_ns)
    except FileNotFoundError:
        return None


class Scenes:
    """Scenes read from their STEP files, and the views drawn from them, kept while their
    files stay the same. OpenCascade's work is done one at a time."""

    def __init__(self):
        self._lock = threading.Lock()
        self._read = OrderedDict()  # path -> ((mtime, size), Scene)
        self._drawn = OrderedDict()  # (name, mtime) -> bytes

    def _scene(self, path: Path):
        from . import scene as S  # OCP: only once there is a scene to show
        stat = path.stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
        cached = self._read.get(path)
        if cached and cached[0] == stamp:
            self._read.move_to_end(path)
            return cached[1]
        sc = S.read_step(path)
        self._read[path] = (stamp, sc)
        while len(self._read) > SCENES_KEPT:
            self._read.popitem(last=False)
        return sc

    def output(self, view: View, frame: Optional[int] = None, pose: Optional[str] = None) -> bytes:
        """The view's file for its page: a .glb for the 3D view, at rest, which the page moves
        itself; a sheet's SVG otherwise, with the scene's parts where its sliders put them:
        at pose ("opening=30 handle=0"), else where they start. Of one of the scene's frames,
        if given. Raises ValueError with what is wrong."""
        with self._lock:
            pose = self._normal(view, pose) if pose and view.kind != "model" else None
            key = (view.name, view.mtime(), frame, pose)
            if key in self._drawn:
                self._drawn.move_to_end(key)
                return self._drawn[key]
            if view.kind == "model":
                from . import drawing as D, scene as S
                sc, meta, _ = self._frame(view, frame)
                colors = {k: D.rgb(c) for k, c in D.colors(sc).items()}
                data = S.glb(sc, colors, S.find_nodes(sc, meta.get("hidden") or []))
            else:
                data = self._sheet(view, frame, pose).tostring().encode("utf-8")
            self._keep(key, data)
            return data

    def sheet(self, view: View, frame: Optional[int] = None, pose: Optional[str] = None):
        """The sheet of a view of a scene, or of one of its frames, as its page shows it."""
        with self._lock:
            return self._sheet(view, frame, pose)

    def motion(self, view: View) -> dict:
        """The scene's sliders and moves as the pages read them (motion.Motion.to_json), with
        the keys of the nodes each move moves, or {} if it has none. Raises ValueError for
        malformed ones, or one naming a node the scene hasn't."""
        with self._lock:
            found = motion.read(scenes.read_meta(view.path))
            if found is None:
                return {}
            return found.to_json(self._keys(found, self._frame(view, None)[0]))

    @staticmethod
    def _normal(view: View, pose: str) -> Optional[str]:
        """pose as the scene's sliders write it, with each of them, or None where they start."""
        found = motion.read(scenes.read_meta(view.path))
        if found is None:
            raise ValueError("the scene has no sliders")
        label = found.label(found.pose(pose))
        return None if label == found.label() else label

    def _keys(self, found, sc) -> list:
        from . import scene as S
        out = []
        for i, m in enumerate(found.moves):
            try:
                out.append(S.find_nodes(sc, [m.node]))
            except ValueError as e:
                raise ValueError(f"moves[{i}]: {e}") from None
        return out

    def _posed(self, sc, meta: dict, pose: Optional[str]):
        """sc with its parts where the sliders put them, at pose or where they start, and the
        sliders' positions as text; or sc and None if the scene has no motion."""
        from . import scene as S
        found = motion.read(meta)
        if found is None:
            if pose:
                raise ValueError("the scene has no sliders")
            return sc, None
        given = found.pose(pose) if pose else {}
        moves = [(keys, m.kind, m.path or m.axis, m.through, amount)
                 for m, keys, amount in zip(found.moves, self._keys(found, sc), found.amounts(given))
                 if amount is not None and (amount != 0 or m.kind == "follow")]  # at 0 too: on its path
        return (S.posed(sc, moves) if moves else sc), found.label(given)

    def scene(self, view: View, frame: Optional[int] = None):
        """The scene a view shows, or one of its frames."""
        with self._lock:
            return self._frame(view, frame)[0]

    def _keep(self, key, value) -> None:
        self._drawn[key] = value
        while len(self._drawn) > DRAWN_KEPT:
            self._drawn.popitem(last=False)

    def _frame(self, view: View, frame: Optional[int]):
        """The scene of a view, or of one of its frames: (scene, .tp.json, the frame's entry)."""
        try:
            from . import scene  # noqa: F401  OCP: only once there is a scene to show
        except ImportError:
            raise ValueError("showing STEP files needs OpenCascade's Python binding, OCP: "
                             "pip install cadquery-ocp (CadQuery and build123d install it)") from None
        meta = scenes.read_meta(view.path)
        entry = None
        if frame is not None:
            framed = scenes.frames(view.path, meta).get("frames", [])
            if not 0 <= frame < len(framed):
                raise ValueError(f"{view.path.name} has no frame {frame}")
            entry = framed[frame]
        return self._scene(entry["step"] if entry else view.path), meta, entry

    def _sheet(self, view: View, frame: Optional[int], pose: Optional[str] = None):
        from . import drawing as D, scene as S
        sc, meta, entry = self._frame(view, frame)
        spec, own = None, scenes.frame_meta(meta, entry)  # with the frame's own annotations
        if view.view is not None:
            spec = scenes.view_spec(own, view.view)
            if spec is None:
                raise ValueError(f"{view.path.name} has no view {view.view!r}")
        sc, label = self._posed(sc, meta, pose)
        text = None
        if entry is not None or pose:  # the scene's own, so that it stays the same over frames and poses
            key = ("text", view.name, view.mtime())
            if key not in self._drawn:
                self._sheet(view, None)
            text = self._drawn[key]
        sheet = D.draw(sc, spec, own, view.name, hidden=S.find_nodes(sc, meta.get("hidden") or []),
                       fields=scenes.fields(view.path, meta, entry), ranges=self._ranges(view, meta), text=text)
        if entry is None and not pose:
            self._keep(("text", view.name, view.mtime()), sheet.font_size)
        if entry is not None:
            sheet.view["frame"] = scenes.frame_label(entry["at"])
        if label is not None:
            sheet.view["pose"] = label
        return sheet

    def _ranges(self, view: View, meta: dict) -> dict:
        """Each field's lowest and highest value over all the scene's frames, so that its colours
        mean the same in each: {name: (lo, hi)}."""
        from . import fields as F
        key = ("ranges", view.path, view.mtime())
        if key in self._drawn:
            return self._drawn[key]
        out = {}
        for entry in [None, *scenes.frames(view.path, meta).get("frames", [])]:
            for f in scenes.fields(view.path, meta, entry):
                try:
                    mesh = F.read_vtu(f["path"])
                except ValueError:
                    continue
                values = F.values_of(mesh, f["value"])
                if values:
                    lo, hi = out.get(f["name"], (min(values), max(values)))
                    out[f["name"]] = (min(lo, *values), max(hi, *values))
        self._drawn[key] = out
        return out


class ViewerServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, directory: Path, initial: Optional[str], pen=None):
        super().__init__(address, Handler)
        self.directory = directory
        self.initial = initial
        self.pen = pen  # a tablet the pages can connect, such as pen.RemarkablePen, or None
        self.pen_hub = PenHub(pen.size_mm, getattr(pen, "pixels", None)) if pen is not None else None
        port = self.server_address[1]
        self.allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        self._models = {}  # path -> (mtime, size, .glb or SVG): slicer projects turned into models, plots drawn
        self._models_lock = threading.Lock()
        self.scenes = Scenes()

    def view_file(self, view: View, frame: Optional[int] = None, pose: Optional[str] = None) -> bytes:
        """A view's file as its page reads it. A slicer project becomes a model, a .glb
        (plate.py), and a plot a sheet (plots.py), once for each version of it, and a scene
        its 3D view or a sheet drawn from it, of one of its frames and at a pose of its
        sliders if given. Raises ValueError if that fails."""
        if view.scene:
            return self.scenes.output(view, frame, pose)
        path = view.path
        if cnc.is_cnc(path):
            return cnc.stock_glb(path)
        if path.suffix.lower() != ".3mf" and not view.plot:
            return path.read_bytes()
        stat = path.stat()
        with self._models_lock:
            cached = self._models.get(path)
            if cached and cached[:2] == (stat.st_mtime_ns, stat.st_size):
                return cached[2]
        if view.plot:
            data = plots.draw(plots.read_plot(path), view.name).tostring().encode("utf-8")
        else:
            data = plate.to_glb(path)
        with self._models_lock:
            self._models[path] = (stat.st_mtime_ns, stat.st_size, data)
            while len(self._models) > MODELS_KEPT:
                self._models.pop(next(iter(self._models)))
        return data

    def window_closed(self) -> None:
        """A page's pen stream ended: let the tablet go if no window comes back soon."""
        def check():
            if not self.pen_hub.has_clients():
                self.pen.disconnect()
        if not self.pen_hub.has_clients():
            timer = threading.Timer(LAST_WINDOW, check)
            timer.daemon = True
            timer.start()

    @property
    def url(self) -> str:
        """The page to open first: the view asked for, or the project's list of views."""
        base = f"http://127.0.0.1:{self.server_address[1]}"
        return base + (view_url(self.initial) if self.initial else "/")


class Handler(BaseHTTPRequestHandler):
    server: ViewerServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):  # keep the terminal quiet
        pass

    def _send(self, status: int, body: bytes, content_type: str, policy: str = FILE_POLICY) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", policy)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, status: int = 200) -> None:
        self._send(status, json.dumps(obj).encode(), "application/json")

    def _error(self, status: int, message: str) -> None:
        self._json({"error": message}, status)

    def _allowed(self) -> bool:
        # Refuse requests addressed to another host name (DNS rebinding).
        if self.headers.get("Host") in self.server.allowed_hosts:
            return True
        self._error(403, "unexpected Host header")
        return False

    def _from_page(self) -> bool:
        # Browsers only send custom headers cross-origin after a preflight we never approve.
        if self.headers.get("X-Tracepaper") == "1":
            return True
        self._error(403, "missing X-Tracepaper header")
        return False

    def _view(self, name: str) -> Optional[View]:
        """A listed view, or a view of a listed scene drawn on the fly ("a.step#x=10"). Only
        those, so nothing outside the project is reachable."""
        listed = list_views(self.server.directory)
        found = next((v for v in listed if v.name == name), None)
        scene, view = scenes.split_name(name)
        if found is None and view is not None:
            base = next((v for v in listed if v.name == scene and v.view is None and v.scene), None)
            try:
                if base is not None and scenes.view_spec(scenes.read_meta(base.path), view) is not None:
                    found = View(name, "sheet", base.path, view)
            except ValueError:
                pass
        return found

    def _listing(self) -> dict:
        views = []
        for v in list_views(self.server.directory):
            mtime = v.mtime()
            if mtime is None:
                continue
            sketch = _mtime(v.sketch())
            views.append({"name": v.name, "kind": v.kind, "mtime": mtime,
                          "sketch": {"mtime": sketch} if sketch else None, **({"plot": True} if v.plot else {})})
        return {"dir": str(self.server.directory), "initial": self.server.initial, "views": views,
                "folders": list_folders(self.server.directory)}

    def _static(self, rel: str) -> None:
        path = (VIEWER_DIR / rel).resolve()
        if not path.is_relative_to(VIEWER_DIR) or path.suffix not in CONTENT_TYPES or not path.is_file():
            return self._error(404, "not found")
        body, policy = path.read_bytes(), FILE_POLICY
        if path.suffix == ".html":
            inline = "".join(f" 'sha256-{base64.b64encode(hashlib.sha256(text).digest()).decode()}'"
                             for text in INLINE_SCRIPT.findall(body))
            policy = PAGE_POLICY.format(inline=inline)
        self._send(200, body, CONTENT_TYPES[path.suffix], policy)

    def do_GET(self) -> None:
        if not self._allowed():
            return
        url = urlsplit(self.path)
        path = url.path
        if path == "/":
            return self._static("project.html")
        if path.startswith("/view/"):
            view = self._view(unquote(path[len("/view/"):]))
            return self._static(PAGES[view.kind]) if view else self._error(404, "no such view")
        if path.startswith("/viewer/"):
            return self._static(path[len("/viewer/"):])
        if path == "/api/views":
            return self._json(self._listing())
        if path == "/api/graph":  # what in the build folder is built from what
            files = {v.name: v.path for v in list_views(self.server.directory) if v.view is None}
            return self._json(components.graph(self.server.directory, files))
        if path == "/api/pen":
            if self.server.pen_hub is None:
                return self._error(404, "no pen")
            query = parse_qs(url.query)
            client = query.get("client", [""])[0][:64] or uuid.uuid4().hex
            return self._stream_pen(self.server.pen_hub, client, query.get("draws", ["1"])[0] == "1")
        if path.startswith("/api/motion/"):
            view = self._view(unquote(path[len("/api/motion/"):]))
            if view is None:
                return self._error(404, "no such view")
            if not view.scene:
                return self._json({})
            try:
                return self._json(self.server.scenes.motion(view))
            except ValueError as e:
                return self._error(422, str(e))
        if path.startswith("/api/cnc/"):
            view = self._view(unquote(path[len("/api/cnc/"):]))
            if view is None or not cnc.is_cnc(view.path):
                return self._error(404, "no such machine code")
            try:  # the code as it goes to the machine, and what its .tp.json says of it
                return self._json({"meta": cnc.read_meta(view.path),
                                   "code": view.path.read_text(encoding="utf-8", errors="replace")})
            except FileNotFoundError:
                return self._error(404, "the view's file is gone")
            except ValueError as e:
                return self._error(422, str(e))
        if path.startswith("/api/gcode/"):
            view = self._view(unquote(path[len("/api/gcode/"):]))
            if view is None:
                return self._error(404, "no such view")
            return self._gcode(view, parse_qs(url.query).get("plate", [None])[0])
        if path.startswith("/api/frames/"):
            view = self._view(unquote(path[len("/api/frames/"):]))
            if view is None:
                return self._error(404, "no such view")
            if not view.scene:
                return self._json({})
            try:
                framed = scenes.frames(view.path, scenes.read_meta(view.path))
            except ValueError as e:
                return self._error(422, str(e))
            if framed:
                framed["frames"] = [{"at": f["at"], "values": f["values"]} for f in framed["frames"]]
            return self._json(framed)
        for prefix, sketch in (("/api/file/", False), ("/api/sketch/", True)):
            if path.startswith(prefix):
                view = self._view(unquote(path[len(prefix):]))
                if view is None:
                    return self._error(404, "no such view")
                query = parse_qs(url.query)
                frame, pose = query.get("frame", [None])[0], query.get("pose", [None])[0]
                try:
                    frame = None if frame is None else int(frame)
                    data = view.sketch().read_bytes() if sketch else self.server.view_file(view, frame, pose)
                except FileNotFoundError:
                    return self._error(404, "no sketch for this view" if sketch else "the view's file is gone")
                except ValueError as e:
                    return self._error(422, str(e))
                return self._send(200, data, VIEW_TYPES["sheet" if sketch else view.kind])
        self._error(404, "not found")

    def _gcode(self, view: View, plate_number: Optional[str]) -> None:
        """The G-code beside a slicer project (SPEC.md §2.9): which plates have any, where each
        plate's origin is, when it was sliced and whether the project changed since; or, with a
        plate's number, that plate's G-code itself."""
        files = dict(plate.gcode_files(view.path)) if view.path.suffix.lower() == ".3mf" else {}
        try:
            if plate_number is not None:
                if not plate_number.isdigit() or int(plate_number) not in files:
                    return self._error(404, "no G-code for this plate")
                return self._send(200, files[int(plate_number)].read_bytes(), "text/plain; charset=utf-8")
            if not files:
                return self._json({"plates": []})
            origins, project = plate.origins(view.path), view.path.stat().st_mtime_ns
            plates = []
            for n, f in files.items():
                sliced = f.stat().st_mtime_ns
                plates.append({"plate": n, "origin": list(origins[n - 1]) if n <= len(origins) else [0.0, 0.0],
                               "sliced": sliced // 1_000_000, "stale": sliced < project})
            return self._json({"plates": plates})
        except FileNotFoundError:
            return self._error(404, "the view's file is gone")
        except ValueError as e:
            return self._error(422, str(e))

    def _stream_pen(self, hub: PenHub, client: str, draws: bool) -> None:
        """Server-sent events: "status" when the tablet connects or drops or another view
        becomes active, "pen" per pen frame (only to the active view)."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.close_connection = True
        q = hub.subscribe(client, draws)
        try:
            while True:
                try:
                    items = [q.get(timeout=KEEPALIVE)]
                except queue.Empty:
                    self.wfile.write(b": keep-alive\n\n")  # notices viewers that went away
                    self.wfile.flush()
                    continue
                while not q.empty() and len(items) < 64:
                    items.append(q.get_nowait())
                if any(kind == "close" for kind, _ in items):
                    return
                self.wfile.write("".join(f"event: {kind}\ndata: {json.dumps(data)}\n\n"
                                         for kind, data in items).encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            hub.unsubscribe(q)
            self.server.window_closed()

    def _body(self, limit: int) -> Optional[bytes]:
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._error(411, "Content-Length required")
            return None
        if length > limit:
            self._error(413, "too large")
            return None
        return self.rfile.read(length)

    def do_POST(self) -> None:
        """/api/pen/connect connects the tablet and makes the asking view the one it draws in,
        taking the tablet over from any other viewer; /api/pen/active only does the latter, and
        /api/pen/disconnect lets the tablet go. Each takes {"client": id} and returns the status.
        /api/pen/view?client=id&done=time takes a PNG of the view the pen draws in, for the
        tablet's screen, with the strokes up to the one whose pen touched down at time in it."""
        if not self._allowed() or not self._from_page():
            return
        url = urlsplit(self.path)
        action = url.path.removeprefix("/api/pen/")
        hub, pen = self.server.pen_hub, self.server.pen
        if hub is None or action not in ("connect", "active", "disconnect", "view"):
            return self._error(404, "not found")
        if action == "view":
            body = self._body(MAX_VIEW_BYTES)
            if body is None:
                return
            query = parse_qs(url.query)
            if query.get("client", [""])[0] != hub.status["active"]:
                return self._error(409, "the pen draws in another window")
            try:
                done = int(query.get("done", ["0"])[0])
            except ValueError:
                return self._error(400, "done must be a number")
            return self._json({"shown": pen.show(body, done)})
        body = self._body(1024)
        if body is None:
            return
        try:
            client = str(json.loads(body)["client"])[:64]
        except (ValueError, KeyError, TypeError):
            return self._error(400, "expected {\"client\": id}")
        if action == "disconnect":
            pen.disconnect()
        else:
            hub.set_active(client)
            if action == "connect":
                pen.connect(hub)
        self._json(hub.status)

    def do_PUT(self) -> None:
        if not self._allowed() or not self._from_page():
            return
        path = urlsplit(self.path).path
        if not path.startswith("/api/sketch/"):
            return self._error(404, "not found")
        view = self._view(unquote(path[len("/api/sketch/"):]))
        if view is None:
            return self._error(404, "no such view")
        body = self._body(MAX_SKETCH_BYTES)
        if body is None:
            return
        try:
            root = ET.fromstring(body)
        except ET.ParseError as err:
            return self._error(400, f"not well-formed XML: {err}")
        if root.tag != f"{{{SVG_NS}}}svg":
            return self._error(400, "not an SVG document")
        target = view.sketch()
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tracepaper-", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(body)
            os.replace(tmp, target)
        except BaseException:
            os.unlink(tmp)
            raise
        print(f"saved {target}", flush=True)
        self._json({"mtime": _mtime(target)})


def make_server(target: Path, port: int = 0, pen=None, host: str = LOCAL) -> ViewerServer:
    """A server for a project folder, or for the folder of one view (which it then opens).

    Port 0 picks a free port. pen is a tablet (see pen.RemarkablePen) that the pages can
    connect and whose input then goes to the viewer. host is the address to listen on: this
    computer's own, or inside a container all of the container's ("0.0.0.0"), whose port is
    then published to the computer's own address. Either way the pages are at 127.0.0.1 or
    localhost and the same port, and a request for another name is refused.
    """
    target = target.resolve()
    if target.is_dir():
        directory, initial = target, None
    elif target.is_file() and (target.suffix.lower() in KINDS or target.name.endswith(SKETCH_SUFFIX)):
        directory, initial = target.parent, target.name
        if initial.endswith(SKETCH_SUFFIX):
            initial = view_of_sketch(initial)
    else:
        raise SystemExit(f"tracepaper: {target} is not a directory, a .step, .svg, .glb, .3mf or .cnc file")
    try:
        return ViewerServer((host, port), directory, initial, pen)
    except OSError:
        if port == 0 or host != LOCAL:  # a port published from a container must be the one asked for
            raise
        return ViewerServer((host, 0), directory, initial, pen)


def open_page(url: str) -> None:
    """Open url in the person's browser, in a tab of the one running if there is one, keeping
    what the browser writes (such as Chromium's "zygote ... Broken pipe") out of the viewer's
    output. $BROWSER, or outside Linux, as Python's webbrowser does."""
    opener = shutil.which("xdg-open") if sys.platform.startswith("linux") and not os.environ.get("BROWSER") else None
    if opener:
        try:
            subprocess.Popen([opener, url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
            return
        except OSError:
            pass
    threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()


def serve(target: Path, port: int, open_browser: bool, pen=None, host: str = LOCAL) -> None:
    try:
        server = make_server(target, port, pen, host)
    except OSError as e:
        raise SystemExit(f"tracepaper: cannot listen on {host}:{port}: {e.strerror or e}")
    print(f"Tracepaper: {server.directory}\n  {server.url}  (Ctrl+C to stop)", flush=True)
    if host != LOCAL:
        print(f"  Listening on {host}, for a container: publish the port to this computer only, "
              f"as 127.0.0.1:{server.server_address[1]}, not to the network.", flush=True)
    if open_browser:
        open_page(server.url)
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # stop the same way when killed
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if pen is not None:
            if pen.running:
                print("Starting the tablet's app again…", flush=True)
            pen.disconnect()
            server.pen_hub.close()
        server.server_close()
