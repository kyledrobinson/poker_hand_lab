'use strict';
/* Turn solver article (Solver tab) and the "Solve this turn" hook for the Hands tab.
   It solves one turn board and every river that can follow, for two ranges the user supplies. The solve runs on the
   server in the background (start, status, stop, result); this page polls it and says what was and was not solved. */
(function () {
  const SV = window.SolverView;
  const $r = id => document.getElementById(id);
  const root = $r('turn-solver');
  if (!root || !window.HandGrid || !SV) return;
  const { mk, pctText, chipText, evText, pretty, verb } = SV;
  const LIMIT = 150;                 // combos per player; the server enforces the same number
  const GUESS_LIMIT = 90;
  const RANK_ROWS = 'AKQJT98765432', SUITS = [['c', 'clubs', '♣'], ['d', 'diamonds', '♦'], ['h', 'hearts', '♥'], ['s', 'spades', '♠']];
  const RANK_NAMES = { A: 'Ace', K: 'King', Q: 'Queen', J: 'Jack', T: 'Ten', 9: 'Nine', 8: 'Eight', 7: 'Seven', 6: 'Six', 5: 'Five', 4: 'Four', 3: 'Three', 2: 'Two' };
  const PREF = 'turn.inputs';
  const DEFAULTS = {
    board: 'Kh 8h 2c 5d', pot: '100', stack: '300',
    oop: 'QQ-77, AJs+, KQs, AQo+, T9s', ip: 'JJ-66, ATs+, KJs+, QJs, JTs, AJo+',
    turn: ['0.5'], river: ['0.5'], raises: [], maxr: '0', budget: '300',
  };
  const GUESS_ORDER = ('AA KK QQ AKs JJ AQs KQs AJs KJs TT AKo ATs QJs KTs QTs JTs 99 AQo A9s KQo 88 K9s T9s A8s J9s Q9s AJo A5s 77 ' +
    'A7s KJo A4s A3s A6s QJo 66 K8s T8s A2s 98s J8s ATo Q8s K7s KTo 55 JTo K6s 87s QTo 44 K5s 97s A9o').split(' ');
  const S = { grids: {}, job: null, res: null, trail: [], rivers: {}, hero: {}, running: false, poll: null, started: 0,
    stopping: false, ticket: 0, estTimer: null, estTicket: 0, view: null, riverBusy: false };
  S.view = SV.nodeView('tn');

  const turnPills = () => [...$r('tn-turn-bets').querySelectorAll('.pill')];
  const riverPills = () => [...$r('tn-river-bets').querySelectorAll('.pill')];
  const raisePills = () => [...$r('tn-raises').querySelectorAll('.pill')];
  const pressed = pills => pills.filter(p => p.getAttribute('aria-pressed') === 'true').map(p => p.dataset.size || p.dataset.raise);

  // ---------- inputs ----------
  function readControls() {
    return {
      board: $r('tn-board').value, pot: $r('tn-pot').value, stack: $r('tn-stack').value,
      oop: HandGrid.formatRange(S.grids.oop.getRange()), ip: HandGrid.formatRange(S.grids.ip.getRange()),
      turn: pressed(turnPills()), river: pressed(riverPills()), raises: pressed(raisePills()),
      maxr: $r('tn-maxr').value, budget: $r('tn-budget').value,
    };
  }
  function applyControls(v) {
    $r('tn-board').value = v.board; $r('tn-pot').value = v.pot; $r('tn-stack').value = v.stack;
    for (const side of ['oop', 'ip']) {
      try { S.grids[side].setRange(HandGrid.parseRange(v[side])); } catch (e) { S.grids[side].setRange({}); }
    }
    for (const p of turnPills()) p.setAttribute('aria-pressed', String(v.turn.includes(p.dataset.size)));
    for (const p of riverPills()) p.setAttribute('aria-pressed', String(v.river.includes(p.dataset.size)));
    for (const p of raisePills()) p.setAttribute('aria-pressed', String(v.raises.includes(p.dataset.raise)));
    $r('tn-maxr').value = v.maxr === '1' ? '1' : '0';
    $r('tn-budget').value = ['60', '300', '900'].includes(v.budget) ? v.budget : '300';
    syncRaiseState();
  }
  function saved() {
    const v = window.prefs ? window.prefs.get(PREF, null) : null;
    const ok = v && typeof v === 'object' && typeof v.board === 'string' && ['turn', 'river', 'raises'].every(k => Array.isArray(v[k])) &&
      ['pot', 'stack', 'oop', 'ip', 'maxr', 'budget'].every(k => typeof v[k] === 'string');
    return ok ? v : null;
  }
  const persist = () => { if (window.prefs) window.prefs.set(PREF, readControls()); };
  function syncRaiseState() {
    const off = $r('tn-maxr').value === '0';
    for (const p of raisePills()) p.disabled = off;
    $r('tn-raises').classList.toggle('off', off);
  }

  function refreshCounts() {
    const b = SV.parseBoard($r('tn-board').value, 4);
    const msg = $r('tn-board-msg'), input = $r('tn-board');
    if (b.error) {
      msg.textContent = b.error; msg.classList.add('error'); input.setAttribute('aria-invalid', 'true');
    } else {
      msg.textContent = `Board: ${b.cards.join(' ')}`; msg.classList.remove('error'); input.removeAttribute('aria-invalid');
    }
    const blocked = new Set(b.cards || []);
    for (const side of ['oop', 'ip']) {
      const n = SV.liveCount(S.grids[side].getRange(), blocked), line = $r('tn-count-' + side);
      const over = n > LIMIT;
      line.classList.toggle('over', over);
      line.textContent = n
        ? `${n} combos after removing the board cards (limit ${LIMIT}).${over ? ` Too wide: drop about ${n - LIMIT} combos.` : ''}`
        : 'No hands selected.';
    }
    return b;
  }

  function request() {
    const v = readControls();
    const b = SV.parseBoard(v.board, 4);
    if (b.error) return { error: b.error };
    const pot = Number(v.pot), stack = Number(v.stack);
    if (!(pot > 0) || !isFinite(pot)) return { error: 'Enter a pot above 0.' };
    if (!(stack > 0) || !isFinite(stack)) return { error: 'Enter an effective stack above 0.' };
    const blocked = new Set(b.cards), ranges = {};
    for (const [side, label] of [['oop', 'out-of-position'], ['ip', 'in-position']]) {
      const range = S.grids[side].getRange(), n = SV.liveCount(range, blocked);
      if (!n) return { error: `The ${label} range has no hands left. Pick some hands in the grid or type a range.` };
      if (n > LIMIT) return { error: `The ${label} range has ${n} hands after removing the board; the limit for a turn solve is ${LIMIT}. Narrow the range (for example, drop the weakest hands).` };
      ranges[side] = range;
    }
    if (!v.turn.length) return { error: 'Pick at least one turn bet size.' };
    if (!v.river.length) return { error: 'Pick at least one river bet size.' };
    if (v.maxr === '1' && !v.raises.length) return { error: 'Pick a raise size, or set raises allowed to 0.' };
    const sizes = list => list.filter(s => s !== 'allin').map(Number);
    return {
      data: {
        board: b.cards.join(' '), pot, stack, oop: ranges.oop, ip: ranges.ip,
        turn_sizes: sizes(v.turn), turn_allin: v.turn.includes('allin'),
        river_sizes: sizes(v.river), river_allin: v.river.includes('allin'),
        raise_sizes: v.raises.includes('1') ? [1] : [], raise_allin: v.raises.includes('allin'), max_raises: Number(v.maxr),
        time_limit: Number(v.budget),
      },
    };
  }
  const setError = text => { $r('tn-error').textContent = text || ''; };

  // ---------- the estimate line ----------
  function scheduleEstimate() {
    clearTimeout(S.estTimer);
    S.estTimer = setTimeout(estimate, 450);
  }
  async function estimate() {
    const line = $r('tn-estimate');
    if (S.running) return;
    const req = request();
    if (req.error) { line.textContent = `No estimate yet: ${req.error}`; return; }
    const ticket = ++S.estTicket;
    try {
      const out = await api('turn/estimate', req.data);
      if (ticket !== S.estTicket || S.running) return;
      const budget = Number(req.data.time_limit);
      const secs = out.seconds;
      const human = secs < 90 ? `${Math.max(1, Math.round(secs))} seconds` : `${(secs / 60).toFixed(1)} minutes`;
      let text = `Estimate: about ${human} on this computer for ranges this size (${out.combos.oop} and ${out.combos.ip} hands, ${out.subgames} river games, ${out.decision_nodes.toLocaleString('en-US')} decision points).`;
      if (secs > budget) text += ` That is longer than the ${budget / 60}-minute budget, so it will probably stop at the budget short of the 0.5% target; pick a longer budget or narrower ranges for a tighter answer.`;
      else text += ' It is an estimate from a short timing run, and real solves can take half or double.';
      line.textContent = text;
    } catch (e) {
      if (ticket === S.estTicket) line.textContent = `No estimate yet: ${e.message}`;
    }
  }

  let boardAtPrefill = null;
  function onInputs() {
    refreshCounts();
    persist();
    if (S.res) $r('tn-stale').hidden = false;
    if (boardAtPrefill !== null && $r('tn-board').value !== boardAtPrefill) { boardAtPrefill = null; S.hero = {}; S.view.hero = {}; $r('tn-prefill').hidden = true; }
    paintRangeHero();
    scheduleEstimate();
  }
  function paintRangeHero() {
    for (const side of ['oop', 'ip']) {
      const hero = S.hero[side];
      for (const name of HandGrid.CLASSES) S.grids[side].cells[name].classList.toggle('rv-hero-cell', Boolean(hero) && hero.cls === name);
    }
  }

  // ---------- running a solve ----------
  function setRunning(on) {
    S.running = on;
    $r('tn-start').disabled = on;
    $r('tn-stop').disabled = !on || S.stopping;
    $r('tn-start').textContent = on ? 'Solving…' : 'Start solving';
    $r('tn-stop').textContent = S.stopping ? 'Stopping…' : 'Stop and show the best so far';
    $r('tn-form').toggleAttribute('aria-busy', on);
    if (!on) S.stopping = false;
  }
  function secondsText(s) { return s < 90 ? `${s.toFixed(1)} s` : `${Math.floor(s / 60)} min ${Math.round(s % 60)} s`; }
  function showProgress(view) {
    const elapsed = (performance.now() - S.started) / 1000;
    const parts = [`Elapsed ${secondsText(elapsed)} of ${view.time_limit / 60} min`, `${view.iterations.toLocaleString('en-US')} iterations`];
    parts.push(view.expl_pct == null ? 'exploitability so far: measuring…' : `exploitable for ${+view.expl_pct.toFixed(2)}% of the pot so far (target 0.5%)`);
    if (view.eta_seconds != null && view.eta_seconds > 0) parts.push(`about ${secondsText(view.eta_seconds)} more to reach the target if the recent pace holds`);
    $r('tn-progress').textContent = parts.join(' · ');
  }

  async function start(event) {
    event.preventDefault();
    if (S.running) return;
    setError('');
    const req = request();
    if (req.error) { setError(req.error); return; }
    const ticket = ++S.ticket;
    S.started = performance.now();
    setRunning(true);
    $r('tn-progress').textContent = 'Starting…';
    $r('tn-status').textContent = '';
    try {
      const view = await api('turn/start', req.data);
      S.job = view.job;
      if (view.status === 'done') {
        await finish(view, true);
      } else {
        showProgress(view);
        S.poll = setInterval(() => poll(ticket), 600);
      }
    } catch (e) {
      setError(e.message);
      $r('tn-progress').textContent = '';
      setRunning(false);
    }
  }
  async function poll(ticket) {
    if (ticket !== S.ticket || S.polling) return;
    S.polling = true;
    try {
      const view = await api('turn/status', { job: S.job });
      if (ticket !== S.ticket) return;
      if (view.status === 'error') { stopPolling(); setError(view.error || 'The solve failed.'); $r('tn-progress').textContent = ''; setRunning(false); return; }
      if (view.status === 'done') { stopPolling(); await finish(view, false); return; }
      showProgress(view);
    } catch (e) {
      stopPolling(); setError(e.message); setRunning(false);
    } finally { S.polling = false; }
  }
  function stopPolling() { clearInterval(S.poll); S.poll = null; }
  async function stop() {
    if (!S.running || S.stopping) return;
    S.stopping = true;
    setRunning(true);
    $r('tn-progress').textContent = 'Stopping: finishing the exact check of the best strategy so far…';
    try {
      const view = await api('turn/stop', { job: S.job });
      stopPolling();
      if (view.status === 'done') await finish(view, false);
      else $r('tn-progress').textContent = 'Still finishing the exact check…'; // the poll loop will pick the result up
      if (view.status !== 'done') S.poll = S.poll || setInterval(() => poll(S.ticket), 600);
    } catch (e) { setError(e.message); setRunning(false); }
  }

  async function finish(view, cached) {
    try {
      const full = await api('turn/result', { job: S.job });
      S.res = full.result;
      S.rivers = {};
      S.trail = [{ kind: 'node', id: 0, via: null }];
      S.view.resetPick(); S.view.cls = null;
      $r('tn-stale').hidden = true;
      $r('tn-out').hidden = false;
      $r('tn-cached').hidden = !cached;
      const secs = full.result.seconds;
      $r('tn-progress').textContent = cached ? 'Opened instantly from this session\'s saved solves.' : `Finished in ${secondsText(secs)}.`;
      $r('tn-status').textContent = `Solve finished: exploitable for ${+full.result.exploitability.pct_pot.toFixed(2)}% of the pot.`;
      renderAll();
      persist();
    } catch (e) { setError(e.message); }
    setRunning(false);
  }

  // ---------- results ----------
  function renderAll() {
    const res = S.res, e = res.exploitability;
    const how = res.stopped === 'target' ? '' : res.stopped === 'stopped' ? ', when you stopped it, short of the 0.5% target'
      : ', when it reached its time budget, short of the 0.5% target';
    $r('tn-honest').textContent =
      `Solved for the ranges and bet sizes above: this turn and every river card that can follow. Exploitable for at most ${+e.pct_pot.toFixed(2)}% of the pot (${+e.chips.toFixed(2)} chips) after ${res.iterations.toLocaleString('en-US')} iterations${how}. ` +
      'The ranges are your assumptions, and this is not a solution of Hold\'em.';
    const t = res.tree;
    $r('tn-detail').textContent =
      `Board ${res.board.join(' ')}, pot ${chipText(res.pot)}, stack ${chipText(res.stack)}. ${res.combos.oop} out-of-position and ${res.combos.ip} in-position hands, ` +
      `${t.turn_decision_nodes} turn decision points, ${t.rivers_solved} of ${t.rivers_total} river cards solved separately (the other ${t.rivers_total - t.rivers_solved} are suit twins of those), ` +
      `${t.workers} solving process${t.workers === 1 ? '' : 'es'}, ${res.seconds} s. Average value: out of position ${evText(res.values.oop)}, in position ${evText(res.values.ip)} (they add up to the pot). ` +
      'EV is the chips a hand expects to collect from the pot (the starting pot included) minus what it still has to put in from this point, over every river that can come. ' +
      'Each river card is dealt with the same chance (combos holding the card cannot be dealt it).';
    renderStep();
  }

  const current = () => S.trail[S.trail.length - 1];
  function focusTitle() { const t = $r('tn-node-title'); t.tabIndex = -1; t.focus({ preventScroll: true }); }

  function renderCrumbs() {
    const nav = $r('tn-crumbs');
    const items = S.trail.map((step, i) => {
      const last = i === S.trail.length - 1;
      const label = i === 0 ? 'Start (turn)' : step.via;
      if (last) { const s = mk('span', label, 'rv-crumb here'); s.setAttribute('aria-current', 'step'); return s; }
      const b = mk('button', label, 'rv-crumb');
      b.type = 'button';
      b.onclick = () => { S.trail = S.trail.slice(0, i + 1); S.view.resetPick(); renderStep(); b.blur(); focusTitle(); };
      return b;
    });
    nav.replaceChildren(...items.flatMap((x, i) => (i ? [mk('span', '›', 'rv-sep'), x] : [x])));
  }

  function nodeFor(step) {
    if (step.kind === 'node') return S.res.nodes[step.id];
    return S.rivers[`${step.t}:${step.card}`].nodes[step.id];
  }

  function renderStep() {
    const step = current(), res = S.res;
    renderCrumbs();
    const picking = step.kind === 'pick';
    $r('tn-picker').hidden = !picking;
    $r('tn-nodepanel').hidden = picking;
    if (picking) { renderPicker(step); renderHero(); return; }
    const node = nodeFor(step);
    const who = res.players[node.player];
    const street = step.kind === 'node' ? 'Turn' : `River ${step.card}`;
    $r('tn-node-title').textContent = `${street} · ${who} to act · pot ${chipText(node.pot)}` +
      (node.freq ? ` · reached ${pctText(node.reach, node.reach < 0.1 ? 1 : 0)} of the time` : '');
    S.view.hero = S.hero;
    S.view.render(res, node, { step: onStep });
    renderHero();
  }

  function onStep(child, action, index, who) {
    const step = current();
    const via = `${who}: ${action.label}`;
    if (child.river !== undefined) S.trail.push({ kind: 'pick', t: child.river, via });
    else if (step.kind === 'node') S.trail.push({ kind: 'node', id: child.node, via });
    else S.trail.push({ kind: 'river', t: step.t, card: step.card, id: child.node, via });
    S.view.resetPick();
    renderStep();
    focusTitle();
  }

  // ---------- the river card picker ----------
  function renderPicker(step) {
    const res = S.res, term = res.terminals[step.t];
    $r('tn-node-title').textContent = `River card · pot ${chipText(term.river_pot)}`;
    $r('tn-picker-note').textContent =
      `Every river card has its own strategy. After this action the pot is ${chipText(term.river_pot)} with ${chipText(res.stack - term.committed)} behind, and each river has ${term.river_nodes} decision points. ` +
      'Cards on the board cannot come. A card marked ≡ is the same as another card once suits are relabelled (the board and both ranges look identical after the swap), so it was solved once and shares that card\'s strategy; ' +
      'hover or focus it to see which.';
    const cards = new Map(res.rivers.map(c => [c.card, c]));
    const buttons = [];
    for (const rank of RANK_ROWS) {
      for (const [suit, suitName, symbol] of SUITS) {
        const card = rank + suit, info = cards.get(card);
        const b = mk('button', undefined, `tn-card suit-${suit}`);
        b.type = 'button';
        b.style.setProperty('--r', String(RANK_ROWS.indexOf(rank) + 1));
        b.style.setProperty('--s', String(SUITS.findIndex(x => x[0] === suit) + 1));
        b.append(mk('span', rank, 'tn-rank'), mk('span', symbol, 'tn-suit'));
        const name = `${RANK_NAMES[rank]} of ${suitName}`;
        if (!info) {
          b.disabled = true;
          b.setAttribute('aria-label', `${name}, on the board`);
          b.title = `${card} is on the board`;
        } else if (info.solved_as !== card) {
          b.classList.add('merged');
          b.append(mk('span', '≡', 'tn-twin'));
          b.setAttribute('aria-label', `${name}, same as ${info.solved_as} by suit symmetry, solved once`);
          b.title = `${card} is the same as ${info.solved_as} once suits are relabelled, so it uses that card's solution`;
        } else {
          b.setAttribute('aria-label', name);
          b.title = card;
        }
        if (info) b.onclick = () => pickRiver(step, card);
        buttons.push(b);
      }
    }
    $r('tn-cards').replaceChildren(...buttons);
  }
  async function pickRiver(step, card) {
    if (S.riverBusy) return;
    const key = `${step.t}:${card}`;
    S.riverBusy = true;
    $r('tn-picker-status').textContent = `Loading river ${card}…`;
    try {
      if (!S.rivers[key]) S.rivers[key] = await api('turn/result', { job: S.job, terminal: step.t, card });
      $r('tn-picker-status').textContent = '';
      S.trail.push({ kind: 'river', t: step.t, card, id: 0, via: `River: ${card}` });
      S.view.resetPick();
      renderStep();
      focusTitle();
    } catch (e) {
      $r('tn-picker-status').textContent = e.message;
    } finally { S.riverBusy = false; }
  }

  // ---------- the player's actual hand (turn decisions only) ----------
  function comboFor(side, cards) {
    const p = side === 'oop' ? 0 : 1, set = new Set(cards);
    return S.res.hands[p].findIndex(h => set.has(h.slice(0, 2)) && set.has(h.slice(2)) && h.slice(0, 2) !== h.slice(2));
  }
  function renderHero() {
    const box = $r('tn-hero');
    const known = ['oop', 'ip'].filter(s => S.hero[s]);
    if (!known.length || !S.res) { box.hidden = true; box.replaceChildren(); return; }
    const res = S.res, items = [];
    for (const side of known) {
      const hero = S.hero[side], p = side === 'oop' ? 0 : 1;
      const label = hero.cards.join(''), i = comboFor(side, hero.cards);
      const who = `${hero.name} (${res.players[p].toLowerCase()})`;
      if (i < 0) { items.push({ text: `${label} for ${who} is not in the range you entered, so there is no strategy to show for it.` }); continue; }
      const queue = [{ id: 0, path: [] }];
      while (queue.length) {
        const { id, path } = queue.shift();
        const node = res.nodes[id];
        if (node.player === p) {
          if (!node.freq || !(node.weight[i] > 0)) continue;
          const parts = node.actions.map((a, k) => [a, node.strategy[i][k]]).filter(([, f]) => f >= 0.005)
            .sort((x, y) => y[1] - x[1]).map(([a, f]) => `${verb(a)} ${pctText(f)} of the time`);
          const where = path.length ? `After ${path.join(', then ')}` : 'At the first decision';
          items.push({ text: `${where}, with ${label} the solved turn strategy for ${who} ${parts.join(', ')}.`, id });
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
    box.append(ul, mk('p', 'These are the solver\'s numbers for the ranges you entered. The other player\'s range is your assumption, so this is not what anyone should have done.', 'fine'));
    box.hidden = false;
  }
  function jumpTo(id) {
    const find = (nodeId, trail) => {
      if (nodeId === id) return trail;
      const node = S.res.nodes[nodeId];
      for (let k = 0; k < node.children.length; k++) {
        const c = node.children[k];
        if (c.node === undefined) continue;
        const hit = find(c.node, [...trail, { kind: 'node', id: c.node, via: `${S.res.players[node.player]}: ${node.actions[k].label}` }]);
        if (hit) return hit;
      }
      return null;
    };
    const trail = find(0, [{ kind: 'node', id: 0, via: null }]);
    if (!trail) return;
    S.trail = trail; S.view.resetPick();
    renderStep();
    focusTitle();
  }

  // ---------- moving ranges between the solvers ----------
  const inputOf = (prefix, side) => document.querySelector(`#${prefix}-grid-${side} .hg-text input`);
  function note(text) { $r('tn-copy-note').textContent = text; }
  function fromRiver() {
    const o = inputOf('rv', 'oop'), i = inputOf('rv', 'ip'), b = $r('rv-board');
    if (!o || !i) { note('The river solver is not on this page.'); return; }
    try {
      S.grids.oop.setRange(HandGrid.parseRange(o.value));
      S.grids.ip.setRange(HandGrid.parseRange(i.value));
    } catch (e) { note('The river solver\'s ranges could not be read: ' + e.message); return; }
    const board = b ? SV.parseBoard(b.value, 5) : { error: true };
    if (!board.error) $r('tn-board').value = board.cards.slice(0, 4).join(' ');
    onInputs();
    note(`Copied both ranges from the river solver${board.error ? '' : ' and the first four cards of its board'}. Check the pot and stacks, which are not copied.`);
  }
  function toEquity() {
    const a = inputOf('re', 'a'), b = inputOf('re', 'b'), board = $r('re-board');
    if (!a || !b) { note('Range against range is not on this page.'); return; }
    const put = (el, value, type) => { el.value = value; el.dispatchEvent(new Event(type, { bubbles: true })); };
    put(a, HandGrid.formatRange(S.grids.oop.getRange()), 'change');
    put(b, HandGrid.formatRange(S.grids.ip.getRange()), 'change');
    const cards = SV.parseBoard($r('tn-board').value, 4);
    if (board && !cards.error) put(board, cards.cards.join(' '), 'input');
    note('Sent out of position to range A and in position to range B, with the turn board, in Range against range below. Open it there to work out equity.');
    const target = $r('range-equity');
    if (target) requestAnimationFrame(() => target.scrollIntoView({ block: 'start' }));
  }

  // ---------- Hands tab hook ----------
  function spotFrom(out) {
    if (!out || !out.record || out.record.variant !== 'nlhe') return null;
    const frame = out.frames.find(f => f.board.length === 4);
    if (!frame) return null;
    const live = frame.players.map((p, index) => ({ ...p, index })).filter(p => !p.folded);
    if (live.length !== 2) return null;
    if (Math.min(live[0].stack, live[1].stack) <= 0) return null;     // all in already: nothing left to decide
    const headsUp = frame.players.length === 2;
    const oop = headsUp ? live.find(p => p.index === 1) : live[0];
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
  // Starting ranges from the user's own chart set (same mapping and labels as the river tool), labelled as such
  function applyChartRanges(spot, found, headParts) {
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
    $r('tn-prefill').replaceChildren(...headParts, ...parts);
    refreshCounts();
    paintRangeHero();
    persist();
    scheduleEstimate();
  }
  function guessRange(blocked, heroClass) {
    const out = {};
    let total = 0;
    for (const name of GUESS_ORDER) {
      const n = SV.classCombos(name).filter(([x, y]) => !blocked.has(x) && !blocked.has(y)).length;
      if (total + n > GUESS_LIMIT) continue;
      out[name] = 1;
      total += n;
    }
    if (heroClass && !out[heroClass]) out[heroClass] = 1;
    return out;
  }
  function prefill(spot) {
    const blocked = new Set(spot.board);
    S.hero = {};
    const guesses = {};
    for (const side of ['oop', 'ip']) {
      const cards = spot[side].cards, cls = cards ? SV.className(cards[0], cards[1]) : null;
      if (cards) S.hero[side] = { cards, cls, name: spot[side].name };
      guesses[side] = guessRange(blocked, cls);
    }
    applyControls({
      board: spot.board.join(' '), pot: String(spot.pot), stack: String(spot.stack),
      oop: HandGrid.formatRange(guesses.oop), ip: HandGrid.formatRange(guesses.ip),
      turn: DEFAULTS.turn, river: DEFAULTS.river, raises: DEFAULTS.raises, maxr: DEFAULTS.maxr, budget: $r('tn-budget').value,
    });
    boardAtPrefill = $r('tn-board').value;
    S.res = null; S.job = null;
    $r('tn-out').hidden = true;
    $r('tn-progress').textContent = '';
    setError('');
    const heroText = ['oop', 'ip'].filter(s => S.hero[s]).map(s => `${S.hero[s].name} holds ${S.hero[s].cards.join(' ')} (outlined in the grid)`).join('; ');
    const head = [
      mk('strong', `From the hand "${spot.title}": `),
      `${spot.oop.name} (${spot.oop.position}) is out of position and ${spot.ip.name} (${spot.ip.position}) is in position; pot ${chipText(spot.pot)} at the start of the turn, effective stack ${chipText(spot.stack)}. `,
      heroText ? `${heroText}. ` : ''];
    $r('tn-prefill').replaceChildren(...head, mk('strong', 'Starting range: a wide default (trimmed to fit this solver\'s size limit). Edit it to what you think they hold.'));
    $r('tn-prefill').hidden = false;
    const ticket = S.prefillTicket = (S.prefillTicket || 0) + 1;
    if (window.ChartsUI) {          // a marked chart set may know both ranges; otherwise the default guess stays
      window.ChartsUI.forSpot(spot, 'turn').then(found => { if (found && ticket === S.prefillTicket) applyChartRanges(spot, found, head); }, () => {});
    }
    refreshCounts();
    paintRangeHero();
    persist();
    scheduleEstimate();
    location.hash = '#solver-tab/turn';
    requestAnimationFrame(() => root.scrollIntoView({ block: 'start' }));
  }
  function offer(out) {
    const aside = document.getElementById('solve-links') || document.getElementById('hand-math');
    if (!aside) return;
    const old = document.getElementById('turn-send');
    if (old) old.remove();
    const spot = spotFrom(out);
    if (!spot) return;
    const b = mk('button', 'Open this turn in the Solver tab', 'secondary');
    b.type = 'button';
    b.id = 'turn-send-btn';
    b.onclick = () => prefill(spot);
    const explain = mk('p', 'The same, for the turn card and every river that can follow. The ranges are a guess you should edit.', 'fine');
    const beside = document.getElementById('river-send');
    if (beside) {                          // sits next to "Solve this river"
      const row = beside.querySelector('#river-send-btn');
      beside.insertBefore(b, row ? row.nextSibling : beside.firstChild);
      beside.append(explain);
      explain.id = 'turn-send-note';
      b.dataset.beside = 'river';
      return;
    }
    const box = mk('div', undefined, 'rv-send');
    box.id = 'turn-send';
    box.append(b, explain);
    aside.insertBefore(box, aside.querySelector('.hm-define') || null);
  }
  window.TurnUI = { offer, prefill, spotFrom };

  // ---------- setup ----------
  for (const side of ['oop', 'ip']) S.grids[side] = new HandGrid($r('tn-grid-' + side), { mode: 'select', onChange: onInputs });
  applyControls(saved() || DEFAULTS);
  refreshCounts();
  for (const id of ['tn-board', 'tn-pot', 'tn-stack']) $r(id).addEventListener('input', onInputs);
  $r('tn-maxr').addEventListener('change', () => { syncRaiseState(); onInputs(); });
  $r('tn-budget').addEventListener('change', onInputs);
  const pillHandler = (container, pills, limit, what) => container.addEventListener('click', e => {
    const pill = e.target.closest('.pill');
    if (!pill || pill.disabled) return;
    const on = pill.getAttribute('aria-pressed') === 'true', count = pills().filter(p => p.getAttribute('aria-pressed') === 'true').length;
    if (limit) {
      if (!on && count >= limit) { setError(`Pick at most ${limit} ${what} sizes.`); return; }
      if (on && count <= 1) { setError(`Keep at least one ${what} size.`); return; }
    }
    setError('');
    pill.setAttribute('aria-pressed', String(!on));
    onInputs();
  });
  pillHandler($r('tn-turn-bets'), turnPills, 3, 'turn bet');
  pillHandler($r('tn-river-bets'), riverPills, 3, 'river bet');
  pillHandler($r('tn-raises'), raisePills, 0, 'raise');
  $r('tn-form').addEventListener('submit', start);
  $r('tn-stop').addEventListener('click', stop);
  $r('tn-from-river').addEventListener('click', fromRiver);
  $r('tn-to-equity').addEventListener('click', toEquity);
  setRunning(false);
  scheduleEstimate();
})();
