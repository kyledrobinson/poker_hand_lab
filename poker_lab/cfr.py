"""Tabular CFR and CFR+ for small two-player zero-sum games.

Research implementations for algorithm validation on games whose full tree can
be enumerated (Kuhn now, Leduc next). They are not abstractions or solvers for
full-scale NLH or PLO and must not be described as such.

  cfr   vanilla CFR: simultaneous updates, regret matching, uniform averaging
  cfr+  alternating updates, regret matching+, linear averaging
"""
from .contracts import Game, GameState, action_key
from math import isfinite

VARIANTS = ("cfr", "cfr+")
Policy = dict[str, dict[str, float]]


class CFRTrainer:
    def __init__(self, game: Game, variant: str = "cfr+"):
        if variant not in VARIANTS:
            raise ValueError(f"variant must be one of {VARIANTS}")
        if game.players != 2:
            raise ValueError("CFR here supports two-player zero-sum games only")
        self.game, self.variant = game, variant
        self.roots = game.chance_roots()
        self.iteration = 0
        self.actions: dict[str, list[str]] = {}
        self.regret: dict[str, list[float]] = {}
        self.strategy_sum: dict[str, list[float]] = {}

    # -- training ---------------------------------------------------------
    def _sigma(self, key: str, cache: dict) -> list[float]:
        if key not in cache:
            positive = [max(r, 0.0) for r in self.regret[key]]
            total = sum(positive)
            n = len(positive)
            cache[key] = [p / total for p in positive] if total > 0 else [1.0 / n] * n
        return cache[key]

    def _walk(self, state: GameState, reach: list[float], chance: float,
              updating, weight: float, cache: dict, delta: dict) -> float:
        """Returns the expected value for player 0."""
        if state.terminal:
            return state.payoffs()[0]
        observation = state.observe()
        key, player = observation.information_set, observation.player
        legal = observation.legal_actions
        if key not in self.actions:
            self.actions[key] = [action_key(a) for a in legal]
            self.regret[key] = [0.0] * len(legal)
            self.strategy_sum[key] = [0.0] * len(legal)
        sigma = self._sigma(key, cache)
        values = []
        for i, action in enumerate(legal):
            child = list(reach)
            child[player] *= sigma[i]
            values.append(self._walk(state.apply(action), child, chance,
                                     updating, weight, cache, delta))
        node = sum(s * v for s, v in zip(sigma, values))
        if updating is None or updating == player:
            sign = 1.0 if player == 0 else -1.0
            counterfactual = chance * reach[1 - player]
            row = delta.setdefault(key, [0.0] * len(legal))
            for i in range(len(legal)):
                row[i] += counterfactual * sign * (values[i] - node)
                self.strategy_sum[key][i] += weight * reach[player] * sigma[i]
        return node

    def _pass(self, updating, weight: float) -> None:
        cache, delta = {}, {}   # strategies are frozen for the whole pass
        for root, probability in self.roots:
            self._walk(root, [1.0, 1.0], probability, updating, weight, cache, delta)
        for key, row in delta.items():
            for i, change in enumerate(row):
                value = self.regret[key][i] + change
                self.regret[key][i] = max(value, 0.0) if self.variant == "cfr+" else value

    def train(self, iterations: int) -> None:
        if type(iterations) is not int or iterations < 0:
            raise ValueError("iterations must be a nonnegative integer")
        for _ in range(iterations):
            self.iteration += 1
            if self.variant == "cfr+":
                for player in (0, 1):
                    self._pass(player, float(self.iteration))
            else:
                self._pass(None, 1.0)

    # -- results ----------------------------------------------------------
    def average_policy(self) -> Policy:
        policy = {}
        for key in sorted(self.actions):
            total = sum(self.strategy_sum[key])
            n = len(self.actions[key])
            probs = ([s / total for s in self.strategy_sum[key]] if total > 0
                     else [1.0 / n] * n)
            policy[key] = dict(zip(self.actions[key], probs))
        return policy

    # -- checkpoints ------------------------------------------------------
    def to_dict(self) -> dict:
        return {"format": 1, "game": self.game.name, "variant": self.variant,
                "iteration": self.iteration, "actions": self.actions,
                "regret": self.regret, "strategy_sum": self.strategy_sum}

    @classmethod
    def from_dict(cls, game: Game, data: dict) -> "CFRTrainer":
        if data.get("format") != 1 or data.get("game") != game.name:
            raise ValueError("Checkpoint does not match this game or format")
        trainer = cls(game, data["variant"])
        trainer.iteration = data["iteration"]
        trainer.actions = {k: list(v) for k, v in data["actions"].items()}
        trainer.regret = {k: list(v) for k, v in data["regret"].items()}
        trainer.strategy_sum = {k: list(v) for k, v in data["strategy_sum"].items()}
        return trainer


def _probabilities(policy: Policy, observation) -> list[float]:
    row = policy[observation.information_set]
    probs = [row.get(action_key(a), 0.0) for a in observation.legal_actions]
    if any(not isfinite(p) or p < 0 for p in probs) or abs(sum(probs) - 1.0) > 1e-9:
        raise ValueError(f"Policy row at {observation.information_set!r} does not sum to 1")
    return probs


def policy_value(game: Game, policy: Policy) -> float:
    """Expected chips per hand for player 0 when both players follow `policy`."""
    def walk(state):
        if state.terminal:
            return state.payoffs()[0]
        observation = state.observe()
        return sum(p * walk(state.apply(a)) for p, a in
                   zip(_probabilities(policy, observation), observation.legal_actions) if p)
    return sum(prob * walk(root) for root, prob in game.chance_roots())


def best_response_value(game: Game, policy: Policy, br_player: int) -> float:
    """Exact value of the best response to `policy` (requires perfect recall)."""
    members: dict[str, list] = {}

    def collect(state, weight):
        if state.terminal:
            return
        observation = state.observe()
        if observation.player == br_player:
            members.setdefault(observation.information_set, []).append((state, weight))
            for action in observation.legal_actions:
                collect(state.apply(action), weight)
        else:
            for p, action in zip(_probabilities(policy, observation), observation.legal_actions):
                collect(state.apply(action), weight * p)

    for root, prob in game.chance_roots():
        collect(root, prob)
    chosen: dict[str, int] = {}

    def choose(key, n_actions):
        if key not in chosen:
            totals = [sum(w * value(s.apply(s.observe().legal_actions[i]))
                          for s, w in members[key]) for i in range(n_actions)]
            chosen[key] = max(range(n_actions), key=lambda i: totals[i])
        return chosen[key]

    def value(state):
        if state.terminal:
            return state.payoffs()[br_player]
        observation = state.observe()
        legal = observation.legal_actions
        if observation.player == br_player:
            return value(state.apply(legal[choose(observation.information_set, len(legal))]))
        return sum(p * value(state.apply(a)) for p, a in
                   zip(_probabilities(policy, observation), legal) if p)

    return sum(prob * value(root) for root, prob in game.chance_roots())


def exploitability(game: Game, policy: Policy) -> float:
    """NashConv / 2: mean chips per hand a best responder gains; 0 at equilibrium."""
    return (best_response_value(game, policy, 0) + best_response_value(game, policy, 1)) / 2
