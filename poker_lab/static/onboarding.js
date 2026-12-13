'use strict';
/* Tester onboarding (docs/ONBOARDING_SPEC.md). Server mode: the welcome card that asks one question on an account's first visit and can be changed later from
   the account menu ("What I'm here for"). Nothing here is shown during a hand, and nothing blocks play: the card is an ordinary panel above the page and every
   control on it has an action. The answer tunes one thing, the tab the site opens first after "Save and show me around". All text from the server or the
   person is set with textContent. */
(function () {
  const $ = id => document.getElementById(id);
  const server = document.documentElement.dataset.mode === 'server';
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const call = (name, body) => window.api('feedback/' + name, body || {});

  // ---------------------------------------------------------------- the welcome card
  const W = { data: null, mode: 'first', busy: false };
  const card = () => $('welcome-card');

  function say(text, error) {
    const s = $('welcome-status');
    s.textContent = text || '';
    s.classList.toggle('error', Boolean(error));
  }

  function fillCard(data, mode) {
    W.data = data;
    W.mode = mode;
    const chosen = new Set(data.answer && !data.answer.skipped ? data.answer.choices : []);
    const box = $('welcome-options');
    box.replaceChildren(...data.options.map(o => {
      const label = mk('label');
      const input = mk('input');
      input.type = 'checkbox';
      input.id = 'welcome-opt-' + o.id;
      input.value = o.id;
      input.checked = chosen.has(o.id);
      label.append(input, mk('span', o.label));
      return label;
    }));
    const text = $('welcome-text');
    text.maxLength = data.max_text;
    text.value = data.answer && !data.answer.skipped ? data.answer.text : '';
    $('welcome-title').textContent = mode === 'first' ? 'Welcome' : "What I'm here for";
    $('welcome-intro').hidden = mode !== 'first';
    $('welcome-save').textContent = mode === 'first' ? 'Save and show me around' : 'Save';
    $('welcome-skip').textContent = mode === 'first' ? 'Skip' : 'Close';
    say('');
  }

  function showCard() {
    card().hidden = false;
    if (W.mode === 'edit') { card().scrollIntoView({ block: 'nearest' }); $('welcome-title').focus({ preventScroll: true }); }
  }

  function hideCard() {
    card().hidden = true;
  }

  async function save(event) {
    event.preventDefault();
    if (W.busy) return;
    const choices = [...$('welcome-options').querySelectorAll('input:checked')].map(i => i.value);
    W.busy = true;
    $('welcome-save').disabled = true;
    try {
      const out = await call('welcome-save', { choices, text: $('welcome-text').value });
      const first = W.mode === 'first';
      W.data = { ...W.data, ...out };
      hideCard();
      if (first && out.tab && out.tab !== 'research') location.hash = '#' + out.tab;
      else if (first) location.hash = '#research';
    } catch (e) {
      say(e.message, true);
    } finally {
      W.busy = false;
      $('welcome-save').disabled = false;
    }
  }

  async function skipOrClose() {
    if (W.mode === 'edit') { hideCard(); return; }
    if (W.busy) return;
    W.busy = true;
    try {
      await call('welcome-save', { skip: true });
      hideCard();
    } catch (e) {
      say(e.message, true);
    } finally {
      W.busy = false;
    }
  }

  // Opened from the account menu: the stored answer, editable. Skipped or never answered shows an empty card.
  async function openWelcome() {
    try {
      const data = await call('welcome-get');
      fillCard(data, 'edit');
      showCard();
    } catch (e) {
      const box = $('notice');
      if (box) { box.textContent = e.message; box.className = 'error'; }
    }
  }

  async function checkWelcome(visit) {
    const data = await call('welcome-get', visit ? { visit: true } : {});
    if (data.due && card().hidden) { fillCard(data, 'first'); showCard(); }
    return data;
  }

  // ---------------------------------------------------------------- Send a thought (beside "Report a problem")
  // The subjects match feedback.ABOUT on the server (a test keeps them equal). The tab the person is on is preselected.
  const ABOUT = [['research', 'Learn'], ['play', 'Play'], ['hands', 'Hands'], ['design', 'Design'], ['solver-tab', 'Solver'], ['library', 'Experiments'],
    ['rules', 'Rules'], ['hud', 'My HUD'], ['feed', 'Site feed'], ['account', 'Account and sign-in'], ['other', 'Something else']];
  const currentTab = () => location.hash.slice(1).split('/')[0] || 'research';

  function thoughts() {
    const open = $('thought-open'), dialog = $('thought-dialog'), text = $('thought-text'), about = $('thought-about');
    const send = $('thought-send'), status = $('thought-status'), count = $('thought-count');
    const phone = window.matchMedia('(max-width: 700px)');
    const label = () => { open.textContent = phone.matches ? 'Thought' : 'Send a thought'; open.setAttribute('aria-label', 'Send a thought'); };
    label();
    phone.addEventListener('change', label);
    open.hidden = false;
    about.replaceChildren(...[['', 'Nothing in particular'], ...ABOUT].map(([value, name]) => { const o = mk('option', name); o.value = value; return o; }));
    const say = (message, error) => { status.textContent = message || ''; status.classList.toggle('error', Boolean(error)); };
    const tally = () => { count.textContent = `${text.value.length} of ${text.maxLength}`; };
    text.addEventListener('input', tally);
    open.onclick = () => {
      say('');
      send.disabled = false;
      $('thought-cancel').textContent = 'Cancel';
      const tab = currentTab();
      about.value = ABOUT.some(a => a[0] === tab) ? tab : '';
      tally();
      dialog.showModal();
      text.focus();
    };
    const leave = () => { if (dialog.open) dialog.close(); };
    $('thought-cancel').onclick = leave;
    dialog.addEventListener('close', () => open.focus());
    dialog.addEventListener('click', e => { if (e.target === dialog) leave(); });
    send.onclick = async () => {
      send.disabled = true;
      say('Sending…');
      try {
        await call('thought', { text: text.value, about: about.value, tab: currentTab() });
        text.value = '';
        tally();
        say('Sent. Thank you.');
        $('thought-cancel').textContent = 'Close';
        send.disabled = true;
        return;
      } catch (e) {
        say(e.message, true);
      }
      send.disabled = false;
    };
  }

  // ---------------------------------------------------------------- the three one-question prompts
  // The server decides when one is due (25th hand, first solve, third session; never during a hand; once each) and marks it shown when it hands it over.
  // The card is an ordinary panel above the page: it never covers the table or stops anything. "Not now" is final for that question.
  const P = { open: null, more: true, timer: null, busy: false };
  const promptCard = () => $('prompt-card');

  function psay(message, error) {
    const s = $('prompt-status');
    s.textContent = message || '';
    s.classList.toggle('error', Boolean(error));
  }

  function showPrompt(prompt) {
    P.open = prompt;
    $('prompt-question').textContent = prompt.question;
    const t = $('prompt-text');
    t.value = '';
    t.maxLength = prompt.max_text;
    psay('');
    promptCard().hidden = false;
  }

  function closePrompt() {
    P.open = null;
    promptCard().hidden = true;
  }

  async function sendPrompt() {
    if (!P.open || P.busy) return;
    P.busy = true;
    $('prompt-send').disabled = true;
    try {
      await call('prompt-answer', { prompt: P.open.id, text: $('prompt-text').value, tab: currentTab() });
      closePrompt();
    } catch (e) {
      psay(e.message, true);
    } finally {
      P.busy = false;
      $('prompt-send').disabled = false;
    }
  }

  async function notNow() {
    if (!P.open || P.busy) return;
    P.busy = true;
    try {
      await call('prompt-dismiss', { prompt: P.open.id });
      closePrompt();
    } catch (e) {
      psay(e.message, true);
    } finally {
      P.busy = false;
    }
  }

  async function poll() {
    if (P.open || !P.more || document.hidden || !card().hidden) return;
    try {
      const out = await call('prompt-due');
      P.more = out.more;
      if (out.prompt && !P.open) showPrompt(out.prompt);
    } catch (e) { /* try again at the next look */ }
    if (!P.more) clearInterval(P.timer);
  }

  // ---------------------------------------------------------------- What's new (both modes)
  // Server mode keeps the newest date an account has opened in its own record; local mode keeps it in this browser. Opening the page clears the dot.
  const NEWS_KEY = 'phl-news-seen';
  const TAB_NAMES = { research: 'Learn', play: 'Play', hands: 'Hands', design: 'Design', 'solver-tab': 'Solver', library: 'Experiments', rules: 'Rules', hud: 'My HUD', feed: 'Site feed' };
  const N = { data: null, seen: '' };
  const readSeen = () => { try { return localStorage.getItem(NEWS_KEY) || ''; } catch (e) { return ''; } };
  const unseen = () => (N.data ? N.data.entries.filter(e => e.date > N.seen).length : 0);

  function dot() {
    const n = unseen();
    $('news-dot').hidden = n === 0;
    $('news-link').setAttribute('aria-label', n ? `What's new, ${n} you have not opened` : "What's new");
  }

  async function loadNews() {
    const out = await call('news');
    N.data = out;
    N.seen = server ? out.seen : readSeen();
    dot();
  }

  async function markSeen() {
    if (!N.data || !N.data.newest) return;
    N.seen = N.data.newest;
    if (server) { try { await call('news-seen'); } catch (e) { /* a read-only account cannot save it: the dot still clears for this visit */ } }
    else { try { localStorage.setItem(NEWS_KEY, N.data.newest); } catch (e) { /* storage unavailable */ } }
    dot();
  }

  async function showNews() {
    const msg = $('news-msg');
    try {
      if (!N.data) await loadNews();
    } catch (e) {
      msg.textContent = e.message;
      return;
    }
    const before = N.seen;
    msg.textContent = N.data.entries.length ? '' : 'Nothing has been added yet.';
    $('news-list').replaceChildren(...N.data.entries.map(entry => {
      const li = mk('li', undefined, 'news-item');
      const date = mk('p', entry.date, 'news-date');
      if (entry.date > before) date.append(mk('span', 'New', 'news-new'));
      li.append(date, mk('h2', entry.title), mk('p', entry.body));
      if (entry.tab && TAB_NAMES[entry.tab]) {
        const a = mk('a', `Open the ${TAB_NAMES[entry.tab]} tab`);
        a.href = '#' + entry.tab;
        li.append(a);
      }
      return li;
    }));
    markSeen();
  }

  const onNewsPage = () => location.hash.slice(1).split('/')[0] === 'news';
  window.addEventListener('hashchange', () => { if (onNewsPage()) showNews(); });
  loadNews().then(() => { if (onNewsPage()) showNews(); }).catch(() => { /* the dot simply stays off */ });

  if (server) {
    thoughts();
    $('prompt-send').onclick = sendPrompt;
    $('prompt-later').onclick = notNow;
    P.timer = setInterval(poll, 90000);
    document.addEventListener('visibilitychange', () => { if (!document.hidden) poll(); });
    setTimeout(poll, 4000);
  }

  if (server) {
    $('welcome-form').onsubmit = save;
    $('welcome-skip').onclick = skipOrClose;
    window.Onboarding = { openWelcome };
    checkWelcome(true).catch(() => { /* not signed in yet, or the server is busy: nothing to show */ });
  }
})();
