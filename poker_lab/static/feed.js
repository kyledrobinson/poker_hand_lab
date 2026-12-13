'use strict';
/* Worth studying (docs/HUD_SPEC.md, stage D). Three pieces:
   - the list of this computer's own recent hands above the threshold (My HUD page and a strip on the Learn tab), each opening the normal replay;
   - in server mode only: the account's feed setting, a "Share this hand" button in the hand viewer, and the Feed page of hands other people shared;
   - the bar above a replay opened from the feed ("Study this hand").
   Every line is the reasons the server gave, as text; this file lays them out. Page text is set with textContent only. */
(function () {
  const $ = id => document.getElementById(id);
  if (!$('feed')) return;
  const server = document.documentElement.dataset.mode === 'server';
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const button = (text, onclick, cls) => { const b = mk('button', text, cls || 'secondary small'); b.type = 'button'; b.onclick = onclick; return b; };
  const when = iso => (iso ? iso.replace('T', ' ').replace('Z', '').slice(0, 16) : '');
  const S = { worth: null, settings: null, marks: {}, feed: { game: '', reason: '', offset: 0, out: null }, busy: false };

  // ---------------------------------------------------------------- this computer's own list
  async function loadWorth() {
    try { S.worth = await api('hud/worth', {}); } catch (e) { return; }
    if (server) { try { S.marks = (await api('feed/mine', {})).hands; } catch (e) { S.marks = {}; } }
    strip();
    if (location.hash.split('/')[0] === '#hud') renderWorth();
  }

  function strip() {
    const el = $('worth-strip'), w = S.worth;
    if (!el || !w) return;
    if (!w.hands.length) { el.hidden = true; return; }
    el.textContent = `Worth studying: ${w.new ? w.new + ' new' : w.hands.length + ' from the last ' + w.days + ' days'}.`;
    const a = mk('a', 'Open the list'); a.href = '#hud';
    el.append(a);
    el.hidden = false;
  }

  function reasonsList(reasons) {
    const ul = mk('ul', undefined, 'feed-reasons');
    for (const r of reasons) ul.append(mk('li', r.text));
    return ul;
  }

  function openReplay(h) {
    if (window.PlayedUI) PlayedUI.review(h.session, h.id);
  }

  function renderWorth() {
    const box = $('hud-worth'), w = S.worth;
    if (!box || !w) return;
    const parts = [mk('p', `Finished hands from the last ${w.days} days that score ${w.threshold} points or more by one stated rule (version ${w.version}). ${w.rule} `
      + 'The reasons are facts in the stored hand; they do not say anyone played well or badly. The Decision maths reason appears for hands whose Decision maths has already been worked out (open a hand to work it out).', 'fine hud-note')];
    if (!w.hands.length) parts.push(mk('p', `No finished hand from the last ${w.days} days reaches the threshold yet (${w.scanned} looked at).`, 'fine'));
    const list = mk('ul', undefined, 'feed-list');
    for (const h of w.hands) {
      const li = mk('li', undefined, 'feed-item' + (h.new ? ' is-new' : ''));
      li.dataset.session = h.session; li.dataset.hand = h.id;
      const head = mk('div', undefined, 'feed-head');
      head.append(mk('strong', h.game_name), mk('span', ` · ${when(h.played_at)} · ${h.hero_cards ? h.hero_cards.replace(/(..)(?=.)/g, '$1 ') : ''}`, 'fine'));
      if (h.new) head.append(mk('span', ' New', 'feed-new'));
      const actions = mk('div', undefined, 'feed-actions');
      actions.append(button('Open the replay', () => openReplay(h)));
      if (server) actions.append(shareButton(h));
      li.append(head, reasonsList(h.reasons), actions);
      list.append(li);
    }
    parts.push(list, mk('p', 'Left out because the stored hand cannot show them: ' + w.left_out.join(' '), 'fine hud-note'));
    box.replaceChildren(...parts);
    if (w.new) api('hud/worth-seen', {}).then(() => { w.new = 0; strip(); }).catch(() => {});
  }

  function shareButton(h) {
    const on = S.marks[h.id];
    if (on) return button('Remove from the feed', async () => { try { await api('feed/remove', { id: on }); delete S.marks[h.id]; renderWorth(); } catch (e) { say(e.message, true); } });
    return button('Share this hand', async () => {
      try { const out = await api('feed/share', { session: h.session, hand: h.id }); S.marks[h.id] = out.id; renderWorth(); say('Shared on the site feed.'); }
      catch (e) { say(e.message, true); }
    });
  }

  function say(text, bad) { const m = $('hud-msg'); if (m) { m.textContent = text || ''; m.classList.toggle('error', Boolean(bad)); } }

  // ---------------------------------------------------------------- the account's feed setting (server mode)
  async function loadSettings() {
    const box = $('hud-feed');
    if (!server || !box) return;
    $('hud-feed-sec').hidden = false;
    let s;
    try { s = S.settings = await api('feed/settings', {}); } catch (e) { box.replaceChildren(mk('p', e.message, 'fine')); return; }
    const check = mk('input'); check.type = 'checkbox'; check.id = 'feed-share'; check.checked = s.share;
    const label = mk('label', undefined, 'feed-check'); label.append(check, document.createTextNode(' Share my interesting hands on the site feed'));
    const handle = mk('input'); handle.type = 'text'; handle.id = 'feed-handle'; handle.maxLength = 20; handle.autocomplete = 'off'; handle.value = s.handle || '';
    handle.setAttribute('aria-describedby', 'feed-handle-help');
    const hl = mk('label'); hl.append(document.createTextNode('Handle shown with a shared hand '), handle);
    const help = mk('p', '3 to 20 letters, digits, spaces, hyphens or underscores. Leave it empty to appear as Anonymous. Nobody can see which account a handle belongs to.', 'fine'); help.id = 'feed-handle-help';
    const status = mk('p', undefined, 'fine'); status.setAttribute('role', 'status'); status.id = 'feed-status';
    const save = button('Save', async () => {
      try {
        const out = await api('feed/save', { share: check.checked, handle: handle.value.trim() || null });
        status.textContent = out.share ? 'Saved. Finished hands above the threshold will be copied to the feed with this handle.' : 'Saved. Nothing new will be shared.';
        status.classList.remove('error');
        if (out.turned_off && out.shared) offerRemoval(out.shared);
        S.settings = { ...S.settings, ...out };
        loadWorth();
      } catch (e) { status.textContent = e.message; status.classList.add('error'); }
    }, 'primary small');
    const removal = mk('div', undefined, 'feed-removal'); removal.id = 'feed-removal';
    function offerRemoval(n) {
      removal.replaceChildren(mk('span', `You have ${n} hand${n === 1 ? '' : 's'} on the feed. `), button('Remove them all from the feed', async () => {
        try { const r = await api('feed/remove-all', {}); removal.replaceChildren(mk('span', `Removed ${r.removed} from the feed.`)); loadWorth(); } catch (e) { status.textContent = e.message; }
      }), button('Keep them', () => removal.replaceChildren()));
    }
    const privacy = mk('p', 'What is shared: a copy of the finished hand with your handle (or Anonymous) in place of your name, the opponents named as built-in bots, the time to the minute, and the reasons. '
      + 'No account, session or profile information goes with it, and nobody can open your other hands. Hands appear only after they are finished. You can remove any of them at any time; '
      + 'the site owner can also remove one.', 'fine');
    const limit = mk('p', `Up to ${s.daily_limit} hands a day can be shared (${s.left_today} left today). ${s.shared} on the feed now.`, 'fine');
    const link = mk('a', 'Open the site feed'); link.href = '#feed';
    const row = mk('div', undefined, 'feed-row');
    row.append(save, link);
    box.replaceChildren(label, hl, help, privacy, limit, row, status, removal);
    if (!s.enabled) status.textContent = 'The site owner has switched the feed off for now.';
  }

  // ---------------------------------------------------------------- the Feed page (server mode)
  async function loadFeed(more) {
    if (!server || S.busy) return;
    S.busy = true;
    const f = S.feed;
    if (!more) f.offset = 0;
    let out;
    try { out = await api('feed/list', { game: f.game || undefined, reason: f.reason || undefined, offset: f.offset }); }
    catch (e) { $('feed-msg').textContent = e.message; S.busy = false; renderFeed(null); return; }
    S.busy = false;
    $('feed-msg').textContent = '';
    f.out = more && f.out ? { ...out, hands: f.out.hands.concat(out.hands) } : out;
    renderFeed(f.out);
  }

  function renderFeed(out) {
    const box = $('feed-list'), f = S.feed;
    const game = $('feed-game'), reason = $('feed-reason');
    if (out) {
      game.replaceChildren(...[['', 'All games'], ...out.games.map(g => [g.game, `${g.game_name} (${g.n})`])].map(([v, t]) => { const o = mk('option', t); o.value = v; return o; }));
      game.value = f.game;
      reason.replaceChildren(...[['', 'Any reason'], ...Object.entries(out.reasons)].map(([v, t]) => { const o = mk('option', t); o.value = v; return o; }));
      reason.value = f.reason;
    }
    if (!out) { box.replaceChildren(); return; }
    const parts = [];
    if (!out.hands.length) parts.push(mk('p', f.game || f.reason ? 'No shared hand matches those filters.' : 'Nobody has shared a hand yet. Hands appear here after they are finished, and only when their player has chosen to share.', 'fine'));
    const list = mk('ul', undefined, 'feed-list');
    for (const h of out.hands) {
      const li = mk('li', undefined, 'feed-item');
      const head = mk('div', undefined, 'feed-head');
      head.append(mk('strong', h.line.split('. ')[0] + '.'), mk('span', ` ${h.game_name} · blinds ${h.stakes} · ${when(h.at)} UTC`, 'fine'));
      const actions = mk('div', undefined, 'feed-actions');
      actions.append(button('Open the replay', () => openFeedHand(h.id)));
      if (h.mine) actions.append(mk('span', 'Yours', 'feed-new'), button('Remove from the feed', async () => { try { await api('feed/remove', { id: h.id }); loadFeed(false); } catch (e) { $('feed-msg').textContent = e.message; } }));
      li.append(head, reasonsList(h.reasons), actions);
      list.append(li);
    }
    parts.push(list);
    if (out.hands.length < out.total) parts.push(button('Show more', () => { f.offset = out.hands.length; loadFeed(true); }));
    parts.push(mk('p', `${out.rule} Lines are built from those reasons only.`, 'fine hud-note'));
    box.replaceChildren(...parts);
  }

  async function openFeedHand(id) {
    try {
      const out = await api('feed/open', { id });
      location.hash = '#hands';
      if (window.HandsUI) HandsUI.openFeed(out);
    } catch (e) { $('feed-msg').textContent = e.message; }
  }

  // ---------------------------------------------------------------- the bar above a replay
  function bar(out, source) {
    const el = $('feed-bar');
    if (!el || !server) return;
    el.hidden = true;
    const info = $('fb-info'), actions = $('fb-actions'), status = $('fb-status');
    actions.replaceChildren(); status.textContent = '';
    if (out && out.feed) {
      info.textContent = `Shared on the site feed by ${out.feed.handle}: a read-only replay. The opponents are built-in bots.`;
      actions.append(button('Study this hand', async () => {
        try { const r = await api('feed/study', { id: out.id }); status.textContent = `Saved to your library as "${r.title}" (from the feed, played by ${out.feed.handle}).`; }
        catch (e) { status.textContent = e.message; }
      }, 'primary small'));
      el.hidden = false;
      return;
    }
    if (out && source && source.source === 'played') {
      info.textContent = 'Share this finished hand on the site feed? A copy goes out with your handle in place of your name; nothing else of yours does.';
      const id = source.id;
      const draw = () => {
        actions.replaceChildren();
        const on = S.marks[id];
        if (on) actions.append(button('Remove from the feed', async () => { try { await api('feed/remove', { id: on }); delete S.marks[id]; draw(); } catch (e) { status.textContent = e.message; } }));
        else actions.append(button('Share this hand', async () => {
          try { const r = await api('feed/share', { session: source.session, hand: id }); S.marks[id] = r.id; status.textContent = 'Shared on the site feed.'; draw(); }
          catch (e) { status.textContent = e.message; }
        }));
      };
      api('feed/mine', {}).then(r => { S.marks = r.hands; draw(); }).catch(() => draw());
      el.hidden = false;
    }
  }

  // ---------------------------------------------------------------- wiring
  function enter() {
    const tab = location.hash.split('/')[0];
    if (tab === '#hud') { loadWorth(); loadSettings(); }
    if (tab === '#research' || tab === '') loadWorth();
    if (tab === '#feed' && server) loadFeed(false);
    if (tab === '#feed' && !server) $('feed-msg').textContent = 'The site feed is for a shared site with several accounts. On this computer your own recent hands worth studying are on My HUD.';
  }
  $('feed-game').onchange = () => { S.feed.game = $('feed-game').value; loadFeed(false); };
  $('feed-reason').onchange = () => { S.feed.reason = $('feed-reason').value; loadFeed(false); };
  window.addEventListener('hashchange', enter);
  window.FeedUI = { bar, refresh: loadWorth };
  if (server && $('feed-link')) $('feed-link').hidden = false;
  loadWorth();
  enter();
})();
