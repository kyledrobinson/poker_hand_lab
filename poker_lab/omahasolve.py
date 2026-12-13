"""Batched vector CFR+ for heads-up pot-limit Omaha on explicit hand lists: flop, turn and river spots, on NumPy or CuPy.

WHAT THIS SOLVES (every output says so): a REDUCED GAME. Each player holds one of N listed four-card hands (with the
listed weights), the bet sizes are the ones listed, and the betting is pot-limit. It is NOT a solution of Omaha, not
GTO and not optimal: the lists are assumptions, and the only measure of how close the answer is to the equilibrium of
that reduced game is the exploitability it reports.

It is the algorithm of `arraysolve.py` (CFR+, alternating updates, linear averaging, exact best response; the same
betting trees and node ids as `river.py` / `turn.py` / `flop.py`) with two things changed:

* Showdown and card removal. The Hold'em engine sorts the hands by rank and corrects the running sums for the two
  cards a hand holds; that does not extend to four-card hands (two hands can share any of four cards). Here:
    - C[i, j] is 1 when hand i of player 0 and hand j of player 1 share no card (one N0 x N1 matrix per game);
    - for every complete board ("runout") W[e, i, j] is 2 x (share of the pot hand i takes against hand j: 1, 1/2 or 0)
      where C[i, j] is 1 and both hands survive the board, else 0 (int8: 0, 1 or 2);
    - the value of a showdown to player 0 is  0.5 * (W[e] @ r[e]) * (pot + 2c) - c * (C @ r[e])  and to player 1
      (C^T @ r[e] - 0.5 * (W[e]^T @ r[e])) * (pot + 2c) - c * (C^T @ r[e])  (r = the opponent's reach, c = the chips
      each has put in beyond the pot): one batched matrix product over all runouts, and the products of all showdown
      terminals of one betting tree share one pass over W (the terminals are columns of the right-hand side).
  This is exact (no approximation): the sum over opponent hands j of r_j C_ij share_ij is the definition of the
  counterfactual showdown value; a pair that shares a card never meets (C = 0); a hand that holds a card of the
  runout has zero reach there (the same masks as the Hold'em engine). The proofs are the tests: `omahareference.py` is a
  slow pure-Python solver written from the definition (explicit loops over hand pairs and runouts) and
  tests/test_omahasolve.py compares the two to 1e-9 on tiny river, turn and flop spots.
* Chance. Every turn and river card is enumerated exactly (no sampling, no suit isomorphism in this stage). With the two
  hands disjoint, the unseen cards are 41 turn cards then 40 river cards on the flop, 40 river cards on the turn, so
  every (hand, hand, runout) with no shared card has the same probability and all values sit on one scale; the two
  players' values add up to the pot at the start of the spot.

The Hold'em solvers are not touched: `Core`, `TreeRun`, `Kid`, `StateMixin` and `chance_map` machinery of
`arraysolve.py` are used as they are, with the terminal evaluation (`hands.compat`, `layer.ranks.showdown`) and the
chance step (`PlainMap`) supplied from here. Everything that touches the array library is a call on `xp` that exists in
both NumPy and CuPy (`arraybackend.SHARED_API`; tests/test_omahasolve.py fails if this file calls anything else on `xp`),
plus these ndarray operations: the `@` operator on 2-D and 3-D arrays, `.swapaxes`, `.reshape`, `.astype`, slice
assignment. Those are documented members of CuPy's ndarray too, but they are not in `arraybackend.CUPY_DOCS` and the
CuPy path has never run on a graphics card: it is UNTESTED until `Run-Omaha-Pilot.cmd --self-test` has passed on the
3090. Host-side preparation (hand ranks, sign matrices, index tables) uses NumPy as `np`.
"""
from itertools import combinations
from math import comb, isfinite
from time import perf_counter

from . import arraybackend, arraysolve as A, omahaeval, river, solvestore, turn
from .arraysolve import ArraySolveError, OutOfMemoryPlan
from .solveengine import SpecError

STREETS = ('flop', 'turn', 'river')
BOARD_CARDS = {'flop': 3, 'turn': 4, 'river': 5}
UNSEEN_AFTER = {3: 41, 4: 40}              # cards that can still come once both (disjoint) hands and the board are known
ENGINE_KIND = {'flop': 'omaha-flop', 'turn': 'omaha-turn', 'river': 'omaha-river'}
STATE_VERSION = 1
MIN_CHUNK = 4                              # runouts per chunk the memory fall-back goes down to

# Hands per side by engine and street. The graphics card numbers are the spec's STARTING VALUES, not measurements: to be set from the
# pilot on the RTX 3090. The NumPy numbers are the largest sizes measured in the sandbox (2 cores, float64, the default tree with a
# stack of 4 pots, random weighted hands): flop 200 hands a side took 10.9 s per iteration in 1.8 GB; turn 800, 0.9 s; river 1000,
# 0.02 s. Nothing larger was measured on NumPy.
HAND_LIMITS = {'cupy': {'flop': 600, 'turn': 800, 'river': 1000},          # to be set from the pilot on the 3090
               'numpy': {'flop': 200, 'turn': 800, 'river': 1000}}
SIZE_LIMITS = (0.02, 1.0)                  # pot fractions: pot-limit never allows a bet or raise above the pot
DEFAULT_STREET = {'bets': [0.66], 'allin': True, 'raises': [1.0], 'raise_allin': True, 'max_raises': 2}
CAVEAT = ('This is a solve of a reduced game: each player holds one of the listed hands, with the listed bet sizes. '
          'It is not a solution of Omaha, not GTO and not optimal.')


def default_streets(street='flop', **override):
    """The default bet sizes of every street from `street` on (one bet 0.66 pot, one raise pot-sized, at most two raises,
    all-in when the stack is within a pot-limit raise); `override` replaces keys in every street."""
    return {st: {**DEFAULT_STREET, **override} for st in STREETS[STREETS.index(street):]}


def hand_limit(engine, street):
    return HAND_LIMITS['cupy' if engine in ('cupy', 'gpu') else 'numpy'][street]


def _np():
    np = arraybackend.numpy()
    if np is None:
        raise arraybackend.BackendUnavailable('NumPy is not installed')
    return np


# --------------------------------------------------------------------------- the Omaha rank rule and fast ranking
def omaha_rank(hole, board):
    """Best five-card hand made of exactly two hole cards and exactly three board cards (`omahaeval.high_rank`): bigger is
    better, equal is a tie. `hole` and `board` are card ints (rank * 4 + suit, as `fasteval`)."""
    return omahaeval.high_rank(tuple(hole), list(board))


_TABLE = {}
TOTAL5 = comb(52, 5)


def five_card_table():
    """int32 table of `fasteval.rank_hand` over all 2,598,960 five-card hands, in lexicographic order of the sorted cards;
    built once per process (about 3 s). Index of sorted cards c0 < .. < c4:  C(52,5) - 1 - sum_i C(51 - c_i, 5 - i)."""
    if 'table' not in _TABLE:
        np = _np()
        from . import fasteval
        _TABLE['table'] = np.fromiter((fasteval.rank_hand(c) for c in combinations(range(52), 5)), dtype=np.int32, count=TOTAL5)
        bin_ = np.zeros((52, 6), dtype=np.int64)
        for n in range(52):
            for k in range(6):
                bin_[n, k] = comb(n, k)
        _TABLE['bin'] = bin_
    return _TABLE['table'], _TABLE['bin']


def five_index(np, cards, bin_):
    """Table index of the sorted five-card rows `cards` [..., 5]."""
    idx = np.full(cards.shape[:-1], TOTAL5 - 1, dtype=np.int64)
    for i in range(5):
        idx -= bin_[51 - cards[..., i], 5 - i]
    return idx


def _pair_ids(np, hands):
    """For each hand (rows of 4 cards) the six pair ids a * 52 + b (a < b)."""
    cards = np.sort(hands, axis=1)
    cols = [cards[:, i] * 52 + cards[:, j] for i, j in combinations(range(4), 2)]
    return np.stack(cols, axis=1)


def rank_boards(np, boards, hand_cards, method='auto'):
    """Omaha ranks of every hand against every board: a list (one per side) of int32 arrays [len(boards), hands], -1 where the hand
    holds a card of the board. `boards`: lists of five cards; `hand_cards`: per side an int array [hands, 4]. Boards with the same
    five cards (a turn card and a river card in either order) are ranked once.
    method 'direct': `omahaeval.high_rank` hand by hand (60 five-card evaluations each). 'table': per board, each distinct hole pair
    against the ten board triples through `five_card_table` (a hand's rank is the best of its six pairs); the same numbers, much
    faster for many hands and boards. 'auto' picks by work."""
    sides = [np.asarray(h, dtype=np.int64).reshape(-1, 4) for h in hand_cards]
    unique, where = {}, []
    for b in boards:
        key = frozenset(b)
        if key not in unique:
            unique[key] = (len(unique), sorted(b))
        where.append(unique[key][0])
    if method == 'auto':
        method = 'table' if len(unique) * sum(len(s) for s in sides) * 60 > 3_000_000 else 'direct'
    out = [np.full((len(unique), len(s)), -1, dtype=np.int32) for s in sides]
    if method == 'direct':
        for key, (u, board) in unique.items():
            triples = omahaeval.board_triples(board)
            for p, s in enumerate(sides):
                for h in range(len(s)):
                    hole = [int(x) for x in s[h]]
                    if not any(c in key for c in hole):
                        out[p][u, h] = omahaeval.high_rank(hole, board, triples)
    elif method == 'table':
        table, bin_ = five_card_table()
        every = np.concatenate([_pair_ids(np, s) for s in sides], axis=0)
        pair_list, inverse = np.unique(every, return_inverse=True)
        inverse = inverse.reshape(every.shape)
        pairs = np.stack([pair_list // 52, pair_list % 52], axis=1)
        local, start = [], 0
        for s in sides:
            local.append(inverse[start:start + len(s)])
            start += len(s)
        cards = np.empty((len(pairs), 10, 5), dtype=np.int64)
        cards[:, :, :2] = pairs[:, None, :]
        for key, (u, board) in unique.items():
            cards[:, :, 2:] = np.array(list(combinations(board, 3)), dtype=np.int64)[None]
            ordered = np.sort(cards, axis=2)
            idx = np.clip(five_index(np, ordered, bin_), 0, TOTAL5 - 1)
            pair_rank = table[idx].max(axis=1)                      # pairs that touch the board are never used: their hands are dead
            for p, s in enumerate(sides):
                rank = pair_rank[local[p]].max(axis=1)
                dead = np.zeros(len(s), dtype=bool)
                for c in key:
                    dead |= (s == c).any(axis=1)
                out[p][u] = np.where(dead, -1, rank)
    else:
        raise ValueError('method must be direct, table or auto')
    index = np.array(where, dtype=np.int64)
    return [o[index] for o in out]


# --------------------------------------------------------------------------- the game specification
def parse_hand(text):
    """'AsKdQhJc' (or four cards separated by spaces) -> four distinct card ints, sorted high to low."""
    if type(text) is str:
        t = text.replace(',', ' ').split()
        t = t if len(t) == 4 else ([text[i:i + 2] for i in range(0, 8, 2)] if len(text) == 8 else t)
        cards = [river.card_index(c) for c in t] if len(t) == 4 else None
    else:
        cards = [int(c) for c in text] if len(text) == 4 else None
    if cards is None or len(set(cards)) != 4 or any(not 0 <= c < 52 for c in cards):
        raise SpecError(f'"{text}" is not a four-card Omaha hand of four different cards')
    return tuple(sorted(cards, reverse=True))


def hand_text(cards):
    return ''.join(river.card_name(c) for c in cards)


def _sizes(name, values, limit):
    if not isinstance(values, (list, tuple)) or len(values) > limit:
        raise SpecError(f'{name} must be a list of at most {limit} sizes')
    out = []
    for v in values:
        if type(v) is bool or not isinstance(v, (int, float)) or not isfinite(v) or v <= 0:
            raise SpecError(f'{name} must be fractions of the pot')
        if v > SIZE_LIMITS[1]:
            raise SpecError(f'Pot-limit: a bet or raise can be at most the pot, so {name} cannot include {v:g} (the largest allowed '
                            f'is 1.0, a pot-sized bet or raise)')
        if v < SIZE_LIMITS[0]:
            raise SpecError(f'{name} must be at least {SIZE_LIMITS[0]} of the pot')
        out.append(round(float(v), 6))
    return sorted(set(out))


def _hand_rows(side, rows, board):
    """[(c1, c2, c3, c4, weight)]: four distinct cards each, none on the board, no hand listed twice."""
    if not isinstance(rows, (list, tuple)) or not rows:
        raise SpecError(f'The {side} hand list is empty')
    out, seen = [], set()
    for row in rows:
        if isinstance(row, dict):
            cards, w = row.get('cards'), row.get('weight', 1.0)
        elif len(row) == 5:
            cards, w = row[:4], row[4]
        elif len(row) == 2 and not isinstance(row[0], int):
            cards, w = row
        else:
            cards, w = row, 1.0
        hand = parse_hand(cards)
        if type(w) is bool or not isinstance(w, (int, float)) or not isfinite(w) or w <= 0:
            raise SpecError(f'The weight of {hand_text(hand)} must be a number above 0')
        if any(c in board for c in hand):
            raise SpecError(f'{hand_text(hand)} in the {side} list holds a card of the board')
        if hand in seen:
            raise SpecError(f'{hand_text(hand)} is listed twice in the {side} list')
        seen.add(hand)
        out.append(hand + (float(w),))
    return out


def normalize(spec, engine='numpy'):
    """Validate a spec and return it in canonical form (card names, sorted sizes, hands as (cards, weight)). Raises SpecError.

    spec: {'street': 'flop'|'turn'|'river', 'board': [cards], 'pot', 'stack', 'oop': [hands], 'ip': [hands],
           'streets': {street: {'bets', 'allin', 'raises', 'raise_allin', 'max_raises'}}}  (the `solveengine.normalize` form, with the
    two ranges as explicit lists of four-card hands: 'AsKdQhJc' or four card ints, optionally with a weight).
    Pot-limit: a size above 1.0 (more than the pot) is refused. A side may hold at most `hand_limit(engine, street)` hands."""
    if not isinstance(spec, dict):
        raise SpecError('The solve inputs must be an object')
    street = spec.get('street')
    if street not in STREETS:
        raise SpecError('The solve must start on the flop, turn or river')
    board = spec.get('board')
    if not isinstance(board, (list, tuple)) or len(board) != BOARD_CARDS[street]:
        raise SpecError(f'A {street} solve needs a board of {BOARD_CARDS[street]} cards')
    cards = [river.card_index(c) if type(c) is str else int(c) for c in board]
    if len(set(cards)) != len(cards):
        raise SpecError('The board has a repeated card')
    out = {'street': street, 'board': [river.card_name(c) for c in cards], 'game': 'plo', 'pot_limit': True}
    for key in ('pot', 'stack'):
        v = spec.get(key)
        if type(v) is bool or not isinstance(v, (int, float)) or not isfinite(v) or not 0.01 <= v <= river.POT_LIMIT:
            raise SpecError(f'The {key} must be a number above 0')
        out[key] = int(v) if v == int(v) else float(v)
    limit = hand_limit(engine, street)
    for side, label in (('oop', 'out-of-position'), ('ip', 'in-position')):
        rows = _hand_rows(label, spec.get(side), set(cards))
        if len(rows) > limit:
            raise SpecError(f'The {label} list has {len(rows)} hands; a {street} solve on {"the graphics card" if engine in ("cupy", "gpu") else "NumPy"} '
                            f'takes at most {limit} hands a side. Use a shorter list.')
        out[side] = [[hand_text(h[:4]), h[4]] for h in rows]
    given = spec.get('streets')
    if not isinstance(given, dict):
        raise SpecError('Bet sizes are missing')
    out['streets'] = {}
    for st in STREETS[STREETS.index(street):]:
        cfg = given.get(st)
        if not isinstance(cfg, dict):
            raise SpecError(f'The {st} bet sizes are missing')
        for flag in ('allin', 'raise_allin'):
            if type(cfg.get(flag, False)) is not bool:
                raise SpecError('The all-in options must be true or false')
        mr = cfg.get('max_raises', 0)
        if type(mr) is not int or not 0 <= mr <= 2:
            raise SpecError('Raises per player must be 0, 1 or 2')
        bets = _sizes(f'The {st} bet sizes', cfg.get('bets', []), 3)
        raises = _sizes(f'The {st} raise sizes', cfg.get('raises', []), 3) if mr else []
        if not bets and not cfg.get('allin', False):
            raise SpecError(f'Choose at least one {st} bet size')
        if mr and not raises and not cfg.get('raise_allin', False):
            raise SpecError(f'Choose a {st} raise size or all-in, or allow no raises')
        out['streets'][st] = {'bets': bets, 'allin': bool(cfg.get('allin', False)), 'raises': raises,
                              'raise_allin': bool(cfg.get('raise_allin', False)) and bool(mr), 'max_raises': mr}
    return out


def hands_of(spec):
    """(board cards, [oop hands, ip hands]) of a normalized spec; a hand is (c1, c2, c3, c4, weight)."""
    board = [river.card_index(c) for c in spec['board']]
    return board, [[parse_hand(text) + (float(w),) for text, w in spec[side]] for side in ('oop', 'ip')]


# --------------------------------------------------------------------------- betting trees (the Hold'em builders, pot-limit)
class PloTurnTree(turn.TurnTree):
    """The flop and turn betting trees: `turn.TurnTree` (showdown terminals carry `tid`), pot-limit."""
    pot_limit = True


class PloRiverTree(turn.RiverTree):
    pot_limit = True


class Level:
    """One street's betting tree and, under each of its showdown terminals, the next street (None when a player is all-in or
    this is the river). Cheap and independent of the cards: shared by every runout."""

    def __init__(self, street, pot, stack, cfgs):
        cfg = cfgs[street]
        self.street, self.pot, self.stack = street, pot, stack
        cls = PloRiverTree if street == 'river' else PloTurnTree
        self.tree = cls(pot, stack, cfg['bets'], cfg['allin'], cfg['raises'], cfg['raise_allin'], cfg['max_raises'])
        if self.tree.root is None:
            raise SpecError(f'The {street} betting tree has more than {cls.max_nodes} decision points. '
                            'Use fewer bet sizes, remove a raise, or turn off all-in.')
        self.below = []
        if street != 'river':
            nxt = STREETS[STREETS.index(street) + 1]
            for node in self.tree.shows:
                c0 = node.c[0]
                self.below.append({'c0': c0, 'node': node,
                                   'level': Level(nxt, pot + 2 * c0, stack - c0, cfgs) if c0 < stack else None})

    def levels(self):
        yield self
        for entry in self.below:
            if entry['level'] is not None:
                yield from entry['level'].levels()


def pot_limit_to(node, pot, stack):
    """Largest legal total a player may have put in this street after acting at `node`, by the pot-limit rule."""
    p, c = node.player, node.c
    pot_now = pot + c[0] + c[1]
    facing = c[1 - p] - c[p]
    return min(c[p] + (pot_now if facing <= 0 else 2 * facing + pot_now), stack)


def check_pot_limit(level):
    """Walk every tree and return the largest amount (chips) by which a bet or raise exceeds the pot-limit maximum. The shared tree
    builder rounds sizes to whole chips, so an odd pot can overshoot by up to half a chip; more than that is refused."""
    worst = 0.0
    for lv in level.levels():
        for node in lv.tree.decisions:
            cap = pot_limit_to(node, lv.pot, lv.stack)
            for action in node.actions:
                if action['type'] in ('bet', 'raise'):
                    worst = max(worst, action['to'] - cap)
    if worst > 0.5 + 1e-9:
        raise SpecError(f'Pot-limit: a bet or raise in this tree is {worst:g} chips above the pot-limit maximum')
    return max(worst, 0.0)


def tree_sizes(level):
    """{'decision_nodes': {street: [per tree...]}, 'terminals'...}: counts for the output."""
    out = {}
    for lv in level.levels():
        e = out.setdefault(lv.street, {'trees': 0, 'decision_nodes': 0, 'terminals': 0, 'largest_tree': 0})
        e['trees'] += 1
        e['decision_nodes'] += len(lv.tree.decisions)
        e['terminals'] += lv.tree.terminals
        e['largest_tree'] = max(e['largest_tree'], len(lv.tree.decisions))
    return out


# --------------------------------------------------------------------------- hands, showdown matrices, chance maps
class OmahaHands:
    """Both hand lists as arrays and the compatibility matrix C (1 where two hands share no card)."""

    def __init__(self, be, hands, exact_sums=False):
        np = be.np
        self.be = be
        # exact_sums: every sum is taken one term after the other in the order the pure-Python reference adds them (Neumaier-compensated
        # `sum()` for action sums, running sums over hands), so ties between actions break the same way and the two engines agree bit for
        # bit. It is slow and for tests; without it the sums use plain adds and matrix products, and an exact tie between two actions
        # (a regret that is 0 in one engine and 1e-17 in the other) can resolve differently, with the same exploitability.
        self.exact_sums = bool(exact_sums)
        self.exact = self.exact_sums and be.dtype_name == 'float64' and A.python_sum_is_compensated()
        self.n = [len(h) for h in hands]
        self.w = [[float(h[4]) for h in hs] for hs in hands]
        self.cards_np = [np.array([h[:4] for h in hs], dtype=np.int64).reshape(-1, 4) for hs in hands]
        masks = [[sum(1 << c for c in h[:4]) for h in hs] for hs in hands]
        c = np.zeros((self.n[0], self.n[1]))
        for i, mi in enumerate(masks[0]):
            for j, mj in enumerate(masks[1]):
                if not mi & mj:
                    c[i, j] = 1.0
        self.c_np = c
        self.cmat = [be.to_device(c.T), be.to_device(c)]     # compat of p: reach of the opponent [N, H_q] @ cmat[p] -> [N, H_p]
        self.base_bytes = c.size * be.itemsize

    def compat(self, p, rq):
        """For each hand of p the total reach of the opponent hands that share no card with it (rq: [N, H_q], zero for dead hands)."""
        if self.exact_sums:
            xp = self.be.xp
            return xp.cumsum(rq[:, :, None] * self.cmat[p][None], axis=1)[:, -1, :]
        return rq @ self.cmat[p]


class PlainMap:
    """Chance step without suit isomorphism: the lower level holds, for each of U upper elements, R consecutive elements (one per
    card that can come); the upper value is their sum times `scale`, each read only for the hands alive in it."""

    def __init__(self, layer, upper, ways, exact_sums=False):
        self.upper, self.ways, self.exact_sums = upper, ways, exact_sums
        self.mask = [v.reshape(upper, ways, v.shape[1]) for v in layer.valid]
        self.nbytes = 0

    def gather(self, xp, v, p, scale):
        x = v.reshape(self.upper, self.ways, v.shape[1]) * self.mask[p]
        return (xp.cumsum(x, axis=1)[:, -1, :] if self.exact_sums else xp.sum(x, axis=1)) * scale


class OmahaShowdown:
    """Sign matrices of the runouts of one layer (W, int8 0 / 1 / 2 = twice the share of player 0's hand against player 1's hand,
    0 for a pair that shares a card or a dead hand) and the showdown products. `resident` keeps W in the compute dtype; otherwise W
    stays int8 and is cast one chunk of runouts at a time."""

    def __init__(self, be, hands, boards, valid, chunk, resident, method='auto'):
        np, xp = be.np, be.xp
        self.be, self.hands = be, hands
        n0, n1 = hands.n
        self.N = len(boards)
        self.chunk = chunk if chunk and chunk < self.N else self.N
        self.resident = resident
        ranks = rank_boards(np, boards, hands.cards_np, method)
        for p in (0, 1):                                         # a hand is alive exactly when it could be ranked
            if not np.array_equal(ranks[p] >= 0, valid[p] > 0):
                raise ArraySolveError('Internal error: a hand is ranked on a board it is blocked by')
        self.ranks_np = ranks
        dtype = be.dtype if resident else 'int8'
        self.W = xp.zeros((self.N, n0, n1), dtype=dtype)
        cm = hands.c_np.astype(np.int8)
        step = max(1, min(self.N, 8_000_000 // max(1, n0 * n1)))
        for s in range(0, self.N, step):
            e = min(self.N, s + step)
            a, b = ranks[0][s:e, :, None], ranks[1][s:e, None, :]
            w = (a > b).astype(np.int8) * 2 + (a == b).astype(np.int8)
            w *= cm[None] * ((a >= 0) & (b >= 0)).astype(np.int8)
            self.W[s:e] = be.to_device(w.astype(np.float64 if resident else np.int8), None if not resident else be.dtype)
        self.nbytes = self.N * n0 * n1 * (be.itemsize if resident else 1)
        self.calls = self.terms = 0                               # passes over W and showdown terminals evaluated (counters)

    def showdown_many(self, p, terms, pot):
        """Values of showdown terminals for every hand of p. terms: [(rq [N, H_q], c)]; returns one [N, H_p] array per term, before
        masking hands that are dead on a runout (the caller masks)."""
        xp, hands, be = self.be.xp, self.hands, self.be
        self.calls += 1
        self.terms += len(terms)
        comp = [hands.compat(p, r) for r, _ in terms]
        parts = [[] for _ in terms]
        for s in range(0, self.N, self.chunk):
            e = min(self.N, s + self.chunk)
            w = self.W[s:e] if self.resident else self.W[s:e].astype(be.dtype)
            rhs = terms[0][0][s:e, :, None] if len(terms) == 1 else xp.concatenate([r[s:e, :, None] for r, _ in terms], axis=2)
            if hands.exact_sums:                                           # one-by-one sums over the opponent's hands in index order
                if p == 0:
                    prod = xp.cumsum(w[:, :, :, None] * rhs[:, None, :, :], axis=2)[:, :, -1, :]
                else:
                    prod = xp.cumsum(w[:, :, :, None] * rhs[:, :, None, :], axis=1)[:, -1, :, :]
            else:
                prod = (w @ rhs) if p == 0 else (w.swapaxes(1, 2) @ rhs)   # [k, H_p, T]
            for t in range(len(terms)):
                parts[t].append(prod[:, :, t])
        out = []
        for t, (r, c) in enumerate(terms):
            half = (parts[t][0] if len(parts[t]) == 1 else xp.concatenate(parts[t], axis=0)) * 0.5
            share = half if p == 0 else comp[t] - half
            out.append(share * (pot + 2 * c) - c * comp[t])
        return out

    def showdown(self, p, rq, c, pot, index_compat=False):
        """Same signature as `arraysolve.RankData.showdown`."""
        return self.showdown_many(p, [(rq, c)], pot)[0]


class OLayer:
    """The elements of one chance level (same attributes as `arraysolve.Layer`): which hands are alive in each, and (river level)
    the sign matrices."""

    def __init__(self, be, hands, valid, boards=None, chunk=None, resident=True, method='auto'):
        self.be, self.hands = be, hands
        self.n = valid[0].shape[0]
        self.valid_np = valid
        self.valid = [be.to_device(v) for v in valid]
        self.ranks = None
        self.nbytes = sum(v.nbytes for v in valid) // 8 * be.itemsize
        if boards is not None:
            self.ranks = OmahaShowdown(be, hands, boards, valid, chunk, resident, method)
            self.nbytes += self.ranks.nbytes


# --------------------------------------------------------------------------- the engines
class OmahaCore(A.Core, A.StateMixin):
    """`arraysolve.Core` with Omaha terminals: nothing in the walks changes; the showdown terminals of a leaf tree are evaluated
    together (one pass over the sign matrices) before the walk reads them."""

    batch_terminals = True
    _stash = None

    def set_locks(self, compiled):
        raise ArraySolveError('Strategy locks are not supported by the Omaha engine')

    def _roots(self, root_layer):
        be, np = self.be, self.be.np
        h = self.hands
        w = [be.to_device(np.array([h.w[p]])) for p in (0, 1)]
        self.opp0 = [w[1 - p] for p in (0, 1)]
        xp = be.xp
        self.own1 = [xp.ones((1, h.n[p]), dtype=be.dtype) for p in (0, 1)]
        self.ownw = w
        meet = h.c_np.tolist()
        self.total = sum(h.w[0][i] * h.w[1][j] for i in range(h.n[0]) for j in range(h.n[1]) if meet[i][j])
        if self.total <= 0:
            raise ArraySolveError('No hand in one list can ever meet a hand in the other (they all share cards)')

    def pass_run(self, run, p, mode, opp, own, weight):
        if self.batch_terminals and run.kids is None and run.layer.ranks is not None:
            self._stash = self._leaf_values(run, p, mode, opp)
            try:
                return super().pass_run(run, p, mode, opp, own, weight)
            finally:
                self._stash = None
        return super().pass_run(run, p, mode, opp, own, weight)

    def _leaf_values(self, run, p, mode, opp):
        """Showdown values of every showdown terminal of a leaf tree for traverser p, from the opponent reach at each (the opponent's
        strategies do not change during p's pass, so the reach can be found before the walk)."""
        kind = 'regret' if mode == 'cfr' else 'ssum'
        found = []

        def go(node, reach):
            if node.kind != 'd':
                if node.kind == 'show':
                    found.append((node, reach))
                return
            if node.player == p:
                for child in node.children:
                    go(child, reach)
            else:
                sigma = self.match(run.load(self.be, kind, node.id))
                for a, child in enumerate(node.children):
                    go(child, reach * sigma[a])

        go(run.tree.root, opp)
        if not found:
            return {}
        values = run.layer.ranks.showdown_many(p, [(r, n.c[0]) for n, r in found], run.pot)
        return {id(n): v for (n, _), v in zip(found, values)}

    def terminal(self, run, node, p, opp, own, mode, weight):
        stash = self._stash
        if stash is not None and node.kind == 'show' and run.kids is None:
            return stash[id(node)] * run.layer.valid[p]
        return super().terminal(run, node, p, opp, own, mode, weight)

    # -- reading the solve
    def street_of(self, run):
        return self.run_street[id(run)]

    def element_after(self, run, element, card):
        raise NotImplementedError

    def locate(self, steps):
        """Follow a line of steps ({'a': action index} or {'card': 'Ah'}) from the root: (run, node, element, cards dealt)."""
        run, node, element, dealt, pending = self.root, self.root.tree.root, 0, [], None
        for step in steps:
            if 'a' in step:
                if pending is not None:
                    raise SpecError('A card must be dealt after a call or a check-check before the betting goes on')
                if node is None or not 0 <= step['a'] < len(node.children):
                    raise SpecError('That action does not exist at this node')
                child = node.children[step['a']]
                if child.kind == 'd':
                    node = child
                elif child.kind == 'fold':
                    raise SpecError('The hand ended with a fold')
                else:
                    pending, node = child, None
            elif 'card' in step:
                if pending is None:
                    raise SpecError('No card is dealt at this point of the line')
                kid = run.kids[pending.tid] if run.kids else None
                if kid is None or kid.run is None:
                    raise SpecError('Nothing is left to decide after this showdown (a player is all-in or it is the river)')
                card = river.card_index(step['card'])
                element = self.element_after(run, element, card)
                dealt.append(card)
                run, node, pending = kid.run, kid.run.tree.root, None
            else:
                raise SpecError('A step is an action index or a card')
        if node is None:
            raise SpecError('The line ends at a terminal, not at a decision')
        return run, node, element, dealt

    def average_strategy(self, steps=()):
        """The average strategy at the node reached by `steps`: {'node', 'player', 'path', 'actions', 'cards', 'alive' (hand indices),
        'strategy' [hand][action] for the alive hands}. Hands that hold a dealt card are not alive."""
        run, node, element, dealt = self.locate(list(steps))
        np = self.be.np
        ssum = self.be.asnumpy(run.load(self.be, 'ssum', node.id))[:, element, :].astype(np.float64)
        alive = np.nonzero(run.layer.valid_np[node.player][element] > 0)[0]
        rows = ssum[:, alive]
        tot = rows.sum(axis=0)
        k = rows.shape[0]
        strat = np.where(tot > 0, rows / np.where(tot > 0, tot, 1.0), 1.0 / k).T
        return {'node': node.id, 'player': node.player, 'path': node.path, 'actions': [a['label'] for a in node.actions],
                'cards': [river.card_name(c) for c in dealt], 'alive': [int(i) for i in alive], 'strategy': strat.tolist()}

    def state_dict(self):
        """{(run name, node id, element, 'regret'|'ssum'): float64 array [action, alive hands]} for small cases and tests."""
        np, be = self.be.np, self.be
        out = {}
        for run in self.runs():
            for node in run.tree.decisions:
                for kind in ('regret', 'ssum'):
                    full = be.asnumpy(run.load(be, kind, node.id)).astype(np.float64)
                    for e in range(run.layer.n):
                        alive = np.nonzero(run.layer.valid_np[node.player][e] > 0)[0]
                        out[(run.name, node.id, e, kind)] = full[:, e, alive]
        return out

    # -- compact stored form (solvestore, the codec the Hold'em solves use)
    def state_template(self):
        out = []
        for run, node, kind, a, e, alive in self._row_plan():
            out.append(len(alive))
        return out

    def _row_plan(self):
        np = self.be.np
        for run in self.runs():
            alives = [[np.nonzero(run.layer.valid_np[p][e] > 0)[0] for e in range(run.layer.n)] for p in (0, 1)]
            for node in run.tree.decisions:
                for kind in ('regret', 'ssum'):
                    for a in range(len(node.actions)):
                        for e in range(run.layer.n):
                            yield run, node, kind, a, e, alives[node.player][e]

    def iter_rows(self):
        """The state as rows of float64 (one per run, node, regret/strategy sum, action and runout: the alive hands), one node at a
        time so that a big state is never held on the host twice."""
        be = self.be
        cache = (None, None, None)
        for run, node, kind, a, e, alive in self._row_plan():
            key = (id(run), node.id, kind)
            if cache[0] != key:
                cache = (key, be.asnumpy(run.load(be, kind, node.id)).astype('float64', copy=False), None)
            yield cache[1][a, e, alive]

    def set_state_rows(self, rows, iterations):
        """Load rows written in `iter_rows` order (a stored solve, to continue it)."""
        be, np = self.be, self.be.np
        host, rows = {}, iter(rows)
        for run, node, kind, a, e, alive in self._row_plan():
            key = (id(run), node.id, kind)
            if key not in host:
                host[key] = np.zeros((len(node.actions), run.layer.n, self.hands.n[node.player]))
            try:
                host[key][a, e, alive] = np.frombuffer(next(rows), dtype=np.float64)
            except StopIteration:
                raise ArraySolveError('The saved solve does not match these inputs') from None
        if next(rows, None) is not None:
            raise ArraySolveError('The saved solve does not match these inputs')
        for run in self.runs():
            for node in run.tree.decisions:
                for kind in ('regret', 'ssum'):
                    getattr(run, kind)[node.id] = be.to_device(host[(id(run), node.id, kind)])
        self.iterations = iterations

    def write_state(self, path, codec='q16', workdir=None):
        """Write the state next to a header, gzip, in solvestore's format 2 (quantised rows). Returns {'bytes', 'rows', 'values',
        'stats', 'seconds'}. The rows are quantised and gzipped once into a temporary file, because the header (first in the file)
        carries the codec's statistics, as the Hold'em stored solves do; the file is then the header's own gzip member followed by that
        member copied as it is. A gzip file may hold several members and reads as their bytes joined, so every reader sees the same
        header line and rows as before (only the compression level and the member boundary differ)."""
        import gzip
        import json
        import os
        import shutil
        import tempfile
        started = perf_counter()
        rows = self.state_template()
        body = tempfile.TemporaryFile(dir=workdir)
        try:
            sink = solvestore.ThreadedGzip(body)
            try:
                stats = solvestore.write_rows(sink, self.iter_rows(), codec)
            finally:
                sink.close()
            header = {'engine': ENGINE_KIND[self.kind], 'version': STATE_VERSION, 'iterations': self.iterations, 'rows': len(rows),
                      'values': sum(rows), 'dtype': self.be.dtype_name, 'format': solvestore.FORMAT, 'quant': stats, 'exact': False,
                      'note': CAVEAT}
            body.seek(0)
            tmp = f'{path}.tmp'
            with open(tmp, 'wb') as out:
                with gzip.GzipFile(fileobj=out, mode='wb', compresslevel=solvestore.GZIP_LEVEL) as f:
                    f.write(json.dumps(header).encode() + b'\n')
                shutil.copyfileobj(body, out, 1 << 20)
            os.replace(tmp, path)
        finally:
            body.close()
        return {'bytes': os.path.getsize(path), 'rows': len(rows), 'values': sum(rows), 'stats': stats, 'seconds': perf_counter() - started}

    def read_state(self, path):
        import gzip
        import json
        with gzip.open(path, 'rb') as f:
            header = json.loads(f.readline())
            if header.get('engine') != ENGINE_KIND[self.kind] or header.get('version') != STATE_VERSION:
                raise SpecError('The saved solve was made by a different version of the solver')
            rows = self.state_template()
            if header.get('rows') != len(rows) or header.get('values') != sum(rows):
                raise SpecError('The saved solve does not match these inputs')
            data = solvestore.read_rows(f, rows)
        self.set_state_rows(data, header['iterations'])
        return header

    # -- sizes
    def device_bytes(self):
        """Bytes of arrays this engine holds on the device: strategies, sign matrices, masks, matrices."""
        total = self.hands.base_bytes + sum(l.nbytes for l in self.layers)
        for run in self.runs():
            for table in (run.regret, run.ssum):
                total += sum(a.nbytes for a in table.values())
        return int(total)

    def state_bytes(self):
        return self.values_count() * self.be.itemsize

    def showdown_stats(self):
        """Counters since the engine was built: passes over the sign matrices, terminals evaluated, and the bytes a pass reads."""
        layers = [l.ranks for l in self.layers if l.ranks is not None]
        return {'passes': sum(r.calls for r in layers), 'terminals': sum(r.terms for r in layers),
                'sign_matrix_bytes_per_pass': sum(r.nbytes for r in layers)}


def _valid(np, hands, drawn):
    """Float [len(drawn), H] per side: 1 where the hand holds none of the cards in that row's list `drawn[e]`."""
    out = []
    for p in (0, 1):
        v = np.ones((len(drawn), hands.n[p]))
        cards = hands.cards_np[p]
        for e, cs in enumerate(drawn):
            for c in cs:
                v[e] *= ~(cards == c).any(axis=1)
        out.append(v)
    return out


def _ones(be, hands):
    return OLayer(be, hands, [be.np.ones((1, hands.n[p])) for p in (0, 1)])


def _kid_for(layer_r, up, entry, post, runs, name):
    """Kid of a showdown terminal of the level above the river: a river tree (subtract the chips of the street above) or a plain
    showdown (all-in)."""
    lv = entry['level']
    if lv is None:
        return A.Kid(layer_r, up, None, entry['c0'], None, post, False)
    run = A.TreeRun(lv.tree, layer_r, lv.pot, None, name)
    runs[name] = run
    return A.Kid(layer_r, up, run, entry['c0'], lv.pot, post, True)


class OmahaRiver(OmahaCore):
    """One river board, no chance node."""

    kind = 'river'

    def __init__(self, be, level, board, hand_lists, chunk=None, resident=True, method='auto', allocate=True, exact_sums=False):
        self.be, self.level, self.board = be, level, list(board)
        self.hands = OmahaHands(be, hand_lists, exact_sums)
        np = be.np
        valid = [np.ones((1, self.hands.n[p])) for p in (0, 1)]
        layer = OLayer(be, self.hands, valid, boards=[self.board], chunk=chunk, resident=resident, method=method)
        self.pot = level.pot
        self.root = A.TreeRun(level.tree, layer, level.pot, None, 'river')
        self.run_street = {id(self.root): 'river'}
        self.iterations = 0
        self.layers = [layer]
        self._roots(layer)
        if allocate:
            self.allocate()

    def element_after(self, run, element, card):
        raise SpecError('The river has no card to come')

    def groups(self):
        return [(self.root, 0, [self.be.np.arange(n) for n in self.hands.n])]


class OmahaTurn(OmahaCore):
    """A turn board: the turn betting tree, then every river card (48 elements), each with its own river trees."""

    kind = 'turn'

    def __init__(self, be, level, board, hand_lists, chunk=None, resident=True, method='auto', allocate=True, exact_sums=False):
        np = be.np
        self.be, self.level, self.board = be, level, list(board)
        self.hands = hands = OmahaHands(be, hand_lists, exact_sums)
        self.cards = [c for c in range(52) if c not in self.board]
        nr = len(self.cards)
        valid_r = _valid(np, hands, [[c] for c in self.cards])
        layer_r = OLayer(be, hands, valid_r, boards=[self.board + [c] for c in self.cards], chunk=chunk, resident=resident, method=method)
        layer_u = _ones(be, hands)
        self.layers = [layer_u, layer_r]
        self.pot = level.pot
        cmap = PlainMap(layer_r, 1, nr, exact_sums)
        up = be.to_device(np.zeros(nr, dtype=np.int64))
        scale = 1.0 / UNSEEN_AFTER[4]
        kids, self.river_runs = {}, {}
        runs = {}
        for t, entry in enumerate(level.below):
            kid = _kid_for(layer_r, up, entry, [(cmap, scale)], runs, f'river {t}')
            if kid.pot is None:
                kid.pot = level.pot
            kids[t] = kid
            if kid.run is not None:
                self.river_runs[t] = kid.run
        self.root = A.TreeRun(level.tree, layer_u, level.pot, kids, 'turn')
        self.run_street = {id(self.root): 'turn', **{id(r): 'river' for r in self.river_runs.values()}}
        self.iterations = 0
        self._roots(layer_u)
        if allocate:
            self.allocate()

    def element_after(self, run, element, card):
        if card not in self.cards:
            raise SpecError('That card is on the board')
        return self.cards.index(card)

    def groups(self):
        np = self.be.np
        layer_r = self.layers[1]
        out = [(self.root, 0, [np.arange(n) for n in self.hands.n])]
        for t in sorted(self.river_runs):
            for r in range(layer_r.n):
                out.append((self.river_runs[t], r, A._alive(self.hands, [layer_r.valid_np[0][r], layer_r.valid_np[1][r]])))
        return out


class OmahaFlop(OmahaCore):
    """A flop board: the flop tree, every turn card (49 elements) with its turn trees, every (turn, river) pair (49 x 48 elements)."""

    kind = 'flop'

    def __init__(self, be, level, board, hand_lists, chunk=None, resident=True, method='auto', allocate=True, exact_sums=False):
        np = be.np
        self.be, self.level, self.board = be, level, list(board)
        self.hands = hands = OmahaHands(be, hand_lists, exact_sums)
        self.cards = cards = [c for c in range(52) if c not in self.board]
        nt, nr = len(cards), len(cards) - 1
        self.pairs = [(t, r) for t in cards for r in cards if r != t]
        valid_t = _valid(np, hands, [[t] for t in cards])
        valid_r = _valid(np, hands, [list(tr) for tr in self.pairs])
        layer_t = OLayer(be, hands, valid_t)
        layer_r = OLayer(be, hands, valid_r, boards=[self.board + list(tr) for tr in self.pairs], chunk=chunk, resident=resident, method=method)
        layer_u = _ones(be, hands)
        self.layers = [layer_u, layer_t, layer_r]
        self.pot = level.pot
        cmap_u = PlainMap(layer_t, 1, nt, exact_sums)
        cmap_t = PlainMap(layer_r, nt, nr, exact_sums)
        up_t = be.to_device(np.zeros(nt, dtype=np.int64))
        up_rl_flop = be.to_device(np.zeros(nt * nr, dtype=np.int64))
        up_rl = be.to_device(np.repeat(np.arange(nt), nr).astype(np.int64))
        s_turn, s_river = 1.0 / UNSEEN_AFTER[3], 1.0 / UNSEEN_AFTER[4]
        kids, self.turn_runs, self.river_runs = {}, {}, {}
        runs = {}
        for f, entry in enumerate(level.below):
            lv = entry['level']
            if lv is None:                                                 # all-in on the flop: showdown over every runout
                kids[f] = A.Kid(layer_r, up_rl_flop, None, entry['c0'], level.pot, [(cmap_t, s_river), (cmap_u, s_turn)], False)
                continue
            tkids = {}
            for u, sub in enumerate(lv.below):
                kid = _kid_for(layer_r, up_rl, sub, [(cmap_t, s_river)], runs, f'river {f}.{u}')
                if kid.pot is None:
                    kid.pot = lv.pot
                tkids[u] = kid
                if kid.run is not None:
                    self.river_runs[(f, u)] = kid.run
            trun = A.TreeRun(lv.tree, layer_t, lv.pot, tkids, f'turn {f}')
            self.turn_runs[f] = trun
            kids[f] = A.Kid(layer_t, up_t, trun, entry['c0'], lv.pot, [(cmap_u, s_turn)], True)
        self.root = A.TreeRun(level.tree, layer_u, level.pot, kids, 'flop')
        self.run_street = {id(self.root): 'flop', **{id(r): 'turn' for r in self.turn_runs.values()},
                           **{id(r): 'river' for r in self.river_runs.values()}}
        self.iterations = 0
        self._roots(layer_u)
        if allocate:
            self.allocate()

    def element_after(self, run, element, card):
        if card not in self.cards:
            raise SpecError('That card is on the board')
        street = self.street_of(run)
        if street == 'flop':
            return self.cards.index(card)
        turn_card = self.cards[element]
        if card == turn_card:
            raise SpecError('That card was already dealt')
        rivers = [c for c in self.cards if c != turn_card]
        return element * len(rivers) + rivers.index(card)

    def groups(self):
        np = self.be.np
        layer_t, layer_r = self.layers[1], self.layers[2]
        out = [(self.root, 0, [np.arange(n) for n in self.hands.n])]
        nr = len(self.cards) - 1
        for f in sorted(self.turn_runs):
            for e in range(layer_t.n):
                out.append((self.turn_runs[f], e, A._alive(self.hands, [layer_t.valid_np[0][e], layer_t.valid_np[1][e]])))
                for u in sorted(k[1] for k in self.river_runs if k[0] == f):
                    for r in range(nr):
                        E = e * nr + r
                        out.append((self.river_runs[(f, u)], E, A._alive(self.hands, [layer_r.valid_np[0][E], layer_r.valid_np[1][E]])))
        return out


ENGINES = {'river': OmahaRiver, 'turn': OmahaTurn, 'flop': OmahaFlop}


# --------------------------------------------------------------------------- memory plan
def plan_memory(street, level, n, itemsize=8, resident=True, chunk=None):
    """Bytes the engine needs, by shape and dtype, without allocating or building any of it. n = [hands of player 0, of player 1].
    {state, showdown, transient, total, elements...}."""
    hmax = max(n)
    if street == 'river':
        e_t, e_r = 1, 1
    elif street == 'turn':
        e_t, e_r = 1, 48
    else:
        e_t, e_r = 49, 49 * 48
    elements = {'flop': 1, 'turn': e_t if street == 'flop' else 1, 'river': e_r}
    state = 0
    leaf_terminals = 1
    for lv in level.levels():
        per = {'flop': 1, 'turn': e_t if street == 'flop' else 1, 'river': e_r}[lv.street]
        for nd in lv.tree.decisions:
            state += len(nd.actions) * n[nd.player] * per * 2 * itemsize
        if lv.street == 'river':
            leaf_terminals = max(leaf_terminals, sum(1 for nd in _terminals(lv.tree) if nd.kind == 'show'))
    layers = (e_t + e_r + 1) * sum(n) * itemsize * 2
    showdown = e_r * n[0] * n[1] * (itemsize if resident else 1) + n[0] * n[1] * itemsize * 2
    k = chunk or e_r
    transient = k * n[0] * n[1] * (0 if resident else itemsize)
    transient += 2 * k * sum(n) * leaf_terminals * itemsize                      # right-hand sides and products of one chunk
    transient += 2 * leaf_terminals * e_r * hmax * itemsize                      # reach and value of every terminal of a leaf tree
    transient += 40 * max(e_r, 1) * hmax * itemsize
    total = state + layers + showdown + transient
    return {'state': int(state), 'layers': int(layers), 'showdown': int(showdown), 'transient': int(transient), 'total': int(total),
            'runout_elements': e_r, 'resident': resident, 'chunk': chunk, 'itemsize': itemsize, 'leaf_terminals': leaf_terminals}


def _terminals(tree):
    out, stack = [], [tree.root]
    while stack:
        node = stack.pop()
        if node.kind == 'd':
            stack.extend(node.children)
        else:
            out.append(node)
    return out


def fit_plan(street, level, n, be, free_bytes=None):
    """(choice, notes): keep the sign matrices in the compute dtype when they fit, else as int8 cast chunk by chunk, with the chunk
    halved until the plan fits; else refuse with a sentence that says what to shrink. Raises OutOfMemoryPlan."""
    free = be.mem_info()[0] if free_bytes is None else free_bytes
    budget = int(free * (1.0 - A.MEMORY_MARGIN))
    notes = []
    plan = plan_memory(street, level, n, be.itemsize, True, None)
    if plan['total'] <= budget:
        return {'resident': True, 'chunk': None, 'plan': plan, 'budget': budget}, notes
    chunk = plan['runout_elements']
    first = plan_memory(street, level, n, be.itemsize, False, None)
    while True:
        plan = plan_memory(street, level, n, be.itemsize, False, chunk)
        if plan['total'] <= budget:
            notes.append(f'Sign matrices kept as int8 and cast {chunk} runouts at a time ({plan["total"] / 1e6:.0f} MB planned of {budget / 1e6:.0f} MB usable).')
            return {'resident': False, 'chunk': chunk if chunk < plan['runout_elements'] else None, 'plan': plan, 'budget': budget}, notes
        if chunk <= MIN_CHUNK:
            break
        chunk = max(MIN_CHUNK, chunk // 2)
    fits = max(2, max(n))
    while fits > 2 and plan_memory(street, level, [min(x, fits) for x in n], be.itemsize, False, MIN_CHUNK)['total'] > budget:
        fits = int(fits * 0.9)
    raise OutOfMemoryPlan(f'This {street} spot needs about {first["total"] / 1e6:.0f} MB for {n[0]} and {n[1]} hands and about '
                          f'{budget / 1e6:.0f} MB are usable on this device. About {fits} hands a side would fit; or use fewer bet sizes '
                          f'or fewer raises, or solve from a later street.')


# --------------------------------------------------------------------------- the object a caller uses
class OmahaSolve:
    """A heads-up PLO solve of a reduced game, from a flop, turn or river, on a backend.

        s = OmahaSolve(spec, be)        spec: see `normalize`; be: `arraybackend.get(...)`
        s.iterate(n)                    n CFR+ iterations
        s.exploitability()              {'chips', 'pct_pot', 'values' (chips), 'value_share' (of the pot), 'best', 'gains'} (exact)
        s.average_strategy(steps)       per hand, at a node on a line of actions and cards
        s.device_bytes(), s.write_state(path)   memory in use, the compact stored form (bytes reported)
    """

    def __init__(self, spec, be, method='auto', chunk=None, resident=None, batch_terminals=True, allocate=True, free_bytes=None,
                 exact_sums=False):
        if be.compact:
            raise ArraySolveError('Compact storage is not supported by the Omaha engine')
        started = perf_counter()
        self.be = be
        self.spec = normalize(spec, 'cupy' if be.name == 'cupy' else 'numpy')
        self.street = self.spec['street']
        self.board, self.hands_lists = hands_of(self.spec)
        n = [len(h) for h in self.hands_lists]
        self.level = Level(self.street, self.spec['pot'], self.spec['stack'], self.spec['streets'])
        self.overshoot = check_pot_limit(self.level)
        if chunk is None and resident is None:
            self.choice, self.notes = fit_plan(self.street, self.level, n, be, free_bytes)
        else:
            self.choice = {'resident': True if resident is None else resident, 'chunk': chunk, 'budget': None,
                           'plan': plan_memory(self.street, self.level, n, be.itemsize, True if resident is None else resident, chunk)}
            self.notes = []
        self.engine = ENGINES[self.street](be, self.level, self.board, self.hands_lists, chunk=self.choice['chunk'],
                                           resident=self.choice['resident'], method=method, allocate=allocate, exact_sums=exact_sums)
        self.engine.batch_terminals = batch_terminals
        self.setup_seconds = perf_counter() - started
        self.n = n

    @property
    def iterations(self):
        return self.engine.iterations

    def iterate(self, count=1):
        self.engine.iterate(count)
        self.be.sync()

    def quick_exploitability(self):
        return self.engine.quick_exploitability()

    def exploitability(self):
        expl, values, best, gains = self.engine.exploitability()
        pot = self.spec['pot']
        return {'chips': expl, 'pct_pot': expl / pot * 100, 'values': [float(v) for v in values], 'value_share': [float(v) / pot for v in values],
                'best': [float(b) for b in best], 'gains': [float(g) for g in gains]}

    def average_strategy(self, steps=()):
        return self.engine.average_strategy(steps)

    def device_bytes(self):
        return self.engine.device_bytes()

    def write_state(self, path, codec='q16', workdir=None):
        return self.engine.write_state(path, codec, workdir)

    def tree_sizes(self):
        return tree_sizes(self.level)

    def describe(self):
        eng = self.be.describe()
        return {'engine': eng['engine'], 'dtype': eng['dtype'], 'street': self.street, 'hands': self.n,
                'resident_sign_matrices': self.choice['resident'], 'chunk': self.choice['chunk'],
                'planned_bytes': self.choice['plan']['total'], 'tree': self.tree_sizes(), 'runout_elements': self.choice['plan']['runout_elements'],
                'pot_limit_overshoot_chips': self.overshoot, 'setup_seconds': round(self.setup_seconds, 3), 'caveat': CAVEAT}

    def close(self):
        self.engine.close()
