// Mouse controls of the 3D view, done much the way the OCP CAD viewer does them: its
// trackball in "Holroyd" mode, with its default speeds (three-cad-viewer's
// CADTrackballControls and Controls, MIT, by Bernhard Walter). Panning is as on the
// drawings, though, for people who don't know CAD programs.
//
// - Right drag rotates as if the model sat in a ball filling most of the view: grab
//   it near the middle to tip it over, near the edge to turn it about the line of
//   sight. The camera keeps no fixed "up", so nothing ties it to a vertical axis.
//   With Ctrl only up/down movements count, with Alt only sideways ones.
//   With `upright` set it is a turntable instead: the scene's y (CAD's z) stays up on
//   screen, sideways movement turns the model about it and up/down tips the view over,
//   as far as straight down or up.
// - Middle drag pans: the model follows the pointer. For a mouse without a middle button,
//   Shift + right drag does too, as does Shift or Space (space) + left drag.
// - Otherwise the left button alone is the page's, for its pen and eraser: it never
//   turns or moves the view.
// - The wheel zooms about the middle of the view, so the point everything rotates
//   about (target) stays put.
//
// The camera is orthographic. Its orientation is camera.quaternion, which these
// controls turn directly; position is target plus the turned eye vector.
//
// mayRotate() is asked before a drag turns the view; a page with ink on the view says no
// until the ink is gone.
import * as THREE from 'three';

const RADIUS = 0.9; // of the ball, in half widths and half heights of the view
const PAN = 0.22 * 4; // OCP's default pan speed and its factor for orthographic cameras
const ZOOM = 2; // OCP's default zoom speed for its trackball
const WHEEL = [0.00025, 0.01, 0.025]; // zoom per wheel delta in pixels, lines, pages

const ROTATE = 'rotate', MOVE = 'pan';

export class CadControls extends THREE.EventDispatcher {
  constructor(camera, element) {
    super();
    this.camera = camera;
    this.element = element;
    this.target = new THREE.Vector3();
    this.drag = null; // { mode, id, x, y, sideways, upDown } while a button is down
    this.space = false; // Space held: the left button pans
    this.upright = false; // a turntable: the scene's y stays up
    this.mayRotate = () => true;
    element.style.touchAction = 'none';
    element.addEventListener('pointerdown', (e) => this.down(e));
    element.addEventListener('pointermove', (e) => this.move(e));
    element.addEventListener('pointerup', (e) => this.up(e));
    element.addEventListener('pointercancel', (e) => this.up(e));
    element.addEventListener('wheel', (e) => this.wheel(e), { passive: false });
    element.addEventListener('contextmenu', (e) => e.preventDefault());
  }

  down(e) {
    if (this.drag || (e.pointerType === 'pen' && (e.button === 5 || e.buttons & 32))) return; // a pen's eraser end
    const mode = e.button === 1 || (e.button === 2 && e.shiftKey) || (e.button === 0 && (e.shiftKey || this.space)) ? MOVE
      : e.button === 2 ? ROTATE : null;
    if (!mode || (mode === ROTATE && !this.mayRotate())) return;
    e.preventDefault();
    try { this.element.setPointerCapture(e.pointerId); } catch { /* not an active pointer */ }
    this.drag = { mode, id: e.pointerId, x: e.clientX, y: e.clientY, sideways: !e.ctrlKey, upDown: !e.altKey };
  }

  move(e) {
    const d = this.drag;
    if (!d || e.pointerId !== d.id || (e.clientX === d.x && e.clientY === d.y)) return;
    if (d.mode === ROTATE && this.upright) this.turntable(e.clientX - d.x, e.clientY - d.y, d);
    else if (d.mode === ROTATE) this.rotate(d.x, d.y, e.clientX, e.clientY, d);
    else this.pan(e.clientX - d.x, e.clientY - d.y);
    d.x = e.clientX;
    d.y = e.clientY;
  }

  up(e) {
    if (this.drag?.id === e.pointerId) this.drag = null;
  }

  wheel(e) {
    e.preventDefault();
    this.zoomBy(1 + e.deltaY * (WHEEL[e.deltaMode] ?? WHEEL[0]) * ZOOM);
  }

  // A point of the view on the ball: inside, its sphere; outside, a hyperbolic sheet
  // that turns the model about the line of sight as the pointer goes round the edge.
  onBall(clientX, clientY, { sideways, upDown }) {
    const r = this.element.getBoundingClientRect();
    const x = sideways ? (clientX - r.left) / (r.width / 2) - 1 : 0;
    const y = upDown ? 1 - (clientY - r.top) / (r.height / 2) : 0;
    const r2 = RADIUS * RADIUS, d2 = x * x + y * y;
    return new THREE.Vector3(x, y, d2 <= r2 / 2 ? Math.sqrt(r2 - d2) : r2 / (2 * Math.sqrt(d2)));
  }

  rotate(x0, y0, x1, y1, keys) {
    const a = this.onBall(x0, y0, keys), b = this.onBall(x1, y1, keys);
    const axis = new THREE.Vector3().crossVectors(a, b);
    const angle = Math.atan2(axis.length(), a.dot(b));
    if (!angle) return;
    axis.normalize().applyQuaternion(this.camera.quaternion); // view space to the scene
    const turn = new THREE.Quaternion().setFromAxisAngle(axis, -2 * angle);
    const eye = this.camera.position.clone().sub(this.target).applyQuaternion(turn);
    this.camera.quaternion.premultiply(turn).normalize();
    this.camera.position.copy(this.target).add(eye);
    this.changed();
  }

  // The turntable: dx, dy pointer movement in pixels; the view's height turns it half round.
  turntable(dx, dy, { sideways, upDown }) {
    const k = Math.PI / this.element.clientHeight;
    const eye = this.camera.position.clone().sub(this.target), far = eye.length();
    let flat = new THREE.Vector3(eye.x, 0, eye.z);
    if (flat.length() < 1e-6 * far) { // straight down or up: tipped, the top of the screen goes away from the eye
      const top = new THREE.Vector3(0, 1, 0).applyQuaternion(this.camera.quaternion).setY(0);
      flat = top.multiplyScalar(eye.y > 0 ? -1 : 1);
    }
    const around = Math.atan2(flat.x, flat.z) - (sideways ? dx * k : 0);
    const down = Math.min(Math.PI, Math.max(0, Math.acos(Math.max(-1, Math.min(1, eye.y / far))) - (upDown ? dy * k : 0)));
    eye.set(Math.sin(down) * Math.sin(around), Math.cos(down), Math.sin(down) * Math.cos(around)).multiplyScalar(far);
    this.camera.position.copy(this.target).add(eye);
    // Straight down or up, lookAt has no up to go by: the top of the screen is then away from where the eye came from.
    const pole = Math.sin(down) < 1e-6;
    this.camera.up.set(pole ? -Math.sin(around) * Math.sign(eye.y) : 0, pole ? 0 : 1, pole ? -Math.cos(around) * Math.sign(eye.y) : 0);
    this.camera.lookAt(this.target);
    this.changed();
  }

  // Stand the view upright: the same line of sight, the scene's y up on screen.
  standUp() {
    const eye = this.camera.position.clone().sub(this.target);
    if (Math.hypot(eye.x, eye.z) < 1e-6 * eye.length()) return; // straight down or up: any way round is upright
    this.camera.up.set(0, 1, 0);
    this.camera.lookAt(this.target);
    this.changed();
  }

  // dx, dy: pointer movement in pixels.
  pan(dx, dy) {
    const c = this.camera, w = this.element.clientWidth, h = this.element.clientHeight;
    const shift = new THREE.Vector3(
      -(dx / w) * ((c.right - c.left) / c.zoom) * PAN,
      (dy / h) * ((c.top - c.bottom) / c.zoom) * PAN, 0,
    ).applyQuaternion(c.quaternion);
    c.position.add(shift);
    this.target.add(shift);
    this.changed();
  }

  // factor > 1 zooms out.
  zoomBy(factor) {
    if (!(factor > 0) || factor === 1) return;
    this.camera.zoom /= factor;
    this.camera.updateProjectionMatrix();
    this.changed();
  }

  changed() {
    this.camera.updateMatrixWorld();
    this.dispatchEvent({ type: 'change' });
  }
}
