'use strict';
/* Pieces shared by the river solver and the turn solver articles: card and range helpers, action colours and
   wording, and the node view (action bar, 13x13 grid coloured by action, combo list, strategy table).
   Nothing here talks to the server. Page text is always set with textContent, never innerHTML. */
(function () {
  const RANK_CHARS = '23456789TJQKA', SUIT_CHARS = 'cdhs', HG_RANKS = 'AKQJT98765432';
  const FIRST_ROWS = 40;

  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const pctText = (v, digits = 0) => `${(v * 100).toFixed(digits)}%`;
  const chipText = n => (Number.isInteger(+n) ? Number(n).toLocaleString('en-US') : String(+Number(n).toFixed(2)));
  const evText = n => (Math.abs(n) >= 100 ? Math.round(n).toLocaleString('en-US') : (+n).toFixed(1));
  const pretty = combo => `${combo.slice(0, 2)}${combo.slice(2)}`;

  // ---------- cards and ranges ----------
  // `count` cards from text like "Kh 8h 2c 5d", with the same messages the server gives
  function parseBoard(text, count) {
    const words = { 4: 'four', 5: 'five' };
    const street = count === 4 ? 'turn' : 'river';
    let toks = String(text).replace(/,/g, ' ').trim().split(/\s+/).filter(Boolean);
    if (toks.length === 1 && toks[0].length === count * 2) toks = toks[0].match(/../g);
    if (!toks.length) return { error: `Enter the ${words[count]} board cards, like ${count === 4 ? 'Kh 8h 2c 5d' : 'Kh 8h 2c 5d 9s'}.` };
    const cards = [];
    for (const t of toks) {
      if (t.length !== 2 || !RANK_CHARS.includes(t[0].toUpperCase()) || !SUIT_CHARS.includes(t[1].toLowerCase())) {
        return { error: `"${t}" is not a card (use a rank and a suit, like Kh or 9s).` };
      }
      cards.push(t[0].toUpperCase() + t[1].toLowerCase());
    }
    if (cards.length !== count) return { error: `The ${street} board needs exactly ${count} cards (got ${cards.length}).` };
    const dup = cards.find((c, i) => cards.indexOf(c) !== i);
    if (dup) return { error: `The card ${dup} appears twice on the board.` };
    return { cards };
  }
  function classCombos(name) {
    const a = name[0], b = name[1], out = [];
    if (a === b) {
      for (let s = 0; s < 4; s++) for (let t = s + 1; t < 4; t++) out.push([a + SUIT_CHARS[s], a + SUIT_CHARS[t]]);
    } else {
      for (let s = 0; s < 4; s++) for (let t = 0; t < 4; t++) if ((name[2] === 's') === (s === t)) out.push([a + SUIT_CHARS[s], b + SUIT_CHARS[t]]);
    }
    return out;
  }
  const liveCount = (range, blocked) => Object.keys(range).reduce(
    (n, name) => n + classCombos(name).filter(([x, y]) => !blocked.has(x) && !blocked.has(y)).length, 0);
  function className(c1, c2) {
    let [r1, r2] = [c1[0], c2[0]];
    if (r1 === r2) return r1 + r2;
    if (HG_RANKS.indexOf(r1) > HG_RANKS.indexOf(r2)) [r1, r2] = [r2, r1];
    return r1 + r2 + (c1[1] === c2[1] ? 's' : 'o');
  }

  // ---------- actions and colours ----------
  function colorOf(node, index) {
    const a = node.actions[index];
    if (a.type === 'fold') return 'var(--rv-fold)';
    if (a.type === 'check' || a.type === 'call') return 'var(--rv-pass)';
    if (a.allin) return 'var(--rv-allin)';
    const aggressive = node.actions.map((x, i) => [x, i]).filter(([x]) => (x.type === 'bet' || x.type === 'raise') && !x.allin);
    const k = aggressive.findIndex(([, i]) => i === index);
    return `var(--rv-agg${Math.min(Math.max(k, 0), 3)})`;
  }
  function actionName(a) {
    if (a.allin) return a.label;
    return (a.type === 'bet' || a.type === 'raise') && a.pct != null ? `${a.label} (${+a.pct}% pot)` : a.label;
  }
  function verb(a) {
    if (a.type === 'check') return 'checks';
    if (a.type === 'fold') return 'folds';
    if (a.type === 'call') return `calls ${chipText(a.amount)}`;
    if (a.allin) return `goes all-in for ${chipText(a.to)}`;
    if (a.type === 'bet') return `bets ${chipText(a.amount)} (${+a.pct}% of the pot)`;
    return `raises to ${chipText(a.to)}`;
  }

  // Per class: the range-weighted mix of actions over the combos that reach this node. Combos blocked by a river
  // card come with null rows and zero weight, so they drop out.
  function aggregate(res, node) {
    const p = node.player, out = {};
    if (!node.freq) return out;
    res.hands[p].forEach((h, i) => {
      const w = node.weight[i];
      if (!(w > 0) || !node.strategy[i]) return;
      const c = res.classes[p][i];
      const o = out[c] || (out[c] = { w: 0, f: node.actions.map(() => 0), ev: 0 });
      o.w += w;
      node.strategy[i].forEach((s, a) => { o.f[a] += w * s; });
      o.ev += w * node.ev[i];
    });
    for (const o of Object.values(out)) { o.f = o.f.map(x => x / o.w); o.ev /= o.w; }
    return out;
  }

  const END_TEXT = { fold: 'The hand ends here', showdown: 'Showdown, the hand ends', allin: 'All-in: the rest is a showdown over every river', continues: 'The hand goes on' };

  /* The node view. `prefix` names the elements: <prefix>-bar, -actions, -result-grid, -cell, -table, -table-title, -more.
     view.render(res, node, handlers): res has players, hands and classes (hand names and classes per player);
     handlers.step(child, action, index, who) is called for a child that is another node or a river picker;
     handlers.picked() fires when a hand class is picked. view.hero = { oop: {cls}, ip: {cls} } outlines the player's hand. */
  function nodeView(prefix) {
    const $ = id => document.getElementById(`${prefix}-${id}`);
    const V = { cls: null, showAll: false, sortDir: -1, grid: null, labels: {}, node: null, res: null, hero: {}, handlers: {} };

    function renderActions(res, node) {
      const who = res.players[node.player];
      const bar = $('bar'), list = $('actions');
      if (!node.freq) {
        bar.replaceChildren(); bar.setAttribute('aria-label', 'This line is never reached');
        list.replaceChildren(mk('li', 'With these strategies this line is never played, so there is nothing to show here. Go back and pick another action.', 'fine'));
        return;
      }
      bar.setAttribute('aria-label', node.actions.map((a, i) => `${a.label} ${pctText(node.freq[i])}`).join(', '));
      bar.replaceChildren(...node.actions.map((a, i) => {
        const seg = mk('span', node.freq[i] >= 0.12 ? `${a.label} ${pctText(node.freq[i])}` : '', 'rv-seg');
        seg.style.flexGrow = String(Math.max(node.freq[i], 0.0001));
        seg.style.background = colorOf(node, i);
        seg.hidden = node.freq[i] < 0.0005;
        return seg;
      }));
      list.replaceChildren(...node.actions.map((a, i) => {
        const child = node.children[i];
        const li = mk('li');
        const sw = mk('span', undefined, 'rv-swatch');
        sw.style.background = colorOf(node, i);
        const text = `${actionName(a)}: ${pctText(node.freq[i], node.freq[i] > 0 && node.freq[i] < 0.01 ? 1 : 0)} of the time`;
        if (child.node !== undefined || child.river !== undefined || child.turn !== undefined) {
          const b = mk('button', undefined, 'rv-act');
          b.type = 'button';
          b.append(sw, mk('span', text), mk('span', child.river !== undefined ? 'Pick the river ›' : child.turn !== undefined ? 'Pick the turn ›' : 'Step in ›', 'rv-go'));
          b.onclick = () => V.handlers.step(child, a, i, who);
          li.append(b);
        } else {
          const box = mk('span', undefined, 'rv-act end');
          box.append(sw, mk('span', text), mk('span', END_TEXT[child.end] || 'The hand ends here', 'rv-go'));
          li.append(box);
        }
        return li;
      }));
    }

    function renderGrid(res, node) {
      const agg = aggregate(res, node);
      V.agg = agg;
      V.labels = {};
      const vals = {};
      for (const name of HandGrid.CLASSES) {
        const o = agg[name];
        if (!o) { V.labels[name] = `${name}: not in this range at this point`; continue; }
        vals[name] = 1;
        V.labels[name] = `${name}: ` + node.actions.map((a, i) => `${a.label} ${pctText(o.f[i])}`).join(', ');
      }
      if (!V.grid) {
        V.grid = new HandGrid($('result-grid'), {
          mode: 'view', label: name => V.labels[name] || name,
          onPick: name => { V.cls = name; renderCell(V.res, V.node); V.paintPicked(); if (V.handlers.picked) V.handlers.picked(name); },
        });
      }
      V.grid.setValues(vals);
      for (const name of HandGrid.CLASSES) {
        const cell = V.grid.cells[name], o = agg[name];
        cell.classList.toggle('rv-gone', !o);
        if (!o) { cell.style.background = ''; continue; }
        let at = 0;
        const stops = [];
        node.actions.forEach((a, i) => {
          if (o.f[i] <= 0) return;
          const end = i === node.actions.length - 1 ? 100 : Math.min(100, at + o.f[i] * 100);
          stops.push(`${colorOf(node, i)} ${at.toFixed(2)}% ${end.toFixed(2)}%`);
          at = end;
        });
        cell.style.background = `linear-gradient(to right, ${stops.join(', ')})`;
      }
      V.paintPicked();
    }

    V.paintPicked = () => {
      if (!V.grid) return;
      V.grid.select(V.cls);
      const p = V.node ? V.node.player : -1;
      const hero = V.hero[p === 0 ? 'oop' : 'ip'];
      for (const name of HandGrid.CLASSES) V.grid.cells[name].classList.toggle('rv-hero-cell', Boolean(hero) && hero.cls === name);
    };

    function renderCell(res, node) {
      const box = $('cell');
      if (!V.cls) {
        box.replaceChildren(mk('p', node.freq ? 'Click a hand in the grid to list its combos, what each one does and what it is worth.' : '', 'fine'));
        return;
      }
      const p = node.player, rows = [];
      res.hands[p].forEach((h, i) => { if (res.classes[p][i] === V.cls) rows.push(i); });
      box.replaceChildren(mk('strong', V.cls));
      const here = node.freq ? rows.filter(i => node.weight[i] > 0 && node.strategy[i]) : [];
      if (!rows.length) { box.append(mk('p', `${V.cls} is not in this range (or every combo of it is blocked by the board).`, 'fine')); return; }
      if (!here.length) { box.append(mk('p', `No ${V.cls} combos get to this point with these strategies.`, 'fine')); return; }
      box.append(mk('p', `${here.length} of ${rows.length} combo${rows.length === 1 ? '' : 's'} reach this point. Each action shows how often, then its EV in chips.`, 'fine'));
      const table = mk('table', undefined, 'rv-table small');
      const head = mk('tr');
      head.append(mk('th', 'Combo'), ...node.actions.map(a => mk('th', a.label)), mk('th', 'EV'));
      const thead = mk('thead');
      thead.append(head);
      const tbody = mk('tbody');
      for (const i of here) {
        const tr = mk('tr');
        tr.append(mk('th', pretty(res.hands[p][i])));
        node.actions.forEach((a, k) => tr.append(mk('td', `${pctText(node.strategy[i][k])} · ${evText(node.action_ev[i][k])}`)));
        tr.append(mk('td', evText(node.ev[i])));
        tbody.append(tr);
      }
      table.append(thead, tbody);
      const wrap = mk('div', undefined, 'rv-tablewrap');
      wrap.append(table);
      box.append(wrap);
    }

    function renderTable(res, node) {
      const p = node.player, table = $('table'), more = $('more');
      $('table-title').textContent = `Strategy by hand: ${res.players[p].toLowerCase()}`;
      if (!node.freq) { table.replaceChildren(); more.hidden = true; return; }
      const rows = [];
      res.hands[p].forEach((h, i) => { if (node.weight[i] > 0 && node.strategy[i]) rows.push(i); });
      rows.sort((a, b) => V.sortDir * (node.ev[a] - node.ev[b]) || a - b);
      const shown = V.showAll ? rows : rows.slice(0, FIRST_ROWS);
      const head = mk('tr');
      head.append(mk('th', 'Hand'), mk('th', 'Share'), ...node.actions.map(a => mk('th', a.label)));
      const evh = mk('th');
      evh.setAttribute('aria-sort', V.sortDir < 0 ? 'descending' : 'ascending');
      const sortButton = mk('button', `EV ${V.sortDir < 0 ? '▼' : '▲'}`, 'rv-sort');
      sortButton.type = 'button';
      sortButton.title = 'Sort by EV';
      sortButton.onclick = () => { V.sortDir = -V.sortDir; renderTable(V.res, V.node); const b = $('table').querySelector('.rv-sort'); if (b) b.focus(); };
      evh.append(sortButton);
      head.append(evh);
      const thead = mk('thead');
      thead.append(head);
      const tbody = mk('tbody');
      for (const i of shown) {
        const tr = mk('tr');
        const hand = mk('th');
        const b = mk('button', pretty(res.hands[p][i]), 'rv-hand');
        b.type = 'button';
        b.title = `Show ${res.classes[p][i]} in the grid`;
        b.onclick = () => { V.cls = res.classes[p][i]; renderCell(V.res, V.node); V.paintPicked(); };
        hand.append(b);
        tr.append(hand, mk('td', pctText(node.weight[i], node.weight[i] < 0.01 ? 1 : 0)));
        node.actions.forEach((a, k) => {
          const td = mk('td', pctText(node.strategy[i][k]));
          td.style.setProperty('--f', String(node.strategy[i][k]));
          td.className = 'rv-freq';
          tr.append(td);
        });
        tr.append(mk('td', evText(node.ev[i])));
        tbody.append(tr);
      }
      table.replaceChildren(thead, tbody);
      more.hidden = rows.length <= FIRST_ROWS;
      more.textContent = V.showAll ? `Show the top ${FIRST_ROWS} only` : `Show all ${rows.length} hands`;
    }

    V.render = (res, node, handlers) => {
      V.res = res; V.node = node;
      if (handlers) V.handlers = handlers;
      renderActions(res, node);
      renderGrid(res, node);
      renderCell(res, node);
      renderTable(res, node);
    };
    V.resetPick = () => { V.cls = null; V.showAll = false; };
    const more = $('more');
    if (more) more.addEventListener('click', () => { V.showAll = !V.showAll; if (V.node) renderTable(V.res, V.node); });
    return V;
  }


  // ---------- locked solves: the four numbers, in words ----------
  const WHO = ['out-of-position', 'in-position'];
  const chips2 = n => `${(+n).toFixed(2)} chips`;
  const sign = n => (n > 0 ? '+' : '') + (+n).toFixed(2);
  /* locks: { fields (lock fields of the header), compare: {rows} | null, offer, text } from the server. Returns sentences. */
  function lockSentences(locks) {
    const f = locks && locks.fields;
    if (!f) return [];
    const out = [];
    for (const pl of f.players) {
      const name = WHO[pl.player];
      if (pl.locked) {
        out.push(`The ${name} player's free decisions are ${chips2(pl.gap)} (${(+pl.gap_pct_pot).toFixed(2)}% of the pot) from a best reply that still honours the lock.`);
      } else {
        out.push(`The ${name} player, whose strategy is not locked, is ${chips2(pl.gap)} (${(+pl.gap_pct_pot).toFixed(2)}% of the pot) from a best reply to the final strategies.`);
      }
    }
    if (locks.compare && locks.compare.rows) {
      for (const r of locks.compare.rows) {
        out.push(`What the lock costs the ${WHO[r.player]} player: ${sign(r.lock_cost)} chips (their value in this solve minus their value in the unlocked solve of the same spot).`);
        out.push(`What the ${WHO[1 - r.player]} player gains: ${sign(r.opponent_gain)} chips (${(+r.opponent_gain_pct_pot).toFixed(2)}% of the pot).`);
      }
    } else if (locks.offer) {
      out.push(locks.offer);
    }
    return out;
  }
  const LOCK_LABELS = ['Unlocked player vs a best reply', 'Locked player, free decisions vs a best reply that honours the lock', 'Cost of the lock', 'What the opponent gains'];

  /* The compare view's lock section: the four numbers and, for every locked node, a row per hand with its EV in both solves. */
  function renderLockCompare(box, info) {
    box.replaceChildren();
    if (!info) { box.hidden = true; return; }
    box.hidden = false;
    box.append(mk('h4', 'The lock: four numbers'));
    box.append(mk('p', info.text, 'fine'));
    const ul = mk('ul');
    for (const t of lockSentences(info)) ul.append(mk('li', t));
    box.append(ul);
    for (const n of info.nodes) {
      box.append(mk('h4', `Hands at the locked node: ${n.key}${n.actions ? ` (${n.actions.join(' / ')})` : ''}`));
      if (!n.rows.length) { box.append(mk('p', n.note || 'No hands reach this node in both solves.', 'fine')); continue; }
      const table = mk('table', undefined, 'rv-table small');
      const head = mk('tr');
      for (const h of ['Hand', 'Share of range', 'Locked solve: mix', 'Other solve: mix', 'EV in the locked solve', 'EV in the other solve', 'EV change']) head.append(mk('th', h));
      const thead = mk('thead'); thead.append(head);
      const tbody = mk('tbody');
      const mix = s => s.map((x, i) => `${n.actions[i]} ${Math.round(x * 100)}%`).join(', ');
      for (const r of n.rows) {
        const tr = mk('tr');
        tr.append(mk('th', pretty(r.hand)), mk('td', pctText(r.weight, r.weight < 0.01 ? 1 : 0)), mk('td', mix(r.strategy_locked)), mk('td', mix(r.strategy_other)),
          mk('td', evText(r.ev_locked)), mk('td', evText(r.ev_other)), mk('td', sign(r.change)));
        tbody.append(tr);
      }
      table.append(thead, tbody);
      const wrap = mk('div', undefined, 'rv-tablewrap'); wrap.append(table);
      box.append(wrap);
      if (n.rows_total > n.rows.length) box.append(mk('p', `Showing the ${n.rows.length} hands whose EV changed most (of ${n.rows_total}).`, 'fine'));
    }
  }

  window.SolverView = {
    lockSentences, renderLockCompare, LOCK_LABELS,
    mk, pctText, chipText, evText, pretty, parseBoard, classCombos, liveCount, className,
    colorOf, actionName, verb, aggregate, nodeView, END_TEXT,
  };
})();
