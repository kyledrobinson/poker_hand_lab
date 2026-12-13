'use strict';
/* Play tab: full tables of 3 to 9 players (and heads-up) against hand-tuned rule bots (the server side is ringplay.py).
   Heads-up keeps its own table (table.js and app.js); from 3 players the canvas is ring.js, played through
   /api/ring/*. This file owns the table size picker, the seat and stack settings, and the hand loop of a full
   table: deal, animate the bots' actions with a short readable pause, ask for your decision, show the result,
   rebuy. Nothing here is a solver: the bots imitate styles, the advice panel shows arithmetic and a sample. */
(function () {
  const PREF = 'play.ring';
  const REDUCE = window.matchMedia('(prefers-reduced-motion: reduce)');
  const canvas = $('ring-play');
  const ring = new RingTable(canvas);
  const R = {
    size: 2,                 // 2 is heads-up (the old table); 3 to 9 are full tables
    mode: 'same', style: 'balanced', styles: [], seat: 'random', stackMode: 'cash', rebuy: 40,
    token: null, tourney: false, view: null, dirty: true, skip: false, busy: false, shown: 'heads', last: null, poll: null, paused: false, clockLog: [],
  };
  // ---------- seats you can select (seatui.js): setups are remembered per table size ----------
  const SETUPS = 'play.ring.setups';
  const SLIDER_KEYS = ['tightness', 'aggression', 'bluffing', 'stubbornness', 'shove', 'skill'];
  const clocked = () => Boolean(window.ClockUI) && ClockUI.on();
  const cleanSetup = value => {
    if (!value || typeof value !== 'object' || !profiles().some(p => p.key === value.base)) return null;
    const sliders = {};
    for (const key of SLIDER_KEYS) {
      const v = (value.sliders || {})[key];
      if (Number.isInteger(v) && v >= 0 && v <= 100) sliders[key] = v;
    }
    return { base: value.base, sliders, ...(Number.isInteger(value.pace) && value.pace >= 0 && value.pace <= 100 ? { pace: value.pace } : {}) };
  };
  const savedSetups = () => { const all = window.prefs.get(SETUPS, {}); return all && typeof all === 'object' && !Array.isArray(all) ? all : {}; };
  function remember(seat, setup) {           // a setup of null forgets that seat
    const all = savedSetups(), key = String(R.size);
    const list = Array.isArray(all[key]) ? all[key].slice(0, 9) : [];
    while (list.length < 9) list.push(null);
    list[seat] = setup ? cleanSetup(setup) : null;
    all[key] = list;
    window.prefs.set(SETUPS, all);
  }
  function setupsFor(n) {
    const list = savedSetups()[String(n)];
    if (!Array.isArray(list)) return null;
    const out = Array.from({ length: n }, (_, i) => cleanSetup(list[i]));
    return out.some(Boolean) ? out : null;
  }
  const info = () => (catalog && catalog.ring) || null;
  const mix = () => Boolean(window.Rotation) && Rotation.on();         // a mixed-game table (rotation.js): the games change, the table stays
  // The sizes a game seats: its own list for a stud or draw game (stud stops at 7, draw at 6), else the usual 3, 4, 6 and 9.
  const sizes = () => (mix() ? Rotation.sizes() : info() ? ((info().table_sizes || {})[variantKey] || info().sizes.filter(n => !whyNot(variantKey, n))) : []);
  const whyNot = (key, n) => (mix() ? Rotation.why(n) : ((info() && info().cannot_seat[key]) || {})[String(n)] || '');
  const supports = (key, n) => (mix() ? Rotation.allows(n) : n === 2 || (info() ? !whyNot(key, n) : false));
  const research = () => !mix() && Boolean((variantInfo() || {}).research);
  const profiles = () => catalog.profiles || [];
  const profileLabel = key => (profiles().find(p => p.key === key) || { label: key }).label;
  // A tournament (tourney.js) is played through /api/tourney/*, which answers like /api/ring/* with a tournament block added.
  const rapi = (op, body) => api((R.tourney ? 'tourney/' : 'ring/') + op, body);
  const pause = ms => (REDUCE.matches || R.skip ? Promise.resolve() : new Promise(done => setTimeout(done, ms)));
  const money = n => Number(n).toLocaleString('en-US');

  // ---------- what is on offer ----------
  // Heads-up with a chess clock is played on the full-table canvas (every PokerKit game: the clock is a server-side rule of the
  // ring table); without a clock heads-up keeps its own table.
  function active() {
    if (!info() || research()) return false;
    if (mix()) return Rotation.allows(R.size);        // a mix always plays on the full-table canvas, heads-up included
    if (R.size === 2) return clocked();
    return R.size >= 3 && supports(variantKey, R.size);
  }
  const stackText = () => {
    const t = Number($('stake-stack').value) || 100;
    const u = mix() ? 'base stakes' : 'bb';
    if (mix()) return R.stackMode === 'reset' ? `Every stack goes back to ${Rotation.state.stack} ${u} before each hand.`
      : R.stackMode === 'carry' ? 'Stacks carry over with no automatic rebuy; a seat with no chips sits out until you press Rebuy now.'
        : `Cash table: stacks carry over, and anyone under ${R.rebuy} ${u} rebuys to ${Rotation.state.stack} ${u} before a hand (you too).`;
    if (R.stackMode === 'reset') return `Every stack goes back to ${t} bb before each hand.`;
    if (R.stackMode === 'carry') return 'Stacks carry over with no automatic rebuy; a seat with no chips sits out until you press Rebuy now.';
    return `Cash table: stacks carry over, and anyone under ${R.rebuy} bb rebuys to ${t} bb before a hand (you too).`;
  };
  function summary() {
    if (mix()) return `${R.size === 2 ? 'Heads-up' : R.size + ' players'}, ${Rotation.summary()}. ${stackText()}${clocked() ? ' ' + ClockUI.label() + '.' : ''}`;
    const v = variantInfo();
    return `${R.size === 2 ? 'Heads-up' : R.size + ' players'}, ${v.structure}. ${stackText()}${clocked() ? ' ' + ClockUI.label() + '.' : ''}`;
  }
  function versus() {
    if (R.mode === 'mixed') return 'vs a mixed table';
    if (R.mode === 'custom') return 'vs a custom table';
    return `vs ${profileLabel(R.style)}`;
  }

  // ---------- remembered settings ----------
  function save() {
    window.prefs.set(PREF, { size: R.size, mode: R.mode, style: R.style, styles: R.styles, seat: R.seat, stackMode: R.stackMode, rebuy: R.rebuy });
  }
  function readPrefs() {
    const saved = window.prefs.get(PREF, null) || {};
    const ok = (value, list) => (list.includes(value) ? value : undefined);
    R.size = [2, ...sizes()].includes(saved.size) ? saved.size : 2;
    R.mode = ok(saved.mode, ['same', 'mixed', 'custom']) || 'same';
    R.style = profiles().some(p => p.key === saved.style) ? saved.style : 'balanced';
    R.styles = Array.isArray(saved.styles) ? saved.styles.slice(0, 9).map(k => (profiles().some(p => p.key === k) ? k : 'balanced')) : [];
    while (R.styles.length < 9) R.styles.push('balanced');
    R.seat = saved.seat === 'random' || Number.isInteger(saved.seat) ? saved.seat : 'random';
    R.stackMode = ok(saved.stackMode, (info() ? info().stack_modes : []).map(m => m.key)) || 'cash';
    R.rebuy = Number.isInteger(saved.rebuy) && saved.rebuy >= 1 && saved.rebuy <= 500 ? saved.rebuy : (info() ? info().rebuy_bb : 40);
    R.dirty = true;
    R.token = null;
  }
  let loaded = false, clockLoaded = false;
  function loadClock() {
    if (clockLoaded || !window.ClockUI || !info()) return;
    clockLoaded = true;
    ClockUI.load();
    ClockUI.build();
  }
  function load() { loadClock(); readPrefs(); loaded = true; sync(); }

  // ---------- controls ----------
  function option(select, items, value) {
    select.replaceChildren(...items.map(([v, label]) => new Option(label, v)));
    if (items.some(([v]) => String(v) === String(value))) select.value = String(value);
  }
  function buildSizes() {
    const box = $('size-picker');
    box.hidden = !info() || research();
    if (box.hidden) return;
    const label = el('span', 'Players', 'sizepick-label');
    const make = (n, text) => {
      const b = el('button', text, 'pill');
      b.type = 'button';
      b.dataset.size = String(n);
      const fits = supports(variantKey, n);
      b.disabled = !fits;
      b.title = fits ? '' : whyNot(variantKey, n);
      if (!fits) b.setAttribute('aria-label', `${n} players, not available: ${whyNot(variantKey, n)}`);
      b.setAttribute('aria-pressed', String(R.size === n));
      b.onclick = () => pickSize(n);
      return b;
    };
    box.replaceChildren(label, make(2, 'Heads-up'), ...[3, 4, 5, 6, 7, 8, 9].map(n => make(n, String(n))));
    const reveal = () => {                    // on a phone this row scrolls sideways: the chosen size is put in view (an instant jump, no smooth scroll)
      const on = box.querySelector('.pill[aria-pressed="true"]');
      if (on && box.scrollWidth > box.clientWidth + 1) { const a = on.getBoundingClientRect(), r = box.getBoundingClientRect(); box.scrollLeft += (a.left + a.width / 2) - (r.left + r.width / 2); }
    };
    reveal();
    requestAnimationFrame(reveal);
  }
  function pickSize(n) {
    if (n === R.size) return;
    R.size = n;
    save();
    Object.assign(score, { hands: 0, won: 0, net: 0, bb: 0 });       // a different table is a different session
    if (window.PlayedUI) PlayedUI.forget();
    newTable();
    resetSolverSession();
    renderScore();
    sync();
    if (active() && (!hand || hand.terminal)) ring.clear();
    syncStakes();
    if (hand && !hand.terminal) status(`${R.size === 2 ? 'Heads-up' : R.size + ' players'} starts with the next deal. Finish this hand first.`);
    else showDealButton('Deal a hand');
  }
  function buildFields() {
    const n = R.size;
    const on = active();
    $('ring-fields').hidden = !on;
    $('opp-label').hidden = on;
    if (!on) return;
    const items = (catalog.profiles || []).map(p => [p.key, p.label]);
    option($('ring-seat'), [['random', 'A random seat'], ...Array.from({ length: n }, (_, i) => [String(i), `Seat ${i + 1}`])], R.seat === 'random' || R.seat >= n ? 'random' : R.seat);
    if (R.seat !== 'random' && R.seat >= n) R.seat = 'random';
    $('ring-mode').value = R.mode;
    option($('ring-style'), items, R.style);
    $('ring-style-label').hidden = R.mode !== 'same';
    option($('ring-stacks'), info().stack_modes.map(m => [m.key, m.label]), R.stackMode);
    $('ring-rebuy').value = R.rebuy;
    $('ring-rebuy-label').hidden = R.stackMode !== 'cash';
    $('ring-rebuy-label').firstChild.textContent = mix() ? 'Rebuy when under (base stakes)' : 'Rebuy when under (big blinds)';
    const custom = $('seat-styles');
    custom.hidden = R.mode !== 'custom';
    if (R.mode === 'custom') {
      custom.replaceChildren(...Array.from({ length: n }, (_, seat) => {
        const label = el('label', `Seat ${seat + 1}`);
        const select = el('select');
        select.id = `seat-style-${seat}`;
        option(select, items, R.styles[seat]);
        const you = R.seat !== 'random' && Number(R.seat) === seat;
        select.disabled = you;
        if (you) select.append(new Option('You', 'you')), select.value = 'you';
        select.onchange = () => { R.styles[seat] = select.value; remember(seat, null); R.dirty = true; save(); describe(); };
        label.append(select);
        return label;
      }));
    }
    describe();
  }
  function describe() {
    const about = R.mode === 'mixed' ? 'Each bot seat gets a style drawn from the deal seed (another seed, another table). Seat names show the style.'
      : R.mode === 'custom' ? 'Pick a style for every seat. If you draw a random seat, the style set for that seat is not used.'
        : window.profileAbout(R.style);
    const kept = setupsFor(R.size) ? ' Seat sliders you set at the table are remembered for this table size; changing the style choice above clears them.' : '';
    $('ring-about').textContent = `${about} ${stackText()} Bots are hand-tuned rule bots, not AI or solvers. Select a seat on the table to change how that bot plays.${kept}`;
  }
  const problem = () => {
    if (clocked() && ClockUI.valid()) return ClockUI.valid();
    if (mix() && Rotation.problem()) return Rotation.problem();
    if (!active() || R.stackMode !== 'cash') return '';
    const depth = mix() ? Rotation.state.stack : Number($('stake-stack').value);
    if (!Number.isInteger(R.rebuy) || R.rebuy < 1 || R.rebuy > depth) return `The rebuy level must be a whole number of big blinds from 1 to ${depth}.`;
    return '';
  };
  function changed() {          // any table setting: the next deal starts a new table
    R.dirty = true;
    save();
    buildFields();
    syncStakes();
  }
  $('ring-seat').onchange = () => { R.seat = $('ring-seat').value === 'random' ? 'random' : Number($('ring-seat').value); changed(); };
  const forgetSetups = () => { const all = savedSetups(); delete all[String(R.size)]; window.prefs.set(SETUPS, all); };    // a new style choice replaces the seat sliders
  $('ring-mode').onchange = () => { R.mode = $('ring-mode').value; forgetSetups(); changed(); };
  $('ring-style').onchange = () => { R.style = $('ring-style').value; forgetSetups(); changed(); };
  $('ring-stacks').onchange = () => { R.stackMode = $('ring-stacks').value; changed(); };
  $('ring-rebuy').addEventListener('input', () => {
    const value = $('ring-rebuy').value.trim() === '' ? NaN : Number($('ring-rebuy').value);
    R.rebuy = value;
    $('ring-about').classList.toggle('error', Boolean(problem()));
    if (problem()) { $('ring-about').textContent = problem(); return; }
    R.dirty = true;
    save();
    describe();
    syncStakes();
  });
  for (const id of ['stake-sb', 'stake-bb', 'stake-stack']) $(id).addEventListener('input', () => { R.dirty = true; if (active()) { describe(); } });

  // ---------- the table on screen ----------
  function show(which) {
    R.shown = which;
    $('table').hidden = which === 'ring';
    canvas.hidden = which !== 'ring';
  }
  function sync() {
    if (!loaded && info()) { loaded = true; loadClock(); readPrefs(); }
    if (info() && !research() && !supports(variantKey, R.size)) {
      const fit = sizes().filter(n => supports(variantKey, n));
      R.size = mix() && fit.includes(6) ? 6 : Math.max(2, ...fit);     // this game cannot seat that many: the largest it can (a mix: six if it seats six)
      save();
    }
    buildSizes();
    buildFields();
    if (window.ClockUI) {
      ClockUI.offer(Boolean(info()), research() ? 'No clock for Kuhn and Leduc: they are small fixed research games played one hand at a time with their own tools, and the clock belongs to a table session of the PokerKit games.' : '', research());
    }
    if (!hand || hand.terminal) show(active() || R.tourney ? 'ring' : 'heads');
    canvas.dataset.game = variantKey;
    ring.draw();
  }
  function invalidate() {
    R.dirty = true; R.token = null;
    if (R.tourney) { R.tourney = false; if (window.Tourney) Tourney.leave(true); }          // the event stays saved: it is resumed from the lobby
  }
  // A tournament (tourney.js) hands over the view of its first hand, or of an event you are already out of.
  function beginTourney(view, over) {
    step(async () => {
      ring.labels = {};
      ring.selected = null;
      if (window.SeatUI) SeatUI.close();
      R.token = view.token;
      R.tourney = true;
      R.dirty = false;
      R.clockLog = [];
      solverState.seen = 0;
      solverState.last = null;
      show('ring');
      if (over) { ring.clear(); ring.draw(); R.view = view; hand = { terminal: true, token: view.token }; return; }
      if (window.PlayedUI) PlayedUI.started(view);
      await present(view);
    });
  }

  // ---------- one hand ----------
  async function step(work) {
    if (R.busy) return;
    R.busy = playBusy = true;
    $('actions').querySelectorAll('button, input').forEach(b => { b.disabled = true; });
    try {
      await work();
    } catch (e) {
      status(e.message, true);
      if (R.view && !R.view.terminal && R.view.to_act && R.view.legal) prompt(R.view, act);     // the hand goes on: ask again
      else showDealButton('Deal a new hand');
    } finally {
      R.busy = playBusy = false;
    }
  }
  function request(seed) {
    const n = R.size;
    const setups = setupsFor(n);
    if (mix()) {
      return { players: n, hero_seat: R.seat === 'random' ? 'random' : Number(R.seat), opponents: { mode: R.mode, style: R.style, styles: R.styles.slice(0, n) },
        ...(setups ? { setups } : {}), stack_mode: R.stackMode, rebuy_below: R.rebuy, seed, ...Rotation.bodyFields(), ...(window.PlayedUI ? PlayedUI.request() : {}),
        ...(clocked() ? ClockUI.request() : {}) };
    }
    return { variant: variantKey, players: n, hero_seat: R.seat === 'random' ? 'random' : Number(R.seat),
      opponents: { mode: R.mode, style: R.style, styles: R.styles.slice(0, n) }, ...(setups ? { setups } : {}),
      stack_mode: R.stackMode, rebuy_below_bb: R.rebuy, seed, ...readStakes(), ...(window.PlayedUI ? PlayedUI.request() : {}),
      ...(clocked() ? ClockUI.request() : {}) };
  }
  function deal(seed) {
    const bad = problem();
    if (bad) { status(bad, true); return; }
    if (hand && !hand.terminal && R.view && !R.view.terminal) { prompt(R.view, act); return; }
    step(async () => {
      status('Dealing…');
      setRead([]);
      let view;
      if (R.token && (!R.dirty || R.tourney) && R.view && R.view.terminal) {
        R.clockLog = [];
        view = await rapi('next', { token: R.token });
        if (view.tourney_over) { const me = R.view ? R.view.hero : 'You'; R.view = view; hand = { terminal: true, token: view.token }; if (window.Tourney) { Tourney.show({ ...view, hero: me }); Tourney.after(view); } return; }
        if (view.choose) { await presentChoice(view); return; }
        if (window.JournalUI) JournalUI.started(view);              // the next hand at the same table: the Mark this spot control starts again
      } else {
        R.clockLog = [];
        view = await api('ring/start', request(seed));
        R.tourney = false;
        if (window.Tourney) Tourney.leave(false);
        ring.labels = {};
        ring.selected = null;
        if (window.SeatUI) SeatUI.close();
        R.token = view.token;
        R.dirty = false;
        $('play-seed').value = seed + 1;
        solverState.seen = 0;
        solverState.last = null;
        if (view.choose) { show('ring'); await presentChoice(view, true); return; }
        if (window.PlayedUI) PlayedUI.started(view);
      }
      show('ring');
      await present(view);
    });
  }
  // Dealer's choice, and you have the button: name the game of this hand (nothing is dealt until you do).
  async function presentChoice(view, starting) {
    latestView = view;
    R.view = view;
    hand = { terminal: true, token: view.token };
    stopPoll();
    ring.clear();
    ring.draw();
    if (window.Rotation) Rotation.show(view);
    const pick = el('select');
    pick.id = 'mix-choose';
    pick.setAttribute('aria-label', 'The game of this hand');
    pick.replaceChildren(...view.choose.games.map(g => new Option(g.name, g.key)));
    const about = el('small', '', 'mix-choose-about');
    about.id = 'mix-choose-about';
    const note = () => { const g = view.choose.games.find(x => x.key === pick.value); about.textContent = g ? g.summary : ''; };
    pick.onchange = note;
    note();
    const go = el('button', 'Deal this game', 'primary big');
    go.id = 'mix-choose-go';
    go.type = 'button';
    go.onclick = () => step(async () => {
      status('Dealing…');
      const out = await rapi('choose', { token: R.token, game: pick.value });
      if (starting && window.PlayedUI) PlayedUI.started(out);
      await present(out);
    });
    const row = el('label', 'Game ', 'mix-choose');
    row.append(pick);
    $('actions').replaceChildren(row, go, about);
    status(`You have the button. Name the game: ${view.choose.scope === 'orbit' ? 'it is played for one orbit of the button' : 'it is played for this hand'}.`);
    go.focus({ preventScroll: true });
  }
  // A staged spot (spot.js): a new table of `players` seats whose first hand has the chosen cards. You sit in `heroSeat` (0 is seat 1). The table
  // is marked dirty so the next ordinary deal builds a fresh table from the settings above.
  function dealSpot(seed, spot, players, heroSeat) {
    const bad = problem();
    if (bad) { status(bad, true); return; }
    if (hand && !hand.terminal && R.view && !R.view.terminal) { prompt(R.view, act); return; }
    step(async () => {
      status('Dealing the spot…');
      setRead([]);
      const body = { ...request(seed), players, hero_seat: Number.isInteger(heroSeat) ? heroSeat : 0, spot };
      delete body.setups;                                         // a staged spot is the plain table
      const view = await api('ring/start', body);
      R.tourney = false;
      if (window.Tourney) Tourney.leave(false);
      ring.labels = {};
      ring.selected = null;
      if (window.SeatUI) SeatUI.close();
      R.token = view.token;
      R.dirty = true;
      $('play-seed').value = seed + 1;
      solverState.seen = 0;
      solverState.last = null;
      if (window.PlayedUI) PlayedUI.started(view);
      show('ring');
      await present(view);
    });
  }
  const act = action => step(async () => {
    if (window.Rotation) Rotation.dismiss();              // acting says the game-change banner was read
    if (window.Tourney) Tourney.dismiss();
    status('');
    ring.setPicking(false, []);
    await present(await rapi('action', { token: R.token, action }));
  });

  function setPlay(view) {
    const here = new Set(view.order);
    ring.play = { hero: view.table.hero_seat, size: view.table.size,
      out: view.table.seats.filter(s => !here.has(s.name)).map(s => ({ seat: s.seat, label: s.name, stack: s.stack })) };
  }
  function skipButton(label) {
    const b = el('button', label, 'secondary big');
    b.id = 'fast-forward';
    b.type = 'button';
    b.title = label === 'Finish hand' ? 'Play the rest of the hand out now and show the result' : 'Skip to your next decision';
    b.onclick = () => { R.skip = true; b.disabled = true; };
    return b;
  }
  async function present(view) {
    latestView = view;
    hand = { terminal: false, token: view.token };
    canvas.dataset.game = view.variant;
    const first = view.frames.length === view.frame_count;
    if (first) { R.last = null; ring.clear(); }
    setPlay(view);
    ring.turnName = null;
    solverState.variant = view.variant;
    solverState.view = view;
    solverState.pending = false;
    renderSolver();
    if (window.Rotation) Rotation.show(view);
    if (R.tourney && window.Tourney) Tourney.show(view);
    const frames = view.frames, last = frames[frames.length - 1];
    const folded = Boolean((last.players.find(p => p.name === view.hero) || {}).folded);
    R.skip = false;
    if (frames.length > 1 && !REDUCE.matches) $('actions').replaceChildren(skipButton(folded ? 'Finish hand' : 'Fast-forward'));
    stopPoll();
    if (view.clock) ClockUI.track(null);
    for (let i = 0; i < frames.length; i += 1) {
      if (R.skip && i < frames.length - 1) continue;
      if (view.clock) showFrameClocks(frames[i], view, i < frames.length - 1 && !R.skip);
      ring.show(frames[i], (first && i === 0) || R.skip);
      status(frames[i].note);
      if (i < frames.length - 1) await pause(i === 0 && first ? 350 : 520);
    }
    R.last = last;
    R.view = view;
    hand = view;
    liveClocks(view);
    $('your-card').textContent = view.hole.map(cardText).join(' ');
    $('opponent-card').textContent = 'hidden';
    const bought = first && view.rebuys.length
      ? [view.rebuys.map(r => `${r.name === view.hero ? 'You' : r.name} rebought ${money(r.now)} (had ${money(r.was)}).`).join(' ')] : [];
    if (view.terminal) { await finish(view); return; }
    ring.turnName = view.hero;
    ring.draw();
    prompt(view, act);
    if (bought.length) setRead([...bought, ...readLines(view)]);
    schedulePoll(view);
  }

  // ---------- chess clocks (the server keeps the time: see clock.py; the page only draws what it is told) ----------
  const lowOf = (c, name) => (c.low_ms || 0);
  // What each seat's clock shows at one frame: the clocks as they stood after that frame's action; a bot's own clock runs from what
  // it was to what it is (the time it was charged), over the pause the frame gets.
  function showFrameClocks(frame, view, animate) {
    const base = {};
    for (const [name, c] of Object.entries(frame.clocks || {})) base[name] = { ms: c.ms, snap: c.snap, low: c.low, active: false };
    const c = frame.clock;
    let anim = null;
    if (c && c.player && c.player !== view.hero && animate && !REDUCE.matches) {
      anim = { name: c.player, from: c.before, to: c.after, dur: 450 };
    }
    ring.setClocks(Object.keys(base).length ? base : null, anim);
    if (anim) ring.kick();
  }
  // After the frames: every seat's clock as the server says it is now, the one to act ticking.
  function liveClocks(view) {
    const c = view.clock;
    if (!c) { ring.setClocks(null); ClockUI.clear(); R.clockLog = []; return; }
    const base = {};
    for (const seat of c.seats) {
      if (seat.in_hand || seat.active) base[seat.name] = { ms: seat.ms, snap: seat.snap, low: seat.low, active: seat.active && !view.paused && !view.terminal };
    }
    ring.setClocks(base);
    ClockUI.track(view.terminal ? { ...c, seats: c.seats.map(s => ({ ...s, active: false })) } : c);
    for (const n of view.notices || []) R.clockLog.push(`${n.name === view.hero ? 'You' : n.name}: ${n.text}${n.late ? ' (your action came too late)' : ''}`);
    const log = $('clock-log');
    log.hidden = !R.clockLog.length;
    log.textContent = R.clockLog.slice(-3).join(' · ');
    log.title = R.clockLog.join('\n');
  }
  function stopPoll() { clearTimeout(R.poll); R.poll = null; }
  // The server flags a player whose time is up by itself (a timer on the server, with or without this page). This asks it what
  // happened a moment after the deadline so the table catches up; nothing here decides the outcome.
  function schedulePoll(view) {
    stopPoll();
    const c = view.clock;
    if (!c || view.terminal || view.paused || !view.to_act || c.deadline_ms === null || c.deadline_ms === undefined) return;
    const token = view.token;
    R.poll = setTimeout(() => pollNow(token), Math.max(0, c.deadline_ms) + 200);
  }
  function pollNow(token) {
    if (token !== R.token) return;
    if (R.busy) { R.poll = setTimeout(() => pollNow(token), 250); return; }
    step(async () => { await presentAny(await rapi('state', { token })); });
  }
  // A view that may have no new frames (a poll, a resume): redraw the state, or play the new frames.
  async function presentAny(view) {
    if (view.paused) { showPaused(view); return; }
    hidePaused();
    if (view.choose) { if (!$('mix-choose')) await presentChoice(view); return; }
    if (view.frames.length) { await present(view); return; }
    R.view = hand = view;
    latestView = view;
    solverState.view = view;
    renderSolver();
    liveClocks(view);
    ring.turnName = view.terminal ? null : view.hero;
    if (view.terminal) { await finish(view); return; }
    prompt(view, act);
    schedulePoll(view);
  }
  function showPaused(view) {
    stopPoll();
    R.paused = true;
    document.body.classList.add('table-paused');
    $('pause-veil').hidden = false;
    $('actions').replaceChildren();
    $('your-card').textContent = 'hidden while the table is paused';
    status('Table paused.');
    setRead([]);
    R.view = hand = { ...view, terminal: false, to_act: false };
    ring.setClocks(null);
    ClockUI.track(view.clock);
    $('resume-table').focus({ preventScroll: true });
  }
  function hidePaused() {
    R.paused = false;
    document.body.classList.remove('table-paused');
    $('pause-veil').hidden = true;
  }
  if (window.ClockUI) {
    ClockUI.subscribe(what => {
      if (what === 'changed') { R.dirty = true; if (!hand || hand.terminal) sync(); syncStakes(); describe(); return; }
      if (!R.token || R.busy) return;
      step(async () => { await presentAny(await rapi(what, { token: R.token })); });
    });
  }

  function finishLines(view) {
    const summary = view.summary, pay = summary.payoffs, lines = [];
    const winners = Object.keys(pay).filter(name => pay[name] > 0);
    const who = name => (name === view.hero ? 'You' : name);
    const shows = name => summary.hands.find(h => h.name === name);
    if (!summary.showdown) {
      lines.push(`Everyone else folded to ${who(winners[0])}.`);
    } else {
      const parts = winners.map(name => {
        const shown = shows(name);
        const how = shown ? ' with ' + summary.pots.map((pot, i) => handText(shown.hands[i], pot)).join(' and ') : '';
        return `${who(name)} ${name === view.hero ? 'win' : 'wins'} ${money(pay[name])}${how}`;
      });
      lines.push(`Showdown: ${parts.join('; ')}.`);
    }
    const mine = shows(view.hero);
    if (mine && !winners.includes(view.hero)) {
      lines.push('Your hand: ' + summary.pots.map((pot, i) => (summary.pots.length > 1 ? pot.split(' (')[0] + ': ' : '') + handText(mine.hands[i], pot)).join(' · ') + '.');
    }
    if (view.mood_notes.length) lines.push(view.mood_notes.map(n => n.text + '.').join(' '));       // moods are shown only now
    return lines;
  }
  async function finish(view) {
    const pay = view.payoff;
    await pause(400);
    score.hands += 1;
    score.won += pay > 0 ? 1 : 0;
    score.net += pay;
    score.bb += pay / (view.rotation ? view.rotation.base : view.blinds[1]);       // a mix counts in units of its base stake
    renderScore();
    status(pay > 0 ? `You win ${chips(pay)}.` : pay < 0 ? `You lose ${chips(pay)}.` : 'You break even.');
    setRead(finishLines(view));
    between(view);
    if (R.tourney && window.Tourney) Tourney.after(view);
    if (window.PlayedUI) PlayedUI.finished(view);
    if (seatUI) seatUI.refresh();                              // the open seat panel shows its running stats
    const deal = $('deal');
    if (deal && !deal.disabled && !SeatUI.isOpen()) deal.focus({ preventScroll: true });
  }
  // The row after a hand: deal the next one, or rebuy first.
  function between(view) {
    const table = view.table;
    showDealButton('Deal next hand');
    const buttons = [];
    if (table.blocked) { $('deal').disabled = true; status(table.blocked, true); }
    if (table.can_rebuy) {
      const b = el('button', 'Rebuy now', 'secondary big');
      b.id = 'rebuy';
      b.type = 'button';
      b.title = 'Top your stack up to a full one (any bot with no chips rebuys too)';
      b.onclick = () => rebuy();
      buttons.push(b);
    }
    $('actions').append(...buttons);
  }
  function rebuy() {
    step(async () => {
      const out = await rapi('rebuy', { token: R.token });
      R.view.table = out.table;
      const mine = out.rebuys.find(r => r.name === R.view.hero);
      status(mine ? `You rebought ${money(mine.now)} (had ${money(mine.was)}).` : `${out.rebuys.map(r => r.name).join(', ')} rebought.`);
      restack(out.table);
      between(R.view);
      if (window.PlayedUI) PlayedUI.finished(R.view);
    });
  }
  // After a rebuy the seats show their new stacks (the hand's result stays on the table).
  function restack(table) {
    if (!R.last) return;
    const by = Object.fromEntries(table.seats.map(s => [s.seat, s.stack]));
    const frame = { ...R.last, players: R.last.players.map(p => ({ ...p, stack: by[p.seat], allin: false })) };
    ring.play.out = ring.play.out.map(o => ({ ...o, stack: by[o.seat] }));
    ring.show(frame, true);
  }

  // ---------- the seat buttons over the table ----------
  const seatUI = SeatUI.attach({
    canvas, name: 'Seats at the table',
    token: () => (R.shown === 'ring' && R.token ? R.token : null),
    count: () => (R.view ? R.view.table.size : R.size),
    seatsOf: layout => layout.seats.map(s => ({ seat: s.seat, hero: s.mine, rect: s.plate,
      text: `Seat ${s.seat + 1}, ${s.label.replace(' · ', ', ')}, ${money(Math.round(s.stack))} chips${s.clock ? `, clock ${s.clock.label.replace('!', 'low')}` : ''}` })),
    subscribe: fn => { ring.onLayout = fn; },
    select: seat => { ring.selected = seat; ring.draw(); },
    tuned: (seat, out, op) => {
      for (const [s, v] of Object.entries(out.seats || {})) ring.labels[Number(s)] = v.label;
      ring.draw();
      if (op === 'reset') remember(seat, null);
      else if (op === 'copy') for (const [s, v] of Object.entries(out.seats)) remember(Number(s), v.setup);
      else remember(seat, out.setup);
    },
    clocked: () => Boolean(R.view && R.view.clock),
    moved: out => {
      R.seat = out.pending_hero === null || out.pending_hero === undefined ? (R.view ? R.view.table.hero_seat : R.seat) : out.pending_hero;
      save();
      buildFields();
    },
  });

  // ---------- the opponent's seat at the heads-up table ----------
  if (window.SeatUI) {
    window.SeatUI.attach({
      canvas: $('table'), name: 'Seats at the heads-up table',
      token: () => (hand && hand.token && !$('table').hidden && !(variantInfo() || {}).research ? hand.token : null),
      count: () => 2,
      seatsOf: seats => [
        { seat: 1 - hand.seat, hero: false, rect: seats.opp, text: `Opponent, ${(seats.opp.text || '').replace(/\s+·\s+/, ', ')} chips` },
        { seat: hand.seat, hero: true, rect: seats.you, text: `You, ${(seats.you.text || '').replace(/^You\s+·\s+/, '')} chips` }],
      subscribe: fn => { table.onLayout = seats => { if (hand && hand.token) fn(seats); }; },
      select: seat => { table.selected = seat === null ? null : seat === hand.seat ? 'you' : 'opp'; table.draw(); },
      tuned: (seat, out, op) => {
        window.prefs.set(HEADS_SETUP, op === 'reset' || !out.setup || !out.setup.custom ? null : { base: out.setup.base, sliders: out.setup.sliders });
        table.oppLabel = out.setup && out.setup.custom ? 'Custom' : out.setup ? out.setup.style : table.oppLabel;
        table.draw();
      },
      moved: () => {},
    });
  }

  window.RingPlay = { beginTourney, active, summary, versus, deal, sync, load, invalidate, state: R, table: ring,
    pick: n => pickSize(n), supports: n => supports(variantKey, n), showHeadsUp: () => show('heads'), dealSpot, surface: () => (R.shown === 'ring' ? ring : null), seats: seatUI };
})();
