"""The chess clock at the Design tab's play table: the same server-side clock as the Play tab (see clock.py and the ClockedHand
rules in ringplay.py), for a concept whose `clock` block is on.

A clocked Design table goes on from hand to hand (the bank is for the whole table session), with the concept's own button rule:
the rotating button, or a winner-takes-the-button table (wtb.py) whose stacks, button and streak carry over.
"""
import time

from . import clock as chess
from . import concepts, table_agents
from .ringplay import ClockedHand

HERO = concepts.HERO


class DesignTable(ClockedHand):
    """The clocks of one Design play table. `table` is the wtb.WinnerTable of a winner-button concept (None otherwise)."""

    def __init__(self, concept, hand, agents, rngs, hand_seed, table=None, now=None):
        self.concept, self.table = concept, table
        self.rule = chess.ClockRule.parse(concept["clock"])
        self.names = list(table.names) if table is not None else sorted(hand.names, key=lambda n: (n != HERO, n))
        self.count = len(self.names)
        self.hero = HERO
        self.hero_seat = self.names.index(HERO)
        self.clocks = chess.TableClocks(self.rule, self.count, now or time.monotonic)
        self.paces = [table_agents.PACE_DEFAULT] * self.count
        self.paused = False
        self.hands_dealt = 0
        self.session = None
        self.bind(hand, agents, rngs, hand_seed)

    def setup_of(self, seat):
        return {"sliders": {"skill": table_agents.SKILL_DEFAULT}}

    @property
    def settled(self):
        return self.session is None or self.session.terminal

    def bind(self, hand, agents, rngs, hand_seed):
        """A new hand at the table: the increment for every seat dealt in, then the first frame carries the clocks."""
        self.session, self.agents, self.rngs, self.hand_seed = hand, agents, rngs, hand_seed
        self.hands_dealt += 1
        self.turn_index, self.notices = 0, []
        seated = [self.names.index(name) for name in hand.names]
        self.increments = self.clocks.deal(seated)
        self.clock_start = {self.names[s]: self.clocks.remaining[s] for s in seated}
        self._stamp(0, None)

    def pause(self):
        raise chess.ClockError("Pause table is on the Play tab. At the Design table the clocks keep running.")

    def record_clock(self):
        return {"rule": self.rule.to_dict(), "grace_ms": self.clocks.grace_ms, "start": dict(self.clock_start),
                "increment_ms": {self.names[s]: ms for s, ms in self.increments.items()}}
