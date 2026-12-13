'use strict';
/* Solver tab: "Solved hands". Walks the tree of a stored solve (from "Solve this hand") one node at a time, and lets the person
   lock the strategy at nodes of the first betting round and solve again ("the best replies around a strategy you fixed"). */
(function () {
  const SV = window.SolverView;
  const { mk } = SV;
  const q = id => document.getElementById(id);
  const S = { solve: null, steps: [], head: null, view: null, token: 0, info: null, locks: null, draft: {}, names: {}, picked: null, job: null, original: null, resolved: null, children: {}, draftRs: null };
  let nodeView = null;
  const WHO = ['out-of-position', 'in-position'];
  const refOf = steps => steps.map(s => ('a' in s ? `a${s.a}` : `c${s.card}`)).join('.');
  const stepsFromRef = ref => (ref ? ref.split('.').map(p => (p[0] === 'a' ? { a: Number(p.slice(1)) } : { card: p.slice(1) })) : []);
  const LIVE = ['queued', 'running', 'stopping'];

  async function list(keep, steps) {
    let rows;
    try { rows = (await api('solve/list', {})).solves.filter(r => !['queued', 'running', 'stopping'].includes(r.status) && r.has_state); } catch (err) { q('sd-error').textContent = err.message; return; }
    const pick = q('sd-pick');
    pick.replaceChildren(...rows.map(r => {
      const gap = r.exploitability_pct == null ? '?' : `${(+r.exploitability_pct).toFixed(2)}% of the pot`;
      const kind = r.kind === 'locked' ? 'locked' : r.kind === 'resolve' ? 're-solved from frozen ranges' : r.kind === 'size' ? 'size search' : '';
      const o = mk('option', `${r.title || r.hand_ref} · ${r.street} · ${r.locked || kind === 'locked' ? `distance from best replies ${gap}` : gap} · ${r.status}${kind && kind !== 'locked' ? ` · ${kind}` : ''}`);
      o.value = r.id;
      return o;
    }));
    if (!rows.length) { pick.append(mk('option', 'No finished solves yet')); q('sd-info').textContent = 'Solve a hand from the Hands tab first.'; hideAll(); q('sd-locks').hidden = true; return; }
    pick.value = keep && rows.some(r => r.id === keep) ? keep : rows[0].id;
    if (!S.solve || S.solve !== pick.value || keep) { S.solve = pick.value; S.steps = (steps || []).map(x => ({ ...x })); S.draft = null; await fetchNode(); }
  }
  function hideAll() { q('sd-node').hidden = true; q('sd-chance').hidden = true; q('sd-end').hidden = true; q('sd-crumbs').replaceChildren(); }

  async function fetchNode() {
    const token = ++S.token;
    q('sd-error').textContent = '';
    try {
      const out = await api('solve/node', { solve: S.solve, steps: S.steps });
      if (token !== S.token) return;
      S.head = out.header; S.view = out.view; S.info = out.solve; S.locks = out.locks || { locked: false, locks: {} };
      S.resolved = out.resolved || null; S.children = out.children || {};
      if (S.draft === null || S.draft === undefined) {                      // a newly opened solve: its own locks are the starting draft
        S.draft = {};
        for (const [key, rows] of Object.entries(S.locks.locks || {})) S.draft[key] = { rows: JSON.parse(JSON.stringify(rows)), rule: '' };
        S.names = { ...(S.locks.names || {}) };
      }
      const locked = Boolean(S.locks.locked);
      const rv = S.resolved;
      q('sd-info').textContent = rv
        ? `Re-solved ${out.solve.street} sub-tree: ${out.solve.exploitability_pct == null ? '?' : (+out.solve.exploitability_pct).toFixed(2)}% of the pot after ${out.solve.iterations} iterations, ${rv.label}${out.solve.compute && out.solve.compute.label ? `. Computed with ${out.solve.compute.label}` : ''}.`
        : locked
        ? `${out.solve.street} solve with locked strategies after ${out.solve.iterations} iterations: it shows the best replies around a strategy you fixed, not an exploitability${out.solve.compute && out.solve.compute.label ? `. Computed with ${out.solve.compute.label}` : ''}.`
        : `${out.solve.street} solve, exploitability ${out.solve.exploitability_pct == null ? '?' : (+out.solve.exploitability_pct).toFixed(2)}% of the pot after ${out.solve.iterations} iterations${out.solve.compute && out.solve.compute.label ? `, computed with ${out.solve.compute.label}` : ''}.`;
      const iso = out.header && out.header.isomorphism;
      if (iso) q('sd-info').textContent += ` Suit isomorphism ${iso.used ? 'used' : 'not used'}: ${iso.why}`;
      render();
    } catch (err) {
      if (token !== S.token) return;
      q('sd-error').textContent = err.message;
      hideAll();
    }
  }

  function crumbs() {
    const v = S.view, box = q('sd-crumbs');
    box.replaceChildren();
    const back = mk('button', 'Back', 'secondary small');
    back.type = 'button';
    back.disabled = !S.steps.length;
    back.onclick = () => { S.steps.pop(); fetchNode(); };
    const top = mk('button', 'Start', 'secondary small');
    top.type = 'button';
    top.disabled = !S.steps.length;
    top.onclick = () => { S.steps = []; fetchNode(); };
    box.append(top, back, mk('span', `Board ${v.board.join(' ')}${v.trail.length ? ` · ${v.trail.join(' › ')}` : ''}`));
  }

  // ---------- locks ----------
  const firstStreet = () => S.steps.every(s => 'a' in s);
  const keyOf = steps => 'root' + steps.map(s => `/${s.a}`).join('');
  const stepsOf = key => key.split('/').slice(1).map(x => ({ a: Number(x) }));
  const comboClass = (p, name) => { const i = S.head.hands[p].indexOf(name); return i < 0 ? null : S.head.classes[p][i]; };
  const mixText = (labels, row) => labels.map(l => `${l} ${Math.round((row[l] || 0) * 100)}%`).join(', ');

  function curKey() { return S.view && S.view.entry && firstStreet() ? keyOf(S.steps) : null; }
  function normalised(row, labels) {
    const t = labels.reduce((n, l) => n + (row[l] || 0), 0);
    const out = {};
    for (const l of labels) out[l] = +((row[l] || 0) / (t || 1)).toFixed(8);
    return out;
  }
  const nameFor = key => S.names[key] || (key === 'root' ? 'The first decision' : key);

  function renderLockList() {
    const keys = Object.keys(S.draft || {}).sort();
    const box = q('sd-locks');
    const numbers = q('sd-lock-numbers');
    const locked = Boolean(S.locks && S.locks.locked);
    box.hidden = !keys.length && !locked;
    q('sd-lock-text').textContent = locked ? S.locks.text : (keys.length ? 'These locks are not solved yet. Press "Solve again with these locks" to find the best replies around them.' : '');
    numbers.replaceChildren(...SV.lockSentences(locked ? S.locks : null).map(t => mk('li', t)));
    q('sd-lock-list').replaceChildren(...keys.map(key => {
      const li = mk('li');
      const d = S.draft[key];
      const n = Object.keys(d.rows).length;
      li.append(mk('span', `${nameFor(key)}: ${n} hand${n === 1 ? '' : 's'} locked`));
      const open = mk('button', 'Open', 'secondary small');
      open.type = 'button';
      open.onclick = () => { S.steps = stepsOf(key); fetchNode(); };
      const rm = mk('button', 'Remove', 'secondary small');
      rm.type = 'button';
      rm.onclick = () => { delete S.draft[key]; render(); };
      li.append(open, rm);
      return li;
    }));
    q('sd-lock-solve').disabled = !keys.length || Boolean(S.job);
    q('sd-lock-clear').disabled = !keys.length;
  }

  function setNodeRows(key, rows, rule) {
    S.draft[key] = { rows, rule: rule || '' };
    S.names[key] = S.view.trail.length && keyOf(S.steps) === key ? S.view.trail.join(' › ') : nameFor(key);
  }

  // every hand with a strategy at this node, as {combo: {label: p}} from the solved strategy on screen (rounded; presets use exact values)
  function solvedRows(entry) {
    const p = entry.player, rows = {};
    S.head.hands[p].forEach((name, i) => {
      if (!entry.strategy || !entry.strategy[i]) return;
      const row = {};
      entry.actions.forEach((a, k) => { row[a.label] = entry.strategy[i][k]; });
      rows[name] = normalised(row, entry.actions.map(a => a.label));
    });
    return rows;
  }
  // the draft's mix for each combo (class entries expanded), falling back to nothing
  function draftMix(key, entry) {
    const p = entry.player, d = S.draft[key].rows, out = {};
    S.head.hands[p].forEach((name, i) => {
      const row = d[name] || d[S.head.classes[p][i]];
      if (row) out[name] = row;
    });
    return out;
  }

  async function preset(name) {
    const key = curKey();
    q('sd-lock-rule').textContent = '';
    try {
      const out = await api('solve/lock-draft', { solve: S.solve, key, preset: name });
      setNodeRows(key, out.rows, out.rule);
      render();
    } catch (err) { q('sd-error').textContent = err.message; }
  }

  function alwaysAction(entry, label) {
    const key = curKey(), rows = {};
    for (const name of Object.keys(solvedRows(entry))) rows[name] = Object.fromEntries(entry.actions.map(a => [a.label, a.label === label ? 1 : 0]));
    setNodeRows(key, rows, `Every hand takes ${label} every time.`);
    render();
  }

  function scaleBetting(entry, percent) {
    const key = curKey();
    const types = entry.actions.map(a => a.type);
    const labels = entry.actions.map(a => a.label);
    const aggressive = types.map(t => t === 'bet' || t === 'raise');
    const passive = types.findIndex(t => t === 'check' || t === 'call');
    const start = S.draft[key] ? draftMix(key, entry) : solvedRows(entry);
    const rows = {};
    for (const [name, row] of Object.entries(start)) {
      let agg = 0, rest = 0;
      labels.forEach((l, i) => { if (aggressive[i]) agg += row[l] || 0; else rest += row[l] || 0; });
      const target = Math.min(1, agg * percent / 100);
      const out = {};
      labels.forEach((l, i) => {
        if (aggressive[i]) out[l] = agg > 0 ? (row[l] || 0) * target / agg : 0;
        else if (rest > 1e-12) out[l] = (row[l] || 0) * (1 - target) / rest;
        else out[l] = i === passive ? 1 - target : 0;
      });
      rows[name] = normalised(out, labels);
    }
    setNodeRows(key, rows, `Betting and raising are scaled to ${percent}% of their solved frequency for every hand (never above 100%); the rest goes to the other actions in their solved proportions. A hand that never bets in the solve still never bets.`);
    render();
  }

  function renderHandEditor(entry) {
    const box = q('sd-lock-hand');
    box.replaceChildren();
    const key = curKey();
    const cls = S.picked;
    if (!cls || !S.draft[key]) { box.append(mk('p', 'Click a hand in the grid to set how that hand mixes its actions.', 'fine')); return; }
    const p = entry.player;
    const combos = S.head.hands[p].filter((n, i) => S.head.classes[p][i] === cls);
    if (!combos.length) { box.append(mk('p', `${cls} is not in this range.`, 'fine')); return; }
    const labels = entry.actions.map(a => a.label);
    const mix = draftMix(key, entry);
    const first = mix[combos[0]] || {};
    box.append(mk('strong', `${cls}: mix for all ${combos.length} combo${combos.length === 1 ? '' : 's'} (percent, adds up to 100)`));
    const inputs = [];
    const form = mk('div', undefined, 'sd-lock-mix');
    labels.forEach(l => {
      const label = mk('label', `${l} `);
      const input = mk('input');
      input.type = 'number'; input.min = '0'; input.max = '100'; input.step = '1'; input.inputMode = 'numeric';
      input.value = String(Math.round((first[l] || 0) * 100));
      input.setAttribute('aria-label', `${cls} ${l} percent`);
      label.append(input);
      form.append(label);
      inputs.push(input);
    });
    const msg = mk('p', '', 'fine');
    const go = mk('button', `Lock ${cls}`, 'secondary small');
    go.type = 'button';
    go.onclick = () => {
      const vals = inputs.map(i => Number(i.value));
      const sum = vals.reduce((a, b) => a + b, 0);
      if (vals.some(v => !(v >= 0)) || Math.abs(sum - 100) > 0.5) { msg.textContent = `The percentages add up to ${sum}, not 100.`; return; }
      const row = normalised(Object.fromEntries(labels.map((l, i) => [l, vals[i] / 100])), labels);
      const d = S.draft[key].rows;
      for (const c of combos) delete d[c];
      d[cls] = row;
      S.draft[key].rule = S.draft[key].rule || '';
      render();
    };
    box.append(form, go, msg);
  }

  function renderLockEdit() {
    const key = curKey();
    const sec = q('sd-lockedit');
    const entry = S.view && S.view.entry;
    sec.hidden = !entry || !entry.freq && !(S.draft && S.draft[key]);
    if (sec.hidden) return;
    if (!firstStreet()) { sec.hidden = true; return; }
    const info = q('sd-lockedit-info'), body = q('sd-lockedit-body'), add = q('sd-lock-add');
    const has = Boolean(S.draft && S.draft[key]);
    info.textContent = has
      ? `The ${WHO[entry.player]} player's strategy is fixed here for ${Object.keys(S.draft[key].rows).length} hands; the other hands keep solving. Nothing changes until you press "Solve again with these locks".`
      : `Fix what the ${WHO[entry.player]} player does at this node, then solve again: the other decisions are re-solved as the best replies around it. The lock starts from the solved strategy here.`;
    add.hidden = has;
    body.hidden = !has;
    if (!has) return;
    q('sd-lock-rule').textContent = S.draft[key].rule || '';
    const types = entry.actions.map(a => a.type);
    const always = q('sd-lock-always');
    always.replaceChildren(mk('span', 'Whole range: ', 'fine'), ...entry.actions.map(a => {
      const b = mk('button', `Always ${a.label}`, 'secondary small');
      b.type = 'button';
      b.onclick = () => alwaysAction(entry, a.label);
      return b;
    }));
    const presets = q('sd-lock-presets');
    const mkPreset = (text, name, ok, why) => {
      const b = mk('button', text, 'secondary small');
      b.type = 'button';
      b.disabled = !ok;
      if (!ok) b.title = why;
      b.onclick = () => preset(name);
      return b;
    };
    presets.replaceChildren(mk('span', 'Presets from this solve: ', 'fine'),
      mkPreset('Never bluff here', 'never-bluff', types.some(t => t === 'bet' || t === 'raise'), 'There is no bet or raise at this node'),
      mkPreset('Never fold to this bet', 'never-fold', types.includes('fold'), 'Nobody is facing a bet at this node'),
      mkPreset('Check the whole range', 'check-all', types.includes('check'), 'This node has no check'),
      mkPreset('Back to the solved strategy', 'solved', true, ''));
    renderHandEditor(entry);
  }

  // ---------- solve again ----------
  function payloadLocks() {
    const out = {};
    for (const [key, d] of Object.entries(S.draft || {})) {
      if (!Object.keys(d.rows).length) continue;
      out[key] = {};
      for (const [hand, row] of Object.entries(d.rows)) out[key][hand] = row;
    }
    return out;
  }

  async function solveAgain() {
    const msg = q('sd-lock-msg');
    msg.textContent = '';
    msg.classList.remove('error');
    const locks = payloadLocks();
    if (!Object.keys(locks).length) { msg.textContent = 'Nothing is locked yet.'; return; }
    S.original = S.locks && S.locks.locked ? S.original : S.solve;
    q('sd-lock-solve').disabled = true;
    try {
      const r = await api('solve/lock-start', { solve: S.solve, locks, target: 1, budget: 300 });
      S.job = r.id;
      msg.textContent = r.reused ? 'These locks were solved before: opening that solve.' : 'Queued: it solves like any other job.';
      poll(r.id, S.solve);
    } catch (err) { msg.textContent = err.message; msg.classList.add('error'); q('sd-lock-solve').disabled = false; }
  }

  async function poll(id, parent) {
    const msg = q('sd-lock-msg');
    for (;;) {
      let s;
      try { s = await api('solve/status', { solve: id }); } catch (err) { msg.textContent = err.message; S.job = null; return; }
      if (!['queued', 'running', 'stopping'].includes(s.status)) {
        S.job = null;
        if (s.status === 'error') { msg.textContent = s.note || 'The solve failed.'; msg.classList.add('error'); renderLockList(); return; }
        msg.textContent = 'Done. Opened beside the original: the comparison is below.';
        S.draft = null;
        S.solve = id;
        await list(id);
        await compareWith(parent, id);
        return;
      }
      msg.textContent = s.status === 'queued' ? `Waiting in the queue${s.queue_position ? ` (position ${s.queue_position})` : ''}.` : `Solving: iteration ${s.iterations}${s.exploitability_pct != null ? `, ${(+s.exploitability_pct).toFixed(2)}% of the pot from best replies` : ''}.`;
      await new Promise(r => setTimeout(r, 1000));
    }
  }

  async function compareWith(a, b) {
    const box = q('sd-compare');
    try {
      const r = await api('solve/compare', { a, b });
      box.replaceChildren(mk('h3', 'Compared with the original solve'));
      const inner = mk('div');
      box.append(inner);
      SV.renderLockCompare(inner, r.locks || null);
      if (!r.locks) inner.append(mk('p', 'These two solves have no locks to compare.', 'fine'));
      box.append(mk('p', r.note, 'fine'));
      box.hidden = false;
    } catch (err) { box.hidden = false; box.replaceChildren(mk('p', err.message, 'rv-error')); }
  }

  function renderBanner() {
    const b = q('sd-banner');
    b.hidden = !S.resolved;
    if (S.resolved) {
      const r = S.resolved;
      q('sd-banner-text').textContent = `${r.banner} Board ${r.board.join(' ')}, pot ${r.pot}.${r.parent_title ? ` From: ${r.parent_title}.` : ''}`;
      q('sd-banner-back').disabled = !r.parent_id;
    }
    const kids = q('sd-children'), here = S.children[refOf(S.steps)] || [];
    kids.hidden = !here.length;
    kids.replaceChildren();
    if (here.length) {
      kids.append(`This node has been re-solved (${here.length}): `);
      for (const c of here) {
        const open = mk('button', `${c.kind === 'size' ? 'Size ' : ''}${c.title}${c.exploitability_pct == null ? '' : ` (${(+c.exploitability_pct).toFixed(2)}%)`}`, 'secondary small');
        open.type = 'button';
        open.onclick = () => openSolve(c.id, []);
        kids.append(open, ' ');
      }
    }
  }
  function markChildren() {
    const items = q('sd-actions').children;
    (S.view.entry.actions || []).forEach((a, i) => {
      const here = S.children[refOf([...S.steps, { a: i }])];
      if (here && here.length && items[i] && !items[i].querySelector('.sd-resolved-badge')) items[i].append(mk('span', 're-solved', 'sd-resolved-badge'));
    });
  }

  function render() {
    const v = S.view;
    hideAll();
    crumbs();
    renderBanner();
    renderLockList();
    if (v.chance) {
      q('sd-chance').hidden = false;
      q('sd-chance-title').textContent = `Pick the ${v.chance.street} card`;
      q('sd-cards').replaceChildren(...v.chance.cards.map(c => {
        const b = mk('button', c.card, 'secondary');
        b.type = 'button';
        if (c.solved_as && c.solved_as !== c.card) b.title = `Same as ${c.solved_as} by suit symmetry`;
        b.onclick = () => { S.steps.push({ card: c.card }); fetchNode(); };
        return b;
      }));
      return;
    }
    if (!v.entry) {
      q('sd-end').hidden = false;
      q('sd-end').textContent = SV.END_TEXT[v.end] || 'The hand ends here.';
      return;
    }
    q('sd-node').hidden = false;
    if (!nodeView) nodeView = SV.nodeView('sd');
    nodeView.resetPick();
    S.picked = null;
    const res = { players: S.head.players, hands: S.head.hands, classes: S.head.classes };
    nodeView.render(res, v.entry, {
      step(child, action, index) { S.steps.push({ a: index }); fetchNode(); },
      picked(name) { S.picked = name; renderLockEdit(); },
    });
    renderLockEdit();
    renderResolve();
    markChildren();
    paintLocked();
  }

  // outline the hand classes whose strategy is fixed at this node
  function paintLocked() {
    const key = curKey();
    if (!nodeView || !nodeView.grid) return;
    const entry = S.view.entry, p = entry.player;
    const fixed = new Set();
    if (key && S.draft && S.draft[key]) {
      for (const name of Object.keys(S.draft[key].rows)) fixed.add(name.length === 4 ? comboClass(p, name) : name);
    }
    for (const name of HandGrid.CLASSES) nodeView.grid.cells[name].classList.toggle('sd-locked-cell', fixed.has(name));
  }

  // ---------- re-solve from here ----------
  const pctList = text => text.split(/[,\s]+/).filter(Boolean).map(x => Number(x) / 100);
  const pctText = list => list.map(x => +(x * 100).toFixed(3)).join(', ');
  const resolveBody = () => ({ solve: S.solve, steps: S.steps });

  function renderResolve() {
    const form = q('sd-rs-form');
    S.draftRs = null;
    form.hidden = true;
    q('sd-rs-msg').textContent = '';
    q('sd-rs-table').hidden = true;
    q('sd-rs-open').hidden = false;
    q('sd-resolve').hidden = !(S.view && S.view.entry);
    const here = S.children[refOf(S.steps)];
    if (here && here.some(c => c.kind === 'size')) showSizeTable();
  }

  async function openResolve() {
    const msg = q('sd-rs-msg');
    msg.textContent = '';
    msg.classList.remove('error');
    try {
      const d = await api('solve/resolve-draft', resolveBody());
      S.draftRs = d;
      const st = d.sizes[d.street] || {};
      q('sd-rs-bets').value = pctText(st.bets || []);
      q('sd-rs-raises').value = pctText(st.raises || []);
      q('sd-rs-cap').value = String(st.max_raises || 0);
      q('sd-rs-allin').checked = Boolean(st.allin);
      const sides = d.ranges;
      q('sd-rs-ranges').textContent = `${d.frozen} Ranges at this node: out of position ${sides.oop.combos} hands, in position ${sides.ip.combos} hands (limit ${d.limit} per player). Board ${d.board.join(' ')}, pot ${d.pot}, stacks ${d.stack}. Sizes below apply to the ${d.street} from here${d.street === 'river' ? '' : '; later streets keep the sizes of the solve'}.`;
      q('sd-rs-form').hidden = false;
      q('sd-rs-open').hidden = true;
      q('sd-rs-search').disabled = !d.can_size_search;
    } catch (err) { msg.textContent = err.message; msg.classList.add('error'); }
  }

  function resolveSizes() {
    const d = S.draftRs, st = {};
    st.bets = pctList(q('sd-rs-bets').value);
    st.raises = pctList(q('sd-rs-raises').value);
    st.max_raises = Number(q('sd-rs-cap').value);
    st.allin = q('sd-rs-allin').checked;
    if ([...st.bets, ...st.raises].some(x => !(x > 0 && x <= 10))) throw new Error('Sizes are percentages of the pot from 2 to 1000.');
    return { [d.street]: st };
  }

  async function waitFor(ids, msg) {
    for (;;) {
      const rows = await Promise.all(ids.map(id => api('solve/status', { solve: id })));
      if (rows.every(r => !LIVE.includes(r.status))) return rows;
      const live = rows.filter(r => LIVE.includes(r.status));
      const r = live.find(x => x.status === 'running') || live[0];
      msg.textContent = r.status === 'queued' ? `Waiting in the queue${r.queue_position ? ` (position ${r.queue_position})` : ''}. ${live.length} left.` : `Solving: iteration ${r.iterations}${r.exploitability_pct != null ? `, ${(+r.exploitability_pct).toFixed(2)}% of the pot, within this sub-tree, ranges frozen` : ''}. ${live.length} left.`;
      await new Promise(res => setTimeout(res, 1000));
    }
  }

  async function runResolve() {
    const msg = q('sd-rs-msg');
    msg.classList.remove('error');
    try {
      const body = { ...resolveBody(), sizes: resolveSizes(), target: Number(q('sd-rs-target').value) || 1, budget: Number(q('sd-rs-budget').value) || 300 };
      q('sd-rs-go').disabled = true;
      const r = await api('solve/resolve-start', body);
      msg.textContent = r.reused ? 'This re-solve exists already: opening it.' : 'Queued: it solves like any other job.';
      const [done] = await waitFor([r.id], msg);
      if (done.status === 'error') throw new Error(done.note || 'The re-solve failed.');
      await openSolve(r.id, []);
    } catch (err) { msg.textContent = err.message; msg.classList.add('error'); }
    q('sd-rs-go').disabled = false;
  }

  async function runSearch() {
    const msg = q('sd-rs-msg');
    msg.classList.remove('error');
    try {
      const sizes = pctList(q('sd-rs-sizes').value);
      if (!sizes.length) throw new Error('Give at least one size, as a percentage of the pot.');
      q('sd-rs-search').disabled = true;
      const r = await api('solve/size-search', { ...resolveBody(), size_list: sizes, target: Number(q('sd-rs-target').value) || 1, budget: Number(q('sd-rs-budget').value) || 300 });
      msg.textContent = `Queued ${r.started.length} re-solves, one per size, with the same budget each.`;
      await showSizeTable(r.started.map(x => x.id), msg);
    } catch (err) { msg.textContent = err.message; msg.classList.add('error'); }
    q('sd-rs-search').disabled = !(S.draftRs && S.draftRs.can_size_search);
  }

  async function showSizeTable(ids, msg) {
    const table = q('sd-rs-table');
    const token = S.token;
    for (;;) {
      const t = await api('solve/size-table', resolveBody());
      if (token !== S.token) return;
      renderSizeTable(table, t);
      if (!t.running) { if (msg) msg.textContent = 'Done. Every size was solved from the same frozen ranges.'; return; }
      if (msg && ids) await waitFor(ids, msg).catch(() => null);
      else await new Promise(res => setTimeout(res, 1000));
    }
  }

  function renderSizeTable(table, t) {
    table.hidden = !t.rows.length;
    const head = mk('tr');
    for (const h of ['Size (% of pot)', "Bettor's value", "Other player: fold / call / raise", 'Time (s)', `Convergence (${t.label})`, '']) head.append(mk('th', h));
    const caption = mk('caption', t.frozen);
    table.replaceChildren(caption, head, ...t.rows.map(r => {
      const tr = mk('tr');
      const mix = r.mix ? `${Math.round(r.mix.fold * 100)}% / ${Math.round(r.mix.call * 100)}% / ${Math.round(r.mix.raise * 100)}%` : (r.status === 'done' || r.status === 'stopped' ? 'never bets' : '');
      const value = r.bettor_value == null ? (LIVE.includes(r.status) ? r.status : '') : `${r.bettor_value.toFixed(1)} chips (${r.bettor})`;
      const conv = r.exploitability_pct == null ? '' : `${(+r.exploitability_pct).toFixed(2)}% of the pot`;
      for (const c of [`${+(r.size * 100).toFixed(2)}%`, value, mix, String(r.seconds), conv]) tr.append(mk('td', c));
      const td = mk('td');
      if (!LIVE.includes(r.status)) {
        const b = mk('button', 'Open', 'secondary small');
        b.type = 'button';
        b.onclick = () => openSolve(r.id, []);
        td.append(b);
      }
      tr.append(td);
      return tr;
    }));
  }

  async function openSolve(id, steps) {
    S.solve = id; S.steps = steps || []; S.draft = null;
    q('sd-compare').hidden = true;
    await list(id, steps);
  }

  async function open(id, steps) {
    location.hash = '#solver-tab/solved';
    S.steps = (steps || []).map(s => ({ ...s }));
    S.solve = id;
    S.draft = null;
    await list(id, S.steps);
  }

  q('sd-pick').addEventListener('change', () => { S.solve = q('sd-pick').value; S.steps = []; S.draft = null; q('sd-compare').hidden = true; q('sd-lock-msg').textContent = ''; fetchNode(); });
  q('sd-lock-add').addEventListener('click', async () => {
    const key = curKey();
    if (!key) return;
    q('sd-error').textContent = '';
    try {
      const out = await api('solve/lock-draft', { solve: S.solve, key, preset: 'solved' });
      setNodeRows(key, out.rows, out.rule);
      render();
    } catch (err) { q('sd-error').textContent = err.message; }
  });
  q('sd-lock-remove').addEventListener('click', () => { const key = curKey(); if (key) { delete S.draft[key]; render(); } });
  q('sd-lock-scale-go').addEventListener('click', () => {
    const v = Number(q('sd-lock-scale').value);
    if (!(v >= 0 && v <= 300)) { q('sd-error').textContent = 'Scale betting to a percentage from 0 to 300.'; return; }
    q('sd-error').textContent = '';
    scaleBetting(S.view.entry, v);
  });
  q('sd-lock-solve').addEventListener('click', solveAgain);
  q('sd-rs-open').addEventListener('click', openResolve);
  q('sd-rs-go').addEventListener('click', runResolve);
  q('sd-rs-search').addEventListener('click', runSearch);
  q('sd-banner-back').addEventListener('click', () => { const r = S.resolved; if (r && r.parent_id) openSolve(r.parent_id, stepsFromRef(r.node)).catch(() => null); });
  q('sd-lock-clear').addEventListener('click', () => { S.draft = {}; render(); });
  window.addEventListener('solver-tool', ev => { if (ev.detail === 'solved') list(S.solve); });
  // what the Drills tool needs for "Drill this spot": the stored solve and the way to the node on screen
  window.SolvedUI = { open, current: () => ({ solve: S.solve, steps: S.steps.map(s => ({ ...s })), node: Boolean(S.view && S.view.entry) }) };
})();
