'use strict';
/* Tournaments on the Play tab (the server side is tourney.py, tourneyplay.py and tourneystore.py). This file owns the "Tournaments"
   choice beside the game selector, the lobby in Table settings (kind, game or mix, structure and its editor, field, seats, payouts,
   opponents), the strip over the table (level, blinds, players left, your stack and rank), the details panel (prizes, bubble, your
   ICM equity, your table, what happened), the notes for a level, a move, a break and the final table, and what you see once you are out.
   The page decides nothing: the server checks every setting, runs every table and says what happened. Text is set with textContent only.
   Play chips only: there is no money in a tournament here, and the other players are the built-in rule bots. */
(function () {
  const PREF = 'play.tourney';
  const cat = () => (typeof catalog !== 'undefined' && catalog && catalog.tourney) || null;
  const fmt = n => Number(n).toLocaleString('en-US');
  const T = {
    on: false, view: null, preview: null, picks: [], calib: null, calibTimer: null, error: '', ticket: 0, timer: null, unfinished: [], mine: [], mineLine: '', mineOwn: '', busy: false, lastLevel: 0, dismissed: '', detail: false, running: false,
    cfg: { kind: 'sng', game: 'nlhe', mixN: 4, structure: 'sng-hyper', field: 9, seats: 9, buyIn: 1000, payouts: '', payKind: 'table', mode: 'mixed', style: 'balanced', policy: 'same',
      custom: { start_stack: 1500, kind: 'hands', n: 6, levels: [{ sb: 10, bb: 20, ante: 0 }, { sb: 15, bb: 30, ante: 0 }, { sb: 25, bb: 50, ante: 0 }, { sb: 50, bb: 100, ante: 0 }] } },
  };
  const gameInfo = key => ((cat() || { games: [] }).games.find(g => g.key === key)) || null;
  const mixInfo = key => ((cat() || { mixes: [] }).mixes.find(m => `mix:${m.key}` === key)) || null;
  const isMix = () => T.cfg.game.startsWith('mix:');
  const mineInfo = key => T.mine.find(m => `my:${m.id}` === key) || null;       // one of the account's saved mixes (loaded when the lobby opens)
  const isMine = () => T.cfg.game.startsWith('my:');
  const keysOfGame = () => (isMine() ? (mineInfo(T.cfg.game) || { games: [] }).games.map(g => g.game) : isMix() ? (mixInfo(T.cfg.game) || { games: [] }).games : [T.cfg.game]);
  const sizesOfGame = () => (isMine() ? (mineInfo(T.cfg.game) || { sizes: [] }).sizes : isMix() ? (mixInfo(T.cfg.game) || { sizes: [] }).sizes : (gameInfo(T.cfg.game) || { sizes: [] }).sizes).filter(n => n >= 2);

  // ---------- remembered settings ----------
  function load() {
    const c = cat();
    if (!c) return;
    const s = window.prefs.get(PREF, null) || {};
    const cfg = T.cfg;
    cfg.kind = c.kinds.includes(s.kind) ? s.kind : 'sng';
    cfg.game = (s.game && (gameInfo(s.game) || mixInfo(s.game) || (typeof s.game === 'string' && /^my:[0-9a-f]{8}$/.test(s.game)))) ? s.game : 'nlhe';
    cfg.mixN = Number.isInteger(s.mixN) && s.mixN >= 1 && s.mixN <= 50 ? s.mixN : 4;
    cfg.structure = s.structure === 'custom' || c.structures.some(x => x.key === s.structure) ? s.structure : (cfg.kind === 'sng' ? 'sng-hyper' : 'mtt-turbo');
    cfg.field = Number.isInteger(s.field) ? s.field : (cfg.kind === 'sng' ? 9 : 18);
    cfg.seats = Number.isInteger(s.seats) ? s.seats : 9;
    cfg.buyIn = Number.isInteger(s.buyIn) ? s.buyIn : c.buy_in;
    cfg.payouts = typeof s.payouts === 'string' ? s.payouts.slice(0, 200) : '';
    cfg.payKind = s.payKind === 'survivor' ? 'survivor' : s.payKind === 'own' || cfg.payouts.trim() ? 'own' : 'table';
    cfg.mode = ['same', 'chosen'].includes(s.mode) ? s.mode : 'mixed';
    cfg.counts = {};
    if (s.counts && typeof s.counts === 'object') {
      for (const p of catalog.profiles || []) if (Number.isInteger(s.counts[p.key]) && s.counts[p.key] > 0 && s.counts[p.key] <= 179) cfg.counts[p.key] = s.counts[p.key];
    }
    cfg.style = (catalog.profiles || []).some(p => p.key === s.style) ? s.style : 'balanced';
    cfg.policy = s.policy === 'quick' ? 'quick' : 'same';
    if (s.custom && Array.isArray(s.custom.levels) && s.custom.levels.length >= 1 && s.custom.levels.length <= 60) {
      const whole = v => Number.isInteger(v) && v >= 0;
      if (s.custom.levels.every(l => l && whole(l.sb) && whole(l.bb) && whole(l.ante)) && whole(s.custom.start_stack) && ['hands', 'minutes'].includes(s.custom.kind) && whole(s.custom.n)) {
        cfg.custom = { start_stack: s.custom.start_stack, kind: s.custom.kind, n: s.custom.n, levels: s.custom.levels.map(l => ({ sb: l.sb, bb: l.bb, ante: l.ante })) };
      }
    }
    T.on = s.on === true;
    fit();
  }
  function save() {
    const c = T.cfg;
    window.prefs.set(PREF, { on: T.on, kind: c.kind, game: c.game, mixN: c.mixN, structure: c.structure, field: c.field, seats: c.seats, buyIn: c.buyIn, payouts: c.payouts, payKind: c.payKind,
      mode: c.mode, style: c.style, counts: c.counts, policy: c.policy, custom: c.custom });
  }
  // Keep the choices inside what the chosen game or mix seats (the server checks again).
  function fit() {
    const c = T.cfg, sizes = sizesOfGame();
    if (sizes.length && !sizes.includes(c.seats)) c.seats = sizes.includes(9) ? 9 : Math.max(...sizes);
    const list = (cat() || { structures: [] }).structures.filter(s => s.kind === c.kind);
    if (c.structure !== 'custom' && !list.some(s => s.key === c.structure)) c.structure = list.length ? list[0].key : 'custom';
    if (c.kind === 'sng' && c.field > c.seats) c.field = c.seats;
    if (c.kind === 'mtt' && c.field <= c.seats) c.field = c.seats * 2;
    if (c.policy === 'quick' && !quickNeeded()) c.policy = 'same';
  }
  const quickNeeded = () => keysOfGame().some(k => { const g = gameInfo(k); return g && g.quick; });

  // ---------- what the server is asked ----------
  function customBody() {
    const c = T.cfg.custom;
    return { name: 'Custom', start_stack: c.start_stack, levels: c.levels.map(l => ({ sb: l.sb, bb: l.bb, ante: l.ante })), length: { kind: c.kind, n: c.n } };
  }
  function payoutList() {
    const text = T.cfg.payouts.trim();
    if (!text) return null;
    const parts = text.split(/[\s,;]+/).filter(Boolean);
    const out = parts.map(p => (/^\d+(\.\d{1,2})?$/.test(p) ? Number(p) : NaN));
    return out.length && out.every(v => v > 0) ? out : undefined;       // undefined: not a list of percentages
  }
  function body(seed) {
    const c = T.cfg;
    const out = { kind: c.kind, seats: c.seats, field: c.field, buy_in: c.buyIn, structure: c.structure === 'custom' ? customBody() : c.structure,
      opponents: c.mode === 'chosen' ? { mode: 'chosen', counts: Object.assign({}, c.counts) } : { mode: c.mode, style: c.style }, policy: c.policy };
    if (seed !== undefined) out.seed = seed;
    if (isMine()) out.rotation = { saved: c.game.slice(3) };
    else if (isMix()) out.rotation = { preset: c.game.slice(4), n: c.mixN };
    else out.game = c.game;
    if (c.payKind === 'survivor') out.payouts = 'survivor';
    else if (c.payKind === 'own') {
      const pay = payoutList();
      if (pay === undefined) throw Error('Payouts are percentages separated by commas, such as 50, 30, 20. Choose the standard table to leave it to the site.');
      if (pay) out.payouts = pay;
    }
    return Object.assign(out, window.PlayedUI ? PlayedUI.request() : {});
  }
  // The game, table size and bot policy: what decides which field sizes are offered (the server answers with the allowed quick picks).
  function picksBody() {
    const c = T.cfg;
    const out = { seats: c.seats, policy: c.policy };
    if (isMine()) out.rotation = { saved: c.game.slice(3) };
    else if (isMix()) out.rotation = { preset: c.game.slice(4), n: c.mixN };
    else out.game = c.game;
    return out;
  }
  function refresh() {
    clearTimeout(T.timer);
    const ticket = ++T.ticket;
    T.timer = setTimeout(async () => {
      let out = null, error = '', picks = [];
      try {
        const [preview, offered] = await Promise.all([api('tourney/preview', body()), api('tourney/picks', picksBody()).catch(() => ({ picks: [] }))]);
        out = preview;
        picks = offered.picks || [];
        if (out.error) { error = out.error; out = null; }
      } catch (e) {
        error = e.message;
      }
      if (ticket !== T.ticket) return;
      T.preview = out;
      T.error = error;
      T.picks = picks;
      renderPicks();
      renderPreview();
      syncSummary();
    }, 150);
  }
  // Quick picks for the number of players, each with its table layout; only the sizes this game and these bots allow.
  function pick(p) {
    const c = cat(), cfg = T.cfg;
    if (cfg.kind !== p.kind) {
      cfg.kind = p.kind;
      if (cfg.structure !== 'custom') cfg.structure = (c.structures.find(s => s.kind === p.kind) || {}).key || 'custom';
    }
    cfg.field = p.field;
    fit();
    save();
    renderLobby();
    refresh();
  }
  function renderPicks() {
    const box = document.getElementById('t-picks');
    if (!box) return;
    const list = el('div', undefined, 'tourney-pick-row');
    list.setAttribute('role', 'group');
    list.setAttribute('aria-label', 'Common numbers of players');
    for (const p of T.picks) {
      const b = el('button', undefined, 'pill tourney-pick');
      b.type = 'button';
      b.dataset.field = String(p.field);
      b.title = p.text;
      b.setAttribute('aria-label', p.text);
      b.setAttribute('aria-pressed', String(T.cfg.field === p.field && T.cfg.kind === p.kind));
      b.append(el('strong', String(p.field)), el('small', p.kind === 'sng' ? 'sit-and-go' : p.tables === 1 ? '1 table' : p.sizes.every(n => n === p.sizes[0]) ? `${p.tables} × ${p.sizes[0]}` : `${p.tables} tables`));
      b.onclick = () => pick(p);
      list.append(b);
    }
    box.replaceChildren(el('span', 'Common sizes', 'tourney-pick-label'), T.picks.length ? list : el('span', 'none for these settings', 'fine'));
  }


  // ---------- choosing the mix of opponents ----------
  const bots = () => Math.max(1, T.cfg.field - 1);
  const chosen = () => Object.values(T.cfg.counts).reduce((a, b) => a + b, 0);
  const styleLabel = key => ((catalog.profiles || []).find(p => p.key === key) || { label: key === 'custom' ? 'Custom' : key }).label;
  function mixEditor(c) {
    const cfg = T.cfg;
    const wrap = el('div', undefined, 'tourney-mix');
    wrap.id = 't-mix';
    wrap.setAttribute('role', 'group');
    wrap.setAttribute('aria-label', 'The mix of opponents');
    const presets = el('div', undefined, 'tourney-mix-presets');
    presets.append(el('span', 'Start from', 'tourney-pick-label'));
    for (const m of c.mix_presets || []) {
      const b = el('button', m.name, 'secondary small');
      b.type = 'button';
      b.dataset.preset = m.key;
      b.title = m.about;
      b.onclick = () => applyPreset(m.key);
      presets.append(b);
    }
    const list = el('div', undefined, 'tourney-mix-rows');
    for (const p of catalog.profiles || []) {
      const row = el('div', undefined, 'tourney-mix-row');
      row.dataset.style = p.key;
      const text = el('div', undefined, 'tourney-mix-text');
      text.append(el('strong', p.label), el('small', p.about));
      const stepper = el('div', undefined, 'tourney-stepper');
      const less = el('button', '−', 'secondary small');
      less.type = 'button';
      less.setAttribute('aria-label', `One fewer ${p.label}`);
      less.onclick = () => setCount(p.key, (cfg.counts[p.key] || 0) - 1);
      const input = numberInput(`t-mix-${p.key}`, cfg.counts[p.key] || 0, 0, 179, 1, v => { if (Number.isInteger(v) && v >= 0) setCount(p.key, v, true); });
      input.setAttribute('aria-label', `${p.label}: how many`);
      const more = el('button', '+', 'secondary small');
      more.type = 'button';
      more.setAttribute('aria-label', `One more ${p.label}`);
      more.onclick = () => setCount(p.key, (cfg.counts[p.key] || 0) + 1);
      stepper.append(less, input, more);
      row.append(text, stepper);
      list.append(row);
    }
    const sum = el('p', undefined, 'tourney-mix-sum');
    sum.id = 't-mix-sum';
    sum.setAttribute('role', 'status');
    const fill = el('div', undefined, 'tourney-mix-fill');
    const sel = selectOf('t-mix-fill', (catalog.profiles || []).map(p => [p.key, p.label]), cfg.fillStyle || 'balanced', v => { cfg.fillStyle = v; });
    const lab = el('label');
    lab.append(document.createTextNode('Fill the rest with: '), sel);
    const go = el('button', 'Fill the rest', 'secondary small');
    go.id = 't-mix-fillbtn';
    go.type = 'button';
    go.onclick = () => { const left = bots() - chosen(); if (left > 0) setCount(sel.value, (cfg.counts[sel.value] || 0) + left); };
    const clear = el('button', 'Clear', 'secondary small');
    clear.id = 't-mix-clear';
    clear.type = 'button';
    clear.onclick = () => { cfg.counts = {}; save(); syncMix(); refresh(); };
    fill.append(lab, go, clear);
    wrap.append(presets, list, sum, fill, el('p', 'Seats are drawn from the tournament seed, so the same seed seats the same styles. The bots are hand-tuned rule bots that imitate a style, not models of real players.', 'fine'));
    queueMicrotask(syncMix);
    return wrap;
  }
  function setCount(key, n, typing) {
    n = Math.max(0, Math.min(179, n));
    if (n) T.cfg.counts[key] = n; else delete T.cfg.counts[key];
    save();
    syncMix(typing ? key : null);
    refresh();
  }
  // Bring the numbers, the "N of M chosen" line and the buttons in line with the counts (not touching the box being typed in).
  function syncMix(typingKey) {
    const box = document.getElementById('t-mix');
    if (!box) return;
    const total = chosen(), want = bots();
    for (const p of catalog.profiles || []) {
      const input = document.getElementById(`t-mix-${p.key}`);
      if (input && p.key !== typingKey) input.value = String(T.cfg.counts[p.key] || 0);
      input && input.setAttribute('max', String(want));
    }
    const sum = document.getElementById('t-mix-sum');
    const left = want - total;
    sum.textContent = `${total} of ${want} chosen` + (left > 0 ? `: ${left} to go.` : left < 0 ? `: ${-left} too many.` : '.');
    sum.className = 'tourney-mix-sum' + (left === 0 ? ' ok' : ' error');
    const fillBtn = document.getElementById('t-mix-fillbtn');
    if (fillBtn) fillBtn.disabled = left <= 0;
    const clear = document.getElementById('t-mix-clear');
    if (clear) clear.disabled = total === 0;
  }
  async function applyPreset(key) {
    try {
      const out = await api('tourney/mix', { preset: key, bots: bots() });
      if (out.error) { status(out.error, true); return; }
      T.cfg.counts = out.counts;
      save();
      syncMix();
      refresh();
    } catch (e) {
      status(e.message, true);
    }
  }

  // ---------- the choice beside the game selector ----------
  function decorate() {
    const picker = document.getElementById('variant-picker');
    if (!picker || !cat()) return;
    picker.querySelectorAll('[data-tourney-group]').forEach(n => n.remove());
    const box = el('div', undefined, 'pickgroup');
    box.dataset.tourneyGroup = '1';
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', 'Tournaments');
    const b = el('button', 'Tournaments', 'pill');
    b.type = 'button';
    b.id = 'tourney-pill';
    b.title = 'Play a sit-and-go or a multi-table tournament against the built-in bots, with play chips';
    b.setAttribute('aria-pressed', String(T.on));
    b.onclick = () => set(!T.on);
    box.append(el('span', 'Events', 'pickgroup-label'), b);
    picker.append(box);
    if (T.on) picker.querySelectorAll('button[data-game]').forEach(g => g.setAttribute('aria-pressed', 'false'));
  }
  function set(on) {
    if (on === T.on) return;
    if (on && window.Rotation && Rotation.on()) Rotation.set(false);
    T.on = on;
    save();
    if (on) {
      const details = document.querySelector('#play details.settings');
      if (details) details.open = true;
      leave(false);
      renderLobby();
      listUnfinished();
      loadMine();
      loadCalib();
      refresh();
    } else {
      leave(false);
      renderLobby();
      if (window.RingPlay) RingPlay.invalidate();
      if (window.renderVariants) renderVariants();
      if (window.showDealButton) showDealButton('Deal a hand');
    }
    if (window.renderVariants) renderVariants();
    if (on) { startButton(); status('Set up the tournament in Table settings, then start it.'); }
    syncSummary();
  }
  function startButton() {
    const b = el('button', 'Start the tournament', 'primary big');
    b.id = 'deal';
    b.type = 'button';
    b.disabled = Boolean(T.error) || T.calibRunning === true;
    b.onclick = () => deal();
    $('actions').replaceChildren(b);
  }
  function syncSummary() {
    if (!T.on || T.running) return;
    const p = T.preview;
    const line = T.error ? T.error : p ? `${p.name}: ${p.kind === 'sng' ? 'sit-and-go' : 'multi-table'}, ${p.field} players, ${p.seats} seats a table, ${p.structure.name}.` : '';
    $('variant-summary').textContent = line;
    const stakes = document.getElementById('stakes'), chips = document.getElementById('stack-chips'), note = document.getElementById('stakes-note');
    if (stakes) stakes.hidden = true;
    if (chips) chips.hidden = true;
    if (note) note.textContent = 'A tournament sets its own blinds and stacks in the Tournaments settings above.';
    const go = document.getElementById('deal');
    if (go && go.textContent === 'Start the tournament') go.disabled = Boolean(T.error) || T.calibRunning === true;
  }

  // ---------- the lobby ----------
  const field = (label, control, id) => {
    const l = el('label');
    if (id) l.id = id;
    l.append(document.createTextNode(label), control);
    return l;
  };
  function selectOf(id, items, value, onchange) {
    const s = el('select');
    s.id = id;
    s.replaceChildren(...items.map(([v, label, off]) => { const o = new Option(label, v); o.disabled = Boolean(off); if (off) o.title = label; return o; }));
    s.value = String(value);
    s.onchange = () => onchange(s.value);
    return s;
  }
  function numberInput(id, value, min, max, step, onchange) {
    const i = el('input');
    i.id = id; i.type = 'number'; i.value = String(value); i.min = String(min); i.max = String(max); i.step = String(step || 1);
    i.setAttribute('inputmode', 'numeric');
    i.addEventListener('input', () => onchange(i.value.trim() === '' ? NaN : Number(i.value)));
    return i;
  }
  function renderLobby() {
    const box = document.getElementById('tourney-box');
    const c = cat();
    if (!box) return;
    box.hidden = !T.on || !c;
    if (box.hidden) return;
    const cfg = T.cfg;
    const changed = (rebuild) => { fit(); save(); if (rebuild) renderLobby(); refresh(); };
    const rows = [];
    rows.push(field('Kind', selectOf('t-kind', [['sng', 'Sit-and-go (one table)'], ['mtt', 'Multi-table tournament']], cfg.kind, v => {
      cfg.kind = v;
      cfg.structure = (c.structures.find(s => s.kind === v) || {}).key || 'custom';
      cfg.field = v === 'sng' ? cfg.seats : Math.min(cfg.seats * 2, c.max_field);
      changed(true);
    })));
    const gameItems = c.games.map(g => [g.key, g.name]).concat(c.mixes.map(m => [`mix:${m.key}`, `Mix: ${m.name}`]),
      T.mine.map(m => [`my:${m.id}`, m.enabled ? `My mix: ${m.name}` : `My mix: ${m.name} (${m.reason})`, !m.enabled]));
    rows.push(field('Game', selectOf('t-game', gameItems, cfg.game, v => { cfg.game = v; changed(true); })));
    if (isMine() && mineInfo(cfg.game)) {
      const m = mineInfo(cfg.game);
      const line = el('p', `${m.name}: ${m.order}. ${T.mineLine} ${T.mineOwn}`, 'fine tourney-mixline');
      line.id = 't-mixline';
      rows.push(line);
    } else if (isMix()) {
      const line = el('p', c.mix_line, 'fine tourney-mixline');
      line.id = 't-mixline';
      rows.push(line);
    }
    if (isMix()) rows.push(field('Hands per game (1 to 50)', numberInput('t-mixn', cfg.mixN, 1, 50, 1, v => { if (Number.isInteger(v) && v >= 1 && v <= 50) { cfg.mixN = v; changed(false); } })));
    const sizes = sizesOfGame();
    rows.push(field('Seats at a table', selectOf('t-seats', sizes.map(n => [n, String(n)]), cfg.seats, v => { cfg.seats = Number(v); changed(true); })));
    const structures = c.structures.filter(s => s.kind === cfg.kind).map(s => [s.key, s.name]).concat([['custom', 'Custom structure']]);
    rows.push(field('Structure', selectOf('t-structure', structures, cfg.structure, v => { cfg.structure = v; changed(true); })));
    const top = cfg.kind === 'sng' ? cfg.seats : c.max_field;
    rows.push(field(cfg.kind === 'sng' ? `Players (2 to ${cfg.seats})` : `Players (${cfg.seats + 1} to ${c.max_field})`,
      numberInput('t-field', cfg.field, 2, top, 1, v => { if (Number.isInteger(v)) { cfg.field = v; save(); syncMix(); refresh(); } else { T.error = 'The number of players must be a whole number.'; renderPreview(); syncSummary(); } })));
    rows.push(field(`Buy-in in play chips (${c.buy_in_range[0]} to ${fmt(c.buy_in_range[1])})`, numberInput('t-buyin', cfg.buyIn, c.buy_in_range[0], c.buy_in_range[1], 1, v => {
      if (Number.isInteger(v)) { cfg.buyIn = v; save(); refresh(); }
    })));
    rows.push(field('Prizes', selectOf('t-paykind', [['table', 'Standard table'], ['survivor', 'Survivor: top tenth get their buy-in back, winner takes the rest'], ['own', 'My own percentages']], cfg.payKind, v => {
      cfg.payKind = v;
      changed(true);
    })));
    if (cfg.payKind === 'own') {
      const pay = el('input');
      pay.id = 't-payouts'; pay.type = 'text'; pay.value = cfg.payouts; pay.maxLength = 200; pay.placeholder = '50, 30, 20'; pay.autocomplete = 'off';
      pay.addEventListener('input', () => { cfg.payouts = pay.value; save(); refresh(); });
      rows.push(field('Percentages by place, adding up to 100', pay));
    }
    rows.push(field('Opponents', selectOf('t-mode', [['mixed', 'Mixed table (styles drawn from the seed)'], ['same', 'All the same style'], ['chosen', 'Choose the mix']], cfg.mode, v => {
      cfg.mode = v;
      if (v === 'chosen' && !Object.values(cfg.counts).some(n => n > 0)) { changed(true); applyPreset('mixed-bag'); return; }
      changed(true);
    })));
    if (cfg.mode === 'same') rows.push(field('Style', selectOf('t-style', (catalog.profiles || []).map(p => [p.key, p.label]), cfg.style, v => { cfg.style = v; changed(false); })));
    if (quickNeeded()) {
      rows.push(field('Other tables', selectOf('t-policy', c.policies.map(p => [p.key, p.label]), cfg.policy, v => { cfg.policy = v; changed(true); }), 't-policy-label'));
    }
    const fields = el('div', undefined, 'fields');
    fields.append(...rows);
    const picks = el('div', undefined, 'tourney-picks');
    picks.id = 't-picks';
    const parts = [el('p', 'Tournament', 'tourney-title'), fields, picks];
    if (cfg.mode === 'chosen') parts.push(mixEditor(c));
    if (cfg.structure === 'custom') parts.push(structureEditor(c, changed));
    else {
      const s = c.structures.find(x => x.key === cfg.structure);
      if (s) parts.push(el('p', s.about, 'fine tourney-about'));
    }
    const prev = el('div', undefined, 'tourney-preview');
    prev.id = 'tourney-preview';
    prev.setAttribute('role', 'status');
    parts.push(prev);
    const honest = el('p', c.honest + ' ' + c.rules.join(' '), 'fine tourney-honest');
    honest.id = 'tourney-honest';
    if (window.TourneyResults) {
      const hist = el('button', 'Results and history', 'secondary small');
      hist.id = 'tourney-history-btn';
      hist.type = 'button';
      hist.onclick = () => TourneyResults.openHistory();
      parts.push(hist);
    }
    const un = el('div', undefined, 'tourney-unfinished');
    un.id = 'tourney-unfinished';
    const calib = el('div', undefined, 'tourney-calib');
    calib.id = 't-calib';
    parts.push(un, calib, honest);
    box.replaceChildren(...parts);
    renderPicks();
    renderPreview();
    renderUnfinished();
    renderCalib();
  }
  function structureEditor(c, changed) {
    const cu = T.cfg.custom;
    const wrap = el('div', undefined, 'tourney-editor');
    wrap.id = 't-editor';
    const top = el('div', undefined, 'fields');
    top.append(
      field('Starting stack (chips)', numberInput('t-stack', cu.start_stack, 200, 10000000, 1, v => { if (Number.isInteger(v)) { cu.start_stack = v; save(); refresh(); } })),
      field('Levels last', selectOf('t-len-kind', [['hands', 'a number of hands'], ['minutes', 'a number of minutes']], cu.kind, v => {
        cu.kind = v;
        const r = v === 'hands' ? c.level_hands : c.level_minutes;
        cu.n = Math.min(Math.max(cu.n, r[0]), r[1]);
        changed(true);
      })),
      field(cu.kind === 'hands' ? `Hands per level (${c.level_hands[0]} to ${c.level_hands[1]})` : `Minutes per level (${c.level_minutes[0]} to ${c.level_minutes[1]})`,
        numberInput('t-len-n', cu.n, 1, 200, 1, v => { if (Number.isInteger(v)) { cu.n = v; save(); refresh(); } })));
    const table = el('table', undefined, 'tourney-levels');
    table.id = 't-levels';
    const head = el('tr');
    ['Level', 'Small blind', 'Big blind', 'Ante', ''].forEach(h => head.append(el('th', h)));
    table.append(head);
    cu.levels.forEach((l, i) => {
      const tr = el('tr');
      tr.append(el('td', String(i + 1)));
      for (const key of ['sb', 'bb', 'ante']) {
        const td = el('td');
        const inp = numberInput(`t-lv-${i}-${key}`, l[key], 0, 1000000000, 1, v => { if (Number.isInteger(v)) { l[key] = v; save(); refresh(); } });
        inp.setAttribute('aria-label', `Level ${i + 1} ${key === 'sb' ? 'small blind' : key === 'bb' ? 'big blind' : 'ante'}`);
        td.append(inp);
        tr.append(td);
      }
      const td = el('td');
      const rm = el('button', 'Remove', 'secondary small');
      rm.type = 'button';
      rm.setAttribute('aria-label', `Remove level ${i + 1}`);
      rm.disabled = cu.levels.length <= 1;
      rm.onclick = () => { cu.levels.splice(i, 1); changed(true); };
      td.append(rm);
      tr.append(td);
      table.append(tr);
    });
    const add = el('button', 'Add a level', 'secondary small');
    add.id = 't-add-level';
    add.type = 'button';
    add.disabled = cu.levels.length >= 60;
    add.onclick = () => {
      const last = cu.levels[cu.levels.length - 1];
      const bb = Math.max(last.bb + 1, Math.round(last.bb * 1.4));
      cu.levels.push({ sb: Math.max(1, Math.round(bb / 2)), bb, ante: last.ante ? Math.round(bb / 8) : 0 });
      changed(true);
    };
    wrap.append(top, table, add, el('p', 'After the last level the blinds double every level, so the tournament always ends.', 'fine'));
    return wrap;
  }
  function renderPreview() {
    const box = document.getElementById('tourney-preview');
    if (!box) return;
    const go = document.getElementById('deal');
    if (go && go.textContent === 'Start the tournament') go.disabled = Boolean(T.error) || T.calibRunning === true;
    if (T.error) { box.replaceChildren(el('p', T.error, 'fine error')); return; }
    const p = T.preview;
    if (!p) { box.replaceChildren(); return; }
    const lines = [];
    lines.push(el('p', `${p.layout}${p.kind === 'sng' ? ' (a sit-and-go)' : ''}, ${fmt(p.structure.start_stack)} chips each. Prize pool ${fmt(p.pool)} play chips (${fmt(p.buy_in)} each).`, 'fine tourney-layout'));
    const first = p.structure.levels[0];
    lines.push(el('p', `Level 1: blinds ${first.sb}/${first.bb}${first.ante ? `, ante ${first.ante}` : ''}. ${p.structure.length.kind === 'hands' ? `Levels last ${p.structure.length.n} hand${p.structure.length.n === 1 ? '' : 's'} at your table.` : `Levels last ${p.structure.length.n} minute${p.structure.length.n === 1 ? '' : 's'} of play.`}`, 'fine'));
    if (p.opponents) lines.push(el('p', `Opponents: ${p.opponents.name}${p.opponents.mode === 'chosen' ? ` (${Object.entries(p.opponents.counts).map(([k, n]) => `${n} ${styleLabel(k)}`).join(', ')})` : ''}.`, 'fine tourney-field-mix'));
    lines.push(el('p', `Prizes: ${p.payouts.map(x => `${ordinal(x.place)} ${fmt(x.prize)}`).join(', ')}. ${p.payout_note}`, 'fine'));
    if (p.kind === 'mtt') lines.push(el('p', `Up to ${p.limit} players here: every other table is really dealt, so the field is limited by what these bots can deal between your hands.${p.wait_ms ? ` Expect about ${(p.wait_ms / 1000).toFixed(1)} s of waiting between your hands at the start.` : ''}`, 'fine'));
    box.replaceChildren(...lines);
  }
  const ordinal = n => { const s = ['th', 'st', 'nd', 'rd'], v = n % 100; return n + (s[(v - 20) % 10] || s[v] || s[0]); };


  // ---------- "Measure this computer": the field limits come from the machine that runs the site ----------
  async function loadCalib() {
    try {
      T.calib = await api('tourney/calibrate', { action: 'status' });
    } catch (e) {
      T.calib = null;
    }
    renderCalib();
    pollCalib();
  }
  function pollCalib() {
    clearTimeout(T.calibTimer);
    if (T.calib && T.calib.job.running && T.on) T.calibTimer = setTimeout(loadCalibQuiet, 700);
  }
  async function loadCalibQuiet() {
    const was = T.calib && T.calib.job.running;
    try {
      T.calib = await api('tourney/calibrate', { action: 'status' });
    } catch (e) {
      return;
    }
    if (was && !T.calib.job.running && T.calib.job.finished) await measured();
    renderCalib();
    pollCalib();
  }
  // A new table of costs: the games' limits (in the catalog), the quick picks and the preview are asked for again.
  async function measured() {
    try {
      const fresh = await api('catalog');
      if (fresh && fresh.tourney) catalog.tourney = fresh.tourney;
    } catch (e) { /* the limits the server applies are right either way; the page's copy is refreshed at the next load */ }
    fit();
    refresh();
  }
  async function calibAction(action, extra) {
    try {
      T.calib = await api('tourney/calibrate', Object.assign({ action }, extra || {}));
      if (action === 'forget') await measured();
    } catch (e) {
      status(e.message, true);
      return;
    }
    renderCalib();
    pollCalib();
  }
  function renderCalib() {
    const box = document.getElementById('t-calib');
    if (!box) return;
    const c = T.calib;
    if (!c) { box.replaceChildren(); return; }
    const parts = [el('p', 'This computer', 'tourney-title')];
    const running = c.job.running;
    const line = el('p', running ? `Measuring ${c.job.game ? (gameInfo(c.job.game) || { name: c.job.game }).name : 'the set-up'}: round ${c.job.round} of up to ${c.job.rounds}, ${Math.round(c.job.elapsed)} s of about ${Math.round(c.job.budget)} s.` : c.stored.text, 'fine tourney-calib-text');
    line.id = 't-calib-text';
    line.setAttribute('role', 'status');
    parts.push(line);
    if (running) {
      const bar = el('progress');
      bar.id = 't-calib-progress';
      bar.max = 100;
      bar.value = c.job.percent;
      bar.setAttribute('aria-label', 'Measuring this computer');
      const stop = el('button', 'Stop', 'secondary small');
      stop.id = 't-calib-stop';
      stop.type = 'button';
      stop.onclick = () => calibAction('stop');
      parts.push(bar, stop);
    } else if (c.can_run) {
      const short = el('input');
      short.id = 't-calib-short';
      short.type = 'checkbox';
      short.checked = T.calibShort === true;
      short.onchange = () => { T.calibShort = short.checked; };
      const lab = el('label', undefined, 'tourney-calib-short');
      lab.append(short, document.createTextNode(` Short run (about ${Math.round(c.short_seconds)} seconds instead of about a minute, less exact)`));
      const run = el('button', 'Measure this computer', 'secondary small');
      run.id = 't-calib-run';
      run.type = 'button';
      run.onclick = () => calibAction('start', { short: Boolean(T.calibShort) });
      parts.push(run, lab);
      if (c.stored.state !== 'default') {
        const forget = el('button', c.stored.state === 'measured' ? 'Use the default table' : 'Remove the old measurement', 'secondary small');
        forget.id = 't-calib-forget';
        forget.type = 'button';
        forget.onclick = () => calibAction('forget');
        parts.push(forget);
      }
    } else {
      parts.push(el('p', 'Only the administrator can measure this site\'s computer.', 'fine'));
    }
    if (c.job.error && !running) parts.push(el('p', c.job.error, 'fine error tourney-calib-error'));
    if (c.job.finished && !running) parts.push(el('p', `Measured in ${Math.round(c.job.elapsed)} s. Every other table of an event is dealt by this computer, so the limits above now follow what it measured.`, 'fine'));
    parts.push(el('p', 'Measuring deals real hands of every game at a full table, with the real bots and the quick bots, so it keeps this computer busy until it ends; start your tournament after that. The table is kept in the data folder with the number of processors it was measured on and is ignored if the computer or the code changes.', 'fine'));
    box.replaceChildren(...parts);
    T.calibRunning = running;
    const go = document.getElementById('deal');
    if (go && go.textContent === 'Start the tournament') go.disabled = Boolean(T.error) || running;
  }

  // ---------- unfinished events ----------
  // The saved mixes of this account (the Mixed games table keeps them): each listed, the unusable ones with their reason.
  async function loadMine() {
    try {
      const out = await api('tourney/mymixes', {});
      T.mine = out.mixes || [];
      T.mineLine = out.line || '';
      T.mineOwn = out.own_line || '';
    } catch (e) {
      T.mine = [];
    }
    if (isMine()) {                                           // a remembered choice that is gone or cannot be used goes back to the default
      const m = mineInfo(T.cfg.game);
      if (!m || !m.enabled) T.cfg.game = 'nlhe';
    }
    fit();
    save();
    renderLobby();
    refresh();
  }
  async function listUnfinished() {
    try {
      T.unfinished = (await api('tourney/list', {})).unfinished || [];
    } catch (e) {
      T.unfinished = [];
    }
    renderUnfinished();
  }
  function renderUnfinished() {
    const box = document.getElementById('tourney-unfinished');
    if (!box) return;
    if (!T.unfinished.length) { box.replaceChildren(); return; }
    const list = el('ul', undefined, 'tourney-list');
    for (const u of T.unfinished) {
      const li = el('li');
      const text = u.hero_out ? `${u.game_name}, ${u.structure}: you are out, ${u.players_left} left` : `${u.game_name}, ${u.structure}: ${u.players_left} of ${u.field} left, ${u.steps} hand${u.steps === 1 ? '' : 's'} played`;
      li.append(el('span', text));
      const go = el('button', 'Resume', 'primary small');
      go.type = 'button';
      go.dataset.id = u.id;
      go.onclick = () => resume(u.id);
      const gone = el('button', 'Abandon', 'secondary small');
      gone.type = 'button';
      gone.dataset.id = u.id;
      gone.onclick = () => abandon(u);
      li.append(go, gone);
      list.append(li);
    }
    box.replaceChildren(el('p', 'Unfinished tournaments (only one of each kind can be unfinished)', 'tourney-title'), list);
  }
  async function abandon(u) {
    const ok = window.confirm(`Abandon this ${u.kind === 'sng' ? 'sit-and-go' : 'tournament'}? It will not be counted in your tournament history.`);
    if (!ok) return;
    try {
      await api('tourney/abandon', { id: u.id });
      if (T.view && T.view.id === u.id) leave(true);
      status('The tournament was abandoned.');
    } catch (e) {
      status(e.message, true);
    }
    listUnfinished();
  }

  // ---------- starting, resuming, leaving ----------
  function seed() {
    const box = $('play-seed');
    const v = Number(box.value);
    return Number.isInteger(v) && v >= 0 ? v : 1;
  }
  async function deal() {
    if (T.running && window.RingPlay) { RingPlay.deal(seed()); return; }       // between hands of a running event: the next hand
    if (T.busy) return;
    if (T.error) { status(T.error, true); return; }
    T.busy = true;
    try {
      status('Starting the tournament…');
      const s = seed();
      const view = await api('tourney/start', body(s));
      $('play-seed').value = s + 1;
      await begin(view);
    } catch (e) {
      status(e.message, true);
      listUnfinished();
    } finally {
      T.busy = false;
    }
  }
  async function resume(id) {
    if (T.busy) return;
    T.busy = true;
    try {
      status('Resuming…');
      const view = await api('tourney/resume', { id });
      await begin(view);
    } catch (e) {
      status(e.message, true);
      listUnfinished();
    } finally {
      T.busy = false;
    }
  }
  async function begin(view) {
    T.running = true;
    T.lastLevel = 0;
    T.dismissed = '';
    document.body.classList.add('tourney-on');
    if (view.tourney_over) {
      if (window.RingPlay) RingPlay.beginTourney(view, true);
      T.view = view.tourney;
      T.token = view.token;
      showStrip(view.tourney);
      outPanel(view.tourney);
      return;
    }
    if (window.RingPlay) RingPlay.beginTourney(view, false);
  }
  // The strip is hidden and the event is left saved (it stays in the list to resume).
  function leave(announce) {
    T.running = false;
    T.view = null;
    T.token = null;
    document.body.classList.remove('tourney-on');
    for (const id of ['tourney-strip', 'tourney-banner', 'tourney-detail']) { const n = document.getElementById(id); if (n) n.hidden = true; }
    if (announce) status('Left the tournament. It is saved: resume it from the Tournaments settings.');
    if (T.on) { listUnfinished(); startButton(); syncSummary(); }
  }

  // ---------- the strip, the details and the notes ----------
  function stripOf(t) {
    const parts = [];
    parts.push(el('strong', `Level ${t.level}`, 'tourney-strip-level'));
    parts.push(el('span', `Blinds ${fmt(t.blinds.sb)}/${fmt(t.blinds.bb)}${t.blinds.ante ? ` ante ${fmt(t.blinds.ante)}` : ''}`, 'tourney-strip-blinds'));
    if (!t.finished) parts.push(el('span', `Next ${fmt(t.next_blinds.sb)}/${fmt(t.next_blinds.bb)}${t.next_blinds.ante ? ` ante ${fmt(t.next_blinds.ante)}` : ''}${levelLeft(t)}`, 'tourney-strip-next'));
    parts.push(el('span', `${fmt(t.players_left)} of ${fmt(t.started)} left`, 'tourney-strip-left'));
    parts.push(el('span', `Avg ${fmt(t.average_stack)}`, 'tourney-strip-avg'));
    if (t.hero.alive) parts.push(el('span', `You ${fmt(t.hero.stack)} (${t.hero.bb} bb), ${ordinal(t.hero.rank)}`, 'tourney-strip-you'));
    else parts.push(el('span', t.hero.place ? `You finished ${ordinal(t.hero.place)}${t.hero.prize ? ` and won ${fmt(t.hero.prize)}` : ''}` : 'You are out', 'tourney-strip-you'));
    if (t.kind === 'mtt') parts.push(el('span', t.final_table ? 'Final table' : `${t.tables_left} table${t.tables_left === 1 ? '' : 's'}${t.hero.alive && t.hero.table ? `, you at ${t.hero.table}` : ''}`, 'tourney-strip-tables'));
    if (t.bubble && !t.finished) parts.push(el('span', t.bubble.text, 'tourney-strip-bubble'));
    return parts;
  }
  function levelLeft(t) {
    const p = t.progress;
    if (!p || t.finished) return '';
    if (p.kind === 'hands') return ` in ${p.left} hand${p.left === 1 ? '' : 's'}`;
    return p.left_text ? ` in ${p.left_text}` : (p.left !== undefined ? ` in ${Math.max(0, Math.ceil(p.left))} min` : '');
  }
  function showStrip(t) {
    const strip = document.getElementById('tourney-strip');
    if (!strip) return;
    T.view = t;
    strip.hidden = false;
    strip.replaceChildren(...stripOf(t));
    const more = el('button', T.detail ? 'Hide details' : 'Details', 'secondary small');
    more.id = 'tourney-details-btn';
    more.type = 'button';
    more.setAttribute('aria-expanded', String(T.detail));
    more.setAttribute('aria-controls', 'tourney-detail');
    more.onclick = () => { T.detail = !T.detail; showStrip(T.view); };
    const out = el('button', 'Leave', 'secondary small');
    out.id = 'tourney-leave';
    out.type = 'button';
    out.title = 'Go back to the ordinary table. The tournament is saved and can be resumed.';
    out.onclick = () => { if (window.RingPlay) RingPlay.invalidate(); else leave(true); };
    strip.append(more, out);
    renderDetail(t);
  }
  function renderDetail(t) {
    const box = document.getElementById('tourney-detail');
    if (!box) return;
    box.hidden = !T.detail;
    if (!T.detail) return;
    const prizes = el('table', undefined, 'tourney-prizes');
    const head = el('tr');
    ['Place', 'Share', 'Prize'].forEach(h => head.append(el('th', h)));
    prizes.append(head);
    t.ladder.forEach(row => {
      const tr = el('tr');
      if (t.hero.place === row.place) tr.className = 'you';
      [ordinal(row.place), `${row.pct}%`, fmt(row.prize)].forEach(v => tr.append(el('td', v)));
      prizes.append(tr);
    });
    const parts = [el('h3', `${t.structure}: ${t.game_name}`), el('p', `Prize pool ${fmt(t.pool)} play chips. ${t.paid} place${t.paid === 1 ? '' : 's'} paid. ${t.bubble ? t.bubble.text + '.' : ''}`, 'fine'), prizes];
    if (t.hero.alive && t.hero.icm !== null && t.hero.icm !== undefined) {
      parts.push(el('p', `Your equity by ICM: ${fmt(t.hero.icm)} play chips of the pool.`, 'tourney-icm'), el('p', t.icm_note || '', 'fine'));
    }
    if (t.field_mix && t.field_mix.rows.length) {
      const fm = t.field_mix;
      const list = el('ul', undefined, 'tourney-mix-left');
      list.id = 'tourney-mix-left';
      fm.rows.forEach(r => list.append(el('li', `${styleLabel(r.style)}: ${r.left} left of ${r.started}`)));
      parts.push(el('h4', `Opponents left, by style${fm.name ? ` (${fm.name})` : ''}`), list);
      if (fm.tuned) parts.push(el('p', `${fm.tuned} bot${fm.tuned === 1 ? ' was' : 's were'} tuned from the seat panel; they are shown under the style they have now.`, 'fine'));
    }
    if (t.hero_table) {
      const list = el('ul', undefined, 'tourney-seats');
      t.hero_table.players.forEach(p => { const li = el('li', `${p.name}: ${fmt(p.stack)} (${p.bb} bb)`); if (p.hero) li.className = 'you'; list.append(li); });
      parts.push(el('h4', `Your table (${t.hero_table.no})`), list);
    }
    const ev = el('ul', undefined, 'tourney-events');
    (t.events || []).slice(-8).forEach(e => ev.append(el('li', `Hand ${e.step}: ${e.text}`)));
    parts.push(el('h4', 'What happened'), ev.children.length ? ev : el('p', 'Nothing yet.', 'fine'));
    if (t.spot && window.IcmTools) {
      const link = el('button', 'Check this spot', 'primary small');
      link.id = 'tourney-check-spot';
      link.type = 'button';
      link.title = 'Open the ICM shove-or-fold solver with the stacks, blinds and prizes of this tournament';
      link.onclick = () => IcmTools.openSpot(t.spot);
      parts.push(link);
    } else if (t.spot_note) {
      parts.push(el('p', t.spot_note, 'fine'));
    }
    parts.push(el('p', t.practice ? 'Practice: cards up. This event is not counted in your tournament history.' : 'Play chips only: no money is involved. The other players are the built-in rule bots.', 'fine'));
    box.replaceChildren(...parts);
  }
  // What happened on the hand that just ended (or at the new level): one banner, never more than a few lines.
  function noteLines(t, hero) {
    const lines = [];
    const level = t.level > T.lastLevel && T.lastLevel > 0;
    if (level) lines.push(`Level ${t.level}: blinds ${fmt(t.blinds.sb)}/${fmt(t.blinds.bb)}${t.blinds.ante ? `, ante ${fmt(t.blinds.ante)}` : ''}`);
    const evs = t.new_events || [];
    const busts = evs.filter(e => e.kind === 'bust' && !e.text.startsWith(hero + ' '));
    if (busts.length) lines.push(busts.length === 1 ? busts[0].text : `${busts.length} players were knocked out`);
    for (const e of evs) {
      if (e.kind === 'break' || e.kind === 'final' || e.kind === 'finish') lines.push(e.text);
      else if (e.kind === 'move' && e.text.startsWith(hero + ' ')) lines.push(e.text);
    }
    if (t.final_table && !evs.some(e => e.kind === 'final') && T.lastFinal === false) lines.push('The final table');
    return lines.slice(0, 5);
  }
  function banner(lines, key) {
    const box = document.getElementById('tourney-banner');
    if (!box) return;
    if (!lines.length || T.dismissed === key) { box.hidden = true; return; }
    const close = el('button', 'Got it', 'secondary small');
    close.id = 'tourney-banner-x';
    close.type = 'button';
    close.onclick = () => { T.dismissed = key; box.hidden = true; };
    box.hidden = false;
    box.replaceChildren(el('small', 'The tournament', 'tourney-banner-lead'), ...lines.map(l => el('span', l, 'tourney-banner-line')), close);
  }
  // Called by ringplay.js with every view of a tournament hand.
  function show(view) {
    const t = view && view.tourney;
    if (!t) return;
    T.running = true;
    T.token = view.token;
    document.body.classList.add('tourney-on');
    const lines = noteLines(t, view.hero || 'You');
    showStrip(t);
    $('variant-summary').textContent = `${t.game_name}, ${t.structure}: ${t.kind === 'sng' ? 'sit-and-go' : 'multi-table'}, ${fmt(t.started)} players.`;
    banner(lines, `${view.token}:${t.step}:${view.terminal ? 'end' : 'start'}`);
    T.lastLevel = t.level;
    T.lastFinal = t.final_table;
  }
  function dismiss() {
    const box = document.getElementById('tourney-banner');
    if (box && !box.hidden) { T.dismissed = 'any'; box.hidden = true; }
    T.dismissed = '';
  }

  // ---------- after the hand: next hand, or you are out, or it is over ----------
  function after(view) {
    const t = view.tourney;
    if (!t) return;
    if (t.finished || t.hero_out) outPanel(t);
  }
  function outPanel(t) {
    const done = t.finished;
    const box = el('div', undefined, 'tourney-out');
    box.id = 'tourney-out';
    const place = t.hero.place;
    const head = done
      ? `The tournament is over. You finished ${place ? ordinal(place) : ''}${t.hero.prize ? ` and won ${fmt(t.hero.prize)} play chips` : ' and won no prize'}.`
      : `You are out in ${place ? ordinal(place) : 'a tied place'}${t.hero.prize ? ` and won ${fmt(t.hero.prize)} play chips` : ' with no prize'}. ${fmt(t.players_left)} players are left.`;
    const text = el('p', head, 'tourney-out-text');
    text.setAttribute('role', 'status');
    const row = el('div', undefined, 'tourney-out-row');
    if (!done) {
      const watch = el('button', 'Watch to the end (fast)', 'primary big');
      watch.id = 'tourney-watch';
      watch.type = 'button';
      watch.onclick = () => runOut(true);
      const finish = el('button', 'Finish now', 'secondary big');
      finish.id = 'tourney-finish';
      finish.type = 'button';
      finish.title = 'Play the rest of the event with the bots, with no pauses';
      finish.onclick = () => runOut(false);
      row.append(watch, finish);
    }
    if (window.TourneyResults) {
      const res = el('button', 'Results', done ? 'primary big' : 'secondary big');
      res.id = 'tourney-results';
      res.type = 'button';
      res.onclick = () => TourneyResults.open(t.id);
      row.append(res);
    }
    if (window.ReviewUI && ReviewUI.last()) {
      const rev = el('button', 'Review this session', 'secondary big');
      rev.id = 'tourney-review';
      rev.type = 'button';
      rev.onclick = () => ReviewUI.go(ReviewUI.last());
      row.append(rev);
    }
    const again = el('button', 'New tournament', 'secondary big');
    again.id = 'tourney-new';
    again.type = 'button';
    again.onclick = () => { leave(false); renderLobby(); listUnfinished(); startButton(); syncSummary(); refresh(); status('Set up the next tournament in Table settings.'); };
    row.append(again);
    box.append(text, row);
    $('actions').replaceChildren(box);
    $('actions').querySelector('button').focus({ preventScroll: true });
  }
  async function runOut(watch) {
    if (T.busy || !T.token) return;
    T.busy = true;
    const token = T.token;
    const buttons = document.querySelectorAll('#tourney-out button');
    buttons.forEach(b => { b.disabled = true; });
    const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    try {
      let out;
      do {
        status(watch ? 'Watching the other tables…' : 'Finishing the tournament…');
        out = await api('tourney/advance', { token, steps: watch ? 1 : 40 });
        T.token = token;
        const t = out.tourney;
        const lines = (out.advance.events || []).filter(e => ['break', 'final', 'finish', 'level'].includes(e.kind)).map(e => e.text);
        showStrip(t);
        if (watch) {
          banner(lines.slice(-4), `${token}:${t.step}:watch`);
          T.lastLevel = t.level;
          if (!reduce) await new Promise(r => setTimeout(r, 350));
        } else T.lastLevel = t.level;
      } while (!out.tourney.finished);
      outPanel(out.tourney);
      if (watch) banner([], 'x');
    } catch (e) {
      status(e.message, true);
      buttons.forEach(b => { b.disabled = false; });
    } finally {
      T.busy = false;
    }
  }

  window.Tourney = { on: () => T.on, running: () => T.running, set, decorate, deal, show, after, dismiss, leave, state: T, renderLobby, load, begin,
    syncSummary, refresh, listUnfinished, resume };
  function init() {
    if (!cat()) { setTimeout(init, 150); return; }
    load();
    if (T.on) { renderVariantsSafe(); renderLobby(); refresh(); listUnfinished(); loadMine(); loadCalib(); startButton(); }
  }
  function renderVariantsSafe() { if (window.renderVariants) renderVariants(); }
  window.addEventListener('load', init);
})();
