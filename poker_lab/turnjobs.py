"""Background turn solves for the web page: start, status, stop, result, plus the time estimate.

A solve can run for minutes, so it runs in its own thread and the server's lock is NOT held meanwhile. This module
keeps its own lock around the job table. Finished solves are cached by a digest of their inputs (in memory,
bounded; a restart clears them). Only one solve runs at a time, because each one already uses the cores.
"""
from collections import OrderedDict
import hashlib
import json
import math
import secrets
import threading
from time import perf_counter, time

from . import ranges, turn

KEEP_DONE = 3                # finished solves kept (each holds its average river strategies)
KEEP_RECORDS = 12            # job records (running, finished or failed) kept for status lookups
HISTORY_POINTS = 60


def _range(value):
    return ranges.parse_range(value) if type(value) is str else value


class Job:
    def __init__(self, ident, digest, game, limit, workers, estimate):
        self.id, self.digest, self.game = ident, digest, game
        self.time_limit, self.workers, self.estimate = limit, workers, estimate
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.status = 'running'          # running, done, error
        self.started = perf_counter()
        self.finished = None
        self.info = {'iterations': 0, 'elapsed': 0.0, 'expl_pct': None, 'history': []}
        self.error = None
        self.solution = None
        self.summary = None
        self.thread = None
        self.stopping = False

    def progress(self, info):
        with self.lock:
            self.info = {'iterations': info['iterations'], 'elapsed': info['elapsed'], 'expl_pct': info['expl_pct'],
                         'history': list(info['history'][-HISTORY_POINTS:])}

    def view(self):
        with self.lock:
            info = dict(self.info)
            status, error = self.status, self.error
            sol = self.solution
        out = {'job': self.id, 'status': 'stopping' if status == 'running' and self.stopping else status,
               'iterations': info['iterations'], 'expl_pct': info['expl_pct'], 'time_limit': self.time_limit,
               'workers': self.workers, 'estimate_seconds': self.estimate,
               'elapsed': round((self.finished or perf_counter()) - self.started, 2)}
        if status == 'running':
            out['eta_seconds'] = eta(info['history'], info['iterations'], info['elapsed'], turn.TARGET * 100)
        if status == 'error':
            out['error'] = error
        if status == 'done' and sol is not None:
            out.update(stopped=sol.stopped, iterations=sol.iterations, expl_pct=round(sol.expl / sol.pot * 100, 4),
                       exploitability={'chips': round(sol.expl, 5), 'pct_pot': round(sol.expl / sol.pot * 100, 4)},
                       seconds=round(sol.seconds, 2), workers=sol.workers, pool_error=sol.pool_error)
        return out


def eta(history, iterations, elapsed, target_pct):
    """Seconds still needed to reach the target if the recent decay of the exploitability continues, else None."""
    pts = [(i, p) for i, _, p in history if p and p > 0 and i > 0]
    if len(pts) < 3 or iterations <= 0 or elapsed <= 0:
        return None
    (i1, p1), (i2, p2) = pts[-3], pts[-1]
    if p2 <= target_pct:
        return 0.0
    if i2 <= i1 or p2 >= p1:
        return None
    slope = math.log(p2 / p1) / math.log(i2 / i1)          # d log(exploitability) / d log(iterations), negative
    if slope >= -0.05:
        return None
    need = i2 * (target_pct / p2) ** (1 / slope)
    return round(max(0.0, need - iterations) * elapsed / iterations, 1)


def digest_of(game, limit):
    payload = {'board': game.board, 'pot': game.pot, 'stack': game.stack, 'opts': game.opts, 'limit': limit,
               'hands': [[(h[0], h[1], h[2]) for h in hs] for hs in game.hands], 'target': turn.TARGET}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


# --------------------------------------------------------------------------- the estimate
_CALIBRATION = {}
# Median iterations the benchmark needed to get under 1% of the pot, per the measured table in
# docs/TURN_SOLVER_TIMINGS.md (the page asks for 0.5%, which took about 1.4 times as many).
ITERATIONS_TO_TARGET = 62            # median over the 12 benchmark cells, see the table
COST_FACTOR = 1.45                   # measured seconds per iteration / calibrated model, median of the 12 cells (1.3 to 1.7)
ITERATIONS_BIG_TREE = 140            # the 2+2 sizes with a raise (about 2900 decision nodes held at once): 133-144 iterations


def calibrate():
    """Seconds per work unit on this computer, from a short fixed solve (cached for the life of the server)."""
    if 'unit' not in _CALIBRATION or time() - _CALIBRATION['at'] > 1800:
        board = 'Kh 8c 2d 5s'
        rng = ranges.parse_range('99-66, AJs+, KQs, AQo+, T9s, 87s')
        game = turn.prepare(board, 100, 300, rng, rng, (0.5,), False, (0.5,), False, (), False, 0)
        solver = turn.TurnSolver(game, 1, True, True, True)
        solver.iterate(1)                                           # warm up (builds nothing lazily, but be safe)
        t0 = perf_counter()
        solver.iterate(3)
        per_iteration = (perf_counter() - t0) / 3
        _CALIBRATION.update(unit=per_iteration / turn.work_units(game), at=time())
    return _CALIBRATION['unit']


def estimate_seconds(game, workers):
    """Estimated seconds to reach the target for this spot on this computer: calibrated cost of one iteration
    times the benchmark's typical iteration count, divided by the measured helper-process speed-up."""
    per_iteration = calibrate() * turn.work_units(game) * COST_FACTOR
    speedup = 1.0 if workers <= 1 else min(workers, 1.1)
    iterations = ITERATIONS_BIG_TREE if turn.node_count(game) > 1500 else ITERATIONS_TO_TARGET
    return round(per_iteration * iterations / speedup, 1)


# --------------------------------------------------------------------------- the job table
def build_game(data):
    """Validated game from a request body (the same keys the page sends)."""
    options = {}
    for key, name in (('turn_sizes', 'turn_sizes'), ('river_sizes', 'river_sizes'), ('raise_sizes', 'raise_sizes')):
        if key in data:
            options[name] = data[key]
    for key in ('turn_allin', 'river_allin', 'raise_allin', 'max_raises'):
        if key in data:
            options[key] = data[key]
    game = turn.prepare(data.get('board'), data.get('pot'), data.get('stack'), _range(data.get('oop')),
                        _range(data.get('ip')), **options)
    if not game.turn.decisions or (not game.opts['turn_bets'] and not game.opts['turn_allin']):
        raise ValueError('Choose at least one turn bet size')
    states = turn.state_count(game)
    if states > turn.MAX_STATES:
        raise ValueError(f'That betting tree needs {states} river subgames and the limit is {turn.MAX_STATES}. '
                         'Use fewer bet sizes, remove the raise, or turn off all-in.')
    return game


def time_budget(data):
    limit = data.get('time_limit', turn.DEFAULT_TIME)
    if type(limit) is not int or limit not in turn.TIME_LIMITS:
        raise ValueError('The time budget must be 60, 300 or 900 seconds')
    return limit


def worker_count(data):
    cores = turn.os.cpu_count() or 1
    workers = data.get('workers', turn.default_workers())
    if type(workers) is not int or not 1 <= workers <= cores:
        raise ValueError(f'workers must be a whole number from 1 to {cores}')
    return workers


class Jobs:
    def __init__(self):
        self.lock = threading.Lock()
        self.jobs = OrderedDict()
        self.cache = {}                  # digest -> job id of a finished solve

    # ---- requests
    def handle(self, route, data):
        if route == '/api/turn/start':
            return self.start(data)
        if route == '/api/turn/status':
            return self.find(data).view()
        if route == '/api/turn/stop':
            return self.stop(data)
        if route == '/api/turn/result':
            return self.result(data)
        if route == '/api/turn/estimate':
            return self.estimate(data)
        raise ValueError('Unknown operation')

    def find(self, data):
        ident = data.get('job')
        with self.lock:
            job = self.jobs.get(ident) if type(ident) is str else None
        if job is None:
            raise ValueError('That solve is no longer available. Start it again.')
        return job

    def estimate(self, data):
        game = build_game(data)
        limit = time_budget(data)
        workers = worker_count(data)
        seconds = estimate_seconds(game, workers)
        return {'seconds': seconds, 'time_limit': limit, 'workers': workers,
                'combos': {'oop': game.n[0], 'ip': game.n[1]}, 'rivers': len(game.make_plan(True)),
                'subgames': turn.state_count(game), 'decision_nodes': turn.node_count(game),
                'note': 'An estimate from a short timing run on this computer. Real solves can take twice as long '
                        'or half as long.'}

    def start(self, data):
        game = build_game(data)
        limit = time_budget(data)
        workers = worker_count(data)
        digest = digest_of(game, limit)
        with self.lock:
            known = self.cache.get(digest)
            if known is not None and known in self.jobs and self.jobs[known].status == 'done':
                job = self.jobs[known]
                return {**job.view(), 'cached': True}
            for job in self.jobs.values():
                if job.status == 'running':
                    if job.digest == digest:
                        return {**job.view(), 'cached': False}
                    raise ValueError('Another turn solve is still running. Stop it or wait for it to finish.')
        estimate = estimate_seconds(game, workers)
        job = Job(secrets.token_hex(8), digest, game, limit, workers, estimate)
        with self.lock:
            for other in self.jobs.values():                  # a second request may have raced us here
                if other.status == 'running':
                    raise ValueError('Another turn solve is still running. Stop it or wait for it to finish.')
            self.jobs[job.id] = job
            self.trim()
        job.thread = threading.Thread(target=self.run, args=(job,), daemon=True)
        job.thread.start()
        return {**job.view(), 'cached': False}

    def trim(self):
        done = [k for k, j in self.jobs.items() if j.status == 'done']
        for k in done[:-KEEP_DONE]:
            self.drop(k)
        while len(self.jobs) > KEEP_RECORDS:
            victim = next((k for k, j in self.jobs.items() if j.status != 'running'), None)
            if victim is None:
                break
            self.drop(victim)

    def drop(self, key):
        job = self.jobs.pop(key, None)
        if job is not None and self.cache.get(job.digest) == key:
            del self.cache[job.digest]

    def run(self, job):
        try:
            solution = turn.solve_game(job.game, target=turn.TARGET, time_limit=job.time_limit, workers=job.workers,
                                       stop=job.stop, progress=job.progress)
            summary = solution.summary()
            with job.lock:
                job.solution, job.summary = solution, summary
                job.status = 'done'
                job.finished = perf_counter()
            with self.lock:
                self.cache[job.digest] = job.id
                self.trim()
        except BaseException as exc:                              # report any failure on the page, never lose the thread
            with job.lock:
                job.status = 'error'
                job.error = str(exc) if isinstance(exc, ValueError) else f'The solver stopped unexpectedly ({exc.__class__.__name__}).'
                job.finished = perf_counter()

    def stop(self, data):
        job = self.find(data)
        if job.status == 'running':
            job.stopping = True
            job.stop.set()
            if job.thread is not None:
                job.thread.join(30)
        return job.view()

    def result(self, data):
        job = self.find(data)
        with job.lock:
            status, sol, summary, error = job.status, job.solution, job.summary, job.error
        if status == 'error':
            raise ValueError(error)
        if status != 'done':
            raise ValueError('The solve has not finished yet')
        if 'terminal' in data or 'card' in data:
            with job.lock:
                return sol.river(data.get('terminal'), data.get('card'))
        return {**job.view(), 'result': summary}
