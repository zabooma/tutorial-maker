// Inspector: properties of the selected clip, or project settings when nothing is selected.
import { store, project, media, findClip, op, el, fmtTime, toast, keys } from './store.js';

const root = document.getElementById('inspector');
let shownFor = null;

export function render(force = false) {
  if (!store.state) return;
  const ids = [...store.selection];
  const key = ids.length === 1 ? ids[0] : ids.length ? 'multi' : 'project';
  // Don't rebuild while the user is typing in this panel.
  if (!force && key === shownFor && root.contains(document.activeElement)) return;
  shownFor = key;
  root.textContent = '';
  if (ids.length > 1) {
    put(el('h3', {}, `${ids.length} clips selected`),
      el('p', { class: 'hint' }, 'Drag to move them together, S to split them at the playhead, Delete to remove them.'));
    return;
  }
  if (ids.length === 1) {
    const [t, c] = findClip(ids[0]);
    if (c) return clipPanel(t, c);
  }
  projectPanel();
}

function field(label, input, hint) {
  return el('label', { class: 'field' }, el('span', {}, label), input, hint ? el('small', {}, hint) : null);
}

function num(value, onchange, opts = {}) {
  return el('input', { type: 'number', step: opts.step ?? 0.01, min: opts.min, max: opts.max,
    value: Math.round(value * 1000) / 1000, onchange: (e) => onchange(+e.target.value) });
}

function range(value, onchange, min, max, step) {
  const out = el('output', {}, String(value));
  const r = el('input', { type: 'range', min, max, step, value,
    oninput: (e) => (out.textContent = e.target.value), onchange: (e) => onchange(+e.target.value) });
  return el('div', { class: 'range' }, r, out);
}

const upd = (c, patch) => op('update_clip', { clipId: c.id, patch });

function timing(c, opts = {}) {
  return [
    el('div', { class: 'row2' },
      field('Start', num(c.start, v => upd(c, { start: v }))),
      field('Length', num(c.duration, v => upd(c, { duration: v }), { min: 0.05 }))),
    opts.fades !== false ? el('div', { class: 'row2' },
      field('Fade in', num(c.fadeIn || 0, v => upd(c, { fadeIn: v }), { min: 0, step: 0.05 })),
      field('Fade out', num(c.fadeOut || 0, v => upd(c, { fadeOut: v }), { min: 0, step: 0.05 }))) : null,
  ];
}

function clipPanel(t, c) {
  if (c.type === 'text') return textPanel(c);
  if (c.type === 'voice') return voicePanel(c);
  const m = media(c.mediaId);
  put(
    el('h3', {}, t.name + ' clip'),
    el('p', { class: 'hint ellipsis', title: m?.path }, m ? m.name : 'missing media'),
    ...timing(c),
    m?.kind !== 'image' ? field('Source in-point', num(c.in, v => upd(c, { in: v }), { min: 0 }),
      m ? `source is ${fmtTime(m.duration)} long` : null) : null,
    m?.hasAudio ? field('Volume', range(c.volume ?? 1, v => upd(c, { volume: v }), 0, 3, 0.05)) : null,
  );
}

function textPanel(c) {
  const s = c.style;
  let timer;
  const ta = el('textarea', { rows: 3, oninput: (e) => {
    clearTimeout(timer);
    const v = e.target.value;
    timer = setTimeout(() => upd(c, { text: v }), 350);
  } });
  ta.value = c.text;
  const st = (patch) => upd(c, { style: patch });
  put(
    el('h3', {}, 'Text overlay'),
    field('Text', ta, 'Enter makes a new line; long lines wrap.'),
    ...timing(c),
    el('div', { class: 'row2' },
      field('Size', num(s.size, v => st({ size: v }), { step: 1, min: 8 })),
      field('Weight', el('select', { onchange: e => st({ bold: e.target.value === 'bold' }) },
        el('option', { value: 'bold', selected: s.bold }, 'Bold'),
        el('option', { value: 'regular', selected: !s.bold }, 'Regular')))),
    el('div', { class: 'row2' },
      field('Text colour', el('input', { type: 'color', value: s.color, onchange: e => st({ color: e.target.value }) })),
      field('Box colour', el('input', { type: 'color', value: s.bg, onchange: e => st({ bg: e.target.value }) }))),
    field('Box opacity', range(s.bgOpacity, v => st({ bgOpacity: v }), 0, 1, 0.05)),
    el('div', { class: 'row2' },
      field('Align', el('select', { onchange: e => st({ align: e.target.value }) },
        ...['left', 'center', 'right'].map(a => el('option', { value: a, selected: s.align === a }, a)))),
      field('Wrap width', num(s.maxWidth, v => st({ maxWidth: v }), { step: 0.05, min: 0.1, max: 1 }))),
    el('div', { class: 'row2' },
      field('X (0–1)', num(s.x, v => st({ x: v }), { step: 0.01 })),
      field('Y (0–1)', num(s.y, v => st({ y: v }), { step: 0.01 }))),
    el('div', { class: 'row2' },
      field('Padding', num(s.padding, v => st({ padding: v }), { step: 1, min: 0 })),
      field('Corner radius', num(s.radius, v => st({ radius: v }), { step: 1, min: 0 }))),
    el('div', { class: 'presets' },
      el('span', { class: 'hint' }, 'Position:'),
      ...[['Top', 0.12], ['Middle', 0.5], ['Bottom', 0.85]].map(([n, y]) =>
        el('button', { onclick: () => st({ x: 0.5, y }) }, n))),
    el('p', { class: 'hint' }, 'Tip: drag the text in the preview to place it.'),
  );
}

export function voiceSelect(value, onchange) {
  const groups = {};
  for (const v of store.voices) {
    const g = { a: 'American', b: 'British' }[v[0]] ? `${{ a: 'American', b: 'British' }[v[0]]} ${v[1] === 'f' ? 'female' : 'male'}` : 'Other languages';
    (groups[g] ||= []).push(v);
  }
  return el('select', { onchange: e => onchange(e.target.value) },
    ...Object.entries(groups).map(([g, vs]) => el('optgroup', { label: g },
      ...vs.map(v => el('option', { value: v, selected: v === value }, v)))));
}

function voicePanel(c) {
  const ta = el('textarea', { rows: 6 });
  ta.value = c.text;
  const apply = () => { if (ta.value !== c.text) upd(c, { text: ta.value }); };
  ta.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) { e.preventDefault(); apply(); ta.blur(); } });
  const status = c.status === 'pending' ? el('p', { class: 'status pending' }, 'Generating speech…')
    : c.status === 'error' ? el('div', { class: 'status error' }, c.error || 'Generation failed',
      el('button', { onclick: () => op('regenerate', { clipId: c.id }) }, 'Retry')) : null;
  put(
    el('h3', {}, 'Voiceover'),
    status,
    field('Script', ta, 'Blank lines add a short pause; [pause 1.5] adds a longer one. ' + keys('⌘↵') + ' applies.'),
    el('div', { class: 'actions' }, el('button', { class: 'primary', onclick: apply }, 'Update speech')),
    el('div', { class: 'row2' },
      field('Voice', voiceSelect(c.voice, v => upd(c, { voice: v }))),
      field('Speed', num(c.speed, v => upd(c, { speed: v }), { step: 0.05, min: 0.5, max: 2 }))),
    ...timing(c),
    field('Volume', range(c.volume ?? 1, v => upd(c, { volume: v }), 0, 3, 0.05)),
    el('p', { class: 'hint' }, 'Changing the script, voice or speed regenerates the audio and resets the clip length to fit it.'),
  );
}

function projectPanel() {
  const p = project();
  const name = el('input', { value: p.name, onchange: e => op('update_settings', { patch: { name: e.target.value } }) });
  const presets = [['1920×1080', 1920, 1080], ['1280×720', 1280, 720], ['2560×1440', 2560, 1440], ['1080×1920 (vertical)', 1080, 1920]];
  const cur = `${p.width}x${p.height}`;
  put(
    el('h3', {}, 'Project'),
    field('Name', name),
    field('Resolution', el('select', { onchange: e => { const [w, h] = e.target.value.split('x'); op('update_settings', { patch: { width: +w, height: +h } }); } },
      ...presets.map(([n, w, h]) => el('option', { value: `${w}x${h}`, selected: cur === `${w}x${h}` }, n)),
      presets.some(([, w, h]) => cur === `${w}x${h}`) ? null : el('option', { value: cur, selected: true }, cur.replace('x', '×')))),
    field('Frame rate', el('select', { onchange: e => op('update_settings', { patch: { fps: +e.target.value } }) },
      ...[24, 25, 30, 50, 60].map(f => el('option', { value: f, selected: p.fps === f }, `${f} fps`)))),
    field('Folder', el('input', { value: store.state.folder, readonly: true })),
    el('div', { class: 'shortcuts' },
      el('h4', {}, 'Shortcuts'),
      ...[['Space', 'play / pause'], ['S', 'split at playhead'], ['Delete', 'delete selected'],
        ['⌘C / ⌘X / ⌘V', 'copy / cut / paste at playhead'], ['⌘D', 'duplicate'], ['⌘Z / ⇧⌘Z', 'undo / redo'],
        ['← →', 'step one frame (⇧ = 1 s)'], ['Home / End', 'jump to start / end'], ['+ / −', 'zoom'],
        ['⌘ + scroll', 'zoom around cursor'], ['T', 'add text at playhead'], ['V', 'add voiceover at playhead']]
        .map(([k, d]) => el('div', {}, el('kbd', {}, keys(k)), keys(d)))),
  );
}

function put(...nodes) {
  root.append(...nodes.flat().filter(n => n != null));
}
