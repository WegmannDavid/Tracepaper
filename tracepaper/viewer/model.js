// Tracepaper's 3D view: a .glb model, such as a CadQuery assembly's export, in its
// colours and with the edges between its faces, or a slicer's project (.3mf), which the
// server turns into one. Rotate, pan and zoom; it reloads when the file changes and keeps
// the camera. Sketch over it with the mouse or a tablet's pen; Save writes
// <model>.glb.sketch.svg (SPEC.md §3.1).
import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { mergeGeometries } from 'three/addons/utils/BufferGeometryUtils.js';
import { TP_NS, fmt } from './annotations.js';
import { CadControls } from './controls.js';
import { Edges } from './edges.js';
import { FramePanel } from './frames.js';
import { layerOf, parseGcode } from './gcode.js';
import { DRAW_TOOLS, ERASER_CURSOR, INK_COLORS, Ink, PenInput, Shapes, coalesced, moreColors, pickerButtons, swatch } from './ink.js';
import { $, CLIENT, fetchOk, listViews, panelDivider, renderViewsMenu, toaster, viewUrl } from './page.js';
import { ScreenFeed, Tablet } from './pen.js';
import { renderLayers } from './screen.js';
import { SVG_NS, growViewBox, inkBounds, inkLayerOf, parseSvg } from './sheetdoc.js';
import { SliderPanel } from './sliders.js';
import { Toolpath, colorOf } from './toolpath.js';
import { CncView, toolName } from './cncview.js';
import { split, splitSegments, withMade } from './bend.js';
import { Slices } from './slices.js';
import { SliceCube } from './slicecube.js';
import { flatten, foldable, hiddenAndShown, renderTree } from './tree.js';
import { AXIS_COLORS, ViewCube, directionName } from './viewcube.js';

const POLL_MS = 1000;
// Drawn at this many times the screen's resolution and scaled down, which smooths edges and
// outlines; less on screens that are sharp already.
const SUPERSAMPLE = window.devicePixelRatio >= 2 ? 1.5 : 2;
const EDGE_ANGLE = 25; // degrees: within a face, triangles meeting at less than this get no edge line
// Directions to look from and which way is up on screen, in CAD coordinates (z up). Fronts face -y.
const LOOKS = {
  iso: { dir: [1, -1, 1], up: [0, 0, 1] },
  top: { dir: [0, 0, 1], up: [0, 1, 0] },
  front: { dir: [0, -1, 0], up: [0, 0, 1] },
  right: { dir: [1, 0, 0], up: [0, 0, 1] },
};
const ui = {
  canvas: $('tpv-canvas'), view: $('tpv-view'), status: $('tpv-status'), empty: $('tpv-empty'),
  toast: $('tpv-toast'), axes: $('tpv-axes'), upright: $('tpv-upright'), cube: $('tpv-cube'), edges: $('tpv-edges'), slices: $('tpv-slices'), sliceCube: $('tpv-slicecube'),
  penButton: $('tpv-pen-button'), penCursor: $('tpv-pen-cursor'), fit: $('tpv-fit'), tree: $('tpv-layers'),
  bar: $('tpv-bar'), ink: $('tpv-ink'), inkLayer: $('tp-sketch'), swatches: $('tpv-swatches'),
  undo: $('tpv-undo'), clear: $('tpv-clear'), save: $('tpv-save'), hint: $('tpv-hint'),
  transparent: $('tpv-transparent'), perspective: $('tpv-perspective'),
  frames: $('tpv-frames'), framesHead: $('tpv-frames-head'), motion: $('tpv-motion'), motionHead: $('tpv-motion-head'),
  gcode: $('tpv-gcode'), gcodeHead: $('tpv-gcode-head'), cnc: $('tpv-cnc'), cncHead: $('tpv-cnc-head'),
};
const viewName = decodeURIComponent(location.pathname.slice('/view/'.length));
const toast = toaster(ui.toast);

// glTF is y up; CAD files exported from z-up CAD carry a turn into it on their root,
// so a CAD direction (x, y, z) is (x, z, -y) in the scene.
const toScene = ([x, y, z]) => new THREE.Vector3(x, z, -y);
const fromScene = (v) => [v.x, -v.z, v.y];
const isScene = /\.(step|stp)$/i.test(viewName); // a scene (.step), with sliders and frames

// Without WebGL (switched off, or no working GPU process) there is nothing to draw with:
// say so, and keep the rest of the page working.
let renderer = null;
try {
  renderer = new THREE.WebGLRenderer({ canvas: ui.canvas, antialias: true, stencil: true }); // stencil: slice caps
  renderer.localClippingEnabled = true;
  renderer.setPixelRatio(window.devicePixelRatio * SUPERSAMPLE);
} catch (err) {
  ui.empty.textContent = `This browser can't draw 3D right now: ${err.message} `
    + '(WebGL is off or unavailable; see about:support in Firefox, brave://gpu or chrome://gpu otherwise).';
}
const scene = new THREE.Scene();
scene.background = new THREE.Color(0xf4f3ef);
scene.add(new THREE.HemisphereLight(0xffffff, 0x9a968c, 1.6));
const camera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0.1, 1000);
const headlight = new THREE.DirectionalLight(0xffffff, 1.8);
headlight.position.set(0.5, 1, 2); // follows the camera, so the side facing you is always lit
camera.add(headlight);
scene.add(camera);
// Rotate, pan and zoom as in the OCP viewer.
const controls = new CadControls(camera, ui.canvas);
controls.addEventListener('change', render);

// The perspective view, as the OCP viewer's other camera: seen from the same direction as
// the orthographic camera, which the controls keep turning, panning and zooming, with the
// OCP viewer's field of view, from the distance at which the plane through the point
// turned about looks as large as in the orthographic view.
const FOV = 22; // degrees
const perspective = new THREE.PerspectiveCamera(FOV, 1, 0.1, 1000);

// The camera the view is drawn with.
function viewCamera() {
  if (!state.perspective) return camera;
  const half = (camera.top - camera.bottom) / 2 / camera.zoom;
  const distance = half / Math.tan(THREE.MathUtils.degToRad(FOV / 2));
  const back = new THREE.Vector3(0, 0, 1).applyQuaternion(camera.quaternion);
  Object.assign(perspective, { aspect: (camera.right - camera.left) / (camera.top - camera.bottom),
                               near: distance / 50, far: distance + 4 * state.radius });
  perspective.position.copy(controls.target).addScaledVector(back, distance);
  perspective.quaternion.copy(camera.quaternion);
  perspective.layers.mask = camera.layers.mask;
  perspective.updateProjectionMatrix();
  perspective.updateMatrixWorld();
  return perspective;
}

const edges = renderer && new Edges(renderer, camera);
const slices = new Slices();
const state = {
  model: null, mtime: null, half: 1, loads: 0,
  tree: [], expanded: new Set(),
  choices: new Map(), // key -> hidden, what this window's person switched; kept when the model reloads
  message: { text: '', error: false }, // how loading went
  // Sketching: drawing with the mouse, in color; the undo list; whether the ink is unsaved;
  // the sketch file's time, while there is one, and whether its ink was wiped from the view
  // (turning it), so that saving would replace ink the AI hasn't seen; gen counts saves,
  // which polls in flight ignore.
  drawing: false, drawTool: 'pen', erasing: false, color: INK_COLORS[0][1], undo: [],
  picking: false, prevTool: 'move', colorFrom: null, picked: null, // the colour picker: the node whose colour the ink has
  dirty: false, sketchMtime: null, sketchWiped: false,
  gen: 0, saving: false,
  // The transparent view. How a view's options start depends on what it shows: a slicer project
  // starts transparent, so that G-code shows inside its pieces.
  transparent: /\.3mf$/i.test(viewName),
  perspective: false, radius: 1, // the perspective view, and the model's bounding radius for it
  penHere: false, // whether the tablet's pen draws in this window
};
let feed = null; // the tablet's screen (below), sent the view again shortly after each change while sketching
let resolveReady;
const ready = new Promise((resolve) => { resolveReady = resolve; });

function render() {
  if (renderer) {
    const view = viewCamera();
    if (slices.on) edges.pass(scene, view); // for the outline of the cut
    renderer.render(scene, view);
    slices.outline(renderer, edges);
  }
  renderAxes();
  placeInk();
  if (feed && streaming()) screenChanged(); // feed: once the page is set up
}

// The view cube and CAD's axes, in the bottom left, as the camera sees them.
const cube = new ViewCube(ui.cube, (look) => frame(look));
// The slice cube, in the bottom right (slicecube.js): its knobs move and switch the slice planes.
const sliceCube = new SliceCube(ui.sliceCube, slices.planes, {
  move: (p, at) => moveSlice(p, at),
  toggle: (p) => { p.on = !p.on; sliceChanged(p, !p.on); },
});
function renderAxes() {
  const toView = camera.quaternion.clone().invert();
  const turned = (v) => toScene(v).applyQuaternion(toView).toArray();
  cube.render(turned);
  sliceCube.render(turned);
}

function resize() {
  const w = ui.canvas.clientWidth, h = ui.canvas.clientHeight;
  if (!w || !h) return;
  renderer?.setSize(w, h, false);
  edges?.resize();
  const aspect = w / h, half = state.half;
  Object.assign(camera, aspect >= 1
    ? { left: -half * aspect, right: half * aspect, top: half, bottom: -half }
    : { left: -half, right: half, top: half / aspect, bottom: -half / aspect });
  camera.updateProjectionMatrix();
  render();
}

// Look at the whole model (what is shown of it) from one of LOOKS, or another {dir, up};
// without one, keep the current direction and roll. Turning the view with ink on it asks
// first (mayTurn).
function frame(look) {
  if (!state.model || (look && turns(look) && !mayTurn())) return;
  const box = new THREE.Box3();
  state.model.updateMatrixWorld(true);
  state.model.traverseVisible((o) => {
    if (!o.isMesh || !o.layers.isEnabled(0) || o.userData.slice || !o.geometry.attributes.position) return;
    o.geometry.computeBoundingBox(); // its own, without its children: a part holds its slice planes' meshes
    box.union(o.geometry.boundingBox.clone().applyMatrix4(o.matrixWorld));
  });
  if (box.isEmpty()) box.setFromObject(state.model);
  const sphere = box.getBoundingSphere(new THREE.Sphere());
  if (!(sphere.radius > 0)) return;
  const dir = look ? toScene(look.dir).normalize() : camera.position.clone().sub(controls.target).normalize();
  controls.target.copy(sphere.center);
  camera.position.copy(sphere.center).addScaledVector(dir, sphere.radius * 4);
  if (look) { // upright again; the controls turn the camera without regard to its up
    camera.up.copy(toScene(look.up).normalize());
    camera.lookAt(sphere.center);
  }
  camera.near = sphere.radius * 0.01;
  camera.far = sphere.radius * 10;
  camera.zoom = 1;
  state.half = sphere.radius * 1.08;
  resize();
}

// Turn the view a quarter about the line of sight: clockwise on screen for 1, the other way
// for -1. From the left, say, what was up then points right. With ink on it, asks first.
function roll(quarters) {
  if (!state.model || controls.upright || !mayTurn()) return; // upright: z stays up
  const { up, back } = viewAxes();
  camera.up.copy(up.applyAxisAngle(back, quarters * Math.PI / 2)); // the camera the other way round
  camera.lookAt(controls.target);
  render();
}

// Z up: the view turns as on a turntable, CAD's z staying up on screen, and stands upright
// at once if it wasn't (which, with ink on it, asks first). Off: the trackball again.
function setUpright(on) {
  if (on && state.model) {
    const { up } = viewAxes(), eye = camera.position.clone().sub(controls.target).normalize();
    const tilted = Math.hypot(eye.x, eye.z) > 1e-6 && up.angleTo(new THREE.Vector3(0, 1, 0).projectOnPlane(eye)) > 1e-4;
    if (tilted && !mayTurn()) return;
    controls.standUp();
  }
  controls.upright = on;
  ui.upright.setAttribute('aria-pressed', String(on));
  ui.axes.classList.toggle('upright', on);
  render();
}

// Each CAD face is a mesh of its own in the file. They are drawn merged instead, one mesh
// per part and colour, which takes far fewer draw calls: a part is the nearest object the
// tree can hide (a named node), and the tree hides whole parts. Each face's edges
// (edges.js) are worked out before. Gives the parts, [{part, meshes}].
function prepare(gltf) {
  const root = gltf.scene, json = gltf.parser.json.nodes ?? [];
  const named = (o) => !!json[gltf.parser.associations.get(o)?.nodes]?.name;
  root.updateMatrixWorld(true);
  const parts = new Map();
  root.traverse((o) => {
    if (!o.isMesh) return;
    let part = o;
    while (part !== root && !named(part)) part = part.parent;
    parts.set(part, [...(parts.get(part) ?? []), o]);
  });
  const prepared = [];
  for (const [part, meshes] of parts) {
    const drawn = [];
    const toPart = part.matrixWorld.clone().invert();
    const faces = meshes.map((mesh) => ({
      geometry: mesh.geometry.clone().applyMatrix4(toPart.clone().multiply(mesh.matrixWorld)), material: mesh.material,
    }));
    // What the part draws itself, apart from the parts inside it: the tree hides it on its own.
    const own = new THREE.Group();
    part.add(own);
    part.userData.own = own;
    edges?.add(own, faces, EDGE_ANGLE);
    const materials = [...new Set(faces.map((f) => f.material))];
    for (const material of materials) {
      // CAD colours, not metal: the glTF default would be fully metallic.
      Object.assign(material, { metalness: 0, roughness: 0.7, side: THREE.DoubleSide,
                                polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1 });
      material.userData.base = { transparent: material.transparent, opacity: material.opacity,
                                 depthWrite: material.depthWrite }; // as in the file, for the transparent view
      const geometries = faces.filter((f) => f.material === material).map((f) => f.geometry);
      const merged = mergeGeometries(geometries); // null if they don't fit together: then one by one
      for (const geometry of merged ? [merged] : geometries) {
        const mesh = new THREE.Mesh(geometry, material);
        own.add(mesh);
        drawn.push(mesh);
      }
    }
    own.userData.materials = materials;
    own.userData.meshes = drawn;
    for (const mesh of meshes) {
      mesh.geometry.dispose();
      if (mesh === part) mesh.geometry = new THREE.BufferGeometry(); // the tree holds on to it
      else mesh.removeFromParent();
    }
    prepared.push({ part: own, meshes: drawn });
  }
  return prepared;
}

// The tree of the model's named glTF nodes (SPEC-v0.md §2.8). Faces and unnamed nodes don't
// count; a single top node (the assembly itself) is left out, so its parts are the top level.
function buildTree(gltf) {
  const json = gltf.parser.json.nodes ?? [];
  const nodeOf = (o) => json[gltf.parser.associations.get(o)?.nodes];
  // A node hidden in the file starts hidden with everything inside it. A part drawn in one
  // colour, with no parts inside it, shows that colour.
  const under = (obj, above, hiddenAbove) => obj.children.flatMap((child) => {
    const def = nodeOf(child);
    if (!def?.name) return under(child, above, hiddenAbove);
    const key = above ? `${above} / ${def.name}` : def.name;
    const hidden = hiddenAbove || !!def.extras?.tracepaper?.hidden, own = child.userData.own;
    const children = under(child, key, hidden);
    const colors = new Set(own?.userData.materials.map((m) => `#${m.color.getHexString()}`));
    const color = !children.length && colors.size === 1 ? [...colors][0] : null;
    return [{ key, name: def.name, hidden, own: !!own, color, obj: child, children }];
  });
  const top = under(gltf.scene, '', false);
  if (top.length !== 1 || !top[0].children.length) return top;
  const rekey = (n, above) => {
    const key = above ? `${above} / ${n.name}` : n.name;
    return { ...n, key, children: n.children.map((c) => rekey(c, key)) };
  };
  return top[0].children.map((c) => rekey(c, ''));
}

// Hide what the file or this window's person hid: each part's own drawing, so that the parts
// inside a hidden one can still show (tree.js).
function applyTree() {
  for (const node of flatten(state.tree)) {
    if (state.choices.has(node.key)) node.hidden = state.choices.get(node.key);
    node.obj.visible = true;
    if (node.obj.userData.own) node.obj.userData.own.visible = !node.hidden;
  }
  renderPanel();
}

// The node the pointer is on in the tree lights up, with everything inside it, also when it
// is hidden or behind other parts: its faces again in one colour, drawn over everything.
const LIT = new THREE.MeshBasicMaterial({ color: 0xea580c, transparent: true, opacity: 0.5,
                                          depthTest: false, depthWrite: false });
const lit = new THREE.Group();
scene.add(lit);

function lightUp(node) {
  lit.clear();
  for (const n of node ? flatten([node]) : []) {
    for (const mesh of n.obj?.userData.own?.userData.meshes ?? []) {
      mesh.updateWorldMatrix(true, false);
      const copy = new THREE.Mesh(mesh.geometry, LIT);
      copy.matrixAutoUpdate = false;
      copy.matrix.copy(mesh.matrixWorld);
      copy.renderOrder = 10;
      lit.add(copy);
    }
  }
  render();
}

// The tree: the model's nodes and, for a slicer project with G-code beside it, that; for
// machine code, what the page makes of it.
function shownTree() {
  return [...state.tree, ...gcode.nodes, ...cnc.nodes];
}

function renderPanel() {
  renderTree(ui.tree, shownTree(), {
    expanded: state.expanded,
    onHover: lightUp,
    all: $('tpv-tree-eye'),
    onChange: (changes) => {
      for (const [node, hidden] of changes) {
        for (const n of flatten([node])) {
          if (n.set) showLinesOf(n, !hidden); // a kind of line of the G-code
          else if (n.toggle) n.toggle(!hidden); // what the page made of machine code
          else if (n.obj) {
            n.hidden = hidden;
            state.choices.set(n.key, hidden);
          }
        }
      }
      applyGcode();
      applyTree();
      render();
    },
  });
}

// ---- Slice planes along CAD's axes (slices.js), set with the slice cube

// A section only, through one plane, is seen straight on, as a 2D section would be.
const FACING = { x: LOOKS.right, y: LOOKS.front, z: LOOKS.top };
function faceSection() {
  const on = slices.planes.filter((p) => p.on);
  if (slices.sectionOnly && on.length === 1 && ink.empty) frame(FACING[on[0].axis]); // ink: stay
  else render();
}

// A plane was moved or switched: a plane just switched on is faced in a section only.
function sliceChanged(p, wasOn) {
  slices.update();
  p.ui.row.hidden = !p.on;
  if (document.activeElement !== p.ui.number) p.ui.number.value = p.at.toFixed(1);
  if (p.on && !wasOn) faceSection();
  else render();
}
function moveSlice(p, at) {
  const wasOn = p.on;
  Object.assign(p, { at, on: true });
  sliceChanged(p, wasOn);
}

// Above the slice cube, for each plane that is on: where it is, to type, and which side it
// cuts away. Under it, the options.
function buildSliceControls() {
  const rows = slices.planes.map((p) => {
    const row = document.createElement('div'), name = p.axis.toUpperCase();
    row.className = 'tpv-slice';
    row.dataset.axis = p.axis;
    row.hidden = true;
    row.style.setProperty('--axis', AXIS_COLORS[p.axis]);
    row.innerHTML = `<span>${name}</span><input type="number" step="any">`
      + '<button class="tpv-flip" aria-pressed="false" title="Cut away the other side">⇄</button>';
    const number = row.querySelector('input'), flip = row.querySelector('button');
    number.setAttribute('aria-label', `Where to slice along ${name}, in mm`);
    number.title = 'Where the plane is, in mm: type a position';
    number.addEventListener('change', () => {
      const at = number.value.trim() === '' ? NaN : Number(number.value);
      if (!Number.isFinite(at)) { number.value = p.at.toFixed(1); return; }
      moveSlice(p, at);
    });
    flip.addEventListener('click', () => { p.flip = !p.flip; flip.setAttribute('aria-pressed', String(p.flip)); sliceChanged(p, p.on); });
    p.ui = { row, number };
    return row;
  });
  const option = (name, set) => {
    const button = document.querySelector(`[data-option="${name}"]`);
    button.addEventListener('click', () => {
      const on = button.getAttribute('aria-pressed') !== 'true';
      button.setAttribute('aria-pressed', String(on));
      set(on);
    });
  };
  option('corner', (cut) => {
    slices.corner = cut;
    slices.update();
    render();
  });
  option('section', (only) => {
    slices.sectionOnly = only;
    slices.update();
    if (only) faceSection();
    else render();
  });
  ui.slices.replaceChildren(...rows);
}

// The slice cube spans the model along CAD's axes. A plane starts in the middle, and keeps its
// place when the model is rewritten, if that is still in it.
function setSliceRanges(box) {
  const span = { x: [box.min.x, box.max.x], y: [-box.max.z, -box.min.z], z: [box.min.y, box.max.y] };
  for (const p of slices.planes) {
    const [lo, hi] = span[p.axis];
    Object.assign(p, { lo, hi });
    if (!state.sliced || !(p.at >= lo && p.at <= hi)) p.at = (lo + hi) / 2;
    p.ui.number.value = p.at.toFixed(1);
  }
  state.sliced = true;
  slices.update();
}

// The CAD edges on or off, in this window.
// The transparent view, as in the OCP viewer: every face see-through, so that what is inside
// or behind shows, with its edges.
const SEE_THROUGH = 0.5; // of each face's opacity in the file

function setTransparent(on) {
  state.transparent = on;
  const materials = new Set();
  state.model?.traverse((o) => o.userData.materials?.forEach((m) => materials.add(m)));
  for (const m of materials) {
    const base = m.userData.base;
    Object.assign(m, on ? { transparent: true, opacity: base.opacity * SEE_THROUGH, depthWrite: false } : base);
    m.needsUpdate = true;
  }
  ui.transparent.setAttribute('aria-pressed', String(on));
  render();
}

// Ink is drawn on the plane the orthographic view looks at, so sketching is done in it: the
// perspective view is off while the mouse draws, there is ink, or the tablet's pen draws here.
function sketching() { return state.drawing || state.erasing || !ink.empty || state.penHere; }

function setPerspective(on) {
  state.perspective = on;
  ui.perspective.setAttribute('aria-pressed', String(on));
  updateStatus();
  render();
}

function showEdges(shown) {
  edges?.show(shown);
  ui.edges.setAttribute('aria-pressed', String(shown));
  render();
}

function dispose(root) {
  root.traverse((o) => {
    o.geometry?.dispose();
    if (o.material && !edges?.shared(o.material)) [o.material].flat().forEach((m) => m.dispose());
  });
}

// ---- A slicer project's G-code (SPEC.md §2.9): beside the project, one file for each plate
// the build sliced on trial. It is in the tree as "G-code", hidden at first, with its kinds
// of line inside (under each plate, if several have any): shown, each is a bead swept along
// every line (toolpath.js), up to a layer and a line in it, which the panel sets.
const gcode = {
  sets: [], // for each plate with G-code: { plate, about, parsed, path, layer, line, nodes }; path once it is shown
  nodes: [], // the tree's "G-code" node, if there is any
  shown: new Set(), // the keys of the kinds of line this window's person showed; kept when the project reloads
  active: null, // the set the panel is for: the first with something shown
  panel: null,
};

const layerSize = (set, k) => (set.parsed.layers[k + 1]?.first ?? set.parsed.count) - set.parsed.layers[k].first;

async function loadGcode() {
  if (!/\.3mf$/i.test(viewName)) return;
  let plates = [];
  try {
    plates = (await (await fetchOk(`/api/gcode/${encodeURIComponent(viewName)}`)).json()).plates ?? [];
  } catch { /* none, then */ }
  const sets = [];
  for (const about of plates) {
    try {
      const r = await fetchOk(`/api/gcode/${encodeURIComponent(viewName)}?plate=${about.plate}`);
      const parsed = parseGcode(await r.text(), about.origin);
      if (!parsed.count) continue; // lays down nothing
      const was = gcode.sets.find((s) => s.plate === about.plate), last = parsed.layers.length - 1;
      const set = { plate: about.plate, about, parsed, path: null, layer: last, line: 0, nodes: [] };
      if (was && was.layer <= last) set.layer = was.layer; // stay at the layer shown, if it still has it
      set.line = was && was.layer === set.layer ? Math.min(was.line, layerSize(set, set.layer)) : layerSize(set, set.layer);
      sets.push(set);
    } catch (err) {
      toast(`Could not read plate ${about.plate}'s G-code: ${err.message}`);
    }
  }
  for (const old of gcode.sets) {
    if (!old.path) continue;
    scene.remove(old.path.group);
    old.path.dispose();
  }
  gcode.sets = sets;
  const several = sets.length > 1;
  for (const set of sets) {
    const above = several ? `G-code / Plate ${set.plate}` : 'G-code';
    // Shown from the start, all of it; after that, what the person left on.
    if (!gcode.loaded) set.parsed.types.forEach((t) => gcode.shown.add(`${above} / ${t.name}`));
    set.nodes = set.parsed.types.map((t, type) => ({
      key: `${above} / ${t.name}`, name: t.name, note: `${fmt(t.filament / 1000, 2)} m`, type, set,
      hidden: !gcode.shown.has(`${above} / ${t.name}`), own: true, color: colorOf(t.name), children: [],
    }));
  }
  const group = (key, name, children) => ({ key, name, hidden: false, own: false, color: null, children });
  gcode.nodes = !sets.length ? [] : [group('G-code', 'G-code', several
    ? sets.map((set) => group(`G-code / Plate ${set.plate}`, `Plate ${set.plate}`, set.nodes)) : sets[0].nodes)];
  gcode.panel = null;
  gcode.loaded ||= sets.length > 0;
  applyGcode();
}

// Show the kinds of line the tree shows, each plate's up to its layer and line; a plate's
// beads are made when the first of them shows.
function applyGcode() {
  for (const set of gcode.sets) {
    const any = set.nodes.some((n) => !n.hidden);
    if (any && !set.path) {
      set.path = new Toolpath();
      set.path.set(set.parsed);
      set.path.show(set.parsed.layers[set.layer].first + set.line);
      scene.add(set.path.group);
    }
    if (!set.path) continue;
    set.path.group.visible = any;
    set.nodes.forEach((n) => set.path.hide(n.type, n.hidden));
  }
  const showing = gcode.sets.filter((set) => set.path?.group.visible);
  const active = showing.includes(gcode.active) ? gcode.active : showing[0] ?? null;
  if (active !== gcode.active || !gcode.panel) {
    gcode.active = active;
    buildGcodePanel();
  }
  ui.gcode.hidden = ui.gcodeHead.hidden = !active;
}

// Show the tree's node of a kind of line, or hide it.
function showLinesOf(node, shown) {
  node.hidden = !shown;
  if (shown) gcode.shown.add(node.key);
  else gcode.shown.delete(node.key);
}

// Show the panel's plate up to its layer k (from 0) and that layer's piece n; without n, all of it.
function showLines(k = gcode.active.layer, n = null) {
  const set = gcode.active;
  if (!set) return;
  set.layer = Math.max(0, Math.min(k, set.parsed.layers.length - 1));
  set.line = n === null ? layerSize(set, set.layer) : Math.max(0, Math.min(n, layerSize(set, set.layer)));
  set.path.show(set.parsed.layers[set.layer].first + set.line);
  gcode.panel?.update();
  render();
}

// What a saved sketch says of the G-code it was drawn over: each plate's that showed.
function describeGcode() {
  const said = gcode.sets.filter((set) => set.path?.group.visible).map((set) => {
    const { parsed, layer, line } = set, size = layerSize(set, layer), kinds = set.nodes.filter((n) => !n.hidden);
    return [`plate ${set.plate}`, `layer ${layer + 1} of ${parsed.layers.length} (z ${fmt(parsed.layers[layer].z, 3)} mm)`,
      line < size ? `up to line ${line} of its ${size}` : null,
      kinds.length < set.nodes.length ? `only ${kinds.map((n) => n.name).join(', ')}` : null].filter(Boolean).join(', ');
  });
  return said.length ? said.join('; ') : null;
}

const GCODE_AROUND = 3; // the file's lines shown before and after the one being printed

function buildGcodePanel() {
  const set = gcode.active;
  ui.gcode.replaceChildren();
  gcode.panel = { update() {} };
  if (!set) return;
  const { parsed, about } = set;
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };
  const slider = (name, title) => {
    const box = el('div', 'tpv-frame-axis'), head = el('div', 'tpv-frame-head');
    const value = el('span', 'tpv-frame-value'), range = Object.assign(el('input'), { type: 'range', step: 1, title });
    head.append(el('span', 'tpv-frame-name', name), value);
    box.append(head, range);
    return { box, value, range };
  };
  const showing = gcode.sets.filter((s) => s.path?.group.visible);
  if (showing.length > 1) {
    const row = el('label', 'tpv-frame-against', 'Plate'), select = el('select');
    for (const s of showing) select.append(Object.assign(el('option', null, String(s.plate)), { value: s.plate }));
    select.value = set.plate;
    select.addEventListener('change', () => {
      gcode.active = gcode.sets.find((s) => s.plate === +select.value);
      buildGcodePanel();
    });
    row.append(select);
    ui.gcode.append(row);
  }
  const layers = slider('Layer', 'Show the print up to this layer (↑ ↓)');
  const lines = slider('Line', 'Show this layer up to this line (← →)');
  layers.range.id = 'tpv-gcode-layer';
  lines.range.id = 'tpv-gcode-line';
  Object.assign(layers.range, { min: 1, max: parsed.layers.length });
  layers.range.addEventListener('input', () => showLines(+layers.range.value - 1));
  lines.range.addEventListener('input', () => showLines(set.layer, +lines.range.value));
  const source = el('pre', 'tpv-gcode-lines');
  source.id = 'tpv-gcode-source';
  const figures = [parsed.about.time ? `Print time ${parsed.about.time}` : null,
    `${fmt(parsed.about.filament / 1000, 2)} m of filament${parsed.about.grams ? `, ${fmt(parsed.about.grams, 1)} g` : ''}`];
  const sliced = new Date(about.sliced).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
  const note = el('p', `tpv-gcode-note${about.stale ? ' stale' : ''}`, about.stale
    ? `Sliced by the build on ${sliced}, before the project last changed: it prints differently now.`
    : `Sliced by the build on ${sliced}. Settings changed in the slicer since then print differently.`);
  ui.gcode.append(layers.box, lines.box, source, el('p', 'tpv-gcode-note', figures.filter(Boolean).join(' · ')), note);
  gcode.panel = {
    update() {
      const { layer, line } = set, size = layerSize(set, layer);
      layers.range.value = layer + 1;
      layers.value.textContent = `${layer + 1} / ${parsed.layers.length} · z ${fmt(parsed.layers[layer].z, 3)} mm`;
      Object.assign(lines.range, { min: 0, max: size });
      lines.range.value = line;
      lines.value.textContent = `${line} / ${size}`;
      // The file around the piece printed last.
      const piece = parsed.layers[layer].first + line - 1;
      source.replaceChildren();
      if (piece < 0) return;
      const at = parsed.line[piece];
      for (let n = Math.max(0, at - GCODE_AROUND); n <= Math.min(parsed.lines.length - 1, at + GCODE_AROUND); n++) {
        const row = el('span', n === at ? 'now' : '', `${parsed.lines[n].trimEnd()}\n`);
        row.dataset.n = n + 1;
        source.append(row);
      }
    },
  };
  gcode.panel.update();
}

// The arrow keys while G-code shows: a layer down or up, a line back or on.
function gcodeKey(e) {
  const set = gcode.active;
  const step = { ArrowUp: [1, null], ArrowDown: [-1, null], ArrowRight: [0, 1], ArrowLeft: [0, -1] }[e.key];
  if (!set || !step) return false;
  e.preventDefault();
  if (step[1] === null) showLines(set.layer + step[0]);
  else showLines(set.layer, set.line + step[1] * (e.shiftKey ? 10 : 1));
  return true;
}

// ---- Machine code for a CNC machine (SPEC.md §2.14): the file's model is its stock, uncut and
// hidden at first. The page reads the code, cuts the stock with it (cncview.js) and puts in
// the tree what that gives: the stock as cut, the tool's path by tool, and the tool.
const cnc = {
  view: null, nodes: [], panel: null,
  hidden: new Set(), // the keys of what this window's person hid; kept when the code reloads
};

async function loadCnc() {
  if (!/\.cnc$/i.test(viewName)) return;
  const { code, meta } = await (await fetchOk(`/api/cnc/${encodeURIComponent(viewName)}`)).json();
  const was = cnc.view, all = !was || was.shown >= was.moves.lines.length;
  const view = new CncView(code, meta);
  if (!all) view.show(Math.min(was.shown, view.moves.lines.length)); // stay at the line shown
  if (was) {
    scene.remove(was.group);
    was.dispose();
  }
  cnc.view = view;
  scene.add(view.group);
  const node = (key, name, object, color = null, children = []) => {
    const n = { key, name, hidden: cnc.hidden.has(key), own: !!object, color, children,
      toggle(shown) {
        n.hidden = !shown;
        if (shown) cnc.hidden.delete(key); else cnc.hidden.add(key);
        if (object) object.visible = shown;
      } };
    if (object) object.visible = !n.hidden;
    return n;
  };
  cnc.nodes = [
    node('Cut stock', 'Cut stock', view.block, '#d6b98c'),
    node('Path', 'Path', null, null, view.paths.map((p) => node(`Path / ${p.name}`, p.name, p.object, p.color))),
    node('Tool', 'Tool', view.tool),
  ];
  if (!was) state.expanded.add('Path');
  buildCncPanel();
}

// Carry out the code's first n lines.
function showCode(n) {
  if (!cnc.view) return;
  cnc.view.show(n);
  cnc.panel?.update();
  render();
}

// What a saved sketch says of the code it was drawn over, if not all of it was carried out.
function describeCnc() {
  const view = cnc.view;
  return view && view.shown < view.moves.lines.length ? `up to line ${view.shown} of ${view.moves.lines.length}` : null;
}

function buildCncPanel() {
  const view = cnc.view, total = view.moves.lines.length;
  const el = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  };
  const box = el('div', 'tpv-frame-axis'), head = el('div', 'tpv-frame-head'), value = el('span', 'tpv-frame-value');
  const range = Object.assign(el('input'), { type: 'range', step: 1, min: 0, max: total, id: 'tpv-cnc-line',
    title: 'Carry the code out up to this line (← →)' });
  head.append(el('span', 'tpv-frame-name', 'Line'), value);
  box.append(head, range);
  range.addEventListener('input', () => showCode(+range.value));
  const source = el('pre', 'tpv-gcode-lines'), tool = el('p', 'tpv-gcode-note'), warnings = el('div', 'tpv-cnc-warnings');
  source.id = 'tpv-cnc-source';
  tool.id = 'tpv-cnc-tool';
  warnings.id = 'tpv-cnc-warnings';
  ui.cnc.replaceChildren(box, source, tool, warnings);
  ui.cnc.hidden = ui.cncHead.hidden = false;
  cnc.panel = {
    update() {
      range.value = view.shown;
      value.textContent = `${view.shown} / ${total}`;
      source.replaceChildren();
      const at = Math.min(Math.max(view.shown - 1, 0), total - 1);
      for (let n = Math.max(0, at - GCODE_AROUND); view.shown && n <= Math.min(total - 1, at + GCODE_AROUND); n++) {
        const row = el('span', n === at ? 'now' : '', `${view.moves.lines[n].trimEnd()}\n`);
        row.dataset.n = n + 1;
        source.append(row);
      }
      const number = view.toolNow;
      tool.textContent = number === null ? '' : toolName(number, view.meta.tools[number]);
      warnings.replaceChildren(...view.warnings().map((text) => el('p', 'tpv-gcode-note stale', text)));
    },
  };
  cnc.panel.update();
}

// The arrow keys in machine code: a line back or on, with Shift ten.
function cncKey(e) {
  const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
  if (!cnc.view || !step) return false;
  e.preventDefault();
  showCode(cnc.view.shown + step * (e.shiftKey ? 10 : 1));
  return true;
}

// ---- A scene's frames (SPEC.md §2.10): each one's model, fetched once for each version of
// the scene, all of them after the first, so that stepping through them is quick.

const frames = new FramePanel({ container: ui.frames, onFrame: () => showFrame() });
const frameData = { for: null, buffers: new Map(), wanted: false, busy: false };

function frameBuffer(k) {
  if (!frameData.buffers.has(k)) {
    const data = fetchOk(`/api/file/${encodeURIComponent(viewName)}?frame=${k}`).then((r) => r.arrayBuffer());
    frameData.buffers.set(k, data);
    data.catch(() => frameData.buffers.delete(k));
  }
  return frameData.buffers.get(k);
}

async function loadFrames(mtime) {
  if (frameData.for === mtime) return;
  Object.assign(frameData, { for: mtime, buffers: new Map() });
  let info = {};
  if (isScene) {
    try { info = await (await fetchOk(`/api/frames/${encodeURIComponent(viewName)}`)).json(); } catch (err) { toast(err.message, true); }
  }
  frames.set(info);
  ui.framesHead.hidden = !frames.on;
  if (!frames.on) return;
  (async () => {
    for (let k = 0; k < info.frames.length && frameData.for === mtime; k++) {
      try { await frameBuffer(k); } catch { /* fetched again when shown */ }
    }
  })();
}

async function showFrame() {
  if (frameData.busy) { frameData.wanted = true; return; }
  frameData.busy = true;
  try {
    do {
      frameData.wanted = false;
      if (frames.index >= 0) await load(state.mtime, { quiet: true });
    } while (frameData.wanted);
  } catch (err) {
    setStatus(`Could not load ${viewName}: ${err.message}`, true);
  } finally {
    frameData.busy = false;
  }
}

// ---- A scene's sliders (SPEC.md §2.13): its parts moved here, live, by formulas of them.
// The model comes at rest; each node moved is placed by its own moves, in CAD coordinates,
// under the root that turns them into the scene's y up: a node inside a moved one moves
// with it, as three.js places children.

const sliders = new SliderPanel({ container: ui.motion, head: ui.motionHead, scene: viewName, onPose: () => applyPose() });
const motionData = { for: null };

async function loadMotion(mtime) {
  if (!isScene || motionData.for === mtime) return;
  motionData.for = mtime;
  let info = {};
  try { info = await (await fetchOk(`/api/motion/${encodeURIComponent(viewName)}`)).json(); } catch (err) { toast(err.message, true); }
  sliders.set(info);
}

// The parts that follow a path (bend.js): their triangles and edges cut across all along,
// once, and their points kept as they rest, to be placed anew at every pose. The slice
// planes' meshes share the geometry, and go along.
function prepareBends() {
  state.bends = [];
  if (!sliders.on) return;
  for (const node of flatten(state.tree)) {
    const own = node.obj.userData.own, follow = own && sliders.motion.following(node.key);
    if (!follow) continue;
    const { path } = follow;
    for (const geometry of new Set(own.children.filter((o) => o.isMesh && !o.userData.slice).map((o) => o.geometry))) {
      const rest = {};
      if (geometry.attributes.start) { // the edges: segments
        const a = geometry.attributes.start.array, b = geometry.attributes.end.array, segments = [];
        for (let i = 0; i < a.length; i += 3) segments.push(a[i], a[i + 1], a[i + 2], b[i], b[i + 1], b[i + 2]);
        const cut = splitSegments(segments, path, path.cuts(segments)), n = cut.length / 6;
        rest.start = new Float32Array(3 * n);
        rest.end = new Float32Array(3 * n);
        for (let i = 0; i < n; i++) {
          rest.start.set(cut.slice(6 * i, 6 * i + 3), 3 * i);
          rest.end.set(cut.slice(6 * i + 3, 6 * i + 6), 3 * i);
        }
        geometry.instanceCount = n;
      } else if (geometry.attributes.position) {
        const positions = geometry.attributes.position.array, count = positions.length / 3;
        const { indices, made } = split(positions, geometry.index?.array ?? [...Array(count).keys()], path, path.cuts(positions));
        for (const [name, attribute] of Object.entries(geometry.attributes)) {
          const values = withMade(attribute.array, attribute.itemSize, made, Float32Array);
          if (name === 'position' || name === 'normal') rest[name] = values;
          else geometry.setAttribute(name, new THREE.BufferAttribute(values, attribute.itemSize));
        }
        geometry.setIndex(indices);
      }
      for (const [name, values] of Object.entries(rest)) {
        const Kind = name === 'start' || name === 'end' ? THREE.InstancedBufferAttribute : THREE.BufferAttribute;
        geometry.setAttribute(name, new Kind(values.slice(), 3));
      }
      state.bends.push({ geometry, rest, move: follow.move, path });
    }
    for (const o of own.children) o.frustumCulled = false; // its shape changes
  }
}

function applyBends() {
  const along = sliders.on ? sliders.motion.along(sliders.values) : new Map();
  for (const { geometry, rest, move, path } of state.bends ?? []) {
    const by = along.get(move) ?? null;
    for (const [name, values] of Object.entries(rest)) {
      if (name === 'normal') continue;
      const attribute = geometry.attributes[name], normals = name === 'position' ? rest.normal : null;
      if (by === null) { // no value there: as it rests
        attribute.array.set(values);
        if (normals) geometry.attributes.normal.array.set(normals);
      } else path.placeAll(values, by, attribute.array, normals, normals && geometry.attributes.normal.array);
      attribute.needsUpdate = true;
      if (normals) geometry.attributes.normal.needsUpdate = true;
    }
    geometry.boundingBox = geometry.boundingSphere = null;
  }
}

function applyPose() {
  if (!isScene || !state.model) return;
  applyBends();
  const own = sliders.on ? sliders.motion.own(sliders.values) : new Map();
  for (const node of flatten(state.tree)) {
    const m = own.get(node.key);
    node.obj.matrixAutoUpdate = false;
    if (m) node.obj.matrix.set(...m);
    else node.obj.matrix.identity();
    node.obj.matrixWorldNeedsUpdate = true;
  }
  render();
}

// quiet: another frame, which says nothing.
async function load(mtime, { quiet = false } = {}) {
  await loadFrames(mtime);
  let data;
  if (frames.on) data = await frameBuffer(Math.max(0, frames.index));
  else {
    const r = await fetch(`/api/file/${encodeURIComponent(viewName)}`, { cache: 'no-store' });
    if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
    data = await r.arrayBuffer();
  }
  const gltf = await new GLTFLoader().parseAsync(data.slice(0), '');
  const parts = prepare(gltf);
  const box = new THREE.Box3();
  gltf.scene.updateMatrixWorld(true);
  for (const { meshes } of parts) meshes.forEach((m) => box.expandByObject(m));
  slices.setModel(parts, edges?.materials ?? [], box);
  setSliceRanges(box);
  state.radius = box.getBoundingSphere(new THREE.Sphere()).radius;
  const first = !state.model;
  if (state.model) {
    lit.clear(); // of the model that goes
    scene.remove(state.model);
    dispose(state.model);
  }
  state.model = gltf.scene;
  scene.add(state.model);
  state.tree = buildTree(gltf);
  if (first && /\.3mf$/i.test(viewName)) state.expanded.add('Pieces'); // a slicer project's pieces: listed from the start
  applyTree();
  await loadMotion(mtime);
  prepareBends();
  applyPose();
  setTransparent(state.transparent);
  await loadGcode();
  await loadCnc();
  renderPanel();
  state.mtime = mtime;
  state.loads += 1;
  ui.empty.hidden = true;
  if (first) frame(LOOKS.iso);
  else render();
  if (!quiet) setStatus(`Updated ${new Date().toLocaleTimeString()}`);
  if (first) resolveReady();
}

function setStatus(text, error = false) {
  state.message = { text, error };
  updateStatus();
}

// The toolbar's status (how loading went, else whether the ink is saved), which of its
// buttons work, and what the mouse does.
function updateStatus() {
  const { text, error } = state.message;
  const [shown, cls] = error ? [text, 'dirty'] : state.dirty ? ['Unsaved changes', 'dirty']
    : state.sketchMtime ? [`Saved ${sketchFile}, ready for the AI`, 'pending'] : [text, ''];
  ui.status.textContent = ui.status.title = shown; // the title: for when it is cut short
  ui.status.className = `tpv-status ${cls}`;
  ui.undo.disabled = !state.undo.length;
  ui.clear.disabled = ink.empty;
  ui.axes.classList.toggle('locked', !ink.empty); // turning would wipe the ink: the cube says so
  ui.save.disabled = !state.model;
  ui.perspective.disabled = sketching();
  ui.perspective.title = ui.perspective.disabled ? 'Sketching is done in the orthographic view'
    : 'Draw with perspective, as a camera sees it, instead of orthographic (O)';
  if (!state.picking) ui.hint.textContent = ''; // the line under the view's controls: only what the colour picker is over
}

async function poll() {
  const gen = state.gen;
  try {
    const listing = await listViews();
    renderViewsMenu(ui.view, listing.views, viewName);
    const me = listing.views.find((v) => v.name === viewName);
    if (!me) setStatus(`${viewName} is gone`, true);
    else {
      if (me.mtime !== state.mtime) {
        const first = !state.model;
        try {
          await load(me.mtime);
          if (!first) toast('Model updated');
          else if (me.sketch) await reopenSketch();
        } catch (err) {
          setStatus(`Could not load ${viewName}: ${err.message}`, true); // e.g. half written: tried again
        }
      }
      if (gen === state.gen && !state.saving) followSketch(me.sketch?.mtime ?? null);
    }
  } catch {
    setStatus('Viewer server stopped', true);
  }
  setTimeout(poll, POLL_MS);
}

// ---- Sketching over the view (SPEC.md §3.1)
// The ink is drawn on the plane the camera looks at, in mm with y up, measured from the
// line through the scene's origin along the line of sight. It is in an SVG over the
// canvas whose viewBox follows the camera, so panning and zooming keep it on the model.
// Turning the view would leave it pointing nowhere, so while there is ink the view only
// turns once the person agrees to wipe it.

const sketchFile = `${viewName.split('/').pop()}.sketch.svg`;
const PICTURE_SCALE = 2; // pixels of the saved picture of the view to each of the window's
const NS = { inkscape: 'http://www.inkscape.org/namespaces/inkscape', tp: TP_NS, xlink: 'http://www.w3.org/1999/xlink' };

const ink = new Ink({
  layer: () => ui.inkLayer, ref: () => ui.inkLayer, undo: () => state.undo,
  changed: () => { state.dirty = true; updateStatus(); screenChanged(); },
});
let gesture = null; // a stroke, or erasing, with the mouse or a pen on this computer

// The camera's axes in the scene: right and up on screen, and back towards the viewer.
function viewAxes() {
  const q = camera.quaternion;
  return { right: new THREE.Vector3(1, 0, 0).applyQuaternion(q), up: new THREE.Vector3(0, 1, 0).applyQuaternion(q),
           back: new THREE.Vector3(0, 0, 1).applyQuaternion(q) };
}

// What the view shows of the ink's plane: {x0, y0, x1, y1} in mm, x right and y up.
function viewArea() {
  const { right, up } = viewAxes();
  const x = camera.position.dot(right), y = camera.position.dot(up);
  const w = (camera.right - camera.left) / 2 / camera.zoom, h = (camera.top - camera.bottom) / 2 / camera.zoom;
  return { x0: x - w, y0: y - h, x1: x + w, y1: y + h };
}

function placeInk() {
  const a = viewArea();
  ui.ink.setAttribute('viewBox', `${a.x0} ${-a.y1} ${a.x1 - a.x0} ${a.y1 - a.y0}`);
}

// Pan and zoom so that the view shows area, [x0, y0, x1, y1] on the ink's plane.
function showArea([x0, y0, x1, y1]) {
  const now = viewArea(), { right, up } = viewAxes();
  const shift = right.multiplyScalar((x0 + x1 - now.x0 - now.x1) / 2).addScaledVector(up, (y0 + y1 - now.y0 - now.y1) / 2);
  camera.position.add(shift);
  controls.target.add(shift);
  camera.zoom *= Math.min((now.x1 - now.x0) / (x1 - x0), (now.y1 - now.y0) / (y1 - y0));
  camera.updateProjectionMatrix();
  render();
}

// Whether looking from look would turn the view.
function turns(look) {
  const { up, back } = viewAxes(), dir = toScene(look.dir).normalize();
  const upright = toScene(look.up).projectOnPlane(dir).normalize();
  return dir.dot(back) < 1 - 1e-6 || upright.dot(up) < 1 - 1e-6;
}

// Whether the view may turn now: with ink on it, only once the person agrees to wipe the
// ink. dragging: asked as a drag starts, which the question ends, so the next drag turns.
function mayTurn(dragging = false) {
  if (!ink.empty) {
    const what = state.dirty ? 'wipes your unsaved ink' : `wipes the ink here (${sketchFile} stays for the AI)`;
    if (!confirm(`Turning the view ${what}: it is drawn for this direction.\n\nWipe it and turn?`)) return false;
    wipe();
    if (dragging) return false;
  }
  state.undo = []; // ink brought back now would be on another plane
  updateStatus();
  return true;
}

// The right button: with a draw action going on (a vertex started from, a text being typed) it
// only stops that; else it turns the view, which asks first if there is ink.
controls.mayRotate = () => {
  if (shapes.start || shapes.entry) { shapes.finish(); return false; }
  return mayTurn(true);
};

function wipe() {
  if (state.sketchMtime && !ink.empty) state.sketchWiped = true;
  ui.inkLayer.replaceChildren();
  Object.assign(state, { undo: [], dirty: false });
  updateStatus();
}

function setDrawing(on) {
  if (on && state.perspective) {
    setPerspective(false);
    toast('Sketching is done in the orthographic view');
  }
  setMouse(on ? 'draw' : null);
}

// What the mouse's left button does over the view: 'draw', 'erase', or null to turn it.
// The toolbar's tools, as on a drawing: pen and erase, for the left button, or none
// ('move'), when it does nothing. Choosing the one that is on switches it off.
function setTool(tool) {
  if (tool === toolNow()) tool = 'move';
  shapes.finish(); // what the last tool left half drawn stays
  if (tool === 'pick') state.prevTool = toolNow(); // back to it once a colour is picked
  if (DRAW_TOOLS.includes(tool)) {
    state.drawTool = tool; // which of them draws while state.drawing
    setDrawing(true);
  } else setMouse(['erase', 'pick'].includes(tool) ? tool : null);
}
function toolNow() {
  return state.drawing ? state.drawTool : state.erasing ? 'erase' : state.picking ? 'pick' : 'move';
}
function setMouse(mode) {
  state.drawing = mode === 'draw';
  state.erasing = mode === 'erase';
  state.picking = mode === 'pick';
  const tool = toolNow();
  shapes.show(!exact() ? null : state.drawTool === 'text' ? 'text' : 'graph'); // their nodes, to click and drag
  for (const b of document.querySelectorAll('[data-tool]')) b.setAttribute('aria-pressed', String(b.dataset.tool === tool));
  updateCursor();
  updateStatus();
  screenChanged();
}

// Space held: the left button pans, as on the drawings.
function holdSpace(on) {
  controls.space = on;
  updateCursor();
}

function updateCursor() {
  ui.canvas.style.cursor = controls.space ? 'grab' : state.drawing && state.drawTool === 'text' ? 'text'
    : state.drawing || state.picking ? 'crosshair' : state.erasing ? ERASER_CURSOR : '';
}

// Ink in color; from: the path of the node it was picked from, if it was.
function selectInk(color, from) {
  Object.assign(state, { color, colorFrom: from });
  for (const b of ui.swatches.querySelectorAll('.tpv-swatch')) {
    b.setAttribute('aria-pressed', String(from ? b === ui.picked : b.dataset.color === color && b !== ui.picked));
  }
}
function setColor(i) { selectInk(INK_COLORS[i][1], null); }

// ---- Colour picker: ink in the colour of a part, as on a drawing (SPEC.md §3)

// The part drawn under a point of the window: its node's path and its colour there. Not
// what is hidden, nor what the slice planes cut away.
const raycaster = new THREE.Raycaster();
function partAt(clientX, clientY) {
  if (!state.model) return null;
  const r = ui.canvas.getBoundingClientRect();
  const at = new THREE.Vector2((clientX - r.left) / r.width * 2 - 1, 1 - (clientY - r.top) / r.height * 2);
  raycaster.setFromCamera(at, viewCamera());
  const nodes = new Map(flatten(state.tree).filter((n) => n.obj.userData.own && !n.hidden).map((n) => [n.obj.userData.own, n]));
  const faces = [...nodes.keys()].flatMap((own) => own.children.filter((m) => m.isMesh && own.userData.materials.includes(m.material)));
  for (const hit of raycaster.intersectObjects(faces, false)) {
    const { clippingPlanes: planes, clipIntersection, color } = hit.object.material;
    const away = (p) => p.distanceToPoint(hit.point) < 0;
    if (planes?.length && (clipIntersection ? planes.every(away) : planes.some(away))) continue; // cut away there
    return { from: nodes.get(hit.object.parent).key, color: `#${color.getHexString()}` };
  }
  return null;
}

function pickColor(clientX, clientY) {
  const hit = partAt(clientX, clientY);
  if (!hit) {
    toast('Nothing to pick a colour from here');
    return;
  }
  state.picked = hit;
  picker.show(hit.color, hit.from);
  selectInk(hit.color, hit.from);
  setTool(state.prevTool);
  toast(`Ink: ${hit.color} from ${hit.from}`);
}

// The frame a piece of ink was drawn on.
const tagInk = (el) => { if (frames.label) el.setAttributeNS(TP_NS, 'tp:frame', frames.label); };
const shapes = new Shapes({ ink, stage: ui.canvas, tag: tagInk });
const exact = () => state.drawing && state.drawTool !== 'pen'; // one of the mouse's exact tools is on // the Line, Arrow and Text tools

function beginStroke(clientX, clientY) {
  if (state.perspective) setPerspective(false); // the tablet's pen, which draws whatever the mouse does
  const s = ink.begin(clientX, clientY, state.color, state.colorFrom);
  tagInk(s.path);
  return s;
}

function undo() {
  if (shapes.cancel()) { updateStatus(); return; } // what is half drawn goes first
  const u = state.undo.pop();
  if (u) ink.undoStep(u);
  updateStatus();
}

// The mouse draws while Sketch is on and erases while Erase is; a pen's eraser end erases
// whatever the mouse does. The camera controls take the rest.
function onPointerDown(e) {
  if (!state.model || gesture) return;
  const left = e.button === 0 && !e.shiftKey && !controls.space && e.pointerType !== 'touch';
  if (state.picking && left) {
    pickColor(e.clientX, e.clientY);
    e.preventDefault();
    return;
  }
  if ((e.pointerType === 'pen' && (e.button === 5 || e.buttons & 32)) || (state.erasing && left)) {
    gesture = { type: 'erase', id: e.pointerId, removed: [] };
    ink.eraseAt(e.clientX, e.clientY, gesture.removed);
  } else if (exact() && left) {
    // On a node: it is held, to drag. Elsewhere a click: the graph's next vertex, or where a text starts.
    if (!shapes.press(e.clientX, e.clientY, state.drawTool, state.color, state.colorFrom)) {
      e.preventDefault();
      return;
    }
    gesture = { type: 'node', id: e.pointerId };
  } else if (state.drawing && left) {
    gesture = { type: 'stroke', id: e.pointerId, ...beginStroke(e.clientX, e.clientY) };
  } else {
    if (left && shapes.foldUnder(e.clientX, e.clientY)) e.preventDefault(); // no tool: a click folds a text away or back out
    return;
  }
  try { ui.canvas.setPointerCapture(e.pointerId); } catch { /* not an active pointer */ }
  e.preventDefault();
}

function onPointerMove(e) {
  if (state.picking && !gesture) { // what a click would pick, as a drawing's coordinates line says it
    const hit = partAt(e.clientX, e.clientY);
    ui.hint.textContent = hit ? `${hit.color}  ${hit.from}` : '';
    return;
  }
  // With no tool it marks the vertex or edge whose text a click would fold.
  if (!gesture && (exact() || toolNow() === 'move')) shapes.hover(e.clientX, e.clientY);
  if (gesture?.id !== e.pointerId) return;
  if (gesture.type === 'stroke') ink.extend(gesture, coalesced(e));
  else if (gesture.type === 'node') shapes.dragTo(e.clientX, e.clientY);
  else for (const [x, y] of coalesced(e)) ink.eraseAt(x, y, gesture.removed);
}

function onPointerUp(e) {
  if (gesture?.id !== e.pointerId) return;
  if (gesture.type === 'stroke') ink.commit(gesture);
  else if (gesture.type === 'node') shapes.release();
  else ink.finishErase(gesture.removed);
  gesture = null;
}

// A point of the ink's plane in the scene, for placing the sketch in 3D: the section's
// when the view looks straight at one, else the middle of the view.
function inkPlanePoint(back) {
  const on = slices.planes.filter((p) => p.on);
  const plane = slices.sectionOnly && on.length === 1 ? on[0].plane : null;
  if (plane && Math.abs(plane.normal.dot(back)) > 1 - 1e-6) return plane.normal.clone().multiplyScalar(-plane.constant);
  return controls.target.clone();
}

// What the slice planes leave of the model, in words.
function describeSlices() {
  const on = slices.planes.filter((p) => p.on);
  if (!on.length) return null;
  if (slices.sectionOnly) return `section${on.length > 1 ? 's' : ''} at ${on.map((p) => `${p.axis} = ${fmt(p.at, 2)}`).join(', ')}`;
  if (slices.corner) return `cut away: ${on.map((p) => `${p.axis} ${p.flip ? '<' : '>'} ${fmt(p.at, 2)}`).join(' and ')}`;
  return `kept: ${on.map((p) => `${p.axis} ${p.flip ? '≥' : '≤'} ${fmt(p.at, 2)}`).join(', ')}`;
}

// The direction looked from, in words where it is one of the view cube's.
function lookName(back) {
  const from = fromScene(back), most = Math.max(...from.map(Math.abs));
  const dir = from.map((c) => Math.round(c / most));
  const named = toScene(dir).normalize().dot(back) > 1 - 1e-6;
  return named ? directionName(dir) : `from (${from.map((c) => c.toFixed(2)).join(', ')})`;
}

// The view as a sketch file (SPEC.md §3.1): a picture of it on a layer of its own, the ink
// over it, both in mm on the ink's plane, and where that plane is in the model.
function sketchDocument() {
  const a = viewArea(), { right, back } = viewAxes();
  render(); // the canvas keeps no copy of what it shows, so it is taken right after drawing it
  const picture = Object.assign(document.createElement('canvas'), {
    width: Math.round(ui.canvas.clientWidth * PICTURE_SCALE), height: Math.round(ui.canvas.clientHeight * PICTURE_SCALE),
  });
  picture.getContext('2d').drawImage(ui.canvas, 0, 0, picture.width, picture.height);

  const doc = document.implementation.createDocument(SVG_NS, 'svg', null), svg = doc.documentElement;
  const set = (el, attrs) => {
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined) continue;
      const prefix = k.split(':')[1] ? k.split(':')[0] : null;
      if (prefix) el.setAttributeNS(NS[prefix], k, String(v));
      else el.setAttribute(k, String(v));
    }
    return el;
  };
  const add = (parent, tag, attrs) => parent.appendChild(set(doc.createElementNS(tag.startsWith('tp:') ? TP_NS : SVG_NS, tag), attrs));
  const vector = (v) => fromScene(v).map((c) => fmt(c, 6)).join(' ');
  const w = a.x1 - a.x0, h = a.y1 - a.y0, name = viewName.split('/').pop();
  for (const [prefix, uri] of Object.entries(NS)) svg.setAttributeNS('http://www.w3.org/2000/xmlns/', `xmlns:${prefix}`, uri);
  set(svg, { width: `${fmt(w)}mm`, height: `${fmt(h)}mm`, viewBox: `${fmt(a.x0)} ${fmt(-a.y1)} ${fmt(w)} ${fmt(h)}`,
             'tp:sketch-of': name, 'tp:saved': new Date().toISOString() });
  const { hidden, shown } = hiddenAndShown([...state.tree, ...cnc.nodes]);
  add(add(svg, 'metadata', {}), 'tp:view', {
    title: `${name}, ${lookName(back)}`, kind: 'model view',
    origin: vector(back.clone().multiplyScalar(inkPlanePoint(back).dot(back))), normal: vector(back), xdir: vector(right),
    area: [a.x0, a.y0, a.x1, a.y1].map((v) => fmt(v)).join(' '), hidden: hidden.length ? hidden.join('; ') : null,
    shown: shown.length ? shown.join('; ') : null, slices: describeSlices(), frame: frames.label, pose: sliders.label,
    transparent: state.transparent ? 'true' : null, gcode: describeGcode(), code: describeCnc(),
  });
  const layer = (id, label) => add(svg, 'g', { id, 'inkscape:groupmode': 'layer', 'inkscape:label': label, transform: 'scale(1,-1)' });
  add(layer('tp-view', 'View'), 'image', {
    width: fmt(w), height: fmt(h), preserveAspectRatio: 'none', transform: `translate(${fmt(a.x0)} ${fmt(a.y1)}) scale(1,-1)`,
    'xlink:href': picture.toDataURL('image/png'),
  });
  const sketch = layer('tp-sketch', 'Sketch');
  for (const path of ui.inkLayer.children) sketch.appendChild(doc.importNode(path, true));
  growViewBox(svg, inkBounds(sketch)); // ink drawn and then panned out of view stays
  return `<?xml version="1.0" encoding="UTF-8"?>\n${new XMLSerializer().serializeToString(doc)}\n`;
}

async function save() {
  if (!state.model || state.saving) return;
  shapes.finish(); // a line or a text still being made is part of the sketch
  // A sketch file holds the ink of one direction: saving another's replaces it.
  if (state.sketchMtime && state.sketchWiped && !confirm(`${sketchFile} still waits for the AI, with ink `
      + 'drawn from another direction, which turning the view wiped from here. Saving replaces it with '
      + 'the ink here.\n\nReplace it?')) return;
  if (state.perspective) setPerspective(false); // the picture is of the orthographic view, as its ink
  state.saving = true;
  state.gen++;
  try {
    const r = await fetchOk(`/api/sketch/${encodeURIComponent(viewName)}`, {
      method: 'PUT', headers: { 'Content-Type': 'image/svg+xml', 'X-Tracepaper': '1' }, body: sketchDocument(),
    });
    const { mtime } = await r.json();
    Object.assign(state, { dirty: false, sketchMtime: mtime, sketchWiped: false });
    toast(`Saved ${sketchFile}`);
  } catch (err) {
    toast(`Save failed: ${err.message}`, true);
  } finally {
    state.saving = false;
    state.gen++;
    updateStatus();
  }
}

// The sketch file on disk: once the AI has deleted it, it is handled, and its ink goes.
function followSketch(sketch) {
  if (state.sketchMtime && !sketch) {
    Object.assign(state, { sketchMtime: null, sketchWiped: false });
    if (!state.dirty && !ink.empty) {
      wipe();
      toast('Sketch handled');
    }
  } else if (sketch !== state.sketchMtime && !state.dirty) {
    state.sketchMtime = sketch;
  }
  updateStatus();
}

// An unhandled sketch file's ink, and the view it was drawn on, when the window opens.
async function reopenSketch() {
  let root;
  try {
    root = parseSvg(await (await fetchOk(`/api/sketch/${encodeURIComponent(viewName)}`)).text());
  } catch {
    return;
  }
  const view = root.getElementsByTagNameNS(TP_NS, 'view')[0];
  const numbers = (attr) => (view?.getAttribute(attr) ?? '').trim().split(/[\s,]+/).map(Number);
  const [n, x, area] = ['normal', 'xdir', 'area'].map(numbers);
  if (n.length !== 3 || x.length !== 3 || ![...n, ...x].every(Number.isFinite)) return;
  frame({ dir: n, up: [n[1] * x[2] - n[2] * x[1], n[2] * x[0] - n[0] * x[2], n[0] * x[1] - n[1] * x[0]] });
  if (area.length === 4 && area.every(Number.isFinite) && area[2] > area[0] && area[3] > area[1]) showArea(area);
  ui.inkLayer.append(...(inkLayerOf(root)?.children ?? []));
  updateStatus();
}

// ---- Tablet pen
// The toolbar's button connects the reMarkable (tracepaper/pen.py) and lets it go. Its pen
// draws and erases over the view (ink.js's PenInput). While the person sketches (Sketch is
// on, or there is ink), the tablet's screen shows the view with the ink over it
// (screen.js), sent again shortly after the view changes; otherwise only the frame of where
// the pen draws, so that turning the model doesn't keep the e-ink screen busy. Each picture
// also takes the tablet's own ink of the strokes in it away.

const tablet = new Tablet({
  client: CLIENT, stage: ui.canvas, button: ui.penButton, toast,
  onStatus: (s) => {
    if (s?.state !== 'connected' || !tablet.here) {
      pen.end();
      pen.showCursor(null);
    }
    state.penHere = s?.state === 'connected' && tablet.here;
    if (state.penHere && state.perspective) setPerspective(false); // the tablet shows the view it draws on
    else updateStatus();
    screenChanged();
  },
  onFrame: (f) => pen.frame(f),
});

const pen = new PenInput({
  ink, tablet, stage: ui.canvas, cursor: ui.penCursor,
  ready: () => !!state.model && tablet.here, begin: beginStroke, ended: screenChanged,
});

feed = new ScreenFeed({ tablet, pen, client: CLIENT, picture: renderScreen, busy: () => !!gesture });

function screenChanged() { feed?.changed(); }

// Whether the tablet's screen shows the view: while the person sketches.
function streaming() { return state.drawing || !ink.empty; }

// The picture for the tablet's screen: the view as the window shows it, with the ink, or
// the frame alone while not sketching. The WebGL canvas keeps no copy of what it shows, so
// it is drawn again and taken at once, without asking for another picture.
function renderScreen() {
  const r = ui.canvas.getBoundingClientRect();
  if (!r.width || !r.height || !tablet.status?.pixels) return null;
  if (!streaming()) return renderLayers({ layers: [], stage: r, size: tablet.size, pixels: tablet.status.pixels });
  const sending = feed;
  feed = null;
  try {
    render();
    return renderLayers({ layers: renderer ? [ui.canvas, ui.ink] : [ui.ink], stage: r, size: tablet.size,
                          pixels: tablet.status.pixels });
  } finally {
    feed = sending;
  }
}

// ---- Wiring

ui.fit.addEventListener('click', () => frame(null));
ui.upright.addEventListener('click', () => setUpright(!controls.upright));
// How it starts depends on what the view shows: what lies on a machine's bed has z up.
if (/\.(3mf|cnc)$/i.test(viewName)) setUpright(true);
for (const b of document.querySelectorAll('[data-roll]')) b.addEventListener('click', () => { roll(+b.dataset.roll); b.blur(); });
ui.edges.addEventListener('click', () => showEdges(!edges?.shown));
ui.transparent.addEventListener('click', () => setTransparent(!state.transparent));
ui.perspective.addEventListener('click', () => setPerspective(!state.perspective));
buildSliceControls();
foldable($('tpv-tree-fold'), ui.tree);
INK_COLORS.forEach((_, i) => {
  const b = swatch(i, false); // the number keys look from the standard directions here
  b.addEventListener('click', () => setColor(i));
  ui.swatches.append(b);
});
// The last colour picked from the model, shown once there is one, and the picker itself.
const picker = pickerButtons('the model', false); // no key: the number keys look from the standard directions here
ui.picked = picker.picked;
ui.picked.addEventListener('click', () => { if (state.picked) selectInk(state.picked.color, state.picked.from); });
// More colours, folded away, and the one last taken from them.
const more = moreColors((color) => selectInk(color, null));
ui.swatches.append(more.chosen, more.more);
ui.swatches.append(ui.picked, picker.pipette);
for (const b of document.querySelectorAll('[data-tool]')) b.addEventListener('click', () => setTool(b.dataset.tool));
ui.undo.addEventListener('click', undo);
ui.clear.addEventListener('click', () => ink.clear());
ui.save.addEventListener('click', save);
// Don't leave toolbar buttons focused, or keys would press them.
for (const el of [ui.bar, $('tpv-viewtools')]) el.addEventListener('click', (e) => e.target.closest('button')?.blur());
ui.view.addEventListener('change', () => {
  if (ui.view.value === viewName) return;
  if (state.dirty && !confirm(`Discard the unsaved ink on ${viewName}?`)) {
    ui.view.value = viewName;
    return;
  }
  state.dirty = false;
  location.href = viewUrl(ui.view.value);
});
ui.canvas.addEventListener('pointerdown', onPointerDown);
ui.canvas.addEventListener('pointermove', onPointerMove);
ui.canvas.addEventListener('pointerup', onPointerUp);
ui.canvas.addEventListener('pointercancel', onPointerUp);
// Using this window with the mouse makes it the one the tablet draws in.
window.addEventListener('pointerdown', () => tablet.claim(), true);
ui.canvas.addEventListener('wheel', () => tablet.claim(), { passive: true });
window.addEventListener('keydown', (e) => {
  if (e.target instanceof Element && e.target.closest('select, input, textarea')) return;
  const mod = e.ctrlKey || e.metaKey, key = e.key.toLowerCase();
  if (mod && key === 's') { e.preventDefault(); save(); return; }
  if (mod && key === 'z') { e.preventDefault(); undo(); return; }
  if (mod || e.altKey) return;
  if (frames.key(e) || gcodeKey(e) || cncKey(e)) return;
  const look = { 0: 'iso', 7: 'top', 1: 'front', 3: 'right' }[e.key];
  if (e.key === ' ') {
    e.preventDefault();
    if (!controls.space) holdSpace(true);
  } else if (look) frame(LOOKS[look]);
  else if (key === 'f') frame(null);
  else if (key === 'e') showEdges(!edges?.shown);
  else if (key === 't') setTransparent(!state.transparent);
  else if (key === 'o' && !sketching()) setPerspective(!state.perspective);
  else if (key === 'p') setTool('pen');
  else if (key === 'l') setTool('line');
  else if (key === 'a') setTool('arrow');
  else if (key === 'n') setTool('text');
  else if (key === 'enter') shapes.finish();
  else if (key === 'escape' && shapes.cancel()) updateStatus(); // stops going on from a vertex, keeps the tool
  else if (key === 'i') setTool('pick');
  else if (key === 'x') setTool('erase');
  else if (key === 'escape') setTool('move');
});
window.addEventListener('keyup', (e) => { if (e.key === ' ') holdSpace(false); });
window.addEventListener('blur', () => holdSpace(false)); // its keyup goes elsewhere
window.addEventListener('beforeunload', (e) => { if (state.dirty) e.preventDefault(); });
// The window or the tree panel changes the view's shape, which the tablet's drawing area follows.
new ResizeObserver(() => { resize(); tablet.render(); screenChanged(); }).observe(ui.canvas);
panelDivider(document.querySelector('main'));
document.title = `${viewName} · Tracepaper`;

setColor(0);
updateStatus();
poll();
tablet.connect();

// For debugging from the console and for tests/test_browser.py.
window.tracepaper3d = { THREE, scene, camera, controls, state, ready, frame, roll, LOOKS, toScene, CLIENT, tablet, flatten,
  showEdges, setTransparent, setPerspective, viewCamera, slices, ink, pen, save, undo, setDrawing, viewArea,
  frames, sliders, renderScreen, setMouse, setTool, partAt, gcode, showLines, cnc, showCode, setUpright, viewAxes, lit };
