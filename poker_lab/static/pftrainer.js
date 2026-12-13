'use strict';
/* The short-stack trainer of the Solver tab (server side: pushfoldring.py, pftrainer.py). Shove, call or fold from any seat at a table of 2 to 9,
   graded on the server against ONE named reference: a simplified shove-or-fold model in which at most one player calls, with prize equity by
   Malmuth-Harville or by chips. It is never called GTO, optimal or correct play; every panel carries the model sentence and the measured gap.
   Nothing is graded in the browser. Page text is set with textContent only. Keys: S shove, C call, F fold, N next question. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('pf-trainer') || !window.HandGrid) return;
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const SUITS = { c: ['♣', 'clubs'], d: ['♦', 'diamonds'], h: ['♥', 'hearts'], s: ['♠', 'spades'] };
  const RANK_NAMES = { A: 'ace', K: 'king', Q: 'queen', J: 'jack', T: 'ten' };
  const GRADE = { correct: 'Matches the model', mixed: 'Mixed in the model: accepted', wrong: 'Differs from the model' };
  const words = name => `${name.slice(0, 2)}${name.length === 3 ? (name[2] === 's' ? ' suited' : ' offsuit') : ' pair'}`;
  const pct = v => (v === null || v === undefined ? 'n/a' : v <= 0 ? '0%' : v >= 0.995 ? '100%' : v < 0.005 ? '<1%' : `${Math.min(99, Math.max(1, Math.round(v * 100)))}%`);
  const signed = (v, digits) => (v === null || v === undefined ? 'n/a' : `${v >= 0 ? '+' : '-'}${Math.abs(v).toFixed(digits)}`);
  const fmt = n => Number(n).toLocaleString('en-US', { maximumFractionDigits: 2 });
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const say = (id, text, error) => { const e = $(id); e.textContent = text || ''; e.classList.toggle('error', Boolean(error)); };

  const S = { cfg: null, run: null, q: null, answered: false, shownAt: 0, busy: false, view: 'setup', progress: null, preset: 'custom' };
  const FIELDS = ['pft-players', 'pft-sb', 'pft-bb', 'pft-ante', 'pft-hero-lo', 'pft-hero-hi', 'pft-others-mode', 'pft-others-bb', 'pft-others-low', 'pft-others-high',
    'pft-prize-mode', 'pft-left', 'pft-avg', 'pft-payouts', 'pft-types'];

  // ---------------------------------------------------------------- the setup form
  function fill(setup) {
    $('pft-players').value = setup.players;
    $('pft-sb').value = setup.sb;
    $('pft-bb').value = setup.bb;
    $('pft-ante').value = setup.ante;
    $('pft-hero-lo').value = setup.hero_bb[0];
    $('pft-hero-hi').value = setup.hero_bb[1];
    $('pft-others-mode').value = setup.others.mode;
    $('pft-others-bb').value = setup.others.bb !== undefined ? setup.others.bb : 20;
    $('pft-others-low').value = setup.others.low !== undefined ? setup.others.low : 10;
    $('pft-others-high').value = setup.others.high !== undefined ? setup.others.high : 40;
    $('pft-prize-mode').value = setup.prize.mode;
    $('pft-left').value = setup.prize.left !== undefined ? setup.prize.left : Math.max(setup.players, 20);
    $('pft-avg').value = setup.prize.avg_bb !== undefined ? setup.prize.avg_bb : 20;
    $('pft-payouts').value = setup.prize.payouts ? setup.prize.payouts.join(', ') : '';
    $('pft-types').value = setup.types || 'mixed';
    visible();
  }
  function visible() {
    const random = $('pft-others-mode').value === 'random', table = $('pft-prize-mode').value === 'table';
    $('pft-others-equal-box').hidden = random;
    $('pft-others-low-box').hidden = !random;
    $('pft-others-high-box').hidden = !random;
    $('pft-left-box').hidden = !table;
    $('pft-avg-box').hidden = !table;
    $('pft-payouts-box').hidden = !table;
  }
  function number(id, label) {
    const raw = $(id).value.trim();
    const v = raw === '' ? NaN : Number(raw);
    if (Number.isNaN(v)) throw Error(`${label}: enter a number.`);
    return v;
  }
  function readSetup() {
    const setup = {
      players: number('pft-players', 'Players at the table'), sb: number('pft-sb', 'Small blind'), bb: number('pft-bb', 'Big blind'), ante: number('pft-ante', 'Ante'),
      hero_bb: [number('pft-hero-lo', 'Your stack from'), number('pft-hero-hi', 'Your stack to')], types: $('pft-types').value,
    };
    if ($('pft-others-mode').value === 'equal') setup.others = { mode: 'equal', bb: number('pft-others-bb', 'The other stacks') };
    else setup.others = { mode: 'random', low: number('pft-others-low', 'The other stacks from'), high: number('pft-others-high', 'The other stacks to') };
    if ($('pft-prize-mode').value === 'chips') setup.prize = { mode: 'chips' };
    else {
      const parts = $('pft-payouts').value.split(/[\s,;]+/).filter(Boolean).map(Number);
      if (!parts.length || parts.some(v => Number.isNaN(v))) throw Error('Prizes: use plain numbers separated by commas or spaces.');
      setup.prize = { mode: 'table', payouts: parts, left: number('pft-left', 'Players left'), avg_bb: number('pft-avg', 'The average stack') };
    }
    return setup;
  }
  function loadPreset(key) {
    const p = S.cfg.presets.find(x => x.key === key);
    if (!p) return;
    S.preset = key;
    fill(p.setup);
    const note = $('pft-preset-note');
    note.hidden = false;
    note.textContent = p.note;
    $('pft-preset').value = key;
  }
  function edited() {
    S.preset = 'custom';
    $('pft-preset').value = 'custom';
    $('pft-preset-note').hidden = true;
    visible();
  }
  function loadConfig() { return S.cfg ? Promise.resolve() : (S.loading = S.loading || loadConfigNow().finally(() => { S.loading = null; })); }      // one load at a time: a second event must not rebuild the form over a link's settings
  async function loadConfigNow() {
    if (S.cfg) return;
    try {
      S.cfg = await api('pftrainer/setup', {});
    } catch (e) {
      say('pft-setup-msg', e.message, true);
      return;
    }
    const sel = $('pft-preset');
    sel.replaceChildren(...S.cfg.presets.map(p => new Option(p.name, p.key)), new Option('My own setup', 'custom'));
    const saved = prefs.get('pft.setup', null);
    try {
      if (!saved || !saved.setup) throw Error('none');
      fill(saved.setup);
      S.preset = S.cfg.presets.some(x => x.key === saved.preset) ? saved.preset : 'custom';
      sel.value = S.preset;
      const p = S.cfg.presets.find(x => x.key === S.preset), note = $('pft-preset-note');
      note.hidden = !p;
      note.textContent = p ? p.note : '';
    } catch (e) { loadPreset(S.cfg.presets[0].key); }
    $('pft-model').replaceChildren(mk('strong', 'Model: '), document.createTextNode(`${S.cfg.model}. ${S.cfg.assumptions} ${S.cfg.not_claimed}`));
    syncTry();
    runsList();
  }

  // ---------------------------------------------------------------- views
  function show(view) {
    S.view = view;
    $('pft-setup').hidden = view !== 'setup';
    $('pft-run').hidden = view !== 'run';
    $('pft-results').hidden = view !== 'results';
    $('pft-try').hidden = view !== 'setup';
  }
  function cardEl(code) {
    const e = mk('span', `${code[0]}${SUITS[code[1]][0]}`, `pft-card pft-suit-${code[1]}`);
    e.setAttribute('aria-label', `${RANK_NAMES[code[0]] || code[0]} of ${SUITS[code[1]][1]}`);
    return e;
  }
  function seatTable(table, spec) {
    // spec: positions, stacks_bb, hero, shover, button, sb_seat, bb_seat, order, role
    const head = mk('tr');
    ['Seat', 'Position', 'Stack (bb)', 'Role in this hand'].forEach(h => head.append(mk('th', h)));
    const rows = [head];
    const idxOf = seat => spec.order.indexOf(seat);
    spec.positions.forEach((pos, i) => {
      const seat = i + 1;
      const tr = mk('tr');
      let note;
      if (seat === spec.hero && seat === spec.shover) note = 'You: shove all-in or fold';
      else if (seat === spec.hero) note = 'You: call or fold';
      else if (seat === spec.shover) note = `Shoves all-in (${fmt(spec.stacks_bb[i])} bb)`;
      else if (idxOf(seat) < idxOf(spec.shover)) note = 'Folded';
      else if (spec.role === 'call' && idxOf(seat) < idxOf(spec.hero)) note = 'Acts before you (assumed to fold)';
      else note = 'Acts after';
      const extras = [];
      if (seat === spec.button) extras.push('button');
      if (seat === spec.sb_seat) extras.push('small blind');
      if (seat === spec.bb_seat) extras.push('big blind');
      if (extras.length) note += ` (${extras.join(', ')})`;
      [String(seat), pos, fmt(spec.stacks_bb[i]), note].forEach((v, k) => tr.append(mk('td', v, k === 2 ? 'num' : '')));
      if (seat === spec.hero) tr.classList.add('pft-hero');
      if (seat === spec.shover) tr.classList.add('pft-shover');
      rows.push(tr);
    });
    table.replaceChildren(...rows);
  }

  // ---------------------------------------------------------------- the result panel (an answer, or "Try my hand")
  function tile(label, value, note) {
    const t = mk('div', undefined, 'pf-tile');
    t.append(mk('small', label), mk('strong', value));
    if (note) t.append(mk('span', note, 'note'));
    return t;
  }
  function panel(box, r, answered, prefix = 'pft') {   // `prefix` keeps the ids of two panels on the page apart
    const parts = [];
    if (answered) {
      const klass = r.mixed_spot ? 'mixed' : r.grade === 'correct' ? 'good' : r.grade === 'mixed' ? 'mixed' : 'bad';
      const v = mk('div', undefined, `pft-verdict ${klass}`);
      v.id = `${prefix}-verdict`;
      v.append(mk('strong', r.mixed_spot ? 'Mixed in the model: either choice is fine' : GRADE[r.grade]));
      r.lines.slice(1).forEach(l => v.append(mk('p', l)));
      parts.push(v);
    } else {
      const v = mk('div', undefined, 'pft-verdict');
      v.append(mk('strong', r.lines[0]));
      r.lines.slice(1).forEach(l => v.append(mk('p', l)));
      parts.push(v);
    }
    const hero = r.ranges.find(x => x.seat === r.hero) || r.ranges[0];
    const tiles = mk('div', undefined, 'pf-tiles');
    tiles.append(
      tile(r.role === 'shove' ? 'Model shoves' : 'Model calls', pct(r.model_freq), `with ${words(r.hand)} here`),
      tile('Value over folding', r.edge_bb === null ? 'n/a' : `${signed(r.edge_bb, 2)} bb`, r.edge_share === null ? '' : `${signed(r.edge_share * 100, 3)}% of the prize pool, against the model's ranges`),
      tile('Your range in the model', `${hero.pct.toFixed(1)}%`, `of hands, ${hero.position}, ${r.role === 'shove' ? 'shoves' : 'calls'}`),
      tile('Distance from equilibrium', `${r.gap.bb.toFixed(4)} bb`, `${(r.gap.nash_conv * 100).toFixed(5)}% of ${r.mode === 'icm' ? 'the prize pool' : 'the table chips'}; ${r.gap.iterations} iterations, ${r.gap.seconds.toFixed(2)} s`));
    parts.push(tiles);
    // the ranges: the shover's, and one caller's (the others by the buttons)
    const callers = r.ranges.slice(1);
    const charts = mk('div', undefined, 'pft-charts');
    const makeChart = (id, caption) => {
      const fig = mk('figure', undefined, 'pft-chart');
      const cap = mk('figcaption');
      cap.id = `${id}-cap`;
      const holder = mk('div');
      holder.id = id;
      fig.append(cap, holder);
      charts.append(fig);
      return { cap, holder };
    };
    const a = makeChart(`${prefix}-grid-shover`), b = makeChart(`${prefix}-grid-caller`);
    parts.push(charts);
    const picker = mk('div', undefined, 'pills');
    picker.id = `${prefix}-callers`;
    picker.setAttribute('role', 'group');
    picker.setAttribute('aria-label', 'Whose calling range to show');
    const pick = mk('p', 'Click a hand on either chart to see what the model does with it.', 'pft-pick');
    pick.id = `${prefix}-pick`;
    const state = { caller: (callers.find(c => c.seat === r.hero) || callers[0] || {}).seat, picked: r.hand };
    const grids = {};
    const label = (who, verb) => (name, v) => `${words(name)}: ${who} ${verb} ${pct(v)}`;
    const toMap = freq => Object.fromEntries(r.classes.map((c, i) => [c, freq[i]]));
    grids.shover = new HandGrid(a.holder, { mode: 'view', label: label('shover', 'shoves'), onPick: name => { state.picked = name; redraw(); } });
    grids.caller = callers.length ? new HandGrid(b.holder, { mode: 'view', label: label('caller', 'calls'), onPick: name => { state.picked = name; redraw(); } }) : null;
    const rangeOf = seat => r.ranges.find(x => x.seat === seat);
    function line(range, name) {
      const i = r.classes.indexOf(name);
      const f = range.freq[i], e = range.edge[i];
      const verb = range.role === 'shove' ? 'shoves' : 'calls';
      return `Seat ${range.seat} (${range.position}) ${verb} with ${words(name)}: ${pct(f)}${e === null ? '' : `; ${range.role === 'shove' ? 'shoving' : 'calling'} is worth ${signed(e * r.bb_per_share, 2)} bb (${signed(e * 100, 3)}% of the pool) over folding`}.`;
    }
    function redraw() {
      const s = r.ranges[0];
      grids.shover.setValues(toMap(s.freq));
      grids.shover.select(state.picked);
      a.cap.textContent = `Seat ${s.seat} (${s.position}) shoves ${s.pct.toFixed(1)}% of hands${s.seat === r.hero ? ' (you)' : ''}.`;
      const lines = [line(s, state.picked)];
      const c = rangeOf(state.caller);
      if (c && grids.caller) {
        grids.caller.setValues(toMap(c.freq));
        grids.caller.select(state.picked);
        b.cap.textContent = `Seat ${c.seat} (${c.position}) calls ${c.pct.toFixed(1)}% of hands when it gets to him${c.seat === r.hero ? ' (you)' : ''}.`;
        lines.push(line(c, state.picked));
      } else b.cap.textContent = 'Nobody behind the shover can call.';
      for (const btn of picker.querySelectorAll('button')) btn.setAttribute('aria-pressed', String(Number(btn.dataset.seat) === state.caller));
      pick.replaceChildren(mk('strong', `${words(state.picked)} (${state.picked})`), ...lines.map(l => mk('div', l)));
    }
    callers.forEach(c => {
      const btn = mk('button', `${c.position} (seat ${c.seat})`, 'pill');
      btn.type = 'button';
      btn.dataset.seat = String(c.seat);
      btn.addEventListener('click', () => { state.caller = c.seat; redraw(); });
      picker.append(btn);
    });
    if (callers.length > 1) parts.push(picker);
    parts.push(pick);
    // what it assumes, in one sentence, and the measured gap
    parts.push(mk('p', r.model_sentence, 'fine pf-assumptions'));
    if (r.mode_note) parts.push(mk('p', r.mode_note, 'fine'));
    parts.push(mk('p', `${r.gap.text} Prizes: ${r.prize}. Matchup equities are sampled: up to ±${r.equity_max_se_points.toFixed(2)} points of error each.`, 'fine'));
    parts.push(mk('p', r.not_claimed, 'fine'));
    box.replaceChildren(...parts);
    redraw();
  }

  // ---------------------------------------------------------------- a run
  function busy(on) {
    S.busy = on;
    for (const b of document.querySelectorAll('#pft-answers button, #pft-start, #pft-next, #pft-try-go')) b.disabled = on || (S.answered && Boolean(b.closest('#pft-answers')));
  }
  function showQuestion(q, progress) {
    S.q = q;
    S.answered = false;
    S.done = false;
    S.progress = progress || S.progress;
    show('run');
    const run = S.run;
    $('pft-progress').textContent = `Question ${q.n}${run.planned ? ` of ${run.planned}` : ' (until you stop)'} · seed ${run.seed} · ${q.prize} · ${q.spot}`;
    $('pft-prompt').textContent = q.prompt;
    $('pft-cards').replaceChildren(...q.cards.map(cardEl));
    $('pft-cards').setAttribute('aria-label', `Your hand: ${q.cards.map(c => `${RANK_NAMES[c[0]] || c[0]} of ${SUITS[c[1]][1]}`).join(' and ')}`);
    seatTable($('pft-seats'), q);
    $('pft-answers').replaceChildren(...q.actions.map(a => {
      const b = mk('button', `${a.label} (${a.id})`, a.id === 'F' ? 'secondary' : 'primary');
      b.type = 'button';
      b.id = `pft-act-${a.id}`;
      b.dataset.action = a.id;
      b.addEventListener('click', () => answer(a.id));
      return b;
    }));
    $('pft-result').replaceChildren();
    $('pft-next').hidden = true;
    $('pft-finish').hidden = false;
    say('pft-run-msg', '');
    S.shownAt = Date.now();
    for (const b of document.querySelectorAll('#pft-answers button')) b.disabled = false;
  }
  async function start() {
    if (S.busy) return;
    let setup;
    try { setup = readSetup(); } catch (e) { say('pft-setup-msg', e.message, true); return; }
    const body = { setup, count: Number($('pft-count').value) };
    const seed = $('pft-seed').value.trim();
    if (seed) body.seed = seed;
    busy(true);
    say('pft-setup-msg', 'Starting…');
    try {
      const out = await api('pftrainer/start', body);
      prefs.set('pft.setup', { setup, preset: S.preset });
      S.run = out.run;
      prefs.set('pft.run', out.run.id);
      say('pft-setup-msg', '');
      showQuestion(out.question, null);
    } catch (e) {
      say('pft-setup-msg', e.message, true);
    } finally { busy(false); }
  }
  async function answer(action) {
    if (S.busy || S.answered || !S.q || !S.q.actions.some(a => a.id === action)) return;
    S.answered = true;
    busy(true);
    say('pft-run-msg', 'Solving the spot…');
    try {
      const out = await api('pftrainer/answer', { run: S.run.id, n: S.q.n, action, millis: Math.min(36000000, Date.now() - S.shownAt) });
      say('pft-run-msg', '');
      for (const b of document.querySelectorAll('#pft-answers button')) b.setAttribute('aria-pressed', String(b.dataset.action === action));
      S.progress = out.progress;
      panel($('pft-result'), out, true);
      const p = out.progress;
      $('pft-progress').textContent = `Answered ${p.answered}${p.planned ? ` of ${p.planned}` : ''} · agreed with the model ${p.agreed} · value given up ${p.given_up_bb.toFixed(2)} bb · seed ${S.run.seed}`;
      const next = $('pft-next');
      next.hidden = false;
      next.textContent = out.done ? 'See the score' : 'Next question (N)';
      S.done = out.done;
      next.focus();
    } catch (e) {
      S.answered = false;
      say('pft-run-msg', e.message, true);
      for (const b of document.querySelectorAll('#pft-answers button')) b.disabled = false;
    } finally { busy(false); }
  }
  async function next() {
    if (S.busy || !S.answered) return;
    if (S.done) { finish(); return; }
    busy(true);
    try {
      const out = await api('pftrainer/question', { run: S.run.id });
      if (out.done) { await finish(); return; }
      showQuestion(out.question, out.progress);
    } catch (e) {
      say('pft-run-msg', e.message, true);
    } finally { busy(false); }
  }
  async function finish() {
    if (!S.run) return;
    try {
      const out = await api('pftrainer/finish', { run: S.run.id });
      prefs.set('pft.run', null);
      if (out.empty) { say('pft-setup-msg', 'Nothing was answered, so nothing was kept.'); show('setup'); runsList(); return; }
      results(out);
    } catch (e) {
      say('pft-run-msg', e.message, true);
    }
  }
  function table(head, rows, id) {
    const t = mk('table', undefined, 'pft-table');
    if (id) t.id = id;
    const h = mk('tr');
    head.forEach(x => h.append(mk('th', x)));
    t.append(h);
    rows.forEach(r => { const tr = mk('tr'); r.forEach(v => tr.append(mk('td', String(v)))); t.append(tr); });
    return t;
  }
  const group = g => [g.key, g.n, g.agreed, g.agree_rate === null ? 'n/a' : `${Math.round(g.agree_rate * 100)}%`, `${g.given_up_bb.toFixed(2)} bb`, `${(g.given_up_share * 100).toFixed(3)}%`];
  const GROUP_HEAD = ['', 'Answered', 'Agreed with the model', 'Agreement', 'Value given up', 'Prize-pool share given up'];
  function results(out) {
    show('results');
    const sc = out.score, run = out.run;
    $('pft-results-title').textContent = `Score · ${when(run.created)} · seed ${run.seed}`;
    const tiles = mk('div', undefined, 'pf-tiles');
    tiles.append(tile('Answered', String(sc.n), run.planned ? `of ${run.planned} planned` : ''),
      tile('Agreed with the model', `${sc.agreed} (${sc.agree_rate === null ? 'n/a' : Math.round(sc.agree_rate * 100) + '%'})`, 'matches, and mixed spots where either choice is fine'),
      tile('Value given up by disagreeing', `${sc.given_up_bb.toFixed(2)} bb`, `${(sc.given_up_share * 100).toFixed(3)}% of the prize pool, against the model's own ranges`));
    const parts = [tiles];
    const named = (title, head, groups, id) => { parts.push(mk('h4', title)); parts.push(table([head, ...GROUP_HEAD.slice(1)], groups.map(group), id)); };
    named('By seat', 'Seat', sc.by_seat, 'pft-by-seat');
    named('By your stack depth', 'Depth', sc.by_depth, 'pft-by-depth');
    named('By kind of question', 'Question', sc.by_role, 'pft-by-role');
    parts.push(mk('p', 'Stack depth is your own stack in big blinds. Every value is against the reference model below, not against the best possible play.', 'fine'));
    parts.push(mk('h4', 'Every question'));
    parts.push(table(['#', 'Spot', 'Hand', 'You', 'Model frequency', 'Result', 'Given up'], out.questions.map(q => [q.n, q.spot, q.hand, q.answer === 'S' ? 'Shove' : q.answer === 'C' ? 'Call' : 'Fold',
      pct(q.model_freq), GRADE[q.grade], q.given_up_bb ? `${q.given_up_bb.toFixed(2)} bb` : '0'])));
    parts.push(mk('p', `${out.model}. ${out.assumptions} ${out.not_claimed}`, 'fine'));
    parts.push(mk('p', out.rules.grading, 'fine'));
    $('pft-score').replaceChildren(...parts);
  }
  async function runsList() {
    let out;
    try { out = await api('pftrainer/runs', {}); } catch (e) { return; }
    const box = $('pft-runs-box');
    box.hidden = !out.runs.length;
    $('pft-runs').replaceChildren(...out.runs.map(r => {
      const li = mk('li');
      li.append(mk('span', `${when(r.created)} · seed ${r.seed} · ${r.answered}${r.planned ? ` of ${r.planned}` : ''} answered · agreed ${r.counts.correct + r.counts.mixed} · ${r.given_up_bb.toFixed(2)} bb given up `));
      const score = mk('button', 'Score', 'secondary small');
      score.type = 'button';
      score.addEventListener('click', async () => { try { results(await api('pftrainer/results', { run: r.id })); S.run = r; } catch (e) { say('pft-setup-msg', e.message, true); } });
      li.append(score);
      if (r.active && (!r.planned || r.answered < r.planned)) {
        const resume = mk('button', 'Resume', 'secondary small');
        resume.type = 'button';
        resume.addEventListener('click', async () => {
          try { const q = await api('pftrainer/question', { run: r.id }); S.run = r; if (q.done) { await finish(); return; } showQuestion(q.question, q.progress); } catch (e) { say('pft-setup-msg', e.message, true); }
        });
        li.append(' ', resume);
      }
      return li;
    }));
  }

  // ---------------------------------------------------------------- Try my hand
  function tryStacks() {
    const parts = $('pft-try-stacks').value.split(/[\s,;]+/).filter(Boolean).map(Number);
    return parts.some(v => Number.isNaN(v)) ? null : parts;
  }
  function syncTry() {
    const stacks = tryStacks();
    const n = stacks ? stacks.length : 0;
    const fill = (id, count, keep, first) => {
      const sel = $(id);
      if (sel.options.length !== count + (first ? 1 : 0)) {
        const prev = sel.value;
        sel.replaceChildren(...(first ? [new Option(first.label, first.value)] : []), ...Array.from({ length: count }, (_, i) => new Option(String(i + 1), String(i + 1))));
        sel.value = Array.from(sel.options).some(o => o.value === prev) ? prev : keep;
      }
    };
    if (n >= 2 && n <= 9) {
      fill('pft-try-button', n, '1');
      fill('pft-try-hero', n, String(n));
      fill('pft-try-shover', n, 'me', { label: 'Folded to me: I shove', value: 'me' });
    }
  }
  async function tryHand() {
    if (S.busy) return;
    const stacks = tryStacks();
    if (!stacks || stacks.length < 2 || stacks.length > 9) { say('pft-try-msg', 'Give 2 to 9 stacks in big blinds, separated by commas or spaces.', true); return; }
    let setup;
    try { setup = readSetup(); } catch (e) { say('pft-try-msg', e.message, true); return; }
    setup.players = stacks.length;
    const hero = Number($('pft-try-hero').value), shover = $('pft-try-shover').value === 'me' ? hero : Number($('pft-try-shover').value);
    const hand = $('pft-try-hand').value.trim();
    if (!hand) { say('pft-try-msg', 'Enter your hand: a class like A6o or two cards like Ah6d.', true); return; }
    busy(true);
    say('pft-try-msg', 'Solving the spot…');
    try {
      const out = await api('pftrainer/try', { setup, stacks_bb: stacks, button: Number($('pft-try-button').value), hero, shover, hand });
      say('pft-try-msg', `${out.spot.n} players, ${out.prize}. Solved in ${out.seconds.toFixed(2)} s.`);
      const box = $('pft-try-out');
      const wrap = mk('div');
      const seats = mk('table', undefined, 'pft-seats');
      seats.id = 'pft-try-seats';
      seatTable(seats, { positions: out.spot.positions, stacks_bb: out.spot.stacks_bb, hero: out.hero, shover: out.spot.shover, button: out.spot.button, sb_seat: out.spot.sb_seat,
        bb_seat: out.spot.bb_seat, order: out.spot.order, role: out.role });
      const inner = mk('div');
      inner.id = 'pft-try-panel';
      wrap.append(seats, inner);
      box.replaceChildren(wrap);
      panel(inner, out, false, 'pft-try');
    } catch (e) {
      say('pft-try-msg', e.message, true);
    } finally { busy(false); }
  }

  // ---------------------------------------------------------------- wiring
  for (const id of FIELDS) $(id).addEventListener('input', edited);
  $('pft-preset').addEventListener('change', () => { if ($('pft-preset').value === 'custom') edited(); else loadPreset($('pft-preset').value); });
  $('pft-start').addEventListener('click', start);
  $('pft-next').addEventListener('click', next);
  $('pft-finish').addEventListener('click', finish);
  $('pft-quit').addEventListener('click', () => { show('setup'); runsList(); });
  $('pft-again').addEventListener('click', () => { show('setup'); runsList(); });
  $('pft-try-stacks').addEventListener('input', syncTry);
  $('pft-try-go').addEventListener('click', tryHand);
  $('pft-try-hand').addEventListener('keydown', e => { if (e.key === 'Enter') tryHand(); });
  document.addEventListener('keydown', e => {
    if (S.view !== 'run' || $('pf-trainer').hidden || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (e.target.tagName || '').toLowerCase();
    if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (key === 's' || key === 'c' || key === 'f') { if (S.q && S.q.actions.some(a => a.id === key.toUpperCase())) { e.preventDefault(); answer(key.toUpperCase()); } }
    else if (key === 'n' && S.answered) { e.preventDefault(); next(); }
  });
  // A link from Tonight's plan (#solver-tab/pftrainer?preset=daily-middle&count=10) picks the example setup and the number of questions; the person still presses Start.
  function applyLink() {
    const p = window.SolverNav && window.SolverNav.takeParams('pftrainer');
    if (!p || !S.cfg) return;
    if (S.cfg.presets.some(x => x.key === p.get('preset'))) loadPreset(p.get('preset'));
    const n = p.has('count') ? Number(p.get('count')) : NaN;
    if (S.cfg.counts.includes(n)) $('pft-count').value = String(n);
    if (S.view !== 'run') { show('setup'); say('pft-setup-msg', 'Set up from your plan. Press Start when you are ready.'); }
  }
  async function maybeStart() {
    if (location.hash.split('/')[0] !== '#solver-tab') return;
    if (window.SolverNav && window.SolverNav.current() === 'pftrainer') { await loadConfig(); applyLink(); }
  }
  window.addEventListener('hashchange', maybeStart);
  window.addEventListener('solver-tool', maybeStart);
  show('setup');
  maybeStart();
})();
