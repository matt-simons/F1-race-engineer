// Builds data/tracks.json from the circuit GeoJSON + track-meta.mjs.
//   node scripts/build-tracks.mjs
// Each track gets: a resampled centre line (metres, y-down for SVG), the lap
// start point/direction, and numbered corners found by curvature analysis.
import { readFileSync, writeFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { dirname, join } from 'node:path';
import { TRACKS, ALIASES } from './track-meta.mjs';

const here = dirname(fileURLToPath(import.meta.url));
const geo = JSON.parse(readFileSync(join(here, 'f1-circuits.geojson'), 'utf8'));
const byId = Object.fromEntries(geo.features.map((f) => [f.properties.id, f]));

const STEP = 5;          // resample spacing (m)
const SMOOTH_SIGMA = 18; // curvature smoothing (m)
const OUT_STEP = 10;     // spacing of points written to tracks.json (m)

const wrap = (a) => Math.atan2(Math.sin(a), Math.cos(a));
const deg = (r) => (r * 180) / Math.PI;

function project(coords) {
  const lat0 = coords.reduce((s, c) => s + c[1], 0) / coords.length;
  const lon0 = coords.reduce((s, c) => s + c[0], 0) / coords.length;
  const kx = 111320 * Math.cos((lat0 * Math.PI) / 180);
  const ky = 110540;
  // y is flipped so north is up in SVG space
  return coords.map(([lon, lat]) => [(lon - lon0) * kx, -(lat - lat0) * ky]);
}

function closeLoop(pts) {
  const [a, b] = [pts[0], pts[pts.length - 1]];
  if (Math.hypot(a[0] - b[0], a[1] - b[1]) < 0.5) pts = pts.slice(0, -1);
  return pts;
}

function resample(pts, step) {
  const loop = [...pts, pts[0]];
  const out = [];
  let carry = 0;
  for (let i = 0; i < loop.length - 1; i++) {
    const [x0, y0] = loop[i];
    const [x1, y1] = loop[i + 1];
    const len = Math.hypot(x1 - x0, y1 - y0);
    let d = carry;
    while (d < len) {
      const t = d / len;
      out.push([x0 + (x1 - x0) * t, y0 + (y1 - y0) * t]);
      d += step;
    }
    carry = d - len;
  }
  return out;
}

// Signed area in y-down space: positive = clockwise on screen.
function signedArea(pts) {
  let a = 0;
  for (let i = 0; i < pts.length; i++) {
    const [x0, y0] = pts[i];
    const [x1, y1] = pts[(i + 1) % pts.length];
    a += x0 * y1 - x1 * y0;
  }
  return a / 2;
}

function curvature(pts) {
  const n = pts.length;
  const head = pts.map((p, i) => {
    const q = pts[(i + 1) % n];
    return Math.atan2(q[1] - p[1], q[0] - p[0]);
  });
  const turn = head.map((h, i) => wrap(head[(i + 1) % n] - h)); // rad per STEP
  // circular gaussian smoothing
  const s = SMOOTH_SIGMA / STEP;
  const r = Math.ceil(s * 3);
  const w = [];
  for (let j = -r; j <= r; j++) w.push(Math.exp(-(j * j) / (2 * s * s)));
  const wsum = w.reduce((a, b) => a + b, 0);
  return turn.map((_, i) => {
    let acc = 0;
    for (let j = -r; j <= r; j++) acc += turn[(i + j + n) % n] * w[j + r];
    return acc / wsum / STEP; // rad per metre, + = right turn (y-down)
  });
}

function detectBends(k, minK, minAngle) {
  const n = k.length;
  // start scanning at a straight-ish point so no region wraps around index 0
  let s0 = 0;
  for (let i = 0; i < n; i++) if (Math.abs(k[i]) < Math.abs(k[s0])) s0 = i;
  const regions = [];
  let cur = null;
  for (let jj = 0; jj <= n; jj++) {
    const j = (s0 + jj) % n;
    const sign = Math.abs(k[j]) > minK ? Math.sign(k[j]) : 0;
    if (cur && (sign !== cur.sign || jj === n)) { regions.push(cur); cur = null; }
    if (sign && !cur) cur = { sign, idx: [] };
    if (cur) cur.idx.push(j);
  }
  // split a region into several bends where curvature has distinct peaks
  // (double apexes / same-direction esses), separated by a dip to < 55%.
  const bends = [];
  for (const r of regions) {
    const a = r.idx.map((j) => Math.abs(k[j]));
    const peaks = [];
    for (let i = 0; i < a.length; i++) {
      if ((i === 0 || a[i] >= a[i - 1]) && (i === a.length - 1 || a[i] > a[i + 1])) peaks.push(i);
    }
    // merge peaks without a significant dip between them
    const kept = [];
    for (const p of peaks) {
      const last = kept[kept.length - 1];
      if (last !== undefined) {
        let dip = Infinity;
        for (let i = last; i <= p; i++) dip = Math.min(dip, a[i]);
        if (dip > 0.55 * Math.min(a[last], a[p])) {
          if (a[p] > a[last]) kept[kept.length - 1] = p;
          continue;
        }
      }
      kept.push(p);
    }
    // boundaries at the minima between kept peaks
    let from = 0;
    kept.forEach((p, pi) => {
      let to = a.length - 1;
      if (pi < kept.length - 1) {
        const q = kept[pi + 1];
        to = p;
        for (let i = p; i <= q; i++) if (a[i] < a[to]) to = i;
      }
      let angle = 0;
      for (let i = from; i <= to; i++) angle += k[r.idx[i]] * STEP;
      bends.push({ sign: r.sign, angle, apex: r.idx[p], apexK: a[p] });
      from = to + 1;
    });
  }
  return bends.filter((b) => Math.abs(deg(b.angle)) >= minAngle);
}

// Loosen thresholds until we find at least the official number of corners.
function findBends(k, want) {
  const levels = [
    [1 / 450, 10], [1 / 600, 8], [1 / 800, 6], [1 / 1100, 5], [1 / 1600, 4],
  ];
  let bends = [];
  for (const [minK, minAngle] of levels) {
    bends = detectBends(k, minK, minAngle);
    if (bends.length >= want) break;
  }
  return bends;
}

const out = { source: 'bacinger/f1-circuits (MIT)', tracks: {}, aliases: ALIASES };

for (const [trackId, meta] of Object.entries(TRACKS)) {
  const f = byId[meta.geo];
  if (!f) { console.warn('missing geojson', meta.geo); continue; }
  let pts = closeLoop(project(f.geometry.coordinates));
  if (meta.dir) {
    const cw = signedArea(pts) > 0;
    if ((meta.dir === 'cw') !== cw) pts = [pts[0], ...pts.slice(1).reverse()];
  }
  if (meta.reverse) pts = [pts[0], ...pts.slice(1).reverse()];
  if (meta.startShift) {
    const i = Math.round(meta.startShift * pts.length);
    pts = [...pts.slice(i), ...pts.slice(0, i)];
  }

  const rs = resample(pts, STEP);
  const n = rs.length;
  const length = n * STEP;
  const k = curvature(rs);

  let bends = findBends(k, meta.corners);
  if (bends.length > meta.corners) {
    const keep = new Set(
      [...bends].sort((a, b) => Math.abs(b.angle) - Math.abs(a.angle)).slice(0, meta.corners)
    );
    bends = bends.filter((b) => keep.has(b));
  }
  bends.sort((a, b) => a.apex - b.apex);
  if (meta.skip) bends = bends.filter((_, i) => !meta.skip.includes(i));
  for (const frac of meta.extra || []) {
    const apex = Math.round(frac * n) % n;
    bends.push({ apex, sign: Math.sign(k[apex]) || 1, angle: 0 });
  }
  bends.sort((a, b) => a.apex - b.apex);

  const corners = bends.map((b, i) => {
    const p = rs[b.apex];
    const q = rs[(b.apex + 1) % n];
    const hx = q[0] - p[0], hy = q[1] - p[1];
    const hl = Math.hypot(hx, hy) || 1;
    // right-hand normal in y-down space is (-hy, hx); label goes on the
    // outside of the bend, i.e. opposite to the turning direction.
    const nx = (-hy / hl) * -b.sign;
    const ny = (hx / hl) * -b.sign;
    return {
      n: i + 1,
      frac: +(b.apex / n).toFixed(4),
      x: +p[0].toFixed(1), y: +p[1].toFixed(1),
      nx: +nx.toFixed(3), ny: +ny.toFixed(3),
      dir: b.sign > 0 ? 'R' : 'L',
      angle: Math.round(Math.abs(deg(b.angle))),
    };
  });

  const every = Math.round(OUT_STEP / STEP);
  const line = rs.filter((_, i) => i % every === 0).map(([x, y]) => [+x.toFixed(1), +y.toFixed(1)]);
  const xs = line.map((p) => p[0]), ys = line.map((p) => p[1]);
  out.tracks[trackId] = {
    id: +trackId,
    name: meta.name,
    circuit: f.properties.Name,
    length: Math.round(length),
    officialLength: f.properties.length,
    bounds: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)],
    points: line,
    corners,
  };
  const flag = corners.length !== meta.corners ? `  <-- expected ${meta.corners}` : '';
  console.log(`${trackId.padStart(2)} ${meta.name.padEnd(20)} ${corners.length} corners${flag}`);
}

writeFileSync(join(here, '..', 'data', 'tracks.json'), JSON.stringify(out));
console.log('wrote data/tracks.json');
