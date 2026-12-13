"""PokerKit-backed variants for hand play and simulation.

Every variant here is built from PokerKit's own state machine, betting
structures and hand evaluators. Variants PokerKit does not ship as a named
game (5- and 6-card Omaha, pot-limit Omaha hi-lo, Big O, Dramaha) are composed
from its generic `State` with the street and hand-type definitions below; the
only code added on top of PokerKit is `HoleOnlyHighHand` for Dramaha's draw half.

PokerKit is an optional dependency: importing this module without it raises
ImportError, and the Kuhn research tools keep working.
"""
import warnings
from dataclasses import dataclass
from itertools import combinations
from random import Random

from pokerkit import (Automation, BettingStructure, Card, Deck, KuhnPokerHand, LeducHoldemHand, NoLimitShortDeckHoldem, Opening, State,
                      Street, OmahaEightOrBetterLowHand, OmahaHoldemHand, ShortDeckHoldemHand, StandardHighHand)

from . import mixed

# PokerKit warns whenever a deal has to use discarded or burned cards because the deck ran out (draw games). That is
# the policy the draw games here follow on purpose, so the warning carries no news.
warnings.filterwarnings("ignore", message=r"Returning reserved|A card being dealt")
UNKNOWN = list(Card.parse("??"))[0]

AUTOMATIONS = (
    Automation.ANTE_POSTING, Automation.BET_COLLECTION, Automation.BLIND_OR_STRADDLE_POSTING,
    Automation.HOLE_CARDS_SHOWING_OR_MUCKING, Automation.HAND_KILLING,
    Automation.CHIPS_PUSHING, Automation.CHIPS_PULLING,
)


class HoleOnlyHighHand(StandardHighHand):
    """Best five-card high hand using hole cards only (the draw half of Dramaha)."""

    @classmethod
    def from_game(cls, hole_cards, board_cards=()):
        return super().from_game(hole_cards, ())


class AtMostTwoHoleHighHand(StandardHighHand):
    """Best five-card high hand using at most two of the hole cards (Lazy Pineapple: with three hole cards, a player uses
    0, 1 or 2 of them with the board, never all three). The best of the two-card subsets covers the one- and no-card hands,
    because a hand made of fewer hole cards is always also made of a two-card subset that contains them."""

    @classmethod
    def from_game(cls, hole_cards, board_cards=()):
        hole, board = tuple(Card.clean(hole_cards)), tuple(Card.clean(board_cards))      # PokerKit passes generators: read them once
        return max(super(AtMostTwoHoleHighHand, cls).from_game(pair, board) for pair in combinations(hole, min(2, len(hole))))


class DiscardState(State):
    """PokerKit's own State for the Pineapple games with a discard. PokerKit knows the timing (a street with `draw_status` asks
    every live player to stand pat or discard before the burn card and the board of that street) and keeps the discards, but a
    discard is always followed by replacement cards. Pineapple replaces nothing, so after PokerKit has recorded a discard this
    class drops the replacement that PokerKit queued for that player and lets the dealing carry on. Exactly one card must go:
    standing pat is not a choice here."""

    def stand_pat_or_discard(self, cards=(), *, commentary=None):
        player = self.stand_patter_or_discarder_index
        cards = self.verify_standing_pat_or_discarding(cards)
        if len(cards) != 1:
            raise ValueError("Discard exactly one card")
        operation = super().stand_pat_or_discard(cards, commentary=commentary)
        self.hole_dealing_statuses[player].clear()          # no replacement card
        self._update_dealing()                                # the last discard ends the round: on to the burn card and the board
        return operation


@dataclass(frozen=True)
class Variant:
    key: str
    name: str
    summary: str
    hole_cards: int
    structure: str            # "no-limit" | "pot-limit" | "fixed-limit"
    hand_types: tuple
    pots: tuple               # what each share of the pot is awarded for
    board: bool = True
    draw_after_flop: bool = False
    kuhn: bool = False
    research: str = ""       # name of the small research game the solvers cover, if any
    board_cards: int = 5
    stacks: tuple = (200, 200)
    family: str = "board"      # "board" (hold'em, Omaha and their kin), "stud" (up and down cards) or "draw" (several draws)
    draws: int = 0             # draw rounds of a draw game
    group: str = "Hold'em and Omaha"     # the group the game picker puts it in
    table_sizes: tuple = ()    # sizes a full table may have; empty: the usual 3 to 9 that one deck can serve
    stakes: tuple = ()         # default (ante, small blind or bring-in, big blind or small bet) of a stud or draw game
    ace_low: bool = True       # aces count low in the game's lows and badugis
    rules: object = None       # mixed.Rules: the structure of a stud or draw game (the shipped ones and the designed ones)
    base: str = ""             # a fixed-limit game that is the limit version of another shipped game: that game's key
    discard_at: int = 0        # Pineapple: the betting round (street index) that opens with every live player discarding one hole card
    use_at_most: int = 0       # Lazy Pineapple: a hand may use at most this many hole cards (0: no limit of this kind)
    short: bool = False        # Short Deck: PokerKit's 36-card deck and hand type, an ante from everyone and a blind from the button only (no small or big blind)
    door: int = 0              # Courchevel: board cards dealt face up before the first betting round (the rest of the flop follows it)


VARIANTS = {v.key: v for v in (
    Variant("nlhe", "No-Limit Hold'em", "2 hole cards, use any five of seven.", 2, "no-limit",
            (StandardHighHand,), ("High hand",)),
    Variant("sd", "Short Deck (6+) Hold'em", "36 cards: the twos to fives are out. Everyone antes and the button posts a blind; "
            "no small or big blind. Hold'em play, but a flush beats a full house and A-6-7-8-9 is the lowest "
            "straight.", 2, "no-limit", (ShortDeckHoldemHand,), ("High hand",), short=True, stakes=(2, 2, 2)),
    Variant("plo", "Pot-Limit Omaha", "4 hole cards, must use exactly two.", 4, "pot-limit",
            (OmahaHoldemHand,), ("High hand",)),
    Variant("plo5", "5-Card PLO", "5 hole cards, must use exactly two.", 5, "pot-limit",
            (OmahaHoldemHand,), ("High hand",)),
    Variant("plo6", "6-Card PLO", "6 hole cards, must use exactly two.", 6, "pot-limit",
            (OmahaHoldemHand,), ("High hand",)),
    Variant("cour", "Courchevel", "5 hole cards, must use exactly two with three from the board. The first flop card is dealt face up "
            "before the first betting round; the other two follow after it. Pot-limit.", 5, "pot-limit", (OmahaHoldemHand,),
            ("High hand",), door=1),
    Variant("cour8", "Courchevel Hi-Lo (8 or better)", "5 hole cards, exactly two used for the high hand and exactly two for the low, with three board cards each. "
            "The first flop card is dealt face up before the first betting round; the other two follow after it. Pot-limit. The pot is split between the high "
            "hand and the best eight-or-better low; with no qualifying low the high hand takes it all.", 5, "pot-limit",
            (OmahaHoldemHand, OmahaEightOrBetterLowHand), ("High hand", "Low hand (8 or better)"), door=1),
    Variant("plo8", "PLO Hi-Lo (PLO8)", "4 hole cards. Pot is split between the high hand and the best "
            "eight-or-better low; with no qualifying low the high hand takes it all.", 4, "pot-limit",
            (OmahaHoldemHand, OmahaEightOrBetterLowHand), ("High hand", "Low hand (8 or better)")),
    Variant("bigo", "Big O (5-Card PLO8)", "5 hole cards, hi-lo split, eight or better.", 5, "pot-limit",
            (OmahaHoldemHand, OmahaEightOrBetterLowHand), ("High hand", "Low hand (8 or better)")),
    Variant("lhe", "Limit Hold'em", "2 hole cards, use any five of seven. Fixed-limit: every bet is the small bet before the turn "
            "and the big bet (double) on the turn and river, with at most four bets a round.", 2, "fixed-limit",
            (StandardHighHand,), ("High hand",), base="nlhe"),
    Variant("lo8", "Limit Omaha Hi-Lo", "4 hole cards, must use exactly two. Fixed-limit (small bet before the turn, big bet after, "
            "at most four bets a round). The pot is split between the high hand and the best eight-or-better low; with no "
            "qualifying low the high hand takes it all.", 4, "fixed-limit",
            (OmahaHoldemHand, OmahaEightOrBetterLowHand), ("High hand", "Low hand (8 or better)"), base="plo8"),
    Variant("dramaha", "Dramaha", "5 hole cards and one draw after the flop. Half the pot goes to the best "
            "Omaha hand with the board, half to the best five-card hand in your hole.", 5, "pot-limit",
            (OmahaHoldemHand, HoleOnlyHighHand), ("Omaha hand (board)", "Draw hand (hole cards)"),
            draw_after_flop=True, group="Draw"),
    Variant("pine", "Pineapple", "3 hole cards. After the pre-flop betting every player discards one, then it is Hold'em: "
            "use any five of your two kept cards and the board.", 3, "no-limit", (StandardHighHand,), ("High hand",),
            discard_at=1, group="Pineapple"),
    Variant("cpine", "Crazy Pineapple", "3 hole cards. You play the flop betting with all three, then discard one before the "
            "turn. After that it is Hold'em: use any five of your two kept cards and the board.", 3, "no-limit",
            (StandardHighHand,), ("High hand",), discard_at=2, group="Pineapple"),
    Variant("lpine", "Lazy Pineapple (Tahoe)", "3 hole cards and no discard. At showdown you may use at most two of them (none, "
            "one or two, with the board), never all three.", 3, "no-limit", (AtMostTwoHoleHighHand,), ("High hand",),
            use_at_most=2, group="Pineapple"),
    # The same three games with the other two betting structures: table entries only (the street list of create_state, the discard state and the
    # evaluators are the ones above; the betting structure decides the rest). Keys: f = fixed-limit, p = pot-limit, then the key of the game.
    Variant("fpine", "Limit Pineapple", "3 hole cards. After the pre-flop betting every player discards one, then it is Limit Hold'em: "
            "use any five of your two kept cards and the board. Fixed-limit: the small bet (one big blind) before the turn, the big bet "
            "(double) on the turn and river, at most four bets a round.", 3, "fixed-limit", (StandardHighHand,), ("High hand",),
            discard_at=1, group="Pineapple", base="pine"),
    Variant("fcpine", "Limit Crazy Pineapple", "3 hole cards. You play the flop betting with all three, then discard one before the "
            "turn. After that it is Limit Hold'em: use any five of your two kept cards and the board. Fixed-limit: the small bet "
            "before the turn, the big bet (double) on the turn and river, at most four bets a round.", 3, "fixed-limit",
            (StandardHighHand,), ("High hand",), discard_at=2, group="Pineapple", base="cpine"),
    Variant("flpine", "Limit Lazy Pineapple (Tahoe)", "3 hole cards and no discard. At showdown you may use at most two of them (none, "
            "one or two, with the board), never all three. Fixed-limit: the small bet before the turn, the big bet (double) on the turn "
            "and river, at most four bets a round.", 3, "fixed-limit", (AtMostTwoHoleHighHand,), ("High hand",),
            use_at_most=2, group="Pineapple", base="lpine"),
    Variant("ppine", "Pot-Limit Pineapple", "3 hole cards. After the pre-flop betting every player discards one, then it is Hold'em: "
            "use any five of your two kept cards and the board. Pot-limit: a bet or raise may be at most the pot.", 3, "pot-limit",
            (StandardHighHand,), ("High hand",), discard_at=1, group="Pineapple"),
    Variant("pcpine", "Pot-Limit Crazy Pineapple", "3 hole cards. You play the flop betting with all three, then discard one before the "
            "turn. After that it is Hold'em: use any five of your two kept cards and the board. Pot-limit: a bet or raise may be at "
            "most the pot.", 3, "pot-limit", (StandardHighHand,), ("High hand",), discard_at=2, group="Pineapple"),
    Variant("plpine", "Pot-Limit Lazy Pineapple (Tahoe)", "3 hole cards and no discard. At showdown you may use at most two of them (none, "
            "one or two, with the board), never all three. Pot-limit: a bet or raise may be at most the pot.", 3, "pot-limit",
            (AtMostTwoHoleHighHand,), ("High hand",), use_at_most=2, group="Pineapple"),
    Variant("kuhn", "Kuhn poker", "One card each, one bet of 1. The research game the solver is validated on.",
            1, "fixed-limit", (KuhnPokerHand,), ("High card",), board=False, kuhn=True, research="kuhn",
            board_cards=0, stacks=(3, 3), group="Research"),
    Variant("leduc", "Leduc hold'em", "One card each and one board card. Bets of 2, then 4, with one raise allowed "
            "per round. Pairing the board wins. Small enough to solve exactly.", 1, "fixed-limit",
            (LeducHoldemHand,), ("Best hand",), research="leduc", board_cards=1, stacks=(13, 13), group="Research"),
    Variant("razz", "Razz", "Seven-card stud played for the lowest hand. Aces are low, straights and flushes do not count "
            "against you, and the best hand is A-2-3-4-5. The highest up card brings it in.", mixed.STUD_CARDS, "fixed-limit",
            mixed.STUD_GAMES["razz"].hand_types, ("Low hand",), board=False, board_cards=0, stacks=(400, 400),
            family="stud", group="Stud", table_sizes=(3, 4, 5, 6, 7), stakes=(1, 2, 4), rules=mixed.SHIPPED_RULES["razz"]),
    Variant("badugi", "Badugi", "Four cards and three draws. Your hand is the most cards of different suits and different "
            "ranks you can make, aces low. Four cards beat three, and lower is better: A-2-3-4 is the best hand.", 4,
            "fixed-limit", mixed.DRAW_GAMES["badugi"].hand_types, ("Badugi",), board=False, board_cards=0, family="draw",
            draws=3, group="Draw", table_sizes=(3, 4, 5, 6), stakes=(0, 1, 2), rules=mixed.SHIPPED_RULES["badugi"]),
    Variant("stud", "Seven-Card Stud", "Seven cards, three face down and four face up, five betting rounds. The best "
            "five-card high hand wins. The lowest up card brings it in.", mixed.STUD_CARDS, "fixed-limit",
            mixed.STUD_GAMES["stud"].hand_types, ("High hand",), board=False, board_cards=0, stacks=(400, 400),
            family="stud", group="Stud", table_sizes=(3, 4, 5, 6, 7), stakes=(1, 2, 4), ace_low=False, rules=mixed.SHIPPED_RULES["stud"]),
    Variant("stud8", "Seven-Card Stud Hi-Lo (8 or better)", "Seven-card stud with the pot split between the best five-card "
            "high hand and the best low of eight or better (aces low, straights and flushes ignored). With no qualifying "
            "low the high hand takes it all.", mixed.STUD_CARDS, "fixed-limit",
            mixed.STUD_GAMES["stud8"].hand_types, ("High hand", "Low hand (8 or better)"), board=False, board_cards=0,
            stacks=(400, 400), family="stud", group="Stud", table_sizes=(3, 4, 5, 6, 7), stakes=(1, 2, 4), rules=mixed.SHIPPED_RULES["stud8"]),
    Variant("badacey", "Badacey", "Five cards and three draws. Half the pot goes to the best badugi (aces low), half to the "
            "best five-card A-5 low (aces low, no qualifier, straights and flushes ignored). One hand can win both halves.",
            5, "fixed-limit", mixed.DRAW_GAMES["badacey"].hand_types, ("Badugi", "Low hand (A-5)"), board=False,
            board_cards=0, family="draw", draws=3, group="Draw", table_sizes=(3, 4, 5, 6), stakes=(0, 1, 2), rules=mixed.SHIPPED_RULES["badacey"]),
    Variant("badeucy", "Badeucy", "Five cards and three draws. Half the pot goes to the best badugi (aces high), half to the "
            "best five-card deuce-to-seven low (aces high, straights and flushes count against you). One hand can win both halves.",
            5, "fixed-limit", mixed.DRAW_GAMES["badeucy"].hand_types, ("Badugi (aces high)", "Low hand (2-7)"), board=False,
            board_cards=0, family="draw", draws=3, group="Draw", table_sizes=(3, 4, 5, 6), stakes=(0, 1, 2), ace_low=False, rules=mixed.SHIPPED_RULES["badeucy"]),
    Variant("td27", "2-7 Triple Draw", "Five cards and three draws. The lowest hand wins, deuce-to-seven: aces are high, and straights "
            "and flushes count against you, so 7-5-4-3-2 is the best hand.", 5, "fixed-limit",
            mixed.DRAW_GAMES["td27"].hand_types, ("Low hand (2-7)",), board=False, board_cards=0, family="draw", draws=3,
            group="Draw", table_sizes=(3, 4, 5, 6), stakes=(0, 1, 2), ace_low=False, rules=mixed.SHIPPED_RULES["td27"]),
)}

STREET_NAMES = {False: ("Preflop", "Flop", "Turn", "River"), True: ("Preflop", "Flop", "Draw and turn", "River")}
PINEAPPLE = ("pine", "cpine", "lpine", "fpine", "fcpine", "flpine", "ppine", "pcpine", "plpine")           # the keys of the Pineapple games (see the `Variant` fields discard_at and use_at_most)


def is_pineapple(variant) -> bool:
    """True for the three-hole-card Pineapple games. Their study numbers are never the Hold'em ones (see table_agents.pineapple_share)."""
    return bool(getattr(variant, "discard_at", 0) or getattr(variant, "use_at_most", 0))


def deck_of(variant):
    """PokerKit's deck of a game: the 36-card Short Deck deck for Short Deck, the standard 52 for every other card game. Anything that
    builds a pool of cards for a game (equity, random opponents, card pickers, staged spots) takes it from here."""
    return Deck.SHORT_DECK_HOLDEM if getattr(variant, "short", False) else Deck.STANDARD


def street_name(variant, street_index, drawing=False):
    """The name of a betting round (or of the draw that opens it) for any game."""
    index = street_index or 0
    if drawing and getattr(variant, "discard_at", 0):
        return "Discard"
    if variant.family == "stud":
        if variant.rules is not None and VARIANTS.get(variant.key) is not variant:      # a designed stud game: named by the cards held
            return mixed.stud_street_name(variant.rules.first, min(index, variant.rules.rounds - 1))
        return mixed.STUD_STREETS[min(index, len(mixed.STUD_STREETS) - 1)]
    if variant.family == "draw":
        if drawing:
            return ("First", "Second", "Third")[min(max(index - 1, 0), 2)] + " draw"
        return mixed.DRAW_STREETS[min(index, len(mixed.DRAW_STREETS) - 1)]
    return STREET_NAMES[variant.draw_after_flop][min(index, 3)]


def create_state(variant: Variant, stacks, blinds=(1, 2), ante=0, big_post=None, straddle=None, posts=None) -> State:
    """PokerKit seat order. Heads-up: seat 0 is the big blind, seat 1 the button and small
    blind. Three or more players: seat 0 small blind, seat 1 big blind, last seat the button.
    In Kuhn and Leduc, seat 0 acts first.
    `big_post` (concept games only) is the amount the big blind seat posts when that is not the big blind itself
    (the Winner Takes the Button streak blind). It is a live blind: the seat's bet counts, so the minimum raise
    follows from it. The big blind stays the unit for bet sizes on every street.
    `posts` (board games of three or more players that are not fixed-limit) is a list of (seat, live, dead) for seats after the big blind: `live` is a bet posted before the cards
    (a straddle, or a blind posted out of position), `dead` is money that goes into the pot and is not a bet (a dead blind, posted like an ante for that seat only)."""
    count = len(stacks)
    if variant.rules is not None and VARIANTS.get(variant.key) is not variant:
        return mixed.build_state(variant, AUTOMATIONS, ante, tuple(blinds), stacks, count, big_post)      # a designed stud or draw game
    if variant.family == "stud":
        # blinds = (bring-in, small bet); the big bet is twice the small bet. PokerKit's own game class builds the state.
        bring_in, small_bet = blinds
        return mixed.GAMES[variant.key].create_state(AUTOMATIONS, True, ante, bring_in, small_bet, 2 * small_bet, stacks, count)
    if variant.family == "draw":
        # blinds = (small blind, big blind); the small bet is the big blind and the big bet twice that (four bets a round).
        return mixed.GAMES[variant.key].create_state(AUTOMATIONS, True, ante, tuple(blinds), blinds[1], 2 * blinds[1],
                                                     stacks, count)
    if variant.kuhn:
        streets = (Street(False, (False,), 0, False, Opening.POSITION, 1, 1),)
        return State(AUTOMATIONS, Deck.KUHN_POKER, variant.hand_types, streets, BettingStructure.FIXED_LIMIT,
                     True, 1, 0, 0, stacks, count)
    if variant.research == "leduc":
        streets = (Street(False, (False,), 0, False, Opening.POSITION, 2, 2),
                   Street(True, (), 1, False, Opening.POSITION, 4, 2))
        return State(AUTOMATIONS, Deck.LEDUC_HOLDEM, variant.hand_types, streets, BettingStructure.FIXED_LIMIT,
                     True, 1, 0, 0, stacks, count)
    big = blinds[1]
    if variant.short:       # PokerKit's own game: a 36-card deck, everyone antes, the last seat (the button) posts the blind; big is that blind and the smallest bet
        return NoLimitShortDeckHoldem.create_state(AUTOMATIONS, True, ante, {-1: big}, big, stacks, count)
    fixed = variant.structure == "fixed-limit"
    # Fixed limit: the small bet (one big blind) before the turn, the big bet (two) from the turn on, four bets a round.
    street = lambda burn, hole, board, draw, late=False: Street(burn, (False,) * hole, board, draw, Opening.POSITION,
                                                                 big * 2 if fixed and late else big, 4 if fixed else None)
    streets = (street(False, variant.hole_cards, variant.door, False), street(True, 0, 3 - variant.door, variant.discard_at == 1),
               street(True, 0, 1, variant.draw_after_flop or variant.discard_at == 2, True), street(True, 0, 1, False, True))
    structure = {"no-limit": BettingStructure.NO_LIMIT, "fixed-limit": BettingStructure.FIXED_LIMIT}.get(
        variant.structure, BettingStructure.POT_LIMIT)
    posted = (blinds[0], big_post) if big_post is not None else blinds
    if straddle and count >= 3 and not fixed:        # an under-the-gun straddle (the third seat from the small blind): posted live, the seat after it acts first
        posted = {0: posted[0], 1: posted[1], 2: straddle}
    trim = True                  # PokerKit hands back the part of an ante nobody matched; dead money must stay in the pot, so a hand with a dead blind turns that off
    if posts and count >= 3 and not fixed:
        posted = dict(posted) if isinstance(posted, dict) else dict(enumerate(posted))
        for seat, live, _ in posts:
            if live:
                posted[seat] = live
        if any(dead for _, _, dead in posts):
            ante = {seat: ante for seat in range(count)}
            for seat, _, dead in posts:
                ante[seat] += dead
            trim = False
    return (DiscardState if variant.discard_at else State)(AUTOMATIONS, Deck.STANDARD, variant.hand_types, streets, structure,
                                                           trim, ante, posted, 0, stacks, count)


class IllegalTableAction(ValueError):
    pass


_RANK_NAMES = {"2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight",
               "9": "nine", "T": "ten", "J": "jack", "Q": "queen", "K": "king", "A": "ace"}
_RANK_ORDER = "23456789TJQKA"


def _plural(rank):
    name = _RANK_NAMES[rank]
    return name + ("es" if name == "six" else "s")


def hand_detail(label, cards, low=False, short=False):
    """Plain-English name for a made five-card hand, from its label and card strings like "7s"."""
    try:
        ranks = [c[0] for c in cards]
        if any(r not in _RANK_NAMES for r in ranks):
            raise KeyError
        if low:
            ordered = sorted(ranks, key=lambda r: -1 if r == "A" else _RANK_ORDER.index(r), reverse=True)
            return "-".join(r if r != "T" else "10" for r in ordered) + " low"
        counts = {}
        for r in ranks:
            counts[r] = counts.get(r, 0) + 1
        # Groups sorted by size, then rank (high first).
        groups = sorted(counts, key=lambda r: (-counts[r], -_RANK_ORDER.index(r)))
        top = max(ranks, key=_RANK_ORDER.index)
        if set(ranks) == set("A2345") and len(ranks) == 5:
            top = "5"
        if short and set(ranks) == set("A6789") and len(ranks) == 5:       # Short Deck: A-6-7-8-9 is the lowest straight
            top = "9"
        kind = label.lower()
        if kind in ("straight flush", "straight") and len(ranks) == 5:
            if kind == "straight":
                return f"straight to the {_RANK_NAMES[top]}"
            return "royal flush" if top == "A" else f"straight flush to the {_RANK_NAMES[top]}"
        if kind == "flush":
            return f"{_RANK_NAMES[top]}-high flush"
        if kind == "four of a kind":
            return f"four {_plural(groups[0])}"
        if kind == "full house":
            return f"{_plural(groups[0])} full of {_plural(groups[1])}"
        if kind == "three of a kind":
            return f"three {_plural(groups[0])}"
        if kind == "two pair":
            return f"{_plural(groups[0])} and {_plural(groups[1])}"
        if kind == "one pair":
            return f"pair of {_plural(groups[0])}"
        if kind == "high card":
            return f"{_RANK_NAMES[top]}-high"
    except (KeyError, IndexError, TypeError, AttributeError):
        pass
    return str(label).lower()


def describe(hand):
    if hand is None:
        return None
    label = getattr(getattr(hand, "entry", None), "label", None)
    label = label.value if label is not None else "High card"
    cards = [repr(c) for c in hand.cards]
    return {"label": label, "cards": cards,
            "detail": mixed.detail(hand) or hand_detail(label, cards, low=isinstance(hand, OmahaEightOrBetterLowHand),
                                                        short=isinstance(hand, ShortDeckHoldemHand))}


def evaluate(variant: Variant, hole, board):
    """One hand per pot share; None where no hand qualifies (for example, no eight-or-better low)."""
    hands = []
    for hand_type in variant.hand_types:
        try:
            hands.append(hand_type.from_game(hole, board))
        except ValueError:
            hands.append(None)
    return hands


class HandSession:
    """One heads-up hand. All cards come from a deck shuffled with the given seed.

    Stud games (`variant.family == "stud"`) take `blinds` as (bring-in, small bet) and an ante; draw games take
    (small blind, big blind) and an optional ante. In both, fixed-limit bets follow PokerKit's own game classes."""

    def __init__(self, variant_key: str, seed: int, stacks=None, blinds=(1, 2), ante=0, stack=None):
        if variant_key not in VARIANTS:
            raise IllegalTableAction("Unknown variant")
        self.variant = VARIANTS[variant_key]
        self.family = self.variant.family
        if (self.family != "board" or self.variant.short) and tuple(blinds) == (1, 2) and stacks is None:
            blinds, ante = self.variant.stakes[1:], self.variant.stakes[0]       # the game's own default stakes
        self.blinds = blinds
        self.ante = ante
        self.start = tuple(stacks or self.variant.stacks)
        self.state = create_state(self.variant, self.start, blinds, ante)
        # PokerKit pre-shuffles its deck with the global RNG; sort first so the seed alone decides.
        self.deck = sorted(self.state.deck_cards, key=repr)
        self.full_deck = tuple(self.deck)
        Random(seed).shuffle(self.deck)
        if stack:                                       # tests: these cards come off the top, in this order
            top = list(Card.parse("".join(stack)))
            self.deck = [c for c in self.deck if c not in top] + top[::-1]
        self._reshuffle = Random(seed * 7919 + 17)      # orders the discards if a draw game runs out of cards
        self.reshuffles = 0                             # how often the discards had to be shuffled back in
        self.holes = [[], []]
        self.ups = [[], []]                             # per card: True when it is dealt face up (stud)
        self.board = []
        self.events = []
        self.folded = None
        self.bring_in_seat = None
        self.research_history = []
        if self.variant.research:
            self.events += [{"t": "post", "p": i, "amount": 1, "what": "ante"} for i in (0, 1)]
        else:
            if ante:
                self.events += [{"t": "post", "p": i, "amount": ante, "what": "ante"} for i in (0, 1)]
            if self.family != "stud":
                self.events += [{"t": "post", "p": i, "amount": bet, "what": "blind"}
                                for i, bet in enumerate(self.state.bets) if bet]
        self._deal()

    # ---- chance ----
    def _next_card(self):
        """The next card of the deck. A draw game that has used every card shuffles the discards, the burned cards and
        the folded hands back in (PokerKit's own rule, `State.reserved_cards`) in an order fixed by the seed."""
        if not self.deck:
            pool = sorted(self.state.reserved_cards, key=repr)
            self._reshuffle.shuffle(pool)
            self.deck = pool
            self.reshuffles += 1
            if not self.deck:
                raise RuntimeError("the deck ran out with no discards to reuse")
        return self.deck.pop()

    def _burn(self):
        """A stud street burns a real card only while every player can still be dealt every card still owed; the last
        burns of a full table are skipped (an unknown card is burned) so that no hand is ever short."""
        if self.family != "stud":
            return self._next_card()
        owed = sum(self.variant.hole_cards - len(self.state.hole_cards[i]) for i, live in enumerate(self.state.statuses) if live)
        return self.deck.pop() if len(self.deck) - 1 >= owed else UNKNOWN

    def _deal(self):
        state = self.state
        while state.status:
            if state.can_burn_card():
                state.burn_card(self._burn())
            elif state.can_deal_hole():
                player, card = state.hole_dealee_index, self._next_card()
                dealing = state.deal_hole(card)
                self.holes[player].append(card)
                up = bool(dealing.statuses[-1])               # read from the operation: a showdown can kill the hand at once
                self.ups[player].append(up)
                event = {"t": "hole", "p": player, "card": repr(card)}
                if self.family == "stud":
                    event["up"] = up
                self.events.append(event)
            elif state.can_deal_board():
                card = self._next_card()
                state.deal_board(card)
                self.board.append(card)
                self.events.append({"t": "board", "card": repr(card)})
            else:
                break
        if not state.status and not any(e["t"] == "end" for e in self.events):
            self.events.append({"t": "end", "payoffs": list(state.payoffs), "showdown": self.folded is None})

    # ---- queries ----
    @property
    def terminal(self) -> bool:
        return not self.state.status

    @property
    def to_act(self):
        """Seat that must decide now, or None."""
        state = self.state
        if not state.status:
            return None
        if state.stand_patter_or_discarder_index is not None:
            return state.stand_patter_or_discarder_index
        return state.actor_index

    @property
    def drawing(self) -> bool:
        return self.state.status and self.state.stand_patter_or_discarder_index is not None

    @property
    def pot(self) -> int:
        return sum(self.start) - sum(self.state.stacks)

    @property
    def street(self) -> str:
        if self.variant.kuhn:
            return "Betting"
        if self.variant.research == "leduc" and not self.terminal:
            return f"Round {(self.state.street_index or 0) + 1}"
        if self.terminal and self.folded is None:
            return "Showdown"
        return street_name(self.variant, min(self.state.street_index or 0, 3 if self.family != "stud" else 4), self.drawing)

    @property
    def bring_in_pending(self) -> bool:
        return self.family == "stud" and bool(self.state.bring_in_status)

    def raise_cap_reached(self) -> bool:
        """True when a fixed-limit round has used every bet it allows (PokerKit stops offering raises)."""
        state = self.state
        street = state.street
        limit = getattr(street, "max_completion_betting_or_raising_count", None)
        return bool(limit) and state.completion_betting_or_raising_count >= limit and max(state.bets) > 0

    def legal(self):
        state = self.state
        if self.to_act is None:
            return None
        if self.drawing:
            if self.variant.discard_at:                  # Pineapple: exactly one card goes, nothing comes back, no standing pat
                return {"kind": "draw", "min": 1, "max": 1, "round": 1, "of": 1, "discard_one": True,
                        "flag": repr(self.holes[self.to_act][-1])}      # the card the clock throws if time runs out
            rules = self.variant.rules
            return {"kind": "draw", "max": min(len(self.holes[self.to_act]), rules.max_draw or len(self.holes[self.to_act]))
                    if rules is not None else len(self.holes[self.to_act]),
                    "round": max(1, state.street_index) if self.family == "draw" else 1, "of": self.variant.draws}      # the draw before betting round N is draw N
        me = state.actor_index
        bring = self.bring_in_pending
        call = state.effective_bring_in_amount if bring else state.checking_or_calling_amount
        out = {"kind": "bet", "fold": call > 0 and not bring, "call": call, "raise": None}
        if bring:
            out["bring_in"] = True
        if state.can_complete_bet_or_raise_to():
            low = state.min_completion_betting_or_raising_to_amount
            high = state.max_completion_betting_or_raising_to_amount
            top, mine = max(state.bets), state.bets[me]
            after_call = self.pot + (top - mine)
            fixed = self.variant.structure == "fixed-limit" and not self.variant.research
            sizes = [("Min", low)]
            if not self.variant.research and not fixed:
                for label, fraction in (("½ pot", 0.5), ("¾ pot", 0.75), ("Pot", 1.0)):
                    sizes.append((label, top + round(fraction * after_call)))
                sizes.append(("All in" if high >= state.stacks[me] + mine else "Max", high))
            presets, seen = [], set()
            for label, amount in sizes:
                if label not in ("Min", "All in", "Max") and int(amount) >= high:
                    continue                      # a pot fraction the stack cannot cover is just the all-in
                amount = max(low, min(high, int(amount)))
                if amount not in seen:
                    seen.add(amount)
                    presets.append({"label": label, "to": amount})
            blinds = getattr(self, "blinds", None)
            try:                                  # one big blind per press of the − / + buttons
                step = int(blinds["big"] if isinstance(blinds, dict) else blinds[1])
            except (TypeError, KeyError, IndexError, ValueError):
                step = 1
            completing = self.family == "stud" and state.street_index == 0 and top <= (self.blinds[0] if self.blinds else 0)
            out["raise"] = {"min": low, "max": high, "verb": "Complete" if completing else "Bet" if top == 0 else "Raise",
                            "presets": presets, "step": max(1, step)}
            if fixed:
                out["raise"]["fixed"] = True
        elif self.variant.structure == "fixed-limit" and not self.variant.research and self.raise_cap_reached() and call > 0:
            out["capped"] = True
        return out

    # ---- decisions ----
    def act(self, seat: int, action: dict):
        state = self.state
        if type(action) is not dict or self.to_act != seat:
            raise IllegalTableAction("It is not that seat's turn")
        legal, kind = self.legal(), action.get("kind")
        if legal["kind"] == "draw":
            if kind != "draw":
                raise IllegalTableAction("Choose the cards to discard")
            discard = action.get("discard", [])
            mine = [repr(c) for c in self.holes[seat]]
            if (type(discard) is not list or len(set(discard)) != len(discard)
                    or any(type(c) is not str or c not in mine for c in discard)):
                raise IllegalTableAction("Discards must be distinct cards from your own hand")
            if len(discard) < legal.get("min", 0):
                raise IllegalTableAction("Discard one card: in Pineapple you cannot keep all three")
            if len(discard) > legal["max"]:
                raise IllegalTableAction(f"At most {legal['max']} card{'s' if legal['max'] != 1 else ''} can be exchanged in one draw"
                                         if not legal.get("discard_one") else "Discard exactly one card")
            cards = [c for c in self.holes[seat] if repr(c) in discard]
            state.stand_pat_or_discard(cards)
            keep = [i for i, c in enumerate(self.holes[seat]) if repr(c) not in discard]
            self.holes[seat] = [self.holes[seat][i] for i in keep]
            self.ups[seat] = [self.ups[seat][i] for i in keep]
            self.events.append({"t": "draw", "p": seat, "n": len(cards), "discard": discard})
        elif kind == "fold":
            if not legal["fold"]:
                raise IllegalTableAction("You can check for free, so folding is not offered" if not legal.get("bring_in")
                                         else "The bring-in is forced: bring it in or complete the bet")
            state.fold()
            self.folded = seat
            self.research_history.append("fold")
            self.events.append({"t": "act", "p": seat, "kind": "fold"})
        elif kind == "call":
            if legal.get("bring_in"):
                amount = state.post_bring_in().amount
                self.bring_in_seat = seat
                self.events.append({"t": "act", "p": seat, "kind": "bringin", "amount": amount,
                                    "allin": state.stacks[seat] == 0})
            else:
                amount = state.check_or_call().amount
                self.research_history.append("call" if amount else "check")
                self.events.append({"t": "act", "p": seat, "kind": "call" if amount else "check", "amount": amount,
                                    "allin": state.stacks[seat] == 0})
        elif kind == "raise":
            to = action.get("to")
            if legal["raise"] is None:
                raise IllegalTableAction("Betting or raising is not possible here")
            if type(to) is not int or not legal["raise"]["min"] <= to <= legal["raise"]["max"]:
                raise IllegalTableAction(f"Amount must be a whole number from {legal['raise']['min']} to {legal['raise']['max']}")
            complete = legal["raise"]["verb"] == "Complete"
            verb = "bet" if legal["raise"]["verb"] == "Bet" or (complete and max(state.bets) == 0) else "raise"
            state.complete_bet_or_raise_to(to)
            self.research_history.append(verb)
            event = {"t": "act", "p": seat, "kind": verb, "to": to, "allin": state.stacks[seat] == 0}
            if complete:
                event["complete"] = True
            self.events.append(event)
        else:
            raise IllegalTableAction("Unknown action")
        self._deal()

    # ---- views ----
    def results(self):
        """Per pot share: both hands and who takes it. Only meaningful at showdown."""
        mine = [evaluate(self.variant, self.holes[i], self.board) for i in (0, 1)]
        out = []
        for index, label in enumerate(self.variant.pots):
            a, b = mine[0][index], mine[1][index]
            winner = None if a is None and b is None else 0 if b is None or (a is not None and a > b) \
                else 1 if a is None or b > a else "split"
            out.append({"pot": label, "hands": [describe(a), describe(b)], "winner": winner})
        return out

    def made(self, seat):
        """What the seat has so far, one entry per share of the pot."""
        if self.family == "board":
            if self.variant.discard_at and len(self.holes[seat]) > 2:        # a discard is still to come: the hand is not two cards yet
                return [None] * len(self.variant.pots)
            return [describe(h) for h in evaluate(self.variant, self.holes[seat], self.board)]
        return mixed.readout(self.variant, self.holes[seat])

    def draw_counts(self):
        """Per seat, how many cards each completed draw round replaced (public information)."""
        counts = [[], []]
        for event in self.events:
            if event["t"] == "draw":
                counts[event["p"]].append(event["n"])
        return counts

    def view(self, seat: int, since: int = 0, up_all: bool = False) -> dict:
        """What `seat` is allowed to see. The other hand is revealed only at showdown (a stud hand always shows its up cards)."""
        showdown = self.terminal and self.folded is None
        events = []
        for event in self.events[since:]:
            event = dict(event)
            if event["t"] == "hole" and event["p"] != seat and not event.get("up") and not up_all:
                del event["card"]
            if event["t"] == "draw" and event["p"] != seat:
                del event["discard"]
            events.append(event)
        other = 1 - seat
        out = {
            "variant": self.variant.key, "name": self.variant.name, "pots": list(self.variant.pots),
            "family": self.family,
            "seat": seat, "button": None if self.variant.research or self.family == "stud" else 1, "street": self.street,
            "hole": [repr(c) for c in self.holes[seat]],
            "opponent_hole": [repr(c) for c in self.holes[other]] if (showdown or up_all) else None,
            "opponent_cards": len(self.holes[other]),
            "board": [repr(c) for c in self.board],
            "pot": self.pot, "stacks": list(self.state.stacks), "bets": list(self.state.bets),
            "to_act": self.to_act, "legal": self.legal() if self.to_act == seat else None,
            "terminal": self.terminal, "folded": self.folded,
            "payoff": self.state.payoffs[seat] if self.terminal else None,
            "results": self.results() if showdown else None,
            "made": self.made(seat),
            "start": list(self.start),
            "blinds": None if self.variant.research else list(self.blinds),
            "events": events, "event_count": len(self.events),
        }
        if self.family != "board":
            out.update(ante=self.ante, hole_up=list(self.ups[seat]),
                       opponent_shown=[repr(c) if up or up_all else None for c, up in zip(self.holes[other], self.ups[other])],
                       bring_in=self.bring_in_seat, draws=self.draw_counts(), draws_total=self.variant.draws)
        return out
