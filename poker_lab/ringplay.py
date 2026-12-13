"""Full tables on the Play tab: 3 to 9 players against hand-tuned rule bots.

`RingTable` is one continuing table of fixed seats. What carries from hand to hand (stacks, the button, each bot's
mood) lives here; each hand is dealt as a `RingSession` (see practice.py), so it is a normal PokerKit hand that
`hands.replay` can replay from the record that is saved when it ends.

Seats are fixed table seats 0..n-1. PokerKit's own seats are relative to the button (the seat after the button is
the small blind and the button is last; heads-up the button is the small blind), so every hand the table's seats are
listed from the small blind round to the button, which is the order a hand record uses. A seat with no chips
(`carry` mode, no rebuy) sits out and is left out of the record.

Nothing here is a solver. The bots are the hand-tuned rule bots of table_agents.py.
"""
import json
import secrets
import threading
import time
from random import Random

from . import botclock, cardsup, clock as chess, drawmath, hands, played, rabbit, rotation as rotations, table_agents
from .practice import RingSession
from .variants import VARIANTS, HandSession, deck_of

SIZES = (3, 4, 5, 6, 7, 8, 9)                # the table sizes of the picker (heads-up keeps its own table)
STACK_MODES = ("cash", "reset", "carry")
STACK_MODE_NAMES = {"cash": "Cash table", "reset": "Reset every hand", "carry": "Carry over, no rebuy"}
DEFAULT_REBUY_BB = 40
TILT_RIVER_BB = 10                            # a river fold after putting in this many big blinds sends a bot on tilt
SHORT = {"balanced": "Regular", "tag": "TAG", "lag": "LAG", "maniac": "Maniac", "kamikaze": "Kamikaze",
         "tight": "Rock", "nit": "Nit", "fish": "Fish", "tilt": "Tilt", "random": "Random", "custom": "Custom"}
OPPONENT_MODES = ("same", "mixed", "custom")
TABLE_LIMIT = 100


class RingError(ValueError):
    """Something the request asked for that cannot be dealt; the web layer reports the text."""


def playable(variant):
    """The seven PokerKit games a full table can play (Kuhn and Leduc are the fixed research games)."""
    return variant is not None and not variant.research and hands.shipped_key(variant) == variant.key


def cards_needed(variant, count):
    """The cards one deck must hold: every player's hole cards (twice over with a draw) and the board."""
    return variant.hole_cards * count * (2 if variant.draw_after_flop else 1) + variant.board_cards


def max_players(variant):
    """The largest table one deck can serve for this game, by the rule `RingSession` applies. Stud deals every player
    seven cards from one deck (seven players use 49 of the 52; PokerKit has no community seventh card for an eighth),
    so it stops at seven; a draw game reuses its discards, as PokerKit does, and seats up to six."""
    if variant.family != "board":
        return max(variant.table_sizes)
    return max((n for n in range(2, 10) if cards_needed(variant, n) <= len(deck_of(variant))), default=2)


def fits(variant, count):
    if variant.family != "board":
        return count in variant.table_sizes or count == 2
    return cards_needed(variant, count) <= len(deck_of(variant))


def sizes_for(variant):
    if variant.family != "board":
        return list(variant.table_sizes)
    return [n for n in SIZES if fits(variant, n)]


def cannot_seat(variant, count):
    """Why this game cannot seat `count` players at a full table, or None when it can."""
    if count == 2 or (variant.family == "board" and fits(variant, count)) or (variant.family != "board" and count in variant.table_sizes):
        return None
    if variant.family == "board":
        return (f"{variant.name} cannot seat {count} players: one deck has {len(deck_of(variant))} cards and the game needs "
                f"{cards_needed(variant, count)}. It seats up to {max_players(variant)}.")
    if variant.family == "stud":
        return (f"{variant.name} seats up to {max(variant.table_sizes)} players: every player is dealt seven cards from "
                f"one deck of 52 and PokerKit has no shared seventh card for an eighth.")
    return (f"{variant.name} seats up to {max(variant.table_sizes)} players at a full table here: the draws need spare cards "
            f"for every player, and the discards are shuffled back in only as a last resort.")


def catalog():
    """What the page needs to build the table size picker and the seat fields."""
    return {"sizes": list(SIZES), "stack_modes": [{"key": k, "label": STACK_MODE_NAMES[k]} for k in STACK_MODES],
            "rebuy_bb": DEFAULT_REBUY_BB, "tilt_hands": table_agents.TILT_HANDS, "short": dict(SHORT),
            "max_players": {k: max_players(v) for k, v in VARIANTS.items() if playable(v)},
            "table_sizes": {k: list(v.table_sizes) for k, v in VARIANTS.items() if playable(v) and v.table_sizes},
            "cannot_seat": {k: {str(n): cannot_seat(v, n) for n in range(3, 10) if cannot_seat(v, n)}
                            for k, v in VARIANTS.items() if playable(v)},
            "rotation": rotations.catalog()}


def tilt_hits(session, big):
    """The names that this finished hand sends on tilt: a player who lost chips in a showdown, or who folded on
    the river after putting in at least `TILT_RIVER_BB` big blinds. (A fold is only possible against a bet.)"""
    if not session.terminal:
        raise RingError("The hand is not finished")
    payoffs, summary = session.summary["payoffs"], session.summary
    hits = {h["name"] for h in summary["hands"] if payoffs[h["name"]] < 0}
    for frame in session.frames:
        if frame and frame["actor"] is not None and frame["street"] == "River" and frame["note"].endswith(" folds"):
            name = frame["players"][frame["actor"]]["name"]
            if -payoffs[name] >= TILT_RIVER_BB * big:
                hits.add(name)
    return hits


def draw_styles(seed, count, hero_seat):
    """The mixed table: a style per seat drawn from the seed alone (the hero's own seat gets None)."""
    keys = table_agents.mixed_styles(seed, count)
    return [None if seat == hero_seat else keys[seat] for seat in range(count)]


class ClockedHand:
    """The chess clock of a hand against bots, for a table that has `session`, `clocks`, `rule`, `names` (one per table seat),
    `hero`, `hero_seat`, `agents`, `rngs` (per PokerKit seat of the hand), `paces`, `hand_seed`, `turn_index`, `notices`, `paused`,
    `increments`, `clock_start`, `settled` and `setup_of(table_seat)`. RingTable is one; the Design tab's table is another
    (designclock.py)."""

    def advance(self):
        """Let the bots act until the hero must decide or the hand is over. On a clocked table each bot decision is charged its
        simulated thinking time, and the hero's clock starts when their decision is offered."""
        if self.clocks is None:
            self.session.play_agents(self.agents, self.rngs)
            return
        session = self.session
        while not self.paused and not session.terminal:
            seat = session.to_act
            if seat == session.hero_seat:
                if self.clocks.active is None:
                    self.clocks.start_turn(self.hero_seat)
                return
            self._bot_turn(seat)

    def act(self, action):
        """The hero's action. On a clocked table the server stamps its arrival: an action that comes after the clock ran out is
        refused and the flag-fall action is applied instead (the notice says so)."""
        session = self.session
        if session is None or session.terminal or session.to_act != session.hero_seat:
            raise RingError("No decision is pending for you in this hand")
        if self.clocks is None:
            session.act(session.hero_seat, action)
            self.advance()
            return
        if self.paused:
            raise RingError("The table is paused. Resume to play.")
        self.advance()                                         # makes sure the hero's decision is open (clocks start at the offer)
        arrival = self.clocks.now()
        if self.clocks.due(arrival):
            self._flag_hero(arrival, late=True)
            self.advance()
            return
        legal = session.legal()
        free = bool(legal.get("bring_in")) and type(action) is dict and action.get("kind") == "call"
        before = len(session.frames)
        session.act(session.hero_seat, action)                 # an illegal action raises here and costs nothing: the clock runs on
        turn = self.clocks.end_turn(arrival, free)
        self._annotate(session.hero_seat, turn, before, None)
        self.advance()

    # ---- the clock ----
    def _flag_hero(self, now, late=False):
        session = self.session
        legal = session.legal()
        action, words = chess.flag_action(legal)
        before = len(session.frames)
        turn = self.clocks.end_turn(now)
        session.act(session.hero_seat, action)
        self._annotate(session.hero_seat, turn, before, words)
        self.notices.append({"seat": self.hero_seat, "name": self.hero, "text": f"Time: {words}", "late": late})

    def expire(self, now=None):
        """The flag-fall check (the server's timer calls it, and so does every poll): if the hero's time has run out, apply the
        flag-fall action and let the bots play on. Returns True when it did."""
        session = self.session
        if (self.clocks is None or self.paused or session is None or session.terminal or self.settled
                or self.clocks.active != self.hero_seat or not self.clocks.due(now)):
            return False
        self._flag_hero(self.clocks.now() if now is None else now)
        self.advance()
        return True

    def _bot_turn(self, seat):
        """One bot decision on the clock (see botclock.decide): charged a simulated thinking time, it flags like a person."""
        session = self.session
        name = session.names[seat]
        tseat = self.names.index(name)
        number, self.turn_index = self.turn_index, self.turn_index + 1
        action, turn, words = botclock.decide(session, seat, tseat, self.agents[seat], self.rngs[seat], self.clocks, self.hand_seed,
                                              number, self.paces[tseat], self.setup_of(tseat)["sliders"]["skill"])
        before = len(session.frames)
        session.act(seat, action)
        self._annotate(seat, turn, before, words)
        if words:
            self.notices.append({"seat": tseat, "name": name, "text": f"Time: {words}", "late": False})

    def _annotate(self, seat, turn, before, words):
        """Put the decision's time on the hand record's action and on its frame; every frame the action made carries the clocks."""
        session = self.session
        name = session.names[seat]
        entry = session.log[-1]
        entry["clock"] = turn.to_dict()
        if words:
            session.frames[before]["note"] = f"{name} · Time: {words}"
        self._stamp(before, turn, name)

    def _stamp(self, first, turn, name=None):
        session = self.session
        snapshot = {session.names[i]: self._seat_clock(self.names.index(session.names[i])) for i in range(len(session.names))}
        for index in range(first, len(session.frames)):
            frame = session.frames[index]
            frame["clocks"] = snapshot
            if turn is not None and index == first:
                frame["clock"] = {**turn.to_dict(), "player": name}

    def _seat_clock(self, tseat):
        left = self.clocks.remaining[tseat]
        return {"ms": left, "text": chess.clock_text(left), "snap": left <= 0, "low": 0 < left < self.rule.low_ms}

    def pause(self):
        """Local play only (the web layer checks): stop every clock; the page hides the cards and the board until it is resumed."""
        if self.clocks is None:
            raise RingError("There is no clock to pause")
        if self.session is not None and self.session.terminal:
            raise RingError("There is nothing to pause between hands: the clocks are not running")
        self.clocks.pause()
        self.paused = True

    def resume(self):
        if self.clocks is None:
            raise RingError("There is no clock")
        self.clocks.resume()
        self.paused = False

    def clock_view(self):
        """The clocks for the page: a seat per table seat (name, clock, snap, low, active), the hero's deadline, the rule."""
        if self.clocks is None:
            return None
        view = self.clocks.view()
        running = self.session is not None and not self.session.terminal and not self.settled
        for entry in view["seats"]:
            seat = entry["seat"]
            entry["name"], entry["hero"] = self.names[seat], seat == self.hero_seat
            entry["in_hand"] = bool(self.session) and self.names[seat] in self.session.names
            entry["increment_ms"] = self.increments.get(seat, 0) if self.session is not None else 0
        view.update(running=running, paused=self.paused, label=self.rule.label(), hero_seat=self.hero_seat,
                    low_ms=self.rule.low_ms, started=dict(self.clock_start), session_flags=list(self.clocks.flags))
        return view


class RingTable(ClockedHand):
    """One continuing table. `styles` has a profile key per seat, None for the hero. `samples` is how many random
    boards a bot looks at per decision (fewer is faster and noisier). `agent_factory(key, tilting, samples)` builds the
    bots; the default is `table_agents.make_agent`."""

    def __init__(self, variant, count, hero_seat, styles, small, big, stack_bb, stack_mode="cash",
                 rebuy_bb=DEFAULT_REBUY_BB, seed=0, hero="You", samples=40, agent_factory=None, mixed=None, ante=0, spot=None,
                 setups=None, clock=None, now=None, heads_up=False):
        variant = VARIANTS[variant] if type(variant) is str else variant
        if not playable(variant):
            raise RingError("Full tables are played in the PokerKit games, not in Kuhn or Leduc")
        allowed = variant.table_sizes or SIZES
        if (clock is not None or heads_up or (spot is not None and variant.family == "board")) and count == 2:
            allowed = (2,) + tuple(allowed)                  # a chess-clock hand can be heads-up in every game; a staged spot only in board games
        if type(count) is not int or count not in allowed:
            raise RingError("A table has " + ", ".join(map(str, allowed[:-1])) + " or " + str(allowed[-1]) + " players")
        if type(ante) is not int or not 0 <= ante <= 1000:
            raise RingError("The ante must be a whole number from 0 to 1000")
        if variant.family != "board" and variant.table_sizes and count > max(variant.table_sizes):
            raise RingError(f"{variant.name} seats up to {max(variant.table_sizes)} players")
        if variant.family == "board" and not fits(variant, count):
            raise RingError(f"{variant.name} cannot seat {count} players: one deck has {len(deck_of(variant))} cards and the game needs "
                            f"{cards_needed(variant, count)}. It seats up to {max_players(variant)}.")
        if type(hero_seat) is not int or not 0 <= hero_seat < count:
            raise RingError(f"Pick a seat from 1 to {count}")
        if type(styles) is not list or len(styles) != count:
            raise RingError("A style is needed for every seat")
        for seat, key in enumerate(styles):
            if seat != hero_seat and (type(key) is not str or key not in table_agents.PROFILE_BY_KEY):
                raise RingError(f"Seat {seat + 1} needs one of the opponent styles")
        for name, value in (("small blind", small), ("big blind", big), ("stack", stack_bb)):
            if type(value) is not int:
                raise RingError(f"The {name} must be a whole number")
        if variant.family == "stud":
            if not 1 <= small < big <= 1000:
                raise RingError("The bring-in must be a whole number smaller than the small bet, and the small bet at most 1000")
        elif not 1 <= small <= big <= 1000:
            raise RingError("Blinds must be whole numbers with 1 <= small blind <= big blind <= 1000")
        if variant.short:                                   # Short Deck has one blind, the button's: it is the "big" blind everywhere (sizes, stacks, score)
            small = big
        if not 10 <= stack_bb <= 500:
            raise RingError("stack_bb must be a whole number from 10 to 500")
        if stack_mode not in STACK_MODES:
            raise RingError("stack_mode must be one of: " + ", ".join(STACK_MODES))
        if type(rebuy_bb) is not int or not 1 <= rebuy_bb <= stack_bb:
            raise RingError(f"The rebuy level must be a whole number of big blinds from 1 to {stack_bb}")
        if type(seed) is not int or not 0 <= seed < 2 ** 53:
            raise RingError("seed must be a whole number")
        self.variant, self.count, self.hero_seat, self.seed = variant, count, hero_seat, seed
        self.styles = [None if seat == hero_seat else table_agents.PROFILE_BY_KEY[key].key for seat, key in enumerate(styles)]
        self.setups = [None] * count                        # per seat: the parsed setup (see table_agents.parse_setup), None = the style as it is
        if setups is not None:
            if type(setups) is not list or len(setups) != count:
                raise RingError("A setup (or null) is needed for every seat")
            for seat, given in enumerate(setups):
                if seat != hero_seat and given is not None:
                    self.setups[seat] = self._parse(given, self.styles[seat])
                    self.styles[seat] = self.setups[seat]["base"]
        self.paces = [table_agents.PACE_DEFAULT] * count    # per seat: how slowly the bot thinks on a clock (not part of the style)
        if setups is not None:
            for seat, given in enumerate(setups):
                if seat != hero_seat and type(given) is dict and given.get("pace") is not None:
                    self.paces[seat] = self._parse(given, self.styles[seat])["pace"]
        self.initial = list(self.styles)                    # the style each seat was dealt, for Reset
        self.random_draws = 0
        self.pending_hero = None                            # a seat the hero moves to at the next deal
        self.changes = []                                   # setups changed while a hand was running: [{seat, name, after_actions, setup}]
        self.small, self.big, self.stack_bb, self.ante = small, big, stack_bb, ante
        self.start = stack_bb * big
        self.stack_mode, self.rebuy_bb = stack_mode, rebuy_bb
        self.mixed = mixed                                  # "mixed" / "custom" / "same", for the label only
        self.samples = samples
        self.agent_factory = agent_factory or table_agents.make_agent
        self.hero = hero
        self.names = self._names(hero)
        self.stacks = [self.start] * count
        self.added = 0                                      # chips bought in after the first stacks, in total
        self.button = Random(seed * 7 + 3).randrange(count)
        self.moods = {seat: 0 for seat, key in enumerate(self.styles) if key == "tilt" and not self.is_custom(seat)}
        self.hands_dealt = 0
        # The chess clock (see clock.py), if the table has one: the server stamps every decision and is the authority.
        if clock is not None and not isinstance(clock, chess.ClockRule):
            raise RingError("The clock must be a clock rule")
        self.rule = clock
        self.clocks = chess.TableClocks(clock, count, now or time.monotonic) if clock is not None else None
        self.paused = False
        self.notices = []                                   # flag falls and late actions for the page: [{seat, name, text, late}]
        self.turn_index = 0                                 # bot decisions so far in this hand (seeds the thinking-time draws)
        self.clock_start = {}                               # name -> clock after the increment, at the deal
        self.increments = {}
        self.session = self.order = self.rebuys = self.outcome = None
        self.agents, self.rngs, self.before = [], [], list(self.stacks)
        self.settled = True
        self.hand_seed = None
        self.staged_now = False                             # the hand just dealt was a staged spot
        self.spot = None                                    # the staged cards of the first hand (cardsup.stage), used once
        if spot is not None:
            self.spot = cardsup.stage(variant, count, spot, seed)

    @staticmethod
    def _parse(given, fallback):
        try:
            return table_agents.parse_setup(given, fallback)
        except ValueError as exc:
            raise RingError(str(exc)) from None

    def is_custom(self, seat):
        return self.setups[seat] is not None and self.setups[seat]["custom"]

    def short(self, seat):
        return SHORT["custom" if self.is_custom(seat) else self.styles[seat]]

    def seat_label(self, seat):
        """What the table shows for a seat now: the name, with the style as it is set at this moment. (A hand is saved under the
        names the seats had when it was dealt; a change in the middle of a hand is listed in the hand's record.)"""
        return self.hero if seat == self.hero_seat else self.bot_name(seat)

    def bot_name(self, seat):
        """The name a bot seat is saved under (a tournament table names its bots by player, not by seat)."""
        return f"Bot {seat + 1} · {self.short(seat)}"

    def _names(self, hero):
        names = []
        for seat in range(self.count):
            if seat == self.hero_seat:
                names.append(hero)
            else:
                names.append(f"Bot {seat + 1} · {self.short(seat)}")
        if hero.lower() in {n.lower() for n in names if n != hero}:
            names[self.hero_seat] = hero[:33] + " (you)"
        self.hero = names[self.hero_seat]
        return names

    # ---- the table between hands ----
    @property
    def total(self):
        return sum(self.stacks)

    def style_label(self, seat):
        key = self.styles[seat]
        if key is None:
            return None
        return "Custom" if self.is_custom(seat) else table_agents.PROFILE_BY_KEY[key].label

    # ---- tuning one seat (applies from that bot's next decision, even inside the hand being played) ----
    def setup_of(self, seat):
        """The canonical setup of a bot seat (a style with its sliders), whether or not it was changed."""
        return self.setups[seat] or table_agents.parse_setup({"base": self.styles[seat], "pace": self.paces[seat]})

    def _bot_seat(self, seat):
        if type(seat) is not int or not 0 <= seat < self.count:
            raise RingError(f"Pick a seat from 1 to {self.count}")
        if seat == self.hero_seat:
            raise RingError("That seat is yours; the sliders are for the bots")
        return seat

    def _refresh_agent(self, seat):
        """Hand the new setup to the bot's agent in the hand being played, so its next decision uses it."""
        if self.session is None or self.settled:
            return
        name = self.names[seat]
        if name in self.session.names:
            index = self.session.names.index(name)
            self.agents[index] = self._agent(seat)
        setup = self.setup_of(seat)
        self.changes.append({"seat": name, "after_actions": len(self.session.log), "style": self.short(seat),
                             "sliders": dict(setup["sliders"])})

    def tune(self, seat, given):
        """Set the style and sliders of a bot seat. `given` is {base, sliders} (see table_agents.parse_setup)."""
        seat = self._bot_seat(seat)
        setup = self._parse(given, self.styles[seat])
        self.setups[seat] = setup if setup["custom"] or setup["base"] != self.initial[seat] else None
        self.styles[seat] = setup["base"]
        self.paces[seat] = setup["pace"]
        if setup["base"] == "tilt" and not setup["custom"]:
            self.moods.setdefault(seat, 0)
        self._refresh_agent(seat)
        return self.setup_of(seat)

    def reset_seat(self, seat):
        """Back to the style the seat was dealt, with that style's own sliders."""
        seat = self._bot_seat(seat)
        self.setups[seat], self.styles[seat] = None, self.initial[seat]
        self.paces[seat] = table_agents.PACE_DEFAULT
        if self.initial[seat] == "tilt":
            self.moods.setdefault(seat, 0)
        self._refresh_agent(seat)
        return self.setup_of(seat)

    def copy_to_all(self, seat):
        """Give every other bot seat the setup of this one."""
        seat = self._bot_seat(seat)
        setup = self.setup_of(seat)
        for other in range(self.count):
            if other != self.hero_seat and other != seat:
                self.tune(other, {"base": setup["base"], "sliders": setup["sliders"], "pace": self.paces[seat]})
        return [other for other in range(self.count) if other != self.hero_seat]

    def random_personality(self, seat):
        """A seeded random personality for a seat: the same table seed and draw number give the same one."""
        seat = self._bot_seat(seat)
        self.random_draws += 1
        return self.tune(seat, table_agents.random_setup(self.seed + seat, self.random_draws))

    def move_hero(self, seat):
        """Ask to sit in another seat from the next hand (the hand being played is not disturbed)."""
        if type(seat) is not int or not 0 <= seat < self.count:
            raise RingError(f"Pick a seat from 1 to {self.count}")
        self.pending_hero = None if seat == self.hero_seat else seat
        return self.pending_hero

    def _seat_swap(self):
        """Apply a pending seat change: the hero takes the other seat with their stack, and the bot there takes the hero's old
        seat with its own stack, style, setup and mood. The moved bot is named for its new seat."""
        new, old = self.pending_hero, self.hero_seat
        self.pending_hero = None
        if new is None or new == old:
            return
        for field in (self.stacks, self.styles, self.initial, self.setups, self.paces) + ((self.clocks.remaining, self.clocks.flags) if self.clocks else ()):
            field[old], field[new] = field[new], field[old]
        moods = {old: self.moods.pop(new, None), new: self.moods.pop(old, None)}
        self.moods.update({seat: mood for seat, mood in moods.items() if mood is not None})
        self.hero_seat = new
        self.names[old] = f"Bot {old + 1} · {self.short(old)}"
        self.names[new] = self.hero

    def top_up(self, seats):
        """Bring these seats back to a full stack. Returns [{seat, name, was, now}] for those that changed."""
        done = []
        for seat in seats:
            if self.stacks[seat] < self.start:
                done.append({"seat": seat, "name": self.names[seat], "was": self.stacks[seat], "now": self.start})
                self.added += self.start - self.stacks[seat]
                self.stacks[seat] = self.start
        return done

    def rebuy_now(self):
        """Between hands: the hero's stack goes back to a full one, and any bot with no chips rebuys too."""
        if not self.settled:
            raise RingError("Finish the hand first")
        if self.stack_mode == "reset":
            raise RingError("This table resets every stack at the start of each hand, so there is nothing to rebuy")
        wanted = [self.hero_seat] + [s for s in range(self.count) if s != self.hero_seat and self.stacks[s] <= 0]
        done = self.top_up(wanted)
        if not done:
            raise RingError("Your stack is already full")
        return done

    def can_rebuy(self):
        """True when Rebuy now would change something: the hero is under a full stack, or a bot has no chips."""
        return (self.settled and self.stack_mode != "reset"
                and (self.stacks[self.hero_seat] < self.start or any(s <= 0 for s in self.stacks)))

    def active(self):
        return [s for s in range(self.count) if self.stacks[s] > 0]

    def blocked(self):
        """Why no hand can be dealt right now, or None. Only a table that carries stacks over without rebuying can
        run dry: the other two stack rules put every empty seat back before dealing."""
        if self.stack_mode != "carry":
            return None
        if self.stacks[self.hero_seat] <= 0:
            return "You are out of chips. Press Rebuy now to sit down again."
        if len(self.active()) < 2:
            return "Fewer than two seats have chips. Press Rebuy now to continue."
        return None

    def _next_button(self):
        if self.hands_dealt == 0 and self.stacks[self.button] > 0:
            return self.button                              # the first button is drawn from the seed
        seat = self.button
        for _ in range(self.count):
            seat = (seat + 1) % self.count
            if self.stacks[seat] > 0:
                return seat
        raise RingError("Nobody has chips")

    def order_for(self, button):
        """The active seats from the small blind round to the button (heads-up: the button, then the big blind)."""
        seats = [(button + 1 + i) % self.count for i in range(self.count)]
        listed = [s for s in seats if self.stacks[s] > 0]
        return [listed[-1], listed[0]] if len(listed) == 2 else listed

    # ---- one hand ----
    def record(self, order):
        spot = self.spot
        return {"title": f"{self.variant.name}, {len(order)} players", "variant": self.variant.key,
                "blinds": {"small": self.small, "big": self.big, "ante": self.ante},
                "board": "".join(spot["board"]) if spot else "", "actions": [],
                "players": [{"name": self.names[s], "stack": self.stacks[s],
                             "cards": "".join(spot["hands"][s]) if spot and not spot.get("rounds") else ""} for s in order]}

    def _new_session(self, record, viewer, seed):
        return RingSession(record, viewer, self.variant.key, "fresh", seed)

    def rebuy_level(self):
        """The stack (in chips) under which a cash table puts a seat back to a full stack before a hand."""
        return self.rebuy_bb * self.big

    def _prepare(self):
        """Everything before the cards: the seat change, the stack rule, the button. Run once per hand (a second call before the
        hand is dealt returns the same answer), so a table that has to wait for a decision can come back to the same deal."""
        if getattr(self, "prepared", None) is not None:
            return self.prepared
        self._seat_swap()
        self.names = [self.hero if seat == self.hero_seat else self.bot_name(seat) for seat in range(self.count)]
        rebuys = []
        if self.stack_mode == "reset":
            self.stacks = [self.start] * self.count
        elif self.stack_mode == "cash":
            rebuys = self.top_up([s for s in range(self.count) if self.stacks[s] < self.rebuy_level()])
        reason = self.blocked()
        if reason:
            raise RingError(reason)
        button = self._next_button()
        self.prepared = (button, self.order_for(button), rebuys)
        return self.prepared

    def hand_setup(self, button, order):
        """A hook for tables whose game or stakes change between hands (RotationTable): called once the button is known."""

    def deal(self):
        """Deal the next hand: apply the stack rule, move the button, seat the players. Returns the session."""
        if not self.settled:
            raise RingError("Finish the hand first")
        button, order, rebuys = self._prepare()
        self.hand_setup(button, order)
        self.prepared = None
        hand_seed = self.seed * 100003 + self.hands_dealt
        record = self.record(order)
        if self.spot and self.spot.get("rounds"):            # a staged stud or draw deal: the chosen cells are dealt when their turn comes
            session = RingSession(record, self.hero, self.variant.key, "fresh", hand_seed, staged=[self.spot["hands"][s] for s in order])
        elif self.spot:
            session = RingSession(record, self.hero, self.variant.key, "same", hand_seed)
        else:
            session = self._new_session(record, self.hero, hand_seed)
        self.staged_now, self.spot = self.spot is not None, None
        session.blinds = (self.small, self.big)
        self.button, self.order, self.rebuys = button, order, rebuys
        self.session, self.outcome, self.settled = session, None, False
        self.hand_seed = hand_seed
        self.hands_dealt += 1
        self.changes = []
        self.setups_at_deal = {self.names[s]: self.setup_summary(s) for s in range(self.count) if s != self.hero_seat}
        self.agents, self.rngs = self._bots()
        self.before = list(self.stacks)
        self.turn_index, self.notices = 0, []
        if self.clocks is not None:
            self.increments = self.clocks.deal(order)                 # at the deal, even if the player folds at once; none for a seat sitting out
            self.clock_start = {self.names[s]: self.clocks.remaining[s] for s in order}
            self._stamp(0, None)
        return session

    def _agent(self, seat):
        key = self.styles[seat] or "balanced"                # the hero's own seat is never asked
        if self.is_custom(seat):
            return table_agents.make_tuned_agent(self.setups[seat], self.samples)
        return self.agent_factory(key, self.moods.get(seat, 0) > 0, self.samples)

    def _bots(self):
        """An agent and a random stream per PokerKit seat of this hand, from the table's seats and moods."""
        agents, rngs = [], []
        for name in self.session.names:
            seat = self.names.index(name)
            agents.append(self._agent(seat))
            rngs.append(Random(self.hand_seed * 16 + seat + 1))
        return agents, rngs

    def setup_summary(self, seat):
        """What a bot seat is set to, for the table view and for the hand's stored record."""
        setup = self.setup_of(seat)
        return {"style": self.style_label(seat), "base": setup["base"], "custom": setup["custom"],
                "sliders": dict(setup["sliders"]), "knobs": dict(setup["knobs"]) if setup["base"] not in ("random", "tilt") or setup["custom"] else None,
                "skill": dict(setup["skill"]), "skill_text": table_agents.skill_text(setup["sliders"]["skill"]),
                "pace": self.paces[seat]}

    def hero_in_hand(self):
        return self.session is not None and self.hero in self.session.names

    def settle(self):
        """Pay the finished hand into the table's stacks and update the bots' moods. Safe to call again."""
        if self.settled:
            return self.outcome
        session = self.session
        if not session.terminal:
            raise RingError("The hand is not finished")
        for name, index in session.seat_of.items():
            self.stacks[self.names.index(name)] = session.state.stacks[index]
        if sum(self.stacks) != sum(self.before):
            raise RuntimeError("chips were not conserved in the hand")
        hits = tilt_hits(session, self.big)
        moods = {}
        for seat in self.moods:
            name = self.names[seat]
            if name not in session.names:
                continue                                    # sat out: nothing happened to this bot
            self.moods[seat] = table_agents.TILT_HANDS if name in hits else max(0, self.moods[seat] - 1)
            moods[seat] = {"hit": name in hits, "left": self.moods[seat]}
        self.settled = True
        payoffs = session.summary["payoffs"]
        self.outcome = {"payoffs": dict(payoffs), "moods": moods, "tilt_hits": sorted(hits)}
        return self.outcome

    # ---- what the page sees ----
    def status(self):
        out = {"size": self.count, "hero_seat": self.hero_seat, "hand_number": self.hands_dealt,
               "button": self.button, "stack_mode": self.stack_mode, "rebuy_below": self.rebuy_bb,
               "start_stack": self.start, "blinds": [self.small, self.big], "added": self.added,
               "seats": [{"seat": s, "name": self.names[s], "label": self.seat_label(s), "style": self.style_label(s),
                          "stack": self.stacks[s], "out": self.stacks[s] <= 0, "hero": s == self.hero_seat,
                          "setup": None if s == self.hero_seat else self.setup_summary(s)}
                         for s in range(self.count)],
               "pending_hero": self.pending_hero,
               "can_rebuy": self.can_rebuy(), "blocked": self.blocked() if self.settled else None,
               "clock": self.rule.to_dict() if self.rule else None}
        return out

    def label(self):
        """How the opponents are described in the played-hand history."""
        if self.mixed == "mixed":
            return "Mixed table"
        keys = {k for k in self.styles if k}
        if self.mixed == "custom" and len(keys) > 1:
            return "Custom table"
        return table_agents.PROFILE_BY_KEY[next(iter(keys))].label if len(keys) == 1 else "Custom table"


class NeedsChoice(Exception):
    """Not an error: a dealer's-choice table cannot deal until the hero, who has the button, names the game."""

    def __init__(self, info):
        super().__init__("The game for the next hand has to be named")
        self.info = info


class RotationTable(RingTable):
    """A continuing table that plays a mixed-game rotation (rotation.py). Everything that carries (stacks, seats, bot setups and
    moods, the button, sessions, rabbit hunt, cards-up, the chess clock) is the RingTable's; what changes from hand to hand is the
    game and its stakes, which are derived from the base stake each time. `stack_units` and `rebuy_units` are in units of the base
    stake (small bets of a limit mix, big blinds of a mix with no limit game)."""

    def __init__(self, rotation, count, hero_seat, styles, base, stack_units, stack_mode="cash", rebuy_units=DEFAULT_REBUY_BB, seed=0,
                 hero="You", samples=40, agent_factory=None, mixed=None, setups=None, clock=None, now=None):
        if not isinstance(rotation, rotations.Rotation):
            raise RingError("A rotation is needed")
        try:
            first = rotations.check_stakes(rotation, base)[0]
            stack = rotations.stack_chips(base, stack_units)
            problem = rotations.size_problem(rotation.entries, count) if type(count) is int and 2 <= count <= 9 else None
        except rotations.RotationError as exc:
            raise RingError(str(exc)) from None
        if problem:
            raise RingError(problem)
        opening = rotation.entries[0]
        # a designed game is not a shipped one, so the table is built as a Hold'em table and takes the first game's variant at once
        super().__init__(opening.game if opening.concept is None else "nlhe", count, hero_seat, styles, first["small"], first["big"], stack_units,
                         stack_mode, rebuy_units, seed, hero, samples, agent_factory, mixed=mixed, ante=first["ante"], setups=setups, clock=clock,
                         now=now, heads_up=True)
        self.variant = opening.variant
        self.rotation, self.base = rotation, base
        self.start = stack
        self.stacks = [stack] * count
        self.before = list(self.stacks)
        self.tracker = rotations.Tracker(rotation, count)
        self.plan = None                                     # the plan of the hand dealt last
        self.awaiting = None                                 # set while the hero has the button and must name the game
        self.owed = None                                     # the button of the hand just settled: its block is closed at the next deal
        self.picks = []                                      # [{hand, seat, game}] every dealer's-choice pick, for the record

    def rebuy_level(self):
        return self.rebuy_bb * self.base

    # ---- the game of the next hand ----
    def _pool(self):
        return [{"key": e.game, "name": e.name, "structure": e.structure, "summary": e.variant.summary} for e in self.rotation.entries]

    def deal(self):
        if not self.settled:
            raise RingError("Finish the hand first")
        button, order, _ = self._prepare()
        active = [s for s in range(self.count) if self.stacks[s] > 0]
        if self.owed is not None:
            self.tracker.done(self.owed, active)
            self.owed = None
        if self.tracker.needs_choice() and self.tracker.chooser is None:
            if button == self.hero_seat:
                self.awaiting = {"button": button, "name": self.hero, "scope": self.rotation.scope, "hand": self.hands_dealt + 1,
                                 "games": self._pool()}
                raise NeedsChoice(self.awaiting)
            index = rotations.pick(self.rotation, self.seed, self.hands_dealt + 1, button)
            self.tracker.choose(index, button)
            self.picks.append({"hand": self.hands_dealt + 1, "seat": button, "game": self.rotation.entries[index].game})
        self.awaiting = None
        return super().deal()

    def choose(self, key):
        """The hero names the game (they have the button). Deals the hand."""
        if self.awaiting is None:
            raise RingError("No game is waiting to be chosen")
        if type(key) is not str or key not in self.rotation.games:
            raise RingError("That game is not on offer")
        self.tracker.choose(self.rotation.games.index(key), self.awaiting["button"])
        self.picks.append({"hand": self.awaiting["hand"], "seat": self.awaiting["button"], "game": key})
        return self.deal()

    def hand_setup(self, button, order):
        active = [s for s in range(self.count) if self.stacks[s] > 0]
        plan = self.tracker.plan(button, active)
        try:
            st = rotations.stakes(plan.entry, self.base)
        except rotations.RotationError as exc:
            raise RingError(str(exc)) from None
        self.plan = plan
        self.variant = plan.entry.variant
        self.small, self.big, self.ante = st["small"], st["big"], st["ante"]

    def record(self, order):
        out = super().record(order)
        if self.plan is not None and self.plan.entry.concept is not None:
            out["variant"] = "nlhe"                       # the engine takes a designed game as an object (see concepts.table_record); the stored hand says "concept"
        return out

    def _new_session(self, record, viewer, seed):
        entry = self.plan.entry
        if entry.concept is None:
            return super()._new_session(record, viewer, seed)
        try:
            session = RingSession(record, viewer, entry.variant, "fresh", seed)
        except (ValueError, IndexError, KeyError, TypeError, RuntimeError) as exc:
            raise RingError(f"PokerKit could not deal {entry.name}: {exc}") from None
        session.concept = json.loads(entry.concept[3])   # what the stored hand carries, so it replays from its own record
        return session

    def settle(self):
        was = self.settled
        out = super().settle()
        if not was:
            self.owed = self.button
        return out

    # ---- what the page and the record say about the rotation ----
    def _name(self, index):
        return self.rotation.entries[index].name

    def rotation_meta(self):
        """The rotation block of the hand just dealt, stored in its record's played block."""
        plan, r = self.plan, self.rotation
        out = {"id": r.id, "name": r.name, "pos": plan.index + 1, "of": len(r.entries), "game": plan.entry.game,
               "structure": plan.entry.structure, "mult": str(plan.entry.mult), "rule": r.rule, "n": r.n, "scope": r.scope,
               "hand_in_block": plan.hand_in_block, "block_len": plan.block_len, "base": self.base, "big_fraction": r.big_fraction,
               "unit": r.unit, "chooser": None if plan.chooser is None else self.names[plan.chooser] if plan.chooser < len(self.names) else None}
        if plan.entry.hands is not None:                  # a game with a length of its own (the keys are absent for a mix without any)
            out["slot_hands"] = plan.entry.hands
        if plan.entry.orbits is not None:
            out["slot_orbits"] = plan.entry.orbits
        if plan.entry.concept is not None:                # which designed game this hand was, kept with the hand
            out["concept"] = {"id": plan.entry.concept[0], "name": plan.entry.concept[1], "digest": plan.entry.concept[2],
                              "structure": plan.entry.structure}
        return out

    def block(self):
        """The rotation for the table strip: the list, where the table is in it, and what comes next, in words."""
        r, plan = self.rotation, self.plan
        out = {**r.to_dict(), "rule_name": rotations.RULE_NAMES[r.rule], "base": self.base, "current": None,
               "games": [{"key": e.game, "name": e.name, "structure": e.structure, "mult": str(e.mult),
                          **({"hands": e.hands} if e.hands is not None else {}), **({"orbits": e.orbits} if e.orbits is not None else {}),
                          **({"concept": e.concept[0]} if e.concept is not None else {})} for e in r.entries],
               "awaiting": self.awaiting is not None}
        if plan is None:
            return out
        from . import games
        v = self.variant
        left = None if plan.block_len is None else max(0, plan.block_len - plan.hand_in_block)
        name, upcoming = v.name, None if plan.next_index is None else self._name(plan.next_index)
        if r.rule == "dealer":
            who = "you" if plan.chooser == self.hero_seat else self.names[plan.chooser] if plan.chooser is not None else "the dealer"
            hand_text = f"Chosen by {who}" + (f", hand {plan.hand_in_block} of {plan.block_len} of this orbit" if r.scope == "orbit" else "")
            if r.scope == "orbit" and left:
                next_text = f"{left} more hand{'s' if left != 1 else ''} of {name} if nobody leaves, then the player on the button names the next game"
            else:
                next_text = "The player on the button names the next game"
        else:
            of = (f"{plan.block_len}" if r.rule == "hands" else f"{plan.block_len} (this orbit, if nobody leaves)" if plan.orbits == 1
                  else f"{plan.block_len} ({plan.orbits} orbits, if nobody leaves)")
            hand_text = f"Hand {plan.hand_in_block} of {of}"
            if left:
                next_text = f"{left} more hand{'s' if left != 1 else ''} of {name}, then {upcoming}"
            else:
                next_text = f"{upcoming} from the next hand" if upcoming != name else f"{name} again from the next hand"
        designed = plan.entry.concept is not None
        out["current"] = {"pos": plan.index + 1, "of": len(r.entries), "game": plan.entry.game, "name": name, "structure": plan.entry.structure,
                          "summary": v.summary, "line": hand_text + f" of {name}" + (f", then {upcoming}" if upcoming else ""),
                          "reminder": [v.summary, f"{v.structure.capitalize()} betting. Pot: {', '.join(v.pots)}."] if designed else games.reminder(v),
                          "rules": "" if designed else "#rules/" + v.key, "designed": designed, "mult": str(plan.entry.mult),
                          "stakes": {"ante": self.ante, "small": self.small, "big": self.big}, "hand_in_block": plan.hand_in_block,
                          "block_len": plan.block_len, "hands_left": left, "changed": plan.changed, "hand_text": hand_text,
                          "next_text": next_text, "next_game": None if plan.next_index is None else r.entries[plan.next_index].game,
                          "chooser": plan.chooser, "unit": r.unit}
        return out

    def status(self):
        out = super().status()
        out["rotation"] = self.block()
        out["start_stack"] = self.start
        return out


def parse_opponents(opponents, count, hero_seat, seed):
    """The per-seat style keys (None for the hero) from {mode: same|mixed|custom, style, styles}. Raises RingError."""
    if opponents is None:
        opponents = {"mode": "same", "style": "balanced"}
    if type(opponents) is not dict or opponents.get("mode", "same") not in OPPONENT_MODES:
        raise RingError("opponents must say mode: same, mixed or custom")
    mode = opponents.get("mode", "same")
    known = table_agents.PROFILE_BY_KEY
    if mode == "same":
        key = opponents.get("style", "balanced")
        if type(key) is not str or key not in known:
            raise RingError("Unknown opponent style")
        return mode, [None if s == hero_seat else known[key].key for s in range(count)]
    if mode == "mixed":
        return mode, draw_styles(seed, count, hero_seat)
    styles = opponents.get("styles")
    if type(styles) is not list or len(styles) != count:
        raise RingError("Custom needs a style for every seat")
    out = []
    for seat, key in enumerate(styles):
        if seat == hero_seat:
            out.append(None)
        elif type(key) is str and key in known:
            out.append(known[key].key)
        else:
            raise RingError(f"Seat {seat + 1} needs one of the opponent styles")
    return mode, out


def seat_choice(value, count, seed):
    """The hero's seat from an index, or "random" (drawn from the seed)."""
    if value == "random":
        return Random(seed * 13 + 5).randrange(count)
    if type(value) is not int or not 0 <= value < count:
        raise RingError(f"hero_seat must be a seat from 1 to {count}, or random")
    return value


# ---------- the web side ----------
def _view(lab, token, session):
    """The view of the table's current hand: the frames not yet sent, what the hero may do, the table, the result."""
    table, hand = session["ring"], session["ring"].session
    if table.paused:
        return _paused_view(lab, token, session)
    table.expire()
    table.advance()
    out = hand.view(session["sent"], up_all=bool(session.get("cards_up")))
    out["cards_up"] = cardsup.ring_block(session, hand)
    session["sent"] = out["frame_count"]
    out["token"] = token
    seat_of_name = {n: s for s, n in enumerate(table.names)}
    for frame in out["frames"]:
        for player in frame["players"]:
            seat = seat_of_name[player["name"]]
            player["seat"] = seat
            player["label"] = table.seat_label(seat)
    frame = hand.frames[-1]
    out.update(street=frame["street"], pot=hand.pot, board=list(frame["board"]), pots=list(table.variant.pots),
               hole=[repr(c) for c in hand.holes[hand.hero_seat]], family=table.variant.family,
               hole_up=list(hand.ups[hand.hero_seat]), ante=table.ante)
    out["table"] = table.status()
    out["rotation"] = out["table"].get("rotation")
    out["clock"] = table.clock_view()
    out["notices"], table.notices = list(table.notices), []
    out["paused"] = False
    out["rebuys"] = list(table.rebuys or [])
    out["order"] = [table.names[s] for s in table.order]
    out["hero_in_hand"] = table.hero in hand.names
    out["button_seat"] = table.button
    out["blinds"] = [table.small, table.big]
    out["session"] = session["session_id"]
    out["solver"] = _solver(session, table, hand)
    out["recorded"] = None
    out["mood_notes"] = []
    out["payoff"] = None
    if not hand.terminal and table.hero in hand.names:
        lab.live_sync(session, lambda: _parts(table, hand, True), table_id=session.get("table_id", ""))
    if hand.terminal:
        outcome = table.settle()
        out["table"] = table.status()
        out["payoff"] = outcome["payoffs"].get(table.hero, 0) if out["hero_in_hand"] else 0
        out["recorded"] = _record(lab, session, table, hand)
        out["whatif"] = rabbit.whatif_view(lab, session)
        out["mood_notes"] = [
            {"seat": seat, "name": table.names[seat],
             "text": f"{table.names[seat]} is " + ("tilting, " + f"{m['left']} hand{'' if m['left'] == 1 else 's'} left" if m["left"] else "steady")}
            for seat, m in sorted(outcome["moods"].items())]                      # only now, never mid-hand
    return out


def _paused_view(lab, token, session):
    """A paused table shows nothing of the hand: no cards, no board, no pot, no decision, no new frames. The clocks are stopped."""
    table, hand = session["ring"], session["ring"].session
    return {"token": token, "paused": True, "clock": table.clock_view(), "table": table.status(), "frames": [],
            "frame_count": session["sent"], "to_act": False, "legal": None, "terminal": False, "summary": None, "notices": [],
            "hero": table.hero, "hero_in_hand": table.hero in hand.names, "session": session["session_id"], "recorded": None,
            "family": table.variant.family, "variant": table.variant.key, "variant_name": table.variant.name,
            "button_seat": table.button, "blinds": [table.small, table.big], "ante": table.ante,
            "order": [table.names[s] for s in table.order], "street": "", "pot": 0, "board": [], "hole": [], "hole_up": [],
            "pots": list(table.variant.pots), "rebuys": [], "mood_notes": [], "payoff": None, "made": [], "cards_up": None,
            "solver": {"kind": "estimate", "ring": True, "current": None}}


def _solver(session, table, hand):
    """Pot odds and equity against the live opponents holding random hands: arithmetic and a sample, nothing solved."""
    if hand.terminal or hand.to_act != hand.hero_seat:
        return {"kind": "estimate", "ring": True, "current": None}
    legal = hand.legal()
    call = legal["call"] if legal["kind"] == "bet" else 0
    pot = hand.pot
    rivals = table_agents.live_opponents(hand)
    equity = table_agents.study_share(hand, hand.hero_seat, Random(session["seed"] * 1000 + len(hand.frames) + table.hands_dealt),
                                      300, rivals)
    current = {"pot_odds": call / (pot + call) if call > 0 else None, "to_call": call, "pot": pot,
               "equity": equity, "opponents": rivals}
    if equity is None:                              # Pineapple with a discard still to come: no number rather than a two-card one
        current["equity_note"] = table_agents.STUDY_NOTE_PINEAPPLE
    if hand.family == "draw":                      # the hand named and the draw options (see drawmath.py); the page fetches the counts
        own = [c for a in hand.log if a["player"] == hand.hero and a["action"] == "draw" for c in a["discard"]]
        current["draw"] = drawmath.session_context(hand, hand.hero_seat, own, rivals)
    return {"kind": "estimate", "ring": True, "current": current}


def _parts(table, hand, partial=False):
    """(record, meta) of the table's current hand as it stands (or as it ended)."""
    record = hand.to_record(f"{table.variant.name}, {len(hand.names)} players vs {table.label()}", "Played on the Play tab", partial=partial)
    if table.clocks is not None:
        record["clock"] = {"rule": table.rule.to_dict(), "grace_ms": table.clocks.grace_ms, "start": dict(table.clock_start),
                           "increment_ms": {table.names[s]: ms for s, ms in table.increments.items()}}
    meta = {"kind": "play", "hero": table.hero, "opponent": {"key": table.mixed or "same", "label": table.label()},
            "seed": table.hand_seed, "seat": hand.hero_seat,
            "table": {"size": table.count, "hand": table.hands_dealt, "stack_mode": table.stack_mode,
                      "button": table.names[table.button], "clock": table.rule.to_dict() if table.rule else None,
                      "styles": {table.names[s]: table.style_label(s) for s in range(table.count) if s != table.hero_seat},
                      "setups": dict(getattr(table, "setups_at_deal", {})),
                      "setup_changes": [dict(c) for c in table.changes]}}
    if getattr(table, "rotation", None) is not None and table.plan is not None:
        meta["rotation"] = table.rotation_meta()
    if getattr(table, "tourney_meta", None) is not None:                 # a tournament table (tourneyplay.py): which event, level, table
        meta["tournament"] = table.tourney_meta()
    return record, meta


def _record(lab, session, table, hand):
    """Complete the stored hand when it ends, once. A failure is reported and never stops play."""
    if session["recorded"] is not None:
        return session["recorded"]
    if table.hero not in hand.names:
        result = {"ok": None, "reason": "You were sitting out this hand, so it is not recorded."}
    else:
        try:
            live_id = getattr(lab, "live_id", None)
            if live_id is not None and live_id(session) is None:
                lab.live_sync(session, lambda: _parts(table, hand, True), table_id=session.get("table_id", ""))
            record, meta = _parts(table, hand)
            if session.get("cards_up"):
                meta["cards_up"] = True
            if session.get("staged"):
                meta["staged"] = True
            payoffs = dict(hand.summary["payoffs"])
            result = {"ok": True, **lab.history.record(session["session_id"], record, meta, payoffs, live_id(session) if live_id else None)}
        except Exception as exc:                              # a failure to save must never break play
            result = {"ok": False, "reason": str(exc) or type(exc).__name__}
    session["recorded"] = result
    rabbit.keep_deck(lab, session)
    return result


# ---------- the server's clock timer: a flag fall happens on time even if nobody is looking ----------
ARM_TIMERS = True               # tests that inject their own time source switch this off
TIMER_SLACK = 0.05              # seconds after the deadline (grace included) that the timer fires


def cancel_timer(lab, token):
    timer = getattr(lab, "clock_timers", {}).pop(token, None)
    if timer is not None:
        timer.cancel()


def arm_timer(lab, token, session):
    """(Re)start the one timer of this table: it fires when the hero's open decision runs out. It waits without the lab lock and
    takes it only to apply the flag fall."""
    cancel_timer(lab, token)
    table = session.get("ring") or session.get("dclock")
    if not ARM_TIMERS or table is None or table.clocks is None or table.paused or table.clocks.active != table.hero_seat:
        return None
    ms = table.clocks.deadline_ms()
    if ms is None:
        return None
    timer = threading.Timer(max(0, ms) / 1000 + TIMER_SLACK, _fire, (lab, token))
    timer.daemon = True
    if not hasattr(lab, "clock_timers"):
        lab.clock_timers = {}
    lab.clock_timers[token] = timer
    timer.start()
    return timer


def _fire(lab, token):
    try:
        with lab.lock:
            getattr(lab, "clock_timers", {}).pop(token, None)
            session = lab.sessions.get(token)
            if session is not None:
                clock_expire(lab, token)
                arm_timer(lab, token, session)
    except Exception:                       # a timer must never take the server down; the next poll applies the flag fall anyway
        pass


def clock_expire(lab, token):
    """Apply a flag fall that is due (the timer's job; a poll does the same). A hand that ends is settled and recorded here, so a
    closed page loses nothing. Returns True when something happened."""
    session = lab.sessions.get(token)
    if session is not None and session.get("dclock") is not None:         # a Design-tab table: the lab records and saves it
        design = session["dclock"]
        if not design.expire():
            return False
        lab.design_clock_settled(session)
        return True
    table = session.get("ring") if session else None
    if table is None or not table.expire():
        return False
    hand = table.session
    if hand.terminal:
        table.settle()
        _record(lab, session, table, hand)
    else:
        lab.live_sync(session, lambda: _parts(table, hand, True), table_id=session.get("table_id", ""))
    return True


def close_timers(lab):
    """Stop every clock timer of this lab (logout, expiry, shutdown)."""
    for token in list(getattr(lab, "clock_timers", {})):
        cancel_timer(lab, token)


def _choice_view(lab, token, session):
    """The view of a table that is waiting for the hero, who has the button, to name the game of the next hand."""
    table = session["ring"]
    return {"token": token, "choose": dict(table.awaiting), "table": table.status(), "rotation": table.block(), "frames": [],
            "frame_count": session["sent"], "to_act": False, "legal": None, "terminal": False, "summary": None, "notices": [],
            "hero": table.hero, "hero_in_hand": False, "session": session["session_id"], "recorded": None, "paused": False,
            "family": table.variant.family, "variant": table.variant.key, "variant_name": table.variant.name,
            "button_seat": table.awaiting["button"], "blinds": [table.small, table.big], "ante": table.ante, "order": [],
            "street": "", "pot": 0, "board": [], "hole": [], "hole_up": [], "pots": list(table.variant.pots), "rebuys": [],
            "mood_notes": [], "payoff": None, "made": [], "cards_up": None, "clock": table.clock_view(),
            "solver": {"kind": "estimate", "ring": True, "current": None}}


def _deal_view(lab, token, session, table):
    """Deal the table's next hand and give the page its view; a dealer's-choice table whose hero has the button gives the choice."""
    try:
        table.deal()
    except NeedsChoice:
        return _choice_view(lab, token, session)
    session.update(practice=table.session, sent=0, recorded=None, staged=table.staged_now)
    view = _view(lab, token, session)
    arm_timer(lab, token, session)
    return view


def _start_rotation(lab, data):
    """/api/ring/start with a `rotation` block: a table that plays a mixed-game rotation."""
    seed = _whole(data, "seed", 0, 2 ** 53 - 1)
    count = data.get("players")
    if type(count) is not int or not 2 <= count <= 9:
        raise RingError("players must be a whole number from 2 to 9")
    try:
        rotation = _rotation_of(lab, data.get("rotation"), count)
    except (rotations.RotationError, ValueError) as exc:
        raise RingError(str(exc)) from None
    if data.get("spot") not in (None, {}):
        raise RingError("A staged spot is for one game; a mixed table cannot start from one")
    hero_seat = seat_choice(data.get("hero_seat", "random"), count, seed)
    mode, styles = parse_opponents(data.get("opponents"), count, hero_seat, seed)
    base = data.get("base", rotations.DEFAULT_BASE)
    units = data.get("stack_units", rotations.DEFAULT_STACK)
    rebuy = data.get("rebuy_below", DEFAULT_REBUY_BB)
    stack_mode = data.get("stack_mode", "cash")
    setups = data.get("setups")
    if setups is not None:
        if type(setups) is not list or len(setups) != count:
            raise RingError("setups needs one entry (or null) for every seat")
        setups = [None if seat == hero_seat else setups[seat] for seat in range(count)]
    try:
        rule = chess.ClockRule.parse(data.get("clock"))
    except chess.ClockError as exc:
        raise RingError(str(exc)) from None
    table = RotationTable(rotation, count, hero_seat, styles, base, units, stack_mode, rebuy, seed, played.hero_name(data.get("player_name")),
                          mixed=mode, setups=setups, clock=rule)
    history_id = data.get("session")
    history_id = lab.history.new_session_id() if history_id in (None, "") else lab.history._sid(history_id)
    if len(lab.sessions) >= TABLE_LIMIT:
        gone = next(iter(lab.sessions))
        lab.sessions.pop(gone)
        cancel_timer(lab, gone)
    token = secrets.token_urlsafe(24)
    session = {"ring": table, "practice": None, "sent": 0, "seed": seed, "kind": "play", "recorded": None, "session_id": history_id,
               "hero_name": table.hero, "table_id": secrets.token_hex(6), "cards_up": cardsup.flag(data)}
    lab.sessions[token] = session
    return _deal_view(lab, token, session, table)


def _whole(data, key, low, high):
    value = data.get(key)
    if type(value) is not int or not low <= value <= high:
        raise RingError(f"{key} must be a whole number from {low} to {high}")
    return value


def _rotation_of(lab, block, count):
    """The Rotation a request block asks for. {preset: "custom", saved: <id>} is a saved mix of this account (its own definition, played under
    its name); any other block is parsed as before, with this account's designed games available to a custom list."""
    from . import mixes
    if type(block) is dict and block.get("saved") is not None:
        try:
            return mixes.saved_rotation(lab, block["saved"], count)
        except mixes.MixError as exc:
            raise rotations.RotationError(str(exc)) from None
    return rotations.parse(block, count, mixes.concept_resolver(lab))


def _preview(lab, data):
    """/api/ring/rotation: what a mix would be at a base stake (its games, their stakes, the table sizes it seats, and why the asked-for
    size does not work if it does not), so the settings panel can show it before the table is built. The rules of the mix are checked
    here, not in the page."""
    count = data.get("players")
    if type(count) is not int or not 2 <= count <= 9:
        raise RingError("players must be a whole number from 2 to 9")
    block = data.get("rotation")
    try:
        rot = _rotation_of(lab, block, None)
        listed = rotations.check_stakes(rot, data.get("base", rotations.DEFAULT_BASE))
        keys = list(rot.entries)
        dealer = type(block) is dict and block.get("preset") == "dealer" and block.get("games") is None
        sizes = rotations.preset_sizes("dealer") if dealer else rotations.rotation_sizes(keys)
        problem = None if count in sizes else (rotations.size_problem(keys, count) if not dealer else
                                               f"Dealer's choice seats {sizes[0]} to {sizes[-1]} players here.")
    except (rotations.RotationError, ValueError) as exc:
        raise RingError(str(exc)) from None
    cannot = {} if dealer else {str(n): rotations.size_problem(keys, n) for n in range(2, 10) if n not in sizes}
    return {"name": rot.name, "id": rot.id, "rule": rot.rule, "sizes": list(sizes), "size_problem": problem, "cannot": cannot, "limit": rot.has_limit,
            "games": [{"key": e.game, "name": e.name, "structure": e.structure, "mult": str(e.mult), "stakes": st, "family": e.variant.family,
                       **({"hands": e.hands} if e.hands is not None else {}), **({"orbits": e.orbits} if e.orbits is not None else {}),
                       **({"designed": True} if e.concept is not None else {})} for e, st in zip(rot.entries, listed)]}


def route(lab, name, data):
    """/api/ring/start, /action, /next, /rebuy. `lab` is the web Lab (its sessions, history and stakes check)."""
    if name == "rotation":
        return _preview(lab, data)
    if name == "start":
        if data.get("rotation") is not None:
            return _start_rotation(lab, data)
        variant = VARIANTS.get(data.get("variant"))
        if not playable(variant):
            raise RingError("Full tables are played in the PokerKit games, not in Kuhn or Leduc")
        seed = _whole(data, "seed", 0, 2 ** 53 - 1)
        count = data.get("players")
        clocked = type(data.get("clock")) is dict and data["clock"].get("mode", "off") != "off"
        if type(count) is not int or (count not in (variant.table_sizes or SIZES)
                                      and not (count == 2 and ((variant.family == "board" and data.get("spot")) or clocked))):
            raise RingError("players must be " + ", ".join(map(str, (variant.table_sizes or SIZES)[:-1])) + " or "
                            + str((variant.table_sizes or SIZES)[-1]) + " (heads-up has its own table)")
        hero_seat = seat_choice(data.get("hero_seat", "random"), count, seed)
        mode, styles = parse_opponents(data.get("opponents"), count, hero_seat, seed)
        blinds, stacks = lab.stakes(variant, data)
        try:
            ante = lab.ante(variant, data)
        except ValueError as exc:
            raise RingError(str(exc)) from None
        stack_bb = data.get("stack_bb", 100) if stacks else 100
        stack_mode = data.get("stack_mode", "cash")
        rebuy = data.get("rebuy_below_bb", DEFAULT_REBUY_BB)
        spot = data.get("spot")
        if spot is not None and spot != {}:
            try:
                spot = cardsup.stage(variant, count, spot, seed) and spot
            except cardsup.SpotError as exc:
                raise RingError(str(exc)) from None
        else:
            spot = None
        setups = data.get("setups")
        if setups is not None:
            if type(setups) is not list or len(setups) != count:
                raise RingError("setups needs one entry (or null) for every seat")
            setups = [None if seat == hero_seat else setups[seat] for seat in range(count)]
        try:
            rule = chess.ClockRule.parse(data.get("clock"))
        except chess.ClockError as exc:
            raise RingError(str(exc)) from None
        table = RingTable(variant, count, hero_seat, styles, blinds[0], blinds[1], stack_bb, stack_mode, rebuy, seed,
                          played.hero_name(data.get("player_name")), mixed=mode, ante=ante, spot=spot, setups=setups, clock=rule)
        history_id = data.get("session")
        history_id = lab.history.new_session_id() if history_id in (None, "") else lab.history._sid(history_id)
        if len(lab.sessions) >= TABLE_LIMIT:
            gone = next(iter(lab.sessions))
            lab.sessions.pop(gone)
            cancel_timer(lab, gone)
        token = secrets.token_urlsafe(24)
        session = {"ring": table, "practice": None, "sent": 0, "seed": seed, "kind": "play", "recorded": None,
                   "session_id": history_id, "hero_name": table.hero, "table_id": secrets.token_hex(6),
                   "cards_up": cardsup.flag(data)}
        table.deal()
        session["staged"] = table.staged_now
        session["practice"] = table.session
        lab.sessions[token] = session
        view = _view(lab, token, session)
        arm_timer(lab, token, session)
        return view
    token = data.get("token")
    session = lab.sessions.get(token) if type(token) is str else None
    if session is None or "ring" not in session:
        raise RingError("That table is no longer available. Deal a new one.")
    table = session["ring"]
    if name == "state":                                  # a poll: the page asks what happened (the clock keeps running with or without it)
        if getattr(table, "awaiting", None) is not None:
            return _choice_view(lab, token, session)
        view = _view(lab, token, session)
        arm_timer(lab, token, session)
        return view
    if name in ("pause", "resume"):
        if not getattr(lab, "pause_allowed", True):
            raise RingError("Pausing is only for local, single-user play: on a shared server the clocks keep running.")
        table.pause() if name == "pause" else table.resume()
        view = _view(lab, token, session)
        arm_timer(lab, token, session)
        return view
    if name == "action":
        table.act(data.get("action"))
        view = _view(lab, token, session)
        arm_timer(lab, token, session)
        return view
    if name == "next":
        if getattr(table, "awaiting", None) is not None:
            return _choice_view(lab, token, session)
        if table.session is None or not table.session.terminal:
            raise RingError("Finish the hand first.")
        table.settle()
        return _deal_view(lab, token, session, table)
    if name == "choose":
        if getattr(table, "awaiting", None) is None:
            raise RingError("No game is waiting to be chosen.")
        key = data.get("game")
        if type(key) is not str:
            raise RingError("Pick a game from the list")
        try:
            table.choose(key)
        except NeedsChoice:                              # cannot happen: the pick is made
            return _choice_view(lab, token, session)
        session.update(practice=table.session, sent=0, recorded=None, staged=False)
        view = _view(lab, token, session)
        arm_timer(lab, token, session)
        return view
    if name == "rebuy":
        if table.session is None or not table.session.terminal:
            raise RingError("Finish the hand first.")
        table.settle()
        done = table.rebuy_now()
        return {"ok": True, "rebuys": done, "table": table.status()}
    raise RingError("Unknown operation")
