'use strict';
const $ = id => document.getElementById(id);
const TABS = ['research', 'play', 'hands', 'design', 'solver-tab', 'library', 'rules', 'hud', 'feed', 'news'];    // 'hud' is a page with no link in the main row: the header chip and the Hands tab open it
let catalog = { runs: [], drafts: [], hands: [], hand_variants: [] };
let hand = null;                       // current play-tab hand
let nextSeat = 0;
let replay = { hands: [], id: '' };

// ---------- helpers ----------
const fmt = n => Number(n).toFixed(5);
const signed = n => (n > 0 ? '+' : n < 0 ? '−' : '') + Math.abs(n).toFixed(4);
const chips = n => `${Math.abs(n)} chip${Math.abs(n) === 1 ? '' : 's'}`;

function el(tag, text, cls) {
  const e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

function liveAllowed(path, data) {          // page started in the middle of a hand at a private table: the words of livetables.live_ok_attribute()
  const p = '/api/' + path;
  return document.documentElement.dataset.liveOk.split(' ').some(x => (x.endsWith('*') ? p.startsWith(x.slice(0, -1)) : x === p)) || (p === '/api/played/session' && Boolean(data) && data.flags === false);
}

async function api(path, data) {
  if (document.documentElement.dataset.liveOk && !liveAllowed(path, data)) throw Error(document.documentElement.dataset.liveOff);
  const options = data === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data) };
  let response;
  try {
    response = await fetch('/api/' + path, options);
  } catch (e) {
    throw Error('The local server is not responding. Is the Poker Hand Lab window still open?');
  }
  const out = await response.json();
  if (!response.ok) throw Error(out.error);
  return out;
}

function notice(text, isError) {
  $('notice').textContent = text;
  $('notice').className = isError ? 'error' : '';
}

async function task(work, done) {
  const buttons = [...document.querySelectorAll('button:not(:disabled)')];
  buttons.forEach(b => { b.disabled = true; });
  notice('Working…');
  try {
    await work();
    notice(done || 'Done.');
    return true;
  } catch (e) {
    notice(e.message, true);
    return false;
  } finally {
    buttons.forEach(b => { if (!b.dataset.keepDisabled) b.disabled = false; });
  }
}

// ---------- tabs (kept in the URL so reload and back/forward work) ----------
const hashTab = () => { const name = location.hash.slice(1).split('?')[0].split('/')[0]; return TABS.includes(name) ? name : 'research'; };    // #goals is the Goals section of the Learn tab
const TAB_TITLES = { research: 'Learn', play: 'Play', hands: 'Hands', design: 'Design', 'solver-tab': 'Solver', library: 'Experiments', rules: 'Rules', hud: 'My HUD', feed: 'Site feed', news: 'News' };
let shownTab = null;
function showTab() {
  const name = hashTab();
  const changed = shownTab !== null && shownTab !== name;       // a new tab opens at its top, not wherever the last one was scrolled to
  shownTab = name;
  document.title = `Poker Hand Lab · ${TAB_TITLES[name] || 'Learn'}`;
  document.querySelectorAll('.tab').forEach(e => { e.hidden = e.id !== name; });
  document.body.dataset.tab = name;
  if (changed) window.scrollTo(0, 0);
  if (name === 'solver-tab' && window.SolverNav) window.SolverNav.sync();
  window.prefs.set('tab.last', name);
  if (name === 'play' && typeof table !== 'undefined') table.resize();
  document.querySelectorAll('[data-tab]').forEach(a => {
    const active = a.dataset.tab === name;
    a.classList.toggle('active', active);
    if (active) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  // On phones the nav group scrolls inside the bar: keep the current link in view (without moving the page).
  const nav = document.querySelector('.topbar nav'), current = nav && nav.querySelector('.active');
  if (current && nav.scrollWidth > nav.clientWidth) nav.scrollLeft = current.offsetLeft - (nav.clientWidth - current.offsetWidth) / 2;
  syncPalette();
}
window.addEventListener('hashchange', showTab);
$('forget-prefs').onclick = () => {
  window.prefs.clear();
  try { localStorage.removeItem('phl-variant'); localStorage.removeItem('phl-advice'); } catch (e) { /* storage unavailable */ }
  loadStakes();
  if (window.RingPlay) window.RingPlay.load();
  syncStakes();
  notice('Selections cleared.');
};

// ---------- names ----------
const GAME_NAMES = { kuhn: 'Kuhn', leduc: 'Leduc' };
const gameOf = run => (run && run.config.game) || 'kuhn';
function runLabel(id) {
  const run = catalog.runs.find(r => r.id === id);
  if (!run || run.config.kind !== 'training') return id;
  return `${GAME_NAMES[gameOf(run)]} · ${run.config.algorithm.toUpperCase()} · ${run.config.iterations} iterations`;
}
function agentLabel(name) {
  if (name === 'random' || name === 'random-v1') return 'Random baseline';
  if (name === 'rule' || name === 'kuhn-rule-v1') return 'Rule-based baseline';
  if (name.startsWith('policy:')) return runLabel(name.slice(7));
  return name;
}
const policyRuns = () => catalog.runs.filter(r => r.policy);
const agentOptions = (game = 'kuhn') => [
  { value: 'random', label: 'Random baseline' },
  ...(game === 'kuhn' ? [{ value: 'rule', label: 'Rule-based baseline' }] : []),
  ...policyRuns().filter(r => gameOf(r) === game).map(r => ({ value: 'policy:' + r.id, label: 'Solved: ' + runLabel(r.id) })),
];
function exploitabilityOf(run) {
  const r = run.result || {};
  const x = r.exploitability !== undefined ? r.exploitability : r.exploitability_chips_per_hand;
  return typeof x === 'number' ? x : null;
}

// ---------- catalog ----------
async function refresh() {
  catalog = await api('catalog');
  $('run-count').textContent = catalog.runs.length;
  const best = Object.keys(GAME_NAMES).map(game => {
    const scores = catalog.runs.filter(r => gameOf(r) === game).map(exploitabilityOf).filter(x => x !== null);
    return scores.length ? `${GAME_NAMES[game]} ${fmt(Math.min(...scores))}` : null;
  }).filter(Boolean);
  $('best').textContent = best.length ? best.join(' · ') : '—';
  $('best').classList.toggle('compact', best.length > 1);

  document.querySelectorAll('.agents').forEach(select => {
    const previous = select.value || window.prefs.get('match.' + select.id, '');
    select.replaceChildren(...agentOptions().map(a => new Option(a.label, a.value)));
    const fallback = select.id === 'agent-a' ? 'random' : 'rule';
    select.value = [...select.options].some(o => o.value === previous) ? previous : fallback;
  });

  const picker = $('policy-select');
  const previous = picker.value;
  picker.replaceChildren(...policyRuns().map(r => new Option(runLabel(r.id), r.id)));
  picker.disabled = !policyRuns().length;
  if (!policyRuns().length) picker.append(new Option('No trained policy yet', ''));
  if ([...picker.options].some(o => o.value === previous)) picker.value = previous;

  renderRuns();
  renderPresets();
  renderVariants();
  for (const [id, key] of [['pr-opp', ''], ['dz-opp', 'design.opp']]) {
    fillProfiles($(id), true);
    if (key) { const saved = window.prefs.get(key, ''); if ([...$(id).options].some(o => o.value === saved)) $(id).value = saved; }
    $(id).dispatchEvent(new Event('change'));
  }
  if (window.initHands) window.initHands();
  if (window.initPlayed) window.initPlayed();
  if (window.tourRefresh) window.tourRefresh();
}

// Opponent style lists: one source, `catalog.profiles`. The on-tilt style needs memory across hands, so only the Play tab offers it.
function fillProfiles(select, mixed) {
  const keep = select.value;
  const items = (catalog.profiles || []).filter(p => !p.needs_table).map(p => [p.key, p.label]);
  if (mixed && items.length) items.push(['mixed', 'Mixed table']);
  if (!items.length) return;
  select.replaceChildren(...items.map(([value, label]) => new Option(label, value)));
  select.value = items.some(item => item[0] === keep) ? keep : 'balanced';
}
function profileAbout(key) {
  if (key === 'mixed') return 'Each bot seat gets its own style, drawn from the deal seed. Seat names show the style.';
  const found = (catalog.profiles || []).find(p => p.key === key);
  return found ? found.about + ' A hand-tuned rule bot, not an AI or a solver.' : '';
}
window.profileAbout = profileAbout;

// ---------- strategy explorer ----------
const SITUATIONS = [
  ['', 'Acting first'],
  ['check', 'Acting second, after a check'],
  ['bet', 'Acting second, facing a bet'],
  ['check,bet', 'Acting first, checked and now facing a bet'],
];
function renderKuhnPolicy(policy) {
  const table = el('table', undefined, 'strategy');
  const head = el('tr');
  head.append(el('th', 'Situation'), ...['J', 'Q', 'K'].map(c => el('th', 'Holding ' + c)));
  table.append(head);
  for (const [history, label] of SITUATIONS) {
    const row = el('tr');
    row.append(el('th', label));
    for (const card of ['J', 'Q', 'K']) {
      const cell = el('td');
      const entry = policy[`${card}:${history}`] || {};
      for (const [action, p] of Object.entries(entry)) {
        const line = el('div', undefined, 'prob');
        const bar = el('progress');
        bar.max = 1; bar.value = p;
        bar.setAttribute('aria-label', `${label}, holding ${card}: ${action}`);
        line.append(el('span', action), bar, el('span', (p * 100).toFixed(0) + '%'));
        cell.append(line);
      }
      row.append(cell);
    }
    table.append(row);
  }
  $('policy-table').replaceChildren(table);
}
const leducFilter = { card: 'K', stage: '' };
function probCell(row, label) {
  const cell = el('td');
  for (const [action, p] of Object.entries(row)) {
    const line = el('div', undefined, 'prob');
    const bar = el('progress');
    bar.max = 1; bar.value = p;
    bar.setAttribute('aria-label', `${label}: ${action}`);
    line.append(el('span', action), bar, el('span', (p * 100).toFixed(0) + '%'));
    cell.append(line);
  }
  return cell;
}
function renderLeducPolicy(policy) {
  const pills = (options, key) => {
    const group = el('div', undefined, 'pills');
    group.append(...options.map(([value, label]) => {
      const b = el('button', label, 'pill');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(leducFilter[key] === value));
      b.onclick = () => { leducFilter[key] = value; renderLeducPolicy(policy); };
      return b;
    }));
    return group;
  };
  const table = el('table', undefined, 'strategy');
  const head = el('tr');
  head.append(el('th', 'Betting so far'), el('th', `Holding ${leducFilter.card}`));
  table.append(head);
  const story = history => {
    if (!history) return 'First to act';
    const rounds = history.split(',/').map(part => part.replace(/^,/, '').split(',').filter(Boolean).join(' → '));
    return rounds.length === 1 ? rounds[0] : `Round 1: ${rounds[0]}  ·  Round 2: ${rounds[1] || 'first to act'}`;
  };
  const rows = Object.entries(policy).filter(([key]) => {
    const [card, board] = key.split(':');
    return card === leducFilter.card && board === leducFilter.stage;
  }).sort(([a], [b]) => a.length - b.length || a.localeCompare(b));
  for (const [key, row] of rows) {
    const tr = el('tr'), label = story(key.split(':')[2]);
    tr.append(el('th', label), probCell(row, label));
    table.append(tr);
  }
  $('policy-table').replaceChildren(
    pills([['J', 'Holding J'], ['Q', 'Holding Q'], ['K', 'Holding K']], 'card'),
    pills([['', 'Round 1'], ['J', 'Board J'], ['Q', 'Board Q'], ['K', 'Board K']], 'stage'),
    el('p', `${rows.length} decision points shown of ${Object.keys(policy).length}.`, 'fine'), table);
}
function renderPolicy(policy, game) {
  if (game === 'leduc') renderLeducPolicy(policy); else renderKuhnPolicy(policy);
}
async function loadPolicy() {
  const id = $('policy-select').value;
  if (id) renderPolicy(await api('policy', { id }), gameOf(catalog.runs.find(r => r.id === id)));
}
$('policy-select').onchange = () => task(loadPolicy, 'Strategy loaded.');

// ---------- training ----------
$('train-game').onchange = () => {
  const leduc = $('train-game').value === 'leduc';
  $('iterations').max = leduc ? 1000 : 10000;
  $('iterations').value = leduc ? 200 : 1000;
  $('train-hint').textContent = leduc ? 'Leduc has 288 decision points and runs about 20 iterations a second; 200 takes roughly 10 seconds and the page waits.' : 'Kuhn has 12 decision points and solves in about a second.';
};
$('train-form').onsubmit = e => {
  e.preventDefault();
  task(async () => {
    const game = $('train-game').value;
    const out = await api('train', { game, algorithm: $('algorithm').value, iterations: Number($('iterations').value) });
    const alreadySaved = catalog.runs.some(r => r.id === out.id && r.result);
    const box = $('training-result');
    box.replaceChildren(
      el('strong', fmt(out.result.exploitability)),
      el('p', 'Exploitability: chips per hand a perfect opponent could win from this policy.'),
      el('p', `Value for the first player: ${fmt(out.result.value)} (theory: ${game === 'kuhn' ? '−0.05556' : 'about −0.0856'}). ${out.result.information_sets} decision points.`));
    if (alreadySaved) box.append(el('p', 'This exact run was already saved, so the stored result is shown.'));
    if (out.result.curve.length) {
      const table = el('table');
      const head = el('tr');
      head.append(el('th', 'After iteration'), el('th', 'Exploitability'));
      table.append(head);
      for (const point of out.result.curve) {
        const row = el('tr');
        row.append(el('td', String(point.iteration)), el('td', fmt(point.exploitability)));
        table.append(row);
      }
      box.append(table);
    }
    await refresh();
    $('policy-select').value = out.id;
    renderPolicy(out.policy, game);
  }, 'Training finished and saved.');
};

// ---------- remembered workbench settings ----------
(function () {
  const remember = (id, key) => {
    const save = () => window.prefs.set(key, $(id).value);
    $(id).addEventListener('input', save);
    $(id).addEventListener('change', save);
  };
  const game = window.prefs.get('solve.game', '');
  if (['kuhn', 'leduc'].includes(game)) { $('train-game').value = game; $('train-game').onchange(); }
  const algorithm = window.prefs.get('solve.algorithm', '');
  if ([...$('algorithm').options].some(o => o.value === algorithm)) $('algorithm').value = algorithm;
  const iterations = Number(window.prefs.get('solve.iterations', 0));
  if (Number.isInteger(iterations) && iterations >= 1 && iterations <= Number($('iterations').max)) $('iterations').value = iterations;
  for (const id of ['hands', 'seed']) {
    const value = Number(window.prefs.get('match.' + id, NaN));
    if (Number.isInteger(value) && value >= Number($(id).min) && value <= Number($(id).max)) $(id).value = value;
    remember(id, 'match.' + id);
  }
  remember('train-game', 'solve.game');
  remember('algorithm', 'solve.algorithm');
  remember('iterations', 'solve.iterations');
  remember('agent-a', 'match.agent-a');
  remember('agent-b', 'match.agent-b');
})();

// ---------- matches ----------
function showMatch(out, names) {
  const box = $('match-result');
  box.replaceChildren();
  const r = out.result;
  if (r.standings) {
    const table = el('table');
    const head = el('tr');
    head.append(el('th', '#'), el('th', 'Agent'), el('th', 'Average chips per hand'));
    table.append(head);
    r.standings.forEach((s, i) => {
      const row = el('tr');
      row.append(el('td', String(i + 1)), el('td', agentLabel(s.agent)), el('td', signed(s.mean_chips_per_hand)));
      table.append(row);
    });
    box.append(table, el('p', 'Each pair plays a full duplicate match; the figure is the average across opponents.'));
    return;
  }
  const s = r.a_chips_per_hand;
  const [a, b] = names.map(agentLabel);
  const verdict = s.ci95_low > 0 ? `${a} (A) is ahead.`
    : s.ci95_high < 0 ? `${b} (B) is ahead.`
    : 'No measurable difference at this sample size.';
  box.append(
    el('strong', signed(s.mean) + ' chips per hand for A'),
    el('p', verdict, 'verdict'),
    el('p', `95% interval ${signed(s.ci95_low)} to ${signed(s.ci95_high)} · ${s.n} seat-swapped pairs · A won ${(r.a_hand_win_rate * 100).toFixed(1)}% of hands`),
    el('p', `A: ${a} · B: ${b}`));
}
function matchInputs() {
  return { hands: Number($('hands').value), seed: Number($('seed').value) };
}
$('match-form').onsubmit = e => {
  e.preventDefault();
  const agents = [$('agent-a').value, $('agent-b').value];
  task(async () => {
    showMatch(await api('match', { agents, ...matchInputs() }), agents);
    await refresh();
  }, 'Match finished and saved with its hand history.');
};
$('tournament').onclick = () => {
  if (!$('match-form').reportValidity()) return;
  const agents = agentOptions().map(a => a.value);
  if (agents.length > 6) { notice(`Round robin supports up to 6 agents; ${agents.length} are available. Run individual matches instead.`, true); return; }
  task(async () => {
    showMatch(await api('tournament', { agents, ...matchInputs() }));
    await refresh();
  }, 'Round robin finished and saved.');
};

// ---------- play ----------
const table = new PokerTable($('table'));
window.PlayTable = table;            // the heads-up table, for "Show all cards" after a hand
const TONE = PokerTable.COLORS;
const score = { hands: 0, won: 0, net: 0, bb: 0 };
let playBusy = false;
let variantKey = 'plo';
try { variantKey = localStorage.getItem('phl-variant') || variantKey; } catch (e) { /* storage unavailable */ }
const SUITS = { s: '♠', h: '♥', d: '♦', c: '♣' };
const cardText = face => (face[0] === 'T' ? '10' : face[0]) + (SUITS[face[1]] || '');
const variantInfo = () => (catalog.variants || []).find(v => v.key === variantKey) || (catalog.variants || [])[0];

// ----- solver and trainer panel -----
// Kuhn and Leduc show the solved strategy; the other games show clearly labelled estimates.
const solverState = { variant: '', view: null, pending: false, seen: 0, last: null,
  totals: { loss: 0, decisions: 0, best: 0 }, advice: true };
try { solverState.advice = localStorage.getItem('phl-advice') !== '0'; } catch (e) { /* storage unavailable */ }
// Read by the problem report (report.js): what the Play tab shows right now, without the session token.
let latestView = null;                 // the newest view from the server, even while its animation is still running
window.phlPlayDebug = () => {
  const shown = latestView || hand;
  const { token, ...view } = shown || {};
  return { view: shown ? view : null, solver: solverState.view ? solverState.view.solver || null : null,
    score: { ...score }, variant: variantKey, opponent: $('opponent').value, stakes: readStakes() };
};
window.phlPlayToken = () => ((latestView || hand) || {}).token || null;
const pct = f => `${Math.round(f * 100)}%`;
const money = v => { const r = Math.abs(v).toFixed(2); return (v > 0 && r !== '0.00' ? '+' : v < 0 && r !== '0.00' ? '−' : '') + r; };
const cap = text => text.charAt(0).toUpperCase() + text.slice(1);
const plural = n => `${n} chip${n === 1 ? '' : 's'}`;
function resetSolverSession() {
  Object.assign(solverState, { view: null, pending: false, seen: 0, last: null, totals: { loss: 0, decisions: 0, best: 0 } });
}
function noteSolver(view) {
  if (window.pushfoldNote) window.pushfoldNote(view);
  if (window.chartsNote) window.chartsNote(view);
  const solver = view.solver;
  solverState.variant = view.variant;
  solverState.view = view;
  solverState.pending = false;
  if (!solver || solver.kind !== 'solved') { renderSolver(); return; }
  for (const line of solver.review.slice(solverState.seen)) {
    solverState.totals.loss += line.loss;
    solverState.totals.decisions += 1;
    solverState.totals.best += line.verdict === 'best' ? 1 : 0;
    solverState.last = line;
  }
  solverState.seen = solver.review.length;
  renderSolver();
}
function verdictText(line) {
  if (line.verdict === 'best') return 'Best play';
  if (line.verdict === 'mixed') return `Fine: the solver also does this ${pct(line.frequency)} of the time`;
  return `Costs ${plural(Number(line.loss.toFixed(2)))}: the solver prefers ${line.best}`;
}
function actionRows(report, caption) {
  const box = el('div', undefined, 'solver-rows');
  box.append(el('p', caption, 'solver-caption'));
  for (const a of report.actions) {
    const row = el('div', undefined, 'solver-row');
    const bar = el('span', undefined, 'solver-bar'), fill = el('span');
    fill.style.setProperty('--w', pct(a.frequency));
    bar.append(fill);
    row.append(el('span', cap(a.action), 'solver-name'), bar, el('span', pct(a.frequency), 'solver-pct'),
      el('span', money(a.value), 'solver-val'));
    if (a.action === report.best) row.append(el('strong', 'Best', 'solver-best'));
    box.append(row);
  }
  box.append(el('p', 'Frequency of each action in the solved strategy, and its value in chips.', 'solver-fine'));
  if (report.unreachable) box.append(el('p', 'The solver never reaches this spot, so these values assume any opponent card.', 'solver-fine'));
  return box;
}
function renderSolver() {
  const panel = $('solver'), info = variantInfo();
  if (!panel || !info) return;
  const view = solverState.variant === variantKey ? solverState.view : null;
  const solver = view && view.solver;
  const kind = solver ? solver.kind : info.research ? 'idle-solved' : 'estimate';
  const parts = [];
  const heading = kind === 'estimate' ? 'Estimates only: this game is not solved'
    : kind === 'solved' ? solver.label : kind === 'unsolved-yet' ? 'No solver yet' : 'Solver';
  parts.push(el('h3', 'Solver', 'solver-title'), el('p', heading, 'solver-ref'));
  if (kind !== 'unsolved-yet') {
    const toggle = el('button', undefined, 'solver-switch');
    toggle.id = 'advice-toggle';
    toggle.type = 'button';
    toggle.setAttribute('role', 'switch');
    toggle.setAttribute('aria-pressed', String(solverState.advice));
    toggle.append(el('span', undefined, 'solver-knob'), el('span', 'Show advice before I act'));
    toggle.onclick = () => {
      solverState.advice = !solverState.advice;
      try { localStorage.setItem('phl-advice', solverState.advice ? '1' : '0'); } catch (e) { /* ignore */ }
      renderSolver();
    };
    parts.push(toggle);
    if (window.ReadQuiz) parts.push(window.ReadQuiz.setting());      // "Quiz me between hands", beside the advice switch (readquiz.js)
  }
  const current = el('div', undefined, 'solver-current');
  current.id = 'solver-current';
  const show = solverState.advice && solverState.pending;
  if (kind === 'solved' && solver.current) {
    if (show) current.append(actionRows(solver.current, 'Your decision now'));
  } else if (kind === 'estimate' && solver && solver.current) {
    if (show) {
      const c = solver.current;
      const odds = el('div', undefined, 'solver-est');
      odds.append(el('strong', 'Pot odds'), el('span', c.pot_odds === null ? 'Nothing to call.'
        : `You need ${pct(c.pot_odds)} to call ${c.to_call} into ${c.pot}.`));
      const equity = el('div', undefined, 'solver-est');
      if (c.equity === null || c.equity === undefined) equity.append(el('strong', 'Equity'), el('span', c.equity_note || 'Not shown for this decision.'));
      else equity.append(el('strong', c.opponents > 1 ? `Equity vs ${c.opponents} random hands` : 'Equity vs a random hand'), el('span', `${pct(c.equity)} (estimate)`));
      current.append(odds, equity);
      if (window.Beats && view.hole && view.hole.length && !view.terminal) {      // the count of hands ahead of yours: your cards and the board only (beats.js)
        const beats = window.Beats.block({ game: variantKey, hole: view.hole, board: view.board || [], who: 'you', compact: true, prefix: 'play-beats' });
        if (beats) current.append(beats);
      }
      if (c.draw && window.DrawUI) {             // draw games: the hand named and, on a draw turn, the options (drawui.js)
        const box = el('div', undefined, 'hm-draw hm-play');
        box.append(el('h4', 'Draw maths', 'hm-draw-title'), window.DrawUI.handBlock(c.draw, 'Your hand:', c.draw.explain));
        if (c.draw.kind === 'draw') window.DrawUI.fillOptions(box, c.draw, () => box.isConnected, true);
        else window.DrawUI.fillShowdown(box, c.draw, () => box.isConnected);
        current.append(box);
      }
    }
  } else if (kind === 'unsolved-yet') {
    current.append(el('p', solver.message, 'solver-fine'));
  } else if (kind === 'estimate') {
    current.append(el('p', 'Deal a hand to see pot odds and your equity against a random hand. Both are estimates, not solver output.', 'solver-fine'));
  } else if (!view) {
    current.append(el('p', 'Deal a hand to see what the solved strategy does at each decision.', 'solver-fine'));
  }
  if (show && kind === 'estimate' && !(solver && solver.ring) && window.pushfoldAdvice) {      // the shove-or-fold chart line (nlhe, short stacks, preflop only)
    const line = window.pushfoldAdvice(view, renderSolver);
    if (line) current.append(line);
  }
  if (show && kind === 'estimate' && !(solver && solver.ring) && window.chartsAdvice) {          // the user's own preflop chart (only when a set is marked for use and the spot matches)
    const line = window.chartsAdvice(view, renderSolver);
    if (line) current.append(line);
  }
  current.hidden = !current.childNodes.length;
  parts.push(current);
  if (kind === 'solved') {
    const last = solverState.last;
    const verdict = el('div', undefined, 'solver-verdict');
    verdict.id = 'solver-verdict';
    if (last) {
      verdict.append(el('p', verdictText(last), `solver-line ${last.verdict}`));
      if (!solverState.advice) verdict.append(actionRows(last, `Your decision (${last.street.toLowerCase()})`));
    }
    verdict.hidden = !last || Boolean(view.terminal && solver.review.length);   // the review below repeats it
    parts.push(verdict);
    if (view.terminal && solver.review.length) {
      const review = el('div', undefined, 'solver-review');
      review.id = 'solver-review';
      review.append(el('p', 'Hand review', 'solver-caption'));
      for (const line of solver.review) {
        const item = el('div', undefined, 'solver-item');
        item.append(el('strong', `${line.street}: you chose ${line.chosen}`),
          el('span', 'Solver: ' + line.actions.map(a => `${a.action} ${pct(a.frequency)}`).join(', ')),
          el('span', 'Value: ' + line.actions.map(a => `${a.action} ${money(a.value)}`).join(', ')),
          el('span', verdictText(line), `solver-line ${line.verdict}`));
        review.append(item);
      }
      review.append(el('p', `Chips given up this hand: ${solver.hand_loss.toFixed(2)}`, 'solver-total'));
      parts.push(review);
    }
    const t = solverState.totals;
    const totals = el('p', `Session: ${t.loss.toFixed(2)} chips given up · ${t.best} of ${t.decisions} decisions matched the best action`, 'solver-totals');
    totals.id = 'solver-totals';
    parts.push(totals);
  }
  panel.replaceChildren(...parts);
  panel.classList.toggle('wide', Boolean(panel.querySelector('.hm-play')));     // the draw tables need more room
}
function setSolverOpen(open) {
  $('solver').classList.toggle('open', open);
  $('solver-pill').setAttribute('aria-expanded', String(open));
}
$('solver-pill').onclick = () => setSolverOpen(!$('solver').classList.contains('open'));
document.addEventListener('keydown', e => { if (e.key === 'Escape') setSolverOpen(false); });
document.addEventListener('click', e => {
  if (!e.target.closest('#solver') && !e.target.closest('#solver-pill')) setSolverOpen(false);
});

function playButton(label, hint, key, cls, onclick) {
  const button = el('button', undefined, cls);
  button.type = 'button';
  button.append(el('span', label), el('small', hint), el('kbd', key));
  button.dataset.key = key.toLowerCase();
  button.onclick = onclick;
  return button;
}
function status(text, isError) {
  $('hand-history').textContent = text;
  $('hand-history').classList.toggle('error', Boolean(isError));
}
function setRead(lines) {
  $('payoff').replaceChildren(...lines.map(line => el('span', line)));
}
async function playStep(work) {
  if (playBusy) return;
  playBusy = true;
  $('actions').querySelectorAll('button, input').forEach(b => { b.disabled = true; });
  try {
    await work();
  } catch (e) {
    status(e.message, true);
    showDealButton('Deal a new hand');
  } finally {
    playBusy = false;
  }
}
function showDealButton(label) {
  const info = variantInfo();
  const button = playButton(label, info ? info.name : '', 'Enter', 'primary big', dealHand);
  button.id = 'deal';
  button.disabled = !info;
  $('actions').replaceChildren(button);
}
function sendAction(action) {
  return playStep(async () => {
    status('');
    table.setPicking(false, []);
    const view = await api('play/action', { token: hand.token, action });
    latestView = view;
    await animate(view);
  });
}

// ----- variant picker -----
// The page field takes the palette of what is on screen: the selected game on Play, the open hand's
// game (or the practice game) on Hands, the default everywhere else.
function paletteKey() {
  const tab = hashTab();
  if (tab === 'play') return variantKey;
  if (tab === 'design') return 'concept';
  if (tab === 'hands' && !$('hand-viewer').hidden) return $('ring').dataset.game || 'default';
  return 'default';
}
function syncPalette() {
  if (window.setFlowPalette) window.setFlowPalette(paletteKey());
}
new MutationObserver(syncPalette).observe($('ring'), { attributes: true, attributeFilter: ['data-game'] });
new MutationObserver(syncPalette).observe($('hand-viewer'), { attributes: true, attributeFilter: ['hidden'] });
function applyGameTheme() {
  table.setTheme(gameTheme(variantKey));
  syncPalette();
}
applyGameTheme();
function pickVariant(key) {
  const v = (catalog.variants || []).find(x => x.key === key);
  if (v && window.Rotation && Rotation.on()) { Rotation.set(false); if (key === variantKey) return; }     // choosing a single game leaves the mix
  if (v && window.Tourney && Tourney.on()) { Tourney.set(false); if (key === variantKey) return; }          // choosing a single game leaves the tournament lobby
  if (v && window.Ofc && Ofc.on()) { Ofc.set(false); if (key === variantKey) return; }                      // and so does the open-face board (ofc.js)
  if (!v || key === variantKey) return;
  variantKey = key;
  try { localStorage.setItem('phl-variant', variantKey); } catch (e) { /* ignore */ }
  Object.assign(score, { hands: 0, won: 0, net: 0, bb: 0 });
  if (window.PlayedUI) PlayedUI.forget();       // a different game is a different session
  newTable();
  resetSolverSession();
  renderScore();
  renderVariants();
  if (hand && !hand.terminal) status(`${v.name} starts with the next deal. Finish this hand first.`);
  else showDealButton('Deal a hand');
}
// The Games and rules page: open the Play tab on a game, optionally at a full table (six players if the game seats them,
// otherwise the largest table it can).
window.openGame = function openGame(key, full) {
  location.hash = '#play';
  if (key === 'ofc' && window.Ofc) { Ofc.set(true); return; }      // Open-Face is not a betting game: it has its own board (ofc.js)
  pickVariant(key);
  if (!window.RingPlay) return;
  window.RingPlay.sync();
  if (full) {
    const sizes = [6, 5, 4, 3, 7, 8, 9].filter(n => window.RingPlay.supports(n));
    if (sizes.length) window.RingPlay.pick(sizes[0]);
  }
};
// ----- stakes and table id -----
const STAKES = { small_blind: 1, big_blind: 2, stack_bb: 100 };
const STAKE_IDS = { ante: 'stake-ante', small_blind: 'stake-sb', big_blind: 'stake-bb', stack_bb: 'stake-stack' };
const STAKE_LIMITS = { ante: [0, 1000, 'Ante'], small_blind: [1, 1000, 'Small blind'], big_blind: [1, 1000, 'Big blind'], stack_bb: [10, 500, 'Starting stack'] };
// Stud and draw games have their own stakes: stud is ante, bring-in and small bet (the big bet is twice the small one); draw is blinds and an ante.
const family = () => (variantInfo() || {}).family || 'board';
const shortDeck = () => Boolean((variantInfo() || {}).short);            // Short Deck: an ante and one blind (the button's), no small blind
const plainBoard = () => family() === 'board' && !shortDeck();
const stakeKeys = () => (shortDeck() ? ['ante', 'big_blind', 'stack_bb'] : family() === 'board' ? ['small_blind', 'big_blind', 'stack_bb'] : ['ante', 'small_blind', 'big_blind', 'stack_bb']);
const STAKE_WORDS = {
  board: { small_blind: 'Small blind', big_blind: 'Big blind', stack_bb: 'Starting stack (big blinds)' },
  draw: { ante: 'Ante', small_blind: 'Small blind', big_blind: 'Big blind', stack_bb: 'Starting stack (big blinds)' },
  stud: { ante: 'Ante', small_blind: 'Bring-in', big_blind: 'Small bet (the big bet is double)', stack_bb: 'Starting stack (small bets)' },
  short: { ante: 'Ante', small_blind: 'Button blind', big_blind: 'Button blind', stack_bb: 'Starting stack (button blinds)' },
};
const wordsKey = () => (shortDeck() ? 'short' : family());
let tableId = '';
function newTable() {      // a new table forgets the opponent's mood: used when the game or the opponent changes
  const bytes = new Uint8Array(12);
  crypto.getRandomValues(bytes);
  tableId = [...bytes].map(b => b.toString(36).padStart(2, '0')).join('');
  if (window.RingPlay) window.RingPlay.invalidate();    // a full table starts again too (ringplay.js)
  if (window.PlayedUI) PlayedUI.abandon();               // a hand left unfinished is listed as unfinished
}
newTable();
// The first problem with the stakes fields as a sentence, or '' when they can be dealt.
function stakesProblem() {
  const value = key => $(STAKE_IDS[key]).value.trim() === '' ? NaN : Number($(STAKE_IDS[key]).value);
  const words = STAKE_WORDS[wordsKey()];
  for (const key of stakeKeys()) {
    const [low, high] = STAKE_LIMITS[key];
    if (!Number.isInteger(value(key)) || value(key) < low || value(key) > high) return `${words[key].replace(/ \(.*/, '')} must be a whole number from ${low} to ${high}.`;
  }
  if (family() === 'stud' && value('small_blind') >= value('big_blind')) return 'The bring-in must be smaller than the small bet.';
  if (family() !== 'stud' && !shortDeck() && value('small_blind') > value('big_blind')) return 'The small blind cannot be bigger than the big blind.';
  return '';
}
function readStakes() {
  const out = { small_blind: Number($('stake-sb').value), big_blind: Number($('stake-bb').value), stack_bb: Number($('stake-stack').value) };
  if (family() !== 'board' || shortDeck()) out.ante = Number($('stake-ante').value);
  if (shortDeck()) out.small_blind = out.big_blind;                       // one blind: the server reads it as the button blind
  return out;
}
// Each non-board game remembers its own stakes; the others share one set.
const stakePref = () => (plainBoard() ? 'play.stakes' : `play.stakes.${variantKey}`);
function ownStakes() {
  const info = variantInfo(), [ante, small, big] = (info && info.stakes && info.stakes.length === 3) ? info.stakes : [0, 1, 2];
  return { ante, small_blind: small, big_blind: big, stack_bb: 100 };
}
function loadStakes() {
  const saved = window.prefs.get(stakePref(), null);
  const keys = stakeKeys();
  const ok = saved && keys.every(k => Number.isInteger(saved[k]) && saved[k] >= STAKE_LIMITS[k][0] && saved[k] <= STAKE_LIMITS[k][1])
    && (family() === 'stud' ? saved.small_blind < saved.big_blind : saved.small_blind <= saved.big_blind);
  const use = ok ? saved : plainBoard() ? { ante: 0, ...STAKES } : ownStakes();
  for (const key of Object.keys(STAKE_IDS)) $(STAKE_IDS[key]).value = use[key] === undefined ? 0 : use[key];
}
function stakesLine() {
  if (stakesProblem()) return '';
  const s = readStakes();
  if (family() === 'stud') return `Ante ${s.ante} · bring-in ${s.small_blind} · bets ${s.big_blind}/${s.big_blind * 2} · ${s.stack_bb} bets deep`;
  if (shortDeck()) return `Ante ${s.ante} · button blind ${s.big_blind} · ${s.stack_bb} button blinds deep`;
  if (family() === 'draw') return `Blinds ${s.small_blind}/${s.big_blind}${s.ante ? ` · ante ${s.ante}` : ''} · ${s.stack_bb} bb deep`;
  return `Blinds ${s.small_blind}/${s.big_blind} · ${s.stack_bb} bb deep`;
}
function syncStakes() {
  const info = variantInfo(), research = Boolean(info && info.research);
  for (const id of Object.values(STAKE_IDS)) $(id).disabled = research;
  $('stake-ante-label').hidden = plainBoard();
  $('stake-sb').parentElement.hidden = shortDeck();                      // Short Deck has no small blind to ask for
  const words = STAKE_WORDS[wordsKey()];
  $('stake-ante-text').textContent = words.ante || 'Ante';
  $('stake-sb-text').textContent = words.small_blind;
  $('stake-bb-text').textContent = words.big_blind;
  $('stake-stack-text').textContent = words.stack_bb;
  document.querySelectorAll('#stack-chips button').forEach(b => {
    b.disabled = research;
    b.setAttribute('aria-pressed', String(!research && Number($('stake-stack').value) === Number(b.dataset.bb)));
  });
  $('stakes-note').textContent = research ? 'Kuhn and Leduc have fixed antes and bets, so blinds and stack depth do not apply.'
    : stakesProblem() || `Each player starts every hand with ${(Number($('stake-stack').value) || 0) * (Number($('stake-bb').value) || 0)} chips.${family() === 'stud' ? ' Fixed limit: bets are the small bet on 3rd and 4th street and double after that; a bet and three raises at most per round.' : family() === 'draw' ? ' Fixed limit with three draws: bets are one big blind in the first two betting rounds and double in the last two.' : ''}`;
  $('stakes-note').classList.toggle('error', !research && Boolean(stakesProblem()));
  const profile = info && !info.research ? (catalog.profiles || []).find(p => p.key === $('opponent').value) : null;
  $('opponent-about').textContent = profile ? profileAbout(profile.key) : '';
  if (info) {
    const ring = !research && window.RingPlay && window.RingPlay.active();
    const base = `${ring ? '' : info.summary + ' '}${info.research ? `Ante 1 each, ${info.stacks[0]} chips each. You can play this one against a policy you solved on the Learn tab.` : ring ? window.RingPlay.summary() : `Heads-up, ${info.structure}, new stacks every hand.`}`;
    const lead = research ? '' : [stakesLine(), ring ? window.RingPlay.versus() : profile ? `vs ${profile.label}` : ''].filter(Boolean).join(' · ');
    $('variant-summary').textContent = lead ? `${lead}. ${base}` : base;
    $('variant-summary').title = $('variant-summary').textContent;   // the line is cut short on small windows
    table.oppLabel = profile ? profile.label : 'Opponent';
  }
  if (window.Rotation) Rotation.syncStakes();     // a mixed table words its own summary and stakes note (rotation.js)
  if (window.Ofc) Ofc.syncSummary();              // the open-face board words its own summary (ofc.js)
}
for (const id of Object.values(STAKE_IDS)) {
  $(id).addEventListener('input', () => {
    if (!stakesProblem()) window.prefs.set(stakePref(), readStakes());
    syncStakes();
  });
}
document.querySelectorAll('#stack-chips button').forEach(b => {
  b.onclick = () => { $('stake-stack').value = b.dataset.bb; $('stake-stack').dispatchEvent(new Event('input')); };
});
// The rules pill at the bottom of Play names the game being dealt: in a mixed game that is the rotation's current game, not the picker's.
function rulesGame() {
  const view = window.Rotation && Rotation.on() && Rotation.state.view;
  const game = view && view.rotation && view.rotation.current && view.rotation.current.game;
  return game && window.GAME_RULES && Object.prototype.hasOwnProperty.call(window.GAME_RULES, game) ? game : variantKey;
}
function syncPlayRules() {
  const host = $('play-rules');
  if (!host || !window.rulesBox) return;
  const key = rulesGame(), shown = host.querySelector('details');
  if (shown && shown.dataset.key === key) return;
  const rules = window.rulesBox(key);
  if (rules) { rules.classList.add('rules-up'); if (shown && shown.open) rules.open = true; }
  host.replaceChildren(...(rules ? [rules] : []));
}
window.syncPlayRules = syncPlayRules;

// The game picker is one row that scrolls sideways on a phone: put the chosen pill in the middle of it. An instant jump, so there is
// no smooth scroll to fight and nothing to turn off for people who ask for less motion.
function revealPicked() {
  const row = $('variant-picker');
  if (!row) return;
  const place = () => {
    const pill = row.querySelector('.pill[aria-pressed="true"]:not(.pine-bet)');      // the toggle's own pressed pill is not the chosen game
    if (!pill || row.scrollWidth <= row.clientWidth + 1) return;
    const r = row.getBoundingClientRect();
    let p = pill.getBoundingClientRect();
    const bet = pill.closest('.pickgroup') && pill.closest('.pickgroup').querySelector('.pine-betting');      // a Pineapple pill brings its NL / PL / Limit toggle into view with it
    if (bet) { const t = bet.getBoundingClientRect(); p = { left: Math.min(p.left, t.left), width: Math.max(p.left + p.width, t.left + t.width) - Math.min(p.left, t.left) }; }
    row.scrollLeft += (p.left + p.width / 2) - (r.left + r.width / 2);
  };
  place();
  requestAnimationFrame(place);                   // and once more after the page has laid the row out
  if (!revealPicked.watching && window.ResizeObserver) {    // the Play tab may be hidden when this runs: place it again when the row first has a width
    revealPicked.watching = true;
    let was = row.clientWidth;
    new ResizeObserver(() => { const now = row.clientWidth; if (!was && now) place(); was = now; }).observe(row);
  }
}

// Pineapple: three games (Pineapple, Crazy, Lazy) in three betting structures. The picker shows three pills and a No-limit / Pot-limit / Limit
// toggle; the toggle picks which of the nine keys a pill plays, and is remembered. Every key stays reachable (the pill's data-game is the key).
const PINE_ROWS = [['pine', 'ppine', 'fpine'], ['cpine', 'pcpine', 'fcpine'], ['lpine', 'plpine', 'flpine']];       // [no-limit, pot-limit, limit]
const PINE_NAMES = ['Pineapple', 'Crazy Pineapple', 'Lazy Pineapple'], PINE_BETTING = [['NL', 'No-limit'], ['PL', 'Pot-limit'], ['Limit', 'Fixed-limit']];
function pineBetting() {
  const at = PINE_ROWS.map(r => r.indexOf(variantKey)).find(i => i >= 0);                 // the chosen game says which toggle is on
  if (at !== undefined) return at;
  const saved = Number(window.prefs.get('play.pineapple.betting', 0));
  return saved >= 0 && saved <= 2 ? saved : 0;
}
function pineappleGroup(box, list) {
  if (!PINE_ROWS.flat().every(k => list.some(v => v.key === k))) return false;           // a catalog without all nine keeps one pill each
  const betting = pineBetting();
  const name = key => (list.find(v => v.key === key) || {}).name || key;
  box.append(el('span', 'Pineapple', 'pickgroup-label'), ...PINE_ROWS.map((row, i) => {
    const key = row[betting], b = el('button', PINE_NAMES[i], 'pill');
    b.type = 'button';
    b.title = name(key);
    b.dataset.game = key;
    b.setAttribute('aria-pressed', String(row.includes(variantKey)));
    b.onclick = () => pickVariant(key);
    return b;
  }));
  const toggle = el('span', undefined, 'pine-betting');
  toggle.setAttribute('role', 'group');
  toggle.setAttribute('aria-label', 'Pineapple betting');
  PINE_BETTING.forEach(([text, full], i) => {
    const b = el('button', text, 'pill pine-bet');
    b.type = 'button';
    b.title = full + ' Pineapple';
    b.dataset.betting = String(i);
    b.setAttribute('aria-pressed', String(i === betting));
    b.onclick = () => {
      window.prefs.set('play.pineapple.betting', i);
      const at = PINE_ROWS.findIndex(r => r.includes(variantKey));
      if (at >= 0) pickVariant(PINE_ROWS[at][i]);                    // a Pineapple game is chosen: switch it to this betting
      else renderVariants();                                         // none is: just change what the three pills play
    };
    toggle.append(b);
  });
  box.append(toggle);
  return true;
}

function renderVariants() {
  const list = catalog.variants || [];
  if (!list.length) {
    $('variant-picker').replaceChildren();
    $('variant-summary').textContent = 'PokerKit is not installed, so the table is unavailable. Close the server window, run "pip install pokerkit", and start it again.';
    showDealButton('Deal a hand');
    return;
  }
  if (!list.some(v => v.key === variantKey)) variantKey = list[0].key;
  applyGameTheme();
  // The picker is grouped: Hold'em and Omaha, Pineapple, Stud, Draw, then the research games.
  const GROUPS = ["Hold'em and Omaha", 'Pineapple', 'Stud', 'Draw', 'Research'];
  const ORDER = ['pine', 'cpine', 'lpine', 'fpine', 'fcpine', 'flpine', 'ppine', 'pcpine', 'plpine', 'stud', 'stud8', 'razz', 'dramaha', 'badugi', 'badacey', 'badeucy', 'td27'];
  const SHORT = { sd: 'Short Deck', cour8: 'Courchevel Hi-Lo', lpine: 'Lazy Pineapple', fpine: 'Limit Pineapple', fcpine: 'Limit Crazy', flpine: 'Limit Lazy', ppine: 'PL Pineapple', pcpine: 'PL Crazy', plpine: 'PL Lazy', stud: 'Seven-Card Stud', stud8: 'Stud Hi-Lo', lhe: 'Limit Hold\'em', lo8: 'Limit Omaha Hi-Lo', td27: '2-7 Triple Draw' };
  const rank = v => (ORDER.includes(v.key) ? ORDER.indexOf(v.key) : -1);
  const groups = [...new Set([...GROUPS, ...list.map(v => v.group || GROUPS[0])])];
  $('variant-picker').replaceChildren(...groups.map(name => {
    const members = list.filter(v => (v.group || GROUPS[0]) === name).sort((a, b) => rank(a) - rank(b));
    if (!members.length) return null;
    const box = el('div', undefined, 'pickgroup');
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', name);
    if (name === 'Pineapple' && pineappleGroup(box, list)) return box;           // three pills and a betting toggle in place of nine pills
    box.append(el('span', name, 'pickgroup-label'), ...members.map(v => {
      const b = el('button', SHORT[v.key] || v.name, 'pill');
      b.type = 'button';
      b.title = v.name;
      b.dataset.game = v.key;
      b.setAttribute('aria-pressed', String(v.key === variantKey));
      b.onclick = () => pickVariant(v.key);
      return b;
    }));
    return box;
  }).filter(Boolean));
  if (window.Rotation) Rotation.decorate();       // the "Mixed games" choice beside the games (rotation.js)
  if (window.Tourney) Tourney.decorate();         // the "Tournaments" choice beside it (tourney.js)
  if (window.Ofc) Ofc.decorate();                 // and "Open-Face" (ofc.js)
  revealPicked();                                 // a phone's picker scrolls sideways: the chosen game is brought into view (no animation)
  const info = variantInfo();
  // The selected game's rules sit at the bottom of the table, opening upward.
  syncPlayRules();
  const options = info.research ? agentOptions(info.research)
    : (catalog.profiles || []).map(p => ({ value: p.key, label: p.label }));
  if (!options.length) options.push({ value: 'balanced', label: 'Steady regular' });
  const solved = options.filter(o => o.value.startsWith('policy:')).pop();
  const picker = $('opponent'), previous = picker.value;
  picker.replaceChildren(...options.map(o => new Option(o.label, o.value)));
  let saved = window.prefs.get('play.opponent.' + variantKey, '');
  if (saved === 'equity' && !info.research) saved = 'balanced';
  // A game with nothing remembered starts from its own default; the same game drawn again (a refresh) keeps what is chosen.
  const sameGame = renderVariants.shown === variantKey;
  if (!sameGame) loadStakes();                  // each stud or draw game has its own stakes
  renderVariants.shown = variantKey;
  picker.value = options.some(o => o.value === saved) ? saved : sameGame && options.some(o => o.value === previous) ? previous
    : solved ? solved.value : info.research ? 'random' : 'balanced';
  if (window.RingPlay) window.RingPlay.sync();
  if (window.Spot) Spot.sync();
  if (!hand || hand.terminal) showDealButton(hand ? 'Deal next hand' : 'Deal a hand');
  syncStakes();
  renderScore();
  renderSolver();
  if (window.PlayedUI) PlayedUI.describe();
}
$('opponent').addEventListener('change', () => {
  window.prefs.set('play.opponent.' + variantKey, $('opponent').value);
  newTable();
  syncStakes();
});
loadStakes();
function renderScore() {
  $('score-hands').textContent = score.hands;
  $('score-won').textContent = score.won;
  $('score-net').textContent = (score.net > 0 ? '+' : score.net < 0 ? '−' : '') + Math.abs(score.net);
  $('score-net').className = score.net > 0 ? 'up' : score.net < 0 ? 'down' : '';
  const bb = Math.round(score.bb * 10) / 10;
  $('score-bb').textContent = (bb > 0 ? '+' : bb < 0 ? '−' : '') + Math.abs(bb).toFixed(1).replace(/\.0$/, '');
  $('score-bb').className = bb > 0 ? 'up' : bb < 0 ? 'down' : '';
  const research = Boolean((variantInfo() || {}).research);
  $('score-bb-box').hidden = research;                   // Kuhn and Leduc have antes, not big blinds
  const mix = Boolean(window.Rotation) && Rotation.on();   // a mix counts in units of its base stake: the games have different blinds
  $('score-bb-box').firstElementChild.textContent = mix ? 'Net units' : 'Net bb';
  $('score-bb100-box').firstElementChild.textContent = mix ? 'u/100' : 'bb/100';
  $('score-bb-box').title = $('score-bb100-box').title = mix ? 'A unit is the base stake of the mix: the games have different blinds, so the table counts in one common unit.' : '';
  $('score-bb100-box').hidden = research;
  const per100 = score.hands ? Math.round(score.bb / score.hands * 1000) / 10 : 0;       // big blinds won per 100 hands
  $('score-bb100').textContent = (per100 > 0 ? '+' : per100 < 0 ? '−' : '') + Math.abs(per100).toFixed(1).replace(/\.0$/, '');
  $('score-bb100').className = per100 > 0 ? 'up' : per100 < 0 ? 'down' : '';
}

// ----- turning server events into table animation -----
function handText(description, potLabel) {
  if (!description) return potLabel.startsWith('Low') ? 'no low' : 'nothing yet';
  return description.detail || description.label.toLowerCase();
}
async function animate(view) {
  const me = view.seat;
  const sideOf = p => (p === me ? 'you' : 'opp');
  const who = side => (side === 'you' ? 'You' : 'Opponent');
  const bets = animate.bets;
  noteSolver(view);
  let pending = [];
  const settle = async () => { await Promise.all(pending); pending = []; };
  let boardOpen = false, bettingSeen = false;
  for (const event of view.events) {
    const side = event.p === undefined ? null : sideOf(event.p);
    if (event.t !== 'hole' && event.t !== 'board') { await settle(); boardOpen = false; }
    if (event.t === 'hole' && bettingSeen) {      // a stud street: the bets go to the pot, then the next cards are dealt
      await settle(); await table.collect(); bets.you = bets.opp = 0; bettingSeen = false;
      status(`${view.street}…`);
    }
    if (event.t === 'act') bettingSeen = true;
    if (event.t === 'post') {
      if (event.what === 'ante') {
        table.n['stack' + (side === 'you' ? 'You' : 'Opp')] -= event.amount;
        pending.push(table.chip('stack' + (side === 'you' ? 'You' : 'Opp'), 'pot').then(() => { table.n.pot += event.amount; }));
      } else {
        bets[side] += event.amount;
        pending.push(table.putIn(side, event.amount, `${who(side)} post${side === 'you' ? '' : 's'} ${event.amount}`, TONE.muted));
      }
    } else if (event.t === 'hole') {
      pending.push(table.dealHole(side, event.card || null, event.up));
      await table.wait(70);
    } else if (event.t === 'board') {
      if (!boardOpen) {
        await settle();
        const door = Boolean((variantInfo() || {}).door) && table.board.length === 0;     // Courchevel: the door card is dealt before the betting, so the blinds stay out in front
        if (!door) { await table.collect(); bets.you = bets.opp = 0; }
        boardOpen = true; status(`${view.street === 'Showdown' ? 'Dealing' : view.street}…`);
      }
      pending.push(table.dealBoard(event.card));
      await table.wait(140);
    } else if (event.t === 'draw') {
      await table.collect(); bets.you = bets.opp = 0;
      if (side === 'opp') { status('The opponent is choosing cards…'); await table.wait(450); }
      await table.drawCards(side, event.discard || [], event.n);
    } else if (event.t === 'act') {
      if (side === 'opp') { status('The opponent is thinking…'); await table.wait(480); }
      const s = side === 'you' ? '' : 's', allIn = event.allin ? ' (all in)' : '';
      if (event.kind === 'fold') {
        await table.fold(side);
      } else if (event.kind === 'check') {
        await table.callout(side, `${who(side)} check${s}`, TONE.text);
      } else if (event.kind === 'bringin') {
        bets[side] += event.amount;
        await table.putIn(side, event.amount, `${who(side)} bring${s} it in for ${event.amount}${allIn}`);
      } else if (event.kind === 'call') {
        bets[side] += event.amount;
        await table.putIn(side, event.amount, `${who(side)} call${s} ${event.amount}${allIn}`);
      } else {
        const more = event.to - bets[side];
        bets[side] = event.to;
        const verb = event.complete ? `complete${s} to` : `${event.kind}${s}${event.kind === 'raise' ? ' to' : ''}`;
        await table.putIn(side, more, `${who(side)} ${verb} ${event.to}${allIn}`);
      }
      await table.wait(360);
    }
  }
  await settle();
  hand = view;
  $('your-card').textContent = view.hole.map(cardText).join(' ');
  $('opponent-card').textContent = view.opponent_hole ? view.opponent_hole.map(cardText).join(' ') : 'hidden';
  if (view.terminal) { await finishHand(view); return; }
  // Snap the numbers to the engine's, in case anything drifted.
  table.tween(table.n, { pot: view.pot - view.bets[0] - view.bets[1], betYou: view.bets[me], betOpp: view.bets[1 - me],
    stackYou: view.stacks[me], stackOpp: view.stacks[1 - me] }, 150);
  bets.you = view.bets[me]; bets.opp = view.bets[1 - me];
  prompt(view);
}
animate.bets = { you: 0, opp: 0 };

// Stud and draw games: what is public about the other hand (its up cards, or how many cards it has drawn so far).
function otherHandLines(view, who = 'The opponent') {
  const lines = [];
  if (view.family === 'stud') {
    const shown = (view.opponent_shown || []).filter(Boolean);
    if (shown.length && !view.opponent_hole) lines.push(`${who} shows: ${shown.map(cardText).join(' ')}`);
  } else if (view.family === 'draw' && view.draws) {
    const mine = view.draws[view.seat] || [], theirs = view.draws[1 - view.seat] || [];
    const word = n => (n === 0 ? 'stood pat' : `drew ${n}`);
    const rounds = Math.max(mine.length, theirs.length);
    if (rounds) {
      lines.push(`Draws so far: ` + Array.from({ length: rounds }, (_, i) =>
        `${i + 1}: ${mine[i] === undefined ? 'you have not drawn yet' : 'you ' + word(mine[i])}, ${who.toLowerCase()} ${theirs[i] === undefined ? 'has not drawn yet' : word(theirs[i])}`).join(' · '));
    }
  }
  return lines;
}
window.otherHandLines = otherHandLines;
function readLines(view) {
  if (!view.board.length && view.pots.length === 1 && !view.made[0]) return [];
  return [`Your hand: ${view.pots.map((pot, i) => (view.pots.length > 1 ? pot.split(' (')[0] + ': ' : '') + handText(view.made[i], pot)).join(' · ')}`,
    ...otherHandLines(view)];
}

// − and + buttons beside the bet size: one big blind per press, clamped to the legal range.
function sizeSteppers(raise, number, setSize) {
  const step = Math.max(1, Number(raise.step) || 1);
  const make = (text, label, delta) => {
    const b = document.createElement('button');
    b.type = 'button'; b.className = 'pill stepper'; b.textContent = text;
    b.setAttribute('aria-label', `${label} by ${step}`);
    b.onclick = () => setSize(Number(number.value) + delta);
    return b;
  };
  return [make('−', 'Smaller', -step), make('+', 'Bigger', step)];
}
window.sizeSteppers = sizeSteppers;

function prompt(view, send = sendAction) {          // `send` is how the chosen action reaches the server (ringplay.js passes its own)
  const legal = view.legal;
  if (window.Rabbit) Rabbit.live(view);              // cards-up equity and pot odds (rabbit.js)
  solverState.pending = true;
  renderSolver();
  setRead(readLines(view));
  if (legal.kind === 'draw') { promptDraw(view, send); return; }
  status(legal.bring_in ? `${view.street}. You have the ${view.variant === 'razz' ? 'highest' : 'lowest'} up card, so you bring it in for ${legal.call} or complete to ${legal.raise ? legal.raise.min : legal.call}. Pot ${view.pot}.`
    : `${view.street}. ${legal.call > 0 ? `${legal.call} to call.` : 'No bet to you.'}${legal.capped ? ' The raise cap is reached, so you can call or fold.' : ''} Pot ${view.pot}.`);
  const buttons = [];
  if (legal.fold) buttons.push(playButton('Fold', 'Give up the pot', 'F', 'secondary big', () => send({ kind: 'fold' })));
  buttons.push(legal.bring_in
    ? playButton(`Bring it in ${legal.call}`, 'The forced opening bet', 'C', 'primary big', () => send({ kind: 'call' }))
    : legal.call > 0
    ? playButton(`Call ${legal.call}`, 'Match the bet', 'C', 'primary big', () => send({ kind: 'call' }))
    : playButton('Check', 'Pass without betting', 'C', 'primary big', () => send({ kind: 'call' })));
  const raise = legal.raise;
  if (!raise) { $('actions').replaceChildren(...buttons); return; }
  if (raise.min === raise.max) {
    buttons.push(playButton(`${raise.verb} ${raise.verb === 'Raise' || raise.verb === 'Complete' ? 'to ' : ''}${raise.min}`, raise.presets[0].label === 'All in' ? 'All in' : raise.fixed ? 'Fixed limit: one size' : 'The only size allowed', 'B', 'primary big',
      () => send({ kind: 'raise', to: raise.min })));
    $('actions').replaceChildren(...buttons);
    return;
  }
  const start = (raise.presets.find(p => p.label === '¾ pot') || raise.presets[0]).to;
  const go = playButton('', 'Use the sizes below', 'B', 'primary big', () => send({ kind: 'raise', to: Number(number.value) }));
  const slider = el('input'), number = el('input');
  slider.type = 'range'; number.type = 'number';
  for (const input of [slider, number]) { input.min = raise.min; input.max = raise.max; input.step = 1; input.value = start; }
  slider.setAttribute('aria-label', `${raise.verb} size`);
  number.setAttribute('aria-label', `${raise.verb} to amount`);
  const setSize = value => {
    const amount = Math.max(raise.min, Math.min(raise.max, Math.round(Number(value) || raise.min)));
    slider.value = amount; number.value = amount;
    go.firstChild.textContent = `${raise.verb} ${raise.verb === 'Raise' ? 'to ' : ''}${amount}`;
  };
  slider.oninput = () => setSize(slider.value);
  number.onchange = () => setSize(number.value);
  const [minus, plus] = sizeSteppers(raise, number, setSize);
  const sizing = el('div', undefined, 'sizing');
  sizing.append(...raise.presets.map(preset => {
    const b = el('button', `${preset.label} · ${preset.to}`, 'pill');
    b.type = 'button';
    b.onclick = () => setSize(preset.to);
    return b;
  }), minus, slider, plus, number);
  setSize(start);
  buttons.push(go);
  $('actions').replaceChildren(...buttons, sizing);
}

function promptDraw(view, send = sendAction) {
  const selected = [];
  const one = Boolean(view.legal.discard_one);          // Pineapple: exactly one card goes, nothing comes back, no standing pat
  const round = view.legal.of > 1 ? `Draw ${view.legal.round} of ${view.legal.of}. ` : 'Draw. ';
  status(one ? `Discard one card: click or tap it, then confirm. Nothing comes back.`
    : `${round}Choose the cards to throw away (click them, tap them, or press 1 to ${view.hole.length}), then confirm. You get the same number back.`);
  const confirm = playButton(one ? 'Discard' : 'Stand pat', one ? 'Pick the card to throw away' : 'Keep all your cards', 'D', 'primary big',
    () => { if (!one || selected.length === 1) send({ kind: 'draw', discard: [...selected] }); });
  confirm.disabled = one;
  const toggles = view.hole.map((face, index) => {
    const b = el('button', cardText(face), 'pill card-toggle');
    b.type = 'button';
    b.dataset.face = face;
    b.dataset.key = String(index + 1);                 // keys 1 to 5 toggle the cards (the page-wide key handler clicks it)
    b.setAttribute('aria-label', `Card ${index + 1}, ${cardText(face)}`);
    b.setAttribute('aria-pressed', 'false');
    b.onclick = () => toggle(face);
    return b;
  });
  function toggle(face) {
    if (playBusy) return;
    const at = selected.indexOf(face);
    if (at >= 0) selected.splice(at, 1); else if (one) selected.splice(0, selected.length, face); else selected.push(face);
    toggles.forEach(b => b.setAttribute('aria-pressed', String(selected.includes(b.dataset.face))));
    if (one) {
      confirm.disabled = selected.length !== 1;
      confirm.firstChild.textContent = selected.length ? `Discard ${cardText(selected[0])}` : 'Discard';
      confirm.children[1].textContent = selected.length ? 'Throw this card away' : 'Pick the card to throw away';
    } else {
      confirm.firstChild.textContent = selected.length ? `Discard ${selected.length} and draw` : 'Stand pat';
      confirm.children[1].textContent = selected.length ? selected.map(cardText).join(' ') : 'Keep all your cards';
    }
    surface.setPicking(true, selected);
  }
  const surface = (window.RingPlay && window.RingPlay.surface()) || table;       // a full table is picked on its own canvas
  surface.onCard = toggle;
  surface.setPicking(true, selected);
  const row = el('div', undefined, 'sizing');
  row.append(el('span', 'Discard:'), ...toggles);
  $('actions').replaceChildren(confirm, row);
}

async function finishHand(view) {
  const me = view.seat;
  const lines = [];
  if (view.opponent_hole) {
    status('Showdown…');
    await table.reveal(view.opponent_hole);
    view.results.forEach((result, i) => {
      const color = i === 0 ? TONE.accent : TONE.gold;
      const winners = result.winner === 'split' ? [0, 1] : result.winner === null ? [] : [result.winner];
      winners.forEach(seat => table.highlight(result.hands[seat].cards, color));
      const verdict = result.winner === null ? 'Nobody qualifies.' : result.winner === 'split' ? 'It is split.' : result.winner === me ? 'You win it.' : 'The opponent wins it.';
      lines.push(`${result.pot}: you have ${handText(result.hands[me], result.pot)}, the opponent has ${handText(result.hands[1 - me], result.pot)}. ${verdict}`);
    });
    await table.wait(350);
  } else {
    lines.push(view.folded === me ? 'You folded, so the opponent takes the pot.' : 'The opponent folded, so you take the pot.');
  }
  await table.result(view.payoff, { you: view.stacks[me], opp: view.stacks[1 - me] });
  score.hands += 1;
  score.won += view.payoff > 0 ? 1 : 0;
  score.net += view.payoff;
  if (view.blinds) score.bb += view.payoff / view.blinds[1];
  renderScore();
  const mood = view.opponent_mood ? ` Opponent mood: ${view.opponent_mood}.` : '';
  status((view.payoff > 0 ? `You win ${chips(view.payoff)}.` : view.payoff < 0 ? `You lose ${chips(view.payoff)}.` : 'The pot is split evenly.') + mood);
  setRead(lines);
  showDealButton('Deal next hand');
  if (window.PlayedUI) PlayedUI.finished(view);
  $('deal').focus({ preventScroll: true });
}

// ----- the opponent's seat at the heads-up table: seat panel (seatui.js), setup remembered for the heads-up table -----
const HEADS_SETUP = 'play.heads.setup';
function headsSetup() {
  const saved = window.prefs.get(HEADS_SETUP, null);
  const keys = ['tightness', 'aggression', 'bluffing', 'stubbornness', 'shove', 'skill'];
  if (!saved || typeof saved !== 'object' || !(catalog.profiles || []).some(p => p.key === saved.base)) return null;
  const sliders = {};
  for (const key of keys) if (Number.isInteger((saved.sliders || {})[key]) && saved.sliders[key] >= 0 && saved.sliders[key] <= 100) sliders[key] = saved.sliders[key];
  return { base: saved.base, sliders };
}
$('opponent').addEventListener('change', () => window.prefs.set(HEADS_SETUP, null));      // a new opponent style replaces the seat sliders
function dealHand() {
  if (window.ReadQuiz && ReadQuiz.blocking()) { status('Answer the question or skip it, then deal the next hand.'); return; }      // the quiz card waits for the person (readquiz.js)
  if (window.Tourney && Tourney.on()) { Tourney.deal(); return; }          // a tournament starts or deals its next hand (tourney.js)
  const info = variantInfo();
  const seedBox = $('play-seed');
  const seed = Number(seedBox.value);
  if (!info) return;
  if (!seedBox.reportValidity() || !Number.isInteger(seed)) { status('The deal seed in Table settings must be a whole number.', true); return; }
  if (!info.research && stakesProblem()) { status(stakesProblem(), true); return; }
  if (!info.research && window.RingPlay && window.RingPlay.active()) { window.RingPlay.deal(seed); return; }   // 3 to 9 players: ringplay.js
  if (window.RingPlay) window.RingPlay.showHeadsUp();
  playStep(async () => {
    status('Dealing…');
    setRead([]);
    const request = { variant: info.key, opponent: $('opponent').value, seed, seat: nextSeat };
    const setup = headsSetup();
    if (setup && !info.research) request.setup = setup;
    if (!info.research) Object.assign(request, readStakes(), { table: tableId });
    Object.assign(request, window.PlayedUI ? PlayedUI.request() : {});
    const view = await api('play/start', request);
    if (window.PlayedUI) PlayedUI.started(view);
    latestView = view;
    hand = null;
    solverState.seen = 0;
    solverState.last = null;
    nextSeat = 1 - nextSeat;
    seedBox.value = seed + 1;
    $('actions').replaceChildren();
    table.reset({ holeCount: info.hole_cards, boardCount: info.board_cards, noBoard: info.family !== 'board', noRefill: Boolean(info.discard_at),
      button: view.button === null ? null : view.button === view.seat ? 'you' : 'opp' });
    table.live = true;
    table.n.stackYou = view.start[view.seat];
    table.n.stackOpp = view.start[1 - view.seat];
    animate.bets = { you: 0, opp: 0 };
    await animate(view);
  });
}
document.addEventListener('keydown', e => {
  if ($('play').hidden || e.ctrlKey || e.metaKey || e.altKey) return;
  if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
  if (/^(BUTTON|SUMMARY|A)$/.test(e.target.tagName) && (e.key === 'Enter' || e.key === ' ')) return;
  const key = e.key.toLowerCase();
  const button = [...$('actions').querySelectorAll('button')].find(b => !b.disabled && b.dataset.key === key);
  if (button) { e.preventDefault(); button.click(); }
});

// ---------- experiment log ----------
function runSummary(run) {
  const c = run.config, r = run.result || {};
  if (c.kind === 'training') {
    const x = exploitabilityOf(run);
    return [`Training · ${runLabel(run.id)}`, x === null ? 'No result saved' : `Exploitability ${fmt(x)}`];
  }
  if (c.kind === 'match') {
    const [a, b] = c.agents.map(agentLabel);
    const mean = r.a_chips_per_hand ? `${a}: ${signed(r.a_chips_per_hand.mean)} chips per hand` : 'No result saved';
    return [`Match · ${a} vs ${b}`, `${c.hands} hands · seed ${c.seed} · ${mean}`];
  }
  if (c.kind === 'tournament') {
    const top = r.standings && r.standings[0];
    return [`Round robin · ${c.agents.length} agents`,
      `${c.hands} hands per pair · seed ${c.seed}` + (top ? ` · winner: ${agentLabel(top.agent)}` : '')];
  }
  return [run.id, c.kind || ''];
}
function renderRuns() {
  const list = $('experiments');
  list.replaceChildren();
  if (!catalog.runs.length) {
    list.append(el('p', 'No experiments yet. Train a policy or run a match on the Learn tab.', 'empty'));
    return;
  }
  for (const run of catalog.runs) {
    const box = el('article', undefined, 'run');
    const [title, detail] = runSummary(run);
    box.append(el('h2', title), el('p', detail), el('p', run.id, 'mono'));
    const buttons = el('div', undefined, 'buttons');
    if (run.replay) {
      const b = el('button', 'Verify and replay hands', 'secondary');
      b.onclick = () => openReplay(run.id);
      buttons.append(b);
    }
    if (run.policy) {
      const b = el('button', 'Inspect strategy', 'secondary');
      b.onclick = async () => {
        $('policy-select').value = run.id;
        if (await task(loadPolicy, 'Strategy loaded.')) {
          location.hash = 'research';
          $('policy-table').scrollIntoView({ block: 'center' });
        }
      };
      buttons.append(b);
    }
    const download = el('button', 'Download JSON', 'secondary');
    download.onclick = () => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(run, null, 2)], { type: 'application/json' }));
      const a = el('a');
      a.href = url; a.download = run.id + '.json'; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    };
    buttons.append(download);
    const details = el('details');
    details.append(el('summary', 'Configuration and results'),
      el('pre', JSON.stringify({ config: run.config, result: run.result }, null, 2)));
    box.append(buttons, details);
    list.append(box);
  }
}

// ---------- replay ----------
function openReplay(id) {
  task(async () => {
    const out = await api('replay', { id });
    replay = { hands: out.hands, id };
    $('verified').textContent = `All ${out.verified} hands were re-run through the engine and match the saved results. Both players' cards are shown.`;
    $('replay-panel').hidden = false;
    $('replay-hand').max = replay.hands.length;
    $('replay-total').textContent = `of ${replay.hands.length}`;
    showReplay(1);
    $('replay-panel').scrollIntoView({ block: 'start' });
  }, 'Hand history verified.');
}
function showReplay(number) {
  if (!replay.hands.length) return;
  const n = Math.min(Math.max(Math.round(Number(number)) || 1, 1), replay.hands.length);
  $('replay-hand').value = n;
  for (const [id, off] of [['replay-prev', n === 1], ['replay-next', n === replay.hands.length]]) {
    $(id).disabled = off;
    if (off) $(id).dataset.keepDisabled = '1'; else delete $(id).dataset.keepDisabled;
  }
  const events = replay.hands[n - 1];
  const seats = events[0].seats.map(agentLabel);
  const who = i => `Seat ${i + 1} (${seats[i]})`;
  const lines = [];
  for (const event of events) {
    if (event.type === 'deal') event.cards.forEach((card, i) => lines.push(`${who(i)} is dealt ${card}.`));
    if (event.type === 'action') lines.push(`${who(event.player)} ${event.action}s.`);
    if (event.type === 'hand_end') {
      const winner = event.payoffs[0] > 0 ? 0 : 1;
      lines.push(`${who(winner)} wins ${chips(event.payoffs[winner])}.`);
    }
  }
  $('replay-events').replaceChildren(...lines.map(text => el('li', text)));
  $('replay-raw').textContent = events.map(e => JSON.stringify(e)).join('\n');
}
$('replay-hand').onchange = () => showReplay($('replay-hand').value);
$('replay-prev').onclick = () => showReplay(Number($('replay-hand').value) - 1);
$('replay-next').onclick = () => showReplay(Number($('replay-hand').value) + 1);

// ---------- rules ----------
function renderPresets() {
  const presets = [catalog.ruleset, ...(catalog.drafts || [])];
  $('rule-presets').replaceChildren(...presets.map(rule => {
    const b = el('button', 'Load: ' + rule.name, 'secondary');
    b.type = 'button';
    b.onclick = () => { $('rules-json').value = JSON.stringify(rule, null, 2); $('rules-result').hidden = true; };
    return b;
  }));
  if (!$('rules-json').value) $('rules-json').value = JSON.stringify(catalog.ruleset, null, 2);
}
$('rules-form').onsubmit = e => {
  e.preventDefault();
  const box = $('rules-result');
  box.hidden = true;
  let data;
  try {
    data = JSON.parse($('rules-json').value);
  } catch (error) {
    notice('That is not valid JSON: ' + error.message, true);
    return;
  }
  task(async () => {
    const out = await api('rules/validate', data);
    box.replaceChildren(el('strong', out.executable ? 'Valid and runnable' : 'Valid, but cannot be run yet'),
      el('p', out.name));
    if (out.unresolved.length) {
      box.append(el('p', `${out.unresolved.length} open question${out.unresolved.length === 1 ? '' : 's'} must be answered first:`));
      const list = el('ol');
      out.unresolved.forEach(q => list.append(el('li', q)));
      box.append(list);
    } else if (!out.executable) {
      box.append(el('p', out.status));
    }
    box.append(el('p', 'Revision digest: ' + out.digest, 'mono'));
    box.hidden = false;
  }, 'Ruleset checked.');
};

// ---------- start ----------
// Opened with no tab in the address: go back to the last one used, unless the tutorial is still to be done.
try {
  const last = window.prefs.get('tab.last', '');
  if (!location.hash && TABS.includes(last) && last !== 'research' && last !== 'hud' && last !== 'feed' && last !== 'news' && localStorage.getItem('phl-tour') === 'done') location.hash = '#' + last;
} catch (e) { /* storage unavailable */ }
showTab();
// A tab opened by its address (/#rules) has the same name as a section on the page, so the browser scrolled that section to the top of the window and
// left the header above it (60 to 190 px down, the section links cut off on a phone). A plain tab address opens at the very top.
if (TABS.includes(location.hash.slice(1))) for (const wait of [0, 250, 800]) setTimeout(() => { if (window.scrollY > 0 && window.scrollY < 260) window.scrollTo(0, 0); }, wait);
// Every page script is deferred and this one is early in the list. The catalog can arrive before the later scripts have run,
// and refresh() would then find no initHands/initPlayed to call (an empty hand library after a reload). DOMContentLoaded
// fires only after every deferred script has executed, so wait for it before the first refresh.
// (While deferred scripts run, readyState is already 'interactive', so only 'complete' means the event has passed.)
const scriptsReady = document.readyState !== 'complete'
  ? new Promise(done => document.addEventListener('DOMContentLoaded', done, { once: true })) : Promise.resolve();
task(async () => { await scriptsReady; await refresh(); await loadPolicy(); }, 'Ready.');
