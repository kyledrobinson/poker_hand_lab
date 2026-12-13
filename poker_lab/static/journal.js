'use strict';
/* Hand journal (docs/JOURNAL_SPEC.md): the person's own notes on hands they played, from /api/journal/*. This file has four parts:
   1. "Mark this spot" at the Play tab's tables (one small control and the M key, no typing, nothing over the felt),
   2. the Journal block under the Decision maths in the Hands tab replay (write, edit, delete, step markers),
   3. the Journal page (filters, pinned unforgettable mistakes, re-read) reached from the Played area,
   4. the one-line reminder on the personal HUD.
   Everything the person wrote is put in the page with textContent only: it is plain text, never markup. The site never judges an entry. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const api = (path, body) => window.api(path, body);
  const KINDS = [['spider', 'Spider sense'], ['mistake', 'Unforgettable mistake'], ['note', 'Note']];
  const KIND_NAME = Object.fromEntries(KINDS);
  const MAX_TEXT = 4000, MAX_TAGS = 8, MAX_TAG = 24;
  const when = iso => (iso ? iso.replace('T', ' ').slice(0, 16) : '');
  const plain = cards => (cards || []).map(c => (c[0] === 'T' ? '10' : c[0]) + ({ s: '♠', h: '♥', d: '♦', c: '♣' }[c[1]] || '')).join(' ');
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const J = { marked: 0, timer: 0, busy: false, pendingEdit: '' };

  // ---------------------------------------------------------------- 1. Mark this spot, at the table
  const liveToken = () => (typeof hand !== 'undefined' && hand && hand.token && !hand.terminal ? hand.token : '');
  function say(text, bad, keep) {
    const note = $('mark-note');
    if (!note) return;
    clearTimeout(J.timer);
    note.textContent = text || '';
    note.classList.toggle('error', Boolean(bad));
    if (text && !keep) J.timer = setTimeout(() => { note.textContent = ''; note.classList.remove('error'); }, bad ? 5000 : 2200);
  }
  // The row is always laid out and only made invisible when the control is not offered, so the table above never changes height as a hand
  // starts or ends (the site's [hidden] rule removes an element from the layout, which moved the table by the row's height).
  function showRow(on) { const row = $('mark-row'); if (!row) return; row.hidden = false; row.classList.toggle('mark-off', !on); row.setAttribute('aria-hidden', String(!on)); $('mark-spot').disabled = !on; }
  const rowOff = () => !$('mark-row') || $('mark-row').classList.contains('mark-off');
  async function toggleMark() {
    const token = liveToken();
    if (!token) { say('There is no hand in progress to mark.', true); return; }
    if (J.busy) return;
    J.busy = true;
    try {
      let out = await api('journal/mark', { token });
      if (out.already) {                                           // the same moment again: the mark is taken back off
        out = await api('journal/unmark', { token });
        J.marked = out.count;
        say('Mark removed.');
      } else {
        J.marked = out.count;
        say('Marked this spot.');
      }
    } catch (e) {
      say(e.message, true);
    } finally {
      J.busy = false;
    }
  }
  function started() {                                               // a new hand was dealt: the control is there, last hand's line goes
    J.marked = 0;
    afterLine(null);
    showRow(true);
    say('');
  }
  function afterLine(entries, saved) {
    const line = $('mark-after');
    if (!line) return;
    line.hidden = !entries || !entries.length;
    if (line.hidden) return;
    $('mark-after-text').textContent = `You marked ${plural(entries.length, 'spot', 'spots')} in this hand:`;
    $('mark-add').onclick = () => openEntry(saved.session, saved.id, entries[0].id);
  }
  async function finished(view) {
    showRow(false);
    const saved = view && view.recorded;
    const marked = J.marked;
    J.marked = 0;
    if (!marked || !saved || saved.ok !== true) { afterLine(null); return; }
    try {
      const out = await api('journal/for-hand', { session: saved.session, id: saved.id });
      afterLine(out.entries.filter(e => e.kind === 'spider' && e.text === ''), saved);
    } catch (e) { afterLine(null); }
  }
  if ($('mark-spot')) $('mark-spot').onclick = toggleMark;
  document.addEventListener('keydown', e => {
    if (e.key.toLowerCase() !== 'm' || e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    if ($('play').hidden || rowOff() || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName) || e.target.isContentEditable) return;
    if (window.ReadQuiz && ReadQuiz.open()) return;                  // a quiz card is open: the hand is over
    e.preventDefault();
    toggleMark();
  });

  // ---------------------------------------------------------------- 2. the Journal block in the replay
  const R = { source: null, entries: [], frames: [], step: 0, editing: null, snap: null, touchedStep: false, ticket: 0, pendingEdit: '', asking: null };
  const block = () => $('hand-journal');
  const momentText = e => (e.step === null ? 'The whole hand' : `Step ${e.step + 1}${e.label ? `: ${e.label}` : ''}`);

  function say2(text, bad) { $('jr-status').textContent = text || ''; $('jr-status').classList.toggle('error', Boolean(bad)); }
  // A question answered in the page, never in a browser dialog: resolves true for the first button and false for the second.
  function ask(text, yes, no) {
    return new Promise(resolve => {
      if (R.asking) R.asking(false);
      $('jr-ask-text').textContent = text;
      $('jr-ask-yes').textContent = yes;
      $('jr-ask-no').textContent = no;
      $('jr-ask').hidden = false;
      const done = value => { $('jr-ask').hidden = true; R.asking = null; resolve(value); };
      R.asking = done;
      $('jr-ask-yes').onclick = () => done(true);
      $('jr-ask-no').onclick = () => done(false);
      $('jr-ask-no').focus({ preventScroll: true });
    });
  }
  const parseTags = () => $('jr-tags').value.split(',').map(t => t.trim()).filter(Boolean);
  function fields() { return { kind: $('jr-kind').value, text: $('jr-text').value, tags: parseTags().join('\n'), step: $('jr-step').value }; }
  function dirty() {
    if ($('jr-editor').hidden || !R.snap) return false;
    const now = fields();
    return now.kind !== R.snap.kind || now.text !== R.snap.text || now.tags !== R.snap.tags || (R.touchedStep && now.step !== R.snap.step);
  }
  function stepOptions(entry) {
    const frames = R.frames, here = R.step, out = [];
    const frameNote = i => (frames[i] ? frames[i].note.split(' — ')[0].slice(0, 70) : '');
    if (entry && entry.step !== null && entry.step !== here) out.push([String(entry.step), `Step ${entry.step + 1} of ${frames.length}: ${entry.label || frameNote(entry.step)} (where this entry is)`]);
    if (frames[here]) out.push([String(here), `Step ${here + 1} of ${frames.length}: ${frameNote(here)} (where the replay is)`]);
    out.push(['', 'The whole hand']);
    return out;
  }
  function fillSteps(entry, keep) {
    const select = $('jr-step');
    select.replaceChildren(...stepOptions(entry).map(([v, t]) => { const o = document.createElement('option'); o.value = v; o.textContent = t; return o; }));
    select.value = keep !== undefined ? keep : entry ? (entry.step === null ? '' : String(entry.step)) : String(R.step);
  }
  function count() {
    const n = $('jr-text').value.length;
    $('jr-count').textContent = `${n.toLocaleString('en-US')} of ${MAX_TEXT.toLocaleString('en-US')} characters`;
  }
  async function suggest() {
    const box = $('jr-suggest');
    try {
      const out = await api('journal/tags', {});
      box.replaceChildren(...out.tags.slice(0, 12).map(t => {
        const b = make('button', `${t.tag} (${t.count})`, 'linkbtn jr-tag-pick');
        b.type = 'button';
        b.setAttribute('aria-label', `Add the tag ${t.tag}`);
        b.onclick = () => {
          const have = parseTags();
          if (!have.some(h => h.toLowerCase() === t.tag.toLowerCase()) && have.length < MAX_TAGS) $('jr-tags').value = [...have, t.tag].join(', ');
          $('jr-tags').focus({ preventScroll: true });
        };
        return b;
      }));
    } catch (e) { box.replaceChildren(); }
  }
  async function openEditor(entry) {
    if (dirty() && !(await ask('You have text here that is not saved. Discard it and open this instead?', 'Discard it', 'Keep writing'))) return;
    R.editing = entry || null;
    $('jr-editor-title').textContent = entry ? 'Edit this entry' : 'Add an entry';
    $('jr-kind').value = entry ? entry.kind : 'note';
    $('jr-text').value = entry ? entry.text : '';
    $('jr-tags').value = entry ? entry.tags.join(', ') : '';
    R.touchedStep = false;
    fillSteps(entry);
    R.snap = fields();
    count();
    $('jr-editor').hidden = false;
    $('jr-add').hidden = true;
    say2('');
    suggest();
    $('jr-text').focus({ preventScroll: true });
    $('jr-editor').scrollIntoView({ block: 'nearest', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
  }
  function closeEditor() {
    R.editing = null;
    R.snap = null;
    $('jr-editor').hidden = true;
    $('jr-add').hidden = false;
    if (R.asking) R.asking(false);
  }
  async function save() {
    const text = $('jr-text').value, tags = parseTags();
    if (tags.length > MAX_TAGS) { say2(`An entry can have up to ${MAX_TAGS} tags.`, true); return; }
    if (tags.some(t => t.length > MAX_TAG)) { say2(`A tag can be up to ${MAX_TAG} characters.`, true); return; }
    const step = $('jr-step').value === '' ? null : Number($('jr-step').value);
    const body = { kind: $('jr-kind').value, text, tags, step };
    $('jr-save').disabled = true;
    try {
      await api('journal/save', R.editing ? { id: R.editing.id, ...body } : { session: R.source.session, hand: R.source.id, ...body });
      closeEditor();
      await refresh();
      say2('Saved.');
    } catch (e) { say2(e.message, true); } finally { $('jr-save').disabled = false; }
  }
  async function remove(entry, button) {
    if (!(await ask(`Delete this ${KIND_NAME[entry.kind].toLowerCase()}? It cannot be brought back.`, 'Delete it', 'Keep it'))) { button.focus({ preventScroll: true }); return; }
    try {
      await api('journal/delete', { id: entry.id });
      if (R.editing && R.editing.id === entry.id) closeEditor();
      await refresh();
      say2('Deleted.');
    } catch (e) { say2(e.message, true); }
  }
  function tagChips(tags) {
    const row = make('p', undefined, 'jr-tags');
    for (const t of tags) row.append(make('span', t, 'hr-chip quiet'));
    return row;
  }
  function item(e) {
    const li = make('li', undefined, 'jr-item');
    li.dataset.entry = e.id;
    li.dataset.step = e.step === null ? '' : String(e.step);
    const head = make('div', undefined, 'jr-head');
    head.append(make('strong', e.kind_name, `jr-kind jr-${e.kind}`));
    if (e.step === null) head.append(make('span', 'The whole hand', 'jr-moment'));
    else {
      const go = make('button', `${momentText(e)}`, 'linkbtn jr-go');
      go.type = 'button';
      go.setAttribute('aria-label', `Go to ${momentText(e)}`);
      go.onclick = ev => { ev.stopPropagation(); if (window.HandsUI) HandsUI.goto(e.step); };
      head.append(go);
    }
    li.append(head);
    if (e.text) li.append(make('p', e.text, 'jr-text'));
    if (e.tags.length) li.append(tagChips(e.tags));
    const tools = make('div', undefined, 'jr-tools');
    const edit = make('button', 'Edit', 'secondary small');
    edit.type = 'button';
    edit.setAttribute('aria-label', `Edit the ${e.kind_name.toLowerCase()} at ${momentText(e)}`);
    edit.onclick = ev => { ev.stopPropagation(); openEditor(e); };
    const del = make('button', 'Delete', 'secondary small');
    del.type = 'button';
    del.setAttribute('aria-label', `Delete the ${e.kind_name.toLowerCase()} at ${momentText(e)}`);
    del.onclick = ev => { ev.stopPropagation(); remove(e, del); };
    tools.append(edit, del);
    li.append(tools);
    li.onclick = ev => { if (e.step !== null && !ev.target.closest('button') && window.HandsUI) HandsUI.goto(e.step); };      // an entry moves the replay to its step
    return li;
  }
  function markLog() {                                                // a small marker on each step of the replay's list that has an entry
    const log = $('hand-log');
    if (!log) return;
    log.querySelectorAll('.jr-marker').forEach(m => m.remove());
    const per = new Map();
    for (const e of R.entries) if (e.step !== null) per.set(e.step, (per.get(e.step) || 0) + 1);
    for (const [step, n] of per) {
      const line = log.children[step] && log.children[step].firstChild;
      if (!line) continue;
      const m = make('span', '◆', 'jr-marker');
      m.setAttribute('role', 'img');
      m.setAttribute('aria-label', `${plural(n, 'journal entry', 'journal entries')} on this step`);
      m.title = `${plural(n, 'journal entry', 'journal entries')} on this step`;
      line.append(m);
    }
  }
  function render() {
    const list = $('jr-list');
    list.replaceChildren(...R.entries.map(item));
    $('jr-empty').textContent = R.entries.length ? '' : 'No entries on this hand yet. Add one to write down what you noticed, a mistake you want to remember, or anything else. At a table, the Mark this spot button (or the M key) marks a moment without typing.';
    markLog();
    at(R.step);
  }
  async function refresh() {
    if (!R.source) return;
    const ticket = ++R.ticket, source = R.source;
    try {
      const out = await api('journal/for-hand', { session: source.session, id: source.id });
      if (ticket !== R.ticket) return;
      R.entries = out.entries;
      render();
      if (R.pendingEdit) {
        const wanted = R.entries.find(e => e.id === R.pendingEdit);
        R.pendingEdit = '';
        if (wanted) { block().scrollIntoView({ block: 'nearest' }); openEditor(wanted); }
      }
    } catch (e) { if (ticket === R.ticket) say2(e.message, true); }
  }
  // Called by the replay (hands.js): a hand was opened. Only a played hand has a journal; a library hand, a sample or a feed hand hides the block.
  function load(source, out) {
    const mine = source && source.session && source.id;
    if (!mine) { R.source = null; R.entries = []; R.ticket += 1; closeEditor(); block().hidden = true; markLog(); return; }
    const same = R.source && R.source.session === source.session && R.source.id === source.id;
    R.source = { session: source.session, id: source.id };
    R.frames = out.frames;
    if (!same) { closeEditor(); say2(''); R.entries = []; }
    R.step = 0;
    block().hidden = false;
    if (!same) render();
    refresh();
  }
  // The replay moved to step `step`: the entries of that step are marked, and a new entry defaults to it.
  function at(step) {
    R.step = step;
    for (const li of $('jr-list').children) li.classList.toggle('current', li.dataset.step !== '' && Number(li.dataset.step) === step);
    if (!$('jr-editor').hidden && !R.editing && !R.touchedStep) fillSteps(null);
  }
  // Opening another hand with unsaved text asks first (hands.js asks before it opens one).
  async function leave(session, id) {
    if (!dirty()) return true;
    if (R.source && session === R.source.session && id === R.source.id) return true;
    const ok = await ask('You have journal text that is not saved. Discard it and open the other hand?', 'Discard it', 'Keep writing');
    if (ok) closeEditor();
    return ok;
  }
  // "You marked 1 spot in this hand: add a note" at the table: the hand opens in the replay with that entry ready to write in.
  function openEntry(session, id, entryId) {
    R.pendingEdit = entryId || '';
    if (window.PlayedUI) PlayedUI.review(session, id);
  }
  $('jr-add').onclick = () => openEditor(null);
  $('jr-save').onclick = save;
  $('jr-cancel').onclick = async () => {
    if (dirty() && !(await ask('Discard what you typed?', 'Discard it', 'Keep writing'))) return;
    closeEditor();
    $('jr-add').focus({ preventScroll: true });
  };
  $('jr-text').addEventListener('input', count);
  $('jr-step').addEventListener('change', () => { R.touchedStep = true; });
  $('jr-editor').addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.stopPropagation(); $('jr-cancel').click(); }
    else if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') { e.preventDefault(); save(); }
  });
  window.addEventListener('beforeunload', e => { if (dirty()) { e.preventDefault(); e.returnValue = ''; } });


  // ---------------------------------------------------------------- 3. the Journal page
  const P = { kind: '', tag: '', game: '', text: '', offset: 0, limit: 25, total: 0, open: false, ticket: 0, typing: 0 };
  const view = () => $('journal-view');
  function pageSay(text, bad) { $('jv-status').textContent = text || ''; $('jv-status').classList.toggle('error', Boolean(bad)); }
  const handLine = e => `Hand ${e.n}${e.hero_cards && e.hero_cards.length ? ` · ${plain(e.hero_cards)}` : ''} · ${e.game_name} · played ${when(e.time)}`;
  function openHandAt(e) {                                          // the hand, at the step of the entry
    closePage(false);
    location.hash = '#hands';
    $('src-played').click();
    if (window.HandsUI) HandsUI.openPlayed(e.session, e.hand, e.step === null ? 'decision' : e.step, false);
  }
  function pageItem(e, pinned) {
    const li = make('li', undefined, 'jr-item jv-item');
    li.dataset.entry = e.id;
    const head = make('div', undefined, 'jr-head');
    head.append(make('strong', e.kind_name, `jr-kind jr-${e.kind}`), make('span', handLine(e), 'jr-moment'));
    li.append(head);
    const open = make('button', e.step === null ? 'Open this hand' : `Open this hand at ${momentText(e)}`, 'linkbtn jr-go');
    open.type = 'button';
    open.setAttribute('aria-label', `Open hand ${e.n} at ${e.step === null ? 'the start' : momentText(e)}`);
    open.onclick = () => openHandAt(e);
    li.append(open);
    if (e.text) li.append(make('p', e.text, 'jr-text'));
    if (e.tags.length) li.append(tagChips(e.tags));
    li.append(make('p', `Written ${when(e.created)}${e.edited !== e.created ? `, edited ${when(e.edited)}` : ''}`, 'fine jv-when'));
    if (pinned) {
      const row = make('div', undefined, 'jr-tools');
      const reread = make('button', 'Re-read today', 'secondary small');
      reread.type = 'button';
      reread.setAttribute('aria-label', `Mark the mistake from hand ${e.n} as re-read today`);
      reread.onclick = async () => {
        reread.disabled = true;
        try { await api('journal/reread', { id: e.id }); pageSay('Marked as re-read today.'); await loadPage(); refreshHud(); } catch (err) { pageSay(err.message, true); reread.disabled = false; }
      };
      row.append(reread, make('span', e.last_reread ? `Last re-read ${when(e.last_reread)}` : 'Not re-read yet', 'fine jv-reread'));
      li.append(row);
    }
    return li;
  }
  function pageCounts(counts) {
    const box = $('jv-counts');
    const items = [['', 'All', counts.all], ...KINDS.map(([k, name]) => [k, name, counts[k]])];
    box.replaceChildren(...items.map(([k, name, n]) => {
      const b = make('button', `${name} ${n}`, 'pill');
      b.type = 'button';
      b.setAttribute('aria-pressed', String(P.kind === k));
      b.setAttribute('aria-label', `${name}: ${plural(n, 'entry', 'entries')}`);
      b.onclick = () => { P.kind = k; P.offset = 0; loadPage(); };
      return b;
    }));
  }
  function fillSelect(select, first, items, keep) {
    select.replaceChildren(...[['', first], ...items].map(([v, t]) => { const o = document.createElement('option'); o.value = v; o.textContent = t; return o; }));
    select.value = items.some(([v]) => v === keep) ? keep : '';
  }
  async function loadPage() {
    const ticket = ++P.ticket;
    pageSay('Loading…');
    try {
      const [out, tags] = await Promise.all([
        api('journal/list', { kind: P.kind, tag: P.tag, game: P.game, text: P.text, offset: P.offset, limit: P.limit }),
        api('journal/tags', {})]);
      if (ticket !== P.ticket) return;
      P.total = out.total;
      pageCounts(out.counts);
      fillSelect($('jv-tag'), 'All tags', tags.tags.map(t => [t.tag, `${t.tag} (${t.count})`]), P.tag);
      fillSelect($('jv-game'), 'All games', out.games.map(g => [g.key, g.name]), P.game);
      if (out.pinned) {
        $('jv-pinned').replaceChildren(...out.pinned.map(e => pageItem(e, true)));
        $('jv-pinned-note').textContent = out.pinned.length
          ? 'Oldest first, because the point is to read them again. Press “Re-read today” when you have; nothing here is hidden or expires.'
          : 'Nothing here yet. When you write an entry and choose Unforgettable mistake, it is kept at the top of this page, oldest first, so you can read it again.';
      }
      $('jv-list').replaceChildren(...out.entries.map(e => pageItem(e, false)));
      const filtered = Boolean(P.kind || P.tag || P.game || P.text);
      $('jv-empty').textContent = out.entries.length ? ''
        : filtered && out.counts.all === 0 ? 'No entries match these filters.'
          : out.counts.all === 0 && !P.kind ? emptyText() : 'No entries of this kind match these filters.';
      $('jv-range').textContent = out.total ? `${P.offset + 1} to ${P.offset + out.entries.length} of ${out.total}` : '';
      $('jv-prev').disabled = P.offset <= 0;
      $('jv-next').disabled = P.offset + P.limit >= out.total;
      $('jv-prev').hidden = $('jv-next').hidden = out.total <= P.limit;
      pageSay('');
    } catch (e) { if (ticket === P.ticket) pageSay(e.message, true); }
  }
  const emptyText = () => 'Your journal is empty. It is for your own words about hands you played: a moment your instincts tingled (a spider sense), a mistake you never want to repeat, or any other note. '
    + 'To make the first entry, open a hand under Played, find the Journal block under the Decision maths and press Add an entry. At a table, press M (Mark this spot) to mark a moment without typing.';
  function openPage() {
    P.open = true;
    for (const id of ['src-library', 'src-players']) $(id).setAttribute('aria-pressed', 'false');
    $('src-played').setAttribute('aria-pressed', 'true');
    $('played-panel').hidden = true;
    $('hand-list').hidden = true;
    if (window.Leaks) Leaks.close();
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    $('hand-empty').hidden = true;
    view().hidden = false;
    $('jv-title').focus({ preventScroll: true });
    view().scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    loadPage();
  }
  function closePage(resume) {
    P.open = false;
    view().hidden = true;
    if (resume) { if (window.HandsUI && !HandsUI.resume()) HandsUI.syncEmpty(); $('src-played').click(); }
  }
  $('jv-open').onclick = () => { if (location.hash === '#hands/journal') openPage(); else location.hash = '#hands/journal'; };
  $('jv-close').onclick = () => closePage(true);
  for (const id of ['src-library', 'src-played', 'src-players']) $(id).addEventListener('click', () => { if (P.open) { P.open = false; view().hidden = true; } });
  for (const [id, key] of [['jv-tag', 'tag'], ['jv-game', 'game']]) $(id).onchange = () => { P[key] = $(id).value; P.offset = 0; loadPage(); };
  $('jv-text').addEventListener('input', () => { clearTimeout(P.typing); P.typing = setTimeout(() => { P.text = $('jv-text').value.trim(); P.offset = 0; loadPage(); }, 250); });
  $('jv-prev').onclick = () => { P.offset = Math.max(0, P.offset - P.limit); loadPage(); };
  $('jv-next').onclick = () => { P.offset += P.limit; loadPage(); };
  function route() {                                                // the HUD links here: #hands/journal
    if (location.hash.split('/').slice(0, 2).join('/') === '#hands/journal') { if (!P.open) openPage(); } else if (location.hash.split('/')[0] === '#hud') refreshHud();
  }
  window.addEventListener('hashchange', route);

  // ---------------------------------------------------------------- 4. the one line on the HUD
  async function refreshHud() {
    const line = $('hud-journal');
    if (!line) return;
    try {
      const out = await api('journal/summary', {});
      line.hidden = !out.sentence;
      $('hud-journal-link').textContent = out.sentence || '';
    } catch (e) { line.hidden = true; }
  }
  if (document.readyState === 'complete') route(); else document.addEventListener('DOMContentLoaded', route);          // after every script has run (the Hands tab's own start-up included)

  window.JournalUI = { started, finished, showRow, openEntry, load, at, leave };
})();
