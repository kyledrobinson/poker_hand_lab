'use strict';
/* The 52-card picker's grid, shared by the Omaha equity tool and the Play tab's "Deal a spot". It builds the buttons and
   nothing else: what a click does is up to the caller. Page text is set with textContent only. */
(function () {
  const RANKS = '23456789TJQKA', SYM = { c: '♣', d: '♦', h: '♥', s: '♠' };
  const SUIT_NAME = { c: 'clubs', d: 'diamonds', h: 'hearts', s: 'spades' };
  const RANK_NAME = { 2: 'Two', 3: 'Three', 4: 'Four', 5: 'Five', 6: 'Six', 7: 'Seven', 8: 'Eight', 9: 'Nine', T: 'Ten', J: 'Jack', Q: 'Queen', K: 'King', A: 'Ace' };
  window.CardPicker = {
    RANKS, SYM,
    /* Fill `box` with the 52 cards, spades first, aces high; `onPick('As')` is called when one is clicked. */
    build(box, onPick, ranks) {
      const cells = [], R = ranks || RANKS;   // a short deck passes its own ranks, e.g. '6789TJQKA'
      for (const s of 'shdc') {
        for (let r = R.length - 1; r >= 0; r--) {
          const card = R[r] + s;
          const b = document.createElement('button');
          b.textContent = R[r] + SYM[s];
          b.className = 'oe-pick' + (s === 'h' || s === 'd' ? ' red' : '');
          b.type = 'button';
          b.dataset.card = card;
          b.setAttribute('aria-label', `${RANK_NAME[R[r]]} of ${SUIT_NAME[s]}`);
          b.setAttribute('aria-pressed', 'false');
          b.onclick = () => onPick(card);
          cells.push(b);
        }
      }
      box.replaceChildren(...cells);
    },
    /* Mark the buttons: `mine` are chosen here (pressed), `taken` are used elsewhere (disabled). */
    paint(box, mine, taken) {
      box.querySelectorAll('.oe-pick').forEach(b => {
        const c = b.dataset.card, here = mine.has(c), elsewhere = taken.has(c) && !here;
        b.disabled = elsewhere;
        b.setAttribute('aria-pressed', String(here));
        b.title = elsewhere ? `${c} is already used` : '';
      });
    },
  };
})();
