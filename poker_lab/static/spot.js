'use strict';
/* Play tab, "Deal a spot": choose some of the cards with the 52-card picker and the rest are dealt at random from the deal seed.
   Board games (and Dramaha): the hole cards of each seat and the board. Stud: up to seven cards per seat, in the order dealt (the first two
   and the last face down, the third to the sixth face up), each in its own slot. Draw games: each seat's starting hand. You choose which
   seat you sit in. The server checks everything again (cardsup.py). Page text is set with textContent only. */
(function () {
  const S = { target: 'p0', cards: { p0: [], board: [] }, players: 2, seat: 0, slot: 0, game: null };
  const STUD_SLOTS = [['down', 'third street'], ['down', 'third street'], ['up', 'third street'], ['up', 'fourth street'],
    ['up', 'fifth street'], ['up', 'sixth street'], ['down', 'seventh street']];
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const info = () => (typeof variantInfo === 'function' ? variantInfo() : null);
  const family = () => (info() || {}).family || 'board';
  const stud = () => family() === 'stud';
  const stageable = () => { const v = info(); return Boolean(v) && !v.research; };
  const ringInfo = () => (typeof catalog !== 'undefined' && catalog ? catalog.ring : null);
  const sizes = () => {
    const ring = ringInfo();
    const own = ring && ring.table_sizes && ring.table_sizes[variantKey];
    const max = Math.max(2, (ring && ring.max_players && ring.max_players[variantKey]) || 2);
    if (own && own.length) return family() === 'board' ? [2, ...own] : own;
    return Array.from({ length: max - 1 }, (_, i) => i + 2);
  };
  const cap = key => (key === 'board' ? 5 : stud() ? 7 : (info() || {}).hole_cards || 2);
  const seatKeys = () => Array.from({ length: S.players }, (_, i) => `p${i}`);
  const targets = () => [...seatKeys(), ...(family() === 'board' ? ['board'] : [])];
  const chosen = key => (S.cards[key] || []).filter(Boolean);
  const used = () => new Set(Object.values(S.cards).flat().filter(Boolean));
  const err = text => { document.getElementById('spot-error').textContent = text || ''; };
  const label = c => (c[0] === 'T' ? '10' : c[0]) + CardPicker.SYM[c[1]];
  const seatName = key => `Seat ${Number(key.slice(1)) + 1}${Number(key.slice(1)) === S.seat ? ' (you)' : ''}`;

  function fillPlayers() {
    const select = document.getElementById('spot-players');
    const list = sizes();
    if (!list.includes(S.players)) S.players = list.includes(6) ? 6 : list[list.length - 1];
    select.replaceChildren(...list.map(n => new Option(String(n), String(n))));
    select.value = String(S.players);
    const seat = document.getElementById('spot-seat');
    S.seat = Math.min(S.seat, S.players - 1);
    seat.replaceChildren(...Array.from({ length: S.players }, (_, i) => new Option(`Seat ${i + 1}`, String(i))));
    seat.value = String(S.seat);
  }
  function trim() {
    for (const key of Object.keys(S.cards)) if (key !== 'board' && !seatKeys().includes(key)) delete S.cards[key];
    for (const key of seatKeys()) S.cards[key] = (S.cards[key] || []).slice(0, cap(key));
    S.cards.board = family() === 'board' ? (S.cards.board || []).slice(0, 5) : [];
    if (!targets().includes(S.target)) S.target = 'p0';
  }
  function paintSlots() {
    const box = document.getElementById('spot-slots');
    box.hidden = !(stud() && S.target !== 'board');
    if (box.hidden) { box.replaceChildren(); return; }
    const row = S.cards[S.target];
    box.replaceChildren(...STUD_SLOTS.map(([side, street], i) => {
      const b = mk('button', undefined, 'pill slot-' + side);
      b.type = 'button';
      b.dataset.slot = String(i);
      b.append(document.createTextNode(row[i] ? label(row[i]) : side === 'up' ? 'up' : 'down'));
      b.setAttribute('aria-label', `${seatName(S.target)}, card ${i + 1}, face ${side}, ${street}${row[i] ? ', ' + label(row[i]) : ', empty'}`);
      b.setAttribute('aria-pressed', String(i === S.slot));
      b.onclick = () => { S.slot = i; paint(); };
      return b;
    }));
  }
  function paint() {
    const box = document.getElementById('spot-target');
    box.replaceChildren(...targets().map(key => {
      const b = mk('button', undefined, 'pill');
      b.type = 'button'; b.dataset.target = key;
      b.append(document.createTextNode(key === 'board' ? 'Board' : seatName(key)));
      const text = stud() && key !== 'board' ? (() => { const r = S.cards[key].slice(); while (r.length && !r[r.length - 1]) r.pop(); return r.map(c => (c ? label(c) : '·')).join(' '); })()
        : chosen(key).map(label).join(' ');
      b.append(mk('span', text, 'spot-cards'));
      b.setAttribute('aria-pressed', String(key === S.target));
      b.onclick = () => { S.target = key; S.slot = firstEmpty(); paint(); };
      return b;
    }));
    paintSlots();
    CardPicker.paint(document.getElementById('spot-deck'), new Set(chosen(S.target)), used());
  }
  const firstEmpty = () => { if (!stud()) return 0; const r = S.cards[S.target] || []; for (let i = 0; i < 7; i++) if (!r[i]) return i; return 6; };
  function pick(card) {
    const list = S.cards[S.target];
    const at = list.indexOf(card);
    if (at >= 0) { if (stud() && S.target !== 'board') list[at] = null; else list.splice(at, 1); }
    else if (stud() && S.target !== 'board') {
      list[S.slot] = card;
      for (let i = 0; i < 7; i++) if (list[i] === undefined) list[i] = null;
      S.slot = firstEmpty();
    }
    else if (list.length < cap(S.target)) list.push(card);
    else { err(`That one is full (${cap(S.target)} cards). Click a chosen card to take it back first.`); return; }
    err('');
    paint();
  }
  function spot() {
    const v = info(), n = stud() ? 7 : v.hole_cards;
    return {
      hands: seatKeys().map(k => { const row = []; for (let i = 0; i < n; i++) row.push(S.cards[k][i] || null); return row; }),
      board: family() === 'board' ? S.cards.board.concat(Array(5 - S.cards.board.length).fill(null)).map(c => c || null) : [],
    };
  }
  function help() {
    const v = info() || {};
    const text = family() === 'stud'
      ? 'Choose some of the cards; any you leave empty are dealt at random from the deal seed. Each seat has seven slots in the order dealt: the first two and the last face down, the third to the sixth face up. Pick a seat, pick a slot, then click a card.'
      : family() === 'draw'
        ? 'Choose some of the cards; any you leave empty are dealt at random from the deal seed. Each seat has a starting hand of ' + v.hole_cards + ' cards. The draws are dealt from the rest of the deck.'
        : v.key === 'dramaha'
          ? 'Choose some of the cards; any you leave empty are dealt at random from the deal seed. Hole cards of each seat and the board; the draw after the flop is dealt from the rest of the deck.'
          : 'Choose some of the cards; any you leave empty are dealt at random from the deal seed. Hole cards of each seat and the board.';
    document.getElementById('spot-help').textContent = text + ' You choose which seat you sit in. The hand is saved as a staged hand.';
  }
  function sync() {
    const box = document.getElementById('spot-box');
    if (!box) return;
    const ok = stageable(), v = info();
    box.hidden = !ok;
    if (!ok) return;
    if (S.game !== variantKey) { S.game = variantKey; S.cards = { p0: [], board: [] }; S.target = 'p0'; CardPicker.build(document.getElementById('spot-deck'), pick, v && v.short ? '6789TJQKA' : undefined); document.getElementById('spot-deck').setAttribute('aria-label', v && v.short ? 'The 36 cards, six to ace' : 'The 52 cards'); }     // the cards chosen for one game mean nothing in another
    fillPlayers(); trim(); help(); S.slot = firstEmpty(); paint();
  }
  function build() {
    const box = document.getElementById('spot-box');
    if (!box) return;
    CardPicker.build(document.getElementById('spot-deck'), pick);
    document.getElementById('spot-players').onchange = e => { S.players = Number(e.target.value); fillPlayers(); trim(); paint(); };
    document.getElementById('spot-seat').onchange = e => { S.seat = Number(e.target.value); paint(); };
    document.getElementById('spot-clear').onclick = () => { for (const k of Object.keys(S.cards)) S.cards[k] = []; S.slot = 0; err(''); paint(); };
    document.getElementById('spot-deal').onclick = () => {
      const seedBox = document.getElementById('play-seed');
      const seed = Number(seedBox.value);
      if (!seedBox.reportValidity() || !Number.isInteger(seed)) { err('The deal seed in Table settings must be a whole number.'); return; }
      if (!window.RingPlay) return;
      err('');
      RingPlay.dealSpot(seed, spot(), S.players, S.seat);
      box.open = false;
    };
    const up = document.getElementById('cards-up');
    if (up) up.addEventListener('change', () => { if (typeof newTable === 'function') newTable(); });
    sync();
  }
  window.Spot = { sync };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', build); else build();
})();
