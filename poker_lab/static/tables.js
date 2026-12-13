'use strict';
/* Private tables (server mode only): a lobby and a live table on the Play tab, with play chips among invited testers and bots in the empty seats.
   Everything comes from /api/tables/*: the page only draws what the server's view allows it to see, and every name is set with textContent.
   The felt is the ring table's (ring.js RingTable, a pure frame renderer); the action row and the keys are this file's own, so nothing here touches ringplay.js. */
(function () {
  if (document.documentElement.dataset.mode !== 'server') return;
  const $ = id => document.getElementById(id);
  const el = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const play = $('play'), article = play && play.querySelector('article.play'), bar = article && article.querySelector('.playbar');
  if (!article || !bar) return;

  // "You are seated at <table>" on every tab (rejoin). It only asks the server where this account sits (tables/mine): looking is not being at the table,
  // so the server's 45-second away rule still applies to somebody who has the site open but is not at the table.
  const banner = el('div', undefined, 'lt-banner'); banner.hidden = true;
  banner.setAttribute('role', 'status');
  banner.id = 'lt-banner';
  document.body.prepend(banner);

  const open = el('button', 'Private tables', 'secondary small');
  open.id = 'tables-open'; open.type = 'button';
  open.title = 'Play Hold’em, Omaha, Omaha Hi-Lo or Short Deck with other invited testers, with play chips only';
  bar.append(open);

  const root = el('section', undefined, 'lt');
  root.id = 'live-tables'; root.hidden = true;
  root.setAttribute('aria-label', 'Private tables');
  article.prepend(root);

  let lobbyInfo = null, current = null, view = null, stamp = 0, loop = 0, busy = false, sizeNow = 0;
  let canvas = null, felt = null, ring = null, shownDecision = '';
  const refs = {};

  async function call(path, body) {
    const r = await fetch('/api/tables/' + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
    let data = {};
    try { data = await r.json(); } catch (e) { /* not JSON */ }
    if (!r.ok) { const err = new Error(data.error || data.message || 'That did not work (' + r.status + ')'); err.status = r.status; throw err; }
    return data;
  }
  const say = (text, bad) => { if (refs.status) { refs.status.textContent = text || ''; refs.status.classList.toggle('bad', Boolean(bad)); } };
  const field = (label, input) => { const l = el('label'); l.append(label + ' ', input); return l; };
  const option = (value, text) => { const o = el('option', text); o.value = value; return o; };
  const button = (text, cls, fn) => { const b = el('button', text, cls || 'secondary small'); b.type = 'button'; b.onclick = fn; return b; };

  // ---------------------------------------------------------------- the lobby
  // The study tools that give live help are refused while a hand is live, so other scripts (solvehand.js) stop asking them anything while this
  // page is open or a seat is held: this attribute says so.
  let held = false;
  function mark() { if (!root.hidden || held) document.documentElement.dataset.liveSeat = '1'; else delete document.documentElement.dataset.liveSeat; }
  function showPage(on) {
    root.hidden = !on;
    mark();
    article.classList.toggle('live-on', on);
    open.setAttribute('aria-expanded', String(on));
  }
  function frame() {
    root.replaceChildren();
    const head = el('div', undefined, 'lt-head');
    head.append(el('h2', 'Private tables'), button('Back to Play', 'secondary small', leaveToPlay));
    refs.status = el('p', '', 'fine lt-status'); refs.status.setAttribute('role', 'status'); refs.status.setAttribute('aria-live', 'polite');
    root.append(head, refs.status);
  }
  function leaveToPlay() { stop(); showPage(false); }

  async function showLobby() {
    stop(); current = null; view = null;
    bannerKey = ''; refreshBanner();
    frame(); showPage(true);
    let data;
    try { data = await call('list'); } catch (e) { say(e.message, true); return; }
    lobbyInfo = data;
    const intro = el('p', 'Play No-Limit Hold’em, Pot-Limit Omaha, Omaha Hi-Lo, Short Deck or a rotation of them against other invited testers with play chips. Empty seats are filled by the lab’s bots.', 'fine');
    const note = el('p', data.note, 'fine lt-note');
    const restart = el('p', data.restart_note, 'fine lt-note');
    const list = el('section', undefined, 'lt-box');
    list.append(el('h3', 'Open tables'));
    if (!data.tables.length) list.append(el('p', 'No tables are listed right now. Host one, or join a friend’s with their code.', 'fine'));
    const ul = el('ul', undefined, 'lt-list');
    for (const t of data.tables) {
      const li = el('li');
      li.append(el('strong', t.name), el('span', ` ${t.game} · hosted by ${t.host} · ${t.humans} of ${t.seats} seats · ${t.bots ? t.bot_style + ' bots' : 'no bots'} · ${t.timer} s per turn · ${t.hands} hands`, 'fine'));
      if (t.seated) li.append(button('Return', 'primary small', () => enter(t.id)));
      else li.append(button('Join', 'secondary small', () => pick({ id: t.id }, li)));
      if (t.mine) {
        li.append(el('span', ` Code ${t.code}`, 'fine lt-code'), button('Close', 'secondary small', async () => { try { await call('close', { id: t.id }); } catch (e) { say(e.message, true); } showLobby(); }));
      }
      ul.append(li);
    }
    list.append(ul);

    const joinBox = el('section', undefined, 'lt-box');
    joinBox.append(el('h3', 'Join with a code'));
    const code = el('input'); code.type = 'text'; code.maxLength = 12; code.autocomplete = 'off'; code.setAttribute('aria-label', 'Table code');
    const go = button('Join', 'primary small', () => pick({ code: code.value }, joinBox));
    code.onkeydown = e => { if (e.key === 'Enter') go.click(); };
    joinBox.append(code, go);

    const host = el('form', undefined, 'lt-box lt-host');
    host.append(el('h3', 'Host a table'));
    const name = el('input'); name.type = 'text'; name.maxLength = data.name_max; name.value = 'My table'; name.required = true;
    const seats = el('select'); for (let n = data.seats[0]; n <= data.seats[1]; n++) seats.append(option(n, n + ' seats'));
    seats.value = String(data.seats[1]);
    const bots = el('input'); bots.type = 'checkbox'; bots.checked = true;
    const style = el('select'); for (const s of data.bot_styles) if (s.key !== 'equity') style.append(option(s.key, s.label)); style.value = 'balanced';
    const timer = el('select'); for (const t of data.timers) timer.append(option(t, t + ' seconds')); timer.value = '30';
    const listed = el('input'); listed.type = 'checkbox';
    const game = el('select');
    for (const g of data.games) game.append(option(g.key, `${g.name} (${g.hole_cards} hole cards)`));
    game.append(option(data.rotation.key, 'Rotation: the game changes'));
    game.value = 'nlhe';
    const rot = el('fieldset', undefined, 'lt-rotation'); rot.hidden = true;
    rot.append(el('legend', 'Games in the rotation (tick two or more)'));
    const ticks = data.games.map(g => { const c = el('input'); c.type = 'checkbox'; c.value = g.key; c.checked = g.key === 'nlhe' || g.key === 'plo'; rot.append(field(g.name, c)); return c; });
    const every = el('input'); every.type = 'number'; every.min = data.rotation.range[0]; every.max = data.rotation.range[1]; every.value = data.rotation.every;
    rot.append(field('Change the game every (hands)', every));
    game.onchange = () => { rot.hidden = game.value !== data.rotation.key; };
    host.append(field('Name', name), field('Game', game), rot, field('Seats', seats), field('Timer per turn', timer), field('Bot style', style),
      field('Fill empty seats with bots', bots), field('Show this table in the list', listed));
    const make = el('button', 'Host table', 'primary small'); make.type = 'submit';
    host.append(make, el('p', `Blinds ${data.blinds[0]}/${data.blinds[1]} (Short Deck: an ante of 2 from everyone and a button blind of 2), everyone starts with 100 big blinds of play chips. Omaha is pot-limit. ` + data.restart_note, 'fine'));
    host.onsubmit = async e => {
      e.preventDefault();
      try {
        const body = { name: name.value, seats: Number(seats.value), bots: bots.checked, bot_style: style.value, timer: Number(timer.value), listed: listed.checked, game: game.value };
        if (game.value === data.rotation.key) { body.games = ticks.filter(c => c.checked).map(c => c.value); body.rotate_every = Number(every.value); }
        const made = await call('create', body);
        enter(made.id);
      } catch (err) { say(err.message, true); }
    };
    root.append(intro, note, restart, list, joinBox, host);
  }

  async function join(body) {
    try { const r = await call('join', body); enter(r.id); } catch (e) { say(e.message, true); }
  }
  // Joining: ask which chairs are free; with more than one, a seat picker appears next to the Join button, else the only chair is taken.
  async function pick(who, where) {
    let info;
    try { info = await call('peek', who); } catch (e) { say(e.message, true); return; }
    if (info.seated) { enter(info.id); return; }
    const free = info.free_seats;
    if (free.length <= 1) { join({ ...who, ...(free.length ? { seat: free[0].seat } : {}) }); return; }
    const old = where.querySelector('.lt-pick'); if (old) old.remove();
    const box = el('span', undefined, 'lt-pick');
    const sel = el('select'); sel.setAttribute('aria-label', 'Choose a seat');
    for (const f of free) sel.append(option(f.seat, `Seat ${f.seat + 1}${f.kind === 'bot' ? ' (a bot’s)' : ''}`));
    box.append(el('span', `${info.name}: `, 'fine'), sel, button('Sit here', 'primary small', () => join({ ...who, seat: Number(sel.value) })), button('Cancel', 'secondary small', () => box.remove()));
    where.append(box);
  }

  // ---------------------------------------------------------------- the table
  function enter(id) {
    stop(); current = id; view = null; shownDecision = '';
    bannerKey = ''; refreshBanner();
    frame(); showPage(true);
    const top = el('div', undefined, 'lt-top');
    refs.title = el('h3'); refs.code = el('span', '', 'fine lt-code');
    top.append(refs.title, refs.code);
    refs.game = el('p', '', 'lt-game'); refs.game.setAttribute('aria-live', 'polite');           // the game, and for a rotation "PLO · hand 3 of 6 · next: Short Deck"
    felt = el('div', undefined, 'felt lt-felt');
    canvas = el('canvas'); canvas.id = 'live-felt'; canvas.setAttribute('aria-hidden', 'true');
    refs.clock = el('div', undefined, 'lt-clock'); refs.clock.setAttribute('role', 'timer'); refs.clock.hidden = true;
    refs.clockNum = el('strong'); refs.clockWho = el('small', undefined, 'sr-only');
    refs.clock.append(refs.clockNum, refs.clockWho);
    felt.append(canvas, refs.clock);
    refs.turn = el('p', '', 'lt-turn'); refs.turn.setAttribute('role', 'status'); refs.turn.setAttribute('aria-live', 'polite');
    refs.actions = el('div', undefined, 'lt-actions');
    refs.mine = el('p', '', 'sr-only lt-mine');
    refs.showrow = el('div', undefined, 'lt-showrow');                                           // Show cards: kept as it is while its window is open (see showOffer)
    refs.shown = el('p', '', 'lt-shown'); refs.shown.setAttribute('role', 'status');
    refs.controls = el('div', undefined, 'lt-controls');
    refs.config = el('div', undefined, 'lt-config'); refs.config.hidden = true;
    buildConfig();
    refs.hands = el('details', undefined, 'lt-hands');
    refs.handsList = el('ul', undefined, 'lt-handlist');
    refs.hands.append(el('summary', 'Hands at this table'),
      el('p', 'Your own copy of each hand opens in the Played replay. The replay is closed to you while you are dealt into a hand: open it when the hand is over or while you sit out.', 'fine'), refs.handsList);
    refs.hands.addEventListener('toggle', () => { if (refs.hands.open) loadLog(true); });
    refs.logCount = -1; refs.offer = null; refs.showBtn = null;
    refs.result = el('p', '', 'lt-result'); refs.result.setAttribute('role', 'status');
    refs.seats = el('ul', undefined, 'lt-seats');
    refs.log = el('ol', undefined, 'lt-log'); refs.log.setAttribute('aria-label', 'Hand log');
    refs.note = el('p', '', 'fine lt-note');
    const stage = el('div', undefined, 'lt-stage'), side = el('div', undefined, 'lt-side');
    stage.append(refs.game, felt, refs.turn, refs.result, refs.shown, refs.mine, refs.actions, refs.showrow, refs.controls, refs.config, refs.hands);
    side.append(el('h4', 'Seats'), refs.seats, el('h4', 'This hand'), refs.log);
    const grid = el('div', undefined, 'lt-grid');
    grid.append(stage, side);
    root.append(top, grid, refs.note);
    ring = new window.RingTable(canvas);
    sizeNow = 0;
    say('Joining the table…');
    runLoop();
  }

  let pollCtl = null;                                      // the poll in flight: stopped with the table, so a seat given up does not end in a refused request
  function stop() { loop++; if (pollCtl) pollCtl.abort(); if (ring) { ring.play = null; ring = null; } canvas = felt = null; clearInterval(refs.tick); refs.tick = null; refs.showBtn = null; refs.offer = null; }

  async function runLoop() {
    const mine = ++loop;
    let since = null, failures = 0;
    while (mine === loop) {
      if (play.hidden || document.hidden || root.hidden) { await new Promise(r => setTimeout(r, 1000)); since = null; continue; }
      try {
        const q = `id=${encodeURIComponent(current)}${since === null ? '&wait=0' : '&since=' + since}`;
        pollCtl = new AbortController();
        const r = await fetch('/api/tables/state?' + q, { credentials: 'same-origin', signal: pollCtl.signal });
        const data = await r.json().catch(() => ({}));
        if (mine !== loop) return;
        if (r.status === 404) { say('That table is gone.', true); setTimeout(() => { if (mine === loop) showLobby(); }, 1200); return;   /* not if the lobby (or another table) was opened meanwhile: a second redraw wiped a half-filled host form */ }
        if (r.status === 429) { await new Promise(res => setTimeout(res, 2000)); continue; }
        if (!r.ok) throw new Error(data.error || 'The table did not answer');
        if (data.closed) { say(data.reason || 'The table has closed.', true); setTimeout(() => { if (mine === loop) showLobby(); }, 1500); return;   /* not if the lobby (or another table) was opened meanwhile: a second redraw wiped a half-filled host form */ }
        failures = 0; since = data.version;
        draw(data);
      } catch (e) {
        if (mine !== loop) return;
        failures++; say('Connection trouble. Trying again…', true);
        await new Promise(res => setTimeout(res, Math.min(8000, 1000 * failures)));
        since = null;
      }
    }
  }

  const pretty = card => (card[0] === 'T' ? '10' : card[0]) + ({ s: '♠', h: '♥', d: '♦', c: '♣' }[card[1]] || card[1]);          // Td reads as 10♦, as on the felt
  const toFrame = v => {
    if (v.frame) return v.frame;
    return { note: '', street: '', board: [], pot: 0, actor: null, equity: null, result: null,
      players: v.seats.filter(s => s.kind !== 'empty').map(s => ({ name: s.name, label: s.name, seat: s.seat, position: '', stack: s.stack, bet: 0, cards: null, count: 0, folded: false, allin: false })) };
  };

  function draw(v) {
    view = v; stamp = performance.now();
    if (!ring) return;
    say('');
    refs.title.textContent = `${v.name} · blinds ${v.blinds[0]}/${v.blinds[1]} · play chips`;
    refs.code.textContent = v.code ? `Code to share: ${v.code}` : '';
    refs.note.textContent = v.note;
    refs.game.textContent = v.game.rotation ? v.game.rotation.line : `${v.game.name} · ${v.game.structure.replace('-', ' ')}`;
    const me = v.you;
    const here = new Set(toFrame(v).players.map(p => p.seat));
    ring.play = { hero: me.seat, size: v.seats_total, out: v.seats.filter(s => !here.has(s.seat)).map(s => ({ seat: s.seat, label: s.kind === 'empty' ? 'Open seat' : s.name, note: s.kind === 'empty' ? '' : undefined, stack: s.stack })) };
    ring.turnName = v.turn ? v.turn.name : null;
    ring.show(toFrame(v), sizeNow === 0);
    sizeNow = v.seats_total;
    refs.seats.replaceChildren(...v.seats.map(s => {
      const li = el('li');
      const tags = [s.button ? 'button' : '', s.to_act ? 'to act' : '', s.folded ? 'folded' : '', s.allin ? 'all in' : '', s.sitting_out ? 'sitting out' : '',
        s.leaving ? 'leaving' : '', s.reserved ? 'seat reserved' : '', s.kind === 'bot' ? 'bot' : ''].filter(Boolean).join(', ');
      li.append(el('strong', s.kind === 'empty' ? 'Empty seat' : (s.name + (s.kind === 'you' ? ' (you)' : ''))), el('span', ` ${s.stack}${tags ? ' · ' + tags : ''}`, 'fine'));
      if (v.owner && s.kind === 'human') li.append(button('Remove', 'secondary small', async () => { try { await call('remove', { id: v.id, seat: s.seat }); } catch (e) { say(e.message, true); } }));
      return li;
    }));
    refs.log.replaceChildren(...v.log.slice(-10).map(t => el('li', t)));
    refs.result.textContent = v.result ? resultText(v.result) : '';
    refs.shown.textContent = v.last_shown.map(e => `${e.name} showed ${e.cards.map(pretty).join(' ')} (hand ${e.hand})`).join(' · ');
    refs.mine.textContent = me.waiting ? 'You will be dealt in at the next hand.' : me.hole.length ? `Your cards: ${me.hole.map(pretty).join(' ')}` : '';
    refs.mine.className = me.hole.length >= 4 ? 'lt-mine lt-mine-four' : 'sr-only lt-mine';        // four cards are also written out, large, for a phone
    controls(v);
    configure(v);
    showOffer(v);
    actions(v);
    if (refs.hands.open && v.log_count !== refs.logCount) loadLog(false);
    ticker();
  }
  const resultText = r => {
    const won = Object.entries(r.payoffs).filter(([, n]) => n > 0).map(([n, c]) => `${n} +${c}`).join(', ');
    const halves = r.halves ? ' ' + r.halves.map(h => `${h.pot.split(' (')[0]}: ${h.winners.join(' and ')}.`).join(' ') : '';
    const mucked = r.mucked.length ? ` ${r.mucked.join(' and ')} mucked.` : '';
    return `${r.winners.join(' and ')} won${won ? ' (' + won + ')' : ''}.${halves}${mucked}`;
  };

  function controls(v) {
    const me = v.you, parts = [];
    if (me.waiting) parts.push(el('span', 'Waiting for a seat.', 'fine'));
    else {
      if (me.sitting_out) parts.push(button('I’m back', 'primary small', () => act('back')));
      else {
        parts.push(button('Sit out now', 'secondary small', () => act('sitout')));
        parts.push(button(me.sit_next ? 'Cancel: sit out next hand' : 'Sit out next hand', me.sit_next ? 'primary small' : 'secondary small', () => act('sitnext', { on: !me.sit_next })));
      }
      parts.push(button(me.leave_next ? 'Cancel: leave after this hand' : 'Leave after this hand', me.leave_next ? 'primary small' : 'secondary small', () => act('leavenext', { on: !me.leave_next })));
    }
    if (me.can_rebuy) parts.push(button('Rebuy', 'secondary small', () => act('rebuy')));
    parts.push(button('Leave now', 'secondary small', async () => { try { await call('leave', { id: v.id }); } catch (e) { say(e.message, true); } showLobby(); }));
    if (v.owner) parts.push(button('Close table', 'secondary small', async () => { try { await call('close', { id: v.id }); } catch (e) { say(e.message, true); } showLobby(); }));
    if (v.sitting_out_note) parts.push(el('span', v.sitting_out_note, 'fine'));
    refs.controls.replaceChildren(...parts);
  }
  async function act(name, extra) { try { await call(name, { id: current, ...(extra || {}) }); } catch (e) { say(e.message, true); } }

  // The host's timer and bots: built once per table (so a menu being used is not rebuilt by a poll); the server refuses a change while a hand is played.
  function buildConfig() {
    const timer = el('select'); timer.setAttribute('aria-label', 'Action timer');
    for (const t of (lobbyInfo ? lobbyInfo.timers : [15, 30, 60])) timer.append(option(t, t + ' seconds'));
    const bots = el('input'); bots.type = 'checkbox'; bots.setAttribute('aria-label', 'Bots fill the empty seats');
    refs.cfgTimer = timer; refs.cfgBots = bots;
    refs.cfgNote = el('span', '', 'fine');
    timer.onchange = () => setConfig({ timer: Number(timer.value) });
    bots.onchange = () => setConfig({ bots: bots.checked });
    const l1 = field('Timer per turn', timer), l2 = field('Bots fill empty seats', bots);
    refs.config.append(el('strong', 'Host'), l1, l2, refs.cfgNote);
  }
  async function setConfig(body) {
    try { await call('config', { id: current, ...body }); say(''); } catch (e) { say(e.message, true); if (view) configure(view, true); }
  }
  function configure(v, force) {
    refs.config.hidden = !v.owner;
    if (!v.owner) return;
    for (const c of [refs.cfgTimer, refs.cfgBots]) c.disabled = !v.can_configure;
    if (force || document.activeElement !== refs.cfgTimer) refs.cfgTimer.value = String(v.timer);
    refs.cfgBots.checked = Boolean(v.bots);
    refs.cfgNote.textContent = v.can_configure ? '' : 'These can be changed between hands.';
  }

  // Show cards: a button that outlives the next deal for the 6 seconds the server keeps the window open. It is created once per hand number and only
  // its label is changed afterwards, so neither a poll nor the next deal rebuilds it (a press would otherwise land on a button that was replaced).
  function showOffer(v) {
    const offer = v.you.show;
    if (!offer) { refs.showrow.replaceChildren(); refs.showBtn = null; refs.offer = null; return; }
    refs.offer = { hand: offer.hand, left: offer.ms_left, at: performance.now(), pressed: offer.pressed };
    if (!refs.showBtn || refs.showBtn.dataset.hand !== String(offer.hand)) {
      const b = el('button', 'Show cards', 'primary big lt-show'); b.type = 'button'; b.dataset.hand = String(offer.hand);
      b.onclick = async () => {
        b.disabled = true;
        try { await call('show', { id: current, hand: offer.hand }); } catch (e) { say(e.message, true); }
      };
      refs.showBtn = b;
      refs.showrow.replaceChildren(b, el('span', 'Optional: your cards are shown to the table only if you press this.', 'fine'));
    }
    paintShow();
  }
  function paintShow() {
    const b = refs.showBtn, o = refs.offer;
    if (!b || !o) return;
    const left = Math.max(0, o.left - (performance.now() - o.at));
    b.disabled = o.pressed || left <= 0;
    b.textContent = o.pressed ? 'Cards shown' : `Show cards (${Math.ceil(left / 1000)})`;
  }

  // "Hands at this table": the number, game, winner(s) and pot of every hand since the table opened; a link opens your own saved copy in the Played replay.
  async function loadLog(force) {
    let out;
    try { out = await call('log', { id: current }); } catch (e) { say(e.message, true); return; }
    refs.logCount = out.hands.length;
    refs.handsList.replaceChildren(...(out.hands.length ? out.hands.map(h => {
      const li = el('li');
      li.append(el('span', `#${h.hand} · ${h.game_name} · ${h.winners.length ? h.winners.join(' and ') : 'no winner'} won a pot of ${h.pot} `, 'fine'));
      if (h.link && window.HandsUI) li.append(button('Open in Played', 'secondary small', () => { location.hash = '#hands'; window.HandsUI.openPlayed(h.link.session, h.link.id); }));
      else if (!h.link) li.append(el('span', '(saving…)', 'fine'));
      return li;
    }) : [el('li', 'No hand has been played at this table yet.', 'fine')]));
  }

  function actions(v) {
    const me = v.you, legal = me.legal;
    const same = JSON.stringify([v.hand, legal]);
    if (legal && same === shownDecision) return;           // the same decision: keep the row (and a bet size being set) as it is
    shownDecision = legal ? same : '';
    busy = false;
    if (!legal) {
      refs.actions.replaceChildren();
      if (v.turn) refs.turn.textContent = v.turn.human && v.turn.seat === me.seat ? '' : `Waiting for ${v.turn.name}…`;
      else refs.turn.textContent = v.next_deal_in !== null ? `Next hand in ${Math.ceil(v.next_deal_in)} s` : (v.phase === 'idle' ? 'Waiting for another player or the next hand.' : '');
      return;
    }
    refs.turn.textContent = 'Your turn';
    const send = action => {
      if (busy) return; busy = true;
      call('act', { id: view.id, hand: view.hand, version: view.version, action }).catch(e => { busy = false; say(e.message, true); });
    };
    const key = (label, hint, k, cls, fn) => {
      const b = el('button', undefined, cls); b.type = 'button'; b.dataset.key = k.toLowerCase();
      b.append(el('span', label), el('small', hint), el('kbd', k)); b.onclick = fn; return b;
    };
    const row = [];
    if (legal.fold) row.push(key('Fold', 'Give up the pot', 'F', 'secondary big', () => send({ kind: 'fold' })));
    row.push(legal.call > 0 ? key(`Call ${legal.call}`, 'Match the bet', 'C', 'primary big', () => send({ kind: 'call' }))
      : key('Check', 'Pass without betting', 'C', 'primary big', () => send({ kind: 'call' })));
    const r = legal.raise;
    let sizing = null;
    if (r) {
      if (r.min === r.max) row.push(key(`${r.verb} ${r.verb === 'Raise' ? 'to ' : ''}${r.min}`, 'The only size allowed', 'B', 'primary big', () => send({ kind: 'raise', to: r.min })));
      else {
        const start = (r.presets.find(p => p.label === '¾ pot') || r.presets[0]).to;
        const slider = el('input'), number = el('input');
        slider.type = 'range'; number.type = 'number';
        for (const i of [slider, number]) { i.min = r.min; i.max = r.max; i.step = 1; i.value = start; }
        slider.setAttribute('aria-label', `${r.verb} size`); number.setAttribute('aria-label', `${r.verb} to amount`);
        const go = key('', 'Use the sizes below', 'B', 'primary big', () => send({ kind: 'raise', to: Number(number.value) }));
        const set = value => {
          const n = Math.max(r.min, Math.min(r.max, Math.round(Number(value) || r.min)));
          slider.value = n; number.value = n; go.firstChild.textContent = `${r.verb} ${r.verb === 'Raise' ? 'to ' : ''}${n}`;
        };
        slider.oninput = () => set(slider.value); number.onchange = () => set(number.value);
        const step = (label, aria, d) => { const b = el('button', label, 'pill'); b.type = 'button'; b.setAttribute('aria-label', aria); b.onclick = () => set(Number(number.value) + d); return b; };
        sizing = el('div', undefined, 'sizing');
        sizing.append(...r.presets.map(p => { const b = el('button', `${p.label} · ${p.to}`, 'pill'); b.type = 'button'; b.onclick = () => set(p.to); return b; }),
          step('−', 'Smaller', -r.step), slider, step('+', 'Bigger', r.step), number);
        set(start); row.push(go);
      }
    }
    refs.actions.replaceChildren(...row, ...(sizing ? [sizing] : []));
  }

  // The countdown is only a picture of the server's clock: the server times the turn out, whatever this page shows.
  function ticker() {
    const paint = () => {
      if (!view || !refs.clock) return;
      const t = view.turn, gone = performance.now() - stamp;
      if (t && t.ms_left !== null) {
        const left = Math.max(0, t.ms_left - gone), share = Math.min(1, left / t.total_ms);
        refs.clock.hidden = false;
        refs.clock.style.setProperty('--share', String(Math.round(share * 360)) + 'deg');
        refs.clock.classList.toggle('low', left < 8000);
        refs.clockNum.textContent = String(Math.ceil(left / 1000));
        refs.clockWho.textContent = t.seat === view.you.seat ? 'Your turn' : t.name;
      } else refs.clock.hidden = true;
      paintShow();
      if (!view.you.legal && !view.turn && view.next_deal_in !== null) refs.turn.textContent = `Next hand in ${Math.max(0, Math.ceil(view.next_deal_in - gone / 1000))} s`;
    };
    paint();
    if (!refs.tick) refs.tick = setInterval(paint, 250);
  }

  document.addEventListener('keydown', e => {
    if (root.hidden || play.hidden || e.ctrlKey || e.metaKey || e.altKey) return;
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (/^(BUTTON|SUMMARY|A)$/.test(e.target.tagName) && (e.key === 'Enter' || e.key === ' ')) return;
    const k = e.key.toLowerCase();
    const b = refs.actions && [...refs.actions.querySelectorAll('button')].find(x => !x.disabled && x.dataset.key === k);
    if (b) { e.preventDefault(); b.click(); }
  });
  open.onclick = () => { if (root.hidden) showLobby(); else leaveToPlay(); };

  // The seated banner (rejoin): shown on every tab for each table this account is seated at, except the one that is open right now.
  let bannerKey = '';
  function ret(id) { location.hash = '#play'; enter(id); }
  async function refreshBanner() {
    if (document.hidden) return;
    let out;
    try { out = await call('mine'); } catch (e) { return; }
    held = out.tables.length > 0;
    mark();
    if (!out.live) delete document.documentElement.dataset.liveOk;      // not in a live hand (any more): the page asks the server itself (see app.js: it was started in the middle of a hand)
    const here = !root.hidden && current;
    const rows = out.tables.filter(t => t.id !== here);
    const key = JSON.stringify(rows.map(t => [t.id, t.name, t.sitting_out]));
    if (key === bannerKey) return;
    bannerKey = key;
    banner.replaceChildren(...rows.map(t => {
      const line = el('div', undefined, 'lt-banner-row');
      line.append(el('span', `You are seated at ${t.name}${t.sitting_out ? ' (sitting out)' : ''}. `), button('Return', 'primary small', () => ret(t.id)));
      return line;
    }));
    banner.hidden = !rows.length;
  }
  refreshBanner();
  setInterval(refreshBanner, 20000);
  document.addEventListener('visibilitychange', () => { bannerKey = ''; refreshBanner(); });
  window.addEventListener('hashchange', () => { bannerKey = ''; refreshBanner(); });
  window.PrivateTables = { open: showLobby, enter };
})();
