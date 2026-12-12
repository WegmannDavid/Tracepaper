// The slice cube of a 3D view: a small box in the bottom right that stands for the model's
// extent and turns with it. Along three of its edges, one for each of CAD's axes, sits a
// knob: dragging it moves that axis' slice plane through the model (and switches it on),
// clicking it switches the plane on or off. A plane that is on shows in the box where it cuts.

import { AXIS_COLORS } from './viewcube.js';

const S = 26; // pixels per unit: the box is 2 units along each edge
const KNOB = 6; // a knob's radius, in pixels
const CLICK = 3; // a press that moves less than this, in pixels, is a click
const DIRS = { x: [1, 0, 0], y: [0, 1, 0], z: [0, 0, 1] };
const CORNER = [-1, -1, -1]; // where the three edges with knobs meet: left, front, bottom
const SIGNS = [[-1, -1], [1, -1], [1, 1], [-1, 1]];

const f = (n) => n.toFixed(1);
// The point at c along axis i, and at a, b along the other two.
const point = (i, c, a, b) => { const p = [a, b]; p.splice(i, 0, c); return p; };

export class SliceCube {
  // svg: where it is drawn, its viewBox centred on 0, 0, a pixel to a unit. planes: the
  // slice planes, each { axis, on, at, lo, hi }, lo to hi being the model's extent along
  // the axis. move(plane, at) and toggle(plane): what the person did.
  constructor(svg, planes, { move, toggle }) {
    this.svg = svg;
    this.planes = planes;
    this.toView = null;
    let drag = null;
    svg.addEventListener('pointerdown', (e) => {
      const axis = e.target.closest?.('[data-axis]')?.dataset.axis;
      if (!axis || e.button !== 0) return;
      const plane = planes.find((p) => p.axis === axis);
      drag = { plane, x: e.clientX, y: e.clientY, at: plane.at, moved: false };
      e.preventDefault();
    });
    // On the window: the box is drawn again with every move, and the pointer leaves the knob.
    window.addEventListener('pointermove', (e) => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y, { plane } = drag;
      if (!drag.moved && Math.hypot(dx, dy) < CLICK) return;
      drag.moved = true;
      const [vx, vy] = this.toView(DIRS[plane.axis]).map((c) => c * 2 * S); // the edge on screen, y up
      const length2 = vx * vx + vy * vy;
      if (length2 < 16) return; // seen end on: nowhere to drag
      const at = drag.at + ((dx * vx - dy * vy) / length2) * (plane.hi - plane.lo);
      move(plane, Math.min(plane.hi, Math.max(plane.lo, at)));
    });
    window.addEventListener('pointerup', () => {
      if (drag && !drag.moved) toggle(drag.plane);
      drag = null;
    });
    window.addEventListener('pointercancel', () => { drag = null; });
  }

  // Draw it as the camera sees it. toView([x, y, z]), linear, turns a CAD direction into
  // the view's: x right, y up, z towards the viewer.
  render(toView) {
    this.toView = toView;
    const at = (v) => { const [x, y] = toView(v); return `${f(x * S)},${f(-y * S)}`; };
    const line = (a, b, attrs) => {
      const [x1, y1] = at(a).split(','), [x2, y2] = at(b).split(',');
      return `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" ${attrs}/>`;
    };
    let edges = '', cuts = '', tracks = '', knobs = '';
    for (let i = 0; i < 3; i++) for (const [a, b] of SIGNS) edges += line(point(i, -1, a, b), point(i, 1, a, b), 'class="tpv-slice-edge"');
    this.planes.forEach((p, i) => {
      const color = AXIS_COLORS[p.axis], name = p.axis.toUpperCase();
      const c = p.hi > p.lo ? -1 + (2 * (p.at - p.lo)) / (p.hi - p.lo) : 0;
      if (p.on) {
        cuts += `<polygon class="tpv-slice-cut" fill="${color}" stroke="${color}" `
          + `points="${SIGNS.map(([a, b]) => at(point(i, c, a, b))).join(' ')}"/>`;
      }
      tracks += line(point(i, -1, -1, -1), point(i, 1, -1, -1), `class="tpv-slice-track" stroke="${color}"`);
      const [x, y] = at(point(i, c, -1, -1)).split(',');
      knobs += `<circle data-axis="${p.axis}" data-on="${p.on}" role="slider" aria-label="Slice along ${name}" `
        + `aria-valuenow="${f(p.at)}" cx="${x}" cy="${y}" r="${KNOB}" fill="${p.on ? color : '#fff'}" stroke="${color}">`
        + `<title>Slice along ${name}: drag to move the plane, click to switch it ${p.on ? 'off' : 'on'}</title></circle>`;
    });
    this.svg.innerHTML = edges + cuts + tracks + knobs;
  }
}
