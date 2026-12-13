'use strict';
/* Tournament variance (docs/ROI_SIM_SPEC.md): the "Variance" section of the Tournament results page. The arithmetic is on the server (tvariance.py, /api/tracker/variance/*);
   this file reads the form, asks, and draws the answer: tiles, a table, and a fan chart built with SVG DOM calls. Every number is labelled exact, simulated (with its run
   count and seed) or approximate by the server's own words. Text goes in with textContent only. Money is whole cents, read with integer arithmetic. The page gives no advice
   and predicts nothing. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const api = (path, body) => window.api(path, body);
  const SVGNS = 'http://www.w3.org/2000/svg';
  const COUNTS = [100, 250, 500, 1000, 2500];
  const money = cents => { const a = Math.abs(cents); return `${cents < 0 ? '-' : ''}${Math.floor(a / 100).toLocaleString('en-CA')}.${String(a % 100).padStart(2, '0')}`; };
  const parseCents = text => { const m = /^\$?(\d{1,9})(?:\.(\d{1,2}))?$/.exec(text.trim()); return m ? Number(m[1]) * 100 + Number((m[2] || '0').padEnd(2, '0')) : null; };
  const wholeText = (text, name, low, high) => {
    const t = text.trim().replace(/,/g, '');
    if (!/^\d{1,9}$/.test(t) || Number(t) < low || Number(t) > high) throw new Error(`${name} must be a whole number from ${low.toLocaleString('en-CA')} to ${high.toLocaleString('en-CA')}.`);
    return Number(t);
  };
  const S = { events: [], paid: null, loaded: false, busy: false, ticket: 0 };
  const say = (text, bad) => { const n = $('tv-status'); n.textContent = text || ''; n.classList.toggle('error', Boolean(bad)); };
  const pct = (x, d = 0) => `${(x * 100).toFixed(d)}%`;

  // ---- reading the form
  function assumptions() {
    const buy = parseCents($('tv-buyin').value);
    const feeText = $('tv-fee').value.trim();
    const fee = feeText ? parseCents(feeText) : 0;
    if (buy === null || fee === null) throw new Error('Enter the buy-in and the fee as amounts like 23.00 (0.00 if there is none).');
    const field = wholeText($('tv-field').value, 'The field size', 2, 100000);
    const roiText = $('tv-roi').value.trim();
    if (!/^[+-]?\d{1,3}(?:\.\d{1,2})?$/.test(roiText) || Number(roiText) < -50 || Number(roiText) > 200) throw new Error('The assumed ROI must be a number from -50 to 200.');
    const seedText = $('tv-seed').value.trim();
    const entries = COUNTS.filter(n => $(`tv-n-${n}`).checked);
    if (!entries.length) throw new Error('Choose at least one number of entries to simulate.');
    const body = { buy_in: buy, fee, field, currency: $('tv-currency').value, roi: Number(roiText), entries, seed: seedText ? wholeText(seedText, 'The seed', 0, 2147483647) : 1,
                   unit: $('tv-unit').value, payouts_text: $('tv-payouts').value };
    const top = $('tv-top').value.trim();
    if (top) {
      if (!/^\d{1,3}(?:\.\d{1,2})?$/.test(top) || Number(top) <= 0 || Number(top) > 100) throw new Error('The percent of the field paid must be above 0 and at most 100.');
      body.top_percent = Number(top);
    }
    return body;
  }
  function actualBody(cost) {
    const e = $('tv-a-entries').value.trim(), c = $('tv-a-cashes').value.trim(), r = $('tv-a-returned').value.trim();
    if (!e && !c && !r) return null;
    if (!e || !c || !r) throw new Error('Results so far need all three: entries, entries with a cash and the total returned (or clear them).');
    const returned = parseCents(r);
    if (returned === null) throw new Error('The total returned must be an amount like 1,250.00 without the comma.');
    const body = { entries: wholeText(e, 'Entries so far', 1, 10000), cashes: wholeText(c, 'Entries with a cash', 0, 10000), returned };
    if (S.paid !== null) body.paid = S.paid;
    return body;
  }
  for (const id of ['tv-a-entries', 'tv-a-cashes', 'tv-a-returned']) $(id).addEventListener('input', () => { S.paid = null; });

  // ---- quick fill, events, results from the log
  $('tv-quick').onclick = async () => {
    try {
      const buy = parseCents($('tv-buyin').value);
      const field = wholeText($('tv-field').value, 'The field size', 2, 100000);
      if (buy === null || buy <= 0) throw new Error('Enter the buy-in first: the quick fill shares the prize pool (buy-in times field).');
      const top = $('tv-top').value.trim();
      const body = { buy_in: buy, field };
      if (top) {
        if (!/^\d{1,3}(?:\.\d{1,2})?$/.test(top) || Number(top) <= 0 || Number(top) > 100) throw new Error('The percent of the field paid must be above 0 and at most 100.');
        body.top_percent = Number(top);
      }
      const out = await api('tracker/variance/defaults', body);
      $('tv-unit').value = 'amounts';
      $('tv-payouts').value = out.text;
      say(`Filled: ${out.note}. First place ${money(Math.round(out.first))}, last paid place ${money(Math.round(out.last))}.`);
    } catch (e) { say(e.message, true); }
  };
  function fillEventList() {
    const keep = $('tv-event').value;
    const first = document.createElement('option');
    first.value = '';
    first.textContent = 'Choose a logged event';
    $('tv-event').replaceChildren(first, ...S.events.map(e => {
      const o = document.createElement('option');
      o.value = e.id;
      o.textContent = e.usable ? e.name : `${e.name} (no field size or payouts logged)`;
      return o;
    }));
    $('tv-event').value = S.events.some(e => e.id === keep) ? keep : '';
  }
  $('tv-use-event').onclick = () => {
    const ev = S.events.find(e => e.id === $('tv-event').value);
    if (!ev) { say('Choose a logged event first.', true); return; }
    if (!ev.usable) { say(`“${ev.name}” has no field size or no payout table in your log, so there is nothing to fill from. Add them under Events above.`, true); return; }
    $('tv-buyin').value = money(ev.buy_in).replace(/,/g, '');
    $('tv-fee').value = money(ev.fee).replace(/,/g, '');
    $('tv-currency').value = ev.currency;
    $('tv-field').value = String(ev.field);
    $('tv-unit').value = 'amounts';
    $('tv-top').value = '';
    $('tv-payouts').value = ev.payouts_text;
    say(`Filled from “${ev.name}”: ${ev.field.toLocaleString('en-CA')} entries, ${ev.places} places paid.`);
  };
  async function loadLog(eventId) {
    const out = await api('tracker/variance/prefill', eventId ? { event: eventId } : {});
    S.events = out.events;
    fillEventList();
    return out.actual;
  }
  $('tv-fill-actual').onclick = async () => {
    try {
      const a = await loadLog($('tv-event').value);
      if (!a) { say('There are no entries in your log to fill from.', true); return; }
      $('tv-a-entries').value = String(a.entries);
      $('tv-a-cashes').value = String(a.cashes);
      $('tv-a-returned').value = money(a.returned).replace(/,/g, '');
      S.paid = a.paid;
      if (!$('tv-buyin').value.trim()) $('tv-currency').value = a.currency;
      say(`Filled from your log (${a.currency}): ${a.entries.toLocaleString('en-CA')} bullets in ${a.logged_entries.toLocaleString('en-CA')} entries, ${a.cashes} with a cash, ${money(a.returned)} returned for ${money(a.paid)} paid in.`);
    } catch (e) { say(e.message, true); }
  };
  $('tv-clear-actual').onclick = () => { for (const id of ['tv-a-entries', 'tv-a-cashes', 'tv-a-returned']) $(id).value = ''; S.paid = null; say('Results so far cleared.'); };

  // ---- saving
  $('tv-save').onclick = async () => {
    try {
      const body = assumptions();
      const out = await api('tracker/variance/save', { assumptions: body });
      say(`Saved these assumptions (${out.saved}). Nothing else is kept: not the answer, not your results so far.`);
    } catch (e) { say(e.message, true); }
  };
  $('tv-forget').onclick = async () => {
    try {
      const out = await api('tracker/variance/forget', {});
      say(out.forgotten ? 'The saved assumptions are deleted.' : 'There were no saved assumptions.');
    } catch (e) { say(e.message, true); }
  };
  function applySaved(a) {
    $('tv-buyin').value = money(a.buy_in).replace(/,/g, '');
    $('tv-fee').value = money(a.fee || 0).replace(/,/g, '');
    $('tv-currency').value = a.currency || 'CAD';
    $('tv-field').value = String(a.field);
    $('tv-roi').value = String(a.roi === undefined ? 0 : a.roi);
    $('tv-seed').value = String(a.seed === undefined ? 1 : a.seed);
    $('tv-unit').value = a.unit || 'amounts';
    $('tv-top').value = a.top_percent ? String(a.top_percent) : '';
    $('tv-payouts').value = a.payouts_text || '';
    for (const n of COUNTS) $(`tv-n-${n}`).checked = !a.entries || a.entries.includes(n);
  }

  // ---- drawing the answer
  const node = (tag, attrs, text) => { const e = document.createElementNS(SVGNS, tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); if (text !== undefined) e.textContent = text; return e; };
  function tile(name, value, note) {
    const d = make('div', undefined, 'tr-tile');
    d.append(make('span', name, 'tr-name'), make('strong', value, 'tr-value'));
    if (note) d.append(make('span', note, 'fine'));
    return d;
  }
  function renderChart(rows, cur) {
    const box = $('tv-chart');
    box.replaceChildren();
    const pts = [{ n: 0, p2: 0, p15: 0, p50: 0, p85: 0, p97: 0 }, ...rows.map(r => ({ n: r.entries, p2: r.profit.p2_5, p15: r.profit.p15, p50: r.profit.p50, p85: r.profit.p85, p97: r.profit.p97_5 }))];
    const W = 640, H = 270, L = 70, R = 14, T = 14, B = 30;
    const lo = Math.min(0, ...pts.map(p => p.p2)), hi = Math.max(0, ...pts.map(p => p.p97)), span = hi - lo || 1;
    const last = pts[pts.length - 1].n || 1;
    const x = n => L + (W - L - R) * (n / last), y = v => T + (H - T - B) * (1 - (v - lo) / span);
    const svg = node('svg', { viewBox: `0 0 ${W} ${H}`, class: 'tr-svg tv-svg', role: 'img',
                              'aria-label': `Profit in ${cur} after 0 to ${last} entries: the middle 70% and 95% of simulated runs and the median. The same numbers are in the table below.` });
    for (const v of [...new Set([lo, 0, hi])]) {
      svg.append(node('line', { x1: L, x2: W - R, y1: y(v).toFixed(1), y2: y(v).toFixed(1), class: v === 0 ? 'tr-zero' : 'tr-grid-line' }),
                 node('text', { x: L - 6, y: (y(v) + 4).toFixed(1), class: 'tr-axis', 'text-anchor': 'end' }, money(v)));
    }
    const band = (a, b, cls) => {
      const top = pts.map(p => `${x(p.n).toFixed(1)},${y(p[a]).toFixed(1)}`), bottom = pts.slice().reverse().map(p => `${x(p.n).toFixed(1)},${y(p[b]).toFixed(1)}`);
      return node('polygon', { points: [...top, ...bottom].join(' '), class: cls });
    };
    svg.append(band('p97', 'p2', 'tv-band95'), band('p85', 'p15', 'tv-band70'));
    svg.append(node('polyline', { points: pts.map(p => `${x(p.n).toFixed(1)},${y(p.p50).toFixed(1)}`).join(' '), class: 'tr-line-path' }));
    for (const p of pts) {
      svg.append(node('text', { x: x(p.n).toFixed(1), y: H - 8, class: 'tr-axis', 'text-anchor': p.n === 0 ? 'start' : p.n === last ? 'end' : 'middle' }, p.n === 0 ? '0' : p.n.toLocaleString('en-CA')));
      if (p.n) svg.append(node('circle', { cx: x(p.n).toFixed(1), cy: y(p.p50).toFixed(1), r: 3, class: 'tr-dot' }));
    }
    box.append(svg);
  }
  function addRow(tr, cells, th) {
    for (const c of cells) { const cell = make(th ? 'th' : 'td', c); if (th) cell.scope = 'col'; tr.append(cell); }
  }
  function renderRows(rows, cur, cost) {
    const table = make('table', undefined, 'tr-table');
    table.setAttribute('aria-label', `Simulated profit in ${cur} by number of entries`);
    const thead = make('thead'), head = make('tr');
    addRow(head, ['Entries', 'Middle 70% of profit', '95% range of profit', 'Median', 'Chance of a loss', 'Longest stretch without a cash (median, 95th percentile)',
                  'Risk-of-ruin style figure'], true);
    thead.append(head);
    const body = make('tbody');
    for (const r of rows) {
      const tr = make('tr'), p = r.profit;
      addRow(tr, [r.entries.toLocaleString('en-CA'), `${money(p.p15)} to ${money(p.p85)}`, `${money(p.p2_5)} to ${money(p.p97_5)}`, money(p.p50), pct(r.p_loss),
                  `${r.dry_median} and ${r.dry_p95} entries`, `${r.ruin_bankroll_costs.toLocaleString('en-CA')} entry costs (${money(r.ruin_bankroll_amount)} ${cur})`]);
      body.append(tr);
    }
    table.append(thead, body);
    $('tv-rows').replaceChildren(table);
  }
  function render(out) {
    const cur = out.inputs.currency, e = out.exact, i = out.inputs;
    $('tv-out').hidden = false;
    $('tv-sim').textContent = `Simulated figures: ${out.sim.text} Exact figures come from the model's formulas with no randomness.`;
    $('tv-exact').replaceChildren(
      tile('Expected return per entry (exact)', `${money(e.expected_return)} ${cur}`, `ROI ${e.expected_roi_percent.toFixed(1)}% on a cost of ${money(i.cost)} (buy-in plus fee). Model: ${out.model.text}.`),
      tile('Standard deviation per entry (exact)', `${money(e.sd)} ${cur}`, `${e.sd_costs.toFixed(2)} entry costs, for one entry's return.`),
      tile('Chance of a cash (exact)', pct(e.p_cash, 2), `${i.places_paid.toLocaleString('en-CA')} places paid of ${i.field.toLocaleString('en-CA')}.`),
      tile('Chance of a top-three finish (exact)', pct(e.p_top3, 2), `First place alone: ${pct(e.p_first, 3)}.`));
    $('tv-legend').textContent = 'Simulated profit after each number of entries: the line is the median, the darker band the middle 70% of runs, the lighter band the middle 95%. Zero is the line where the runs are even.';
    renderChart(out.rows, cur);
    renderRows(out.rows, cur, i.cost);
    $('tv-dry-note').textContent = `Longest stretch without a cash: ${out.dry.label}. ${out.dry.text}`;
    $('tv-ruin-note').textContent = `Risk-of-ruin style figure: ${out.ruin.label}. ${out.ruin.text}`;
    $('tv-tell').textContent = `Approximate. ${out.tell.text} With a standard deviation of ${out.tell.sd_costs.toFixed(2)} entry costs, the 95% range of the measured ROI is narrower than plus or minus 20 points `
      + `after about ${out.tell.points_20.toLocaleString('en-CA')} entries, and narrower than plus or minus 10 points after about ${out.tell.points_10.toLocaleString('en-CA')} entries.`;
    const a = out.actual;
    $('tv-actual-box').hidden = !a;
    if (a) {
      $('tv-actual').textContent = `${a.entries.toLocaleString('en-CA')} entries, ${a.cashes} with a cash, ${money(a.returned)} ${cur} returned for ${money(a.paid)} paid in: net ${money(a.net)}, ROI ${a.roi_percent.toFixed(1)}%. `
        + `${a.percentile_text} ${a.range_text}`;
    }
    $('tv-standing').textContent = out.standing;
    const total = i.prize_total, pool = i.buy_ins_total;
    if (total !== pool) $('tv-standing').textContent += ` The payout table adds up to ${money(total)} ${cur}; buy-ins times field come to ${money(pool)} ${cur}.`;
  }
  $('tv-form').addEventListener('submit', async ev => {
    ev.preventDefault();
    if (S.busy) return;
    let body;
    try {
      body = assumptions();
      body.actual = actualBody(body.buy_in + body.fee);
    } catch (e) { say(e.message, true); return; }
    S.busy = true;
    $('tv-run').disabled = true;
    say('Working it out…');
    const ticket = ++S.ticket;
    try {
      const out = await api('tracker/variance/run', body);
      if (ticket !== S.ticket) return;
      render(out);
      say(`Done: ${out.sim.runs.toLocaleString('en-CA')} simulated runs, seed ${out.sim.seed}.`);
    } catch (e) { say(e.message, true); } finally { S.busy = false; $('tv-run').disabled = false; }
  });

  // ---- opening the section loads the saved assumptions and the log's events, once
  $('tv-box').addEventListener('toggle', async () => {
    if (!$('tv-box').open || S.loaded) return;
    S.loaded = true;
    try {
      await loadLog('');
      const saved = await api('tracker/variance/load', {});
      if (saved.assumptions) { applySaved(saved.assumptions); say('Your saved assumptions are filled in.'); }
    } catch (e) { say(e.message, true); S.loaded = false; }
  });
  window.TrackerVariance = { render };
})();
