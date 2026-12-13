"""The solve engines behind "Solve this hand", behind one small interface so the job manager does not care which
street a solve starts on.

A solve is described by a plain dict, its *spec* (see `normalize`): the street it starts on, the board known at that
point, the pot and effective stack at the start of that street, both ranges, and for each street from there on the
bet and raise sizes of its betting tree. The same spec always builds the same game, so a spec has a digest and a
stored solve can be reused, resumed and read back.

    river  ->  river.py   (RiverSolver)
    turn   ->  turn.py    (TurnSolver, rivers included)
    flop   ->  flop.py    (FlopSolver, turns and rivers included)

An engine can iterate, report an exploitability, write its whole state (regrets and strategy sums, so a resume is
exact: the same numbers as a run that was never interrupted) and read it back, and show any node of its tree:
`view(steps)` where a step is {'a': action index} or {'card': 'Ah'}.
Everything is the standard library; nothing here talks to the network.
"""
import gzip
import hashlib
import json
import os
import sys
from array import array
from math import isfinite
from time import perf_counter

from . import locks as lk, river, solvestore, turn

ENGINE_VERSION = {'river': 1, 'turn': 1, 'flop': 1}
STREETS = ('flop', 'turn', 'river')
BOARD_CARDS = {'flop': 3, 'turn': 4, 'river': 5}
MAX_COMBOS = {'river': river.MAX_COMBOS, 'turn': turn.MAX_COMBOS, 'flop': 60}
# the array engines (NumPy / GPU) take wider ranges: set from docs/ARRAY_SOLVER_TIMINGS.md (the memory plan still refuses what does not fit)
MAX_COMBOS_ARRAY = {'river': 600, 'turn': 400, 'flop': 110}      # NumPy
# THE place to raise the graphics card's limits (hands per side). The card may take more than NumPy because its time per iteration
# hardly grows with the hand count on the flop (docs/SOLVER_STORAGE_TIMINGS.md); today it equals NumPy's until measured on the card
# (poker_lab/tools/gpu_sweep.py). A GPU solve is allowed max(MAX_COMBOS_GPU, MAX_COMBOS_ARRAY) so a benchmark that lifts
# MAX_COMBOS_ARRAY and MAX_COMBOS in place lifts the card too.
MAX_COMBOS_GPU = dict(MAX_COMBOS_ARRAY)
# Measured on an RTX 3090 (24 GB), 2026-11-29, research-output/gpu-selftest/sweep-big.txt: a 600-hand flop with one bet size ran at
# 0.61 s per iteration in 2.7 GB of card memory (NumPy: 18.5 s at 300 hands); two sizes and a raise at 200 hands, 1.9 s in 2.9 GB;
# an 800-hand turn, 0.09 s. Nothing larger was measured. A smaller card is still held back by the memory plan, which reads the
# card's own free memory, not by these numbers.
MAX_COMBOS_GPU.update({'flop': 600, 'turn': 800})


def combo_limits(engine='python'):
    """Hands per side by street for an engine: 'python', 'numpy' or 'gpu' (a fresh dict, read at call time)."""
    if engine == 'gpu' or engine == 'cupy':
        return {k: max(MAX_COMBOS_GPU.get(k, 0), MAX_COMBOS_ARRAY[k]) for k in MAX_COMBOS_ARRAY}
    return MAX_COMBOS_ARRAY if engine == 'numpy' else MAX_COMBOS
SIZE_LIMITS = (0.02, 10.0)          # pot fractions the trees of a hand solve may use (wider than the Solver tab's)
MAX_BET_SIZES, MAX_RAISE_SIZES = 3, 3
RANGE_FLOOR = 0.05                  # weight given to a player's actual hand when it is not in the range
TARGETS = (0.02, 0.01, 0.005, 0.0025)


class SpecError(ValueError):
    """The inputs cannot be solved as given; the message says which one to change."""


# --------------------------------------------------------------------------- the spec
def _sizes(name, values, limit):
    if not isinstance(values, (list, tuple)) or len(values) > limit:
        raise SpecError(f'{name} must be a list of at most {limit} sizes')
    out = []
    for v in values:
        if type(v) is bool or not isinstance(v, (int, float)) or not isfinite(v) or not SIZE_LIMITS[0] <= v <= SIZE_LIMITS[1]:
            raise SpecError(f'{name} must be fractions of the pot from {SIZE_LIMITS[0]} to {SIZE_LIMITS[1]}')
        out.append(round(float(v), 6))
    return sorted(set(out))


def _streets_from(street):
    return STREETS[STREETS.index(street):]


def _start(start, street, max_raises):
    bad = SpecError('The starting point of the betting is not valid')
    if not isinstance(start, dict) or set(start) != {'c', 'player', 'used'}:
        raise bad
    c, used, player = start['c'], start['used'], start['player']
    if not (isinstance(c, list) and len(c) == 2 and isinstance(used, list) and len(used) == 2) or player not in (0, 1) \
            or type(player) is not int:
        raise bad
    if any(type(x) is bool or not isinstance(x, (int, float)) or not isfinite(x) or not 0 <= x <= river.POT_LIMIT for x in c):
        raise bad
    if any(type(u) is not int or not 0 <= u <= 2 for u in used):
        raise bad
    return {'c': [int(x) if x == int(x) else float(x) for x in c], 'player': player, 'used': list(used)}


def normalize(spec):
    """Validate a spec and return it in canonical form (sorted sizes, plain numbers). Raises SpecError."""
    if not isinstance(spec, dict):
        raise SpecError('The solve inputs must be an object')
    street = spec.get('street')
    if street not in STREETS:
        raise SpecError('The solve must start on the flop, turn or river')
    board = spec.get('board')
    if not isinstance(board, list) or len(board) != BOARD_CARDS[street] or \
            any(type(c) is not str for c in board):
        raise SpecError(f'A {street} solve needs a board of {BOARD_CARDS[street]} cards')
    cards = [river.card_index(c) for c in board]
    if len(set(cards)) != len(cards):
        raise SpecError('The board has a repeated card')
    out = {'street': street, 'board': [river.card_name(c) for c in cards]}
    for key in ('pot', 'stack'):
        v = spec.get(key)
        if type(v) is bool or not isinstance(v, (int, float)) or not isfinite(v) or not 0.01 <= v <= river.POT_LIMIT:
            raise SpecError(f'The {key} must be a number above 0')
        out[key] = int(v) if v == int(v) else float(v)
    for side in ('oop', 'ip'):
        rng = spec.get(side)
        if not isinstance(rng, dict) or not rng:
            raise SpecError(f'The {"out-of-position" if side == "oop" else "in-position"} range is empty')
        out[side] = {str(k): (int(w) if w == int(w) else float(w)) for k, w in sorted(rng.items())}
    given = spec.get('streets')
    if not isinstance(given, dict):
        raise SpecError('Bet sizes are missing')
    out['streets'] = {}
    for st in _streets_from(street):
        cfg = given.get(st)
        if not isinstance(cfg, dict):
            raise SpecError(f'The {st} bet sizes are missing')
        for flag in ('allin', 'raise_allin'):
            if type(cfg.get(flag, False)) is not bool:
                raise SpecError('The all-in options must be true or false')
        mr = cfg.get('max_raises', 0)
        if type(mr) is not int or not 0 <= mr <= 2:
            raise SpecError('Raises per player must be 0, 1 or 2')
        bets = _sizes(f'The {st} bet sizes', cfg.get('bets', []), MAX_BET_SIZES)
        raises = _sizes(f'The {st} raise sizes', cfg.get('raises', []), MAX_RAISE_SIZES) if mr else []
        if not bets and not cfg.get('allin', False):
            raise SpecError(f'Choose at least one {st} bet size')
        if mr and not raises and not cfg.get('raise_allin', False):
            raise SpecError(f'Choose a {st} raise size or all-in, or allow no raises')
        out['streets'][st] = {'bets': bets, 'allin': bool(cfg.get('allin', False)), 'raises': raises,
                              'raise_allin': bool(cfg.get('raise_allin', False)) and bool(mr), 'max_raises': mr}
    if spec.get('start') is not None:                      # a re-solve from a node part-way through the first street
        out['start'] = _start(spec['start'], street, out['streets'][street]['max_raises'])
    if spec.get('locks'):                                  # only when there are locks: an unlocked spec keeps its digest
        try:
            out['locks'] = lk.normalize(spec['locks'])
        except lk.LockError as exc:
            raise SpecError(str(exc)) from None
    return out


def digest_of(spec):
    """Identity of a game: the engine and its version plus the canonical spec (not the time budget or target)."""
    spec = normalize(spec)
    payload = {'engine': spec['street'], 'version': ENGINE_VERSION[spec['street']], 'spec': spec}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def hands_of(spec, engine='python'):
    """(board cards, [oop combos, ip combos]) with the board removed. Raises SpecError past the combo cap of `engine`."""
    spec = normalize(spec)
    board = [river.card_index(c) for c in spec['board']]
    hands = []
    for side, label in (('oop', 'out-of-position'), ('ip', 'in-position')):
        try:
            combos = river.expand_range(spec[side], board, f'{label} range')
        except ValueError as exc:
            raise SpecError(str(exc)) from None
        if not combos:
            raise SpecError(f'The {label} range has no hands left once the board cards are removed')
        limit = combo_limits(engine)[spec['street']]
        if len(combos) > limit:
            raise SpecError(f'The {label} range has {len(combos)} hands after removing the board; a {spec["street"]} solve '
                            f'takes at most {limit}. Narrow that range (drop the weakest hands).')
        hands.append(combos)
    return board, hands


# --------------------------------------------------------------------------- state files
_BIG = sys.byteorder == 'big'


def _write_rows(f, rows):
    for row in rows:
        a = row if isinstance(row, array) else array('d', row)
        if _BIG:
            a = array('d', a)
            a.byteswap()
        f.write(a.tobytes())


def _read_rows(f, rows):
    """New float64 arrays the lengths of `rows`, read from the stream one row at a time (a flop state can be gigabytes)."""
    out = []
    for row in rows:
        n = row if isinstance(row, int) else len(row)
        data = f.read(8 * n)
        if len(data) != 8 * n:
            raise SpecError('The saved solve is cut short')
        a = array('d')
        a.frombytes(data)
        if _BIG:
            a.byteswap()
        out.append(a)
    if f.read(1):
        raise SpecError('The saved solve does not match these inputs')
    return out


def write_state(engine, path, extra=None, codec=None):
    """Write the engine's regrets and strategy sums next to a small header, gzip, atomically. Format 1 (codec None or 'exact'):
    float64 rows, an exact resume. Format 2 (codec 'q16' or 'q8', see solvestore.py): quantised rows with stated error bounds."""
    rows = engine.state_rows()
    header = {'engine': engine.kind, 'version': ENGINE_VERSION[engine.kind], 'iterations': engine.iterations,
              'rows': len(rows), 'values': sum(len(r) for r in rows),
              **(engine.state_extra() if hasattr(engine, 'state_extra') else {}), **(extra or {})}
    tmp = f'{path}.tmp'
    if codec in (None, 'exact'):
        with gzip.open(tmp, 'wb', compresslevel=1) as f:
            f.write(json.dumps(header).encode() + b'\n')
            _write_rows(f, rows)
    else:
        write_state_rows(tmp, header, rows, codec)
        header = read_header(tmp)
    os.replace(tmp, path)
    return header


def write_state_rows(path, header, rows, codec):
    """A format-2 file from rows already in memory (also what `Compact stored solves` uses on an old file's rows)."""
    import io
    body = io.BytesIO()
    stats = solvestore.write_rows(body, rows, codec)
    head = {**header, 'format': solvestore.FORMAT, 'quant': stats, 'exact': False}
    with gzip.open(path, 'wb', compresslevel=6) as f:
        f.write(json.dumps(head).encode() + b'\n')
        f.write(body.getbuffer())
    return head


def read_header(path):
    """The header line of a state file of either format."""
    with gzip.open(path, 'rb') as f:
        return json.loads(f.readline())


def read_rows_of(path, template=None):
    """(header, rows) of a state file of either format. `template` (row lengths) is needed for format 2; format 1 can do without."""
    with gzip.open(path, 'rb') as f:
        header = json.loads(f.readline())
        template = template if template is not None else None
        if header.get('format', 1) == 1:
            if template is None:
                raise SpecError('The row lengths are needed to read this state')
            return header, _read_rows(f, template)
        return header, solvestore.read_rows(f, template)


def read_state(engine, path):
    """Load a state file (format 1 or 2) written by `write_state` into a freshly built engine of the same spec."""
    with gzip.open(path, 'rb') as f:
        header = json.loads(f.readline())
        if header.get('engine') != engine.kind or header.get('version') != ENGINE_VERSION[engine.kind]:
            raise SpecError('The saved solve was made by a different version of the solver')
        have = header.get('dtype', 'float64')
        want = engine.state_dtype() if hasattr(engine, 'state_dtype') else 'float64'
        if have != want:
            raise SpecError(f'This solve was started with {have} numbers and this engine uses {want}: the state does not convert '
                            'exactly, so continue it on the engine that started it.')
        rows = engine.state_template() if hasattr(engine, 'state_template') else [len(r) for r in engine.state_rows()]
        if header.get('rows') != len(rows) or header.get('values') != sum(rows):
            raise SpecError('The saved solve does not match these inputs')
        fmt = header.get('format', 1)
        if fmt == 1:
            data = _read_rows(f, rows)
        elif fmt == solvestore.FORMAT:
            try:
                data = solvestore.read_rows(f, rows)
            except solvestore.StoreError as exc:
                raise SpecError(str(exc)) from None
        else:
            raise SpecError('The saved solve was written by a newer version of the program')
        engine.set_state_rows(data, header['iterations'])
    return header


# --------------------------------------------------------------------------- shared pieces
def _tree_opts(spec, street):
    cfg = spec['streets'][street]
    return cfg['bets'], cfg['allin'], cfg['raises'], cfg['raise_allin'], cfg['max_raises']


def game_opts(spec):
    """The `opts` dict turn.Game and flop.FlopGame expect, with each street's own raise settings."""
    sizes = spec['streets']
    opts = {'raise_sizes': [], 'raise_allin': False, 'max_raises': 0}
    for st in ('flop', 'turn', 'river'):
        if st in sizes:
            c = sizes[st]
            opts.update({f'{st}_bets': c['bets'], f'{st}_allin': c['allin'], f'{st}_raise_sizes': c['raises'],
                         f'{st}_raise_allin': c['raise_allin'], f'{st}_max_raises': c['max_raises']})
    if spec.get('start'):                                   # a re-solve begins part-way through its first street
        opts[f"{spec['street']}_start"] = spec['start']
    return opts


def memory_mb():
    """This process's resident memory in MB (current on Linux, else the peak)."""
    try:
        with open('/proc/self/statm') as f:
            return int(f.read().split()[1]) * os.sysconf('SC_PAGE_SIZE') / 1e6
    except (OSError, ValueError, AttributeError, IndexError):
        try:
            import resource
            peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            return peak / (1e6 if sys.platform == 'darwin' else 1e3)
        except (ImportError, OSError):
            return 0.0


def apply_locks(spec, solver, tree, hands):
    """Compile spec['locks'] against the first-street tree and the ranges and hand them to the solver. Returns the compiled form."""
    try:
        compiled = lk.compile_spec(spec, tree, hands)
    except lk.LockError as exc:
        raise SpecError(str(exc)) from None
    if compiled:
        solver.set_locks(compiled)
    return compiled


class Engine:
    kind = ''
    iterations = 0
    pot = 0
    reps = 0                         # symmetry-merged cards, for display
    compiled = None                  # the locks in force (locks.compile_tree form), {} / None when none
    exact = None                     # (mean gap, values, best, gains) of the last finalize

    def lock_head(self):
        """What a locked solve shows instead of one exploitability figure (locks.lock_fields); {} when nothing is locked."""
        if not self.compiled or self.exact is None:
            return {}
        tree = self._lock_tree()
        return {'locked': True, 'lock': lk.lock_fields(self.spec, tree, self.compiled, self.exact, self.pot),
                'lock_keys': {str(nid): key for nid, key in lk.keys_by_id(tree).items() if nid in self.compiled}}

    def close(self):
        pass

    def numbers(self):
        """{'exploitability_chips', 'values'}: the exact best-response numbers of the current average strategy, without
        building the views a finished solve is browsed through (used by the self-test and the benchmark)."""
        expl, values, best, gains = self.solver.exploitability()
        return {'exploitability_chips': expl, 'values': [float(v) for v in values]}


# --------------------------------------------------------------------------- river
class RiverEngine(Engine):
    kind = 'river'
    streets = ('river',)

    def __init__(self, spec, wide=False):
        spec = self.spec = normalize(spec)
        board, hands = hands_of(spec, 'gpu' if wide else 'python')
        bets, allin, raises, rallin, mr = _tree_opts(spec, 'river')
        tree = river.Tree(spec['pot'], spec['stack'], bets, allin, raises, rallin, mr, start=spec.get('start'))
        if tree.root is None:
            raise SpecError(f'The river betting has more than {river.MAX_NODES} decision points. '
                            'Use fewer river sizes, allow fewer raises, or turn off all-in.')
        try:
            self.solver = river.RiverSolver(tree, hands, board)
        except ValueError as exc:
            raise SpecError(str(exc)) from None
        self.compiled = apply_locks(spec, self.solver, tree, hands)
        self.pot, self.board, self.hands = spec['pot'], board, hands
        self.report = None

    @property
    def iterations(self):
        return self.solver.iterations

    def iterate(self):
        self.solver.iterate(1)

    def quick_exploitability(self):
        return self.solver.quick_exploitability()

    def state_rows(self):
        rows = []
        for node in self.solver.tree.decisions:
            rows += node.regret + node.ssum
        return rows

    def set_state_rows(self, rows, iterations):
        i = 0
        for node in self.solver.tree.decisions:
            k = len(node.actions)
            node.regret, node.ssum = [list(r) for r in rows[i:i + k]], [list(r) for r in rows[i + k:i + 2 * k]]
            i += 2 * k
        self.solver.iterations = iterations
        self.report = None

    def finalize(self, stopped='stopped', seconds=0.0):
        s = self.solver
        avg = s.average_strategies()
        expl, values, best, gains = s.exploitability(avg)
        o = self.spec['streets']['river']
        self.report = river._report(s, s.tree, self.board, avg, expl, values, best, gains, stopped, seconds,
                                    o['bets'], o['allin'], o['raises'], o['raise_allin'], o['max_raises'])
        self.expl = expl
        self.exact = (expl, values, best, gains)
        return {'exploitability_chips': expl, 'values': values}

    def _lock_tree(self):
        return self.solver.tree

    def header(self):
        r = self.report
        return {'players': r['players'], 'hands': r['hands'], 'classes': r['classes'], 'input_weights': r['input_weights'],
                'board': r['board'], 'pot': r['pot'], 'stack': r['stack'], 'combos': r['combos'],
                'tree': r['tree'], 'values': r['values'], 'exploitability': r['exploitability'], **self.lock_head()}

    def view(self, steps):
        nodes = self.report['nodes']
        node, board, trail = nodes[0], list(self.report['board']), []
        for s in steps:
            child = node['children'][s['a']]
            trail.append(node['actions'][s['a']]['label'])
            if 'node' not in child:
                return {'street': 'river', 'board': board, 'entry': None, 'chance': None, 'end': child['end'], 'trail': trail}
            node = nodes[child['node']]
        return {'street': 'river', 'board': board, 'entry': node, 'chance': None, 'end': None, 'trail': trail}


# --------------------------------------------------------------------------- turn
class TurnEngine(Engine):
    kind = 'turn'
    streets = ('turn', 'river')

    def __init__(self, spec, wide=False):
        spec = self.spec = normalize(spec)
        board, hands = hands_of(spec, 'gpu' if wide else 'python')
        t, r = spec['streets']['turn'], spec['streets']['river']
        game = turn.Game(board, spec['pot'], spec['stack'], hands, game_opts(spec))
        if game.turn.root is None:
            raise SpecError(f'The turn betting has more than {turn.MAX_TURN_NODES} decision points. '
                            'Use fewer turn sizes, allow fewer raises, or turn off all-in.')
        if any(term['tree'] is not None and term['tree'].root is None for term in game.terms):
            raise SpecError(f'A river betting tree has more than {turn.MAX_RIVER_NODES} decision points. '
                            'Use fewer river sizes, allow fewer raises, or turn off all-in.')
        states = turn.state_count(game)
        if states > turn.MAX_STATES:
            raise SpecError(f'This betting tree needs {states} river games and the limit is {turn.MAX_STATES}. '
                            'Use fewer bet sizes, allow fewer raises, or turn off all-in.')
        try:
            self.solver = turn.TurnSolver(game, 1, True, True, False)
        except ValueError as exc:
            raise SpecError(str(exc)) from None
        self.compiled = apply_locks(spec, self.solver.state, game.turn, hands)
        self.game, self.pot, self.board = game, spec['pot'], board
        self.reps = len(self.solver.plan)
        self.solution = None

    @property
    def iterations(self):
        return self.solver.iterations

    def iterate(self):
        self.solver.iterate(1)

    def quick_exploitability(self):
        return self.solver.quick_exploitability()

    def _states(self):
        yield self.solver.state
        for key in sorted(self.solver.bank.states):
            yield self.solver.bank.states[key]

    def state_rows(self):
        rows = []
        for st in self._states():
            for nid in sorted(st.regret):
                rows += st.regret[nid] + st.ssum[nid]
        return rows

    def set_state_rows(self, rows, iterations):
        i = 0
        for st in self._states():
            for nid in sorted(st.regret):
                k = len(st.regret[nid])
                st.regret[nid], st.ssum[nid] = rows[i:i + k], rows[i + k:i + 2 * k]
                i += 2 * k
                if st.sigma:
                    st.sigma[nid] = turn.regret_match(st.regret[nid])
                    if st.locks and nid in st.locks:
                        turn.fix_sigma(st.sigma[nid], st.locks[nid])
            st.avg = None
        self.solver.iterations = iterations
        self.solver.state.avg = None
        self.solution = None

    def finalize(self, stopped='stopped', seconds=0.0, history=()):
        s = self.solver
        expl, values, best, gains = s.exploitability()
        s.finalize()
        self.solution = turn.Solution(self.game, s, expl, values, best, gains, stopped, seconds, seconds, list(history))
        self.summary = self.solution.summary()
        self.expl = expl
        self.exact = (expl, values, best, gains)
        return {'exploitability_chips': expl, 'values': values}

    def _lock_tree(self):
        return self.game.turn

    def header(self):
        r = self.summary
        return {'players': r['players'], 'hands': r['hands'], 'classes': r['classes'], 'input_weights': r['input_weights'],
                'board': r['board'], 'pot': r['pot'], 'stack': r['stack'], 'combos': r['combos'],
                'tree': r['tree'], 'values': r['values'], 'exploitability': r['exploitability'], 'isomorphism': self.iso_info(), **self.lock_head()}

    def iso_info(self):
        return turn.iso_info(self.game, True)

    def view(self, steps):
        sol, nodes = self.solution, self.summary['nodes']
        node, board, trail, level, term = nodes[0], list(self.summary['board']), [], 'turn', None
        i = 0
        while i < len(steps):
            s = steps[i]
            i += 1
            if 'card' in s:
                raise SpecError('That step is not a card position')
            child = node['children'][s['a']]
            trail.append(node['actions'][s['a']]['label'])
            if 'node' in child:
                node = nodes[child['node']]
                continue
            if 'river' not in child:
                return {'street': level, 'board': board, 'entry': None, 'chance': None, 'end': child['end'], 'trail': trail}
            term = child['river']
            if i >= len(steps):                                   # a river card is to be picked
                return {'street': 'river', 'board': board, 'entry': None, 'end': None, 'trail': trail,
                        'chance': self._cards(term)}
            if 'card' not in steps[i]:
                raise SpecError('Pick a river card first')
            card = steps[i]['card']
            i += 1
            data = sol.river(term, card)
            nodes, node, level = data['nodes'], data['nodes'][0], 'river'
            board = board + [card]
            trail.append(card)
        return {'street': level, 'board': board, 'entry': node, 'chance': None, 'end': None, 'trail': trail}

    def _cards(self, term):
        return {'street': 'river', 'terminal': term,
                'cards': [{'card': c['card'], 'solved_as': c['solved_as']} for c in self.summary['rivers']]}


def make_engine(spec, engine='python', dtype=None, **options):
    """The engine for a spec. engine: 'python' (the reference), 'numpy' or 'gpu' (arrayengine; `dtype` float64/float32)."""
    spec = normalize(spec)
    if engine in ('numpy', 'gpu'):
        from . import arrayengine
        return arrayengine.make_engine(spec, 'cupy' if engine == 'gpu' else 'numpy', dtype, **options)
    kind = spec['street']
    if kind == 'river':
        return RiverEngine(spec)
    if kind == 'turn':
        return TurnEngine(spec)
    from . import flopengine
    return flopengine.FlopEngine(spec)


def estimate_trees(spec):
    """Build only the betting trees of a spec (no ranges, no solver) and raise SpecError when one is over its limit.
    The ranges in `spec` are not looked at."""
    spec = normalize(spec)
    street = spec['street']
    if street == 'river':
        c = spec['streets']['river']
        if river.Tree(spec['pot'], spec['stack'], c['bets'], c['allin'], c['raises'], c['raise_allin'], c['max_raises'], start=spec.get('start')).root is None:
            raise SpecError(f'The river betting has more than {river.MAX_NODES} decision points. '
                            'Use fewer river sizes, allow fewer raises, or turn off all-in.')
        return
    dummy = [[(0, 1, 1.0, '2c2d')], [(2, 3, 1.0, '2h2s')]]
    board = [river.card_index(c) for c in spec['board']]
    if street == 'turn':
        game = turn.Game(board, spec['pot'], spec['stack'], dummy, game_opts(spec))
        if game.turn.root is None:
            raise SpecError(f'The turn betting has more than {turn.MAX_TURN_NODES} decision points. '
                            'Use fewer turn sizes, allow fewer raises, or turn off all-in.')
        if any(t['tree'] is not None and t['tree'].root is None for t in game.terms):
            raise SpecError(f'A river betting tree has more than {turn.MAX_RIVER_NODES} decision points. '
                            'Use fewer river sizes, allow fewer raises, or turn off all-in.')
        return
    from . import flopengine
    flopengine.check_trees(spec, board, dummy)


def estimate(spec, engine='python'):
    """Facts about the size of a solve, without solving: combos, nodes, memory. The time estimate lives with the
    job manager (it needs the calibration run). `engine` 'numpy' or 'gpu': the wider limits of the array engines apply."""
    spec = normalize(spec)
    wide = engine in ('numpy', 'gpu')
    board, hands = hands_of(spec, engine)
    info = {'street': spec['street'], 'combos': {'oop': len(hands[0]), 'ip': len(hands[1])}}
    if spec['street'] == 'river':
        eng = RiverEngine(spec, wide=wide)
        info.update(decision_nodes=len(eng.solver.tree.decisions), games=1)
    elif spec['street'] == 'turn':
        game = turn.Game(board, spec['pot'], spec['stack'], hands, game_opts(spec))
        if game.turn.root is None or any(t['tree'] is not None and t['tree'].root is None for t in game.terms):
            TurnEngine(spec, wide=wide)                              # raises the right message
        info.update(decision_nodes=turn.node_count(game), games=turn.state_count(game), units=turn.work_units(game))
        if info['games'] > turn.MAX_STATES:
            TurnEngine(spec, wide=wide)
    else:
        from . import arrayengine, flopengine
        info.update(flopengine.estimate(spec, board, hands, arrayengine.reference_values_limit() if wide else None))
    return info
