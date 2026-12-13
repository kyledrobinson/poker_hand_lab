'use strict';
/* "Solve this hand" on the Hands tab: the setup step, the job panel (progress, stop, continue, delete), the solved
   line beside Decision maths, the whole-range view, the "solved" chip on review rows, the top-bar indicator and the
   list of stored solves. All page text is set with textContent. The server does the work; nothing here is a result
   until the server says so. */
(function () {
  const SV = window.SolverView;
  const { mk, pctText, chipText, evText, className } = SV;
  const q = id => document.getElementById(id);
  const S = {
    out: null, ref: null, body: null, solve: null, overlay: null, token: 0, step: 0,
    poll: null, ovAt: 0, estTimer: null, estToken: 0, grids: {}, sizes: {}, view: null, startOpts: null, building: false,
  };
  const LIVE = ['queued', 'running', 'stopping'];
  const NAMES = { flop: 'flop', turn: 'turn', river: 'river' };

  function dur(s) {
    s = Math.max(0, Math.round(s));
    if (s < 90) return `${s} s`;
    if (s < 5400) return `${Math.round(s / 60)} min`;
    return `${(s / 3600).toFixed(1)} hours`;
  }
  const pot = v => `${(+v).toFixed(v < 1 ? 2 : 1)}%`;
  const mbText = mb => (mb >= 1000 ? `${(mb / 1000).toFixed(1)} GB` : `${Math.round(mb)} MB`);
  const say = (id, text) => { q(id).textContent = text; };

  // ---------- the hand and its stored solves ----------
  // A pot-limit Omaha hand cannot be solved here, but its river can go to the PLO river solver (plo.js).
  function showPloLink(out) {
    const box = q('sh-plo');
    if (!box) return;
    const spot = window.PloRiverUI ? PloRiverUI.spotFrom(out) : null;
    box.hidden = !spot;
    q('sh-plo-open').onclick = event => { event.preventDefault(); if (spot) PloRiverUI.prefill(spot); };
  }

  async function load(out) {
    const token = ++S.token;
    stopPoll();
    Object.assign(S, { out, solve: null, overlay: null, body: null, ref: null });
    q('sh-setup').hidden = true; q('sh-run').hidden = true; q('sh-open').hidden = true;
    showPloLink(out);
    q('sh-solves').replaceChildren();
    say('sh-progress', ''); q('sh-spark').replaceChildren();
    paintOverlay();
    const ref = window.HandsUI && HandsUI.ref ? HandsUI.ref() : null;
    S.ref = ref;
    say('sh-intro', 'Checking what can be solved here…');
    if (!ref) {
      say('sh-intro', 'Save this hand first (or open it from the Played list) and it can be solved. A solve is stored against a saved hand.');
      return;
    }
    let body;
    try { body = await api('solve/plan', ref); } catch (err) { if (token === S.token) say('sh-intro', err.message); return; }
    if (token !== S.token) return;
    S.body = body;
    if (!compute && window.Compute) compute = window.Compute.build(q('sh-compute'), schedule);
    if (compute && body.compute) compute.update(body.compute);
    paintCardChoice(body.compute && body.compute.card_queue);
    if (!body.solvable) { say('sh-intro', body.no_solver ? body.reason : `This hand cannot be solved. ${body.reason}`); return; }
    const p = body.plan;
    say('sh-intro', `Solves the ${p.street}${p.street === 'river' ? '' : ' onward'}, heads-up, starting on the earliest street with exactly two players left and neither all-in. ${body.honest}`);
    q('sh-open').hidden = false;
    renderSolves(q('sh-solves'), body.solves, false);
    const best = body.solves.find(s => ['done', 'stopped'].includes(s.status) && s.has_state) || body.solves.find(s => LIVE.includes(s.status));
    if (best) attach(best);
  }

  async function refreshSolves() {
    if (!S.ref) return;
    try {
      const out = await api('solve/list', { hand_ref: S.body ? S.body.hand_ref : null });
      renderSolves(q('sh-solves'), out.solves, false);
    } catch (err) { /* the list is a convenience; the run panel shows real errors */ }
  }

  // ---------- setup ----------
  function openSetup() {
    if (!S.body) return;
    q('sh-setup').hidden = false;
    q('sh-open').hidden = true;
    fillSetup(S.body);
    requestAnimationFrame(() => q('sh-setup').scrollIntoView({ block: 'nearest' }));
  }

  function fillSetup(body) {
    S.building = true;
    const p = body.plan;
    const startBox = q('sh-start-box'), start = q('sh-start');
    startBox.hidden = p.available.length < 2;
    start.replaceChildren(...p.available.map(s => { const o = mk('option', `${s}${s === p.available[0] ? ' (earliest possible)' : ''}`); o.value = s; return o; }));
    start.value = p.street;
    say('sh-line', body.line.text);
    q('sh-line').dataset.kind = body.line.kind;
    const blocked = new Set(p.board);
    for (const side of ['oop', 'ip']) {
      if (!S.grids[side]) S.grids[side] = new HandGrid(q(`sh-grid-${side}`), { mode: 'select', onChange: () => { if (!S.building) { count(side); schedule(); } } });
      S.grids[side].setRange(body.ranges[side]);
      const who = p.sides[side];
      q(`sh-${side}-title`).textContent = `${side === 'oop' ? 'Out of position' : 'In position'}: ${who.name} (${who.position})`;
      say(`sh-src-${side}`, body.ranges.sources[side]);
      count(side, blocked);
      offerShown(side, body);
    }
    say('sh-range-notes', body.ranges.notes.join(' ') + ` The forced-in hands get a small weight floor (${body.floor}), so the solve is not told the answer.`);
    buildStreets(body);
    S.building = false;
    say('sh-error', '');
    schedule();
  }

  // "Start <name>'s range from the hands they have shown here": offered only when that player has at least 30 shown-down
  // Hold'em hands in this database. The server picks the comparable spot (this hand's position group and preflop line).
  async function offerShown(side, body) {
    const box = q(`sh-shown-${side}-box`), btn = q(`sh-shown-${side}`);
    box.hidden = true;
    say(`sh-shown-${side}-msg`, '');
    if (!S.ref || S.ref.source !== 'played') return;
    const p = body.plan, token = S.token, who = p.sides[side];
    let out;
    try {
      out = await api('players/shown-range', { session: S.ref.session, id: S.ref.id, seat: who.index, limit: body.ranges.limit, board: p.board, cards: who.cards });
    } catch (err) { return; }
    if (token !== S.token || S.body !== body || !out.available) return;
    btn.textContent = `Start ${out.name}'s range from the hands they have shown here`;
    box.hidden = false;
    btn.onclick = () => {
      S.building = true;
      S.grids[side].setRange(out.range);
      S.building = false;
      say(`sh-src-${side}`, `${out.label} Basis: ${out.basis}. ${out.honest}`);
      say(`sh-shown-${side}-msg`, `${out.classes} hand types from ${out.used} shown hands${out.note ? `. ${out.note}` : ''} Edit the grid or the text before solving.`);
      count(side);
      schedule();
    };
  }

  function count(side, blocked) {
    blocked = blocked || new Set(S.body.plan.board);
    const n = SV.liveCount(S.grids[side].getRange(), blocked);
    const limit = S.body.ranges.limit;
    const box = q(`sh-count-${side}`);
    box.textContent = `${n} hand${n === 1 ? '' : 's'} (limit ${limit} for the ${S.body.plan.street}; over it the lowest-weight hands are trimmed, and you will be told)`;
    box.classList.toggle('over', n > limit);
  }

  const frac = f => +(f * 100).toFixed(1);
  function parseSizes(text, label) {
    const toks = String(text).replace(/%/g, ' ').split(/[\s,;]+/).filter(Boolean);
    const out = [];
    for (const t of toks) {
      const v = Number(t);
      if (!Number.isFinite(v) || v <= 0) throw Error(`${label}: "${t}" is not a size. Use numbers like 33, 75 (percent of the pot).`);
      out.push(v / 100);
    }
    return out;
  }
  const merge = (locked, extra) => {
    const all = [...locked];
    for (const v of extra) if (!all.some(x => Math.abs(x - v) < 0.0005)) all.push(v);
    return all.sort((a, b) => a - b);
  };

  function buildStreets(body) {
    const p = body.plan, box = q('sh-streets');
    S.sizes = {};
    box.replaceChildren();
    for (const st of p.streets) {
      const cfg = body.streets[st], actual = (p.actual && p.actual[st]) || { bets: [], raises: [] };
      const id = `sh-st-${st}`;
      const sec = mk('fieldset', undefined, 'sh-street');
      sec.append(mk('legend', `Bet sizes on the ${st}`));
      const lockedBets = actual.bets || [], lockedRaises = actual.raises || [];
      const extra = list => list.filter(v => !(list === cfg.bets ? lockedBets : lockedRaises).some(x => Math.abs(x - v) < 0.0005));
      if (lockedBets.length || lockedRaises.length) {
        const row = mk('p', undefined, 'fine sh-locked');
        row.append(`Used in this hand (always in the tree): `, mk('strong', [...lockedBets.map(v => `bet ${frac(v)}%`), ...lockedRaises.map(v => `raise ${frac(v)}%`)].join(', ')));
        sec.append(row);
      }
      const bets = mk('input'); bets.type = 'text'; bets.id = `${id}-bets`; bets.value = extra(cfg.bets).map(frac).join(', ');
      bets.autocomplete = 'off'; bets.inputMode = 'decimal';
      const raises = mk('input'); raises.type = 'text'; raises.id = `${id}-raises`; raises.value = extra(cfg.raises).map(frac).join(', ');
      raises.autocomplete = 'off'; raises.inputMode = 'decimal';
      const allin = mk('input'); allin.type = 'checkbox'; allin.id = `${id}-allin`; allin.checked = cfg.allin;
      const rall = mk('input'); rall.type = 'checkbox'; rall.id = `${id}-rallin`; rall.checked = cfg.raise_allin;
      const maxr = mk('select'); maxr.id = `${id}-maxr`;
      for (const n of [0, 1, 2, 3]) { const o = mk('option', n === 0 ? 'No raises' : `Up to ${n} raise${n > 1 ? 's' : ''}`); o.value = n; maxr.append(o); }
      maxr.value = String(cfg.max_raises);
      const lab = (text, ctl) => { const l = mk('label', text); l.append(ctl); return l; };
      const chk = (text, ctl) => { const l = mk('label', undefined, 'sh-check'); l.append(ctl, ` ${text}`); return l; };
      const row = mk('div', undefined, 'sh-street-row');
      row.append(lab('Other bet sizes, % of the pot', bets), lab('Raise sizes, % of the pot after calling', raises), lab('Raises', maxr), chk('All-in bet', allin), chk('All-in raise', rall));
      sec.append(row);
      box.append(sec);
      S.sizes[st] = { bets, raises, allin, rall, maxr, lockedBets, lockedRaises };
      for (const c of [bets, raises, allin, rall, maxr]) c.addEventListener('input', schedule);
    }
  }

  function readSpec() {
    const body = S.body, p = body.plan;
    const streets = {};
    for (const st of p.streets) {
      const c = S.sizes[st];
      streets[st] = {
        bets: merge(c.lockedBets, parseSizes(c.bets.value, `${st} bets`)),
        raises: merge(c.lockedRaises, parseSizes(c.raises.value, `${st} raises`)),
        allin: c.allin.checked, raise_allin: c.rall.checked, max_raises: Number(c.maxr.value),
      };
    }
    return { street: p.street, board: p.board, pot: p.pot, stack: p.stack, oop: S.grids.oop.getRange(), ip: S.grids.ip.getRange(), streets };
  }
  let compute = null;
  const options = () => {
    const budget = q('sh-budget').value;
    return { ...(compute ? compute.values() : {}), target: Number(q('sh-target').value), ...(budget === 'target' ? {} : { budget: Number(budget) }) };
  };
  // Server mode only: a plan that may use the graphics card queue gets a choice of where the solve runs. The controls are made here, so the
  // local page has none. Nothing is sent unless the card is chosen: the server's own processor stays the default.
  const where = () => (q('sh-where-card') && q('sh-where-card').checked ? { where: 'card' } : {});
  function radio(id, name, text, checked) {
    const input = document.createElement('input');
    input.type = 'radio'; input.name = 'sh-where'; input.id = id; input.checked = checked;
    const label = document.createElement('label');
    label.className = 'sh-where-option';
    label.append(input, ' ' + text);
    return label;
  }
  function paintCardChoice(card) {
    let box = q('sh-where');
    if (!card || !card.allowed) { if (box) box.remove(); return; }
    if (!box) {
      box = document.createElement('fieldset');
      box.id = 'sh-where'; box.className = 'sh-where';
      const legend = document.createElement('legend');
      legend.textContent = 'Where should this solve run?';
      const note = document.createElement('p');
      note.id = 'sh-where-note'; note.className = 'fine'; note.setAttribute('role', 'status'); note.setAttribute('aria-live', 'polite');
      box.append(legend, radio('sh-where-server', 'server', 'This server (processor)', true), radio('sh-where-card', 'card', 'Graphics card queue', false), note);
      box.onchange = () => paintCardChoice(S.body && S.body.compute && S.body.compute.card_queue);
      const anchor = q('sh-compute-line');
      anchor.parentNode.insertBefore(box, anchor.nextSibling);
    }
    const card_on = q('sh-where-card').checked;
    const minutes = card.minutes_left == null ? '' : ` You have about ${Math.floor(card.minutes_left)} graphics card minutes left today.`;
    q('sh-where-note').textContent = !card_on ? '' : (card.online ? 'The graphics card is ready. Your solve joins the line and runs when it is your turn.' : card.offline_text) + minutes;
  }

  function schedule() {
    if (S.building) return;
    clearTimeout(S.estTimer);
    say('sh-estimate', 'Working out the size of this solve…');
    S.estTimer = setTimeout(estimate, 350);
  }

  async function estimate() {
    const token = ++S.estToken;
    let spec;
    try { spec = readSpec(); } catch (err) { say('sh-estimate', err.message); return; }
    try {
      const out = await api('solve/estimate', { ...S.ref, spec, ...options() });
      if (token !== S.estToken) return;
      const bits = [`${out.decision_nodes} decision points`, `${out.combos.oop} and ${out.combos.ip} hands`];
      const text = `${bits.join(', ')}. Estimate: ${out.seconds < 1 ? 'under a second' : `about ${dur(out.seconds)}`} and ${mbText(out.memory_mb)} to reach ${options().target}% of the pot `
        + `(roughly ${out.iterations_estimate} iterations). It is an estimate; real solves can take half as long or twice as long.`;
      say('sh-estimate', out.over_budget ? `${text} That is longer than the time budget you picked, so it would stop at the budget with a partly solved answer.` : text);
      say('sh-compute-line', out.compute ? out.compute.line : '');
      if (out.line) { say('sh-line', out.line.text); q('sh-line').dataset.kind = out.line.kind; }
      say('sh-error', '');
      q('sh-start-btn').disabled = false;
    } catch (err) {
      if (token !== S.estToken) return;
      say('sh-estimate', '');
      say('sh-compute-line', '');
      say('sh-error', err.message);
      q('sh-start-btn').disabled = true;
    }
  }

  async function start(ev) {
    ev.preventDefault();
    let spec;
    try { spec = readSpec(); } catch (err) { say('sh-error', err.message); return; }
    q('sh-start-btn').disabled = true;
    say('sh-error', '');
    try {
      const row = await api('solve/start', { ...S.ref, spec, ...options(), ...where() });
      q('sh-setup').hidden = true;
      q('sh-open').hidden = false;
      say('sh-intro', row.reused ? 'This exact solve already exists, so it is shown straight away.' : 'Started. It runs in the background and keeps going if you close the page.');
      attach(row);
      refreshSolves();
      Indicator.tick();
    } catch (err) {
      say('sh-error', err.message);
      q('sh-start-btn').disabled = false;
    }
  }

  async function startFrom(select) {
    try {
      S.body = await api('solve/plan', { ...S.ref, start: select.value });
      if (!S.body.solvable) { say('sh-error', S.body.reason); return; }
      fillSetup(S.body);
    } catch (err) { say('sh-error', err.message); }
  }

  // ---------- one solve: progress and the overlay ----------
  function attach(row) {
    S.solve = row; S.overlay = null;
    q('sh-run').hidden = false;
    renderRun(row);
    fetchOverlay();
    if (LIVE.includes(row.status)) startPoll();
  }

  function startPoll() {
    stopPoll();
    S.poll = setInterval(tick, 1500);
  }
  function stopPoll() { if (S.poll) { clearInterval(S.poll); S.poll = null; } }

  async function tick() {
    if (!S.solve) return stopPoll();
    const id = S.solve.id;
    try {
      const row = await api('solve/status', { solve: id });
      if (!S.solve || S.solve.id !== id) return;
      S.solve = row;
      renderRun(row);
      if (LIVE.includes(row.status)) {
        if (row.status === 'running' && Date.now() - S.ovAt > 4000) fetchOverlay();
      } else {
        stopPoll();
        fetchOverlay();
        refreshSolves();
        Indicator.tick();
      }
    } catch (err) { say('sh-progress', err.message); stopPoll(); }
  }

  async function fetchOverlay() {
    if (!S.solve) return;
    const id = S.solve.id;
    S.ovAt = Date.now();
    try {
      const out = await api('solve/overlay', { solve: id });
      if (!S.solve || S.solve.id !== id) return;
      S.overlay = out.overlay;
      if (out.solve && !LIVE.includes(S.solve.status)) S.solve = out.solve;
      paintOverlay();
    } catch (err) { /* the run panel carries the status */ }
  }

  function spark(history, target) {
    const box = q('sh-spark');
    box.replaceChildren();
    const pts = history.filter(h => h[2] > 0);
    if (pts.length < 2) return;
    const W = 240, H = 44, logs = pts.map(h => Math.log10(h[2]));
    const lo = Math.min(...logs, Math.log10(target)) - 0.1, hi = Math.max(...logs) + 0.1;
    const y = v => H - 2 - ((v - lo) / (hi - lo)) * (H - 4);
    const NS = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(NS, 'svg');
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', `Exploitability over the run, from ${pot(pts[0][2])} to ${pot(pts[pts.length - 1][2])} of the pot (log scale)`);
    const line = document.createElementNS(NS, 'polyline');
    line.setAttribute('points', pts.map((h, i) => `${(i / (pts.length - 1) * (W - 4) + 2).toFixed(1)},${y(Math.log10(h[2])).toFixed(1)}`).join(' '));
    line.setAttribute('class', 'sh-spark-line');
    const goal = document.createElementNS(NS, 'line');
    goal.setAttribute('x1', 0); goal.setAttribute('x2', W);
    goal.setAttribute('y1', y(Math.log10(target)).toFixed(1)); goal.setAttribute('y2', y(Math.log10(target)).toFixed(1));
    goal.setAttribute('class', 'sh-spark-goal');
    svg.append(goal, line);
    box.append(svg);
  }

  function cardWaitText(r) {
    const c = r.card;
    const bits = [`Waiting for the graphics card${c.position ? `, place ${c.position} in line` : ''}`];
    if (c.estimate_seconds != null) bits.push(`about ${dur(c.estimate_seconds)} before it starts (${c.estimate_note || 'an estimate'})`);
    if (c.hold) bits.push(c.hold);
    if (c.offline_text) bits.push(c.offline_text);
    return bits.join(' · ');
  }

  function runText(r) {
    const e = r.exploitability_pct;
    const reach = e == null ? 'not measured yet' : `${pot(e)} of the pot`;
    switch (r.status) {
      case 'queued': if (r.card) return cardWaitText(r);
        return `Waiting in the queue${r.queue_position ? `, position ${r.queue_position}` : ''}. One solve runs at a time.`;
      case 'running': case 'stopping': {
        const parts = [`${r.status === 'stopping' ? 'Stopping and saving' : 'Solving'}: iteration ${r.iterations}`, `${dur(r.seconds)} elapsed`, `exploitability ${reach} (target ${pot(r.target_pct)})`];
        if (r.eta_seconds != null) parts.push(r.eta_seconds <= 0 ? 'at the target' : `about ${dur(r.eta_seconds)} left (an estimate)`);
        else parts.push('time left: not enough progress to estimate yet');
        if (r.memory_mb) parts.push(`${mbText(r.memory_mb)} in use`);
        return parts.join(' · ');
      }
      case 'done': return `Done: ${reach} after ${r.iterations} iterations in ${dur(r.seconds)}${r.reached_target ? ` (target ${pot(r.target_pct)} reached)` : ` (target ${pot(r.target_pct)} not reached)`}.`;
      case 'stopped': return `Stopped at ${reach} after ${r.iterations} iterations in ${dur(r.seconds)} (target ${pot(r.target_pct)}). The answer below is partial, and can be continued.`;
      case 'interrupted': return `Interrupted (the app was closed while this was solving). ${r.has_state ? `The last saved state, ${r.iterations} iterations, is kept.` : 'Nothing was saved, so it needs to start again.'}`;
      default: return r.note || `This solve ended with an error.`;
    }
  }

  function renderRun(r) {
    const live = LIVE.includes(r.status);
    q('sh-progress').textContent = runText(r) + (r.note && !['error'].includes(r.status) ? ` ${r.note}` : '')
      + (r.compute && r.compute.label ? ` Engine: ${r.compute.label}.` : '');
    q('sh-stop').hidden = !(r.status === 'running' || r.status === 'queued');
    q('sh-stop').textContent = r.card && r.status === 'queued' ? 'Cancel this solve' : 'Stop and keep the best so far';
    paintSwitch(r);
    paintFeedback(r);
    q('sh-resume').hidden = live || !r.resumable;
    q('sh-resume').textContent = r.has_state ? 'Continue solving (exact: picks up where it stopped)' : 'Start again (restarted from scratch)';
    q('sh-delete').disabled = false;
    q('sh-delete').textContent = 'Delete this solve';
    spark(r.history || [], r.target_pct);
  }

  // A solve still waiting for the card can run on the server's processor instead (the route exists in server mode only).
  function paintSwitch(r) {
    let btn = q('sh-switch');
    const wanted = !!(r.card && r.status === 'queued' && r.card.state === 'queued');
    if (!wanted) { if (btn) btn.hidden = true; return; }
    if (!btn) {
      btn = document.createElement('button');
      btn.id = 'sh-switch'; btn.type = 'button'; btn.className = 'secondary small';
      btn.textContent = 'Use the processor instead';
      btn.onclick = () => control('switch');
      q('sh-stop').after(btn);
    }
    btn.hidden = false;
  }

  // "Was this solve useful?": asked once per finished solve, optional, and it never blocks anything. Only the site owner reads the answers.
  function paintFeedback(r) {
    let box = q('sh-feedback');
    if (!(r.feedback && r.feedback.ask) || LIVE.includes(r.status)) { if (box) box.remove(); return; }
    if (box && box.dataset.solve === r.id) return;
    if (box) box.remove();
    box = document.createElement('div');
    box.id = 'sh-feedback'; box.className = 'sh-feedback'; box.dataset.solve = r.id;
    const ask = document.createElement('p');
    ask.textContent = 'Was this solve useful?';
    const note = document.createElement('textarea');
    note.id = 'sh-fb-note'; note.maxLength = 500; note.rows = 2; note.setAttribute('aria-label', 'Anything to add (optional, 500 characters at most)');
    note.placeholder = 'Anything to add? (optional)';
    const send = async (body) => {
      try { await api('account/solve-feedback', { solve: r.id, ...body }); box.remove(); say('sh-progress', 'Thank you. Your answer goes to the site owner only.'); }
      catch (err) { say('sh-progress', err.message); }
    };
    const button = (id, text, body) => { const b = document.createElement('button'); b.id = id; b.type = 'button'; b.className = 'secondary small'; b.textContent = text; b.onclick = () => send(body); return b; };
    const row = document.createElement('div');
    row.className = 'buttons';
    row.append(button('sh-fb-yes', 'Yes', { useful: true, note: '' }), button('sh-fb-no', 'Not really', { useful: false, note: '' }), button('sh-fb-dismiss', 'No thanks', { dismiss: true }));
    for (const id of ['sh-fb-yes', 'sh-fb-no']) { const b = row.querySelector('#' + id); b.onclick = () => send({ useful: id === 'sh-fb-yes', note: note.value }); }
    box.append(ask, note, row);
    q('sh-run').append(box);
  }

  async function control(kind) {
    if (!S.solve) return;
    try {
      const row = await api(`solve/${kind}`, { solve: S.solve.id, ...(kind === 'resume' ? { ...options(), ...where() } : {}) });
      if (kind === 'delete') {
        if (row.stopping) { say('sh-progress', 'Stopping first, then it is deleted.'); startPoll(); return; }
        S.solve = null; S.overlay = null; stopPoll();
        q('sh-run').hidden = true;
        paintOverlay();
      } else {
        S.solve = row;
        renderRun(row);
        if (LIVE.includes(row.status)) startPoll();
      }
      refreshSolves();
      Indicator.tick();
    } catch (err) { say('sh-progress', err.message); }
  }

  let askDelete = null;
  function confirmDelete(btn, run) {
    if (askDelete === btn) { askDelete = null; run(); return; }
    askDelete = btn;
    const old = btn.textContent;
    btn.textContent = 'Really delete? Click again';
    setTimeout(() => { if (askDelete === btn) { askDelete = null; btn.textContent = old; } }, 4000);
  }

  // ---------- the solved line beside Decision maths ----------
  function currentDecision(step) {
    const o = S.overlay;
    if (!o) return null;
    let found = null;
    for (const d of o.decisions) if (d.frame <= step) found = d;
    return found;
  }

  function stateText(o) {
    const info = o.info, e = o.exploitability;
    const base = `exploitability ${e && e.pct_pot != null ? pot(e.pct_pot) : '?'} of the pot (about ${evText(e.chips)} chips)`;
    if (info.partial) return `Partial answer, still solving (iteration ${info.iterations}): ${base}. It will change as the solve goes on.`;
    if (info.status === 'stopped' && !(info.exploitability_pct != null && info.exploitability_pct <= info.target_pct)) return `Stopped early (iteration ${info.iterations}): ${base}. Target was ${pot(info.target_pct)}.`;
    return `${info.iterations} iterations: ${base}.`;
  }

  function paintOverlay() {
    const o = S.overlay;
    const panel = q('hand-solved');
    panel.hidden = !o;
    q('solved-range').hidden = true;
    decorate();
    if (!o) return;
    show(S.step);
  }

  function show(step) {
    S.step = step;
    const o = S.overlay;
    if (!o || !S.out) return;
    const d = currentDecision(step);
    const stale = d && d.frame !== step;
    q('hand-solved').classList.toggle('dim', Boolean(stale));
    say('hs-state', stateText(o));
    q('hs-open').hidden = true;
    q('solved-range').hidden = true;
    const table = q('hs-table');
    table.replaceChildren();
    const actor = q('hs-actor');
    actor.replaceChildren();
    if (!d) {
      actor.textContent = 'No solved decision yet';
      say('hs-verdict', `Step to an action on the ${o.street} or later to see what the solve says about it.`);
      say('hs-note', '');
      return;
    }
    actor.append(mk('strong', d.name), ` · ${d.street} · ${d.kind}${d.amount ? ` ${chipText(d.amount)}` : ''}`);
    if (stale) actor.append(mk('span', ' No decision on this step. Showing the last one.', 'hm-stale'));
    const approx = o.approximate_from != null && d.frame >= o.approximate_from;
    say('hs-note', approx ? `Approximate from here: ${d.note || 'the real line left the tree earlier, so the values are for the nearest tree line.'}` : (d.note || ''));
    if (d.status !== 'ok') {
      say('hs-verdict', d.note || 'This action is not in the solved tree, so there is nothing to compare it with.');
      return;
    }
    const m = d.mine, node = d.node;
    const head = mk('tr');
    head.append(mk('th', 'Action'), mk('th', m ? `${m.hand}` : 'Mix'), mk('th', 'EV'));
    const tbody = mk('tbody');
    node.actions.forEach((a, i) => {
      const tr = mk('tr');
      if (i === d.taken) tr.className = 'hs-taken';
      const name = mk('th', undefined);
      name.append(SV.actionName(a), i === d.taken ? mk('span', ' taken', 'hs-tag') : '');
      const freq = m ? (m.reaches ? pctText(m.strategy[i]) : 'n/a') : pctText(node.freq ? node.freq[i] : 0);
      const evc = m ? `${evText(m.action_ev[i])} (${m.evs_bb[i].toFixed(2)} bb)` : '';
      tr.append(name, mk('td', freq), mk('td', evc));
      tbody.append(tr);
    });
    const thead = mk('thead'); thead.append(head);
    table.replaceChildren(thead, tbody);
    verdict(d, o);
    if (S.solve && !LIVE.includes(S.solve.status) && d.steps) {
      const b = q('hs-open');
      b.hidden = false;
      b.onclick = () => { if (window.SolvedUI) SolvedUI.open(S.solve.id, d.steps); };
    }
    paintRange(d, o);
  }

  function verdict(d, o) {
    const m = d.mine;
    if (!m) { say('hs-verdict', `${d.name}'s actual hand is not in the solved range at this spot, so only the range view below applies.`); return; }
    if (!m.reaches) { say('hs-verdict', `${m.hand} is in the range only at the small forced weight, and the solved strategy never gets it here. The values show what each action would be worth.`); return; }
    const bound = o.exploitability.chips / (o.bb || 1);
    const give = m.given_up_bb;
    let text;
    if (m.given_up <= 1e-9) text = `${d.taken_label} is the best action for ${m.hand} on these ranges.`;
    else if (m.too_close) text = `Too close to call at this accuracy: the difference between ${d.taken_label} and ${m.best_label} (${give.toFixed(2)} bb) is smaller than the solve's own error (exploitability about ${bound.toFixed(2)} bb).`;
    else if (give < 0.1) text = `Within 0.1 bb of the best action (${m.best_label}) on these ranges.`;
    else text = `Gave up about ${give.toFixed(1)} bb on these ranges compared with ${m.best_label}.`;
    say('hs-verdict', text + (d.approximate ? ' This action is approximated by the nearest size in the tree.' : ''));
  }

  let rangeView = null;
  function paintRange(d, o) {
    const sec = q('solved-range');
    sec.hidden = false;
    const side = d.side;
    q('sr-title').textContent = 'The whole range at this spot';
    const who = o.sides[side];
    q('sr-sub').textContent = `${who.name} (${who.position}) to act on the ${d.street}, board ${d.board.join(' ')}. The grid shows how the solved range splits; ${who.name}'s hand ${who.cards.join(' ')} is outlined. `
      + 'The ranges are assumptions. Change them and the answer changes.';
    if (!rangeView) rangeView = SV.nodeView('sl');
    const res = { players: o.players, hands: o.hands, classes: o.classes };
    rangeView.hero = {};
    for (const s of ['oop', 'ip']) if (o.sides[s].cards.length === 2) rangeView.hero[s] = { cls: className(o.sides[s].cards[0], o.sides[s].cards[1]) };
    rangeView.resetPick();
    rangeView.cls = rangeView.hero[side] ? rangeView.hero[side].cls : null;
    rangeView.render(res, { ...d.node, children: d.children }, { step() {}, picked() {} });
  }

  // ---------- chips on the review rows ----------
  function decorate() {
    const o = S.overlay;
    for (const old of document.querySelectorAll('#hr-list .hr-solved')) old.remove();
    if (!o) return;
    const byFrame = new Map(o.decisions.map(d => [d.frame, d]));
    for (const b of document.querySelectorAll('#hr-list .hr-row')) {
      const d = byFrame.get(Number(b.dataset.frame));
      if (!d || d.status !== 'ok') continue;
      const key = b.querySelector('.hr-key');
      if (!key) continue;
      const m = d.mine;
      const chip = mk('span', 'solved', 'hr-solved');
      chip.title = o.info.partial ? 'Partly solved: the answer can still change' : `Solved to ${o.exploitability.pct_pot != null ? pot(o.exploitability.pct_pot) : '?'} of the pot`
        + (m && m.reaches ? `. ${m.given_up_bb >= 0.1 ? `Gave up about ${m.given_up_bb.toFixed(1)} bb` : 'Within 0.1 bb of the best'}` : '');
      key.append(' ', chip);
    }
  }

  // ---------- stored solves ----------
  function renderSolves(ul, rows, showHand) {
    ul.replaceChildren(...rows.map(r => solveItem(r, showHand)));
    if (ul.id === 'sh-solves') offerCompare(rows);
    if (!rows.length) ul.append(mk('li', showHand ? 'No solved hands yet.' : 'No stored solves for this hand yet.', 'fine'));
  }

  // ---------- compare two solves of this hand ----------
  function offerCompare(rows) {
    const done = rows.filter(r => ['done', 'stopped'].includes(r.status) && r.has_state);
    const box = q('sh-cmp-box');
    box.hidden = done.length < 2;
    if (done.length < 2) { q('sh-cmp-out').hidden = true; return; }
    const keepA = q('sh-cmp-a').value, keepB = q('sh-cmp-b').value;
    for (const id of ['sh-cmp-a', 'sh-cmp-b']) {
      q(id).replaceChildren(...done.map(r => {
        const o = mk('option', `${r.street} · ${r.exploitability_pct == null ? '?' : pot(r.exploitability_pct)} of the pot · ${r.iterations} it · ${r.started ? r.started.slice(0, 16).replace('T', ' ') : ''}`);
        o.value = r.id;
        return o;
      }));
    }
    q('sh-cmp-a').value = done.some(r => r.id === keepA) ? keepA : done[0].id;
    q('sh-cmp-b').value = done.some(r => r.id === keepB) && keepB !== q('sh-cmp-a').value ? keepB : done[1].id;
  }
  const stratText = (side) => side.actions.map((a, i) => `${a} ${Math.round(side.strategy[i] * 100)}%`).join(', ');
  const evText2 = (side) => side.actions.map((a, i) => `${a} ${side.ev_bb[i] > 0 ? '+' : ''}${side.ev_bb[i]}`).join(', ');
  function setupText(s) {
    const sizes = Array.isArray(s.bets) ? `bets ${s.bets.join('/')} of the pot` : '';
    const eng = s.computed_with ? `, computed with ${s.computed_with}` : '';
    return `${s.hands.oop} out-of-position and ${s.hands.ip} in-position hands${sizes ? `, ${sizes}` : ''}${eng}`;
  }
  async function runCompare() {
    const msg = q('sh-cmp-msg'), out = q('sh-cmp-out');
    msg.textContent = ''; msg.classList.remove('error'); out.hidden = true;
    const a = q('sh-cmp-a').value, b = q('sh-cmp-b').value;
    if (a === b) { msg.textContent = 'Pick two different solves.'; msg.classList.add('error'); return; }
    q('sh-cmp-go').disabled = true;
    try {
      const r = await api('solve/compare', { a, b });
      const figure = (side, name) => (r.locks && r.locks.solve === side.id
        ? `${name} solve: has locked strategies, so it has no exploitability figure; its four numbers are below (${setupText(side)}).`
        : `${name} solve: exploitable for at most ${pot(side.exploitability_pct)} of the pot (${setupText(side)}).`);
      q('sh-cmp-expl').textContent = `${figure(r.a, 'First')} ${figure(r.b, 'Second')}`;
      const table = q('sh-cmp-table');
      const head = mk('tr');
      for (const h of ['Decision', 'You did', 'First solve: strategy', 'First solve: EV in bb', 'Second solve: strategy', 'Second solve: EV in bb']) head.append(mk('th', h));
      const thead = mk('thead'); thead.append(head);
      const tbody = mk('tbody');
      for (const d of r.decisions) {
        const tr = mk('tr');
        tr.append(mk('th', `${d.street} · ${d.name} (${d.position})`), mk('td', d.taken || ''));
        for (const k of ['a', 'b']) {
          const side = d[k];
          if (side.status !== 'ok') { const td = mk('td', side.note || 'No solved strategy here'); td.colSpan = 2; tr.append(td); continue; }
          tr.append(mk('td', stratText(side)), mk('td', evText2(side)));
        }
        tbody.append(tr);
      }
      if (!r.decisions.length) { const tr = mk('tr'); tr.append(mk('td', 'The two solves share no decisions.')); tbody.append(tr); }
      table.replaceChildren(thead, tbody);
      q('sh-cmp-note').textContent = r.note;
      SolverView.renderLockCompare(q('sh-cmp-locks'), r.locks || null);
      out.hidden = false;
    } catch (err) { msg.textContent = err.message; msg.classList.add('error'); } finally { q('sh-cmp-go').disabled = false; }
  }
  q('sh-cmp-go').addEventListener('click', runCompare);

  function solveItem(r, showHand) {
    const li = mk('li', undefined, 'sh-solve');
    li.dataset.solve = r.id;
    const e = r.exploitability_pct;
    const label = `${r.title || r.hand_ref} · ${r.street} · ${r.status}${e != null ? ` · ${pot(e)} of the pot` : ''} · ${r.iterations} it · ${dur(r.seconds)}${r.compute && r.compute.label ? ` · ${r.compute.label}` : ''}`;
    li.append(mk('span', label, 'sh-solve-text'));
    const row = mk('span', undefined, 'sh-solve-btns');
    const btn = (text, fn, id) => { const b = mk('button', text, 'secondary small'); b.type = 'button'; b.onclick = fn; row.append(b); return b; };
    btn('Open', () => openSolve(r));
    if (r.status === 'running' || r.status === 'queued') btn('Stop', async () => { await api('solve/stop', { solve: r.id }); Indicator.tick(); refreshAll(); });
    if (!LIVE.includes(r.status) && r.resumable) btn(r.has_state ? 'Continue' : 'Start again', async () => { await api('solve/resume', { solve: r.id }); Indicator.tick(); refreshAll(); });
    const del = btn('Delete', () => confirmDelete(del, async () => {
      try { await api('solve/delete', { solve: r.id }); } catch (err) { /* already gone */ }
      if (S.solve && S.solve.id === r.id) { S.solve = null; S.overlay = null; q('sh-run').hidden = true; paintOverlay(); }
      Indicator.tick(); refreshAll();
    }));
    li.append(row);
    return li;
  }

  async function openSolve(r) {
    const mine = S.body && S.body.hand_ref === r.hand_ref;
    if (!mine) {
      const [first, ...rest] = r.hand_ref.split('/');
      if (r.source === 'played' && window.HandsUI) await HandsUI.openPlayed(first, rest.join('/'), 'decision');
      else if (window.HandsUI) await HandsUI.openAt(r.hand_ref);
      location.hash = '#hands';
      await waitFor(() => S.body && S.body.hand_ref === r.hand_ref && !S.building);
    }
    attach(r);
    q('solve-hand').scrollIntoView({ block: 'nearest' });
  }

  function waitFor(test) {
    return new Promise(resolve => {
      let n = 0;
      const t = setInterval(() => { if (test() || ++n > 80) { clearInterval(t); resolve(); } }, 100);
    });
  }

  async function refreshAll() {
    await refreshSolves();
    if (q('db-box').open) await refreshDb();
  }

  async function refreshDb() {
    try { renderSolves(q('db-solves'), (await api('solve/list', {})).solves, true); } catch (err) { say('db-solve-note', err.message); }
  }

  // ---------- batch ----------
  async function batchPlan() {
    const session = window.PlayedHands && PlayedHands.openSession ? PlayedHands.openSession() : null;
    const note = q('db-solve-note');
    if (!session) { note.textContent = 'Open one played session first (in the Played list), then solve all its hands.'; q('db-solve-go').hidden = true; return; }
    note.textContent = 'Counting the solvable hands…';
    try {
      const out = await api('solve/batch-plan', { session });
      const skipped = out.skipped.length ? ` ${out.skipped.length} hand${out.skipped.length === 1 ? '' : 's'} cannot be solved (for example: ${out.skipped[0].reason}).` : '';
      note.textContent = `${out.count} hand${out.count === 1 ? '' : 's'} to solve with the default setup${out.already ? ` (${out.already} already solved)` : ''}; estimated ${dur(out.seconds)} in total, one after another. `
        + `The ranges are guesses you can change per hand afterwards.${skipped}`;
      q('db-solve-go').hidden = out.count === 0;
      q('db-solve-go').dataset.session = session;
    } catch (err) { note.textContent = err.message; }
  }
  async function batchGo() {
    const session = q('db-solve-go').dataset.session;
    try {
      const out = await api('solve/batch-start', { session });
      q('db-solve-note').textContent = `Queued ${out.started} solve${out.started === 1 ? '' : 's'}.`;
      q('db-solve-go').hidden = true;
      Indicator.tick(); refreshDb();
    } catch (err) { q('db-solve-note').textContent = err.message; }
  }

  // ---------- the top bar ----------
  const Indicator = {
    timer: null, rows: [],
    async tick() {
      clearTimeout(this.timer);
      if (document.documentElement.dataset.liveSeat) {                 // at a private table (page open or a seat held): live help is refused there, so do not ask
        this.rows = []; this.paint();
        this.timer = setTimeout(() => this.tick(), 3000);
        return;
      }
      let out;
      try { out = await api('solve/active', {}); } catch (err) { return; }
      this.rows = out.active;
      this.paint();
      clearTimeout(this.timer);
      this.timer = setTimeout(() => this.tick(), out.active.length ? 2500 : 8000);
    },
    paint() {
      const a = q('solve-indicator');
      let stop = q('solve-ind-stop');
      const run = this.rows.find(r => r.status === 'running' || r.status === 'stopping') || this.rows[0];
      if (!run) { a.hidden = true; if (stop) stop.hidden = true; return; }
      const waiting = this.rows.filter(r => r !== run).length;
      const e = run.exploitability_pct;
      a.textContent = run.status === 'queued' ? `Solving: queued, position ${run.queue_position || 1}`
        : `Solving: ${dur(run.seconds)}, ${e == null ? 'measuring' : pot(e)} → target ${pot(run.target_pct)}`;
      if (waiting) a.textContent += ` (+${waiting} waiting)`;
      a.hidden = false;
      a.title = 'Open the hand being solved';
      a.onclick = ev => { ev.preventDefault(); openSolve(run); };
      if (!stop) {
        stop = mk('button', 'Stop', 'secondary small solve-ind-stop');
        stop.id = 'solve-ind-stop';
        stop.type = 'button';
        a.after(stop);
      }
      stop.hidden = false;
      stop.onclick = async () => { try { await api('solve/stop', { solve: run.id }); } catch (err) { /* finished already */ } this.tick(); };
    },
  };

  // ---------- wiring ----------
  q('sh-open').onclick = openSetup;
  q('sh-cancel').onclick = () => { q('sh-setup').hidden = true; q('sh-open').hidden = false; };
  q('sh-setup').addEventListener('submit', start);
  q('sh-start').addEventListener('change', ev => startFrom(ev.target));
  for (const id of ['sh-target', 'sh-budget']) q(id).addEventListener('change', schedule);
  q('sh-stop').onclick = () => control('stop');
  q('sh-resume').onclick = () => control('resume');
  q('sh-delete').onclick = e => confirmDelete(e.currentTarget, () => control('delete'));
  q('db-box').addEventListener('toggle', () => { if (q('db-box').open) refreshDb(); });
  q('db-solve-plan').onclick = batchPlan;
  q('db-solve-go').onclick = batchGo;

  window.SolveHand = {
    load, show, decorate,
    overlay: () => S.overlay,
    solve: () => S.solve,
    refresh: refreshAll,
    indicator: Indicator,
    has: () => Boolean(S.overlay),
  };
  Indicator.tick();
  if (window.HandsUI && HandsUI.hasHand() && HandsUI.result) load(HandsUI.result());
})();
