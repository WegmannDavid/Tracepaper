// Experimental: the project page's graph. The build folder's files as cards, laid out by
// what is built from what: what a file is built from stands to its left, an arrow running
// to it. Folders are bands across the graph, one below the other, as in the list, so the
// graph still reads as the folder. Besides the views there are two kinds of file
// (tracepaper/components.py): parametric components and tables of variables, shown as tables.

import { viewTree, viewUrl } from './page.js';

const SVG = 'http://www.w3.org/2000/svg';
const el = (tag, className, text) => {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text != null) e.textContent = text;
  return e;
};
const fmt = (v) => (typeof v === 'number' ? String(Number(v.toFixed(4))) : String(v));

// A component's parameters or a table's variables.
function table(node) {
  const t = el('table', 'tpv-gtable');
  if (node.kind === 'component') { // which number is which
    const heads = el('tr', 'tpv-gheads');
    heads.append(el('td'), el('td', 'tpv-gvalue', 'default'), el('td', '', 'range'), el('td'));
    t.append(heads);
  }
  for (const r of node.rows) {
    const tr = el('tr');
    const value = node.kind === 'component' ? r.default : r.value;
    const range = Array.isArray(r.range) ? `${fmt(r.range[0])} – ${fmt(r.range[1])}` : '';
    tr.append(el('th', '', r.name), el('td', 'tpv-gvalue', value == null ? '' : `${fmt(value)}${r.unit ? ` ${r.unit}` : ''}`));
    if (node.kind === 'component') tr.append(el('td', 'tpv-grange', range));
    tr.append(el('td', 'tpv-gabout', r.about ?? ''));
    tr.title = [r.about, range && `from ${range}${r.unit ? ` ${r.unit}` : ''}`].filter(Boolean).join(' · ');
    t.append(tr);
  }
  return t;
}

// Cards start folded to one line. Those unfolded, by their files' names: this browser remembers them.
const UNFOLDED = 'tracepaper.unfolded-tables';
let unfolded = new Set();
try { unfolded = new Set(JSON.parse(localStorage.getItem(UNFOLDED)) ?? []); } catch { /* none */ }

// The card of a component or a table of variables. Its head unfolds the table, and folds it away.
function tableCard(node) {
  const card = el('div', `tpv-gnode ${node.kind}`);
  card.dataset.id = node.name;
  const head = el('button', 'tpv-ghead'), twisty = el('span', 'tpv-gtwisty');
  const n = node.rows.length, what = node.kind === 'component' ? 'parameter' : 'variable';
  const info = el('span', 'tpv-view-info');
  head.append(el('span', `tpv-kind ${node.kind}`, node.kind === 'component' ? 'ƒ(x)' : 'Vars'),
    el('span', 'tpv-view-name', node.title ?? node.name.split('/').pop()), info, twisty);
  head.title = [node.name, node.about, node.source && `from ${node.source}`].filter(Boolean).join('\n');
  const body = el('div', 'tpv-gbody');
  if (node.about) body.append(el('div', 'tpv-gabout', node.about));
  if (n) body.append(table(node));
  const show = (open) => {
    body.hidden = !open;
    head.setAttribute('aria-expanded', String(open));
    twisty.textContent = open ? '▾' : '▸';
    info.textContent = open ? node.name.split('/').pop() : `${n} ${what}${n === 1 ? '' : 's'}`; // folded: how much is in it
  };
  show(unfolded.has(node.name));
  head.addEventListener('click', () => {
    const open = body.hidden;
    show(open);
    if (open) unfolded.add(node.name); else unfolded.delete(node.name);
    try { localStorage.setItem(UNFOLDED, JSON.stringify([...unfolded])); } catch { /* not remembered */ }
  });
  card.append(head, body);
  return card;
}

// The card of a view's file: the view, and under it the views a scene names.
function fileCard(file, { ago, open }) {
  const card = el('div', 'tpv-gnode');
  card.dataset.id = file.id;
  const link = (v, className, text) => {
    const a = el('a', className);
    a.href = viewUrl(v.name);
    a.title = v.name;
    a.addEventListener('click', (e) => open(e, a, v.name));
    if (text != null) a.textContent = text;
    return a;
  };
  const main = file.views[0], head = link(main, 'tpv-ghead');
  const info = el('span', 'tpv-view-info', ago(main.mtime));
  if (file.views.some((v) => v.sketch)) info.prepend(el('span', 'tpv-waiting', 'sketch waiting · '));
  head.append(el('span', `tpv-kind ${main.kind}`, main.plot ? 'Plot' : main.kind === 'model' ? '3D' : '2D'),
    el('span', 'tpv-view-name', file.id.split('/').pop()), info);
  card.append(head);
  if (file.views.length > 1) {
    const named = el('div', 'tpv-gviews');
    named.append(...file.views.slice(1).map((v) => link(v, 'tpv-gview', v.name.split('#').pop())));
    card.append(named);
  }
  return card;
}

// A view's card starts as its one line. What else there is to it (the views a scene names,
// what it is built from) is folded away under it, behind a twisty at the line's end.
function foldAway(card, id, more) {
  const head = card.firstElementChild, body = el('div', 'tpv-gbody');
  body.append(...[...card.children].slice(1), ...more);
  if (!body.childElementCount) return;
  const row = el('div', 'tpv-grow'), twisty = el('button', 'tpv-gtwisty');
  const show = (open) => {
    body.hidden = !open;
    twisty.textContent = open ? '▾' : '▸';
    twisty.setAttribute('aria-expanded', String(open));
    twisty.title = open ? 'Fold away' : 'Its views, and what it is built from';
  };
  show(unfolded.has(id));
  twisty.addEventListener('click', () => {
    const open = body.hidden;
    show(open);
    if (open) unfolded.add(id); else unfolded.delete(id);
    try { localStorage.setItem(UNFOLDED, JSON.stringify([...unfolded])); } catch { /* not remembered */ }
  });
  row.append(head, twisty);
  card.append(row, body);
}

// What a card's file is built from, in words, under it: "2 × Door knob: cap 38 · stem 14".
function usesLines(id, edges, titles) {
  return edges.filter((e) => e.from === id && e.kind === 'uses').map((e) => {
    const values = Object.entries(e.with ?? {}).map(([k, v]) => `${k} ${fmt(v)}`).join(' · ');
    const line = el('div', 'tpv-guses');
    line.append(el('b', '', `${e.count > 1 ? `${e.count} × ` : ''}${titles.get(e.to)}`), values ? `: ${values}` : '');
    return line;
  });
}

// container: where the graph goes, or null not to draw it. Gives {tables: [{id, card()}]},
// the components and tables of variables, for the list.
export function renderGraph(container, listing, graph, tools) {
  const tables = graph.nodes.map((n) => ({ id: n.name, card: () => tableCard(n) }));
  if (!container) return { tables };
  // One card for each file: a scene's named views go on the scene's.
  const files = new Map();
  for (const v of listing.views) {
    const id = v.name.split('#')[0];
    if (!files.has(id)) files.set(id, { id, views: [] });
    files.get(id).views.push(v);
  }
  const titles = new Map(graph.nodes.map((n) => [n.name, n.title ?? n.name.split('/').pop()]));
  const ids = new Set([...files.keys(), ...titles.keys()]);
  const edges = graph.edges.filter((e) => ids.has(e.from) && ids.has(e.to));
  const cards = new Map();
  const cardOf = (item) => {
    const node = graph.nodes.find((n) => n.name === item.name);
    const card = node ? tableCard(node) : fileCard(files.get(item.name), tools);
    const uses = usesLines(item.name, edges, titles);
    if (node) card.querySelector('.tpv-gbody').append(...uses); // folds with its table
    else foldAway(card, item.name, uses);
    cards.set(item.name, card);
    return card;
  };
  // The layout: what a file is built from stands to its left, always, so that every arrow
  // leaves a box on its left and enters one on its right, straight across. So that this holds
  // whatever is folded, a folder is a block of columns: where anything in folder A is built
  // from anything in folder B beside it, all of A stands right of all of B. Worked out folder
  // by folder: each thing in a folder (a file, one column wide, or a folder inside it, as wide
  // as it needs, and one column wide while it is folded) starts one past the end of the furthest
  // thing beside it that it is built from. So folding a folder moves what stands right of it,
  // never the folder itself.
  const within = (f) => [...f.views.map((item) => item.name), ...f.folders.flatMap(within)];
  const layout = (f) => {
    const entries = [...f.views.map((item) => ({ item, width: 1, files: [item.name] })),
      ...f.folders.map((sub) => ({ sub, width: tools.isOpen(sub.path) ? layout(sub) : 1, files: within(sub) }))];
    const owner = new Map(entries.flatMap((entry) => entry.files.map((id) => [id, entry])));
    for (const entry of entries) {
      entry.needs = new Set(edges.filter((e) => owner.get(e.from) === entry && owner.has(e.to) && owner.get(e.to) !== entry)
        .map((e) => owner.get(e.to)));
    }
    const offset = (entry, seen = new Set()) => {
      if (entry.offset != null) return entry.offset;
      if (seen.has(entry)) return 0; // two folders that use each other: drawn, with an arrow going round
      seen.add(entry);
      entry.offset = Math.max(0, ...[...entry.needs].map((other) => offset(other, seen) + other.width));
      return entry.offset;
    };
    for (const entry of entries) (entry.item ?? entry.sub).offset = offset(entry);
    f.width = Math.max(1, ...entries.map((entry) => entry.offset + entry.width));
    return f.width;
  };
  // A folder is a box over its columns, its name at their left. Folded, it is one column
  // wide, in the same place, and arrows to and from the files in it end at it.
  const band = (f, top) => {
    const box = el('div', top ? 'tpv-gfolder top' : 'tpv-gfolder');
    if (!top) {
      const open = tools.isOpen(f.path), inside = within(f);
      const head = el('button', 'tpv-gfolder-name');
      head.title = f.path;
      head.setAttribute('aria-expanded', String(open));
      head.append(el('span', 'tpv-gtwisty', open ? '▾' : '▸'), el('span', 'tpv-view-name', f.name));
      head.addEventListener('click', () => tools.fold(f.path, !open));
      box.append(head);
      box.style.gridColumn = `${f.offset + 1} / span ${open ? f.width : 1}`;
      if (!open) {
        const n = inside.length;
        head.append(el('span', 'tpv-view-info', n === 0 ? 'empty' : `${n} file${n === 1 ? '' : 's'}`));
        box.classList.add('folded');
        for (const id of inside) cards.set(id, box);
        return box;
      }
    }
    for (let d = 0; d < f.width; d++) {
      const column = el('div', 'tpv-gcol');
      column.style.gridColumn = String(d + 1);
      column.append(...f.views.filter((item) => item.offset === d).map(cardOf));
      box.append(column);
    }
    box.append(...f.folders.map((sub) => band(sub, false)));
    return box;
  };
  const items = [...ids].map((name) => ({ name }));
  const root = viewTree(items, listing.folders ?? []);
  const columns = layout(root);
  const arrows = document.createElementNS(SVG, 'svg');
  arrows.setAttribute('class', 'tpv-garrows');
  container.style.setProperty('--columns', columns);
  container.replaceChildren(band(root, true), arrows);

  // The arrows, from each box's left side to the right side of what it is built from.
  const draw = () => {
    const base = container.getBoundingClientRect();
    arrows.setAttribute('width', container.scrollWidth);
    arrows.setAttribute('height', container.scrollHeight);
    let out = '<defs><marker id="tpv-garrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="7" markerHeight="7" orient="auto">'
      + '<path d="M0 1 9 5 0 9z"/></marker></defs>';
    const boxes = [...new Set(cards.values())], drawn = new Set(); // one arrow of a kind between two boxes
    edges.forEach((e, i) => {
      const a = cards.get(e.from), b = cards.get(e.to), key = `${e.kind} ${boxes.indexOf(a)} ${boxes.indexOf(b)}`;
      if (!a || !b || a === b || drawn.has(key)) return;
      drawn.add(key);
      const from = a.getBoundingClientRect(), to = b.getBoundingClientRect();
      const x1 = from.left - base.left, y1 = from.top - base.top + Math.min(20, from.height / 2);
      const x2 = to.right - base.left + 2, y2 = to.top - base.top + Math.min(20, to.height / 2);
      let d;
      if (from.left > to.right) { // straight across
        const bend = Math.max(30, (x1 - x2) / 2);
        d = `M${x1} ${y1}C${x1 - bend} ${y1} ${x2 + bend} ${y2} ${x2} ${y2}`;
      } else { // not to its left, as between two folders that use each other: round through the gap beside it
        const gap = (from.top >= to.bottom ? to.bottom + 5 : to.top - 5) - base.top, turn = 26;
        d = `M${x1} ${y1}C${x1 - turn} ${y1} ${x1 - turn} ${gap} ${x1} ${gap}L${x2} ${gap}`
          + `C${x2 + turn} ${gap} ${x2 + turn} ${y2} ${x2} ${y2}`;
      }
      out += `<path class="tpv-gedge ${e.kind}" data-edge="${i}" marker-end="url(#tpv-garrow)" d="${d}"/>`;
    });
    arrows.innerHTML = out;
  };
  draw();
  container.ondraw?.disconnect();
  container.ondraw = new ResizeObserver(draw);
  container.ondraw.observe(container);
  // The card under the pointer: its arrows, and the cards at their other ends, stand out.
  const light = (id) => {
    for (const p of arrows.querySelectorAll('.tpv-gedge')) {
      const e = edges[Number(p.dataset.edge)];
      p.classList.toggle('hot', id != null && (e.from === id || e.to === id));
    }
    for (const [other, card] of cards) {
      card.classList.toggle('hot', id != null && other !== id
        && edges.some((e) => (e.from === id && e.to === other) || (e.to === id && e.from === other)));
    }
  };
  for (const [id, card] of cards) {
    if (card.classList.contains('tpv-gfolder')) continue; // a folded folder: no one file
    card.addEventListener('pointerenter', () => light(id));
    card.addEventListener('pointerleave', () => light(null));
  }
  return { tables };
}
