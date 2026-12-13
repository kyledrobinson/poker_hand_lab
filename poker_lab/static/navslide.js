'use strict';
/* The header bar's sliding bubble. One highlight sits under the current section and slides: to a word while the mouse is over it
   (and back when the mouse leaves the bar), to the new section when one is chosen, and along with the mouse when the bubble is
   dragged, landing on the nearest word. The bar's two rounded ends are pads that step to the section before or after.
   Hovering never changes the page, only where the bubble sits; a click, a drag that is let go, a pad or the arrow keys change it.
   Sections are still plain links, so everything works without this script and with a keyboard. */
(function () {
  const nav = document.querySelector('.topbar nav');
  if (!nav) return;
  const links = () => [...nav.querySelectorAll('a[data-tab]')];
  const active = () => nav.querySelector('a.active');
  const thumb = document.createElement('span');
  thumb.className = 'nav-thumb';
  thumb.setAttribute('aria-hidden', 'true');
  const pad = (dir, label, glyph) => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'nav-pad';
    b.dataset.dir = String(dir);
    b.setAttribute('aria-label', label);
    b.textContent = glyph;
    b.onclick = () => { hovered = null; step(dir); };
    return b;
  };
  const back = pad(-1, 'Previous section', '‹'), forward = pad(1, 'Next section', '›');
  nav.prepend(thumb, back);
  nav.append(forward);
  nav.classList.add('nav-slide');

  let hovered = null, drag = null, anchor = null;

  function place(link, instant) {
    for (const a of links()) a.classList.toggle('on-thumb', a === link);
    if (!link) { thumb.classList.toggle('shown', false); return; }
    thumb.classList.toggle('instant', Boolean(instant));
    thumb.style.width = `${link.offsetWidth}px`;
    thumb.style.transform = `translateX(${link.offsetLeft}px)`;
    thumb.classList.toggle('shown', true);                 // toggle(…, true) leaves the attribute alone when nothing changes; add() rewrites it and would wake the observer below for ever
  }
  function rest(instant) { if (!drag) place(hovered || active(), instant); }
  function go(link) { if (link && link !== active()) location.hash = link.getAttribute('href'); }
  function step(dir) {
    const all = links(), at = all.indexOf(active());
    const next = all[at < 0 ? (dir > 0 ? 0 : all.length - 1) : at + dir];
    if (!next) return;
    go(next);
    next.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }
  function pads() {
    const all = links(), at = all.indexOf(active());
    back.disabled = at === 0;
    forward.disabled = at === all.length - 1;
  }

  // hover: the bubble visits the word under the mouse, and goes home when the mouse leaves the bar
  nav.addEventListener('pointerover', event => {
    if (event.pointerType !== 'mouse' || drag) return;
    if (anchor && Math.abs(event.clientX - anchor.x) < 1.5 && Math.abs(event.clientY - anchor.y) < 1.5) return;   // the browser re-aims the mouse after the layout changes (the current word turns bold): the mouse itself has not moved
    anchor = null;
    const link = event.target.closest && event.target.closest('a[data-tab]');
    if (link !== hovered) { hovered = link || null; rest(); }       // over a pad or the gap: the bubble goes back to the current section
  });
  nav.addEventListener('click', event => { hovered = null; anchor = { x: event.clientX, y: event.clientY }; });         // a choice was made: the bubble belongs to the current section, not to where the mouse was
  window.addEventListener('hashchange', () => { hovered = null; rest(); });
  nav.addEventListener('pointerleave', () => { hovered = null; rest(); });

  // drag: press on the current section's word and pull the bubble along the bar; it lands on the nearest word
  nav.addEventListener('pointerdown', event => {
    if (event.pointerType === 'touch' || event.button !== 0) return;       // on a touch screen a sideways drag scrolls the bar instead
    const link = event.target.closest && event.target.closest('a.active');
    if (!link) return;
    drag = { id: event.pointerId, x0: event.clientX, left0: link.offsetLeft, width: link.offsetWidth, moved: false, over: link };
  });
  nav.addEventListener('dragstart', event => event.preventDefault());       // a link is draggable by default, which would cancel the pointer and end the slide
  nav.addEventListener('pointermove', event => {
    if (!drag || event.pointerId !== drag.id) return;
    const dx = event.clientX - drag.x0;
    if (!drag.moved && Math.abs(dx) < 6) return;
    if (!drag.moved) { drag.moved = true; nav.setPointerCapture(drag.id); nav.classList.toggle('dragging', true); thumb.classList.toggle('instant', true); }
    const all = links(), first = all[0], last = all[all.length - 1];
    const left = Math.max(first.offsetLeft, Math.min(last.offsetLeft + last.offsetWidth - drag.width, drag.left0 + dx));
    thumb.style.transform = `translateX(${left}px)`;
    const centre = left + drag.width / 2;
    drag.over = all.reduce((best, a) => Math.abs(a.offsetLeft + a.offsetWidth / 2 - centre) < Math.abs(best.offsetLeft + best.offsetWidth / 2 - centre) ? a : best, all[0]);
    for (const a of all) a.classList.toggle('on-thumb', a === drag.over);
  });
  function drop(event) {
    if (!drag || event.pointerId !== drag.id) return;
    const done = drag;
    drag = null;
    nav.classList.toggle('dragging', false);
    if (!done.moved) return;
    swallow = true;                                   // the click that follows a drag must not follow the link under the mouse
    setTimeout(() => { swallow = false; }, 0);
    hovered = null;
    place(done.over);
    go(done.over);
  }
  let swallow = false;
  nav.addEventListener('pointerup', drop);
  nav.addEventListener('pointercancel', drop);
  nav.addEventListener('click', event => { if (swallow) { event.preventDefault(); event.stopPropagation(); } }, true);

  // arrow keys on a focused section move to its neighbour
  nav.addEventListener('keydown', event => {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return;
    const link = event.target.closest && event.target.closest('a[data-tab]');
    if (!link) return;
    const all = links(), next = all[all.indexOf(link) + (event.key === 'ArrowRight' ? 1 : -1)];
    if (!next) return;
    event.preventDefault();
    next.focus();
    go(next);
  });

  // the page marks the current section by class: follow it, and re-measure when sizes change
  new MutationObserver(records => { if (records.some(r => r.target !== thumb && r.target !== nav)) { pads(); rest(); } }).observe(nav, { attributes: true, attributeFilter: ['class'], subtree: true });
  new ResizeObserver(() => rest(true)).observe(nav);
  window.addEventListener('resize', () => rest(true));
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => rest(true));
  // the bar's content measured: when the section bar, the other things in the header and the gaps between them are wider than the
  // header, the header gets the class nav-row (phone.css: the section bar takes a row of its own), so no section name is ever clipped
  const bar = nav.parentElement;
  let fitting = 0;
  function needed() {
    const cs = getComputedStyle(bar), ns = getComputedStyle(nav);
    const gap = parseFloat(cs.columnGap) || 0;
    const parts = [...bar.children].filter(e => getComputedStyle(e).display !== 'none' && getComputedStyle(e).position !== 'absolute');
    let total = parseFloat(cs.paddingLeft) + parseFloat(cs.paddingRight) + gap * Math.max(0, parts.length - 1);
    for (const e of parts) {
      if (e !== nav) { total += e.offsetWidth; continue; }
      const inner = [...nav.children].filter(c => c !== thumb && getComputedStyle(c).display !== 'none');
      total += inner.reduce((sum, c) => sum + c.offsetWidth, 0) + (parseFloat(ns.columnGap) || 0) * Math.max(0, inner.length - 1)
        + parseFloat(ns.paddingLeft) + parseFloat(ns.paddingRight) + parseFloat(ns.borderLeftWidth) + parseFloat(ns.borderRightWidth);
    }
    return total;
  }
  function fit() {
    fitting = 0;
    const was = bar.classList.contains('nav-row');
    if (was) bar.classList.remove('nav-row');              // measured on one row either way, so it cannot flip back and forth
    const wrap = needed() > bar.clientWidth + 0.5;
    if (wrap) bar.classList.add('nav-row');
    if (was !== wrap) rest(true);
  }
  const refit = () => { if (!fitting) fitting = requestAnimationFrame(fit); };
  const sizes = new ResizeObserver(refit);
  sizes.observe(bar);
  for (const e of bar.children) sizes.observe(e);
  new MutationObserver(refit).observe(bar, { attributes: true, attributeFilter: ['hidden', 'class'], subtree: true, childList: true, characterData: true });
  window.addEventListener('resize', refit);
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(refit);
  fit();
  pads();
  rest(true);
})();
