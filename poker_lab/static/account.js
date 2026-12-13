'use strict';
/* The account page: name, plan and usage, your data, sessions, password, deleting the account. */
(async function () {
  const { $, api, say, el, fill, bytes, when, minutes } = SK;
  let state = await SK.session();
  if (!state.authenticated) { location.replace('/login'); return; }
  $('sk-head').replaceWith(SK.header(state.user.admin ? 'admin-link' : ''));
  const status = text => say($('sk-status'), text.message || text, !!text.message);
  function banners() {
    if (state.notice) { $('sk-notice').textContent = state.notice; $('sk-notice').hidden = false; }
    if (state.user.readonly) { $('sk-banner').textContent = 'Your access has ended, so this account is read-only: you can look at and download your data, but not run jobs or play new hands.'; $('sk-banner').hidden = false; }
  }
  function bar(label, used, limit, text) {
    const wrap = el('div', null, 'sk-meter');
    wrap.append(el('span', label), el('progress', null, null, { max: String(Math.max(1, limit)), value: String(Math.min(used, limit)) }), el('span', text, 'fine'));
    return wrap;
  }
  function draw() {
    const u = state.user, use = state.usage, lim = state.limits;
    const name = SK.input('text', 'name', { maxlength: '40', 'aria-label': 'Display name' });
    name.value = u.name;
    fill($('acc-you'), el('p', u.email), SK.field('Display name', name),
      SK.button('Save name', async () => {
        try { await api('account/name', { name: name.value }); state = await SK.session(); draw(); status('Name saved.'); } catch (e) { status(e); }
      }));
    const plan = el('div');
    plan.append(el('p', `Plan: ${state.plan.name}` + (u.expires_at ? ` · access until ${when(u.expires_at)}` : u.readonly ? ' · access ended' : ' · no expiry')),
      bar('Storage', use.storage_bytes, use.storage_limit_bytes, `${bytes(use.storage_bytes)} of ${bytes(use.storage_limit_bytes)}`),
      bar('CPU today', use.cpu_seconds_today, use.cpu_limit_seconds, `${minutes(use.cpu_seconds_today)} of ${minutes(use.cpu_limit_seconds)} (resets at midnight UTC)`),
      el('p', `Longest single job: ${lim.max_job_minutes} minutes · helper processes per solve: ${lim.max_workers} · solves waiting in line: ${lim.max_queued_solves} · largest solve: ${bytes(lim.max_solve_memory_mb * 1048576)}`, 'fine'),
      el('p', lim.vision_per_day > 0 ? `Photo readings: ${use.vision_today} of ${lim.vision_per_day} today, ${use.vision_month} of ${lim.vision_per_month} this month.` : 'Photo reading is not included in your plan.', 'fine'));
    fill($('acc-plan'), plan);
  }
  async function sessions() {
    const out = await api('account/sessions', {});
    const rows = out.sessions.map(s => [s.agent || 'unknown browser', when(s.created_at), when(s.last_seen), s.current ? 'this browser'
      : SK.button('End', async () => { try { await api('account/sessions/revoke', { sid: s.sid }); sessions(); } catch (e) { status(e); } })]);
    fill($('acc-sessions'), SK.table(['Browser', 'Signed in', 'Last seen', ''], rows));
  }
  banners(); draw();
  try { await sessions(); } catch (e) { status(e); }
  for (const [key, href, text] of [['terms', '/terms', 'Terms'], ['privacy', '/privacy', 'Privacy']]) {
    if (state.links && state.links[key]) { const l = $('sk-links'); if (l.childNodes.length) l.append(' · '); l.append(el('a', text, null, { href })); }
  }
  $('acc-logout').onclick = async () => { try { await api('auth/logout', {}); } finally { location.assign('/login'); } };
  $('acc-logout-all').onclick = async () => { try { await api('account/logout-everywhere', {}); } finally { location.assign('/login'); } };
  $('acc-password').addEventListener('submit', async event => {
    event.preventDefault();
    try {
      await api('account/password', { current: $('pw-current').value, new: $('pw-new').value });
      $('pw-current').value = ''; $('pw-new').value = '';
      state = await SK.session();
      status('Password changed. Your other sign-ins were ended.'); sessions();
    } catch (e) { status(e); }
  });
  $('acc-delete').addEventListener('submit', async event => {
    event.preventDefault();
    if ($('del-confirm').value !== 'DELETE') { status(Error('Type DELETE (capital letters) to confirm.')); return; }
    try { await api('account/delete', { password: $('del-password').value }); location.assign('/login'); } catch (e) { status(e); }
  });
})();
