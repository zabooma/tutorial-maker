// Timeline: tracks, clips, ruler and playhead, with select / move / trim by mouse.
import { store, purl, project, track, media, duration, findClip, clipEnd, op, setPlayhead, emit, el, fmtTime, clamp, toast, toFrame } from './store.js';
import { seekWhilePlaying } from './player.js';

const HEADER_W = 132;
const TRACK_H = { video: 64, text: 34, voice: 48, audio: 44, music: 44 };
const EDGE = 9;
const MIN = 0.05;
const ACCEPTS = { video: ['video', 'image'], audio: ['audio', 'video'], music: ['audio', 'video'] };

const root = document.getElementById('timeline');
const headers = el('div', { class: 'tl-headers' });
const scroller = el('div', { class: 'tl-scroll' });
const inner = el('div', { class: 'tl-inner' });
const ruler = el('div', { class: 'tl-ruler' });
const lanes = el('div', { class: 'tl-lanes' });
const playheadEl = el('div', { class: 'tl-playhead' }, el('div', { class: 'tl-playhead-cap' }));
const snapLine = el('div', { class: 'tl-snapline' });
inner.append(ruler, lanes, playheadEl, snapLine);
scroller.append(inner);
root.append(headers, scroller);

const peaksCache = new Map();   // mediaId@stamp -> {rate, peaks} | 'loading'
const thumbCache = new Map();   // mediaId@stamp -> {img, n, tw}
const stamped = (m) => m.id + '?v=' + (m.stamp || '');
let drag = null;

const x2t = (x) => x / store.pxPerSec;
const t2x = (t) => t * store.pxPerSec;

// ---------- rendering ----------

export function render() {
  if (!store.state || store.drag) return;
  const p = project();
  const total = Math.max(duration() + 30, x2t(scroller.clientWidth) + 5);
  inner.style.width = t2x(total) + 'px';
  renderRuler(total);
  renderHeaders(p);
  lanes.textContent = '';
  for (const t of p.tracks) {
    const lane = el('div', { class: `tl-lane lane-${t.kind}${t.muted ? ' muted' : ''}`, 'data-track': t.id,
      style: { height: TRACK_H[t.kind] + 'px' } });
    for (const c of t.clips) lane.append(renderClip(t, c));
    lanes.append(lane);
  }
  placePlayhead();
}

function renderHeaders(p) {
  headers.textContent = '';
  headers.append(el('div', { class: 'tl-corner' },
    el('button', { class: 'icon', title: 'Zoom out (−)', onclick: () => zoom(1 / 1.4) }, '−'),
    el('button', { class: 'icon', title: 'Zoom in (+)', onclick: () => zoom(1.4) }, '+'),
    el('button', { class: 'icon' + (store.snap ? ' on' : ''), title: 'Snapping',
      onclick: (e) => { store.snap = !store.snap; e.currentTarget.classList.toggle('on', store.snap); } }, '⌁')));
  for (const t of p.tracks) {
    const vol = el('input', { type: 'range', min: 0, max: 2, step: 0.05, value: t.volume, title: 'Track volume',
      onchange: (e) => op('update_track', { track: t.id, patch: { volume: +e.target.value } }) });
    const h = el('div', { class: `tl-header head-${t.kind}`, style: { height: TRACK_H[t.kind] + 'px' } },
      el('div', { class: 'tl-header-top' },
        el('span', { class: 'tl-name' }, t.name),
        el('button', { class: 'icon small' + (t.muted ? ' on warn' : ''), title: t.kind === 'text' ? 'Hide' : 'Mute',
          onclick: () => op('update_track', { track: t.id, patch: { muted: !t.muted } }) }, t.kind === 'text' ? '◌' : 'M')),
      t.kind !== 'text' ? vol : null,
      t.kind === 'music' ? el('label', { class: 'tl-duck', title: 'Lower music while voiceover plays' },
        el('input', { type: 'checkbox', checked: !!t.duck,
          onchange: (e) => op('update_track', { track: t.id, patch: { duck: e.target.checked } }) }), 'duck') : null);
    headers.append(h);
  }
}

function renderRuler(total) {
  ruler.textContent = '';
  const steps = [0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300];
  const step = steps.find(s => t2x(s) >= 70) || 600;
  for (let t = 0; t <= total; t += step) {
    ruler.append(el('div', { class: 'tl-tick', style: { left: t2x(t) + 'px' } }, el('span', {}, fmtTime(t, step < 1))));
  }
}

function renderClip(t, c) {
  const sel = store.selection.has(c.id);
  const m = c.mediaId ? media(c.mediaId) : null;
  const d = el('div', {
    class: `clip clip-${t.kind}${sel ? ' selected' : ''}${c.status === 'pending' ? ' pending' : ''}${c.status === 'error' ? ' error' : ''}`,
    'data-id': c.id,
    style: { left: t2x(c.start) + 'px', width: Math.max(2, t2x(c.duration)) + 'px' },
    title: clipTitle(c, m),
  });
  if (t.kind === 'video' && m) d.append(thumbStrip(c, m));
  if (m && m.hasAudio && t.kind !== 'video') d.append(waveform(c, m, TRACK_H[t.kind]));
  let label;
  if (c.type === 'text') label = c.text.replace(/\n/g, ' ');
  else if (c.type === 'voice') label = (c.status === 'pending' ? '⏳ ' : c.status === 'error' ? '⚠ ' : '') + c.text.replace(/\n/g, ' ');
  else label = m ? m.name : '(missing media)';
  d.append(el('div', { class: 'clip-label' }, label));
  if (c.fadeIn > 0) d.append(el('div', { class: 'fade fade-in', style: { width: t2x(c.fadeIn) + 'px' } }));
  if (c.fadeOut > 0) d.append(el('div', { class: 'fade fade-out', style: { width: t2x(c.fadeOut) + 'px' } }));
  d.append(el('div', { class: 'edge edge-l' }), el('div', { class: 'edge edge-r' }));
  return d;
}

function clipTitle(c, m) {
  const base = `${fmtTime(c.start)} – ${fmtTime(clipEnd(c))} (${c.duration.toFixed(2)} s)`;
  if (c.type === 'voice') return `${base}\n${c.voice} ×${c.speed}${c.error ? '\n' + c.error : ''}\n${c.text}`;
  if (c.type === 'text') return `${base}\n${c.text}`;
  return `${base}\n${m ? m.name : ''}`;
}

function thumbStrip(c, m) {
  const strip = el('div', { class: 'thumbs' });
  if (!m.thumbs) return strip;
  const tkey = m.id + '@' + (m.stamp || '');
  let th = thumbCache.get(tkey);
  if (!th) {
    const img = new Image();
    th = { img, n: m.kind === 'image' ? 1 : (m.thumbCount || 1), ready: false };
    img.onload = () => { th.ready = true; th.tw = img.naturalWidth / th.n; render(); };
    img.src = purl('/thumbs/' + stamped(m));
    thumbCache.set(tkey, th);
  }
  if (!th.ready) return strip;
  const h = TRACK_H.video - 2;
  const scale = h / th.img.naturalHeight;
  const tw = th.tw * scale;
  const width = t2x(c.duration);
  const count = Math.min(200, Math.ceil(width / tw));
  for (let i = 0; i < count; i++) {
    const srcT = m.kind === 'image' ? 0 : c.in + x2t(i * tw);
    const idx = m.kind === 'image' ? 0 : clamp(Math.floor(srcT / m.duration * th.n), 0, th.n - 1);
    strip.append(el('div', { class: 'thumb', style: {
      width: tw + 'px', backgroundImage: `url("${purl('/thumbs/' + stamped(m))}")`,
      backgroundSize: `${th.img.naturalWidth * scale}px ${h}px`,
      backgroundPosition: `${-idx * tw}px 0` } }));
  }
  return strip;
}

function waveform(c, m, h) {
  const cv = el('canvas', { class: 'wave' });
  const width = Math.min(8000, Math.max(1, Math.round(t2x(c.duration))));
  cv.width = width; cv.height = h - 2;
  const pkey = m.id + '@' + (m.stamp || '');
  const pk = peaksCache.get(pkey);
  if (!pk && m.peaks) {
    peaksCache.set(pkey, 'loading');
    fetch(purl('/peaks/' + stamped(m))).then(r => r.json()).then(j => { peaksCache.set(pkey, j); render(); }).catch(() => peaksCache.delete(pkey));
  }
  if (pk && pk !== 'loading') {
    const g = cv.getContext('2d');
    g.fillStyle = 'rgba(255,255,255,0.45)';
    const mid = cv.height / 2;
    const secPerPx = c.duration / width;
    for (let x = 0; x < width; x++) {
      const a = Math.floor((c.in + x * secPerPx) * pk.rate), b = Math.max(a + 1, Math.floor((c.in + (x + 1) * secPerPx) * pk.rate));
      let v = 0;
      for (let i = a; i < b && i < pk.peaks.length; i++) if (pk.peaks[i] > v) v = pk.peaks[i];
      const y = (v / 100) * mid;
      g.fillRect(x, mid - y, 1, Math.max(1, y * 2));
    }
  }
  return cv;
}

export function placePlayhead() {
  playheadEl.style.left = t2x(store.playhead) + 'px';
}

// Keep the playhead in view while playing.
export function follow() {
  const x = t2x(store.playhead);
  const v = scroller.scrollLeft, w = scroller.clientWidth;
  if (x > v + w - 40 || x < v) scroller.scrollLeft = Math.max(0, x - 60);
}

export function zoom(f, anchorT) {
  const anchor = anchorT ?? store.playhead;
  const screenX = t2x(anchor) - scroller.scrollLeft;
  store.pxPerSec = clamp(store.pxPerSec * f, 2, 600);
  render();
  scroller.scrollLeft = t2x(anchor) - screenX;
}

// ---------- interaction ----------

function laneAt(clientY) {
  for (const lane of lanes.children) {
    const r = lane.getBoundingClientRect();
    if (clientY >= r.top && clientY < r.bottom) return lane.dataset.track;
  }
  return null;
}

function timeAt(clientX) {
  const r = inner.getBoundingClientRect();
  return Math.max(0, x2t(clientX - r.left));
}

function snapPoints(exclude) {
  const pts = [0, store.playhead];
  for (const t of project().tracks) for (const c of t.clips) {
    if (exclude.has(c.id)) continue;
    pts.push(c.start, clipEnd(c));
  }
  return pts;
}

// Snap any of `edges` (times) to the nearest point; returns the time delta to apply.
function snapDelta(edges, pts) {
  if (!store.snap) return [0, null];
  const lim = x2t(8);
  let best = null;
  for (const e of edges) for (const p of pts) {
    const d = p - e;
    if (Math.abs(d) <= lim && (best === null || Math.abs(d) < Math.abs(best[0]))) best = [d, p];
  }
  return best || [0, null];
}

function showSnap(p) {
  snapLine.style.display = p === null ? 'none' : 'block';
  if (p !== null) snapLine.style.left = t2x(p) + 'px';
}

lanes.addEventListener('pointerdown', (e) => {
  if (e.button !== 0) return;
  const clipEl = e.target.closest('.clip');
  if (!clipEl) {
    // Empty space: clear selection and move the playhead.
    if (!e.shiftKey && !e.metaKey && !e.ctrlKey) { store.selection.clear(); emit({ type: 'selection' }); }
    setPlayhead(timeAt(e.clientX), 'timeline');
    seekWhilePlaying();
    return;
  }
  const id = clipEl.dataset.id;
  const [t, c] = findClip(id);
  if (!c) return;
  // Decide move vs trim before the selection change below re-renders the timeline
  // (which replaces clipEl, so it can't be measured afterwards).
  const r = clipEl.getBoundingClientRect();
  let mode = 'move';
  if (e.clientX - r.left <= EDGE && r.width > EDGE * 3) mode = 'left';
  else if (r.right - e.clientX <= EDGE && r.width > EDGE * 3) mode = 'right';
  const additive = e.shiftKey || e.metaKey || e.ctrlKey;
  if (additive) {
    store.selection.has(id) ? store.selection.delete(id) : store.selection.add(id);
  } else if (!store.selection.has(id)) {
    store.selection = new Set([id]);
  }
  emit({ type: 'selection' });
  if (additive && !store.selection.has(id)) return;

  const ids = mode === 'move' ? [...store.selection] : [id];
  drag = {
    mode, id, x0: e.clientX, t0: timeAt(e.clientX), moved: false, pointerId: e.pointerId,
    orig: new Map(ids.map(i => { const [tr, cl] = findClip(i); return [i, { start: cl.start, duration: cl.duration, in: cl.in, track: tr.id }]; })),
    targetTrack: t.id,
  };
  drag.pts = snapPoints(new Set(ids));
  lanes.setPointerCapture(e.pointerId);
  e.preventDefault();
});

lanes.addEventListener('pointermove', (e) => {
  const clipEl = e.target.closest?.('.clip');
  if (!drag) {
    // Cursor feedback for trim handles.
    if (clipEl) {
      const r = clipEl.getBoundingClientRect();
      const nearEdge = (e.clientX - r.left <= EDGE || r.right - e.clientX <= EDGE) && r.width > EDGE * 3;
      lanes.style.cursor = nearEdge ? 'ew-resize' : 'grab';
    } else lanes.style.cursor = '';
    return;
  }
  if (!drag.moved && Math.abs(e.clientX - drag.x0) < 3 && drag.mode === 'move' && !laneChanged(e)) return;
  drag.moved = true;
  store.drag = true;
  const dt = timeAt(e.clientX) - drag.t0;
  if (drag.mode === 'move') moveDrag(dt, e);
  else trimDrag(dt);
});

function laneChanged(e) {
  const l = laneAt(e.clientY);
  return l && l !== drag.targetTrack && drag.orig.size === 1;
}

function moveDrag(dt, e) {
  const origs = [...drag.orig.values()];
  const minStart = Math.min(...origs.map(o => o.start));
  dt = Math.max(dt, -minStart);
  const edges = origs.flatMap(o => [o.start + dt, o.start + o.duration + dt]);
  const [sd, sp] = snapDelta(edges, drag.pts);
  if (Math.min(...origs.map(o => o.start)) + dt + sd >= 0) dt += sd;
  showSnap(sd !== 0 || sp !== null ? sp : null);
  // Single clip may change to a compatible track.
  let dest = null;
  if (drag.orig.size === 1) {
    const [, c] = findClip(drag.id);
    const lane = laneAt(e.clientY);
    const kind = c.mediaId && media(c.mediaId)?.kind;
    if (lane && lane !== drag.orig.get(drag.id).track && ACCEPTS[lane]?.includes(kind)) dest = lane;
  }
  drag.dest = dest;
  for (const [id, o] of drag.orig) {
    const node = lanes.querySelector(`.clip[data-id="${id}"]`);
    if (!node) continue;
    node.style.left = t2x(o.start + dt) + 'px';
    if (dest) {
      const destLane = lanes.querySelector(`.tl-lane[data-track="${dest}"]`);
      if (node.parentElement !== destLane) destLane.append(node);
    } else {
      const home = lanes.querySelector(`.tl-lane[data-track="${o.track}"]`);
      if (node.parentElement !== home) home.append(node);
    }
  }
  drag.dt = dt;
}

function trimDrag(dt) {
  const o = drag.orig.get(drag.id);
  const [, c] = findClip(drag.id);
  const m = c.mediaId ? media(c.mediaId) : null;
  const limited = m && m.kind !== 'image';
  let start = o.start, dur = o.duration, inn = o.in;
  if (drag.mode === 'left') {
    let lo = -o.start;                          // can't go before 0
    if (limited) lo = Math.max(lo, -(o.in || 0)); // can't go before the media start
    dt = clamp(dt, lo, o.duration - MIN);
    const [sd, sp] = snapDelta([o.start + dt], drag.pts);
    if (sd && dt + sd >= lo && dt + sd <= o.duration - MIN) dt += sd;
    showSnap(sd ? sp : null);
    start = o.start + dt; dur = o.duration - dt;
    if (inn !== undefined) inn = Math.max(0, (o.in || 0) + dt);
  } else {
    let hi = Infinity;
    if (limited) hi = m.duration - (o.in || 0) - o.duration;
    dt = clamp(dt, MIN - o.duration, hi);
    const [sd, sp] = snapDelta([o.start + o.duration + dt], drag.pts);
    if (sd && dt + sd <= hi && o.duration + dt + sd >= MIN) dt += sd;
    showSnap(sd ? sp : null);
    dur = o.duration + dt;
  }
  // Longest the clip can be from its in-point (rounding to a frame mustn't pass the source end).
  drag.result = { start, duration: dur, in: inn, max: limited ? m.duration - (inn || 0) : Infinity };
  const node = lanes.querySelector(`.clip[data-id="${drag.id}"]`);
  node.style.left = t2x(start) + 'px';
  node.style.width = Math.max(2, t2x(dur)) + 'px';
}

lanes.addEventListener('pointerup', finishDrag);
lanes.addEventListener('pointercancel', finishDrag);

async function finishDrag() {
  if (!drag) return;
  const d = drag;
  drag = null;
  showSnap(null);
  if (!d.moved) { store.drag = false; render(); return; }
  let updates = [];
  if (d.mode === 'move') {
    for (const [id, o] of d.orig) {
      const patch = { start: Math.round((o.start + d.dt) * 1000) / 1000 };
      if (d.dest && id === d.id) patch.track = d.dest;
      updates.push({ clipId: id, patch });
    }
    // Apply locally so the release doesn't flicker back.
    for (const u of updates) { const [, c] = findClip(u.clipId); c.start = u.patch.start; }
  } else if (d.result) {
    const r = d.result;
    const patch = { start: round(r.start), duration: Math.min(round(r.duration), Math.floor(r.max * 10000) / 10000) };
    if (r.in !== undefined) patch.in = round(r.in);
    updates.push({ clipId: d.id, patch });
    const [, c] = findClip(d.id); Object.assign(c, patch);
  }
  store.drag = false;
  render();
  if (updates.length) await op('update_clips', { updates });
}

const round = toFrame;

// Ruler: click / drag to scrub.
ruler.addEventListener('pointerdown', (e) => {
  ruler.setPointerCapture(e.pointerId);
  const move = (ev) => { setPlayhead(timeAt(ev.clientX), 'timeline'); seekWhilePlaying(); };
  move(e);
  ruler.onpointermove = move;
  ruler.onpointerup = () => { ruler.onpointermove = null; };
});

// Ctrl/Cmd + wheel zooms around the cursor; plain wheel scrolls.
scroller.addEventListener('wheel', (e) => {
  if (e.ctrlKey || e.metaKey) {
    e.preventDefault();
    zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15, timeAt(e.clientX));
  } else if (Math.abs(e.deltaY) > Math.abs(e.deltaX) && !e.shiftKey) {
    // Vertical wheel scrolls horizontally: the timeline is wide, not tall.
    scroller.scrollLeft += e.deltaY;
    e.preventDefault();
  }
}, { passive: false });

// Keep headers aligned when the lanes scroll vertically.
scroller.addEventListener('scroll', () => { headers.scrollTop = scroller.scrollTop; });

// Drop media from the media panel onto a lane.
lanes.addEventListener('dragover', (e) => {
  if (e.dataTransfer.types.includes('application/x-tm-media')) { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; }
});
lanes.addEventListener('drop', async (e) => {
  const mid = e.dataTransfer.getData('application/x-tm-media');
  if (!mid) return;
  e.preventDefault();
  const m = media(mid);
  let lane = laneAt(e.clientY);
  if (!lane || !ACCEPTS[lane]?.includes(m.kind)) lane = m.kind === 'audio' ? 'audio' : 'video';
  let start = timeAt(e.clientX);
  if (store.snap) {
    const [sd] = snapDelta([start], snapPoints(new Set()));
    start += sd;
  }
  const c = await op('add_clip', { mediaId: mid, track: lane, start: round(start) });
  if (c) { store.selection = new Set([c.id]); emit({ type: 'selection' }); }
});

window.addEventListener('resize', () => render());
export { TRACK_H, HEADER_W };
