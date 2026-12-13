'use strict';
/* Study coach (docs/STUDY_COACH_SPEC.md): "Areas to work on", a hand walk-through and a study plan, on the My HUD page. Every figure comes from /api/coach/*,
   which compares the stored decisions with named yardsticks the site already computes. This file only lays it out: text is set with textContent only,
   nothing is rated, and each item carries its yardstick, its number of opportunities and its confidence. */
(function () {
  const $ = id => document.getElementById(id);
  const host = $('hud-coach-body');
  if (!host || !$('hud')) return;
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const S = { out: null, key: '', game: '', busy: false, run: 0, walk: null, worth: null, filter: false, msg: '', claude: null, preview: null, note: null, sending: false };
  const pct = v => (v === null || v === undefined ? 'n/a' : `${Math.round(v * 10) / 10}%`);
  const button = (text, onclick, cls, label) => { const b = mk('button', text, cls || 'secondary small'); b.type = 'button'; b.onclick = onclick; if (label) b.setAttribute('aria-label', label); return b; };
  const say = (text, bad) => { S.msg = text || ''; const m = $('coach-msg'); if (m) { m.textContent = S.msg; m.classList.toggle('error', Boolean(bad)); } };

  const request = () => {
    const range = prefs.get('hud.range', '7d');
    const body = { range };
    if (range === 'custom') { body.from = $('hud-from').value; body.to = $('hud-to').value; }
    if (S.game) body.game = S.game;
    return body;
  };

  // ---------------------------------------------------------------- loading: the page asks again while hands are still being worked out
  async function load() {
    const body = request();
    if (body.range === 'custom' && (!body.from || !body.to)) return;
    const key = JSON.stringify(body);
    const run = ++S.run;
    S.key = key;
    S.busy = true;
    try {
      for (;;) {
        const out = await api('coach/findings', body);
        if (run !== S.run) return;
        S.out = out;
        render();
        if (!out.pending && !out.previous_pending) break;
        say(`Working out the Decision maths of ${out.pending + out.previous_pending} more hand${out.pending + out.previous_pending === 1 ? '' : 's'}. This page updates when it is done.`);
        await new Promise(r => setTimeout(r, 50));
      }
      say('');
      loadWorth(body);
      loadNote(body);
    } catch (e) { if (run === S.run) say(e.message, true); } finally { if (run === S.run) S.busy = false; }
  }

  async function loadWorth(body) {
    try {
      const w = await api('coach/worth', body);
      if (S.key !== JSON.stringify(body)) return;
      S.worth = w;
      decorateWorth();
    } catch (e) { /* the chips are an extra: the list itself is unchanged */ }
  }

  // ---------------------------------------------------------------- opening hands
  async function openHand(ex) {
    if (!window.HandsUI) return;
    try {
      await HandsUI.openPlayed(ex.session, ex.id, Number.isInteger(ex.frame) ? ex.frame : 'decision', false);
      location.hash = '#hands';
    } catch (e) { say(e.message, true); }
  }

  function stepControl(f) {
    const step = f.next_step, box = mk('div', undefined, 'coach-step');
    const label = mk('span', 'Next step: ', 'coach-step-label');
    box.append(label);
    if (step.kind === 'review' && step.hands && step.hands.length) box.append(button(step.label, () => openHand(step.hands[0])));
    else if (step.kind === 'drill') {
      box.append(button(step.label, () => { if (window.DrillsUI) DrillsUI.open({ ...step.drill, note: `Setup filled in by the study coach: ${f.title}. Press Start the drill.` }); }));
      if (step.hash) { const a = mk('a', step.hash_label || 'Open the tool'); a.href = step.hash; box.append(' ', a); }
    } else if (step.hash) { const a = mk('a', step.label); a.href = step.hash; box.append(a); }
    else box.append(step.label);
    return box;
  }

  function breakdown(block) {
    const rows = block.buckets.filter(b => b.opportunities);
    if (!rows.length) return null;
    const t = mk('table', undefined, 'hud-table');
    const head = mk('tr');
    ['', 'Differed', 'Of', 'Share', 'Sample'].forEach((h, i) => head.append(mk('th', h, i ? 'num' : '')));
    const th = mk('thead'); th.append(head); t.append(th);
    const tb = mk('tbody');
    for (const b of rows) {
      const tr = mk('tr');
      tr.append(mk('td', b.label), mk('td', String(b.count), 'num'), mk('td', String(b.opportunities), 'num'), mk('td', pct(b.rate), 'num'), mk('td', b.thin ? 'small' : 'ok', 'num'));
      tb.append(tr);
    }
    t.append(tb);
    const wrap = mk('div', undefined, 'hud-wrap'); wrap.append(t);
    const d = mk('details', undefined, 'coach-more'); d.append(mk('summary', block.label), wrap);
    return d;
  }

  function yardstickBox(f) {
    const d = mk('details', undefined, 'coach-more');
    d.append(mk('summary', `The yardstick: ${f.yardstick.name}`), mk('p', f.yardstick.definition, 'fine'), mk('p', 'What it cannot tell you: ' + f.yardstick.limits, 'fine'));
    return d;
  }

  function areaCard(f, rank) {
    const card = mk('article', undefined, 'coach-card'); card.dataset.finding = f.id;
    const head = mk('div', undefined, 'coach-head');
    head.append(mk('h3', `${rank}. ${f.title}`), mk('span', f.confidence.label, 'coach-conf coach-conf-' + f.confidence.key));
    card.append(head, mk('p', f.sentence, 'coach-sentence'));
    card.append(mk('p', `Measured against: ${f.yardstick.name}. ${f.opportunities} opportunit${f.opportunities === 1 ? 'y' : 'ies'}; the share that differed is ${pct(f.rate)}`
      + (f.interval ? ` (95% interval ${pct(f.interval[0])} to ${pct(f.interval[1])}).` : '.') + ` ${f.confidence.text}`, 'fine'));
    if (f.weak_yardstick) card.append(mk('p', 'This yardstick is weak for this kind of decision, so the area is ranked at half weight.', 'fine'));
    if (f.cost) { const c = mk('p', `Cost: ${f.cost.text}. ${f.cost.how}.`, 'fine coach-cost'); card.append(c); }
    else card.append(mk('p', 'No cost figure: this yardstick does not give one.', 'fine'));
    if (f.trend) card.append(mk('p', 'Compared with the previous equal period: ' + f.trend.text, 'fine coach-trend ' + f.trend.arrow));
    else if (f.previous === null) card.append(mk('p', 'No previous period to compare with for this range.', 'fine'));
    if (f.where) card.append(mk('p', f.where, 'fine'));
    for (const n of f.notes || []) card.append(mk('p', n, 'fine'));
    for (const b of f.breakdowns || []) { const d = breakdown(b); if (d) card.append(d); }
    if (f.examples.length) {
      const ul = mk('ul', undefined, 'coach-examples');
      for (const ex of f.examples) { const li = mk('li'); li.append(button('Open', () => openHand(ex), 'secondary small', `Open this hand at the decision: ${ex.note}`), ' ', mk('span', `${ex.game_name}. ${ex.note}`)); ul.append(li); }
      card.append(mk('p', `Examples (${f.examples.length} of ${f.count}):`, 'fine'), ul);
    }
    card.append(stepControl(f), yardstickBox(f));
    return card;
  }

  function judgement(g) {
    const d = mk('details', undefined, 'coach-more'); d.dataset.group = g.id;
    d.append(mk('summary', `${g.title} (${g.n} hands)`), mk('p', g.text, 'fine'));
    if (g.small_note) d.append(mk('p', g.small_note, 'fine'));
    if (g.rows.length) {
      const keys = Object.keys(g.rows[0]).filter(k => k !== 'label');
      const names = { showdowns: 'Showdowns', won: 'Won', rate: 'Won share', hands: 'Hands', vpip: 'VPIP', vpip_hands: 'VPIP hands', result_per_hand_bb: 'Result per hand (bb)' };
      const t = mk('table', undefined, 'hud-table'), head = mk('tr');
      head.append(mk('th', ''));
      keys.forEach(k => head.append(mk('th', names[k] || k, 'num')));
      const th = mk('thead'); th.append(head); t.append(th);
      const tb = mk('tbody');
      for (const r of g.rows) {
        const tr = mk('tr'); tr.append(mk('td', r.label));
        keys.forEach(k => tr.append(mk('td', r[k] === null || r[k] === undefined ? 'n/a' : String(r[k]), 'num')));
        tb.append(tr);
      }
      t.append(tb);
      const wrap = mk('div', undefined, 'hud-wrap'); wrap.append(t); d.append(wrap);
    }
    return d;
  }

  // ---------------------------------------------------------------- the page
  function render() {
    const out = S.out;
    if (!out) return;
    const parts = [];
    parts.push(mk('p', out.rules.honest, 'fine hud-note'));
    const bar = mk('div', undefined, 'hud-bar coach-bar');
    const label = mk('label', 'Game '), sel = mk('select'); sel.id = 'coach-game';
    sel.append(new Option('All games', ''));
    for (const g of out.games) sel.append(new Option(`${g.name} (${g.hands})`, g.game));
    sel.value = S.game;
    sel.onchange = () => { S.game = sel.value; load(); };
    label.append(sel);
    const only = mk('label', undefined, 'coach-only'), cb = mk('input'); cb.type = 'checkbox'; cb.id = 'coach-only'; cb.checked = S.filter;
    cb.onchange = () => { S.filter = cb.checked; decorateWorth(); };
    only.append(cb, ' Worth studying: only hands that illustrate an area to work on');
    bar.append(label, only);
    parts.push(bar, (() => { const m = mk('p', S.msg, 'fine'); m.id = 'coach-msg'; m.setAttribute('role', 'status'); m.setAttribute('aria-live', 'polite'); return m; })());
    parts.push(mk('p', `${out.range.label}: ${out.hands} hand${out.hands === 1 ? '' : 's'} read. Digest ${out.digest} (coach version ${out.version}): the same stored hands always give the same findings.`, 'fine coach-digest'));
    // areas
    const areas = mk('div', undefined, 'coach-areas'); areas.id = 'coach-areas';
    areas.append(mk('h3', 'Areas to work on'));
    if (!out.areas.length) areas.append(mk('p', out.hands ? 'No area stands out against these yardsticks in this range: nothing differed often enough to list. That says little when the hands are few.' : 'No finished hand in this range to look at.', 'fine'));
    out.areas.slice(0, 5).forEach((f, i) => areas.append(areaCard(f, i + 1)));
    if (out.areas.length > 5) {
      const more = mk('details', undefined, 'coach-more'); more.append(mk('summary', `${out.areas.length - 5} more area${out.areas.length - 5 === 1 ? '' : 's'}, lower ranked`));
      out.areas.slice(5).forEach((f, i) => more.append(areaCard(f, i + 6)));
      areas.append(more);
    }
    parts.push(areas);
    // held up
    const held = mk('div', undefined, 'coach-held'); held.id = 'coach-held';
    held.append(mk('h3', 'What held up'));
    if (!out.held.length) held.append(mk('p', 'Nothing yet: it takes at least 5 opportunities on a yardstick to say that play matched it.', 'fine'));
    const hl = mk('ul', undefined, 'coach-list');
    for (const f of out.held) hl.append(mk('li', `${f.title}: ${f.sentence} (${f.confidence.label.toLowerCase()}, ${f.opportunities} opportunities)`));
    held.append(hl);
    parts.push(held);
    // judgement
    const j = mk('div', undefined, 'coach-judge'); j.id = 'coach-judgement';
    j.append(mk('h3', 'For your own judgement'), mk('p', out.rules.judgement, 'fine'));
    out.judgement.forEach(g => j.append(judgement(g)));
    parts.push(j);
    parts.push(planBox(out), walkBox(), claudeBox(), method(out));
    host.replaceChildren(...parts);
    renderWalk();
  }

  function method(out) {
    const d = mk('details', undefined, 'coach-more'); d.id = 'coach-method';
    d.append(mk('summary', 'How this works, and what is left out'), mk('p', out.rules.confidence, 'fine'), mk('p', out.rules.listing, 'fine'));
    const ul = mk('ul', undefined, 'coach-list');
    out.left_out.forEach(t => ul.append(mk('li', t)));
    d.append(mk('p', 'Left out, because the yardstick cannot be applied exactly there:', 'fine'), ul);
    return d;
  }

  // ---------------------------------------------------------------- the study plan
  function planBox(out) {
    const box = mk('div', undefined, 'coach-plan'); box.id = 'coach-plan';
    box.append(mk('h3', 'Study plan for this week'), mk('p', out.plan.rule, 'fine'));
    if (!out.plan.items.length) { box.append(mk('p', out.plan.empty, 'fine')); return box; }
    const ol = mk('ol', undefined, 'coach-list');
    for (const it of out.plan.items) {
      const li = mk('li'); li.dataset.plan = it.id;
      li.append(mk('span', it.text + '. '));
      if (it.step && it.step.kind === 'drill') li.append(button('Open the drill', () => { if (window.DrillsUI) DrillsUI.open({ ...it.step.drill, note: 'Setup filled in by the study coach. Press Start the drill.' }); }), ' ');
      li.append(button('Add as a goal', async e => {
        const b = e.currentTarget; b.disabled = true;
        try { await api('coach/plan-add', { ...request(), items: [it.id], tz: Intl.DateTimeFormat().resolvedOptions().timeZone }); b.textContent = 'Added to Goals'; say(`Added "${it.goal.title}" to your goals.`); if (window.GoalsUI && GoalsUI.changed) GoalsUI.changed(); }
        catch (err) { b.disabled = false; say(err.message, true); }
      }, 'secondary small', `Add as a goal: ${it.text}`));
      ol.append(li);
    }
    box.append(ol);
    return box;
  }

  // ---------------------------------------------------------------- walk me through a hand
  function walkBox() {
    const box = mk('div', undefined, 'coach-walk'); box.id = 'coach-walk';
    box.append(mk('h3', 'Walk me through a hand'));
    const text = mk('p', 'Steps through your decisions in one hand and shows what the stored Decision maths and each yardstick say about each one. Use the left and right arrow keys inside this panel to move between hands on the Worth studying list.', 'fine');
    const start = button(S.walk ? 'Show another hand' : 'Walk me through a hand', () => loadWalk(null), 'secondary small'); start.id = 'coach-walk-start';
    const panel = mk('div', undefined, 'coach-walk-panel'); panel.id = 'coach-walk-panel'; panel.tabIndex = 0; panel.hidden = !S.walk;
    panel.setAttribute('aria-label', 'Hand walk-through');
    panel.onkeydown = e => {
      if (!S.walk) return;
      const go = e.key === 'ArrowRight' ? S.walk.next : e.key === 'ArrowLeft' ? S.walk.previous : undefined;
      if (go) { e.preventDefault(); loadWalk(go); }
    };
    box.append(text, start, panel);
    return box;
  }

  async function loadWalk(ref) {
    try {
      const w = await api('coach/walk', { ...(ref || {}), work_seconds: 60 });
      S.walk = w; renderWalk();
      const b = $('coach-walk-start'); if (b) b.textContent = 'Show another hand';
      const p = $('coach-walk-panel'); if (p) p.focus();
    } catch (e) { say(e.message, true); }
  }

  function renderWalk() {
    const panel = $('coach-walk-panel'), w = S.walk;
    if (!panel || !w) return;
    panel.hidden = false;
    if (!w.hand) { panel.replaceChildren(mk('p', w.text)); return; }
    const parts = [];
    const head = mk('div', undefined, 'coach-walk-head');
    head.append(button('Previous hand', () => loadWalk(w.previous), 'secondary small'), ' ', button('Next hand', () => loadWalk(w.next), 'secondary small'), ' ',
      button('Open the replay', () => openHand({ session: w.hand.session, id: w.hand.id, frame: 'decision' }), 'secondary small'));
    head.children[0].disabled = !w.previous; head.children[2].disabled = !w.next;
    parts.push(mk('p', `${w.hand.game_name}, ${w.hand.played_at.replace('T', ' ').slice(0, 16)}${w.hand.in_worth_list ? ` (hand ${w.index + 1} of ${w.order.length} on the Worth studying list)` : ' (not on the Worth studying list)'}`, 'coach-walk-title'), head, mk('p', w.text, 'fine'));
    if (!w.steps.length) parts.push(mk('p', 'No decision of yours in this hand has stored Decision maths.', 'fine'));
    const ol = mk('ol', undefined, 'coach-steps');
    for (const s of w.steps) {
      const li = mk('li', undefined, 'coach-stepitem'); li.dataset.frame = String(s.frame);
      li.append(mk('strong', `${s.street}: you ${s.action}${s.faced ? ` facing ${s.to_call}` : ''}`));
      if (s.equity !== null && s.equity !== undefined) li.append(mk('p', (s.pot_odds !== null && s.pot_odds !== undefined ? `Price ${s.pot_odds}%. ` : '') + `Equity about ${s.equity}% ${s.basis_text || ''}`
        + (s.margin_points ? ` (a difference counts only beyond ${s.margin_points} points)` : '') + '.', 'fine'));
      if (s.verdict) li.append(mk('p', s.verdict, 'fine'));
      if (!s.yardsticks.length) li.append(mk('p', 'No yardstick compares with this decision (see what is left out under How this works).', 'fine'));
      for (const y of s.yardsticks) li.append(mk('p', `${y.differs ? 'Differs from' : 'Matches'} ${y.yardstick}: ${y.note}.`, 'fine coach-y ' + (y.differs ? 'differs' : 'matches')));
      li.append(button('Open at this decision', () => openHand({ session: w.hand.session, id: w.hand.id, frame: s.frame }), 'secondary small'));
      ol.append(li);
    }
    parts.push(ol);
    if (w.journal && w.journal.length) {                                      // your own words about this hand, shown back to you here only
      const box = mk('div', undefined, 'coach-journal'); box.id = 'coach-journal';
      box.append(mk('h4', 'Your journal on this hand'));
      for (const e of w.journal) {
        const row = mk('p', undefined, 'fine coach-journal-item');
        row.append(mk('strong', e.kind_name), document.createTextNode(`${e.step === null ? ', the whole hand' : `, ${e.label || `step ${e.step + 1}`}`}${e.text ? ': ' : ''}`));
        if (e.text) row.append(mk('span', e.text, 'coach-journal-text'));
        box.append(row);
      }
      parts.push(box);
    }
    for (const y of w.hand_notes) parts.push(mk('p', `${y.differs ? 'Differs from' : 'Matches'} ${y.yardstick}: ${y.note}.`, 'fine coach-y ' + (y.differs ? 'differs' : 'matches')));
    panel.replaceChildren(...parts);
  }

  // ---------------------------------------------------------------- the optional Claude write-up: one click shows what would be sent, a second click sends it
  async function loadNote(body) {
    try {
      if (!S.claude) S.claude = (await api('coach/status', {})).claude;
      const n = await api('coach/note', body);
      if (S.key !== JSON.stringify(body)) return;
      S.note = n.note;
      S.preview = null;
      renderClaude();
    } catch (e) { /* the write-up is an extra */ }
  }

  function claudeBox() {
    const box = mk('div', undefined, 'coach-claude'); box.id = 'coach-claude';
    box.append(mk('h3', 'Have Claude write this up'));
    const inner = mk('div'); inner.id = 'coach-claude-body';
    box.append(inner);
    setTimeout(renderClaude, 0);
    return box;
  }

  function noteView(n) {
    const box = mk('div', undefined, 'coach-note'); box.id = 'coach-note';
    box.append(mk('p', n.label, 'fine coach-note-label'));
    if (n.stale) box.append(mk('p', 'The findings have changed since this was written, so it may no longer match them.', 'fine coach-stale'));
    for (const w of n.warnings) box.append(mk('p', 'Check this: ' + w, 'fine coach-warn'));
    for (const para of n.text.split(/\n{2,}/)) box.append(mk('p', para.trim(), 'coach-note-text'));
    box.append(button('Delete this write-up', async () => {
      try { await api('coach/note-delete', request()); S.note = null; renderClaude(); say('The write-up was deleted.'); } catch (e) { say(e.message, true); }
    }));
    return box;
  }

  function renderClaude() {
    const holder = $('coach-claude-body');
    if (!holder) return;
    const parts = [];
    if (S.note) parts.push(noteView(S.note));
    const st = S.claude;
    if (!st) { holder.replaceChildren(...parts); return; }
    if (!st.available) {
      parts.push(mk('p', 'This is optional and off: no Claude API key is set on this computer or site. ' + (st.setup || ''), 'fine'));
    } else if (!S.preview) {
      parts.push(mk('p', 'Optional. Nothing is sent until you press the button below and then confirm what would be sent. A write-up costs money on the account the key belongs to.', 'fine'));
      parts.push(button(S.note ? 'Write it up again' : 'Have Claude write this up', previewClaude, 'secondary small'));
    } else {
      const p = S.preview, card = mk('div', undefined, 'coach-preview'); card.id = 'coach-preview';
      card.append(mk('p', p.sends, 'fine'), mk('p', p.cost_text, 'fine coach-cost'));
      if (p.allowance) card.append(mk('p', `${p.allowance.counts_as} Left today: ${p.allowance.remaining_today}. Left this month: ${p.allowance.remaining_month}.`, 'fine'));
      const d = mk('details', undefined, 'coach-more'); d.open = true;
      const pre = mk('pre', p.payload_text, 'coach-pre'); pre.tabIndex = 0;
      d.append(mk('summary', `Exactly what will be sent (about ${p.input_tokens_estimate} input tokens)`), pre);
      const told = mk('details', undefined, 'coach-more'); told.append(mk('summary', 'What Claude is told to do'), mk('p', p.system, 'fine'));
      card.append(d, told);
      if (!p.available) card.append(mk('p', p.setup || 'This cannot be sent right now.', 'fine'));
      else {
        const go = button('Send to Claude (costs money)', sendClaude, 'small'); go.id = 'coach-send'; go.disabled = S.sending;
        card.append(go, ' ');
      }
      card.append(button('Cancel, send nothing', () => { S.preview = null; renderClaude(); }, 'secondary small'));
      parts.push(card);
    }
    holder.replaceChildren(...parts);
  }

  async function previewClaude() {
    try { S.preview = await api('coach/preview', request()); renderClaude(); } catch (e) { say(e.message, true); }
  }

  async function sendClaude() {
    if (!S.preview || S.sending) return;
    S.sending = true; renderClaude(); say('Asking Claude to write this up. It can take up to a minute.');
    try {
      const out = await api('coach/write', { ...request(), digest: S.preview.digest, confirm: true });
      S.note = out.note; S.preview = null; say('Done. The write-up is below the findings, labelled as written by Claude.');
    } catch (e) { say(e.message, true); } finally { S.sending = false; renderClaude(); }
  }

  // ---------------------------------------------------------------- chips on the Worth studying list
  function decorateWorth() {
    const list = document.querySelectorAll('#hud-worth .feed-item');
    const w = S.worth;
    list.forEach(li => {
      li.querySelectorAll('.coach-chips').forEach(n => n.remove());
      const ref = li.dataset.session && li.dataset.hand ? `${li.dataset.session}/${li.dataset.hand}` : null;
      const hits = w && ref && w.hands[ref] ? w.hands[ref] : [];
      if (hits.length) {
        const row = mk('div', undefined, 'coach-chips');
        for (const h of hits) { const a = mk('a', h.title, 'coach-chip'); a.href = '#hud-coach'; a.onclick = () => { const c = document.querySelector(`.coach-card[data-finding="${h.id}"]`); if (c) c.scrollIntoView(); }; row.append(a); }
        li.querySelector('.feed-actions') ? li.insertBefore(row, li.querySelector('.feed-actions')) : li.append(row);
      }
      li.classList.toggle('coach-hidden', Boolean(S.filter && w && ref && !hits.length));
    });
  }
  const worthHost = $('hud-worth');
  if (worthHost) new MutationObserver(() => { if (S.worth) decorateWorth(); }).observe(worthHost, { childList: true });     // the list is rebuilt by feed.js; decorating only touches inside its items

  // ---------------------------------------------------------------- when to load: with the HUD page, and again whenever its range changes
  let last = '';
  const digest = $('hud-digest');
  const check = () => { if (location.hash !== '#hud') return; const k = JSON.stringify(request()); if (k !== last || !S.out) { last = k; load(); } };
  if (digest) new MutationObserver(check).observe(digest, { childList: true, characterData: true, subtree: true });
  window.addEventListener('hashchange', check);
  host.append(mk('p', 'Reading your stored decisions.', 'fine'));
  check();
  window.CoachUI = { reload: () => { last = ''; check(); } };
})();
