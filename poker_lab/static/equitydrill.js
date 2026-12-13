'use strict';
/* The equity guessing drill of the Solver tab (server side: equitydrill.py). You see a spot, guess your share of the pot if all the cards were dealt out
   and nobody folded, and then see the number from the site's own equity calculators with their own exact / sampled label. It estimates and counts:
   no answer is "correct" or "wrong" (within 5 points is "close"). The true figure never comes with the question; it arrives after the guess is sent.
   Page text is set with textContent only and the chart is SVG built with DOM calls. Keys: digits type the guess, Enter confirms, Enter again for next. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('equity-drill')) return;
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const SVGNS = 'http://www.w3.org/2000/svg';
  const svg = (tag, attrs, text) => { const e = document.createElementNS(SVGNS, tag); for (const k of Object.keys(attrs || {})) e.setAttribute(k, String(attrs[k])); if (text !== undefined) e.textContent = text; return e; };
  const SUITS = { c: ['♣', 'clubs'], d: ['♦', 'diamonds'], h: ['♥', 'hearts'], s: ['♠', 'spades'] };
  const RANK_NAMES = { A: 'ace', K: 'king', Q: 'queen', J: 'jack', T: 'ten' };
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const one = v => (v === null || v === undefined ? 'n/a' : Number(v).toFixed(1));
  const signed = v => (v === null || v === undefined ? 'n/a' : `${v > 0 ? '+' : v < 0 ? '-' : ''}${Math.abs(v).toFixed(1)}`);
  const pctOf = v => (v === null || v === undefined ? 'n/a' : `${Math.round(v * 100)}%`);
  const say = (id, text, error) => { const e = $(id); e.textContent = text || ''; e.classList.toggle('error', Boolean(error)); };

  const S = { cfg: null, run: null, q: null, answered: false, busy: false, view: 'setup', shownAt: 0, touched: false, deadline: 0, timer: null, done: false };

  // ---------------------------------------------------------------- the setup form
  function visible() {
    const opp = $('eqd-opponent').value, plo = $('eqd-game').value === 'plo';
    $('eqd-range-box').hidden = opp !== 'range';
    for (const o of $('eqd-opponent').options) o.disabled = plo && o.value !== 'hand';
    if (plo && opp !== 'hand') { $('eqd-opponent').value = 'hand'; $('eqd-range-box').hidden = true; }
    $('eqd-mine-note').hidden = $('eqd-opponent').value !== 'mine';
  }
  function readSetup() {
    const clock = $('eqd-clock-on').checked ? Number($('eqd-clock').value) : 0;
    if ($('eqd-clock-on').checked && (!Number.isInteger(clock) || clock < S.cfg.clock[0] || clock > S.cfg.clock[1])) throw Error(`The clock is ${S.cfg.clock[0]} to ${S.cfg.clock[1]} seconds a question.`);
    return { game: $('eqd-game').value, street: $('eqd-street').value, opponent: $('eqd-opponent').value, role: $('eqd-role').value, width: $('eqd-width').value, clock };
  }
  function fill(setup) {
    for (const [id, key] of [['eqd-game', 'game'], ['eqd-street', 'street'], ['eqd-opponent', 'opponent'], ['eqd-role', 'role'], ['eqd-width', 'width']]) {
      if (setup[key] && Array.from($(id).options).some(o => o.value === setup[key])) $(id).value = setup[key];
    }
    $('eqd-clock-on').checked = Boolean(setup.clock);
    if (setup.clock) $('eqd-clock').value = setup.clock;
    $('eqd-clock').disabled = !$('eqd-clock-on').checked;
    visible();
  }
  function loadConfig() { return S.cfg ? Promise.resolve() : (S.loading = S.loading || loadConfigNow().finally(() => { S.loading = null; })); }      // one load at a time: a second event must not rebuild the form over a link's settings
  async function loadConfigNow() {
    if (S.cfg) return;
    try { S.cfg = await api('equitydrill/setup', {}); } catch (e) { say('eqd-setup-msg', e.message, true); return; }
    const c = S.cfg;
    $('eqd-game').replaceChildren(...c.games.map(g => new Option(g.name, g.key)));
    $('eqd-street').replaceChildren(...c.streets.map(s => new Option(s.name, s.key)));
    $('eqd-opponent').replaceChildren(...c.opponents.map(o => new Option(o.name, o.key)));
    $('eqd-role').replaceChildren(new Option('Any of them', 'any'), ...c.roles.map(r => new Option(r.name, r.key)));
    $('eqd-width').replaceChildren(new Option('Any width', 'any'), ...c.widths.map(w => new Option(w.name, w.key)));
    $('eqd-count').replaceChildren(...c.counts.map(n => new Option(String(n), String(n))));
    $('eqd-street').value = 'mixed';
    $('eqd-clock').min = String(c.clock[0]);
    $('eqd-clock').max = String(c.clock[1]);
    $('eqd-def').textContent = c.definition;
    $('eqd-preset-note').textContent = c.preset_note;
    $('eqd-not-offered').textContent = c.not_offered;
    const saved = prefs.get('eqd.setup', null);
    if (saved && saved.setup) { fill(saved.setup); if (saved.count && c.counts.includes(saved.count)) $('eqd-count').value = String(saved.count); } else visible();
    runsList();
  }

  // ---------------------------------------------------------------- views
  function show(view) {
    S.view = view;
    $('eqd-setup').hidden = view !== 'setup';
    $('eqd-run').hidden = view !== 'run';
    $('eqd-results').hidden = view !== 'results';
    $('equity-drill').classList.toggle('eqd-running', view === 'run');
    if (view !== 'run') stopClock();
  }
  function cardEl(code) {
    const e = mk('span', `${code[0]}${SUITS[code[1]][0]}`, `eqd-card eqd-suit-${code[1]}`);
    e.setAttribute('aria-label', `${RANK_NAMES[code[0]] || code[0]} of ${SUITS[code[1]][1]}`);
    return e;
  }
  const cardsAria = cs => cs.map(c => `${RANK_NAMES[c[0]] || c[0]} of ${SUITS[c[1]][1]}`).join(', ');
  function row(label, cards, id) {
    const box = mk('div', undefined, 'eqd-row');
    box.id = id;
    box.append(mk('span', label, 'eqd-rowlabel'));
    const cs = mk('span', undefined, 'eqd-cardrow');
    cs.setAttribute('role', 'img');
    cs.setAttribute('aria-label', `${label}: ${cards.length ? cardsAria(cards) : 'none yet'}`);
    cs.append(...(cards.length ? cards.map(cardEl) : [mk('span', 'no board yet', 'fine')]));
    box.append(cs);
    return box;
  }

  // ---------------------------------------------------------------- a run
  function setBusy(on) {
    S.busy = on;
    $('eqd-start').disabled = on;
    $('eqd-confirm').disabled = on || S.answered;
    $('eqd-number').disabled = S.answered;
    $('eqd-slider').disabled = S.answered;
    $('eqd-next').disabled = on;
  }
  function stopClock() { if (S.timer) { clearInterval(S.timer); S.timer = null; } $('eqd-clock-left').hidden = true; }
  function startClock() {
    stopClock();
    const secs = S.run && S.run.clock;
    if (!secs) return;
    S.deadline = Date.now() + secs * 1000;
    const tick = () => {
      const left = Math.max(0, Math.ceil((S.deadline - Date.now()) / 1000));
      $('eqd-clock-left').hidden = false;
      $('eqd-clock-left').textContent = `${left} s left`;
      if (left <= 0 && !S.answered && !S.busy) { stopClock(); confirm(true); }
    };
    tick();
    S.timer = setInterval(tick, 250);
  }
  function showQuestion(q, progress) {
    S.q = q;
    S.answered = false;
    S.done = false;
    S.touched = false;
    show('run');
    const run = S.run;
    $('eqd-progress').textContent = `Question ${q.n}${run.planned ? ` of ${run.planned}` : ''} · seed ${run.seed}${q.from ? ` · ${q.from}` : ''}`;
    $('eqd-prompt').textContent = q.prompt;
    const spot = $('eqd-spot');
    const opp = q.opponent;
    const parts = [row('You hold', q.cards, 'eqd-hero'), row('Board', q.board, 'eqd-board')];
    if (opp.kind === 'hand') parts.push(row('Opponent holds', opp.cards, 'eqd-opp'));
    else {
      const box = mk('div', undefined, 'eqd-row');
      box.id = 'eqd-opp';
      box.append(mk('span', 'Opponent range', 'eqd-rowlabel'));
      const text = mk('span', undefined, 'eqd-range');
      text.append(mk('strong', `${opp.name} (teaching preset)`), mk('span', opp.notation, 'eqd-notation'),
        mk('span', `${opp.combos} combinations left${opp.combos !== opp.combos_total ? ` (${opp.combos_total} before the cards you can see are removed)` : ''}`, 'fine'));
      box.append(text);
      parts.push(box);
    }
    spot.replaceChildren(...parts);
    $('eqd-number').value = '';
    $('eqd-slider').value = '50';
    $('eqd-slider').classList.remove('touched');
    $('eqd-result').replaceChildren();
    $('eqd-figures').replaceChildren();
    $('eqd-next').hidden = true;
    $('eqd-confirm').hidden = false;
    $('eqd-answer-box').hidden = false;
    $('eqd-finish').hidden = false;
    say('eqd-run-msg', '');
    S.progress = progress || S.progress;
    S.shownAt = Date.now();
    setBusy(false);
    startClock();
    bring('eqd-run');
    $('eqd-number').focus({ preventScroll: true });
  }
  // scroll a section to the top of the space below the sticky bars (its scroll-margin-top in the CSS is their height; on a phone the bars scroll away)
  function bring(id) { $(id).scrollIntoView({ block: 'start' }); }
  function readGuess() {
    const raw = $('eqd-number').value.trim();
    if (raw === '') return null;
    const v = Number(raw);
    return Number.isInteger(v) && v >= 0 && v <= 100 ? v : NaN;
  }
  function syncFromNumber() {
    const v = readGuess();
    if (v !== null && !Number.isNaN(v)) { $('eqd-slider').value = String(v); $('eqd-slider').classList.add('touched'); }
    S.touched = true;
  }
  function syncFromSlider() {
    $('eqd-number').value = $('eqd-slider').value;
    $('eqd-slider').classList.add('touched');
    S.touched = true;
  }
  function tile(label, value, note) {
    const t = mk('div', undefined, 'eqd-tile');
    t.append(mk('small', label), mk('strong', value));
    if (note) t.append(mk('span', note));
    return t;
  }
  const countWord = b => (b.samples ? `${b.method === 'exact' ? ', ' + Number(b.samples).toLocaleString('en-US') + ' runouts' : ', ' + Number(b.samples).toLocaleString('en-US') + ' samples'}` : '');
  const basisText = b => `${b.method === 'table' ? 'From the shipped pre-flop table' : b.method === 'exact' ? 'Exact' : 'Sampled'}${countWord(b)}. ${b.note}`;
  function reveal(out) {
    const box = mk('div', undefined, 'eqd-reveal');
    box.id = 'eqd-reveal';
    const head = mk('div', undefined, 'eqd-tiles');
    head.id = 'eqd-tiles';
    head.append(tile('Your guess', out.timed_out ? 'none' : `${out.guess}%`), tile('Your share', `${one(out.true)}%`, 'if all the cards are dealt'),
      tile('Error', out.timed_out ? 'n/a' : `${signed(out.error)} points`, out.timed_out ? 'time ran out' : out.error > 0 ? 'you guessed high' : out.error < 0 ? 'you guessed low' : 'on the number'));
    const verdict = mk('p', out.lines[0], out.close ? 'eqd-line eqd-close' : 'eqd-line');
    verdict.id = 'eqd-verdict';
    box.append(verdict);
    for (const l of out.lines.slice(1)) box.append(mk('p', l, 'eqd-why'));
    box.append(mk('p', `Spot: ${out.question.matchup}.`, 'fine'));
    const label = mk('p', basisText(out.basis), 'fine eqd-basis');
    label.id = 'eqd-basis';
    box.append(label);
    $('eqd-figures').replaceChildren(head);
    $('eqd-result').replaceChildren(box);
  }
  async function start(body) {
    if (S.busy) return;
    if (!body) {
      let setup;
      try { setup = readSetup(); } catch (e) { say('eqd-setup-msg', e.message, true); return; }
      body = { setup, count: Number($('eqd-count').value) };
      const seed = $('eqd-seed').value.trim();
      if (seed) body.seed = seed;
    }
    setBusy(true);
    say('eqd-setup-msg', 'Dealing…');
    try {
      const out = await api('equitydrill/start', body);
      if (body.setup) prefs.set('eqd.setup', { setup: body.setup, count: body.count });
      S.run = out.run;
      say('eqd-setup-msg', '');
      showQuestion(out.question, null);
    } catch (e) {
      say('eqd-setup-msg', e.message, true);
      if (S.view === 'results') say('eqd-results-msg', e.message, true);
    } finally { setBusy(false); }
  }
  async function confirm(timedOut) {
    if (S.busy || S.answered || !S.q) return;
    let guess = readGuess();
    if (timedOut === true) { if (guess === null || Number.isNaN(guess)) guess = null; }
    else if (guess === null || Number.isNaN(guess)) { say('eqd-run-msg', 'Type a whole number from 0 to 100, or move the slider, then confirm.', true); $('eqd-number').focus(); return; }
    S.answered = true;
    stopClock();
    setBusy(true);
    say('eqd-run-msg', 'Working out the share…');
    try {
      const out = await api('equitydrill/answer', { run: S.run.id, n: S.q.n, guess, millis: Math.min(36000000, Date.now() - S.shownAt) });
      say('eqd-run-msg', '');
      S.progress = out.progress;
      reveal(out);
      const p = out.progress;
      $('eqd-progress').textContent = `Answered ${p.answered}${p.planned ? ` of ${p.planned}` : ''} · mean error ${p.mean_abs === null ? 'n/a' : one(p.mean_abs)} points · seed ${S.run.seed}`;
      const next = $('eqd-next');
      next.hidden = false;
      next.textContent = out.done ? 'See the score' : 'Next question';
      $('eqd-confirm').hidden = true;
      $('eqd-answer-box').hidden = true;
      S.done = out.done;
      setBusy(false);
      next.focus({ preventScroll: true });
      bring(window.matchMedia('(max-width: 520px)').matches ? 'eqd-hero' : 'eqd-run');
    } catch (e) {
      S.answered = false;
      say('eqd-run-msg', e.message, true);
      setBusy(false);
      if (S.run && S.run.clock && !S.timer) startClock();
    }
  }
  async function next() {
    if (S.busy || !S.answered) return;
    if (S.done) { finish(); return; }
    setBusy(true);
    try {
      const out = await api('equitydrill/question', { run: S.run.id });
      if (out.done) { await finish(); return; }
      showQuestion(out.question, out.progress);
    } catch (e) {
      say('eqd-run-msg', e.message, true);
    } finally { setBusy(false); }
  }
  async function finish() {
    if (!S.run) return;
    try {
      const out = await api('equitydrill/finish', { run: S.run.id });
      if (out.empty) { say('eqd-setup-msg', 'Nothing was answered, so nothing was kept.'); show('setup'); runsList(); return; }
      results(out);
    } catch (e) {
      say('eqd-run-msg', e.message, true);
    }
  }

  // ---------------------------------------------------------------- the score and the calibration chart
  function chart(questions) {
    const W = 380, M = 44, P = W - M - 14, X = v => M + v / 100 * P, Y = v => 14 + (100 - v) / 100 * P;
    const root = svg('svg', { viewBox: `0 0 ${W} ${W}`, role: 'img', class: 'eqd-svg', preserveAspectRatio: 'xMidYMid meet' });
    root.setAttribute('aria-label', 'Calibration chart: each dot is one question, your guess across and the true share up. Dots on the diagonal are guesses on the number.');
    root.id = 'eqd-chart-svg';
    for (const v of [0, 25, 50, 75, 100]) {
      root.append(svg('line', { x1: X(v), y1: Y(0), x2: X(v), y2: Y(100), class: 'eqd-grid' }), svg('line', { x1: X(0), y1: Y(v), x2: X(100), y2: Y(v), class: 'eqd-grid' }),
        svg('text', { x: X(v), y: Y(0) + 16, 'text-anchor': 'middle', class: 'eqd-tick' }, String(v)), svg('text', { x: X(0) - 8, y: Y(v) + 4, 'text-anchor': 'end', class: 'eqd-tick' }, String(v)));
    }
    root.append(svg('line', { x1: X(0), y1: Y(0), x2: X(100), y2: Y(100), class: 'eqd-diagonal' }),
      svg('text', { x: X(50), y: W - 4, 'text-anchor': 'middle', class: 'eqd-axis' }, 'Your guess (%)'),
      svg('text', { x: 12, y: Y(50), 'text-anchor': 'middle', class: 'eqd-axis', transform: `rotate(-90 12 ${Y(50)})` }, 'True share (%)'));
    for (const q of questions) {
      if (q.guess === null || q.guess === undefined) continue;
      const dot = svg('circle', { cx: X(q.guess), cy: Y(q.true), r: 5.5, class: `eqd-dot${q.close ? ' eqd-dot-close' : ''}` });
      dot.append(svg('title', {}, `Question ${q.n}: guessed ${q.guess}%, true ${one(q.true)}%`));
      root.append(dot);
    }
    return root;
  }
  function table(head, rows, id) {
    const t = mk('table', undefined, 'eqd-table');
    if (id) t.id = id;
    const h = mk('tr');
    head.forEach(x => h.append(mk('th', x)));
    t.append(h);
    rows.forEach(r => { const tr = mk('tr'); r.forEach(v => tr.append(mk('td', String(v)))); t.append(tr); });
    return t;
  }
  function results(out) {
    show('results');
    S.run = out.run;
    const sc = out.score, run = out.run;
    $('eqd-results-title').textContent = `Score · ${when(run.created)} · seed ${run.seed}`;
    say('eqd-results-msg', '');
    const tiles = mk('div', undefined, 'eqd-tiles');
    tiles.id = 'eqd-score-tiles';
    tiles.append(tile('Guessed', String(sc.n), sc.timeouts ? `${sc.timeouts} timed out, not scored` : run.planned ? `of ${run.planned}` : ''),
      tile('Mean error', sc.mean_abs === null ? 'n/a' : `${one(sc.mean_abs)} points`, 'average distance from the true share'),
      tile('Lean', sc.signed_mean === null ? 'n/a' : `${signed(sc.signed_mean)} points`, 'guess minus true, averaged: above 0 is high'),
      tile('Within 5 points', `${sc.within5} (${pctOf(sc.within5_share)})`, 'called close'),
      tile('Within 10 points', `${sc.within10} (${pctOf(sc.within10_share)})`));
    const lean = mk('p', sc.lean, 'eqd-lean');
    lean.id = 'eqd-lean';
    const fig = mk('figure', undefined, 'eqd-figure');
    fig.id = 'eqd-chart';
    fig.append(chart(out.questions), mk('figcaption', 'Each dot is one question: your guess across, the true share up. A dot on the diagonal is a guess on the number; above it you guessed low, below it you guessed high. Dots within 5 points of the diagonal are filled.', 'fine'));
    const worstBox = mk('div');
    worstBox.id = 'eqd-worst';
    worstBox.append(mk('h4', 'The three biggest misses'));
    if (!sc.worst.length) worstBox.append(mk('p', 'Nothing was guessed.', 'fine'));
    const list = mk('ul', undefined, 'eqd-worst');
    for (const w of sc.worst) {
      const li = mk('li');
      li.append(mk('span', `Question ${w.n}, ${w.street === 'preflop' ? 'pre-flop' : w.street}: ${w.matchup}. You guessed ${w.guess}%, the share was ${one(w.true)}% (${signed(w.error)} points). `));
      const b = mk('button', 'Try similar', 'secondary small');
      b.type = 'button';
      b.dataset.n = String(w.n);
      b.setAttribute('aria-label', `Try similar to question ${w.n}: ${w.matchup}`);
      b.addEventListener('click', () => start({ similar: { run: run.id, n: w.n }, count: run.planned && S.cfg.counts.includes(run.planned) ? run.planned : 10 }));
      li.append(b);
      list.append(li);
    }
    worstBox.append(list);
    const street = mk('div');
    street.append(mk('h4', 'Totals by street'), table(['Street', 'Guessed', 'Mean error (points)', 'Lean (points)', 'Within 5'],
      sc.by_street.map(s => [s.name, s.n, one(s.mean_abs), signed(s.signed_mean), s.within5]), 'eqd-by-street'));
    const every = mk('div');
    every.append(mk('h4', 'Every question'), table(['#', 'Street', 'Spot', 'You', 'True share', 'Error', 'Where the number came from'],
      out.questions.map(q => [q.n, q.street_name, q.matchup, q.guess === null ? 'none' : `${q.guess}%`, `${one(q.true)}%`, q.error === null ? 'n/a' : signed(q.error),
        `${q.basis.method}${countWord(q.basis).replace(/^, /, ' (')}${q.basis.samples ? ')' : ''}`]), 'eqd-every'));
    const notes = [];
    if (out.questions.some(q => q.opponent.kind === 'range')) notes.push(mk('p', S.cfg.preset_note, 'fine'));
    $('eqd-score').replaceChildren(tiles, lean, fig, worstBox, street, every, ...notes);
    bring('eqd-results');
  }
  async function runsList() {
    let out;
    try { out = await api('equitydrill/runs', {}); } catch (e) { return; }
    $('eqd-runs-box').hidden = !out.runs.length;
    $('eqd-runs').replaceChildren(...out.runs.map(r => {
      const li = mk('li');
      li.append(mk('span', `${when(r.created)} · seed ${r.seed} · ${r.answered}${r.planned ? ` of ${r.planned}` : ''} answered${r.mean_abs === null ? '' : ` · mean error ${one(r.mean_abs)} points, ${signed(r.signed_mean)} lean`} `));
      const score = mk('button', 'Score', 'secondary small');
      score.type = 'button';
      score.addEventListener('click', async () => { try { results(await api('equitydrill/results', { run: r.id })); } catch (e) { say('eqd-setup-msg', e.message, true); } });
      li.append(score);
      if (r.active && (!r.planned || r.answered < r.planned)) {
        const resume = mk('button', 'Resume', 'secondary small');
        resume.type = 'button';
        resume.addEventListener('click', async () => {
          try { const q = await api('equitydrill/question', { run: r.id }); S.run = r; if (q.done) { await finish(); return; } showQuestion(q.question, q.progress); } catch (e) { say('eqd-setup-msg', e.message, true); }
        });
        li.append(' ', resume);
      }
      return li;
    }));
  }

  // ---------------------------------------------------------------- wiring
  for (const id of ['eqd-game', 'eqd-opponent']) $(id).addEventListener('change', visible);
  $('eqd-clock-on').addEventListener('change', () => { $('eqd-clock').disabled = !$('eqd-clock-on').checked; });
  $('eqd-start').addEventListener('click', () => start());
  $('eqd-confirm').addEventListener('click', () => confirm());
  $('eqd-next').addEventListener('click', next);
  $('eqd-finish').addEventListener('click', finish);
  $('eqd-quit').addEventListener('click', () => { show('setup'); runsList(); });
  $('eqd-again').addEventListener('click', () => { show('setup'); runsList(); });
  $('eqd-number').addEventListener('input', syncFromNumber);
  $('eqd-slider').addEventListener('input', syncFromSlider);
  $('eqd-slider').addEventListener('pointerup', syncFromSlider);      // a tap that leaves the slider at 50 is a guess of 50
  document.addEventListener('keydown', e => {
    if (S.view !== 'run' || $('equity-drill').hidden || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (e.target.tagName || '').toLowerCase();
    if (e.key === 'Enter') {
      if (tag === 'button' || tag === 'a' || tag === 'select' || tag === 'textarea') return;      // a focused button does its own click
      e.preventDefault();
      if (S.answered) next(); else confirm();
    } else if (/^[0-9]$/.test(e.key) && !S.answered && e.target !== $('eqd-number') && tag !== 'select' && !(tag === 'input' && e.target.type !== 'range')) {
      e.preventDefault();
      const box = $('eqd-number');
      box.focus({ preventScroll: true });
      box.value = e.key;
      syncFromNumber();
    }
  });
  // A link from Tonight's plan (#solver-tab/equitydrill?game=nlhe&street=mixed&opponent=hand&count=10) sets the form up; the person still presses Start.
  function applyLink() {
    const p = window.SolverNav && window.SolverNav.takeParams('equitydrill');
    if (!p || !S.cfg) return;
    const setup = {};
    for (const k of ['game', 'street', 'opponent']) if (p.get(k)) setup[k] = p.get(k);
    fill(setup);
    const n = p.has('count') ? Number(p.get('count')) : NaN;
    if (S.cfg.counts.includes(n)) $('eqd-count').value = String(n);
    if (S.view !== 'run') { show('setup'); say('eqd-setup-msg', 'Set up from your plan. Press Start the drill when you are ready.'); }
  }
  async function maybeStart() {
    if (location.hash.split('/')[0] !== '#solver-tab') return;
    if (window.SolverNav && window.SolverNav.current() === 'equitydrill') { await loadConfig(); applyLink(); }
  }
  window.addEventListener('hashchange', maybeStart);
  window.addEventListener('solver-tool', maybeStart);
  window.EqDrillKit = { chart, table, tile, one, signed };      // the Stud and Razz trainer (studtrainer.js) draws its estimate score with these
  show('setup');
  maybeStart();
})();
