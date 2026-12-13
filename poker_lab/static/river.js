'use strict';
/* River solver article (Solver tab) and the "Solve this river" hook for the Hands tab.
   It solves one river for two ranges the user supplies. Every result says so, with the exploitability reached. */
(function () {
  const RANK_CHARS = '23456789TJQKA', SUIT_CHARS = 'cdhs', HG_RANKS = 'AKQJT98765432';
  const LIMIT = 250;                 // combos per player, the same limit the server enforces
  const FIRST_ROWS = 40;
  const PREF = 'river.inputs';
  const DEFAULTS = {
    board: 'Kh 8h 2c 5d 9s', pot: '100', stack: '300',
    oop: '99+, AJs+, KQs, AQo+', ip: '66+, A9s+, KTs+, QTs+, JTs, T9s, ATo+, KJo+',
    bets: ['0.33', '0.75'], raises: ['1', 'allin'], maxr: '1',
  };
  // Classes roughly from strongest to weakest, used only to make a starting guess for the Hands tab hook.
  const GUESS_ORDER = ('AA KK QQ AKs JJ AQs KQs AJs KJs TT AKo ATs QJs KTs QTs JTs 99 AQo A9s KQo 88 K9s T9s A8s J9s Q9s AJo A5s 77 ' +
    'A7s KJo A4s A3s A6s QJo 66 K8s T8s A2s 98s J8s ATo Q8s K7s KTo 55 JTo K6s 87s QTo 44 K5s 97s A9o').split(' ');

  const $r = id => document.getElementById(id);
  const root = $r('river-solver');
  if (!root || !window.HandGrid || !window.SolverView) return;
  const S = { grids: {}, res: null, trail: [], cls: null, showAll: false, sortDir: -1, hero: {}, solving: false, labels: {}, view: null };
  const { mk, pctText, chipText, evText, pretty, classCombos, liveCount, className, colorOf, actionName, verb } = window.SolverView;   // shared with the turn solver (solverview.js)

  // ---------- cards and ranges ----------
  function parseBoard(text) {
    let toks = String(text).replace(/,/g, ' ').trim().split(/\s+/).filter(Boolean);
    if (toks.length === 1 && toks[0].length === 10) toks = toks[0].match(/../g);
    if (!toks.length) return { error: 'Enter the five board cards, like Kh 8h 2c 5d 9s.' };
    const cards = [];
    for (const t of toks) {
      if (t.length !== 2 || !RANK_CHARS.includes(t[0].toUpperCase()) || !SUIT_CHARS.includes(t[1].toLowerCase())) {
        return { error: `"${t}" is not a card (use a rank and a suit, like Kh or 9s).` };
      }
      cards.push(t[0].toUpperCase() + t[1].toLowerCase());
    }
    if (cards.length !== 5) return { error: `The river board needs exactly 5 cards (got ${cards.length}).` };
    const dup = cards.find((c, i) => cards.indexOf(c) !== i);
    if (dup) return { error: `The card ${dup} appears twice on the board.` };
    return { cards };
  }
  function guessRange(blocked, heroClass) {
    const out = {};
    let total = 0;
    for (const name of GUESS_ORDER) {
      const n = classCombos(name).filter(([x, y]) => !blocked.has(x) && !blocked.has(y)).length;
      if (total + n > 230) continue;
      out[name] = 1;
      total += n;
    }
    if (heroClass && !out[heroClass]) out[heroClass] = 1;
    return out;
  }

  // ---------- inputs ----------
  const betPills = () => [...$r('rv-bets').querySelectorAll('.pill')];
  const raisePills = () => [...$r('rv-raises').querySelectorAll('.pill')];
  function readControls() {
    return {
      board: $r('rv-board').value, pot: $r('rv-pot').value, stack: $r('rv-stack').value,
      oop: HandGrid.formatRange(S.grids.oop.getRange()), ip: HandGrid.formatRange(S.grids.ip.getRange()),
      bets: betPills().filter(p => p.getAttribute('aria-pressed') === 'true').map(p => p.dataset.size),
      raises: raisePills().filter(p => p.getAttribute('aria-pressed') === 'true').map(p => p.dataset.raise),
      maxr: $r('rv-maxr').value,
    };
  }
  function applyControls(v) {
    $r('rv-board').value = v.board; $r('rv-pot').value = v.pot; $r('rv-stack').value = v.stack;
    for (const side of ['oop', 'ip']) {
      try { S.grids[side].setRange(HandGrid.parseRange(v[side])); } catch (e) { S.grids[side].setRange({}); }
    }
    for (const p of betPills()) p.setAttribute('aria-pressed', String(v.bets.includes(p.dataset.size)));
    for (const p of raisePills()) p.setAttribute('aria-pressed', String(v.raises.includes(p.dataset.raise)));
    $r('rv-maxr').value = v.maxr === '0' ? '0' : '1';
    syncRaiseState();
  }
  function saved() {
    const v = window.prefs ? window.prefs.get(PREF, null) : null;
    const ok = v && typeof v === 'object' && typeof v.board === 'string' && Array.isArray(v.bets) && Array.isArray(v.raises) &&
      ['pot', 'stack', 'oop', 'ip', 'maxr'].every(k => typeof v[k] === 'string');
    return ok ? v : null;
  }
  const persist = () => { if (window.prefs) window.prefs.set(PREF, readControls()); };

  function syncRaiseState() {
    const off = $r('rv-maxr').value === '0';
    for (const p of raisePills()) p.disabled = off;
    $r('rv-raises').classList.toggle('off', off);
  }

  function refreshCounts() {
    const b = parseBoard($r('rv-board').value);
    const msg = $r('rv-board-msg'), input = $r('rv-board');
    if (b.error) {
      msg.textContent = b.error; msg.classList.add('error'); input.setAttribute('aria-invalid', 'true');
    } else {
      msg.textContent = `Board: ${b.cards.join(' ')}`; msg.classList.remove('error'); input.removeAttribute('aria-invalid');
    }
    const blocked = new Set(b.cards || []);
    for (const side of ['oop', 'ip']) {
      const range = S.grids[side].getRange();
      const n = liveCount(range, blocked), line = $r('rv-count-' + side);
      const over = n > LIMIT;
      line.classList.toggle('over', over);
      line.textContent = n
        ? `${n} combos after removing the board cards (limit ${LIMIT}).${over ? ` Too wide: drop about ${n - LIMIT} combos.` : ''}`
        : 'No hands selected.';
    }
    return b;
  }

  let boardAtPrefill = null;
  function onInputs() {
    refreshCounts();
    persist();
    if (S.res) $r('rv-stale').hidden = false;
    if (boardAtPrefill !== null && $r('rv-board').value !== boardAtPrefill) clearPrefill();
    paintRangeHero();
  }
  function clearPrefill() {
    boardAtPrefill = null;
    S.hero = {};
    $r('rv-prefill').hidden = true;
    paintRangeHero();
  }

  function setError(text) { $r('rv-error').textContent = text || ''; }

  function body() {
    const v = readControls();
    const b = parseBoard(v.board);
    if (b.error) return { error: b.error };
    const pot = Number(v.pot), stack = Number(v.stack);
    if (!(pot > 0) || !isFinite(pot)) return { error: 'Enter a pot above 0.' };
    if (!(stack > 0) || !isFinite(stack)) return { error: 'Enter an effective stack above 0.' };
    const blocked = new Set(b.cards);
    const ranges = {};
    for (const [side, label] of [['oop', 'out-of-position'], ['ip', 'in-position']]) {
      const range = S.grids[side].getRange();
      const n = liveCount(range, blocked);
      if (!n) return { error: `The ${label} range has no hands left. Pick some hands in the grid or type a range.` };
      if (n > LIMIT) return { error: `The ${label} range has ${n} hands after removing the board; the limit is ${LIMIT}. Narrow the range (for example, drop the weakest hands).` };
      ranges[side] = range;
    }
    const sizes = v.bets.filter(s => s !== 'allin').map(Number);
    if (!v.bets.length) return { error: 'Pick at least one bet size.' };
    if (v.maxr === '1' && !v.raises.length) return { error: 'Pick a raise size, or set raises allowed to 0.' };
    return {
      data: {
        board: b.cards.join(' '), pot, stack, oop: ranges.oop, ip: ranges.ip,
        bet_sizes: sizes, bet_allin: v.bets.includes('allin'),
        raise_sizes: v.raises.includes('1') ? [1] : [], raise_allin: v.raises.includes('allin'), max_raises: Number(v.maxr),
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
    const button = $r('rv-solve'), timer = $r('rv-timer'), started = performance.now();
    button.disabled = true;
    button.textContent = 'Solving…';
    $r('rv-form').setAttribute('aria-busy', 'true');
    const tick = () => { timer.textContent = `Solving… ${((performance.now() - started) / 1000).toFixed(1)} s (stops at 20 s)`; };
    tick();
    const ticker = setInterval(tick, 200);
    try {
      const out = await api('river/solve', request.data);
      S.res = out;
      S.trail = [{ id: 0, via: null }];
      S.cls = null; S.showAll = false;
      $r('rv-stale').hidden = true;
      $r('rv-out').hidden = false;
      timer.textContent = `Solved in ${out.seconds} s.`;
      renderAll();
      persist();
    } catch (e) {
      setError(e.message);
      timer.textContent = '';
    } finally {
      clearInterval(ticker);
      S.solving = false;
      button.disabled = false;
      button.textContent = 'Solve';
      $r('rv-form').removeAttribute('aria-busy');
    }
  }

  // ---------- actions and colours ----------

  function current() { return S.res.nodes[S.trail[S.trail.length - 1].id]; }

  // ---------- rendering ----------
  function renderAll() {
    const res = S.res;
    const e = res.exploitability;
    const reached = res.stopped === 'target';
    $r('rv-honest').textContent =
      `Solved for the ranges and bet sizes above. Exploitable for at most ${+e.pct_pot.toFixed(2)}% of the pot (${+e.chips.toFixed(2)} chips) after ${res.iterations.toLocaleString('en-US')} iterations` +
      `${reached ? '.' : res.stopped === 'time' ? `, when it stopped at the ${20} s time limit, short of the 0.5% target.` : '.'} ` +
      'The ranges are your assumptions, and this is not a solution of Hold\'em.';
    $r('rv-detail').textContent =
      `Board ${res.board.join(' ')}, pot ${chipText(res.pot)}, stack ${chipText(res.stack)}. ${res.combos.oop} out-of-position and ${res.combos.ip} in-position hands, ` +
      `${res.tree.decision_nodes} decision points, solved in ${res.seconds} s. Average value: out of position ${evText(res.values.oop)}, in position ${evText(res.values.ip)} ` +
      `(they add up to the pot). EV is the chips a hand expects to collect from the pot (the starting pot included) minus what it still has to put in from this point.`;
    renderNode();
  }

  function renderCrumbs() {
    const nav = $r('rv-crumbs');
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
  function focusTitle() { const t = $r('rv-node-title'); t.tabIndex = -1; t.focus({ preventScroll: true }); }

  function renderNode() {
    const res = S.res, node = current(), p = node.player;
    renderCrumbs();
    const who = res.players[p];
    $r('rv-node-title').textContent = `${who} to act · pot ${chipText(node.pot)}` +
      (node.freq ? ` · reached ${pctText(node.reach, node.reach < 0.1 ? 1 : 0)} of the time` : '');
    const bar = $r('rv-bar'), list = $r('rv-actions');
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
        const child = node.children[i];
        const li = mk('li');
        const sw = mk('span', undefined, 'rv-swatch');
        sw.style.background = colorOf(node, i);
        const text = `${actionName(a)}: ${pctText(node.freq[i], node.freq[i] > 0 && node.freq[i] < 0.01 ? 1 : 0)} of the time`;
        if (child.node !== undefined) {
          const b = mk('button', undefined, 'rv-act');
          b.type = 'button';
          b.append(sw, mk('span', text), mk('span', 'Step in ›', 'rv-go'));
          b.onclick = () => {
            S.trail.push({ id: child.node, via: `${who}: ${a.label}` });
            S.cls = null; S.showAll = false;
            renderNode();
            focusTitle();
          };
          li.append(b);
        } else {
          const box = mk('span', undefined, 'rv-act end');
          box.append(sw, mk('span', text), mk('span', child.end === 'fold' ? 'The hand ends here' : 'Showdown, the hand ends', 'rv-go'));
          li.append(box);
        }
        return li;
      }));
    }
    renderGrid(node);
    renderCell(node);
    renderTable(node);
    renderHero();
  }

  // Per class: the range-weighted mix of actions over the combos that reach this node.
  function aggregate(node) {
    const res = S.res, p = node.player, out = {};
    if (!node.freq) return out;
    res.hands[p].forEach((h, i) => {
      const w = node.weight[i];
      if (!(w > 0)) return;
      const c = res.classes[p][i];
      const o = out[c] || (out[c] = { w: 0, f: node.actions.map(() => 0), ev: 0 });
      o.w += w;
      node.strategy[i].forEach((s, a) => { o.f[a] += w * s; });
      o.ev += w * node.ev[i];
    });
    for (const o of Object.values(out)) { o.f = o.f.map(x => x / o.w); o.ev /= o.w; }
    return out;
  }

  function renderGrid(node) {
    const holder = $r('rv-result-grid');
    const agg = aggregate(node);
    S.view = { node, agg };
    S.labels = {};
    const vals = {};
    for (const name of HandGrid.CLASSES) {
      const o = agg[name];
      if (!o) { S.labels[name] = `${name}: not in this range at this point`; continue; }
      vals[name] = 1;
      S.labels[name] = `${name}: ` + node.actions.map((a, i) => `${a.label} ${pctText(o.f[i])}`).join(', ');
    }
    if (!S.grid) {
      S.grid = new HandGrid(holder, { mode: 'view', label: name => S.labels[name] || name, onPick: name => { S.cls = name; renderCell(current()); paintPicked(); } });
    }
    S.grid.setValues(vals);
    for (const name of HandGrid.CLASSES) {
      const cell = S.grid.cells[name], o = agg[name];
      cell.classList.toggle('rv-gone', !o);
      if (!o) { cell.style.background = ''; continue; }
      let at = 0;
      const stops = [];
      node.actions.forEach((a, i) => {
        if (o.f[i] <= 0) return;
        const end = i === node.actions.length - 1 ? 100 : Math.min(100, at + o.f[i] * 100);
        stops.push(`${colorOf(node, i)} ${at.toFixed(2)}% ${end.toFixed(2)}%`);
        at = end;
      });
      cell.style.background = `linear-gradient(to right, ${stops.join(', ')})`;
    }
    paintPicked();
  }
  function paintPicked() {
    if (!S.grid) return;
    S.grid.select(S.cls);
    const node = S.view && S.view.node, p = node ? node.player : -1;
    const hero = S.hero[p === 0 ? 'oop' : 'ip'];
    for (const name of HandGrid.CLASSES) S.grid.cells[name].classList.toggle('rv-hero-cell', Boolean(hero) && hero.cls === name);
  }

  function renderCell(node) {
    const box = $r('rv-cell');
    if (!S.cls) {
      box.replaceChildren(mk('p', node.freq ? 'Click a hand in the grid to list its combos, what each one does and what it is worth.' : '', 'fine'));
      return;
    }
    const res = S.res, p = node.player;
    const rows = [];
    res.hands[p].forEach((h, i) => { if (res.classes[p][i] === S.cls) rows.push(i); });
    box.replaceChildren();
    const title = mk('strong', `${S.cls}`);
    box.append(title);
    const here = node.freq ? rows.filter(i => node.weight[i] > 0) : [];
    if (!rows.length) { box.append(mk('p', `${S.cls} is not in this range (or every combo of it is blocked by the board).`, 'fine')); return; }
    if (!here.length) { box.append(mk('p', `No ${S.cls} combos get to this point with these strategies.`, 'fine')); return; }
    box.append(mk('p', `${here.length} of ${rows.length} combo${rows.length === 1 ? '' : 's'} reach this point. Each action shows how often, then its EV in chips.`, 'fine'));
    const table = mk('table', undefined, 'rv-table small');
    const head = mk('tr');
    head.append(mk('th', 'Combo'), ...node.actions.map(a => mk('th', a.label)), mk('th', 'EV'));
    const thead = mk('thead');
    thead.append(head);
    const tbody = mk('tbody');
    for (const i of here) {
      const tr = mk('tr');
      tr.append(mk('th', pretty(res.hands[p][i])));
      node.actions.forEach((a, k) => tr.append(mk('td', `${pctText(node.strategy[i][k])} · ${evText(node.action_ev[i][k])}`)));
      tr.append(mk('td', evText(node.ev[i])));
      tbody.append(tr);
    }
    table.append(thead, tbody);
    const wrap = mk('div', undefined, 'rv-tablewrap');
    wrap.append(table);
    box.append(wrap);
  }

  function renderTable(node) {
    const res = S.res, p = node.player, table = $r('rv-table'), more = $r('rv-more');
    $r('rv-table-title').textContent = `Strategy by hand: ${res.players.at(p).toLowerCase()}`;
    if (!node.freq) { table.replaceChildren(); more.hidden = true; return; }
    const rows = [];
    res.hands[p].forEach((h, i) => { if (node.weight[i] > 0) rows.push(i); });
    rows.sort((a, b) => S.sortDir * (node.ev[a] - node.ev[b]) || a - b);
    const shown = S.showAll ? rows : rows.slice(0, FIRST_ROWS);
    const head = mk('tr');
    head.append(mk('th', 'Hand'), mk('th', 'Share'), ...node.actions.map(a => mk('th', a.label)));
    const evh = mk('th');
    evh.setAttribute('aria-sort', S.sortDir < 0 ? 'descending' : 'ascending');
    const sortButton = mk('button', `EV ${S.sortDir < 0 ? '▼' : '▲'}`, 'rv-sort');
    sortButton.type = 'button';
    sortButton.title = 'Sort by EV';
    sortButton.onclick = () => { S.sortDir = -S.sortDir; renderTable(current()); const b = $r('rv-table').querySelector('.rv-sort'); if (b) b.focus(); };
    evh.append(sortButton);
    head.append(evh);
    const thead = mk('thead');
    thead.append(head);
    const tbody = mk('tbody');
    for (const i of shown) {
      const tr = mk('tr');
      const hand = mk('th');
      const b = mk('button', pretty(res.hands[p][i]), 'rv-hand');
      b.type = 'button';
      b.title = `Show ${res.classes[p][i]} in the grid`;
      b.onclick = () => { S.cls = res.classes[p][i]; renderCell(current()); paintPicked(); };
      hand.append(b);
      tr.append(hand, mk('td', pctText(node.weight[i], node.weight[i] < 0.01 ? 1 : 0)));
      node.actions.forEach((a, k) => {
        const td = mk('td', pctText(node.strategy[i][k]));
        const f = node.strategy[i][k];
        td.style.setProperty('--f', String(f));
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
  $r('rv-more').addEventListener('click', () => { S.showAll = !S.showAll; renderTable(current()); });

  // ---------- the player's actual hand ----------
  function comboFor(side, cards) {
    const p = side === 'oop' ? 0 : 1, set = new Set(cards);
    const i = S.res.hands[p].findIndex(h => set.has(h.slice(0, 2)) && set.has(h.slice(2)) && h.slice(0, 2) !== h.slice(2));
    return i;
  }
  function renderHero() {
    const box = $r('rv-hero');
    const known = ['oop', 'ip'].filter(s => S.hero[s]);
    if (!known.length || !S.res) { box.hidden = true; box.replaceChildren(); return; }
    const res = S.res, items = [];
    for (const side of known) {
      const hero = S.hero[side], p = side === 'oop' ? 0 : 1;
      const label = hero.cards.join('');
      const i = comboFor(side, hero.cards);
      const who = `${hero.name} (${res.players[p].toLowerCase()})`;
      if (i < 0) { items.push({ text: `${label} for ${who} is not in the range you entered, so there is no strategy to show for it.` }); continue; }
      // the first decisions this player faces: walk down until a node of theirs, never past one
      const queue = [{ id: 0, path: [] }];
      while (queue.length) {
        const { id, path } = queue.shift();
        const node = res.nodes[id];
        if (node.player === p) {
          if (!node.freq || !(node.weight[i] > 0)) continue;
          const parts = node.actions.map((a, k) => [a, node.strategy[i][k]]).filter(([, f]) => f >= 0.005)
            .sort((x, y) => y[1] - x[1]).map(([a, f]) => `${verb(a)} ${pctText(f)} of the time`);
          const where = path.length ? `After ${path.join(', then ')}` : 'At the first decision';
          items.push({ text: `${where}, with ${label} the solved strategy for ${who} ${parts.join(', ')}.`, path: [...path], id });
          continue;
        }
        node.children.forEach((c, k) => {
          if (c.node !== undefined && node.freq && node.freq[k] > 0.0005) queue.push({ id: c.node, path: [...path, `${res.players[node.player].toLowerCase()} ${verb(node.actions[k]).replace(/ \(.*\)/, '')}`], via: k });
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
    box.append(ul, mk('p', 'These are the solver\'s numbers for the ranges you entered. The other player\'s range is your assumption, so this is not what anyone should have done.', 'fine'));
    box.hidden = false;
  }
  function jumpTo(id) {
    // rebuild the trail from the root to node `id`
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
    S.trail = trail; S.cls = null; S.showAll = false;
    renderNode();
    focusTitle();
  }
  // mark the actual hand's class in the range editor grid
  function paintRangeHero() {
    for (const side of ['oop', 'ip']) {
      const hero = S.hero[side];
      for (const name of HandGrid.CLASSES) S.grids[side].cells[name].classList.toggle('rv-hero-cell', Boolean(hero) && hero.cls === name);
    }
  }

  // ---------- Hands tab hook ----------
  function spotFrom(out) {
    if (!out || !out.record || out.record.variant !== 'nlhe') return null;
    const frame = out.frames.find(f => f.board.length === 5);
    if (!frame) return null;
    const live = frame.players.map((p, index) => ({ ...p, index })).filter(p => !p.folded);
    if (live.length !== 2) return null;
    if (Math.min(live[0].stack, live[1].stack) <= 0) return null;     // all in already: nothing left to decide
    const headsUp = frame.players.length === 2;
    const oop = headsUp ? live.find(p => p.index === 1) : live[0];     // heads up the big blind acts first after the flop
    const ip = oop === live[0] ? live[1] : live[0];
    const known = p => (Array.isArray(p.cards) && p.cards.length === 2 ? p.cards : null);
    return {
      title: out.record.title, board: frame.board, pot: frame.pot, stack: Math.min(live[0].stack, live[1].stack),
      // the preflop betting, for the user's own chart sets (see charts.js): who did what, in order
      preflop: out.frames.filter(f => f.street === 'Preflop' && f.actor !== null && f.actor !== undefined && f.decision)
        .map(f => ({ position: f.players[f.actor].position, action: f.decision.action })),
      seats: frame.players.map(p => p.position),
      oop: { name: oop.name, position: oop.position, cards: known(oop) }, ip: { name: ip.name, position: ip.position, cards: known(ip) },
    };
  }

  function prefill(spot) {
    const blocked = new Set(spot.board);
    S.hero = {};
    const guesses = {};
    for (const side of ['oop', 'ip']) {
      const cards = spot[side].cards;
      const cls = cards ? className(cards[0], cards[1]) : null;
      if (cards) S.hero[side] = { cards, cls, name: spot[side].name };
      guesses[side] = guessRange(blocked, cls);
    }
    const v = {
      board: spot.board.join(' '), pot: String(spot.pot), stack: String(spot.stack),
      oop: HandGrid.formatRange(guesses.oop), ip: HandGrid.formatRange(guesses.ip),
      bets: DEFAULTS.bets, raises: DEFAULTS.raises, maxr: DEFAULTS.maxr,
    };
    applyControls(v);
    boardAtPrefill = $r('rv-board').value;
    S.res = null;
    $r('rv-out').hidden = true;
    $r('rv-timer').textContent = '';
    setError('');
    const note = $r('rv-prefill');
    const heroText = ['oop', 'ip'].filter(s => S.hero[s]).map(s => `${S.hero[s].name} holds ${S.hero[s].cards.join(' ')} (outlined in the grid)`).join('; ');
    S.noteHead = [
      mk('strong', `From the hand "${spot.title}": `),
      `${spot.oop.name} (${spot.oop.position}) is out of position and ${spot.ip.name} (${spot.ip.position}) is in position; pot ${chipText(spot.pot)} at the start of the river, effective stack ${chipText(spot.stack)}. `,
      heroText ? `${heroText}. ` : ''];
    note.replaceChildren(...S.noteHead, mk('strong', 'Starting range: a wide default. Edit it to what you think they hold.'));
    note.hidden = false;
    const ticket = S.prefillTicket = (S.prefillTicket || 0) + 1;
    if (window.ChartsUI) {          // a chart set marked for use may know both players' ranges; otherwise the default guess stays
      window.ChartsUI.forRiver(spot).then(found => { if (found && ticket === S.prefillTicket) applyChartRanges(spot, found); }, () => {});
    }
    refreshCounts();
    paintRangeHero();
    persist();
    location.hash = '#solver-tab/river';
    requestAnimationFrame(() => root.scrollIntoView({ block: 'start' }));
  }

  // Starting ranges from the user's own chart set, labelled as such (never as solver output)
  function applyChartRanges(spot, found) {
    const mine = {};
    for (const side of ['oop', 'ip']) {
      mine[side] = found.players[spot[side].position];
      if (!mine[side]) return;
    }
    for (const side of ['oop', 'ip']) S.grids[side].setRange(mine[side].range);
    const parts = [];
    for (const side of ['oop', 'ip']) {
      const m = mine[side];
      parts.push(mk('strong', `${side === 'oop' ? 'Out of position' : 'In position'}: ${m.label}. `));
      if (m.note) parts.push(`${m.note} `);
    }
    parts.push('These are your own reference ranges, not solver output. Edit them to what you think they hold.');
    $r('rv-prefill').replaceChildren(...S.noteHead, ...parts);
    refreshCounts();
    paintRangeHero();
    persist();
  }

  function offer(out) {
    const aside = document.getElementById('solve-links') || document.getElementById('hand-math');
    if (!aside) return;
    const old = document.getElementById('river-send');
    if (old) old.remove();
    const spot = spotFrom(out);
    if (!spot) return;
    const box = mk('div', undefined, 'rv-send');
    box.id = 'river-send';
    const b = mk('button', 'Open this river in the Solver tab', 'secondary');
    b.type = 'button';
    b.id = 'river-send-btn';
    b.onclick = () => prefill(spot);
    box.append(b, mk('p', 'Opens the Solver tab with this river\'s board, pot, stacks and positions filled in. The ranges are a guess you should edit.', 'fine'));
    const anchor = aside.querySelector('.hm-define');
    aside.insertBefore(box, anchor || null);
  }
  window.RiverUI = { offer, prefill, spotFrom };

  // ---------- setup ----------
  for (const side of ['oop', 'ip']) S.grids[side] = new HandGrid($r('rv-grid-' + side), { mode: 'select', onChange: onInputs });
  const start = saved() || DEFAULTS;
  applyControls(start);
  refreshCounts();
  $r('rv-board').addEventListener('input', onInputs);
  $r('rv-pot').addEventListener('input', onInputs);
  $r('rv-stack').addEventListener('input', onInputs);
  $r('rv-maxr').addEventListener('change', () => { syncRaiseState(); onInputs(); });
  $r('rv-bets').addEventListener('click', e => {
    const pill = e.target.closest('.pill');
    if (!pill) return;
    const on = pill.getAttribute('aria-pressed') === 'true', count = betPills().filter(p => p.getAttribute('aria-pressed') === 'true').length;
    if (!on && count >= 3) { setError('Pick at most 3 bet sizes.'); return; }
    if (on && count <= 1) { setError('Keep at least one bet size.'); return; }
    setError('');
    pill.setAttribute('aria-pressed', String(!on));
    onInputs();
  });
  $r('rv-raises').addEventListener('click', e => {
    const pill = e.target.closest('.pill');
    if (!pill || pill.disabled) return;
    setError('');
    pill.setAttribute('aria-pressed', String(pill.getAttribute('aria-pressed') !== 'true'));
    onInputs();
  });
  $r('rv-form').addEventListener('submit', solve);
})();
