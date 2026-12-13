'use strict';
// First-visit tutorial on the Learn tab. Every button drives the real app (training form, Play tab, Hands tab).
(function () {
  const KEY = 'phl-tour';
  const read = () => { try { return localStorage.getItem(KEY); } catch (e) { return null; } };
  const write = v => { try { if (v === null) localStorage.removeItem(KEY); else localStorage.setItem(KEY, v); } catch (e) { /* storage unavailable */ } };

  const STEPS = [
    { title: 'What a solver does',
      text: "A solver finds a strategy that can't be beaten. Whatever the other player does, they can't win chips from it in the long run. The big solvers do this for Hold'em spots, which takes a lot of computing. Here you'll watch one solve a tiny poker game first, because it finishes in about a second and you can read the entire answer." },
    { title: 'Solve a three-card game',
      text: "The practice game uses three cards: a jack, a queen and a king. Each player antes one chip and gets one card. There is one round of betting with a single one-chip bet, then the higher card wins. It's called Kuhn poker. Small as it is, it already has bluffing and bluff-catching." },
    { title: 'Read the answer', needsKuhn: true,
      text: 'This is the whole strategy for the first player\'s toughest spots. The percentages are how often it takes each action. Mixing like this is what makes it unbeatable.' },
    { title: 'Play against it', needsKuhn: true,
      text: 'Now play the three-card game against the strategy you just solved. A panel beside the table shows what the solver would do in your spot and what each choice is worth in chips. After each hand it tells you what your decisions cost you.' },
    { title: 'Go bigger',
      text: "The next size up is Leduc hold'em: six cards, two betting rounds and one board card. It takes about ten seconds to solve and you can play it the same way. Hold'em and the Omaha games are playable here but not solved, so for those the panel shows pot odds and an equity estimate instead. The Hand library replays your own hands from a screenshot and lets you practise them. To play any of the games, open the Rules tab (Games and rules): pick a game and play." },
    { title: 'Hand charts and solvers',
      text: "The Solver tab holds the bigger tools, one at a time: a shove-or-fold chart, a river solver, a turn and river solver, a range-against-range equity tool, and a place to keep your own preflop charts. Each one starts by saying what its grid shows, and the Play tab links to the matching chart while you play." },
  ];

  const state = { step: 1, done: new Set(), pending: null, peek: false, policies: {} };
  const q = id => document.getElementById(id);
  const best = game => {
    const runs = catalog.runs.filter(r => r.policy && r.result && gameOf(r) === game);
    runs.sort((a, b) => exploitabilityOf(a) - exploitabilityOf(b));
    return runs[0] || null;
  };
  const pct = x => Math.round(x * 100) + '%';
  const busy = () => state.pending !== null;

  function solvedLine(run) {
    const p = el('p');
    p.append('Solved. A perfect opponent could win only ',
      el('span', exploitabilityOf(run).toFixed(4), 'tour-num'),
      ' chips a hand from this strategy. Zero would be unbeatable, and that number is called exploitability.');
    return p;
  }

  async function policyLines(run) {
    if (!state.policies[run.id]) state.policies[run.id] = await api('policy', { id: run.id });
    const pol = state.policies[run.id];
    const lines = [
      `Holding the jack, the worst card, it bets ${pct(pol['J:'].bet)} of the time. That is a bluff.`,
      `Holding the queen and facing a bet, it calls ${pct(pol['Q:bet'].call)} of the time. That is a bluff-catch.`,
      `Holding the king, it calls a bet ${pct(pol['K:bet'].call)} of the time and bets after a check ${pct(pol['K:check'].bet)} of the time.`,
    ];
    return lines.map(t => el('p', t, 'tour-line'));
  }

  let renderToken = 0;
  async function renderResult() {
    const box = q('tour-result'), token = ++renderToken, n = state.step;
    const kuhn = best('kuhn'), leduc = best('leduc');
    let nodes = [];
    if (n === 2) {
      if (state.pending === 'kuhn') nodes = [el('p', 'Solving…')];
      else if (kuhn) nodes = [solvedLine(kuhn)];
    } else if (n === 3 && kuhn) {
      try { nodes = await policyLines(kuhn); } catch (e) { nodes = [el('p', 'The strategy could not be loaded.')]; }
    } else if (n === 5) {
      if (state.pending === 'leduc') nodes = [el('p', 'Solving Leduc. This takes about ten seconds and the page waits.')];
      else if (leduc) nodes = [solvedLine(leduc)];
    }
    if (token !== renderToken) return;
    box.replaceChildren(...nodes);
    box.hidden = !nodes.length;
  }

  function setBtn(btn, label, onclick, disabled) {
    btn.hidden = !label;
    if (!label) return;
    btn.textContent = label;
    btn.onclick = onclick;
    btn.disabled = !!disabled;
  }

  function render() {
    const n = state.step, def = STEPS[n - 1];
    const kuhn = best('kuhn'), leduc = best('leduc');
    const locked = !!def.needsKuhn && !kuhn;
    if (kuhn) state.done.add(2);
    if (leduc) state.done.add(5);

    q('tour-steps').replaceChildren(...STEPS.map((s, i) => {
      const li = el('li');
      const b = el('button', undefined, 'tour-step');
      b.type = 'button';
      const mark = el('span', state.done.has(i + 1) ? '✓' : String(i + 1), 'tour-mark');
      mark.setAttribute('aria-hidden', 'true');
      b.append(mark, el('span', s.title));
      if (state.done.has(i + 1)) b.append(el('span', ' (done)', 'sr-only'));
      if (i + 1 === n) b.setAttribute('aria-current', 'step');
      b.classList.toggle('done', state.done.has(i + 1));
      b.onclick = () => go(i + 1);
      li.append(b);
      return li;
    }));
    q('tour-count').textContent = `Step ${n} of ${STEPS.length}`;
    q('tour-heading').textContent = def.title;
    q('tour-text').textContent = def.text;
    q('tour-lock').hidden = !locked;

    const off = locked || busy();
    const primary = q('tour-primary'), extra = q('tour-extra'), extra2 = q('tour-extra2');
    extra.hidden = extra2.hidden = true;
    if (n === 1) setBtn(primary, 'Start', () => { state.done.add(1); go(2); });
    if (n === 2) setBtn(primary, kuhn ? 'Solve it again' : 'Solve it', () => solve('kuhn'), busy());
    if (n === 3) setBtn(primary, 'See the full strategy table', peekTable, off);
    if (n === 4) setBtn(primary, 'Play a hand', playHand, off);
    if (n === 5) {
      setBtn(primary, 'Solve Leduc', () => solve('leduc'), busy());
      setBtn(extra, 'Open the Hand library', () => { location.hash = '#hands'; }, false);
      setBtn(extra2, 'Pick a game and play', () => { location.hash = '#rules'; }, false);
    }
    if (n === 6) {
      setBtn(primary, 'Open the Solver tab', () => { state.done.add(6); location.hash = '#solver-tab'; }, false);
      setBtn(extra2, 'Finish', finish, false);
    }
    q('tour-back').hidden = n === 1;
    q('tour-next').hidden = n === 1 || n === STEPS.length;
    q('tour-back').onclick = () => go(n - 1);
    q('tour-next').onclick = () => { state.done.add(n); go(n + 1); };
    renderResult();
  }

  function go(n) {
    state.step = Math.max(1, Math.min(STEPS.length, n));
    render();
    q('tour-heading').focus({ preventScroll: false });
  }

  function solve(game) {
    $('train-game').value = game;
    $('train-game').dispatchEvent(new Event('change'));
    $('algorithm').value = 'cfr+';
    $('iterations').value = game === 'kuhn' ? 1000 : 200;
    state.pending = game;
    render();
    $('train-form').requestSubmit();
  }

  function playHand() {
    state.done.add(4);
    pickVariant('kuhn');
    const run = best('kuhn'), picker = $('opponent');
    if (run && [...picker.options].some(o => o.value === 'policy:' + run.id)) picker.value = 'policy:' + run.id;
    location.hash = '#play';
    render();
  }

  // ---- showing and hiding the tutorial and the workbench ----
  function layout() {
    const tutorial = read() !== 'done';
    q('tour').hidden = !tutorial || state.peek;
    q('workbench').hidden = tutorial && !state.peek;
    q('tour-return').hidden = !state.peek;
    q('tour-again').hidden = state.peek;
    q('tour-skip').hidden = !tutorial;
  }
  function finish() {
    write('done');
    state.done.add(6);
    layout();
    q('tour-again-btn').focus();
  }
  async function peekTable() {
    const run = best('kuhn');
    if (!run) return;
    state.done.add(3);
    state.peek = true;
    layout();
    $('policy-select').value = run.id;
    q('explorer').scrollIntoView();
    await task(loadPolicy, 'Strategy loaded.');
    if (state.peek) q('explorer').scrollIntoView();
  }
  q('tour-return-btn').onclick = () => {
    state.peek = false;
    layout();
    render();
    q('tour').scrollIntoView();
    q('tour-heading').focus();
  };
  q('tour-skip').onclick = finish;
  q('tour-again-btn').onclick = () => {
    write(null);
    state.step = 1;
    state.peek = false;
    layout();
    render();
    q('tour-heading').focus();
  };

  window.tourRefresh = render;
  new MutationObserver(() => {
    if (state.pending && q('notice').textContent !== 'Working…') { state.pending = null; render(); }
  }).observe(q('notice'), { childList: true, characterData: true, subtree: true });

  // Site sweep: the Goals link in the header (#goals) points at a section that sits under the tutorial, so a first-time visitor who pressed it saw
  // the tutorial and no goals. Asking for Goals ends the tutorial the way Skip does; "Show the tutorial again" brings it back.
  const wantGoals = () => { if (location.hash === '#goals' && read() !== 'done') { write('done'); state.done.add(6); layout(); } };
  window.addEventListener('hashchange', wantGoals);
  wantGoals();

  layout();
  render();
})();
