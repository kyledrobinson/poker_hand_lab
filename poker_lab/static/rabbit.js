'use strict';
/* Cards up and what-if, on the Play tab (heads-up and full tables) and in the Hands-tab review.
   Cards up: every hand is shown, with live equity and pot odds. Rabbit hunt: the cards that would have come if the hand had not
   ended early. Run it again: the rest of the board dealt N more times from the unseen cards, with a shown seed.
   All of it is arithmetic on a hand that is over: it is labelled as not part of the recorded hand and moves no chips.
   Page text is set with textContent only. */
(function () {
  const COUNTS = [1, 3, 10, 100];
  const SYM = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const S = { view: null, open: false, busy: false, review: { key: '', target: null } };
  const REDUCE = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : { matches: false };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const label = c => (c[0] === 'T' ? '10' : c[0]) + SYM[c[1]];

  // ---------- cards ----------
  function card(c, ghost, delay) {
    const e = mk('span', c ? label(c) : '??', 'rb-card' + (ghost ? ' ghost' : '') + (c && (c[1] === 'h' || c[1] === 'd') ? ' red' : '') + (c ? '' : ' back'));
    if (ghost) { e.dataset.ghost = 'true'; e.title = 'A card that was never dealt: what would have come'; }
    if (ghost && delay !== undefined && !REDUCE.matches) e.style.animationDelay = `${delay}ms`;
    return e;
  }
  function cardRow(cards, ghost, start = 0) {
    const row = mk('span', undefined, 'rb-cards');
    cards.forEach((c, i) => row.append(card(c, ghost, start + i * 260)));
    return row;
  }
  const pct = v => `${(v * 100).toFixed(1)}%`;

  // ---------- what the cards-up table shows ----------
  function equityBox(block) {
    const box = mk('section', undefined, 'study-part');
    box.id = 'study-cardsup';
    box.append(mk('h3', 'Cards up'), mk('p', block.notice, 'study-notice'));
    if (!block.available) { box.append(mk('p', block.reason, 'fine')); return box; }
    for (const share of block.shares) {
      const row = mk('div', undefined, 'prob');
      const bar = mk('progress');
      bar.max = 1; bar.value = share.share;
      bar.setAttribute('aria-label', `${share.name} equity`);
      row.append(mk('span', share.name), bar, mk('span', `${share.pct.toFixed(1)}%`));
      box.append(row);
    }
    box.append(mk('p', block.exact ? 'Equity: every remaining board counted.' : `Equity: estimated from ${block.samples.toLocaleString()} sampled boards.`, 'fine'));
    if (block.pot_odds) {
      const o = mk('p', block.pot_odds.text + (block.pot_odds.enough ? '.' : '.'), 'study-odds');
      o.id = 'study-odds';
      box.append(o);
    }
    return box;
  }

  // ---------- results of a hunt or a rerun ----------
  function madeText(row) { return row.made.map(m => (m ? m.detail : 'no qualifying hand')).join(' · '); }

  function showHunt(out, host) {
    host.replaceChildren();
    const box = mk('div', undefined, 'rb-result');
    box.id = 'rabbit-result';
    box.append(mk('h4', out.random ? `Dealt at random (seed ${out.seed}): NOT what would have come` : 'Rabbit hunt: what would have come'));
    if (out.kind === 'board') {
      const streets = mk('div', undefined, 'rb-streets');
      let at = 0;
      for (const s of out.streets) {
        const part = mk('div', undefined, 'rb-street');
        part.append(mk('small', s.street), cardRow(s.cards, true, at));
        at += s.cards.length * 260;
        streets.append(part);
      }
      if (out.have) {
        const had = mk('div', undefined, 'rb-street');
        had.append(mk('small', 'Already dealt'), cardRow(out.board.slice(0, out.have), false));
        streets.prepend(had);
      }
      box.append(streets);
    } else {
      for (const row of out.hands) {
        const line = mk('div', undefined, 'rb-stud');
        line.append(mk('strong', row.you ? 'You' : row.name), cardRow(row.next.map(n => n.card), true));
        box.append(line);
      }
    }
    for (const row of out.hands) {
      if (!row.cards || !row.cards.some(Boolean)) continue;
      const line = mk('div', undefined, 'rb-stud' + (row.wins && row.wins.length ? ' wins' : ''));
      line.append(mk('strong', row.you ? 'You' : row.name), cardRow(row.cards.filter(Boolean), false));
      box.append(line);
    }
    const lines = mk('div', undefined, 'rb-lines');
    lines.id = 'rabbit-lines';
    for (const t of out.lines) lines.append(mk('p', t));
    box.append(lines, mk('p', out.honest, 'fine'));
    if (out.random) box.querySelectorAll('[data-ghost]').forEach(e => { e.title = 'A card dealt at random: not what would have come'; e.classList.add('random'); });
    if (out.stored) box.append(mk('p', 'Saved beside the hand as an annotation. The recorded hand is unchanged.', 'fine'));
    host.append(box);
  }

  function showAgain(out, host) {
    host.replaceChildren();
    const box = mk('div', undefined, 'rb-result');
    box.id = 'rerun-result';
    box.append(mk('h4', `Run it again × ${out.n}`));
    box.append(mk('p', `Seed ${out.seed}: the same seed and count give the same runouts. ${out.street} board: ${out.board.length ? out.board.map(label).join(' ') : 'none yet'}.`, 'rb-seed'));
    const table = mk('table', undefined, 'rb-split');
    table.setAttribute('aria-label', 'Win split of the reruns next to the equity');
    const head = mk('tr');
    for (const t of ['Hand', `Share of ${out.n} runouts`, out.equity.exact ? 'Equity (exact)' : `Equity (sampled, ${out.equity.samples.toLocaleString()})`]) head.append(mk('th', t));
    table.append(head);
    const eq = Object.fromEntries(out.equity.shares.map(s => [s.name, s.pct]));
    for (const row of out.split) {
      const hand = out.hands.find(h => h.name === row.name);
      const tr = mk('tr');
      tr.append(mk('td', `${row.name} ${hand.cards.map(label).join(' ')}`), mk('td', `${row.equity_pct.toFixed(1)}%`), mk('td', `${eq[row.name].toFixed(1)}%`));
      table.append(tr);
    }
    box.append(table);
    if (out.runouts.length) {
      const list = mk('ol', undefined, 'rb-runouts');
      for (const r of out.runouts) {
        const item = mk('li');
        const who = r.winners.map((names, i) => (names.length ? `${out.pots.length > 1 ? out.pots[i].split(' (')[0] + ': ' : ''}${names.join(' and ')}` : null)).filter(Boolean).join(' · ');
        item.append(cardRow(r.cards, true), mk('span', ` ${who || 'nobody qualifies'}`, 'rb-winner'));
        list.append(item);
      }
      box.append(list);
    } else {
      box.append(mk('p', `${out.n} runouts are tallied, not listed one by one.`, 'fine'));
    }
    box.append(mk('p', out.honest, 'fine'));
    if (out.stored) box.append(mk('p', 'Saved beside the hand as an annotation. The recorded hand is unchanged.', 'fine'));
    host.append(box);
  }

  // ---------- the what-if controls, for a live hand or a stored one ----------
  function controls(offers, target, host) {
    host.replaceChildren();
    const out = mk('div', undefined, 'rb-out');
    out.id = 'whatif-out';
    const error = mk('p', undefined, 'rb-error');
    error.id = 'whatif-error';
    error.setAttribute('role', 'alert');
    const run = async (route, extra, show) => {
      if (S.busy) return;
      S.busy = true; error.textContent = '';
      const buttons = host.querySelectorAll('button');
      buttons.forEach(b => { b.disabled = true; });
      out.replaceChildren(mk('p', 'Working it out…', 'fine'));
      try { show(await api(route, { ...target(), ...extra }), out); } catch (e) { out.replaceChildren(); error.textContent = e.message; }
      buttons.forEach(b => { b.disabled = false; });
      S.busy = false;
    };
    host.append(mk('p', 'What-if: not part of the recorded hand. No chips move.', 'study-label'));
    const hunt = mk('div', undefined, 'rb-block');
    if (offers.hunt.offered) {
      const b = mk('button', 'Rabbit hunt', 'secondary small');
      b.id = 'rabbit-hunt'; b.type = 'button';
      b.onclick = () => run('rabbit/hunt', {}, showHunt);
      hunt.append(b, mk('span', ' See the cards that would have come.', 'fine'));
    } else {
      const why = mk('p', `Rabbit hunt is not offered: ${offers.hunt.reason}`, 'fine');
      why.id = 'rabbit-why';
      hunt.append(why);
      if (offers.random && offers.random.offered) {
        const r = mk('button', 'Deal the rest at random', 'secondary small');
        r.id = 'rabbit-random'; r.type = 'button';
        r.onclick = () => run('rabbit/random', {}, showHunt);
        hunt.append(r, mk('span', ' Random cards from the ones you cannot see. Not what would have come.', 'fine'));
      }
    }
    const again = mk('div', undefined, 'rb-block');
    if (offers.again.offered) {
      const seed = mk('input');
      seed.id = 'rerun-seed'; seed.type = 'number'; seed.min = '0'; seed.step = '1'; seed.placeholder = 'seed (optional)';
      seed.setAttribute('aria-label', 'Seed for run it again (leave empty for the default shown with the result)');
      const bar = mk('span', undefined, 'rb-counts');
      for (const n of offers.counts || COUNTS) {
        const b = mk('button', `×${n}`, 'secondary small');
        b.type = 'button'; b.dataset.n = n; b.className += ' rerun-n';
        b.onclick = () => {
          const extra = { n };
          if (seed.value !== '') extra.seed = Number(seed.value);
          run('rabbit/again', extra, showAgain);
        };
        bar.append(b);
      }
      again.append(mk('span', 'Run it again ', 'rb-lab'), bar, seed);
    } else {
      const why = mk('p', `Run it again is not offered: ${offers.again.reason}`, 'fine');
      why.id = 'rerun-why';
      again.append(why);
    }
    host.append(hunt, again, error, out);
    return { hunt: () => run('rabbit/hunt', {}, showHunt), out };
  }

  // ---------- the Play tab panel ----------
  const pill = () => document.getElementById('study-pill');
  const panel = () => document.getElementById('study');
  function setOpen(open) {
    S.open = open;
    pill().setAttribute('aria-expanded', String(open));
    panel().hidden = !open;
  }
  function render() {
    const v = S.view;
    const banner = document.getElementById('cardsup-banner');
    const showStudy = v && v.cards_up;
    banner.hidden = !showStudy;
    banner.textContent = showStudy ? v.cards_up.banner : '';
    const hasWhatIf = v && v.terminal && v.whatif;
    pill().hidden = !(showStudy || hasWhatIf);
    if (pill().hidden) { setOpen(false); return null; }
    const box = panel();
    box.replaceChildren(mk('h3', 'Study', 'study-title'));
    if (showStudy) box.append(equityBox(v.cards_up));
    let handle = null;
    if (hasWhatIf) {
      const part = mk('section', undefined, 'study-part');
      part.id = 'study-whatif';
      part.append(mk('h3', 'What-if'));
      const host = mk('div');
      part.append(host);
      box.append(part);
      handle = controls(v.whatif, () => ({ token: v.token }), host);
    }
    return handle;
  }

  window.Rabbit = {
    /* a new hand was dealt */
    clear() { S.view = null; render(); },
    /* a decision is pending: show the live equity */
    live(view) { S.view = view; render(); },
    /* the hand is over: offer the what-ifs */
    finished(view) {
      S.view = view;
      const handle = render();
      const w = view.whatif;
      if (w && (w.hunt.offered || w.again.offered)) {
        const b = mk('button', w.hunt.offered ? 'Rabbit hunt' : 'Run it again', 'secondary big');
        b.id = 'rabbit-open'; b.type = 'button';
        b.title = 'What-if: not part of the recorded hand';
        b.onclick = () => { setOpen(true); if (w.hunt.offered && handle) handle.hunt(); };
        document.getElementById('actions').append(b);
      }
    },
    /* the Hands-tab review: at a hand's last frame show the stored what-ifs and offer new ones */
    async review(out, atLast, ref) {
      const host = document.getElementById('hand-whatif');
      if (!host) return;
      if (!out || !atLast || !ref) { host.replaceChildren(); host.hidden = true; S.review.key = ''; return; }
      const target = ref.source === 'played' ? () => ({ played: { session: ref.session, id: ref.id, show_folded: ref.show_folded } }) : () => ({ library: ref.id });
      const key = JSON.stringify(ref);
      if (S.review.key === key && !host.hidden) return;
      S.review.key = key;
      host.hidden = false;
      host.replaceChildren(mk('p', 'Looking for what-ifs…', 'fine'));
      try {
        const [offers, kept] = await Promise.all([api('rabbit/offers', target()), api('rabbit/stored', target())]);
        if (S.review.key !== key) return;
        host.replaceChildren(mk('h3', 'What-if'));
        const body = mk('div');
        host.append(body);
        const handle = controls(offers, target, body);
        const saved = mk('div', undefined, 'rb-saved');
        saved.id = 'hand-whatif-saved';
        if (kept.hunt) { const h = mk('div'); showHunt({ ...kept.hunt, stored: false }, h); saved.append(mk('p', 'Saved rabbit hunt', 'study-label'), h); }
        for (const name of Object.keys(kept.reruns).sort((a, b) => Number(a.slice(6)) - Number(b.slice(6)))) {
          const h = mk('div'); showAgain({ ...kept.reruns[name], stored: false }, h);
          saved.append(mk('p', `Saved ${name.replace('rerun-', 'run it again ×')}`, 'study-label'), h);
        }
        if (saved.childElementCount) host.append(saved);
      } catch (e) {
        host.replaceChildren(mk('p', e.message, 'fine'));
      }
    },
  };

  document.addEventListener('DOMContentLoaded', () => {
    const p = pill();
    if (p) p.onclick = () => setOpen(!S.open);
  });
  if (document.readyState !== 'loading') { const p = pill(); if (p) p.onclick = () => setOpen(!S.open); }
})();
