'use strict';
/* Find the outliers (docs/OUTLIERS_SPEC.md): more cuts of the Win rate figures (position after the flop, pre-flop action, flop action, hands lost by street), a guided walk through
   five of them at #hands/winrate/walk, and a short list of saved views. It lives in its own file and attaches to the Win rate page (static/winrate.js) through one marked hook at the
   end of that file. Every number is a count or a sum from the person's own hand records, "stands out" is a stated rule against the person's own other rows (printed on the page),
   and nothing here says how to play. Every word is put in the page with textContent; the page's CSP has no inline style or script. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const api = (path, body) => window.api(path, body);
  const num = n => Number(n).toLocaleString('en-US');
  const pc = v => (v === null || v === undefined ? '–' : `${v.toFixed(1)}%`);
  const signed = (v, d) => {
    if (v === null || v === undefined) return '–';
    const x = Math.round(Math.abs(v) * 10 ** d) / 10 ** d;
    return (v > 0 && x > 0 ? '+' : v < 0 && x > 0 ? '−' : '') + x.toLocaleString('en-US', { minimumFractionDigits: d, maximumFractionDigits: d });
  };
  const STEP_IDS = ['stack', 'position', 'ip', 'preflop', 'flop'];
  const LINE_RE = /^(pf|fl|tn)_[a-z0-9_]+$/;
  const SPLITS = [['all', 'All hands'], ['hu', 'Heads-up to the flop'], ['multi', 'Multiway to the flop'], ['ip', 'In position'], ['oop', 'Out of position']];
  const CUTS = [['ip', 'Position after the flop'], ['preflop', 'Pre-flop action'], ['flop', 'Flop action'], ['lost', 'Hands lost, by street']];
  const S = { core: null, built: false, mode: 'cuts', step: 1, seen: new Set(), walk: null, cuts: null, cut: 'ip', split: 'all', views: [], ticket: 0, walkTicket: 0, viewsTicket: 0, labels: {} };

  const query = f => Object.keys(f).map(k => `${encodeURIComponent(k)}=${encodeURIComponent(f[k])}`).join('&');
  const hashFor = f => '#hands/winrate' + (Object.keys(f).length ? `?${query(f)}` : '');
  const walkHash = (step, f) => '#hands/winrate/walk' + (step === 1 ? '' : `/${step}`) + (Object.keys(f).length ? `?${query(f)}` : '');
  const route = () => {
    const m = /^#hands\/winrate\/walk(?:\/([1-5]|summary))?(?:\?|$)/.exec(location.hash);
    return m ? (m[1] === 'summary' ? 6 : m[1] ? Number(m[1]) : 1) : 0;
  };
  const filters = () => (S.core ? S.core.filters() : {});
  const rowText = r => r.label;

  // ---------------------------------------------------------------- tables
  function table(caption, cols, rows, pick, groups) {
    const scroll = make('div', undefined, 'wr-scroll wo-scroll');
    scroll.tabIndex = 0;
    scroll.setAttribute('role', 'region');
    scroll.setAttribute('aria-label', `${caption}, scrolls sideways`);
    const t = make('table', undefined, 'wr-table wo-table');
    t.append(make('caption', caption));
    const head = make('tr');
    for (const c of cols) { const th = make('th', c.h); th.scope = 'col'; head.append(th); }
    const thead = make('thead'); thead.append(head);
    const body = make('tbody');
    let group = null;
    for (const r of rows) {
      if (groups && r.group !== group) {
        group = r.group;
        const g = make('tr', undefined, 'wo-group');
        const th = make('th', group); th.colSpan = cols.length; th.scope = 'colgroup';
        g.append(th); body.append(g);
      }
      const tr = make('tr', undefined, [r.small_sample ? 'wr-thin' : '', r.mark && (r.mark.state === 'higher' || r.mark.state === 'lower') ? 'wo-marked' : ''].filter(Boolean).join(' '));
      cols.forEach((c, i) => {
        if (i === 0) {
          const th = make('th'); th.scope = 'row';
          const hasHands = (r.hands === undefined) || r.hands > 0;
          if (pick && hasHands && r.filter && Object.keys(r.filter).length) {
            const b = make('button', rowText(r), 'linkbtn wr-pick');
            b.type = 'button';
            b.setAttribute('aria-label', `Show only: ${rowText(r)} (adds a filter)`);
            b.onclick = () => pick(r);
            th.append(b);
          } else th.textContent = rowText(r);
          tr.append(th);
        } else tr.append(make('td', c.v(r)));
      });
      body.append(tr);
    }
    t.append(thead, body);
    scroll.append(t);
    const box = make('div');
    box.append(scroll, make('p', 'Scroll sideways to see every column. A row under 200 hands is a small sample; under 50 hands no bb per 100 is shown.', 'fine wr-hint'));
    return box;
  }
  const bb100 = r => (r.no_rate ? 'under 50 hands' : signed(r.bb100, 1));
  const adj100 = r => (r.no_rate ? 'under 50 hands' : signed(r.adj_bb100, 1));
  const sample = r => (r.small_sample ? (r.hands ? 'small sample' : '') : '');
  const COLS = {
    stat: [{ h: 'Row' }, { h: 'Hands', v: r => num(r.hands) }, { h: 'VPIP', v: r => pc(r.vpip) }, { h: 'PFR', v: r => pc(r.pfr) }, { h: 'bb per 100', v: bb100 },
      { h: 'All-in adj. bb per 100', v: adj100 }, { h: 'Won (bb)', v: r => signed(r.won_bb, 1) }],
    ip: [{ h: 'Row' }, { h: 'Hands', v: r => num(r.hands) }, { h: 'Saw the flop', v: r => pc(r.saw_flop) }, { h: 'Went to showdown', v: r => pc(r.went_sd) }, { h: 'Won at showdown', v: r => pc(r.won_sd) },
      { h: 'Won (bb)', v: r => signed(r.won_bb, 1) }, { h: 'bb per 100', v: bb100 }, { h: 'All-in adj. bb per 100', v: adj100 }],
    line: [{ h: 'Row' }, { h: 'Chances', v: r => num(r.opp) }, { h: 'Hands taken', v: r => num(r.hands) }, { h: 'Frequency', v: r => pc(r.freq) }, { h: 'Won without showdown', v: r => pc(r.won_nosd) },
      { h: 'Went to showdown', v: r => pc(r.went_sd) }, { h: 'Won at showdown', v: r => pc(r.won_sd) }, { h: 'Won (bb)', v: r => signed(r.won_bb, 1) }, { h: 'bb per 100', v: bb100 }],
  };
  COLS.group = [{ h: 'Group' }, { h: 'Hands', v: r => num(r.hands) }, { h: 'Share of hands', v: r => pc(r.share) }, { h: 'Won without showdown', v: r => pc(r.won_nosd) },
    { h: 'Went to showdown', v: r => pc(r.went_sd) }, { h: 'Won at showdown', v: r => pc(r.won_sd) }, { h: 'Won (bb)', v: r => signed(r.won_bb, 1) }, { h: 'bb per 100', v: bb100 }];
  const withMark = cols => cols.concat([{ h: 'Stands out', v: r => (r.mark ? r.mark.tag : '') }]);
  const withSample = cols => cols.concat([{ h: 'Sample', v: sample }]);

  function defsBlock(list, title) {
    const det = make('details', undefined, 'wr-defs');
    det.append(make('summary', title));
    const dl = make('dl');
    for (const x of list) dl.append(make('dt', x.term), make('dd', x.text));
    det.append(dl);
    return det;
  }
  function tabs(bar, items, current, pick, label) {
    bar.replaceChildren();
    bar.setAttribute('role', 'tablist');
    bar.setAttribute('aria-label', label);
    for (const [id, text] of items) {
      const b = make('button', text, 'wr-tab');
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(id === current));
      b.tabIndex = id === current ? 0 : -1;
      b.onclick = () => pick(id);
      b.onkeydown = e => {
        const i = items.findIndex(t => t[0] === current);
        const j = e.key === 'ArrowRight' ? (i + 1) % items.length : e.key === 'ArrowLeft' ? (i + items.length - 1) % items.length : -1;
        if (j < 0) return;
        e.preventDefault();
        pick(items[j][0]);
        const next = bar.querySelectorAll('[role="tab"]')[j];
        if (next) next.focus();
      };
      bar.append(b);
    }
  }

  // ---------------------------------------------------------------- the build: button, walk panel, saved views, cuts
  function build() {
    if (S.built) return;
    const body = $('wr-body');
    const head = body && body.parentNode && body.parentNode.querySelector('.lk-head');
    if (!body || !head) return;
    S.built = true;
    S.open = make('button', 'Find the outliers', 'secondary small');
    S.open.id = 'wo-open';
    S.open.type = 'button';
    S.open.onclick = () => { location.hash = walkHash(1, filters()); };
    head.insertBefore(S.open, $('wr-close'));
    S.walkBox = make('section', undefined, 'lr-sec wo-walk');
    S.walkBox.id = 'wo-walk';
    S.walkBox.hidden = true;
    S.walkBox.setAttribute('aria-labelledby', 'wo-walk-title');
    body.parentNode.insertBefore(S.walkBox, body);
    S.msg = make('p', undefined, 'fine wo-msg');
    S.msg.id = 'wo-msg';
    S.msg.setAttribute('role', 'status');
    S.msg.setAttribute('aria-live', 'polite');
    body.parentNode.insertBefore(S.msg, S.walkBox);
    S.viewsBox = make('div', undefined, 'lr-sec wo-views');
    S.viewsBox.id = 'wo-views';
    S.cutsBox = make('div', undefined, 'lr-sec wo-cuts');
    S.cutsBox.id = 'wo-cuts';
    const anchor = $('wr2-sec') || ($('wr-tabs') && $('wr-tabs').parentNode);
    if (anchor && anchor.parentNode) { anchor.parentNode.insertBefore(S.viewsBox, anchor.nextSibling); S.viewsBox.after(S.cutsBox); } else { body.append(S.viewsBox, S.cutsBox); }
    window.addEventListener('hashchange', () => { if (S.core && S.core.isOpen()) applyMode(true); });
  }
  const say = (text, isError) => { if (S.msg) { S.msg.textContent = text || ''; S.msg.classList.toggle('error', Boolean(isError)); } };

  function applyMode(fetchNow) {
    if (!S.built) return;
    const step = route();
    const mode = step ? 'walk' : 'cuts';
    const was = S.mode;
    S.mode = mode;
    if (mode === 'walk') S.step = step;
    $('wr-body').hidden = mode === 'walk' || Boolean(S.core.data() && S.core.data().empty && !Object.keys(filters()).length);
    S.walkBox.hidden = mode !== 'walk';
    S.open.hidden = mode === 'walk';
    if (mode === 'walk') {
      if (!S.walk || S.walkKey !== JSON.stringify(filters())) fetchWalk(); else if (was !== 'walk' || fetchNow !== 'refetch') drawWalk();
    } else if (was === 'walk' && S.walkBox) {
      S.walkBox.replaceChildren();
    }
  }

  // ---------------------------------------------------------------- saved views
  async function loadViews() {
    const ticket = ++S.viewsTicket;
    try {
      const out = await api('winrate/views', {});
      if (ticket !== S.viewsTicket) return;
      S.views = out.views;
      drawViews();
    } catch (e) { say(e.message, true); }
  }
  async function viewCall(name, body, done) {
    try {
      const out = await api(name, body);
      S.views = out.views;
      drawViews();
      if (done) done(out);
    } catch (e) { say(e.message, true); }
  }
  const filterWords = f => Object.keys(f).map(k => S.core.label(k, f[k])).join(', ');
  function drawViews() {
    const box = S.viewsBox;
    box.replaceChildren();
    box.append(make('h3', 'Saved views'));
    box.append(make('p', 'A saved view is a set of filters you marked for study. Open one to put its filters on this page; Tonight\'s plan can offer the hands in it.', 'fine'));
    const ul = make('ul', undefined, 'wo-view-list');
    ul.setAttribute('aria-label', 'Saved views');
    for (const v of S.views) {
      const li = make('li', undefined, 'wo-view');
      const open = make('button', v.name, 'linkbtn wo-view-name');
      open.type = 'button';
      open.setAttribute('aria-label', `Open the saved view ${v.name}`);
      open.onclick = () => { if (route()) location.hash = hashFor(v.filters); S.core.setFilters(v.filters); };
      li.append(open, make('span', filterWords(v.filters), 'fine wo-view-filters'));
      const rename = make('button', 'Rename', 'secondary small');
      rename.type = 'button';
      rename.onclick = () => {
        const input = make('input'); input.type = 'text'; input.value = v.name; input.maxLength = 60; input.setAttribute('aria-label', `New name for ${v.name}`);
        const ok = make('button', 'Save name', 'secondary small'); ok.type = 'button';
        const no = make('button', 'Cancel', 'secondary small'); no.type = 'button';
        ok.onclick = () => viewCall('winrate/view-rename', { id: v.id, name: input.value });
        no.onclick = () => drawViews();
        input.onkeydown = e => { if (e.key === 'Enter') ok.click(); else if (e.key === 'Escape') no.click(); };
        li.replaceChildren(input, ok, no);
        input.focus();
      };
      const del = make('button', 'Delete', 'secondary small');
      del.type = 'button';
      del.setAttribute('aria-label', `Delete the saved view ${v.name}`);
      del.onclick = () => viewCall('winrate/view-delete', { id: v.id });
      li.append(rename, del);
      ul.append(li);
    }
    if (!S.views.length) ul.append(make('li', 'No saved views yet. Add filters above and save them here, or use "Mark for study" in the walk.', 'fine'));
    box.append(ul);
    const row = make('div', undefined, 'wo-save');
    const label = make('label', 'Name ');
    const input = make('input'); input.type = 'text'; input.maxLength = 60; input.id = 'wo-view-name';
    label.append(input);
    const save = make('button', 'Save the current filters as a view', 'secondary small'); save.type = 'button'; save.id = 'wo-view-save';
    save.disabled = !Object.keys(filters()).length;
    save.onclick = () => viewCall('winrate/view-save', { name: input.value || filterWords(filters()), filters: filters() }, out => say(out.existing ? 'Those filters are already saved.' : 'Saved.'));
    row.append(label, save);
    box.append(row);
  }

  // ---------------------------------------------------------------- the cuts on the main page
  async function loadCuts() {
    const ticket = ++S.ticket;
    try {
      const out = await api('winrate/cuts', filters());
      if (ticket !== S.ticket) return;
      S.cuts = out;
      for (const k of ['preflop', 'flop']) for (const r of out[k].rows) S.labels[r.id] = r.label;
      drawCuts();
    } catch (e) { if (ticket === S.ticket) S.cutsBox.replaceChildren(make('p', e.message, 'fine')); }
  }
  const pickLine = r => S.core.setFilters(Object.assign({}, filters(), r.filter));
  function drawCuts() {
    const box = S.cutsBox, d = S.cuts;
    box.replaceChildren();
    box.append(make('h3', 'More ways to cut your results'));
    const bar = make('div', undefined, 'wr-tabs wo-tabs');
    box.append(bar);
    tabs(bar, CUTS, S.cut, id => { S.cut = id; drawCuts(); const on = S.cutsBox.querySelector('[aria-selected="true"]'); if (on) on.focus(); }, 'More ways to cut your results');
    const panel = make('div', undefined, 'wo-panel');
    panel.setAttribute('role', 'tabpanel');
    box.append(panel);
    if (!d || d.empty) { panel.append(make('p', 'No hands match these filters.', 'fine')); return; }
    if (S.cut === 'ip') {
      panel.append(table('Results by position after the flop', withSample(COLS.ip), d.ip.rows, pickLine));
    } else if (S.cut === 'lost') {
      panel.append(make('p', d.lost.text, 'wo-lost'));
      if (d.lost.rows.length) panel.append(table('Hands lost, by the street of the last chips you put in', [{ h: 'Street' }, { h: 'Hands', v: r => num(r.hands) }, { h: 'Share', v: r => pc(r.pct) },
        { h: 'Lost (bb)', v: r => signed(r.lost_bb, 1) }], d.lost.rows, null));
    } else {
      const fam = d[S.cut];
      if (S.cut === 'flop') {
        const sel = make('div', undefined, 'wo-split');
        const lab = make('label', 'Show ');
        const s = make('select'); s.id = 'wo-split';
        for (const [v, t] of SPLITS) { const o = make('option', t); o.value = v; s.append(o); }
        s.value = S.split;
        s.onchange = () => { S.split = s.value; drawCuts(); };
        lab.append(s); sel.append(lab);
        panel.append(sel);
      }
      const rows = fam.rows.map(r => {
        const x = S.cut === 'flop' && r.splits ? Object.assign({}, r, r.splits[S.split], { filter: r.splits[S.split].filter }) : r;
        return x;
      });
      panel.append(table(S.cut === 'flop' ? 'Flop action (and the turn bet after a continuation bet)' : 'Pre-flop action', withSample(COLS.line), rows, pickLine, true));
    }
    panel.append(make('p', 'Chances are the hands where that decision came up. A hand can be in more than one row. The definitions are below.', 'fine'));
    for (const n of d.notes) panel.append(make('p', n, 'fine'));
    panel.append(defsBlock(d.definitions, 'Definitions'));
  }

  // ---------------------------------------------------------------- the walk
  async function fetchWalk() {
    const ticket = ++S.walkTicket;
    S.walkKey = JSON.stringify(filters());
    if (!S.walk) S.walkBox.replaceChildren(make('p', 'Working out the cuts…', 'fine'));
    try {
      const out = await api('winrate/walk', filters());
      if (ticket !== S.walkTicket) return;
      S.walk = out;
      for (const st of out.steps) for (const r of st.rows) if (typeof r.id === 'string' && r.filter && r.filter.line) S.labels[r.id] = r.label;
      drawWalk();
    } catch (e) { if (ticket === S.walkTicket) S.walkBox.replaceChildren(make('p', e.message, 'fine')); }
  }
  function goStep(n) {
    S.seen.add(S.step);
    location.hash = n === 6 ? '#hands/winrate/walk/summary' + (Object.keys(filters()).length ? `?${query(filters())}` : '') : walkHash(n, filters());
  }
  function openHands(f) {
    location.hash = hashFor(f);
    S.core.setFilters(f);
    const go = $('wr-open-hands');
    if (go) { go.click(); go.scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' }); }
  }
  const studyName = (stepTitle, label) => `${stepTitle}: ${label}`.slice(0, 60);
  function actions(item, parent) {
    const row = make('div', undefined, 'wo-actions');
    const open = make('button', 'Open these hands', 'secondary small');
    open.type = 'button';
    open.setAttribute('aria-label', `Open these hands: ${item.label}`);
    open.onclick = () => openHands(item.filters);
    const study = make('button', 'Mark for study', 'secondary small');
    study.type = 'button';
    study.setAttribute('aria-label', `Mark for study: ${item.label}`);
    const note = make('span', undefined, 'fine wo-note');
    note.setAttribute('role', 'status');
    study.onclick = () => viewCall('winrate/view-save', { name: studyName(item.step_title, item.label), filters: item.filters }, out => { note.textContent = out.existing ? 'Already saved as a view.' : 'Saved as a view.'; study.disabled = true; });
    row.append(open, study, note);
    parent.append(row);
  }
  function rail(w) {
    const nav = make('nav'); nav.setAttribute('aria-label', 'The five cuts of the walk');
    const ol = make('ol', undefined, 'wo-rail');
    ol.setAttribute('role', 'list');
    const items = w.steps.map(s => [s.step, s.title]).concat([[6, 'Summary']]);
    for (const [n, title] of items) {
      const li = make('li', undefined, 'wo-rail-item' + (n === S.step ? ' current' : '') + (S.seen.has(n) && n !== S.step ? ' done' : ''));
      const b = make('button', undefined, 'wo-rail-btn');
      b.type = 'button';
      b.id = `wo-rail-${n}`;
      if (n === S.step) b.setAttribute('aria-current', 'step');
      b.append(make('span', S.seen.has(n) && n !== S.step ? '✓' : String(n === 6 ? '•' : n), 'wo-num'), make('span', title, 'wo-name'));
      if (S.seen.has(n) && n !== S.step) b.setAttribute('aria-label', `${title}, looked at`);
      b.onclick = () => goStep(n);
      li.append(b);
      ol.append(li);
    }
    nav.append(ol);
    return nav;
  }
  function stepView(w, step) {
    const box = make('div', undefined, 'wo-step');
    box.append(make('h4', `${step.step}. ${step.title}`), make('p', step.intro, 'fine'));
    const kind = step.id === 'stack' || step.id === 'position' ? 'stat' : step.id === 'ip' ? 'ip' : 'line';
    const pick = r => { openHands(Object.assign({}, filters(), r.filter)); };
    box.append(table(`${step.title}: your results`, withMark(COLS[kind]), step.rows, kind === 'line' ? null : null, kind === 'line'));
    if (step.group_rows && step.group_rows.length) {                  // Omaha: the starting-hand groups table (a hand can be in several groups)
      box.append(table('Starting-hand groups (Omaha): your results', withMark(COLS.group), step.group_rows, null, true), make('p', step.group_note, 'fine'));
    }
    const marked = step.rows.concat(step.group_rows || []).filter(r => r.mark);
    const list = make('ul', undefined, 'wo-marks');
    list.setAttribute('aria-label', `Rows of ${step.title} that stand out`);
    for (const r of marked) {
      const li = make('li', undefined, `wo-mark wo-${r.mark.state}`);
      li.append(make('span', r.mark.tag, `wo-tag wo-tag-${r.mark.state}`), make('span', ' ' + r.mark.sentence));
      if (r.mark.state === 'higher' || r.mark.state === 'lower') actions({ label: r.label, step_title: step.title, filters: Object.assign({}, w.filters, r.filter) }, li);
      list.append(li);
    }
    if (!marked.length) list.append(make('li', w.enough ? 'No row of this cut passes the rule against your own other rows.' : 'Nothing is marked yet: the current filters do not have enough hands.', 'fine'));
    box.append(make('h5', 'Rows that stand out, or would but have too few hands'), list);
    if (step.lost) box.append(make('h5', 'Hands lost, by street'), make('p', step.lost.text, 'wo-lost'));
    if (step.figures && step.figures.length) {
      box.append(make('h5', 'Your own figures'), make('p', 'A frequency has no right value. These are your figures and how they run across your own rows, nothing else.', 'fine'));
      const fl = make('ul', undefined, 'wo-figures');
      for (const t of step.figures) fl.append(make('li', t));
      box.append(fl);
    }
    return box;
  }
  function summaryView(w) {
    const box = make('div', undefined, 'wo-step wo-summary');
    box.append(make('h4', 'Summary: the rows that stood out'));
    if (!w.summary.length) {
      box.append(make('p', w.enough ? 'No row passed the rule in any of the five cuts, with the current filters.' : w.status, 'fine'));
      return box;
    }
    box.append(make('p', `${num(w.summary.length)}${w.marked_total > w.summary.length ? ` of ${num(w.marked_total)}` : ''} marked rows, the largest contribution first (the difference in bb per 100 hands times the hands in the row, divided by 100). Each is a link back to its filtered view.`, 'fine'));
    const ol = make('ol', undefined, 'wo-sum-list');
    for (const m of w.summary) {
      const li = make('li', undefined, 'wo-sum-item');
      const a = make('a', `${m.step_title}: ${m.label}`, 'wo-sum-link');
      a.href = hashFor(m.filters);
      li.append(a, make('span', ` ${m.tag}; ${signed(m.contribution_bb, 1)} bb. `, 'wo-sum-tag'), make('span', m.sentence, 'fine'));
      actions(m, li);
      ol.append(li);
    }
    box.append(ol);
    const plan = make('div', undefined, 'wo-plan');
    const add = make('button', "Add to Tonight's plan", 'secondary');
    add.type = 'button';
    add.id = 'wo-add-plan';
    const note = make('span', undefined, 'fine wo-note'); note.setAttribute('role', 'status');
    add.onclick = async () => {
      add.disabled = true;
      let saved = 0, had = 0;
      try {
        for (const m of w.summary.slice(0, 5)) {
          const out = await api('winrate/view-save', { name: studyName(m.step_title, m.label), filters: m.filters });
          S.views = out.views;
          if (out.existing) had += 1; else saved += 1;
        }
        drawViews();
        note.textContent = `${saved} saved as views${had ? `, ${had} already saved` : ''}. Tonight's plan offers the newest saved view that still has hands, as "Review hands from" and its name. `;
        const link = make('a', "Open Tonight's plan"); link.href = '#learn/plan';
        note.append(link);
      } catch (e) { note.textContent = e.message; add.disabled = false; }
    };
    plan.append(add, note);
    box.append(plan);
    return box;
  }
  function drawWalk() {
    const w = S.walk, box = S.walkBox;
    box.replaceChildren();
    if (!w) return;
    const head = make('div', undefined, 'wo-head');
    const h = make('h3', 'Find the outliers'); h.id = 'wo-walk-title'; h.tabIndex = -1;
    const back = make('button', 'Back to the Win rate page', 'secondary small'); back.type = 'button'; back.id = 'wo-back';
    back.onclick = () => { location.hash = hashFor(filters()); };
    head.append(h, back);
    box.append(head);
    box.append(make('p', 'Five cuts of your hands, in the order of a checklist: stack size, position, in or out of position, pre-flop action, flop action. A row is marked "stands out" by a stated rule against your own other rows, which is printed below. It is a place to look at hands, not a finding.', 'fine'));
    box.append(make('p', w.status, 'wo-status'));
    box.append(rail(w));
    box.append(S.step === 6 ? summaryView(w) : stepView(w, w.steps[S.step - 1]));
    const nav = make('div', undefined, 'wo-nav');
    const prev = make('button', 'Previous', 'secondary small'); prev.type = 'button'; prev.disabled = S.step <= 1; prev.onclick = () => goStep(S.step - 1);
    const next = make('button', S.step === 5 ? 'Summary' : 'Next', 'secondary small'); next.type = 'button'; next.disabled = S.step >= 6; next.id = 'wo-next'; next.onclick = () => goStep(S.step + 1);
    nav.append(prev, next);
    box.append(nav);
    const rule = make('details', undefined, 'wr-defs wo-rule'); rule.open = S.step === 6;
    rule.append(make('summary', 'The rule for "stands out", in full'));
    const ul = make('ul'); for (const t of w.rule) ul.append(make('li', t));
    rule.append(ul);
    box.append(rule);
    for (const n of w.notes) box.append(make('p', n, 'fine'));
    box.append(defsBlock(w.definitions, 'Definitions'));
    if (S.focus) { S.focus = false; h.focus({ preventScroll: true }); }
  }

  window.Outliers = {
    validLine: text => LINE_RE.test(text),
    lineLabel: id => `Line: ${S.labels[id] || id}`,
    potLabel: v => (v === 'hu' ? 'Heads-up to the flop' : 'Multiway to the flop'),
    attach(core) { S.core = core; build(); },
    after() {
      build();
      if (!S.built) return;
      loadViews();
      const was = S.mode;
      applyMode('refetch');
      if (S.mode === 'cuts') { if (was === 'walk') S.walk = null; loadCuts(); }
      else S.focus = false;
    },
  };
})();
