'use strict';
/* Hand library: add a hand (optionally with a photo for reference), replay it on the ring
   table, and change any part of it to see what would have happened. */
(function () {
  const section = document.querySelector('section#hands');   // not $('hands'): the Learn tab has an input with that id
  const ring = new RingTable($('ring'));
  const SUITS = { s: '♠', h: '♥', d: '♦', c: '♣' };
  const pretty = cards => cards.map(c => (c[0] === 'T' ? '10' : c[0]) + SUITS[c[1]]).join(' ');
  // The plain-English hand name, capitalised because it starts a result line ("Full house" becomes "Sevens full of fives").
  const handName = made => { const text = made.detail || made.label; return text.charAt(0).toUpperCase() + text.slice(1); };
  const money = n => Number(n).toLocaleString('en-US');
  const state = { result: null, step: 0, timer: null, id: null, saved: false, photoFile: null, photoUrl: null, savedId: null, source: null };
  // A draft read from an image (photo or share link): whether Check and replay passed on what the editor holds now, the share page's hints, and the last save to played hands.
  const readState = { on: false, checked: false, hint: null, saved: null };
  // A played hand opened from the Played list has no library id: `source` says which one it is.
  const practiceKey = () => state.id || (state.source ? 'played-' + state.source.id : null);

  const REDUCE = window.matchMedia('(prefers-reduced-motion: reduce)');
  const reveal = (node, block = 'start') => node.scrollIntoView({ block, behavior: REDUCE.matches ? 'auto' : 'smooth' });

  // The status line sits at the top of the right column; when the editor is open the same text is
  // mirrored next to its buttons, so a press always has a visible answer where the user is looking.
  function handNotice(text, isError) {
    $('hand-message').textContent = text;
    $('hand-message').className = isError ? 'error' : '';
    const status = $('hand-form-status');
    status.textContent = $('hand-editor').open ? text : '';
    status.title = status.textContent;
    status.classList.toggle('error', Boolean(isError) && $('hand-editor').open);
  }
  function syncEmpty() {
    const idle = $('hand-viewer').hidden && !$('hand-editor').open;
    $('hand-empty').hidden = !idle || Boolean(window.Leaks && Leaks.isOpen()) || Boolean(window.PlayedHands && PlayedHands.resultsOpen());
    $('hand-editor').hidden = idle || Boolean(state.source);     // nothing to edit until a hand is open or being added; a played hand is copied to the library instead
  }
  $('hand-editor').addEventListener('toggle', syncEmpty);

  // Title fallback: a hand never goes without a title.
  function fallbackTitle(players) {
    const names = players.filter(p => String(p.cards || '').trim() && String(p.name || '').trim()).map(p => p.name.trim());
    return ('Hand from photo' + (names.length ? ': ' + names.join(' vs ') : '')).slice(0, 120);
  }
  function ensureTitle() {
    if ($('ed-title').value.trim()) return;
    const players = [...$('ed-players').children].map(row => ({ name: row.children[1].value, cards: row.children[3].value }));
    $('ed-title').value = fallbackTitle(players);
  }

  // Which field is an error message about? Marks it, focuses it and brings it into view.
  function problemField(message) {
    if (/title/.test(message)) return $('ed-title');
    if (/Board|board/.test(message)) return $('ed-board');
    if (/^Action|turn/.test(message)) return $('ed-actions');
    if (/Small blind/.test(message)) return $('ed-small');
    if (/Big blind/.test(message)) return $('ed-big');
    if (/Ante/.test(message)) return $('ed-ante');
    const row = [...$('ed-players').children].find(r => r.children[1].value.trim() && message.includes(r.children[1].value.trim()));
    return row ? row.children[1] : null;
  }
  function clearInvalid() { section.querySelectorAll('[aria-invalid]').forEach(f => f.removeAttribute('aria-invalid')); }
  function flagProblem(message) {
    const field = problemField(message);
    if (!field) return;
    field.setAttribute('aria-invalid', 'true');
    field.focus({ preventScroll: true });
    reveal(field, 'center');
  }

  async function guarded(work, done, form) {
    const buttons = [...section.querySelectorAll('button:not(:disabled)')];
    buttons.forEach(b => { b.disabled = true; });
    handNotice('Working…');
    try {
      await work();
      if (form) clearInvalid();
      handNotice((typeof done === 'function' ? done() : done) || '');
    } catch (e) {
      handNotice(e.message, true);
      if (form) flagProblem(e.message);
    } finally {
      buttons.forEach(b => { b.disabled = false; });
      renderControls();
      renderReadSave();
    }
  }

  // ---------- library list ----------
  function renderList() {
    renderReadNote();
    const list = $('hand-list');
    list.replaceChildren();
    if (!(catalog.hand_variants || []).length) {
      list.append(el('p', 'PokerKit is not installed, so hands cannot be replayed. Run "pip install pokerkit" and restart.', 'empty'));
      return;
    }
    if (!catalog.hands.length) list.append(el('p', 'No hands yet. Add one above.', 'empty'));
    for (const hand of catalog.hands) {
      const b = el('button', undefined, 'hand-card');
      b.type = 'button';
      b.title = hand.title;
      b.append(el('strong', hand.title), el('small', `${hand.variant} · ${hand.players} players${hand.photo ? ' · photo' : ''}${hand.source ? ' · ' + hand.source : ''}`));
      if (hand.id === state.id) b.setAttribute('aria-current', 'true');
      if (hand.id === state.savedId) b.classList.add('just-saved');
      b.onclick = () => { state.savedId = null; openHand(hand.id); };
      list.append(b);
    }
  }
  window.renderHandLibrary = renderList;

  // Opening another hand with journal text typed and not saved asks first (journal.js); the same hand again (for example with the bot's folded cards shown) does not.
  async function keepJournal(session, id) {
    if (window.JournalUI && !(await JournalUI.leave(session, id))) throw Error('Your journal text is not saved yet. Save it or discard it, then open the other hand.');
  }

  function openHand(id, keepEditor, quiet) {
    return guarded(async () => {
      if (!quiet) await keepJournal();
      const out = await api('hands/open', { id });
      // An automatic reopen must not undo what the user started while it was loading.
      if (quiet && (state.result || state.id || state.photoFile || $('hand-editor').open || !$('hand-viewer').hidden || (window.Leaks && Leaks.isOpen()))) return;
      state.id = id; state.saved = true; state.photoFile = null; state.source = null;
      window.prefs.set('hands.last', id);
      $('hand-read-notes').replaceChildren();
      setPhoto(out.photo ? `/api/hands/photo?id=${encodeURIComponent(id)}&t=${Date.now()}` : null);
      showResult(out);
      fillEditor(out.record);
      renderList();
      if (keepEditor) {
        const card = $('hand-list').querySelector('.just-saved');
        if (card) card.scrollIntoView({ block: 'nearest' });
      } else {
        $('hand-editor').open = false;
        if (!quiet) reveal(document.querySelector('#hand-viewer .viewer-head'));
      }
      syncEmpty();
    }, 'Hand loaded.');
  }

  function setPhoto(url) {
    clearRead();                 // a different image (or none) is on screen: the read of the old one no longer applies
    if (state.photoUrl && state.photoUrl.startsWith('blob:')) URL.revokeObjectURL(state.photoUrl);
    state.photoUrl = url;
    $('hand-photo').hidden = !url;
    $('hand-photo').classList.remove('large');
    $('hand-editor').classList.toggle('has-photo', Boolean(url));
    if (url) $('hand-photo-img').src = url; else $('hand-photo-img').removeAttribute('src');
    if (url) renderReadNote();
  }

  // ---------- read a photo with Claude (optional; the server decides whether it is set up) ----------
  function renderReadNote() {
    const vision = catalog.vision || {};
    $('hand-read-note').textContent = vision.available
      ? `Sends this photo to Anthropic's Claude API (${vision.model}) using your API key. The result is a draft for you to check; nothing is saved until you save it.`
      : 'Photo reading is not set up. ' + (vision.setup || '');
    if (!vision.available) $('hand-read').disabled = true;   // never re-enable here: guarded() restores buttons it disabled
    $('share-box').hidden = !vision.available;               // the set-up sentence above covers the case where reading is not set up
    $('share-note').textContent = `The site fetches that one image from pokercraft.com, then sends it to Anthropic's Claude API with ${document.documentElement.dataset.mode === 'server' ? "the site's" : 'your'} key. The result is a draft for you to check; nothing is saved until you save it.`;
  }
  // Keeps only what the editor can show; anything missing or of the wrong type falls back to the blank hand.
  function draftRecord(raw) {
    const base = blank();
    const isObject = v => v !== null && typeof v === 'object' && !Array.isArray(v);
    const number = (v, fallback) => (typeof v === 'number' && Number.isFinite(v) ? v : fallback);
    const text = (v, fallback = '') => (typeof v === 'string' ? v : fallback);
    const blinds = isObject(raw.blinds) ? raw.blinds : {};
    const variants = (catalog.hand_variants || []).map(v => v.key);
    return {
      title: text(raw.title).trim(),
      source: text(raw.source),
      variant: variants.includes(raw.variant) ? raw.variant : 'nlhe',
      blinds: { small: number(blinds.small, base.blinds.small), big: number(blinds.big, base.blinds.big), ante: number(blinds.ante, 0) },
      board: typeof raw.board === 'string' || Array.isArray(raw.board) ? raw.board : base.board,
      players: Array.isArray(raw.players) ? raw.players.filter(isObject).map(p => ({
        name: text(p.name), stack: number(p.stack, 0),
        cards: text(p.cards) || (Array.isArray(p.cards) ? p.cards.join(' ') : '') })) : base.players,
      actions: Array.isArray(raw.actions) ? raw.actions.filter(a => isObject(a) && typeof a.player === 'string' && typeof a.action === 'string')
        .map(a => (typeof a.amount === 'number' ? { player: a.player, action: a.action, amount: a.amount } : { player: a.player, action: a.action })) : base.actions,
    };
  }
  // ---------- tall images are cut into overlapping pieces so no text is shrunk ----------
  const TALL = { px: 1500, ratio: 1.4, tile: 1100, overlap: 120, max: 4, wide: 1600, one: 3400000, all: 7500000 };
  const loadImage = blob => new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob), img = new Image();
    img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
    img.onerror = () => { URL.revokeObjectURL(url); reject(Error('That image could not be opened to cut it into pieces.')); };
    img.src = url;
  });
  const canvasBlob = (canvas, type, quality) => new Promise((resolve, reject) =>
    canvas.toBlob(b => (b ? resolve(b) : reject(Error('The image could not be cut into pieces.'))), type, quality));
  const base64Of = blob => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(',')[1]);
    reader.onerror = () => reject(Error('The image could not be prepared for reading.'));
    reader.readAsDataURL(blob);
  });
  // [{type, data}] for a tall image (more than 1500 px high, or more than 1.4 times its width), null for any other.
  // Pieces are about 1100 px high with 120 px overlap, at most 4, evenly sized; PNG unless that is too big, then JPEG.
  async function tilesOf(blob) {
    const img = await loadImage(blob);
    const w = img.naturalWidth, h = img.naturalHeight;
    if (!(h > TALL.px || h > TALL.ratio * w)) return null;
    const scale = Math.min(1, TALL.wide / w);
    const count = Math.min(TALL.max, Math.max(2, Math.ceil((h - TALL.overlap) / (TALL.tile - TALL.overlap))));
    const each = Math.ceil((h + (count - 1) * TALL.overlap) / count);            // source rows in one piece
    const canvases = [];
    for (let i = 0; i < count; i++) {
      const canvas = document.createElement('canvas');
      canvas.width = Math.round(w * scale); canvas.height = Math.round(each * scale);
      canvas.getContext('2d').drawImage(img, 0, Math.min(i * (each - TALL.overlap), h - each), w, each, 0, 0, canvas.width, canvas.height);
      canvases.push(canvas);
    }
    const tooBig = list => list.some(b => b.size > TALL.one) || list.reduce((n, b) => n + b.size, 0) > TALL.all;
    let type = 'image/png', pieces = await Promise.all(canvases.map(c => canvasBlob(c, type)));
    if (tooBig(pieces)) { type = 'image/jpeg'; pieces = await Promise.all(canvases.map(c => canvasBlob(c, type, 0.9))); }
    if (tooBig(pieces)) throw Error('That image is too large to be read automatically. Save a smaller copy and try again.');
    return Promise.all(pieces.map(async b => ({ type, data: await base64Of(b) })));
  }
  async function readImage(blob) {
    const tiles = await tilesOf(blob);
    if (!tiles && blob.size > 3700000) throw Error('To be read automatically a photo must be under 3.7 MB. Save a smaller copy and try again.');
    // the JSON form carries the tiles and the share page's hints; any other photo is sent as it always was
    const images = tiles || (readState.hint ? [{ type: blob.type, data: await base64Of(blob) }] : null);
    const response = images
      ? await fetch('/api/hands/read-photo', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ images, hint: readState.hint || {} }) })
      : await fetch('/api/hands/read-photo', { method: 'POST', headers: { 'Content-Type': blob.type }, body: blob });
    const json = await response.json().catch(() => ({}));
    if (!response.ok) throw Error(json.error || 'The photo could not be read.');
    return json;
  }

  // ---------- a hand read from an image can also go straight into played hands ----------
  function clearRead() {
    readState.on = false; readState.checked = false; readState.hint = null; readState.saved = null;
    $('hand-read-warnings').replaceChildren();
    $('hand-read-warn-head').hidden = true;
    renderReadSave();
  }
  function syncHero(preferred) {
    const names = [...$('ed-players').children].map(row => row.children[1].value.trim()).filter(Boolean);
    const keep = preferred || $('ed-hero').value;
    $('ed-hero').replaceChildren(new Option('Choose a player', ''), ...names.map(n => new Option(n, n)));
    $('ed-hero').value = names.includes(keep) ? keep : '';
  }
  function renderReadSave() {
    const ready = readState.on && readState.checked && Boolean($('ed-hero').value);
    $('ed-hero-label').hidden = $('ed-save-played').hidden = !readState.on;
    $('ed-save-played').disabled = !ready;
    $('ed-save-played').title = ready ? '' : readState.checked ? 'Choose which player you are first.' : 'Choose "Check and replay" first; the replay has to accept the hand.';
    $('played-saved').hidden = !readState.saved;
    if (readState.saved) {
      $('played-saved-text').textContent = readState.saved.message;
      $('played-open').hidden = !readState.saved.id;
    }
  }
  $('ed-hero').onchange = renderReadSave;
  for (const kind of ['input', 'change']) {
    $('hand-editor').addEventListener(kind, event => {         // an edit means the replay has not seen this version yet
      if (!readState.on || event.target.id === 'ed-hero') return;
      readState.checked = false; readState.saved = null;
      renderReadSave();
    });
  }
  $('ed-save-played').onclick = () => guarded(async () => {
    ensureTitle();
    readState.saved = await api('hands/save-read', { record: readEditor(), hero: $('ed-hero').value });
  }, () => readState.saved.message, true);
  $('played-open').onclick = () => {
    const where = readState.saved;
    if (where && where.id) HandsUI.openPlayed(where.session, where.id);
  };

  // Opens a read as a draft in the editor: hero chosen, warnings above the notes, and the replay's verdict.
  async function showDraft(json) {
    if (!json.record) throw Error((json.notes && json.notes[0]) || 'The photo could not be read as a poker hand.');
    stop(); leavePractice();
    $('hand-viewer').hidden = true;
    const draft = draftRecord(json.record);
    if (!draft.title) draft.title = fallbackTitle(draft.players);
    fillEditor(draft);
    clearInvalid();
    $('hand-editor').open = true;
    syncEmpty();
    const warnings = (json.warnings || []).map(String);
    $('hand-read-warnings').replaceChildren(...warnings.map(w => el('li', w)));
    $('hand-read-warn-head').hidden = !warnings.length;
    $('hand-read-notes').replaceChildren(...(json.notes || []).map(note => el('li', String(note))));
    reveal($('hand-editor'));
    readState.on = true; readState.saved = null;
    syncHero(typeof json.hero === 'string' ? json.hero : '');
    let problem = json.check !== 'ok' ? json.check : null;
    if (problem && /title/.test(problem)) {          // only the blank title failed, and the form now has one: check again
      try { await api('hands/replay', { record: readEditor() }); problem = null; } catch (e) { problem = e.message; }
    }
    readState.checked = !problem;
    renderReadSave();
    if (problem) throw Error('Draft read, but it does not replay yet: ' + problem);
  }
  async function readCurrent() {
    const blob = state.photoFile || await (await fetch(state.photoUrl)).blob();
    await showDraft(await readImage(blob));
  }
  $('hand-read').onclick = () => guarded(readCurrent, 'Draft read from the photo. Check it against the photo, then choose Check and replay.');

  // ---------- a GGPoker share link: the site fetches the one image, the page cuts it up and sends it ----------
  const headerText = (response, name) => { try { return decodeURIComponent(response.headers.get(name) || ''); } catch (e) { return ''; } };
  $('share-read').onclick = () => guarded(async () => {
    const url = $('share-url').value.trim();
    if (!url) throw Error('Paste a GGPoker share link first.');
    const response = await fetch('/api/hands/share-image', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ url }) });
    if (!response.ok) throw Error((await response.json().catch(() => ({}))).error || 'The link could not be read.');
    const blob = await response.blob();
    const hint = { hero: headerText(response, 'X-Share-Hero'), title: headerText(response, 'X-Share-Title'), source: 'GGPoker PokerCraft share link' };
    $('hand-new').onclick();
    state.photoFile = new File([blob], 'pokercraft.png', { type: 'image/png' });
    setPhoto(URL.createObjectURL(state.photoFile));          // shown from a blob URL; nothing remote is loaded by the page
    readState.hint = hint;                                   // after setPhoto: it clears the read state
    await readCurrent();
  }, 'Draft read from the link. Check it against the image, then choose Check and replay.');
  $('share-url').onkeydown = event => { if (event.key === 'Enter') $('share-read').click(); };

  // ---------- viewer ----------
  function showResult(out) {
    stop();
    leavePractice();
    state.result = out; state.step = 0;
    state.captions = Array.isArray(out.captions) ? out.captions : null;     // a sample hand explains each step
    $('ring').dataset.game = out.record.variant;      // ring.js picks the table colours from this
    if (window.Leaks) Leaks.close();
    $('hand-viewer').hidden = false;
    syncEmpty();
    $('hand-title').textContent = out.record.title;
    $('hand-sub').textContent = `${out.variant_name} · ${out.record.players.length} players · blinds ${money(out.record.blinds.small)}/${money(out.record.blinds.big)}` +
      (out.record.blinds.ante ? ` · ante ${money(out.record.blinds.ante)}` : '') + (state.saved ? '' : ' · what-if, not saved');
    if (window.PlayedHands) PlayedHands.bar(state.source ? out : null);
    if (window.FeedUI) FeedUI.bar(out, state.source ? { source: 'played', session: state.source.session, id: state.source.id } : null);
    if (window.SendHandUI) SendHandUI.bar(out, state.source ? { source: 'played', session: state.source.session, id: state.source.id } : null);      // "Send to…" (sendhand.js)
    const rules = rulesBox(out.record.variant);
    $('hand-rules').replaceChildren(...(rules ? [rules] : []));
    const log = $('hand-log');
    log.replaceChildren(...out.frames.map((frame, i) => {
      const item = el('li');
      const b = el('button', frame.note, 'log-line');
      b.type = 'button';
      b.onclick = () => { stop(); go(i); };
      item.append(b);
      return item;
    }));
    const streets = $('hand-streets');
    const firsts = {};
    out.frames.forEach((frame, i) => { if (!(frame.street in firsts)) firsts[frame.street] = i; });
    streets.replaceChildren(...Object.entries(firsts).map(([street, index]) => {
      const last = out.frames.filter(f => f.street === street && !f.result).pop() || out.frames[index];
      const b = el('button', undefined, 'street');
      b.type = 'button';
      b.append(el('span', street), el('strong', money(last.pot)));
      b.dataset.index = index;
      b.onclick = () => { stop(); go(index); };
      return b;
    }));
    if (window.HandMath) HandMath.load(out, i => { stop(); go(i); });
    if (window.JournalUI) JournalUI.load(state.source, out);        // the Journal block under the Decision maths (journal.js)
    if (window.RiverUI) RiverUI.offer(out);
    if (window.TurnUI) TurnUI.offer(out);
    if (window.OmahaUI) OmahaUI.offer(out);
    if (window.SolveHand) SolveHand.load(out);
    ring.clear();
    go(0, true);
    const known = out.record.players.filter(p => p.cards.length);
    $('hand-swap').hidden = known.length !== 2 || Boolean(state.source);
    if (known.length === 2) $('hand-swap').textContent = `What if ${known[0].name} and ${known[1].name} swapped cards?`;
    fillPracticeSetup(out.record, out.played && out.played.hero);
    // Practice only works on a saved hand: show its setup then (the existing browser checks expect the selects
    // to be reachable straight after opening a hand); an unsaved what-if keeps it folded away.
    $('practice-setup').open = state.saved;
  }

  // A hand played on a chess clock: every step shows each seat's clock as it stood, and the decision's time (exact: from the record).
  function showClocks(frame) {
    const base = {};
    for (const [name, c] of Object.entries(frame.clocks || {})) base[name] = { ms: c.ms, snap: c.snap, low: c.low, active: false };
    ring.setClocks(Object.keys(base).length ? base : null);
  }
  function clockNote(frame) {
    const c = frame.clock;
    if (!c || !window.ClockUI) return '';
    const t = ClockUI.text;
    return ` (${c.player}: ${(c.ms / 1000).toFixed(1)} s, clock ${t(c.before)} to ${t(c.after)}${c.snap ? ', snap time' : ''}${c.flag ? ', time ran out' : ''})`;
  }

  function go(index, instant) {
    const frames = state.result.frames;
    state.step = Math.max(0, Math.min(frames.length - 1, index));
    const frame = frames[state.step];
    if (state.source && state.step === frames.length - 1 && window.GoalsUI) GoalsUI.reviewed(state.source);     // counts as a review (goals)
    showClocks(frame);
    ring.play = { hero: null, size: frame.players.length, out: [] };       // replays use the same canvas-sized layout as every other table (nobody is "you")
    ring.show(frame, instant);
    $('hand-note').textContent = frame.note + clockNote(frame);
    $('hand-caption').hidden = !state.captions;
    $('hand-caption').textContent = state.captions ? state.captions[state.step] || '' : '';
    $('hand-step').textContent = `Step ${state.step + 1} of ${frames.length}`;
    [...$('hand-log').children].forEach((li, i) => li.firstChild.classList.toggle('current', i === state.step));
    const current = $('hand-log').children[state.step];
    if (current && !instant) {            // keep the current line visible inside the list only: scrollIntoView would also scroll the whole page away from the table
      let box = $('hand-log');
      while (box && box !== document.body && box.scrollHeight <= box.clientHeight + 1) box = box.parentElement;
      if (box && box !== document.body && box !== document.documentElement && getComputedStyle(box).overflowY !== 'visible') {
        const row = current.getBoundingClientRect(), view = box.getBoundingClientRect();
        if (row.top < view.top) box.scrollTop -= view.top - row.top;
        else if (row.bottom > view.bottom) box.scrollTop += row.bottom - view.bottom;
      }
    }
    [...$('hand-streets').children].forEach(b => b.classList.toggle('current', frame.street === b.firstChild.textContent));
    // equity: show the most recent figure at or before this step
    const withEquity = frames.slice(0, state.step + 1).filter(f => f.equity).pop();
    const box = $('hand-equity');
    box.replaceChildren();
    if (frame.result) {
      const r = frame.result;
      box.append(el('h3', 'Result'));
      for (const [name, net] of Object.entries(r.payoffs)) {
        if (net !== 0) box.append(el('p', `${name}: ${net > 0 ? '+' : '−'}${money(Math.abs(net))}`, net > 0 ? 'up' : 'down'));
      }
      for (const hand of r.hands) {
        box.append(el('p', `${hand.name} shows ${hand.hands.map((made, i) => (r.pots.length > 1 ? r.pots[i].split(' (')[0] + ': ' : '') + (made ? `${handName(made)} (${pretty(made.cards)})` : 'no qualifying hand')).join(' · ')}`, 'fine'));
      }
    } else if (withEquity) {
      box.append(el('h3', `Equity on the ${withEquity.street.toLowerCase()}`));
      for (const share of withEquity.equity.shares) {
        const row = el('div', undefined, 'prob');
        const bar = el('progress');
        bar.max = 1; bar.value = share.share;
        bar.setAttribute('aria-label', `${share.name} equity`);
        row.append(el('span', share.name), bar, el('span', (share.share * 100).toFixed(1) + '%'));
        box.append(row);
      }
      box.append(el('p', withEquity.equity.exact ? 'Exact: every remaining board counted.' : `Estimated from ${money(withEquity.equity.samples || 4000)} sampled boards (about ±${(98 / Math.sqrt(withEquity.equity.samples || 4000)).toFixed(1)} points at worst).`, 'fine'));
    } else {
      box.append(el('p', 'Equity appears once every player still in the hand has known cards.', 'fine'));
    }
    if (window.HandMath) HandMath.show(state.step);
    if (window.JournalUI) JournalUI.at(state.step);
    if (window.SolveHand) SolveHand.show(state.step);
    if (window.Rabbit) Rabbit.review(state.result, state.step === frames.length - 1, window.HandsUI ? HandsUI.ref() : null);
    renderControls();
  }

  function renderControls() {
    if (!state.result) return;
    const last = state.result.frames.length - 1;
    $('hand-first').disabled = $('hand-prev').disabled = state.step === 0;
    $('hand-next').disabled = $('hand-last').disabled = state.step === last;
    $('hand-play').textContent = state.timer ? 'Pause' : state.step === last ? 'Replay' : 'Play';
    refreshPracticeStart();
  }
  function stop() { if (state.timer) { clearInterval(state.timer); state.timer = null; } renderControls(); }
  function play() {
    if (state.timer) { stop(); return; }
    if (state.step === state.result.frames.length - 1) go(0, true);
    state.timer = setInterval(() => {
      if (state.step >= state.result.frames.length - 1) { stop(); return; }
      go(state.step + 1);
    }, Number($('hand-speed').value));
    renderControls();
  }
  $('hand-first').onclick = () => { stop(); go(0); };
  $('hand-prev').onclick = () => { stop(); go(state.step - 1); };
  $('hand-next').onclick = () => { stop(); go(state.step + 1); };
  $('hand-last').onclick = () => { stop(); go(state.result.frames.length - 1); };
  $('hand-play').onclick = play;
  $('hand-speed').onchange = () => {
    window.prefs.set('hands.speed', $('hand-speed').value);
    if (state.timer) { stop(); play(); }
  };
  const savedSpeed = window.prefs.get('hands.speed', '');
  if ([...$('hand-speed').options].some(o => o.value === savedSpeed)) $('hand-speed').value = savedSpeed;
  document.addEventListener('keydown', e => {
    if (section.hidden || !state.result || $('hand-viewer').hidden || practice.on || /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (e.key === 'ArrowRight') { e.preventDefault(); stop(); go(state.step + 1); }
    if (e.key === 'ArrowLeft') { e.preventDefault(); stop(); go(state.step - 1); }
  });
  $('hand-swap').onclick = () => {
    const record = readEditor();
    const known = record.players.filter(p => p.cards.trim());
    [known[0].cards, known[1].cards] = [known[1].cards, known[0].cards];
    fillEditor(record);
    check();
  };

  // ---------- editor ----------
  // The editor follows the game: stud rows have seven card slots (the street each is dealt on), the others one field.
  const STUD_SLOTS = [['1st, face down, third street', 'down'], ['2nd, face down, third street', 'down'], ['3rd, face up, third street', 'up'],
    ['4th, face up, fourth street', 'up'], ['5th, face up, fifth street', 'up'], ['6th, face up, sixth street', 'up'], ['7th, face down, seventh street', 'down']];
  const editorGame = () => (catalog.editor_variants || catalog.hand_variants || []).find(v => v.key === $('ed-variant').value) || { key: $('ed-variant').value, family: 'board', hole_cards: 2 };
  const edFamily = () => editorGame().family || 'board';
  function playerRow(player, family) {
    const row = el('div', undefined, 'player-row');
    const name = el('input'), stack = el('input'), remove = el('button', '×', 'row-remove');
    name.placeholder = 'Name'; name.value = player.name || ''; name.setAttribute('aria-label', 'Player name');
    stack.type = 'number'; stack.min = 1; stack.placeholder = 'Stack'; stack.value = player.stack || ''; stack.setAttribute('aria-label', 'Starting stack');
    const list = Array.isArray(player.cards) ? player.cards : String(player.cards || '').split(/[\s,]+/).filter(Boolean);
    let cards;
    if (family === 'stud') {
      cards = el('div', undefined, 'stud-slots');
      cards.setAttribute('role', 'group');
      cards.setAttribute('aria-label', 'Cards in the order dealt');
      STUD_SLOTS.forEach(([label, side], i) => {
        const slot = el('input', undefined, 'slot slot-' + side);
        slot.placeholder = side === 'up' ? 'up' : 'down';
        slot.maxLength = 3;
        slot.value = list[i] && list[i] !== '??' ? list[i] : (list[i] === '??' ? '??' : '');
        slot.setAttribute('aria-label', `Card ${label}`);
        cards.append(slot);
      });
    } else {
      cards = el('input');
      const n = editorGame().hole_cards;
      cards.placeholder = family === 'draw' || n > 2 ? `${n} cards, e.g. ` + ['Ah', 'Kd', '2c', '3s', '9h', '7d'].slice(0, n).join(' ') : 'Cards, e.g. Ah Kd';
      cards.setAttribute('aria-label', family === 'draw' ? 'Cards dealt before the first draw' : 'Hole cards');
      cards.value = list.join(' ');
    }
    remove.type = 'button';
    remove.setAttribute('aria-label', 'Remove player');
    remove.onclick = () => { row.remove(); labelRows(); };
    row.append(el('span', '', 'pos'), name, stack, cards, remove);
    row.dataset.family = family || 'board';
    return row;
  }
  function labelRows() {
    const rows = [...$('ed-players').children];
    const n = rows.length;
    const tails = { 0: [], 1: ['BTN'], 2: ['CO', 'BTN'], 3: ['UTG', 'CO', 'BTN'], 4: ['UTG', 'MP', 'CO', 'BTN'], 5: ['UTG', 'UTG1', 'MP', 'CO', 'BTN'],
      6: ['UTG', 'UTG1', 'MP', 'HJ', 'CO', 'BTN'], 7: ['UTG', 'UTG1', 'UTG2', 'MP', 'HJ', 'CO', 'BTN'] };
    let labels = n === 2 ? ['SB/BTN', 'BB'] : ['SB', 'BB', ...(tails[n - 2] || [])];
    if (editorGame().short && n > 2) labels = tails[n] || [...Array.from({ length: n - 1 }, (_, i) => `Seat ${i + 1}`), 'BTN'];     // Short Deck: from under the gun to the button, who posts the blind
    if (edFamily() === 'stud') labels = n === 2 ? ['BTN', 'Seat 1'] : [...Array.from({ length: n - 1 }, (_, i) => `Seat ${i + 1}`), 'BTN'];
    rows.forEach((row, i) => { row.firstChild.textContent = labels[i] || '—'; });
    $('ed-add-player').disabled = n >= 9;
  }
  // Text that depends on the game: the blind labels, the board, the help under the players and under the actions.
  const EDITOR_HELP = {
    board: ['Start with the small blind, then the big blind, then the players in the order they act before the flop, ending with the button. Stacks are before blinds and antes. Leave cards blank if you never saw them.',
      'Actions: fold, check, call, bet N, raise N (N is the total the player raised to), allin. Do not write blinds, antes or street names; the engine works those out.'],
    stud: ['List the players in seat order, ending with the button (the dealer). Stacks are before antes. Each player has up to seven card slots in the order dealt: the first two and the last are face down, the other four face up. Leave a down card blank if you never saw it; up cards must be filled in, because they decide who acts.',
      'Actions: bring-in (the engine posts it for the player with the low up card; the highest in razz), complete N (the total), call, raise N, bet N, check, fold, allin. Do not write antes or street names.'],
    short: ['List the player after the button first and the button last. With two players, list the button first. Cards come from a 36-card deck: 6 to Ace, no twos to fives. Stacks are before the ante and the blind. Leave cards blank if you never saw them.',
      'Actions: fold, check, call, bet N, raise N (N is the total the player raised to), allin. Do not write the ante or the button blind (the engine posts them); the ante is the field below the blind, and the button posts the blind.'],
    draw: ['Start with the small blind, then the big blind, then the players in the order they act, ending with the button. Write each player\'s first cards. Leave them blank if you never saw them.',
      'Actions: fold, check, call, bet N, raise N, allin. A draw is "Name: draw Ah Kd > 2c 3c" (the cards thrown away, then the cards that came), "Name: draw 2" when only the number is known, or "Name: stand pat". Write the draws in the order they happened, after the betting round they follow.'],
  };
  function syncEditorGame() {
    const family = edFamily(), game = editorGame();
    const stud = family === 'stud';
    $('ed-small-l').textContent = stud ? 'Bring-in' : 'Small blind';
    $('ed-big-l').textContent = stud ? 'Small bet (the big bet is twice this)' : 'Big blind';
    $('ed-board-label').hidden = family !== 'board';
    $('ed-board').disabled = family !== 'board';
    const boardText = $('ed-board-label').firstChild;                          // the label's own text, before its input
    if (boardText && boardText.nodeType === 3) boardText.textContent = game.door ? 'Board (1, 3, 4 or 5 cards; the first is the door card)' : 'Board (0, 3, 4 or 5 cards)';
    const help = game.short ? EDITOR_HELP.short : EDITOR_HELP[family] || EDITOR_HELP.board;
    $('ed-small').parentElement.hidden = Boolean(game.short);               // Short Deck has one blind, the button's
    if (game.short) { $('ed-big-l').textContent = 'Button blind'; }
    $('ed-players-help').textContent = help[0];
    $('ed-actions-help').textContent = help[1];
    $('ed-actions').placeholder = stud ? 'Ann: bring-in\nBob: complete 4\nCy: fold' : family === 'draw' ? 'Ann: raise 4\nBob: call\nAnn: draw Kd 8c > 2h 3d\nBob: stand pat'
      : 'FunDumb: allin\nRT22: fold\nLynch088: raise 6000';
    if (game.draw_after_flop && family === 'board') $('ed-actions-help').textContent += ' This game has one draw after the flop: write it as "Name: draw 2c 3d 7s > Ac Kd 4h", "Name: draw 2" or "Name: stand pat".';
    if (game.discard && family === 'board') $('ed-actions-help').textContent += ' Everyone still in discards one card, nothing comes back: write it as "Name: discard 7s", or "Name: discard 1" when the card was not seen. Write each discard right after the betting round it follows.';
  }
  function rebuildRows() {
    const family = edFamily();
    const old = [...$('ed-players').children].map(row => {
      const [, name, stack, cards] = row.children;
      return { name: name.value, stack: Number(stack.value) || '', cards: cardsOf(cards) };
    });
    $('ed-players').replaceChildren(...old.map(p => playerRow({ ...p, cards: family === 'stud' ? p.cards.split(/[\s,]+/).filter(Boolean) : p.cards }, family)));
    labelRows();
  }
  // What a card control holds, as the text the server reads: a stud player's slots become the cards in the order dealt,
  // with ?? for a blank down card that has a dealt card after it.
  function cardsOf(control) {
    if (!control.classList.contains('stud-slots')) return control.value;
    const values = [...control.children].map(i => i.value.trim());
    let last = -1;
    values.forEach((v, i) => { if (v) last = i; });
    return values.slice(0, last + 1).map(v => v || '??').join(' ');
  }
  function fillEditor(record) {
    $('ed-title').value = record.title || '';
    $('ed-source').value = record.source || '';
    $('ed-variant').replaceChildren(...(catalog.editor_variants || catalog.hand_variants || []).map(v => new Option(`${v.name} (${v.hole_cards} cards)`, v.key)));
    $('ed-variant').value = record.variant || 'nlhe';
    syncEditorGame();
    stakesTouched = true;                // a loaded hand keeps its own stakes when the game is changed
    $('ed-small').value = record.blinds.small; $('ed-big').value = record.blinds.big; $('ed-ante').value = record.blinds.ante || 0;
    $('ed-board').value = Array.isArray(record.board) ? record.board.join(' ') : record.board || '';
    const family = edFamily();
    $('ed-players').replaceChildren(...record.players.map(p => playerRow(p, family)));
    $('ed-actions').value = record.actions.map(actionLine).join('\n');
    labelRows();
  }
  function actionLine(a) {
    if (a.action === 'bringin') return `${a.player}: bring-in`;
    if (a.action === 'draw') {
      const pine = Boolean(editorGame().discard);          // Pineapple: a discard brings nothing back
      if (Array.isArray(a.discard)) return a.discard.length ? (pine ? `${a.player}: discard ${a.discard.join(' ')}` : `${a.player}: draw ${a.discard.join(' ')} > ${(a.cards || []).join(' ')}`) : `${a.player}: stand pat`;
      return Number(a.count) ? `${a.player}: ${pine ? 'discard' : 'draw'} ${a.count}` : `${a.player}: stand pat`;
    }
    return `${a.player}: ${a.action}${a.amount ? ' ' + a.amount : ''}`;
  }
  // One line of the actions box. "Name: raise 6000", "Name: bring-in", "Name: complete 4", "Name: draw Ah Kd > 2c 3c",
  // "Name: draw 2" (only the number is known) and "Name: stand pat".
  function parseActionLine(line, i) {
    const text = line.trim();
    const bad = () => Error(`Action line ${i + 1} is not understood: "${text}". Write it as "Name: raise 6000", "Name: bring-in", "Name: complete 4", "Name: draw Ah Kd > 2c 3c" or "Name: stand pat".`);
    let m = text.match(/^(.+?)\s*[: ]\s*(?:stands?\s+pat|pat)\s*$/i);
    if (m) return { player: m[1].trim(), action: 'draw', count: 0 };
    m = text.match(/^(.+?)\s*[: ]\s*(?:draws?|discards?)\s+(.+)$/i);
    if (m) {
      const rest = m[2].trim();
      if (/^\d+$/.test(rest)) return { player: m[1].trim(), action: 'draw', count: Number(rest) };
      const parts = rest.split(/\s*(?:->|=>|>|\bfor\b|\bwith\b|\bgets?\b)\s*/i);
      if (parts.length === 1 && editorGame().discard) return { player: m[1].trim(), action: 'draw', discard: parts[0] };       // Pineapple: one card, none back
      if (parts.length !== 2) throw Error(`Action line ${i + 1}: write a draw as "${m[1].trim()}: draw Ah Kd > 2c 3c" (the cards thrown away, then the cards that came), or "draw 2" if only the number is known.`);
      return { player: m[1].trim(), action: 'draw', discard: parts[0], cards: parts[1] };
    }
    m = text.match(/^(.+?)\s*[: ]\s*(?:brings?[- ]?it[- ]?in|bring[- ]?in)\s*$/i);
    if (m) return { player: m[1].trim(), action: 'bringin' };
    m = text.match(/^(.+?)\s*[: ]\s*(fold|check|call|bet|raise|allin|all-in|all in|complete)(?:s|d)?\s*(?:to\s*)?([\d,]*)$/i);
    if (!m) throw bad();
    const kind = m[2].toLowerCase().replace(/[- ]/, '');
    const action = { player: m[1].trim(), action: kind === 'complete' ? 'raise' : kind };
    if (m[3]) action.amount = Number(m[3].replace(/,/g, ''));
    return action;
  }
  function readEditor() {
    const actions = [];
    $('ed-actions').value.split('\n').forEach((line, i) => { if (line.trim()) actions.push(parseActionLine(line, i)); });
    const family = edFamily();
    return {
      title: $('ed-title').value, source: $('ed-source').value, variant: $('ed-variant').value,
      blinds: { small: Number($('ed-small').value), big: Number($('ed-big').value), ante: Number($('ed-ante').value) || 0 },
      players: [...$('ed-players').children].map(row => {
        const [, name, stack, cards] = row.children;
        return { name: name.value, stack: Number(stack.value), cards: cardsOf(cards) };
      }),
      board: family === 'board' ? $('ed-board').value : '', actions,
    };
  }
  let stakesTouched = false;
  ['ed-small', 'ed-big', 'ed-ante'].forEach(id => $(id).addEventListener('input', () => { stakesTouched = true; }));
  $('ed-variant').onchange = () => {
    syncEditorGame();
    rebuildRows();
    const game = (catalog.variants || []).find(v => v.key === $('ed-variant').value);
    if (!stakesTouched && game && game.stakes && game.stakes.length === 3) {
      [$('ed-ante').value, $('ed-small').value, $('ed-big').value] = game.stakes;
    } else if (!stakesTouched && game && !game.stakes.length) {
      $('ed-ante').value = 0; $('ed-small').value = 1; $('ed-big').value = 2;
    }
    handNotice('');
  };
  function check() {
    return guarded(async () => {
      ensureTitle();
      const out = await api('hands/replay', { record: readEditor() });
      state.saved = false; state.source = null;
      showResult(out);
      if (readState.on) { readState.checked = true; syncHero(); }
      reveal($('hand-viewer'));
    }, 'Replay updated. This version is not saved yet.', true);
  }
  $('ed-check').onclick = check;
  $('ed-save').onclick = () => guarded(async () => {
    ensureTitle();
    const { id } = await api('hands/save', { record: readEditor() });
    if (state.photoFile) {
      const response = await fetch(`/api/hands/photo?id=${encodeURIComponent(id)}`, {
        method: 'POST', headers: { 'Content-Type': state.photoFile.type }, body: state.photoFile });
      if (!response.ok) throw Error('The hand was saved, but the photo was not: ' + (await response.json()).error);
    } else if (state.id && state.id !== id && state.photoUrl && !state.photoUrl.startsWith('blob:')) {
      // a changed copy of a saved hand keeps the original photo
      const blob = await (await fetch(state.photoUrl)).blob();
      await fetch(`/api/hands/photo?id=${encodeURIComponent(id)}`, { method: 'POST', headers: { 'Content-Type': blob.type }, body: blob });
    }
    await refresh();
    state.savedId = id;
    await openHand(id, true);
  }, 'Saved to the library.', true);
  $('ed-add-player').onclick = () => { $('ed-players').append(playerRow({}, edFamily())); labelRows(); };

  function blank() {
    return { title: '', source: '', variant: 'nlhe', blinds: { small: 1, big: 2, ante: 0 }, board: '',
      players: [{ name: 'Small blind', stack: 200 }, { name: 'Big blind', stack: 200 }, { name: 'Button', stack: 200 }], actions: [] };
  }
  $('hand-new').onclick = () => {
    if (window.Leaks) Leaks.close();
    stop();
    leavePractice();
    state.id = null; state.saved = false; state.result = null; state.photoFile = null; state.savedId = null; state.source = null;
    $('played-bar').hidden = true;
    $('hand-read-notes').replaceChildren();
    setPhoto(null);
    $('hand-viewer').hidden = true;
    fillEditor(blank());
    stakesTouched = false;
    $('hand-editor').open = true;
    clearInvalid();
    syncEmpty();
    renderList();
    handNotice('Fill in the hand, then choose "Check and replay".');
    $('ed-title').focus();
  };
  $('hand-photo-input').onchange = () => {
    const file = $('hand-photo-input').files[0];
    $('hand-photo-input').value = '';
    if (!file) return;
    if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type)) { handNotice('Photos must be PNG, JPEG or WebP.', true); return; }
    if (file.size > 12 * 1024 * 1024) { handNotice('Photos can be at most 12 MB.', true); return; }
    $('hand-new').onclick();
    state.photoFile = file;
    setPhoto(URL.createObjectURL(file));
    handNotice('Photo attached. Copy the hand from it into the form; the photo is saved with the hand.');
  };
  $('hand-photo-img').onclick = () => $('hand-photo').classList.toggle('large');


  // ---------- practise a saved hand ----------
  const practice = { on: false, gen: 0, busy: false, token: null, settings: null, view: null, board: [], position: '' };
  const pause = ms => (REDUCE.matches ? Promise.resolve() : new Promise(resolve => setTimeout(resolve, ms)));
  const viewerPart = selector => document.querySelector('#hand-viewer ' + selector);
  const potLabels = key => ((catalog.variants || []).find(v => v.key === key) || { pots: ['High hand'] }).pots;

  function practiceStatus(text, isError) {
    $('pr-status').textContent = text;
    $('pr-status').classList.toggle('error', Boolean(isError));
  }
  function fillPracticeSetup(record, hero) {
    const known = record.players.find(p => p.name === hero) || record.players.find(p => p.cards.length);
    $('pr-hero').replaceChildren(...record.players.map(p => new Option(p.name, p.name)));
    $('pr-hero').value = (known || record.players[0]).name;
    const games = (catalog.hand_variants || []).slice();
    const extra = (catalog.variants || []).find(v => v.key === record.variant);     // Dramaha comes from a played hand
    if (extra && !games.some(v => v.key === record.variant)) games.push({ key: extra.key, name: extra.name, hole_cards: extra.hole_cards });
    $('pr-game').replaceChildren(...games.map(v => {
      const option = new Option(v.name, v.key);
      if (v.hole_cards * record.players.length * (v.key === 'dramaha' ? 2 : 1) + 5 > 52) { option.disabled = true; option.textContent += ' (too many players for one deck)'; }
      return option;
    }));
    $('pr-game').value = record.variant;
    // Settings come back per hand; a hand never opened before starts from its own defaults.
    const saved = (practiceKey() && window.prefs.get('hands.practice.' + practiceKey(), null)) || {};
    const pick = (select, value) => { if (value && [...select.options].some(o => o.value === value && !o.disabled)) select.value = value; };
    pick($('pr-hero'), practiceKey() ? window.prefs.get('hands.hero.' + practiceKey(), '') : '');
    pick($('pr-game'), saved.game);
    $('pr-cards').value = 'same';
    $('pr-opp').value = 'balanced';
    syncPracticeCards();
    if (saved.game === $('pr-game').value) pick($('pr-cards'), saved.cards);
    pick($('pr-opp'), saved.opp === 'equity' ? 'balanced' : saved.opp);
    $('pr-opp-about').textContent = window.profileAbout($('pr-opp').value);
    syncPracticeShuffle();
  }
  function savePracticeSetup() {
    if (!practiceKey()) return;
    window.prefs.set('hands.hero.' + practiceKey(), $('pr-hero').value);
    window.prefs.set('hands.practice.' + practiceKey(), { game: $('pr-game').value, cards: $('pr-cards').value, opp: $('pr-opp').value });
  }
  for (const id of ['pr-hero', 'pr-game', 'pr-cards', 'pr-opp']) $(id).addEventListener('change', savePracticeSetup);
  $('pr-opp').addEventListener('change', () => { $('pr-opp-about').textContent = window.profileAbout($('pr-opp').value); });
  function syncPracticeCards() {
    const same = state.result && $('pr-game').value === state.result.record.variant;
    $('pr-cards').options[0].disabled = !same;
    $('pr-cards').options[2].disabled = !same;
    if (!same) $('pr-cards').value = 'fresh';
    syncPracticeShuffle();
  }
  function syncPracticeShuffle() {
    $('pr-shuffle').disabled = $('pr-cards').options[2].disabled || $('pr-start').disabled;
  }
  function refreshPracticeStart() {
    const ready = Boolean(state.result) && state.saved && Boolean(state.id || state.source);
    $('pr-start').disabled = !ready;
    $('pr-hint').textContent = !state.result ? '' : ready ? '' : 'Save this version to the library to practise it.';
    syncPracticeShuffle();
  }
  $('pr-game').onchange = syncPracticeCards;

  function showPracticeUi(on) {
    viewerPart('.replay-nav').hidden = on;
    if (window.HandMath) HandMath.hide(on);
    $('hand-streets').hidden = on;
    viewerPart('.viewer-grid').hidden = on;
    $('practice-setup').hidden = on;
    $('practice').hidden = !on;
    if (on) $('practice-setup').open = true;
    if (on) $('hand-swap').hidden = true;
    else if (state.result) $('hand-swap').hidden = state.result.record.players.filter(p => p.cards.length).length !== 2 || Boolean(state.source);
  }
  // Leave practice mode completely: stop any animation in flight, restore the replay controls and table colours.
  function leavePractice() {
    practice.gen += 1;
    practice.on = false; practice.busy = false; practice.token = null; practice.view = null;
    showPracticeUi(false);
    $('pr-actions').replaceChildren();
    $('pr-result').replaceChildren();
    clearBeats();
    $('pr-end').hidden = true;
    if (state.result) $('ring').dataset.game = state.result.record.variant;
  }

  function startPractice(seed) {
    const gen = ++practice.gen;
    const settings = practice.settings = practice.settings && seed !== undefined ? { ...practice.settings, seed } : {
      ...(state.source ? { played: { session: state.source.session, id: state.source.id, show_folded: state.source.show_folded } } : { id: state.id }),
      hero: $('pr-hero').value, variant: $('pr-game').value, cards: $('pr-cards').value,
      opponents: $('pr-opp').value, seed: seed ?? Math.floor(Math.random() * 900000) + 1 };
    stop();
    practice.on = true; practice.busy = true; practice.token = null; practice.view = null; practice.board = []; practice.hole = null;
    clearBeats();
    $('ring').dataset.game = settings.variant;
    ring.clear();
    showPracticeUi(true);
    $('pr-actions').replaceChildren();
    $('pr-result').replaceChildren();
    $('pr-end').hidden = true;
    $('pr-read').replaceChildren();
    $('hand-note').textContent = '';
    $('hand-caption').hidden = true;
    const game = ((catalog.variants || []).find(v => v.key === settings.variant) || {}).name || settings.variant;
    const rec = state.result.record, same = settings.variant === rec.variant;
    const known = rec.players.some(p => p.cards.length) || rec.board.length > 0;
    const cards = settings.cards === 'shuffle' && same && known ? ' · the real cards, shuffled'
      : `. Cards: ${settings.cards === 'same' && same ? 'same as the real hand' : 'fresh deal'}`;
    $('pr-mode').textContent = `You are ${settings.hero}. Game: ${game}${cards}. Opponents: ${$('pr-opp').selectedOptions[0] ? $('pr-opp').selectedOptions[0].textContent : settings.opponents} (hand-tuned rule bots).`;
    practiceStatus('Dealing…');
    return request(gen, () => api('practice/start', settings), true);
  }

  async function request(gen, call, first) {
    practice.busy = true;
    $('pr-actions').querySelectorAll('button, input').forEach(b => { b.disabled = true; });
    let view;
    try {
      view = await call();
    } catch (e) {
      if (gen !== practice.gen) return;
      practice.busy = false;
      practiceStatus(e.message, true);
      if (practice.view) buildActions(practice.view); else $('pr-end').hidden = false;
      return;
    }
    if (gen !== practice.gen) return;
    practice.token = view.token;
    if (first) requestAnimationFrame(() => reveal(document.querySelector('#hand-viewer .felt.ring')));     // bring the table to the top of the window; the buttons sit right under it
    await present(view, gen, first);
  }

  async function present(view, gen, first) {
    practice.busy = true;
    clearBeats();
    practiceStatus(view.terminal ? 'Finishing the hand…' : 'The table is acting…');
    for (let i = 0; i < view.frames.length; i++) {
      const frame = view.frames[i];
      // practising: the same table as the Play tab, you at the bottom, sized from the canvas
      ring.play = { hero: Math.max(0, frame.players.findIndex(p => p.name === view.hero)), size: frame.players.length, out: [] };
      ring.show(frame, Boolean(first) && i === 0);
      $('hand-note').textContent = frame.note;
      practice.board = frame.board;
      practice.street = frame.street; practice.pot = frame.pot;
      const heroNow = frame.players.find(p => p.name === view.hero);
      if (heroNow && Array.isArray(heroNow.cards) && heroNow.cards.every(Boolean)) practice.hole = heroNow.cards.slice();   // the hero's cards as they stand (a draw changes them)
      if (i === 0 && first) practice.position = (frame.players.find(p => p.name === view.hero) || {}).position || '';
      if (i < view.frames.length - 1) await pause(700);
      if (gen !== practice.gen) return;
    }
    practice.view = view;
    practice.busy = false;
    readHand(view);
    readBeats(view);
    if (view.terminal) finishPractice(view); else buildActions(view);
  }

  // "What beats you" on the hero's own turn: the hero's cards and the board only, as one line that opens (beats.js).
  function clearBeats() {
    $('pr-beats').hidden = true;
    $('pr-beats').replaceChildren();
  }
  function readBeats(view) {
    clearBeats();
    if (view.terminal || !window.Beats || !practice.hole) return;
    const block = Beats.block({ game: view.variant, hole: practice.hole, board: practice.board || [], who: 'you', compact: true, prefix: 'pr-beats-block' });
    if (!block) return;
    $('pr-beats').hidden = false;
    $('pr-beats').append(block);
  }

  function readHand(view) {
    const pots = potLabels(view.variant);
    const line = !practice.board.length && pots.length === 1 && !view.made[0] ? [] :
      [`Your hand: ${pots.map((pot, i) => (pots.length > 1 ? pot.split(' (')[0] + ': ' : '') + handText(view.made[i], pot)).join(' · ')}`];
    if (view.draw_hand) line.push(`In this game’s terms: ${view.draw_hand}`);       // draw games: the hand named (drawmath.py)
    $('pr-read').replaceChildren(...line.map(text => el('span', text)));
  }

  function buildActions(view) {
    const legal = view.legal;
    const go = action => () => {
      if (practice.busy) return;
      const gen = practice.gen;
      request(gen, () => api('practice/action', { token: practice.token, action }));
    };
    if (legal.kind === 'draw') {               // a draw round: pick the cards to throw away, or stand pat
      const hole = practice.hole || [], chosen = [];
      const one = Boolean(legal.discard_one);   // Pineapple: exactly one card, nothing comes back, no standing pat
      const round = legal.of > 1 ? `Draw ${legal.round} of ${legal.of}. ` : 'Draw. ';
      practiceStatus(one ? `Discard one card (click it or press 1 to ${hole.length}), then confirm. Nothing is dealt back.`
        : `${round}Choose the cards to throw away (click them or press 1 to ${hole.length}), then confirm. You get the same number back${legal.max < hole.length ? `; at most ${legal.max}` : ''}.`);
      const confirm = playButton(one ? 'Discard' : 'Stand pat', one ? 'Pick the card to throw away' : 'Keep all your cards', 'D', 'primary big',
        () => { if (!one || chosen.length === 1) go({ kind: 'draw', discard: [...chosen] })(); });
      confirm.disabled = one;
      const toggles = hole.map((face, index) => {
        const b = el('button', pretty([face]), 'pill card-toggle');
        b.type = 'button';
        b.dataset.key = String(index + 1);
        b.setAttribute('aria-label', `Card ${index + 1}, ${pretty([face])}`);
        b.setAttribute('aria-pressed', 'false');
        b.onclick = () => {
          if (practice.busy) return;
          const at = chosen.indexOf(face);
          if (at >= 0) chosen.splice(at, 1); else if (one) chosen.splice(0, chosen.length, face); else if (chosen.length < legal.max) chosen.push(face);
          toggles.forEach((t, i) => t.setAttribute('aria-pressed', String(chosen.includes(hole[i]))));
          if (one) {
            confirm.disabled = chosen.length !== 1;
            confirm.firstChild.textContent = chosen.length ? `Discard ${pretty(chosen)}` : 'Discard';
            confirm.children[1].textContent = chosen.length ? 'Throw this card away' : 'Pick the card to throw away';
            return;
          }
          confirm.firstChild.textContent = chosen.length ? `Discard ${chosen.length} and draw` : 'Stand pat';
          confirm.children[1].textContent = chosen.length ? pretty(chosen) : 'Keep all your cards';
        };
        return b;
      });
      const row = el('div', undefined, 'sizing');
      row.append(el('span', 'Discard:'), ...toggles);
      $('pr-actions').replaceChildren(confirm, row);
      return;
    }
    practiceStatus(`Your turn${practice.position ? ' as ' + practice.position : ''}. ${practice.street}. ${legal.call > 0 ? money(legal.call) + ' to call.' : 'No bet to you.'} Pot ${money(practice.pot)}.`);
    const buttons = [];
    if (legal.fold) buttons.push(playButton('Fold', 'Give up the pot', 'F', 'secondary big', go({ kind: 'fold' })));
    buttons.push(legal.call > 0
      ? playButton(legal.bring_in ? `Bring in ${money(legal.call)}` : `Call ${money(legal.call)}`, legal.bring_in ? 'The forced opening bet' : 'Match the bet', 'C', 'primary big', go({ kind: 'call' }))
      : playButton('Check', 'Pass without betting', 'C', 'primary big', go({ kind: 'call' })));
    const raise = legal.raise;
    const verb = amount => `${raise.verb} ${raise.verb === 'Raise' ? 'to ' : ''}${money(amount)}`;
    if (!raise) { $('pr-actions').replaceChildren(...buttons); return; }
    if (raise.min === raise.max) {
      buttons.push(playButton(verb(raise.min), raise.presets[0].label === 'All in' ? 'All in' : 'The only size allowed', 'B', 'primary big',
        go({ kind: 'raise', to: raise.min })));
      $('pr-actions').replaceChildren(...buttons);
      return;
    }
    const start = (raise.presets.find(p => p.label === '¾ pot') || raise.presets[0]).to;
    const main = playButton('', 'Use the sizes below', 'B', 'primary big', () => go({ kind: 'raise', to: Number(number.value) })());
    const slider = el('input'), number = el('input');
    slider.type = 'range'; number.type = 'number';
    for (const input of [slider, number]) { input.min = raise.min; input.max = raise.max; input.step = 1; input.value = start; }
    slider.setAttribute('aria-label', `${raise.verb} size`);
    number.setAttribute('aria-label', `${raise.verb} to amount`);
    const setSize = value => {
      const amount = Math.max(raise.min, Math.min(raise.max, Math.round(Number(value) || raise.min)));
      slider.value = amount; number.value = amount;
      main.firstChild.textContent = verb(amount);
    };
    slider.oninput = () => setSize(slider.value);
    number.onchange = () => setSize(number.value);
    const sizing = el('div', undefined, 'sizing');
    sizing.append(...raise.presets.map(preset => {
      const b = el('button', `${preset.label} · ${money(preset.to)}`, 'pill');
      b.type = 'button';
      b.onclick = () => setSize(preset.to);
      return b;
    }), ...(window.sizeSteppers ? (([m, pl]) => [m, slider, pl])(window.sizeSteppers(raise, number, setSize)) : [slider]), number);
    setSize(start);
    buttons.push(main);
    $('pr-actions').replaceChildren(...buttons, sizing);
  }

  function finishPractice(view) {
    const r = view.summary;
    const net = r.payoffs[view.hero] || 0;
    practiceStatus(net > 0 ? `Hand over. You win ${money(net)}.` : net < 0 ? `Hand over. You lose ${money(-net)}.` : 'Hand over. You break even.');
    const lines = [];
    for (const [name, value] of Object.entries(r.payoffs)) {
      if (value !== 0) lines.push(el('p', `${name}: ${value > 0 ? '+' : '−'}${money(Math.abs(value))}`, value > 0 ? 'up' : 'down'));
    }
    for (const hand of r.hands) {
      lines.push(el('p', `${hand.name} shows ${hand.hands.map((made, i) => (r.pots.length > 1 ? r.pots[i].split(' (')[0] + ': ' : '') + (made ? `${handName(made)} (${pretty(made.cards)})` : 'no qualifying hand')).join(' · ')}`, 'fine'));
    }
    if (!r.showdown) lines.push(el('p', 'Everyone else folded, so no hands were shown.', 'fine'));
    $('pr-result').replaceChildren(el('h3', 'Result'), ...lines);
    $('pr-actions').replaceChildren();
    $('pr-end').hidden = false;
    $('pr-again').focus({ preventScroll: true });
  }

  $('pr-start').onclick = () => { practice.settings = null; startPractice(); };
  $('pr-shuffle').onclick = () => { $('pr-cards').value = 'shuffle'; practice.settings = null; startPractice(Math.floor(Math.random() * 1e9)); };
  $('pr-again').onclick = () => startPractice(practice.settings.seed + 1);
  $('pr-back').onclick = () => {
    leavePractice();
    practice.settings = null;
    ring.clear();
    go(0, true);
    $('pr-start').focus({ preventScroll: true });
  };
  document.addEventListener('keydown', e => {
    if (section.hidden || !practice.on || practice.busy || e.ctrlKey || e.metaKey || e.altKey) return;
    if (/^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName)) return;
    if (/^(BUTTON|SUMMARY|A)$/.test(e.target.tagName) && (e.key === 'Enter' || e.key === ' ')) return;
    const button = [...$('pr-actions').querySelectorAll('button')].find(b => !b.disabled && b.dataset.key === e.key.toLowerCase());
    if (button) { e.preventDefault(); button.click(); }
  });

  window.addEventListener('hashchange', () => { if (location.hash === '#hands') ring.resize(); });
  // Site sweep: one page from the rail at a time, and Escape closes it. Opening a page from the rail first closes whichever page is open (the pages
  // used to stack, e.g. Import many files under Review today), and Escape presses the open page's own Close button, as long as the key was not
  // meant for something else (a field, an open rules card, a dialog).
  const PAGE_CLOSERS = ['jv-close', 'rv-close', 'bi-close', 'lr-close', 'wr-close', 'tr-close', 'pres-back', 'imp-close', 'lk-back', 'pv-close'];
  const openPageCloser = () => PAGE_CLOSERS.map(id => $(id)).find(b => b && b.offsetParent !== null);
  for (const id of ['jv-open', 'rv-today', 'bi-open', 'lr-open', 'wr-open', 'tr-open', 'imp-open', 'leaks-open', 'src-players']) {
    const opener = $(id);
    if (opener) opener.addEventListener('click', () => { for (const c of PAGE_CLOSERS) { const b = $(c); if (b && b !== opener && b.offsetParent !== null) b.click(); } }, true);
  }
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape' || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || section.hidden) return;
    if (e.target.closest && e.target.closest('input, textarea, select, dialog, [role=dialog], [role=alertdialog]')) return;
    if (document.querySelector('details.rules-box[open]')) return;
    const close = openPageCloser();
    if (close) { e.preventDefault(); close.click(); }
  });
  // Quick rules strip: one box per game in the catalog, filled once, with one open at a time.
  let stripFilled = false;
  function fillRulesStrip() {
    if (stripFilled || !(catalog.hand_variants || []).length) return;
    const strip = $('rules-strip');
    const boxes = catalog.hand_variants.map(v => rulesBox(v.key)).filter(Boolean);
    strip.replaceChildren(...boxes);
    for (const box of boxes) {
      box.addEventListener('toggle', () => {
        if (!box.open) return;
        boxes.forEach(other => { if (other !== box) other.open = false; });
      });
    }
    stripFilled = true;
  }

  // The first time the Hands tab is shown in a visit, reopen the hand used last (if it still exists and nothing is open).
  let ready = false, restored = false;
  function restoreLast() {
    if (!ready || restored || location.hash !== '#hands') return;
    restored = true;
    const id = window.prefs.get('hands.last', '');
    if (!id || state.result || state.id || $('hand-editor').open || (window.Leaks && Leaks.isOpen()) || !catalog.hands.some(h => h.id === id)) return;
    openHand(id, false, true);
  }
  window.addEventListener('hashchange', restoreLast);

  window.initHands = () => {
    fillRulesStrip();
    renderList();
    if (!state.result && !$('ed-players').children.length) fillEditor(blank());
    syncEmpty();
    ready = true;
    restoreLast();
  };

  // Used by the leak finder (leaks.js): open a saved hand at a frame, step aside for it, and come back.
  window.HandsUI = {
    // A played hand (from the Played list, the Play tab's Review, or the leak finder). `frame` is a step number;
    // 'decision' opens at the person's first decision.
    openPlayed(session, id, frame, showFolded) {
      restored = true;                 // do not let the automatic reopen of the last library hand race this
      return guarded(async () => {
        await keepJournal(session, id);
        const out = await api('played/open', { session, id, show_folded: Boolean(showFolded) });
        if (window.Leaks) Leaks.close();
        if (window.PlayedHands) PlayedHands.closeResults();
        state.id = null; state.saved = true; state.photoFile = null; state.savedId = null;
        state.source = { session, id, show_folded: Boolean(showFolded) };
        $('hand-editor').open = false;
        setPhoto(null);
        showResult(out);
        renderList();
        const first = (out.review || []).find(r => r.player === out.played.hero);
        const at = frame === 'decision' ? (first ? first.frame : 0) : frame;
        if (Number.isInteger(at)) { stop(); go(at, true); }
        reveal(document.querySelector('#hand-viewer .viewer-head'));
        syncEmpty();
        refreshPracticeStart();
      }, '');
    },
    listenToSeats: fn => ring.listen(fn),                   // the table's seat rectangles, for the player card (players.js)
    practising: () => Boolean(practice.on),
    current: () => (state.source ? { ...state.source } : null),
    // What the solver needs to find this hand again: a played hand, or a saved library hand. A what-if has none.
    ref: () => (state.source ? { source: 'played', session: state.source.session, id: state.source.id, show_folded: Boolean(state.source.show_folded) }
      : state.id && state.saved ? { source: 'library', id: state.id } : null),
    result: () => state.result,
    step: () => state.step,
    goto(index) { stop(); go(index); },                     // used by the Journal block: an entry moves the replay to its step
    // A sample hand from the Games and rules page: an unsaved replay with a caption on every step.
    openSample(out) {
      restored = true;
      return guarded(async () => {
        await keepJournal();
        if (window.Leaks) Leaks.close();
        if (window.PlayedHands) PlayedHands.closeResults();
        state.id = null; state.saved = false; state.savedId = null; state.photoFile = null; state.source = null;
        $('hand-editor').open = false;
        setPhoto(null);
        showResult(out);
        $('hand-sub').textContent = $('hand-sub').textContent.replace('what-if, not saved', 'sample hand, not saved');
        renderList();
        reveal(document.querySelector('#hand-viewer .viewer-head'));
        syncEmpty();
        refreshPracticeStart();
      }, '');
    },
    // A hand from the site feed: a read-only replay (nothing of it is saved unless the reader studies it).
    openFeed(out) {
      restored = true;
      return guarded(async () => {
        await keepJournal();
        if (window.Leaks) Leaks.close();
        if (window.PlayedHands) PlayedHands.closeResults();
        state.id = null; state.saved = false; state.savedId = null; state.photoFile = null; state.source = null;
        $('hand-editor').open = false;
        setPhoto(null);
        showResult(out);
        $('hand-sub').textContent = $('hand-sub').textContent.replace('what-if, not saved', 'from the site feed, read-only');
        renderList();
        reveal(document.querySelector('#hand-viewer .viewer-head'));
        syncEmpty();
        refreshPracticeStart();
      }, '');
    },
    async openAt(id, frame) {
      state.savedId = null;
      await openHand(id);
      if (state.id === id && state.result && Number.isInteger(frame)) { stop(); go(frame, true); }
    },
    park() { stop(); leavePractice(); $('hand-viewer').hidden = true; $('hand-editor').open = false; },
    resume() {
      if (!state.result) return false;
      $('hand-viewer').hidden = false;
      syncEmpty();
      ring.resize();
      go(state.step, true);
      return true;
    },
    hasHand: () => Boolean(state.result),
    syncEmpty,
  };

  // Read by the problem report (report.js).
  window.phlHandsDebug = () => {
    const { token, ...view } = practice.view || {};
    return { id: state.id, saved: state.saved, record: state.result ? state.result.record : null, step: state.step,
      frame: state.result ? state.result.frames[state.step] || null : null,
      practice: { active: practice.on, settings: practice.settings, view: practice.view ? view : null } };
  };
  window.phlHandsToken = () => (practice.on && practice.token) || null;

  // The bots of a practice hand can be set like those of a full table: select a seat on the table (seatui.js).
  if (window.SeatUI) {
    SeatUI.attach({
      canvas: $('ring'), name: 'Seats at the practice table',
      token: () => (practice.on && practice.token) || null,
      count: () => (practice.view ? practice.view.frames[practice.view.frames.length - 1].players.length : 0),
      seatsOf: layout => layout.seats.map(s => ({ seat: s.seat, hero: practice.view ? s.name === practice.view.hero : false, rect: s.plate,
        text: `Seat ${s.seat + 1}, ${s.label.replace(' · ', ', ')}, ${Math.round(s.stack)} chips` })),
      subscribe: fn => { ring.onLayout = fn; },
      select: seat => { ring.selected = seat; ring.draw(); },
      tuned: (seat, out) => {
        for (const [s, v] of Object.entries(out.seats || {})) ring.labels[Number(s)] = v.label;
        ring.draw();
      },
      moved: () => {},
    });
  }
})();
