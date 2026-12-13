'use strict';
/* Where I lose (docs/LEAK_REPORT_SPEC.md): one page in the Hands tab, #hands/leaks, from /api/leakreport/*. Counts and sums from the person's own hand records, each situation with its
   one-line definition and a link into the replay of every hand behind it. It never judges play. Every word it shows is put in the page with textContent only. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const api = (path, body) => window.api(path, body);
  const SUITS = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const plain = text => (text || '').replace(/([2-9TJQKA])([shdc])/g, (m, r, s) => (r === 'T' ? '10' : r) + SUITS[s]);
  const plural = (n, one, many) => `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`;
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const signed = (n, digits) => {
    if (n === null || n === undefined) return '–';
    const v = Math.round(Math.abs(n) * 10 ** digits) / 10 ** digits;
    return (n > 0 && v > 0 ? '+' : n < 0 && v > 0 ? '−' : '') + v.toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits });
  };
  const bb = n => (n === null || n === undefined ? '–' : `${signed(n, 1)} bb`);
  const chips = n => signed(n, 0);
  const S = { open: false, ticket: 0, data: null, games: new Map(), busy: false };
  const view = () => $('lr-view');

  function say(text, bad) { $('lr-status').textContent = text || ''; $('lr-status').classList.toggle('error', Boolean(bad)); }
  const body = () => ({ game: $('lr-game').value, date_from: $('lr-from').value, date_to: $('lr-to').value, source: $('lr-source').value, unit: $('lr-unit').value });

  // ---------------------------------------------------------------- opening a hand from the page
  function openHand(ref) {
    closePage(false);
    location.hash = '#hands';
    $('src-played').click();
    if (window.HandsUI) HandsUI.openPlayed(ref.session, ref.hand, 'decision', false);
  }
  function handButton(ref, bbMode) {
    const parts = [`Hand ${ref.n}`, plain(ref.cards), ref.position, bbMode && ref.bb !== null ? bb(ref.bb) : `${chips(ref.chips)} chips`, when(ref.time)].filter(Boolean);
    const b = make('button', parts.join(' · '), 'linkbtn lr-go');
    b.type = 'button';
    b.setAttribute('aria-label', `Open hand ${ref.n} played ${when(ref.time)} in the replay`);
    b.onclick = () => openHand(ref);
    return b;
  }
  function handList(refs, more, bbMode) {
    const ul = make('ul', undefined, 'lr-hands');
    for (const ref of refs) {
      const li = make('li');
      li.append(handButton(ref, bbMode));
      ul.append(li);
    }
    if (more) ul.append(make('li', `and ${plural(more, 'more hand', 'more hands')} not listed (the list stops at ${refs.length}).`, 'fine'));
    return ul;
  }

  // ---------------------------------------------------------------- tables
  function table(caption, heads, label) {
    const box = make('div', undefined, 'lr-scroll');
    box.tabIndex = 0;
    box.setAttribute('role', 'region');
    box.setAttribute('aria-label', label || caption);
    const t = make('table', undefined, 'lr-table');
    t.append(make('caption', caption));
    const tr = make('tr');
    for (const h of heads) { const th = make('th', h); th.scope = 'col'; tr.append(th); }
    const head = make('thead');
    head.append(tr);
    t.append(head, make('tbody'));
    box.append(t, make('p', 'Scroll sideways to see every column.', 'fine lr-hint'));
    return { box, body: t.tBodies[0] };
  }
  const cellRow = (label, parts, cls) => {
    const tr = make('tr', undefined, cls);
    const th = make('th', label);
    th.scope = 'row';
    tr.append(th);
    for (const p of parts) tr.append(make('td', p));
    return tr;
  };
  function cellTable(caption, firstHead, cells, bbMode, note) {
    const heads = [firstHead, 'Hands', bbMode ? 'Net (bb)' : null, 'Net (chips)', bbMode ? 'bb per 100 hands' : null, 'Sample'].filter(Boolean);
    const t = table(caption, heads);
    for (const c of cells) {
      const parts = [c.hands.toLocaleString('en-US')];
      if (bbMode) parts.push(signed(c.net_bb, 1));
      parts.push(chips(c.net_chips));
      if (bbMode) parts.push(c.bb_per_100 === null ? 'not shown' : signed(c.bb_per_100, 1));
      parts.push(c.small_sample ? 'small sample' : '');
      t.body.append(cellRow(c.label, parts, c.small_sample ? 'lr-small' : ''));
    }
    const wrap = make('div', undefined, 'lr-block');
    wrap.append(t.box);
    if (note) wrap.append(make('p', note, 'fine'));
    return wrap;
  }
  function situationTable(rows, bbMode, d) {
    const heads = ['Situation', 'Hands', bbMode ? 'Net (bb)' : null, 'Net (chips)', bbMode ? 'Average (bb)' : 'Average (chips)', 'The hands'].filter(Boolean);
    const t = table('Situations, each from the recorded actions', heads, 'Situations');
    for (const r of rows) {
      const tr = make('tr', undefined, 'lr-sit');
      const th = make('th', undefined);
      th.scope = 'row';
      th.append(make('span', r.title, 'lr-sit-title'), make('span', r.definition, 'fine lr-def'));
      if (r.equity) th.append(make('span', `${r.equity.label} Average ${r.equity.average_pct}% over ${plural(r.equity.hands, 'hand', 'hands')} of ${r.equity.of} worked out so far.`, 'fine lr-eq'));
      tr.append(th, make('td', r.count.toLocaleString('en-US')));
      if (bbMode) tr.append(make('td', r.count ? signed(r.net_bb, 1) : '–'));
      tr.append(make('td', r.count ? chips(r.net_chips) : '–'), make('td', r.count ? (bbMode ? signed(r.avg_bb, 2) : signed(r.avg_chips, 1)) : '–'));
      const last = make('td');
      if (r.count) {
        const b = make('button', 'Open these hands', 'secondary small lr-open');
        b.type = 'button';
        b.setAttribute('aria-expanded', 'false');
        b.setAttribute('aria-label', `Open these hands: ${r.title}`);
        last.append(b);
        const more = make('tr', undefined, 'lr-more');
        more.hidden = true;
        const cell = make('td');
        cell.colSpan = heads.length;
        cell.append(handList(r.hands, r.more, bbMode));
        more.append(cell);
        b.onclick = () => { more.hidden = !more.hidden; b.setAttribute('aria-expanded', String(!more.hidden)); b.textContent = more.hidden ? 'Open these hands' : 'Hide these hands'; };
        tr.append(last);
        t.body.append(tr, more);
      } else { last.textContent = 'none'; tr.append(last); t.body.append(tr); }
    }
    return t.box;
  }

  // ---------------------------------------------------------------- the sections
  function section(id, title, note) {
    const sec = make('section', undefined, 'lr-sec');
    sec.setAttribute('aria-labelledby', id);
    const h = make('h3', title);
    h.id = id;
    sec.append(h);
    if (note) sec.append(make('p', note, 'fine'));
    return sec;
  }
  function groupBlock(g, d, bbMode, index) {
    const sec = section(`lr-g${index}`, d.groups.length > 1 ? `${g.name}: ${plural(g.total.hands, 'hand', 'hands')}` : `${plural(g.total.hands, 'hand', 'hands')} counted`);
    const total = bbMode ? `${bb(g.total.net_bb)} (${chips(g.total.net_chips)} chips)` : `${chips(g.total.net_chips)} chips`;
    sec.append(make('p', `Net result in ${g.name}: ${total}.`, 'lr-total'));
    const parts = [cellTable('By position', 'Position', g.positions, bbMode, d.notes.scopes.position),
      cellTable('By street reached', 'Street', g.streets, bbMode, d.notes.scopes.street)];
    for (const p of parts) sec.append(p);
    const sit = make('div', undefined, 'lr-block');
    sit.append(make('h4', 'By situation'), make('p', `Each row is defined in one line and computed from the recorded actions. ${d.notes.sort}`, 'fine'), situationTable(g.situations, bbMode, d));
    sec.append(sit);
    return sec;
  }
  function biggest(d, bbMode) {
    const sec = section('lr-big', 'Biggest single losses and wins', 'The ten hands with the largest result each way, with a link to the replay.');
    const cols = make('div', undefined, 'lr-cols');
    for (const [key, title] of [['losses', 'Largest losses'], ['wins', 'Largest wins']]) {
      const box = make('div', undefined, 'lr-col');
      box.append(make('h4', title));
      if (d.biggest[key].length) box.append(handList(d.biggest[key], 0, bbMode));
      else box.append(make('p', 'None in these hands.', 'fine'));
      cols.append(box);
    }
    sec.append(cols);
    return sec;
  }
  function notesBlock(d, bbMode) {
    const sec = section('lr-notes', 'From your own notes', d.notes.scopes.journal);
    const j = d.journal;
    if (!j && !d.drills.length) { sec.append(make('p', 'Nothing yet: no marked hands or pinned mistakes among these hands, and no quiz or drill answers.', 'fine')); return sec; }
    for (const key of ['spider', 'mistake']) {
      const k = j && j[key];
      if (!k || !k.entries) continue;
      const net = bbMode ? `${bb(k.net_bb)}, ${chips(k.net_chips)} chips` : `${chips(k.net_chips)} chips`;
      sec.append(make('h4', `${k.title}: ${plural(k.entries, 'entry', 'entries')} on ${plural(k.hands, 'hand', 'hands')}, net ${net}`));
      const t = table(k.title, ['Tag', 'Entries', 'Hands', bbMode ? 'Net (bb)' : null, 'Net (chips)', 'The hands'].filter(Boolean), `${k.title} by tag`);
      for (const g of k.groups) {
        const tr = cellRow(g.tag || 'no tag', [g.entries, g.hands, ...(bbMode ? [signed(g.net_bb, 1)] : []), chips(g.net_chips)]);
        const last = make('td');
        const b = make('button', 'Open these hands', 'secondary small lr-open');
        b.type = 'button';
        b.setAttribute('aria-expanded', 'false');
        b.setAttribute('aria-label', `Open these hands: ${k.title}, ${g.tag || 'no tag'}`);
        const more = make('tr', undefined, 'lr-more');
        more.hidden = true;
        const cell = make('td');
        cell.colSpan = bbMode ? 6 : 5;
        cell.append(handList(g.refs, 0, bbMode));
        more.append(cell);
        b.onclick = () => { more.hidden = !more.hidden; b.setAttribute('aria-expanded', String(!more.hidden)); b.textContent = more.hidden ? 'Open these hands' : 'Hide these hands'; };
        last.append(b);
        tr.append(last);
        t.body.append(tr, more);
      }
      sec.append(t.box);
    }
    for (const line of d.drills) sec.append(make('p', line.text, 'lr-drill'));
    return sec;
  }
  function changedBlock(d) {
    if (!d.changed) return null;
    const sec = section('lr-changed', 'What changed', `The last ${d.changed.days} days against the ${d.changed.days} before, for the situations that lost the most chips, shown only where both periods have at least ${d.changed.minimum} hands in the situation.`);
    const ul = make('ul', undefined, 'lr-lines');
    for (const l of d.changed.lines) ul.append(make('li', l.text));
    sec.append(ul);
    return sec;
  }
  function equityBar(d) {
    if (!d.equity.candidates) return null;
    const box = make('div', undefined, 'lr-equity');
    box.append(make('p', `All-in equity, from this site's calculator, is worked out for hands where you were all in before the flop and every hand still in was shown: ${d.equity.have} of ${d.equity.candidates} worked out.`, 'fine'));
    if (d.equity.pending > 0) {
      const b = make('button', `Work out more all-in equities (${d.equity.pending} waiting)`, 'secondary small');
      b.type = 'button';
      b.id = 'lr-equity';
      b.onclick = () => workOut();
      box.append(b);
    }
    return box;
  }

  function render(d) {
    S.data = d;
    for (const g of d.games) S.games.set(g.game, g.name);
    const pick = $('lr-game'), keep = pick.value;
    pick.replaceChildren(make('option', 'All games'));
    pick.firstChild.value = '';
    for (const [game, name] of [...S.games].sort((a, b) => a[1].localeCompare(b[1]))) { const o = make('option', name); o.value = game; pick.append(o); }
    pick.value = keep;
    if (S.want) { const w = S.want; S.want = null; if ([...pick.options].some(o => o.value === w)) { pick.value = w; S.again = true; } }      // a link from Tonight's plan: #hands/leaks/<game>
    $('lr-standing').textContent = d.notes.standing;
    const bbMode = d.filters.unit === 'bb';
    const parts = [];
    const left = d.left_out, notes = [];
    if (left.no_hero) notes.push(`${plural(left.no_hero, 'hand was', 'hands were')} left out because the hand record does not say which seat was yours (or it has not been read yet).`);
    if (left.no_blinds) notes.push(`${plural(left.no_blinds, 'hand has', 'hands have')} no blinds and is left out of the big-blind figures; choose chips to include ${left.no_blinds === 1 ? 'it' : 'them'}.`);
    notes.push(d.notes.cards_up, d.notes.units, d.notes.sample);
    if (d.empty) {
      $('lr-empty').textContent = 'There are no hands to count with these filters. Play some hands on the Play tab, or import hand histories, and they will appear here.';
      $('lr-empty').hidden = false;
    } else $('lr-empty').hidden = true;
    d.groups.forEach((g, i) => parts.push(groupBlock(g, d, bbMode, i)));
    if (!d.empty) { parts.push(biggest(d, bbMode), notesBlock(d, bbMode)); const c = changedBlock(d); if (c) parts.push(c); }
    const eq = equityBar(d);
    if (eq) parts.unshift(eq);
    const foot = make('div', undefined, 'lr-foot');
    for (const n of notes) foot.append(make('p', n, 'fine'));
    parts.push(foot);
    $('lr-body').replaceChildren(...parts);
    $('lr-count').textContent = d.empty ? '' : `${plural(d.hands, 'hand', 'hands')} counted.`;
  }

  async function load() {
    const ticket = ++S.ticket;
    say('Working it out…');
    try {
      const d = await api('leakreport/report', body());
      if (ticket !== S.ticket) return;
      render(d);
      say('');
      if (S.again) { S.again = false; load(); }
    } catch (e) { if (ticket === S.ticket) say(e.message, true); }
  }
  async function workOut() {
    if (S.busy) return;
    S.busy = true;
    const ticket = ++S.ticket;
    say('Working out the all-in equities with the site’s calculator…');
    try {
      const d = await api('leakreport/equity', body());
      if (ticket !== S.ticket) return;
      render(d);
      say(`${plural(d.worked_out, 'equity', 'equities')} worked out.`);
    } catch (e) { if (ticket === S.ticket) say(e.message, true); } finally { S.busy = false; }
  }

  // ---------------------------------------------------------------- opening and closing the page
  const gameFromHash = () => (/^#hands\/leaks\/[A-Za-z0-9_.\-]{1,40}$/.test(location.hash) ? location.hash.split('/')[2] : null);
  function openPage() {
    S.open = true;
    S.want = gameFromHash();
    for (const id of ['src-library', 'src-players']) $(id).setAttribute('aria-pressed', 'false');
    $('src-played').setAttribute('aria-pressed', 'true');
    $('played-panel').hidden = true;
    $('hand-list').hidden = true;
    if (window.Leaks) Leaks.close();
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    $('hand-empty').hidden = true;
    for (const id of ['journal-view', 'review-view']) if ($(id)) $(id).hidden = true;
    view().hidden = false;
    $('lr-title').focus({ preventScroll: true });
    view().scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    load();
  }
  function closePage(resume) {
    S.open = false;
    view().hidden = true;
    if (resume) { if (window.HandsUI && !HandsUI.resume()) HandsUI.syncEmpty(); $('src-played').click(); }
  }
  const go = () => { if (location.hash === '#hands/leaks') openPage(); else location.hash = '#hands/leaks'; };
  $('lr-open').onclick = go;
  $('lr-close').onclick = () => { if (location.hash === '#hands/leaks') history.replaceState(null, '', '#hands'); closePage(true); };
  for (const id of ['src-library', 'src-played', 'src-players']) $(id).addEventListener('click', () => { if (S.open) { S.open = false; view().hidden = true; } });
  for (const id of ['lr-game', 'lr-from', 'lr-to', 'lr-source', 'lr-unit']) $(id).addEventListener('change', () => { if (S.open) load(); });
  function route() {
    const parts = location.hash.split('/');
    if (parts[0] === '#hands' && parts[1] === 'leaks') {
      if (!S.open) openPage();
      else if (gameFromHash()) { S.want = gameFromHash(); if (S.data) { render(S.data); if (S.again) { S.again = false; load(); } } }
    } else if (S.open) { S.open = false; view().hidden = true; }
  }
  window.addEventListener('hashchange', route);
  if (document.readyState === 'complete') route(); else document.addEventListener('DOMContentLoaded', route);
})();
