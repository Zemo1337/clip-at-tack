import * as THREE from 'three';
import { OrbitControls } from 'three/OrbitControls';

/* ---------- fields ---------- */

// kind: num, auto (blank = worked out), text, select, vec, curve, grip
const SECTIONS = [
  { title: 'What it holds', toggle: 'object', toggleText: 'Size the clip for an object', fields: [
    ['object.thickness', 'Thickness', 'num', 'mm', 'Thickness of the part that goes into the clip, when gripped.'],
    ['object.width', 'Reach into clip', 'num', 'mm', 'How far the object extends into the clip. If it is deeper than the clip, the lip presses on it instead of hooking behind it.'],
    ['object.squeeze', 'Gives by', 'num', 'mm', 'How much it still compresses when gripped, on top of the thickness above. 0 for hard objects.'],
    ['object.radius', 'Curve radius', 'num', 'mm', 'Radius of the object along the clip width. Empty = straight.'],
    ['object.side', 'Part sits', 'select', '', 'Whether the part with the clip is on the outside or inside of that curve.', ['outside', 'inside']],
    ['object.contact_width', 'Contact width', 'num', 'mm', 'Flat width of the part along the curve. Only needed when it sits inside the curve.'],
  ] },
  { title: 'Grip and material', fields: [
    ['grip', 'Grip', 'grip', 'N', 'light (1 N), medium (2.5 N), firm (5 N), or your own force in N. Used when the gap is automatic.'],
    ['material', 'Material', 'select', '', 'Stiffness and strain limit are conservative rules of thumb.', []],
  ] },
  { title: 'Clip dimensions', note: 'Empty fields are worked out from the object.', fields: [
    ['clip.width', 'Width', 'num', 'mm', 'Width of the clip.'],
    ['clip.length', 'Length', 'auto', 'mm', 'Overall length from the closed end to the tip.'],
    ['clip.max_length', 'Longest allowed', 'num', 'mm', 'Limit for the automatic length.'],
    ['clip.thickness', 'Wall', 'auto', 'mm', 'Thickness of the springy arm.'],
    ['clip.gap', 'Gap', 'auto', 'mm', 'Space between the arm and the surface the clip stands on.'],
    ['clip.root', 'Web', 'auto', 'mm', 'Thickness of the closed end that joins the arm to the part.'],
    ['clip.lip', 'Lip height', 'auto', 'mm', 'Bump at the tip that narrows the opening. 0 = no lip.'],
    ['clip.lip_length', 'Lip length', 'num', 'mm', 'Length of the lip at the tip.'],
    ['clip.curve', 'Curve', 'curve', 'mm', 'Empty = follow the object, "flat", or a radius.'],
    ['clip.side', 'Curve centre', 'select', '', 'Only used for a fixed radius without an object.', ['outside', 'inside']],
  ] },
  { title: 'Part to attach it to', toggle: 'host', toggleText: 'Fuse the clip onto an STL', fields: [
    ['host.stl', 'STL file', 'select', '', 'Files in the models folder.', []],
    ['host.point', 'Position', 'vec', 'mm', 'x, y, z of the middle of the closed end, on the surface. "Place clip" fills this in.'],
    ['host.out', 'Away from surface', 'vec', '', 'Direction x, y, z pointing away from the surface.'],
    ['host.along', 'Towards tip', 'vec', '', 'Direction x, y, z from the closed end to the tip.'],
    ['host.print_up', 'Print up', 'vec', '', 'Direction x, y, z that points up on the printer. Used for the layer and support warnings.'],
    ['host.embed', 'Overlap', 'num', 'mm', 'How deep the clip reaches into the part to join it.'],
  ], boxes: true },
];

// letters used in dimensions.svg
const CODES = {
  'object.thickness': 'T',
  'object.width': 'D',
  'object.squeeze': 'Q',
  'object.radius': 'R',
  'object.contact_width': 'C',
  'grip': 'F',
  'clip.width': 'W',
  'clip.length': 'L',
  'clip.thickness': 'A',
  'clip.gap': 'G',
  'clip.root': 'B',
  'clip.lip': 'H',
  'clip.lip_length': 'E',
  'clip.curve': 'R',
  'host.point': 'P',
  'host.out': 'V',
  'host.along': 'K',
  'host.print_up': 'U',
  'host.embed': 'O',
};

const TEMPLATES = {
  clip: { object: { thickness: 3, width: 15 }, grip: 'medium', material: 'petg', clip: { width: 20 } },
  plate: {
    object: { thickness: 3, width: 15 }, grip: 'medium', material: 'petg', clip: { width: 20, max_length: 24 },
    host: { stl: '../models/fit_test_plate.stl', point: [0, 0, 10], out: [0, 1, 0], along: [1, 0, 0] },
  },
};

/* ---------- helpers ---------- */

const $ = (sel) => document.querySelector(sel);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const store = {
  get(key, fallback) { try { return JSON.parse(localStorage.getItem(`clipgen.${key}`)) ?? fallback; } catch { return fallback; } },
  set(key, value) { try { localStorage.setItem(`clipgen.${key}`, JSON.stringify(value)); } catch { /* private mode */ } },
};
const state = {
  name: null, values: {}, saved: '', defaults: {}, configs: [], models: [], result: null, exported: null,
  hidden: new Set(), parked: {}, placing: false, refit: true,
};
// same text for the same settings, whatever order they were entered in
const canon = (v) => JSON.stringify(v, (_, x) => (x && typeof x === 'object' && !Array.isArray(x) ? Object.fromEntries(Object.entries(x).sort()) : x));
const isDirty = () => canon(state.values) !== state.saved;
const round = (v, n = 2) => Number(v.toFixed(n)) + 0;

function getPath(obj, path) { return path.split('.').reduce((o, k) => (o == null ? undefined : o[k]), obj); }
function setPath(path, value) {
  const keys = path.split('.');
  let node = state.values;
  for (const k of keys.slice(0, -1)) node = node[k] ??= {};
  const last = keys.at(-1);
  if (value === undefined) delete node[last]; else node[last] = value;
  if (keys.length === 2 && keys[0] === 'clip' && !Object.keys(state.values.clip).length) delete state.values.clip;
}

async function api(route, body, raw = false) {
  const opts = body === undefined ? {} : { method: 'POST', body: raw ? body : JSON.stringify(body) };
  const res = await fetch(`/api/${route}`, opts);
  const data = await res.json();
  if (!res.ok) throw Object.assign(new Error(data.error || res.statusText), { status: res.status });
  return data;
}

let notice = '';          // stays until the page is reloaded
function banner(msg) { const text = msg || notice; $('#banner').textContent = text; $('#banner').hidden = !text; }
let toastTimer;
function toast(msg) {
  clearTimeout(toastTimer);
  $('#busy').innerHTML = `✓ ${esc(msg)}`;
  $('#busy').hidden = false;
  toastTimer = setTimeout(() => { $('#busy').hidden = true; }, 1800);
}

/* ---------- form ---------- */

const INVALID = Symbol('invalid');
const num = (text) => { const t = text.trim().replace(',', '.'); return t !== '' && Number.isFinite(Number(t)) ? Number(t) : INVALID; };

function parse(kind, text) {
  const t = text.trim();
  if (kind === 'select') return t;
  if (!t) return undefined;
  if (kind === 'vec') {
    const v = t.split(/[\s,;]+/).filter(Boolean).map(Number);
    return v.length === 3 && v.every(Number.isFinite) ? v : INVALID;
  }
  if (kind === 'curve' && /^(flat|false|off)$/i.test(t)) return false;
  if ((kind === 'auto' || kind === 'curve') && /^auto$/i.test(t)) return undefined;
  if (kind === 'grip' && t.toLowerCase() in state.grips) return t.toLowerCase();
  return num(t);
}

function show(value) {
  if (value === undefined || value === null || value === 'auto') return '';
  if (value === false) return 'flat';
  return Array.isArray(value) ? value.join(', ') : String(value);
}

function placeholder(path, kind) {
  const d = getPath(state.defaults, path);
  if (kind === 'auto' || kind === 'curve') {
    const got = state.result?.dims[path.split('.')[1]];
    return got === undefined ? 'auto' : `auto (${got})`;
  }
  return d === null || d === undefined ? (path === 'object.radius' ? 'straight' : '') : show(d);
}

function buildForm() {
  const form = $('#form');
  form.innerHTML = '';
  for (const s of SECTIONS) {
    const box = document.createElement('details');
    box.className = 'section';
    box.open = true;
    box.innerHTML = `<summary>${s.title}</summary><div class="body"></div>`;
    const body = box.lastChild;
    let inner = body;
    if (s.toggle) {
      const label = document.createElement('label');
      label.className = 'switch';
      label.innerHTML = `<input type="checkbox" data-toggle="${s.toggle}"><span>${s.toggleText}</span>`;
      label.firstChild.addEventListener('change', (ev) => toggle(s.toggle, ev.target.checked));
      body.append(label);
      inner = document.createElement('div');
      inner.className = 'body';
      inner.style.padding = 0;
      inner.dataset.when = s.toggle;
      body.append(inner);
    }
    if (s.note) inner.insertAdjacentHTML('beforeend', `<div class="note">${s.note}</div>`);
    for (const f of s.fields) {
      inner.append(fieldRow(f));
      if (f[0] === 'host.stl') {
        const b = document.createElement('button');
        b.type = 'button';
        b.className = 'add';
        b.textContent = 'Add STL file…';
        b.addEventListener('click', () => $('#stlFile').click());
        inner.append(b);
      }
    }
    if (s.boxes) {
      inner.insertAdjacentHTML('beforeend', '<div id="removeBoxes" class="cards"></div><div id="keepoutBoxes" class="cards"></div>');
    }
    form.append(box);
  }
  form.addEventListener('submit', (ev) => ev.preventDefault());
}

function fieldRow([path, label, kind, unit, help, options]) {
  const row = document.createElement('div');
  row.className = 'field' + (kind === 'vec' || path === 'host.stl' ? ' wide' : '');
  row.dataset.path = path;
  const id = `f-${path.replace('.', '-')}`;
  row.innerHTML = `<label for="${id}" title="${esc(help)}"><span class="txt">${label}</span></label>
    <span class="ctl">${kind === 'select' ? `<select id="${id}"></select>` : `<input id="${id}" type="text" ${kind === 'grip' ? 'list="grips"' : ''}>`}
    ${unit ? `<span class="unit">${unit}</span>` : ''}</span>
    <button type="button" class="reset" title="Back to default" aria-label="Reset ${label}">↺</button><div class="help">${esc(help)}</div>`;
  const input = row.querySelector('input, select');
  input.dataset.kind = kind;
  const code = CODES[path];
  if (code) {
    row.dataset.dim = code;
    const badge = document.createElement('span');
    badge.className = 'dimcode';
    badge.textContent = code;
    badge.title = 'Show in the parameter diagram';
    badge.addEventListener('click', (ev) => { ev.preventDefault(); guide.show(code); });
    row.querySelector('label').append(badge);
  }
  if (kind === 'select') fillOptions(input, options);
  if (kind === 'grip') row.insertAdjacentHTML('beforeend', '<datalist id="grips"><option>light<option>medium<option>firm</datalist>');
  input.addEventListener(kind === 'select' ? 'change' : 'input', () => {
    const v = parse(kind, input.value);
    row.classList.toggle('invalid', v === INVALID);
    if (v === INVALID) return;
    setPath(path, v);
    markRow(row);
    changed();
  });
  if (['num', 'auto', 'curve', 'grip'].includes(kind)) {
    input.addEventListener('keydown', (ev) => {
      if (ev.key !== 'ArrowUp' && ev.key !== 'ArrowDown') return;
      let v = num(input.value);
      if (v === INVALID) v = num((input.placeholder.match(/[\d.]+/) || [''])[0]);
      if (v === INVALID) return;
      ev.preventDefault();
      const step = (ev.shiftKey ? 1 : 0.1) * (ev.key === 'ArrowUp' ? 1 : -1);
      input.value = Math.max(0, round(v + step));
      input.dispatchEvent(new Event('input'));
    });
  }
  row.querySelector('.reset').addEventListener('click', () => { setPath(path, undefined); refreshForm(); changed(); });
  return row;
}

function fillOptions(select, options) {
  select.innerHTML = '';
  for (const o of options) select.add(Array.isArray(o) ? new Option(o[0], o[1]) : new Option(o, o));
}

function markRow(row) {
  const path = row.dataset.path;
  const required = ['object.thickness', 'object.width', 'host.stl', 'host.point'].includes(path);
  row.classList.toggle('overridden', !required && getPath(state.values, path) !== undefined && getPath(state.values, path) !== null);
}

function toggle(key, on) {
  if (on) {
    state.values[key] = state.parked[key] || (key === 'object' ? { thickness: 3, width: 15 } : hostDefaults());
    if (key === 'host') state.refit = true;
    if (key === 'object' && 'clip' in state.parked) {        // undo the freezing below
      if (state.parked.clip) state.values.clip = state.parked.clip; else delete state.values.clip;
      delete state.parked.clip;
    }
  } else {
    state.parked[key] = state.values[key];
    delete state.values[key];
    if (key === 'object') {            // keep the clip as it is, now with fixed dimensions
      const d = state.result?.dims;
      if (d) {
        state.parked.clip = state.values.clip;
        state.values.clip = { ...state.values.clip, length: d.length, thickness: d.thickness, gap: d.gap, root: d.root, lip: d.lip };
        if (d.curve !== 'flat') state.values.clip.curve = d.curve;
        if (state.parked.object?.side) state.values.clip.side = state.parked.object.side;
      }
    } else state.refit = true;
  }
  refreshForm();
  changed();
}

function hostDefaults() {
  if (!state.models.length) { $('#stlFile').click(); }
  const plate = state.models.includes('fit_test_plate.stl');
  return plate ? structuredClone(TEMPLATES.plate.host) : { stl: state.models.length ? `../models/${state.models[0]}` : '', point: [0, 0, 0] };
}

function refreshForm() {
  const models = state.models.map((m) => [m, `../models/${m}`]);
  const stl = getPath(state.values, 'host.stl');
  if (stl && !models.some((m) => m[1] === stl)) models.unshift([stl, stl]);
  fillOptions($('#f-host-stl'), models);
  const mat = getPath(state.values, 'material');
  const custom = mat && typeof mat === 'object';
  fillOptions($('#f-material'), [...state.materials.map((m) => [m.toUpperCase(), m]), ...(custom ? [['custom (from YAML)', '']] : [])]);
  document.querySelectorAll('.field').forEach((row) => {
    const path = row.dataset.path;
    const input = row.querySelector('input, select');
    const value = getPath(state.values, path);
    row.classList.remove('invalid');
    if (input.tagName === 'SELECT') {
      input.value = path === 'material' && custom ? '' : String(value ?? getPath(state.defaults, path) ?? '');
      if (path === 'material' && !custom) input.value = input.value.toLowerCase();
    } else input.value = show(value);
    markRow(row);
  });
  updatePlaceholders();
  for (const key of ['object', 'host']) {
    const on = Boolean(state.values[key]);
    $(`[data-toggle=${key}]`).checked = on;
    $(`[data-when=${key}]`).hidden = !on;
  }
  $('[data-path="clip.side"]').hidden = Boolean(state.values.object);
  $('#placeBtn').hidden = $('#turnBtn').hidden = $('#centerCtl').hidden = !state.values.host;
  boxCards('remove', 'Cut off first', 'Boxes removed from the part before the clip is added, e.g. an old clip.');
  boxCards('keepout', 'Protected areas', 'Boxes the clip must not enter, shown in red.');
}

function updatePlaceholders() {
  document.querySelectorAll('.field input').forEach((i) => { i.placeholder = placeholder(i.closest('.field').dataset.path, i.dataset.kind); });
}

function boxCards(key, title, help) {
  const el = $(`#${key}Boxes`);
  el.innerHTML = `<div class="card-head"><span class="card-title" title="${help}">${title}</span><button type="button">Add box</button></div>`;
  const list = state.values.host?.[key] || [];
  el.querySelector('button').addEventListener('click', () => {
    const p = state.values.host.point || [0, 0, 0];
    state.values.host[key] = [...list, { name: `${key} ${list.length + 1}`, min: p.map((v) => round(v - 5)), max: p.map((v) => round(v + 5)) }];
    refreshForm();
    changed();
  });
  list.forEach((b, n) => {
    const card = document.createElement('div');
    card.className = 'card';
    card.innerHTML = `<div class="card-head"><input value="${esc(b.name ?? '')}" aria-label="Name"><button type="button" class="icon" title="Delete" aria-label="Delete">✕</button></div><div class="card-grid three"></div>`;
    card.querySelector('input').addEventListener('input', (ev) => { b.name = ev.target.value; changed(); });
    card.querySelector('button').addEventListener('click', () => {
      list.splice(n, 1);
      if (!list.length) delete state.values.host[key];
      refreshForm();
      changed();
    });
    for (const end of ['min', 'max']) {
      ['x', 'y', 'z'].forEach((axis, i) => {
        const mini = document.createElement('label');
        mini.className = 'mini';
        mini.innerHTML = `<span>${axis} ${end === 'min' ? 'from' : 'to'}</span><input value="${b[end][i]}">`;
        const input = mini.lastChild;
        input.addEventListener('input', () => {
          const v = num(input.value);
          input.classList.toggle('invalid', v === INVALID);
          if (v !== INVALID) { b[end][i] = v; changed(); }
        });
        card.lastChild.append(mini);
      });
    }
    el.append(card);
  });
}

/* ---------- configs ---------- */

function fillConfigs() {
  const sel = $('#configSelect');
  fillOptions(sel, [...(state.name ? [] : [['new (not saved)', '']]), ...state.configs]);
  sel.value = state.name || '';
}

function setConfig(name, values) {
  Object.assign(state, { name, values: structuredClone(values), exported: null, result: null, parked: {}, refit: true });
  state.saved = name ? canon(state.values) : '';
  if (name) store.set('last', name);
  setPlacing(false);
  fillConfigs();
  refreshForm();
  $('#dirty').hidden = !isDirty();
  run();
}

async function loadConfig(name) {
  const data = await api(`config?name=${encodeURIComponent(name)}`);
  setConfig(data.name, data.values);
}

const mayDiscard = () => !isDirty() || confirm('Discard unsaved changes?');

function askName(initial) {
  const dialog = $('#nameDialog');
  const input = $('#nameInput');
  input.value = initial;
  return new Promise((resolve) => {
    let answer = null;
    $('#nameCancel').onclick = () => dialog.close();
    $('#nameForm').onsubmit = () => { answer = input.value.trim(); };
    dialog.onclose = () => resolve(answer);
    dialog.showModal();
    input.select();
  });
}

async function save(asNew) {
  const isNew = asNew || !state.name;
  const name = isNew ? await askName(state.name ? `${state.name}_copy` : '') : state.name;
  if (!name) return false;
  const values = structuredClone(state.values);
  try {
    let data;
    try {
      data = await api('save', { name, values, overwrite: !isNew });
    } catch (e) {
      if (e.status !== 409 || !confirm(`${name} already exists. Overwrite it?`)) throw e;
      data = await api('save', { name, values, overwrite: true });
    }
    state.configs = data.configs;
    if (state.name !== name) state.exported = null;
    state.name = name;
    state.saved = canon(values);
    store.set('last', name);
    fillConfigs();
    $('#dirty').hidden = !isDirty();
    renderReport();
    toast(`Saved configs/${name}.yaml`);
    return true;
  } catch (e) {
    if (e.status !== 409) banner(e.message);
    return false;
  }
}

async function exportFiles() {
  if (!state.name && !(await save(true))) return;
  const btn = $('#exportBtn');
  btn.disabled = true;
  btn.textContent = 'Exporting…';
  try {
    state.exported = await api('export', { name: state.name, values: state.values });
    renderReport();
    toast(`Exported to out/${state.name}`);
  } catch (e) { banner(e.message); }
  btn.disabled = false;
  btn.textContent = 'Export files';
}

/* ---------- building ---------- */

let timer;
let building = false;
let again = false;

function changed() {
  $('#dirty').hidden = !isDirty();
  state.exported = null;
  clearTimeout(timer);
  timer = setTimeout(run, 300);
}

async function run() {
  clearTimeout(timer);
  if (building) { again = true; return; }
  building = true;
  clearTimeout(toastTimer);
  $('#busy').innerHTML = '<span class="spinner"></span>Building…';
  $('#busy').hidden = false;
  let error = null;
  let result = null;
  try {
    result = await api('build', { name: state.name || 'untitled', values: state.values });
  } catch (e) { error = e.status ? e.message : 'The generator is not running any more. Start "start-ui.bat" again.'; }
  building = false;
  if (again) { again = false; run(); return; }      // outdated already
  $('#busy').hidden = true;
  $('#viewer').classList.toggle('stale', Boolean(error));
  if (result) {
    state.result = result;
    viewer.show(result);
    updatePlaceholders();
  }
  banner(error || result.error);
  renderReport(error);
}

/* ---------- report ---------- */

function renderReport(error) {
  const r = state.result;
  const el = $('#report');
  let html = `<div class="status"><span class="name">${esc(state.name || 'new clip')}</span>${r ? `<span class="muted">built in ${(r.ms / 1000).toFixed(1)} s</span>` : ''}</div>`;
  if (!r) { el.innerHTML = html + `<p class="empty">${esc(error || 'Nothing built yet.')}</p>`; return; }
  if (error) html += '<p class="empty">Showing the last clip that worked.</p>';
  html += `<div class="kpis">
    <div class="kpi"><div class="v">${r.grip === null ? '–' : `${r.grip} N`}</div><div class="l">grip</div></div>
    <div class="kpi"><div class="v">${r.opening_free} mm</div><div class="l">opening at tip</div></div>
    <div class="kpi"><div class="v">${r.depth} mm</div><div class="l">depth</div></div></div>`;
  if (r.strain !== null) {
    const share = r.strain / r.limit;
    html += `<h2>Strain when put on</h2><div class="bar"><i class="${share > 1 ? 'bad' : share > 0.8 ? 'mid' : ''}" style="width:${Math.min(100, share * 100)}%"></i></div>
      <div class="note">${r.strain} % of ${r.limit} % allowed for ${esc(r.material)}</div>`;
  }
  const notes = [...(r.error ? [r.error] : []), ...r.warnings];
  if (notes.length) html += '<h2>Warnings</h2>' + notes.map((w) => `<div class="warn">${esc(w)}</div>`).join('');
  const d = r.dims;
  html += `<h2>Clip</h2><dl class="facts">
    <dt>Length</dt><dd>${d.length} mm</dd><dt>Wall</dt><dd>${d.thickness} mm</dd><dt>Gap</dt><dd>${d.gap} mm</dd>
    <dt>Web</dt><dd>${d.root} mm</dd><dt>Lip</dt><dd>${d.lip ? `${d.lip} mm` : 'none'}</dd>
    <dt>Curve</dt><dd>${d.curve === 'flat' ? 'flat' : `radius ${d.curve} mm`}</dd>
    ${r.opening === null ? '' : `<dt>Opens by</dt><dd>${r.opening} mm to put it on</dd>`}
    <dt>Can open</dt><dd>${r.max_opening} mm before the strain limit</dd>
    <dt>Plastic</dt><dd>${r.cm3} cm³ for the clip</dd></dl>
    <details class="raw"><summary>Full report</summary><pre>${esc(r.report)}</pre></details><h2>Export</h2>`;
  const ex = state.exported;
  if (ex) {
    const name = encodeURIComponent(ex.name);
    html += `<div class="file-actions"><button type="button" id="zipBtn">Download ZIP</button><button type="button" id="openBtn">Open folder</button></div><div class="files">`;
    html += ex.files.map((f) => `<a href="/out/${name}/${encodeURIComponent(f)}" ${/\.(png|txt)$/.test(f) ? 'target="_blank"' : ''}>${esc(f)}</a>`).join('') + '</div>';
  } else html += `<p class="empty">Writes the STL, STEP, preview and report to out/${esc(state.name || '&lt;name&gt;')}.</p>`.replace('&amp;lt;name&amp;gt;', '&lt;name&gt;');
  el.innerHTML = html;
  $('#zipBtn')?.addEventListener('click', () => { location.href = `/api/zip?name=${encodeURIComponent(ex.name)}`; });
  $('#openBtn')?.addEventListener('click', () => api('open', { name: ex.name }).catch((e) => banner(e.message)));
}

/* ---------- placing ---------- */

// moves the clip to the middle of its face if that is switched on, then rebuilds
async function recenter() {
  const mode = $('#centerMode').value;
  const host = state.values.host;
  if (mode && host) {
    const before = canon(state.values);
    try {
      const { point } = await api('center', { mode, values: state.values });
      if (canon(state.values) !== before) return;        // edited in the meantime
      host.point = point;
    } catch (e) { changed(); await run(); banner(e.message); return; }
  }
  refreshForm();
  changed();
}

function setPlacing(on) {
  state.placing = on;
  $('#placeBtn').classList.toggle('on', on);
  $('#placeBtn').textContent = on ? 'Click a surface…' : 'Place clip';
  $('#viewer').classList.toggle('placing', on);
}

function place(point, normal) {
  const h = state.values.host;
  const axis = normal.map(Math.abs).findIndex((v) => v > 0.999);
  const out = axis >= 0 ? normal.map((v, i) => (i === axis ? Math.sign(v) : 0)) : normal.map((v) => round(v, 4));
  const o = new THREE.Vector3(...out).normalize();
  let along = new THREE.Vector3(...(h.along || state.defaults.host.along));
  along.addScaledVector(o, -along.dot(o));
  if (along.length() < 0.3) {
    along = new THREE.Vector3(Math.abs(o.x) < 0.7 ? 1 : 0, Math.abs(o.x) < 0.7 ? 0 : 1, 0);
    along.addScaledVector(o, -along.dot(o));
  }
  along.normalize();
  Object.assign(h, { point: point.map((v) => round(v)), out, along: along.toArray().map((v) => round(v, 4)) });
  setPlacing(false);
  recenter();
}

function turn() {
  const h = state.values.host;
  const out = new THREE.Vector3(...(h.out || state.defaults.host.out)).normalize();
  const along = new THREE.Vector3(...(h.along || state.defaults.host.along));
  h.along = out.cross(along).normalize().toArray().map((v) => round(v, 4));
  recenter();
}

async function upload(file) {
  try {
    const data = await api(`upload?name=${encodeURIComponent(file.name)}`, file, true);
    state.models = data.models;
    state.values.host = { stl: `../models/${data.model}`, point: data.point, out: [0, 1, 0], along: [1, 0, 0] };
    state.refit = true;
    refreshForm();
    changed();
    if (data.closed) setPlacing(true);
  } catch (e) { banner(e.message); }
}

/* ---------- 3D view ---------- */

const THEMES = {
  dark: { clip: 0xffd300, host: 0xa9aaa7, object: 0x6fb1ff, keepout: 0xff6b6b, edge: 0x0b0b0b, grid: [0x5c5c5c, 0x363636] },
  light: { clip: 0xffd300, host: 0xa3a4a6, object: 0x2f6fde, keepout: 0xc2373b, edge: 0x202020, grid: [0x9a978d, 0xcfccc2] },
};
const NAMES = { clip: 'clip', host: 'part', object: 'held object', keepout: 'protected areas' };
const palette = () => THEMES[document.documentElement.dataset.theme === 'light' ? 'light' : 'dark'];

const viewer = (() => {
  const box = $('#canvasHost');
  const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.localClippingEnabled = true;
  box.append(renderer.domElement);
  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(35, 1, 0.5, 20000);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.12;
  scene.add(new THREE.HemisphereLight(0xffffff, 0x8a8f99, 1.6));
  for (const [x, y, z, power] of [[300, 500, 400, 1.6], [-400, -200, -300, 0.6]]) {
    const light = new THREE.DirectionalLight(0xffffff, power);
    light.position.set(x, y, z);
    scene.add(light);
  }
  const world = new THREE.Group();          // turned so that "print up" points up
  scene.add(world);
  let grid = null;
  let parts = {};
  const planes = [];

  function dispose(obj) {
    obj.traverse((o) => { o.geometry?.dispose(); o.material?.dispose(); });
    obj.removeFromParent();
  }

  function solid(color) {
    const c = new THREE.Color(color);
    const cut = c.clone().multiplyScalar(0.55);
    const m = new THREE.MeshStandardMaterial({ color: c, roughness: 0.62, metalness: 0.04, side: THREE.DoubleSide,
      flatShading: true, polygonOffset: true, polygonOffsetFactor: 1, polygonOffsetUnits: 1, clippingPlanes: planes });
    m.onBeforeCompile = (s) => {
      s.fragmentShader = s.fragmentShader.replace('#include <dithering_fragment>',
        `#include <dithering_fragment>\n if (!gl_FrontFacing) gl_FragColor = vec4(${cut.toArray().map((v) => v.toFixed(3)).join(', ')}, 1.0);`);
    };
    return m;
  }

  const glass = (color, opacity) => new THREE.MeshBasicMaterial({ color, transparent: true, opacity, depthWrite: false, side: THREE.DoubleSide, clippingPlanes: planes });

  function add(key, geometry, material, edgeColor, opacity) {
    const mesh = new THREE.Mesh(geometry, material);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(geometry, 25),
      new THREE.LineBasicMaterial({ color: edgeColor, transparent: true, opacity, clippingPlanes: planes }));
    mesh.userData.key = key;
    parts[key] ??= new THREE.Group();
    parts[key].add(mesh, edges);
    world.add(parts[key]);
  }

  function show(r) {
    Object.values(parts).forEach(dispose);
    parts = {};
    const t = palette();
    for (const p of r.parts) {
      const g = new THREE.BufferGeometry();
      g.setAttribute('position', new THREE.Float32BufferAttribute(p.p, 3));
      g.setIndex(p.i);
      g.computeVertexNormals();
      if (p.key === 'object') add(p.key, g, glass(t.object, 0.28), t.object, 0.8);
      else add(p.key, g, solid(t[p.key]), t.edge, 0.5);
    }
    // protected boxes are often much larger than the part: show only what is near it
    if (r.keepout.length) {
      const near = new THREE.Box3();
      for (const key of ['clip', 'host']) if (parts[key]) parts[key].children[0].geometry.computeBoundingBox(), near.union(parts[key].children[0].geometry.boundingBox);
      near.expandByScalar(2);
      for (const k of r.keepout) {
        const b = new THREE.Box3(new THREE.Vector3(...k.min), new THREE.Vector3(...k.max)).intersect(near);
        if (b.isEmpty()) continue;
        const size = b.getSize(new THREE.Vector3());
        const g = new THREE.BoxGeometry(size.x, size.y, size.z).translate(...b.getCenter(new THREE.Vector3()).toArray());
        add('keepout', g, glass(t.keepout, 0.12), t.keepout, 0.6);
      }
    }
    world.quaternion.setFromUnitVectors(new THREE.Vector3(...r.up).normalize(), new THREE.Vector3(0, 1, 0));
    world.updateMatrixWorld(true);
    legend();
    drawGrid();
    section();
    if (state.refit) fit();
    state.refit = false;
  }

  function legend() {
    const el = $('#legend');
    el.innerHTML = '';
    for (const key of Object.keys(parts)) {
      parts[key].visible = !state.hidden.has(key);
      const chip = document.createElement('button');
      chip.type = 'button';
      chip.className = 'chip' + (state.hidden.has(key) ? ' off' : '');
      chip.innerHTML = `<span class="sw" style="background:#${palette()[key].toString(16).padStart(6, '0')}"></span>${NAMES[key]}`;
      chip.addEventListener('click', () => {
        if (!state.hidden.delete(key)) state.hidden.add(key);
        legend();
      });
      el.append(chip);
    }
  }

  function bounds(keys) {
    const b = new THREE.Box3();
    for (const k of keys) if (parts[k]) b.union(new THREE.Box3().setFromObject(parts[k], true));
    return b;
  }

  function drawGrid() {
    if (grid) dispose(grid);
    const b = bounds(['clip', 'host']);
    if (b.isEmpty()) return;
    const c = b.getCenter(new THREE.Vector3());
    const size = Math.max(100, Math.ceil(b.getSize(new THREE.Vector3()).length() / 50) * 100);
    grid = new THREE.GridHelper(size, size / 10, ...palette().grid);
    grid.material.transparent = true;
    grid.material.opacity = 0.5;
    grid.position.set(c.x, b.min.y - 0.05, c.z);
    scene.add(grid);
  }

  function fit(keys = ['clip', 'host', 'object']) {
    const b = bounds(keys);
    if (b.isEmpty() || !state.result) return;
    const center = b.getCenter(new THREE.Vector3());
    const radius = b.getSize(new THREE.Vector3()).length() / 2;
    // look at the clip from its open side
    const h = state.result.parts.some((p) => p.key === 'host') ? state.values.host : {};
    const out = new THREE.Vector3(...(h?.out || [0, 1, 0])).normalize();
    const along = new THREE.Vector3(...(h?.along || [1, 0, 0])).normalize();
    const dir = out.multiplyScalar(0.8).addScaledVector(along, 0.75).applyQuaternion(world.quaternion);
    dir.y = Math.max(dir.y, 0) + 0.7;
    dir.normalize();
    const half = THREE.MathUtils.degToRad(camera.fov / 2);
    const dist = radius / Math.sin(Math.min(half, Math.atan(Math.tan(half) * camera.aspect))) * 1.05;
    camera.position.copy(center).addScaledVector(dir, dist);
    camera.near = Math.max(0.1, dist / 100);
    camera.far = dist * 30;
    camera.updateProjectionMatrix();
    controls.target.copy(center);
    controls.update();
  }

  function section() {
    const axis = 'XYZ'.indexOf($('#sectionAxis').value || '-');
    $('#sectionPos').disabled = axis < 0;
    const before = planes.length;
    planes.length = 0;
    if (axis >= 0 && state.result) {
      const b = new THREE.Box3();
      for (const key of ['clip', 'host']) {
        if (!parts[key]) continue;
        const g = parts[key].children[0].geometry;
        g.computeBoundingBox();
        b.union(g.boundingBox);
      }
      const lo = b.min.getComponent(axis);
      const at = lo + (b.max.getComponent(axis) - lo) * Number($('#sectionPos').value);
      const normal = new THREE.Vector3().setComponent(axis, -1);
      planes.push(new THREE.Plane(normal, at).applyMatrix4(world.matrixWorld));
    }
    if (before !== planes.length) scene.traverse((o) => { if (o.material?.clippingPlanes === planes) o.material.needsUpdate = true; });
  }

  // click = press and release without dragging
  let down = null;
  renderer.domElement.addEventListener('pointerdown', (ev) => { down = [ev.clientX, ev.clientY]; });
  renderer.domElement.addEventListener('pointerup', (ev) => {
    if (!state.placing || !down || ev.button !== 0 || Math.hypot(ev.clientX - down[0], ev.clientY - down[1]) > 4) return;
    const mesh = parts.host?.children[0];
    if (!mesh) return;
    const rect = renderer.domElement.getBoundingClientRect();
    const ray = new THREE.Raycaster();
    ray.setFromCamera(new THREE.Vector2(((ev.clientX - rect.left) / rect.width) * 2 - 1, 1 - ((ev.clientY - rect.top) / rect.height) * 2), camera);
    const hit = ray.intersectObject(mesh, false).find((x) => planes.every((p) => p.distanceToPoint(x.point) >= 0));
    if (hit) place(mesh.worldToLocal(hit.point.clone()).toArray(), hit.face.normal.toArray());
  });

  new ResizeObserver(() => {
    const { clientWidth: w, clientHeight: h } = box;
    if (!w || !h) return;
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
  }).observe(box);
  renderer.setAnimationLoop(() => { controls.update(); renderer.render(scene, camera); });

  return { show, fit, section };
})();

/* ---------- parameter diagram ---------- */

const guide = (() => {
  const panel = $('#guide');
  const host = $('#guideSvg');
  let loading = null;
  let current = null;

  function highlight(code) {
    host.querySelectorAll('[data-dim]').forEach((el) => el.classList.toggle('on', Boolean(code) && el.dataset.dim === code));
  }

  function load() {
    loading ??= fetch('dimensions.svg').then((r) => r.text()).then((text) => {
      host.innerHTML = text;
      host.querySelectorAll('[data-dim]').forEach((g) => {
        g.addEventListener('mouseenter', () => highlight(g.dataset.dim));
        g.addEventListener('mouseleave', () => highlight(current));
        g.addEventListener('click', () => {
          const rows = [...document.querySelectorAll(`.field[data-dim="${g.dataset.dim}"]`)];
          const row = rows.find((r) => r.offsetParent);
          if (!row) { current = g.dataset.dim; highlight(current); return; }
          row.scrollIntoView({ block: 'center' });
          row.querySelector('input, select').focus();
        });
      });
      highlight(current);
    });
    return loading;
  }

  function open(on) {
    panel.hidden = !on;
    $('#guideBtn').classList.toggle('on', on);
    store.set('guide', on);
    if (on) load();
  }

  return {
    init() {
      $('#guideBtn').addEventListener('click', () => open(panel.hidden));
      $('#guideClose').addEventListener('click', () => open(false));
      $('#form').addEventListener('focusin', (ev) => {
        current = ev.target.closest('[data-dim]')?.dataset.dim ?? null;
        highlight(current);
      });
      open(store.get('guide', false));
    },
    show(code) { current = code; open(true); load().then(() => highlight(code)); },
  };
})();

/* ---------- start ---------- */

const MODES = { dark: '☾ Dark', light: '☀ Light', system: '◐ System' };
function applyTheme() {
  const mode = store.get('theme', 'dark');
  const light = mode === 'light' || (mode === 'system' && matchMedia('(prefers-color-scheme: light)').matches);
  document.documentElement.dataset.theme = light ? 'light' : 'dark';
  $('#themeBtn').textContent = MODES[mode];
  if (state.result) viewer.show(state.result);
}

function wire() {
  $('#configSelect').addEventListener('change', (ev) => {
    const name = ev.target.value;
    if (!name || !mayDiscard()) { ev.target.value = state.name || ''; return; }
    loadConfig(name).catch((e) => banner(e.message));
  });
  $('#newBtn').addEventListener('click', (ev) => { ev.stopPropagation(); $('#newMenu').hidden = !$('#newMenu').hidden; });
  document.addEventListener('click', () => { $('#newMenu').hidden = true; });
  $('#newMenu').querySelectorAll('button').forEach((b) => b.addEventListener('click', () => {
    if (b.dataset.template === 'copy') setConfig(null, state.values);
    else if (mayDiscard()) setConfig(null, TEMPLATES[b.dataset.template]);
  }));
  $('#saveBtn').addEventListener('click', () => save(false));
  $('#saveAsBtn').addEventListener('click', () => save(true));
  $('#exportBtn').addEventListener('click', exportFiles);
  $('#placeBtn').addEventListener('click', () => setPlacing(!state.placing));
  $('#turnBtn').addEventListener('click', turn);
  $('#centerMode').value = store.get('center', '');
  $('#centerMode').addEventListener('change', (ev) => { store.set('center', ev.target.value); if (ev.target.value) recenter(); });
  guide.init();
  $('#fitBtn').addEventListener('click', () => viewer.fit());
  $('#zoomBtn').addEventListener('click', () => viewer.fit(['clip']));
  $('#sectionAxis').addEventListener('change', viewer.section);
  $('#sectionPos').addEventListener('input', viewer.section);
  $('#stlFile').addEventListener('change', (ev) => { if (ev.target.files[0]) upload(ev.target.files[0]); ev.target.value = ''; });
  $('#themeBtn').addEventListener('click', () => {
    const keys = Object.keys(MODES);
    store.set('theme', keys[(keys.indexOf(store.get('theme', 'dark')) + 1) % keys.length]);
    applyTheme();
  });
  matchMedia('(prefers-color-scheme: light)').addEventListener('change', applyTheme);
  addEventListener('keydown', (ev) => {
    if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === 's') { ev.preventDefault(); save(false); }
    if (ev.key === 'Escape') setPlacing(false);
  });
  addEventListener('beforeunload', (ev) => { if (isDirty()) ev.preventDefault(); });
}

async function init() {
  applyTheme();
  try {
    const data = await api('init');
    if (!data.current) notice = 'The tool was updated, but its old server is still running. Close its black console window, run start-ui.bat again and reload this page.';
    Object.assign(state, { defaults: data.defaults, configs: data.configs, models: data.models, materials: data.materials, grips: data.grips });
    buildForm();
    wire();
    const last = store.get('last', null);
    const first = state.configs.includes(last) ? last : state.configs[0];
    if (first) await loadConfig(first); else setConfig(null, TEMPLATES.clip);
  } catch (e) { banner(`Cannot start: ${e.message}`); }
}

init();
