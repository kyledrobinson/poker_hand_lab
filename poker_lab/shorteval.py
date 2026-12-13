"""Fast pure-Python ranking of Short Deck (6+) Hold'em hands, the 36-card game: the same order and ties as PokerKit's `ShortDeckHoldemHand`.

Cards are the ints of `fasteval` (rank * 4 + suit, ranks 2..A = 0..12), but only sixes to aces (ranks 4..12) exist in this game. The order is
PokerKit's, proven by tests/test_shortdeck_courchevel.py against `ShortDeckHoldemHand` over thousands of hands: straight flush, four of a kind,
FLUSH, FULL HOUSE, STRAIGHT, THREE OF A KIND, two pair, pair, high card. A flush beats a full house, a straight beats three of a kind, and A-6-7-8-9
is the lowest straight (a straight to the nine). The 52-card order of `fasteval.rank_hand` is NOT used for this game.
"""


def _tables():
    top5 = [0] * 512
    straight = [-1] * 512
    for mask in range(512):
        value, seen, shift = 0, 0, 16
        for r in range(8, -1, -1):
            if mask >> r & 1:
                value |= r << shift
                shift -= 4
                seen += 1
                if seen == 5:
                    break
        top5[mask] = value
        for high in range(8, 3, -1):
            window = 0b11111 << (high - 4)
            if mask & window == window:
                straight[mask] = high
                break
        else:
            if mask & 0b100001111 == 0b100001111:            # A-6-7-8-9, the lowest straight
                straight[mask] = 3
    return top5, straight


_TOP5, _STRAIGHT = _tables()


def rank_hand(cs):
    """Five to seven short-deck cards (fasteval codes) -> an int; bigger is better, equal ints tie."""
    s0 = s1 = s2 = s3 = 0
    for c in cs:
        bit = 1 << ((c >> 2) - 4)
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
    if flush:
        return 6 << 20 | _TOP5[flush]                        # a flush beats a full house here
    if trips:
        t = trips.bit_length() - 1
        others = pairs & ~(1 << t)
        if others:
            return 5 << 20 | t << 16 | (others.bit_length() - 1) << 12
    high = _STRAIGHT[both]
    if high >= 0:
        return 4 << 20 | high << 16                          # a straight beats three of a kind here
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
