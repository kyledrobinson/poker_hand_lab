'use strict';
/* "What beats you": how many holdings an opponent could have are ahead of the hand you hold right now, from /api/beats.
   Shared by the Hands-tab Decision maths panel (handmath.js), Hands-tab practice (hands.js) and the Play-tab odds line (app.js).
   It counts hands. It never says what to do, and it uses only the cards of the player it is shown for and the board. */
(function () {
  const GAMES = new Set(['nlhe', 'lhe', 'plo', 'plo5', 'plo6']);        // the games /api/beats counts (others get no block)
  const HOLDEM = new Set(['nlhe', 'lhe']);
  const cache = new Map();
  const memory = { range: '' };                                          // the range last typed: this page session only, never stored
  const num = n => Number(n).toLocaleString('en-US');
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };

  function ask(game, hole, board, range) {
    const key = JSON.stringify([game, hole, board, range]);
    if (!cache.has(key)) cache.set(key, window.api('beats', range ? { game, hole, board, range } : { game, hole, board }));
    return cache.get(key).catch(e => { cache.delete(key); throw e; });
  }

  const supports = game => GAMES.has(game);

  function headline(d, who) {
    if (d.sampled) return `About ${d.ahead_pct}% of possible hands are ahead of ${who} (sampled: ${num(d.sample)} of ${num(d.total)} holdings, about ±${(2 * d.se_pct).toFixed(1)} points)`;
    return `${num(d.ahead)} of ${num(d.total)} possible hands ${d.ahead === 1 ? 'is' : 'are'} ahead of ${who} (${d.ahead_pct}%)`;
  }

  function rows(d) {
    const list = make('ul', undefined, 'hm-beats-types');
    for (const t of d.by_type) {
      const item = make('li');
      item.append(make('strong', `${t.type}: `), d.sampled ? `${t.pct}% of the sample` : num(t.count));
      if (t.examples && t.examples.length) item.append(` · ${t.examples.join(', ')}`);
      list.append(item);
    }
    return list;
  }

  function rangeLine(r, who) {
    const out = [];
    if (r.equity) {
      const e = r.equity;
      const how = e.method === 'exact' ? 'exact' : e.method === 'table' ? `from the starting-hand table, about ±${(2 * e.se_pct).toFixed(1)} points` : `sampled, about ±${(2 * e.se_pct).toFixed(1)} points`;
      out.push(make('p', `Against ${r.text}: ${who === 'you' ? 'you win' : who + ' wins'} ${e.exact ? '' : 'about '}${e.pct}% of the pot all in, with no more betting (${how}).`, 'hm-beats-equity'));
      out.push(make('p', e.note, 'fine hm-beats-fine'));
    } else if (r.equity_error) {
      out.push(make('p', `The all-in share against ${r.text} could not be worked out: ${r.equity_error}`, 'fine hm-beats-fine'));
    }
    const left = `${num(r.remaining)} of ${num(r.combos)} combinations of this range remain${r.blocked ? `, since ${num(r.blocked)} use a card ${who === 'you' ? 'you hold' : 'held'} or on the board` : ''}`;
    out.push(make('p', `Right now ${num(r.ahead)} are ahead of ${who}, ${num(r.tied)} level and ${num(r.behind)} behind (${left}).`, 'hm-beats-rangecount'));
    return out;
  }

  /* The block. opts: game (key), hole and board (card text lists), who ('you' or a name), compact (a one-line button that opens
     the rest), prefix (the id stem). Returns an element, filled in when the answer arrives; or null when the game gets no block
     or the cards are not all known. The element hides itself if the server cannot count this spot. */
  function block(opts) {
    const { game, hole, board = [], who = 'you', compact = false, prefix = 'beats' } = opts;
    if (!supports(game) || !Array.isArray(hole) || !hole.length || !hole.every(c => typeof c === 'string' && c.length === 2)) return null;
    if (hole.length > 2 && board.length < 3) return null;          // Omaha has no hand to count before the flop: do not ask (the server would refuse)
    const box = make('div', undefined, 'hm-beats');
    box.id = prefix;
    box.hidden = true;
    const result = make('div', undefined, 'hm-beats-result');
    result.id = `${prefix}-result`;
    const line = compact ? make('button', undefined, 'hm-beats-line hm-beats-toggle') : make('p', undefined, 'hm-beats-line');
    line.id = `${prefix}-line`;
    if (compact) { line.type = 'button'; line.setAttribute('aria-expanded', 'false'); }
    const more = make('div', undefined, 'hm-beats-more');
    more.id = `${prefix}-more`;
    more.hidden = compact;
    if (compact) {
      line.setAttribute('aria-controls', more.id);
      line.onclick = () => { more.hidden = !more.hidden; line.setAttribute('aria-expanded', String(!more.hidden)); };
    }
    if (compact) box.append(line, more); else box.append(make('h4', 'What beats you', 'hm-beats-title'), result, line, more);

    const form = make('div', undefined, 'hm-beats-form');
    const label = make('label', 'Opponent range', 'hm-beats-label');
    const input = make('input', undefined, 'hm-beats-input');
    input.id = `${prefix}-range`;
    input.type = 'text';
    input.placeholder = 'KK+, AKs, AKo';
    input.maxLength = 400;
    input.autocomplete = 'off';
    input.value = memory.range;
    label.htmlFor = input.id;
    const go = make('button', 'Count against this range', 'secondary small hm-beats-go');
    go.id = `${prefix}-go`;
    go.type = 'button';
    form.append(label, input, go);

    const run = async () => {
      const text = input.value.trim();
      memory.range = text;
      if (!text) { result.replaceChildren(); return; }
      go.disabled = true;
      result.replaceChildren(make('p', 'Counting…', 'fine hm-beats-fine'));
      try {
        const d = await ask(game, hole, board, text);
        result.replaceChildren(...rangeLine(d.range, who));
      } catch (e) {
        result.replaceChildren(make('p', e.message, 'fine hm-beats-error'));
      }
      go.disabled = false;
    };
    go.onclick = run;
    input.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); run(); } });

    ask(game, hole, board, '').then(d => {
      line.textContent = headline(d, who);
      more.replaceChildren(make('p', d.sampled ? `Level with ${who}: about ${d.tied_pct}% of the sample. Behind ${who}: about ${d.behind_pct}%.`
        : `Level with ${who}: ${num(d.tied)}. Behind ${who}: ${num(d.behind)}.`, 'fine hm-beats-fine'));
      if (compact) more.prepend(result);              // the one-line form keeps everything but the count itself behind its button
      if (d.by_type.length) {
        const details = make('details', undefined, 'hm-beats-details');
        details.append(make('summary', d.sampled ? 'Which hands are ahead, by what they make' : 'Which hands are ahead, by what they make, with examples'), rows(d));
        more.append(details);
      }
      if (HOLDEM.has(game)) more.append(form);
      for (const note of d.notes) more.append(make('p', note, 'fine hm-beats-fine'));
      box.hidden = false;
      if (HOLDEM.has(game) && memory.range) run();
    }).catch(() => { box.hidden = true; });          // not countable here (or the server is away): show nothing rather than a wrong number
    return box;
  }

  window.Beats = { block, supports };
})();
