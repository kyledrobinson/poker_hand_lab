"""Heads-up pot-limit Omaha river solver for explicit, narrow ranges: CFR+ on one spot.

What this solves: ONE river of pot-limit Omaha (four hole cards, exactly two used with exactly three board cards),
for the two lists of four-card hands given, with the bet sizes given. It is not a solution of Omaha, and the ranges
are assumptions the caller supplies. The result always carries the exploitability it reached.

It reuses the Hold'em river machinery of `river.py` (betting tree, vector-form CFR+, exact best-response
exploitability) and changes two things:
  * the tree is pot-limit: a bet is at most the pot, a raise at most the call amount plus the pot after calling,
    and all-in is offered only when the whole remaining stack is within that limit (`Tree.pot_limit`);
  * showdown values come from an exact n x m matrix computed once per solve (hand i of one side against hand j of the
    other: 1, 1/2 or 0, and 0 for a pair that shares a card). The Hold'em sorted sweep with its two-card blocker
    correction does not extend to four-card hands (two hands can share any of four cards), so the matrix replaces
    it. A terminal node then costs one matrix-vector product; the range cap below is set by measuring that.
Players: 0 is out of position (acts first), 1 is in position. Values are chips collected from the final pot minus
the chips put in on the river, so the two values add up to the starting pot.

Games (`GAMES`): 'plo' (4 hole cards), 'plo5', 'plo6' (5 and 6 hole cards), all high only; and the hi-lo games 'plo8'
(4 hole cards) and 'bigo' (Big O, 5 hole cards) where half the pot goes to the best high hand and half to the best
eight-or-better low (exactly two hole and three board cards for both halves). A showdown pair is worth a SHARE of the
pot to each side, from the high half and the low half:
  * the high half goes to the better high hand, split on a tie;
  * the low half goes to the better qualifying low, split on a tie; a hand with no low cannot win it;
  * when neither hand has a qualifying low, the high hand takes the whole pot (a scoop; a high tie splits it);
  * so heads-up a share is one of 0, 1/4, 1/2, 3/4, 1: a high tie with a low win is the quartering (3/4 and 1/4).
The two shares of a pair always add up to 1: chips are conserved. Odd chips are not rounded (values are exact fractions).
"""
from itertools import combinations
from operator import mul
from time import perf_counter

from . import fasteval, omahaeval
from .omahaequity import GAME_NAMES as _NAMES, parse_cards, parse_hand_list
from .river import (DEFAULT_BETS, DEFAULT_RAISES, MAX_NODES, POT_LIMIT, TARGET, TIME_LIMIT, RiverSolver, Tree,
                    _amount, _number, _report)

try:                                         # Python 3.12 and later
    from math import sumprod
except ImportError:                          # pragma: no cover
    def sumprod(a, b):
        return sum(map(mul, a, b))

MAX_HANDS = 150                              # per player for 4-card PLO; set from measurements (docs/OMAHA_TOOLS_SPEC.md)
GAME_NAMES = dict(_NAMES)
HOLE = {key: v[0] for key, v in omahaeval.GAMES.items()}          # hole cards per game
HILO = {key: v[1] for key, v in omahaeval.GAMES.items()}          # hi-lo games
GAMES_SOLVED = tuple(GAME_NAMES)                                  # what the page's game picker lists
WORD = {4: 'four', 5: 'five', 6: 'six'}
# Hands per player, per game. 4-card PLO keeps its earlier 150. The four newer games are set from the timings in
# docs/OMAHA_TOOLS_SPEC.md: the largest size (steps of 50) at which a heavy tree (three bet sizes, two raise sizes, 44
# decision points) reaches 0.5% of the pot in 10 s or less, half of the default 20 s budget, on strong-against-random and
# split-strong ranges. 200 for all four; at 250 every game needed 12 to 16 s.
MAX_HANDS_BY_GAME = {'plo': MAX_HANDS, 'plo5': 200, 'plo6': 200, 'plo8': 200, 'bigo': 200}
POOL_MAX = 2000                              # hands in a pasted list for the 'top N' helper
SIZE_MAX = 1.0                               # bets and raises are fractions of the pot, never above it
SIZE_MIN = 0.05
RANKS = '23456789TJQKA'
SUITS = 'cdhs'
NOTE = ('Solved for this pot-limit Omaha river, for the hands listed and these bet sizes. It is not a solution '
        "of Omaha: the hands are the user's assumptions.")


def note_for(game):
    if game == 'plo':
        return NOTE
    return (f'Solved for this {GAME_NAMES[game]} river, for the hands listed and these pot-limit bet sizes. It is not a '
            "solution of the game: the hands are the user's assumptions."
            + (' The pot is split between the best high hand and the best eight-or-better low; with no qualifying low '
               'the high hand takes it all.' if HILO[game] else ''))


def games():
    """What the page's game picker lists: key, name, hole cards, hi-lo and the hands-per-side cap of each game."""
    return [{'key': key, 'name': GAME_NAMES[key], 'hole_cards': HOLE[key], 'hilo': HILO[key], 'hand_cap': MAX_HANDS_BY_GAME[key]}
            for key in GAMES_SOLVED]


def check_game(game):
    if type(game) is not str or game not in GAME_NAMES:
        raise ValueError('The game must be one of: ' + ', '.join(f'{k} ({v})' for k, v in GAME_NAMES.items()))
    return game


def hand_cap(game):
    return MAX_HANDS_BY_GAME[check_game(game)]


# --------------------------------------------------------------------------- hands
def hand_label(cards):
    return ''.join(fasteval.card_name(c) for c in sorted(cards, reverse=True))


def shape(cards):
    """'AKQJ ds' (double-suited), 'ss', 'rb' (rainbow), '3s' or '4s' for four cards; for five or six cards the suit
    counts, largest first ('AKQJT 2-2-1')."""
    ranks = ''.join(RANKS[c >> 2] for c in sorted(cards, key=lambda c: (-(c >> 2), c)))
    counts = sorted((sum(1 for c in cards if c & 3 == s) for s in range(4)), reverse=True)
    if len(cards) == 4:
        kind = {(2, 2, 0, 0): 'ds', (2, 1, 1, 0): 'ss', (1, 1, 1, 1): 'rb', (3, 1, 0, 0): '3s', (4, 0, 0, 0): '4s'}[tuple(counts)]
    else:
        kind = '-'.join(str(c) for c in counts if c)
    return f'{ranks} {kind}'


def parse_board(board):
    if type(board) is str:
        cards = parse_cards(board, 'board')
    elif type(board) is list:
        cards = parse_cards(board, 'board')
    else:
        raise ValueError('The board must be five cards')
    if len(cards) != 5:
        raise ValueError(f'The river board needs exactly 5 cards (got {len(cards)})')
    if len(set(cards)) != 5:
        seen, dup = set(), None
        for c in cards:
            if c in seen:
                dup = fasteval.card_name(c)
            seen.add(c)
        raise ValueError(f'The card {dup} appears twice on the board')
    return cards


def expand_hands(value, board, name, game='plo'):
    """List text (one hand per line, optional weight) -> [(c0, c1, weight, label, cards)] without board cards.

    The hands have the hole cards of `game` (four for PLO and PLO8, five for 5-card PLO and Big O, six for 6-card PLO).
    Weights are scaled so the largest is 1. Hands that use a board card cannot be dealt and are dropped (counted)."""
    size, cap = HOLE[check_game(game)], hand_cap(game)
    if type(value) is not str and type(value) is not list:
        raise ValueError(f'The {name} must be a list of {WORD[size]}-card hands, one per line')
    rows = parse_hand_list(value, size, name)
    blocked = set(board)
    kept = [(h, w) for h, w in rows if not blocked & set(h)]
    dropped = len(rows) - len(kept)
    if not kept:
        raise ValueError(f'The {name} has no hands left once hands that use a board card are removed')
    if len(kept) > cap:
        raise ValueError(f'The {name} has {len(kept)} hands; the limit is {cap}. '
                         'Narrow it: keep the hands you think matter most.')
    top = max(w for _, w in kept)
    hands = []
    for cards, w in kept:
        cs = tuple(sorted(cards, reverse=True))
        hands.append((cs[0], cs[1], w / top, hand_label(cs), cs))
    return hands, dropped


# --------------------------------------------------------------------------- tree and solver
class PloTree(Tree):
    pot_limit = True


def split_share(hi_a, hi_b, lo_a, lo_b, hilo):
    """The share of the pot (0 to 1) that hand A takes against hand B at showdown.

    hi_*: high rank ints (bigger is better). lo_*: `omahaeval.low_rank` keys (smaller is better) or None for no
    qualifying low. High only: the better high takes the pot, a tie splits it. Hi-lo: half for the high hand (split on a
    tie), half for the better qualifying low (split on a tie; a hand with no low cannot win it); when neither hand has a
    qualifying low the high hand takes the whole pot. B's share is always 1 minus this."""
    hi = 1.0 if hi_a > hi_b else 0.5 if hi_a == hi_b else 0.0
    if not hilo or (lo_a is None and lo_b is None):
        return hi
    if lo_b is None:
        lo = 1.0
    elif lo_a is None:
        lo = 0.0
    else:
        lo = 1.0 if lo_a < lo_b else 0.5 if lo_a == lo_b else 0.0
    return 0.5 * hi + 0.5 * lo


class PloSolver(RiverSolver):
    """The river CFR+ solver with an exact showdown matrix in place of the two-card sorted sweep."""

    def __init__(self, tree, hands, board, game='plo'):
        self.tree, self.board, self.pot, self.hands = tree, board, tree.pot, hands
        self.game, self.hilo = check_game(game), HILO[game]
        self.locks = {}
        self.n = [len(h) for h in hands]
        self.w = [[h[2] for h in hs] for hs in hands]
        triples = omahaeval.board_triples(board)
        masks = [[sum(1 << c for c in h[4]) for h in hs] for hs in hands]
        self.ranks = [[omahaeval.high_rank(h[4], board, triples) for h in hs] for hs in hands]
        if self.hilo:
            low_board = omahaeval.board_low_masks(board)
            self.lows = [[omahaeval.low_rank(h[4], board, low_board) for h in hs] for hs in hands]
        else:
            self.lows = [[None] * len(hs) for hs in hands]
        self.win, self.compat_matrix = [None, None], [None, None]
        for p in (0, 1):
            q = 1 - p
            win, comp = [], []
            for i in range(self.n[p]):
                mi, ri, li = masks[p][i], self.ranks[p][i], self.lows[p][i]
                wr, cr = [], []
                for j in range(self.n[q]):
                    if mi & masks[q][j]:
                        wr.append(0.0)
                        cr.append(0.0)
                    else:
                        rj = self.ranks[q][j]
                        if self.hilo:
                            wr.append(split_share(ri, rj, li, self.lows[q][j], True))
                        else:
                            wr.append(1.0 if ri > rj else 0.5 if ri == rj else 0.0)
                        cr.append(1.0)
                win.append(tuple(wr))
                comp.append(tuple(cr))
            self.win[p], self.compat_matrix[p] = win, comp
        self._show = {}
        for node in tree.decisions:
            k, n = len(node.actions), self.n[node.player]
            node.regret = [[0.0] * n for _ in range(k)]
            node.ssum = [[0.0] * n for _ in range(k)]
        self.iterations = 0
        self.total = sum(w * c for w, c in zip(self.w[0], self._compat(0, self.w[1])))
        if self.total <= 0:
            raise ValueError('No hand in one range can ever meet a hand in the other (they all share cards)')

    def _compat(self, p, r):
        return [sumprod(row, r) for row in self.compat_matrix[p]]

    def _showdown(self, p, r, c):
        key = (p, c)
        rows = self._show.get(key)
        if rows is None:
            scale = self.pot + 2 * c
            rows = self._show[key] = [tuple(scale * a - c * k for a, k in zip(wr, cr))
                                      for wr, cr in zip(self.win[p], self.compat_matrix[p])]
        return [sumprod(row, r) for row in rows]


# --------------------------------------------------------------------------- the solve
def _sizes(name, sizes, limit):
    if not isinstance(sizes, (list, tuple)) or len(sizes) > limit:
        raise ValueError(f'{name} must be a list of at most {limit} sizes')
    out = []
    for s in sizes:
        if (type(s) is bool or not isinstance(s, (int, float)) or s != s or not SIZE_MIN <= s <= SIZE_MAX):
            raise ValueError(f'{name} are fractions of the pot from {SIZE_MIN} to {SIZE_MAX}: pot-limit never allows '
                             'a bet larger than the pot')
        out.append(float(s))
    return sorted(set(out))


def _run(board, pot, stack, oop, ip, bet_sizes=DEFAULT_BETS, bet_allin=False, raise_sizes=DEFAULT_RAISES,
         raise_allin=False, max_raises=1, target=TARGET, time_limit=TIME_LIMIT, max_iterations=None, game='plo'):
    started = perf_counter()
    game = check_game(game)
    board = parse_board(board)
    pot = _number(pot, 'The pot', 0.01, POT_LIMIT)
    stack = _number(stack, 'The effective stack', 0.01, POT_LIMIT)
    if type(max_raises) is not int or not 0 <= max_raises <= 3:
        raise ValueError('Max raises must be a whole number from 0 to 3')
    if type(bet_allin) is not bool or type(raise_allin) is not bool:
        raise ValueError('The all-in options must be true or false')
    bets = _sizes('Bet sizes', bet_sizes, 3)
    raises = _sizes('Raise sizes', raise_sizes, 2) if max_raises else []
    if not bets and not bet_allin:
        raise ValueError('Choose at least one bet size')
    if not (isinstance(target, (int, float)) and 0 < target <= 1) or not (isinstance(time_limit, (int, float)) and 0 < time_limit <= 60):
        raise ValueError('Bad stopping rule')
    if max_iterations is not None and (type(max_iterations) is not int or not 1 <= max_iterations <= 100000):
        raise ValueError('max_iterations must be a whole number from 1 to 100000')
    hands, dropped = [], []
    for name, rng in (('out-of-position hands', oop), ('in-position hands', ip)):
        h, d = expand_hands(rng, board, name, game)
        hands.append(h)
        dropped.append(d)
    tree = PloTree(pot, stack, bets, bet_allin, raises, raise_allin and bool(max_raises), max_raises)
    if tree.root is None:
        raise ValueError(f'That betting tree has more than {MAX_NODES} decision points. '
                         'Use fewer bet sizes, remove the raise, or turn off all-in.')
    solver = PloSolver(tree, hands, board, game)
    stopped, deadline, per_iteration = 'time', started + time_limit, 0.0
    while True:
        t0 = perf_counter()
        solver.iterate(1)
        per_iteration = max(per_iteration * 0.9, perf_counter() - t0)
        it = solver.iterations
        if max_iterations is not None and it >= max_iterations:
            stopped = 'iterations'
            break
        if it in (10, 25) or (it > 25 and it % 25 == 0):
            if solver.quick_exploitability() <= target * pot:
                stopped = 'target'
                break
        if perf_counter() + 3 * per_iteration > deadline:
            break
    details = {'board': board, 'started': started, 'stopped': stopped, 'bets': bets, 'bet_allin': bet_allin,
               'raises': raises, 'raise_allin': raise_allin and bool(max_raises), 'max_raises': max_raises,
               'dropped': dropped, 'game': game}
    return solver, details


def pot_limit_to(node, pot, stack):
    """Largest legal total (chips this player has put in on the river) after the next action, by the pot-limit rule."""
    p = node.player
    c = node.c
    pot_now = pot + c[0] + c[1]
    facing = c[1 - p] - c[p]
    extra = pot_now if facing <= 0 else facing + pot_now + facing
    return _amount(min(c[p] + extra, stack))


def solve(board, pot, stack, oop, ip, **options):
    """Solve this PLO river for these two hand lists and these pot-limit bet sizes. Returns a JSON-ready dict.

    oop, ip: text (one hand per line, optional weight like `AsKdQhJc 0.5`) or a list of hand strings; the hands have the
    hole cards of `game` ('plo' default, 'plo5', 'plo6', 'plo8', 'bigo').
    options: game, bet_sizes, bet_allin, raise_sizes, raise_allin, max_raises, target (fraction of pot), time_limit,
    max_iterations. Bet and raise sizes are fractions of the pot, 0.05 to 1.0 (pot-limit). Deterministic for a given
    number of iterations."""
    solver, d = _run(board, pot, stack, oop, ip, **options)
    avg = solver.average_strategies()
    expl, values, best, gains = solver.exploitability(avg)
    seconds = perf_counter() - d['started']
    out = _report(solver, solver.tree, d['board'], avg, expl, values, best, gains, d['stopped'], seconds,
                  d['bets'], d['bet_allin'], d['raises'], d['raise_allin'], d['max_raises'])
    tree = solver.tree
    for entry, node in zip(out['nodes'], tree.decisions):
        entry['pot_limit_to'] = pot_limit_to(node, tree.pot, tree.stack)
    out['classes'] = [[shape(h[4]) for h in hs] for hs in solver.hands]
    out['cards'] = [[[fasteval.card_name(c) for c in h[4]] for h in hs] for hs in solver.hands]
    out['categories'] = [[omahaeval.category(r) for r in rs] for rs in solver.ranks]
    out['game'] = d['game']
    out['game_name'] = GAME_NAMES[d['game']]
    out['hole_cards'] = HOLE[d['game']]
    out['hilo'] = solver.hilo
    if solver.hilo:
        out['lows'] = [[omahaeval.describe_low(k) for k in ks] for ks in solver.lows]
    out['hand_cap'] = hand_cap(d['game'])
    out['pot_limit'] = True
    out['dropped'] = {'oop': d['dropped'][0], 'ip': d['dropped'][1]}
    out['showdown'] = f'exact {solver.n[0]} x {solver.n[1]} matrix'
    out['note'] = note_for(d['game'])
    return out


# --------------------------------------------------------------------------- range helpers (the user reviews the output)
# Every helper builds a STARTING LIST by a stated rule; none of them knows what a player would really hold. The hands are
# ordered by river high-hand strength on this board alone (for hi-lo games the low is shown, not used for the order).
#
# Exactness without enumerating every hand: in Omaha a hand's best five cards use exactly two hole cards, so the rank of a
# hand is the highest rank among its hole PAIRS (each pair's rank is its best five with exactly three board cards). The
# ranks of all C(unseen, 2) pairs are computed once (about a thousand pairs); then
#   * the number of hands that make at least a given category is counted exactly as C(unseen, k) minus the number of
#     k-card sets with no qualifying pair (independent sets of the 'qualifying pair' graph, counted per connected
#     component and multiplied), and
#   * the best N hands are listed by walking the pairs best first: each hand belongs to its best pair, so each hand is
#     produced once, in order, and the walk stops after N hands.
from math import comb


def _unseen(board):
    blocked = set(board)
    return [c for c in range(52) if c not in blocked]


def _pair_ranks(board, unseen):
    triples = omahaeval.board_triples(board)
    return {(a, b): max(fasteval.rank_hand((a, b) + t) for t in triples) for a, b in combinations(unseen, 2)}


def _best_hands(unseen, k, table, limit, required=(), min_rank=None):
    """Up to `limit` k-card hands built from `unseen` holding every card of `required`, best first (by the best hole pair),
    each exactly once. Only pairs ranked `min_rank` or more can be a hand's best pair when `min_rank` is given."""
    index = {c: i for i, c in enumerate(unseen)}
    full = (1 << len(unseen)) - 1
    req = [index[c] for c in required]
    order = sorted((-r, a, b) for (a, b), r in table.items() if min_rank is None or r >= min_rank)
    adj = [0] * len(unseen)            # edges to the pairs that come earlier in the order
    out = []

    def extend(allowed, need, acc):
        if need == 0:
            yield acc
            return
        m = allowed
        while m:
            low = m & -m
            v = low.bit_length() - 1
            m ^= low
            yield from extend(m & ~adj[v], need - 1, acc + [v])

    for _, a, b in order:
        ia, ib = index[a], index[b]
        base = set(req) | {ia, ib}
        mask = sum(1 << x for x in base)
        if len(base) <= k and all(not adj[x] & mask for x in base):
            allowed = full & ~mask
            for x in base:
                allowed &= ~adj[x]
            for extra in extend(allowed, k - len(base), []):
                out.append(tuple(sorted((unseen[x] for x in base | set(extra)), reverse=True)))
                if len(out) >= limit:
                    return out
        adj[ia] |= 1 << ib
        adj[ib] |= 1 << ia
    return out


def _count_making(unseen, k, table, min_rank):
    """Exactly how many k-card hands have a hole pair ranked `min_rank` or more (so make at least that category)."""
    m = len(unseen)
    index = {c: i for i, c in enumerate(unseen)}
    adj = [0] * m
    for (a, b), r in table.items():
        if r >= min_rank:
            adj[index[a]] |= 1 << index[b]
            adj[index[b]] |= 1 << index[a]
    poly = [0] * (k + 1)                           # independent sets by size over the whole graph, built component by component
    free = sum(1 for x in adj if not x)
    for j in range(min(free, k) + 1):
        poly[j] = comb(free, j)
    seen = 0
    for v in range(m):
        if not adj[v] or seen >> v & 1:
            continue
        comp, frontier = 1 << v, 1 << v
        while frontier:                            # the connected component of v
            nxt = 0
            f = frontier
            while f:
                low = f & -f
                nxt |= adj[low.bit_length() - 1]
                f ^= low
            frontier = nxt & ~comp
            comp |= nxt
        seen |= comp
        counts = [0] * (k + 1)

        def walk(allowed, size):                   # every independent set of the component, by size
            counts[size] += 1
            if size == k:
                return
            if size == k - 1:
                counts[k] += bin(allowed).count('1')
                return
            m_ = allowed
            while m_:
                low = m_ & -m_
                u = low.bit_length() - 1
                m_ ^= low
                walk(m_ & ~adj[u], size + 1)

        walk(comp, 0)
        merged = [0] * (k + 1)
        for i, x in enumerate(poly):
            if x:
                for j, y in enumerate(counts):
                    if i + j <= k:
                        merged[i + j] += x * y
        poly = merged
    return comb(m, k) - poly[k]


def _helper_result(game, board, hands, total, what, cut, extra=''):
    triples = omahaeval.board_triples(board)
    rows = []
    for h in hands:
        row = {'hand': hand_label(h), 'category': omahaeval.category(omahaeval.high_rank(h, board, triples))}
        if HILO[game]:
            row['low'] = omahaeval.describe_low(omahaeval.low_rank(h, board))
        rows.append(row)
    return {'hands': rows, 'text': '\n'.join(hand_label(h) for h in hands), 'total': total, 'kept': len(hands), 'game': game,
            'note': (f'{what}. Ordered by river high-hand strength on this board only (not by equity against a range'
                     + ('; the low is shown but not used for the order' if HILO[game] else '') + '). '
                     + (f'Cut to the best {len(hands)} of {total}. ' if cut else f'All {total}. ')
                     + extra + 'Review it, then edit freely: it is a starting list, not a recommendation.')}


FILTER_WARNING = ('This is a made-hand filter, not anyone\'s real range: it lists hands by what they are on this board and '
                  'says nothing about which hands a player would have played this way. ')


def nut_flush_card(board):
    """The nut flush card: the highest card of the board's flush suit (three or more board cards of one suit) that is
    not on the board. Raises ValueError when no flush is possible."""
    for suit in range(4):
        if sum(1 for c in board if c & 3 == suit) >= 3:
            on = {c >> 2 for c in board if c & 3 == suit}
            rank = max(r for r in range(13) if r not in on)
            return rank * 4 + suit
    raise ValueError('No flush is possible on this board (it needs three cards of one suit), so there is no nut flush blocker')


def helper(board, kind, cards=None, pool=None, top=None, game='plo', category=None):
    """Range-list generators. The user reviews every list; none says what a player really holds.

    'contains': hands holding the given 1-3 cards, best first.
    'top': the best `top` hands, by river high-hand strength, from a pasted list.
    'nutblock': every hand holding the nut flush card (the best unseen card of the suit with three or more on the board).
    'made': every hand that makes at least `category` (pair ... straight flush) with exactly two hole and three board cards.
    For the last two the exact number of such hands is counted and the list is cut to the best `top` (default the game's
    hand limit). Hands have the hole cards of `game`."""
    board = parse_board(board)
    game = check_game(game)
    k, cap = HOLE[game], hand_cap(game)
    if top is not None and (type(top) is not int or type(top) is bool or not 1 <= top <= cap):
        raise ValueError(f'Top N must be a whole number from 1 to {cap}')
    blocked = set(board)
    unseen = _unseen(board)
    if kind == 'contains' or kind == 'nutblock':
        if kind == 'nutblock':
            held = [nut_flush_card(board)]
        else:
            held = parse_cards(cards, 'cards')
            if not 1 <= len(held) <= k - 1 or len(set(held)) != len(held):
                raise ValueError(f'Give one to {k - 1} different cards that the hands must contain')
            if blocked & set(held):
                raise ValueError(f'The card {fasteval.card_name((blocked & set(held)).pop())} is on the board')
        total = comb(len(unseen) - len(held), k - len(held))
        limit = top if top is not None else cap
        cut = total > limit
        if cut and kind == 'contains' and top is None:
            raise ValueError(f'{total} hands contain those cards; the range limit is {cap}. '
                             'Set "keep the best N" to cut the list, or give more cards.')
        hands = _best_hands(unseen, k, _pair_ranks(board, unseen), min(limit, total), required=held)
        names = ' '.join(fasteval.card_name(c) for c in held)
        if kind == 'nutblock':
            what = (f'Hands holding {names}, the highest {SUITNAMES[held[0] & 3]} not on the board: the nut flush blocker '
                    '(it blocks the best flush; it does not mean the hand has a flush)')
            return {**_helper_result(game, board, hands, total, what, cut, FILTER_WARNING), 'nut_card': fasteval.card_name(held[0])}
        return _helper_result(game, board, hands, total, f'Hands containing {names}', cut)
    if kind == 'made':
        want = str(category or '').strip().lower()
        names = [c.lower() for c in omahaeval.CATEGORIES]
        if want not in names[1:]:
            raise ValueError('Choose a category from: ' + ', '.join(c.lower() for c in omahaeval.CATEGORIES[1:]))
        threshold = names.index(want) << 20
        table = _pair_ranks(board, unseen)
        total = _count_making(unseen, k, table, threshold)
        if not total:
            raise ValueError(f'No hand makes at least {want} on this board')
        limit = top if top is not None else cap
        hands = _best_hands(unseen, k, table, min(limit, total), min_rank=threshold)
        what = f'Hands that make at least {want} on this board with exactly two hole cards and three board cards'
        return _helper_result(game, board, hands, total, what, total > limit, FILTER_WARNING)
    if kind == 'top':
        if top is None:
            raise ValueError('Give the number of hands to keep')
        rows = parse_hand_list(pool if pool is not None else '', k, 'pasted list', limit=POOL_MAX)
        usable = [h for h, _ in rows if not blocked & set(h)]
        if not usable:
            raise ValueError('No hand in the pasted list can be dealt on this board')
        triples = omahaeval.board_triples(board)
        scored = sorted(((omahaeval.high_rank(h, board, triples), h) for h in usable), key=lambda x: (-x[0], sorted(x[1], reverse=True)))
        return _helper_result(game, board, [h for _, h in scored[:top]], len(usable), 'Best hands from the pasted list', len(scored) > top)
    raise ValueError('Choose "contains", "top", "nutblock" or "made"')


SUITNAMES = ('club', 'diamond', 'heart', 'spade')
