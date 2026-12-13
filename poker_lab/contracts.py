"""Shared, engine-independent boundaries for agents and game adapters."""
from dataclasses import dataclass
from random import Random
from typing import Protocol


@dataclass(frozen=True)
class Action:
    kind: str
    amount: int | None = None


@dataclass(frozen=True)
class Observation:
    player: int
    information_set: str
    private_cards: tuple[str, ...]
    public_history: tuple[str, ...]
    legal_actions: tuple[Action, ...]


class Agent(Protocol):
    """Agents receive only the acting player's immutable information view."""
    name: str

    def act(self, observation: Observation, rng: Random) -> Action: ...


class GameState(Protocol):
    """Chance is resolved by the adapter with an explicit recorded seed/deal."""
    @property
    def terminal(self) -> bool: ...
    def observe(self) -> Observation: ...
    def apply(self, action: Action) -> "GameState": ...
    def payoffs(self) -> tuple[int, ...]: ...


class Game(Protocol):
    """A playable environment. All chance is explicit so hands can be replayed."""
    name: str
    players: int

    def deal(self, rng: Random) -> GameState: ...
    def restore(self, deal: tuple[str, ...]) -> GameState: ...
    def deal_of(self, state: GameState) -> tuple[str, ...]: ...
    def chance_roots(self) -> tuple[tuple[GameState, float], ...]: ...


def action_key(action: Action) -> str:
    """Stable text key used in stored policies and event logs."""
    return action.kind if action.amount is None else f"{action.kind}:{action.amount}"


class IllegalAction(ValueError):
    pass


def validate_action(observation: Observation, action: Action) -> None:
    # Strict types avoid bool == int surprises and untrusted custom equality.
    if (type(action) is not Action or type(action.kind) is not str
            or (action.amount is not None and type(action.amount) is not int)
            or action not in observation.legal_actions):
        raise IllegalAction(f"Illegal action for player {observation.player}: {action!r}")
