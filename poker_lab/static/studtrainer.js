'use strict';
/* The Stud and Razz trainer of the Solver tab (server side: studtrainer.py). Three drills on one page: Dead cards (a third-street deal is shown for a few seconds
   while players fold, then a question about what was seen), Who is ahead on board (the best board, who acts first, who brings it in, by the game's own rules)
   and the Share estimate (Razz, third or fourth street, guessed like the equity drill). It counts, ranks by the rules and estimates: no advice, and the
   estimate is never marked right or wrong. The answer never comes with the question; it arrives after the reply is sent.
   Page text is set with textContent only. The answer widgets, tiles, table and calibration chart of the equity drill are reused through window.EqDrillKit
   (equitydrill.js). Keys: digits answer, Enter for the next question; while a deal is up, Enter hides it. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('stud-trainer')) return;
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const SUITS = { c: ['♣', 'clubs'], d: ['♦', 'diamonds'], h: ['♥', 'hearts'], s: ['♠', 'spades'] };
  const RANK_NAMES = { A: 'ace', K: 'king', Q: 'queen', J: 'jack', T: 'ten' };
  const PLURAL = { A: 'aces', K: 'kings', Q: 'queens', J: 'jacks', T: 'tens', 9: 'nines', 8: 'eights', 7: 'sevens', 6: 'sixes', 5: 'fives', 4: 'fours', 3: 'threes', 2: 'twos' };
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const say = (id, text, error) => { const e = $(id); e.textContent = text || ''; e.classList.toggle('error', Boolean(error)); };
  const kit = () => window.EqDrillKit || null;
  const one = v => (v === null || v === undefined ? 'n/a' : Number(v).toFixed(1));
  const signed = v => (v === null || v === undefined ? 'n/a' : `${v > 0 ? '+' : v < 0 ? '-' : ''}${Math.abs(v).toFixed(1)}`);
  const pctOf = v => (v === null || v === undefined ? 'n/a' : `${Math.round(v * 100)}%`);
  const rankText = r => (r === 'T' ? '10' : r);
  const cardText = c => `${rankText(c[0])}${SUITS[c[1]][0]}`;
  const cardAria = c => `${RANK_NAMES[c[0]] || c[0]} of ${SUITS[c[1]][1]}`;

  const S = { cfg: null, run: null, q: null, phase: 'none', answered: false, busy: false, view: 'setup', shownAt: 0, timers: [], clock: null, done: false, folded: new Set() };

  // ---------------------------------------------------------------- the setup form
  function visible() {
    const drill = $('std-drill').value, share = drill === 'share';
    $('std-show-box').hidden = drill !== 'dead';
    $('std-street-box').hidden = !share;
    for (const o of $('std-game').options) o.disabled = share && o.value !== 'razz';
    if (share) $('std-game').value = 'razz';
    const d = S.cfg && S.cfg.drills.find(x => x.key === drill);
    $('std-drill-note').textContent = d ? d.note : '';
  }
  function readSetup() {
    return { drill: $('std-drill').value, game: $('std-game').value, show: Number($('std-show').value), street: $('std-street').value };
  }
  function fill(setup) {
    for (const [id, key] of [['std-drill', 'drill'], ['std-game', 'game'], ['std-show', 'show'], ['std-street', 'street']]) {
      if (setup[key] !== undefined && Array.from($(id).options).some(o => o.value === String(setup[key]))) $(id).value = String(setup[key]);
    }
    visible();
  }
  function loadConfig() { return S.cfg ? Promise.resolve() : (S.loading = S.loading || loadConfigNow().finally(() => { S.loading = null; })); }      // one load at a time: a second event must not rebuild the form over a link's settings
  async function loadConfigNow() {
    if (S.cfg) return;
    try { S.cfg = await api('studtrainer/setup', {}); } catch (e) { say('std-setup-msg', e.message, true); return; }
    const c = S.cfg;
    $('std-drill').replaceChildren(...c.drills.map(d => new Option(d.name, d.key)));
    $('std-game').replaceChildren(...c.games.map(g => new Option(g.name, g.key)));
    $('std-count').replaceChildren(...c.counts.map(n => new Option(String(n), String(n))));
    $('std-show').replaceChildren(...c.show.map(s => new Option(s ? `${s} seconds` : 'Until I press', String(s))));
    $('std-show').value = '5';
    $('std-street').replaceChildren(...c.streets.map(s => new Option(s.name, s.key)));
    $('std-def').textContent = c.not_offered;
    const saved = prefs.get('std.setup', null);
    if (saved && saved.setup) { fill(saved.setup); if (saved.count && c.counts.includes(saved.count)) $('std-count').value = String(saved.count); } else visible();
    runsList();
  }

  // ---------------------------------------------------------------- views and timers
  function clearTimers() {
    for (const t of S.timers) clearTimeout(t);
    S.timers = [];
    if (S.clock) { clearInterval(S.clock); S.clock = null; }
    $('std-clock-left').hidden = true;
  }
  function show(view) {
    S.view = view;
    $('std-setup').hidden = view !== 'setup';
    $('std-run').hidden = view !== 'run';
    $('std-results').hidden = view !== 'results';
    $('stud-trainer').classList.toggle('std-running', view === 'run');
    if (view !== 'run') clearTimers();
  }
  function bring(id) { $(id).scrollIntoView({ block: 'start' }); }

  // ---------------------------------------------------------------- drawing a table (the Play tab's stud layout at a reduced size)
  function cardEl(code, extra) {
    const e = mk('span', cardText(code), `std-card eqd-suit-${code[1]}${extra ? ' ' + extra : ''}`);
    e.setAttribute('aria-label', cardAria(code));
    return e;
  }
  function backs(n) {
    const box = mk('span', undefined, 'std-backs');
    box.setAttribute('role', 'img');
    box.setAttribute('aria-label', `${n} face-down card${n === 1 ? '' : 's'}`);
    for (let i = 0; i < n; i++) box.append(mk('span', undefined, 'std-back'));
    return box;
  }
  function seatEl(s, o) {
    const folded = o.folded && o.folded.has(s.seat);
    const e = mk('div', undefined, `std-seat${s.hero ? ' std-hero' : ''}${folded ? ' std-folded' : ''}${o.opener === s.seat ? ' std-opener' : ''}${o.pick === s.seat ? ' std-pick' : ''}`);
    e.dataset.seat = String(s.seat);
    const label = s.hero ? `You (${s.seat})` : `Seat ${s.seat}`;
    e.append(mk('span', label, 'std-seatlabel'));
    const row = mk('span', undefined, 'std-cardrow');
    if (folded && !o.revealFolded) {
      row.append(mk('span', 'folded', 'std-foldtext'));
    } else {
      row.append(backs(2));
      for (const c of (Array.isArray(s.up) ? s.up : [s.up])) row.append(cardEl(c, o.marked && o.marked.has(c) ? 'std-mark' : ''));
    }
    e.append(row);
    if (folded && o.revealFolded) e.append(mk('span', 'folded', 'fine std-foldnote'));
    if (o.opener === s.seat && o.notes) e.append(mk('span', 'brings it in', 'fine std-foldnote'));
    return e;
  }
  function heroRow(cards, marked) {
    const box = mk('div', undefined, 'std-row');
    box.id = 'std-hero';
    box.append(mk('span', 'You hold', 'std-rowlabel'));
    const cs = mk('span', undefined, 'std-cardrow');
    cs.setAttribute('role', 'img');
    cs.setAttribute('aria-label', `You hold: ${cards.map(cardAria).join(', ')}`);
    cs.append(...cards.map(c => cardEl(c, marked && marked.has(c) ? 'std-mark' : '')));
    box.append(cs);
    return box;
  }
  function plainRow(label, cards, id, hidden, marked) {
    const box = mk('div', undefined, 'std-row');
    if (id) box.id = id;
    box.append(mk('span', label, 'std-rowlabel'));
    const cs = mk('span', undefined, 'std-cardrow');
    if (hidden) cs.append(backs(hidden));
    cs.append(...cards.map(c => cardEl(c, marked && marked.has(c) ? 'std-mark' : '')));
    box.append(cs);
    return box;
  }
  // o: { folded: Set of seats whose cards are gone, revealFolded, marked: Set of cards, opener, notes, pick }
  function drawTable(q, o) {
    const box = $('std-table');
    o = o || {};
    if (q.drill === 'share') {
      const parts = [plainRow('You hold', [...q.hero.down, ...q.hero.up], 'std-hero', 0, null), plainRow('Opponent shows', q.opponent.up, 'std-opp', 2, null),
        plainRow('Dead upcards', q.dead, 'std-dead', 0, null)];
      parts[0].querySelector('.std-cardrow').setAttribute('aria-label', `You hold: ${[...q.hero.down, ...q.hero.up].map(cardAria).join(', ')}`);
      box.dataset.seats = '0';
      box.replaceChildren(...parts);
      return;
    }
    const grid = mk('div', undefined, 'std-seats');
    grid.id = 'std-seats';
    box.dataset.seats = String(q.seats.length);
    grid.append(...q.seats.map(s => seatEl(s, o)));
    const parts = [grid];
    if (q.drill === 'dead') {
      const hero = q.seats.find(s => s.hero);
      parts.push(heroRow([...hero.down, hero.up], o.marked));
    }
    box.replaceChildren(...parts);
  }
  function hiddenTable() {
    const box = $('std-table');
    box.dataset.seats = '0';
    const p = mk('p', 'The cards are hidden. Answer from what you saw.', 'std-hidden');
    p.id = 'std-hidden';
    box.replaceChildren(p);
  }

  // ---------------------------------------------------------------- a run
  function setBusy(on) {
    S.busy = on;
    $('std-start').disabled = on;
    $('std-confirm').disabled = on || S.answered;
    $('std-number').disabled = S.answered;
    $('std-slider').disabled = S.answered;
    $('std-next').disabled = on;
    for (const b of $('std-options').querySelectorAll('button')) b.disabled = on || S.answered;
  }
  function buildOptions(q) {
    const box = $('std-options');
    box.replaceChildren();
    q.options.forEach((opt, i) => {
      const text = q.kind === 'live' ? rankText(opt) : q.drill === 'board' ? `Seat ${opt}` : String(opt);
      const key = q.kind === 'live' ? i + 1 : q.drill === 'board' ? opt : opt;
      const b = mk('button', undefined, 'secondary std-opt');
      b.type = 'button';
      b.dataset.value = String(opt);
      b.append(mk('strong', text), mk('small', ` (${key})`));
      b.setAttribute('aria-label', q.kind === 'live' ? `${PLURAL[opt]}, key ${key}` : `${text}, key ${key}`);
      b.addEventListener('click', () => submit(opt));
      box.append(b);
    });
  }
  function startWatch(q) {
    S.phase = 'watch';
    const folds = q.folds;
    S.folded = new Set();
    drawTable(q, { folded: S.folded, opener: q.bring_in, notes: true });
    $('std-prompt').textContent = 'Watch the deal: players fold in turn after the bring-in.';
    $('std-ready').hidden = false;
    $('std-answer-box').hidden = true;
    $('std-options').hidden = true;
    const total = q.show ? q.show * 1000 : 0;
    folds.forEach((seat, i) => {
      const at = total ? total * (0.25 + 0.55 * (folds.length > 1 ? i / (folds.length - 1) : 0)) : 1500 + i * 1200;
      S.timers.push(setTimeout(() => { S.folded.add(seat); drawTable(q, { folded: S.folded, opener: q.bring_in, notes: true }); }, at));
    });
    if (total) {
      S.timers.push(setTimeout(endWatch, total));
      const deadline = Date.now() + total;
      const tick = () => { $('std-clock-left').hidden = false; $('std-clock-left').textContent = `${Math.max(0, Math.ceil((deadline - Date.now()) / 1000))} s left`; };
      tick();
      S.clock = setInterval(tick, 250);
    }
  }
  function endWatch() {
    if (S.phase !== 'watch') return;
    clearTimers();
    S.phase = 'ask';
    $('std-ready').hidden = true;
    hiddenTable();
    $('std-prompt').textContent = S.q.prompt;
    $('std-options').hidden = false;
    $('std-answer-box').hidden = true;
    S.shownAt = Date.now();
    const first = $('std-options').querySelector('button');
    if (first) first.focus({ preventScroll: true });
  }
  function showQuestion(q, progress) {
    clearTimers();
    S.q = q;
    S.answered = false;
    S.done = false;
    S.progress = progress || S.progress;
    show('run');
    const run = S.run;
    $('std-progress').textContent = `${q.drill_name} · ${q.game_name} · question ${q.n}${run.planned ? ` of ${run.planned}` : ''} · seed ${run.seed}`;
    $('std-result').replaceChildren();
    $('std-figures').replaceChildren();
    $('std-next').hidden = true;
    $('std-finish').hidden = false;
    $('std-ready').hidden = true;
    say('std-run-msg', '');
    const share = q.drill === 'share';
    $('std-options').hidden = share;
    $('std-answer-box').hidden = !share;
    $('std-options').replaceChildren();
    if (share) {
      $('std-number').value = '';
      $('std-slider').value = '50';
      $('std-slider').classList.remove('touched');
      $('std-confirm').hidden = false;
      $('std-prompt').textContent = q.prompt;
      drawTable(q, {});
      S.phase = 'ask';
    } else {
      buildOptions(q);
      if (q.drill === 'dead') startWatch(q);
      else { S.phase = 'ask'; $('std-prompt').textContent = q.prompt; drawTable(q, {}); }
    }
    S.shownAt = Date.now();
    setBusy(false);
    bring('std-run');
    if (share) $('std-number').focus({ preventScroll: true });
  }
  const readGuess = () => { const raw = $('std-number').value.trim(); if (raw === '') return null; const v = Number(raw); return Number.isInteger(v) && v >= 0 && v <= 100 ? v : NaN; };
  function syncFromNumber() { const v = readGuess(); if (v !== null && !Number.isNaN(v)) { $('std-slider').value = String(v); $('std-slider').classList.add('touched'); } }
  function syncFromSlider() { $('std-number').value = $('std-slider').value; $('std-slider').classList.add('touched'); }

  function markedSet(out) { return new Set(out.marked || []); }
  function revealExact(out) {
    const q = out.question;
    const marked = markedSet(out);
    const folded = new Set(q.folds || []);
    drawTable(q, { folded, revealFolded: true, marked, opener: q.bring_in, pick: q.drill === 'board' ? out.answer_is : 0 });
    const box = mk('div', undefined, 'eqd-reveal');
    box.id = 'std-reveal';
    const verdict = mk('p', out.lines[0], out.right ? 'eqd-line eqd-close' : 'eqd-line');
    verdict.id = 'std-verdict';
    box.append(verdict);
    for (const l of out.lines.slice(1)) box.append(mk('p', l, 'eqd-why'));
    box.append(mk('p', q.drill === 'dead' ? 'The deal again: the cards that count are outlined, and the folded players\' cards are shown as they were.' : 'The board that decides it is outlined.', 'fine'));
    if (q.rule) box.append(mk('p', q.rule, 'fine'));
    $('std-result').replaceChildren(box);
  }
  function revealShare(out) {
    const K = kit();
    const box = mk('div', undefined, 'eqd-reveal');
    box.id = 'std-reveal';
    if (K) {
      const head = mk('div', undefined, 'eqd-tiles');
      head.id = 'std-tiles';
      head.append(K.tile('Your guess', `${out.guess}%`), K.tile('Your share', `${one(out.true)}%`, 'if all the cards are dealt'),
        K.tile('Error', `${signed(out.error)} points`, out.error > 0 ? 'you guessed high' : out.error < 0 ? 'you guessed low' : 'on the number'));
      $('std-figures').replaceChildren(head);
    }
    const verdict = mk('p', out.lines[0], out.close ? 'eqd-line eqd-close' : 'eqd-line');
    verdict.id = 'std-verdict';
    box.append(verdict);
    for (const l of out.lines.slice(1)) box.append(mk('p', l, 'eqd-why'));
    const label = mk('p', out.basis.note, 'fine eqd-basis');
    label.id = 'std-basis';
    box.append(label);
    $('std-result').replaceChildren(box);
  }
  async function submit(value, isGuess) {
    if (S.busy || S.answered || !S.q || S.phase !== 'ask') return;
    const q = S.q;
    const body = { run: S.run.id, n: q.n, millis: Math.min(36000000, Date.now() - S.shownAt) };
    if (q.drill === 'share') {
      let guess = value;
      if (guess === undefined) guess = readGuess();
      if (guess === null || Number.isNaN(guess)) { say('std-run-msg', 'Type a whole number from 0 to 100, or move the slider, then confirm.', true); $('std-number').focus(); return; }
      body.guess = guess;
    } else body.answer = value;
    S.answered = true;
    setBusy(true);
    say('std-run-msg', q.drill === 'share' ? 'Working out the share…' : 'Checking…');
    try {
      const out = await api('studtrainer/answer', body);
      say('std-run-msg', '');
      S.phase = 'done';
      $('std-options').hidden = true;                                 // the answers give way to the explanation, so deal and explanation share a screen
      S.progress = out.progress;
      if (out.drill === 'share') revealShare(out); else revealExact(out);
      const p = out.progress;
      $('std-progress').textContent = out.drill === 'share'
        ? `Answered ${p.answered}${p.planned ? ` of ${p.planned}` : ''} · mean error ${p.mean_abs === null ? 'n/a' : one(p.mean_abs)} points · seed ${S.run.seed}`
        : `Answered ${p.answered}${p.planned ? ` of ${p.planned}` : ''} · right ${p.right_so_far} · seed ${S.run.seed}`;
      for (const b of $('std-options').querySelectorAll('button')) b.classList.toggle('std-chosen', b.dataset.value === String(value));
      const next = $('std-next');
      next.hidden = false;
      next.textContent = out.done ? 'See the score' : 'Next question';
      $('std-confirm').hidden = true;
      $('std-answer-box').hidden = true;
      S.done = out.done;
      setBusy(false);
      next.focus({ preventScroll: true });
      bring('std-run');
    } catch (e) {
      S.answered = false;
      say('std-run-msg', e.message, true);
      setBusy(false);
    }
  }
  async function start(body) {
    if (S.busy) return;
    if (!body) {
      body = { setup: readSetup(), count: Number($('std-count').value) };
      const seed = $('std-seed').value.trim();
      if (seed) body.seed = seed;
    }
    setBusy(true);
    say('std-setup-msg', 'Dealing…');
    try {
      const out = await api('studtrainer/start', body);
      prefs.set('std.setup', { setup: body.setup, count: body.count });
      S.run = out.run;
      say('std-setup-msg', '');
      showQuestion(out.question, null);
    } catch (e) {
      say('std-setup-msg', e.message, true);
    } finally { setBusy(false); }
  }
  async function next() {
    if (S.busy || !S.answered) return;
    if (S.done) { finish(); return; }
    setBusy(true);
    try {
      const out = await api('studtrainer/question', { run: S.run.id });
      if (out.done) { await finish(); return; }
      showQuestion(out.question, out.progress);
    } catch (e) {
      say('std-run-msg', e.message, true);
    } finally { setBusy(false); }
  }
  async function finish() {
    if (!S.run) return;
    try {
      const out = await api('studtrainer/finish', { run: S.run.id });
      if (out.empty) { say('std-setup-msg', 'Nothing was answered, so nothing was kept.'); show('setup'); runsList(); return; }
      results(out);
    } catch (e) {
      say('std-run-msg', e.message, true);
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
    $('std-results-title').textContent = `Score · ${run.drill_name} · ${when(run.created)} · seed ${run.seed}`;
    say('std-results-msg', '');
    const tiles = mk('div', undefined, 'eqd-tiles');
    tiles.id = 'std-score-tiles';
    const parts = [tiles];
    if (out.drill === 'share') {
      tiles.append(tileEl('Guessed', String(sc.n), run.planned ? `of ${run.planned}` : ''), tileEl('Mean error', sc.mean_abs === null ? 'n/a' : `${one(sc.mean_abs)} points`, 'average distance from the true share'),
        tileEl('Lean', sc.signed_mean === null ? 'n/a' : `${signed(sc.signed_mean)} points`, 'guess minus true, averaged: above 0 is high'),
        tileEl('Within 5 points', `${sc.within5} (${pctOf(sc.within5_share)})`, 'called close'), tileEl('Within 10 points', `${sc.within10} (${pctOf(sc.within10_share)})`));
      const lean = mk('p', sc.lean, 'eqd-lean');
      lean.id = 'std-lean';
      parts.push(lean);
      const K = kit();
      if (K) {
        const fig = mk('figure', undefined, 'eqd-figure');
        fig.id = 'std-chart';
        const svg = K.chart(out.questions);
        svg.id = 'std-chart-svg';
        fig.append(svg, mk('figcaption', 'Each dot is one question: your guess across, the true share up. A dot on the diagonal is a guess on the number; above it you guessed low, below it you guessed high. Dots within 5 points of the diagonal are filled.', 'fine'));
        parts.push(fig);
      }
      const worst = mk('div');
      worst.id = 'std-worst';
      worst.append(mk('h4', 'The three biggest misses'));
      const list = mk('ul', undefined, 'eqd-worst');
      for (const w of sc.worst) list.append(mk('li', `Question ${w.n}, ${w.street}${w.street === 3 ? 'rd' : 'th'} street: you guessed ${w.guess}%, the share was ${one(w.true)}% (${signed(w.error)} points).`));
      worst.append(list);
      const street = mk('div');
      street.append(mk('h4', 'Totals by street'), tableEl(['Street', 'Guessed', 'Mean error (points)', 'Lean (points)', 'Within 5'], sc.by_street.map(s => [s.name, s.n, one(s.mean_abs), signed(s.signed_mean), s.within5]), 'std-by-street'));
      const every = mk('div');
      every.append(mk('h4', 'Every question'), tableEl(['#', 'Street', 'You', 'True share', 'Error', 'Where the number came from'],
        out.questions.map(q => [q.n, q.street_name, `${q.guess}%`, `${one(q.true)}%`, signed(q.error), `sampled (${Number(q.basis.samples).toLocaleString('en-US')} deals)`]), 'std-every'));
      parts.push(worst, street, every, mk('p', out.definition, 'fine'));
    } else {
      tiles.append(tileEl('Answered', String(sc.n), run.planned ? `of ${run.planned}` : ''), tileEl('Right', `${sc.right} (${pctOf(sc.share)})`, 'counted from the deal or the rules of the game'));
      const kinds = mk('div');
      kinds.append(mk('h4', 'By kind of question'), tableEl(['Question', 'Answered', 'Right'], sc.by_kind.map(k => [k.name, k.n, k.right]), 'std-by-kind'));
      const every = mk('div');
      every.append(mk('h4', 'Every question'), tableEl(['#', 'Question', 'You', 'Answer', 'Result'], out.questions.map(q => [q.n, q.kind_name, q.answer_text, q.answer_is_text, q.right ? 'right' : 'not right']), 'std-every'));
      parts.push(kinds, every);
    }
    $('std-score').replaceChildren(...parts);
    bring('std-results');
  }
  async function runsList() {
    let out;
    try { out = await api('studtrainer/runs', {}); } catch (e) { return; }
    $('std-runs-box').hidden = !out.runs.length;
    $('std-runs').replaceChildren(...out.runs.map(r => {
      const li = mk('li');
      const sum = r.drill === 'share' ? (r.mean_abs === null || r.mean_abs === undefined ? '' : ` · mean error ${one(r.mean_abs)} points, ${signed(r.signed_mean)} lean`) : ` · ${r.right} right`;
      li.append(mk('span', `${when(r.created)} · ${r.drill_name} · seed ${r.seed} · ${r.answered}${r.planned ? ` of ${r.planned}` : ''} answered${sum} `));
      const score = mk('button', 'Score', 'secondary small');
      score.type = 'button';
      score.addEventListener('click', async () => { try { results(await api('studtrainer/results', { run: r.id })); } catch (e) { say('std-setup-msg', e.message, true); } });
      li.append(score);
      if (r.active && (!r.planned || r.answered < r.planned)) {
        const resume = mk('button', 'Resume', 'secondary small');
        resume.type = 'button';
        resume.addEventListener('click', async () => {
          try { const q = await api('studtrainer/question', { run: r.id }); S.run = r; if (q.done) { await finish(); return; } showQuestion(q.question, q.progress); } catch (e) { say('std-setup-msg', e.message, true); }
        });
        li.append(' ', resume);
      }
      return li;
    }));
  }

  // ---------------------------------------------------------------- wiring
  $('std-drill').addEventListener('change', visible);
  $('std-start').addEventListener('click', () => start());
  $('std-confirm').addEventListener('click', () => submit());
  $('std-ready').addEventListener('click', endWatch);
  $('std-next').addEventListener('click', next);
  $('std-finish').addEventListener('click', finish);
  $('std-quit').addEventListener('click', () => { show('setup'); runsList(); });
  $('std-again').addEventListener('click', () => { show('setup'); runsList(); });
  $('std-number').addEventListener('input', syncFromNumber);
  $('std-slider').addEventListener('input', syncFromSlider);
  $('std-slider').addEventListener('pointerup', syncFromSlider);      // a tap that leaves the slider at 50 is a guess of 50
  document.addEventListener('keydown', e => {
    if (S.view !== 'run' || $('stud-trainer').hidden || e.ctrlKey || e.metaKey || e.altKey) return;
    const tag = (e.target.tagName || '').toLowerCase();
    if (e.key === 'Enter') {
      if (tag === 'button' || tag === 'a' || tag === 'select' || tag === 'textarea') return;      // a focused button does its own click
      e.preventDefault();
      if (S.phase === 'watch') endWatch();
      else if (S.answered) next();
      else if (S.q && S.q.drill === 'share') submit();
    } else if (/^[0-9]$/.test(e.key) && S.phase === 'ask' && !S.answered && S.q) {
      if (S.q.drill === 'share') {
        if (e.target === $('std-number') || tag === 'select' || (tag === 'input' && e.target.type !== 'range')) return;
        e.preventDefault();
        const box = $('std-number');
        box.focus({ preventScroll: true });
        box.value = e.key;
        syncFromNumber();
      } else {
        const d = Number(e.key);
        const opts = S.q.options;
        const value = S.q.kind === 'live' ? opts[d - 1] : opts.includes(d) ? d : undefined;
        if (value === undefined) return;
        e.preventDefault();
        submit(value);
      }
    }
  });
  // A link from Tonight's plan (#solver-tab/studtrainer?drill=dead&game=razz&count=10) sets the form up; the person still presses Start.
  function applyLink() {
    const p = window.SolverNav && window.SolverNav.takeParams('studtrainer');
    if (!p || !S.cfg) return;
    const setup = {};
    for (const k of ['drill', 'game', 'street']) if (p.get(k)) setup[k] = p.get(k);
    fill(setup);
    const n = p.has('count') ? Number(p.get('count')) : NaN;
    if (S.cfg.counts.includes(n)) $('std-count').value = String(n);
    if (S.view !== 'run') { show('setup'); say('std-setup-msg', 'Set up from your plan. Press Start when you are ready.'); }
  }
  async function maybeStart() {
    if (location.hash.split('/')[0] !== '#solver-tab') return;
    if (window.SolverNav && window.SolverNav.current() === 'studtrainer') { await loadConfig(); applyLink(); }
  }
  window.addEventListener('hashchange', maybeStart);
  window.addEventListener('solver-tool', maybeStart);
  show('setup');
  maybeStart();
})();
