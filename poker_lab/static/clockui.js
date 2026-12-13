'use strict';
/* Chess-clock tables on the Play tab (the rule is in poker_lab/clock.py; the server is the authority).
   This file owns the Clock setting (Off / Bullet / Blitz / Rapid / Custom), the rules list under it, your big clock beside the
   action buttons, the optional tick sound and the pause veil. It only draws what the server says: the countdown is a picture of
   the deadline the server gave, and it never decides an outcome (a flag fall happens on the server, even with the page closed). */
(function () {
  const PREF = 'play.clock';
  const REDUCE = window.matchMedia('(prefers-reduced-motion: reduce)');
  const info = () => (typeof catalog !== 'undefined' && catalog && catalog.clock) || null;
  const S = { mode: 'off', bank_s: 300, increment_s: 5, snap_s: 5, cap: false, sound: false };
  const PRESET_TEXT = { bullet: 'Bullet: 2 min + 2 s per hand', blitz: 'Blitz: 5 min + 5 s per hand', rapid: 'Rapid: 15 min + 10 s per hand' };
  let view = null, at = 0, timer = null, lastBeep = -1, audio = null, listeners = [];

  function clockText(ms) {
    const t = Math.max(0, Math.round(ms));
    return t < 10000 ? `${Math.floor(t / 1000)}.${Math.floor((t % 1000) / 100)}` : `${Math.floor(t / 60000)}:${String(Math.floor(t / 1000) % 60).padStart(2, '0')}`;
  }
  function whole(input, low, high, fallback) {
    const v = input.value.trim() === '' ? NaN : Number(input.value);
    return Number.isInteger(v) && v >= low && v <= high ? v : fallback;
  }
  const valid = () => {
    const c = info();
    if (!c || S.mode === 'off') return '';
    if (!Number.isInteger(S.snap_s) || S.snap_s < c.snap_range[0] || S.snap_s > c.snap_range[1]) return `Snap time must be a whole number of seconds from ${c.snap_range[0]} to ${c.snap_range[1]}.`;
    if (S.mode === 'custom') {
      if (!Number.isInteger(S.bank_s) || S.bank_s < c.bank_range[0] || S.bank_s > c.bank_range[1]) return `The bank must be a whole number of seconds from ${c.bank_range[0]} to ${c.bank_range[1]}.`;
      if (!Number.isInteger(S.increment_s) || S.increment_s < c.increment_range[0] || S.increment_s > c.increment_range[1]) return `The increment must be a whole number of seconds from ${c.increment_range[0]} to ${c.increment_range[1]}.`;
    }
    return '';
  };

  // ---------- the setting ----------
  function save() { window.prefs.set(PREF, S); }
  function load() {
    const saved = window.prefs.get(PREF, null) || {};
    const modes = (info() ? info().modes : []).map(m => m.key);
    S.mode = modes.includes(saved.mode) ? saved.mode : 'off';
    for (const [key, lo, hi] of [['bank_s', 30, 7200], ['increment_s', 0, 60], ['snap_s', 2, 15]]) {
      S[key] = Number.isInteger(saved[key]) && saved[key] >= lo && saved[key] <= hi ? saved[key] : S[key];
    }
    S.cap = saved.cap === true;
    S.sound = saved.sound === true;
  }
  function describe() {
    const bad = valid();
    const about = $('clock-about');
    about.classList.toggle('error', Boolean(bad));
    if (bad) { about.textContent = bad; return; }
    const c = info();
    about.textContent = S.mode === 'off'
      ? 'No clock: take as long as you like. With a clock each player has one bank of time for the whole session, plus an increment at every deal; it runs only on your turn.'
      : `${S.mode === 'custom' ? `Custom: ${clockText(S.bank_s * 1000)} bank + ${S.increment_s} s per hand` : PRESET_TEXT[S.mode]}, snap time ${S.snap_s} s${S.cap ? ', bank capped at the start' : ''}. `
        + `Run out of time and you check if that is free, otherwise you fold; then you get only ${S.snap_s} s per decision until your clock has time again. The server keeps the time; ${c.grace_ms} ms of grace is allowed per decision. Bots have clocks too and can run out.`;
  }
  function rules() {
    const c = info(), body = $('clock-rules-body');
    if (!c || body.childElementCount) return;
    const list = (items, tag) => {
      const ul = el('ul');
      for (const text of items) {
        const li = el('li');
        if (tag) li.append(el('span', tag, 'tag-undecided'), ' ');
        li.append(text);
        ul.append(li);
      }
      return ul;
    };
    body.append(el('h4', 'Decided by the designer'), list(c.decided),
      el('h4', 'Not yet decided by the designer (the default used)'), list(c.undecided, 'not yet decided'),
      el('p', 'Nothing here says the rule is balanced; it is a rule to try.', 'fine'));
  }
  function build() {
    const c = info();
    const box = $('clock-fields');
    if (!c || !box) return;
    const select = $('clock-mode');
    if (!select.options.length) {
      for (const m of c.modes) select.append(new Option(PRESET_TEXT[m.key] || m.label, m.key));
      select.onchange = () => { S.mode = select.value; sync(); changed(); };
      $('clock-bank').addEventListener('input', () => { S.bank_s = whole($('clock-bank'), 30, 7200, NaN); sync(); changed(); });
      $('clock-inc').addEventListener('input', () => { S.increment_s = whole($('clock-inc'), 0, 60, NaN); sync(); changed(); });
      $('clock-snap').addEventListener('input', () => { S.snap_s = whole($('clock-snap'), 2, 15, NaN); sync(); changed(); });
      $('clock-cap').onchange = () => { S.cap = $('clock-cap').checked; sync(); changed(); };
      $('clock-sound').onchange = () => { S.sound = $('clock-sound').checked; save(); if (S.sound) beep(true); };
      $('pause-table').onclick = () => listeners.forEach(f => f('pause'));
      $('resume-table').onclick = () => listeners.forEach(f => f('resume'));
      rules();
    }
    sync();
  }
  function sync() {
    select().value = S.mode;
    $('clock-bank-label').hidden = S.mode !== 'custom';
    $('clock-inc-label').hidden = S.mode !== 'custom';
    $('clock-snap-label').hidden = S.mode === 'off';
    $('clock-cap').parentElement.hidden = S.mode === 'off';
    if (document.activeElement !== $('clock-bank')) $('clock-bank').value = Number.isInteger(S.bank_s) ? S.bank_s : '';
    if (document.activeElement !== $('clock-inc')) $('clock-inc').value = Number.isInteger(S.increment_s) ? S.increment_s : '';
    if (document.activeElement !== $('clock-snap')) $('clock-snap').value = Number.isInteger(S.snap_s) ? S.snap_s : '';
    $('clock-cap').checked = S.cap;
    $('clock-sound').checked = S.sound;
    describe();
  }
  const select = () => $('clock-mode');
  function changed() { save(); listeners.forEach(f => f('changed')); }
  // The clock section is for every PokerKit game and table size; for Kuhn and Leduc it is shown switched off, with the reason.
  function offer(show, note, disabled) {
    $('clock-fields').hidden = !show;
    if (!show) return;
    $('clock-mode').disabled = Boolean(disabled);
    if (note) { $('clock-about').textContent = note; $('clock-about').classList.remove('error'); }
    else describe();
  }
  const on = () => Boolean(info()) && S.mode !== 'off' && !$('clock-mode').disabled;
  function request() {
    if (!on()) return {};
    const out = { mode: S.mode, snap_s: S.snap_s, cap: S.cap };
    if (S.mode === 'custom') { out.bank_s = S.bank_s; out.increment_s = S.increment_s; }
    return { clock: out };
  }
  function label() { return on() ? (S.mode === 'custom' ? `Custom clock ${clockText(S.bank_s * 1000)} + ${S.increment_s} s` : PRESET_TEXT[S.mode].split(':')[0] + ' clock') : ''; }

  // ---------- your clock, beside the action buttons ----------
  function beep(test) {
    if (!S.sound && !test) return;
    try {
      audio = audio || new (window.AudioContext || window.webkitAudioContext)();
      const o = audio.createOscillator(), g = audio.createGain();
      o.frequency.value = 880; g.gain.value = 0.05;
      o.connect(g); g.connect(audio.destination);
      o.start(); o.stop(audio.currentTime + 0.06);
    } catch (e) { /* no audio here: the sound is only an extra */ }
  }
  function heroSeat() { return view ? view.seats.find(s => s.hero) : null; }
  function paint() {
    const bar = $('clock-bar');
    if (!view) { bar.hidden = true; return; }
    const seat = heroSeat();
    bar.hidden = false;
    const hero = $('hero-clock'), running = seat.active && !view.paused;
    let ms = seat.ms;
    if (running) ms = Math.max(0, seat.ms - (performance.now() - at));
    const snap = seat.snap;
    $('hero-clock-time').textContent = snap && !running ? clockText(view.rule.snap_s * 1000) : clockText(ms);
    $('hero-clock-label').textContent = snap ? 'Snap time' : 'Your clock';
    hero.classList.toggle('running', Boolean(running));
    hero.classList.toggle('paused', Boolean(view.paused));
    const low = !snap && ms < view.low_ms;
    hero.classList.toggle('low', low);
    hero.classList.toggle('snap', snap);
    const flag = $('hero-clock-flag');
    flag.hidden = !(low || snap);
    flag.textContent = snap ? 'SNAP' : 'LOW TIME';
    hero.dataset.ms = String(Math.round(ms));
    hero.dataset.state = view.paused ? 'paused' : snap ? 'snap' : low ? 'low' : running ? 'running' : 'idle';
    const sec = Math.ceil(ms / 1000);
    if (running && sec <= 10 && sec !== lastBeep && ms > 0) { lastBeep = sec; beep(); }
    if (!running) lastBeep = -1;
    $('pause-table').hidden = !(info() && info().pause_allowed) || !view.running;
    $('pause-table').disabled = Boolean(view.paused) || !view.running;
    if (window.RingPlay && window.RingPlay.table.clk) window.RingPlay.table.draw();
  }
  function tick() {
    paint();
    if (!view || view.paused || !(heroSeat() || {}).active) { clearInterval(timer); timer = null; }
  }
  function track(next) {
    view = next && next.seats ? next : null;
    at = performance.now();
    clearInterval(timer);
    timer = null;
    paint();
    if (view && !view.paused && (heroSeat() || {}).active) timer = setInterval(tick, REDUCE.matches ? 250 : 100);
  }
  // A clock block of a concept ({mode, bank_s, increment_s, snap_s, cap}) in words.
  const rule = c => (c.mode === 'custom' ? `Custom clock: ${clockText(c.bank_s * 1000)} bank + ${c.increment_s} s per hand` : PRESET_TEXT[c.mode] + ' (chess clock)')
    + `, snap time ${c.snap_s === undefined ? 5 : c.snap_s} s${c.cap ? ', bank capped' : ''}`;
  const clear = () => track(null);
  const subscribe = f => { listeners.push(f); };
  const current = () => view;
  const heroMs = () => { const s = heroSeat(); return s ? (s.active && !view.paused ? Math.max(0, s.ms - (performance.now() - at)) : s.ms) : null; };

  window.ClockUI = { rule, build, load, on, request, valid, offer, track, clear, subscribe, current, label, text: clockText, heroMs, settings: S };
})();
