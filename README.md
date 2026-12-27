# Tracepaper

A visual aid for working on CAD geometry with an AI.

The AI's build writes **views** of the model into its build folder, such as `build/`, among its other output:

- **Scenes:** the model's geometry, exact, as STEP files: solids, regions and curves in a tree of named parts, in the colours your CAD gives them, and nothing else about how they look. Beside each, a small `.tp.json` holds what STEP can't: dimensions (lengths, radii, diameters and angles), named sections and projections, frames and fields. The viewer shows a scene in 3D, and draws exact 2D drawings of it: sections through any plane, cut with OpenCascade, and projections with hidden lines. Circles stay circles and arcs come out as true arcs. A scene of regions in one plane is a 2D scene, shown as a drawing.
  - **Moving parts:** sliders, and formulas of them that turn and slide parts of the tree: a sash on its hinge, a handle on the sash, a bolt the handle drives. A flexible part, such as a steel band, can follow a path round corners, bent as one smooth part. Sliders can form a track of lines and branches, drawn as the AI likes, whose knob passes between them only where they join: a tilt-and-turn window's handle on an arc, with the tilt branching off its top and the opening off its middle. Move a slider and the parts move live, in 3D and in sections, in every window of the scene; the exact drawing follows once you let go. One STEP file, at rest, for any number of sliders.
  - **Frames:** a scene can come at several values of one or more axes, an insertion depth or a design variant, each a STEP file of its own, for parts that change shape: step through them, play them, and see per-frame values plotted along the axis, with their limits.
  - **Fields:** FEM results as `.vtu` files, over areas, along lines or at bare points: numbers as a colour map with a legend, vectors as arrows (displacements, contact forces), only what's over a limit, isolines, the mesh, the deformation scaled up, and the value under the pointer.
  - On any of these, you hide parts, drag labels out of the way and sketch roughly what you want changed. Press Save, then tell the AI what you drew. It finds the sketch file next to the scene, makes the change in the real CAD pipeline and rebuilds, and the viewer reloads.
- **Plots:** curves and values over axes as `.plot.json` files, such as a glazing's sound transmission loss over frequency or a clip's force over lift: linear or log axes, panels side by side or stacked, band values with their spread and the curve at every frequency faint behind them, an ordered family of series in one hue from light to dark, marks and limits, and a rating per series in the legend. Drawn as a drawing, so you hide series in the tree, read values under the pointer and sketch on it; the AI reads your strokes in Hz and dB.
- **Machine code for a CNC machine:** `.cnc` files, G-code exactly as it goes to the mill or router, with a `.cnc.tp.json` beside each that gives the block of stock and the tools. The viewer shows the block as the code cuts it, up to any line of the file, with the tool's path, and says which rapid moves go through the stock and what of the code it doesn't show (drilling cycles, for one). It knows nothing of the machine, clamps, feeds or speeds.
- **Slicer projects:** `.3mf` files as OrcaSlicer or Bambu Studio save them. The viewer shows them in 3D: the printer's plate and where the pieces sit on it, in their filaments' colours, so you can check the layout. With the G-code of a trial slice beside it, the view also shows the lines the printer lays down, layer by layer, as a slicer's preview does. To print, open the same file in the slicer.
- **Older views:** 2D sheets the AI drew itself as layered SVG files, and 3D models as `.glb` files ([SPEC-v0.md](SPEC-v0.md)), are still shown.

Tracepaper doesn't care which CAD tool or constraint solver is behind a scene. The format is described in [SPEC.md](SPEC.md).

## Viewer

Needs Python 3.9 or newer and a browser, and nothing else from PyPI, except for scenes: those need OpenCascade's Python binding, OCP, which CadQuery and build123d install. Without either, `pip install -e ".[scenes]"` installs it. Tracepaper is tested with OCP 7.9 and doesn't work with OCP 8 yet. Beyond Python:

- `rsvg-convert` (librsvg), for the PNGs of `tracepaper render` and `tracepaper inspect`;
- `ssh`, for a reMarkable;
- `git`, for `tracepaper check`.

```sh
python3 -m tracepaper view tests/geometry     # the test scenes, from this directory
```

- **The project page** shows the build folder as a tree: its scenes and their named views, slicer projects and older views, and its subfolders, empty ones too. Folders start folded: click one to unfold it; the browser remembers which are unfolded. A folded folder says when a sketch inside it waits for the AI. Each view opens in a tab of its own (drag tabs out to put several side by side), and a view's window has a menu of all views, grouped by folder.
- **Graph**, on the project page, shows the build folder as a graph in place of the list: a card for each file, a box for each folder, and an arrow from each file to what it is built from, which stands to its left. Parametric components (`ƒ(x)`) and tables of the variables the model is built from (`Vars`) are cards too, and unfold into their tables; they also show in the list. Folders, tables and cards start folded, and the browser remembers what you unfolded. The wheel zooms, a drag with the middle button (or `Shift` + right drag) pans, and Fit (`F`) brings it all back. The pointer on a card or a folder's name lights up its arrows. The build says all of this in small files ([SPEC.md §2.15](SPEC.md)); the viewer only shows it, and changes nothing in the project.
- **The build folder** holds the views among the build's other output: every `.step`, `.plot.json`, `.3mf`, `.cnc`, `.svg` and `.glb` in it shows up, and nothing else, nor folders whose names start with a dot. The build arranges the views in subfolders as it likes, writes each view over its old file, and deletes views it no longer makes, but never empties the folder wholesale: your saved sketches wait next to their views until the AI has handled them.
- **Updates:** a window updates by itself when its files change. A 3D view keeps the camera where you left it.
- **Drawings:** a scene's named views open from the project page: sections and views from a direction, drawn exactly, with their hidden lines on a layer of their own. Parts keep the same colours as in 3D; cut faces are hatched at 45° to their own main outlines, alternating direction and spacing so that parts side by side stay apart. A projection that OpenCascade's exact hidden-line removal gets wrong, as it can on lofts, or doesn't finish within 30 s, is drawn from a fine mesh instead.
- **Sliders:** below the tree, a slider for each of a scene's sliders, with the value to type in; double-click one to put it back. Moving one moves the parts live in the 3D view and in every open drawing of the scene; a section cuts the moving parts from the 3D view's triangles while you drag, and the exact drawing replaces it when you let go (or hold still). A sketch saved meanwhile records where the sliders were.
- **Frames:** below the tree, a slider for each axis, with ◀ ⏵ ▶ (the arrow keys step too), the frame's values, frames outside a limit marked red, and a plot of each value against the first axis, or another axis or value (force against deflection). *Trail* shows every frame faintly behind the one shown, of everything or of one part. Your ink stays as you step through them, and so do moved labels; dimensions and notes can change from frame to frame.
- **Fields:** below that, each field's colour map, whose ends you can type in, *Only outside its limits*, *Isolines*, *Mesh*, and *Deformation ×* where the field moves the mesh. A vector field has *Arrows*, *Length ×*, *Values* (each arrow's, written beside it) and *Colours* (its lengths' colour map). Pointing at the field shows its value there, or an arrow's near it.
- **Plots** open as drawings. The tree has each series (a family as a node holding its members, a series holding its detail curve), the pointer reads the axes' values and the nearest point of a series shown, with its spread, and series stay apart in greys by their dashes and markers.
- **Text size:** **A−** and **A+** on a drawing make the dimensions' and symbols' text smaller or larger, through the ISO heights, with their arrowheads; the notes keep theirs. For a drawing that spans much more than its details, such as a section through a wall with a window profile in it. The browser remembers it for each view.
- **3D views:** drag with the right button to rotate, with the OCP CAD viewer's trackball: near the middle it tips the model over, near the edge it turns it about the line of sight; with `Ctrl` only up/down counts, with `Alt` only sideways. **Z up**, the button above the cube, makes it a turntable instead: Z stays up on screen, sideways drags turn the model about it and up/down ones tip the view, as far as straight down; slicer projects and machine code start that way. Pan with the middle button, or without one with `Shift` + right drag (`Shift` or `Space` + left drag works too), and scroll to zoom. Otherwise the left button never turns or moves the view: it is for the pen and the eraser. The **view cube** in the bottom left turns with the model, with CAD's X, Y and Z axes running from its corner: click a face to look from that side (Front, Back, Left, Right, Top, Bottom), an edge to look from between two, a corner from between three. The keys `0`, `7`, `1` and `3` look isometric, from above, from the front and from the right. The two short arrows curving round the cube's upper corners turn the view a quarter about the line of sight, counter-clockwise or clockwise. The buttons under the cube, where a drawing has its Fit and text size, are the view's other controls: Fit (`F`) frames what's shown, Edges (`E`) switches the edges off and on, Transparent (`T`) makes every face half see-through, as in the OCP viewer, to see what's inside, and Perspective (`O`) draws the model as a camera would see it instead of orthographic, from the same direction and at the same size where it turns. Sketching switches back to orthographic. The **slice cube**, in the bottom right, cuts the model with planes along X, Y and Z: the box stands for the model's extent and turns with it, with a knob for each axis on one of its edges. Drag a knob to move that plane through the model, click it to switch the plane on or off; a plane that is on shows in the box, and above it you can type where it goes in mm, and `⇄` keeps the other side. Cut parts are closed in their own colours. *Section only* leaves just those cut faces, seen straight on when one plane is on, and *Cut a corner* takes away only what lies beyond all the planes.
- **Sketching over a 3D view:** press **Pen** (`P`) and draw with the mouse, or with the reMarkable's pen. **Line** (`L`), **Arrow** (`A`) and **Text** (`N`) draw with the mouse what a hand can't (see the keys below); they work on drawings too. Line and Arrow draw one graph: every click puts a vertex, joined by an edge to the one you started from, and with either tool on all vertices show as dots. Click a vertex to go on from it or to end an edge on it, so edges share vertices and a loop closes on its first one; drag a vertex to move it with all its edges, and drop it on another to make them one. An arrow is an edge with a direction, from the first vertex clicked to the second. **Text** gives a vertex a text: click empty space for a new vertex with a text, or a vertex to give it one; click a vertex that has a text to fold it away to "…" and again to bring it back, and click a text itself to type it again. With no tool the same clicks fold: on a vertex or an edge with a text, or on the text or its "…" itself. With Line or Arrow on, a click on the text or its "…" does. An edge takes a text the same way, by a click on the edge: it stands at the edge's middle. Texts move with their vertex or edge, and erasing an edge takes its text along. **Erase** (`X`) takes away whole strokes, lines, arrows and texts the mouse drags over, as the pen's other end does. You draw on the plane you're looking at, so while there's ink the view only pans and zooms; turning it first asks to wipe the ink. The saved sketch file stays for the AI, and saving ink from the new direction asks before it replaces that file. Save writes `<name>.step.sketch.svg`, a picture of the view with your ink over it, placed in the model. In *Section only*, looking straight at the section, the ink is on the section's plane. For exact coordinates under your ink, sketch on a drawing instead. While there is ink on the view, the cube in the corner is faded under a lock: the ink is drawn for this direction, and turning the view asks first, since it wipes the ink.
- **Slicer projects** open in the 3D view, where the tree has the plate, *Pieces* with each piece by name, and the printer's build volume, hidden at first: show it to check that tall pieces fit. The orange corner of the plate is the part the printer keeps for itself. `tracepaper render plate.3mf` draws it from above and says which pieces are off the plate, over that corner or too tall.
  - **G-code:** if the build put the G-code of a trial slice beside the project, the tree also has *G-code*, shown from the start, in a view that starts transparent. Its eye hides and shows the lines the printer lays down, each kind in its colour: walls, infill, supports and the rest, listed inside it with the filament each takes, to hide and show one by one. Hide *Pieces* to see it alone. While any of it shows, *Layer* below the tree shows the print up to a layer (`↑` `↓`) and *Line* up to a line in it (`←` `→`, with `Shift` ten at a time), with the file's lines there, the print time and the filament. It is the build's slice: what you change in the slicer afterwards prints differently, and the panel says when it was sliced.
- **The tree panel:** every view shows its named parts in the same panel: a scene's assembly tree, in 3D and in its drawings, an older sheet's named groups. It starts folded, showing only the top level; `▸` unfolds a node. Hiding works as in the OCP viewer, in that window only:
  - A node's eye hides or shows it with everything inside it. Inside a hidden node, a node can be shown again on its own; half an eye means only part of what's inside shows.
  - `Ctrl`+click on a name shows only that node; once more shows everything again. `Alt`+click hides it.
  - Pointing at a node in the tree lights it up in the view, so it is found: in 3D also when it is hidden or behind other parts.
  - The *Tree* heading folds the whole tree away, for room for what is below it in the panel. The eye beside it hides or shows everything at once: hide it all, then show the one node you want.
  - A part drawn in one colour has a dot of it before its name. What starts hidden comes from the file.
- **What the viewer lets in:** it serves on `127.0.0.1` only, to pages of its own, and writes nothing but sketch files next to their views. A view's file never runs as script, in the viewer or opened by its address, and loads nothing from another host: the server's `Content-Security-Policy` sees to it, so a sheet from somebody else is safe to look at. Any program of any user on the same computer can still reach the server.
- **After updating Tracepaper,** restart a running `tracepaper view`. Pages come fresh from disk, but the server behind them doesn't.

To get a `tracepaper` command for use in other projects:

```sh
pip install --user -e .
tracepaper view build                           # the build folder, or a single view
```

| | |
|---|---|
| `P` | Pen on or off: the left button draws |
| `L` | Line on or off: each click is a vertex, joined to the last; click a vertex to go on from it, drag one to move it; a right click, `Enter`, `Esc` or a click on the last vertex again stops going on |
| `A` | Arrow on or off: as Line, each edge an arrow from the vertex before to the next |
| `N` | Text on or off: click a vertex or empty space, type, `Enter` (`Esc` drops it); click a vertex with a text to fold it away or back out |
| `Esc` | every tool off (the default): the left button moves dimension labels and folds a sketch's texts |
| `X` | Erase on or off: the left button erases whole strokes, as the reMarkable's eraser does |
| `1`–`4` | ink colour; the arrow after the four swatches folds out eight more |
| `I`, then click | pick the ink colour from something on the sheet, or from a part in a 3D view; on a sheet `5` selects it again later |
| scroll | zoom |
| middle drag; without a middle button `Shift` + right drag (or `Shift` or `Space` + left drag); one finger | pan |
| right drag | rotate a 3D view; nothing on a drawing |
| two fingers | pinch zoom |
| `F` | fit the sheet |
| `Ctrl+Z` / `Ctrl+S` | undo / save |

## Drawing with a reMarkable 2

Press **Connect reMarkable** in a view's toolbar. The tablet's pen then draws in that window, and the mouse keeps doing everything else, even at the same time. The pen's other end erases whole strokes. The same button then reads **Disconnect**, which gives the tablet back; its dot is green while the tablet is connected and amber when something is wrong, and its tooltip says more.

The tablet shows the view you draw on, lined up with the pen, so you can look at the tablet instead of the screen. A 3D view shows there only while you sketch, with **Pen** on or ink on the view; otherwise the tablet shows just the frame of where the pen draws, so turning the model doesn't keep its screen busy. A 3D view stays orthographic while the pen draws in it, since ink is drawn on the plane that view looks at:

- **The picture** follows the window: it's sent again shortly after you pan, zoom, turn the model, hide something or draw. A grey frame marks the part of the tablet the pen draws in.
- **While you draw,** the tablet draws the stroke itself, in black and as fast as the tablet's own app does. When you lift the pen, the viewer's version of it replaces that a moment later, in its colour as a shade of grey.
- **Disconnect on the tablet:** the button in its top right corner, tapped twice with a finger. The pen only draws.

- **Several windows.** The pen draws in the one you used last with the mouse, or the sheet you opened last; the other windows' button then reads **Connect here**, which moves it there.
- **Several viewers.** Only one can have the tablet. Connecting in one takes the tablet from any other Tracepaper viewer that has it, which then shows "taken by another viewer" and leaves it alone. So a viewer can keep running all day without holding the tablet.
- **Closing the windows** lets the tablet go too, ten seconds after the viewer's last window closed, and so does stopping the viewer.
- **Mapping.** The tablet covers the part of the sheet in view, so zooming in with the mouse gives finer control.
- **Aspect ratio.** The view's shape is fitted into the middle of the tablet at one scale for both axes, so a circle drawn on the tablet stays a circle. The button's tooltip shows how much of the tablet that is; the strips outside it do nothing.
- **Holding the tablet.** Landscape with the power button on the right is the default. Use `--rotate 270` for the power button on the left; 0 and 180 are portrait.
- **Connection.** The tablet is reached with `ssh remarkable`, or `tracepaper view --tablet-host HOST` for another host name. If the connection drops, the viewer reconnects by itself, unless another viewer has taken the tablet meanwhile.
- **Setting up a computer for it,** once. The USB cable makes a small network of its own, where the tablet is always `10.11.99.1`, so it needs no Wi-Fi or internet. Add to `~/.ssh/config`:

  ```
  Host remarkable
      HostName 10.11.99.1
      User root
      UserKnownHostsFile /dev/null
      StrictHostKeyChecking no
  ```

  Then, with the tablet plugged in and awake, run `ssh-copy-id remarkable` (after `ssh-keygen -t ed25519` if the computer has no key yet). It asks once for the tablet's password, shown under Settings → Help → Copyrights and licenses. The viewer logs in without asking, so it needs the key. `ssh remarkable echo ok` should then print `ok` without asking for anything. Several computers can be set up this way; one at a time has the tablet.
- **The tablet's own app.** It's closed while connected, so strokes don't also land in a notebook there. The app starts again on disconnecting, or by itself 20 seconds after the connection is lost.
- **The tablet's screen** is drawn by a small program, `tracepaper/tablet/tracepaper-screen`, which the viewer copies onto the tablet (to `/home/root/.tracepaper/`) when connecting. It's built for the tablet's software version 3.23; after an update of the tablet, rebuild it if the tablet stops showing the view: install reMarkable's [SDK](https://developer.remarkable.com/links) for the new version into `~/codex-sdk/rm2/<version>` and run `tablet/build.sh`. Without the program, the pen still works, just without the picture on the tablet.

## Using Tracepaper from other projects

Link this checkout in, rather than copying it, so other projects always use the current code, spec and skill:

```sh
pip install --user --no-build-isolation -e .                          # `tracepaper` and `import tracepaper` run from here
ln -s "$PWD/skills/tracepaper" ~/.claude/skills/tracepaper            # the Claude Code skill
```

- **The skill** (`skills/tracepaper/SKILL.md`) teaches Claude in any project how to write scenes, run the viewer and act on your sketches. Its `SPEC.md` is a link to the spec here, and the skill tells Claude to read it fresh each session.
- **Updates** reach other projects as soon as the files change here:
  - spec and skill edits;
  - viewer changes, after a page reload;
  - server or tablet connection changes, after restarting that `tracepaper view`.
- **New skills** are only noticed by new Claude sessions. Once a session knows the skill, it reads the current files each time it uses it.

### Versions and migrating

Each project records the Tracepaper version it last worked with in `.tracepaper-version` at its root. With this hook in `~/.claude/settings.json`, every Claude session that starts in a project using Tracepaper checks it first:

```json
"hooks": {
  "SessionStart": [
    { "matcher": "startup|resume",
      "hooks": [{ "type": "command", "command": "\"$HOME/.local/bin/tracepaper\" check 2>/dev/null || true", "timeout": 30 }] }
  ]
}
```

The full path keeps it working in a project whose own Python environment is active. `tracepaper check` says nothing when all is well. Otherwise Claude opens the session by telling you:

- **A newer version is on GitHub:** what changed, and whether you want it. Updating pulls this checkout, which updates Tracepaper for every project, then migrates this one. Keeping your version (`tracepaper adopt --skip`) means it isn't offered again.
- **This checkout moved past the project's version,** because you updated it from another project: the old version is gone, so Claude migrates the project once you agree.
- **A viewer of the project runs older server code:** restart it.

After migrating, `tracepaper adopt` records the new version. The check fetches from GitHub, which takes a second, and works offline with what it last fetched.

`tracepaper render scene.step#view` (or `name.plot.json`, or `plate.3mf`) and `tracepaper inspect [path]` are the AI's side of the loop. `render` draws a view as the viewer does, as SVG and PNG, so the AI can look at it first, and says what's wrong in its `.tp.json`; a slicer project it draws from above and checks against the plate. `inspect` reports on the newest sketch file under `path` (strokes, picked colours, moved labels, frames) and renders the whole view plus close-ups of the ink.

## In a container

For one person on their own computer who wants Tracepaper, and the AI working with it, kept away from the rest of the computer. The `Dockerfile` builds two images, and `compose.yaml` runs either, with Docker or Podman:

```sh
TRACEPAPER_PROJECT=~/Projects/house docker compose up viewer                        # the viewer on the project
TRACEPAPER_PROJECT=~/Projects/house docker compose run --rm --service-ports agent   # Claude Code on the project
```

With rootless Podman, set `PODMAN_USERNS=keep-id` as well, so that you inside the container are you outside it; without it, the container can't write into the project.

- **`viewer`** is `tracepaper view` on the project, with OCP for scenes, and `render` and `inspect`. Its pages are at `http://127.0.0.1:7310`, as without a container.
- **`agent`** is the viewer's image with Claude Code, the Tracepaper skill and CadQuery. Claude starts the viewer itself, as the skill says, at the same address. Log in once inside, or pass `ANTHROPIC_API_KEY`: its home folder is a volume, `agent-home`, which keeps the login and Claude's settings.
- **One of the two at a time:** both use port 7310.
- **What a container sees:** the project's folder, at `/project`, and nothing else of the computer: not your home folder, nor your ssh keys. It runs as you (set `UID` and `GID` if yours aren't 1000), so what it writes into the project is yours, and without any of root's capabilities. The CAD scripts that the AI writes and runs are held by the same walls. It does reach the internet, which Claude needs. Under SELinux (Fedora), mounting labels the project's folder for the container (`:Z`), so name a project's folder, not your home folder.
- **The port** is published to this computer only (`127.0.0.1:7310`), under the same number inside and outside: the viewer answers only pages at `127.0.0.1` or `localhost` with its own port. Inside, it listens on all the container's addresses (`TRACEPAPER_HOST=0.0.0.0`, or `tracepaper view --host`). Don't publish the port to the network: the viewer asks nobody who they are.
- **Versions:** the image holds the Tracepaper it was built from, the Python packages listed in `docker/constraints.txt` (OCP 7.9.3, CadQuery 2.8.0), and the Claude Code version named in the `Dockerfile`. To update, pull this repository and build again (`docker compose build`). `tracepaper check` has nothing to say inside, since the image isn't a checkout.
- **To check an image** after changing a version, in a project with a scene: `docker compose run --rm viewer tracepaper render build/<scene>.step` draws it and says where, and `docker compose run --rm agent python -c "import cadquery, OCP; print(cadquery.__version__, OCP.__version__)"` says what the CAD scripts get.
- **A reMarkable** isn't set up in the containers: they have no ssh key for it. Run the viewer outside a container to draw with one.

## Writing scenes

Any CAD program's STEP export works: CadQuery's `assembly.export("build/part.step")`, build123d's `export_step`, FreeCAD's. Name the parts, since the names are the tree you hide things with. Colours are kept, see-through ones too (glass), and the viewer picks one for parts without. `tracepaper.views.save_scene(assembly, path, meta)` writes a CadQuery assembly and its `.tp.json` without the viewer ever reading half a file.

[`examples/cabinet/make_views.py`](examples/cabinet/make_views.py) is a small project of its own: a cabinet as one scene, with nested groups, two named sections with dimensions, and a slider for each of its two doors that swings it open; and the doors' knob as a scene of its own, a part to 3D print that needs supports (`tracepaper view examples/cabinet`). Its views aren't in the repository: run the script first, with CadQuery, to write them. [`make_print.py`](examples/cabinet/make_print.py) lays two knobs out on a printer's plate with OrcaSlicer, as `print/knobs.3mf`, with the G-code of a trial slice beside it, which shows their supports. [`make_cnc.py`](examples/cabinet/make_cnc.py) there writes machine code for a CNC router, `pull.cnc`: a finger pull routed into a block with an end mill, a ball nose and a V bit.

The example also shows the graph: its knob is a parametric component with two examples beside it, the cabinet's dimensions are a table of variables, and the cabinet and the print plate say they use the knob.

[`tests/geometry/make.py`](tests/geometry/make.py) writes the test scenes, with CadQuery: one solid on each kind of surface; a bracket with a named section and its dimensions; freeform surfaces and a curve; a hinge three levels deep whose frames open its door; a window whose sash turns on its hinge, its handle on the sash and its bolt driven by the handle, on two sliders; a steel band sliding in its guide round a corner, bent along its path; a 2D profile with dimensions, notes and a stress field with one value per element; a snap clip pushed into its groove, with its force, strain and pull-out force per frame and limits both ways, the strain in its arm as a field, a key as notes, dimensions of each frame's own, its arm's centre line as a Bézier curve with its ends and handles as points, the contact point, and the bump's push on the hook as forces where they touch; the same clip 0.35 times as big, a detail 15 mm across with a dozen dimensions; 64 copies of one part; a cantilever with its stress, its displacement as arrows, the load along its top as a band and the support's reactions as forces; and a window's corner in the colours CAD gives it, with see-through glass and a seal left without one.

## Writing plots

`tracepaper.views.save_plot(path, plot)` checks a plot (a dict, [SPEC.md §2.12](SPEC.md)) and writes it as `path`, a `<name>.plot.json`, without the viewer ever reading half a file; it raises `ValueError` saying what's wrong and where. Series say what they are (`curve`, `values` or `points`, `detail-of`, `family`, `low` and `high`), never how they look. `make.py` writes two test plots into `tests/geometry/plots/`: the cantilever's bending moment and deflection, stacked on one x axis, with "measured" values and a limit; and made-up transmission loss of single panes over third octaves.

## Writing older sheets

Anything that writes SVG following [SPEC-v0.md](SPEC-v0.md) works. For Python there's a small helper, `tracepaper.sheet`, which supports layers, sublayers and named parts for the viewer's tree; the viewer's drawings are made with it too. [`examples/bracket/make_sheets.py`](examples/bracket/make_sheets.py) uses it to draw a section and a top view of a bracket.

Slicer projects come from the slicer's own command line, for OrcaSlicer `orca-slicer --load-settings "machine.json;process.json" --load-filaments filament.json --export-3mf plate.3mf pieces.stl …`. The viewer reads them itself (`tracepaper/plate.py`), and never slices or prints. For the G-code view, the build also slices a copy on trial (`orca-slicer --slice 0 --export-3mf sliced.3mf plate.3mf`) and puts that copy's `Metadata/plate_1.gcode` beside the project as `plate.3mf.plate_1.gcode`, one file for each plate.

Models are written by the CAD code itself. For CadQuery, use `tracepaper.model.export(assembly, "bracket.glb", hidden=["screw"])`: it writes the assembly and marks the listed parts as hidden at first. See [`examples/bracket/make_model.py`](examples/bracket/make_model.py), which needs CadQuery. The 3D view uses [three.js](https://threejs.org) 0.170.0, bundled in `tracepaper/viewer/vendor/` (MIT).

## Tests

```sh
python3 -m unittest discover tests
```

`test_sheet.py` checks that the Python writer and the viewer draw annotations identically; this needs `gjs`. `test_scene.py` checks sections, projections and drawings on the scenes in `tests/geometry`; this needs OCP. `test_browser.py` runs the viewer in headless Firefox. Each is skipped if its tool is missing.

## Licence

Copyright © 2026 David Wegmann. All rights reserved: see [LICENSE](LICENSE). The bundled three.js keeps its MIT licence.
