'use strict';
/* Tonight's plan (Learn tab, #learn/plan; server side: sessionplan.py). A short study session built from numbers the site already counts for you: each block is a link
   that opens the right tool already set up, with its minutes and one plain line saying which number it is because of. Done and Skip are remembered for the day on the server.
   Page text is set with textContent only. This file also carries out the settings of a link to the Play tab (#play?game=ofc&quiz=1), because that tab has no tool page of its own. */
(function () {
  const $ = id => document.getElementById(id);
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const LENGTHS = [15, 30, 45];

  // ---------------------------------------------------------------- links to the Play tab: #play?game=<game>&quiz=1
  function playLink() {
    const at = location.hash.indexOf('?');
    if (location.hash.split('?')[0] !== '#play' || at < 0) return;
    const p = new URLSearchParams(location.hash.slice(at + 1));
    history.replaceState(null, '', '#play');
    let tries = 0;
    const ready = () => typeof catalog !== 'undefined' && catalog && Array.isArray(catalog.variants) && catalog.variants.length > 0 && typeof window.openGame === 'function';
    const apply = () => {
      if (!ready()) { if (++tries < 150) setTimeout(apply, 100); return; }
      const game = p.get('game');
      if (game && (game === 'ofc' || catalog.variants.some(v => v.key === game))) window.openGame(game);
      if (p.get('quiz') === '1') {
        window.prefs.set('play.readquiz', true);                                     // "Quiz me between hands", the setting the between-hands quiz reads
        if (typeof renderSolver === 'function') renderSolver();
      }
    };
    apply();
  }
  window.addEventListener('hashchange', playLink);
  playLink();

  // ---------------------------------------------------------------- the plan
  const panel = $('plan');
  if (!panel) return;
  const S = { minutes: LENGTHS.includes(prefs.get('plan.minutes', 30)) ? prefs.get('plan.minutes', 30) : 30, data: null, ticket: 0, busy: false, loaded: false };
  const say = (text, error) => { $('plan-msg').textContent = text || ''; $('plan-msg').classList.toggle('error', Boolean(error)); };
  const mins = n => `${n} min`;

  function lengths() {
    $('plan-lengths').replaceChildren(...LENGTHS.map(n => {
      const b = mk('button', mins(n), 'pill');
      b.type = 'button';
      b.dataset.minutes = String(n);
      b.setAttribute('aria-pressed', String(n === S.minutes));
      b.onclick = () => { if (n === S.minutes) return; S.minutes = n; prefs.set('plan.minutes', n); lengths(); load(); };
      return b;
    }));
  }

  function blockEl(b) {
    const li = mk('li', undefined, 'plan-block' + (b.state === 'done' ? ' plan-done' : ''));
    li.dataset.id = b.id;
    const head = mk('div', undefined, 'plan-head');
    const a = mk('a', b.title, 'plan-open');
    a.href = b.href;
    a.dataset.tool = b.tool;
    head.append(a, mk('span', mins(b.minutes), 'plan-minutes'));
    li.append(head, mk('p', b.why, 'plan-why'));
    const row = mk('div', undefined, 'plan-actions');
    if (b.state === 'done') {
      row.append(mk('span', 'Done', 'plan-badge'));
      const undo = mk('button', 'Undo', 'secondary plan-undo');
      undo.type = 'button';
      undo.onclick = () => mark(b.id, 'open');
      row.append(undo);
    } else {
      const done = mk('button', 'Done', 'primary plan-donebtn');
      done.type = 'button';
      done.onclick = () => mark(b.id, 'done');
      const skip = mk('button', 'Skip', 'secondary plan-skipbtn');
      skip.type = 'button';
      skip.onclick = () => mark(b.id, 'skip');
      row.append(done, skip);
    }
    li.append(row);
    return li;
  }

  function render(d, focusId) {
    S.data = d;
    $('plan-facts').textContent = d.facts.join(' ');
    $('plan-starter').hidden = !d.starter;
    $('plan-starter').textContent = d.starter_note || '';
    $('plan-blocks').replaceChildren(...d.blocks.map(blockEl));
    const done = d.done_minutes;
    let total = `${d.blocks.length} blocks, about ${d.planned_minutes} of ${d.minutes} minutes.`;
    if (done) total += ` ${done} ${done === 1 ? 'minute' : 'minutes'} marked done today.`;
    if (d.finished) total = `The plan is finished: ${done} ${done === 1 ? 'minute' : 'minutes'} marked done today.`;
    if (d.skipped) total += ` ${d.skipped} skipped.`;
    $('plan-total').textContent = total;
    $('plan-reset').hidden = !(d.skipped || d.shuffle);
    $('plan-rules').replaceChildren(...d.rules.map(r => mk('li', r.replace(/^\d\.\s*/, ''))));
    if (focusId) {
      const target = panel.querySelector(`[data-id="${focusId}"] button`) || panel.querySelector('.plan-open');
      if (target) target.focus({ preventScroll: true });
    }
  }

  async function call(route, body, focusId) {
    if (S.busy) return;
    S.busy = true;
    const ticket = ++S.ticket;
    for (const id of ['plan-shuffle', 'plan-reset']) $(id).disabled = true;
    try {
      const d = await api('sessionplan/' + route, { minutes: S.minutes, ...body });
      if (ticket === S.ticket) { render(d, focusId); say(''); S.loaded = true; }
    } catch (e) { say(e.message, true); } finally { S.busy = false; for (const id of ['plan-shuffle', 'plan-reset']) $(id).disabled = false; }
  }
  const load = () => call('plan', {});
  const mark = (id, state) => call('mark', { block: id, state }, id);
  $('plan-shuffle').onclick = () => call('shuffle', {}, null);
  $('plan-reset').onclick = () => call('reset', {}, null);

  // The tutorial block: when the tutorial is already finished, "#tour" shows it again, because the section is hidden then.
  panel.addEventListener('click', e => {
    const a = e.target.closest('a.plan-open');
    if (!a || a.getAttribute('href') !== '#tour') return;
    const again = $('tour-again-btn');
    if ($('tour').hidden && again) { e.preventDefault(); again.click(); }
    if (!$('tour').hidden) { e.preventDefault(); $('tour').scrollIntoView({ block: 'start' }); const h = $('tour-heading'); if (h) h.focus({ preventScroll: true }); }
  });

  const onLearn = () => (document.body.dataset.tab || 'research') === 'research';
  function enter() {
    if (!onLearn()) return;
    if (location.hash.split('?')[0] === '#learn/plan') {
      panel.scrollIntoView({ block: 'start' });
      $('plan-title').focus({ preventScroll: true });
    }
    if (!S.loaded || Date.now() - (S.at || 0) > 20000) { S.at = Date.now(); load(); }
  }
  window.addEventListener('hashchange', enter);
  lengths();
  enter();
})();
