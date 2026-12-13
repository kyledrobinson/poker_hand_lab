"""Server mode: the routes that belong to the site rather than to one user's lab: sign-in, the account page, the admin area.

Every function here is reached only through `server.Guard`, which has already checked the session and the CSRF token.
Nothing here logs or returns a password, token or invite code except the one-time values an admin asked for.
"""
import json
import os
from pathlib import Path
import re
import time

from . import auth, quota, siteactivity
from .auth import AuthError
from .quota import QuotaError

REPORT_ID = re.compile(r'[0-9]{8}-[0-9]{6}-[0-9a-f]{4}')
NOTICE_MAX = 500
FEEDBACK_NOTE_MAX = 500


def _text(data, key, maximum=200):
    value = data.get(key)
    if type(value) is not str or len(value) > maximum:
        raise ValueError(f'{key} must be text of at most {maximum} characters')
    return value


def _int(data, key, low, high, default=None):
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{key} must be a whole number from {low} to {high}')
    return value


class SiteAPI:
    def __init__(self, guard):
        self.g = guard
        self.site = guard.site

    # ---------------------------------------------------------------- GET
    def get(self, ctx, path, h, query):
        if path == '/api/account/download':
            fileobj, size = self.g.build_zip(ctx.user['id'])
            try:
                self.site.audit(ctx.user['id'], 'data-download', ctx.user['id'], '', ctx.ip)
                self.g.stream(h, fileobj, size, 'application/zip',
                              (('Content-Disposition', 'attachment; filename="poker-lab-my-data.zip"'),))
            finally:
                fileobj.close()
            return None
        if path == '/api/admin/feedback-export':
            if not ctx.user['admin']:
                raise QuotaError('This area is for the site owner.', 403, code='admin')
            body = self.g.feedback.export_csv(query)
            self.site.audit(ctx.user['id'], 'feedback-exported', '', '', ctx.ip)
            h.send(200, body, 'text/csv; charset=utf-8', (('Content-Disposition', 'attachment; filename="poker-lab-feedback.csv"'),))
            return None
        h.send(404, {'error': 'Not found'})
        return None

    # ---------------------------------------------------------------- POST
    def post(self, ctx, path, data, h):
        if path.startswith('/api/auth/'):
            return self.auth_route(ctx, path[len('/api/auth/'):], data)
        if path.startswith('/api/account/'):
            return self.account_route(ctx, path[len('/api/account/'):], data)
        if path.startswith('/api/admin/'):
            if not ctx.user['admin']:
                raise QuotaError('This area is for the site owner.', 403, code='admin')
            return self.admin_route(ctx, path[len('/api/admin/'):], data)
        raise ValueError('Unknown operation')

    # ---- sign in, sign up, reset
    def _throttle(self, ctx, *backoffs):
        wait = max((b.check(k) for b, k in backoffs), default=0)
        if wait > 0:
            raise AuthError(f'Too many attempts. Try again in {wait} seconds.', 429, retry_after=wait)
        if not self.g.auth_bucket.take(ctx.ip):
            raise AuthError('Too many attempts. Try again in a minute.', 429, retry_after=30)

    def _start_session(self, ctx, user_id):
        """A fresh session for `user_id` (the one presented, if any, is ended). Sets the cookies on the response."""
        if ctx.token:
            self.site.destroy_session(ctx.token)
        token = self.site.create_session(user_id, ctx.ip, ctx.agent)
        ctx.token, ctx.csrf = token, auth.SiteDB.csrf_for(token)
        ctx.session = self.site.lookup_session(token)
        ctx.user = self.g.load_user(user_id)
        ctx.set_cookies = (self.g.make_cookie('phl_session', token, ctx.https, auth.SESSION_ABSOLUTE),
                           self.g.clear_cookie('phl_anon', ctx.https))
        return token

    def auth_route(self, ctx, name, data):
        g, site = self.g, self.site
        if name == 'login':
            email = data.get('email')
            key = auth.sha256(str(email).strip().lower())
            self._throttle(ctx, (g.login_addr, ctx.ip), (g.login_acct, key))
            user = site.authenticate(email, data.get('password'))
            if user is None:
                g.login_addr.fail(ctx.ip)
                g.login_acct.fail(key)
                site.audit('-', 'login-failed', str(email)[:100] if type(email) is str else '', '', ctx.ip)
                raise AuthError('The email or password is not right.', 401)
            if user['disabled']:
                site.audit(user['id'], 'login-refused', user['id'], 'account disabled', ctx.ip)
                raise AuthError('This account has been disabled. Contact the site owner.', 403)
            g.login_acct.succeed(key)
            self._start_session(ctx, user['id'])
            site.audit(user['id'], 'login', user['id'], '', ctx.ip)
            return {'ok': True, **g.session_payload(ctx)}
        if name == 'signup':
            self._throttle(ctx, (g.signup_addr, ctx.ip))
            try:
                uid = site.signup(data.get('code', ''), data.get('email'), data.get('name'), data.get('password'))
            except AuthError:
                g.signup_addr.fail(ctx.ip)
                raise
            site.audit(uid, 'signup', uid, '', ctx.ip)
            self._start_session(ctx, uid)
            return {'ok': True, **g.session_payload(ctx)}
        if name == 'reset':
            self._throttle(ctx, (g.signup_addr, ctx.ip))
            try:
                uid = site.use_reset(data.get('token'), data.get('password'))
            except AuthError:
                g.signup_addr.fail(ctx.ip)
                raise
            site.audit(uid, 'password-reset-used', uid, '', ctx.ip)
            return {'ok': True}
        if name == 'logout':
            if ctx.token:
                site.destroy_session(ctx.token)
            uid = (ctx.user or {}).get('id') or (ctx.session or {}).get('user_id')
            if uid:
                g.bundles.release_clocks(uid)
            ctx.set_cookies = (g.clear_cookie('phl_session', ctx.https),)
            return {'ok': True}
        raise ValueError('Unknown operation')

    # ---- the account page
    def _recheck(self, ctx, password):
        """Passwords are re-asked for anything that is hard to undo. Failures count against the account."""
        key = 'acct:' + ctx.user['id']
        wait = self.g.login_acct.check(key)
        if wait:
            raise AuthError(f'Too many attempts. Try again in {wait} seconds.', 429, retry_after=wait)
        if not self.site.verify_user_password(ctx.user['id'], password):
            self.g.login_acct.fail(key)
            raise AuthError('That password is not right.', 403)
        self.g.login_acct.succeed(key)

    def account_route(self, ctx, name, data):
        g, site, user = self.g, self.site, ctx.user
        if name == 'password':
            self._recheck(ctx, data.get('current'))
            site.set_password(user['id'], data.get('new'))
            site.destroy_all(user['id'])
            self._start_session(ctx, user['id'])
            site.audit(user['id'], 'password-changed', user['id'], 'other sessions ended', ctx.ip)
            return {'ok': True, **g.session_payload(ctx)}
        if name == 'name':
            site.set_name(user['id'], data.get('name'))
            ctx.user = g.load_user(user['id'])
            return {'ok': True, 'name': ctx.user['name']}
        if name == 'sessions':
            rows = site.list_sessions(user['id'])
            return {'sessions': [{'sid': r['sid'], 'created_at': r['created_at'], 'last_seen': r['last_seen'],
                                  'agent': r['agent'], 'current': r['token_hash'] == ctx.session['token_hash']} for r in rows]}
        if name == 'sessions/revoke':
            sid = _text(data, 'sid', 20)
            if sid == ctx.session['sid']:
                raise ValueError('Use Log out to end this session.')
            site.revoke_sid(user['id'], sid)
            return {'ok': True}
        if name == 'solve-feedback':
            return self.solve_feedback(ctx, data)
        if name == 'logout-everywhere':
            site.destroy_all(user['id'])
            g.bundles.release_clocks(user['id'])
            site.audit(user['id'], 'logout-everywhere', user['id'], '', ctx.ip)
            ctx.set_cookies = (g.clear_cookie('phl_session', ctx.https),)
            return {'ok': True}
        if name == 'delete':
            self._recheck(ctx, data.get('password'))
            if user['admin'] and self._admin_count() <= 1:
                raise ValueError('You are the only admin. Make another account an admin before deleting this one.')
            site.audit(user['id'], 'account-deleted', user['id'], 'by the owner of the account', ctx.ip)
            site.destroy_all(user['id'])
            removed = g.delete_account(user['id'])
            ctx.set_cookies = (g.clear_cookie('phl_session', ctx.https),)
            return {'ok': True, 'data_removed': removed}
        raise ValueError('Unknown operation')

    def solve_feedback(self, ctx, data):
        """"Was this solve useful?" (docs/GPU_WORKER_SPEC.md, F): {solve, useful: true | false, note?} or {solve, dismiss: true}. Once per solve, optional, and it
        never blocks anything. The admin reads the answers on the queue page; no other route returns them."""
        user = ctx.user
        ident = data.get('solve')
        solves = self.g.solves_of(user['id'])
        view = solves.status({'solve': ident})
        if not view.get('feedback'):
            raise ValueError('That solve has no result to give feedback on yet.')
        if not view['feedback']['ask']:
            raise ValueError('You have already answered this one.')
        if data.get('dismiss') is True:
            useful, note = None, ''
        else:
            useful = data.get('useful')
            if type(useful) is not bool:
                raise ValueError('Answer Yes or Not really.')
            note = data.get('note', '')
            if type(note) is not str or len(note) > FEEDBACK_NOTE_MAX:
                raise ValueError(f'The note can be at most {FEEDBACK_NOTE_MAX} characters.')
            note = ''.join(ch for ch in note if ch >= ' ' or ch in '\n').strip()
        times = self.site.solve_times(ident)
        engine = times[0] if times else ('card' if view.get('where') == 'card' else 'processor')
        if not self.site.feedback_put(user['id'], ident, view['street'], engine, useful, note, times[1] if times else None, times[2] if times else None):
            raise ValueError('You have already answered this one.')
        solves.remote.forget_answers()
        return {'ok': True}

    def solve_queue(self):
        """The admin's "Solve queue and feedback" page: the line now, the worker's last-seen time, 30 days of usage by engine, the answers. Accounts appear
        here and nowhere else; none of it goes into the site-wide totals."""
        g, site = self.g, self.site
        names = {}

        def label(uid):
            if uid not in names:
                row = site.user(uid)
                names[uid] = row['name'] if row else '(deleted)'
            return names[uid]
        worker = site.worker_info()
        worker['online'] = g.gpu.worker_online()
        worker.pop('info', None)
        answers, counts = site.feedback_list(200)
        return {'worker': worker, 'server_time': time.time(), 'queue': [{**{k: v for k, v in r.items() if k != 'user'}, 'owner': label(r['user'])} for r in g.gpu.snapshot()],
                'median_run': g.gpu.median_run(), 'days': site.solve_usage(30),
                'feedback': [{**a, 'account': a['account']} for a in answers], 'feedback_counts': counts}

    def _admin_count(self):
        with self.site.conn() as c:
            return c.execute("SELECT COUNT(DISTINCT e.user_id) FROM entitlements e JOIN users u ON u.id = e.user_id "
                             "WHERE e.plan = 'admin' AND u.disabled = 0 AND e.id = (SELECT MAX(id) FROM entitlements WHERE user_id = e.user_id) "
                             "AND (e.expires_at IS NULL OR e.expires_at > ?)", (auth.now(),)).fetchone()[0]

    # ---------------------------------------------------------------- admin
    def _user_row(self, data, key='id'):
        user = self.site.user(data.get(key))
        if user is None:
            raise ValueError('That account does not exist.')
        return user

    def _brief(self, row):
        ent = self.site.entitlement(row['id'])
        today = self.site.usage_today(row['id'])
        limits = self.site.plan_limits(ent['plan']) if ent else self.site.plan_limits('tester')
        root = self.g.bundles.root_of(row['id'])
        return {'id': row['id'], 'email': row['email'], 'name': row['name'], 'created_at': row['created_at'],
                'last_seen': row['last_seen'], 'disabled': bool(row['disabled']),
                'plan': ent['plan'] if ent else None, 'expires_at': ent['expires_at'] if ent else None,
                'expired': bool(ent['expired']) if ent else True,
                'storage_bytes': self.g.storage.used(row['id'], root), 'storage_limit_bytes': limits['storage_mb'] * quota.MB,
                'cpu_seconds_today': round(today['cpu_seconds']), 'vision_today': today['vision_reads']}

    def admin_route(self, ctx, name, data):
        g, site, me = self.g, self.site, ctx.user
        audit = lambda action, target='', detail='': site.audit(me['id'], action, target, detail, ctx.ip)

        if name == 'overview':
            return {'users': site.count_users(), 'today': site.usage_totals(), 'notice': site.get_setting('notice', ''),
                    'system': self.system(), 'vision_global_daily': g.global_vision_cap(), 'vision_budget': g.vision_budget_state(),
                    'solver': self.solver_settings()}
        if name == 'system':
            return self.system()
        if name in ('feedback', 'feedback/read'):                          # "Testers and feedback": the admin is the only reader (feedback.py)
            if name == 'feedback/read':
                audit('feedback-read-marked', '', 'marked ' + ('unread' if data.get('read') is False else 'read'))
            return g.feedback.admin(ctx, name, data)
        if name == 'sendhand':                                              # counts of hands sent and received per account, never their content (sendhand.py)
            return g.sendhand.admin(ctx, name, data)
        if name in ('tables', 'tables/close'):                              # the live private tables: name, host, seats, hands dealt; never a card (livetables.py)
            if name == 'tables/close':
                audit('table-closed', str(data.get('id', ''))[:32])
            return g.tables.admin(ctx, name, data)
        if name.startswith('feed'):
            if name == 'feed/remove':
                audit('feed-hand-removed', str(data.get('id', ''))[:32])
            if name == 'feed/switch':
                audit('feed-switched', '', 'on' if data.get('on') else 'off')
            return g.feed.admin(ctx, name, data)
        if name == 'solve-queue':
            return self.solve_queue()
        if name == 'activity':
            users = site.list_users('', 100000, 0)
            return {**siteactivity.admin_table(site, g.site_today(), users), 'privacy': siteactivity.PRIVACY}
        if name == 'users':
            rows = site.list_users(_text(data, 'search', 80) if 'search' in data else '', 50, _int(data, 'offset', 0, 10 ** 6, 0))
            return {'users': [self._brief(r) for r in rows]}
        if name == 'user':
            row = self._user_row(data)
            return {**self._brief(row), 'entitlements': site.entitlement_history(row['id']), 'usage_days': site.usage_for_admin(row['id']),
                    'sessions': len(site.list_sessions(row['id']))}
        if name in ('user/disable', 'user/reset', 'user/grant', 'user/delete'):
            self._recheck(ctx, data.get('password'))
            row = self._user_row(data)
            if name == 'user/disable':
                disabled = data.get('disabled')
                if type(disabled) is not bool:
                    raise ValueError('disabled must be true or false')
                if disabled and row['id'] == me['id']:
                    raise ValueError('You cannot disable your own account.')
                site.set_disabled(row['id'], disabled)
                audit('user-disabled' if disabled else 'user-enabled', row['id'])
                return {'ok': True}
            if name == 'user/reset':
                token = site.issue_reset(row['id'])
                audit('reset-link-issued', row['id'], 'valid 24 hours')
                return {'ok': True, 'link': '/reset#' + token, 'valid_hours': auth.RESET_LIFETIME // 3600}
            if name == 'user/grant':
                plan = _text(data, 'plan', 24)
                expires = data.get('expires_at')
                if expires is not None and (type(expires) is not int or expires < 0):
                    raise ValueError('expires_at must be a time or empty')
                if row['id'] == me['id'] and plan != 'admin':
                    raise ValueError('You cannot take the admin plan away from your own account.')
                site.grant(row['id'], plan, expires, 'admin', _text(data, 'reference', 120) if 'reference' in data else '')
                audit('entitlement-granted', row['id'], f'plan {plan}, ' + ('no expiry' if expires is None else f'expires {expires}'))
                return {'ok': True}
            if row['id'] == me['id']:
                raise ValueError('Delete your own account from the account page.')
            ent = site.entitlement(row['id'])
            if ent and ent['plan'] == 'admin' and not ent['expired'] and self._admin_count() <= 1:
                raise ValueError('That is the only admin account.')
            audit('user-deleted', row['id'], 'by an admin')
            site.destroy_all(row['id'])
            removed = g.delete_account(row['id'])
            return {'ok': True, 'data_removed': removed}
        if name == 'invites':
            return {'invites': site.list_invites(), 'plans': [p['key'] for p in site.plans()]}
        if name == 'invite/create':
            plan = _text(data, 'plan', 24) if 'plan' in data else 'tester'
            days = data.get('expires_days')
            expires = None
            if days is not None:
                expires = auth.now() + _int(data, 'expires_days', 1, 3650) * 86400
            made = site.create_invite(me['id'], plan, _int(data, 'max_uses', 1, 10000, 1), expires, _text(data, 'note', 120) if 'note' in data else '')
            audit('invite-created', str(made['id']), f'plan {plan}, uses {data.get("max_uses", 1)}')
            return made
        if name == 'invite/revoke':
            ident = _int(data, 'id', 1, 10 ** 9)
            site.revoke_invite(ident)
            audit('invite-revoked', str(ident))
            return {'ok': True}
        if name == 'plans':
            return {'plans': site.plans(), 'fields': {k: {'label': v[3], 'min': v[1], 'max': v[2]} for k, v in quota.LIMIT_FIELDS.items()}}
        if name == 'plan/save':
            key = _text(data, 'key', 24)
            site.set_plan(key, _text(data, 'name', 40), data.get('limits'))
            audit('plan-saved', key)
            return {'ok': True}
        if name == 'notice':
            text = _text(data, 'text', NOTICE_MAX)
            if '<' in text or '>' in text:
                raise ValueError('The notice is plain text: leave out < and >.')
            site.set_setting('notice', ' '.join(text.split()))
            audit('notice-set', '', f'{len(text)} characters')
            return {'ok': True}
        if name == 'settings':
            if 'solver_engine' in data:
                if data['solver_engine'] not in ('auto', 'python', 'numpy', 'gpu'):
                    raise ValueError('The solver engine must be Automatic, Pure Python, NumPy or GPU.')
                site.set_setting('solver_engine', data['solver_engine'])
                audit('setting', 'solver_engine', data['solver_engine'])
            if 'solver_dtype' in data:
                if data['solver_dtype'] not in ('', 'float32', 'float64'):
                    raise ValueError('The number type must be the default, float32 or float64.')
                site.set_setting('solver_dtype', data['solver_dtype'])
                audit('setting', 'solver_dtype', data['solver_dtype'] or 'default')
            if 'vision_global_daily' in data:
                site.set_setting('vision_global_daily', _int(data, 'vision_global_daily', 0, 100000))
                audit('setting', 'vision_global_daily', str(data['vision_global_daily']))
            if 'vision_budget_usd' in data:
                value = data['vision_budget_usd']
                if type(value) not in (int, float) or isinstance(value, bool) or not 0 <= value <= 100000:
                    raise ValueError('The budget must be a number of dollars from 0 to 100000.')
                site.set_setting('vision_budget_usd', value)
                audit('setting', 'vision_budget_usd', str(value))
            if data.get('vision_budget_reset') is True:
                site.reset_vision_budget()
                audit('setting', 'vision_budget_reset', 'estimated spend counted from zero again')
            for key in ('vision_price_in_micro', 'vision_price_out_micro'):
                if key in data:
                    site.set_setting(key, _int(data, key, 0, 10 ** 9))
                    audit('setting', key, str(data[key]))
            return {'vision_global_daily': g.global_vision_cap(), 'vision_price_micro_per_million': list(g.price()),
                    'vision_budget': g.vision_budget_state(), 'solver': self.solver_settings()}
        if name == 'reports':
            return {'reports': self.reports(_int(data, 'offset', 0, 10 ** 6, 0))}
        if name == 'report':
            return self.report(data)
        if name == 'audit':
            return {'entries': site.audit_list(_int(data, 'limit', 1, 500, 100), _int(data, 'offset', 0, 10 ** 7, 0))}
        raise ValueError('Unknown operation')

    def solver_settings(self):
        """The solver engine the admin chose for the whole site, what is installed on this machine, and the card's lock."""
        from . import arraybackend
        diag = arraybackend.diagnostics(self.g.data, self.site.get_setting('solver_engine', 'auto'))
        return {'engine': diag['setting'], 'dtype': self.site.get_setting('solver_dtype', ''), 'settings': diag['settings'],
                'available': diag['available'], 'selftest': diag['selftest'], 'gpu_lock': self.g.gpu_lock.snapshot()}

    # ---- the system view
    def system(self):
        g = self.g
        snap = g.scheduler.snapshot()
        names = {}

        def label(uid):
            if uid not in names:
                row = self.site.user(uid)
                names[uid] = row['name'] if row else uid
            return names[uid]
        running = [{**r, 'owner': label(r['user'])} for r in snap['running']]
        queued = [{**r, 'owner': label(r['user'])} for r in snap['queued']]
        users_dir = g.data / 'users'
        sizes = {'site.db': self._size(g.data / 'site.db')}
        played = 0
        try:
            for entry in os.scandir(users_dir):
                played += self._size(Path(entry.path) / 'played.db')
        except OSError:
            pass
        sizes['all users played.db'] = played
        jobs = []
        for b in g.bundles.peek():
            for kind in b.kinds_running():
                jobs.append({'owner': label(b.uid), 'kind': kind})
        total = quota.tree_size(users_dir)
        return {'capacity': snap['capacity'], 'running': running, 'queued': queued, 'jobs': jobs, 'cpus': os.cpu_count(),
                'disk_free_bytes': quota.free_bytes(g.data), 'users_bytes': total, 'database_bytes': sizes,
                'uptime_seconds': round(time.time() - g.started), 'loaded_users': len(g.bundles.peek()),
                'vision_today': self.site.usage_totals()}

    @staticmethod
    def _size(path):
        try:
            return path.stat().st_size
        except OSError:
            return 0

    # ---- problem reports of every user
    def reports(self, offset):
        found = []
        users = self.g.data / 'users'
        try:
            entries = [e for e in os.scandir(users) if e.is_dir() and auth.USER_ID.fullmatch(e.name)]
        except OSError:
            entries = []
        for entry in entries:
            folder = Path(entry.path) / 'reports'
            if not folder.is_dir():
                continue
            owner = self.site.user(entry.name)
            for item in folder.iterdir():
                if REPORT_ID.fullmatch(item.name) and (item / 'report.json').is_file():
                    try:
                        report = json.loads((item / 'report.json').read_text(encoding='utf-8'))
                    except (OSError, ValueError):
                        continue
                    found.append({'user': entry.name, 'owner': owner['name'] if owner else '(deleted)', 'id': item.name,
                                  'received_at': report.get('received_at'), 'note': str(report.get('note', ''))[:200],
                                  'has_image': bool(report.get('image'))})
        found.sort(key=lambda r: r['id'], reverse=True)
        return found[offset:offset + 50]

    def report(self, data):
        uid, rid = data.get('user'), data.get('id')
        if type(uid) is not str or not auth.USER_ID.fullmatch(uid) or type(rid) is not str or not REPORT_ID.fullmatch(rid):
            raise ValueError('Unknown report')
        file = self.g.data / 'users' / uid / 'reports' / rid / 'report.json'
        if not file.is_file() or file.is_symlink():
            raise ValueError('Unknown report')
        return json.loads(file.read_text(encoding='utf-8'))
