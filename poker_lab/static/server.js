'use strict';
/* Server mode, lab page only. Adds the page's CSRF header to every change the page makes, draws the account menu and the
   banners, and turns itself off in local mode (where the page is served without data-mode="server"). All text is set with textContent. */
(function () {
  if (document.documentElement.dataset.mode !== 'server') return;
  let state = null;
  const ready = fetch('/api/session', { credentials: 'same-origin' }).then(r => r.json()).then(s => { state = s; return s; });
  const realFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    const options = init || {};
    const method = String(options.method || (input && input.method) || 'GET').toUpperCase();
    const url = typeof input === 'string' ? input : (input && input.url) || '';
    const own = url.startsWith('/') || url.startsWith(location.origin + '/');
    if (method === 'GET' || method === 'HEAD' || !own) return realFetch(input, options);
    return ready.then(s => {
      const headers = new Headers(options.headers || (input && input.headers) || {});
      headers.set('X-CSRF-Token', s.csrf || '');
      return realFetch(input, { ...options, headers, credentials: 'same-origin' }).then(response => {
        if (response.status === 401 && !options.keepalive) location.assign('/login');      // not for a parting request sent while the page is closing: starting a navigation there stalls the close
        return response;
      });
    });
  };

  const el = (tag, text, cls) => { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; };
  const bytes = n => n >= 1073741824 ? (n / 1073741824).toFixed(1) + ' GB' : n >= 1048576 ? (n / 1048576).toFixed(0) + ' MB' : Math.round(n / 1024) + ' KB';

  function banner(text, bad) {
    const box = document.getElementById('site-banner');
    if (!box) return;
    box.append(el('p', text, bad ? 'bad' : ''));
    box.hidden = false;
    if (bad) box.classList.add('bad');
  }

  function menu(s) {
    const holder = document.getElementById('account-menu');
    if (!holder || !s.authenticated) return;
    const u = s.user, use = s.usage;
    const button = el('button', `${u.name} · ${s.plan.name}`);
    button.type = 'button';
    button.setAttribute('aria-expanded', 'false');
    button.setAttribute('aria-haspopup', 'true');
    const panel = el('div', undefined, 'account-panel');
    panel.hidden = true;
    panel.append(el('p', u.email),
      el('p', `Storage ${bytes(use.storage_bytes)} of ${bytes(use.storage_limit_bytes)}`),
      el('p', `CPU today ${Math.round(use.cpu_seconds_today / 60)} of ${Math.round(use.cpu_limit_seconds / 60)} min`));
    const link = (text, href) => { const a = el('a', text); a.href = href; return a; };
    panel.append(link('Account and your data', '/account'));
    const here = el('button', 'What I\u2019m here for');
    here.type = 'button';
    here.onclick = () => { panel.hidden = true; button.setAttribute('aria-expanded', 'false'); if (window.Onboarding) window.Onboarding.openWelcome(); };
    panel.append(here);
    if (u.admin) panel.append(link('Admin', '/admin'));
    for (const [key, href, text] of [['terms', '/terms', 'Terms'], ['privacy', '/privacy', 'Privacy']]) if (s.links[key]) panel.append(link(text, href));
    const out = el('button', 'Log out');
    out.type = 'button';
    out.onclick = async () => { try { await fetch('/api/auth/logout', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }); } finally { location.assign('/login'); } };
    panel.append(out);
    button.onclick = () => { panel.hidden = !panel.hidden; button.setAttribute('aria-expanded', String(!panel.hidden)); };
    document.addEventListener('click', e => { if (!holder.contains(e.target)) { panel.hidden = true; button.setAttribute('aria-expanded', 'false'); } });
    holder.replaceChildren(button, panel);
    holder.hidden = false;
  }

  document.addEventListener('DOMContentLoaded', () => {
    ready.then(s => {
      if (!s.authenticated) { location.assign('/login'); return; }
      menu(s);
      if (s.notice) banner(s.notice, false);
      if (s.user.readonly) banner('Your access has ended, so this account is read-only: you can look at and download your data, but not run jobs or play new hands.', true);
      const use = s.usage;
      if (use.storage_bytes >= use.storage_limit_bytes) banner('Your storage is full. Delete some hands, solves or exports, or download your data, to save anything new.', true);
      else if (use.storage_bytes >= use.storage_limit_bytes * 0.9) banner(`You have used ${bytes(use.storage_bytes)} of your ${bytes(use.storage_limit_bytes)} of storage.`, false);
      if (use.cpu_seconds_today >= use.cpu_limit_seconds) banner('You have used today’s CPU minutes. Jobs can run again after midnight UTC.', true);
      const dialogText = document.querySelector('#report-dialog > p');
      if (dialogText) dialogText.textContent = 'This sends what is on your screen, with the hand you are looking at (including hidden cards), to the site owner so it can be fixed. It is stored in your account and removed if you delete your account.';
    });
  });
})();
