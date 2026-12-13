'use strict';
/* Hands tab, Played source: the hands you played, by session, with filters; opening one in the viewer; saving it to
   the library; deleting; and the Session results view (a line chart, tiles and the Hold'em starting-hand grid).
   Everything shown is counted from the saved records. None of it is a solver result. */
(function () {
  const section = document.querySelector('section#hands');
  const SUITS = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const pretty = cards => cards.map(c => (c[0] === 'T' ? '10' : c[0]) + SUITS[c[1]]).join(' ');
  const bb = n => (n > 0 ? '+' : n < 0 ? '−' : '') + String(Math.abs(Math.round(n * 10) / 10));
  const clock = iso => iso.slice(11, 16);
  const day = iso => iso.slice(0, 10);
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const state = { source: 'library', sessions: [], opened: new Set(), rows: {}, current: null, ticket: 0, confirm: null, resultsOpen: false, focus: '', classes: {}, scale: 1 };

  const showFolded = () => $('pl-folded').checked;
  const filters = () => ({ game: $('pl-game').value, rotation: $('pl-rotation').value, session: $('pl-session').value, result: $('pl-result').value,
    text: $('pl-text').value.trim(), flagged: $('pl-flagged').checked, journal: $('pl-journal').checked, unreviewed: $('pl-unreviewed').checked });
  const note = text => { $('pl-status').textContent = text || ''; };
  // Cash hands from an import are kept in cents: show them as money (5/10 cents is $0.05/$0.10).
  function stakesText(row) {
    if (row.unit !== 'cents') return `${row.stakes.small}/${row.stakes.big}`;
    const sym = { USD: '$', EUR: '€', GBP: '£' }[row.currency] || '';
    const money = c => `${sym}${(c / 100).toFixed(2)}`;
    return `${money(row.stakes.small)}/${money(row.stakes.big)}${sym ? '' : ' ' + (row.currency || '')}`;
  }

  // ---------- source switch ----------
  function setSource(name) {
    state.source = name === 'played' ? 'played' : 'library';
    window.prefs.set('hands.source', state.source);
    $('src-library').setAttribute('aria-pressed', String(state.source === 'library'));
    $('src-played').setAttribute('aria-pressed', String(state.source === 'played'));
    $('played-panel').hidden = state.source !== 'played';
    $('hand-list').hidden = state.source !== 'library';
    if (state.source === 'played') loadList();
  }
  $('src-library').onclick = () => setSource('library');
  $('src-played').onclick = () => setSource('played');

  // ---------- the list ----------
  function fillSelect(select, items, keep, firstLabel) {
    select.replaceChildren(new Option(firstLabel, ''), ...items.map(i => new Option(i.label, i.value)));
    select.value = items.some(i => i.value === keep) ? keep : '';
  }

  async function loadList() {
    const ticket = ++state.ticket;
    note('Loading…');
    try {
      let out = await api('played/list', { filters: filters(), show_folded: showFolded() });
      if (ticket !== state.ticket) return;
      const every = filters().session || filters().game || filters().rotation || filters().result || filters().text || filters().flagged || filters().journal || filters().unreviewed
        ? await api('played/list', {}) : out;
      fillSelect($('pl-game'), every.games.map(g => ({ value: g.key, label: g.name })), $('pl-game').value, 'All games');
      fillSelect($('pl-rotation'), (every.rotations || []).map(r => ({ value: r.id, label: r.name })), $('pl-rotation').value, 'All games and mixes');
      fillSelect($('pl-session'), every.sessions.map(s => ({ value: s.id, label: `${day(s.started)} ${clock(s.started)} · ${s.hands} hand${s.hands === 1 ? '' : 's'}` })), $('pl-session').value, 'All sessions');
      state.sessions = out.sessions;
      render(out);
      for (const id of [...state.opened]) {
        if (out.sessions.some(s => s.id === id)) await loadHands(id, ticket); else state.opened.delete(id);
      }
      note(out.sessions.length ? '' : every.total_hands ? 'No hands match these filters.' : 'No played hands yet. Finish a hand on the Play tab and it appears here.');
      if (out.pending) { note(`Working out Decision maths flags… ${out.pending} left`); await sleep(120); if (ticket === state.ticket) loadList(); }
    } catch (e) {
      note(e.message);
    }
    syncDelete();
  }

  function render(out) {
    const box = $('pl-sessions');
    box.replaceChildren();
    for (const info of out.sessions) {
      const wrap = el('div', undefined, 'pl-session');
      wrap.dataset.session = info.id;
      const open = state.opened.has(info.id);
      const head = el('button', undefined, 'pl-head');
      head.type = 'button';
      head.setAttribute('aria-expanded', String(open));
      head.append(el('strong', `${day(info.started)} ${clock(info.started)}`),
        el('small', `${info.shown === info.hands ? info.hands : `${info.shown} of ${info.hands}`} hand${info.hands === 1 ? '' : 's'}${info.unfinished ? ` (${info.unfinished} unfinished)` : ''}${info.cards_up ? ` (${info.cards_up} study)` : ''} · ${bb(info.net_bb)} bb · ${info.kind === 'import' ? 'Imported' : `vs ${info.opponent || 'bots'}`}`));
      head.title = info.name;
      head.onclick = async () => {
        if (state.opened.has(info.id)) state.opened.delete(info.id); else state.opened.add(info.id);
        state.focus = info.id;
        render({ sessions: state.sessions });
        if (state.opened.has(info.id)) await loadHands(info.id, state.ticket);
        syncDelete();
        const again = $('pl-sessions').querySelector(`[data-session="${info.id}"] .pl-head`);
        if (again) again.focus({ preventScroll: true });
      };
      const tools = el('div', undefined, 'pl-tools');
      const results = el('button', 'Results', 'linkbtn');
      results.type = 'button';
      results.setAttribute('aria-label', `Results for the session of ${day(info.started)} ${clock(info.started)}`);
      results.onclick = () => openResults(info.id);
      tools.append(results);
      const review = el('button', 'Review this session', 'linkbtn');
      review.type = 'button';
      review.setAttribute('aria-label', `Review the session of ${day(info.started)} ${clock(info.started)}`);
      review.onclick = () => { if (window.ReviewUI) ReviewUI.go(info.id); };
      tools.append(review);
      if (info.reviewed) {                                  // marked reviewed on the review page (review.js)
        const mark = el('span', 'reviewed', 'hr-chip quiet pl-reviewed');
        mark.title = `Marked reviewed ${info.reviewed.replace('T', ' ').slice(0, 16)} (UTC)`;
        tools.append(mark);
      }
      const holder = el('div', undefined, 'pl-hands');
      holder.hidden = !open;
      wrap.append(head, tools, holder);
      box.append(wrap);
      if (open && state.rows[info.id]) fillHands(holder, info.id, state.rows[info.id]);
    }
    const all = el('button', 'Results across all sessions', 'linkbtn pl-all');
    all.type = 'button';
    all.onclick = () => openResults('');
    all.hidden = !out.sessions.length;
    box.append(all);
  }

  async function loadHands(id, ticket) {
    const holder = $('pl-sessions').querySelector(`[data-session="${id}"] .pl-hands`);
    if (!holder) return;
    let out;
    for (let tries = 0; tries < 400; tries++) {
      out = await api('played/session', { id, filters: filters(), show_folded: showFolded() });
      if (ticket !== state.ticket && ticket !== undefined) return;
      state.rows[id] = out;
      fillHands(holder, id, out);
      if (!out.pending) break;
      note(`Working out Decision maths flags… ${out.pending} left`);
      await sleep(80);
    }
    if (!$('pl-status').textContent.startsWith('No')) note('');
  }

  function fillHands(holder, id, out) {
    holder.replaceChildren();
    if (!out.hands.length) { holder.append(el('p', 'No hands in this session match the filters.', 'fine')); return; }
    for (const row of out.hands) {
      const button = el('button', undefined, 'hand-card pl-hand');
      button.type = 'button';
      button.dataset.hand = row.id;
      const flagText = row.flags === null ? 'working it out' : row.flags === 0 ? 'no flags' : `${row.flags} flag${row.flags === 1 ? '' : 's'}`;
      button.append(el('strong', `#${row.n} · ${pretty(row.hero_cards)} · ${row.unfinished || row.net_bb === null ? 'no result' : bb(row.net_bb) + ' bb'}`, row.unfinished ? '' : row.net_chips > 0 ? 'up' : row.net_chips < 0 ? 'down' : ''),
        el('small', `${clock(row.time)} · ${row.game_name} · ${stakesText(row)} · ${row.kind === 'import' ? 'Imported' : `vs ${row.opponent}`}`));
      const chips = el('span', undefined, 'pl-chips');
      if (row.kind === 'import') chips.append(el('span', 'Imported', 'hr-chip quiet'));
      if (row.unfinished) {
        const chip = el('span', 'unfinished', 'hr-chip paid');
        chip.title = row.status === 'live' ? 'This hand is still being played' : 'This hand was left before it ended. It is not counted in results.';
        chips.append(chip);
      }
      if (row.cards_up) chips.append(el('span', 'study', 'hr-chip ahead'));
      if (row.staged) chips.append(el('span', 'staged spot', 'hr-chip quiet'));
      chips.append(el('span', flagText, `hr-chip ${row.flags ? 'paid' : 'quiet'}`));
      if (row.journal) {                                      // your own journal entries are on this hand (journal.js)
        const chip = el('span', row.journal === 1 ? 'journal' : `journal ${row.journal}`, 'hr-chip ahead');
        chip.title = `${row.journal} journal entr${row.journal === 1 ? 'y' : 'ies'} on this hand`;
        chip.setAttribute('aria-label', chip.title);
        chips.append(chip);
      }
      if (row.off_chart) {
        const chip = el('span', 'Off your chart', 'hr-chip ahead');
        chip.title = `${row.off_chart.text} (your chart "${row.off_chart.chart}", ${row.off_chart.spot}). This compares with your own chart, not a solver.`;
        chips.append(chip);
      }
      button.append(chips);
      if (state.current === `${id}/${row.id}`) button.setAttribute('aria-current', 'true');
      button.onclick = () => review(id, row.id);
      holder.append(button);
    }
  }

  function review(session, id) {
    state.current = `${session}/${id}`;
    if (state.source !== 'played') setSource('played');
    $('played-results').hidden = true; state.resultsOpen = false;
    if (window.HandsUI) HandsUI.openPlayed(session, id, 'decision', showFolded()).then(() => {
      document.querySelectorAll('.pl-hand').forEach(b => b.removeAttribute('aria-current'));
      const mine = $('pl-sessions').querySelector(`[data-session="${session}"] [data-hand="${id}"]`);
      if (mine) mine.setAttribute('aria-current', 'true');
    });
  }

  for (const id of ['pl-game', 'pl-rotation', 'pl-session', 'pl-result', 'pl-flagged', 'pl-journal', 'pl-unreviewed', 'pl-study']) $(id).addEventListener('change', () => loadList());
  let typing = 0;
  $('pl-text').addEventListener('input', () => { clearTimeout(typing); typing = setTimeout(loadList, 250); });
  $('pl-folded').checked = Boolean(window.prefs.get('played.showFolded', false));
  $('pl-folded').addEventListener('change', () => {
    window.prefs.set('played.showFolded', $('pl-folded').checked);
    state.rows = {};
    loadList();
    const open = window.HandsUI && HandsUI.current();
    if (open) HandsUI.openPlayed(open.session, open.id, HandsUI.step(), $('pl-folded').checked);
  });

  // ---------- deleting, with the confirmation in the page ----------
  function syncDelete() {
    const open = [...state.opened].filter(id => state.sessions.some(s => s.id === id));
    $('pl-delete-session').disabled = open.length !== 1;
    $('pl-delete-session').title = open.length === 1 ? '' : 'Open one session in the list first';
    $('db-reeval-session').disabled = open.length !== 1;
  }
  const openSession = () => { const open = [...state.opened].filter(id => state.sessions.some(s => s.id === id)); return open.length === 1 ? open[0] : null; };
  function ask(text, action) {
    state.confirm = action;
    $('pl-confirm-text').textContent = text;
    $('pl-confirm').hidden = false;
    $('pl-confirm-yes').hidden = !action;
    $('pl-confirm-no').focus();
  }
  $('pl-delete-session').onclick = () => {
    const id = [...state.opened].find(i => state.sessions.some(s => s.id === i));
    const info = state.sessions.find(s => s.id === id);
    if (info) ask(`This removes the session of ${day(info.started)} ${clock(info.started)}: ${info.hands} hand${info.hands === 1 ? '' : 's'}. The hands in your library are not touched.`, { id });
  };
  $('pl-delete-all').onclick = async () => {
    const all = await api('played/list', {}).catch(() => ({ total_hands: 0, sessions: [] }));
    if (!all.total_hands) { ask('There are no played hands to remove.', null); return; }
    ask(`This removes all ${all.total_hands} played hand${all.total_hands === 1 ? '' : 's'} in ${all.sessions.length} session${all.sessions.length === 1 ? '' : 's'}. Also removed with them: the journal notes on those hands, their Decision maths, the between-hands quiz answers, and the players and notes kept from them. Not removed: your library, Open-Face hands, the tournament log (results and stack charts), the tournament tracker, drill and goal records, and your saved mixes.`, { all: true });
  };
  $('pl-confirm-no').onclick = () => { $('pl-confirm').hidden = true; state.confirm = null; };
  $('pl-confirm-yes').onclick = async () => {
    const action = state.confirm;
    $('pl-confirm').hidden = true;
    state.confirm = null;
    if (!action) return;
    try {
      const out = await api('played/delete', action.all ? { all: true } : { id: action.id });
      state.opened.clear(); state.rows = {};
      const cur = window.HandsUI && HandsUI.current();
      if (cur && (action.all || cur.session === action.id) && window.HandsUI) HandsUI.park();
      if (window.PlayedUI && (action.all || PlayedUI.session() === action.id)) PlayedUI.forget();
      note(`Removed ${out.hands} hand${out.hands === 1 ? '' : 's'} from ${out.sessions} session${out.sessions === 1 ? '' : 's'}.`);
      await loadList();
      if (window.HandsUI) HandsUI.syncEmpty();
    } catch (e) {
      note(e.message);
    }
  };

  // ---------- the viewer bar for a played hand ----------
  function bar(out) {
    $('played-bar').hidden = !out;
    if (!out) return;
    const meta = out.played, cards = pretty(meta.hero_cards);
    const hidden = out.folded_hidden ? ' The bot did not reach a showdown, so its cards are hidden (choose "Show the bot\'s folded cards" under Played to see them).' : '';
    const result = `${meta.hero} had ${cards || 'cards that are not in the text'} and ${meta.net_chips > 0 ? 'won' : meta.net_chips < 0 ? 'lost' : 'broke even'} ${bb(meta.net_bb)} bb.`;
    $('pb-info').textContent = meta.kind === 'import'
      ? `Imported ${meta.time_known === false ? 'on' : 'from a hand played'} ${day(meta.time)} ${clock(meta.time)}${meta.table ? `, table ${meta.table}` : ''}. ${result} ${meta.unit === 'cents' ? `Amounts are in cents (${meta.currency || 'cash'}). ` : ''}${meta.rake ? `The result is after the ${meta.rake} rake; the replay shows the pot before it. ` : ''}Checked: ${meta.checked}.`
      : `Played ${day(meta.time)} ${clock(meta.time)} on the ${({ play: 'Play tab', practice: 'Hands tab (practice)', design: 'Design tab' })[meta.kind] || 'Play tab'} against ${meta.opponent.label}. ${result}${hidden}`;
    $('pb-title').value = `${meta.hero_cards.length <= 2 ? cards + ' ' : ''}${out.record.title}`.slice(0, 120);
    $('pb-status').textContent = '';
  }
  $('pb-save').onclick = async () => {
    const cur = HandsUI.current();
    if (!cur) return;
    $('pb-status').textContent = 'Saving…';
    try {
      const out = await api('played/save-to-library', { session: cur.session, id: cur.id, title: $('pb-title').value, show_folded: cur.show_folded });
      if (typeof refresh === 'function') await refresh();
      $('pb-status').textContent = 'Saved to the library. Switch to Library to find it.';
      $('pb-status').dataset.saved = out.id;
    } catch (e) {
      $('pb-status').textContent = e.message;
    }
  };

  // ---------- session results ----------
  const NS = 'http://www.w3.org/2000/svg';
  const svg = (tag, attrs = {}, text) => {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  function tile(label, value, note) {
    const box = el('div', undefined, 'hm-tile');
    box.append(el('span', label, 'hm-label'), el('strong', value, 'hm-value'));
    if (note) box.append(el('span', note, 'hm-note'));
    return box;
  }
  const percent = p => (p === null ? '—' : `${p}%`);

  // `box` and `table` default to the session results' own; the Players page draws the same chart into its own (PlayedHands.chart).
  function drawChart(series, box = $('pres-chart'), table = $('pres-table')) {
    box.replaceChildren();
    if (!series.length) { box.append(el('p', 'No hands yet.', 'fine')); return; }
    const W = 640, H = 240, L = 46, R = 14, T = 14, B = 30;
    const values = [0, ...series.map(p => p.cumulative)];
    let lo = Math.min(...values), hi = Math.max(...values);
    if (hi === lo) { hi += 1; lo -= 1; }
    const pad = (hi - lo) * 0.08; hi += pad; lo -= pad;
    const x = i => L + (series.length === 1 ? 0.5 : i / (series.length - 1)) * (W - L - R);
    const y = v => T + (hi - v) / (hi - lo) * (H - T - B);
    const last = series[series.length - 1].cumulative;
    const chart = svg('svg', { viewBox: `0 0 ${W} ${H}`, class: 'pres-svg', role: 'img', preserveAspectRatio: 'xMidYMid meet',
      'aria-label': `Line chart of net big blinds after each of ${series.length} hands: ends at ${bb(last)}, highest ${bb(Math.max(...values))}, lowest ${bb(Math.min(...values))}. The numbers are in the table below.` });
    chart.append(svg('line', { x1: L, x2: W - R, y1: y(0), y2: y(0), class: 'zero' }));
    for (const v of [lo + pad, 0, hi - pad]) {
      chart.append(svg('text', { x: L - 6, y: y(v) + 4, class: 'tick', 'text-anchor': 'end' }, bb(v)));
    }
    chart.append(svg('text', { x: L, y: H - 8, class: 'tick' }, 'hand 1'), svg('text', { x: W - R, y: H - 8, class: 'tick', 'text-anchor': 'end' }, `hand ${series.length}`));
    const path = series.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)} ${y(p.cumulative).toFixed(1)}`).join(' ');
    chart.append(svg('path', { d: `M${x(0).toFixed(1)} ${y(0).toFixed(1)} ` + path.replace(/^M/, 'L'), class: 'line' }));
    if (series.length <= 200) {
      series.forEach((p, i) => {
        const dot = svg('circle', { cx: x(i).toFixed(1), cy: y(p.cumulative).toFixed(1), r: series.length > 60 ? 1.8 : 3.2, class: p.bb > 0 ? 'dot up' : p.bb < 0 ? 'dot down' : 'dot' });
        dot.append(svg('title', {}, `Hand ${p.hand}: ${bb(p.bb)} bb, running total ${bb(p.cumulative)} bb`));
        chart.append(dot);
      });
    }
    box.append(chart);
    const rows = table.querySelector('tbody');
    rows.replaceChildren(...series.map(p => {
      const tr = el('tr');
      tr.append(el('th', String(p.hand)), el('td', bb(p.bb)), el('td', bb(p.cumulative)));
      tr.firstChild.scope = 'row';
      return tr;
    }));
  }

  let grid = null;
  function drawGrid(data) {
    const cls = data.grid.classes;
    if (!grid) {
      grid = new HandGrid($('pres-grid'), { mode: 'view', label: name => gridLabel(name), onPick: name => { $('pres-grid-read').textContent = gridLabel(name); },
        paintCell: (name, value, cell) => {
          const c = state.classes[name];
          cell.style.background = '';
          cell.classList.remove('thin', 'pg-win', 'pg-lose');
          let count = cell.querySelector('.pg-n');
          if (!count) { count = el('span', undefined, 'pg-n'); cell.append(count); }
          count.textContent = c ? String(c.n) : '';
          if (!c) return;
          cell.classList.toggle('thin', c.n < 5);
          const strength = Math.min(1, Math.abs(c.net_bb) / state.scale) * 70 + 8;
          cell.classList.add(c.net_bb >= 0 ? 'pg-win' : 'pg-lose');
          cell.style.background = `color-mix(in srgb, var(${c.net_bb >= 0 ? '--good' : '--bad'}) ${strength.toFixed(0)}%, var(--panel2))`;
        } });
      const root = grid.root;
      root.addEventListener('focusin', e => { const c = e.target.closest('.hg-cell'); if (c) $('pres-grid-read').textContent = gridLabel(c.dataset.hand); });
      root.addEventListener('pointerover', e => { const c = e.target.closest('.hg-cell'); if (c && e.pointerType !== 'touch') $('pres-grid-read').textContent = gridLabel(c.dataset.hand); });
    }
    state.classes = cls;
    state.scale = Math.max(1, ...Object.values(cls).map(c => Math.abs(c.net_bb)));
    const values = {};
    for (const name of HandGrid.CLASSES) if (cls[name]) values[name] = 1;
    grid.setValues(values);
    $('pres-grid-read').textContent = 'Hover, focus or tap a hand to read its count and net.';
    const left = data.grid.skipped.map(s => `${s.hands} ${s.game} hand${s.hands === 1 ? '' : 's'}`);
    $('pres-grid-note').textContent = Object.keys(cls).length
      ? (left.length ? `The 13×13 grid is Hold'em only, so ${left.join(' and ')} ${left.length === 1 && data.grid.skipped[0].hands === 1 ? 'is' : 'are'} not in it.` : 'Net big blinds for each starting hand you were dealt in Hold\'em.')
      : left.length ? `The 13×13 grid is Hold'em only. These are Omaha-family hands (${left.join(' and ')}), so there is nothing to draw here.` : 'No Hold\'em hands yet.';
  }
  function gridLabel(name) {
    const c = state.classes && state.classes[name];
    if (!c) return `${name}: not dealt in these hands`;
    return `${name}: ${c.n} hand${c.n === 1 ? '' : 's'}, net ${bb(c.net_bb)} bb${c.n < 5 ? ' (a thin sample)' : ''}`;
  }

  async function openResults(sessionId) {
    if (window.ImportUI) ImportUI.close();
    state.resultsOpen = true;
    if (window.Leaks) Leaks.close();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    $('played-results').hidden = false;
    $('pres-back').textContent = window.HandsUI && HandsUI.hasHand() ? '← Back to the hand' : 'Close';
    $('pres-title').focus({ preventScroll: true });
    $('played-results').scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    $('pres-status').textContent = 'Counting…';
    try {
      const data = await api('played/stats', { session: sessionId || null, game: $('pl-game').value || null, include_cards_up: $('pl-study').checked });
      const info = sessionId ? state.sessions.find(s => s.id === sessionId) : null;
      $('pres-scope').textContent = (info ? `The session of ${day(info.started)} ${clock(info.started)}` : 'Every played session') + (data.game ? ' · one game' : '')
        + '. Counted from the saved hands, as the person who played them. Not a solver result.';
      $('pres-status').textContent = data.hands ? '' : 'No hands to show yet.';
      renderResults(data);
    } catch (e) {
      $('pres-status').textContent = e.message;
    }
  }
  function renderResults(d) {
    const thin = d.hands < d.thin_below ? ` Only ${d.hands} hand${d.hands === 1 ? '' : 's'}: too few to read much into this.` : '';
    const U = d.mixed_units ? d.unit : 'bb';           // a mix counts in units of its base stake, not big blinds
    const win = d.biggest_win ? `${bb(d.biggest_win.bb)} ${U} (hand ${d.biggest_win.n})` : 'none';
    const loss = d.biggest_loss ? `${bb(d.biggest_loss.bb)} ${U} (hand ${d.biggest_loss.n})` : 'none';
    $('pres-tiles').replaceChildren(
      tile('Hands', String(d.hands)), tile('Net', `${bb(d.net_bb)} ${U}`, `${d.net_chips > 0 ? '+' : d.net_chips < 0 ? '−' : ''}${Math.abs(d.net_chips)} chips${thin}`),
      tile(`${U} per 100 hands`, d.bb_per_100 === null ? '—' : bb(d.bb_per_100), d.hands < d.thin_below ? 'a thin sample' : ''),
      tile('Biggest win', win), tile('Biggest loss', loss),
      tile('Won at showdown', percent(d.showdowns.pct), `${d.showdowns.won} of ${d.showdowns.hands} showdowns`),
      tile('VPIP', percent(d.vpip.pct), `${d.vpip.count} of ${d.vpip.hands} hands: money put in before the flop by choice`),
      tile('Preflop raise', percent(d.pfr.pct), `${d.pfr.count} of ${d.pfr.hands} hands`),
      tile('Aggression', d.aggression.factor === null ? (d.aggression.bets_raises ? 'all bets' : '—') : String(d.aggression.factor),
        `after the flop: ${d.aggression.bets_raises} bets and raises to ${d.aggression.calls} calls`));
    tiles(d);
    byGame(d);
    $('pres-det').textContent = `Deterministic: same hands, same numbers. Evaluator ${d.evaluator.name} v${d.evaluator.version} · stats digest ${d.digest}`;
    $('pres-defs-list').replaceChildren(...d.definitions.flatMap(x => [el('dt', x.name), el('dd', x.text)]));
    drawChart(d.series);
    drawGrid(d);
  }
  // Hands of a mix: each game in its own unit (big bets for the limit games, big blinds for the others), never added together.
  function byGame(d) {
    const box = $('pres-bygame');
    box.hidden = !d.by_game || !d.by_game.length;
    if (box.hidden) return;
    $('pres-bygame-note').textContent = `By game within this mix. The totals above count in units of the mix's base stake (${d.unit}); each game below is counted in its own unit: big bets for the limit games, big blinds for the others. The units are never added together. A hand keeps the name its mix had when it was dealt, so renaming a saved mix does not change hands already played.`;
    const body = $('pres-bygame-table').querySelector('tbody');
    body.replaceChildren(...d.by_game.map(g => {
      const tr = el('tr');
      tr.dataset.game = g.game;
      tr.append(el('th', g.name), el('td', String(g.hands)), el('td', `${g.net_chips > 0 ? '+' : g.net_chips < 0 ? '−' : ''}${Math.abs(g.net_chips)}`),
        el('td', `${bb(g.net_units)} ${g.unit}`), el('td', `${bb(g.per_100)} ${g.unit}`));
      return tr;
    }));
  }
  function tiles(d) {
    const box = $('pres-tiles');
    const by = d.aggression_by_street;
    timeTiles(d);
    box.append(
      tile('Went to showdown', percent(d.went_to_showdown.pct), `${d.went_to_showdown.count} of ${d.went_to_showdown.hands} hands`),
      tile('3-bet', percent(d.three_bet.pct), `${d.three_bet.count} of ${d.three_bet.hands} chances`),
      tile('Fold to a bet', percent(d.fold_to_bet.pct), `${d.fold_to_bet.count} of ${d.fold_to_bet.hands} times, after the flop`),
      tile('C-bet (heads-up)', percent(d.cbet.pct), `${d.cbet.count} of ${d.cbet.hands} chances`),
      ...['Flop', 'Turn', 'River'].map(s => tile(`Aggression, ${s.toLowerCase()}`, by[s].factor === null ? (by[s].bets_raises ? 'all bets' : '—') : String(by[s].factor), `${by[s].bets_raises} bets and raises to ${by[s].calls} calls`)));
  }
  // Hands played on a chess clock: where the time went (only when some hands were).
  function timeTiles(d) {
    const t = d.time, box = $('pres-time');
    box.hidden = !t;
    if (!t) return;
    const sec = x => (x === null || x === undefined ? '—' : `${x.toFixed(1)} s`);
    $('pres-time-note').textContent = `${t.hands} hand${t.hands === 1 ? '' : 's'} played on a chess clock, ${t.decisions} decisions of yours. Times are what the clock charged, grace taken off.`;
    $('pres-time-tiles').replaceChildren(
      tile('Average per decision', sec(t.avg_decision_s), `${t.decisions} decisions`),
      ...Object.entries(t.avg_s_by_street).map(([street, v]) => tile(`${street}`, sec(v.avg_s), `${v.decisions} decisions`)),
      tile('In pots you won', sec(t.won_pots.avg_s), `${t.won_pots.decisions} decisions`),
      tile('In pots you lost', sec(t.lost_pots.avg_s), `${t.lost_pots.decisions} decisions`),
      tile('Flag falls', String(t.flag_falls), 'your clock ran out in a decision'),
      tile('Hands in snap mode', String(t.snap_hands), 'at least one decision in snap time'));
  }
  $('pres-back').onclick = () => {
    closeResults();
    if (!(window.HandsUI && HandsUI.resume()) && window.HandsUI) HandsUI.syncEmpty();
  };
  function closeResults() { state.resultsOpen = false; $('played-results').hidden = true; if (window.ImportUI) ImportUI.close(); }

  // ---------- database: re-evaluate, export, import ----------
  const dbNote = t => { $('db-note').textContent = t; };
  async function dbRefresh() {
    try {
      const [v, e] = await Promise.all([api('played/versions', {}), api('played/exports', {})]);
      $('db-path').textContent = `File: ${e.database}`;
      $('db-version').textContent = `Decision maths is ${v.evaluator} version ${v.current}. Stored versions: ${v.stored.length ? v.stored.join(', ') : 'none yet'}.`;
      const pick = $('db-import-pick');
      pick.replaceChildren(new Option(e.exports.length ? 'Choose an export' : 'No exports yet', ''), ...e.exports.map(x => new Option(x.name, x.name)));
      $('db-import').disabled = true;
      state.versions = v;
    } catch (err) { dbNote(err.message); }
  }
  // Storage: what the data folder holds, by kind (storage.py)
  const kb = n => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : n >= 1024 ? `${(n / 1024).toFixed(1)} KB` : `${n} B`);
  let compressTimer = 0;
  function row(cells, head) {
    const tr = el('tr');
    cells.forEach(c => tr.append(el(head ? 'th' : 'td', c)));
    return tr;
  }
  async function storageRefresh() {
    try {
      const out = await api('played/storage', {});
      $('st-total').textContent = `The data folder holds ${kb(out.total_bytes)} in all. ${out.dealt} hand${out.dealt === 1 ? '' : 's'} dealt on this site.`;
      $('au-counter').textContent = `${out.dealt} hand${out.dealt === 1 ? '' : 's'} dealt on this site since the log began.`;
      $('st-table').replaceChildren(row(['Kind', 'Rows', 'Size', 'Uncompressed', 'Ratio'], true),
        ...out.categories.map(c => row([c.label, c.rows === null || c.rows === undefined ? '' : String(c.rows), kb(c.bytes), c.raw_bytes ? kb(c.raw_bytes) : '', c.ratio ? `${c.ratio}×` : ''])));
      const comp = out.compressor;
      const left = comp.hands_total - comp.hands_done + comp.evaluations_total - comp.evaluations_done;
      $('st-compress').textContent = comp.finished && !left ? 'Everything stored is compressed' + (comp.verified === true ? ' and verified.' : '.')
        : `Compressing in the background: ${comp.hands_done} of ${comp.hands_total} hands, ${comp.evaluations_done} of ${comp.evaluations_total} evaluations.`;
      $('st-compress-go').hidden = !left || !comp.finished;
      if (!comp.finished && !compressTimer) compressTimer = setTimeout(() => { compressTimer = 0; if ($('db-box').open) storageRefresh(); }, 1500);
      $('st-delete-plan').disabled = !out.solver_states.count;
      $('st-delete-note').textContent = out.solver_states.count ? `${out.solver_states.count} saved solver state${out.solver_states.count === 1 ? '' : 's'} for finished solves, ${kb(out.solver_states.bytes)}.` : 'No saved solver states for finished solves.';
    } catch (err) { $('st-total').textContent = err.message; }
  }
  $('st-compress-go').onclick = async () => { try { await api('played/compress', {}); } catch (err) { $('st-compress').textContent = err.message; } storageRefresh(); };
  const deleteButtons = on => { $('st-delete-yes').hidden = $('st-delete-no').hidden = !on; $('st-delete-plan').hidden = on; };
  $('st-delete-plan').onclick = async () => {
    try {
      const plan = await api('played/delete-solver-states', {});
      if (!plan.count) { $('st-delete-note').textContent = 'No saved solver states for finished solves.'; return; }
      $('st-delete-note').textContent = `This deletes ${plan.count} saved solver state${plan.count === 1 ? '' : 's'} and frees ${kb(plan.bytes)}. The results stay, but those solves can no longer be browsed or resumed, and the same inputs for another hand start again.`;
      deleteButtons(true);
      $('st-delete-no').focus();
    } catch (err) { $('st-delete-note').textContent = err.message; }
  };
  $('st-delete-no').onclick = () => { deleteButtons(false); storageRefresh(); };
  $('st-delete-yes').onclick = async () => {
    try {
      const out = await api('played/delete-solver-states', { confirm: true });
      deleteButtons(false);
      await storageRefresh();
      $('st-delete-note').textContent = `Deleted ${out.count} saved solver state${out.count === 1 ? '' : 's'}; freed ${kb(out.freed)}.`;
    } catch (err) { $('st-delete-note').textContent = err.message; }
  };
  // Compact stored solves: a one-way rewrite of the saved strategies (the answer files with the EV tables are not touched)
  const compactButtons = on => { $('st-compact-yes').hidden = $('st-compact-no').hidden = !on; $('st-compact-plan').hidden = on; };
  let compactTimer = 0;
  async function compactWatch() {
    try {
      const st = await api('solve/compact-status', {});
      if (st.state === 'running') {
        $('st-compact-note').textContent = `Compacting: ${st.done} of ${st.total} stored solves.`;
        compactTimer = setTimeout(compactWatch, 1000);
        return;
      }
      if (st.state === 'done') {
        const bad = st.failed && st.failed.length ? ` ${st.failed.length} could not be compacted and were left as they were.` : '';
        $('st-compact-note').textContent = `Compacted ${st.total - (st.failed || []).length} stored solves: ${kb(st.before)} became ${kb(st.after)}. Largest change to any stored number: ${(st.worst_error * 100).toFixed(4)}% of its row's largest value.${bad}`;
        compactButtons(false);
        storageRefresh();
      }
    } catch (err) { $('st-compact-note').textContent = err.message; }
  }
  $('st-compact-plan').onclick = async () => {
    try {
      const plan = await api('solve/compact-plan', {});
      if (!plan.exact) { $('st-compact-note').textContent = plan.compact ? `All ${plan.compact} stored solves are compact already (${kb(plan.compact_bytes)}).` : 'No finished stored solves to compact.'; return; }
      $('st-compact-note').textContent = `${plan.exact} stored solve${plan.exact === 1 ? '' : 's'} (${kb(plan.exact_bytes)}) would be rewritten. ${plan.text}`;
      compactButtons(true);
      $('st-compact-no').focus();
    } catch (err) { $('st-compact-note').textContent = err.message; }
  };
  $('st-compact-no').onclick = () => { compactButtons(false); $('st-compact-note').textContent = ''; };
  $('st-compact-yes').onclick = async () => {
    try {
      compactButtons(false);
      $('st-compact-plan').hidden = true;
      await api('solve/compact-run', {});
      $('st-compact-note').textContent = 'Compacting…';
      clearTimeout(compactTimer);
      compactWatch();
    } catch (err) { $('st-compact-note').textContent = err.message; $('st-compact-plan').hidden = false; }
  };
  $('au-open').onclick = async () => {
    const open = $('au-view').hidden;
    $('au-view').hidden = !open;
    $('au-open').setAttribute('aria-expanded', String(open));
    $('au-open').textContent = open ? 'Hide the audit' : 'Show the audit';
    if (!open) return;
    try {
      const a = await api('played/audit', {});
      $('au-table').replaceChildren(row(['Source', 'Dealt', 'Complete', 'Unfinished (live)', 'Abandoned'], true),
        ...a.by_source.map(r => row([r.source, String(r.dealt), String(r.complete), String(r.live), String(r.abandoned)])));
      $('au-status').textContent = `${a.dealt} dealt, ${a.stored} stored, ${a.deleted} deleted by you` + (a.before_log ? `, ${a.before_log} stored from before the log began` : '')
        + (a.missing_count ? `. ${a.missing_count} dealt hand${a.missing_count === 1 ? ' is' : 's are'} neither stored nor deleted: ${a.missing.slice(0, 5).join(', ')}.` : '. Nothing is missing.');
    } catch (err) { $('au-status').textContent = err.message; }
  };
  $('db-box').addEventListener('toggle', () => { if ($('db-box').open) { dbRefresh(); storageRefresh(); } });
  $('db-import-pick').onchange = () => { $('db-import').disabled = !$('db-import-pick').value; };
  async function reevaluate(scope, session) {
    $('db-job').textContent = 'Starting…';
    try {
      let job = await api('played/reevaluate', { scope, session, show_folded: showFolded() });
      while (job.state === 'running') {
        $('db-job').textContent = `Re-evaluating ${job.done} of ${job.total} hands…`;
        await sleep(300);
        job = await api('played/job', { job: job.id });
      }
      $('db-job').textContent = job.state === 'done' ? `Re-evaluated ${job.done} hand${job.done === 1 ? '' : 's'} with version ${job.version}${job.failed ? ` (${job.failed} could not be)` : ''}.` : job.error;
      await showChanges();
      state.rows = {}; loadList();
    } catch (err) { $('db-job').textContent = err.message; }
  }
  async function showChanges() {
    await dbRefresh();
    const list = $('db-changes');
    list.replaceChildren();
    const older = state.versions.stored.filter(v => v < state.versions.current);
    if (!older.length) return;
    const from = older[older.length - 1];
    const out = await api('played/changes', { from, to: state.versions.current, show_folded: showFolded() });
    list.append(el('li', out.hands.length ? `${out.hands.length} hand${out.hands.length === 1 ? ' has' : 's have'} different flags since version ${from}:` : `No flags changed since version ${from}.`));
    for (const h of out.hands) {
      const li = el('li');
      const open = el('button', `Hand ${h.n} of ${h.session}: ${h.was} flag${h.was === 1 ? '' : 's'} before, ${h.now} now`, 'linkbtn');
      open.type = 'button';
      open.onclick = () => review(h.session, h.id);
      li.append(open);
      list.append(li);
    }
  }
  $('db-reeval-all').onclick = () => reevaluate('all');
  $('db-reeval-session').onclick = () => { const id = openSession(); if (id) reevaluate('session', id); };
  $('db-export').onclick = async () => {
    try {
      const out = await api('played/export', { include_journal: $('db-export-journal').checked });
      dbNote(`Exported ${out.hands} hands to ${out.folder} (played.sqlite, hands.csv, actions.csv). ${out.journal_included ? `Included ${out.journal_entries} journal entr${out.journal_entries === 1 ? 'y' : 'ies'} (also in journal.csv).` : 'No journal notes are in it.'}`);
      dbRefresh();
    } catch (err) { dbNote(err.message); }
  };
  $('db-import').onclick = async () => {
    try {
      const out = await api('played/import', { name: $('db-import-pick').value });
      dbNote(`Imported ${out.added} hand${out.added === 1 ? '' : 's'}; ${out.skipped} already here.${out.journal ? ` ${out.journal} journal entr${out.journal === 1 ? 'y' : 'ies'} came with them.` : ''}`);
      state.rows = {}; loadList();
    } catch (err) { dbNote(err.message); }
  };

  // ---------- startup ----------
  window.PlayedHands = {
    bar, closeResults, resultsOpen: () => state.resultsOpen || Boolean(window.ImportUI && ImportUI.isOpen()), openSession,
    changed() { state.rows = {}; state.opened.clear(); if (state.source === 'played') loadList(); },
    show(sessionId) {
      setSource('played');
      if (sessionId) { state.opened.add(sessionId); loadList(); }
    },
    review(session, id) {
      state.opened.add(session);
      review(session, id);
      loadList();
    },
    chart: drawChart, tile, percent, bb,                  // shared with the Players page (players.js)
  };
  setSource(window.prefs.get('hands.source', 'library') === 'played' ? 'played' : 'library');
})();
