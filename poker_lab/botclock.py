"""How long a bot "thinks" on a clocked table, and what it does when it is short of time.

Bots decide instantly; on the clock each decision is CHARGED a simulated thinking time, drawn from a seeded stream (so a
seed reproduces it) and independent of what the bot decides. The numbers, all of them in `MODEL`:

  difficulty D (0..1) = 0.5 * closeness + 0.3 * pressure + 0.2 * street
      closeness  how close the hand's pot share is to the price: |share - price| / 0.25 below 1 (price = the pot odds when
                 facing a bet, otherwise a fair share 1/(rivals+1)); a coin flip is 1, a clear spot is 0
      pressure   chips at stake against the stack: min(1, to_call / stack) facing a bet, min(1, pot / (pot + stack)) otherwise
      street     how far into the hand: min(1, betting round / 4)
  skill: a bot below the default skill (70) wastes time on easy spots: D' = D + (1 - D) * 0.6 * (1 - skill / 70)
  mean time (seconds) = (1.5 + 12 * D') * pace factor; the draw is mean * lognormal(sigma 0.35), at least 0.3 s
  pace factor = 2 ** ((pace - 50) / 50 * 1.5): Pace 0 is x0.35, 50 is x1, 100 is x2.83 (the seat-panel slider)
  low on time (under max(20% of the bank, 15 s)): the time is multiplied by 0.25 + 0.75 * left / low (so x1 at the
      threshold, x0.25 at nothing left) and the bot's hand estimate gets extra error by the Skill noise mechanism:
      noise 0.12 * (1 - left / low) and a bet-size slip 0.25 * (1 - left / low); in snap mode left is 0, so x0.25 and the
      full extra error
  a draw decision (discards) has D = 0.35; a bring-in costs no time (the stud bring-in is not a timed decision)

A bot whose drawn time reaches its allowance flags exactly like a person: checked if that is free, otherwise folded.
Nothing here is a model of real players' timing.
"""
from random import Random

from . import table_agents
from .clock import flag_action

SIGMA = 0.35
BASE_S, SPAN_S = 1.5, 12.0
MIN_MS = 300
PACE_DEFAULT = table_agents.PACE_DEFAULT
WASTE = 0.6
LOW_NOISE, LOW_SLIP = 0.12, 0.25
WEIGHTS = (0.5, 0.3, 0.2)
DRAW_DIFFICULTY = 0.35
MODEL = {"sigma": SIGMA, "base_s": BASE_S, "span_s": SPAN_S, "min_ms": MIN_MS, "pace_default": PACE_DEFAULT,
         "pace_factor": "2 ** ((pace - 50) / 50 * 1.5)", "weights": WEIGHTS, "waste": WASTE, "skill_default": table_agents.SKILL_DEFAULT,
         "low_noise": LOW_NOISE, "low_slip": LOW_SLIP, "low_speed": "0.25 + 0.75 * left / low", "draw_difficulty": DRAW_DIFFICULTY}


def pace_factor(pace):
    return 2 ** ((pace - PACE_DEFAULT) / 50 * 1.5)


def difficulty(session, seat, rng, legal=None):
    """0..1: how hard the decision is for the seat to act. `rng` only draws the few random boards for the pot share."""
    legal = legal or session.legal()
    if legal["kind"] == "draw":
        return DRAW_DIFFICULTY
    rivals = table_agents.live_opponents(session)
    share = table_agents.pot_share(session, seat, rng, 8, rivals)
    call, pot = legal["call"], session.pot
    stack = max(1, session.state.stacks[seat])
    if call > 0 and not legal.get("bring_in"):
        price, pressure = call / (pot + call), min(1.0, call / stack)
    else:
        price, pressure = 1 / (rivals + 1), min(1.0, pot / (pot + stack))
    closeness = max(0.0, 1.0 - abs(share - price) / 0.25)
    street = min(1.0, (session.state.street_index or 0) / 4)
    w = WEIGHTS
    return max(0.0, min(1.0, w[0] * closeness + w[1] * pressure + w[2] * street))


def think_ms(d, pace, skill, rng, left_ms=None, low_ms=None):
    """The simulated thinking time in ms for a decision of difficulty `d`. `left_ms` (None: plenty) is the seat's bank, `low_ms`
    the low-time threshold; in snap mode pass left_ms 0."""
    waste = WASTE * max(0.0, 1 - skill / table_agents.SKILL_DEFAULT)
    d = d + (1 - d) * waste
    seconds = (BASE_S + SPAN_S * d) * pace_factor(pace) * rng.lognormvariate(0, SIGMA)
    ms = seconds * 1000
    if left_ms is not None and low_ms and left_ms < low_ms:
        ms *= 0.25 + 0.75 * max(0.0, left_ms) / low_ms
    return max(MIN_MS, round(ms))


def pressure_of(left_ms, low_ms):
    """0 when there is time to spare, up to 1 with none left: how much the bot's estimate suffers."""
    if not low_ms or left_ms >= low_ms:
        return 0.0
    return 1 - max(0.0, left_ms) / low_ms


def hurried(agent, pressure, samples=None):
    """A copy of the bot's agent whose hand estimate has extra error (the Skill noise and slip mechanism) in proportion to the time
    pressure. Returns the agent itself when there is no pressure or it does not estimate (the random bot)."""
    if pressure <= 0:
        return agent
    inner = getattr(agent, "inner", None)                   # the tilt bot is the steady bot or the maniac inside
    if inner is not None:
        return hurried(inner, pressure, samples)
    noise, slip = LOW_NOISE * pressure, LOW_SLIP * pressure
    if isinstance(agent, table_agents.StyleAgent):
        return table_agents.StyleAgent(agent.profile, agent.samples, max(agent.noise, noise), max(agent.slip, slip))
    if isinstance(agent, table_agents.EquityTableAgent):
        steady = table_agents.Profile("balanced", "Steady regular", "", table_agents.BALANCED_KNOBS)
        return table_agents.StyleAgent(steady, agent.samples, noise, slip)
    return agent


def flag_for(legal):
    return flag_action(legal)


def streams(seed, seat, number):
    """The two seeded streams of one bot decision: (thinking time, the pot share used for difficulty)."""
    base = (seed * 1000003 + seat * 7919 + number) * 2 + 1
    return Random(base), Random(base + 1)


def decide(session, seat, tseat, agent, rng, clocks, hand_seed, number, pace=PACE_DEFAULT, skill=table_agents.SKILL_DEFAULT):
    """One bot decision on the clock: the action it takes, the Turn it was charged and, at a flag fall, the words ("folded" or
    "checked"). The bot decides as it always does (with extra error when short of time), is charged a simulated thinking time from
    the seeded streams of (hand seed, table seat, decision number), and flags like a person when that is more than it has.
    `tseat` is the bot's seat in the table's clocks; `seat` its seat in the PokerKit hand."""
    legal = session.legal()
    think_rng, diff_rng = streams(hand_seed, tseat, number)
    left = 0 if clocks.snap(tseat) else clocks.remaining[tseat]
    low = clocks.rule.low_ms
    action = hurried(agent, pressure_of(left, low)).act(session, seat, rng)
    wanted = think_ms(difficulty(session, seat, diff_rng, legal), pace, skill, think_rng, left, low)
    free = bool(legal.get("bring_in")) and action.get("kind") == "call"
    turn = clocks.settle(tseat, wanted, free)
    words = None
    if turn.flag:
        action, words = flag_action(legal)
    return action, turn, words
