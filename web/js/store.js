// Shared client state, server API and small helpers.

export const store = {
  key: new URLSearchParams(location.search).get('project'),  // this window's project folder
  state: null,          // last state from the server: {project, rev, duration, canUndo, canRedo, jobs, folder}
  selection: new Set(), // selected clip ids
  playhead: 0,
  playing: false,
  pxPerSec: 60,
  snap: true,
  clipboard: null,      // [{...clip, track}]
  voices: [],
  defaultVoice: 'af_heart',
  jobs: new Map(),
  dragging: false,      // true while a timeline drag is in progress (defers re-render)
  listeners: new Set(),
};

export function onChange(fn) { store.listeners.add(fn); }
export function emit(what) { for (const fn of store.listeners) fn(what); }

export const project = () => store.state?.project;
export const duration = () => store.state?.duration || 0;

export function findClip(id) {
  for (const t of project().tracks) for (const c of t.clips) if (c.id === id) return [t, c];
  return [null, null];
}
export const track = (id) => project().tracks.find(t => t.id === id);
export const media = (id) => project().media[id];

// A server URL for this window's project.
export function purl(path) {
  return path + (path.includes('?') ? '&' : '?') + 'project=' + encodeURIComponent(store.key || '');
}

async function req(method, url, body, raw) {
  url = purl(url);
  const opts = { method, headers: { 'X-TM': '1' } };
  if (raw) { opts.body = raw; opts.headers['Content-Type'] = 'application/octet-stream'; }
  else if (body !== undefined) { opts.body = JSON.stringify(body); opts.headers['Content-Type'] = 'application/json'; }
  const r = await fetch(url, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) { const e = new Error(data.error || r.statusText); e.status = r.status; throw e; }
  return data;
}
export const api = {
  get: (url) => req('GET', url),
  post: (url, body) => req('POST', url, body ?? {}),
  upload: (file) => req('POST', '/api/upload?name=' + encodeURIComponent(file.name), undefined, file),
};

// Run an edit operation; errors are shown as a toast.
export async function op(name, args = {}) {
  try {
    const r = await api.post('/api/op', { op: name, args });
    return r.result;
  } catch (e) {
    toast(e.message, true);
    emit({ type: 'rejected' });  // put edited fields back to the real values
    return null;
  }
}

export function toast(msg, error = false) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.className = 'toast show' + (error ? ' error' : '');
  clearTimeout(toast._t);
  toast._t = setTimeout(() => (el.className = 'toast'), error ? 5000 : 2500);
}

export function fmtTime(t, frames = true) {
  t = Math.max(0, t || 0);
  const m = Math.floor(t / 60), s = Math.floor(t % 60);
  const base = `${m}:${String(s).padStart(2, '0')}`;
  if (!frames) return base;
  return base + '.' + String(Math.floor((t % 1) * 100)).padStart(2, '0');
}

// Round a time to the nearest frame boundary.
export function toFrame(t) {
  const fps = project()?.fps || 30;
  return Math.round(Math.round(t * fps) / fps * 10000) / 10000;
}

export function setPlayhead(t, from) {
  if (from !== 'player') t = toFrame(t);
  store.playhead = Math.max(0, Math.min(t, Math.max(duration(), 0)));
  emit({ type: 'playhead', from });
}

export function clipEnd(c) { return c.start + c.duration; }

export function fadeAt(c, t) {
  const local = t - c.start;
  let f = 1;
  if (c.fadeIn > 0) f = Math.min(f, local / c.fadeIn);
  if (c.fadeOut > 0) f = Math.min(f, (c.duration - local) / c.fadeOut);
  return Math.max(0, Math.min(1, f));
}

// Same ducking curve as the export (render.py duck_expr).
export function duckAt(t) {
  const p = project(), music = track('music'), voice = track('voice');
  if (!music.duck || voice.muted) return 1;
  const r = 0.3;
  let m = 0;
  for (const c of voice.clips) {
    if (!c.mediaId) continue;
    const a = c.start, b = clipEnd(c);
    const w = Math.min(clamp((t - (a - r)) / r, 0, 1), clamp((b + r - t) / r, 0, 1));
    if (w > m) m = w;
  }
  return 1 - (1 - (music.duckLevel ?? 0.35)) * m;
}

export const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

const MAC = /Mac|iPhone|iPad/.test(navigator.platform);
// Shortcut labels are written the Mac way; elsewhere ⌘ is Ctrl and ⇧ is Shift.
export const keys = (s) => MAC ? s
  : s.replace(/⇧⌘/g, 'Ctrl+Shift+').replace(/⌘ \+ /g, 'Ctrl + ').replace(/⌘↵/g, 'Ctrl+Enter').replace(/⌘/g, 'Ctrl+').replace(/⇧/g, 'Shift');

export function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === 'class') e.className = v;
    else if (k === 'style' && typeof v === 'object') Object.assign(e.style, v);
    else if (k.startsWith('on')) e.addEventListener(k.slice(2), v);
    else if (v === true) e.setAttribute(k, '');
    else if (v !== false && v != null) e.setAttribute(k, v);
  }
  for (const c of children.flat()) if (c != null) e.append(c.nodeType ? c : document.createTextNode(c));
  return e;
}
