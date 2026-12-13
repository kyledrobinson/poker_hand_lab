'use strict';
/* Shared by the sign-in, account and admin pages (server mode only). Everything is drawn with textContent and
   createElement: nothing from the server is ever put into the page as HTML. */
const SK = (() => {
  const $ = id => document.getElementById(id);
  function el(tag, text, cls, attrs) {
    const e = document.createElement(tag);
    if (text !== undefined && text !== null) e.textContent = text;
    if (cls) e.className = cls;
    if (attrs) for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    return e;
  }
  let csrf = '';
  async function session() {
    const response = await fetch('/api/session', { credentials: 'same-origin' });
    const out = await response.json();
    csrf = out.csrf || '';
    return out;
  }
  async function api(path, data) {
    const response = await fetch('/api/' + path, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf }, body: JSON.stringify(data || {}) });
    let out;
    try { out = await response.json(); } catch (e) { out = { error: 'The server sent a reply this page could not read.' }; }
    if (!response.ok) {
      const error = new Error(out.error || 'Something went wrong.');
      error.status = response.status;
      throw error;
    }
    return out;
  }
  const bytes = n => n >= 1073741824 ? (n / 1073741824).toFixed(1) + ' GB' : n >= 1048576 ? (n / 1048576).toFixed(1) + ' MB' : n >= 1024 ? Math.round(n / 1024) + ' KB' : n + ' B';
  const when = t => t ? new Date(t * 1000).toLocaleString() : 'never';
  const minutes = s => (s / 60).toFixed(s >= 600 ? 0 : 1) + ' min';
  function say(node, text, bad) { node.textContent = text; node.className = bad ? 'sk-status bad' : 'sk-status'; }
  function fill(node, ...children) { node.replaceChildren(...children); return node; }
  function field(label, input) { const l = el('label'); l.append(label, input); return l; }
  function input(type, name, attrs) { return el('input', null, null, { type, name, autocomplete: 'off', ...(attrs || {}) }); }
  function button(text, onclick, cls) { const b = el('button', text, cls || 'secondary', { type: 'button' }); b.onclick = onclick; return b; }
  function table(head, rows) {
    const t = el('table', null, 'sk-table');
    const h = el('thead'); const hr = el('tr');
    for (const c of head) hr.append(el('th', c));
    h.append(hr); t.append(h);
    const b = el('tbody');
    for (const r of rows) { const tr = el('tr'); for (const c of r) { const td = el('td'); if (c instanceof Node) td.append(c); else td.textContent = c === null || c === undefined ? '' : String(c); tr.append(td); } b.append(tr); }
    t.append(b);
    return t;
  }
  function header(active) {
    const bar = el('header', null, 'topbar');
    const brand = el('a', null, 'brand', { href: '/' });
    brand.append(el('span', '♠', 'brand-mark', { 'aria-hidden': 'true' }), el('span', 'Poker Hand Lab', 'brand-name'));
    bar.append(brand);
    const nav = el('nav', null, null, { 'aria-label': 'Site' });
    for (const [href, text] of [['/', 'Back to the lab'], ['/account', 'Account']].concat(active === 'admin' || active === 'admin-link' ? [['/admin', 'Admin']] : [])) {
      const a = el('a', text, null, { href });
      if (href === location.pathname) a.className = 'active';
      nav.append(a);
    }
    bar.append(nav);
    return bar;
  }
  return { $, el, session, api, bytes, when, minutes, say, fill, field, input, button, table, header };
})();
