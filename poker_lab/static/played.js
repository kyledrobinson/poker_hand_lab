'use strict';
/* Play tab history: every finished hand is saved by the server (see played.py). This file keeps which session the
   page is in, restores the scoreboard after a reload, starts fresh, lists the last hands and manages deleting.
   Nothing here is a solver result. */
(function () {
  const SESSION = 'play.session', NAME = 'play.name';
  const ps = { session: window.prefs.get(SESSION, ''), restored: false, ticket: 0, last: null, confirm: null };
  const signedBb = n => (n > 0 ? '+' : n < 0 ? '−' : '') + Math.abs(Math.round(n * 10) / 10).toString();
  const plain = cards => cards.map(c => (c[0] === 'T' ? '10' : c[0]) + ({ s: '♠', h: '♥', d: '♦', c: '♣' }[c[1]] || '')).join(' ');
  const research = () => Boolean((typeof variantInfo === 'function' && variantInfo() || {}).research);
  const keep = id => { ps.session = id || ''; window.prefs.set(SESSION, ps.session); };

  function note(text, isError) {
    $('record-note').textContent = text || '';
    $('record-note').title = text || '';
    $('record-note').classList.toggle('error', Boolean(isError));
  }

  // ----- name -----
  const nameBox = $('player-name');
  nameBox.value = window.prefs.get(NAME, '');
  nameBox.addEventListener('input', () => window.prefs.set(NAME, nameBox.value.trim().slice(0, 40)));

  // ----- what the Play tab sends and learns -----
  const requestFields = () => {
    const fields = {};
    if (ps.session) fields.session = ps.session;
    if (nameBox.value.trim()) fields.player_name = nameBox.value.trim().slice(0, 40);
    const up = document.getElementById('cards-up');
    if (up && up.checked && !research()) fields.cards_up = true;
    return fields;
  };

  async function load(flags) {
    if (!ps.session) return null;
    try {
      return await api('played/session', { id: ps.session, flags: false });
    } catch (e) {
      return null;
    }
  }

  function describe() {
    const info = $('history-session');
    $('history-note').textContent = 'Every finished hand is saved here and can be opened on the Hands tab under Played (Kuhn and Leduc hands too). A hand is saved when it is dealt and listed as unfinished if you leave it. Folded cards of the bot stay hidden there unless you choose to show them.';
    $('last-hands-open').disabled = $('start-fresh').disabled = false;
  }

  async function refreshSummary() {
    describe();
    const out = await load();
    ps.last = out;
    $('history-session').textContent = out ? `This session: ${out.score.hands} hand${out.score.hands === 1 ? '' : 's'}, net ${signedBb(out.session.net_bb)} bb.`
      : 'This session has no saved hands yet.';
    if (!$('last-hands').hidden) renderLast();
  }

  function renderLast() {
    const out = ps.last;
    const list = $('lh-list');
    list.replaceChildren();
    if (!out || !out.hands.length) { $('lh-summary').textContent = 'No saved hands in this session yet.'; return; }
    $('lh-summary').textContent = `Session net: ${signedBb(out.session.net_bb)} bb over ${out.score.hands} hand${out.score.hands === 1 ? '' : 's'}. Showing the last ${Math.min(10, out.hands.length)}.`;
    for (const row of out.hands.slice(-10).reverse()) {
      const item = el('li');
      const result = el('span', `${signedBb(row.net_bb)} bb`, row.net_chips > 0 ? 'up' : row.net_chips < 0 ? 'down' : '');
      const review = el('button', 'Review', 'linkbtn');
      review.type = 'button';
      review.setAttribute('aria-label', `Review hand ${row.n}`);
      review.onclick = () => { closeLast(); PlayedUI.review(row.session, row.id); };
      item.append(el('span', `#${row.n}`, 'lh-n'), el('span', plain(row.hero_cards), 'lh-cards'), el('span', row.game_name, 'lh-game'), result, review);
      list.append(item);
    }
  }

  function closeLast() {
    $('last-hands').hidden = true;
    $('last-hands-open').setAttribute('aria-expanded', 'false');
  }
  $('last-hands-open').onclick = async () => {
    if (!$('last-hands').hidden) { closeLast(); return; }
    $('last-hands').hidden = false;
    $('last-hands-open').setAttribute('aria-expanded', 'true');
    $('lh-summary').textContent = 'Loading…';
    await refreshSummary();
    renderLast();
  };
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !$('last-hands').hidden) { closeLast(); $('last-hands-open').focus(); } });
  document.addEventListener('click', e => {
    if ($('last-hands').hidden || $('last-hands').contains(e.target) || $('last-hands-open').contains(e.target)) return;
    closeLast();
  });
  $('lh-all').onclick = () => { closeLast(); location.hash = '#hands'; if (window.PlayedHands) PlayedHands.show(ps.session); };

  // ----- start fresh -----
  async function startFresh() {
    if (typeof hand !== 'undefined' && hand && !hand.terminal) { status('Finish this hand first, then start fresh.'); return; }
    if (typeof playBusy !== 'undefined' && playBusy) return;
    try {
      keep((await api('played/new-session', {})).id);
    } catch (e) {
      status(e.message, true);
      return;
    }
    Object.assign(score, { hands: 0, won: 0, net: 0, bb: 0 });
    newTable();                       // a new table forgets the opponent's mood
    resetSolverSession();
    renderScore();
    ps.last = null;
    note('');
    closeLast();
    status('Started a new session. The old one is still under History, in Played hands.');
    if (window.GoalsUI) GoalsUI.recap();
    $('history-session').textContent = 'This session has no saved hands yet.';
  }
  $('start-fresh').onclick = startFresh;
  $('hist-fresh').onclick = startFresh;

  // ----- deleting (the confirmation is in the page, not a browser dialog) -----
  async function askDelete(all) {
    const out = await api('played/list', {});
    let hands = out.total_hands, sessions = out.sessions.length;
    let text;
    if (all) {
      text = hands ? `This removes all ${hands} played hand${hands === 1 ? '' : 's'} in ${sessions} session${sessions === 1 ? '' : 's'}. Also removed with them: the journal notes on those hands, their Decision maths, the between-hands quiz answers, and the players and notes kept from them. Not removed: your library, Open-Face hands, the tournament log (results and stack charts), the tournament tracker, drill and goal records, and your saved mixes.`
        : 'There are no played hands to remove.';
    } else {
      const here = ps.session ? out.sessions.find(s => s.id === ps.session) : null;
      text = here ? `This removes this session: ${here.hands} hand${here.hands === 1 ? '' : 's'}. The hands in your library are not touched.`
        : 'This session has no saved hands, so there is nothing to remove.';
      if (!here) { ps.confirm = null; } else { ps.confirm = { all: false, id: here.id }; }
    }
    if (all && hands) ps.confirm = { all: true };
    if (!ps.confirm) { $('hist-confirm').hidden = false; $('hist-confirm-text').textContent = text; $('hist-confirm-yes').hidden = true; return; }
    $('hist-confirm-text').textContent = text;
    $('hist-confirm-yes').hidden = false;
    $('hist-confirm').hidden = false;
    $('hist-confirm-no').focus();
  }
  $('hist-del-session').onclick = () => { ps.confirm = null; askDelete(false).catch(e => status(e.message, true)); };
  $('hist-del-all').onclick = () => { ps.confirm = null; askDelete(true).catch(e => status(e.message, true)); };
  $('hist-confirm-no').onclick = () => { $('hist-confirm').hidden = true; ps.confirm = null; };
  $('hist-confirm-yes').onclick = async () => {
    const what = ps.confirm;
    $('hist-confirm').hidden = true;
    ps.confirm = null;
    if (!what) return;
    try {
      const out = await api('played/delete', what.all ? { all: true } : { id: what.id });
      if (what.all || what.id === ps.session) keep('');
      Object.assign(score, { hands: 0, won: 0, net: 0, bb: 0 });
      renderScore();
      ps.last = null;
      $('history-session').textContent = `Removed ${out.hands} hand${out.hands === 1 ? '' : 's'} from ${out.sessions} session${out.sessions === 1 ? '' : 's'}.`;
      if (window.PlayedHands) PlayedHands.changed();
    } catch (e) {
      $('history-session').textContent = e.message;
    }
  };

  // ----- hooks called by the Play tab -----
  window.PlayedUI = {
    request: requestFields,
    started(view) {                    // a new hand was dealt: remember which session it belongs to
      if (view.session) keep(view.session);
      if (window.ReadQuiz) ReadQuiz.started();
      if (window.JournalUI) JournalUI.started(view);
      if (window.GoalsUI) GoalsUI.started(view.session);
      note('');
      if (window.Rabbit) Rabbit.clear();
    },
    forget() { keep(''); ps.last = null; note(''); if (window.JournalUI) JournalUI.showRow(false); },
    abandon() {                        // the page is left or the table changed: a hand still in progress becomes "unfinished"
      try { fetch('/api/played/abandon', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: 'play' }), keepalive: true }).catch(() => {}); } catch (e) { /* leaving anyway */ }
    },       // the game or table changed: the next hand opens a new session
    finished(view) {
      if (window.Rabbit) Rabbit.finished(view);
      const saved = view.recorded;
      if (saved && saved.ok) {
        note('');
        const button = el('button', 'Review this hand', 'secondary review-hand');
        button.id = 'review-hand';
        button.type = 'button';
        button.onclick = () => PlayedUI.review(saved.session, saved.id);
        $('actions').append(button);
        // every card that was dealt, folded hands included: shown on the table once the hand is over (it changes nothing that is stored)
        const all = el('button', 'Show all cards', 'secondary show-all-cards');
        all.id = 'show-all-cards';
        all.type = 'button';
        all.onclick = async () => {
          all.disabled = true;
          try {
            const out = await api('played/cards', { session: saved.session, id: saved.id });
            const by = new Map(out.players.map(p => [p.name, p.cards]));
            const ringOn = window.RingPlay && RingPlay.active(), ring = ringOn ? RingPlay.table : null;
            if (ring && ring.frame) {
              ring.show({ ...ring.frame, players: ring.frame.players.map(p => ({ ...p, revealed: true, cards: (by.get(p.name) || []).length ? by.get(p.name) : p.cards })) }, true);
            } else if (window.PlayTable && !view.opponent_hole) {                  // heads-up: the one hand you did not see
              const theirs = out.players.find(p => p.hidden && p.cards.length);
              if (theirs) await PlayTable.reveal(theirs.cards);
            }
            all.textContent = 'All cards shown';
          } catch (error) { all.disabled = false; note(error.message, true); }
        };
        $('actions').append(all);
      } else if (saved && saved.ok === false) {
        note(`This hand was not recorded: ${saved.reason}`, true);
      } else if (saved) {
        note(saved.reason);
      }
      refreshSummary();
      if (window.GoalsUI) GoalsUI.finished();
      if (window.HudUI) HudUI.finished();
      if (window.ReadQuiz) ReadQuiz.finished(view);          // the between-hands question, when the person turned it on (readquiz.js)
      if (window.JournalUI) JournalUI.finished(view);        // "You marked 1 spot in this hand" (journal.js); it stays under the quiz card when that is open
      if (window.ReviewUI) ReviewUI.finished(view);          // remembers the session for the "Review this session" links (review.js)
    },
    review(session, id) {
      location.hash = '#hands';
      if (window.PlayedHands) PlayedHands.review(session, id);
    },
    session: () => ps.session,
    async restore() {
      if (ps.restored) return;
      ps.restored = true;
      describe();
      const out = await load();
      if (!out) { keep(''); return; }
      const only = out.session.games.length === 1 && out.session.games[0] === variantKey;
      if (!only) { keep(''); return; }
      ps.last = out;
      Object.assign(score, { hands: out.score.hands, won: out.score.won, net: out.score.net, bb: out.score.bb });
      renderScore();
      $('history-session').textContent = `This session: ${out.score.hands} hand${out.score.hands === 1 ? '' : 's'}, net ${signedBb(out.session.net_bb)} bb.`;
    },
    describe,
  };
  window.addEventListener('pagehide', () => { if (typeof hand !== 'undefined' && hand && !hand.terminal) PlayedUI.abandon(); });
  window.initPlayed = () => { PlayedUI.restore(); describe(); };
})();
