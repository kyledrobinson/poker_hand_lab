'use strict';
/* Just for fun: clicking one of the front page's four cards (A♠ 2♥ 3♣ 4♦) turns it into a random card from the other 48 in the
   deck, never one that another of the four is showing. The picture is decoration (hidden from screen readers), so this is a mouse
   and touch toy only; nothing else on the page depends on it. */
(function () {
  const svg = document.querySelector('svg.hero-cards');
  if (!svg) return;
  const SUITS = { s: ['♠', '#1b1330'], h: ['♥', '#b3372c'], d: ['♦', '#2a5fa8'], c: ['♣', '#2c7a3d'] };
  const START = ['As', '2h', '3c', '4d'];
  const DECK = [];
  for (const r of 'A23456789TJQK') for (const s of 'shdc') DECK.push(r + s);
  const REST = DECK.filter(c => !START.includes(c));               // the 48-card remainder
  const cards = [...svg.querySelectorAll('.hc')];
  const shown = START.slice();
  cards.forEach((card, i) => {
    card.classList.add('hc-click');
    card.addEventListener('click', () => {
      const pool = REST.filter(c => !shown.includes(c));
      const pick = pool[Math.floor(Math.random() * pool.length)];
      shown[i] = pick;
      const [glyph, colour] = SUITS[pick[1]];
      const rank = card.querySelector('.hc-rank'), pip = card.querySelector('.hc-pip');
      rank.textContent = pick[0] === 'T' ? '10' : pick[0];
      pip.textContent = glyph;
      rank.setAttribute('fill', colour);
      pip.setAttribute('fill', colour);
      card.classList.remove('hc-turned');                          // restart the little turn
      void card.getBoundingClientRect();
      card.classList.add('hc-turned');
    });
  });
})();
