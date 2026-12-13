"""Two-player, three-card Kuhn: ante 1, one bet of 1, no raises."""
from dataclasses import dataclass
from itertools import permutations
from random import Random
from .contracts import Action, Observation, validate_action

CARDS = ("J", "Q", "K")
LEGAL = {
    (): ("check", "bet"),
    ("check",): ("check", "bet"),
    ("bet",): ("fold", "call"),
    ("check", "bet"): ("fold", "call"),
}
TERMINALS = {
    ("check", "check"), ("bet", "fold"), ("bet", "call"),
    ("check", "bet", "fold"), ("check", "bet", "call"),
}


@dataclass(frozen=True)
class KuhnState:
    cards: tuple[str, str]
    history: tuple[str, ...] = ()

    def __post_init__(self):
        if (type(self.cards) is not tuple or len(self.cards) != 2
                or any(c not in CARDS for c in self.cards)
                or len(set(self.cards)) != 2):
            raise ValueError("Deal must contain two distinct Kuhn cards")
        if type(self.history) is not tuple or self.history not in (*LEGAL, *TERMINALS):
            raise ValueError("Invalid Kuhn history")

    @property
    def terminal(self) -> bool:
        return self.history in TERMINALS

    def observe(self) -> Observation:
        if self.terminal:
            raise ValueError("Terminal state has no acting player")
        player = len(self.history) % 2
        return Observation(player, self.cards[player] + ":" + ",".join(self.history),
                           (self.cards[player],), self.history,
                           tuple(Action(kind) for kind in LEGAL[self.history]))

    def apply(self, action: Action) -> "KuhnState":
        validate_action(self.observe(), action)
        return KuhnState(self.cards, self.history + (action.kind,))

    def payoffs(self) -> tuple[int, int]:
        if not self.terminal:
            raise ValueError("Payoffs require a terminal state")
        if self.history[-1] == "fold":
            winner = 1 - ((len(self.history) - 1) % 2)
            stake = 1
        else:
            winner = 0 if CARDS.index(self.cards[0]) > CARDS.index(self.cards[1]) else 1
            stake = 2 if self.history[-1] == "call" else 1
        value = stake if winner == 0 else -stake
        return value, -value


class KuhnGame:
    name = "kuhn"
    players = 2

    def deal(self, rng: Random) -> KuhnState:
        return KuhnState(tuple(rng.sample(CARDS, 2)))

    def restore(self, deal: tuple[str, ...]) -> KuhnState:
        return KuhnState(tuple(deal))

    def deal_of(self, state: KuhnState) -> tuple[str, ...]:
        return state.cards

    def chance_roots(self) -> tuple[tuple[KuhnState, float], ...]:
        deals = tuple(permutations(CARDS, 2))
        return tuple((KuhnState(d), 1 / len(deals)) for d in deals)
