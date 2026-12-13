"""Hand strength groups for the Win rate page (docs/WINRATE2_SPEC.md, item 2): what a Hold'em hand is on one street, in plain groups.

No new hand evaluator: the best five of the seven cards comes from the site's own ranking (`fasteval.rank_hand`, the one the beats panel and the table bots use); this module only
names the group from that result and from where the player's cards sit among the board's. Draws are counted by outs with the same ranking: a draw is a card to come that turns the
hand into a straight or a flush that the board alone does not make. The groups, best first:

    full_house (full house or better), flush, straight, trips (a set, or three of a kind), two_pair, overpair, pair_top, pair_middle, pair_bottom,
    draw_combo, draw_flush, draw_oesd, draw_gutshot, overcards, nothing

* A made hand is the best five of the seven cards, whether or not the board plays it, except that a pair which is on the board alone is not a pair of the player's own.
* A pair of the player's own: a pocket pair above every board card is an overpair; a pocket pair below the highest board card is a middle pair, or a bottom pair when it is under every
  board card; a hole card matching the highest board rank is top pair, the lowest board rank bottom pair, any other board rank middle pair.
* A pair and a draw together is counted as the pair (the made hand wins the group).
* Draw only: no pair of the player's own and a card to come that makes a straight or flush. Flush draw: four cards of a suit with at least one in the hand. Open-ended: two or more
  ranks complete a straight. Gutshot: one rank does. Combo: a flush draw together with a straight draw. There are no draws on the river.
* Ace-high / overcards: nothing above, and a hole card higher than every board card. Nothing: none of the above.
"""
from . import fasteval, omahaeval

VERSION = 2
GROUPS = (                                     # code, label, group heading
    ("full_house", "Full house or better", "Full house or better"),
    ("flush", "Flush", "Flush"),
    ("straight", "Straight", "Straight"),
    ("trips", "Set or three of a kind", "Set or trips"),
    ("two_pair", "Two pair", "Two pair"),
    ("overpair", "Overpair", "Overpair"),
    ("pair_top", "Top pair", "Pair"),
    ("pair_middle", "Middle pair", "Pair"),
    ("pair_bottom", "Bottom pair", "Pair"),
    ("draw_combo", "Combo draw (flush and straight)", "Draw only"),
    ("draw_nutflush", "Nut flush draw", "Draw only"),
    ("draw_flush", "Flush draw", "Draw only"),
    ("draw_wrap", "Wrap (13 or more outs)", "Draw only"),
    ("draw_oesd", "Open-ended straight draw", "Draw only"),
    ("draw_gutshot", "Gutshot", "Draw only"),
    ("overcards", "Ace-high or overcards", "No pair, no draw"),
    ("nothing", "Nothing", "No pair, no draw"),
)
CODES = tuple(g[0] for g in GROUPS)
OMAHA_ONLY = ("draw_nutflush", "draw_wrap")                    # groups only an Omaha hand can be in
HOLDEM_CODES = tuple(c for c in CODES if c not in OMAHA_ONLY)
LABEL = {g[0]: g[1] for g in GROUPS}
HEADING = {g[0]: g[2] for g in GROUPS}
MISSED = {"nothing": "Missed nothing", "overcards": "Missed overcards"}      # no pair and no draw: the label of a hand in the list carries "missed"
STREETS = ("flop", "turn", "river")


OMAHA_NOTE = ("Omaha: exactly two of your hole cards and exactly three board cards make the hand, with the site's own Omaha evaluator (omahaeval). Nut flush draw and wrap exist only for Omaha "
              "hands. Draws are counted by brute force: every card still unseen to you is tried, and the hand it would make is read with the same evaluator.")


def label_of(code):
    """The label of one group."""
    return LABEL.get(code, "")


def value_label(code):
    """The 'Hand value' of a hand in the list: the group on the last street the player saw, prefixed 'missed' when it was no pair and no draw."""
    return MISSED.get(code) or LABEL.get(code, "")


def _draw(hole, board):
    """The draw group of a hand with no pair of its own on the flop or the turn, or None."""
    used = set(hole) | set(board)
    flush = False
    straight = set()
    for c in range(52):
        if c in used:
            continue
        after = fasteval.rank_hand(hole + board + [c]) >> 20
        if after not in (4, 5, 8):
            continue
        alone = fasteval.rank_hand(board + [c]) >> 20 if len(board) + 1 >= 5 else 0
        if after <= alone:
            continue                                     # the board makes it by itself
        if after in (5, 8):
            flush = True
        if after in (4, 8):
            straight.add(c >> 2)
    if flush and straight:
        return "draw_combo"
    if flush:
        return "draw_flush"
    if len(straight) >= 2:
        return "draw_oesd"
    if straight:
        return "draw_gutshot"
    return None


def classify(hole, board):
    """The group of a two-card hand on a board of three to five cards. `hole` and `board` are lists of cards like 'Ah' (or fasteval ints). Returns a code of CODES."""
    hc = [c if isinstance(c, int) else fasteval.card(c) for c in hole]
    bc = [c if isinstance(c, int) else fasteval.card(c) for c in board]
    if len(hc) != 2 or not 3 <= len(bc) <= 5:
        raise ValueError("a hand needs two hole cards and a board of three to five cards")
    made = fasteval.rank_hand(hc + bc) >> 20                       # 0 high card .. 8 straight flush
    if made >= 6:
        return "full_house"
    if made == 5:
        return "flush"
    if made == 4:
        return "straight"
    if made == 3:
        return "trips"
    if made == 2:
        return "two_pair"
    hole_ranks, board_ranks = [c >> 2 for c in hc], [c >> 2 for c in bc]
    if made == 1:
        if hole_ranks[0] == hole_ranks[1]:
            r = hole_ranks[0]
            if r > max(board_ranks):
                return "overpair"
            return "pair_bottom" if r < min(board_ranks) else "pair_middle"
        matched = [r for r in hole_ranks if r in board_ranks]
        if matched:
            ranks = sorted(set(board_ranks))
            r = matched[0]
            return "pair_top" if r == ranks[-1] else "pair_bottom" if r == ranks[0] else "pair_middle"
        # the pair is on the board alone: the player has no pair of their own
    if len(bc) < 5:
        draw = _draw(hc, bc)
        if draw:
            return draw
    return "overcards" if max(hole_ranks) > max(board_ranks) else "nothing"


# ---------------------------------------------------------------- Omaha: exactly two hole cards and exactly three board cards
def _own_pair_rank(hole_ranks, board_ranks):
    """The rank of the highest pair of the player's own among: two hole cards of one rank (a pocket pair), or a hole card matching a board rank. None when there is none (a pair on the
    board alone is not the player's own)."""
    seen, found = set(), []
    for r in hole_ranks:
        if r in seen:
            found.append(("pocket", r))
        seen.add(r)
        if r in board_ranks:
            found.append(("board", r))
    if not found:
        return None
    return max(found, key=lambda f: (f[1], f[0] == "pocket"))


def omaha_outs(hole, board):
    """{'flush': n, 'straight': n, 'straight_ranks': n, 'nut': bool}: the unseen cards that turn the hand (exactly two hole cards, exactly three board cards) into a flush or a straight, found by
    trying every unseen card with the site's Omaha evaluator. A card that makes both is counted as a flush out. `nut` is true when one of the player's cards of a suit that has a flush out is
    the highest card of that suit not on the board. Meant for the flop and the turn."""
    used = set(hole) | set(board)
    flush = straight = 0
    ranks, suits = set(), set()
    triples = None
    for c in range(52):
        if c in used:
            continue
        after = omahaeval.high_rank(hole, board + [c]) >> 20
        if after in (5, 8):
            flush += 1
            suits.add(c & 3)
        elif after == 4:
            straight += 1
            ranks.add(c >> 2)
    nut = False
    for suit in suits:
        top = next(r for r in range(12, -1, -1) if r * 4 + suit not in board)
        nut = nut or (top * 4 + suit) in hole
    return {"flush": flush, "straight": straight, "straight_ranks": len(ranks), "nut": nut}


def classify_omaha(hole, board):
    """The group of an Omaha hand (four to six hole cards, 'Ah' or fasteval ints) on a board of three to five cards: the same groups as `classify`, by the Omaha rule, with a nut flush draw
    and a wrap (13 or more straight outs) among the draws."""
    hc = [c if isinstance(c, int) else fasteval.card(c) for c in hole]
    bc = [c if isinstance(c, int) else fasteval.card(c) for c in board]
    if not 4 <= len(hc) <= 6 or not 3 <= len(bc) <= 5:
        raise ValueError("an Omaha hand needs four to six hole cards and a board of three to five cards")
    made = omahaeval.high_rank(hc, bc) >> 20
    if made >= 6:
        return "full_house"
    if made == 5:
        return "flush"
    if made == 4:
        return "straight"
    if made == 3:
        return "trips"
    if made == 2:
        return "two_pair"
    hole_ranks, board_ranks = [c >> 2 for c in hc], [c >> 2 for c in bc]
    own = _own_pair_rank(hole_ranks, board_ranks)
    if made == 1 and own is not None:
        kind, r = own
        if kind == "pocket" and r > max(board_ranks):
            return "overpair"
        if kind == "pocket":
            return "pair_bottom" if r < min(board_ranks) else "pair_middle"
        ranks = sorted(set(board_ranks))
        return "pair_top" if r == ranks[-1] else "pair_bottom" if r == ranks[0] else "pair_middle"
    if len(bc) < 5:
        outs = omaha_outs(hc, bc)
        if outs["flush"] and outs["straight"]:
            return "draw_combo"
        if outs["flush"]:
            return "draw_nutflush" if outs["nut"] else "draw_flush"
        if outs["straight"] >= 13:
            return "draw_wrap"
        if outs["straight_ranks"] >= 2:
            return "draw_oesd"
        if outs["straight_ranks"] == 1:
            return "draw_gutshot"
    return "overcards" if max(hole_ranks) > max(board_ranks) else "nothing"


def low_made(hole, board):
    """True when the hand makes a qualifying eight-or-better low with exactly two hole cards and three board cards (the site's Omaha low evaluator)."""
    hc = [c if isinstance(c, int) else fasteval.card(c) for c in hole]
    bc = [c if isinstance(c, int) else fasteval.card(c) for c in board]
    return omahaeval.low_rank(hc, bc) is not None
