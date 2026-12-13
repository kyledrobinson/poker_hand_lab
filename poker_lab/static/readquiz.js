'use strict';
/* Between-hands quiz (docs/READ_QUIZ_SPEC.md): the "Quiz me between hands" setting beside "Show advice before I act", and the card that asks one
   question about the hand just played, from /api/readquiz/*. The card asks and counts. It never says what to do, and the answer is not in what the
   server sends with the question: the page sends the buttons pressed and the server grades them.
   Hooks: PlayedUI.finished(view) calls ReadQuiz.finished(view) (every table type ends a hand there), PlayedUI.started() calls ReadQuiz.started(),
   the Deal button waits while the card is open (dealHand asks ReadQuiz.blocking()), and the activity tracker asks ReadQuiz.studying(). */
(function () {
  const PREF = 'play.readquiz';
  const S = { q: null, answered: false, busy: false, ticket: 0, asked: new Set(), picks: [], active: 0, dealWasOff: false };
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const $ = id => document.getElementById(id);
  const num = n => Number(n).toLocaleString('en-US');
  const enabled = () => window.prefs.get(PREF, false) === true;
  const LABEL = { ahead: 'Hands ahead of you', ahead_of: 'Hands you were ahead of', equity: 'Your share against that hand', type: 'The kind with the most combinations' };

  // ---------- the setting ----------
  function noteText() {
    const base = 'After a hand in which you saw the flop, one question about that hand: how many hands were ahead of yours, which kind, your share against a hand that was shown, '
      + 'what a bet could be paid by and fold out, or which of four preset ranges his hand was inside when a hand was shown. It works in No-Limit and Limit Hold’em and in Omaha (high hand only, four to six cards), at heads-up, ring, mixed and tournament tables. '
      + 'It asks and counts; it never says what to do.';
    const single = !(window.Rotation && window.Rotation.on()) && !(window.Tourney && window.Tourney.on());
    if (single && typeof variantKey === 'string' && window.Beats && !window.Beats.supports(variantKey)) return `${base} The game on the table now has no question.`;
    return base;
  }
  function setting() {
    const box = make('div', undefined, 'rq-setting');
    const toggle = make('button', undefined, 'solver-switch');
    toggle.id = 'readquiz-toggle';
    toggle.type = 'button';
    toggle.setAttribute('role', 'switch');
    toggle.setAttribute('aria-pressed', String(enabled()));
    toggle.setAttribute('aria-describedby', 'readquiz-note');
    toggle.append(make('span', undefined, 'solver-knob'), make('span', 'Quiz me between hands'));
    toggle.onclick = () => {
      window.prefs.set(PREF, !enabled());
      if (!enabled() && S.q) close(false);                // switched off with a card open: the card goes, nothing is stored for it
      if (typeof renderSolver === 'function') renderSolver();
    };
    const note = make('p', noteText(), 'rq-note');
    note.id = 'readquiz-note';
    box.append(toggle, note);
    return box;
  }

  // ---------- the card ----------
  function pressedOf(i) { return [...document.querySelectorAll(`#rq-part-${S.q.parts[i].id} .rq-options button`)]; }

  function render(q) {
    S.picks = q.parts.map(() => null);
    S.active = 0;
    S.answered = false;
    const top = make('div', undefined, 'rq-top');
    const title = make('h3', 'Between hands: reading the board', 'rq-title');
    title.id = 'rq-title';
    title.tabIndex = -1;
    top.append(title, make('span', q.kind_name, 'rq-kind'));
    const parts = [top];
    if (q.heading) parts.push(make('p', q.heading, 'rq-heading'));
    parts.push(make('p', q.prompt, 'rq-prompt'));
    if (q.line) parts.push(make('p', q.line, 'rq-line'));                      // the range question: what he did, in the words of the hand's record
    q.parts.forEach((part, i) => {
      const fieldset = make('fieldset', undefined, 'rq-part');
      fieldset.id = `rq-part-${part.id}`;
      fieldset.append(make('legend', part.prompt));
      const options = make('div', undefined, 'rq-options');
      for (const o of part.options) {
        const b = make('button', undefined);
        b.type = 'button';
        b.id = `rq-opt-${part.id}-${o.value}`;
        b.setAttribute('aria-pressed', 'false');
        const words = make('span', undefined, 'rq-words');
        words.append(make('span', o.label, 'rq-label'));
        if (o.detail) words.append(make('span', o.detail, 'rq-detail'));        // a preset range, in the site's notation
        b.append(make('kbd', String(o.value + 1)), words);
        b.onclick = () => pick(i, o.value);
        options.append(b);
      }
      fieldset.append(options);
      parts.push(fieldset);
    });
    if (q.note) parts.push(make('p', q.note, 'rq-fine'));
    const actions = make('div', undefined, 'rq-actions');
    actions.id = 'rq-actions';
    if (q.choose > 1) {
      const send = make('button', 'Answer', 'primary small');
      send.id = 'rq-answer';
      send.type = 'button';
      send.disabled = true;
      send.onclick = () => submit();
      actions.append(send);
    }
    const skip = make('button', 'Skip', 'secondary small');
    skip.id = 'rq-skip';
    skip.type = 'button';
    skip.onclick = () => skipIt();
    actions.append(skip);
    const msg = make('p', undefined, 'rq-msg');
    msg.id = 'rq-msg';
    msg.setAttribute('role', 'status');
    const result = make('div', undefined, 'rq-result');
    result.id = 'rq-result';
    result.setAttribute('aria-live', 'polite');
    result.hidden = true;
    $('rq-card').replaceChildren(...parts, actions, msg, result);
  }

  function open(q) {
    S.q = q;
    S.busy = false;
    const deal = $('deal');
    S.dealWasOff = !deal || deal.disabled;
    if (deal && !S.dealWasOff) { deal.disabled = true; deal.dataset.rq = '1'; }         // the next hand waits while the card is open
    render(q);
    const card = $('rq-card');
    card.hidden = false;
    $('rq-title').focus({ preventScroll: true });
    card.scrollIntoView({ block: 'nearest', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  }

  function close(focus = true) {
    S.q = null;
    S.answered = false;
    S.busy = false;
    const card = $('rq-card');
    card.hidden = true;
    card.replaceChildren();
    const deal = $('deal');
    if (deal && deal.dataset.rq === '1') { delete deal.dataset.rq; if (!S.dealWasOff) deal.disabled = false; }
    if (focus && deal && !deal.disabled) deal.focus({ preventScroll: true });
  }

  function pick(i, value) {
    if (!S.q || S.answered || S.busy) return;
    S.picks[i] = value;
    pressedOf(i).forEach((b, n) => b.setAttribute('aria-pressed', String(n === value)));
    if (S.q.choose === 1) { submit(); return; }
    const next = S.picks.findIndex(p => p === null);
    S.active = next === -1 ? S.picks.length - 1 : next;
    $('rq-answer').disabled = next !== -1;
  }

  function say(text, bad) { const m = $('rq-msg'); if (m) { m.textContent = text || ''; m.classList.toggle('error', Boolean(bad)); } }

  function failed(e) {                                      // the answer could not be stored: say so, and let the person go on to the next hand
    S.busy = false;
    S.answered = true;
    say(e.message, true);
    const actions = $('rq-actions');
    const next = make('button', 'Next hand', 'primary small');
    next.id = 'rq-next';
    next.type = 'button';
    next.onclick = () => close();
    actions.replaceChildren(next);
    document.querySelectorAll('#rq-card .rq-options button').forEach(b => { b.disabled = true; });
    next.focus({ preventScroll: true });
  }

  async function submit() {
    if (!S.q || S.answered || S.busy || S.picks.some(p => p === null)) return;
    S.busy = true;
    say('');
    document.querySelectorAll('#rq-card .rq-options button, #rq-actions button').forEach(b => { b.disabled = true; });
    try {
      const out = await window.api('readquiz/answer', { id: S.q.id, choice: S.picks });
      S.busy = false;
      showResult(out.result);
    } catch (e) { failed(e); }
  }

  async function skipIt() {
    if (!S.q || S.busy) return;
    if (S.answered) { close(); return; }
    S.busy = true;
    try {
      await window.api('readquiz/answer', { id: S.q.id, skip: true });
      close();
    } catch (e) { failed(e); }
  }

  function typesList(r) {
    const list = make('ul', undefined, 'rq-types');
    for (const t of r.by_type) {
      const item = make('li');
      item.append(make('strong', `${t.type}: `), r.sampled ? `${t.pct}% of the sample` : num(t.count));
      if (t.examples && t.examples.length) item.append(` · ${t.examples.join(', ')}`);
      list.append(item);
    }
    return list;
  }

  function rangesList(r) {                                  // the counts after the pick, one line group per preset range
    const list = make('ul', undefined, 'rq-ranges');
    for (const o of r.ranges) {
      const item = make('li', undefined, o.picked ? 'picked' : '');
      item.append(make('strong', o.name), make('span', o.picked ? ' (you picked this)' : ''));
      const eq = o.equity ? `${o.equity.pct}% (${o.equity.exact ? 'exact' : `sampled, within about ${(2 * o.equity.se_pct).toFixed(1)} points`})` : 'not worked out';
      item.append(make('span', `${num(o.combos)} combinations on this board`, 'rq-fact'),
        make('span', o.inside ? 'The hand he showed is inside it' : 'The hand he showed is outside it', 'rq-fact'),
        make('span', `Your share against it, all-in: ${eq}`, 'rq-fact'),
        make('span', `${num(o.ahead)} of its combinations are ahead of you now`, 'rq-fact'));
      list.append(item);
    }
    return list;
  }

  function showResult(r) {
    S.answered = true;
    document.querySelectorAll('#rq-card .rq-options button').forEach(b => { b.disabled = true; });
    const box = $('rq-result');
    box.append(make('p', r.words, `rq-grade ${r.grade}`));
    for (const p of r.parts) {
      const tail = p.what === 'type' ? `the kind with the most combinations was ${p.true}.` : `the figure is ${p.value}%, which is in ${p.true}.`;
      box.append(make('p', `${LABEL[p.what]}: you chose ${p.chosen}; ${tail}${r.parts.length > 1 ? ' ' + p.words : ''}`, 'rq-part-line'));
    }
    for (const line of r.lines) box.append(make('p', line, 'rq-part-line'));
    if (r.ranges) box.append(rangesList(r));
    if (r.by_type.length) {
      const details = make('details');
      details.open = true;
      details.append(make('summary', r.sampled ? 'Which hands were ahead of you, by what they make' : 'Which hands were ahead of you, by what they make, with examples'), typesList(r));
      box.append(details);
    }
    if (r.helped.length) box.append(make('p', `Next cards that raised your share: ${r.helped.map(h => h.text).join('  ')}`, 'rq-helped'));
    box.append(make('p', r.note, 'rq-fine'));
    box.hidden = false;
    const next = make('button', 'Next hand', 'primary small');
    next.id = 'rq-next';
    next.type = 'button';
    next.onclick = () => close();
    $('rq-actions').replaceChildren(next);
    next.focus({ preventScroll: true });
  }

  // ---------- keys: 1 to 7 pick a button, Enter is Next hand, Esc skips ----------
  document.addEventListener('keydown', e => {
    if (!S.q || e.ctrlKey || e.metaKey || e.altKey || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    const taken = () => { e.preventDefault(); e.stopPropagation(); };       // the table's own keys (Enter deals, digits pick cards) must not also act
    if (/^[1-7]$/.test(e.key) && !S.answered) {
      const options = pressedOf(S.active);
      const n = Number(e.key) - 1;
      if (options[n] && !options[n].disabled) { taken(); pick(S.active, n); }
    } else if (e.key === 'Escape') {
      taken();
      skipIt();
    } else if (e.key === 'Enter' && e.target.tagName !== 'BUTTON') {
      if (S.answered) { taken(); close(); } else if (S.picks.length > 1 && S.picks.every(p => p !== null)) { taken(); submit(); }
    }
  }, true);

  // ---------- hooks ----------
  async function finished(view) {
    const saved = view && view.recorded;
    if (!enabled() || !saved || saved.ok !== true || typeof saved.id !== 'string' || S.asked.has(saved.id) || S.q) return;
    S.asked.add(saved.id);                                  // a rebuy shows the same hand again: it is asked once
    const ticket = ++S.ticket;
    let out;
    try { out = await window.api('readquiz/question', { hand: saved.id }); } catch (e) { return; }
    if (ticket !== S.ticket || !out.question || S.q || !enabled()) return;      // a new hand began while the question was on its way: never mid-hand
    open(out.question);
  }
  function started() {                                      // a new hand was dealt: an open card closes without a stored answer, and a late question is dropped
    S.ticket += 1;
    if (S.q) close(false);
  }

  window.ReadQuiz = {
    setting, finished, started, enabled,
    blocking: () => Boolean(S.q),
    studying: () => (S.q && /^[A-Za-z0-9_.-]{0,40}$/.test(S.q.game) ? S.q.game : null),
    open: () => Boolean(S.q),
  };
})();
