"""Leduc hold'em: two players, six cards (J, Q, K in two suits), ante 1.

Round 1 bets are 2, round 2 bets are 4, at most one bet and one raise per round.
One public card is revealed between the rounds. A pair with the public card wins;
otherwise the higher private card wins; equal ranks split.

The public card is fixed at the deal and hidden from observations until round 2,
so all chance sits at the root and the tabular solvers can enumerate it.
"""
from collections import Counter
from dataclasses import dataclass
from itertools import permutations
from random import Random
from .contracts import Action, Observation, validate_action

RANKS = ("J", "Q", "K")
DECK = ("J", "J", "Q", "Q", "K", "K")
BET = (2, 4)
ROUND_BREAK = "/"


def _rounds(history):
    rounds, current = [], []
    for kind in history:
        if kind == ROUND_BREAK:
            rounds.append(current)
            current = []
        else:
            current.append(kind)
    rounds.append(current)
    return rounds


def _closed(actions) -> bool:
    return actions[-2:] == ["check", "check"] or (bool(actions) and actions[-1] == "call")


@dataclass(frozen=True)
class LeducState:
    cards: tuple[str, str]
    board: str
    history: tuple[str, ...] = ()

    def __post_init__(self):
        dealt = Counter(self.cards + (self.board,)) if type(self.cards) is tuple else None
        if (dealt is None or len(self.cards) != 2 or any(c not in RANKS for c in dealt)
                or any(n > 2 for n in dealt.values())):
            raise ValueError("Deal must be two private cards and a board card from the six-card deck")
        if type(self.history) is not tuple:
            raise ValueError("History must be a tuple")

    @property
    def rounds(self):
        return _rounds(self.history)

    @property
    def terminal(self) -> bool:
        rounds = self.rounds
        return rounds[-1][-1:] == ["fold"] or (len(rounds) == 2 and _closed(rounds[1]))

    def _legal(self):
        actions = self.rounds[-1]
        if not actions or actions[-1] == "check":
            return ("check", "bet")
        raised = sum(a in ("bet", "raise") for a in actions) >= 2
        return ("fold", "call") if raised else ("fold", "call", "raise")

    def observe(self) -> Observation:
        if self.terminal:
            raise ValueError("Terminal state has no acting player")
        rounds = self.rounds
        player = len(rounds[-1]) % 2
        board = self.board if len(rounds) == 2 else ""
        key = f"{self.cards[player]}:{board}:{','.join(self.history)}"
        return Observation(player, key, (self.cards[player],), self.history,
                           tuple(Action(kind) for kind in self._legal()))

    def apply(self, action: Action) -> "LeducState":
        validate_action(self.observe(), action)
        history = self.history + (action.kind,)
        rounds = _rounds(history)
        if len(rounds) == 1 and _closed(rounds[0]):
            history += (ROUND_BREAK,)
        return LeducState(self.cards, self.board, history)

    def contributions(self) -> list[int]:
        total = [1, 1]
        for index, actions in enumerate(self.rounds):
            level = [0, 0]
            for turn, kind in enumerate(actions):
                player = turn % 2
                if kind == "bet":
                    level[player] = BET[index]
                elif kind == "raise":
                    level[player] = level[1 - player] + BET[index]
                elif kind == "call":
                    level[player] = level[1 - player]
            total = [total[0] + level[0], total[1] + level[1]]
        return total

    def payoffs(self) -> tuple[int, int]:
        if not self.terminal:
            raise ValueError("Payoffs require a terminal state")
        paid, last = self.contributions(), self.rounds[-1]
        if last[-1] == "fold":
            folder = (len(last) - 1) % 2
            value = -paid[0] if folder == 0 else paid[1]
        else:
            strength = [(c == self.board, RANKS.index(c)) for c in self.cards]
            value = paid[1] if strength[0] > strength[1] else -paid[0] if strength[1] > strength[0] else 0
        return value, -value


class LeducGame:
    name = "leduc"
    players = 2

    def deal(self, rng: Random) -> LeducState:
        a, b, board = rng.sample(DECK, 3)
        return LeducState((a, b), board)

    def restore(self, deal: tuple[str, ...]) -> LeducState:
        return LeducState((deal[0], deal[1]), deal[2])

    def deal_of(self, state: LeducState) -> tuple[str, ...]:
        return state.cards + (state.board,)

    def chance_roots(self) -> tuple[tuple[LeducState, float], ...]:
        counts = Counter(permutations(DECK, 3))          # 120 ordered deals, 24 distinct by rank
        total = sum(counts.values())
        return tuple((LeducState((a, b), board), n / total) for (a, b, board), n in sorted(counts.items()))
