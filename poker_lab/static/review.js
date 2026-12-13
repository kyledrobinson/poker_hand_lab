'use strict';
/* Session review (docs/SESSION_REVIEW_SPEC.md): one page for the five minutes after playing, from /api/review/*. It gathers what is worth looking at, in order, and links each item to
   the hand in the replay at the right step. It never judges play. Reached from the Played area ("Review this session" on a session, "Review today" at the top), from the Play tab's
   session recap and from a tournament's last panel. Everything the person wrote (journal text, the session note) is put in the page with textContent only: it is plain text. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const api = (path, body) => window.api(path, body);
  const SESSION = /^\d{8}-\d{6}-[0-9a-f]{6}$/;
  const SUITS = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const plain = cards => (cards || []).map(c => (c[0] === 'T' ? '10' : c[0]) + (SUITS[c[1]] || '')).join(' ');
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const signed = n => (n > 0 ? '+' : n < 0 ? '−' : '') + Math.abs(Math.round(n * 10) / 10).toLocaleString('en-US');
  const duration = seconds => {
    const m = Math.round(seconds / 60);
    return m < 60 ? plural(m, 'minute', 'minutes') : `${Math.floor(m / 60)} h ${m % 60} min`;
  };
  const V = { target: '', data: null, open: false, ticket: 0, last: '', unsaved: new Set() };
  const view = () => $('review-view');
  const momentText = e => (e.step === null || e.step === undefined ? 'the start' : `step ${e.step + 1}`);

  function say(text, bad) { $('rv-status').textContent = text || ''; $('rv-status').classList.toggle('error', Boolean(bad)); }

  // ---------------------------------------------------------------- opening a hand from the page
  function openHandAt(item) {
    closePage(false);
    location.hash = '#hands';
    $('src-played').click();
    if (window.HandsUI) HandsUI.openPlayed(item.session, item.hand, Number.isInteger(item.step) ? item.step : 'decision', false);
  }
  function handLine(item) { return `Hand ${item.n}${item.hero_cards && item.hero_cards.length ? ` · ${plain(item.hero_cards)}` : ''} · ${item.game_name} · played ${when(item.time)}`; }
  function openButton(item) {
    const b = make('button', Number.isInteger(item.step) ? `Open this hand at ${momentText(item)}` : 'Open this hand', 'linkbtn rv-go');
    b.type = 'button';
    b.setAttribute('aria-label', `Open hand ${item.n} at ${Number.isInteger(item.step) ? momentText(item) : 'its first decision'}`);
    b.onclick = () => openHandAt(item);
    return b;
  }
  function section(id, title, note) {
    const sec = make('section', undefined, 'rv-sec');
    sec.setAttribute('aria-labelledby', id);
    const h = make('h3', title);
    h.id = id;
    sec.append(h);
    if (note) sec.append(make('p', note, 'fine'));
    return sec;
  }

  // ---------------------------------------------------------------- the sections, in the order of the spec
  function headerBlock(d) {
    const h = d.header;
    const box = section('rv-h-head', d.scope === 'today' ? `Today, ${d.day}: ${plural(h.sessions, 'session', 'sessions')}` : `Session of ${when(h.started)}`);
    const list = make('dl', undefined, 'rv-facts');
    const fact = (name, text) => { list.append(make('dt', name), make('dd', text)); };
    fact('Game', h.games.join(', '));
    fact('Table', h.tables.join('; '));
    fact('Hands played', `${h.counted}${h.hands !== h.counted ? ` counted of ${h.hands} stored` : ''}${h.cards_up ? `, ${h.cards_up} with the cards up` : ''}${h.unfinished ? `, ${h.unfinished} unfinished` : ''}`);
    fact('Time at the table', h.table_seconds ? duration(h.table_seconds) : 'under a minute, or not timed');
    fact('Net result', h.mixed_units ? `${signed(h.net_chips)} chips (${signed(h.net_bb)} in the rotation's own unit: ${h.unit || 'small bet'})` : `${signed(h.net_chips)} chips, ${signed(h.net_bb)} big blinds`);
    if (h.study) fact(`Time spent studying on ${h.study.day}`, duration(h.study.seconds));
    box.append(list);
    const how = make('details', undefined, 'rv-how');
    how.append(make('summary', 'How these are counted'), make('p', d.rules.table_time, 'fine'), make('p', d.rules.net, 'fine'), make('p', d.rules.study, 'fine'));
    box.append(how);
    return box;
  }
  function entryList(id, title, note, entries) {
    const box = section(id, `${title} (${entries.length})`, note);
    const ul = make('ul', undefined, 'rv-list');
    for (const e of entries) {
      const li = make('li', undefined, 'rv-item');
      const head = make('div', undefined, 'rv-head');
      head.append(make('strong', e.kind_name, `rv-kind rv-${e.kind}`), make('span', handLine(e), 'rv-moment'));
      li.append(head);
      if (e.label) li.append(make('p', `${e.step === null ? '' : `Step ${e.step + 1}: `}${e.label}`, 'fine rv-label'));
      if (e.text) li.append(make('p', e.text, 'rv-text'));
      if (e.tags.length) li.append(make('p', e.tags.join(', '), 'fine'));
      li.append(openButton(e));
      ul.append(li);
    }
    box.append(ul);
    return box;
  }
  function potsBlock(d) {
    const box = section('rv-h-pots', `Biggest pots (${d.pots.length})`, 'Top five by size in big blinds, won and lost both.');
    const ul = make('ul', undefined, 'rv-list');
    for (const p of d.pots) {
      const li = make('li', undefined, 'rv-item');
      const head = make('div', undefined, 'rv-head');
      head.append(make('strong', `${p.pot_bb} big blinds`, 'rv-kind'), make('span', handLine(p), 'rv-moment'));
      const outcome = p.result === 'even' ? 'You broke even' : `You ${p.result} ${Math.abs(p.net_chips).toLocaleString('en-US')} chips (${Math.abs(Math.round(p.net_bb * 10) / 10)} bb)`;
      li.append(head, make('p', `Pot ${p.pot.toLocaleString('en-US')} chips. ${outcome}, ${p.showdown ? 'at a showdown' : 'without a showdown'}.`, 'rv-label'));
      if (p.reasons.length) li.append(make('p', `${p.listed ? 'In the worth-studying list. ' : ''}${p.reasons.join(' ')}`, 'fine'));
      li.append(openButton(p));
      ul.append(li);
    }
    box.append(ul, make('p', d.rules.pots, 'fine'), make('p', d.rules.reasons, 'fine'));
    return box;
  }
  function quizBlock(d) {
    const q = d.quiz;
    const box = section('rv-h-quiz', 'Quiz questions from this session',
      `${plural(q.answered, 'question', 'questions')} answered: ${q.right} right, ${q.close} close, ${q.missed} missed${q.skipped ? `; ${plural(q.skipped, 'question', 'questions')} skipped` : ''}.`);
    if (q.misses.length) {
      const ul = make('ul', undefined, 'rv-list');
      for (const m of q.misses) {
        const li = make('li', undefined, 'rv-item');
        const head = make('div', undefined, 'rv-head');
        head.append(make('strong', m.kind_name, 'rv-kind'), make('span', `${handLine(m)} · on the ${m.street}`, 'rv-moment'));
        li.append(head);
        for (const p of m.parts) {
          li.append(make('p', p.question, 'rv-label'));
          const answer = p.given === null ? `Your answer is not stored for this question. The true answer: ${p.true}.`
            : `You answered ${p.given}. The true figure: ${p.value === null ? p.true : `${p.value}% (${p.true})`}.`;
          li.append(make('p', answer, 'fine'));
        }
        li.append(openButton(m));
        ul.append(li);
      }
      box.append(ul);
    }
    box.append(make('p', d.rules.quiz, 'fine'));
    return box;
  }
  function allinBlock(d) {
    const a = d.allin, out = d.allin_left_out;
    const label = d.scope === 'today' ? 'Luck in all-ins today, in chips' : 'Luck in all-ins this session, in chips';
    const box = section('rv-h-allin', 'All-in results against expectation');
    if (a) {
      box.append(make('p', `${label}: ${signed(a.total_chips)}`, 'rv-total'));
      const ul = make('ul', undefined, 'rv-list');
      for (const i of a.items) {
        const li = make('li', undefined, 'rv-item');
        const head = make('div', undefined, 'rv-head');
        head.append(make('strong', `Pot ${i.pot.toLocaleString('en-US')} chips (${i.pot_bb} bb)`, 'rv-kind'), make('span', handLine(i), 'rv-moment'));
        li.append(head, make('p', `Expected share of the pot when the money went in: ${i.share_pct}% (${i.expected_chips.toLocaleString('en-US')} chips) against ${plain(i.opponent_cards)}. What happened: ${i.result}, ${i.received_chips.toLocaleString('en-US')} chips received. Won minus expected: ${signed(i.luck_chips)} chips.`, 'rv-label'));
        li.append(openButton(i));
        ul.append(li);
      }
      box.append(ul);
    }
    if (out && (out.without_stored_maths || out.without_known_cards || !out.scanned_all)) {
      const parts = [];
      if (out.without_stored_maths) parts.push(`${plural(out.without_stored_maths, 'all-in hand has', 'all-in hands have')} no stored Decision maths yet (open the session in the Played list and it is worked out)`);
      if (out.without_known_cards) parts.push(`${plural(out.without_known_cards, 'all-in hand has', 'all-in hands have')} no stored share against the hand held`);
      if (!out.scanned_all) parts.push('only the first showdown hands were looked at');
      box.append(make('p', `Left out: ${parts.join('; ')}.`, 'fine'));
    }
    box.append(make('p', d.rules.allin, 'fine'));
    return box;
  }

  // ---------------------------------------------------------------- the note and the reviewed mark
  function noteBlock(d) {
    const box = section('rv-h-note', d.sessions.length > 1 ? 'Your session notes' : 'Your session note');
    for (const s of d.sessions) {
      const wrap = make('div', undefined, 'rv-note');
      const label = make('label', d.sessions.length > 1 ? `Note on the session of ${when(s.started)}` : 'A note on this session, in plain text');
      const area = document.createElement('textarea');
      area.rows = 4;
      area.maxLength = 4000;
      area.value = s.note;
      area.className = 'rv-note-text';
      label.append(area);
      const row = make('div', undefined, 'rv-tools');
      const save = make('button', 'Save note', 'secondary small');
      save.type = 'button';
      save.disabled = true;
      const state = make('span', '', 'fine rv-note-state');
      state.setAttribute('role', 'status');
      area.addEventListener('input', () => { save.disabled = area.value === s.note; V.unsaved[area.value === s.note ? 'delete' : 'add'](s.id); state.textContent = save.disabled ? '' : 'Not saved yet.'; });
      save.onclick = async () => {
        save.disabled = true;
        try {
          const out = await api('review/save-note', { session: s.id, note: area.value });
          s.note = out.note;
          V.unsaved.delete(s.id);
          state.textContent = 'Note saved.';
        } catch (e) { state.textContent = e.message; state.classList.add('error'); save.disabled = false; }
      };
      row.append(save, state);
      wrap.append(label, row);
      box.append(wrap);
    }
    return box;
  }
  function reviewedBlock(d) {
    const box = make('section', undefined, 'rv-sec rv-reviewed');
    const stamp = d.sessions.length ? d.sessions.map(s => s.reviewed).filter(Boolean).sort().slice(-1)[0] : null;
    const btn = make('button', d.reviewed ? 'Clear the reviewed mark' : d.scope === 'today' && d.sessions.length > 1 ? `Mark these ${d.sessions.length} sessions reviewed` : 'Mark this session reviewed', d.reviewed ? 'secondary' : 'primary');
    btn.id = 'rv-reviewed';
    btn.type = 'button';
    const note = make('span', d.reviewed && stamp ? `Marked reviewed ${when(stamp)} (UTC).` : '', 'fine');
    note.setAttribute('role', 'status');
    btn.onclick = async () => {
      btn.disabled = true;
      try {
        await api('review/mark-reviewed', d.scope === 'today' ? { day: d.day, reviewed: !d.reviewed } : { session: d.sessions[0].id, reviewed: !d.reviewed });
        if (window.PlayedHands) PlayedHands.changed();
        await load();
      } catch (e) { note.textContent = e.message; note.classList.add('error'); btn.disabled = false; }
    };
    box.append(btn, note);
    return box;
  }

  // ---------------------------------------------------------------- the page
  function render(d) {
    V.data = d;
    V.unsaved.clear();
    const parts = [];
    $('rv-title').textContent = d.scope === 'today' ? `Review today (${d.day})` : 'Review this session';
    $('rv-empty').hidden = !d.empty;
    $('rv-empty').textContent = d.empty ? (d.scope === 'today' ? `No session started on ${d.day}. Play a hand and it appears here.` : 'That session has no hands.') : '';
    if (!d.empty) {
      parts.push(headerBlock(d));
      if (d.marked.length) parts.push(entryList('rv-h-marked', 'Spots you marked', 'Your Spider sense entries made during these hands, in the order played, with any note you wrote.', d.marked));
      if (d.mistakes.length) parts.push(entryList('rv-h-mistakes', 'Unforgettable mistakes and notes', 'What you wrote on these hands, in the order played.', d.mistakes));
      if (d.pots.length) parts.push(potsBlock(d));
      if (d.quiz) parts.push(quizBlock(d));
      if (d.allin || (d.allin_left_out && (d.allin_left_out.without_stored_maths || d.allin_left_out.without_known_cards))) parts.push(allinBlock(d));
      parts.push(noteBlock(d), reviewedBlock(d));
    }
    $('rv-body').replaceChildren(...parts);
  }
  async function load() {
    const ticket = ++V.ticket;
    say('Loading…');
    try {
      const d = V.target === 'today' ? await api('review/today', {}) : await api('review/session', { session: V.target });
      if (ticket !== V.ticket) return;
      render(d);
      say('');
    } catch (e) { if (ticket === V.ticket) say(e.message, true); }
  }
  function openPage(target) {
    V.target = target;
    V.open = true;
    V.last = target === 'today' ? V.last : target;
    for (const id of ['src-library', 'src-players']) $(id).setAttribute('aria-pressed', 'false');
    $('src-played').setAttribute('aria-pressed', 'true');
    $('played-panel').hidden = true;
    $('hand-list').hidden = true;
    if (window.Leaks) Leaks.close();
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    $('hand-empty').hidden = true;
    if ($('journal-view')) $('journal-view').hidden = true;
    view().hidden = false;
    $('rv-title').focus({ preventScroll: true });
    view().scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    load();
  }
  function closePage(resume) {
    V.open = false;
    view().hidden = true;
    if (resume) { if (window.HandsUI && !HandsUI.resume()) HandsUI.syncEmpty(); $('src-played').click(); }
  }
  const go = target => { const hash = `#hands/review/${target}`; if (location.hash === hash) openPage(target); else location.hash = hash; };
  $('rv-close').onclick = () => closePage(true);
  for (const id of ['src-library', 'src-played', 'src-players']) $(id).addEventListener('click', () => { if (V.open) { V.open = false; view().hidden = true; } });
  window.addEventListener('beforeunload', e => { if (V.open && V.unsaved.size) { e.preventDefault(); e.returnValue = ''; } });
  function route() {
    const parts = location.hash.split('/');
    if (parts[0] === '#hands' && parts[1] === 'review' && (parts[2] === 'today' || SESSION.test(parts[2] || ''))) { if (!V.open || V.target !== parts[2]) openPage(parts[2]); }
  }
  window.addEventListener('hashchange', route);
  if (document.readyState === 'complete') route(); else document.addEventListener('DOMContentLoaded', route);

  // ---------------------------------------------------------------- the entry points
  const today = $('rv-today');
  if (today) today.onclick = () => go('today');
  // The Play tab remembers the last session it recorded a hand in, for the "Review this session" links in its recap and its tournament panel.
  const link = $('goals-recap-review');
  if (link) link.onclick = () => { if (V.last) go(V.last); };
  window.ReviewUI = {
    go,
    finished(view) { const saved = view && view.recorded; if (saved && saved.ok === true && saved.session) { V.last = saved.session; if (link) link.hidden = false; } },
    last: () => V.last,
  };
})();
