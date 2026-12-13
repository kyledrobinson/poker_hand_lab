"""Heads-up Hold'em river solver: vector-form CFR+ on one spot.

What this solves: one river, for the two ranges given, with the bet and raise sizes given. Nothing else.
It is not a solution of Hold'em, and the ranges are assumptions the caller supplies. The result always
carries the exploitability it reached (how much a perfect opponent could win from the reported strategy,
in chips and as a share of the pot), so how close it is can be read, not assumed.

Players: 0 is out of position (acts first), 1 is in position. Utilities are chips collected from the final
pot (the starting pot included) minus the chips put in on the river, so the two players' values add up to
the starting pot. Everything is the standard library; the hand ranks come from `fasteval`.
"""
from math import isfinite
from time import perf_counter

from . import fasteval

RANKS = '23456789TJQKA'
SUITS = 'cdhs'
MAX_COMBOS = 250
MAX_NODES = 60
TIME_LIMIT = 20.0
TARGET = 0.005                    # exploitability as a fraction of the pot
DEFAULT_BETS = (0.33, 0.75)
DEFAULT_RAISES = (1.0,)
SIZE_RANGE = (0.05, 5.0)
POT_LIMIT = 1e7


# --------------------------------------------------------------------------- cards and ranges
def card_index(text):
    if type(text) is not str or len(text) != 2 or text[0].upper() not in RANKS or text[1].lower() not in SUITS:
        raise ValueError(f'"{text}" is not a card (use a rank and a suit, like Kh or 9s)')
    return RANKS.index(text[0].upper()) * 4 + SUITS.index(text[1].lower())


def card_name(index):
    return RANKS[index // 4] + SUITS[index % 4]


def parse_board(board):
    """Five distinct cards from a list or from text like 'Kh 8h 2c 5d 9s' (spaces, commas or run together)."""
    if type(board) is str:
        text = board.replace(',', ' ').split()
        if len(text) == 1 and len(text[0]) == 10:
            text = [text[0][i:i + 2] for i in range(0, 10, 2)]
    elif type(board) is list:
        text = board
    else:
        raise ValueError('The board must be five cards')
    if len(text) != 5:
        raise ValueError(f'The river board needs exactly 5 cards (got {len(text)})')
    cards = [card_index(t) for t in text]
    if len(set(cards)) != 5:
        seen, dup = set(), None
        for c in cards:
            if c in seen:
                dup = card_name(c)
            seen.add(c)
        raise ValueError(f'The card {dup} appears twice on the board')
    return cards


def _class_combos(key):
    """Concrete (card, card) pairs for 'AA', 'AKs', 'AKo' or 'AK' (both); None when it is not a class."""
    if type(key) is not str or len(key) not in (2, 3):
        return None
    r1, r2 = key[0].upper(), key[1].upper()
    if r1 not in RANKS or r2 not in RANKS:
        return None
    suffix = key[2:].lower()
    a, b = RANKS.index(r1), RANKS.index(r2)
    if a == b:
        if suffix:
            return None
        return [(a * 4 + s, a * 4 + t) for s in range(4) for t in range(s + 1, 4)]
    if suffix not in ('', 's', 'o'):
        return None
    hi, lo = max(a, b), min(a, b)
    out = []
    for s in range(4):
        for t in range(4):
            if (s == t and suffix != 'o') or (s != t and suffix != 's'):
                out.append((hi * 4 + s, lo * 4 + t))
    return out


def expand_range(rng, board, name='range'):
    """{class or combo: weight 0..1} -> list of (card_a, card_b, weight, label) with board cards removed."""
    if not isinstance(rng, dict):
        raise ValueError(f'The {name} must be a mapping of hands to weights')
    blocked = set(board)
    found = {}
    for pass_combo in (False, True):          # classes first, explicit combos override them
        for key, weight in rng.items():
            if type(weight) is bool or not isinstance(weight, (int, float)) or not isfinite(weight) or not 0 <= weight <= 1:
                raise ValueError(f'The {name} weight for {key} must be a number from 0 to 1')
            if type(key) is str and len(key) == 4:
                if not pass_combo:
                    continue
                a, b = card_index(key[:2]), card_index(key[2:])
                if a == b:
                    raise ValueError(f'"{key}" uses the same card twice')
                pairs = [(a, b)]
            else:
                if pass_combo:
                    continue
                pairs = _class_combos(key)
                if pairs is None:
                    raise ValueError(f'"{key}" is not a hand in the {name} (use AA, AKs, AKo or a combo like AhKd)')
            for a, b in pairs:
                if a in blocked or b in blocked:
                    continue
                if a < b:
                    a, b = b, a
                found[(a, b)] = float(weight)
    combos = [(a, b, w, card_name(a) + card_name(b)) for (a, b), w in sorted(found.items()) if w > 0]
    return combos


def class_name(a, b):
    """'AKs', 'AKo' or 'AA' for two card indices."""
    ra, rb = a // 4, b // 4
    if ra == rb:
        return RANKS[ra] * 2
    if ra < rb:
        ra, rb, a, b = rb, ra, b, a
    return RANKS[ra] + RANKS[rb] + ('s' if a % 4 == b % 4 else 'o')


# --------------------------------------------------------------------------- betting tree
class Node:
    __slots__ = ('kind', 'player', 'c', 'actions', 'children', 'id', 'regret', 'ssum', 'path', 'pot_now')

    def __init__(self, kind, player=None, c=None):
        self.kind, self.player, self.c = kind, player, c     # kind: 'd' decision, 'fold', 'show'
        self.actions, self.children, self.id, self.path, self.pot_now = [], [], -1, '', 0


def _amount(x):
    x = round(float(x), 2)
    return int(x) if x == int(x) else x


class Tree:
    max_nodes = MAX_NODES          # a subclass may raise or lower the decision-point limit
    pot_limit = False              # a subclass (Omaha) sets this: no bet above the pot, all-in only when within the limit

    def __init__(self, pot, stack, bet_sizes, bet_allin, raise_sizes, raise_allin, max_raises, start=None):
        """`start` (a re-solve) begins the betting part-way through the round: {'c': [chips put in so far by each player this
        street], 'player': who acts, 'used': [raises made so far by each]}. `pot` and `stack` stay what they were at the start of
        the street; None is the ordinary tree from the first action."""
        self.pot, self.stack = pot, stack
        self.bets, self.bet_allin = bet_sizes, bet_allin
        self.raises, self.raise_allin, self.max_raises = raise_sizes, raise_allin, max_raises
        self.decisions, self.terminals = [], 0
        self.start = start
        if start is None:
            self.root = self.build((0.0, 0.0), 0, (0, 0), '')
        else:
            self.root = self.build((float(start['c'][0]), float(start['c'][1])), int(start['player']),
                                   (int(start['used'][0]), int(start['used'][1])), '')

    def build(self, c, player, used, path):
        if len(self.decisions) > self.max_nodes:
            return None
        node = Node('d', player, c)
        node.path, node.pot_now = path, self.pot + c[0] + c[1]
        node.id = len(self.decisions)
        self.decisions.append(node)
        other = 1 - player
        remaining = self.stack - c[player]
        facing = c[other] - c[player]
        pot, options = self.pot, []             # options: (label dict, child builder)
        if facing <= 0:
            options.append(({'type': 'check', 'label': 'Check', 'amount': 0, 'to': c[player], 'allin': False}, 'check'))
            totals = {}
            for frac in self.bets:
                amt = max(1.0, round(frac * (pot + c[0] + c[1])))
                totals[min(amt, remaining)] = frac
            if self.bet_allin and (not self.pot_limit or remaining <= pot + c[0] + c[1]):
                totals[remaining] = None
            for amt in sorted(totals):
                allin = amt >= remaining
                pct = amt / (pot + c[0] + c[1]) * 100
                label = f'All-in {_amount(amt)}' if allin else f'Bet {_amount(amt)}'
                options.append(({'type': 'bet', 'label': label, 'amount': _amount(amt), 'to': _amount(c[player] + amt),
                                 'pct': round(pct, 1), 'allin': allin}, ('bet', amt)))
        else:
            options.append(({'type': 'fold', 'label': 'Fold', 'amount': 0, 'to': c[player], 'allin': False}, 'fold'))
            call = min(facing, remaining)
            options.append(({'type': 'call', 'label': f'Call {_amount(call)}', 'amount': _amount(call),
                             'to': _amount(c[player] + call), 'allin': call >= remaining}, ('call', call)))
            if used[player] < self.max_raises and remaining > facing:
                totals = {}
                after_call = pot + c[0] + c[1] + facing
                for frac in self.raises:
                    inc = max(1.0, facing, round(frac * after_call))
                    totals[min(facing + inc, remaining)] = frac
                if self.raise_allin and (not self.pot_limit or remaining <= facing + after_call):
                    totals[remaining] = None
                for amt in sorted(totals):
                    if amt <= facing:
                        continue
                    allin = amt >= remaining
                    label = f'All-in {_amount(c[player] + amt)}' if allin else f'Raise to {_amount(c[player] + amt)}'
                    options.append(({'type': 'raise', 'label': label, 'amount': _amount(amt), 'to': _amount(c[player] + amt),
                                     'pct': round((amt - facing) / after_call * 100, 1), 'allin': allin}, ('raise', amt)))
        for action, how in options:
            node.actions.append(action)
            if how == 'check':
                if player == 1:
                    child = self.terminal('show', c, path + 'x')
                else:
                    child = self.build(c, 1, used, path + 'x')
            elif how == 'fold':
                child = self.terminal('fold', c, path + 'f', folder=player)
            else:
                kind, amt = how
                nc = (c[0] + amt, c[1]) if player == 0 else (c[0], c[1] + amt)
                if kind == 'call':
                    child = self.terminal('show', nc, path + 'c')
                else:
                    nused = used if kind == 'bet' else ((used[0] + 1, used[1]) if player == 0 else (used[0], used[1] + 1))
                    child = self.build(nc, other, nused, path + ('b' if kind == 'bet' else 'r'))
            if child is None:
                return None
            node.children.append(child)
        return node

    def terminal(self, kind, c, path, folder=None):
        node = Node(kind, folder, c)
        node.path = path
        self.terminals += 1
        return node


# --------------------------------------------------------------------------- solver
class RiverSolver:
    def __init__(self, tree, hands, board):
        self.tree = tree
        self.board = board
        self.pot = tree.pot
        self.hands = hands                      # per player: list of (a, b, weight, label)
        self.n = [len(h) for h in hands]
        self.ca = [[h[0] for h in hs] for hs in hands]
        self.cb = [[h[1] for h in hs] for hs in hands]
        self.w = [[h[2] for h in hs] for hs in hands]
        position = [{(h[0], h[1]): i for i, h in enumerate(hs)} for hs in hands]
        # index of the identical combo in the opponent's list (or n_opp, a slot that always holds 0)
        self.same = [[position[1 - p].get((h[0], h[1]), self.n[1 - p]) for h in hands[p]] for p in (0, 1)]
        ranks = [[fasteval.rank_hand(board + [h[0], h[1]]) for h in hs] for hs in hands]
        self.ranks = ranks
        self.groups = []
        for p in (0, 1):
            self.groups.append(self._groups(p))
        for node in tree.decisions:
            k, n = len(node.actions), self.n[node.player]
            node.regret = [[0.0] * n for _ in range(k)]
            node.ssum = [[0.0] * n for _ in range(k)]
        self.iterations = 0
        self.locks = {}                         # node id -> (hand indices, probabilities[action][position]); see locks.py
        self.compat = [self._compat(p, self.w[1 - p]) for p in (0, 1)]
        self.total = sum(w * c for w, c in zip(self.w[0], self.compat[0]))
        if self.total <= 0:
            raise ValueError('No hand in one range can ever meet a hand in the other (card removal leaves no deals)')

    def _groups(self, p):
        """Equal-rank groups in ascending order: (opponent indices, own indices), strongest last."""
        q = 1 - p
        buckets = {}
        for j, r in enumerate(self.ranks[q]):
            buckets.setdefault(r, ([], []))[0].append(j)
        for i, r in enumerate(self.ranks[p]):
            buckets.setdefault(r, ([], []))[1].append(i)
        return [(tuple(v[0]), tuple(v[1])) for _, v in sorted(buckets.items())]

    # ---- terminal values for traverser p given the opponent's reach vector r
    def _compat(self, p, r):
        q = 1 - p
        rc = [0.0] * 52
        for a, b, v in zip(self.ca[q], self.cb[q], r):
            rc[a] += v
            rc[b] += v
        total = sum(r)
        rr = r + [0.0]
        return [total - rc[a] - rc[b] + rr[s] for a, b, s in zip(self.ca[p], self.cb[p], self.same[p])]

    def _showdown(self, p, r, c):
        q = 1 - p
        ca, cb, same, qa, qb = self.ca[p], self.cb[p], self.same[p], self.ca[q], self.cb[q]
        rr = r + [0.0]
        low, lc = 0.0, [0.0] * 52
        share = [0.0] * self.n[p]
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
        compat = self._compat(p, r)
        scale = self.pot + 2 * c
        return [s * scale - c * k for s, k in zip(share, compat)]

    def _terminal(self, node, p, r):
        if node.kind == 'show':
            return self._showdown(p, r, node.c[0])
        compat = self._compat(p, r)
        paid = node.c[node.player]
        if node.player == p:
            return [-paid * k for k in compat]
        mult = self.pot + paid
        return [mult * k for k in compat]

    # ---- strategies
    @staticmethod
    def _sigma(regret, n):
        k = len(regret)
        tot = list(map(sum, zip(*regret)))
        uniform = 1.0 / k
        return [[x / t if t > 0.0 else uniform for x, t in zip(row, tot)] for row in regret]

    @staticmethod
    def _average(ssum):
        k = len(ssum)
        tot = list(map(sum, zip(*ssum)))
        uniform = 1.0 / k
        return [[x / t if t > 0.0 else uniform for x, t in zip(row, tot)] for row in ssum]

    def set_locks(self, compiled):
        """Fix the strategy of some (node, hand) entries (see locks.py): never updated, used as current and average strategy."""
        self.locks = dict(compiled or {})

    @staticmethod
    def _fix(sigma, lock):
        """`sigma` (rows per action) with the locked hands' probabilities written in (in place)."""
        idx, probs = lock
        for row, pr in zip(sigma, probs):
            for i, x in zip(idx, pr):
                row[i] = x
        return sigma

    # ---- one CFR+ pass for player p
    def _walk(self, node, p, opp, own, weight):
        if node.kind != 'd':
            return self._terminal(node, p, opp)
        n = self.n[node.player]
        sigma = self._sigma(node.regret, n)
        lock = self.locks.get(node.id)
        if lock is not None:
            self._fix(sigma, lock)
        if node.player == p:
            vals = []
            ssum = node.ssum
            for a, child in enumerate(node.children):
                sg = sigma[a]
                nxt = [x * s for x, s in zip(own, sg)]
                row = ssum[a]
                ssum[a] = [t + weight * x for t, x in zip(row, nxt)]
                vals.append(self._walk(child, p, opp, nxt, weight))   # always walk: the average must count even where the opponent has no reach
            parts = [[s * v for s, v in zip(sg, va)] for sg, va in zip(sigma, vals)]
            value = list(map(sum, zip(*parts)))
            regret = node.regret
            for a in range(len(vals)):
                regret[a] = [max(0.0, g + v - m) for g, v, m in zip(regret[a], vals[a], value)]
                if lock is not None:                       # a locked hand never learns: its regrets stay 0
                    row = regret[a]
                    for i in lock[0]:
                        row[i] = 0.0
            return value
        total = None
        for a, child in enumerate(node.children):
            nxt = [x * s for x, s in zip(opp, sigma[a])]
            v = self._walk(child, p, nxt, own, weight)
            total = v if total is None else [x + y for x, y in zip(total, v)]
        return total if total is not None else [0.0] * self.n[p]

    def iterate(self, count=1):
        for _ in range(count):
            self.iterations += 1
            for p in (0, 1):
                self._walk(self.tree.root, p, list(self.w[1 - p]), [1.0] * self.n[p], float(self.iterations))

    # ---- evaluation under the average strategy
    def average_strategies(self):
        out = {node.id: self._average(node.ssum) for node in self.tree.decisions}
        for nid, lock in self.locks.items():
            self._fix(out[nid], lock)
        return out

    def _eval(self, p, avg, best, record=None):
        """Value vectors of traverser p. best=True: p plays a best response; else p follows `avg` too."""
        def walk(node, opp, own):
            if node.kind != 'd':
                return self._terminal(node, p, opp)
            n = self.n[node.player]
            sigma = avg[node.id]
            if node.player == p:
                vals = []
                anyopp = any(opp)
                for a, child in enumerate(node.children):
                    nxt = own if best else [x * s for x, s in zip(own, sigma[a])]
                    vals.append(walk(child, opp, nxt) if anyopp else [0.0] * n)
                if best:
                    value = [max(col) for col in zip(*vals)]
                    lock = self.locks.get(node.id)
                    if lock is not None:                    # best reply that still honours the lock: locked hands follow it
                        follow = list(map(sum, zip(*[[s * v for s, v in zip(sg, va)] for sg, va in zip(sigma, vals)])))
                        for i in lock[0]:
                            value[i] = follow[i]
                else:
                    value = list(map(sum, zip(*[[s * v for s, v in zip(sg, va)] for sg, va in zip(sigma, vals)])))
                if record is not None:
                    record[node.id] = (own, self._compat(p, opp), vals, value)
                return value
            total = [0.0] * self.n[p]
            for a, child in enumerate(node.children):
                nxt = [x * s for x, s in zip(opp, sigma[a])]
                if not any(nxt):
                    continue
                total = [x + y for x, y in zip(total, walk(child, nxt, own))]
            return total

        return walk(self.tree.root, list(self.w[1 - p]), list(self.w[p]) if not best else [1.0] * self.n[p])

    def _scalar(self, p, vec):
        return sum(w * v for w, v in zip(self.w[p], vec)) / self.total

    def quick_exploitability(self, avg=None):
        """Used to decide when to stop: values add up to the pot, so two best responses are enough."""
        avg = avg or self.average_strategies()
        best = [self._scalar(p, self._eval(p, avg, True)) for p in (0, 1)]
        return max(0.0, (best[0] + best[1] - self.pot) / 2)

    def exploitability(self, avg=None):
        avg = avg or self.average_strategies()
        values = [self._scalar(p, self._eval(p, avg, False)) for p in (0, 1)]
        best = [self._scalar(p, self._eval(p, avg, True)) for p in (0, 1)]
        gains = [max(0.0, best[p] - values[p]) for p in (0, 1)]
        return (gains[0] + gains[1]) / 2, values, best, gains


def _check_sizes(name, sizes, limit):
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


def _run(board, pot, stack, oop, ip, bet_sizes=DEFAULT_BETS, bet_allin=False, raise_sizes=DEFAULT_RAISES,
         raise_allin=True, max_raises=1, target=TARGET, time_limit=TIME_LIMIT, max_iterations=None):
    """Validate, build the tree and iterate. Returns (solver, details); `solve` turns that into JSON."""
    started = perf_counter()
    board = parse_board(board)
    pot = _number(pot, 'The pot', 0.01, POT_LIMIT)
    stack = _number(stack, 'The effective stack', 0.01, POT_LIMIT)
    if type(max_raises) is not int or not 0 <= max_raises <= 3:
        raise ValueError('Max raises must be a whole number from 0 to 3')
    if type(bet_allin) is not bool or type(raise_allin) is not bool:
        raise ValueError('The all-in options must be true or false')
    bets = _check_sizes('Bet sizes', bet_sizes, 3)
    raises = _check_sizes('Raise sizes', raise_sizes, 2) if max_raises else []
    if not bets and not bet_allin:
        raise ValueError('Choose at least one bet size')
    if not (isinstance(target, (int, float)) and 0 < target <= 1) or not (isinstance(time_limit, (int, float)) and 0 < time_limit <= 60):
        raise ValueError('Bad stopping rule')
    if max_iterations is not None and (type(max_iterations) is not int or not 1 <= max_iterations <= 100000):
        raise ValueError('max_iterations must be a whole number from 1 to 100000')
    hands = []
    for name, rng in (('out-of-position range', oop), ('in-position range', ip)):
        combos = expand_range(rng, board, name)
        if not combos:
            raise ValueError(f'The {name} has no hands left once the board cards are removed')
        if len(combos) > MAX_COMBOS:
            raise ValueError(f'The {name} has {len(combos)} hands after removing the board; the limit is {MAX_COMBOS}. '
                             'Narrow the range (for example, drop the weakest hands).')
        hands.append(combos)
    tree = Tree(pot, stack, bets, bet_allin, raises, raise_allin and bool(max_raises), max_raises)
    if tree.root is None:
        raise ValueError(f'That betting tree has more than {MAX_NODES} decision points. '
                         'Use fewer bet sizes, remove the raise, or turn off all-in.')
    solver = RiverSolver(tree, hands, board)
    stopped = 'time'
    deadline = started + time_limit
    per_iteration = 0.0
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
        # leave room for the final exact best-response pass (about two iterations of work)
        if perf_counter() + 3 * per_iteration > deadline:
            break
    details = {'board': board, 'started': started, 'stopped': stopped, 'bets': bets, 'bet_allin': bet_allin,
               'raises': raises, 'raise_allin': raise_allin and bool(max_raises), 'max_raises': max_raises}
    return solver, details


def solve(board, pot, stack, oop, ip, **options):
    """Solve this river for these two ranges and these bet sizes. Returns a JSON-ready dict.

    options: bet_sizes, bet_allin, raise_sizes, raise_allin, max_raises, target (fraction of pot),
    time_limit (seconds), max_iterations. The result is deterministic for a given number of iterations."""
    solver, d = _run(board, pot, stack, oop, ip, **options)
    avg = solver.average_strategies()
    expl, values, best, gains = solver.exploitability(avg)
    seconds = perf_counter() - d['started']
    return _report(solver, solver.tree, d['board'], avg, expl, values, best, gains, d['stopped'], seconds,
                   d['bets'], d['bet_allin'], d['raises'], d['raise_allin'], d['max_raises'])


def _report(solver, tree, board, avg, expl, values, best, gains, stopped, seconds, bets, bet_allin, raises,
            raise_allin, max_raises):
    pot = tree.pot
    records = {}
    for p in (0, 1):
        solver._eval(p, avg, False, records.setdefault(p, {}))
    nodes = []
    for node in tree.decisions:
        p = node.player
        if node.id not in records[p]:
            nodes.append({'id': node.id, 'player': p, 'path': node.path, 'pot': _amount(node.pot_now),
                          'committed': [_amount(node.c[0]), _amount(node.c[1])], 'actions': node.actions,
                          'children': [{'node': c.id} if c.kind == 'd' else {'end': 'fold' if c.kind == 'fold' else 'showdown'}
                                       for c in node.children], 'reach': 0.0, 'freq': None})
            continue
        own, compat, vals, value = records[p][node.id]
        weight = [o * c for o, c in zip(own, compat)]
        mass = sum(weight)
        reach = mass / solver.total
        sigma = avg[node.id]
        entry = {'id': node.id, 'player': p, 'path': node.path, 'pot': _amount(node.pot_now),
                 'committed': [_amount(node.c[0]), _amount(node.c[1])],
                 'actions': node.actions, 'children': [], 'reach': round(reach, 6)}
        for action, child in zip(node.actions, node.children):
            entry['children'].append({'node': child.id} if child.kind == 'd' else
                                     {'end': 'fold' if child.kind == 'fold' else 'showdown'})
        k = len(node.actions)
        if mass > 1e-12:
            entry['freq'] = [round(sum(w * s for w, s in zip(weight, sigma[a])) / mass, 5) for a in range(k)]
            paid = node.c[p]
            comp = [c if c > 1e-12 else 1.0 for c in compat]
            entry['strategy'] = [[round(sigma[a][i], 3) for a in range(k)] for i in range(solver.n[p])]
            entry['action_ev'] = [[round(vals[a][i] / comp[i] + paid, 2) for a in range(k)] for i in range(solver.n[p])]
            entry['ev'] = [round(value[i] / comp[i] + paid, 2) for i in range(solver.n[p])]
            entry['weight'] = [round(x / mass, 6) for x in weight]
        else:
            entry['freq'] = None
        nodes.append(entry)
    return {
        'board': [card_name(c) for c in board], 'pot': pot, 'stack': tree.stack,
        'sizes': {'bets': bets, 'bet_allin': bet_allin, 'raises': raises, 'raise_allin': raise_allin, 'max_raises': max_raises},
        'players': ['Out of position', 'In position'],
        'hands': [[h[3] for h in hs] for hs in solver.hands],
        'classes': [[class_name(h[0], h[1]) for h in hs] for hs in solver.hands],
        'input_weights': solver.w,
        'nodes': nodes,
        'values': {'oop': round(values[0], 4), 'ip': round(values[1], 4)},
        'best_response': {'oop': round(best[0], 4), 'ip': round(best[1], 4)},
        'gains': {'oop': round(gains[0], 4), 'ip': round(gains[1], 4)},
        'exploitability': {'chips': round(expl, 5), 'pct_pot': round(expl / pot * 100, 4)},
        'iterations': solver.iterations, 'seconds': round(seconds, 3), 'stopped': stopped,
        'combos': {'oop': solver.n[0], 'ip': solver.n[1]},
        'tree': {'decision_nodes': len(tree.decisions), 'terminals': tree.terminals},
        'note': 'Solved for these two ranges and these bet sizes on this board. It is not a solution of Hold\'em.',
    }
