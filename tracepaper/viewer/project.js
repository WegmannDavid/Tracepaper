// The project page: the build folder's tree of views, where each opens in a window of its own.
// Folders start folded and unfold with a click, in the list and in the graph alike, and this
// browser remembers which are unfolded.
import { $, listViews, viewTree, viewUrl } from './page.js';
import { renderGraph } from './graph.js';

let key = '';
let dir = null;
let unfolded = new Set(); // paths of the folders unfolded, for this build folder

const storageKey = () => `tracepaper.unfolded:${dir}`;

function remember() {
  try { localStorage.setItem(storageKey(), JSON.stringify([...unfolded])); } catch { /* not remembered */ }
}

function recall() {
  try { unfolded = new Set(JSON.parse(localStorage.getItem(storageKey())) ?? []); } catch { unfolded = new Set(); }
}

function ago(mtimeNs) {
  const s = Math.max(0, Math.round((Date.now() - Number(BigInt(mtimeNs) / 1000000n)) / 1000));
  if (s < 60) return 'just now';
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} days ago`;
}

function span(className, text) {
  const el = document.createElement('span');
  el.className = className;
  el.textContent = text;
  return el;
}

const WAITING = 'sketch waiting for the AI · ';
const count = (f) => f.views.length + f.folders.reduce((n, sub) => n + count(sub), 0);
const waiting = (f) => f.views.some((v) => v.sketch) || f.folders.some(waiting);

function viewItem(v) {
  const li = document.createElement('li');
  const a = document.createElement('a');
  a.href = viewUrl(v.name);
  a.className = 'tpv-view-link';
  a.title = v.name;
  const info = span('tpv-view-info', ago(v.mtime));
  if (v.sketch) info.prepend(span('tpv-waiting', WAITING));
  a.append(span(`tpv-kind ${v.kind}`, v.plot ? 'Plot' : v.kind === 'model' ? '3D' : '2D'), span('tpv-view-name', v.file), info);
  a.addEventListener('click', (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return; // the browser's own way
    e.preventDefault();
    // One tab per view: clicking again brings the open one forward.
    window.open(a.href, `tracepaper:${v.name}`);
  });
  li.append(a);
  return li;
}

// A folder's row, which folds it, and its contents below. While folded, the row says
// whether a sketch inside is waiting.
function folderItem(f) {
  const li = document.createElement('li');
  const row = document.createElement('button');
  row.className = 'tpv-folder';
  row.title = f.path;
  const twisty = span('tpv-folder-twisty', '');
  const n = count(f);
  const info = span('tpv-view-info', n === 0 ? 'no views' : `${n} view${n === 1 ? '' : 's'}`);
  if (waiting(f)) info.prepend(span('tpv-waiting', WAITING));
  row.append(twisty, span('tpv-view-name', f.name), info);
  const contents = list(f);
  const show = (open) => {
    contents.hidden = !open;
    row.setAttribute('aria-expanded', String(open));
    twisty.textContent = open ? '▾' : '▸';
  };
  show(unfolded.has(f.path));
  row.addEventListener('click', () => {
    const open = contents.hidden;
    show(open);
    fold(f.path, open);
  });
  li.append(row, contents);
  return li;
}

// A component or a table of variables (graph.js), in the list: its table, as in the graph.
function tableItem(v) {
  const li = document.createElement('li');
  li.append(v.card());
  return li;
}

// Folders first, as in a file manager, then the views.
function list(f) {
  const ul = document.createElement('ul');
  ul.append(...f.folders.map(folderItem), ...f.views.map((v) => (v.card ? tableItem(v) : viewItem(v))));
  return ul;
}

// Unfold a folder, or fold it: in the list and in the graph.
function fold(path, open) {
  if (open) unfolded.add(path); else unfolded.delete(path);
  remember();
}

let mode = 'list'; // or 'graph'
try { mode = localStorage.getItem('tracepaper.project-mode') === 'graph' ? 'graph' : 'list'; } catch { /* the list */ }

function render(listing, graph) {
  $('tpv-dir').textContent = listing.dir;
  document.title = `${listing.dir.split('/').pop()} · Tracepaper`;
  if (listing.dir !== dir) {
    dir = listing.dir;
    recall();
  }
  const next = JSON.stringify([listing.views, listing.folders, graph, mode, [...unfolded]]);
  if (next === key) return;
  key = next;
  const shown = renderGraph(mode === 'graph' ? $('tpv-graph') : null, listing, graph, {
    ago, open: openView, isOpen: (path) => unfolded.has(path),
    fold: (path, open) => { fold(path, open); render(...last); },
  });
  $('tpv-graph').hidden = mode !== 'graph';
  $('tpv-list').hidden = mode === 'graph';
  $('tpv-mode').setAttribute('aria-pressed', String(mode === 'graph'));
  $('tpv-project').classList.toggle('tpv-wide', mode === 'graph');
  $('tpv-viewtools').hidden = mode !== 'graph';
  place();
  // In the list, the components and tables of variables stand among their folder's views.
  const tables = shown.tables.map((t) => ({ name: t.id, card: t.card }));
  $('tpv-list').replaceChildren(...list(viewTree([...listing.views, ...tables], listing.folders ?? [])).children);
  $('tpv-empty').hidden = listing.views.length > 0;
  $('tpv-empty').textContent = 'No views yet: scenes (.step), slicer projects (.3mf), and sheets (.svg) and models (.glb) in this folder and its subfolders show up here.';
  $('tpv-problems').hidden = !graph.problems.length;
  $('tpv-problems').textContent = graph.problems.join(' · ');
}

// ---- The graph is a canvas: the wheel zooms about the pointer, and a drag with the middle
// button, or with Shift and the right one, pans, as in a view. Where it stands is kept while
// the page is open.
const canvas = { x: 0, y: 0, k: 1 };
const ZOOM = [0.1, 2.5];
const stage = $('tpv-project'), inner = stage.querySelector('.tpv-project-inner');

function place() {
  inner.style.transform = mode === 'graph' ? `translate(${canvas.x}px, ${canvas.y}px) scale(${canvas.k})` : '';
}

function zoomAbout(px, py, k) {
  k = Math.min(ZOOM[1], Math.max(ZOOM[0], k));
  canvas.x = px - ((px - canvas.x) * k) / canvas.k;
  canvas.y = py - ((py - canvas.y) * k) / canvas.k;
  canvas.k = k;
  place();
}

// The whole graph in the window, no larger than life.
function fit() {
  const k = Math.min(1, stage.clientWidth / inner.offsetWidth, stage.clientHeight / inner.offsetHeight);
  Object.assign(canvas, { k: Math.max(ZOOM[0], k), x: 0, y: 0 });
  place();
}

stage.addEventListener('wheel', (e) => {
  if (mode !== 'graph') return;
  e.preventDefault();
  const box = stage.getBoundingClientRect(), lines = e.deltaMode === 1 ? 16 : 1;
  zoomAbout(e.clientX - box.left, e.clientY - box.top, canvas.k * Math.exp(-e.deltaY * lines * (e.ctrlKey ? 0.01 : 0.0015)));
}, { passive: false });

let pan = null;
stage.addEventListener('pointerdown', (e) => {
  if (mode !== 'graph' || !(e.button === 1 || (e.button === 2 && e.shiftKey))) return;
  e.preventDefault();
  pan = { id: e.pointerId, x: e.clientX - canvas.x, y: e.clientY - canvas.y };
  stage.setPointerCapture(e.pointerId);
  stage.style.cursor = 'grabbing';
});
stage.addEventListener('pointermove', (e) => {
  if (pan?.id !== e.pointerId) return;
  Object.assign(canvas, { x: e.clientX - pan.x, y: e.clientY - pan.y });
  place();
});
for (const type of ['pointerup', 'pointercancel']) {
  stage.addEventListener(type, (e) => {
    if (pan?.id !== e.pointerId) return;
    pan = null;
    stage.style.cursor = '';
  });
}
stage.addEventListener('contextmenu', (e) => { if (mode === 'graph' && e.shiftKey) e.preventDefault(); });
stage.addEventListener('auxclick', (e) => { if (mode === 'graph' && e.button === 1) e.preventDefault(); }); // no new tab from a pan
$('tpv-fit').addEventListener('click', fit);
window.addEventListener('keydown', (e) => {
  if (mode === 'graph' && e.key.toLowerCase() === 'f' && !e.ctrlKey && !e.metaKey && !e.altKey) fit();
});
window.tracepaperProject = { canvas, fit, zoomAbout };

// One tab per view: clicking again brings the open one forward.
function openView(e, a, name) {
  if (e.ctrlKey || e.metaKey || e.shiftKey || e.button !== 0) return; // the browser's own way
  e.preventDefault();
  window.open(a.href, `tracepaper:${name}`);
}

$('tpv-mode').addEventListener('click', () => {
  mode = mode === 'graph' ? 'list' : 'graph';
  try { localStorage.setItem('tracepaper.project-mode', mode); } catch { /* not remembered */ }
  if (last) render(...last);
});

let last = null;
async function refresh() {
  try {
    const [listing, graph] = await Promise.all([listViews(),
      fetch('/api/graph').then((r) => (r.ok ? r.json() : { nodes: [], edges: [], problems: [] }))]);
    last = [listing, graph];
    render(listing, graph);
    $('tpv-status').textContent = '';
  } catch {
    $('tpv-status').textContent = 'Viewer server stopped';
  }
  setTimeout(refresh, 2000);
}

refresh();
