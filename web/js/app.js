import { store, keys, purl, onChange, emit, project, media, duration, findClip, track, api, op, toast, fmtTime, el, setPlayhead, clipEnd, toFrame } from './store.js';
import * as player from './player.js';
import * as timeline from './timeline.js';
import * as inspector from './inspector.js';
import { voiceSelect } from './inspector.js';

const $ = (id) => document.getElementById(id);
for (const id of ['undo', 'redo']) $(id).title = keys($(id).title);

// ---------- live state from the server ----------

function connect() {
  const es = new EventSource(purl('/api/events'));
  es.onmessage = (ev) => {
    const msg = JSON.parse(ev.data);
    if (msg.type === 'state') applyState(msg);
    else if (msg.type === 'job') applyJob(msg.job);
  };
  es.onerror = () => {
    $('conn').classList.add('show');
    es.close();
    // A project that no longer exists: go to the most recent one instead.
    api.get('/api/state').then(() => setTimeout(connect, 1500), (e) => {
      if (e.status === 400) location.replace('/'); else setTimeout(connect, 1500);
    });
  };
  es.onopen = () => $('conn').classList.remove('show');
}

let lastFolder = null;
function applyState(s) {
  const prevRev = store.state?.rev;
  if (store.state && s.rev === prevRev && s.folder === store.state.folder) return;
  const switched = s.folder !== lastFolder;
  lastFolder = s.folder;
  store.state = s;
  for (const j of s.jobs || []) store.jobs.set(j.id, j);
  // Drop selected ids that no longer exist.
  for (const id of [...store.selection]) if (!findClip(id)[1]) store.selection.delete(id);
  if (switched) { store.selection.clear(); setPlayhead(0); }
  if (store.playhead > duration()) setPlayhead(duration());
  emit({ type: 'state', switched });
}

function applyJob(j) {
  store.jobs.set(j.id, j);
  if (j.status === 'error' && j.kind !== 'render') toast(`${j.label}: ${j.error}`, true);
  if (j.status !== 'running') setTimeout(() => { store.jobs.delete(j.id); renderJobs(); }, j.kind === 'render' ? 600000 : 4000);
  renderJobs();
  if (j.kind === 'render') renderExport();
}

// ---------- rendering ----------

onChange((ev) => {
  switch (ev.type) {
    case 'state':
      renderTop(); renderMedia(); timeline.render(); inspector.render(ev.switched); player.refreshSources();
      break;
    case 'selection':
      timeline.render(); inspector.render(true);
      break;
    case 'rejected':
      timeline.render(); inspector.render(true);
      break;
    case 'local-edit':
      inspector.render();
      break;
    case 'playhead':
      timeline.placePlayhead();
      if (store.playing) timeline.follow();
      $('time').textContent = `${fmtTime(store.playhead)} / ${fmtTime(duration())}`;
      break;
    case 'playing':
      $('play').textContent = store.playing ? '❚❚' : '▶';
      $('play').title = store.playing ? 'Pause (Space)' : 'Play (Space)';
      break;
  }
});

function renderTop() {
  const s = store.state;
  $('project-name').textContent = s.project.name;
  $('undo').disabled = !s.canUndo;
  $('redo').disabled = !s.canRedo;
  $('time').textContent = `${fmtTime(store.playhead)} / ${fmtTime(duration())}`;
  document.title = `${s.project.name} – Tutorial Maker`;
}

function renderMedia() {
  const list = $('media-list');
  list.textContent = '';
  const items = Object.values(project().media).filter(m => !m.generated);
  if (!items.length) {
    list.append(el('div', { class: 'empty' }, 'Import screen recordings, music or audio with the Import button, or drop files here.'));
    return;
  }
  const uses = new Map();
  for (const t of project().tracks) for (const c of t.clips) if (c.mediaId) uses.set(c.mediaId, (uses.get(c.mediaId) || 0) + 1);
  for (const m of items) {
    const n = uses.get(m.id) || 0;
    const icon = m.kind === 'video' ? '🎬' : m.kind === 'image' ? '🖼' : '🎵';
    const busy = (m.kind === 'video' && !m.proxy) ? el('span', { class: 'badge', title: 'Making a preview copy for smooth scrubbing' }, 'preparing') : null;
    const thumb = m.thumbs ? el('div', { class: 'mthumb', style: { backgroundImage: `url("${purl('/thumbs/' + m.id + '?v=' + (m.stamp || ''))}")`,
      backgroundSize: m.kind === 'image' ? 'cover' : `${(m.thumbCount || 1) * 100}% 100%` } }) : el('div', { class: 'mthumb icon' }, icon);
    const item = el('div', { class: 'media-item', draggable: 'true', title: `${m.path}\nDrag onto the timeline, or double-click to add at the end.`,
      ondragstart: (e) => { e.dataTransfer.setData('application/x-tm-media', m.id); e.dataTransfer.effectAllowed = 'copy'; },
      ondblclick: () => addMediaAtEnd(m) },
      thumb,
      el('div', { class: 'minfo' },
        el('div', { class: 'mname' }, m.name),
        el('div', { class: 'mmeta' }, m.kind === 'image' ? 'image' : fmtTime(m.duration, false), m.width ? ` · ${m.width}×${m.height}` : '', busy)),
      el('button', { class: 'icon small add', title: m.kind === 'audio' ? 'Add to the music track' : 'Add to the end of the video track',
        onclick: () => addMediaAtEnd(m) }, '+'),
      el('button', { class: 'icon small remove', disabled: n > 0,
        title: n ? `Used by ${n === 1 ? '1 clip; delete it' : `${n} clips; delete them`} first to remove this file` : 'Remove from the project (the file stays on disk)',
        onclick: () => removeMedia(m) }, '×'));
    list.append(item);
  }
}

async function removeMedia(m) {
  if (!confirm(`Remove ${m.name} from this project?\n\nThe file stays on disk. This can't be undone, but you can import it again.`)) return;
  await op('remove_media', { mediaIds: [m.id] });
}

async function addMediaAtEnd(m) {
  const trackId = m.kind === 'audio' ? (track('music').clips.length ? 'audio' : 'music') : 'video';
  const c = await op('add_clip', { mediaId: m.id, track: trackId, start: trackId === 'video' ? undefined : store.playhead });
  if (c) { store.selection = new Set([c.id]); emit({ type: 'selection' }); }
}

const jobsEl = () => $('jobs');
function renderJobs() {
  const running = [...store.jobs.values()].filter(j => j.status === 'running' && j.kind !== 'render');
  const box = jobsEl();
  box.textContent = '';
  for (const j of running.slice(0, 3)) {
    box.append(el('span', { class: 'job' }, el('span', { class: 'spinner' }), j.label,
      j.progress > 0 ? ` ${Math.round(j.progress * 100)}%` : ''));
  }
  if (running.length > 3) box.append(el('span', { class: 'job' }, `+${running.length - 3} more`));
}

// ---------- actions ----------

async function importFiles() {
  $('import').disabled = true;
  try {
    const r = await api.post('/api/pick');
    for (const e of r.errors || []) toast(e, true);
    if (r.media?.length) toast(`Imported ${r.media.length} file${r.media.length > 1 ? 's' : ''}`);
  } catch (e) { toast(e.message, true); }
  finally { $('import').disabled = false; }
}

async function uploadFiles(files) {
  for (const f of files) {
    toast(`Copying ${f.name}…`);
    try {
      const r = await api.upload(f);
      for (const e of r.errors || []) toast(e, true);
    } catch (e) { toast(e.message, true); }
  }
}

async function addText() {
  const c = await op('add_text', { text: 'Your text here', start: round(store.playhead), duration: 4 });
  if (c) { store.selection = new Set([c.id]); emit({ type: 'selection' }); focusFirst(); }
}

function focusFirst() {
  setTimeout(() => { const ta = $('inspector').querySelector('textarea'); if (ta) { ta.focus(); ta.select(); } }, 50);
}

function split() {
  const ids = [...store.selection].filter(id => { const [, c] = findClip(id); return c && c.start < store.playhead && store.playhead < clipEnd(c); });
  op('split', { time: round(store.playhead), clipIds: ids.length ? ids : undefined });
}

function del() {
  if (!store.selection.size) return;
  op('delete', { clipIds: [...store.selection] });
  store.selection.clear();
  emit({ type: 'selection' });
}

function copy() {
  if (!store.selection.size) return false;
  store.clipboard = [...store.selection].map(id => { const [t, c] = findClip(id); return { ...structuredClone(c), track: t.id }; });
  toast(`Copied ${store.clipboard.length} clip${store.clipboard.length > 1 ? 's' : ''}`);
  return true;
}

async function paste(at = store.playhead) {
  if (!store.clipboard) return;
  const r = await op('paste', { clips: store.clipboard, time: round(at) });
  if (r) { store.selection = new Set(r.map(c => c.id)); emit({ type: 'selection' }); }
}

async function duplicate() {
  if (!copy()) return;
  const end = Math.max(...store.clipboard.map(c => c.start + c.duration));
  await paste(end);
}

const round = toFrame;

function stepFrames(n) {
  player.pause();
  const fps = project().fps;
  setPlayhead(Math.round((store.playhead + n / fps) * fps) / fps);
}

// ---------- dialogs ----------

function modal(title, body, buttons) {
  const back = el('div', { class: 'modal-back', onclick: (e) => { if (e.target === back) close(); } });
  const close = () => back.remove();
  const box = el('div', { class: 'modal' }, el('h2', {}, title), body,
    el('div', { class: 'modal-buttons' }, ...buttons.map(([label, fn, cls]) =>
      el('button', { class: cls || '', onclick: async () => { if ((await fn?.()) !== false) close(); } }, label))));
  back.append(box);
  document.body.append(back);
  back.addEventListener('keydown', (e) => { if (e.key === 'Escape') close(); e.stopPropagation(); });
  setTimeout(() => box.querySelector('textarea, input')?.focus(), 30);
  return { close, box };
}

function voiceDialog() {
  const ta = el('textarea', { rows: 7, placeholder: 'What should be said here?\n\nBlank lines add a short pause; [pause 2] adds two seconds.' });
  let voice = localStorage.getItem('tm.voice') || store.defaultVoice;
  if (!store.voices.includes(voice)) voice = store.defaultVoice;
  const speed = el('input', { type: 'number', min: 0.5, max: 2, step: 0.05, value: localStorage.getItem('tm.speed') || 1 });
  const sel = voiceSelect(voice, v => (voice = v));
  const body = el('div', {},
    ta,
    el('div', { class: 'row2' },
      el('label', { class: 'field' }, el('span', {}, 'Voice'), sel),
      el('label', { class: 'field' }, el('span', {}, 'Speed'), speed)),
    el('p', { class: 'hint' }, `Added at ${fmtTime(store.playhead)} on the voiceover track.`));
  const add = async () => {
    if (!ta.value.trim()) { toast('Type what should be said', true); return false; }
    localStorage.setItem('tm.voice', voice);
    localStorage.setItem('tm.speed', speed.value);
    const c = await op('add_voiceover', { text: ta.value, start: round(store.playhead), voice, speed: +speed.value });
    if (c) { store.selection = new Set([c.id]); emit({ type: 'selection' }); }
  };
  ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); add().then(r => r !== false && m.close()); } });
  const m = modal('Add voiceover', body, [['Cancel'], [keys('Add (⌘↵)'), add, 'primary']]);
}

// Each window shows the project named in its URL, so several can be open at once.
async function openProject(folder, newWindow = false) {
  try { await api.post('/api/project/open', { folder }); } catch (e) { toast(e.message, true); return; }
  const url = '/?project=' + encodeURIComponent(folder);
  if (newWindow) window.open(url, '_blank');
  else if (folder !== store.key) location.href = url;
}

async function projectsDialog() {
  const r = await api.get('/api/projects');
  const name = el('input', { placeholder: 'New project name' });
  const res = el('select', {}, ...[['1920x1080', '1920×1080'], ['1280x720', '1280×720'], ['2560x1440', '2560×1440'], ['1080x1920', '1080×1920 vertical']]
    .map(([v, l]) => el('option', { value: v }, l)));
  const open = new Set(r.open);
  const list = el('div', { class: 'project-list' }, ...r.projects.map(p => {
    const here = p.folder === store.key;
    return el('div', { class: 'project-row' + (here ? ' current' : '') },
      el('button', { class: 'ghost project-open', title: 'Open in this window',
        onclick: () => openProject(p.folder) },
        el('span', {}, p.folder),
        el('small', {}, (open.has(p.folder) && !here ? 'open · ' : '') + new Date(p.modified * 1000).toLocaleString())),
      el('button', { class: 'ghost', title: 'Open in a new window', onclick: () => openProject(p.folder, true) }, '↗'));
  }));
  const body = el('div', {},
    el('h4', {}, 'Open'), list,
    el('h4', {}, 'New project'),
    el('div', { class: 'row2' }, name, res),
    el('p', { class: 'hint' }, `Projects are saved automatically in ${r.root}`));
  const create = async () => {
    const [w, h] = res.value.split('x').map(Number);
    try {
      const s = await api.post('/api/project/new', { name: name.value || 'Untitled', width: w, height: h });
      openProject(s.key);
    } catch (e) { toast(e.message, true); }
  };
  const m = modal('Projects', body, [['Close'], ['Create', create, 'primary']]);
}

let exportBox = null;
function exportDialog() {
  if (duration() <= 0) { toast('The timeline is empty', true); return; }
  const out = el('input', { placeholder: 'A file name (saved in the project’s exports folder) or a full path', style: { width: '100%' } });
  const status = el('div', { class: 'export-status' });
  const body = el('div', {},
    el('p', {}, `${project().width}×${project().height}, ${project().fps} fps, ${fmtTime(duration(), false)} long. H.264 + AAC .mp4.`),
    el('label', { class: 'field' }, el('span', {}, 'Save as (optional)'), out),
    status);
  const start = async () => {
    exportBox.starting = true;
    renderExport();
    try {
      const j = await api.post('/api/render', { output: out.value.trim() || undefined });
      store.jobs.set(j.id, j);
      exportBox.jobId = j.id;
    } catch (e) { toast(e.message, true); }
    exportBox.starting = false;
    renderExport();
    return false;
  };
  const m = modal('Export video', body, [['Close'], ['Export', start, 'primary']]);
  exportBox = { status, jobId: null, m, out, starting: false };
  const running = [...store.jobs.values()].find(j => j.kind === 'render' && j.status === 'running');
  if (running) { exportBox.jobId = running.id; renderExport(); }
}

function renderExport() {
  const running = [...store.jobs.values()].find(j => j.kind === 'render' && j.status === 'running');
  $('export').textContent = running ? `Exporting ${Math.round(running.progress * 100)}%` : 'Export';
  if (!exportBox || !document.body.contains(exportBox.m.box)) return;
  const j = store.jobs.get(exportBox.jobId);
  const busy = exportBox.starting || !!running;
  const btn = exportBox.m.box.querySelector('.modal-buttons .primary');
  btn.disabled = busy;
  btn.textContent = busy ? 'Exporting…' : 'Export';
  exportBox.out.disabled = busy;
  const s = exportBox.status;
  s.textContent = '';
  if (!j) return;
  if (j.status === 'running') {
    s.append(el('div', { class: 'progress' }, el('div', { style: { width: `${Math.round(j.progress * 100)}%` } })),
      el('div', { class: 'row-between' }, `${Math.round(j.progress * 100)}%`,
        el('button', { onclick: () => api.post('/api/render/cancel') }, 'Cancel')));
  } else if (j.status === 'done') {
    s.append(el('p', { class: 'ok' }, 'Done: ', el('code', {}, j.output)),
      el('button', { onclick: () => api.post('/api/reveal', { path: j.output }) }, 'Show in folder'));
  } else {
    s.append(el('p', { class: 'status error' }, j.error || 'Export failed'));
  }
}

// ---------- wiring ----------

$('play').onclick = () => player.toggle();
$('to-start').onclick = () => { player.pause(); setPlayhead(0); };
$('import').onclick = importFiles;
$('add-text').onclick = addText;
$('add-voice').onclick = voiceDialog;
$('split').onclick = split;
$('delete').onclick = del;
$('undo').onclick = () => op('undo');
$('redo').onclick = () => op('redo');
$('export').onclick = exportDialog;
$('projects').onclick = projectsDialog;

const mediaPanel = $('media');
mediaPanel.addEventListener('dragover', (e) => { if (e.dataTransfer.types.includes('Files')) { e.preventDefault(); mediaPanel.classList.add('drop'); } });
mediaPanel.addEventListener('dragleave', () => mediaPanel.classList.remove('drop'));
mediaPanel.addEventListener('drop', (e) => {
  mediaPanel.classList.remove('drop');
  if (!e.dataTransfer.files.length) return;
  e.preventDefault();
  uploadFiles([...e.dataTransfer.files]);
});
// Dropping files anywhere else shouldn't navigate away.
window.addEventListener('dragover', (e) => e.preventDefault());
window.addEventListener('drop', (e) => e.preventDefault());

document.addEventListener('keydown', (e) => {
  if (!store.state || document.querySelector('.modal-back')) return;
  const tag = e.target.tagName;
  if (tag === 'TEXTAREA' || (tag === 'INPUT' && !['range', 'checkbox', 'color'].includes(e.target.type)) || tag === 'SELECT') {
    if (e.key === 'Escape') e.target.blur();
    return;
  }
  const mod = e.metaKey || e.ctrlKey;
  const k = e.key.toLowerCase();
  let handled = true;
  if (k === ' ') player.toggle();
  else if (mod && k === 'z') op(e.shiftKey ? 'redo' : 'undo');
  else if (mod && k === 'y') op('redo');
  else if (mod && k === 'c') copy();
  else if (mod && k === 'x') { if (copy()) del(); }
  else if (mod && k === 'v') paste();
  else if (mod && k === 'd') duplicate();
  else if (mod && k === 'a') { store.selection = new Set(project().tracks.flatMap(t => t.clips.map(c => c.id))); emit({ type: 'selection' }); }
  else if (mod && k === 'b') split();
  else if (mod) handled = false;
  else if (k === 's') split();
  else if (k === 'delete' || k === 'backspace') del();
  else if (k === 'arrowleft') stepFrames(e.shiftKey ? -project().fps : -1);
  else if (k === 'arrowright') stepFrames(e.shiftKey ? project().fps : 1);
  else if (k === 'home') { player.pause(); setPlayhead(0); }
  else if (k === 'end') { player.pause(); setPlayhead(duration()); }
  else if (k === '+' || k === '=') timeline.zoom(1.4);
  else if (k === '-') timeline.zoom(1 / 1.4);
  else if (k === 't') addText();
  else if (k === 'v') voiceDialog();
  else if (k === 'escape') { store.selection.clear(); emit({ type: 'selection' }); }
  else handled = false;
  if (handled) e.preventDefault();
});

api.get('/api/voices').then(v => { store.voices = v.voices; store.defaultVoice = v.default; })
  .catch(e => toast('Voices unavailable: ' + e.message, true));
connect();

// Lets the browser offer "Install app" (see web/sw.js).
if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js').catch(() => {});
