'use strict';
/* The tournament results page and the tournament history (the server side is tourneystore.py). A page over the Play tab with two views: the
   results of one event (finishing order and prizes, your stack by hand against the average with the level changes marked, your biggest
   hands, the hand you went out on) and the history (events played, in the money, average finish, return in play chips, by kind, game and
   structure). Everything shown was stored by the server; the page computes nothing but the drawing. Play chips only. textContent only. */
(function () {
  const fmt = n => Number(n).toLocaleString('en-US');
  const ordinal = n => { const s = ['th', 'st', 'nd', 'rd'], v = n % 100; return n + (s[(v - 20) % 10] || s[v] || s[0]); };
  const SVG = 'http://www.w3.org/2000/svg';
  const S = { open: false, view: 'history', id: null, opener: null };
  const styleLabel = key => ((catalog.profiles || []).find(p => p.key === key) || { label: key === 'custom' ? 'Custom' : key }).label;
  const cards = text => (text ? (text.match(/../g) || []).join(' ') : 'no cards');
  const signed = n => (n > 0 ? '+' : n < 0 ? '-' : '') + fmt(Math.abs(n));
  const page = () => document.getElementById('tourney-page');

  function close() {
    const box = page();
    if (!box) return;
    box.hidden = true;
    S.open = false;
    if (S.opener && document.contains(S.opener)) S.opener.focus({ preventScroll: true });
  }
  function frame(title) {
    const box = page();
    box.hidden = false;
    S.open = true;
    const head = el('div', undefined, 'tp-head');
    const h = el('h2', title);
    h.id = 'tp-title';
    const x = el('button', 'Close', 'secondary small');
    x.id = 'tp-close';
    x.type = 'button';
    x.onclick = close;
    const tabs = el('div', undefined, 'pills tp-tabs');
    tabs.setAttribute('role', 'group');
    tabs.setAttribute('aria-label', 'Results or history');
    const history = el('button', 'History', 'pill');
    history.id = 'tp-tab-history';
    history.type = 'button';
    history.setAttribute('aria-pressed', String(S.view === 'history'));
    history.onclick = () => openHistory();
    tabs.append(history);
    if (S.id) {
      const res = el('button', 'This event', 'pill');
      res.id = 'tp-tab-results';
      res.type = 'button';
      res.setAttribute('aria-pressed', String(S.view === 'results'));
      res.onclick = () => open(S.id);
      tabs.append(res);
    }
    head.append(h, tabs, x);
    const body = el('div', undefined, 'tp-body');
    body.id = 'tp-body';
    box.replaceChildren(head, body);
    box.setAttribute('aria-labelledby', 'tp-title');
    return body;
  }
  function remember() { S.opener = document.activeElement && document.activeElement !== document.body ? document.activeElement : S.opener; }

  // ---------- the results of one event ----------
  async function open(id) {
    remember();
    S.view = 'results';
    S.id = id;
    const body = frame('Tournament results');
    body.append(el('p', 'Loading…', 'fine'));
    let r;
    try {
      r = await api('tourney/results', { id });
    } catch (e) {
      body.replaceChildren(el('p', e.message, 'fine error'));
      return;
    }
    renderResults(body, r);
    document.getElementById('tp-close').focus({ preventScroll: true });
  }
  function renderResults(body, r) {
    document.getElementById('tp-title').textContent = `${r.game_name}: ${r.structure}`;
    const parts = [];
    const done = r.status === 'finished';
    const heroLine = r.hero_place ? `You finished ${ordinal(r.hero_place)} of ${fmt(r.field)}${r.hero_prize ? ` and won ${fmt(r.hero_prize)} play chips` : ' with no prize'}.` : 'You did not finish this event.';
    const lead = el('p', `${r.kind === 'sng' ? 'Sit-and-go' : 'Multi-table tournament'}, ${fmt(r.field)} players, buy-in ${fmt(r.buy_in)} play chips, prize pool ${fmt(r.pool)}. ${done ? heroLine : `Status: ${r.status}.`}`, 'tp-lead');
    lead.id = 'tp-lead';
    parts.push(lead);
    if (r.practice) parts.push(el('p', 'Practice: played with the cards up. This event is not counted in your tournament history or goals.', 'fine'));
    if (r.game_mix) {                                           // the saved mix as it was when the event began (editing or deleting it later changes nothing here)
      const own = g => `${g.name} (${g.hands || r.game_mix.n} hand${(g.hands || r.game_mix.n) === 1 ? '' : 's'})`;
      const line = el('p', `Your mix "${r.game_mix.name}" as it was then: ${r.game_mix.games.map(own).join(', then ')}; it changed game every N hands of the tournament.`, 'fine');
      line.id = 'tp-gamemix';
      parts.push(line);
    }

    // finishing order
    const order = el('table', undefined, 'tp-order');
    order.id = 'tp-order';
    const head = el('tr');
    ['Place', 'Player', 'Style', 'Prize', 'Out on'].forEach(h => head.append(el('th', h)));
    order.append(head);
    const list = r.field > 30 ? r.order.filter((o, i) => i < 20 || o.hero) : r.order;
    list.forEach(o => {
      const tr = el('tr');
      if (o.hero) tr.className = 'you';
      const place = o.place === null || o.place === undefined ? '' : `${ordinal(o.place)}${o.tied > 1 ? ' (tied)' : ''}`;
      const out = o.bust_step ? `hand ${o.bust_step}, level ${o.bust_level}` : (o.place === 1 ? 'won it' : '');
      const style = o.hero ? 'you' : `${o.style ? styleLabel(o.style) : ''}${o.tuned ? `, tuned by you to ${o.tuned}` : ''}`;
      [place, o.hero && o.name !== 'You' ? `${o.name} (you)` : o.name, style, o.prize ? fmt(o.prize) : '', out].forEach(v => tr.append(el('td', v)));
      order.append(tr);
    });
    parts.push(el('h3', 'Finishing order'), order);
    if (r.by_style && r.by_style.length) parts.push(el('h3', 'Results by style'), styleTable(r));
    if (list.length < r.order.length) parts.push(el('p', `The first 20 places and your own are shown of ${fmt(r.order.length)}.`, 'fine'));

    // the stack graph
    parts.push(el('h3', 'Your stack by hand'));
    if (r.points && r.points.length > 1) parts.push(graph(r));
    else parts.push(el('p', 'There are too few hands to draw a graph.', 'fine'));

    // the hands
    if (r.bust_hand) {
      parts.push(el('h3', 'The hand you went out on'), handLine(r.bust_hand, 'tp-bust'));
    }
    if (r.biggest && r.biggest.length) {
      const ul = el('ul', undefined, 'tp-hands');
      ul.id = 'tp-biggest';
      r.biggest.forEach(h => ul.append(handLine(h)));
      parts.push(el('h3', 'Your biggest hands'), ul);
    }
    if (r.hands && r.hands.length) {
      const d = el('details', undefined, 'tp-all');
      d.id = 'tp-all';
      d.append(el('summary', `All ${r.hands.length} of your hands`));
      const t = el('table', undefined, 'tp-order');
      const hh = el('tr');
      ['Hand', 'Level', 'Players left', 'Blinds', 'Cards', 'Result (chips)'].forEach(h => hh.append(el('th', h)));
      t.append(hh);
      r.hands.forEach(h => {
        const tr = el('tr');
        [String(h.seq), String(h.level), String(h.players_left), `${h.small_blind}/${h.big_blind}`, cards(h.hero_cards), signed(h.result_chips)].forEach(v => tr.append(el('td', v)));
        t.append(tr);
      });
      d.append(t);
      parts.push(d);
    }
    if (r.other_table_hands && r.other_table_hands.steps) {
      parts.push(el('p', `The other tables' hands (${fmt(r.other_table_hands.steps)} steps) are stored with the event in compact form.`, 'fine'));
    }
    parts.push(el('p', r.note || '', 'fine'));
    parts.push(el('p', 'Play chips only: there is no money in this game, and the other players were the built-in rule bots.', 'fine'));
    body.replaceChildren(...parts);
  }
  // How each style of bot did in this event: from the stored finishing order.
  function styleTable(r) {
    const t = el('table', undefined, 'tp-order');
    t.id = 'tp-by-style';
    const head = el('tr');
    ['Style', 'Bots', 'Average finish', 'Best finish', 'In the money', 'Prizes won'].forEach(h => head.append(el('th', h)));
    t.append(head);
    r.by_style.forEach(s => {
      const tr = el('tr');
      tr.dataset.style = s.style;
      [styleLabel(s.style), String(s.bots), String(s.avg_finish), ordinal(s.best), String(s.paid), s.prizes ? fmt(s.prizes) : '0'].forEach(v => tr.append(el('td', v)));
      t.append(tr);
    });
    const wrap = el('div');
    const tuned = r.order.filter(o => o.tuned).length;
    wrap.append(t, el('p', `Average finish is the mean place of that style's bots (1 is first)${r.mix_name ? `; the field was "${r.mix_name}"` : ''}.${tuned ? ` ${tuned} bot${tuned === 1 ? ' was' : 's were'} tuned from the seat panel during the event and counted under the style they started with.` : ''} A single event says little about a style: it is a few bots in one run of cards.`, 'fine'));
    return wrap;
  }
  function handLine(h, id) {
    const li = el(id ? 'p' : 'li', `Hand ${h.seq}, level ${h.level}, ${h.players_left} left, blinds ${h.small_blind}/${h.big_blind}: ${h.result_chips >= 0 ? 'won' : 'lost'} ${fmt(Math.abs(h.result_chips))} chips with ${cards(h.hero_cards)}${h.board ? `, board ${cards(h.board)}` : ''}${h.went_to_showdown ? ', to showdown' : ''}.`);
    if (id) li.id = id;
    return li;
  }
  function node(name, attrs, text) {
    const n = document.createElementNS(SVG, name);
    for (const [k, v] of Object.entries(attrs || {})) n.setAttribute(k, String(v));
    if (text !== undefined) n.textContent = text;
    return n;
  }
  function graph(r) {
    const W = 640, H = 240, L = 54, R = 12, T = 14, B = 34;
    const pts = r.points;
    const last = r.points[r.points.length - 1].step;
    const maxY = Math.max(1, ...pts.map(p => Math.max(p.hero_stack, p.average_stack)));
    const x = step => L + (step - 1) / Math.max(1, last - 1) * (W - L - R);
    const y = v => T + (1 - v / maxY) * (H - T - B);
    const svg = node('svg', { viewBox: `0 0 ${W} ${H}`, class: 'tp-graph', role: 'img', id: 'tp-graph' });
    svg.setAttribute('aria-label', `Your stack by hand against the average stack, over ${last} hands, with ${r.levels.length} blind levels marked. Your stack went from ${fmt(r.points[0].hero_stack)} to ${fmt(r.points[r.points.length - 1].hero_stack)}.`);
    svg.append(node('title', {}, 'Your stack by hand'));
    // level lines
    r.levels.forEach((lv, i) => {
      if (i === 0) return;
      svg.append(node('line', { x1: x(lv.step), x2: x(lv.step), y1: T, y2: H - B, class: 'tp-level' }));
      svg.append(node('text', { x: x(lv.step) + 2, y: T + 9, class: 'tp-level-text' }, `L${lv.level}`));
    });
    // axes
    svg.append(node('line', { x1: L, x2: L, y1: T, y2: H - B, class: 'tp-axis' }), node('line', { x1: L, x2: W - R, y1: H - B, y2: H - B, class: 'tp-axis' }));
    for (const f of [0, 0.5, 1]) {
      svg.append(node('text', { x: L - 6, y: y(maxY * f) + 4, class: 'tp-tick', 'text-anchor': 'end' }, fmt(Math.round(maxY * f))));
    }
    svg.append(node('text', { x: L, y: H - 10, class: 'tp-tick' }, 'hand 1'), node('text', { x: W - R, y: H - 10, class: 'tp-tick', 'text-anchor': 'end' }, `hand ${last}`));
    const line = (list, key, cls) => node('polyline', { points: list.map(p => `${x(p.step).toFixed(1)},${y(p[key]).toFixed(1)}`).join(' '), class: cls, fill: 'none' });
    svg.append(line(pts, 'average_stack', 'tp-avg'), line(pts, 'hero_stack', 'tp-hero'));
    svg.append(node('text', { x: L + 8, y: T + 10, class: 'tp-key tp-key-hero' }, 'Your stack (solid)'), node('text', { x: L + 8, y: T + 23, class: 'tp-key tp-key-avg' }, 'Average stack (dashed)'));
    const wrap = el('div', undefined, 'tp-graphbox');
    wrap.append(svg, el('p', 'Chips at the start of each of your hands. Vertical lines mark the start of a new blind level.', 'fine'));
    return wrap;
  }

  // ---------- the history ----------
  async function openHistory() {
    remember();
    S.view = 'history';
    const body = frame('Tournament history');
    body.append(el('p', 'Loading…', 'fine'));
    let h;
    try {
      h = await api('tourney/history', {});
    } catch (e) {
      body.replaceChildren(el('p', e.message, 'fine error'));
      return;
    }
    renderHistory(body, h);
    document.getElementById('tp-close').focus({ preventScroll: true });
  }
  function statRow(label, s) {
    const tr = el('tr');
    [label, String(s.count), `${s.cashes} (${s.itm_pct}%)`, String(s.wins), s.count ? `${s.avg_finish}` : '', s.count ? `${s.avg_finish_pct}%` : '', signed(s.net), s.buy_ins ? `${s.roi_pct}%` : ''].forEach(v => tr.append(el('td', v)));
    return tr;
  }
  function statTable(title, map, id) {
    const keys = Object.keys(map);
    if (!keys.length) return null;
    const t = el('table', undefined, 'tp-order');
    if (id) t.id = id;
    const head = el('tr');
    [title, 'Played', 'In the money', 'Wins', 'Average finish', 'Finish as share of field', 'Net play chips', 'Return'].forEach(v => head.append(el('th', v)));
    t.append(head);
    keys.forEach(k => t.append(statRow(k, map[k])));
    return t;
  }
  function renderHistory(body, h) {
    const parts = [];
    const total = h.stats.total;
    parts.push(el('p', total.count ? `${total.count} tournament${total.count === 1 ? '' : 's'} counted${h.unfinished ? `, ${h.unfinished} unfinished` : ''}${h.practice_finished ? `, ${h.practice_finished} practice (cards up) not counted` : ''}.` : `No finished tournaments yet.${h.unfinished ? ` ${h.unfinished} unfinished.` : ''}${h.practice_finished ? ` ${h.practice_finished} practice (cards up) not counted.` : ''}`, 'tp-lead'));
    if (total.count) {
      const grid = el('div', undefined, 'tp-stats');
      grid.id = 'tp-stats';
      const cell = (label, value) => { const d = el('div'); d.append(el('small', label), el('strong', value)); grid.append(d); };
      cell('Played', String(total.count));
      cell('In the money', `${total.cashes} (${total.itm_pct}%)`);
      cell('Wins', String(total.wins));
      cell('Average finish', String(total.avg_finish));
      cell('Return in play chips', `${total.roi_pct}%`);
      cell('Net play chips', signed(total.net));
      parts.push(grid);
      for (const [title, map, id] of [['Kind', h.stats.by_kind, 'tp-by-kind'], ['Game', h.stats.by_game, 'tp-by-game'], ['Structure', h.stats.by_structure, 'tp-by-structure'], ['Field mix', h.stats.by_mix, 'tp-by-mix']]) {
        const kinds = title === 'Kind' ? Object.fromEntries(Object.entries(map).map(([k, v]) => [k === 'sng' ? 'Sit-and-go' : 'Multi-table', v])) : map;
        const t = statTable(title, kinds, id);
        if (t) parts.push(el('h3', `By ${title.toLowerCase()}`), t);
      }
      if (total.count < 30) parts.push(el('p', `This is ${total.count} tournament${total.count === 1 ? '' : 's'}: results of so few events say more about luck than about skill.`, 'fine'));
    }
    if (h.recent.length) {
      const ul = el('ul', undefined, 'tourney-list tp-recent');
      ul.id = 'tp-recent';
      h.recent.forEach(e => {
        const li = el('li');
        const place = e.hero_place ? `${ordinal(e.hero_place)} of ${e.field}${e.hero_prize ? `, won ${fmt(e.hero_prize)}` : ''}` : e.status;
        li.title = e.game_mix ? `Mix as it was then: ${e.game_mix.games.map(g => g.name).join(', ')}` : '';
        li.append(el('span', `${(e.finished || e.started).slice(0, 10)}: ${e.game_name}, ${e.structure_name}, ${e.kind === 'sng' ? 'sit-and-go' : 'multi-table'}${e.mix_name ? `, ${e.mix_name}` : ''}: ${place}${e.practice ? ' (practice)' : ''}${e.status === 'abandoned' ? ' (abandoned)' : ''}`));
        if (e.status === 'finished') {
          const b = el('button', 'Open', 'secondary small');
          b.type = 'button';
          b.dataset.id = e.id;
          b.onclick = () => open(e.id);
          li.append(b);
        }
        ul.append(li);
      });
      parts.push(el('h3', 'Recent events'), ul);
    }
    parts.push(...h.definitions.map(d => el('p', d, 'fine')));
    parts.push(el('p', `Digest of these rows: ${h.digest}`, 'fine tp-digest'));
    body.replaceChildren(...parts);
  }

  document.addEventListener('keydown', e => { if (e.key === 'Escape' && S.open) close(); });
  window.TourneyResults = { open, openHistory, close, isOpen: () => S.open };
})();
