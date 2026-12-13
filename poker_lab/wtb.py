"""Winner Takes the Button at a PokerKit table: a continuing session, and the test-hands simulation.

`WinnerTable` keeps what carries over from hand to hand (stacks, the button, the streak) and deals each hand as a
`RingSession`. PokerKit seats are button-relative (the seat after the button is the small blind; heads-up the
button is the small blind and PokerKit's seat 0 is the big blind), so every hand the table's fixed seats are mapped
to a hand record listed from the small blind round to the button, which is what `RingSession` already takes. The
per-hand big blind post (1x, or the streak blind) goes into the record's blinds as `post`, which `hands.replay`
reads too, so a recorded hand replays exactly.

The rules, and the cases the designer has not decided, are in `button.py`. Nothing here says the rule is balanced.
"""
from random import Random
import time

from . import botclock
from . import button as buttons
from . import concepts
from .button import BEST, STACK, STANDING, STAYS, ButtonError, ButtonTracker
from .practice import RingSession
from .table_agents import EquityTableAgent
from .variants import describe, evaluate

BLOCK = 50                       # test hands: stacks carry over for this many hands, then everyone is rebought
HERO = concepts.HERO


def _chips(n):
    return f"{n:,}"


def _wins(n):
    return f"{n} win{'s' if n != 1 else ''} in a row"


def _names(names):
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 2 else names)


class WinnerTable:
    """One table of fixed seats playing hand after hand. `hero` is the table seat of the person (0..players-1)."""

    def __init__(self, concept, seed, hero=0, policy="winner"):
        concept = concepts.normalize(concept)
        self.concept, self.seed, self.hero, self.policy = concept, seed, hero, policy
        self.count = concept["players"]
        if type(hero) is not int or not 0 <= hero < self.count:
            raise concepts.ConceptError(f"Pick a seat from 1 to {self.count}.", "position")
        if type(seed) is not int or not 0 <= seed < 2 ** 53:
            raise concepts.ConceptError("seed must be a whole number.", "seed")
        self.variant = concepts.build_variant(concept)
        self.small, self.big, self.ante = concept["small_blind"], concept["big_blind"], concept["ante"]
        self.start = concept["stack_bb"] * self.big
        self.names = [HERO if seat == hero else f"Bot {seat + 1}" for seat in range(self.count)]
        self.stacks = [self.start] * self.count
        self.tracker = ButtonTracker(self.count, Random(seed).randrange(self.count),       # the first button: chosen by the seed
                                     concept.get("streak_wins", buttons.STREAK_WINS),
                                     concept.get("streak_big_blind", buttons.STREAK_BIG_BLIND), policy=policy)
        self.hands_dealt = 0
        self.setup = self.session = self.outcome = None
        self.settled = True

    # ---- who can play ----
    def active(self):
        return [seat for seat in range(self.count) if self.stacks[seat] > 0]

    def blocked(self, strict=True):
        """Why no hand can be dealt right now, or None."""
        if len(self.active()) < 2:
            return "Fewer than two seats have chips. Rebuy all to continue."
        if strict and self.stacks[self.hero] <= 0:
            return "You are out of chips. Rebuy all to sit down again."
        return None

    # ---- one hand ----
    def record(self, setup):
        blinds = {"small": self.small, "big": self.big, "ante": self.ante}
        if setup.big_multiple > 1:
            blinds["post"] = self.big * setup.big_multiple
        return {"title": self.concept["name"], "variant": "nlhe", "blinds": blinds, "board": "", "actions": [],
                "players": [{"name": self.names[seat], "stack": self.stacks[seat], "cards": ""} for seat in setup.order]}

    def deal(self, strict=True):
        """Deal the next hand. Raises ConceptError when it cannot be dealt (see `blocked`)."""
        if not self.settled:
            raise concepts.ConceptError("Finish the hand first.")
        reason = self.blocked(strict)
        if reason:
            raise concepts.ConceptError(reason)
        setup = self.tracker.setup(self.stacks)
        viewer = self.names[self.hero if self.stacks[self.hero] > 0 else setup.order[0]]
        try:
            session = RingSession(self.record(setup), viewer, self.variant, "fresh", self.seed * 100003 + self.hands_dealt)
        except concepts.ConceptError:
            raise
        except (ValueError, IndexError, KeyError, TypeError, RuntimeError) as exc:
            raise concepts.ConceptError(f"PokerKit could not run this game: {exc}") from None
        session.concept = self.concept
        self.setup, self.session, self.outcome, self.settled = setup, session, None, False
        self.hands_dealt += 1
        self.hand_seed = self.seed * 100003 + self.hands_dealt - 1
        return session

    def rngs(self):
        """One random stream per PokerKit seat for the bots, a function of the hand's seed."""
        return [Random(self.hand_seed * 16 + seat + 1) for seat in range(len(self.session.names))]

    def seat_of_name(self, name):
        return self.names.index(name)

    def settle(self):
        """Pay out the finished hand into the table's stacks, find the hand's winner by the designer's rules and move the
        button. Safe to call again: it returns the same outcome."""
        if self.settled:
            return self.outcome
        session, setup, before = self.session, self.setup, list(self.stacks)
        if not session.terminal:
            raise concepts.ConceptError("The hand is not finished.")
        for name, index in session.seat_of.items():
            self.stacks[self.seat_of_name(name)] = session.state.stacks[index]
        if sum(self.stacks) != sum(before):
            raise RuntimeError("chips were not conserved in the hand")
        live = [name for name in session.names if name not in session.folded]
        tied_names, detail = [], None
        if len(live) == 1:
            verdict = self.tracker.finish(self.stacks, standing=self.seat_of_name(live[0]))
        else:
            made = {name: evaluate(self.variant, session.holes[session.seat_of[name]], session.board)[0] for name in live}
            top = max(made.values())                 # hi-lo: the best HIGH hand (not yet decided by the designer)
            best = [self.seat_of_name(name) for name in live if made[name] == top]
            detail = describe(top)["detail"]
            verdict = self.tracker.finish(self.stacks, best=best)
            tied_names = [self.names[seat] for seat in verdict.tied]
        old_button = setup.button
        self.tracker = verdict.tracker
        self.settled = True
        winner = None if verdict.winner is None else self.names[verdict.winner]
        self.outcome = {"winner": winner, "winner_seat": verdict.winner, "reason": verdict.reason, "tied": tied_names,
                        "hand": detail, "streak_owner": None if self.tracker.owner is None else self.names[self.tracker.owner],
                        "streak_length": self.tracker.length,
                        "why": self._why(verdict, tied_names, detail, setup.button),
                        "net": {self.names[seat]: self.stacks[seat] - before[seat] for seat in range(self.count)}}
        return self.outcome

    def _why(self, verdict, tied, detail, old_button):
        """The "why the button is here" sentence: which of the designer's rules decided it."""
        name = lambda seat: self.names[seat]
        you = lambda seat: name(seat) == HERO
        obj = lambda seat: "you" if you(seat) else name(seat)
        verb = lambda seat, one, many: many if you(seat) else one          # "Bot 2 is" / "You are"
        stays = verdict.winner == old_button
        if verdict.reason == BEST:
            return (f"{name(verdict.winner)} had the best hand at showdown ({detail}), so the button "
                    f"{'stays with' if stays else 'goes to'} {obj(verdict.winner)}.")
        if verdict.reason == STANDING:
            return (f"Everyone else folded, so {name(verdict.winner)} {verb(verdict.winner, 'is', 'are')} the last player standing and "
                    f"{verb(verdict.winner, 'keeps', 'keep') if stays else verb(verdict.winner, 'takes', 'take')} the button.")
        if verdict.reason == STACK:
            stacks = ", ".join(f"{name(seat)} {_chips(self.stacks[seat])}" for seat in verdict.tied)
            return (f"{_names(tied)} tied for the best hand ({detail}). Stacks after the hand: {stacks}. "
                    f"{name(verdict.winner)} {verb(verdict.winner, 'has', 'have')} the biggest, so the button "
                    f"{'stays with' if stays else 'goes to'} {obj(verdict.winner)}.")
        new = verdict.tracker.button
        return (f"{_names(tied)} tied for the best hand ({detail}) and their stacks are equal ({_chips(self.stacks[verdict.tied[0]])} each). "
                f"The button stays where it is, with {obj(old_button)}"
                + ("" if new == old_button else f" ({name(old_button)} {verb(old_button, 'has', 'have')} no chips, so it passes to {obj(new)})")
                + ". Nobody counts as the winner of this hand, so the streak ends. Not yet decided by the designer: this is the default used.")

    def rebuy(self):
        if not self.settled:
            raise concepts.ConceptError("Finish the hand first.")
        self.stacks = [self.start] * self.count

    # ---- what is shown ----
    def lines(self, setup):
        """The status line and the streak line for a hand dealt with `setup`."""
        owner = None if setup.streak_owner is None else self.names[setup.streak_owner]
        line = f"Button: {self.names[setup.button]}" + (f" · {_wins(setup.streak_length)}" if owner == self.names[setup.button] and setup.streak_length else "")
        streak = (f"Streak of {setup.streak_length}: big blind posts {setup.big_multiple} bb this hand ({self.names[setup.big]})"
                  if setup.streak_blind else "")
        return line, streak

    def status(self):
        """Everything the page shows about the table, as plain data and sentences."""
        out = {"policy": self.policy, "hand_number": self.hands_dealt, "block": BLOCK, "settled": self.settled,
               "stacks": [{"seat": seat, "name": self.names[seat], "stack": self.stacks[seat], "out": self.stacks[seat] <= 0}
                          for seat in range(self.count)],
               "start_stack": self.start, "streak_wins": self.tracker.streak_wins, "streak_big_blind": self.tracker.streak_big_blind,
               "outcome": self.outcome if self.settled else None}
        if self.setup:
            setup = self.setup
            line, streak = self.lines(setup)
            out.update(button=self.names[setup.button], small=self.names[setup.small], big=self.names[setup.big],
                       big_multiple=setup.big_multiple, button_line=line, streak_line=streak)
        reason = self.blocked()
        out["blocked"] = reason
        out["hero_out"] = self.stacks[self.hero] <= 0
        if self.settled and not reason:
            ahead = self.tracker.setup(self.stacks)
            line, streak = self.lines(ahead)
            out["next"] = {"button": self.names[ahead.button], "button_line": line, "streak_line": streak,
                           "big_multiple": ahead.big_multiple}
        return out

    def present(self, view):
        """Redraw a RingSession view for the fixed table: every table seat in a fixed place with the person at the bottom,
        seats without chips shown as sitting out, and the status of the table added as `wtb`."""
        session, setup, count = self.session, self.setup, self.count
        shown = [(self.hero + d) % count for d in range(count)]            # seats from the person, clockwise
        at = {seat: d for d, seat in enumerate(shown)}
        index = {name: i for i, name in enumerate(self.names)}
        frames = []
        for frame in view["frames"]:
            players = [None] * count
            for entry in frame["players"]:
                players[at[index[entry["name"]]]] = entry
            for seat in range(count):
                if players[at[seat]] is None:
                    players[at[seat]] = {"name": self.names[seat], "position": "OUT", "stack": 0, "bet": 0, "cards": None, "count": 0,
                                         "folded": True, "allin": False, "label": f"{self.names[seat]} · out"}
            actor = frame["actor"]
            frames.append({**frame, "players": players,
                           "actor": None if actor is None else at[setup.order[actor]]})
        return {**view, "frames": frames, "wtb": self.status()}


def probe(concept):
    """Prove PokerKit can deal the concept's first hand and a hand with the streak blind. Raises on trouble."""
    table = WinnerTable(concept, 0)
    table.deal()
    streak = ButtonTracker(table.count, 0, table.tracker.streak_wins, table.tracker.streak_big_blind, owner=1,
                           length=table.tracker.streak_wins)
    table = WinnerTable(concept, 0)
    table.tracker = streak
    table.deal()
    assert table.setup.big_multiple == streak.streak_big_blind
    # the heads-up arrangement is the odd one out in PokerKit: prove it deals too when others have busted
    if table.count > 2:
        table = WinnerTable(concept, 0)
        table.stacks = [table.start if seat < 2 else 0 for seat in range(table.count)]
        table.deal(strict=False)


# ---------- the live tester for winner-button concepts ----------
class _Tally:
    """What happened over a series of hands in one mode (winner takes the button, or the ordinary rotating button)."""

    def __init__(self, count, big):
        self.count, self.big = count, big
        self.hands = self.showdown = self.preflop = self.split = self.low = self.actions = self.allin = 0
        self.pot = self.biggest = 0
        self.categories, self.reasons = {}, {}
        self.net, self.button = [0] * count, [0] * count
        self.streak_hands = self.streak_pot = self.plain_pot = self.stayed = self.longest = 0
        self.resets = 0
        self.previous = None

    def add(self, table, session, outcome, actions, new_block, allin=False):
        setup = table.setup
        pot, split = concepts._pot_and_split(session)
        self.hands += 1
        self.actions += actions
        self.allin += allin
        self.pot += pot
        self.biggest = max(self.biggest, pot)
        self.split += split
        self.preflop += concepts._ended_first_round(session)
        self.reasons[outcome["reason"]] = self.reasons.get(outcome["reason"], 0) + 1
        if session.summary["showdown"]:
            self.showdown += 1
            high, low = concepts._winning_labels(session)
            self.low += low
            if high:
                self.categories[high] = self.categories.get(high, 0) + 1
        for seat, change in enumerate(outcome["net"].values()):
            self.net[seat] += change
        self.button[setup.button] += 1
        if setup.streak_blind:
            self.streak_hands += 1
            self.streak_pot += pot
        else:
            self.plain_pot += pot
        if self.previous is not None and not new_block and self.previous == setup.button:
            self.stayed += 1
        self.previous = setup.button
        self.longest = max(self.longest, table.tracker.length)

    def figures(self):
        n, big = self.hands, self.big
        per = lambda x: x / n if n else None
        plain = n - self.streak_hands
        return {"hands": n, "longest_streak": self.longest, "streak_blind_share": per(self.streak_hands),
                "stayed_share": per(self.stayed), "avg_pot_bb": self.pot / n / big if n else None,
                "avg_pot_bb_streak_blind": self.streak_pot / self.streak_hands / big if self.streak_hands else None,
                "avg_pot_bb_ordinary": self.plain_pot / plain / big if plain else None,
                "button_share": [per(b) for b in self.button],
                "net_bb_per_100": [(x / big) / n * 100 if n else None for x in self.net],
                "resets_after_bust": self.resets,
                "reasons": {reason: self.reasons.get(reason, 0) for reason in buttons.REASONS}}


class _Series:
    """Hands of one mode in blocks: stacks carry over inside a block, then everyone is rebought for the next block."""

    def __init__(self, concept, seed, policy, agent, clocked=False):
        self.concept, self.seed, self.policy, self.agent = concept, seed, policy, agent
        self.clocks = self.clock_tally = None
        if clocked:                      # one bank per seat for the whole run: a new block's rebuy is not a clock reset
            from . import clock as chess, clocksim
            self.clocks = chess.TableClocks(chess.ClockRule.parse(concept["clock"]), concept["players"], now=lambda: 0.0)
            self.clock_tally = clocksim.Tally(concept["players"])
        self.table = None
        self.block, self.in_block = -1, 0
        self.tally = _Tally(concept["players"], concept["big_blind"])

    def play_one(self):
        new_block = False
        if self.table is None or self.in_block >= BLOCK or self.table.blocked(strict=False):
            if self.table is not None and self.in_block < BLOCK:
                self.tally.resets += 1                                  # the block ended early: fewer than two seats had chips
            self.block += 1
            self.in_block, new_block = 0, True
            self.table = WinnerTable(self.concept, self.seed * 7919 + self.block, hero=0, policy=self.policy)
        table = self.table
        session = table.deal(strict=False)
        rngs, actions = table.rngs(), 0
        sat_out = session.state.stacks.count(0)               # seats that started with no chips are not "all in"
        allin = False
        if self.clocks is not None:
            self.clocks.deal([who for who in range(table.count) if table.stacks[who] > 0])      # increment: only seats dealt in
        while not session.terminal:
            seat = session.to_act
            if self.clocks is None:
                session.act(seat, self.agent.act(session, seat, rngs[seat]))
            else:
                who = table.seat_of_name(session.names[seat])
                action, turn, _ = botclock.decide(session, seat, who, self.agent, rngs[seat], self.clocks, table.hand_seed, actions)
                session.act(seat, action)
                self.clock_tally.add(table.hands_dealt, who, turn)
            actions += 1
            allin = allin or session.state.stacks.count(0) > sat_out
        payoffs = session.summary["payoffs"]
        if sum(payoffs.values()) != 0:
            raise RuntimeError(f"payoffs sum to {sum(payoffs.values())}, not zero")
        outcome = table.settle()
        self.in_block += 1
        self.tally.add(table, session, outcome, actions, new_block, allin)


def simulate(concept, hands, seed, time_limit=concepts.TIME_LIMIT, stop=None, tick=None) -> dict:
    """Test hands for a winner-button concept: the same bots play `hands` hands with the button going to each hand's
    winner, and the same number with the ordinary rotating button, side by side. Both run in continuing blocks of
    BLOCK hands (stacks carry over, then everyone is rebought), on the same shuffles. Counts of what happened only."""
    started = time.monotonic()
    agent = EquityTableAgent(samples=10)
    clocked = bool(concept.get("clock"))
    series = {"winner": _Series(concept, seed, "winner", agent, clocked), "rotate": _Series(concept, seed, "rotate", agent)}
    if clocked:                                   # the same winner-takes-the-button game with its clock off, on the same shuffles
        series["winner_off"] = _Series(concept, seed, "winner", agent)
    count, big = concept["players"], concept["big_blind"]
    error, timed_out, stopped = None, False, False
    for number in range(hands):
        if stop is not None and stop.is_set():
            stopped = True
            break
        if time.monotonic() - started > time_limit:
            timed_out = True
            break
        mode = "winner"
        try:
            for mode, one in series.items():
                one.play_one()
        except Exception as exc:       # an engine failure is a finding about the concept: report it, do not hide it
            error = {"hand": number + 1, "message": str(exc) or type(exc).__name__, "mode": mode}
            break
        if tick is not None:
            tick(number + 1)
    seconds = time.monotonic() - started
    won, rot = series["winner"].tally, series["rotate"].tally
    n = won.hands
    per = lambda x: x / n if n else None
    labels = [f"Seat {seat + 1}" for seat in range(count)]
    figs, base = won.figures(), rot.figures()
    out = {"hands": n, "requested": hands, "seed": seed, "players": count, "digest": concepts.rules_digest(concept),
            "timed_out": timed_out, "stopped": stopped, "error": error, "seconds": round(seconds, 2), "hilo": concepts.families.is_split(concept),
            "family": concepts.family_of(concept), "showdown_share": per(won.showdown), "preflop_share": per(won.preflop), "allin_share": per(won.allin),
            "avg_pot_bb": figs["avg_pot_bb"],
            "biggest_pot_bb": won.biggest / big if n else None, "split_share": per(won.split),
            "low_qualified_share": per(won.low) if concepts.families.has_qualifier(concept) else None,
            "categories": [{"label": label, "count": c, "share": c / won.showdown}
                           for label, c in sorted(won.categories.items(), key=lambda kv: (-kv[1], kv[0]))],
            "avg_actions": per(won.actions),
            "positions": [{"position": labels[seat], "net_bb_per_100": figs["net_bb_per_100"][seat]} for seat in range(count)],
            "button": "winner", "seats": labels,
            "wtb": {"block": BLOCK, "streak_wins": concept["streak_wins"], "streak_big_blind": concept["streak_big_blind"],
                    "winner": figs, "rotate": base}}
    if clocked:
        mine = series["winner"]
        out["clock"] = mine.clock_tally.figures(mine.clocks, n, labels)
        off, plain = series["winner_off"].tally, series["winner_off"].tally.figures()
        out["clock_off"] = {"hands": off.hands, "showdown_share": off.showdown / off.hands if off.hands else None,
                            "preflop_share": off.preflop / off.hands if off.hands else None,
                            "avg_pot_bb": plain["avg_pot_bb"], "avg_actions": off.actions / off.hands if off.hands else None,
                            "longest_streak": plain["longest_streak"], "positions": [
                                {"position": labels[seat], "net_bb_per_100": plain["net_bb_per_100"][seat]} for seat in range(count)]}
    return out
