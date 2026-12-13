"""Faster pot shares for the built-in bots: the SAME number as the general code in table_agents.py, only sooner.

A bot's decision reads `pot_share` (Monte Carlo share of the pot against random hands). The general code asks PokerKit to evaluate every
sampled hand, which is exact and slow. The functions here draw exactly the same cards from the same random generator (the same
`rng.sample` calls on a population of the same size in the same order) and rank the hands with integer evaluators whose order and ties
agree with PokerKit's, so every returned share is identical to the last digit and every bot decision, stored digest and replay stays as it
was. tests/test_tourneyfield.py proves it by comparing the two over thousands of seeded spots for every game, and it also checks that the random
generator is left in the same state.

Where an evaluator is not available for a game (a designed game with another ranking, a draw game that limits the draw, a table size
the tables do not cover) `kinds_of` answers None and the caller keeps the general path.

Cards are the ints of `fasteval` (rank * 4 + suit, ranks 2..A = 0..12, suits c d h s = 0..3).
"""
from collections import Counter
from itertools import combinations, combinations_with_replacement

from pokerkit import Deck, EightOrBetterLowHand, OmahaEightOrBetterLowHand, OmahaHoldemHand, RegularLowHand, StandardHighHand

from . import drawmath, fasteval, mixed, omahaeval
from .variants import HoleOnlyHighHand

_PRIME = (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41)
_CODES = {}


def code(card):
    """A PokerKit card as the int fasteval ranks (cached)."""
    key = repr(card)
    value = _CODES.get(key)
    if value is None:
        value = _CODES[key] = fasteval.card(key)
    return value


_STANDARD = None


def standard_deck():
    """The codes of `Deck.STANDARD` in PokerKit's own order (the general code builds its population from that order)."""
    global _STANDARD
    if _STANDARD is None:
        _STANDARD = [code(c) for c in Deck.STANDARD]
    return _STANDARD


# ---------- five-card tables keyed by the product of one prime per rank ----------
_TABLES = None


def _tables():
    """({rank product: rank int of those five ranks without a flush}, {rank product: rank int of five distinct ranks all of one suit}),
    both built with `fasteval.rank_hand`, so they order and tie exactly as it does."""
    global _TABLES
    if _TABLES is None:
        plain, flush = {}, {}
        for ranks in combinations_with_replacement(range(13), 5):
            counts = Counter(ranks)
            if max(counts.values()) > 4:
                continue
            product = 1
            for r in ranks:
                product *= _PRIME[r]
            if len(counts) == 5:
                plain[product] = fasteval.rank_hand([r * 4 + i % 2 for i, r in enumerate(ranks)])        # two suits: never a flush
                flush[product] = fasteval.rank_hand([r * 4 for r in ranks])
            else:
                seen, cards = Counter(), []
                for r in ranks:
                    cards.append(r * 4 + seen[r])
                    seen[r] += 1
                plain[product] = fasteval.rank_hand(cards)
        _TABLES = (plain, flush)
    return _TABLES


_PAIRS = {n: tuple(combinations(range(n), 2)) for n in range(2, 8)}
_TRIPLES = tuple(combinations(range(5), 3))
_LOWBIT = []
for _c in range(52):
    _v = 0 if _c >> 2 == 12 else (_c >> 2) + 1
    _LOWBIT.append(1 << _v if _v <= 7 else 0)


def omaha_high_setup(board):
    """What a five-card board gives every hand dealt against it: the products of its ten triples and, when three or more of its cards
    share a suit, the triples of that suit. Compute it once per board."""
    primes = [_PRIME[c >> 2] for c in board]
    triples = [primes[i] * primes[j] * primes[k] for i, j, k in _TRIPLES]
    mono = None
    suits = [c & 3 for c in board]
    for s in range(4):
        if suits.count(s) >= 3:
            if mono is None:
                mono = {}
            mono[s] = [primes[i] * primes[j] * primes[k] for i, j, k in _TRIPLES if suits[i] == s and suits[j] == s and suits[k] == s]
    return triples, mono


def omaha_high(hole, setup):
    """`omahaeval.high_rank(hole, board)` for a five-card board, from `omaha_high_setup(board)`."""
    triples, mono = setup
    plain, flush = _tables()
    primes = [_PRIME[c >> 2] for c in hole]
    pairs = [primes[i] * primes[j] for i, j in _PAIRS[len(hole)]]
    best = max(map(plain.__getitem__, [a * t for a in pairs for t in triples]))
    if mono:
        for s, tl in mono.items():
            suited = [c for c in hole if c & 3 == s]
            if len(suited) >= 2:
                for a, b in combinations(suited, 2):
                    pa = _PRIME[a >> 2] * _PRIME[b >> 2]
                    for t in tl:
                        v = flush[pa * t]
                        if v > best:
                            best = v
    return best


def omaha_low_setup(board):
    return omahaeval.board_low_masks(board)


def omaha_low(hole, masks):
    """The score (bigger is better, like PokerKit's order) of the best eight-or-better low, or None when there is none."""
    lows = [_LOWBIT[c] for c in hole if _LOWBIT[c]]
    if len(lows) < 2 or not masks:
        return None
    best, seen = None, set()
    key = omahaeval._LOW_KEY
    for a, b in combinations(lows, 2):
        if a == b:
            continue
        h = a | b
        if h in seen:
            continue
        seen.add(h)
        for t in masks:
            if not h & t:
                k = key[h | t]
                if best is None or k < best:
                    best = k
    return None if best is None else -best


# ---------- which games have a fast evaluator ----------
def omaha_kinds(variant):
    """For a hold'em-style game other than Texas Hold'em: the kind of each share of its pot, or None when a share has no fast evaluator."""
    out = []
    for hand_type in variant.hand_types:
        if hand_type is OmahaHoldemHand and variant.hole_cards in (4, 5, 6) and variant.board_cards == 5:
            out.append("omaha_high")
        elif hand_type is OmahaEightOrBetterLowHand and variant.hole_cards in (4, 5, 6) and variant.board_cards == 5:
            out.append("omaha_low")
        elif hand_type is HoleOnlyHighHand and variant.hole_cards == 5:
            out.append("hole_high")
        else:
            return None
    return tuple(out) if out else None


def stud_kinds(variant):
    if variant.hole_cards != mixed.STUD_CARDS:
        return None
    out = []
    for hand_type in variant.hand_types:
        if hand_type is StandardHighHand:
            out.append("high")
        elif hand_type is RegularLowHand:
            out.append("low_a5")
        elif hand_type is EightOrBetterLowHand:
            out.append("low_8")
        else:
            return None
    return tuple(out) if out else None


def draw_kinds(variant):
    rules = getattr(variant, "rules", None)
    if rules is None or variant.key not in drawmath.GAMES or not (rules.max_draw == 0 or rules.max_draw >= rules.cards):
        return None
    try:
        names = tuple(mixed.ranking_of(h) for h in variant.hand_types)
    except StopIteration:
        return None
    if names != tuple(rules.rankings) or any(n not in drawmath.HAND_TYPES for n in names):
        return None
    return names


# ---------- seven-card lows (stud) ----------
_LOW_VALUE = [0 if c >> 2 == 12 else (c >> 2) + 1 for c in range(52)]            # ace 0, deuce 1 ... king 12
_CATEGORY = {(1, 1, 1, 1, 1): 0, (2, 1, 1, 1): 1, (2, 2, 1): 2, (3, 1, 1): 3, (3, 2): 4, (4, 1): 5}
_FIVE = {}
_SEVEN = {}


def _five_key(values):
    """Order key of five low values (smaller is better), as PokerKit's `RegularLowHand` orders five cards: no pair, then one pair, two pair,
    trips, a full house, quads; inside a category the group values from the largest group (then the highest value) down, lower is better.
    (tests/test_tourneyfield.py checks this order against PokerKit for every five-card hand.)"""
    counts = Counter(values)
    groups = sorted(counts.items(), key=lambda kv: (-kv[1], -kv[0]))
    digits = 0
    for value, _ in groups:
        digits = digits * 13 + value
    for _ in range(5 - len(groups)):                   # every category writes its groups in five digits so the category stays on top
        digits *= 13
    return _CATEGORY[tuple(sorted(counts.values(), reverse=True))] * 13 ** 5 + digits


def _best_five(values):
    """The smallest `_five_key` over the five-card subsets of seven low values (a sorted tuple), by brute force; cached."""
    hit = _SEVEN.get(values)
    if hit is None:
        hit = min(_five_key(sub) for sub in combinations(values, 5))
        _SEVEN[values] = hit
    return hit


def razz_score(cards):
    """Score (bigger is better) of the best ace-to-five low of seven cards (no qualifier, pairs count against the hand)."""
    values = [_LOW_VALUE[c] for c in cards]
    mask = 0
    for v in values:
        mask |= 1 << v
    if mask.bit_count() >= 5:                         # five different ranks: the lowest five make the best hand
        while mask.bit_count() > 5:
            mask &= ~(1 << (mask.bit_length() - 1))
        key = _FIVE.get(mask)
        if key is None:
            key = _FIVE[mask] = _five_key([v for v in range(13) if mask >> v & 1])
        return -key
    return -_best_five(tuple(sorted(values)))


_LOW8 = [None] * 256
for _m in range(256):
    if _m.bit_count() >= 5:
        _s = _m
        while _s.bit_count() > 5:
            _s &= ~(1 << (_s.bit_length() - 1))
        _LOW8[_m] = -omahaeval._LOW_KEY[_s]


def low8_score(cards):
    """Score (bigger is better) of the best eight-or-better low of seven cards, or None."""
    mask = 0
    for c in cards:
        mask |= _LOWBIT[c]
    return _LOW8[mask]


_SCORER = {"high": fasteval.rank_hand, "low_a5": razz_score, "low_8": low8_score}


# ---------- the shares ----------
def _combine(rows, total=0.0):
    """Add the share of one deal to `total`, term by term in the order the general code adds them (float sums depend on the order).
    `rows` are the players' scores per share of the pot (bigger is better, None where nothing qualifies), ours first. The Omaha code
    adds each term to the running total of all the samples, so it passes that in; stud and draw start every deal from 0.0 and add the
    deal's sum (`handmath._share`), so they pass nothing."""
    mine = rows[0]
    live = [i for i in range(len(mine)) if any(r[i] is not None for r in rows)]
    for i in live:
        if mine[i] is None:
            continue
        rivals = [r[i] for r in rows[1:] if r[i] is not None]
        best = max(rivals) if rivals else None
        if best is None or mine[i] > best:
            total += 1 / len(live)
        elif mine[i] == best:
            total += 1 / (1 + sum(r == best for r in rivals)) / len(live)
    return total


def omaha_share(variant, kinds, hole, board, rest, rng, samples, opponents):
    """`table_agents.pot_share` for the hold'em-style games with a board of five (Omaha and its kin, Dramaha's board half and hand half).
    `hole` and `board` are PokerKit cards, `rest` the cards left in the deck's own order."""
    need_board = variant.board_cards - len(board)
    size = variant.hole_cards
    opponents = max(1, min(opponents, (len(rest) - need_board) // size))
    codes = [code(c) for c in rest]
    mine_cards = [code(c) for c in hole]
    board_cards = [code(c) for c in board]
    take = size * opponents + need_board
    total = 0.0
    if kinds == ("omaha_high",):
        for _ in range(samples):
            draw = rng.sample(codes, take)
            setup = omaha_high_setup(board_cards + draw[size * opponents:])
            mine = omaha_high(mine_cards, setup)
            ties = 0
            for i in range(opponents):
                other = omaha_high(draw[i * size:(i + 1) * size], setup)
                if other > mine:
                    break
                if other == mine:
                    ties += 1
            else:
                total += 1 / (1 + ties)
        return total / samples
    for _ in range(samples):
        draw = rng.sample(codes, take)
        full = board_cards + draw[size * opponents:]
        setups = {}
        rows = []
        for who in range(opponents + 1):
            cards = mine_cards if who == 0 else draw[(who - 1) * size:who * size]
            row = []
            for kind in kinds:
                if kind == "omaha_high":
                    if "h" not in setups:
                        setups["h"] = omaha_high_setup(full)
                    row.append(omaha_high(cards, setups["h"]))
                elif kind == "omaha_low":
                    if "l" not in setups:
                        setups["l"] = omaha_low_setup(full)
                    row.append(omaha_low(cards, setups["l"]))
                else:
                    row.append(fasteval.rank_hand(cards))
            rows.append(row)
        total = _combine(rows, total)
    return total / samples


def stud_share(variant, kinds, hole, opponent_ups, dead, rng, samples):
    """`handmath.stud_share` with fast evaluators: the same cards from the same generator. Returns None when the unseen cards cannot cover the hands."""
    stud_cards = variant.hole_cards
    mine = [code(c) for c in hole]
    ups = [[code(c) for c in u] for u in opponent_ups]
    known = set(mine) | {c for u in ups for c in u} | {code(c) for c in dead}
    rest = [c for c in standard_deck() if c not in known]
    needs = [stud_cards - len(mine)] + [stud_cards - len(u) for u in ups]
    if sum(needs) > len(rest):
        return None
    scorers = [_SCORER[k] for k in kinds]
    total = 0.0
    n = sum(needs)
    if len(kinds) == 1:
        score = scorers[0]
        for _ in range(samples):
            draw = rng.sample(rest, n)
            me = score(mine + draw[:needs[0]])
            at, ties = needs[0], 0
            for i, u in enumerate(ups):
                other = score(u + draw[at:at + needs[i + 1]])
                at += needs[i + 1]
                if other > me:
                    break
                if other == me:
                    ties += 1
            else:
                total += 1 / (1 + ties) / 1
        return total / samples
    for _ in range(samples):
        draw = rng.sample(rest, n)
        rows = [[s(mine + draw[:needs[0]]) for s in scorers]]
        at = needs[0]
        for i, u in enumerate(ups):
            cards = u + draw[at:at + needs[i + 1]]
            rows.append([s(cards) for s in scorers])
            at += needs[i + 1]
        total += _combine(rows)
    return total / samples


def draw_share(variant, kinds, hole, rivals_cards, rest, left, rng, samples):
    """`table_agents.draw_pot_share` with integer cards: the other hands are random, everyone draws by the bots' rule to the end and the
    showdown is ranked with `drawmath`'s cached PokerKit ranks. `rivals_cards` is the number of cards in each live rival's hand."""
    game = variant.key
    mine = [code(c) for c in hole]
    pool0 = [code(c) for c in rest]
    key_of = drawmath.key_of
    total = 0.0
    for _ in range(samples):
        pool, thrown = rng.sample(pool0, len(pool0)), []

        def take():
            if not pool:                                       # the discards are shuffled back in, as in the real game
                pool.extend(rng.sample(thrown, len(thrown)))
                thrown.clear()
            return pool.pop()

        hands = [list(mine)] + [[take() for _ in range(n)] for n in rivals_cards]
        for round_left in range(left, 0, -1):
            outs = []
            for i, cards in enumerate(hands):
                out = drawmath.bots_discard(game, cards, round_left)
                outs.append(out)
                hands[i] = [c for c in cards if c not in out]
                thrown.extend(c for c in cards if c in out)
            for i, out in enumerate(outs):
                hands[i] = hands[i] + [take() for _ in out]
        rows = [[-key_of(name, cards) for name in kinds] for cards in hands]
        total += _combine(rows)
    return total / samples
