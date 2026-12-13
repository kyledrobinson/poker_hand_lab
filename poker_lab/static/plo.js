'use strict';
/* PLO river solver article (Solver tab): heads-up, pot-limit, four-card hands the user lists. It solves ONE river for
   the hands listed with the bet sizes chosen, and every result says so, with the exploitability reached.
   Also the "Open in the PLO river solver" link used by "Solve this hand" on the Hands tab.
   Page text is set with textContent only. */
(function () {
  const RANKS = '23456789TJQKA', SUITS = 'cdhs';
  // the page's name for each game in a sentence (the server's own names are in the picker)
  const SENTENCE = { plo: 'pot-limit Omaha', plo5: '5-card pot-limit Omaha', plo6: '6-card pot-limit Omaha',
    plo8: 'pot-limit Omaha Hi-Lo (PLO8)', bigo: 'Big O (5-card pot-limit Omaha Hi-Lo)' };
  const WORDS = { 4: 'four', 5: 'five', 6: 'six' };
  const SPARE = ['Jc', 'Td', '4c', '3d', '6s', '7h', 'Qs', 'Js', 'Th', '4s', '3c', '6d', '7c'];
  const FIRST_ROWS = 40;
  const PREF = 'plo.inputs';
  const DEFAULTS = {
    board: 'Kh 8h 2c 5d 9s', pot: '100', stack: '300',
    oop: 'KdKcQs7s\nAhJh4d3c\nQdQc9d9c\nJcTd9h6d\nAsAdKsQd\nTs9s7d6d',
    ip: 'AcAdQh5h\nKsJdTc3c\n9d9hAc4s\nAsKhQdJs\nJhJc8d7d\nTdTc6s6h',
    bets: ['0.33', '0.75'], raises: ['1'], maxr: '1',
  };
  const $r = id => document.getElementById(id);
  const root = $r('plo-river');
  if (!root || !window.SolverView || !window.OmahaCards) return;
  const { mk, pctText, chipText, evText, colorOf, actionName, verb } = window.SolverView;
  const { parseList, parseCards, cardsLine } = window.OmahaCards;
  const S = { res: null, trail: [], showAll: false, sortDir: -1, hero: {}, solving: false, noteHead: null,
    games: [{ key: 'plo', name: 'PLO (4 cards)', hole_cards: 4, hilo: false, hand_cap: 150 }], game: 'plo', lists: {} };
  const G = () => S.games.find(g => g.key === S.game) || S.games[0];
  const limit = () => G().hand_cap;
  // a game's own example lists: the 4-card ones, with spare cards added for 5 and 6 cards
  function exampleLists(key) {
    const n = (S.games.find(g => g.key === key) || { hole_cards: 4 }).hole_cards;
    const board = new Set(DEFAULTS.board.split(' '));
    const grow = (text, shift) => text.split('\n').map((h, line) => {
      const have = new Set(h.match(/../g) || []);
      let out = h;
      for (let k = 0; k < SPARE.length; k++) {
        const c = SPARE[(k + line * 2 + shift) % SPARE.length]; if (out.length >= 2 * n) break; if (!have.has(c) && !board.has(c)) { out += c; have.add(c); } }
      return out;
    }).join('\n');
    return { oop: grow(DEFAULTS.oop, 0), ip: grow(DEFAULTS.ip, 5) };
  }

  const cardInt = c => RANKS.indexOf(c[0]) * 4 + SUITS.indexOf(c[1]);
  const labelOf = cards => [...cards].sort((a, b) => cardInt(b) - cardInt(a)).join('');
  const splitLabel = label => label.match(/../g);

  // ---------- inputs ----------
  const betPills = () => [...$r('plo-bets').querySelectorAll('.pill')];
  const raisePills = () => [...$r('plo-raises').querySelectorAll('.pill')];
  const pressed = p => p.getAttribute('aria-pressed') === 'true';
  function readControls() {
    return {
      board: $r('plo-board').value, pot: $r('plo-pot').value, stack: $r('plo-stack').value,
      oop: $r('plo-list-oop').value, ip: $r('plo-list-ip').value, game: S.game, lists: S.lists,
      bets: betPills().filter(pressed).map(p => p.dataset.size), raises: raisePills().filter(pressed).map(p => p.dataset.raise),
      maxr: $r('plo-maxr').value,
    };
  }
  function applyControls(v) {
    $r('plo-board').value = v.board; $r('plo-pot').value = v.pot; $r('plo-stack').value = v.stack;
    $r('plo-list-oop').value = v.oop; $r('plo-list-ip').value = v.ip;
    if (v.lists && typeof v.lists === 'object') S.lists = v.lists;
    if (typeof v.game === 'string') S.game = v.game;
    S.lists[S.game] = { oop: v.oop, ip: v.ip };
    for (const p of betPills()) p.setAttribute('aria-pressed', String(v.bets.includes(p.dataset.size)));
    for (const p of raisePills()) p.setAttribute('aria-pressed', String(v.raises.includes(p.dataset.raise)));
    $r('plo-maxr').value = ['0', '1', '2'].includes(v.maxr) ? v.maxr : '1';
    syncRaiseState();
  }
  function saved() {
    const v = window.prefs ? window.prefs.get(PREF, null) : null;
    const ok = v && typeof v === 'object' && Array.isArray(v.bets) && Array.isArray(v.raises) &&
      ['board', 'pot', 'stack', 'oop', 'ip', 'maxr'].every(k => typeof v[k] === 'string');
    return ok ? v : null;
  }
  const persist = () => { if (window.prefs) window.prefs.set(PREF, readControls()); };
  function syncRaiseState() {
    const off = $r('plo-maxr').value === '0';
    for (const p of raisePills()) p.disabled = off;
    $r('plo-raises').classList.toggle('off', off);
  }
  const setError = text => { $r('plo-error').textContent = text || ''; };

  // what is typed in a list, after the board cards are removed: { rows, dropped } or { error }
  function listInfo(side, blocked) {
    const text = $r(`plo-list-${side}`).value;
    if (!text.trim()) return { rows: [], dropped: 0 };
    const p = parseList(text, G().hole_cards);
    if (p.error) return { error: p.error };
    const rows = p.rows.filter(r => !r.cards.some(c => blocked.has(c)));
    return { rows, dropped: p.rows.length - rows.length };
  }
  function refreshCounts() {
    const b = SolverView.parseBoard($r('plo-board').value, 5);
    const msg = $r('plo-board-msg'), input = $r('plo-board');
    if (b.error) { msg.textContent = b.error; msg.classList.add('error'); input.setAttribute('aria-invalid', 'true'); }
    else { msg.textContent = `Board: ${b.cards.join(' ')}`; msg.classList.remove('error'); input.removeAttribute('aria-invalid'); }
    const blocked = new Set(b.cards || []);
    for (const side of ['oop', 'ip']) {
      const info = listInfo(side, blocked), line = $r(`plo-count-${side}`), area = $r(`plo-list-${side}`);
      if (info.error) { line.textContent = info.error; line.classList.add('over'); area.setAttribute('aria-invalid', 'true'); continue; }
      area.removeAttribute('aria-invalid');
      const n = info.rows.length, over = n > limit();
      line.classList.toggle('over', over);
      line.textContent = !n ? 'No hands listed.'
        : `${n} hand${n === 1 ? '' : 's'} (limit ${limit()}).${over ? ` Too many: drop ${n - limit()}.` : ''}` +
          `${info.dropped ? ` ${info.dropped} left out because they use a board card.` : ''}`;
    }
    return b;
  }
  let boardAtPrefill = null;
  function onInputs() {
    S.lists[S.game] = { oop: $r('plo-list-oop').value, ip: $r('plo-list-ip').value };
    refreshCounts();
    persist();
    if (S.res) $r('plo-stale').hidden = false;
    if (boardAtPrefill !== null && $r('plo-board').value !== boardAtPrefill) clearPrefill();
  }
  function clearPrefill() { boardAtPrefill = null; S.hero = {}; $r('plo-prefill').hidden = true; }

  function body() {
    const v = readControls();
    const b = SolverView.parseBoard(v.board, 5);
    if (b.error) return { error: b.error };
    const pot = Number(v.pot), stack = Number(v.stack);
    if (!(pot > 0) || !isFinite(pot)) return { error: 'Enter a pot above 0.' };
    if (!(stack > 0) || !isFinite(stack)) return { error: 'Enter an effective stack above 0.' };
    const blocked = new Set(b.cards);
    for (const [side, label] of [['oop', 'out-of-position'], ['ip', 'in-position']]) {
      const info = listInfo(side, blocked);
      if (info.error) return { error: `The ${label} list: ${info.error}` };
      if (!info.rows.length) return { error: `The ${label} list has no hands left. Type some ${WORDS[G().hole_cards]}-card hands, or use the list helper.` };
      if (info.rows.length > limit()) return { error: `The ${label} list has ${info.rows.length} hands; the limit is ${limit()}. Narrow it (keep the hands you think matter most).` };
    }
    if ($r('plo-keep').checked && !(Number($r('plo-keep-bb').value) > 0)) return { error: 'Enter a big blind above 0 to keep this solve.' };
    if (!v.bets.length) return { error: 'Pick at least one bet size.' };
    if (v.maxr !== '0' && !v.raises.length) return { error: 'Pick a raise size, or set raises allowed to 0.' };
    return {
      data: {
        game: S.game, board: b.cards.join(' '), pot, stack, oop: v.oop, ip: v.ip,
        bet_sizes: v.bets.filter(s => s !== 'allin').map(Number), bet_allin: v.bets.includes('allin'),
        raise_sizes: v.raises.filter(s => s !== 'allin').map(Number), raise_allin: v.raises.includes('allin'), max_raises: Number(v.maxr),
        ...($r('plo-keep').checked ? { keep_bb: Number($r('plo-keep-bb').value) } : {}),
      },
    };
  }

  async function solve(event) {
    event.preventDefault();
    if (S.solving) return;
    setError('');
    const request = body();
    if (request.error) { setError(request.error); return; }
    S.solving = true;
    const button = $r('plo-solve'), timer = $r('plo-timer'), started = performance.now();
    button.disabled = true;
    button.textContent = 'Solving…';
    $r('plo-form').setAttribute('aria-busy', 'true');
    const tick = () => { timer.textContent = `Solving… ${((performance.now() - started) / 1000).toFixed(1)} s (stops at 20 s)`; };
    tick();
    const ticker = setInterval(tick, 200);
    try {
      const out = await api('plo/river', request.data);
      S.res = out;
      S.trail = [{ id: 0, via: null }];
      S.showAll = false;
      $r('plo-stale').hidden = true;
      $r('plo-out').hidden = false;
      timer.textContent = `Solved in ${out.seconds} s.`;
      renderAll();
      if (S.res.kept) loadKept();
      persist();
    } catch (e) {
      setError(e.message);
      timer.textContent = '';
    } finally {
      clearInterval(ticker);
      S.solving = false;
      button.disabled = false;
      button.textContent = 'Solve';
      $r('plo-form').removeAttribute('aria-busy');
    }
  }

  // ---------- results ----------
  const current = () => S.res.nodes[S.trail[S.trail.length - 1].id];
  function renderAll() {
    const res = S.res, e = res.exploitability;
    const sentence = SENTENCE[res.game] || res.game_name;
    $r('plo-honest').textContent =
      `Solved this ${sentence} river for the hands listed and these bet sizes. Exploitable for at most ${+e.pct_pot.toFixed(2)}% of the pot (${+e.chips.toFixed(2)} chips) after ${res.iterations.toLocaleString('en-US')} iterations` +
      `${res.stopped === 'time' ? ', when it stopped at the 20 s time limit, short of the 0.5% target' : ''}. ` +
      'The hands are your assumptions, and this is not a solution of Omaha.' +
      (res.hilo ? ' Half the pot goes to the best high hand and half to the best eight-or-better low (split on ties); when no low qualifies the high hand takes it all.' : '');
    const dropped = res.dropped.oop + res.dropped.ip;
    $r('plo-detail').textContent =
      `Board ${res.board.join(' ')}, pot ${chipText(res.pot)}, stack ${chipText(res.stack)}. ${res.combos.oop} out-of-position and ${res.combos.ip} in-position hands` +
      `${dropped ? ` (${dropped} listed hand${dropped === 1 ? ' was' : 's were'} left out for using a board card)` : ''}, ` +
      `${res.tree.decision_nodes} decision points, solved in ${res.seconds} s. Average value: out of position ${evText(res.values.oop)}, in position ${evText(res.values.ip)} ` +
      `(they add up to the pot). Showdowns use an ${res.showdown}: every pair of hands is checked for shared cards and ranked exactly${res.hilo ? ', high and low' : ''}. ` +
      'EV is the chips a hand expects to collect from the pot (the starting pot included) minus what it still has to put in from this point.';
    renderNode();
  }
  function focusTitle() { const t = $r('plo-node-title'); t.tabIndex = -1; t.focus({ preventScroll: true }); }
  function renderCrumbs() {
    const nav = $r('plo-crumbs');
    const items = S.trail.map((step, i) => {
      const last = i === S.trail.length - 1;
      const label = i === 0 ? 'Start' : step.via;
      if (last) { const s = mk('span', label, 'rv-crumb here'); s.setAttribute('aria-current', 'step'); return s; }
      const b = mk('button', label, 'rv-crumb');
      b.type = 'button';
      b.onclick = () => { S.trail = S.trail.slice(0, i + 1); renderNode(); b.blur(); focusTitle(); };
      return b;
    });
    nav.replaceChildren(...items.flatMap((x, i) => (i ? [mk('span', '›', 'rv-sep'), x] : [x])));
  }
  function limitText(node) {
    const res = S.res, p = node.player, c = node.committed;
    const facing = c[1 - p] - c[p];
    const stackNote = node.pot_limit_to >= res.stack ? ` (that is the whole stack, ${chipText(res.stack)})` : '';
    if (facing <= 0) {
      return `Pot-limit: a bet here can be at most the pot, ${chipText(node.pot)}${node.pot_limit_to >= res.stack ? `, but the stack is ${chipText(res.stack)}` : ''}.`;
    }
    return `Pot-limit: facing a bet of ${chipText(facing)}, a raise can go up to ${chipText(node.pot_limit_to)} in total ` +
      `(call ${chipText(facing)}, then raise by the pot after calling, ${chipText(node.pot + facing)})${stackNote}.`;
  }
  function renderNode() {
    const res = S.res, node = current(), p = node.player, who = res.players[p];
    renderCrumbs();
    $r('plo-node-title').textContent = `${who} to act · pot ${chipText(node.pot)}` + (node.freq ? ` · reached ${pctText(node.reach, node.reach < 0.1 ? 1 : 0)} of the time` : '');
    $r('plo-limit').textContent = limitText(node);
    const bar = $r('plo-bar'), list = $r('plo-actions');
    if (!node.freq) {
      bar.replaceChildren(); bar.setAttribute('aria-label', 'This line is never reached');
      list.replaceChildren(mk('li', 'With these strategies this line is never played, so there is nothing to show here. Go back and pick another action.', 'fine'));
    } else {
      bar.setAttribute('aria-label', node.actions.map((a, i) => `${a.label} ${pctText(node.freq[i])}`).join(', '));
      bar.replaceChildren(...node.actions.map((a, i) => {
        const seg = mk('span', node.freq[i] >= 0.12 ? `${a.label} ${pctText(node.freq[i])}` : '', 'rv-seg');
        seg.style.flexGrow = String(Math.max(node.freq[i], 0.0001));
        seg.style.background = colorOf(node, i);
        seg.hidden = node.freq[i] < 0.0005;
        return seg;
      }));
      list.replaceChildren(...node.actions.map((a, i) => {
        const child = node.children[i], li = mk('li');
        const sw = mk('span', undefined, 'rv-swatch');
        sw.style.background = colorOf(node, i);
        const text = `${actionName(a)}: ${pctText(node.freq[i], node.freq[i] > 0 && node.freq[i] < 0.01 ? 1 : 0)} of the time`;
        if (child.node !== undefined) {
          const b = mk('button', undefined, 'rv-act');
          b.type = 'button';
          b.append(sw, mk('span', text), mk('span', 'Step in ›', 'rv-go'));
          b.onclick = () => { S.trail.push({ id: child.node, via: `${who}: ${a.label}` }); renderNode(); focusTitle(); };
          li.append(b);
        } else {
          const box = mk('span', undefined, 'rv-act end');
          box.append(sw, mk('span', text), mk('span', child.end === 'fold' ? 'The hand ends here' : 'Showdown, the hand ends', 'rv-go'));
          li.append(box);
        }
        return li;
      }));
    }
    renderTable(node);
    renderHero();
  }

  function renderTable(node) {
    const res = S.res, p = node.player, table = $r('plo-table'), more = $r('plo-more');
    $r('plo-table-title').textContent = `Strategy by hand: ${res.players[p].toLowerCase()}`;
    if (!node.freq) { table.replaceChildren(); more.hidden = true; return; }
    const rows = [];
    res.hands[p].forEach((h, i) => { if (node.weight[i] > 0 && node.strategy[i]) rows.push(i); });
    rows.sort((a, b) => S.sortDir * (node.ev[a] - node.ev[b]) || a - b);
    const shown = S.showAll ? rows : rows.slice(0, FIRST_ROWS);
    const head = mk('tr');
    head.append(mk('th', 'Hand'), mk('th', 'Shape'), mk('th', 'Made on this board'), ...(res.hilo ? [mk('th', 'Low')] : []), mk('th', 'Share'), ...node.actions.map(a => mk('th', a.label)));
    const evh = mk('th');
    evh.setAttribute('aria-sort', S.sortDir < 0 ? 'descending' : 'ascending');
    const sortButton = mk('button', `EV ${S.sortDir < 0 ? '▼' : '▲'}`, 'rv-sort');
    sortButton.type = 'button';
    sortButton.title = 'Sort by EV';
    sortButton.onclick = () => { S.sortDir = -S.sortDir; renderTable(current()); const b = $r('plo-table').querySelector('.rv-sort'); if (b) b.focus(); };
    evh.append(sortButton);
    head.append(evh);
    const thead = mk('thead');
    thead.append(head);
    const tbody = mk('tbody');
    for (const i of shown) {
      const tr = mk('tr');
      const hand = mk('th');
      hand.append(cardsLine(res.cards[p][i]));
      hand.title = res.hands[p][i];
      tr.append(hand, mk('td', res.classes[p][i].split(' ')[1].toUpperCase()), mk('td', res.categories[p][i]),
        ...(res.hilo ? [mk('td', res.lows[p][i])] : []), mk('td', pctText(node.weight[i], node.weight[i] < 0.01 ? 1 : 0)));
      node.actions.forEach((a, k) => {
        const td = mk('td', pctText(node.strategy[i][k]));
        td.style.setProperty('--f', String(node.strategy[i][k]));
        td.className = 'rv-freq';
        tr.append(td);
      });
      tr.append(mk('td', evText(node.ev[i])));
      tbody.append(tr);
    }
    table.replaceChildren(thead, tbody);
    more.hidden = rows.length <= FIRST_ROWS;
    more.textContent = S.showAll ? `Show the top ${FIRST_ROWS} only` : `Show all ${rows.length} hands`;
  }
  $r('plo-more').addEventListener('click', () => { S.showAll = !S.showAll; renderTable(current()); });

  // ---------- the players' actual hands (from a replayed hand) ----------
  function renderHero() {
    const box = $r('plo-hero');
    const known = ['oop', 'ip'].filter(s => S.hero[s]);
    if (!known.length || !S.res) { box.hidden = true; box.replaceChildren(); return; }
    const res = S.res, items = [];
    for (const side of known) {
      const hero = S.hero[side], p = side === 'oop' ? 0 : 1, label = labelOf(hero.cards);
      const i = res.hands[p].indexOf(label);
      const who = `${hero.name} (${res.players[p].toLowerCase()})`;
      if (i < 0) { items.push({ text: `${hero.cards.join(' ')} for ${who} is not in the list you entered (or uses a board card), so there is no strategy to show for it.` }); continue; }
      const queue = [{ id: 0, path: [] }];
      while (queue.length) {
        const { id, path } = queue.shift(), node = res.nodes[id];
        if (node.player === p) {
          if (!node.freq || !(node.weight[i] > 0)) continue;
          const parts = node.actions.map((a, k) => [a, node.strategy[i][k]]).filter(([, f]) => f >= 0.005)
            .sort((x, y) => y[1] - x[1]).map(([a, f]) => `${verb(a)} ${pctText(f)} of the time`);
          items.push({ text: `${path.length ? `After ${path.join(', then ')}` : 'At the first decision'}, with ${hero.cards.join(' ')} the solved strategy for ${who} ${parts.join(', ')}.`, id });
          continue;
        }
        node.children.forEach((c, k) => {
          if (c.node !== undefined && node.freq && node.freq[k] > 0.0005) queue.push({ id: c.node, path: [...path, `${res.players[node.player].toLowerCase()} ${verb(node.actions[k]).replace(/ \(.*\)/, '')}`] });
        });
      }
    }
    box.replaceChildren(mk('h3', 'With the actual hand'));
    const ul = mk('ul', undefined, 'rv-hero-list');
    for (const it of items) {
      const li = mk('li', it.text);
      if (it.id !== undefined) {
        const b = mk('button', 'Go to this decision', 'secondary rv-jump');
        b.type = 'button';
        b.onclick = () => jumpTo(it.id);
        li.append(' ', b);
      }
      ul.append(li);
    }
    box.append(ul, mk('p', 'These are the solver\'s numbers for the hands you listed. The other player\'s hands are your assumption, so this is not what anyone should have done.', 'fine'));
    box.hidden = false;
  }
  function jumpTo(id) {
    const find = (nodeId, trail) => {
      if (nodeId === id) return trail;
      const node = S.res.nodes[nodeId];
      for (let k = 0; k < node.children.length; k++) {
        const c = node.children[k];
        if (c.node === undefined) continue;
        const hit = find(c.node, [...trail, { id: c.node, via: `${S.res.players[node.player]}: ${node.actions[k].label}` }]);
        if (hit) return hit;
      }
      return null;
    };
    const trail = find(0, [{ id: 0, via: null }]);
    if (!trail) return;
    S.trail = trail;
    renderNode();
    focusTitle();
  }

  // ---------- kept solves (for Drills) ----------
  async function loadKept() {
    let out;
    try { out = await api('plo/saved', {}); } catch (e) { return; }
    const ul = $r('plo-kept');
    $r('plo-kept-box').hidden = !out.solves.length;
    ul.replaceChildren(...out.solves.map(m => {
      const li = mk('li', undefined, 'sh-solve');
      li.append(mk('span', `${m.title} · ${m.hands.oop} v ${m.hands.ip} hands · ${(+m.exploitability_pct).toFixed(2)}% of the pot · big blind ${m.bb}`, 'sh-solve-text'));
      const del = mk('button', 'Delete', 'secondary small');
      del.type = 'button';
      del.onclick = async () => { try { await api('plo/saved-delete', { id: m.id }); } catch (e) { /* gone already */ } loadKept(); };
      li.append(del);
      return li;
    }));
  }

  // ---------- game picker ----------
  function describeGame() {
    const g = G();
    $r('plo-game-msg').textContent = `${g.name}: ${g.hole_cards} hole cards, use exactly two with three board cards` +
      `${g.hilo ? '; the pot is split between the best high hand and the best eight-or-better low' : '; high hand only'}. Up to ${g.hand_cap} hands per player.`;
    const k = g.hole_cards - 1;
    $r('plo-h-cards').placeholder = k === 1 ? 'As' : k === 2 ? 'As Ks' : 'As Ks Qs';
    $r('plo-h-top').max = String(g.hand_cap);
  }
  function setGame(key) {
    if (!S.games.some(g => g.key === key)) key = 'plo';
    S.lists[S.game] = { oop: $r('plo-list-oop').value, ip: $r('plo-list-ip').value };
    S.game = key;
    $r('plo-game').value = key;
    const l = S.lists[key] || exampleLists(key);
    S.lists[key] = l;
    $r('plo-list-oop').value = l.oop; $r('plo-list-ip').value = l.ip;
    S.res = null; S.hero = {};
    $r('plo-out').hidden = true;
    $r('plo-stale').hidden = true;
    describeGame();
    refreshCounts();
    persist();
  }
  async function loadGames() {
    try {
      const out = await api('plo/games', {});
      if (Array.isArray(out.games) && out.games.length) S.games = out.games;
    } catch (e) { /* keep the four-card game only */ }
    const sel = $r('plo-game');
    sel.replaceChildren(...S.games.map(g => { const o = mk('option', g.name); o.value = g.key; return o; }));
    if (!S.games.some(g => g.key === S.game)) S.game = 'plo';
    sel.value = S.game;
    describeGame();
    refreshCounts();
  }

  // ---------- list helper ----------
  function syncHelper() {
    const kind = $r('plo-h-kind').value;
    $r('plo-h-cards-box').hidden = kind !== 'contains';
    $r('plo-h-pool-box').hidden = kind !== 'top';
    $r('plo-h-cat-box').hidden = kind !== 'made';
  }
  async function runHelper() {
    const msg = $r('plo-h-msg'), button = $r('plo-h-go');
    msg.textContent = ''; msg.classList.remove('error');
    const b = SolverView.parseBoard($r('plo-board').value, 5);
    const fail = text => { msg.textContent = text; msg.classList.add('error'); };
    if (b.error) { fail(`Set a valid river board first. ${b.error}`); return; }
    const kind = $r('plo-h-kind').value, topText = $r('plo-h-top').value.trim();
    const top = topText === '' ? null : Number(topText);
    if (top !== null && !(Number.isInteger(top) && top >= 1 && top <= limit())) { fail(`"Keep the best" must be a whole number from 1 to ${limit()}.`); return; }
    const data = { board: b.cards.join(' '), kind, top, game: S.game };
    if (kind === 'contains') {
      const p = parseCards($r('plo-h-cards').value, 'cards');
      if (p.error) { fail(p.error); return; }
      const most = G().hole_cards - 1;
      if (p.cards.length < 1 || p.cards.length > most) { fail(`Give one to ${most} cards that the hands must contain.`); return; }
      data.cards = p.cards.join(' ');
    } else if (kind === 'made') {
      data.category = $r('plo-h-cat').value;
    } else if (kind === 'top') {
      if (top === null) { fail('Say how many hands to keep.'); return; }
      if (!$r('plo-h-pool').value.trim()) { fail('Paste a list of hands, one per line.'); return; }
      data.pool = $r('plo-h-pool').value;
    }
    button.disabled = true;
    try {
      const out = await api('plo/range', data);
      $r(`plo-list-${$r('plo-h-side').value}`).value = out.text;
      const total = typeof out.total === 'number' && out.total !== out.kept ? ` (${out.total} hands match in all)` : '';
      msg.textContent = `Filled the list with ${out.kept} hand${out.kept === 1 ? '' : 's'}${total}. ${out.note}`;
      onInputs();
    } catch (e) { fail(e.message); } finally { button.disabled = false; }
  }

  // ---------- Hands tab hook (used by Solve this hand) ----------
  function spotFrom(out) {
    const game = out && out.record ? out.record.variant : null;
    if (!game || !['plo', 'plo5', 'plo6', 'plo8', 'bigo'].includes(game)) return null;
    const holeN = { plo: 4, plo5: 5, plo6: 6, plo8: 4, bigo: 5 }[game];
    const frame = out.frames.find(f => f.board.length === 5);
    if (!frame) return null;
    const live = frame.players.map((p, index) => ({ ...p, index })).filter(p => !p.folded);
    if (live.length !== 2) return null;
    if (Math.min(live[0].stack, live[1].stack) <= 0) return null;
    const headsUp = frame.players.length === 2;
    const oop = headsUp ? live.find(p => p.index === 1) : live[0];
    const ip = oop === live[0] ? live[1] : live[0];
    const known = p => (Array.isArray(p.cards) && p.cards.length === holeN && !p.cards.some(c => c.includes('?')) ? p.cards : null);
    return {
      game, title: out.record.title, board: frame.board, pot: frame.pot, stack: Math.min(live[0].stack, live[1].stack),
      oop: { name: oop.name, position: oop.position, cards: known(oop) }, ip: { name: ip.name, position: ip.position, cards: known(ip) },
    };
  }
  function prefill(spot) {
    if (spot.game && spot.game !== S.game) { setGame(spot.game); }
    S.hero = {};
    const lists = {};
    for (const side of ['oop', 'ip']) {
      const cards = spot[side].cards;
      if (cards) S.hero[side] = { cards, name: spot[side].name };
      lists[side] = cards ? labelOf(cards) : '';
    }
    applyControls({ board: spot.board.join(' '), pot: String(spot.pot), stack: String(spot.stack), oop: lists.oop, ip: lists.ip,
      bets: DEFAULTS.bets, raises: DEFAULTS.raises, maxr: DEFAULTS.maxr });
    boardAtPrefill = $r('plo-board').value;
    S.res = null;
    $r('plo-out').hidden = true;
    $r('plo-timer').textContent = '';
    setError('');
    const heroText = ['oop', 'ip'].filter(s => S.hero[s]).map(s => `${S.hero[s].name} held ${S.hero[s].cards.join(' ')}`).join('; ');
    const missing = ['oop', 'ip'].filter(s => !spot[s].cards).map(s => spot[s].name);
    const note = $r('plo-prefill');
    note.replaceChildren(
      mk('strong', `From the hand "${spot.title}": `),
      `${spot.oop.name} (${spot.oop.position}) is out of position and ${spot.ip.name} (${spot.ip.position}) is in position; pot ${chipText(spot.pot)} at the start of the river, effective stack ${chipText(spot.stack)}. `,
      heroText ? `${heroText}. ` : '',
      missing.length ? `The cards of ${missing.join(' and ')} are not known, so that list is empty. ` : '',
      mk('strong', 'Each list starts as only the cards the player actually held. There is no range model for Omaha here, so add the other hands you think each player could have (or use the list helper) before solving.'));
    note.hidden = false;
    refreshCounts();
    persist();
    if (window.SolverNav) SolverNav.open('plo-river'); else location.hash = '#solver-tab/plo-river';
    requestAnimationFrame(() => root.scrollIntoView({ block: 'start' }));
  }
  /** The Omaha range builder sends the hands of one range (text lines, already without the board's cards) for one side. */
  function fromRange(o) {
    if (o.game && o.game !== S.game) setGame(o.game);
    const side = o.side === 'ip' ? 'ip' : 'oop';
    S.hero = {};
    $r('plo-board').value = o.board || '';
    $r(`plo-list-${side}`).value = o.hands || '';
    S.lists[S.game] = { oop: $r('plo-list-oop').value, ip: $r('plo-list-ip').value };
    S.res = null;
    $r('plo-out').hidden = true;
    setError('');
    const note = $r('plo-prefill');
    note.replaceChildren(mk('strong', 'From the Omaha range builder: '),
      `the ${side === 'oop' ? 'out-of-position' : 'in-position'} list now holds the ${o.count} hands of the range "${o.text}" (hands that use a board card are left out). ` +
      'Fill the other list, set the pot and the stack, then solve. The solve is only as good as the hands you list.');
    note.hidden = false;
    boardAtPrefill = $r('plo-board').value;
    refreshCounts();
    persist();
    if (window.SolverNav) SolverNav.open('plo-river'); else location.hash = '#solver-tab/plo-river';
    requestAnimationFrame(() => root.scrollIntoView({ block: 'start' }));
  }
  window.PloRiverUI = { spotFrom, prefill, fromRange };

  // ---------- setup ----------
  applyControls(saved() || DEFAULTS);
  refreshCounts();
  loadGames();
  loadKept();
  $r('plo-game').addEventListener('change', () => setGame($r('plo-game').value));
  for (const id of ['plo-board', 'plo-pot', 'plo-stack', 'plo-list-oop', 'plo-list-ip']) $r(id).addEventListener('input', onInputs);
  $r('plo-maxr').addEventListener('change', () => { syncRaiseState(); onInputs(); });
  $r('plo-bets').addEventListener('click', e => {
    const pill = e.target.closest('.pill');
    if (!pill) return;
    const on = pressed(pill), count = betPills().filter(pressed).length;
    if (!on && count >= 3) { setError('Pick at most 3 bet sizes.'); return; }
    if (on && count <= 1) { setError('Keep at least one bet size.'); return; }
    setError('');
    pill.setAttribute('aria-pressed', String(!on));
    onInputs();
  });
  $r('plo-raises').addEventListener('click', e => {
    const pill = e.target.closest('.pill');
    if (!pill || pill.disabled) return;
    setError('');
    const on = pressed(pill);
    if (!on && pill.dataset.raise !== 'allin' && raisePills().filter(q => pressed(q) && q.dataset.raise !== 'allin').length >= 2) { setError('Pick at most 2 raise sizes.'); return; }
    pill.setAttribute('aria-pressed', String(!on));
    onInputs();
  });
  $r('plo-h-kind').addEventListener('change', syncHelper);
  $r('plo-h-go').addEventListener('click', runHelper);
  $r('plo-form').addEventListener('submit', solve);
  syncHelper();
})();
