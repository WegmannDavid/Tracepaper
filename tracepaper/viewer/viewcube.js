// The view cube of a 3D view: a small cube in the bottom left that turns with the model, its
// faces named for the side of the model they are on, with CAD's axes running from its front
// bottom left corner. Clicking a face looks from there, an edge from between its two faces,
// a corner from between its three: 26 directions. It is drawn orthographic, also in the
// perspective view.

const S = 28; // pixels per unit: the cube is 2 units, 56 px, along each edge
const INSET = 0.6; // a face's middle reaches this far from its centre; edges and corners take the rest
const AXIS = 2.6; // each axis' length from the corner, in units
export const AXIS_COLORS = { x: '#dc2626', y: '#16a34a', z: '#2563eb' };
const AXES = [['x', [1, 0, 0]], ['y', [0, 1, 0]], ['z', [0, 0, 1]]].map(([name, dir]) => [name, dir, AXIS_COLORS[name]]);
const CORNER = [-1, -1, -1]; // where the axes start: left, front, bottom
// Each face: its outward normal n, and the directions that read right (r) and up (u) on it, r × u = n.
// Fronts face -y, z is up.
const FACES = [
  { name: 'Front', n: [0, -1, 0], r: [1, 0, 0], u: [0, 0, 1], fill: '#f3f1ea' },
  { name: 'Back', n: [0, 1, 0], r: [-1, 0, 0], u: [0, 0, 1], fill: '#f3f1ea' },
  { name: 'Right', n: [1, 0, 0], r: [0, 1, 0], u: [0, 0, 1], fill: '#e7e4db' },
  { name: 'Left', n: [-1, 0, 0], r: [0, -1, 0], u: [0, 0, 1], fill: '#e7e4db' },
  { name: 'Top', n: [0, 0, 1], r: [1, 0, 0], u: [0, 1, 0], fill: '#ffffff' },
  { name: 'Bottom', n: [0, 0, -1], r: [1, 0, 0], u: [0, -1, 0], fill: '#ffffff' },
];
const KEYS = { '0,-1,0': '1', '1,0,0': '3', '0,0,1': '7', '1,-1,1': '0' }; // the keys of the page's standard directions

const add = (a, b, k = 1) => a.map((c, i) => c + k * b[i]);
const f = (n) => n.toFixed(1);

// The direction (x, y, z), each -1, 0 or 1, in words: "from the front", "from the front and above".
export function directionName([x, y, z]) {
  if (x === 1 && y === -1 && z === 1) return 'isometric';
  const sides = [y < 0 && 'the front', y > 0 && 'the back', x > 0 && 'the right', x < 0 && 'the left'].filter(Boolean);
  const all = [...sides, z > 0 && 'above', z < 0 && 'below'].filter(Boolean);
  if (all.length === 1 && z) return `from ${all[0]}`;
  return `from ${all.slice(0, -1).join(', ')}${all.length > 1 ? ' and ' : ''}${all.at(-1)}`;
}

// The look from a direction: {dir, up}, as the page's frame() takes it. Upright, z up on
// screen; from above the back is up, from below the front, as drawings fold out.
export function lookFrom(dir) {
  const [x, y, z] = dir;
  return { dir, up: x || y ? [0, 0, 1] : [0, z > 0 ? 1 : -1, 0] };
}

export class ViewCube {
  // svg: where it is drawn, its viewBox centred on 0, 0. onLook(look): the person clicked a
  // direction.
  constructor(svg, onLook) {
    this.svg = svg;
    this.hot = null; // the direction under the pointer, as its key "x,y,z"
    let pressed = null;
    const keyAt = (e) => e.target.closest?.('[data-dir]')?.dataset.dir ?? null;
    svg.addEventListener('pointerover', (e) => this.heat(keyAt(e)));
    svg.addEventListener('pointerout', (e) => { if (!e.relatedTarget?.closest?.('[data-dir]')) this.heat(null); });
    svg.addEventListener('pointerdown', (e) => { pressed = e.button === 0 ? keyAt(e) : null; });
    // Not "click": the cube is drawn again whenever the view is, which can come between
    // the press and the release.
    svg.addEventListener('pointerup', (e) => {
      const key = keyAt(e);
      if (key && key === pressed) onLook(lookFrom(key.split(',').map(Number)));
      pressed = null;
    });
  }

  heat(key) {
    if (key === this.hot) return;
    this.hot = key;
    for (const el of this.svg.querySelectorAll('[data-dir]')) el.classList.toggle('hot', el.dataset.dir === key);
  }

  // Draw it as the camera sees it. toView([x, y, z]), linear, turns a CAD direction into
  // the view's: x right, y up, z towards the viewer.
  render(toView) {
    const at = (v) => { const [x, y] = toView(v); return `${f(x * S)},${f(-y * S)}`; };
    const faces = FACES.filter(({ n }) => toView(n)[2] > 1e-3).map(({ name, n, r, u, fill }) => {
      const point = (a, b) => at(add(add(n, r, a), u, b));
      const cuts = [-1, -INSET, INSET, 1];
      let out = '';
      for (let i = 0; i < 3; i++) {
        for (let j = 0; j < 3; j++) {
          const dir = add(add(n, r, i - 1), u, j - 1), key = dir.join(',');
          const [a0, a1, b0, b1] = [cuts[i], cuts[i + 1], cuts[j], cuts[j + 1]];
          out += `<polygon data-dir="${key}"${key === this.hot ? ' class="hot"' : ''} fill="${fill}" `
            + `points="${point(a0, b0)} ${point(a1, b0)} ${point(a1, b1)} ${point(a0, b1)}">`
            + `<title>${directionName(dir).replace(/^./, (c) => c.toUpperCase())}${KEYS[key] ? ` (${KEYS[key]})` : ''}</title></polygon>`;
        }
      }
      out += `<polygon class="tpv-cube-face" points="${point(-1, -1)} ${point(1, -1)} ${point(1, 1)} ${point(-1, 1)}"/>`;
      const [nv, rv, uv] = [n, r, u].map(toView);
      if (nv[2] > 0.2) { // its name, lying in the face; not on one seen nearly edge on
        const m = [rv[0], -rv[1], -uv[0], uv[1], nv[0] * S, -nv[1] * S].map((c) => c.toFixed(3)).join(' ');
        out += `<text class="tpv-cube-name" transform="matrix(${m})">${name}</text>`;
      }
      return out;
    }).join('');
    // The axes run along three of the cube's edges and on past them. One along an edge that
    // faces away is behind the cube: shown through it, faint and dashed, without its letter.
    // One seen end on has no letter either.
    const axes = AXES.map(([name, dir, color], i) => {
      const hidden = !AXES.some(([, d], j) => j !== i && toView(d.map((c) => -c))[2] > 1e-3);
      const [vx, vy] = toView(dir), short = Math.hypot(vx, vy) < 0.25;
      const [x1, y1] = at(CORNER).split(','), [x2, y2] = at(add(CORNER, dir, AXIS)).split(',');
      const [tx, ty] = at(add(CORNER, dir, AXIS + 0.4)).split(',');
      return `<line data-axis="${name}"${hidden ? ' class="tpv-cube-behind"' : ''} x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${color}"/>`
        + (hidden || short ? '' : `<text x="${tx}" y="${ty}" fill="${color}">${name.toUpperCase()}</text>`);
    });
    this.svg.innerHTML = faces + axes.join('');
  }
}
