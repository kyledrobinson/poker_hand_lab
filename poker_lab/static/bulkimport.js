'use strict';
/* Import many hand-history files at once (docs/WINRATE_SPEC.md, Part A): several .txt files, or one .zip of them, sent to the server one file at a time and read as one
   background job. This page only uploads and polls; the server does the reading. Everything it shows is put in the page with textContent. */
(function () {
  const $ = id => document.getElementById(id);
  const make = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
  const n = v => Number(v).toLocaleString('en-US');
  const mb = bytes => `${Math.round(bytes / 1048576)} MB`;
  const S = { open: false, info: null, files: [], busy: false, check: null };

  function say(text, bad) { $('bi-status').textContent = text || ''; $('bi-status').classList.toggle('error', Boolean(bad)); }
  function setProgress(done, total) {
    const bar = $('bi-progress');
    bar.hidden = !total;
    bar.max = total || 1;
    bar.value = Math.min(done, total || 1);
  }

  function openPage() {
    S.open = true;
    for (const id of ['src-library', 'src-players']) $(id).setAttribute('aria-pressed', 'false');
    $('src-played').setAttribute('aria-pressed', 'true');
    if (window.Leaks) Leaks.close();
    if (window.PlayedHands) PlayedHands.closeResults();
    if (window.HandsUI) { HandsUI.park(); HandsUI.syncEmpty(); }
    for (const id of ['journal-view', 'review-view', 'lr-view', 'wr-view']) if ($(id)) $(id).hidden = true;
    if (/^#hands\/(leaks|winrate)/.test(location.hash)) history.replaceState(null, '', '#hands');
    $('bi-view').hidden = false;
    $('bi-open').setAttribute('aria-expanded', 'true');
    $('bi-title').focus({ preventScroll: true });
    $('bi-view').scrollIntoView({ block: 'start', behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
    loadInfo();
  }
  function closePage() {
    S.open = false;
    $('bi-view').hidden = true;
    $('bi-open').setAttribute('aria-expanded', 'false');
  }
  async function loadInfo() {
    if (S.info) return;
    try {
      S.info = await window.api('import/bulk-info', {});
      $('bi-limits').textContent = `Up to ${mb(S.info.max_bytes)} in one upload, ${n(S.info.max_files)} files, ${n(S.info.max_members)} files inside a zip and ${n(S.info.max_hands)} hands. A zip may hold only .txt files; zips inside zips and password-protected zips are not opened. Hands already stored (same site hand number) are counted as duplicates and not stored twice.`;
    } catch (e) { say(e.message, true); }
  }

  function pick() {
    const list = [...$('bi-files').files];
    S.files = list;
    $('bi-start').disabled = !list.length;
    if (S.check) S.check.disabled = !list.length;
    const total = list.reduce((sum, f) => sum + f.size, 0);
    say(list.length ? `${n(list.length)} file${list.length === 1 ? '' : 's'} chosen, ${(total / 1048576).toFixed(1)} MB.` : '');
    $('bi-summary').replaceChildren();
  }

  async function upload(file, batch) {
    const query = `name=${encodeURIComponent(file.name)}${batch ? `&batch=${encodeURIComponent(batch)}` : ''}`;
    let response;
    try {
      response = await fetch(`/api/import/upload?${query}`, { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: file });
    } catch (e) { throw Error('The server did not answer while the file was being sent.'); }
    const out = await response.json();
    if (!response.ok) throw Error(out.error);
    return out.batch;
  }

  async function start(dry) {
    if (S.busy || !S.files.length) return;
    S.busy = true;
    $('bi-start').disabled = true;
    if (S.check) S.check.disabled = true;
    $('bi-summary').replaceChildren();
    try {
      let batch = null;
      let sent = 0;
      for (const file of S.files) {
        say(`Sending ${file.name} (${sent + 1} of ${n(S.files.length)})…`);
        setProgress(sent, S.files.length);
        batch = await upload(file, batch);
        sent += 1;
      }
      setProgress(0, 0);
      let job = await window.api('import/bulk-start', dry ? { batch, options: {}, dry_run: true } : { batch, options: {} });
      while (job.state === 'running') {
        say(job.phase || 'Reading…');
        setProgress(job.done, job.total);
        await sleep(600);
        job = await window.api('import/job', { job: job.id });
      }
      setProgress(0, 0);
      if (job.state === 'error') { say(job.error, true); return; }
      say(dry ? `Checked in ${job.seconds} seconds. Nothing was imported.` : `Finished in ${job.seconds} seconds.`);
      show(job.result, job.id);
      if (window.PlayedHands && job.result.imported) PlayedHands.changed();          // the Played list (and the Win rate page) read the new hands
    } catch (e) {
      say(e.message, true);
      setProgress(0, 0);
    } finally {
      S.busy = false;
      $('bi-start').disabled = !S.files.length;
      if (S.check) S.check.disabled = !S.files.length;
    }
  }

  async function downloadSkipped(jobId, button) {
    button.disabled = true;
    try {
      const out = await window.api('import/skipped', { job: jobId });
      const url = URL.createObjectURL(new Blob([out.text], { type: 'text/plain;charset=utf-8' }));
      const a = document.createElement('a');
      a.href = url; a.download = out.name; a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) { say(e.message, true); } finally { button.disabled = false; }
  }

  function show(r, jobId) {
    const box = $('bi-summary');
    const dry = Boolean(r.dry_run);
    const lines = dry
      ? [`Files: ${n(r.files)}`, `Hands found: ${n(r.hands_found)}`, `Would be imported: ${n(r.would_import)}`, `Duplicates (already stored, or repeated in these files): ${n(r.duplicates)}`, `Would be skipped: ${n(r.skipped)}`]
      : [`Files: ${n(r.files)}`, `Hands found: ${n(r.hands_found)}`, `Imported: ${n(r.imported)}`, `Duplicates (already stored): ${n(r.duplicates)}`, `Skipped: ${n(r.skipped)}`];
    const ul = make('ul', undefined, 'bi-totals');
    for (const line of lines) ul.append(make('li', line));
    box.append(make('h3', dry ? 'Check (nothing was imported)' : 'Summary'), ul);
    if (dry) box.append(make('p', 'This was a check: the files were read and counted the same way an import counts them, and nothing was stored. Press Import to import them.', 'fine'));
    const seen = Object.entries(r.formats || {});
    if (seen.length) box.append(make('p', `Hand types noted: ${seen.map(([k, v]) => `${k} ${n(v)}`).join(', ')}.`, 'fine'));
    const sk = r.skipped_download;
    if (sk && sk.hands_kept && jobId) {
      const get = make('button', 'Download what was skipped', 'secondary small');
      get.type = 'button';
      get.onclick = () => downloadSkipped(jobId, get);
      box.append(get, make('p', `A text file of the first ${n(sk.hands_kept)} skipped hand${sk.hands_kept === 1 ? '' : 's'} (the limit is ${n(sk.limit)}), with the reason above each. It contains the skipped hands as they were uploaded; the opponent ids in it are the ones the site wrote. It is only sent to you, and it is kept only until the server restarts or newer imports replace it.`, 'fine'));
    }
    const f = r.flagged || {};
    box.append(make('p', `Of the ${dry ? 'hands that would be imported' : 'imported hands'}: ${n(f.unbalanced || 0)} flagged unbalanced (the chips in the text do not add up; kept, but left out of the win-rate figures), ${n(f.partial || 0)} with an opponent's cards not shown (stored without the last action), ${n(f.ran_twice || 0)} run twice (the first run is stored).`, 'fine'));
    for (const note of r.notes || []) box.append(make('p', note, 'fine'));
    const tr = r.tournaments;
    if (tr && (tr.in_new_hands || tr.summary_files.read || tr.summary_files.skipped)) {          // the Tournament results log's proposals (docs/TOURNEY_IMPORT_SPEC.md)
      const files = tr.summary_files;
      box.append(make('p', `Tournaments: ${n(tr.in_new_hands)} found in the newly imported hands; ${n(files.read)} tournament summary ${files.read === 1 ? 'was' : 'were'} read${files.skipped ? `, ${n(files.skipped)} not used (the reasons are in the table below)` : ''}. `
        + 'Hand histories do not hold your finishing place or what you cashed, so each tournament is only a proposal for your Tournament results log: nothing is added until you press Add there.', 'fine'));
      const go = make('button', 'Find tournaments in my hands', 'secondary small');
      go.type = 'button';
      go.onclick = () => { closePage(); document.dispatchEvent(new CustomEvent('tracker-find')); location.hash = '#hands/results'; };
      box.append(go);
    }
    if (r.top_reasons && r.top_reasons.length) {
      const scroll = make('div', undefined, 'bi-scroll');
      scroll.tabIndex = 0;
      scroll.setAttribute('role', 'region');
      scroll.setAttribute('aria-label', 'Why hands were skipped');
      const t = make('table', undefined, 'bi-table');
      t.append(make('caption', `Why hands were skipped (the ${r.top_reasons.length} most common of ${n(r.reasons_total)} reasons)`));
      const head = make('tr');
      for (const h of ['Reason', 'Hands', 'Example']) { const th = make('th', h); th.scope = 'col'; head.append(th); }
      const thead = make('thead');
      thead.append(head);
      const tbody = make('tbody');
      for (const x of r.top_reasons) {
        const tr = make('tr');
        tr.append(make('td', x.reason, 'bi-reason'), make('td', n(x.count)), make('td', `${x.example.file}${x.example.line ? `, line ${n(x.example.line)}` : ''}`));
        tbody.append(tr);
      }
      t.append(thead, tbody);
      scroll.append(t);
      box.append(scroll);
    }
    const per = make('details', undefined, 'bi-files');
    per.append(make('summary', 'Each file'));
    const list = make('ul');
    for (const file of r.file_list || []) list.append(make('li', `${file.name}: ${n(file.found)} found, ${n(dry ? file.would_import || 0 : file.imported)} ${dry ? 'would be imported' : 'imported'}, ${n(file.duplicates)} duplicates, ${n(file.skipped)} skipped`));
    per.append(list);
    box.append(per);
  }

  $('bi-open').onclick = () => (S.open ? closePage() : openPage());
  $('bi-close').onclick = () => { closePage(); if (window.HandsUI) { if (!HandsUI.resume()) HandsUI.syncEmpty(); } $('bi-open').focus(); };
  $('bi-files').onchange = pick;
  $('bi-start').onclick = () => start(false);
  {                                                         // "Check a file first": made here, beside Import, so the page's markup file is not touched
    const check = make('button', 'Check a file first', 'secondary small');
    check.type = 'button';
    check.id = 'bi-check';
    check.disabled = true;
    check.title = 'Reads the files and reports what would be imported, skipped and duplicated, without storing anything';
    check.onclick = () => start(true);
    $('bi-start').after(check);
    S.check = check;
  }
})();
