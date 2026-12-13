'use strict';
/* Design tab, "Generate concepts": ask the server for proposals made from the builder's own options, watch them being
   tested in the background, rank them with weights you choose, compare, open one in the builder, play it or submit it.
   All text is set with textContent. The ranking arithmetic is done by the server (one formula, shown on the page). */
(function () {
  const section = $('gn');
  const form = $('gn-form');
  const st = { opts: null, run: null, record: null, order: new Map(), sort: { key: 'rank', dir: 'asc' }, chosen: [], prefs: null,
    candBase: null, interview: null, running: false, polling: 0, rankSeq: 0, rankTimer: null, tested: -1, locksDirty: false };
  const SHARES = new Set(['showdown', 'preflop', 'split', 'low', 'allin', 'streak']);
  const pct = x => (x === null || x === undefined ? 'n/a' : `${(x * 100).toFixed(x > 0 && x < 0.1 ? 1 : 0)}%`);
  const one = x => (x === null || x === undefined ? 'n/a' : x.toFixed(1));
  const FORMAT = { novelty: v => String(v), showdown: pct, avg_pot: one, preflop: pct, split: pct, low: pct, allin: pct, actions: one,
    spread: v => (v === null || v === undefined ? 'n/a' : v.toFixed(0)), streak: pct, speed: one };
  const LABEL_FIELD = [[/^Count/, 'gn-count'], [/^Seed/, 'gn-seed'], [/^Novelty/, 'gn-floor'], [/^Hands per/, 'gn-hands'],
    [/^Time budget/, 'gn-budget'], [/base/i, 'gn-base']];

  // ---------- form <-> remembered settings ----------
  function status(text, kind) {
    const node = $('gn-status');
    node.className = 'dz-status' + (kind ? ' ' + kind : '');
    node.textContent = text;
  }
  function cstatus(text, kind, path) {
    const node = $('gn-cstatus');
    node.className = 'dz-status' + (kind ? ' ' + kind : '');
    node.replaceChildren(text);
    if (path) node.append(el('span', 'Saved in ' + path, 'path'));
  }
  function flagControl(id) {
    const control = $(id);
    if (!control) return;
    control.setAttribute('aria-invalid', 'true');
    control.focus();
  }
  function clearFlags() { section.querySelectorAll('[aria-invalid]').forEach(n => n.removeAttribute('aria-invalid')); }

  // The builder fields of the kind of game being proposed (shared board, stud or draw), and its presets.
  const family = () => $('gn-family').value;
  // The share of hands that ended in the first betting round is named for the kind of game.
  const labelOf = (m, fam) => (m.id === 'preflop' && (fam || family()) !== 'board' ? ((fam || family()) === 'stud' ? 'Ended in the first round' : 'Ended before the first draw') : m.label);
  const runFamily = () => (st.record && st.record.settings.family) || 'board';
  const fieldsNow = () => (family() === 'board' ? st.opts.fields : st.opts.families[family()]);
  // Locks: one fieldset per builder field with a checkbox per allowed value.
  function buildLocks() {
    $('gn-locks').replaceChildren(...fieldsNow().map(field => {
      const set = el('fieldset');
      set.dataset.field = field.key;
      set.append(el('legend', field.label));
      field.values.forEach((value, i) => {
        const label = el('label', undefined, 'check');
        const box = el('input');
        box.type = 'checkbox';
        box.checked = true;
        box.dataset.field = field.key;
        box.dataset.i = String(i);
        label.append(box, el('span', field.texts[i]));
        set.append(label);
      });
      return set;
    }));
  }
  function readLocks() {
    const locks = {};
    let empty = null;
    for (const field of fieldsNow()) {
      const boxes = [...$('gn-locks').querySelectorAll(`input[data-field="${field.key}"]`)];
      const allowed = boxes.filter(b => b.checked).map(b => field.values[Number(b.dataset.i)]);
      const set = $('gn-locks').querySelector(`fieldset[data-field="${field.key}"]`);
      if (!set) continue;                      // the kind of game was just changed: the locks are rebuilt in a moment
      set.dataset.locked = String(allowed.length < boxes.length);
      if (!allowed.length && !empty) empty = field;
      if (allowed.length && allowed.length < boxes.length) locks[field.key] = allowed;
    }
    const n = Object.keys(locks).length;
    $('gn-lock-count').textContent = n ? `${n} field${n === 1 ? '' : 's'} restricted` : 'none locked';
    return { locks, empty };
  }
  function writeLocks(locks) {
    for (const field of fieldsNow()) {
      const allowed = (locks || {})[field.key];
      $('gn-locks').querySelectorAll(`input[data-field="${field.key}"]`).forEach(b => {
        b.checked = !allowed || allowed.includes(field.values[Number(b.dataset.i)]);
      });
    }
    readLocks();
  }

  function fillBase() {
    const keep = $('gn-base').value;
    const nodes = [new Option('The builder form, as it is now', 'form')];
    if (st.candBase) nodes.push(new Option(`Proposal: ${st.candBase.name}`, 'cand'));
    const shipped = document.createElement('optgroup');
    shipped.label = 'Shipped games';
    shipped.append(...st.opts.presets.filter(p => (p.family || 'board') === family()).map(p => new Option(p.label, 'preset:' + p.key)));
    nodes.push(shipped);
    if (st.opts.submitted.length) {
      const mine = document.createElement('optgroup');
      mine.label = 'Submitted concepts';
      mine.append(...st.opts.submitted.map(c => new Option(`${c.name} (${c.shape})`, 'submitted:' + c.id)));
      nodes.push(mine);
    }
    $('gn-base').replaceChildren(...nodes);
    const has = [...$('gn-base').querySelectorAll('option')].some(o => o.value === keep);
    const first = st.opts.presets.find(p => (p.family || 'board') === family());
    $('gn-base').value = has ? keep : (family() === 'board' ? 'preset:plo' : 'preset:' + first.key);
  }
  function baseSpec() {
    const v = $('gn-base').value;
    if (v === 'form') return { concept: window.designForm.read() };
    if (v === 'cand') return { concept: st.candBase.concept };
    const [kind, value] = [v.slice(0, v.indexOf(':')), v.slice(v.indexOf(':') + 1)];
    return kind === 'preset' ? { preset: value } : { submitted: value };
  }
  // Switching the kind of game changes the fields that can be locked and the shipped games a variation can start from.
  function setFamily(value) {
    $('gn-family').value = value;
    buildLocks();
    writeLocks({});
    fillBase();
    if (st.prefs) buildWeights();
    $('gn-family-about').textContent = { board: 'Games with private cards and a shared board, like Hold\'em and Omaha.',
      stud: 'Games where cards are dealt face up and face down one street at a time, with a bring-in and no board.',
      draw: 'Games where every card is private and players swap cards between betting rounds.' }[value];
  }
  function syncMethod() {
    const method = $('gn-method').value;
    $('gn-method-about').textContent = st.opts.methods[method];
    $('gn-base-wrap').hidden = method !== 'variations';
  }
  function settingsNow() {
    const { locks } = readLocks();
    const settings = { method: $('gn-method').value, count: Number($('gn-count').value), seed: Number($('gn-seed').value), floor: Number($('gn-floor').value),
      hands: Number($('gn-hands').value), budget_seconds: Number($('gn-budget').value), locks };
    if (family() !== 'board') settings.family = family();             // a board run keeps the settings it always had
    return settings;
  }
  function remember() {
    window.prefs.set('generator.form', { ...settingsNow(), base: $('gn-base').value, prefs: st.prefs });
  }

  // ---------- ranking controls ----------
  function prefsPayload() {
    const out = {};
    for (const [id, p] of Object.entries(st.prefs)) {
      out[id] = { weight: p.weight, mode: p.mode };
      if (p.target !== null && p.target !== undefined && p.target !== '') out[id].target = SHARES.has(id) ? p.target / 100 : p.target;
    }
    return out;
  }
  function buildWeights() {
    $('gn-weights').replaceChildren(...st.opts.metrics.map(m => {
      const p = st.prefs[m.id];
      const mlabel = labelOf(m);
      const box = el('div', undefined, 'gn-weight');
      box.dataset.metric = m.id;
      const name = el('span', mlabel, 'gn-wname'), value = el('span', undefined, 'gn-wval');
      const slider = el('input');
      slider.type = 'range'; slider.min = '0'; slider.max = '10'; slider.step = '1'; slider.value = String(p.weight);
      slider.setAttribute('aria-label', `Weight for ${mlabel}`);
      const mode = el('select');
      mode.setAttribute('aria-label', `What to aim for with ${mlabel}`);
      mode.append(new Option('More is better', 'high'), new Option('Less is better', 'low'), new Option('Close to', 'near'));
      mode.value = p.mode;
      const target = el('input');
      target.type = 'number'; target.step = 'any';
      target.setAttribute('aria-label', `Target for ${mlabel}${SHARES.has(m.id) ? ' in percent' : ''}`);
      target.placeholder = SHARES.has(m.id) ? 'target %' : 'target';
      target.value = p.target === null || p.target === undefined ? '' : String(p.target);
      const aim = el('div', undefined, 'gn-aim');
      aim.append(mode, target);
      const sync = () => {
        value.textContent = `weight ${p.weight}`;
        box.dataset.on = String(p.weight > 0);
        target.hidden = mode.value !== 'near';
      };
      slider.oninput = () => { p.weight = Number(slider.value); sync(); changedPrefs(); };
      mode.onchange = () => {
        p.mode = mode.value;
        if (p.mode === 'near' && (p.target === null || p.target === undefined || p.target === '')) {
          const median = medianOf(m.id);
          if (median !== null) { p.target = SHARES.has(m.id) ? Math.round(median * 100) : Math.round(median * 10) / 10; target.value = String(p.target); }
        }
        sync(); changedPrefs();
      };
      target.oninput = () => { p.target = target.value.trim() === '' ? null : Number(target.value); changedPrefs(); };
      sync();
      box.append(name, value, slider, aim);
      return box;
    }));
  }
  function medianOf(id) {
    const values = metricValues(id).sort((a, b) => a - b);
    return values.length ? values[Math.floor(values.length / 2)] : null;
  }
  function changedPrefs() {
    remember();
    clearTimeout(st.rankTimer);
    st.rankTimer = setTimeout(() => { fetchRank().then(renderTable); }, 200);
  }
  async function fetchRank() {
    if (!st.run || !st.record) return;
    const seq = ++st.rankSeq;
    try {
      const out = await api('generator/rank', { run: st.run, prefs: prefsPayload() });
      if (seq !== st.rankSeq) return;
      st.order = new Map(out.order.map(row => [row.digest, row]));
      $('gn-formula').textContent = out.formula;
      $('gn-formula').classList.remove('bad');
    } catch (e) {
      if (seq !== st.rankSeq) return;
      $('gn-formula').textContent = e.message;
      $('gn-formula').classList.add('bad');
    }
  }

  // ---------- results ----------
  const valueOf = (c, id) => {
    if (id === 'novelty') return c.novelty;
    const t = c.test;
    return t && t.hands && !t.error ? t.metrics[id] : null;
  };
  function metricValues(id) {
    return st.record ? st.record.candidates.map(c => valueOf(c, id)).filter(v => v !== null && v !== undefined) : [];
  }
  function sorted() {
    const list = [...st.record.candidates];
    const { key, dir } = st.sort;
    const sign = dir === 'asc' ? 1 : -1;
    const get = c => {
      if (key === 'rank') { const row = st.order.get(c.digest); return row ? row.rank : null; }
      if (key === 'score') { const row = st.order.get(c.digest); return row ? row.score : null; }
      if (key === 'name') return c.name.toLowerCase();
      return valueOf(c, key);
    };
    return list.sort((a, b) => {
      const x = get(a), y = get(b);
      if ((x === null || x === undefined) !== (y === null || y === undefined)) return x === null || x === undefined ? 1 : -1;   // empty last
      if (x !== y && x !== null && x !== undefined) return (x < y ? -1 : 1) * sign;
      return a.digest < b.digest ? -1 : 1;
    });
  }
  function setSort(key) {
    st.sort = st.sort.key === key ? { key, dir: st.sort.dir === 'asc' ? 'desc' : 'asc' }
      : { key, dir: key === 'rank' || key === 'name' ? 'asc' : 'desc' };
    renderTable();
    const button = $('gn-head').querySelector(`button[data-key="${key}"]`);
    if (button) button.focus();
  }
  function th(key, text, cls) {
    const cell = el('th', undefined, cls);
    cell.scope = 'col';
    cell.setAttribute('aria-sort', st.sort.key === key ? (st.sort.dir === 'asc' ? 'ascending' : 'descending') : 'none');
    const button = el('button', text);
    button.type = 'button';
    button.dataset.key = key;
    button.onclick = () => setSort(key);
    cell.append(button);
    return cell;
  }
  function cell(c, id, scale) {
    const td = el('td');
    const v = valueOf(c, id);
    const box = el('div', undefined, 'gn-cell');
    box.append(el('span', v === null || v === undefined ? 'n/a' : FORMAT[id](v)));
    if (v !== null && v !== undefined) {
      const bar = el('span', undefined, 'gn-bar'), fill = el('i');
      fill.style.setProperty('--w', `${Math.max(0, Math.min(100, (v / scale) * 100)).toFixed(0)}%`);
      bar.append(fill);
      box.append(bar);
    }
    td.append(box);
    return td;
  }
  function scaleOf(id) {
    if (SHARES.has(id)) return 1;
    if (id === 'novelty') return 6;
    return Math.max(1e-9, ...metricValues(id));
  }
  // Measures that do not apply to a kind of game have no column: a stud or draw run without a qualifying low or a winner's button.
  const shownMetrics = () => st.opts.metrics.filter(m => !(st.record && st.record.settings.family && ['low', 'streak'].includes(m.id)
    && st.record.candidates.every(c => valueOf(c, m.id) === null || valueOf(c, m.id) === undefined)));
  function renderTable() {
    const record = st.record;
    if (!record) return;
    const head = el('tr');
    head.append(el('th', 'Compare'), th('rank', 'Rank'), th('name', 'Proposal', 'gn-name'), th('score', 'Score'),
      ...shownMetrics().map(m => th(m.id, labelOf(m, runFamily()))), el('th', 'What you can do'));
    head.firstChild.scope = 'col';
    head.lastChild.scope = 'col';
    $('gn-head').replaceChildren(head);
    const scales = Object.fromEntries(shownMetrics().map(m => [m.id, scaleOf(m.id)]));
    $('gn-body').replaceChildren(...sorted().map(c => {
      const tr = el('tr');
      const row = st.order.get(c.digest);
      const pick = el('td', undefined, 'gn-pick'), box = el('input');
      box.type = 'checkbox';
      box.checked = st.chosen.includes(c.digest);
      box.setAttribute('aria-label', `Compare ${c.name}`);
      box.onchange = () => togglePick(c.digest, box);
      pick.append(box);
      const name = el('td', undefined, 'gn-name');
      name.append(el('strong', `${c.index}. ${c.name}`), el('span', c.pitch));
      const t = c.test;
      if (t && t.error) name.append(el('span', `The engine stopped at hand ${t.error.hand}: ${t.error.message}. That is a finding about this game.`, 'gn-bad'));
      else if (t) name.append(el('span', `${t.hands} of ${t.requested} test hands in ${t.seconds} s${t.timed_out ? ' (the time budget cut it short, so its figures rest on fewer hands)' : ''}`));
      tr.append(pick, el('td', row ? String(row.rank) : ''), name, el('td', row && row.score !== null ? row.score.toFixed(2) : 'n/a'),
        ...shownMetrics().map(m => cell(c, m.id, scales[m.id])));
      const acts = el('td', undefined, 'gn-acts');
      const mk = (text, hint, handler) => {
        const b = el('button', text, 'secondary');
        b.type = 'button';
        b.setAttribute('aria-label', `${text}: ${c.name}`);
        b.title = hint;
        b.onclick = () => handler(c, b);
        return b;
      };
      acts.append(mk('Open in the builder', 'Put these rules in the form above', openIn),
        mk('Play a hand', 'Sit down at a table of bots with these rules', playHand),
        mk('Submit', 'Save it with the settings and seed that made it', submit),
        mk('Keep generating from this one', 'Make variations of this proposal', keepFrom),
        mk('Export', 'Write concept.json, rules.md, rules.html and, when it can be said, ruleset.json',
          () => window.conceptExport.run({ concept: c.concept, generator: { run: st.run, digest: c.digest } }, $('gn-cstatus'))));
      tr.append(acts);
      return tr;
    }));
    renderCompare();
  }
  function togglePick(digest, box) {
    if (box.checked) {
      if (st.chosen.length >= 4) {
        box.checked = false;
        cstatus('You can compare up to 4 proposals at a time. Untick one first.', 'bad');
        return;
      }
      st.chosen.push(digest);
    } else st.chosen = st.chosen.filter(d => d !== digest);
    renderCompare();
  }
  function shapeOf(c) {
    const k = c.concept;
    if (k.family === 'stud') return `stud: ${k.down_start} down and ${k.up_start} up, then ${k.up_streets} up, last card ${k.last_card}; ${k.ranking}; ${k.betting}; ${k.players} players${k.ante ? `, ante ${k.ante}` : ''}`;
    if (k.family === 'draw') return `draw: ${k.cards} cards, ${k.draws} draw${k.draws === 1 ? '' : 's'} of at most ${k.max_draw}; ${k.ranking}; ${k.betting}; ${k.players} players${k.button === 'winner' ? ', winner takes the button' : ''}`;
    return `${k.hole_cards} cards, use ${k.use}, ${k.betting}, ${k.pot === 'hilo' ? 'hi-lo' : 'high only'}${k.draw ? ', with a draw' : ''}, ${k.players} players, `
      + `blinds ${k.small_blind}/${k.big_blind}${k.ante ? `, ante ${k.ante}` : ''}, ${k.stack_bb} bb${k.button === 'winner' ? ', winner takes the button' : ''}`;
  }
  function renderCompare() {
    const picked = st.chosen.map(d => st.record && st.record.candidates.find(c => c.digest === d)).filter(Boolean);
    $('gn-compare').hidden = picked.length < 2;
    if (picked.length < 2) return;
    const head = el('tr');
    head.append(el('th', 'Measure'), ...picked.map(c => el('th', `${c.index}. ${c.name}`)));
    [...head.children].forEach(h => { h.scope = 'col'; });
    $('gn-cmp-head').replaceChildren(head);
    const rows = [['Rules', c => shapeOf(c)], ['Closest shipped game', c => c.closest], ['Test hands', c => (c.test ? `${c.test.hands} of ${c.test.requested}` : 'n/a')],
      ...shownMetrics().map(m => [labelOf(m, runFamily()), c => { const v = valueOf(c, m.id); return v === null || v === undefined ? 'n/a' : FORMAT[m.id](v); }])];
    $('gn-cmp-body').replaceChildren(...rows.map(([label, get]) => {
      const tr = el('tr');
      const first = el('th', label);
      first.scope = 'row';
      tr.append(first, ...picked.map(c => el('td', get(c))));
      return tr;
    }));
  }
  function renderSummary() {
    const r = st.record;
    const s = r.settings;
    const bits = [`${s.method}${r.base && s.method === 'variations' ? ` of “${r.base.label}”` : ''}, seed ${s.seed}`, `${r.generated} made (${r.considered} tried)`,
      `${r.candidates.length} tested with ${s.hands} hands each`];
    $('gn-summary').textContent = `Run ${r.id}: ${bits.join(' · ')}. ${r.message}`;
    const dropped = Object.entries(r.dropped);
    $('gn-dropped').textContent = (dropped.length ? 'Thrown away: ' + dropped.map(([why, n]) => `${n} ${why}`).join('; ') + '. ' : 'Nothing was thrown away. ')
      + (r.short || '');
    $('gn-results').hidden = false;
  }
  async function loadRun(id) {
    const record = await api('generator/result', { run: id });
    if (st.run !== id) return;
    st.record = record;
    st.chosen = st.chosen.filter(d => record.candidates.some(c => c.digest === d));
    renderSummary();
    await fetchRank();
    renderTable();
    return record;
  }

  // ---------- actions on one proposal ----------
  async function openIn(c, button, quiet) {
    cstatus('Opening…');
    try {
      const ok = await window.designForm.apply(c.concept);
      if (!quiet) window.designForm.focusForm();
      cstatus(ok ? `Opened “${c.name}” in the builder above. It can be tested and played there.` : `Opened “${c.name}” in the builder, but the builder says it cannot be played; see its message.`, ok ? 'good' : 'bad');
      return ok;
    } catch (e) { cstatus(e.message, 'bad'); return false; }
  }
  async function playHand(c) {
    if (!(await openIn(c, null, true))) return;
    if (window.designForm.play()) cstatus(`Dealing a hand of “${c.name}” at the table above.`, 'good');
    else cstatus('The builder is busy or the game cannot be played; try again in a moment.', 'bad');
  }
  async function submit(c) {
    cstatus('Saving…');
    try {
      const out = await api('concepts/submit', { concept: c.concept, notes: '', generator: { run: st.run, digest: c.digest } });
      cstatus(out.message, 'good', out.path);
      if (window.designForm.refreshList) window.designForm.refreshList().then(refreshSubmitted).catch(() => {});
    } catch (e) { cstatus(e.message, 'bad'); }
  }
  function keepFrom(c) {
    st.candBase = { name: c.name, concept: c.concept };
    fillBase();
    $('gn-method').value = 'variations';
    $('gn-base').value = 'cand';
    syncMethod();
    remember();
    cstatus(`The base is now “${c.name}”, with the method set to Variations. Press “Generate and test” to make variations of it.`, 'good');
    $('gn-start').scrollIntoView({ block: 'center', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    $('gn-start').focus({ preventScroll: true });
  }
  async function refreshSubmitted() {
    st.opts.submitted = (await api('generator/options', {})).submitted;
    fillBase();
  }

  // ---------- running ----------
  function setRunning(on) {
    st.running = on;
    $('gn-start').disabled = on;
    $('gn-stop').disabled = !on;
    $('gn-progress').hidden = !on;
  }
  function showProgress(s) {
    const cur = s.current;
    const total = Math.max(1, s.generated);
    let fraction = s.tested / total;
    if (cur) fraction += (cur.hands ? s.current.hands_done / cur.hands : 0) / total;
    $('gn-progress').value = Math.min(1, fraction);
    const where = s.phase === 'generating' ? 'Making proposals…'
      : cur ? `Testing proposal ${cur.index} of ${cur.of}, “${cur.name}”: hand ${cur.hands_done} of ${cur.hands}.` : `Tested ${s.tested} of ${s.generated}.`;
    status(`${where} ${s.elapsed} s of the ${s.budget_seconds} s budget used.${s.tested ? ` ${s.tested} finished so far.` : ''}`);
  }
  async function poll(id) {
    const mine = ++st.polling;
    setRunning(true);
    try {
      for (;;) {
        const s = await api('generator/status', { run: id });
        if (mine !== st.polling) return;
        if (s.status !== 'running') {
          await loadRun(id);
          status(s.message, s.status === 'error' ? 'bad' : 'good');
          setRunning(false);
          listRuns();
          return;
        }
        showProgress(s);
        if (s.tested !== st.tested) { st.tested = s.tested; st.run = id; if (s.tested) await loadRun(id); }
        await new Promise(resolve => setTimeout(resolve, 600));
      }
    } catch (e) {
      if (mine === st.polling) { setRunning(false); status(e.message, 'bad'); }
    }
  }
  async function start() {
    if (st.running) return;
    clearFlags();
    const { empty } = readLocks();
    if (empty) {
      status(`Allow at least one value for “${empty.label}”, or tick them all to leave it free.`, 'bad');
      const box = $('gn-locks').querySelector(`input[data-field="${empty.key}"]`);
      box.closest('fieldset').setAttribute('aria-invalid', 'true');
      $('gn-locks').closest('details').open = true;
      box.focus();
      return;
    }
    const body = settingsNow();
    if (body.method === 'variations') body.base = baseSpec();
    if (st.interview) body.interview = st.interview;
    status('Starting…');
    try {
      const out = await api('generator/start', body);
      st.run = out.run; st.record = null; st.order = new Map(); st.chosen = []; st.tested = -1;
      $('gn-results').hidden = true;
      cstatus('');
      st.interview = null;
      remember();
      poll(out.run);
    } catch (e) {
      status(e.message, 'bad');
      const hit = LABEL_FIELD.find(([re]) => re.test(e.message));
      const named = fieldsNow().find(f => e.message.startsWith(f.label));
      if (hit) flagControl(hit[1]);
      else if (named) { const box = $('gn-locks').querySelector(`input[data-field="${named.key}"]`); if (box) { $('gn-locks').closest('details').open = true; box.focus(); } }
    }
  }
  async function stop() {
    $('gn-stop').disabled = true;
    status('Stopping… the proposal being tested is not kept; the finished ones are.');
    try { await api('generator/stop', { run: st.run }); } catch (e) { status(e.message, 'bad'); }
  }
  $('gn-start').onclick = start;
  $('gn-stop').onclick = stop;
  $('gn-newseed').onclick = () => { $('gn-seed').value = String(1 + Math.floor(Math.random() * 1e9)); remember(); status('A new seed is set. Press “Generate and test”.'); };
  $('gn-unlock').onclick = () => { writeLocks({}); remember(); };
  $('gn-method').onchange = () => { syncMethod(); remember(); };
  form.addEventListener('input', () => { st.interview = null; readLocks(); remember(); });
  form.addEventListener('change', () => { readLocks(); remember(); });
  form.addEventListener('submit', e => e.preventDefault());

  // ---------- earlier runs ----------
  function renderRuns(runs) {
    $('gn-runs').replaceChildren(...runs.map(r => {
      const li = el('li', undefined, 'dz-item');
      if (r.id === st.run) li.setAttribute('aria-current', 'true');
      const text = el('div', undefined, 'dz-item-text');
      const when = new Date(r.created);
      text.append(el('strong', `${r.method}${r.base ? ' of ' + r.base : ''}, seed ${r.seed}`),
        el('span', `${r.id} · ${Number.isNaN(when.getTime()) ? r.created : when.toLocaleString('en-CA', { dateStyle: 'short', timeStyle: 'short' })} · ${r.tested} of ${r.count} tested · ${r.status}`));
      const buttons = el('div', undefined, 'buttons');
      const open = el('button', 'Open', 'secondary');
      open.type = 'button';
      open.setAttribute('aria-label', `Open run ${r.id}`);
      open.onclick = () => openRun(r.id);
      buttons.append(open);
      li.append(text, buttons);
      return li;
    }));
    if (!runs.length) $('gn-runs-status').textContent = 'No runs yet. Each run is saved here.';
  }
  async function listRuns() {
    try { renderRuns((await api('generator/runs', {})).runs); } catch (e) { $('gn-runs-status').textContent = e.message; }
  }
  async function openRun(id) {
    $('gn-runs-status').textContent = 'Opening…';
    try {
      st.run = id; st.chosen = []; st.order = new Map();
      const record = await loadRun(id);
      const s = record.settings;
      $('gn-method').value = s.method; $('gn-count').value = s.count; $('gn-seed').value = s.seed; $('gn-floor').value = s.floor;
      $('gn-hands').value = s.hands; $('gn-budget').value = s.budget_seconds;
      setFamily(s.family || 'board');
      writeLocks(s.locks);
      document.dispatchEvent(new CustomEvent('interview:load', { detail: { answers: record.interview, name: `run ${id}` } }));
      if (record.base && s.method === 'variations') { st.candBase = { name: record.base.label, concept: record.base.concept }; fillBase(); $('gn-base').value = 'cand'; }
      syncMethod();
      remember();
      $('gn-runs-status').textContent = `Opened run ${id}. The settings above are the ones it used: press “Generate and test” to run them again.`;
      listRuns();
    } catch (e) { $('gn-runs-status').textContent = e.message; }
  }

  // The interview's way in: set the form from what the answers decided, put its ranking weights on the sliders, and run.
  window.generatorForm = {
    async runFrom(res, count, answers) {
      const g = res.generator;
      section.open = true;
      $('gn-method').value = g.method;
      $('gn-count').value = String(count);
      $('gn-floor').value = String(g.floor);
      setFamily(g.family || 'board');
      writeLocks(g.locks);
      fillBase();
      if (g.base && [...$('gn-base').querySelectorAll('option')].some(o => o.value === 'preset:' + g.base.preset)) $('gn-base').value = 'preset:' + g.base.preset;
      syncMethod();
      if (Object.keys(res.prefs).length) {            // the answers choose what to rank by: only those weights are on
        for (const p of Object.values(st.prefs)) p.weight = 0;
        for (const [id, p] of Object.entries(res.prefs)) Object.assign(st.prefs[id], p);
        buildWeights();
      }
      remember();
      st.interview = answers;
      section.scrollIntoView({ block: 'start', behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
      await start();
    },
  };

  // ---------- start up ----------
  async function init() {
    try {
      st.opts = await api('generator/options', {});
    } catch (e) {
      status(e.message, 'bad');
      return;
    }
    const saved = window.prefs.get('generator.form', null) || {};
    const d = st.opts.defaults;
    $('gn-method').replaceChildren(...Object.entries(st.opts.methods).map(([k, v]) => new Option(v.split(':')[0], k)));
    st.prefs = JSON.parse(JSON.stringify(st.opts.prefs));
    for (const [id, p] of Object.entries(saved.prefs || {})) if (st.prefs[id] && p && typeof p === 'object') Object.assign(st.prefs[id], p);
    $('gn-family').replaceChildren(new Option('Shared board cards', 'board'), new Option('Stud (cards face up to each player)', 'stud'), new Option('Draw games', 'draw'));
    $('gn-family').value = ['board', 'stud', 'draw'].includes(saved.family) ? saved.family : 'board';
    $('gn-family').onchange = () => { setFamily(family()); remember(); };
    $('gn-method').value = st.opts.methods[saved.method] ? saved.method : d.method;
    $('gn-count').value = saved.count || d.count; $('gn-seed').value = saved.seed === undefined ? d.seed : saved.seed;
    $('gn-floor').value = saved.floor === undefined ? d.floor : saved.floor; $('gn-hands').value = saved.hands || d.hands;
    $('gn-budget').value = saved.budget_seconds || d.budget_seconds;
    setFamily(family());
    writeLocks(saved.locks);
    if (saved.base && [...$('gn-base').querySelectorAll('option')].some(o => o.value === saved.base)) $('gn-base').value = saved.base;
    buildWeights();
    $('gn-defs').replaceChildren(...st.opts.metrics.flatMap(m => [el('dt', `${m.label} (from ${m.source})`), el('dd', m.definition)]));
    $('gn-formula').textContent = st.opts.formula;
    $('gn-folder').textContent = `Runs are saved in ${st.opts.folder}`;
    syncMethod();
    renderRuns(st.opts.runs);
    const live = st.opts.runs.find(r => r.status === 'running');
    if (live) { st.run = live.id; poll(live.id); }
  }
  init();
})();
