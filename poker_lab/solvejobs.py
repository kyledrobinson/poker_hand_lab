"""Long-running solves of reviewed hands: a queue, checkpoints, storage and the answer over the hand.

One solve runs at a time (each already uses a core); the others wait in the order they were asked for. Jobs run in
their own thread and never hold the server's lock, so the rest of the site stays usable.

Every solve is a row of the `solves` table in `played.db` plus a folder `<out>/solves/<id>/`:
    state.gz           the engine's regrets and strategy sums and its iteration count. It is rewritten every
                       `checkpoint_seconds` while the solve runs and when it stops. Resuming reads it back, so a
                       resumed solve is EXACT: it ends with the same numbers as one that was never interrupted.
    overlay-<row>.json the answer laid over the hand (decisions, strategies, EVs). Opening a solved hand reads this.
Closing the browser changes nothing; restarting the server marks what was running as interrupted and offers Resume
(from the last checkpoint, or "restarted from scratch" when none had been written yet: that is said, not hidden).

A solve is identified by the digest of its inputs. Asking for the same inputs again reuses the stored solve when it
already reached the requested target, otherwise it continues from the stored state.

Server mode only: a solve may be queued for the graphics card instead (`where` = 'card', see gpuqueue.py). It is the same row and the same folder;
a worker on another computer solves it and `accept_remote` writes the very files `_finish` writes (state.gz, the overlay, the row), after checking them.
"""
from array import array
import base64
import binascii
from collections import deque
from datetime import datetime, timezone
import gzip
import json
import math
import os
from pathlib import Path
import secrets
import shutil
import sqlite3
import sys
import threading
from time import perf_counter

from . import arraybackend as ab, locks as lk, solvestore, resolve as rs, river, solvecompute as sc, solvehand as sh, solveengine as se, tactics, turn, turnjobs

CHECKPOINT_SECONDS = 120
TARGETS = (2.0, 1.0, 0.5, 0.25)                       # percent of the pot
BUDGETS = (300, 1800, 7200, 28800, None)              # seconds; None: until the target
HISTORY_POINTS = 80
LIVE = ('queued', 'running')
RESUMABLE = ('done', 'stopped', 'interrupted')
COLUMNS = ('id', 'hand_ref', 'source', 'title', 'street', 'inputs_json', 'inputs_digest', 'engine', 'engine_version',
           'status', 'stop_reason', 'started', 'finished', 'iterations', 'exploitability_pct', 'target_pct',
           'budget_seconds', 'seconds', 'path', 'progress_json', 'note', 'compute_json', 'kind', 'parent_id', 'parent_node')
ITERATIONS_TO_HALF_PERCENT = {'river': 60, 'turn': turnjobs.ITERATIONS_TO_TARGET}
BYTES_PER_VALUE = {'river': 40, 'turn': 32, 'flop': 46}     # flop measured, see docs/FLOP_SOLVER_TIMINGS.md; river and turn still to calibrate
_CALIBRATION = {}


def _now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _number(value, name, low, high):
    if type(value) is bool or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} must be a number from {low} to {high}')
    return float(value)


def target_of(data):
    t = data.get('target', 0.5)
    t = _number(t, 'The target', 0.01, 50)
    return t


def budget_of(data):
    if 'budget' not in data or data['budget'] is None:
        return None
    return _number(data['budget'], 'The time budget', 1, 3.6e6)


# --------------------------------------------------------------------------- estimates
def _river_units(eng_tree, n):
    units = 0.0
    for node in eng_tree.decisions:
        units += len(node.actions) * n[node.player] * 3 + n[1 - node.player]
    return units + eng_tree.terminals * (n[0] + n[1]) * 2


def _calibrate_river():
    if 'river' not in _CALIBRATION:
        rng = {'AA': 1, 'KK': 1, 'QQ': 1, 'JJ': 1, 'AKs': 1, 'AQs': 1, 'T9s': 1, '87s': 1, 'A5s': 1, 'KQs': 1, '66': 1, '55': 1}
        spec = {'street': 'river', 'board': ['Kh', '8c', '2d', '5s', '9h'], 'pot': 100, 'stack': 300, 'oop': rng, 'ip': rng,
                'streets': {'river': {'bets': [0.33, 0.75], 'allin': False, 'raises': [1.0], 'raise_allin': False, 'max_raises': 1}}}
        eng = se.RiverEngine(spec)
        eng.iterate()
        t0 = perf_counter()
        eng.iterate()
        eng.iterate()
        per = (perf_counter() - t0) / 2
        _CALIBRATION['river'] = per / _river_units(eng.solver.tree, eng.solver.n)
    return _CALIBRATION['river']


def estimate(spec, target_pct=0.5, budget=None, engine='python'):
    """Size and time estimate for a solve, from the structure of its trees and a short calibration run on this
    computer. Always labelled an estimate: real solves can take half or double. `engine`: python, numpy or gpu (only the
    limits and the memory estimate of the finished views differ here; the array engines' own timing is in solvecompute.plan_line)."""
    spec = se.normalize(spec)
    facts = se.estimate(spec, engine)
    kind = spec['street']
    scale = max(0.25, 0.5 / target_pct)                 # exploitability falls roughly like 1 / iterations
    if kind == 'river':
        eng = se.RiverEngine(spec, wide=engine != 'python')
        per = _calibrate_river() * _river_units(eng.solver.tree, eng.solver.n)
        iters = ITERATIONS_TO_HALF_PERCENT['river'] * 2 * scale
        values = sum(len(n.actions) * eng.solver.n[n.player] * 2 for n in eng.solver.tree.decisions)
    elif kind == 'turn':
        per = turnjobs.calibrate() * facts['units'] * turnjobs.COST_FACTOR
        iters = (turnjobs.ITERATIONS_BIG_TREE if facts['decision_nodes'] > 1500 else turnjobs.ITERATIONS_TO_TARGET) * scale
        values = facts['decision_nodes'] * 2.2 * 0.93 * (facts['combos']['oop'] + facts['combos']['ip']) / 2 * 2
    else:
        per, iters, values = facts['seconds_per_iteration'], facts['iterations_to_half_percent'] * scale, facts['values']
        out_mem = facts['memory_mb']
    seconds = per * iters
    mem = out_mem if kind == 'flop' else values * BYTES_PER_VALUE[kind] / 1e6 + 40
    out = {**facts, 'seconds_per_iteration': round(per, 4), 'iterations_estimate': round(iters), 'seconds': round(seconds, 1),
           'memory_mb': round(mem), 'target_pct': target_pct,
           'note': 'An estimate from the size of the betting trees and a short timing run on this computer. '
                   'Real solves can take half as long or twice as long.'}
    if budget is not None and seconds > budget:
        out['over_budget'] = True
    return out


LINKED_NOTE = 'The same inputs were already solved for another hand; this is that solve.'
REMOTE_REASONS = ('target', 'time')                          # how a solve finished on the card: it reached the target, or its time ran out
COMPACT_CODEC = 'q16'                           # what "Compact stored solves" writes (solvestore.py; 8-bit rows qualify too rarely to matter, see docs/SOLVER_STORAGE_TIMINGS.md)
DERIVED = ('resolve', 'size')                 # kinds of row made from a node of another solve (docs/SOLVER_TACTICS_SPEC.md, stage 2)


# --------------------------------------------------------------------------- the job table
class Job:
    def __init__(self, ident, spec, plan, target_pct, budget):
        self.id, self.spec, self.plan = ident, spec, plan
        self.target_pct, self.budget = target_pct, budget
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.status = 'queued'
        self.info = {'iterations': 0, 'elapsed': 0.0, 'expl_pct': None, 'history': [], 'memory_mb': 0.0}
        self.partial, self.partial_at, self.want_overlay = None, 0.0, False
        self.kind = 'solve'                      # 'resolve' / 'size' jobs have no hand to lay their answer over
        self.partial_cost = 0.0                  # seconds the last partial answer took: asked for again only after 8x that
        self.error, self.delete_after, self.removed = None, False, False
        self.engine = None
        self.compute = {'setting': 'auto', 'engine': 'python', 'dtype': None, 'reason': '', 'notes': [], 'units': 0}
        self.log = []                            # what the job log shows: the engine chosen, a fall-back, waiting for the GPU
        self.gpu_seconds, self.gpu_started = 0.0, None
        self.created, self.run_began = perf_counter(), None      # for the usage figures: how long it waited and how long it ran

    def gpu_elapsed(self):
        return self.gpu_seconds + (perf_counter() - self.gpu_started if self.gpu_started is not None else 0.0)

    def note(self, text):
        with self.lock:
            if not self.log or self.log[-1][1] != text:
                self.log.append([_now(), text])
                del self.log[:-sc.LOG_LIMIT]

    def progress(self, **kw):
        with self.lock:
            self.info.update(kw)


class SolveManager:
    def __init__(self, root, history, opener, charts_marked=None, checkpoint_seconds=CHECKPOINT_SECONDS):
        self.base = Path(root) / 'solves'
        self.history = history
        self.opener = opener                        # (source, data) -> hands.replay output for a played or library hand
        self.charts_marked = charts_marked or (lambda: None)
        self.checkpoint_seconds = checkpoint_seconds
        self.lock = threading.RLock()
        self.jobs, self.queue, self.worker = {}, deque(), None
        self.gate = None                             # server mode: waits for a CPU slot before each solve (see quota.SolveGate)
        self.gpu_gate = None                         # server mode: one GPU solve at a time across users (see quota.GpuGate)
        self.policy = None                           # server mode: () -> {'setting', 'dtype', 'allow_gpu'} set by the admin and the plan
        self.remote = None                           # server mode: this account's view of the graphics card queue (gpuqueue.AccountQueue)
        self.events = None                           # server mode: (event, solve id, engine, street, wait, run) for the admin's usage figures
        self.selftest_dir = Path(root)               # where gpu-selftest.json is (the server points every user at one shared folder)
        self.loaded = None                           # (path, engine): the stored solve the viewer is looking at
        self._recovered = False

    # ---- database
    def _conn(self, create=True):
        conn = self.history.connect(create=create)
        if conn is not None:
            conn.row_factory = sqlite3.Row
        return conn

    def _row(self, ident, conn=None):
        own = conn is None
        conn = conn or self._conn(create=False)
        if conn is None:
            return None
        try:
            return conn.execute('SELECT * FROM solves WHERE id = ?', (ident,)).fetchone()
        finally:
            if own:
                conn.close()

    def _rows(self, where='', args=()):
        conn = self._conn(create=False)
        if conn is None:
            return []
        try:
            return conn.execute(f'SELECT * FROM solves {where} ORDER BY started DESC, id', args).fetchall()
        finally:
            conn.close()

    def _set(self, ident, **cols):
        conn = self._conn()
        try:
            conn.execute(f'UPDATE solves SET {", ".join(k + " = ?" for k in cols)} WHERE id = ?', (*cols.values(), ident))
        finally:
            conn.close()

    def dir(self, row):
        return self.base / row['path']

    def recover(self):
        """Solves that were queued or running when the server last stopped are interrupted, not lost."""
        if self._recovered:
            return
        self._recovered = True
        for row in self._rows("WHERE status IN ('queued', 'running')"):
            if self.remote is not None and self.remote.live(row['id']):       # waiting for, or running on, the card: the line outlives this process
                continue
            info = self.state_info(row)
            note = (f'Interrupted when the server stopped. Resume continues exactly from the last checkpoint (iteration {info["iterations"]}).'
                    if info else 'Interrupted before the first checkpoint was written, so Resume restarts it from scratch.')
            self._set(row['id'], status='interrupted', note=note, iterations=info['iterations'] if info else 0)

    def state_info(self, row):
        path = self.dir(row) / 'state.gz'
        try:
            with gzip.open(path, 'rb') as f:
                return json.loads(f.readline())
        except (OSError, ValueError, EOFError):
            return None

    def _emit(self, event, ident, engine, street, wait=None, run=None):
        """Server mode: one line for the admin's usage figures (asked for, finished, failed, cancelled; processor or card). Never raises."""
        if self.events is not None:
            try:
                self.events(event, ident, engine, street, wait, run)
            except Exception:
                pass

    # ---- views
    def view(self, row, job=None):
        job = job or self.jobs.get(row['id'])
        out = {k: row[k] for k in ('id', 'hand_ref', 'source', 'title', 'street', 'engine', 'status', 'stop_reason', 'started',
                                   'finished', 'iterations', 'exploitability_pct', 'target_pct', 'budget_seconds', 'seconds', 'note')}
        out['reached_target'] = row['exploitability_pct'] is not None and row['exploitability_pct'] <= row['target_pct']
        out['kind'], out['parent_id'], out['parent_node'] = row['kind'], row['parent_id'], row['parent_node']
        spec = json.loads(row['inputs_json']).get('spec', {})
        out['locked'] = bool(spec.get('locks'))
        out['lock_nodes'] = sorted(spec.get('locks', {}))
        if spec.get('start') is not None or row['kind'] in ('resolve', 'size'):
            out['frozen_ranges'] = True
        stored = json.loads(row['compute_json'] or '{}')
        out['compute'] = {**stored, 'label': sc.describe(stored)} if stored else {'engine': 'python', 'label': 'pure Python'}
        out['where'] = 'card' if stored.get('queue') else 'server'
        if stored.get('queue') and stored:
            out['compute']['label'] += ', solved through the graphics card queue'
        remote = self.remote.state(row['id']) if job is None and row['status'] in LIVE and self.remote is not None and stored.get('queue') else None
        if remote is not None:
            self._remote_view(out, row, remote, stored)
        elif job is not None and row['status'] in LIVE:
            with job.lock:
                info = dict(job.info)
            out['status'] = 'stopping' if job.status == 'running' and job.stop.is_set() else job.status
            out.update(iterations=info['iterations'], seconds=round(info['elapsed'], 1), exploitability_pct=info['expl_pct'],
                       memory_mb=round(info['memory_mb']), history=info['history'][-HISTORY_POINTS:])
            with job.lock:
                out['compute'] = {**out['compute'], 'engine': job.compute['engine'], 'dtype': info.get('dtype') or job.compute['dtype'],
                                  'label': sc.label({**job.compute, 'dtype': info.get('dtype') or job.compute['dtype']}),
                                  'device': info.get('device'), 'log': list(job.log)[-12:]}
            if job.status == 'running':
                out['eta_seconds'] = turnjobs.eta(info['history'], info['iterations'], info['elapsed'], job.target_pct)
            with self.lock:
                if job in self.queue:
                    out['queue_position'] = list(self.queue).index(job) + 1
        else:
            out['history'] = json.loads(row['progress_json'])[-HISTORY_POINTS:]
            info = self.state_info(row)
            out['resumable'] = row['status'] in RESUMABLE
            out['has_state'] = info is not None
            if self.remote is not None and row['status'] in ('done', 'stopped') and row['kind'] == 'solve' and row['exploitability_pct'] is not None \
                    and row['note'] != LINKED_NOTE and info is not None:
                out['feedback'] = {'ask': self.remote.feedback_asked(row['id'])}      # "Was this solve useful?" shows once per solve (siteapi, account/solve-feedback)
        return out

    def _remote_view(self, out, row, remote, stored):
        """A live solve on the graphics card queue: waiting (place in line, an estimate) or running (what the worker last reported)."""
        waiting = remote['state'] == 'queued'
        out['status'] = 'queued' if waiting else 'running'
        out['card'] = {k: remote.get(k) for k in ('state', 'position', 'estimate_seconds', 'hold', 'online', 'offline_text', 'device', 'requeues')}
        out['card']['estimate_note'] = ('An estimate from how long the last solves took on the card; it can be well off.' if remote.get('estimate_seconds') is not None else '')
        out['resumable'], out['has_state'] = False, self.state_info(row) is not None
        if waiting:
            out['queue_position'] = remote['position']
            out['history'] = json.loads(row['progress_json'])[-HISTORY_POINTS:]
            return
        got = remote.get('progress') or {}
        before = row['seconds'] or 0.0
        out.update(iterations=got.get('iterations', row['iterations'] or 0), seconds=round(max(before, got.get('seconds', before)), 1),
                   exploitability_pct=got.get('exploitability_pct'), history=(got.get('history') or json.loads(row['progress_json']))[-HISTORY_POINTS:])
        log = [[_now(), got['note']]] if got.get('note') else []
        out['compute'] = {**out['compute'], 'device': {'name': remote.get('device')}, 'log': log}
        out['eta_seconds'] = turnjobs.eta(out['history'], out['iterations'], out['seconds'], row['target_pct']) if out['history'] else None

    def list(self, data):
        self.recover()
        ref = data.get('hand_ref')
        where, args = ('WHERE hand_ref = ?', (ref,)) if isinstance(ref, str) else ('', ())
        return {'solves': [self.view(r) for r in self._rows(where, args)[:300]]}

    def status(self, data):
        self.recover()
        row = self._row(self._id(data))
        if row is None:
            raise ValueError('That solve no longer exists.')
        return self.view(row)

    def active(self, data=None):
        self.recover()
        rows = [r for r in self._rows("WHERE status IN ('queued', 'running')")]
        return {'active': [self.view(r) for r in rows]}

    @staticmethod
    def _id(data):
        ident = data.get('solve')
        if type(ident) is not str or not ident.isalnum() or len(ident) > 40:
            raise ValueError('That is not a solve')
        return ident

    # ---- which engine
    def _request(self, data, row=None):
        """(setting, dtype, allow_gpu) for a request. Server mode: the admin's setting and the plan decide, not the request.
        A resume that names no engine keeps what the solve was started with."""
        if self.policy is not None:
            p = self.policy()
            return p['setting'], p.get('dtype'), bool(p.get('allow_gpu', False))
        if 'engine' not in data and row is not None:
            stored = json.loads(row['compute_json'] or '{}')
            return stored.get('setting', 'auto'), stored.get('dtype'), True
        setting, dtype = sc.clean_request(data)
        return setting, dtype, True

    def _limit_engine(self, setting):
        """Which engine's hand limit a request is first checked against: the widest one that may be used (choose() then checks the one picked)."""
        if setting == 'python' or ab.numpy() is None:
            return 'python'
        if setting == 'gpu' or (setting == 'auto' and (ab.available().get('gpu'))):
            return 'gpu'
        return 'numpy'

    def _array_ok(self, setting):
        return setting != 'python' and ab.numpy() is not None

    def _choose(self, spec, data, row=None, state=None):
        setting, dtype, allow_gpu = self._request(data, row)
        return sc.choose(spec, setting, dtype, self.selftest_dir, allow_gpu, state)

    @staticmethod
    def _where(data):
        where = data.get('where', 'server')
        if where not in ('server', 'card'):
            raise ValueError('A solve runs on this server (processor) or in the graphics card queue.')
        return where

    def _card_choice(self, spec, data, state=None):
        """The engine record of a solve queued for the graphics card. The server has no card to ask, so this checks only what it can: the plan, the
        card's hand limits, the size of the saved state. The number type is the administrator's (default float32 on the card), or the one a saved
        state already has; the worker builds exactly that, so results do not depend on the machine."""
        if self.remote is None:
            raise ValueError('The graphics card queue is only available on the site, not in the local app.')
        offer = self.remote.offer()
        if not offer['allowed']:
            raise ValueError(offer['reason'])
        street = spec['street']
        limits = se.combo_limits('gpu')
        widest = max(len(h) for h in se.hands_of(spec, 'gpu')[1])
        if widest > limits[street]:
            raise ValueError(f'A range has {widest} hands after removing the board and the graphics card takes at most {limits[street]} per side on the {street}. Narrow the range.')
        from . import arrayengine, gpuqueue
        if gpuqueue.state_values(spec) * 8 > gpuqueue.STATE_BYTES:
            raise ValueError(f'This solve is too large for the graphics card queue (its saved state would pass {gpuqueue.STATE_BYTES // 10 ** 6} MB). '
                             'Use fewer bet sizes, narrower ranges or an earlier street.')
        dtype = (state or {}).get('dtype', 'float64') if state else None
        notes = []
        if dtype is None:
            dtype = self.remote.dtype() or 'float32'
            if dtype not in ('float32', 'float64'):
                dtype = 'float32'
        else:
            notes.append(f'The saved state is {dtype}, so this solve continues in {dtype}.')
        return {'setting': 'card', 'engine': 'gpu', 'dtype': dtype, 'compact': False, 'auto_compact': False, 'reason': 'Queued for the graphics card.',
                'notes': notes, 'units': arrayengine.units_of(spec, 'gpu'), 'remote': True}

    def compute_info(self, data=None):
        """What the engine setting shows: installed libraries, the self-test, the setting in force, and (server mode) who decides."""
        setting = (self.policy()['setting'] if self.policy is not None else (data or {}).get('engine', 'auto'))
        info = ab.diagnostics(self.selftest_dir, setting if setting in ab.SETTINGS else 'auto')
        info['chosen_by_admin'] = self.policy is not None
        info['can_run_selftest'] = self.policy is None or bool(self.policy().get('can_run_selftest'))
        info['selftest_running'] = sc.self_test(self.selftest_dir).running()
        info['limits_array'] = dict(se.MAX_COMBOS_ARRAY) if ab.numpy() is not None else dict(se.MAX_COMBOS)
        info['limits_gpu'] = se.combo_limits('gpu') if ab.numpy() is not None else dict(se.MAX_COMBOS)
        if self.policy is not None:
            info['allow_gpu'] = bool(self.policy().get('allow_gpu', False))
        if self.remote is not None:                                        # server mode: where a solve can run (the page draws the choice only when 'allowed')
            info['card_queue'] = self.remote.offer()
        return info

    def gpu_check(self, data=None):
        """Start the GPU self-test as a background job (its own process); the page polls gpu-status for the report."""
        if self.policy is not None and not self.policy().get('can_run_selftest'):
            raise ValueError('Only the site administrator can run the GPU self-test.')
        return sc.self_test(self.selftest_dir).start()

    def gpu_status(self, data=None):
        return {**sc.self_test(self.selftest_dir).status(), 'selftest': ab.selftest_status(self.selftest_dir)}

    # ---- planning a solve for a hand
    def _hand(self, data):
        source = data.get('source')
        if source not in ('played', 'library'):
            raise ValueError('source must be played or library')
        out = self.opener(source, data)
        ref = f"{data['session']}/{data['id']}" if source == 'played' else data['id']
        return source, ref, out

    def plan(self, data):
        self.recover()
        source, ref, out = self._hand(data)
        start = data.get('start')
        plan = sh.analyze(out, start if start in se.STREETS else None)
        stored = [self.view(r) for r in self._rows('WHERE hand_ref = ?', (ref,)) if r['kind'] not in DERIVED and '"start"' not in r['inputs_json']]  # a re-solved sub-tree is opened from its parent
        if not plan['solvable']:
            return {'solvable': False, 'reason': plan['reason'], 'hand_ref': ref, 'source': source, 'solves': stored,
                    **({'no_solver': True} if plan.get('no_solver') else {})}
        if list(plan['streets']) != list(se._streets_from(plan['street'])):       # the solver's tree needs every street from the start to the river
            last = plan['streets'][-1]
            return {'solvable': False, 'hand_ref': ref, 'source': source, 'solves': stored,
                    'reason': f'The hand ended on the {last}, before the river, so there is no complete line to solve. A solve needs a hand that reached the river.'}
        limit = se.MAX_COMBOS[plan['street']]
        streets, notes = sh.fit_streets(plan, sh.default_streets(plan, **self._defaults(plan['street'])))
        suggestion = sh.suggest_ranges(plan, self.charts_marked(), limit)
        spec = sh.build_spec(plan, suggestion['oop'], suggestion['ip'], streets)
        mapping = sh.map_line(spec, plan)
        kind, text = sh.line_report(mapping)
        return {'solvable': True, 'hand_ref': ref, 'source': source, 'plan': plan, 'streets': streets, 'street_notes': notes,
                'ranges': {'oop': suggestion['oop'], 'ip': suggestion['ip'], 'sources': suggestion['sources'],
                           'notes': suggestion['notes'], 'limit': limit},
                'line': {'kind': kind, 'text': text, 'steps': [{k: m.get(k) for k in ('frame', 'street', 'side', 'kind', 'status', 'exact', 'note')}
                                                              for m in mapping]},
                'limits': {'combos': se.MAX_COMBOS, 'sizes': list(se.SIZE_LIMITS)}, 'solves': stored,
                'compute': self.compute_info(data),
                'targets': list(TARGETS), 'floor': se.RANGE_FLOOR, 'honest': sh.HONEST}

    @staticmethod
    def _defaults(street):
        if street == 'flop':
            return {'bet_defaults': (0.5,), 'raise_defaults': (), 'max_raises': 0}
        return {}

    def _spec_for(self, data, plan):
        spec = data.get('spec')
        if not isinstance(spec, dict):
            raise ValueError('The solve inputs are missing')
        spec = dict(spec)
        if spec.get('street') != plan['street'] or spec.get('board') != plan['board'] or spec.get('pot') != plan['pot'] \
                or spec.get('stack') != plan['stack']:
            raise ValueError('These inputs do not match the hand (street, board, pot and stack come from the hand).')
        for side in ('oop', 'ip'):
            if isinstance(spec.get(side), dict):
                spec[side] = sh.force_hands(spec[side], plan['sides'][side]['cards'])
        spec = se.normalize(spec)
        setting = self._request(data)[0]
        se.hands_of(spec, self._limit_engine(setting))
        se.estimate_trees(spec)
        return spec

    def estimate(self, data):
        spec = se.normalize(data.get('spec'))
        setting, dtype, allow_gpu = self._request(data)
        se.hands_of(spec, self._limit_engine(setting))
        se.estimate_trees(spec)
        choice = sc.choose(spec, setting, dtype, self.selftest_dir, allow_gpu)
        out = estimate(spec, target_of(data), budget_of(data), choice['engine'])
        out['compute'] = sc.plan_line(spec, choice, out)
        out['memory_mb'] = out['compute']['memory_mb']
        if out['compute']['engine'] != 'python':
            out['seconds_per_iteration'] = out['compute']['seconds_per_iteration']
            out['seconds'] = round(out['seconds_per_iteration'] * out['iterations_estimate'], 1)
            out.pop('over_budget', None)
            if budget_of(data) is not None and out['seconds'] > budget_of(data):
                out['over_budget'] = True
        if data.get('source') in ('played', 'library'):               # say whether the real line is in this tree
            try:
                _, _, hand = self._hand(data)
                plan = sh.analyze(hand, spec['street'])
                if plan['solvable']:
                    kind, text = sh.line_report(sh.map_line(spec, plan))
                    out['line'] = {'kind': kind, 'text': text}
            except (ValueError, KeyError):
                pass
        return out

    # ---- starting, resuming, stopping, deleting
    def start(self, data, kind='solve', parent=None, parent_node=None):
        self.recover()
        source, ref, out = self._hand(data)
        plan = sh.analyze(out, data.get('spec', {}).get('street') if isinstance(data.get('spec'), dict) else None)
        if not plan['solvable']:
            raise ValueError(plan['reason'])
        spec = self._spec_for(data, plan)
        target, budget = target_of(data), budget_of(data)
        digest = se.digest_of(spec)
        card = self._where(data) == 'card'
        pick = (lambda row=None, state=None: self._card_choice(spec, data, state)) if card else (lambda row=None, state=None: self._choose(spec, data, row, state))
        fresh = pick()                                                # an engine that cannot be used is refused before anything is queued
        with self.lock:
            same = [r for r in self._rows('WHERE inputs_digest = ?', (digest,)) if r['kind'] == kind]
            for row in same:                                          # the same game is already waiting or running
                if row['status'] in LIVE and row['hand_ref'] == ref:
                    return {**self.view(row), 'reused': True}
            mine = next((r for r in same if r['hand_ref'] == ref and r['status'] in RESUMABLE), None)
            done = next((r for r in same if r['status'] in ('done', 'stopped') and r['exploitability_pct'] is not None
                         and r['exploitability_pct'] <= target and self.state_info(r)), None)
            if done is not None and mine is None:                     # the same game, solved for another hand: link it
                return {**self._link(done, ref, source, plan, spec, data), 'reused': True}
            if mine is not None:
                if mine['exploitability_pct'] is not None and mine['exploitability_pct'] <= target and mine['status'] in ('done', 'stopped'):
                    self._refresh_plan(mine, plan, spec)
                    return {**self.view(self._row(mine['id'])), 'reused': True}
                return self._enqueue(mine, spec, plan, target, budget, resume=True, choice=pick(mine, self.state_info(mine)))
            donor = next((r for r in same if r['status'] in RESUMABLE and self.state_info(r)), None)
            choice = pick(donor, self.state_info(donor)) if donor is not None else fresh
            row = self._create(source, ref, plan, spec, digest, target, budget, data.get('title') or plan['title'], kind, parent, parent_node)
            if donor is not None:                                     # continue the game another hand left unfinished
                shutil.copyfile(self.dir(donor) / 'state.gz', self.dir(row) / 'state.gz')
                self._set(row['id'], note=f'Continues from a stored solve of the same inputs (iteration {self.state_info(row)["iterations"]}).')
                row = self._row(row['id'])
            return self._enqueue(row, spec, plan, target, budget, resume=donor is not None, choice=choice)

    def _create(self, source, ref, plan, spec, digest, target, budget, title, kind='solve', parent=None, parent_node=None):
        ident = secrets.token_hex(6)
        path = self.base / ident
        path.mkdir(parents=True, exist_ok=True)
        conn = self._conn()
        try:
            conn.execute('INSERT INTO solves (id, hand_ref, source, title, street, inputs_json, inputs_digest, engine, engine_version,'
                         ' status, started, target_pct, budget_seconds, path, kind, parent_id, parent_node) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (ident, ref, source, str(title)[:120], plan['street'],
                          json.dumps({'spec': spec, 'plan': plan}, sort_keys=True), digest, spec['street'],
                          se.ENGINE_VERSION[spec['street']], 'queued', _now(), target, budget, ident, kind, parent, parent_node))
        finally:
            conn.close()
        return self._row(ident)

    def _emit_finished(self):
        """A solve now has a stored result: tell the site's counters (server mode). The day is today on the server's calendar."""
        from . import activity as activity_module
        self.history.emit('solves', activity_module.local_day(self.history.clock())[0])

    def _link(self, donor, ref, source, plan, spec, data):
        """A new row for another hand that shares a stored solve (same inputs). No recomputation."""
        ident = secrets.token_hex(6)
        conn = self._conn()
        try:
            conn.execute('INSERT INTO solves (id, hand_ref, source, title, street, inputs_json, inputs_digest, engine, engine_version,'
                         ' status, stop_reason, started, finished, iterations, exploitability_pct, target_pct, budget_seconds, seconds,'
                         ' path, progress_json, note, compute_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (ident, ref, source, str(data.get('title') or plan['title'])[:120], plan['street'],
                          json.dumps({'spec': spec, 'plan': plan}, sort_keys=True), donor['inputs_digest'], donor['engine'],
                          donor['engine_version'], 'done', donor['stop_reason'], _now(), _now(), donor['iterations'],
                          donor['exploitability_pct'], donor['target_pct'], donor['budget_seconds'], donor['seconds'],
                          donor['path'], donor['progress_json'], LINKED_NOTE, donor['compute_json']))
        finally:
            conn.close()
        self._emit_finished()
        return self.view(self._row(ident))

    def _refresh_plan(self, row, plan, spec):
        self._set(row['id'], inputs_json=json.dumps({'spec': spec, 'plan': plan}, sort_keys=True))

    def _enqueue(self, row, spec, plan, target, budget, resume, choice):
        if choice.get('remote'):
            return self._enqueue_remote(row, spec, plan, target, budget, resume, choice)
        ident = row['id']
        job = Job(ident, spec, plan, target, budget)
        job.kind = row['kind']
        job.compute = choice
        job.note(f"Engine: {sc.label(choice)}. {choice['reason']}")
        for n in choice['notes']:
            job.note(n)
        self.jobs[ident] = job
        note = row['note'] if resume else ''
        if resume and not self.state_info(row):
            note = 'Restarted from scratch: no checkpoint had been written.'
            self._set(ident, iterations=0, seconds=0, progress_json='[]', stop_reason='restarted')
        elif resume:
            note = note or f'Resumed from the saved state at iteration {self.state_info(row)["iterations"]}.'
        self._set(ident, status='queued', target_pct=target, budget_seconds=budget, finished=None, note=note,
                  inputs_json=json.dumps({'spec': spec, 'plan': plan}, sort_keys=True),
                  compute_json=json.dumps(sc.record(choice, log=job.log)))
        self.queue.append(job)
        self._emit('asked', ident, 'processor', spec['street'])
        self._wake()
        return {**self.view(self._row(ident), job), 'reused': False}

    def _enqueue_remote(self, row, spec, plan, target, budget, resume, choice):
        """The same row and folder as a solve on this server, but the line is the site's graphics card queue (gpuqueue.py). A saved state goes along
        with the job when it can (an exact one of the number type the card will use, small enough); otherwise it restarts and says so."""
        from . import gpuqueue
        ident = row['id']
        self.jobs.pop(ident, None)
        info = self.state_info(row)
        path = self.dir(row) / 'state.gz'
        sendable = info is not None and info.get('format', 1) == 1 and info.get('dtype', 'float64') == choice['dtype'] and path.stat().st_size <= gpuqueue.CHECKPOINT_BYTES
        note = row['note'] if resume else ''
        if resume and not sendable:
            note = ('Restarted from scratch: no checkpoint had been written.' if info is None else
                    'Restarted from scratch on the graphics card: the saved state is too large to send, compact, or has another number type.')
            self._set(ident, iterations=0, seconds=0, progress_json='[]', stop_reason='restarted')
        elif resume:
            note = note or f'Resumed from the saved state at iteration {info["iterations"]}.'
        record = sc.record(choice)
        record.update(queue=True, versions={})
        self._set(ident, status='queued', target_pct=target, budget_seconds=budget, finished=None, note=note,
                  inputs_json=json.dumps({'spec': spec, 'plan': plan}, sort_keys=True), compute_json=json.dumps(record))
        try:
            self.remote.enqueue(ident, spec['street'], budget, gpuqueue.state_values(spec) * 8 / 1e6, choice['dtype'], sendable)
        except Exception:
            self._set(ident, status='stopped', stop_reason='stopped', note='It could not be put in the graphics card line.', finished=_now())
            raise
        self._emit('asked', ident, 'card', spec['street'])
        return {**self.view(self._row(ident)), 'reused': False}

    def resume(self, data):
        self.recover()
        with self.lock:
            row = self._row(self._id(data))
            if row is None:
                raise ValueError('That solve no longer exists.')
            if row['status'] not in RESUMABLE:
                raise ValueError('Only a finished, stopped or interrupted solve can be continued.')
            inputs = json.loads(row['inputs_json'])
            target = target_of(data) if 'target' in data else row['target_pct']
            budget = budget_of(data) if 'budget' in data else row['budget_seconds']
            spec = se.normalize(inputs['spec'])
            state = self.state_info(row)
            choice = self._card_choice(spec, data, state) if self._where(data) == 'card' else self._choose(spec, data, row, state)
            return self._enqueue(row, inputs['spec'], inputs['plan'], target, budget, resume=True, choice=choice)

    def switch(self, data):
        """A solve that is still waiting for the graphics card runs on this server's processor instead (it keeps its place only on the new line)."""
        with self.lock:
            row = self._row(self._id(data))
            if row is None:
                raise ValueError('That solve no longer exists.')
            if row['status'] not in LIVE or self.remote is None or not self.remote.live(row['id']):
                raise ValueError('That solve is not waiting for the graphics card.')
            if self.remote.cancel(row['id'], only_queued=True) is None:
                raise ValueError('It has already started on the graphics card. Cancel it, or let it finish.')
            self._emit('cancelled', row['id'], 'card', row['street'])
            inputs = json.loads(row['inputs_json'])
            state = self.state_info(row)
            choice = self._choose(se.normalize(inputs['spec']), {k: v for k, v in data.items() if k != 'where'}, row, state)
            budget = budget_of(data) if 'budget' in data else row['budget_seconds']
            out = self._enqueue(row, inputs['spec'], inputs['plan'], row['target_pct'], budget, resume=False, choice=choice)
            self._set(row['id'], note='Moved from the graphics card line to this server\'s processor.')
            return {**self.view(self._row(row['id'])), 'reused': False}

    def stop(self, data):
        with self.lock:
            ident = self._id(data)
            job = self.jobs.get(ident)
            row = self._row(ident)
            if row is None:
                raise ValueError('That solve no longer exists.')
            if job is not None and job in self.queue:
                self.queue.remove(job)
                self._set(ident, status='stopped', stop_reason='stopped', note='Removed from the queue before it started.')
                self._emit('cancelled', ident, 'processor', row['street'])
            elif job is not None and row['status'] == 'running':
                job.stop.set()
            elif job is None and row['status'] in LIVE and self.remote is not None:
                was = self.remote.cancel(ident)               # on the card there is nothing to keep from a run that did not finish: the owner cancels
                if was is not None:
                    self._set(ident, status='stopped', stop_reason='stopped', finished=_now(),
                              note=('Removed from the graphics card line before it started.' if was == 'queued' else
                                    'Cancelled while it was running on the graphics card. Nothing from that run was kept; Continue starts again from the last saved state, or from the beginning when there is none.'))
                    self._emit('cancelled', ident, 'card', row['street'])
            return self.view(self._row(ident), job)

    def delete(self, data):
        with self.lock:
            ident = self._id(data)
            row = self._row(ident)
            if row is None:
                raise ValueError('That solve no longer exists.')
            job = self.jobs.get(ident)
            if job is None and row['status'] in LIVE and self.remote is not None and self.remote.cancel(ident) is not None:
                self._emit('cancelled', ident, 'card', row['street'])      # taken out of the card line (or off the card) first; the worker is told on its next report
            if job is not None and row['status'] == 'running':
                job.delete_after = True
                job.stop.set()
                return {'deleted': False, 'stopping': True}
            if job is not None and job in self.queue:
                self.queue.remove(job)
            self.jobs.pop(ident, None)
            self._remove(row)
            return {'deleted': True}

    def _remove(self, row):
        conn = self._conn()
        try:
            conn.execute('DELETE FROM solves WHERE id = ?', (row['id'],))
            shared = conn.execute('SELECT 1 FROM solves WHERE path = ?', (row['path'],)).fetchone()
        finally:
            conn.close()
        folder = self.dir(row)
        if not shared and folder.is_dir() and folder.parent == self.base:
            shutil.rmtree(folder, ignore_errors=True)
        else:
            for f in (*folder.glob(f'overlay-{row["id"]}.json'), *folder.glob(f'overlay-{row["id"]}.json.gz')):
                f.unlink(missing_ok=True)
        if self.loaded and self.loaded[0] == row['path'] and not shared:
            self.loaded = None

    # ---- the worker
    def _wake(self):
        if self.worker is None or not self.worker.is_alive():
            self.worker = threading.Thread(target=self._work, daemon=True)
            self.worker.start()

    def _work(self):
        while True:
            gate = self.gate
            if gate is not None:
                try:
                    gate.enter(cancelled=lambda: not self.queue)   # a fair turn on the CPU first; the job stays "queued" meanwhile
                except Exception:                                  # the line emptied while waiting
                    with self.lock:
                        if not self.queue:
                            return
                    continue
            with self.lock:
                if not self.queue:
                    if gate is not None:
                        gate.leave()
                    return
                job = self.queue.popleft()
                job.status = 'running'
            try:
                self._execute(job)
            except BaseException as exc:                           # a failure is shown on the page, never lost
                with job.lock:
                    job.status = 'error'
                    job.error = str(exc) if isinstance(exc, ValueError) else f'The solver stopped unexpectedly ({exc.__class__.__name__}: {exc}).'
                self._set(job.id, status='error', note=job.error, finished=_now())
                self._emit('failed', job.id, 'processor', job.spec['street'], job.run_began - job.created if job.run_began else None)
            finally:
                if gate is not None:
                    gate.leave()
                job.engine = None
                if job.delete_after:
                    row = self._row(job.id)
                    if row is not None:
                        with self.lock:
                            self.jobs.pop(job.id, None)
                            self._remove(row)

    @staticmethod
    def _array_options(choice):
        if choice['engine'] == 'python':
            return {}
        return {'compact': bool(choice.get('compact')), 'auto_compact': bool(choice.get('auto_compact'))}

    def _make_engine(self, job):
        """The engine of this job. A choice that cannot be built now (the card went away, no memory) is reported in the job log and
        falls back to the CPU only when the person did not insist on it (Automatic); an explicit choice stops with the reason."""
        choice = job.compute
        try:
            engine = se.make_engine(job.spec, choice['engine'], choice['dtype'], **self._array_options(choice))
        except (ab.BackendUnavailable, se.SpecError) as exc:
            if choice['setting'] != 'auto' or choice['engine'] == 'python':
                raise ValueError(str(exc)) from None
            fallback = 'numpy' if choice['engine'] == 'gpu' and ab.numpy() is not None else 'python'
            job.note(f'{sc.label(choice)} could not be used ({exc}); continuing on {fallback.replace("numpy", "NumPy").replace("python", "pure Python")}.')
            choice = {**choice, 'engine': fallback, 'dtype': 'float64' if fallback == 'numpy' else None,
                      'notes': choice['notes'] + [f'Fell back from {sc.label(choice)}: {exc}']}
            job.compute = choice
            engine = se.make_engine(job.spec, choice['engine'], choice['dtype'], **self._array_options(choice))
        job.note(f'Built the {sc.label(job.compute)} engine' + (f" ({engine.info()['planned_mb']} MB planned, {engine.info()['device_free_mb']} MB free)"
                                                              if hasattr(engine, 'info') else '') + '.')
        for n in getattr(engine, 'notes', []):
            job.note(n)
        return engine

    def _execute(self, job):
        row = self._row(job.id)
        folder = self.dir(row)
        folder.mkdir(parents=True, exist_ok=True)
        state_path = folder / 'state.gz'
        self._set(job.id, status='running')
        ticket = None
        if job.compute['engine'] == 'gpu' and self.gpu_gate is not None:
            job.note('Waiting for the GPU (it runs one solve at a time).')
            ticket = self.gpu_gate.enter(cancelled=job.stop.is_set)
            if ticket is None:                                       # stopped while waiting
                self._set(job.id, status='stopped', stop_reason='stopped', finished=_now(), note='Stopped while waiting for the GPU.')
                with job.lock:
                    job.status = 'stopped'
                return
            job.note('Got the GPU.')
        job.gpu_started = perf_counter() if job.compute['engine'] == 'gpu' else None
        try:
            self._run(job, row, folder, state_path)
        finally:
            job.gpu_seconds = job.gpu_elapsed()
            job.gpu_started = None
            if ticket is not None:
                self.gpu_gate.leave()

    def _run(self, job, row, folder, state_path):
        engine = self._make_engine(job)
        job.engine = engine
        before = row['seconds'] or 0.0
        history = json.loads(row['progress_json'])
        note = row['note']
        if state_path.exists() and row['stop_reason'] != 'restarted':
            try:
                stored = se.read_state(engine, state_path)
                if stored.get('format', 1) != 1:
                    note = (note + ' ' if note else '') + 'Continued from a compact stored state: the numbers moved by at most the stated bound, so this is not bit for bit the same as an uninterrupted solve.'
            except Exception:                                      # an unreadable file: start again, and say so
                engine.close()
                engine = self._make_engine(job)
                job.engine = engine
                before, history = 0.0, []
                note = 'The saved state could not be read, so this solve restarted from scratch.'
        pot = engine.pot
        started = job.run_began = perf_counter()
        deadline = started + job.budget if job.budget else None
        check_time = per_iter = check_cost = 0.0
        next_check = engine.iterations + (3 if engine.iterations == 0 else 1)
        last_cp, reason, last_info = started, 'time', 0.0
        try:
            while True:
                t0 = perf_counter()
                engine.iterate()
                per_iter = max(per_iter * 0.9, perf_counter() - t0)
                it = engine.iterations
                hit = False
                if it >= next_check:
                    c0 = perf_counter()
                    expl = engine.quick_exploitability()
                    check_cost = perf_counter() - c0
                    check_time += check_cost
                    pct = expl / pot * 100
                    history.append([it, round(before + perf_counter() - started - check_time, 2), round(pct, 4)])
                    hit = pct <= job.target_pct
                    next_check = it + max(1 if it < 20 else 2, int(check_cost * 8 / max(per_iter, 1e-9)))
                extra = {}
                if hasattr(engine, 'info') and perf_counter() - last_info > 1.0:
                    last_info = perf_counter()
                    info = engine.info()
                    extra = {'dtype': info['dtype'], 'device': {'free_mb': info['device_free_mb'], 'total_mb': info['device_total_mb'],
                                                               'planned_mb': info['planned_mb']} if job.compute['engine'] == 'gpu' else None}
                    for n in info.get('notes') or []:
                        job.note(n)
                job.progress(iterations=it, elapsed=before + perf_counter() - started, memory_mb=se.memory_mb(),
                             expl_pct=history[-1][2] if history else None, history=history[-HISTORY_POINTS:], **extra)
                if hit:
                    reason = 'target'
                    break
                if job.stop.is_set():
                    reason = 'stopped'
                    break
                if deadline and perf_counter() + 4 * per_iter + check_cost > deadline:
                    break
                if job.want_overlay and perf_counter() - job.partial_at > max(5.0, 8 * job.partial_cost):
                    self._partial(job, engine, before + perf_counter() - started, history)
                if perf_counter() - last_cp >= self.checkpoint_seconds:
                    se.write_state(engine, state_path)
                    self._set(job.id, iterations=it, seconds=before + perf_counter() - started, progress_json=json.dumps(history[-400:]))
                    last_cp = perf_counter()
            seconds = before + perf_counter() - started
            if job.status == 'running':
                self._finish(job, engine, reason, seconds, history, note, state_path, folder)
        finally:
            engine.close()

    def _partial(self, job, engine, seconds, history):
        began = perf_counter()
        engine.finalize('running', seconds)
        info = {'id': job.id, 'partial': True, 'iterations': engine.iterations, 'seconds': round(seconds, 1),
                'target_pct': job.target_pct, 'status': 'running'}
        if job.kind in DERIVED or job.spec.get('start') is not None:
            with job.lock:
                job.want_overlay = False
            return
        overlay = sh.overlay(engine, job.spec, job.plan, sh.map_line(job.spec, job.plan), info)
        overlay['info']['exploitability_pct'] = overlay['exploitability']['pct_pot']
        with job.lock:
            job.partial, job.partial_at, job.want_overlay = overlay, perf_counter(), False
        job.partial_cost = perf_counter() - began

    def _finish(self, job, engine, reason, seconds, history, note, state_path, folder):
        engine.finalize(reason, seconds)
        head = engine.header()
        pct = head['exploitability']['pct_pot']
        se.write_state(engine, state_path, codec=self.store_codec())
        status = 'stopped' if reason == 'stopped' else 'done'
        info = {'id': job.id, 'partial': False, 'iterations': engine.iterations, 'seconds': round(seconds, 1),
                'target_pct': job.target_pct, 'status': status, 'stop_reason': reason, 'exploitability_pct': pct}
        if job.kind not in DERIVED and job.spec.get('start') is None:
            overlay = sh.overlay(engine, job.spec, job.plan, sh.map_line(job.spec, job.plan), info)
            self._write_overlay(folder, job.id, overlay)
        self._set(job.id, status=status, stop_reason=reason, finished=_now(), iterations=engine.iterations,
                  exploitability_pct=pct, seconds=seconds, progress_json=json.dumps(history[-400:]), note=note,
                  compute_json=json.dumps(sc.record(job.compute, engine, job.gpu_elapsed(), job.log)))
        self._emit_finished()
        self._emit('finished', job.id, 'processor', job.spec['street'], max(0.0, (job.run_began or job.created) - job.created),
                   max(0.0, perf_counter() - (job.run_began or perf_counter())))
        with job.lock:                                              # the table is right before anyone can see "done"
            job.info.update(iterations=engine.iterations, expl_pct=pct, elapsed=seconds)
            job.status = status
            job.partial = None

    @staticmethod
    def _write_overlay(folder, ident, overlay):
        # Kept gzip-compressed (older solves have a plain overlay-<id>.json, which is still read).
        tmp = folder / f'.overlay-{ident}.tmp'
        with gzip.open(tmp, 'wb', compresslevel=6) as f:
            f.write(json.dumps(overlay, allow_nan=False).encode('utf-8'))
        tmp.replace(folder / f'overlay-{ident}.json.gz')
        (folder / f'overlay-{ident}.json').unlink(missing_ok=True)

    @staticmethod
    def _read_overlay(folder, ident):
        """The stored overlay (compressed or the older plain file), or None."""
        packed, plain = folder / f'overlay-{ident}.json.gz', folder / f'overlay-{ident}.json'
        if packed.is_file():
            with gzip.open(packed, 'rb') as f:
                return json.loads(f.read().decode('utf-8'))
        if plain.is_file():
            return json.loads(plain.read_text(encoding='utf-8'))
        return None

    # ---- reading answers
    def overlay(self, data):
        """The solved line for one solve: stored (instant), or a partial one while it runs."""
        self.recover()
        ident = self._id(data)
        row = self._row(ident)
        if row is None:
            raise ValueError('That solve no longer exists.')
        if row['kind'] in DERIVED or json.loads(row['inputs_json'])['spec'].get('start') is not None:
            return {'solve': self.view(row), 'overlay': None, 'pending': False,
                    'note': 'A re-solved sub-tree has no hand laid over it. Open it in the Solved hands viewer.'}
        job = self.jobs.get(ident)
        if row['status'] in LIVE and job is not None:
            job.want_overlay = True
            with job.lock:
                partial = job.partial
            return {'solve': self.view(row, job), 'overlay': partial, 'pending': partial is None}
        if row['status'] in LIVE and self.remote is not None and self.remote.live(ident):      # on the card: there is no partial answer here until it finishes
            return {'solve': self.view(row), 'overlay': None, 'pending': True}
        folder = self.dir(row)
        overlay = self._read_overlay(folder, ident)
        if overlay is None:
            if not (folder / 'state.gz').is_file():
                return {'solve': self.view(row), 'overlay': None, 'pending': False}
            inputs = json.loads(row['inputs_json'])
            engine = self._engine(row)
            info = {'id': ident, 'partial': False, 'iterations': engine.iterations, 'seconds': round(row['seconds'], 1),
                    'target_pct': row['target_pct'], 'status': row['status'], 'stop_reason': row['stop_reason'],
                    'exploitability_pct': row['exploitability_pct']}
            overlay = sh.overlay(engine, inputs['spec'], inputs['plan'], sh.map_line(inputs['spec'], inputs['plan']), info)
            self._write_overlay(folder, ident, overlay)
            overlay = self._read_overlay(folder, ident)
        return {'solve': self.view(row), 'overlay': overlay, 'pending': False}

    def compare(self, data):
        """Two finished solves of the SAME hand side by side (different ranges and/or bet sizes): for each real decision,
        the hero hand's strategy and EV in each solve, and each solve's exploitability and setup."""
        self.recover()
        ids = []
        for key in ('a', 'b'):
            value = data.get(key)
            if type(value) is not str or not value.isalnum() or len(value) > 40:
                raise ValueError('Pick two solves to compare')
            ids.append(value)
        if ids[0] == ids[1]:
            raise ValueError('Pick two different solves to compare')
        rows = []
        for ident in ids:
            row = self._row(ident)
            if row is None:
                raise ValueError('One of those solves no longer exists.')
            if row['status'] in LIVE:
                raise ValueError('A solve that is still running cannot be compared. Wait until it has stopped or finished.')
            rows.append(row)
        if rows[0]['hand_ref'] != rows[1]['hand_ref'] or not rows[0]['hand_ref']:
            raise ValueError('Those solves are of different hands. Compare two solves of the same hand.')
        sides = []
        for row in rows:
            got = self.overlay({'solve': row['id']})['overlay']
            if not got:
                raise ValueError('One of those solves has no saved answer to read.')
            spec = json.loads(row['inputs_json'])['spec']
            sides.append((row, got, spec))

        def setup(row, got, spec):
            cfg = spec.get('streets', {}).get(spec.get('street'), {})
            return {'id': row['id'], 'title': row['title'], 'street': row['street'], 'engine': row['engine'],
                    'status': row['status'], 'iterations': row['iterations'], 'seconds': round(row['seconds'] or 0.0, 1),
                    'exploitability_pct': got['exploitability'].get('pct_pot', row['exploitability_pct']),
                    'exploitability_chips': got['exploitability'].get('chips'),
                    'target_pct': row['target_pct'], 'hands': {'oop': len(got['hands'][0]), 'ip': len(got['hands'][1])},
                    'bets': cfg.get('bets'), 'raises': cfg.get('raises'), 'max_raises': cfg.get('max_raises'),
                    'bb': got['bb'], 'computed_with': sc.describe(json.loads(row['compute_json'] or '{}')),
                    'compute': json.loads(row['compute_json'] or '{}')}

        (ra, ga, sa), (rb, gb, sb) = sides
        decisions = []
        for da, db in zip(ga['decisions'], gb['decisions']):
            if (da['frame'], da['side']) != (db['frame'], db['side']):
                continue

            def mine(d, got):
                m = d.get('mine')
                if not m:
                    return {'status': d.get('status'), 'note': d.get('note')}
                labels = [a['label'] for a in d['node']['actions']]
                return {'status': 'ok', 'actions': labels, 'strategy': m['strategy'], 'ev_bb': m['evs_bb'],
                        'ev': round(m['ev'] / (got['bb'] or 1), 3) if m.get('ev') is not None else None,
                        'best': m['best_label'], 'taken': d['taken_label'], 'given_up_bb': m['given_up_bb'],
                        'too_close': m['too_close']}
            decisions.append({'frame': da['frame'], 'street': da['street'], 'side': da['side'], 'name': da['name'],
                              'position': da['position'], 'taken': da.get('taken_label'),
                              'a': mine(da, ga), 'b': mine(db, gb)})
        locked = self._compare_locks(ra, rb, sa, sb)
        return {'hand_ref': ra['hand_ref'], 'a': setup(ra, ga, sa), 'b': setup(rb, gb, sb), 'decisions': decisions,
                'sides': ga['sides'], **({'locks': locked} if locked else {}),
                'note': 'Both solves are of the same hand but with the ranges and bet sizes shown for each, so their numbers differ '
                        'by assumptions, not only by solver noise. Each solve is exploitable by up to its own figure: differences '
                        'smaller than that are not meaningful.'}

    def given_up(self, player, session=None, refs=None):
        """EV given up by `player` on the hands that have a finished solve, as a total over the solved hands only.
        One solve per hand (the most accurate), only decisions whose real action maps exactly onto the tree.
        `refs` (a set of "<session>/<hand>") limits it to those hands (goals)."""
        best = {}
        for r in self._rows("WHERE status IN ('done', 'stopped') AND exploitability_pct IS NOT NULL AND source = 'played' AND kind = 'solve'"):
            if session and not r['hand_ref'].startswith(session + '/'):
                continue
            if refs is not None and r['hand_ref'] not in refs:
                continue
            old = best.get(r['hand_ref'])
            if old is None or r['exploitability_pct'] < old['exploitability_pct']:
                best[r['hand_ref']] = r
        out = {'hands': 0, 'decisions': 0, 'bb': 0.0, 'worst_exploitability_pct': 0.0}
        for r in best.values():
            try:
                got = self.overlay({'solve': r['id']})['overlay']
            except (OSError, ValueError, KeyError):
                continue
            if not got:
                continue
            mine = [d for d in got['decisions'] if d.get('mine') and not d.get('approximate') and got['sides'][d['side']]['name'] == player]
            if not mine:
                continue
            out['hands'] += 1
            out['decisions'] += len(mine)
            out['bb'] += sum(max(0.0, d['mine']['given_up_bb']) for d in mine)
            out['worst_exploitability_pct'] = max(out['worst_exploitability_pct'], r['exploitability_pct'])
        out['bb'] = round(out['bb'], 2)
        out['worst_exploitability_pct'] = round(out['worst_exploitability_pct'], 3)
        return out

    def _engine(self, row):
        """A finalised engine for a stored solve (kept for the next request)."""
        with self.lock:
            if self.loaded and self.loaded[0] == row['path']:
                return self.loaded[1]
        inputs = json.loads(row['inputs_json'])
        header = self.state_info(row) or {}
        spec = se.normalize(inputs['spec'])
        # a float32 state, or one wider than the pure-Python limits, is opened on the array engine (the views are still written by
        # the pure-Python engine); every other state converts exactly into it
        array = header.get('dtype') == 'float32' or sc.needs_array(spec)
        if array and ab.numpy() is None:
            raise ValueError('This solve was made with NumPy or the GPU and needs NumPy to be opened. Run  python -m pip install numpy  '
                             '(see docs/GPU_SETUP.md).')
        engine = se.make_engine(spec, 'numpy', header.get('dtype', 'float64')) if array else se.make_engine(spec)
        se.read_state(engine, self.dir(row) / 'state.gz')
        engine.finalize(row['stop_reason'] or 'stopped', row['seconds'] or 0.0)
        with self.lock:
            self.loaded = (row['path'], engine)
        return engine

    def node(self, data):
        """One node of a stored solve, for the Solver tab's viewer: data = {solve, steps: [{a: i} | {card: 'Ah'}]}."""
        self.recover()
        row = self._row(self._id(data))
        if row is None:
            raise ValueError('That solve no longer exists.')
        if row['status'] in LIVE:
            raise ValueError('This solve is still running. Open it when it has stopped or finished.')
        if not (self.dir(row) / 'state.gz').is_file():
            raise ValueError('This solve has no saved state to read.')
        steps = data.get('steps', [])
        if not isinstance(steps, list) or len(steps) > 60 or not all(isinstance(s, dict) for s in steps):
            raise ValueError('steps must be a list of at most 60 steps')
        clean = []
        for s in steps:
            if type(s.get('a')) is int and 0 <= s['a'] < 20:
                clean.append({'a': s['a']})
            elif isinstance(s.get('card'), str):
                river.card_index(s['card'])
                clean.append({'card': s['card']})
            else:
                raise ValueError('A step must be an action number or a card')
        engine = self._engine(row)
        try:
            view = engine.view(clean)
        except (IndexError, KeyError, se.SpecError) as exc:
            raise ValueError(f'That position is not in this solve ({exc})') from None
        head = engine.header()
        out = {'solve': self.view(row), 'header': {k: head[k] for k in ('players', 'hands', 'classes', 'combos', 'exploitability', 'values', 'isomorphism') if k in head},
               'view': view, 'honest': sh.HONEST}
        spec = json.loads(row['inputs_json'])['spec']
        out['locks'] = self._locks_block(row, spec, head)
        out['resolved'] = self._resolved_block(row, spec)
        out['children'] = self._children_of(row)
        return out

    # ---- locks (docs/SOLVER_TACTICS_SPEC.md, stage 1)
    def _unlocked_twin(self, row, spec):
        """The stored, ordinary solve of the same spot without the locks (lowest exploitability), or None."""
        base = {k: v for k, v in spec.items() if k != 'locks'}
        try:
            digest = se.digest_of(base)
        except ValueError:
            return None
        best = None
        for r in self._rows('WHERE inputs_digest = ?', (digest,)):
            if r['kind'] not in ('solve', 'resolve', 'size') or r['status'] not in ('done', 'stopped') or r['exploitability_pct'] is None or not self.state_info(r):
                continue
            if best is None or r['exploitability_pct'] < best['exploitability_pct']:
                best = r
        return best

    def _values_of(self, row):
        """{'oop','ip'} values of a stored solve (from its answer file, else by opening it)."""
        got = self._read_overlay(self.dir(row), row['id'])
        if got and got.get('values'):
            return got['values']
        return self._engine(row).header()['values']

    def _locks_block(self, row, spec, head):
        """What the viewer shows for a solve: whether it is locked, the locks in force with their action labels, the four numbers."""
        locks = spec.get('locks') or {}
        out = {'locked': bool(locks), 'locks': locks, 'text': lk.LOCK_TEXT if locks else None}
        if not locks:
            return out
        out['fields'] = head.get('lock')
        out['keys'] = head.get('lock_keys')
        names = lk.trail_names(lk.first_street_tree(spec))
        out['names'] = {k: names.get(k, k) for k in locks}
        twin = self._unlocked_twin(row, spec)
        if twin is None:
            out['compare'] = None
            out['offer'] = 'Solve the unlocked spot to compare: the cost of the lock and what the opponent gains need it.'
        else:
            pot = spec['pot']
            comp = lk.lock_compare({'values': head['values'], 'locked_players': head['lock']['locked_players']}, {'values': self._values_of(twin)}, pot)
            out['compare'] = {'against': twin['id'], 'rows': comp}
        return out

    def _compare_locks(self, ra, rb, sa, sb):
        """For a comparison where a solve has locks: the four numbers of the locked solve and, for each locked node, a row per hand with
        its EV in both solves and the change. None when neither solve is locked."""
        mine = [(r, s) for r, s in ((ra, sa), (rb, sb)) if s.get('locks')]
        if not mine:
            return None
        row, spec = mine[-1]
        other, ospec = (rb, sb) if row is ra else (ra, sa)
        engine = self._engine(row)
        head = engine.header()
        block = self._locks_block(row, spec, head)
        out = {'solve': row['id'], 'other': other['id'], 'fields': block.get('fields'), 'text': lk.LOCK_TEXT, 'nodes': []}
        base, obase = ({k: v for k, v in x.items() if k != 'locks'} for x in (spec, ospec))
        if base == obase and not ospec.get('locks'):                  # the other solve IS the unlocked spot: use it for (c) and (d)
            comp = lk.lock_compare({'values': head['values'], 'locked_players': head['lock']['locked_players']},
                                   {'values': self._values_of(other)}, spec['pot'])
            out['compare'] = {'against': other['id'], 'rows': comp}
        else:
            out['compare'] = block.get('compare')
            out['offer'] = block.get('offer')
        views = {}
        for label, r in (('a', row), ('b', other)):
            eng = self._engine(r)
            views[label] = (eng.header(), {key: eng.view([{'a': i} for i in lk.parse_key(key)]) for key in spec['locks']})
        for key in sorted(spec['locks']):
            va, vb = views['a'][1][key]['entry'], views['b'][1][key]['entry']
            ha, hb = views['a'][0], views['b'][0]
            if va is None or vb is None or ha['hands'] != hb['hands'] or not va.get('strategy') or not vb.get('strategy'):
                out['nodes'].append({'key': key, 'rows': [], 'note': 'This node is not reached in one of the two solves, or the ranges differ.'})
                continue
            p = va['player']
            rows = []
            for i, name in enumerate(ha['hands'][p]):
                wa, wb = va['weight'][i] or 0.0, vb['weight'][i] or 0.0
                if wa <= 0 and wb <= 0 or va['ev'][i] is None or vb['ev'][i] is None:
                    continue
                rows.append({'hand': name, 'class': ha['classes'][p][i], 'weight': round(max(wa, wb), 5), 'ev_locked': va['ev'][i],
                             'ev_other': vb['ev'][i], 'change': round(va['ev'][i] - vb['ev'][i], 2),
                             'strategy_locked': va['strategy'][i], 'strategy_other': vb['strategy'][i]})
            rows.sort(key=lambda r: -abs(r['change']) * r['weight'])
            out['nodes'].append({'key': key, 'player': p, 'actions': [a['label'] for a in va['actions']], 'freq_locked': va.get('freq'),
                                 'freq_other': vb.get('freq'), 'rows': rows[:150], 'rows_total': len(rows)})
        return out

    def lock_draft(self, data):
        """The lock rows for one node of a stored solve, from the solve itself: {solve, key, preset}. See tactics.draft."""
        self.recover()
        row = self._row(self._id(data))
        if row is None:
            raise ValueError('That solve no longer exists.')
        if row['status'] in LIVE:
            raise ValueError('This solve is still running. Open it when it has stopped or finished.')
        if not (self.dir(row) / 'state.gz').is_file():
            raise ValueError('This solve has no saved state to read.')
        key, preset = data.get('key'), data.get('preset', 'solved')
        if type(preset) is not str:
            raise ValueError('Unknown preset')
        lk.parse_key(key)
        return tactics.draft(self._engine(row), key, preset)

    def lock_start(self, data):
        """Solve again with these locks: {solve, locks, target?, budget?}. The same spot as the stored solve (ranges, sizes, board) with the
        lock set replaced by `locks`; queued as an ordinary job and stored beside the original."""
        self.recover()
        row = self._row(self._id(data))
        if row is None:
            raise ValueError('That solve no longer exists.')
        if row['status'] in LIVE:
            raise ValueError('That solve is still running. Wait until it has stopped or finished.')
        inputs = json.loads(row['inputs_json'])
        locks = data.get('locks')
        try:
            clean = lk.normalize(locks)
        except lk.LockError as exc:
            raise ValueError(str(exc)) from None
        if not clean:
            raise ValueError('Nothing is locked yet. Lock at least one node first.')
        spec = {k: v for k, v in inputs['spec'].items() if k != 'locks'}
        spec['locks'] = clean
        spec = se.normalize(spec)
        try:
            lk.check_spec(spec)
        except lk.LockError as exc:
            raise ValueError(str(exc)) from None
        if spec.get('start') is not None or row['kind'] in DERIVED:            # a locked re-solve: it has no hand to be laid over
            title = f"{row['title']} (locked: {len(clean)} node{'s' if len(clean) != 1 else ''})"
            return self._start_derived(row, spec, 'locked', sorted(clean)[0], data, title)
        ref = row['hand_ref']
        src = {'source': row['source']}
        if row['source'] == 'played':
            session, hand = ref.split('/', 1)
            src.update(session=session, id=hand)
        else:
            src['id'] = ref
        payload = {**src, 'spec': spec, 'target': data.get('target', row['target_pct']), 'budget': data.get('budget', row['budget_seconds']),
                   'title': f"{row['title']} (locked: {len(clean)} node{'s' if len(clean) != 1 else ''})",
                   **{k: data[k] for k in ('engine', 'dtype') if k in data}}
        return self.start(payload, 'locked', row['id'], sorted(clean)[0])

    # ---- a whole session at once
    def batch_plan(self, data):
        """Every solvable hand of a played session with the default setup: how many, and the summed estimate."""
        self.recover()
        session = data.get('session')
        items, skipped = [], []
        for hand_id, stored in self.history.hands_of(session):
            payload = {'source': 'played', 'session': session, 'id': hand_id, 'show_folded': bool(data.get('show_folded', False))}
            try:
                body = self.plan(payload)
            except ValueError as exc:
                skipped.append({'id': hand_id, 'reason': str(exc)})
                continue
            if not body['solvable']:
                skipped.append({'id': hand_id, 'reason': body['reason']})
                continue
            spec = sh.build_spec(body['plan'], body['ranges']['oop'], body['ranges']['ip'], body['streets'])
            try:
                est = estimate(spec, target_of(data), None)
            except ValueError as exc:
                skipped.append({'id': hand_id, 'reason': str(exc)})
                continue
            have = any(r['status'] in ('done', 'stopped') and r['exploitability_pct'] is not None and r['kind'] == 'solve'
                       and r['exploitability_pct'] <= target_of(data) for r in self._rows('WHERE hand_ref = ?', (body['hand_ref'],)))
            items.append({'id': hand_id, 'title': body['plan']['title'], 'street': body['plan']['street'],
                          'seconds': est['seconds'], 'memory_mb': est['memory_mb'], 'already': have})
        todo = [i for i in items if not i['already']]
        return {'count': len(todo), 'already': len(items) - len(todo), 'skipped': skipped,
                'seconds': round(sum(i['seconds'] for i in todo), 1), 'hands': items,
                'note': 'Estimates from the default setup of each hand (ranges from your marked chart set when the preflop line '
                        'maps, else the default guess). They queue one after another.'}

    def batch_start(self, data):
        plan = self.batch_plan(data)
        started = []
        for item in plan['hands']:
            if item['already']:
                continue
            payload = {'source': 'played', 'session': data['session'], 'id': item['id'], 'show_folded': bool(data.get('show_folded', False))}
            body = self.plan(payload)
            spec = sh.build_spec(body['plan'], body['ranges']['oop'], body['ranges']['ip'], body['streets'])
            started.append(self.start({**payload, 'spec': spec, 'target': target_of(data), 'budget': budget_of(data),
                                       **{k: data[k] for k in ('engine', 'dtype') if k in data}})['id'])
        return {'started': len(started), 'skipped': plan['skipped'], 'already': plan['already']}

    # ---- the graphics card queue: what the server does for a worker (docs/GPU_WORKER_SPEC.md; the routes are in server.py, the line in gpuqueue.py)
    def remote_payload(self, job):
        """What a worker is given for a leased job `job` (a gpu_jobs row): the normalised spec, the plan the answer is laid over the hand with, the
        target and budget, the number type, and the saved state when one goes along. JSON data only; nothing in it is ever executed."""
        from . import gpuqueue
        ident = job['solve_id']
        row = self._row(ident)
        if row is None or row['status'] not in LIVE:
            raise ValueError('That solve no longer exists.')
        inputs = json.loads(row['inputs_json'])
        out = {'id': job['id'], 'lease': job['lease_id'], 'lease_seconds': gpuqueue.LEASE_SECONDS, 'solve': ident, 'street': row['street'],
               'spec': se.normalize(inputs['spec']), 'plan': inputs['plan'], 'target_pct': row['target_pct'], 'budget_seconds': job['budget'],
               'engine': 'gpu', 'dtype': job['dtype'], 'compact': False, 'seconds_before': 0.0, 'history': [], 'checkpoint': None}
        path = self.dir(row) / 'state.gz'
        if job['resume'] and path.is_file() and path.stat().st_size <= gpuqueue.CHECKPOINT_BYTES:
            out['checkpoint'] = {'iterations': (self.state_info(row) or {}).get('iterations', 0), 'file': base64.b64encode(path.read_bytes()).decode('ascii')}
            out['seconds_before'] = row['seconds'] or 0.0
            out['history'] = json.loads(row['progress_json'])[-HISTORY_POINTS:]
        return out

    def remote_started(self, ident):
        """A worker took the job: the row says it is running (the live figures come from the worker's reports)."""
        self._set(ident, status='running')

    def remote_requeued(self, ident):
        self._set(ident, status='queued')

    def remote_failed(self, ident, reason, job=None):
        """The job ended without a result: the row shows the reason, in the person's own list of solves."""
        row = self._row(ident)
        if row is None:
            return
        self._set(ident, status='error', finished=_now(), note=reason)
        self._emit('failed', ident, 'card', row['street'], None)

    @staticmethod
    def _check_state_file(path, street, dtype, cap_bytes):
        """The header and the size of an uploaded state file, checked without building anything: this engine and version, the number type the job
        asked for, an exact (format 1) float64 layout whose byte count matches its own header, every number finite. Raises ValueError with a sentence."""
        try:
            with gzip.open(path, 'rb') as f:
                header = json.loads(f.readline(65536))
                if not isinstance(header, dict):
                    raise ValueError
                for key in ('iterations', 'rows', 'values'):
                    if type(header.get(key)) is not int or header[key] < 0:
                        raise ValueError
                if header.get('engine') != street or header.get('version') != se.ENGINE_VERSION[street] or header.get('format', 1) != 1:
                    raise ValueError('The saved state is from a different engine or version.')
                if header.get('dtype', 'float64') != dtype:
                    raise ValueError(f'The saved state has the number type {header.get("dtype")}, not {dtype}.')
                if header['values'] * 8 > cap_bytes or header['iterations'] < 1:
                    raise ValueError('The saved state has an impossible size.')
                left = header['values']
                while left:
                    chunk = f.read(min(left, 1 << 20) * 8)
                    if len(chunk) % 8 or not chunk:
                        raise ValueError('The saved state is cut short.')
                    numbers = array('d')
                    numbers.frombytes(chunk)
                    if sys.byteorder == 'big':
                        numbers.byteswap()
                    if not all(map(math.isfinite, numbers)):
                        raise ValueError('The saved state holds a number that is not finite.')
                    left -= len(numbers)
                if f.read(1):
                    raise ValueError('The saved state is longer than its header says.')
        except (OSError, EOFError, ValueError, UnicodeDecodeError) as exc:
            raise ValueError(str(exc) if isinstance(exc, ValueError) and str(exc) else 'The uploaded state file is not a valid saved solve.') from None
        return header

    @staticmethod
    def _check_overlay(overlay, ident, spec, plan, pct):
        """The answer over the hand, as a worker built it: the shape `solvehand.overlay` makes, for this solve's own line and street."""
        need = ('honest', 'street', 'engine', 'bb', 'players', 'hands', 'classes', 'sides', 'exploitability', 'info', 'approximate_from', 'decisions',
                'given_up_bb', 'values')
        if not isinstance(overlay, dict) or any(k not in overlay for k in need):
            raise ValueError('The answer over the hand is missing parts.')
        mapping = sh.map_line(spec, plan)
        decisions = overlay['decisions']
        if overlay['street'] != plan['street'] or overlay['engine'] != spec['street'] or not isinstance(decisions, list) or len(decisions) != len(mapping) \
                or any(not isinstance(d, dict) or (d.get('frame'), d.get('side')) != (m['frame'], m['side']) for d, m in zip(decisions, mapping)):
            raise ValueError('The answer over the hand does not match the hand it was asked for.')
        expl = overlay['exploitability']
        got = expl.get('pct_pot') if isinstance(expl, dict) else None
        if type(got) not in (int, float) or not math.isfinite(got) or abs(got - pct) > 1e-9 * max(1.0, abs(pct)):
            raise ValueError('The answer over the hand does not match the exploitability that was reported.')
        hands = overlay['hands']
        if not isinstance(hands, list) or len(hands) != 2 or not all(isinstance(h, list) and h for h in hands):
            raise ValueError('The answer over the hand has no hands in it.')

    @staticmethod
    def _remote_compute(job, comp, gpu_seconds):
        """The compute record of a solve a worker finished: only the fields the page shows, each short and plain."""
        comp = comp if isinstance(comp, dict) else {}
        engine = comp.get('engine') if comp.get('engine') in ('gpu', 'numpy') else 'gpu'
        versions = comp.get('versions') if isinstance(comp.get('versions'), dict) else {}
        keep = {k: (str(versions[k])[:80] if versions.get(k) is not None else None) for k in ('python', 'numpy', 'cupy', 'device', 'driver_version', 'runtime_version')}
        notes = [str(n)[:200] for n in (comp.get('notes') if isinstance(comp.get('notes'), list) else [])[:6]]
        rec = {'setting': 'card', 'engine': engine, 'dtype': job['dtype'], 'compact': False, 'reason': 'Solved through the graphics card queue.', 'notes': notes,
               'versions': keep, 'queue': True, 'gpu_seconds': round(gpu_seconds, 1)}
        iso = comp.get('isomorphism')
        if isinstance(iso, dict) and len(iso) <= 12 and all(type(v) in (bool, int, float, str) and (type(v) is not str or len(v) <= 200) for v in iso.values()):
            rec['isomorphism'] = iso
        return rec

    def accept_remote(self, job, data):
        """A worker finished `job` (a gpu_jobs row it holds): check what it sent and write the very files a solve on this server writes (state.gz, the
        answer over the hand, the row), so every view reads it the same. Raises ValueError with a sentence when anything is off; nothing is kept then."""
        from . import gpuqueue
        ident = job['solve_id']
        row = self._row(ident)
        if row is None or row['status'] not in LIVE:
            raise ValueError('That solve no longer exists.')
        inputs = json.loads(row['inputs_json'])
        spec, plan = se.normalize(inputs['spec']), inputs['plan']
        reason = data.get('reason')
        if reason not in REMOTE_REASONS:
            raise ValueError('reason must be target or time')
        iterations = gpuqueue.number(data.get('iterations'), 'iterations', 1, 10 ** 9, whole=True)
        pct = gpuqueue.number(data.get('exploitability_pct'), 'exploitability_pct', 0, 1e6)
        seconds = gpuqueue.number(data.get('seconds'), 'seconds', 0, 1e8)
        gpu_seconds = gpuqueue.number(data.get('gpu_seconds'), 'gpu_seconds', 0, 1e8)
        trail = gpuqueue.history(data.get('history', []))
        blob = data.get('state')
        if type(blob) is not str:
            raise ValueError('The saved state is missing.')
        folder = self.dir(row)
        folder.mkdir(parents=True, exist_ok=True)
        tmp = folder / '.state-upload.tmp'
        try:
            try:
                raw = base64.b64decode(blob, validate=True)
            except (binascii.Error, ValueError):
                raise ValueError('The saved state is not valid base64.') from None
            tmp.write_bytes(raw)
            del raw
            header = self._check_state_file(tmp, spec['street'], job['dtype'], gpuqueue.STATE_BYTES)
            if header['iterations'] != iterations:
                raise ValueError('The saved state and the report disagree about the number of iterations.')
            overlay = data.get('overlay')
            self._check_overlay(overlay, ident, spec, plan, pct)
            overlay['info'] = {'id': ident, 'partial': False, 'iterations': iterations, 'seconds': round(seconds, 1), 'target_pct': row['target_pct'],
                               'status': 'done', 'stop_reason': reason, 'exploitability_pct': pct}     # written here, not taken from the worker: the form _finish makes
            self._write_overlay(folder, ident, overlay)                       # json.dumps(allow_nan=False): a number that is not finite stops it here
            tmp.replace(folder / 'state.gz')
        finally:
            tmp.unlink(missing_ok=True)
        self._set(ident, status='done', stop_reason=reason, finished=_now(), iterations=iterations, exploitability_pct=pct, seconds=seconds,
                  progress_json=json.dumps(trail[-400:] or json.loads(row['progress_json'])[-400:]), note=row['note'],
                  compute_json=json.dumps(self._remote_compute(job, data.get('compute'), gpu_seconds)))
        self.loaded = None if self.loaded and self.loaded[0] == row['path'] else self.loaded
        self._emit_finished()
        run = max(0.0, seconds - ((row['seconds'] or 0.0) if job['resume'] else 0.0))
        wait = max(0.0, (job['leased_at'] or job['queued_at']) - job['queued_at'])
        self._emit('finished', ident, 'card', spec['street'], wait, run)
        return self.view(self._row(ident)), run

    # ---- routes
    def handle(self, route, data):
        name = route.rsplit('/', 1)[-1]
        table = {'plan': self.plan, 'estimate': self.estimate, 'start': self.start, 'status': self.status, 'stop': self.stop,
                 'resume': self.resume, 'delete': self.delete, 'list': self.list, 'overlay': self.overlay, 'node': self.node,
                 'active': self.active, 'compare': self.compare, 'batch-plan': self.batch_plan, 'batch-start': self.batch_start,
                 'compute': self.compute_info, 'gpu-check': self.gpu_check, 'gpu-status': self.gpu_status,
                 'lock-start': self.lock_start, 'lock-draft': self.lock_draft, 'resolve-draft': self.resolve_draft,
                 'resolve-start': self.resolve_start, 'size-search': self.size_search, 'size-table': self.size_table,
                 'compact-plan': self.compact_plan, 'compact-run': self.compact_run, 'compact-status': self.compact_status}
        if self.remote is not None:
            table['switch'] = self.switch                   # only where a card queue exists (server mode): local mode gains no route
        if name not in table:
            raise ValueError('Unknown operation')
        return table[name](data)

    # ---- re-solving a sub-tree from frozen ranges (docs/SOLVER_TACTICS_SPEC.md, stage 2)
    def _stored_row(self, data):
        self.recover()
        row = self._row(self._id(data))
        if row is None:
            raise ValueError('That solve no longer exists.')
        if row['status'] in LIVE:
            raise ValueError('This solve is still running. Open it when it has stopped or finished.')
        if not (self.dir(row) / 'state.gz').is_file():
            raise ValueError('This solve has no saved state to read.')
        return row

    @staticmethod
    def _steps(data):
        steps = data.get('steps', [])
        if not isinstance(steps, list) or len(steps) > 60 or not all(isinstance(s, dict) for s in steps):
            raise ValueError('steps must be a list of at most 60 steps')
        clean = []
        for st in steps:
            if type(st.get('a')) is int and 0 <= st['a'] < 20:
                clean.append({'a': st['a']})
            elif isinstance(st.get('card'), str):
                river.card_index(st['card'])
                clean.append({'card': st['card']})
            else:
                raise ValueError('A step must be an action number or a card')
        return clean

    def _located(self, row, data):
        steps = self._steps(data)
        try:
            found = rs.locate(self._engine(row), steps)
        except tactics.TacticsError as exc:
            raise ValueError(str(exc)) from None
        return steps, found

    @staticmethod
    def _floor(data):
        floor = data.get('floor', rs.WEIGHT_FLOOR)
        if type(floor) is bool or not isinstance(floor, (int, float)) or not 0 <= floor < 0.5:
            raise ValueError('The smallest range weight to keep must be from 0 to 0.5')
        return max(float(floor), rs.WEIGHT_FLOOR)

    def _sizes_arg(self, data, parent_spec, street):
        """The sizes the person set for the streets from `street` on, merged over the parent's. None when they set none."""
        given = data.get('sizes')
        if given is None:
            return None
        if not isinstance(given, dict):
            raise ValueError('Bet sizes must be given per street')
        out = {}
        for st, cfg in given.items():
            if st not in se._streets_from(street):
                raise ValueError(f'There is no {st} in a solve that starts on the {street}')
            if not isinstance(cfg, dict):
                raise ValueError('Bet sizes must be given per street')
            out[st] = {**parent_spec['streets'].get(st, {}), **cfg}
        return out

    def resolve_draft(self, data):
        """What a re-solve from this node would be: {solve, steps, floor?} -> street, board, pot, stack, the two reach-weighted ranges
        (counts and weights), the sizes now in force and the limits."""
        row = self._stored_row(data)
        steps, found = self._located(row, data)
        floor = self._floor(data)
        parent = json.loads(row['inputs_json'])['spec']
        try:
            ranges = rs.ranges_from(found, floor)
        except tactics.TacticsError as exc:
            raise ValueError(str(exc)) from None
        limit = se.MAX_COMBOS[found['street']]
        node = found['node']
        sizes = {st: parent['streets'][st] for st in se._streets_from(found['street']) if st in parent['streets']}
        return {'solve': self.view(row), 'ref': rs.ref_of(steps), 'street': found['street'], 'board': found['board'],
                'pot': found['pot'], 'stack': found['stack'], 'start': found['start'], 'player': node.player,
                'actions': [a['label'] for a in node.actions], 'at_street_start': found['start'] is None,
                'chips_in': [node.c[0], node.c[1]],
                'ranges': {side: {'combos': len(r), 'weight': round(sum(r.values()), 4)} for side, r in ranges.items()},
                'limit': limit, 'sizes': sizes, 'floor': floor, 'frozen': rs.FROZEN_SENTENCE, 'label': rs.CONVERGENCE_LABEL,
                'can_size_search': any(a['type'] in ('bet', 'raise') for a in node.actions)}

    def _spec_for_resolve(self, row, steps, data):
        parent = json.loads(row['inputs_json'])['spec']
        found = rs.locate(self._engine(row), steps)
        floor = self._floor(data)
        sizes = self._sizes_arg(data, parent, found['street'])
        locks = data.get('locks')
        if locks:
            try:
                locks = lk.normalize(locks)
            except lk.LockError as exc:
                raise ValueError(str(exc)) from None
        spec = rs.build_spec(parent, found, sizes, locks, floor)
        setting = self._request(data)[0]
        se.hands_of(spec, self._limit_engine(setting))
        se.estimate_trees(spec)
        if locks:
            try:
                lk.check_spec(spec)
            except lk.LockError as exc:
                raise ValueError(str(exc)) from None
        return parent, found, spec

    def _start_derived(self, row, spec, kind, node_ref, data, title):
        target, budget = target_of(data), budget_of(data)
        digest = se.digest_of(spec)
        choice = self._choose(spec, data)
        plan = dict(json.loads(row['inputs_json'])['plan'])
        plan.update(street=spec['street'], board=spec['board'], pot=spec['pot'], stack=spec['stack'], title=title)
        with self.lock:
            same = [r for r in self._rows('WHERE inputs_digest = ?', (digest,)) if r['kind'] == kind and r['parent_id'] == row['id']
                    and r['parent_node'] == node_ref]
            for r in same:
                if r['status'] in LIVE:
                    return {**self.view(r), 'reused': True}
            done = next((r for r in same if r['status'] in ('done', 'stopped') and r['exploitability_pct'] is not None
                         and r['exploitability_pct'] <= target and self.state_info(r)), None)
            if done is not None:
                return {**self.view(done), 'reused': True}
            mine = next((r for r in same if r['status'] in RESUMABLE and self.state_info(r)), None)
            if mine is not None:
                return self._enqueue(mine, spec, plan, target, budget, resume=True,
                                     choice=self._choose(spec, data, mine, self.state_info(mine)))
            new = self._create(row['source'], row['hand_ref'], plan, spec, digest, target, budget, title, kind, row['id'], node_ref)
            return self._enqueue(new, spec, plan, target, budget, resume=False, choice=choice)

    def resolve_start(self, data):
        """Re-solve from a node: {solve, steps, sizes?, locks?, floor?, target?, budget?, engine?, dtype?}. Queued as an ordinary job
        and stored as a child of the solve (parent id, node)."""
        row = self._stored_row(data)
        steps = self._steps(data)
        try:
            parent, found, spec = self._spec_for_resolve(row, steps, data)
        except (tactics.TacticsError, se.SpecError) as exc:
            raise ValueError(str(exc)) from None
        ref = rs.ref_of(steps)
        title = f"Re-solve of {row['title']} after {' › '.join(found['trail']) or 'the start of the street'}"
        return self._start_derived(row, spec, 'resolve', ref, data, title)

    def size_search(self, data):
        """Try a list of bet sizes at a node: {solve, steps, sizes_list: [0.33, 0.5, ...], target?, budget?}. One re-solve per size, each
        with that single size and the same budget, stored as kind 'size' children. Returns the rows started."""
        row = self._stored_row(data)
        steps = self._steps(data)
        try:
            sizes = rs.clean_sizes(data.get('size_list'))
            parent, found, spec = self._spec_for_resolve(row, steps, {**data, 'sizes': None})
            pairs = rs.size_specs(spec, sizes)
        except (tactics.TacticsError, se.SpecError) as exc:
            raise ValueError(str(exc)) from None
        ref = rs.ref_of(steps)
        started = []
        for size, one in pairs:
            se.estimate_trees(one)
            started.append({'size': size, **self._start_derived(row, one, 'size', ref, data, f"Size {size * 100:g}% after {' › '.join(found['trail']) or 'the start of the street'}")})
        return {'started': started, 'ref': ref, 'label': rs.CONVERGENCE_LABEL, 'frozen': rs.FROZEN_SENTENCE}

    def size_table(self, data):
        """The size-search table of a node: for each size tried, the actor's value, the opponent's fold / call / raise mix and the time."""
        row = self._stored_row(data)
        ref = rs.ref_of(self._steps(data))
        rows = {}
        for r in self._rows('WHERE parent_id = ? AND kind = ?', (row['id'], 'size')):
            if r['parent_node'] != ref:
                continue
            spec = json.loads(r['inputs_json'])['spec']
            size = rs.size_of(spec)
            if size is None:
                continue
            item = {'size': size, 'id': r['id'], 'status': r['status'], 'seconds': round(r['seconds'] or 0.0, 1),
                    'exploitability_pct': r['exploitability_pct'], 'iterations': r['iterations']}
            if r['status'] in ('done', 'stopped') and self.state_info(r):
                try:
                    item.update(rs.size_row(self._engine(r), spec))
                except tactics.TacticsError as exc:
                    item['note'] = str(exc)
            elif r['status'] in LIVE:
                job = self.jobs.get(r['id'])
                if job is not None:
                    with job.lock:
                        item['iterations'], item['seconds'] = job.info['iterations'], round(job.info['elapsed'], 1)
            old = rows.get(size)
            if old is None or (r['started'] or '') > (old['_t'] or ''):
                item['_t'] = r['started']
                rows[size] = item
        table = [{k: v for k, v in rows[z].items() if k != '_t'} for z in sorted(rows)]
        return {'ref': ref, 'rows': table, 'label': rs.CONVERGENCE_LABEL, 'frozen': rs.FROZEN_SENTENCE,
                'running': any(t['status'] in LIVE for t in table)}

    def _children_of(self, row):
        """The re-solved children of a solve by the node they start from: {node ref: [{id, kind, title, status, exploitability_pct}]}."""
        out = {}
        for r in self._rows('WHERE parent_id = ?', (row['id'],)):
            if r['kind'] not in DERIVED:
                continue
            out.setdefault(r['parent_node'] or '', []).append({'id': r['id'], 'kind': r['kind'], 'title': r['title'], 'status': r['status'],
                                                                'exploitability_pct': r['exploitability_pct']})
        return out

    def _resolved_block(self, row, spec):
        """For a stored sub-tree: where it came from and what it is (the banner), None for an ordinary solve."""
        if row['kind'] not in DERIVED:
            return None
        parent = self._row(row['parent_id']) if row['parent_id'] else None
        return {'parent_id': row['parent_id'], 'parent_title': parent['title'] if parent else None, 'node': row['parent_node'],
                'street': spec['street'], 'board': spec['board'], 'pot': spec['pot'], 'stack': spec['stack'], 'frozen': rs.FROZEN_SENTENCE,
                'label': rs.CONVERGENCE_LABEL, 'banner': rs.BANNER}

    # ---- compact stored solves (stage 3b): a one-way conversion of the saved strategies; the answer files (EV tables) are not touched
    def store_codec(self):
        """The codec new finished solves are written with: None (exact) until someone has pressed "Compact stored solves"."""
        try:
            return json.loads((self.base / 'compact.json').read_text(encoding='utf-8')).get('codec')
        except (OSError, ValueError):
            return None

    def _state_files(self):
        """[(row, path, header)] one per distinct state file of a finished, not-running solve."""
        out, seen = [], set()
        for row in self._rows("WHERE status IN ('done', 'stopped')"):
            path = self.dir(row) / 'state.gz'
            if row['path'] in seen or not path.is_file() or row['id'] in self.jobs and self.jobs[row['id']].status in LIVE:
                continue
            seen.add(row['path'])
            try:
                out.append((row, path, se.read_header(path)))
            except (OSError, ValueError, EOFError):
                continue
        return out

    def compact_plan(self, data=None):
        """What compacting would touch: how many stored states are still exact, their bytes, and how many are compact already."""
        self.recover()
        exact = [(r, p) for r, p, h in self._state_files() if h.get('format', 1) == 1]
        done = [(r, p) for r, p, h in self._state_files() if h.get('format', 1) != 1]
        return {'exact': len(exact), 'exact_bytes': sum(p.stat().st_size for _, p in exact),
                'compact': len(done), 'compact_bytes': sum(p.stat().st_size for _, p in done), 'codec': COMPACT_CODEC,
                'text': ('Compacting rewrites the saved strategies of finished solves in 16-bit form, '
                         'deflate-compressed. The answer files that hold the EV tables are not touched. It cannot be undone: a compacted solve can '
                         'still be browsed and continued, but its numbers moved by at most 1/131070 of each row\'s largest value, '
                         'so a continued solve is no longer bit for bit the same. Solves finished afterwards are stored compact too.'),
                'running': bool(getattr(self, 'compaction', None) and self.compaction.get('state') == 'running')}

    def compact_status(self, data=None):
        return dict(getattr(self, 'compaction', None) or {'state': 'idle'})

    def compact_run(self, data=None):
        self.recover()
        with self.lock:
            cur = getattr(self, 'compaction', None)
            if cur and cur.get('state') == 'running':
                return dict(cur)
            codec = (data or {}).get('codec', COMPACT_CODEC)
            if codec not in ('q16', 'q8'):
                raise ValueError('The storage codec must be q16 or q8')
            todo = [(r, p) for r, p, h in self._state_files() if h.get('format', 1) == 1]
            self.compaction = {'state': 'running', 'total': len(todo), 'done': 0, 'before': 0, 'after': 0, 'worst_error': 0.0, 'codec': codec,
                               'failed': []}
            (self.base / 'compact.json').write_text(json.dumps({'codec': codec}), encoding='utf-8')
        threading.Thread(target=self._compact_all, args=(todo, codec), daemon=True).start()
        return dict(self.compaction)

    def _compact_all(self, todo, codec):
        for row, path in todo:
            try:
                before, after, err = self._compact_one(row, path, codec)
                with self.lock:
                    c = self.compaction
                    c['before'] += before
                    c['after'] += after
                    c['worst_error'] = max(c['worst_error'], err)
            except Exception as exc:                                  # one solve that cannot be compacted must not stop the rest
                with self.lock:
                    self.compaction['failed'].append({'id': row['id'], 'why': str(exc)[:200]})
            with self.lock:
                self.compaction['done'] += 1
        with self.lock:
            self.compaction['state'] = 'done'

    def _compact_one(self, row, path, codec):
        inputs = json.loads(row['inputs_json'])
        spec = se.normalize(inputs['spec'])
        header = se.read_header(path)
        array = header.get('dtype') == 'float32' or sc.needs_array(spec)
        engine = se.make_engine(spec, 'numpy', header.get('dtype', 'float64')) if array else se.make_engine(spec)
        try:
            template = engine.state_template() if hasattr(engine, 'state_template') else [len(r) for r in engine.state_rows()]
        finally:
            pass
        head, rows = se.read_rows_of(path, template)
        tmp = path.with_name('state.compact.tmp')
        before = path.stat().st_size
        try:
            se.write_state_rows(tmp, head, rows, codec)
            _, back = se.read_rows_of(tmp, template)
            err = solvestore.error_of(rows, back)
            if err > solvestore.BOUND_8 * (1 + 1e-9) or (codec == 'q16' and err > solvestore.BOUND_16 * (1 + 1e-9)):
                raise ValueError('the compacted copy was not within its stated bound, so the original was kept')
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
            if hasattr(engine, 'close'):
                engine.close()
        with self.lock:
            if self.loaded and self.loaded[0] == row['path']:
                self.loaded = None
        return before, path.stat().st_size, err
