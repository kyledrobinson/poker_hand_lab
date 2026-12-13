'use strict';
/* Tournament tracker (docs/TOURNEY_TRACKER_SPEC.md): the person's own log of real-money tournament entries, from /api/tracker/*. This file has three parts:
   1. the Tournament results page (Hands tab, Played area): quick add, the figures with their definitions and the uncertainty, the running-net chart, the list,
      events, CSV export and import with a preview,
   2. the example event, 3. the one tile on the personal HUD.
   Money is whole cents everywhere: it is read from what the person types with integer arithmetic (never a float) and shown with two decimals.
   Everything the person wrote is put in the page with textContent only: it is plain text, never markup. The site gives no advice and predicts nothing. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const api = (path, body) => window.api(path, body);
  const SVGNS = 'http://www.w3.org/2000/svg';
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const money = cents => { const a = Math.abs(cents); return `${cents < 0 ? '-' : ''}${Math.floor(a / 100).toLocaleString('en-CA')}.${String(a % 100).padStart(2, '0')}`; };
  const parseCents = text => { const m = /^(\d{1,9})(?:\.(\d{1,2}))?$/.exec(text.trim()); return m ? Number(m[1]) * 100 + Number((m[2] || '0').padEnd(2, '0')) : null; };
  const wholeOrNull = (text, name) => {
    const t = text.trim();
    if (!t) return null;
    if (!/^\d{1,9}$/.test(t)) throw new Error(`${name} must be a whole number or empty.`);
    return Number(t);
  };
  const today = () => { const d = new Date(); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
  const pct = (x, digits = 1) => `${(x * 100).toFixed(digits)}%`;
  const S = { events: [], example: null, exampleAdded: false, limits: { csv_chars: 1000000 }, definitions: [], editing: '', evEditing: '', offer: null, csv: '',
              f: { event: '', currency: '', from: '', to: '', tag: '' }, offset: 0, limit: 25, total: 0, open: false, ticket: 0, busy: false, chart: { mode: 'entry', bounty: false } };

  // ---------------------------------------------------------------- 1. the page
  const view = () => $('tr-view');
  function say(id, text, bad) { const n = $(id); n.textContent = text || ''; n.classList.toggle('error', Boolean(bad)); }
  const filterBody = () => { const b = {}; for (const [k, v] of Object.entries(S.f)) if (v) b[k] = v; return b; };
  function fillSelect(select, first, items, keep) {
    select.replaceChildren(...[['', first], ...items].map(([v, t]) => { const o = document.createElement('option'); o.value = v; o.textContent = t; return o; }));
    select.value = items.some(([v]) => v === keep) ? keep : '';
  }
  const eventLine = e => `${money(e.buy_in)} + ${money(e.fee)} ${e.currency}${e.field ? `, usually ${e.field} entries` : ''}`;

  // ---- the add / edit form
  const form = () => ({ event: $('tr-event').value, name: $('tr-name').value.trim() });
  // the optional link from an entry to its imported hands: the tournament number the site gave (docs/TOURNEY_IMPORT_SPEC.md); the field is made here, beside the tags
  const trNumber = document.createElement('input');
  trNumber.type = 'text'; trNumber.inputMode = 'numeric'; trNumber.maxLength = 20; trNumber.placeholder = '3300001'; trNumber.spellcheck = false;
  const trNumberLabel = make('label');
  trNumberLabel.append(document.createTextNode('Tournament number (links to imported hands, optional)'), trNumber);
  $('tr-tags').closest('label').after(trNumberLabel);
  function syncEventChoice(fill) {
    const ev = S.events.find(e => e.id === $('tr-event').value);
    $('tr-name-wrap').hidden = Boolean(ev);
    if (ev && fill) {
      $('tr-buyin').value = money(ev.buy_in).replace(/,/g, '');
      $('tr-fee').value = money(ev.fee).replace(/,/g, '');
      $('tr-currency').value = ev.currency;
      $('tr-field').value = ev.field || '';
    }
  }
  function clearForm(keepEvent) {
    S.editing = '';
    const ev = keepEvent ? $('tr-event').value : '';
    for (const id of ['tr-name', 'tr-place', 'tr-cashed', 'tr-bounty', 'tr-tags', 'tr-note']) $(id).value = '';
    trNumber.value = '';
    $('tr-bullets').value = '1';
    $('tr-date').value = today();
    if (!keepEvent) for (const id of ['tr-buyin', 'tr-fee', 'tr-field']) $(id).value = '';
    $('tr-event').value = ev;
    syncEventChoice(!keepEvent);
    $('tr-form-title').textContent = 'Add an entry';
    $('tr-save').textContent = 'Save entry';
    $('tr-cancel').hidden = true;
  }
  function entryBody() {
    const { event, name } = form();
    const buy = parseCents($('tr-buyin').value), fee = parseCents($('tr-fee').value);
    if (buy === null || fee === null) throw new Error('Enter the buy-in and the fee as amounts like 23.00 (0.00 if there is none).');
    const cashed = $('tr-cashed').value.trim() ? parseCents($('tr-cashed').value) : 0, bounty = $('tr-bounty').value.trim() ? parseCents($('tr-bounty').value) : 0;
    if (cashed === null || bounty === null) throw new Error('Enter what you cashed and any bounties as amounts like 51.36.');
    if (!/^\d{1,3}$/.test($('tr-bullets').value.trim())) throw new Error('Bullets must be a whole number from 1 to 100.');
    if (!event && !name) throw new Error('Choose an event or type a name for this tournament.');
    const body = { day: $('tr-date').value, bullets: Number($('tr-bullets').value), buy_in: buy, fee, currency: $('tr-currency').value, field: wholeOrNull($('tr-field').value, 'Field size'),
                   place: wholeOrNull($('tr-place').value, 'Finishing place'), cashed, bounty, note: $('tr-note').value,
                   tags: $('tr-tags').value.split(',').map(t => t.trim()).filter(Boolean), event: event || null };
    if (trNumber.value.trim() && !/^\d{1,20}$/.test(trNumber.value.trim())) throw new Error('The tournament number is digits only (up to 20).');
    body.tournament_id = trNumber.value.trim();
    if (!event) body.name = name;
    if (S.editing) body.id = S.editing;
    return body;
  }
  async function saveEntry(ev) {
    ev.preventDefault();
    if (S.busy) return;
    let body;
    try { body = entryBody(); } catch (e) { say('tr-status', e.message, true); return; }
    S.busy = true;
    $('tr-save').disabled = true;
    try {
      const editing = Boolean(S.editing);
      const out = await api('tracker/save', body);
      say('tr-status', editing ? 'Entry changed.' : `Saved. This entry: paid ${money(out.entry.paid)}, returned ${money(out.entry.returned)}, net ${money(out.entry.net)} ${out.entry.currency}.`);
      clearForm(!editing);
      offer(out.offer_event ? out.entry : null);
      S.offset = 0;
      await refreshAll();
    } catch (e) { say('tr-status', e.message, true); } finally { S.busy = false; $('tr-save').disabled = false; }
  }
  function offer(entry) {
    S.offer = entry;
    $('tr-offer').hidden = !entry;
    if (entry) $('tr-offer-text').textContent = `Keep “${entry.name}” as an event? Next time you can pick it and its buy-in and fee are filled in. Your entries called “${entry.name}” will be counted under it.`;
  }
  $('tr-offer-yes').onclick = async () => {
    const e = S.offer;
    if (!e) return;
    try {
      const out = await api('tracker/event-save', { name: e.name, site: e.site, game: e.game, buy_in: e.buy_in, fee: e.fee, currency: e.currency, field: e.field, link_entry: e.id });
      offer(null);
      say('tr-status', `Kept “${out.event.name}” as an event (${plural(out.linked, 'entry', 'entries')} counted under it).`);
      await refreshAll();
    } catch (err) { say('tr-status', err.message, true); }
  };
  $('tr-offer-no').onclick = () => { offer(null); $('tr-save').focus({ preventScroll: true }); };
  $('tr-event').onchange = () => syncEventChoice(true);
  $('tr-form').addEventListener('submit', saveEntry);
  $('tr-cancel').onclick = () => { clearForm(false); say('tr-status', ''); };
  function editEntry(e) {
    S.editing = e.id;
    $('tr-event').value = S.events.some(v => v.id === e.event_id) ? e.event_id : '';
    syncEventChoice(false);
    $('tr-name').value = e.name;
    $('tr-date').value = e.day;
    $('tr-bullets').value = String(e.bullets);
    $('tr-buyin').value = money(e.buy_in).replace(/,/g, '');
    $('tr-fee').value = money(e.fee).replace(/,/g, '');
    $('tr-currency').value = e.currency;
    $('tr-field').value = e.field === null ? '' : String(e.field);
    $('tr-place').value = e.place === null ? '' : String(e.place);
    $('tr-cashed').value = money(e.cashed).replace(/,/g, '');
    $('tr-bounty').value = money(e.bounty).replace(/,/g, '');
    $('tr-tags').value = e.tags.join(', ');
    trNumber.value = e.tournament_id || '';
    $('tr-note').value = e.note;
    $('tr-name-wrap').hidden = Boolean($('tr-event').value);
    $('tr-form-title').textContent = 'Change this entry';
    $('tr-save').textContent = 'Save the change';
    $('tr-cancel').hidden = false;
    $('tr-form').scrollIntoView({ block: 'center', behavior: 'auto' });
    $('tr-date').focus({ preventScroll: true });
  }

  // ---- asking before a delete (inline, no dialog)
  function askDelete(host, text, yesLabel, run) {
    const old = host.querySelector('.tr-ask');
    if (old) { old.remove(); return; }
    const box = make('div', undefined, 'tr-ask');
    box.setAttribute('role', 'alertdialog');
    const p = make('p', text);
    box.setAttribute('aria-label', text);
    const row = make('div', undefined, 'buttons');
    const yes = make('button', yesLabel, 'primary small'), no = make('button', 'Keep it', 'secondary small');
    yes.type = no.type = 'button';
    yes.onclick = async () => { yes.disabled = true; try { await run(); } catch (e) { p.textContent = e.message; p.classList.add('error'); yes.disabled = false; } };
    no.onclick = () => box.remove();
    row.append(yes, no);
    box.append(p, row);
    host.append(box);
    no.focus({ preventScroll: true });
  }

  // ---- the list of entries
  function entryItem(e) {
    const li = make('li', undefined, 'tr-item');
    li.dataset.entry = e.id;
    const head = make('div', undefined, 'tr-head');
    head.append(make('strong', e.name), make('span', `${e.day} · ${e.currency}${e.site ? ` · ${e.site}` : ''}`, 'fine'));
    li.append(head);
    const bits = [plural(e.bullets, 'bullet', 'bullets'), `paid ${money(e.paid)}`, `cashed ${money(e.cashed)}`];
    if (e.bounty) bits.push(`bounties ${money(e.bounty)}`);
    bits.push(`net ${money(e.net)}`);
    if (e.place !== null) bits.push(e.field ? `finished ${e.place} of ${e.field}` : `finished ${e.place}`);
    else if (e.field) bits.push(`field of ${e.field}`);
    li.append(make('p', bits.join(' · '), 'tr-line'));
    if (e.note) li.append(make('p', e.note, 'tr-note'));
    if (e.tags.length) { const t = make('p', undefined, 'tr-tags'); for (const tag of e.tags) t.append(make('span', tag, 'pill')); li.append(t); }
    const row = make('div', undefined, 'tr-tools');
    const edit = make('button', 'Edit', 'secondary small'), del = make('button', 'Delete…', 'secondary small');
    edit.type = del.type = 'button';
    edit.setAttribute('aria-label', `Edit the ${e.name} entry of ${e.day}`);
    del.setAttribute('aria-label', `Delete the ${e.name} entry of ${e.day}`);
    edit.onclick = () => editEntry(e);
    del.onclick = () => askDelete(li, `Delete the ${e.name} entry of ${e.day}? This cannot be undone.`, 'Delete it', async () => {
      await api('tracker/delete', { id: e.id, confirm: true });
      if (S.editing === e.id) clearForm(false);
      say('tr-status', 'Entry deleted.');
      await refreshAll();
    });
    row.append(edit, del);
    if (e.tournament_id) {                                           // the entry is linked to a tournament number: its imported hands are one click away
      const hands = make('button', 'Hands from this tournament', 'secondary small');
      hands.type = 'button';
      hands.setAttribute('aria-label', `Open the hands of tournament ${e.tournament_id} on the Win rate page`);
      hands.onclick = () => { location.hash = `#hands/winrate?tournament_id=${e.tournament_id}`; };
      row.append(hands);
      li.append(make('p', `Tournament #${e.tournament_id}${e.origin === 'summary' ? ', added from a summary file' : e.origin === 'hands' ? ', added from imported hands' : ''}.`, 'fine'));
    }
    li.append(row);
    return li;
  }
  async function loadList(ticket) {
    const out = await api('tracker/list', { ...filterBody(), offset: S.offset, limit: S.limit });
    if (ticket !== S.ticket) return null;
    S.total = out.total;
    $('tr-list').replaceChildren(...out.entries.map(entryItem));
    const filtered = Object.keys(filterBody()).length > 0;
    $('tr-list-empty').textContent = out.entries.length ? '' : filtered && out.total === 0 ? 'No entries match these filters.' : '';
    $('tr-range').textContent = out.total ? `${S.offset + 1} to ${S.offset + out.entries.length} of ${out.total}` : '';
    $('tr-prev').disabled = S.offset <= 0;
    $('tr-next').disabled = S.offset + S.limit >= out.total;
    $('tr-prev').hidden = $('tr-next').hidden = out.total <= S.limit;
    fillSelect($('tr-f-tag'), 'All tags', out.tags.map(t => [t.tag, `${t.tag} (${t.count})`]), S.f.tag);
    if (S.f.tag && $('tr-f-tag').value !== S.f.tag) S.f.tag = '';
    return out;
  }
  $('tr-prev').onclick = () => { S.offset = Math.max(0, S.offset - S.limit); refresh(); };
  $('tr-next').onclick = () => { S.offset += S.limit; refresh(); };

  // ---- the figures
  function tile(name, value, note) {
    const d = make('div', undefined, 'tr-tile');
    d.append(make('span', name, 'tr-name'), make('strong', value, 'tr-value'));
    if (note) d.append(make('span', note, 'fine'));
    return d;
  }
  const defOf = name => (S.definitions.find(d => d.name === name) || {}).text || '';
  function renderFigures(f) {
    const cur = f.currency || '';
    if (!f.entries) {
      $('tr-figs').replaceChildren();
      $('tr-scope').textContent = S.total === 0 && !Object.keys(filterBody()).length ? '' : 'No entries match these filters, so there is nothing to count.';
    } else {
      const others = f.currencies.filter(c => c.currency !== cur);
      $('tr-scope').textContent = `Counted: ${plural(f.entries, 'entry', 'entries')} in ${cur}.${others.length ? ` Entries in ${others.map(c => c.currency).join(' and ')} are not added in: pick that currency in the filters to see it.` : ''}`;
      const unit = ` ${cur}`;
      const tiles = [
        tile('Entries', String(f.entries), defOf('Entries')), tile('Bullets', String(f.bullets), defOf('Bullets')),
        tile('Paid in', money(f.paid) + unit, defOf('Paid in')), tile('Returned', money(f.returned) + unit, `${money(f.cashed)} cashed and ${money(f.bounty)} in bounties. ${defOf('Returned')}`),
        tile('Net', money(f.net) + unit, defOf('Net')), tile('ROI', f.roi === null ? 'none' : pct(f.roi), defOf('ROI')),
        tile('Cash rate', f.cash_rate === null ? 'none' : `${pct(f.cash_rate)} (${f.cash_count} of ${f.entries})`, defOf('Cash rate')),
        tile('Average buy-in', f.avg_buy_in === null ? 'none' : money(Math.round(f.avg_buy_in)) + unit, defOf('Average buy-in')),
        tile('Best cash', f.best_cash ? `${money(f.best_cash.cents)}${unit}` : 'none yet', f.best_cash ? `${f.best_cash.name}, ${f.best_cash.day}. ${defOf('Best cash')}` : defOf('Best cash')),
        tile('Longest run without a cash', plural(f.longest_dry, 'entry', 'entries'), defOf('Longest run without a cash')),
        tile('Average finish', f.avg_finish ? `top ${(f.avg_finish.share * 100).toFixed(0)}% of the field (${plural(f.avg_finish.n, 'entry', 'entries')})` : 'not known', defOf('Average finish'))];
      $('tr-figs').replaceChildren(...tiles);
    }
    const sure = $('tr-sure');
    sure.textContent = f.entries || S.total ? f.sure.text : '';
    sure.classList.toggle('tr-range', Boolean(f.sure && f.sure.range));
    const profile = $('tr-profile');
    profile.hidden = !f.profile;
    profile.textContent = f.profile ? `Estimate for ${f.event}: ${f.profile.text}` : '';
    renderChart(f.series, cur);
    $('tr-defs').replaceChildren(...S.definitions.map(d => { const li = make('li'); li.append(make('strong', `${d.name}. `), document.createTextNode(d.text)); return li; }));
  }
  const dayNum = d => Date.UTC(Number(d.slice(0, 4)), Number(d.slice(5, 7)) - 1, Number(d.slice(8, 10))) / 86400000;
  function renderChart(series, cur, focus) {
    const box = $('tr-chart'), tbox = $('tr-chart-table');
    box.replaceChildren();
    tbox.replaceChildren();
    if (!series.length) return;
    const byDate = S.chart.mode === 'date', withBounty = S.chart.bounty;
    const ctl = make('div', undefined, 'tr-chart-ctl');
    [['entry', 'By entry'], ['date', 'By date']].forEach(([mode, label], i) => {
      const b = make('button', label, 'secondary small');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(S.chart.mode === mode));
      b.onclick = () => { S.chart.mode = mode; renderChart(series, cur, i); };
      ctl.append(b);
    });
    const bl = make('label', undefined, 'tr-check');
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.checked = withBounty;
    cb.onchange = () => { S.chart.bounty = cb.checked; renderChart(series, cur, 2); };
    bl.append(cb, document.createTextNode(' Show the bounties collected so far'));
    ctl.append(bl);
    box.append(ctl);
    if (focus !== undefined) (focus === 2 ? cb : ctl.querySelectorAll('button')[focus]).focus({ preventScroll: true });
    const pts = [{ n: 0, day: series[0].day, cum: 0, bounty: 0 }, ...series];
    const W = 640, H = 220, L = 58, R = 14, T = 14, B = 26;
    const all = pts.map(p => p.cum).concat(withBounty ? pts.map(p => p.bounty) : []);
    const lo = Math.min(0, ...all), hi = Math.max(0, ...all);
    const span = hi - lo || 1;
    const last = pts[pts.length - 1].n || 1;
    const t0 = dayNum(series[0].day), spanX = (dayNum(series[series.length - 1].day) - t0) || 1;
    const x = p => L + (W - L - R) * (byDate ? (dayNum(p.day) - t0) / spanX : p.n / last);
    const y = v => T + (H - T - B) * (1 - (v - lo) / span);
    const svg = document.createElementNS(SVGNS, 'svg');
    svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
    svg.setAttribute('class', 'tr-svg');
    svg.setAttribute('role', 'img');
    svg.setAttribute('aria-label', `Running net in ${cur} over ${plural(series.length, 'entry', 'entries')}${byDate ? ' by date' : ''}, ending at ${money(series[series.length - 1].cum)}${withBounty ? `, with bounties collected so far ending at ${money(series[series.length - 1].bounty)}` : ''}. The same numbers are in the table below.`);
    const node = (tag, attrs, text) => { const e = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); if (text !== undefined) e.textContent = text; return e; };
    for (const v of [...new Set([lo, 0, hi])]) {
      svg.append(node('line', { x1: L, x2: W - R, y1: y(v).toFixed(1), y2: y(v).toFixed(1), class: v === 0 ? 'tr-zero' : 'tr-grid-line' }),
                 node('text', { x: L - 6, y: (y(v) + 4).toFixed(1), class: 'tr-axis', 'text-anchor': 'end' }, money(v)));
    }
    svg.append(node('text', { x: L, y: H - 6, class: 'tr-axis' }, byDate ? series[0].day : 'Start'), node('text', { x: W - R, y: H - 6, class: 'tr-axis', 'text-anchor': 'end' }, byDate ? series[series.length - 1].day : `Entry ${last}`));
    if (withBounty) svg.append(node('polyline', { points: pts.map(p => `${x(p).toFixed(1)},${y(p.bounty).toFixed(1)}`).join(' '), class: 'tr-line-bounty' }));
    svg.append(node('polyline', { points: pts.map(p => `${x(p).toFixed(1)},${y(p.cum).toFixed(1)}`).join(' '), class: 'tr-line-path' }));
    if (pts.length <= 61) for (const p of pts.slice(1)) svg.append(node('circle', { cx: x(p).toFixed(1), cy: y(p.cum).toFixed(1), r: 3, class: 'tr-dot' }));
    box.append(make('p', `Running net (${cur}) after each entry, oldest first, ${byDate ? 'spaced by date' : 'one step per entry'}. Zero is the line where you are even.${withBounty ? ' The dashed line is the bounties collected so far (they are already inside the running net).' : ''}`, 'fine'), svg);
    const table = make('table', undefined, 'tr-table');
    table.setAttribute('aria-label', `Running net in ${cur} after each entry`);
    const head = make('tr');
    for (const h of ['Entry', 'Date', 'Running net', 'Bounties so far']) { const th = make('th', h); th.scope = 'col'; head.append(th); }
    const thead = make('thead');
    thead.append(head);
    table.append(thead);
    const body = make('tbody');
    for (const p of series) { const tr = make('tr'); tr.append(make('td', String(p.n)), make('td', p.day), make('td', money(p.cum)), make('td', money(p.bounty))); body.append(tr); }
    table.append(body);
    tbox.append(table);
  }

  // ---- everything, in one go
  async function refresh() {
    const ticket = ++S.ticket;
    try {
      const [list, figs] = await Promise.all([loadList(ticket), api('tracker/figures', filterBody())]);
      if (ticket !== S.ticket || !list) return;
      renderFigures(figs);
      if (window.TrackerRoi) window.TrackerRoi.refresh();                // the ROI tables of static/trackerimport.js follow the same filters
      const none = S.events.length === 0 && list.total === 0 && !Object.keys(filterBody()).length;
      $('tr-empty').hidden = !none;
    } catch (e) { if (ticket === S.ticket) say('tr-status', e.message, true); }
  }
  async function loadEvents() {
    const out = await api('tracker/events', {});
    S.events = out.events; S.example = out.example; S.exampleAdded = out.example_added; S.limits = out.limits; S.definitions = out.definitions;
    const keep = $('tr-event').value, keepFilter = S.f.event;
    fillSelect($('tr-event'), 'Another tournament (type a name)', out.events.map(e => [e.id, e.name]), keep);
    fillSelect($('tr-f-event'), 'All events', out.events.map(e => [e.id, e.name]), keepFilter);
    if (S.f.event && $('tr-f-event').value !== S.f.event) S.f.event = '';
    syncEventChoice(false);
    renderEvents();
  }
  async function refreshAll() { await loadEvents(); await refresh(); }
  window.TrackerPage = { refresh: refreshAll, filters: filterBody };                 // for static/trackerimport.js
  for (const [id, key] of [['tr-f-event', 'event'], ['tr-f-currency', 'currency'], ['tr-f-from', 'from'], ['tr-f-to', 'to'], ['tr-f-tag', 'tag']]) {
    $(id).onchange = () => { S.f[key] = $(id).value; S.offset = 0; refresh(); };
  }
  $('tr-f-clear').onclick = () => { S.f = { event: '', currency: '', from: '', to: '', tag: '' }; for (const id of ['tr-f-event', 'tr-f-currency', 'tr-f-from', 'tr-f-to', 'tr-f-tag']) $(id).value = ''; S.offset = 0; refresh(); };

  // ---- events
  function renderEvents() {
    $('tr-events').replaceChildren(...S.events.map(e => {
      const li = make('li', undefined, 'tr-item');
      const head = make('div', undefined, 'tr-head');
      head.append(make('strong', e.name), make('span', `${eventLine(e)} · ${plural(e.entries || 0, 'entry', 'entries')}${e.site ? ` · ${e.site}` : ''}`, 'fine'));
      li.append(head);
      if (e.payouts) li.append(make('p', `${plural(e.payouts.values.length, 'place', 'places')} paid, ${e.payouts.kind === 'percent' ? 'as percentages' : 'as amounts'}.`, 'fine'));
      const row = make('div', undefined, 'tr-tools');
      const edit = make('button', 'Edit', 'secondary small'), del = make('button', 'Delete…', 'secondary small');
      edit.type = del.type = 'button';
      edit.setAttribute('aria-label', `Edit the event ${e.name}`);
      del.setAttribute('aria-label', `Delete the event ${e.name}`);
      edit.onclick = () => editEvent(e);
      del.onclick = () => askDelete(li, `Delete the event “${e.name}”? Its ${plural(e.entries || 0, 'entry', 'entries')} stay in your log with their own amounts.`, 'Delete the event', async () => {
        await api('tracker/event-delete', { id: e.id, confirm: true });
        if (S.evEditing === e.id) clearEventForm();
        if (S.f.event === e.id) S.f.event = '';
        say('tr-ev-status', 'Event deleted. Its entries are still in your log.');
        await refreshAll();
      });
      row.append(edit, del);
      li.append(row);
      return li;
    }));
    $('tr-example').disabled = S.exampleAdded;
    $('tr-example').textContent = S.exampleAdded ? 'The example event is already added' : 'Add the example event';
  }
  const listText = values => values.map(v => money(v).replace(/,/g, '')).join(', ');
  function clearEventForm() {
    S.evEditing = '';
    for (const id of ['tr-ev-name', 'tr-ev-site', 'tr-ev-game', 'tr-ev-buyin', 'tr-ev-fee', 'tr-ev-field', 'tr-ev-payouts']) $(id).value = '';
    $('tr-ev-currency').value = 'CAD';
    $('tr-ev-kind').value = '';
    $('tr-ev-title').textContent = 'Add an event';
    $('tr-ev-save').textContent = 'Save event';
    $('tr-ev-cancel').hidden = true;
  }
  function editEvent(e) {
    S.evEditing = e.id;
    $('tr-ev-name').value = e.name; $('tr-ev-site').value = e.site; $('tr-ev-game').value = e.game;
    $('tr-ev-buyin').value = money(e.buy_in).replace(/,/g, ''); $('tr-ev-fee').value = money(e.fee).replace(/,/g, '');
    $('tr-ev-currency').value = e.currency;
    $('tr-ev-field').value = e.field ? String(e.field) : '';
    $('tr-ev-kind').value = e.payouts ? e.payouts.kind : '';
    $('tr-ev-payouts').value = e.payouts ? listText(e.payouts.values) : '';
    $('tr-ev-title').textContent = 'Change this event';
    $('tr-ev-save').textContent = 'Save the change';
    $('tr-ev-cancel').hidden = false;
    $('tr-ev-form').scrollIntoView({ block: 'center', behavior: 'auto' });
    $('tr-ev-name').focus({ preventScroll: true });
  }
  function eventBody() {
    const buy = parseCents($('tr-ev-buyin').value), fee = parseCents($('tr-ev-fee').value);
    if (buy === null || fee === null) throw new Error('Enter the buy-in and the fee as amounts like 23.00 (0.00 if there is none).');
    const body = { name: $('tr-ev-name').value.trim(), site: $('tr-ev-site').value.trim(), game: $('tr-ev-game').value.trim(), buy_in: buy, fee, currency: $('tr-ev-currency').value,
                   field: wholeOrNull($('tr-ev-field').value, 'Field size'), payouts: null };
    const kind = $('tr-ev-kind').value;
    if (kind) {
      const parts = $('tr-ev-payouts').value.split(/[,\n]+/).map(t => t.trim()).filter(Boolean);
      const values = parts.map(parseCents);
      if (!parts.length || values.some(v => v === null)) throw new Error('Write the payouts as numbers like 41.00 or 410.58, first place first.');
      body.payouts = { kind, values };
    }
    if (S.evEditing) body.id = S.evEditing;
    return body;
  }
  $('tr-ev-form').addEventListener('submit', async ev => {
    ev.preventDefault();
    let body;
    try { body = eventBody(); } catch (e) { say('tr-ev-status', e.message, true); return; }
    try {
      const out = await api('tracker/event-save', body);
      say('tr-ev-status', `Saved the event “${out.event.name}”.${out.event.profile ? ' ' + out.event.profile.text : ''}`);
      clearEventForm();
      await refreshAll();
    } catch (e) { say('tr-ev-status', e.message, true); }
  });
  $('tr-ev-cancel').onclick = () => { clearEventForm(); say('tr-ev-status', ''); };
  $('tr-example').onclick = async () => {
    try {
      const out = await api('tracker/event-save', { example: true });
      say('tr-ev-status', `Added “${out.event.name}”. It is an example taken from one day's screenshot: change anything that is not what you play. ${out.event.profile ? out.event.profile.text : ''}`);
      await refreshAll();
    } catch (e) { say('tr-ev-status', e.message, true); }
  };

  // ---- CSV
  $('tr-export').onclick = async () => {
    try {
      const out = await api('tracker/export', filterBody());
      const url = URL.createObjectURL(new Blob([out.csv], { type: 'text/csv' }));
      const a = make('a');
      a.href = url; a.download = out.name;
      document.body.append(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 2000);
      say('tr-csv-status', `Exported ${plural(out.rows, 'entry', 'entries')} to ${out.name}.`);
    } catch (e) { say('tr-csv-status', e.message, true); }
  };
  function closeImport() { S.csv = ''; $('tr-import').hidden = true; $('tr-import-file').value = ''; }
  $('tr-import-file').onchange = async () => {
    const file = $('tr-import-file').files[0];
    if (!file) return;
    if (file.size > S.limits.csv_chars) { say('tr-csv-status', `That file is larger than ${S.limits.csv_chars.toLocaleString('en-CA')} characters.`, true); closeImport(); return; }
    try {
      S.csv = await file.text();
      const out = await api('tracker/import-preview', { csv: S.csv });
      $('tr-import').hidden = false;
      $('tr-import-sum').textContent = `${plural(out.rows, 'row', 'rows')} read. ${out.will_add} will be added and ${out.refused_count} are refused. Nothing is saved until you press Add.`
        + (out.over_limit ? ` ${plural(out.over_limit, 'row', 'rows')} would go past the size of the log.` : '');
      const table = make('table', undefined, 'tr-table');
      table.setAttribute('aria-label', 'Rows that will be added');
      const head = make('tr');
      for (const h of ['Line', 'Date', 'Event', 'Bullets', 'Paid', 'Cashed', 'Bounties']) { const th = make('th', h); th.scope = 'col'; head.append(th); }
      const thead = make('thead');
      thead.append(head);
      table.append(thead);
      const body = make('tbody');
      for (const r of out.add) {
        const tr = make('tr');
        tr.append(make('td', String(r.line)), make('td', r.day), make('td', `${r.name} (${r.currency})`), make('td', String(r.bullets)), make('td', money(r.bullets * (r.buy_in + r.fee))), make('td', money(r.cashed)), make('td', money(r.bounty)));
        body.append(tr);
      }
      table.append(body);
      $('tr-import-rows').replaceChildren(out.add.length ? table : make('p', 'No row can be added.', 'fine'));
      $('tr-import-refused').replaceChildren(...out.refused.map(r => make('li', `Line ${r.line}: ${r.reason}`)));
      if (out.truncated) $('tr-import-refused').append(make('li', 'Only the first 200 of each list are shown; the counts above are complete.'));
      $('tr-import-yes').disabled = !out.will_add || out.over_limit > 0;
      $('tr-import-yes').textContent = `Add ${plural(out.will_add, 'row', 'rows')}`;
      say('tr-csv-status', '');
    } catch (e) { say('tr-csv-status', e.message, true); closeImport(); }
  };
  $('tr-import-yes').onclick = async () => {
    $('tr-import-yes').disabled = true;
    try {
      const out = await api('tracker/import-commit', { csv: S.csv, confirm: true });
      closeImport();
      say('tr-csv-status', `Added ${plural(out.added, 'entry', 'entries')}; ${out.refused} refused.`);
      S.offset = 0;
      await refreshAll();
    } catch (e) { say('tr-csv-status', e.message, true); $('tr-import-yes').disabled = false; }
  };
  $('tr-import-no').onclick = () => { closeImport(); say('tr-csv-status', 'Import cancelled. Nothing was saved.'); };

  // ---- opening and closing the page
  async function openPage() {
    if (S.open) return;
    S.open = true;
    if (!$('journal-view').hidden) $('jv-close').click();
    for (const id of ['src-library', 'src-players']) $(id).setAttribute('aria-pressed', 'false');
    $('src-played').setAttribute('aria-pressed', 'true');
    $('played-panel').hidden = true;
    $('hand-list').hidden = true;
    if (window.Leaks) Leaks.close();
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    $('hand-empty').hidden = true;
    view().hidden = false;
    if (!$('tr-date').value) $('tr-date').value = today();
    $('tr-title').focus({ preventScroll: true });
    view().scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    try { await refreshAll(); } catch (e) { say('tr-status', e.message, true); }
    if (window.TrackerImport) window.TrackerImport.opened();
  }
  function closePage(resume) {
    S.open = false;
    if (window.TrackerImport) window.TrackerImport.closed();
    view().hidden = true;
    if (resume) { if (window.HandsUI && !HandsUI.resume()) HandsUI.syncEmpty(); $('src-played').click(); }
  }
  $('tr-open').onclick = () => { if (location.hash === '#hands/results') openPage(); else location.hash = '#hands/results'; };
  $('tr-close').onclick = () => { if (location.hash === '#hands/results') history.replaceState(null, '', '#hands'); closePage(true); };
  for (const id of ['src-library', 'src-played', 'src-players', 'jv-open']) $(id).addEventListener('click', () => { if (S.open) { S.open = false; view().hidden = true; } });
  function route() {                                                // the HUD links here: #hands/results
    if (location.hash.split('/').slice(0, 2).join('/') === '#hands/results') openPage();
    else if (S.open && /^#hands\/winrate/.test(location.hash)) { S.open = false; view().hidden = true; }         // "Hands from this tournament" opens the Win rate page
    else if (location.hash.split('/')[0] === '#hud') refreshHud();
  }
  window.addEventListener('hashchange', route);
  window.addEventListener('beforeunload', e => { if (S.open && (S.editing || $('tr-cashed').value || $('tr-note').value)) { e.preventDefault(); e.returnValue = ''; } });

  // ---------------------------------------------------------------- 3. the one tile on the HUD
  async function refreshHud() {
    const line = $('hud-tourney');
    if (!line) return;
    try {
      const d = new Date();
      const out = await api('tracker/summary', { month: `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}` });
      line.hidden = !out.has;
      if (!out.has) return;
      $('hud-tourney-link').textContent = `Tournament results: ${out.sentence}`;
      $('hud-tourney-caution').textContent = out.caution ? `(${out.caution})` : '';
    } catch (e) { line.hidden = true; }
  }
  if (document.readyState === 'complete') route(); else document.addEventListener('DOMContentLoaded', route);

  window.TrackerUI = { open: openPage, refreshHud };
})();
