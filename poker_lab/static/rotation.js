'use strict';
/* Mixed games on the Play tab (the server side is rotation.py and the RotationTable in ringplay.py). This file owns the "Mixed games"
   choice beside the game selector, the mix settings, the strip above the table (the game, the hand of its block, what is next), the banner
   shown when the game changes, and the "Mixed games" section of the Rules page. The page decides nothing: the server derives every stake,
   checks every table size and says what comes next; what is shown here is what it sent. Text is set with textContent only.
   The builder (the "Custom" mix): saved mixes of this account (/api/mixes/*), a length for each game, and the games of the Design tab. */
(function () {
  const PREF = 'play.rotation';
  // slots: [{ game, name, hands, orbits }] in order (hands and orbits are null for "the mix's own number"); saved: the id of the saved mix being used
  // (dirty: changed since it was opened or saved); mixes: the saved ones; mine: the designed games; confirm: a question waiting for Yes or No.
  const M = { on: false, preset: 'horse', rule: 'hands', n: 8, scope: 'hand', fraction: '1/2', base: 4, stack: 100, slots: [], preview: null, error: '', ticket: 0, dismissed: '', timer: null, view: null,
    saved: '', dirty: false, mixes: [], mine: [], msg: '', msgBad: false, confirm: null, renaming: false, note: '', saveName: '', edits: 0, addKey: '', renameName: '' };
  const cat = () => (typeof catalog !== 'undefined' && catalog && catalog.ring && catalog.ring.rotation) || null;
  const preset = key => ((cat() || { presets: [] }).presets.find(p => p.key === (key || M.preset))) || null;
  const gameName = key => ((cat() || { games: [] }).games.find(g => g.key === key) || { name: key }).name;
  const slotName = s => (s.game.startsWith('concept:') ? (s.name || (M.mine.find(g => g.key === s.game) || {}).name || s.game.slice(8)) : gameName(s.game));
  const validKey = (c, k) => typeof k === 'string' && (c.games.some(g => g.key === k) || (k.startsWith(c.concept_prefix) && k.length > c.concept_prefix.length));
  const cleanLen = (v, range) => (Number.isInteger(v) && v >= range[0] && v <= range[1] ? v : null);
  const size = () => (window.RingPlay ? RingPlay.state.size : 6);

  // ---------- remembered settings ----------
  function load() {
    const c = cat();
    if (!c) return;
    const saved = window.prefs.get(PREF, null) || {};
    M.on = saved.on === true;
    M.preset = c.presets.some(p => p.key === saved.preset) ? saved.preset : 'horse';
    M.rule = c.rules.some(r => r.key === saved.rule) ? saved.rule : (preset(M.preset) || {}).rule || 'hands';
    M.n = Number.isInteger(saved.n) && saved.n >= c.hands_range[0] && saved.n <= c.hands_range[1] ? saved.n : c.default_hands;
    M.scope = saved.scope === 'orbit' ? 'orbit' : 'hand';
    M.fraction = c.big_fractions.includes(saved.fraction) ? saved.fraction : c.default_big_fraction;
    M.base = Number.isInteger(saved.base) && saved.base >= c.base_range[0] && saved.base <= c.base_range[1] && saved.base % 4 === 0 ? saved.base : c.default_base;
    M.stack = Number.isInteger(saved.stack) && saved.stack >= c.stack_range[0] && saved.stack <= c.stack_range[1] ? saved.stack : c.default_stack;
    // an earlier version kept only the game keys (saved.games); those read as slots with no length of their own
    const raw = Array.isArray(saved.slots) ? saved.slots : Array.isArray(saved.games) ? saved.games.map(g => ({ game: g })) : [];
    M.slots = raw.filter(x => x && validKey(c, x.game)).slice(0, c.max_games).map(x => ({ game: x.game, name: typeof x.name === 'string' ? x.name : '',
      hands: cleanLen(x.hands, c.hands_range), orbits: cleanLen(x.orbits, c.orbits_range) }));
    if (!M.slots.length) M.slots = ['lhe', 'lo8', 'stud'].map(g => ({ game: g, name: '', hands: null, orbits: null }));
    M.saved = typeof saved.saved === 'string' ? saved.saved : '';
    M.dirty = saved.dirty === true;
  }
  function save() {
    window.prefs.set(PREF, { on: M.on, preset: M.preset, rule: M.rule, n: M.n, scope: M.scope, fraction: M.fraction, base: M.base, stack: M.stack,
      slots: M.slots.map(s => ({ game: s.game, name: s.name, hands: s.hands, orbits: s.orbits })), saved: M.saved, dirty: M.dirty });
  }

  // ---------- what the server is asked ----------
  // The slots as the server reads them. For a table only the length that applies to the change rule is sent; a saved mix keeps both.
  function slotsOut(all) {
    return M.slots.map(s => {
      const o = { game: s.game };
      if (s.hands !== null && (all || M.rule === 'hands')) o.hands = s.hands;
      if (s.orbits !== null && (all || M.rule === 'orbit')) o.orbits = s.orbits;
      if (all && s.game.startsWith('concept:') && s.name) o.name = s.name;
      return o;
    });
  }
  const definition = () => ({ rule: M.rule, n: M.n, scope: M.scope, big_fraction: M.fraction, games: slotsOut(true) });
  function block() {
    if (M.saved && !M.dirty) return { preset: 'custom', saved: M.saved };       // the server plays the stored mix, under its name
    const out = { preset: M.preset, rule: M.rule, big_fraction: M.fraction };
    if (M.rule === 'hands') out.n = M.n;
    if (M.rule === 'dealer') out.scope = M.scope;
    if (M.preset === 'custom') out.games = slotsOut(false);
    return out;
  }
  const bodyFields = () => ({ rotation: block(), base: M.base, stack_units: M.stack });
  function refresh() {
    clearTimeout(M.timer);
    const ticket = ++M.ticket;
    M.timer = setTimeout(async () => {
      try {
        const out = await api('ring/rotation', { rotation: block(), players: Math.max(2, size()), base: M.base });
        if (ticket !== M.ticket) return;
        M.preview = out;
        M.error = '';
      } catch (e) {
        if (ticket !== M.ticket) return;
        M.preview = null;
        M.error = e.message;
      }
      renderPanel();
      if (window.RingPlay) { RingPlay.sync(); }
      syncStakes();
    }, 120);
  }

  // ---------- the choice beside the game selector ----------
  function decorate() {
    const picker = document.getElementById('variant-picker');
    if (!picker || !cat()) return;
    picker.querySelectorAll('[data-mix-group]').forEach(n => n.remove());
    const box = el('div', undefined, 'pickgroup');
    box.dataset.mixGroup = '1';
    box.setAttribute('role', 'group');
    box.setAttribute('aria-label', 'Mixed games');
    const b = el('button', 'Mixed games', 'pill');
    b.type = 'button';
    b.id = 'mix-pill';
    b.title = 'Play a rotation of games at a full table: HORSE, 8-game, HOSE, Omaha mix, Draw mix, your own list, or dealer\'s choice';
    b.setAttribute('aria-pressed', String(M.on));
    b.onclick = () => set(!M.on);
    box.append(el('span', 'Mixed', 'pickgroup-label'), b);
    picker.append(box);
    if (M.on) picker.querySelectorAll('button[data-game]').forEach(g => g.setAttribute('aria-pressed', 'false'));
  }
  function set(on) {
    if (on === M.on) return;
    if (on && window.Tourney && Tourney.on()) Tourney.set(false);          // a mix and a tournament lobby do not share the table
    M.on = on;
    save();
    Object.assign(score, { hands: 0, won: 0, net: 0, bb: 0 });       // a different game is a different session
    if (window.PlayedUI) PlayedUI.forget();
    newTable();
    resetSolverSession();
    hideStrip();
    renderVariants();
    renderScore();
    if (hand && !hand.terminal) status(`${on ? 'The mix' : variantInfo().name} starts with the next deal. Finish this hand first.`);
    else showDealButton('Deal a hand');
    if (on) refresh();
  }

  // ---------- table sizes ----------
  const sizes = () => (M.preview ? M.preview.sizes : ((preset() || {}).sizes || [])).filter(n => n >= 3);
  const allows = n => (M.preview ? M.preview.sizes : ((preset() || {}).sizes || [2])).includes(n);
  const why = n => (allows(n) ? '' : (M.preview && M.preview.cannot && M.preview.cannot[String(n)]) || `This mix does not seat ${n} players.`);
  const problem = () => {
    if (!M.on) return '';
    if (M.error) return M.error;
    if (M.preview && M.preview.size_problem) return M.preview.size_problem;
    return '';
  };

  // ---------- the settings ----------
  const stakeText = g => {
    const s = g.stakes;
    if (g.family === 'stud' || g.key === 'razz' || g.key === 'stud' || g.key === 'stud8') return `ante ${s.ante}, bring-in ${s.small}, bets ${s.big} and ${s.big * 2}`;
    if (g.structure === 'fixed-limit') return `blinds ${s.small}/${s.big}, bets ${s.big} and ${s.big * 2}`;
    return `blinds ${s.small}/${s.big}`;
  };
  function field(label, control, id) {
    const l = el('label');
    if (id) l.id = id;
    l.append(document.createTextNode(label), control);
    return l;
  }
  function numberInput(id, value, min, max, step, onchange) {
    const i = el('input');
    i.id = id; i.type = 'number'; i.value = String(value); i.min = String(min); i.max = String(max); i.step = String(step || 1);
    i.setAttribute('inputmode', 'numeric');
    i.addEventListener('input', () => {
      const v = i.value.trim() === '' ? NaN : Number(i.value);
      onchange(v);
    });
    return i;
  }
  function selectOf(id, items, value, onchange) {
    const s = el('select');
    s.id = id;
    s.replaceChildren(...items.map(([v, label]) => new Option(label, v)));
    s.value = String(value);
    s.onchange = () => onchange(s.value);
    return s;
  }
  // ---------- the Mix list: the built-in mixes, "My mixes", then the unsaved custom one ----------
  function mixSelect(c, changed) {
    const s = el('select');
    s.id = 'mix-preset';
    const builtIn = c.presets.filter(x => x.key !== 'custom').map(x => new Option(x.name, x.key));
    const group = el('optgroup');
    group.label = 'My mixes';
    group.append(...M.mixes.map(m => new Option(m.name + (m.ok ? '' : ' (unusable)'), 'saved:' + m.id)));
    const parts = [...builtIn];
    if (M.mixes.length) parts.push(group);
    parts.push(new Option('Custom (unsaved)', 'custom'));
    s.replaceChildren(...parts);
    s.value = M.saved && M.mixes.some(m => m.id === M.saved) ? 'saved:' + M.saved : M.preset;
    s.onchange = () => {
      const v = s.value;
      if (v.startsWith('saved:')) { openMix(v.slice(6)); return; }
      M.saved = ''; M.dirty = false; M.renaming = false; M.confirm = null; M.msg = '';
      M.preset = v;
      M.rule = preset(v).rule;
      changed();
    };
    return s;
  }
  function renderPanel() {
    const box = document.getElementById('mix-fields');
    if (!box) return;
    box.hidden = !M.on || !cat();
    document.getElementById('stakes').hidden = M.on;
    document.getElementById('stack-chips').hidden = M.on;
    if (box.hidden) return;
    const c = cat(), p = preset();
    const changed = () => { save(); if (window.RingPlay) RingPlay.invalidate(); newTable(); renderPanel(); refresh(); };
    const rows = [];
    rows.push(field('Mix', mixSelect(c, changed)));
    rows.push(field('Change the game', selectOf('mix-rule', c.rules.map(r => [r.key, r.label]), M.rule, v => { M.rule = v; touch(); changed(); })));
    if (M.rule === 'hands') {
      rows.push(field(`Hands per game (${c.hands_range[0]} to ${c.hands_range[1]})`, numberInput('mix-n', M.n, c.hands_range[0], c.hands_range[1], 1, v => {
        if (Number.isInteger(v) && v >= c.hands_range[0] && v <= c.hands_range[1]) { M.n = v; touch(true); save(); if (window.RingPlay) RingPlay.invalidate(); refresh(); }
      }), 'mix-n-label'));
    }
    if (M.rule === 'dealer') rows.push(field('The button names the game', selectOf('mix-scope', [['hand', 'For every hand'], ['orbit', 'For one orbit of the button']], M.scope, v => { M.scope = v; touch(); changed(); })));
    const hasBig = M.preview && M.preview.limit && M.preview.games.some(g => g.structure !== 'fixed-limit');
    if (hasBig) rows.push(field('No-limit and pot-limit games play at', selectOf('mix-fraction', c.big_fractions.map(f => [f, f === '1' ? 'the full stake' : `${f} of the stake`]), M.fraction, v => { M.fraction = v; touch(); changed(); })));
    rows.push(field(`Base stake (a multiple of 4, ${c.base_range[0]} to ${c.base_range[1]})`, numberInput('mix-base', M.base, c.base_range[0], c.base_range[1], 4, v => {
      if (Number.isInteger(v) && v >= c.base_range[0] && v <= c.base_range[1] && v % 4 === 0) { M.base = v; save(); if (window.RingPlay) RingPlay.invalidate(); refresh(); }
      else { M.error = `The base stake must be a whole number from ${c.base_range[0]} to ${c.base_range[1]}, a multiple of 4.`; renderPanel(); syncStakes(); }
    })));
    rows.push(field(`Starting stack, in base stakes (${c.stack_range[0]} to ${c.stack_range[1]})`, numberInput('mix-stack', M.stack, c.stack_range[0], c.stack_range[1], 1, v => {
      if (Number.isInteger(v) && v >= c.stack_range[0] && v <= c.stack_range[1]) { M.stack = v; save(); if (window.RingPlay) RingPlay.invalidate(); syncStakes(); }
    })));
    const fields = el('div', undefined, 'fields');
    fields.append(...rows);
    const parts = [fields];
    if (M.preset === 'custom') parts.push(gamesEditor(c, changed), keepArea(c, changed));
    const about = el('p', `${M.preset === 'custom' ? (M.saved ? savedAbout() : p ? p.about : '') : p ? p.about : ''}`, 'fine');
    about.id = 'mix-about';
    const sizes2 = el('p', (M.preview && M.preview.sizes.length ? `Table sizes: ${M.preview.sizes[0]} to ${M.preview.sizes[M.preview.sizes.length - 1]} players. ` : '') + ((p && p.sizes_note) || ''), 'fine');
    sizes2.id = 'mix-sizes';
    const list = el('ol', undefined, 'mix-games');
    list.id = 'mix-list';
    if (M.preview) list.append(...M.preview.games.map(g => el('li', `${g.name}: ${stakeText(g)}${lengthText(g)}`)));
    const err = el('p', M.error || '', 'fine' + (M.error ? ' error' : ''));
    err.id = 'mix-error';
    err.setAttribute('role', 'status');
    const wtb = el('p', 'Winner Takes the Button is not part of a mix here: it is a rule of the Design tab.', 'fine');
    const honest = el('p', 'The bots are the built-in rule bots, not AI or solvers. In a mix they play every game by the same style rules, with no special skill in any one of them. Results are kept per game, each in that game\'s own unit.', 'fine');
    parts.push(about, sizes2, err, el('p', 'Stakes of each game from the base stake', 'mix-list-title fine'), list, wtb, honest);
    box.replaceChildren(...parts);
  }
  const savedAbout = () => {
    const m = M.mixes.find(x => x.id === M.saved);
    return m ? `${m.name}: ${m.summary}.${M.dirty ? ' Changed since it was saved: save it again to keep the changes.' : ''}` : 'A saved mix.';
  };
  function lengthText(g) {
    if (M.rule === 'hands' && g.hands) return `; ${g.hands} hand${g.hands === 1 ? '' : 's'}`;
    if (M.rule === 'orbit' && g.orbits) return `; ${g.orbits} orbit${g.orbits === 1 ? '' : 's'}`;
    return '';
  }
  // Anything that changes the list or its rules makes a saved mix "changed"; the table then plays the changed list as an unsaved custom mix.
  function touch(quiet) {
    M.edits++;                      // counts every change to the list or its rules: a slow reply that would replace the list checks it
    if (M.saved && !M.dirty) {
      M.dirty = true;
      const about = document.getElementById('mix-about');
      if (about && quiet) about.textContent = savedAbout();
    }
  }
  function gamesEditor(c, changed) {
    const wrap = el('div', undefined, 'mix-editor');
    wrap.id = 'mix-editor';
    const list = el('ol', undefined, 'mix-order');
    const dealer = M.rule === 'dealer';
    M.slots.forEach((slot, i) => {
      const li = el('li');
      li.append(el('span', slotName(slot)));
      if (!dealer) li.append(lengthField(c, slot, i));
      const mk = (label, aria, fn, off) => {
        const b = el('button', label, 'secondary small');
        b.type = 'button';
        b.setAttribute('aria-label', `${aria} ${slotName(slot)}`);
        b.disabled = off;
        b.onclick = fn;
        return b;
      };
      li.append(mk('Up', 'Move up', () => { [M.slots[i - 1], M.slots[i]] = [M.slots[i], M.slots[i - 1]]; touch(); changed(); }, i === 0),
        mk('Down', 'Move down', () => { [M.slots[i + 1], M.slots[i]] = [M.slots[i], M.slots[i + 1]]; touch(); changed(); }, i === M.slots.length - 1),
        mk('Remove', 'Remove', () => { M.slots.splice(i, 1); touch(); changed(); }, M.slots.length <= 1));
      list.append(li);
    });
    const add = el('select');
    add.id = 'mix-add';
    const builtIn = el('optgroup');
    builtIn.label = 'Built-in games';
    builtIn.append(...c.games.map(g => new Option(g.name, g.key)));
    const parts = [builtIn];
    if (M.mine.length) {
      const mine = el('optgroup');
      mine.label = 'My games';
      mine.append(...M.mine.map(g => { const o = new Option(g.ok ? g.name : `${g.name} (cannot be used)`, g.key); o.disabled = !g.ok; return o; }));
      parts.push(mine);
    }
    add.replaceChildren(...parts);
    if (M.addKey && [...add.options].some(o => o.value === M.addKey && !o.disabled)) add.value = M.addKey;       // a redraw keeps the game chosen to add
    add.onchange = () => { M.addKey = add.value; };
    const go = el('button', 'Add the game to the end', 'secondary small');
    go.id = 'mix-add-go';
    go.type = 'button';
    go.disabled = M.slots.length >= c.max_games;
    go.onclick = () => addGame(add.value, changed);
    const lenNote = dealer ? 'In dealer\'s choice the button player names each game, so a game has no length of its own.'
      : M.rule === 'hands' ? `A game's own number of hands (${c.hands_range[0]} to ${c.hands_range[1]}) replaces "Hands per game" for that game; leave it empty to use the mix's number.`
      : `A game's own number of orbits of the button (${c.orbits_range[0]} to ${c.orbits_range[1]}); leave it empty for one orbit.`;
    const note = el('p', `The games are played in this order, then it starts again (up to ${c.max_games}, each game once). ${lenNote}`, 'fine');
    const why = M.mine.filter(g => !g.ok);
    wrap.append(el('p', 'Your list, in order', 'mix-list-title fine'), list, el('div', undefined, 'mix-add-row'), note);
    wrap.querySelector('.mix-add-row').append(add, go);
    if (why.length) wrap.append(...why.map(g => el('p', `${g.name}: ${g.reason}`, 'fine mix-why')));
    const msg = el('p', M.msg || '', 'fine' + (M.msgBad ? ' error' : ''));
    msg.id = 'mix-msg';
    msg.setAttribute('role', 'status');
    wrap.append(msg);
    return wrap;
  }
  function lengthField(c, slot, i) {
    const kind = M.rule === 'orbit' ? 'orbits' : 'hands';
    const range = kind === 'orbits' ? c.orbits_range : c.hands_range;
    const wrap = el('label', undefined, 'mix-len');
    const input = el('input');
    input.id = `mix-slot-${kind}-${i}`;
    input.type = 'number';
    input.min = String(range[0]); input.max = String(range[1]); input.step = '1';
    input.setAttribute('inputmode', 'numeric');
    input.placeholder = kind === 'hands' ? String(M.n) : '1';
    input.value = slot[kind] === null ? '' : String(slot[kind]);
    input.setAttribute('aria-label', `${kind === 'hands' ? 'Hands' : 'Orbits'} of ${slotName(slot)}`);
    input.addEventListener('input', () => {
      const text = input.value.trim(), v = text === '' ? null : Number(text);
      if (v !== null && !(Number.isInteger(v) && v >= range[0] && v <= range[1])) { input.setAttribute('aria-invalid', 'true'); return; }
      input.removeAttribute('aria-invalid');
      slot[kind] = v;
      touch(true);
      save();
      if (window.RingPlay) RingPlay.invalidate();
      refresh();
    });
    wrap.append(input, document.createTextNode(kind === 'hands' ? ' hands' : ' orbits'));
    return wrap;
  }
  async function addGame(key, changed) {
    const c = cat();
    if (M.slots.some(s => s.game === key)) { M.msg = 'Each game can be in the mix once.'; M.msgBad = true; renderPanel(); return; }
    let name = '';
    if (key.startsWith(c.concept_prefix)) {                 // a designed game: the server tries it (the engine, the stakes, the bots) before it is added
      let out;
      try { out = await api('mixes/check', { id: key.slice(c.concept_prefix.length) }); } catch (e) { M.msg = e.message; M.msgBad = true; renderPanel(); return; }
      if (!out.ok) { M.msg = out.reason; M.msgBad = true; renderPanel(); return; }
      name = out.name;
    }
    M.msg = '';
    M.slots.push({ game: key, name, hands: null, orbits: null });
    touch();
    changed();
  }

  // ---------- saved mixes ----------
  async function loadMixes() {
    try {
      const out = await api('mixes/list', {});
      M.mixes = out.mixes;
      M.note = out.note;
      if (M.saved && !M.mixes.some(m => m.id === M.saved)) { M.saved = ''; M.dirty = false; }
    } catch (e) { M.mixes = []; }
    try { M.mine = (await api('mixes/games', {})).games; } catch (e) { M.mine = []; }
  }
  async function openMix(id) {
    let m;
    const edits = M.edits;
    try { m = await api('mixes/open', { id }); } catch (e) { M.msg = e.message; M.msgBad = true; renderPanel(); return; }
    if (edits !== M.edits) { M.msg = 'The list was changed while that mix was loading, so it was not replaced. Open it again to discard your changes.'; M.msgBad = true; renderPanel(); return; }       // an unsaved edit is never overwritten by a late reply
    const d = m.definition;
    M.preset = 'custom';
    M.saved = m.id;
    M.saveName = '';
    M.dirty = false;
    M.renaming = false;
    M.confirm = null;
    M.msg = m.problem || '';
    M.msgBad = Boolean(m.problem);
    if (d) {
      M.rule = d.rule; M.n = d.n; M.scope = d.scope; M.fraction = d.big_fraction;
      M.slots = d.games.map(g => ({ game: g.game, name: g.name || '', hands: g.hands === undefined ? null : g.hands, orbits: g.orbits === undefined ? null : g.orbits }));
    }
    save();
    if (window.RingPlay) RingPlay.invalidate();
    newTable();
    renderPanel();
    refresh();
  }
  async function saveMix(name, replace) {
    try {
      const out = await api('mixes/save', { name, definition: definition(), replace: replace === true });
      if (!out.saved && out.exists) { M.confirm = { kind: 'replace', name: out.name, text: out.message }; renderPanel(); return; }
      M.confirm = null;
      M.saved = out.id; M.dirty = false; M.preset = 'custom'; M.saveName = '';
      M.msg = out.replaced ? `Replaced "${out.name}".` : `Saved "${out.name}".`; M.msgBad = false;
      await loadMixes();
      save();
      if (window.RingPlay) RingPlay.invalidate();
      renderPanel();
      refresh();
    } catch (e) { M.msg = e.message; M.msgBad = true; renderPanel(); }
  }
  async function renameMix(name) {
    try {
      const out = await api('mixes/rename', { id: M.saved, name });
      M.renaming = false; M.renameName = ''; M.msg = `Renamed "${out.was}" to "${out.name}". ${out.note}`; M.msgBad = false;
      await loadMixes();
    } catch (e) { M.msg = e.message; M.msgBad = true; }
    renderPanel();
  }
  async function duplicateMix() {
    if (M.dirty) { M.msg = 'Save the changes first: a copy is made from the saved mix, and would replace the list on screen.'; M.msgBad = true; renderPanel(); return; }
    try {
      const out = await api('mixes/duplicate', { id: M.saved });
      await loadMixes();
      await openMix(out.id);
      M.msg = `Copied as "${out.name}".`; M.msgBad = false;
    } catch (e) { M.msg = e.message; M.msgBad = true; }
    renderPanel();
  }
  async function deleteMix() {
    try {
      const out = await api('mixes/delete', { id: M.saved, confirm: true });
      M.saved = ''; M.saveName = ''; M.dirty = false; M.confirm = null; M.renaming = false; M.msg = `Deleted "${out.name}". The list is still here as an unsaved custom mix.`; M.msgBad = false;
      await loadMixes();
      save();
      if (window.RingPlay) RingPlay.invalidate();
    } catch (e) { M.msg = e.message; M.msgBad = true; }
    renderPanel();
    refresh();
  }
  async function exportMix() {
    try {
      const out = await api('mixes/export', { id: M.saved });
      const url = URL.createObjectURL(new Blob([out.text], { type: 'application/json' }));
      const a = el('a');
      a.href = url; a.download = out.filename;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      M.msg = `Exported "${out.name}" as ${out.filename}.`; M.msgBad = false;
    } catch (e) { M.msg = e.message; M.msgBad = true; }
    renderPanel();
  }
  async function importMix(file, replace, name) {
    let data = file;
    try {
      if (file instanceof File) {
        if (file.size > 20000) throw new Error('That file is too large to be a mix.');
        try { data = JSON.parse(await file.text()); } catch (e) { throw new Error('That file is not JSON, so it is not a mix.'); }
      }
      const out = await api('mixes/import', { file: data, replace: replace === true, ...(name ? { name } : {}) });
      if (!out.saved && out.exists) { M.confirm = { kind: 'import', name: out.name, text: out.message, file: data }; renderPanel(); return; }
      M.confirm = null;
      await loadMixes();
      await openMix(out.id);
      M.msg = `Imported "${out.name}".${out.ok === false ? ' ' + out.problem : ''}`; M.msgBad = out.ok === false;
    } catch (e) { M.msg = e.message; M.msgBad = true; }
    renderPanel();
  }
  // The row under the list: a name and Save, and for a saved mix its Rename, Duplicate, Export and Delete; Import is always there.
  function keepArea(c, changed) {
    const box = el('div', undefined, 'mix-keep');
    box.id = 'mix-keep';
    const current = M.mixes.find(m => m.id === M.saved);
    const name = el('input');
    name.id = 'mix-save-name'; name.type = 'text'; name.maxLength = 40;
    name.placeholder = 'Name this mix';
    name.value = M.saveName || (current ? current.name : '');
    name.setAttribute('aria-label', 'Name of the mix to save');
    name.addEventListener('input', () => { M.saveName = name.value; });
    const btn = (id, label, fn, off) => {
      const b = el('button', label, 'secondary small');
      b.id = id; b.type = 'button'; b.disabled = Boolean(off);
      b.onclick = fn;
      return b;
    };
    const row = el('div', undefined, 'mix-keep-row');
    row.append(name, btn('mix-save', current ? 'Save (replace)' : 'Save mix', () => saveMix(name.value.trim(), false)));
    const more = el('div', undefined, 'mix-keep-row');
    if (current) {
      more.append(btn('mix-rename', 'Rename', () => { M.renaming = true; M.confirm = null; renderPanel(); }),
        btn('mix-duplicate', 'Duplicate', duplicateMix),
        btn('mix-export', 'Export', exportMix),
        btn('mix-delete', 'Delete', () => { M.confirm = { kind: 'delete', name: current.name, text: `Delete "${current.name}"? This cannot be undone. Hands already played stay in your history.` }; M.renaming = false; renderPanel(); }));
    }
    const file = el('input');
    file.id = 'mix-import-file'; file.type = 'file'; file.accept = '.json,application/json';
    file.setAttribute('aria-label', 'Import a mix from a file');
    file.onchange = () => { if (file.files[0]) importMix(file.files[0], false); file.value = ''; };
    const imp = el('label', 'Import a mix ', 'mix-import');
    imp.append(file);
    more.append(imp);
    box.append(row, more);
    if (M.renaming && current) {
      const r = el('div', undefined, 'mix-keep-row');
      const input = el('input');
      input.id = 'mix-rename-name'; input.type = 'text'; input.maxLength = 40; input.value = M.renameName || current.name;
      input.addEventListener('input', () => { M.renameName = input.value; });
      input.setAttribute('aria-label', 'New name');
      r.append(input, btn('mix-rename-go', 'Rename it', () => renameMix(input.value.trim())), btn('mix-rename-cancel', 'Cancel', () => { M.renaming = false; M.renameName = ''; renderPanel(); }));
      box.append(r);
    }
    if (M.confirm) {
      const q = el('div', undefined, 'mix-keep-row mix-confirm');
      q.id = 'mix-confirm';
      q.setAttribute('role', 'alert');
      const yes = M.confirm.kind === 'delete' ? () => deleteMix() : M.confirm.kind === 'import' ? () => importMix(M.confirm.file, true) : () => saveMix(M.confirm.name, true);
      q.append(el('span', M.confirm.text), btn('mix-confirm-yes', M.confirm.kind === 'delete' ? 'Yes, delete it' : 'Yes, replace it', yes),
        btn('mix-confirm-no', 'No', () => { M.confirm = null; renderPanel(); }));
      box.append(q);
    }
    box.append(el('p', (M.note || 'A hand keeps the name its mix had when it was dealt.') + ` At most 40 saved mixes (${M.mixes.length} saved).`, 'fine'));
    return box;
  }
  // The summary line and the note the stakes area shows while a mix is on.
  function mixStakes() {
    if (!M.on) return false;
    const c = cat(), p = preset();
    const n = size();
    const rule = M.rule === 'hands' ? `a new game every ${M.n} hand${M.n === 1 ? '' : 's'}` : M.rule === 'orbit' ? 'a new game every orbit of the button'
      : `the player on the button names the game${M.scope === 'orbit' ? ' for one orbit' : ' for every hand'}`;
    const line = `${p ? p.name : 'Mix'}: ${rule}. ${n === 2 ? 'Heads-up' : n + ' players'}, base stake ${M.base}, ${M.stack} base stakes deep.`;
    document.getElementById('variant-summary').textContent = problem() || line;
    document.getElementById('variant-summary').title = line;
    const note = document.getElementById('stakes-note');
    note.textContent = problem() || 'A mixed table shows its own stakes in the Mixed games settings above.';
    note.classList.toggle('error', Boolean(problem()));
    return true;
  }

  // ---------- the strip and the banner ----------
  function hideStrip() {
    M.view = null;
    const strip = document.getElementById('mix-strip'), banner = document.getElementById('mix-banner');
    if (strip) strip.hidden = true;
    if (banner) banner.hidden = true;
  }
  function show(view) {
    const strip = document.getElementById('mix-strip'), banner = document.getElementById('mix-banner');
    const r = view && view.rotation;
    if (!strip || !banner) return;
    if (view && view.choose && r) { stripText(strip, null, r, view); banner.hidden = true; return; }      // dealer's choice and you have the button
    if (!r || !r.current) { strip.hidden = true; banner.hidden = true; return; }
    M.view = view;
    const cur = r.current;
    stripText(strip, cur, r, view);
    if (window.syncPlayRules) window.syncPlayRules();      // the rules pill follows the game being dealt (app.js)
    const key = `${view.token}:${view.table.hand_number}`;
    const showBanner = (cur.changed || view.table.hand_number <= 1) && M.dismissed !== key;
    banner.hidden = !showBanner;
    if (!showBanner) return;
    const head = el('strong', `${cur.name}${cur.structure === 'fixed-limit' ? '' : ` (${cur.structure})`}`, 'mix-banner-title');
    const lines = (cur.reminder || []).map(t => el('span', t, 'mix-banner-line'));
    const link = cur.rules ? el('a', `Rules for ${cur.name}`, 'mix-banner-link') : el('span', 'A game from your Design tab', 'mix-banner-link');
    if (cur.rules) link.href = cur.rules;
    const close = el('button', 'Got it', 'secondary small');
    close.type = 'button';
    close.id = 'mix-banner-x';
    close.onclick = () => { M.dismissed = key; banner.hidden = true; };
    const lead = el('small', view.table.hand_number <= 1 ? 'The first game' : 'The game changes', 'mix-banner-lead');
    banner.replaceChildren(lead, head, ...lines, el('span', undefined, 'mix-banner-row'));
    banner.lastChild.append(link, close);
  }
  function stripText(strip, cur, r, view) {
    strip.hidden = false;
    strip.dataset.game = cur ? cur.game : '';
    const parts = [];
    if (cur) {
      parts.push(el('strong', cur.name, 'mix-strip-game'), el('span', cur.hand_text, 'mix-strip-hand'));
      parts.push(el('span', `${cur.pos} of ${cur.of} in ${r.name}`, 'mix-strip-pos'));
      parts.push(el('span', cur.next_text, 'mix-strip-next'));
    } else {
      parts.push(el('strong', `${r.name}: you have the button`, 'mix-strip-game'), el('span', 'Name the game of this hand below', 'mix-strip-hand'));
    }
    strip.replaceChildren(...parts);
  }
  const unit = view => (view && view.rotation ? view.rotation.base : 1);
  // Your first action of the hand says you have read it: the banner gives the table back.
  function dismiss() {
    const banner = document.getElementById('mix-banner');
    if (!banner || banner.hidden || !M.view) return;
    M.dismissed = `${M.view.token}:${M.view.table.hand_number}`;
    banner.hidden = true;
  }

  // ---------- the Rules page: the Mixed games section ----------
  function renderRules() {
    const box = document.getElementById('gr-mixes');
    const c = cat();
    if (!box) return;
    if (!c) {
      if (!box.dataset.waiting) { box.dataset.waiting = '1'; setTimeout(() => { delete box.dataset.waiting; renderRules(); }, 600); }
      return;
    }
    const items = c.presets.map(p => {
      const card = el('article', undefined, 'mix-card');
      card.dataset.mix = p.key;
      const games = p.key === 'custom' ? 'Your own list of games, in the order you choose.' : p.key === 'dealer' ? 'Every game the table size can deal.' : p.games.map(gameName).join(', ') + '.';
      const rule = p.rule === 'dealer' ? 'The player on the button names the game.' : 'The game changes every 8 hands by default; you can change it every orbit of the button instead.';
      card.append(el('h3', p.name), el('p', p.about, 'fine'), el('p', games, 'fine'), el('p', rule + (p.sizes_note ? ' ' + p.sizes_note : ''), 'fine'));
      const go = el('button', 'Play this rotation', 'primary small');
      go.type = 'button';
      go.dataset.mix = p.key;
      go.onclick = () => playMix(p.key);
      card.append(go);
      return card;
    });
    box.replaceChildren(el('h2', 'Mixed games'), el('p', 'A mix plays several games at one table. Stakes follow one base stake, results are kept for each game in its own unit, and the bots are the built-in rule bots. Winner Takes the Button belongs to the Design tab and is not offered here.', 'fine'), el('div', undefined, 'mix-cards'));
    box.querySelector('.mix-cards').append(...items);
  }
  function playMix(key) {
    M.saved = ''; M.dirty = false;
    M.preset = key;
    M.rule = preset(key).rule;
    M.on = false;
    save();
    location.hash = '#play';
    set(true);
    if (window.RingPlay) { RingPlay.invalidate(); }
    renderPanel();
    refresh();
  }

  window.Rotation = { on: () => M.on, set, decorate, sizes, allows, why, problem, bodyFields, syncStakes: mixStakes, show, unit, dismiss, refresh, renderPanel, renderRules, hide: hideStrip,
    state: M, summary: () => (preset() || { name: 'Mix' }).name };
  function init() {
    if (!cat()) { setTimeout(init, 150); return; }
    load();
    renderRules();
    if (M.on) { renderVariants(); refresh(); }
    loadMixes().then(() => { if (M.on) { renderPanel(); refresh(); } });
  }
  window.addEventListener('load', init);
})();
