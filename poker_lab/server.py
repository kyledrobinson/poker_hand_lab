"""Server mode: the request layer that puts accounts, per-user data and limits in front of the lab.

`web.py` builds the handler; with `--server` every request goes through `Guard`:

  * public routes are listed by name in `PUBLIC` (login pages, sign-up, the session probe, static scripts and styles);
  * every other route needs a session, and the page's own CSRF header on anything that changes state;
  * the session names a user, the user names a data root `<data>/users/<id>/`, and the lab objects `web.py` builds for
    a single folder are built once per user (`BundleCache`). Nothing in a request can name a path or another user;
  * limits (`quota.py`) are applied by route class before the route runs.

A route that does not exist yet needs no change here to be private and scoped: that is the default.
"""
from collections import OrderedDict
from datetime import date, datetime, timezone
from http.server import ThreadingHTTPServer
import hashlib
import html
import io
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import traceback
from urllib.parse import parse_qs, urlsplit
import zipfile

from . import activity, auth, feed, feedback, gpuqueue, livetables, quota, sendhand, siteactivity, siteapi, vision
from . import solveengine
from .quota import QuotaError

STATIC = Path(__file__).parent / 'static'
LOG = logging.getLogger('poker_lab.server')
CSP = "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' blob:; frame-ancestors 'none'"
SESSION_COOKIE, ANON_COOKIE = 'phl_session', 'phl_anon'
CSRF_HEADER = 'X-CSRF-Token'
MAX_CONNECTIONS = 200
SYNC_WAIT = 20.0                            # seconds a job request waits for a free CPU slot before it is told the server is busy
BODY_TIME = 30.0                            # seconds a body may take to arrive, plus one more per 64 KB
USER_ROOTS = 'users'

# ---------------------------------------------------------------- the route lists
# Public: reachable without a session. Everything else is private by default.
PUBLIC_PAGES = {'/login', '/signup', '/reset'}                       # all serve the sign-in page; its script picks the form
PUBLIC_API = {('GET', '/api/session'), ('POST', '/api/auth/login'), ('POST', '/api/auth/signup'), ('POST', '/api/auth/reset')}
PUBLIC_DOCS = {'/terms': 'terms.md', '/privacy': 'privacy.md'}      # served only when the owner put the file in the data dir
USER_PAGES = {'/', '/index.html'}
ADMIN_PAGES = {'/admin'}
STATIC_FILE = re.compile(r'/([a-z0-9_-]+)\.(js|css)')
SITE_PREFIXES = ('/api/auth/', '/api/account/', '/api/admin/')       # handled by siteapi, not by the lab

# CPU work, by route. 'job' routes hold a scheduler slot (one per user, a global cap, fair FIFO).
SYNC_JOBS = {'/api/river/solve': 'solve', '/api/plo/river': 'solve', '/api/concepts/simulate': 'simulate',
             '/api/train': 'train', '/api/match': 'simulate', '/api/tournament': 'simulate', '/api/ofc/deal': 'simulate', '/api/ofc/place': 'simulate'}      # the bot's turns
SYNC_JOBS['/api/tracker/variance/run'] = 'simulate'      # tournament variance (tvariance.py): a seeded simulation of about a second
SYNC_JOBS['/api/tracker/roi'] = 'simulate'               # ROI tables with a seeded bootstrap (troi.py)
SYNC_JOBS['/api/tracker/tourneys/find'] = 'simulate'     # reads every imported tournament hand (tourneyimport.py)
BG_JOBS = {'/api/turn/start': 'turn', '/api/generator/start': 'generator', '/api/import/preview': 'import',
           '/api/import/start': 'import', '/api/import/bulk-start': 'import', '/api/played/reevaluate': 'reevaluate', '/api/played/compress': 'compress',
           '/api/winrate/start': 'winrate'}
SOLVE_QUEUE = {'/api/solve/start', '/api/solve/resume', '/api/solve/batch-start', '/api/solve/lock-start',
               '/api/solve/resolve-start', '/api/solve/size-search', '/api/solve/switch'}   # their own queue; the worker takes a slot per solve
WORKER_PREFIX = '/api/worker/'                                       # the graphics card worker: a bearer token, no session, no cookies (gpuqueue.py)
WORKER_ROUTES = ('claim', 'progress', 'complete', 'fail', 'release')

# What an account can still do when it is read-only (access ended) or out of storage: look, download, stop, delete.
READ_OK = frozenset('''
/api/played/list /api/played/session /api/played/stats /api/played/open /api/played/cards /api/played/versions /api/played/changes /api/played/job
/api/played/storage /api/played/audit /api/played/exports
/api/hands/open /api/hands/replay /api/hands/leaks
/api/charts/list /api/charts/open /api/charts/template /api/charts/lookup
/api/concepts/check /api/concepts/list /api/concepts/open /api/concepts/rules /api/concepts/export
/api/solve/list /api/solve/status /api/solve/overlay /api/solve/node /api/solve/active /api/solve/plan /api/solve/estimate
/api/solve/batch-plan /api/solve/stop /api/solve/compare /api/solve/compute /api/solve/gpu-status /api/solve/lock-draft
/api/solve/resolve-draft /api/solve/size-table /api/solve/compact-plan /api/solve/compact-status
/api/drills/catalog /api/drills/runs /api/drills/results /api/drills/stats /api/drills/deck
/api/goals/catalog /api/goals/list /api/goals/summary /api/goals/data /api/goals/review
/api/readquiz/question /api/readquiz/summary /api/review/session /api/review/today /api/journal/list /api/journal/for-hand /api/journal/tags /api/journal/summary /api/tracker/events /api/tracker/list /api/tracker/figures /api/tracker/export /api/tracker/import-preview /api/tracker/summary /api/tracker/roi /api/tracker/tourneys/find /api/tracker/tourneys/result /api/tracker/variance/run /api/tracker/variance/defaults /api/tracker/variance/prefill /api/tracker/variance/load /api/activity/status /api/hud/summary /api/hud/chip /api/hud/rows /api/hud/site /api/hud/worth /api/hud/cockpit
/api/coach/findings /api/coach/walk /api/coach/worth /api/coach/status /api/coach/preview /api/coach/note
/api/import/info /api/import/bulk-info /api/import/reports /api/import/report /api/import/text /api/import/job /api/import/skipped
/api/players/status /api/players/list /api/players/player /api/players/head-to-head /api/players/card /api/players/style-bot /api/players/leaderboard
/api/players/csv /api/players/pick /api/players/shown-range
/api/leakreport/report /api/leakreport/equity
/api/winrate/summary /api/winrate/graph /api/winrate/hands /api/winrate/status /api/winrate/job /api/winrate/range /api/winrate/strength /api/winrate/cancel /api/winrate/cuts /api/winrate/walk /api/winrate/views
/api/turn/status /api/turn/result /api/turn/stop /api/turn/estimate
/api/generator/options /api/generator/runs /api/generator/status /api/generator/result /api/generator/rank /api/generator/stop
/api/interview/questions /api/interview/resolve /api/rabbit/offers /api/rabbit/stored
/api/mixes/list /api/mixes/open /api/mixes/export /api/mixes/games /api/mixes/check
/api/tourney/preview /api/tourney/mymixes /api/tourney/picks /api/tourney/mix /api/tourney/list /api/tourney/results /api/tourney/history /api/icm/calc /api/icm/pushfold /api/icm/presets
/api/pushfold /api/ranges/parse /api/ranges/equity /api/beats /api/omaha/equity /api/plo/range /api/plo/games /api/plo/saved /api/rules/validate /api/replay /api/policy
/api/pfring/solve /api/pfring/info /api/pftrainer/setup /api/pftrainer/try /api/pftrainer/results /api/pftrainer/runs
/api/equitydrill/setup /api/equitydrill/results /api/equitydrill/runs /api/equitydrill/summary
/api/studtrainer/setup /api/studtrainer/results /api/studtrainer/runs /api/studtrainer/summary
/api/discardtrainer/setup /api/discardtrainer/results /api/discardtrainer/runs /api/discardtrainer/summary
/api/ofc/list /api/ofc/replay /api/ofc/summary
/api/sessionplan/plan
/api/omaharange/info /api/omaharange/parse /api/omaharange/hands /api/omaharange/toggle /api/omaharange/filters /api/omaharange/river
/api/omahacharts/catalog /api/omahacharts/list /api/omahacharts/open /api/omahacharts/analyse /api/omahacharts/export
'''.split())
# Allowed when storage is full (and not when read-only): ways to free space.
FREE_OK = frozenset(['/api/played/delete', '/api/played/delete-solver-states', '/api/solve/delete', '/api/plo/saved-delete', '/api/import/forget-text', '/api/ofc/delete'])
UPLOADS = {'/api/hands/photo', '/api/hands/read-photo', '/api/import/upload'}
# The lab reports "that id is not there" as a plain ValueError (HTTP 400 in local mode). In server mode a missing or foreign
# id is a 404, the same answer for an id that never existed and one that belongs to somebody else.
NOT_FOUND = re.compile(r'(?i)\b(unknown (session|hand|job|solve|run|import|set|concept|report|export|policy|experiment|chart|table|goal|player|mix)|no longer|'
                       r'not found|does not exist|no such|not available|is not a (solve|set|session)|was not found)\b')


def configure_logging(data_dir):
    """Server log: one line per request (no query strings, bodies, cookies or headers) and any unexpected error, in
    `<data>/logs/server.log` (rotated) and on the terminal."""
    from logging.handlers import RotatingFileHandler
    folder = Path(data_dir) / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter('%(asctime)s %(levelname)s %(message)s')
    LOG.setLevel(logging.INFO)
    LOG.propagate = False
    for handler in (RotatingFileHandler(folder / 'server.log', maxBytes=5_000_000, backupCount=5, encoding='utf-8'), logging.StreamHandler()):
        handler.setFormatter(fmt)
        LOG.addHandler(handler)


def _values(table):
    for _ in range(5):
        try:
            return list(table.values())
        except RuntimeError:
            continue
    return []


# ---------------------------------------------------------------- one user's services
class Bundle:
    """The lab objects of one user, plus what the server needs to know about them."""

    def __init__(self, uid, root, lab, turn_jobs):
        self.uid, self.root, self.lab, self.turn_jobs = uid, root, lab, turn_jobs
        self.touched = time.monotonic()

    def release_clocks(self):
        """Stop this user's chess-clock timers (logout, expiry, shutdown): their tables are left as they are, nothing keeps running."""
        from . import ringplay
        ringplay.close_timers(self.lab)

    def running(self, kind):
        lab = self.lab
        if kind == 'turn':
            return any(j.status == 'running' for j in _values(self.turn_jobs.jobs))
        if kind == 'generator':
            return lab.generator is not None and any(getattr(j, 'status', None) == 'running' for j in _values(lab.generator.jobs))
        if kind == 'import':
            return lab.imports is not None and any(j.get('state') == 'running' for j in _values(lab.imports.jobs))
        if kind == 'reevaluate':
            return lab.eval_jobs is not None and any(j.get('state') == 'running' for j in _values(lab.eval_jobs.jobs))
        if kind == 'winrate':
            return lab.winrate is not None and lab.winrate.running_job() is not None
        if kind == 'compress':
            return lab.compressor is not None and lab.compressor.running()
        if kind == 'solve':
            return lab.solves is not None and any(j.status in ('queued', 'running') for j in _values(lab.solves.jobs))
        return False

    def busy(self):
        return any(self.running(k) for k in ('turn', 'generator', 'import', 'reevaluate', 'compress', 'solve', 'winrate'))

    def kinds_running(self):
        return [k for k in ('solve', 'turn', 'generator', 'import', 'reevaluate', 'compress', 'winrate') if self.running(k)]

    def stop(self, kind):
        lab = self.lab
        if kind == 'turn':
            for j in _values(self.turn_jobs.jobs):
                if j.status == 'running':
                    j.stopping = True
                    j.stop.set()
        elif kind == 'generator' and lab.generator is not None:
            for j in _values(lab.generator.jobs):
                if getattr(j, 'status', None) == 'running':
                    j.stop.set()
        elif kind == 'solve' and lab.solves is not None:
            for j in _values(lab.solves.jobs):
                if j.status in ('queued', 'running'):
                    j.stop.set()
        elif kind == 'winrate' and lab.winrate is not None:
            lab.winrate.cancel()                                        # the Win rate jobs keep what they wrote and carry on when started again

    def shutdown(self, timeout=20.0):
        """Ask running work to stop and write its checkpoint. Solves still running are marked interrupted (resumable)."""
        self.release_clocks()
        solves = lab_solves = self.lab.solves
        live = []
        if lab_solves is not None:
            with lab_solves.lock:
                live = [j for j in _values(lab_solves.jobs) if j.status in ('queued', 'running')]
                lab_solves.queue.clear()
        for kind in ('turn', 'generator', 'solve', 'winrate'):
            self.stop(kind)
        end = time.monotonic() + timeout
        worker = solves.worker if solves is not None else None
        if worker is not None:
            worker.join(max(0.1, end - time.monotonic()))
        for j in live:
            try:
                solves._set(j.id, status='interrupted', stop_reason='interrupted',
                            note='Interrupted when the server shut down. Resume continues from the last saved state.')
            except Exception:
                pass


class BundleCache:
    """Per-user lab objects. Idle ones are dropped past `soft` entries; one with running work is never dropped."""

    def __init__(self, factory, data_dir, soft=64, hard=256, idle=300.0):
        self.factory, self.data, self.soft, self.hard, self.idle = factory, Path(data_dir), soft, hard, idle
        self.items = OrderedDict()
        self.lock = threading.RLock()
        self.hooks = []                       # called with each new bundle (the server attaches its solve gate here)

    def root_of(self, uid):
        if not auth.USER_ID.fullmatch(uid):
            raise ValueError('Unknown account')
        return self.data / USER_ROOTS / uid

    def get(self, uid):
        with self.lock:
            bundle = self.items.get(uid)
            if bundle is None:
                root = self.root_of(uid)
                root.mkdir(parents=True, exist_ok=True)
                lab, turn_jobs = self.factory(str(root))
                lab.pause_allowed = False             # a shared server: the clocks run, nobody can pause to think
                lab.machine_dir, lab.shared = self.data, True         # the site's computer is measured once, in the site's folder (tourneycalib.py)
                bundle = Bundle(uid, root, lab, turn_jobs)
                for hook in self.hooks:
                    hook(bundle)
                self.items[uid] = bundle
                self.trim()
            else:
                self.items.move_to_end(uid)
            bundle.touched = time.monotonic()
            return bundle

    def trim(self):
        now = time.monotonic()
        for uid in list(self.items):
            if len(self.items) <= self.soft:
                return
            b = self.items[uid]
            if not b.busy() and now - b.touched > self.idle:
                b.release_clocks()
                del self.items[uid]
        while len(self.items) > self.hard:
            victim = next((u for u, b in self.items.items() if not b.busy()), None)
            if victim is None:
                return
            self.items[victim].release_clocks()
            del self.items[victim]

    def drop(self, uid, timeout=20.0):
        """Stop a user's work and forget the bundle (before deleting their data)."""
        with self.lock:
            bundle = self.items.pop(uid, None)
        if bundle is not None:
            bundle.shutdown(timeout)
        return bundle

    def shutdown(self, timeout=20.0):
        with self.lock:
            bundles = list(self.items.values())
            self.items.clear()
        for b in bundles:
            b.shutdown(timeout)

    def release_clocks(self, uid):
        """A user logged out (or their session expired): cancel the clock timers of their tables."""
        with self.lock:
            bundle = self.items.get(uid)
        if bundle is not None:
            bundle.release_clocks()

    def peek(self):
        with self.lock:
            return list(self.items.values())


# ---------------------------------------------------------------- a request
class Ctx:
    """What the guard learned about one request."""
    rid = ''
    ip = ''
    https = False
    host = ''
    token = None            # the raw session cookie value (never logged)
    anon = None
    session = None
    user = None             # {'id', 'name', 'email', 'plan', 'admin', 'readonly', 'limits', 'entitlement'}
    status = 0
    agent = ''
    csrf = ''
    set_cookies = ()

    @property
    def lab(self):
        return self.bundle.lab

    @property
    def turn_jobs(self):
        return self.bundle.turn_jobs

    bundle = None


class Gate:
    """A CPU slot held for the length of a request (or, for a background job, until the job ends)."""

    def __init__(self, ticket, kind, background, max_seconds):
        self.ticket, self.kind, self.background, self.max_seconds = ticket, kind, background, max_seconds


def scrub_strings(value, patterns):
    """Replace every absolute data path in a JSON-able value with its relative form (or nothing)."""
    if isinstance(value, str):
        for old, new in patterns:
            if old in value:
                value = value.replace(old, new)
        return value
    if isinstance(value, dict):
        return {(scrub_strings(k, patterns) if isinstance(k, str) else k): scrub_strings(v, patterns) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [scrub_strings(v, patterns) for v in value]
    return value


class Guard:
    def __init__(self, data_dir, lab_factory, trust_proxy=False, site=None, vision_transport=None, capacity=None,
                 scrypt_params=None, soft_bundles=64, tables_thread=True):
        self.data = Path(data_dir).resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / USER_ROOTS).mkdir(exist_ok=True)
        self.site = site or auth.SiteDB(self.data, scrypt_params)
        self._env_only = vision.ENV_ONLY
        vision.ENV_ONLY = True                          # the API key comes only from the environment in server mode
        self.trust_proxy = bool(trust_proxy)
        self.vision_transport = vision_transport
        self.share_opener = None                        # tests inject vision.fetch_share's opener here; None is the real one
        self.scheduler = quota.Scheduler(capacity)
        self.gpu_lock = quota.GpuLock()                     # the card runs one solve at a time across all users
        self.gpu = gpuqueue.GpuQueue(self.site)             # the line for the worker on another computer (tests replace its clock)
        self.worker_addr = quota.Backoff(free=5)            # wrong or missing worker tokens, by address (its own, so a bad worker cannot lock anyone out of sign-in)
        self.bundles = BundleCache(lab_factory, self.data, soft=soft_bundles)
        self.bundles.hooks.append(self.attach_gate)
        self.bundles.hooks.append(self.attach_activity)
        self.storage = quota.StorageMeter()
        self.addr_bucket = quota.TokenBucket(rate=30.0, burst=300)
        self.user_bucket = quota.TokenBucket(rate=5.0, burst=100)
        self.auth_bucket = quota.TokenBucket(rate=0.5, burst=12)               # sign-in / sign-up attempts per address
        self.login_addr = quota.Backoff(free=10)
        self.login_acct = quota.Backoff(free=5)
        self.signup_addr = quota.Backoff(free=6)
        self.watch = {}                                                        # ticket id -> (ticket, bundle, kind, started, max_seconds, uid)
        self.watch_lock = threading.Lock()
        self.stopping = threading.Event()
        self.api = siteapi.SiteAPI(self)
        self.feed = feed.FeedService(self)
        self.feedback = feedback.FeedbackService(self)                          # the welcome, thoughts, prompts and "What's new" (feedback.py)
        self.sendhand = sendhand.SendHandService(self)                          # a hand sent from one account to another (sendhand.py)
        self.tables = livetables.TableService(self, thread=tables_thread)       # private tables: people play each other with play chips (livetables.py)
        self.watcher = threading.Thread(target=self.watch_loop, daemon=True)
        self.watcher.start()
        self.started = time.time()
        self.clock = lambda: datetime.now(timezone.utc)                       # the site's day for the activity counters (tests replace it)
        self.patterns = [(str(self.data), '.'), (self.data.as_posix(), '.'), (str(self.data).replace('\\', '\\\\'), '.')]

    # ---- plumbing the handler uses
    def client_ip(self, h):
        peer = h.client_address[0] if h.client_address else ''
        if self.trust_proxy:
            forwarded = h.headers.get('X-Forwarded-For', '')
            last = forwarded.split(',')[-1].strip() if forwarded else ''
            if last and re.fullmatch(r'[0-9a-fA-F:.]{2,45}', last):
                return last
        return peer

    def is_https(self, h):
        return self.trust_proxy and h.headers.get('X-Forwarded-Proto', '').split(',')[-1].strip().lower() == 'https'

    def host_of(self, h):
        if self.trust_proxy and h.headers.get('X-Forwarded-Host'):
            return h.headers.get('X-Forwarded-Host').split(',')[-1].strip().lower()
        return (h.headers.get('Host') or '').strip().lower()

    @staticmethod
    def cookies(h):
        out = {}
        for part in (h.headers.get('Cookie') or '').split(';'):
            if '=' in part:
                k, v = part.split('=', 1)
                out.setdefault(k.strip(), v.strip())
        return out

    def cookie_name(self, base, https):
        return '__Host-' + base if https else base

    def make_cookie(self, base, value, https, max_age):
        name = self.cookie_name(base, https)
        parts = [f'{name}={value}', 'Path=/', 'HttpOnly', 'SameSite=Lax', f'Max-Age={max_age}']
        if https:
            parts.append('Secure')
        return '; '.join(parts)

    def clear_cookie(self, base, https):
        return self.make_cookie(base, '', https, 0).replace('Max-Age=0', 'Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT')

    def start_response(self, h, status, length, mime, headers=(), static=False):
        """Status line and every header of a response in server mode."""
        ctx = getattr(h, 'ctx', None)
        ctx and setattr(ctx, 'status', status)
        h.send_response(status)
        h.send_header('Content-Type', mime)
        h.send_header('Content-Length', str(length))
        extra = dict((k.lower(), v) for k, v in headers)
        h.send_header('Cache-Control', extra.pop('cache-control', 'public, max-age=60, must-revalidate' if static else 'no-store'))
        h.send_header('X-Content-Type-Options', 'nosniff')
        h.send_header('Referrer-Policy', 'no-referrer')
        h.send_header('X-Frame-Options', 'DENY')
        h.send_header('Cross-Origin-Opener-Policy', 'same-origin')
        h.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        h.send_header('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')
        h.send_header('Content-Security-Policy', CSP)
        if ctx is not None and ctx.https:
            h.send_header('Strict-Transport-Security', 'max-age=31536000')
        if ctx is not None and ctx.rid:
            h.send_header('X-Request-Id', ctx.rid)
        for key, value in headers:
            if key.lower() != 'cache-control':
                h.send_header(key, value)
        for cookie in (ctx.set_cookies if ctx is not None else ()):
            h.send_header('Set-Cookie', cookie)
        h.end_headers()

    def access_log(self, h, status):
        ctx = getattr(h, 'ctx', None)
        if ctx is None:
            return
        path = urlsplit(h.path).path
        LOG.info('%s %s %s %s %s user=%s', ctx.rid, ctx.ip, h.command, path[:200], status, (ctx.user or {}).get('id', '-'))

    # ---- scrubbing
    def patterns_for(self, ctx):
        if ctx is not None and ctx.bundle is not None:
            root = ctx.bundle.root
            mine = [(str(root) + os.sep, ''), (root.as_posix() + '/', ''), (str(root).replace('\\', '\\\\') + '\\\\', ''),
                    (str(root), '.'), (root.as_posix(), '.')]
            return mine + self.patterns
        return self.patterns

    def clean(self, ctx, value):
        return scrub_strings(value, self.patterns_for(ctx))

    # ---- errors
    def refuse(self, h, status, message, retry_after=None, code=None, extra=None):
        ctx = getattr(h, 'ctx', None)
        body = {'error': message}
        if code:
            body['code'] = code
        if ctx is not None and status >= 500:
            body['request_id'] = ctx.rid
        if extra:
            body.update(extra)
        headers = (('Retry-After', str(int(retry_after))),) if retry_after else ()
        h.send(status, body, headers=headers)
        return None

    def internal_error(self, h, exc):
        ctx = getattr(h, 'ctx', None)
        LOG.error('%s unhandled %s: %s', ctx.rid if ctx else '-', type(exc).__name__, ''.join(traceback.format_exception(exc))[-1500:])
        return self.refuse(h, 500, f'Something went wrong on the server. If it keeps happening, tell the site owner this reference: {ctx.rid if ctx else "-"}.')

    # ---- entering a request
    def enter(self, h, method):
        """Authenticate and rate-limit. Returns a Ctx, or None after answering the request itself."""
        ctx = Ctx()
        ctx.rid = secrets.token_hex(5)
        h.ctx = ctx
        ctx.ip, ctx.https, ctx.host = self.client_ip(h), self.is_https(h), self.host_of(h)
        ctx.agent = (h.headers.get('User-Agent') or '')[:120]
        path = urlsplit(h.path).path
        static = method == 'GET' and STATIC_FILE.fullmatch(path) is not None
        if not self.addr_bucket.take(ctx.ip, 0.2 if static else 1.0):
            return self.refuse(h, 429, 'Too many requests from this address. Slow down a little.', retry_after=5, code='rate')
        public_api = (method, path) in PUBLIC_API
        # who is this
        cookies = self.cookies(h)
        ctx.token = cookies.get(self.cookie_name(SESSION_COOKIE, ctx.https)) or cookies.get(SESSION_COOKIE)
        ctx.anon = cookies.get(self.cookie_name(ANON_COOKIE, ctx.https)) or cookies.get(ANON_COOKIE)
        session = self.site.lookup_session(ctx.token) if ctx.token else None
        if session is not None:
            ctx.session = session
            ctx.csrf = auth.SiteDB.csrf_for(ctx.token)
            ctx.user = self.load_user(session['user_id'], session)
        if method == 'POST':
            blocked = self.check_post_origin(h, ctx)
            if blocked:
                return self.refuse(h, 403, blocked, code='csrf')
            if public_api:
                given = h.headers.get(CSRF_HEADER, '')
                signed_in_ok = ctx.user is not None and given and auth.hmac.compare_digest(given, ctx.csrf)
                if not (signed_in_ok or self.anon_ok(h, ctx)):
                    return self.refuse(h, 403, 'This page has expired. Reload it and try again.', code='csrf')
            else:
                if ctx.user is None:
                    return self.refuse(h, 401, 'Please sign in.', code='auth')
                given = h.headers.get(CSRF_HEADER, '')
                if not given or not auth.hmac.compare_digest(given, ctx.csrf):
                    return self.refuse(h, 403, 'This page has expired. Reload it and try again.', code='csrf')
        elif method == 'GET':
            pass
        if ctx.user is not None:
            limits = ctx.user['limits']
            rpm = limits['requests_per_minute']
            if not static and not self.user_bucket.take(ctx.user['id'], 1.0, rate=rpm / 60.0, burst=max(60, rpm // 3)):
                return self.refuse(h, 429, 'You are sending requests too fast. Wait a moment.', retry_after=3, code='rate')
        return ctx

    def check_post_origin(self, h, ctx):
        """None when the request came from this site's own pages, else the reason."""
        origin = h.headers.get('Origin')
        site = h.headers.get('Sec-Fetch-Site')
        if site is not None and site not in ('same-origin', 'none'):
            return 'Cross-site requests are not allowed.'
        if origin is not None:
            if origin == 'null':
                return 'Cross-site requests are not allowed.'
            parsed = urlsplit(origin)
            if not parsed.netloc or parsed.netloc.lower() != ctx.host:
                return 'Cross-site requests are not allowed.'
        return None

    def anon_ok(self, h, ctx):
        """Sign-in, sign-up and reset carry a token tied to the visitor's anonymous cookie (handed out by /api/session)."""
        given = h.headers.get(CSRF_HEADER, '')
        if not ctx.anon or not given:
            return False
        return auth.hmac.compare_digest(given, self.site.anon_csrf(ctx.anon))

    # ---- the user of a request
    def load_user(self, user_id, session=None):
        row = self.site.user(user_id)
        if row is None or row['disabled']:
            return None
        ent = self.site.entitlement(user_id)
        plan = ent['plan'] if ent else 'tester'
        expired = ent is None or ent['expired']
        return {'id': user_id, 'name': row['name'], 'email': row['email'], 'plan': plan, 'entitlement': ent,
                'admin': plan == 'admin' and not expired, 'readonly': expired, 'limits': self.site.plan_limits(plan)}

    def attach_gate(self, bundle):
        lab = bundle.lab
        if getattr(lab, 'solves', None) is not None:
            lab.solves.gate = quota.SolveGate(self.scheduler, bundle.uid, lambda uid, s: self.site.add_cpu(uid, s))
            lab.solves.gpu_gate = quota.GpuGate(self.gpu_lock, bundle.uid, lambda uid, s: self.site.add_gpu(uid, s))
            lab.solves.selftest_dir = self.data                  # the card belongs to the server, so one self-test for everyone
            lab.solves.policy = lambda uid=bundle.uid: self.compute_policy(uid)
            remote = lab.solves.remote = gpuqueue.AccountQueue(self, bundle.uid)
            lab.solves.events = lambda event, ident, engine, street, wait, run, q=remote: q.event(ident, engine, street, event, wait, run)

    def attach_activity(self, bundle):
        """Each stored hand, tournament, solve, drill answer and beat of this account also raises the site's daily counters (siteactivity.py), so the site
        panel never has to open an account's database."""
        history, uid, site = getattr(bundle.lab, 'history', None), bundle.uid, self.site
        if history is None:
            return

        def count(key, day, game, n):
            try:
                site.add_activity(uid, day, key, n)
                if key == 'hands' and game:
                    site.add_activity(uid, day, 'hands:' + game, n)
                if key == 'hands':
                    self.feed.consider_later(uid, bundle)
            except (ValueError, sqlite3.Error) as exc:
                LOG.warning('activity counter %s', type(exc).__name__)
        history.listeners.append(count)

    def site_today(self):
        return date.fromisoformat(activity.local_day(self.clock())[0])

    def compute_policy(self, uid):
        """Which engine this user's solves use: the admin's setting; the GPU only when the plan allows it and today's GPU minutes remain."""
        user = self.load_user(uid)
        setting = self.site.get_setting('solver_engine', 'auto')
        dtype = self.site.get_setting('solver_dtype', '') or None
        lim = user['limits'] if user else {}
        used = self.site.usage_today(uid)['gpu_seconds'] if user else 0.0
        allow = bool(user) and not user['readonly'] and lim.get('may_use_gpu', 0) == 1 and used < lim.get('gpu_minutes_per_day', 0) * 60
        return {'setting': setting if setting in ('auto', 'python', 'numpy', 'gpu') else 'auto', 'dtype': dtype, 'allow_gpu': allow,
                'can_run_selftest': bool(user and user['admin'])}

    def session_payload(self, ctx):
        """What the page needs to draw itself: who, plan, limits, usage, notice. Nothing secret."""
        notice = self.site.get_setting('notice', '')
        links = {'terms': (self.data / 'terms.md').is_file(), 'privacy': (self.data / 'privacy.md').is_file()}
        out = {'mode': 'server', 'authenticated': ctx.user is not None, 'notice': notice, 'links': links}
        if ctx.user is None:
            out['csrf'] = self.site.anon_csrf(ctx.anon) if ctx.anon else ''
            return out
        u = ctx.user
        out['csrf'] = ctx.csrf
        ent = u['entitlement']
        out['user'] = {'name': u['name'], 'email': u['email'], 'plan': u['plan'], 'admin': u['admin'], 'readonly': u['readonly'],
                       'expires_at': ent['expires_at'] if ent else None}
        out['plan'] = {'key': u['plan'], 'name': next((p['name'] for p in self.site.plans() if p['key'] == u['plan']), u['plan'])}
        out['limits'] = u['limits']
        out['usage'] = self.usage(u)
        return out

    def usage(self, user):
        root = self.bundles.root_of(user['id'])
        used = self.storage.used(user['id'], root)
        today = self.site.usage_today(user['id'])
        reads_today, reads_month, _ = self.site.vision_counts(user['id'])
        lim = user['limits']
        return {'storage_bytes': used, 'storage_limit_bytes': lim['storage_mb'] * quota.MB,
                'cpu_seconds_today': round(today['cpu_seconds']), 'cpu_limit_seconds': lim['cpu_minutes_per_day'] * 60,
                'gpu_seconds_today': round(today['gpu_seconds']), 'gpu_limit_seconds': lim.get('gpu_minutes_per_day', 0) * 60,
                'may_use_gpu': lim.get('may_use_gpu', 0) == 1,
                'vision_today': reads_today, 'vision_month': reads_month,
                'vision_day_limit': lim['vision_per_day'], 'vision_month_limit': lim['vision_per_month']}

    # ---- GET
    def serve_get(self, h, lab_get):
        if urlsplit(h.path).path.startswith(WORKER_PREFIX):
            return self.serve_worker(h)
        ctx = self.enter(h, 'GET')
        if ctx is None:
            return
        try:
            self._get(h, ctx, lab_get)
        except QuotaError as exc:
            self.refuse(h, exc.status, exc.message, exc.retry_after, exc.code)
        except (ValueError, KeyError, TypeError) as exc:
            self.refuse(h, 400, str(self.clean(ctx, str(exc))))
        except Exception as exc:
            self.internal_error(h, exc)
        finally:
            self.access_log(h, ctx.status)

    def _get(self, h, ctx, lab_get):
        path = urlsplit(h.path).path
        if path == '/favicon.ico':
            return h.send(204, b'', 'image/x-icon')
        if path == '/api/session':
            if ctx.user is None and not ctx.anon:
                ctx.anon = secrets.token_hex(16)
                ctx.set_cookies = (self.make_cookie(ANON_COOKIE, ctx.anon, ctx.https, 86400),)
            return h.send(200, self.session_payload(ctx))
        if path in PUBLIC_PAGES:
            return self.page(h, 'login.html')
        if path in PUBLIC_DOCS:
            doc = self.data / PUBLIC_DOCS[path]
            if not doc.is_file():
                return h.send(404, {'error': 'Not found'})
            return h.send(200, doc.read_bytes(), 'text/plain; charset=utf-8', (('Cache-Control', 'no-cache'),))
        if path in USER_PAGES:
            return self.page(h, 'index.html' if ctx.user is not None else 'login.html',
                             live=ctx.user is not None and self.tables.in_live_hand(ctx.user['id']))
        if path == '/account':
            return self.page(h, 'account.html' if ctx.user is not None else 'login.html')
        if path in ADMIN_PAGES:
            if ctx.user is None:
                return self.page(h, 'login.html')
            if not ctx.user['admin']:
                return h.send(404, {'error': 'Not found'})
            return self.page(h, 'admin.html')
        m = STATIC_FILE.fullmatch(path)
        if m:
            name = m.group(1) + '.' + m.group(2)
            file = STATIC / name
            if not file.is_file():
                return h.send(404, {'error': 'Not found'})
            return self.static(h, file, 'text/javascript' if m.group(2) == 'js' else 'text/css')
        if path.startswith('/api/'):
            if ctx.user is None:
                return h.send(401, {'error': 'Please sign in.', 'code': 'auth'})
            if path.startswith(SITE_PREFIXES):
                return self.api.get(ctx, path, h, urlsplit(h.path).query)
            if path == '/api/tables/state':                        # a long-poll that waits without a CPU slot or any lock (livetables.py)
                return h.send(200, self.tables.state(ctx, parse_qs(urlsplit(h.path).query)))
            ctx.bundle = self.bundles.get(ctx.user['id'])
            if lab_get(h, ctx.lab, path, lambda result: self.shape(ctx, path, result)):
                return
        return h.send(404, {'error': 'Not found'})

    def page(self, h, name, live=False):
        body = (STATIC / name).read_bytes()
        if name == 'index.html':
            extra = ''
            if live:           # the page is being (re)loaded in the middle of a hand at a private table: app.js does not send the requests the server would refuse (tables.js lifts this once it knows the seat)
                extra = f' data-live-ok="{html.escape(livetables.live_ok_attribute())}" data-live-off="{html.escape(livetables.HELP_OFF)}"'
            body = body.replace(b'<html lang="en">', f'<html lang="en" data-mode="server"{extra}>'.encode('utf-8'), 1)
        return h.send(200, body, 'text/html; charset=utf-8', (('Cache-Control', 'no-cache'),))

    def static(self, h, file, mime):
        data = file.read_bytes()
        etag = '"' + hashlib.sha1(data).hexdigest()[:20] + '"'
        if h.headers.get('If-None-Match') == etag:
            return h.send(304, b'', mime + '; charset=utf-8', (('ETag', etag), ('Cache-Control', 'public, max-age=60, must-revalidate')))
        return h.send(200, data, mime + '; charset=utf-8', (('ETag', etag), ('Cache-Control', 'public, max-age=60, must-revalidate')))

    # ---- POST
    def serve_post(self, h, route_post):
        if urlsplit(h.path).path.startswith(WORKER_PREFIX):
            return self.serve_worker(h)
        ctx = self.enter(h, 'POST')
        if ctx is None:
            return
        gate = None
        try:
            path = urlsplit(h.path).path
            if path in UPLOADS and ctx.user is not None:
                if self.tables.in_live_hand(ctx.user['id']):             # an upload is an import or a photo reading: not on the live-hand allow-list
                    raise QuotaError(livetables.HELP_OFF, 403, code='live-table')
                return self._upload(h, ctx, path)
            if h.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                return self.refuse(h, 415, 'JSON requests only.')
            limits = ctx.user['limits'] if ctx.user else quota.DEFAULT_PLANS['tester']['limits']
            limit = 16384 if ((h.command, path) in PUBLIC_API) else quota.body_limit(path, limits)
            data = self.read_json(h, limit)
            if ctx.user is not None and self.tables.in_live_hand(ctx.user['id']) and livetables.live_help(path, data):
                # dealt into a hand at a private table that is not over: only the routes on livetables.LIVE_OK_* are open, everything else is refused
                raise QuotaError(livetables.HELP_OFF, 403, code='live-table')
            if path.startswith(SITE_PREFIXES):
                result = self.api.post(ctx, path, data, h)
                if result is None:
                    return
            elif path == '/api/hands/share-image':
                if ctx.user is None:
                    return self.refuse(h, 401, 'Please sign in.', code='auth')
                if ctx.user['readonly']:
                    raise QuotaError(self.read_only_message(ctx), 403, code='read-only')
                ctx.bundle = None
                got = self.share_image(ctx, data.get('url'))
                return h.send(200, got['image'], got['content_type'], vision.share_headers(got))
            elif path.startswith('/api/feed/'):
                if ctx.user is None:
                    return self.refuse(h, 401, 'Please sign in.', code='auth')
                result = self.feed.route(ctx, path[len('/api/feed/'):], data)
            elif path.startswith('/api/feedback/'):
                if ctx.user is None:
                    return self.refuse(h, 401, 'Please sign in.', code='auth')
                result = self.feedback.route(ctx, path[len('/api/feedback/'):], data)
            elif path.startswith('/api/sendhand/'):
                if ctx.user is None:
                    return self.refuse(h, 401, 'Please sign in.', code='auth')
                result = self.sendhand.route(ctx, path[len('/api/sendhand/'):], data)
            elif path.startswith('/api/tables/'):
                if ctx.user is None:
                    return self.refuse(h, 401, 'Please sign in.', code='auth')
                result = self.tables.route(ctx, path[len('/api/tables/'):], data)     # no CPU slot: a table's own lock is the only one taken
            elif path == '/api/hud/site':
                if ctx.user is None:
                    return self.refuse(h, 401, 'Please sign in.', code='auth')
                result = siteactivity.panel(self.site, self.site_today())          # the site's totals from site.db, never from an account's database
            else:
                if ctx.user is None:
                    return self.refuse(h, 401, 'Please sign in.', code='auth')
                ctx.bundle = self.bundles.get(ctx.user['id'])
                gate = self.admit(ctx, path, data)
                ok = False
                try:
                    result = (self.coach_write(ctx, data) if path == '/api/coach/write' and ctx.lab.coach is not None
                              else route_post(ctx.lab, ctx.turn_jobs, path, data))
                    ok = True
                finally:
                    self.finish(ctx, gate, ok)
                    gate = None
                result = self.shape(ctx, path, result)
            h.send(200, result)
        except QuotaError as exc:
            self.refuse(h, exc.status, exc.message, exc.retry_after, exc.code)
        except auth.AuthError as exc:
            self.refuse(h, exc.status, exc.message, exc.retry_after)
        except (ValueError, KeyError, TypeError) as exc:
            message = str(exc)
            self.refuse(h, 404 if NOT_FOUND.search(message) else 400, self.clean(ctx, message))
        except (OSError, sqlite3.Error) as exc:
            LOG.warning('%s storage error %s', ctx.rid, type(exc).__name__)
            self.refuse(h, 400, f'That could not be completed (reference {ctx.rid}).')
        except Exception as exc:
            self.internal_error(h, exc)
        finally:
            self.access_log(h, ctx.status)

    def read_json(self, h, limit):
        try:
            size = int(h.headers.get('Content-Length', '0'))
        except ValueError:
            raise ValueError('Invalid request size') from None
        if size <= 0:
            raise ValueError('Invalid request size')
        if size > limit:
            raise QuotaError(f'That request is too large ({max(1, limit // 1024)} KB at most for this action).', 413, code='size')
        raw = self.read_body(h, size)
        try:
            data = json.loads(raw)
        except (ValueError, RecursionError):
            raise ValueError('The request was not valid JSON') from None
        if type(data) is not dict:
            raise ValueError('Expected a JSON object')
        return data

    @staticmethod
    def read_body(h, size):
        """The body, read with a total deadline so a slow trickle cannot hold a worker."""
        deadline = time.monotonic() + BODY_TIME + size / 65536
        chunks, left = [], size
        previous = h.connection.gettimeout()
        try:
            while left > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError('The request took too long to arrive')
                h.connection.settimeout(max(0.05, min(remaining, 15.0)))
                try:
                    chunk = h.rfile.read(min(65536, left))
                except (socket.timeout, TimeoutError):
                    raise ValueError('The request took too long to arrive') from None
                if not chunk:
                    raise ValueError('The request ended early')
                chunks.append(chunk)
                left -= len(chunk)
        finally:
            try:
                h.connection.settimeout(previous)
            except OSError:
                pass
        return b''.join(chunks)

    # ---- raw uploads
    def _upload(self, h, ctx, path):
        limits = ctx.user['limits']
        if path == '/api/hands/read-photo':
            ctx.bundle = None
            size = int(h.headers.get('Content-Length', '0') or 0)
            tiled = h.headers.get('Content-Type', '').split(';')[0].strip() == 'application/json'      # an image cut into tiles by the page
            if not 0 < size <= (vision.MAX_JSON_BYTES if tiled else vision.MAX_BYTES):
                raise ValueError('The image is too large to be read automatically. Save a smaller copy and try again.' if tiled
                                 else 'To be read automatically a photo must be under 3.7 MB. Save a smaller copy and try again.')
            if ctx.user['readonly']:
                raise QuotaError(self.read_only_message(ctx), 403, code='read-only')
            body = self.read_body(h, size)
            if tiled:
                try:
                    data = json.loads(body)
                except (ValueError, RecursionError):
                    raise ValueError('The request was not valid JSON') from None
                if type(data) is not dict:
                    raise ValueError('Expected a JSON object')
                parts, hint = vision.parts_from_request(data)               # a malformed request is refused before it is counted
                return h.send(200, self.read_images(ctx, parts, hint))
            return h.send(200, self.read_photo(ctx, h.headers.get('Content-Type', ''), body))
        ctx.bundle = self.bundles.get(ctx.user['id'])
        lab = ctx.lab
        size = int(h.headers.get('Content-Length', '0') or 0)
        cap = quota.body_limit(path, limits)
        if path == '/api/import/upload':
            if not 0 < size <= cap:
                raise ValueError(f'At most {cap // quota.MB} MB of hand histories can be imported at once')
            if ctx.user['readonly']:
                raise QuotaError(self.read_only_message(ctx), 403, code='read-only')
            self.check_storage(ctx, path, fresh=True, extra=size * 2)
            body = self.read_body(h, size)
            from urllib.parse import parse_qs
            query = parse_qs(urlsplit(h.path).query)
            with lab.lock:
                imports = lab.imports
            imports.bulk_cap = cap
            import io
            return h.send(200, imports.accept_upload(query.get('batch', [''])[0] or None, query.get('name', [''])[0], size, io.BytesIO(body).read, cap))
        if not 0 < size <= cap:
            raise ValueError(f'Photos can be at most {cap // quota.MB} MB')
        if ctx.user['readonly']:
            raise QuotaError(self.read_only_message(ctx), 403, code='read-only')
        self.check_storage(ctx, path, fresh=True, extra=size)
        body = self.read_body(h, size)
        from urllib.parse import parse_qs
        with lab.lock:
            lab.library.save_photo(parse_qs(urlsplit(h.path).query).get('id', [''])[0], h.headers.get('Content-Type', ''), body)
        self.storage.forget(ctx.user['id'])
        return h.send(200, {'saved': True})

    # ---- photo reading with the site's key
    PRICE_PER_MILLION = (3_000_000, 15_000_000)      # micro-dollars per million input / output tokens: an estimate the admin can change

    def price(self):
        a = self.site.get_setting('vision_price_in_micro', None)
        b = self.site.get_setting('vision_price_out_micro', None)
        try:
            return int(a) if a is not None else self.PRICE_PER_MILLION[0], int(b) if b is not None else self.PRICE_PER_MILLION[1]
        except ValueError:
            return self.PRICE_PER_MILLION

    def vision_budget_micro(self):
        try:
            return int(float(self.site.get_setting('vision_budget_usd', quota.VISION_BUDGET_USD)) * 1_000_000)
        except ValueError:
            return int(quota.VISION_BUDGET_USD * 1_000_000)

    def vision_budget_state(self):
        budget, spent = self.vision_budget_micro(), self.site.vision_spend_micro()
        return {'budget_usd': budget / 1e6, 'spent_usd': round(spent / 1e6, 4), 'exhausted': spent >= budget}

    def global_vision_cap(self):
        try:
            return int(self.site.get_setting('vision_global_daily', quota.GLOBAL_VISION_PER_DAY))
        except ValueError:
            return quota.GLOBAL_VISION_PER_DAY

    def metered_read(self, ctx, work):
        """One attempt that uses the site's key or fetches for a photo reading: counted against the plan BEFORE it runs (same daily and monthly
        limits, site budget and safety limit), then logged in vision_log with its token counts and estimated cost whether or not it worked."""
        user, lim = ctx.user, ctx.user['limits']
        reason = self.site.reserve_vision(user['id'], lim['vision_per_day'], lim['vision_per_month'], self.global_vision_cap(),
                                          self.vision_budget_micro())
        if reason:
            raise QuotaError(reason, 403, code='vision')
        if not vision.api_key():
            self.site.vision_cost(user['id'], 0, 0, 0, False)
            raise ValueError('Photo reading is not set up on this site. The site owner has not added an API key.')
        ok, usage = False, {}
        try:
            result = work()
            usage = (result.get('usage') if isinstance(result, dict) else None) or {}
            ok = True
        finally:
            tin, tout = int(usage.get('input_tokens', 0) or 0), int(usage.get('output_tokens', 0) or 0)
            price_in, price_out = self.price()
            self.site.vision_cost(user['id'], tin, tout, tin * price_in // 1_000_000 + tout * price_out // 1_000_000, ok)
        return result

    def read_photo(self, ctx, content_type, body):
        result = self.metered_read(ctx, lambda: vision.read_photo(content_type, body, transport=self.vision_transport))
        result.pop('usage', None)                     # token counts stay on the server
        return result

    def read_images(self, ctx, parts, hint):
        result = self.metered_read(ctx, lambda: vision.read_images(parts, hint, transport=self.vision_transport))
        result.pop('usage', None)
        return result

    def share_image(self, ctx, url):
        """The image behind a GGPoker share link. It counts as one photo reading attempt (and is logged, with no tokens), so the route cannot be
        used as an open fetcher: the address rules are in vision.fetch_share, and the signed-in person's allowance bounds how often it runs."""
        return self.metered_read(ctx, lambda: vision.fetch_share(url, opener=self.share_opener))

    def coach_write(self, ctx, data):
        """The coach's optional Claude write-up. It counts as one reading of the plan's Claude allowance (the same daily and monthly limits, the same site
        budget and safety limit as photo reading, logged with the same cost estimate) and uses the site's key; only the previewed findings are sent."""
        user, lim = ctx.user, ctx.user['limits']
        site = self

        class Gate:
            def before(self):
                reason = site.site.reserve_vision(user['id'], lim['vision_per_day'], lim['vision_per_month'], site.global_vision_cap(), site.vision_budget_micro())
                if reason:
                    raise QuotaError(reason.replace('Photo reading', 'The Claude write-up').replace('photo readings', 'Claude readings (photo readings and write-ups)'), 403, code='vision')

            def after(self, usage, ok):
                tin, tout = int(usage.get('input_tokens', 0) or 0), int(usage.get('output_tokens', 0) or 0)
                price_in, price_out = site.price()
                site.site.vision_cost(user['id'], tin, tout, tin * price_in // 1_000_000 + tout * price_out // 1_000_000, ok)
        result = ctx.lab.coach.write(data, transport=self.vision_transport, gate=Gate())
        result.pop('usage_seen', None)
        return result

    # ---- limits before a route runs
    def read_only_message(self, ctx):
        return ('Your access has ended, so this account is read-only: you can look at and download your data, '
                'but not run jobs, play new hands or save anything. Ask the site owner about renewing.')

    def check_storage(self, ctx, path, fresh=False, extra=0):
        lim = ctx.user['limits']['storage_mb'] * quota.MB
        used = self.storage.used(ctx.user['id'], ctx.bundle.root if ctx.bundle else self.bundles.root_of(ctx.user['id']), fresh=fresh)
        if used + extra > lim:
            raise QuotaError(f'Your storage is full ({used // quota.MB} MB of {lim // quota.MB} MB used). '
                             'Delete some hands, solves or exports to free space, or download your data first.', 413, code='storage')

    def admit(self, ctx, path, data):
        """Apply the plan's limits to one lab route. Returns a Gate (a held CPU slot) or None. May change `data`
        (job time and workers are clamped to the plan)."""
        user, lim = ctx.user, ctx.user['limits']
        if path == '/api/tourney/calibrate':
            data['_admin'] = bool(user['admin'])         # always set here, never taken from the page: only the administrator measures the site's computer
        if path == '/api/import/folder' or (path in ('/api/import/preview', '/api/import/start') and data.get('folder') not in (None, '')):
            raise QuotaError('Reading a folder on the server is turned off on this site. Paste the text, or choose the files in your browser.',
                             403, code='disabled')
        if path.startswith('/api/') and path not in READ_OK:
            if user['readonly']:
                raise QuotaError(self.read_only_message(ctx), 403, code='read-only')
            if path not in FREE_OK:
                self.check_storage(ctx, path, fresh=path in ('/api/report', '/api/played/export', '/api/hands/save-read') or path.startswith('/api/import/'))
        kind = SYNC_JOBS.get(path) or BG_JOBS.get(path)
        if path in SOLVE_QUEUE:
            card = path in ('/api/solve/start', '/api/solve/resume') and data.get('where') == 'card'
            if not card:
                self.cpu_budget(user)                          # refuses when today's CPU minutes are gone (a card solve uses card minutes, checked in clamp_solve)
            self.clamp_solve(ctx, path, data, card)
            return None
        if path in ('/api/turn/start', '/api/turn/estimate'):
            self.clamp_turn(ctx, path, data)
        if path == '/api/tourney/start':
            self.clamp_tourney(ctx, data)
        if kind is None:
            return None
        remaining = self.cpu_budget(user)
        max_seconds = min(lim['max_job_minutes'] * 60, remaining)
        if path == '/api/generator/start':
            if max_seconds < 30:
                raise QuotaError('Not enough CPU time is left today for a generator run (it needs at least 30 seconds).', 429, code='cpu-day')
            wanted = data.get('budget_seconds', 300)
            if type(wanted) is int and wanted > max_seconds:
                data['budget_seconds'] = int(max_seconds)
        self.reap(user['id'])
        ticket = self.scheduler.acquire(user['id'], kind, wait=SYNC_WAIT, exclusive=True)
        return Gate(ticket, kind, path in BG_JOBS, max_seconds)

    def reap(self, uid):
        """Give back the slot of a background job that has just ended, without waiting for the watcher's next look."""
        with self.watch_lock:
            entries = [(k, v) for k, v in self.watch.items() if v[5] == uid]
        for key, (ticket, bundle, kind, started, max_seconds, _) in entries:
            if not bundle.running(kind):
                with self.watch_lock:
                    gone = self.watch.pop(key, None)
                if gone is not None:
                    self.release(ticket, uid)

    def cpu_budget(self, user):
        """Seconds of CPU time left today; QuotaError when none."""
        left = user['limits']['cpu_minutes_per_day'] * 60 - self.site.usage_today(user['id'])['cpu_seconds']
        if left < 10:
            raise QuotaError(f'You have used your {user["limits"]["cpu_minutes_per_day"]} CPU minutes for today (UTC). '
                             'Jobs can run again tomorrow, or ask the site owner for a larger allowance.', 429, code='cpu-day')
        return left

    def gpu_budget(self, user):
        """Seconds of graphics card time left today for a plan that has the card; QuotaError when it does not or none is left."""
        lim = user['limits']
        if lim.get('may_use_gpu', 0) != 1:
            raise QuotaError('Your plan does not include the graphics card queue. Use the processor, or ask the site owner.', 403, code='no-card')
        left = lim.get('gpu_minutes_per_day', 0) * 60 - self.site.usage_today(user['id'])['gpu_seconds']
        if left < 10:
            raise QuotaError(f'You have used your {lim.get("gpu_minutes_per_day", 0)} graphics card minutes for today (UTC). '
                             'Use the processor, or try again tomorrow.', 429, code='gpu-day')
        return left

    def clamp_solve(self, ctx, path, data, card=False):
        lim = ctx.user['limits']
        limit_seconds = min(lim['max_job_minutes'] * 60, self.gpu_budget(ctx.user) if card else self.cpu_budget(ctx.user))
        budget = data.get('budget')
        if budget is None or (type(budget) in (int, float) and not isinstance(budget, bool) and budget > limit_seconds):
            data['budget'] = limit_seconds
        lab = ctx.lab
        if path in ('/api/solve/start', '/api/solve/lock-start', '/api/solve/resolve-start', '/api/solve/size-search') and lab.solves is not None:
            live = len(lab.solves.active()['active'])
            more = len(data.get('size_list') or []) if path == '/api/solve/size-search' and isinstance(data.get('size_list'), list) else 1
            if live + more - 1 >= lim['max_queued_solves']:
                raise QuotaError(f'You already have {live} solves running or waiting (your plan allows {lim["max_queued_solves"]}). '
                                 'Wait for some to finish or stop them.', 429, code='queue-full')
            if card:                                   # the card's own estimate: no policy (the server has no card to ask), the array engines' limits
                from . import solvejobs
                facts = solvejobs.estimate(solveengine.normalize(data.get('spec')), solvejobs.target_of(data), None, 'gpu') if path == '/api/solve/start' else {}
            else:
                facts = lab.solves.estimate({'spec': data.get('spec'), 'target': data.get('target', 0.5)}) if path == '/api/solve/start' else {}
            if facts.get('memory_mb', 0) > lim['max_solve_memory_mb']:
                raise QuotaError(f'That solve needs about {facts["memory_mb"]} MB of memory and your plan allows {lim["max_solve_memory_mb"]} MB. '
                                 'Use fewer bet sizes, narrower ranges or an earlier street.', 413, code='memory')
        if path == '/api/solve/batch-start' and lab.solves is not None:
            plan = lab.solves.batch_plan(data)
            live = len(lab.solves.active()['active'])
            if plan['count'] + live > lim['max_queued_solves']:
                raise QuotaError(f'That would queue {plan["count"]} solves; your plan allows {lim["max_queued_solves"]} running or waiting at once.',
                                 429, code='queue-full')
            too_big = [h for h in plan['hands'] if not h['already'] and h['memory_mb'] > lim['max_solve_memory_mb']]
            if too_big:
                raise QuotaError(f'{len(too_big)} of those solves need more memory than your plan allows ({lim["max_solve_memory_mb"]} MB).',
                                 413, code='memory')

    def clamp_tourney(self, ctx, data):
        """A new tournament: the plan's number of unfinished events and its largest field. The other tables are really dealt, so the field
        is what costs time (about 150 ms of CPU a hand at 180 players, measured; see docs/TOURNAMENT_TIMINGS.md). The route itself bounds one request
        (a fast run-out stops after 1.2 s of work), and the rate limit applies as to every route."""
        lim = ctx.user['limits']
        lab = ctx.lab
        if lab.history is not None:
            from . import tourneystore
            live = len(tourneystore.Store(lab.history).unfinished()['unfinished'])
            if live >= lim['max_tournaments']:
                raise QuotaError(f'You have {live} unfinished tournament{"" if live == 1 else "s"} (your plan allows {lim["max_tournaments"]} at once). '
                                 'Resume it or abandon it first.', 429, code='tournament-limit')
        field = data.get('field')
        if type(field) is int and field > lim['max_tournament_players']:
            raise QuotaError(f'Your plan allows tournaments of up to {lim["max_tournament_players"]} players; that one has {field}.', 413, code='tournament-field')

    def clamp_turn(self, ctx, path, data):
        from . import turn
        lim = ctx.user['limits']
        workers = data.get('workers', 1)
        if type(workers) is not int or workers < 1:
            raise ValueError('workers must be a whole number from 1')
        data['workers'] = min(workers, lim['max_workers'])
        allowed = [t for t in turn.TIME_LIMITS if t <= lim['max_job_minutes'] * 60]
        limit = data.get('time_limit', turn.DEFAULT_TIME)
        if not allowed:
            raise QuotaError('Your plan does not allow a turn solve of any of the offered lengths.', 403, code='limit')
        if type(limit) is int and limit not in allowed and limit in turn.TIME_LIMITS:
            raise QuotaError(f'Your plan allows turn solves of up to {max(allowed) // 60} minutes.', 403, code='limit')
        if 'time_limit' not in data:
            data['time_limit'] = min(turn.DEFAULT_TIME, max(allowed))

    def finish(self, ctx, gate, ok):
        if gate is None:
            return
        if gate.background and ok and ctx.bundle.running(gate.kind):
            gate.ticket.stopper = lambda b=ctx.bundle, k=gate.kind: b.stop(k)
            with self.watch_lock:
                self.watch[gate.ticket.id] = (gate.ticket, ctx.bundle, gate.kind, time.time(), gate.max_seconds, ctx.user['id'])
            return
        self.release(gate.ticket, ctx.user['id'])

    def release(self, ticket, uid):
        started = ticket.started_at
        self.scheduler.release(ticket)
        if started:
            self.site.add_cpu(uid, time.time() - started)

    def watch_loop(self):
        """Gives the CPU slot back when a background job ends, and stops one that outlives its plan's time limit."""
        while not self.stopping.wait(1.0):
            with self.watch_lock:
                entries = list(self.watch.items())
            for key, (ticket, bundle, kind, started, max_seconds, uid) in entries:
                try:
                    if not bundle.running(kind):
                        with self.watch_lock:
                            self.watch.pop(key, None)
                        self.release(ticket, uid)
                    elif time.time() - started > max_seconds:
                        bundle.stop(kind)
                except Exception:
                    LOG.exception('watch')
            try:
                self.gpu_events(self.gpu.sweep())
            except Exception:
                LOG.exception('gpu sweep')

    # ---- the graphics card worker (docs/GPU_WORKER_SPEC.md, B). Token only: no session, no cookie, no CSRF header, and nothing here reads or runs a file a worker names.
    class Reply(Exception):
        """An answer with its own status and body, raised from a worker route."""

        def __init__(self, status, body):
            super().__init__(body.get('error', ''))
            self.status, self.body = status, body

    def solves_of(self, uid):
        return self.bundles.get(uid).lab.solves

    def gpu_allow(self, uid):
        """(a sentence why this account's job cannot go to the card now, or None; seconds of card time it may still use) for the queue's claim."""
        user = self.load_user(uid)
        if user is None or user['readonly']:
            return 'This account can no longer run solves, so the solve stays in line.', 0
        lim = user['limits']
        if lim.get('may_use_gpu', 0) != 1:
            return 'Your plan no longer includes the graphics card queue. Switch this solve to the processor.', 0
        left = lim.get('gpu_minutes_per_day', 0) * 60 - self.site.usage_today(uid)['gpu_seconds']
        if left < 10:
            return f'You have used your {lim.get("gpu_minutes_per_day", 0)} graphics card minutes for today (UTC); this solve waits in line until tomorrow, or switch it to the processor.', 0
        return None, min(left, lim['max_job_minutes'] * 60)

    def gpu_events(self, events):
        """Put the account's solve row right after a lease ran out: back in line, or failed with the sentence."""
        for job, what in events:
            try:
                solves = self.solves_of(job['user_id'])
                if what == 'requeued':
                    solves.remote_requeued(job['solve_id'])
                else:
                    solves.remote_failed(job['solve_id'], gpuqueue.REQUEUE_SENTENCE)
            except Exception as exc:
                LOG.warning('gpu settle %s', type(exc).__name__)

    def gpu_fail_leased(self, reason):
        """A finished solve that cannot even be read (too big, not JSON): the worker has one job, so that job fails with the reason."""
        for job in self.gpu.leased():
            self.gpu.finish(job, 'failed', reason=reason)
            try:
                self.solves_of(job['user_id']).remote_failed(job['solve_id'], reason)
            except Exception as exc:
                LOG.warning('gpu settle %s', type(exc).__name__)

    def serve_worker(self, h):
        ctx = Ctx()
        ctx.rid = secrets.token_hex(5)
        h.ctx = ctx
        ctx.ip, ctx.https, ctx.host = self.client_ip(h), self.is_https(h), self.host_of(h)
        name = urlsplit(h.path).path[len(WORKER_PREFIX):]
        try:
            if h.command != 'POST' or name not in WORKER_ROUTES:
                return h.send(404, {'error': 'Not found'})
            if not self.addr_bucket.take(ctx.ip, 1.0):
                return self.refuse(h, 429, 'Too many requests from this address. Slow down a little.', retry_after=5, code='rate')
            wait = self.worker_addr.check(ctx.ip)
            if wait:
                return self.refuse(h, 429, 'Too many attempts. Try again later.', retry_after=wait, code='rate')
            given = h.headers.get('Authorization', '')
            token = given[7:].strip() if given.startswith('Bearer ') else ''
            if not self.site.worker_token_ok(token):                      # missing, malformed, wrong, rotated or revoked: the same answer, and it counts
                self.worker_addr.fail(ctx.ip)
                return self.refuse(h, 401, 'Unauthorized.')
            self.worker_addr.succeed(ctx.ip)
            if h.headers.get('Content-Type', '').split(';')[0].strip() != 'application/json':
                return self.refuse(h, 415, 'JSON requests only.')
            limit = gpuqueue.COMPLETE_BODY if name == 'complete' else gpuqueue.SMALL_BODY
            try:
                size = int(h.headers.get('Content-Length', '0'))
            except ValueError:
                size = 0
            if size <= 0:
                raise ValueError('Invalid request size')
            if size > limit:
                if name == 'complete':
                    self.gpu_fail_leased(f'The finished solve was larger than the {limit // 10 ** 6} MB this site accepts.')
                raise QuotaError(f'That request is too large ({limit // 1024} KB at most for this action).', 413, code='size')
            raw = self.read_body(h, size)
            data = self.worker_json(raw, name)
            result = getattr(self, 'worker_' + name)(ctx, data)
            h.send(200, result)
        except Guard.Reply as exc:
            h.send(exc.status, exc.body)
        except QuotaError as exc:
            self.refuse(h, exc.status, exc.message, exc.retry_after, exc.code)
        except (ValueError, KeyError, TypeError) as exc:
            self.refuse(h, 400, self.clean(ctx, str(exc)))
        except (OSError, sqlite3.Error) as exc:
            LOG.warning('%s worker storage error %s', ctx.rid, type(exc).__name__)
            self.refuse(h, 400, f'That could not be completed (reference {ctx.rid}).')
        except Exception as exc:
            self.internal_error(h, exc)
        finally:
            self.access_log(h, ctx.status)

    def worker_json(self, raw, name):
        """The body as a JSON object. NaN and Infinity are refused (they are not JSON); a finished solve that is not readable fails its job."""
        def refuse(token):
            raise ValueError('The request was not valid JSON')
        try:
            data = json.loads(raw, parse_constant=refuse)
            if type(data) is not dict:
                raise ValueError
        except (ValueError, RecursionError):
            if name == 'complete':
                self.gpu_fail_leased('The finished solve could not be read (it was not a valid JSON object).')
            raise ValueError('The request was not valid JSON') from None
        return data

    @staticmethod
    def worker_job(data):
        ident, lease = data.get('id'), data.get('lease')
        if type(ident) is not str or not re.fullmatch(r'[0-9a-f]{16}', ident) or not gpuqueue.is_lease(lease):
            raise ValueError('id and lease must be the ones the claim gave')
        return ident, lease

    def worker_claim(self, ctx, data):
        claim = gpuqueue.clean_claim(data)
        same = claim['version'] == gpuqueue.solver_version()
        self.site.worker_seen(claim['device'], same, {'engine': claim['engine'], 'limits': claim['limits'], 'version': claim['version']}, self.gpu.clock())
        if not same:
            raise QuotaError(gpuqueue.version_sentence(claim['version']), 409, code='version')
        self.gpu_events(self.gpu.void_leases())                           # one worker, one job: a worker that asks for work holds none
        for _ in range(25):
            job = self.gpu.claim(claim['limits'], self.gpu_allow)
            if job is None:
                return {'job': None, 'wait_seconds': gpuqueue.POLL_SECONDS}
            try:
                solves = self.solves_of(job['user_id'])
                payload = solves.remote_payload(job)
                solves.remote_started(job['solve_id'])
            except (ValueError, KeyError, OSError, sqlite3.Error):        # the solve is gone or unreadable: its job ends, the next one is tried
                self.gpu.finish(job, 'failed', reason='The solve could not be read.')
                continue
            LOG.info('%s worker claimed a %s job', ctx.rid, job['street'])
            return {'job': payload}
        return {'job': None, 'wait_seconds': gpuqueue.POLL_SECONDS}

    def worker_progress(self, ctx, data):
        ident, lease = self.worker_job(data)
        report = gpuqueue.clean_progress(data)
        self.site.worker_touch(self.gpu.clock())
        return self.gpu.progress(ident, lease, report)

    def worker_complete(self, ctx, data):
        ident, lease = self.worker_job(data)
        job = self.gpu.begin_complete(ident, lease)
        if job is None:
            raise Guard.Reply(409, {'error': 'That job is no longer yours to finish (it was cancelled or its lease ran out).', 'cancel': True})
        self.site.worker_touch(self.gpu.clock())
        try:
            view, run = self.solves_of(job['user_id']).accept_remote(job, data)
        except (ValueError, KeyError, TypeError, OSError) as exc:        # refused: the job fails, and its owner is told why
            message = self.clean(ctx, str(exc)) or 'The result could not be read.'
            reason = 'The result from the graphics card was refused: ' + message
            self.gpu.finish(job, 'failed', reason=reason)
            self.solves_of(job['user_id']).remote_failed(job['solve_id'], reason)
            raise Guard.Reply(400, {'error': message, 'cancel': True}) from None
        self.gpu.finish(job, 'done', seconds=run, gpu_seconds=gpuqueue.number(data.get('gpu_seconds'), 'gpu_seconds', 0, 1e8))
        return {'ok': True}

    def worker_fail(self, ctx, data):
        ident, lease = self.worker_job(data)
        reason = gpuqueue.text(data.get('reason', ''), 'reason', gpuqueue.REASON_MAX) or 'The worker did not say why.'
        job = self.gpu.held(ident, lease)
        if job is None:
            return {'ok': True, 'cancel': True}
        self.gpu.finish(job, 'failed', reason=reason)
        self.solves_of(job['user_id']).remote_failed(job['solve_id'], 'The graphics card could not finish this solve: ' + reason)
        return {'ok': True}

    def worker_release(self, ctx, data):
        ident, lease = self.worker_job(data)
        job = self.gpu.release(ident, lease)
        if job is not None:
            self.solves_of(job['user_id']).remote_requeued(job['solve_id'])
        return {'ok': True}

    # ---- shaping what leaves the server
    def shape(self, ctx, path, result):
        """Server-mode changes to a lab response: the photo-reading status comes from the plan, not from the key file."""
        if path == '/api/import/bulk-info' and isinstance(result, dict):
            result = {**result, 'max_bytes': ctx.user['limits']['bulk_import_mb'] * quota.MB}
        if path == '/api/catalog' and isinstance(result, dict) and 'vision' in result:
            lim = ctx.user['limits']
            has_key = bool(vision.api_key())
            reads_today, reads_month, _ = self.site.vision_counts(ctx.user['id'])
            allowed = (has_key and lim['vision_per_day'] > 0 and lim['vision_per_month'] > 0 and not ctx.user['readonly']
                       and not self.vision_budget_state()['exhausted'])
            result = {**result, 'vision': {
                'available': allowed, 'model': vision.status()['model'],
                'setup': ('Photo reading is not included in your plan. Ask the site owner if you would like it turned on.'
                          if has_key else 'Photo reading is not set up on this site.'),
                'remaining_today': max(0, lim['vision_per_day'] - reads_today),
                'remaining_month': max(0, lim['vision_per_month'] - reads_month)}}
        if path == '/api/coach/preview' and isinstance(result, dict):
            lim = ctx.user['limits']
            reads_today, reads_month, _ = self.site.vision_counts(ctx.user['id'])
            budget = self.vision_budget_state()
            allowed = (result.get('available') and lim['vision_per_day'] > 0 and lim['vision_per_month'] > 0 and not ctx.user['readonly'] and not budget['exhausted']
                       and reads_today < lim['vision_per_day'] and reads_month < lim['vision_per_month'])
            result = {**result, 'available': bool(allowed), 'allowance': {
                'counts_as': 'One write-up counts as one of your Claude readings (the same allowance as photo reading).',
                'remaining_today': max(0, lim['vision_per_day'] - reads_today), 'remaining_month': max(0, lim['vision_per_month'] - reads_month),
                'site_budget_exhausted': budget['exhausted']}}
            if not allowed and result.get('setup') is None:
                result['setup'] = 'Your plan has no Claude readings left right now, or the site has not set a key.'
        return result

    # ---- accounts
    def delete_account(self, user_id):
        """Stop the user's work, remove their data root, then their account."""
        self.tables.drop_user(user_id)
        self.bundles.drop(user_id)
        self.storage.forget(user_id)
        root = self.bundles.root_of(user_id)
        for _ in range(3):
            shutil.rmtree(root, ignore_errors=True)
            if not root.exists():
                break
            time.sleep(0.3)
        self.feed.store.forget(user_id)
        self.site.delete_user(user_id)
        return not root.exists()

    def build_zip(self, user_id):
        """A zip of the user's data root, with every SQLite file as a consistent copy. Returns an open temp file."""
        root = self.bundles.root_of(user_id)
        out = tempfile.TemporaryFile()
        scratch = tempfile.mkdtemp(prefix='phl-zip-')
        try:
            with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for base, dirs, files in os.walk(root):
                    dirs[:] = [d for d in dirs if not os.path.islink(os.path.join(base, d))]
                    for name in sorted(files):
                        full = os.path.join(base, name)
                        if os.path.islink(full) or name.endswith(('.tmp', '-wal', '-shm', '-journal')):
                            continue
                        rel = os.path.relpath(full, root).replace(os.sep, '/')
                        if name.endswith(('.db', '.sqlite')):
                            copy = os.path.join(scratch, secrets.token_hex(4))
                            try:
                                src = sqlite3.connect(f'file:{full}?mode=ro', uri=True, timeout=30)
                                try:
                                    dst = sqlite3.connect(copy)
                                    try:
                                        src.backup(dst)
                                    finally:
                                        dst.close()
                                finally:
                                    src.close()
                                try:                                  # players the person hid are aliases in the download, and the players list comes with it
                                    from . import players as players_module
                                    players_module.scrub_copy(copy)
                                    if rel == 'played.db':
                                        csv_copy = copy + '.csv'
                                        with open(csv_copy, 'w', encoding='utf-8', newline='') as handle:
                                            handle.write(players_module.csv_from_file(copy))
                                        zf.write(csv_copy, 'players.csv')
                                except (sqlite3.Error, ImportError):
                                    pass
                                zf.write(copy, rel)
                            except sqlite3.Error:
                                continue
                        else:
                            try:
                                zf.write(full, rel)
                            except OSError:
                                continue
        except BaseException:
            out.close()                                       # the route closes it after streaming; an error before that leaves nobody to
            raise
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        out.seek(0, os.SEEK_END)
        size = out.tell()
        out.seek(0)
        return out, size

    def stream(self, h, fileobj, size, mime, headers):
        self.start_response(h, 200, size, mime, headers)
        while True:
            chunk = fileobj.read(65536)
            if not chunk:
                break
            h.wfile.write(chunk)

    # ---- shutdown
    def shutdown(self):
        vision.ENV_ONLY = self._env_only
        self.stopping.set()
        self.tables.stop()
        self.scheduler.stop_all()
        self.bundles.shutdown()
        with self.watch_lock:
            entries = list(self.watch.values())
            self.watch.clear()
        for ticket, _, _, _, _, uid in entries:
            self.release(ticket, uid)


class ServerHTTP(ThreadingHTTPServer):
    """The threaded server with a cap on open connections and a clean shutdown of every user's jobs."""
    daemon_threads = True
    request_queue_size = 64

    def __init__(self, address, handler, guard):
        super().__init__(address, handler)
        self.guard = guard
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._closed = False

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                request.sendall(b'HTTP/1.0 503 Service Unavailable\r\nContent-Length: 0\r\nRetry-After: 5\r\n\r\n')
            except OSError:
                pass
            self.shutdown_request(request)
            return
        super().process_request(request, client_address)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def server_close(self):
        super().server_close()
        if not self._closed:
            self._closed = True
            self.guard.shutdown()
