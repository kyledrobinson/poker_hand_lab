'use strict';
/* The sign-in, sign-up and password-reset page. One page, three forms; the address picks the form. */
(async function () {
  const { $, api, say, el } = SK;
  const path = location.pathname;
  const mode = path === '/signup' ? 'signup' : path === '/reset' ? 'reset' : 'login';
  const titles = { login: 'Sign in', signup: 'Create your account', reset: 'Choose a new password' };
  let state;
  try { state = await SK.session(); } catch (e) { say($('sk-status'), 'The server did not answer. Try again in a moment.', true); return; }
  if (state.authenticated) { location.replace('/'); return; }
  $('sk-title').textContent = titles[mode];
  document.title = 'Poker Hand Lab · ' + titles[mode];
  $('sk-' + mode).hidden = false;
  if (state.notice) { $('sk-notice').textContent = state.notice; $('sk-notice').hidden = false; }
  const links = $('sk-links');
  for (const [key, href, text] of [['terms', '/terms', 'Terms'], ['privacy', '/privacy', 'Privacy']]) {
    if (state.links && state.links[key]) { if (links.childNodes.length) links.append(' · '); links.append(el('a', text, null, { href })); }
  }
  async function submit(form, work) {
    form.addEventListener('submit', async event => {
      event.preventDefault();
      const button = form.querySelector('button[type=submit]');
      button.disabled = true;
      say($('sk-status'), 'Working…');
      try { await work(); } catch (e) { say($('sk-status'), e.message, true); } finally { button.disabled = false; }
    });
  }
  const done = () => { const back = location.pathname === '/login' || location.pathname === '/signup' ? '/' : location.pathname + location.hash; location.assign(back); };
  submit($('sk-login'), async () => {
    await api('auth/login', { email: $('login-email').value, password: $('login-password').value });
    done();
  });
  submit($('sk-signup'), async () => {
    await api('auth/signup', { code: $('signup-code').value, email: $('signup-email').value, name: $('signup-name').value,
                               password: $('signup-password').value });
    done();
  });
  submit($('sk-reset'), async () => {
    const token = location.hash.slice(1);
    if (!token) throw Error('This reset link is incomplete. Ask the site owner for a new one.');
    await api('auth/reset', { token, password: $('reset-password').value });
    history.replaceState(null, '', '/login');
    $('sk-reset').hidden = true;
    $('sk-title').textContent = 'Password changed';
    say($('sk-status'), 'Your password was changed and every other sign-in was ended.');
    $('sk-links').prepend(el('a', 'Sign in', null, { href: '/login' }), ' · ');
  });
})();
