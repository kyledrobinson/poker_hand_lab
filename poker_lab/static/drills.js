'use strict';
/* Solver tab, "Drills": seeded practice questions graded on the server against one named answer key (the solved
   shove-or-fold game, the user's own chart, or a stored solve). Setup -> run -> results.
   Every number comes from /api/drills/*; nothing is graded in the browser. Page text is set with textContent only.
   window.DrillsUI.open(request) lets the other Solver tools hand over a setup ("Drill this ..."). */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('drills') || !window.HandGrid) return;
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const SVGNS = 'http://www.w3.org/2000/svg';
  const CLASSES = HandGrid.CLASSES;
  const KINDS = {
    shove: { label: 'Shove or fold', key: 'Answer key: the solved shove-or-fold game (heads-up; the small blind may only shove or fold and the big blind may only call or fold). It is not the solution to real Hold\'em.' },
    chart: { label: 'My chart', key: 'Answer key: your own chart, which was not solved. It says what you decided to do, not what is best.' },
    solved: { label: 'Solved spots', key: 'Answer key: a solve of the spot for the ranges that were assumed, exploitable by at most the percentage shown with each question. The ranges are assumptions.' },
    ochart: { label: 'My Omaha chart', key: 'Answer key: your own Omaha chart, which was not solved. It says what you decided to do, not what is best.' },
    ahead: { label: 'Which hand is ahead', key: 'Answer key: all-in equity from the Omaha equity tool (the number of boards counted and the error are shown with the answer). It is arithmetic about two hands, not advice.' },
    inout: { label: 'In or out', key: 'Answer key: exact. The hand is tested against the range text by the rules of the Omaha range language; nothing is estimated.' },
    deck: { label: 'Missed hands', key: 'Answer key: the same key each question was first asked against (shown with every question), read again as it is now.' },
  };
  const TYPES = ['shove', 'chart', 'solved', 'ochart', 'ahead', 'inout'];
  const kl = k => ({ pfring: 'Short-stack trainer', eqdrill: 'Equity drill', studdrill: 'Stud and Razz trainer', discard: 'Pineapple discard' }[k] || (KINDS[k] || { label: k }).label);     // runs of the Short-stack trainer (pftrainer.js) share this history
  const GRADE = { correct: 'Correct', mixed: 'Mixed: either is fine', wrong: 'Miss', timeout: 'Timed out' };
  const SUITS = { c: ['♣', 'clubs'], d: ['♦', 'diamonds'], h: ['♥', 'hearts'], s: ['♠', 'spades'] };
  const RANK_NAMES = { A: 'ace', K: 'king', Q: 'queen', J: 'jack', T: 'ten' };
  const COLOUR = { fold: 'var(--rv-fold)', pass: 'var(--rv-pass)', allin: 'var(--rv-allin)', agg0: 'var(--rv-agg0)', agg1: 'var(--rv-agg1)', agg2: 'var(--rv-agg2)', agg3: 'var(--rv-agg3)' };
  const pct = v => (v === null || v === undefined ? 'n/a' : `${(v * 100).toFixed(v > 0 && v < 0.1 ? 1 : 0)}%`);
  const bb = v => (v === null || v === undefined ? 'n/a' : `${v.toFixed(2)} bb`);
  const when = iso => iso ? iso.replace('T', ' ').slice(0, 16) : '';

  const S = {
    cat: null, view: 'setup', run: null, q: null, fb: null, busy: false, shownAt: 0, timer: null, deadline: 0,
    setup: Object.assign({ kind: 'shove', lo: 5, hi: 10, role: 'mixed', border: false, gap: 0.25, set: '', spots: null, hands: 'all',
      solves: null, node: null, nodeText: '', types: ['shove', 'chart', 'solved'], limit: 20, count: 10, timer: 0,
      oset: '', ospots: null, ohands: 'any', street: 'mixed', bands: true, level: 'mixed', otext: '' }, prefs.get('drills.setup', {})),
    lastRun: prefs.get('drills.last', null), filter: '', shown: null, heat: null, grid: null, ready: false,
  };
  if (!KINDS[S.setup.kind]) S.setup.kind = 'shove';

  const save = () => {
    const { cat, ...keep } = S.setup;
    prefs.set('drills.setup', keep);
  };
  const say = (id, text, error) => { const e = $(id); e.textContent = text || ''; e.classList.toggle('error', Boolean(error)); };
  const show = view => {
    S.view = view;
    $('dr-setup').hidden = view !== 'setup';
    $('dr-run').hidden = view !== 'run';
    $('dr-results').hidden = view !== 'results';
  };

  // ---------- cards ----------
  function cardEl(code) {
    const [r, s] = [code[0], code[1]];
    const e = mk('span', `${r}${SUITS[s][0]}`, `dr-card dr-suit-${s}`);
    e.setAttribute('aria-hidden', 'true');
    return e;
  }
  const cardWords = code => `${RANK_NAMES[code[0]] || code[0]} of ${SUITS[code[1]][1]}`;

  // ---------- setup ----------
  function kindButtons() {
    for (const b of $('dr-kind').querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset.kind === S.setup.kind));
    for (const k of Object.keys(KINDS)) $(`dr-opts-${k}`).hidden = k !== S.setup.kind;
    $('dr-keyline').textContent = KINDS[S.setup.kind].key;
    const deck = S.setup.kind === 'deck';
    $('dr-count-label').hidden = deck;
    $('dr-seed-label').hidden = deck;
  }
  function drawShove() {
    $('dr-lo').value = String(S.setup.lo);
    $('dr-hi').value = String(S.setup.hi);
    for (const b of $('dr-role').querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset.role === S.setup.role));
    $('dr-border').checked = S.setup.border;
    $('dr-gap').value = String(S.setup.gap);
    $('dr-gap').disabled = !S.setup.border;
    for (const b of $('dr-bands').querySelectorAll('button')) b.setAttribute('aria-pressed', String(+b.dataset.lo === +S.setup.lo && +b.dataset.hi === +S.setup.hi));
  }
  function drawBands() {
    $('dr-bands').replaceChildren(...S.cat.bands.map(([lo, hi]) => {
      const b = mk('button', `${lo}-${hi} bb`, 'pill');
      b.type = 'button';
      b.dataset.lo = lo; b.dataset.hi = hi;
      b.addEventListener('click', () => { S.setup.lo = lo; S.setup.hi = hi; save(); drawShove(); });
      return b;
    }));
  }
  function checkItem(name, value, label, checked, onchange) {
    const l = mk('label', undefined, 'dr-check');
    const i = mk('input');
    i.type = 'checkbox'; i.checked = checked; i.value = value; i.name = name;
    i.addEventListener('change', onchange);
    l.append(i, document.createTextNode(` ${label}`));
    return l;
  }
  function drawChart() {
    const sets = S.cat.charts;
    $('dr-chart-empty').hidden = sets.length > 0;
    $('dr-set').disabled = !sets.length;
    $('dr-hands').disabled = !sets.length;
    $('dr-spots').replaceChildren();
    if (!sets.length) { $('dr-set').replaceChildren(new Option('No chart sets with anything painted', '')); return; }
    if (!sets.some(s => s.id === S.setup.set)) { S.setup.set = sets[0].id; S.setup.spots = null; }
    $('dr-set').replaceChildren(...sets.map(s => new Option(`${s.name} (${s.table}, ${s.stack_bb} bb)`, s.id)));
    $('dr-set').value = S.setup.set;
    $('dr-hands').value = S.setup.hands;
    const set = sets.find(s => s.id === S.setup.set);
    const painted = set.spots.filter(x => x.filled);
    if (S.setup.spots) S.setup.spots = S.setup.spots.filter(id => painted.some(p => p.id === id));
    if (S.setup.spots && !S.setup.spots.length) S.setup.spots = null;
    const all = checkItem('spot', '', `All painted spots (${painted.length})`, S.setup.spots === null, e => {
      S.setup.spots = e.target.checked ? null : painted.slice(0, 1).map(x => x.id); save(); drawChart();
    });
    const groups = new Map();
    for (const x of painted) { if (!groups.has(x.group)) groups.set(x.group, []); groups.get(x.group).push(x); }
    const box = [all];
    for (const [g, list] of groups) {
      const sec = mk('div', undefined, 'dr-group');
      sec.append(mk('strong', g));
      for (const x of list) {
        const item = checkItem('spot', x.id, x.label, S.setup.spots === null || S.setup.spots.includes(x.id), e => {
          const now = new Set(S.setup.spots === null ? painted.map(p => p.id) : S.setup.spots);
          if (e.target.checked) now.add(x.id); else now.delete(x.id);
          S.setup.spots = now.size === painted.length || !now.size ? null : [...now];
          save(); drawChart();
        });
        sec.append(item);
      }
      box.push(sec);
    }
    $('dr-spots').replaceChildren(...box);
  }
  function drawOmaha() {
    const o = S.cat.omaha;
    const sets = o ? o.ochart_sets : [];
    $('dr-ochart-empty').hidden = sets.length > 0;
    $('dr-oset').disabled = !sets.length;
    $('dr-ohands').disabled = !sets.length;
    $('dr-ospots').replaceChildren();
    if (!sets.length) $('dr-oset').replaceChildren(new Option('No Omaha chart sets with a range written', ''));
    else {
      if (!sets.some(s => s.id === S.setup.oset)) { S.setup.oset = sets[0].id; S.setup.ospots = null; }
      $('dr-oset').replaceChildren(...sets.map(s => new Option(`${s.name} (${s.game}, ${s.table}, ${s.stack_bb} bb)`, s.id)));
      $('dr-oset').value = S.setup.oset;
      $('dr-ohands').value = S.setup.ohands;
      const set = sets.find(s => s.id === S.setup.oset);
      if (S.setup.ospots) S.setup.ospots = S.setup.ospots.filter(id => set.spots.some(p => p.id === id));
      if (S.setup.ospots && !S.setup.ospots.length) S.setup.ospots = null;
      const items = [checkItem('ospot', '', `All spots with a range (${set.spots.length})`, S.setup.ospots === null, e => {
        S.setup.ospots = e.target.checked ? null : set.spots.slice(0, 1).map(x => x.id); save(); drawOmaha();
      })];
      for (const x of set.spots) {
        items.push(checkItem('ospot', x.id, x.label, S.setup.ospots === null || S.setup.ospots.includes(x.id), e => {
          const now = new Set(S.setup.ospots === null ? set.spots.map(p => p.id) : S.setup.ospots);
          if (e.target.checked) now.add(x.id); else now.delete(x.id);
          S.setup.ospots = now.size === set.spots.length || !now.size ? null : [...now];
          save(); drawOmaha();
        }));
      }
      $('dr-ospots').replaceChildren(...items);
    }
    for (const b of $('dr-street').querySelectorAll('button')) b.setAttribute('aria-pressed', String(b.dataset.street === S.setup.street));
    $('dr-bandsq').checked = S.setup.bands;
    $('dr-ahead-rule').textContent = o ? o.band_rule : '';
    $('dr-level').value = String(S.setup.level);
    $('dr-otext').value = S.setup.otext || '';
  }
  function drawSolved() {
    const list = S.cat.solves;
    $('dr-solved-empty').hidden = list.length > 0;
    $('dr-solve-box').hidden = !list.length || Boolean(S.setup.node);
    $('dr-node-note').hidden = !S.setup.node;
    if (S.setup.node) $('dr-node-text').textContent = S.setup.nodeText || 'One spot of a stored solve: every question is that spot with a different hand.';
    if (S.setup.solves) S.setup.solves = S.setup.solves.filter(id => list.some(s => s.id === id));
    if (S.setup.solves && !S.setup.solves.length) S.setup.solves = null;
    const items = [checkItem('solve', '', `All finished solves (${list.length})`, S.setup.solves === null, e => {
      S.setup.solves = e.target.checked ? null : list.slice(0, 1).map(s => s.id); save(); drawSolved();
    })];
    for (const s of list) {
      const label = `${s.title}, ${s.street} solve, exploitable by at most ${s.exploitability_pct == null ? '?' : (+s.exploitability_pct).toFixed(2)}% of the pot`;
      items.push(checkItem('solve', s.id, label, S.setup.solves === null || S.setup.solves.includes(s.id), e => {
        const now = new Set(S.setup.solves === null ? list.map(x => x.id) : S.setup.solves);
        if (e.target.checked) now.add(s.id); else now.delete(s.id);
        S.setup.solves = now.size === list.length || !now.size ? null : [...now];
        save(); drawSolved();
      }));
    }
    $('dr-solves').replaceChildren(...items);
  }
  function drawDeck() {
    const d = S.cat.deck;
    const types = S.setup.types.filter(t => KINDS[t] && t !== 'deck');
    S.setup.types = types.length ? types : ['shove', 'chart', 'solved'];
    const count = t => d.by_type[t] || 0;
    const have = S.setup.types.reduce((n, t) => n + (d.by_type[t] || 0), 0);
    $('dr-deck-count').textContent = d.count
      ? `${d.count} missed question${d.count === 1 ? '' : 's'} in your history (${TYPES.filter(t => count(t)).map(t => `${count(t)} ${KINDS[t].label.toLowerCase()}`).join(', ')}). ${have} match the choices below.`
      : 'Nothing to re-drill yet: no question in your history has a latest answer that was wrong or timed out.';
    $('dr-deck-types').replaceChildren(...TYPES.map(t => checkItem('deck-type', t, KINDS[t].label, S.setup.types.includes(t), e => {
      const now = new Set(S.setup.types);
      if (e.target.checked) now.add(t); else now.delete(t);
      S.setup.types = [...now]; save(); drawDeck();
    })));
    $('dr-deck-limit').value = String(S.setup.limit);
    $('dr-deck-rule').textContent = S.cat.deck_rule;
  }
  function drawRecent() {
    const box = $('dr-recent');
    const runs = S.cat.recent;
    box.replaceChildren();
    if (!runs.length) return;
    box.append(mk('h4', 'Recent runs'));
    const list = mk('ul', undefined, 'dr-runlist');
    for (const r of runs) {
      const li = mk('li');
      const acc = r.answered ? Math.round(100 * (r.counts.correct + r.counts.mixed) / r.answered) : 0;
      const guess = r.kind === 'eqdrill' || r.kind === 'studdrill' || r.kind === 'discard';     // the Equity drill (equitydrill.js) and the Stud and Razz trainer (studtrainer.js) have their own results pages and no accuracy here
      li.append(mk('span', `${when(r.created)} · ${kl(r.kind)} · seed ${r.seed} · ${r.answered}${r.planned ? ` of ${r.planned}` : ''} answered${guess ? '' : ` · ${acc}% accuracy`}`));
      if (guess) {
        const link = mk('a', r.kind === 'studdrill' ? 'Open in the Stud and Razz trainer' : r.kind === 'discard' ? 'Open in the Pineapple discard drill' : 'Open in the Equity drill', 'secondary small');
        link.href = r.kind === 'studdrill' ? '#solver-tab/studtrainer' : r.kind === 'discard' ? '#solver-tab/discardtrainer' : '#solver-tab/equitydrill';
        li.append(' ', link);
      } else {
        const open = mk('button', 'Results', 'secondary small');
        open.type = 'button';
        open.addEventListener('click', () => showResults(r.id));
        li.append(' ', open);
      }
      if (r.active && (!r.planned || r.answered < r.planned) && r.kind !== 'deck' && r.kind !== 'pfring' && !guess) {
        const resume = mk('button', 'Resume', 'secondary small');
        resume.type = 'button';
        resume.addEventListener('click', () => resume_(r.id));
        li.append(' ', resume);
      }
      const del = mk('button', 'Delete', 'secondary small');
      del.type = 'button';
      del.setAttribute('aria-label', `Delete the run from ${when(r.created)}`);
      del.addEventListener('click', () => confirmDelete(del, () => deleteRuns({ run: r.id }, r.id)));
      li.append(' ', del);
      list.append(li);
    }
    box.append(list);
    const all = mk('button', 'Delete all runs', 'secondary small');
    all.type = 'button';
    all.addEventListener('click', () => confirmDelete(all, () => deleteRuns({ confirm: true }, null)));
    box.append(all, ' ', mk('span', 'Deleting removes the run and its answers from your history and from the missed-hands deck. Charts, solves and hands are not touched.', 'fine'));
  }
  // The confirmation is in the page: the first click asks, a second click within four seconds deletes.
  let asking = null;
  function confirmDelete(btn, run) {
    if (asking === btn) { asking = null; run(); return; }
    asking = btn;
    const old = btn.textContent;
    btn.textContent = 'Really delete? Click again';
    setTimeout(() => { if (asking === btn) { asking = null; btn.textContent = old; } }, 4000);
  }
  async function deleteRuns(body, id) {
    try {
      const out = await api(id ? 'drills/delete' : 'drills/delete-all', body);
      if (!id || (S.lastRun && S.lastRun.id === id)) { S.lastRun = null; prefs.set('drills.last', null); }
      await loadCatalog();
      say('dr-setup-msg', `Deleted ${out.deleted} run${out.deleted === 1 ? '' : 's'} and ${out.answers} answer${out.answers === 1 ? '' : 's'}.`);
    } catch (e) { say('dr-setup-msg', e.message, true); }
  }
  function drawSetup() {
    if (!S.cat) return;
    kindButtons(); drawBands(); drawShove(); drawChart(); drawOmaha(); drawSolved(); drawDeck(); drawRecent();
    $('dr-count').value = String(S.setup.count);
    $('dr-timer').value = String(S.setup.timer);
    $('dr-grading').textContent = S.cat.grading_rule;
    $('dr-repeat').hidden = !S.lastRun;
    if (S.lastRun) $('dr-repeat').textContent = `Repeat the last run (seed ${S.lastRun.seed})`;
  }
  async function loadCatalog() {
    try {
      S.cat = await api('drills/catalog', {});
    } catch (e) { say('dr-setup-msg', e.message, true); return; }
    drawSetup();
  }

  function collect() {
    const s = S.setup;
    const body = { kind: s.kind, timer: s.timer };
    if (s.kind !== 'deck') { body.count = s.count; const seed = $('dr-seed').value.trim(); if (seed) body.seed = seed; }
    if (s.kind === 'shove') body.setup = { band: [s.lo, s.hi], role: s.role, borderline: s.border, gap: s.gap };
    else if (s.kind === 'chart') body.setup = { set: s.set, spots: s.spots || [], hands: s.hands };
    else if (s.kind === 'ochart') body.setup = { set: s.oset, spots: s.ospots || [], hands: s.ohands };
    else if (s.kind === 'ahead') body.setup = { street: s.street, bands: s.bands };
    else if (s.kind === 'inout') body.setup = s.otext.trim() ? { text: s.otext.trim() } : { level: s.level === 'mixed' ? 'mixed' : +s.level };
    else if (s.kind === 'solved') body.setup = s.node ? { node: s.node } : { solves: s.solves || [] };
    else body.setup = { types: s.types, limit: s.limit };
    return body;
  }
  async function startRun(body) {
    say('dr-setup-msg', 'Starting…');
    $('dr-start').disabled = true;
    try {
      const out = await api('drills/start', body);
      S.lastRun = body.repeat ? S.lastRun : { seed: out.run.seed, id: out.run.id, kind: out.run.kind };
      prefs.set('drills.last', S.lastRun);
      prefs.set('drills.run', out.run.id);
      beginRun(out.run, out.question);
    } catch (e) {
      say('dr-setup-msg', e.message, true);
    } finally { $('dr-start').disabled = false; }
  }
  async function resume_(id) {
    try {
      const out = await api('drills/question', { run: id });
      if (out.done) { showResults(id); return; }
      beginRun(out.run, out.question);
    } catch (e) { say('dr-setup-msg', e.message, true); }
  }

  // ---------- running ----------
  function beginRun(run, q) {
    S.run = run; S.fb = null;
    document.getElementById('drills').dataset.kind = run.kind;     // read by activity.js: which drill type the time is spent on
    show('run');
    renderQuestion(q);
  }
  function progressText() {
    const r = S.run, q = S.q;
    const of = r.planned ? ` of ${r.planned}` : r.kind === 'deck' ? '' : ' (until you stop)';
    const seed = r.kind === 'deck' ? '' : ` · seed ${r.seed}`;
    return `${kl(r.kind)} · question ${q.n}${of}${seed}${r.kind === 'deck' ? ` · ${r.deck_size} in the deck` : ''}`;
  }
  function renderQuestion(q) {
    stopTimer();
    S.q = q; S.fb = null; S.busy = false;
    $('dr-progress').textContent = progressText();
    $('dr-qtitle').textContent = `Question ${q.n}`;
    const cards = $('dr-cards');
    const ahead = q.type === 'ahead' && q.ahead;
    cards.hidden = Boolean(ahead);
    $('dr-ahead').hidden = !ahead;
    S.band = null;
    $('dr-bandq').hidden = !(ahead && ahead.bands);
    if (ahead) {
      for (const [id, list, who] of [['dr-ahead-a', ahead.a, 'Hand A'], ['dr-ahead-b', ahead.b, 'Hand B'], ['dr-ahead-board', ahead.board, 'Board']]) {
        const box = $(id);
        box.replaceChildren(...(list.length ? list.map(cardEl) : [mk('span', 'none yet (before the flop)', 'fine')]));
        box.setAttribute('aria-label', `${who}: ${list.length ? list.map(cardWords).join(', ') : 'no cards yet'}`);
      }
      $('dr-bandpills').replaceChildren(...ahead.band_labels.map((label, i) => {
        const b = mk('button', `${i + 1}  ${label}`, 'pill');
        b.type = 'button'; b.dataset.band = i; b.setAttribute('aria-pressed', 'false');
        b.addEventListener('click', () => pickBand(i));
        return b;
      }));
    }
    cards.replaceChildren(...q.cards.map(cardEl));
    cards.setAttribute('aria-label', `Your hand: ${q.cards.map(cardWords).join(' and ')} (${q.hand})`);
    $('dr-prompt').textContent = q.prompt;
    $('dr-context').textContent = q.context || '';
    $('dr-answers').replaceChildren(...q.actions.map(a => {
      const b = mk('button', undefined, 'dr-answer');
      b.type = 'button';
      b.dataset.action = a.id;
      b.append(mk('kbd', a.key.toUpperCase()), document.createTextNode(` ${a.label}`));
      b.addEventListener('click', () => answer(a.id));
      return b;
    }));
    $('dr-fb').hidden = true;
    $('dr-answers').hidden = false;
    S.shownAt = performance.now();
    startTimer();
    $('dr-qtitle').focus({ preventScroll: true });
  }
  function pickBand(i) {
    if (S.fb || !S.q || !S.q.ahead) return;
    S.band = S.band === i ? null : i;
    for (const b of $('dr-bandpills').querySelectorAll('button')) b.setAttribute('aria-pressed', String(+b.dataset.band === S.band));
  }
  function startTimer() {
    const secs = S.run.timer;
    $('dr-timerbar').hidden = !secs;
    if (!secs) return;
    S.deadline = performance.now() + secs * 1000;
    const tick = () => {
      const left = Math.max(0, S.deadline - performance.now());
      $('dr-timerfill').style.width = `${(100 * left / (secs * 1000)).toFixed(1)}%`;
      $('dr-timertext').textContent = `${Math.ceil(left / 1000)} s`;
      if (left <= 0) { stopTimer(); answer(null); }
    };
    tick();
    S.timer = setInterval(tick, 100);
  }
  function stopTimer() { if (S.timer) { clearInterval(S.timer); S.timer = null; } }

  async function answer(action) {
    if (S.busy || S.fb || !S.q) return;
    S.busy = true;
    stopTimer();
    const millis = Math.round(performance.now() - S.shownAt);
    for (const b of $('dr-answers').querySelectorAll('button')) b.disabled = true;
    try {
      const body = { run: S.run.id, n: S.q.n, millis };
      if (action === null) body.timeout = true; else { body.action = action; if (S.q.type === 'ahead' && S.band !== null && S.band !== undefined) body.band = S.band; }
      S.fb = await api('drills/answer', body);
      renderFeedback(S.fb);
    } catch (e) {
      S.busy = false;
      for (const b of $('dr-answers').querySelectorAll('button')) b.disabled = false;
      $('dr-progress').textContent = e.message;
    }
    S.busy = false;
  }
  function gridLabelFn(grid) {
    return (name) => {
      const v = grid.values[name];
      if (!v) return `${name}: not in this range here`;
      return `${name}: ` + grid.actions.map((a, i) => `${a.label} ${pct(v[i])}`).join(', ');
    };
  }
  function paintGrid(g, grid, hand) {
    g.labelFn = gridLabelFn(grid);
    const vals = {};
    for (const c of CLASSES) if (grid.values[c]) vals[c] = 1;
    g.setValues(vals);
    for (const c of CLASSES) {
      const cell = g.cells[c], v = grid.values[c];
      cell.classList.toggle('dr-gone', !v);
      cell.classList.toggle('dr-hand', c === hand);
      if (!v) { cell.style.background = ''; continue; }
      let at = 0;
      const stops = [];
      v.forEach((f, i) => {
        if (f <= 0) return;
        const end = i === v.length - 1 ? 100 : Math.min(100, at + f * 100);
        stops.push(`${COLOUR[grid.actions[i].color] || COLOUR.pass} ${at.toFixed(2)}% ${end.toFixed(2)}%`);
        at = end;
      });
      cell.style.background = stops.length ? `linear-gradient(to right, ${stops.join(', ')})` : '';
    }
    g.select(hand);
  }
  function hoverFor(grid, el) {
    const h = $(el);
    $(grid).addEventListener('mouseover', e => { const c = e.target.closest && e.target.closest('.hg-cell'); if (c) h.textContent = c.getAttribute('aria-label'); });
    $(grid).addEventListener('focusin', e => { const c = e.target.closest && e.target.closest('.hg-cell'); if (c) h.textContent = c.getAttribute('aria-label'); });
    $(grid).addEventListener('mouseleave', () => { h.textContent = ''; });
  }
  function renderFeedback(fb) {
    const verdict = $('dr-verdict');
    verdict.replaceChildren(mk('strong', fb.badge || GRADE[fb.grade], `dr-badge dr-${fb.grade}`), document.createTextNode(` ${fb.message}`));
    $('dr-keylabel').textContent = `Answer key: ${fb.key.label} (key ${fb.key.id}, version ${fb.key.version}).`;
    const lines = fb.why.slice();
    if (fb.ev_given_up_bb !== null && fb.ev_given_up_bb !== undefined) lines.push(`EV given up by your answer: ${bb(fb.ev_given_up_bb)}.`);
    $('dr-why').replaceChildren(...lines.map(l => mk('li', l)));
    $('dr-gridnote').textContent = fb.grid.none ? fb.grid.note : `${S.q.hand}, outlined in the grid. ${fb.grid.note}`;
    $('dr-legend').replaceChildren(...fb.grid.actions.map(a => {
      const item = mk('span', undefined, 'dr-key');
      const sw = mk('span', undefined, 'dr-swatch');
      sw.style.background = COLOUR[a.color] || COLOUR.pass;
      item.append(sw, document.createTextNode(a.label));
      return item;
    }));
    if (!S.grid) { S.grid = new HandGrid($('dr-grid'), { mode: 'view' }); hoverFor('dr-grid', 'dr-hover'); }
    $('dr-fb').hidden = false;
    $('dr-grid').hidden = Boolean(fb.grid.none);
    $('dr-hover').hidden = Boolean(fb.grid.none);
    if (!fb.grid.none) paintGrid(S.grid, fb.grid, fb.hand);
    for (const b of $('dr-answers').querySelectorAll('button')) {
      b.classList.toggle('dr-chosen', b.dataset.action === String(fb.chosen).split('#')[0]);
      b.disabled = true;
    }
    const next = $('dr-next');
    next.textContent = fb.done ? 'See the results' : 'Next question (Enter)';
    $('dr-progress').textContent = `${progressText()} · ${fb.progress.counts.correct + fb.progress.counts.mixed} of ${fb.progress.answered} fine so far`;
    next.focus({ preventScroll: false });
  }
  async function next() {
    if (!S.fb) return;
    if (S.fb.done) { showResults(S.run.id); return; }
    try {
      const out = await api('drills/question', { run: S.run.id });
      if (out.done) { showResults(S.run.id); return; }
      S.run = out.run;
      renderQuestion(out.question);
    } catch (e) { $('dr-progress').textContent = e.message; }
  }
  async function stop() {
    stopTimer();
    try {
      const out = await api('drills/finish', { run: S.run.id });
      prefs.set('drills.run', null);
      if (out.empty) { show('setup'); await loadCatalog(); say('dr-setup-msg', 'Nothing was answered, so that run was not kept.'); return; }
      renderResults(out);
    } catch (e) { $('dr-progress').textContent = e.message; }
  }

  document.addEventListener('keydown', e => {
    if (S.view !== 'run' || $('drills').hidden || e.ctrlKey || e.metaKey || e.altKey) return;
    const t = e.target;
    if (t && /^(INPUT|SELECT|TEXTAREA)$/.test(t.tagName)) return;
    const k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (S.fb) {
      if (t && t.tagName === 'BUTTON' && (k === 'Enter' || k === ' ')) return;        // the focused button does it
      if (k === 'Enter' || k === 'n' || k === 'ArrowRight' || k === ' ') { e.preventDefault(); next(); }
      return;
    }
    if (!S.q || S.busy) return;
    if (S.q.ahead && S.q.ahead.bands && /^[1-5]$/.test(k)) { e.preventDefault(); pickBand(+k - 1); return; }
    const hit = S.q.actions.find(a => a.key.toLowerCase() === k);
    if (hit) { e.preventDefault(); answer(hit.id); }
  });

  // ---------- results ----------
  function table(headers, rows, cls) {
    const t = mk('table', undefined, cls || 'dr-table');
    const head = mk('tr');
    for (const h of headers) { const th = mk('th', h); th.scope = 'col'; head.append(th); }
    const thead = mk('thead'); thead.append(head);
    const body = mk('tbody');
    for (const r of rows) {
      const tr = mk('tr');
      r.forEach((c, i) => { const cell = mk(i === 0 ? 'th' : 'td', String(c)); if (i === 0) cell.scope = 'row'; tr.append(cell); });
      body.append(tr);
    }
    t.append(thead, body);
    const wrap = mk('div', undefined, 'dr-tablewrap');
    wrap.append(t);
    return wrap;
  }
  const summaryRow = (label, g) => [label, g.n, pct(g.accuracy), g.misses, g.avg_ev_given_up_bb === null ? 'none' : bb(g.avg_ev_given_up_bb)];
  const HEAD = ['', 'Questions', 'Accuracy', 'Misses', 'Avg EV given up'];

  function tile(label, value, note) {
    const t = mk('div', undefined, 'dr-tile');
    t.append(mk('small', label), mk('strong', value));
    if (note) t.append(mk('span', note));
    return t;
  }
  function renderTrend(trend) {
    const box = $('dr-trend');
    box.replaceChildren();
    if (trend.length < 2) { box.append(mk('p', trend.length ? 'One run so far. The trend appears after the second.' : 'No runs yet.', 'fine')); return; }
    const pts = trend.slice(-30);
    const W = 420, H = 110, P = 18;
    const svg = document.createElementNS(SVGNS, 'svg');
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    svg.setAttribute('class', 'dr-spark');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', `Accuracy of the last ${pts.length} runs, from ${pct(pts[0].accuracy)} to ${pct(pts[pts.length - 1].accuracy)}`);
    const x = i => P + (W - 2 * P) * (pts.length === 1 ? 0.5 : i / (pts.length - 1));
    const y = v => H - P - (H - 2 * P) * v;
    for (const g of [0, 0.5, 1]) {
      const line = document.createElementNS(SVGNS, 'line');
      line.setAttribute('x1', P); line.setAttribute('x2', W - P); line.setAttribute('y1', y(g)); line.setAttribute('y2', y(g)); line.setAttribute('class', 'dr-grid-line');
      const label = document.createElementNS(SVGNS, 'text');
      label.setAttribute('x', 2); label.setAttribute('y', y(g) + 3); label.setAttribute('class', 'dr-axis'); label.textContent = `${g * 100}%`;
      svg.append(line, label);
    }
    const poly = document.createElementNS(SVGNS, 'polyline');
    poly.setAttribute('points', pts.map((p, i) => `${x(i).toFixed(1)},${y(p.accuracy).toFixed(1)}`).join(' '));
    poly.setAttribute('class', 'dr-line');
    svg.append(poly);
    pts.forEach((p, i) => {
      const c = document.createElementNS(SVGNS, 'circle');
      c.setAttribute('cx', x(i).toFixed(1)); c.setAttribute('cy', y(p.accuracy).toFixed(1)); c.setAttribute('r', 3); c.setAttribute('class', 'dr-dot');
      svg.append(c);
    });
    box.append(svg, table(['Run', 'Kind', 'Questions', 'Accuracy', 'Avg EV given up'],
      pts.map(p => [when(p.created), kl(p.kind), p.n, pct(p.accuracy), p.avg_ev_given_up_bb === null ? 'none' : bb(p.avg_ev_given_up_bb)])));
  }
  function renderHeat(heat) {
    if (!S.heat) { S.heat = new HandGrid($('dr-heat'), { mode: 'view' }); hoverFor('dr-heat', 'dr-heat-hover'); }
    const g = S.heat;
    const vals = {};
    for (const c of CLASSES) vals[c] = heat[c] ? 1 : 0;
    g.labelFn = name => (heat[name] ? `${name}: ${heat[name].misses} missed of ${heat[name].n} question${heat[name].n === 1 ? '' : 's'} (${pct(heat[name].rate)})` : `${name}: no questions yet`);
    g.setValues(vals);
    for (const c of CLASSES) {
      const cell = g.cells[c], h = heat[c];
      cell.classList.toggle('dr-gone', !h);
      cell.style.background = h ? `color-mix(in srgb, var(--bad) ${Math.round(10 + 78 * h.rate)}%, var(--panel2))` : '';
    }
    $('dr-heat-note').textContent = Object.keys(heat).length
      ? 'Darker means a larger share of the questions on that starting hand were missed (wrong or timed out). Blank hands have not been asked yet. Hover or focus a hand for its numbers.'
      : 'Nothing to show yet.';
  }
  function renderOmaha(om) {
    const box = $('dr-omaha');
    box.hidden = !om;
    box.replaceChildren();
    if (!om) return;
    box.append(mk('h4', 'Omaha hands by structure and suits'));
    box.append(mk('p', 'Rows and columns are those of the Omaha range builder. Each cell shows accuracy and the number of questions; blank cells have no questions. "Which hand is ahead" is counted under the favourite\'s hand.', 'fine'));
    const rows = om.rows.map((r, i) => [r.label, ...om.cols.map((c, j) => { const x = om.cells[i][j]; return x ? `${pct(x.accuracy)} (${x.n})` : ''; })]);
    box.append(table(['', ...om.cols.map(c => c.label)], rows, 'dr-table dr-omaha-table'));
    const worst = [...om.by_row.map(g => ({ ...g, kind: 'row' })), ...om.by_col.map(g => ({ ...g, kind: 'column' }))];
    if (worst.length) box.append(table(['Row or column', 'Questions', 'Accuracy', 'Misses'], worst.map(g => [`${g.label} (${g.kind})`, g.n, pct(g.accuracy), g.misses])));
  }
  function renderStats(stats, sub) {
    $('dr-res-sub').textContent = sub;
    const c = stats.counts;
    $('dr-tiles').replaceChildren(
      tile('Accuracy', pct(stats.accuracy), `${stats.hits} of ${stats.answers} not missed (correct ${c.correct}, mixed ${c.mixed})`),
      tile('Misses', String(stats.misses), `wrong ${c.wrong}, timed out ${c.timeout}`),
      tile('Average EV given up', stats.avg_ev_given_up_bb === null ? 'none' : bb(stats.avg_ev_given_up_bb), `over ${stats.ev_n} answer${stats.ev_n === 1 ? '' : 's'} whose key has EVs`),
      tile('Runs', String(stats.runs), `${stats.answers} questions answered`));
    const tables = [];
    const add = (title, headers, rows) => { if (rows.length) { const d = mk('div', undefined, 'dr-block'); d.append(mk('h4', title), table(headers, rows)); tables.push(d); } };
    add('By drill type', ['Type', ...HEAD.slice(1)], stats.by_type.map(g => summaryRow(kl(g.key), g)));
    add('By stack band (shove or fold)', ['Stack', ...HEAD.slice(1)], stats.by_band.map(g => summaryRow(g.key, g)));
    add('By spot', ['Spot', ...HEAD.slice(1)], stats.by_spot.map(g => summaryRow(g.key, g)));
    const worst = stats.by_class.slice().sort((a, b) => b.misses - a.misses || (a.accuracy - b.accuracy) || (b.n - a.n)).slice(0, 12);
    add(`By hand class (the ${worst.length} with most misses)`, ['Hand', ...HEAD.slice(1)], worst.map(g => summaryRow(g.key, g)));
    $('dr-tables').replaceChildren(...tables);
    renderOmaha(stats.omaha);
    renderHeat(stats.heat);
    renderTrend(stats.trend);
    $('dr-digest').textContent = `Stats digest ${stats.digest}: a short hash of the numbers on this page. The same stored answers always give the same digest.`;
    $('dr-defs').replaceChildren(...stats.definitions.map(d => { const li = mk('li'); li.append(mk('strong', `${d.name}. `), document.createTextNode(d.text)); return li; }));
  }
  function renderResults(out) {
    show('results');
    const run = out.run;
    S.shown = run;
    $('dr-filter-label').hidden = true;
    $('dr-res-title').textContent = 'Results of this run';
    renderStats(out.stats, `${kl(run.kind)} · ${when(run.created)}${run.kind === 'deck' ? '' : ` · seed ${run.seed}`} · ${run.answered}${run.planned ? ` of ${run.planned}` : ''} answered`);
    $('dr-res-repeat').hidden = run.kind === 'deck' || run.kind === 'pfring' || run.kind === 'eqdrill' || run.kind === 'studdrill' || run.kind === 'discard';
    $('dr-res-msg').textContent = '';
    const rows = out.questions.map(q => [q.n, `${q.cards.join(' ')} (${q.hand})`, q.spot, q.answer_label || 'timed out', GRADE[q.grade],
      q.freq === null ? 'n/a' : pct(q.freq), q.ev_given_up_bb === null ? 'none' : bb(q.ev_given_up_bb), q.key_label]);
    $('dr-qlist').replaceChildren(table(['#', 'Hand', 'Spot', 'Your answer', 'Grade', 'Key took it', 'EV given up', 'Answer key'], rows));
    $('dr-qdetails').hidden = false;
    checkDeck();
  }
  async function showResults(id) {
    try {
      renderResults(await api('drills/results', { run: id }));
      prefs.set('drills.run', null);
    } catch (e) { show('setup'); say('dr-setup-msg', e.message, true); }
  }
  async function showAll() {
    try {
      const out = await api('drills/stats', S.filter ? { type: S.filter } : {});
      show('results');
      S.shown = null;
      $('dr-filter-label').hidden = false;
      $('dr-filter').value = S.filter;
      $('dr-res-title').textContent = 'All results';
      renderStats(out.stats, S.filter ? `Every ${KINDS[S.filter].label.toLowerCase()} answer` : 'Every answer in every run');
      $('dr-res-repeat').hidden = true;
      $('dr-qdetails').hidden = true;
      $('dr-res-msg').textContent = '';
      checkDeck();
    } catch (e) { say('dr-setup-msg', e.message, true); }
  }
  async function checkDeck() {
    try {
      const d = await api('drills/deck', {});
      $('dr-res-deck').disabled = !d.count;
      $('dr-res-deck').textContent = d.count ? `Drill my ${d.count} missed hand${d.count === 1 ? '' : 's'}` : 'No missed hands to drill';
    } catch (e) { $('dr-res-deck').disabled = true; }
  }
  async function regrade() {
    say('dr-res-msg', 'Re-grading…');
    try {
      const out = await api('drills/regrade', S.shown ? { run: S.shown.id } : {});
      const parts = [`Checked ${out.checked} answer${out.checked === 1 ? '' : 's'}: ${out.changed} changed grade, ${out.rekeyed} graded again against a newer key with the same result, ${out.unchanged} unchanged`];
      if (out.unavailable) parts.push(`${out.unavailable} could not be re-graded because their answer key no longer exists (their grades are kept)`);
      say('dr-res-msg', `${parts.join('; ')}. Replaced grades are kept in the database history.`);
      if (out.changed || out.rekeyed) { if (S.shown) await showResults(S.shown.id); else await showAll(); say('dr-res-msg', `${parts.join('; ')}. Replaced grades are kept in the database history.`); }
    } catch (e) { say('dr-res-msg', e.message, true); }
  }

  // ---------- wiring ----------
  for (const b of $('dr-kind').querySelectorAll('button')) b.addEventListener('click', () => { S.setup.kind = b.dataset.kind; save(); say('dr-setup-msg', ''); kindButtons(); });
  for (const b of $('dr-role').querySelectorAll('button')) b.addEventListener('click', () => { S.setup.role = b.dataset.role; save(); drawShove(); });
  const num = (id, key, lo, hi) => $(id).addEventListener('input', e => { const v = parseFloat(e.target.value); if (v >= lo && v <= hi) { S.setup[key] = v; save(); for (const b of $('dr-bands').querySelectorAll('button')) b.setAttribute('aria-pressed', String(+b.dataset.lo === +S.setup.lo && +b.dataset.hi === +S.setup.hi)); } });
  num('dr-lo', 'lo', 1, 25); num('dr-hi', 'hi', 1, 25);
  $('dr-border').addEventListener('change', e => { S.setup.border = e.target.checked; save(); drawShove(); });
  $('dr-gap').addEventListener('change', e => { S.setup.gap = parseFloat(e.target.value); save(); });
  $('dr-set').addEventListener('change', e => { S.setup.set = e.target.value; S.setup.spots = null; save(); drawChart(); });
  $('dr-hands').addEventListener('change', e => { S.setup.hands = e.target.value; save(); });
  $('dr-oset').addEventListener('change', e => { S.setup.oset = e.target.value; S.setup.ospots = null; save(); drawOmaha(); });
  $('dr-ohands').addEventListener('change', e => { S.setup.ohands = e.target.value; save(); });
  for (const b of $('dr-street').querySelectorAll('button')) b.addEventListener('click', () => { S.setup.street = b.dataset.street; save(); drawOmaha(); });
  $('dr-bandsq').addEventListener('change', e => { S.setup.bands = e.target.checked; save(); });
  $('dr-level').addEventListener('change', e => { S.setup.level = e.target.value; save(); });
  $('dr-otext').addEventListener('input', e => { S.setup.otext = e.target.value; save(); });
  $('dr-node-clear').addEventListener('click', () => { S.setup.node = null; S.setup.nodeText = ''; save(); drawSolved(); });
  $('dr-deck-limit').addEventListener('input', e => { const v = parseInt(e.target.value, 10); if (v >= 3 && v <= 50) { S.setup.limit = v; save(); } });
  $('dr-count').addEventListener('change', e => { S.setup.count = parseInt(e.target.value, 10); save(); });
  $('dr-timer').addEventListener('change', e => { S.setup.timer = parseInt(e.target.value, 10); save(); });
  $('dr-start').addEventListener('click', () => { save(); startRun(collect()); });
  $('dr-repeat').addEventListener('click', () => { if (S.lastRun) startRun({ repeat: S.lastRun.id, kind: S.lastRun.kind }); });
  $('dr-all').addEventListener('click', () => { S.filter = ''; showAll(); });
  $('dr-filter').addEventListener('change', e => { S.filter = e.target.value; showAll(); });
  $('dr-next').addEventListener('click', next);
  $('dr-stop').addEventListener('click', stop);
  $('dr-res-new').addEventListener('click', async () => { show('setup'); await loadCatalog(); $('dr-start').focus(); });
  $('dr-res-repeat').addEventListener('click', () => { if (S.shown) startRun({ repeat: S.shown.id, kind: S.shown.kind }); });
  $('dr-res-deck').addEventListener('click', () => { S.setup.kind = 'deck'; save(); startRun(collect()); });
  $('dr-regrade').addEventListener('click', regrade);

  // ---------- the other tools hand over a setup ----------
  async function open(req) {
    const s = S.setup;
    if (req.kind === 'shove') {
      const r = v => Math.min(25, Math.max(1, Math.round(v * 2) / 2));
      s.kind = 'shove'; s.lo = r(req.lo); s.hi = r(req.hi); s.role = req.role === 'call' ? 'call' : 'shove';
    } else if (req.kind === 'chart') {
      s.kind = 'chart'; s.set = req.set; s.spots = [req.spot]; s.hands = 'all';
    } else if (req.kind === 'ochart') {
      s.kind = 'ochart'; s.oset = req.set; s.ospots = [req.spot]; s.ohands = 'any';
    } else if (req.kind === 'solved') {
      s.kind = 'solved'; s.node = { solve: req.solve, steps: req.steps }; s.nodeText = req.text || ''; s.solves = null;
    }
    save();
    S.view = 'setup';
    if (window.SolverNav) window.SolverNav.open('drills'); else location.hash = '#solver-tab/drills';
    show('setup');
    await loadCatalog();
    say('dr-setup-msg', req.note || 'Setup filled in. Press Start the drill.');
    $('dr-start').focus();
  }
  window.DrillsUI = { open };

  const pf = $('pf-drill');
  if (pf) pf.addEventListener('click', () => {
    const p = window.phlPushfold;
    if (p && p.stack >= 1 && p.stack <= 25) open({ kind: 'shove', lo: p.stack, hi: p.stack, role: p.side, note: `Setup filled in from the shove-or-fold tool: ${p.stack} bb, you as the ${p.side === 'call' ? 'caller' : 'shover'}. Press Start the drill.` });
  });
  const chb = $('ch-drill');
  if (chb) chb.addEventListener('click', () => {
    const c = window.phlCharts, st = $('ch-status');
    const fail = text => { st.textContent = text; st.classList.add('error'); };
    if (!c || !c.set || !c.set.id) { fail('Save this chart set first: drills read the saved chart.'); return; }
    if (c.dirty) { fail('This chart set has unsaved changes. Press Save first: drills read the saved chart.'); return; }
    const ch = c.set.charts && c.set.charts[c.spot];
    if (!ch || !Object.values(ch.actions).some(r => Object.keys(r).length)) { fail('Nothing is painted in this spot yet, so there is nothing to drill.'); return; }
    open({ kind: 'chart', set: c.set.id, spot: c.spot, note: `Setup filled in from My preflop charts: ${c.set.name}, this spot only. Press Start the drill.` });
  });
  const sdb = $('sd-drill');
  if (sdb) sdb.addEventListener('click', () => {
    const cur = window.SolvedUI && window.SolvedUI.current();
    if (!cur || !cur.solve || !cur.node) return;
    const trail = document.getElementById('sd-crumbs');
    open({ kind: 'solved', solve: cur.solve, steps: cur.steps, text: `One spot of a stored solve (${trail ? trail.textContent.replace(/\s+/g, ' ').trim() : 'the node you were looking at'}): every question is that spot with a different hand.`,
      note: 'Setup filled in from Solved hands: the spot you were looking at. Press Start the drill.' });
  });

  // ---------- start ----------
  async function activate() {
    if (location.hash.split('/')[0] !== '#solver-tab' || (window.SolverNav && window.SolverNav.current() !== 'drills')) return;
    if (S.view === 'setup') await loadCatalog();
    if (!S.ready) {
      S.ready = true;
      const active = prefs.get('drills.run', null);
      if (active && S.view === 'setup') {
        try { const r = await api('drills/run', { run: active }); if (r.run.active && r.run.kind !== 'deck' && r.run.kind !== 'pfring' && r.run.kind !== 'eqdrill' && r.run.kind !== 'studdrill' && r.run.kind !== 'discard') { const note = `You have a run in progress (${r.run.answered} answered). `; const b = mk('button', 'Resume it', 'secondary small'); b.type = 'button'; b.addEventListener('click', () => resume_(active)); $('dr-setup-msg').replaceChildren(document.createTextNode(note), b); } } catch (e) { prefs.set('drills.run', null); }
      }
    }
  }
  window.addEventListener('solver-tool', activate);
  window.addEventListener('hashchange', activate);
  window.phlDrills = S;                                  // read by the browser checks
  activate();
})();
