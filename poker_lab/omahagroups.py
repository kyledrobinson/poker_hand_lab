"""Starting-hand groups for Omaha hands on the Win rate page (docs/WINRATE3_SPEC.md, item 1): a 13 x 13 grid cannot show four, five or six cards, so the Pre-flop tab shows a table by
group instead. A group is a definition applied to the hole cards; nothing here judges a hand. The page shows every definition (`ROWS` and `NOTES`).

A hand can be in several groups at once (AA with KK is in "AA", "KK" and "double-paired"; the pair groups, the suit groups and the connection groups are three separate ways of cutting
the same hands, and "ace-high suited" cuts across all of them), so the rows of the table are not shares of one whole. The cross of pair group and suitedness uses one pair group per
hand (`MAIN_ROWS`: double-paired first, then the highest pair), so the cells of that matrix do add up to every hand.

The groups of a hand are kept as a short text of tokens in `hand_facts.omaha_groups` (played.db migration 27), for example "p_aa p_dbl m_dbl s_ds c_x a_suited"; the page counts them with SQL.
Definitions, with the hole cards of four, five or six cards:
* Pairs: a pair is two hole cards of one rank. AA: at least two aces. KK: at least two kings. Other high pair: a pair of queens, jacks or tens. Low pair: a pair of nines or lower.
  Double-paired: two different ranks each held at least twice. No pair: no rank held twice.
* Suitedness counts the suits held at least twice. Double-suited: two or more such suits (2+2, or 3+2, 2+2+2 and so on). Single-suited: exactly one (2+1+1, 3+1, 4). Rainbow: none
  (four cards, four suits; with five or six cards some suit must repeat, so rainbow is only possible with four).
* Connectedness: the narrowest run of ranks that holds four of your different ranks (the ace counts high and low). Rundown, no gap: four different ranks in a row (such as 9-8-7-6).
  One gap: four different ranks inside five (9-8-7-5). Two gaps: inside six (9-8-6-5). Disconnected: no four different ranks fit inside six, which includes every hand with fewer than
  four different ranks (a paired hand of four cards).
* Ace-high suited: an ace and at least one more card of the same suit (the ace is the top card of that suit).
"""
from collections import Counter
from itertools import combinations

RANK_CHARS = "23456789TJQKA"

# (token, section, label, one-line definition)
ROWS = (
    ("p_aa", "Pairs", "AA", "At least two aces."),
    ("p_kk", "Pairs", "KK", "At least two kings."),
    ("p_hi", "Pairs", "Other high pair (QQ, JJ, TT)", "A pair of queens, jacks or tens."),
    ("p_lo", "Pairs", "Low pair (99 and lower)", "A pair of nines or lower."),
    ("p_dbl", "Pairs", "Double-paired", "Two different ranks each held at least twice."),
    ("m_none", "Pairs", "No pair", "No rank held twice."),
    ("s_ds", "Suitedness", "Double-suited", "Two or more suits each held at least twice."),
    ("s_ss", "Suitedness", "Single-suited", "Exactly one suit held at least twice."),
    ("s_rb", "Suitedness", "Rainbow", "No suit held twice (only possible with four cards)."),
    ("c_0", "Connectedness", "Rundown, no gap", "Four different ranks in a row, such as 9-8-7-6 (the ace counts high or low)."),
    ("c_1", "Connectedness", "Rundown, one gap", "Four different ranks inside five, such as 9-8-7-5."),
    ("c_2", "Connectedness", "Rundown, two gaps", "Four different ranks inside six, such as 9-8-6-5."),
    ("c_x", "Connectedness", "Disconnected", "No four different ranks fit inside six (a hand with fewer than four different ranks is here)."),
    ("a_suited", "Ace-high suited", "Ace-high suited", "An ace and at least one more card of the same suit."),
)
LABEL = {r[0]: r[2] for r in ROWS}
TOKENS = tuple(r[0] for r in ROWS)
MAIN_ROWS = (("m_dbl", "Double-paired"), ("m_aa", "AA"), ("m_kk", "KK"), ("m_hi", "Other high pair"), ("m_lo", "Low pair"), ("m_none", "No pair"))
SUIT_COLUMNS = (("s_ds", "Double-suited"), ("s_ss", "Single-suited"), ("s_rb", "Rainbow"))
MAIN_TOKENS = tuple(t for t, _ in MAIN_ROWS)
ALL_TOKENS = frozenset(TOKENS) | frozenset(MAIN_TOKENS)
NOTES = [
    "A hand can be in more than one group: AA with KK is in AA, in KK and in double-paired, and any hand can be both in a suit group and in ace-high suited. The rows of one section "
    "(pairs, suitedness, connectedness) are three different ways of cutting the same hands, so they are not shares of one whole.",
    "The table that crosses pair group and suitedness puts every hand in one pair row only: double-paired if it has two pairs, otherwise its highest pair (AA, then KK, then another high "
    "pair, then a low pair), otherwise no pair. Its cells add up to all the hands.",
    "Groups are worked out from your own hole cards by the definitions above, never from outside tables. They name what you held; they say nothing about how the hand was played.",
]


def _span(ranks):
    """Narrowest span (highest minus lowest plus one) of four of these different ranks, the ace counting high and low; None with fewer than four."""
    distinct = set(ranks)
    if len(distinct) < 4:
        return None
    best = None
    low_ace = {(-1 if r == 12 else r) for r in distinct}
    for pool in (distinct, low_ace):
        for four in combinations(sorted(pool), 4):
            span = four[-1] - four[0] + 1
            if best is None or span < best:
                best = span
    return best


def groups_of(hole):
    """The tokens of one starting hand, hole cards written like 'Ah' (four to six of them): a list in the order of `TOKENS` followed by the one main pair token."""
    if not 4 <= len(hole) <= 6:
        raise ValueError("an Omaha starting hand has four to six hole cards")
    ranks = [RANK_CHARS.index(c[0]) for c in hole]
    suits = [c[1] for c in hole]
    counts = Counter(ranks)
    paired = sorted((r for r, n in counts.items() if n >= 2), reverse=True)
    out = []
    if 12 in paired:
        out.append("p_aa")
    if 11 in paired:
        out.append("p_kk")
    if any(8 <= r <= 10 for r in paired):
        out.append("p_hi")
    if any(r <= 7 for r in paired):
        out.append("p_lo")
    if len(paired) >= 2:
        out.append("p_dbl")
    suited = sum(1 for n in Counter(suits).values() if n >= 2)
    out.append("s_ds" if suited >= 2 else "s_ss" if suited == 1 else "s_rb")
    span = _span(ranks)
    out.append("c_0" if span == 4 else "c_1" if span == 5 else "c_2" if span == 6 else "c_x")
    ace_suits = {s for r, s in zip(ranks, suits) if r == 12}
    if any(sum(1 for s in suits if s == a) >= 2 for a in ace_suits):
        out.append("a_suited")
    main = ("m_dbl" if len(paired) >= 2 else "m_aa" if 12 in paired else "m_kk" if 11 in paired else "m_hi" if any(8 <= r <= 10 for r in paired) else "m_lo" if paired else "m_none")
    out.append(main)
    return out


def text_of(hole):
    """The stored text of `groups_of` ('' for a hand that is not four to six cards)."""
    try:
        return " ".join(groups_of(hole))
    except (ValueError, KeyError, IndexError):
        return ""


def has(text, token):
    return token in text.split()
