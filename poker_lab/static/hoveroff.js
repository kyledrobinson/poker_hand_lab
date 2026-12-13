'use strict';
/* Pop-ups that a click opens close again when the mouse moves off them: the Table settings and History sheets under the Play
   table (where they float over the page), and the panels the round "What-if" and "Solver" buttons open. The game-rules cards do the
   same in rules.js. A short pause covers the gap between a button and its panel. Nothing closes while a field inside is being
   typed in or chosen from, and nothing here applies to touch or keyboard use, which close these the ways they always have. */
(function () {
  const PAUSE = 350;
  const timers = new Map(), entered = new WeakSet();
  const busy = el => { const a = document.activeElement; return Boolean(a && el.contains(a) && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName)); };
  const floats = el => { const s = el && getComputedStyle(el).position; return s === 'absolute' || s === 'fixed'; };

  // every pop-up that is open right now: the element that owns it, the parts the mouse may rest on, and how to close it
  function open() {
    const found = [];
    for (const d of document.querySelectorAll('#play details.settings[open]')) {
      if (floats(d.querySelector('.settings-body'))) found.push({ key: d, parts: [d], close: () => { d.open = false; } });
    }
    for (const b of document.querySelectorAll('button.rules-pill[aria-expanded="true"][aria-controls]')) {
      const panel = document.getElementById(b.getAttribute('aria-controls'));
      if (panel && floats(panel)) found.push({ key: b, parts: [b, panel], close: () => b.click() });
    }
    return found;
  }
  function stop(key) { clearTimeout(timers.get(key)); timers.delete(key); }

  document.addEventListener('pointerover', event => {
    if (event.pointerType !== 'mouse') return;
    for (const pop of open()) {
      const inside = pop.parts.some(p => p.contains(event.target));
      if (inside) { entered.add(pop.key); stop(pop.key); continue; }
      if (!entered.has(pop.key) || timers.has(pop.key)) continue;        // opened from the keyboard and never visited: leave it be
      timers.set(pop.key, setTimeout(() => {
        timers.delete(pop.key);
        const still = open().find(o => o.key === pop.key);
        if (!still || still.parts.some(p => p.matches(':hover') || busy(p))) return;
        entered.delete(pop.key);
        still.close();
      }, PAUSE));
    }
  });
})();
