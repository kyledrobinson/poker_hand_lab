"""Open-Face Chinese Pineapple, heads-up (docs/OFC_SPEC.md): the rules engine, the scoring and a small session class. No betting, no pot: points per hand.

Rules as implemented (the Games and rules page says the same words):
  * Two players, one 52-card deck, the button alternates. Rows: top 3 cards, middle 5, bottom 5.
  * Deal: five cards first, all placed face up. Then four draws of three cards: place two, discard one face down. The player out of position (not the button) acts first
    in every round. Placed cards cannot be moved once the round is confirmed.
  * A hand is valid when bottom >= middle >= top by poker ranking. The top row is a three-card hand (high card, pair or trips only). An invalid hand is a foul.
  * Scoring (the 1-6 method): one point for each row won (a tied row scores nothing), plus three more for winning all three (a scoop makes 6). Royalties go to the
    player who owns the rows, whoever wins the row. A fouled hand loses every row and scores no royalties: a valid opponent scoops (6) and keeps their royalties.
    Two fouls score 0.
  * Fantasyland: a valid hand with QQ or better on top earns it for the next hand: 14 cards at once (QQ 14, KK 15, AA 16, trips 17); the player sets 13 rows cards face down and
    discards the rest while the other player plays normally. To stay in Fantasyland: trips on top, a full house or better in the middle, or four of a kind or better on the
    bottom (a valid hand). A player staying in is dealt 14 cards. QQ on top does not by itself keep a player in. A player whose hand is a foul does not earn it.

Cards are two-character strings ('As', 'Td'). Internally a card is the integer of `fasteval` (rank * 4 + suit, suits c d h s). Five-card rows are ranked by `fasteval.rank_hand`
(tested against PokerKit's StandardHighHand); the three-card top row has its own small ranking (`top_value`: high card, pair or trips only), coded into the same integer so
that 'middle >= top' is one comparison.
"""
from bisect import bisect_left
from itertools import combinations
import random

from . import fasteval

ROWS = ('top', 'middle', 'bottom')
SIZE = {'top': 3, 'middle': 5, 'bottom': 5}
VERSION = 1
RANK_WORDS = ['Two', 'Three', 'Four', 'Five', 'Six', 'Seven', 'Eight', 'Nine', 'Ten', 'Jack', 'Queen', 'King', 'Ace']
RANK_PLURAL = ['Twos', 'Threes', 'Fours', 'Fives', 'Sixes', 'Sevens', 'Eights', 'Nines', 'Tens', 'Jacks', 'Queens', 'Kings', 'Aces']
HIGH_CARD, PAIR, TWO_PAIR, TRIPS, STRAIGHT, FLUSH, FULL_HOUSE, QUADS, STRAIGHT_FLUSH = range(9)
BOTTOM_ROYALTY = {STRAIGHT: 2, FLUSH: 4, FULL_HOUSE: 6, QUADS: 10, STRAIGHT_FLUSH: 15}
MIDDLE_ROYALTY = {TRIPS: 2, STRAIGHT: 4, FLUSH: 8, FULL_HOUSE: 12, QUADS: 20, STRAIGHT_FLUSH: 30}
ROYAL_BOTTOM, ROYAL_MIDDLE = 25, 50
TOP_PAIR_OFFSET = 3                                 # a pair on top earns its rank index less this (sixes, index 4, earn 1; aces, index 12, earn 9); lower pairs earn nothing
TOP_TRIPS_BASE = 10                                 # trips on top earn this plus the rank index (deuces 10, aces 22)
SCOOP_BONUS = 3
FL_CARDS = {'QQ': 14, 'KK': 15, 'AA': 16, 'trips': 17}
FL_STAY_CARDS = 14
ROUNDS = 5                                          # the five cards, then four draws of three
PLAYERS = (2, 3)                                    # a table seats two players (you and a bot) or three (you and two bots)
DECK_SIZE = 52
NORMAL_CARDS = 5 + 3 * (ROUNDS - 1)                 # a normal player is dealt 17 cards: five, then four draws of three (13 are placed, 4 discarded)
STAY_TIE = 1                                        # the solver prefers an arrangement that stays in Fantasyland over one that does not, when the royalties are equal


class OfcError(ValueError):
    """A move that is not allowed, with a sentence the page can show."""


# ---------------------------------------------------------------- the deal guard
def cards_needed(fantasyland):
    """The cards one deal takes from the deck: a normal player 17 (five, then four draws of three) and a Fantasyland player the 14 to 17 they were earned. `fantasyland`
    holds one entry per player: 0 for a normal hand, or the Fantasyland card count."""
    return sum(c if c else NORMAL_CARDS for c in fantasyland)


def check_deal(fantasyland):
    """Refuse a deal before a single card is dealt: a Fantasyland count that is not 0 or 14 to 17, a table that is not two or three players, or more cards than the one
    52-card deck holds (three players need at most 3 x 17 = 51, so the deck always covers them; a fourth player never could)."""
    fl = list(fantasyland)
    for c in fl:
        if c not in (0, 14, 15, 16, 17):
            raise OfcError('A Fantasyland hand is 14 to 17 cards')
    need = cards_needed(fl)
    if need > DECK_SIZE:
        raise OfcError(f'This deal needs {need} cards and a deck has {DECK_SIZE}')
    if len(fl) not in PLAYERS:
        raise OfcError('Open-Face is played by two or three players')
    return need


# ---------------------------------------------------------------- cards
def to_int(text):
    return fasteval.card(text)


def to_text(c):
    return fasteval.card_name(c)


def ints(cards):
    return [fasteval.card(c) for c in cards]


def texts(cards):
    return [fasteval.card_name(c) for c in cards]


FULL_DECK = [fasteval.card_name(c) for c in range(52)]


# ---------------------------------------------------------------- ranking
def top_value(cards):
    """The value of a three-card top row (card ints), in the five-card integer's coding: high card, pair or trips only."""
    a, b, c = sorted((x >> 2 for x in cards), reverse=True)
    if a == c:
        return TRIPS << 20 | a << 8
    if a == b:
        return PAIR << 20 | a << 12 | c << 8
    if b == c:
        return PAIR << 20 | b << 12 | a << 8
    return a << 16 | b << 12 | c << 8


def five_value(cards):
    return fasteval.rank_hand(cards)


def row_value(row, cards):
    """The value of a complete row (card ints); bigger is better, equal is a tie."""
    return top_value(cards) if row == 'top' else fasteval.rank_hand(cards)


def category(value):
    return value >> 20


def valid_values(top, middle, bottom):
    return top <= middle <= bottom


def values_of(rows):
    """{'top': v, 'middle': v, 'bottom': v} for rows of card ints, or None when a row is not full."""
    if any(len(rows[r]) != SIZE[r] for r in ROWS):
        return None
    return {r: row_value(r, rows[r]) for r in ROWS}


def is_valid(rows):
    """True when bottom >= middle >= top. `rows` holds card ints; every row must be full."""
    v = values_of(rows)
    return v is not None and v['top'] <= v['middle'] <= v['bottom']


def top_pair_royalty(rank):
    return max(0, rank - TOP_PAIR_OFFSET)


def top_trips_royalty(rank):
    return TOP_TRIPS_BASE + rank


def royalty(row, value):
    cat = value >> 20
    if row == 'top':
        if cat == PAIR:
            return top_pair_royalty((value >> 12) & 15)
        if cat == TRIPS:
            return top_trips_royalty((value >> 8) & 15)
        return 0
    if cat == STRAIGHT_FLUSH and (value >> 16) & 15 == 12:
        return ROYAL_BOTTOM if row == 'bottom' else ROYAL_MIDDLE
    return (BOTTOM_ROYALTY if row == 'bottom' else MIDDLE_ROYALTY).get(cat, 0)


def royalties(values):
    return {r: royalty(r, values[r]) for r in ROWS}


def stays_in_fantasyland(values):
    """A valid hand with trips on top, a full house or better in the middle, or four of a kind or better on the bottom."""
    if values is None or not valid_values(values['top'], values['middle'], values['bottom']):
        return False
    return category(values['top']) == TRIPS or category(values['middle']) >= FULL_HOUSE or category(values['bottom']) >= QUADS


def fantasyland_cards(values):
    """How many cards a hand earns for Fantasyland when the player was NOT in it: 14 to 17, or 0."""
    if values is None or not valid_values(values['top'], values['middle'], values['bottom']):
        return 0
    top = values['top']
    if category(top) == TRIPS:
        return FL_CARDS['trips']
    if category(top) == PAIR:
        p = (top >> 12) & 15
        return {10: FL_CARDS['QQ'], 11: FL_CARDS['KK'], 12: FL_CARDS['AA']}.get(p, 0)
    return 0


def next_fantasyland(values, was_in):
    """The number of cards the player is dealt next hand in Fantasyland, or 0 for a normal hand."""
    if was_in:
        return FL_STAY_CARDS if stays_in_fantasyland(values) else 0
    return fantasyland_cards(values)


# ---------------------------------------------------------------- names (facts only)
def row_name(row, cards):
    """The hand name of a row as it stands (card ints): a made hand for a full row, what the cards already make for a part row."""
    n = len(cards)
    if n == 0:
        return ''
    counts = {}
    for c in cards:
        counts[c >> 2] = counts.get(c >> 2, 0) + 1
    shape = sorted(counts.values(), reverse=True)
    by = sorted(counts, key=lambda r: (counts[r], r), reverse=True)
    if n == SIZE[row] == 5:
        value = fasteval.rank_hand(cards)
        cat, hi = category(value), (value >> 16) & 15
        if cat == STRAIGHT_FLUSH:
            return 'Royal flush' if hi == 12 else f'Straight flush, {RANK_WORDS[hi]} high'
        if cat == FLUSH:
            return f'Flush, {RANK_WORDS[max(c >> 2 for c in cards)]} high'
        if cat == STRAIGHT:
            return f'Straight, {RANK_WORDS[hi]} high'
    if shape[0] == 4:
        return f'Four {RANK_PLURAL[by[0]]}'
    if shape[0] == 3 and len(shape) > 1 and shape[1] == 2:
        return f'Full house, {RANK_PLURAL[by[0]]} over {RANK_PLURAL[by[1]]}'
    if shape[0] == 3:
        return f'Three {RANK_PLURAL[by[0]]}'
    if shape[0] == 2 and len(shape) > 1 and shape[1] == 2:
        return f'Two pair, {RANK_PLURAL[by[0]]} and {RANK_PLURAL[by[1]]}'
    if shape[0] == 2:
        return f'Pair of {RANK_PLURAL[by[0]]}'
    return f'{RANK_WORDS[by[0]]} high'


# ---------------------------------------------------------------- scoring
def score_hands(a, b):
    """Score two finished hands (each {'top': [...], 'middle': [...], 'bottom': [...]} of card ints, rows full).
    Returns the breakdown from player a's side; b's points are the negative (the game is zero-sum)."""
    va, vb = values_of(a), values_of(b)
    ok_a = va is not None and valid_values(va['top'], va['middle'], va['bottom'])
    ok_b = vb is not None and valid_values(vb['top'], vb['middle'], vb['bottom'])
    ra = royalties(va) if ok_a else {r: 0 for r in ROWS}
    rb = royalties(vb) if ok_b else {r: 0 for r in ROWS}
    if ok_a and ok_b:
        rows = {r: (va[r] > vb[r]) - (va[r] < vb[r]) for r in ROWS}
    elif ok_a:
        rows = {r: 1 for r in ROWS}
    elif ok_b:
        rows = {r: -1 for r in ROWS}
    else:
        rows = {r: 0 for r in ROWS}
    line = sum(rows.values())
    scoop = SCOOP_BONUS if all(v == 1 for v in rows.values()) else -SCOOP_BONUS if all(v == -1 for v in rows.values()) else 0
    roy_a, roy_b = sum(ra.values()), sum(rb.values())
    points = line + scoop + roy_a - roy_b
    def why(v, ok):
        if ok or v is None:
            return None
        bits = (['middle beats bottom'] if v['middle'] > v['bottom'] else []) + (['top beats middle'] if v['top'] > v['middle'] else [])
        return ' and '.join(bits) or None
    return {'valid': [ok_a, ok_b], 'foul_why': [why(va, ok_a), why(vb, ok_b)], 'rows': rows, 'rows_points': line, 'scoop': scoop, 'royalties': [ra, rb],
            'royalty_total': [roy_a, roy_b], 'points': [points, -points],
            'names': [{r: row_name(r, a[r]) for r in ROWS}, {r: row_name(r, b[r]) for r in ROWS}]}


def score_table(hands):
    """Score the finished hands of a whole table (card ints, rows full). Two players: exactly `score_hands`. Three players: every pair of players is scored against each other
    by `score_hands` (the 1-6 method, scoops, fouls and royalties pairing by pairing: three pairings), and a player's points are the sum of their two pairings, so the three
    totals add up to zero every hand. Returns {'valid', 'foul_why', 'royalties', 'royalty_total', 'points', 'names' (one entry per player), 'pairings'}."""
    n = len(hands)
    if n == 2:
        return score_hands(hands[0], hands[1])
    values = [values_of(h) for h in hands]
    ok = [v is not None and valid_values(v['top'], v['middle'], v['bottom']) for v in values]
    royal = [royalties(v) if good else {r: 0 for r in ROWS} for v, good in zip(values, ok)]
    points = [0] * n
    pairings = []
    for i, j in combinations(range(n), 2):
        got = score_hands(hands[i], hands[j])
        points[i] += got['points'][0]
        points[j] += got['points'][1]
        pairings.append({'seats': [i, j], 'rows': got['rows'], 'rows_points': got['rows_points'], 'scoop': got['scoop'], 'royalty_total': got['royalty_total'], 'points': got['points']})
    def why(v, good):
        if good or v is None:
            return None
        bits = (['middle beats bottom'] if v['middle'] > v['bottom'] else []) + (['top beats middle'] if v['top'] > v['middle'] else [])
        return ' and '.join(bits) or None
    return {'valid': ok, 'foul_why': [why(v, good) for v, good in zip(values, ok)], 'royalties': royal, 'royalty_total': [sum(r.values()) for r in royal], 'points': points,
            'names': [{r: row_name(r, h[r]) for r in ROWS} for h in hands], 'pairings': pairings}


# ---------------------------------------------------------------- what can still happen (the foul warning)
def _all_completions_fail(row, cards, pool, fixed, upper_is_fixed):
    """True when EVERY way of filling the row's empty places (one or two, from `pool`) leaves it on the wrong side of `fixed`, the value of a complete row:
    a lower row must reach at least `fixed` (when the fixed row is the upper one), an upper row must stay at or below it (when the fixed row is the lower one).
    Stops at the first completion that works. More than two empty places are not worked out (False)."""
    empty = SIZE[row] - len(cards)
    if empty > 2:
        return False
    for extra in combinations(pool, empty):
        v = row_value(row, list(cards) + list(extra))
        if (v >= fixed) if upper_is_fixed else (v <= fixed):
            return False
    return True


def cannot_be_valid(rows, pool, cache=None):
    """True only when no way of finishing the rows from `pool` (the cards that could still arrive) makes bottom >= middle >= top.
    Certain, not complete: it looks at each pair of rows where at least one is full and the other has at most two empty places; everything else is 'not worked out'.
    The two rows may use the same pool card in this test: that only widens what can happen, so a 'cannot be valid' answer stays certain."""
    cache = {} if cache is None else cache
    full = {}
    for r in ROWS:
        if len(rows[r]) == SIZE[r]:
            full[r] = row_value(r, rows[r])
    for upper, lower in (('top', 'middle'), ('middle', 'bottom'), ('top', 'bottom')):
        if upper in full and lower in full:
            if full[upper] > full[lower]:
                return True
        elif upper in full:
            key = (lower, frozenset(rows[lower]), full[upper], True)
            if key not in cache:
                cache[key] = _all_completions_fail(lower, rows[lower], pool, full[upper], True)
            if cache[key]:
                return True
        elif lower in full:
            key = (upper, frozenset(rows[upper]), full[lower], False)
            if key not in cache:
                cache[key] = _all_completions_fail(upper, rows[upper], pool, full[lower], False)
            if cache[key]:
                return True
    return False


# ---------------------------------------------------------------- Fantasyland setting (exact)
def _fl_objective(v):
    """Royalty points doubled, plus one when the arrangement stays in Fantasyland: royalties first, staying second."""
    return 2 * sum(royalty(r, v[r]) for r in ROWS) + (STAY_TIE if stays_in_fantasyland(v) else 0)


def _max_top_royalty(cards):
    counts = {}
    for c in cards:
        counts[c >> 2] = counts.get(c >> 2, 0) + 1
    best = 0
    for r, n in counts.items():
        if n >= 3:
            best = max(best, top_trips_royalty(r))
        elif n == 2:
            best = max(best, top_pair_royalty(r))
    return best


def _max_middle_royalty(cards):
    """An upper bound on the middle-row royalty any five of `cards` could make, from rank and suit counts alone (never lower than the truth)."""
    ranks, suits = {}, {}
    for c in cards:
        ranks[c >> 2] = ranks.get(c >> 2, 0) + 1
        suits.setdefault(c & 3, []).append(c >> 2)
    shape = sorted(ranks.values(), reverse=True)
    best = 0
    if shape and shape[0] >= 4:
        best = MIDDLE_ROYALTY[QUADS]
    elif len(shape) > 1 and shape[0] >= 3 and shape[1] >= 2:
        best = MIDDLE_ROYALTY[FULL_HOUSE]
    elif shape and shape[0] >= 3:
        best = MIDDLE_ROYALTY[TRIPS]
    for suit_ranks in suits.values():
        if len(suit_ranks) >= 5:
            best = max(best, MIDDLE_ROYALTY[FLUSH])
            have = set(suit_ranks)
            if 12 in have:
                have.add(-1)
            for low in range(-1, 9):
                if all(low + k in have for k in range(5)):
                    best = max(best, ROYAL_MIDDLE if low == 8 else MIDDLE_ROYALTY[STRAIGHT_FLUSH])
    have = set(ranks)
    if 12 in have:
        have.add(-1)
    if any(all(low + k in have for k in range(5)) for low in range(-1, 9)):
        best = max(best, MIDDLE_ROYALTY[STRAIGHT])
    return best


def _top_cap_under(mid_value):
    """The most royalty a top row can earn when it must not beat a middle of this value (a bound from the middle's category and pair or trips rank alone)."""
    cat = mid_value >> 20
    if cat < PAIR:
        return 0
    if cat == PAIR:
        return top_pair_royalty((mid_value >> 12) & 15)
    if cat == TWO_PAIR:
        return top_pair_royalty(12)
    if cat == TRIPS:
        return top_trips_royalty((mid_value >> 8) & 15)
    return top_trips_royalty(12)


def solve_fantasyland(cards):
    """The best way to set a Fantasyland hand: 13 of the `cards` (14 to 17 card ints) into top 3, middle 5, bottom 5, the rest discarded.
    Exact: the valid arrangement with the most royalty points; among equals one that stays in Fantasyland; among equals the strongest bottom row, then middle, then top (the
    first found in that order). If no valid arrangement exists it returns the strongest-bottom fouled one (bottom, then middle, then top, each as strong as possible, in
    that order of cards taken), marked 'valid': False.
    Branch and bound on royalties: bottoms are tried best first, middles best first under each, and a branch is dropped when its royalties cannot beat the best found.
    Returns {'rows': {row: [ints]}, 'discards': [ints], 'valid': bool, 'royalties': int, 'stays': bool, 'nodes': int}."""
    cards = sorted(cards, reverse=True)
    n = len(cards)
    if n < 13 or n > 17:
        raise OfcError('A Fantasyland hand has 14 to 17 cards')
    full = (1 << n) - 1
    bit = [1 << i for i in range(n)]
    five = {}
    for combo in combinations(range(n), 5):
        mask = 0
        for i in combo:
            mask |= bit[i]
        five[mask] = (fasteval.rank_hand([cards[i] for i in combo]), combo)
    fives = {m: v for m, (v, _) in five.items()}
    ordered = sorted(five.items(), key=lambda kv: kv[1][0], reverse=True)       # (mask, (value, combo)), best first
    # every five-card set as a possible middle, strongest first (equal values: the larger mask first), with its royalty and the most a top under it can earn
    by_mid = sorted(((v, m, royalty('middle', v), _top_cap_under(v), combo) for m, (v, combo) in five.items()), reverse=True)
    mid_vals = [-t[0] for t in by_mid]                                           # ascending, for bisect: where the sets at or below a bottom value start
    # royalties of the best middle at or below a bottom value (any cards): a bound that ignores which cards are free
    mid_roy_sorted = [royalty('middle', v) for _, (v, _) in ordered]
    suffix_max = [0] * (len(ordered) + 1)
    for i in range(len(ordered) - 1, -1, -1):
        suffix_max[i] = max(suffix_max[i + 1], mid_roy_sorted[i])
    best, best_pick, nodes = -1, None, 0
    top_lists = {}
    left_caps = {}

    def tops_for(left_mask):
        """The three-card tops that can be made from the cards left after a bottom and a middle (at most seven cards), best first, with for every position the
        best objective at or below it, for 'stays already' and 'does not stay yet'."""
        got = top_lists.get(left_mask)
        if got is None:
            left = [i for i in range(n) if left_mask & bit[i]]
            items = sorted(((top_value([cards[i] for i in tc]), tc) for tc in combinations(left, 3)), key=lambda t: t[0], reverse=True)
            negs = [-tv for tv, _ in items]
            trips = [category(tv) == TRIPS for tv, _ in items]
            roy = [royalty('top', tv) for tv, _ in items]
            suffix = []
            for kept in (False, True):
                best_at = [0] * (len(items) + 1)
                best_at[len(items)] = -1
                for k in range(len(items) - 1, -1, -1):
                    obj_k = 2 * roy[k] + (STAY_TIE if kept or trips[k] else 0)
                    j = best_at[k + 1]
                    obj_j = -1 if j < 0 else 2 * roy[j] + (STAY_TIE if kept or trips[j] else 0)
                    best_at[k] = k if obj_k >= obj_j else j
                suffix.append(best_at)
            got = top_lists[left_mask] = (negs, items, roy, trips, suffix)
        return got

    for bi, (bmask, (bval, bcombo)) in enumerate(ordered):
        rb = royalty('bottom', bval)
        rest = [i for i in range(n) if not bmask & bit[i]]
        top_bound = _max_top_royalty([cards[i] for i in rest])
        if 2 * (rb + min(suffix_max[bi], _max_middle_royalty([cards[i] for i in rest])) + top_bound) + STAY_TIE <= best:
            continue
        bottom_stays = category(bval) >= QUADS
        mids = []
        need = best - STAY_TIE - 2 * rb                                # a middle (with the top it allows) must have 2 * (royalty + top cap) above this to be worth trying
        for k in range(bisect_left(mid_vals, -bval), len(by_mid)):     # strongest first, so the scan ends where the royalties give out: they only fall down this list
            v, mask, rm, tcap, mcombo = by_mid[k]
            if 2 * (rm + (tcap if tcap < top_bound else top_bound)) <= need:
                break
            if not mask & bmask:
                mids.append((v, rm, bottom_stays or (v >> 20) >= FULL_HOUSE, mask, mcombo, tcap))
        base = 2 * rb
        for mval, rm, kept, mmask, mcombo, tcap in mids:
            if base + 2 * (rm + (tcap if tcap < top_bound else top_bound)) + STAY_TIE <= best:
                break                                                   # royalties and what a top under the middle can earn only fall from here down this list
            left_mask = full ^ bmask ^ mmask
            got = top_lists.get(left_mask)
            if got is None:
                cap = left_caps.get(left_mask)                          # the most any top made of the cards left could earn: skip the whole top search when even that cannot beat the best
                if cap is None:
                    cap = left_caps[left_mask] = _max_top_royalty([cards[i] for i in range(n) if left_mask & bit[i]])
                if base + 2 * (rm + (tcap if tcap < cap else cap)) + STAY_TIE <= best:
                    continue
                got = tops_for(left_mask)
            negs, items, roy, trips, suffix = got
            j = suffix[kept][bisect_left(negs, -mval)]                  # the best top at or below the middle
            nodes += 1
            if j < 0:
                continue
            score = base + 2 * (rm + roy[j]) + (STAY_TIE if kept or trips[j] else 0)
            if score > best:
                best, best_pick = score, (bcombo, mcombo, items[j][1])
    if best_pick is None:
        return _fouled_setting(cards, nodes)
    bcombo, mcombo, tc = best_pick
    rows = {'bottom': [cards[i] for i in bcombo], 'middle': [cards[i] for i in mcombo], 'top': [cards[i] for i in tc]}
    used = set(bcombo) | set(mcombo) | set(tc)
    discards = [cards[i] for i in range(n) if i not in used]
    v = values_of(rows)
    return {'rows': rows, 'discards': discards, 'valid': True, 'royalties': sum(royalties(v).values()), 'stays': stays_in_fantasyland(v), 'nodes': nodes}


def _fouled_setting(cards, nodes):
    """No valid arrangement exists (very rare with 14 cards): the strongest bottom, then middle, then top from what is left."""
    n = len(cards)
    pool = list(range(n))
    rows = {}
    for row in ('bottom', 'middle', 'top'):
        size = SIZE[row]
        best = max(combinations(pool, size), key=lambda c: row_value(row, [cards[i] for i in c]))
        rows[row] = [cards[i] for i in best]
        pool = [i for i in pool if i not in best]
    v = values_of(rows)
    return {'rows': rows, 'discards': [cards[i] for i in pool], 'valid': False, 'royalties': 0, 'stays': False, 'nodes': nodes}


# ---------------------------------------------------------------- one hand
class Hand:
    """One hand: the deal, the placements, the end. A hand knows its two or three players (0, 1 and 2: you are 0) and what each may see.

    The steps are planned at the start. Fantasyland players set first (one step each); then five rounds in which every player not in Fantasyland acts. Play goes round the table
    from the player left of the button, the button acting last: with two players that is the player out of position first. A player's cards for a step are dealt from the
    shuffled deck when the step comes up, so a deal is reproducible from (seed, number). The deal is checked against the one 52-card deck before anything is dealt (`check_deal`)."""

    def __init__(self, seed, number=1, button=0, fantasyland=(0, 0)):
        self.fl = [int(x or 0) for x in fantasyland]                           # cards each player is dealt in Fantasyland this hand (0: a normal hand)
        check_deal(self.fl)                                                     # refused before the deck is shuffled, let alone dealt from
        self.players = len(self.fl)
        self.seed, self.number, self.button = seed, number, button
        rng = random.Random(f'phl-ofc|{VERSION}|{seed}|{number}')
        self.deck = list(FULL_DECK)
        rng.shuffle(self.deck)
        self.next_card = 0
        n = self.players
        self.rows = [{r: [] for r in ROWS} for _ in range(n)]                   # card ints, as placed
        self.discards = [[] for _ in range(n)]
        self.steps = []                                                         # what was done, in order (the replay record)
        order = [(button + 1 + i) % n for i in range(n)]                        # left of the button first, the button last
        self.plan = []
        for p in order:
            if self.fl[p]:
                self.plan.append((p, 'fantasyland', 0))
        for rnd in range(ROUNDS):
            for p in order:
                if not self.fl[p]:
                    self.plan.append((p, 'initial' if rnd == 0 else 'draw', rnd))
        self.cursor = 0
        self.pending = []                                                       # the cards the player to act holds now (card strings)
        self.result = None
        self._deal_for_cursor()

    @classmethod
    def stacked(cls, order, number=1, button=0, fantasyland=(0, 0)):
        """A hand dealt from a chosen order of cards (the rest follow in a fixed order): for tests and for checking a ruling by hand."""
        h = cls(0, number, button, fantasyland)
        rest = [c for c in FULL_DECK if c not in order]
        h.deck = list(order) + rest
        h.next_card = 0
        h.cursor = 0
        h.pending = []
        h._deal_for_cursor()
        return h

    # -- the state machine
    def _deal_for_cursor(self):
        if self.cursor >= len(self.plan):
            self.pending = []
            self._finish()
            return
        p, kind, _ = self.plan[self.cursor]
        n = self.fl[p] if kind == 'fantasyland' else 5 if kind == 'initial' else 3
        if self.next_card + n > len(self.deck):
            raise OfcError('The deck has run out')                              # cannot happen after check_deal: a second guard, at the moment of dealing
        self.pending = self.deck[self.next_card:self.next_card + n]
        self.next_card += n

    @property
    def terminal(self):
        return self.result is not None

    @property
    def to_act(self):
        return None if self.terminal else self.plan[self.cursor][0]

    @property
    def kind(self):
        return None if self.terminal else self.plan[self.cursor][1]

    @property
    def round(self):
        return None if self.terminal else self.plan[self.cursor][2]

    def placed_count(self, p):
        return sum(len(self.rows[p][r]) for r in ROWS)

    def others(self, p):
        """The other players' seats, in seat order."""
        return [q for q in range(self.players) if q != p]

    def place(self, p, placements, discard=None):
        """Confirm a step. `placements` is a list of (card, row); `discard` the card thrown away (a draw: exactly the third card; Fantasyland: not given, the rest are discarded).
        Everything is checked before anything changes. Placed cards never move again."""
        if self.terminal:
            raise OfcError('This hand is over')
        if p != self.to_act:
            raise OfcError('It is not your turn')
        kind = self.kind
        try:
            pairs = [(str(c), r) for c, r in placements]
        except (TypeError, ValueError):
            raise OfcError('The placements must be a list of card and row')
        want = {'initial': 5, 'draw': 2, 'fantasyland': 13}[kind]
        if len(pairs) != want:
            raise OfcError(f'Place exactly {want} cards' if kind != 'fantasyland' else 'Set exactly 13 cards, the others are discarded')
        cards = [c for c, _ in pairs]
        if len(set(cards)) != len(cards) or any(c not in self.pending for c in cards):
            raise OfcError('Place only the cards you were dealt, each once')
        for _, r in pairs:
            if r not in SIZE:
                raise OfcError('The row must be top, middle or bottom')
        add = {r: sum(1 for _, x in pairs if x == r) for r in ROWS}
        for r in ROWS:
            if len(self.rows[p][r]) + add[r] > SIZE[r]:
                raise OfcError(f'The {r} row has no room for that')
        left = [c for c in self.pending if c not in cards]
        if kind == 'draw':
            if discard is None or discard not in left or len(left) != 1:
                raise OfcError('Discard the card you did not place')
        elif discard is not None and kind == 'initial':
            raise OfcError('Place all five cards: nothing is discarded in the first round')
        for c, r in pairs:
            self.rows[p][r].append(to_int(c))
        thrown = left if kind in ('draw', 'fantasyland') else []
        self.discards[p].extend(thrown)
        self.steps.append({'p': p, 'kind': kind, 'round': self.round, 'dealt': list(self.pending), 'placed': [[c, r] for c, r in pairs], 'discard': list(thrown)})
        self.cursor += 1
        self._deal_for_cursor()

    def _finish(self):
        n = self.players
        full = [{r: list(self.rows[p][r]) for r in ROWS} for p in range(n)]
        self.result = score_table(full)
        vals = [values_of(f) for f in full]
        self.result['fantasyland_next'] = [next_fantasyland(vals[p], bool(self.fl[p])) for p in range(n)]
        self.result['stays'] = [bool(self.fl[p]) and bool(self.result['fantasyland_next'][p]) for p in range(n)]
        self.result['earned'] = [(not self.fl[p]) and bool(self.result['fantasyland_next'][p]) for p in range(n)]

    # -- what a seat may see, and the record
    def unseen_for(self, p):
        """The cards player p cannot see (card ints): everything but their own rows, their own discards, their own pending cards and the other players' face-up rows.
        A Fantasyland player's set is face down until the hand ends."""
        known = set()
        for r in ROWS:
            known.update(self.rows[p][r])
            for q in self.others(p):
                if not self.fl[q] or self.terminal:
                    known.update(self.rows[q][r])
        known.update(to_int(c) for c in self.discards[p])
        if self.to_act == p:
            known.update(to_int(c) for c in self.pending)
        return [c for c in range(52) if c not in known]

    def view(self, p, reveal=False):
        """The hand as player p may see it. The other players' pending cards and discards are never in it until the hand is over; a Fantasyland set stays face down."""
        n = self.players
        over = self.terminal or reveal

        def rows_of(x, hidden):
            if hidden:
                return {r: [] for r in ROWS}
            return {r: texts(self.rows[x][r]) for r in ROWS}
        out = {'number': self.number, 'button': self.button, 'seat': p, 'players': n, 'fantasyland': list(self.fl), 'to_act': self.to_act, 'kind': self.kind, 'round': self.round,
               'rows': [None] * n, 'hidden_rows': [False] * n, 'placed': [self.placed_count(q) for q in range(n)],
               'discard_counts': [len(self.discards[q]) for q in range(n)], 'terminal': self.terminal}
        for q in range(n):
            hide = q != p and bool(self.fl[q]) and not over
            out['rows'][q] = rows_of(q, hide)
            out['hidden_rows'][q] = hide
        out['pending'] = list(self.pending) if self.to_act == p else []
        out['discards'] = [list(self.discards[q]) if (over or q == p) else [] for q in range(n)]
        if over:
            out['result'] = self.result
        return out

    def record(self):
        """Everything needed to show the hand again, step by step. A three-handed hand says so (`players`); a two-handed record is what it always was."""
        n = self.players
        out = {'v': VERSION, 'seed': self.seed, 'number': self.number, 'button': self.button, 'fantasyland': list(self.fl), 'steps': self.steps,
               'rows': [{r: texts(self.rows[p][r]) for r in ROWS} for p in range(n)], 'discards': [list(d) for d in self.discards], 'result': self.result}
        if n != 2:
            out['players'] = n
        return out


def seat_name(p, players=2):
    """How the replay and the page call a seat: you, the opponent (two players), or opponent 1 and 2 (three)."""
    return 'You' if p == 0 else 'Opponent' if players == 2 else f'Opponent {p}'


def frames(record):
    """Replay of a stored hand: one frame per step, each with every player's rows after it (Fantasyland sets are shown when they are made: the hand is over)."""
    n = len(record['rows'])
    rows = [{r: [] for r in ROWS} for _ in range(n)]
    discards = [[] for _ in range(n)]
    out = [{'step': 0, 'text': 'The deal', 'rows': [{r: list(v) for r, v in x.items()} for x in rows], 'discards': [[] for _ in range(n)], 'p': None, 'dealt': [], 'placed': []}]
    for i, s in enumerate(record['steps'], 1):
        p = s['p']
        for c, r in s['placed']:
            rows[p][r].append(c)
        discards[p].extend(s['discard'])
        who = seat_name(p, n)
        if s['kind'] == 'initial':
            text = f'{who} placed five cards'
        elif s['kind'] == 'draw':
            text = f'{who} placed two cards and discarded one'
        else:
            text = f'{who} set a Fantasyland hand of {len(s["dealt"])} cards, discarding {len(s["discard"])}'
        out.append({'step': i, 'text': text, 'rows': [{r: list(v) for r, v in x.items()} for x in rows], 'discards': [list(d) for d in discards],
                    'p': p, 'dealt': list(s['dealt']), 'placed': [list(x) for x in s['placed']], 'discard': list(s['discard'])})
    return out


# ---------------------------------------------------------------- a session: a running total over hands
class Session:
    """Hands against one or two bots with a running points total. Seat 0 is the person, the other seats are bots. The button moves one seat on each hand (seat 0 has it in hand 1)."""

    def __init__(self, seed=1, players=2):
        if players not in PLAYERS:
            raise OfcError('Open-Face is played by two or three players')
        self.seed = seed
        self.players = players
        self.hands = []                                 # finished hands' records
        self.totals = [0] * players
        self.next_fl = [0] * players                    # cards each seat is dealt in Fantasyland in the next hand
        self.last_number = 0                            # the highest hand number taken in (a hand removed from the middle leaves a gap, and the next hand must not take a stored number)
        self.hand = None

    @classmethod
    def from_records(cls, seed, records):
        """A session picked up again from its stored hands (the page was reloaded, or the server restarted between hands). A record with no `players` is a two-player hand."""
        players = records[0].get('players', 2) if records else 2
        s = cls(seed, players)
        for rec in sorted(records, key=lambda r: r['number']):
            s.hands.append(rec)
            for p in range(players):
                s.totals[p] += rec['result']['points'][p]
            s.next_fl = list(rec['result']['fantasyland_next'])
            s.last_number = max(s.last_number, rec['number'])
        return s

    @property
    def number(self):
        return self.last_number + 1

    def deal(self, fantasyland=None):
        """Start the next hand. `fantasyland` (one card count per player) overrides what the last hand earned: a test hook, never a control."""
        if self.hand is not None and not self.hand.terminal:
            raise OfcError('Finish this hand first')
        fl = list(fantasyland) if fantasyland is not None else list(self.next_fl)
        if len(fl) != self.players:
            raise OfcError(f'Give one Fantasyland count for each of the {self.players} players')
        self.hand = Hand(self.seed, self.number, (self.number - 1) % self.players, fl)
        return self.hand

    def close(self):
        """Take the finished hand into the totals and work out Fantasyland for the next one. Returns the hand's record."""
        h = self.hand
        if h is None or not h.terminal:
            raise OfcError('The hand is not over')
        rec = h.record()
        self.hands.append(rec)
        self.last_number = rec['number']
        for p in range(self.players):
            self.totals[p] += h.result['points'][p]
        self.next_fl = list(h.result['fantasyland_next'])
        self.hand = None
        return rec


# ---------------------------------------------------------------- the rules page (generated from the tables above, so the words cannot drift from the rules)
_ROW_HAND_NAMES = {STRAIGHT: 'straight', FLUSH: 'flush', FULL_HOUSE: 'full house', QUADS: 'four of a kind', STRAIGHT_FLUSH: 'straight flush', TRIPS: 'three of a kind'}


def royalty_table():
    """The royalty table the rules page shows, built from the same constants and functions the scorer uses (the page cannot say anything the scorer does not do):
    {'bottom': [(hand, points)], 'middle': [...], 'top_pairs': [(rank index, points)], 'top_trips': [(rank index, points)]}."""
    return {'bottom': [(_ROW_HAND_NAMES[c], v) for c, v in sorted(BOTTOM_ROYALTY.items())] + [('royal flush', ROYAL_BOTTOM)],
            'middle': [(_ROW_HAND_NAMES[c], v) for c, v in sorted(MIDDLE_ROYALTY.items())] + [('royal flush', ROYAL_MIDDLE)],
            'top_pairs': [(r, top_pair_royalty(r)) for r in range(13) if top_pair_royalty(r) > 0],
            'top_trips': [(r, top_trips_royalty(r)) for r in range(13)]}


def _royalty_line(entries):
    return ', '.join(f'{name} {v}' for name, v in entries)


def _top_royalty_text():
    t = royalty_table()
    pairs = ', '.join(f'{RANK_PLURAL[r].lower()} {v}' for r, v in t['top_pairs'])
    (low, low_v), (high, high_v) = t['top_trips'][0], t['top_trips'][-1]
    name = lambda r: 'deuces' if r == 0 else RANK_PLURAL[r].lower()
    return f'a pair of {pairs}; three of a kind from {name(low)} {low_v} up to {name(high)} {high_v}'


def rules_sections():
    """The rules as the Games and rules page shows them: [(heading, [paragraph or ('list', [lines])])]."""
    from . import ofcbot                                 # the bot's budgets are quoted on the page (ofcbot imports this module, so the import is made here)
    return [
        ('The game', [
            'Pineapple Open-Face Chinese poker against practice bots: two players (you and one bot) or three (you and two bots), chosen when a session starts. There is no betting and no pot: every hand is worth points, and a session keeps a running total.',
            'One 52-card deck. Each player builds three rows face up: a top row of 3 cards, a middle row of 5 and a bottom row of 5. The button alternates each hand (with three players it moves one seat each hand).',
        ]),
        ('The deal', [
            ('list', ['You are dealt 5 cards first and place all five, face up, in any rows.',
                      f'Then {ROUNDS - 1} draws of 3 cards: place 2 of them and discard the third face down.',
                      'With two players the player out of position (not the button) acts first in every round. The button alternates: you have it in the first hand, the opponent in the second, and so on.',
                      'Placed cards cannot be moved once you confirm the round. Until then you may change your mind (Backspace undoes the round\'s placements).',
                      f'In all, {sum(SIZE.values())} cards are placed and {ROUNDS - 1} are discarded.']),
        ]),
        ('Three players', [
            ('list', [f'You and two bots share one {DECK_SIZE}-card deck. A normal player is dealt {NORMAL_CARDS} cards (5, then {ROUNDS - 1} draws of 3) and a Fantasyland player {min(FL_CARDS.values())} to {max(FL_CARDS.values())}, so three players need at most {3 * NORMAL_CARDS} cards. The Fantasyland card counts are the same as with two players. A deal that would need more than {DECK_SIZE} cards is refused before any card is dealt.',
                      'The button moves one seat each hand: you have it in the first hand, the first bot in the second, the second bot in the third, and so on. Play goes round the table from the player left of the button, and the button acts last, in every round.',
                      f'Every pair of players is scored against each other, by the 1-6 method, the royalties, the fouls and the scoops described below: three pairings in each hand. A player\'s total for the hand is the sum of their two pairings, so the three totals add up to zero.',
                      'The page shows both of your pairings and your total for the hand.']),
        ]),
        ('Valid and fouled hands', [
            'A hand is valid when the bottom row is at least as strong as the middle row, and the middle at least as strong as the top, by poker ranking. The top row is a three-card hand: high card, pair or three of a kind only (there are no straights or flushes on top).',
            'A hand that is not valid is fouled: it loses every row and scores no royalties.',
        ]),
        ('Scoring', [
            ('list', [f'1-6 method: one point for each row you win, one point lost for each row you lose, nothing for a tied row. Winning all three rows is a scoop: {SCOOP_BONUS} more, so {len(ROWS) + SCOOP_BONUS} in all.',
                      'Royalties are added for each player\'s own rows, whoever wins the row.',
                      'Bottom row royalties: ' + _royalty_line(royalty_table()['bottom']) + '.',
                      'Middle row royalties: ' + _royalty_line(royalty_table()['middle']) + '.',
                      'Top row royalties: ' + _top_royalty_text() + '.',
                      f'A fouled hand: the other player scoops ({len(ROWS) + SCOOP_BONUS}) and keeps their royalties; the fouled player gets none. If both players foul the hand scores 0.',
                      'Every hand is zero-sum: what one player wins the other loses.']),
        ]),
        ('Fantasyland', [
            ('list', [f'A valid hand with queens or better on top earns Fantasyland for the next hand when the player was not in it: QQ {FL_CARDS["QQ"]} cards, KK {FL_CARDS["KK"]}, AA {FL_CARDS["AA"]}, three of a kind {FL_CARDS["trips"]}.',
                      'In Fantasyland you are dealt all your cards at once, set 13 of them into your rows face down, and discard the rest. The other player plays a normal hand and sees your rows only when the hand ends.',
                      'Stay in Fantasyland by making a valid hand with three of a kind on top, a full house or better in the middle, or four of a kind or better on the bottom. A player staying in is dealt ' + str(FL_STAY_CARDS) + ' cards. Queens on top do not keep you in.',
                      'You may confirm a Fantasyland hand that fouls (the page warns you first). A fouled hand earns nothing.',
                      'A player in Fantasyland sets their hand first, before the other player places a card: when only one player is in Fantasyland the other then plays the five rounds on their own, and when both are, the player out of position sets first.',
                      'Both players can be in Fantasyland at once. At a table of three any number of the players can be, and those in Fantasyland set first, the player left of the button first; the others then play their five rounds.']),
        ]),
        ('The opponent', [
            'The bot is a practice opponent with one simple, stated method. It is not a solver, not game-theory optimal and not a claim about good play.',
            ('list', ['Normal rounds: it lists every legal placement of its cards, drops any placement after which its rows can no longer make a valid hand (if another exists), and for the rest deals out the unseen cards at random about a thousand times in all, finishes both hands by a fixed greedy rule (a card goes where it pairs, then where it keeps a flush going, then where its rank suits), scores them with the real scoring and plays the best average. For the first five cards it first keeps the twelve best by a plain score of pairs, suits and row order.',
                      'Fantasyland: it searches every way of setting the cards (exact) for the most royalty points in a valid hand, then one that stays in Fantasyland.',
                      'Of three cards in a draw, the greedy rule throws away the one that helps its rows least. When you are in Fantasyland it cannot see your set, so it scores its placements against a few quickly arranged random 14-card hands in place of yours.',
                      'It cannot see your discards or your face-down Fantasyland rows. It does not learn.',
                      f'With three players there are two bots, each with this same method. Each sees the other two boards (the face-up rows of you and of the other bot) and scores its placements against both, pairing by pairing. A rollout plays out three hands instead of two, so a decision uses at most about {ofcbot.BUDGET_THREE} rollouts instead of {ofcbot.BUDGET}.',
                      'The page shows facts only (each row\'s hand name, royalties in finished rows, a warning when the rows as placed can no longer be valid). It gives no advice.']),
        ]),
    ]


FACTS = [['Players', 'You and one bot (heads-up), or you and two bots (three players)'],
         ['Cards', 'Three rows: 3, 5 and 5 cards. 5 cards first, then four draws of 3 (place 2, discard 1)'],
         ['Betting', 'None: points per hand, a running total over the session'],
         ['Scoring', '1-6 method with royalties; a scoop is 6; a foul loses every row'],
         ['Table sizes', 'Heads-up, or three players']]
SUMMARY = 'Open-Face Chinese Pineapple against a practice bot, or two: build three rows, no betting, points per hand.'
