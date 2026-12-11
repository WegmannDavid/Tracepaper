// Machine code in the 3D view (SPEC.md §2.14): the stock as the code has cut it so far, the
// tool's path over it (cuts in each tool's colour, rapid moves thin and grey), and the tool
// where it is. cnc.js reads the code and does the cutting; this draws what it gives.

import * as THREE from 'three';
import { Cut, parseCnc, piecesBefore, profile } from './cnc.js';

const STOCK = new THREE.Color('#d6b98c'), CUT = new THREE.Color('#b08a5a'); // the block's faces, and where it is cut
const RAPID = '#8a8f98';
const TOOL_COLORS = ['#2563eb', '#dc2626', '#059669', '#9333ea', '#d97706', '#0891b2', '#be185d', '#4d7c0f'];
const SHAPES = { flat: 'end mill', ball: 'ball nose', vee: 'V bit' };

// CAD's (x, y, z) in the 3D view, which is y up.
const put = (out, at, x, y, z) => { out[at] = x; out[at + 1] = z; out[at + 2] = -y; };

export const toolName = (number, tool) => (tool
  ? `T${number} · ${tool.diameter} mm ${SHAPES[tool.shape]}${tool.shape === 'vee' ? `, ${tool.angle}°` : ''}` : `T${number}`);

export class CncView {
  // code: the file's text; meta: its .tp.json.
  constructor(code, meta) {
    this.meta = meta;
    this.moves = parseCnc(code);
    this.cut = new Cut(meta.stock, meta.tools);
    this.group = new THREE.Group();
    this.shown = this.moves.lines.length; // the file's lines carried out
    this.block = this.makeBlock();
    this.paths = this.makePaths();
    this.tool = new THREE.Group();
    this.group.add(this.block, ...this.paths.map((p) => p.object), this.tool);
    this.show(this.shown);
  }

  // The block: the grid of its top, a skirt down its sides, and its underside.
  makeBlock() {
    const { nx, ny, x0, y0, dx, dy, z0 } = this.cut;
    const top = nx * ny, rim = 2 * (nx + ny) - 4;
    const positions = new Float32Array((top + 2 * rim + 4) * 3), colors = new Float32Array(positions.length);
    const index = [];
    for (let j = 0; j < ny - 1; j++) {
      for (let i = 0; i < nx - 1; i++) {
        const a = j * nx + i, b = a + 1, c = a + nx, d = c + 1;
        index.push(a, b, d, a, d, c);
      }
    }
    // Round the rim, counter-clockwise seen from above: each point of the top again, and the same below.
    this.rim = [];
    for (let i = 0; i < nx - 1; i++) this.rim.push(i);
    for (let j = 0; j < ny - 1; j++) this.rim.push(j * nx + nx - 1);
    for (let i = nx - 1; i > 0; i--) this.rim.push((ny - 1) * nx + i);
    for (let j = ny - 1; j > 0; j--) this.rim.push(j * nx);
    for (let k = 0; k < rim; k++) {
      const a = top + k, b = top + (k + 1) % rim, c = a + rim, d = b + rim;
      index.push(a, c, d, a, d, b);
      const at = this.rim[k];
      put(positions, (top + rim + k) * 3, x0 + (at % nx) * dx, y0 + Math.floor(at / nx) * dy, z0);
    }
    const under = top + 2 * rim, { x1, y1 } = { x1: x0 + (nx - 1) * dx, y1: y0 + (ny - 1) * dy };
    [[x0, y0], [x1, y0], [x1, y1], [x0, y1]].forEach(([x, y], k) => put(positions, (under + k) * 3, x, y, z0));
    index.push(under, under + 2, under + 1, under, under + 3, under + 2);
    for (let k = top * 3; k < colors.length; k += 3) STOCK.toArray(colors, k);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    geometry.setAttribute('color', new THREE.BufferAttribute(colors, 3));
    geometry.setIndex(index);
    const material = new THREE.MeshStandardMaterial({ vertexColors: true, metalness: 0, roughness: 0.85, side: THREE.DoubleSide });
    return new THREE.Mesh(geometry, material);
  }

  // The block as the cut has it now.
  drawBlock() {
    const { nx, ny, x0, y0, dx, dy, z1, heights } = this.cut;
    const geometry = this.block.geometry, positions = geometry.attributes.position.array, colors = geometry.attributes.color.array;
    for (let j = 0, at = 0; j < ny; j++) {
      for (let i = 0; i < nx; i++, at++) {
        const h = heights[at];
        put(positions, at * 3, x0 + i * dx, y0 + j * dy, h);
        (h < z1 - 1e-4 ? CUT : STOCK).toArray(colors, at * 3);
      }
    }
    const top = nx * ny;
    this.rim.forEach((at, k) => positions.copyWithin((top + k) * 3, at * 3, at * 3 + 3));
    geometry.attributes.position.needsUpdate = true;
    geometry.attributes.color.needsUpdate = true;
    geometry.computeVertexNormals();
    geometry.computeBoundingSphere();
  }

  // The tool's path: its cuts, a set of lines for each tool, and the rapid moves, dashed.
  makePaths() {
    const { moves } = this;
    const kinds = [...moves.tools.map((number) => ({ key: `tool ${number}`, number, rapid: false })), { key: 'rapids', rapid: true }];
    return kinds.map((kind, k) => {
      const pieces = [];
      for (let i = 0; i < moves.count; i++) {
        if (kind.rapid ? moves.rapid[i] : !moves.rapid[i] && moves.tool[i] === kind.number) pieces.push(i);
      }
      const positions = new Float32Array(pieces.length * 6);
      pieces.forEach((i, n) => {
        put(positions, n * 6, moves.from[i * 3], moves.from[i * 3 + 1], moves.from[i * 3 + 2]);
        put(positions, n * 6 + 3, moves.to[i * 3], moves.to[i * 3 + 1], moves.to[i * 3 + 2]);
      });
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
      const color = kind.rapid ? RAPID : TOOL_COLORS[k % TOOL_COLORS.length];
      const material = kind.rapid
        ? new THREE.LineDashedMaterial({ color, dashSize: 1.5, gapSize: 1, depthTest: false, transparent: true, opacity: 0.8 })
        : new THREE.LineBasicMaterial({ color, depthTest: false, transparent: true }); // seen through the block
      const object = new THREE.LineSegments(geometry, material);
      if (kind.rapid) object.computeLineDistances();
      object.renderOrder = 2;
      object.frustumCulled = false;
      return { ...kind, color, pieces, object, name: kind.rapid ? 'Rapid moves' : toolName(kind.number, this.meta.tools[kind.number]) };
    });
  }

  // The tool, standing where it is: its cutting end and some shank.
  drawTool() {
    for (const o of this.tool.children) { o.geometry.dispose(); o.material.dispose(); }
    this.tool.clear();
    const last = this.cut.done - 1;
    if (last < 0) return;
    const number = this.moves.tool[last], tool = this.meta.tools[number];
    if (!tool) return;
    const R = tool.diameter / 2, steps = 16, points = [new THREE.Vector2(0, profile(tool, 0))];
    for (let k = 1; k <= steps; k++) points.push(new THREE.Vector2(R * k / steps, profile(tool, R * k / steps)));
    const height = Math.max(points[steps].y + tool.diameter * 2, tool.diameter * 3);
    points.push(new THREE.Vector2(R, height), new THREE.Vector2(0, height));
    const mesh = new THREE.Mesh(new THREE.LatheGeometry(points, 24),
      new THREE.MeshStandardMaterial({ color: '#c8ccd2', metalness: 0.3, roughness: 0.4, transparent: true, opacity: 0.75 }));
    mesh.position.set(this.moves.to[last * 3], this.moves.to[last * 3 + 2], -this.moves.to[last * 3 + 1]);
    this.tool.add(mesh);
  }

  // Carry out the file's first n lines.
  show(n) {
    this.shown = Math.max(0, Math.min(n, this.moves.lines.length));
    const end = piecesBefore(this.moves, this.shown);
    this.cut.run(this.moves, end);
    this.drawBlock();
    for (const path of this.paths) {
      let lo = 0, hi = path.pieces.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (path.pieces[mid] < end) lo = mid + 1;
        else hi = mid;
      }
      path.object.geometry.setDrawRange(0, lo * 2);
    }
    this.drawTool();
  }

  // The file's line (from 0) that the last move shown came from, or -1.
  get line() { return this.cut.done ? this.moves.line[this.cut.done - 1] : -1; }

  // The tool at work now: its number, or null before the first move.
  get toolNow() { return this.cut.done ? this.moves.tool[this.cut.done - 1] : null; }

  // What to tell the person: what the code has that isn't shown, and what goes wrong in it up to here.
  warnings() {
    const { cut, moves } = this, out = [], n = (set) => [...set].sort((a, b) => a - b).slice(0, 6).map((l) => l + 1).join(', ');
    if (cut.rapidsInStock.size) out.push(`Rapid moves go through the stock: line ${n(cut.rapidsInStock)}${cut.rapidsInStock.size > 6 ? ', …' : ''}.`);
    if (cut.through.size) out.push(`Cuts go below the stock: line ${n(cut.through)}${cut.through.size > 6 ? ', …' : ''}.`);
    if (cut.unknownTools.size) out.push(`The .tp.json doesn't give tool ${[...cut.unknownTools].join(', ')}: its cuts aren't shown.`);
    if (moves.notRead.length) out.push(`Not shown: ${moves.notRead.map(([code, times]) => `${code} (${times}×)`).join(', ')}.`);
    return out;
  }

  dispose() {
    this.group.traverse((o) => {
      o.geometry?.dispose();
      o.material?.dispose();
    });
    this.group.clear();
  }
}
