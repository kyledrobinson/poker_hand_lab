'use strict';
/* Solver tab, "My preflop charts": the user's own reference ranges for fixed preflop spots.
   Nothing on this page is solver output. Chart sets are saved on this computer by /api/charts/*.
   Also offers window.chartsNote / chartsAdvice (the Play tab line) and window.ChartsUI.forRiver (river solver prefill). */
(function () {
  const $c = id => document.getElementById(id);
  const root = $c('preflop-charts');
  if (!root || !window.HandGrid) return;
  const PREF = 'charts.current';
  const COMBOS = 1326;
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
  const percent = (v, d = 1) => `${(v * 100).toFixed(d).replace(/\.0+$/, '')}%`;
  const words = name => `${name.slice(0, 2)}${name.length === 3 ? (name[2] === 's' ? ' suited' : ' offsuit') : ' pair'}`;
  const CLASSES = HandGrid.CLASSES;
  const combosOf = n => (n[0] === n[1] ? 6 : n[2] === 's' ? 4 : 12);

  const S = { catalog: null, sets: [], set: null, spot: null, action: null, dirty: false, armed: null, folder: '', ready: false, grid: null };

  // ---------- the chart set in memory ----------
  function blankSet() {
    return { id: null, revision: null, name: 'My charts', table: '6-max', stack_bb: 100, notes: '', use: false, charts: {} };
  }
  function fromServer(s) {
    const charts = {};
    for (const c of s.charts) charts[c.spot] = { actions: JSON.parse(JSON.stringify(c.actions)), origin: c.origin ? { ...c.origin, pct: { ...c.origin.pct } } : null };
    return { id: s.id, revision: s.revision, name: s.name, table: s.table, stack_bb: s.stack_bb, notes: s.notes, use: s.use, charts };
  }
  function toServer(set) {
    const charts = [];
    for (const [spot, c] of Object.entries(set.charts)) {
      if (Object.values(c.actions).some(r => Object.keys(r).length) || c.origin) {
        charts.push({ spot, actions: c.actions, ...(c.origin ? { origin: c.origin } : {}) });
      }
    }
    const out = { name: set.name, game: 'nlhe', table: set.table, stack_bb: set.stack_bb, notes: set.notes, use: set.use, charts };
    if (set.id) { out.id = set.id; out.revision = set.revision; }
    return out;
  }
  const spots = () => S.catalog.tables[S.set.table].spots;
  const info = () => spots().find(s => s.id === S.spot);
  const actionsOf = () => info().actions;
  function chart(create) {
    let c = S.set.charts[S.spot];
    if (!c && create) {
      c = S.set.charts[S.spot] = { actions: {}, origin: null };
    }
    if (c) for (const a of actionsOf()) if (!c.actions[a]) c.actions[a] = {};
    return c || null;
  }
  const empty = c => !c || !Object.values(c.actions).some(r => Object.keys(r).length);

  // Where painting an action would push a hand past 100%, the other actions give way in proportion.
  function resolve(c, changed) {
    let squeezed = 0;
    for (const [name, w] of Object.entries(c.actions[changed])) {
      const others = Object.keys(c.actions).filter(a => a !== changed && c.actions[a][name]);
      const rest = others.reduce((n, a) => n + c.actions[a][name], 0);
      if (rest + w > 1 + 1e-9) {
        squeezed++;
        for (const a of others) {
          const v = Math.round(c.actions[a][name] * (1 - w) / rest * 10000) / 10000;
          if (v > 0) c.actions[a][name] = v; else delete c.actions[a][name];
        }
      }
    }
    return squeezed;
  }
  // The share of each action for one hand, with `value` standing in for the current action (mid-stroke)
  function shares(name, value) {
    if (!S.set || !S.spot) return [];
    const c = chart(false), acts = actionsOf();
    const mine = {};
    acts.forEach(a => { mine[a] = c && c.actions[a] ? (c.actions[a][name] || 0) : 0; });
    if (value !== undefined) mine[S.action] = value;
    const rest = acts.filter(a => a !== S.action).reduce((n, a) => n + mine[a], 0);
    if (mine[S.action] + rest > 1 + 1e-9 && rest > 0) {
      for (const a of acts) if (a !== S.action) mine[a] *= (1 - mine[S.action]) / rest;
    }
    return acts.map((a, i) => ({ a, i, w: mine[a] }));
  }
  const cellLabel = (name, v) => {
    const parts = shares(name, v);
    const used = parts.filter(p => p.w > 0.0005).map(p => `${p.a} ${percent(p.w, 0)}`);
    const fold = 1 - parts.reduce((n, p) => n + p.w, 0);
    return `${words(name)}: ${used.length ? used.join(', ') + ', ' : ''}fold ${percent(Math.max(0, fold), 0)}`;
  };
  function paintCell(name, v, cell) {
    if (!S.set || !S.spot) return;
    let fill = cell.firstChild && cell.firstChild.classList && cell.firstChild.classList.contains('ch-fill') ? cell.firstChild : null;
    if (!fill) { fill = mk('span', '', 'ch-fill'); fill.setAttribute('aria-hidden', 'true'); cell.prepend(fill); }
    const parts = shares(name, v).filter(p => p.w > 0.0005);
    const kids = parts.map(p => { const s = mk('span', '', `ch-seg ch-a${p.i}`); s.style.flexGrow = String(p.w); return s; });
    const left = 1 - parts.reduce((n, p) => n + p.w, 0);
    if (left > 0.0005) { const s = mk('span', '', 'ch-seg ch-fold'); s.style.flexGrow = String(left); kids.push(s); }
    fill.replaceChildren(...kids);
    cell.classList.toggle('ch-mixed', parts.length > 1 || (parts.length === 1 && left > 0.0005));
  }

  // ---------- status ----------
  function status(text, kind) {
    const el = $c('ch-status');
    el.textContent = text || '';
    el.classList.toggle('error', kind === 'error');
  }
  function markDirty() {
    S.dirty = true; S.armed = null;
    status(`Unsaved changes to "${S.set.name}". Press Save to keep them.`);
    persist();
  }
  function guard(key, message, go) {
    if (!S.dirty || S.armed === key) { S.armed = null; go(); return true; }
    S.armed = key;
    status(`${message} Do it again to discard your unsaved changes, or press Save first.`, 'error');
    return false;
  }
  function persist() {
    if (S.set) prefs.set(PREF, { id: S.set.id, spot: S.spot, action: S.action });
  }

  // ---------- drawing ----------
  function drawSets() {
    const sel = $c('ch-set');
    const opts = [];
    if (!S.set.id) opts.push(new Option('New chart set (not saved yet)', ''));
    for (const s of S.sets) {
      opts.push(new Option(`${s.name} (${s.table}, ${s.stack_bb} bb${s.use ? ', used at the table' : ''})`, s.id));
    }
    sel.replaceChildren(...opts);
    sel.value = S.set.id || '';
  }
  function drawHeader() {
    $c('ch-name').value = S.set.name;
    $c('ch-table').value = S.set.table;
    $c('ch-stack').value = String(S.set.stack_bb);
    $c('ch-notes').value = S.set.notes;
    $c('ch-use').checked = S.set.use;
    drawUseNote();
  }
  function drawUseNote() {
    const hu = S.set.table === 'heads-up';
    $c('ch-use-note').textContent = hu
      ? `When this set is saved and marked, the Play tab (heads-up No-Limit Hold'em, ${S.set.stack_bb} bb stacks) shows your chart for the hand you are dealt in the BTN/SB opening and BB defence spots, labelled as your own chart.`
      : `When this set is saved and marked, the river solver's "Solve this river" button starts from your ranges for hands with ${S.catalog.tables[S.set.table].seats} players at the table that match a spot here. The Play tab only uses heads-up sets. Only one set can be marked.`;
  }
  function drawSpotPicker() {
    const sel = $c('ch-spot');
    const groups = {};
    for (const s of spots()) (groups[s.group] = groups[s.group] || []).push(s);
    sel.replaceChildren(...Object.entries(groups).map(([name, list]) => {
      const g = document.createElement('optgroup');
      g.label = name;
      for (const s of list) {
        const filled = !empty(S.set.charts[s.id]);
        g.append(new Option(s.label + (filled ? ' ✓' : ''), s.id));
      }
      return g;
    }));
    sel.value = S.spot;
  }
  function drawActionPills() {
    const box = $c('ch-actions');
    box.replaceChildren(...actionsOf().map((a, i) => {
      const b = mk('button', undefined, 'pill ch-pill');
      b.type = 'button';
      b.dataset.action = a;
      b.setAttribute('aria-pressed', String(a === S.action));
      b.append(mk('span', '', `ch-swatch ch-a${i}`), document.createTextNode(`Paint ${a}`));
      b.addEventListener('click', () => { S.action = a; persist(); drawAction(); });
      return b;
    }));
    const legend = $c('ch-legend');
    legend.replaceChildren(...actionsOf().map((a, i) => {
      const item = mk('span', undefined, 'ch-key');
      item.append(mk('span', '', `ch-swatch ch-a${i}`), document.createTextNode(cap(a)));
      return item;
    }), (() => { const item = mk('span', undefined, 'ch-key'); item.append(mk('span', '', 'ch-swatch ch-fold'), document.createTextNode('Fold (the rest)')); return item; })());
  }
  function drawTexts() {
    const c = chart(false);
    const box = $c('ch-texts');
    box.replaceChildren(...actionsOf().map((a, i) => {
      const label = mk('label', undefined, 'ch-text');
      label.append(mk('span', '', `ch-swatch ch-a${i}`), document.createTextNode(`${cap(a)} range `));
      const input = mk('input');
      input.type = 'text'; input.autocomplete = 'off'; input.spellcheck = false;
      input.id = `ch-text-${a}`;
      input.dataset.action = a;
      input.value = HandGrid.formatRange(c ? c.actions[a] : {});
      input.placeholder = a === 'raise' ? '66+, ATs+, KQo' : '88+, AQs+';
      const spot = S.spot;     // a box that is replaced (and so blurred) after a spot change must not write into the new spot
      input.addEventListener('change', () => { if (spot === S.spot) commitText(a, input); });
      input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); if (spot === S.spot) commitText(a, input); } });
      label.append(input);
      return label;
    }));
  }
  function syncTexts() {
    const c = chart(false);
    for (const input of $c('ch-texts').querySelectorAll('input')) {
      if (document.activeElement === input && input.getAttribute('aria-invalid') === 'true') continue;
      input.value = HandGrid.formatRange(c ? c.actions[input.dataset.action] : {});
      input.removeAttribute('aria-invalid');
    }
    $c('ch-text-msg').textContent = '';
  }
  function drawReadout() {
    const c = chart(false), tbody = document.createElement('tbody');
    let used = 0;
    actionsOf().forEach((a, i) => {
      const r = c ? c.actions[a] : {};
      const n = Object.entries(r).reduce((s, [name, w]) => s + w * combosOf(name), 0);
      used += n;
      const row = mk('tr');
      const head = mk('th'); head.scope = 'row';
      head.append(mk('span', '', `ch-swatch ch-a${i}`), document.createTextNode(cap(a)));
      row.append(head, mk('td', `${(n / COMBOS * 100).toFixed(1)}%`), mk('td', String(Math.round(n * 10) / 10)), mk('td', String(Object.keys(r).length)));
      tbody.append(row);
    });
    const fold = Math.max(0, COMBOS - used), row = mk('tr');
    const head = mk('th'); head.scope = 'row';
    head.append(mk('span', '', 'ch-swatch ch-fold'), document.createTextNode('Fold'));
    row.append(head, mk('td', `${(fold / COMBOS * 100).toFixed(1)}%`), mk('td', String(Math.round(fold * 10) / 10)), mk('td', ''));
    tbody.append(row);
    const thead = mk('thead'), hr = mk('tr');
    for (const t of ['Action', '% of hands', 'Combos', 'Hand types']) { const th = mk('th', t); th.scope = 'col'; hr.append(th); }
    thead.append(hr);
    $c('ch-readout').replaceChildren(thead, tbody);
  }
  function drawOrigin() {
    const c = chart(false), box = $c('ch-origin');
    if (!c || !c.origin) { box.hidden = true; box.textContent = ''; return; }
    box.hidden = false;
    box.replaceChildren(mk('strong', 'Started from a template. '), document.createTextNode(c.origin.rule + ' '),
      mk('strong', c.origin.edited ? 'You have edited it since, so it is no longer exactly the template.' : 'Not edited since.'));
  }
  function drawTemplateInputs() {
    const box = $c('ch-tpl-inputs');
    box.replaceChildren(...actionsOf().map((a, i) => {
      const label = mk('label', undefined, 'ch-pct');
      label.append(mk('span', '', `ch-swatch ch-a${i}`), document.createTextNode(`${cap(a)}: top % of all hands`));
      const input = mk('input');
      input.type = 'number'; input.min = '0'; input.max = '100'; input.step = '0.5'; input.inputMode = 'decimal';
      input.id = `ch-tpl-${a}`; input.dataset.action = a; input.placeholder = 'e.g. 20';
      label.append(input);
      return label;
    }));
    $c('ch-tpl-msg').textContent = '';
  }
  function drawSpot() {
    $c('ch-spot-title').textContent = info().label;
    drawActionPills();
    drawTexts();
    drawTemplateInputs();
    drawAction();
  }
  function drawAction() {
    for (const b of $c('ch-actions').querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset.action === S.action));
    const c = chart(false);
    S.grid.setRange(c ? c.actions[S.action] : {});
    $c('ch-send-label').textContent = `Send the ${S.action} range to Range against range`;
    drawReadout();
    drawOrigin();
    $c('ch-paint-note').textContent = `Painting ${S.action}. A click paints or clears a hand at the weight below; drag to paint several. Where hands would add up to more than 100%, the other action gives way.`;
  }
  function drawAll() {
    drawSets(); drawHeader(); drawSpotPicker(); drawSpot();
  }

  // ---------- editing ----------
  function onPaint(range) {
    const c = chart(true);
    c.actions[S.action] = { ...range };
    const squeezed = resolve(c, S.action);
    if (c.origin) c.origin.edited = true;
    S.grid.drawAll();
    syncTexts(); drawReadout(); drawOrigin(); drawSpotPickerKeep();
    markDirty();
    if (squeezed) status(`Unsaved changes. ${squeezed} hand${squeezed === 1 ? '' : 's'} on the other action ${squeezed === 1 ? 'was' : 'were'} reduced to make room.`);
  }
  function drawSpotPickerKeep() {
    const sel = $c('ch-spot');
    for (const o of sel.querySelectorAll('option')) {
      const s = spots().find(x => x.id === o.value);
      o.textContent = s.label + (empty(S.set.charts[s.id]) ? '' : ' ✓');
    }
  }
  function commitText(a, input) {
    let range;
    try { range = HandGrid.parseRange(input.value); } catch (e) {
      input.setAttribute('aria-invalid', 'true');
      $c('ch-text-msg').textContent = `${cap(a)} range: ${e.message}`;
      $c('ch-text-msg').classList.add('error');
      return;
    }
    $c('ch-text-msg').classList.remove('error');
    input.removeAttribute('aria-invalid');
    const prev = S.action;
    S.action = a;                       // resolve() needs to know which action was just written
    const c = chart(true);
    c.actions[a] = range;
    const squeezed = resolve(c, a);
    if (c.origin) c.origin.edited = true;
    S.action = prev;
    drawAction();
    syncTexts();
    drawSpotPickerKeep();
    markDirty();
    if (squeezed) status(`Unsaved changes. ${squeezed} hand${squeezed === 1 ? '' : 's'} on the other action ${squeezed === 1 ? 'was' : 'were'} reduced to make room.`);
  }

  function pickSpot(id) {
    S.spot = id;
    if (!actionsOf().includes(S.action)) S.action = actionsOf()[0];
    $c('ch-spot').value = id;
    persist();
    drawSpot();
  }
  function useSet(set, spot, action) {
    S.set = set;
    const list = spots();
    S.spot = list.some(s => s.id === spot) ? spot : list[0].id;
    S.action = actionsOf().includes(action) ? action : actionsOf()[0];
    S.dirty = false; S.armed = null;
    drawAll();
    persist();
  }

  // ---------- server ----------
  async function refreshList() {
    const out = await api('charts/list', {});
    S.sets = out.sets;
    S.folder = out.folder;
    return out;
  }
  async function openSet(id) {
    const out = await api('charts/open', { id });
    useSet(fromServer(out), S.spot, S.action);
    status(`Opened "${out.name}" (revision ${out.revision}).`);
  }
  async function save() {
    const button = $c('ch-save');
    button.disabled = true;
    status('Saving…');
    try {
      const wasMarked = S.sets.find(s => s.use && s.id !== S.set.id);
      const out = await api('charts/save', toServer(S.set));
      await refreshList();
      useSet(fromServer(out), S.spot, S.action);
      status(`Saved "${out.name}" (revision ${out.revision}) on this computer.` + (out.use && wasMarked ? ` "${wasMarked.name}" is no longer marked for use.` : ''));
      window.dispatchEvent(new Event('phl-charts-changed'));
    } catch (e) {
      status(`Not saved: ${e.message}`, 'error');
    } finally { button.disabled = false; }
  }
  async function duplicate() {
    const button = $c('ch-dup');
    button.disabled = true;
    try {
      let out;
      if (S.set.id && !S.dirty) out = await api('charts/save', { duplicate: S.set.id });
      else out = await api('charts/save', { ...toServer(S.set), id: undefined, revision: undefined, use: false, name: `${S.set.name} (copy)`.slice(0, 60) });
      await refreshList();
      useSet(fromServer(out), S.spot, S.action);
      status(`Copied as "${out.name}". This copy is saved and is not marked for use.`);
      window.dispatchEvent(new Event('phl-charts-changed'));
    } catch (e) {
      status(`Not copied: ${e.message}`, 'error');
    } finally { button.disabled = false; }
  }

  // ---------- template ----------
  async function applyTemplate() {
    const msg = $c('ch-tpl-msg');
    msg.classList.remove('error');
    const pct = {};
    for (const input of $c('ch-tpl-inputs').querySelectorAll('input')) {
      if (input.value.trim() === '') continue;
      const v = Number(input.value);
      if (!(v >= 0 && v <= 100)) { msg.textContent = `${cap(input.dataset.action)}: type a percentage from 0 to 100.`; msg.classList.add('error'); return; }
      pct[input.dataset.action] = v;
    }
    if (!Object.keys(pct).length) { msg.textContent = 'Type a percentage for at least one action first.'; msg.classList.add('error'); return; }
    const c = chart(false);
    if (!empty(c) && !(c.origin && !c.origin.edited) && S.armed !== 'template') {
      S.armed = 'template';
      msg.textContent = 'This spot already has hands in it. Press the button again to replace them with the template.';
      msg.classList.add('error');
      return;
    }
    S.armed = null;
    try {
      const out = await api('charts/template', { table: S.set.table, stack_bb: S.set.stack_bb, pct_by_spot: { [S.spot]: pct } });
      const t = out.charts[0];
      S.set.charts[S.spot] = { actions: t.actions, origin: t.origin };
      drawAction(); syncTexts(); drawSpotPickerKeep();
      markDirty();
      msg.textContent = 'Filled this spot from the template. Edit it freely; the rule stays on the chart.';
    } catch (e) {
      msg.textContent = e.message; msg.classList.add('error');
    }
  }

  // ---------- send to Range against range ----------
  function sendToEquity() {
    const side = $c('ch-send-to').value;
    const input = document.querySelector(`#re-grid-${side} .hg-text input`);
    const note = $c('ch-send-msg');
    const range = S.grid.getRange();
    note.classList.remove('error');
    if (!input) { note.textContent = 'The Range against range article is not on this page.'; note.classList.add('error'); return; }
    if (!Object.keys(range).length) { note.textContent = `Nothing is painted for ${S.action} in this spot yet.`; note.classList.add('error'); return; }
    input.value = HandGrid.formatRange(range);
    input.dispatchEvent(new Event('change', { bubbles: true }));
    const combos = Object.entries(range).reduce((n, [name, w]) => n + w * combosOf(name), 0);
    note.textContent = `Sent the ${S.action} range for "${info().label}" (${Math.round(combos * 10) / 10} combos) to range ${side.toUpperCase()} in Range against range.`;
    if (window.SolverNav) window.SolverNav.open('equity');
    requestAnimationFrame(() => { const t = document.getElementById('range-equity'); if (t) t.scrollIntoView({ block: 'start' }); });
  }

  // ---------- the Play tab line ----------
  const cache = new Map();
  window.addEventListener('phl-charts-changed', () => cache.clear());
  let history = [], historyToken = null;
  window.chartsNote = function (view) {
    if (!view || !view.events) return;
    if (view.events.length === view.event_count || view.token !== historyToken) history = [];
    historyToken = view.token;
    history.push(...view.events);
  };
  function handClass(hole) {
    if (!hole || hole.length !== 2) return null;
    const order = 'AKQJT98765432';
    const [a, b] = hole;
    if (order.indexOf(a[0]) < 0 || order.indexOf(b[0]) < 0) return null;
    const [hi, lo] = order.indexOf(a[0]) <= order.indexOf(b[0]) ? [a, b] : [b, a];
    return hi[0] === lo[0] ? hi[0] + lo[0] : hi[0] + lo[0] + (hi[1] === lo[1] ? 's' : 'o');
  }
  // The only spots of the two-player Play table that match a chart spot: the button/small blind opening, and the
  // big blind facing a plain (not all-in) raise as the first action.
  function playSpot(view) {
    if (!view || view.variant !== 'nlhe' || view.terminal || view.street !== 'Preflop' || view.to_act !== view.seat || !view.legal) return null;
    const [, big] = view.blinds || [];
    if (!big || !view.start || view.start[0] !== view.start[1] || historyToken !== view.token) return null;
    const stack = view.start[0] / big;
    const acts = history.filter(e => e.t === 'act');
    if (view.seat === view.button && acts.length === 0) return { spot: 'open-btn', stack };
    const first = acts[0];
    if (view.seat !== view.button && acts.length === 1 && first.p !== view.seat && (first.kind === 'raise' || first.kind === 'bet') && !first.allin) return { spot: 'bb-vs-btn', stack };
    return null;
  }
  window.chartsAdvice = function (view, redraw) {
    const s = playSpot(view), name = handClass(view && view.hole);
    if (!s || !name) return null;
    const key = `${view.token}|${s.spot}|${s.stack}|${name}`;
    const have = cache.get(key);
    if (have === undefined) {
      cache.set(key, 'loading');
      api('charts/lookup', { spot: s.spot, hand_class: name, table: 'heads-up', stack_bb: s.stack }).then(out => { cache.set(key, out); redraw(); }, () => cache.delete(key));
      return null;
    }
    if (have === 'loading' || !have.found) return null;
    const parts = Object.entries(have.actions).filter(([, w]) => w > 0.0005).map(([a, w]) => `${a} ${Math.round(w * 100)}%`);
    const box = mk('div', '', 'solver-est pf-advice');
    box.id = 'solver-chart';
    const more = mk('a', 'See the full chart', 'solver-link');
    more.href = '#solver-tab/charts';
    more.onclick = () => window.ChartsUI.show(s.spot);
    box.append(mk('strong', `Your chart: ${parts.join(', ')}`),
      mk('span', `${name} in "${have.spot_label}", ${s.stack} bb, ${have.label}.`),
      mk('span', 'Your own reference range. Not advice from a solver; nothing here was solved.', 'solver-fine'), more);
    return box;
  };

  // ---------- the river solver's starting ranges ----------
  window.ChartsUI = {
    show(spot) {
      const known = S.catalog && S.catalog.tables[S.set.table] && S.catalog.tables[S.set.table].spots.some(x => x.id === spot);
      if (known) pickSpot(spot);
    },
    // The shared chart prefill for the river, turn and flop solvers: same mapping, same labels, capped per engine.
    async forSpot(spot, engine) {
      if (!spot || !Array.isArray(spot.preflop) || !Array.isArray(spot.seats)) return null;
      const out = await api('charts/lookup', {
        preflop: spot.preflop, players: spot.seats, board: spot.board, live: [spot.oop.position, spot.ip.position], engine,
      });
      return out.found ? out : null;
    },
    forRiver(spot) { return this.forSpot(spot, 'river'); },
  };

  // ---------- setup ----------
  S.grid = new HandGrid($c('ch-grid'), { mode: 'select', onChange: onPaint, label: cellLabel, paintCell });

  $c('ch-set').addEventListener('change', e => {
    const id = e.target.value;
    const back = () => { $c('ch-set').value = S.set.id || ''; };
    if (!id) { back(); return; }
    if (!guard('open:' + id, `You have unsaved changes to "${S.set.name}".`, () => openSet(id).catch(err => status(err.message, 'error')))) back();
  });
  $c('ch-new').addEventListener('click', () => {
    guard('new', `You have unsaved changes to "${S.set.name}".`, () => { useSet(blankSet(), S.spot, S.action); status('A new chart set. Paint some hands, name it and press Save.'); });
  });
  $c('ch-dup').addEventListener('click', duplicate);
  $c('ch-save').addEventListener('click', save);
  $c('ch-name').addEventListener('input', e => { S.set.name = e.target.value; markDirty(); });
  $c('ch-notes').addEventListener('input', e => { S.set.notes = e.target.value; markDirty(); });
  $c('ch-use').addEventListener('change', e => { S.set.use = e.target.checked; markDirty(); });
  $c('ch-stack').addEventListener('input', e => {
    const v = Number(e.target.value);
    if (e.target.value.trim() !== '' && v >= 2 && v <= 500) { S.set.stack_bb = v; markDirty(); drawUseNote(); }
  });
  $c('ch-table').addEventListener('change', e => {
    const table = e.target.value;
    const keep = new Set(S.catalog.tables[table].spots.map(s => s.id));
    const lost = Object.entries(S.set.charts).filter(([id, c]) => !keep.has(id) && !empty(c)).length;
    S.set.charts = Object.fromEntries(Object.entries(S.set.charts).filter(([id]) => keep.has(id)));
    S.set.table = table;
    if (!keep.has(S.spot)) S.spot = S.catalog.tables[table].spots[0].id;
    if (!actionsOf().includes(S.action)) S.action = actionsOf()[0];
    drawAll();
    markDirty();
    if (lost) status(`Unsaved changes. ${lost} chart${lost === 1 ? '' : 's'} for spots that do not exist at a ${table} table ${lost === 1 ? 'was' : 'were'} dropped from this set (the saved file is unchanged until you press Save).`);
  });
  $c('ch-spot').addEventListener('change', e => pickSpot(e.target.value));
  $c('ch-tpl-go').addEventListener('click', applyTemplate);
  if (document.querySelector('#re-grid-a .hg-text input')) $c('ch-send').addEventListener('click', sendToEquity);
  else $c('ch-send-row').hidden = true;

  async function start() {
    try {
      const out = await refreshList();
      S.catalog = { tables: out.tables };
      $c('ch-folder').textContent = `Saved on this computer, one folder per set: ${out.folder}`;
      const want = prefs.get(PREF, null) || {};
      S.set = blankSet();
      S.spot = S.catalog.tables[S.set.table].spots[0].id;
      S.action = actionsOf()[0];
      S.grid.drawAll();
      if (want.id && S.sets.some(s => s.id === want.id)) {
        const opened = await api('charts/open', { id: want.id });
        useSet(fromServer(opened), want.spot, want.action);
        status(`Opened "${opened.name}" (revision ${opened.revision}).`);
      } else {
        useSet(S.set, want.spot, want.action);
        status(S.sets.length ? 'Pick a saved chart set above, or paint a new one and press Save.' : 'No chart sets yet. Paint some hands, name the set and press Save.');
      }
      S.ready = true;
    } catch (e) {
      status(`The charts could not be loaded: ${e.message}`, 'error');
    }
  }
  window.phlCharts = S;
  start();
})();
