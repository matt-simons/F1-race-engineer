// Track map widget: SVG circuit outline with numbered corners, start/finish
// line and (when telemetry is live) the player's car position.
const SVG_NS = 'http://www.w3.org/2000/svg';

function el(name, attrs = {}, parent) {
  const e = document.createElementNS(SVG_NS, name);
  for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
  if (parent) parent.appendChild(e);
  return e;
}

export class TrackMapWidget {
  constructor(container) {
    this.container = container;
    this.track = null;
    this.svg = el('svg', { class: 'trackmap', preserveAspectRatio: 'xMidYMid meet' });
    container.appendChild(this.svg);
    this.car = null;
    this.cumLen = [];
  }

  setTrack(track) {
    if (this.track === track) return;
    this.track = track;
    this.svg.replaceChildren();
    if (!track) return;

    const [x0, y0, x1, y1] = track.bounds;
    const span = Math.max(x1 - x0, y1 - y0);
    const pad = span * 0.11;
    this.svg.setAttribute('viewBox', `${x0 - pad} ${y0 - pad} ${x1 - x0 + 2 * pad} ${y1 - y0 + 2 * pad}`);

    // sizes scale with track size so every circuit looks the same on screen
    const u = span / 100;
    const pts = track.points;
    const d = 'M' + pts.map((p) => p.join(',')).join('L') + 'Z';
    el('path', { d, class: 'track-outline', 'stroke-width': u * 3.2 }, this.svg);
    el('path', { d, class: 'track-surface', 'stroke-width': u * 1.6 }, this.svg);

    // start/finish line, perpendicular to the track at point 0
    const [sx, sy] = pts[0];
    const [tx, ty] = pts[1];
    const hl = Math.hypot(tx - sx, ty - sy) || 1;
    const nx = -(ty - sy) / hl, ny = (tx - sx) / hl;
    const w = u * 2.6;
    el('line', {
      x1: sx - nx * w, y1: sy - ny * w, x2: sx + nx * w, y2: sy + ny * w,
      class: 'start-line', 'stroke-width': u * 0.9,
    }, this.svg);
    // direction arrow just after the line
    const a = pts[Math.min(4, pts.length - 1)];
    const ang = (Math.atan2(ty - sy, tx - sx) * 180) / Math.PI;
    el('path', {
      d: `M${-u * 1.2},${-u * 1.1} L${u * 1.3},0 L${-u * 1.2},${u * 1.1} Z`,
      transform: `translate(${a[0] + nx * w * 1.6},${a[1] + ny * w * 1.6}) rotate(${ang})`,
      class: 'dir-arrow',
    }, this.svg);

    // corners
    const g = el('g', { class: 'corners' }, this.svg);
    const r = u * 3.0;
    for (const c of track.corners) {
      const off = u * 7;
      const lx = c.x + c.nx * off, ly = c.y + c.ny * off;
      el('line', { x1: c.x, y1: c.y, x2: lx, y2: ly, class: 'corner-tick', 'stroke-width': u * 0.35 }, g);
      el('circle', { cx: lx, cy: ly, r, class: 'corner-badge', 'stroke-width': u * 0.35 }, g);
      const t = el('text', { x: lx, y: ly, 'font-size': r * 1.15, class: 'corner-num' }, g);
      t.textContent = c.n;
    }

    // cumulative length for placing the car by lap fraction
    this.cumLen = [0];
    for (let i = 1; i <= pts.length; i++) {
      const p = pts[i - 1], q = pts[i % pts.length];
      this.cumLen.push(this.cumLen[i - 1] + Math.hypot(q[0] - p[0], q[1] - p[1]));
    }
    this.car = el('circle', { r: u * 1.8, class: 'car', 'stroke-width': u * 0.5, visibility: 'hidden' }, this.svg);
  }

  // frac: 0..1 around the lap (from lapDistance / trackLength), or null to hide
  setCarFraction(frac) {
    if (!this.track || !this.car) return;
    if (frac == null || !Number.isFinite(frac)) {
      this.car.setAttribute('visibility', 'hidden');
      return;
    }
    const pts = this.track.points;
    const total = this.cumLen[this.cumLen.length - 1];
    const target = (((frac % 1) + 1) % 1) * total;
    let lo = 0, hi = this.cumLen.length - 1;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (this.cumLen[mid] <= target) lo = mid; else hi = mid;
    }
    const seg = this.cumLen[hi] - this.cumLen[lo] || 1;
    const t = (target - this.cumLen[lo]) / seg;
    const p = pts[lo], q = pts[hi % pts.length];
    this.car.setAttribute('cx', p[0] + (q[0] - p[0]) * t);
    this.car.setAttribute('cy', p[1] + (q[1] - p[1]) * t);
    this.car.setAttribute('visibility', 'visible');
  }
}
