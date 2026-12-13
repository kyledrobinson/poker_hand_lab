"""A slow pure-Python reference solver for the reduced PLO game of `omahasolve.py`: the definition, written out with explicit loops.

It plays the same game as `omahasolve.OmahaSolve` (the same trees, node ids, chance weights and CFR+ update order) but nothing
here is vectorised and nothing is shared with the array engine except the betting trees and the Omaha rank rule
(`omahaeval.high_rank`, exactly two hole cards and exactly three board cards):

* a showdown value is a double loop over (own hand i, opponent hand j): hands that share a card contribute nothing; for the rest
  the two ranks on the complete board give player 0's share of the pot (1, 1/2 or 0) and player 1 takes the remainder; the
  value is  share * (pot + 2c) - c * (reach of the hands that meet hand i), the sums taken one hand after the other in index
  order (the array engine's exact-sums mode adds in the same order, so the two agree bit for bit and ties between actions
  are broken the same way);
* a chance node loops over every unseen card; a hand holding the card has no value there and the opponent hands holding it have
  no reach; every (hand, hand, runout) with no shared card has the same probability (1/41 then 1/40 on the flop, 1/40 on the turn);
* CFR+ is the same as `river.RiverSolver`: alternating updates, regrets floored at zero, strategy sums weighted by the iteration
  number, exact best response for the exploitability.

Tests compare it with the array engine to 1e-9 on tiny spots. It is far too slow for anything bigger. It does not call the array
backend and needs no NumPy. This is a solve of a reduced game, not a solution of Omaha.
"""
from . import omahaeval
from .omahasolve import CAVEAT, Level, UNSEEN_AFTER, check_pot_limit, hands_of, normalize


def regret_match(rows):
    k = len(rows)
    tot = list(map(sum, zip(*rows)))
    return [[x / t if t > 0.0 else 1.0 / k for x, t in zip(row, tot)] for row in rows]


class Stage:
    """One betting tree at one place in the game: the board so far, the cards dealt since the spot began, and which tree."""
    __slots__ = ('level', 'board', 'dealt', 'name', 'ids', 'element')

    def __init__(self, level, board, dealt, name, ids, element):
        self.level, self.board, self.dealt, self.name, self.ids, self.element = level, board, dealt, name, ids, element


class ReferenceSolver:
    def __init__(self, spec):
        self.spec = normalize(spec, 'numpy')
        self.board0, self.hands = hands_of(self.spec)
        self.n = [len(h) for h in self.hands]
        self.w = [[h[4] for h in hs] for hs in self.hands]
        self.level = Level(self.spec['street'], self.spec['pot'], self.spec['stack'], self.spec['streets'])
        check_pot_limit(self.level)
        self.cards = [c for c in range(52) if c not in self.board0]
        # ok[i][j]: hand i of player 0 and hand j of player 1 share no card
        self.ok = [[not (set(a[:4]) & set(b[:4])) for b in self.hands[1]] for a in self.hands[0]]
        self.total = sum(self.w[0][i] * self.w[1][j] for i in range(self.n[0]) for j in range(self.n[1]) if self.ok[i][j])
        if self.total <= 0:
            raise ValueError('No hand in one list can ever meet a hand in the other (they all share cards)')
        self.state = {}
        self.iterations = 0
        self.rank_cache = {}
        street = self.spec['street']
        self.root = Stage(self.level, list(self.board0), [], street, (), 0)

    # ------------------------------------------------------------------ the game
    def meets(self, p, i, j):
        """Hand i of player p and hand j of the other player share no card."""
        return self.ok[i][j] if p == 0 else self.ok[j][i]

    def holds(self, p, i, card):
        return card in self.hands[p][i][:4]

    def rank(self, board, p, i):
        key = (frozenset(board), p, i)
        r = self.rank_cache.get(key)
        if r is None:
            r = self.rank_cache[key] = omahaeval.high_rank(list(self.hands[p][i][:4]), list(board))
        return r

    def compat(self, p, opp):
        q = 1 - p
        out = []
        for i in range(self.n[p]):
            total = 0.0
            for j in range(self.n[q]):                    # one by one, in index order
                if self.meets(p, i, j):
                    total += opp[j]
            out.append(total)
        return out

    def showdown(self, st_board, dealt, p, opp, c, pot):
        """Values of a showdown on a complete board for every hand of p (0 for a hand holding a dealt card)."""
        q = 1 - p
        scale = pot + 2 * c
        out = []
        for i in range(self.n[p]):
            if any(self.holds(p, i, d) for d in dealt):
                out.append(0.0)
                continue
            ri = self.rank(st_board, p, i)
            met = 0.0                                      # reach of the opponent hands that meet hand i
            signed = 0.0                                   # the same weighted by twice player 0's share of the pot
            for j in range(self.n[q]):
                if not self.meets(p, i, j):
                    continue
                rj = self.rank(st_board, q, j)
                r0, r1 = (ri, rj) if p == 0 else (rj, ri)          # player 0's hand against player 1's
                met += opp[j]
                signed += (2.0 if r0 > r1 else 1.0 if r0 == r1 else 0.0) * opp[j]
            half = signed * 0.5                                    # player 0's share of the pot, weighted by reach
            share = half if p == 0 else met - half                 # player 1 takes what player 0 leaves, on pairs that meet
            out.append(share * scale - c * met)
        return out

    def mask(self, p, vec, card):
        return [0.0 if self.holds(p, i, card) else x for i, x in enumerate(vec)]

    def runout(self, board, dealt, p, opp, c, pot):
        """All-in: the showdown averaged over every turn and river card still to come."""
        if len(board) == 5:
            return self.showdown(board, dealt, p, opp, c, pot)
        q = 1 - p
        total = [0.0] * self.n[p]
        for card in self.cards:
            if card in board:
                continue
            opp_k = self.mask(q, opp, card)
            v = self.runout(board + [card], dealt + [card], p, opp_k, c, pot)
            total = [t + (0.0 if self.holds(p, i, card) else x) for i, (t, x) in enumerate(zip(total, v))]
        scale = 1.0 / UNSEEN_AFTER[len(board)]
        return [t * scale for t in total]

    def child(self, st, entry, tid, card):
        lv = entry['level']
        ids = st.ids + (tid,)
        if lv.street == 'turn':
            name = f'turn {tid}'
        else:
            name = f'river {".".join(str(x) for x in ids)}'
        if st.level.street == 'flop':
            element = self.cards.index(card)
        elif st.level.street == 'turn' and self.root.level.street == 'flop':
            turn_card = st.board[-1]
            rivers = [c for c in self.cards if c != turn_card]
            element = st.element * len(rivers) + rivers.index(card)
        else:
            element = self.cards.index(card)
        return Stage(lv, st.board + [card], st.dealt + [card], name, ids, element)

    def alive(self, st, p):
        return [i for i in range(self.n[p]) if not any(self.holds(p, i, d) for d in st.dealt)]

    def rows(self, st, node):
        key = (st.name, node.id, st.element)
        entry = self.state.get(key)
        if entry is None:
            k, n = len(node.actions), self.n[node.player]
            entry = self.state[key] = ([[0.0] * n for _ in range(k)], [[0.0] * n for _ in range(k)], self.alive(st, node.player))
        return entry

    def terminal(self, st, node, p, opp, own, mode, weight):
        q = 1 - p
        lv = st.level
        if node.kind == 'show':
            c0 = node.c[0]
            if lv.street == 'river':
                v = self.showdown(st.board, st.dealt, p, opp, c0, lv.pot)
            else:
                entry = lv.below[node.tid]
                if entry['level'] is None:
                    v = self.runout(st.board, st.dealt, p, opp, c0, lv.pot)
                else:
                    total = [0.0] * self.n[p]
                    for card in self.cards:
                        if card in st.board:
                            continue
                        opp_k = self.mask(q, opp, card)
                        own_k = self.mask(p, own, card) if own is not None else None
                        nxt = self.child(st, entry, node.tid, card)
                        sub = self.walk(nxt, nxt.level.tree.root, p, opp_k, own_k, mode, weight)
                        comp = self.compat(p, opp_k)
                        total = [t + (0.0 if self.holds(p, i, card) else s - c0 * comp[i]) for i, (t, s) in enumerate(zip(total, sub))]
                    scale = 1.0 / UNSEEN_AFTER[len(st.board)]
                    v = [t * scale for t in total]
        else:
            compat = self.compat(p, opp)
            paid = node.c[node.player]
            if node.player == p:
                v = [-paid * k for k in compat]
            else:
                v = [(lv.pot + paid) * k for k in compat]
        dead = [any(self.holds(p, i, d) for d in st.dealt) for i in range(self.n[p])]
        return [0.0 if d else x for d, x in zip(dead, v)]

    def walk(self, st, node, p, opp, own, mode, weight):
        """One pass for traverser p. mode: 'cfr' (update), 'avg' (everyone follows the average strategy), 'br' (p best-responds)."""
        if node.kind != 'd':
            return self.terminal(st, node, p, opp, own, mode, weight)
        regret, ssum, _ = self.rows(st, node)
        sigma = regret_match(regret if mode == 'cfr' else ssum)
        if node.player == p:
            vals = []
            for a, child in enumerate(node.children):
                nxt = [x * s for x, s in zip(own, sigma[a])] if own is not None else None
                if mode == 'cfr':
                    ssum[a] = [t + weight * x for t, x in zip(ssum[a], nxt)]
                vals.append(self.walk(st, child, p, opp, nxt if mode == 'cfr' else own, mode, weight))
            if mode == 'br':
                return [max(col) for col in zip(*vals)]
            value = list(map(sum, zip(*[[s * v for s, v in zip(sg, va)] for sg, va in zip(sigma, vals)])))
            if mode == 'cfr':
                for a in range(len(vals)):
                    regret[a] = [max(0.0, g + v - m) for g, v, m in zip(regret[a], vals[a], value)]
            return value
        total = None
        for a, child in enumerate(node.children):
            v = self.walk(st, child, p, [x * s for x, s in zip(opp, sigma[a])], own, mode, weight)
            total = v if total is None else [x + y for x, y in zip(total, v)]
        return total

    # ------------------------------------------------------------------ iterations and exploitability
    def iterate(self, count=1):
        for _ in range(count):
            self.iterations += 1
            for p in (0, 1):
                self.walk(self.root, self.root.level.tree.root, p, list(self.w[1 - p]), [1.0] * self.n[p], 'cfr', float(self.iterations))

    def _scalar(self, p, vec):
        return sum(w * v for w, v in zip(self.w[p], vec)) / self.total

    def _top(self, p, mode):
        return self.walk(self.root, self.root.level.tree.root, p, list(self.w[1 - p]), list(self.w[p]), mode, 0.0)

    def exploitability(self):
        pot = self.spec['pot']
        values = [self._scalar(p, self._top(p, 'avg')) for p in (0, 1)]
        best = [self._scalar(p, self._top(p, 'br')) for p in (0, 1)]
        gains = [max(0.0, best[p] - values[p]) for p in (0, 1)]
        expl = (gains[0] + gains[1]) / 2
        return {'chips': expl, 'pct_pot': expl / pot * 100, 'values': values, 'value_share': [v / pot for v in values],
                'best': best, 'gains': gains}

    def state_dict(self):
        """{(run name, node id, element, 'regret'|'ssum'): [action][alive hands]}, the layout of `OmahaCore.state_dict`."""
        out = {}
        for (name, nid, e), (regret, ssum, alive) in self.state.items():
            out[(name, nid, e, 'regret')] = [[row[i] for i in alive] for row in regret]
            out[(name, nid, e, 'ssum')] = [[row[i] for i in alive] for row in ssum]
        return out

    def average_strategy(self, steps=()):
        """Same line language and result layout as `OmahaCore.average_strategy`."""
        from . import river
        st, node, pending = self.root, self.root.level.tree.root, None
        for step in steps:
            if 'a' in step:
                child = node.children[step['a']]
                if child.kind == 'd':
                    node = child
                else:
                    pending, node = child, None
            else:
                entry = st.level.below[pending.tid]
                st = self.child(st, entry, pending.tid, river.card_index(step['card']))
                node, pending = st.level.tree.root, None
        regret, ssum, alive = self.rows(st, node)
        k = len(ssum)
        sigma = regret_match(ssum)
        return {'node': node.id, 'player': node.player, 'path': node.path, 'actions': [a['label'] for a in node.actions],
                'cards': [river.card_name(c) for c in st.dealt], 'alive': alive,
                'strategy': [[sigma[a][i] for a in range(k)] for i in alive], 'caveat': CAVEAT}
