"""Deterministic two-agent matches and round-robin tournaments.

Determinism: every random stream is derived from (match seed, purpose, index)
with SHA-256, so results do not depend on Python's hash seed, on call order, or
on which agents are seated. The deal stream is independent of the agents'
streams, which gives common random numbers across agent comparisons.
"""
from dataclasses import dataclass, asdict
import hashlib
from random import Random
from .contracts import Agent, Game, action_key, validate_action
from .stats import summarize


def derive_seed(seed: int, *parts) -> int:
    text = ":".join(str(p) for p in (seed, *parts))
    return int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")


@dataclass(frozen=True)
class MatchConfig:
    game: str
    hands: int
    seed: int
    duplicate: bool = True   # each deal is played twice with seats swapped

    def __post_init__(self):
        if type(self.hands) is not int or self.hands < 2:
            raise ValueError("hands must be an integer >= 2")
        if self.duplicate and self.hands % 2:
            raise ValueError("Duplicate matches need an even number of hands")
        if self.duplicate and self.hands < 4:
            raise ValueError("Duplicate matches need at least two pairs (4 hands) for variance")
        if type(self.seed) is not int:
            raise ValueError("seed must be an integer")

    def to_dict(self) -> dict:
        return asdict(self)


def play_hand(game: Game, seats: tuple[Agent, ...], hand: int, deal_seed: int,
              agent_seeds: tuple[int, ...]) -> list[dict]:
    state = game.deal(Random(deal_seed))
    rngs = [Random(s) for s in agent_seeds]
    events = [{"type": "hand_start", "hand": hand, "game": game.name,
               "seats": [a.name for a in seats], "deal_seed": deal_seed},
              {"type": "deal", "cards": list(game.deal_of(state))}]
    while not state.terminal:
        observation = state.observe()
        action = seats[observation.player].act(observation, rngs[observation.player])
        validate_action(observation, action)   # agents are never trusted
        events.append({"type": "action", "player": observation.player,
                       "action": action_key(action)})
        state = state.apply(action)
    events.append({"type": "hand_end", "payoffs": list(state.payoffs())})
    return events


def run_match(game: Game, agent_a: Agent, agent_b: Agent, config: MatchConfig) -> dict:
    """Agent A sits in seat 0 on even hands and seat 1 on odd hands."""
    if game.players != 2 or game.name != config.game:
        raise ValueError("run_match needs the two-player game named in the config")
    events, a_payoffs = [], []
    for hand in range(config.hands):
        deal_index = hand // 2 if config.duplicate else hand
        a_seat = hand % 2
        seats = (agent_a, agent_b) if a_seat == 0 else (agent_b, agent_a)
        # Agent streams are keyed by agent slot (a/b), not by seat.
        slot_seeds = (derive_seed(config.seed, "agent", "a", hand),
                      derive_seed(config.seed, "agent", "b", hand))
        agent_seeds = slot_seeds if a_seat == 0 else slot_seeds[::-1]
        hand_events = play_hand(game, seats, hand,
                                derive_seed(config.seed, "deal", deal_index), agent_seeds)
        events.extend(hand_events)
        a_payoffs.append(hand_events[-1]["payoffs"][a_seat])
    # With duplicate deals the two hands of a pair are dependent, so the
    # independent observation is the pair mean.
    samples = ([(a_payoffs[i] + a_payoffs[i + 1]) / 2 for i in range(0, config.hands, 2)]
               if config.duplicate else a_payoffs)
    result = {
        "agent_a": agent_a.name, "agent_b": agent_b.name,
        "unit": "chips per hand, from agent A's side",
        "sample_unit": "duplicate pair mean" if config.duplicate else "hand",
        "a_chips_per_hand": summarize(samples).to_dict(),
        "a_hands_won": sum(p > 0 for p in a_payoffs),
        "a_hands_lost": sum(p < 0 for p in a_payoffs),
        "a_hand_win_rate": sum(p > 0 for p in a_payoffs) / config.hands,
        "a_seat0_mean": sum(a_payoffs[0::2]) / len(a_payoffs[0::2]),
        "a_seat1_mean": sum(a_payoffs[1::2]) / len(a_payoffs[1::2]),
    }
    return {"config": config.to_dict(), "result": result, "events": events}


def run_tournament(game: Game, agents: list[Agent], config: MatchConfig) -> dict:
    """Round robin; each pairing gets its own derived seed."""
    names = [a.name for a in agents]
    if len(set(names)) != len(names) or len(names) < 2:
        raise ValueError("Tournament needs at least two agents with distinct names")
    matches, totals = [], {n: [] for n in names}
    for i in range(len(agents)):
        for j in range(i + 1, len(agents)):
            sub = MatchConfig(config.game, config.hands,
                              derive_seed(config.seed, "pairing", names[i], names[j]),
                              config.duplicate)
            outcome = run_match(game, agents[i], agents[j], sub)
            mean = outcome["result"]["a_chips_per_hand"]["mean"]
            totals[names[i]].append(mean)
            totals[names[j]].append(-mean)
            matches.append({"config": sub.to_dict(), "result": outcome["result"]})
    standings = sorted(({"agent": n, "mean_chips_per_hand": sum(v) / len(v)}
                        for n, v in totals.items()),
                       key=lambda row: (-row["mean_chips_per_hand"], row["agent"]))
    return {"config": config.to_dict(), "standings": standings, "matches": matches}
