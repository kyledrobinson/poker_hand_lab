"""Server mode: plan limits, rate limits, the CPU job scheduler and usage measuring. Nothing here is used in local mode.

Everything is plain Python (threading, time, os). The limits themselves live in `site.db` (table `plans`) and the
admin edits them; `DEFAULT_PLANS` is only what a fresh database is seeded with.
"""
from collections import OrderedDict, deque
import os
from pathlib import Path
import threading
import time

MB = 1024 * 1024

# name: (kind, low, high, label). None for a limit means "no limit" where `nullable`.
LIMIT_FIELDS = {
    'storage_mb': ('int', 1, 10_000_000, 'Storage (MB)', False),
    'max_job_minutes': ('int', 1, 100_000, 'Longest single job (minutes)', False),
    'cpu_minutes_per_day': ('int', 0, 100_000, 'CPU minutes per day', False),
    'max_workers': ('int', 1, 64, 'Helper processes per solve', False),
    'may_use_gpu': ('int', 0, 1, 'May use the GPU (1 = yes, 0 = no)', False),
    'gpu_minutes_per_day': ('int', 0, 100_000, 'GPU minutes per day', False),
    'max_queued_solves': ('int', 0, 1000, 'Solves waiting in line', False),
    'queue_priority': ('int', 0, 9, 'Place in the graphics card queue (0 to 9; a higher number goes first)', False),
    'max_solve_memory_mb': ('int', 64, 1_000_000, 'Largest solve (MB of memory)', False),
    'vision_per_day': ('int', 0, 10_000, 'Photo readings per day', False),
    'vision_per_month': ('int', 0, 100_000, 'Photo readings per month', False),
    'requests_per_minute': ('int', 30, 100_000, 'Requests per minute (sustained)', False),
    'photo_mb': ('int', 1, 12, 'Largest saved photo (MB)', False),
    'import_mb': ('int', 1, 12, 'Largest import (MB)', False),
    'report_mb': ('int', 1, 6, 'Largest problem report (MB)', False),
    'bulk_import_mb': ('int', 1, 200, 'Largest bulk hand-history upload (MB, all files together)', False),
    'max_tournaments': ('int', 0, 5, 'Unfinished tournaments at once', False),
    'max_tournament_players': ('int', 2, 180, 'Largest tournament field (players)', False),
}

DEFAULT_PLANS = {
    'tester': {'name': 'Tester', 'limits': {
        'storage_mb': 500, 'max_job_minutes': 30, 'cpu_minutes_per_day': 60, 'max_workers': 1, 'may_use_gpu': 0, 'gpu_minutes_per_day': 0, 'max_queued_solves': 5, 'queue_priority': 0,
        'max_solve_memory_mb': 1024, 'vision_per_day': 5, 'vision_per_month': 30, 'requests_per_minute': 600,
        'photo_mb': 6, 'import_mb': 4, 'report_mb': 6, 'bulk_import_mb': 20, 'max_tournaments': 1, 'max_tournament_players': 45}},
    'supporter': {'name': 'Supporter', 'limits': {
        'storage_mb': 2000, 'max_job_minutes': 120, 'cpu_minutes_per_day': 240, 'max_workers': 2, 'may_use_gpu': 0, 'gpu_minutes_per_day': 0, 'max_queued_solves': 20, 'queue_priority': 0,
        'max_solve_memory_mb': 3072, 'vision_per_day': 10, 'vision_per_month': 60, 'requests_per_minute': 900,
        'photo_mb': 12, 'import_mb': 12, 'report_mb': 6, 'bulk_import_mb': 20, 'max_tournaments': 1, 'max_tournament_players': 90}},
    'admin': {'name': 'Admin', 'limits': {
        'storage_mb': 100_000, 'max_job_minutes': 1440, 'cpu_minutes_per_day': 1440, 'max_workers': 4, 'may_use_gpu': 1, 'gpu_minutes_per_day': 240, 'max_queued_solves': 100, 'queue_priority': 0,
        'max_solve_memory_mb': 16384, 'vision_per_day': 100, 'vision_per_month': 1000, 'requests_per_minute': 1200,
        'photo_mb': 12, 'import_mb': 12, 'report_mb': 6, 'bulk_import_mb': 20, 'max_tournaments': 2, 'max_tournament_players': 180}},
}
DEFAULT_BODY = 64 * 1024                 # every JSON route not listed in `body_limit`
# Private tables (livetables.py): site-wide and per-account limits. A Guard copies this dict, so a test or the owner can change one place.
TABLE_LIMITS = {
    'max_live_tables': 20,               # tables alive on the site at once
    'max_hosted_per_account': 2,         # tables one account may host
    'max_seated_per_account': 3,         # tables one account may sit at (a table it hosts counts)
    'max_polls_per_account': 2,          # open long-polls per account (a long-poll holds one server thread)
    'max_polls_site': 120,               # open long-polls on the site; past it a poll is answered at once instead of waiting
    'poll_seconds': 20,                  # the longest a poll waits for a change
    'wrong_codes_free': 5,               # wrong invite codes an account may try before it must wait
}
VISION_BUDGET_USD = 20                   # the site-wide photo-reading budget (estimate; admin can change or reset it)
GLOBAL_VISION_PER_DAY = 50               # the site-wide safety stop (admin can change it)


class QuotaError(Exception):
    """A request refused by a limit. `status` is the HTTP status, `message` is shown to the person as it is."""

    def __init__(self, message, status=429, retry_after=None, code='limit'):
        super().__init__(message)
        self.message, self.status, self.retry_after, self.code = message, status, retry_after, code


def clean_limits(limits, base=None):
    """Validate an admin-supplied limits object. Unknown keys are refused; every value is a whole number in range."""
    if type(limits) is not dict:
        raise ValueError('Limits must be an object')
    out = dict(base or {})
    for key, value in limits.items():
        if key not in LIMIT_FIELDS:
            raise ValueError(f'Unknown limit: {key}')
        _, low, high, label, _ = LIMIT_FIELDS[key]
        if type(value) is not int or not low <= value <= high:
            raise ValueError(f'{label} must be a whole number from {low} to {high}')
        out[key] = value
    missing = [k for k in LIMIT_FIELDS if k not in out]
    if missing:
        raise ValueError('Missing limits: ' + ', '.join(missing))
    return out


def body_limit(path, limits):
    """Largest request body (bytes) for a route under a plan. Routes that carry files get their own cap."""
    if path == '/api/report':
        return limits['report_mb'] * MB
    if path == '/api/hands/photo':
        return limits['photo_mb'] * MB
    if path == '/api/hands/read-photo':
        return 3_700_000
    if path == '/api/import/upload':
        return limits['bulk_import_mb'] * MB
    if path in ('/api/import/bulk-start', '/api/import/bulk-info', '/api/import/bulk-forget'):
        return DEFAULT_BODY
    if path.startswith('/api/import/'):
        return limits['import_mb'] * MB
    if path == '/api/concepts/import':
        return 1 * MB
    return DEFAULT_BODY


# ---------------------------------------------------------------- rate limits
class TokenBucket:
    """`rate` tokens a second up to `burst`. One bucket per key, the table bounded so keys cannot grow it forever."""

    def __init__(self, rate, burst, limit=20000, clock=time.monotonic):
        self.rate, self.burst, self.clock = rate, burst, clock
        self.limit = limit
        self.state = OrderedDict()
        self.lock = threading.Lock()

    def take(self, key, cost=1.0, rate=None, burst=None):
        """True when the request may go ahead. `rate` and `burst` override the defaults for this key (plan limits)."""
        rate = self.rate if rate is None else rate
        burst = self.burst if burst is None else burst
        now = self.clock()
        with self.lock:
            tokens, then = self.state.pop(key, (burst, now))
            tokens = min(burst, tokens + (now - then) * rate)
            ok = tokens >= cost
            if ok:
                tokens -= cost
            self.state[key] = (tokens, now)
            while len(self.state) > self.limit:
                self.state.popitem(last=False)
        return ok

    def wait_seconds(self, key, cost=1.0, rate=None):
        rate = self.rate if rate is None else rate
        with self.lock:
            tokens, then = self.state.get(key, (0, self.clock()))
        missing = cost - min(self.burst, tokens + (self.clock() - then) * rate)
        return max(1, int(missing / rate) + 1) if missing > 0 else 1


class Backoff:
    """Failed sign-ins and sign-ups: the first `free` failures cost nothing, then the wait doubles up to `cap` seconds.
    Kept in memory (a restart forgets it); keys are bounded."""

    def __init__(self, free=4, base=2.0, cap=900.0, forget=3600.0, limit=20000, clock=time.monotonic):
        self.free, self.base, self.cap, self.forget, self.limit, self.clock = free, base, cap, forget, limit, clock
        self.state = OrderedDict()           # key -> (failures, blocked_until, last)
        self.lock = threading.Lock()

    def check(self, key):
        """Seconds the caller must still wait (0 when it may try)."""
        now = self.clock()
        with self.lock:
            entry = self.state.get(key)
            if entry is None:
                return 0
            fails, until, last = entry
            if now - last > self.forget:
                del self.state[key]
                return 0
            return max(0, int(until - now + 0.999))

    def fail(self, key):
        now = self.clock()
        with self.lock:
            fails, until, last = self.state.pop(key, (0, 0, now))
            if now - last > self.forget:
                fails = 0
            fails += 1
            wait = 0 if fails <= self.free else min(self.cap, self.base ** (fails - self.free))
            self.state[key] = (fails, now + wait, now)
            while len(self.state) > self.limit:
                self.state.popitem(last=False)
            return int(wait)

    def succeed(self, key):
        with self.lock:
            self.state.pop(key, None)


# ---------------------------------------------------------------- the job scheduler
class Ticket:
    def __init__(self, ident, user, kind):
        self.id, self.user, self.kind = ident, user, kind
        self.state = 'queued'                # queued, running, released, cancelled
        self.queued_at = time.time()
        self.started_at = None
        self.stopper = None                  # called to ask the job to stop (set by the owner of the job)

    def __repr__(self):
        return f'<Ticket {self.id} {self.user} {self.kind} {self.state}>'


class Scheduler:
    """At most `capacity` CPU jobs run at once across all users, and at most one per user. Waiting jobs are served in
    the order they asked, but a user who already has a job running is passed over, so one person with a long
    line of solves cannot hold everyone else back."""

    def __init__(self, capacity=None):
        self.capacity = capacity or max(1, (os.cpu_count() or 2) - 1)
        self.cond = threading.Condition()
        self.queue = deque()
        self.running = {}                    # ticket id -> Ticket
        self.seq = 0

    # ---- asking
    def _busy_users(self):
        return {t.user for t in self.running.values()}

    def _grant(self):
        """Give free slots to the first waiting tickets whose user has nothing running. Caller holds the lock."""
        granted = False
        busy = self._busy_users()
        for ticket in list(self.queue):
            if len(self.running) >= self.capacity:
                break
            if ticket.user in busy:
                continue
            self.queue.remove(ticket)
            ticket.state, ticket.started_at = 'running', time.time()
            self.running[ticket.id] = ticket
            busy.add(ticket.user)
            granted = True
        if granted:
            self.cond.notify_all()

    def user_ticket(self, user):
        with self.cond:
            for t in self.running.values():
                if t.user == user:
                    return t
            return next((t for t in self.queue if t.user == user), None)

    def acquire(self, user, kind, wait=0.0, exclusive=True, cancelled=None):
        """A running Ticket, or a QuotaError. `exclusive`: refuse at once when this user already has a job running or
        waiting. `wait`: seconds to wait for a free slot (None: until there is one, polling `cancelled()` if given)."""
        with self.cond:
            if exclusive:
                have = next((t for t in (*self.running.values(), *self.queue) if t.user == user), None)
                if have is not None:
                    raise QuotaError(f'You already have a job {"running" if have.state == "running" else "waiting"} ({have.kind}). '
                                     'Only one job per person runs at a time: wait for it to finish or stop it first.', 429,
                                     code='one-job')
            self.seq += 1
            ticket = Ticket(self.seq, user, kind)
            self.queue.append(ticket)
            self._grant()
            deadline = None if wait is None else time.monotonic() + wait
            while ticket.state == 'queued':
                if cancelled is not None and cancelled():
                    self._drop(ticket)
                    raise QuotaError('The job was cancelled while it waited.', 409, code='cancelled')
                left = None if deadline is None else deadline - time.monotonic()
                if left is not None and left <= 0:
                    position = self._position(ticket)
                    self._drop(ticket)
                    raise QuotaError(f'The server is busy running other people\'s jobs ({position} ahead of you). '
                                     'Try again in a few minutes.', 503, retry_after=30, code='busy')
                self.cond.wait(min(1.0, left) if left is not None else 1.0)
            return ticket

    def _position(self, ticket):
        return list(self.queue).index(ticket) if ticket in self.queue else 0

    def _drop(self, ticket):
        if ticket in self.queue:
            self.queue.remove(ticket)
        ticket.state = 'cancelled'

    def release(self, ticket):
        with self.cond:
            if ticket.state == 'running':
                self.running.pop(ticket.id, None)
                ticket.state = 'released'
                self._grant()
                self.cond.notify_all()
            elif ticket.state == 'queued':
                self._drop(ticket)

    def position(self, ticket):
        with self.cond:
            return self._position(ticket) + 1 if ticket.state == 'queued' else 0

    def snapshot(self):
        with self.cond:
            now = time.time()
            return {'capacity': self.capacity,
                    'running': [{'user': t.user, 'kind': t.kind, 'seconds': round(now - t.started_at)} for t in self.running.values()],
                    'queued': [{'user': t.user, 'kind': t.kind, 'waiting': round(now - t.queued_at)} for t in self.queue]}

    def stop_all(self):
        """Ask every running job to stop (shutdown)."""
        with self.cond:
            tickets = list(self.running.values())
        for t in tickets:
            if t.stopper:
                try:
                    t.stopper()
                except Exception:
                    pass


class SolveGate:
    """The scheduler as the solve queue's worker sees it: wait for a slot before taking the next solve, give it back after."""

    def __init__(self, scheduler, user, on_charge=None):
        self.scheduler, self.user, self.on_charge = scheduler, user, on_charge
        self.ticket = None

    def enter(self, cancelled=None):
        self.ticket = self.scheduler.acquire(self.user, 'solve', wait=None, exclusive=False, cancelled=cancelled)
        return self.ticket

    def leave(self):
        ticket, self.ticket = self.ticket, None
        if ticket is not None:
            if self.on_charge and ticket.started_at:
                self.on_charge(self.user, time.time() - ticket.started_at)
            self.scheduler.release(ticket)


class GpuLock:
    """The graphics card runs one solve at a time across every user. Waiting solves are served in the order they asked."""

    def __init__(self):
        self.cond = threading.Condition()
        self.queue = deque()
        self.holder = None
        self.seq = 0

    def acquire(self, user, cancelled=None):
        """True once this caller holds the card; False when `cancelled()` became true while it waited."""
        with self.cond:
            self.seq += 1
            me = (self.seq, user)
            self.queue.append(me)
            while self.holder is not None or self.queue[0] != me:
                if cancelled is not None and cancelled():
                    self.queue.remove(me)
                    self.cond.notify_all()
                    return False
                self.cond.wait(1.0)
            self.queue.popleft()
            self.holder = me
            return True

    def release(self):
        with self.cond:
            self.holder = None
            self.cond.notify_all()

    def snapshot(self):
        with self.cond:
            return {'busy': self.holder is not None, 'user': self.holder[1] if self.holder else None,
                    'waiting': [u for _, u in self.queue]}


class GpuGate:
    """The GPU lock as one user's solve worker sees it: wait for the card, give it back, and charge the seconds held."""

    def __init__(self, lock, user, on_charge=None, clock=time.time):
        self.lock, self.user, self.on_charge, self.clock = lock, user, on_charge, clock
        self.since = None

    def enter(self, cancelled=None):
        if not self.lock.acquire(self.user, cancelled):
            return None
        self.since = self.clock()
        return self

    def leave(self):
        since, self.since = self.since, None
        if since is not None:
            if self.on_charge:
                self.on_charge(self.user, self.clock() - since)
            self.lock.release()


# ---------------------------------------------------------------- disk use
def tree_size(path, cap=None):
    """Bytes under `path` (files only, symlinks not followed). Stops early past `cap`."""
    total = 0
    stack = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
        if cap is not None and total > cap:
            break
    return total


class StorageMeter:
    """Bytes used per user, remembered for a short time so a busy page does not walk the disk on every request."""

    def __init__(self, ttl=20.0, clock=time.monotonic):
        self.ttl, self.clock = ttl, clock
        self.cache = {}
        self.lock = threading.Lock()

    def used(self, key, path, fresh=False):
        now = self.clock()
        with self.lock:
            hit = self.cache.get(key)
        if hit and not fresh and now - hit[1] < self.ttl:
            return hit[0]
        size = tree_size(path)
        with self.lock:
            self.cache[key] = (size, now)
        return size

    def forget(self, key):
        with self.lock:
            self.cache.pop(key, None)


def free_bytes(path):
    import shutil
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return None


def day_key(now=None):
    return time.strftime('%Y-%m-%d', time.gmtime(now))


def month_key(now=None):
    return time.strftime('%Y-%m', time.gmtime(now))
