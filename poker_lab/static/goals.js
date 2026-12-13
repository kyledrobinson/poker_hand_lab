'use strict';
/* Goals tracker (docs/GOALS_SPEC.md). A goal is a target on a number the site already computes from the stored hands, drills and
   solves; every figure here comes from /api/goals/* and is measured, never estimated. This file draws the top-bar ring, the Goals
   section on the Learn tab (#goals), the one-line summary on the Play tab and the session recap. Page text is set with textContent
   only. Leak and EV figures are "on the numbers"; nothing here promises results at a real table. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('goals')) return;
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const TZ = (() => { try { return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC'; } catch (e) { return 'UTC'; } })();
  const withTz = data => Object.assign({ tz: TZ }, data);
  const ARC = 94.25;                                       // the circumference of the ring (2 * pi * 15)
  const S = { cat: null, list: null, review: null, form: null, data: null, archived: false, confirm: null, tries: 0, ready: false, baseline: null, sessionKey: '',
    seen: new Set(), failed: false };

  const PERIOD = { day: 'today', week: 'this week', month: 'this month', total: 'in total', by_date: '' };
  const STATE = { met: ['✓', 'met'], missed: ['✗', 'missed'], paused: ['‖', 'paused'], nodata: ['·', 'no data'] };
  const num = v => (v === null || v === undefined ? 'n/a' : String(Math.round(v * 100) / 100));
  const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const plain = cards => (cards || []).map(c => (c[0] === 'T' ? '10' : c[0]) + ({ s: '♠', h: '♥', d: '♦', c: '♣' }[c[1]] || '')).join(' ');
  const signed = n => (n > 0 ? '+' : n < 0 ? '−' : '') + Math.abs(Math.round(n * 10) / 10);
  const unitText = (unit, value) => (unit === '%' ? '%' : unit === 'ratio' ? '' : unit === 'bb' ? ' bb' : unit === 'bb/100' ? ' bb/100'
    : unit === 'per 100 hands' ? ' per 100 hands' : ' ' + (value === 1 && unit.endsWith('s') ? unit.slice(0, -1) : unit));
  const say = (text, isError) => { const m = $('goals-msg'); m.textContent = text || ''; m.classList.toggle('error', Boolean(isError)); };
  const metricOf = key => (S.cat ? S.cat.metrics.find(m => m.key === key) : null);

  function targetText(g) {
    const u = unitText(g.unit, g.target);
    if (g.target_high !== null && g.target_high !== undefined) return `between ${num(g.target)} and ${num(g.target_high)}${unitText(g.unit, 2)}`;
    return `${g.direction === 'at_least' ? 'at least' : 'at most'} ${num(g.target)}${u}`;
  }
  const periodText = g => (g.period === 'by_date' ? `by ${g.due}` : PERIOD[g.period]);

  // ---------------------------------------------------------------- the ring and the Play-tab line
  function renderRing(summary) {
    const a = $('goals-ring');
    if (!summary) { a.hidden = true; return; }
    a.hidden = false;
    const { active, on_track: on } = summary;
    const frac = active ? on / active : 0;
    $('goals-ring-arc').setAttribute('stroke-dasharray', `${(frac * ARC).toFixed(2)} ${ARC}`);
    a.classList.toggle('none', !active);
    a.classList.toggle('warn', Boolean(active) && on < active);
    $('goals-ring-text').textContent = active ? `${on}/${active}` : 'Goals';   // short: the top bar is full at 1366px; the aria-label carries the words
    a.setAttribute('aria-label', active ? `Goals: ${on} of ${active} on track` : 'Goals: none set yet');
  }

  async function loadSummary() {
    S.lastSummary = Date.now();
    try {
      const out = await api('goals/summary', withTz({}));
      S.failed = false;
      renderRing(out.summary);
      return out;
    } catch (e) {
      S.failed = true;
      $('goals-ring').hidden = true;
      return null;
    }
  }

  const behind = items => items.filter(i => i.on_track === false).sort((a, b) => a.progress - b.progress)[0];
  function todayLine(out) {
    const box = $('goals-today');
    if (!out || !out.summary.active || prefs.get('goals.today', '') === today()) { box.hidden = true; return; }
    const { active, on_track: on } = out.summary;
    const worst = behind(out.items);
    $('goals-today-text').textContent = `Today's goals: ${on} of ${active} on track.` + (worst ? ` ${worst.title}: ${worst.text}` : '');
    $('goals-today-text').title = $('goals-today-text').textContent;
    box.hidden = false;
  }
  $('goals-today-x').onclick = () => { prefs.set('goals.today', today()); $('goals-today').hidden = true; };

  // ---------------------------------------------------------------- the session recap
  const snapshot = out => { const m = {}; for (const i of out.items) m[i.id] = { value: i.value, title: i.title, unit: i.unit, target: i.target, text: i.text, on_track: i.on_track }; return m; };
  function showRecap(items) {
    const list = $('goals-recap-list');
    list.replaceChildren(...items.map(t => mk('li', t)));
    $('goals-recap').hidden = !items.length;
  }
  $('goals-recap-x').onclick = () => { $('goals-recap').hidden = true; };
  async function recap() {
    if (!S.baseline) return;
    const out = await loadSummary();
    if (!out) return;
    const now = snapshot(out), lines = [];
    for (const [id, was] of Object.entries(S.baseline)) {
      const cur = now[id];
      if (!cur || cur.value === was.value) continue;
      lines.push(`${cur.title}: ${num(was.value)} to ${num(cur.value)}${unitText(cur.unit, 2)} (target ${num(cur.target)}). ${cur.text}`);
    }
    S.baseline = now;
    S.sessionKey = '';                                       // the next hand starts a new baseline
    showRecap(lines);
  }
  async function sessionStarted(key) {                     // the first hand of a play session: remember where the goals stood
    if (S.sessionKey === key) return;
    S.sessionKey = key;
    const out = await loadSummary();
    if (!out) return;
    S.baseline = snapshot(out);
    todayLine(out);
  }

  // ---------------------------------------------------------------- the list
  function progressBar(g) {
    const p = mk('progress');
    p.max = 100;
    p.value = Math.round(g.current.progress * 100);
    p.setAttribute('aria-label', `${g.title}: ${Math.round(g.current.progress * 100)} percent of the way`);
    return p;
  }

  function historyRow(g) {
    const row = mk('div', undefined, 'goal-history');
    if (g.period === 'total' || g.period === 'by_date') return row;
    const label = mk('span', g.history.length ? 'Past periods:' : 'No closed period yet.');
    row.append(label);
    const cells = mk('span', undefined, 'gh-cells');
    for (const h of g.history) {
      const [glyph, word] = STATE[h.state] || ['?', h.state];
      const c = mk('span', glyph, `gh-cell gh-${h.state}${h.frozen ? '' : ' gh-live'}`);
      c.title = `${h.period_start}${h.period_end !== h.period_start ? ' to ' + h.period_end : ''}: ${word}${h.value !== null && h.value !== undefined ? ', ' + num(h.value) : ''}${h.frozen ? '' : ' (measured now, not yet frozen)'}`;
      c.setAttribute('role', 'img');
      c.setAttribute('aria-label', c.title);
      cells.append(c);
    }
    row.append(cells);
    const st = g.streak;
    const streak = mk('span', `Streak ${st.current} · best ${st.best}`);
    streak.title = st.rule;
    row.append(streak);
    if (g.history_total > g.history.length) row.append(mk('span', `(last ${g.history.length} of ${g.history_total})`));
    return row;
  }

  function goalCard(g) {
    const c = g.current;
    const card = mk('article', undefined, `goal ${g.status}${c && c.on_track === false ? ' off' : ''}`);
    card.dataset.goal = g.id;
    card.setAttribute('aria-label', g.title);
    const head = mk('div', undefined, 'goal-head');
    head.append(mk('h3', g.title));
    const badges = mk('span');
    if (g.status !== 'active') badges.append(mk('span', g.status, 'goal-badge warn'));
    if (c && g.status === 'active') {
      const word = c.state === 'met' ? 'met' : c.on_track === true ? 'on track' : c.on_track === false ? (g.kind === 'count' ? 'behind' : 'off target') : 'no data yet';
      badges.append(mk('span', word, `goal-badge ${c.on_track === true || c.state === 'met' ? 'on' : c.on_track === false ? 'off' : ''}`));
    }
    head.append(badges);
    card.append(head);
    card.append(mk('p', `${g.metric_label}: ${targetText(g)}, ${periodText(g)}.`, 'goal-fine'));
    if (c) {
      const v = mk('p', undefined, 'goal-value');
      v.append(mk('strong', num(c.value)), document.createTextNode(`${unitText(c.unit, c.value)} of ${num(g.target)}${g.target_high !== null && g.target_high !== undefined ? '–' + num(g.target_high) : ''}${unitText(c.unit, g.target)} (${PERIOD[g.period] || periodText(g)}, ${c.period_start}${c.period_end && c.period_end !== c.period_start ? ' to ' + c.period_end : ''})`));
      card.append(v, progressBar(g), mk('p', c.text, 'goal-text'));
      if (c.warning) card.append(mk('p', c.warning, 'goal-warning'));
      if (c.pending) card.append(mk('p', `Still working out Decision maths for ${c.pending} hand${c.pending === 1 ? '' : 's'}; this figure will update.`, 'goal-fine'));
      card.append(mk('p', `Basis: ${c.basis}.${c.thin ? ' A thin sample: read it lightly.' : ''}`, 'goal-fine'));
    }
    card.append(historyRow(g));
    if (g.tz_mismatch) {
      const p = mk('p', `This goal's periods use ${g.tz}; this browser is on ${TZ}. `, 'goal-fine');
      const b = mk('button', `Use ${TZ}`, 'linkbtn');
      b.type = 'button';
      b.onclick = () => change({ id: g.id, tz: TZ }, `Periods now follow ${TZ}. Periods already closed keep the values they were frozen with.`);
      p.append(b);
      card.append(p);
    }
    card.append(definition(g));
    card.append(buttons(g));
    if (S.confirm === g.id) card.append(confirmBox(g));
    return card;
  }

  function definition(g) {
    const d = mk('details');
    d.append(mk('summary', 'Definition and filters'));
    d.append(mk('p', g.definition.metric), mk('p', g.definition.target), mk('p', `Filters: ${g.definition.filters}.`), mk('p', `Time zone: ${g.definition.time_zone}.`));
    for (const r of g.definition.rules) d.append(mk('p', r));
    d.append(mk('p', g.definition.honest));
    return d;
  }

  function button(text, handler, cls, label) {
    const b = mk('button', text, cls || 'secondary small');
    b.type = 'button';
    if (label) b.setAttribute('aria-label', label);
    b.onclick = handler;
    return b;
  }

  function buttons(g) {
    const row = mk('div', undefined, 'goal-buttons');
    if (g.status !== 'archived') row.append(button('See the data', () => openData(g), undefined, `See the data behind ${g.title}`));
    if (g.status !== 'archived') row.append(button('Edit', () => openForm(g), undefined, `Edit ${g.title}`));
    if (g.status === 'active') row.append(button('Pause', () => change({ id: g.id, status: 'paused' }, 'Paused. Periods that close while it is paused are skipped by streaks.'), undefined, `Pause ${g.title}`));
    if (g.status === 'paused' || g.status === 'done') row.append(button('Resume', () => change({ id: g.id, status: 'active' }, 'Resumed.'), undefined, `Resume ${g.title}`));
    if (g.status === 'active' && (g.period === 'total' || g.period === 'by_date')) row.append(button('Mark done', () => change({ id: g.id, status: 'done' }, 'Marked done.'), undefined, `Mark ${g.title} done`));
    if (g.status === 'archived') row.append(button('Restore', () => change({ id: g.id, status: 'active' }, 'Restored.'), undefined, `Restore ${g.title}`));
    else row.append(button('Archive', () => change({ id: g.id, status: 'archived' }, 'Archived. It keeps its history; Show archived lists it.'), undefined, `Archive ${g.title}`));
    if (g.status !== 'archived' && g.period !== 'total' && g.period !== 'by_date') row.append(button('Recalculate history', () => recalc(g), undefined, `Recalculate the history of ${g.title}`));
    row.append(button('Delete…', () => { S.confirm = g.id; render(); }, undefined, `Delete ${g.title}`));
    return row;
  }

  function confirmBox(g) {
    const box = mk('div', undefined, 'goal-confirm');
    box.setAttribute('role', 'alertdialog');
    box.setAttribute('aria-label', `Delete ${g.title}`);
    box.append(mk('p', `Delete "${g.title}" and its ${g.history_total} recorded period${g.history_total === 1 ? '' : 's'}? Your hands, drills and solves are not touched. Archive it instead to keep the history.`));
    const row = mk('div', undefined, 'goal-buttons');
    row.append(button('Delete', async () => {
      try { await api('goals/delete', { id: g.id, confirm: true }); S.confirm = null; say(`Deleted "${g.title}".`); if (S.data && S.data.goal === g.id) closeData(); await refresh(); }
      catch (e) { say(e.message, true); }
    }, 'primary small'), button('Keep it', () => { S.confirm = null; render(); }));
    box.append(row);
    return box;
  }

  async function change(body, message) {
    try {
      await api('goals/update', body);
      say(message);
      await refresh();
    } catch (e) { say(e.message, true); }
  }

  async function recalc(g) {
    try {
      const out = await api('goals/recalculate', { id: g.id });
      say(out.recomputed ? `Recalculated ${out.recomputed} period${out.recomputed === 1 ? '' : 's'} (${out.changed.length} changed). The old rows are kept, marked superseded.`
        : `Nothing changed: all ${out.unchanged} closed period${out.unchanged === 1 ? '' : 's'} still give the same numbers.`);
      await refresh();
    } catch (e) { say(e.message, true); }
  }

  function render() {
    const out = S.list;
    const list = $('goals-list');
    if (!out) { list.replaceChildren(); return; }
    const t = out.summary;
    $('goals-tally').textContent = !out.goals.length ? (S.archived ? 'No archived goals.' : 'No goals yet. Make one from a template or build your own.')
      : `${t.on_track} of ${t.active} active goal${t.active === 1 ? '' : 's'} on track${t.paused ? `, ${t.paused} paused` : ''}.`;
    list.replaceChildren(...out.goals.map(goalCard));
  }

  async function refresh(options) {
    const opts = options || {};
    S.last = Date.now();
    try {
      if (opts.sync !== false) { try { await api('goals/sync', withTz({})); } catch (e) { /* a read-only account cannot freeze periods: it still looks */ } }
      const out = await api('goals/list', withTz({ archived: S.archived }));
      S.list = out;
      $('goals').hidden = false;
      $('goals-honest').textContent = out.honest;
      const sel = $('goals-week-start');
      sel.value = out.settings.week_start;
      render();
      if (!S.archived) { renderRing(out.summary); S.lastSummary = Date.now(); if (tabNow() === 'play') todayLine(out); } else loadSummary();
      if (out.pending && S.tries < 40) { S.tries += 1; setTimeout(() => refresh({ sync: true }), 400); } else S.tries = 0;
      if (opts.review !== false) loadReview();
    } catch (e) {
      S.failed = true;
      $('goals').hidden = true;
      $('goals-ring').hidden = true;
    }
  }

  // ---------------------------------------------------------------- the data behind a goal
  function closeData() { S.data = null; $('goals-data').hidden = true; $('goals-data').replaceChildren(); }
  async function openData(g, period) {
    try {
      const out = await api('goals/data', Object.assign({ id: g.id }, period ? { period_start: period } : {}));
      S.data = { goal: g.id, out, view: g };
      renderData();
      $('goals-data').scrollIntoView({ block: 'nearest', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    } catch (e) { say(e.message, true); }
  }

  function dataTable(out) {
    const wrap = mk('div', undefined, 'gd-wrap');
    const table = mk('table', undefined, 'gd-table');
    const head = cols => { const tr = mk('tr'); for (const c of cols) tr.append(mk('th', c)); const th = mk('thead'); th.append(tr); table.append(th); };
    const body = mk('tbody');
    table.append(body);
    const row = cells => { const tr = mk('tr'); for (const c of cells) { const td = mk('td'); if (c instanceof Node) td.append(c); else td.textContent = c; tr.append(td); } body.append(tr); };
    if (out.kind === 'hands') {
      head(['#', 'When', 'Game', 'Stakes', 'Your cards', 'Result', ...(out.rows.some(r => r.reviewed) ? ['Reviewed'] : []), '']);
      for (const r of out.rows) {
        const res = mk('span', `${signed(r.net_bb)} bb`, r.net_bb > 0 ? 'up' : r.net_bb < 0 ? 'down' : '');
        const open = button('Review', () => { if (window.PlayedUI) PlayedUI.review(r.session, r.id); }, 'secondary small', `Review hand ${r.n} of ${r.game_name}`);
        row([String(r.n), when(r.played_at), r.game_name, r.stakes, plain(r.hero_cards), res, ...(out.rows.some(x => x.reviewed) ? [when(r.reviewed)] : []), open]);
      }
    } else if (out.kind === 'drills') {
      head(['When', 'Drill', 'Hand', 'Spot', 'Grade', 'EV given up']);
      for (const r of out.rows) row([when(r.answered), r.type, r.hand, r.spot, r.grade, r.ev_given_up_bb === null || r.ev_given_up_bb === undefined ? '' : `${num(r.ev_given_up_bb)} bb`]);
    } else if (out.kind === 'deck') {
      head(['Drill', 'Hand', 'Spot']);
      for (const r of out.rows) row([r.type, r.hand, r.spot]);
    } else if (out.kind === 'solves') {
      head(['Hand', 'Solve finished']);
      for (const r of out.rows) row([r.hand, when(r.finished)]);
    } else if (out.kind === 'days') {
      head(['Day', 'Study time', 'All active time', 'Hands', 'Active day']);
      for (const r of out.rows) row([r.day, `${Math.round(r.study_seconds / 60)} min`, `${Math.round(r.active_seconds / 60)} min`, String(r.hands), r.active ? 'yes' : 'no']);
    } else if (out.kind === 'concepts') {
      head(['Concept (rules digest)', 'Kind', 'Last']);
      for (const r of out.rows) row([r.concept.slice(0, 12), r.kind, when(r.happened)]);
    }
    wrap.append(table);
    return wrap;
  }

  function renderData() {
    const box = $('goals-data');
    if (!S.data) { closeData(); return; }
    const { out, view } = S.data;
    box.hidden = false;
    box.replaceChildren();
    box.append(mk('h3', `What "${out.title}" counts`));
    const top = mk('div', undefined, 'gd-top');
    const label = mk('label', 'Period');
    const sel = mk('select');
    sel.id = 'goals-data-period';
    const options = [...view.history.map(h => h.period_start).reverse(), 'current'];
    const seen = new Set();
    const cur = view.current ? view.current.period_start : null;
    for (const p of [cur, ...view.history.map(h => h.period_start).reverse()].filter(x => x && !seen.has(x) && seen.add(x))) {
      const o = mk('option', p === cur ? `${p} (now)` : p);
      o.value = p;
      sel.append(o);
    }
    sel.value = out.period_start;
    sel.onchange = () => openData(view, sel.value);
    label.append(sel);
    if (view.period !== 'total' && view.period !== 'by_date') top.append(label);
    top.append(button('Close', () => { closeData(); }, 'secondary small'));
    box.append(top);
    box.append(mk('p', `${out.total} row${out.total === 1 ? '' : 's'} in ${out.period_start}${out.period_end && out.period_end !== out.period_start ? ' to ' + out.period_end : ''}${out.total > out.rows.length ? `; showing the latest ${out.rows.length}` : ''}.`, 'goal-fine'));
    if (out.note) box.append(mk('p', out.note, 'goal-fine'));
    if (out.rows.length) box.append(dataTable(out)); else box.append(mk('p', 'Nothing counted in this period.', 'goal-fine'));
    const links = mk('div', undefined, 'goal-buttons');
    if (out.open === 'leaks') links.append(button('Open the leak finder', openLeaks, 'secondary small'));
    if (out.open === 'drills') links.append(button('Open Drills', () => { location.hash = '#solver-tab/drills'; }, 'secondary small'));
    if (out.open === 'solved') links.append(button('Open Solved hands', () => { location.hash = '#solver-tab/solved'; }, 'secondary small'));
    if (out.open === 'hud') links.append(button('Open My HUD', () => { location.hash = '#hud'; }, 'secondary small'));
    if (out.open === 'design') links.append(button('Open the Design tab', () => { location.hash = '#design'; }, 'secondary small'));
    if (links.children.length) box.append(links);
  }

  function openLeaks() {                                     // the leak finder reads played hands; it has no date or stake filters, the list above is the exact set
    location.hash = '#hands';
    prefs.set('leaks.source', 'played');
    const select = $('lk-source');
    if (select) { select.value = 'played'; select.dispatchEvent(new Event('change')); }
    if (window.Leaks) window.Leaks.open();
  }

  // ---------------------------------------------------------------- the form
  const F = { editing: null, fields: {} };
  function check(name, text, checked) {
    const l = mk('label', undefined, 'gf-check');
    const i = mk('input');
    i.type = 'checkbox'; i.name = name; i.checked = Boolean(checked);
    l.append(i, document.createTextNode(text));
    return [l, i];
  }
  function group(legend, items, chosen, field) {
    const fs = mk('fieldset', undefined, 'gf-checks');
    fs.append(mk('legend', legend));
    const inner = mk('div');
    F.fields[field] = [];
    for (const [value, text] of items) {
      const [l, i] = check(field, text, (chosen || []).includes(value));
      i.value = String(value);
      F.fields[field].push([value, i]);
      inner.append(l);
    }
    fs.append(inner);
    return fs;
  }
  function labelled(text, input) { const l = mk('label', text); l.append(input); return l; }
  function field(type, id, value) { const i = mk('input'); i.type = type; i.id = id; if (value !== undefined && value !== null) i.value = value; return i; }
  function select(id, options, value) {
    const s = mk('select'); s.id = id;
    for (const [v, t] of options) { const o = mk('option', t); o.value = v; s.append(o); }
    if (value !== undefined) s.value = value;
    return s;
  }

  function openForm(goal, template) {
    if (!S.cat) return;
    const form = $('goals-form');
    F.editing = goal ? goal.id : null;
    const t = goal || template || {};
    const params = goal ? goal.params : t;
    const filters = (goal ? goal.params.filters : t.filters) || {};
    form.replaceChildren();
    form.hidden = false;
    $('goals-new').setAttribute('aria-expanded', 'true');
    form.append(mk('h3', goal ? `Edit "${goal.title}"` : 'New goal'));
    if (!goal) {
      const row = mk('div', undefined, 'gf-templates');
      row.setAttribute('role', 'group');
      row.setAttribute('aria-label', 'Templates');
      for (const tpl of S.cat.templates) row.append(button(tpl.title, () => openForm(null, Object.assign({ title: tpl.title }, tpl.goal)), 'pill'));
      form.append(mk('p', 'Start from a template, then change anything before you make the goal.', 'gf-hint'), row);
    }
    const metricSel = mk('select'); metricSel.id = 'gf-metric';
    const groups = {};
    for (const m of S.cat.metrics) { (groups[m.group] = groups[m.group] || []).push(m); }
    for (const [name, items] of Object.entries(groups)) {
      const og = mk('optgroup'); og.label = name;
      for (const m of items) { const o = mk('option', m.label); o.value = m.key; og.append(o); }
      metricSel.append(og);
    }
    metricSel.value = t.metric || 'hands';
    metricSel.disabled = Boolean(goal);
    const title = field('text', 'gf-title', t.title || ''); title.maxLength = 80; title.placeholder = 'Optional: a name for the goal';
    const direction = select('gf-direction', [['at_least', 'at least'], ['at_most', 'at most']], t.direction || 'at_least');
    const target = field('number', 'gf-target', t.target); target.step = 'any';
    const high = field('number', 'gf-high', params.target_high !== undefined ? params.target_high : t.target_high); high.step = 'any';
    const period = select('gf-period', [['day', 'each day'], ['week', 'each week'], ['month', 'each calendar month'], ['total', 'in total, no deadline'], ['by_date', 'by a date']], t.period || 'week');
    period.disabled = Boolean(goal);
    const due = field('date', 'gf-due', t.due || '');
    const weekStart = select('gf-weekstart', [['monday', 'Monday'], ['sunday', 'Sunday']], (goal ? goal.params.week_start : S.list && S.list.settings.week_start) || 'monday');
    const drillType = select('gf-drilltype', [['any', 'any drill'], ...S.cat.drill_types.map(d => [d, d])], params.drill_type || 'any');
    const conceptKind = select('gf-conceptkind', [['either', 'tested or submitted'], ['tested', 'tested'], ['submitted', 'submitted']], params.concept_kind || 'either');
    const minSample = field('number', 'gf-minsample', params.min_sample || ''); minSample.min = '1'; minSample.step = '1';
    const [newLabel, newOnly] = check('new_only', 'New games only: games whose first counted hand falls in the period', params.new_only);
    const notes = mk('textarea'); notes.id = 'gf-notes'; notes.rows = 2; notes.maxLength = 500; notes.value = (goal ? goal.notes : t.notes) || '';
    const dateFrom = field('date', 'gf-datefrom', filters.date_from || '');
    const dateTo = field('date', 'gf-dateto', filters.date_to || '');
    const [studyLabel, study] = check('include_study', 'Include study hands (played with the cards up)', filters.include_study);

    const r1 = mk('div', undefined, 'gf-row'); r1.append(labelled('Measure', metricSel), labelled('Name', title));
    const r2 = mk('div', undefined, 'gf-row'); r2.append(labelled('Aim', direction), labelled('Target', target), labelled('Upper limit', high), labelled('Minimum sample', minSample));
    const r3 = mk('div', undefined, 'gf-row'); r3.append(labelled('Over', period), labelled('Due date', due), labelled('Weeks start on', weekStart), labelled('Drill type', drillType), labelled('Concepts', conceptKind));
    const defn = mk('p', '', 'gf-hint'); defn.id = 'gf-definition';
    const hint = mk('p', '', 'gf-hint'); hint.id = 'gf-hint';
    const gamesBox = group('Games', S.cat.games.map(g => [g.key, g.name]), filters.games, 'games');
    const sizes = [...new Set([...S.cat.table_sizes, ...(filters.table_sizes || [])])];
    const sizesBox = group('Table sizes', sizes.map(n => [n, `${n} players`]), filters.table_sizes, 'table_sizes');
    const stakeList = [...new Set([...S.cat.stakes, ...(filters.stakes || [])])];
    const stakesBox = group('Stakes (small blind / big blind)', stakeList.map(x => [x, x]), filters.stakes, 'stakes');
    const sourcesBox = group('Where the hands come from', S.cat.sources.map(x => [x, { play: 'Play tab', practice: 'Hands-tab practice', design: 'Design tab', import: 'Imported histories' }[x]]), filters.sources, 'sources');
    const r4 = mk('div', undefined, 'gf-row'); r4.append(labelled('From date', dateFrom), labelled('To date', dateTo), studyLabel, newLabel);
    const error = mk('p', '', 'gf-error'); error.setAttribute('role', 'alert');
    const buttons = mk('div', undefined, 'gf-buttons');
    const submit = mk('button', goal ? 'Save changes' : 'Make the goal', 'primary small'); submit.type = 'submit';
    buttons.append(submit, button('Cancel', closeForm));
    form.append(r1, defn, r2, hint, r3, gamesBox, sizesBox, stakesBox, sourcesBox, r4, labelled('Notes', notes), error, buttons);

    const rows = { high: high.parentElement, min: minSample.parentElement, due: due.parentElement, week: weekStart.parentElement, drill: drillType.parentElement,
      concept: conceptKind.parentElement };
    function sync() {
      const m = metricOf(metricSel.value) || S.cat.metrics[0];
      const has = f => m.filters.includes(f);
      const rate = m.kind === 'rate';
      defn.textContent = m.definition;
      rows.high.hidden = !(rate && direction.value === 'at_least');
      rows.min.hidden = !rate;
      rows.due.hidden = period.value !== 'by_date';
      rows.week.hidden = period.value !== 'week';
      rows.drill.hidden = !m.needs.includes('drill_type');
      rows.concept.hidden = !m.needs.includes('concept_kind');
      newLabel.hidden = m.key !== 'games';
      studyLabel.hidden = !has('include_study');
      gamesBox.hidden = !has('games'); sizesBox.hidden = !has('table_sizes'); stakesBox.hidden = !has('stakes'); sourcesBox.hidden = !has('sources');
      dateFrom.parentElement.hidden = !has('date_from'); dateTo.parentElement.hidden = !has('date_to');
      hint.textContent = (m.kind === 'result' ? 'Results are luck-heavy over small samples: the goal shows a warning until it rests on 1,000 hands. ' : '')
        + (rate ? 'A range (at least X and at most Y) needs the upper limit. A minimum sample keeps the goal from being met on a handful of answers. ' : '')
        + (period.value === 'total' || period.value === 'by_date' ? 'Counts from the day you make the goal, or from the From date. ' : '')
        + (m.key === 'missed_deck' ? 'Measured at the end of each period. ' : '');
    }
    metricSel.onchange = () => {
      const m = metricOf(metricSel.value);
      direction.value = m.direction;
      sync();
    };
    direction.onchange = sync; period.onchange = sync;
    sync();

    form.onsubmit = async ev => {
      ev.preventDefault();
      error.textContent = '';
      const m = metricOf(metricSel.value);
      const body = { title: title.value.trim() || undefined, direction: direction.value, target: target.value === '' ? null : Number(target.value), notes: notes.value };
      if (!goal) { body.metric = m.key; body.period = period.value; }
      if (period.value === 'by_date') body.due = due.value;
      if (!rows.high.hidden) body.target_high = high.value === '' ? '' : Number(high.value);
      if (!rows.min.hidden) body.min_sample = minSample.value === '' ? 0 : Number(minSample.value);
      if (!rows.week.hidden) body.week_start = weekStart.value;
      if (!rows.drill.hidden) body.drill_type = drillType.value;
      if (!rows.concept.hidden) body.concept_kind = conceptKind.value;
      if (m.key === 'games') body.new_only = newOnly.checked;
      const f = {};
      for (const key of ['games', 'table_sizes', 'stakes', 'sources']) {
        if (!{ games: !gamesBox.hidden, table_sizes: !sizesBox.hidden, stakes: !stakesBox.hidden, sources: !sourcesBox.hidden }[key]) continue;
        const chosen = F.fields[key].filter(([, i]) => i.checked).map(([v]) => v);
        if (chosen.length) f[key] = chosen;
      }
      if (!studyLabel.hidden && study.checked) f.include_study = true;
      if (!dateFrom.parentElement.hidden && dateFrom.value) f.date_from = dateFrom.value;
      if (!dateTo.parentElement.hidden && dateTo.value) f.date_to = dateTo.value;
      body.filters = f;
      try {
        if (goal) await api('goals/update', Object.assign({ id: goal.id }, body));
        else await api('goals/create', withTz(body));
        closeForm();
        say(goal ? 'Saved.' : 'Goal made. It counts from the start of the current period.');
        await refresh();
      } catch (e) { error.textContent = e.message; }
    };
    form.scrollIntoView({ block: 'nearest', behavior: 'auto' });
    metricSel.focus({ preventScroll: true });
  }
  function closeForm() { const f = $('goals-form'); f.hidden = true; f.replaceChildren(); F.editing = null; $('goals-new').setAttribute('aria-expanded', 'false'); }
  $('goals-new').onclick = () => { if ($('goals-form').hidden || F.editing) openForm(); else closeForm(); };

  // ---------------------------------------------------------------- the weekly review
  function suggestionCard(s) {
    const box = mk('div', undefined, 'gr-sug');
    box.append(mk('strong', s.title), mk('p', s.reason), mk('p', `Rule: ${s.rule}`, 'rule'));
    box.append(button('Add this goal', async () => {
      try { await api('goals/create', withTz(s.goal)); say(`Added "${s.title}".`); await refresh(); } catch (e) { say(e.message, true); }
    }, 'secondary small', `Add the goal ${s.title}`));
    return box;
  }
  function list(items, text) {
    const ul = mk('ul');
    for (const i of items) ul.append(mk('li', text(i)));
    return ul;
  }
  async function loadReview() {
    const body = $('goals-review-body');
    try {
      const out = await api('goals/review', withTz({}));
      S.review = out;
      body.replaceChildren();
      body.append(mk('p', `Last finished week: ${out.week.start} to ${out.week.end}. Goals are checked by their own periods; figures are measured from your hands, not estimated.`, 'goal-fine'));
      const cols = mk('div', undefined, 'gr-cols');
      const met = mk('div', undefined, 'gr-box'); met.append(mk('h4', `Goals met (${out.met.length})`));
      met.append(out.met.length ? list(out.met, r => `${r.title}: ${r.met} of ${r.periods} period${r.periods === 1 ? '' : 's'}`) : mk('p', 'None this week.', 'goal-fine'));
      const missed = mk('div', undefined, 'gr-box'); missed.append(mk('h4', `Goals missed (${out.missed.length})`));
      missed.append(out.missed.length ? list(out.missed, r => `${r.title}: ${r.met} of ${r.periods} met`) : mk('p', 'None this week.', 'goal-fine'));
      const movers = mk('div', undefined, 'gr-box'); movers.append(mk('h4', 'Biggest movers'));
      movers.append(out.movers.length ? list(out.movers, m => `${m.title}: ${num(m.was)} to ${num(m.now)}${unitText(m.unit, 2)}, ${m.toward_target ? 'toward' : 'away from'} the target`) : mk('p', 'Not enough closed periods yet.', 'goal-fine'));
      cols.append(met, missed, movers);
      body.append(cols);
      body.append(mk('h4', 'Suggested goals'));
      body.append(mk('p', 'Each suggestion comes from a written rule applied to your own data, and says which rule.', 'goal-fine'));
      if (out.suggestions.length) { const wrap = mk('div', undefined, 'gr-cols'); for (const s of out.suggestions) wrap.append(suggestionCard(s)); body.append(wrap); }
      else body.append(mk('p', 'No rule fires on your data right now.', 'goal-fine'));
    } catch (e) {
      body.replaceChildren(mk('p', e.message, 'goal-fine'));
    }
  }

  // ---------------------------------------------------------------- start
  let initing = null;
  const init = () => (initing = initing || boot());
  async function boot() {
    try {
      S.cat = await api('goals/catalog', withTz({}));
    } catch (e) {
      S.failed = true;
      return;
    }
    const ws = $('goals-week-start');
    for (const w of S.cat.settings.week_starts) { const o = mk('option', w[0].toUpperCase() + w.slice(1)); o.value = w; ws.append(o); }
    ws.value = S.cat.settings.week_start;
    ws.onchange = async () => {
      try { await api('goals/settings', { week_start: ws.value }); say('New goals will start their weeks on ' + ws.value[0].toUpperCase() + ws.value.slice(1) + '. Goals already made keep theirs; edit a goal to change it.'); }
      catch (e) { say(e.message, true); }
    };
    $('goals-archived').onchange = () => { S.archived = $('goals-archived').checked; refresh({ review: false }); };
    S.ready = true;
  }
  const tabNow = () => location.hash.slice(1).split('/')[0];
  let lastTab = tabNow();
  window.addEventListener('hashchange', () => {
    const tab = tabNow();
    if (lastTab === 'play' && tab !== 'play') recap();
    if (tab === 'goals' || tab === 'research') { init().then(() => { if (S.ready && !(S.last && Date.now() - S.last < 20000 && tab !== 'goals')) refresh({ review: tab === 'goals' || !S.review }); }); }
    if (tab === 'goals') {
      const t = $('goals-title'); if (t && !$('goals').hidden) t.focus({ preventScroll: false }); $('goals').scrollIntoView({ block: 'start' });
      // Site sweep: the page above Goals (the plan, the cards) is still filling in at this moment, so the first scroll stopped short and the header's Goals link seemed to do nothing. Scroll again once it has settled.
      for (const wait of [400, 1200]) setTimeout(() => { if (location.hash === '#goals' && !$('goals').hidden) $('goals').scrollIntoView({ block: 'start' }); }, wait);
    }
    if (tab === 'play' && !(S.lastSummary && Date.now() - S.lastSummary < 20000)) loadSummary().then(todayLine);
    lastTab = tab;
  });

  window.GoalsUI = {
    refresh: () => (S.ready ? refresh({ review: false }) : null),
    started: key => sessionStarted(key || 'session'),
    recap,
    finished() { loadSummary(); },
    reviewed(ref) {                                          // a played hand's viewer was stepped to the end
      if (!ref || S.seen.has(ref.session + '/' + ref.id)) return;
      S.seen.add(ref.session + '/' + ref.id);
      api('goals/event', { kind: 'viewed-to-end', session: ref.session, id: ref.id }).then(() => loadSummary(), () => {});
    },
  };
  const onLearn = () => (document.body.dataset.tab || 'research') === 'research';
  if (onLearn()) init().then(() => { if (S.ready) refresh({ review: true }); if (tabNow() === 'goals') for (const wait of [0, 400, 1200]) setTimeout(() => { if (location.hash === '#goals' && !$('goals').hidden) $('goals').scrollIntoView({ block: 'start' }); }, wait); });
  else loadSummary().then(out => { if (tabNow() === 'play') todayLine(out); });
})();
