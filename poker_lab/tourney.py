"""Tournaments against the bots: structures, payouts, seating, bust-outs and the order they finish in, table balancing and
breaking. Pure: no files, no clock (a caller that wants minute-long levels passes the time in), no dealing. The hands are dealt by
`tourneyplay.py` (the hero's table is a `RingTable`, every other table is dealt by the same bot engine) and their results come back
here as stacks.

PLAY CHIPS ONLY. A buy-in is a number of play chips; there is no money here. Prize money is play chips too.

The rules, in one place (the page shows these):

* Levels. Each level has a small blind, a big blind and an ante that every player pays. A level lasts N hands (default) or N
  minutes. All tables play in step: one hand on every table per step, and a level counts steps (hands), so a level change reaches
  every table at the same time. (Hand-for-hand play on the bubble is not needed because the tables never get out of step.) After the
  last listed level the blinds double every level, so every tournament ends. There is no big-blind ante: PokerKit's antes are one
  amount for every player, and the level table shows that amount.
* Limit and stud games take their stakes from the level by a stated rule (`stakes_for`): a fixed-limit board or draw game has the
  level's blinds with a small bet equal to the big blind and a big bet of twice that; stud has a small bet equal to the level's big
  blind, a bring-in equal to its small blind, and an ante that is the level's ante, or a quarter of the big blind when the level has none.
  Short Deck has no small blind: the button posts the level's big blind, and every player antes the level's ante or a quarter of the big blind,
  whichever is larger (so the game is never played without an ante).
* Payouts. Winner takes all heads-up; 65/35 for 3 to 5 players; 50/30/20 for 6 to 10; for a bigger field about 15% of the players are
  paid, place k in proportion to 1 / (k + 1). Editable; the shares must sum to 100%.
* Busting. A player with no chips after a hand is out. His place is the number of players still in at the start of that hand, counting
  down for each player who busted in the same step. Players who bust in the same step finish in order of their stack at the START of
  that hand, the larger stack finishing higher; equal starting stacks tie, and the tied players share the prizes of their places equally.
* The button. It moves to the next player with chips; there is no dead button. When a player busts the blinds simply fall on the next
  players, so a player can post the big blind twice in a row, or miss it, in that hand. Heads-up the button is the small blind.
* Multi-table. Seats are drawn from the seed (players dealt round-robin to the tables after a shuffle). Balancing: after each step, while
  the largest table has two or more players more than the smallest, the player who would be the big blind in the largest table's next
  hand moves to the smallest table (ties: the lowest table number) and is seated so that he is the big blind of that table's next hand.
  A table is broken when the players left fit in one table fewer; the table with the fewest players goes (ties: the highest number), its
  players one at a time to the smallest table. When the last break leaves one table, the final table is redrawn: seats and button are drawn
  again from the seed.
"""
import copy
import math
from random import Random

from . import icm

VERSION = 1
KINDS = ("sng", "mtt")
MAX_FIELD = 180
MAX_TABLES = 20
MAX_LEVELS = 80
LEVEL_HANDS = (1, 200)
LEVEL_MINUTES = (1, 120)
STACK_RANGE = (200, 10_000_000)
BUY_IN_RANGE = (1, 1_000_000)
DEFAULT_BUY_IN = 1000
MAX_PAID = 100
EVENT_LIMIT = 400
ICM_NOTE = "Hero's ICM equity is shown for the last " + str(icm.EXACT_MAX) + " players: the exact Malmuth-Harville calculation."


class TourneyError(ValueError):
    """Something the request asked for that cannot be a tournament; the web layer reports the text."""


# ---------- structures ----------
def _nice(x):
    """x rounded to a blind-like number (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8 times a power of ten)."""
    if x <= 1:
        return 1
    scale = 10 ** int(math.floor(math.log10(x)))
    steps = (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10)
    best = min(steps, key=lambda s: abs(math.log(x / (s * scale))))
    return int(round(best * scale))


def make_ladder(first_bb, ratio, last_bb, ante_from_bb):
    """Levels from a first big blind up to `last_bb`, each about `ratio` times the one before, with an ante from the first level whose big
    blind reaches `ante_from_bb` (an eighth of the big blind, to a multiple of 5)."""
    levels, bb = [], float(first_bb)
    while True:
        big = _nice(bb)
        if levels and big <= levels[-1]["bb"]:
            big = levels[-1]["bb"] + max(1, levels[-1]["bb"] // 4)
        small = max(1, big // 2)
        ante = 0 if big < ante_from_bb else max(5, int(round(big / 8 / 5)) * 5)
        levels.append({"sb": small, "bb": big, "ante": ante})
        if big >= last_bb or len(levels) >= MAX_LEVELS:
            return levels
        bb *= ratio


def _preset(name, kind, stack, levels, hands, about):
    return {"name": name, "kind": kind, "start_stack": stack, "levels": levels, "length": {"kind": "hands", "n": hands}, "about": about}


PRESETS = {
    "sng-hyper": _preset("Hyper sit-and-go", "sng", 500, make_ladder(20, 1.45, 4000, 100), 3,
                         "500 chips, 25 big blinds to start, blinds up every 3 hands: a short, shove-heavy game."),
    "sng-turbo": _preset("Turbo sit-and-go", "sng", 1500, make_ladder(20, 1.4, 8000, 100), 6,
                         "1,500 chips, 75 big blinds to start, blinds up every 6 hands."),
    "sng-regular": _preset("Regular sit-and-go", "sng", 1500, make_ladder(20, 1.3, 8000, 100), 10,
                           "1,500 chips, 75 big blinds to start, blinds up every 10 hands."),
    "sng-deep": _preset("Deep sit-and-go", "sng", 3000, make_ladder(20, 1.3, 16000, 200), 15,
                        "3,000 chips, 150 big blinds to start, blinds up every 15 hands."),
    "mtt-regular": _preset("Regular multi-table", "mtt", 5000, make_ladder(50, 1.3, 400000, 400), 12,
                           "5,000 chips, 100 big blinds to start, blinds up every 12 hands."),
    "mtt-turbo": _preset("Turbo multi-table", "mtt", 3000, make_ladder(50, 1.4, 400000, 400), 6,
                         "3,000 chips, 60 big blinds to start, blinds up every 6 hands."),
}
PRESET_ORDER = ("sng-hyper", "sng-turbo", "sng-regular", "sng-deep", "mtt-regular", "mtt-turbo")


def _int(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise TourneyError(f"{name} must be a whole number from {low} to {high}")
    return value


def parse_structure(data):
    """A validated structure {name, start_stack, levels:[{sb,bb,ante}], length:{kind: hands|minutes, n}}. Raises TourneyError."""
    if type(data) is not dict:
        raise TourneyError("structure must be an object")
    stack = _int(data.get("start_stack"), "The starting stack", *STACK_RANGE)
    raw = data.get("levels")
    if type(raw) is not list or not 1 <= len(raw) <= MAX_LEVELS:
        raise TourneyError(f"A structure has 1 to {MAX_LEVELS} levels")
    levels, last_bb = [], 0
    for i, item in enumerate(raw, 1):
        if type(item) is not dict:
            raise TourneyError(f"Level {i} must be an object with sb, bb and ante")
        sb = _int(item.get("sb"), f"Level {i} small blind", 1, 10 ** 9)
        bb = _int(item.get("bb"), f"Level {i} big blind", 1, 10 ** 9)
        ante = _int(item.get("ante", 0), f"Level {i} ante", 0, 10 ** 9)
        if sb > bb:
            raise TourneyError(f"Level {i}: the small blind cannot be larger than the big blind")
        if ante > bb:
            raise TourneyError(f"Level {i}: the ante cannot be larger than the big blind")
        if bb < last_bb:
            raise TourneyError(f"Level {i}: the big blind must not go down")
        last_bb = bb
        levels.append({"sb": sb, "bb": bb, "ante": ante})
    if levels[0]["bb"] * 4 > stack:
        raise TourneyError("The starting stack must be at least four big blinds of the first level")
    length = data.get("length")
    if type(length) is not dict or length.get("kind") not in ("hands", "minutes"):
        raise TourneyError("length must say kind: hands or minutes")
    low, high = LEVEL_HANDS if length["kind"] == "hands" else LEVEL_MINUTES
    n = _int(length.get("n"), "The level length", low, high)
    name = data.get("name", "Custom")
    if type(name) is not str or not 1 <= len(name) <= 60:
        raise TourneyError("The structure name must be 1 to 60 characters")
    return {"name": name, "start_stack": stack, "levels": levels, "length": {"kind": length["kind"], "n": n}}


def preset_structure(key):
    if key not in PRESETS:
        raise TourneyError("Pick one of the structures: " + ", ".join(PRESET_ORDER))
    p = PRESETS[key]
    return {"name": p["name"], "start_stack": p["start_stack"], "levels": copy.deepcopy(p["levels"]), "length": dict(p["length"])}


def level_at(structure, index):
    """The level with this 0-based index. Past the last listed level the blinds double for every level that follows."""
    levels = structure["levels"]
    if index < len(levels):
        return dict(levels[index], index=index, beyond=False)
    over = index - len(levels) + 1
    last = levels[-1]
    return {"sb": last["sb"] * 2 ** over, "bb": last["bb"] * 2 ** over, "ante": last["ante"] * 2 ** over, "index": index, "beyond": True}


def stakes_for(family, structure_kind, level, short=False):
    """(small, big, ante) as the table of a game wants them, from a level (see the module docstring).
    Board games (all structures) and draw games: the blinds. Stud: bring-in, small bet, ante. Short Deck (`short`): one blind, the button's,
    equal to the level's big blind (given as both numbers), and an ante that is the level's ante or a quarter of the big blind, whichever is larger."""
    sb, bb, ante = level["sb"], level["bb"], level["ante"]
    if short:
        return bb, bb, max(ante, max(1, bb // 4))
    if family == "stud":
        return min(sb, bb - 1) if bb > 1 else 1, bb, ante or max(1, bb // 4)
    return sb, bb, ante


# ---------- payouts ----------
def default_payouts(field):
    """The standard payout table for a field, in basis points (they sum to 10000)."""
    if field <= 2:
        return [10000]
    if field <= 5:
        return [6500, 3500]
    if field <= 10:
        return [5000, 3000, 2000]
    paid = max(3, round(0.15 * field))
    weights = [1 / (k + 1) for k in range(1, paid + 1)]
    return _basis_points(weights)


def _basis_points(weights):
    total = sum(weights)
    raw = [10000 * w / total for w in weights]
    out = [int(math.floor(v)) for v in raw]
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - out[i]), i))
    for i in order[:10000 - sum(out)]:
        out[i] += 1
    return out


def payout_note(field, bps, mode="table"):
    if mode == "survivor":
        return (f"Survivor: the last {len(bps)} players each get their buy-in back and the winner takes everything else. "
                f"That is the top tenth of the field, rounded up (never fewer than two places).")
    if field <= 2:
        return "Winner takes all."
    if field <= 5:
        return "65% and 35% to the first two places."
    if field <= 10:
        return "50%, 30% and 20% to the first three places."
    return f"About 15% of the field is paid ({len(bps)} places); place k gets a share proportional to 1 / (k + 1)."


def parse_payouts(data, field):
    """Basis points from a list of percentages (at most two decimals, adding up to 100, not increasing). Raises TourneyError."""
    if type(data) is not list or not 1 <= len(data) <= min(field, MAX_PAID):
        raise TourneyError(f"The payout table needs 1 to {min(field, MAX_PAID)} places")
    bps = []
    for v in data:
        if type(v) not in (int, float) or v != v or not 0 < v <= 100:
            raise TourneyError("Each payout must be a percentage above 0")
        bps.append(int(round(v * 100)))
    if sum(bps) != 10000:
        raise TourneyError("The payouts must add up to exactly 100%")
    if any(bps[i] < bps[i + 1] for i in range(len(bps) - 1)):
        raise TourneyError("A payout cannot be larger than the one for the place above it")
    return bps


SURVIVOR_SHARE = 0.10          # Survivor format: play stops paying below the top tenth of the field, rounded up, and never fewer than two places


def survivor_places(field):
    """How many places a Survivor event pays: a tenth of the field rounded up, at least two (the winner and one more)."""
    if field < 3:
        raise TourneyError("A Survivor event needs at least 3 players")
    return min(MAX_PAID, max(2, math.ceil(field * SURVIVOR_SHARE - 1e-9)))


def survivor_prizes(field, buy_in):
    """Survivor: everyone who reaches the paid places gets exactly one buy-in back, and the winner takes all the rest. No second or third prize beyond
    the buy-in. Exact in play chips, which a table of percentages cannot be for most field sizes."""
    paid = survivor_places(field)
    return [buy_in * field - buy_in * (paid - 1)] + [buy_in] * (paid - 1)


def bps_of(prizes):
    """Prizes as basis points of the pool for display and storage (they sum to 10000; the chips themselves are what is paid)."""
    return _basis_points(prizes)


def prizes_for(mode, bps, field, buy_in):
    return survivor_prizes(field, buy_in) if mode == "survivor" else prize_amounts(bps, buy_in * field)


def prize_amounts(bps, pool):
    """Whole play chips for each place: pool * share, the odd chips going to the largest remainders, adding up to the pool exactly."""
    raw = [pool * b / 10000 for b in bps]
    out = [int(math.floor(v)) for v in raw]
    order = sorted(range(len(raw)), key=lambda i: (-(raw[i] - out[i]), i))
    for i in order[:pool - sum(out)]:
        out[i] += 1
    return out


# ---------- the tournament ----------
class Tournament:
    """A tournament in progress. Plain data in, plain data out (`to_dict` / `from_dict`), so it can be saved after every step.

    One step is one hand on every table: `begin_step()` (the level is settled), then `record(table, stacks)` for every table, then
    `end_step()` (bust-outs, balancing, breaking). `players` are dicts with id, name, style, stack, alive, place, prize and mood."""

    def __init__(self, structure, field, seed, kind="sng", max_seats=9, payouts=None, buy_in=DEFAULT_BUY_IN, hero_name="You",
                 styles=None, names=None, game_label="", payout_mode="table"):
        if kind not in KINDS:
            raise TourneyError("kind must be sng or mtt")
        structure = parse_structure(structure)
        field = _int(field, "The field", 2, MAX_FIELD)
        seed = _int(seed, "The seed", 0, 2 ** 53 - 1)
        max_seats = _int(max_seats, "Seats per table", 2, 9)
        buy_in = _int(buy_in, "The buy-in", *BUY_IN_RANGE)
        if kind == "sng":
            if field > max_seats:
                raise TourneyError(f"A sit-and-go has one table: at most {max_seats} players here")
            count = 1
        else:
            count = math.ceil(field / max_seats)
            if count < 2:
                raise TourneyError(f"A multi-table event needs more than {max_seats} players (it has {count} table)")
            if count > MAX_TABLES:
                raise TourneyError(f"A multi-table event has at most {MAX_TABLES} tables ({MAX_TABLES * max_seats} players at {max_seats} seats)")
        self.structure, self.field, self.seed, self.kind, self.max_seats = structure, field, seed, kind, max_seats
        self.buy_in, self.game_label = buy_in, game_label
        if payout_mode not in ("table", "survivor"):
            raise TourneyError("payout_mode must be table or survivor")
        self.payout_mode = payout_mode
        self.pool = buy_in * field
        if payout_mode == "survivor":
            self.prizes = survivor_prizes(field, buy_in)
            self.bps = bps_of(self.prizes)
        else:
            self.bps = default_payouts(field) if payouts is None else parse_payouts(payouts, field)
            self.prizes = prize_amounts(self.bps, self.pool)
        self.paid = len(self.prizes)
        self.total_chips = structure["start_stack"] * field
        styles = styles if styles is not None else [None] * field
        if len(styles) != field:
            raise TourneyError("A style is needed for every player")
        names = names if names is not None else [hero_name] + [f"Bot {i}" for i in range(1, field)]
        self.players = [{"id": i, "name": names[i], "style": styles[i], "stack": structure["start_stack"], "alive": True, "place": None,
                         "prize": 0, "mood": 0, "bust_step": None, "bust_level": None} for i in range(field)]
        self.hero = 0
        order = list(range(field))
        Random(f"seat:{seed}").shuffle(order)
        self.tables = {}
        for t in range(count):
            seats = [pid for j, pid in enumerate(order) if j % count == t]
            self.tables[t + 1] = {"no": t + 1, "seats": seats, "button": Random(f"button:{seed}:{t + 1}").randrange(len(seats)),
                                  "fresh": True, "hands": 0}
        self.step = 0
        self.level = 0
        self.level_hands = 0
        self.elapsed = 0.0
        self.last_tick = None
        self.in_step = None
        self.order = []                         # every finisher in the order they went out: {pid, place, tied, prize, step, level}
        self.events = []
        self.finished = False
        self.final_table = count == 1
        self.started_tables = count

    # ---- the clock (minute-long levels) ----
    def tick(self, now):
        """Tell the tournament the time (seconds, from any steady clock). Only time between ticks of a running tournament counts; call
        `pause()` when the player leaves so that the time away is not counted."""
        if self.structure["length"]["kind"] != "minutes":
            return
        if self.last_tick is not None:
            self.elapsed += max(0.0, now - self.last_tick)
        self.last_tick = now

    def pause(self):
        self.last_tick = None

    # ---- who and where ----
    def alive(self):
        return [p for p in self.players if p["alive"]]

    def player(self, pid):
        return self.players[pid]

    def hero_table(self):
        for no, t in self.tables.items():
            if self.hero in t["seats"]:
                return no
        return None

    def blinds(self, index=None):
        return level_at(self.structure, self.level if index is None else index)

    def _event(self, kind, text, **extra):
        self.events.append({"step": self.step, "kind": kind, "text": text, **extra})
        if len(self.events) > EVENT_LIMIT:
            del self.events[:len(self.events) - EVENT_LIMIT]
        return self.events[-1]

    # ---- one step ----
    def begin_step(self):
        """Start the next hand on every table. Settles the level (a new level starts here, before the hand is dealt). Returns
        {step, level, tables:{no: {seats:[pid], stacks:[...], button, fresh}}}."""
        if self.finished:
            raise TourneyError("The tournament is over")
        if self.in_step is not None:
            raise TourneyError("The hand in progress has to finish first")
        length = self.structure["length"]
        if length["kind"] == "hands":
            due = self.level_hands >= length["n"]
        else:
            due = self.elapsed >= length["n"] * 60
        new_level = False
        if due and self.step > 0:
            self.level += 1
            self.level_hands = 0
            self.elapsed = 0.0
            new_level = True
            lv = self.blinds()
            self._event("level", f"Level {self.level + 1}: blinds {lv['sb']}/{lv['bb']}" + (f", ante {lv['ante']}" if lv["ante"] else ""),
                        level=self.level + 1)
        self.in_step = {"start": {p["id"]: p["stack"] for p in self.alive()}, "results": {}, "new_level": new_level}
        return {"step": self.step + 1, "level": self.blinds(), "new_level": new_level,
                "tables": {no: self.table_state(no) for no in sorted(self.tables)}}

    def table_state(self, no):
        t = self.tables[no]
        return {"no": no, "seats": list(t["seats"]), "stacks": [self.players[p]["stack"] for p in t["seats"]], "button": t["button"],
                "fresh": t["fresh"], "hands": t["hands"]}

    def record(self, no, stacks, button):
        """The result of this step's hand at table `no`: `stacks` maps player id to chips after the hand, `button` is the seat index that
        held the button. Chips must be conserved at the table."""
        if self.in_step is None:
            raise TourneyError("No hand is in progress")
        t = self.tables.get(no)
        if t is None or no in self.in_step["results"]:
            raise TourneyError("Unknown table, or its hand is already recorded")
        if set(stacks) != set(t["seats"]):
            raise TourneyError("The result must give a stack for every player at the table")
        before = sum(self.in_step["start"][p] for p in t["seats"])
        if sum(stacks.values()) != before or any(type(v) is not int or v < 0 for v in stacks.values()):
            raise TourneyError("Chips were not conserved at the table")
        self.in_step["results"][no] = ({int(k): v for k, v in stacks.items()}, button)

    def end_step(self):
        """Apply the step: new stacks, bust-outs and their places, then breaking and balancing. Returns this step's events."""
        st = self.in_step
        if st is None or set(st["results"]) != set(self.tables):
            raise TourneyError("Every table has to finish its hand first")
        mark = len(self.events)
        busted = []
        for no, (stacks, button) in st["results"].items():
            t = self.tables[no]
            t["button"], t["fresh"] = button, False
            t["hands"] += 1
            for pid, chips in stacks.items():
                self.players[pid]["stack"] = chips
                if chips == 0:
                    busted.append(pid)
        self.step += 1
        self.level_hands += 1
        left_before = len(st["start"])
        self._rank_busted(busted, st["start"], left_before)
        for no in list(self.tables):
            t = self.tables[no]
            t["seats"], t["button"] = self._without(t["seats"], t["button"], t["fresh"], busted)
            if not t["seats"]:
                del self.tables[no]
        if sum(p["stack"] for p in self.players) != self.total_chips:
            raise RuntimeError("chips were not conserved in the tournament")
        alive = self.alive()
        self.in_step = None
        if len(alive) == 1:
            winner = alive[0]
            winner.update(alive=False, place=1, prize=self.prizes[0] if self.prizes else 0)
            self.order.append({"pid": winner["id"], "place": 1, "tied": 1, "prize": winner["prize"], "step": self.step, "level": self.level + 1})
            self.tables = {}
            self.finished = True
            self._event("finish", f"{winner['name']} wins the tournament" + (f" and {winner['prize']:,} play chips" if winner["prize"] else ""),
                        pid=winner["id"])
        else:
            self._reorganise()
        return self.events[mark:]

    def _rank_busted(self, busted, start, left_before):
        """Give the players who went out this step their places (see the module docstring for the order and ties)."""
        if not busted:
            return
        ranked = sorted(busted, key=lambda p: (-start[p], p))
        groups = []
        for pid in ranked:
            if groups and start[groups[-1][0]] == start[pid]:
                groups[-1].append(pid)
            else:
                groups.append([pid])
        place = left_before - len(busted) + 1             # the best place available to this step's bust-outs
        for group in groups:
            places = range(place, place + len(group))
            pot = sum(self.prizes[k - 1] for k in places if k <= self.paid)
            share, extra = divmod(pot, len(group))
            for j, pid in enumerate(sorted(group)):
                p = self.players[pid]
                got = share + (1 if j < extra else 0)
                p.update(alive=False, place=place, prize=got, bust_step=self.step, bust_level=self.level + 1)
                self.order.append({"pid": pid, "place": place, "tied": len(group), "prize": got, "step": self.step, "level": self.level + 1})
                text = f"{p['name']} is out in {_ordinal(place)} place" + (" (tied)" if len(group) > 1 else "")
                if got:
                    text += f", {got:,} play chips"
                self._event("bust", text, pid=pid, place=place)
            place += len(group)

    @staticmethod
    def _without(seats, button, fresh, gone):
        """The seat list and button index after some players leave. The button never goes dead: it stays with its player, or when he
        leaves it falls back so that the next hand's button is the player after him."""
        seats, gone = list(seats), set(gone)
        for pid in [p for p in seats if p in gone]:
            i = seats.index(pid)
            seats.pop(i)
            n = len(seats)
            if not n:
                return [], 0
            if i < button:
                button -= 1
            elif i == button:
                button = i % n if fresh else (i - 1) % n
        return seats, button

    # ---- balancing and breaking ----
    def _next_button(self, no):
        t = self.tables[no]
        n = len(t["seats"])
        return t["button"] if t["fresh"] else (t["button"] + 1) % n

    def bb_next(self, no):
        """The player who will be the big blind in the next hand at this table (heads-up: the player who is not the small blind)."""
        t = self.tables[no]
        n = len(t["seats"])
        b = self._next_button(no)
        return t["seats"][(b + 1) % n] if n == 2 else t["seats"][(b + 2) % n]

    def _seat_as_bb(self, no, pid):
        """Seat `pid` at table `no` so that he is the big blind of its next hand (the first seat where that is true)."""
        t = self.tables[no]
        n = len(t["seats"])
        for q in range(n + 1):
            seats = t["seats"][:q] + [pid] + t["seats"][q:]
            button = t["button"] + 1 if q <= t["button"] else t["button"]
            m = n + 1
            nb = button if t["fresh"] else (button + 1) % m
            bb = seats[(nb + 1) % m] if m == 2 else seats[(nb + 2) % m]
            if bb == pid:
                t["seats"], t["button"] = seats, button
                return
        t["seats"].append(pid)

    def _remove(self, no, pid):
        t = self.tables[no]
        t["seats"], t["button"] = self._without(t["seats"], t["button"], t["fresh"], [pid])

    def _reorganise(self):
        count_before = len(self.tables)
        while len(self.tables) > 1 and math.ceil(len(self.alive()) / self.max_seats) < len(self.tables):
            self._break_one()
        if len(self.tables) == 1 and not self.final_table and count_before > 1:
            self._final_table()
        while len(self.tables) > 1:
            sizes = {no: len(t["seats"]) for no, t in self.tables.items()}
            big = min(sizes, key=lambda n: (-sizes[n], n))
            small = min(sizes, key=lambda n: (sizes[n], n))
            if sizes[big] - sizes[small] < 2:
                break
            pid = self.bb_next(big)
            self._remove(big, pid)
            self._seat_as_bb(small, pid)
            self._event("move", f"{self.players[pid]['name']} moves from table {big} to table {small}", pid=pid, **{"from": big, "to": small})

    def _break_one(self):
        sizes = {no: len(t["seats"]) for no, t in self.tables.items()}
        gone = min(sizes, key=lambda n: (sizes[n], -n))
        moved = list(self.tables[gone]["seats"])
        del self.tables[gone]
        self._event("break", f"Table {gone} is broken", table=gone)
        for pid in moved:
            sizes = {no: len(t["seats"]) for no, t in self.tables.items()}
            dest = min(sizes, key=lambda n: (sizes[n], n))
            self._seat_as_bb(dest, pid)
            self._event("move", f"{self.players[pid]['name']} moves from table {gone} to table {dest}", pid=pid, **{"from": gone, "to": dest})

    def _final_table(self):
        no = next(iter(self.tables))
        t = self.tables[no]
        rng = Random(f"final:{self.seed}:{self.step}")
        rng.shuffle(t["seats"])
        t["button"], t["fresh"] = rng.randrange(len(t["seats"])), True
        self.final_table = True
        self._event("final", f"Final table: {len(t['seats'])} players, seats and button redrawn", table=no)

    # ---- what the page and the records need ----
    def level_progress(self):
        """Where the level stands, in the unit the structure uses."""
        length = self.structure["length"]
        if length["kind"] == "hands":
            return {"kind": "hands", "done": self.level_hands, "of": length["n"], "left": max(0, length["n"] - self.level_hands)}
        return {"kind": "minutes", "done": round(self.elapsed / 60, 2), "of": length["n"], "left": round(max(0.0, length["n"] - self.elapsed / 60), 2)}

    def ranks(self):
        """Rank by stack among the players still in (1 = the chip leader); ties share the better rank."""
        alive = sorted(self.alive(), key=lambda p: (-p["stack"], p["id"]))
        out, last = {}, None
        for i, p in enumerate(alive):
            out[p["id"]] = i + 1 if last is None or p["stack"] != alive[i - 1]["stack"] else out[alive[i - 1]["id"]]
            last = p
        return out

    def icm_view(self):
        """The ICM equity of everyone still in, in play chips, when the field is small enough for the exact calculation; else None."""
        alive = self.alive()
        if not 2 <= len(alive) <= icm.EXACT_MAX:
            return None
        eq = icm.equities([p["stack"] for p in alive], self.prizes)["equity"]
        return {p["id"]: eq[i] for i, p in enumerate(alive)}

    def view(self):
        """What the running view shows, as plain data."""
        alive = self.alive() or [p for p in self.players if p["place"] == 1]          # a finished event: the winner is the one player left
        n = len(alive)
        lv = self.blinds()
        nxt = self.blinds(self.level + 1)
        stacks = [p["stack"] for p in alive]
        hero = self.players[self.hero]
        ranks = self.ranks()
        eq = self.icm_view()
        ladder = []
        for k, prize in enumerate(self.prizes):
            ladder.append({"place": k + 1, "pct": self.bps[k] / 100, "prize": prize})
        bubble = None
        if not self.finished and n > self.paid:
            bubble = {"players_to_bubble": n - self.paid, "text": (f"{n - self.paid} to go until the money" if n - self.paid > 1 else "On the bubble: the next player out finishes just outside the prizes")}
        return {
            "kind": self.kind, "finished": self.finished, "step": self.step, "level": lv["index"] + 1, "blinds": {"sb": lv["sb"], "bb": lv["bb"], "ante": lv["ante"]},
            "beyond": lv["beyond"], "next_blinds": {"sb": nxt["sb"], "bb": nxt["bb"], "ante": nxt["ante"]}, "progress": self.level_progress(),
            "players_left": n, "started": self.field, "average_stack": round(sum(stacks) / n) if n else 0,
            "hero": {"alive": hero["alive"], "stack": hero["stack"], "bb": round(hero["stack"] / lv["bb"], 1) if hero["alive"] else 0,
                     "rank": ranks.get(self.hero), "place": hero["place"], "prize": hero["prize"],
                     "icm": None if eq is None or self.hero not in eq else round(eq[self.hero], 2), "table": self.hero_table()},
            "tables_left": len(self.tables), "tables_started": self.started_tables, "final_table": self.final_table,
            "ladder": ladder, "paid": self.paid, "bubble": bubble, "pool": self.pool, "buy_in": self.buy_in,
            "icm_note": ICM_NOTE if eq is not None else None, "total_chips": self.total_chips,
            "events": list(self.events[-12:]),
            "structure": self.structure["name"], "length": self.structure["length"],
        }

    def result(self):
        """The finishing order with prizes (best first), for the results page; players still in are listed by stack."""
        rows = []
        for p in sorted(self.players, key=lambda p: (p["place"] is None, p["place"] or 0, -p["stack"], p["id"])):
            rows.append({"id": p["id"], "name": p["name"], "style": p["style"], "place": p["place"], "prize": p["prize"], "hero": p["id"] == self.hero,
                         "stack": p["stack"], "bust_step": p["bust_step"], "bust_level": p["bust_level"],
                         "tied": next((o["tied"] for o in self.order if o["pid"] == p["id"]), 1)})
        return rows

    # ---- saving ----
    def to_dict(self):
        if self.in_step is not None:
            raise TourneyError("A tournament is saved between hands")
        return {"v": VERSION, "structure": self.structure, "field": self.field, "seed": self.seed, "kind": self.kind, "max_seats": self.max_seats,
                "bps": self.bps, "buy_in": self.buy_in, "game_label": self.game_label, "players": self.players,
                "tables": {str(k): v for k, v in self.tables.items()}, "step": self.step, "level": self.level, "level_hands": self.level_hands,
                "elapsed": self.elapsed, "order": self.order, "events": self.events, "finished": self.finished, "final_table": self.final_table,
                "started_tables": self.started_tables, "hero": self.hero, **({"payout_mode": self.payout_mode} if self.payout_mode != "table" else {})}

    @classmethod
    def from_dict(cls, data):
        if type(data) is not dict or data.get("v") != VERSION:
            raise TourneyError("This tournament was saved by a different version")
        self = cls.__new__(cls)
        self.structure, self.field, self.seed, self.kind = data["structure"], data["field"], data["seed"], data["kind"]
        self.max_seats, self.bps, self.buy_in, self.game_label = data["max_seats"], list(data["bps"]), data["buy_in"], data.get("game_label", "")
        self.payout_mode = data.get("payout_mode", "table")          # absent in tournaments saved before Survivor existed
        self.pool = self.buy_in * self.field
        self.prizes = prizes_for(self.payout_mode, self.bps, self.field, self.buy_in)
        self.paid = len(self.prizes)
        self.total_chips = self.structure["start_stack"] * self.field
        self.players = copy.deepcopy(data["players"])
        self.tables = {int(k): copy.deepcopy(v) for k, v in data["tables"].items()}
        self.step, self.level, self.level_hands, self.elapsed = data["step"], data["level"], data["level_hands"], data["elapsed"]
        self.last_tick = None
        self.in_step = None
        self.order, self.events = copy.deepcopy(data["order"]), copy.deepcopy(data["events"])
        self.finished, self.final_table, self.started_tables, self.hero = data["finished"], data["final_table"], data["started_tables"], data["hero"]
        return self


def _ordinal(n):
    if 10 <= n % 100 <= 20:
        return f"{n}th"
    return f"{n}{ {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th') }"


def ordinal(n):
    return _ordinal(n)


# ---------- the history of finished tournaments: pure functions of stored rows ----------
def history_stats(rows):
    """Summary of finished tournaments. Each row: {kind, game, structure, field, hero_place, hero_prize, buy_in}. Play chips only:
    ROI = (prizes - buy-ins) / buy-ins, as a percentage."""
    def summarise(items):
        n = len(items)
        if not n:
            return {"count": 0, "cashes": 0, "wins": 0, "itm_pct": None, "avg_finish": None, "avg_finish_pct": None, "buy_ins": 0, "prizes": 0, "net": 0, "roi_pct": None}
        cashes = sum(1 for r in items if r["hero_prize"] > 0)
        wins = sum(1 for r in items if r["hero_place"] == 1)
        buy = sum(r["buy_in"] for r in items)
        prize = sum(r["hero_prize"] for r in items)
        return {"count": n, "cashes": cashes, "wins": wins, "itm_pct": round(100 * cashes / n, 1),
                "avg_finish": round(sum(r["hero_place"] for r in items) / n, 2),
                "avg_finish_pct": round(100 * sum((r["hero_place"] - 1) / max(1, r["field"] - 1) for r in items) / n, 1),
                "buy_ins": buy, "prizes": prize, "net": prize - buy, "roi_pct": round(100 * (prize - buy) / buy, 1) if buy else None}
    out = {"total": summarise(rows), "by_kind": {}, "by_game": {}, "by_structure": {}, "by_mix": {}}
    for key, field in (("by_kind", "kind"), ("by_game", "game"), ("by_structure", "structure"), ("by_mix", "mix")):
        groups = {}
        for r in rows:
            groups.setdefault(r.get(field) or NO_MIX if field == "mix" else r[field], []).append(r)
        out[key] = {k: summarise(v) for k, v in sorted(groups.items())}
    return out


NO_MIX = "Not recorded"


def style_results(order):
    """How each style of bot did in one finished event: for every style the number of bots, their average finish, best finish and the prizes
    they won. A pure function of the stored finishing order (rows with `style`, `place`, `prize`, not the hero's), best average first.
    A tied place counts as the place it is listed with."""
    groups = {}
    for row in order:
        if row.get("style") is None or row.get("hero") or row.get("place") is None:
            continue
        groups.setdefault(row["style"], []).append(row)
    out = []
    for style, rows in groups.items():
        out.append({"style": style, "bots": len(rows), "avg_finish": round(sum(r["place"] for r in rows) / len(rows), 2),
                    "best": min(r["place"] for r in rows), "prizes": sum(r["prize"] for r in rows), "paid": sum(1 for r in rows if r["prize"] > 0)})
    return sorted(out, key=lambda r: (r["avg_finish"], -r["prizes"], r["style"]))
