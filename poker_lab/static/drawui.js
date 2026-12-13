'use strict';
/* Draw maths on the page (2-7 Triple Draw, Badugi, Badacey, Badeucy): the hand named, the options of a draw, the simulated showdown.
   Shared by the Hands-tab replay (handmath.js) and the Play-tab advice panel (app.js). Every number comes from /api/drawmath and
   says what it is: counted exactly, or simulated over N deals with its margin. Nothing here says what to play. */
(function () {
  const cache = new Map();
  const SUIT = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const cardText = c => (c[0] === 'T' ? '10' : c[0]) + SUIT[c[1]];
  const cards = list => list.map(cardText).join(' ');
  const share = (p, approx) => (p <= 0 ? '0%' : p >= 1 ? '100%' : `${approx ? '~' : ''}${(p * 100).toFixed(1)}%`);
  const num = n => Number(n).toLocaleString('en-US');
  const SHORT = { 'a seven low': '7 low', 'an eight low or better': '8 low or better', 'a nine low or better': '9 low or better',
    'a made hand (no pair, straight or flush)': 'Made hand', 'a six low or better': '6 low or better', 'a made low (no pair)': 'Made low',
    'a four-card badugi': '4-card badugi', 'an eight-high badugi or better': '8-high badugi or better', 'a six-high badugi or better': '6-high badugi or better' };
  const NOT_SOLVED = 'Counts and a seeded simulation, not a solver result: nobody has solved this game, and none of this is advice.';
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };

  async function ask(body) {
    const key = JSON.stringify(body);
    if (!cache.has(key)) cache.set(key, window.api('drawmath', body));
    try { return await cache.get(key); } catch (e) { cache.delete(key); throw e; }
  }

  // The hand named in the game's own terms, where it ranks, and the one plain sentence about how the game names hands.
  function handBlock(ctx, who, explain) {
    const wrap = make('div', undefined, 'hm-hand');
    wrap.append(make('p', `${who} ${cards(ctx.hand)}`, 'hm-handline'));
    for (const h of ctx.halves) {
      const line = make('p', undefined, 'hm-halfline');
      line.append(make('strong', ctx.halves.length > 1 ? `${h.label}: ` : ''), h.text);
      wrap.append(line, make('p', h.rank_text, 'fine hm-rank'));
    }
    if (explain) wrap.append(make('p', explain, 'fine hm-explain'));
    wrap.append(ladderBox(ctx));
    return wrap;
  }

  // "Where this hand ranks": the classes of hand above this one and look-alikes that rank lower, fetched when the box is opened.
  function ladderBox(ctx) {
    const d = make('details', undefined, 'hm-ladder');
    d.append(make('summary', 'Where this hand ranks'));
    let loaded = false;
    d.addEventListener('toggle', async () => {
      if (!d.open || loaded) return;
      loaded = true;
      const wait = make('p', 'Listing the ranking…', 'fine');
      d.append(wait);
      try {
        const out = await ask({ game: ctx.game, hand: ctx.hand, part: 'ladder' });
        wait.remove();
        for (const h of out.halves) {
          const sec = make('div', undefined, 'hm-ladder-half');
          if (out.halves.length > 1) sec.append(make('p', h.label, 'hm-ladder-title'));
          sec.append(make('p', `Best possible: ${h.best.text}, ${num(h.best.deals)} deals make it.`, 'fine'));
          sec.append(make('p', h.summary, 'fine'));
          if (h.above.length) {
            sec.append(make('p', `Hands that beat this, nearest first (${h.above.length} of ${num(h.classes_better)}):`, 'hm-ladder-sub'));
            const ol = make('ol', undefined, 'hm-ladder-list');
            for (const a of h.above) ol.append(make('li', `${a.text}: ${num(a.deals)} deals`));
            sec.append(ol);
          }
          sec.append(make('p', `This hand: ${h.here}, ${num(h.deals_here)} deals make it.`, 'hm-ladder-sub'));
          if (h.traps.length) {
            sec.append(make('p', 'Look-alikes that rank lower, for consideration:', 'hm-ladder-sub'));
            const ul = make('ul', undefined, 'hm-ladder-list');
            for (const t of h.traps) ul.append(make('li', `${t.text}: ${t.reason}. Beats ${t.beats}% of random hands.`));
            sec.append(ul);
          }
          d.append(sec);
        }
        d.append(make('p', out.note, 'fine'));
      } catch (e) { wait.textContent = `Could not list the ranking: ${e.message}`; loaded = false; }
    });
    return d;
  }

  function optionsTable(out, index, last) {
    const wrap = make('div', undefined, 'hm-scroll');
    const t = make('table', undefined, 'hm-table');
    const info = out.options[0].halves[index];
    t.append(make('caption', out.current.halves.length > 1 ? out.current.halves[index].label : 'Chance of finishing this draw with'));
    const head = make('tr');
    const cols = ['Option', 'Better than now', ...info.targets.map(x => SHORT[x.label] || x.label)];
    if (last) cols.push('Better by the last draw (simulated)');
    for (const c of cols) { const th = make('th', c); th.scope = 'col'; head.append(th); }
    const thead = make('thead');
    thead.append(head);
    t.append(thead);
    const body = make('tbody');
    for (const o of out.options) {
      const tr = make('tr', undefined, o.taken ? 'taken' : '');
      const label = make('th', undefined, 'hm-opt');
      label.scope = 'row';
      label.append(make('span', o.pat ? 'Stand pat' : `Draw ${o.count}: throw ${cards(o.discard)}`));
      const tags = [];
      if (o.taken) tags.push('taken here');
      if (o.bots) tags.push('bots’ rule');
      if (o.best) tags.push('most likely to improve');
      if (tags.length) label.append(make('span', tags.join(' · '), `hm-tags${o.taken ? ' is-taken' : ''}`));
      tr.append(label);
      const h = o.halves[index];
      const cell = (p, approx) => make('td', share(p, approx), 'hm-num');
      tr.append(cell(h.better, !o.exact), ...h.targets.map(x => cell(x.p, !o.exact)));
      if (last) tr.append(o.last ? cell(o.last.halves[index].better, true) : make('td', '', 'hm-num'));
      body.append(tr);
    }
    t.append(body);
    wrap.append(t);
    return wrap;
  }

  function optionNotes(out) {
    const sim = out.options.filter(o => !o.exact);
    const later = out.options.find(o => o.last);
    return make('p', 'Plain figures are counted exactly over every set of cards you could receive from the cards you cannot see. ' +
      (sim.length ? `Figures marked ~ in the draw${sim.length > 1 ? 's' : ''} of ${sim.map(o => o.count).join(' and ')} cards are simulated over ${num(sim[0].samples)} deals, within about ±${sim[0].margin} points (95%, worst case). ` : '') +
      (later ? `The last column is simulated over ${num(later.last.samples)} deals, within about ±${later.last.margin} points (95%, worst case): you draw as shown, then follow the built-in bots’ draw rule at each later draw.` : ''), 'fine hm-method');
  }

  // The option table for a draw into `box`. `alive()` says whether the step is still the one on screen.
  async function fillOptions(box, ctx, alive, play) {
    const wait = make('p', 'Counting every draw…', 'fine hm-wait');
    box.append(wait);
    try {
      const out = await ask({ game: ctx.game, hand: ctx.hand, seen: ctx.seen, draws_left: ctx.draws_left, part: 'options', taken: ctx.taken });
      if (!alive()) return;
      wait.remove();
      const stated = ' That is their stated rule of thumb, not a right answer.';
      const line = play ? (ctx.bots_discard.length ? `The built-in bots’ draw rule would keep ${cards(ctx.bots_keep)} and throw ${cards(ctx.bots_discard)} here.` : 'The built-in bots’ draw rule would stand pat here.')
        : `The built-in bots would have ${ctx.bots_discard.length ? `kept ${cards(ctx.bots_keep)} and thrown ${cards(ctx.bots_discard)}` : 'stood pat'}.`;
      box.append(make('p', line + stated, 'hm-botline'));
      out.current.halves.forEach((_, i) => box.append(optionsTable(out, i, out.draws_left > 1)));
      box.append(optionNotes(out), make('p', NOT_SOLVED, 'fine'));
    } catch (e) {
      if (alive()) wait.textContent = `Could not work this out: ${e.message}`;
    }
  }

  const showdownLine = (run, label) => `${label}: about ${(run.share * 100).toFixed(0)}% of the pot (±${run.margin} points, 95%; simulated over ${num(run.samples)} deals against ${run.opponents} rival${run.opponents === 1 ? '' : 's'}).`;

  // The simulated showdown (stand pat against the draw most likely to improve, or the final hand) and the price line into `box`.
  // `onFirst(run)` gets the first figure (the Equity tile of the replay).
  async function fillShowdown(box, ctx, alive, onFirst) {
    const wait = make('p', 'Simulating the showdown…', 'fine hm-wait');
    box.append(wait);
    const base = { game: ctx.game, hand: ctx.hand, seen: ctx.seen, draws_left: ctx.draws_left };
    try {
      let plans = null;
      if (ctx.draws_left > 0) {
        const opts = await ask({ ...base, part: 'options' });
        if (!alive()) return;
        const best = opts.options.find(o => o.best) || null;
        plans = [[]].concat(best ? [best.discard] : []);
        wait.before(make('p', best ? `The draw most likely to improve this hand: throw ${cards(best.discard)} (${best.halves.map(h => `${(h.better * 100).toFixed(1)}%`).join(' and ')} to be better right after this draw, ${best.exact ? 'counted exactly' : 'simulated'}).` : 'No draw can improve this hand.', 'hm-botline'));
      }
      const sd = await ask({ ...base, part: 'showdown', opponents: ctx.opponents, to_call: ctx.to_call, pot: ctx.pot, ...(plans ? { discards: plans } : {}) });
      if (!alive()) return;
      wait.remove();
      const lines = [];
      for (const run of sd.runs) {
        if (run.omitted || run.share == null) continue;
        const label = run.discard === null ? 'At the showdown' : run.discard.length === 0 ? 'If you stand pat' : `If you draw (throw ${cards(run.discard)}) and then follow the bots’ rule`;
        lines.push(make('p', showdownLine(run, label), 'hm-showdown'));
      }
      if (!lines.length) return;                                    // over the time budget: nothing shown in its place
      box.append(...lines);
      if (onFirst) onFirst(sd.runs.find(r => r.share != null));
      if (sd.price) box.append(make('p', sd.price, 'hm-price'));
      box.append(make('p', sd.method, 'fine hm-method'));
    } catch (e) {
      if (alive()) wait.textContent = `Could not work this out: ${e.message}`;
    }
  }

  window.DrawUI = { cards, ask, handBlock, fillOptions, fillShowdown, NOT_SOLVED };
})();
