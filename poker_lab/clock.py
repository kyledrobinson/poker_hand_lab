"""The chess-clock table rule: one bank of time per player for the whole session, an increment at every deal.

Pure Python, no PokerKit, so it is unit-tested with an injected time source. The SERVER is the authority: it stamps the
moment a decision was offered and the moment the action arrived (`TableClocks.start_turn` / `end_turn`), takes off a small
fixed grace for the network and the animations, and applies the flag-fall action itself when no action arrives in time.
The browser only draws a countdown from the numbers the server gives it.

The owner's decisions (DECIDED) and the cases he has not decided, each with the default used (UNDECIDED), are listed as
data here so that the page, the draft ruleset, the plain-words document and the tests all say the same thing.
Nothing here claims the rule is balanced.
"""
import time

GRACE_MS = 300                      # not yet decided by the designer: network and animation allowance taken off every decision
PRESETS = {"bullet": (120, 2), "blitz": (300, 5), "rapid": (900, 10)}          # key -> (bank seconds, increment seconds)
PRESET_NAMES = {"bullet": "Bullet", "blitz": "Blitz", "rapid": "Rapid", "custom": "Custom"}
MODES = ("off",) + tuple(PRESETS) + ("custom",)
BANK_RANGE = (30, 7200)             # custom bank: 30 s .. 120 min
INCREMENT_RANGE = (0, 60)           # custom increment: 0 .. 60 s per hand
SNAP_DEFAULT = 5
SNAP_RANGE = (2, 15)
LOW_SHARE = 0.20                    # low time: under 20% of the bank ...
LOW_MS = 15_000                     # ... or under 15 seconds

DECIDED = [
    "Each player has ONE bank of time for the whole table session, like a chess game.",
    "Increment: a fixed number of seconds is added to a player's clock at the start of every hand they are dealt.",
    "A player's clock runs only while it is that player's turn to act.",
    "Flag fall: when a player's clock reaches zero during their decision, the hand is dead for them: check if checking "
    "is free, otherwise fold. Afterwards that player gets only a short fixed time per decision (snap time) until their "
    "clock has time again (from increments).",
    "The clock only limits thinking: time is never bet, won, lost or bought with chips.",
]


def undecided(rule=None):
    """The cases the designer has not decided, each worded with the default this implementation uses."""
    snap = SNAP_DEFAULT if rule is None else rule.snap_s
    cap = "capped at the starting bank" if rule is not None and rule.cap else "not capped (the default)"
    return [
        "Starting bank and increment: presets Bullet (2 min + 2 s per hand), Blitz (5 min + 5 s), Rapid (15 min + 10 s); "
        f"custom from {BANK_RANGE[0]} s to {BANK_RANGE[1] // 60} min and {INCREMENT_RANGE[0]} to {INCREMENT_RANGE[1]} s.",
        f"Snap time: {snap} seconds per decision (custom {SNAP_RANGE[0]} to {SNAP_RANGE[1]}); if snap time runs out the player "
        "checks if it is free, otherwise folds, as at a flag fall.",
        "The increment is added at the deal even if the player then folds at once; a sitting-out or busted player gets no increment.",
        "Clocks pause between hands, during animations and dealing, and while a player has no decision (all in).",
        "A draw decision (the discards) is a decision on the clock; at a flag fall in a draw decision the player stands pat.",
        "The stud bring-in posted by the engine is not a timed decision (it costs no time); completing is.",
        f"The bank is {cap}: an increment can take it above the starting bank unless the cap option is on.",
        "A session ends when the user ends it; \"Start fresh\" and \"Rebuy all\" are NOT a reset of the clocks.",
        f"Grace: {GRACE_MS} ms is taken off every decision for network and animation time.",
        "Disconnect or closed browser: the hero's clock keeps running on the server to the flag fall, and the hand then goes on "
        "without them (they are checked or folded out). In local single-user play a \"Pause table\" button stops every clock and "
        "hides the cards and the board until play is resumed, so pausing cannot be used to think.",
    ]


class ClockError(ValueError):
    """A clock setting or clock operation that cannot be accepted; the text is plain English."""


def _whole(data, key, low, high, label, default=None):
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise ClockError(f"{label} must be a whole number from {low} to {high}.")
    return value


class ClockRule:
    """bank_s / increment_s / snap_s in seconds, `cap` (the bank never goes above the starting bank), `mode` the preset name
    ("custom" for numbers that are not a preset)."""
    __slots__ = ("bank_s", "increment_s", "snap_s", "cap", "mode")

    def __init__(self, bank_s, increment_s, snap_s=SNAP_DEFAULT, cap=False, mode="custom"):
        self.bank_s, self.increment_s, self.snap_s, self.cap, self.mode = bank_s, increment_s, snap_s, cap, mode

    @classmethod
    def parse(cls, data, ranges=True):
        """From {mode: off|bullet|blitz|rapid|custom, bank_s, increment_s, snap_s, cap}. Returns None for off (or no clock).
        `ranges=False` (a stored hand being read back) accepts any whole number of seconds, so a record is never refused for a
        setting that was valid when it was played."""
        if data is None:
            return None
        if type(data) is not dict:
            raise ClockError("The clock setting must be an object with a mode.")
        mode = data.get("mode", "off")
        if type(mode) is not str or mode not in MODES:
            raise ClockError("The clock must be one of: " + ", ".join(MODES) + ".")
        if mode == "off":
            return None
        cap = data.get("cap", False)
        if type(cap) is not bool:
            raise ClockError("Cap must be on or off.")
        wide = (0, 10 ** 6)
        snap = _whole(data, "snap_s", *(SNAP_RANGE if ranges else (1, 3600)), "Snap time (seconds)", SNAP_DEFAULT)
        if mode == "custom":
            bank = _whole(data, "bank_s", *(BANK_RANGE if ranges else (1, wide[1])), "The bank (seconds)")
            inc = _whole(data, "increment_s", *(INCREMENT_RANGE if ranges else wide), "The increment (seconds)")
        else:
            bank, inc = PRESETS[mode]
        return cls(bank, inc, snap, cap, mode)

    def to_dict(self):
        return {"mode": self.mode, "bank_s": self.bank_s, "increment_s": self.increment_s, "snap_s": self.snap_s,
                "cap": self.cap}

    @property
    def bank_ms(self):
        return self.bank_s * 1000

    @property
    def increment_ms(self):
        return self.increment_s * 1000

    @property
    def snap_ms(self):
        return self.snap_s * 1000

    @property
    def low_ms(self):
        """Below this many milliseconds a clock is in the low-time state."""
        return max(round(self.bank_ms * LOW_SHARE), LOW_MS)

    def label(self):
        name = PRESET_NAMES.get(self.mode, "Custom")
        return f"{name}: {clock_text(self.bank_ms)} + {self.increment_s} s per hand, snap {self.snap_s} s" + (", capped" if self.cap else "")

    def __eq__(self, other):
        return isinstance(other, ClockRule) and self.to_dict() == other.to_dict()

    def __repr__(self):
        return f"ClockRule({self.to_dict()})"


def clock_text(ms):
    """mm:ss (tenths under ten seconds), as the table shows a clock."""
    ms = max(0, int(ms))
    if ms < 10_000:
        return f"{ms // 1000}.{(ms % 1000) // 100}"
    seconds = ms // 1000
    return f"{seconds // 60}:{seconds % 60:02d}"


def catalog():
    """What the page needs to build the Clock setting."""
    return {"modes": [{"key": "off", "label": "Off"}] + [{"key": k, "label": PRESET_NAMES[k],
                                                           "bank_s": PRESETS[k][0], "increment_s": PRESETS[k][1]} for k in PRESETS]
            + [{"key": "custom", "label": "Custom"}],
            "bank_range": list(BANK_RANGE), "increment_range": list(INCREMENT_RANGE), "snap_default": SNAP_DEFAULT,
            "snap_range": list(SNAP_RANGE), "grace_ms": GRACE_MS, "low_share": LOW_SHARE, "low_seconds": LOW_MS // 1000,
            "decided": list(DECIDED), "undecided": undecided()}


class Turn:
    """What one finished decision cost: `ms` charged, the clock `before` and `after`, `flag` (it ran out), `snap` (it was a snap
    decision)."""
    __slots__ = ("seat", "ms", "before", "after", "flag", "snap")

    def __init__(self, seat, ms, before, after, flag, snap):
        self.seat, self.ms, self.before, self.after, self.flag, self.snap = seat, ms, before, after, flag, snap

    def to_dict(self):
        return {"ms": self.ms, "before": self.before, "after": self.after, "flag": self.flag, "snap": self.snap}


class TableClocks:
    """Per-seat remaining milliseconds for one table. `now` is a function returning seconds (default `time.monotonic`);
    tests pass their own. Seats are table seats 0..seats-1.

    A seat whose clock is at zero is in snap mode: every decision gets `snap_ms`, nothing is taken off the bank, and a flag fall
    in snap time is a flag fall again. The next increment gives the bank time again and ends snap mode."""

    def __init__(self, rule, seats, now=time.monotonic, grace_ms=GRACE_MS):
        if not isinstance(rule, ClockRule):
            raise ClockError("A clock needs a rule.")
        if type(seats) is not int or not 2 <= seats <= 9:
            raise ClockError("A clock table has 2 to 9 seats.")
        self.rule, self.seats, self.now, self.grace_ms = rule, seats, now, grace_ms
        self.remaining = [rule.bank_ms] * seats
        self.flags = [0] * seats               # flag falls so far, per seat
        self.active = None                     # the seat whose clock runs, or None
        self.allowed = 0                       # ms the active decision may take (the bank, or the snap time)
        self._started = 0.0                    # when the active decision was offered (seconds on `now`)
        self._paused_at = None                 # while the table is paused: when the pause began
        self._pause_total = 0.0

    # ---- time ----
    def _ms(self, start, stop):
        return max(0, round((stop - start) * 1000))

    def elapsed_ms(self, now=None):
        """Raw milliseconds the active decision has been open (pauses excluded)."""
        if self.active is None:
            return 0
        stop = self._paused_at if self._paused_at is not None else (self.now() if now is None else now)
        return self._ms(self._started, stop)

    @property
    def paused(self):
        return self._paused_at is not None

    def snap(self, seat):
        return self.remaining[seat] <= 0

    def allowance(self, seat):
        """Milliseconds the seat's next decision may take: its bank, or the snap time when the bank is empty."""
        return self.rule.snap_ms if self.snap(seat) else self.remaining[seat]

    def low(self, seat):
        return 0 < self.remaining[seat] < self.rule.low_ms

    # ---- the hand ----
    def deal(self, seated):
        """The increment, at the start of a hand, for the seats dealt in (a sitting-out or busted seat gets none). Not
        capped unless the rule says so. Returns {seat: ms added}."""
        if self.active is not None:
            raise ClockError("A hand is still running.")
        added = {}
        for seat in seated:
            if not 0 <= seat < self.seats:
                raise ClockError("No such seat.")
            top = self.rule.bank_ms if self.rule.cap else None
            new = self.remaining[seat] + self.rule.increment_ms
            if top is not None:
                new = min(new, max(top, self.remaining[seat]))
            added[seat] = new - self.remaining[seat]
            self.remaining[seat] = new
        return added

    def start_turn(self, seat, now=None):
        """The server offers `seat` a decision: its clock starts to run."""
        if not 0 <= seat < self.seats:
            raise ClockError("No such seat.")
        if self.active is not None:
            raise ClockError("Another decision is open.")
        self.active, self.allowed = seat, self.allowance(seat)
        self._started = self.now() if now is None else now
        self._pause_total = 0.0
        if self._paused_at is not None:
            self._paused_at = self._started        # offered during a pause: the clock starts when play resumes

    def deadline_ms(self):
        """Milliseconds until the active decision flags, grace included (None when no clock is running or the table is paused)."""
        if self.active is None or self.paused:
            return None
        return self.allowed + self.grace_ms - self.elapsed_ms()

    def charged_ms(self, now=None):
        """What the active decision has cost so far: the raw time less the grace, never below zero."""
        return max(0, self.elapsed_ms(now) - self.grace_ms)

    def due(self, now=None):
        """True when the active decision's time has run out (the flag-fall check)."""
        return self.active is not None and not self.paused and self.charged_ms(now) >= self.allowed

    def _settle(self, seat, want_ms, free=False):
        before = self.remaining[seat]
        snap = self.snap(seat)
        allowed = self.allowance(seat)
        flag = want_ms >= allowed
        ms = allowed if flag else want_ms
        if free:
            ms = 0
            flag = False
        if flag:
            self.remaining[seat] = 0
            self.flags[seat] += 1
        elif not snap:
            self.remaining[seat] = before - ms
        return Turn(seat, ms, before, self.remaining[seat], flag, snap)

    def end_turn(self, now=None, free=False):
        """The action arrived (or the timer fired): close the decision and charge it. A decision that took its whole allowance is a
        flag fall. `free` charges nothing (the stud bring-in). Returns the Turn."""
        if self.active is None:
            raise ClockError("No decision is open.")
        if self.paused:
            raise ClockError("The table is paused.")
        seat, want = self.active, self.charged_ms(now)
        turn = self._settle(seat, want, free)
        self.active, self.allowed = None, 0
        return turn

    def settle(self, seat, want_ms, free=False):
        """A simulated decision (a bot's thinking time): charge `want_ms` to the seat's clock in one go. Same rules as `end_turn`."""
        if self.active is not None:
            raise ClockError("Another decision is open.")
        if want_ms < 0:
            raise ClockError("Time cannot be negative.")
        return self._settle(seat, int(want_ms), free)

    # ---- pause ----
    def pause(self, now=None):
        if self._paused_at is None:
            self._paused_at = self.now() if now is None else now

    def resume(self, now=None):
        if self._paused_at is not None:
            stamp = self.now() if now is None else now
            self._started += stamp - self._paused_at       # the pause does not count against the clock
            self._paused_at = None

    # ---- what the page shows, and what is stored ----
    def view(self, now=None):
        """Per seat: remaining ms (the running decision taken off), snap, low, active, flags; and the deadline of the active one."""
        out = []
        running = self.charged_ms(now) if self.active is not None else 0
        for seat in range(self.seats):
            left = self.remaining[seat]
            if seat == self.active and not self.snap(seat):
                left = max(0, left - running)
            snap = self.snap(seat)
            out.append({"seat": seat, "ms": left, "text": clock_text(left if not snap or seat != self.active else max(0, self.allowed - running)),
                        "snap": snap, "low": (not snap) and left < self.rule.low_ms, "active": seat == self.active,
                        "flags": self.flags[seat]})
        if self.active is not None and self.snap(self.active):
            out[self.active]["ms"] = max(0, self.allowed - running)
        return {"seats": out, "active": self.active, "deadline_ms": self.deadline_ms(), "paused": self.paused,
                "allowed_ms": self.allowed if self.active is not None else None, "rule": self.rule.to_dict(),
                "grace_ms": self.grace_ms}

    def state(self):
        """Everything needed to rebuild the clocks (the running decision as the time it has used)."""
        return {"rule": self.rule.to_dict(), "remaining": list(self.remaining), "flags": list(self.flags),
                "active": self.active, "allowed": self.allowed, "elapsed_ms": self.elapsed_ms() if self.active is not None else 0,
                "paused": self.paused, "grace_ms": self.grace_ms}

    @classmethod
    def from_state(cls, state, now=time.monotonic):
        rule = ClockRule.parse(state["rule"])
        clocks = cls(rule, len(state["remaining"]), now, state.get("grace_ms", GRACE_MS))
        clocks.remaining, clocks.flags = list(state["remaining"]), list(state["flags"])
        clocks.active, clocks.allowed = state["active"], state["allowed"]
        stamp = now()
        clocks._started = stamp - state["elapsed_ms"] / 1000
        if state.get("paused"):
            clocks._paused_at = stamp
        return clocks


# ---------- the flag-fall action ----------
def flag_action(legal):
    """What the table does for a player whose time ran out: stand pat in a draw, post the forced stud bring-in (a bring-in
    cannot be folded), check when checking is free, otherwise fold. Returns (action, words)."""
    if legal["kind"] == "draw":
        if legal.get("discard_one"):                  # Pineapple: standing pat is not a choice, so the card dealt last goes
            return {"kind": "draw", "discard": [legal["flag"]]}, "discarded the last card dealt"
        return {"kind": "draw", "discard": []}, "stood pat"
    if legal.get("bring_in"):
        return {"kind": "call"}, "brought it in"
    if legal["call"] == 0:
        return {"kind": "call"}, "checked"
    return {"kind": "fold"}, "folded"


def draft_r1(mode="blitz"):
    """The ruleset draft `drafts/chess-clock-poker.r1.json` (the file is written from this): the owner's five decided rules, the
    defaults this software uses for what is not decided, and the same cases as the `unresolved` list."""
    rule = ClockRule.parse({"mode": mode})
    return {"schema_version": 1, "ruleset_id": "chess-clock-poker", "revision": 1,
            "name": "Chess-Clock Poker (provisional, revision 1)", "variant": "nlh", "players": 6, "button_policy": "standard",
            "clock": {"rule": rule.to_dict(), "decided": list(DECIDED), "defaults_not_yet_decided": undecided(rule)},
            "unresolved": undecided(rule)}
