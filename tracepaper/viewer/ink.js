// The person's ink: strokes drawn with the mouse or a tablet's pen into the Sketch layer
// of an SVG drawn in mm with y up (SPEC.md §3), a sheet's or the one over a 3D view, and
// erased with the pen's other end. Shared by the sheet page (app.js) and the 3D page
// (model.js).
import { TP_NS, fmt, segmentDistance } from './annotations.js';
import * as Pen from './pen.js';
import { NUMBER, SVG_NS } from './sheetdoc.js';

export const INK_COLORS = [['Red', '#e11d48'], ['Blue', '#2563eb'], ['Green', '#16a34a'], ['Black', '#1f2937']];
export const ERASER_PX = 10; // radius of the pen's eraser end, on screen
// The mouse's cursor while it erases: a ring as far as the eraser reaches.
export const ERASER_CURSOR = `url("data:image/svg+xml,${encodeURIComponent(
  `<svg xmlns="http://www.w3.org/2000/svg" width="${2 * ERASER_PX + 2}" height="${2 * ERASER_PX + 2}">`
  + `<circle cx="${ERASER_PX + 1}" cy="${ERASER_PX + 1}" r="${ERASER_PX}" fill="rgba(255,255,255,0.4)" stroke="#444"/></svg>`,
)}") ${ERASER_PX + 1} ${ERASER_PX + 1}, crosshair`;
const INK_WIDTH_PX = 2.2; // stroke width on screen, at any zoom (SPEC-v0.md §2.1)
const MIN_STEP_PX = 0.8; // pointer samples closer than this to the last one are dropped
const HEAD_PX = 16; // an arrow's head, as long on screen at any zoom,
const HEAD_PART = 0.3; // but no more than this part of its arrow
const TEXT_PX = 15; // a text's height on screen, at any zoom
const NODE_PX = 8; // how near the pointer takes hold of a node
// The tools that draw: the pen, by hand, and the exact ones, with the mouse (Shapes below).
export const DRAW_TOOLS = ['pen', 'line', 'arrow', 'text'];

// A toolbar button for ink colour i of INK_COLORS; key: whether key i + 1 picks it.
export function swatch(i, key = true) {
  const [name, color] = INK_COLORS[i];
  const b = document.createElement('button');
  b.className = 'tpv-swatch';
  b.dataset.color = color;
  b.title = key ? `${name} (${i + 1})` : name;
  b.setAttribute('aria-label', `${name} ink`);
  b.style.setProperty('--c', color);
  b.append(document.createElement('span'));
  return b;
}

// More ink colours than the bar has room for, folded away behind a button.
export const MORE_COLORS = [['Orange', '#ea580c'], ['Amber', '#ca8a04'], ['Teal', '#0d9488'], ['Cyan', '#0891b2'],
  ['Violet', '#7c3aed'], ['Pink', '#db2777'], ['Brown', '#92400e'], ['Grey', '#6b7280']];

// The fold of more colours, which goes after the swatches: `chosen`, a swatch of the one last
// taken from it, shown once there is one, and `more`, the button that folds the colours out
// below it. choose(color) is called with a colour taken from either.
export function moreColors(choose) {
  const chosen = document.createElement('button');
  chosen.className = 'tpv-swatch';
  chosen.hidden = true;
  chosen.append(document.createElement('span'));
  chosen.addEventListener('click', () => choose(chosen.dataset.color));
  const more = document.createElement('span');
  more.className = 'tpv-more';
  const button = document.createElement('button');
  button.className = 'tpv-more-button';
  button.title = 'More colours';
  button.setAttribute('aria-label', 'More ink colours');
  button.setAttribute('aria-expanded', 'false');
  button.innerHTML = '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true" fill="none" stroke="currentColor" '
    + 'stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M4 6.5l4 4 4-4"/></svg>';
  const fold = document.createElement('div');
  fold.className = 'tpv-more-fold';
  fold.hidden = true;
  const open = (on) => {
    fold.hidden = !on;
    button.setAttribute('aria-expanded', String(on));
  };
  for (const [name, color] of MORE_COLORS) {
    const b = document.createElement('button');
    b.className = 'tpv-swatch';
    b.dataset.color = color;
    b.title = name;
    b.setAttribute('aria-label', `${name} ink`);
    b.style.setProperty('--c', color);
    b.append(document.createElement('span'));
    b.addEventListener('click', () => {
      chosen.dataset.color = color;
      chosen.style.setProperty('--c', color);
      chosen.title = name;
      chosen.setAttribute('aria-label', `${name} ink`);
      chosen.hidden = false;
      open(false);
      choose(color);
    });
    fold.append(b);
  }
  button.addEventListener('click', () => open(fold.hidden));
  window.addEventListener('pointerdown', (e) => { if (!more.contains(e.target)) open(false); }, true);
  more.append(button, fold);
  return { chosen, more };
}

// The colour picker's two buttons, which go after the swatches: the colour last picked from
// the view (what: "the sheet", "the model"), shown once there is one, and the pipette.
export function pickerButtons(what, key = true) {
  const picked = document.createElement('button');
  picked.className = 'tpv-swatch tpv-picked';
  picked.hidden = true;
  picked.setAttribute('aria-label', 'Picked ink colour');
  picked.append(document.createElement('span'));
  const pipette = document.createElement('button');
  pipette.className = 'tpv-pipette';
  pipette.dataset.tool = 'pick';
  pipette.title = `Pick an ink colour from ${what} (I)`;
  pipette.setAttribute('aria-label', `Pick an ink colour from ${what}`);
  pipette.innerHTML = '<svg viewBox="0 0 16 16" width="15" height="15" aria-hidden="true" fill="none" '
    + 'stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round">'
    + '<path d="M10.2 3.2l1.3-1.3a1.8 1.8 0 0 1 2.6 2.6l-1.3 1.3"/><path d="M8.6 3.6l3.8 3.8"/>'
    + '<path d="M10.5 5.5l-6.6 6.6-.6 2.6 2.6-.6 6.6-6.6"/></svg>';
  // Shows color as the one picked, from where (in words), for its tooltip.
  const show = (color, from) => {
    picked.dataset.color = color;
    picked.style.setProperty('--c', color);
    picked.title = `${color} from ${from || what}${key ? ' (5)' : ''}`;
    picked.hidden = false;
  };
  return { picked, pipette, show };
}

// A point of the window in el's coordinates.
export function toLocal(el, clientX, clientY) {
  const m = el.getScreenCTM();
  if (!m) return null;
  const p = new DOMPoint(clientX, clientY).matrixTransform(m.inverse());
  return [p.x, p.y];
}

export function pxPerUnit(el) {
  const m = el.getScreenCTM();
  return m ? Math.hypot(m.a, m.b) : 1;
}

// The points of a pointer event, with those the browser merged into it.
export const coalesced = (e) => {
  const events = e.getCoalescedEvents?.() ?? [];
  return (events.length ? events : [e]).map((ev) => [ev.clientX, ev.clientY]);
};

// A single tap becomes a zero-length segment, which round caps draw as a dot.
const strokeD = (pts) => `M${pts[0]} L${(pts.length > 1 ? pts.slice(1) : pts).join(' L')}`;

const strokePoints = new WeakMap(); // path -> {d, pts}, parsed once per change

function pointsOf(path) {
  const d = path.getAttribute('d') ?? '';
  let cached = strokePoints.get(path);
  if (cached?.d !== d) {
    const n = d.match(NUMBER) ?? [], pts = [];
    for (let i = 0; i + 1 < n.length; i += 2) pts.push([+n[i], +n[i + 1]]);
    if (/z\s*$/i.test(d) && pts.length) pts.push(pts[0]); // a closed line's last side
    cached = { d, pts };
    strokePoints.set(path, cached);
  }
  return cached.pts;
}

// What of a piece of ink its nodes change, and putting it back.
const NOTE = [TP_NS, 'note']; // on a folded text: what it says, while it shows only "…"
const noteOf = (el) => el.getAttributeNS(...NOTE) ?? el.textContent;
const snapshot = (el) => ({ d: el.getAttribute('d'), transform: el.getAttribute('transform'), text: el.textContent,
                            note: el.getAttributeNS(...NOTE) });
function restore(el, { d, transform, text, note }) {
  if (d !== null) el.setAttribute('d', d);
  if (transform !== null) el.setAttribute('transform', transform);
  if (el.localName !== 'text') return;
  el.textContent = text;
  if (note === null) el.removeAttributeNS(...NOTE);
  else el.setAttributeNS(TP_NS, 'tp:note', note);
}
const numbers = (text) => (text ?? '').match(NUMBER)?.map(Number) ?? [];
const pair = ([x, y]) => `${fmt(x, 2)} ${fmt(y, 2)}`;
const ON = [TP_NS, 'on']; // "edge" on a text that stands on an edge, at its middle, not at a vertex
const middle = ([a, b]) => [(a[0] + b[0]) / 2, (a[1] + b[1]) / 2];
const placeOf = (text) => numbers(text.getAttribute('transform')).slice(0, 2);
const endsOf = (path) => { const n = numbers(path.getAttribute('d')); return [[n[0], n[1]], [n[2], n[3]]]; };
const isEdge = (el) => ['line', 'arrow'].includes(el.getAttributeNS(TP_NS, 'tool'));
// Where a text on the edge between ends stands: at its middle, along it, the right way up.
function alongEdge(ends) {
  const [a, b] = ends;
  let turn = Math.atan2(b[1] - a[1], b[0] - a[0]) * 180 / Math.PI;
  if (turn > 90) turn -= 180;
  else if (turn <= -90) turn += 180;
  // The layer's y is up and the text's own is down again, so it turns the other way.
  return `translate(${pair(middle(ends))}) scale(1,-1) rotate(${fmt(-turn, 1)})`;
}
// The texts on the edge between ends: those that stand at its middle.
function labelsOf(layer, ends) {
  const key = pair(middle(ends));
  return [...layer.children].filter((el) => el.localName === 'text' && el.getAttributeNS(...ON) === 'edge' && pair(placeOf(el)) === key);
}
// An arrow's path: the shaft, tail to head, then the head's two sides, h long, each ending at the head.
function arrowD([ax, ay], [bx, by], h) {
  const len = Math.hypot(bx - ax, by - ay) || 1;
  const ux = (bx - ax) / len, uy = (by - ay) / len, c = Math.cos(0.45), s = Math.sin(0.45);
  const side = (sign) => pair([bx - h * (ux * c - sign * uy * s), by - h * (uy * c + sign * ux * s)]);
  return `M${pair([ax, ay])} L${pair([bx, by])} M${side(1)} L${pair([bx, by])} L${side(-1)}`;
}

// The ink of a page. layer() is the Sketch layer, ref() an element in its coordinates that
// is never hidden, undo() the page's undo list, which the ink adds its steps to, and
// changed() is called whenever the ink changes.
export class Ink {
  constructor({ layer, ref, undo, changed }) {
    Object.assign(this, { layer, ref, undo, changed });
  }

  // A stroke starting at a point of the window, in color; from: the id of what the colour
  // was picked from, if it was.
  begin(clientX, clientY, color, from = null) {
    const path = this.path(color, from);
    const s = { path, pts: [], last: null };
    this.add(s, clientX, clientY, true);
    path.setAttribute('d', strokeD(s.pts));
    this.changed(); // now, so a view reloaded mid-stroke keeps it
    return s;
  }

  // A new path of the ink, in color; tool: what drew it, if not the pen ("line", "arrow").
  path(color, from = null, tool = null) {
    const path = document.createElementNS(SVG_NS, 'path');
    if (tool) path.setAttributeNS(TP_NS, 'tp:tool', tool);
    path.setAttribute('stroke', color);
    if (from) path.setAttributeNS(TP_NS, 'tp:color-from', from);
    path.setAttribute('stroke-width', INK_WIDTH_PX);
    path.setAttribute('vector-effect', 'non-scaling-stroke');
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke-linecap', 'round');
    path.setAttribute('stroke-linejoin', 'round');
    this.layer().appendChild(path);
    return path;
  }

  add(s, clientX, clientY, force = false) {
    if (!force && Math.hypot(clientX - s.last.x, clientY - s.last.y) < MIN_STEP_PX) return false;
    const p = toLocal(this.ref(), clientX, clientY);
    if (!p) return false;
    s.pts.push(`${fmt(p[0], 2)} ${fmt(p[1], 2)}`);
    s.last = { x: clientX, y: clientY };
    return true;
  }

  extend(s, points) {
    let changed = false;
    for (const [x, y] of points) changed = this.add(s, x, y) || changed;
    if (changed) s.path.setAttribute('d', strokeD(s.pts));
  }

  commit(s) { this.made(s.path); }

  // el is finished: one step to undo.
  made(el) {
    this.undo().push({ type: 'stroke', el });
    this.changed();
  }

  // Remove every stroke the eraser touches at this point; removed collects them for undo.
  eraseAt(clientX, clientY, removed) {
    const ref = this.ref(), p = toLocal(ref, clientX, clientY);
    if (!p) return;
    const k = pxPerUnit(ref);
    for (const path of [...this.layer().children]) {
      if (path.localName === 'text') { // a text goes when the eraser reaches its box
        const r = path.getBoundingClientRect();
        if (clientX >= r.left - ERASER_PX && clientX <= r.right + ERASER_PX
            && clientY >= r.top - ERASER_PX && clientY <= r.bottom + ERASER_PX) {
          removed.push({ el: path, next: path.nextSibling });
          path.remove();
        }
        continue;
      }
      const pts = pointsOf(path), reach = (ERASER_PX + (parseFloat(path.getAttribute('stroke-width')) || 0) / 2) / k;
      const hit = pts.length === 1
        ? Math.hypot(p[0] - pts[0][0], p[1] - pts[0][1]) <= reach
        : pts.some((q, i) => i > 0 && segmentDistance(p, pts[i - 1], q) <= reach);
      if (hit) {
        const with_ = isEdge(path) && pts.length > 1 ? labelsOf(this.layer(), endsOf(path)) : []; // an edge's texts go with it
        for (const el of [path, ...with_]) {
          removed.push({ el, next: el.nextSibling });
          el.remove();
        }
      }
    }
  }

  finishErase(removed) {
    if (!removed.length) return;
    this.undo().push({ type: 'erase', items: removed });
    this.changed();
  }

  clear() {
    const els = [...this.layer().children];
    if (!els.length) return;
    for (const el of els) el.remove();
    this.undo().push({ type: 'clear', els });
    this.changed();
  }

  get empty() { return !this.layer()?.firstElementChild; }

  // Take back an undo step if it is the ink's; whether it was.
  undoStep(u) {
    const layer = this.layer();
    if (u.type === 'stroke') u.el.remove();
    else if (u.type === 'changes') { // nodes moved, or a text typed again
      for (const { el, before } of u.items) restore(el, before);
      for (const { el, next } of [...u.removed].reverse()) layer.insertBefore(el, next?.parentNode === layer ? next : null);
    }
    else if (u.type === 'clear') layer.append(...u.els);
    else if (u.type === 'erase') {
      for (const { el, next } of [...u.items].reverse()) layer.insertBefore(el, next?.parentNode === layer ? next : null);
    } else return false;
    this.changed();
    return true;
  }
}

// The exact tools, which the mouse draws with where the pen draws by hand (SPEC.md §3.2).
// Line and Arrow draw one graph: vertices, and edges between two of them, each edge a path of
// its own in the ink, in a colour, an arrow's pointing from its first vertex to its second.
// Edges that end at the same point share that vertex. With either tool on, the vertices show
// as dots:
//   a click on empty space puts a vertex there, joined by an edge to the one started from,
//     if there is one, and goes on from the new vertex
//   a click on a vertex starts from it, or ends the edge there
//   a click on the vertex started from, a right click, Enter or Esc stops going on
//   a drag moves a vertex with every edge that ends at it; dropped on another, the two are one
// Text gives a vertex a text, typed into a field; Enter ends it. With Text on, a click on
// empty space puts a vertex with a text there, a click on a vertex without one gives it one,
// and a click on a vertex with one folds the text away to "…", or back out. A click on a text
// itself opens it to type again. A text moves with its vertex. An edge takes a text the same
// way, by a click on the edge: it stands at the edge's middle and follows it.
// Points are the window's. tag(el) is called with each new element, for what the page adds;
// stage is the element the view is in, which the dots keep to.
export class Shapes {
  constructor({ ink, stage, tag = () => {} }) {
    // start: the vertex the next edge comes from, {at, color}; rubber: the line from it to the
    // pointer; entry: the text being typed; held: the node the pointer drags; mode: which
    // nodes show ('graph', 'text' or null); hot: the node under the pointer.
    Object.assign(this, { ink, stage, tag, start: null, rubber: null, entry: null, held: null, mode: null, hot: null, lit: null, looping: false });
    this.dots = document.createElement('div');
    this.dots.className = 'tpv-nodes';
    document.body.append(this.dots);
    // Arrows' heads keep their size on screen: they are drawn again whenever the zoom changes.
    const watch = () => {
      const k = this.ink.ref() ? pxPerUnit(this.ink.ref()) : 0;
      if (k && k !== this.zoom) {
        this.zoom = k;
        for (const edge of this.edges()) if (edge.tool === 'arrow') edge.el.setAttribute('d', this.edgeD('arrow', edge.ends));
        for (const el of this.texts()) el.setAttribute('font-size', fmt(TEXT_PX / k, 3)); // and texts theirs
      }
      this.place(); // the dots follow the view
      requestAnimationFrame(watch);
    };
    watch();
  }

  local(clientX, clientY) { return toLocal(this.ink.ref(), clientX, clientY); }

  // Where a point of the layer is in the window.
  client([x, y]) {
    const m = this.ink.ref()?.getScreenCTM();
    return m ? new DOMPoint(x, y).matrixTransform(m) : null;
  }

  // Whether something is half done.
  get busy() { return Boolean(this.start || this.entry || this.held); }

  // The graph's edges: {el, tool, ends}.
  edges() {
    const out = [];
    for (const el of this.ink.layer()?.children ?? []) {
      const tool = el.getAttributeNS(TP_NS, 'tool');
      if (tool !== 'line' && tool !== 'arrow') continue;
      const n = numbers(el.getAttribute('d'));
      if (n.length < 4) continue;
      out.push({ el, tool, ends: [[n[0], n[1]], [n[2], n[3]]] });
    }
    return out;
  }

  // The texts: each stands at a vertex.
  texts() { return [...this.ink.layer()?.children ?? []].filter((el) => el.localName === 'text'); }

  // Its vertices: {key, at, color, uses: [{edge, end}], notes: [text]}: where edges end and
  // texts stand, and the one started from, which may have neither yet.
  vertices() {
    const found = new Map();
    const vertex = (at, color) => {
      const key = pair(at);
      if (!found.has(key)) found.set(key, { key, at, color, uses: [], notes: [] });
      return found.get(key);
    };
    for (const edge of this.edges()) {
      edge.ends.forEach((at, end) => vertex(at, edge.el.getAttribute('stroke')).uses.push({ edge, end }));
    }
    for (const el of this.texts()) {
      if (el.getAttributeNS(...ON) !== 'edge') vertex(placeOf(el), el.getAttribute('fill')).notes.push(el);
    }
    if (this.start) vertex(this.start.at, this.start.color);
    if (this.entry && !this.entry.edge) vertex(this.entry.at, this.entry.color); // the vertex a text is being typed for, from the first
    return [...found.values()];
  }

  // The nodes that show as dots: all, while one of the tools is on; with none, only the one
  // under the pointer whose text a click would fold.
  nodes() { return this.mode ? this.vertices() : this.hot ? [this.hot] : []; }

  // The text at a point of the window, if one is drawn there.
  textUnder(clientX, clientY) {
    return this.texts().find((el) => { // in its own box, which is turned with it
      const p = toLocal(el, clientX, clientY), b = el.getBBox();
      return p && p[0] >= b.x && p[0] <= b.x + b.width && p[1] >= b.y && p[1] <= b.y + b.height;
    });
  }

  // The edge at a point of the window, if one passes there.
  edgeUnder(clientX, clientY) {
    let best = null;
    for (const edge of this.edges()) {
      const [a, b] = edge.ends.map((p) => this.client(p));
      const d = a && b ? segmentDistance([clientX, clientY], [a.x, a.y], [b.x, b.y]) : Infinity;
      if (d <= NODE_PX && (!best || d < best.d)) best = { ...edge, d };
    }
    return best;
  }

  // Mark an edge as the one a text is for: the one Text would take under the pointer, or the
  // one being typed for. None: no edge is marked.
  light(el) {
    if (el === this.lit) return;
    if (this.lit) {
      this.lit.classList.remove('tpv-edge-on');
      if (!this.lit.getAttribute('class')) this.lit.removeAttribute('class');
    }
    this.lit = el || null;
    this.lit?.classList.add('tpv-edge-on');
  }

  // The edge a text stands on.
  edgeOf(text) {
    const key = pair(placeOf(text));
    return this.edges().find((edge) => pair(middle(edge.ends)) === key);
  }

  // A click with another tool than Text on, or none: the text there folds away, or back out;
  // so does the text of the vertex or the edge there, as with Text on, unless only the text
  // itself counts (textOnly: Line and Arrow, which take vertices for their own). Whether
  // something folded.
  foldUnder(clientX, clientY, textOnly = false) {
    const text = this.textUnder(clientX, clientY);
    let texts = text ? [text] : [];
    if (!text && !textOnly) {
      texts = this.nodeAt(clientX, clientY, this.vertices())?.notes ?? [];
      const edge = !texts.length && this.edgeUnder(clientX, clientY);
      if (edge) texts = labelsOf(this.ink.layer(), edge.ends);
    }
    for (const el of texts) this.fold(el, !texts[0].hasAttributeNS(...NOTE));
    return texts.length > 0;
  }

  // Fold a text away to "…" where it stands, or back out.
  fold(el, on) {
    if (on === el.hasAttributeNS(...NOTE)) return;
    if (on) {
      el.setAttributeNS(TP_NS, 'tp:note', el.textContent);
      el.textContent = '…';
    } else {
      el.textContent = el.getAttributeNS(...NOTE);
      el.removeAttributeNS(...NOTE);
    }
    this.ink.changed();
  }

  nodeAt(clientX, clientY, nodes = this.nodes()) {
    let best = null;
    for (const node of nodes) {
      const c = this.client(node.at), d = c ? Math.hypot(c.x - clientX, c.y - clientY) : Infinity;
      if (d <= NODE_PX && (!best || d < best.d)) best = { ...node, d };
    }
    return best;
  }

  // Show the graph's vertices as dots ('graph'), the texts' starts ('text'), or none (null):
  // they follow the view from frame to frame.
  show(mode) {
    if (mode === this.mode) return;
    Object.assign(this, { mode, hot: null });
  }

  place() {
    if (!this.ink.ref()) return;
    // Marked: the node the pointer is on, which a click takes or the edge docks onto; while a
    // vertex is dragged, the one it is dropped on.
    const nodes = this.nodes(), r = this.stage.getBoundingClientRect();
    const on = this.held ? this.held.onto : this.hot?.key;
    while (this.dots.children.length > nodes.length) this.dots.lastChild.remove();
    while (this.dots.children.length < nodes.length) this.dots.append(Object.assign(document.createElement('i'), { className: 'tpv-node' }));
    nodes.forEach((node, k) => {
      const dot = this.dots.children[k], c = this.client(node.at);
      const inside = c && c.x >= r.left && c.x <= r.right && c.y >= r.top && c.y <= r.bottom;
      dot.hidden = !inside;
      if (!inside) return;
      dot.style.left = `${c.x}px`;
      dot.style.top = `${c.y}px`;
      dot.style.color = node.color;
      dot.classList.toggle('on', node.key === on);
    });
  }

  // An edge's path between ends: an arrow's with its head, HEAD_PX long on screen now, less on a short arrow.
  edgeD(tool, [a, b]) {
    if (tool !== 'arrow') return `M${pair(a)} L${pair(b)}`;
    return arrowD(a, b, Math.min(HEAD_PX / pxPerUnit(this.ink.ref()), HEAD_PART * Math.hypot(b[0] - a[0], b[1] - a[1])));
  }

  addEdge(a, b, { tool, color, from }) {
    if (pair(a) === pair(b)) return;
    const path = this.ink.path(color, from, tool);
    path.setAttribute('d', this.edgeD(tool, [a, b]));
    this.tag(path);
    this.ink.made(path);
  }

  // The pointer went down with one of the tools on (tool: 'line', 'arrow' or 'text'), in
  // color. Whether it took hold of a node: then dragTo and release follow.
  press(clientX, clientY, tool, color, from) {
    this.pen = { tool, color, from };
    const node = this.nodeAt(clientX, clientY);
    if (node) {
      this.endText();
      const others = this.nodes().filter((n) => n.key !== node.key); // what it can be dropped on
      for (const use of node.uses) use.labels = labelsOf(this.ink.layer(), use.edge.ends); // its edges' texts, which follow
      this.held = { ...node, others, moved: false, from: [clientX, clientY], first: node.key };
      return true;
    }
    const p = this.local(clientX, clientY);
    if (!p) return false;
    if (tool !== 'text') { // on a text it folds; else the graph's next step
      if (!this.foldUnder(clientX, clientY, true)) this.step(p);
      return false;
    }
    // Text: on a text, it is typed again, or folded out; on an edge, the edge gets one, or its
    // own is folded away or back out; elsewhere a new vertex gets one.
    const text = this.textUnder(clientX, clientY), edge = !text && this.edgeUnder(clientX, clientY);
    if (text?.hasAttributeNS(...NOTE)) this.fold(text, false);
    else if (text) this.textAt(placeOf(text), text.getAttribute('fill'), null, text);
    else if (edge) {
      const labels = labelsOf(this.ink.layer(), edge.ends);
      for (const el of labels) this.fold(el, !labels[0].hasAttributeNS(...NOTE));
      if (!labels.length) this.textAt(middle(edge.ends), color, from, null, true);
    } else this.textAt(p, color, from);
    return false;
  }

  // The graph's next step, at a vertex or where one will be: an edge to there from the vertex
  // started from, or a start there.
  step(p) {
    const s = this.start;
    if (s && pair(s.at) === pair(p)) { this.stop(); return; }
    if (s) this.addEdge(s.at, p, this.pen);
    this.start = { at: p, color: this.pen.color };
    this.drawRubber(p);
  }

  // The line from the vertex started from to where the pointer is.
  drawRubber(to) {
    if (!this.rubber) {
      this.rubber = this.ink.path(this.start.color);
      this.rubber.setAttribute('stroke-dasharray', '4 4');
      this.rubber.setAttribute('opacity', '0.6');
    }
    const layer = this.ink.layer();
    if (layer.lastElementChild !== this.rubber) layer.appendChild(this.rubber); // over the edges, and no part of them
    this.rubber.setAttribute('d', `M${pair(this.start.at)} L${pair(to)}`);
  }

  // Stop going on from a vertex.
  stop() {
    this.rubber?.remove();
    Object.assign(this, { start: null, rubber: null });
  }

  dragTo(clientX, clientY) {
    const h = this.held;
    let p = h && this.local(clientX, clientY);
    if (!p) return;
    if (!h.moved && Math.hypot(clientX - h.from[0], clientY - h.from[1]) < 3) return; // still a click
    if (!h.moved) {
      h.moved = true;
      h.before = [...h.uses.flatMap((u) => [u.edge.el, ...u.labels]), ...h.notes].map((el) => ({ el, before: snapshot(el) }));
      h.leads = this.start && pair(this.start.at) === h.first; // the vertex started from moves too
    }
    const onto = this.nodeAt(clientX, clientY, h.others); // onto another vertex: the same point
    h.onto = onto?.key;
    p = (onto?.at ?? p).map((v) => Number(fmt(v, 2))); // as it is written, so that what is placed from it agrees
    for (const { edge, end, labels } of h.uses) {
      const ends = endsOf(edge.el);
      ends[end] = p;
      edge.el.setAttribute('d', this.edgeD(edge.tool, ends));
      for (const el of labels) el.setAttribute('transform', alongEdge(ends));
    }
    for (const el of h.notes) el.setAttribute('transform', `translate(${pair(p)}) scale(1,-1)`); // its texts come along
    h.key = pair(p);
    if (h.leads) { this.start.at = p; this.drawRubber(p); }
  }

  // The pointer lifted. A moved node is one step to undo. A click on a vertex is the graph's
  // next step; with Text on, it folds the vertex's text away or back out, or gives it one.
  release() {
    const h = this.held;
    if (!h) return;
    this.held = null;
    if (!h.moved) {
      if (this.pen.tool !== 'text') this.step(h.at);
      else if (h.notes.length) for (const el of h.notes) this.fold(el, !h.notes[0].hasAttributeNS(...NOTE));
      else this.textAt(h.at, this.pen.color, this.pen.from);
      return;
    }
    // An edge whose two ends are now one vertex is gone.
    const removed = [];
    for (const { edge, labels } of h.uses) {
      const [a, b] = endsOf(edge.el);
      if (!edge.el.parentNode || pair(a) !== pair(b)) continue;
      for (const el of [edge.el, ...labels]) { // with its texts
        removed.push({ el, next: el.nextSibling });
        el.remove();
      }
    }
    if (!h.before.length) return; // a vertex with nothing at it yet
    this.ink.undo().push({ type: 'changes', items: h.before, removed });
    this.ink.changed();
  }

  // The pointer moved with no button down: the node under it lights up, and the line from the
  // vertex started from follows it.
  hover(clientX, clientY) {
    if (!this.mode) { // no tool: what carries the text a click here would fold, a vertex or an edge
      const text = this.textUnder(clientX, clientY), layer = this.ink.layer();
      const withText = this.vertices().filter((v) => v.notes.length);
      let vertex = text ? withText.find((v) => v.notes.includes(text)) : this.nodeAt(clientX, clientY, withText);
      let edge = text && !vertex ? this.edgeOf(text) : null;
      if (!text && !vertex) {
        edge = this.edgeUnder(clientX, clientY);
        if (edge && !labelsOf(layer, edge.ends).length) edge = null;
      }
      this.hot = vertex ?? null;
      this.light(edge?.el);
      return;
    }
    this.hot = this.nodeAt(clientX, clientY);
    // With Text on: the edge a click would give a text, or whose text it would fold.
    if (!this.entry) this.light(this.mode === 'text' && !this.hot && !this.textUnder(clientX, clientY) ? this.edgeUnder(clientX, clientY)?.el : null);
    const p = this.start && (this.hot?.at ?? this.local(clientX, clientY));
    if (p) this.drawRubber(p);
  }

  // A field to type a text into, beside the vertex at `at`, or over the middle of an edge there
  // (edge). el: the text it changes, if not a new one.
  textAt(at, color, from, el = null, edge = false) {
    this.endText();
    const c = this.client(at);
    if (!c) return;
    if (el) edge = el.getAttributeNS(...ON) === 'edge';
    const input = document.createElement('input');
    input.className = 'tpv-textentry';
    input.setAttribute('aria-label', 'Text on the sketch');
    if (el) { // over the text itself, which shows again when the field goes
      input.value = noteOf(el);
      el.setAttribute('visibility', 'hidden');
    }
    Object.assign(input.style, { left: `${c.x + (edge ? -4 : 0.7) * TEXT_PX - 4}px`, top: `${c.y - (edge ? 1.6 : 0.75) * TEXT_PX}px`,
                                 color, fontSize: `${TEXT_PX}px` });
    document.body.append(input);
    this.entry = { input, at, color, from, el, edge };
    const its = edge ? (el ? this.edgeOf(el) : this.edgeUnder(c.x, c.y)) : null; // the edge it is for
    this.light(its?.el);
    if (its) this.entry.along = alongEdge(its.ends);
    input.addEventListener('keydown', (e) => {
      e.stopPropagation(); // the page's keys are not meant
      if (e.key === 'Enter') this.endText();
      else if (e.key === 'Escape') this.endText(false);
    });
    input.addEventListener('blur', () => this.endText());
    setTimeout(() => input.focus());
  }

  // The field's text becomes a text of the ink, unless keep is false or it is empty.
  endText(keep = true) {
    const t = this.entry;
    if (!t) return;
    this.entry = null;
    this.light(null);
    const value = t.input.value.trim();
    t.input.remove();
    if (t.el) { // an existing text: changed, or left as it was
      t.el.removeAttribute('visibility');
      if (keep && value && value !== noteOf(t.el)) {
        this.ink.undo().push({ type: 'changes', items: [{ el: t.el, before: snapshot(t.el) }], removed: [] });
        t.el.removeAttributeNS(...NOTE); // typed again: folded out
        t.el.textContent = value;
        this.ink.changed();
      }
      return;
    }
    if (!keep || !value) return;
    const el = document.createElementNS(SVG_NS, 'text'), size = TEXT_PX / pxPerUnit(this.ink.ref());
    el.setAttributeNS(TP_NS, 'tp:tool', 'text');
    el.setAttribute('fill', t.color);
    if (t.from) el.setAttributeNS(TP_NS, 'tp:color-from', t.from);
    el.setAttribute('font-family', 'sans-serif');
    el.setAttribute('font-size', fmt(size, 3));
    // At its vertex: the layer's y is up, the text's own is down again, and it stands beside the dot.
    el.setAttribute('transform', `translate(${pair(t.at)}) scale(1,-1)`);
    el.setAttribute('dx', '0.7em');
    el.setAttribute('dy', '0.35em');
    if (t.edge) { // on its edge: over its middle, along it
      el.setAttributeNS(TP_NS, 'tp:on', 'edge');
      el.setAttribute('transform', t.along ?? el.getAttribute('transform'));
      el.setAttribute('text-anchor', 'middle');
      el.setAttribute('dx', '0');
      el.setAttribute('dy', '-0.6em');
    }
    el.textContent = value;
    this.tag(el);
    this.ink.layer().appendChild(el);
    this.ink.made(el);
  }

  // End what is half done, keeping it: before another tool takes over, on Save, or Enter.
  finish() {
    this.endText();
    this.light(null);
    this.stop();
  }

  // Drop what is half done; whether there was something.
  cancel() {
    const was = Boolean(this.start || this.entry);
    this.endText(false);
    this.stop();
    return was;
  }
}

// A tablet's pen (pen.js) drawing in a page: its frames, which give the pen's position in
// mm on the tablet, become strokes and erasing on stage, the element the tablet covers as
// pen.js fits it. The pen draws with the tip and erases with the other end, whatever the
// mouse is doing. cursor is a circle in an SVG over stage that shows where the pen is.
// ready() says whether the pen draws now; begin(clientX, clientY) starts a stroke in the
// page's colour; ended() is called after the pen lifts.
export class PenInput {
  constructor({ ink, tablet, stage, cursor, ready, begin, ended }) {
    Object.assign(this, { ink, tablet, stage, cursor, ready, begin, ended });
    // done: when the pen touched down for the last stroke that ended (pen.py's Decoder).
    Object.assign(this, { down: false, ignored: false, stroke: null, removed: null, done: 0 });
  }

  frame(f) {
    this.done = f.done ?? this.done;
    const r = this.stage.getBoundingClientRect();
    if (!this.ready() || !r.width || !r.height) return;
    const [x, y] = Pen.tabletToStage([f.x, f.y], this.tablet.size, r);
    const inside = x >= 0 && y >= 0 && x <= r.width && y <= r.height;
    const clientX = r.left + x, clientY = r.top + y;
    this.showCursor(f.tool && inside ? { x, y, eraser: f.tool === 'eraser' } : null);
    if (f.touch && !this.down) {
      this.down = true;
      this.ignored = !inside; // touched down on the unused part of the tablet
      if (this.ignored) return;
      if (f.tool === 'eraser') {
        this.removed = [];
        this.ink.eraseAt(clientX, clientY, this.removed);
      } else {
        this.stroke = this.begin(clientX, clientY);
      }
    } else if (f.touch && !this.ignored) {
      if (this.stroke) this.ink.extend(this.stroke, [[clientX, clientY]]);
      else if (this.removed) this.ink.eraseAt(clientX, clientY, this.removed);
    } else if (!f.touch && this.down) {
      this.end();
    }
  }

  // The pen lifted, or stopped drawing here.
  end() {
    const wasDown = this.down;
    if (this.stroke) this.ink.commit(this.stroke);
    if (this.removed) this.ink.finishErase(this.removed);
    Object.assign(this, { down: false, ignored: false, stroke: null, removed: null });
    if (wasDown) this.ended();
  }

  showCursor(c) {
    const el = this.cursor;
    if (!c) { el.setAttribute('visibility', 'hidden'); return; }
    el.removeAttribute('visibility');
    el.setAttribute('cx', c.x);
    el.setAttribute('cy', c.y);
    el.setAttribute('r', c.eraser ? ERASER_PX : 4);
    el.classList.toggle('eraser', c.eraser);
  }
}
