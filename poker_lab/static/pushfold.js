'use strict';
// Solver tab, shove-or-fold article: asks /api/pushfold and draws the answer on a HandGrid.
// Also offers window.pushfoldAdvice(view, redraw) to the Play tab's solver panel.
(function () {
  const $id = id => document.getElementById(id);
  if (!$id('pushfold')) return;
  const words = name => `${name.slice(0, 2)}${name.length === 3 ? (name[2] === 's' ? ' suited' : ' offsuit') : ' pair'}`;
  const pct = v => (v <= 0 ? '0%' : v >= 0.995 ? '100%' : v < 0.005 ? '<1%' : `${Math.min(99, Math.max(1, Math.round(v * 100)))}%`);
  const bb = (v, digits = 2) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(digits)} bb`;
  const text = (tag, content, cls) => {
    const e = document.createElement(tag);
    e.textContent = content;
    if (cls) e.className = cls;
    return e;
  };
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const BASE_ASSUMPTIONS = 'Assumptions: heads-up, small blind 0.5 and big blind 1, the small blind may only shove all-in or fold and the big blind may only call or fold. No other bet size exists, so this is not the solution to real Hold\'em.';

  const state = { stack: Number(prefs.get('pf.stack', 10)), ante: Number(prefs.get('pf.ante', 0)), side: prefs.get('pf.side', 'shove'),
    picked: null, solution: null, ticket: 0, timer: null };
  if (!(state.stack >= 1 && state.stack <= 25)) state.stack = 10;
  if (!(state.ante >= 0 && state.ante <= 0.5)) state.ante = 0;
  if (state.side !== 'shove' && state.side !== 'call') state.side = 'shove';

  const grid = new HandGrid($id('pf-grid'), {
    mode: 'view',
    label: (name, v) => `${words(name)}: ${state.side} ${pct(v)}`,
    onPick: name => { state.picked = name; grid.select(name); readout(); },
  });
  const hover = text('p', '', 'fine pf-hover');
  hover.setAttribute('aria-hidden', 'true');
  $id('pf-tiles').before(hover);
  const showHover = e => {
    const c = e.target.closest && e.target.closest('.hg-cell');
    if (c) hover.textContent = c.getAttribute('aria-label');
  };
  $id('pf-grid').addEventListener('mouseover', showHover);
  $id('pf-grid').addEventListener('focusin', showHover);
  $id('pf-grid').addEventListener('mouseleave', () => { hover.textContent = ''; });

  function tile(label, value, note) {
    const t = text('div', '', 'pf-tile');
    t.append(text('small', label), text('strong', value));
    if (note) t.append(text('span', note, 'note'));
    return t;
  }
  function draw() {
    const s = state.solution;
    if (!s) return;
    const at = new Map(s.classes.map((c, i) => [c, i]));
    grid.setValues(Object.fromEntries(s.classes.map((c, i) => [c, (state.side === 'shove' ? s.shove : s.call)[i]])));
    const tiles = $id('pf-tiles');
    tiles.replaceChildren(
      tile('Hands shoved', `${s.shove_pct.toFixed(1)}%`, 'of all starting hands, by the small blind'),
      tile('Hands called', `${s.call_pct.toFixed(1)}%`, 'of all starting hands, by the big blind facing a shove'),
      tile('Small blind\'s value', bb(s.value_sb, 3), 'average result per hand, in big blinds'),
      tile('Exploitability', `${s.exploitability.toFixed(4)} bb`, s.converged
        ? `per hand, after ${s.iterations} iterations (target under ${s.target})`
        : `per hand. Target of ${s.target} not reached in ${s.iterations} iterations`),
      tile('Equity table error', `±${s.equity_max_se_points.toFixed(2)} points`,
        `equities sampled (${s.equity_samples.toLocaleString('en-US')} boards), at most ±${s.equity_max_se_points.toFixed(2)} points of standard error per matchup`));
    $id('pf-assumptions').textContent = `${BASE_ASSUMPTIONS} Effective stack ${s.stack_bb} bb${s.ante ? `, ante ${s.ante} bb each` : ', no ante'}. `
      + `Exploitability reached: ${s.exploitability.toFixed(4)} bb per hand (how much a perfect opponent could gain per hand against this pair of strategies). `
      + `Equity sampling error: at most ±${s.equity_max_se_points.toFixed(2)} points per matchup. No rake.`;
    $id('pf-status').textContent = `Solved at ${s.stack_bb} bb in ${s.seconds.toFixed(2)} s.`;
    $id('pf-status').classList.remove('error');
    if (!state.picked) { $id('pf-readout').replaceChildren(text('p', state.side === 'shove'
      ? `Shoving ${s.shove_pct.toFixed(1)}% of hands at ${s.stack_bb} bb. Click a hand to see what to do with it.`
      : `Calling ${s.call_pct.toFixed(1)}% of hands at ${s.stack_bb} bb. Click a hand to see what to do with it.`)); }
    readout(at);
  }
  function readout(at) {
    const s = state.solution, name = state.picked;
    if (!s || !name) return;
    const i = at ? at.get(name) : s.classes.indexOf(name);
    const box = $id('pf-readout');
    const shoveEdge = s.shove_edge[i], callEdge = s.call_edge[i];
    const lines = [
      `As the small blind: shove ${pct(s.shove[i])}, fold ${pct(1 - s.shove[i])}. Shoving is worth ${bb(shoveEdge)} compared with folding.`,
      callEdge === null ? 'As the big blind: the small blind never shoves in a way that reaches this decision.'
        : `As the big blind facing a shove: call ${pct(s.call[i])}, fold ${pct(1 - s.call[i])}. Calling is worth ${bb(callEdge)} compared with folding.`,
    ];
    box.replaceChildren(text('strong', `${words(name)} (${name}) at ${s.stack_bb} bb`), ...lines.map(l => text('p', l)),
      text('p', 'Values are bb per hand against the opponent\'s strategy in this model, from the same equity table.', 'fine'));
  }
  async function load() {
    const ticket = ++state.ticket;
    const status = $id('pf-status');
    status.textContent = 'Solving…';
    try {
      const out = await api('pushfold', { stack_bb: state.stack, ante: state.ante });
      if (ticket !== state.ticket) return;
      state.solution = out;
      draw();
    } catch (e) {
      if (ticket !== state.ticket) return;
      status.textContent = e.message;
      status.classList.add('error');
    }
  }
  function schedule() {
    clearTimeout(state.timer);
    state.timer = setTimeout(load, 180);
  }
  function problem() {
    if (!(state.stack >= 1 && state.stack <= 25)) return 'The effective stack must be from 1 to 25 big blinds.';
    if (!(state.ante >= 0 && state.ante <= 0.5)) return 'The ante must be from 0 to 0.5 big blinds.';
    return '';
  }
  function changed() {
    prefs.set('pf.stack', state.stack);
    prefs.set('pf.ante', state.ante);
    const p = problem();
    if (p) { $id('pf-status').textContent = p; $id('pf-status').classList.add('error'); clearTimeout(state.timer); return; }
    schedule();
  }
  const stackBox = $id('pf-stack'), stackRange = $id('pf-stack-range'), anteBox = $id('pf-ante');
  stackBox.value = stackRange.value = state.stack;
  anteBox.value = state.ante;
  stackBox.addEventListener('input', () => { state.stack = parseFloat(stackBox.value); if (state.stack >= 1 && state.stack <= 25) stackRange.value = state.stack; changed(); });
  stackRange.addEventListener('input', () => { state.stack = parseFloat(stackRange.value); stackBox.value = state.stack; changed(); });
  anteBox.addEventListener('input', () => { state.ante = parseFloat(anteBox.value); changed(); });
  for (const button of document.querySelectorAll('#pf-side button')) {
    button.setAttribute('aria-pressed', String(button.dataset.side === state.side));
    button.addEventListener('click', () => {
      state.side = button.dataset.side;
      prefs.set('pf.side', state.side);
      for (const b of document.querySelectorAll('#pf-side button')) b.setAttribute('aria-pressed', String(b === button));
      draw();
    });
  }
  $id('pf-assumptions').textContent = BASE_ASSUMPTIONS;
  let started = false;
  function maybeStart() {
    if (started || location.hash.split('/')[0] !== '#solver-tab' || (window.SolverNav && window.SolverNav.current() !== 'shove')) return;
    started = true;
    changed();
  }
  window.addEventListener('hashchange', maybeStart);
  window.addEventListener('solver-tool', maybeStart);
  maybeStart();
  window.phlPushfold = state;      // read by the browser checks

  // ---------- the Play tab hook ----------
  const cache = new Map();         // stack -> solution, or 'loading'
  function handClass(hole) {
    if (!hole || hole.length !== 2) return null;
    const order = 'AKQJT98765432';
    const [a, b] = hole.map(c => [c[0], c[1]]);
    if (order.indexOf(a[0]) < 0 || order.indexOf(b[0]) < 0) return null;
    const [hi, lo] = order.indexOf(a[0]) <= order.indexOf(b[0]) ? [a, b] : [b, a];
    return hi[0] === lo[0] ? hi[0] + lo[0] : hi[0] + lo[0] + (hi[1] === lo[1] ? 's' : 'o');
  }
  // Which decision of the shove-or-fold model this view is, or null.
  function situation(view) {
    if (!view || view.variant !== 'nlhe' || view.terminal || view.street !== 'Preflop' || view.to_act !== view.seat || !view.legal) return null;
    const [small, big] = view.blinds || [];
    if (!small || big !== small * 2 || !view.start || view.start[0] !== view.start[1]) return null;   // the model's blinds only
    const stack = view.start[0] / big;
    if (stack > 20 || stack < 1) return null;
    return { stack };
  }
  // A view carries only the events since the previous one, so the hand's history is gathered here.
  let history = [], historyToken = null;
  window.pushfoldNote = function (view) {
    if (!view || !view.events) return;
    if (view.events.length === view.event_count || view.token !== historyToken) history = [];
    historyToken = view.token;
    history.push(...view.events);
  };
  window.pushfoldAdvice = function (view, redraw) {
    const s = situation(view);
    if (!s || historyToken !== view.token) return null;
    const acts = history.filter(e => e.t === 'act');
    const isSmall = view.seat === view.button;
    let role = null;
    if (isSmall && acts.length === 0) role = 'shove';
    else if (!isSmall && acts.length === 1 && acts[0].p !== view.seat && acts[0].allin && (acts[0].kind === 'raise' || acts[0].kind === 'bet')) role = 'call';
    if (!role) return null;
    const key = s.stack;
    const have = cache.get(key);
    if (!have) {
      cache.set(key, 'loading');
      api('pushfold', { stack_bb: key, ante: 0 }).then(out => { cache.set(key, out); redraw(); }, () => { cache.delete(key); });
      return null;
    }
    if (have === 'loading') return null;
    const name = handClass(view.hole);
    if (!name) return null;
    const i = have.classes.indexOf(name);
    const freq = role === 'shove' ? have.shove[i] : have.call[i];
    const box = text('div', '', 'solver-est pf-advice');
    box.id = 'solver-pushfold';
    box.append(text('strong', 'Shove-or-fold chart'),
      text('span', `At ${have.stack_bb} bb: ${role} ${pct(freq)} of the time with this hand (${name}).`),
      text('span', 'From the shove-or-fold model, where no other bet sizes exist. Not a solution to real Hold\'em.', 'solver-fine'));
    const more = text('a', 'See the full chart', 'solver-link');
    more.href = '#solver-tab/shove';
    more.onclick = () => {
      $id('pf-stack').value = String(have.stack_bb);
      $id('pf-stack').dispatchEvent(new Event('input', { bubbles: true }));
      const side = document.querySelector(`#pf-side button[data-side="${role}"]`);
      if (side) side.click();
    };
    box.append(more);
    return box;
  };
})();
