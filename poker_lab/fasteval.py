"""Fast pure-Python Hold'em hand ranking for offline tables and solvers.

Cards are ints 0..51: card = rank * 4 + suit with rank 0..12 (2 up to A) and suit 0..3 (c d h s).
`rank_hand(cards)` takes five to seven cards and returns an int; a bigger int is a better high hand and
equal ints are ties (ordering and ties agree with PokerKit's StandardHighHand; see tests/test_fasteval.py).
`rank7` is the same function for exactly seven cards.
"""
from itertools import combinations

RANK_CHARS = '23456789TJQKA'
SUIT_CHARS = 'cdhs'
DECK = tuple(range(52))


def card(text):
    """'As' -> int."""
    if type(text) is not str or len(text) != 2 or text[0] not in RANK_CHARS or text[1] not in SUIT_CHARS:
        raise ValueError(f'"{text}" is not a card. Use forms like As, Td, 7c.')
    return RANK_CHARS.index(text[0]) * 4 + SUIT_CHARS.index(text[1])


def cards(text):
    """'As Kd' -> [int, int]."""
    return [card(t) for t in text.split()]


def card_name(c):
    return RANK_CHARS[c >> 2] + SUIT_CHARS[c & 3]


def _tables():
    top5 = [0] * 8192
    straight = [-1] * 8192
    for mask in range(8192):
        value, seen, shift = 0, 0, 16
        for r in range(12, -1, -1):
            if mask >> r & 1:
                value |= r << shift
                shift -= 4
                seen += 1
                if seen == 5:
                    break
        top5[mask] = value
        for high in range(12, 3, -1):
            window = 0b11111 << (high - 4)
            if mask & window == window:
                straight[mask] = high
                break
        else:
            if mask & 0b1000000001111 == 0b1000000001111:      # A-2-3-4-5, the five-high straight
                straight[mask] = 3
    return top5, straight


_TOP5, _STRAIGHT = _tables()


def rank_hand(cs):
    s0 = s1 = s2 = s3 = 0
    for c in cs:
        bit = 1 << (c >> 2)
        suit = c & 3
        if suit == 0:
            s0 |= bit
        elif suit == 1:
            s1 |= bit
        elif suit == 2:
            s2 |= bit
        else:
            s3 |= bit
    both = s0 | s1 | s2 | s3
    flush = 0
    for m in (s0, s1, s2, s3):
        if m.bit_count() >= 5:
            flush = m
    if flush:
        high = _STRAIGHT[flush]
        if high >= 0:
            return 8 << 20 | high << 16
    quads = s0 & s1 & s2 & s3
    trips = (s0 & s1 & s2) | (s0 & s1 & s3) | (s0 & s2 & s3) | (s1 & s2 & s3)
    pairs = (s0 & s1) | (s0 & s2) | (s0 & s3) | (s1 & s2) | (s1 & s3) | (s2 & s3)
    if quads:
        q = quads.bit_length() - 1
        rest = both & ~(1 << q)
        return 7 << 20 | q << 16 | (rest.bit_length() - 1) << 12
    if trips:
        t = trips.bit_length() - 1
        others = pairs & ~(1 << t)
        if others:
            return 6 << 20 | t << 16 | (others.bit_length() - 1) << 12
    if flush:
        return 5 << 20 | _TOP5[flush]
    high = _STRAIGHT[both]
    if high >= 0:
        return 4 << 20 | high << 16
    if trips:
        return 3 << 20 | t << 8 | _TOP5[both & ~(1 << t)] >> 12
    if pairs:
        p = pairs.bit_length() - 1
        rest_pairs = pairs & ~(1 << p)
        if rest_pairs:
            p2 = rest_pairs.bit_length() - 1
            kick = both & ~(1 << p) & ~(1 << p2)
            return 2 << 20 | p << 12 | p2 << 8 | (kick.bit_length() - 1) << 4
        return 1 << 20 | p << 12 | _TOP5[both & ~(1 << p)] >> 8
    return _TOP5[both]


rank7 = rank_hand


def hand_class(c1, c2):
    """Two cards -> class name like 'AKs' (ranks.py names, A first)."""
    hi, lo = max(c1 >> 2, c2 >> 2), min(c1 >> 2, c2 >> 2)
    if hi == lo:
        return RANK_CHARS[hi] * 2
    return RANK_CHARS[hi] + RANK_CHARS[lo] + ('s' if c1 & 3 == c2 & 3 else 'o')


def class_combos(name):
    """All concrete two-card combos (as int pairs) of a class name such as 'AKs', 'QQ', 'T9o'."""
    if type(name) is not str or len(name) not in (2, 3) or name[0] not in RANK_CHARS or name[1] not in RANK_CHARS:
        raise ValueError(f'"{name}" is not a hand class.')
    a, b = RANK_CHARS.index(name[0]), RANK_CHARS.index(name[1])
    if len(name) == 2:
        if a != b:
            raise ValueError(f'"{name}" is not a hand class.')
        return [(a * 4 + s, a * 4 + t) for s, t in combinations(range(4), 2)]
    if a == b or name[2] not in 'so' or a < b:
        raise ValueError(f'"{name}" is not a hand class.')
    if name[2] == 's':
        return [(a * 4 + s, b * 4 + s) for s in range(4)]
    return [(a * 4 + s, b * 4 + t) for s in range(4) for t in range(4) if s != t]
