'use strict';
/* Tournament results from hand histories (docs/TOURNEY_IMPORT_SPEC.md): two sections of the Tournament results page, built here with DOM calls and added to the page that
   static/tracker.js owns, plus one line on the Win rate page.
   1. "Tournaments found in your hands": each tournament number in the imported hands that is not in the log is a PROPOSAL. The hands do not hold the finishing place or the prize,
      so the form is pre-filled with what is known and the person types the rest (or ticks "no cash") and presses Add. Nothing is added without that press; "Add all as no cash"
      asks first. A proposal can be dismissed (the server remembers it).
   2. "ROI by buy-in, site, month and format": sums from the person's own log, with a range only from 30 entries and its method named.
   3. On the Win rate page, filtered to one tournament, the money result the log holds is shown next to the chip result.
   Everything the person or a file wrote goes in with textContent. Money is whole cents, read with integer arithmetic. The page gives no advice and predicts nothing. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const api = (path, body) => window.api(path, body);
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const money = cents => { const a = Math.abs(cents); return `${cents < 0 ? '-' : ''}${Math.floor(a / 100).toLocaleString('en-CA')}.${String(a % 100).padStart(2, '0')}`; };
  const plainMoney = cents => money(cents).replace(/,/g, '');
  const parseCents = text => { const m = /^(\d{1,9})(?:\.(\d{1,2}))?$/.exec(text.trim()); return m ? Number(m[1]) * 100 + Number((m[2] || '0').padEnd(2, '0')) : null; };
  const whole = (text, name) => {
    const t = text.trim();
    if (!t) return null;
    if (!/^\d{1,9}$/.test(t)) throw new Error(`${name} must be a whole number or empty.`);
    return Number(t);
  };
  const num = n => Number(n).toLocaleString('en-CA');
  const pct = (x, digits = 1) => `${(x * 100).toFixed(digits)}%`;
  const when = iso => (iso ? iso.replace('T', ' ').replace('Z', '') : '');
  const S = { found: null, showDismissed: false, ticket: 0, roiTicket: 0, autoFind: false, busy: false, open: false };

  // ---------------------------------------------------------------- 1. tournaments found in the hands
  const section = make('section', undefined, 'ti ti-found');
  section.id = 'ti-found';
  section.setAttribute('aria-labelledby', 'ti-found-title');
  const title = make('h3', 'Tournaments found in your hands');
  title.id = 'ti-found-title';
  const intro = make('p', 'Hand histories you imported carry each tournament\'s number, and often its buy-in, but not where you finished or what it paid. So every tournament found here is a proposal: '
    + 'check it, type the place, the field size and what you cashed (or tick "No cash"), and press Add. Nothing is added to your log until you press Add. Only you can see this.', 'fine ti-intro');
  const tools = make('div', undefined, 'buttons ti-tools');
  const findBtn = make('button', 'Find tournaments in my hands', 'secondary small');
  findBtn.type = 'button';
  const dismissedLabel = make('label', undefined, 'ti-check');
  const dismissedBox = document.createElement('input');
  dismissedBox.type = 'checkbox';
  dismissedLabel.append(dismissedBox, document.createTextNode(' Show dismissed ones'));
  tools.append(findBtn, dismissedLabel);
  const status = make('p', undefined, 'fine');
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  const rules = make('details', undefined, 'tr-details');
  const bulk = make('div', undefined, 'ti-bulk');
  bulk.hidden = true;
  const list = make('ul', undefined, 'tr-list ti-list');
  section.append(title, intro, tools, status, rules, bulk, list);

  function say(text, bad) { status.textContent = text || ''; status.classList.toggle('error', Boolean(bad)); }
  const field = (labelText, id, attrs) => {
    const label = make('label');
    const input = document.createElement(attrs && attrs.tag ? attrs.tag : 'input');
    input.id = id;
    if (!attrs || !attrs.tag) input.type = (attrs && attrs.type) || 'text';
    if (attrs && attrs.inputmode) input.inputMode = attrs.inputmode;
    if (attrs && attrs.max) input.maxLength = attrs.max;
    label.append(document.createTextNode(labelText), input);
    return [label, input];
  };

  function facts(p) {
    const lines = [];
    const worth = p.buy_in_total === null ? 'Buy-in not in the hands' : `Buy-in ${money(p.buy_in_total)}${p.currency ? ' ' + p.currency : ''} in total${p.buy_in_parts.length > 1 ? ` (written as ${p.buy_in_parts.map(money).join(' + ')})` : ''}`;
    if (p.hands) {
      lines.push(`${plural(p.hands, 'hand', 'hands')} in your imported history${p.hands_unbalanced ? ` (${plural(p.hands_unbalanced, 'hand', 'hands')} whose chips did not add up are counted but not trusted for the stack)` : ''}. `
        + `${p.first_at ? `First ${when(p.first_at)}, last ${when(p.last_at)} (time as written in the hand text).` : 'The hands carry no time.'}`);
      lines.push(worth + '.');
      lines.push(p.last_stack === null ? 'Your last recorded stack is not known.'
        : p.bust ? `The last hand shows you busting: you started it with chips and ended with ${p.last_stack === 0 ? 'none' : String(p.last_stack)}.` : `Your last recorded stack: ${num(p.last_stack)} chips. The history simply stops after that hand: it does not say whether you went on.`);
      lines.push(p.reentries ? `Re-entries detected: ${p.reentries}. ${p.reentry_stacks.map(r => `Seated again with ${num(r.stack)} chips${r.at ? ' at ' + when(r.at) : ''}${r.matches_start === true ? ' (the starting stack)' : r.matches_start === false ? ` (the starting stack was ${num(p.starting_stack)})` : ''}`).join('; ')}.`
        : 'No re-entry detected in these hands.');
      if (p.reentries_differ) lines.push(`The summary file says ${p.summary_reentries} re-entries; the hands show ${p.reentries}. The form uses the summary's number: change it if it is wrong.`);
    } else lines.push(`No hands of this tournament are imported; this comes from a summary file alone. ${worth}.`);
    if (p.bounty_hh !== null) lines.push(`Bounties you collected: ${money(p.bounty_hh)}${p.currency ? ' ' + p.currency : ''} (${p.bounty_label}).`);
    if (p.summary) {
      const s = p.summary;
      const bits = [s.place !== null ? `place ${num(s.place)}${s.entrants ? ' of ' + num(s.entrants) : ''}` : '', s.prize !== null ? `prize ${money(s.prize)}` : '', s.bounty !== null ? `bounties ${money(s.bounty)}` : ''].filter(Boolean);
      lines.push(`From a summary file (${s.source}): ${bits.length ? bits.join(', ') : 'no place or prize understood'}. Anything it did not give is blank below.`);
    }
    return lines;
  }

  function proposalItem(p) {
    const li = make('li', undefined, 'tr-item ti-item');
    li.dataset.tournament = p.tournament_id;
    const head = make('div', undefined, 'tr-head');
    head.append(make('strong', p.name || `Tournament #${p.tournament_id}`), make('span', `${p.site || 'site not named'} · tournament #${p.tournament_id}${p.day ? ' · ' + p.day : ''}`, 'fine'));
    if (p.from_summary) head.append(make('span', 'from a summary file', 'pill'));
    if (p.bust) head.append(make('span', 'last hand: bust', 'pill'));
    if (p.dismissed) head.append(make('span', 'dismissed', 'pill'));
    li.append(head);
    for (const line of facts(p)) li.append(make('p', line, 'tr-line'));
    const row = make('div', undefined, 'tr-tools');
    if (p.dismissed) {
      const undo = make('button', 'Bring it back', 'secondary small');
      undo.type = 'button';
      undo.onclick = async () => { try { await api('tracker/tourneys/dismiss', { site: p.site, tournament_id: p.tournament_id, undo: true }); await find(); } catch (e) { say(e.message, true); } };
      row.append(undo);
    } else {
      const review = make('button', 'Review and add…', 'primary small');
      review.type = 'button';
      review.setAttribute('aria-label', `Review and add tournament ${p.tournament_id}`);
      review.onclick = () => toggleForm(li, p);
      const dismiss = make('button', 'Dismiss', 'secondary small');
      dismiss.type = 'button';
      dismiss.setAttribute('aria-label', `Dismiss tournament ${p.tournament_id}`);
      dismiss.onclick = async () => { try { await api('tracker/tourneys/dismiss', { site: p.site, tournament_id: p.tournament_id }); await find(); say(`Dismissed tournament #${p.tournament_id}. “Show dismissed ones” brings it back.`); } catch (e) { say(e.message, true); } };
      row.append(review, dismiss);
    }
    li.append(row);
    return li;
  }

  function toggleForm(li, p) {
    const old = li.querySelector('.ti-form');
    if (old) { old.remove(); return; }
    const f = p.form;
    const form = make('form', undefined, 'tr-form ti-form');
    form.setAttribute('aria-label', `Add tournament ${p.tournament_id} to the log`);
    const grid = make('div', undefined, 'tr-grid');
    const n = k => `ti-${p.tournament_id}-${k}`;
    const [lName, iName] = field('Name', n('name'), { max: 80 });
    const [lDay, iDay] = field('Date', n('day'), { type: 'date' });
    const [lBuy, iBuy] = field('Buy-in (to the prize pool)', n('buyin'), { inputmode: 'decimal' });
    const [lFee, iFee] = field('Fee', n('fee'), { inputmode: 'decimal' });
    const lCur = make('label');
    const iCur = document.createElement('select');
    iCur.id = n('cur');
    for (const c of ['', 'CAD', 'USD', 'EUR', 'GBP']) { const o = document.createElement('option'); o.value = c; o.textContent = c || 'Choose'; iCur.append(o); }
    lCur.append(document.createTextNode('Currency'), iCur);
    const [lBul, iBul] = field('Bullets', n('bullets'), { inputmode: 'numeric' });
    const [lField, iField] = field('Field size (optional)', n('field'), { inputmode: 'numeric' });
    const [lPlace, iPlace] = field('Finishing place (optional)', n('place'), { inputmode: 'numeric' });
    const [lCash, iCash] = field('Cashed', n('cashed'), { inputmode: 'decimal' });
    const [lBounty, iBounty] = field('Bounties won', n('bounty'), { inputmode: 'decimal' });
    const [lTags, iTags] = field('Tags (separated by commas)', n('tags'), { max: 300 });
    iName.value = f.name; iDay.value = f.day || '';
    iBuy.value = f.buy_in === null ? '' : plainMoney(f.buy_in); iFee.value = f.fee === null ? '' : plainMoney(f.fee);
    iCur.value = f.currency || ''; iBul.value = String(f.bullets);
    iField.value = f.field === null ? '' : String(f.field); iPlace.value = f.place === null ? '' : String(f.place);
    iCash.value = f.cashed === null ? '' : plainMoney(f.cashed); iBounty.value = f.bounty === null ? '' : plainMoney(f.bounty);
    iTags.value = f.tags.join(', ');
    grid.append(lName, lDay, lBuy, lFee, lCur, lBul, lField, lPlace, lCash, lBounty, lTags);
    const noCashLabel = make('label', undefined, 'ti-check');
    const noCash = document.createElement('input');
    noCash.type = 'checkbox';
    noCash.id = n('nocash');
    noCash.checked = f.cashed === 0;
    noCashLabel.append(noCash, document.createTextNode(' No cash (it did not pay me anything)'));
    const hint = make('p', `${p.buy_in_total !== null && f.buy_in === null ? `The hands give a total of ${money(p.buy_in_total)} but not how it splits into buy-in and fee: type both. ` : ''}`
      + `${p.from_summary ? 'The place, field and cash below come from a summary file: check them. ' : 'The place, the field size and the cash are not in the hands: type them, or tick No cash. '}Nothing is added until you press Add.`, 'fine');
    const buttons = make('div', undefined, 'buttons');
    const add = make('button', 'Add to my log', 'primary small');
    add.type = 'submit';
    const cancel = make('button', 'Cancel', 'secondary small');
    cancel.type = 'button';
    cancel.onclick = () => form.remove();
    buttons.append(add, cancel);
    const msg = make('p', undefined, 'fine');
    msg.setAttribute('role', 'status');
    form.append(grid, noCashLabel, hint, buttons, msg);
    iCash.addEventListener('input', () => { if (iCash.value.trim()) noCash.checked = false; });
    noCash.addEventListener('change', () => { if (noCash.checked) iCash.value = ''; });
    form.addEventListener('submit', async ev => {
      ev.preventDefault();
      if (S.busy) return;
      let body;
      try {
        const buy = parseCents(iBuy.value), fee = parseCents(iFee.value);
        if (buy === null || fee === null) throw new Error('Enter the buy-in and the fee as amounts like 9.00 (0.00 if there is none).');
        if (!iCur.value) throw new Error('Choose the currency.');
        if (!iDay.value) throw new Error('Enter the date.');
        if (!/^\d{1,3}$/.test(iBul.value.trim())) throw new Error('Bullets must be a whole number from 1 to 100.');
        body = { site: p.site, tournament_id: p.tournament_id, name: iName.value.trim(), day: iDay.value, buy_in: buy, fee, currency: iCur.value, bullets: Number(iBul.value),
                 field: whole(iField.value, 'Field size'), place: whole(iPlace.value, 'Finishing place'), tags: iTags.value.split(',').map(t => t.trim()).filter(Boolean) };
        if (iBounty.value.trim()) { const b = parseCents(iBounty.value); if (b === null) throw new Error('Enter bounties as an amount like 2.75.'); body.bounty = b; }
        if (noCash.checked) body.no_cash = true;
        else {
          const c = iCash.value.trim() ? parseCents(iCash.value) : null;
          if (c === null) throw new Error('Type what you cashed as an amount like 48.00, or tick No cash.');
          body.cashed = c;
        }
      } catch (e) { msg.textContent = e.message; msg.classList.add('error'); return; }
      S.busy = true;
      add.disabled = true;
      try {
        const out = await api('tracker/tourneys/add', body);
        const added = `Added to your log: ${out.entry.name}, paid ${money(out.entry.paid)}, returned ${money(out.entry.returned)}, net ${money(out.entry.net)} ${out.entry.currency}.`;
        say(added);
        await Promise.all([find(true, added), window.TrackerPage ? window.TrackerPage.refresh() : null]);
      } catch (e) { msg.textContent = e.message; msg.classList.add('error'); add.disabled = false; } finally { S.busy = false; }
    });
    li.append(form);
    iCash.focus({ preventScroll: true });
  }

  function drawBulk(out) {
    bulk.replaceChildren();
    const open = out.proposals.filter(p => p.bust && !p.dismissed && !(p.summary && p.summary.prize));
    const busts = open.filter(p => p.day && p.form.buy_in !== null && p.form.fee !== null && p.form.currency);      // the same test the server applies: a bust with a known date, buy-in, fee and currency
    const unsure = open.length - busts.length;
    bulk.hidden = !busts.length;
    if (!busts.length) return;
    bulk.append(make('p', `${plural(busts.length, 'tournament', 'tournaments')} ${busts.length === 1 ? 'ends' : 'end'} with you busting. A bust is not always a miss: a tournament you finished in the money needs its prize typed (use Review and add for that one). `
      + `For the others you can add them all with a cash of 0.00 and the place and field left blank.${unsure ? ` ${plural(unsure, 'more busted tournament', 'more busted tournaments')} cannot be added this way because the hands do not give the buy-in, fee or currency: use Review and add and type them.` : ''}`, 'fine'));
    const go = make('button', `Add ${busts.length} as no cash…`, 'secondary small');
    go.type = 'button';
    go.onclick = () => {
      if (bulk.querySelector('.tr-ask')) return;
      const box = make('div', undefined, 'tr-ask');
      box.setAttribute('role', 'alertdialog');
      const text = `Add ${plural(busts.length, 'tournament', 'tournaments')} to your log with a cash of 0.00? Each keeps its buy-in from the hands and the bounties the text shows; the place and field stay blank.`;
      box.setAttribute('aria-label', text);
      const p = make('p', text);
      const row = make('div', undefined, 'buttons');
      const yes = make('button', 'Add them', 'primary small'), no = make('button', 'Not now', 'secondary small');
      yes.type = no.type = 'button';
      no.onclick = () => box.remove();
      yes.onclick = async () => {
        yes.disabled = true;
        try {
          const res = await api('tracker/tourneys/add-no-cash', { items: busts.map(b => ({ site: b.site, tournament_id: b.tournament_id })), confirm: true });
          box.remove();
          const done = `Added ${plural(res.added, 'tournament', 'tournaments')} as no cash.${res.skipped.length ? ` ${res.skipped.length} not added: ${res.skipped.slice(0, 5).map(s => `#${s.tournament_id} (${s.reason})`).join('; ')}.` : ''}`;
          say(done);
          await Promise.all([find(true, done), window.TrackerPage ? window.TrackerPage.refresh() : null]);
        } catch (e) { p.textContent = e.message; p.classList.add('error'); yes.disabled = false; }
      };
      row.append(yes, no);
      box.append(p, row);
      bulk.append(box);
      no.focus({ preventScroll: true });
    };
    bulk.append(go);
  }

  async function find(quiet, note) {
    const ticket = ++S.ticket;
    if (!quiet) say('Looking through your imported hands…');
    try {
      const out = await api('tracker/tourneys/find', { include_dismissed: S.showDismissed });
      if (ticket !== S.ticket) return;
      S.found = out;
      list.replaceChildren(...out.proposals.map(proposalItem));
      rules.replaceChildren(make('summary', 'How busts and re-entries are decided'), make('p', out.bust_rule, 'fine'), make('p', out.reentry_rule, 'fine'));
      drawBulk(out);
      const parts = [`${plural(out.total, 'tournament', 'tournaments')} to look at`, out.in_log ? `${out.in_log} already in your log` : '', out.dismissed ? `${out.dismissed} dismissed` : '',
                     out.summaries ? `${plural(out.summaries, 'summary file', 'summary files')} read` : ''].filter(Boolean);
      say((note ? note + ' ' : '') + (out.hands_tournaments || out.summaries ? `${parts.join(', ')}.` : 'No tournament hands or summary files are imported yet. Import hand-history files from the Hands tab (Import hand histories), then press Find.'));
    } catch (e) { if (ticket === S.ticket) say(e.message, true); }
  }
  findBtn.onclick = () => find();
  dismissedBox.onchange = () => { S.showDismissed = dismissedBox.checked; find(); };

  // ---------------------------------------------------------------- 2. ROI by buy-in, site, month and format
  const roi = make('section', undefined, 'ti ti-roi');
  roi.id = 'ti-roi';
  roi.setAttribute('aria-labelledby', 'ti-roi-title');
  const roiTitle = make('h3', 'ROI by buy-in, site, month and format');
  roiTitle.id = 'ti-roi-title';
  const roiStanding = make('p', undefined, 'fine');
  const roiBody = make('div', undefined, 'ti-roi-body');
  const roiDefs = make('details', undefined, 'tr-details');
  roi.append(roiTitle, roiStanding, roiBody, roiDefs);

  function cell(text, cls) { return make('td', text, cls); }
  function roiTable(caption, rows, wide) {
    const wrap = make('div', undefined, 'tr-tablewrap ti-scroll');
    wrap.tabIndex = 0;
    wrap.setAttribute('role', 'region');
    wrap.setAttribute('aria-label', caption);
    const table = make('table', undefined, 'tr-table ti-table');
    table.append(make('caption', caption));
    const head = make('tr');
    for (const h of ['Group', 'Entries', 'Re-entries', 'Total cost', 'Total returned', 'Profit', 'ROI', 'In the money', 'Average finish', 'Biggest cash', 'Range of the true ROI']) {
      const th = make('th', h);
      th.scope = 'col';
      head.append(th);
    }
    const thead = make('thead');
    thead.append(head);
    const body = make('tbody');
    for (const r of rows) {
      const tr = make('tr');
      if (!r.enough) tr.className = 'ti-few';
      const th = make('th', r.label);
      th.scope = 'row';
      tr.append(th, cell(String(r.entries)), cell(String(r.reentries)), cell(money(r.cost)), cell(money(r.returned)), cell(money(r.profit)),
                cell(r.roi === null ? 'none' : (r.enough ? pct(r.roi) : `${pct(r.roi)} (too few to say)`), r.enough ? '' : 'ti-few-roi'),
                cell(r.itm === null ? 'none' : `${pct(r.itm)} (${r.cashes} of ${r.entries})`),
                cell(r.avg_finish === null ? 'not known' : `top ${(r.avg_finish * 100).toFixed(0)}% (${plural(r.avg_finish_n, 'entry', 'entries')})`),
                cell(r.biggest_cash === null ? 'none' : money(r.biggest_cash)),
                cell(r.range ? `${(r.range.low * 100).toFixed(0)}% to ${(r.range.high * 100).toFixed(0)}%: ${r.range.method === 'model' ? 'model' : `bootstrap, ${num(r.range.resamples)} resamples, seed ${r.range.seed}`}` : (r.enough ? 'none' : 'too few to say'), 'ti-range'));
      body.append(tr);
    }
    table.append(thead, body);
    wrap.append(table);
    return wrap;
  }
  function renderRoi(out) {
    roiBody.replaceChildren();
    roiStanding.textContent = out.standing;
    if (!out.all) { roiBody.append(make('p', 'No entries match these filters, so there is nothing to sum.', 'fine')); roiDefs.replaceChildren(); return; }
    const cur = out.currency;
    roiBody.append(make('p', `Entries in ${cur}. A row with fewer than ${out.min_entries} entries shows its ROI as "too few to say" and no range. A table wider than the screen slides sideways.`, 'fine'));
    roiBody.append(roiTable(`All entries (${cur})`, [out.all]));
    roiBody.append(roiTable(`By buy-in (buy-in plus fee of one bullet, ${cur})`, out.by_band));
    roiBody.append(roiTable('By site', out.by_site));
    roiBody.append(roiTable('By month', out.by_month));
    if (out.by_format.length) {
      roiBody.append(roiTable('By format tag', out.by_format));
      if (out.format_note) roiBody.append(make('p', out.format_note, 'fine'));
    } else roiBody.append(make('p', 'By format tag: none of your entries is tagged bounty, freezeout or re-entry yet (add the tag to an entry to see it here).', 'fine'));
    roiDefs.replaceChildren(make('summary', 'What these columns mean'), ...out.definitions.map(d => { const p = make('p', undefined, 'fine'); p.append(make('strong', `${d.name}. `), document.createTextNode(d.text)); return p; }));
  }
  async function refreshRoi() {
    const ticket = ++S.roiTicket;
    try {
      const out = await api('tracker/roi', window.TrackerPage ? window.TrackerPage.filters() : {});
      if (ticket === S.roiTicket) renderRoi(out);
    } catch (e) { if (ticket === S.roiTicket) { roiBody.replaceChildren(make('p', e.message, 'fine error')); } }
  }

  // ---------------------------------------------------------------- 3. the Win rate page: the money result beside the chip result
  const money_line = make('p', undefined, 'fine ti-wr-money');
  money_line.id = 'ti-wr-money';
  money_line.hidden = true;
  async function showMoney() {
    const m = /^#hands\/winrate\?(?:.*&)?tournament_id=(\d{1,20})(?:&|$)/.exec(location.hash);
    if (!m || !$('wr-headline')) { money_line.hidden = true; return; }
    if (money_line.parentNode !== $('wr-headline').parentNode) $('wr-headline').before(money_line);
    try {
      const out = await api('tracker/tourneys/result', { tournament_id: m[1] });
      if (!out.found) { money_line.hidden = false; money_line.textContent = `Money result: tournament #${m[1]} is not in your Tournament results log yet (the chips below are not money).`; return; }
      const parts = out.totals.map(t => `paid ${money(t.paid)}, returned ${money(t.returned)} (${money(t.cashed)} cashed, ${money(t.bounty)} bounties), net ${money(t.net)} ${t.currency}`);
      const e = out.entries[0];
      money_line.textContent = `Money result from your Tournament results log for tournament #${m[1]}: ${parts.join('; ')}${e.place ? `; finished ${num(e.place)}${e.field ? ' of ' + num(e.field) : ''}` : ''}.`;
      money_line.hidden = false;
    } catch (e) { money_line.hidden = true; }
  }

  // ---------------------------------------------------------------- hooks and wiring
  function mount() {
    const anchor = $('tr-results-title');
    if (anchor && !section.isConnected) anchor.before(section);
    const defs = $('tr-defs');
    if (defs && !roi.isConnected) defs.closest('details').after(roi);
  }
  mount();
  window.TrackerRoi = { refresh: refreshRoi };
  window.TrackerImport = {
    opened() { S.open = true; mount(); if (S.autoFind) { S.autoFind = false; find(); } else if (S.found) find(true); },
    closed() { S.open = false; },
  };
  document.addEventListener('tracker-find', () => { S.autoFind = true; if (S.open) { S.autoFind = false; find(); } });
  window.addEventListener('hashchange', showMoney);
  const chips = $('wr-chips');
  if (chips) new MutationObserver(showMoney).observe(chips, { childList: true });
  if (/^#hands\/winrate/.test(location.hash)) setTimeout(showMoney, 400);
})();
