"""Winner Takes the Button: who has the button and who posts which blind, as pure bookkeeping.

No PokerKit here. `ButtonTracker` is given the seats, the stacks after a hand is paid out and who the hand's
winner is (the holders of the best hand at showdown, or the last player standing) and returns the next button
seat, the blind seats, the size of the big blind post and the streak. The rules are the designer's; every case
the designer has not decided carries a stated default, listed in `UNDECIDED` and labelled "not yet decided by
the designer" wherever it is shown. Nothing here says the rule is balanced or solved.

Seats are numbered 0..n-1 clockwise, so "to the left of" a seat is the next higher number.
"""
from dataclasses import dataclass
from typing import Optional

STREAK_WINS = 3            # the designer's number: hands in a row by one player before the big blind grows
STREAK_BIG_BLIND = 3       # the designer's number: big blinds the big blind seat then posts
WINS_RANGE = (2, 6)
BIG_RANGE = (2, 10)

# How a hand's winner was found, as shown in the "why the button is here" line.
BEST, STANDING, STACK, STAYS = "best hand", "last player standing", "tie broken by biggest stack", "tie and equal stacks: stays"
REASONS = (BEST, STANDING, STACK, STAYS)


def decided(streak_wins=STREAK_WINS, streak_bb=STREAK_BIG_BLIND) -> list[str]:
    """The designer's rules, in his order. The streak numbers are the ones in force (editable on the Design tab)."""
    changed = lambda value, own: f" (the designer's number is {own}; this concept uses {value})" if value != own else ""
    return [
        "After each hand the button moves to the seat of the hand's winner. Players do not change seats.",
        "Blinds follow the button: the small blind is the first seat to the left of the button, the big blind the second.",
        "The hand's winner is the player with the best hand at showdown, however the pots split and whichever side pot "
        "was bigger. With no showdown, the winner is the last player left in the hand.",
        "If the best hand is tied between players, the button goes to the tied player with the biggest stack (stacks as "
        "they stand after the hand is paid out).",
        f"Streak rule: when the same player has won {streak_wins} hands in a row{changed(streak_wins, STREAK_WINS)}, then from the next "
        f"hand on, and on every hand while that streak continues, the big blind (the second seat to the left of the button) "
        f"posts {streak_bb} big blinds instead of 1{changed(streak_bb, STREAK_BIG_BLIND)}. It goes back to 1 big blind as soon as "
        "someone else wins a hand.",
        f"Heads-up: the winner has the button and posts the small blind; the other player posts the big blind "
        f"(and the {streak_bb} big blinds on a streak).",
    ]


def undecided(streak_bb=STREAK_BIG_BLIND) -> list[str]:
    """Cases the designer has not decided, each with the default this software uses."""
    return [
        "Tie on best hand and equal stacks: the button stays where it is. This counts as a win for nobody, so the streak ends.",
        "Hi-lo games: the best hand is taken to be the best high hand.",
        f"The {streak_bb} bb post is a live big blind: it counts as that player's bet, and the minimum raise is based on it "
        "(the smallest raise goes to the post plus one big blind).",
        "A seat that cannot cover a blind posts what it has and is all in, as PokerKit does. Busted seats (no chips) are "
        "skipped for the button and the blinds. If the button stays at a seat that has busted, it passes to the next seat with chips.",
        "The first hand of a session: the button is on a seat chosen by the seed, and there is no streak.",
        "Tournament levels and the antes schedule: not modelled.",
        "Rebuy all: every seat gets the starting stack back and the button and the streak stay as they are. If you are the "
        "one who is out of chips, the table waits for a rebuy instead of dealing hands you are not in.",
    ]


class ButtonError(ValueError):
    pass


@dataclass(frozen=True)
class Setup:
    """Who sits where for one hand."""
    button: int
    small: int
    big: int
    order: tuple            # active seats from the small blind round to the button (heads-up: button first)
    big_multiple: int       # big blinds the big blind seat posts: 1, or the streak blind
    streak_owner: Optional[int]
    streak_length: int

    @property
    def streak_blind(self) -> bool:
        return self.big_multiple > 1


@dataclass(frozen=True)
class Verdict:
    """The outcome of one hand for the button: who got it, why, and the tracker for the next hand."""
    winner: Optional[int]   # None when a tie on best hand and stacks leaves nobody the winner
    reason: str             # one of REASONS
    tied: tuple             # seats that held the best hand when it was tied, else ()
    tracker: "ButtonTracker"


@dataclass(frozen=True)
class ButtonTracker:
    seats: int
    button: int
    streak_wins: int = STREAK_WINS
    streak_big_blind: int = STREAK_BIG_BLIND
    owner: Optional[int] = None     # the player who won the latest hands in a row
    length: int = 0                 # how many in a row
    policy: str = "winner"          # "winner", or "rotate" (the ordinary button, used as the comparison in tests)

    def __post_init__(self):
        if type(self.seats) is not int or not 2 <= self.seats <= 9:
            raise ButtonError("A table has 2 to 9 seats")
        if type(self.button) is not int or not 0 <= self.button < self.seats:
            raise ButtonError("The button must be on a seat of the table")
        if self.policy not in ("winner", "rotate"):
            raise ButtonError("policy must be winner or rotate")
        if (type(self.streak_wins) is not int or not WINS_RANGE[0] <= self.streak_wins <= WINS_RANGE[1]
                or type(self.streak_big_blind) is not int or not BIG_RANGE[0] <= self.streak_big_blind <= BIG_RANGE[1]):
            raise ButtonError(f"The streak is {WINS_RANGE[0]} to {WINS_RANGE[1]} wins and {BIG_RANGE[0]} to {BIG_RANGE[1]} big blinds")

    # ---- helpers ----
    def _stacks(self, stacks):
        if len(stacks) != self.seats or any(type(s) is not int or s < 0 for s in stacks):
            raise ButtonError("Give one whole-number stack per seat")
        return stacks

    def _next_with_chips(self, seat, stacks, include_self=False):
        for step in range(0 if include_self else 1, self.seats + 1):
            candidate = (seat + step) % self.seats
            if stacks[candidate] > 0:
                return candidate
        raise ButtonError("Nobody has chips")

    # ---- the next hand ----
    def setup(self, stacks) -> Setup:
        """The button, blind seats and big blind post for a hand dealt with these stacks. Seats with no chips sit out."""
        stacks = self._stacks(stacks)
        active = [s for s in range(self.seats) if stacks[s] > 0]
        if len(active) < 2:
            raise ButtonError("At least two seats need chips to deal a hand")
        button = self._next_with_chips(self.button, stacks, include_self=True)
        clockwise = [s for s in (list(range(button + 1, self.seats)) + list(range(0, button + 1))) if stacks[s] > 0]
        order = (button, clockwise[0]) if len(active) == 2 else tuple(clockwise)      # heads-up: the button is the small blind
        small, big = order[0], order[1]
        streak = self.policy == "winner" and self.owner is not None and self.length >= self.streak_wins
        return Setup(button, small, big, order, self.streak_big_blind if streak else 1, self.owner, self.length)

    def finish(self, stacks_after, best=None, standing=None) -> Verdict:
        """Settle a hand. `stacks_after`: every seat's chips once the hand is paid out. Give either `best` (the seats
        holding the best hand at showdown; more than one when it is tied) or `standing` (the last player left)."""
        stacks = self._stacks(stacks_after)
        if (best is None) == (standing is None):
            raise ButtonError("Give the holders of the best hand, or the last player standing, not both")
        named = list(best or []) + ([standing] if standing is not None else [])
        if any(type(s) is not int or not 0 <= s < self.seats for s in named):
            raise ButtonError("That seat is not at the table")
        tied = ()
        if standing is not None:
            seats, reason = [standing], STANDING
        else:
            seats = sorted(set(best))
            if not seats:
                raise ButtonError("A showdown has at least one best hand")
            reason = BEST
            if len(seats) > 1:
                tied = tuple(seats)
                top = max(stacks[s] for s in seats)
                leaders = [s for s in seats if stacks[s] == top]
                seats, reason = (leaders, STACK) if len(leaders) == 1 else ([], STAYS)
        winner = seats[0] if seats else None
        if winner is not None and stacks[winner] <= 0:
            raise ButtonError("A hand's winner always has chips left; these stacks do not")
        if winner is None:
            owner, length = None, 0                       # a win for nobody ends the streak
        elif winner == self.owner:
            owner, length = winner, self.length + 1
        else:
            owner, length = winner, 1
        if self.policy == "rotate":
            button = self._next_with_chips(self.button, stacks)
        elif winner is not None:
            button = winner
        else:
            button = self._next_with_chips(self.button, stacks, include_self=True)       # stays, unless that seat has busted
        nxt = ButtonTracker(self.seats, button, self.streak_wins, self.streak_big_blind, owner, length, self.policy)
        return Verdict(winner, reason, tied, nxt)


def draft_r2() -> dict:
    """The structured ruleset draft `drafts/winner-takes-the-button.r2.json` (the file is written from this)."""
    return {
        "schema_version": 1, "ruleset_id": "winner-takes-the-button", "revision": 2,
        "name": "Winner Takes the Button (the designer's rules, revision 2)", "variant": "nlh", "players": 6,
        "button_policy": "winner",
        "rules": {
            "seats": "fixed", "button_moves_to": "hand-winner", "blinds_follow_button": True,
            "hand_winner": "best-hand-at-showdown-else-last-player-standing",
            "best_hand_tie": "biggest-stack-after-payout",
            "streak": {"wins_in_a_row": STREAK_WINS, "big_blind_posts_bb": STREAK_BIG_BLIND, "from": "next-hand",
                       "ends_when": "another-player-wins-a-hand"},
            "heads_up": {"button_posts": "small-blind", "other_posts": "big-blind"},
            "defaults_not_yet_decided": {
                "tie_and_equal_stacks": "button-stays-streak-ends",
                "hi_lo_best_hand": "best-high-hand",
                "streak_blind": "live-big-blind-min-raise-based-on-it",
                "short_or_busted_seat": "posts-what-it-has-busted-seats-skipped",
                "first_hand_button": "chosen-by-seed-no-streak",
                "tournament_levels_antes": "not-modelled",
                "rebuy": "stacks-reset-button-and-streak-unchanged",
            },
        },
        "unresolved": undecided(),
    }


def validate_rules(rules) -> dict:
    """The structured `rules` of a ruleset draft: exactly the fields `draft_r2` has, each with a value this software
    knows how to play. Raises ValueError naming the first problem."""
    template = draft_r2()["rules"]
    if type(rules) is not dict or set(rules) != set(template):
        raise ValueError("rules must contain exactly the Winner Takes the Button fields")
    for key, known in template.items():
        value = rules[key]
        if key == "streak":
            if type(value) is not dict or set(value) != set(known):
                raise ValueError("rules.streak has the wrong fields")
            for number, (low, high) in (("wins_in_a_row", WINS_RANGE), ("big_blind_posts_bb", BIG_RANGE)):
                if type(value[number]) is not int or not low <= value[number] <= high:
                    raise ValueError(f"rules.streak.{number} must be a whole number from {low} to {high}")
            for text in ("from", "ends_when"):
                if value[text] != known[text]:
                    raise ValueError(f"rules.streak.{text} must be {known[text]!r}")
        elif type(known) is dict:
            if type(value) is not dict or value != known:
                raise ValueError(f"rules.{key} must be {known!r}")
        elif value != known or type(value) is not type(known):
            raise ValueError(f"rules.{key} must be {known!r}")
    return rules
