'use strict';
/* Hands tab, Played source: import text hand histories (PokerStars-style text, the Hands tab's own action lines, PHH).
   A dry run says what would happen; "Import" stores the hands the replay verified. Everything is read on this computer and
   shown with textContent. The server does the reading and checking in a background job; this page only polls it. */
(function () {
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const state = { mode: 'files', files: [], info: null, open: false, preview: null, busy: false, stale: true, folder: null, report: null, lastImport: null };
  const status = (text, isError) => { $('imp-status').textContent = text || ''; $('imp-status').classList.toggle('error', Boolean(isError)); };
  const plural = (n, word) => `${n.toLocaleString('en-US')} ${word}${n === 1 ? '' : 's'}`;
  const mb = bytes => `${Math.round(bytes / 1048576)} MB`;
  const when = iso => (iso ? `${iso.slice(0, 10)} ${iso.slice(11, 16)}` : 'unknown');

  // ---------- opening and closing (it shares the right-hand column with the viewer, results and leak finder) ----------
  function openPanel() {
    if (window.Leaks) Leaks.close();
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) HandsUI.park();
    state.open = true;
    $('import-panel').hidden = false;
    $('imp-open').setAttribute('aria-expanded', 'true');
    if (window.HandsUI) HandsUI.syncEmpty();
    $('imp-title').focus({ preventScroll: true });
    $('import-panel').scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    loadInfo();
    loadReports();
  }
  function closePanel() {
    if (!state.open) return;
    state.open = false;
    $('import-panel').hidden = true;
    $('imp-open').setAttribute('aria-expanded', 'false');
  }
  $('imp-open').onclick = () => (state.open ? closePanel() : openPanel());
  $('imp-close').onclick = () => {
    closePanel();
    if (window.HandsUI) { if (!HandsUI.resume()) HandsUI.syncEmpty(); }
    $('imp-open').focus();
  };

  async function loadInfo() {
    if (state.info) return;
    try {
      state.info = await api('import/info', {});
      $('imp-limits').textContent = `Up to ${mb(state.info.max_bytes)} of text at a time from files or pasted text. A folder may hold up to ${state.info.folder_max_files} files and ${mb(state.info.folder_max_bytes)}; only .txt, .phh and .phhs files directly inside it are read, and nothing is ever written there. ${state.info.session_rule}`;
      $('imp-sample').textContent = state.info.site_format;
    } catch (e) { status(e.message, true); }
  }

  // ---------- where the hands come from ----------
  function setMode(mode) {
    state.mode = mode;
    for (const name of ['files', 'paste', 'folder']) {
      $(`imp-src-${name}`).setAttribute('aria-pressed', String(name === mode));
      $(`imp-pane-${name}`).hidden = name !== mode;
    }
    invalidate();
  }
  for (const name of ['files', 'paste', 'folder']) $(`imp-src-${name}`).onclick = () => setMode(name);

  $('imp-files').onchange = async () => {
    const chosen = [...$('imp-files').files];
    const total = chosen.reduce((sum, f) => sum + f.size, 0);
    const limit = state.info ? state.info.max_bytes : 10 * 1048576;
    state.files = [];
    $('imp-file-list').replaceChildren();
    if (total > limit) {
      status(`Those files add up to ${(total / 1048576).toFixed(1)} MB; the limit is ${mb(limit)}. Choose fewer files.`, true);
      $('imp-files').value = '';
      invalidate();
      return;
    }
    status('Reading the files…');
    try {
      for (const file of chosen) state.files.push({ name: file.name, text: await file.text() });
      $('imp-file-list').replaceChildren(...state.files.map(f => el('li', `${f.name} (${plural(f.text.length, 'character')})`)));
      status(chosen.length ? `${plural(chosen.length, 'file')} ready. Press "Check the hands".` : '');
    } catch (e) { status('A file could not be read: ' + e.message, true); }
    invalidate();
  };
  $('imp-text').addEventListener('input', () => invalidate());
  $('imp-folder').addEventListener('input', () => { state.folder = null; $('imp-folder-note').textContent = ''; $('imp-folder-list').replaceChildren(); invalidate(); });
  $('imp-folder-look').onclick = async () => {
    $('imp-folder-list').replaceChildren();
    try {
      const out = await api('import/folder', { path: $('imp-folder').value });
      state.folder = out.path;
      $('imp-folder-note').textContent = out.message;
      $('imp-folder-list').replaceChildren(...out.files.map(f => el('li', `${f.name} (${f.bytes.toLocaleString('en-US')} bytes)`)),
        ...out.skipped.map(f => el('li', `${f.name}: skipped, ${f.reason}`)));
    } catch (e) { state.folder = null; $('imp-folder-note').textContent = e.message; }
  };

  function payload() {
    const options = { anonymise: $('imp-anon').checked, keep_text: $('imp-keep').checked };
    const hero = $('imp-hero').value;
    if (!$('imp-hero-wrap').hidden && hero && hero !== '__skip__') options.hero = hero;
    if (state.mode === 'folder') {
      if (!state.folder) throw Error('Type a folder path and press "Show what will be read" first.');
      return { folder: state.folder, options };
    }
    if (state.mode === 'paste') {
      if (!$('imp-text').value.trim()) throw Error('Paste some text first.');
      return { files: [{ name: 'Pasted text', text: $('imp-text').value }], options };
    }
    if (!state.files.length) throw Error('Choose one or more files first.');
    return { files: state.files, options };
  }

  // Name replacement and keeping the text cannot go together: the text holds the names.
  function syncOptions() {
    if ($('imp-anon').checked) $('imp-keep').checked = false;
    $('imp-keep').disabled = $('imp-anon').checked;
  }
  $('imp-anon').onchange = () => { syncOptions(); invalidate(); };
  $('imp-keep').onchange = () => invalidate();
  $('imp-hero').onchange = () => { if (state.preview) { invalidate(); preview(); } };

  function invalidate() {
    if (state.busy) return;
    state.stale = true;
    $('imp-go').disabled = true;
    $('imp-go').textContent = 'Import';
    if (state.preview) { $('imp-result').hidden = true; state.preview = null; }
  }

  // ---------- running a job and showing its progress ----------
  async function runJob(route, body, label) {
    state.busy = true;
    for (const id of ['imp-preview', 'imp-go']) $(id).disabled = true;
    $('imp-progress').hidden = false;
    $('imp-progress').removeAttribute('value');
    try {
      let job = await api(route, body);
      while (job.state === 'running') {
        status(`${label}: ${job.phase}`);
        if (job.total) { $('imp-progress').max = job.total; $('imp-progress').value = job.done; } else $('imp-progress').removeAttribute('value');
        await sleep(120);
        job = await api('import/job', { job: job.id });
      }
      if (job.state === 'error') throw Error(job.error);
      return job;
    } finally {
      state.busy = false;
      $('imp-progress').hidden = true;
      $('imp-preview').disabled = false;
    }
  }

  async function preview() {
    let body;
    try { body = payload(); } catch (e) { status(e.message, true); return; }
    state.preview = null;
    $('imp-result').hidden = true;
    try {
      const job = await runJob('import/preview', body, 'Checking');
      state.preview = job.result;
      state.stale = false;
      showPreview(job.result, job);
    } catch (e) { status(e.message, true); }
  }
  $('imp-preview').onclick = preview;

  function tile(label, value, note) {
    const box = el('div', undefined, 'hm-tile');
    box.append(el('span', label, 'hm-label'), el('strong', value, 'hm-value'));
    if (note) box.append(el('span', note, 'hm-note'));
    return box;
  }
  function failRows(rows, withFile) {
    return rows.map(f => {
      const tr = el('tr');
      const lines = f.line && (f.line < f.line_from || f.line > f.line_to) ? `${f.line_from}–${f.line_to}` : f.line ? `${f.line} (hand: ${f.line_from}–${f.line_to})` : `${f.line_from}–${f.line_to}`;
      if (withFile) tr.append(el('td', f.file));
      tr.append(el('td', lines), el('td', f.hand), el('td', f.reason));
      return tr;
    });
  }

  function showPreview(p, job) {
    $('imp-result').hidden = false;
    const hero = p.heroes.length ? p.heroes.map(h => `${h.name} (${h.hands})`).join(', ') : 'not known yet';
    $('imp-tiles').replaceChildren(
      tile('Format', p.formats.join(', ') || 'not recognised', p.files.length > 1 ? plural(p.files.length, 'file') : ''),
      tile('Hands found', String(p.hands_found)),
      tile('Verified', String(p.verified), 'the replay matches the text'),
      tile('Failed', String(p.failed), p.failed ? 'listed below with the reason' : ''),
      tile('New to import', String(p.new), p.already_imported ? `${plural(p.already_imported, 'hand')} already in your database` : ''),
      tile('Hero', hero, p.hero_not_at_table ? `${plural(p.hero_not_at_table, 'hand')} without that name` : ''),
      tile('Dates', p.date_from ? `${when(p.date_from)} to ${when(p.date_to)}` : 'none in the text', p.no_date ? `${plural(p.no_date, 'hand')} without a date (stored with today's date)` : 'kept as written, not converted between time zones'),
      tile('Sessions', p.session_rule.replace(/\.$/, '')));
    $('imp-games').replaceChildren(...p.games.map(g => el('li', `${g.label}: ${plural(g.hands, 'hand')}`)));
    if (!p.games.length) $('imp-games').append(el('li', 'No hand could be verified.'));
    // the hero picker, when some hands do not say who the person is
    const wrap = $('imp-hero-wrap');
    wrap.hidden = !p.needs_hero;
    if (p.needs_hero) {
      const keep = $('imp-hero').value;
      $('imp-hero').replaceChildren(new Option('Choose your name…', ''), ...p.hero_candidates.map(c => new Option(`${c.name} (in ${c.hands} hands)`, c.name)),
        new Option('Skip these hands', '__skip__'));
      $('imp-hero').value = [...$('imp-hero').options].some(o => o.value === keep) ? keep : '';
      $('imp-hero-note').textContent = `${plural(p.needs_hero, 'hand')} do not say which player you are (the text has no "Dealt to" line). Choose your name, or skip them.`;
    } else {
      $('imp-hero-note').textContent = p.heroes.length ? 'Hero is the player named in "Dealt to" (or Hero, for action lines).' : '';
    }
    $('imp-fail').querySelector('tbody').replaceChildren(...failRows(p.failures, true));
    $('imp-fail-title').hidden = !p.failures_total;
    $('imp-fail').parentElement.hidden = !p.failures_total;
    $('imp-fail-note').textContent = p.failures_total ? (p.failures_total > p.failures.length ? `Showing ${p.failures.length} of ${p.failures_total}; the saved report keeps more.` : 'Nothing is guessed: a hand whose replay does not agree with the text is left out.') : '';
    $('imp-done').hidden = true;
    const hint = [...(p.files || []).flatMap(f => f.notes)].join(' ');
    const needHero = p.needs_hero && !$('imp-hero').value;
    $('imp-go').textContent = p.new ? `Import ${plural(p.new, 'hand')}` : 'Import';
    $('imp-go').disabled = !p.new || needHero;
    let line = `Checked ${plural(p.hands_found, 'hand')} in ${job && job.seconds !== undefined ? job.seconds + ' s' : 'a moment'}. `;
    if (!p.hands_found) line = 'No hand histories were found in that text. ';
    else if (!p.new && p.already_imported && !p.needs_hero) line += 'Nothing new: these hands are already in your database. ';
    if (needHero) line += 'Choose your name to continue. ';
    status((line + hint).trim());
    $('imp-result').scrollIntoView({ block: 'nearest', behavior: 'auto' });
  }

  // ---------- importing ----------
  $('imp-go').onclick = async () => {
    let body;
    try { body = payload(); } catch (e) { status(e.message, true); return; }
    try {
      const job = await runJob('import/start', body, 'Importing');
      const r = job.result;
      state.lastImport = r;
      state.preview = null;
      state.stale = true;
      $('imp-go').disabled = true;
      $('imp-go').textContent = 'Import';
      const parts = [`Imported ${plural(r.added, 'hand')}`];
      if (r.duplicates) parts.push(`${plural(r.duplicates, 'hand')} were already in your database and were not added again`);
      if (r.failed) parts.push(`${plural(r.failed, 'hand')} were not imported (listed below)`);
      status(parts.join('. ') + '.' + (!r.added && r.duplicates && !r.failed ? ' Nothing was added.' : ''));
      const rows = r.files.flatMap(f => f.failures.map(x => ({ ...x, file: f.file })));
      $('imp-fail').querySelector('tbody').replaceChildren(...failRows(rows, true));
      $('imp-fail-title').hidden = !rows.length;
      $('imp-fail').parentElement.hidden = !rows.length;
      $('imp-fail-note').textContent = rows.length ? 'This list is saved with the import (see "Saved import reports").' : '';
      $('imp-tiles').replaceChildren(tile('Added', String(r.added), `in ${plural(r.sessions, 'session')}`), tile('Already there', String(r.duplicates)), tile('Failed', String(r.failed)));
      $('imp-games').replaceChildren();
      $('imp-hero-wrap').hidden = true; $('imp-hero-note').textContent = '';
      $('imp-result').hidden = false;
      $('imp-done').hidden = !r.added;
      if (window.PlayedHands) PlayedHands.changed();
      loadReports();
    } catch (e) { status(e.message, true); }
  };
  $('imp-show').onclick = () => {
    closePanel();
    if (window.PlayedHands) PlayedHands.show();
    if (window.HandsUI) HandsUI.syncEmpty();
    const first = document.querySelector('#pl-sessions .pl-head');
    if (first) first.focus();
  };

  // ---------- saved reports ----------
  async function loadReports() {
    try {
      const out = await api('import/reports', {});
      const list = $('imp-report-list');
      list.replaceChildren(...out.imports.map(r => {
        const li = el('li');
        const button = el('button', `${when(r.imported_at)} · ${r.filename} · ${r.hands_ok} imported, ${r.hands_failed} failed${r.hands_duplicate ? `, ${r.hands_duplicate} already there` : ''}`, 'linkbtn');
        button.type = 'button';
        button.onclick = () => showReport(r.id);
        li.append(button);
        return li;
      }));
      if (!out.imports.length) list.append(el('li', 'No imports yet.'));
    } catch (e) { status(e.message, true); }
  }
  async function showReport(id) {
    try {
      const r = await api('import/report', { id });
      state.report = r;
      $('imp-report-view').hidden = false;
      $('imp-report-head').textContent = `${r.file} (${r.format_name}), imported ${when(r.imported_at)}: ${plural(r.added, 'hand')} added, ${r.duplicates} already there, ${r.failed} failed. `
        + `${r.options.anonymise ? 'Other players\' names were replaced with seat numbers before storing. ' : ''}${r.notes.join(' ')}`;
      $('imp-report-table').querySelector('tbody').replaceChildren(...failRows(r.failures, false));
      $('imp-text-view').hidden = true;
      $('imp-text-show').hidden = !r.text_kept;
      $('imp-text-forget').hidden = !r.text_kept;
    } catch (e) { status(e.message, true); }
  }
  $('imp-text-show').onclick = async () => {
    try {
      const out = await api('import/text', { id: state.report.id });
      $('imp-text-view').value = out.text;
      $('imp-text-view').hidden = false;
    } catch (e) { status(e.message, true); }
  };
  $('imp-text-forget').onclick = async () => {
    try {
      await api('import/forget-text', { id: state.report.id });
      $('imp-text-view').hidden = true; $('imp-text-view').value = '';
      await showReport(state.report.id);
      loadReports();
      status('The original text was removed from the database. The hands and the report stay.');
    } catch (e) { status(e.message, true); }
  };

  syncOptions();
  window.ImportUI = { isOpen: () => state.open, close: closePanel, open: openPanel };
})();
