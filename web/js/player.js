// Preview: composites the video track and text overlays on a canvas and mixes
// every audio source through Web Audio, following the timeline clock.
import { store, purl, project, track, media, duration, fadeAt, duckAt, clipEnd, setPlayhead, emit, findClip, op } from './store.js';

const canvas = document.getElementById('preview');
const ctx2d = canvas.getContext('2d');
let actx = null;               // AudioContext, created on first play (needs a user gesture)
const sources = new Map();     // key -> {el, gain, kind}
const images = new Map();      // mediaId@stamp -> HTMLImageElement
const textImgs = new Map();    // clipId -> {key, img, w, h}
let wallStart = 0, tStart = 0;
let textDrag = null;
const held = document.createElement('canvas');   // last video frame drawn
const heldCtx = held.getContext('2d');
let heldValid = false;

const AUDIO_TRACKS = ['video', 'voice', 'audio', 'music'];

function activeClip(t, time, fps) {
  // Use whole-frame video boundaries like the export, while audio stays
  // continuous. The margin accounts for frame times stored to four decimals.
  const pos = fps ? Math.floor((time + 0.00005) * fps) : time;
  let found = null;
  for (const c of t.clips) {
    const start = fps ? Math.round(c.start * fps) : c.start;
    const end = fps ? Math.round(clipEnd(c) * fps) : clipEnd(c);
    if (start <= pos && pos < end) found = c;
  }
  return found;
}

// Video-track clips each get their own element, so a cut back into the same
// file (or to a new one) is already seeked and decoded when playback gets
// there; one element per file had to seek at the cut and showed black.
// Audio-only tracks keep one element per file.
function sourceKey(trackId, c) {
  return trackId === 'video' ? 'video:' + c.id : trackId + ':' + c.mediaId;
}

// The address of a media file's preview: changes when the proxy is ready and
// when the file is replaced on disk, so the browser never plays a stale copy.
function mediaSrc(m) {
  return purl('/media/' + m.id + '?v=' + (m.proxy ? 1 : 0) + '-' + (m.stamp || ''));
}

function sourceFor(trackId, mediaId, key = trackId + ':' + mediaId) {
  let s = sources.get(key);
  if (s) return s;
  const m = media(mediaId);
  if (!m) return null;
  const isVideo = trackId === 'video' && m.kind === 'video';
  const e = document.createElement(isVideo ? 'video' : 'audio');
  e.preload = 'auto';
  e.playsInline = true;
  e.crossOrigin = 'anonymous';
  const src = mediaSrc(m);
  e.src = src;
  s = { el: e, gain: null, src, mediaId };
  sources.set(key, s);
  connect(s);
  return s;
}

function connect(s) {
  if (!actx || s.gain) return;
  const node = actx.createMediaElementSource(s.el);
  s.gain = actx.createGain();
  s.gain.gain.value = 0;
  node.connect(s.gain).connect(actx.destination);
}

function ensureAudio() {
  if (!actx) {
    actx = new AudioContext();
    for (const s of sources.values()) connect(s);
  }
  if (actx.state === 'suspended') actx.resume();
}

function imageFor(mediaId) {
  const m = media(mediaId);
  const key = mediaId + '@' + (m?.stamp || '');
  let img = images.get(key);
  if (!img) { img = new Image(); img.src = purl('/media/' + mediaId + '?v=' + (m?.stamp || '')); images.set(key, img); }
  return img;
}

// Top-left of a text box: centred on style x/y, kept inside the frame (as textimg.position).
function textBox(c, w, h, W, H) {
  let x = Math.round(c.style.x * W - w / 2), y = Math.round(c.style.y * H - h / 2);
  x = w <= W ? Math.max(0, Math.min(x, W - w)) : Math.floor((W - w) / 2);
  y = h <= H ? Math.max(0, Math.min(y, H - h)) : Math.floor((H - h) / 2);
  return [x, y];
}

function textKey(c) {
  const { x, y, ...rest } = c.style;
  return JSON.stringify([c.text, rest, project().width, project().height]);
}

function textImageFor(c) {
  const key = textKey(c);
  let t = textImgs.get(c.id);
  if (t && t.key === key) return t.ready ? t : (t.prev || null);
  const img = new Image();
  const entry = { key, img, ready: false, prev: t?.ready ? t : t?.prev };
  img.onload = () => { entry.ready = true; entry.prev = null; };
  img.src = purl(`/textimg/${c.id}?k=${encodeURIComponent(key).length}-${Date.now()}`);
  textImgs.set(c.id, entry);
  return entry.prev || null;
}

// When a proxy finishes, or a file is replaced on disk, switch elements over.
export function refreshSources() {
  for (const [key, s] of sources) {
    const m = media(s.mediaId);
    if (!m) continue;
    const src = mediaSrc(m);
    if (src !== s.src) {
      const t = s.el.currentTime;
      s.src = src;
      s.el.src = src;
      s.el.currentTime = t;
    }
  }
}

export function play() {
  if (store.playing) return;
  ensureAudio();
  if (store.playhead >= duration() - 0.01) setPlayhead(0);
  store.playing = true;
  tStart = store.playhead;
  wallStart = performance.now();
  emit({ type: 'playing' });
}

export function pause() {
  if (!store.playing) return;
  store.playing = false;
  for (const s of sources.values()) s.el.pause();
  emit({ type: 'playing' });
}

export const toggle = () => (store.playing ? pause() : play());

// Seeking while playing restarts the clock from the new position.
export function seekWhilePlaying() {
  if (store.playing) { tStart = store.playhead; wallStart = performance.now(); }
}

function sync(t) {
  const p = project();
  const want = new Map();   // key -> {clip, track}
  const keep = new Set();   // video element keys to keep alive (active + next)
  for (const tid of AUDIO_TRACKS) {
    const tr = track(tid);
    const c = activeClip(tr, t, tid === 'video' ? p.fps : undefined);
    if (c && c.mediaId && media(c.mediaId) && media(c.mediaId).kind !== 'image') {
      want.set(sourceKey(tid, c), { c, tr });
    }
    // Pre-load the next clip so cuts are clean: its element is created and
    // parked on its first frame before the cut. Video clips look further ahead
    // because seeking a proxy and decoding the first frame takes a moment.
    const ahead = tid === 'video' ? 2.0 : 1.0;
    const next = tr.clips
      .filter(n => n.start > t && n.start - t < ahead && n.mediaId && media(n.mediaId)?.kind !== 'image')
      .sort((a, b) => a.start - b.start)[0];
    if (next && (store.playing || tid === 'video')) {
      const key = sourceKey(tid, next);
      const s = sourceFor(tid, next.mediaId, key);
      if (tid === 'video') keep.add(key);
      if (s && !want.has(key) && s.el.paused && Math.abs(s.el.currentTime - next.in) > 0.05 && !s.el.seeking) {
        s.el.currentTime = next.in;
      }
    }
  }
  for (const [key, w] of want) { sourceFor(w.tr.id, w.c.mediaId, key); if (w.tr.id === 'video') keep.add(key); }
  for (const [key, s] of sources) {
    const w = want.get(key);
    if (!w) {
      if (!s.el.paused) s.el.pause();
      if (s.gain) s.gain.gain.value = 0;
      // Drop video elements of clips that are neither playing nor next, so a
      // long timeline does not keep dozens of decoders alive.
      if (key.startsWith('video:') && !keep.has(key)) {
        s.el.removeAttribute('src');
        s.el.load();
        sources.delete(key);
      }
      continue;
    }
    const { c, tr } = w;
    let expected = c.in + (t - c.start);
    const isVideoEl = s.el.tagName === 'VIDEO';
    // Screen recordings often stop having frames before the file ends (nothing
    // changed on screen). Past the last frame, hold it, like the export does.
    const last = Number.isFinite(s.el.duration) ? s.el.duration - 0.04 : Infinity;
    if (expected >= last) {
      if (!s.el.paused) s.el.pause();
      if (Math.abs(s.el.currentTime - last) > 0.05 && !s.el.seeking) s.el.currentTime = last;
    } else if (store.playing) {
      if (s.el.paused) {
        if (Math.abs(s.el.currentTime - expected) > 0.05) s.el.currentTime = expected;
        s.el.play().catch(() => {});
      } else if (Math.abs(s.el.currentTime - expected) > 0.3) {
        s.el.currentTime = expected;
      }
    } else {
      if (!s.el.paused) s.el.pause();
      if (isVideoEl && Math.abs(s.el.currentTime - expected) > 0.02 && !s.el.seeking) s.el.currentTime = expected;
    }
    if (s.gain) {
      const m = media(c.mediaId);
      let g = (tr.muted || (tr.id === 'video' && !m.hasAudio)) ? 0 : (c.volume ?? 1) * (tr.volume ?? 1) * fadeAt(c, t);
      if (tr.id === 'music') g *= duckAt(t);
      s.gain.gain.setTargetAtTime(store.playing ? g : 0, actx.currentTime, 0.015);
    }
  }
}

function fit(sw, sh, W, H) {
  const k = Math.min(W / sw, H / sh);
  const w = sw * k, h = sh * k;
  return [(W - w) / 2, (H - h) / 2, w, h];
}

function draw(t) {
  const p = project();
  if (canvas.width !== p.width || canvas.height !== p.height) {
    canvas.width = p.width; canvas.height = p.height;
  }
  const W = p.width, H = p.height;
  const vt = track('video');
  const vc = activeClip(vt, t, p.fps);
  // Start loading incoming stills before playback reaches the cut.
  for (const c of vt.clips) {
    if (c.start > t && c.start - t <= 1 && media(c.mediaId)?.kind === 'image') {
      imageFor(c.mediaId);
    }
  }
  const still = vc && media(vc.mediaId)?.kind === 'image' ? imageFor(vc.mediaId) : null;
  // A pending still must not clear the previous preview frame. An empty
  // timeline region or a failed image load still draws the black background.
  if (still && !still.complete) return;
  ctx2d.globalAlpha = 1;
  ctx2d.fillStyle = '#000';
  ctx2d.fillRect(0, 0, W, H);

  if (vc && media(vc.mediaId)) {
    let src = null, sw = 0, sh = 0;
    if (still) {
      if (still.naturalWidth) { src = still; sw = still.naturalWidth; sh = still.naturalHeight; }
    } else {
      const s = sourceFor('video', vc.mediaId, sourceKey('video', vc));
      if (s && s.el.readyState >= 2 && s.el.videoWidth) {
        src = s.el; sw = s.el.videoWidth; sh = s.el.videoHeight;
        // Remember the last frame shown, at canvas size.
        if (held.width !== W || held.height !== H) { held.width = W; held.height = H; }
        heldCtx.fillStyle = '#000';
        heldCtx.fillRect(0, 0, W, H);
        heldCtx.drawImage(src, ...fit(sw, sh, W, H));
        heldValid = true;
      } else if (heldValid && held.width === W && held.height === H) {
        // The clip's element is still seeking or decoding (a cut playback
        // reached before its first frame was ready): hold the previous frame
        // for those few milliseconds instead of flashing black.
        src = held; sw = W; sh = H;
      }
    }
    if (src && sw) {
      ctx2d.drawImage(src, ...fit(sw, sh, W, H));
      const f = fadeAt(vc, t);
      if (f < 1) { ctx2d.globalAlpha = 1 - f; ctx2d.fillRect(0, 0, W, H); ctx2d.globalAlpha = 1; }
    }
  }

  const tt = track('text');
  if (!tt.muted) {
    for (const c of tt.clips) {
      if (!(c.start <= t && t < clipEnd(c))) continue;
      const ti = textImageFor(c);
      if (!ti) continue;
      const w = ti.img.naturalWidth, h = ti.img.naturalHeight;
      ctx2d.globalAlpha = fadeAt(c, t);
      const [x, y] = textBox(c, w, h, W, H);
      ctx2d.drawImage(ti.img, x, y);
      if (store.selection.has(c.id) && !store.playing) {
        ctx2d.globalAlpha = 1;
        ctx2d.strokeStyle = '#4da3ff';
        ctx2d.lineWidth = Math.max(2, W / 640);
        ctx2d.setLineDash([12, 8]);
        ctx2d.strokeRect(x - 4, y - 4, w + 8, h + 8);
        ctx2d.setLineDash([]);
      }
    }
    ctx2d.globalAlpha = 1;
  }
}

function frame() {
  if (store.state) {
    if (store.playing) {
      const t = tStart + (performance.now() - wallStart) / 1000;
      if (t >= duration()) { setPlayhead(duration(), 'player'); pause(); }
      else setPlayhead(t, 'player');
    }
    sync(store.playhead);
    draw(store.playhead);
  }
  requestAnimationFrame(frame);
}
requestAnimationFrame(frame);

// ---- drag text overlays on the preview ----

function canvasPoint(e) {
  const r = canvas.getBoundingClientRect();
  const p = project();
  // The canvas keeps its aspect ratio inside its box (object-fit: contain).
  const [ox, oy, w, h] = fit(p.width, p.height, r.width, r.height);
  return [((e.clientX - r.left - ox) / w) * p.width, ((e.clientY - r.top - oy) / h) * p.height];
}

canvas.addEventListener('pointerdown', (e) => {
  if (!store.state) return;
  const [x, y] = canvasPoint(e);
  const p = project(), t = store.playhead;
  const hits = track('text').clips.filter(c => c.start <= t && t < clipEnd(c));
  for (const c of hits.reverse()) {
    const ti = textImgs.get(c.id);
    const img = ti?.ready ? ti.img : ti?.prev?.img;
    if (!img) continue;
    const w = img.naturalWidth, h = img.naturalHeight;
    const [bx, by] = textBox(c, w, h, p.width, p.height);
    if (x >= bx && x <= bx + w && y >= by && y <= by + h) {
      store.selection = new Set([c.id]);
      emit({ type: 'selection' });
      // Drag from where the box is drawn, so a box held against an edge moves at once.
      textDrag = { id: c.id, dx: x - (bx + w / 2), dy: y - (by + h / 2), w, h, moved: false };
      canvas.setPointerCapture(e.pointerId);
      e.preventDefault();
      return;
    }
  }
});

canvas.addEventListener('pointermove', (e) => {
  if (!textDrag) return;
  const [x, y] = canvasPoint(e);
  const [, c] = findClip(textDrag.id);
  if (!c) return;
  const p = project();
  // Keep the centre where the box stays fully in frame, so x/y match what's shown.
  const hw = Math.min(0.5, textDrag.w / 2 / p.width), hh = Math.min(0.5, textDrag.h / 2 / p.height);
  let nx = Math.max(hw, Math.min(1 - hw, (x - textDrag.dx) / p.width));
  let ny = Math.max(hh, Math.min(1 - hh, (y - textDrag.dy) / p.height));
  // Snap to the horizontal centre.
  if (Math.abs(nx - 0.5) < 0.012) nx = 0.5;
  c.style.x = Math.round(nx * 1000) / 1000;
  c.style.y = Math.round(ny * 1000) / 1000;
  textDrag.moved = true;
  emit({ type: 'local-edit', id: c.id });
});

canvas.addEventListener('pointerup', () => {
  if (!textDrag) return;
  const d = textDrag;
  textDrag = null;
  const [, c] = findClip(d.id);
  if (d.moved && c) op('update_clip', { clipId: c.id, patch: { style: { x: c.style.x, y: c.style.y } } });
});

// For debugging from the browser console.
window.tmDebug = () => ({
  audio: actx?.state,
  sources: [...sources].map(([k, s]) => ({ key: k, paused: s.el.paused, time: +s.el.currentTime.toFixed(2), gain: s.gain ? +s.gain.gain.value.toFixed(3) : null })),
});
