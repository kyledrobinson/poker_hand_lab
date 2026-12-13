"""Draw maths for the draw games (2-7 Triple Draw, Badugi, Badacey, Badeucy): a hand named in the game's own terms,
exact counts for one draw, a seeded simulation for the later draws and for the showdown.

This is arithmetic and sampling, not a solution. Nobody has solved these games and nothing here says what to play. Every
number says what it is:

* counted exactly: every possible set of replacement cards from the cards you cannot see was enumerated;
* simulated: N seeded deals, with the margin of error (95%);
* "the bots' draw rule": the stated rule of thumb `mixed.keep_for_draw` gives the built-in bots (`fast_keep` below is the same
  rule on small integers, and the tests prove the two agree on thousands of hands).

Ranking is PokerKit's: every hand's rank is the `entry.index` of PokerKit's own hand type (lower is better), looked up once per
class of hand and cached. Only the choice of which cards of a badugi count, and the speed-ups, are written here; the tests check
them against PokerKit.

Cards are ints here: rank * 4 + suit, with the rank 0..12 for 2..A and the suit 0..3 for s, h, d, c.
"""
import json
import os
from bisect import bisect_left, bisect_right
from collections import Counter
from functools import lru_cache
from itertools import combinations, combinations_with_replacement
from math import comb, sqrt
from random import Random

from pokerkit import BadugiHand, RegularLowHand, StandardBadugiHand, StandardLowHand

from . import mixed
from .handmath import Budget

FACES = "23456789TJQKA"
SUITS = "shdc"
GAMES = ("td27", "badugi", "badacey", "badeucy")
HAND_TYPES = {"low_27": StandardLowHand, "low_a5": RegularLowHand, "badugi": BadugiHand, "badugi_high": StandardBadugiHand}
EXACT_LIMIT = 40000          # most replacement sets counted one by one for an option; more than this is simulated
SCREEN_SAMPLES = 160         # draws used to choose which options are worth counting
LAST_SAMPLES = 1500          # deals simulated for the figures "by the last draw"
SIM_SAMPLES = 20000          # deals simulated for a one-draw option too large to count
MAX_OPTIONS = 6
SHOWDOWN_MS_PER_DEAL = 0.012     # modelled cost of one showdown deal for one rival and one draw round (milliseconds)
SHOWDOWN_MIN = 300
SHOWDOWN_MAX = 3000
SHOWDOWN_CAP_MS = 500.0          # most one showdown simulation may spend
LEAN_MARGIN = 5.0                # points between the showdown chance and the price before the line leans either way
MODEL_VERSION = 1                # bump when a number this module produces can change
TABLE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "drawmath_badugi.json")


class DrawMathError(ValueError):
    pass


# ---------- cards ----------
def card(text):
    """'9s', '10s' or 'Ts' as an int."""
    text = str(text)
    face, suit = ("T", text[2:]) if text.startswith("10") else (text[:1], text[1:])
    if face not in FACES or suit not in SUITS:
        raise DrawMathError(f"{text!r} is not a card")
    return FACES.index(face) * 4 + SUITS.index(suit)


def text(c):
    return FACES[c >> 2] + SUITS[c & 3]


def cards_of(values, what="cards"):
    if type(values) is not list or not all(type(v) is str for v in values):
        raise DrawMathError(f"{what} must be a list of cards such as '9s'")
    out = [card(v) for v in values]
    if len(set(out)) != len(out):
        raise DrawMathError(f"{what} lists a card twice")
    return out


def game_info(game):
    """(cards, halves, ace_low-by-half, draws) of a draw game, from the shipped variant."""
    from .variants import VARIANTS
    if game not in GAMES:
        raise DrawMathError("Draw maths covers 2-7 Triple Draw, Badugi, Badacey and Badeucy")
    variant = VARIANTS[game]
    return variant, variant.rules.cards, tuple(variant.rules.rankings), variant.draws


# ---------- ranking (PokerKit's index, cached by class) ----------
def _flat_cards(ranks, suits):
    return "".join(FACES[r] + SUITS[s] for r, s in zip(ranks, suits))


@lru_cache(maxsize=None)
def _low_index(name, ranks, flush):
    """PokerKit's index and label of a five-card low hand with these (sorted) ranks."""
    groups, suits, seen = {}, [], []
    for r in ranks:
        g = groups.setdefault(r, len(groups))
        j = seen.count(r)
        seen.append(r)
        suits.append(0 if flush else (g + j) % 4)
    entry = HAND_TYPES[name].from_game(_flat_cards(ranks, suits)).entry
    return entry.index, entry.label.value


def low_key(name, cs):
    ranks = tuple(sorted(c >> 2 for c in cs))
    flush = name == "low_27" and len({c & 3 for c in cs}) == 1
    return _low_index(name, ranks, flush)[0]


@lru_cache(maxsize=None)
def _badugi_index(name, ranks):
    """PokerKit's index of a badugi of these distinct ranks (any suits, all different)."""
    return HAND_TYPES[name].from_game(_flat_cards(ranks, range(len(ranks)))).entry.index


_SUBSETS = {n: {s: [c for c in combinations(range(n), s)] for s in range(1, min(n, 4) + 1)} for n in range(1, 6)}


@lru_cache(maxsize=400000)
def _badugi_class(name, ranks, pattern):
    """The badugi index of the best badugi in cards with these ranks (sorted) and suit pattern (suits numbered by first
    appearance): the most cards of different ranks and suits, then PokerKit's order among those."""
    n = len(ranks)
    for size in range(min(n, 4), 0, -1):
        best = None
        for sub in _SUBSETS[n][size]:
            rs = [ranks[i] for i in sub]
            if len(set(rs)) != size or len({pattern[i] for i in sub}) != size:
                continue
            index = _badugi_index(name, tuple(sorted(rs)))
            if best is None or index < best:
                best = index
        if best is not None:
            return best
    raise DrawMathError("no badugi")


def badugi_key(name, cs):
    pairs = sorted(cs)
    seen = {}
    pattern = tuple(seen.setdefault(c & 3, len(seen)) for c in pairs)
    return _badugi_class(name, tuple(c >> 2 for c in pairs), pattern)


def key_of(name, cs):
    return badugi_key(name, cs) if name.startswith("badugi") else low_key(name, cs)


def best_badugi_cards(name, cs):
    """The cards that form the best badugi among `cs` (ints), the way PokerKit's `from_game` picks them: the first of equally
    good subsets in card order wins."""
    n = len(cs)
    best, found = None, None
    for size in range(min(n, 4), 0, -1):
        for sub in _SUBSETS[n][size]:
            chosen = [cs[i] for i in sub]
            if len({c >> 2 for c in chosen}) != size or len({c & 3 for c in chosen}) != size:
                continue
            index = _badugi_index(name, tuple(sorted(c >> 2 for c in chosen)))
            if best is None or index < best:
                best, found = index, chosen
        if found is not None:
            return found
    raise DrawMathError("no badugi")


# ---------- how many hands are worse: exact tables over every hand dealt at random ----------
_TABLES = {}


def _low_table(name):
    counts = Counter()
    for ranks in combinations_with_replacement(range(13), 5):
        mult = Counter(ranks)
        if max(mult.values()) > 4:
            continue
        ways = 1
        for m in mult.values():
            ways *= comb(4, m)
        if len(mult) == 5 and name == "low_27":
            counts[_low_index(name, ranks, True)[0]] += 4            # the four flushes of these five ranks
            counts[_low_index(name, ranks, False)[0]] += ways - 4
        else:
            counts[_low_index(name, ranks, False)[0]] += ways
    return counts


def _patterns(n):
    """Suit patterns of n cards, numbered by first appearance, with at most four suits."""
    def grow(prefix, used):
        if len(prefix) == n:
            yield tuple(prefix)
            return
        for s in range(min(used + 1, 4)):
            yield from grow(prefix + [s], max(used, s + 1))
    return list(grow([], 0))


def build_badugi_tables():
    """Count every hand of 4 and of 5 cards by badugi rank: for each multiset of ranks and each suit pattern, the number of
    hands is (injective suit choices) / (orderings of equal ranks). The totals are C(52, n)."""
    out = {}
    for name in ("badugi", "badugi_high"):
        for n in (4, 5):
            counts = Counter()
            patterns = _patterns(n)
            for ranks in combinations_with_replacement(range(13), n):
                mult = Counter(ranks)
                if max(mult.values()) > 4:
                    continue
                fact = 1
                for m in mult.values():
                    for i in range(2, m + 1):
                        fact *= i
                for pattern in patterns:
                    ok = True
                    for r, m in mult.items():
                        if m > 1:
                            idx = [pattern[i] for i in range(n) if ranks[i] == r]
                            if len(set(idx)) != m:
                                ok = False
                                break
                    if not ok:
                        continue
                    blocks = len(set(pattern))
                    inject = 1
                    for i in range(blocks):
                        inject *= 4 - i
                    counts[_badugi_class(name, ranks, pattern)] += inject // fact if inject % fact == 0 else inject / fact
            total = sum(counts.values())
            if total != comb(52, n):
                raise DrawMathError(f"badugi table {name}/{n}: {total} hands, expected {comb(52, n)}")
            out[f"{name}/{n}"] = sorted([int(k), int(v)] for k, v in counts.items())
    return out


def write_tables(path=TABLE_FILE):
    data = build_badugi_tables()
    payload = json.dumps({"version": MODEL_VERSION, "tables": data}, separators=(",", ":")).encode("utf-8")
    with open(path, "wb") as handle:
        handle.write(payload)
    return len(payload)


class Table:
    """Sorted rank indices with cumulative counts: how many random hands are worse than, tied with, a given rank."""

    def __init__(self, pairs):
        pairs = sorted(pairs)
        self.keys = [k for k, _ in pairs]
        self.cum = [0]
        for _, v in pairs:
            self.cum.append(self.cum[-1] + v)
        self.total = self.cum[-1]
        self.strength = {}

    def worse(self, key):
        return self.total - self.cum[bisect_right(self.keys, key)]

    def tied(self, key):
        i = bisect_left(self.keys, key)
        return self.cum[i + 1] - self.cum[i] if i < len(self.keys) and self.keys[i] == key else 0

    def beats(self, key):
        """Fraction of random hands that are worse, plus half of those tied: a single strength between 0 and 1."""
        s = self.strength.get(key)
        if s is None:
            s = self.strength[key] = (self.worse(key) + 0.5 * self.tied(key)) / self.total
        return s


def table(name, n):
    """The table of a ranking over every n-card hand (n is 5 for a low, 4 or 5 for a badugi)."""
    key = f"{name}/{n}"
    if key not in _TABLES:
        if name.startswith("badugi"):
            try:
                with open(TABLE_FILE, "rb") as handle:
                    data = json.loads(handle.read().decode("utf-8"))
                pairs = data["tables"][key]
            except (OSError, KeyError, ValueError):
                pairs = build_badugi_tables()[key]
            _TABLES[key] = Table(pairs)
        else:
            _TABLES[key] = Table(_low_table(name).items())
    return _TABLES[key]


# ---------- the bots' draw rule on small ints (the same rule as mixed.keep_for_draw; the tests compare them) ----------
def _bvalue(c, ace_low):
    r = c >> 2
    return (1 if ace_low else 14) if r == 12 else r + 2


def fast_keep(game, cs, draws_left):
    """The cards (ints, a sublist of `cs`) the built-in bots keep: see `mixed.keep_for_draw`."""
    variant, _, halves, _ = game_info(game)
    lead = halves[0]
    if lead.startswith("badugi"):
        ace_low = lead == "badugi"
        keep = best_badugi_cards(lead, cs)
        high = max(keep, key=lambda c: _bvalue(c, ace_low))
        if len(keep) == 4 and _bvalue(high, ace_low) > mixed.STAND_PAT_LIMIT.get(draws_left, 10):
            keep = [c for c in keep if c != high]
        elif len(keep) == 3 and _bvalue(high, ace_low) > mixed.THREE_CARD_LIMIT:
            keep = [c for c in keep if c != high]
        return keep
    ace_low = lead == "low_a5"
    value = lambda c: _bvalue(c, ace_low)
    label = _low_index(lead, tuple(sorted(c >> 2 for c in cs)), lead == "low_27" and len({c & 3 for c in cs}) == 1)[1]
    if label == "High card" and max(value(c) for c in cs) <= mixed.LOW_PAT_LIMIT.get(draws_left, 9):
        return list(cs)
    keep, seen = [], set()
    for c in sorted(cs, key=value):
        if value(c) <= mixed.LOW_KEEP_LIMIT and (c >> 2) not in seen and len(keep) < 5:
            seen.add(c >> 2)
            keep.append(c)
    return keep or [min(cs, key=value)]


def bots_discard(game, cs, draws_left):
    """The cards the bots' rule throws away (a sublist of `cs`)."""
    keep = set(fast_keep(game, cs, draws_left))
    return [c for c in cs if c not in keep]


# ---------- naming a hand ----------
_WORD = {"A": "ace", "K": "king", "Q": "queen", "J": "jack", "T": "ten", "9": "nine", "8": "eight", "7": "seven", "6": "six",
         "5": "five", "4": "four", "3": "three", "2": "two"}
_PLURAL = {"A": "aces", "K": "kings", "Q": "queens", "J": "jacks", "T": "tens", "9": "nines", "8": "eights", "7": "sevens",
           "6": "sixes", "5": "fives", "4": "fours", "3": "threes", "2": "twos"}


def _listed(cs, ace_low):
    order = mixed.ACE_LOW if ace_low else mixed.ACE_HIGH
    ranks = sorted((FACES[c >> 2] for c in cs), key=order.index, reverse=True)
    return "-".join("10" if r == "T" else r for r in ranks)


def _plain_low(cs):
    """Category of five low cards by their ranks alone: 'high' (no pair), or what the pair is."""
    count = Counter(c >> 2 for c in cs)
    top = max(count.values())
    if top == 1:
        return "high"
    if top == 4:
        return "quads"
    if top == 3:
        return "boat" if len(count) == 2 else "trips"
    return "twopair" if len(count) == 3 else "pair"


EXPLAIN = {
    "td27": ("In 2-7 the lowest hand wins, and a low is named by its highest card: 9-6-5-3-2 is a nine low, a good hand, because "
             "only a seven low, an eight low or a lower nine low beats it. The best possible hand is 7-5-4-3-2; aces are high, and "
             "straights and flushes count against you."),
    "low_27": ("A deuce-to-seven low is named by its highest card, and the lower the better: 9-6-5-3-2 is a nine low, beaten only by "
               "seven lows, eight lows and lower nine lows. The best possible hand is 7-5-4-3-2; aces are high, and straights and "
               "flushes count against you."),
    "low_a5": ("An ace-to-five low is named by its highest card, and the lower the better: 8-6-4-2-A is an eight low. Aces are "
               "low, straights and flushes do not count against you, and the best possible hand is 5-4-3-2-A."),
    "badugi": ("A badugi is the most cards you hold with all different suits and all different ranks. Four cards beat three, three "
               "beat two, and among the same number the lower cards win: A-2-3-4 of four suits is the best hand."),
    "badugi_high": ("A badugi is the most cards you hold with all different suits and all different ranks. Four cards beat three, "
                    "three beat two, and among the same number the lower cards win; aces are high here, so 2-3-4-5 is the best hand."),
}
BEST = {"low_27": "7-5-4-3-2", "low_a5": "5-4-3-2-A", "badugi": "4-3-2-A (four suits)", "badugi_high": "5-4-3-2 (four suits)"}
ALL_FIVE = comb(52, 5)


def _pct(value):
    """'93.2%', and a second decimal near the top so that a very strong hand does not read as 100%."""
    return f"{value:.2f}%" if value >= 99.5 or 0 < value < 0.5 else f"{value:.1f}%"


def _a(word):
    return ("an " if word[0] in "ae" else "a ") + word


def _half_label(name):
    return mixed.RANKINGS[name]["label"]


def _low_name(name, cs):
    ace_low = name == "low_a5"
    index, label = _low_index(name, tuple(sorted(c >> 2 for c in cs)), name == "low_27" and len({c & 3 for c in cs}) == 1)
    listed = _listed(cs, ace_low)
    count = Counter(FACES[c >> 2] for c in cs)
    if label == "High card":
        top = max((FACES[c >> 2] for c in cs), key=(mixed.ACE_LOW if ace_low else mixed.ACE_HIGH).index)
        if top == "A" and not ace_low:                      # the ace is the highest card in 2-7, so this is the weakest kind of unpaired hand
            return f"{listed}: an ace-high hand (the ace is the highest card in 2-7)", "ace-high"
        return f"{listed}: {_a(_WORD[top])} low", f"{_WORD[top]} low"
    if name == "low_27" and label in ("Straight", "Flush", "Straight flush"):
        top = max((FACES[c >> 2] for c in cs), key=mixed.ACE_HIGH.index)
        word = {"Straight": "a straight", "Flush": "a flush", "Straight flush": "a straight flush"}[label]
        return (f"{listed}: {word}, which counts against you in 2-7 (any hand without a pair, straight or flush beats it)",
                f"{word} ({_WORD[top]}-high)")
    pair = max(count, key=lambda r: (count[r], mixed.ACE_HIGH.index(r)))
    return (f"{listed}: {label.lower()}, {_PLURAL[pair]}; a pair counts against a low, so any hand without one beats it",
            label.lower())


def _badugi_name(name, cs):
    ace_low = name == "badugi"
    best = best_badugi_cards(name, cs)
    size = len(best)
    listed = _listed(best, ace_low)
    if size == 4:
        top = max((FACES[c >> 2] for c in best), key=(mixed.ACE_LOW if ace_low else mixed.ACE_HIGH).index)
        return f"{listed}: {_a(_WORD[top])}-high badugi (four cards, all different suits and ranks)", f"{_WORD[top]}-high badugi", 4
    word = {3: "three", 2: "two", 1: "one"}[size]
    left = len(cs) - size
    why = ("; the other card repeats a suit or a rank" if left == 1 else f"; the other {left} cards repeat a suit or a rank") if left else ""
    return f"{listed}: only {_a(word)}-card badugi{why}", f"{word}-card badugi", size


def read_hand(game, values):
    """A1: the hand as it stands, in the game's own terms, with where it ranks among every hand dealt at random."""
    variant, size, halves, _ = game_info(game)
    cs = values if values and type(values[0]) is int else cards_of(values)
    if len(cs) != size:
        raise DrawMathError(f"{variant.name} hands have {size} cards")
    out = []
    for name in halves:
        key = key_of(name, cs)
        n = 5 if not name.startswith("badugi") else size
        t = table(name, n)
        beats, tied = t.worse(key) / t.total, t.tied(key) / t.total
        if name.startswith("badugi"):
            sentence, short, count = _badugi_name(name, cs)
            used = best_badugi_cards(name, cs)
            extra = {"badugi_size": count, "cards": [text(c) for c in used]}
        else:
            sentence, short = _low_name(name, cs)
            extra = {"cards": [text(c) for c in cs]}
        out.append({"half": name, "label": _half_label(name), "text": sentence, "short": short, "key": key,
                    "beats": round(beats * 100, 2), "ties": round(tied * 100, 3), "hands": t.total,
                    "rank_text": (f"Better than {_pct(beats * 100)} of all {t.total:,} {n}-card hands dealt at random"
                                  + (f", tied with {_pct(tied * 100)}" if tied >= 0.001 else "") + " (counted exactly)."),
                    "best": BEST[name], "explain": EXPLAIN[name], **extra})
    explain = EXPLAIN[game] if game in EXPLAIN else " ".join(h["explain"] for h in out)
    if len(out) == 1:
        line = out[0]["text"]
    else:
        line = " · ".join(f"{h['label']}: {h['text']}" for h in out)
    return {"game": game, "halves": out, "explain": explain, "text": line, "model": MODEL_VERSION}


def short_line(game, values):
    """One line for the hand: 'Low hand (2-7): nine low' (a split game lists each half)."""
    info = read_hand(game, values)
    if len(info["halves"]) == 1:
        h = info["halves"][0]
        return h["short"] + f" ({h['text'].split(':')[0]})" if ":" in h["text"] else h["short"]
    return " · ".join(f"{h['label'].split(' (')[0]}: {h['short']}" for h in info["halves"])


# ---------- targets ----------
def _targets(name):
    """(label, predicate on the rank index) for the named results of a half, best first. A target includes every better hand."""
    if name == "low_27":
        return [("a seven low", lambda c: c[0] == "High card" and c[1] <= 5),
                ("an eight low or better", lambda c: c[0] == "High card" and c[1] <= 6),
                ("a nine low or better", lambda c: c[0] == "High card" and c[1] <= 7),
                ("a made hand (no pair, straight or flush)", lambda c: c[0] == "High card")]
    if name == "low_a5":
        return [("a six low or better", lambda c: c[0] == "High card" and c[1] <= 5),
                ("an eight low or better", lambda c: c[0] == "High card" and c[1] <= 7),
                ("a made low (no pair)", lambda c: c[0] == "High card")]
    return [("a four-card badugi", lambda c: c[0] == 4),
            ("an eight-high badugi or better", lambda c: c[0] == 4 and c[1] <= 8),
            ("a six-high badugi or better", lambda c: c[0] == 4 and c[1] <= 6)]


@lru_cache(maxsize=None)
def _reps(name):
    """index -> (label or size, high card) for every rank index of the ranking, built from the class of hands once."""
    reps = {}
    if name.startswith("badugi"):
        ace_low = name == "badugi"
        for size in range(1, 5):
            for ranks in combinations(range(13), size):
                idx = _badugi_index(name, ranks)
                top = max(((1 if ace_low else 14) if r == 12 else r + 2) for r in ranks)
                reps[idx] = (size, top)
        return reps
    for ranks in combinations_with_replacement(range(13), 5):
        if max(Counter(ranks).values()) > 4:
            continue
        flushes = (False, True) if len(set(ranks)) == 5 and name == "low_27" else (False,)
        for flush in flushes:
            idx, label = _low_index(name, ranks, flush)
            if label == "High card":
                top = max(ranks) if name == "low_27" else max((r + 1) % 13 for r in ranks)
                reps[idx] = (label, top)
            else:
                reps[idx] = (label, 99)
    return reps


def _resolve_targets(name):
    """Targets as predicates on a rank index. A low is read as (label, top card index): 7 low is index 5 in 2-7 order."""
    reps = _reps(name)
    out = []
    for label, pred in _targets(name):
        out.append((label, lambda k, pred=pred: pred(reps[k])))
    return out


# ---------- one draw: every option counted ----------
def _unseen(cs, seen):
    gone = set(cs) | set(seen)
    return [c for c in range(52) if c not in gone]


def _count_exact(game, halves, keep, pool, k):
    """Counter per half of the rank index after replacing the discards with each set of k cards from `pool`."""
    counters = [Counter() for _ in halves]
    for combo in combinations(pool, k):
        hand = keep + list(combo)
        for counter, name in zip(counters, halves):
            counter[key_of(name, hand)] += 1
    return counters


def _count_sampled(game, halves, keep, pool, k, n, rng):
    counters = [Counter() for _ in halves]
    for _ in range(n):
        hand = keep + rng.sample(pool, k)
        for counter, name in zip(counters, halves):
            counter[key_of(name, hand)] += 1
    return counters


def _score(halves, size, counters, total):
    """Mean strength (the share of random hands beaten, averaged over the halves) of the hands in the counters."""
    s = 0.0
    for name, counter in zip(halves, counters):
        n = 5 if not name.startswith("badugi") else size
        t = table(name, n)
        s += sum(t.beats(k) * c for k, c in counter.items()) / total
    return s / len(halves)


def _summarise(halves, size, counters, total, current):
    """Per half: chance of a better hand than now, chance of each target, average strength."""
    out = []
    for name, counter, now in zip(halves, counters, current):
        better = sum(c for k, c in counter.items() if k < now) / total
        worse = sum(c for k, c in counter.items() if k > now) / total
        targets = [{"label": label, "p": sum(c for k, c in counter.items() if pred(k)) / total}
                   for label, pred in _resolve_targets(name)]
        n = 5 if not name.startswith("badugi") else size
        t = table(name, n)
        out.append({"half": name, "better": better, "worse": worse, "same": 1 - better - worse, "targets": targets,
                    "strength": sum(t.beats(k) * c for k, c in counter.items()) / total})
    return out


def _simulate_later(game, halves, size, keep, discards_count, pool_all, draws_left, current, rng, n):
    """The chances by the last draw: draw `discards_count` cards now, then follow the bots' draw rule at each later draw."""
    counters = [Counter() for _ in halves]
    for _ in range(n):
        pool = rng.sample(pool_all, len(pool_all))
        thrown = []
        hand = keep + [pool.pop() for _ in range(discards_count)]
        for round_left in range(draws_left - 1, 0, -1):
            kept = fast_keep(game, hand, round_left)
            out = [c for c in hand if c not in kept]
            if len(pool) < len(out):
                pool = [c for c in rng.sample(thrown, len(thrown))] + pool
                thrown = []
            thrown.extend(out)
            hand = kept + [pool.pop() for _ in out]
        for counter, name in zip(counters, halves):
            counter[key_of(name, hand)] += 1
    return counters


def _margin(n):
    """Worst-case 95% margin of a simulated chance, in points."""
    return round(98 / sqrt(n), 1)


def options(game, values, seen=(), draws_left=1, taken=None, seed="", salt=""):
    """A2: the options for this draw. `values` is the hand, `seen` the cards the player has already thrown away, `draws_left`
    the draws still to come counting this one, `taken` the discards actually made (strings) or None.
    Every option is counted exactly over the unseen cards when that is at most EXACT_LIMIT sets of cards, else simulated."""
    variant, size, halves, _ = game_info(game)
    cs = cards_of(values)
    if len(cs) != size:
        raise DrawMathError(f"{variant.name} hands have {size} cards")
    gone = cards_of(list(seen), "seen")
    if set(cs) & set(gone):
        raise DrawMathError("a card is both in the hand and in the discards")
    if not 1 <= draws_left <= variant.draws:
        raise DrawMathError(f"draws left must be 1 to {variant.draws}")
    pool = _unseen(cs, gone)
    taken_cards = None if taken is None else cards_of(list(taken), "discard")
    if taken_cards is not None and not set(taken_cards) <= set(cs):
        raise DrawMathError("the discards must come from the hand")
    base = f"{salt}|{game}|{sorted(cs)}|{sorted(gone)}|{draws_left}|{seed}"
    rng = Random(base + "|screen")
    current = [key_of(name, cs) for name in halves]
    bots = bots_discard(game, cs, draws_left)
    # screen every subset of cards to throw away with the same few random draws
    screens = [rng.sample(pool, size) for _ in range(SCREEN_SAMPLES)]
    scored = []
    for k in range(0, size + 1):
        for gone_cards in combinations(cs, k):
            keep = [c for c in cs if c not in gone_cards]
            if k == 0:
                scored.append((_score(halves, size, [Counter({key: 1}) for key in current], 1), 0, gone_cards))
                continue
            counters = [Counter() for _ in halves]
            for s in screens:
                hand = keep + s[:k]
                for counter, name in zip(counters, halves):
                    counter[key_of(name, hand)] += 1
            scored.append((_score(halves, size, counters, SCREEN_SAMPLES), k, gone_cards))
    # Keep the best one or two ways to throw away each number of cards (the screen compares like with like: the same number of
    # new cards), then always add standing pat, the bots' own choice and, in a replay, the discards actually made.
    order = lambda g: tuple(c for c in cs if c in g)           # an option's discards in the order of the hand
    forced = [(), order(bots)] + ([order(taken_cards)] if taken_cards is not None else [])
    picks = list(dict.fromkeys(forced))
    for k, many in ((1, 2), (2, 2), (3, 1)):
        best_k = sorted((t for t in scored if t[1] == k), key=lambda t: (-t[0], t[2]))[:many]
        for _, _, g in best_k:
            if order(g) not in picks:
                picks.append(order(g))
    rows = []
    for g in picks:
        k = len(g)
        keep = [c for c in cs if c not in g]
        total_sets = comb(len(pool), k)
        if k == 0:
            counters, exact, n = [Counter({key: 1}) for key in current], True, 1
        elif total_sets <= EXACT_LIMIT:
            counters, exact, n = _count_exact(game, halves, keep, pool, k), True, total_sets
        else:
            counters, exact, n = _count_sampled(game, halves, keep, pool, k, SIM_SAMPLES, Random(base + f"|{g}")), False, SIM_SAMPLES
        total = sum(counters[0].values())
        per_half = _summarise(halves, size, counters, total, current)
        row = {"discard": [text(c) for c in g], "keep": [text(c) for c in keep], "count": k, "exact": exact, "sets": total_sets,
               "samples": None if exact else n, "margin": None if exact else _margin(n), "halves": per_half,
               "strength": sum(h["strength"] for h in per_half) / len(per_half),
               "pat": k == 0, "bots": set(g) == set(bots),
               "taken": taken_cards is not None and set(g) == set(taken_cards)}
        if draws_left > 1:
            n_last = LAST_SAMPLES
            later = _simulate_later(game, halves, size, keep, k, pool + [], draws_left, current, Random(base + f"|last|{g}"), n_last)
            tot = sum(later[0].values())
            row["last"] = {"samples": n_last, "margin": _margin(n_last), "halves": _summarise(halves, size, later, tot, current),
                           "draws": draws_left}
        rows.append(row)
    rows.sort(key=lambda r: (r["count"], -r["strength"]))
    gain = lambda r: sum(h["better"] for h in r["halves"]) / len(r["halves"])
    movers = [r for r in rows if r["count"] and gain(r) > 0]
    best = max(movers, key=lambda r: (gain(r), -r["count"])) if movers else None       # the draw most likely to improve the hand
    for r in rows:
        r["best"] = r is best
    now = read_hand(game, cs)
    return {"game": game, "hand": [text(c) for c in cs], "seen": [text(c) for c in gone], "draws_left": draws_left,
            "unseen": len(pool), "current": now, "options": rows, "bots": [text(c) for c in bots],
            "taken": None if taken_cards is None else [text(c) for c in taken_cards], "model": MODEL_VERSION,
            "method": ("Chances for this draw are counted exactly over every set of cards you could receive from the cards you "
                       "cannot see (your hand and your own discards are the only cards taken out), unless marked simulated. "
                       + ("Figures by the last draw are simulated: you draw as shown now and then follow the built-in bots' draw "
                          "rule at each later draw. " if draws_left > 1 else "")
                       + "Nobody has solved this game; these are counts, not advice."),
            "worse_is_better": False}


# ---------- the showdown, simulated ----------
def showdown_cost(game, opponents):
    """Modelled milliseconds for one deal of the showdown simulation (a table, not the clock, so counts are reproducible)."""
    variant, _, halves, draws = game_info(game)
    return SHOWDOWN_MS_PER_DEAL * (opponents + 1) * draws * (1 + 0.5 * (len(halves) - 1))


def _share(hero, rivals):
    """Hero's share of one deal: the mean over the halves of 1, 1/ties or 0 (lower key wins)."""
    total = 0.0
    for i, h in enumerate(hero):
        best = min(r[i] for r in rivals)
        if h < best:
            total += 1.0
        elif h == best:
            total += 1.0 / (1 + sum(1 for r in rivals if r[i] == best))
    return total / len(hero)


def showdown(game, values, seen, draws_left, opponents, discards=None, seed="", budget=None, salt="", n=None):
    """A3: the share of the pot at showdown against `opponents` rivals who start from random hands and draw by the bots' rule
    through every draw of the game, while the player discards `discards` now (None: nothing left to draw, the hand is final)
    and follows the bots' rule at later draws. Simulated, seeded; returns None when the budget cannot pay for it.
    Returns {'share', 'margin', 'samples', 'opponents'}; the margin is 95% of the sampling error in points."""
    variant, size, halves, draws = game_info(game)
    cs = cards_of(values)
    gone = cards_of(list(seen), "seen")
    if not 1 <= opponents <= 5:
        raise DrawMathError("opponents must be 1 to 5")
    if not 0 <= draws_left <= draws:
        raise DrawMathError("draws left out of range")
    if draws_left == 0 and discards is not None:
        raise DrawMathError("there is no draw left to discard in")
    dropped = cards_of(list(discards), "discard") if discards is not None else []
    if not set(dropped) <= set(cs):
        raise DrawMathError("the discards must come from the hand")
    cost = showdown_cost(game, opponents)
    if n is None:
        cap = SHOWDOWN_CAP_MS if budget is None else budget.allow(SHOWDOWN_CAP_MS)
        n = int(min(SHOWDOWN_MAX, cap / cost))
        if n < SHOWDOWN_MIN:
            return None
        if budget is not None and budget.left < SHOWDOWN_MIN * cost:
            return None
    rest = _unseen(cs, gone)
    base = f"{salt}|sd|{game}|{sorted(cs)}|{sorted(gone)}|{draws_left}|{opponents}|{sorted(dropped)}|{seed}"
    rng = Random(base)
    keep = [c for c in cs if c not in dropped]
    sum1 = sum2 = 0.0
    for _ in range(n):
        pool = rng.sample(rest, len(rest))
        thrown = []

        def take():
            nonlocal pool, thrown
            if not pool:
                pool = rng.sample(thrown, len(thrown))
                thrown = []
            return pool.pop()

        rivals = [[take() for _ in range(size)] for _ in range(opponents)]
        mine = list(cs)
        for round_left in range(draws, 0, -1):
            for i, hand in enumerate(rivals):                 # every rival draws at every draw of the game, by the bots' rule
                kept = fast_keep(game, hand, round_left)
                out = [c for c in hand if c not in kept]
                thrown.extend(out)
                rivals[i] = kept + [take() for _ in out]
            if round_left <= draws_left:                       # the player draws now as asked, then by the bots' rule
                kept = keep if round_left == draws_left else fast_keep(game, mine, round_left)
                out = [c for c in mine if c not in kept]
                thrown.extend(out)
                mine = kept + [take() for _ in out]
        hero = [key_of(name, mine) for name in halves]
        field = [[key_of(name, hand) for name in halves] for hand in rivals]
        s = _share(hero, field)
        sum1 += s
        sum2 += s * s
    mean = sum1 / n
    var = max(0.0, sum2 / n - mean * mean) * n / (n - 1)
    se = sqrt(var / n)
    return {"share": mean, "margin": round(1.96 * se * 100, 1), "samples": n,
            "opponents": opponents, "cost_ms": round(n * cost, 1)}


def price_line(share, margin, to_call, pot, label="the simulated showdown chance"):
    """A4: the price of a call against a showdown chance, in lean words only."""
    if not to_call:
        return None
    need = to_call / (pot + to_call) * 100
    have = share * 100
    gap = have - need
    nums = f"The call needs {need:.0f}% to break even; {label} is about {have:.0f}% (±{margin:g} points)."
    if gap > LEAN_MARGIN:
        return nums + " The price is fine by this estimate."
    if gap < -LEAN_MARGIN:
        return nums + " The price looks steep by this estimate."
    return nums + " Close on this estimate."


# ---------- the ladder: the classes of hand above this one, and look-alikes that are much worse ----------
LADDER_STEPS = 15


@lru_cache(maxsize=None)
def _class_cards(name):
    """rank index -> a representative hand (ints) of that class of hand, for every class of the ranking."""
    out = {}
    if name.startswith("badugi"):
        for size in range(1, 5):
            for ranks in combinations(range(13), size):
                out[_badugi_index(name, ranks)] = [r * 4 + j for j, r in enumerate(ranks)]
        return out
    for ranks in combinations_with_replacement(range(13), 5):
        if max(Counter(ranks).values()) > 4:
            continue
        for flush in ((False, True) if len(set(ranks)) == 5 and name == "low_27" else (False,)):
            groups, seen, hand = {}, [], []
            for r in ranks:
                g = groups.setdefault(r, len(groups))
                suit = 0 if flush else (g + seen.count(r)) % 4
                seen.append(r)
                hand.append(r * 4 + suit)
            out[_low_index(name, ranks, flush)[0]] = hand
    return out


def _class_text(name, cs):
    """('9-6-4-3-2 (a nine low)', plain name) of a hand."""
    if name.startswith("badugi"):
        sentence, short, _ = _badugi_name(name, cs)
    else:
        sentence, short = _low_name(name, cs)
    short = short[2:] if short.startswith("a ") else short
    return f"{sentence.split(':')[0]} ({short})", short


def _item(name, key, n, cs, t):
    label, short = _class_text(name, cs)
    return {"text": label, "short": short, "key": key, "deals": t.tied(key), "cards": [text(c) for c in cs],
            "beats": round(t.worse(key) / t.total * 100, 1)}


def _trap_kind(name, hand, original, spot, new):
    """What a one-card change did to the hand: 'straight', 'pair', 'suit', 'ace', 'high' or None."""
    if name.startswith("badugi"):
        was = len(best_badugi_cards(name, original))
        now = len(best_badugi_cards(name, hand))
        ranks = [c >> 2 for c in hand]
        if now < was:
            return "pair" if ranks.count(new >> 2) > 1 else "suit"
        if now == was and (new >> 2) == 12 and name == "badugi_high":
            return "ace"
        if now == was and (new >> 2) > max(c >> 2 for c in original if c != original[spot]) and name != "badugi_high":
            return "high"
        if now == was and name == "badugi_high" and (new >> 2) != 12 and (new >> 2) > max(c >> 2 for c in original if c != original[spot]):
            return "high"
        return None
    label = _low_index(name, tuple(sorted(c >> 2 for c in hand)), name == "low_27" and len({c & 3 for c in hand}) == 1)[1]
    if label == "Straight":
        return "straight"
    if label == "High card":
        return "ace" if (new >> 2) == 12 and name == "low_27" else "high" if (new >> 2) > max(c >> 2 for c in original if c != original[spot]) else None
    if label in ("Flush", "Straight flush"):
        return "flush"
    return "pair"


_REASON = {
    "flush": "a flush: it counts against you in 2-7",
    "straight": "a straight: it counts against you in 2-7",
    "pair": "a pair counts against a low, so any hand without one beats it",
    "suit": "two cards of one suit: one of them drops out and the badugi shrinks",
    "ace": "the ace is the highest card here, so it makes the hand worse",
    "high": "a bigger highest card makes the hand worse: the lower that card, the better",
    "lower": "one step further down the same ladder",
}
_PAIR_BADUGI = "a repeated rank: the repeated card drops out and the badugi shrinks"


def ladder(game, values, steps=LADDER_STEPS):
    """The hand's place in the game's ranking, for each half of the pot: the best possible hand, the classes of hand just above this
    one (nearest first, with how many deals make each), the number of classes and the share of random hands that beat it, and
    look-alikes generated from this hand by single changes that really are worse. Every class and every look-alike is evaluated by
    the ranking itself; for consideration, not advice."""
    variant, size, halves, _ = game_info(game)
    cs = values if values and type(values[0]) is int else cards_of(values)
    if len(cs) != size:
        raise DrawMathError(f"{variant.name} hands have {size} cards")
    out = []
    for name in halves:
        n = 5 if not name.startswith("badugi") else size
        t = table(name, n)
        key = key_of(name, cs)
        classes = _class_cards(name)
        i = bisect_left(t.keys, key)
        here = best_badugi_cards(name, cs) if name.startswith("badugi") else cs
        above = [_item(name, k, n, classes[k], t) for k in reversed(t.keys[max(0, i - steps):i])]
        # look-alikes: every one-card change, plus the same ranks in one suit
        pool = [c for c in range(52) if c not in cs]
        found = {}

        def offer(kind, hand):
            k = key_of(name, hand)
            if k > key and (kind not in found or k < found[kind][0]):
                found[kind] = (k, hand)
        for spot in range(len(cs)):
            for c in pool:
                hand = cs[:spot] + [c] + cs[spot + 1:]
                kind = _trap_kind(name, hand, cs, spot, c)
                if kind:
                    offer(kind, hand)
        if name == "low_27" and len({c >> 2 for c in cs}) == 5:
            offer("flush", [(c >> 2) * 4 for c in cs])
        traps = []
        for kind, (k, hand) in found.items():
            item = _item(name, k, n, hand if not name.startswith("badugi") else best_badugi_cards(name, hand), t)
            item["reason"] = _PAIR_BADUGI if kind == "pair" and name.startswith("badugi") else _REASON[kind]
            item["kind"] = kind
            traps.append(item)
        below = [k for k in t.keys[bisect_right(t.keys, key):] if name.startswith("badugi") or classes[k] and
                 _low_index(name, tuple(sorted(c >> 2 for c in classes[k])), name == "low_27" and len({c & 3 for c in classes[k]}) == 1)[1] == "High card"]
        if name.startswith("badugi"):
            below = [k for k in below if len(classes[k]) == len(best_badugi_cards(name, cs))]
        for k in below[:2]:
            item = _item(name, k, n, classes[k], t)
            item["reason"], item["kind"] = _REASON["lower"], "lower"
            traps.append(item)
        traps.sort(key=lambda x: x["key"])
        traps = list({t_["key"]: t_ for t_ in reversed(traps)}.values())[::-1]       # two kinds of change may reach the same class: list it once
        label, _ = _class_text(name, here)
        out.append({"half": name, "label": _half_label(name), "here": label, "key": key, "deals_here": t.tied(key),
                    "best": _item(name, t.keys[0], n, classes[t.keys[0]], t), "above": above, "classes_better": i,
                    "classes_total": len(t.keys), "better_pct": round(t.cum[i] / t.total * 100, 2), "total": t.total,
                    "summary": (f"{i:,} hand classes beat this; {_pct(t.cum[i] / t.total * 100)} of random {n}-card hands are better "
                                f"(counted exactly over all {t.total:,} deals)."), "traps": traps})
    return {"game": game, "hand": [text(c) for c in cs], "halves": out, "model": MODEL_VERSION,
            "note": "Listed for consideration: the ranking's own order, the number of deals that make each class, and nearby hands that look "
                    "alike but rank lower. Not advice."}


# ---------- what a replay frame carries (cheap: no counting, no simulation) ----------
def shipped(variant):
    """True for the four shipped draw games (a designed game that merely resembles one is not covered)."""
    from .variants import VARIANTS
    return variant.key in GAMES and VARIANTS.get(variant.key) is variant


def frame_context(game, hand, seen, draws_left, opponents, kind, to_call=0, pot=0, taken=None):
    """What a replay frame (or a Play-tab turn) needs to show the maths of one decision and to ask for the heavy numbers:
    the hand named (A1), and for a draw the discards actually made and what the bots' rule would have kept. The counting and
    the simulation come later from `route`, one call per figure."""
    info = read_hand(game, hand)
    ctx = {"game": game, "kind": kind, "hand": list(hand), "seen": list(seen), "draws_left": draws_left, "opponents": opponents,
           "to_call": to_call, "pot": pot, "line": info["text"], "model": MODEL_VERSION,
           "halves": [{k: h[k] for k in ("half", "label", "text", "short", "beats", "ties", "rank_text", "best", "cards")
                       if k in h} | ({"badugi_size": h["badugi_size"]} if "badugi_size" in h else {}) for h in info["halves"]]}
    if kind == "draw" and draws_left >= 1:
        cs = [card(c) for c in hand]
        bots = bots_discard(game, cs, draws_left)
        ctx["bots_discard"] = [text(c) for c in bots]
        ctx["bots_keep"] = [text(c) for c in cs if c not in bots]
        if taken is not None:
            ctx["taken"] = list(taken)
            ctx["matched"] = {card(c) for c in taken} == set(bots)
    return ctx


def pretty(c):
    """'Ts' as '10♠'."""
    return ("10" if c[0] == "T" else c[0]) + {"s": "♠", "h": "♥", "d": "♦", "c": "♣"}[c[1]]


def session_context(hand, seat, seen, opponents):
    """The context of the player to act in a live session (a HandSession or a RingSession): the hand named and what the page
    needs to ask for the counts. None unless it is a shipped draw game and `seat` is deciding. `seen` is the seat's own discards."""
    variant = hand.variant
    if not shipped(variant) or hand.terminal or hand.to_act != seat:
        return None
    cs = [repr(c) for c in hand.holes[seat]]
    if len(cs) != variant.rules.cards:
        return None
    legal = hand.legal()
    drawing = legal["kind"] == "draw"
    index = hand.state.street_index or 0
    left = variant.draws - index + 1 if drawing else variant.draws - index
    call = 0 if drawing or legal["kind"] != "bet" else legal["call"]
    ctx = frame_context(variant.key, cs, seen, left, max(1, opponents), "draw" if drawing else "bet", call, hand.pot)
    ctx["explain"] = EXPLAIN[variant.key] if variant.key in EXPLAIN else " ".join(EXPLAIN[h] for h in variant.rules.rankings)
    return ctx


def draw_row(game, ctx, name):
    """The review-list entry for a draw: a short note and one sentence. Never right or wrong, only what the bots' rule would do."""
    taken, bots = ctx["taken"], ctx["bots_discard"]
    show = lambda cs: " ".join(pretty(c) for c in cs) if cs else "nothing"
    what = f"drew {len(taken)}" if taken else "stood pat"
    keeps = [c for c in ctx["hand"] if c not in taken]
    if ctx["matched"]:
        rule = "the built-in bots' draw rule would have done the same"
    else:
        rule = ("the built-in bots would have kept " + (show(ctx["bots_keep"]) if ctx["bots_discard"] else "all five cards" if len(ctx["hand"]) == 5 else "all four cards")
                + (f" and thrown {show(bots)}" if bots else " (stood pat)"))
    sentence = (f"{name} {what}" + (f", throwing {show(taken)} and keeping {show(keeps)}" if taken else f" with {show(ctx['hand'])}")
                + f"; {rule}. This is a comparison with a stated rule of thumb, not a verdict.")
    return {"note": (what + (", same as the bots' rule" if ctx["matched"] else f", bots' rule: {'draw ' + str(len(bots)) if bots else 'stand pat'}")),
            "sentence": sentence}


# ---------- one call for the web layer ----------
def _int(data, name, low, high, default=None):
    value = data.get(name, default)
    if type(value) is not int or not low <= value <= high:
        raise DrawMathError(f"{name} must be a whole number from {low} to {high}")
    return value


def route(data):
    """POST body {game, hand, seen, draws_left, opponents, part, taken?, to_call?, pot?, seed?} -> the numbers of `part`:
    'hand' (A1), 'options' (A2) or 'showdown' (A3 and A4)."""
    if type(data) is not dict:
        raise DrawMathError("a JSON object is needed")
    game = data.get("game")
    variant, size, halves, draws = game_info(game)
    part = data.get("part", "hand")
    if part not in ("hand", "options", "showdown", "ladder"):
        raise DrawMathError("part must be hand, options, showdown or ladder")
    hand = cards_of(data.get("hand"), "hand")
    if len(hand) != size:
        raise DrawMathError(f"{variant.name} hands have {size} cards")
    seen = data.get("seen", [])
    seed = data.get("seed", "")
    if type(seed) not in (str, int) or len(str(seed)) > 64:
        raise DrawMathError("seed must be short text or a number")
    if part == "hand":
        return read_hand(game, hand)
    if part == "ladder":
        return ladder(game, hand)
    left = _int(data, "draws_left", 0, draws, 1 if part == "options" else 0)
    taken = data.get("taken")
    if part == "options":
        if left < 1:
            raise DrawMathError("there is no draw left")
        out = options(game, [text(c) for c in hand], seen, left, taken, seed)
        return out
    opponents = _int(data, "opponents", 1, 5, 1)
    to_call = _int(data, "to_call", 0, 10**7, 0)
    pot = _int(data, "pot", 0, 10**9, 0)
    wanted = data.get("discards")
    budget = Budget(SHOWDOWN_CAP_MS * 2)
    plans = []
    if wanted is not None:
        if type(wanted) is not list or len(wanted) > 4:
            raise DrawMathError("discards must be a short list of option lists")
        plans = [list(w) for w in wanted]
    elif left == 0:
        plans = [None]
    else:
        plans = [[]]
    runs = []
    for plan in plans:
        one = showdown(game, [text(c) for c in hand], seen, left if plan is not None else 0, opponents, plan, seed, budget)
        runs.append({"discard": plan, **(one or {})} if one else {"discard": plan, "omitted": True})
        if one:
            budget.spend(one["cost_ms"])
    best = max((r for r in runs if "share" in r), key=lambda r: r["share"], default=None)
    line = None
    if best is not None and to_call:
        line = price_line(best["share"], best["margin"], to_call, pot, "the simulated showdown chance"
                          if len([r for r in runs if "share" in r]) == 1 else "the best of the simulated showdown chances")
    return {"game": game, "runs": runs, "price": line, "model": MODEL_VERSION,
            "method": ("Simulated showdown: each rival starts from a random hand and draws through every draw by the built-in bots' "
                       "rule; you draw as stated and then follow the same rule. It ignores all betting, so it is not what the hand "
                       "is worth.")}
