'use strict';
/* Win rate, part two (docs/WINRATE2_SPEC.md): the Preflop range and Hand strength tabs, the "Hand value" label on the rows of the hands list, and Cancel / Resume for the page's two jobs.
   It lives in its own file and attaches to the Win rate page (static/winrate.js) through one marked hook at the end of that file, which hands over what this file needs (the filters,
   addFilter, openHand, runJob) and calls after(), hands() when the page has loaded its figures and its hand list. Nothing here judges play: every number is a count or a sum from the
   person's own hand records, and the definitions are on the page. Every word is put in the page with textContent; colours are set as style properties (the page's CSP has no inline style). */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const api = (path, body) => window.api(path, body);
  const CLASS = /^[AKQJT98765432]{2}[so]?$/;
  const MODES = [
    { id: 'count', label: 'How often dealt', scale: 'seq' },
    { id: 'vpip', label: 'VPIP %', scale: 'pct', part: c => [c.vpip, c.decided] },
    { id: 'open', label: 'Open-raise % (when folded to)', scale: 'pct', part: c => [c.open_raise, c.open_chance] },
    { id: 'call', label: 'Call %', scale: 'pct', part: c => [c.calls, c.decided] },
    { id: 'three', label: '3-bet % (when facing a raise)', scale: 'pct', part: c => [c.three_bet, c.three_bet_chance] },
    { id: 'fold', label: 'Fold %', scale: 'pct', part: c => [c.folds, c.decided] },
    { id: 'bb', label: 'bb won per hand dealt', scale: 'div' },
  ];
  const STREETS = [['flop', 'Flop'], ['turn', 'Turn'], ['river', 'River'], ['showdown', 'Showdown']];
  const S = { core: null, built: false, tab: 'range', mode: 'count', position: '', picked: '', range: null, strength: null, street: 'flop', ticket: 0, grid: null, gridBox: null, lastPaused: null, family: '' };
  const num = n => Number(n).toLocaleString('en-US');
  const pc = v => (v === null || v === undefined ? '–' : `${v.toFixed(1)}%`);
  const signed = (v, d) => {
    if (v === null || v === undefined) return '–';
    const x = Math.round(Math.abs(v) * 10 ** d) / 10 ** d;
    return (v > 0 && x > 0 ? '+' : v < 0 && x > 0 ? '−' : '') + x.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  };
  const ratio = (a, b) => (b ? (a * 100) / b : null);
  const filtersNow = () => { const f = Object.assign({}, S.core ? S.core.filters() : {}); delete f.hand_class; delete f.group; return f; };    // the hand-class filter narrows the list, never the grid

  // ---------------------------------------------------------------- the section, built once
  function tabBar(bar, items, current, pick, label) {
    bar.replaceChildren();
    bar.setAttribute('role', 'tablist');
    bar.setAttribute('aria-label', label);
    for (const [id, text] of items) {
      const b = make('button', text, 'wr-tab');
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(id === current));
      b.tabIndex = id === current ? 0 : -1;
      b.onclick = () => pick(id);
      b.onkeydown = e => {
        const i = items.findIndex(t => t[0] === current);
        const j = e.key === 'ArrowRight' ? (i + 1) % items.length : e.key === 'ArrowLeft' ? (i + items.length - 1) % items.length : -1;
        if (j < 0) return;
        e.preventDefault();
        pick(items[j][0]);
        const next = bar.querySelectorAll('[role="tab"]')[j];
        if (next) next.focus();
      };
      bar.append(b);
    }
  }
  function build() {
    if (S.built) return;
    const anchor = $('wr-tabs') && $('wr-tabs').parentNode;
    if (!anchor || !anchor.parentNode) return;
    S.built = true;
    const sec = make('div', undefined, 'lr-sec wr2');
    sec.id = 'wr2-sec';
    sec.append(make('h3', 'Pre-flop range and hand strength'));
    S.tabs = make('div', undefined, 'wr-tabs wr2-main');
    S.panel = make('div', undefined, 'wr2-panel');
    S.panel.setAttribute('role', 'tabpanel');
    sec.append(S.tabs, S.panel);
    anchor.parentNode.insertBefore(sec, anchor.nextSibling);
    S.jobs = make('div', undefined, 'wr2-jobs');
    S.jobs.id = 'wr2-jobs';
    const setup = $('wr-setup');
    if (setup && setup.parentNode) setup.parentNode.insertBefore(S.jobs, setup.nextSibling);
    drawTabs();
    setInterval(watchJob, 600);
  }
  function drawTabs() {
    tabBar(S.tabs, [['range', 'Preflop range'], ['strength', 'Hand strength']], S.tab, id => {
      S.tab = id; S.ticket += 1; S.panel.replaceChildren(make('p', 'Working out the figures…', 'fine')); drawTabs(); refresh();
      const on = S.tabs.querySelector('[aria-selected="true"]'); if (on) on.focus();
    }, 'Pre-flop range or hand strength');
  }

  // ---------------------------------------------------------------- Hold'em or Omaha (the two are never added together: their groups mean different things)
  function familyBar(p, d, redraw) {
    if (!d.families || d.families.length < 2) return;
    const bar = make('div', undefined, 'wr2-fam-tabs');
    tabBar(bar, d.families.map(f => [f.id, `${f.label} (${num(f.hands)})`]), d.family, id => { S.family = id; S.focusFam = true; redraw(); }, 'Hold\'em or Omaha hands');
    p.append(bar);
    if (S.focusFam) { S.focusFam = false; const on = bar.querySelector('[aria-selected="true"]'); if (on) on.focus(); }
  }
  function openGroup(token) {
    S.core.addFilter('group', token);
    const go = $('wr-open-hands');
    if (go) { go.click(); go.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }); }
  }
  const part = (a, b) => (b ? `${pc(ratio(a, b))} (${num(a)} of ${num(b)})` : '–');
  function groupCells(c, min) {
    if (c.count_only) return [num(c.n), `under ${min} hands: the count only`, '', '', '', '', '', '', ''];
    return [num(c.n), part(c.vpip, c.decided), part(c.open_raise, c.open_chance), part(c.calls, c.decided), part(c.three_bet, c.three_bet_chance), part(c.folds, c.decided),
      signed(c.bb_per_hand, 2), signed(c.bb100, 1), c.small_sample ? 'small sample' : ''];
  }
  const GROUP_HEAD = ['Group', 'Dealt', 'VPIP', 'Open-raise (first in)', 'Call', '3-bet (facing one raise)', 'Fold', 'bb per hand', 'bb per 100', 'Sample'];
  function drawGroups(p, r) {
    const filters = S.core.filters();
    const bar = make('div', undefined, 'wr2-pos-tabs');
    const items = [['', filters.position ? `Filter: ${filters.position}` : 'All']].concat(r.positions.map(x => [x.position, `${x.position} (${num(x.hands)})`]));
    if (S.position && !items.some(i => i[0] === S.position)) S.position = '';
    tabBar(bar, items, S.position, id => { S.position = id; S.focusPos = true; fetchRange(); }, 'Show the groups for one position');
    p.append(bar);
    if (S.focusPos) { S.focusPos = false; const on = bar.querySelector('[aria-selected="true"]'); if (on) on.focus(); }
    if (!r.total || !r.total.n) p.append(make('p', 'No Omaha hands match these filters yet.', 'fine'));
    p.append(make('p', 'A 13 by 13 grid has one cell per two-card hand, so for four, five or six cards this is a table by starting-hand group. A hand can be in several groups (AA with KK is in AA, KK and double-paired), so the rows are not shares of one whole.', 'fine'));
    const scroll = make('div', undefined, 'wr-scroll');
    scroll.tabIndex = 0;
    scroll.setAttribute('role', 'region');
    scroll.setAttribute('aria-label', 'Starting-hand groups, scrolls sideways');
    const t = make('table', undefined, 'wr-table wr2-groups');
    t.append(make('caption', `Starting-hand groups, ${num(r.total ? r.total.n : 0)} hands`));
    const head = make('tr');
    for (const h of GROUP_HEAD.concat(['Hands'])) { const th = make('th', h); th.scope = 'col'; head.append(th); }
    const thead = make('thead'); thead.append(head);
    const body = make('tbody');
    let section = null;
    for (const g of r.groups) {
      if (g.section !== section) {
        section = g.section;
        const sr = make('tr', undefined, 'wr2-sec');
        const th = make('th', section); th.colSpan = GROUP_HEAD.length + 1; th.scope = 'colgroup';
        sr.append(th); body.append(sr);
      }
      const tr = make('tr', undefined, g.count_only ? 'wr-thin' : g.small_sample ? 'wr-thin' : '');
      const th = make('th', g.label); th.scope = 'row'; th.title = g.definition;
      tr.append(th);
      for (const c of groupCells(g, r.min_cell)) tr.append(make('td', c));
      const td = make('td');
      if (g.n) {
        const b = make('button', 'Open', 'linkbtn wr-pick');
        b.type = 'button';
        b.setAttribute('aria-label', `Open the hands in the group ${g.label}`);
        b.onclick = () => openGroup(g.token);
        td.append(b);
      }
      tr.append(td);
      body.append(tr);
    }
    t.append(thead, body);
    scroll.append(t);
    p.append(scroll, make('p', 'Scroll sideways to see every column. A group under 5 hands shows its count only; under 200 hands it is a small sample.', 'fine wr-hint'));
    // the cross of pair group and suitedness
    const m = r.matrix;
    const ms = make('div', undefined, 'wr-scroll');
    ms.tabIndex = 0;
    ms.setAttribute('role', 'region');
    ms.setAttribute('aria-label', 'Pair group by suitedness, scrolls sideways');
    const mt = make('table', undefined, 'wr-table wr2-matrix');
    mt.append(make('caption', 'Pair group by suitedness (every hand is in one cell: dealt, and bb per 100)'));
    const mh = make('tr');
    const corner = make('th', 'Pair group'); corner.scope = 'col'; mh.append(corner);
    for (const c of m.cols) { const th = make('th', c.label); th.scope = 'col'; mh.append(th); }
    const mhead = make('thead'); mhead.append(mh);
    const mbody = make('tbody');
    for (const row of m.rows) {
      const tr = make('tr');
      const th = make('th', row.label); th.scope = 'row'; tr.append(th);
      for (const c of m.cols) {
        const cell = m.cells[`${row.token}|${c.token}`];
        const td = make('td', undefined, cell.count_only ? 'wr-thin' : '');
        const text = cell.n ? (cell.count_only ? `${num(cell.n)} hand${cell.n === 1 ? '' : 's'}` : `${num(cell.n)} hand${cell.n === 1 ? '' : 's'}, ${signed(cell.bb100, 1)} bb/100${cell.small_sample ? ' (small sample)' : ''}`) : '–';
        if (cell.n) {
          const b = make('button', text, 'linkbtn wr-pick');
          b.type = 'button';
          b.setAttribute('aria-label', `Open the hands: ${row.label}, ${c.label}`);
          b.onclick = () => openGroup(`${row.token}+${c.token}`);
          td.append(b);
        } else td.textContent = text;
        tr.append(td);
      }
      mbody.append(tr);
    }
    mt.append(mhead, mbody);
    ms.append(mt);
    p.append(ms);
    if (r.other_games) p.append(make('p', `${num(r.other_games)} hands of other games are not in this table.`, 'fine'));
    for (const n of r.notes) p.append(make('p', n, 'fine'));
    const det = make('details', undefined, 'wr-defs');
    det.append(make('summary', 'Definitions'));
    const dl = make('dl');
    for (const x of r.definitions) dl.append(make('dt', x.term), make('dd', x.text));
    det.append(dl);
    p.append(det);
  }

  // ---------------------------------------------------------------- the pre-flop range grid
  const MODE = () => MODES.find(m => m.id === S.mode);
  function cellValue(mode, c) {
    if (mode.id === 'count') return c.n;
    if (mode.id === 'bb') return c.bb_per_hand;
    const [a, b] = mode.part(c);
    return ratio(a, b);
  }
  function cellText(mode, name, c) {
    if (!c) return `${name}: not dealt in these hands`;
    if (c.count_only) return `${name}: dealt ${num(c.n)} (under ${S.range.min_cell} hands: the count only)`;
    if (mode.id === 'count') return `${name}: dealt ${num(c.n)}`;
    if (mode.id === 'bb') return `${name}: ${signed(c.bb_per_hand, 2)} bb per hand dealt over ${num(c.n)} hands`;
    const [a, b] = mode.part(c);
    return b ? `${name}: ${mode.label.replace(/ \(.*\)/, '')} ${pc(ratio(a, b))} (${num(a)} of ${num(b)})` : `${name}: ${mode.label.replace(/ \(.*\)/, '')} none (no chances in ${num(c.n)} hands)`;
  }
  function paintCell(name, value, cell) {
    const r = S.range;
    const c = r && r.classes[name];
    const mode = MODE();
    cell.style.background = '';
    cell.classList.remove('wr2-thin', 'wr2-none', 'wr2-pos', 'wr2-neg');
    let v = cell.querySelector('.wr2-v');
    if (!v) { v = make('span', undefined, 'wr2-v'); cell.append(v); }
    v.textContent = '';
    if (!c) { cell.classList.add('wr2-none'); return; }
    if (c.count_only) { cell.classList.add('wr2-thin'); v.textContent = num(c.n); return; }
    const x = cellValue(mode, c);
    if (x === null || x === undefined) { v.textContent = '–'; return; }
    if (mode.id === 'count') {
      v.textContent = num(c.n);
      cell.style.background = `color-mix(in srgb, var(--accent) ${Math.round(S.scale.max ? (c.n / S.scale.max) * 50 : 0)}%, var(--panel2))`;
    } else if (mode.id === 'bb') {
      v.textContent = signed(x, 1);
      const t = S.scale.max ? Math.min(1, Math.abs(x) / S.scale.max) : 0;
      cell.style.background = `color-mix(in srgb, var(${x >= 0 ? '--accent' : '--gold'}) ${Math.round(t * 50)}%, var(--panel2))`;
      cell.classList.add(x >= 0 ? 'wr2-pos' : 'wr2-neg');
    } else {
      v.textContent = String(Math.round(x));
      cell.style.background = `color-mix(in srgb, var(--accent) ${Math.round((x / 100) * 50)}%, var(--panel2))`;
    }
  }
  function rescale() {
    const mode = MODE();
    let max = 0;
    for (const c of Object.values(S.range.classes)) {
      if (c.count_only) continue;
      const x = cellValue(mode, c);
      if (x !== null && x !== undefined) max = Math.max(max, Math.abs(x));
    }
    S.scale = { max };
  }
  function legend() {
    const mode = MODE();
    const box = make('div', undefined, 'wr2-legend');
    const bar = make('span', undefined, `wr2-legend-bar wr2-bar-${mode.scale === 'div' ? 'div' : 'seq'}`);
    bar.setAttribute('aria-hidden', 'true');
    const m = S.scale.max;
    const [lo, hi] = mode.id === 'count' ? ['0', `${num(m)} hands`] : mode.id === 'bb' ? [`${signed(-m, 1)} bb`, `${signed(m, 1)} bb`] : ['0%', '100%'];
    box.append(make('span', lo), bar, make('span', hi));
    const words = mode.id === 'bb' ? 'Blue: a gain per hand dealt. Gold: a loss per hand dealt. The middle of the bar is 0. The number is in every cell.' : 'The number in each cell is the figure itself; the shade only follows it.';
    box.append(make('span', `${words} Greyed cells have under ${S.range.min_cell} hands and show the count only.`, 'fine wr2-legend-note'));
    return box;
  }
  function detail(name) {
    const r = S.range, c = r.classes[name];
    const box = make('div', undefined, 'wr2-read');
    box.setAttribute('role', 'status');
    box.setAttribute('aria-live', 'polite');
    if (!name) { box.append(make('p', 'Tap or click a hand to see its counts.', 'fine')); return box; }
    box.append(make('h4', name));
    if (!c) { box.append(make('p', 'Not dealt in these hands.', 'fine')); return box; }
    const dl = make('dl', undefined, 'wr2-dl');
    const row = (k, v) => dl.append(make('dt', k), make('dd', v));
    const part = (a, b) => (b ? `${num(a)} of ${num(b)} (${pc(ratio(a, b))})` : 'no chances');
    row('Dealt', num(c.n));
    if (c.count_only) row('Others', `under ${r.min_cell} hands: the count only`);
    else {
      row('VPIP', part(c.vpip, c.decided));
      row('Open-raise (first in)', part(c.open_raise, c.open_chance));
      row('Call', part(c.calls, c.decided));
      row('3-bet (facing one raise)', part(c.three_bet, c.three_bet_chance));
      row('Fold', part(c.folds, c.decided));
      row('Net', `${signed(c.bb, 1)} bb (${signed(c.chips, 0)} chips)`);
      row('bb per 100 hands', `${signed(c.bb100, 1)}${c.small_sample ? ' (a small sample: under 200 hands)' : ''}`);
    }
    box.append(dl);
    const open = make('button', 'Open these hands', 'secondary small');
    open.type = 'button';
    open.onclick = () => {
      S.core.addFilter('hand_class', name);
      const go = $('wr-open-hands');
      if (go) { go.click(); go.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }); }
    };
    box.append(open);
    return box;
  }
  function drawRange() {
    const p = S.panel;
    p.replaceChildren();
    const r = S.range;
    if (!r) { p.append(make('p', 'Working out the grid…', 'fine')); return; }
    if (!r.available) { p.append(make('p', r.reason, 'wr2-na')); return; }
    familyBar(p, r, fetchRange);
    if (r.kind === 'groups') { drawGroups(p, r); return; }
    const filters = S.core.filters();
    const bar = make('div', undefined, 'wr2-pos-tabs');
    const items = [['', filters.position ? `Filter: ${filters.position}` : 'All']].concat(r.positions.map(x => [x.position, `${x.position} (${num(x.hands)})`]));
    if (S.position && !items.some(i => i[0] === S.position)) S.position = '';
    tabBar(bar, items, S.position, id => { S.position = id; S.focusPos = true; fetchRange(); }, 'Show the grid for one position');
    p.append(bar);
    if (S.focusPos) { S.focusPos = false; const on = bar.querySelector('[aria-selected="true"]'); if (on) on.focus(); }
    const modes = make('div', undefined, 'wr2-modes');
    const label = make('label', 'Show ');
    const sel = make('select');
    sel.id = 'wr2-mode';
    for (const m of MODES) { const o = make('option', m.label); o.value = m.id; sel.append(o); }
    sel.value = S.mode;
    sel.onchange = () => { S.mode = sel.value; redrawGrid(); };
    label.append(sel);
    modes.append(label);
    p.append(modes);
    if (!r.total || !r.total.n) { p.append(make('p', 'No Hold\'em hands match these filters yet.', 'fine')); }
    S.gridBox = make('div', undefined, 'wr2-grid');
    p.append(S.gridBox);
    S.legendBox = make('div');
    S.readBox = make('div');
    p.append(S.legendBox, S.readBox);
    rescale();
    S.grid = new HandGrid(S.gridBox, { mode: 'view', label: name => cellText(MODE(), name, S.range.classes[name]), paintCell,
      onPick: name => { S.picked = name; S.readBox.replaceChildren(detail(name)); S.grid.select(name); S.readBox.scrollIntoView({ block: 'nearest' }); } });
    redrawGrid();
    if (r.other_games) p.append(make('p', `${num(r.other_games)} hands of other games are not in this grid.`, 'fine'));
    for (const n of r.notes) p.append(make('p', n, 'fine'));
    const det = make('details', undefined, 'wr-defs');
    det.append(make('summary', 'Definitions'));
    const dl = make('dl');
    for (const x of r.definitions) dl.append(make('dt', x.term), make('dd', x.text));
    det.append(dl);
    p.append(det);
  }
  function redrawGrid() {
    if (!S.grid || !S.range) return;
    rescale();
    S.grid.setValues({});
    S.legendBox.replaceChildren(legend());
    S.readBox.replaceChildren(detail(S.picked));
    if (S.picked) S.grid.select(S.picked);
  }
  async function fetchRange() {
    const ticket = ++S.ticket;
    const body = filtersNow();
    if (S.position) body.position = S.position;
    if (S.family) body.family = S.family;
    try {
      const out = await api('winrate/range', body);
      if (ticket !== S.ticket) return;
      S.range = out;
      drawRange();
    } catch (e) { if (ticket === S.ticket) { S.panel.replaceChildren(make('p', e.message, 'fine')); } }
  }

  // ---------------------------------------------------------------- the hand strength table
  function drawStrength() {
    const p = S.panel;
    p.replaceChildren();
    const d = S.strength;
    if (!d) { p.append(make('p', 'Working out the table…', 'fine')); return; }
    if (!d.available) { p.append(make('p', d.reason, 'wr2-na')); return; }
    familyBar(p, d, fetchStrength);
    const bar = make('div', undefined, 'wr2-street-tabs');
    tabBar(bar, STREETS.map(([id, t]) => [id, `${t} (${num(d.streets[id].hands)})`]), S.street, id => { S.street = id; S.focusStreet = true; drawStrength(); }, 'Street');
    p.append(bar);
    if (S.focusStreet) { S.focusStreet = false; const on = bar.querySelector('[aria-selected="true"]'); if (on) on.focus(); }
    const street = d.streets[S.street];
    const scroll = make('div', undefined, 'wr-scroll');
    scroll.tabIndex = 0;
    scroll.setAttribute('role', 'region');
    scroll.setAttribute('aria-label', 'Hand strength table, scrolls sideways');
    const t = make('table', undefined, 'wr-table');
    t.append(make('caption', S.street === 'showdown' ? 'Strength at a showdown you went to' : `Strength on the ${S.street}, for the hands that saw it`));
    const head = make('tr');
    for (const h of ['Hand', 'Hands', 'Continued', 'Went to SD', 'Won at SD', 'Net (bb)', 'bb per 100', 'Sample'].concat(d.has_low ? ['Qualifying low made'] : [])) { const th = make('th', h); th.scope = 'col'; head.append(th); }
    const thead = make('thead'); thead.append(head);
    const body = make('tbody');
    const share = s => (s && s.of ? `${pc(s.pct)} (${num(s.count)} of ${num(s.of)})` : '–');
    for (const r of street.rows) {
      const tr = make('tr', undefined, r.small_sample ? 'wr-thin' : '');
      const th = make('th', r.label); th.scope = 'row';
      tr.append(th);
      for (const c of [num(r.hands), r.continued === null ? '–' : share(r.continued), share(r.went_sd), share(r.won_sd), signed(r.bb, 1), r.no_rate ? 'under 50 hands' : signed(r.bb100, 1),
        r.small_sample ? 'small sample' : ''].concat(d.has_low ? [r.low ? share(r.low) : '–'] : [])) tr.append(make('td', c));
      body.append(tr);
    }
    if (!street.rows.length) { const tr = make('tr'); const td = make('td', 'No hands reached this street in these filters.'); td.colSpan = d.has_low ? 9 : 8; tr.append(td); body.append(tr); }
    t.append(thead, body);
    scroll.append(t);
    p.append(scroll, make('p', 'Scroll sideways to see every column. A row under 200 hands is a small sample; under 50 hands no bb per 100 is shown.', 'fine wr-hint'));
    if (d.other_games) p.append(make('p', `${num(d.other_games)} hands that saw a flop in other games are not in this table.`, 'fine'));
    for (const n of d.notes) p.append(make('p', n, 'fine'));
    const groups = make('details', undefined, 'wr-defs');
    groups.append(make('summary', 'The groups'));
    const ul = make('ul');
    for (const g of d.groups) ul.append(make('li', g.heading === g.label ? g.label : `${g.heading}: ${g.label}`));
    groups.append(ul);
    const det = make('details', undefined, 'wr-defs');
    det.append(make('summary', 'Definitions'));
    const dl = make('dl');
    for (const x of d.definitions) dl.append(make('dt', x.term), make('dd', x.text));
    det.append(dl);
    p.append(groups, det);
  }
  async function fetchStrength() {
    const ticket = ++S.ticket;
    try {
      const out = await api('winrate/strength', Object.assign(filtersNow(), S.family ? { family: S.family } : {}));
      if (ticket !== S.ticket) return;
      S.strength = out;
      drawStrength();
    } catch (e) { if (ticket === S.ticket) S.panel.replaceChildren(make('p', e.message, 'fine')); }
  }
  function refresh() {
    if (!S.built) return;
    if (S.tab === 'range') fetchRange(); else fetchStrength();
  }

  // ---------------------------------------------------------------- Cancel and Resume for the page's jobs
  function watchJob() {
    const core = S.core;
    if (!core || !core.isOpen()) return;
    const busy = core.busy();
    const paused = !busy && core.data() && core.data().setup && core.data().setup.paused;
    const key = busy ? 'busy' : paused ? `paused-${paused.kind}` : '';
    if (key === S.lastPaused) return;
    S.lastPaused = key;
    S.jobs.replaceChildren();
    if (busy) {
      const row = make('p', 'A job is running. ', 'fine');
      const b = make('button', 'Cancel', 'secondary small');
      b.type = 'button';
      b.onclick = async () => {
        b.disabled = true;
        try { await api('winrate/cancel', {}); core.say('Stopping after the current step. What is done is kept; start the job again to carry on.'); } catch (e) { core.say(e.message, true); }
      };
      row.append(b);
      S.jobs.append(row);
    } else if (paused) {
      const what = paused.kind === 'ev' ? 'the all-in adjustment' : 'preparing your older hands';
      const row = make('p', `You stopped ${what}. What was done is kept. `, 'fine');
      const b = make('button', 'Carry on', 'secondary small');
      b.type = 'button';
      b.onclick = () => core.runJob(paused.kind);
      row.append(b);
      S.jobs.append(row);
    }
  }

  // ---------------------------------------------------------------- the "Hand value" label on the rows of the hands list
  async function decorate(filters, offset) {
    const list = $('wr-hands');
    if (!list) return;
    try {
      const out = await api('winrate/hands', Object.assign({}, filters, { offset, limit: 50 }));
      const items = list.querySelectorAll('li');
      out.hands.forEach((h, i) => {
        if (!items[i] || items[i].querySelector('.wr2-value') || !h.value) return;
        items[i].append(make('span', `Hand value: ${h.value}`, 'wr2-value fine'));
      });
    } catch (e) { /* the list stays as it was without the label */ }
  }

  window.Winrate2 = {
    validClass: text => CLASS.test(text),
    attach(core) { S.core = core; build(); },
    after() { build(); refresh(); },
    hands(filters, offset) { return decorate(filters, offset); },
  };
})();
