'use strict';
/* My HUD (docs/HUD_SPEC.md): the header chip and the page. Every figure comes from /api/hud/* and is counted from stored rows; this file only
   lays it out. Page text is set with textContent only. The page says what each number includes and links it to the rows it was counted from. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('hud')) return;
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const prefs = window.prefs || { get: (k, d) => d, set: () => {} };
  const S = { range: prefs.get('hud.range', '7d'), from: '', to: '', out: null, busy: 0, rows: null, status: null, confirm: false, site: null };
  const RANGES = [['today', 'Today'], ['7d', '7 days'], ['30d', '30 days'], ['all', 'All time']];
  const DRILL = { shove: 'Shove or fold', chart: 'My chart', solved: 'Solved spots', deck: 'Missed deck', ochart: 'My Omaha chart', ahead: 'Which hand is ahead', inout: 'In or out', pfring: 'Short-stack trainer', eqdrill: 'Equity drill', studdrill: 'Stud and Razz trainer', discard: 'Pineapple discard' };
  const KIND = { solve: 'Solves', locked: 'Locked solves', resolve: 'Re-solves', size: 'Size-search tries' };
  const CATS = [['cash', 'Cash tables'], ['mixed', 'Mixed-game rotations'], ['tournament', 'Tournaments'], ['practice', 'Hands-tab practice'], ['design', 'Design tables']];
  const BUCKET = { play: 'Play', study: 'Study', design: 'Design', other: 'Other' };

  const dur = s => { s = Math.round(s || 0); const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60); return h ? `${h}h ${String(m).padStart(2, '0')}m` : m ? `${m}m` : `${s}s`; };
  const num = (v, d = 2) => (v === null || v === undefined ? 'n/a' : String(Math.round(v * 10 ** d) / 10 ** d));
  const signed = v => (v > 0 ? '+' : v < 0 ? '−' : '') + num(Math.abs(v));
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const plain = cards => (cards || []).map(c => (c[0] === 'T' ? '10' : c[0]) + ({ s: '♠', h: '♥', d: '♦', c: '♣' }[c[1]] || '')).join(' ');
  const say = (text, bad) => { const m = $('hud-msg'); m.textContent = text || ''; m.classList.toggle('error', Boolean(bad)); };
  const button = (text, onclick, cls, label) => { const b = mk('button', text, cls || 'secondary small'); b.type = 'button'; b.onclick = onclick; if (label) b.setAttribute('aria-label', label); return b; };
  const link = (text, hash) => { const a = mk('a', text); a.href = hash; return a; };
  const numButton = (text, onclick, label) => { const b = mk('button', text, 'hud-num'); b.type = 'button'; b.onclick = onclick; b.setAttribute('aria-label', label); return b; };

  function table(head, rows, opts) {
    const wrap = mk('div', undefined, 'hud-wrap'), t = mk('table', undefined, 'hud-table');
    const hr = mk('tr');
    head.forEach((h, i) => hr.append(mk('th', h, opts && opts.num && opts.num.includes(i) ? 'num' : '')));
    const th = mk('thead'); th.append(hr); t.append(th);
    const body = mk('tbody');
    for (const r of rows) {
      const tr = mk('tr', undefined, r.sum ? 'sum' : '');
      (r.cells || r).forEach((c, i) => { const td = mk('td', undefined, opts && opts.num && opts.num.includes(i) ? 'num' : ''); if (c instanceof Node) td.append(c); else td.textContent = c === null || c === undefined ? '' : String(c); tr.append(td); });
      body.append(tr);
    }
    t.append(body); wrap.append(t);
    return wrap;
  }
  const body = () => ({ range: S.range, ...(S.range === 'custom' ? { from: S.from, to: S.to } : {}) });
  const note = (text, cls) => mk('p', text, 'fine hud-note ' + (cls || ''));

  // ---------------------------------------------------------------- the header chip
  const chip = { at: 0, busy: false };
  async function loadChip(force) {
    if (chip.busy || (!force && Date.now() - chip.at < 4000)) return;
    chip.busy = true;
    try {
      const c = await api('hud/chip', {});
      chip.at = Date.now();
      const a = $('hud-chip');
      $('hud-chip-hands').textContent = String(c.hands);
      $('hud-chip-time').textContent = dur(c.seconds);
      a.setAttribute('aria-label', `My HUD. Today: ${c.hands} hand${c.hands === 1 ? '' : 's'}, ${c.tracking ? dur(c.seconds) + ' active' : 'time tracking is off'}`);
      a.title = `Today: ${c.hands} hands, ${c.tracking ? dur(c.seconds) + ' active time' : 'time tracking off'}`;
      a.hidden = false;
    } catch (e) { $('hud-chip').hidden = true; } finally { chip.busy = false; }
  }

  // ---------------------------------------------------------------- the rows behind a number
  async function openRows(kind, extra, title) {
    try {
      const out = await api('hud/rows', { ...body(), kind, ...extra });
      S.rows = { out, title };
      renderRows();
      $('hud-data').scrollIntoView({ block: 'nearest', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    } catch (e) { say(e.message, true); }
  }
  function renderRows() {
    const box = $('hud-data');
    if (!S.rows) { box.hidden = true; box.replaceChildren(); return; }
    const { out, title } = S.rows;
    box.hidden = false;
    box.replaceChildren(mk('h2', `Where this comes from: ${title}`), note(`${out.total} row${out.total === 1 ? '' : 's'}${out.total > out.rows.length ? `, the newest ${out.rows.length} shown` : ''}, for ${S.out.range.label.toLowerCase()}.`));
    if (out.kind === 'hands') {
      box.append(table(['#', 'When', 'Game', 'Stakes', 'Your cards', 'Result', ''], out.rows.map(r => [String(r.n), when(r.played_at), r.game_name, r.stakes, plain(r.hero_cards), `${signed(r.net_bb)} bb`,
        button('Review', () => { if (window.PlayedUI) PlayedUI.review(r.session, r.id); }, 'secondary small', `Review hand ${r.n} of ${r.game_name}`)])));
      box.append(note('Net results here are in each hand’s own big blind; they are not added across games on this page.'));
      box.append(link('Open the Hands tab', '#hands'));
    } else if (out.kind === 'drills') {
      box.append(table(['When', 'Drill', 'Grade', 'EV given up'], out.rows.map(r => [when(r.answered), DRILL[r.type] || r.type, r.grade, r.ev_given_up_bb === null ? '' : `${num(r.ev_given_up_bb)} bb`])));
      box.append(link('Open Drills', '#solver-tab/drills'));
    } else {
      box.append(table(['Started', 'Kind', 'Street', 'State'], out.rows.map(r => [when(r.started), KIND[r.kind] || r.kind, r.street, r.status])));
      box.append(link('Open Solved hands', '#solver-tab/solved'));
    }
    const close = button('Close', () => { S.rows = null; renderRows(); }, 'secondary small');
    box.append(mk('p')); box.lastChild.append(close);
  }

  // ---------------------------------------------------------------- sections
  function totals(o) {
    const t = o.totals, box = $('hud-totals');
    const tiles = mk('div', undefined, 'hud-tiles');
    const tile = (label, big, small) => { const d = mk('div', undefined, 'hud-tile'); d.append(mk('small', label), mk('strong', big), mk('span', small || '')); tiles.append(d); };
    tile('Hands played', String(t.hands), `${t.sessions} session${t.sessions === 1 ? '' : 's'}`);
    const tn = t.tournaments;
    tile('Tournaments played', String(tn.count), `${tn.cashes} in the money, ${tn.wins} won`);
    tile('Active time', dur(t.time.total), o.tracking ? 'while the page was in use' : 'time tracking is off');
    box.replaceChildren(tiles);
    const rows = CATS.map(([k, label]) => [label, t.by_category[k] ? numButton(String(t.by_category[k]), () => openRows('hands', { category: k }, label), `Show the ${t.by_category[k]} ${label} hands`) : '0']);
    rows.push({ sum: true, cells: ['All of these', t.hands ? numButton(String(t.hands), () => openRows('hands', {}, 'all counted hands'), `Show all ${t.hands} hands`) : '0'] });
    box.append(mk('h3', 'Hands by kind'), table(['Kind', 'Hands'], rows, { num: [1] }));
    const ex = t.excluded, bits = [];
    if (ex.cards_up) bits.push(`${ex.cards_up} played with the cards up (study mode)`);
    if (ex.imported) bits.push(`${ex.imported} imported hand histories`);
    box.append(note(o.rules.hands + (bits.length ? ` Not counted here in this range: ${bits.join(', ')}.` : '')));
    if (tn.count) box.append(note(`Tournaments (play chips): ${tn.count} finished, ${tn.cashes} in the money (${num(tn.itm_pct, 1)}%), ${tn.wins} won, average finish ${num(tn.avg_finish)}; prizes less buy-ins ${tn.net} chips.`));
    const secs = t.time.seconds;
    box.append(mk('h3', 'Active time'), table(['', 'Time'], ['play', 'study', 'design', 'other'].map(k => [BUCKET[k], dur(secs[k])]).concat([{ sum: true, cells: ['Total', dur(t.time.total)] }]), { num: [1] }));
    box.append(note(o.rules.active_time), note(o.rules.study));
  }

  function games(o) {
    const box = $('hud-games');
    if (!o.by_game.length) { box.replaceChildren(note('No hands in this range yet.')); return; }
    const rows = o.by_game.map(g => {
      const net = g.net_units === null ? 'tournament chips: see Tournaments' : `${signed(g.net_units)} ${g.unit}`;
      return [g.name, numButton(String(g.hands), () => openRows('hands', { game: g.game }, g.name), `Show the ${g.hands} ${g.name} hands`),
        g.per_100 === null ? 'n/a' : `${signed(g.per_100)} ${g.unit}/100`, net, g.showdowns ? `${g.showdowns.won} of ${g.showdowns.hands}` : 'n/a',
        g.biggest_win ? `${signed(g.biggest_win.units)} ${g.unit}` : 'n/a', g.biggest_loss ? `${signed(g.biggest_loss.units)} ${g.unit}` : 'n/a'];
    });
    box.replaceChildren(table(['Game', 'Hands', 'Rate', 'Net result', 'Showdowns won', 'Biggest win', 'Biggest loss'], rows, { num: [1, 2, 3, 4, 5, 6] }));
    box.append(note('Each game is counted in its own unit: big blinds for no-limit and pot-limit games, big bets for fixed-limit games. Units are never added together, and tournament hands are left out of results (their chips are not a result). The rate is the result per 100 hands; over fewer than 1,000 hands it is mostly luck.'));
  }

  function study(o) {
    const box = $('hud-study'), s = o.study;
    box.replaceChildren(mk('h3', 'Time by tool'));
    box.append(s.time.length ? table(['Where', 'Time'], s.time.map(t => [t.name, dur(t.seconds)]), { num: [1] }) : note('No study time in this range.'));
    box.append(mk('h3', 'Drills'));
    const d = s.drills;
    box.append(d.answers ? table(['Drill', 'Answers', 'Accuracy'], d.by_type.map(t => [DRILL[t.key] || t.key, String(t.n), t.accuracy === null ? 'n/a' : `${num(t.accuracy * 100, 1)}%`])
      .concat([{ sum: true, cells: ['All drills', numButton(String(d.answers), () => openRows('drills', {}, 'drill answers'), `Show the ${d.answers} drill answers`), `${num(d.accuracy * 100, 1)}%`] }]), { num: [1, 2] })
      : note('No drill answers in this range.'));
    box.append(note('Accuracy is correct and mixed answers over all answers. The answer key is named on each drill; it is not a solution to real poker.'), link('Open Drills', '#solver-tab/drills'));
    box.append(mk('h3', 'Solves'));
    const v = s.solves;
    box.append(v.run ? table(['Kind', 'Street', 'Run', 'Stored with a result'], v.groups.map(g => [KIND[g.kind] || g.kind, g.street, String(g.run), String(g.stored)])
      .concat([{ sum: true, cells: ['All', '', numButton(String(v.run), () => openRows('solves', {}, 'solves'), `Show the ${v.run} solves`), String(v.stored)] }]), { num: [2, 3] }) : note('No solves in this range.'));
    box.append(note(`Hands reviewed (opened and stepped to the end, or with a note or annotation saved): ${s.hands_reviewed}. Hands sent to a solver: ${v.hands_sent}.`), link('Open Solved hands', '#solver-tab/solved'));
  }

  // ---------------------------------------------------------------- the equity drill: one tile, private to the account, with the sample-size warning
  async function equityTile() {
    const sec = $('hud-equity-sec'), box = $('hud-equity');
    if (!sec || !box) return;
    let t;
    try { t = (await api('equitydrill/summary', {})).tile; } catch (e) { sec.hidden = true; return; }
    sec.hidden = !t.show;
    if (!t.show) { box.replaceChildren(); return; }
    const tiles = mk('div', undefined, 'hud-tiles');
    const d = mk('div', undefined, 'hud-tile');
    d.id = 'hud-equity-tile';
    d.append(mk('small', 'Equity estimates'), mk('strong', `${num(t.mean_abs, 1)} points`), mk('span', `mean error over the last ${t.n} question${t.n === 1 ? '' : 's'} · ${t.runs} run${t.runs === 1 ? '' : 's'}`));
    tiles.append(d);
    const lean = mk('div', undefined, 'hud-tile');
    lean.append(mk('small', 'Lean'), mk('strong', `${t.signed_mean > 0 ? '+' : t.signed_mean < 0 ? '-' : ''}${num(Math.abs(t.signed_mean), 1)}`), mk('span', 'guess minus true, in points: above 0 is high'));
    tiles.append(lean);
    box.replaceChildren(tiles, mk('p', t.lean, 'rq-sentence'));
    if (t.warning) { const w = mk('p', t.warning, 'rq-sentence'); w.id = 'hud-equity-warning'; box.append(w); }
    box.append(note(`${t.within5} of the last ${t.n} were within 5 points. ${t.definition} Counted from your Equity drill runs; private to this account.`), link('Open the Equity drill', '#solver-tab/equitydrill'));
  }

  // ---------------------------------------------------------------- the Stud and Razz trainer: counts per drill, private to the account, with the sample-size warning
  async function studTile() {
    const sec = $('hud-stud-sec'), box = $('hud-stud');
    if (!sec || !box) return;
    let t;
    try { t = (await api('studtrainer/summary', {})).tile; } catch (e) { sec.hidden = true; return; }
    sec.hidden = !t.show;
    if (!t.show) { box.replaceChildren(); return; }
    const tiles = mk('div', undefined, 'hud-tiles');
    tiles.id = 'hud-stud-tiles';
    for (const d of t.drills) {
      const tile = mk('div', undefined, 'hud-tile');
      tile.dataset.drill = d.key;
      if (d.key === 'share') tile.append(mk('small', d.name), mk('strong', d.n ? `${num(d.mean_abs, 1)} points` : 'none yet'), mk('span', d.n ? `mean error over the last ${d.n} question${d.n === 1 ? '' : 's'} · ${d.within5} within 5 points` : 'no questions yet'));
      else tile.append(mk('small', d.name), mk('strong', d.n ? `${d.right} of ${d.n}` : 'none yet'), mk('span', d.n ? `right over the last ${d.n} question${d.n === 1 ? '' : 's'}` : 'no questions yet'));
      tiles.append(tile);
    }
    box.replaceChildren(tiles);
    const share = t.drills.find(d => d.key === 'share');
    if (share && share.n) box.append(mk('p', share.lean, 'rq-sentence'));
    for (const d of t.drills) if (d.warning) { const w = mk('p', d.warning, 'rq-sentence hud-stud-warning'); w.dataset.drill = d.key; box.append(w); }
    box.append(note(`${t.definition} Counted from your Stud and Razz trainer runs; private to this account.`), link('Open the Stud and Razz trainer', '#solver-tab/studtrainer'));
  }

  // ---------------------------------------------------------------- the Pineapple discard drill: one tile, private to the account, with the sample-size warning
  async function discardTile() {
    const sec = $('hud-discard-sec'), box = $('hud-discard');
    if (!sec || !box) return;
    let t;
    try { t = (await api('discardtrainer/summary', {})).tile; } catch (e) { sec.hidden = true; return; }
    sec.hidden = !t.show;
    if (!t.show) { box.replaceChildren(); return; }
    const tiles = mk('div', undefined, 'hud-tiles');
    const d = mk('div', undefined, 'hud-tile');
    d.id = 'hud-discard-tile';
    d.append(mk('small', 'Pineapple discards'), mk('strong', `${t.highest} of ${t.n}`), mk('span', `picked the highest-share keep over the last ${t.n} question${t.n === 1 ? '' : 's'} · ${t.runs} run${t.runs === 1 ? '' : 's'}`));
    tiles.append(d);
    const gave = mk('div', undefined, 'hud-tile');
    gave.append(mk('small', 'Points given up'), mk('strong', num(t.mean_below, 1)), mk('span', `on average below the highest share · ${t.within1} within 1 point`));
    tiles.append(gave);
    box.replaceChildren(tiles);
    if (t.warning) { const w = mk('p', t.warning, 'rq-sentence'); w.id = 'hud-discard-warning'; box.append(w); }
    box.append(note(`${t.standing} Counted from your Pineapple discard runs; private to this account.`), link('Open the Pineapple discard drill', '#solver-tab/discardtrainer'));
  }

  // ---------------------------------------------------------------- Open-Face Chinese Pineapple: one tile, private to the account, with the sample-size warning
  async function ofcTile() {
    const sec = $('hud-ofc-sec'), box = $('hud-ofc');
    if (!sec || !box) return;
    let t;
    try { t = (await api('ofc/summary', {})).tile; } catch (e) { sec.hidden = true; return; }
    sec.hidden = !t.show;
    if (!t.show) { box.replaceChildren(); return; }
    const tiles = mk('div', undefined, 'hud-tiles');
    const d = mk('div', undefined, 'hud-tile');
    d.id = 'hud-ofc-tile';
    const per = t.points_per_hand;
    d.append(mk('small', 'Score'), mk('strong', `${per > 0 ? '+' : per < 0 ? '−' : ''}${num(Math.abs(per), 2)} per hand`),
      mk('span', `${t.hands} hand${t.hands === 1 ? '' : 's'} · ${num(t.foul_rate * 100, 1)}% fouled (${t.fouls}) · ${t.fantasyland_entries} Fantasyland entr${t.fantasyland_entries === 1 ? 'y' : 'ies'}${t.three_handed_hands ? ` · ${t.three_handed_hands} three-handed` : ''}`));
    tiles.append(d);
    box.replaceChildren(tiles);
    if (t.warning) { const w = mk('p', t.warning, 'rq-sentence'); w.id = 'hud-ofc-warning'; box.append(w); }
    box.append(note(`${t.definition} Counted from your Open-Face hands; private to this account.`), link('Play Open-Face on the Play tab', '#play'));
  }

  // ---------------------------------------------------------------- the between-hands quiz: a tile, only once enough questions were answered
  async function readingTile() {
    const sec = $('hud-readquiz-sec'), box = $('hud-readquiz');
    if (!sec || !box) return;
    let t;
    try { t = (await api('readquiz/summary', {})).tile; } catch (e) { sec.hidden = true; return; }
    sec.hidden = !t.show;
    if (!t.show) { box.replaceChildren(); return; }
    const tiles = mk('div', undefined, 'hud-tiles');
    for (const [label, value] of [['Right', t.right], ['Close', t.close], ['Not that bucket', t.wrong]]) {
      const d = mk('div', undefined, 'hud-tile'); d.append(mk('small', label), mk('strong', String(value)), mk('span', `of ${t.answered} answered, last ${t.days} days`)); tiles.append(d);
    }
    box.replaceChildren(...(t.counts ? [tiles] : []));
    if (t.counts && t.sentence) box.append(mk('p', t.sentence, 'rq-sentence'));
    if (t.range_sentence) box.append(mk('p', t.range_sentence, 'rq-sentence'));      // the range question: counted, never graded
    box.append(note(t.counts ? `${t.skipped} skipped in the last ${t.days} days. Close means one bucket away. Counted from the questions asked after your own hands; it says nothing about how you played them.`
      : `Counted from the range questions asked after your own hands in the last ${t.days} days; it says nothing about how you played them.`));
  }

  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  function calendar(o) {
    const c = o.calendar, box = $('hud-calendar');
    const tiles = mk('div', undefined, 'hud-tiles');
    for (const [label, value, small] of [['Current streak', `${c.current_streak} day${c.current_streak === 1 ? '' : 's'}`, 'active days in a row'], ['Longest streak', `${c.longest_streak} day${c.longest_streak === 1 ? '' : 's'}`, 'in all your history'], ['Active days', String(c.active_days), 'in all your history']]) {
      const d = mk('div', undefined, 'hud-tile'); d.append(mk('small', label), mk('strong', value), mk('span', small)); tiles.append(d);
    }
    const grid = mk('div', undefined, 'hud-grid');
    grid.setAttribute('role', 'list'); grid.setAttribute('aria-label', 'The last 26 weeks, one square a day, weeks from Monday');
    for (const cell of c.cells) {
      const [y, m, dd] = cell.day.split('-').map(Number);
      const el = mk('div', cell.hands ? String(cell.hands) : '', `hud-day l${cell.level}${cell.active ? ' active' : ''}${cell.day === o.today ? ' today' : ''}`);
      el.setAttribute('role', 'listitem'); el.tabIndex = 0;
      const text = `${dd} ${MONTHS[m - 1]} ${y}: ${dur(cell.seconds)} active, ${cell.hands} hand${cell.hands === 1 ? '' : 's'}${cell.active ? ', an active day' : ''}`;
      el.title = text; el.setAttribute('aria-label', text);
      grid.append(el);
    }
    const legend = mk('p', undefined, 'hud-legend');
    legend.append('Active time:');
    for (const [lv, label] of [[0, 'none'], [1, 'under 10 min'], [2, 'under 30'], [3, 'under 90'], [4, '90 or more']]) { const sw = mk('span', undefined, `hud-day l${lv}`); sw.setAttribute('aria-hidden', 'true'); legend.append(sw, label); }
    legend.append('The number in a square is that day’s hands. A dark outline marks an active day.');
    const wrap = mk('div', undefined, 'hud-cal'); wrap.append(grid);
    box.replaceChildren(tiles, wrap, legend, note(c.rule));
  }

  function tracker(o) {
    const box = $('hud-tracker');
    box.replaceChildren(note(`For No-Limit and Limit Hold’em cash hands only (Play-tab cash tables; not tournaments, rotations, practice or imports), counted by the shared statistics. A rate is shown from ${o.tracker.length ? o.tracker[0].minimum : 100} hands; under that it says so.`));
    if (!o.tracker.length) box.append(note('No Hold’em cash hands in this range.'));
    for (const g of o.tracker) {
      box.append(mk('h3', `${g.name}: ${g.hands} cash hand${g.hands === 1 ? '' : 's'}`));
      box.append(table(['Stat', 'Value', 'Sample'], g.stats.map(s => [s.label, g.enough ? (s.value === null ? 'none' : `${num(s.value, s.key === 'aggression' ? 2 : 1)}${s.unit}`) : `not enough hands (${g.hands} of ${g.minimum})`,
        s.key === 'aggression' ? `${s.sample.bets_raises} bets and raises, ${s.sample.calls} calls` : `${s.sample.count} of ${s.sample.hands}`]), { num: [1] }));
      const det = mk('details'); det.append(mk('summary', 'How these are counted'));
      for (const s of g.stats) det.append(mk('p', `${s.label}: ${s.definition}`, 'hud-stat-def'));
      box.append(det);
    }
    const out = mk('details'); out.append(mk('summary', 'Left out, and why'));
    for (const t of o.left_out) out.append(mk('p', t, 'hud-stat-def'));
    box.append(out);
  }

  async function timePanel() {
    const box = $('hud-time');
    let st = S.status;
    try { st = S.status = await api('activity/status', {}); } catch (e) { box.replaceChildren(note(e.message)); return; }
    box.replaceChildren(note(st.rule));
    const row = mk('label', undefined, 'hud-check'), cb = mk('input'); cb.type = 'checkbox'; cb.id = 'hud-track'; cb.checked = st.tracking;
    row.append(cb, 'Track my study time');
    cb.onchange = async () => {
      try { const out = await window.Activity.setTracking(cb.checked); S.status = out; say(out.tracking ? 'Time tracking is on.' : 'Time tracking is off: nothing is sent or stored while it is off. Time already stored stays until you delete it.'); loadChip(true); load(); }
      catch (e) { cb.checked = !cb.checked; say(e.message, true); }
    };
    box.append(row, note(st.tracking ? 'On: this page sends the seconds it counted to your own database every 15 seconds. Only an area name, a tool name, a game and a number of seconds are sent; nothing you type and no addresses.'
      : 'Off: nothing is sent or stored.'));
    box.append(note(`Stored: ${st.days} day${st.days === 1 ? '' : 's'} with time, ${dur(st.seconds)} in all${st.first_day ? `, from ${st.first_day} to ${st.last_day}` : ''}.`));
    const del = button('Delete my time log', () => { S.confirm = true; timePanel(); }, 'secondary small');
    del.disabled = !st.days;
    box.append(del);
    if (S.confirm && st.days) {
      const c = mk('div', undefined, 'hud-confirm');
      c.append(mk('p', `This removes the time stored for ${st.days} day${st.days === 1 ? '' : 's'} (${dur(st.seconds)}). Your hands, drills and solves are not touched, and this cannot be undone.`));
      c.append(button('Delete the log', async () => { try { const r = await api('activity/delete', { confirm: true }); S.confirm = false; say(`Deleted the time for ${r.deleted_days} day${r.deleted_days === 1 ? '' : 's'}.`); await timePanel(); load(); loadChip(true); } catch (e) { say(e.message, true); } }, 'primary small'),
        button('Keep it', () => { S.confirm = false; timePanel(); }, 'secondary small'));
      box.append(c);
    }
  }

  // ---------------------------------------------------------------- the page
  function ranges() {
    const holder = $('hud-ranges');
    holder.replaceChildren(...RANGES.map(([key, label]) => { const b = mk('button', label, 'pill'); b.type = 'button'; b.dataset.range = key; b.setAttribute('aria-pressed', String(S.range === key)); b.onclick = () => { S.range = key; prefs.set('hud.range', key); ranges(); load(); }; return b; }));
    const custom = mk('button', 'Custom dates', 'pill'); custom.type = 'button'; custom.dataset.range = 'custom'; custom.setAttribute('aria-pressed', String(S.range === 'custom')); custom.onclick = () => { $('hud-from').focus(); };
    holder.append(custom);
  }
  $('hud-custom').onsubmit = e => { e.preventDefault(); S.from = $('hud-from').value; S.to = $('hud-to').value; S.range = 'custom'; ranges(); load(); };

  async function load() {
    const mine = ++S.busy;
    try {
      const out = await api('hud/summary', body());
      if (mine !== S.busy) return;
      S.out = out;
      if (out.range.first) { $('hud-from').value = out.range.first; $('hud-to').value = out.range.last; }
      say('');
      $('hud-digest').textContent = `${out.range.label}. Digest ${out.digest}: the same stored hands, drills and time always give the same numbers. ${out.rules.days}`;
      totals(out); games(out); study(out); calendar(out); tracker(out); renderRows(); readingTile(); equityTile(); studTile(); discardTile(); ofcTile();
    } catch (e) { if (mine === S.busy) say(e.message, true); }
  }

  // ---------------------------------------------------------------- site activity (stage C): totals only
  const WINDOW_ORDER = ['today', 'week', 'all'];
  const count = n => Number(n || 0).toLocaleString('en-US');
  function siteLine(w) { return `${count(w.hands)} hands · ${count(w.tournaments)} tournaments · ${count(w.solves)} solves · ${count(w.drills)} drill answers · ${dur(w.active_seconds)} active`; }
  async function loadSite() {
    let out;
    try { out = await api('hud/site', {}); } catch (e) { return; }
    S.site = out;
    const strip = $('hud-strip');
    const today = out.windows.today;
    strip.textContent = today.shown ? `${out.title} today: ${siteLine(today)}.` : `${out.title}: ${today.why}`;
    strip.hidden = false;
    strip.append(link('Open My HUD', '#hud'));
    const sec = $('hud-site-sec'), box = $('hud-site');
    if (!sec || !box) return;
    sec.hidden = false;
    const parts = [note(out.scope === 'computer' ? out.note : out.privacy)];
    const head = ['Period', 'Hands', 'Tournaments', 'Solves', 'Drill answers', 'Active', ...(out.scope === 'site' ? ['Accounts'] : [])];
    const rows = [];
    for (const key of WINDOW_ORDER) {
      const w = out.windows[key];
      if (!w.shown) { rows.push([w.label, w.why, '', '', '', '', ...(out.scope === 'site' ? [w.accounts] : [])]); continue; }
      rows.push([w.label, count(w.hands), count(w.tournaments), count(w.solves), count(w.drills), dur(w.active_seconds), ...(out.scope === 'site' ? [count(w.accounts)] : [])]);
    }
    parts.push(table(head, rows, { num: [1, 2, 3, 4, 5, 6] }));
    for (const key of WINDOW_ORDER) {
      const w = out.windows[key];
      if (w.shown && w.by_game.length) parts.push(mk('h3', `${w.label}: hands by game`), table(['Game', 'Hands'], w.by_game.map(g => [g.name, count(g.hands)]), { num: [1] }));
      if (w.shown && w.games_note) parts.push(note(w.games_note));
    }
    parts.push(note(out.definitions));
    box.replaceChildren(...parts);
  }
  window.HudSite = { load: loadSite };
  function enter() { ranges(); load(); timePanel(); loadSite(); loadChip(true); }
  window.addEventListener('hashchange', () => { if (location.hash.split('/')[0] === '#hud') enter(); else loadChip(false); });
  window.addEventListener('activity-beat', () => loadChip(false));
  setInterval(() => { if (document.visibilityState === 'visible') loadChip(false); }, 30000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') loadChip(false); });
  window.HudUI = { finished() { chip.at = 0; loadChip(true); }, refresh: () => { loadChip(true); if (location.hash.split('/')[0] === '#hud') load(); } };
  if (location.hash.split('/')[0] === '#hud') enter(); else { loadChip(true); loadSite(); }
})();
