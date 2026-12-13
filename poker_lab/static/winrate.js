'use strict';
/* Win rate (docs/WINRATE_SPEC.md, Part B): one page in the Hands tab, #hands/winrate, from /api/winrate/*. Counts and sums from the person's own hand records, by stack depth,
   position and table size, a four-line graph, and a list of the hands behind the figures. It never judges play. Every word is put in the page with textContent; the graph is built
   with DOM calls. The filters are kept in the URL hash (#hands/winrate?kind=cash&stack=2) and shown as chips that can be removed. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const SVG = 'http://www.w3.org/2000/svg';
  const svg = (tag, attrs) => { const e = document.createElementNS(SVG, tag); for (const k of Object.keys(attrs || {})) e.setAttribute(k, attrs[k]); return e; };
  const api = (path, body) => window.api(path, body);
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const plural = (n, one, many) => `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`;
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const SUITS = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const plain = text => (text || '').replace(/([2-9TJQKA])([shdc])/g, (m, r, s) => (r === 'T' ? '10' : r) + SUITS[s]);
  const signed = (v, digits) => {
    if (v === null || v === undefined) return '–';
    const x = Math.round(Math.abs(v) * 10 ** digits) / 10 ** digits;
    return (v > 0 && x > 0 ? '+' : v < 0 && x > 0 ? '−' : '') + x.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  };
  const pct = v => (v === null || v === undefined ? '–' : `${v.toFixed(1)}%`);
  const bbText = v => (v === null || v === undefined ? '–' : signed(v, 1));
  const LINE_STYLE = { won: 'Won', ev: 'All-in adjusted', sd: 'Won at showdown', nosd: 'Won without showdown' };
  const TABS = [['stack', 'By stack depth', 'Stack depth'], ['position', 'By position', 'Position'], ['table_size', 'By table size', 'Table size']];
  // the controls: id, filter key, and how a control's text becomes the filter's value
  const NUMBER_KEYS = ['stakes_from', 'stakes_to', 'buyin_from', 'buyin_to', 'table_size', 'stack'];
  const CONTROLS = [['wr-source', 'source'], ['wr-site', 'site'], ['wr-kind', 'kind'], ['wr-game', 'game'], ['wr-from', 'date_from'], ['wr-to', 'date_to'],
    ['wr-stakes-from', 'stakes_from'], ['wr-stakes-to', 'stakes_to'], ['wr-buyin-from', 'buyin_from'], ['wr-buyin-to', 'buyin_to'], ['wr-size', 'table_size'],
    ['wr-position', 'position'], ['wr-stack', 'stack'], ['wr-ip', 'ip'], ['wr-pf', 'pf'], ['wr-flop', 'saw_flop'], ['wr-showdown', 'showdown']];
  const S = { open: false, filters: {}, data: null, graph: null, tab: 'stack', unit: 'bb', lines: { won: true, ev: true, sd: true, nosd: true }, ticket: 0, busy: false, offset: 0, listing: false, optionsDone: false };
  const view = () => $('wr-view');

  function say(text, isError) { $('wr-status').textContent = text || ''; $('wr-status').classList.toggle('error', Boolean(isError)); }

  // ---------------------------------------------------------------- filters: controls, chips and the hash
  function hashFilters() {
    const q = location.hash.split('?')[1] || '';
    const out = {};
    for (const part of q.split('&')) {
      if (!part) continue;
      const [k, v] = part.split('=').map(decodeURIComponent);
      if (CONTROLS.some(c => c[1] === k) && v !== undefined && v !== '') out[k] = NUMBER_KEYS.includes(k) ? Number(v) : v;
    }
    return out;
  }
  function writeHash() {
    const q = Object.keys(S.filters).map(k => `${encodeURIComponent(k)}=${encodeURIComponent(S.filters[k])}`).join('&');
    const walk = /^#hands\/winrate(\/walk(?:\/(?:[1-5]|summary))?)/.exec(location.hash);
    history.replaceState(null, '', '#hands/winrate' + (walk ? walk[1] : '') + (q ? `?${q}` : ''));
  }
  function readControls() {
    const out = {};
    for (const [id, key] of CONTROLS) {
      const raw = $(id).value.trim();
      if (raw === '' || (key === 'source' && raw === 'both')) continue;
      if (NUMBER_KEYS.includes(key)) {
        const v = Number(raw);
        if (!Number.isFinite(v) || v < 0) continue;
        out[key] = Math.floor(v);
      } else out[key] = raw;
    }
    return out;
  }
  function writeControls() {
    for (const [id, key] of CONTROLS) $(id).value = S.filters[key] === undefined ? (key === 'source' ? 'both' : '') : String(S.filters[key]);
  }
  const LABELS = {
    source: v => `Hands from: ${v === 'played' ? 'played here' : 'imported'}`, site: v => `Site: ${v}`, kind: v => (v === 'cash' ? 'Cash games' : 'Tournaments'), game: v => `Game: ${gameName(v)}`,
    date_from: v => `From ${v}`, date_to: v => `To ${v}`, stakes_from: v => `Big blind at least ${v}`, stakes_to: v => `Big blind at most ${v}`,
    buyin_from: v => `Buy-in at least ${v}`, buyin_to: v => `Buy-in at most ${v}`, table_size: v => `${v} players`, position: v => `Position: ${v}`,
    stack: v => `Stack ${bucketName(v)} bb`, ip: v => (v === 'ip' ? 'In position after the flop' : 'Out of position after the flop'), pf: v => `Pre-flop: ${pfName(v)}`,
    saw_flop: v => (v === 'yes' ? 'Saw the flop' : 'Did not see the flop'), showdown: v => (v === 'went' ? 'Went to showdown' : 'Did not go to showdown'),
  };
  const gameName = id => ((S.options && S.options.games.find(g => g.game === id)) || { name: id }).name;
  const bucketName = i => (S.options && S.options.stack_buckets[i]) || String(i);
  const pfName = id => ((S.options && S.options.pf_actions.find(p => p.id === id)) || { label: id }).label;
  function drawChips() {
    const box = $('wr-chips');
    box.replaceChildren();
    const keys = Object.keys(S.filters);
    $('wr-chips-wrap').hidden = !keys.length;
    for (const key of keys) {
      const chip = make('span', undefined, 'wr-chip');
      chip.append(make('span', (LABELS[key] || (v => `${key}: ${v}`))(S.filters[key])));
      const x = make('button', '×', 'wr-chip-x');
      x.type = 'button';
      x.setAttribute('aria-label', `Remove the filter ${chip.firstChild.textContent}`);
      x.onclick = () => { delete S.filters[key]; changed(); };
      chip.append(x);
      box.append(chip);
    }
  }
  function changed() {
    writeControls();
    drawChips();
    writeHash();
    S.offset = 0;
    $('wr-hands-box').hidden = true;
    load();
  }
  function addFilter(key, value) { S.filters[key] = value; changed(); }
  for (const [id] of CONTROLS) $(id).onchange = () => { S.filters = readControls(); changed(); };
  $('wr-clear').onclick = () => { S.filters = {}; changed(); };

  function fillOptions(options) {
    const fill = (id, items, first) => {
      const sel = $(id);
      const keep = sel.value;
      sel.replaceChildren();
      const f = make('option', first); f.value = ''; sel.append(f);
      for (const [value, text] of items) { const o = make('option', text); o.value = String(value); sel.append(o); }
      sel.value = keep;
    };
    S.options = options;
    fill('wr-site', options.sites.map(s => [s, s]), 'Any site');
    fill('wr-game', options.games.map(g => [g.game, g.name]), 'All games');
    fill('wr-size', options.table_sizes.map(n => [n, `${n} players`]), 'Any size');
    fill('wr-position', options.positions.map(p => [p, p]), 'Any position');
    fill('wr-stack', options.stack_buckets.map((b, i) => [i, `${b} bb`]), 'Any depth');
    fill('wr-pf', options.pf_actions.map(p => [p.id, p.label]), 'Any action');
    writeControls();
  }

  // ---------------------------------------------------------------- headline figures
  function figure(label, value, note) {
    const d = make('div', undefined, 'wr-fig');
    d.append(make('dt', label), make('dd', value));
    if (note) d.lastChild.append(make('span', note, 'fine wr-note'));
    return d;
  }
  const share = s => (s.of ? `${pct(s.pct)} (${s.count.toLocaleString('en-US')} of ${s.of.toLocaleString('en-US')})` : '–');
  function drawHeadline(h) {
    const box = $('wr-headline');
    box.replaceChildren();
    const dl = make('dl', undefined, 'wr-figs');
    dl.append(figure('Hands', h.hands.toLocaleString('en-US'), h.small_sample && h.hands ? `a small sample (under 200 hands)` : ''));
    dl.append(figure('Won (bb)', bbText(h.won_bb)), figure('Won (chips)', signed(h.won_chips, 0), h.mixed_units ? 'cents and chips mixed' : ''));
    dl.append(figure('bb per 100 hands', h.no_rate ? 'not shown under 50 hands' : bbText(h.bb100)));
    dl.append(figure('All-in adjusted bb per 100', h.no_rate ? 'not shown under 50 hands' : bbText(h.adj_bb100),
      `${h.adjusted.adjusted.toLocaleString('en-US')} adjusted, ${h.adjusted.pending.toLocaleString('en-US')} waiting, ${h.adjusted.not_adjusted.toLocaleString('en-US')} not adjusted`));
    dl.append(figure('Won at showdown (bb)', bbText(h.won_at_showdown_bb)), figure('Won without showdown (bb)', bbText(h.won_without_showdown_bb)));
    dl.append(figure('VPIP', share(h.vpip)), figure('PFR', share(h.pfr)), figure('3-bet', share(h.three_bet)));
    dl.append(figure('Saw the flop', share(h.saw_flop)), figure('Went to showdown', share(h.went_sd)), figure('Won at showdown', share(h.won_sd)));
    dl.append(figure('Standard deviation per 100 hands (bb)', h.sd_per_100_bb === null ? '–' : h.sd_per_100_bb.toLocaleString('en-US')));
    box.append(dl);
    box.append(make('p', h.range ? `${h.range.label}: ${signed(h.range.low, 1)} to ${signed(h.range.high, 1)} bb per 100 hands.` : `Range of the win rate: ${h.range_text}.`, 'fine wr-range'));
    box.append(make('p', `${plural(h.sessions, 'session', 'sessions')}${h.tournaments ? `, ${plural(h.tournaments, 'tournament', 'tournaments')}` : ''}.`, 'fine'));
  }

  // ---------------------------------------------------------------- the tables (stack depth, position, table size)
  function drawTabs() {
    const bar = $('wr-tabs');
    bar.replaceChildren();
    for (const [id, text] of TABS) {
      const b = make('button', text, 'wr-tab');
      b.type = 'button';
      b.id = `wr-tab-${id}`;
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(id === S.tab));
      b.tabIndex = id === S.tab ? 0 : -1;
      b.onclick = () => { S.tab = id; drawTabs(); drawTable(); };
      b.onkeydown = e => {
        const i = TABS.findIndex(t => t[0] === S.tab);
        const j = e.key === 'ArrowRight' ? (i + 1) % TABS.length : e.key === 'ArrowLeft' ? (i + TABS.length - 1) % TABS.length : -1;
        if (j < 0) return;
        e.preventDefault();
        S.tab = TABS[j][0];
        drawTabs();
        $(`wr-tab-${S.tab}`).focus();
        drawTable();
      };
      bar.append(b);
    }
  }
  function drawTable() {
    const box = $('wr-table');
    box.replaceChildren();
    const rows = (S.data && S.data[S.tab]) || [];
    const first = TABS.find(t => t[0] === S.tab)[2];
    const scroll = make('div', undefined, 'wr-scroll');
    scroll.tabIndex = 0;
    scroll.setAttribute('role', 'region');
    scroll.setAttribute('aria-label', `Results ${first.toLowerCase()}, scrolls sideways`);
    const t = make('table', undefined, 'wr-table');
    t.append(make('caption', `Results by ${first.toLowerCase()}${S.tab === 'stack' ? ' (big blinds at the start of the hand; a bucket includes its lower edge)' : ''}`));
    const head = make('tr');
    for (const h of [first, 'Hands', 'VPIP', 'PFR', '3-bet', 'Went to SD', 'Won (bb)', 'All-in adj. (bb)', 'bb per 100', 'All-in adj. bb per 100', 'Sample']) { const th = make('th', h); th.scope = 'col'; head.append(th); }
    const thead = make('thead'); thead.append(head);
    const body = make('tbody');
    for (const r of rows) {
      const tr = make('tr', undefined, r.small_sample ? 'wr-thin' : '');
      const th = make('th'); th.scope = 'row';
      if (r.hands) {
        const b = make('button', r.label, 'linkbtn wr-pick');
        b.type = 'button';
        b.setAttribute('aria-label', `Show only ${r.label} (adds a filter)`);
        b.onclick = () => addFilter(r.filter, r.id);
        th.append(b);
      } else th.textContent = r.label;
      tr.append(th);
      const cells = [r.hands.toLocaleString('en-US'), pct(r.vpip), pct(r.pfr), pct(r.three_bet), pct(r.went_sd), bbText(r.won_bb), bbText(r.adj_bb),
        r.no_rate ? 'under 50 hands' : bbText(r.bb100), r.no_rate ? 'under 50 hands' : bbText(r.adj_bb100), r.small_sample ? (r.hands ? 'small sample' : '') : ''];
      for (const c of cells) tr.append(make('td', c));
      body.append(tr);
    }
    t.append(thead, body);
    scroll.append(t);
    box.append(scroll, make('p', 'Scroll sideways to see every column. A row under 200 hands is a small sample; under 50 hands no bb per 100 is shown.', 'fine wr-hint'));
  }

  // ---------------------------------------------------------------- the graph
  const W = 640, H = 300, PAD = { l: 56, r: 12, t: 12, b: 28 };
  function niceTicks(lo, hi, count) {
    if (lo === hi) { lo -= 1; hi += 1; }
    const raw = (hi - lo) / count;
    const mag = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 5, 10].map(m => m * mag).find(s => s >= raw);
    const ticks = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) ticks.push(Math.round(v / step) * step);
    return ticks;
  }
  function drawGraph() {
    const box = $('wr-graph');
    box.replaceChildren();
    const g = S.graph;
    if (!g || !g.points.length) { box.append(make('p', 'There are no hands to draw yet.', 'fine')); return; }
    const pts = g.points;
    const keys = Object.keys(S.lines).filter(k => S.lines[k]);
    const val = (p, k) => p[S.unit][k];
    let lo = 0, hi = 0;
    for (const p of pts) for (const k of keys) { lo = Math.min(lo, val(p, k)); hi = Math.max(hi, val(p, k)); }
    if (!keys.length) { lo = -1; hi = 1; }
    const ticks = niceTicks(lo, hi, 5);
    lo = Math.min(lo, ticks[0]); hi = Math.max(hi, ticks[ticks.length - 1]);
    const last = pts[pts.length - 1].n;
    const x = n => PAD.l + (last === 1 ? 0.5 : (n - 1) / (last - 1)) * (W - PAD.l - PAD.r);
    const y = v => PAD.t + (1 - (v - lo) / (hi - lo || 1)) * (H - PAD.t - PAD.b);
    const wrap = make('div', undefined, 'wr-graph-box');
    wrap.tabIndex = 0;
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', 'Graph of the results over the hands, scrolls sideways on a narrow screen');
    const s = svg('svg', { viewBox: `0 0 ${W} ${H}`, width: String(W), height: String(H), class: 'wr-svg', role: 'img', preserveAspectRatio: 'xMidYMid meet' });
    s.setAttribute('aria-label', `Cumulative results over ${last.toLocaleString('en-US')} hands, in ${S.unit === 'bb' ? 'big blinds' : 'chips'}`);
    for (const t of ticks) {
      s.append(svg('line', { x1: PAD.l, x2: W - PAD.r, y1: y(t), y2: y(t), class: t === 0 ? 'wr-zero' : 'wr-grid' }));
      const label = svg('text', { x: PAD.l - 6, y: y(t) + 4, 'text-anchor': 'end', class: 'wr-axis' });
      label.textContent = t.toLocaleString('en-US');
      s.append(label);
    }
    for (const t of niceTicks(1, last, 5)) {
      const label = svg('text', { x: x(Math.max(1, t)), y: H - 8, 'text-anchor': 'middle', class: 'wr-axis' });
      label.textContent = Math.max(1, t).toLocaleString('en-US');
      s.append(label);
    }
    for (const k of keys) s.append(svg('polyline', { points: pts.map(p => `${x(p.n).toFixed(1)},${y(val(p, k)).toFixed(1)}`).join(' '), class: `wr-line wr-l-${k}`, fill: 'none' }));
    const cross = svg('line', { y1: PAD.t, y2: H - PAD.b, class: 'wr-cross', visibility: 'hidden' });
    s.append(cross);
    const readout = $('wr-graph-read');
    let index = pts.length - 1;
    const show = i => {
      index = Math.max(0, Math.min(pts.length - 1, i));
      const p = pts[index];
      cross.setAttribute('x1', x(p.n)); cross.setAttribute('x2', x(p.n)); cross.setAttribute('visibility', 'visible');
      const unit = S.unit === 'bb' ? 'bb' : 'chips';
      readout.textContent = `Hand ${p.n.toLocaleString('en-US')}: ` + Object.keys(LINE_STYLE).map(k => `${LINE_STYLE[k]} ${signed(val(p, k), S.unit === 'bb' ? 1 : 0)} ${unit}`).join('; ');
    };
    const nearest = ev => {
      const r = s.getBoundingClientRect();
      const px = ((ev.clientX - r.left) / (r.width || 1)) * W;
      const n = 1 + ((px - PAD.l) / (W - PAD.l - PAD.r)) * (last - 1);
      let a = 0, b = pts.length - 1;
      while (a < b) { const m = (a + b) >> 1; if (pts[m].n < n) a = m + 1; else b = m; }
      return a > 0 && Math.abs(pts[a - 1].n - n) < Math.abs(pts[a].n - n) ? a - 1 : a;
    };
    s.addEventListener('pointermove', ev => show(nearest(ev)));
    s.addEventListener('pointerdown', ev => show(nearest(ev)));
    wrap.addEventListener('keydown', ev => {
      const step = ev.shiftKey ? 10 : 1;
      if (ev.key === 'ArrowRight') { ev.preventDefault(); show(index + step); }
      else if (ev.key === 'ArrowLeft') { ev.preventDefault(); show(index - step); }
      else if (ev.key === 'Home') { ev.preventDefault(); show(0); }
      else if (ev.key === 'End') { ev.preventDefault(); show(pts.length - 1); }
    });
    wrap.append(s);
    box.append(wrap);
    show(pts.length - 1);
    box.append(make('p', g.step > 1 ? `Every ${g.step}th hand is drawn (at most ${g.max_points.toLocaleString('en-US')} points); the first and last hands are always there.` : 'Every hand is drawn.', 'fine'));
    box.append(make('p', 'Hand numbers count the hands in this view, in the order they were played.', 'fine'));
  }
  function drawGraphControls() {
    const box = $('wr-graph-ctl');
    box.replaceChildren();
    for (const k of Object.keys(LINE_STYLE)) {
      const label = make('label', undefined, 'wr-toggle');
      const input = make('input');
      input.type = 'checkbox'; input.checked = S.lines[k];
      input.onchange = () => { S.lines[k] = input.checked; drawGraph(); };
      const swatch = make('span', undefined, `wr-swatch wr-l-${k}`);
      swatch.setAttribute('aria-hidden', 'true');
      label.append(input, swatch, make('span', LINE_STYLE[k]));
      box.append(label);
    }
    const unit = make('label', 'Unit ', 'wr-unit');
    const sel = make('select');
    for (const [v, t] of [['bb', 'Big blinds'], ['chips', 'Chips']]) { const o = make('option', t); o.value = v; sel.append(o); }
    sel.value = S.unit;
    sel.onchange = () => { S.unit = sel.value; drawGraph(); };
    unit.append(sel);
    box.append(unit);
  }

  // ---------------------------------------------------------------- setup jobs, notes, foot
  function drawSetup(setup, adjusted) {
    const box = $('wr-setup');
    box.replaceChildren();
    if (setup.pending_facts > 0) box.append(make('p', `${plural(setup.pending_facts, 'older hand', 'older hands')} not prepared for this page yet.`, 'fine'));
    if (setup.pending_ev > 0) {
      const row = make('p', `${plural(setup.pending_ev, 'hand', 'hands')} with every player all in before the river can be adjusted with the site's equity calculator. `, 'fine');
      const b = make('button', 'Work out the all-in adjustment', 'secondary small');
      b.type = 'button';
      b.onclick = () => runJob('ev');
      row.append(b);
      box.append(row);
    }
  }
  async function runJob(what) {
    if (S.busy) return;
    S.busy = true;
    const bar = $('wr-progress');
    try {
      let job = await api('winrate/start', { what });
      while (job.state === 'running') {
        say(job.phase || 'Working…');
        bar.hidden = !job.total;
        bar.max = job.total || 1; bar.value = Math.min(job.done, job.total || 1);
        await sleep(700);
        job = await api('winrate/job', { job: job.id });
      }
      bar.hidden = true;
      if (job.state === 'error') { say(job.error, true); return; }
      say(what === 'ev' ? `All-in adjustment: ${plural(job.result.adjusted, 'hand', 'hands')} adjusted, ${job.result.not_adjusted.toLocaleString('en-US')} not adjusted.` : '');
    } catch (e) { say(e.message, true); bar.hidden = true; } finally { S.busy = false; }
    load(true);
  }
  function drawFoot(d) {
    const box = $('wr-foot');
    box.replaceChildren();
    const out = d.left_out || {};
    if (out.unbalanced || out.partial) {
      box.append(make('p', `Left out: ${plural(out.unbalanced, 'hand', 'hands')} whose chips did not add up when imported (flagged unbalanced, kept in your played hands)${out.partial ? `. ${plural(out.partial, 'hand', 'hands')} with an opponent's cards not shown are counted, from the text's own result.` : '.'}`, 'fine'));
    }
    box.append(make('p', d.notes.units, 'fine'), make('p', d.notes.sample, 'fine'), make('p', d.notes.cards_up, 'fine'));
    if (d.notes.tournament && d.notes.tournament.length) {
      const sec = make('div', undefined, 'wr-notes');
      sec.append(make('h3', 'About tournament hands'));
      const ul = make('ul');
      for (const t of d.notes.tournament) ul.append(make('li', t));
      sec.append(ul);
      box.append(sec);
    }
    const det = make('details', undefined, 'wr-defs');
    det.append(make('summary', 'Definitions'));
    const dl = make('dl');
    for (const x of d.definitions) dl.append(make('dt', x.term), make('dd', x.text));
    det.append(dl);
    box.append(det);
  }

  // ---------------------------------------------------------------- the hands behind the figures
  async function loadHands() {
    if (S.listing) return;
    S.listing = true;
    const box = $('wr-hands-box');
    box.hidden = false;
    try {
      const out = await api('winrate/hands', { ...S.filters, offset: S.offset, limit: 50 });
      const list = $('wr-hands');
      list.replaceChildren();
      for (const r of out.hands) {
        const li = make('li');
        const parts = [`Hand ${r.n}`, plain(r.cards), r.position, `${signed(r.bb, 1)} bb`, `${signed(r.chips, 0)} ${r.unit}`, r.partial ? 'opponent cards not shown' : '', when(r.time)].filter(Boolean);
        const b = make('button', parts.join(' · '), 'linkbtn wr-go');
        b.type = 'button';
        b.setAttribute('aria-label', `Open hand ${r.n} played ${when(r.time)} in the replay`);
        b.onclick = () => openHand(r);
        li.append(b);
        list.append(li);
      }
      const from = out.total ? out.offset + 1 : 0, to = out.offset + out.hands.length;
      $('wr-hands-count').textContent = `${from.toLocaleString('en-US')} to ${to.toLocaleString('en-US')} of ${out.total.toLocaleString('en-US')} hands`;
      $('wr-prev').disabled = out.offset <= 0;
      $('wr-next').disabled = to >= out.total;
    } catch (e) { say(e.message, true); } finally { S.listing = false; }
  }
  function openHand(ref) {
    closePage(false);
    location.hash = '#hands';
    $('src-played').click();
    if (window.HandsUI) HandsUI.openPlayed(ref.session, ref.hand, 'decision', false);
  }
  $('wr-open-hands').onclick = () => { S.offset = 0; loadHands(); };
  $('wr-prev').onclick = () => { S.offset = Math.max(0, S.offset - 50); loadHands(); };
  $('wr-next').onclick = () => { S.offset += 50; loadHands(); };

  // ---------------------------------------------------------------- loading
  async function load(quiet) {
    const ticket = ++S.ticket;
    if (!quiet) say('Working out the figures…');
    try {
      const [data, graph] = await Promise.all([api('winrate/summary', S.filters), api('winrate/graph', S.filters)]);
      if (ticket !== S.ticket) return;
      S.data = data; S.graph = graph;
      if (!S.optionsDone || quiet) { fillOptions(data.options); S.optionsDone = true; }
      drawChips();
      $('wr-empty').hidden = !data.empty;
      $('wr-empty').textContent = data.empty ? 'No hands to count yet. Import hand histories or play some hands, and they appear here.' : '';
      $('wr-body').hidden = Boolean(data.empty) && !Object.keys(S.filters).length;
      drawHeadline(data.headline);
      drawTabs(); drawTable();
      drawGraphControls(); drawGraph();
      drawSetup(data.setup, data.headline.adjusted);
      drawFoot(data);
      say('');
      if (data.setup.pending_facts > 0 && !S.busy && !data.setup.job) runJob('facts');
    } catch (e) { if (ticket === S.ticket) say(e.message, true); }
  }

  // ---------------------------------------------------------------- opening and closing the page
  const onPage = () => /^#hands\/winrate(\/walk(\/([1-5]|summary))?)?(\?.*)?$/.test(location.hash);
  function openPage() {
    S.open = true;
    S.filters = hashFilters();
    for (const id of ['src-library', 'src-players']) $(id).setAttribute('aria-pressed', 'false');
    $('src-played').setAttribute('aria-pressed', 'true');
    $('played-panel').hidden = true;
    $('hand-list').hidden = true;
    if (window.Leaks) Leaks.close();
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    $('hand-empty').hidden = true;
    for (const id of ['journal-view', 'review-view', 'lr-view', 'bi-view']) if ($(id)) $(id).hidden = true;
    view().hidden = false;
    $('wr-open').setAttribute('aria-expanded', 'true');
    writeControls();
    drawChips();
    $('wr-title').focus({ preventScroll: true });
    view().scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    load();
  }
  function closePage(resume) {
    if (!S.open) return;
    S.open = false;
    S.ticket += 1;
    view().hidden = true;
    $('wr-open').setAttribute('aria-expanded', 'false');
    if (resume && window.HandsUI) { if (!HandsUI.resume()) HandsUI.syncEmpty(); }
  }
  $('wr-open').onclick = () => { if (onPage()) openPage(); else location.hash = '#hands/winrate'; };
  $('wr-close').onclick = () => { if (onPage()) history.replaceState(null, '', '#hands'); closePage(true); $('wr-open').focus(); };
  function route() {
    if (onPage()) { if (!S.open) openPage(); } else if (S.open && /^#hands\/?$|^#hands\/(?!winrate)/.test(location.hash)) closePage(false);
  }
  /* ---- hook for static/winrate2.js (Preflop range and Hand strength tabs, the Hand value label, Cancel and Carry on for the jobs): the only place this file knows about it ---- */
  if (window.Winrate2) {
    const W2 = window.Winrate2;
    const baseHash = hashFilters; hashFilters = () => { const out = baseHash(); const m = /[?&]hand_class=([^&]*)/.exec(location.hash); if (m && W2.validClass(decodeURIComponent(m[1]))) out.hand_class = decodeURIComponent(m[1]); return out; };
    const baseRead = readControls; readControls = () => { const out = baseRead(); if (S.filters.hand_class) out.hand_class = S.filters.hand_class; return out; };
    LABELS.hand_class = v => `Hand class: ${v}`;
    { const baseG = hashFilters; hashFilters = () => { const out = baseG(); const m = /[?&]group=([a-z]_[a-z0-9]{1,5}(?:(?:\+|%2B)[a-z]_[a-z0-9]{1,5})?)(?:&|$)/.exec(location.hash); if (m) out.group = decodeURIComponent(m[1]); return out; };
      const baseRG = readControls; readControls = () => { const out = baseRG(); if (S.filters.group) out.group = S.filters.group; return out; };
      LABELS.group = v => `Starting-hand group: ${v}`; }
    const baseLoad = load; load = async quiet => { await baseLoad(quiet); W2.after(S.data); };
    const baseHands = loadHands; loadHands = async () => { await baseHands(); W2.hands(S.filters, S.offset); };
    W2.attach({ filters: () => S.filters, addFilter, openHand, runJob, busy: () => S.busy, isOpen: () => S.open, data: () => S.data, say });
  }
  /* ---- the Tournament results log's "Hands from this tournament" (docs/TOURNEY_IMPORT_SPEC.md): #hands/winrate?tournament_id=123 filters to one tournament ---- */
  { const baseH = hashFilters; hashFilters = () => { const out = baseH(); const m = /[?&]tournament_id=(\d{1,20})(?:&|$)/.exec(location.hash); if (m) out.tournament_id = m[1]; return out; };
    const baseR = readControls; readControls = () => { const out = baseR(); if (S.filters.tournament_id) out.tournament_id = S.filters.tournament_id; return out; };
    LABELS.tournament_id = v => `Tournament #${v}`; }
  /* ---- hook for static/outliers.js (Find the outliers: the walk, more cuts, saved views): the filters line and pot, and the walk's own hash path ---- */
  if (window.Outliers) {
    const O = window.Outliers;
    const baseO = hashFilters; hashFilters = () => {
      const out = baseO();
      const l = /[?&]line=([a-z0-9_]+)(?:&|$)/.exec(location.hash); if (l && O.validLine(l[1])) out.line = l[1];
      const p = /[?&]pot=(hu|multi)(?:&|$)/.exec(location.hash); if (p) out.pot = p[1];
      return out; };
    const readO = readControls; readControls = () => { const out = readO(); if (S.filters.line) out.line = S.filters.line; if (S.filters.pot) out.pot = S.filters.pot; return out; };
    LABELS.line = v => O.lineLabel(v); LABELS.pot = v => O.potLabel(v);
    const loadO = load; load = async quiet => { await loadO(quiet); O.after(); };
    O.attach({ filters: () => S.filters, setFilters: f => { S.filters = Object.assign({}, f); changed(); }, label: (k, v) => (LABELS[k] || (x => `${k}: ${x}`))(v), isOpen: () => S.open, data: () => S.data });
  }
  window.addEventListener('hashchange', route);
  if (document.readyState === 'complete') route(); else document.addEventListener('DOMContentLoaded', route);
})();
