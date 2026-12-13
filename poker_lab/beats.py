"""What beats you: how many two-card (or Omaha) holdings an opponent could have are ahead of, level with or behind your
hand right now, with the hand each of the better ones makes.

This is counting, not a solution. It looks at the cards you hold and the board and nothing else: no betting, no ranges
unless you type one, and no card of any other player. It never says what to do and nothing here calls any game or spot
solved or optimal.

* Hold'em (two hole cards, a shared board, high hand only): every holding is counted exactly, with `fasteval`.
* Omaha without a low half (4 to 6 hole cards, exactly two used): the holdings are too many to count on every step, so a
  seeded random sample is taken and shares are reported, labelled sampled. Hi-lo, stud and draw games get no panel.
* A range (Hold'em only): the same count inside the range, and the hand's all-in equity against it from `rangeequity`.

Cards are text like "Qs" or "Td" at the edges and `fasteval` ints (rank * 4 + suit) inside.
"""
from collections import Counter
from itertools import combinations
from math import comb, sqrt
from random import Random

from pokerkit import OmahaHoldemHand, StandardHighHand

from . import fasteval, omahaeval, rangeequity, ranges, variants
from .fasteval import rank_hand

TYPES = ("Straight flush", "Four of a kind", "Full house", "Flush", "Straight", "Three of a kind", "Two pair", "One pair",
         "High card")                                    # rank order, best first; the category of a rank int is 8 - index
MAX_EXAMPLES = 3
SAMPLE_EVALS = 70_000        # Omaha: five-card evaluations (plus a little set-up each) one request may use, which sets the sample size
SAMPLE_MIN = 300
SAMPLE_MAX = 4000
VERSION = 1                  # bump when a number this module produces can change

PREFLOP_NOTE = ("Before the flop this counts hands that are ahead of yours right now (a higher pair, or a better high-card hand). "
                "That is not the same as hands that are favourites: ace-king offsuit is behind a pair of queens right now and "
                "still wins about 43% of the time.")
ALL_HOLDINGS_NOTE = ("This counts every two-card holding as equally likely, including hands nobody would play that way. "
                     "Type a range for your opponent in the range field to count inside it instead.")


class BeatsError(ValueError):
    pass


# ---------- which games ----------
def kind_of(variant):
    """'holdem', 'omaha', or None when the game gets no panel."""
    if variant.family != "board" or not variant.board or variant.draw_after_flop or variant.kuhn or variant.board_cards != 5:
        return None
    if variant.discard_at or variant.use_at_most:        # Pineapple: three hole cards held, two (or at most two) used: not a two-card count
        return None
    if variant.hole_cards == 2 and variant.hand_types == (StandardHighHand,):
        return "holdem"
    if 4 <= variant.hole_cards <= 6 and variant.hand_types == (OmahaHoldemHand,):
        return "omaha"
    return None


def why_not(variant):
    if variant.short:
        return (f"{variant.name} is played with a 36-card deck and its own hand ranking (a flush beats a full house). A count of the hands that "
                "beat yours would be a 52-card Hold'em count, so nothing is shown.")
    if variant.family == "stud":
        return f"{variant.name} is a stud game: its hands are built from up and down cards over several rounds, so this count does not apply."
    if variant.discard_at or variant.use_at_most:
        return (f"{variant.name} is played with three hole cards of which two count at the showdown"
                + (", and you discard one before the hand is two cards" if variant.discard_at else ", and the best two can change with every board card")
                + ". A count of the hands that beat yours would be a Hold'em count for the wrong number of cards, so nothing is shown.")
    if variant.family == "draw" or variant.draw_after_flop:
        return f"{variant.name} has draws, so the cards you hold now are not the cards you will show down. This count does not apply."
    if len(variant.hand_types) > 1:
        return (f"{variant.name} splits the pot between a high and a low hand. A hand that is ahead for the high half can lose "
                "the low half, so one count would mean something else. Nothing is shown.")
    return f"{variant.name} is not a game this count covers (it needs a shared board and two to six hole cards)."


def game_of(game):
    if isinstance(game, variants.Variant):
        return game
    if type(game) is not str or game not in variants.VARIANTS:
        raise BeatsError("That game is not known.")
    return variants.VARIANTS[game]


# ---------- cards ----------
def card(text):
    if type(text) is not str:
        raise BeatsError(f"{text!r} is not a card (use a rank and a suit, like Kh or 9s)")
    t = text.strip()
    t = "T" + t[2:] if t.startswith("10") else t
    if len(t) != 2 or t[0].upper() not in fasteval.RANK_CHARS or t[1].lower() not in fasteval.SUIT_CHARS:
        raise BeatsError(f"{text!r} is not a card (use a rank and a suit, like Kh or 9s)")
    return fasteval.card(t[0].upper() + t[1].lower())


def cards_of(value, what):
    if value is None:
        return []
    if type(value) is str:
        value = value.replace(",", " ").split()
    if type(value) is not list:
        raise BeatsError(f"The {what} must be a list of cards")
    return [card(t) for t in value]


def names(cs):
    return [fasteval.card_name(c) for c in cs]


# ---------- counting ----------
def _category(rank):
    return 8 - (rank >> 20)          # index into TYPES


def _number(x):
    """A whole number as an int, anything else rounded to two places (weighted range counts)."""
    return int(round(x)) if abs(x - round(x)) < 1e-9 else round(x, 2)


def _examples(by_class, index):
    """Up to three classes of the type, the ones with most combinations first, then the higher hand."""
    rows = sorted((-count, -hi, -lo, -suited, name) for (cat, name, hi, lo, suited), count in by_class.items() if cat == index)
    return [r[4] for r in rows[:MAX_EXAMPLES]]


def _class_key(a, b):
    hi, lo = max(a >> 2, b >> 2), min(a >> 2, b >> 2)
    return fasteval.hand_class(a, b), hi, lo, int(a & 3 == b & 3 and hi != lo)


def count_holdem(hole, board, holdings=None):
    """Exact count of the two-card holdings (all of them, or `holdings`: (a, b, weight) triples) that are ahead of, level
    with and behind `hole` on `board`. Returns the tallies, weighted by `holdings`' weights (1 for all of them)."""
    used = set(hole) | set(board)
    if holdings is None:
        rest = [c for c in range(52) if c not in used]
        holdings = [(a, b, 1.0) for a, b in combinations(rest, 2)]
    mine = rank_hand(list(hole) + list(board))
    ahead = tied = behind = 0.0
    types = Counter()
    by_class = Counter()
    for a, b, w in holdings:
        r = rank_hand([a, b] + board)
        if r > mine:
            ahead += w
            index = _category(r)
            types[index] += w
            key = _class_key(a, b)
            by_class[(index, *key)] += w
        elif r == mine:
            tied += w
        else:
            behind += w
    return ahead, tied, behind, types, by_class


def _type_rows(types, by_class, scale=1):
    rows = []
    for index, label in enumerate(TYPES):
        if types.get(index):
            rows.append({"type": label, "count": _number(types[index] * scale), "examples": _examples(by_class, index)})
    return rows


def sample_size(variant, board_len):
    evals = comb(variant.hole_cards, 2) * comb(board_len, 3)
    return max(SAMPLE_MIN, min(SAMPLE_MAX, SAMPLE_EVALS // (evals + 10)))


def count_omaha(variant, hole, board, seed):
    rest = [c for c in range(52) if c not in set(hole) | set(board)]
    n = variant.hole_cards
    triples, pairs = omahaeval.board_triples(board), omahaeval.hole_pairs(hole)
    mine = omahaeval.high_rank(hole, board, triples, pairs)
    size = sample_size(variant, len(board))
    rng = Random(seed)
    ahead = tied = 0
    types = Counter()
    for _ in range(size):
        theirs = rng.sample(rest, n)
        r = omahaeval.high_rank(theirs, board, triples, omahaeval.hole_pairs(theirs))
        if r > mine:
            ahead += 1
            types[_category(r)] += 1
        elif r == mine:
            tied += 1
    return size, ahead, tied, types, comb(len(rest), n)


def _seed(game, hole, board, seed):
    return seed if seed is not None else f"beats|{VERSION}|{game}|{' '.join(map(str, hole))}|{' '.join(map(str, board))}"


# ---------- against a range ----------
def against_range(text, hole, board):
    """Counts inside the typed range (Hold'em), and the hand's all-in equity against it."""
    if type(text) is not str:
        raise BeatsError("The range must be text, like KK+, AKs, AKo")
    try:
        parsed = ranges.parse_range(text)
    except ValueError as exc:
        raise BeatsError(str(exc)) from None
    if not parsed:
        raise BeatsError("That range is empty. Type some hands, like KK+, AKs, AKo")
    used = set(hole) | set(board)
    whole = sum(w * ranges.combos_of(name) for name, w in parsed.items())
    live = []
    for name, w in parsed.items():
        for a, b in fasteval.class_combos(name):
            if a not in used and b not in used:
                live.append((a, b, w))
    remaining = sum(w for _, _, w in live)
    if not live:
        raise BeatsError("Every combination in that range uses a card you hold or a card on the board, so none remain.")
    ahead, tied, behind, _, _ = count_holdem(hole, board, live)
    out = {"text": ranges.format_range(parsed), "classes": len(parsed), "combos": _number(whole), "remaining": _number(remaining),
           "blocked": _number(whole - remaining), "ahead": _number(ahead), "tied": _number(tied), "behind": _number(behind),
           "equity": None, "equity_error": None}
    try:
        result = rangeequity.equity(None, parsed, names(board), 0, hero=list(hole))
    except ValueError as exc:
        out["equity_error"] = str(exc)
        return out
    out["equity"] = {"pct": round(result["equity"]["a"] * 100, 1), "method": result["method"], "exact": result["exact"],
                     "samples": result["samples"], "se_pct": round(result["se"] * 100, 2), "note": result["note"]}
    return out


# ---------- the whole answer ----------
def analyse(game, hole, board, range_text=None, seed=None):
    variant = game_of(game)
    kind = kind_of(variant)
    if kind is None:
        raise BeatsError(why_not(variant))
    key = game if type(game) is str else variant.key
    hole, board = cards_of(hole, "hole cards"), cards_of(board, "board")
    if len(hole) != variant.hole_cards:
        raise BeatsError(f"{variant.name} hands have {variant.hole_cards} hole cards (got {len(hole)}).")
    if len(board) not in ((0, 3, 4, 5) if kind == "holdem" else (3, 4, 5)):
        raise BeatsError("The board needs " + ("0, 3, 4 or 5 cards" if kind == "holdem" else "3, 4 or 5 cards: an Omaha hand has no value before the flop")
                         + f" (got {len(board)}).")
    seen = {}
    for c in hole + board:
        if c in seen:
            raise BeatsError(f"The card {fasteval.card_name(c)} appears twice.")
        seen[c] = True
    if range_text is not None and type(range_text) is str and not range_text.strip():
        range_text = None
    street = {0: "preflop", 3: "flop", 4: "turn", 5: "river"}[len(board)]
    out = {"game": key, "kind": kind, "street": street, "hole": names(hole), "board": names(board), "range": None, "version": VERSION}
    if kind == "holdem":
        ahead, tied, behind, types, by_class = count_holdem(hole, board)
        total = int(ahead + tied + behind)
        out.update({"sampled": False, "method": "exact", "total": total, "ahead": int(ahead), "tied": int(tied), "behind": int(behind),
                    "ahead_pct": round(ahead / total * 100, 1), "by_type": _type_rows(types, by_class)})
        out["notes"] = ([PREFLOP_NOTE] if not board else []) + [ALL_HOLDINGS_NOTE]
        if range_text is not None:
            out["range"] = against_range(range_text, hole, board)
        return out
    if range_text is not None:
        raise BeatsError("Counting against a range is for Hold'em. Omaha hands are shown as a sample.")
    size, ahead, tied, types, total = count_omaha(variant, hole, board, _seed(key, hole, board, seed))
    share = ahead / size
    out.update({"sampled": True, "method": "sampled", "total": total, "sample": size, "ahead": None, "tied": None, "behind": None,
                "ahead_pct": round(share * 100, 1), "tied_pct": round(tied / size * 100, 1),
                "behind_pct": round((size - ahead - tied) / size * 100, 1), "se_pct": round(sqrt(share * (1 - share) / size) * 100, 1),
                "by_type": [{"type": label, "count": None, "pct": round(types[i] / size * 100, 1), "examples": []}
                            for i, label in enumerate(TYPES) if types.get(i)]})
    out["notes"] = [f"Sampled: {size:,} holdings drawn at random from the {total:,} that are possible, high hand only, so these are shares "
                    f"(about ±{2 * out['se_pct']:.1f} points either way), not counts. The same cards give the same sample. "
                    "Every holding is treated as equally likely, including hands nobody would play."]
    return out


def route(data):
    """POST /api/beats: {game, hole, board, range?, seed?} -> the numbers above, or an error that says what is wrong."""
    if type(data) is not dict:
        raise BeatsError("A JSON object is needed")
    seed = data.get("seed")
    if seed is not None and (type(seed) is not int or not 0 <= seed < 2 ** 53):
        raise BeatsError("seed must be a whole number from 0 to 2^53 - 1")
    return analyse(data.get("game"), data.get("hole"), data.get("board"), data.get("range"), seed)
