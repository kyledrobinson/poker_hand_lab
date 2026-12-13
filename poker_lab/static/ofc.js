'use strict';
/* Open-Face Chinese Pineapple on the Play tab (docs/OFC_SPEC.md): you against the practice bot, or against two (three players), no betting, points per hand.
   The rules, scoring, the bot and the saved hands are on the server (ofc.py, ofcbot.py, ofcplay.py); this file draws the board and sends what you confirm.
   Cards are drawn by PokerTable.paintCard (table.js), the same paper, index and suits as the table's cards. Page text is set with textContent only.
   The live helpers state facts (a row's hand name, royalties in finished rows, a warning when the rows as placed can no longer be valid) and never advise. */
(function () {
  const ROWS = ['top', 'middle', 'bottom'];
  const SIZE = { top: 3, middle: 5, bottom: 5 };
  const WORD = { top: 'Top', middle: 'Middle', bottom: 'Bottom' };
  const KEY_ROW = { t: 'top', m: 'middle', b: 'bottom' };
  const RANKS = { 2: 'Two', 3: 'Three', 4: 'Four', 5: 'Five', 6: 'Six', 7: 'Seven', 8: 'Eight', 9: 'Nine', T: 'Ten', J: 'Jack', Q: 'Queen', K: 'King', A: 'Ace' };
  const SUITS = { c: 'clubs', d: 'diamonds', h: 'hearts', s: 'spades' };
  const STORE = 'phl-ofc-session';
  const STORE_PLAYERS = 'phl-ofc-players';
  const SEATS = [{ rows: 'ofc-you-rows', tag: 'ofc-you-tag', sec: 'ofc-you' }, { rows: 'ofc-opp-rows', tag: 'ofc-opp-tag', sec: 'ofc-opp', name: 'ofc-opp-name', big: 'ofc-opp-big' },
    { rows: 'ofc-opp2-rows', tag: 'ofc-opp2-tag', sec: 'ofc-opp2', name: 'ofc-opp2-name', big: 'ofc-opp2-big' }];
  const S = { on: false, players: 2, choice: 2, big: null, session: null, view: null, staged: {}, discardPick: null, selected: null, busy: false, ticket: 0, facts: null, replay: null, list: [], said: '', fresh: [], hist: { session: null, offset: null, count: 0, total: 0 }, sess: { offset: 0, count: 0, list: [] } };
  const PAGE = 50;                                        // the server's page: more hands or sessions are reached with the pager buttons

  const theme = () => window.gameTheme('pine');
  const signed = n => (n > 0 ? '+' : n < 0 ? '−' : '') + Math.abs(n);
  const cardName = face => `${RANKS[face[0]]} of ${SUITS[face[1]]}`;
  const hand = () => (S.view ? S.view.hand : null);
  // how many players the board on screen has: a replayed hand's own, else the session's, else the choice for the next session
  const seatCount = () => (S.replay ? S.replay.record.rows.length : S.view ? S.players : S.choice);
  const seatWord = (side, n) => (side === 0 ? 'You' : n === 3 ? `Opponent ${side}` : 'The opponent');
  const seatLower = (side, n) => (side === 0 ? 'you' : n === 3 ? `opponent ${side}` : 'the opponent');
  const stagedCount = () => Object.keys(S.staged).length;

  // ---------------------------------------------------------------- cards
  function paint(face) {
    const c = document.createElement('canvas');
    c.setAttribute('aria-hidden', 'true');
    window.PokerTable.paintCard(c, face, theme());
    return c;
  }
  function cardEl(face, tag, cls) {                       // a face-up card; a button when it can be tapped
    const e = el(tag || 'span', undefined, 'ofc-card' + (cls ? ' ' + cls : ''));
    if (tag === 'button') e.type = 'button';
    e.dataset.card = face;
    e.setAttribute('aria-label', cardName(face));
    if (tag !== 'button') e.setAttribute('role', 'img');
    e.append(paint(face));
    return e;
  }
  function backEl(cls) {
    const e = el('span', undefined, 'ofc-card back' + (cls ? ' ' + cls : ''));
    e.setAttribute('role', 'img');
    e.setAttribute('aria-label', 'A card face down');
    e.append(paint(null));
    return e;
  }
  const slotEl = () => el('span', undefined, 'ofc-slot');

  // ---------------------------------------------------------------- what can be done now
  function maxPlace() {
    const h = hand();
    if (!h || !h.pending.length) return 0;
    return h.kind === 'initial' ? 5 : h.kind === 'draw' ? 2 : 13;
  }
  function tray() { const h = hand(); return h ? h.pending.filter(c => !(c in S.staged)) : []; }
  function discardCard() {
    const h = hand();
    if (!h || h.kind !== 'draw') return null;
    const left = tray();
    if (S.discardPick && left.includes(S.discardPick)) return S.discardPick;
    if (stagedCount() === 2 && left.length === 1) return left[0];
    return null;
  }
  function ready() {
    const h = hand();
    if (S.busy || S.replay || !h || h.terminal || !h.pending.length) return false;
    if (h.kind === 'draw') return stagedCount() === 2 && discardCard() !== null;
    return stagedCount() === maxPlace();
  }
  function rowRoom(row) {
    const h = hand();
    const have = (h ? h.rows[0][row].length : 0) + Object.values(S.staged).filter(r => r === row).length;
    return SIZE[row] - have;
  }
  const foulNow = () => Boolean(S.facts && S.facts.placed === 13 && S.facts.valid === false);

  // ---------------------------------------------------------------- staging
  function select(face) {
    if (S.busy || S.replay || !hand() || !tray().includes(face)) return;
    S.selected = S.selected === face ? null : face;
    render();
  }
  function place(face, row) {
    const h = hand();
    if (S.busy || S.replay || !h || !h.pending.includes(face) || face in S.staged) return false;
    if (stagedCount() >= maxPlace()) { say(h.kind === 'draw' ? 'Two cards are placed already: take one back first, or press Confirm.' : 'Every card that can be placed is placed.'); return false; }
    if (face === discardCard()) { say('That card is marked as the discard. Take a placed card back to change which one it is.'); return false; }
    if (rowRoom(row) <= 0) { say(`The ${row} row is full.`); return false; }
    S.staged[face] = row;
    if (S.discardPick === face) S.discardPick = null;
    S.selected = null;
    stagedChanged();
    return true;
  }
  function unstage(face) {
    if (S.busy || S.replay || !(face in S.staged)) return;
    delete S.staged[face];
    S.selected = null;
    stagedChanged();
  }
  function undo() {
    if (S.busy || S.replay || !stagedCount() && !S.discardPick) return;
    S.staged = {};
    S.discardPick = null;
    S.selected = null;
    stagedChanged();
  }
  function markDiscard(face) {
    const h = hand();
    if (!h || h.kind !== 'draw' || S.busy || S.replay) return;
    const c = face || S.selected;
    if (!c || !tray().includes(c)) { say('Pick a card in the tray first.'); return; }
    if (stagedCount() === 2 && c !== discardCard()) { say('Two cards are placed already: take one back first.'); return; }
    S.discardPick = c;
    S.selected = null;
    stagedChanged();
  }
  let factsTimer = null;
  function stagedChanged() {
    S.facts = S.view && S.view.facts ? S.view.facts : null;
    render();
    if (!stagedCount()) { S.ticket += 1; return; }
    const ticket = ++S.ticket;
    clearTimeout(factsTimer);
    factsTimer = setTimeout(async () => {
      const rows = Object.fromEntries(ROWS.map(r => [r, [...hand().rows[0][r], ...Object.keys(S.staged).filter(c => S.staged[c] === r)]]));
      try {
        const facts = await api('ofc/check', { session: S.session, rows });
        if (ticket === S.ticket) { S.facts = facts; render(); }
      } catch (e) { /* the helpers are a convenience: a failed look says nothing */ }
    }, 60);
  }

  // ---------------------------------------------------------------- talking to the server
  function say(text) { S.said = text || ''; const p = $('ofc-status'); if (p) p.textContent = S.said || statusText(); }
  function remember(id) { S.session = id; try { if (id) localStorage.setItem(STORE, id); else localStorage.removeItem(STORE); } catch (e) { /* private browsing */ } }
  function describeMoves(moves) {
    return (moves || []).map(m => {
      const who = seatWord(m.seat || 1, S.players);
      return m.kind === 'fantasyland' ? `${who} set a Fantasyland hand face down.` : m.kind === 'initial' ? `${who} placed five cards.` : `${who} placed two cards and discarded one.`;
    }).join(' ');
  }
  function apply(view) {
    S.view = view;
    S.players = view.players || 2;
    setChoice(S.players);
    S.staged = {}; S.discardPick = null; S.selected = null; S.facts = view.facts || null;
    S.ticket += 1;
    S.said = describeMoves(view.moves);
    S.fresh = (view.moves || []).flatMap(m => (m.placed || []).map(p => p[0]));
    remember(view.session);
    render();
    if (!view.hand.terminal && window.matchMedia('(max-width: 720px), (pointer: coarse) and (max-height: 520px)').matches) $('ofc-board').scrollIntoView({ block: 'start' });
    S.hist.session = null; S.hist.offset = null;
    if (view.hand.terminal) { loadList(); loadSessions(); }
  }
  async function run(work) {
    if (S.busy) return;
    S.busy = true;
    $('ofc-status').textContent = 'The opponent is thinking…';
    render();
    try {
      await work();
    } catch (e) {
      S.busy = false;
      say(e.message);
      render();
      return;
    }
    S.busy = false;
    render();
  }
  async function deal() {
    const h = hand();
    if (S.replay || (h && !h.terminal)) return;
    await run(async () => {
      let view;
      try {
        view = await api('ofc/deal', S.session ? { session: S.session } : { players: S.choice });
      } catch (e) {
        if (!S.session || !/unknown session/i.test(e.message)) throw e;
        remember(null);                                              // the table was forgotten (a restart with nothing saved): start a new session
        S.view = null;
        view = await api('ofc/deal', {});
      }
      apply(view);
    });
  }
  async function confirm() {
    if (!ready()) return;
    const placements = Object.entries(S.staged);
    const discard = discardCard();
    await run(async () => {
      try {
        apply(await api('ofc/place', { session: S.session, placements, discard }));
      } catch (e) {
        if (/unknown session|no hand in play/i.test(e.message)) { S.view = null; remember(null); render(); }
        throw e;
      }
    });
  }
  async function newSession() {
    if (S.busy) return;
    closeReplay();
    remember(null);
    S.view = null; S.list = []; S.staged = {}; S.facts = null; S.big = null; S.said = 'A new session: the running total starts again at 0. Press Deal.';
    S.hist = { session: null, offset: null, count: 0, total: 0 };
    render();
    renderHistory();
    loadSessions();
  }
  const viewed = () => S.hist.session || S.session;
  async function loadList(offset) {                       // the hands of the viewed session, one page; with no offset the last page
    const id = viewed();
    if (!id) { S.list = []; S.hist.count = 0; renderHistory(); return; }
    if (offset !== undefined) S.hist.offset = offset;
    try {
      let out = await api('ofc/list', { session: id, offset: S.hist.offset === null ? 0 : S.hist.offset, limit: PAGE });
      if (S.hist.offset === null && out.count > PAGE) out = await api('ofc/list', { session: id, offset: Math.floor((out.count - 1) / PAGE) * PAGE, limit: PAGE });
      S.list = out.hands; S.hist.count = out.count; S.hist.offset = out.offset; S.hist.total = out.total;
      if (!out.hands.length && out.count && out.offset > 0) { S.hist.offset = Math.max(0, out.offset - PAGE); return loadList(); }
    } catch (e) { S.list = []; S.hist.count = 0; }
    renderHistory();
  }
  async function loadSessions(offset) {                   // every saved session, newest first, one page
    if (offset !== undefined) S.sess.offset = offset;
    try {
      let out = await api('ofc/list', { offset: S.sess.offset, limit: PAGE });
      if (!out.sessions.length && out.count && out.offset > 0) out = await api('ofc/list', { offset: Math.floor((out.count - 1) / PAGE) * PAGE, limit: PAGE });
      S.sess = { offset: out.offset, count: out.count, list: out.sessions };
    } catch (e) { S.sess = { offset: 0, count: 0, list: [] }; }
    renderHistory();
  }
  let askingBtn = null;                                   // the site's in-page confirmation (as in drills.js): the first click asks, a second click within four seconds deletes
  function confirmClick(btn, run) {
    if (askingBtn === btn) { askingBtn = null; run(); return; }
    askingBtn = btn;
    const old = btn.textContent;
    btn.textContent = 'Really delete? Click again';
    setTimeout(() => { if (askingBtn === btn) { askingBtn = null; btn.textContent = old; } }, 4000);
  }
  async function removeHands(session, n) {                // one hand (n) or the whole session
    if (S.busy) return;
    try {
      const out = await api('ofc/delete', n ? { session, n } : { session });
      const mine = session === S.session;
      if (mine && (!n || !out.remaining)) { S.replay = null; remember(null); S.view = null; S.list = []; S.hist.session = null; S.hist.offset = null; }
      else if (mine) { S.replay = null; S.view = null; }              // the session goes on from the hands that are left: Deal continues it
      else if (S.hist.session === session && !out.remaining) { S.hist.session = null; S.hist.offset = null; }
      S.said = n ? `Hand ${n} removed.${mine && out.remaining ? ' Press Deal to go on with the session; its total is worked out again from the hands that are left.' : ''}` : `Session removed: ${out.deleted} hand${out.deleted === 1 ? '' : 's'}.`;
      await Promise.all([loadList(), loadSessions()]);
      render();
    } catch (e) { say(e.message); }
  }

  async function removeAll() {                            // every Open-Face hand of the account: only these, nothing else
    if (S.busy) return;
    try {
      const out = await api('ofc/delete', { all: true });
      S.replay = null; remember(null); S.view = null; S.list = []; S.hist.session = null; S.hist.offset = null;
      S.said = `Removed all your Open-Face hands: ${out.deleted} hand${out.deleted === 1 ? '' : 's'}.`;
      await Promise.all([loadList(), loadSessions()]);
      render();
    } catch (e) { say(e.message); }
  }

  // ---------------------------------------------------------------- rendering
  function statusText() {
    const h = hand();
    if (S.replay) return '';
    if (!h) return 'Open-Face Chinese Pineapple against a practice bot. Press Deal.';
    if (h.terminal) return `Hand ${h.number} is over. ${S.view.totals ? 'Session total ' + signed(S.view.totals.you) + '.' : ''}`;
    const n = seatCount();
    const lead = n === 3 ? `${h.button === 0 ? 'You have' : `Opponent ${h.button} has`} the button; play goes round from the player left of it, and the button acts last.`
      : h.button === 0 ? 'You have the button, so the opponent acts first.' : 'The opponent has the button, so you act first.';
    if (h.kind === 'fantasyland') return `Hand ${h.number}. Fantasyland: set 13 of your ${h.pending.length} cards; the other ${h.pending.length - 13} are discarded.`;
    if (h.kind === 'initial') return `Hand ${h.number}. ${lead} Place all five cards.`;
    return `Hand ${h.number}, round ${h.round + 1} of 5. Place two cards; the third is discarded.`;
  }
  function describeRow(owner, row, cards, facts) {
    const f = facts && facts.rows ? facts.rows[row] : null;
    const name = f ? f.name : '';
    return `${owner} ${row} row: ${cards.length} of ${SIZE[row]} cards${name ? ', ' + name : ''}`;
  }
  function renderSeat(side) {                              // side 0 you, 1 the first opponent, 2 the second (three players)
    const h = hand();
    const you = side === 0;
    const n = seatCount();
    const seat = SEATS[side];
    const box = $(seat.rows);
    const frame = S.replay ? S.replay.frames[S.replay.i] : null;
    const hidden = !frame && h && h.hidden_rows[side];
    const seen = !frame && S.view ? (S.view.seat_names ? S.view.seat_names[String(side)] : side === 1 ? S.view.opp_names : null) : null;
    const names = you ? (S.facts && S.facts.rows ? S.facts : null) : (seen ? { rows: Object.fromEntries(ROWS.map(r => [r, { name: seen[r], royalty: 0, full: false }])) } : null);
    const pinned = frame ? (S.replay.i === S.replay.frames.length - 1 ? S.replay.record.result : null) : (h && h.terminal && h.result ? h.result : null);
    box.replaceChildren(...ROWS.map(row => {
      const wrap = el('div', undefined, 'ofc-row');
      wrap.dataset.row = row;
      wrap.setAttribute('role', 'group');
      let cards = frame ? frame.rows[side][row] : h ? h.rows[side][row] : [];
      const stagedHere = you && !frame ? Object.keys(S.staged).filter(c => S.staged[c] === row) : [];
      wrap.setAttribute('aria-label', describeRow(you ? 'Your' : n === 3 ? `Opponent ${side}'s` : "The opponent's", row, hidden ? new Array(h.placed[side] === 13 ? SIZE[row] : 0) : cards.concat(stagedHere), names));
      const label = you && !frame ? el('button', WORD[row], 'ofc-rowbtn') : el('span', undefined, 'ofc-rowlabel');
      if (!(you && !frame)) label.append(el('span', WORD[row], 'ofc-lfull'), el('span', WORD[row][0], 'ofc-lshort'));      // an opponent's compact board (three players, a phone) shows T, M, B
      if (you && !frame) {
        label.type = 'button';
        label.dataset.row = row;
        label.setAttribute('aria-label', `Place the selected card on the ${row} row`);
        label.onclick = () => { if (S.selected) place(S.selected, row); else say('Pick a card in the tray first.'); };
      }
      const slots = el('div', undefined, 'ofc-slots');
      if (hidden) {
        const count = h.placed[side] === 13 ? SIZE[row] : 0;
        for (let i = 0; i < SIZE[row]; i += 1) slots.append(i < count ? backEl() : slotEl());
      } else {
        cards.forEach(c => slots.append(cardEl(c, 'span', S.fresh.includes(c) && !you ? 'fresh' : '')));
        stagedHere.forEach(c => {
          const b = cardEl(c, 'button', 'staged');
          b.setAttribute('aria-label', `${cardName(c)}, placed on the ${row} row. Press to take it back`);
          b.onclick = () => unstage(c);
          slots.append(b);
        });
        for (let i = cards.length + stagedHere.length; i < SIZE[row]; i += 1) slots.append(slotEl());
      }
      if (you && !frame) {
        wrap.classList.toggle('open', Boolean(S.selected) && rowRoom(row) > 0);
        slots.onclick = ev => { if (ev.target.closest('button.staged')) return; if (S.selected) place(S.selected, row); };
        wrap.ondragover = ev => { if (rowRoom(row) > 0) { ev.preventDefault(); wrap.classList.add('drop'); } };
        wrap.ondragleave = () => wrap.classList.remove('drop');
        wrap.ondrop = ev => { ev.preventDefault(); wrap.classList.remove('drop'); const face = ev.dataTransfer.getData('text/plain'); if (face) place(face, row); };
      }
      const caption = el('span', undefined, 'ofc-handname');
      const info = pinned ? pinned.names[side][row] : names && names.rows ? names.rows[row] : null;
      if (typeof info === 'string') caption.textContent = info;
      else if (info && info.name) caption.textContent = info.name + (info.full && info.royalty ? ` · royalty ${info.royalty}` : '');
      else if (hidden) caption.textContent = 'face down';
      if (pinned && pinned.valid[side] && pinned.royalties[side][row]) caption.textContent += ` · royalty ${pinned.royalties[side][row]}`;
      wrap.append(label, slots, caption);
      return wrap;
    }));
  }
  function renderSeats() {                                  // which boards are on screen: yours, one opponent's or two
    const n = seatCount();
    $('ofc-board').classList.toggle('three', n === 3);
    $('ofc-opp2').hidden = n !== 3;
    if (n !== 3) S.big = null;
    $('ofc-opp-name').textContent = n === 3 ? 'Opponent 1' : 'Opponent';
    $('ofc-opp').setAttribute('aria-label', n === 3 ? "Opponent 1's rows" : "The opponent's rows");
    [1, 2].forEach(side => {
      const sec = $(SEATS[side].sec), b = $(SEATS[side].big);
      sec.classList.toggle('enl', S.big === side);
      b.hidden = n !== 3;
      b.textContent = S.big === side ? 'Close' : 'Enlarge';
      b.setAttribute('aria-expanded', String(S.big === side));
      b.setAttribute('aria-label', `${S.big === side ? 'Close' : 'Enlarge'} the board of opponent ${side}`);
      b.onclick = ev => { ev.stopPropagation(); toggleBig(side); };
      sec.onclick = ev => { if (n === 3 && !ev.target.closest('button') && window.matchMedia('(max-width: 720px)').matches) toggleBig(side); };       // on a phone a tap on a compact board enlarges it
    });
  }
  function toggleBig(side) { S.big = S.big === side ? null : side; render(); }
  const opponentDiscards = h => (h.discards || []).slice(1).flat();
  function renderTray() {
    const h = hand();
    const box = $('ofc-tray');
    const frame = S.replay ? S.replay.frames[S.replay.i] : null;
    const label = $('ofc-tray-label');
    if (frame) {
      label.textContent = frame.p === null ? 'The deal: nothing is placed yet.' : `${frame.p === 0 ? 'You were' : seatCount() === 3 ? `Opponent ${frame.p} was` : 'The opponent was'} dealt:`;
      box.replaceChildren(...frame.dealt.map(c => {
        const placed = frame.placed.some(p => p[0] === c);
        const e = cardEl(c, 'span', placed ? 'placed' : 'thrown');
        return e;
      }));
      return;
    }
    const left = tray();
    const discard = discardCard();
    $('ofc-traybox').classList.toggle('many', left.length > 6);
    if (!h || h.terminal || !h.pending.length) {
      label.textContent = h && h.terminal ? (seatCount() === 3 ? `The opponents' discards:` : `The opponent's discards:`) : 'Your dealt cards will be here.';
      box.replaceChildren(...(h && h.terminal ? opponentDiscards(h).map(c => cardEl(c, 'span', 'thrown small')) : []));
      return;
    }
    const count = left.length;
    label.textContent = h.kind === 'fantasyland'
      ? `${count} cards in the tray. ${count > 13 - stagedCount() ? `${count - (13 - stagedCount())} will be discarded.` : ''}`
      : h.kind === 'initial' ? `${count} card${count === 1 ? '' : 's'} to place.` : discard ? `One discard marked: ${cardName(discard)}.` : `${count} cards: place two, the third is thrown away.`;
    box.replaceChildren(...left.map((c, i) => {
      const b = cardEl(c, 'button', (S.selected === c ? 'selected ' : '') + (c === discard ? 'discard' : ''));
      b.draggable = true;
      b.dataset.n = String(i + 1);
      b.setAttribute('aria-pressed', String(S.selected === c));
      b.setAttribute('aria-label', `${i < 9 ? `Card ${i + 1}: ` : ''}${cardName(c)}${c === discard ? ', marked as the discard' : ''}`);
      b.onclick = () => select(c);
      b.ondragstart = ev => { ev.dataTransfer.setData('text/plain', c); ev.dataTransfer.effectAllowed = 'move'; S.selected = null; };
      if (i < 9) b.append(el('small', String(i + 1), 'ofc-num'));
      if (c === discard) b.append(el('small', 'discard', 'ofc-flag'));
      return b;
    }));
  }
  function renderFacts() {
    const box = $('ofc-facts');
    const h = hand();
    if (S.replay || !h || h.terminal || !h.pending.length) { box.replaceChildren(); return; }
    const f = S.facts;
    const lines = [];
    if (f) {
      lines.push(el('p', `Royalties in finished rows: ${f.royalties}.`, 'ofc-roy'));
      if (f.valid === false) lines.push(el('p', 'Foul: with these 13 cards bottom is not at least middle, or middle is not at least top. A fouled hand loses every row and scores no royalties. You can still confirm it.', 'ofc-warn'));
      else if (f.cannot_be_valid) lines.push(el('p', 'Foul warning: the rows as placed can no longer make a valid hand (bottom at least middle, middle at least top).', 'ofc-warn'));
      else if (f.valid === true && f.fantasyland_cards) lines.push(el('p', `These rows would earn Fantasyland: ${f.fantasyland_cards} cards next hand.`, 'ofc-good'));
    }
    box.replaceChildren(...lines);
  }
  function resultList(h) {
    const r = h.result;
    const ul = el('ul', undefined, 'ofc-res');
    ROWS.forEach(row => {
      const win = r.rows[row];
      const roy = [0, 1].map(i => (r.valid[i] && r.royalties[i][row] ? ` (royalty ${r.royalties[i][row]})` : ''));
      const li = el('li');
      li.append(el('strong', `${WORD[row]}: ${win > 0 ? 'you win' : win < 0 ? 'you lose' : 'no points'}`, win > 0 ? 'up' : win < 0 ? 'down' : ''),
        el('span', ` · ${r.names[0][row]}${roy[0]} v ${r.names[1][row]}${roy[1]}`));
      ul.append(li);
    });
    return ul;
  }
  function pairingList(h) {                                // three players: one line for each pairing you are in, and the one between the bots
    const r = h.result;
    const ul = el('ul', undefined, 'ofc-res ofc-pairs');
    const order = [...r.pairings.filter(x => x.seats[0] === 0), ...r.pairings.filter(x => x.seats[0] !== 0)];
    order.forEach(x => {
      const [i, j] = x.seats;
      const mine = i === 0;
      const pts = x.points[0];
      const word = k => (k > 0 ? `${seatLower(i, 3)} wins` : k < 0 ? `${seatLower(j, 3)} wins` : 'tied');
      const li = el('li');
      li.append(el('strong', `${seatWord(i, 3)} v ${seatLower(j, 3)}: ${mine ? (pts > 0 ? 'you win' : pts < 0 ? 'you lose' : 'no points') : `${signed(pts)} / ${signed(x.points[1])}`} ${mine ? signed(pts) : ''}`.trim(), mine ? (pts > 0 ? 'up' : pts < 0 ? 'down' : '') : ''));
      ROWS.forEach(row => li.append(el('span', `${WORD[row]}: ${word(x.rows[row])}`, 'ofc-prow')));       // one short line for each row of the pairing
      li.append(el('span', `${x.scoop ? `Scoop ${signed(x.scoop)} · ` : ''}Royalties ${x.royalty_total[0]} v ${x.royalty_total[1]}`, 'ofc-prow'));
      ul.append(li);
    });
    return ul;
  }
  function renderResult() {
    const box = $('ofc-result');
    const h = hand();
    $('ofc-board').classList.remove('over');                  // 'over': the hand is finished and its result is showing (the page makes room for it)
    if (S.replay || !h || !h.terminal || !h.result) { box.hidden = true; box.replaceChildren(); return; }
    const r = h.result, v = S.view;
    const n = seatCount();
    const lines = [el('h3', `Hand ${h.number}: ${r.points[0] > 0 ? 'you win' : r.points[0] < 0 ? 'you lose' : 'no points'} ${signed(r.points[0])}`)];
    if (n === 3) {
      lines.push(el('p', `Session total: you ${signed(v.totals.you)}, opponent 1 ${signed(v.totals.bot)}, opponent 2 ${signed(v.totals.bot2)}.`, 'ofc-total-line'));
      lines.push(pairingList(h));
      const notes = [];
      notes.push(`Your total for the hand is the sum of your two pairings: ${r.pairings.filter(x => x.seats[0] === 0).map(x => signed(x.points[0])).join(' and ')} makes ${signed(r.points[0])}. The three totals add up to zero: ${r.points.map((p, k) => `${seatLower(k, 3)} ${signed(p)}`).join(', ')}.`);
      r.valid.forEach((ok, k) => { if (!ok) notes.push(`${seatWord(k, 3)} fouled${r.foul_why && r.foul_why[k] ? ` (${r.foul_why[k]})` : ''}: ${k === 0 ? 'you lose' : `${seatLower(k, 3)} loses`} every row in both pairings and ${k === 0 ? 'keep' : 'keeps'} no royalties.`); });
      r.earned.forEach((e, k) => { if (e) notes.push(`${seatWord(k, 3)} earned Fantasyland: ${r.fantasyland_next[k]} cards next hand.`); });
      r.stays.forEach((e, k) => { if (e) notes.push(`${seatWord(k, 3)} ${k === 0 ? 'stay' : 'stays'} in Fantasyland: ${r.fantasyland_next[k]} cards next hand.`); });
      lines.push(...notes.map(t => el('p', t, 'ofc-note')));
      box.replaceChildren(...lines);
      box.hidden = false;
      $('ofc-board').classList.add('over');
      return;
    }
    lines.push(el('p', `Session total: you ${signed(v.totals.you)}, the opponent ${signed(v.totals.bot)}.`, 'ofc-total-line'));
    lines.push(resultList(h));
    const notes = [];
    if (!r.valid[0] && !r.valid[1]) notes.push('Both hands fouled: the hand scores 0 and there are no royalties.');
    else if (!r.valid[0]) notes.push('You fouled: you lose every row (6 points to the opponent) and keep no royalties.');
    else if (!r.valid[1]) notes.push('The opponent fouled: you scoop (6 points) and keep your royalties.');
    else if (r.scoop) notes.push(r.scoop > 0 ? 'You won all three rows: a scoop, 3 extra points.' : 'The opponent won all three rows: a scoop, 3 extra points to them.');
    notes.push(`Row points ${signed(r.rows_points)}${r.scoop ? `, scoop ${signed(r.scoop)}` : ''}, royalties ${r.royalty_total[0]} for you and ${r.royalty_total[1]} for the opponent.`);
    if (r.earned[0]) notes.push(`You earned Fantasyland: ${r.fantasyland_next[0]} cards next hand.`);
    else if (r.stays[0]) notes.push(`You stay in Fantasyland: ${r.fantasyland_next[0]} cards next hand.`);
    else if (h.fantasyland[0]) notes.push('You are out of Fantasyland.');
    if (r.earned[1]) notes.push(`The opponent earned Fantasyland: ${r.fantasyland_next[1]} cards next hand.`);
    else if (r.stays[1]) notes.push(`The opponent stays in Fantasyland: ${r.fantasyland_next[1]} cards next hand.`);
    lines.push(...notes.map(t => el('p', t, 'ofc-note')));
    box.replaceChildren(...lines);
    box.hidden = false;
    $('ofc-board').classList.add('over');
  }
  function renderBar() {
    const h = hand(), v = S.view;
    $('ofc-status').textContent = S.busy ? 'The opponent is thinking…' : [S.said, S.replay ? S.replay.text : statusText()].filter(Boolean).join(' ');
    $('ofc-hand-points').textContent = h && h.terminal && h.result ? signed(h.result.points[0]) : '0';
    $('ofc-total').textContent = v && v.totals ? signed(v.totals.you) : '0';
    $('ofc-hands').textContent = v ? String(v.hands_played) : '0';
    const cls = n => (n > 0 ? 'up' : n < 0 ? 'down' : '');
    $('ofc-hand-points').className = h && h.terminal && h.result ? cls(h.result.points[0]) : '';
    $('ofc-total').className = v && v.totals ? cls(v.totals.you) : '';
    const tag = (side) => {
      if (!h || side >= h.rows.length) return '';
      const bits = [];
      if (h.button === side) bits.push('button');
      if (h.fantasyland[side]) bits.push(`Fantasyland ${h.fantasyland[side]}`);
      if (side >= 1 && h.discard_counts[side]) bits.push(`${h.discard_counts[side]} discarded`);
      if (h.terminal && h.result && !h.result.valid[side]) bits.push(`Fouled${h.result.foul_why && h.result.foul_why[side] ? ': ' + h.result.foul_why[side] : ''}`);
      if (h.terminal && h.result && h.rows.length === 3) bits.push(`${signed(h.result.points[side])} this hand`);
      return bits.join(' · ');
    };
    SEATS.forEach((seat, side) => { $(seat.tag).textContent = tag(side); });
  }
  function renderButtons() {
    const h = hand();
    const live = !S.replay;
    const inHand = Boolean(h && !h.terminal);
    const confirmB = $('ofc-confirm'), undoB = $('ofc-undo'), discardB = $('ofc-discard'), dealB = $('ofc-deal');
    $('ofc-traybox').hidden = !live || !h || (h.terminal && !opponentDiscards(h).length);
    confirmB.disabled = !ready();
    confirmB.firstChild.textContent = foulNow() ? 'Confirm this foul ' : 'Confirm ';
    undoB.disabled = S.busy || !live || (!stagedCount() && !S.discardPick);
    discardB.hidden = !(h && h.kind === 'draw' && inHand);
    discardB.disabled = S.busy || !S.selected || !inHand;
    dealB.disabled = S.busy || inHand || !live;
    dealB.firstChild.textContent = h && h.terminal ? 'Deal the next hand ' : 'Deal a hand ';
    $('ofc-new').disabled = S.busy || (!S.session && !h);
    document.querySelectorAll('#ofc-traybox .ofc-buttons').forEach(n => { n.hidden = !live || !inHand; });
    $('ofc-tray').hidden = !live;
  }
  function renderHistory() {
    const box = $('ofc-hand-list');
    const id = viewed();
    $('ofc-history-note').textContent = S.list.length ? (id === S.session ? 'Hands of the session you are playing.' : 'Hands of a past session.') : 'No finished hands in this session yet.';
    box.replaceChildren(...S.list.map(x => {
      const li = el('li');
      const three = x.players === 3;
      const text = three
        ? `Hand ${x.n} (3 players): you ${signed(x.you)}, opponent 1 ${signed(x.bot)}, opponent 2 ${signed(x.bot2)}, total ${signed(x.total)}${x.you_foul ? ' · you fouled' : ''}${x.bot_foul ? ' · opponent 1 fouled' : ''}${x.bot2_foul ? ' · opponent 2 fouled' : ''}${x.you_fantasyland ? ' · you in Fantasyland' : ''}${x.bot_fantasyland ? ' · opponent 1 in Fantasyland' : ''}${x.bot2_fantasyland ? ' · opponent 2 in Fantasyland' : ''}`
        : `Hand ${x.n}: you ${signed(x.you)}, opponent ${signed(x.bot)}, total ${signed(x.total)}${x.you_foul ? ' · you fouled' : ''}${x.bot_foul ? ' · opponent fouled' : ''}${x.you_fantasyland ? ' · you in Fantasyland' : ''}${x.bot_fantasyland ? ' · opponent in Fantasyland' : ''}`;
      const b = el('button', 'Replay', 'secondary small');
      b.type = 'button';
      b.setAttribute('aria-label', `Replay hand ${x.n}`);
      b.onclick = () => openReplay(x.n);
      const d = el('button', 'Delete', 'secondary small');
      d.type = 'button';
      d.setAttribute('aria-label', `Delete hand ${x.n}`);
      d.onclick = () => confirmClick(d, () => removeHands(id, x.n));
      li.append(el('span', text), ' ', b, ' ', d);
      return li;
    }));
    const pages = Math.ceil(S.hist.count / PAGE);
    const here = Math.floor((S.hist.offset || 0) / PAGE) + 1;
    $('ofc-hand-pager').hidden = pages < 2;
    $('ofc-hand-page').textContent = `Hands ${(S.hist.offset || 0) + 1} to ${(S.hist.offset || 0) + S.list.length} of ${S.hist.count} (page ${here} of ${pages})`;
    $('ofc-hand-prev').disabled = here <= 1;
    $('ofc-hand-next').disabled = here >= pages;
    const del = $('ofc-delete-session');
    $('ofc-hand-actions').hidden = !S.list.length;
    del.onclick = () => confirmClick(del, () => removeHands(id, null));
    $('ofc-sessions-note').textContent = S.sess.list.length ? '' : 'No saved sessions yet.';
    $('ofc-session-list').replaceChildren(...S.sess.list.map(x => {
      const li = el('li');
      const when = new Date(x.started);
      const day = Number.isNaN(when.getTime()) ? x.started : when.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
      const open = el('button', 'Show hands', 'secondary small');
      open.type = 'button';
      open.setAttribute('aria-label', `Show the hands of the session of ${day}`);
      open.onclick = () => { S.hist.session = x.session; S.hist.offset = null; loadList(); };
      const rm = el('button', 'Delete', 'secondary small');
      rm.type = 'button';
      rm.setAttribute('aria-label', `Delete the session of ${day}`);
      rm.onclick = () => confirmClick(rm, () => removeHands(x.session, null));
      const who = x.players === 3 ? `3 players, you ${signed(x.you)}, opponent 1 ${signed(x.bot)}, opponent 2 ${signed(x.bot2)}` : `you ${signed(x.you)}, opponent ${signed(x.bot)}`;
      li.append(el('span', `${day}: ${x.hands} hand${x.hands === 1 ? '' : 's'}, ${who}${x.session === S.session ? ' (playing now)' : ''}`), ' ', open, ' ', rm);
      return li;
    }));
    const spages = Math.ceil(S.sess.count / PAGE);
    const shere = Math.floor(S.sess.offset / PAGE) + 1;
    $('ofc-session-pager').hidden = spages < 2;
    $('ofc-session-page').textContent = `Sessions ${S.sess.offset + 1} to ${S.sess.offset + S.sess.list.length} of ${S.sess.count} (page ${shere} of ${spages})`;
    $('ofc-session-prev').disabled = shere <= 1;
    $('ofc-session-next').disabled = shere >= spages;
  }
  function render() {
    if (!S.on) return;
    syncSummary();
    renderSeats();
    renderBar();
    renderSeat(1);
    if (seatCount() === 3) renderSeat(2);
    renderSeat(0);
    renderPlayers();
    renderTray();
    renderFacts();
    renderResult();
    renderButtons();
    renderReplayBar();
  }

  // ---------------------------------------------------------------- replay
  async function openReplay(n) {
    const id = viewed();
    if (S.busy || !id) return;
    try {
      const out = await api('ofc/replay', { session: id, n });
      S.replay = { frames: out.frames, i: 0, n, text: '', record: out.record };
      S.replay.text = `Replay of hand ${n}${out.players === 3 ? ' (three players)' : ''}: ${out.frames[0].text}.`;
      $('ofc-history').open = true;
      render();
      $('ofc-replay').scrollIntoView({ block: 'nearest' });
    } catch (e) { say(e.message); }
  }
  function stepReplay(d) {
    const r = S.replay;
    if (!r) return;
    r.i = Math.max(0, Math.min(r.frames.length - 1, r.i + d));
    const f = r.frames[r.i];
    r.text = `Replay of hand ${r.n}, step ${r.i} of ${r.frames.length - 1}: ${f.text}.`;
    render();
  }
  function closeReplay() { S.replay = null; render(); }
  function renderReplayBar() {
    const bar = $('ofc-replay');
    bar.hidden = !S.replay;
    if (!S.replay) return;
    $('ofc-replay-text').textContent = S.replay.text;
    $('ofc-replay-prev').disabled = S.replay.i === 0;
    $('ofc-replay-next').disabled = S.replay.i === S.replay.frames.length - 1;
  }

  // ---------------------------------------------------------------- players: two (you and a bot) or three (you and two bots)
  function setChoice(n) {
    S.choice = n === 3 ? 3 : 2;
    try { localStorage.setItem(STORE_PLAYERS, String(S.choice)); } catch (e) { /* private browsing */ }
  }
  function renderPlayers() {
    const h = hand();
    const midHand = Boolean(h && !h.terminal);
    document.querySelectorAll('#ofc-players button[data-players]').forEach(b => {
      const n = Number(b.dataset.players);
      b.setAttribute('aria-pressed', String(n === S.choice));
      b.setAttribute('aria-label', `${n} players: you and ${n === 2 ? 'one bot' : 'two bots'}${n === S.choice ? ' (chosen)' : ''}`);
      b.disabled = S.busy || Boolean(S.replay) || midHand;
    });
    $('ofc-players').title = midHand ? 'Finish this hand to change the number of players' : 'A session keeps its number of players: choosing the other number starts a new session';
  }
  async function pickPlayers(n) {
    const h = hand();
    if (S.busy || S.replay || (h && !h.terminal) || n === S.choice) return;
    const hadSession = Boolean(S.session);
    setChoice(n);
    if (hadSession) await newSession();               // a session keeps its number of players: the other number is a new session (the old one stays in the history)
    else render();
    S.said = `${n} players: you and ${n === 2 ? 'one bot' : 'two bots'}. Press Deal.`;
    render();
  }

  // ---------------------------------------------------------------- the choice beside the game selector
  function conflicts() { return (window.Rotation && Rotation.on()) || (window.Tourney && Tourney.on()); }
  function decorate() {
    const picker = document.getElementById('variant-picker');
    if (!picker) return;
    if (S.on && conflicts()) quit(false);                    // a mix or a tournament was chosen: the open-face board gives the table back
    picker.querySelectorAll('[data-ofc-group]').forEach(n => n.remove());
    const box = el('div', undefined, 'pickgroup');
    box.dataset.ofcGroup = '1';
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', 'Open-Face');
    const b = el('button', 'OFC Pineapple', 'pill');
    b.type = 'button';
    b.id = 'ofc-pill';
    b.title = 'Open-Face Chinese Pineapple against a practice bot: three rows, no betting, points per hand';
    b.setAttribute('aria-pressed', String(S.on));
    b.onclick = () => set(!S.on);
    box.append(el('span', 'Open-face', 'pickgroup-label'), b);
    const stud = [...picker.querySelectorAll('.pickgroup')].find(g => g !== box && g.querySelector('.pickgroup-label') && g.querySelector('.pickgroup-label').textContent === 'Stud');
    if (stud) stud.after(box); else picker.append(box);            // at the end of the Pineapple row, so the picker keeps its four rows
    if (S.on) picker.querySelectorAll('button[data-game]').forEach(g => g.setAttribute('aria-pressed', 'false'));
  }
  function syncSummary() {
    if (!S.on) return;
    const line = seatCount() === 3 ? 'Three players, you and two practice bots: three rows, no betting, points per hand. The bots are a simple method, not a solver.'
      : 'Heads-up against a practice bot: three rows, no betting, points per hand. The bot is a simple method, not a solver.';
    const p = $('variant-summary');
    p.textContent = line;
    p.title = line;
  }
  function quit(redraw) {
    S.on = false;
    S.replay = null;
    $('play').classList.remove('ofc-on');
    $('ofc-board').hidden = true;
    if (redraw && window.renderVariants) renderVariants();
    if (redraw && window.showDealButton) showDealButton('Deal a hand');
  }
  function set(on) {
    if (on === S.on) return;
    if (!on) { quit(true); return; }
    if (window.Rotation && Rotation.on()) Rotation.set(false);
    if (window.Tourney && Tourney.on()) Tourney.set(false);
    S.on = true;
    $('play').classList.add('ofc-on');
    $('ofc-board').hidden = false;
    newTable();                                              // a betting hand left open is listed as unfinished, like any change of game
    $('actions').replaceChildren();
    if (window.JournalUI) JournalUI.showRow(false);          // no Mark button and no M key for a game without betting
    if (window.renderVariants) renderVariants();
    syncSummary();
    S.said = '';
    let saved = null;
    try { saved = localStorage.getItem(STORE); } catch (e) { /* private browsing */ }
    S.session = saved;
    S.view = null;
    let chosen = 2;
    try { chosen = Number(localStorage.getItem(STORE_PLAYERS)) === 3 ? 3 : 2; } catch (e) { /* private browsing */ }
    S.choice = chosen;
    render();
    syncSummary();
    if (saved) restore();
  }
  async function restore() {
    try {
      const view = await api('ofc/state', { session: S.session });
      if (S.on && !S.view) apply({ ...view, moves: [] });
    } catch (e) {
      if (!/no hand in play/i.test(e.message)) remember(null);       // a table the server no longer has: the next Deal starts a new session
    }
    loadList();
  }

  // ---------------------------------------------------------------- keys
  document.addEventListener('keydown', e => {
    if (!S.on || document.getElementById('play').hidden || e.ctrlKey || e.metaKey || e.altKey) return;
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName) || e.target.isContentEditable) return;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    const h = hand();
    const typing = /^(BUTTON|SUMMARY|A)$/.test(e.target.tagName) && (key === 'Enter' || key === ' ');
    if (typing) return;                                       // Enter on a focused button presses that button
    const take = () => { e.preventDefault(); e.stopPropagation(); };
    if (/^[1-9]$/.test(key)) {
      if (S.replay || !h || h.terminal) { take(); return; }
      take();
      const c = tray()[Number(key) - 1];
      if (c) select(c);
    } else if (KEY_ROW[key]) {
      take();
      if (S.selected) place(S.selected, KEY_ROW[key]); else say('Pick a card first (keys 1 to 9).');
    } else if (key === 'x') {
      take();
      markDiscard();
    } else if (key === 'Backspace') {
      take();
      undo();
    } else if (key === 'Enter') {
      take();
      if (S.replay) return;
      if (ready()) confirm();
      else if (!h || h.terminal) deal();
    } else if (key === 'Escape' && S.replay) {
      take();
      closeReplay();
    }
  }, true);

  const wire = () => {
    $('ofc-confirm').onclick = confirm;
    $('ofc-undo').onclick = undo;
    $('ofc-discard').onclick = () => markDiscard();
    $('ofc-deal').onclick = deal;
    $('ofc-new').onclick = newSession;
    $('ofc-replay-prev').onclick = () => stepReplay(-1);
    $('ofc-replay-next').onclick = () => stepReplay(1);
    $('ofc-replay-close').onclick = closeReplay;
    document.querySelectorAll('#ofc-players button[data-players]').forEach(b => { b.onclick = () => pickPlayers(Number(b.dataset.players)); });
    $('ofc-delete-all').onclick = () => confirmClick($('ofc-delete-all'), removeAll);
    $('ofc-history').addEventListener('toggle', () => { if ($('ofc-history').open) { loadList(); loadSessions(); } });
    $('ofc-hand-prev').onclick = () => loadList(Math.max(0, S.hist.offset - PAGE));
    $('ofc-hand-next').onclick = () => loadList(S.hist.offset + PAGE);
    $('ofc-session-prev').onclick = () => loadSessions(Math.max(0, S.sess.offset - PAGE));
    $('ofc-session-next').onclick = () => loadSessions(S.sess.offset + PAGE);
  };
  wire();
  window.Ofc = { on: () => S.on, set, decorate, syncSummary, state: S };
})();
