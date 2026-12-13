'use strict';
/* Solver tab, "Omaha ranges": the range builder. The range text is the single source of truth; the filters, the category
   matrix and the hand list all read or write it, and every number comes from /api/omaharange/* (the server parses the text
   with the Omaha range language and counts exactly). Nothing here is a solved range. Page text is set with textContent only. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('omaha-ranges')) return;
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const SYM = { c: '♣', d: '♦', h: '♥', s: '♠' };
  const PAGE = 25;
  const S = { info: null, ready: false, res: null, offset: 0, sort: 'rank', desc: false, timer: null, seq: 0, hseq: 0, sets: [] };

  const nf = n => Number(n).toLocaleString('en-US');
  const pctText = v => `${v < 10 ? v.toFixed(2) : v.toFixed(1)}%`;
  const say = (id, text, bad) => { const e = $(id); e.textContent = text || ''; e.classList.toggle('error', Boolean(bad)); };
  const game = () => $('orr-game').value;
  const text = () => $('orr-text').value;
  const fourCards = () => ['plo', 'plo8'].includes(game());
  const save = () => prefs.set('orr.state', { game: game(), text: text(), board: $('orr-board').value, dead: $('orr-dead').value, other: $('orr-other').value });

  function cardEl(code) {
    const e = mk('span', `${code[0]}${SYM[code[1]]}`, 'orr-card' + (code[1] === 'h' || code[1] === 'd' ? ' red' : ''));
    return e;
  }
  const cardsRow = codes => { const s = mk('span', undefined, 'orr-cards'); s.setAttribute('aria-label', codes.join(' ')); s.append(...codes.map(cardEl)); return s; };

  // ---------- parse (live) ----------
  function schedule() {
    clearTimeout(S.timer);
    S.timer = setTimeout(parse, 220);
    save();
  }
  async function parse() {
    const mine = ++S.seq;
    const body = { text: text(), game: game(), matrix: fourCards() };
    const dead = $('orr-dead').value.trim();
    if (dead) body.dead = dead;
    let out;
    try { out = await api('omaharange/parse', body); } catch (e) { if (mine === S.seq) say('orr-status', e.message, true); return; }
    if (mine !== S.seq) return;
    S.res = out;
    const box = $('orr-text');
    box.setAttribute('aria-invalid', String(!out.ok));
    if (!out.ok) {
      say('orr-status', out.error, true);
      $('orr-canon').textContent = '';
      renderMatrix(null);
      $('orr-hands').replaceChildren();
      $('orr-pageinfo').textContent = '';
      $('orr-hands-note').textContent = '';
      return;
    }
    const share = out.live_total ? (100 * out.weight_total / out.live_total) : 0;
    const frac = Math.abs(out.weight_total - out.count) > 0.5;
    say('orr-status', out.count
      ? `${nf(out.count)} hand${out.count === 1 ? '' : 's'}${frac ? ` (${nf(Math.round(out.weight_total * 10) / 10)} counting weights)` : ''}, ${pctText(share)} of all ${nf(out.live_total)} hands${out.dead.length ? ' left with the dead cards out' : ''}.`
      : `No hands: this text matches nothing${out.live_total ? ` of the ${nf(out.live_total)} hands` : ''}.`);
    $('orr-canon').textContent = text().trim() ? `Reads as: ${out.canonical}` : '';
    renderMatrix(out.matrix || null);
    S.offset = 0;
    loadHands();
  }

  // ---------- the category matrix ----------
  function renderMatrix(m) {
    const t = $('orr-matrix');
    $('orr-matrix-wrap').hidden = !fourCards();
    if (!fourCards()) { $('orr-matrix-note').textContent = 'The structure matrix is for four-card games. Use the text box or the filters for this game.'; t.replaceChildren(); return; }
    $('orr-matrix-note').textContent = 'Each cell is how many of that kind of hand your range holds, out of all of them. Click a cell to add that kind of hand to the text, click it again to take it out again. Every hand falls in exactly one row (the first that fits, from the top).';
    if (!m) { t.replaceChildren(); return; }
    const head = mk('tr');
    head.append(mk('th'));
    for (const c of m.cols) { const th = mk('th', c.label); th.scope = 'col'; head.append(th); }
    const thead = mk('thead'); thead.append(head);
    const body = mk('tbody');
    m.rows.forEach((r, i) => {
      const tr = mk('tr');
      const th = mk('th', r.label); th.scope = 'row'; th.title = r.about;
      tr.append(th);
      m.cells[i].forEach((cell, j) => {
        const td = mk('td');
        const b = mk('button', undefined, 'orr-cell');
        b.type = 'button';
        const f = cell.total ? cell.weight / cell.total : 0;
        b.style.setProperty('--fill', `${Math.round(f * 100)}%`);
        b.classList.toggle('full', f >= 0.9999);
        b.classList.toggle('some', f > 0 && f < 0.9999);
        b.append(mk('span', nf(cell.in_range), 'orr-n'), mk('span', `of ${nf(cell.total)}`, 'orr-of'));
        b.setAttribute('aria-label', `${r.label}, ${m.cols[j].label}: ${nf(cell.in_range)} of ${nf(cell.total)} hands in the range. Press to ${f >= 0.9999 ? 'take out' : 'add'} this kind of hand.`);
        b.addEventListener('click', () => toggle(r.id, m.cols[j].id));
        td.append(b);
        tr.append(td);
      });
      body.append(tr);
    });
    t.replaceChildren(thead, body);
  }
  async function toggle(row, col) {
    try {
      const out = await api('omaharange/toggle', { row, col, text: text(), game: game() });
      $('orr-text').value = out.text;
      say('orr-action-msg', out.did === 'added' ? 'Added that kind of hand to the text.' : out.did === 'removed' ? 'Took that kind of hand out of the text.' : `Changed the text (${out.did}).`);
      save();
      parse();
    } catch (e) { say('orr-action-msg', e.message, true); }
  }

  // ---------- the hand list ----------
  async function loadHands() {
    const mine = ++S.hseq;
    const res = S.res;
    if (!res || !res.ok || !res.count) { $('orr-hands').replaceChildren(); $('orr-pageinfo').textContent = res && res.ok ? 'No hands.' : ''; $('orr-prev').disabled = $('orr-next').disabled = true; return; }
    const body = { text: text(), game: game(), sort: S.sort, descending: S.desc, offset: S.offset, limit: PAGE };
    const dead = $('orr-dead').value.trim();
    if (dead) body.dead = dead;
    let out;
    try { out = await api('omaharange/hands', body); } catch (e) { if (mine === S.hseq) say('orr-pageinfo', e.message, true); return; }
    if (mine !== S.hseq) return;
    const head = mk('tr');
    const cols = out.ranked ? ['Hand', 'Weight', 'Rank (top %)', 'Equity vs a random hand'] : ['Hand', 'Weight'];
    for (const c of cols) { const th = mk('th', c); th.scope = 'col'; head.append(th); }
    const thead = mk('thead'); thead.append(head);
    const tb = mk('tbody');
    for (const h of out.hands) {
      const tr = mk('tr');
      const th = mk('th'); th.scope = 'row'; th.append(cardsRow(h.cards));
      tr.append(th, mk('td', `${Math.round(h.weight * 1000) / 10}%`));
      if (out.ranked) {
        tr.append(mk('td', h.percentile == null ? 'n/a' : `${h.percentile.toFixed(1)}%`), mk('td', h.equity == null ? 'n/a' : `${(h.equity * 100).toFixed(1)}%`));
      }
      tb.append(tr);
    }
    $('orr-hands').replaceChildren(thead, tb);
    const from = out.total ? S.offset + 1 : 0, to = Math.min(out.total, S.offset + PAGE);
    $('orr-pageinfo').textContent = `Hands ${nf(from)} to ${nf(to)} of ${nf(out.total)}`;
    $('orr-prev').disabled = S.offset <= 0;
    $('orr-next').disabled = to >= out.total;
    $('orr-hands-note').textContent = out.ranked
      ? 'Rank is the share of all four-card hands that are better by equity against one random hand: an equity ranking from sampling, not a playability ranking. Equity is shown with its sampling error in the ranking file; hands within the error are in an arbitrary order.'
      : 'There is no equity ranking for this game, so hands are listed in table order.';
  }

  // ---------- filters ----------
  function fillFilters() {
    const f = S.info.filters;
    for (const key of ['pair', 'suits', 'connect']) $(`orr-f-${key}`).replaceChildren(...f[key].map(o => new Option(o.label, o.id)));
    const ranks = [...S.info.ranks].reverse();
    $('orr-f-high').replaceChildren(new Option('Any', 'any'), ...ranks.filter(r => r !== '2').map(r => new Option(r, r)));
  }
  const filterValues = () => {
    const top = +$('orr-f-top').value;
    return { pair: $('orr-f-pair').value, suits: $('orr-f-suits').value, connect: $('orr-f-connect').value, high: $('orr-f-high').value, top: top >= 100 ? null : top };
  };
  async function applyFilters(add) {
    try {
      const out = await api('omaharange/filters', { filters: filterValues(), game: game() });
      if (/^x+$/.test(out.text)) { say('orr-action-msg', 'No filter is chosen, so there is nothing to write.'); return; }
      const cur = text().trim();
      $('orr-text').value = add && cur ? `${cur}, ${out.text}` : out.text;
      say('orr-action-msg', add ? 'Added the filter to the text.' : 'Replaced the text with the filter.');
      save();
      parse();
    } catch (e) { say('orr-action-msg', e.message, true); }
  }

  // ---------- actions ----------
  async function copy() {
    const t = text();
    try { await navigator.clipboard.writeText(t); say('orr-action-msg', 'Copied the range text.'); return; } catch (e) { /* fall through */ }
    const box = $('orr-text');
    box.select();
    try { say('orr-action-msg', document.execCommand('copy') ? 'Copied the range text.' : 'Select the text and copy it yourself: the browser blocked copying.'); } catch (e) { say('orr-action-msg', 'Select the text and copy it yourself: the browser blocked copying.', true); }
  }
  function equity() {
    if (!S.res || !S.res.ok || !S.res.count) { say('orr-action-msg', 'Write a range with at least one hand first.', true); return; }
    if (!window.OmahaUI || !OmahaUI.prefillRanges) { say('orr-action-msg', 'The Omaha equity tool is not available.', true); return; }
    OmahaUI.prefillRanges({ a: text(), b: $('orr-other').value, board: $('orr-board').value.trim(), game: game() });
  }
  async function river() {
    if (!S.res || !S.res.ok || !S.res.count) { say('orr-action-msg', 'Write a range with at least one hand first.', true); return; }
    const board = $('orr-board').value.trim();
    if (!board) { say('orr-action-msg', 'The PLO river solver needs a board of five cards. Type one in the board box first.', true); return; }
    try {
      const out = await api('omaharange/river', { text: text(), game: game(), board });
      if (!out.ok) { say('orr-action-msg', out.message, true); return; }
      if (!window.PloRiverUI || !PloRiverUI.fromRange) { say('orr-action-msg', 'The PLO river solver is not available.', true); return; }
      PloRiverUI.fromRange({ game: out.game, board, side: $('orr-side').value, hands: out.hands, count: out.count, text: text() });
    } catch (e) { say('orr-action-msg', e.message, true); }
  }

  // ---------- saving to a chart ----------
  async function loadSets(select) {
    let out;
    try { out = await api('omahacharts/list', {}); } catch (e) { return; }
    S.sets = out.sets;
    const box = $('orr-save-set');
    box.replaceChildren(new Option('A new chart set', ''), ...out.sets.map(s => new Option(`${s.name} (${s.game}, ${s.table})`, s.id)));
    if (select) box.value = select;
  }
  async function saveToChart() {
    const spot = $('orr-save-spot').value.trim(), action = $('orr-save-action').value.trim();
    if (!text().trim()) { say('orr-save-msg', 'Write a range first.', true); return; }
    if (!S.res || !S.res.ok) { say('orr-save-msg', 'The range text has an error. Fix it first.', true); return; }
    if (!spot || !action) { say('orr-save-msg', 'Give a spot name and an action name.', true); return; }
    const id = $('orr-save-set').value;
    try {
      const out = await api('omahacharts/put-range', { set: id || null, game: game(), spot, action, text: text() });
      say('orr-save-msg', `Saved to "${out.name}", spot "${spot}", action "${action}" (revision ${out.revision}).`);
      await loadSets(out.id);
      if (window.OmahaChartsUI) window.OmahaChartsUI.refresh(out.id, spot);
    } catch (e) { say('orr-save-msg', e.message, true); }
  }

  // ---------- setup ----------
  async function init() {
    if (S.ready) return;
    S.ready = true;
    try { S.info = await api('omaharange/info', {}); } catch (e) { say('orr-status', e.message, true); S.ready = false; return; }
    fillFilters();
    const tb = $('orr-lang').querySelector('tbody');
    tb.replaceChildren(...S.info.language.map(r => { const tr = mk('tr'); const code = mk('td'); code.append(mk('code', r.text)); tr.append(code, mk('td', r.meaning)); return tr; }));
    if (S.info.ranking_error) say('orr-f-note', `The equity ranking is not available (${S.info.ranking_error}), so "top N%" cannot be used.`, true);
    else if (S.info.ranking) {
      const r = S.info.ranking;
      $('orr-f-note').textContent = `${S.info.ranking_label}: ${nf(r.boards || 0)} sampled boards. The top cut is for four-card Pot-Limit Omaha only. Filters are joined with "and" (written with a colon).`;
    }
    parse();
    loadSets();
  }
  const st = prefs.get('orr.state', null);
  if (st && typeof st === 'object') {
    if (typeof st.game === 'string' && [...$('orr-game').options].some(o => o.value === st.game)) $('orr-game').value = st.game;
    for (const [id, k] of [['orr-text', 'text'], ['orr-board', 'board'], ['orr-dead', 'dead'], ['orr-other', 'other']]) if (typeof st[k] === 'string') $(id).value = st[k];
  }
  if (!$('orr-text').value) $('orr-text').value = 'AAxx:ds, KKxx, JT98:ds';
  $('orr-text').addEventListener('input', schedule);
  $('orr-dead').addEventListener('input', schedule);
  $('orr-board').addEventListener('input', save);
  $('orr-other').addEventListener('input', save);
  $('orr-game').addEventListener('change', () => { save(); parse(); });
  $('orr-copy').addEventListener('click', copy);
  $('orr-clear').addEventListener('click', () => { $('orr-text').value = ''; save(); parse(); $('orr-text').focus(); });
  $('orr-eq').addEventListener('click', equity);
  $('orr-river').addEventListener('click', river);
  $('orr-f-replace').addEventListener('click', () => applyFilters(false));
  $('orr-f-add').addEventListener('click', () => applyFilters(true));
  $('orr-f-top').addEventListener('input', e => { const v = +e.target.value; $('orr-f-topval').textContent = v >= 100 ? '100% (no cut)' : `${v}%`; });
  $('orr-sort').addEventListener('change', e => { S.sort = e.target.value; S.offset = 0; loadHands(); });
  $('orr-dir').addEventListener('click', e => { S.desc = !S.desc; e.target.setAttribute('aria-pressed', String(S.desc)); S.offset = 0; loadHands(); });
  $('orr-prev').addEventListener('click', () => { S.offset = Math.max(0, S.offset - PAGE); loadHands(); });
  $('orr-next').addEventListener('click', () => { S.offset += PAGE; loadHands(); });
  $('orr-save-btn').addEventListener('click', saveToChart);

  function activate() {
    if (location.hash.split('/')[0] !== '#solver-tab' || (window.SolverNav && window.SolverNav.current() !== 'omaha-ranges')) return;
    init();
  }
  window.addEventListener('solver-tool', activate);
  window.addEventListener('hashchange', activate);
  window.OmahaRangesUI = { text, game, loadSets, set(t) { $('orr-text').value = t; save(); parse(); }, state: S };
  activate();
})();
