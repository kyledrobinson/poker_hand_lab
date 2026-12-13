'use strict';
/* Range against range article (Solver tab): all-in equity of one range against another.
   This is equity arithmetic, not a solver, and every result says how it was obtained (exact, sampled or from the table). */
(function () {
  const RANK_CHARS = '23456789TJQKA', SUIT_CHARS = 'cdhs', HG_RANKS = 'AKQJT98765432';
  const LIMIT = 400;                 // hands per side once a board is set; the server enforces the same limit
  const FIRST_ROWS = 30;
  const MAX_MIX = 65;                // the strongest colour is this share of the hue, so the text on it stays readable
  const PREF = 'rangeequity.inputs';
  const DEFAULTS = { board: 'Kh 8h 2c', a: '99+, AJs+, KQs, AQo+', b: '66+, A9s+, KTs+, QTs+, JTs, ATo+' };
  const SIDES = ['a', 'b'];
  const NAME = { a: 'range A', b: 'range B' };

  const $r = id => document.getElementById(id);
  const root = $r('range-equity');
  if (!root || !window.HandGrid) return;
  const S = { grids: {}, heat: {}, labels: { a: {}, b: {} }, res: null, working: false,
    sort: { a: { key: 'equity', dir: -1 }, b: { key: 'equity', dir: -1 } }, all: { a: false, b: false } };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const pct = (v, d = 1) => `${(v * 100).toFixed(d)}%`;

  // ---------- cards and ranges ----------
  function parseBoard(text) {
    let toks = String(text).replace(/,/g, ' ').trim().split(/\s+/).filter(Boolean);
    if (toks.length === 1 && toks[0].length > 2 && toks[0].length % 2 === 0) toks = toks[0].match(/../g);
    const cards = [];
    for (const t of toks) {
      if (t.length !== 2 || !RANK_CHARS.includes(t[0].toUpperCase()) || !SUIT_CHARS.includes(t[1].toLowerCase())) {
        return { error: `"${t}" is not a card (use a rank and a suit, like Kh or 9s).` };
      }
      cards.push(t[0].toUpperCase() + t[1].toLowerCase());
    }
    const dup = cards.find((c, i) => cards.indexOf(c) !== i);
    if (dup) return { error: `The card ${dup} appears twice on the board.` };
    if (![0, 3, 4, 5].includes(cards.length)) return { error: `The board needs 0, 3, 4 or 5 cards (got ${cards.length}).` };
    return { cards };
  }
  function classCombos(name) {
    const a = name[0], b = name[1], out = [];
    if (a === b) {
      for (let s = 0; s < 4; s++) for (let t = s + 1; t < 4; t++) out.push([a + SUIT_CHARS[s], a + SUIT_CHARS[t]]);
    } else {
      for (let s = 0; s < 4; s++) for (let t = 0; t < 4; t++) if ((name[2] === 's') === (s === t)) out.push([a + SUIT_CHARS[s], b + SUIT_CHARS[t]]);
    }
    return out;
  }
  const liveCount = (range, blocked) => Object.keys(range).reduce(
    (n, name) => n + classCombos(name).filter(([x, y]) => !blocked.has(x) && !blocked.has(y)).length, 0);

  // ---------- inputs ----------
  const rangeText = side => HandGrid.formatRange(S.grids[side].getRange());
  const readControls = () => ({ board: $r('re-board').value, a: rangeText('a'), b: rangeText('b') });
  function applyControls(v) {
    $r('re-board').value = v.board;
    for (const side of SIDES) {
      try { S.grids[side].setRange(HandGrid.parseRange(v[side])); } catch (e) { S.grids[side].setRange({}); }
    }
  }
  function saved() {
    const v = window.prefs ? window.prefs.get(PREF, null) : null;
    return v && typeof v === 'object' && ['board', 'a', 'b'].every(k => typeof v[k] === 'string') ? v : null;
  }
  const persist = () => { if (window.prefs) window.prefs.set(PREF, readControls()); };
  const setError = text => { $r('re-error').textContent = text || ''; };

  function refreshCounts() {
    const b = parseBoard($r('re-board').value);
    const msg = $r('re-board-msg'), input = $r('re-board');
    if (b.error) {
      msg.textContent = b.error; msg.classList.add('error'); input.setAttribute('aria-invalid', 'true');
    } else {
      msg.textContent = b.cards.length ? `Board: ${b.cards.join(' ')} (${['', '', '', 'flop', 'turn', 'river'][b.cards.length]})` : 'No board: before the flop.';
      msg.classList.remove('error'); input.removeAttribute('aria-invalid');
    }
    const blocked = new Set(b.cards || []);
    for (const side of SIDES) {
      const range = S.grids[side].getRange();
      const n = liveCount(range, blocked), line = $r('re-count-' + side);
      const over = blocked.size > 0 && n > LIMIT;
      line.classList.toggle('over', over);
      line.textContent = !n ? 'No hands selected.'
        : blocked.size ? `${n} combos after removing the board cards (limit ${LIMIT}).${over ? ` Too wide: drop about ${n - LIMIT} combos.` : ''}`
          : `${n} combos. There is no limit before the flop.`;
    }
    return b;
  }

  function onInputs() {
    refreshCounts();
    persist();
    if (S.res) $r('re-stale').hidden = false;
    refreshCopy();
  }

  function body() {
    const b = parseBoard($r('re-board').value);
    if (b.error) return { error: b.error };
    const blocked = new Set(b.cards);
    const data = { board: b.cards.join(' '), seed: 0 };
    for (const side of SIDES) {
      const range = S.grids[side].getRange();
      const n = liveCount(range, blocked);
      if (!n) return { error: `${NAME[side][0].toUpperCase() + NAME[side].slice(1)} has no hands left. Pick some hands in the grid or type a range.` };
      if (blocked.size && n > LIMIT) return { error: `${NAME[side][0].toUpperCase() + NAME[side].slice(1)} has ${n} hands after removing the board; the limit is ${LIMIT}. Narrow it (for example, drop the weakest hands).` };
      data[side] = range;
    }
    return { data };
  }

  async function work(event) {
    event.preventDefault();
    if (S.working) return;
    setError('');
    const request = body();
    if (request.error) { setError(request.error); return; }
    S.working = true;
    const button = $r('re-go'), timer = $r('re-timer'), started = performance.now();
    button.disabled = true;
    button.textContent = 'Working…';
    $r('re-form').setAttribute('aria-busy', 'true');
    const tick = () => { timer.textContent = `Working… ${((performance.now() - started) / 1000).toFixed(1)} s (stops at 15 s)`; };
    tick();
    const ticker = setInterval(tick, 200);
    try {
      const out = await api('ranges/equity', request.data);
      S.res = out;
      S.all = { a: false, b: false };
      $r('re-stale').hidden = true;
      $r('re-out').hidden = false;
      timer.textContent = `Done in ${out.seconds} s.`;
      render();
      persist();
    } catch (e) {
      setError(e.message);
      timer.textContent = '';
    } finally {
      clearInterval(ticker);
      S.working = false;
      button.disabled = false;
      button.textContent = 'Work out equity';
      $r('re-form').removeAttribute('aria-busy');
    }
  }

  // ---------- result ----------
  function render() {
    const res = S.res, a = res.equity.a, b = res.equity.b;
    const where = res.street === 'preflop' ? 'before the flop' : `on this ${res.street}`;
    $r('re-honest').textContent = `If both ranges go all-in ${where}, range A takes ${pct(a)} of the pot on average and range B takes ${pct(b)}.`;
    const bar = $r('re-bar');
    bar.setAttribute('aria-label', `Range A ${pct(a)}, range B ${pct(b)}`);
    const segs = [['a', a], ['b', b]].map(([side, v]) => {
      const seg = mk('span', `${side.toUpperCase()} ${pct(v)}`, `re-seg re-seg-${side}`);
      seg.style.flexGrow = String(Math.max(v, 0.0001));
      return seg;
    });
    bar.replaceChildren(...segs);
    $r('re-split').textContent = res.win
      ? `Outright wins: A ${pct(res.win.a)}, B ${pct(res.win.b)}. Split pots: ${pct(res.win.tie)}. ${res.combos.a} hands in A and ${res.combos.b} in B were counted.`
      : `The win and split shares are not available before the flop. ${res.combos.a} hands in A and ${res.combos.b} in B were counted.`;
    $r('re-note').textContent = `${res.method === 'exact' ? 'Exact. ' : res.method === 'sampled' ? 'Sampled. ' : 'From the table. '}${res.note}`;
    for (const side of SIDES) { renderHeat(side); renderTable(side); }
    renderMade();
  }

  // blue for a hand that does worse than even, orange for better; plain at 50%
  function shade(e) {
    if (e === null || e === undefined) return '';
    const hue = e >= 0.5 ? 'var(--re-hi)' : 'var(--re-lo)';
    const strength = Math.min(1, Math.abs(e - 0.5) * 2) * MAX_MIX;
    return `color-mix(in srgb, ${hue} ${strength.toFixed(1)}%, var(--panel2))`;
  }
  function renderHeat(side) {
    const rows = S.res.classes[side], other = side === 'a' ? 'B' : 'A';
    const by = {};
    for (const r of rows) by[r.name] = r;
    S.labels[side] = {};
    const vals = {};
    for (const name of HandGrid.CLASSES) {
      const r = by[name];
      if (!r) { S.labels[side][name] = `${name}: not in this range${S.res.board.length ? ' (or blocked by the board)' : ''}`; continue; }
      vals[name] = 1;
      S.labels[side][name] = r.equity === null ? `${name}: never meets range ${other}` : `${name}: ${pct(r.equity)} equity against range ${other}`;
    }
    if (!S.heat[side]) {
      const show = name => readout(side, name);
      S.heat[side] = new HandGrid($r('re-heat-' + side), { mode: 'view', label: name => S.labels[side][name] || name, onPick: show });
      const rootEl = S.heat[side].root;
      rootEl.addEventListener('focusin', e => { const c = e.target.closest('.hg-cell'); if (c) show(c.dataset.hand); });
      rootEl.addEventListener('pointerover', e => { const c = e.target.closest('.hg-cell'); if (c && e.pointerType !== 'touch') show(c.dataset.hand); });
    }
    const grid = S.heat[side];
    grid.setValues(vals);
    for (const name of HandGrid.CLASSES) {
      const cell = grid.cells[name], r = by[name];
      cell.classList.toggle('re-gone', !r);
      cell.style.background = r ? shade(r.equity) : '';
    }
    $r('re-read-' + side).textContent = 'Hover, focus or tap a hand to read its equity.';
  }
  function readout(side, name) {
    const r = S.res.classes[side].find(x => x.name === name), other = side === 'a' ? 'B' : 'A';
    $r('re-read-' + side).textContent = !r ? S.labels[side][name]
      : r.equity === null ? `${name} never meets a hand in range ${other}.`
        : `${name}: ${pct(r.equity)} equity against range ${other}. ${r.combos} combo${r.combos === 1 ? '' : 's'}, ${pct(r.share)} of range ${side.toUpperCase()}.`;
  }

  const COLUMNS = [['name', 'Hand'], ['combos', 'Combos'], ['share', 'Share of range'], ['equity', 'Equity']];
  function renderTable(side) {
    const table = $r('re-table-' + side), more = $r('re-more-' + side), sort = S.sort[side];
    const order = HandGrid.CLASSES;
    const rows = S.res.classes[side].slice();
    const value = r => (sort.key === 'name' ? order.indexOf(r.name) : r[sort.key] === null ? -1 : r[sort.key]);
    rows.sort((x, y) => sort.dir * (value(x) - value(y)) || order.indexOf(x.name) - order.indexOf(y.name));
    const shown = S.all[side] ? rows : rows.slice(0, FIRST_ROWS);
    const head = mk('tr');
    for (const [key, label] of COLUMNS) {
      const th = mk('th');
      th.scope = 'col';
      th.setAttribute('aria-sort', sort.key === key ? (sort.dir < 0 ? 'descending' : 'ascending') : 'none');
      const b = mk('button', label + (sort.key === key ? (sort.dir < 0 ? ' ↓' : ' ↑') : ''), 're-sort');
      b.type = 'button';
      b.onclick = () => {
        S.sort[side] = { key, dir: sort.key === key ? -sort.dir : (key === 'name' ? 1 : -1) };
        renderTable(side);
        const again = $r('re-table-' + side).querySelector(`.re-sort[data-key="${key}"]`);
        if (again) again.focus();
      };
      b.dataset.key = key;
      th.append(b);
      head.append(th);
    }
    const thead = mk('thead');
    thead.append(head);
    const tbody = mk('tbody');
    for (const r of shown) {
      const tr = mk('tr');
      const th = mk('th', r.name);
      th.scope = 'row';
      const eq = mk('td', r.equity === null ? 'none' : pct(r.equity));
      if (r.equity !== null) { eq.classList.add('re-eq'); eq.style.setProperty('--f', String(r.equity)); }
      tr.append(th, mk('td', String(r.combos)), mk('td', pct(r.share)), eq);
      tbody.append(tr);
    }
    table.replaceChildren(thead, tbody);
    more.hidden = rows.length <= FIRST_ROWS;
    more.textContent = S.all[side] ? `Show only the top ${FIRST_ROWS}` : `Show all ${rows.length} hands`;
    more.setAttribute('aria-expanded', String(S.all[side]));
    more.onclick = () => { S.all[side] = !S.all[side]; renderTable(side); };
  }

  function renderMade() {
    const box = $r('re-made'), res = S.res;
    if (!res.board.length) {
      box.replaceChildren(mk('p', 'Made hands (pair, flush and so on) are shown once there is a board.', 'fine'));
      return;
    }
    const blocks = SIDES.map(side => {
      const sec = mk('section', undefined, 're-made-side');
      sec.append(mk('h4', `Range ${side.toUpperCase()}`));
      const list = mk('ul', undefined, 're-made-list');
      for (const m of res.made[side]) {
        const li = mk('li');
        const bar = mk('span', undefined, 're-made-bar');
        const fill = mk('span', undefined, `re-made-fill re-made-${side}`);
        fill.style.width = `${(m.share * 100).toFixed(1)}%`;
        bar.append(fill);
        li.append(mk('span', m.name, 're-made-name'), bar, mk('span', pct(m.share), 're-made-pct'));
        list.append(li);
      }
      sec.append(list);
      return sec;
    });
    box.replaceChildren(mk('p', `Each hand in the range, made into its best five cards with the ${res.board.length} board cards (${res.board.join(' ')}). Shares are of the whole range, by weight.`, 'fine'), ...blocks);
  }

  // ---------- moving ranges to and from the river solver ----------
  const riverEl = $r('river-solver');
  const riverInput = side => document.querySelector(`#rv-grid-${side} .hg-text input`);
  function riverState() {
    const oop = riverInput('oop'), ip = riverInput('ip'), board = $r('rv-board');
    if (!oop || !ip || !board) return null;
    return { oop: oop.value.trim(), ip: ip.value.trim(), board: board.value.trim() };
  }
  function refreshCopy() {
    const r = riverEl ? riverState() : null;
    const from = Boolean(r && (r.oop || r.ip));
    const to = Boolean(riverEl && r && (Object.keys(S.grids.a.getRange()).length || Object.keys(S.grids.b.getRange()).length));
    $r('re-from-river').hidden = !from;
    $r('re-to-river').hidden = !to;
    $r('re-copy').hidden = !(from || to);
  }
  function copyNote(text) { $r('re-copy-note').textContent = text; }
  function fromRiver() {
    const r = riverState();
    if (!r) return;
    try {
      S.grids.a.setRange(HandGrid.parseRange(r.oop));
      S.grids.b.setRange(HandGrid.parseRange(r.ip));
    } catch (e) { copyNote('The river solver\'s ranges could not be read: ' + e.message); return; }
    const board = parseBoard(r.board);
    const withBoard = board.cards && board.cards.length === 5;
    if (withBoard) $r('re-board').value = board.cards.join(' ');
    onInputs();
    copyNote(`Copied out of position to range A and in position to range B${withBoard ? ', with the river board' : ''}. Out of position is range A and in position is range B.`);
  }
  function toRiver() {
    const r = riverState();
    if (!r) return;
    const put = (el, value, type) => { el.value = value; el.dispatchEvent(new Event(type, { bubbles: true })); };
    put(riverInput('oop'), rangeText('a'), 'change');
    put(riverInput('ip'), rangeText('b'), 'change');
    const board = parseBoard($r('re-board').value);
    const withBoard = board.cards && board.cards.length === 5;
    if (withBoard) put($r('rv-board'), board.cards.join(' '), 'input');
    refreshCopy();
    copyNote(`Sent range A to out of position and range B to in position${withBoard ? ', with the board' : ' (the board was not copied because it is not a full river; the river solver keeps its own)'}. Check the pot and stack in the river solver, then solve.`);
    if (window.SolverNav) window.SolverNav.open('river');
    requestAnimationFrame(() => riverEl.scrollIntoView({ block: 'start' }));
  }

  // ---------- setup ----------
  for (const side of SIDES) S.grids[side] = new HandGrid($r('re-grid-' + side), { mode: 'select', onChange: onInputs });
  applyControls(saved() || DEFAULTS);
  refreshCounts();
  refreshCopy();
  $r('re-board').addEventListener('input', onInputs);
  $r('re-form').addEventListener('submit', work);
  $r('re-from-river').addEventListener('click', fromRiver);
  $r('re-to-river').addEventListener('click', toRiver);
  if (riverEl) {
    const later = () => setTimeout(refreshCopy, 0);
    for (const type of ['input', 'change', 'click', 'keyup']) riverEl.addEventListener(type, later);
  }
  window.addEventListener('hashchange', () => setTimeout(refreshCopy, 0));
})();
