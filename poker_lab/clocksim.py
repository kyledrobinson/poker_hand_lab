"""Test hands for a concept with a chess clock: the built-in bots play with simulated clocks, and the same concept is played with
no clock on the same shuffles, so the report can say what the clock changed.

Everything is a count of what happened between the built-in bots in N hands; it does not say what the clock does to people, and
it never says the rule is balanced. The bots' thinking times come from botclock.py (a model, in numbers, not real players).
"""
import time
from collections import defaultdict

from . import clock as chess
from . import concepts


class Tally:
    """Decisions, snap decisions and flag falls of a series of hands, and the time charged."""

    def __init__(self, count):
        self.count = count
        self.decisions = self.snap = self.flags = self.ms = 0
        self.flag_hands = set()
        self.by_seat_flags = [0] * count
        self.by_seat_ms = [0] * count
        self.by_seat_decisions = [0] * count
        self.snap_hands = set()

    def add(self, hand, seat, turn):
        self.decisions += 1
        self.by_seat_decisions[seat] += 1
        self.ms += turn.ms
        self.by_seat_ms[seat] += turn.ms
        if turn.snap:
            self.snap += 1
            self.snap_hands.add((hand, seat))
        if turn.flag:
            self.flags += 1
            self.by_seat_flags[seat] += 1
            self.flag_hands.add(hand)

    def figures(self, clocks, hands, names):
        per = lambda n, d: n / d if d else None
        return {"rule": clocks.rule.to_dict(), "label": clocks.rule.label(), "grace_ms": clocks.grace_ms,
                "decisions": self.decisions, "flag_falls": self.flags,
                "flags_per_100_hands": per(self.flags * 100, hands),
                "snap_decision_share": per(self.snap, self.decisions),
                "hands_with_a_flag_share": per(len(self.flag_hands), hands),
                "avg_time_per_hand_s": per(self.ms / 1000, hands),
                "avg_time_per_decision_s": per(self.ms / 1000, self.decisions),
                "time_left_s_by_seat": [{"seat": names[i], "seconds": clocks.remaining[i] / 1000, "snap": clocks.remaining[i] <= 0,
                                         "flag_falls": self.by_seat_flags[i]} for i in range(self.count)]}


def simulate(concept, hands, seed, time_limit=concepts.TIME_LIMIT, stop=None, tick=None):
    """The concept with simulated clocks (one bank per seat for the whole run, an increment at every deal), and the same
    concept with no clock. Returns the clocked run's report with `clock` figures and `clock_off`, the clock-off run's figures."""
    started = time.monotonic()
    rule = chess.ClockRule.parse(concept["clock"])
    clocks = chess.TableClocks(rule, concept["players"], now=lambda: 0.0)      # simulated time: only `settle` is used
    digest = concepts.rules_digest(concept)
    on = concepts.play_tests(concept, hands, seed, time_limit, stop, tick, clocks=clocks, digest=digest)
    plain = {k: v for k, v in concept.items() if k != "clock"}
    # the clock-off series gets its own time budget and the same number of hands the clocked one finished, on the same shuffles
    off = concepts.play_tests(plain, max(on['hands'], 1), seed, time_limit, stop, None, digest=digest)
    on["clock_off"] = {k: off[k] for k in ("hands", "showdown_share", "preflop_share", "allin_share", "avg_pot_bb", "biggest_pot_bb",
                                           "avg_actions", "split_share", "error", "timed_out", "stopped")}
    on["clock_off"]["positions"] = off["positions"]
    on["seconds"] = round(time.monotonic() - started, 2)
    return on
