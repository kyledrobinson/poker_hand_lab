"""Range against range all-in equity for Hold'em.

What this is: equity arithmetic. Both ranges are all-in with no more betting, and the answer is the share of the
pot each side wins on average over every pair of hands that can be dealt (a pair never uses the same card twice,
and neither hand uses a board card) and every way the rest of the board can come. It is not a solver and says
nothing about what either side should do.

How the number is obtained depends on the board:
  river (5 cards)    exact: one board, a sorted sweep over hand ranks with a correction for shared cards
  turn (4 cards)     exact: every river card
  flop (3 cards)     exact over every turn and river when that is cheap enough; otherwise a seeded random sample
                     of turn-and-river pairs with the standard error reported
  no board           the shipped 169 x 169 class-versus-class table (data/preflop_equity.json); each cell of it
                     is itself a sampled estimate, and its standard error is reported as an upper bound

Everything is the standard library; hand ranks come from `fasteval`.
"""
import json
from functools import lru_cache
from itertools import combinations
from math import comb, isfinite, sqrt
from pathlib import Path
from random import Random
from time import perf_counter

from . import fasteval, ranges
from .ranges import CLASS_SET, CLASSES, combos_of

MAX_COMBOS = 400                # per side, after the board cards are removed (not applied to the no-board table)
TIME_LIMIT = 15.0               # seconds; past this a sampled result is returned as it stands
EXACT_WORK = 1_000_000          # flop: exact when runouts x (hands on both sides) is at most this (every range within the cap is)
MIN_SAMPLES = 100
DEAD_PREFLOP_SAMPLES = 4000    # no board and dead cards: the shipped table cannot remove a card, so up to this many seeded random five-card boards are dealt instead
DEAD_PREFLOP_WORK = 300_000    # ... and no more than this many hands are ranked (boards x hands on both sides), so a wide range gets fewer boards
DATA = Path(__file__).parent / 'data' / 'preflop_equity.json'
RANKS = '23456789TJQKA'
SUITS = 'cdhs'
CATEGORIES = ('High card', 'Pair', 'Two pair', 'Three of a kind', 'Straight', 'Flush', 'Full house',
              'Four of a kind', 'Straight flush')
STREETS = {0: 'preflop', 3: 'flop', 4: 'turn', 5: 'river'}


# --------------------------------------------------------------------------- inputs
def parse_board(board):
    """0, 3, 4 or 5 distinct cards, from a list or from text like 'Kh 8h 2c' (spaces, commas or run together)."""
    if board is None:
        return []
    if type(board) is str:
        text = board.replace(',', ' ').split()
        if len(text) == 1 and len(text[0]) % 2 == 0 and len(text[0]) > 2:
            text = [text[0][i:i + 2] for i in range(0, len(text[0]), 2)]
    elif type(board) is list:
        text = board
    else:
        raise ValueError('The board must be text like "Kh 8h 2c" or a list of cards')
    cards = []
    for t in text:
        if type(t) is not str or len(t) != 2 or t[0].upper() not in RANKS or t[1].lower() not in SUITS:
            raise ValueError(f'"{t}" is not a card (use a rank and a suit, like Kh or 9s)')
        cards.append(RANKS.index(t[0].upper()) * 4 + SUITS.index(t[1].lower()))
    seen = set()
    for c in cards:
        if c in seen:
            raise ValueError(f'The card {fasteval.card_name(c)} appears twice on the board')
        seen.add(c)
    if len(cards) not in STREETS:
        raise ValueError(f'The board needs 0, 3, 4 or 5 cards (got {len(cards)})')
    return cards


def clean_range(value, name):
    """Range text or {class: weight} -> {class: weight} with weights in (0, 1]."""
    if type(value) is str:
        return ranges.parse_range(value)
    if not isinstance(value, dict):
        raise ValueError(f'The {name} must be range text or a mapping of hand classes to weights')
    out = {}
    for key, weight in value.items():
        if key not in CLASS_SET:
            raise ValueError(f'"{key}" is not a hand class in the {name} (use AA, AKs or AKo)')
        if type(weight) is bool or not isinstance(weight, (int, float)) or not isfinite(weight) or not 0 <= weight <= 1:
            raise ValueError(f'The {name} weight for {key} must be a number from 0 to 1')
        if weight > 0:
            out[key] = float(weight)
    return out


def expand(rng, board):
    """Class ranges -> sorted list of (high card, low card, weight, class) with board cards removed."""
    blocked = set(board)
    found = []
    for name, weight in rng.items():
        for a, b in fasteval.class_combos(name):
            if a in blocked or b in blocked:
                continue
            if a < b:
                a, b = b, a
            found.append((a, b, weight, name))
    found.sort()
    return found


@lru_cache(maxsize=1)
def table():
    try:
        data = json.loads(DATA.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ValueError('The preflop equity table is missing. Run: python3 -m poker_lab.tools.build_preflop_equity') from None
    if data.get('classes') != CLASSES:
        raise ValueError('The preflop equity table does not match the hand classes.')
    return data


# --------------------------------------------------------------------------- the sweep
def _sweep(xs, ys):
    """For each hand in xs: (win, tie, compatible) as sums of opponent weights over the hands in ys it can meet.

    xs and ys are lists of (rank, high card, low card, weight); both are sorted by rank here. The sweep adds up the
    opponent weight below each rank together with its weight on each card, so a hand's win mass is
    below - (mass of weaker opponent hands holding either of its cards). Hands holding both of a hand's cards are the
    same two cards, which can only tie it, so the correction for ties adds that one back."""
    ys = sorted(ys)
    total = 0.0
    card_mass = [0.0] * 52
    same = {}
    for _, a, b, w in ys:
        total += w
        card_mass[a] += w
        card_mass[b] += w
        same[(a, b)] = w
    order = sorted(range(len(xs)), key=lambda i: xs[i][0])
    out = [None] * len(xs)
    low = 0.0
    low_cards = [0.0] * 52
    j, n = 0, len(ys)
    group_rank, group_total, group_cards = None, 0.0, None
    for i in order:
        rank, a, b, _ = xs[i]
        while j < n and ys[j][0] < rank:
            _, ya, yb, yw = ys[j]
            low += yw
            low_cards[ya] += yw
            low_cards[yb] += yw
            j += 1
        if group_rank != rank:
            group_rank, group_total, group_cards = rank, 0.0, [0.0] * 52
            k = j
            while k < n and ys[k][0] == rank:
                _, ya, yb, yw = ys[k]
                group_total += yw
                group_cards[ya] += yw
                group_cards[yb] += yw
                k += 1
        twin = same.get((a, b), 0.0)
        win = low - low_cards[a] - low_cards[b]
        tie = group_total - group_cards[a] - group_cards[b] + twin
        out[i] = (win, tie, total - card_mass[a] - card_mass[b] + twin)
    return out


class _Tally:
    """Weighted sums over the board runouts handled so far, by side and by class."""

    def __init__(self, classes_a, classes_b):
        self.num = [dict.fromkeys(classes_a, 0.0), dict.fromkeys(classes_b, 0.0)]
        self.den = [dict.fromkeys(classes_a, 0.0), dict.fromkeys(classes_b, 0.0)]
        self.win = self.tie = self.den_all = 0.0
        self.runs = []              # per runout: (side A's equity mass, compatible mass)

    def add(self, side, items, values):
        num, den = self.num[side], self.den[side]
        mass = share = win = tie = 0.0
        for (rank, a, b, w, name), (v_win, v_tie, compat) in zip(items, values):
            wc = w * compat
            e = w * (v_win + 0.5 * v_tie)
            num[name] += e
            den[name] += wc
            mass += wc
            share += e
            win += w * v_win
            tie += w * v_tie
        return mass, share, win, tie


def _evaluate(hands_a, hands_b, board, runouts, deadline, tally, hole_cards=None):
    """Add the runouts (each a tuple of extra board cards) to the tally; returns how many were handled."""
    done = 0
    for extra in runouts:
        if done and deadline is not None and perf_counter() > deadline:
            break
        full = board + list(extra)
        dead = set(extra)
        side = []
        for hands in (hands_a, hands_b):
            items = []
            for a, b, w, name in hands:
                if a in dead or b in dead:
                    continue
                items.append((fasteval.rank_hand(full + [a, b]), a, b, w, name))
            side.append(items)
        if not side[0] or not side[1]:
            tally.runs.append((0.0, 0.0))
            done += 1
            continue
        xs = [(r, a, b, w) for r, a, b, w, _ in side[0]]
        ys = [(r, a, b, w) for r, a, b, w, _ in side[1]]
        va, vb = _sweep(xs, ys), _sweep(ys, xs)
        mass, share, win, tie = tally.add(0, side[0], va)
        tally.add(1, side[1], vb)
        tally.den_all += mass
        tally.win += win
        tally.tie += tie
        tally.runs.append((share, mass))
        done += 1
    return done


def _standard_error(runs, population):
    """Standard error of the ratio estimate sum(share) / sum(mass) over `runs`, sampled from `population` runouts."""
    n = len(runs)
    total = sum(m for _, m in runs)
    if n < 2 or total <= 0:
        return 0.0
    ratio = sum(s for s, _ in runs) / total
    spread = sum((s - ratio * m) ** 2 for s, m in runs)
    fpc = max(0.0, 1.0 - n / population) if population else 1.0
    return sqrt(n / (n - 1) * spread * fpc) / total


# --------------------------------------------------------------------------- results
def _class_rows(hands, num, den, order):
    total = sum(w for _, _, w, _ in hands)
    weight, count = {}, {}
    for _, _, w, name in hands:
        weight[name] = weight.get(name, 0.0) + w
        count[name] = count.get(name, 0) + 1
    rows = []
    for name in order:
        if name in weight:
            rows.append({'name': name, 'combos': count[name], 'share': weight[name] / total,
                         'equity': num[name] / den[name] if den[name] > 0 else None})
    return rows


def _made_hands(hands, board):
    """Share of the range (by weight) in each made-hand category on this board; none before the flop."""
    if not board:
        return []
    total = sum(w for _, _, w, _ in hands)
    mass = [0.0] * len(CATEGORIES)
    for a, b, w, _ in hands:
        mass[fasteval.rank_hand(board + [a, b]) >> 20] += w
    return [{'key': i, 'name': CATEGORIES[i], 'share': m / total} for i, m in enumerate(mass) if m > 0]


def _pair_check(hands_a, hands_b):
    if not any(a != c and a != d and b != c and b != d for a, b, _, _ in hands_a for c, d, _, _ in hands_b):
        raise ValueError('No hand in one range can ever meet a hand in the other (card removal leaves no deals)')


def _clean_dead(dead, board, hero):
    """Dead cards (card ints or card text), distinct, none on the board and none in the hero's hand."""
    if not dead:
        return []
    out = []
    for c in dead:
        if type(c) is str:
            c = parse_board([c])[0]
        if type(c) is not int or type(c) is bool or not 0 <= c < 52 or c in out or c in board or (hero and c in hero):
            raise ValueError('A dead card must be a card that is not on the board, not in the hand and not listed twice')
        out.append(c)
    return out


def equity(range_a, range_b, board=None, seed=0, hero=None, combos_b=None, dead=None):
    """All-in equity of range A against range B on the board (0, 3, 4 or 5 cards); see the module notes.

    `hero` (two card ints, optional) makes side A that one exact hand instead of `range_a`, and removes its cards from
    range B. Before the flop the shipped class table has no suits, so the hand's class stands in for it.

    `combos_b` (a list of two-card int pairs, optional, with a board) keeps only those combinations of range B, so a range can be narrowed by suit as well as by class;
    `range_b` must still name their classes.

    `dead` (a list of cards, optional) are cards known to be out of the deck: they are in nobody's hand and cannot come on the board. With `dead` the hero's own
    cards are also left out of the runouts (they cannot come either), so two calls that differ only in which of three cards is the hero's hand and which is dead
    draw the very same runouts. With no board the shipped table cannot remove a card, so a dead card makes the no-board figure a seeded sample of
    DEAD_PREFLOP_SAMPLES random boards (labelled sampled, with its standard error)."""
    started = perf_counter()
    if type(seed) is not int or type(seed) is bool or not 0 <= seed < 2 ** 53:
        raise ValueError('seed must be a whole number from 0 to 2^53 - 1')
    cards = parse_board(board)
    if hero is not None:
        hero = sorted(hero, reverse=True)
        if len(hero) != 2 or hero[0] == hero[1] or set(hero) & set(cards):
            raise ValueError('The hand must be two different cards that are not on the board')
        range_a = {fasteval.hand_class(*hero): 1.0}
    rng_a, rng_b = clean_range(range_a, 'first range'), clean_range(range_b, 'second range')
    for rng, name in ((rng_a, 'first'), (rng_b, 'second')):
        if not rng:
            raise ValueError(f'The {name} range is empty. Pick some hands first.')
    dead_cards = _clean_dead(dead, cards, hero)
    if not cards and not dead_cards:
        return _preflop(rng_a, rng_b, started, seed)
    hands_a, hands_b = expand(rng_a, cards + dead_cards), expand(rng_b, cards + (hero or []) + dead_cards)
    if combos_b is not None and (cards or dead_cards):
        keep = {(max(a, b), min(a, b)) for a, b in combos_b}
        hands_b = [h for h in hands_b if (h[0], h[1]) in keep]
    if hero is not None:
        hands_a = [(hero[0], hero[1], 1.0, fasteval.hand_class(*hero))]
    for hands, name in ((hands_a, 'first'), (hands_b, 'second')):
        if not hands:
            raise ValueError(f'The {name} range has no hands left once the board cards are removed.')
        if len(hands) > MAX_COMBOS:
            raise ValueError(f'The {name} range has {len(hands)} hands after removing the board; the limit is {MAX_COMBOS}. '
                             'Narrow it (for example, drop the weakest hands).')
    _pair_check(hands_a, hands_b)
    deadline = started + TIME_LIMIT
    rest = [c for c in range(52) if c not in cards and c not in dead_cards and not (dead_cards and hero and c in hero)]
    n = len(cards)
    size = len(hands_a) + len(hands_b)
    if n == 0:
        population = comb(len(rest), 5)
        rnd = Random(seed)
        runouts = [tuple(rnd.sample(rest, 5)) for _ in range(min(DEAD_PREFLOP_SAMPLES, max(MIN_SAMPLES, DEAD_PREFLOP_WORK // size)))]
    elif n == 5:
        runouts, population = [()], 1
    elif n == 4:
        runouts = [(c,) for c in rest]
        population = len(runouts)
    else:
        runouts = list(combinations(rest, 2))
        population = len(runouts)
        Random(seed).shuffle(runouts)
        if population * size > EXACT_WORK:
            runouts = runouts[:max(MIN_SAMPLES, EXACT_WORK // size)]
    tally = _Tally([h[3] for h in hands_a], [h[3] for h in hands_b])
    done = _evaluate(hands_a, hands_b, cards, runouts, deadline, tally)
    if tally.den_all <= 0:
        raise ValueError('No hand in one range can meet a hand in the other on any board (card removal leaves no deals)')
    exact = done == population
    share = sum(s for s, _ in tally.runs) / tally.den_all
    se = 0.0 if exact else _standard_error(tally.runs, population)
    win_a, tie = tally.win / tally.den_all, tally.tie / tally.den_all
    order = [name for name in CLASSES]
    stopped = 'time' if (not exact and done < len(runouts)) else None
    if exact:
        how = {5: 'Exact: the one river board, every pair of hands counted.',
               4: 'Exact: every river card, every pair of hands counted.',
               3: 'Exact: every turn and river card, every pair of hands counted.'}[n]
    elif n == 0:
        how = (f'Sampled: {done:,} of the {population:,} possible five-card boards, drawn at random. '
               f'The standard error is {se * 100:.2f} percentage points, so the true figure is very likely within '
               f'about {2 * se * 100:.1f} points of this.')
        if stopped:
            how += f' It stopped at the {TIME_LIMIT:g} s time limit.'
    else:
        how = (f'Sampled: {done:,} of the {population:,} possible turn and river pairs, drawn at random. '
               f'The standard error is {se * 100:.2f} percentage points, so the true figure is very likely within '
               f'about {2 * se * 100:.1f} points of this.')
        if stopped:
            how += f' It stopped at the {TIME_LIMIT:g} s time limit.'
    return {
        'street': STREETS[n], 'board': [fasteval.card_name(c) for c in cards],
        'equity': {'a': share, 'b': 1 - share}, 'win': {'a': win_a, 'b': 1 - win_a - tie, 'tie': tie},
        'method': 'exact' if exact else 'sampled', 'exact': exact, 'samples': done, 'population': population,
        'se': se, 'stopped': stopped, 'note': how,
        'combos': {'a': len(hands_a), 'b': len(hands_b)},
        'classes': {'a': _class_rows(hands_a, tally.num[0], tally.den[0], order),
                    'b': _class_rows(hands_b, tally.num[1], tally.den[1], order)},
        'made': {'a': _made_hands(hands_a, cards), 'b': _made_hands(hands_b, cards)},
        'seed': seed, 'dead': [fasteval.card_name(c) for c in dead_cards], 'seconds': round(perf_counter() - started, 3),
    }


def _preflop(rng_a, rng_b, started, seed):
    data = table()
    index = {name: i for i, name in enumerate(CLASSES)}
    eq, wt = data['equity'], data['weights']
    max_se = data['meta']['max_se']
    total = share = 0.0
    num = [dict.fromkeys(rng_a, 0.0), dict.fromkeys(rng_b, 0.0)]
    den = [dict.fromkeys(rng_a, 0.0), dict.fromkeys(rng_b, 0.0)]
    for a, wa in rng_a.items():
        row_e, row_w = eq[index[a]], wt[index[a]]
        for b, wb in rng_b.items():
            j = index[b]
            p = wa * wb * row_w[j]
            if p <= 0:
                continue
            total += p
            share += p * row_e[j]
            num[0][a] += wb * row_w[j] * row_e[j]
            den[0][a] += wb * row_w[j]
            num[1][b] += wa * row_w[j] * (1 - row_e[j])
            den[1][b] += wa * row_w[j]
    if total <= 0:
        raise ValueError('No hand in one range can ever meet a hand in the other')
    rows = []
    for side, rng in enumerate((rng_a, rng_b)):
        weight = sum(w * combos_of(n) for n, w in rng.items())
        rows.append([{'name': n, 'combos': combos_of(n), 'share': w * combos_of(n) / weight,
                      'equity': num[side][n] / den[side][n] if den[side][n] > 0 else None}
                     for n, w in ((n, rng[n]) for n in CLASSES if n in rng)])
    share /= total
    return {
        'street': 'preflop', 'board': [], 'equity': {'a': share, 'b': 1 - share},
        'win': None, 'method': 'table', 'exact': False, 'samples': None, 'population': None,
        'se': max_se, 'stopped': None,
        'note': ('From the shipped table of every starting hand against every other, each entry worked out by '
                 f'dealing random boards. No single entry is off by more than about {2 * max_se * 100:.1f} points, '
                 'and a range is usually closer than that. The win and tie split is not kept in the table.'),
        'combos': {'a': sum(combos_of(n) for n in rng_a), 'b': sum(combos_of(n) for n in rng_b)},
        'classes': {'a': rows[0], 'b': rows[1]}, 'made': {'a': [], 'b': []},
        'seed': seed, 'seconds': round(perf_counter() - started, 3),
    }
