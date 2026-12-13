'use strict';
/* The admin area: users, invites, plans, the site notice, the system view, problem reports and the audit log.
   Destructive actions ask for the admin's password again. Nothing from the server is inserted as HTML. */
(async function () {
  const { $, api, say, el, fill, bytes, when, minutes } = SK;
  const state = await SK.session();
  if (!state.authenticated) { location.replace('/login'); return; }
  if (!state.user.admin) { document.body.replaceChildren(el('main', 'This area is for the site owner.', 'sk-main')); return; }
  $('sk-head').replaceWith(SK.header('admin'));
  const status = x => say($('sk-status'), x.message || x, !!x.message);
  const body = $('ad-body');
  const dialog = $('ad-reauth');

  function askPassword(why) {
    return new Promise(resolve => {
      $('ad-reauth-why').textContent = why;
      $('ad-reauth-password').value = '';
      let answer = null;
      const finish = () => { dialog.close(); };
      $('ad-reauth-cancel').onclick = finish;
      $('ad-reauth-form').onsubmit = () => { answer = $('ad-reauth-password').value; };
      dialog.onclose = () => { dialog.onclose = null; resolve(answer || null); };
      dialog.showModal();
      $('ad-reauth-password').focus();
    });
  }
  async function guarded(path, data, why) {
    const password = await askPassword(why);
    if (!password) throw Error('Cancelled.');
    return api(path, { ...data, password });
  }

  const tabs = {};
  function addTab(key, label, render) { tabs[key] = { label, render }; }
  function show(key) {
    for (const b of $('ad-tabs').children) b.className = b.dataset.key === key ? 'pill active' : 'pill';
    status('');
    fill(body, el('p', 'Loading…', 'fine'));
    tabs[key].render().catch(e => status(e));
  }

  // ---------- overview / system
  addTab('system', 'System', async () => {
    const o = await api('admin/overview', {});
    const s = o.system;
    const parts = [
      el('p', `${o.users} accounts · ${s.loaded_users} loaded now · up ${minutes(s.uptime_seconds)} · ${s.cpus} CPUs`),
      el('p', `Disk free: ${s.disk_free_bytes === null ? 'unknown' : bytes(s.disk_free_bytes)} · users' data: ${bytes(s.users_bytes)}`),
      el('p', `Databases: ${Object.entries(s.database_bytes).map(([k, v]) => `${k} ${bytes(v)}`).join(' · ')}`),
      el('p', `Photo-reading budget: about $${o.vision_budget.spent_usd.toFixed(2)} of $${o.vision_budget.budget_usd.toFixed(2)} used (the site's own estimate)` +
        (o.vision_budget.exhausted ? ' · BUDGET REACHED: photo reading is stopped for everyone' : ''), o.vision_budget.exhausted ? 'bad' : ''),
      el('p', `CPU today: ${minutes(o.today.cpu)} · photo readings today: ${o.today.reads} (about $${(o.today.usd / 1e6).toFixed(2)} estimated) · site safety limit ${o.vision_global_daily} a day`),
      el('h3', `Job queue (${s.running.length} of ${s.capacity} slots in use, ${s.queued.length} waiting)`),
      SK.table(['Owner', 'Kind', 'Seconds'], s.running.map(r => [r.owner, r.kind, r.seconds]).concat(s.queued.map(r => [r.owner, r.kind + ' (waiting)', r.waiting]))),
      el('h3', 'Jobs running now'),
      SK.table(['Owner', 'Kind'], s.jobs.map(j => [j.owner, j.kind])),
      SK.button('Refresh', () => show('system'))];
    fill(body, ...parts);
  });

  // ---------- users
  addTab('users', 'Users', async () => {
    const search = SK.input('search', 'search', { placeholder: 'Search name, email or id', maxlength: '80' });
    const list = el('div');
    async function load() {
      const out = await api('admin/users', { search: search.value });
      fill(list, SK.table(['Name', 'Email', 'Plan', 'Storage', 'CPU today', 'Last seen', ''], out.users.map(u => [
        u.name + (u.disabled ? ' (disabled)' : ''), u.email, (u.plan || 'none') + (u.expired ? ' (ended)' : ''),
        `${bytes(u.storage_bytes)} / ${bytes(u.storage_limit_bytes)}`, minutes(u.cpu_seconds_today), when(u.last_seen),
        SK.button('Open', () => detail(u.id))])));
    }
    const go = SK.button('Search', () => load().catch(status), 'primary');
    fill(body, el('h2', 'Users'), search, go, list);
    await load();
  });
  async function detail(id) {
    const u = await api('admin/user', { id });
    const plans = (await api('admin/plans', {})).plans.map(p => p.key);
    const plan = el('select', null, null, { 'aria-label': 'Plan' });
    for (const p of plans) plan.append(el('option', p, null, { value: p }));
    if (u.plan) plan.value = u.plan;
    const expires = SK.input('date', 'expires', { 'aria-label': 'Access ends (empty for no expiry)' });
    if (u.expires_at) expires.value = new Date(u.expires_at * 1000).toISOString().slice(0, 10);
    const reference = SK.input('text', 'reference', { maxlength: '120', placeholder: 'Note (for example "paid by e-transfer")' });
    const out = el('div');
    fill(body, SK.button('← All users', () => show('users')), el('h2', `${u.name} (${u.email})`),
      el('p', `Id ${u.id} · joined ${when(u.created_at)} · last seen ${when(u.last_seen)} · ${u.sessions} sign-ins · ${u.disabled ? 'DISABLED' : 'enabled'}`),
      el('p', `Storage ${bytes(u.storage_bytes)} of ${bytes(u.storage_limit_bytes)} · CPU today ${minutes(u.cpu_seconds_today)} · photo readings today ${u.vision_today}`),
      el('h3', 'Access'), SK.field('Plan', plan), SK.field('Access ends', expires), SK.field('Note', reference),
      SK.button('Save access', async () => {
        const at = expires.value ? Math.floor(new Date(expires.value + 'T23:59:59Z').getTime() / 1000) : null;
        try { await guarded('admin/user/grant', { id, plan: plan.value, expires_at: at, reference: reference.value }, 'Changing someone’s plan.'); status('Access saved.'); detail(id); } catch (e) { status(e); }
      }, 'primary'),
      el('h3', 'Actions'),
      SK.button(u.disabled ? 'Enable account' : 'Disable account', async () => {
        try { await guarded('admin/user/disable', { id, disabled: !u.disabled }, u.disabled ? 'Enabling the account.' : 'Disabling the account ends its sign-ins.'); detail(id); } catch (e) { status(e); }
      }),
      SK.button('Make a password reset link', async () => {
        try {
          const r = await guarded('admin/user/reset', { id }, 'Making a one-time reset link.');
          fill(out, el('p', `Give this link to ${u.name}. It works once and for ${r.valid_hours} hours; it is shown only now:`), el('code', location.origin + r.link, 'sk-link'));
        } catch (e) { status(e); }
      }),
      SK.button('Delete account and data', async () => {
        if (!confirm(`Delete ${u.name} and every file they saved? This cannot be undone.`)) return;
        try { await guarded('admin/user/delete', { id }, 'Deleting an account and its data.'); status('Deleted.'); show('users'); } catch (e) { status(e); }
      }, 'danger-button'),
      out,
      el('h3', 'Access history'),
      SK.table(['Plan', 'Granted', 'Ends', 'Source', 'Note'], u.entitlements.map(e => [e.plan, when(e.granted_at), e.expires_at ? when(e.expires_at) : 'never', e.source, e.reference])),
      el('h3', 'Last 31 days of use'),
      SK.table(['Day', 'CPU', 'Photo readings', 'Est. cost'], u.usage_days.map(d => [d.day, minutes(d.cpu_seconds), d.vision_reads, '$' + (d.vision_micro_usd / 1e6).toFixed(3)])));
  }

  // ---------- invites
  addTab('invites', 'Invites', async () => {
    const out = await api('admin/invites', {});
    const plan = el('select', null, null, { 'aria-label': 'Plan' });
    for (const p of out.plans) plan.append(el('option', p, null, { value: p }));
    const uses = SK.input('number', 'uses', { min: '1', max: '10000', value: '1', 'aria-label': 'Uses' });
    const days = SK.input('number', 'days', { min: '1', max: '3650', placeholder: 'no expiry', 'aria-label': 'Expires in days' });
    const note = SK.input('text', 'note', { maxlength: '120', placeholder: 'Who is it for?' });
    const made = el('div');
    const create = SK.button('Create invite', async () => {
      try {
        const body = { plan: plan.value, max_uses: Number(uses.value), note: note.value };
        if (days.value) body.expires_days = Number(days.value);
        const r = await api('admin/invite/create', body);
        fill(made, el('p', 'The code is shown only now. Copy it and pass it on:'), el('code', r.code, 'sk-link'));
      } catch (e) { status(e); }
    }, 'primary');
    fill(body, el('h2', 'Invites'), SK.field('Plan', plan), SK.field('Uses', uses), SK.field('Expires in days', days), SK.field('Note', note), create, made,
      SK.table(['Code starts', 'Plan', 'Used', 'Status', 'Expires', 'Note', ''], out.invites.map(i => [i.hint, i.plan, `${i.uses} of ${i.max_uses}`, i.status,
        i.expires_at ? when(i.expires_at) : 'never', i.note, i.status === 'open' ? SK.button('Revoke', async () => { try { await api('admin/invite/revoke', { id: i.id }); show('invites'); } catch (e) { status(e); } }) : ''])));
  });

  // ---------- plans
  addTab('plans', 'Plans and limits', async () => {
    const out = await api('admin/plans', {});
    const parts = [el('h2', 'Plans and limits')];
    for (const p of out.plans) {
      const form = el('form', null, 'sk-plan');
      const inputs = {};
      form.append(el('h3', `${p.name} (${p.key})`));
      for (const [key, f] of Object.entries(out.fields)) {
        const i = SK.input('number', key, { min: String(f.min), max: String(f.max), value: String(p.limits[key]) });
        inputs[key] = i;
        form.append(SK.field(f.label, i));
      }
      form.append(SK.button('Save ' + p.name, async () => {
        const limits = {};
        for (const [k, i] of Object.entries(inputs)) limits[k] = Number(i.value);
        try { await api('admin/plan/save', { key: p.key, name: p.name, limits }); status('Saved.'); } catch (e) { status(e); }
      }, 'primary'));
      parts.push(form);
    }
    fill(body, ...parts);
  });

  // ---------- notice and settings
  addTab('notice', 'Notice and settings', async () => {
    const o = await api('admin/overview', {});
    const text = el('textarea', null, null, { rows: '3', maxlength: '500', 'aria-label': 'Site notice' });
    text.value = o.notice;
    const cap = SK.input('number', 'cap', { min: '0', max: '100000', value: String(o.vision_global_daily) });
    const budget = SK.input('number', 'budget', { min: '0', max: '100000', step: '0.5', value: String(o.vision_budget.budget_usd) });
    fill(body, el('h2', 'Site notice'), el('p', 'Plain text shown to everyone at the top of the site. Leave empty for none.', 'fine'), text,
      SK.button('Save notice', async () => { try { await api('admin/notice', { text: text.value }); status('Saved.'); } catch (e) { status(e); } }, 'primary'),
      el('h2', 'Photo reading'), SK.field('Site-wide photo readings per day (safety stop)', cap),
      el('p', `Budget: about $${o.vision_budget.spent_usd.toFixed(2)} of $${o.vision_budget.budget_usd.toFixed(2)} used.` +
        (o.vision_budget.exhausted ? ' The budget is reached, so photo reading is stopped for everyone.' : ''), o.vision_budget.exhausted ? 'bad' : ''),
      SK.field('Site-wide photo-reading budget (US dollars)', budget),
      el('p', 'This is the site’s own estimate, worked out from the token counts of each reading and the price table. It is not your bill. Also set a hard spending limit in the API provider’s console: that is the only limit that cannot be wrong.', 'fine'),
      SK.button('Save', async () => { try { await api('admin/settings', { vision_global_daily: Number(cap.value), vision_budget_usd: Number(budget.value) }); status('Saved.'); } catch (e) { status(e); } }, 'primary'),
      SK.button('Count the estimate from zero again', async () => { try { await api('admin/settings', { vision_budget_reset: true }); status('The estimate now starts again from $0.'); } catch (e) { status(e); } }),
      ...solverSection(o.solver));
  });

  // The solver engine for the whole site. The graphics card is used only for plans with "May use the GPU" and only after the
  // GPU self-test has passed on this computer (run it from the Solver tab, Compute engine). One solve at a time uses the card.
  function solverSection(sv) {
    const pick = el('select', null, null, { 'aria-label': 'Solver engine for everyone' });
    for (const s of sv.settings) { const o = el('option', s.label); o.value = s.value; pick.append(o); }
    pick.value = sv.engine;
    const dtype = el('select', null, null, { 'aria-label': 'Number type' });
    for (const [v, t] of [['', 'Default (float32 on the GPU, float64 on NumPy)'], ['float32', 'float32'], ['float64', 'float64']]) { const o = el('option', t); o.value = v; dtype.append(o); }
    dtype.value = sv.dtype || '';
    const a = sv.available;
    const lines = [`Python ${a.python}; NumPy ${a.numpy || 'not installed'}; CuPy ${a.cupy || 'not installed'}${a.gpu ? `; card ${a.gpu.name}` : ''}.`,
      `GPU self-test: ${sv.selftest.text}`,
      sv.gpu_lock.busy ? 'The card is in use by a solve right now' + (sv.gpu_lock.waiting.length ? ` (${sv.gpu_lock.waiting.length} waiting).` : '.') : 'The card is free.'];
    return [el('h2', 'Solver engine'),
      el('p', 'Which engine runs everyone\u2019s solves. Automatic picks NumPy or the card only for jobs measured to benefit. The card is used only by plans that allow it, after the self-test has passed; if it cannot be used, a solve on Automatic runs on the CPU and says so in its log.', 'fine'),
      SK.field('Engine for the whole site', pick), SK.field('Number type', dtype), ...lines.map(t => el('p', t, 'fine')),
      SK.button('Save solver engine', async () => { try { const r = await api('admin/settings', { solver_engine: pick.value, solver_dtype: dtype.value }); status(`Saved: ${r.solver.engine}.`); } catch (e) { status(e); } }, 'primary')];
  }

  // ---------- reports
  addTab('reports', 'Problem reports', async () => {
    const out = await api('admin/reports', {});
    const detailBox = el('pre', null, 'sk-pre');
    fill(body, el('h2', 'Problem reports from every user'), SK.table(['When', 'From', 'Note', ''], out.reports.map(r => [r.received_at || r.id, r.owner, r.note,
      SK.button('Read', async () => { try { detailBox.textContent = JSON.stringify(await api('admin/report', { user: r.user, id: r.id }), null, 2); } catch (e) { status(e); } })])), detailBox);
  });

  // ---------- activity
  addTab('activity', 'Activity', async () => {
    const out = await api('admin/activity', {});
    const parts = [el('h2', 'Activity per account'), el('p', out.privacy, 'fine')];
    for (const w of out.windows) {
      parts.push(el('h3', w.label), SK.table(['Account', 'Hands', 'Tournaments', 'Solves', 'Drill answers', 'Active time', 'Last seen'],
        out.accounts.map(u => { const t = u.windows[w.key]; return [u.name || u.email, t.hands, t.tournaments, t.solves, t.drills, minutes(t.active_seconds), when(u.last_seen)]; })));
    }
    fill(body, ...parts);
  });

  // ---------- feed
  addTab('feed', 'Feed', async () => {
    const out = await api('admin/feed', {});
    const toggle = SK.button(out.enabled ? 'Switch the feed off for everyone' : 'Switch the feed on', async () => {
      try { await api('admin/feed/switch', { on: !out.enabled }); show('feed'); } catch (e) { status(e); }
    }, out.enabled ? 'secondary' : 'primary');
    const rows = out.hands.map(h => [h.handle, h.game_name, h.at.replace('T', ' ').replace('Z', ''), h.points, h.reasons.map(r => r.key).join(', '),
      SK.button('Remove', async () => { try { await api('admin/feed/remove', { id: h.id }); show('feed'); } catch (e) { status(e); } })]);
    fill(body, el('h2', `Site feed: ${out.total} hand${out.total === 1 ? '' : 's'}, ${out.enabled ? 'on' : 'off'}`),
      el('p', 'You can take any hand off the feed. The person is not told why and no reason is shown to anyone.', 'fine'), toggle,
      SK.table(['Handle', 'Game', 'Played (UTC)', 'Points', 'Reasons', ''], rows));
  });

  // ---------- hands sent between accounts (sendhand.py): counts only, never a hand or a message
  addTab('sendhand', 'Sent hands', async () => {
    const out = await api('admin/sendhand', {});
    fill(body, el('h2', 'Hands sent between accounts'),
      el('p', `Counts only: how many hands each account sent and received, and how many senders it blocked. The hands and the messages are not shown to anyone but the two people. ${out.sent_today} sent today, at most ${out.daily_limit} per account a day and ${out.unread_cap} unopened per inbox.`, 'fine'),
      out.accounts.length ? SK.table(['Account', 'Name', 'Sent', 'Received', 'Senders blocked'], out.accounts.map(r => [r.email, r.name, r.sent, r.received, r.blocking])) : el('p', 'No hand has been sent yet.', 'fine'));
  });

  // ---------- private tables (livetables.py): name, host, seats, hands dealt, and a Close button. No cards are ever listed here.
  addTab('tables', 'Tables', async () => {
    const out = await api('admin/tables', {});
    const rows = out.tables.map(t => [t.name, t.owner, t.game, `${t.humans} of ${t.seats} seats${t.bots ? ', bots fill the rest' : ''}`, t.hands, t.listed ? 'listed' : 'by code', `${t.age_minutes} min`,
      SK.button('Close', async () => { try { await api('admin/tables/close', { id: t.id }); show('tables'); } catch (e) { status(e); } })]);
    fill(body, el('h2', `Private tables: ${out.tables.length} of ${out.limit} live`),
      el('p', 'Play-chip tables between invited testers. They live in the server’s memory and end when it restarts. You see the table, its host, its seats and how many hands were dealt; never anyone’s cards.', 'fine'),
      el('p', 'By game: ' + out.by_game.map(g => `${g.name} ${g.tables}`).join(' · '), 'fine'),
      out.tables.length ? SK.table(['Table', 'Host', 'Game', 'Seats', 'Hands dealt', 'Entry', 'Open for', ''], rows) : el('p', 'No table is open.', 'fine'),
      SK.button('Refresh', () => show('tables')));
  });

  // ---------- solve queue and feedback (the graphics card worker, docs/GPU_WORKER.md)
  addTab('queue', 'Solve queue and feedback', async () => {
    const o = await api('admin/solve-queue', {});
    const w = o.worker;
    const workerLine = !w.configured ? 'No worker token exists yet. Make one with: python -m poker_lab.admin worker-token'
      : `Worker last seen: ${w.last_seen ? when(w.last_seen) : 'never'}${w.online ? ' (online now)' : ' (offline)'}${w.device ? ` · ${w.device}` : ''}${w.version_ok === false ? ' · its solver version does not match this site' : ''}`;
    const engine = (d, k) => { const c = d[k]; return `${c.asked} asked · ${c.finished} done · ${c.failed} failed · ${c.cancelled} cancelled · wait ${c.median_wait == null ? '-' : minutes(c.median_wait)} · run ${c.median_run == null ? '-' : minutes(c.median_run)}`; };
    const c = o.feedback_counts;
    fill(body, el('h2', 'Solve queue and feedback'), el('p', workerLine, w.online ? '' : 'fine'),
      el('h3', `Graphics card queue now (${o.queue.length})`),
      SK.table(['Place', 'Account', 'Street', 'State', 'Time', 'Note'], o.queue.map(q => [q.position == null ? '' : q.position, q.owner, q.street, q.state, minutes(q.seconds), q.hold || ''])),
      el('h3', 'Last 30 days (medians are of finished solves)'),
      SK.table(['Day (UTC)', 'Processor', 'Graphics card'], o.days.filter(d => d.processor.asked + d.card.asked > 0).map(d => [d.day, engine(d, 'processor'), engine(d, 'card')])),
      el('h3', `Feedback: ${c.yes} useful · ${c.no} not useful · ${c.dismissed} dismissed`),
      el('p', 'Visible here only. Accounts never see each other\u2019s answers.', 'fine'),
      SK.table(['When', 'Account', 'Street', 'Engine', 'Useful', 'Waited', 'Ran', 'Note'], o.feedback.map(f => [when(f.ts), f.account, f.street, f.engine, f.useful ? 'yes' : 'no',
        f.wait_seconds == null ? '' : minutes(f.wait_seconds), f.run_seconds == null ? '' : minutes(f.run_seconds), f.note])),
      SK.button('Refresh', () => show('queue')));
  });

  // ---------- testers and feedback (docs/ONBOARDING_SPEC.md). Read here and nowhere else: none of it enters the site totals, the feed or a page a tester sees.
  addTab('feedback', 'Testers and feedback', async () => {
    const f = { kind: '', prompt: '', account: '', unread: false };
    const parts = () => {
      const q = new URLSearchParams();
      for (const [k, v] of Object.entries(f)) if (v) q.set(k, v === true ? '1' : v);
      return q;
    };
    async function load() {
      const o = await api('admin/feedback', { kind: f.kind, prompt: f.prompt, account: f.account, unread: f.unread, limit: 200 });
      const t = o.totals;
      const choice = w => !w ? 'not asked' : w.skipped ? 'skipped' : [...w.choices.map(c => (t.choices.find(x => x.id === c) || { label: c }).label), w.text ? `“${w.text}”` : ''].filter(Boolean).join('; ');
      const kind = el('select', null, null, { id: 'fb-kind', 'aria-label': 'Kind' });
      for (const [v, text] of [['', 'Thoughts and prompt answers'], ['thought', 'Thoughts only'], ['prompt', 'Prompt answers only']]) kind.append(el('option', text, null, { value: v }));
      kind.value = f.kind;
      const prompt = el('select', null, null, { id: 'fb-prompt', 'aria-label': 'Prompt' });
      prompt.append(el('option', 'Any question', null, { value: '' }));
      for (const p of o.filters.prompts) prompt.append(el('option', p.question, null, { value: p.id }));
      prompt.value = f.prompt;
      const account = el('select', null, null, { id: 'fb-account', 'aria-label': 'Account' });
      account.append(el('option', 'Every account', null, { value: '' }));
      for (const a of o.accounts) account.append(el('option', `${a.name} (${a.email})`, null, { value: a.id }));
      account.value = f.account;
      const unread = SK.input('checkbox', 'unread', { id: 'fb-unread' });
      unread.checked = f.unread;
      const apply = SK.button('Show these', () => { f.kind = kind.value; f.prompt = prompt.value; f.account = account.value; f.unread = unread.checked; load().catch(status); }, 'primary');
      apply.id = 'fb-apply';
      const readAll = SK.button(`Mark these ${o.count} as read`, async () => {
        try { const r = await api('admin/feedback/read', { kind: f.kind, prompt: f.prompt, account: f.account, read: true }); status(`${r.changed} marked as read.`); await load(); } catch (e) { status(e); }
      });
      readAll.id = 'fb-read-all';
      const exportLink = el('a', 'Download these as CSV', 'button-link', { id: 'fb-export', href: '/api/admin/feedback-export?' + parts().toString(), download: 'poker-lab-feedback.csv' });
      const rows = o.items.map(i => [when(i.ts), i.kind === 'prompt' ? 'Prompt' : 'Thought', i.where, `${i.account} (${i.email})`, el('span', i.text, 'fb-text'), i.read ? 'read' : 'unread',
        SK.button(i.read ? 'Mark unread' : 'Mark as read', async () => { try { await api('admin/feedback/read', { ids: [i.id], read: !i.read }); await load(); } catch (e) { status(e); } })]);
      fill(body, el('h2', 'Testers and feedback'),
        el('p', 'Visible to you only. Thoughts and prompt answers are never part of the site totals, the feed or any page a tester can see.', 'fine'),
        el('h3', `Welcome answers: ${t.answered} answered · ${t.skipped} skipped · ${t.not_asked} not asked of ${t.accounts} accounts`),
        SK.table(['What they want from the site', 'Accounts'], t.choices.map(c => [c.label, c.count])),
        el('h3', 'Accounts'),
        SK.table(['Account', 'Joined', 'Last seen', 'Hands played', 'Sessions', 'Welcome answer', 'Sent (unread)'], o.accounts.map(a => [`${a.name} (${a.email})${a.disabled ? ' (disabled)' : ''}`,
          when(a.joined), when(a.last_seen), a.hands, a.sessions, choice(a.welcome), `${a.items} (${a.unread})`])),
        el('p', 'A session is a visit that began at least 30 minutes after the one before it.', 'fine'),
        el('h3', `Thoughts and prompt answers: ${o.count} shown by these filters, ${o.unread} unread in all`),
        SK.field('Kind', kind), SK.field('Question', prompt), SK.field('Account', account), SK.field('Only unread', unread), apply, readAll, exportLink,
        SK.table(['When', 'Kind', 'About, or the question', 'Account', 'Text', 'Read', ''], rows));
    }
    await load();
  });

  // ---------- audit
  addTab('audit', 'Audit log', async () => {
    const out = await api('admin/audit', { limit: 200 });
    fill(body, el('h2', 'Audit log (newest first, append-only)'), SK.table(['When', 'Who', 'What', 'About', 'Detail', 'Address'],
      out.entries.map(e => [when(e.ts), e.actor, e.action, e.target, e.detail, e.ip])));
  });

  for (const [key, t] of Object.entries(tabs)) {
    if (!t.label) continue;
    const b = SK.button(t.label, () => show(key), 'pill');
    b.dataset.key = key;
    $('ad-tabs').append(b);
  }
  show(tabs[location.hash.slice(1)] ? location.hash.slice(1) : 'system');
})();
