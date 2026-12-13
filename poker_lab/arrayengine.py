"""The array engines behind "Solve this hand" and the Solver tab: the same interface as the pure-Python engines in
`solveengine` (iterate, quick_exploitability, state_rows / set_state_rows, finalize, header, view), computed by
`arraysolve` on NumPy or, once its self-test has passed, on a graphics card through CuPy.

What these engines own is the iteration: regrets, strategy sums and the exact exploitability. Everything the page
shows about a finished solve (the node views, the overlay over a hand) is read through the reference code: `finalize`
builds the pure-Python engine of the same spec, loads the array state into it (the state converts exactly in float64:
same layout, same rows) and lets it write the answer. So a stored solve reads identically whichever engine made it.

Also here: the memory plan (bytes by shape and dtype, made before anything is allocated, from the device's reported
free memory; nothing assumes a card size), the fall-back chain (float32, then runouts in chunks, then a refusal that
says what to shrink), the out-of-memory fall-back during a solve, and the per-machine cost model behind the plan line
("Engine: NumPy; about N s per iteration").
"""
from time import perf_counter

from . import arraybackend, arraysolve as A, flop, river, turn
from . import solveengine as se
from .solveengine import SpecError

STATE_VERSION = 1
MIN_CHUNK = 8                                  # runout elements per chunk the fall-back will go down to


# --------------------------------------------------------------------------- memory plan
def _showdown_bytes(n, hp, hq, itemsize, store, chunk):
    k = chunk or n
    ranks = 0
    for h_own, h_opp in ((hp, hq), (hq, hp)):
        ranks += (n * h_opp * 52 * itemsize) if store else (2 * n * h_opp * 8)
        ranks += 8 * n * h_own * 8 + 2 * n * h_own * itemsize
    transient = 2 * k * max(hp, hq) * 52 * itemsize + 14 * k * max(hp, hq) * itemsize
    return ranks, transient


def plan_memory(solver_kind, game=None, tree=None, hands=None, iso=True, itemsize=8, store=True, chunk=None, iterator=None, compact=False):
    """Bytes the array solver needs, by shape and dtype, without allocating any of it.
    Returns {state, ranks, maps, transient, total, elements} (bytes; `elements` is the largest river-level element count)."""
    if solver_kind == 'river':
        hands_n = [len(h) for h in hands]
        runs = [(tree, 1)]
        rank_layers = [1]
        maps = 0
        elements = 1
    elif solver_kind == 'turn':
        hands_n = game.n
        reps = len(game.make_plan(iso))
        runs = [(game.turn, 1)] + [(t['tree'], reps) for t in game.terms if t['tree'] is not None]
        rank_layers = [reps]
        elements = reps
        maps = 8 * reps * 2 + sum(hands_n) * reps * (8 + itemsize) * _members(game)
    else:
        hands_n = game.n
        plan = game.make_plan(iso)
        counts = []
        for T in plan:
            idx = [[i for i, h in enumerate(game.hands[p]) if h[0] != T and h[1] != T] for p in (0, 1)]
            if not idx[0] or not idx[1]:
                continue
            filtered = [[game.hands[p][i] for i in idx[p]] for p in (0, 1)]
            counts.append(len(flop.SubGame(game.board + [T], game.pot, game.stack, filtered, game.sub_opts).make_plan(iso)))
        ntl, nrl = len(counts), sum(counts)
        free = next(c for c in range(52) if c not in game.board and c not in (0, 1, 2, 3))
        dummy = [[(0, 1, 1.0, '2c2d')], [(2, 3, 1.0, '2h2s')]]
        runs = [(game.turn, 1)]
        for term in flop.terminals(game):
            if term['kind'] != 'turn':
                continue
            g = turn.Game(game.board + [free], term['pot'], term['stack'], dummy, game.sub_opts)
            runs.append((g.turn, ntl))
            runs += [(t['tree'], nrl) for t in g.terms if t['tree'] is not None]
        rank_layers = [nrl]
        elements = nrl
        maps = sum(hands_n) * ntl * max(counts or [1]) * 4 * (8 + itemsize)
    state = 0
    for tr, n in runs:
        if compact:                  # 16-bit codes plus one float32 scale per row of hands, for regrets and strategy sums
            state += sum(len(nd.actions) * (hands_n[nd.player] * 2 + 4) for nd in tr.decisions) * 2 * n
        else:
            state += sum(len(nd.actions) * hands_n[nd.player] for nd in tr.decisions) * 2 * n * itemsize
    ranks = transient = 0
    for n in rank_layers:
        r, t = _showdown_bytes(n, hands_n[0], hands_n[1], itemsize, store, chunk)
        ranks += r
        transient = max(transient, t)
    biggest = max(rank_layers)
    k = chunk or biggest
    transient = max(transient, k * max(hands_n) * 52 * itemsize) + 40 * biggest * max(hands_n) * itemsize
    total = state + ranks + maps + transient
    return {'state': int(state), 'ranks': int(ranks), 'maps': int(maps), 'transient': int(transient), 'total': int(total),
            'elements': elements, 'store': store, 'chunk': chunk, 'itemsize': itemsize, 'compact': compact}


def _members(game):
    plan = game.plan
    return max((len(m) for m in plan.values()), default=1) if plan else 1


def fit_plan(planner, be, free_bytes=None, requested_dtype=None, allow_compact=False):
    """Pick (dtype, store, chunk, compact) so the plan fits: the dtype asked for, then float32, then chunks of runouts, then (only when
    `allow_compact`, which Automatic sets) the 16-bit compact state, then refuse.
    `planner(itemsize, store, chunk, compact)` -> plan dict. Returns (choice dict, notes list). Raises ArraySolveError."""
    if free_bytes is None:
        free_bytes = be.mem_info()[0]
    raw = planner
    planner = lambda itemsize, store, chunk, compact=False: raw(itemsize, store, chunk, True) if compact else raw(itemsize, store, chunk)
    budget = int(free_bytes * (1.0 - A.MEMORY_MARGIN))
    notes, dtype, compact = [], be.dtype_name, bool(be.compact)
    sizes = {'float64': 8, 'float32': 4}
    first = planner(sizes[dtype], True, None, compact)
    if first['total'] <= budget:
        return {'dtype': dtype, 'store': True, 'chunk': None, 'plan': first, 'budget': budget, 'compact': compact}, notes
    if dtype == 'float64':
        plan = planner(4, True, None, False)
        notes.append(f'Not enough memory for float64 ({first["total"] / 1e6:.0f} MB planned, {budget / 1e6:.0f} MB usable): using float32.')
        if plan['total'] <= budget:
            return {'dtype': 'float32', 'store': True, 'chunk': None, 'plan': plan, 'budget': budget, 'compact': False}, notes
        dtype = 'float32'

    def chunks(compact):
        chunk = max(MIN_CHUNK, planner(4, True, None, compact)['elements'] // 2)
        while True:
            plan = planner(4, False, chunk, compact)
            if plan['total'] <= budget:
                return chunk, plan
            if chunk <= MIN_CHUNK:
                return None, plan
            chunk = max(MIN_CHUNK, chunk // 2)

    if not compact:
        plan = planner(4, True, None, False)
        if plan['total'] <= budget:
            return {'dtype': 'float32', 'store': True, 'chunk': None, 'plan': plan, 'budget': budget, 'compact': False}, notes
    chunk, plan = chunks(compact)
    if chunk is not None:
        notes.append(f'Runouts are processed in chunks of {chunk} to fit memory ({plan["total"] / 1e6:.0f} MB planned).')
        return {'dtype': 'float32', 'store': False, 'chunk': chunk, 'plan': plan, 'budget': budget, 'compact': compact}, notes
    if allow_compact and not compact:
        notes.append(f'It does not fit even in float32 with runouts in chunks ({plan["total"] / 1e6:.0f} MB planned, {budget / 1e6:.0f} MB usable): '
                     'using the compact 16-bit state, which is a little less exact (docs/SOLVER_STORAGE_TIMINGS.md).')
        whole = planner(4, True, None, True)
        if whole['total'] <= budget:
            return {'dtype': 'float32', 'store': True, 'chunk': None, 'plan': whole, 'budget': budget, 'compact': True}, notes
        chunk, plan = chunks(True)
        if chunk is not None:
            notes.append(f'Runouts are processed in chunks of {chunk} to fit memory ({plan["total"] / 1e6:.0f} MB planned).')
            return {'dtype': 'float32', 'store': False, 'chunk': chunk, 'plan': plan, 'budget': budget, 'compact': True}, notes
    raise A.OutOfMemoryPlan(f'This solve needs about {plan["total"] / 1e6:.0f} MB even in float32 with runouts in chunks, and about '
                            f'{budget / 1e6:.0f} MB is usable. Shrink it: use fewer bet sizes, allow no raises, or narrow the ranges.')


# --------------------------------------------------------------------------- engines
class ArrayEngine(se.Engine):
    """Base: holds the backend, the array solver, the notes the job log shows, and the finished reference engine."""

    kind = ''
    engine_label = 'numpy'

    def __init__(self, spec, backend='numpy', dtype=None, iso=True, chunk=None, free_bytes=None, seed=0, compact=False, auto_compact=False):
        self.spec = se.normalize(spec)
        self.iso = iso
        self.be = arraybackend.get(backend, dtype, seed, compact)
        self.engine_label = 'gpu' if self.be.name == 'cupy' else 'numpy'
        self.notes = []
        self._ref = None
        self.solver = None
        self.expl = None
        self.started_iterations = 0
        board, hands = se.hands_of(self.spec, 'gpu' if self.be.name == 'cupy' else 'numpy')
        self.board, self.hands_list = board, hands
        self._prepare()
        planner = lambda itemsize, store, ch, cp=False: self._plan(itemsize, store, ch, cp)
        try:
            if chunk:
                choice = {'dtype': self.be.dtype_name, 'store': False, 'chunk': chunk, 'compact': self.be.compact, 'plan': planner(self.be.itemsize, False, chunk, self.be.compact)}
                notes = []
            else:
                choice, notes = fit_plan(planner, self.be, free_bytes, allow_compact=auto_compact)
        except A.ArraySolveError as exc:
            raise SpecError(str(exc)) from None
        if choice['dtype'] != self.be.dtype_name or choice.get('compact', False) != self.be.compact:
            self.be = arraybackend.get(backend, choice['dtype'], seed, choice.get('compact', False))
        self.notes += notes
        self.choice = choice
        self.solver = self._build_locked(choice['chunk'], choice['store'])
        self.pot = self.spec['pot']
        self.reps = getattr(self.solver, 'reps', 0) if not isinstance(getattr(self.solver, 'reps', 0), list) else len(self.solver.reps)

    # -- to be filled in by the street
    def _prepare(self):
        raise NotImplementedError

    def _plan(self, itemsize, store, chunk, compact=False):
        raise NotImplementedError

    def _build(self, chunk, store):
        raise NotImplementedError

    def _reference(self):
        raise NotImplementedError

    def _lock_parts(self):
        """(first-street tree, hand lists) the spec's locks are checked against."""
        raise NotImplementedError

    def _build_locked(self, chunk, store):
        solver = self._build(chunk, store)
        tree, hands = self._lock_parts()
        compiled = se.apply_locks(self.spec, solver, tree, hands)
        self.compiled = compiled
        return solver

    # -- iteration
    @property
    def iterations(self):
        return self.solver.iterations

    def _guard(self, fn):
        """Run `fn`; on an out-of-memory error free the pool and carry on with runouts in smaller chunks (state kept)."""
        for attempt in range(8):
            try:
                return fn()
            except Exception as exc:
                if not self.be.is_oom(exc):
                    raise
                self.be.free()
                if not self._degrade(f'Out of memory ({exc.__class__.__name__}); '):
                    raise SpecError('The device ran out of memory and the solve cannot be made smaller by chunking. '
                                    'Use fewer bet sizes, allow no raises, or narrow the ranges.') from None
        raise SpecError('The device kept running out of memory.')

    def _degrade(self, why):
        elements = self.choice['plan']['elements']
        chunk = self.choice['chunk'] or elements
        if chunk <= MIN_CHUNK:
            return False
        chunk = max(MIN_CHUNK, chunk // 2)
        rows, iterations = None, self.solver.iterations
        try:
            rows = self.solver.export_rows() if iterations else None
        except Exception:
            rows = None
        self.solver.release()
        self.be.free()
        self.choice = {**self.choice, 'chunk': chunk, 'store': False, 'plan': self._plan(self.be.itemsize, False, chunk, self.be.compact)}
        self.solver = self._build_locked(chunk, False)
        if rows is not None:
            self.solver.import_rows(rows, iterations)
        self.notes.append(f'{why}continuing with runouts in chunks of {chunk} (iteration {iterations}).')
        return True

    def iterate(self):
        self._ref = None
        self._guard(lambda: self.solver.iterate(1))

    def quick_exploitability(self):
        return self._guard(self.solver.quick_exploitability)

    # -- state (the pure-Python layout, so a float64 state continues on either engine)
    def state_rows(self):
        return self.solver.export_rows()

    def state_template(self):
        return self.solver.row_template()

    def set_state_rows(self, rows, iterations):
        self._ref = None
        self.solver.import_rows(rows, iterations)

    def state_dtype(self):
        return self.be.dtype_name

    def state_extra(self):
        return {'dtype': self.be.dtype_name, 'compact': self.be.compact, 'array': self.describe()}

    def describe(self):
        avail = arraybackend.available()
        out = {'engine': self.engine_label, 'dtype': self.be.dtype_name, 'compact': self.be.compact, 'numpy': avail['numpy'], 'cupy': avail['cupy'],
               'state_version': STATE_VERSION, 'seed': self.be.seed}
        if self.engine_label == 'gpu' and avail['gpu']:
            out.update(device=avail['gpu']['name'], driver_version=avail['gpu'].get('driver_version'),
                       runtime_version=avail['gpu'].get('runtime_version'))
        return out

    def info(self):
        """For the progress line: the engine, number type and memory in use (device memory on a card)."""
        free, total = self.be.mem_info()
        return {'engine': self.engine_label, 'dtype': self.be.dtype_name, 'compact': self.be.compact, 'planned_mb': round(self.choice['plan']['total'] / 1e6),
                'device_free_mb': round(free / 1e6), 'device_total_mb': round(total / 1e6),
                'chunk': self.choice['chunk'], 'notes': list(self.notes)}

    def numbers(self):
        expl, values, best, gains = self._guard(self.solver.exploitability)
        return {'exploitability_chips': float(expl), 'values': [float(v) for v in values]}

    # -- finishing: the reference engine writes the answer from the array state
    def finalize(self, stopped='stopped', seconds=0.0, history=()):
        rows = self.solver.export_rows()
        expl, values, best, gains = self._guard(self.solver.exploitability)
        ref = self._reference()
        ref.set_state_rows(rows, self.solver.iterations)
        del rows
        exact = (expl, values, best, gains)
        ref.solver.exploitability = lambda *a, **k: exact if not a else exact       # the exact best response was done on arrays
        if ref.kind == 'river':
            out = ref.finalize(stopped, seconds)
        else:
            out = ref.finalize(stopped, seconds, history)
        self._ref = ref
        self.expl = expl
        return out

    def __getattr__(self, name):
        # everything about a finished solve (header, view, summary, solution, report) comes from the reference engine
        if name.startswith('_') or name in ('solver', 'be'):
            raise AttributeError(name)
        ref = self.__dict__.get('_ref')
        if ref is None:
            raise AttributeError(name)
        return getattr(ref, name)

    def header(self):
        return self._ref.header()

    def view(self, steps):
        return self._ref.view(steps)

    def close(self):
        if self.solver is not None:
            self.solver.close()
        self.be.free()


class ArrayRiverEngine(ArrayEngine):
    kind = 'river'
    streets = ('river',)

    def _prepare(self):
        bets, allin, raises, rallin, mr = se._tree_opts(self.spec, 'river')
        self.tree = river.Tree(self.spec['pot'], self.spec['stack'], bets, allin, raises, rallin, mr, start=self.spec.get('start'))
        if self.tree.root is None:
            raise SpecError(f'The river betting has more than {river.MAX_NODES} decision points. '
                            'Use fewer river sizes, allow fewer raises, or turn off all-in.')

    def _plan(self, itemsize, store, chunk, compact=False):
        return plan_memory('river', tree=self.tree, hands=self.hands_list, itemsize=itemsize, store=store, chunk=chunk, compact=compact)

    def _build(self, chunk, store):
        try:
            return A.ArrayRiver(self.be, self.tree, self.hands_list, self.board, chunk=chunk, store=store)
        except ValueError as exc:
            raise SpecError(str(exc)) from None

    def _reference(self):
        return se.RiverEngine(self.spec, wide=True)

    def _lock_parts(self):
        return self.tree, self.hands_list


class ArrayTurnEngine(ArrayEngine):
    kind = 'turn'
    streets = ('turn', 'river')

    def _prepare(self):
        spec = self.spec
        self.game = turn.Game(self.board, spec['pot'], spec['stack'], self.hands_list, se.game_opts(spec))
        if self.game.turn.root is None:
            raise SpecError(f'The turn betting has more than {turn.MAX_TURN_NODES} decision points. '
                            'Use fewer turn sizes, allow fewer raises, or turn off all-in.')
        if any(t['tree'] is not None and t['tree'].root is None for t in self.game.terms):
            raise SpecError(f'A river betting tree has more than {turn.MAX_RIVER_NODES} decision points. '
                            'Use fewer river sizes, allow fewer raises, or turn off all-in.')
        states = turn.state_count(self.game, self.iso)
        if states > MAX_STATES_ARRAY:
            raise SpecError(f'This betting tree needs {states} river games and the limit is {MAX_STATES_ARRAY}. '
                            'Use fewer bet sizes, allow fewer raises, or turn off all-in.')

    def _plan(self, itemsize, store, chunk, compact=False):
        return plan_memory('turn', game=self.game, iso=self.iso, itemsize=itemsize, store=store, chunk=chunk, compact=compact)

    def _build(self, chunk, store):
        try:
            return A.ArrayTurn(self.be, self.game, self.iso, chunk=chunk, store=store)
        except ValueError as exc:
            raise SpecError(str(exc)) from None

    def _reference(self):
        return se.TurnEngine(self.spec, wide=True)

    def _lock_parts(self):
        return self.game.turn, self.hands_list


class ArrayFlopEngine(ArrayEngine):
    kind = 'flop'
    streets = ('flop', 'turn', 'river')

    def _prepare(self):
        from . import flopengine
        spec = self.spec
        flopengine.check_trees(spec, self.board, self.hands_list)
        self.game = flop.make_game(self.board, spec['pot'], spec['stack'], self.hands_list, se.game_opts(spec))
        # the finished solve is turned into views by the pure-Python engine, which holds ~46 bytes per value: refuse now, not after the solve
        facts = flopengine._facts(spec, self.board, self.hands_list)
        host = arraybackend.get('numpy').mem_info()[0]
        held = self._plan(self.be.itemsize, True, None)['total'] if self.be.name == 'numpy' else 0
        limit = reference_values_limit(host - held)
        if facts['values'] > limit:
            raise SpecError(f'The finished flop solve would need about {(flopengine.BASE_MB + facts["values"] * flopengine.BYTES_PER_VALUE / 1e6) / 1000:.1f} GB '
                            f'of computer memory to be turned into the views you browse, and about {(host - held) / 1e9:.1f} GB is free. '
                            'Use fewer bet sizes on the turn and river, allow no raises, or narrow the ranges.')

    def _plan(self, itemsize, store, chunk, compact=False):
        return plan_memory('flop', game=self.game, iso=self.iso, itemsize=itemsize, store=store, chunk=chunk, compact=compact)

    def _build(self, chunk, store):
        try:
            return A.ArrayFlop(self.be, self.game, self.iso, chunk=chunk, store=store)
        except ValueError as exc:
            raise SpecError(str(exc)) from None

    def _reference(self):
        from . import flopengine
        return flopengine.FlopEngine(self.spec, wide=True, max_values=reference_values_limit())

    def _lock_parts(self):
        return self.game.turn, self.hands_list


def reference_values_limit(free_bytes=None):
    """Stored values the pure-Python engine (which writes the views of a finished array solve) may hold, from the host's free memory."""
    from . import flopengine
    free = arraybackend.get('numpy').mem_info()[0] if free_bytes is None else free_bytes
    values = int((free * 0.85 / 1e6 - flopengine.BASE_MB) * 1e6 / flopengine.BYTES_PER_VALUE)
    return max(flopengine.MAX_STATE_VALUES, values)


# Caps for the array engines (set from docs/ARRAY_SOLVER_TIMINGS.md; the pure-Python caps stay in solveengine / turn)
MAX_STATES_ARRAY = turn.MAX_STATES


def make_engine(spec, backend='numpy', dtype=None, **kw):
    spec = se.normalize(spec)
    kind = spec['street']
    cls = {'river': ArrayRiverEngine, 'turn': ArrayTurnEngine, 'flop': ArrayFlopEngine}[kind]
    return cls(spec, backend, dtype, **kw)


# --------------------------------------------------------------------------- sizes for plans and thresholds
def units_of(spec, engine='numpy'):
    """Modelled work units of one iteration (the same measure the pure-Python estimate uses): for thresholds."""
    spec = se.normalize(spec)
    board, hands = se.hands_of(spec, engine)
    kind = spec['street']
    if kind == 'river':
        bets, allin, raises, rallin, mr = se._tree_opts(spec, 'river')
        tree = river.Tree(spec['pot'], spec['stack'], bets, allin, raises, rallin, mr, start=spec.get('start'))
        n = [len(h) for h in hands]
        units = sum(len(nd.actions) * n[nd.player] * 3 + n[1 - nd.player] for nd in tree.decisions) + tree.terminals * (n[0] + n[1]) * 2
        return float(units)
    if kind == 'turn':
        game = turn.Game(board, spec['pot'], spec['stack'], hands, se.game_opts(spec))
        return float(turn.work_units(game))
    from . import flopengine
    return float(flopengine._facts(spec, board, hands)['units'])


def memory_plan_for(spec, backend='numpy', dtype=None, free_bytes=None, compact=False, auto_compact=False):
    """The memory plan of a spec on a backend without building any solver arrays: {total, state, ..., dtype, chunk, fits}."""
    spec = se.normalize(spec)
    board, hands = se.hands_of(spec, 'gpu' if backend in ('cupy', 'gpu') else 'numpy')
    be = arraybackend.get(backend, dtype, 0, compact)
    kind = spec['street']
    if kind == 'river':
        bets, allin, raises, rallin, mr = se._tree_opts(spec, 'river')
        tree = river.Tree(spec['pot'], spec['stack'], bets, allin, raises, rallin, mr, start=spec.get('start'))
        planner = lambda i, s, c, cp=False: plan_memory('river', tree=tree, hands=hands, itemsize=i, store=s, chunk=c, compact=cp)
    else:
        if kind == 'turn':
            game = turn.Game(board, spec['pot'], spec['stack'], hands, se.game_opts(spec))
        else:
            game = flop.make_game(board, spec['pot'], spec['stack'], hands, se.game_opts(spec))
        planner = lambda i, s, c, cp=False: plan_memory(kind, game=game, iso=True, itemsize=i, store=s, chunk=c, compact=cp)
    try:
        choice, notes = fit_plan(planner, be, free_bytes, allow_compact=auto_compact)
        return {**choice['plan'], 'dtype': choice['dtype'], 'chunk': choice['chunk'], 'compact': choice['compact'], 'fits': True, 'notes': notes}
    except A.OutOfMemoryPlan as exc:
        plan = planner(be.itemsize, True, None, be.compact)
        return {**plan, 'dtype': be.dtype_name, 'compact': be.compact, 'fits': False, 'notes': [str(exc)]}


# --------------------------------------------------------------------------- per-machine cost model
_CAL = {}
CALIBRATION_SPOTS = (
    # (street, board, oop, ip, sizes) small to medium; chosen so element work and Python-op count both vary
    ('river', ['Kh', '8c', '2d', '5s', '9h'], 'AA,KK,QQ,JJ,AKs,AQs,T9s,87s,A5s,KQs,66,55', 'AA,KK,QQ,JJ,AKs,AQs,T9s,87s,A5s,KQs,66,55'),
    ('turn', ['Kh', '8c', '2d', '5s'], '99-66,AJs+,KQs,AQo+,T9s,87s', 'QQ-88,AQs+,KQs,AKo,76s,JTs'),
)


def _spot_spec(street, board, oop, ip):
    from . import ranges
    cfg = {'bets': [0.33, 0.75] if street == 'river' else [0.5], 'allin': False, 'raises': [], 'raise_allin': False, 'max_raises': 0}
    streets = {'river': cfg} if street == 'river' else {'turn': {**cfg, 'bets': [0.5]}, 'river': {**cfg, 'bets': [0.5]}}
    return {'street': street, 'board': board, 'pot': 100, 'stack': 300,
            'oop': ranges.parse_range(oop), 'ip': ranges.parse_range(ip), 'streets': streets}


def _structure(engine):
    """(Python-level array operations per iteration, element-wise work per iteration) of a built engine."""
    s = engine.solver
    h = s.hands.n
    ops = elems = 0.0
    for run in s.runs():
        n = run.layer.n
        for nd in run.tree.decisions:
            k = len(nd.actions)
            ops += 2 * (16 * k + 8)
            elems += 2 * k * n * h[nd.player] * 14
        ops += 2 * 30 * run.tree.terminals
        elems += 2 * run.tree.terminals * n * (h[0] + h[1]) * 52 * 3
    return ops, elems


def calibrate(backend='numpy', dtype=None, seed=0, compact=False):
    """Seconds per array operation and per element of work on THIS machine, from two short real solves (cached).
    seconds_per_iteration ~= a * ops + b * elems; labelled an estimate wherever it is shown."""
    key = (backend, dtype, compact) if compact else (backend, dtype)
    if key in _CAL:
        return _CAL[key]
    points = []
    for street, board, oop, ip in CALIBRATION_SPOTS:
        eng = make_engine(_spot_spec(street, board, oop, ip), backend, dtype, compact=compact)
        try:
            eng.iterate()
            t0 = perf_counter()
            eng.iterate()
            eng.iterate()
            sec = (perf_counter() - t0) / 2
            eng.be.sync()
            ops, elems = _structure(eng)
        finally:
            eng.close()
        points.append((ops, elems, sec))
    (o1, e1, s1), (o2, e2, s2) = points
    det = o1 * e2 - o2 * e1
    a = b = None
    if abs(det) > 1e-9:
        a, b = (s1 * e2 - s2 * e1) / det, (o1 * s2 - o2 * s1) / det
    if a is None or a <= 0 or b <= 0:
        b = max(s1 / e1, s2 / e2) if e1 and e2 else 1e-9
        a = max(1e-7, (s1 - b * e1) / o1 if o1 else 1e-6)
        b = max(b * 0.5, 1e-12)
    _CAL[key] = {'a': a, 'b': b, 'points': points}
    return _CAL[key]


def estimate_iteration_seconds(spec, backend='numpy', dtype=None, free_bytes=None, compact=False, auto_compact=False):
    """{seconds_per_iteration, memory_mb, ops, elements}: a structure-based estimate from the calibration. An estimate."""
    spec = se.normalize(spec)
    board, hands = se.hands_of(spec, 'gpu' if backend in ('cupy', 'gpu') else 'numpy')
    cal = calibrate(backend, dtype, compact=compact)
    kind = spec['street']
    be = arraybackend.get(backend, dtype, 0, compact)
    if kind == 'river':
        bets, allin, raises, rallin, mr = se._tree_opts(spec, 'river')
        tree = river.Tree(spec['pot'], spec['stack'], bets, allin, raises, rallin, mr, start=spec.get('start'))
        n = [len(h) for h in hands]
        runs = [(tree, 1)]
    else:
        if kind == 'turn':
            game = turn.Game(board, spec['pot'], spec['stack'], hands, se.game_opts(spec))
            reps = len(game.make_plan(True))
            runs = [(game.turn, 1)] + [(t['tree'], reps) for t in game.terms if t['tree'] is not None]
        else:
            game = flop.make_game(board, spec['pot'], spec['stack'], hands, se.game_opts(spec))
            reps = len(game.make_plan(True))
            runs = [(game.turn, 1)]
            free = next(c for c in range(52) if c not in board and c not in (0, 1, 2, 3))
            dummy = [[(0, 1, 1.0, '2c2d')], [(2, 3, 1.0, '2h2s')]]
            for term in flop.terminals(game):
                if term['kind'] != 'turn':
                    continue
                g = turn.Game(board + [free], term['pot'], term['stack'], dummy, game.sub_opts)
                runs.append((g.turn, reps))
                runs += [(t['tree'], reps * 48) for t in g.terms if t['tree'] is not None]
        n = game.n
    ops = elems = 0.0
    for tr, m in runs:
        for nd in tr.decisions:
            k = len(nd.actions)
            ops += 2 * (16 * k + 8)
            elems += 2 * k * m * n[nd.player] * 14
        ops += 2 * 30 * tr.terminals
        elems += 2 * tr.terminals * m * (n[0] + n[1]) * 52 * 3
    plan = memory_plan_for(spec, backend, dtype, free_bytes, compact, auto_compact)
    return {'seconds_per_iteration': cal['a'] * ops + cal['b'] * elems, 'memory_mb': round(plan['total'] / 1e6),
            'ops': ops, 'elements': elems, 'dtype': plan['dtype'], 'compact': plan.get('compact', False), 'chunk': plan.get('chunk'), 'fits': plan['fits'], 'notes': plan['notes']}
