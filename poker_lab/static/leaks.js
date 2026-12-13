'use strict';
/* Leak finder (Hands tab): the Decision maths added up over every saved hand for one player name.
   Pot-odds and equity arithmetic only, "on the numbers". Never a solver result, never "best" or "mistake". */
(function () {
  const money = n => Number(n).toLocaleString('en-US');
  const THIN = 20;
  const panel = $('leaks'), body = $('lk-body'), status = $('lk-status'), pick = $('lk-player'), opener = $('leaks-open');
  const state = { open: false, ticket: 0, data: null, source: window.prefs.get('leaks.source', 'library'), session: '' };
  if (!['library', 'played', 'both'].includes(state.source)) state.source = 'library';
  const showFolded = () => Boolean(window.prefs.get('played.showFolded', false));
  const BASIS = { known: 'vs hands held', random: 'vs random hands', visible: 'vs the up cards showing' };
  const FLAG = { paid: 'Paid too much on the numbers', 'folded-ahead': 'Folded with the odds' };
  const DID = { fold: 'Folded', call: 'Called', check: 'Checked', bet: 'Bet', raise: 'Raised', 'all-in': 'Went all in' };
  const times = n => (n === 1 ? 'once' : `${n} times`);
  const pct = n => `${+Number(n).toFixed(1)}%`;
  const thinWords = 'too few hands to read much into this';

  function tile(label, value, note) {
    const box = el('div', undefined, 'hm-tile');
    box.append(el('span', label, 'hm-label'), el('strong', value, 'hm-value'));
    if (note) box.append(el('span', note, 'hm-note'));
    return box;
  }

  function basisLine(block, noun) {
    const parts = ['known', 'random', 'visible'].filter(b => block.by_basis[b] && block.by_basis[b].decisions > 0)
      .map(b => `${BASIS[b]}: ${block.by_basis[b].count} of ${block.by_basis[b].decisions}`);
    const out = [];
    if (parts.length) out.push(parts.join('; ') + '.');
    if (block.unrated) out.push(`${block.unrated} ${noun}${block.unrated === 1 ? ' has' : 's have'} no equity figure because the cards were not all known, so ${block.unrated === 1 ? 'it is' : 'they are'} not flagged.`);
    return out.join(' ');
  }

  function headline(title, sentence, block, extra, noun, count) {
    const box = el('div', undefined, 'lk-headline');
    box.append(el('h3', title), el('p', sentence, 'lk-sentence'));
    const detail = [basisLine(block, noun), extra].filter(Boolean).join(' ');
    if (detail) box.append(el('p', detail, 'fine'));
    box.append(el('p', `Sample: ${count} ${noun}${count === 1 ? '' : 's'}.${count < THIN ? ' ' + thinWords[0].toUpperCase() + thinWords.slice(1) + '.' : ''}`, count < THIN ? 'fine lk-thin' : 'fine'));
    return box;
  }

  function bars(buckets, kind) {
    const list = el('ul', undefined, 'lk-bars');
    for (const b of buckets) {
      const paid = kind === 'paid';
      const num = paid ? b.paid : b.folded_ahead, den = paid ? b.calls : b.folds, rate = paid ? b.paid_rate : b.ahead_rate;
      const thin = den < THIN;
      const item = el('li', undefined, thin ? 'lk-bar thin' : 'lk-bar');
      const bar = el('progress');
      bar.max = 100; bar.value = rate || 0;
      bar.setAttribute('aria-label', `${b.label}: ${den ? `${num} of ${den}` : 'no decisions'}`);
      item.append(el('span', b.label, 'lk-label'), bar,
        el('span', den ? `${pct(rate)} · ${num} of ${den}` : 'none', 'lk-num'), el('span', `n = ${den}`, 'lk-n'));
      if (thin && den) item.append(el('span', thinWords, 'lk-few'));
      list.append(item);
    }
    return list;
  }

  function breakdown(title, buckets) {
    const box = el('div', undefined, 'lk-break');
    const cols = el('div', undefined, 'lk-cols');
    const a = el('div'), b = el('div');
    a.append(el('h4', 'Calls that paid too much, per call'), bars(buckets, 'paid'));
    b.append(el('h4', 'Folds with the odds, per fold facing a bet'), bars(buckets, 'ahead'));
    cols.append(a, b);
    box.append(el('h3', title), cols);
    return box;
  }

  function worstRow(w) {
    const item = el('li');
    const b = el('button', undefined, 'lk-worst-row');
    b.type = 'button';
    b.title = w.verdict;
    const top = el('span', undefined, 'lk-worst-top');
    top.append(el('strong', w.title), el('span', `${w.street} · ${DID[w.action] || w.action} · step ${w.frame + 1}`, 'lk-worst-where'));
    const numbers = `needed ${pct(w.pot_odds)}, had ${w.basis !== 'known' ? '~' : ''}${pct(w.equity)} (${BASIS[w.basis]})`;
    const chip = el('span', `${FLAG[w.flag]} · ${BASIS[w.basis]}`, `hr-chip ${w.flag === 'paid' ? 'paid' : 'ahead'}`);
    b.append(top, el('span', numbers, 'lk-worst-nums'), chip, el('span', w.verdict, 'lk-worst-verdict'));
    b.onclick = () => { if (!window.HandsUI) return; if (w.played) HandsUI.openPlayed(w.played.session, w.played.id, w.frame, showFolded()); else HandsUI.openAt(w.hand_id, w.frame); };
    item.append(b);
    return item;
  }

  function render(data) {
    const r = data.report, t = r.totals;
    body.replaceChildren();
    if (!t.decisions) {
      const empty = el('div', undefined, 'lk-empty');
      empty.append(el('p', data.players.length ? `No usable decisions for ${r.player} yet.` : 'No usable decisions yet.'),
        el('p', state.source === 'played' ? 'Finish a few hands on the Play tab, then come back here.' : 'Save a few hands with your cards filled in, then come back here.'));
      body.append(empty);
      skipped(r);
      return;
    }
    const tiles = el('div', undefined, 'lk-tiles');
    const net = t.net_hands
      ? tile('Net result', `${t.net_chips > 0 ? '+' : t.net_chips < 0 ? '−' : ''}${money(Math.abs(t.net_chips))}`,
        `${t.net_bb > 0 ? '+' : t.net_bb < 0 ? '−' : ''}${Math.abs(t.net_bb)} big blinds, ${t.net_hands} of ${t.hands} hands with a known result`)
      : tile('Net result', 'Not known', 'no finished hands');
    tiles.append(tile('Hands', money(t.hands)), tile('Decisions', money(t.decisions)), tile('Calls', money(t.calls)),
      tile('Folds facing a bet', money(t.folds_facing_bet)), tile('Bets and raises', money(t.bets_raises)), net);
    body.append(tiles);

    const name = r.player, f = r.flags;
    const paidSentence = t.calls
      ? `${name} called ${times(t.calls)}; ${f.paid.count} of those paid more than the hand's equity justified on the numbers${f.paid.rate != null ? ` (${pct(f.paid.rate)} of calls)` : ''}.`
      : `${name} made no calls facing a bet in these hands.`;
    const cost = f.paid.count ? `Those calls show a combined loss of about ${money(Math.round(f.paid.cost))} chips on the numbers (showdown value only, no future betting).` : '';
    const aheadSentence = t.folds_facing_bet
      ? `${name} folded ${times(t.folds_facing_bet)} facing a bet; ${f.folded_ahead.count} of those gave up more equity than the pot odds asked for, on the numbers${f.folded_ahead.rate != null ? ` (${pct(f.folded_ahead.rate)} of folds)` : ''}.`
      : `${name} did not fold to a bet in these hands.`;
    const heads = el('div', undefined, 'lk-heads');
    heads.append(headline('Calls', paidSentence, f.paid, cost, 'call', t.calls),
      headline('Folds', aheadSentence, f.folded_ahead, '', 'fold', t.folds_facing_bet));
    body.append(heads);
    body.append(el('p', 'A call is flagged when the hand had equity more than 5 points under the pot odds it needed; a fold is flagged when it gave up equity more than 5 points over the pot odds. Equity is arithmetic on one basis or the other, as labelled, and ignores what happens on later streets.', 'fine'));

    const sv = state.data && state.data.solved;
    if (sv && sv.hands) {
      body.append(el('p', `Solved hands only: on ${sv.hands} ${sv.hands === 1 ? 'hand' : 'hands'} you solved with "Solve this hand", ${name} gave up about ${sv.bb} big blinds across ${sv.decisions} ${sv.decisions === 1 ? 'decision' : 'decisions'} compared with the best action on the ranges you set (accuracy: within ${sv.worst_exploitability_pct}% of the pot at worst). The ranges are assumptions. Change them and the answer changes. Hands you have not solved are not counted.`, 'fine'));
    }

    const b = r.breakdowns;
    const groups = el('div', undefined, 'lk-groups');
    groups.append(breakdown('By street', b.street), breakdown('By bet size faced, as a share of the pot', b.bet_size),
      breakdown('By stack depth, in big blinds', b.stack_depth), breakdown('By position', b.position), breakdown('By game', b.game),
      ...(b.time_pressure ? [breakdown('By time pressure (chess clock): how much time was on your clock', b.time_pressure)] : []));
    body.append(groups);

    const worst = el('div', undefined, 'lk-worst');
    worst.append(el('h3', 'Largest gaps between equity and pot odds'));
    if (r.worst.length) {
      worst.append(el('p', `The ${r.worst.length === 1 ? 'one flagged decision' : `${r.worst.length} flagged decisions`} with the widest gap. Choose one to open that hand at that step.`, 'fine'),
        el('ol', undefined, 'lk-worst-list'));
      worst.lastChild.append(...r.worst.map(worstRow));
    } else {
      worst.append(el('p', 'No decision was flagged on the numbers.', 'fine'));
    }
    body.append(worst);

    const agg = el('div', undefined, 'lk-agg');
    agg.append(el('h3', 'Aggression by street'), el('p', 'Bets and raises as a share of the decisions that were not folds. This needs no equity figures.', 'fine'));
    const list = el('ul', undefined, 'lk-bars');
    for (const a of r.aggression) {
      const thin = a.non_fold < THIN;
      const item = el('li', undefined, thin ? 'lk-bar thin' : 'lk-bar');
      const bar = el('progress');
      bar.max = 100; bar.value = a.share || 0;
      bar.setAttribute('aria-label', `${a.street}: ${a.non_fold ? `${a.bets_raises} of ${a.non_fold}` : 'no decisions'}`);
      item.append(el('span', a.street, 'lk-label'), bar, el('span', a.non_fold ? `${pct(a.share)} · ${a.bets_raises} of ${a.non_fold}` : 'none', 'lk-num'), el('span', `n = ${a.non_fold}`, 'lk-n'));
      if (thin && a.non_fold) item.append(el('span', thinWords, 'lk-few'));
      list.append(item);
    }
    agg.append(list);
    body.append(agg);
    skipped(r);
  }

  function skipped(r) {
    if (!r.skipped.length) return;
    const box = el('details', undefined, 'lk-skipped');
    box.append(el('summary', `${r.skipped.length} saved hand${r.skipped.length === 1 ? ' was' : 's were'} left out`),
      el('p', 'These could not be replayed, so none of their decisions are counted.', 'fine'));
    const list = el('ul');
    for (const s of r.skipped) list.append(el('li', `${s.id}: ${s.reason}`));
    box.append(list);
    body.append(box);
  }

  function fillPicker(data) {
    pick.replaceChildren(...data.players.map(p => new Option(`${p.name} (${p.hands} ${p.hands === 1 ? 'hand' : 'hands'})`, p.name)));
    pick.disabled = !data.players.length;
    if (data.report.player != null) pick.value = data.report.player;
  }

  function fillSources(data) {
    $('lk-source').value = state.source;
    $('lk-session-box').hidden = state.source === 'library';
    const sessions = data.sessions || [];
    $('lk-session').replaceChildren(new Option('All sessions', ''), ...sessions.map(s => new Option(`${s.name} · ${s.hands} hand${s.hands === 1 ? '' : 's'}`, s.id)));
    $('lk-session').value = sessions.some(s => s.id === state.session) ? state.session : '';
    if ($('lk-session').value !== state.session) state.session = $('lk-session').value;
  }

  async function load(player) {
    const ticket = ++state.ticket;
    status.textContent = 'Working through your saved hands. The first time can take a few seconds per hand.';
    status.classList.remove('error');
    try {
      const extra = { source: state.source, show_folded: showFolded(), include_cards_up: Boolean(document.getElementById('pl-study') && document.getElementById('pl-study').checked), ...(state.session ? { session: state.session } : {}) };
      let data = await api('hands/leaks', player ? { player, ...extra } : extra);
      if (player && !data.players.some(p => p.name === player)) data = await api('hands/leaks', extra);   // a remembered name no longer in the hands
      if (ticket !== state.ticket || !state.open) return;
      state.data = data;
      fillPicker(data);
      fillSources(data);
      render(data);
      const noun = state.source === 'library' ? 'saved' : state.source === 'played' ? 'played' : 'saved and played';
      status.textContent = data.players.length ? `Showing ${data.report.player}: ${data.report.totals.hands} ${noun} ${data.report.totals.hands === 1 ? 'hand' : 'hands'}.` : '';
    } catch (e) {
      if (ticket !== state.ticket) return;
      body.replaceChildren();
      status.textContent = e.message;
      status.classList.add('error');
    }
  }

  function open() {
    state.open = true;
    panel.hidden = false;
    opener.setAttribute('aria-expanded', 'true');
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    $('lk-back').textContent = window.HandsUI && HandsUI.hasHand() ? '← Back to the hand' : 'Close';
    $('lk-title').focus({ preventScroll: true });
    panel.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    load(window.prefs.get('leaks.player', ''));
  }
  function close() {
    state.open = false; state.ticket += 1;
    panel.hidden = true;
    opener.setAttribute('aria-expanded', 'false');
  }

  opener.onclick = open;
  $('lk-back').onclick = () => {
    close();
    if (!(window.HandsUI && HandsUI.resume()) && window.HandsUI) HandsUI.syncEmpty();
    opener.focus();
  };
  pick.onchange = () => { window.prefs.set('leaks.player', pick.value); load(pick.value); };
  // Where the hands come from. Choosing Played starts from the name the person plays under.
  $('lk-source').onchange = () => {
    state.source = $('lk-source').value;
    window.prefs.set('leaks.source', state.source);
    load(state.source === 'played' ? '' : window.prefs.get('leaks.player', ''));
  };
  $('lk-session').onchange = () => { state.session = $('lk-session').value; load(pick.value); };
  $('hand-editor').addEventListener('toggle', () => { if ($('hand-editor').open && state.open) { close(); HandsUI.syncEmpty(); } });

  window.Leaks = { open, close, isOpen: () => state.open };
})();
