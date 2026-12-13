"""Seats at a table: tune one bot (style, six sliders), see its running stats, and move the hero's seat
(docs/TABLE_POLISH_SPEC.md section 2).

One route family, `/api/seat/<operation>`, works on every kind of web session that has bots:
  ring        a full table on the Play tab (`session["ring"]`, a `RingTable`: seats are table seats)
  heads-up    the Play tab's two-player hand (`session["agent"]`: one opponent seat, the one that is not yours)
  practice    a Hands-tab practice hand or a Design-tab hand (`session["agents"]`: seats of the hand, in `hand.names` order)
  winner      a Design-tab winner-takes-the-button table (`session["seat_agents"]`: table seats)
A change applies from that bot's next decision, which can be later in the hand being played. Nothing here is a solver:
the bots are hand-tuned rule bots and the sliders move their rules.
"""
from random import Random

from . import hands, table_agents


class SeatError(ValueError):
    """What the request asked for cannot be done; the web layer reports the text."""


WHEN = ("A change applies from that bot's next decision. If it is in the middle of a hand, the rest of that hand is played with the "
        "new setting; each hand is saved with what every bot was set to.")
STATS_NOTE = ("Counted from the hands saved in this session. VPIP is the share of hands where its first action was a call, bet or "
              "raise (a forced stud bring-in counts); raise % is the share of its decisions that were a bet or raise; net is in big blinds.")
MAX_STAT_HANDS = 200
FIRST_VOLUNTARY = {"call", "bet", "raise", "allin"}
AGGRESSIVE = {"bet", "raise", "allin"}


def _session(lab, data):
    token = data.get("token")
    session = lab.sessions.get(token) if type(token) is str else None
    if session is None:
        raise SeatError("That table is no longer available. Deal a new one.")
    return session


# ---------- the four kinds of table, behind one small interface ----------
class Ring:
    kind = "ring"

    def __init__(self, lab, session):
        self.lab, self.session, self.table = lab, session, session["ring"]
        self.can_move_hero = getattr(self.table, "tournament", None) is None      # a tournament's draw and moves decide where you sit

    @property
    def count(self):
        return self.table.count

    def hero_seat(self):
        return self.table.hero_seat

    def name(self, seat):
        return self.table.names[seat]

    def matches(self, seat):
        """The names this seat has played under at this table: a bot is saved as "Bot 4 · <style then>", so its stats follow the
        seat, not the style."""
        if seat == self.table.hero_seat:
            return lambda name: name == self.table.hero
        prefix = getattr(self.table, "name_prefix", None)           # a tournament table names its bots by player, not by seat
        return lambda name: name.startswith(prefix(seat) if prefix else f"Bot {seat + 1} · ")

    def label(self, seat):
        return self.table.seat_label(seat)

    def history(self):
        return self.session["session_id"]

    def setup(self, seat):
        return self.table.setup_summary(seat)

    def tune(self, seat, given):
        self.table.tune(seat, given)

    def reset(self, seat):
        self.table.reset_seat(seat)

    def copy(self, seat):
        self.table.copy_to_all(seat)

    def random(self, seat):
        self.table.random_personality(seat)

    def bot_seats(self):
        return [s for s in range(self.count) if s != self.table.hero_seat]

    def move_hero(self, seat):
        return self.table.move_hero(seat)

    def pending_hero(self):
        return self.table.pending_hero

    def meta(self):
        return {}


class Loose:
    """Practice, Design and heads-up play keep one agent per seat in the session; this keeps the setup next to it."""
    can_move_hero = False

    def matches(self, seat):
        return lambda name: name == self.name(seat)

    def __init__(self, lab, session):
        self.lab, self.session = lab, session
        self.hand = session.get("practice") if session.get("practice") is not None else session.get("hand")

    def _setups(self):
        return self.session.setdefault("setups", {})

    def setup(self, seat):
        given = self._setups().get(seat)
        base = self.base(seat)
        parsed = table_agents.parse_setup(given, base if base in table_agents.PROFILE_BY_KEY else "balanced")
        return {"style": parsed["label"], "base": parsed["base"], "custom": parsed["custom"], "sliders": dict(parsed["sliders"]),
                "knobs": dict(parsed["knobs"]) if parsed["base"] not in ("random", "tilt") or parsed["custom"] else None,
                "skill": dict(parsed["skill"]), "skill_text": table_agents.skill_text(parsed["sliders"]["skill"])}

    def tune(self, seat, given):
        self.require_bot(seat)
        parsed = table_agents.parse_setup(given, self.base(seat))
        self._setups()[seat] = {"base": parsed["base"], "sliders": parsed["sliders"]}
        self.install(seat, parsed)

    def reset(self, seat):
        self.require_bot(seat)
        self._setups().pop(seat, None)
        self.install(seat, table_agents.parse_setup({"base": self.original(seat)}))

    def copy(self, seat):
        self.require_bot(seat)
        setup = self.setup(seat)
        for other in self.bot_seats():
            if other != seat:
                self.tune(other, {"base": setup["base"], "sliders": setup["sliders"]})

    def random(self, seat):
        self.require_bot(seat)
        n = self.session["random_draws"] = self.session.get("random_draws", 0) + 1
        self.tune(seat, table_agents.random_setup(self.session.get("seed", 0) + seat, n))

    def require_bot(self, seat):
        if type(seat) is not int or seat not in self.bot_seats():
            raise SeatError("Pick one of the bot seats" if type(seat) is int and 0 <= seat < self.count else f"Pick a seat from 1 to {self.count}")

    def pending_hero(self):
        return None

    def move_hero(self, seat):
        raise SeatError("You can change your seat at the Play tab's full tables; this hand keeps its seats.")

    def history(self):
        return self.lab.history_sid(self.session)

    def meta(self):
        return {"bots": {self.name(s): {**self.setup(s), "changes_during_hand": [c for c in self.session.get("setup_changes", []) if c["seat"] == self.name(s)]}
                         for s in self.bot_seats()}}

    def log_change(self, seat, parsed):
        hand = self.hand
        self.session.setdefault("setup_changes", []).append(
            {"seat": self.name(seat), "after_actions": len(hand.log) if hasattr(hand, "log") else len(getattr(hand, "events", [])),
             "style": parsed["label"], "sliders": dict(parsed["sliders"])})


class Heads(Loose):
    kind = "heads-up"
    count = 2

    def __init__(self, lab, session):
        super().__init__(lab, session)
        if self.hand.variant.research:
            raise SeatError("The Kuhn and Leduc opponents are fixed research agents: they have no sliders.")

    def hero_seat(self):
        return self.session["seat"]

    def bot_seats(self):
        return [1 - self.session["seat"]]

    def name(self, seat):
        return "Opponent"

    def label(self, seat):
        return self.setup(seat)["style"]

    def base(self, seat):
        profile = self.session.get("profile")
        return profile if profile in table_agents.PROFILE_BY_KEY else "balanced"

    def original(self, seat):
        profile = self.session.get("profile0", self.session.get("profile"))
        return profile if profile in table_agents.PROFILE_BY_KEY else "balanced"

    def meta(self):
        out = super().meta()
        if self.setup(1 - self.session["seat"])["custom"]:
            out["opponent"] = {"key": "custom", "label": "Custom"}
        return out

    def install(self, seat, parsed):
        agent = table_agents.make_tuned_agent(parsed, 40)
        self.session["agent"] = agent or self.lab.table_agent(self.hand.variant, parsed["base"], False)
        self.session.setdefault("profile0", self.session.get("profile"))
        if not parsed["custom"]:
            self.session["profile"] = parsed["base"]            # the hand is saved as played against that style
        self.log_change(seat, parsed)


class Practice(Loose):
    kind = "practice"

    @property
    def count(self):
        return len(self.hand.names)

    def hero_seat(self):
        return self.hand.hero_seat

    def bot_seats(self):
        return [s for s in range(self.count) if s != self.hand.hero_seat]

    def name(self, seat):
        return self.hand.names[seat]

    def label(self, seat):
        style = (self.session.get("styles") or [None] * self.count)[seat]
        return f"{self.name(seat)} · {style}" if style else self.name(seat)

    def base(self, seat):
        key = self.session.get("opponents")
        if key == "mixed":
            return table_agents.mixed_styles(self.session.get("seed", 0), self.count)[seat]
        return key if key in table_agents.PROFILE_BY_KEY else "balanced"

    original = base

    def install(self, seat, parsed):
        agent = table_agents.make_tuned_agent(parsed, 40) or table_agents.make_agent(parsed["base"] if parsed["base"] != "tilt" else "balanced")
        self.session["agents"][seat] = agent
        self.session["styles"][seat] = parsed["label"]
        self.log_change(seat, parsed)


class Winner(Practice):
    kind = "winner"

    def hero_seat(self):
        return self.session["wtb"].hero

    @property
    def count(self):
        return self.session["wtb"].count

    def bot_seats(self):
        return [s for s in range(self.count) if s != self.session["wtb"].hero]

    def name(self, seat):
        return self.session["wtb"].names[seat]

    def label(self, seat):
        style = self.session["seat_styles"][seat]
        return f"{self.name(seat)} · {style}" if style else self.name(seat)

    def install(self, seat, parsed):
        agent = table_agents.make_tuned_agent(parsed, 40) or table_agents.make_agent(parsed["base"] if parsed["base"] != "tilt" else "balanced")
        self.session["seat_agents"][seat] = agent
        self.session["seat_styles"][seat] = parsed["label"]
        table, hand = self.session["wtb"], self.session["practice"]
        if not hand.terminal and table.names[seat] in hand.names:        # the hand being played
            index = hand.names.index(table.names[seat])
            self.session["agents"][index] = agent
            self.session["styles"][index] = parsed["label"]
        self.log_change(seat, parsed)

    def base(self, seat):
        key = self.session.get("opponents")
        if key == "mixed":
            return table_agents.mixed_styles(self.session.get("seed", 0), self.count)[seat]
        return key if key in table_agents.PROFILE_BY_KEY else "balanced"

    original = base

    def meta(self):
        return {"bots": {self.name(s): {**self.setup(s)} for s in self.bot_seats()}}


def heads_setup(variant, given, opponent):
    """The parsed setup for a heads-up opponent from /api/play/start, or None when none was sent. Only a custom setup changes
    anything (a setup that is just a style is that style)."""
    if given is None:
        return None
    if variant.research:
        raise SeatError("The Kuhn and Leduc opponents are fixed research agents: they have no sliders.")
    try:
        parsed = table_agents.parse_setup(given, opponent if opponent in table_agents.PROFILE_BY_KEY else "balanced")
    except ValueError as exc:
        raise SeatError(str(exc)) from None
    return parsed if parsed["custom"] else None


def adapter(lab, session):
    if "ring" in session:
        return Ring(lab, session)
    if "wtb" in session:
        return Winner(lab, session)
    if session.get("practice") is not None and "agents" in session:
        return Practice(lab, session)
    if "hand" in session and "agent" in session:
        return Heads(lab, session)
    raise SeatError("This table has no bots to set")


def meta_for(lab, session):
    """The part of a hand's stored information that says what each bot was set to (ring tables write their own)."""
    try:
        got = adapter(lab, session)
    except SeatError:
        return {}
    return got.meta()


# ---------- stats ----------
def stats_for(history, sid, matches):
    """Hands, VPIP, raise % and net big blinds of the player whose name `matches` (a function of the name) in the saved hands of a
    session."""
    played_hands = vpip = decisions = aggressive = 0
    net = 0.0
    try:
        stored = history.hands_of(sid)
    except Exception:                                   # no database yet: nothing played
        stored = []
    for hand_id, record in stored[-MAX_STAT_HANDS:]:
        name = next((p["name"] for p in record["players"] if matches(p["name"])), None)
        if name is None:
            continue
        played_hands += 1
        mine = [a for a in record["actions"] if a.get("player") == name]
        if mine and mine[0]["action"] in FIRST_VOLUNTARY:
            vpip += 1
        decisions += len(mine)
        aggressive += sum(a["action"] in AGGRESSIVE for a in mine)
        try:
            out = hands.replay({k: v for k, v in record.items() if k != "played"}, with_equity=False)
            net += out["summary"]["payoffs"].get(name, 0) / max(1, record["blinds"]["big"])
        except Exception:
            pass
    return {"hands": played_hands, "vpip": round(100 * vpip / played_hands) if played_hands else None,
            "raise_pct": round(100 * aggressive / decisions) if decisions else None, "net_bb": round(net, 1), "note": STATS_NOTE}


# ---------- the route ----------
def catalog():
    """What the page needs for the seat panel."""
    return {"sliders": table_agents.slider_catalog(), "skill_default": table_agents.SKILL_DEFAULT,
            "presets": [{"key": p.key, "label": p.label, "about": p.about, "sliders": table_agents.preset_sliders(p.key),
                         "knob_driven": p.knobs is not None}
                        for p in table_agents.PROFILES],
            "skill_text": {str(n): table_agents.skill_text(n) for n in range(0, 101, 10)}, "when": WHEN}


def _view(lab, run, seat):
    out = {"seat": seat, "hero": seat == run.hero_seat(), "name": run.name(seat), "label": run.label(seat), "when": WHEN,
           "pending_hero": run.pending_hero(), "can_move_hero": run.can_move_hero}
    if seat != run.hero_seat():
        out["setup"] = run.setup(seat)
    out["stats"] = stats_for(lab.history, run.history(), run.matches(seat))
    return out


def route(lab, name, data):
    """/api/seat/info, tune, reset, copy, random, hero."""
    session = _session(lab, data)
    run = adapter(lab, session)
    seat = data.get("seat")
    if type(seat) is not int or not 0 <= seat < run.count:
        raise SeatError(f"Pick a seat from 1 to {run.count}")
    if name == "info":
        return _view(lab, run, seat)
    if name == "hero":
        try:
            run.move_hero(seat)
        except ValueError as exc:
            raise SeatError(str(exc)) from None
        return {"ok": True, "pending_hero": run.pending_hero(), "message": (
            "You stay in your seat." if run.pending_hero() is None
            else f"You will sit in seat {run.pending_hero() + 1} from the next hand. Your chips move with you.")}
    if name not in ("tune", "reset", "copy", "random"):
        raise SeatError("Unknown operation")
    try:
        if name == "tune":
            run.tune(seat, data.get("setup"))
        elif name == "reset":
            run.reset(seat)
        elif name == "copy":
            run.copy(seat)
        else:
            run.random(seat)
    except ValueError as exc:
        raise SeatError(str(exc)) from None
    out = _view(lab, run, seat)
    out["seats"] = {str(s): {"label": run.label(s), "setup": run.setup(s)} for s in run.bot_seats()}
    return out
