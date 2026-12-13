'use strict';
/* Sending a hand to another account (docs/RANGE_QUIZ_SPEC.md, part 2). Server mode only: on this computer's own copy (local mode) nothing here is drawn.
   - "Send to…" in the bar above the replay of a hand you played (hands.js calls SendHandUI.bar with the hand): the account's email, an optional message of up to
     300 characters, and the choice the feed has about hiding names.
   - "Sent to me" in the Hands tab's left column: the inbox, the hands you sent (seen, any reply, take back) and the senders you blocked; a count badge on the Hands tab.
   - A hand opened from the inbox is a read-only replay, with the sender's message and: save it to your library, reply once, delete it, block the sender.
   Every piece of user text is set with textContent. */
(function () {
  const server = document.documentElement.dataset.mode === 'server';
  if (!server) return;
  const $ = id => document.getElementById(id);
  const mk = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined && text !== '') e.textContent = text; if (cls) e.className = cls; return e; };
  const button = (text, onclick, cls) => { const b = mk('button', text, cls || 'secondary small'); b.type = 'button'; b.onclick = onclick; return b; };
  const when = iso => (iso ? iso.replace('T', ' ').replace('Z', '').slice(0, 16) + ' UTC' : '');
  const MAX = 300;
  const S = { tab: 'inbox', unread: 0, open: null, timer: null };

  // ---------------------------------------------------------------- the badge on the Hands tab
  function badge(n) {
    S.unread = n;
    const el = $('sent-badge'), link = document.querySelector('nav a[data-tab="hands"]');
    if (el) { el.hidden = !n; el.textContent = n ? String(n) : ''; el.title = `${n} hand${n === 1 ? '' : 's'} sent to you, not opened yet`; }
    if (link) { if (n) link.setAttribute('aria-label', `Hands, ${n} sent to you not opened yet`); else link.removeAttribute('aria-label'); }
    const open = $('sent-open');
    if (open) open.textContent = n ? `Sent to me (${n} new)` : 'Sent to me';
  }
  async function count() {
    try { badge((await api('sendhand/count', {})).unread); } catch (e) { /* signed out or offline: the badge stays as it was */ }
  }

  // ---------------------------------------------------------------- the panel in the Hands tab's column
  function panelOpen(on) {
    const panel = $('sent-panel'), toggle = $('sent-open');
    if (!panel || !toggle) return;
    panel.hidden = !on;
    toggle.setAttribute('aria-expanded', String(on));
    if (on) draw();
  }

  function tabs() {
    const row = mk('div', undefined, 'pills sent-tabs');
    row.setAttribute('role', 'group'); row.setAttribute('aria-label', 'Hands sent between accounts');
    for (const [key, label] of [['inbox', 'Sent to me'], ['sent', 'I sent'], ['blocks', 'Blocked']]) {
      const b = mk('button', label, 'pill'); b.type = 'button'; b.setAttribute('aria-pressed', String(S.tab === key));
      b.onclick = () => { S.tab = key; draw(); };
      row.append(b);
    }
    return row;
  }

  async function draw() {
    const panel = $('sent-panel');
    if (!panel || panel.hidden) return;
    const body = mk('div', undefined, 'sent-body');
    const status = mk('p', undefined, 'fine sent-status'); status.id = 'sent-status'; status.setAttribute('role', 'status');
    panel.replaceChildren(mk('p', 'Hands other accounts sent you, and hands you sent. Each is a copy of one hand: no journal entry, quiz answer or tracker figure ever goes with it.', 'fine'), tabs(), body, status);
    try {
      if (S.tab === 'inbox') drawInbox(body, status, await api('sendhand/inbox', {}));
      else if (S.tab === 'sent') drawSent(body, status, await api('sendhand/sent', {}));
      else drawBlocks(body, status, await api('sendhand/blocks', {}));
    } catch (e) { status.textContent = e.message; status.classList.add('error'); }
  }

  function drawInbox(body, status, out) {
    badge(out.unread);
    if (!out.items.length) { body.append(mk('p', 'Nothing has been sent to you.', 'fine')); return; }
    const list = mk('ul', undefined, 'feed-list');
    for (const h of out.items) {
      const li = mk('li', undefined, 'feed-item' + (h.seen ? '' : ' is-new'));
      const head = mk('div', undefined, 'feed-head');
      head.append(mk('strong', h.from), mk('span', ` · ${h.game_name} · blinds ${h.stakes} · ${when(h.at)}`, 'fine'));
      if (!h.seen) head.append(mk('span', ' New', 'feed-new'));
      li.append(head);
      if (h.message) li.append(mk('p', h.message, 'sent-message'));
      const chips = [h.saved ? 'saved to your library' : '', h.replied ? 'you replied' : ''].filter(Boolean).join(' · ');
      if (chips) li.append(mk('p', chips, 'fine'));
      const actions = mk('div', undefined, 'feed-actions');
      actions.append(button('Open the replay', () => openSent(h.id)));
      li.append(actions);
      list.append(li);
    }
    body.append(list, mk('p', `Up to ${out.cap} unopened hands wait for you; opening or deleting one makes room.`, 'fine'));
  }

  function drawSent(body, status, out) {
    body.append(mk('p', `${out.left_today} of ${out.daily_limit} sends left today.`, 'fine'));
    if (!out.items.length) { body.append(mk('p', 'You have not sent a hand. Open one of your played hands and choose Send to…', 'fine')); return; }
    const list = mk('ul', undefined, 'feed-list');
    for (const h of out.items) {
      const li = mk('li', undefined, 'feed-item');
      const head = mk('div', undefined, 'feed-head');
      head.append(mk('strong', `To ${h.to}`), mk('span', ` · ${h.game_name} · blinds ${h.stakes} · ${when(h.at)}`, 'fine'));
      li.append(head);
      if (h.message) li.append(mk('p', h.message, 'sent-message'));
      li.append(mk('p', h.removed ? 'Removed by the person it was sent to.' : h.seen ? `Seen ${when(h.seen_at)}.` : 'Not seen yet.', 'fine'));
      if (h.reply) { li.append(mk('p', 'Their reply:', 'fine')); li.append(mk('p', h.reply, 'sent-message')); }
      if (h.can_retract) {
        const actions = mk('div', undefined, 'feed-actions');
        actions.append(button('Take it back', async () => {
          try { await api('sendhand/retract', { id: h.id }); draw(); } catch (e) { status.textContent = e.message; status.classList.add('error'); }
        }));
        li.append(actions);
      }
      list.append(li);
    }
    body.append(list, mk('p', 'Take it back removes the copy from their inbox, unless they have already saved it to their own library.', 'fine'));
  }

  function drawBlocks(body, status, out) {
    if (!out.blocks.length) { body.append(mk('p', 'You have not blocked anyone. To stop receiving hands from someone, open one of their hands and choose Block this sender.', 'fine')); return; }
    const list = mk('ul', undefined, 'feed-list');
    for (const b of out.blocks) {
      const li = mk('li', undefined, 'feed-item');
      li.append(mk('strong', b.name), mk('span', ` · blocked ${when(b.at)}`, 'fine'));
      const actions = mk('div', undefined, 'feed-actions');
      actions.append(button('Unblock', async () => {
        try { await api('sendhand/unblock', { id: b.id }); draw(); } catch (e) { status.textContent = e.message; status.classList.add('error'); }
      }));
      li.append(actions);
      list.append(li);
    }
    body.append(list);
  }

  async function openSent(id) {
    try {
      const out = await api('sendhand/open', { id });
      location.hash = '#hands';
      S.open = out.sent;
      if (window.HandsUI) {
        await HandsUI.openFeed(out);                              // the viewer for a hand that is not saved; its subtitle names where this one came from
        const sub = $('hand-sub');
        if (sub) sub.textContent = sub.textContent.replace('from the site feed, read-only', `sent to you by ${out.sent.from}, read-only`);
      }
      count();
      if (!$('sent-panel').hidden) draw();
    } catch (e) {
      const status = $('sent-status');
      if (status) { status.textContent = e.message; status.classList.add('error'); }
    }
  }

  // ---------------------------------------------------------------- the bar above a replay
  function bar(out, source) {
    const el = $('send-bar');
    if (!el) return;
    el.replaceChildren();
    el.hidden = true;
    if (out && out.sent) { received(el, out.sent); el.hidden = false; return; }
    if (out && source && source.source === 'played') { sender(el, source); el.hidden = false; }
  }

  function sender(el, source) {
    const info = mk('p', 'Send a copy of this hand to someone else with an account on this site. Only the hand goes: no journal entry, quiz answer or tracker figure.', 'fine');
    const actions = mk('div', undefined, 'pb-save');
    const form = mk('div', undefined, 'sb-form'); form.hidden = true;
    const status = mk('p', undefined, 'fine'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    const open = button('Send to…', () => { form.hidden = !form.hidden; open.setAttribute('aria-expanded', String(!form.hidden)); if (!form.hidden) email.focus(); });
    open.id = 'send-open'; open.setAttribute('aria-expanded', 'false'); open.setAttribute('aria-controls', 'send-form');
    form.id = 'send-form';
    const email = mk('input'); email.type = 'email'; email.id = 'send-email'; email.autocomplete = 'off'; email.maxLength = 254; email.spellcheck = false;
    email.setAttribute('aria-describedby', 'send-email-help');
    const emailHelp = mk('p', 'The site feed shows handles, not account names, so a hand is sent to the exact email address of the other person\'s account. '
      + 'If it cannot be delivered the answer is the same whether the address has no account, the account blocks you or its inbox is full.', 'fine');
    emailHelp.id = 'send-email-help';
    const message = mk('textarea'); message.id = 'send-message'; message.maxLength = MAX; message.rows = 3;
    const counter = mk('span', `0 / ${MAX}`, 'fine'); counter.id = 'send-count';
    message.oninput = () => { counter.textContent = `${message.value.length} / ${MAX}`; };
    const hide = mk('input'); hide.type = 'checkbox'; hide.id = 'send-hide'; hide.checked = true;
    const hideLabel = mk('label', undefined, 'feed-check'); hideLabel.append(hide, document.createTextNode(' Hide player names: you appear as Anonymous and the other players as built-in bots, as on the site feed'));
    const send = button('Send', async () => {
      send.disabled = true; status.textContent = 'Sending…'; status.classList.remove('error');
      try {
        const out = await api('sendhand/send', { session: source.session, hand: source.id, email: email.value.trim(), message: message.value, hide_names: hide.checked });
        status.textContent = `Sent to ${out.to}. ${out.left_today} send${out.left_today === 1 ? '' : 's'} left today. You can take it back from the Sent to me panel until they save it.`;
        message.value = ''; counter.textContent = `0 / ${MAX}`; email.value = ''; form.hidden = true; open.setAttribute('aria-expanded', 'false');
        if (!$('sent-panel').hidden) draw();
      } catch (e) { status.textContent = e.message; status.classList.add('error'); }
      send.disabled = false;
    }, 'primary small');
    const cancel = button('Cancel', () => { form.hidden = true; open.setAttribute('aria-expanded', 'false'); open.focus(); });
    const buttons = mk('div', undefined, 'feed-actions'); buttons.append(send, cancel);
    const emailRow = mk('label'); emailRow.append(document.createTextNode('Account email '), email);
    const messageRow = mk('label'); messageRow.append(document.createTextNode(`Message (optional, up to ${MAX} characters, plain text) `), message, counter);
    form.append(emailRow, emailHelp, messageRow, hideLabel, buttons);
    actions.append(open);
    el.append(info, actions, form, status);
  }

  function received(el, sent) {
    const info = mk('p', `Sent to you by ${sent.from} on ${when(sent.at)}: a read-only copy of one hand.`, 'fine');
    el.append(info);
    if (sent.message) { el.append(mk('p', 'Their message:', 'fine'), mk('p', sent.message, 'sent-message')); }
    const status = mk('p', undefined, 'fine'); status.setAttribute('role', 'status'); status.setAttribute('aria-live', 'polite');
    const fail = e => { status.textContent = e.message; status.classList.add('error'); };
    const actions = mk('div', undefined, 'feed-actions');
    const save = button(sent.saved ? 'Saved to your library' : 'Save to my library', async () => {
      try { const r = await api('sendhand/save', { id: sent.id }); sent.saved = true; save.textContent = 'Saved to your library'; save.disabled = true; status.textContent = `Saved as "${r.title}".`; status.classList.remove('error'); }
      catch (e) { fail(e); }
    }, 'primary small');
    save.disabled = sent.saved;
    actions.append(save);
    const replyBox = mk('div', undefined, 'sb-form'); replyBox.hidden = true;
    if (sent.replied) {
      el.append(mk('p', 'Your reply:', 'fine'), mk('p', sent.reply, 'sent-message'));
    } else {
      const text = mk('textarea'); text.id = 'send-reply'; text.maxLength = MAX; text.rows = 3;
      const counter = mk('span', `0 / ${MAX}`, 'fine');
      text.oninput = () => { counter.textContent = `${text.value.length} / ${MAX}`; };
      const go = button('Send reply', async () => {
        try { const r = await api('sendhand/reply', { id: sent.id, text: text.value }); sent.replied = true; sent.reply = r.reply; replyBox.hidden = true; reply.hidden = true;
          status.textContent = 'Your reply was sent. A hand takes one reply.'; status.classList.remove('error'); }
        catch (e) { fail(e); }
      }, 'primary small');
      const l = mk('label'); l.append(document.createTextNode(`Reply (one message, up to ${MAX} characters) `), text, counter);
      replyBox.append(l, go);
    }
    const reply = button('Reply', () => { replyBox.hidden = !replyBox.hidden; if (!replyBox.hidden) $('send-reply').focus(); });
    reply.id = 'send-reply-open';
    if (!sent.replied) actions.append(reply);
    actions.append(
      button('Delete', async () => {
        try { await api('sendhand/delete', { id: sent.id }); el.hidden = true; count(); if (!$('sent-panel').hidden) draw(); status.textContent = ''; }
        catch (e) { fail(e); }
      }),
      button('Block this sender', async () => {
        try { const r = await api('sendhand/block', { id: sent.id }); status.textContent = `You will not receive hands from ${r.blocked}. ${r.removed} unsaved ${r.removed === 1 ? 'hand was' : 'hands were'} removed. You can unblock them under Blocked.`;
          status.classList.remove('error'); count(); if (!$('sent-panel').hidden) draw(); }
        catch (e) { fail(e); }
      }));
    el.append(actions, replyBox, status);
  }

  // ---------------------------------------------------------------- wiring
  const link = $('sent-link'), toggle = $('sent-open');
  if (link) link.hidden = false;
  if (toggle) toggle.onclick = () => panelOpen($('sent-panel').hidden);
  window.addEventListener('hashchange', () => { if (location.hash.split('/')[0] === '#hands') count(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) count(); });
  S.timer = setInterval(() => { if (!document.hidden) count(); }, 120000);
  window.SendHandUI = { bar, refresh: count };
  count();
})();
