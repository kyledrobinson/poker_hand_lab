'use strict';
/* Design tab: describe a game, check it live, run test hands between the built-in bots, play a hand of it
   at the ring table, and submit it to a folder on this computer. All text is set with textContent. */
(function () {
  const ring = new RingTable($('dz-ring'));
  const REDUCE = window.matchMedia('(prefers-reduced-motion: reduce)');
  const SUITS = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const pretty = cards => cards.map(c => (c[0] === 'T' ? '10' : c[0]) + SUITS[c[1]]).join(' ');
  const handName = made => { const text = made.detail || made.label; return text.charAt(0).toUpperCase() + text.slice(1); };
  const money = n => Number(n).toLocaleString('en-US');
  const pause = ms => (REDUCE.matches ? Promise.resolve() : new Promise(resolve => setTimeout(resolve, ms)));
  const section = $('design');

  // concept field -> form control
  const IDS = { name: 'dz-name', pitch: 'dz-pitch', hole_cards: 'dz-hole', use: 'dz-use', pot: 'dz-pot', betting: 'dz-betting',
    draw: 'dz-draw', players: 'dz-players', small_blind: 'dz-sb', big_blind: 'dz-bb', ante: 'dz-ante', stack_bb: 'dz-stack',
    button: 'dz-button', streak_wins: 'dz-streak-wins', streak_big_blind: 'dz-streak-bb',
    notes: 'dz-notes', hands: 'dz-hands', position: 'dz-seat' };
  // The fields of stud and draw games (the shared ones above keep their controls); `small_bet` has one control per family, see ctl().
  Object.assign(IDS, { down_start: 'dz-s-down', up_start: 'dz-s-up', up_streets: 'dz-s-streets', last_card: 'dz-s-last', bring: 'dz-s-bring',
    bring_in: 'dz-s-bringin', cards: 'dz-w-cards', draws: 'dz-w-draws', max_draw: 'dz-w-max', ranking: 'dz-ranking', big_bet: 'dz-f-big',
    big_bet_from: 'dz-f-from', bet_cap: 'dz-f-cap' });
  const NUMBERS = ['hole_cards', 'players', 'small_blind', 'big_blind', 'ante', 'stack_bb', 'streak_wins', 'streak_big_blind'];
  const BUTTON_DEFAULTS = { button: 'rotate', streak_wins: 3, streak_big_blind: 3 };    // a concept saved before the button rule existed
  const st = { family: 'board', valid: false, field: null, seq: 0, busy: false, openId: null, openName: '', openRev: 0, tested: null, positions: {},
    nameTouched: false, timer: null, play: null };

  // ---------- the form ----------
  const ctl = key => (key === 'small_bet' ? $(st.family === 'stud' ? 'dz-s-small' : 'dz-w-small') : (IDS[key] ? $(IDS[key]) : null));
  const num = id => { const v = $(id).value.trim(); return v === '' ? null : Number(v); };
  function clockOf() {
    const mode = $('dz-clock').value;
    if (mode === 'off') return null;
    const clock = { mode, snap_s: Number($('dz-clock-snap').value), cap: $('dz-clock-cap').checked };
    if (mode === 'custom') Object.assign(clock, { bank_s: Number($('dz-clock-bank').value), increment_s: Number($('dz-clock-inc').value) });
    return clock;
  }
  // A stud or draw concept: only the fields of its family, and the set bet sizes only for fixed-limit betting.
  function readFamily() {
    const stud = st.family === 'stud', fixed = $('dz-betting').value === 'fixed-limit';
    const concept = { family: st.family, name: $('dz-name').value, pitch: $('dz-pitch').value, betting: $('dz-betting').value,
      ranking: $('dz-ranking').value, players: Number($('dz-players').value), stack_bb: num('dz-stack'), ante: num('dz-ante') };
    if (stud) {
      Object.assign(concept, { down_start: Number($('dz-s-down').value), up_start: Number($('dz-s-up').value), up_streets: Number($('dz-s-streets').value),
        last_card: $('dz-s-last').value, bring: $('dz-s-bring').value, bring_in: num('dz-s-bringin'), small_bet: num('dz-s-small') });
    } else {
      const cards = Number($('dz-w-cards').value);
      Object.assign(concept, { cards, draws: Number($('dz-w-draws').value), max_draw: $('dz-w-max').value === 'all' ? cards : Number($('dz-w-max').value),
        small_blind: num('dz-sb'), big_blind: num('dz-bb'), button: $('dz-button').value });
      if (concept.button === 'winner') Object.assign(concept, { streak_wins: num('dz-streak-wins'), streak_big_blind: num('dz-streak-bb') });
      if (fixed) concept.small_bet = num('dz-w-small');
    }
    if (fixed) Object.assign(concept, { big_bet: num('dz-f-big'), big_bet_from: num('dz-f-from'), bet_cap: num('dz-f-cap') });
    const clock = clockOf();
    if (clock) concept.clock = clock;
    return concept;
  }
  function read() {
    if (st.family !== 'board') return readFamily();
    const concept = { name: $('dz-name').value, pitch: $('dz-pitch').value, use: $('dz-use').value, pot: $('dz-pot').value,
      betting: $('dz-betting').value, draw: $('dz-draw').checked, button: $('dz-button').value };
    const clock = clockOf();
    if (clock) concept.clock = clock;
    for (const key of NUMBERS) {
      const control = $(IDS[key]);
      concept[key] = control.tagName === 'SELECT' ? Number(control.value) : (control.value.trim() === '' ? null : Number(control.value));
    }
    return concept;
  }
  // `whole`: the concept is a complete saved one, so fields it lacks (the button rule, for older ones) take their defaults.
  function write(concept, whole) {
    const family = concept.family || (whole || 'hole_cards' in concept ? 'board' : null);
    if (family && family !== st.family) setFamily(family);
    for (const [key, value] of Object.entries(whole && family === 'board' ? { ...BUTTON_DEFAULTS, ...concept } : concept)) {
      const control = ctl(key);
      if (!control) continue;
      if (key === 'max_draw') control.value = value === concept.cards ? 'all' : String(value);
      else if (control.type === 'checkbox') control.checked = Boolean(value); else control.value = String(value);
    }
    if (st.family !== 'board' && concept.button) $('dz-button').value = concept.button;
    if ('clock' in concept || whole) {
      const c = concept.clock || { mode: 'off' };
      $('dz-clock').value = c.mode;
      if (c.mode !== 'off') {
        $('dz-clock-snap').value = String(c.snap_s === undefined ? 5 : c.snap_s);
        $('dz-clock-cap').checked = Boolean(c.cap);
        if (c.mode === 'custom') { $('dz-clock-bank').value = String(c.bank_s); $('dz-clock-inc').value = String(c.increment_s); }
      }
    }
    syncButton();
    syncClock();
    pitchCount();
  }
  // The Thinking time choice: the custom numbers and the rules list appear with a clock.
  function syncClock() {
    const mode = $('dz-clock').value;
    $('dz-clockbox').hidden = mode === 'off';
    $('dz-clock-custom').hidden = mode !== 'custom';
  }
  const rulesOf = concept => JSON.stringify(Object.entries(concept).filter(([k]) => k !== 'name' && k !== 'pitch').sort());
  function remember() {
    window.prefs.set('design.form', { concept: read(), notes: $('dz-notes').value, hands: $('dz-hands').value,
      seat: $('dz-seat').value, nameTouched: st.nameTouched });
  }
  function pitchCount() {
    $('dz-pitch-count').textContent = `${$('dz-pitch').value.length} of 400 characters`;
  }
  const positionsFor = count => ((st.family === 'stud' ? st.studPositions : st.positions) || {})[String(count)] || [];
  // At a winner-takes-the-button table the seats are fixed (the positions move), so seats are numbered instead.
  function fillSeats(keep) {
    const count = Number($('dz-players').value);
    const winner = $('dz-button').value === 'winner';
    const labels = winner ? Array.from({ length: count }, (_, i) => `Seat ${i + 1}`) : positionsFor(count);
    const previous = keep === undefined ? Number($('dz-seat').value || 0) : keep;
    $('dz-seat').replaceChildren(...labels.map((label, i) => new Option(winner ? label : `${i + 1}. ${label}`, String(i))));
    $('dz-seat').value = String(previous < labels.length ? previous : 0);
  }
  // The Button choice: the streak fields and the rules list belong to "winner takes the button" only.
  function syncButton() {
    $('dz-wtb').hidden = $('dz-button').value !== 'winner' || st.family === 'stud';
    fillSeats();
  }

  // ---------- the three kinds of game ----------
  const FAMILY_NAME = { board: 'a shared-board game', stud: 'a stud game', draw: 'a draw game' };
  const SPECIFIC = { board: ['Hole cards', 'Hands are made from', 'The pot', 'The draw round'],
    stud: ['The dealing pattern', 'The bring-in rule', 'The bring-in and bet sizes', 'The hand ranking'],
    draw: ['Cards and draws', 'The hand ranking', 'Bet sizes'] };
  const defaultsOf = family => (family === 'board' ? st.boardDefault : (st.famDefaults || {})[family]) || {};
  function fillRankings() {
    const select = $('dz-ranking');
    const keep = select.value;
    const info = st.famInfo;
    if (st.family === 'board' || !info) { select.replaceChildren(); return; }
    if (st.family === 'stud') {
      select.replaceChildren(...info.stud_rankings.map(r => new Option(r.label, r.key)));
    } else {
      const single = document.createElement('optgroup'), split = document.createElement('optgroup');
      single.label = 'One ranking, one winner';
      split.label = 'A split pot: half to the best hand by each ranking';
      for (const r of info.draw_rankings) (r.key.includes('+') ? split : single).append(new Option(r.label + (r.five ? ' (needs 5 or more cards)' : ''), r.key));
      select.replaceChildren(single, split);
    }
    const options = [...select.options].map(o => o.value);
    select.value = options.includes(keep) ? keep : defaultsOf(st.family).ranking;
  }
  function fillPlayers() {
    const select = $('dz-players');
    const most = st.family === 'stud' ? 8 : 6, keep = Number(select.value) || 6;
    select.replaceChildren(...Array.from({ length: most - 1 }, (_, i) => new Option(String(i + 2), String(i + 2))));
    select.value = String(Math.min(keep, most));
  }
  function rankingAbout() {
    const key = $('dz-ranking').value;
    if (st.family === 'board' || !key) { $('dz-ranking-about').textContent = ''; return; }
    const split = key.includes('+') || key === 'hilo8' || key === 'hilo';
    $('dz-ranking-about').textContent = split
      ? 'The pot is split in halves, one for the best hand by each ranking; the odd chip goes to the first. ' + (key === 'hilo8' ? 'If nobody has an eight-or-better low, the high hand takes the whole pot.' : 'Every player has a hand for each half.')
      : 'The best hand by this ranking takes the whole pot; hands that tie share it.';
  }
  // Show what belongs to the kind of game: fields of another kind are hidden (their values are kept, not sent).
  function syncFamily() {
    const fixed = $('dz-betting').value === 'fixed-limit';
    $('dz-form').querySelectorAll('[data-family]').forEach(node => {
      let show = node.dataset.family.split(' ').includes(st.family);
      if (show && node.dataset.fixed && node.dataset.fixed.split(' ').includes(st.family) && !fixed) show = false;
      node.hidden = !show;
    });
    const sizes = $('dz-sizes');
    if (!sizes.hidden) sizes.hidden = ![...sizes.querySelectorAll('label')].some(label => !label.hidden);
    $('dz-stack-label').textContent = st.family === 'stud' ? 'Starting stack (small bets)' : 'Starting stack (big blinds)';
    $('dz-sizes-about').textContent = st.family === 'stud'
      ? 'The bring-in is the forced first bet of the first round. Stacks are counted in small bets.'
      : 'Fixed-limit games bet the small bet in the early rounds and the big bet from the round you choose.';
    rankingAbout();
    syncButton();
  }
  function setFamily(family, opts) {
    const old = st.family;
    st.family = family;
    document.querySelector(`input[name="dz-family"][value="${family}"]`).checked = true;
    fillRankings();
    fillPlayers();
    if (opts && opts.carry && old !== family) carry(old, family);
    syncFamily();
  }
  // Switching kinds keeps what the games share and sets the rest to the new kind's starting values. Say which was which.
  function carry(old, family) {
    const kept = ['name', 'what makes it different', 'thinking time'], reset = [];
    const was = defaultsOf(old), now = defaultsOf(family);
    const set = (key, id, label) => {                                   // a shared field: kept unless it still has the old kind's starting value
      const control = $(id), have = control.value;
      if (String(was[key]) === String(have) && String(now[key]) !== String(have)) { control.value = String(now[key]); reset.push(`${label} (now ${now[key]})`); }
      else kept.push(label);
    };
    set('betting', 'dz-betting', 'betting');
    set('ante', 'dz-ante', 'ante');
    set('stack_bb', 'dz-stack', 'starting stack');
    const most = family === 'stud' ? 8 : 6;
    if (Number($('dz-players').value) > most) { $('dz-players').value = String(most); reset.push(`players (now ${most}, the most ${FAMILY_NAME[family]} seats)`); } else kept.push('players');
    const dropped = SPECIFIC[old].filter(x => !SPECIFIC[family].includes(x));
    if (family === 'stud') {                                             // stud has no blinds and no button
      if ($('dz-button').value === 'winner') dropped.push("the winner's button");
      $('dz-button').value = 'rotate';
      dropped.push('blinds');
    } else if (old === 'stud') {
      write({ small_blind: now.small_blind, big_blind: now.big_blind }); reset.push('blinds (now 1 and 2)');
    } else { kept.push('blinds', 'button'); }
    if (family === 'board') {
      write({ hole_cards: now.hole_cards, use: now.use, pot: now.pot, draw: now.draw });
      reset.push('hole cards, how hands are made, the pot and the draw round');
    } else {
      write(family === 'stud' ? { down_start: now.down_start, up_start: now.up_start, up_streets: now.up_streets, last_card: now.last_card, bring: now.bring,
        bring_in: now.bring_in, small_bet: now.small_bet, ranking: now.ranking, big_bet: now.big_bet, big_bet_from: now.big_bet_from, bet_cap: now.bet_cap }
        : { cards: now.cards, draws: now.draws, max_draw: now.cards, ranking: now.ranking, small_bet: now.small_bet, big_bet: now.big_bet, big_bet_from: now.big_bet_from, bet_cap: now.bet_cap });
      reset.push(SPECIFIC[family].map(x => x.toLowerCase()).join(', '));
    }
    const note = `Switched to ${FAMILY_NAME[family]}. Kept: ${kept.join(', ')}.`
      + (reset.length ? ` Set to the starting values: ${reset.join('; ')}.` : '')
      + (dropped.length ? ` Not part of ${FAMILY_NAME[family]}, so left out: ${dropped.map(x => x.toLowerCase()).join(', ')}.` : '');
    $('dz-family-note').textContent = note;
    $('dz-family-note').hidden = false;
  }
  function renderRules(rules) {
    if (!rules) return;
    const clock = rules.clock;
    if (clock) {
      $('dz-clock-decided').replaceChildren(...clock.decided.map(text => el('li', text)));
      $('dz-clock-undecided').replaceChildren(...clock.undecided.map(text => el('li', text)));
    }
    $('dz-wtb-decided').replaceChildren(...rules.decided.map(text => el('li', text)));
    $('dz-wtb-undecided').replaceChildren(...rules.undecided.map(text => el('li', text)));
  }
  function clearInvalid() {
    section.querySelectorAll('[aria-invalid]').forEach(f => f.removeAttribute('aria-invalid'));
  }
  // The control a message is about: the server names the field for checks; for other errors go by the words.
  function fieldFor(message, field) {
    if (field && ctl(field)) return ctl(field);
    if (/^Hands/.test(message)) return $('dz-hands');
    if (/notes/i.test(message)) return $('dz-notes');
    if (/position/i.test(message)) return $('dz-seat');
    return st.field && ctl(st.field) ? ctl(st.field) : null;
  }
  function flag(message, field, focus) {
    const control = fieldFor(message, field);
    if (!control) return;
    control.setAttribute('aria-invalid', 'true');
    if (focus) control.focus();
  }

  function setActions() {
    const ok = st.valid && !st.busy;
    for (const id of ['dz-test', 'dz-play', 'dz-submit', 'dz-export', 'dz-copyrules']) $(id).disabled = !ok;
  }
  function setState(text, kind) {
    $('dz-state').textContent = text;
    $('dz-state').className = 'dz-state' + (kind ? ' ' + kind : '');
  }
  function renderFacts(facts) {
    $('dz-facts').replaceChildren(...facts.map(text => el('li', text)));
  }
  function staleCheck() {
    $('dz-stale').hidden = !st.tested || st.tested === rulesOf(read());
  }

  async function check() {
    const seq = ++st.seq;
    let out;
    try {
      out = await api('concepts/check', { concept: read() });
    } catch (e) {
      if (seq !== st.seq) return;
      st.valid = false; st.field = null; st.pattern = '';
      $('dz-pattern').hidden = true;
      setState(e.message, 'bad');
      renderFacts([]);
      $('dz-goto').hidden = true;
      setActions();
      return;
    }
    if (seq !== st.seq) return;
    clearInvalid();
    renderRules(out.rules);
    st.valid = out.ok;
    st.field = out.ok ? null : out.field || null;
    st.pattern = out.ok ? out.pattern : '';
    $('dz-pattern').hidden = !out.ok || !out.pattern;
    $('dz-pattern').textContent = out.ok && out.pattern ? `Dealing: ${out.pattern}.` : '';
    if (out.ok) {
      setState('This game can be dealt and played.', 'good');
      renderFacts(out.facts);
    } else {
      setState(out.error, 'bad');
      renderFacts([]);
      flag(out.error, out.field, false);
    }
    $('dz-goto').hidden = out.ok || !fieldFor(out.error, out.field);
    setActions();
  }
  // Runs on every input and change event. The browser also fires "change" when a field loses focus, which can
  // happen in the middle of a click on a button, so nothing is disabled here and an unchanged form is ignored.
  function changed() {
    remember();
    staleCheck();
    const now = JSON.stringify(read());
    if (now === st.lastRead) return;
    st.lastRead = now;
    syncPresets();
    clearTimeout(st.timer);
    st.timer = setTimeout(check, 250);
  }
  function syncPresets() {
    const c = read();
    $('dz-presets').querySelectorAll('button').forEach(b => {
      const p = (st.presets || []).find(x => x.label === b.textContent);
      const same = !p ? false : p.family && p.family !== 'board'
        ? c.family === p.family && !c.clock && Object.entries(p).every(([k, v]) => ['key', 'label', 'name', 'pitch'].includes(k) || c[k] === v)
        : c.family === undefined && p.hole_cards === c.hole_cards && p.use === c.use && p.pot === c.pot
          && p.betting === c.betting && !c.draw && (p.button || 'rotate') === c.button && Boolean(p.clock) === Boolean(c.clock) && (!p.players || p.players === c.players);
      b.setAttribute('aria-pressed', String(same));
    });
  }
  $('dz-form').addEventListener('input', changed);
  $('dz-form').addEventListener('change', changed);
  $('dz-form').addEventListener('submit', e => e.preventDefault());
  $('dz-name').addEventListener('input', () => { st.nameTouched = true; });
  $('dz-pitch').addEventListener('input', pitchCount);
  $('dz-players').addEventListener('change', () => fillSeats());
  $('dz-button').addEventListener('change', syncButton);
  $('dz-betting').addEventListener('change', syncFamily);
  $('dz-ranking').addEventListener('change', syncFamily);
  $('dz-w-cards').addEventListener('change', syncFamily);
  $('dz-family-box').addEventListener('change', e => { if (e.target.name === 'dz-family') setFamily(e.target.value, { carry: true }); });
  $('dz-clock').addEventListener('change', syncClock);
  $('dz-seat').addEventListener('change', remember);
  $('dz-hands').addEventListener('input', remember);
  $('dz-notes').addEventListener('input', remember);
  $('dz-goto').onclick = () => {
    const control = fieldFor($('dz-state').textContent, st.field);
    if (control) control.focus();
  };

  // ---------- presets ----------
  const PRESET_GROUPS = [['board', 'Shared board cards'], ['stud', 'Stud games'], ['draw', 'Draw games']];
  function fillPresets(presets) {
    st.presets = presets;
    const make = preset => {
      const button = el('button', preset.label, 'pill');
      button.type = 'button';
      button.setAttribute('aria-pressed', 'false');
      button.onclick = () => {
        $('dz-family-note').hidden = true;
        if (preset.family && preset.family !== 'board') {                 // a stud or draw game: every field of it, exactly as shipped
          const fields = { ...preset };
          for (const key of ['key', 'label']) delete fields[key];
          if (st.nameTouched) fields.name = $('dz-name').value;
          write(fields, true);
          changed();
          return;
        }
        if (st.family !== 'board') setFamily('board');
        const fields = { hole_cards: preset.hole_cards, use: preset.use, pot: preset.pot, betting: preset.betting, draw: false,
          button: preset.button || 'rotate', clock: preset.clock || null };
        if (preset.button === 'winner') Object.assign(fields, { players: preset.players, streak_wins: preset.streak_wins, streak_big_blind: preset.streak_big_blind });
        write(fields);
        if (!st.nameTouched) $('dz-name').value = (preset.name || `My ${preset.label}`).slice(0, 60);
        changed();
      };
      return button;
    };
    $('dz-presets').replaceChildren(...PRESET_GROUPS.map(([family, title]) => {
      const group = el('div', undefined, 'dz-pregroup');
      group.setAttribute('role', 'group');
      group.setAttribute('aria-label', title);
      group.append(el('span', title, 'dz-pretitle'), ...presets.filter(p => (p.family || 'board') === family).map(make));
      return group;
    }));
  }

  // ---------- busy state shared by the three actions ----------
  function working(on) {
    st.busy = on;
    setActions();
  }
  function status(id, text, kind, path) {
    const node = $(id);
    node.className = 'dz-status' + (kind ? ' ' + kind : '');
    node.replaceChildren(text);
    if (path) node.append(el('span', 'Saved in ' + path, 'path'));
  }

  // ---------- run test hands ----------
  const pct = x => (x === null || x === undefined ? 'n/a' : `${(x * 100).toFixed(x > 0 && x < 0.1 ? 1 : 0)}%`);
  const bb = x => (x === null || x === undefined ? 'n/a' : `${x.toFixed(1)}`);
  function tile(label, value, note) {
    const box = el('div', undefined, 'dz-tile');
    box.append(el('small', label), el('strong', value));
    if (note) box.append(el('span', note));
    return box;
  }
  function bar(name, value, label, fraction, signed) {
    const item = el('li', undefined, signed ? (fraction < 0 ? 'neg' : 'pos') : '');
    const track = el('div', undefined, 'dz-track'), fill = el('div', undefined, 'dz-fill');
    fill.style.setProperty('--w', `${Math.min(100, Math.abs(fraction) * (signed ? 50 : 100)).toFixed(1)}%`);
    track.append(fill);
    item.append(el('span', name, 'name'), track, el('span', label, 'value'));
    return item;
  }
  // The share of hands that ended in the first betting round, named for the kind of game.
  const firstRound = out => (out.family === 'stud' ? ['Ended in the first round', 'everyone else folded before the second street']
    : out.family === 'draw' ? ['Ended before the first draw', 'everyone else folded'] : ['Ended before the flop', 'everyone else folded']);
  function renderResults(out) {
    $('dz-results').hidden = false;
    $('dz-honest').textContent = `What happened in ${out.hands} simulated hand${out.hands === 1 ? '' : 's'} between the built-in equity bots, `
      + `${out.players} players, seed ${out.seed}. It does not say the game is balanced, fair or solved.`;
    const problems = [];
    if (out.timed_out) problems.push(`Stopped after ${out.seconds} seconds with ${out.hands} of ${out.requested} hands played.`);
    if (out.error) problems.push(`The engine stopped at hand ${out.error.hand}: ${out.error.message}. That is a finding about this game; the figures below cover the ${out.hands} hands before it.`);
    $('dz-problem').hidden = !problems.length;
    $('dz-problem').textContent = problems.join(' ');
    const tiles = [];
    if (out.hands) {
      tiles.push(tile('Hands played', String(out.hands), `of ${out.requested} asked for`),
        tile('Reached showdown', pct(out.showdown_share), 'cards turned over'),
        tile(firstRound(out)[0], pct(out.preflop_share), firstRound(out)[1]),
        tile('Average pot', bb(out.avg_pot_bb), 'big blinds'),
        tile('Biggest pot', bb(out.biggest_pot_bb), 'big blinds'),
        tile('Split pots', pct(out.split_share), 'more than one winner'));
      if (out.hilo && out.low_qualified_share !== undefined && out.low_qualified_share !== null) tiles.push(tile('A low qualified', pct(out.low_qualified_share), 'of hands, at showdown'));
      tiles.push(tile('Decisions per hand', out.avg_actions.toFixed(1), 'folds, calls, raises, draws'),
        tile('Wall time', `${out.seconds} s`, 'this computer'));
      if (out.wtb) {
        const w = out.wtb.winner;
        tiles.push(tile('Longest streak', String(w.longest_streak), 'hands in a row won by one player'),
          tile(`Hands with a ${out.wtb.streak_big_blind} bb big blind`, pct(w.streak_blind_share), 'the streak blind was posted'),
          tile('Button stayed', pct(w.stayed_share), 'with the same player as the hand before'));
      }
    }
    $('dz-tiles').replaceChildren(...tiles);
    const cats = out.categories.length
      ? out.categories.map(c => bar(c.label, c.count, `${c.count} · ${pct(c.share)}`, c.share, false))
      : [el('li', 'No hand reached a showdown.', 'dz-empty')];
    $('dz-cats').replaceChildren(...cats);
    const scale = Math.max(1, ...out.positions.map(p => Math.abs(p.net_bb_per_100 || 0)));
    $('dz-pos').className = 'dz-bars dz-signed';
    $('dz-pos').replaceChildren(...out.positions.map(p => {
      const value = p.net_bb_per_100 || 0;
      return bar(p.position, value, `${value > 0 ? '+' : value < 0 ? '−' : ''}${Math.abs(value).toFixed(1)}`, value / scale, true);
    }));
    renderCompare(out);
    renderClockResults(out);
    staleCheck();
  }
  // Winner takes the button: the same figures for the rotating button, from the same shuffles, side by side.
  function renderCompare(out) {
    $('dz-compare').hidden = !out.wtb;
    if (!out.wtb) return;
    const w = out.wtb.winner, r = out.wtb.rotate;
    const signed = x => (x === null || x === undefined ? 'n/a' : `${x > 0 ? '+' : x < 0 ? '−' : ''}${Math.abs(x).toFixed(1)}`);
    const bbOr = (x, none) => (x === null || x === undefined ? none : bb(x));
    $('dz-compare-note').textContent = `What happened in ${w.hands} hands with the button going to each hand's winner and ${r.hands} hands with the ordinary rotating button, `
      + `between the built-in equity bots, on the same shuffles. Both ran in blocks of ${out.wtb.block} hands: stacks carry over inside a block and everyone is rebought for the next one `
      + `(early after a bust leaves fewer than two players: ${w.resets_after_bust} times with the winner button, ${r.resets_after_bust} with the rotating one). `
      + `Net figures are in big blinds per 100 hands of the table, by fixed seat. This is a count of what happened, not a verdict on the rule.`;
    const rows = [
      ['Hands played', String(w.hands), String(r.hands)],
      ['Longest streak (hands in a row won by one player)', String(w.longest_streak), String(r.longest_streak)],
      [`Hands played with a ${out.wtb.streak_big_blind} bb big blind`, pct(w.streak_blind_share), pct(r.streak_blind_share)],
      ['Hands where the button stayed with the same player', pct(w.stayed_share), pct(r.stayed_share)],
      ['Average pot, big blinds', bb(w.avg_pot_bb), bb(r.avg_pot_bb)],
      ['Average pot with the streak blind, big blinds', bbOr(w.avg_pot_bb_streak_blind, 'no such hands'), bbOr(r.avg_pot_bb_streak_blind, 'none posted')],
      ['Average pot without the streak blind, big blinds', bbOr(w.avg_pot_bb_ordinary, 'n/a'), bbOr(r.avg_pot_bb_ordinary, 'n/a')],
    ];
    const cell = (tag, text) => el(tag, text);
    $('dz-cmp-body').replaceChildren(...rows.map(([label, a, b]) => { const tr = el('tr'); tr.append(cell('th', label), cell('td', a), cell('td', b)); tr.firstChild.scope = 'row'; return tr; }));
    $('dz-seats-body').replaceChildren(...out.seats.map((seat, i) => {
      const tr = el('tr');
      tr.append(cell('th', seat), cell('td', pct(w.button_share[i])), cell('td', pct(r.button_share[i])),
        cell('td', signed(w.net_bb_per_100[i])), cell('td', signed(r.net_bb_per_100[i])));
      tr.firstChild.scope = 'row';
      return tr;
    }));
  }
  // A concept with a chess clock: what the clock did in the test hands, beside the same game with no clock (same shuffles).
  function renderClockResults(out) {
    $('dz-clockcmp').hidden = !out.clock;
    if (!out.clock) return;
    const c = out.clock, off = out.clock_off || {};
    const secs = x => (x === null || x === undefined ? 'n/a' : `${x.toFixed(1)} s`);
    const per100 = x => (x === null || x === undefined ? 'n/a' : x.toFixed(1));
    $('dz-clockcmp-note').textContent = `${c.label}. Simulated clocks for the built-in bots (a model of thinking time, not real players): `
      + `${out.hands} hands with the clock, ${off.hands === undefined ? 'no' : off.hands} with it off, on the same shuffles. One bank per seat for the whole run. `
      + 'This counts what happened between the bots; it does not say what a clock does to people, or that the rule is balanced.';
    const rows = [
      ['Hands played', String(out.hands), String(off.hands)],
      ['Flag falls per 100 hands', per100(c.flags_per_100_hands), 'no clock'],
      ['Decisions made in snap mode', pct(c.snap_decision_share), 'no clock'],
      ['Hands with at least one flag fall', pct(c.hands_with_a_flag_share), 'no clock'],
      ['Average time per hand', secs(c.avg_time_per_hand_s), 'not timed'],
      ['Average time per decision', secs(c.avg_time_per_decision_s), 'not timed'],
      ['Reached showdown', pct(out.showdown_share), pct(off.showdown_share)],
      [firstRound(out)[0], pct(out.preflop_share), pct(off.preflop_share)],
      ['Average pot, big blinds', bb(out.avg_pot_bb), bb(off.avg_pot_bb)],
      ['Decisions per hand', bb(out.avg_actions), bb(off.avg_actions)],
    ];
    $('dz-clockcmp-body').replaceChildren(...rows.map(([label, a, b]) => { const tr = el('tr'); tr.append(el('th', label), el('td', a), el('td', b)); tr.firstChild.scope = 'row'; return tr; }));
    $('dz-clockseats-body').replaceChildren(...c.time_left_s_by_seat.map(x => {
      const tr = el('tr');
      tr.append(el('th', x.seat), el('td', x.snap ? 'SNAP (0:00)' : clockText(x.seconds * 1000)), el('td', String(x.flag_falls)));
      tr.firstChild.scope = 'row';
      return tr;
    }));
  }
  $('dz-test').onclick = async () => {
    if (st.busy) return;
    const concept = read();
    working(true);
    clearInvalid();
    status('dz-test-status', 'Playing hands… this can take up to 20 seconds.');
    try {
      const out = await api('concepts/simulate', { concept, hands: Number($('dz-hands').value), seed: Math.floor(Math.random() * 1e9) });
      st.tested = rulesOf(concept);
      renderResults(out);
      status('dz-test-status', out.error ? `Stopped at hand ${out.error.hand}. Details are below.` : out.timed_out
        ? `Stopped after ${out.seconds} s with ${out.hands} hands.` : `Played ${out.hands} hands in ${out.seconds} s.`, out.error ? 'bad' : 'good');
      $('dz-results').scrollIntoView({ block: 'start', behavior: REDUCE.matches ? 'auto' : 'smooth' });
    } catch (e) {
      status('dz-test-status', e.message, 'bad');
      flag(e.message, null, true);
    } finally {
      working(false);
    }
  };

  // ---------- play a hand ----------
  function potLabels() {
    const named = st.play && st.play.view && st.play.view.pots;                  // what the table says each share of the pot is for
    if (named && named.length) return named;
    return st.play && st.play.pot === 'hilo' ? ['High hand', 'Low hand (8 or better)'] : ['High hand'];
  }
  function setNote(text, isError) {
    $('dz-note').textContent = text;
    $('dz-note').classList.toggle('bad', Boolean(isError));
  }
  function playActions(nodes) { $('dz-actions-bar').replaceChildren(...nodes); }
  function lockActions() { $('dz-actions-bar').querySelectorAll('button, input').forEach(b => { b.disabled = true; }); }

  // ---------- the chess clock at this table (the server keeps the time; this shows it) ----------
  const hasClock = play => Boolean(play && play.concept && play.concept.clock);
  const clockText = ms => {
    const t = Math.max(0, Math.round(ms));
    return t < 10000 ? `${Math.floor(t / 1000)}.${Math.floor((t % 1000) / 100)}` : `${Math.floor(t / 60000)}:${String(Math.floor(t / 1000) % 60).padStart(2, '0')}`;
  };
  const tickState = { timer: null, poll: null, log: [] };
  function stopClock() { clearInterval(tickState.timer); tickState.timer = null; clearTimeout(tickState.poll); tickState.poll = null; }
  function paintClock(view) {
    const mine = ring.clockOf(view.hero);
    if (!mine) return;
    $('dz-clock-time').textContent = mine.snap && mine.ms <= 0 ? 'Snap time' : `Your clock ${mine.text}`;
    const flag = mine.snap ? 'SNAP' : mine.low ? 'LOW TIME' : '';
    $('dz-clock-flag').textContent = flag;
    $('dz-clock-line').dataset.state = mine.snap ? 'snap' : mine.low ? 'low' : mine.running ? 'running' : 'idle';
    if (ring.clocksMoving()) ring.draw();
  }
  function showClocks(view) {
    stopClock();
    const c = view.clock;
    $('dz-clock-line').hidden = !c;
    if (!c) { ring.setClocks(null); return; }
    const base = {};
    for (const seat of c.seats) {
      if (seat.in_hand || seat.active) base[seat.name] = { ms: seat.ms, snap: seat.snap, low: seat.low, active: seat.active && !view.terminal };
    }
    ring.setClocks(base);
    for (const n of view.notices || []) tickState.log.push(`${n.name === view.hero ? 'You' : n.name}: ${n.text}${n.late ? ' (your action came too late)' : ''}`);
    $('dz-clock-log').textContent = tickState.log.slice(-3).join(' · ');
    paintClock(view);
    const hero = c.seats.find(seat => seat.hero);
    if (!view.terminal && hero && hero.active) {
      tickState.timer = setInterval(() => paintClock(view), REDUCE.matches ? 250 : 100);
      const token = view.token, play = st.play;
      tickState.poll = setTimeout(async () => {             // ask what the server did at the deadline; it decides, not this page
        if (play !== st.play || play.busy) return;
        try { await request(play, () => api('concepts/play/state', { token })); } catch (e) { /* the next action reports it */ }
      }, Math.max(0, c.deadline_ms) + 200);
    }
  }
  function showFrameClocks(frame, view) {
    const base = {};
    for (const [name, c] of Object.entries(frame.clocks || {})) base[name] = { ms: c.ms, snap: c.snap, low: c.low, active: false };
    ring.setClocks(Object.keys(base).length ? base : null);
  }

  async function startHand(settings, first) {
    const previous = st.play;
    // A winner-takes-the-button table, or one with a chess clock, goes on from hand to hand: the server keeps the stacks, the
    // button and the streak, and the clocks.
    const going = Boolean(!first && (settings.winner || hasClock(settings)) && previous && previous.token);
    const play = st.play = { ...settings, gen: (previous ? previous.gen : 0) + 1, busy: true, token: going ? previous.token : null, view: null,
      frame: going ? previous.frame : null, board: [], street: '', pot: 0, position: '' };
    $('dz-table').hidden = false;
    $('dz-end').hidden = true;
    $('dz-result').replaceChildren();
    $('dz-read').replaceChildren();
    $('dz-saved').textContent = '';
    $('dz-wtb-why').hidden = true;
    playActions([]);
    setNote('Dealing…');
    if (!going) { ring.clear(); stopClock(); tickState.log = []; $('dz-clock-line').hidden = true; }
    $('dz-play-mode').textContent = hasClock(settings) ? `${settings.name}: ${settings.shape}. ${settings.clockLabel}. Everyone starts with ${money(settings.stack)} chips; one bank of time per player for the whole table session, so hands go on one after another and the clocks carry over. Time never moves chips. Opponents: ${settings.opponentLabel} (hand-tuned rule bots).`
      : settings.winner
      ? `${settings.name}: ${settings.shape}. Everyone starts with ${money(settings.stack)} chips and stacks carry over from hand to hand until you rebuy. Seats are fixed; the button goes to each hand's winner. Opponents: ${settings.opponentLabel} (hand-tuned rule bots).`
      : `${settings.name}: ${settings.shape}. Everyone starts each hand with ${money(settings.stack)} chips. Opponents: ${settings.opponentLabel} (hand-tuned rule bots).`;
    if (first) $('dz-table').scrollIntoView({ block: 'start', behavior: REDUCE.matches ? 'auto' : 'smooth' });
    await request(play, () => going ? api('concepts/play/next', { token: previous.token })
      : api('concepts/play/start', { concept: settings.concept, seed: settings.seed, position: settings.seat, rotation: settings.rotation, opponents: settings.opponents }), true);
  }
  async function request(play, call, first) {
    play.busy = true;
    lockActions();
    let view;
    try {
      view = await call();
    } catch (e) {
      if (play !== st.play) return;
      play.busy = false;
      setNote(e.message, true);
      status('dz-play-status', e.message, 'bad');
      if (play.view) buildActions(play.view); else { $('dz-end').hidden = false; $('dz-next').focus({ preventScroll: true }); }
      return;
    }
    if (play !== st.play) return;
    play.token = view.token;
    await present(play, view, first);
  }
  async function present(play, view, first) {
    play.busy = true;
    for (let i = 0; i < view.frames.length; i++) {
      const frame = view.frames[i];
      if (view.clock) showFrameClocks(frame, view);
      // the same table as the Play tab: you at the bottom, everything sized from the canvas
      ring.play = { hero: Math.max(0, frame.players.findIndex(p => p.name === view.hero)), size: frame.players.length, out: [] };
      ring.show(frame, Boolean(first) && i === 0);
      setNote(frame.note);
      play.board = frame.board; play.street = frame.street; play.pot = frame.pot; play.frame = frame;
      if (i === 0) play.position = (frame.players.find(p => p.name === view.hero) || {}).position || '';
      if (i < view.frames.length - 1) await pause(700);
      if (play !== st.play) return;
    }
    play.view = view;
    play.busy = false;
    showClocks(view);
    renderWtb(view);
    const pots = potLabels();
    const line = !play.board.length && pots.length === 1 && !view.made[0] ? []
      : [`Your hand: ${pots.map((pot, i) => (pots.length > 1 ? pot.split(' (')[0] + ': ' : '') + handText(view.made[i], pot)).join(' · ')}`];
    $('dz-read').replaceChildren(...line.map(text => el('span', text)));
    if (view.terminal) finishHand(play, view); else buildActions(view);
  }

  // The status of a winner-takes-the-button table: where the button is, the streak, and after a hand why it moved.
  function renderWtb(view) {
    const w = view.wtb;
    $('dz-wtb-table').hidden = !w;
    $('dz-rebuy').hidden = !w;
    $('dz-wtb-why').hidden = true;
    if (!w) return;
    const over = view.terminal, ahead = over ? w.next : w;
    $('dz-wtb-when').textContent = over ? (ahead ? 'Next hand' : '') : `Hand ${w.hand_number}`;
    $('dz-wtb-line').textContent = ahead ? ahead.button_line : (w.blocked || '');
    const streak = ahead ? ahead.streak_line : '';
    $('dz-wtb-streak').hidden = !streak;
    $('dz-wtb-streak').textContent = streak;
    if (over && w.outcome) {
      $('dz-wtb-why').hidden = false;
      $('dz-wtb-why').textContent = `Why the button is here: ${w.outcome.why}`;
    }
  }

  function buildActions(view) {
    const play = st.play, legal = view.legal;
    const go = action => () => {
      if (play.busy || play !== st.play) return;
      request(play, () => api('concepts/play/action', { token: play.token, action }));
    };
    if (legal.kind === 'draw') { buildDraw(view, go); return; }
    setNote(`Your turn as ${play.position || 'the player'}. ${play.street}. ${legal.call > 0 ? money(legal.call) + ' to call.' : 'No bet to you.'} Pot ${money(play.pot)}.`);
    const buttons = [];
    if (legal.fold) buttons.push(playButton('Fold', 'Give up the pot', 'F', 'secondary big', go({ kind: 'fold' })));
    buttons.push(legal.call > 0
      ? playButton(`Call ${money(legal.call)}`, 'Match the bet', 'C', 'primary big', go({ kind: 'call' }))
      : playButton('Check', 'Pass without betting', 'C', 'primary big', go({ kind: 'call' })));
    const raise = legal.raise;
    if (!raise) { playActions(buttons); return; }
    const verb = amount => `${raise.verb} ${raise.verb === 'Raise' ? 'to ' : ''}${money(amount)}`;
    if (raise.min === raise.max) {
      buttons.push(playButton(verb(raise.min), 'The only size allowed', 'B', 'primary big', go({ kind: 'raise', to: raise.min })));
      playActions(buttons);
      return;
    }
    const start = (raise.presets.find(p => p.label === '¾ pot') || raise.presets[0]).to;
    const main = playButton('', 'Use the sizes below', 'B', 'primary big', () => go({ kind: 'raise', to: Number(number.value) })());
    const slider = el('input'), number = el('input');
    slider.type = 'range'; number.type = 'number';
    for (const input of [slider, number]) { input.min = raise.min; input.max = raise.max; input.step = 1; input.value = start; }
    slider.setAttribute('aria-label', `${raise.verb} size`);
    number.setAttribute('aria-label', `${raise.verb} to amount`);
    const setSize = value => {
      const amount = Math.max(raise.min, Math.min(raise.max, Math.round(Number(value) || raise.min)));
      slider.value = amount; number.value = amount;
      main.firstChild.textContent = verb(amount);
    };
    slider.oninput = () => setSize(slider.value);
    number.onchange = () => setSize(number.value);
    const sizing = el('div', undefined, 'sizing');
    sizing.append(...raise.presets.map(preset => {
      const b = el('button', `${preset.label} · ${money(preset.to)}`, 'pill');
      b.type = 'button';
      b.onclick = () => setSize(preset.to);
      return b;
    }), ...(window.sizeSteppers ? (([m, pl]) => [m, slider, pl])(window.sizeSteppers(raise, number, setSize)) : [slider]), number);
    setSize(start);
    buttons.push(main);
    playActions([...buttons, sizing]);
  }
  function playButton(label, hint, key, cls, onclick) {
    const button = el('button', undefined, cls);
    button.type = 'button';
    button.append(el('span', label), el('small', hint), el('kbd', key));
    button.dataset.key = key.toLowerCase();
    button.onclick = onclick;
    return button;
  }

  // The draw round: pick the cards to throw away (none is allowed), then draw.
  function buildDraw(view, go) {
    const play = st.play;
    const last = view.frames.length ? view.frames[view.frames.length - 1] : null;
    const cards = ((last || play.lastFrame || { players: [] }).players.find(p => p.name === view.hero) || {}).cards || [];
    if (last) play.lastFrame = last;
    const most = Math.min(view.legal.max || cards.length, cards.length);
    setNote(most < cards.length ? `Draw round. Choose up to ${most} card${most === 1 ? '' : 's'} to throw away, or stand pat.` : 'Draw round. Choose the cards to throw away, or stand pat.');
    const chosen = new Set();
    const main = playButton('', 'Throw away the chosen cards', 'D', 'primary big', () => go({ kind: 'draw', discard: [...chosen] })());
    const label = () => { main.firstChild.textContent = chosen.size ? `Draw ${chosen.size} card${chosen.size === 1 ? '' : 's'}` : 'Stand pat'; };
    const toggles = cards.map(card => {
      const b = el('button', pretty([card]), 'pill card-toggle');
      b.type = 'button';
      b.setAttribute('aria-pressed', 'false');
      b.setAttribute('aria-label', `Throw away ${pretty([card])}`);
      b.onclick = () => {
        if (chosen.has(card)) chosen.delete(card); else if (chosen.size < most) chosen.add(card);
        b.setAttribute('aria-pressed', String(chosen.has(card)));
        for (const t of toggles) t.disabled = chosen.size >= most && t.getAttribute('aria-pressed') !== 'true';       // at the limit, only the chosen can be put back
        label();
      };
      return b;
    });
    label();
    const row = el('div', undefined, 'sizing');
    row.append(...toggles);
    playActions([main, row]);
  }

  function finishHand(play, view) {
    const r = view.summary;
    const net = r.payoffs[view.hero] || 0;
    setNote(net > 0 ? `Hand over. You win ${money(net)}.` : net < 0 ? `Hand over. You lose ${money(-net)}.` : 'Hand over. You break even.');
    const lines = [];
    for (const [name, value] of Object.entries(r.payoffs)) {
      if (value !== 0) lines.push(el('p', `${name}: ${value > 0 ? '+' : '−'}${money(Math.abs(value))}`, value > 0 ? 'up' : 'down'));
    }
    for (const hand of r.hands) {
      lines.push(el('p', `${hand.name} shows ${hand.hands.map((made, i) => (r.pots.length > 1 ? r.pots[i].split(' (')[0] + ': ' : '')
        + (made ? `${handName(made)} (${pretty(made.cards)})` : 'no qualifying hand')).join(' · ')}`, 'fine'));
    }
    if (!r.showdown) lines.push(el('p', 'Everyone else folded, so no hands were shown.', 'fine'));
    $('dz-result').replaceChildren(el('h3', 'Result'), ...lines);
    playActions([]);
    const saved = view.recorded;
    $('dz-saved').textContent = saved ? (saved.ok ? 'This hand was saved to your played hands, where you can review it on the Hands tab.'
      : `This hand was not saved for review: ${saved.reason}`) : '';
    $('dz-end').hidden = false;
    $('dz-next').disabled = Boolean(view.wtb && view.wtb.blocked);
    (view.wtb && view.wtb.blocked ? $('dz-rebuy') : $('dz-next')).focus({ preventScroll: true });
    status('dz-play-status', net > 0 ? `You won ${money(net)} chips.` : net < 0 ? `You lost ${money(-net)} chips.` : 'You broke even.', 'good');
  }

  $('dz-opp').addEventListener('change', () => {
    $('dz-opp-about').textContent = window.profileAbout($('dz-opp').value);
    window.prefs.set('design.opp', $('dz-opp').value);
  });
  $('dz-play').onclick = async () => {
    if (st.busy) return;
    const concept = read();
    status('dz-play-status', 'Dealing a hand…');
    clearInvalid();
    const seat = Number($('dz-seat').value) || 0;
    const labels = positionsFor(concept.players);
    try {
      await startHand({ concept, winner: concept.button === 'winner', name: concept.name.trim(),
        shape: concept.family ? `${st.pattern || FAMILY_NAME[concept.family]}, ${concept.betting}${concept.button === 'winner' ? ', winner takes the button' : ''}`
          : `${concept.hole_cards} hole cards, use ${concept.use}, ${concept.betting}${concept.pot === 'hilo' ? ', hi-lo' : ''}${concept.button === 'winner' ? ', winner takes the button' : ''}`,
        stack: concept.stack_bb * (concept.family === 'stud' ? concept.small_bet : concept.big_blind), pot: concept.pot, seat, seatLabel: labels[seat] || '', rotation: 0, opponents: $('dz-opp').value,
        opponentLabel: $('dz-opp').selectedOptions[0] ? $('dz-opp').selectedOptions[0].textContent : $('dz-opp').value,
        seed: Math.floor(Math.random() * 1e9) + 1,
        clockLabel: concept.clock ? (window.ClockUI ? ClockUI.rule(concept.clock) : 'A chess clock') : '' }, true);
      if (st.play && st.play.view) status('dz-play-status', `You are seat ${seat + 1}${labels[seat] && !st.play.winner ? ' (' + labels[seat] + ')' : ''}. The table is below.`, 'good');
    } catch (e) {
      status('dz-play-status', e.message, 'bad');
    }
  };
  $('dz-next').onclick = () => {
    const play = st.play;
    if (!play || play.busy) return;
    startHand({ ...play, rotation: play.rotation + 1, seed: play.seed + 1 }, false);
  };
  // Rebuy all: every seat has the starting stack again; the table is redrawn that way and the next hand deals with them.
  $('dz-rebuy').onclick = async () => {
    const play = st.play;
    if (!play || play.busy || !play.token || !play.frame) return;
    play.busy = true;
    $('dz-rebuy').disabled = true;
    try {
      const out = await api('concepts/play/rebuy', { token: play.token });
      if (play !== st.play) return;
      const next = out.wtb.next;
      const seatOf = Object.fromEntries(out.wtb.stacks.map(x => [x.name, x.seat]));
      ring.show({ ...play.frame, pot: 0, board: [], result: null, actor: null, note: '',
        players: play.frame.players.map(p => ({ ...p, stack: out.wtb.start_stack, bet: 0, cards: null, count: 0, folded: false, allin: false,
          label: /· out$/.test(p.label || '') ? p.name : p.label,
          position: next && p.name === next.button ? 'BTN' : `Seat ${seatOf[p.name] + 1}` })) }, true);
      play.view.wtb = out.wtb;
      renderWtb(play.view);
      $('dz-next').disabled = Boolean(out.wtb.blocked);
      $('dz-saved').textContent = '';
      setNote(`Everyone has ${money(out.wtb.start_stack)} chips again. Deal the next hand.`);
      status('dz-play-status', 'Stacks reset.', 'good');
      $('dz-next').focus({ preventScroll: true });
    } catch (e) {
      setNote(e.message, true);
    } finally {
      play.busy = false;
      $('dz-rebuy').disabled = false;
    }
  };
  $('dz-close').onclick = () => {
    if (st.play) st.play.gen += 1;
    st.play = null;
    $('dz-table').hidden = true;
    $('dz-wtb-table').hidden = true;
    ring.clear();
    status('dz-play-status', '');
    $('dz-play').focus({ preventScroll: true });
  };
  document.addEventListener('keydown', e => {
    if (section.hidden || !st.play || st.play.busy || e.ctrlKey || e.metaKey || e.altKey) return;
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (/^(BUTTON|SUMMARY|A)$/.test(e.target.tagName) && (e.key === 'Enter' || e.key === ' ')) return;
    const button = [...$('dz-actions-bar').querySelectorAll('button')].find(b => !b.disabled && b.dataset.key === e.key.toLowerCase());
    if (button) { e.preventDefault(); button.click(); }
  });

  // ---------- submit ----------
  function editing() {
    $('dz-editing').hidden = !st.openId;
    if (st.openId) $('dz-editing-text').textContent = `Editing “${st.openName}” (revision ${st.openRev}). Submitting changes saves revision ${st.openRev + 1}.`;
  }
  $('dz-detach').onclick = () => {
    st.openId = null;
    editing();
    renderList(st.list || []);
    status('dz-submit-status', 'The next submit saves a new concept.');
  };
  $('dz-submit').onclick = async () => {
    if (st.busy) return;
    working(true);
    clearInvalid();
    status('dz-submit-status', 'Saving…');
    try {
      const concept = read();
      const out = await api('concepts/submit', { concept, notes: $('dz-notes').value, id: st.openId || undefined, interview: answersFor(concept) });
      st.openId = out.id; st.openRev = out.revision; st.openName = concept.name.trim();
      editing();
      status('dz-submit-status', out.message, 'good', out.path);
      await loadList();
    } catch (e) {
      status('dz-submit-status', e.message, 'bad');
      flag(e.message, null, true);
    } finally {
      working(false);
    }
  };

  // ---------- submitted concepts ----------
  function renderList(items) {
    st.list = items;
    $('dz-list').replaceChildren(...items.map(item => {
      const li = el('li', undefined, 'dz-item');
      if (item.id === st.openId) li.setAttribute('aria-current', 'true');
      const text = el('div', undefined, 'dz-item-text');
      const when = new Date(item.updated);
      text.append(el('strong', item.name),
        el('span', `Revision ${item.revision} · ${item.shape} · ${Number.isNaN(when.getTime()) ? item.updated : when.toLocaleDateString('en-CA')} · ${item.test ? 'test hands attached' : 'no test attached'}`));
      const buttons = el('div', undefined, 'buttons');
      const open = el('button', 'Open', 'secondary'), copy = el('button', 'Copy as new', 'secondary'), exp = el('button', 'Export', 'secondary');
      open.type = copy.type = exp.type = 'button';
      exp.setAttribute('aria-label', `Export ${item.name}`);
      exp.onclick = () => window.conceptExport.run({ id: item.id }, $('dz-list-status'));
      open.setAttribute('aria-label', `Open ${item.name}`);
      copy.setAttribute('aria-label', `Copy ${item.name} as a new concept`);
      open.onclick = () => load(item.id, false);
      copy.onclick = () => load(item.id, true);
      buttons.append(open, copy, exp);
      li.append(text, buttons);
      return li;
    }));
    $('dz-list-status').textContent = items.length ? '' : 'Nothing submitted yet. Submitted concepts appear here.';
  }
  async function loadList() {
    const out = await api('concepts/list', {});
    st.positions = out.positions;
    st.studPositions = out.stud_positions || {};
    st.boardDefault = out.defaults;
    st.famInfo = out.families;
    st.famDefaults = out.families ? out.families.defaults : {};
    $('dz-folder').textContent = `Submissions are saved in ${out.folder}`;
    renderList(out.concepts);
    return out;
  }
  // The interview answers behind the form, when the form still holds what they built (see interview.js).
  const answersFor = concept => (window.interviewFlow ? window.interviewFlow.answersFor(concept) || undefined : undefined);
  const exportPayload = () => ({ concept: read(), notes: $('dz-notes').value, id: st.openId || undefined, interview: answersFor(read()) });
  $('dz-export').onclick = () => window.conceptExport.run(exportPayload(), $('dz-export-status'));
  $('dz-copyrules').onclick = () => window.conceptExport.copy(exportPayload(), $('dz-export-status'), $('dz-rules-text'));
  $('dz-import').onchange = async () => {
    const file = $('dz-import').files[0];
    if (!file) return;
    const out = await window.conceptExport.import(file, $('dz-export-status'));
    $('dz-import').value = '';
    if (out) { await loadList(); await load(out.id, false); }
  };
  async function load(id, asCopy) {
    $('dz-list-status').textContent = 'Opening…';
    try {
      const record = await api('concepts/open', { id });
      const concept = { ...record.concept };
      if (asCopy) concept.name = `${concept.name} (copy)`.slice(0, 60);
      st.nameTouched = true;
      write(concept, true);
      $('dz-notes').value = record.notes || '';
      document.dispatchEvent(new CustomEvent('interview:load', { detail: { answers: record.interview || (record.provenance && record.provenance.interview) || null, name: record.concept.name } }));
      st.openId = asCopy ? null : record.id; st.openRev = record.revision; st.openName = record.concept.name;
      editing();
      renderList(st.list);
      changed();
      $('dz-list-status').textContent = asCopy ? `Copied “${record.concept.name}” into the form as a new concept.`
        : `Opened “${record.concept.name}”, revision ${record.revision}.`;
      $('dz-name').focus();
      $('dz-form').scrollIntoView({ block: 'start', behavior: REDUCE.matches ? 'auto' : 'smooth' });
    } catch (e) {
      $('dz-list-status').textContent = e.message;
    }
  }

  // ---------- hooks for the concept generator (generator.js): put a concept into the form, play it, refresh the list ----------
  window.designForm = {
    read,
    // Fill the form with a complete concept as if the person had typed it; resolves once the server has checked it.
    async apply(concept) {
      st.nameTouched = true;
      st.openId = null;
      write(concept, true);
      editing();
      renderList(st.list || []);
      remember();
      syncPresets();
      st.lastRead = JSON.stringify(read());
      clearTimeout(st.timer);
      await check();
      return st.valid;
    },
    play() { if (!$('dz-play').disabled) { $('dz-play').click(); return true; } return false; },
    refreshList: loadList,
    openId: id => load(id, false),
    focusForm() { $('dz-form').scrollIntoView({ block: 'start', behavior: REDUCE.matches ? 'auto' : 'smooth' }); $('dz-name').focus({ preventScroll: true }); },
  };

  // ---------- start up ----------
  window.addEventListener('hashchange', () => { if (location.hash === '#design') ring.resize(); });
  (async function init() {
    const saved = window.prefs.get('design.form', null);
    syncFamily();
    try {
      const out = await loadList();
      if (saved && saved.concept) {                                    // after the list: a stud or draw game needs the rankings it brings
        st.nameTouched = Boolean(saved.nameTouched);
        write(saved.concept, true);
        $('dz-notes').value = saved.notes || '';
        if (saved.hands) $('dz-hands').value = saved.hands;
      }
      fillPresets(out.presets);
      fillSeats(saved ? Number(saved.seat) || 0 : 0);
      syncPresets();
    } catch (e) {
      setState(e.message, 'bad');
      $('dz-list-status').textContent = e.message;
      return;
    }
    st.lastRead = JSON.stringify(read());
    check();
  })();

  // The bots of a Design play table can be set like those of a full table: select a seat on the table (seatui.js).
  if (window.SeatUI) {
    SeatUI.attach({
      canvas: $('dz-ring'), name: 'Seats at the Design play table',
      token: () => (st.play && st.play.token) || null,
      count: () => (st.play && st.play.frame ? st.play.frame.players.length : 0),
      seatsOf: layout => layout.seats.map(s => ({ seat: s.seat, hero: st.play && st.play.view ? s.name === st.play.view.hero : false, rect: s.plate,
        text: `Seat ${s.seat + 1}, ${s.label.replace(' · ', ', ')}, ${Math.round(s.stack)} chips` })),
      subscribe: fn => { ring.onLayout = fn; },
      select: seat => { ring.selected = seat; ring.draw(); },
      tuned: (seat, out) => {
        for (const [s, v] of Object.entries(out.seats || {})) ring.labels[Number(s)] = v.label;
        ring.draw();
      },
      moved: () => {},
    });
  }
})();
