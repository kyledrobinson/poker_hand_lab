'use strict';
/* Seats you can select: real focusable buttons laid over a table canvas (one per seat, "Seat 4, Bot 4, Nit, 182 chips"), and the
   seat panel that opens for the chosen one. For a bot it holds the style picker, six sliders (tightness, aggression, bluffing,
   stubbornness, shove tendency, skill), Copy to all bots, Reset, Random personality and that seat's running stats; for you it says
   "This is you" and offers a seat change. All of it goes through /api/seat/* (seats.py); nothing here decides how a bot plays.
   Used by the Play tab (full tables and heads-up), Hands-tab practice and Design play. */
(function () {
  const WORDS = {
    tightness: ['plays almost anything', 'folds all but the best'],
    aggression: ['mostly checks and calls', 'bets or raises whenever it can'],
    bluffing: ['never bluffs', 'bluffs often'],
    stubbornness: ['folds when the price is wrong', 'calls without the odds'],
    shove: ['never shoves', 'shoves whenever it can'],
    skill: ['careless', 'precise'],
    pace: ['fast', 'slow'],
  };
  const info = () => (typeof catalog !== 'undefined' && catalog && catalog.seat_tuning) || null;
  const money = n => Number(n).toLocaleString('en-US');

  // One panel for the page: only one seat is open at a time, wherever it is.
  let panel = null, current = null;

  function build() {
    if (panel) return panel;
    const root = el('aside', undefined, 'seat-panel');
    root.id = 'seat-panel';
    root.setAttribute('role', 'dialog');
    root.setAttribute('aria-label', 'Seat settings');
    root.hidden = true;
    const head = el('div', undefined, 'sp-head');
    const title = el('h3');
    title.id = 'sp-title';
    const close = el('button', '×', 'secondary small');
    close.type = 'button';
    close.id = 'sp-close';
    close.setAttribute('aria-label', 'Close the seat panel');
    head.append(title, close);
    const you = el('div', undefined, 'sp-you');
    you.id = 'sp-you';
    const bot = el('div', undefined, 'sp-bot');
    bot.id = 'sp-bot';
    const stats = el('div', undefined, 'sp-stats');
    stats.id = 'sp-stats';
    const note = el('p', undefined, 'fine');
    note.id = 'sp-note';
    note.setAttribute('role', 'status');
    root.append(head, you, bot, stats, note);
    document.body.append(root);
    close.onclick = () => closePanel(true);
    root.addEventListener('keydown', e => { if (e.key === 'Escape') { e.stopPropagation(); closePanel(true); } });
    panel = root;
    return root;
  }

  function closePanel(focus) {
    if (!panel || panel.hidden) return;
    panel.hidden = true;
    const was = current;
    current = null;
    if (was) {
      was.host.select(null);
      if (was.host.mark) was.host.mark();
      if (focus) { const b = was.host.buttonFor(was.seat); if (b) b.focus({ preventScroll: true }); }
    }
  }

  function statsRows(stats) {
    const rows = [['Hands', stats.hands], ['VPIP', stats.vpip === null ? 'n/a' : stats.vpip + '%'],
      ['Raise %', stats.raise_pct === null ? 'n/a' : stats.raise_pct + '%'], ['Net bb', (stats.net_bb > 0 ? '+' : '') + stats.net_bb]];
    const list = el('dl', undefined, 'sp-statlist');
    for (const [k, v] of rows) { const box = el('div'); box.append(el('dt', k), el('dd', String(v))); list.append(box); }
    return list;
  }

  function render(host, seat, out) {
    const root = build();
    $('sp-title').textContent = `Seat ${seat + 1} · ${out.label}`;
    const you = $('sp-you'), bot = $('sp-bot');
    you.replaceChildren();
    bot.replaceChildren();
    $('sp-note').textContent = '';
    if (out.hero) {
      you.hidden = false; bot.hidden = true;
      you.append(el('p', 'This is you. The sliders are for the bots.'));
      if (out.can_move_hero) {
        const label = el('label', 'Sit in seat');
        const pick = el('select');
        pick.id = 'sp-seat-pick';
        for (let s = 0; s < host.count(); s += 1) if (s !== seat) pick.append(new Option(`Seat ${s + 1}`, String(s)));
        label.append(pick);
        const go = el('button', 'Change seat', 'secondary small');
        go.type = 'button';
        go.id = 'sp-move';
        go.onclick = async () => {
          try {
            const done = await api('seat/hero', { token: host.token(), seat: Number(pick.value) });
            $('sp-note').textContent = done.message;
            host.moved(done);
          } catch (e) { $('sp-note').textContent = e.message; }
        };
        you.append(label, go, el('p', out.pending_hero === null || out.pending_hero === undefined
          ? 'A seat change takes effect from the next hand, and your chips move with you.'
          : `You will sit in seat ${out.pending_hero + 1} from the next hand.`, 'fine'));
      } else {
        you.append(el('p', 'Seats do not move in this kind of hand.', 'fine'));
      }
    } else {
      you.hidden = true; bot.hidden = false;
      renderBot(host, seat, out, bot);
    }
    $('sp-stats').replaceChildren(el('h4', 'This session'), statsRows(out.stats), el('p', out.stats.note, 'fine'));
    root.hidden = false;
  }

  function renderBot(host, seat, out, bot) {
    const cat = info(), setup = out.setup;
    const label = el('label', 'Style');
    const select = el('select');
    select.id = 'sp-style';
    for (const p of cat.presets) select.append(new Option(p.label, p.key));
    select.append(new Option('Custom', 'custom'));
    select.value = setup.custom ? 'custom' : setup.base;
    label.append(select);
    const about = el('p', undefined, 'fine');
    about.id = 'sp-about';
    const preset = key => cat.presets.find(p => p.key === key);
    about.textContent = setup.custom
      ? `Custom: started from ${(preset(setup.base) || {}).label}; the sliders below are moved from that style.`
      : (preset(setup.base) || {}).about;
    const sliders = el('div', undefined, 'sp-sliders');
    const outputs = {};
    let base = setup.base;
    const values = () => Object.fromEntries(cat.sliders.map(s => [s.key, Number($(`sp-slider-${s.key}`).value)]));
    const paced = setup.pace !== undefined && Boolean(host.clocked && host.clocked());     // Pace matters only on a chess-clock table
    const pace = () => (paced ? { pace: Number($('sp-slider-pace').value) } : {});
    const send = async (body, op) => {
      try {
        const was = document.activeElement && document.activeElement.id;
        const done = await api('seat/' + (op || 'tune'), { token: host.token(), seat, ...body });
        host.tuned(seat, done, op || 'tune');
        render(host, seat, done);
        $('sp-note').textContent = done.when;
        const again = was && document.getElementById(was);
        (again || $('sp-style') || panel).focus({ preventScroll: true });
        return done;
      } catch (e) { $('sp-note').textContent = e.message; return null; }
    };
    for (const s of cat.sliders) {
      const row = el('div', undefined, 'sp-slider');
      const name = el('label', s.label);
      name.htmlFor = `sp-slider-${s.key}`;
      const number = el('output', String(setup.sliders[s.key]), 'sp-num');
      number.id = `sp-num-${s.key}`;
      const range = el('input');
      range.type = 'range';
      range.min = 0; range.max = 100; range.step = 1;
      range.id = `sp-slider-${s.key}`;
      range.value = setup.sliders[s.key];
      range.title = s.about;
      range.setAttribute('aria-valuetext', `${range.value} of 100`);
      const [low, high] = WORDS[s.key];
      range.oninput = () => { number.textContent = range.value; range.setAttribute('aria-valuetext', `${range.value} of 100`); };
      range.onchange = () => send({ setup: { base, sliders: values(), ...pace() } });
      outputs[s.key] = number;
      const top = el('div', undefined, 'sp-slider-top');
      top.append(name, number);
      row.append(top, range, el('span', `0 ${low} · 100 ${high}`, 'fine'));
      sliders.append(row);
    }
    const skill = el('p', setup.skill_text, 'fine');
    skill.id = 'sp-skill';
    if (paced) {                       // Pace: how slowly this bot thinks on the clock (it is not part of its style)
      const row = el('div', undefined, 'sp-slider sp-pace');
      const name = el('label', 'Pace');
      name.htmlFor = 'sp-slider-pace';
      const number = el('output', String(setup.pace), 'sp-num');
      number.id = 'sp-num-pace';
      const range = el('input');
      range.type = 'range'; range.min = 0; range.max = 100; range.step = 1;
      range.id = 'sp-slider-pace';
      range.value = setup.pace;
      range.title = 'How long this bot takes to decide on a chess clock: fast bots keep time in the bank, slow ones run short. Skill matters too: a careless bot wastes time on easy spots.';
      range.setAttribute('aria-valuetext', `${range.value} of 100`);
      range.oninput = () => { number.textContent = range.value; range.setAttribute('aria-valuetext', `${range.value} of 100`); };
      range.onchange = () => send({ setup: { base, sliders: values(), pace: Number(range.value) } });
      const top = el('div', undefined, 'sp-slider-top');
      top.append(name, number);
      row.append(top, range, el('span', `0 ${WORDS.pace[0]} · 100 ${WORDS.pace[1]}`, 'fine'));
      sliders.append(row);
    }
    select.onchange = () => {
      if (select.value === 'custom') return;
      base = select.value;
      send({ setup: { base, ...pace() } });
    };
    const buttons = el('div', undefined, 'buttons');
    const mk = (text, id, op, tip) => {
      const b = el('button', text, 'secondary small');
      b.type = 'button';
      b.id = id;
      b.title = tip;
      b.onclick = () => send({}, op);
      return b;
    };
    buttons.append(mk('Copy to all bots', 'sp-copy', 'copy', "Give every other bot this seat's style and sliders"),
      mk('Reset', 'sp-reset', 'reset', 'Back to the style this seat was dealt, with that style\'s own sliders'),
      mk('Random personality', 'sp-random', 'random', 'Set the sliders at random (seeded: the same table gives the same sequence)'));
    bot.append(label, about, sliders, skill, buttons);
  }

  async function open(host, seat) {
    const token = host.token();
    if (!token) return;
    build();
    current = { host, seat };
    host.select(seat);
    if (host.mark) host.mark();
    try {
      const out = await api('seat/info', { token, seat });
      if (!current || current.seat !== seat || current.host !== host) return;
      render(host, seat, out);
      $('sp-note').textContent = out.hero ? '' : out.when;
      const first = panel.querySelector('select, input, button');
      if (first) first.focus({ preventScroll: true });
    } catch (e) {
      build();
      $('sp-note').textContent = e.message;
      panel.hidden = false;
    }
  }

  // host: { canvas, token(), count(), seatsOf(layout) -> [{seat, text, rect}], subscribe(fn), select(seat|null), relabel(seat, label),
  //         tuned(seat, out), moved(out) }
  function attach(host) {
    const layer = el('div', undefined, 'seat-layer');
    layer.setAttribute('role', 'group');
    layer.setAttribute('aria-label', host.name || 'Seats');
    host.canvas.insertAdjacentElement('afterend', layer);
    const buttons = new Map();
    host.buttonFor = seat => buttons.get(seat) || null;
    let lastToken = null;
    const mark = () => {
      for (const [seat, b] of buttons) b.classList.toggle('selected', Boolean(current && current.host === host && current.seat === seat));
    };
    host.mark = mark;
    const paint = layout => {
      const token = host.token();
      const seats = layout && token ? host.seatsOf(layout) : [];
      if (token !== lastToken) { lastToken = token; if (current && current.host === host) closePanel(false); }
      layer.hidden = !seats.length || !token;
      const wanted = new Set(seats.map(s => s.seat));
      for (const [seat, b] of buttons) if (!wanted.has(seat)) { b.remove(); buttons.delete(seat); }
      for (const s of seats) {
        let b = buttons.get(s.seat);
        if (!b) {
          b = el('button', undefined, 'seat-hit');
          b.type = 'button';
          b.dataset.seat = String(s.seat);
          b.onclick = () => open(host, s.seat);
          layer.append(b);
          buttons.set(s.seat, b);
        }
        b.setAttribute('aria-label', s.text);
        b.title = s.text + (s.hero ? '' : ' (select to change how it plays)');
        b.style.left = s.rect.x + 'px'; b.style.top = s.rect.y + 'px';
        b.style.width = s.rect.w + 'px'; b.style.height = s.rect.h + 'px';
      }
      mark();
      const order = [...buttons.keys()].sort((a, b) => a - b).map(k => buttons.get(k));         // tab order is seat order
      if (order.some((b, i) => layer.children[i] !== b)) layer.append(...order);
    };
    host.subscribe(paint);
    host.layer = layer;
    return { close: () => closePanel(false), paint, open: seat => open(host, seat), refresh: async () => {
      if (!current || current.host !== host || !host.token()) return;
      try { render(host, current.seat, await api('seat/info', { token: host.token(), seat: current.seat })); } catch (e) { /* the table is gone */ }
    } };
  }

  window.SeatUI = { attach, close: () => closePanel(false), isOpen: () => Boolean(panel && !panel.hidden), words: WORDS, money };
})();
