"""Hand-history event model and deterministic replay.

A hand is a list of plain-dict events, in order:
  hand_start {hand, game, seats, deal_seed}
  deal       {cards}            (the full chance outcome; research logs are omniscient)
  action     {player, action}   (player is the seat index, action is an action_key)
  hand_end   {payoffs}
"""
import hashlib
import json
from .contracts import Game


class ReplayError(ValueError):
    pass


def split_hands(events: list[dict]) -> list[list[dict]]:
    hands, current = [], None
    for event in events:
        if event["type"] == "hand_start":
            if current is not None:
                raise ReplayError("hand_start before previous hand_end")
            current = []
        if current is None:
            raise ReplayError(f"Event outside a hand: {event['type']}")
        current.append(event)
        if event["type"] == "hand_end":
            hands.append(current)
            current = None
    if current is not None:
        raise ReplayError("Log ends inside a hand")
    return hands


def replay_hand(game: Game, events: list[dict]) -> tuple[int, ...]:
    """Re-run one hand through the engine; every action is re-validated."""
    kinds = [e["type"] for e in events]
    if (len(kinds) < 4 or kinds[:2] != ["hand_start", "deal"] or kinds[-1] != "hand_end"
            or any(k != "action" for k in kinds[2:-1])):
        raise ReplayError("Malformed hand event sequence")
    state = game.restore(tuple(events[1]["cards"]))
    for event in events[2:-1]:
        if state.terminal:
            raise ReplayError("Action recorded after the hand ended")
        observation = state.observe()
        if observation.player != event["player"]:
            raise ReplayError("Recorded actor does not match the engine")
        matches = [a for a in observation.legal_actions
                   if (a.kind if a.amount is None else f"{a.kind}:{a.amount}") == event["action"]]
        if len(matches) != 1:
            raise ReplayError(f"Illegal recorded action {event['action']!r}")
        state = state.apply(matches[0])
    if not state.terminal:
        raise ReplayError("Hand log ends before the hand is over")
    payoffs = tuple(state.payoffs())
    if list(payoffs) != list(events[-1]["payoffs"]):
        raise ReplayError("Recorded payoffs do not match the engine")
    return payoffs


def replay_log(game: Game, events: list[dict]) -> int:
    hands = split_hands(events)
    for hand in hands:
        replay_hand(game, hand)
    return len(hands)


def log_digest(events: list[dict]) -> str:
    blob = json.dumps(events, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()
