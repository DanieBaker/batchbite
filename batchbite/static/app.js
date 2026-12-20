/* BatchBite front end: hash-routed single page app, no build step, no external deps. */
'use strict';

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const view = $('#view');
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let META = { nutrients: [], camera: false, ocr: false };
let cleanup = [];          // functions to run when leaving a view
let lastOcrReady = null;

// ---------------------------------------------------------------- helpers
async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: {} };
  if (opts.body instanceof FormData) init.body = opts.body;
  else if (opts.body !== undefined) {
    init.body = JSON.stringify(opts.body);
    init.headers['Content-Type'] = 'application/json';
  }
  const res = await fetch(path, init);
  let data = null;
  try { data = await res.json(); } catch (_) { /* empty */ }
  if (!res.ok && !opts.allow?.includes(res.status)) {
    const err = new Error(data?.error || res.statusText);
    err.status = res.status; err.data = data;
    throw err;
  }
  return { status: res.status, data };
}

function toast(msg, kind = '', onTap = null, ms = 2500) {
  const box = $('#toasts');
  while (box.children.length >= 2) box.firstChild.remove();   // keep the screen clear
  const t = document.createElement('div');
  t.className = 'toast ' + kind;
  t.textContent = msg;
  if (onTap) t.addEventListener('click', () => { t.remove(); onTap(); });
  $('#toasts').appendChild(t);
  setTimeout(() => t.remove(), ms);
}

function fmt(n, d = 1) {
  if (n === null || n === undefined || n === '') return '–';
  const v = Number(n);
  return Number.isInteger(v) ? String(v) : v.toFixed(d).replace(/\.0+$/, '');
}
function fmtServ(n) {
  const v = Number(n);
  const fr = { 0.25: '¼', 0.5: '½', 0.75: '¾' };
  const whole = Math.floor(v), rest = +(v - whole).toFixed(2);
  if (fr[rest]) return (whole ? whole : '') + fr[rest];
  return fmt(v, 2);
}
function macroLine(n) {
  if (!n) return '<span class="muted">waiting for label…</span>';
  return `<span class="macros"><span class="m-kcal"><b>${fmt(n.calories, 0)}</b> kcal</span>
    <span class="m-p">P <b>${fmt(n.protein)}</b></span><span class="m-c">C <b>${fmt(n.carbs)}</b></span>
    <span class="m-f">F <b>${fmt(n.fat)}</b></span></span>`;
}
function macroCards(n, label) {
  return `<div class="macro-grid">
    <div class="macro-card"><div class="v m-kcal">${fmt(n.calories, 0)}</div><div class="l">kcal${label ? ' ' + label : ''}</div></div>
    <div class="macro-card"><div class="v m-p">${fmt(n.protein)}g</div><div class="l">protein</div></div>
    <div class="macro-card"><div class="v m-c">${fmt(n.carbs)}g</div><div class="l">carbs</div></div>
    <div class="macro-card"><div class="v m-f">${fmt(n.fat)}g</div><div class="l">fat</div></div>
  </div>
  <div class="extra-grid"><div>Fiber ${fmt(n.fiber)}g</div><div>Sugar ${fmt(n.sugar)}g</div>
    <div>Sat fat ${fmt(n.sat_fat)}g</div><div>Sodium ${fmt(n.sodium, 0)}mg</div></div>`;
}
function servingText(f) {
  const parts = [];
  if (f.serving_desc) parts.push(f.serving_desc);
  if (f.serving_size) parts.push(`${fmt(f.serving_size)} ${f.serving_unit || 'g'}`);
  if (parts.length === 2 && parts[0].replace(/\s/g, '').toLowerCase() === parts[1].replace(/\s/g, '').toLowerCase()) parts.pop();
  return parts.length === 2 ? `${parts[0]} (${parts[1]})` : (parts[0] || '1 serving');
}
function foodPerServing(f) {
  const o = {};
  for (const k of ['calories', 'protein', 'carbs', 'fat']) o[k] = f[k];
  return o;
}
function srcBadge(src) {
  const label = { user: 'mine', ocr: 'label', fdc_branded: 'USDA', fdc_sr_legacy: 'USDA', fdc_foundation: 'USDA' }[src] || src;
  return `<span class="src ${esc(src)}">${esc(label)}</span>`;
}
function setTitle(t) { $('#title').textContent = t; document.title = 'BatchBite – ' + t; }
function go(hash) { location.hash = hash; }
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

// ---------------------------------------------------------------- modal
function modal({ title, body, foot = '', full = false, onClose }) {
  const back = document.createElement('div');
  back.className = 'modal-back';
  back.innerHTML = `<div class="modal ${full ? 'full' : ''}">
    <div class="mhead"><div class="grow">${title}</div><button class="btn ghost small" data-close>✕</button></div>
    <div class="mbody">${body}</div>${foot ? `<div class="mfoot">${foot}</div>` : ''}</div>`;
  document.body.appendChild(back);
  const m = {
    el: back,
    close(result) {
      if (!back.isConnected) return;
      Keyboard.hide();
      back.remove();
      onClose?.(result);
    },
  };
  $('[data-close]', back).addEventListener('click', () => m.close(null));
  return m;
}
function closeAllModals() { $$('.modal-back').forEach(m => m.remove()); }

function confirmBox(text, okLabel = 'OK', danger = false) {
  return new Promise(resolve => {
    const m = modal({
      title: 'Confirm', body: `<p>${esc(text)}</p>`,
      foot: `<button class="btn" data-no>Cancel</button><button class="btn ${danger ? 'danger' : 'primary'}" data-yes>${esc(okLabel)}</button>`,
      onClose: r => resolve(!!r),
    });
    $('[data-no]', m.el).onclick = () => m.close(false);
    $('[data-yes]', m.el).onclick = () => m.close(true);
  });
}

// ---------------------------------------------------------------- servings dialog
/* Ask how many servings are being used. Supports servings or grams (when the
 * food's serving size is known), a stepper, quick chips and a numpad. */
function askServings({ food = null, title = 'How much are you using?', initial = 1, okLabel = 'Add' }) {
  return new Promise(resolve => {
    const canGrams = food && food.serving_size && ['g', 'ml'].includes((food.serving_unit || 'g').toLowerCase());
    const unit = (food?.serving_unit || 'g').toLowerCase();
    let mode = 'serv';
    let text = String(initial);
    let fresh = true;    // first numpad press replaces the value

    const body = `
      ${food ? `<div class="name" style="font-weight:700">${esc(food.name)} ${food.brand ? `<span class="muted small">${esc(food.brand)}</span>` : ''}</div>
      <div class="muted small">1 serving = ${esc(servingText(food))} · ${macroLine(foodPerServing(food))}</div>` :
      '<div class="muted">Nutrition will be filled in once the label has been read.</div>'}
      <div class="spacer"></div>
      <div class="serv">
        <div>
          ${canGrams ? `<div class="seg" data-mode><button data-m="serv" class="on">Servings</button><button data-m="grams">${unit === 'ml' ? 'ml' : 'Grams'}</button></div><div class="spacer"></div>` : ''}
          <div class="stepper"><button data-step="-1">−</button><div class="big-value grow" data-val></div><button data-step="1">+</button></div>
          <div class="spacer"></div>
          <div class="chips" data-chips></div>
          <div class="spacer"></div>
          <div data-result></div>
        </div>
        <div class="numpad">${['7', '8', '9', '4', '5', '6', '1', '2', '3', '.', '0', '⌫'].map(k => `<button data-k="${k}">${k}</button>`).join('')}</div>
      </div>`;
    const m = modal({
      title: esc(title), body,
      foot: `<button class="btn" data-cancel>Cancel</button><button class="btn primary" data-ok>${esc(okLabel)}</button>`,
      onClose: r => resolve(r ?? null),
    });
    const valEl = $('[data-val]', m.el);

    function value() { const v = parseFloat(text); return isNaN(v) ? 0 : v; }
    function servings() { return mode === 'serv' ? value() : value() / food.serving_size; }
    function chips() {
      const list = mode === 'serv' ? [['¼', 0.25], ['½', 0.5], ['1', 1], ['2', 2], ['4', 4], ['8', 8]]
        : [[100, 100], [250, 250], [400, 400], [500, 500], [1000, 1000]].map(([a, b]) => [String(a), b]);
      $('[data-chips]', m.el).innerHTML = list.map(([l, v]) => `<button data-chip="${v}">${l}${mode === 'serv' ? '' : unit}</button>`).join('');
    }
    function update() {
      valEl.textContent = (text || '0') + (mode === 'grams' ? ' ' + unit : '');
      const s = servings();
      const out = $('[data-result]', m.el);
      if (food) {
        const n = {};
        for (const k of ['calories', 'protein', 'carbs', 'fat']) n[k] = (food[k] || 0) * s;
        out.innerHTML = `<div class="muted small">${mode === 'grams' ? `= ${fmt(s, 2)} servings · ` : (canGrams ? `= ${fmt(s * food.serving_size, 0)} ${unit} · ` : '')}adds</div>${macroLine(n)}`;
      }
      $('[data-ok]', m.el).disabled = !(s > 0);
    }
    $$('.numpad button', m.el).forEach(b => b.addEventListener('click', () => {
      const k = b.dataset.k;
      if (k === '⌫') { text = fresh ? '' : text.slice(0, -1); }
      else if (k === '.') { if (fresh) text = '0.'; else if (!text.includes('.')) text += '.'; }
      else { text = (fresh || text === '0') ? k : text + k; }
      fresh = false;
      update();
    }));
    $$('[data-step]', m.el).forEach(b => b.addEventListener('click', () => {
      const step = mode === 'serv' ? 0.5 : 25;
      const v = Math.max(0, +(value() + step * +b.dataset.step).toFixed(2));
      text = String(v); fresh = true; update();
    }));
    $('[data-chips]', m.el).addEventListener('click', e => {
      const b = e.target.closest('[data-chip]');
      if (b) { text = b.dataset.chip; fresh = true; update(); }
    });
    $$('[data-mode] button', m.el).forEach(b => b.addEventListener('click', () => {
      const s = servings();
      mode = b.dataset.m;
      $$('[data-mode] button', m.el).forEach(x => x.classList.toggle('on', x === b));
      text = String(mode === 'serv' ? +s.toFixed(2) : Math.round(s * food.serving_size));
      fresh = true; chips(); update();
    }));
    $('[data-cancel]', m.el).onclick = () => m.close(null);
    $('[data-ok]', m.el).onclick = () => m.close(+servings().toFixed(4));
    chips(); update();
  });
}

// ---------------------------------------------------------------- food picker (search)
function pickFood({ title = 'Find a food', initial = '' } = {}) {
  return new Promise(resolve => {
    const m = modal({
      title: esc(title), full: true,
      body: `<input class="search-box" data-kb="text" data-cap="off" inputmode="none" placeholder="Search foods (e.g. black beans)" value="${esc(initial)}">
        <div class="spacer"></div><div class="list" data-results><div class="empty">Type to search</div></div>`,
      foot: `<button class="btn" data-new>＋ New food</button>`,
      onClose: r => resolve(r ?? null),
    });
    const input = $('input', m.el);
    const results = $('[data-results]', m.el);
    let seq = 0;
    const search = debounce(async () => {
      const q = input.value.trim();
      const my = ++seq;
      if (!q) { results.innerHTML = '<div class="empty">Type to search</div>'; return; }
      const { data } = await api('/api/foods?q=' + encodeURIComponent(q));
      if (my !== seq) return;
      results.innerHTML = data.foods.length ? data.foods.map(foodRow).join('') : '<div class="empty">No matches. Add it as a new food.</div>';
      m.foods = data.foods;
    }, 250);
    input.addEventListener('input', search);
    input.addEventListener('kbdone', e => e.preventDefault());
    results.addEventListener('click', e => {
      const row = e.target.closest('[data-food]');
      if (row) m.close(m.foods.find(f => f.id === +row.dataset.food));
    });
    $('[data-new]', m.el).onclick = async () => {
      const food = await foodFormModal({ name: input.value.trim() });
      if (food) m.close(food);
    };
    setTimeout(() => { input.focus(); if (initial) search(); }, 50);
  });
}

function foodRow(f) {
  return `<div class="item" data-food="${f.id}">
    <div class="main"><div class="name">${esc(f.name)}${srcBadge(f.source)}</div>
    <div class="meta">${f.brand ? esc(f.brand) + ' · ' : ''}${esc(servingText(f))}</div></div>
    ${macroLine(foodPerServing(f))}</div>`;
}

// ---------------------------------------------------------------- food form
function foodFormHtml(f = {}) {
  const txt = (key, label, req, extra = '') => `<div class="field ${extra}" data-field="${key}"><label>${label}${req ? ' <span class="req">*</span>' : ''}</label>
    <input data-kb="text" inputmode="none" name="${key}" value="${esc(f[key] ?? '')}" autocomplete="off"><div class="err"></div></div>`;
  const num = (key, label, req, unit) => `<div class="field" data-field="${key}"><label>${label}${unit ? ` (${unit})` : ''}${req ? ' <span class="req">*</span>' : ''}</label>
    <input data-kb="num" inputmode="none" name="${key}" value="${esc(f[key] ?? '')}" autocomplete="off"><div class="err"></div></div>`;
  return `<form class="food-form" onsubmit="return false">
    <div class="form">
      ${txt('name', 'Name', true, 'full')}
      ${txt('brand', 'Brand', false)}
      ${num('barcode', 'Barcode', false)}
      ${num('serving_size', 'Serving size', false)}
      ${txt('serving_unit', 'Unit (g / ml)', false)}
      ${txt('serving_desc', 'Serving description (e.g. ½ cup)', false, 'full')}
    </div>
    <h3>Nutrition per serving</h3>
    <div class="form nutrients">
      ${META.nutrients.map(n => num(n.key, n.label, n.required, n.unit)).join('')}
    </div></form>`;
}
function readFoodForm(root) {
  const data = {};
  $$('input[name]', root).forEach(i => { data[i.name] = i.value.trim(); });
  if (!data.serving_unit && data.serving_size) data.serving_unit = 'g';
  return data;
}
function showFieldErrors(root, fields) {
  $$('.field', root).forEach(f => { f.classList.remove('error'); $('.err', f).textContent = ''; });
  let first = null;
  for (const [k, msg] of Object.entries(fields || {})) {
    const f = $(`[data-field="${k}"]`, root);
    if (f) { f.classList.add('error'); $('.err', f).textContent = msg; first = first || f; }
  }
  first?.scrollIntoView({ block: 'center' });
}
async function submitFood(root, url, method = 'POST') {
  try {
    const { data } = await api(url, { method, body: readFoodForm(root) });
    return data.food || data;
  } catch (e) {
    if (e.data?.fields) { showFieldErrors(root, e.data.fields); toast('Please fix the highlighted fields', 'bad'); }
    else toast(e.message, 'bad');
    return null;
  }
}
function foodFormModal(initial = {}) {
  return new Promise(resolve => {
    const m = modal({
      title: initial.id ? 'Edit food' : 'New food', full: true, body: foodFormHtml(initial),
      foot: `<button class="btn" data-cancel>Cancel</button><button class="btn primary" data-save>Save</button>`,
      onClose: r => resolve(r ?? null),
    });
    $('[data-cancel]', m.el).onclick = () => m.close(null);
    $('[data-save]', m.el).onclick = async () => {
      const food = await submitFood(m.el, initial.id ? `/api/foods/${initial.id}` : '/api/foods', initial.id ? 'PUT' : 'POST');
      if (food) { toast('Food saved', 'ok'); m.close(food); }
    };
  });
}

// ---------------------------------------------------------------- camera capture (label photo)
function captureLabel() {
  return new Promise(resolve => {
    api('/api/scan/pause', { method: 'POST', body: { paused: true } });
    const m = modal({
      title: '📷 Photo of the nutrition table', full: true,
      body: `<div class="cam" style="max-height:100%;aspect-ratio:auto;height:100%"><img src="/camera/stream?t=${Date.now()}" alt=""><div class="overlay">Hold the Nutrition Facts panel flat, filling the frame. Avoid glare.</div></div>`,
      foot: `<button class="btn" data-cancel>Cancel</button><button class="btn primary" data-shot><span class="icon">📸</span> Capture</button>`,
      onClose: r => { $('img', m.el)?.removeAttribute('src'); resolve(r ?? null); },
    });
    $('.mbody', m.el).style.padding = '6px';
    $('[data-cancel]', m.el).onclick = () => m.close(null);
    $('[data-shot]', m.el).onclick = () => m.close(true);
  });
}

// ---------------------------------------------------------------- views
const routes = [
  [/^#?\/?$/, viewHome],
  [/^#\/cook\/(\d+)$/, viewCook],
  [/^#\/finish\/(\d+)$/, viewFinish],
  [/^#\/recipes$/, viewRecipes],
  [/^#\/recipe\/(\d+)$/, viewRecipe],
  [/^#\/shopping\/(\d+)$/, viewShopping],
  [/^#\/foods$/, viewFoods],
  [/^#\/food\/(new|\d+)$/, viewFood],
  [/^#\/ocr$/, viewOcrList],
  [/^#\/ocr\/(\d+)$/, viewOcrReview],
];

async function router() {
  cleanup.forEach(fn => { try { fn(); } catch (_) { /* ignore */ } });
  cleanup = [];
  closeAllModals();
  Keyboard.hide();
  view.className = '';
  const hash = location.hash || '#/';
  for (const [re, fn] of routes) {
    const m = hash.match(re);
    if (m) {
      try { await fn(...m.slice(1)); } catch (e) { console.error(e); view.innerHTML = `<div class="empty">Error: ${esc(e.message)}</div>`; }
      view.scrollTop = 0;
      return;
    }
  }
  go('#/');
}

// ---- Home
async function viewHome() {
  setTitle('BatchBite');
  const { data: st } = await api('/api/status');
  const active = st.active_recipe;
  view.innerHTML = `<div class="tiles">
    ${active ? `<div class="tile primary" data-go="#/cook/${active.id}"><span class="icon">🍲</span>Continue cooking<span class="sub">${esc(active.name)}</span></div>` : ''}
    <div class="tile ${active ? '' : 'primary'}" data-act="new"><span class="icon">＋</span>Start new batch<span class="sub">Scan as you cook</span></div>
    <div class="tile" data-go="#/recipes"><span class="icon">📒</span>Saved recipes<span class="sub">Review &amp; shopping lists</span></div>
    <div class="tile" data-go="#/foods"><span class="icon">🥫</span>Foods<span class="sub">Search, add &amp; edit</span></div>
    <div class="tile" data-go="#/ocr"><span class="icon">🏷️</span>Label queue<span class="sub">${st.ocr.queued} reading · ${st.ocr.ready} to review</span></div>
  </div>`;
  view.onclick = async e => {
    const t = e.target.closest('.tile');
    if (!t) return;
    if (t.dataset.go) go(t.dataset.go);
    if (t.dataset.act === 'new') {
      if (active && !(await confirmBox(`"${active.name}" is still in progress. Start another batch anyway?`, 'Start new'))) return;
      const { data } = await api('/api/recipes', { method: 'POST', body: {} });
      go('#/cook/' + data.id);
    }
  };
  cleanup.push(() => { view.onclick = null; });
}

// ---- Cook (scan screen)
async function viewCook(id) {
  let recipe = (await api('/api/recipes/' + id)).data;
  if (recipe.status === 'done') {
    // Re-open a finished recipe for editing
    recipe = (await api('/api/recipes/' + id, { method: 'PUT', body: { status: 'cooking' } })).data;
  }
  setTitle(recipe.name);
  view.className = 'flush';
  view.innerHTML = `<div class="cook">
    <div class="left">
      <div class="cam" data-cam>${META.camera ? `<img alt="camera" data-stream><div class="guide"></div><div class="overlay" data-camstatus>Point a barcode at the camera</div>` : '<div class="off">Camera disabled</div>'}</div>
      <div class="tools">
        <button class="btn" data-act="search"><span class="icon">🔍</span>Search</button>
        <button class="btn" data-act="barcode"><span class="icon">⌨️</span>Type code</button>
        <button class="btn" data-act="photo"><span class="icon">📷</span>Label photo</button>
        <button class="btn" data-act="new"><span class="icon">＋</span>New food</button>
      </div>
    </div>
    <div class="right">
      <div class="items" data-items></div>
      <div class="foot">
        <div class="grow"><div class="small muted">Whole batch</div><div data-totals></div></div>
        <button class="btn primary" data-act="finish">Finish ›</button>
      </div>
    </div></div>`;

  const itemsEl = $('[data-items]', view);
  function renderItems() {
    $('[data-totals]', view).innerHTML = macroLine(recipe.totals);
    if (!recipe.items.length) {
      itemsEl.innerHTML = `<div class="empty">Scan the barcode of each ingredient as you add it.<br><br>No barcode? Use <b>Search</b> or <b>New food</b>.</div>`;
      return;
    }
    itemsEl.innerHTML = '<div class="list">' + recipe.items.slice().reverse().map(it => it.food_id ? `
      <div class="item" data-item="${it.id}">
        <div class="servings-pill">${fmtServ(it.servings)}×</div>
        <div class="main"><div class="name">${esc(it.name)}</div><div class="meta">${it.brand ? esc(it.brand) + ' · ' : ''}${esc(servingText(it))}</div></div>
        ${macroLine(it.nutrition)}
      </div>` : `
      <div class="item pending" data-item="${it.id}">
        <div class="servings-pill">${fmtServ(it.servings)}×</div>
        <div class="main"><div class="name">Unknown item ${it.ocr_barcode ? esc(it.ocr_barcode) : ''}</div>
        <div class="meta">${it.ocr_status === 'done' || it.ocr_status === 'failed' ? '🏷️ Label ready – tap to review' : '⏳ Reading nutrition label…'}</div></div>
      </div>`).join('') + '</div>';
  }
  renderItems();

  async function addFood(food, initial = 1) {
    const existing = recipe.items.find(i => i.food_id === food.id);
    const s = await askServings({ food, title: existing ? `Already added ${fmtServ(existing.servings)}× – add more?` : 'How many servings?', initial });
    if (!s) return;
    recipe = (await api(`/api/recipes/${id}/items`, { method: 'POST', body: { food_id: food.id, servings: s, merge: !!existing } })).data;
    renderItems();
    toast(`Added ${fmtServ(s)}× ${food.name}`, 'ok');
  }

  async function photoFlow(barcode = null) {
    if (!META.camera) { toast('No camera available', 'bad'); return; }
    if (!(await captureLabel())) return;
    // Grab the frame immediately (server-side), then ask how much is being used
    let job;
    try {
      job = (await api('/api/ocr', { method: 'POST', body: { barcode, recipe_id: +id } })).data;
    } catch (e) { toast('Capture failed: ' + e.message, 'bad'); return; }
    toast('Photo taken – reading it in the background', 'ok');
    const s = await askServings({ title: 'How many servings are you using?', okLabel: 'Add to batch', initial: 1 });
    if (s) {
      await api(`/api/recipes/${id}/items`, { method: 'POST', body: { ocr_job_id: job.id, servings: s } });
    } else {
      toast('Not added to the batch. The label is still in the queue.', '', null, 4500);
    }
    recipe = (await api('/api/recipes/' + id)).data;
    renderItems();
    return job;
  }

  async function handleCode(code) {
    const { status, data } = await api('/api/foods/barcode/' + encodeURIComponent(code), { allow: [404] });
    if (status === 200) return addFood(data.food);
    const pending = data.pending_ocr;
    const choice = await new Promise(resolve => {
      const m = modal({
        title: 'Barcode not found',
        body: `<p class="muted">No food found for <b>${esc(code)}</b>.${pending ? ' A label photo for this barcode is already in the queue.' : ''}</p>
          <div class="choice-grid">
            ${META.camera && META.ocr ? `<button class="btn primary" data-c="photo"><span class="icon">📷</span>Photo of nutrition table</button>` : ''}
            <button class="btn" data-c="manual"><span class="icon">⌨️</span>Enter nutrition</button>
            <button class="btn" data-c="search"><span class="icon">🔍</span>Search by name</button>
            ${pending ? `<button class="btn" data-c="queue"><span class="icon">🏷️</span>Open queued label</button>` : ''}
          </div>`,
        onClose: r => resolve(r),
      });
      $$('[data-c]', m.el).forEach(b => b.onclick = () => m.close(b.dataset.c));
    });
    if (choice === 'photo') return photoFlow(code);
    if (choice === 'manual') { const f = await foodFormModal({ barcode: code }); if (f) return addFood(f); }
    if (choice === 'search') {
      const f = await pickFood({ title: `Search for ${code}` });
      if (f) {
        if (!f.barcode && await confirmBox(`Save barcode ${code} on "${f.name}" so it scans next time?`, 'Save barcode')) {
          await api('/api/foods/' + f.id, { method: 'PUT', body: { barcode: code } });
        }
        return addFood(f);
      }
    }
    if (choice === 'queue') go('#/ocr/' + pending.id);
  }

  // Barcode polling
  let busy = false, seq = null, stopped = false;
  const camStatus = $('[data-camstatus]', view);
  async function poll() {
    if (stopped) return;
    try {
      const { data } = await api('/api/scan/events' + (seq === null ? '' : '?since=' + seq));
      if (camStatus) camStatus.textContent = data.camera.error ? '⚠️ ' + data.camera.error
        : (data.camera.running ? 'Point a barcode at the camera' : 'Starting camera…');
      const first = seq === null;
      seq = data.seq;
      if (!first && data.events.length && !busy && !$('.modal-back')) {
        busy = true;
        await api('/api/scan/pause', { method: 'POST', body: { paused: true } });
        try { await handleCode(data.events[data.events.length - 1].code); }
        finally {
          busy = false;
          // drop anything scanned while the dialog was open
          seq = (await api('/api/scan/events')).data.seq;
          await api('/api/scan/pause', { method: 'POST', body: { paused: false } });
        }
      }
    } catch (_) { /* server restarting etc. */ }
    setTimeout(poll, 400);
  }
  // Refresh while label photos are being read so placeholders update by themselves
  const pendingTimer = setInterval(async () => {
    if (busy || $('.modal-back') || !recipe.items.some(i => !i.food_id)) return;
    const fresh = (await api('/api/recipes/' + id)).data;
    if (JSON.stringify(fresh.items.map(i => [i.id, i.ocr_status, i.food_id])) !==
        JSON.stringify(recipe.items.map(i => [i.id, i.ocr_status, i.food_id]))) { recipe = fresh; renderItems(); }
  }, 4000);
  cleanup.push(() => clearInterval(pendingTimer));
  if (META.camera) {
    $('[data-stream]', view).src = '/camera/stream?t=' + Date.now();
    api('/api/scan/pause', { method: 'POST', body: { paused: false } });
    poll();
  }
  cleanup.push(() => {
    stopped = true;
    const img = $('[data-stream]', view);
    if (img) img.removeAttribute('src');   // closes the MJPEG connection
  });

  async function withPause(fn) {
    busy = true;
    await api('/api/scan/pause', { method: 'POST', body: { paused: true } });
    try { await fn(); } finally {
      busy = false;
      if (!stopped) await api('/api/scan/pause', { method: 'POST', body: { paused: false } });
    }
  }

  view.querySelector('.cook').addEventListener('click', e => {
    const act = e.target.closest('[data-act]')?.dataset.act;
    const itemEl = e.target.closest('[data-item]');
    if (act === 'finish') return go('#/finish/' + id);
    if (act === 'search') return withPause(async () => { const f = await pickFood(); if (f) await addFood(f); });
    if (act === 'new') return withPause(async () => { const f = await foodFormModal({}); if (f) await addFood(f); });
    if (act === 'photo') return withPause(() => photoFlow(null));
    if (act === 'barcode') return withPause(async () => {
      const code = await typeBarcode();
      if (code) await handleCode(code);
    });
    if (itemEl) return withPause(() => editItem(+itemEl.dataset.item));
  });

  async function editItem(itemId) {
    const it = recipe.items.find(i => i.id === itemId);
    if (!it) return;
    if (!it.food_id) {
      const choice = await new Promise(resolve => {
        const m = modal({
          title: 'Unknown item',
          body: `<p class="muted">${it.ocr_status === 'done' || it.ocr_status === 'failed' ? 'The label has been read and is ready to review.' : 'The label is still being read. You can review it once it finishes.'}</p>`,
          foot: `<button class="btn danger" data-c="del">Remove</button><button class="btn" data-c="servings">Change servings</button>
                 ${it.ocr_job_id ? `<button class="btn primary" data-c="review">Review label</button>` : ''}`,
          onClose: resolve,
        });
        $$('[data-c]', m.el).forEach(b => b.onclick = () => m.close(b.dataset.c));
      });
      if (choice === 'review') go('#/ocr/' + it.ocr_job_id);
      if (choice === 'del') { recipe = (await api('/api/items/' + itemId, { method: 'DELETE' })).data; renderItems(); }
      if (choice === 'servings') {
        const s = await askServings({ title: 'Servings used', initial: it.servings, okLabel: 'Save' });
        if (s) { recipe = (await api('/api/items/' + itemId, { method: 'PUT', body: { servings: s } })).data; renderItems(); }
      }
      return;
    }
    const choice = await new Promise(resolve => {
      const m = modal({
        title: esc(it.name),
        body: `<div class="muted small">${esc(servingText(it))}</div><div class="spacer"></div>${macroCards(it.nutrition, 'in batch')}`,
        foot: `<button class="btn danger" data-c="del">Remove</button><button class="btn" data-c="food">Edit food</button><button class="btn primary" data-c="servings">Change amount</button>`,
        onClose: resolve,
      });
      $$('[data-c]', m.el).forEach(b => b.onclick = () => m.close(b.dataset.c));
    });
    if (choice === 'del') {
      recipe = (await api('/api/items/' + itemId, { method: 'DELETE' })).data; renderItems();
    } else if (choice === 'servings') {
      const s = await askServings({ food: it, title: 'Servings used', initial: it.servings, okLabel: 'Save' });
      if (s) { recipe = (await api('/api/items/' + itemId, { method: 'PUT', body: { servings: s } })).data; renderItems(); }
    } else if (choice === 'food') {
      const food = (await api('/api/foods/' + it.food_id)).data;
      if (await foodFormModal(food)) { recipe = (await api('/api/recipes/' + id)).data; renderItems(); }
    }
  }
}

function typeBarcode() {
  return new Promise(resolve => {
    const m = modal({
      title: 'Type the barcode number',
      body: `<input class="search-box" data-kb="num" inputmode="none" placeholder="e.g. 012345678905">`,
      foot: `<button class="btn" data-cancel>Cancel</button><button class="btn primary" data-ok>Look up</button>`,
      onClose: r => resolve(r || null),
    });
    const input = $('input', m.el);
    const ok = () => { const v = input.value.replace(/\D/g, ''); if (v) m.close(v); };
    input.addEventListener('kbdone', ok);
    $('[data-cancel]', m.el).onclick = () => m.close(null);
    $('[data-ok]', m.el).onclick = ok;
    setTimeout(() => input.focus(), 50);
  });
}

// ---- Finish
async function viewFinish(id) {
  const recipe = (await api('/api/recipes/' + id)).data;
  setTitle('Finish: ' + recipe.name);
  let meals = recipe.meals || 4;
  view.innerHTML = `
    ${recipe.pending ? `<div class="item pending" data-go="#/ocr"><div class="main"><div class="name">⚠️ ${recipe.pending} item(s) still waiting on a label</div>
      <div class="meta">They aren't counted yet. You can finish now and review them later; totals update automatically.</div></div></div><div class="spacer"></div>` : ''}
    <div class="form">
      <div class="field full"><label>Recipe name</label><input data-kb="text" inputmode="none" name="name" value="${esc(recipe.name)}"></div>
    </div>
    <h3>How many meals did this make?</h3>
    <div class="row wrap">
      <div class="stepper"><button data-step="-1">−</button><input class="big-value" style="width:120px" data-kb="num" inputmode="none" name="meals" value="${meals}"><button data-step="1">+</button></div>
      <div class="chips">${[2, 4, 5, 6, 8, 10, 12].map(n => `<button data-meals="${n}">${n}</button>`).join('')}</div>
    </div>
    <h3>Per meal</h3>
    <div data-permeal></div>
    <h3>Notes</h3>
    <div class="field"><input data-kb="text" inputmode="none" name="notes" value="${esc(recipe.notes || '')}" placeholder="Containers, oven temp, tweaks…"></div>
    <div class="spacer"></div>
    <div class="row"><button class="btn" data-act="back">‹ Back to cooking</button><div class="grow"></div><button class="btn primary" data-act="save">Save recipe</button></div>
    <div class="spacer"></div>
    <div class="batch-line"><span class="muted">Whole batch</span>${macroLine(recipe.totals)}</div>`;
  const mealsInput = $('[name=meals]', view);
  function update() {
    const n = Math.max(1, parseInt(mealsInput.value, 10) || 1);
    meals = n;
    const per = {};
    for (const [k, v] of Object.entries(recipe.totals)) per[k] = v / n;
    $('[data-permeal]', view).innerHTML = macroCards(per);
  }
  mealsInput.addEventListener('input', update);
  view.onclick = async e => {
    const step = e.target.closest('[data-step]');
    if (step) { mealsInput.value = Math.max(1, (parseInt(mealsInput.value, 10) || 1) + +step.dataset.step); update(); }
    const chip = e.target.closest('[data-meals]');
    if (chip) { mealsInput.value = chip.dataset.meals; update(); }
    if (e.target.closest('[data-go]')) go(e.target.closest('[data-go]').dataset.go);
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'back') go('#/cook/' + id);
    if (act === 'save') {
      try {
        await api(`/api/recipes/${id}/finish`, { method: 'POST', body: { meals, name: $('[name=name]', view).value, notes: $('[name=notes]', view).value } });
        toast('Recipe saved', 'ok');
        go('#/recipe/' + id);
      } catch (err) { toast(err.message, 'bad'); }
    }
  };
  cleanup.push(() => { view.onclick = null; });
  update();
}

// ---- Recipes list
async function viewRecipes() {
  setTitle('Saved recipes');
  const { data } = await api('/api/recipes');
  view.innerHTML = data.recipes.length ? '<div class="list">' + data.recipes.map(r => `
    <div class="item ${r.status === 'cooking' ? 'pending' : ''}" data-r="${r.id}" data-status="${r.status}">
      <div class="main"><div class="name">${esc(r.name)}</div>
      <div class="meta">${r.status === 'cooking' ? '🍲 In progress' : esc((r.finished_at || '').slice(0, 10)) + ` · ${r.meals} meals`} · ${r.items} ingredients${r.pending ? ` · ${r.pending} pending` : ''}</div></div>
      ${r.per_meal ? `<div class="center"><div class="small muted">per meal</div>${macroLine(r.per_meal)}</div>` : ''}
    </div>`).join('') + '</div>' : '<div class="empty">No recipes yet. Start a batch from the home screen.</div>';
  view.onclick = e => {
    const r = e.target.closest('[data-r]');
    if (r) go((r.dataset.status === 'cooking' ? '#/cook/' : '#/recipe/') + r.dataset.r);
  };
  cleanup.push(() => { view.onclick = null; });
}

// ---- Recipe detail
async function viewRecipe(id) {
  let recipe = (await api('/api/recipes/' + id)).data;
  setTitle(recipe.name);
  function render() {
    view.innerHTML = `
      <div class="row wrap"><div class="grow"><h2 style="margin:0">${esc(recipe.name)}</h2>
        <div class="muted small">${esc((recipe.finished_at || recipe.created_at).slice(0, 16))}${recipe.notes ? ' · ' + esc(recipe.notes) : ''}</div></div>
        <div class="stepper"><button data-step="-1">−</button><div class="val">${recipe.meals || '–'}</div><button data-step="1">+</button></div><div class="muted">meals</div>
      </div>
      ${recipe.pending ? `<div class="spacer"></div><div class="item pending" data-go="#/ocr"><div class="main"><div class="name">⚠️ ${recipe.pending} item(s) waiting on a label review – not counted yet</div></div></div>` : ''}
      <h3>Per meal</h3>
      ${recipe.per_meal ? macroCards(recipe.per_meal) : '<div class="muted">Set the number of meals</div>'}
      <h3>Ingredients</h3><div class="batch-line"><span class="muted">Whole batch</span>${macroLine(recipe.totals)}</div>
      <table class="table"><tr><th>Food</th><th class="num">Servings</th><th class="num">Amount</th><th class="num">kcal</th><th class="num">P/C/F</th></tr>
      ${recipe.items.map(it => it.food_id ? `<tr><td>${esc(it.name)}${it.brand ? `<div class="muted small">${esc(it.brand)}</div>` : ''}</td>
        <td class="num">${fmtServ(it.servings)}</td><td class="num">${it.serving_size ? fmt(it.servings * it.serving_size, 0) + ' ' + esc(it.serving_unit || 'g') : '–'}</td>
        <td class="num">${fmt(it.nutrition.calories, 0)}</td><td class="num">${fmt(it.nutrition.protein, 0)}/${fmt(it.nutrition.carbs, 0)}/${fmt(it.nutrition.fat, 0)}</td></tr>`
        : `<tr><td colspan="5" class="muted">⏳ Unknown item (label pending) × ${fmtServ(it.servings)}</td></tr>`).join('')}
      </table>
      <div class="spacer"></div>
      <div class="row wrap">
        <button class="btn primary" data-act="again">🍲 Cook again</button>
        <button class="btn" data-act="shop">🛒 Shopping list</button>
        <button class="btn" data-act="edit">✏️ Edit ingredients</button>
        <div class="grow"></div>
        <button class="btn danger" data-act="delete">Delete</button>
      </div>`;
  }
  render();
  view.onclick = async e => {
    const step = e.target.closest('[data-step]');
    if (step) {
      const meals = Math.max(1, (recipe.meals || 1) + +step.dataset.step);
      recipe = (await api('/api/recipes/' + id, { method: 'PUT', body: { meals } })).data;
      return render();
    }
    if (e.target.closest('[data-go]')) return go(e.target.closest('[data-go]').dataset.go);
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'shop') go('#/shopping/' + id);
    if (act === 'edit') go('#/cook/' + id);
    if (act === 'again') {
      const { data } = await api('/api/recipes', { method: 'POST', body: { based_on: +id } });
      toast('Started from "' + recipe.name + '". Adjust amounts as you go.', 'ok');
      go('#/cook/' + data.id);
    }
    if (act === 'delete' && await confirmBox(`Delete "${recipe.name}"?`, 'Delete', true)) {
      await api('/api/recipes/' + id, { method: 'DELETE' });
      go('#/recipes');
    }
  };
  cleanup.push(() => { view.onclick = null; });
}

// ---- Shopping list
async function viewShopping(id) {
  const base = (await api('/api/recipes/' + id)).data;
  setTitle('Shopping: ' + base.name);
  let target = base.meals || 1;
  const ticked = new Set(JSON.parse(localStorage.getItem('shop-' + id) || '[]'));
  async function render() {
    const scale = base.meals ? target / base.meals : 1;
    const { data } = await api(`/api/recipes/${id}/shopping?scale=${scale}`);
    view.innerHTML = `
      <div class="row wrap"><div class="grow muted">Quantities for</div>
        <div class="stepper"><button data-step="-1">−</button><div class="val">${target}</div><button data-step="1">+</button></div><div class="muted">meals ${scale !== 1 ? `(×${fmt(scale, 2)})` : ''}</div></div>
      <div class="spacer"></div>
      <table class="table">
      ${data.items.map(g => `<tr data-f="${g.food_id}" class="${ticked.has(g.food_id) ? 'done' : ''}">
        <td style="width:40px"><span class="check">${ticked.has(g.food_id) ? '✓' : ''}</span></td>
        <td>${esc(g.name)}${g.brand ? `<div class="muted small">${esc(g.brand)}${g.barcode ? ' · ' + esc(g.barcode) : ''}</div>` : ''}</td>
        <td class="num">${fmtServ(g.servings)} serv.</td>
        <td class="num">${g.amount ? fmt(g.amount, 0) + ' ' + esc(g.serving_unit || 'g') : (g.serving_desc ? esc(g.serving_desc) : '')}</td></tr>`).join('')}
      </table>
      ${base.pending ? `<p class="muted small">${base.pending} unknown item(s) not listed until their labels are reviewed.</p>` : ''}
      <div class="spacer"></div><button class="btn" data-act="clear">Clear ticks</button>`;
  }
  await render();
  view.onclick = e => {
    const step = e.target.closest('[data-step]');
    if (step) { target = Math.max(1, target + +step.dataset.step); return render(); }
    const row = e.target.closest('[data-f]');
    if (row) {
      const f = +row.dataset.f;
      ticked.has(f) ? ticked.delete(f) : ticked.add(f);
      localStorage.setItem('shop-' + id, JSON.stringify([...ticked]));
      return render();
    }
    if (e.target.closest('[data-act=clear]')) { ticked.clear(); localStorage.removeItem('shop-' + id); render(); }
  };
  cleanup.push(() => { view.onclick = null; });
}

// ---- Foods
async function viewFoods() {
  setTitle('Foods');
  let mine = sessionStorage.getItem('foods-mine') === '1';
  const q0 = sessionStorage.getItem('foods-q') || '';
  view.innerHTML = `<div class="row"><input class="search-box grow" data-kb="text" data-cap="off" inputmode="none" placeholder="Search foods" value="${esc(q0)}">
      <button class="btn primary" data-act="new">＋ New</button></div>
    <div class="spacer"></div>
    <div class="row"><div class="seg"><button data-mine="0">All foods</button><button data-mine="1">My foods</button></div>
      <div class="muted small grow" style="text-align:right">Tap a food to edit it</div></div>
    <div class="spacer"></div><div class="list" data-results></div>`;
  const input = $('input', view), results = $('[data-results]', view);
  let seqNo = 0;
  async function search() {
    const q = input.value.trim();
    sessionStorage.setItem('foods-q', q);
    $$('[data-mine]', view).forEach(b => b.classList.toggle('on', (b.dataset.mine === '1') === mine));
    const my = ++seqNo;
    const { data } = await api(`/api/foods?q=${encodeURIComponent(q)}&mine=${mine ? 1 : 0}`);
    if (my !== seqNo) return;
    results.innerHTML = data.foods.length ? data.foods.map(foodRow).join('')
      : `<div class="empty">${q ? 'No matches.' : (mine ? 'You haven\'t added any foods yet.' : 'The food database is empty – see README for seeding from USDA FoodData Central.')}</div>`;
  }
  input.addEventListener('input', debounce(search, 250));
  view.onclick = e => {
    const m = e.target.closest('[data-mine]');
    if (m) { mine = m.dataset.mine === '1'; sessionStorage.setItem('foods-mine', mine ? '1' : '0'); return search(); }
    if (e.target.closest('[data-act=new]')) return go('#/food/new');
    const row = e.target.closest('[data-food]');
    if (row) go('#/food/' + row.dataset.food);
  };
  cleanup.push(() => { view.onclick = null; });
  search();
}

async function viewFood(id) {
  const isNew = id === 'new';
  const food = isNew ? {} : (await api('/api/foods/' + id)).data;
  setTitle(isNew ? 'New food' : 'Edit food');
  view.innerHTML = `${!isNew ? `<div class="muted small">${srcBadge(food.source)} ${food.source.startsWith('fdc') ? `USDA FoodData Central #${food.fdc_id}. Saving changes makes this your own copy.` : ''}
      ${food.used_in ? ` Used in ${food.used_in} recipe(s); edits update their totals.` : ''}</div><div class="spacer"></div>` : ''}
    ${foodFormHtml(food)}
    <div class="spacer"></div>
    <div class="row">${!isNew ? '<button class="btn danger" data-act="delete">Delete</button>' : ''}<div class="grow"></div>
      <button class="btn" data-act="cancel">Cancel</button><button class="btn primary" data-act="save">Save</button></div>`;
  view.onclick = async e => {
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'cancel') history.back();
    if (act === 'save') {
      const saved = await submitFood(view, isNew ? '/api/foods' : '/api/foods/' + id, isNew ? 'POST' : 'PUT');
      if (saved) { toast('Saved', 'ok'); go('#/foods'); }
    }
    if (act === 'delete' && await confirmBox(`Delete "${food.name}"?`, 'Delete', true)) {
      try { await api('/api/foods/' + id, { method: 'DELETE' }); go('#/foods'); } catch (err) { toast(err.message, 'bad'); }
    }
  };
  cleanup.push(() => { view.onclick = null; });
}

// ---- OCR queue
async function viewOcrList() {
  setTitle('Label queue');
  const { data } = await api('/api/ocr');
  const label = { queued: '⏳ Waiting', running: '⚙️ Reading…', done: '✅ Ready to review', failed: '⚠️ Could not read – enter manually' };
  view.innerHTML = (!META.ocr ? '<div class="item pending"><div class="main">OCR is unavailable (is tesseract installed?). You can still review photos and type values in.</div></div><div class="spacer"></div>' : '') +
    (data.jobs.length ? '<div class="list">' + data.jobs.map(j => `
    <div class="item" data-j="${j.id}">
      <img src="${j.image_url}" alt="" style="width:64px;height:48px;object-fit:cover;border-radius:6px">
      <div class="main"><div class="name">${j.result?.calories !== undefined ? fmt(j.result.calories, 0) + ' kcal label' : 'Nutrition label'} ${j.barcode ? `<span class="muted small">${esc(j.barcode)}</span>` : ''}</div>
      <div class="meta">${label[j.status] || j.status} · ${esc(j.created_at.slice(5, 16))}</div></div>
      <span class="btn small">${j.status === 'done' || j.status === 'failed' ? 'Review' : 'Open'}</span>
    </div>`).join('') + '</div>' : '<div class="empty">No labels waiting. When a barcode isn\'t found while cooking, take a photo of the nutrition table and it will show up here.</div>');
  view.onclick = e => { const j = e.target.closest('[data-j]'); if (j) go('#/ocr/' + j.dataset.j); };
  const t = setInterval(async () => {
    const st = (await api('/api/status')).data;
    if (st.ocr.queued !== data.jobs.filter(j => ['queued', 'running'].includes(j.status)).length) router();
  }, 4000);
  cleanup.push(() => { view.onclick = null; clearInterval(t); });
}

async function viewOcrReview(id) {
  const job = (await api('/api/ocr/' + id)).data;
  setTitle('Review label');
  const r = job.result || {};
  const prefill = { ...r, barcode: job.barcode || '', serving_unit: r.serving_unit || (r.serving_size ? 'g' : '') };
  const waiting = ['queued', 'running'].includes(job.status);
  view.innerHTML = `<div class="review">
    <div class="photo"><img src="${job.image_url}" alt="label" data-zoom><div class="muted small center">Tap photo to zoom</div></div>
    <div>
      ${waiting ? '<div class="item pending"><div class="main">⏳ Still reading this label… you can type the values in now, or come back later.</div></div><div class="spacer"></div>' : ''}
      ${job.status === 'failed' ? `<div class="item pending"><div class="main">Couldn't read the label automatically${job.error ? ` (${esc(job.error)})` : ''}. Type the values from the photo.</div></div><div class="spacer"></div>` : ''}
      ${job.status === 'done' ? `<div class="muted small">Check every value against the photo – OCR makes mistakes. ${r.servings_per_container ? `Label says ${fmt(r.servings_per_container)} servings per container.` : ''}</div><div class="spacer"></div>` : ''}
      ${job.status === 'saved' ? '<div class="muted small">This label was already saved as a food.</div><div class="spacer"></div>' : ''}
      ${job.pending_items.length ? `<div class="muted small">Will be added to ${job.pending_items.length} recipe item(s) waiting on it.</div><div class="spacer"></div>` : ''}
      ${foodFormHtml(prefill)}
      <div class="spacer"></div>
      <div class="row wrap"><button class="btn danger" data-act="dismiss">Discard</button>
        ${job.status === 'failed' && META.ocr ? '<button class="btn" data-act="retry">Retry OCR</button>' : ''}
        <div class="grow"></div><button class="btn primary" data-act="save" ${job.status === 'saved' ? 'disabled' : ''}>Save food</button></div>
    </div></div>`;
  view.onclick = async e => {
    if (e.target.matches('[data-zoom]')) {
      const z = document.createElement('div');
      z.className = 'zoomed';
      z.innerHTML = `<img src="${job.image_url}" alt="">`;
      z.onclick = () => z.remove();
      document.body.appendChild(z);
      return;
    }
    const act = e.target.closest('[data-act]')?.dataset.act;
    if (act === 'save') {
      const res = await submitFood(view, `/api/ocr/${id}/save`);
      if (res) {
        toast('Food saved' + (job.pending_items.length ? ' and added to your recipe' : ''), 'ok');
        const rid = job.pending_items[0]?.recipe_id;
        go(rid ? '#/cook/' + rid : '#/ocr');
      }
    }
    if (act === 'retry') { await api(`/api/ocr/${id}/retry`, { method: 'POST' }); toast('Queued again'); go('#/ocr'); }
    if (act === 'dismiss' && await confirmBox('Discard this label' + (job.pending_items.length ? ' and remove the waiting recipe item' : '') + '?', 'Discard', true)) {
      await api(`/api/ocr/${id}/dismiss`, { method: 'POST' });
      go('#/ocr');
    }
  };
  cleanup.push(() => { view.onclick = null; $$('.zoomed').forEach(z => z.remove()); });
}

// ---------------------------------------------------------------- global status / boot
async function pollStatus() {
  try {
    const { data } = await api('/api/status');
    const n = data.ocr.ready;
    $('#ocr-badge').innerHTML = n ? `<span class="badge">${n}</span>` : (data.ocr.queued ? '<span class="badge" style="background:#3a4351;color:#fff">⏳</span>' : '');
    if (lastOcrReady !== null && n > lastOcrReady) {
      toast('🏷️ A nutrition label is ready to review – tap here', 'ok', () => go('#/ocr'), 6000);
    }
    lastOcrReady = n;
  } catch (_) { /* offline */ }
}

$('#nav-back').onclick = () => history.length > 1 ? history.back() : go('#/');
$('#nav-home').onclick = () => go('#/');
$('#nav-ocr').onclick = () => go('#/ocr');
window.addEventListener('hashchange', router);
// Block pinch / double-tap zoom and the context menu on the kiosk
document.addEventListener('contextmenu', e => e.preventDefault());

(async function boot() {
  META = (await api('/api/meta')).data;
  await router();
  pollStatus();
  setInterval(pollStatus, 4000);
})();
