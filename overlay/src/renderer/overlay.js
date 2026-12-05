import { TrackMapWidget } from './widgets/trackMap.js';

const api = window.overlay;
const root = document.getElementById('widgets');

const DEFAULT_LAYOUT = {
  trackmap: { x: 24, y: 120, w: 340, h: 320 },
  manualTrackId: 11,
};

// ---------- generic widget frame (drag / resize in edit mode) ----------
function createFrame(id, title, rect, onChange) {
  const w = document.createElement('div');
  w.className = 'widget';
  w.dataset.id = id;
  w.innerHTML = `
    <div class="widget-header">
      <span class="status-dot"></span>
      <span class="title">${title}</span>
      <span class="sub"></span>
    </div>
    <div class="widget-body"></div>
    <div class="resize-handle"></div>`;
  root.appendChild(w);

  const apply = () => Object.assign(w.style, {
    left: rect.x + 'px', top: rect.y + 'px', width: rect.w + 'px', height: rect.h + 'px',
  });
  apply();

  const drag = (el, mode) => el.addEventListener('pointerdown', (e) => {
    if (!document.body.classList.contains('edit') || e.target.closest('select')) return;
    e.preventDefault();
    const start = { mx: e.clientX, my: e.clientY, ...rect };
    const move = (ev) => {
      const dx = ev.clientX - start.mx, dy = ev.clientY - start.my;
      if (mode === 'move') {
        rect.x = Math.max(0, Math.min(innerWidth - rect.w, start.x + dx));
        rect.y = Math.max(0, Math.min(innerHeight - rect.h, start.y + dy));
      } else {
        rect.w = Math.max(220, start.w + dx);
        rect.h = Math.max(200, start.h + dy);
      }
      apply();
    };
    const up = () => {
      removeEventListener('pointermove', move);
      removeEventListener('pointerup', up);
      onChange();
    };
    addEventListener('pointermove', move);
    addEventListener('pointerup', up);
  });
  drag(w.querySelector('.widget-header'), 'move');
  drag(w.querySelector('.resize-handle'), 'resize');

  return {
    el: w,
    body: w.querySelector('.widget-body'),
    header: w.querySelector('.widget-header'),
    setSub: (t) => { w.querySelector('.sub').textContent = t; },
    setLive: (on) => w.querySelector('.status-dot').classList.toggle('live', on),
  };
}

// ---------- boot ----------
const [trackData, savedLayout] = await Promise.all([api.getTracks(), api.getLayout()]);
const layout = { ...DEFAULT_LAYOUT, ...(savedLayout || {}) };
layout.trackmap = { ...DEFAULT_LAYOUT.trackmap, ...(layout.trackmap || {}) };
const save = () => api.saveLayout(layout);

function resolveTrack(id) {
  if (id == null) return null;
  const real = trackData.aliases[id] ?? id;
  return trackData.tracks[real] || null;
}

// Track map widget
const frame = createFrame('trackmap', 'Track', layout.trackmap, save);
const map = new TrackMapWidget(frame.body);
const placeholder = document.createElement('div');
placeholder.className = 'placeholder';
frame.body.appendChild(placeholder);

// manual track picker (edit mode only) for previewing without the game
const select = document.createElement('select');
select.className = 'track-select';
for (const t of Object.values(trackData.tracks).sort((a, b) => a.name.localeCompare(b.name))) {
  select.add(new Option(t.name, t.id));
}
select.value = layout.manualTrackId;
select.addEventListener('change', () => {
  layout.manualTrackId = +select.value;
  lastLiveTrackId = null;
  save();
  render();
});
frame.header.appendChild(select);

let telemetry = { connected: false };
let lastLiveTrackId = null; // keep showing the game's track while paused / in menus

function render() {
  const live = telemetry.connected && telemetry.trackId != null;
  if (live) lastLiveTrackId = telemetry.trackId;
  const shownId = live ? telemetry.trackId : (lastLiveTrackId ?? layout.manualTrackId);
  const track = resolveTrack(shownId);
  frame.setLive(telemetry.connected);

  if (live && !track) {
    map.setTrack(null);
    placeholder.textContent = `No map for track id ${telemetry.trackId} yet`;
    placeholder.style.display = '';
    frame.setSub('');
    return;
  }
  placeholder.style.display = 'none';
  map.setTrack(track);
  frame.setSub(track ? `${track.name}${live ? '' : lastLiveTrackId != null ? ' · paused' : ' · preview'}` : '');

  if (live && telemetry.lapDistance != null && telemetry.trackLength > 0) {
    map.setCarFraction(telemetry.lapDistance / telemetry.trackLength);
  } else {
    map.setCarFraction(null);
  }
}

api.onTelemetry((s) => { telemetry = s; render(); });
api.onEditMode((on) => document.body.classList.toggle('edit', on));
addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && document.body.classList.contains('edit')) api.exitEdit();
});

render();
