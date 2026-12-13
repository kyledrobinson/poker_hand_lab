'use strict';
/* The Pineapple discard drill of the Solver tab (server side: discardtrainer.py). You see three hole cards (and the flop, in Crazy Pineapple), mark one to
   throw away and confirm; then the page shows your share of the pot, if all the cards are dealt out and nobody folds, for each of the three hands you could
   keep, from the site's own range calculator with its own exact / sampled label. The keep with the highest share is called that and nothing else: no pick is
   "correct" or "wrong". The figures never come with the question; they arrive after the pick is sent.
   Page text is set with textContent only. Tiles and tables of the equity drill are reused through window.EqDrillKit (equitydrill.js).
   Keys: 1, 2 or 3 mark a card, Enter confirms, Enter again for the next question. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('discard-trainer')) return;
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const SUITS = { c: ['♣', 'clubs'], d: ['♦', 'diamonds'], h: ['♥', 'hearts'], s: ['♠', 'spades'] };
  const RANK_NAMES = { A: 'ace', K: 'king', Q: 'queen', J: 'jack', T: 'ten' };
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const one = v => (v === null || v === undefined ? 'n/a' : Number(v).toFixed(1));
  const pctOf = v => (v === null || v === undefined ? 'n/a' : `${Math.round(v * 100)}%`);
  const say = (id, text, error) => { const e = $(id); e.textContent = text || ''; e.classList.toggle('error', Boolean(error)); };
  const kit = () => window.EqDrillKit || null;
  const rankText = r => (r === 'T' ? '10' : r);
  const cardText = c => `${rankText(c[0])}${SUITS[c[1]][0]}`;
  const cardAria = c => `${RANK_NAMES[c[0]] || c[0]} of ${SUITS[c[1]][1]}`;
  const cardsText = cs => cs.map(cardText).join(' ');
  const countWord = b => (b.samples ? `, ${Number(b.samples).toLocaleString('en-US')} ${b.method === 'exact' ? 'runouts' : 'samples'}` : '');
  const basisText = b => `${b.method === 'exact' ? 'Exact' : 'Sampled'}${countWord(b)}. ${b.note}`;

  const S = { cfg: null, run: null, q: null, sel: null, answered: false, busy: false, view: 'setup', shownAt: 0, done: false };

  // ---------------------------------------------------------------- the setup form
  function visible() {
    const range = $('dtr-opponent').value === 'range';
    $('dtr-role-box').hidden = !range;
    $('dtr-width-box').hidden = !range;
    $('dtr-preset-note').hidden = !range;
    const v = S.cfg && S.cfg.variants.find(x => x.key === $('dtr-variant').value);
    $('dtr-variant-note').textContent = v ? v.note : '';
  }
  const readSetup = () => ({ variant: $('dtr-variant').value, opponent: $('dtr-opponent').value, role: $('dtr-role').value, width: $('dtr-width').value });
  function fill(setup) {
    for (const [id, key] of [['dtr-variant', 'variant'], ['dtr-opponent', 'opponent'], ['dtr-role', 'role'], ['dtr-width', 'width']]) {
      if (setup[key] && Array.from($(id).options).some(o => o.value === setup[key])) $(id).value = setup[key];
    }
    visible();
  }
  function loadConfig() { return S.cfg ? Promise.resolve() : (S.loading = S.loading || loadConfigNow().finally(() => { S.loading = null; })); }      // one load at a time: a second event must not rebuild the form over a link's settings
  async function loadConfigNow() {
    if (S.cfg) return;
    try { S.cfg = await api('discardtrainer/setup', {}); } catch (e) { say('dtr-setup-msg', e.message, true); return; }
    const c = S.cfg;
    $('dtr-variant').replaceChildren(...c.variants.map(v => new Option(v.name, v.key)));
    $('dtr-opponent').replaceChildren(...c.opponents.map(o => new Option(o.name, o.key)));
    $('dtr-role').replaceChildren(new Option('Any of them', 'any'), ...c.roles.map(r => new Option(r.name, r.key)));
    $('dtr-width').replaceChildren(new Option('Any width', 'any'), ...c.widths.map(w => new Option(w.name, w.key)));
    $('dtr-count').replaceChildren(...c.counts.map(n => new Option(String(n), String(n))));
    $('dtr-def').textContent = c.definition;
    $('dtr-preset-note').textContent = c.preset_note;
    $('dtr-standing').textContent = `${c.standing} ${c.opponent_note}`;
    const saved = prefs.get('dtr.setup', null);
    if (saved && saved.setup) { fill(saved.setup); if (saved.count && c.counts.includes(saved.count)) $('dtr-count').value = String(saved.count); } else visible();
    runsList();
  }

  // ---------------------------------------------------------------- views and the cards
  function show(view) {
    S.view = view;
    $('dtr-setup').hidden = view !== 'setup';
    $('dtr-run').hidden = view !== 'run';
    $('dtr-results').hidden = view !== 'results';
    $('discard-trainer').classList.toggle('dtr-running', view === 'run');
  }
  function bring(id) { $(id).scrollIntoView({ block: 'start' }); }
  function cardEl(code) {
    const e = mk('span', cardText(code), `eqd-card eqd-suit-${code[1]}`);
    e.setAttribute('aria-label', cardAria(code));
    return e;
  }
  function row(label, cards, id) {
    const box = mk('div', undefined, 'eqd-row');
    box.id = id;
    box.append(mk('span', label, 'eqd-rowlabel'));
    const cs = mk('span', undefined, 'eqd-cardrow');
    cs.setAttribute('role', 'img');
    cs.setAttribute('aria-label', `${label}: ${cards.map(cardAria).join(', ')}`);
    cs.append(...cards.map(cardEl));
    box.append(cs);
    return box;
  }
  function setBusy(on) {
    S.busy = on;
    $('dtr-start').disabled = on;
    $('dtr-confirm').disabled = on || S.answered || S.sel === null;
    $('dtr-next').disabled = on;
    for (const b of $('dtr-cards').querySelectorAll('button')) b.disabled = on || S.answered;
  }
  function mark(i) {
    if (S.answered || S.busy) return;
    S.sel = i;
    $('dtr-cards').querySelectorAll('.dtr-col').forEach((col, j) => {
      col.classList.toggle('dtr-sel', j === i);
      const b = col.querySelector('button');
      b.setAttribute('aria-pressed', j === i ? 'true' : 'false');
      col.querySelector('.dtr-tag').textContent = j === i ? 'throw away' : '';
    });
    $('dtr-confirm').disabled = false;
    say('dtr-run-msg', '');
  }
  function showQuestion(q, progress) {
    S.q = q;
    S.sel = null;
    S.answered = false;
    S.done = false;
    show('run');
    const run = S.run;
    $('dtr-progress').textContent = `${q.variant_name} · question ${q.n}${run.planned ? ` of ${run.planned}` : ''} · seed ${run.seed}`;
    $('dtr-prompt').textContent = q.prompt;
    const opp = q.opponent;
    const parts = [];
    if (q.board.length) parts.push(row('Flop', q.board, 'dtr-board'));
    if (opp.kind === 'hand') parts.push(row('Opponent holds', opp.cards, 'dtr-opp'));
    else {
      const box = mk('div', undefined, 'eqd-row');
      box.id = 'dtr-opp';
      box.append(mk('span', 'Opponent range', 'eqd-rowlabel'));
      const text = mk('span', undefined, 'eqd-range');
      text.append(mk('strong', `${opp.name} (teaching preset)`), mk('span', opp.notation, 'eqd-notation'),
        mk('span', `${opp.combos} combinations left${opp.combos !== opp.combos_total ? ` (${opp.combos_total} before the cards you can see are removed)` : ''}`, 'fine'));
      box.append(text);
      parts.push(box);
    }
    $('dtr-spot').replaceChildren(...parts);
    $('dtr-cards').replaceChildren(...q.cards.map((c, i) => {
      const col = mk('div', undefined, 'dtr-col');
      col.dataset.index = String(i);
      const b = mk('button', undefined, `dtr-card eqd-suit-${c[1]}`);
      b.type = 'button';
      b.id = `dtr-card-${i}`;
      b.setAttribute('aria-pressed', 'false');
      b.setAttribute('aria-label', `${cardAria(c)}, key ${i + 1}: throw it away`);
      b.append(mk('strong', cardText(c)), mk('small', `key ${i + 1}`));
      b.addEventListener('click', () => mark(i));
      col.append(b, mk('span', '', 'dtr-tag'), mk('div', undefined, 'dtr-fig'));
      return col;
    }));
    $('dtr-result').replaceChildren();
    $('dtr-verdict-box').replaceChildren();
    $('dtr-next').hidden = true;
    $('dtr-confirm').hidden = false;
    $('dtr-finish').hidden = false;
    say('dtr-run-msg', '');
    S.shownAt = Date.now();
    setBusy(false);
    bring('dtr-run');
    $('dtr-card-0').focus({ preventScroll: true });
  }

  // ---------------------------------------------------------------- the reveal
  function figureTile(f, out) {
    const K = kit();
    const note = f.highest ? 'highest share of the three' : `${one(f.below)} points below the highest`;
    const sub = f.method === 'exact' ? note : `${note} · s.e. ${Number(f.se_points).toFixed(1)}`;
    const t = K ? K.tile(`Keep ${cardsText(f.keep)}`, `${one(f.pct)}%`, sub) : mk('div', `Keep ${cardsText(f.keep)}: ${one(f.pct)}%`, 'eqd-tile');
    t.classList.add('dtr-figtile');
    if (f.highest) t.classList.add('dtr-top');
    return t;
  }
  function reveal(out) {
    out.figures.forEach(f => {
      const col = $('dtr-cards').children[f.index];
      col.classList.toggle('dtr-picked', f.picked);
      col.classList.toggle('dtr-sel', f.picked);
      col.querySelector('.dtr-tag').textContent = f.picked ? 'you threw this' : '';
      col.querySelector('.dtr-fig').replaceChildren(figureTile(f, out));
    });
    const box = mk('div', undefined, 'eqd-reveal');
    box.id = 'dtr-reveal';
    const verdict = mk('p', out.lines[0], out.highest ? 'eqd-line eqd-close' : 'eqd-line');
    verdict.id = 'dtr-verdict';
    box.append(verdict);
    const notes = mk('div', undefined, 'dtr-notes');
    notes.append(mk('p', out.lines[1], 'fine dtr-standing'));
    const label = mk('p', basisText(out.basis), 'fine eqd-basis');
    label.id = 'dtr-basis';
    notes.append(label, mk('p', `${out.dead_note} ${out.same_note}`, 'fine'), mk('p', out.opponent_note, 'fine'));
    if (out.question.opponent.kind === 'range') notes.append(mk('p', S.cfg.preset_note, 'fine'));
    $('dtr-verdict-box').replaceChildren(box);
    $('dtr-result').replaceChildren(notes);
  }
  async function confirm() {
    if (S.busy || S.answered || !S.q) return;
    if (S.sel === null) { say('dtr-run-msg', 'Tap one of the three cards to throw away, or press 1, 2 or 3.', true); return; }
    S.answered = true;
    setBusy(true);
    say('dtr-run-msg', 'Working out the three shares…');
    try {
      const out = await api('discardtrainer/answer', { run: S.run.id, n: S.q.n, discard: S.sel, millis: Math.min(36000000, Date.now() - S.shownAt) });
      say('dtr-run-msg', '');
      S.progress = out.progress;
      reveal(out);
      const p = out.progress;
      $('dtr-progress').textContent = `${S.q.variant_name} · answered ${p.answered}${p.planned ? ` of ${p.planned}` : ''} · highest share ${p.highest_so_far} · seed ${S.run.seed}`;
      $('dtr-confirm').hidden = true;
      const next = $('dtr-next');
      next.hidden = false;
      next.textContent = out.done ? 'See the score' : 'Next question';
      S.done = out.done;
      setBusy(false);
      next.focus({ preventScroll: true });
      bring('dtr-run');
    } catch (e) {
      S.answered = false;
      say('dtr-run-msg', e.message, true);
      setBusy(false);
    }
  }
  async function start() {
    if (S.busy) return;
    const body = { setup: readSetup(), count: Number($('dtr-count').value) };
    const seed = $('dtr-seed').value.trim();
    if (seed) body.seed = seed;
    setBusy(true);
    say('dtr-setup-msg', 'Dealing…');
    try {
      const out = await api('discardtrainer/start', body);
      prefs.set('dtr.setup', { setup: body.setup, count: body.count });
      S.run = out.run;
      say('dtr-setup-msg', '');
      showQuestion(out.question, null);
    } catch (e) {
      say('dtr-setup-msg', e.message, true);
    } finally { setBusy(false); }
  }
  async function next() {
    if (S.busy || !S.answered) return;
    if (S.done) { finish(); return; }
    setBusy(true);
    say('dtr-run-msg', 'Dealing…');
    try {
      const out = await api('discardtrainer/question', { run: S.run.id });
      say('dtr-run-msg', '');
      if (out.done) { await finish(); return; }
      showQuestion(out.question, out.progress);
    } catch (e) {
      say('dtr-run-msg', e.message, true);
    } finally { setBusy(false); }
  }
  async function finish() {
    if (!S.run) return;
    try {
      const out = await api('discardtrainer/finish', { run: S.run.id });
      if (out.empty) { say('dtr-setup-msg', 'Nothing was answered, so nothing was kept.'); show('setup'); runsList(); return; }
      results(out);
    } catch (e) {
      say('dtr-run-msg', e.message, true);
    }
  }

  // ---------------------------------------------------------------- the score
  function tableEl(head, rows, id) {
    const K = kit();
    if (K) return K.table(head, rows, id);
    const t = mk('table', undefined, 'eqd-table');
    if (id) t.id = id;
    const h = mk('tr');
    head.forEach(x => h.append(mk('th', x)));
    t.append(h);
    rows.forEach(r => { const tr = mk('tr'); r.forEach(v => tr.append(mk('td', String(v)))); t.append(tr); });
    return t;
  }
  function tileEl(label, value, note) {
    const K = kit();
    if (K) return K.tile(label, value, note);
    const t = mk('div', undefined, 'eqd-tile');
    t.append(mk('small', label), mk('strong', value));
    if (note) t.append(mk('span', note));
    return t;
  }
  function results(out) {
    show('results');
    S.run = out.run;
    const sc = out.score, run = out.run;
    $('dtr-results-title').textContent = `Score · ${when(run.created)} · seed ${run.seed}`;
    say('dtr-results-msg', '');
    const tiles = mk('div', undefined, 'eqd-tiles');
    tiles.id = 'dtr-score-tiles';
    tiles.append(tileEl('Answered', String(sc.n), run.planned ? `of ${run.planned}` : ''),
      tileEl('Picked the highest share', `${sc.highest} (${pctOf(sc.highest_share)})`, 'a tie at the top counts for both'),
      tileEl('Within 1 point', `${sc.within1} (${pctOf(sc.within1_share)})`, 'of the highest share'),
      tileEl('Points given up', `${one(sc.mean_below)}`, 'average, below the highest share'));
    const parts = [tiles];
    const lines = mk('div');
    lines.id = 'dtr-biggest';
    lines.append(mk('h4', 'The biggest gaps'));
    if (!sc.biggest.length) lines.append(mk('p', 'Every pick was the highest share of the three.', 'fine'));
    const list = mk('ul', undefined, 'eqd-worst');
    for (const w of sc.biggest) list.append(mk('li', `Question ${w.n}, ${w.variant === 'pine' ? 'Pineapple' : 'Crazy Pineapple'}: ${one(w.below)} points below the highest share.`));
    lines.append(list);
    const byVariant = mk('div');
    byVariant.append(mk('h4', 'Totals by game'), tableEl(['Game', 'Answered', 'Highest share', 'Within 1 point', 'Points given up'],
      sc.by_variant.map(v => [v.name, v.n, v.highest, v.within1, one(v.mean_below)]), 'dtr-by-variant'));
    const every = mk('div');
    every.append(mk('h4', 'Every question'), tableEl(['#', 'Game', 'Your cards', 'Flop', 'You threw', 'Your share', 'Highest', 'Below', 'Where the numbers came from'],
      out.questions.map(q => [q.n, q.variant_name, cardsText(q.cards), q.board.length ? cardsText(q.board) : 'none', cardText(q.discard_card), `${one(q.pct)}%`, `${one(q.top)}%`,
        q.highest ? 'highest' : `${one(q.below)}`, `${q.basis.method}${countWord(q.basis).replace(/^, /, ' (')}${q.basis.samples ? ')' : ''}`]), 'dtr-every'));
    parts.push(lines, byVariant, every, mk('p', out.standing, 'fine'));
    if (out.questions.some(q => q.opponent.kind === 'range')) parts.push(mk('p', out.preset_note, 'fine'));
    $('dtr-score').replaceChildren(...parts);
    bring('dtr-results');
  }
  async function runsList() {
    let out;
    try { out = await api('discardtrainer/runs', {}); } catch (e) { return; }
    $('dtr-runs-box').hidden = !out.runs.length;
    $('dtr-runs').replaceChildren(...out.runs.map(r => {
      const li = mk('li');
      li.append(mk('span', `${when(r.created)} · ${r.variant_name} · seed ${r.seed} · ${r.answered}${r.planned ? ` of ${r.planned}` : ''} answered${r.answered ? ` · highest share ${r.highest}, ${one(r.mean_below)} points given up on average` : ''} `));
      const score = mk('button', 'Score', 'secondary small');
      score.type = 'button';
      score.addEventListener('click', async () => { try { results(await api('discardtrainer/results', { run: r.id })); } catch (e) { say('dtr-setup-msg', e.message, true); } });
      li.append(score);
      if (r.active && (!r.planned || r.answered < r.planned)) {
        const resume = mk('button', 'Resume', 'secondary small');
        resume.type = 'button';
        resume.addEventListener('click', async () => {
          try { const q = await api('discardtrainer/question', { run: r.id }); S.run = r; if (q.done) { await finish(); return; } showQuestion(q.question, q.progress); } catch (e) { say('dtr-setup-msg', e.message, true); }
        });
        li.append(' ', resume);
      }
      return li;
    }));
  }

  // ---------------------------------------------------------------- wiring
  for (const id of ['dtr-variant', 'dtr-opponent']) $(id).addEventListener('change', visible);
  $('dtr-start').addEventListener('click', () => start());
  $('dtr-confirm').addEventListener('click', confirm);
  $('dtr-next').addEventListener('click', next);
  $('dtr-finish').addEventListener('click', finish);
  $('dtr-quit').addEventListener('click', () => { show('setup'); runsList(); });
  $('dtr-again').addEventListener('click', () => { show('setup'); runsList(); });
  document.addEventListener('keydown', e => {
    if (S.view !== 'run' || $('discard-trainer').hidden || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (e.target.tagName || '').toLowerCase();
    if (e.key === 'Enter') {
      const onCard = tag === 'button' && e.target.classList.contains('dtr-card');
      if (onCard && S.sel !== null && !S.answered) { e.preventDefault(); confirm(); return; }      // a card is marked: Enter confirms, whichever card has the focus
      if (tag === 'button' || tag === 'a' || tag === 'select' || tag === 'textarea') return;      // any other focused button does its own click
      e.preventDefault();
      if (S.answered) next(); else confirm();
    } else if (/^[1-3]$/.test(e.key) && !S.answered && tag !== 'select' && tag !== 'textarea' && !(tag === 'input' && e.target.type !== 'range')) {
      e.preventDefault();
      mark(Number(e.key) - 1);
      $(`dtr-card-${Number(e.key) - 1}`).focus({ preventScroll: true });
    }
  });
  // A link from Tonight's plan (#solver-tab/discardtrainer?variant=pine&opponent=hand&count=10) sets the form up; the person still presses Start.
  function applyLink() {
    const p = window.SolverNav && window.SolverNav.takeParams('discardtrainer');
    if (!p || !S.cfg) return;
    const setup = {};
    for (const k of ['variant', 'opponent']) if (p.get(k)) setup[k] = p.get(k);
    fill(setup);
    const n = p.has('count') ? Number(p.get('count')) : NaN;
    if (S.cfg.counts.includes(n)) $('dtr-count').value = String(n);
    if (S.view !== 'run') { show('setup'); say('dtr-setup-msg', 'Set up from your plan. Press Start when you are ready.'); }
  }
  async function maybeStart() {
    if (location.hash.split('/')[0] !== '#solver-tab') return;
    if (window.SolverNav && window.SolverNav.current() === 'discardtrainer') { await loadConfig(); applyLink(); }
  }
  window.addEventListener('hashchange', maybeStart);
  window.addEventListener('solver-tool', maybeStart);
  show('setup');
  maybeStart();
})();
