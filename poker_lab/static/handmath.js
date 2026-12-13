'use strict';
/* Decision maths for the Hands tab: a panel that follows the replay and a list of every decision.
   Pot odds and equity arithmetic only. It is not a solver result and it never says what is best. */
(function () {
  const money = n => Number(n).toLocaleString('en-US');
  const pct = n => `${+Number(n).toFixed(1)}%`;
  const state = { out: null, seek: null, practice: false, rows: [] };
  const panel = $('hand-math'), review = $('hand-review');

  const ACTION = {
    fold: () => 'folds', check: () => 'checks', call: d => `calls ${money(d.amount)}`,
    bet: d => `bets ${money(d.amount)}`, raise: d => `raises to ${money(d.amount)}`,
    'all-in': d => `goes all in for ${money(d.amount)}`,
    'bring-in': d => `brings it in for ${money(d.amount)}`,
    draw: d => (d.amount ? `draws ${d.amount}` : 'stands pat'),
  };
  const actionText = d => (ACTION[d.action] || (() => d.action))(d);
  const FLAGS = { paid: ['Paid too much on the numbers', 'paid'], 'folded-ahead': ['Folded with the odds', 'ahead'] };
  const BASIS = { known: 'vs hands held', random: 'vs random hands', visible: 'vs the up cards showing' };
  const margin = n => (98 / Math.sqrt(n)).toFixed(1);

  function chip(flag, basis) {
    const [label, kind] = FLAGS[flag];
    return el('span', basis ? `${label} · ${BASIS[basis]}` : label, `hr-chip ${kind}`);
  }

  function tile(label, value, note) {
    const box = el('div', undefined, 'hm-tile');
    box.append(el('span', label, 'hm-label'), el('strong', value, 'hm-value'));
    if (note) box.append(el('span', note, 'hm-note'));
    return box;
  }

  function tilesFor(d) {
    const out = [];
    const betting = ['bet', 'raise', 'all-in'].includes(d.action);
    const equity = d.basis === 'known' ? d.equity_known : d.basis === 'random' ? d.equity_random : d.basis === 'visible' ? d.equity_visible : null;
    if (!betting) out.push(tile('To call', d.to_call ? money(d.to_call) : 'Nothing'));
    if (!betting && d.pot_odds != null) out.push(tile('Pot odds', pct(d.pot_odds), 'needs this to break even'));
    if (equity == null) out.push(tile('Equity', d.no_equity ? 'Not worked out' : 'Not known', d.no_equity ? 'cards can still change' : 'cards not all known'));
    else if (d.basis === 'known') out.push(tile('Equity', `${d.equity_known_exact ? '' : '~'}${pct(equity)}`, 'vs hands held'));
    else out.push(tile('Equity', `~${pct(equity)}`, d.basis === 'visible' ? 'vs the up cards showing' : 'vs random hands'));
    out.push(tile('Stack-to-pot', d.spr == null ? 'n/a' : String(d.spr), `${money(d.stack)} behind`));
    if (d.action === 'call' && d.call_ev != null) out.push(tile('Call, in chips', `${d.call_ev > 0 ? '+' : d.call_ev < 0 ? '−' : ''}${money(Math.abs(Math.round(d.call_ev)))}`, 'showdown value only'));
    if (betting) {
      if (d.size_pct != null) out.push(tile('Bet size', `${d.size_pct}% of pot`, d.action === 'raise' || d.to_call ? 'raise, vs pot after calling' : undefined));
      out.push(tile('Bluff break-even', pct(d.bluff_breakeven), 'folds a pure bluff needs'));
      out.push(tile('Defend at least', pct(d.defend), 'to stop a pure bluff profiting'));
    }
    return out;
  }

  function basisLine(d) {
    const parts = [];
    if (d.no_equity) parts.push(d.no_equity);
    if (d.equity_visible != null) {
      parts.push(`Equity is against the other players' up cards as they show: their face-down cards are dealt at random from the cards you cannot see, and the streets to come are dealt too, sampled ${d.equity_visible_samples} times against ${d.equity_visible_opponents} opponent${d.equity_visible_opponents === 1 ? '' : 's'}, about ±${margin(d.equity_visible_samples)} points at worst. It is not hindsight: it does not use the hands actually held.`);
    }
    if (d.equity_known != null) {
      parts.push(d.equity_known_exact ? 'Equity is against the hands actually held, every remaining board counted. That is hindsight.'
        : 'Equity is against the hands actually held (hindsight), about, from sampled boards.');
    }
    if (d.equity_random != null) {
      const sample = `sampled from ${d.equity_random_samples} boards against ${d.equity_random_opponents} random hand${d.equity_random_opponents === 1 ? '' : 's'}, about ±${margin(d.equity_random_samples)} points at worst`;
      parts.push(d.basis === 'random' ? `Equity is against random hands, ${sample}.` : `Against random hands it is about ${pct(d.equity_random)}, ${sample}.`);
    }
    return parts.join(' ');
  }

  function row(entry) {
    const item = el('li');
    const b = el('button', undefined, 'hr-row');
    b.type = 'button';
    b.dataset.frame = entry.frame;
    b.title = entry.verdict;
    const key = entry.note ? entry.note : entry.pot_odds != null
      ? `needs ${pct(entry.pot_odds)}${entry.equity != null ? `, has ${entry.basis !== 'known' ? '~' : ''}${pct(entry.equity)}` : ''}`
      : entry.equity != null ? `${entry.basis !== 'known' ? '~' : ''}${pct(entry.equity)} equity` : '';
    b.append(el('span', entry.street, 'hr-street'), el('strong', entry.player, 'hr-player'),
      el('span', actionText(entry), 'hr-action'), el('span', key, 'hr-key'));
    if (entry.flag && FLAGS[entry.flag]) b.append(chip(entry.flag, entry.basis)); else b.append(el('span', undefined, 'hr-slot'));
    b.onclick = () => state.seek && state.seek(entry.frame);
    item.append(b);
    return item;
  }

  function sync() {
    panel.hidden = state.practice || !state.out;
    review.hidden = state.practice || !state.rows.length;
  }

  // Called with each replay result: builds the review list.
  function load(out, seek) {
    state.out = out; state.seek = seek;
    state.rows = out.review || [];
    drawSetup(out);
    $('hr-list').replaceChildren(...state.rows.map(row));
    sync();
  }

  // Called on every step of the replay.
  function show(step) {
    if (!state.out) return;
    const frames = state.out.frames;
    const mine = ++draw.token;
    drawBox.hidden = true;
    drawBox.replaceChildren();
    beatsHost.hidden = true;
    beatsHost.replaceChildren();
    let at = step;
    while (at >= 0 && !frames[at].decision) at -= 1;
    const current = at === step;
    const d = at >= 0 ? frames[at].decision : null;
    panel.classList.toggle('dim', !current);
    $('hm-tiles').replaceChildren();
    for (const b of $('hr-list').querySelectorAll('.hr-row')) {
      if (Number(b.dataset.frame) === step) b.setAttribute('aria-current', 'step'); else b.removeAttribute('aria-current');
    }
    const actor = $('hm-actor');
    actor.replaceChildren();
    if (frames[step].drawfinal) { showFinal(frames[step].drawfinal); return; }
    const here = frames[step].drawmath;
    if (here && here.kind === 'draw') { showDraw(frames[step], step, mine); return; }
    if (!d) {
      actor.textContent = 'No decision on this step';
      $('hm-verdict').textContent = 'Step to a player’s action to see the pot odds and equity arithmetic for that spot.';
      $('hm-basis').textContent = '';
      return;
    }
    const name = state.out.record.players[frames[at].actor].name;
    actor.append(el('strong', name), ` · ${d.street} · ${actionText(d)}`);
    if (!current) actor.append(el('span', ' No decision on this step. Showing the last one.', 'hm-stale'));
    if (d.flag) actor.append(chip(d.flag, d.basis));
    $('hm-tiles').replaceChildren(...tilesFor(d));
    $('hm-verdict').textContent = d.verdict;
    $('hm-basis').textContent = basisLine(d);
    showBeats(frames[at]);
    if (current && frames[at].drawmath) showBet(frames[at], d, mine);
  }


  // ----- "What beats you": the count of hands ahead of the actor's cards on that frame's board (beats.js, /api/beats). Replays have
  // every hand on record; only the actor's own cards and the board are sent. Games it does not cover (and unknown cards) show nothing.
  const beatsHost = $('hm-beats');

  function showBeats(frame) {
    const mine = frame.players[frame.actor];
    if (!window.Beats || !mine || !Array.isArray(mine.cards) || !mine.cards.length || !mine.cards.every(Boolean)) return;
    const block = Beats.block({ game: state.out.record.variant, hole: mine.cards, board: frame.board, who: mine.name, prefix: 'hm-beats-block' });
    if (!block) return;
    beatsHost.hidden = false;
    beatsHost.replaceChildren(block);
  }

  // ----- draw games: the hand named, the options for a draw, the simulated showdown (built in drawui.js from /api/drawmath) -----
  const draw = { token: 0, game: null, text: null };
  const drawBox = $('hm-draw');

  function drawSetup(out) {
    const isDraw = Boolean(out.draw_maths);
    draw.game = isDraw ? out.draw_maths : null;
    const row = panel.closest('.ring-row');
    if (row) row.classList.toggle('hm-wide', isDraw);
    const line = panel.querySelector('.hm-disclaimer');
    if (line) {
      if (draw.text === null) draw.text = line.textContent;
      line.textContent = isDraw ? 'Pot odds arithmetic for this spot, with Draw maths below. Not a solver result: nobody has solved this game, and these numbers ignore future betting and the cards the others hold.' : draw.text;
    }
  }

  function box() {
    drawBox.hidden = false;
    drawBox.append(el('h4', 'Draw maths', 'hm-draw-title'));
  }

  function showFinal(finals) {
    const D = window.DrawUI;
    $('hm-actor').append(el('strong', 'Showdown'), ' · the final cards');
    $('hm-tiles').replaceChildren();
    $('hm-verdict').textContent = '';
    $('hm-basis').textContent = '';
    panel.classList.remove('dim');
    box();
    for (const f of finals) drawBox.append(D.handBlock(f.ctx, `${f.name}’s final hand:`, draw.game.explain));
  }

  function showDraw(frame, step, mine) {
    const ctx = frame.drawmath, name = state.out.record.players[frame.actor].name, D = window.DrawUI;
    $('hm-actor').append(el('strong', name), ` · ${frame.street} · ${ctx.taken && ctx.taken.length ? `draws ${ctx.taken.length}, throwing ${D.cards(ctx.taken)}` : 'stands pat'}`);
    $('hm-tiles').replaceChildren();
    const row = state.rows.find(r => r.frame === step);
    $('hm-verdict').textContent = row ? row.verdict : '';
    $('hm-basis').textContent = '';
    panel.classList.remove('dim');
    box();
    drawBox.append(D.handBlock(ctx, `${name}’s hand:`, draw.game.explain));
    D.fillOptions(drawBox, ctx, () => mine === draw.token);
  }

  function showBet(frame, d, mine) {
    const ctx = frame.drawmath, name = state.out.record.players[frame.actor].name, D = window.DrawUI;
    box();
    drawBox.append(D.handBlock(ctx, `${name}’s hand:`, draw.game.explain));
    D.fillShowdown(drawBox, ctx, () => mine === draw.token, first => {
      const tile = [...$('hm-tiles').querySelectorAll('.hm-tile')].find(t => t.firstChild.textContent === 'Equity');
      if (tile && d.basis !== 'known') {
        tile.querySelector('.hm-value').textContent = `~${(first.share * 100).toFixed(1)}%`;
        tile.querySelector('.hm-note').textContent = `${ctx.draws_left > 0 ? 'if you stand pat, ' : ''}simulated vs ${first.opponents} rival${first.opponents === 1 ? '' : 's'}`;
      }
    });
  }

  function hide(on) { state.practice = Boolean(on); sync(); }

  window.HandMath = { load, show, hide };
})();
