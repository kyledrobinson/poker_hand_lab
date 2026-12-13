'use strict';
/* Omaha equity article (Solver tab): all-in equity for PLO, 5-card PLO, 6-card PLO, PLO8 and Big O, and the
   "Equity for this spot" button on the Hands tab. This is equity arithmetic, not a solver, and every result says
   whether it was counted exactly or sampled (with the standard error). Page text is set with textContent only. */
(function () {
  const RANKS = '23456789TJQKA', SUITS = 'cdhs', SYM = { c: '♣', d: '♦', h: '♥', s: '♠' };
  const SUIT_NAME = { c: 'clubs', d: 'diamonds', h: 'hearts', s: 'spades' };
  const RANK_NAME = { 2: 'Two', 3: 'Three', 4: 'Four', 5: 'Five', 6: 'Six', 7: 'Seven', 8: 'Eight', 9: 'Nine', T: 'Ten', J: 'Jack', Q: 'Queen', K: 'King', A: 'Ace' };
  const GAMES = {
    plo: { name: 'Pot-Limit Omaha', n: 4, hilo: false },
    plo5: { name: '5-Card PLO', n: 5, hilo: false },
    plo6: { name: '6-Card PLO', n: 6, hilo: false },
    plo8: { name: 'PLO Hi-Lo (PLO8)', n: 4, hilo: true },
    bigo: { name: 'Big O', n: 5, hilo: true },
  };
  const MIN_SEATS = 2, MAX_SEATS = 6, MAX_LIST = 300;
  const PREF = 'omahaequity.inputs';
  const COLORS = ['#3f78d0', '#c99a2e', '#3da36f', '#b4527e', '#8b52b3', '#d9693f'];
  const DEFAULTS = {
    game: 'plo', samples: '10000', board: 'Td 7d 2c', dead: '',
    seats: [{ mode: 'hand', text: 'As Ks Qd Jd' }, { mode: 'hand', text: 'Ah Ad 9c 8c' }],
  };

  const $r = id => document.getElementById(id);
  const root = $r('omaha-equity');
  if (!root) return;
  const S = { seats: [], res: null, working: false, target: 'board', prefillNote: null };
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const pct = (v, d = 1) => `${(v * 100).toFixed(d)}%`;
  const game = () => GAMES[$r('oe-game').value] || GAMES.plo;

  // ---------- cards ----------
  const isCard = t => t.length === 2 && RANKS.includes(t[0].toUpperCase()) && SUITS.includes(t[1].toLowerCase());
  const norm = t => t[0].toUpperCase() + t[1].toLowerCase();
  function cardSpan(c) {
    const s = mk('span', c[0] + SYM[c[1]], 'oe-card' + (c[1] === 'h' || c[1] === 'd' ? ' red' : ''));
    s.title = `${RANK_NAME[c[0]]} of ${SUIT_NAME[c[1]]}`;
    return s;
  }
  function cardsLine(list) {
    const box = mk('span', undefined, 'oe-cards');
    list.forEach(c => box.append(cardSpan(c)));
    return box;
  }
  // 'As Kd', 'AsKd', 'As,Kd' -> { cards } or { error }; repeats are reported by the caller
  function parseCards(text, what) {
    const out = [];
    for (const t of String(text).replace(/,/g, ' ').trim().split(/\s+/).filter(Boolean)) {
      const parts = t.length > 2 && t.length % 2 === 0 ? t.match(/../g) : [t];
      for (const q of parts) {
        if (!isCard(q)) return { error: `"${q}" is not a card (use a rank and a suit, like Kh or 9s).${/^10/.test(q) ? ' Write ten as T.' : ''}` };
        out.push(norm(q));
      }
    }
    const dup = out.find((c, i) => out.indexOf(c) !== i);
    if (dup) return { error: `The card ${dup} appears twice in the ${what}.` };
    return { cards: out };
  }
  // One hand per line, weight optional: { rows: [{ cards, weight, line }] } or { error }
  function parseList(text, n) {
    const rows = [], seen = new Map();
    const lines = String(text).replace(/;/g, '\n').split('\n');
    for (let i = 0; i < lines.length; i++) {
      let toks = lines[i].replace(/,/g, ' ').trim().split(/\s+/).filter(Boolean);
      if (!toks.length) continue;
      let weight = 1;
      const last = toks[toks.length - 1];
      if (toks.length > 1 && !parseCards(last, 'hand').cards) {
        const w = last.endsWith('%') ? Number(last.slice(0, -1)) / 100 : Number(last);
        if (Number.isFinite(w)) { weight = w; toks = toks.slice(0, -1); }
      }
      const where = `In the list, line ${i + 1}:`;
      if (!(weight > 0 && weight <= 1000)) return { error: `${where} the weight must be a number above 0 (up to 1000), like 0.5 or 50%.` };
      const parsed = parseCards(toks.join(' '), 'hand');
      if (parsed.error) return { error: `${where} ${parsed.error}` };
      if (parsed.cards.length !== n) return { error: `${where} a hand has ${n} cards here, not ${parsed.cards.length}.` };
      const key = [...parsed.cards].sort().join('');
      if (seen.has(key)) return { error: `${where} the same hand as line ${seen.get(key)}.` };
      seen.set(key, i + 1);
      rows.push({ cards: parsed.cards, weight, line: i + 1 });
    }
    if (rows.length > MAX_LIST) return { error: `The list has ${rows.length} hands; the limit is ${MAX_LIST} per player.` };
    return { rows };
  }

  // ---------- inputs ----------
  function readControls() {
    return {
      game: $r('oe-game').value, samples: $r('oe-samples').value, board: $r('oe-board').value, dead: $r('oe-dead').value,
      seats: S.seats.map(s => ({ mode: s.mode, text: s.text })),
    };
  }
  function saved() {
    const v = window.prefs ? window.prefs.get(PREF, null) : null;
    const ok = v && typeof v === 'object' && GAMES[v.game] && typeof v.board === 'string' && typeof v.dead === 'string' &&
      Array.isArray(v.seats) && v.seats.length >= MIN_SEATS && v.seats.length <= MAX_SEATS &&
      v.seats.every(s => s && ['hand', 'list', 'range', 'random'].includes(s.mode) && typeof s.text === 'string') &&
      ['3000', '10000', '40000'].includes(String(v.samples));
    return ok ? v : null;
  }
  const persist = () => { if (window.prefs) window.prefs.set(PREF, readControls()); };
  function applyControls(v) {
    $r('oe-game').value = v.game;
    $r('oe-samples').value = String(v.samples);
    $r('oe-board').value = v.board;
    $r('oe-dead').value = v.dead;
    S.seats = v.seats.map(s => ({ mode: s.mode, text: s.text }));
    buildSeats();
  }

  // ---------- the player rows ----------
  function buildSeats() {
    const box = $r('oe-seats');
    const n = game().n;
    box.replaceChildren(...S.seats.map((seat, i) => {
      const row = mk('div', undefined, 'oe-seat');
      row.dataset.seat = String(i);
      row.style.setProperty('--seat', COLORS[i]);
      const head = mk('div', undefined, 'oe-seat-head');
      head.append(mk('strong', `Player ${i + 1}`));
      const mode = mk('select', undefined, 'oe-seat-mode');
      mode.setAttribute('aria-label', `Player ${i + 1} holds`);
      for (const [value, label] of [['hand', 'One exact hand'], ['list', 'A short list of hands'], ['range', 'A range (Omaha range text)'], ['random', 'A random hand']]) {
        const o = new Option(label, value);
        mode.append(o);
      }
      mode.value = seat.mode;
      mode.onchange = () => { seat.mode = mode.value; buildSeats(); onInputs(); };
      head.append(mode);
      if (S.seats.length > MIN_SEATS) {
        const rm = mk('button', 'Remove', 'secondary small oe-seat-remove');
        rm.type = 'button';
        rm.setAttribute('aria-label', `Remove player ${i + 1}`);
        rm.onclick = () => { S.seats.splice(i, 1); if (S.target === `p${S.seats.length}`) S.target = 'board'; buildSeats(); onInputs(); };
        head.append(rm);
      }
      row.append(head);
      if (seat.mode === 'hand') {
        const input = mk('input', undefined, 'oe-seat-input');
        input.type = 'text'; input.autocomplete = 'off'; input.spellcheck = false;
        input.placeholder = ['As Kd Qh Jc', 'As Kd Qh Jc 9c', 'As Kd Qh Jc 9c 8c'][n - 4];
        input.setAttribute('aria-label', `Player ${i + 1} hand (${n} cards)`);
        input.value = seat.text;
        input.oninput = () => { seat.text = input.value; onInputs(); };
        row.append(input);
      } else if (seat.mode === 'list') {
        const area = mk('textarea', undefined, 'oe-seat-input oe-seat-list');
        area.rows = 4; area.spellcheck = false; area.autocomplete = 'off';
        area.placeholder = 'One hand per line, weight optional:\nAs Kd Qh Jc\nAh Ad 9c 8c 0.5';
        area.setAttribute('aria-label', `Player ${i + 1} list of hands`);
        area.value = seat.text;
        area.oninput = () => { seat.text = area.value; onInputs(); };
        row.append(area);
      } else if (seat.mode === 'range') {
        const area = mk('textarea', undefined, 'oe-seat-input oe-seat-list oe-seat-range');
        area.rows = 3; area.spellcheck = false; area.autocomplete = 'off';
        area.placeholder = 'For example: AAxx:ds, top 20%, JT98\nBuild one on the Omaha ranges page.';
        area.setAttribute('aria-label', `Player ${i + 1} range text`);
        area.value = seat.text;
        area.oninput = () => { seat.text = area.value; onInputs(); };
        row.append(area);
      } else {
        row.append(mk('p', 'Any hand that nobody else, the board or the dead cards use. This makes the answer a sample.', 'fine oe-random'));
      }
      const msg = mk('p', undefined, 'fine oe-msg oe-seat-msg');
      msg.setAttribute('role', 'status');
      msg.setAttribute('aria-live', 'polite');
      row.append(msg);
      return row;
    }));
    $r('oe-add').hidden = S.seats.length >= MAX_SEATS;
    buildTargets();
  }

  // ---------- checking what is typed (the server checks again) ----------
  function inspect() {
    const g = game(), res = { seat: [], board: null, dead: null, used: new Map(), exact: [], errors: 0 };
    const use = (card, owner) => { if (!res.used.has(card)) res.used.set(card, owner); };
    const b = parseCards($r('oe-board').value, 'board');
    const dead = parseCards($r('oe-dead').value, 'dead cards');
    res.board = b.error ? { error: b.error } : (b.cards.length && ![3, 4, 5].includes(b.cards.length)) ? { error: `The board needs 0, 3, 4 or 5 cards (got ${b.cards.length}).` } : b;
    res.dead = dead;
    const claims = [];       // [owner, cards] in a fixed order so a repeat is blamed on the later one
    if (res.board.cards) claims.push(['the board', res.board.cards, 'board']);
    if (dead.cards) claims.push(['the dead cards', dead.cards, 'dead']);
    S.seats.forEach((seat, i) => {
      const info = { error: null, note: null, cards: null, rows: null };
      res.seat.push(info);
      if (seat.mode === 'random') { info.note = 'A random hand.'; return; }
      if (!seat.text.trim()) { info.empty = true; return; }
      if (seat.mode === 'hand') {
        const p = parseCards(seat.text, 'hand');
        if (p.error) { info.error = p.error; return; }
        if (p.cards.length !== g.n) { info.error = `A hand has ${g.n} cards in ${g.name}, not ${p.cards.length}.`; return; }
        info.cards = p.cards;
        claims.push([`Player ${i + 1}`, p.cards, i]);
        info.note = `${g.n} cards.`;
      } else if (seat.mode === 'range') {
        info.note = 'A range: the server reads it with the Omaha range language and says what is wrong with it.';
      } else {
        const p = parseList(seat.text, g.n);
        if (p.error) { info.error = p.error; return; }
        info.rows = p.rows;
        info.note = `${p.rows.length} hand${p.rows.length === 1 ? '' : 's'} in the list.`;
      }
    });
    for (const [owner, cards, key] of claims) {
      for (const c of cards) {
        if (res.used.has(c) && res.used.get(c) !== key) {
          const who = res.used.get(c);
          const whoName = who === 'board' ? 'the board' : who === 'dead' ? 'the dead cards' : `Player ${who + 1}`;
          const text = `The card ${c} is used twice: by ${whoName} and by ${owner}.`;
          if (typeof key === 'number') res.seat[key].error = res.seat[key].error || text;
          else if (key === 'board') res.board = { error: text };
          else res.dead = { error: text };
        } else use(c, key);
      }
    }
    for (const info of res.seat) if (info.error) res.errors++;
    if (res.board.error) res.errors++;
    if (res.dead.error) res.errors++;
    return res;
  }

  function paintChecks() {
    const res = inspect();
    document.querySelectorAll('#oe-seats .oe-seat').forEach((row, i) => {
      const info = res.seat[i], msg = row.querySelector('.oe-seat-msg'), input = row.querySelector('.oe-seat-input');
      msg.textContent = info.error || (info.empty ? '' : info.note || '');
      msg.classList.toggle('error', Boolean(info.error));
      if (input) { if (info.error) input.setAttribute('aria-invalid', 'true'); else input.removeAttribute('aria-invalid'); }
    });
    const bm = $r('oe-board-msg'), board = $r('oe-board');
    if (res.board.error) { bm.textContent = res.board.error; bm.classList.add('error'); board.setAttribute('aria-invalid', 'true'); }
    else {
      const n = res.board.cards.length;
      bm.textContent = n ? `Board: ${res.board.cards.join(' ')} (${['', '', '', 'flop', 'turn', 'river'][n]})` : 'No board: before the flop (the answer is sampled).';
      bm.classList.remove('error'); board.removeAttribute('aria-invalid');
    }
    const dm = $r('oe-dead-msg'), dead = $r('oe-dead');
    if (res.dead.error) { dm.textContent = res.dead.error; dm.classList.add('error'); dead.setAttribute('aria-invalid', 'true'); }
    else {
      dm.textContent = res.dead.cards && res.dead.cards.length ? `${res.dead.cards.length} dead card${res.dead.cards.length === 1 ? '' : 's'}.` : '';
      dm.classList.remove('error'); dead.removeAttribute('aria-invalid');
    }
    return res;
  }

  function onInputs() {
    const res = paintChecks();
    persist();
    if (S.res) $r('oe-stale').hidden = false;
    paintDeck(res);
    if (S.prefillNote && !S.prefillKeep) clearPrefill();
  }
  function clearPrefill() { S.prefillNote = null; $r('oe-prefill').hidden = true; }

  // ---------- the 52-card picker ----------
  function targets() {
    return [...S.seats.map((s, i) => ({ key: `p${i}`, label: `Player ${i + 1}`, ok: s.mode === 'hand' })), { key: 'board', label: 'Board', ok: true }, { key: 'dead', label: 'Dead', ok: true }];
  }
  function buildTargets() {
    const box = $r('oe-target');
    if (!targets().some(t => t.key === S.target && t.ok)) S.target = 'board';
    box.replaceChildren(...targets().map(t => {
      const b = mk('button', t.label, 'pill');
      b.type = 'button';
      b.dataset.target = t.key;
      b.disabled = !t.ok;
      b.setAttribute('aria-pressed', String(t.key === S.target));
      b.onclick = () => { S.target = t.key; buildTargets(); paintDeck(inspect()); };
      return b;
    }));
  }
  function buildDeck() {
    CardPicker.build($r('oe-deck'), pick);          // the grid is shared with the Play tab's "Deal a spot" (cardpicker.js)
  }
  function targetField() {
    if (S.target === 'board') return { read: () => $r('oe-board').value, write: v => { $r('oe-board').value = v; }, cap: 5 };
    if (S.target === 'dead') return { read: () => $r('oe-dead').value, write: v => { $r('oe-dead').value = v; }, cap: 40 };
    const i = Number(S.target.slice(1)), seat = S.seats[i];
    if (!seat || seat.mode !== 'hand') return null;
    const input = document.querySelector(`#oe-seats .oe-seat[data-seat="${i}"] .oe-seat-input`);
    return { read: () => seat.text, write: v => { seat.text = v; if (input) input.value = v; }, cap: game().n };
  }
  function pick(card) {
    const f = targetField();
    if (!f) return;
    const parsed = parseCards(f.read(), 'field');
    let cards = parsed.cards ? [...new Set(parsed.cards)] : f.read().replace(/,/g, ' ').trim().split(/\s+/).filter(isCard).map(norm);
    if (cards.includes(card)) cards = cards.filter(c => c !== card);
    else if (cards.length < f.cap) cards.push(card);
    else { $r('oe-error').textContent = `That one is full (${f.cap} cards). Click a chosen card to take it back first.`; return; }
    $r('oe-error').textContent = '';
    f.write(cards.join(' '));
    onInputs();
  }
  function paintDeck(res) {
    res = res || inspect();
    const f = targetField();
    const mine = f ? new Set((parseCards(f.read(), 'field').cards || [])) : new Set();
    const full = f && mine.size >= f.cap;
    $r('oe-deck').querySelectorAll('.oe-pick').forEach(b => {
      const c = b.dataset.card, owner = res.used.get(c);
      const here = mine.has(c);
      const elsewhere = owner !== undefined && !here;
      b.disabled = !f || elsewhere || (full && !here);
      b.setAttribute('aria-pressed', String(here));
      b.title = elsewhere ? `${c} is already used` : '';
    });
  }

  // ---------- running it ----------
  function body() {
    const res = paintChecks();
    if (res.board.error) return { error: res.board.error };
    if (res.dead.error) return { error: res.dead.error };
    const g = game();
    const players = [];
    for (let i = 0; i < S.seats.length; i++) {
      const seat = S.seats[i], info = res.seat[i];
      if (info.error) return { error: `Player ${i + 1}: ${info.error}` };
      if (seat.mode === 'random') { players.push({ random: true }); continue; }
      if (!seat.text.trim()) return { error: `Player ${i + 1}: type ${seat.mode === 'hand' ? `a hand of ${g.n} cards` : seat.mode === 'range' ? 'a range' : 'at least one hand'}, or choose a random hand.` };
      players.push(seat.mode === 'hand' ? { hand: seat.text } : seat.mode === 'range' ? { range: seat.text } : { hands: seat.text });
    }
    return { data: { game: $r('oe-game').value, players, board: $r('oe-board').value, dead: $r('oe-dead').value, seed: 0, samples: Number($r('oe-samples').value) } };
  }

  async function work(event) {
    event.preventDefault();
    if (S.working) return;
    $r('oe-error').textContent = '';
    const request = body();
    if (request.error) { $r('oe-error').textContent = request.error; return; }
    S.working = true;
    const button = $r('oe-go'), timer = $r('oe-timer'), started = performance.now();
    button.disabled = true;
    button.textContent = 'Working…';
    $r('oe-form').setAttribute('aria-busy', 'true');
    const tick = () => { timer.textContent = `Working… ${((performance.now() - started) / 1000).toFixed(1)} s (a sampled run stops at 15 s)`; };
    tick();
    const ticker = setInterval(tick, 200);
    try {
      const out = await api('omaha/equity', request.data);
      S.res = out;
      $r('oe-stale').hidden = true;
      $r('oe-out').hidden = false;
      timer.textContent = `Done in ${out.seconds} s.`;
      render();
      persist();
    } catch (e) {
      $r('oe-error').textContent = e.message;
      timer.textContent = '';
    } finally {
      clearInterval(ticker);
      S.working = false;
      button.disabled = false;
      button.textContent = 'Work out equity';
      $r('oe-form').removeAttribute('aria-busy');
    }
  }

  // ---------- results ----------
  const STREET_WORD = { preflop: 'five-card boards', flop: 'turn-and-river pairs', turn: 'river cards', river: 'board (it is complete)' };
  function render() {
    const res = S.res, hilo = res.hilo;
    const players = res.players;
    const lead = `${res.game_name}, ${res.street === 'preflop' ? 'before the flop' : `on the ${res.street}`}. `;
    let how;
    if (res.exact) {
      how = res.street === 'river'
        ? 'Exact: the board is complete, so there is nothing to sample.'
        : `Exact: every one of the ${res.runouts.toLocaleString('en-US')} ${STREET_WORD[res.street]} was counted once, so there is no sampling error.`;
    } else {
      const worst = Math.max(...players.map(p => p.se || 0));
      how = `Sampled: ${res.samples.toLocaleString('en-US')} random deals (seed ${res.seed}), so each figure is an estimate. The standard error is at most ${(worst * 100).toFixed(2)} points` +
        `${res.capped ? '; the run stopped at the 15 s limit, so this is fewer deals than asked for' : ''}.`;
    }
    $r('oe-honest').textContent = `${lead}${how} This is all-in equity arithmetic, not advice.`;

    const bar = $r('oe-bar');
    bar.setAttribute('aria-label', players.map(p => `${p.name} ${pct(p.equity)}`).join(', '));
    bar.replaceChildren(...players.map((p, i) => {
      const seg = mk('span', p.equity >= 0.07 ? `${p.name.replace('Player ', 'P')} ${pct(p.equity)}` : '', 'oe-seg');
      seg.style.flexGrow = String(Math.max(p.equity, 0.0001));
      seg.style.background = `color-mix(in srgb, ${COLORS[i]} 62%, var(--panel2))`;
      seg.hidden = p.equity < 0.0005;
      return seg;
    }));

    const table = $r('oe-table');
    const head = mk('tr');
    const cols = hilo ? ['Player', 'Holds', 'Equity', 'High half', 'Low half', 'Scoops', 'Part of the pot'] : ['Player', 'Holds', 'Equity', 'Wins outright', 'Ties'];
    cols.forEach(c => head.append(mk('th', c)));
    const thead = mk('thead');
    thead.append(head);
    const tbody = mk('tbody');
    players.forEach((p, i) => {
      const tr = mk('tr');
      const who = mk('th');
      const sw = mk('span', undefined, 'oe-swatch');
      sw.style.background = COLORS[i];
      who.append(sw, p.name);
      const hold = mk('td');
      if (p.kind === 'exact') hold.append(cardsLine(p.hand));
      else if (p.kind === 'list' && p.range) hold.append(`Range ${p.range}: ${p.hands.toLocaleString()} hand${p.hands === 1 ? '' : 's'}${p.dropped ? ` (${p.dropped} left out: they use a board, dead or fixed-hand card)` : ''}`);
      else if (p.kind === 'list') hold.append(`${p.hands} hand${p.hands === 1 ? '' : 's'}${p.dropped ? ` (${p.dropped} left out: they use a board, dead or fixed-hand card)` : ''}`);
      else hold.append('Random hand');
      const eq = pct(p.equity) + (p.se != null ? ` ±${(p.se * 100).toFixed(2)}` : '');
      tr.append(who, hold, mk('td', eq, 'oe-eq'));
      if (hilo) tr.append(mk('td', pct(p.hi)), mk('td', pct(p.lo)), mk('td', pct(p.win)), mk('td', pct(p.tie)));
      else tr.append(mk('td', pct(p.win)), mk('td', pct(p.tie)));
      tbody.append(tr);
    });
    table.replaceChildren(thead, tbody);
    const hl = $r('oe-hilo');
    hl.hidden = !hilo;
    if (hilo) {
      hl.textContent = `A qualifying low (eight or better) shows up in ${pct(res.low_qualifies)} of the deals. "High half" and "Low half" are each player's share of the whole pot from that half, so they add up to the equity. ` +
        '"Scoops" is how often the player takes the whole pot; "Part of the pot" is how often they take only a share (one half, or a tied split).';
    }
    $r('oe-detail').textContent =
      `${res.board.length ? `Board ${res.board.join(' ')}. ` : ''}${res.dead.length ? `Dead: ${res.dead.join(' ')}. ` : ''}` +
      `Done in ${res.seconds} s. Every hand uses exactly two of its own cards and exactly three board cards.${hilo ? ' Odd-chip rounding is ignored.' : ''}`;

    const extras = $r('oe-extras');
    const blocks = [];
    players.forEach((p, i) => {
      if (!p.now && !p.outs) return;
      const b = mk('div', undefined, 'oe-extra');
      b.append(mk('h3', p.name));
      if (p.now) {
        const line = mk('p');
        line.append(`Best hand now: ${p.now.high.toLowerCase()}.`);
        if (hilo) line.append(` Low now: ${p.now.low || 'none yet'}.`);
        b.append(line);
      }
      if (p.outs) {
        const wins = mk('p');
        wins.append(`${p.outs.length} card${p.outs.length === 1 ? '' : 's'} give${p.outs.length === 1 ? 's' : ''} this hand the best high hand outright: `);
        if (p.outs.length) wins.append(cardsLine(p.outs)); else wins.append('none.');
        b.append(wins);
        if (p.tie_outs.length) { const t = mk('p'); t.append(`${p.tie_outs.length} more tie for best: `, cardsLine(p.tie_outs)); b.append(t); }
      }
      blocks.push(b);
    });
    if (res.outs_note) blocks.push(mk('p', res.outs_note, 'fine'));
    extras.replaceChildren(...blocks);
  }

  // ---------- Hands tab hook ----------
  const FAMILY = new Set(Object.keys(GAMES));
  function spotFrom(out, step) {
    if (!out || !out.record || !FAMILY.has(out.record.variant)) return { error: 'This is not an Omaha-family hand.' };
    const frames = out.frames;
    const frame = frames[Math.max(0, Math.min(frames.length - 1, step || 0))];
    if (![0, 3, 4, 5].includes(frame.board.length)) return { error: 'This step has no usable board.' };
    const live = frame.players.filter(p => !p.folded);
    if (live.length < 2) return { error: 'Only one player is left at this step, so there is no equity to work out. Step back to a point where two or more players are still in.' };
    if (live.length > MAX_SEATS) return { error: `More than ${MAX_SEATS} players are still in.` };
    const n = GAMES[out.record.variant].n;
    const known = p => Array.isArray(p.cards) && p.cards.length === n && !p.cards.some(c => c.includes('?'));
    const dead = frame.players.filter(p => p.folded && known(p)).flatMap(p => p.cards);
    return {
      game: out.record.variant, board: frame.board, dead,
      seats: live.map(p => ({ name: p.name, cards: known(p) ? p.cards : null })),
      title: out.record.title, street: frame.street,
    };
  }
  function prefill(spot) {
    applyControls({
      game: spot.game, samples: $r('oe-samples').value, board: spot.board.join(' '), dead: spot.dead.join(' '),
      seats: spot.seats.map(s => (s.cards ? { mode: 'hand', text: s.cards.join(' ') } : { mode: 'random', text: '' })),
    });
    S.res = null;
    $r('oe-out').hidden = true;
    $r('oe-timer').textContent = '';
    $r('oe-error').textContent = '';
    const unknown = spot.seats.filter(s => !s.cards).map(s => s.name);
    S.prefillNote = true;
    S.prefillKeep = true;
    $r('oe-prefill').replaceChildren(
      mk('strong', `From the hand "${spot.title}", at the ${spot.street.toLowerCase()}: `),
      `${spot.seats.map(s => s.name).join(', ')} ${spot.seats.length === 1 ? 'is' : 'are'} still in.` +
      `${unknown.length ? ` The cards of ${unknown.join(', ')} are not known, so ${unknown.length === 1 ? 'that seat is' : 'those seats are'} a random hand (an assumption: the answer will be sampled).` : ''}` +
      `${spot.dead.length ? ` Known cards of players who folded (${spot.dead.join(' ')}) are entered as dead cards.` : ''} Press "Work out equity" to count it.`);
    $r('oe-prefill').hidden = false;
    onInputs();
    S.prefillKeep = false;
    if (window.SolverNav) SolverNav.open('omaha-equity'); else location.hash = '#solver-tab/omaha-equity';
    requestAnimationFrame(() => { root.scrollIntoView({ block: 'start' }); $r('oe-go').focus({ preventScroll: true }); });
  }
  function offer(out) {
    const aside = document.getElementById('hand-math');
    const old = document.getElementById('omaha-send');
    if (old) old.remove();
    if (!aside || !out || !out.record || !FAMILY.has(out.record.variant)) return;
    const box = mk('div', undefined, 'rv-send');
    box.id = 'omaha-send';
    const b = mk('button', 'Equity for this spot', 'secondary');
    b.type = 'button';
    b.id = 'omaha-send-btn';
    const note = mk('p', 'Opens the Omaha equity tool with the players still in, their hands and the board at the step you are looking at.', 'fine');
    note.id = 'omaha-send-note';
    b.onclick = () => {
      const result = window.HandsUI && HandsUI.result ? HandsUI.result() : out;
      const spot = spotFrom(result || out, window.HandsUI && HandsUI.step ? HandsUI.step() : 0);
      if (spot.error) { note.textContent = spot.error; note.classList.add('error'); return; }
      note.textContent = 'Opens the Omaha equity tool with the players still in, their hands and the board at the step you are looking at.';
      note.classList.remove('error');
      prefill(spot);
    };
    box.append(b, note);
    aside.insertBefore(box, aside.querySelector('.hm-define') || null);
  }
  /** Fill the seats with range texts (the range builder sends one or two) and open this tool. `a`/`b`: range text, `board`: optional. */
  function prefillRanges(opts) {
    const texts = [opts.a, opts.b].filter(t => typeof t === 'string' && t.trim());
    if (!texts.length) return;
    S.prefillKeep = true;
    if (opts.game && GAMES[opts.game]) $r('oe-game').value = opts.game;
    S.seats = texts.map(t => ({ mode: 'range', text: t }));
    while (S.seats.length < MIN_SEATS) S.seats.push({ mode: 'random', text: '' });
    $r('oe-board').value = opts.board || '';
    S.res = null;
    $r('oe-out').hidden = true;
    buildSeats();
    $r('oe-prefill').replaceChildren(mk('strong', 'From the Omaha range builder: '), 'the range text is in the seat. Replace the second seat with the range or hand you want to compare it to, then press "Work out equity".');
    $r('oe-prefill').hidden = false;
    S.prefillNote = true;
    onInputs();
    S.prefillKeep = false;
    if (window.SolverNav) SolverNav.open('omaha-equity'); else location.hash = '#solver-tab/omaha-equity';
    requestAnimationFrame(() => { root.scrollIntoView({ block: 'start' }); $r('oe-go').focus({ preventScroll: true }); });
  }
  window.OmahaUI = { offer, prefill, spotFrom, prefillRanges };
  window.OmahaCards = { parseCards, parseList, cardSpan, cardsLine, SYM };

  // ---------- setup ----------
  buildDeck();
  applyControls(saved() || DEFAULTS);
  paintChecks();
  paintDeck();
  $r('oe-game').addEventListener('change', () => {
    S.prefillKeep = true;
    buildSeats();
    onInputs();
    S.prefillKeep = false;
  });
  $r('oe-samples').addEventListener('change', onInputs);
  $r('oe-board').addEventListener('input', onInputs);
  $r('oe-dead').addEventListener('input', onInputs);
  $r('oe-add').addEventListener('click', () => {
    if (S.seats.length >= MAX_SEATS) return;
    S.seats.push({ mode: 'hand', text: '' });
    buildSeats();
    onInputs();
  });
  $r('oe-form').addEventListener('submit', work);
})();
