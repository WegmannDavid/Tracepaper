// A plate's G-code in the 3D view: a bead swept along every line it lays down (gcode.js), as
// wide and as high as the slicer says, in a colour for what the line is part of. Each kind
// of line is one mesh of as many copies of a short rod as it has pieces, in the order they
// are printed, so showing the print up to some piece is showing the first so many of each.

import * as THREE from 'three';

// What a line is part of, by the names OrcaSlicer, Bambu Studio and PrusaSlicer give them,
// in the colours those slicers' previews use.
const COLORS = [
  [/^(outer wall|external perimeter)$/i, '#ff7d38'],
  [/^(inner wall|perimeter)$/i, '#ffe64d'],
  [/^(overhang wall|overhang perimeter)$/i, '#1f1fff'],
  [/^(sparse infill|internal infill)$/i, '#b03029'],
  [/^(internal solid infill|solid infill)$/i, '#9654cc'],
  [/^(top surface|top solid infill)$/i, '#f04040'],
  [/^bottom surface$/i, '#665cc7'],
  [/^ironing$/i, '#ff8c69'],
  [/^(bridge|bridge infill)$/i, '#4d80ba'],
  [/^internal bridge$/i, '#6a9fd6'],
  [/^(gap infill|gap fill)$/i, '#e8e8e8'],
  [/^(skirt|brim|skirt\/brim)$/i, '#00876e'],
  [/^(support|support material)$/i, '#00d000'],
  [/^(support interface|support material interface|support transition)$/i, '#008000'],
  [/^(prime tower|wipe tower)$/i, '#b3e3ab'],
  [/^custom$/i, '#5ed194'],
];
const OTHER = '#9ca3af';
const SIDES = 6; // round the rod

export const colorOf = (name) => COLORS.find(([re]) => re.test(name))?.[1] ?? OTHER;

// A rod along x from -0.5 to 0.5, 1 across: each piece stretches a copy to its bead.
function rod() {
  return new THREE.CylinderGeometry(0.5, 0.5, 1, SIDES, 1).rotateZ(-Math.PI / 2);
}

export class Toolpath {
  constructor() {
    this.group = new THREE.Group();
    this.kinds = []; // one for each of the G-code's types: { mesh, pieces: Uint32Array, in printing order }
    this.shown = 0;
  }

  // Show parsed (gcode.js's parseGcode), in place of what was shown.
  set(parsed) {
    this.dispose();
    const lists = parsed.types.map((t) => new Uint32Array(t.count)), filled = parsed.types.map(() => 0);
    for (let i = 0; i < parsed.count; i++) lists[parsed.type[i]][filled[parsed.type[i]]++] = i;
    const geometry = rod();
    this.kinds = parsed.types.map((t, k) => {
      const material = new THREE.MeshStandardMaterial({ color: colorOf(t.name), metalness: 0, roughness: 0.75 });
      const mesh = new THREE.InstancedMesh(geometry, material, Math.max(1, t.count));
      place(mesh.instanceMatrix.array, parsed, lists[k]);
      mesh.instanceMatrix.needsUpdate = true;
      mesh.frustumCulled = false; // its copies are all over the plate
      mesh.count = t.count;
      this.group.add(mesh);
      return { mesh, pieces: lists[k], hidden: false };
    });
    this.shown = parsed.count;
  }

  // Show the print up to, not including, piece `end`.
  show(end) {
    this.shown = end;
    for (const kind of this.kinds) {
      let lo = 0, hi = kind.pieces.length; // how many of its pieces come before end
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (kind.pieces[mid] < end) lo = mid + 1;
        else hi = mid;
      }
      kind.mesh.count = lo;
    }
  }

  hide(type, hidden) {
    this.kinds[type].mesh.visible = !hidden;
  }

  dispose() {
    for (const { mesh } of this.kinds) {
      mesh.material.dispose();
      mesh.dispose();
    }
    this.kinds[0]?.mesh.geometry.dispose();
    this.group.clear();
    this.kinds = [];
  }
}

// Each piece's copy of the rod: from one end to the other and half a width past each, as a
// bead's round ends reach; as wide as the bead across, and as high. In the 3D view's
// coordinates, where CAD's (x, y, z) is (x, z, -y).
function place(out, parsed, pieces) {
  const { from, to, width, height } = parsed;
  for (let k = 0; k < pieces.length; k++) {
    const i = pieces[k], a = i * 3, o = k * 16;
    const ax = from[a], ay = from[a + 2], az = -from[a + 1];
    const bx = to[a], by = to[a + 2], bz = -to[a + 1];
    let dx = bx - ax, dy = by - ay, dz = bz - az;
    const length = Math.hypot(dx, dy, dz) || 1e-9;
    dx /= length; dy /= length; dz /= length;
    // Across: level, at right angles to the line; for a line straight up, any level direction.
    let sx = -dz, sz = dx;
    const level = Math.hypot(sx, sz);
    if (level < 1e-6) { sx = 1; sz = 0; } else { sx /= level; sz /= level; }
    // Up: at right angles to both (across × along).
    const ux = -sz * dy, uy = sz * dx - sx * dz, uz = sx * dy;
    const w = width[i], h = height[i], l = length + w;
    out[o] = dx * l; out[o + 1] = dy * l; out[o + 2] = dz * l; out[o + 3] = 0;
    out[o + 4] = ux * h; out[o + 5] = uy * h; out[o + 6] = uz * h; out[o + 7] = 0;
    out[o + 8] = sx * w; out[o + 9] = 0; out[o + 10] = sz * w; out[o + 11] = 0;
    out[o + 12] = (ax + bx) / 2; out[o + 13] = (ay + by) / 2; out[o + 14] = (az + bz) / 2; out[o + 15] = 1;
  }
}
