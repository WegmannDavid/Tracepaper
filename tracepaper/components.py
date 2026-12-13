"""The project as a graph of what is built from what (SPEC.md §2.15).

Besides its views, a build folder can hold two kinds of file that say how the project hangs
together. Neither is geometry; the viewer shows them as tables, and the project page's graph
draws what uses them.

- A parametric component, <name>.component.json: something the project builds from
  parameters, such as a window. {"title", "about", "source", "parameters": [{"name", "unit",
  "default", "range": [lo, hi], "about"}]}. Its concrete examples are ordinary views beside
  it that use it.
- A table of variables, <name>.vars.json: named values the model is built from, which would
  otherwise be hidden in the code. {"title", "about", "source", "variables": [{"name",
  "value", "unit", "about"}]}.

A view, or a component, says what it is built from in its .tp.json (a component, in its own
file): "uses": [{"component": <path>, "with": {parameter: value}, "count": n}] and "reads":
[<path of a table of variables>]. Paths are from the file's own folder, with "/". A view
without a .tp.json of its own kind, such as a slicer project, says it in <file name>.tp.json
beside it (knobs.3mf.tp.json), which holds nothing else.
"""
from __future__ import annotations

import json
import posixpath
from pathlib import Path

from . import cnc, views

COMPONENT_SUFFIX = ".component.json"
VARS_SUFFIX = ".vars.json"


def kind_of(name: str):
    """"component" or "variables" for a file of this module's, by its name; else None."""
    return "component" if name.endswith(COMPONENT_SUFFIX) else "variables" if name.endswith(VARS_SUFFIX) else None


def _resolve(folder: str, ref: str) -> str:
    """ref, a path from folder, as a path from the build folder."""
    return posixpath.normpath(posixpath.join(folder, ref))


def _edges(name: str, meta: dict, problems: list) -> list:
    """What the file name says it is built from: [{"from", "to", "kind", "with", "count"}]."""
    folder, out = posixpath.dirname(name), []
    for use in meta.get("uses") or []:
        if not isinstance(use, dict) or not isinstance(use.get("component"), str):
            problems.append(f"{name}: each of \"uses\" is {{\"component\": path, \"with\": {{}}, \"count\": n}}")
            continue
        out.append({"from": name, "to": _resolve(folder, use["component"]), "kind": "uses",
                    "with": use.get("with") or {}, "count": use.get("count", 1)})
    for ref in meta.get("reads") or []:
        if not isinstance(ref, str):
            problems.append(f"{name}: \"reads\" lists the paths of tables of variables")
            continue
        out.append({"from": name, "to": _resolve(folder, ref), "kind": "reads"})
    return out


def _loop(edges: list):
    """A loop among the edges, as the names along it, the first again at the end; or None."""
    needs = {}
    for e in edges:
        needs.setdefault(e["from"], []).append(e["to"])
    done, path = set(), []

    def walk(name):
        if name in path:
            return path[path.index(name):] + [name]
        if name in done:
            return None
        path.append(name)
        found = next((loop for loop in map(walk, needs.get(name, [])) if loop), None)
        path.pop()
        done.add(name)
        return found

    return next((loop for loop in map(walk, list(needs)) if loop), None)


def graph(directory: Path, view_files: dict) -> dict:
    """The build folder's graph. view_files: {name: path} of its views' files (a scene once,
    not once for each of its named views). Gives {"nodes": the components and tables of
    variables, each {"name", "kind", "mtime", ...its file's content}, "edges": [{"from", "to",
    "kind", "with", "count"}] between files by name, "problems": [what is wrong, in words]}."""
    from .server import _walk  # the folders the viewer shows

    nodes, edges, problems = [], [], []
    for root, _, files in _walk(directory):
        for f in sorted(files):
            kind = kind_of(f)
            if not kind or f.startswith("."):
                continue
            path = Path(root) / f
            name = path.relative_to(directory).as_posix()
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    raise ValueError("not an object")
            except (OSError, ValueError) as e:
                problems.append(f"{name}: {e}")
                continue
            rows = data.get("parameters" if kind == "component" else "variables") or []
            nodes.append({"name": name, "kind": kind, "mtime": str(path.stat().st_mtime_ns),
                          "title": data.get("title"), "about": data.get("about"), "source": data.get("source"),
                          "rows": [r for r in rows if isinstance(r, dict) and "name" in r]})
            edges += _edges(name, data, problems)
    for name, path in view_files.items():
        try:
            if cnc.is_cnc(path):
                meta = cnc.read_meta(path)
            elif views.is_scene(path):
                meta = views.read_meta(path)
            else:  # a slicer project, a plot: a .tp.json beside it, for this alone
                beside = path.with_name(path.name + ".tp.json")
                meta = json.loads(beside.read_text(encoding="utf-8")) if beside.is_file() else {}
                if not isinstance(meta, dict):
                    raise ValueError("not an object")
        except (OSError, ValueError) as e:
            if not (cnc.is_cnc(path) or views.is_scene(path)):
                problems.append(f"{name}.tp.json: {e}")
            continue  # opening a scene or machine code says what is wrong
        edges += _edges(name, meta, problems)
    known = {n["name"] for n in nodes}
    for e in edges:
        if e["to"] not in known:
            problems.append(f"{e['from']}: {e['kind']} {e['to']}, which isn't in the build folder")
    loop = _loop([e for e in edges if e["to"] in known])
    if loop:  # nothing is built from itself: the graph is drawn with what is built from what to its left
        problems.append("built from itself, which can't be: " + " → ".join(loop))
    return {"nodes": sorted(nodes, key=lambda n: n["name"]),
            "edges": [e for e in edges if e["to"] in known], "problems": problems}
