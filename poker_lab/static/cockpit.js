'use strict';
/* The cockpit (docs/HUD_COCKPIT_SPEC.md): an instrument cluster at the top of My HUD, drawn as inline SVG with createElementNS, no library.
   Every needle shows a number that /api/hud/cockpit counted from the stored hands, drills and time, with its unit, what it covers and how many
   hands it is made of. Nothing here rates skill, form or mood. Text is set with textContent only; colours come from classes in cockpit.css (no style
   attributes), geometry from SVG attributes; the odometer reels move with element.style, which the CSP allows. */
(function () {
  const host = document.getElementById('hud-cockpit');
  if (!host) return;
  const NS = 'http://www.w3.org/2000/svg';
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const REDUCED = window.matchMedia('(prefers-reduced-motion: reduce)');
  const S = { range: prefs.get('hud.range', '7d'), from: '', to: '', game: prefs.get('hud.cockpit.game', ''), out: null, busy: 0, opened: false,
    last: {}, tables: {}, ui: null };
  const RESTING = { a0: -135, a1: 135 };

  // ---------------------------------------------------------------- small helpers
  const mk = (tag, text, cls, parent) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; if (parent) parent.append(e); return e; };
  const sv = (tag, attrs, parent, text) => {
    const e = document.createElementNS(NS, tag);
    for (const k in attrs || {}) e.setAttribute(k, attrs[k]);
    if (text !== undefined) e.textContent = text;
    if (parent) parent.append(e);
    return e;
  };
  const r2 = v => Math.round(v * 100) / 100;
  const MINUS = '−';
  const num = (v, d = 0) => { if (v === null || v === undefined) return 'n/a'; const t = String(Math.round(Math.abs(v) * 10 ** d) / 10 ** d); return (v < 0 ? MINUS : '') + t; };
  const signed = (v, d = 0) => (v === null || v === undefined ? 'n/a' : (v > 0 ? '+' : '') + num(v, d));
  const group = n => Number(n).toLocaleString('en-US');
  const dur = s => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return h ? `${h}h ${String(m).padStart(2, '0')}m` : m ? `${m}m` : `${s}s`; };
  const plural = (n, w) => `${group(n)} ${w}${n === 1 ? '' : 's'}`;
  const ease = t => 1 - Math.pow(1 - t, 3);
  const polar = (cx, cy, r, deg) => { const a = deg * Math.PI / 180; return [cx + r * Math.sin(a), cy - r * Math.cos(a)]; };
  const arc = (cx, cy, r, a0, a1) => {
    const [x0, y0] = polar(cx, cy, r, a0), [x1, y1] = polar(cx, cy, r, a1);
    return `M ${r2(x0)} ${r2(y0)} A ${r} ${r} 0 ${Math.abs(a1 - a0) > 180 ? 1 : 0} 1 ${r2(x1)} ${r2(y1)}`;
  };
  const angleOf = (v, sc, a0, a1) => a0 + (a1 - a0) * Math.max(-0.04, Math.min(1.04, (v - sc.min) / (sc.max - sc.min)));
  const fraction = (v, sc) => Math.max(0, Math.min(1, (v - sc.min) / (sc.max - sc.min)));
  const mantissaOk = x => [1, 2, 2.5, 5].some(m => Math.abs(x / 10 ** Math.floor(Math.log10(x)) - m) < 1e-9);
  const minorCount = major => [5, 4, 2].find(n => mantissaOk(major / n)) || 1;
  const onTick = (v, major) => Math.abs(v / major - Math.round(v / major)) < 1e-6;

  // ---------------------------------------------------------------- the dial: face, tick ring with numerals, bands, needle with a hub
  /* box: the viewBox side; the dial is centred in it. Returns {svg, c, face r}. */
  function newDial(box, cls) {
    const svg = sv('svg', { viewBox: `0 0 ${box} ${box}`, class: 'ck-svg ' + cls, focusable: 'false', 'aria-hidden': 'true' });
    return { svg, c: box / 2, box };
  }
  function faceOf(d, r) {
    sv('circle', { cx: d.c, cy: d.c, r: r + 4, class: 'ck-bezel' }, d.svg);
    sv('circle', { cx: d.c, cy: d.c, r, class: 'ck-face' }, d.svg);
    if (r > 100) sv('circle', { cx: d.c, cy: d.c, r: r - 3.5, class: 'ck-inner' }, d.svg);
  }
  /* The tick ring. opts: r (outer radius of the ticks), major / minor lengths, numerals radius, label(v) text, a0/a1, every (draw a numeral every n majors). */
  function ticks(d, sc, o) {
    const g = sv('g', { class: 'ck-ticks' }, d.svg), nm = o.minors || minorCount(sc.major), step = sc.major / nm;
    const count = Math.round((sc.max - sc.min) / step);
    for (let i = 0; i <= count; i++) {
      const v = sc.min + i * step, big = onTick(v - sc.min, sc.major), a = angleOf(v, sc, o.a0, o.a1);
      const [x0, y0] = polar(d.c, d.c, o.r, a), [x1, y1] = polar(d.c, d.c, o.r - (big ? o.major : o.minor), a);
      sv('line', { x1: r2(x0), y1: r2(y0), x2: r2(x1), y2: r2(y1), class: big ? 'ck-tick ck-tick-major' : 'ck-tick' }, g);
    }
    if (o.numerals === false) return;
    const labels = sv('g', { class: 'ck-numerals' }, d.svg);
    let k = 0;
    for (let v = sc.min; v <= sc.max + 1e-6; v += sc.major, k++) {
      if (o.every && k % o.every) continue;
      if (o.show && !o.show(v)) continue;
      const [x, y] = polar(d.c, d.c, o.numR, angleOf(v, sc, o.a0, o.a1));
      sv('text', { x: r2(x), y: r2(y), class: 'ck-num' + (Math.abs(v) < 1e-9 && sc.min < 0 ? ' ck-num-zero' : ''), 'text-anchor': 'middle', 'dominant-baseline': 'central' }, labels, (o.label || (t => num(t)))(v));
    }
  }
  /* The needle: a tapered blade with a tail, rotated about the hub with a transform attribute. `hollow` draws an outline, for a thin sample. */
  function needle(d, len, hollow, hubR) {
    const g = sv('g', { class: 'ck-needle' + (hollow ? ' ck-hollow' : '') }, d.svg);
    const w = Math.max(2.2, len / 28);
    sv('path', { d: `M 0 ${-len} L ${w} 0 L ${w * 0.6} ${len * 0.2} L ${-w * 0.6} ${len * 0.2} L ${-w} 0 Z`, class: 'ck-blade' }, g);
    sv('circle', { cx: 0, cy: 0, r: hubR, class: 'ck-hub' }, g);
    sv('circle', { cx: 0, cy: 0, r: hubR * 0.36, class: 'ck-hub-dot' }, g);
    return g;
  }
  const place = (g, d, deg) => g.setAttribute('transform', `translate(${d.c} ${d.c}) rotate(${r2(deg)})`);
  /* Move a needle: from where it was last shown (or from rest on the first open) to its value, eased. No animation under reduced motion. */
  function swing(key, g, d, from, to, ms, onFrame) {
    const put = deg => { place(g, d, deg); if (onFrame) onFrame(deg); };
    if (REDUCED.matches || !ms || Math.abs(to - from) < 0.05) { put(to); return; }
    put(from);
    const t0 = performance.now();
    const step = now => {
      const k = Math.min(1, (now - t0) / ms);
      put(from + (to - from) * ease(k));
      if (k < 1 && g.isConnected) requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  }
  const text = (d, x, y, cls, t, anchor) => sv('text', { x, y, class: cls, 'text-anchor': anchor || 'middle' }, d.svg, t);

  // ---------------------------------------------------------------- one instrument slot: a focusable picture plus its HTML caption
  function slot(key, cls) {
    const el = mk('div', undefined, 'ck-unit ' + cls);
    const pic = mk('div', undefined, 'ck-pic', el);
    pic.setAttribute('role', 'img'); pic.tabIndex = 0;
    const cap = mk('div', undefined, 'ck-cap', el);
    return { key, el, pic, cap };
  }
  function show(s, d, label) { s.pic.replaceChildren(d.svg); s.pic.setAttribute('aria-label', label); }
  function how(cap, definition) {
    const det = mk('details', undefined, 'ck-how', cap);
    mk('summary', 'How counted', undefined, det);
    mk('p', definition, 'fine', det);
  }

  // ---------------------------------------------------------------- tachometer
  function buildTach(s, o, first) {
    const t = o.tach, d = newDial(320, 'ck-tach-svg'), sc = t.scale, a0 = RESTING.a0, a1 = RESTING.a1;
    faceOf(d, 152);
    sv('path', { d: arc(d.c, d.c, 140, a0, a1), class: 'ck-track' }, d.svg);
    if (t.red_from !== null && t.red_from < sc.max) sv('path', { d: arc(d.c, d.c, 140, angleOf(t.red_from, sc, a0, a1), a1), class: 'ck-redband' }, d.svg);
    ticks(d, sc, { r: 130, major: 13, minor: 6, numR: 100, a0, a1, label: v => num(v) });
    if (t.peak) {
      const a = angleOf(t.peak.pace, sc, a0, a1), [x0, y0] = polar(d.c, d.c, 117, a), [x1, y1] = polar(d.c, d.c, 148, a);
      sv('line', { x1: r2(x0), y1: r2(y0), x2: r2(x1), y2: r2(y1), class: 'ck-peak' }, d.svg);
    }
    const hasPace = t.pace !== null;
    const n = needle(d, 118, t.thin || !hasPace, 12);
    text(d, d.c, 108, 'ck-name', 'Pace');                 // lettering goes on after the needle, with a halo, so a needle passing over it never cuts a word in half
    text(d, d.c, 124, 'ck-sub', 'hands per hour');
    text(d, d.c, 218, 'ck-value', hasPace ? num(t.pace) : (o.empty ? '0' : MINUS + ' ' + MINUS));
    text(d, d.c, 266, 'ck-foot', t.hands ? `${plural(t.hands, 'hand')} · ${dur(t.table_seconds)} at the table` : 'no hands in this range');
    if (t.thin && t.hands) text(d, d.c, 283, 'ck-foot ck-foot-note', hasPace ? 'too few hands to mean much' : 'needs hands in a row');
    const target = angleOf(hasPace ? t.pace : sc.min, sc, a0, a1);
    swing('tach', n, d, first ? a0 : (S.last.tach ?? a0), target, first ? 900 : 450);
    S.last.tach = target;
    const label = `Pace: ${hasPace ? num(t.pace) + ' hands per hour of table time' : 'no pace yet'}, from ${plural(t.hands, 'hand')} and ${dur(t.table_seconds)} at the table over ${t.stretches} stretch${t.stretches === 1 ? '' : 'es'} of play`
      + `${t.thin && t.hands ? '. Too few hands to mean much' : ''}${t.peak ? `. Best session ${num(t.peak.pace)}` : ''}${t.red_from !== null ? `. Red band from ${num(t.red_from)}, your own 90th-percentile session pace` : ''}.`;
    show(s, d, label);
    s.cap.replaceChildren();
    mk('p', t.peak ? `Marker: your best session in this range, ${num(t.peak.pace)} an hour over ${plural(t.peak.hands, 'hand')}.` : 'No session in this range has enough hands for a best-session marker.', 'fine ck-line', s.cap);
    mk('p', t.red_from !== null ? `Red band: from ${num(t.red_from)}, your own 90th-percentile session pace over ${plural(t.red_sessions, 'session')}.`
      : `Red band: appears with ${t.red_minimum} sessions of your own (${plural(t.red_sessions, 'session')} so far).`, 'fine ck-line', s.cap);
    how(s.cap, t.definition);
  }

  // ---------------------------------------------------------------- speedometer
  function buildSpeedo(s, o, first) {
    const v = o.speedo, d = newDial(320, 'ck-speedo-svg'), sc = v.scale, a0 = RESTING.a0, a1 = RESTING.a1;
    faceOf(d, 152);
    sv('path', { d: arc(d.c, d.c, 140, a0, a1), class: 'ck-track' }, d.svg);
    if (v.low !== null && v.high !== null) {
      const lo = Math.max(sc.min, v.low), hi = Math.min(sc.max, v.high);
      if (hi > lo) sv('path', { d: arc(d.c, d.c, 138, angleOf(lo, sc, a0, a1), angleOf(hi, sc, a0, a1)), class: 'ck-spread' }, d.svg);
    }
    ticks(d, sc, { r: 130, major: 13, minor: 6, numR: 95, a0, a1, label: t => (t > 0 ? '+' : '') + num(t), every: Math.round((sc.max - sc.min) / sc.major) > 8 ? 2 : 1 });
    const has = v.per_100 !== null;
    const n = needle(d, 118, v.thin || !has, 12);
    text(d, d.c, 108, 'ck-name', 'Result rate');
    text(d, d.c, 124, 'ck-sub', `${v.unit} per 100 hands`);
    text(d, d.c, 218, 'ck-value' + (has && String(signed(v.per_100)).length > 5 ? ' ck-value-long' : ''), has ? signed(v.per_100) : (o.empty ? '0' : MINUS + ' ' + MINUS));
    text(d, d.c, 266, 'ck-foot', v.hands ? `${plural(v.hands, 'hand')} · ${v.name}` : (v.game ? `no ${v.name} hands in this range` : 'no hands in this range'));
    if (v.hands && v.thin) text(d, d.c, 283, 'ck-foot ck-foot-note', 'too few hands to mean much');
    const rest = angleOf(0, sc, a0, a1), target = angleOf(has ? v.per_100 : 0, sc, a0, a1);
    swing('speedo', n, d, first ? rest : (S.last.speedo ?? rest), target, first ? 900 : 450);
    S.last.speedo = target;
    const label = `Result rate: ${has ? signed(v.per_100) + ' ' + v.unit + ' per 100 hands' : 'no result yet'} in ${v.name || 'no game'}, over ${plural(v.hands, 'hand')}`
      + `${has && v.se !== null ? `, give or take ${num(v.se, 1)} (one standard error)` : ''}${v.hands && v.thin ? '. Too few hands to mean much' : ''}.`;
    show(s, d, label);
    s.cap.replaceChildren();
    mk('p', has ? `${plural(v.hands, 'hand')} of ${v.name}. Shaded arc: one standard error either side, ${signed(v.low, 1)} to ${signed(v.high, 1)} ${v.unit}/100.`
      : 'No counted hands of this game in this range, so there is no rate to show.', 'fine ck-line', s.cap);
    how(s.cap, v.definition);
  }


  // ---------------------------------------------------------------- the small gauges: fuel, boost, temperature
  const SMALL = { a0: -120, a1: 120, face: 75 };
  /* o: name, sc (scale), from (value the fill starts at), value (null at rest), ticks options, extras(d), main, unit, foot, hollow, label, key. */
  function buildSmall(s, o, first) {
    const d = newDial(160, 'ck-small-svg'), { a0, a1 } = SMALL, sc = o.sc;
    faceOf(d, SMALL.face);
    sv('path', { d: arc(d.c, d.c, 68.5, a0, a1), class: 'ck-track' }, d.svg);
    const fill = sv('path', { d: '', class: 'ck-fill' }, d.svg);
    ticks(d, sc, { r: 63, major: 7, minor: 3.5, numR: 48, a0, a1, minors: o.minors, label: o.numeral, show: o.show });
    if (o.extras) o.extras(d, sc);
    const n = needle(d, 52, o.hollow, 7);
    text(d, d.c, 52, 'ck-name ck-name-s', o.name);
    text(d, d.c, 117, 'ck-value ck-value-s' + (o.main.length > 4 ? ' ck-value-sl' : ''), o.main);
    text(d, d.c, 130, 'ck-sub ck-sub-s', o.unit);
    if (o.foot) text(d, d.c, 142, 'ck-foot ck-foot-s', o.foot);
    const rest = angleOf(o.rest === undefined ? sc.min : o.rest, sc, a0, a1);
    const target = o.value === null ? rest : angleOf(o.value, sc, a0, a1);
    const startAt = o.from === undefined ? sc.min : o.from, a = angleOf(startAt, sc, a0, a1);
    const paint = deg => { fill.setAttribute('d', Math.abs(deg - a) < 0.3 ? '' : deg > a ? arc(d.c, d.c, 68.5, a, deg) : arc(d.c, d.c, 68.5, deg, a)); };
    swing(o.key, n, d, first ? rest : (S.last[o.key] ?? rest), target, first ? 900 : 450, paint);
    S.last[o.key] = target;
    show(s, d, o.label);
    s.cap.replaceChildren();
    for (const line of o.lines) mk('p', line, 'fine ck-line', s.cap);
    how(s.cap, o.definition);
  }
  const minutesText = m => (m === null || m === undefined ? 'n/a' : m >= 100 ? String(Math.round(m)) : String(Math.round(m * 10) / 10));

  function buildFuel(s, o, first) {
    const f = o.fuel, ref = f.reference, full = Math.max(1, ref.minutes), frac = f.minutes / full;
    const sc = { min: 0, max: 1, major: 0.25 };
    const refText = ref.kind === 'goal' ? `your goal of ${minutesText(ref.minutes)} minutes a day` : ref.kind === 'average' ? `your usual day, ${minutesText(ref.minutes)} minutes (the average of the previous 7 days)` : 'no earlier days to compare yet, so the full mark is a 30-minute day';
    buildSmall(s, { key: 'fuel', name: 'Study today', sc, minors: 2, value: Math.min(1, frac), numeral: v => (v === 0 ? 'E' : v === 1 ? 'F' : v === 0.5 ? '½' : ''), show: v => [0, 0.5, 1].some(x => Math.abs(x - v) < 1e-6),
      main: f.tracking ? minutesText(f.minutes) : 'off', unit: f.tracking ? 'minutes' : 'time tracking is off', foot: f.tracking ? (ref.kind === 'goal' ? `of ${minutesText(ref.minutes)} goal` : ref.kind === 'average' ? `usual ${minutesText(ref.minutes)}` : '') : '',
      label: f.tracking ? `Fuel: ${minutesText(f.minutes)} minutes of study today, against ${refText}.` : 'Fuel: time tracking is off, so no study time is counted.', hollow: !f.tracking,
      lines: [f.tracking ? (ref.kind === 'goal' ? `Against your ${minutesText(ref.minutes)}-minute goal` : ref.kind === 'average' ? 'vs your usual day' : 'No earlier days yet') : 'Time tracking is off'], definition: f.definition }, first);
  }
  function buildBoost(s, o, first) {
    const b = o.boost, has = b.accuracy !== null, sc = { min: 0, max: 100, major: 25 }, prev = b.previous;
    const before = prev ? (prev.accuracy === null ? `no drill answers in ${prev.label}` : `${num(prev.accuracy, 1)}% over ${plural(prev.answers, 'answer')} in ${prev.label}`) : 'no earlier period to compare for all time';
    buildSmall(s, { key: 'boost', name: 'Drill accuracy', sc, minors: 5, value: has ? b.accuracy : null, numeral: v => num(v), show: v => v === 0 || v === 50 || v === 100,
      main: has ? num(b.accuracy) : MINUS + ' ' + MINUS, unit: has ? '% correct' : 'no answers', foot: b.answers ? plural(b.answers, 'answer') : '', hollow: b.thin || !has,
      extras: (d, scale) => {
        if (!prev || prev.accuracy === null) return;
        const ang = angleOf(prev.accuracy, scale, SMALL.a0, SMALL.a1), [x0, y0] = polar(d.c, d.c, 56, ang), [x1, y1] = polar(d.c, d.c, 74, ang);
        sv('line', { x1: r2(x0), y1: r2(y0), x2: r2(x1), y2: r2(y1), class: 'ck-peak' }, d.svg);
      },
      label: `Boost: ${has ? num(b.accuracy, 1) + ' percent of ' + plural(b.answers, 'drill answer') + ' correct' : 'no drill answers in this range'}${b.thin && has ? ', too few answers to mean much' : ''}. Your previous period: ${before}.`,
      lines: [!has ? 'No drill answers in this range' : b.thin ? 'Too few answers to mean much' : '', prev && prev.accuracy !== null ? `Marker: before, ${num(prev.accuracy)}% (${plural(prev.answers, 'answer')})` : 'No earlier period to compare'].filter(Boolean), definition: b.definition }, first);
  }
  function buildTemp(s, o, first) {
    const t = o.temperature, has = t.net !== null, sc = t.scale;
    buildSmall(s, { key: 'temp', name: 'Recent results', sc, from: 0, rest: 0, value: has ? t.net : null, numeral: v => (v > 0 ? '+' : '') + num(v), show: v => Math.abs(v) < 1e-9 || Math.abs(Math.abs(v) - sc.max) < 1e-6,
      main: has ? signed(t.net) : MINUS + ' ' + MINUS, unit: has ? t.unit : 'no hands', foot: has ? `last ${t.hands} of ${t.of} hands` : '', hollow: !has || t.hands < t.of,
      extras: d => { for (const [ang, ch] of [[-104, 'C'], [104, 'H']]) { const [x, y] = polar(d.c, d.c, 33, ang); sv('text', { x: r2(x), y: r2(y), class: 'ck-num ck-num-s', 'text-anchor': 'middle', 'dominant-baseline': 'central' }, d.svg, ch); } },
      label: `Recent results: ${has ? signed(t.net, 1) + ' ' + t.unit + ' over the last ' + plural(t.hands, 'hand') + ' of ' + o.speedo.name : 'no hands of this game in this range'}.`,
      lines: [has ? `${o.speedo.name}${t.hands < t.of ? `, only ${t.hands} hands here` : ''}` : 'No hands of this game here'], definition: t.definition }, first);
  }

  // ---------------------------------------------------------------- gear: the streak of active days, six shift segments
  function buildGear(s, o, first) {
    const g = o.gear, d = newDial(160, 'ck-gear-svg');
    faceOf(d, 75);
    const lit = Math.min(6, g.streak), span = 260 / 6;
    for (let i = 0; i < 6; i++) {
      const a = -130 + i * span;
      sv('path', { d: arc(d.c, d.c, 66, a + 2.5, a + span - 2.5), class: 'ck-seg' + (i < lit ? ' ck-seg-on' : '') }, d.svg);
    }
    text(d, d.c, 46, 'ck-name ck-name-s', 'Gear');
    text(d, d.c, 98, 'ck-gear' + (g.gear.length > 1 ? ' ck-gear-wide' : ''), g.gear);
    text(d, d.c, 116, 'ck-sub ck-sub-s', g.streak ? `${g.streak} day${g.streak === 1 ? '' : 's'} in a row` : 'no streak today');
    text(d, d.c, 129, 'ck-foot ck-foot-s', `longest ${g.longest} day${g.longest === 1 ? '' : 's'}`);
    const label = `Gear ${g.gear === 'N' ? 'neutral' : g.gear}: ${g.streak} active day${g.streak === 1 ? '' : 's'} in a row. Longest streak ${g.longest} day${g.longest === 1 ? '' : 's'}.`;
    show(s, d, label);
    s.cap.replaceChildren();
    mk('p', 'Active days in a row', 'fine ck-line', s.cap);
    how(s.cap, g.definition);
  }

  // ---------------------------------------------------------------- odometer: rolling digits for all-time hands, a trip meter for the range
  function reels(value, digits, small) {
    const wrap = mk('span', undefined, 'ck-wheels' + (small ? ' ck-wheels-s' : ''));
    const text = String(Math.max(0, value)).padStart(digits, '0'), spans = [];
    for (let i = 0; i < text.length; i++) {
      const w = mk('span', undefined, 'ck-wheel', wrap), reel = mk('span', undefined, 'ck-reel', w);
      for (let n = 0; n < 10; n++) mk('span', String(n), 'ck-digit', reel);
      spans.push([reel, Number(text[i]), text.length - 1 - i]);
    }
    return { wrap, set(first) {
      for (const [reel, digit, place] of spans) {
        reel.style.transitionDelay = REDUCED.matches ? '0s' : `${place * 40}ms`;
        reel.style.transform = `translateY(${-digit * 10}%)`;
      }
    } };
  }
  function buildOdo(o, first) {
    const od = o.odometer, el = S.ui.odo;
    const aria = `Hands counted: ${group(od.all_time)} all time. Trip meter: ${group(od.trip)} in ${od.trip_label.toLowerCase()}.`;
    el.setAttribute('aria-label', aria);
    const keep = el.firstChild && S.ui.odoReels;
    if (!keep) {
      el.replaceChildren();
      const a = mk('div', undefined, 'ck-odo-block', el), b = mk('div', undefined, 'ck-odo-block ck-odo-trip', el);
      mk('span', 'Hands, all time', 'ck-odo-label', a);
      const all = reels(od.all_time, Math.max(6, String(od.all_time).length), false); a.append(all.wrap);
      S.ui.odoTrip = mk('span', '', 'ck-odo-label', b);
      const trip = reels(od.trip, Math.max(5, String(od.trip).length), true); b.append(trip.wrap);
      S.ui.odoReels = [all, trip];
    }
    S.ui.odoTrip.textContent = `Trip: ${od.trip_label.toLowerCase()}`;
    const [all, trip] = S.ui.odoReels, digitsNow = String(od.all_time).length;
    if (digitsNow > all.wrap.children.length || String(od.trip).length > trip.wrap.children.length) { S.ui.odoReels = null; el.replaceChildren(); return buildOdo(o, first); }
    const set = () => { all.set(); trip.set(); };
    if (first && !REDUCED.matches) requestAnimationFrame(() => requestAnimationFrame(set)); else set();
  }

  // ---------------------------------------------------------------- lamps: lit only for a fact that needs attention; unlit ones keep their label
  function buildLamps(o, first) {
    const ul = S.ui.lamps;
    ul.replaceChildren();
    const items = [];
    for (const l of o.lamps) {
      const li = mk('li', undefined, undefined, ul), a = mk('a', undefined, 'ck-lamp' + (l.lit ? ' lit' : ''), li);
      a.href = l.href;
      mk('span', undefined, 'ck-bulb', a); mk('span', l.label, 'ck-lamp-label', a);
      a.setAttribute('aria-label', `${l.lit ? 'Lit' : 'Off'}: ${l.label}. ${l.why}`);
      a.title = l.why;
      if (l.target) a.addEventListener('click', e => {
        const t = document.getElementById(l.target);
        if (!t) return;
        e.preventDefault();
        t.scrollIntoView({ block: 'start', behavior: REDUCED.matches ? 'auto' : 'smooth' });
        const h = t.querySelector('h2'); if (h) { h.tabIndex = -1; h.focus({ preventScroll: true }); }
      });
      items.push(a);
    }
    if (first && !REDUCED.matches) {                      // the bulb check: each lamp lights in turn, then shows its real state
      items.forEach((a, i) => { setTimeout(() => a.classList.add('check'), 60 + i * 90); setTimeout(() => a.classList.remove('check'), 60 + i * 90 + 520); });
    }
  }


  // ---------------------------------------------------------------- lap times: the last sessions, newest first
  const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'], DOW = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const whenText = iso => { const t = new Date(iso); if (isNaN(t)) return iso; return `${DOW[t.getDay()]} ${t.getDate()} ${MON[t.getMonth()]}, ${String(t.getHours()).padStart(2, '0')}:${String(t.getMinutes()).padStart(2, '0')}`; };
  const openSession = lap => { location.hash = '#hands'; if (window.PlayedHands && window.PlayedHands.show) window.PlayedHands.show(lap.session); };
  function buildLaps(o, first) {
    const box = S.ui.laps, laps = o.laps;
    box.replaceChildren();
    const head = mk('div', undefined, 'ck-laps-head', box);
    mk('h3', 'Lap times', 'ck-h3', head);
    mk('p', laps.length ? 'Your last sessions at the tables, newest first. Pace is hands per hour of table time; the net is in that game’s own unit. Open a lap to see its hands.'
      : (o.empty ? 'Deal a hand on the Play tab and its session appears here as a lap.' : 'No sessions at the tables yet; practice and Design hands have no lap time.'), 'fine ck-laps-note', head);
    if (!laps.length) return;
    const top = Math.max(1, ...laps.map(l => l.pace || 0));
    const hdr = mk('div', undefined, 'ck-lap ck-lap-head', box); hdr.setAttribute('aria-hidden', 'true');
    for (const [c, t] of [['n', 'Lap'], ['when', 'Finished'], ['game', 'Game'], ['hands', 'Hands'], ['time', 'Table time'], ['pace', 'Pace per hour'], ['net', 'Net result']]) mk('span', t, 'ck-c-' + c, hdr);
    const list = mk('ol', undefined, 'ck-laplist', box);
    laps.forEach((l, i) => {
      const li = mk('li', undefined, undefined, list), b = mk('button', undefined, 'ck-lap' + (l.fastest ? ' fastest' : '') + (l.best ? ' best' : ''), li);
      b.type = 'button';
      const netText = l.net === null ? (l.tournament ? 'tournament chips' : 'n/a') : `${signed(l.net, 1)} ${l.unit}`;
      const paceText = l.pace === null ? 'n/a' : num(l.pace);
      mk('span', String(i + 1), 'ck-c-n', b);
      mk('span', whenText(l.ended), 'ck-c-when', b);
      const g = mk('span', l.name + (l.games > 1 ? ` +${l.games - 1}` : ''), 'ck-c-game', b);
      if (l.fastest) mk('span', 'fastest pace', 'ck-flag ck-flag-fast', g);
      if (l.best) mk('span', 'best result', 'ck-flag ck-flag-best', g);
      mk('span', group(l.hands), 'ck-c-hands', b);
      mk('span', l.table_seconds ? dur(l.table_seconds) : 'n/a', 'ck-c-time', b);
      const p = mk('span', undefined, 'ck-c-pace', b);
      mk('span', paceText, 'ck-pacenum', p);
      const bar = mk('span', undefined, 'ck-pacebar', p); bar.setAttribute('aria-hidden', 'true');
      const fill = mk('span', undefined, 'ck-pacefill', bar); fill.style.width = `${Math.round(100 * (l.pace || 0) / top)}%`;
      mk('span', netText, 'ck-c-net' + (l.net !== null && l.net < 0 ? ' neg' : ''), b);
      b.setAttribute('aria-label', `Lap ${i + 1}, finished ${whenText(l.ended)}: ${l.name}${l.games > 1 ? ` and ${l.games - 1} more game${l.games > 2 ? 's' : ''}` : ''}, ${plural(l.hands, 'hand')}, ${l.table_seconds ? dur(l.table_seconds) + ' at the table' : 'no table time'}, `
        + `pace ${l.pace === null ? 'not available' : num(l.pace) + ' hands per hour'}, net ${netText}${l.games > 1 ? ' (main game only)' : ''}${l.fastest ? '. Fastest pace of these laps' : ''}${l.best ? '. Best result of these laps in this unit' : ''}. Open this session’s hands.`);
      b.onclick = () => openSession(l);
    });
    mk('p', 'A lap with several games shows its most-played game’s result only. Fastest pace and best result are marked among the laps shown; results are compared only within one unit, and only a positive best is marked.', 'fine ck-laps-note', box);
  }

  // ---------------------------------------------------------------- graphs: cumulative net, hands per day, active minutes per day
  const niceTicks = (lo, hi, want) => {
    const raw = (hi - lo) / Math.max(1, want), p = 10 ** Math.floor(Math.log10(raw || 1)), f = raw / p;
    const step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p, out = [];
    for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + 1e-9; v += step) out.push(Math.round(v * 1e6) / 1e6);
    return out;
  };
  const shortDay = iso => { const [y, m, dd] = iso.split('-').map(Number); return `${dd} ${MON[m - 1]}`; };
  const longDay = iso => { const [y, m, dd] = iso.split('-').map(Number); return `${DOW[new Date(y, m - 1, dd).getDay()]} ${dd} ${MON[m - 1]}`; };

  /* A graph card: title, the picture (redrawn at its own width), a readout line, a "show as table" toggle for the same data. */
  function graphCard(parent, key, title, cls) {
    const fig = mk('figure', undefined, 'ck-graph ' + cls, parent);
    const head = mk('div', undefined, 'ck-graph-head', fig);
    mk('h3', title, 'ck-h3', head);
    const toggle = mk('button', 'Show as table', 'secondary small ck-toggle', head); toggle.type = 'button'; toggle.setAttribute('aria-pressed', 'false');
    const pic = mk('div', undefined, 'ck-gpic', fig); pic.tabIndex = 0; pic.setAttribute('role', 'img');
    const tbl = mk('div', undefined, 'ck-gtable', fig); tbl.hidden = true;
    const read = mk('p', '', 'fine ck-readout', fig); read.setAttribute('aria-live', 'polite');
    const cap = mk('p', '', 'fine ck-gcap', fig);
    const card = { key, fig, pic, tbl, read, cap, toggle, data: null, draw: null, table: null, at: -1, step: null };
    toggle.onclick = () => {
      const on = toggle.getAttribute('aria-pressed') !== 'true';
      S.tables[key] = on;
      toggle.setAttribute('aria-pressed', String(on)); toggle.textContent = on ? 'Show as chart' : 'Show as table';
      pic.hidden = on; tbl.hidden = !on; read.hidden = on;
      if (on && card.table) card.table();
    };
    if (S.tables[key]) { toggle.setAttribute('aria-pressed', 'true'); toggle.textContent = 'Show as chart'; pic.hidden = true; tbl.hidden = false; read.hidden = true; }
    new ResizeObserver(() => { if (card.draw && card.fig.isConnected && Math.abs(pic.clientWidth - (card.w || 0)) > 1) card.draw(); }).observe(pic);
    pic.addEventListener('keydown', e => {
      if (!card.count) return;
      const k = e.key, last = card.count - 1;
      let to = card.at < 0 ? (k === 'ArrowLeft' || k === 'End' ? last : 0) : card.at;
      if (k === 'ArrowRight') to = Math.min(last, card.at < 0 ? 0 : card.at + 1); else if (k === 'ArrowLeft') to = Math.max(0, card.at < 0 ? last : card.at - 1);
      else if (k === 'Home') to = 0; else if (k === 'End') to = last; else return;
      e.preventDefault(); card.mark(to);
    });
    pic.addEventListener('pointermove', e => {
      if (!card.count || !card.xs) return;
      const rect = pic.getBoundingClientRect(), x = e.clientX - rect.left;
      let best = 0; for (let i = 1; i < card.xs.length; i++) if (Math.abs(card.xs[i] - x) < Math.abs(card.xs[best] - x)) best = i;
      card.mark(best);
    });
    pic.addEventListener('pointerleave', () => card.mark(-1));
    pic.addEventListener('blur', () => card.mark(-1));
    return card;
  }
  function gTable(card, head, rows) {
    const wrap = mk('div', undefined, 'hud-wrap');
    const t = mk('table', undefined, 'hud-table', wrap), th = mk('tr', undefined, undefined, mk('thead', undefined, undefined, t));
    head.forEach((h, i) => mk('th', h, i ? 'num' : '', th));
    const tb = mk('tbody', undefined, undefined, t);
    for (const r of rows) { const tr = mk('tr', undefined, undefined, tb); r.forEach((c, i) => mk('td', String(c), i ? 'num' : '', tr)); }
    card.tbl.replaceChildren(wrap);
  }
  const gsvg = (w, h) => sv('svg', { width: w, height: h, viewBox: `0 0 ${w} ${h}`, class: 'ck-gsvg', focusable: 'false', 'aria-hidden': 'true' });

  function drawNet(card, g) {
    card.data = g;
    const pts = g.points, n = g.hands;
    card.count = pts.length; card.at = -1;
    card.draw = () => {
      const W = Math.max(220, card.pic.clientWidth), H = 180, L = 46, R = 14, T = 12, B = 26;
      card.w = card.pic.clientWidth;
      const svg = gsvg(W, H), vals = pts.map(p => p.v), lo = Math.min(0, ...vals), hi = Math.max(0, ...vals), pad = (hi - lo || 10) * 0.08;
      const ys = v => T + (H - T - B) * (1 - (v - (lo - pad)) / ((hi + pad) - (lo - pad)));
      const xmax = Math.max(1, n), xs = p => L + (W - L - R) * p / xmax;
      for (const v of niceTicks(lo - pad, hi + pad, 4)) {
        sv('line', { x1: L, x2: W - R, y1: r2(ys(v)), y2: r2(ys(v)), class: Math.abs(v) < 1e-9 ? 'ck-g-zero' : 'ck-g-axis' }, svg);
        sv('text', { x: L - 6, y: r2(ys(v)), class: 'ck-g-label', 'text-anchor': 'end', 'dominant-baseline': 'central' }, svg, (v > 0 ? '+' : '') + num(v));
      }
      for (const b of g.boundaries) sv('line', { x1: r2(xs(b)), x2: r2(xs(b)), y1: T, y2: H - B, class: 'ck-g-session' }, svg);
      sv('text', { x: L, y: H - 6, class: 'ck-g-label', 'text-anchor': 'start' }, svg, 'hand 1');
      sv('text', { x: W - R, y: H - 6, class: 'ck-g-label', 'text-anchor': 'end' }, svg, `hand ${group(n)}`);
      if (n) {
        sv('path', { d: pts.map((p, i) => `${i ? 'L' : 'M'} ${r2(xs(p.n))} ${r2(ys(p.v))}`).join(' '), class: 'ck-g-line' }, svg);
        const end = pts[pts.length - 1];
        sv('circle', { cx: r2(xs(end.n)), cy: r2(ys(end.v)), r: 3.5, class: 'ck-g-dot' }, svg);
      } else sv('text', { x: (L + W - R) / 2, y: H / 2, class: 'ck-g-label', 'text-anchor': 'middle' }, svg, `No ${g.unit} results for this game in this range yet`);
      const cursor = sv('line', { x1: 0, x2: 0, y1: T, y2: H - B, class: 'ck-g-cursor' }, svg), mark = sv('circle', { cx: 0, cy: 0, r: 4.5, class: 'ck-g-dot ck-g-mark' }, svg);
      cursor.setAttribute('visibility', 'hidden'); mark.setAttribute('visibility', 'hidden');
      card.xs = pts.map(p => xs(p.n));
      card.mark = i => {
        card.at = i;
        if (i < 0) { cursor.setAttribute('visibility', 'hidden'); mark.setAttribute('visibility', 'hidden'); card.read.textContent = ''; return; }
        const p = pts[i], x = r2(xs(p.n));
        cursor.setAttribute('x1', x); cursor.setAttribute('x2', x); mark.setAttribute('cx', x); mark.setAttribute('cy', r2(ys(p.v)));
        cursor.setAttribute('visibility', 'visible'); mark.setAttribute('visibility', 'visible');
        card.read.textContent = p.n === 0 ? 'Start: 0' : `After hand ${group(p.n)}: ${signed(p.v, 1)} ${g.unit} in total`;
      };
      card.pic.replaceChildren(svg);
    };
    card.pic.setAttribute('aria-label', n ? `Cumulative net result in ${g.unit} over ${plural(n, 'hand')} of ${S.out.speedo.name}: ${signed(g.final, 1)} in total, ${g.boundaries.length + 1} session${g.boundaries.length ? 's' : ''}. Use the arrow keys to read it hand by hand.`
      : `Cumulative net result in ${g.unit}: no hands of this game in this range.`);
    card.cap.textContent = `Net result in ${g.unit} over the ${plural(n, 'hand')} of ${S.out.speedo.name} in this range, oldest first; faint lines mark where a session starts.`;
    card.table = () => gTable(card, ['After hand', `Cumulative net (${g.unit})`], pts.map(p => [group(p.n), signed(p.v, 2)]));
    card.draw();
    if (!card.tbl.hidden) card.table();
  }

  function drawBars(card, days, spec) {
    card.data = days; card.count = days.length; card.at = -1;
    const stacks = spec.stacks;
    card.draw = () => {
      const W = Math.max(200, card.pic.clientWidth), H = 180, L = 38, R = 6, T = 12, B = 26;
      card.w = card.pic.clientWidth;
      const svg = gsvg(W, H), totals = days.map(d => stacks.reduce((a, s) => a + s.get(d), 0)), top = Math.max(spec.floor, ...totals);
      const ticks = niceTicks(0, top, 3), max = ticks[ticks.length - 1] >= top ? ticks[ticks.length - 1] : top, ys = v => T + (H - T - B) * (1 - v / max);
      for (const v of ticks) {
        sv('line', { x1: L, x2: W - R, y1: r2(ys(v)), y2: r2(ys(v)), class: v === 0 ? 'ck-g-zero' : 'ck-g-axis' }, svg);
        sv('text', { x: L - 6, y: r2(ys(v)), class: 'ck-g-label', 'text-anchor': 'end', 'dominant-baseline': 'central' }, svg, spec.tick ? spec.tick(v) : num(v));
      }
      const slot = (W - L - R) / days.length, bw = Math.max(2, Math.min(18, slot * 0.68));
      card.xs = days.map((_, i) => L + slot * (i + 0.5));
      const bars = [];
      days.forEach((d, i) => {
        let acc = 0;
        for (const s of stacks) {
          const v = s.get(d); if (v <= 0) continue;
          sv('rect', { x: r2(card.xs[i] - bw / 2), y: r2(ys(acc + v)), width: r2(bw), height: r2(Math.max(0, ys(acc) - ys(acc + v))), class: s.cls }, svg);
          acc += v;
        }
        bars.push(acc);
      });
      for (const i of new Set([0, Math.floor((days.length - 1) / 2), days.length - 1])) sv('text', { x: r2(card.xs[i]), y: H - 6, class: 'ck-g-label', 'text-anchor': i === 0 ? 'start' : i === days.length - 1 ? 'end' : 'middle' }, svg, shortDay(days[i].day));
      const cur = sv('rect', { x: 0, y: T, width: r2(slot), height: H - T - B, class: 'ck-g-col' }, svg); cur.setAttribute('visibility', 'hidden');
      card.mark = i => {
        card.at = i;
        if (i < 0) { cur.setAttribute('visibility', 'hidden'); card.read.textContent = ''; return; }
        cur.setAttribute('x', r2(card.xs[i] - slot / 2)); cur.setAttribute('visibility', 'visible');
        card.read.textContent = spec.read(days[i]);
      };
      card.pic.replaceChildren(svg);
    };
    card.pic.setAttribute('aria-label', spec.label(days) + ' Use the arrow keys to read it day by day.');
    card.cap.textContent = spec.cap;
    card.table = () => gTable(card, spec.head, days.map(spec.row));
    card.draw();
    if (!card.tbl.hidden) card.table();
  }
  const mins = s => Math.round(s / 6) / 10;
  function buildGraphs(o) {
    const g = o.graphs, ui = S.ui;
    drawNet(ui.gNet, g.net);
    drawBars(ui.gHands, g.days, { floor: 5, stacks: [{ get: d => d.hands, cls: 'ck-g-bar' }], read: d => `${longDay(d.day)}: ${plural(d.hands, 'hand')}`, head: ['Day', 'Hands'], row: d => [d.day, d.hands],
      label: days => `Hands per day over the last ${days.length} days: ${plural(days.reduce((a, d) => a + d.hands, 0), 'hand')} in all, most on one day ${Math.max(...days.map(d => d.hands))}.`,
      cap: `The last ${g.window} days; each bar is that day’s counted hands, as on the Totals table.` });
    drawBars(ui.gTime, g.days, { floor: 10, stacks: [{ get: d => d.play / 60, cls: 'ck-g-bar' }, { get: d => d.study / 60, cls: 'ck-g-bar ck-g-study' }, { get: d => d.other / 60, cls: 'ck-g-bar ck-g-other' }],
      tick: v => num(v), read: d => `${longDay(d.day)}: play ${mins(d.play)} min, study ${mins(d.study)} min, other ${mins(d.other)} min`, head: ['Day', 'Play (min)', 'Study (min)', 'Other (min)'], row: d => [d.day, mins(d.play), mins(d.study), mins(d.other)],
      label: days => `Active minutes per day over the last ${days.length} days: play ${mins(days.reduce((a, d) => a + d.play, 0))}, study ${mins(days.reduce((a, d) => a + d.study, 0))}, other ${mins(days.reduce((a, d) => a + d.other, 0))} minutes in all.`,
      cap: o.tracking ? 'Active minutes, by the rule under “Time tracking” below.' : 'Time tracking is off, so no new time is counted.' });
    const leg = ui.legend; leg.replaceChildren();
    for (const [cls, t] of [['ck-g-bar', 'Play'], ['ck-g-bar ck-g-study', 'Study'], ['ck-g-bar ck-g-other', 'Design and other']]) {
      const item = mk('span', undefined, 'ck-swatch', leg), i = sv('svg', { width: 12, height: 12, viewBox: '0 0 12 12', 'aria-hidden': 'true' }, item);
      sv('rect', { x: 0, y: 0, width: 12, height: 12, rx: 2, class: cls }, i); item.append(t);
    }
  }

  // ---------------------------------------------------------------- the frame: header, cluster, data
  function frame() {
    host.replaceChildren();
    const root = mk('section', undefined, 'ck panel', host);
    root.setAttribute('aria-labelledby', 'ck-title');
    const head = mk('div', undefined, 'ck-head', root);
    const hl = mk('div', undefined, 'ck-head-l', head);
    const h = mk('h2', 'Cockpit', 'ck-title', hl); h.id = 'ck-title';
    const sub = mk('p', '', 'fine ck-sub-line', hl); sub.id = 'ck-range';
    const pick = mk('label', 'Game ', 'ck-pick', head);
    const sel = mk('select', undefined, undefined, pick); sel.id = 'ck-game'; sel.title = 'The game for the speedometer, the temperature gauge and the cumulative graph';
    sel.setAttribute('aria-label', 'Game for the speedometer, temperature gauge and cumulative result graph');
    sel.onchange = () => { S.game = sel.value; prefs.set('hud.cockpit.game', S.game); load(); };
    const lamps = mk('ul', undefined, 'ck-lamps', root); lamps.setAttribute('aria-label', 'Indicator lamps'); lamps.id = 'ck-lamps';
    const cluster = mk('div', undefined, 'ck-cluster', root);
    const ui = { root, sub, sel, lamps, cluster };
    ui.tach = slot('tach', 'ck-u-tach'); ui.speedo = slot('speedo', 'ck-u-speedo');
    ui.fuel = slot('fuel', 'ck-u-small'); ui.boost = slot('boost', 'ck-u-small'); ui.temp = slot('temp', 'ck-u-small'); ui.gear = slot('gear', 'ck-u-small');
    const left = mk('div', undefined, 'ck-flank ck-flank-l'), right = mk('div', undefined, 'ck-flank ck-flank-r');
    left.append(ui.fuel.el, ui.boost.el); right.append(ui.temp.el, ui.gear.el);
    ui.odo = mk('div', undefined, 'ck-odo'); ui.odo.setAttribute('role', 'img'); ui.odo.tabIndex = 0;
    cluster.append(left, ui.tach.el, ui.speedo.el, right, ui.odo);
    ui.laps = mk('div', undefined, 'ck-laps', root);
    const gr = mk('div', undefined, 'ck-graphs', root);
    ui.gNet = graphCard(gr, 'net', 'Cumulative result', 'ck-g-net'); ui.gHands = graphCard(gr, 'hands', 'Hands per day', 'ck-g-hands'); ui.gTime = graphCard(gr, 'time', 'Minutes per day', 'ck-g-time');
    ui.legend = mk('p', undefined, 'fine ck-legend', ui.gTime.fig);
    ui.gTime.fig.insertBefore(ui.legend, ui.gTime.read);
    const msg = mk('p', '', 'fine ck-msg', root); msg.setAttribute('role', 'status'); msg.id = 'ck-msg'; ui.msg = msg;
    mk('p', '', 'fine ck-honest', root).id = 'ck-honest'; ui.honest = root.lastChild;
    S.ui = ui;
  }
  const body = () => ({ range: S.range, ...(S.range === 'custom' ? { from: S.from, to: S.to } : {}), ...(S.game ? { game: S.game } : {}) });

  function render(o) {
    const ui = S.ui, first = !S.opened;
    ui.sub.textContent = `${o.range.label} · every number is counted from your stored hands, drills and time`;
    const sel = ui.sel;
    sel.replaceChildren();
    for (const g of o.speedo.games) { const op = mk('option', `${g.name} (${group(g.hands)})`, undefined, sel); op.value = g.game; }
    if (!o.speedo.games.length) { const op = mk('option', 'No games with a result yet', undefined, sel); op.value = ''; }
    sel.value = o.speedo.game; sel.disabled = !o.speedo.games.length;
    buildTach(ui.tach, o, first);
    buildSpeedo(ui.speedo, o, first);
    buildFuel(ui.fuel, o, first); buildBoost(ui.boost, o, first); buildTemp(ui.temp, o, first); buildGear(ui.gear, o, first);
    buildOdo(o, first); buildLamps(o, first); buildLaps(o, first); buildGraphs(o);
    ui.honest.textContent = o.honest;
    if (o.empty) { ui.msg.replaceChildren('No hands yet: the dials rest at zero. ', Object.assign(document.createElement('a'), { href: '#play', textContent: 'Deal a hand on the Play tab' }), ' and they come alive.'); }
    S.opened = true;
  }

  async function load() {
    if (!S.ui) frame();
    const mine = ++S.busy;
    try {
      const out = await api('hud/cockpit', body());
      if (mine !== S.busy) return;
      S.out = out; S.ui.msg.replaceChildren();
      if (!S.game) S.game = '';
      render(out);
    } catch (e) { if (mine === S.busy) S.ui.msg.textContent = e.message; }
  }

  // The range pills and the custom dates belong to hud.js; the cockpit follows them without touching that file.
  document.addEventListener('click', e => {
    const b = e.target.closest && e.target.closest('#hud-ranges button[data-range]');
    if (!b || b.dataset.range === 'custom') return;
    S.range = b.dataset.range; load();
  }, true);                                   // capture: hud.js rebuilds the pills inside its own handler, which would detach the target first
  const custom = document.getElementById('hud-custom');
  if (custom) custom.addEventListener('submit', () => { S.from = document.getElementById('hud-from').value; S.to = document.getElementById('hud-to').value; S.range = 'custom'; load(); });
  const inHud = () => location.hash.split('/')[0] === '#hud';
  window.addEventListener('hashchange', () => { if (inHud()) load(); });
  window.Cockpit = { reload: load, state: S };
  if (inHud()) load();
})();
