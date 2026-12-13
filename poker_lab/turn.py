"""Heads-up Hold'em turn-and-river solver: vector-form CFR+ on one turn spot, rivers included.

What this solves: one turn board of four cards, for the two ranges given, with the turn and river bet sizes
given. It is not a solution of Hold'em; the ranges are assumptions the caller supplies, and every result carries
the exploitability it reached (what a perfect opponent could win from the reported strategy, over the whole
two-street game, in chips and as a share of the pot).

Game: the turn betting round, then (after a call or check-check, unless a player is all-in) a chance node over
the 48 cards not on the board, then the river betting round. A combo holding the river card has zero reach on
that branch. Chance is handled the vector way: every (hand, hand, river card) triple with no shared card has
probability 1/44, so all possible deals weigh the same and fold, turn-showdown and river values are on one
scale. Utilities are chips collected from the final pot minus chips put in on both streets, so the two
players' values add up to the pot at the start of the turn.

Layout: the turn betting tree is walked in this process. Each river card has its own copy of the river betting
tree below every turn call (a "terminal" here). Those river subgames are independent given the turn reach
vectors, so they live in `Bank` objects, either in this process or one per helper process, and each pass sends
them reach vectors and gets value vectors back. River cards that are the same up to a relabelling of suits (the
board and both ranges look identical after the swap) are solved once and counted for each of their twins.

Players: 0 is out of position (acts first), 1 is in position. Everything is the standard library.
"""
from array import array
from collections import OrderedDict
from itertools import permutations
from math import isfinite
from operator import add, mul
import multiprocessing
import os
from time import perf_counter

from . import fasteval, river
from .river import card_index, card_name, class_name, expand_range, _amount

MAX_COMBOS = 150                       # per player, after removing the board (set from measurements, see docs)
MAX_TURN_NODES = 40                    # decision points in the turn betting tree
MAX_RIVER_NODES = 60                   # decision points in each river betting tree (same as river.py)
MAX_STATES = 1500                      # river subgames at once: turn calls x river cards solved (after merging twins)
TIME_LIMITS = (60, 300, 900)           # seconds the user can pick
DEFAULT_TIME = 300
TARGET = 0.005                         # exploitability as a fraction of the pot
SIZE_RANGE = river.SIZE_RANGE
POT_LIMIT = river.POT_LIMIT
STRATEGY_DIGITS = 3                    # decimals kept for each hand's strategy in node views (tests read more)
UNSEEN = 44                            # cards that can still come once both hands and the turn board are known


# --------------------------------------------------------------------------- validation helpers
def parse_turn_board(board):
    """Four distinct cards from a list or from text like 'Kh 8h 2c 5d' (spaces, commas or run together)."""
    if type(board) is str:
        text = board.replace(',', ' ').split()
        if len(text) == 1 and len(text[0]) == 8:
            text = [text[0][i:i + 2] for i in range(0, 8, 2)]
    elif type(board) is list:
        text = board
    else:
        raise ValueError('The board must be four cards')
    if len(text) != 4:
        raise ValueError(f'The turn board needs exactly 4 cards (got {len(text)})')
    cards = [card_index(t) for t in text]
    if len(set(cards)) != 4:
        seen, dup = set(), None
        for c in cards:
            if c in seen:
                dup = card_name(c)
            seen.add(c)
        raise ValueError(f'The card {dup} appears twice on the board')
    return cards


def _sizes(name, sizes, limit):
    if not isinstance(sizes, (list, tuple)) or len(sizes) > limit:
        raise ValueError(f'{name} must be a list of at most {limit} sizes')
    out = []
    for s in sizes:
        if type(s) is bool or not isinstance(s, (int, float)) or not isfinite(s) or not SIZE_RANGE[0] <= s <= SIZE_RANGE[1]:
            raise ValueError(f'{name} must be fractions of the pot between {SIZE_RANGE[0]} and {SIZE_RANGE[1]}')
        out.append(float(s))
    return sorted(set(out))


def _number(value, name, low, high):
    if type(value) is bool or not isinstance(value, (int, float)) or not isfinite(value) or not low <= value <= high:
        raise ValueError(f'{name} must be a number from {low} to {high}')
    return float(value) if value != int(value) else int(value)


# --------------------------------------------------------------------------- trees
class TNode(river.Node):
    """A terminal of the turn tree; showdown terminals carry their index `tid` (-1 elsewhere)."""
    tid = -1


class TurnTree(river.Tree):
    max_nodes = MAX_TURN_NODES

    def __init__(self, *args, start=None):
        self.shows = []
        super().__init__(*args, start=start)

    def terminal(self, kind, c, path, folder=None):
        node = TNode(kind, folder, c)
        node.path = path
        node.pot_now = self.pot + c[0] + c[1]
        self.terminals += 1
        if kind == 'show':
            node.tid = len(self.shows)
            self.shows.append(node)
        return node


class RiverTree(river.Tree):
    max_nodes = MAX_RIVER_NODES


def regret_match(rows):
    """Strategy proportional to the (positive) rows; uniform where a column sums to zero."""
    uniform = 1.0 / len(rows)
    tot = list(map(sum, zip(*rows)))
    return [[x / t if t > 0.0 else uniform for x, t in zip(row, tot)] for row in rows]


class State:
    """Regrets, strategy sums and the cached current strategy for every decision node of one tree."""
    __slots__ = ('regret', 'ssum', 'sigma', 'avg', 'mk', 'locks')

    def __init__(self, tree, sizes, compact=False):
        """compact=True keeps regrets and strategy sums as array('d') (8 bytes a value instead of about 32) and
        keeps no cached strategy; the numbers are the same, only the container differs."""
        self.regret, self.ssum, self.sigma = {}, {}, {}
        self.avg = None
        self.locks = None                  # node id -> (hand indices, probabilities[action][position]); see locks.py
        self.mk = (lambda row: array('d', row)) if compact else None
        for node in tree.decisions:
            k, n = len(node.actions), sizes[node.player]
            if compact:
                zero = array('d', bytes(8 * n))
                self.regret[node.id] = [array('d', zero) for _ in range(k)]
                self.ssum[node.id] = [array('d', zero) for _ in range(k)]
            else:
                self.regret[node.id] = [[0.0] * n for _ in range(k)]
                self.ssum[node.id] = [[0.0] * n for _ in range(k)]
                self.sigma[node.id] = [[1.0 / k] * n for _ in range(k)]

    def averages(self):
        if self.avg is None:
            self.avg = {nid: regret_match(rows) for nid, rows in self.ssum.items()}
            if self.locks:
                for nid, lock in self.locks.items():
                    fix_sigma(self.avg[nid], lock)
        return self.avg

    def set_locks(self, compiled):
        """Fix some (node, hand) strategies (locks.py): never updated, current and average strategy alike."""
        self.locks = dict(compiled) if compiled else None
        for nid, lock in (self.locks or {}).items():
            if nid in self.sigma:
                fix_sigma(self.sigma[nid], lock)
        self.avg = None


def fix_sigma(sigma, lock):
    """`sigma` (a list of rows per action) with the locked hands' probabilities written in, in place."""
    idx, probs = lock
    for row, pr in zip(sigma, probs):
        for i, x in zip(idx, pr):
            row[i] = x
    return sigma


# --------------------------------------------------------------------------- the game
class Game:
    """Everything fixed about one spot: combos, trees and the river-card symmetry. Cheap to rebuild in a helper."""

    def __init__(self, board, pot, stack, hands, opts):
        self.board, self.pot, self.stack, self.opts = list(board), pot, stack, dict(opts)
        self.hands = [list(h) for h in hands]                # per player: (a, b, weight, label)
        self.n = [len(h) for h in self.hands]
        self.ca = [[h[0] for h in hs] for hs in self.hands]
        self.cb = [[h[1] for h in hs] for hs in self.hands]
        self.w = [[float(h[2]) for h in hs] for hs in self.hands]
        self.position = [{(h[0], h[1]): i for i, h in enumerate(hs)} for hs in self.hands]
        self.same = [[self.position[1 - p].get((h[0], h[1]), self.n[1 - p]) for h in self.hands[p]] for p in (0, 1)]
        o = self.opts
        # raise options are shared by both streets unless the caller gives a street its own (hand solves do)
        self.raise_opts = {s: (o.get(s + '_raise_sizes', o['raise_sizes']),
                               o.get(s + '_raise_allin', o['raise_allin']) and o.get(s + '_max_raises', o['max_raises']) > 0,
                               o.get(s + '_max_raises', o['max_raises'])) for s in ('turn', 'river')}
        rs, ra, mr = self.raise_opts['turn']
        self.turn = TurnTree(pot, stack, o['turn_bets'], o['turn_allin'], rs, ra, mr, start=o.get('turn_start'))
        self.terms = []                                        # per showdown terminal: tree (None: all-in), c0, node
        if self.turn.root is not None:
            for node in self.turn.shows:
                c0 = node.c[0]
                tree = None
                if c0 < stack:
                    rs, ra, mr = self.raise_opts['river']
                    tree = RiverTree(pot + 2 * c0, stack - c0, o['river_bets'], o['river_allin'], rs, ra, mr)
                self.terms.append({'tree': tree, 'c0': c0, 'node': node})
        self.cards = [c for c in range(52) if c not in self.board]
        self.plan = None

    def symmetries(self):
        """Suit permutations that map the board to itself and both weighted ranges to themselves (identity first)."""
        out = [(0, 1, 2, 3)]
        for perm in permutations(range(4)):
            if perm == (0, 1, 2, 3):
                continue
            board = set(self.board)
            if {(c >> 2) * 4 + perm[c & 3] for c in board} != board:
                continue
            ok = True
            for p in (0, 1):
                wmap = {(h[0], h[1]): h[2] for h in self.hands[p]}
                for (a, b), wt in wmap.items():
                    x, y = (a >> 2) * 4 + perm[a & 3], (b >> 2) * 4 + perm[b & 3]
                    if wmap.get((x, y) if x > y else (y, x)) != wt:
                        ok = False
                        break
                if not ok:
                    break
            if ok:
                out.append(perm)
        return out

    def make_plan(self, iso=True):
        """Orbits of river cards: {rep: [(card, sigma0, sigma1), ...]}. sigma_p[i] is the index, in player p's list,
        of the combo that combo i of the card's deal corresponds to in the representative's deal."""
        group = self.symmetries() if iso else [(0, 1, 2, 3)]
        seen, orbits = set(), OrderedDict()
        self.inverse = {}                                    # card -> suit map taking it back to its representative's world
        for rep in self.cards:
            if rep in seen:
                continue
            members = []
            for perm in group:
                k = (rep >> 2) * 4 + perm[rep & 3]
                if k in seen:
                    continue
                inverse = [perm.index(s) for s in range(4)]
                self.inverse[k] = inverse
                sig = []
                for p in (0, 1):
                    pos = self.position[p]
                    lst = []
                    for a, b in zip(self.ca[p], self.cb[p]):
                        x, y = (a >> 2) * 4 + inverse[a & 3], (b >> 2) * 4 + inverse[b & 3]
                        lst.append(pos[(x, y) if x > y else (y, x)])
                    sig.append(lst)
                members.append((k, sig[0], sig[1]))
                seen.add(k)
            orbits[rep] = members
        self.plan = orbits
        return orbits

    def to_rep(self, card, other):
        """The card `other` (a card of the world of `card`'s deal) as it is named in the representative's world."""
        inv = self.inverse[card]
        return (other >> 2) * 4 + inv[other & 3]

    def orbit_of(self, card):
        for rep, members in self.plan.items():
            for k, s0, s1 in members:
                if k == card:
                    return rep, (s0, s1)
        raise KeyError(card)


class Ctx:
    """Combos that survive one river card (or none: the turn), with ranks, equal-rank groups and card sums."""
    __slots__ = ('card', 'idx', 'pos', 'm', 'ca', 'cb', 'same', 'ranks', 'groups')

    def __init__(self, game, card, with_ranks=True):
        self.card = card
        n = game.n
        self.idx = [[i for i in range(n[p]) if card is None or (game.ca[p][i] != card and game.cb[p][i] != card)]
                    for p in (0, 1)]
        self.m = [len(x) for x in self.idx]
        self.pos = [{i: j for j, i in enumerate(ix)} for ix in self.idx]
        self.ca = [[game.ca[p][i] for i in self.idx[p]] for p in (0, 1)]
        self.cb = [[game.cb[p][i] for i in self.idx[p]] for p in (0, 1)]
        self.same = [[self.pos[1 - p].get(game.same[p][i], self.m[1 - p]) for i in self.idx[p]] for p in (0, 1)]
        self.ranks = self.groups = None
        if card is not None and with_ranks:
            board = game.board + [card]
            self.ranks = [[fasteval.rank_hand(board + [a, b]) for a, b in zip(self.ca[p], self.cb[p])] for p in (0, 1)]
            self.groups = [self._groups(p) for p in (0, 1)]

    def _groups(self, p):
        """Equal-rank groups in ascending order: (opponent indices, own indices), strongest last."""
        q = 1 - p
        buckets = {}
        for j, r in enumerate(self.ranks[q]):
            buckets.setdefault(r, ([], []))[0].append(j)
        for i, r in enumerate(self.ranks[p]):
            buckets.setdefault(r, ([], []))[1].append(i)
        return [(tuple(v[0]), tuple(v[1])) for _, v in sorted(buckets.items())]

    def compat(self, p, r):
        """For each of p's combos, the total reach of the opponent's combos that share no card with it."""
        q = 1 - p
        rc = [0.0] * 52
        for a, b, v in zip(self.ca[q], self.cb[q], r):
            rc[a] += v
            rc[b] += v
        total = sum(r)
        rr = r + [0.0]
        return [total - rc[a] - rc[b] + rr[s] for a, b, s in zip(self.ca[p], self.cb[p], self.same[p])]

    def showdown(self, p, r, c, pot):
        """Values at a showdown with c chips each put in beyond `pot`: sorted sweep with card-removal correction."""
        q = 1 - p
        ca, cb, same, qa, qb = self.ca[p], self.cb[p], self.same[p], self.ca[q], self.cb[q]
        rr = r + [0.0]
        low, lc = 0.0, [0.0] * 52
        share = [0.0] * self.m[p]
        for qi, pi in self.groups[p]:
            if pi:
                before = [low - lc[ca[i]] - lc[cb[i]] for i in pi]
            for j in qi:
                v = r[j]
                low += v
                lc[qa[j]] += v
                lc[qb[j]] += v
            for k, i in enumerate(pi):
                share[i] = 0.5 * (before[k] + low - lc[ca[i]] - lc[cb[i]] + rr[same[i]])
        compat = [low - lc[a] - lc[b] + rr[s] for a, b, s in zip(ca, cb, same)]
        scale = pot + 2 * c
        return [s * scale - c * k for s, k in zip(share, compat)]

    def terminal(self, node, p, r, pot):
        """Value vector of traverser p at a river-tree terminal (fold or showdown) against reach vector r."""
        if node.kind == 'show':
            return self.showdown(p, r, node.c[0], pot)
        compat = self.compat(p, r)
        paid = node.c[node.player]
        if node.player == p:
            return [-paid * k for k in compat]
        mult = pot + paid
        return [mult * k for k in compat]


# --------------------------------------------------------------------------- tree walks (turn and river share them)
def accumulate(root, state, p, own, weight, dry, cache, acc_term=None):
    """Add p's own-reach-weighted strategy to the running average at every node of p below `root`, without any
    value computation. Used where the opponent has no reach: the average strategy still has to count those nodes
    (leaving them out distorts the average and the solve can stall well above the target). With dry=True nothing
    is changed; `acc_term(node, own)` is told about every terminal reached, so callers can find river work."""
    sigma_of, regret_of, ssum_of, mk, locks = state.sigma, state.regret, state.ssum, state.mk, state.locks

    def go(node, own):
        if node.kind != 'd':
            if acc_term is not None:
                acc_term(node, own)
            return
        nid = node.id
        if node.player == p:
            sigma = sigma_of[nid] if cache else regret_match(regret_of[nid])
            if locks and nid in locks and not cache:
                fix_sigma(sigma, locks[nid])
            for a, child in enumerate(node.children):
                nxt = list(map(mul, own, sigma[a]))
                if not dry:
                    new = [t + weight * x for t, x in zip(ssum_of[nid][a], nxt)]
                    ssum_of[nid][a] = new if mk is None else mk(new)
                go(child, nxt)
        else:
            for child in node.children:
                go(child, own)

    go(root, own)


def cfr_walk(tree, state, term, p, opp, own, weight, dry, zero, cache, acc_term=None):
    """One CFR+ pass for traverser p over `tree`; `term(node, opp, own)` gives terminal values. dry=True only follows
    the reach vectors (nothing is updated) so the caller can collect what the terminals will need."""
    sigma_of, regret_of, ssum_of, mk, locks = state.sigma, state.regret, state.ssum, state.mk, state.locks

    def walk(node, opp, own):
        if node.kind != 'd':
            return term(node, opp, own)
        nid = node.id
        regret = regret_of[nid]
        sigma = sigma_of[nid] if cache else regret_match(regret)
        lock = locks.get(nid) if locks else None
        if lock is not None and not cache:                  # (a cached strategy already has the lock written in)
            fix_sigma(sigma, lock)
        children = node.children
        if node.player == p:
            anyopp = any(opp)
            ssum = ssum_of[nid]
            vals = []
            for a, child in enumerate(children):
                nxt = list(map(mul, own, sigma[a]))
                if not dry:
                    new = [t + weight * x for t, x in zip(ssum[a], nxt)]
                    ssum[a] = new if mk is None else mk(new)
                if anyopp:
                    vals.append(walk(child, opp, nxt))
                else:                          # the opponent cannot get here: no values, but the average still counts
                    accumulate(child, state, p, nxt, weight, dry, cache, acc_term)
                    vals.append(zero)
            if dry or not anyopp:
                return zero
            value = list(map(sum, zip(*[list(map(mul, sg, va)) for sg, va in zip(sigma, vals)])))
            for a in range(len(vals)):
                new = [x if (x := g + v - m) > 0.0 else 0.0 for g, v, m in zip(regret[a], vals[a], value)]
                if lock is not None:                        # a locked hand never learns: its regrets stay 0
                    for i in lock[0]:
                        new[i] = 0.0
                regret[a] = new if mk is None else mk(new)
            if cache:
                sigma_of[nid] = regret_match(regret)
                if lock is not None:
                    fix_sigma(sigma_of[nid], lock)
            return value
        total = None
        for a, child in enumerate(children):
            nxt = list(map(mul, opp, sigma[a]))
            if not any(nxt):
                accumulate(child, state, p, own, weight, dry, cache, acc_term)
                continue
            v = walk(child, nxt, own)
            total = v if total is None else list(map(add, total, v))
        return total if total is not None else zero

    return walk(tree.root, opp, own)


def eval_walk(tree, avg, term, p, best, opp, own, zero, record=None, compat=None, locks=None):
    """Value vector of p against the other player's average strategy `avg`; p best-responds (best) or follows it.
    `own` (p's reach, or None) is passed on to `term`; with `record` the walk stores
    (own reach, compat, action values, node value) at p's nodes."""
    def walk(node, opp, own):
        if node.kind != 'd':
            return term(node, opp, own)
        sigma = avg[node.id]
        children = node.children
        if node.player == p:
            anyopp = any(opp)
            vals = []
            for a, child in enumerate(children):
                nxt = own if (best or own is None) else list(map(mul, own, sigma[a]))
                vals.append(walk(child, opp, nxt) if anyopp else zero)
            if best:
                value = [max(col) for col in zip(*vals)]
                lock = locks.get(node.id) if locks else None
                if lock is not None:                        # best reply that still honours the lock: locked hands follow it
                    follow = list(map(sum, zip(*[list(map(mul, sg, va)) for sg, va in zip(sigma, vals)])))
                    for i in lock[0]:
                        value[i] = follow[i]
            else:
                value = list(map(sum, zip(*[list(map(mul, sg, va)) for sg, va in zip(sigma, vals)])))
            if record is not None:
                record[node.id] = (own, compat(opp), vals, value)
            return value
        total = None
        for a, child in enumerate(children):
            nxt = list(map(mul, opp, sigma[a]))
            if not any(nxt):
                continue
            v = walk(child, nxt, own)
            total = v if total is None else list(map(add, total, v))
        return total if total is not None else zero

    return walk(tree.root, opp, own)


# --------------------------------------------------------------------------- river subgames
class Bank:
    """The river subgames of some river cards (the representatives given), under every turn showdown terminal."""

    def __init__(self, game, reps, precompute=True, cache=True, iso=True, compact=False, share=None):
        """`share` (a dict) lets several banks over the same board and combos (they differ only in their betting
        trees) keep one copy of the hand ranks and the symmetry maps."""
        self.game = game
        self.reps = list(reps)
        self.precompute = precompute
        self.cache = cache
        if game.plan is None:
            game.make_plan(iso)
        shared = share if share is not None else {}
        self.ctx = {}
        if precompute:
            for rep in self.reps:
                if ('ctx', rep) not in shared:
                    shared[('ctx', rep)] = Ctx(game, rep)
                self.ctx[rep] = shared[('ctx', rep)]
        self.states, self.scatter = {}, {}
        for rep in self.reps:
            ctx = self.ctx[rep] if precompute else Ctx(game, rep)
            for t, term in enumerate(game.terms):
                if term['tree'] is not None:
                    self.states[(t, rep)] = State(term['tree'], ctx.m, compact)
            if ('scatter', rep) in shared:
                self.scatter[rep] = shared[('scatter', rep)]
                continue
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
            self.scatter[rep] = shared[('scatter', rep)] = lists

    def ping(self):
        return len(self.reps)

    def _values(self, rep, p, jobs, kind, weight):
        game = self.game
        ctx = self.ctx[rep] if self.precompute else Ctx(game, rep)       # off: ranks and groups rebuilt every pass
        q = 1 - p
        zero = [0.0] * ctx.m[p]
        dest, src = self.scatter[rep][p]
        out = []
        for t, opp, own in jobs:
            term = game.terms[t]
            c0, tree = term['c0'], term['tree']
            if tree is not None and kind == 'cfr' and (opp is None or not any(opp[i] for i in ctx.idx[q])):
                st = self.states[(t, rep)]                       # nobody can reach this: only count the average
                st.avg = None
                accumulate(tree.root, st, p, [own[i] for i in ctx.idx[p]], weight, False, self.cache)
                out.append(None)
                continue
            if opp is None:
                out.append(None)
                continue
            opp_c = [opp[i] for i in ctx.idx[q]]
            if not any(opp_c):
                out.append([0.0] * game.n[p])
                continue
            if tree is None:
                v = ctx.showdown(p, opp_c, c0, game.pot)
            else:
                st = self.states[(t, rep)]
                pot = tree.pot

                def tv(node, reach, own, ctx=ctx, p=p, pot=pot):
                    return ctx.terminal(node, p, reach, pot)

                if kind == 'cfr':
                    st.avg = None
                    own_c = [own[i] for i in ctx.idx[p]]
                    v = cfr_walk(tree, st, tv, p, opp_c, own_c, weight, False, zero, self.cache)
                else:
                    v = eval_walk(tree, st.averages(), tv, p, kind == 'br', opp_c, None, zero)
                compat = ctx.compat(p, opp_c)
                v = [x - c0 * k for x, k in zip(v, compat)]
            vec = [0.0] * game.n[p]
            for d, s_ in zip(dest, src):
                vec[d] += v[s_]
            out.append(vec)
        return out

    def run(self, p, jobs, kind, weight):
        """jobs: list of (terminal, opponent reach, own reach), full-length vectors. Returns, for each rep in order,
        one full-length vector per job: the sum over the rep and its twins (not yet scaled by 1/44)."""
        return [self._values(rep, p, jobs, kind, weight) for rep in self.reps]

    def snapshot(self):
        return {key: {nid: [array('d', row) for row in rows] for nid, rows in st.averages().items()}
                for key, st in self.states.items()}


# helpers for the helper processes (top level, so they pickle under the "spawn" start method)
_BANK = None


def _bank_init(spec, reps, precompute, cache, iso):
    global _BANK
    _BANK = Bank(Game(*spec), reps, precompute, cache, iso)


def _bank_call(name, *args):
    return getattr(_BANK, name)(*args)


class Pool:
    """One helper process per bank, each holding the river subgames of its river cards."""

    def __init__(self, spec, rep_groups, precompute, cache, iso):
        from concurrent.futures import ProcessPoolExecutor
        mp = multiprocessing.get_context('spawn')
        self.executors = []
        try:
            for reps in rep_groups:
                self.executors.append(ProcessPoolExecutor(max_workers=1, mp_context=mp, initializer=_bank_init,
                                                          initargs=(spec, reps, precompute, cache, iso)))
            for ex in self.executors:
                ex.submit(_bank_call, 'ping').result(timeout=180)
        except BaseException:
            self.close()
            raise

    def call(self, name, *args):
        futures = [ex.submit(_bank_call, name, *args) for ex in self.executors]
        return [f.result() for f in futures]

    def close(self):
        for ex in self.executors:
            try:
                ex.shutdown(wait=False, cancel_futures=True)
            except Exception:
                pass
        self.executors = []


# --------------------------------------------------------------------------- the solver
class TurnSolver:
    def __init__(self, game, workers=1, iso=True, precompute=True, cache=True, compact=False, share=None):
        self.game = game
        self.pot = game.pot
        self.n = game.n
        self.w = game.w
        if share is not None and 'plan' in share:
            self.plan = game.plan = share['plan']
        else:
            self.plan = game.make_plan(iso)
            if share is not None:
                share['plan'] = self.plan
        self.reps = list(self.plan)
        cache = cache and not compact
        self.iso, self.precompute, self.cache, self.compact = iso, precompute, cache, compact
        self.turn_ctx = Ctx(game, None, with_ranks=False)
        self.state = State(game.turn, self.n, compact)
        self.iterations = 0
        self.total = sum(w * c for w, c in zip(self.w[0], self.turn_ctx.compat(0, self.w[1])))
        if self.total <= 0:
            raise ValueError('No hand in one range can ever meet a hand in the other (card removal leaves no deals)')
        self.zero = [[0.0] * self.n[p] for p in (0, 1)]
        self.pool, self.bank, self.workers, self.pool_error = None, None, 1, None
        workers = max(1, min(int(workers), len(self.reps)))
        if workers > 1:
            spec = (game.board, game.pot, game.stack, game.hands, game.opts)
            try:
                self.pool = Pool(spec, [self.reps[i::workers] for i in range(workers)], precompute, cache, iso)
                self.workers = workers
            except Exception as exc:                                 # no helper processes here: carry on alone
                self.pool, self.pool_error = None, (str(exc) or exc.__class__.__name__)
        if self.pool is None:
            self.bank = Bank(game, self.reps, precompute, cache, iso, compact, share)
        self.turn_records, self.reach, self.snap = None, None, None

    def close(self):
        if self.pool is not None:
            self.pool.close()
            self.pool = None

    def _river(self, p, jobs, kind, weight):
        """For each job's terminal: the value vector summed over river cards (in a fixed order) and scaled by 1/44."""
        if not jobs:
            return {}
        if self.pool is None:
            per_rep = self.bank.run(p, jobs, kind, weight)
        else:
            per_rep = [None] * len(self.reps)
            for wi, results in enumerate(self.pool.call('run', p, jobs, kind, weight)):
                for ri, vecs in enumerate(results):
                    per_rep[wi + ri * self.workers] = vecs
        out, scale = {}, 1.0 / UNSEEN
        for ji, (t, opp, _) in enumerate(jobs):
            if opp is None:                                  # average-only work, no values
                continue
            total = [0.0] * self.n[p]
            for vecs in per_rep:
                if vecs[ji] is not None:                     # None: no value here, only the average was updated
                    total = list(map(add, total, vecs[ji]))
            out[t] = [x * scale for x in total]
        return out

    def _term(self, p, collect, values, acc=None):
        """Terminal function for the turn tree: folds directly; showdowns are collected (dry) or read from values.
        Also returns the function that notes showdowns reached only to count the average strategy."""
        ctx, pot, zero = self.turn_ctx, self.pot, self.zero[p]

        def acc_term(node, own):
            if node.kind == 'show' and acc is not None:
                acc[node.tid] = own

        def term(node, opp, own):
            if node.kind == 'show':
                if collect is not None:
                    collect[node.tid] = (opp, own)
                    return zero
                return values.get(node.tid, zero)
            compat = ctx.compat(p, opp)
            paid = node.c[node.player]
            if node.player == p:
                return [-paid * k for k in compat]
            mult = pot + paid
            return [mult * k for k in compat]

        return term, acc_term

    def _walk(self, kind, term, p, opp, own, weight, dry, record=None, acc_term=None):
        zero = self.zero[p]
        if kind == 'cfr':
            return cfr_walk(self.game.turn, self.state, term, p, opp, own, weight, dry, zero, self.cache, acc_term)
        compat = (lambda reach, p=p: self.turn_ctx.compat(p, reach)) if record is not None else None
        return eval_walk(self.game.turn, self.state.averages(), term, p, kind == 'br', opp, own, zero, record, compat,
                         self.state.locks)

    def _pass(self, p, kind, weight=0.0, record=None, reach_out=None, opp0=None, own0=None):
        """One walk of the whole game for traverser p. kind: 'cfr', 'avg' (follow the average) or 'br'.
        opp0 and own0 are the reach vectors at the root; they default to the range weights (a solve of this
        board alone). The flop solver passes the reach it carried into this turn."""
        if opp0 is None:
            opp0 = list(self.w[1 - p])
        if own0 is None:
            own0 = [1.0] * self.n[p] if kind == 'cfr' else list(self.w[p])
        collect, acc = {}, {}
        term, acc_term = self._term(p, collect, None, acc)
        self._walk(kind, term, p, opp0, own0, weight, True, None, acc_term)
        if reach_out is not None:
            reach_out[p] = dict(collect)
        jobs = [(t, opp, own) for t, (opp, own) in sorted(collect.items())]
        if kind == 'cfr':
            jobs += [(t, None, own) for t, own in sorted(acc.items()) if t not in collect]
        values = self._river(p, jobs, kind, weight)
        term, _ = self._term(p, None, values)
        return self._walk(kind, term, p, opp0, own0, weight, False, record)

    def iterate(self, count=1):
        for _ in range(count):
            self.iterations += 1
            self.state.avg = None
            for p in (0, 1):
                self._pass(p, 'cfr', float(self.iterations))

    def _scalar(self, p, vec):
        return sum(w * v for w, v in zip(self.w[p], vec)) / self.total

    def quick_exploitability(self):
        """Used to decide when to stop: values add up to the pot, so two best responses are enough."""
        self.state.avg = None
        best = [self._scalar(p, self._pass(p, 'br')) for p in (0, 1)]
        return max(0.0, (best[0] + best[1] - self.pot) / 2)

    def exploitability(self):
        self.state.avg = None
        values = [self._scalar(p, self._pass(p, 'avg')) for p in (0, 1)]
        best = [self._scalar(p, self._pass(p, 'br')) for p in (0, 1)]
        gains = [max(0.0, best[p] - values[p]) for p in (0, 1)]
        return (gains[0] + gains[1]) / 2, values, best, gains

    def finalize(self):
        """Keep what the results need once the helper processes are gone."""
        self.turn_records, self.reach = {}, {}
        for p in (0, 1):
            rec = {}
            self._pass(p, 'avg', record=rec, reach_out=self.reach)
            self.turn_records[p] = rec
        if self.pool is None:
            self.snap = self.bank.snapshot()
        else:
            self.snap = {}
            for part in self.pool.call('snapshot'):
                self.snap.update(part)


def default_workers():
    return max(1, (os.cpu_count() or 2) - 1)


def prepare(board, pot, stack, oop, ip, turn_sizes=(0.5,), turn_allin=False, river_sizes=(0.5,), river_allin=False,
            raise_sizes=(), raise_allin=False, max_raises=0, combo_limit=None):
    """Validate everything and build the game. Raises ValueError with a message meant for the person."""
    board = parse_turn_board(board)
    pot = _number(pot, 'The pot', 0.01, POT_LIMIT)
    stack = _number(stack, 'The effective stack', 0.01, POT_LIMIT)
    if type(max_raises) is not int or not 0 <= max_raises <= 2:
        raise ValueError('Max raises must be a whole number from 0 to 2')
    for flag in (turn_allin, river_allin, raise_allin):
        if type(flag) is not bool:
            raise ValueError('The all-in options must be true or false')
    tbets = _sizes('Turn bet sizes', turn_sizes, 3)
    rbets = _sizes('River bet sizes', river_sizes, 3)
    raises = _sizes('Raise sizes', raise_sizes, 2) if max_raises else []
    if max_raises and not raises and not raise_allin:
        raise ValueError('Choose a raise size or all-in, or set max raises to 0')
    if not rbets and not river_allin:
        raise ValueError('Choose at least one river bet size')
    limit = combo_limit or MAX_COMBOS
    hands = []
    for name, rng in (('out-of-position range', oop), ('in-position range', ip)):
        combos = expand_range(rng, board, name)
        if not combos:
            raise ValueError(f'The {name} has no hands left once the board cards are removed')
        if len(combos) > limit:
            raise ValueError(f'The {name} has {len(combos)} hands after removing the board; the limit for a turn solve is '
                             f'{limit}. Narrow the range (for example, drop the weakest hands).')
        hands.append(combos)
    opts = {'turn_bets': tbets, 'turn_allin': turn_allin, 'river_bets': rbets, 'river_allin': river_allin,
            'raise_sizes': raises, 'raise_allin': raise_allin and bool(max_raises), 'max_raises': max_raises}
    game = Game(board, pot, stack, hands, opts)
    if game.turn.root is None:
        raise ValueError(f'The turn betting has more than {MAX_TURN_NODES} decision points. '
                         'Use fewer turn sizes, remove the raise, or turn off all-in.')
    for term in game.terms:
        if term['tree'] is not None and term['tree'].root is None:
            raise ValueError(f'A river betting tree has more than {MAX_RIVER_NODES} decision points. '
                             'Use fewer river sizes, remove the raise, or turn off all-in.')
    return game


def iso_info(game, iso=True):
    """Whether suit isomorphism was used for the chance cards of this game, and why not when it was not. A suit swap counts only if it keeps
    the board AND both weighted ranges as they are (Game.symmetries), so a range that breaks the symmetry switches it off."""
    plan = game.make_plan(iso)
    group = game.symmetries() if iso else [(0, 1, 2, 3)]
    board = set(game.board)
    board_only = sum(1 for perm in permutations(range(4)) if {(c >> 2) * 4 + perm[c & 3] for c in board} == board)
    used = len(plan) < len(game.cards)
    if not iso:
        why = 'Suit isomorphism was switched off for this solve.'
    elif used:
        why = (f'{len(game.cards)} cards that can come next were solved as {len(plan)}: {len(group)} suit swaps keep the board and both ranges as they are'
               + ('.' if len(group) == board_only else f' (the board alone allows {board_only}; the ranges rule out the rest).'))
    elif board_only == 1:
        why = 'The board has no suit symmetry (no suit swap leaves it as it is), so every card is solved separately.'
    else:
        why = (f'The board allows {board_only} suit swaps, but a range is not the same after any of them (a weight or a hand differs between the '
               'suits), so every card is solved separately.')
    return {'used': used, 'cards': len(game.cards), 'representatives': len(plan), 'swaps': len(group), 'board_swaps': board_only, 'why': why}


def state_count(game, iso=True):
    """River subgames that would be solved at once: turn calls with a river x river cards left after merging."""
    return sum(1 for t in game.terms if t['tree'] is not None) * len(game.make_plan(iso))


def node_count(game, iso=True):
    """Decision nodes held at once (turn nodes plus every river node of every solved subgame)."""
    reps = len(game.make_plan(iso))
    return len(game.turn.decisions) + reps * sum(len(t['tree'].decisions) for t in game.terms if t['tree'] is not None)


def work_units(game, iso=True):
    """A count of node-action-combo steps in one pass, used to turn a calibration run into an estimate."""
    reps = len(game.make_plan(iso))
    m = [x * 0.93 for x in game.n]
    units = 0.0
    for t in game.terms:
        tree = t['tree']
        if tree is None:
            units += (m[0] + m[1]) * 3
            continue
        for node in tree.decisions:
            units += len(node.actions) * m[node.player] * 3 + m[1 - node.player] * 1
        units += tree.terminals * (m[0] + m[1]) * 2
    return units * reps


def solve_game(game, max_iterations=None, target=TARGET, time_limit=DEFAULT_TIME, workers=1, iso=True,
               precompute=True, cache=True, stop=None, progress=None, trace=None, check_factor=8):
    """Iterate until the target, the time limit, max_iterations or `stop` (a threading.Event). Returns a Solution.
    `progress(info)` is called after every iteration; `trace` collects (iteration, seconds without the exploitability
    checks, % of pot, wall seconds). Checks are spaced so they cost about 1/check_factor of the time."""
    started = perf_counter()
    solver = TurnSolver(game, workers, iso, precompute, cache)
    try:
        info = {'iterations': 0, 'elapsed': 0.0, 'expl_pct': None, 'history': [], 'ready': perf_counter() - started}
        check_time, per_iter, check_cost = 0.0, 0.0, 0.0
        stopped, next_check = 'time', 3
        deadline = started + time_limit
        history = info['history']
        while True:
            t0 = perf_counter()
            solver.iterate(1)
            per_iter = max(per_iter * 0.9, perf_counter() - t0)
            it = solver.iterations
            if max_iterations is not None and it >= max_iterations:
                stopped = 'iterations'
                break
            hit = False
            if it >= next_check and (stop is None or not stop.is_set()):
                c0 = perf_counter()
                expl = solver.quick_exploitability()
                check_cost = perf_counter() - c0
                check_time += check_cost
                pct = expl / game.pot * 100
                info['expl_pct'] = pct
                history.append((it, perf_counter() - started - check_time, pct))
                if trace is not None:
                    trace.append((*history[-1], perf_counter() - started))
                hit = expl <= target * game.pot
                # check often enough to notice the target, rarely enough that checks cost about a tenth of the time
                next_check = it + max(1 if it < 20 else 2, int(check_cost * check_factor / max(per_iter, 1e-9)))
            info['iterations'], info['elapsed'] = it, perf_counter() - started
            if progress is not None:
                progress(info)
            if hit:
                stopped = 'target'
                break
            if stop is not None and stop.is_set():
                stopped = 'stopped'
                break
            # leave room for the last exact best-response passes and the strategy snapshot
            if perf_counter() + 4 * per_iter + check_cost > deadline:
                break
        solve_seconds = perf_counter() - started - check_time
        expl, values, best, gains = solver.exploitability()
        solver.finalize()
        return Solution(game, solver, expl, values, best, gains, stopped, perf_counter() - started, solve_seconds,
                        history)
    finally:
        solver.close()


# --------------------------------------------------------------------------- results
def _rows(vectors, ix, n, digits, shift=0.0):
    """vectors[a][j] (compressed) -> per full combo i a list over actions, None where the combo is blocked."""
    out = [None] * n
    for j, i in enumerate(ix):
        out[i] = [round(v[j] + shift, digits) for v in vectors]
    return out


def node_entries(tree, records, avg, total, idx, n, terms=None):
    """JSON for the decision nodes of `tree` from per-player records {node id: (own, compat, vals, value)}.
    idx[p] maps vector positions to positions in the player's full combo list (length n[p])."""
    out = []
    for node in tree.decisions:
        p = node.player
        children = []
        for child in node.children:
            if child.kind == 'd':
                children.append({'node': child.id})
            elif child.kind == 'fold':
                children.append({'end': 'fold'})
            elif getattr(child, 'tid', -1) >= 0 and terms is not None and terms[child.tid]['tree'] is not None:
                children.append({'river': child.tid})
            elif getattr(child, 'tid', -1) >= 0 and terms is not None:
                children.append({'end': 'allin'})
            else:
                children.append({'end': 'showdown'})
        entry = {'id': node.id, 'player': p, 'path': node.path, 'pot': _amount(node.pot_now),
                 'committed': [_amount(node.c[0]), _amount(node.c[1])], 'actions': node.actions, 'children': children}
        rec = records[p].get(node.id)
        if rec is None:
            entry.update(reach=0.0, freq=None)
            out.append(entry)
            continue
        own, compat, vals, value = rec
        weight = [o * c for o, c in zip(own, compat)]
        mass = sum(weight)
        entry['reach'] = round(mass / total, 6) if total > 0 else 0.0
        if mass > 1e-12:
            sigma = avg[node.id]
            k = len(node.actions)
            paid = node.c[p]
            comp = [c if c > 1e-12 else 1.0 for c in compat]
            ix, nn = idx[p], n[p]
            entry['freq'] = [round(sum(w * s for w, s in zip(weight, sigma[a])) / mass, 5) for a in range(k)]
            entry['strategy'] = _rows(sigma, ix, nn, STRATEGY_DIGITS)
            entry['action_ev'] = _rows([[x / c for x, c in zip(va, comp)] for va in vals], ix, nn, 2, paid)
            ev = [None] * nn
            for j, i in enumerate(ix):
                ev[i] = round(value[j] / comp[j] + paid, 2)
            entry['ev'] = ev
            wt = [0.0] * nn
            for j, i in enumerate(ix):
                wt[i] = round(weight[j] / mass, 6)
            entry['weight'] = wt
        else:
            entry['freq'] = None
        out.append(entry)
    return out


class Solution:
    """A finished (or stopped) solve: the turn summary, and any river on demand. Holds no helper processes."""

    def __init__(self, game, solver, expl, values, best, gains, stopped, seconds, solve_seconds, history):
        self.game, self.stopped = game, stopped
        self.n = game.n
        self.pot = game.pot
        self.expl, self.values, self.best, self.gains = expl, values, best, gains
        self.seconds, self.solve_seconds = seconds, solve_seconds
        self.iterations = solver.iterations
        self.history = history
        self.workers, self.iso, self.pool_error = solver.workers, solver.iso, solver.pool_error
        self.plan = game.plan
        self.total = solver.total
        self.turn_avg = {nid: [list(r) for r in rows] for nid, rows in solver.state.averages().items()}
        self.turn_records = solver.turn_records
        self.reach = solver.reach
        self.snap = solver.snap
        self._ctx = {}

    def _ctx_for(self, card):
        if card not in self._ctx:
            if len(self._ctx) > 12:
                self._ctx.pop(next(iter(self._ctx)))
            self._ctx[card] = Ctx(self.game, card)
        return self._ctx[card]

    def river_average(self, t, card):
        """Average strategy at every node of the river tree under terminal t, for this river card, indexed by the
        combos that survive the card: {node id: [one list per action]}. Twins are read through their symmetry."""
        game = self.game
        rep, sigma = game.orbit_of(card)
        ctx, rctx = self._ctx_for(card), self._ctx_for(rep)
        tree = game.terms[t]['tree']
        out = {}
        for nid, rows in self.snap[(t, rep)].items():
            p = tree.decisions[nid].player
            src = [rctx.pos[p][sigma[p][i]] for i in ctx.idx[p]]
            out[nid] = [[row[s] for s in src] for row in rows]
        return out

    def summary(self):
        game = self.game
        turn = game.turn
        idx = [list(range(self.n[0])), list(range(self.n[1]))]
        nodes = node_entries(turn, self.turn_records, self.turn_avg, self.total, idx, self.n, game.terms)
        terms = []
        for t, term in enumerate(game.terms):
            tree = term['tree']
            terms.append({'id': t, 'path': term['node'].path, 'pot': _amount(term['node'].pot_now),
                          'committed': _amount(term['c0']), 'kind': 'river' if tree is not None else 'allin',
                          'river_pot': _amount(tree.pot) if tree is not None else None,
                          'river_nodes': len(tree.decisions) if tree is not None else 0})
        cards = []
        for rep, members in self.plan.items():
            cards += [{'card': card_name(k), 'solved_as': card_name(rep)} for k, _, _ in members]
        cards.sort(key=lambda c: card_index(c['card']))
        o, pot = game.opts, self.pot
        return {
            'board': [card_name(c) for c in game.board], 'pot': pot, 'stack': game.stack,
            'sizes': {'turn_bets': o['turn_bets'], 'turn_allin': o['turn_allin'], 'river_bets': o['river_bets'],
                      'river_allin': o['river_allin'], 'raises': o['raise_sizes'], 'raise_allin': o['raise_allin'],
                      'max_raises': o['max_raises']},
            'players': ['Out of position', 'In position'],
            'hands': [[h[3] for h in hs] for hs in game.hands],
            'classes': [[class_name(h[0], h[1]) for h in hs] for hs in game.hands],
            'input_weights': game.w,
            'nodes': nodes, 'terminals': terms, 'rivers': cards,
            'values': {'oop': round(self.values[0], 4), 'ip': round(self.values[1], 4)},
            'best_response': {'oop': round(self.best[0], 4), 'ip': round(self.best[1], 4)},
            'gains': {'oop': round(self.gains[0], 4), 'ip': round(self.gains[1], 4)},
            'exploitability': {'chips': round(self.expl, 5), 'pct_pot': round(self.expl / pot * 100, 4)},
            'iterations': self.iterations, 'seconds': round(self.seconds, 3), 'stopped': self.stopped,
            'combos': {'oop': self.n[0], 'ip': self.n[1]},
            'tree': {'turn_decision_nodes': len(turn.decisions), 'river_nodes_per_call': [t['river_nodes'] for t in terms],
                     'rivers_solved': len(self.plan), 'rivers_total': len(game.cards),
                     'workers': self.workers, 'isomorphism': self.iso},
            'note': "Solved for these two ranges and these bet sizes on this turn board, rivers included. It is not a solution of Hold'em.",
        }

    def river(self, t, card):
        """The river nodes under turn terminal t when `card` (a name or index) comes. Combos holding the card are None."""
        game = self.game
        if type(card) is str:
            card = card_index(card)
        if type(t) is not int or not 0 <= t < len(game.terms) or game.terms[t]['tree'] is None:
            raise ValueError('That turn action does not lead to a river')
        if card not in game.cards:
            raise ValueError('That card is already on the board')
        tree = game.terms[t]['tree']
        ctx = self._ctx_for(card)
        avg = self.river_average(t, card)
        records = {}
        for p in (0, 1):
            opp_full, own_full = self.reach[p][t]
            opp = [opp_full[i] for i in ctx.idx[1 - p]]
            own = [own_full[i] for i in ctx.idx[p]]
            rec = {}
            pot = tree.pot

            def tv(node, reach, own_, ctx=ctx, p=p, pot=pot):
                return ctx.terminal(node, p, reach, pot)

            eval_walk(tree, avg, tv, p, False, opp, own, [0.0] * ctx.m[p], rec,
                      (lambda reach, ctx=ctx, p=p: ctx.compat(p, reach)))
            records[p] = rec
        w = [[game.w[p][i] for i in ctx.idx[p]] for p in (0, 1)]
        total = sum(a * b for a, b in zip(w[0], ctx.compat(0, w[1])))
        entries = node_entries(tree, records, avg, total, ctx.idx, self.n)
        return {'terminal': t, 'card': card_name(card), 'solved_as': card_name(game.orbit_of(card)[0]),
                'pot': _amount(tree.pot), 'stack': _amount(tree.stack), 'nodes': entries}


def solve(board, pot, stack, oop, ip, turn_sizes=(0.5,), turn_allin=False, river_sizes=(0.5,), river_allin=False,
          raise_sizes=(), raise_allin=False, max_raises=0, **run):
    """Validate and solve. `run` options: target, time_limit, max_iterations, workers, iso, precompute, cache,
    stop, progress, trace, combo_limit. Returns a Solution (see `Solution.summary()` and `Solution.river()`)."""
    limit = run.pop('combo_limit', None)
    target, tlim = run.get('target', TARGET), run.get('time_limit', DEFAULT_TIME)
    if not (isinstance(target, (int, float)) and 0 < target <= 1) or not (isinstance(tlim, (int, float)) and 0 < tlim <= 3600):
        raise ValueError('Bad stopping rule')
    mi = run.get('max_iterations')
    if mi is not None and (type(mi) is not int or not 1 <= mi <= 1000000):
        raise ValueError('max_iterations must be a whole number from 1 to 1000000')
    game = prepare(board, pot, stack, oop, ip, turn_sizes, turn_allin, river_sizes, river_allin, raise_sizes,
                   raise_allin, max_raises, combo_limit=limit)
    return solve_game(game, **run)
