'use strict';
/* Hands tab, Players source: every player in the recorded hands (played, imported, bots) with results and tendencies counted from the
   stored rows; a leaderboard; a page for each player; a compact player card when a seat of a replayed hand is chosen; and the Play
   tab link that seats a bot modelled on a player's measured rates. Every figure shows its sample size. Results are "in the hands
   recorded here", never a claim about a person. Names a person hid arrive from the server already replaced by their aliases. */
(function () {
  const section = document.querySelector('section#hands');
  const main = section.querySelector('.hands-main');
  const SUITS = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const pretty = text => (text.match(/../g) || []).map(c => (c[0] === 'T' ? '10' : c[0]) + SUITS[c[1]]).join(' ');
  const bb = n => (n === null || n === undefined ? '—' : (n > 0 ? '+' : n < 0 ? '−' : '') + String(Math.abs(Math.round(n * 10) / 10)));
  const pct = p => (p === null || p === undefined ? '—' : `${p}%`);
  const day = iso => iso.slice(0, 10);
  const clock = iso => iso.slice(11, 16);
  const MODEL = 'play.heads.modelled';
  const SETUP = 'play.heads.setup';
  const state = { open: false, mode: 'table', rows: [], sort: { key: 'hands', dir: -1 }, options: null, ticket: 0, id: null, page: null, minBoard: 30, merge: null };

  // ---------- building the page parts once ----------
  function field(label, control) { const l = el('label', label); l.append(control); return l; }
  function select(id, first) { const s = el('select'); s.id = id; s.append(new Option(first, '')); return s; }
  function table(id, label) { const t = el('table', undefined, 'pp-table'); t.id = id; t.setAttribute('aria-label', label); return t; }

  const view = el('section', undefined, 'panel players-view');
  view.id = 'players-view';
  view.hidden = true;
  view.setAttribute('aria-labelledby', 'pv-title');
  const page = el('section', undefined, 'panel player-page');
  page.id = 'player-page';
  page.hidden = true;
  page.setAttribute('aria-labelledby', 'pp-title');

  (function buildView() {
    const head = el('div', undefined, 'lk-head');
    const title = el('h2', 'Players');
    title.id = 'pv-title';
    title.tabIndex = -1;
    const close = el('button', 'Close', 'secondary');
    close.type = 'button';
    close.id = 'pv-close';
    head.append(title, close);
    const honest = el('p', 'Everyone who sat at a table in the hands recorded here: you, the players of imported hand histories, and the lab\'s bots (one player per bot style). '
      + 'Results are in the hands recorded here. They say nothing about anyone\'s real profitability or skill. Every rate shows how many hands it comes from; under 200 hands it is marked a thin sample, and no style label is given under 50 hands.', 'fine');
    const status = el('p', undefined, 'fine');
    status.id = 'pv-status';
    status.setAttribute('role', 'status');
    status.setAttribute('aria-live', 'polite');
    const modes = el('div', undefined, 'pp-modes pills');
    modes.setAttribute('role', 'group');
    modes.setAttribute('aria-label', 'Players view');
    for (const [id, text, mode] of [['pv-mode-table', 'Table', 'table'], ['pv-mode-board', 'Leaderboard', 'board']]) {
      const b = el('button', text, 'pill');
      b.type = 'button';
      b.id = id;
      b.setAttribute('aria-pressed', String(mode === 'table'));
      b.onclick = () => setMode(mode);
      modes.append(b);
    }
    const filters = el('div', undefined, 'pp-filters');
    filters.id = 'pv-filters';
    const search = el('input');
    search.type = 'search'; search.id = 'pv-search'; search.maxLength = 40; search.autocomplete = 'off'; search.placeholder = 'Name or alias';
    const who = select('pv-who', 'Humans and bots');
    who.append(new Option('Humans', 'human'), new Option('Bots', 'bot'));
    const min = el('input');
    min.type = 'number'; min.id = 'pv-min'; min.min = '0'; min.max = '100000'; min.value = '0';
    const game = select('pv-game', 'All games');
    const stakes = select('pv-stakes', 'All stakes');
    const source = select('pv-source', 'All sources');
    const tag = select('pv-tag', 'Any tag');
    const kind = select('pv-kind', 'Cash and tournaments');
    kind.append(new Option('Cash only', 'cash'), new Option('Tournaments only', 'tournament'));
    const from = el('input'); from.type = 'date'; from.id = 'pv-from';
    const to = el('input'); to.type = 'date'; to.id = 'pv-to';
    filters.append(field('Search', search), field('Who', who), field('At least this many hands', min), field('Game', game), field('Stakes', stakes),
      field('Source', source), field('Tag', tag), field('Cash or tournament', kind), field('From', from), field('To', to));
    const tableWrap = el('div', undefined, 'pp-wrap');
    tableWrap.id = 'pv-table-wrap';
    const t = table('pv-table', 'Players: results and tendencies');
    tableWrap.append(t);
    const board = el('div');
    board.id = 'pv-board';
    board.hidden = true;
    const slider = el('input');
    slider.type = 'range'; slider.id = 'pv-board-min'; slider.min = '0'; slider.max = '500'; slider.step = '5'; slider.value = String(state.minBoard);
    const sliderOut = el('output', String(state.minBoard));
    sliderOut.id = 'pv-board-min-out';
    const sliderLabel = el('label', 'Minimum hands: ');
    sliderLabel.append(sliderOut, slider);
    sliderLabel.className = 'pp-range';
    const boardNote = el('p', undefined, 'fine');
    boardNote.id = 'pv-board-note';
    const boardWrap = el('div', undefined, 'pp-wrap');
    boardWrap.append(table('pv-board-table', 'Leaderboard by bb per 100 hands'));
    board.append(sliderLabel, boardNote, boardWrap);
    const tools = el('div', undefined, 'buttons');
    const csv = el('button', 'Export players CSV', 'secondary small');
    csv.type = 'button'; csv.id = 'pv-csv';
    tools.append(csv);
    const defs = el('details', undefined, 'pres-table-box');
    defs.id = 'pv-defs';
    defs.append(el('summary', 'How these are counted, and the style thresholds'));
    const defList = el('dl', undefined, 'pres-defs');
    defList.id = 'pv-defs-list';
    defs.append(defList);
    view.append(head, honest, status, modes, filters, tableWrap, board, tools, defs);
    close.onclick = () => closeAll(true);
    for (const e of [who, game, stakes, source, tag, kind, from, to, min]) e.addEventListener('change', () => reload());
    let typing = 0;
    search.addEventListener('input', () => { clearTimeout(typing); typing = setTimeout(reload, 250); });
    slider.addEventListener('input', () => { sliderOut.textContent = slider.value; });
    slider.addEventListener('change', () => { state.minBoard = Number(slider.value); loadBoard(); });
    csv.onclick = downloadCsv;
  })();
  main.append(view, page);

  const filters = () => ({ search: $('pv-search').value.trim(), who: $('pv-who').value, min_hands: Math.max(0, Math.min(100000, Math.trunc(Number($('pv-min').value) || 0))),
    game: $('pv-game').value, stakes: $('pv-stakes').value, source: $('pv-source').value, tag: $('pv-tag').value, kind: $('pv-kind').value,
    date_from: $('pv-from').value, date_to: $('pv-to').value });
  const status = text => { $('pv-status').textContent = text || ''; };

  // ---------- opening and closing ----------
  function markSources(name) {
    for (const [id, key] of [['src-library', 'library'], ['src-played', 'played'], ['src-players', 'players']]) $(id).setAttribute('aria-pressed', String(name === key));
  }
  function show(name) {
    // the Players view (name 'view'), a player's page (name 'page'), or neither
    view.hidden = name !== 'view';
    page.hidden = name !== 'page';
  }
  async function openView() {
    state.open = true;
    markSources('players');
    $('played-panel').hidden = true;
    $('hand-list').hidden = true;
    if (window.window.Leaks) Leaks.close();
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    $('hand-empty').hidden = true;
    show('view');
    closeCard();
    $('pv-title').focus({ preventScroll: true });
    view.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    await reload();
  }
  function closeAll(resume) {
    state.open = false;
    show(null);
    closeCard();
    if (resume && window.HandsUI) { if (!HandsUI.resume()) HandsUI.syncEmpty(); }
    if (resume) { $('src-played').click(); }
  }
  $('src-players').onclick = openView;
  for (const id of ['src-library', 'src-played']) {
    $(id).addEventListener('click', () => { state.open = false; show(null); closeCard(); });
  }

  function setMode(mode) {
    state.mode = mode;
    $('pv-mode-table').setAttribute('aria-pressed', String(mode === 'table'));
    $('pv-mode-board').setAttribute('aria-pressed', String(mode === 'board'));
    $('pv-table-wrap').hidden = mode !== 'table';
    $('pv-board').hidden = mode !== 'board';
    $('pv-csv').hidden = mode !== 'table';
    if (mode === 'board') loadBoard();
  }

  // ---------- the table ----------
  const COLUMNS = [
    ['name', 'Name', p => p.name.toLowerCase()], ['hands', 'Hands', p => p.hands], ['net_bb', 'Net bb', p => p.net_bb], ['bb_per_100', 'bb/100', p => p.bb_per_100 === null ? -1e9 : p.bb_per_100],
    ['vpip', 'VPIP', p => p.vpip.pct === null ? -1 : p.vpip.pct], ['pfr', 'PFR', p => p.pfr.pct === null ? -1 : p.pfr.pct],
    ['af', 'AF', p => p.aggression_factor === null ? -1 : p.aggression_factor], ['wtsd', 'Showdown %', p => p.went_to_showdown.pct === null ? -1 : p.went_to_showdown.pct],
    ['style', 'Style', p => p.style || ''], ['last_seen', 'Last seen', p => p.last_seen]];

  function fillSelect(sel, items, keep) {
    const first = sel.options[0];
    sel.replaceChildren(first, ...items.map(i => new Option(i.label, i.value)));
    sel.value = items.some(i => i.value === keep) ? keep : '';
  }

  async function reload() {
    const ticket = ++state.ticket;
    status('Loading…');
    try {
      const out = await api('players/list', { filters: filters() });
      if (ticket !== state.ticket) return;
      state.rows = out.players;
      state.options = out.options;
      fillSelect($('pv-game'), out.options.games, $('pv-game').value);
      fillSelect($('pv-stakes'), out.options.stakes, $('pv-stakes').value);
      fillSelect($('pv-source'), out.options.sources, $('pv-source').value);
      fillSelect($('pv-tag'), out.options.tags, $('pv-tag').value);
      $('pv-defs-list').replaceChildren(...out.definitions.flatMap(d => [el('dt', d.name), el('dd', d.text)]),
        el('dt', `Style label thresholds (no label under ${out.thresholds.label_from} hands)`), ...out.thresholds.style_rules.map(r => el('dd', `${r.label}: ${r.rule}`)));
      renderTable();
      const b = out.backfill;
      const waiting = b && b.pending ? ` Counting older hands in the background: ${b.pending} left.` : '';
      status((out.total ? `${out.total} player${out.total === 1 ? '' : 's'}${out.truncated ? ` (the first ${out.players.length})` : ''}.` : 'No players match these filters yet. Play a hand, or import hand histories under Played.') + waiting);
      if (b && b.pending) setTimeout(() => { if (state.open && ticket === state.ticket) reload(); }, 1500);
      if (state.mode === 'board') loadBoard();
    } catch (e) {
      status(e.message);
    }
  }

  function renderTable() {
    const t = $('pv-table');
    const col = COLUMNS.find(c => c[0] === state.sort.key) || COLUMNS[1];
    const rows = [...state.rows].sort((a, b) => {
      const x = col[2](a), y = col[2](b);
      return (x < y ? -1 : x > y ? 1 : a.id - b.id) * state.sort.dir;
    });
    const thead = el('thead'), tr = el('tr');
    for (const [key, label] of COLUMNS) {
      const th = el('th');
      th.scope = 'col';
      th.setAttribute('aria-sort', state.sort.key === key ? (state.sort.dir > 0 ? 'ascending' : 'descending') : 'none');
      const b = el('button', label);
      b.type = 'button';
      b.dataset.sort = key;
      b.onclick = () => { state.sort = { key, dir: state.sort.key === key ? -state.sort.dir : (key === 'name' || key === 'style' ? 1 : -1) }; renderTable(); const again = $('pv-table').querySelector(`[data-sort="${key}"]`); if (again) again.focus({ preventScroll: true }); };
      th.append(b);
      tr.append(th);
    }
    thead.append(tr);
    const tbody = el('tbody');
    for (const p of rows) {
      const row = el('tr');
      row.dataset.player = String(p.id);
      if (p.thin) row.classList.add('pp-thin');
      const name = el('td', undefined, 'pp-left');
      const open = el('button', p.name, 'pp-name');
      open.type = 'button';
      open.onclick = () => openPlayer(p.id);
      name.append(open);
      if (p.is_bot) name.append(el('span', 'bot', 'pp-chip bot'));
      if (p.hidden) { const c = el('span', 'name hidden', 'pp-chip'); c.title = 'You chose to hide this name; the alias is shown'; name.append(c); }
      if (p.thin) { const c = el('span', 'thin sample', 'pp-chip'); c.title = `Under ${200} hands: every rate is a rough guess`; name.append(c); }
      row.append(name, el('td', String(p.hands)), el('td', bb(p.net_bb)), el('td', bb(p.bb_per_100)),
        el('td', `${pct(p.vpip.pct)}`), el('td', `${pct(p.pfr.pct)}`), el('td', p.aggression_factor === null ? '—' : String(p.aggression_factor)),
        el('td', pct(p.went_to_showdown.pct)), el('td', p.style || (p.hands < 50 ? 'no label (under 50 hands)' : '—')), el('td', day(p.last_seen)));
      row.children[4].title = `${p.vpip.count} of ${p.vpip.hands} hands`;
      row.children[5].title = `${p.pfr.count} of ${p.pfr.hands} hands`;
      row.children[7].title = `${p.went_to_showdown.count} of ${p.went_to_showdown.hands} hands`;
      tbody.append(row);
    }
    t.replaceChildren(thead, tbody);
  }

  async function downloadCsv() {
    try {
      const out = await api('players/csv', { filters: filters() });
      const url = URL.createObjectURL(new Blob([out.csv], { type: 'text/csv' }));
      const a = el('a');
      a.href = url; a.download = out.name;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      status(`Exported ${out.csv.trim().split('\n').length - 1} players to ${out.name}. A name you hid is its alias in the file.`);
    } catch (e) { status(e.message); }
  }

  // ---------- the leaderboard ----------
  async function loadBoard() {
    const t = $('pv-board-table');
    try {
      const f = filters();
      f.min_hands = Math.max(state.minBoard, 1);
      const out = await api('players/leaderboard', { filters: f });
      $('pv-board-note').textContent = `Players with at least ${out.min_hands} hands, by bb per 100 hands. ${out.confidence}`;
      const head = el('thead'), tr = el('tr');
      for (const h of ['#', 'Name', 'Hands', 'Net bb', 'bb/100', 'Standard error', 'Range (1.96 SE)', 'Sample']) { const th = el('th', h); th.scope = 'col'; tr.append(th); }
      head.append(tr);
      const body = el('tbody');
      out.rows.forEach((r, i) => {
        const row = el('tr');
        row.dataset.player = String(r.id);
        if (r.thin) row.classList.add('pp-thin');
        const name = el('td', undefined, 'pp-left');
        const open = el('button', r.name, 'pp-name');
        open.type = 'button';
        open.onclick = () => openPlayer(r.id);
        name.append(open);
        row.append(el('td', String(i + 1)), name, el('td', String(r.hands)), el('td', bb(r.net_bb)), el('td', bb(r.bb_per_100)),
          el('td', r.se === null ? '—' : `±${r.se}`), el('td', r.range ? `${bb(r.range[0])} to ${bb(r.range[1])}` : '—'), el('td', r.thin ? 'thin sample' : 'ok'));
        body.append(row);
      });
      t.replaceChildren(head, body);
      if (!out.rows.length) $('pv-board-note').textContent += ' No player has that many hands under these filters.';
    } catch (e) { $('pv-board-note').textContent = e.message; }
  }

  // ---------- a player's page ----------
  const pp = id => $('pp-' + id);
  function sectionOf(id, title, ...children) {
    const s = el('div', undefined, 'pp-section');
    s.id = 'pp-' + id;
    const h = el('h3', title);
    s.append(h, ...children);
    return s;
  }
  const share = (label, s, extra) => PlayedHands.tile(label, pct(s.pct), `${s.count} of ${s.hands}${extra ? ' ' + extra : ''}`);
  const factor = a => (a.factor === null ? (a.bets_raises ? 'all bets' : '—') : String(a.factor));

  async function openPlayer(id, keepScroll) {
    state.id = id;
    show('page');
    closeCard();
    page.replaceChildren(el('p', 'Loading…', 'fine'));
    try {
      const d = await api('players/player', { id });
      if (state.id !== id) return;
      state.page = d;
      renderPage(d);
      if (!keepScroll) { $('pp-title').focus({ preventScroll: true }); page.scrollIntoView({ block: 'start', behavior: 'auto' }); }
    } catch (e) {
      page.replaceChildren(el('p', e.message, 'fine'), backButton());
    }
  }
  function backButton() {
    const b = el('button', '← All players', 'secondary');
    b.type = 'button';
    b.id = 'pp-back';
    b.onclick = () => { show('view'); state.id = null; $('pv-title').focus({ preventScroll: true }); reload(); };
    return b;
  }
  function openHand(ref) {
    state.open = false;
    show(null);
    closeCard();
    if (window.PlayedHands) PlayedHands.review(ref.session, ref.id);
  }
  function handRow(ref, extra) {
    const li = el('li');
    const res = typeof ref.bb === 'number' ? (ref.bb > 0 ? `won ${bb(ref.bb)} bb` : ref.bb < 0 ? `lost ${bb(Math.abs(ref.bb))} bb` : 'broke even') : '';
    const open = el('button', [`${day(ref.time)} ${clock(ref.time)}`, ref.game, res].filter(Boolean).join(', '), 'linkbtn');
    open.setAttribute('aria-label', `Open the hand from ${day(ref.time)} ${clock(ref.time)}${ref.game ? `, ${ref.game}` : ''}${res ? `, ${res}` : ''}`);
    open.title = `Hand ${ref.n} of its session`;
    open.type = 'button';
    open.dataset.session = ref.session;
    open.dataset.hand = ref.id;
    open.onclick = () => openHand(ref);
    li.append(open, el('span', ref.stakes || '', 'fine'), el('span', ref.position || ''));
    if (typeof ref.bb === 'number') li.append(el('strong', `${bb(ref.bb)} bb`, ref.bb > 0 ? 'up' : ref.bb < 0 ? 'down' : ''));
    if (ref.cards) li.append(el('span', pretty(ref.cards)));
    if (extra) li.append(el('span', extra, 'fine'));
    return li;
  }

  function renderPage(d) {
    const p = d.player, s = d.stats;
    const head = el('div', undefined, 'pp-head');
    const title = el('h2', p.name);
    title.id = 'pp-title';
    title.tabIndex = -1;
    head.append(title, backButton());
    const chips = el('p', undefined, 'fine');
    chips.id = 'pp-chips';
    chips.textContent = [p.is_bot ? 'One of the lab\'s own bot styles' : `Source: ${p.source}`, p.is_hero ? 'This is you' : '', p.hidden ? 'Name hidden: the alias is shown everywhere' : '',
      p.name_deleted ? 'Name deleted from the database: only the alias is left' : '', `First seen ${day(p.first_seen)}, last seen ${day(p.last_seen)}`].filter(Boolean).join(' · ');
    const thin = el('p', undefined, 'pp-thin-note');
    thin.id = 'pp-thin';
    thin.hidden = !s.thin;
    thin.textContent = `Thin sample: ${s.hands} hand${s.hands === 1 ? '' : 's'} recorded (under ${s.thin_below}). Every rate below is a rough guess. Results are in the hands recorded here, not a claim about anyone's real profitability or skill.`;
    const stylePara = el('p', undefined, 'fine');
    stylePara.id = 'pp-style';
    stylePara.textContent = s.style.label ? `Style (a rule on VPIP, PFR and aggression, see the thresholds in Players): ${s.style.label}${s.thin ? ' (thin sample)' : ''}.` : s.style.reason;
    if (p.is_bot) stylePara.textContent += ' A bot group counts every seat that style played.';

    const tiles = el('div', undefined, 'lk-tiles');
    tiles.id = 'pp-tiles';
    const range = s.bb_per_100_range ? `${bb(s.bb_per_100_range[0])} to ${bb(s.bb_per_100_range[1])} (±1.96 standard error ${s.bb_per_100_se})` : 'not enough hands for a range';
    tiles.append(PlayedHands.tile('Hands', String(s.hands), `n = ${s.hands}`), PlayedHands.tile('Net bb', `${bb(s.net_bb)} bb`), PlayedHands.tile('bb per 100 hands', bb(s.bb_per_100), range),
      share('VPIP', s.vpip), share('Preflop raise', s.pfr), share('3-bet', s.three_bet, 'chances'), share('Fold to 3-bet', s.fold_to_three_bet, 'times'),
      share('C-bet (heads-up)', s.cbet, 'chances'), share('Fold to c-bet (heads-up)', s.fold_to_cbet, 'times'), share('Fold to a bet', s.fold_to_bet, 'times'),
      PlayedHands.tile('Aggression', factor(s.aggression), `after the flop: ${s.aggression.bets_raises} bets and raises to ${s.aggression.calls} calls`),
      ...['Flop', 'Turn', 'River'].map(st => PlayedHands.tile(`Aggression, ${st.toLowerCase()}`, factor(s.aggression_by_street[st]),
        `${s.aggression_by_street[st].bets_raises} bets and raises to ${s.aggression_by_street[st].calls} calls`)),
      share('Went to showdown', s.went_to_showdown, 'hands'), share('Won at showdown', s.won_at_showdown, 'showdowns'), share('All-in', s.all_in, 'hands'),
      ...['Flop', 'Turn', 'River'].map(st => PlayedHands.tile(`Average bet, ${st.toLowerCase()}`, s.avg_bet_pct[st].pct === null ? '—' : `${s.avg_bet_pct[st].pct}% of the pot`, `${s.avg_bet_pct[st].bets} bets`)));

    const chartBox = el('div', undefined, 'pres-chart');
    chartBox.id = 'pp-chart';
    const tableBox = el('details', undefined, 'pres-table-box');
    const ctable = el('table', undefined, 'pres-table');
    ctable.id = 'pp-chart-table';
    ctable.append(el('thead'), el('tbody'));
    ctable.querySelector('thead').append(...['Hand', 'Net bb', 'Running total bb'].map(h => { const th = el('th', h); th.scope = 'col'; return th; }));
    tableBox.append(el('summary', 'The same numbers as a table'), ctable);

    const positions = table('pp-positions', 'Results by position');
    positions.querySelector('caption');
    const ph = el('thead'), pr = el('tr');
    for (const h of ['Position', 'Hands', 'Net bb', 'VPIP', 'PFR']) { const th = el('th', h); th.scope = 'col'; pr.append(th); }
    ph.append(pr);
    const pb = el('tbody');
    for (const x of s.positions) {
      const row = el('tr');
      row.append(el('td', x.position), el('td', String(x.hands)), el('td', bb(x.net_bb)), el('td', `${pct(x.vpip.pct)} (n ${x.vpip.hands})`), el('td', `${pct(x.pfr.pct)} (n ${x.pfr.hands})`));
      pb.append(row);
    }
    positions.append(ph, pb);
    const positionWrap = el('div', undefined, 'pp-wrap');
    positionWrap.append(positions);

    const splits = el('details', undefined, 'pres-table-box');
    splits.id = 'pp-splits';
    splits.append(el('summary', 'By game, stakes, table size and cash or tournament'));
    for (const [title, rows] of [['Game', s.by_game], ['Stakes', s.by_stakes], ['Table size', s.by_table_size], ['Cash or tournament', s.by_kind]]) {
      const t = el('table', undefined, 'pp-table');
      t.setAttribute('aria-label', `Results by ${title.toLowerCase()}`);
      const head2 = el('tr');
      for (const h of [title, 'Hands', 'Net bb', 'bb/100']) { const th = el('th', h); th.scope = 'col'; head2.append(th); }
      const body = el('tbody');
      for (const r of rows) { const row = el('tr'); row.append(el('td', r.label), el('td', String(r.hands)), el('td', bb(r.net_bb)), el('td', bb(r.bb_per_100))); body.append(row); }
      t.append(el('thead'), body);
      t.querySelector('thead').append(head2);
      const wrap = el('div', undefined, 'pp-wrap');
      wrap.append(t);
      splits.append(wrap);
    }

    const gridBox = el('div', undefined, 'pp-grid');
    gridBox.id = 'pp-grid';
    const gridRead = el('p', 'Hover, focus or tap a hand to read how often it was shown down.', 'fine pres-grid-read');
    gridRead.id = 'pp-grid-read';
    gridRead.setAttribute('role', 'status');
    gridRead.setAttribute('aria-live', 'polite');
    const gridNote = el('p', undefined, 'fine');
    gridNote.id = 'pp-grid-note';
    gridNote.textContent = d.grid.shown_hands
      ? `Only hands this player actually showed down in Hold'em (${d.grid.shown_hands} hand${d.grid.shown_hands === 1 ? '' : 's'}); folded hands are never seen, so this is not their full range. A darker cell was shown more often.`
      : 'No Hold\'em hand of this player was shown down in the recorded hands, so the grid is empty. Only hands actually shown are ever drawn here.';
    const gridWrap = el('div', undefined, 'pp-grid-wrap');
    gridWrap.append(gridBox);

    const shownList = el('ul', undefined, 'pp-list');
    shownList.id = 'pp-shown';
    for (const h of d.shown) shownList.append(handRow(h, h.line));
    if (!d.shown.length) shownList.append(el('li', 'No hands shown down yet.', 'fine'));
    const winsList = el('ul', undefined, 'pp-list');
    winsList.id = 'pp-wins';
    for (const h of d.biggest_wins) winsList.append(handRow(h));
    for (const h of d.biggest_losses) winsList.append(handRow(h));
    if (!d.biggest_wins.length && !d.biggest_losses.length) winsList.append(el('li', 'No wins or losses yet.', 'fine'));
    const recent = el('ul', undefined, 'pp-list');
    recent.id = 'pp-recent';
    for (const h of d.recent) recent.append(handRow(h));

    const h2h = el('div', undefined, 'pp-section');
    h2h.id = 'pp-h2h';
    h2h.append(el('h3', 'Head-to-head'));
    const h2hBody = el('div');
    h2hBody.id = 'pp-h2h-body';
    const pick = el('select');
    pick.id = 'pp-h2h-a';
    pick.setAttribute('aria-label', 'Compare this player with');
    h2h.append(field('Compare with', pick), h2hBody);

    const notes = el('div', undefined, 'pp-section');
    notes.id = 'pp-notes-box';
    notes.append(el('h3', 'Notes and tags'));
    const form = el('div', undefined, 'pp-form');
    const area = el('textarea');
    area.id = 'pp-notes'; area.maxLength = 2000; area.value = p.notes;
    const tags = el('input');
    tags.id = 'pp-tags'; tags.maxLength = 300; tags.value = p.tags.join(', '); tags.autocomplete = 'off'; tags.placeholder = 'reg, fish, tilts';
    const save = el('button', 'Save notes and tags', 'secondary small');
    save.type = 'button'; save.id = 'pp-save';
    const saved = el('p', undefined, 'fine');
    saved.id = 'pp-saved';
    saved.setAttribute('role', 'status');
    saved.setAttribute('aria-live', 'polite');
    form.append(field('Notes (kept only in your database)', area), field('Tags, separated by commas (up to 12)', tags), save, saved);
    notes.append(form);
    save.onclick = async () => {
      try {
        const out = await api('players/update', { id: p.id, notes: area.value, tags: tags.value });
        saved.textContent = `Saved${out.player.tags.length ? ` with ${out.player.tags.length} tag${out.player.tags.length === 1 ? '' : 's'}` : ''}.`;
      } catch (e) { saved.textContent = e.message; }
    };

    const manage = el('div', undefined, 'pp-section');
    manage.id = 'pp-manage';
    manage.append(el('h3', 'This player\'s name'));
    const actions = el('div', undefined, 'pp-actions');
    const manageNote = el('p', undefined, 'fine');
    manageNote.id = 'pp-manage-note';
    manageNote.setAttribute('role', 'status');
    manageNote.setAttribute('aria-live', 'polite');
    const confirm = el('div', undefined, 'pp-confirm');
    confirm.id = 'pp-confirm';
    confirm.setAttribute('role', 'alertdialog');
    confirm.setAttribute('aria-labelledby', 'pp-confirm-text');
    confirm.hidden = true;
    const confirmText = el('p');
    confirmText.id = 'pp-confirm-text';
    const confirmButtons = el('div', undefined, 'buttons');
    const yes = el('button', 'Confirm', 'primary small');
    yes.type = 'button'; yes.id = 'pp-confirm-yes';
    const no = el('button', 'Cancel', 'secondary small');
    no.type = 'button'; no.id = 'pp-confirm-no';
    confirmButtons.append(yes, no);
    confirm.append(confirmText, confirmButtons);
    let pending = null;
    const ask = (text, action, label) => { pending = action; confirmText.textContent = text; yes.textContent = label || 'Confirm'; yes.hidden = !action; confirm.hidden = false; no.focus(); };
    no.onclick = () => { confirm.hidden = true; pending = null; };
    yes.onclick = async () => { const act = pending; confirm.hidden = true; pending = null; if (act) await act(); };

    if (!p.is_bot && !p.name_deleted) {
      const hide = el('button', p.hidden ? 'Show name' : 'Hide name', 'secondary small');
      hide.type = 'button'; hide.id = 'pp-hide';
      if (p.is_hero && !p.hidden) {
        hide.disabled = true;
        hide.title = 'This is you: your results, goals and leak finder are kept under your name. Use Delete name to replace it with an alias instead.';
        manageNote.textContent = hide.title;
      }
      hide.onclick = async () => {
        try {
          const out = await api('players/hide', { id: p.id, hidden: !p.hidden });
          await openPlayer(p.id, true);
          $('pp-manage-note').textContent = out.player.hidden
            ? `Hidden: ${out.player.name} replaces the name in the hand viewer, lists, the players CSV and database exports.${out.exports_made_earlier ? ` ${out.exports_made_earlier} export${out.exports_made_earlier === 1 ? '' : 's'} made earlier still hold the real name.` : ''}`
            : 'The real name is shown again.';
        } catch (e) { manageNote.textContent = e.message; }
      };
      actions.append(hide);
      const merge = el('button', 'Merge another player into this one…', 'secondary small');
      merge.type = 'button'; merge.id = 'pp-merge';
      merge.onclick = async () => {
        try {
          const out = await api('players/pick', { exclude: p.id });
          const choose = el('select');
          choose.id = 'pp-merge-pick';
          choose.append(...out.players.map(o => new Option(`${o.name} (${o.source})`, String(o.id))));
          if (!out.players.length) { ask('There is no other player to merge.', null); return; }
          const wrap = el('span');
          wrap.append(field('Merge this player into ' + p.name, choose));
          confirmText.replaceChildren('Hands of the chosen player count as hands of ', el('strong', p.name), '. Use it for one person under two names or sites. You can undo it until your next merge. ', wrap);
          pending = async () => {
            try {
              await api('players/merge', { keep: p.id, absorb: Number(choose.value) });
              await openPlayer(p.id, true);
              $('pp-manage-note').textContent = 'Merged. Undo it from this page until your next merge.';
            } catch (e) { manageNote.textContent = e.message; }
          };
          yes.textContent = 'Merge';
          yes.hidden = false;
          confirm.hidden = false;
          choose.focus();
        } catch (e) { manageNote.textContent = e.message; }
      };
      actions.append(merge);
      const del = el('button', 'Delete this player\'s name from the database…', 'secondary small');
      del.type = 'button'; del.id = 'pp-delete';
      del.onclick = () => ask(`This replaces ${p.hidden ? 'the name' : `"${p.name}"`} with the alias "${(d.alias || p.alias || '')}" in every stored hand of this player (${s.hands} hands), in your database only. It cannot be undone. `
        + 'The hands stay replayable, but their digests change (the digest covers the names) and their stored Decision-maths results are cleared and worked out again when needed. '
        + 'Exports you made earlier, and the saved files of solves of these hands, can still hold the name.', async () => {
        try {
          const out = await api('players/delete-name', { id: p.id, confirm: true });
          await openPlayer(p.id, true);
          $('pp-manage-note').textContent = `The name is gone: ${out.hands_rewritten} hand${out.hands_rewritten === 1 ? '' : 's'} rewritten to ${out.player.name}.${out.solves_with_name ? ` ${out.solves_with_name} saved solve${out.solves_with_name === 1 ? '' : 's'} of these hands may still hold it in their files; delete them from the Solved hands list if that matters.` : ''}`;
        } catch (e) { manageNote.textContent = e.message; }
      }, 'Delete the name');
      actions.append(del);
    }
    if (d.merge && d.merge.kept_id === p.id) {
      const split = el('button', `Undo the last merge (split ${d.merge.absorbed_alias} out again)`, 'secondary small');
      split.type = 'button'; split.id = 'pp-split';
      split.onclick = async () => {
        try { await api('players/split', { id: p.id }); await openPlayer(p.id, true); $('pp-manage-note').textContent = 'Split back into two players.'; } catch (e) { manageNote.textContent = e.message; }
      };
      actions.append(split);
    }
    manage.append(actions, manageNote, confirm);

    const style = el('div', undefined, 'pp-section');
    style.id = 'pp-style-box';
    style.append(el('h3', 'Play against this player\'s style'));
    const styleBtn = el('button', 'Play against this player\'s style', 'primary small');
    styleBtn.type = 'button'; styleBtn.id = 'pp-play-style';
    const styleOut = el('div');
    styleOut.id = 'pp-style-out';
    const styleReason = el('p', undefined, 'fine');
    styleReason.id = 'pp-style-reason';
    if (p.is_bot) {
      styleBtn.disabled = true;
      styleReason.textContent = 'This is one of the lab\'s own bot styles: choose it from the opponent list on the Play tab instead.';
    } else if (!d.can_style.ok) {
      styleBtn.disabled = true;
      styleReason.textContent = d.can_style.reason;
    } else {
      styleReason.textContent = `Reads this player's measured rates over all ${s.hands} recorded hands into the bot's sliders by the rule shown when you choose it. It imitates the numbers, not the person.`;
    }
    styleBtn.onclick = () => previewStyle(p, styleOut);
    style.append(styleBtn, styleReason, styleOut);

    const defs = el('details', undefined, 'pres-table-box');
    defs.append(el('summary', 'How these are counted'), el('dl', undefined, 'pres-defs'));
    defs.querySelector('dl').append(...d.definitions.flatMap(x => [el('dt', x.name), el('dd', x.text)]),
      el('dt', `Style label thresholds (no label under ${d.thresholds.label_from} hands)`), ...d.thresholds.style_rules.map(r => el('dd', `${r.label}: ${r.rule}`)));
    const det = el('p', `Deterministic: same hands, same numbers. Digest ${d.digest}.`, 'fine pres-det');

    page.replaceChildren(head, chips, thin, stylePara, tiles,
      sectionOf('chart-box', `Net big blinds over this player's ${s.hands} hands`, chartBox, tableBox),
      sectionOf('positions-box', 'By position', positionWrap, splits),
      sectionOf('grid-box', 'Starting hands shown down (Hold\'em)', gridNote, gridWrap, gridRead),
      shownRangeSection(d),
      sectionOf('shown-box', 'Hands shown down, with the line taken', shownList),
      sectionOf('big-box', 'Biggest results (this player\'s own win or loss in the hand)', winsList),
      sectionOf('recent-box', 'Recent hands', recent), h2h, notes, manage, style, defs, det);
    PlayedHands.chart(d.series, chartBox, ctable);
    drawGrid(gridBox, gridRead, d.grid);
    setupH2h(d, pick, h2hBody);
  }

  // ---------- a range from the hands this player has shown ----------
  // Offered only with at least 30 shown-down Hold'em hands. The range is built by the server (players.shown_range) and is
  // editable here before it is sent to Range against range.
  function shownRangeSection(d) {
    const o = d.shown_range, p = d.player;
    const box = el('div');
    box.id = 'pp-sr';
    if (!o || !o.available) {
      const n = o ? o.shown_hands : 0;
      box.append(el('p', `A range from shown hands needs at least ${o ? o.min : 30} shown-down Hold'em hands. This player has ${n}.`, 'fine'));
      return sectionOf('sr-box', 'Start a range from the hands they have shown', box);
    }
    const group = select('pp-sr-group', 'Any position'), line = select('pp-sr-line', 'Any preflop line');
    for (const g of o.groups) if (g.n) group.append(new Option(`${g.label} (${g.n} shown)`, g.key));
    for (const l of o.lines) if (l.n) line.append(new Option(`${l.label} (${l.n} shown)`, l.key));
    group.setAttribute('aria-label', 'Position group');
    line.setAttribute('aria-label', 'Preflop line');
    const go = el('button', `Start ${p.name}'s range from the hands they have shown here`, 'secondary');
    go.type = 'button'; go.id = 'pp-sr-start';
    const out = el('div');
    out.id = 'pp-sr-out';
    out.hidden = true;
    const label = el('p', undefined, 'fine');
    label.id = 'pp-sr-label';
    const text = el('textarea');
    text.id = 'pp-sr-text'; text.rows = 3; text.spellcheck = false; text.setAttribute('aria-label', 'The range, editable');
    const status = el('p', undefined, 'fine');
    status.id = 'pp-sr-status';
    status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    const side = el('select');
    side.id = 'pp-sr-side'; side.setAttribute('aria-label', 'Send to');
    side.append(new Option('Range A', 'a'), new Option('Range B', 'b'));
    const send = el('button', 'Send to Range against range', 'secondary small');
    send.type = 'button'; send.id = 'pp-sr-send';
    const sendRow = el('div', undefined, 'buttons');
    sendRow.append(side, send);
    const hasEquity = Boolean(document.querySelector('#re-grid-a .hg-text input'));
    sendRow.hidden = !hasEquity;
    out.append(label, field('The range (edit it before using it)', text), status, sendRow);
    let parsed = null;
    const check = () => {
      try {
        parsed = HandGrid.parseRange(text.value);
        const n = Object.keys(parsed).length;
        status.textContent = n ? `${n} hand type${n === 1 ? '' : 's'}. ` + (status.dataset.basis || '') : 'The range is empty.';
        status.classList.remove('error');
        send.disabled = !n;
      } catch (e) { parsed = null; status.textContent = e.message; status.classList.add('error'); send.disabled = true; }
    };
    text.addEventListener('input', check);
    go.onclick = async () => {
      go.disabled = true;
      try {
        const r = await api('players/shown-range', { id: p.id, group: group.value || undefined, line: line.value || undefined });
        status.dataset.basis = `Basis: ${r.basis}. ${r.honest}`;
        label.textContent = r.label;
        text.value = HandGrid.formatRange(r.range);
        out.hidden = false;
        check();
      } catch (e) { out.hidden = false; label.textContent = e.message; text.value = ''; status.textContent = ''; }
      go.disabled = false;
    };
    send.onclick = () => {
      const input = document.querySelector(`#re-grid-${side.value} .hg-text input`);
      if (!input || !parsed) return;
      input.value = HandGrid.formatRange(parsed);
      input.dispatchEvent(new Event('change', { bubbles: true }));
      status.textContent = `Sent to range ${side.value.toUpperCase()} in Range against range (Solver tab). ` + (status.dataset.basis || '');
      if (window.SolverNav) window.SolverNav.open('equity');
    };
    const row = el('div', undefined, 'pp-filters');
    row.append(field('Position', group), field('Preflop line', line));
    box.append(el('p', `Weighted by how often each starting hand was shown, in comparable spots when at least ${o.spot_min} shown hands match (else all ${o.shown_hands} shown hands). Hands they folded are never seen, so this is narrower and stronger than their real range.`, 'fine'), row, go, out);
    return sectionOf('sr-box', 'Start a range from the hands they have shown', box);
  }

  let grids = [];
  function drawGrid(box, read, data) {
    const classes = data.classes;
    const label = name => (classes[name] ? `${name}: shown down ${classes[name].n} time${classes[name].n === 1 ? '' : 's'}, net ${bb(classes[name].net_bb)} bb${classes[name].n < 5 ? ' (a thin sample)' : ''}` : `${name}: never shown down in these hands`);
    const most = Math.max(1, ...Object.values(classes).map(c => c.n));
    const g = new HandGrid(box, { mode: 'view', label, onPick: name => { read.textContent = label(name); },
      paintCell: (name, value, cell) => {
        const c = classes[name];
        cell.style.background = '';
        let count = cell.querySelector('.pg-n');
        if (!count) { count = el('span', undefined, 'pg-n'); cell.append(count); }
        count.textContent = c ? String(c.n) : '';
        if (c) cell.style.background = `color-mix(in srgb, var(--accent) ${(c.n / most * 70 + 10).toFixed(0)}%, var(--panel2))`;
      } });
    const values = {};
    for (const name of HandGrid.CLASSES) if (classes[name]) values[name] = 1;
    g.setValues(values);
    g.root.addEventListener('focusin', e => { const c = e.target.closest('.hg-cell'); if (c) read.textContent = label(c.dataset.hand); });
    g.root.addEventListener('pointerover', e => { const c = e.target.closest('.hg-cell'); if (c && e.pointerType !== 'touch') read.textContent = label(c.dataset.hand); });
    grids = [g];
  }

  // ---------- head to head ----------
  async function setupH2h(d, pick, body) {
    const p = d.player;
    let others = [];
    try { others = (await api('players/pick', { exclude: p.id })).players; } catch (e) { /* the list stays short */ }
    pick.replaceChildren();
    if (!p.is_hero) pick.append(new Option('You (every name you played under)', 'hero'));
    for (const o of others) pick.append(new Option(`${o.name} (${o.source})`, String(o.id)));
    if (!pick.options.length) { body.replaceChildren(el('p', 'There is no one to compare with yet.', 'fine')); pick.disabled = true; return; }
    const run = async () => {
      body.replaceChildren(el('p', 'Counting…', 'fine'));
      try {
        const a = pick.value === 'hero' ? 'hero' : Number(pick.value);
        const out = await api('players/head-to-head', { a, b: p.id });
        renderH2h(out, body);
      } catch (e) { body.replaceChildren(el('p', e.message, 'fine')); }
    };
    pick.onchange = run;
    await run();
  }
  function renderH2h(h, body) {
    const t = h.tendencies;
    const tiles = el('div', undefined, 'lk-tiles');
    tiles.id = 'pp-h2h-tiles';
    tiles.append(PlayedHands.tile('Hands together', String(h.hands_together)), PlayedHands.tile(`Net for ${h.a.name}`, `${bb(h.net_bb_a)} bb`, `${h.counted_hands} of those hands counted`),
      PlayedHands.tile(`Net for ${h.b.name}`, `${bb(h.net_bb_b)} bb`),
      PlayedHands.tile(`${h.b.name}'s VPIP`, pct(t.vpip.pct), `${t.vpip.count} of ${t.vpip.hands}`), PlayedHands.tile(`${h.b.name}'s PFR`, pct(t.pfr.pct), `${t.pfr.count} of ${t.pfr.hands}`),
      PlayedHands.tile(`${h.b.name}'s aggression`, factor(t.aggression), `${t.aggression.bets_raises} bets and raises to ${t.aggression.calls} calls`),
      PlayedHands.tile(`${h.b.name} folds to a bet`, pct(t.fold_to_bet.pct), `${t.fold_to_bet.count} of ${t.fold_to_bet.hands}`));
    const defn = el('details', undefined, 'pres-table-box');
    defn.append(el('summary', 'How head-to-head is counted'), el('p', h.definition, 'fine'));
    body.replaceChildren(el('p', h.tendencies_note, 'fine'), tiles, defn, el('p', h.hands_together < 200 ? `Thin sample: ${h.hands_together} hands together.` : '', 'fine'));
  }

  // ---------- play against this style ----------
  async function previewStyle(p, out) {
    out.replaceChildren(el('p', 'Working it out…', 'fine'));
    try {
      const r = await api('players/style-bot', { id: p.id });
      if (!r.ok) { out.replaceChildren(el('p', r.reason, 'fine')); return; }
      const list = el('ul', undefined, 'pp-rules');
      list.id = 'pp-style-rules';
      for (const line of r.rules) list.append(el('li', line));
      const go = el('button', 'Seat this bot on the Play tab', 'primary small');
      go.type = 'button'; go.id = 'pp-style-go';
      go.onclick = () => seatStyle(r);
      out.replaceChildren(el('p', r.note, 'fine'), list, go);
      go.focus({ preventScroll: true });
    } catch (e) { out.replaceChildren(el('p', e.message, 'fine')); }
  }
  function seatStyle(r) {
    window.prefs.set(SETUP, { base: r.setup.base, sliders: r.setup.sliders });
    window.prefs.set(MODEL, { note: r.note, sliders: r.setup.sliders, name: r.name });
    state.open = false;
    show(null);
    if (window.openGame) window.openGame('nlhe', false);
    if (window.RingPlay && RingPlay.pick) RingPlay.pick(2);
    syncPlayNote();
  }
  // The Play tab says whose numbers the heads-up bot has, while its sliders are still the ones set here.
  function syncPlayNote() {
    let note = document.getElementById('play-modelled');
    const m = window.prefs.get(MODEL, null), cur = window.prefs.get(SETUP, null);
    const live = m && cur && cur.sliders && m.sliders && Object.keys(m.sliders).every(k => cur.sliders[k] === m.sliders[k]);
    if (!note) {
      const about = document.getElementById('opponent-about');
      if (!about) return;
      note = el('p', undefined, 'fine');
      note.id = 'play-modelled';
      about.insertAdjacentElement('afterend', note);
    }
    note.hidden = !live;
    note.textContent = live ? `${m.note} It applies to heads-up Hold'em (a Custom bot in the seat panel).` : '';
  }
  window.addEventListener('hashchange', syncPlayNote);
  syncPlayNote();

  // ---------- the player card of the replay viewer ----------
  let card = null, layer = null, lastLayout = null, selected = null;
  function buildCard() {
    if (card) return card;
    card = el('aside', undefined, 'seat-panel pcard');
    card.id = 'pcard';
    card.setAttribute('role', 'dialog');
    card.setAttribute('aria-label', 'Player card');
    card.hidden = true;
    const head = el('div', undefined, 'sp-head');
    const title = el('h3');
    title.id = 'pcard-title';
    const close = el('button', '×', 'secondary small');
    close.type = 'button'; close.id = 'pcard-close';
    close.setAttribute('aria-label', 'Close the player card');
    close.onclick = () => closeCard(true);
    head.append(title, close);
    const body = el('div');
    body.id = 'pcard-body';
    card.append(head, body);
    card.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); closeCard(true); } });
    document.body.append(card);
    return card;
  }
  function closeCard(focus) {
    if (!card || card.hidden) return;
    card.hidden = true;
    const was = selected;
    selected = null;
    paintSelected();
    if (focus && was !== null && layer) { const b = layer.querySelector(`[data-seat="${was}"]`); if (b) b.focus({ preventScroll: true }); }
  }
  function paintSelected() {
    if (!layer) return;
    for (const b of layer.children) b.classList.toggle('selected', selected !== null && Number(b.dataset.seat) === selected);
  }
  async function openCard(seat) {
    const cur = window.HandsUI && HandsUI.current();
    if (!cur) return;
    buildCard();
    selected = seat;
    paintSelected();
    $('pcard-title').textContent = 'Player card';
    $('pcard-body').replaceChildren(el('p', 'Loading…', 'fine'));
    card.hidden = false;
    try {
      const r = await api('players/card', { session: cur.session, id: cur.id, seat });
      if (selected !== seat) return;
      const body = $('pcard-body');
      if (!r.known) { body.replaceChildren(el('p', r.reason, 'fine')); return; }
      $('pcard-title').textContent = r.player.name;
      const list = el('dl');
      for (const [k, v] of [['Hands', `${r.hands}`], ['VPIP', `${pct(r.vpip.pct)} (${r.vpip.count} of ${r.vpip.hands})`], ['PFR', `${pct(r.pfr.pct)} (${r.pfr.count} of ${r.pfr.hands})`],
        ['Aggression', r.aggression_factor === null ? '—' : String(r.aggression_factor)], ['Style', r.style.label || 'no label yet'], ['bb/100', bb(r.bb_per_100)]]) {
        const box = el('div');
        box.append(el('dt', k), el('dd', v));
        list.append(box);
      }
      const more = el('button', 'Open the player page', 'secondary small');
      more.type = 'button'; more.id = 'pcard-open';
      more.onclick = () => { closeCard(); state.open = true; markSources('players'); $('played-panel').hidden = true; $('hand-list').hidden = true; if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); } $('hand-empty').hidden = true; openPlayer(r.player.id); };
      body.replaceChildren(list, ...(r.thin ? [el('p', `Thin sample: ${r.hands} hand${r.hands === 1 ? '' : 's'} (under ${r.thin_below}).`, 'fine')] : []),
        ...(!r.style.label ? [el('p', r.style.reason, 'fine')] : []), ...(r.note ? [el('p', `Note: ${r.note}`, 'fine')] : []), el('p', r.disclaimer, 'fine'), more);
    } catch (e) {
      $('pcard-body').replaceChildren(el('p', e.message, 'fine'));
    }
  }
  // Seat buttons over the replay table (only for a hand from the Played list: a library hand has no recorded players).
  function paintSeats(layout) {
    lastLayout = layout;
    const played = window.HandsUI && HandsUI.current() && !HandsUI.practising() && !$('played-bar').hidden;
    const seats = layout && played ? layout.seats : [];
    if (!layer) {
      layer = el('div', undefined, 'pl-seat-layer');
      layer.id = 'pl-seat-layer';
      layer.setAttribute('role', 'group');
      layer.setAttribute('aria-label', 'Players at this hand: choose one to see their numbers');
      $('ring').parentElement.append(layer);
    }
    layer.hidden = !seats.length;
    while (layer.children.length > seats.length) layer.lastChild.remove();
    seats.forEach((s, i) => {
      let b = layer.children[i];
      if (!b) {
        b = el('button', undefined, 'pl-seat-hit');
        b.type = 'button';
        b.onclick = () => openCard(Number(b.dataset.seat));
        layer.append(b);
      }
      b.dataset.seat = String(i);
      b.setAttribute('aria-label', `Seat ${i + 1}, ${s.name}: show this player's numbers`);
      b.title = `${s.name}: show this player's numbers`;
      b.style.left = s.plate.x + 'px'; b.style.top = s.plate.y + 'px'; b.style.width = s.plate.w + 'px'; b.style.height = s.plate.h + 'px';
    });
    paintSelected();
    if (!seats.length) closeCard();
  }
  if (window.HandsUI && HandsUI.listenToSeats) {
    HandsUI.listenToSeats(paintSeats);
    new MutationObserver(() => paintSeats(lastLayout)).observe($('played-bar'), { attributes: true, attributeFilter: ['hidden'] });
    new MutationObserver(() => { closeCard(); paintSeats(lastLayout); }).observe($('hand-title'), { childList: true, characterData: true, subtree: true });
  }

  window.PlayersUI = { open: openView, openPlayer: id => { state.open = true; markSources('players'); return openPlayer(id); }, close: () => closeAll(false), isOpen: () => state.open };
})();
