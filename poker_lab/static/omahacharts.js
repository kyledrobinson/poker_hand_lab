'use strict';
/* "My Omaha charts" (the panel inside the Omaha ranges article): chart sets of spots, each with actions whose ranges are
   written in the Omaha range language. They are the user's own, not solved. Stored by /api/omahacharts/*; the server checks
   every range text. Page text is set with textContent only. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('occ')) return;
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const nf = n => Number(n).toLocaleString('en-US');
  const S = { sets: [], set: null, spot: 0, dirty: false, cat: null, ready: false, parseTimers: new Map() };
  const say = (text, bad) => { const e = $('occ-msg'); e.textContent = text || ''; e.classList.toggle('error', Boolean(bad)); };
  const clone = o => JSON.parse(JSON.stringify(o));
  const spot = () => (S.set && S.set.spots[S.spot]) || null;

  function dirty(flag = true) {
    S.dirty = flag;
    $('occ-save').textContent = flag ? 'Save (unsaved changes)' : 'Save';
    $('occ-drill').disabled = flag || !S.set || !S.set.id || !spot() || !spot().id || !spot().actions.some(a => a.text.trim());
    $('occ-dup').disabled = !S.set || !S.set.id || flag;
  }
  async function refresh(select, spotName) {
    try {
      const out = await api('omahacharts/list', {});
      S.sets = out.sets;
      if (!S.cat) S.cat = await api('omahacharts/catalog', {});
    } catch (e) { say(e.message, true); return; }
    const box = $('occ-set');
    box.replaceChildren(...S.sets.map(s => new Option(`${s.name} (${s.game}, ${s.table}, ${s.spots} spot${s.spots === 1 ? '' : 's'})`, s.id)));
    $('occ-empty').hidden = S.sets.length > 0 || Boolean(S.set);
    box.disabled = !S.sets.length;
    const want = select || (S.set ? S.set.id : (S.sets[0] && S.sets[0].id));
    if (want && S.sets.some(s => s.id === want)) {
      box.value = want;
      if (!S.set || S.set.id !== want || select) await open(want, spotName);
    } else if (!S.set) { $('occ-editor').hidden = true; dirty(false); }
  }
  async function open(id, spotName) {
    try {
      S.set = await api('omahacharts/open', { id });
    } catch (e) { say(e.message, true); return; }
    const i = spotName ? S.set.spots.findIndex(s => s.name.toLowerCase() === spotName.toLowerCase()) : -1;
    S.spot = i >= 0 ? i : 0;
    say('');
    draw();
    dirty(false);
  }
  function newSet() {
    S.set = { id: null, revision: null, name: 'My Omaha chart', game: 'plo', table: '6-max', stack_bb: 100, notes: '', spots: [] };
    S.spot = 0;
    $('occ-empty').hidden = true;
    say('A new set. Add a spot, write a range for an action, and press Save.');
    draw();
    dirty(true);
  }

  // ---------- drawing ----------
  function draw() {
    const set = S.set;
    $('occ-editor').hidden = !set;
    if (!set) return;
    $('occ-name').value = set.name;
    $('occ-game').value = set.game;
    $('occ-table').value = set.table;
    $('occ-stack').value = String(set.stack_bb);
    drawSpots();
    drawSpot();
    drawPresets();
  }
  function drawPresets() {
    const set = S.set;
    const list = (S.cat && S.cat.tables[set.table]) || [];
    const used = new Set(set.spots.map(s => s.preset).filter(Boolean));
    $('occ-preset').replaceChildren(...list.filter(p => !used.has(p.id)).map(p => new Option(`${p.group}: ${p.label}`, p.id)));
    $('occ-addpreset').disabled = !$('occ-preset').options.length;
  }
  function drawSpots() {
    const ul = $('occ-spotlist');
    ul.replaceChildren(...S.set.spots.map((s, i) => {
      const li = mk('li');
      const b = mk('button', s.name, 'occ-spotbtn');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(i === S.spot));
      const filled = s.actions.some(a => a.text.trim());
      b.append(mk('small', filled ? ` (${s.actions.filter(a => a.text.trim()).length} range${s.actions.filter(a => a.text.trim()).length === 1 ? '' : 's'})` : ' (empty)'));
      b.addEventListener('click', () => { S.spot = i; drawSpots(); drawSpot(); dirty(S.dirty); });
      li.append(b);
      return li;
    }));
    if (!S.set.spots.length) ul.append(mk('li', 'No spots yet.', 'fine'));
  }
  function drawSpot() {
    const sp = spot();
    $('occ-spot').hidden = !sp;
    if (!sp) return;
    $('occ-spot-title').textContent = sp.name;
    $('occ-analysis').replaceChildren();
    const box = $('occ-actions');
    box.replaceChildren(...sp.actions.map((a, i) => {
      const row = mk('div', undefined, 'occ-action');
      const name = mk('input', undefined, 'occ-aname');
      name.type = 'text'; name.maxLength = 40; name.value = a.name; name.autocomplete = 'off';
      name.setAttribute('aria-label', `Action ${i + 1} name`);
      name.addEventListener('input', () => { a.name = name.value; dirty(); });
      const area = mk('textarea', undefined, 'occ-atext');
      area.rows = 2; area.spellcheck = false; area.autocomplete = 'off'; area.value = a.text;
      area.placeholder = 'Range text, for example AAxx:ds, KKxx@50, top 15%';
      area.setAttribute('aria-label', `Range text for ${a.name || 'action ' + (i + 1)}`);
      const info = mk('p', undefined, 'fine occ-ainfo');
      info.setAttribute('role', 'status');
      area.addEventListener('input', () => { a.text = area.value; delete sp.origin; dirty(); checkText(a, area, info); drawSpots(); });
      const rm = mk('button', 'Remove', 'secondary small');
      rm.type = 'button';
      rm.setAttribute('aria-label', `Remove the action ${a.name || i + 1}`);
      rm.addEventListener('click', () => { sp.actions.splice(i, 1); dirty(); drawSpot(); drawSpots(); });
      const head = mk('div', undefined, 'occ-ahead');
      head.append(name, rm);
      row.append(head, area, info);
      checkText(a, area, info);
      return row;
    }));
    if (!sp.actions.length) box.append(mk('p', 'This spot has no actions yet. Add one (raise, call, 3-bet ...) and write its range.', 'fine'));
    if (sp.origin) box.prepend(mk('p', sp.origin.rule, 'fine occ-origin'));
  }
  function checkText(a, area, info) {
    clearTimeout(S.parseTimers.get(area));
    if (!a.text.trim()) { info.textContent = 'Empty: this action has no hands.'; area.removeAttribute('aria-invalid'); return; }
    S.parseTimers.set(area, setTimeout(async () => {
      try {
        const out = await api('omaharange/parse', { text: a.text, game: S.set.game });
        if (area.value !== a.text) return;
        area.setAttribute('aria-invalid', String(!out.ok));
        info.classList.toggle('error', !out.ok);
        info.textContent = out.ok ? `${nf(out.count)} hands, ${out.percent < 10 ? out.percent.toFixed(2) : out.percent.toFixed(1)}% of all hands.` : out.error;
      } catch (e) { info.textContent = e.message; info.classList.add('error'); }
    }, 250));
  }

  // ---------- editing ----------
  function addSpot(s) {
    S.set.spots.push(s);
    S.spot = S.set.spots.length - 1;
    dirty();
    drawSpots(); drawSpot(); drawPresets();
  }
  function addPreset() {
    const id = $('occ-preset').value;
    const p = (S.cat.tables[S.set.table] || []).find(x => x.id === id);
    if (!p) return;
    addSpot({ name: p.label, preset: p.id, actions: p.actions.map(n => ({ name: n, text: '' })) });
    say(`Added "${p.label}". Write a range for each action.`);
  }
  function addCustom() {
    const name = $('occ-custom').value.trim();
    if (!name) { say('Give the spot a name.', true); return; }
    if (S.set.spots.some(s => s.name.toLowerCase() === name.toLowerCase())) { say('A spot with that name is already in this set.', true); return; }
    addSpot({ name, actions: [{ name: 'raise', text: '' }] });
    $('occ-custom').value = '';
    say(`Added "${name}".`);
  }
  async function analyse() {
    const sp = spot();
    if (!sp) return;
    const box = $('occ-analysis');
    box.textContent = 'Counting…';
    try {
      const out = await api('omahacharts/analyse', { game: S.set.game, actions: sp.actions.map(a => ({ name: a.name || 'action', text: a.text })) });
      const kids = [mk('h5', 'Overlap and gaps')];
      const ul = mk('ul');
      for (const m of out.messages) ul.append(mk('li', m));
      kids.push(ul);
      kids.push(mk('p', `Of ${nf(out.total)} hands: ${nf(out.covered)} are in at least one action, ${nf(out.none)} are in none (they fold), ${nf(out.overlap)} are in more than one action${out.over ? `, ${nf(out.over)} with weights above 100% (scaled down)` : ''}${out.partial ? `, ${nf(out.partial)} only partly assigned (the rest folds)` : ''}.`, 'fine'));
      for (const k of ['none', 'overlap', 'over']) {
        const ex = out.examples[k];
        if (ex && ex.length) kids.push(mk('p', `Examples with ${k === 'none' ? 'no action' : k === 'overlap' ? 'more than one action' : 'weights above 100%'}: ${ex.join(', ')}`, 'fine'));
      }
      if (out.per_action.length) {
        const t = mk('table', undefined, 'orr-lang');
        const tb = mk('tbody');
        for (const p of out.per_action) { const tr = mk('tr'); tr.append(mk('th', p.name), mk('td', `${nf(p.count)} hands`), mk('td', `${p.percent}%`)); tb.append(tr); }
        t.append(tb);
        kids.push(t);
      }
      box.replaceChildren(...kids);
    } catch (e) { box.textContent = e.message; box.classList.add('error'); }
  }
  async function starter() {
    const sp = spot();
    if (!sp) return;
    const pct = +$('occ-pct').value;
    try {
      const out = await api('omahacharts/starter', { game: S.set.game, pct });
      const src = out.spots[0];
      const target = sp.actions.find(a => !/^fold$/i.test(a.name)) || (sp.actions.push({ name: 'raise', text: '' }), sp.actions[sp.actions.length - 1]);
      target.text = src.actions[0].text;
      sp.origin = src.origin;
      dirty(); drawSpot(); drawSpots();
      say(`Put "${target.text}" in "${target.name}". ${src.origin.rule}`);
    } catch (e) { say(e.message, true); }
  }
  function payload() {
    const s = S.set;
    return { id: s.id || undefined, revision: s.id ? s.revision : undefined, name: $('occ-name').value.trim(), game: s.game, table: s.table,
      stack_bb: +$('occ-stack').value, notes: s.notes || '',
      spots: s.spots.map(x => ({ ...(x.id ? { id: x.id } : {}), name: x.name, ...(x.preset ? { preset: x.preset } : {}), ...(x.origin ? { origin: x.origin } : {}),
        actions: x.actions.map(a => ({ name: a.name.trim(), text: a.text })) })) };
  }
  async function save() {
    if (!S.set) return;
    const keep = spot() && spot().name;
    try {
      const out = await api('omahacharts/save', payload());
      S.set = out;
      await refresh(out.id, keep);
      say(`Saved "${out.name}" (revision ${out.revision}).`);
      if (window.OmahaRangesUI) window.OmahaRangesUI.loadSets(out.id);
    } catch (e) { say(e.message, true); }
  }
  async function duplicate() {
    if (!S.set || !S.set.id || S.dirty) return;
    try {
      const out = await api('omahacharts/save', { duplicate: S.set.id });
      say(`Made a copy: "${out.name}".`);
      await refresh(out.id);
    } catch (e) { say(e.message, true); }
  }
  async function exportText() {
    if (!S.set || !S.set.id) { say('Save the set first: the export writes the saved version.', true); return; }
    try { $('occ-io').value = (await api('omahacharts/export', { id: S.set.id })).text; say('Wrote the saved set as text.'); } catch (e) { say(e.message, true); }
  }
  async function importText() {
    try {
      const out = await api('omahacharts/import', { text: $('occ-io').value });
      S.set = { id: null, revision: null, ...out };
      S.spot = 0;
      draw();
      dirty(true);
      say(`Read "${out.name}" with ${out.spots.length} spot${out.spots.length === 1 ? '' : 's'} into the editor. Press Save to keep it as a new set.`);
    } catch (e) { say(e.message, true); }
  }

  // ---------- wiring ----------
  $('occ-set').addEventListener('change', e => {
    if (S.dirty && !confirm('This set has unsaved changes. Open another set and lose them?')) { e.target.value = S.set && S.set.id || ''; return; }
    open(e.target.value);
  });
  $('occ-new').addEventListener('click', newSet);
  $('occ-save').addEventListener('click', save);
  $('occ-dup').addEventListener('click', duplicate);
  $('occ-drill').addEventListener('click', () => {
    const sp = spot();
    if (!S.set || !S.set.id || S.dirty || !sp || !sp.id) { say('Save the set first: drills read the saved chart.', true); return; }
    if (!window.DrillsUI) return;
    DrillsUI.open({ kind: 'ochart', set: S.set.id, spot: sp.id, note: `Setup filled in from My Omaha charts: ${S.set.name}, ${sp.name} only. Press Start the drill.` });
  });
  $('occ-name').addEventListener('input', () => { S.set.name = $('occ-name').value; dirty(); });
  $('occ-stack').addEventListener('input', () => { S.set.stack_bb = +$('occ-stack').value; dirty(); });
  $('occ-game').addEventListener('change', e => { S.set.game = e.target.value; dirty(); drawSpot(); });
  $('occ-table').addEventListener('change', e => { S.set.table = e.target.value; for (const s of S.set.spots) delete s.preset; dirty(); drawPresets(); });
  $('occ-addpreset').addEventListener('click', addPreset);
  $('occ-addcustom').addEventListener('click', addCustom);
  $('occ-addaction').addEventListener('click', () => { const sp = spot(); if (!sp) return; sp.actions.push({ name: '', text: '' }); dirty(); drawSpot(); });
  $('occ-analyse').addEventListener('click', analyse);
  let rmArmed = null;
  $('occ-rmspot').addEventListener('click', e => {
    const sp = spot();
    if (!sp) return;
    const btn = e.currentTarget;
    if (rmArmed === null) {                       // first click asks in the button itself; a second click within 4 s removes
      const label = btn.textContent;
      btn.textContent = 'Click again to remove (nothing changes on disk until you Save)';
      rmArmed = setTimeout(() => { btn.textContent = label; rmArmed = null; }, 4000);
      btn.dataset.label = label;
      return;
    }
    clearTimeout(rmArmed); rmArmed = null; btn.textContent = btn.dataset.label;
    S.set.spots.splice(S.spot, 1);
    S.spot = Math.max(0, S.spot - 1);
    dirty(); drawSpots(); drawSpot(); drawPresets();
  });
  $('occ-starter').addEventListener('click', starter);
  $('occ-export').addEventListener('click', exportText);
  $('occ-import').addEventListener('click', importText);

  function activate() {
    if (location.hash.split('/')[0] !== '#solver-tab' || (window.SolverNav && window.SolverNav.current() !== 'omaha-ranges')) return;
    if (!S.ready) { S.ready = true; refresh(); }
  }
  window.addEventListener('solver-tool', activate);
  window.addEventListener('hashchange', activate);
  window.OmahaChartsUI = { refresh: (id, spotName) => refresh(id, spotName), state: S };
  dirty(false);
  activate();
})();
