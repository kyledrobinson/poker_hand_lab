from random import Random
from typing import Callable
from .contracts import Action, Observation, action_key


class RandomAgent:
    """Uniform over the supplied discrete legal action menu."""
    name = "random-v1"

    def act(self, observation: Observation, rng: Random) -> Action:
        return rng.choice(observation.legal_actions)


class KuhnRuleAgent:
    """Simple benchmark, deliberately not an equilibrium strategy."""
    name = "kuhn-rule-v1"

    def act(self, observation: Observation, rng: Random) -> Action:
        card = observation.private_cards[0]
        preferences = (("bet", "call", "check") if card == "K"
                       else ("check", "call", "fold") if card == "Q"
                       else ("check", "fold"))
        for kind in preferences:
            for action in observation.legal_actions:
                if action.kind == kind:
                    return action
        raise ValueError("Observation is not supported by KuhnRuleAgent")


class TabularPolicyAgent:
    """Samples from a stored policy: {information_set: {action_key: probability}}."""

    def __init__(self, policy: dict[str, dict[str, float]], name: str = "tabular-policy"):
        self.policy = policy
        self.name = name

    def act(self, observation: Observation, rng: Random) -> Action:
        row = self.policy.get(observation.information_set)
        if row is None:
            raise ValueError(f"Policy has no entry for {observation.information_set!r}")
        weights = [row.get(action_key(a), 0.0) for a in observation.legal_actions]
        if sum(weights) <= 0:
            raise ValueError(f"Policy puts no weight on legal actions at {observation.information_set!r}")
        return rng.choices(observation.legal_actions, weights=weights)[0]


class HumanAgent:
    """Prompts a person. I/O is injected so the agent is testable and UI-agnostic."""
    name = "human"

    def __init__(self, ask: Callable[[str], str] = input, tell: Callable[[str], None] = print):
        self.ask, self.tell = ask, tell

    def act(self, observation: Observation, rng: Random) -> Action:
        menu = {action_key(a): a for a in observation.legal_actions}
        self.tell(f"Your card: {' '.join(observation.private_cards)} | "
                  f"history: {' '.join(observation.public_history) or '(none)'}")
        while True:
            choice = self.ask(f"Action [{' / '.join(menu)}]: ").strip().lower()
            if choice in menu:
                return menu[choice]
            self.tell("Not a legal action here.")
