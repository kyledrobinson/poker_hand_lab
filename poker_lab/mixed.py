"""The stud and draw games of the Play tab: Seven-Card Stud, Stud Hi-Lo (eight or better), Razz, Badugi, Badacey
and Badeucy.

Everything that decides who wins comes from PokerKit:

* Seven-Card Stud, Stud Hi-Lo and Razz are PokerKit's `FixedLimitSevenCardStud`,
  `FixedLimitSevenCardStudHighLowSplitEightOrBetter` and `FixedLimitRazz` (their streets, bring-in, up-card
  opening order and hand types are used as they are).
* Badugi is PokerKit's `FixedLimitBadugi` (`BadugiHand`, ace to five).
* PokerKit has no Badacey or Badeucy, but it has every piece of them. They are PokerKit's own
  `FixedLimitBadugi` triple draw with five cards instead of four and two hand types:
  Badacey = (`BadugiHand` aces low, `RegularLowHand` A-5 lowball),
  Badeucy = (`StandardBadugiHand` aces high, `StandardLowHand` deuce-to-seven lowball).
  No code here ranks a hand; this module only builds the two game classes and the plain-English text.

This module also holds the text for what a player has so far ("7-6 low draw", "9-high badugi") and the draw
policy of the rule bots (keep PokerKit's best badugi subset). Nothing here is a solver.
"""
from collections import Counter
from dataclasses import dataclass

from pokerkit import (BadugiHand, BettingStructure, Deck, EightOrBetterLowHand, FixedLimitBadugi, FixedLimitDeuceToSevenLowballTripleDraw, FixedLimitRazz,
                      FixedLimitSevenCardStud, FixedLimitSevenCardStudHighLowSplitEightOrBetter, Opening, RegularLowHand,
                      StandardBadugiHand, StandardHighHand, StandardLowHand, State, Street)


class FixedLimitBadacey(FixedLimitBadugi):
    """Fixed-limit Badacey: Badugi's triple draw with five cards; half the pot to the best badugi (aces low), half
    to the best five-card A-5 low (aces low, straights and flushes ignored, no qualifier)."""
    deck = Deck.REGULAR
    hand_types = (BadugiHand, RegularLowHand)
    hole_dealing_count = 5


class FixedLimitBadeucy(FixedLimitBadugi):
    """Fixed-limit Badeucy: five cards, three draws; half the pot to the best badugi with deuce-to-seven order
    (aces high), half to the best five-card deuce-to-seven low (aces high, straights and flushes count against)."""
    deck = Deck.STANDARD
    hand_types = (StandardBadugiHand, StandardLowHand)
    hole_dealing_count = 5


STUD_GAMES = {"razz": FixedLimitRazz, "stud": FixedLimitSevenCardStud, "stud8": FixedLimitSevenCardStudHighLowSplitEightOrBetter}
DRAW_GAMES = {"badugi": FixedLimitBadugi, "badacey": FixedLimitBadacey, "badeucy": FixedLimitBadeucy,
              "td27": FixedLimitDeuceToSevenLowballTripleDraw}
GAMES = {**STUD_GAMES, **DRAW_GAMES}

# Stud streets by the number of cards a player holds; draw betting rounds by the draw that came before them.
STUD_STREETS = ("3rd street", "4th street", "5th street", "6th street", "7th street")
DRAW_STREETS = ("Before the draw", "After the first draw", "After the second draw", "After the third draw")
UP_POSITIONS = (2, 3, 4, 5)          # the cards of a stud hand that are dealt face up (3rd street has two down, then one up)
STUD_CARDS = 7

# ---------- the rankings a designed stud or draw game can use, and its structure ----------
# One entry per way of ranking a hand. `hand` is PokerKit's own hand type (no code here ranks a hand); `kind` says how the
# rule bots read it; `five` is True when it needs five cards (a badugi needs only four); `label` / `solo` are the name of the share
# of the pot when it is one of two halves / the whole pot (Razz keeps its shipped name, "Low hand").
RANKINGS = {
    "high": {"hand": StandardHighHand, "kind": "high", "ace_low": False, "five": True, "label": "High hand", "solo": "High hand",
             "text": "the best five-card poker hand (straights and flushes count, the ace is high or low in a straight)"},
    "low_a5": {"hand": RegularLowHand, "kind": "low", "ace_low": True, "five": True, "label": "Low hand (A-5)", "solo": "Low hand",
               "text": "the lowest five-card hand, aces low, with no qualifier; straights and flushes are ignored and pairs count against the hand"},
    "low_27": {"hand": StandardLowHand, "kind": "low", "ace_low": False, "five": True, "label": "Low hand (2-7)", "solo": "Low hand (2-7)",
               "text": "the lowest five-card hand, deuce-to-seven: aces are high, and straights and flushes count against the hand"},
    "low_8": {"hand": EightOrBetterLowHand, "kind": "low", "ace_low": True, "five": True, "label": "Low hand (8 or better)",
              "solo": "Low hand (8 or better)",
              "text": "the lowest five-card hand with no pair and no card above an eight, aces low (straights and flushes ignored); "
                      "when nobody has one, the high hand takes that half too"},
    "badugi": {"hand": BadugiHand, "kind": "badugi", "ace_low": True, "five": False, "label": "Badugi", "solo": "Badugi",
               "text": "the most cards of different suits and different ranks (four is a badugi), then the lowest cards, aces low"},
    "badugi_high": {"hand": StandardBadugiHand, "kind": "badugi", "ace_low": False, "five": False, "label": "Badugi (aces high)",
                    "solo": "Badugi (aces high)",
                    "text": "the most cards of different suits and different ranks (four is a badugi), then the lowest cards, aces high"},
}
STUD_RANKINGS = {"high": ("high",), "low_a5": ("low_a5",), "low_27": ("low_27",), "hilo8": ("high", "low_8"), "hilo": ("high", "low_a5")}
DRAW_ORDER = ("badugi", "badugi_high", "high", "low_a5", "low_27")           # a split of two lists them in this order
DRAW_SINGLES = DRAW_ORDER
# Every split of two: Badacey is badugi+low_a5 and Badeucy badugi_high+low_27. The first half decides the bots' draw policy.
DRAW_PAIRS = tuple(f"{a}+{b}" for i, a in enumerate(DRAW_ORDER) for b in DRAW_ORDER[i + 1:])


def ranking_keys(text):
    """The ranking keys of a draw ranking text ('badugi', or 'badugi+low_a5')."""
    return tuple(text.split("+"))


def ranking_of(hand_type):
    """The RANKINGS key of a PokerKit hand type."""
    return next(k for k, info in RANKINGS.items() if info["hand"] is hand_type)


@dataclass(frozen=True)
class Rules:
    """The structure of a stud or draw game as PokerKit streets (a designed game; the shipped ones carry theirs too so the two
    can be compared). Sizes that follow from the stakes are 0 here: `small_bet` 0 is the big blind (draw) and `big_bet` 0 is
    twice the small bet."""
    family: str                      # "stud" or "draw"
    rankings: tuple                  # RANKINGS key of each share of the pot, in the order of the pot
    cards: int                       # stud: cards a player holds at the end; draw: cards dealt
    deal: tuple = ()                 # stud: whether each card, in the order dealt, is face up
    first: int = 0                   # stud: cards dealt before the first betting round
    draws: int = 0
    max_draw: int = 0                # draw: most cards that can be exchanged in one draw (cards when anyone may exchange all)
    bring: str = ""                  # stud: "low" or "high": which up card brings it in
    structure: str = "fixed-limit"
    big_from: int = 0                # fixed-limit: the betting round (1 is the first) from which the big bet applies
    cap: int = 0                     # fixed-limit: bets and raises allowed in a round, the first bet counting
    small_bet: int = 0
    big_bet: int = 0

    @property
    def up_positions(self):
        return tuple(i for i, up in enumerate(self.deal) if up)

    @property
    def rounds(self):
        return len(self.deal) - self.first + 1 if self.family == "stud" else self.draws + 1

    def structure_key(self):
        """What makes two games the same game apart from the stakes."""
        fixed = self.structure == "fixed-limit"
        return (self.family, self.rankings, self.cards, self.deal, self.first, self.draws, self.max_draw, self.bring,
                self.structure, self.big_from if fixed else 0, self.cap if fixed else 0, self.small_bet, self.big_bet)


SHIPPED_RULES = {
    "razz": Rules("stud", ("low_a5",), 7, (False, False, True, True, True, True, False), 3, 0, 0, "high", "fixed-limit", 3, 4),
    "stud": Rules("stud", ("high",), 7, (False, False, True, True, True, True, False), 3, 0, 0, "low", "fixed-limit", 3, 4),
    "stud8": Rules("stud", ("high", "low_8"), 7, (False, False, True, True, True, True, False), 3, 0, 0, "low", "fixed-limit", 3, 4),
    "badugi": Rules("draw", ("badugi",), 4, (), 0, 3, 4, "", "fixed-limit", 3, 4),
    "badacey": Rules("draw", ("badugi", "low_a5"), 5, (), 0, 3, 5, "", "fixed-limit", 3, 4),
    "badeucy": Rules("draw", ("badugi_high", "low_27"), 5, (), 0, 3, 5, "", "fixed-limit", 3, 4),
    "td27": Rules("draw", ("low_27",), 5, (), 0, 3, 5, "", "fixed-limit", 3, 4),
}


def pot_labels(rankings):
    """The name of each share of the pot."""
    if len(rankings) == 1:
        return (RANKINGS[rankings[0]]["solo"],)
    return tuple(RANKINGS[k]["label"] for k in rankings)


def hand_types_of(rankings):
    return tuple(RANKINGS[k]["hand"] for k in rankings)


_BETTING = {"no-limit": BettingStructure.NO_LIMIT, "pot-limit": BettingStructure.POT_LIMIT, "fixed-limit": BettingStructure.FIXED_LIMIT}


def build_state(variant, automations, ante, blinds, stacks, count, big_post=None) -> State:
    """The PokerKit state of a designed stud or draw game, from the same pieces PokerKit's own game classes use.
    `blinds` is (bring-in, small bet) for stud and (small blind, big blind) for draw. `big_post` is what the big blind seat posts
    when that is more than the big blind (a draw game with the winner's button)."""
    r = variant.rules
    fixed = r.structure == "fixed-limit"
    cap = r.cap if fixed else None
    if r.family == "stud":
        bring_in, small = blinds
        big = r.big_bet or 2 * small
        sizes = [big if fixed and number >= r.big_from else small for number in range(1, r.rounds + 1)]
        low = RANKINGS[r.rankings[0]]["kind"] == "low"
        later = Opening.LOW_HAND if low else Opening.HIGH_HAND
        streets = [Street(False, tuple(r.deal[:r.first]), 0, False, Opening.LOW_CARD if r.bring == "low" else Opening.HIGH_CARD,
                          sizes[0], cap)]
        for number in range(2, r.rounds + 1):
            streets.append(Street(True, (r.deal[r.first + number - 2],), 0, False, later, sizes[number - 1], cap))
        return State(automations, Deck.STANDARD, hand_types_of(r.rankings), tuple(streets), _BETTING[r.structure], True, ante, 0,
                     bring_in, stacks, count)
    small = r.small_bet or blinds[1]
    big = r.big_bet or 2 * small
    sizes = [big if fixed and number >= r.big_from else small for number in range(1, r.rounds + 1)]
    streets = [Street(False, (False,) * r.cards, 0, False, Opening.POSITION, sizes[0], cap)]
    for number in range(2, r.rounds + 1):
        streets.append(Street(True, (), 0, True, Opening.POSITION, sizes[number - 1], cap))
    posted = (blinds[0], big_post) if big_post is not None else tuple(blinds)
    return State(automations, Deck.STANDARD, hand_types_of(r.rankings), tuple(streets), _BETTING[r.structure], True, ante,
                 posted, 0, stacks, count)


def stud_street_name(first, index):
    """The name of a stud betting round: the number of cards held then ('3rd street'); the round after two cards is '2nd street'."""
    n = first + (index or 0)
    return f"{n}{'st' if n % 10 == 1 and n != 11 else 'nd' if n % 10 == 2 and n != 12 else 'rd' if n % 10 == 3 and n != 13 else 'th'} street"


def up_positions(variant):
    rules = getattr(variant, "rules", None)
    return rules.up_positions if rules is not None and rules.family == "stud" else UP_POSITIONS


def stud_cards(variant):
    """Cards a stud player holds at the end."""
    return variant.hole_cards if family_of(variant) == "stud" else STUD_CARDS

_NAMES = {"A": "ace", "K": "king", "Q": "queen", "J": "jack", "T": "10", "9": "9", "8": "8", "7": "7", "6": "6", "5": "5",
          "4": "4", "3": "3", "2": "2"}
_PLURAL = {"A": "aces", "K": "kings", "Q": "queens", "J": "jacks", "T": "tens", "9": "nines", "8": "eights", "7": "sevens",
           "6": "sixes", "5": "fives", "4": "fours", "3": "threes", "2": "twos"}
ACE_LOW = "A23456789TJQK"
ACE_HIGH = "23456789TJQKA"


def rank_key(ace_low):
    order = ACE_LOW if ace_low else ACE_HIGH
    return order.index


def show_rank(rank):
    return "10" if rank == "T" else rank


def ranks_text(cards, ace_low=True):
    """'8-6-4-2-A': the ranks of the cards from the highest to the lowest in the game's own order."""
    index = rank_key(ace_low)
    return "-".join(show_rank(r) for r in sorted((c[0] for c in cards), key=index, reverse=True))


def family_of(variant):
    return getattr(variant, "family", "board")


# ---------- text for a made hand ----------
def _ace_low(hand):
    return not isinstance(hand, (StandardBadugiHand, StandardLowHand))


def detail(hand):
    """Plain-English name for the hands this module's games use, or None for any other hand type."""
    cards = [repr(c) for c in hand.cards]
    if isinstance(hand, BadugiHand):
        ace_low = _ace_low(hand)
        listed = ranks_text(cards, ace_low)
        if len(cards) == 4:
            high = max((c[0] for c in cards), key=rank_key(ace_low))
            return f"{_NAMES[high]}-high badugi ({listed})"
        word = {3: "three", 2: "two", 1: "one"}[len(cards)]
        return f"{word}-card badugi: {listed}"
    if isinstance(hand, (RegularLowHand, EightOrBetterLowHand, StandardLowHand)):
        label = hand.entry.label.value
        ace_low = _ace_low(hand)
        if label == "High card":
            return ranks_text(cards, ace_low) + " low"
        return None                                   # a paired low, or a 2-7 straight or flush: the usual name
    return None


# ---------- what a player has so far (stud streets and draw rounds) ----------
def _partial_high(cards):
    ranks = Counter(c[0] for c in cards)
    groups = sorted(ranks.items(), key=lambda kv: (-kv[1], -ACE_HIGH.index(kv[0])))
    top = groups[0]
    if top[1] == 4:
        return f"four {_PLURAL[top[0]]}"
    if top[1] == 3:
        return f"three {_PLURAL[top[0]]}"
    if top[1] == 2:
        if len(groups) > 1 and groups[1][1] == 2:
            return f"{_PLURAL[groups[0][0]]} and {_PLURAL[groups[1][0]]}"
        return f"pair of {_PLURAL[top[0]]}"
    high = max(ranks, key=ACE_HIGH.index)
    return f"{_NAMES[high]}-high"


def _partial_low(cards, qualify, ace_low=True):
    """The lowest distinct ranks among the cards so far (at most five), aces low (high in deuce-to-seven);
    `qualify` keeps only ranks up to 8."""
    order = ACE_LOW if ace_low else ACE_HIGH
    seen = sorted({c[0] for c in cards if not qualify or ACE_LOW.index(c[0]) <= 7}, key=order.index)[:5]
    return seen


def describe_pot(variant, index, cards, hand_cache=None):
    """The readout for one share of the pot from the cards held now: {'label', 'cards', 'detail'}.
    A full hand is described from PokerKit's evaluation; a stud hand of fewer than five cards from its ranks."""
    from .variants import describe, evaluate
    pot = variant.pots[index]
    if family_of(variant) == "draw" or len(cards) >= 5:
        made = evaluate(variant, cards, ())[index]
        if made is None:
            return {"label": "No low", "cards": [], "detail": "no low"}
        return describe(made)
    faces = [repr(c) for c in cards]
    low = pot.startswith("Low")
    if not low:
        return {"label": "So far", "cards": [], "detail": _partial_high(faces) + f" ({len(faces)} cards)"}
    ace_low = "(2-7)" not in pot
    ranks = _partial_low(faces, qualify="8 or better" in pot, ace_low=ace_low)
    if not ranks:
        return {"label": "So far", "cards": [], "detail": "no low cards yet"}
    text = "-".join(show_rank(r) for r in sorted(ranks, key=(ACE_LOW if ace_low else ACE_HIGH).index, reverse=True))
    paired = len({c[0] for c in faces}) < len(faces)
    return {"label": "Low draw", "cards": [], "detail": f"{text} low draw" + (" (paired)" if paired else "")}


def readout(variant, cards):
    """One description per share of the pot, for the cards a player holds now."""
    if not cards:
        return [None for _ in variant.pots]
    return [describe_pot(variant, i, cards) for i in range(len(variant.pots))]


# ---------- the draw policy of the rule bots ----------
# The policy follows the ranking of the FIRST share of the pot (the badugi half of Badacey, the high half of a high-low split):
#   badugi       keep PokerKit's best badugi subset (see `_keep_badugi`);
#   low          keep one card of each rank of eight or lower (aces count low in A-5, high in 2-7), at most five, and stand pat on a made
#                hand with no pair (and, in 2-7, no straight or flush) whose top card is a 7 with three draws left, an 8 with two, a 9 with one;
#   high         stand pat on a straight or better; otherwise keep the cards of a pair, trips or quads, else a four-flush,
#                else the two highest cards.
# A game that limits how many cards a draw may replace makes the bot throw away its worst cards first, up to the limit.
# None of this is solved play: a stated rule of thumb, the same for every bot of the table.
def badugi_type(variant):
    """The badugi hand type of a draw game (the first of its hand types)."""
    return variant.hand_types[0]


def badugi_value(rank, ace_low=True):
    """The rank as a number in the badugi order of the game: aces count 1 (Badugi, Badacey) or 14 (Badeucy)."""
    return {"A": 1 if ace_low else 14, "T": 10, "J": 11, "Q": 12, "K": 13}.get(rank) or int(rank)


STAND_PAT_LIMIT = {3: 8, 2: 9, 1: 10}      # highest card of a four-card badugi a bot stands pat with, by draws left
THREE_CARD_LIMIT = 9                          # highest card of a three-card badugi a bot keeps whole
LOW_PAT_LIMIT = {3: 7, 2: 8, 1: 9}          # highest card of a made low a bot stands pat with, by draws left
LOW_KEEP_LIMIT = 8                            # highest card a bot keeps when it breaks a low


def lead_ranking(variant):
    return ranking_of(variant.hand_types[0])


def _keep_badugi(variant, cards, draws_left):
    hand_type = badugi_type(variant)
    ace_low = hand_type is BadugiHand
    keep = list(hand_type.from_game(cards).cards)
    value = lambda c: badugi_value(c.rank.value, ace_low)
    high = max(keep, key=value)
    if len(keep) == 4 and value(high) > STAND_PAT_LIMIT.get(draws_left, 10):
        keep.remove(high)
    elif len(keep) == 3 and value(high) > THREE_CARD_LIMIT:
        keep.remove(high)
    return keep


def _keep_low(variant, cards, draws_left):
    info = RANKINGS[lead_ranking(variant)]
    ace_low = info["ace_low"]
    value = lambda c: badugi_value(c.rank.value, ace_low)
    try:
        made = info["hand"].from_game(cards, ())
        plain = made.entry.label.value == "High card"
    except ValueError:
        made, plain = None, False
    if made is not None and plain and max(value(c) for c in made.cards) <= LOW_PAT_LIMIT.get(draws_left, 9):
        return list(made.cards)
    keep, seen = [], set()
    for card in sorted(cards, key=value):
        if value(card) <= LOW_KEEP_LIMIT and card.rank.value not in seen and len(keep) < 5:
            seen.add(card.rank.value)
            keep.append(card)
    return keep or [min(cards, key=value)]


def _keep_high(variant, cards, draws_left):
    info = RANKINGS[lead_ranking(variant)]
    try:
        made = info["hand"].from_game(cards, ())
        if made.entry.label.value in ("Straight", "Flush", "Full house", "Straight flush"):
            return list(made.cards)
    except ValueError:
        pass
    ranks = Counter(c.rank for c in cards)
    keep = [c for c in cards if ranks[c.rank] > 1]
    if not keep:
        suit, count = Counter(c.suit for c in cards).most_common(1)[0]
        if count >= 4:
            keep = [c for c in cards if c.suit == suit]
        else:
            keep = sorted(cards, key=lambda c: ACE_HIGH.index(c.rank.value))[-2:]
    return keep


def _worst_first(variant, card):
    """Sort key, smallest first: the cards a bot parts with first (the highest of a low or a badugi, the lowest of a high hand)."""
    info = RANKINGS[lead_ranking(variant)]
    if info["kind"] == "high":
        return ACE_HIGH.index(card.rank.value)
    return -badugi_value(card.rank.value, info["ace_low"])


def keep_for_draw(variant, cards, draws_left):
    """The cards a bot keeps, by the stated policy above (a subset of `cards`)."""
    kind = RANKINGS[lead_ranking(variant)]["kind"]
    keep = (_keep_badugi if kind == "badugi" else _keep_low if kind == "low" else _keep_high)(variant, cards, draws_left)
    rules = getattr(variant, "rules", None)
    limit = rules.max_draw if rules is not None and rules.max_draw else len(cards)
    out = [c for c in cards if c not in keep]
    if len(out) > limit:                           # a draw may replace only `limit` cards: the best of the rest are kept too
        out.sort(key=lambda c: _worst_first(variant, c))
        keep = list(keep) + out[limit:]
    return keep


def draw_cards(variant, cards, draws_left):
    """The discards (as strings) of the bot policy above."""
    keep = keep_for_draw(variant, cards, draws_left)
    return [repr(c) for c in cards if c not in keep]
