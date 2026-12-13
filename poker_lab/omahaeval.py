"""Fast pure-Python Omaha hand evaluation: exactly two hole cards and exactly three board cards.

Cards are the ints of `fasteval` (rank * 4 + suit, ranks 2..A = 0..12, suits c d h s = 0..3).

High: `high_rank(hole, board)` is the best five-card hand made of exactly two of the hole cards (4, 5 or 6 of
them) and exactly three of the board cards (3, 4 or 5 on the board). It is built from `fasteval.rank_hand` on the
five-card hands, so a bigger int is a better hand, equal ints tie, and the top four bits above bit 20 are the
category (0 high card ... 8 straight flush). The ten board triples (or fewer on an earlier street) are computed once
per board with `board_triples` and can be passed in again for every hand dealt against that board.

Low (eight or better, for PLO8 and Big O): `low_rank(hole, board)` is the best A-5 low made of exactly two hole and
exactly three board cards, all five of different ranks and all eight or lower (ace low; straights and flushes do not
count against a low). It returns an int where a SMALLER int is a better low, equal ints tie, and None when the hand
has no qualifying low. Ordering and ties for both halves are checked against PokerKit in tests/test_omahaeval.py.
"""
from itertools import combinations

from .fasteval import rank_hand

GAMES = {                              # key: (hole cards, hi-lo)
    'plo': (4, False), 'plo5': (5, False), 'plo6': (6, False), 'plo8': (4, True), 'bigo': (5, True),
}
CATEGORIES = ('High card', 'Pair', 'Two pair', 'Three of a kind', 'Straight', 'Flush', 'Full house',
              'Four of a kind', 'Straight flush')


def category(rank):
    return CATEGORIES[rank >> 20]


def board_triples(board):
    """Every way to take exactly three of the board cards (1 for a flop, 4 for a turn, 10 for a river)."""
    return list(combinations(board, 3))


def hole_pairs(hole):
    return list(combinations(hole, 2))


def high_rank(hole, board, triples=None, pairs=None):
    """Best exactly-two-from-hole, exactly-three-from-board five-card hand as a rank int (bigger is better)."""
    if len(board) < 3:
        raise ValueError('An Omaha hand needs at least three board cards')
    triples = triples if triples is not None else board_triples(board)
    pairs = pairs if pairs is not None else hole_pairs(hole)
    best = -1
    for a, b in pairs:
        for t in triples:
            r = rank_hand((a, b) + t)
            if r > best:
                best = r
    return best


# ------------------------------------------------------------------ low
def _low_bit(card):
    """Bit for an eight-or-better low card (ace = bit 0, deuce = bit 1 ... eight = bit 7); 0 if it cannot be in a low."""
    r = card >> 2
    v = 0 if r == 12 else r + 1
    return 1 << v if v <= 7 else 0


def _low_key(mask):
    """Order key of a five-card low from its rank mask: compare the highest card first. Smaller is better."""
    key = 0
    for v in range(7, -1, -1):
        if mask >> v & 1:
            key = key << 3 | v
    return key


_LOW_KEY = {m: _low_key(m) for m in range(256) if m.bit_count() == 5}


def board_low_masks(board):
    """Rank masks of the board triples that could be part of a low (three different ranks, all eight or lower)."""
    out = []
    for t in combinations(board, 3):
        m = 0
        for c in t:
            bit = _low_bit(c)
            if not bit or m & bit:
                m = 0
                break
            m |= bit
        if m:
            out.append(m)
    return list(set(out))


def hole_low_masks(hole):
    out = []
    for a, b in combinations(hole, 2):
        ba, bb = _low_bit(a), _low_bit(b)
        if ba and bb and ba != bb:
            out.append(ba | bb)
    return list(set(out))


def low_rank(hole, board, board_masks=None, hole_masks=None):
    """Best eight-or-better low (smaller int is better) or None when there is no qualifying low."""
    if len(board) < 3:
        raise ValueError('An Omaha hand needs at least three board cards')
    bm = board_masks if board_masks is not None else board_low_masks(board)
    hm = hole_masks if hole_masks is not None else hole_low_masks(hole)
    best = None
    for h in hm:
        for t in bm:
            if not h & t:
                k = _LOW_KEY[h | t]
                if best is None or k < best:
                    best = k
    return best


def describe_low(key):
    """Readable low such as '7-5-4-2-A' from a `low_rank` key."""
    if key is None:
        return 'no low'
    out = []
    for shift in range(12, -1, -3):
        v = key >> shift & 7
        out.append('A' if v == 0 else str(v + 1))
    return '-'.join(out)
