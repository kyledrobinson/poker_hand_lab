"""Exact decision values for Kuhn and Leduc against a stored average policy.

Used by the Play tab to show what the solved strategy does at the hero's decision and what
each action is worth, assuming both players follow the policy afterwards. No sampling.
"""
from .contracts import Action
from .cfr import _probabilities

MISTAKE_FREQUENCY = 0.05
BEST_LOSS = 0.005
MIXED_LOSS = 0.05


def _value(state, seat, policy, cache):
    """Expected payoff for `seat` from `state` when both players follow `policy`."""
    if state.terminal:
        return state.payoffs()[seat]
    if state not in cache:
        observation = state.observe()
        if observation.information_set not in policy:
            raise ValueError(f"Policy has no row for {observation.information_set!r}")
        cache[state] = sum(p * _value(state.apply(a), seat, policy, cache) for p, a in
                           zip(_probabilities(policy, observation), observation.legal_actions) if p)
    return cache[state]


def decision_values(game, policy, history, seat, card, board=None) -> dict:
    history = tuple(history)
    kept = []                       # (state at the decision, weight, opponent-only weight)
    for root, probability in game.chance_roots():
        if root.cards[seat] != card or (board is not None and root.board != board):
            continue
        state, weight = root, probability
        try:
            for kind in history:
                if state.terminal:
                    raise ValueError("history continues past the end of the hand")
                observation = state.observe()
                if observation.player != seat:
                    row = policy.get(observation.information_set)
                    weight *= row.get(kind, 0.0) if row else 0.0
                state = state.apply(Action(kind))
        except ValueError:
            continue
        if not state.terminal and state.observe().player == seat:
            kept.append((state, weight, probability))
    if not kept:
        raise ValueError("That decision is not reachable for this seat and card")
    key = kept[0][0].observe().information_set
    if key not in policy:
        raise ValueError(f"Policy has no row for {key!r}")
    unreachable = sum(w for _, w, _ in kept) <= 0
    if unreachable:
        kept = [(s, p, p) for s, _, p in kept]
    total = sum(w for _, w, _ in kept)
    legal = kept[0][0].observe().legal_actions
    freqs = _probabilities(policy, kept[0][0].observe())
    cache, actions = {}, []
    for frequency, action in zip(freqs, legal):
        value = sum(w * _value(s.apply(action), seat, policy, cache) for s, w, _ in kept) / total
        actions.append({"action": action.kind, "frequency": frequency, "value": value})
    report = {"information_set": key, "actions": actions,
              "best": max(actions, key=lambda a: a["value"])["action"],
              "state_value": sum(a["frequency"] * a["value"] for a in actions)}
    if unreachable:
        report["unreachable"] = True
    return report


def review_line(report, chosen) -> dict:
    row = next(a for a in report["actions"] if a["action"] == chosen)
    best = max(a["value"] for a in report["actions"])
    loss = max(0.0, best - row["value"])
    if loss < 1e-9:
        loss = 0.0
    verdict = ("best" if loss < BEST_LOSS else
               "mixed" if row["frequency"] >= MISTAKE_FREQUENCY and loss < MIXED_LOSS else "mistake")
    return {"chosen": chosen, "loss": loss, "frequency": row["frequency"], "verdict": verdict}
