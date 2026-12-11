// Reads a plate's G-code, as a slicer wrote it (SPEC.md §2.9), into the lines it lays down:
// what the 3D view sweeps a bead along (toolpath.js). No drawing here, so it runs anywhere.
//
// Only moves that lay down filament count: travel, retractions and wipes are left out. Each
// is a straight piece, an arc (G2, G3) being cut into several. The slicer's comments say
// what a line is part of and how wide and high its bead is: OrcaSlicer's and Bambu Studio's
// "; FEATURE: Outer wall", "; LINE_WIDTH: 0.42", "; LAYER_HEIGHT: 0.2", "; CHANGE_LAYER",
// and PrusaSlicer's ";TYPE:", ";WIDTH:", ";HEIGHT:", ";LAYER_CHANGE".
//
// The points are where the filament lands on the plate, as the slicer shows its pieces. A
// slicer writes where the printer's head goes instead: less the nozzle's offset from it,
// which the file's settings give ("; extruder_offset = 0x2", the first nozzle's), so that
// is added back.

const ARC_SAG = 0.01; // mm: how far a piece of an arc may leave it
const ARC_PIECES = 90; // at most, for one arc
const OTHER = 'Other'; // lines before the slicer says what they are
const HEADER_LINES = 2000; // how far down the file's own figures are looked for
const WORD = /([A-Za-z])\s*(-?(?:\d+\.?\d*|\.\d+))/g;
const COMMENT = /^;\s*(FEATURE|TYPE|LINE_WIDTH|WIDTH|LAYER_HEIGHT|HEIGHT|Z_HEIGHT|Z)\s*:\s*(.*?)\s*$/;
const LAYER = /^;\s*(CHANGE_LAYER|LAYER_CHANGE)\b/;
const NOZZLE_OFFSET = /^;\s*extruder_offset\s*=\s*(-?[\d.]+)x(-?[\d.]+)/m; // among the settings, at either end of the file

// The lines text lays down, with origin = [x, y] added to every point (where its plate is):
// {
//   count,                    how many pieces
//   from, to                  Float32Array, three to a piece: its ends, at the middle of the bead's height, mm
//   width, height             Float32Array: the bead's, mm
//   type                      Uint8Array: which of types
//   line                      Uint32Array: the piece's line in the file, from 0
//   types                     [{ name, count, filament }]: filament pushed in, mm
//   layers                    [{ first, z }]: each layer's first piece and its height above the plate, mm
//   lines                     the file's lines
//   about                     { time, filament, grams }: the print's time as the file says it (a string, or null),
//                             the filament pushed in, mm, and its weight, if the file gives what that needs
// }
export function parseGcode(text, origin = [0, 0]) {
  const lines = text.split('\n');
  const nozzleAt = NOZZLE_OFFSET.exec(text);
  origin = [origin[0] + (nozzleAt ? +nozzleAt[1] || 0 : 0), origin[1] + (nozzleAt ? +nozzleAt[2] || 0 : 0)];
  let size = 1 << 16, count = 0;
  let from = new Float32Array(size * 3), to = new Float32Array(size * 3);
  let width = new Float32Array(size), height = new Float32Array(size);
  let type = new Uint8Array(size), line = new Uint32Array(size);
  const grow = () => {
    size *= 2;
    const more = (old, per) => { const a = new old.constructor(size * per); a.set(old); return a; };
    from = more(from, 3); to = more(to, 3); width = more(width, 1); height = more(height, 1);
    type = more(type, 1); line = more(line, 1);
  };

  const types = [], typeOf = new Map();
  const typeIndex = (name) => {
    if (!typeOf.has(name)) {
      typeOf.set(name, types.length);
      types.push({ name, count: 0, filament: 0 });
    }
    return typeOf.get(name);
  };
  const layers = [{ first: 0, z: null }];
  let begun = false; // whether the slicer has started its first layer: lines before it join that layer
  let x = 0, y = 0, z = 0, e = 0;
  let absolute = true, absoluteE = true;
  let now = null, beadWidth = null, beadHeight = null, nozzle = null;
  const about = { time: null, filament: 0, grams: null };
  let density = null, diameter = null;

  const lay = (x0, y0, z0, x1, y1, z1, pushed, n) => {
    if (count === size) grow();
    const h = beadHeight ?? Math.min(Math.max(z1, 0.05), 0.6), t = typeIndex(now ?? OTHER);
    from.set([x0 + origin[0], y0 + origin[1], z0 - h / 2], count * 3);
    to.set([x1 + origin[0], y1 + origin[1], z1 - h / 2], count * 3);
    width[count] = beadWidth ?? nozzle ?? 0.4;
    height[count] = h;
    type[count] = t;
    line[count] = n;
    types[t].count += 1;
    types[t].filament += pushed;
    about.filament += pushed;
    if (layers[layers.length - 1].z === null) layers[layers.length - 1].z = z1;
    count += 1;
  };

  for (let n = 0; n < lines.length; n++) {
    const raw = lines[n];
    const first = raw.charCodeAt(0);
    if (first === 59) { // ";": a comment of its own
      const m = COMMENT.exec(raw);
      if (m) {
        const value = parseFloat(m[2]);
        if (m[1] === 'FEATURE' || m[1] === 'TYPE') now = m[2] || OTHER;
        else if (m[1] === 'LINE_WIDTH' || m[1] === 'WIDTH') beadWidth = value > 0 ? value : beadWidth;
        else if (m[1] === 'LAYER_HEIGHT' || m[1] === 'HEIGHT') beadHeight = value > 0 ? value : beadHeight;
        else if (Number.isFinite(value) && begun) layers[layers.length - 1].z = value; // Z_HEIGHT, Z: the layer's
      } else if (LAYER.test(raw)) {
        if (begun && count > layers[layers.length - 1].first) layers.push({ first: count, z: null });
        else layers[layers.length - 1].z = null; // the first layer, or one nothing was laid in yet
        begun = true;
      } else if (n < HEADER_LINES) {
        let h;
        if ((h = /total estimated time:\s*([^;]+)/.exec(raw)) || (h = /estimated printing time[^=]*=\s*(.+)/.exec(raw))) about.time = h[1].trim();
        else if ((h = /^;\s*filament_density\s*[:=]\s*([\d.]+)/.exec(raw))) density = parseFloat(h[1]);
        else if ((h = /^;\s*filament_diameter\s*[:=]\s*([\d.]+)/.exec(raw))) diameter = parseFloat(h[1]);
        else if ((h = /^;\s*nozzle_diameter\s*[:=]\s*([\d.]+)/.exec(raw))) nozzle = parseFloat(h[1]);
      }
      continue;
    }
    if (first !== 71 && first !== 77) continue; // not G… or M…
    const cut = raw.indexOf(';');
    const code = cut < 0 ? raw : raw.slice(0, cut);
    const head = /^([GM])0*(\d+)/.exec(code);
    if (!head) continue;
    const number = +head[2];
    if (head[1] === 'M') {
      if (number === 82) absoluteE = true;
      else if (number === 83) absoluteE = false;
      continue;
    }
    if (number === 90) { absolute = true; absoluteE = true; continue; } // as Marlin has it; an M83 after it holds
    if (number === 91) { absolute = false; absoluteE = false; continue; }
    if (number > 3 && number !== 92) continue;
    let X = null, Y = null, Z = null, E = null, I = 0, J = 0;
    WORD.lastIndex = head[0].length;
    for (let w; (w = WORD.exec(code));) {
      const v = +w[2];
      switch (w[1]) {
        case 'X': case 'x': X = v; break;
        case 'Y': case 'y': Y = v; break;
        case 'Z': case 'z': Z = v; break;
        case 'E': case 'e': E = v; break;
        case 'I': case 'i': I = v; break;
        case 'J': case 'j': J = v; break;
        default:
      }
    }
    if (number === 92) { // the position is called this from here on
      if (X !== null) x = X;
      if (Y !== null) y = Y;
      if (Z !== null) z = Z;
      if (E !== null) e = E;
      continue;
    }
    const x1 = X === null ? x : absolute ? X : x + X;
    const y1 = Y === null ? y : absolute ? Y : y + Y;
    const z1 = Z === null ? z : absolute ? Z : z + Z;
    const pushed = E === null ? 0 : absoluteE ? E - e : E;
    if (E !== null) e = absoluteE ? E : e + E;
    if (pushed > 0 && (x1 !== x || y1 !== y || z1 !== z)) {
      if (number < 2 || (I === 0 && J === 0)) lay(x, y, z, x1, y1, z1, pushed, n);
      else {
        const cx = x + I, cy = y + J, r = Math.hypot(I, J);
        const a0 = Math.atan2(y - cy, x - cx);
        let turn = Math.atan2(y1 - cy, x1 - cx) - a0;
        if (number === 3 && turn <= 0) turn += 2 * Math.PI; // G3: counter-clockwise
        if (number === 2 && turn >= 0) turn -= 2 * Math.PI; // G2: clockwise
        const step = r > ARC_SAG ? 2 * Math.acos(1 - ARC_SAG / r) : Math.PI;
        const pieces = Math.min(ARC_PIECES, Math.max(1, Math.ceil(Math.abs(turn) / step)));
        let px = x, py = y, pz = z;
        for (let k = 1; k <= pieces; k++) {
          const a = a0 + turn * k / pieces, last = k === pieces;
          const qx = last ? x1 : cx + r * Math.cos(a), qy = last ? y1 : cy + r * Math.sin(a);
          const qz = z + (z1 - z) * k / pieces;
          lay(px, py, pz, qx, qy, qz, pushed / pieces, n);
          px = qx; py = qy; pz = qz;
        }
      }
    }
    x = x1; y = y1; z = z1;
  }

  for (const layer of layers) layer.z ??= 0;
  if (density && diameter) about.grams = about.filament * Math.PI * (diameter / 2) ** 2 * density / 1000;
  return {
    count, from: from.subarray(0, count * 3), to: to.subarray(0, count * 3), width: width.subarray(0, count),
    height: height.subarray(0, count), type: type.subarray(0, count), line: line.subarray(0, count),
    types, layers, lines, about,
  };
}

// The layer a piece is in: the last one that starts at or before it.
export function layerOf(layers, piece) {
  let lo = 0, hi = layers.length - 1;
  while (lo < hi) {
    const mid = (lo + hi + 1) >> 1;
    if (layers[mid].first <= piece) lo = mid;
    else hi = mid - 1;
  }
  return lo;
}
