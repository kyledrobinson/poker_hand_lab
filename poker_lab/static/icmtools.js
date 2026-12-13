'use strict';
/* The ICM tools of the Solver tab (the server side is icm.py, icmtools.py and icmpushfold.py): the ICM calculator and the ICM shove-or-fold
   charts. Every number comes from the server and every one names the model, Malmuth-Harville. What is solved is "the solved two-player
   shove-or-fold game under the Malmuth-Harville model, with everyone else assumed to fold": never GTO, never optimal tournament play.
   Text is set with textContent only. window.IcmTools.openSpot(spot) opens the shove-or-fold tool with the stacks and prizes of a
   running tournament (the "Check this spot" link of the Play tab). */
(function () {
  const $id = id => document.getElementById(id);
  if (!$id('icm-calc') || !$id('icm-shove')) return;
  const fmt = n => Number(n).toLocaleString('en-US', { maximumFractionDigits: 2 });
  const text = (tag, content, cls) => { const e = document.createElement(tag); e.textContent = content; if (cls) e.className = cls; return e; };
  const words = name => `${name.slice(0, 2)}${name.length === 3 ? (name[2] === 's' ? ' suited' : ' offsuit') : ' pair'}`;
  const pct = v => (v <= 0 ? '0%' : v >= 0.995 ? '100%' : v < 0.005 ? '<1%' : `${Math.min(99, Math.max(1, Math.round(v * 100)))}%`);
  const CHANGED = 0.25;                                      // a hand is outlined when its frequency differs by this much from the chip-EV chart
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };

  function numbers(box) {
    const parts = box.value.split(/[\s,;]+/).filter(Boolean);
    if (!parts.length) return { error: 'Enter at least one number.' };
    const out = parts.map(p => (/^\d+(\.\d+)?$/.test(p) ? Number(p) : NaN));
    return out.some(v => Number.isNaN(v)) ? { error: 'Use plain numbers separated by commas or spaces.' } : { list: out };
  }
  function selectCount(select, n, value) {
    select.replaceChildren(...Array.from({ length: n }, (_, i) => new Option(String(i + 1), String(i + 1))));
    select.value = String(Math.min(n, Math.max(1, value)));
  }

  // ---------------------------------------------------------------- the calculator
  const C = { timer: null, ticket: 0 };
  function calcRun() {
    clearTimeout(C.timer);
    C.timer = setTimeout(calcLoad, 200);
  }
  async function calcLoad() {
    const ticket = ++C.ticket;
    const status = $id('icmc-status');
    const stacks = numbers($id('icmc-stacks')), payouts = numbers($id('icmc-payouts'));
    if (stacks.error || payouts.error) { status.textContent = `${stacks.error ? 'Stacks: ' + stacks.error : 'Prizes: ' + payouts.error}`; status.classList.add('error'); return; }
    const n = stacks.list.length;
    const hero = $id('icmc-hero'), villain = $id('icmc-villain');
    if (hero.options.length !== n) { selectCount(hero, n, 1); selectCount(villain, n, Math.min(2, n)); }
    status.classList.remove('error');
    status.textContent = 'Calculating…';
    let out;
    try {
      out = await api('icm/calc', { stacks: stacks.list, payouts: payouts.list, pair: [Number(hero.value), Number(villain.value)] });
    } catch (e) {
      if (ticket !== C.ticket) return;
      status.textContent = e.message;
      status.classList.add('error');
      $id('icmc-out').replaceChildren();
      return;
    }
    if (ticket !== C.ticket) return;
    calcDraw(out);
  }
  function calcDraw(out) {
    $id('icmc-status').textContent = `${out.model}: ${out.method === 'exact' ? 'exact' : `sampled, ${fmt(out.samples)} samples, seed ${out.seed}`}. Prize pool ${fmt(out.pool)}, ${out.paid} place${out.paid === 1 ? '' : 's'} paid.`;
    const sampled = out.method !== 'exact';
    const table = text('table', undefined, 'icm-table');
    table.id = 'icmc-table';
    const head = text('tr');
    ['Player', 'Chips', 'Chip share', 'Chip-EV prize', 'ICM prize (Malmuth-Harville)', 'ICM share of pool', 'ICM minus chip-EV'].concat(sampled ? ['Standard error'] : []).forEach(h => head.append(text('th', h)));
    table.append(head);
    out.rows.forEach(r => {
      const tr = text('tr');
      const cells = [String(r.player), fmt(r.stack), `${r.chip_pct.toFixed(2)}%`, fmt(r.chip_ev), fmt(r.equity), `${r.pct.toFixed(2)}%`, `${r.diff >= 0 ? '+' : ''}${fmt(r.diff)}`];
      if (sampled) cells.push(r.se === null ? '' : fmt(r.se));
      cells.forEach((v, i) => tr.append(text('td', v, i === 6 ? (r.diff >= 0 ? 'icm-up' : 'icm-down') : '')));
      table.append(tr);
    });
    const parts = [table];
    if (out.pair) {
      const p = out.pair;
      const line = p.factor === null ? `Bubble factor of player ${p.players[0]} against player ${p.players[1]}: not defined, because winning that all-in would not raise player ${p.players[0]}'s equity.`
        : `Bubble factor of player ${p.players[0]} against player ${p.players[1]}: ${p.factor.toFixed(3)}. An even-money all-in for ${fmt(p.risk)} chips needs ${(100 * p.required_equity).toFixed(1)}% of the pot to break even (chips alone would need 50%). Winning it adds ${fmt(p.win - p.now)} to player ${p.players[0]}'s equity, losing it costs ${fmt(p.now - p.lose)}.`;
      const el2 = text('p', line, 'icm-pair');
      el2.id = 'icmc-pair';
      parts.push(el2);
    }
    if (out.bubble) {
      const m = text('table', undefined, 'icm-table icm-matrix');
      m.id = 'icmc-matrix';
      const caption = text('caption', 'Bubble factor of the row player against the column player');
      m.append(caption);
      const h = text('tr');
      h.append(text('th', ''));
      out.rows.forEach(r => h.append(text('th', String(r.player))));
      m.append(h);
      out.bubble.forEach((row, i) => {
        const tr = text('tr');
        tr.append(text('th', String(i + 1)));
        row.forEach(v => tr.append(text('td', v === null ? '' : v.toFixed(2))));
        m.append(tr);
      });
      parts.push(m);
    } else {
      parts.push(text('p', 'The bubble-factor table is shown for up to 12 players with exact equities.', 'fine'));
    }
    parts.push(text('p', out.note, 'fine'));
    $id('icmc-out').replaceChildren(...parts);
    $id('icmc-define').textContent = out.definition;
  }
  $id('icmc-stacks').addEventListener('input', calcRun);
  $id('icmc-payouts').addEventListener('input', calcRun);
  $id('icmc-hero').addEventListener('change', calcRun);
  $id('icmc-villain').addEventListener('change', calcRun);
  $id('icmc-example').addEventListener('click', () => {
    $id('icmc-stacks').value = '1800, 4500, 3600, 3600';
    $id('icmc-payouts').value = '4500, 2700, 1800';
    calcRun();
  });

  // ---------------------------------------------------------------- shove or fold
  const S = { presets: null, side: prefs.get('icm.side', 'shove') === 'call' ? 'call' : 'shove', result: null, picked: null, ticket: 0, timer: null, prefilled: false };
  const grids = {};
  const makeGrid = (id, which) => new HandGrid($id(id), {
    mode: 'view',
    label: (name, v) => `${words(name)}: ${S.side === 'shove' ? 'shove' : 'call'} ${pct(v)} (${which})`,
    paintCell: (name, value, cell) => {
      const r = S.result;
      let changed = false;
      if (r && which === 'ICM') {
        const i = r.classes.indexOf(name);
        changed = Math.abs((S.side === 'shove' ? r.shove_shift : r.call_shift)[i]) >= CHANGED;
      }
      cell.classList.toggle('icm-changed', changed);
    },
    onPick: name => { S.picked = name; grids.icm.select(name); grids.chips.select(name); readout(); },
  });
  grids.icm = makeGrid('icms-grid-icm', 'ICM');
  grids.chips = makeGrid('icms-grid-chips', 'chip-EV');

  function spotFields() {
    const stacks = numbers($id('icms-stacks')), payouts = numbers($id('icms-payouts'));
    if (stacks.error) return { error: 'Stacks: ' + stacks.error };
    if (payouts.error) return { error: 'Prizes: ' + payouts.error };
    const whole = id => { const v = $id(id).value.trim(); return /^\d+$/.test(v) ? Number(v) : NaN; };
    const sb = whole('icms-sb'), bb = whole('icms-bb'), ante = whole('icms-ante');
    if (stacks.list.some(v => !Number.isInteger(v))) return { error: 'Stacks must be whole numbers of chips.' };
    if ([sb, bb, ante].some(v => Number.isNaN(v))) return { error: 'The blinds and the ante must be whole numbers.' };
    return { spot: { stacks: stacks.list, payouts: payouts.list, sb, bb, ante, shover: Number($id('icms-shover').value) || 1, caller: Number($id('icms-caller').value) || 2 } };
  }
  function syncPlayers(n, shover, caller) {
    const a = $id('icms-shover'), b = $id('icms-caller');
    if (a.options.length !== n) { selectCount(a, n, shover || 1); selectCount(b, n, caller || Math.min(2, n)); }
    if (shover) a.value = String(shover);
    if (caller) b.value = String(caller);
  }
  function setSpot(spot, note) {
    $id('icms-stacks').value = spot.stacks.join(', ');
    $id('icms-payouts').value = spot.payouts.join(', ');
    $id('icms-sb').value = spot.sb;
    $id('icms-bb').value = spot.bb;
    $id('icms-ante').value = spot.ante;
    syncPlayers(spot.stacks.length, spot.shover, spot.caller);
    const box = $id('icms-prefill');
    box.hidden = !note;
    box.textContent = note || '';
    S.picked = null;
    run();
  }
  function run() {
    clearTimeout(S.timer);
    S.timer = setTimeout(load, 250);
  }
  async function load() {
    const ticket = ++S.ticket;
    const status = $id('icms-status');
    const stacksNow = numbers($id('icms-stacks'));
    if (stacksNow.list) syncPlayers(stacksNow.list.length, Number($id('icms-shover').value), Number($id('icms-caller').value));
    const f = spotFields();
    if (f.error) { status.textContent = f.error; status.classList.add('error'); return; }
    status.classList.remove('error');
    status.textContent = 'Solving…';
    try {
      const out = await api('icm/pushfold', f.spot);
      if (ticket !== S.ticket) return;
      S.result = out;
      draw();
    } catch (e) {
      if (ticket !== S.ticket) return;
      status.textContent = e.message;
      status.classList.add('error');
    }
  }
  function tile(label, value, note) {
    const t = text('div', '', 'pf-tile');
    t.append(text('small', label), text('strong', value));
    if (note) t.append(text('span', note, 'note'));
    return t;
  }
  function draw() {
    const r = S.result;
    if (!r) return;
    const values = Object.fromEntries(r.classes.map((c, i) => [c, 0]));
    const set = (grid, key) => grid.setValues(Object.fromEntries(r.classes.map((c, i) => [c, (S.side === 'shove' ? r[key].shove : r[key].call)[i]])));
    set(grids.icm, 'icm');
    set(grids.chips, 'chips');
    const who = S.side === 'shove' ? 'shover' : 'caller';
    $id('icms-cap-icm').textContent = `ICM (Malmuth-Harville): the ${who}${S.side === 'shove' ? ` shoves ${r.icm.shove_pct.toFixed(1)}% of hands` : ` calls ${r.icm.call_pct.toFixed(1)}% of hands`}. Outlined: ${Math.round(CHANGED * 100)} points or more away from the chip chart.`;
    $id('icms-cap-chips').textContent = `Chip-EV, the same spot counted in chips: the ${who}${S.side === 'shove' ? ` shoves ${r.chips.shove_pct.toFixed(1)}% of hands` : ` calls ${r.chips.call_pct.toFixed(1)}% of hands`}.`;
    const rp = r.risk_premium;
    const sp = r.spot;
    $id('icms-tiles').replaceChildren(
      tile('Hands shoved', `${r.icm.shove_pct.toFixed(1)}%`, `by the shover under ICM; ${r.chips.shove_pct.toFixed(1)}% counting chips only`),
      tile('Hands called', `${r.icm.call_pct.toFixed(1)}%`, `by the caller under ICM; ${r.chips.call_pct.toFixed(1)}% counting chips only`),
      tile('Risk premium of the caller', rp.points === null ? 'not defined' : `${rp.points >= 0 ? '+' : ''}${rp.points.toFixed(1)} points`,
        rp.points === null ? '' : `the caller needs ${(100 * rp.caller_icm).toFixed(1)}% to call under ICM against ${(100 * rp.caller_chips).toFixed(1)}% counting chips only`),
      tile('Bubble factor', rp.bubble_factor === null ? 'not defined' : rp.bubble_factor.toFixed(3), 'of the caller against the shover, for the all-in of the smaller stack'),
      tile('Distance from equilibrium', `${(100 * r.nash_conv_pool_share).toFixed(5)}% of the pool`,
        `nash_conv: what each side could still gain by best-responding, added up (${fmt(r.nash_conv_units)} prize units). ${r.icm.converged ? `Under the stop level after ${r.icm.iterations} iterations` : `Stop level not reached in ${r.icm.iterations} iterations`}.`),
      tile('Effective stack', `${sp.effective_bb} bb`, `${fmt(sp.effective)} chips at risk on a call; the bigger stack keeps the rest`),
      tile('Equity table error', `±${r.equity_max_se_points.toFixed(2)} points`, `matchup equities sampled (${fmt(r.equity_samples)} boards)`));
    $id('icms-status').textContent = `Solved in ${r.seconds.toFixed(2)} s (ICM and chip-EV). Player ${sp.shover} shoves from the small blind, player ${sp.caller} can call from the big blind, the other ${sp.n - 2} fold.`;
    $id('icms-assumptions').textContent = `${r.model_phrase}. ${r.assumptions} ${r.risk_premium.text} ${r.stop_rule} ${r.not_claimed}`;
    $id('icms-saved').hidden = true;
    readout();
  }
  function readout() {
    const r = S.result, name = S.picked;
    const box = $id('icms-readout');
    if (!r) return;
    if (!name) { box.replaceChildren(text('p', 'Click a hand on either chart to see what to do with it.')); return; }
    const i = r.classes.indexOf(name);
    const lines = [
      `Shover with ${words(name)}: shove ${pct(r.icm.shove[i])} under ICM, ${pct(r.chips.shove[i])} counting chips only.`,
      `Caller with ${words(name)} facing a shove: call ${pct(r.icm.call[i])} under ICM, ${pct(r.chips.call[i])} counting chips only.`,
    ];
    const edge = r.icm.shove_edge[i], call = r.icm.call_edge[i];
    if (edge !== null) lines.push(`Shoving is worth ${(edge * 100).toFixed(3)}% of the prize pool more than folding, under the model.`);
    if (call !== null) lines.push(`Calling is worth ${(call * 100).toFixed(3)}% of the prize pool more than folding.`);
    box.replaceChildren(text('strong', `${words(name)} (${name})`), ...lines.map(l => text('p', l)),
      text('p', 'Values are shares of the prize pool against the other player\'s strategy in this model.', 'fine'));
  }
  async function loadPresets() {
    if (S.presets) return;
    try {
      S.presets = (await api('icm/presets', {})).presets;
    } catch (e) {
      $id('icms-status').textContent = e.message;
      return;
    }
    const box = $id('icms-presets');
    box.replaceChildren(...S.presets.map(p => {
      const b = text('button', p.name, 'secondary small');
      b.type = 'button';
      b.dataset.preset = p.key;
      b.title = p.about;
      b.onclick = () => { setSpot(p.spot, p.about); };
      return b;
    }));
    if (!S.prefilled) setSpot(S.presets[0].spot, S.presets[0].about);
  }
  for (const id of ['icms-stacks', 'icms-payouts', 'icms-sb', 'icms-bb', 'icms-ante']) $id(id).addEventListener('input', () => { $id('icms-prefill').hidden = true; run(); });
  for (const id of ['icms-shover', 'icms-caller']) $id(id).addEventListener('change', run);
  for (const button of document.querySelectorAll('#icms-side button')) {
    button.setAttribute('aria-pressed', String(button.dataset.side === S.side));
    button.addEventListener('click', () => {
      S.side = button.dataset.side;
      prefs.set('icm.side', S.side);
      for (const b of document.querySelectorAll('#icms-side button')) b.setAttribute('aria-pressed', String(b === button));
      draw();
    });
  }
  $id('icms-save').addEventListener('click', async () => {
    const f = spotFields();
    const note = $id('icms-saved');
    note.hidden = false;
    note.classList.remove('error');
    if (f.error) { note.textContent = f.error; note.classList.add('error'); return; }
    try {
      const out = await api('icm/save', { ...f.spot, name: $id('icms-name').value });
      const parts = [text('span', `${out.note} `)];
      for (const s of out.spots) {
        const b = text('button', s.spot === 'open-btn' ? 'Drill the shove chart' : 'Drill the call chart', 'secondary small');
        b.type = 'button';
        b.dataset.spot = s.spot;
        b.onclick = () => { if (window.DrillsUI) DrillsUI.open({ kind: 'chart', set: out.id, spot: s.spot, note: `Setup filled in from the ICM shove-or-fold tool: ${out.name}. Press Start the drill.` }); };
        parts.push(b);
      }
      note.replaceChildren(...parts);
    } catch (e) {
      note.textContent = e.message;
      note.classList.add('error');
    }
  });

  // ---------------------------------------------------------------- opening, and the link from a running tournament
  function maybeStart() {
    const tool = window.SolverNav ? window.SolverNav.current() : '';
    if (location.hash.split('/')[0] !== '#solver-tab') return;
    if (tool === 'icm') calcRun();
    if (tool === 'icm-shove') loadPresets().then(() => { if (!S.result) run(); });
  }
  window.addEventListener('hashchange', maybeStart);
  window.addEventListener('solver-tool', maybeStart);
  maybeStart();
  function openSpot(spot) {
    S.prefilled = true;
    setSpot({ stacks: spot.stacks, payouts: spot.payouts, sb: spot.sb, bb: spot.bb, ante: spot.ante, shover: spot.shover, caller: spot.caller },
      'The stacks, prizes and blinds of your tournament right now, with you shoving from the small blind and the biggest other stack able to call. Everyone else is assumed to fold. Change anything you like.');
    location.hash = '#solver-tab/icm-shove';
    if (window.SolverNav) window.SolverNav.open('icm-shove');
    loadPresets();
  }
  window.IcmTools = { openSpot, state: S };
})();
