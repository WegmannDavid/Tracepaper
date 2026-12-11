// Reads machine code for a CNC machine (SPEC.md §2.14) into the moves its tool makes, and
// cuts them out of a block of stock: what the 3D view shows (cncview.js). No drawing here,
// so it runs anywhere.
//
// The code is G-code as mills and routers with three axes take it: rapid moves (G0), cuts
// in straight lines (G1) and arcs in the XY plane (G2, G3, with I and J or with R, also as
// a helix), in mm or inches (G21, G20), absolute or relative (G90, G91), with tool changes
// (T…, with M6 if the file uses that at all). A word that stays in force does, so a line of
// coordinates alone moves as the line before it did. What isn't read is counted, by its
// code, so that the view can say what it doesn't show: drilling cycles, other planes,
// cutter compensation, moves in the machine's own coordinates.

const ARC_SAG = 0.01; // mm: how far a piece of an arc may leave it
const ARC_PIECES = 180; // at most, for one arc
const WORD = /([A-Z])\s*(-?(?:\d+\.?\d*|\.\d+))/g;
const CYCLES = new Set([73, 74, 76, 81, 82, 83, 84, 85, 86, 87, 88, 89]);
const MACHINE_MOVES = new Set([28, 30, 53]); // to places the machine knows, not the code
const NOT_READ = new Set([18, 19, 41, 42, 68, 51, 16]); // other planes, cutter compensation, turned or scaled or polar coordinates

// The moves text makes:
// {
//   count                 how many pieces: a straight move each, an arc being cut into several
//   from, to              Float32Array, three to a piece: the tool's tip, mm, in the code's coordinates
//   rapid                 Uint8Array: 1 for a rapid move, 0 for a cut
//   tool                  Uint16Array: the tool's number (0 before the first is called)
//   line                  Uint32Array: the piece's line in the file, from 0
//   tools                 the tools' numbers, in the order they first move
//   notRead               [[code, how often]]: what the file has that isn't shown, such as ["G83", 4]
//   lines                 the file's lines
// }
export function parseCnc(text) {
  const lines = text.split('\n');
  let size = 1 << 14, count = 0;
  let from = new Float32Array(size * 3), to = new Float32Array(size * 3);
  let rapid = new Uint8Array(size), tool = new Uint16Array(size), line = new Uint32Array(size);
  const grow = () => {
    size *= 2;
    const more = (old, per) => { const a = new old.constructor(size * per); a.set(old); return a; };
    from = more(from, 3); to = more(to, 3); rapid = more(rapid, 1); tool = more(tool, 1); line = more(line, 1);
  };
  const changesWithM6 = /(^|[^A-Z0-9.])M0*6(?![\d.])/im.test(text.replace(/\([^)]*\)|;.*$/gm, ''));
  const notRead = new Map();
  const skip = (code) => notRead.set(code, (notRead.get(code) ?? 0) + 1);
  const tools = [];
  const at = [0, 0, 0], known = [false, false, false];
  let scale = 1, absolute = true, motion = null, now = 0, next = 0;

  const move = (a, b, isRapid, n) => {
    if (count === size) grow();
    from.set(a, count * 3);
    to.set(b, count * 3);
    rapid[count] = isRapid ? 1 : 0;
    tool[count] = now;
    line[count] = n;
    if (!tools.includes(now)) tools.push(now);
    count += 1;
  };

  for (let n = 0; n < lines.length; n++) {
    const code = lines[n].replace(/\([^)]*\)/g, ' ').replace(/;.*$/, '').toUpperCase();
    if (!code.trim() || code.trim()[0] === '%' || /^\s*O\d/.test(code)) continue;
    const w = { X: null, Y: null, Z: null, I: null, J: null, R: null };
    const gs = [];
    let m6 = false, called = null;
    WORD.lastIndex = 0;
    for (let m; (m = WORD.exec(code));) {
      const v = +m[2];
      if (m[1] === 'G') gs.push(v);
      else if (m[1] === 'M') m6 ||= v === 6;
      else if (m[1] === 'T') called = v;
      else if (m[1] in w) w[m[1]] = v;
    }
    let machine = false;
    for (const g of gs) {
      if (g >= 0 && g <= 3 && Number.isInteger(g)) motion = g;
      else if (g === 20) scale = 25.4;
      else if (g === 21) scale = 1;
      else if (g === 90) absolute = true;
      else if (g === 91) absolute = false;
      else if (g === 80) motion = null; // a cycle ends: the next move says how it moves
      else if (CYCLES.has(g)) { motion = `G${g}`; }
      else if (MACHINE_MOVES.has(g)) machine = true;
      else if (NOT_READ.has(g)) skip(`G${g}`);
      else if (g === 92) machine = true; // coordinates named anew: not followed
    }
    if (called !== null) {
      next = called;
      if (!changesWithM6) now = next;
    }
    if (m6) now = next;
    const moves = w.X !== null || w.Y !== null || w.Z !== null;
    if (machine) {
      if (moves || gs.some((g) => MACHINE_MOVES.has(g))) skip(`G${gs.find((g) => MACHINE_MOVES.has(g) || g === 92)}`);
      known.fill(false); // where the tool is in the code's coordinates is not known after it
      continue;
    }
    if (!moves) continue;
    if (typeof motion === 'string') { // a cycle's hole: not cut, but the tool is over it afterwards
      skip(motion);
      ['X', 'Y'].forEach((axis, k) => { if (w[axis] !== null) at[k] = absolute ? w[axis] * scale : at[k] + w[axis] * scale; });
      continue;
    }
    if (motion === null) continue;
    const end = at.slice();
    ['X', 'Y', 'Z'].forEach((axis, k) => {
      if (w[axis] === null) return;
      end[k] = absolute ? w[axis] * scale : at[k] + w[axis] * scale;
    });
    const was = known.every(Boolean);
    ['X', 'Y', 'Z'].forEach((axis, k) => { if (w[axis] !== null && (absolute || known[k])) known[k] = true; });
    if (was) {
      if (motion < 2) move(at, end, motion === 0, n);
      else arc(at, end, motion === 2, w, scale, (a, b) => move(a, b, false, n));
    }
    at[0] = end[0]; at[1] = end[1]; at[2] = end[2];
  }
  return {
    count, from: from.subarray(0, count * 3), to: to.subarray(0, count * 3), rapid: rapid.subarray(0, count),
    tool: tool.subarray(0, count), line: line.subarray(0, count), tools, notRead: [...notRead], lines,
  };
}

// An arc in the XY plane from a to b, clockwise or not, round the centre I and J give from
// a, or with radius R (the short way round; the long way if R is negative), cut into pieces.
function arc(a, b, clockwise, w, scale, piece) {
  let cx, cy;
  if (w.I !== null || w.J !== null) {
    cx = a[0] + (w.I ?? 0) * scale;
    cy = a[1] + (w.J ?? 0) * scale;
  } else if (w.R !== null && w.R !== 0) {
    const r = Math.abs(w.R) * scale, dx = b[0] - a[0], dy = b[1] - a[1], d = Math.hypot(dx, dy);
    if (d === 0 || d > 2 * r + 1e-6) { piece(a.slice(), b.slice()); return; }
    const h = Math.sqrt(Math.max(0, r * r - d * d / 4)) * ((clockwise !== (w.R < 0)) ? -1 : 1);
    cx = (a[0] + b[0]) / 2 - h * dy / d;
    cy = (a[1] + b[1]) / 2 + h * dx / d;
  } else { piece(a.slice(), b.slice()); return; }
  const r = Math.hypot(a[0] - cx, a[1] - cy);
  const a0 = Math.atan2(a[1] - cy, a[0] - cx);
  let turn = Math.atan2(b[1] - cy, b[0] - cx) - a0;
  if (!clockwise && turn <= 1e-12) turn += 2 * Math.PI;
  if (clockwise && turn >= -1e-12) turn -= 2 * Math.PI;
  const step = r > ARC_SAG ? 2 * Math.acos(1 - ARC_SAG / r) : Math.PI;
  const pieces = Math.min(ARC_PIECES, Math.max(1, Math.ceil(Math.abs(turn) / step)));
  let p = a.slice();
  for (let k = 1; k <= pieces; k++) {
    const t = a0 + turn * k / pieces, last = k === pieces;
    const q = [last ? b[0] : cx + r * Math.cos(t), last ? b[1] : cy + r * Math.sin(t), a[2] + (b[2] - a[2]) * k / pieces];
    piece(p, q);
    p = q;
  }
}

// How far above its tip a tool's cutting surface is, r from its axis: Infinity past its edge.
export function profile(tool, r) {
  const R = tool.diameter / 2;
  if (r > R) return Infinity;
  if (tool.shape === 'ball') return R - Math.sqrt(Math.max(0, R * R - r * r));
  if (tool.shape === 'vee') return r / Math.tan(tool.angle * Math.PI / 360);
  return 0;
}

// A block of stock being cut: how high it still stands at each point of a grid over it.
// stock is { box: [x0, y0, z0, x1, y1, z1] }, tools { number: { shape, diameter, angle } }
// (SPEC.md §2.14), and across at most how many points the longer side has.
export class Cut {
  constructor(stock, tools, across = 700) {
    const [x0, y0, z0, x1, y1, z1] = stock.box;
    const step = Math.max(x1 - x0, y1 - y0) / (across - 1);
    this.nx = Math.max(2, Math.round((x1 - x0) / step) + 1);
    this.ny = Math.max(2, Math.round((y1 - y0) / step) + 1);
    Object.assign(this, { x0, y0, z0, z1, dx: (x1 - x0) / (this.nx - 1), dy: (y1 - y0) / (this.ny - 1), tools });
    this.heights = new Float32Array(this.nx * this.ny);
    this.stencils = new Map();
    this.reset();
  }

  // The uncut block again.
  reset() {
    this.heights.fill(this.z1);
    this.done = 0; // pieces cut so far
    // What went wrong on the way, by the file's lines (from 0): rapid moves through the stock, cuts
    // below it, and tools the .tp.json doesn't give.
    this.rapidsInStock = new Set();
    this.through = new Set();
    this.unknownTools = new Set();
  }

  // The grid points a tool reaches round its axis, and how high above its tip it cuts there.
  stencil(number) {
    if (!this.stencils.has(number)) {
      const tool = this.tools[number], points = [];
      if (tool) {
        const R = tool.diameter / 2, ni = Math.ceil(R / this.dx), nj = Math.ceil(R / this.dy);
        for (let j = -nj; j <= nj; j++) {
          for (let i = -ni; i <= ni; i++) {
            const h = profile(tool, Math.hypot(i * this.dx, j * this.dy));
            if (h !== Infinity) points.push(i, j, h);
          }
        }
        if (!points.length) points.push(0, 0, 0); // thinner than the grid: its axis, at least
      }
      this.stencils.set(number, tool ? points : null);
    }
    return this.stencils.get(number);
  }

  // Cut the moves' pieces up to, not including, `end`: on from where it is, or from the uncut block.
  run(moves, end) {
    if (end < this.done) this.reset();
    const { heights, nx, ny, x0, y0, dx, dy, z0 } = this;
    const step = Math.min(dx, dy) * 0.7;
    for (let k = this.done; k < end; k++) {
      const a = k * 3, n = moves.line[k];
      const stencil = this.stencil(moves.tool[k]);
      if (!stencil) { if (!moves.rapid[k]) this.unknownTools.add(moves.tool[k]); continue; }
      const ax = moves.from[a], ay = moves.from[a + 1], az = moves.from[a + 2];
      const bx = moves.to[a], by = moves.to[a + 1], bz = moves.to[a + 2];
      const steps = Math.max(1, Math.ceil(Math.hypot(bx - ax, by - ay) / step));
      for (let s = 0; s <= steps; s++) {
        const t = s / steps, z = az + (bz - az) * t;
        const ci = Math.round((ax + (bx - ax) * t - x0) / dx), cj = Math.round((ay + (by - ay) * t - y0) / dy);
        if (moves.rapid[k]) { // through what still stands there?
          for (let p = 0; p < stencil.length; p += 3) {
            const i = ci + stencil[p], j = cj + stencil[p + 1];
            if (i >= 0 && j >= 0 && i < nx && j < ny && z + stencil[p + 2] < heights[j * nx + i] - 1e-4) {
              this.rapidsInStock.add(n);
              break;
            }
          }
          continue;
        }
        for (let p = 0; p < stencil.length; p += 3) {
          const i = ci + stencil[p], j = cj + stencil[p + 1];
          if (i < 0 || j < 0 || i >= nx || j >= ny) continue;
          const h = z + stencil[p + 2], at = j * nx + i;
          if (h < heights[at]) {
            if (h < z0 - 1e-4) this.through.add(n);
            heights[at] = Math.max(h, z0);
          }
        }
      }
    }
    this.done = end;
  }
}

// How many of the moves' pieces come from the file's lines before line n (from 0).
export function piecesBefore(moves, n) {
  let lo = 0, hi = moves.count;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (moves.line[mid] < n) lo = mid + 1;
    else hi = mid;
  }
  return lo;
}
