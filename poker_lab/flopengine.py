"""The flop engine of "Solve this hand": a spec in, a solve out, the same shape as the river and turn engines.

The numbers that size a flop solve (combo and node caps, memory per stored value, time per unit of work, iterations
to reach a target) are constants at the top of this file. They come from tools/bench_flop.py, which writes
docs/FLOP_SOLVER_TIMINGS.md; nothing here is a guess.
"""
from array import array

from . import flop, river, turn
from . import solveengine as se
from .solveengine import SpecError

# ---- measured on this computer (docs/FLOP_SOLVER_TIMINGS.md)
MAX_FLOP_NODES = 12                  # decision points in the flop betting tree
BYTES_PER_VALUE = 46.0               # resident bytes per modelled stored value (peak RSS / values, grid cells above 20M values)
BASE_MB = 150                        # python, imports, plans, before the games are built
DEFAULT_MEMORY_MB = 2000
MAX_STATE_VALUES = int((DEFAULT_MEMORY_MB - BASE_MB) * 1e6 / BYTES_PER_VALUE)      # 40 million: a default flop solve fits in ~2 GB
SECONDS_PER_UNIT = 2.2e-07           # one pass of one work unit (see turn.work_units), the whole game, both players
ITERATIONS_TO_HALF_PERCENT = 100     # measured at 10 and 20 hands per side (63 and 94); wider ranges are scaled, not measured
ITERATIONS_REFERENCE_COMBOS = 20


def _dummy():
    return [[(0, 1, 1.0, '2c2d')], [(2, 3, 1.0, '2h2s')]]


def check_trees(spec, board, hands):
    """Raise SpecError, naming the input to shrink, when a betting tree of the spec is past its limit."""
    game = flop.make_game(board, spec['pot'], spec['stack'], hands, se.game_opts(spec))
    if game.turn.root is None or len(game.turn.decisions) > MAX_FLOP_NODES:
        raise SpecError(f'The flop betting has more than {MAX_FLOP_NODES} decision points. '
                        'Use fewer flop sizes, allow fewer raises, or turn off all-in.')
    free = next(c for c in range(52) if c not in board and c not in (0, 1, 2, 3))
    for t, term in enumerate(flop.terminals(game)):
        if term['kind'] != 'turn':
            continue
        g = turn.Game(board + [free], term['pot'], term['stack'], _dummy(), game.sub_opts)
        if g.turn.root is None:
            raise SpecError(f'The turn betting has more than {turn.MAX_TURN_NODES} decision points. '
                            'Use fewer turn sizes, allow fewer raises, or turn off all-in.')
        if any(x['tree'] is not None and x['tree'].root is None for x in g.terms):
            raise SpecError(f'A river betting tree has more than {turn.MAX_RIVER_NODES} decision points. '
                            'Use fewer river sizes, allow fewer raises, or turn off all-in.')
    return game


def _facts(spec, board, hands):
    game = flop.make_game(board, spec['pot'], spec['stack'], hands, se.game_opts(spec))
    if game.turn.root is None or len(game.turn.decisions) > MAX_FLOP_NODES:
        check_trees(spec, board, _dummy())
    reps = len(game.make_plan(True))
    units = (sum(len(n.actions) * game.n[n.player] * 3 + game.n[1 - n.player] for n in game.turn.decisions)
             + game.turn.terminals * sum(game.n) * 2)
    nodes, values = len(game.turn.decisions), 0.0
    free = next(c for c in range(52) if c not in board)
    k_avg = 2.2
    mean = sum(game.n) / 2 * 0.93
    for term in flop.terminals(game):
        if term['kind'] != 'turn':
            units += reps * sum(game.n) * 3 * 44 / 4
            continue
        g = turn.Game(board + [free], term['pot'], term['stack'], hands, game.sub_opts)
        if g.turn.root is None or any(x['tree'] is not None and x['tree'].root is None for x in g.terms):
            check_trees(spec, board, _dummy())
        sub_nodes = turn.node_count(g)
        nodes += reps * sub_nodes
        values += reps * sub_nodes * k_avg * mean * 2
        units += reps * turn.work_units(g)
    values += len(game.turn.decisions) * k_avg * mean * 2
    return {'decision_nodes': nodes, 'games': reps, 'units': units, 'values': values, 'turn_cards_solved': reps,
            'combos': {'oop': game.n[0], 'ip': game.n[1]}}


def estimate(spec, board, hands, max_values=None):
    """Facts and a time and memory estimate for a flop solve, without solving it. `max_values`: the limit for the array engines
    (from the computer's free memory, for turning the finished solve into views) instead of the fixed one."""
    facts = _facts(spec, board, hands)
    if max_values and facts['values'] > max_values:
        raise SpecError(f'The finished flop solve would need about {(BASE_MB + facts["values"] * BYTES_PER_VALUE / 1e6) / 1000:.1f} GB of '
                        'computer memory to be turned into the views you browse, more than is free. Use fewer bet sizes on the turn '
                        'and river, allow no raises, or narrow the ranges.')
    if not max_values and facts['values'] > MAX_STATE_VALUES:
        raise SpecError(f'This flop solve would hold about {facts["values"] / 1e6:.0f} million values '
                        f'(about {(BASE_MB + facts["values"] * BYTES_PER_VALUE / 1e6) / 1000:.1f} GB of memory); the limit here is {MAX_STATE_VALUES / 1e6:.0f} million '
                        f'(about {DEFAULT_MEMORY_MB / 1000:.0f} GB). Use fewer bet sizes on the turn and river, allow no raises, '
                        'or narrow the ranges.')
    return {'decision_nodes': facts['decision_nodes'], 'games': facts['games'], 'units': round(facts['units']),
            'values': round(facts['values']), 'seconds_per_iteration': facts['units'] * SECONDS_PER_UNIT,
            'iterations_to_half_percent': round(ITERATIONS_TO_HALF_PERCENT * max(1.0, sum(facts['combos'].values()) / 2 / ITERATIONS_REFERENCE_COMBOS) ** 0.5),
            'memory_mb': round(BASE_MB + facts['values'] * BYTES_PER_VALUE / 1e6), 'turn_cards_solved': facts['turn_cards_solved']}


class FlopEngine(se.Engine):
    kind = 'flop'
    streets = ('flop', 'turn', 'river')

    def __init__(self, spec, iso=True, wide=False, max_values=None):
        """wide / max_values: the array engines build this only to write the finished solve's views, so they take wider ranges
        and a memory limit set from the host's free memory instead of the fixed one."""
        spec = self.spec = se.normalize(spec)
        board, hands = se.hands_of(spec, 'gpu' if wide else 'python')
        facts = _facts(spec, board, hands)
        if facts['values'] > (max_values or MAX_STATE_VALUES):
            if max_values:
                raise SpecError(f'The finished flop solve would need about {(BASE_MB + facts["values"] * BYTES_PER_VALUE / 1e6) / 1000:.1f} GB of '
                                'computer memory to be turned into the views you browse, more than is free. Use fewer bet sizes on the turn '
                                'and river, allow no raises, or narrow the ranges.')
            estimate(spec, board, hands)                                  # raises the right message
        game = flop.make_game(board, spec['pot'], spec['stack'], hands, se.game_opts(spec))
        try:
            self.solver = flop.FlopSolver(game, iso=iso, compact=True)
        except ValueError as exc:
            raise SpecError(str(exc)) from None
        self.compiled = se.apply_locks(spec, self.solver.state, game.turn, hands)
        self.game, self.pot, self.board = game, spec['pot'], board
        self.reps = self.solver.reps
        self.solution = self.summary = None

    @property
    def iterations(self):
        return self.solver.iterations

    def iterate(self):
        self.solver.iterate(1)

    def quick_exploitability(self):
        return self.solver.quick_exploitability()

    # ---- exact resume: regrets and strategy sums of every game, in a fixed order
    def _states(self):
        yield self.solver.state
        for _, sub in self.solver.bank.solvers():
            yield sub.state
            for key in sorted(sub.bank.states):
                yield sub.bank.states[key]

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
            st.avg = None
        self.solver.iterations = iterations
        for _, sub in self.solver.bank.solvers():
            sub.iterations = iterations
        self.solution = self.summary = None

    def finalize(self, stopped='stopped', seconds=0.0, history=()):
        s = self.solver
        expl, values, best, gains = s.exploitability()
        s.finalize()
        self.solution = flop.FlopSolution(self.game, s, expl, values, best, gains, stopped, seconds, history)
        self.summary = self.solution.summary()
        self.expl = expl
        self.exact = (expl, values, best, gains)
        self._turns = {}
        return {'exploitability_chips': expl, 'values': values}

    def _lock_tree(self):
        return self.game.turn

    def header(self):
        r = self.summary
        return {'players': r['players'], 'hands': r['hands'], 'classes': r['classes'], 'input_weights': r['input_weights'],
                'board': r['board'], 'pot': r['pot'], 'stack': r['stack'], 'combos': r['combos'],
                'tree': r['tree'], 'values': r['values'], 'exploitability': r['exploitability'], 'isomorphism': self.iso_info(), **self.lock_head()}

    def iso_info(self):
        """Whether the turn cards were solved through suit isomorphism in this solve, and why not (turn.iso_info)."""
        from . import turn as _turn
        return _turn.iso_info(self.game, self.solver.iso)

    # ---- reading the solve
    def _turn(self, t, card):
        key = (t, card)
        if key not in self._turns:
            if len(self._turns) > 6:
                self._turns.pop(next(iter(self._turns)))
            self._turns[key] = self.solution.turn_nodes(t, card)
        return self._turns[key]

    def _cards(self, summary, street, terminal):
        return {'street': street, 'terminal': terminal,
                'cards': [{'card': c['card'], 'solved_as': c['solved_as']} for c in summary]}

    def view(self, steps):
        sol, summ = self.solution, self.summary
        nodes = summ['nodes']
        node, board, trail, i = nodes[0], list(summ['board']), [], 0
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
            if 'turn' not in child:
                return {'street': 'flop', 'board': board, 'entry': None, 'chance': None, 'end': child['end'], 'trail': trail}
            t = child['turn']
            if i >= len(steps):
                return {'street': 'turn', 'board': board, 'entry': None, 'end': None, 'trail': trail,
                        'chance': self._cards(summ['turns'], 'turn', t)}
            if 'card' not in steps[i]:
                raise SpecError('Pick a turn card first')
            card = river.card_index(steps[i]['card'])
            if card in self.game.board:
                raise SpecError('That card is already on the board')
            i += 1
            board = board + [river.card_name(card)]
            trail.append(river.card_name(card))
            return self._below(t, card, board, trail, steps[i:])
        return {'street': 'flop', 'board': board, 'entry': node, 'chance': None, 'end': None, 'trail': trail}

    def _below(self, t, card, board, trail, steps):
        """Nodes of the turn game under flop terminal t and turn card `card`, then its rivers."""
        got = self._turn(t, card)
        sol = self.solution
        if got is None:
            return {'street': 'turn', 'board': board, 'entry': None, 'chance': None, 'end': 'showdown', 'trail': trail}
        solver, sub, summary = got
        nodes, node, level, i = summary['nodes'], summary['nodes'][0], 'turn', 0
        expand = lambda e: sol.expand(e, card, t) if e is not None else None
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
            if i >= len(steps):
                return {'street': 'river', 'board': board, 'entry': None, 'end': None, 'trail': trail,
                        'chance': self._cards(summary['rivers'], 'river', term)}
            if 'card' not in steps[i]:
                raise SpecError('Pick a river card first')
            rcard = steps[i]['card']
            i += 1
            data = sub.river(term, rcard)
            board = board + [rcard]
            trail.append(rcard)
            nodes, node, level = data['nodes'], data['nodes'][0], 'river'
            return self._river_rest(nodes, board, trail, steps[i:], expand)
        entry = expand(node)
        return {'street': level, 'board': board, 'entry': entry, 'chance': None, 'end': None, 'trail': trail}

    def _river_rest(self, nodes, board, trail, steps, expand):
        node = nodes[0]
        for s in steps:
            if 'a' not in s:
                raise SpecError('That step is not an action')
            child = node['children'][s['a']]
            trail.append(node['actions'][s['a']]['label'])
            if 'node' not in child:
                return {'street': 'river', 'board': board, 'entry': None, 'chance': None, 'end': child['end'], 'trail': trail}
            node = nodes[child['node']]
        return {'street': 'river', 'board': board, 'entry': expand(node), 'chance': None, 'end': None, 'trail': trail}
