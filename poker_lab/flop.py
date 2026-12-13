"""Heads-up Hold'em flop solver: three streets of vector-form CFR+ with an exact best response.

What this solves: one flop board of three cards, for the two ranges given, with the flop, turn and river bet
sizes given. It is not a solution of Hold'em; the ranges are assumptions the caller supplies, and every result
carries the exploitability it reached (what a perfect opponent could win from the reported strategy over the
whole three-street game, in chips and as a share of the pot).

Game: the flop betting round, then (after a call or check-check, unless a player is all-in) a chance node over
the 49 cards not on the board, the turn betting round, a chance node over the cards left, and the river
betting round. Chance is handled the vector way, as in turn.py: every (hand, hand, turn card) with no shared
card has probability 1/45 and every river card after it 1/44, so fold, showdown and all later values sit on one
scale and the two players' values add up to the pot at the start of the flop.

Layout: the flop betting tree is walked here. Under each flop terminal (a call, or check-check) and each turn
card there is one ordinary turn-and-river game, a `turn.TurnSolver`, started from the reach the flop walk
carried into it. Turn cards that are the same up to a relabelling of suits (the flop board and both ranges
look identical after the swap) are solved once and counted for each of their twins. A flop all-in is a
showdown over every turn and river card. Everything is stored compactly (array('d') rows, no cached strategy).

Players: 0 is out of position (acts first), 1 is in position. Everything is the standard library.
"""
from array import array
from collections import OrderedDict
from operator import add
from types import SimpleNamespace

from . import river, turn
from .river import card_index, card_name, class_name, _amount
from .turn import Ctx, Bank, State, TurnSolver, Solution, node_entries, eval_walk

UNSEEN = 45                           # turn cards that can come once both hands and the flop are known


# --------------------------------------------------------------------------- the game
def make_game(board, pot, stack, hands, opts):
    """A `turn.Game` over the three flop cards whose 'turn tree' is the flop betting tree (its own river trees are
    not used). `opts` is solveengine.game_opts: flop_*, turn_* and river_* keys."""
    o = dict(opts)
    shape = {'turn_bets': o['flop_bets'], 'turn_allin': o['flop_allin'], 'river_bets': [], 'river_allin': True,
             'raise_sizes': [], 'raise_allin': False, 'max_raises': 0,
             'turn_raise_sizes': o.get('flop_raise_sizes', []), 'turn_raise_allin': o.get('flop_raise_allin', False),
             'turn_max_raises': o.get('flop_max_raises', 0), 'turn_start': o.get('flop_start'),
             'river_raise_sizes': [], 'river_raise_allin': False, 'river_max_raises': 0}
    game = turn.Game(board, pot, stack, hands, shape)
    for term in game.terms:                                  # the flop game has no river trees of its own
        term['tree'] = None
    game.sub_opts = o
    return game


def terminals(game):
    """Per flop showdown terminal: all-in on the flop, or the pot and stack the turn game starts with."""
    out = []
    for t, term in enumerate(game.terms):
        c0 = term['c0']
        out.append({'id': t, 'c0': c0, 'kind': 'turn' if c0 < game.stack else 'allin',
                    'pot': game.pot + 2 * c0, 'stack': game.stack - c0})
    return out


class SubGame(turn.Game):
    """A turn game that starts from a flop terminal. The reach it is entered with is symmetric only under the suit
    swaps that fix the flop and both ranges, so its river cards may only be merged by swaps that also keep the turn
    card itself fixed. (Entered from nothing, as in turn.py, any swap that fixes the four-card board will do.)"""

    def symmetries(self):
        suit = self.board[-1] & 3
        return [perm for perm in super().symmetries() if perm[suit] == suit]


def sub_game(game, rep, ctx, t, term):
    """The turn game under flop terminal t when turn card `rep` comes: board plus card, the combos that survive it."""
    hands = [[game.hands[p][i] for i in ctx.idx[p]] for p in (0, 1)]
    return SubGame(game.board + [rep], term['pot'], term['stack'], hands, game.sub_opts)


def count_sub_nodes(game):
    """Decision nodes of one turn game per flop terminal: (turn nodes, [river nodes per turn call])."""
    out = []
    for term in terminals(game):
        if term['kind'] != 'turn':
            out.append(None)
            continue
        g = turn.Game(game.board + [next(c for c in range(52) if c not in game.board)], term['pot'], term['stack'],
                      [[(0, 1, 1.0, '2c2d')], [(2, 3, 1.0, '2h2s')]], game.sub_opts)
        out.append(g)
    return out


class AllIn:
    """A flop all-in: the showdown over every turn and river card, with the same twin handling as a river bank."""

    def __init__(self, game, rep, ctx, term, shared, iso, compact):
        hands = [[game.hands[p][i] for i in ctx.idx[p]] for p in (0, 1)]
        g = SubGame(game.board + [rep], game.pot, game.stack, hands, game.sub_opts)
        g.terms = [{'tree': None, 'c0': term['c0'], 'node': None}]
        g.pot = game.pot
        self.game = g
        self.bank = Bank(g, list(g.make_plan(iso)), True, False, iso, compact, shared)

    def value(self, p, opp_c, weight):
        per_rep = self.bank.run(p, [(0, opp_c, None)], 'avg', weight)
        total = [0.0] * self.game.n[p]
        for vecs in per_rep:
            total = list(map(add, total, vecs[0]))
        return [x / turn.UNSEEN for x in total]


class FlopBank:
    """The turn games under every flop terminal, for the turn cards that are their orbit's representative."""

    def __init__(self, game, iso=True, compact=True):
        self.game, self.iso, self.compact = game, iso, compact
        if game.plan is None:
            game.make_plan(iso)
        self.reps = list(game.plan)
        self.terms = terminals(game)
        self.ctx = {rep: Ctx(game, rep, with_ranks=False) for rep in self.reps}
        self.subs, self.scatter = {}, {}
        for rep in self.reps:
            ctx, shared = self.ctx[rep], {}
            ok = all(ctx.idx[p] for p in (0, 1))
            for t, term in enumerate(self.terms):
                self.subs[(t, rep)] = None
                if not ok:
                    continue
                if term['kind'] == 'allin':
                    self.subs[(t, rep)] = AllIn(game, rep, ctx, term, shared, iso, compact)
                    continue
                g = sub_game(game, rep, ctx, t, term)
                try:
                    self.subs[(t, rep)] = TurnSolver(g, 1, iso, True, False, compact, shared)
                except ValueError:                           # no pair of hands can meet with this card out
                    self.subs[(t, rep)] = None
            lists = []
            for p in (0, 1):
                dest, src = [], []
                for k, s0, s1 in game.plan[rep]:
                    sigma = (s0, s1)[p]
                    kctx = ctx if k == rep else Ctx(game, k, with_ranks=False)
                    for i in kctx.idx[p]:
                        dest.append(i)
                        src.append(ctx.pos[p][sigma[i]])
                lists.append((dest, src))
            self.scatter[rep] = lists

    def _values(self, rep, p, jobs, kind, weight):
        game, ctx, q = self.game, self.ctx[rep], 1 - p
        dest, src = self.scatter[rep][p]
        out = []
        for t, opp, own in jobs:
            sub = self.subs[(t, rep)]
            opp_c = [opp[i] for i in ctx.idx[q]] if opp is not None else None
            own_c = [own[i] for i in ctx.idx[p]] if own is not None else None
            if sub is None:
                out.append(None)
                continue
            if opp_c is None or not any(opp_c):
                if kind == 'cfr' and own_c is not None and isinstance(sub, TurnSolver):
                    sub._pass(p, 'cfr', weight, opp0=[0.0] * ctx.m[q], own0=own_c)      # only the average counts
                    sub.state.avg = None
                out.append(None)
                continue
            if isinstance(sub, AllIn):
                v = sub.value(p, opp_c, weight)
            else:
                v = sub._pass(p, kind, weight, opp0=opp_c, own0=own_c if kind == 'cfr' else None)
                if kind == 'cfr':
                    sub.state.avg = None
                c0 = self.terms[t]['c0']
                compat = sub.turn_ctx.compat(p, opp_c)
                v = [x - c0 * k for x, k in zip(v, compat)]
            vec = [0.0] * game.n[p]
            for d, s_ in zip(dest, src):
                vec[d] += v[s_]
            out.append(vec)
        return out

    def run(self, p, jobs, kind, weight):
        return [self._values(rep, p, jobs, kind, weight) for rep in self.reps]

    def solvers(self):
        for key in sorted(self.subs):
            if isinstance(self.subs[key], TurnSolver):
                yield key, self.subs[key]

    def finalize(self, reach):
        """Records and averages of every turn game, given the reach the flop walk carried into each terminal."""
        for (t, rep), sub in self.solvers():
            ctx = self.ctx[rep]
            sub.turn_records, sub.reach = {}, {}
            for p in (0, 1):
                sub.turn_records[p] = {}
                if t not in reach[p]:
                    continue
                opp_full, own_full = reach[p][t]
                opp0 = [opp_full[i] for i in ctx.idx[1 - p]]
                own0 = [own_full[i] for i in ctx.idx[p]]
                rec = {}
                sub._pass(p, 'avg', record=rec, reach_out=sub.reach, opp0=opp0, own0=own0)
                sub.turn_records[p] = rec
            sub.snap = sub.bank.snapshot()


class FlopSolver(TurnSolver):
    """CFR+ over the flop betting tree with a turn game under every flop terminal and turn card.
    Inherits the walks and the iteration loop from TurnSolver; only the value of a terminal differs."""

    def __init__(self, game, iso=True, compact=True):
        self.game, self.pot, self.n, self.w = game, game.pot, game.n, game.w
        self.plan = game.plan if game.plan is not None else game.make_plan(iso)
        self.reps = list(self.plan)
        self.iso, self.precompute, self.cache, self.compact = iso, True, False, compact
        self.turn_ctx = Ctx(game, None, with_ranks=False)
        self.state = State(game.turn, self.n, compact)
        self.iterations = 0
        self.total = sum(w * c for w, c in zip(self.w[0], self.turn_ctx.compat(0, self.w[1])))
        if self.total <= 0:
            raise ValueError('No hand in one range can ever meet a hand in the other (card removal leaves no deals)')
        self.zero = [[0.0] * self.n[p] for p in (0, 1)]
        self.pool, self.workers, self.pool_error = None, 1, None
        self.bank = FlopBank(game, iso, compact)
        self.turn_records = self.reach = self.snap = None

    def _river(self, p, jobs, kind, weight):
        """For each flop terminal: the value vector summed over turn cards (a fixed order) and scaled by 1/45."""
        if not jobs:
            return {}
        per_rep = self.bank.run(p, jobs, kind, weight)
        out, scale = {}, 1.0 / UNSEEN
        for ji, (t, opp, _) in enumerate(jobs):
            if opp is None:
                continue
            total = [0.0] * self.n[p]
            for vecs in per_rep:
                if vecs[ji] is not None:
                    total = list(map(add, total, vecs[ji]))
            out[t] = [x * scale for x in total]
        return out

    def finalize(self):
        self.turn_records, self.reach = {}, {}
        for p in (0, 1):
            rec = {}
            self._pass(p, 'avg', record=rec, reach_out=self.reach)
            self.turn_records[p] = rec
        self.bank.finalize(self.reach)
        self.snap = None


# --------------------------------------------------------------------------- reading a solve
def _expand(entry, idx, n):
    """Re-index a node entry's per-hand arrays from a turn game's own hand list to the flop's full list."""
    out = dict(entry)
    for key in ('strategy', 'action_ev', 'ev', 'weight'):
        if out.get(key) is None:
            continue
        full = [None] * n[entry['player']]
        zero = 0.0 if key == 'weight' else None
        for j, i in enumerate(idx[entry['player']]):
            full[i] = out[key][j]
        out[key] = full
        del zero
    return out


class FlopSolution:
    """A finished (or stopped) flop solve, read through its flop summary and, on demand, any turn card's game."""

    def __init__(self, game, solver, expl, values, best, gains, stopped, seconds, history):
        self.game, self.solver, self.stopped = game, solver, stopped
        self.n, self.pot = game.n, game.pot
        self.expl, self.values, self.best, self.gains = expl, values, best, gains
        self.seconds, self.history = seconds, list(history)
        self.iterations = solver.iterations
        self.plan = game.plan
        self.terms = terminals(game)
        self.avg = {nid: [list(r) for r in rows] for nid, rows in solver.state.averages().items()}
        self.records, self.reach, self.total = solver.turn_records, solver.reach, solver.total
        self._sub = OrderedDict()

    # -- flop level
    def summary(self):
        game = self.game
        idx = [list(range(self.n[0])), list(range(self.n[1]))]
        nodes = node_entries(game.turn, self.records, self.avg, self.total, idx, self.n, None)
        for node, entry in zip(game.turn.decisions, nodes):
            for a, child in enumerate(node.children):
                if child.kind == 'show':
                    entry['children'][a] = {'turn': child.tid} if self.terms[child.tid]['kind'] == 'turn' else {'end': 'allin'}
        terms = []
        for t, term in enumerate(self.terms):
            node = game.terms[t]['node']
            terms.append({'id': t, 'path': node.path, 'pot': _amount(node.pot_now), 'committed': _amount(term['c0']),
                          'kind': term['kind'], 'turn_pot': _amount(term['pot']) if term['kind'] == 'turn' else None})
        cards = []
        for rep, members in self.plan.items():
            cards += [{'card': card_name(k), 'solved_as': card_name(rep)} for k, _, _ in members]
        cards.sort(key=lambda c: card_index(c['card']))
        pot = self.pot
        return {
            'board': [card_name(c) for c in game.board], 'pot': pot, 'stack': game.stack,
            'players': ['Out of position', 'In position'],
            'hands': [[h[3] for h in hs] for hs in game.hands],
            'classes': [[class_name(h[0], h[1]) for h in hs] for hs in game.hands],
            'input_weights': game.w, 'nodes': nodes, 'terminals': terms, 'turns': cards,
            'values': {'oop': round(self.values[0], 4), 'ip': round(self.values[1], 4)},
            'best_response': {'oop': round(self.best[0], 4), 'ip': round(self.best[1], 4)},
            'gains': {'oop': round(self.gains[0], 4), 'ip': round(self.gains[1], 4)},
            'exploitability': {'chips': round(self.expl, 5), 'pct_pot': round(self.expl / pot * 100, 4)},
            'iterations': self.iterations, 'seconds': round(self.seconds, 3), 'stopped': self.stopped,
            'combos': {'oop': self.n[0], 'ip': self.n[1]},
            'tree': {'flop_decision_nodes': len(game.turn.decisions), 'turn_cards_solved': len(self.plan),
                     'turn_cards_total': len(game.cards), 'isomorphism': self.solver.iso},
            'note': "Solved for these two ranges and these bet sizes on this flop, turn and river included. It is not a solution of Hold'em.",
        }

    # -- one turn card under one flop terminal
    def _ctx(self, rep):
        return self.solver.bank.ctx[rep]

    def _sub_solver(self, t, card):
        """A `TurnSolver` holding the strategies of the turn game under terminal t when `card` comes, with its records
        for this reach. A card that is not its orbit's representative gets the representative's strategies read through
        the suit swap (nothing is solved again)."""
        key = (t, card)
        if key in self._sub:
            self._sub.move_to_end(key)
            return self._sub[key]
        game, bank = self.game, self.solver.bank
        rep, (s0, s1) = game.orbit_of(card)
        sigma = (s0, s1)
        sub_rep = bank.subs[(t, rep)]
        if not isinstance(sub_rep, TurnSolver):
            self._sub[key] = None
            return None
        if card == rep:
            solver = sub_rep
        else:
            solver = self._twin(t, card, rep, sigma, sub_rep)
        sol = Solution(solver.game, solver, 0.0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0], self.stopped, 0.0, 0.0, [])
        self._sub[key] = (solver, sol)
        while len(self._sub) > 3:
            self._sub.popitem(last=False)
        return self._sub[key]

    def _twin(self, t, card, rep, sigma, sub_rep):
        game, term = self.game, self.terms[t]
        ctx_k, ctx_r = Ctx(game, card, with_ranks=False), self._ctx(rep)
        g = sub_game(game, card, ctx_k, t, term)
        g.inverse = {}
        solver = TurnSolver(g, 1, self.solver.iso, True, False, False, {})
        # turn level: the representative's average strategy, combo by combo through the suit swap
        avg = sub_rep.state.averages()
        pos = [[ctx_r.pos[p][sigma[p][i]] for i in ctx_k.idx[p]] for p in (0, 1)]
        for nid, rows in avg.items():
            p = g.turn.decisions[nid].player
            solver.state.ssum[nid] = [[row[j] for j in pos[p]] for row in rows]
        solver.state.avg = None
        # river level: the representative's game under the river card that is this card's image
        rep_sol = Solution(sub_rep.game, sub_rep, 0.0, [0.0, 0.0], [0.0, 0.0], [0.0, 0.0], self.stopped, 0.0, 0.0, [])
        sub_game_k = solver.game
        for (u, rr), st in solver.bank.states.items():
            tree = sub_game_k.terms[u]['tree']
            image = game.to_rep(card, rr)
            if image not in rep_sol.game.cards:
                continue
            rav = rep_sol.river_average(u, image)
            rctx = rep_sol._ctx_for(image)
            kctx = solver.bank.ctx[rr]
            for nid, rows in rav.items():
                p = tree.decisions[nid].player
                back = [rctx.pos[p][pos[p][j]] for j in kctx.idx[p]]
                st.ssum[nid] = [[row[b] for b in back] for row in rows]
            st.avg = None
        # records for this reach, as the representative's would have been
        ctxk_sub = solver.turn_ctx
        reach = self.reach
        solver.turn_records, solver.reach = {0: {}, 1: {}}, {}
        for p in (0, 1):
            if t not in reach[p]:
                continue
            opp_full, own_full = reach[p][t]
            rec = {}
            solver._pass(p, 'avg', record=rec, reach_out=solver.reach,
                         opp0=[opp_full[i] for i in ctx_k.idx[1 - p]], own0=[own_full[i] for i in ctx_k.idx[p]])
            solver.turn_records[p] = rec
        solver.snap = solver.bank.snapshot()
        del ctxk_sub
        return solver

    def turn_nodes(self, t, card):
        """(summary of the turn game, the Solution that serves its rivers, hand-index lists) or None when it is not reached."""
        got = self._sub_solver(t, card if type(card) is int else card_index(card))
        if got is None:
            return None
        solver, sol = got
        return solver, sol, sol.summary()

    def expand(self, entry, card, t):
        """An entry of a turn or river node with its arrays on the flop's full hand lists."""
        ctx = Ctx(self.game, card if type(card) is int else card_index(card), with_ranks=False)
        return _expand(entry, ctx.idx, self.n)
