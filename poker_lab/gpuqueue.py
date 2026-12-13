"""The graphics card queue (docs/GPU_WORKER_SPEC.md): the site-wide line of solves that asked for the card, the lease a worker holds on one
of them, and what an account sees of its place in the line. Server mode only; local mode never imports this.

The line is the table `gpu_jobs` in site.db. The solve itself (its inputs, its folder, its result) stays where every solve lives, in the
account's own database and `solves/<id>/` folder; a job only says which solve, whose, how important (the plan's `queue_priority` when it was
queued), and who holds it now. Order: higher priority first, then first come first served, and an account with a job on the card is passed
over, so one person cannot occupy the card while others wait. A lease lasts `LEASE_SECONDS` and every progress report extends it; one that runs out
puts the job back at its old place once, and a second time fails it.

Nothing here executes anything a worker sends. A worker sends numbers, text and one base64 state file; every field is checked before it is used.
"""
import hmac
import json
import math
import re
import secrets
import statistics
import time

from . import quota, solveengine as se

PROTOCOL = 1
LEASE_SECONDS = 120                      # how long a worker may stay silent before its job goes back in line
POLL_SECONDS = 10                        # what a worker is told to wait when nothing is waiting
ONLINE_SECONDS = 300                     # a worker seen this recently counts as online
REQUEUES = 1                             # a lease may run out this many times and the job still goes back in line
MAX_LINE = 500                           # jobs waiting at once, site-wide
SMALL_BODY = 64 * 1024                   # claim, progress, fail, release
COMPLETE_BODY = 200 * 1024 * 1024        # a finished solve: the base64 state file and the answer over the hand
CHECKPOINT_BYTES = 48 * 1024 * 1024      # the largest saved state the server sends along with a job
STATE_BYTES = 600 * 1000 * 1000          # the largest state (float64 rows, uncompressed) a card solve may have
HISTORY_KEEP = 400
WAIT_SAMPLE = 20                         # finished card jobs the wait estimate is built from
WAIT_WINDOW = 14 * 86400
REQUEUE_SENTENCE = 'The graphics card went away twice while it was solving this, so it was stopped. Start it again, or use the processor.'
REASON_MAX = 300


def solver_version():
    """What a worker must match exactly: results must not depend on which machine solved, so the same engine versions and the same protocol."""
    return {'protocol': PROTOCOL, 'state_format': 1, **{k: se.ENGINE_VERSION[k] for k in sorted(se.ENGINE_VERSION)}}


def version_sentence(theirs):
    return ('This worker runs a different version of the solver than the server (worker: ' + json.dumps(theirs, sort_keys=True)[:200] + '; server: '
            + json.dumps(solver_version(), sort_keys=True) + '). Update the poker_lab folder on the worker PC to the same version as the server and start it again.')


# --------------------------------------------------------------------------- checking what a worker sends
def number(value, name, low, high, whole=False, nullable=False):
    """A finite number in range (an int when `whole`); anything else is refused with a sentence. Booleans are not numbers here."""
    if value is None and nullable:
        return None
    ok = type(value) is int if whole else (type(value) in (int, float))
    if not ok or not low <= value <= high or (type(value) is float and not math.isfinite(value)):
        raise ValueError(f'{name} must be a {"whole " if whole else ""}number from {low} to {high}')
    return value if whole else float(value)


def text(value, name, maximum):
    """Plain text of at most `maximum` characters with control characters removed."""
    if type(value) is not str:
        raise ValueError(f'{name} must be text')
    return ''.join(ch for ch in value if ch >= ' ' and ch != '\x7f')[:maximum]


def history(value, name='history'):
    """A progress curve [[iteration, seconds, percent of the pot], ...] as the page draws it."""
    if not isinstance(value, list) or len(value) > HISTORY_KEEP:
        raise ValueError(f'{name} must be a list of at most {HISTORY_KEEP} points')
    out = []
    for point in value:
        if not isinstance(point, list) or len(point) != 3:
            raise ValueError(f'{name} points are [iteration, seconds, percent of the pot]')
        out.append([number(point[0], name, 0, 10 ** 9, whole=True), round(number(point[1], name, 0, 1e8), 2), round(number(point[2], name, 0, 1e6), 4)])
    return out


def clean_claim(data):
    """{device, engine, limits, version} of a claim, validated."""
    device = text(data.get('device', ''), 'device', 120)
    engine = data.get('engine')
    if engine not in ('gpu', 'numpy'):
        raise ValueError('engine must be gpu or numpy')
    limits = data.get('limits')
    if not isinstance(limits, dict):
        raise ValueError('limits must be an object')
    clean = {}
    for key in ('device_mb', 'max_state_mb'):
        clean[key] = number(limits.get(key), key, 1, 10 ** 7, whole=True, nullable=True)
    version = data.get('version')
    if not isinstance(version, dict) or len(version) > 12 or any(type(k) is not str or type(v) is not int for k, v in version.items()):
        raise ValueError('version must be an object of whole numbers')
    return {'device': device, 'engine': engine, 'limits': clean, 'version': version}


def clean_progress(data):
    out = {'iterations': number(data.get('iterations'), 'iterations', 0, 10 ** 9, whole=True),
           'exploitability_pct': number(data.get('exploitability'), 'exploitability', 0, 1e6, nullable=True),
           'seconds': number(data.get('seconds'), 'seconds', 0, 1e8), 'gpu_seconds': number(data.get('gpu_seconds'), 'gpu_seconds', 0, 1e8),
           'note': text(data.get('note', ''), 'note', 200)}
    if 'history' in data:
        out['history'] = history(data['history'])
    return out


def is_lease(value):
    return type(value) is str and re.fullmatch(r'[0-9a-f]{16}', value) is not None


# --------------------------------------------------------------------------- state size
def state_values(spec):
    """About how many numbers the saved state of a solve holds (regrets and strategy sums); the same measure the estimate uses. A lower bound for
    the memory the card needs, and what a finished solve uploads (8 bytes each)."""
    spec = se.normalize(spec)
    facts = se.estimate(spec, 'gpu')
    kind = spec['street']
    if kind == 'river':
        eng = se.RiverEngine(spec, wide=True)
        return sum(len(n.actions) * eng.solver.n[n.player] * 2 for n in eng.solver.tree.decisions)
    if kind == 'turn':
        return facts['decision_nodes'] * 2.2 * 0.93 * (facts['combos']['oop'] + facts['combos']['ip']) / 2 * 2
    return facts['values']


# --------------------------------------------------------------------------- the queue
class GpuQueue:
    def __init__(self, site, clock=time.time):
        self.site, self.clock = site, clock

    # ---- reading
    def _rows(self, where='', args=(), conn=None):
        def run(c):
            return [dict(r) for r in c.execute(f'SELECT rowid AS rid, * FROM gpu_jobs {where}', args).fetchall()]
        if conn is not None:
            return run(conn)
        with self.site.conn() as c:
            return run(c)

    def job(self, ident):
        rows = self._rows('WHERE id = ?', (ident,))
        return rows[0] if rows else None

    def latest(self, solve_id):
        """The newest job of a solve (a solve can be queued, cancelled and queued again)."""
        rows = self._rows('WHERE solve_id = ? ORDER BY rowid DESC LIMIT 1', (solve_id,))
        return rows[0] if rows else None

    def live(self, solve_id):
        job = self.latest(solve_id)
        return job is not None and job['state'] in ('queued', 'leased')

    def lined_up(self):
        """Queued jobs in the order they will be handed out."""
        return self._rows("WHERE state = 'queued' ORDER BY priority DESC, queued_at ASC, rowid ASC")

    def leased(self):
        return self._rows("WHERE state = 'leased' ORDER BY leased_at")

    def position(self, job):
        """1 = next in line; 0 for a job that is not waiting."""
        if job['state'] != 'queued':
            return 0
        mine = (-job['priority'], job['queued_at'], job['rid'])
        return 1 + sum(1 for j in self.lined_up() if (-j['priority'], j['queued_at'], j['rid']) < mine)

    def median_run(self):
        """Median seconds of the latest finished card jobs, or None when there is nothing to go on."""
        cutoff = self.clock() - WAIT_WINDOW
        with self.site.conn() as c:
            runs = [r['seconds'] for r in c.execute("SELECT seconds FROM gpu_jobs WHERE state = 'done' AND finished_at >= ? AND seconds > 0 "
                                                     'ORDER BY finished_at DESC LIMIT ?', (cutoff, WAIT_SAMPLE))]
        return statistics.median(runs) if runs else None

    def estimate_wait(self, position):
        """Seconds a job at `position` can expect to wait, from recent finished jobs; None when there are none. An estimate and labelled so."""
        median = self.median_run()
        if median is None or position < 1:
            return None
        busy = 0.5 if self.leased() else 0.0                          # the job on the card now is, on average, half done
        return round((position - 1 + busy) * median)

    def worker_online(self):
        info = self.site.worker_info()
        return bool(info.get('configured') and info.get('last_seen') and self.clock() - info['last_seen'] <= ONLINE_SECONDS)

    # ---- the owner's side
    def enqueue(self, user_id, solve_id, street, priority, budget, state_mb, dtype, resume):
        with self.site.tx() as c:
            waiting = c.execute("SELECT COUNT(*) FROM gpu_jobs WHERE state = 'queued'").fetchone()[0]
            if waiting >= MAX_LINE:
                raise quota.QuotaError('The graphics card line is full right now. Use the processor, or try again later.', 429, code='card-line-full')
            if c.execute("SELECT 1 FROM gpu_jobs WHERE solve_id = ? AND state IN ('queued','leased')", (solve_id,)).fetchone():
                raise ValueError('That solve is already in the graphics card line.')
            ident = secrets.token_hex(8)
            c.execute('INSERT INTO gpu_jobs (id, user_id, solve_id, street, priority, state, queued_at, budget, state_mb, dtype, resume) '
                      "VALUES (?,?,?,?,?,'queued',?,?,?,?,?)", (ident, user_id, solve_id, street, int(priority), self.clock(), budget, round(state_mb, 1), dtype, int(bool(resume))))
        return ident

    def cancel(self, solve_id, only_queued=False):
        """Take a solve out of the line or off the card. Returns 'queued' or 'leased' (what it was), or None when it was not live (or, with
        `only_queued`, when it had already been leased). Card seconds already reported are charged, capped by the time the lease has run."""
        charge = (None, 0.0)
        with self.site.tx() as c:
            job = c.execute("SELECT rowid AS rid, * FROM gpu_jobs WHERE solve_id = ? AND state IN ('queued','leased') ORDER BY rowid DESC LIMIT 1", (solve_id,)).fetchone()
            if job is None or (only_queued and job['state'] == 'leased'):
                return None
            now = self.clock()
            was = job['state']
            seconds = self._charge(job, now) if was == 'leased' else 0.0
            c.execute("UPDATE gpu_jobs SET state = 'cancelled', finished_at = ?, lease_id = NULL, lease_expires = NULL, gpu_seconds = ?, "
                      "hold = '', reason = ? WHERE id = ?", (now, seconds, 'Cancelled by its owner.', job['id']))
            charge = (job['user_id'], seconds)
        self._pay(*charge)
        return was

    def _charge(self, job, now):
        """Card seconds to bill for a lease that has ended: what the worker reported, never more than the lease has been held."""
        held = max(0.0, now - (job['leased_at'] or now))
        return round(min(job['gpu_reported'] or 0.0, held), 2)

    def _pay(self, user_id, seconds):
        if user_id and seconds > 0:
            self.site.add_gpu(user_id, seconds)

    # ---- the worker's side
    def sweep(self):
        """Leases that ran out: back in line once at their old place, failed the second time. Returns [(job, 'requeued' | 'failed')]."""
        out, pay = [], []
        with self.site.conn() as c:                                   # a read first: this runs every second and almost always finds nothing
            if c.execute("SELECT 1 FROM gpu_jobs WHERE state = 'leased' AND lease_expires < ? LIMIT 1", (self.clock(),)).fetchone() is None:
                return out
        with self.site.tx() as c:
            now = self.clock()
            for job in c.execute("SELECT rowid AS rid, * FROM gpu_jobs WHERE state = 'leased' AND lease_expires < ?", (now,)).fetchall():
                seconds = self._charge(job, now)
                pay.append((job['user_id'], seconds))
                if job['requeues'] < REQUEUES:
                    c.execute("UPDATE gpu_jobs SET state = 'queued', requeues = requeues + 1, leased_at = NULL, lease_id = NULL, lease_expires = NULL, "
                              "gpu_reported = 0, gpu_seconds = gpu_seconds + ?, progress_json = '{}', hold = '' WHERE id = ?", (seconds, job['id']))
                    out.append((dict(job), 'requeued'))
                else:
                    c.execute("UPDATE gpu_jobs SET state = 'failed', finished_at = ?, lease_id = NULL, lease_expires = NULL, gpu_seconds = gpu_seconds + ?, "
                              "reason = ? WHERE id = ?", (now, seconds, REQUEUE_SENTENCE, job['id']))
                    out.append((dict(job), 'failed'))
        for user_id, seconds in pay:
            self._pay(user_id, seconds)
        return out

    def void_leases(self):
        """The worker asks for work, so it holds none: any lease it still had counts as having run out. Returns what sweep returns."""
        with self.site.tx() as c:
            c.execute("UPDATE gpu_jobs SET lease_expires = 0 WHERE state = 'leased'")
        return self.sweep()

    def claim(self, limits, allow):
        """The next job a worker with `limits` may take, now leased to it, or None. `allow(user_id)` returns (reason or None, seconds of card time
        left today): a job whose owner cannot use the card stays in line with the reason written on it, and so does one the worker's limits cannot hold."""
        with self.site.tx() as c:
            now = self.clock()
            busy = {r['user_id'] for r in c.execute("SELECT user_id FROM gpu_jobs WHERE state = 'leased'")}
            rows = c.execute("SELECT rowid AS rid, * FROM gpu_jobs WHERE state = 'queued' ORDER BY priority DESC, queued_at ASC, rowid ASC").fetchall()
            for job in rows:
                hold = ''
                if job['user_id'] in busy:
                    hold = 'Another of your solves is on the card now; this one is next for you.'
                else:
                    why, left = allow(job['user_id'])
                    if why:
                        hold = why
                    elif limits.get('max_state_mb') and job['state_mb'] > limits['max_state_mb']:
                        hold = (f"This solve needs about {round(job['state_mb'])} MB of saved state; the graphics card worker takes at most "
                                f"{limits['max_state_mb']} MB. It stays in line until a worker that can hold it is connected.")
                    elif limits.get('device_mb') and job['state_mb'] > limits['device_mb']:
                        hold = (f"This solve needs more memory than the graphics card has ({round(job['state_mb'])} MB of state, the card has "
                                f"{limits['device_mb']} MB). It stays in line until a card that can hold it is connected.")
                if hold:
                    if hold != job['hold']:
                        c.execute('UPDATE gpu_jobs SET hold = ? WHERE id = ?', (hold, job['id']))
                    continue
                lease = secrets.token_hex(8)
                budget = job['budget']
                if left is not None:
                    budget = left if budget is None else min(budget, left)
                c.execute("UPDATE gpu_jobs SET state = 'leased', leased_at = ?, lease_id = ?, lease_expires = ?, hold = '', progress_json = '{}', "
                          'gpu_reported = 0, budget = ? WHERE id = ?', (now, lease, now + LEASE_SECONDS, budget, job['id']))
                return {**dict(job), 'state': 'leased', 'lease_id': lease, 'leased_at': now, 'budget': budget}
        return None

    def _held(self, c, ident, lease):
        job = c.execute("SELECT rowid AS rid, * FROM gpu_jobs WHERE id = ?", (ident,)).fetchone()
        if job is None or job['state'] != 'leased' or not job['lease_id'] or not is_lease(lease) or not hmac.compare_digest(job['lease_id'], lease):
            return None
        return job

    def progress(self, ident, lease, report):
        """Extend the lease and keep the latest report. {'cancel': True} when the job is no longer this worker's to run."""
        with self.site.tx() as c:
            job = self._held(c, ident, lease)
            if job is None:
                return {'cancel': True}
            now = self.clock()
            shown = {k: report[k] for k in ('iterations', 'exploitability_pct', 'seconds', 'gpu_seconds', 'note')}
            old = json.loads(job['progress_json'] or '{}')
            shown['history'] = report.get('history', old.get('history', []))
            c.execute('UPDATE gpu_jobs SET lease_expires = ?, gpu_reported = ?, progress_json = ? WHERE id = ?',
                      (now + LEASE_SECONDS, max(job['gpu_reported'], report['gpu_seconds']), json.dumps(shown), job['id']))
        return {'cancel': False, 'lease_seconds': LEASE_SECONDS}

    def held(self, ident, lease):
        """The job row when `ident` is leased with this lease, else None."""
        with self.site.conn() as c:
            job = self._held(c, ident, lease)
        return dict(job) if job is not None else None

    def begin_complete(self, ident, lease):
        """Check the lease before a finished solve is stored and give the store time (the lease is extended). The job row, or None."""
        with self.site.tx() as c:
            job = self._held(c, ident, lease)
            if job is None:
                return None
            c.execute('UPDATE gpu_jobs SET lease_expires = ? WHERE id = ?', (self.clock() + LEASE_SECONDS * 2, job['id']))
            return dict(job)

    def finish(self, job, state, seconds=0.0, gpu_seconds=None, reason=''):
        """End a held job as 'done' or 'failed'. Charges the card seconds (reported, capped by the lease)."""
        with self.site.tx() as c:
            now = self.clock()
            row = c.execute('SELECT rowid AS rid, * FROM gpu_jobs WHERE id = ?', (job['id'],)).fetchone()
            if row is None or row['state'] != 'leased':
                return 0.0
            reported = row['gpu_reported'] if gpu_seconds is None else max(row['gpu_reported'], gpu_seconds)
            charge = self._charge({**dict(row), 'gpu_reported': reported}, now)
            c.execute('UPDATE gpu_jobs SET state = ?, finished_at = ?, lease_id = NULL, lease_expires = NULL, seconds = ?, gpu_seconds = gpu_seconds + ?, '
                      "gpu_reported = ?, reason = ?, hold = '' WHERE id = ?", (state, now, seconds, charge, reported, reason[:REASON_MAX], job['id']))
        self._pay(job['user_id'], charge)
        return charge

    def release(self, ident, lease):
        """The worker lets go (Ctrl+C): back in line at the old place, without counting as a lease that ran out."""
        pay = None
        with self.site.tx() as c:
            job = self._held(c, ident, lease)
            if job is None:
                return None
            seconds = self._charge(job, self.clock())
            c.execute("UPDATE gpu_jobs SET state = 'queued', leased_at = NULL, lease_id = NULL, lease_expires = NULL, gpu_reported = 0, "
                      "gpu_seconds = gpu_seconds + ?, progress_json = '{}', hold = '' WHERE id = ?", (seconds, job['id']))
            pay = (job['user_id'], seconds)
        self._pay(*pay)
        return dict(job)

    # ---- the admin's view
    def snapshot(self):
        """The line now, for the admin page: who (names are added by the caller), what, where, and for how long."""
        now = self.clock()
        out = []
        for job in self.leased():
            progress = json.loads(job['progress_json'] or '{}')
            out.append({'solve': job['solve_id'], 'user': job['user_id'], 'street': job['street'], 'state': 'on the card', 'priority': job['priority'],
                        'position': 0, 'seconds': round(now - (job['leased_at'] or now)), 'iterations': progress.get('iterations'),
                        'exploitability_pct': progress.get('exploitability_pct'), 'requeues': job['requeues'], 'hold': ''})
        for number_, job in enumerate(self.lined_up(), 1):
            out.append({'solve': job['solve_id'], 'user': job['user_id'], 'street': job['street'], 'state': 'waiting', 'priority': job['priority'],
                        'position': number_, 'seconds': round(now - job['queued_at']), 'iterations': None, 'exploitability_pct': None,
                        'requeues': job['requeues'], 'hold': job['hold']})
        return out


class AccountQueue:
    """The card queue as one account's solve manager sees it (`SolveManager.remote`): what to offer, how to queue a solve, what its place is."""

    def __init__(self, guard, uid):
        self.g, self.uid = guard, uid
        self._answered = None

    @property
    def q(self):
        return self.g.gpu

    # ---- the choice
    def offer(self):
        user = self.g.load_user(self.uid)
        lim = user['limits'] if user else {}
        allowed = bool(user) and not user['readonly'] and lim.get('may_use_gpu', 0) == 1
        left = lim.get('gpu_minutes_per_day', 0) * 60 - (self.g.site.usage_today(self.uid)['gpu_seconds'] if user else 0.0)
        online = self.q.worker_online()
        return {'allowed': allowed, 'online': online, 'minutes_left': max(0, int(left // 60)),
                'reason': '' if allowed else 'Your plan does not include the graphics card queue.',
                'offline_text': '' if online else 'The graphics card is offline right now; your solve will wait until it is back.'}

    def dtype(self):
        return self.g.site.get_setting('solver_dtype', '') or None

    def priority(self):
        user = self.g.load_user(self.uid)
        return int(user['limits'].get('queue_priority', 0)) if user else 0

    # ---- one solve
    def enqueue(self, solve_id, street, budget, state_mb, dtype, resume):
        return self.q.enqueue(self.uid, solve_id, street, self.priority(), budget, state_mb, dtype, resume)

    def live(self, solve_id):
        return self.q.live(solve_id)

    def cancel(self, solve_id, only_queued=False):
        return self.q.cancel(solve_id, only_queued)

    def state(self, solve_id):
        """What the account page shows for a solve on the card queue, or None when it is not live there."""
        job = self.q.latest(solve_id)
        if job is None or job['state'] not in ('queued', 'leased'):
            return None
        online = self.q.worker_online()
        out = {'state': job['state'], 'hold': job['hold'], 'online': online, 'priority': job['priority'], 'requeues': job['requeues'],
               'offline_text': '' if online else 'The graphics card is offline right now; your solve will wait until it is back.'}
        if job['state'] == 'queued':
            out['position'] = self.q.position(job)
            out['estimate_seconds'] = self.q.estimate_wait(out['position'])
        else:
            out['progress'] = json.loads(job['progress_json'] or '{}')
            out['device'] = self.g.site.worker_info().get('device', '')
            out['leased_for'] = round(self.q.clock() - (job['leased_at'] or self.q.clock()), 1)
        return out

    # ---- events and feedback
    def event(self, solve_id, engine, street, event, wait=None, run=None):
        try:
            self.g.site.log_solve_event(self.uid, solve_id, engine, street, event, wait, run, self.q.clock())
        except Exception:                       # a counter must never break a solve
            pass

    def feedback_asked(self, solve_id):
        """True when this solve has not been answered or dismissed yet."""
        if self._answered is None or self._answered[0] < time.monotonic() - 30:
            self._answered = (time.monotonic(), self.g.site.feedback_answered(self.uid))
        return solve_id not in self._answered[1]

    def forget_answers(self):
        self._answered = None
