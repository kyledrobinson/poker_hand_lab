"""Goals tracker: a target on a number the site already computes, checked by period.

Every goal is a metric (a pure function of the stored rows, see METRICS), a target with a direction, and a period. Nothing here is
estimated: progress is the metric measured over the period so far, pace is arithmetic on the clock, and a period's result is frozen as
a check-in when the period closes (so later hands never change history) and can be recomputed on request, which keeps the old rows,
marked superseded. The metrics reuse the existing statistic functions (`played.stats`, `leaks.report`, `drills.compute_stats`,
`DrillService.missed`, `SolveManager.given_up`) over the same stored rows; this module only chooses which rows and counts events the
hand rows do not hold (a hand reviewed, a concept tested or submitted).

Leak and EV figures are "on the numbers" / "for assumed ranges", as everywhere else on the site. Nothing here promises results at a
real table, and a goal on results (net bb, bb/100) is shown with a luck warning whenever the sample is under 1,000 hands.

Periods use the time zone stored on the goal (the browser's, sent when the goal was made) and start on Monday unless the goal says
Sunday. A paused goal records its closed periods as "paused", and streaks skip them.
"""
import hashlib
import json
import math
import re
import secrets
import sqlite3
from datetime import date, datetime, time as dtime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import drills as drills_module
from . import activity as activity_module
from . import handmath, hud as hud_module, leaks, played
from . import hands as hands_module
from .hands import HandError

GOAL_ID = re.compile(r"g[0-9a-f]{10}")
TZ_NAME = re.compile(r"[A-Za-z0-9_+\-]+(/[A-Za-z0-9_+\-]+){0,2}")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
GAME_KEY = re.compile(r"[A-Za-z0-9_.\-]{1,40}")
STAKE = re.compile(r"\d{1,9}/\d{1,9}")
STATUSES = ("active", "paused", "done", "archived")
DIRECTIONS = ("at_least", "at_most")
PERIODS = ("day", "week", "month", "total", "by_date")
WEEK_STARTS = ("monday", "sunday")
SOURCES = ("play", "practice", "design", "import")
FILTER_KEYS = ("games", "table_sizes", "stakes", "sources", "include_study", "date_from", "date_to")
MAX_TITLE, MAX_NOTES, MAX_GOALS = 80, 500, 60
GAP_MINUTES = 10                 # a gap longer than this between two hands ends a stretch of play (minutes played)
LUCK_BELOW = 1000                # hands: under this, a results goal carries the luck warning
THIN_BELOW = 30                  # hands: a rate over fewer is marked as a thin sample
LEAK_THIN = leaks.THIN
EVAL_WORK = 6                    # hands whose Decision maths one request may work out for a leak goal (the page asks again)
MAX_PERIODS = 800
HISTORY_SHOWN = 12
MEASURE_LIMIT = 60               # closed periods without a check-in that one read measures (the page syncs, which freezes the rest)
DATA_LIMIT = 100
STAMP = "%Y-%m-%dT%H:%M:%SZ"
EVENT_KINDS = ("viewed-to-end", "annotation")
CONCEPT_KINDS = ("tested", "submitted")

HONEST = ("Goals are targets on numbers computed from the hands, drills and solves stored here. Progress is measured, never estimated; "
          "leak and EV figures are on the numbers, for assumed ranges, not a verdict on how you play; and nothing here promises "
          "results at a real table.")
PAUSE_RULE = ("A period that closes while the goal is paused is recorded as paused (even if you played in part of it); streaks skip it: "
              "it is neither met nor missed.")
NODATA_RULE = ("A rate with nothing to measure in a period (no hands, no questions) is recorded as no data and skipped by streaks, "
               "like a paused period. A count of zero is a real zero and counts as missed.")
STREAK_RULE = "A streak is consecutive met periods. A missed period ends it. Paused and no-data periods are skipped."

# key: label, unit, group, kind (count: cumulative, pace applies; rate: None when nothing to measure; level: a number at a moment;
# result: money, luck-heavy), applicable filters, default direction, definition
_HAND = ("games", "table_sizes", "stakes", "sources", "include_study", "date_from", "date_to")
_DATES = ("date_from", "date_to")
METRICS = {
    "hands": {"label": "Hands played", "unit": "hands", "group": "Play", "kind": "count", "filters": _HAND, "direction": "at_least",
              "definition": "Finished hands in the period (played.stats: hands). Unfinished hands never count. With a game, table size or stake "
                            "chosen below this is the number of hands at that game, table size or stake."},
    "sessions": {"label": "Sessions", "unit": "sessions", "group": "Play", "kind": "count", "filters": _HAND, "direction": "at_least",
                 "definition": "Play sessions (the ones Start fresh makes) with at least one counted hand in the period."},
    "minutes": {"label": "Minutes played", "unit": "minutes", "group": "Play", "kind": "count", "filters": _HAND, "direction": "at_least",
                "definition": f"From the hands' timestamps: hands less than {GAP_MINUTES} minutes apart form one stretch of play; a gap of more "
                              "ends it. Minutes are the sum, over stretches, of the time from the first hand to the last, so a lone hand adds none."},
    "games": {"label": "Different games played", "unit": "games", "group": "Play", "kind": "count", "filters": _HAND, "direction": "at_least",
              "definition": "The number of distinct games with at least one counted hand in the period. With 'new games only' ticked, only "
                            "games whose first counted hand ever falls in the period."},
    "net_bb": {"label": "Net big blinds", "unit": "bb", "group": "Results", "kind": "result", "filters": _HAND, "direction": "at_least",
               "definition": "Total result of the counted hands in big blinds (played.stats: net_bb)."},
    "bb_per_100": {"label": "Big blinds per 100 hands", "unit": "bb/100", "group": "Results", "kind": "result", "filters": _HAND,
                   "direction": "at_least", "definition": "Net big blinds times 100, divided by the counted hands (played.stats: bb_per_100)."},
    "vpip": {"label": "VPIP", "unit": "%", "group": "Habits", "kind": "rate", "filters": _HAND, "direction": "at_least",
             "definition": "Share of hands in which you put chips in before the flop beyond the blind (played.stats: vpip). "
                           "A range (at least X and at most Y) makes it a two-sided goal. Board games only."},
    "pfr": {"label": "Preflop raise %", "unit": "%", "group": "Habits", "kind": "rate", "filters": _HAND, "direction": "at_least",
            "definition": "Share of hands in which you raised before the flop (played.stats: pfr). Board games only."},
    "three_bet": {"label": "3-bet %", "unit": "%", "group": "Habits", "kind": "rate", "filters": _HAND, "direction": "at_least",
                  "definition": "Of the times you faced exactly one raise before the flop, the share you re-raised (played.stats: three_bet)."},
    "aggression": {"label": "Aggression factor", "unit": "ratio", "group": "Habits", "kind": "rate", "filters": _HAND, "direction": "at_least",
                   "definition": "Bets and raises divided by calls, after the flop (played.stats: aggression)."},
    "fold_to_bet": {"label": "Fold to a bet %", "unit": "%", "group": "Habits", "kind": "rate", "filters": _HAND, "direction": "at_most",
                    "definition": "Of the times you faced a bet after the flop, the share you folded (played.stats: fold_to_bet)."},
    "flag_falls": {"label": "Flag falls (chess clock)", "unit": "flag falls", "group": "Habits", "kind": "count", "filters": _HAND,
                   "direction": "at_most",
                   "definition": "How many times your clock ran out in a decision on a chess-clock table in the period (played.stats: time.flag_falls). "
                                 "A goal is 'at most N'. Hands played without a clock are not counted."},
    "avg_decision_time": {"label": "Average decision time (chess clock)", "unit": "s", "group": "Habits", "kind": "rate", "filters": _HAND,
                          "direction": "at_most",
                          "definition": "Seconds your clock was charged per decision on a chess-clock table in the period, grace taken off "
                                        "(played.stats: time.avg_decision_s). A goal is 'at most X seconds'. Hands without a clock are not counted."},
    "paid_rate": {"label": "'Paid too much' rate", "unit": "%", "group": "Leaks", "kind": "rate", "filters": _HAND, "direction": "at_most",
                  "definition": "Of your calls, the share Decision maths flags as paying more than the hand's equity justified, on the numbers "
                                "(leaks.report: flags.paid). Equity is worked out against the hands held when they were shown, else against random "
                                "hands: each figure carries its basis. Pot-odds arithmetic, not a solver verdict."},
    "folded_ahead_rate": {"label": "'Folded with the odds' rate", "unit": "%", "group": "Leaks", "kind": "rate", "filters": _HAND,
                          "direction": "at_most",
                          "definition": "Of your folds facing a bet, the share Decision maths flags as giving up more equity than the pot odds asked "
                                        "for, on the numbers (leaks.report: flags.folded_ahead). Same basis rules as 'paid too much'."},
    "drill_answers": {"label": "Drill questions answered", "unit": "questions", "group": "Study", "kind": "count", "filters": _DATES,
                      "direction": "at_least", "needs": ("drill_type",),
                      "definition": "Answers recorded in Drills in the period, of every drill type or the one chosen."},
    "drill_accuracy": {"label": "Drill accuracy", "unit": "%", "group": "Study", "kind": "rate", "filters": _DATES, "direction": "at_least",
                       "needs": ("drill_type",),
                       "definition": "Correct and mixed answers divided by all answers in the period (drills.compute_stats: accuracy), for the drill "
                                     "type chosen or all types. A goal can also ask for a minimum number of questions before it can be met."},
    "missed_deck": {"label": "Missed-hands deck size", "unit": "questions", "group": "Study", "kind": "level", "filters": (),
                    "direction": "at_most", "needs": ("drill_type",),
                    "definition": "Questions whose latest answer was wrong or timed out (DrillService.missed), counted at the end of the period "
                                  "(for the period still running, now)."},
    "hands_reviewed": {"label": "Hands reviewed", "unit": "hands", "group": "Study", "kind": "count", "filters": _HAND, "direction": "at_least",
                       "definition": "Distinct hands in the period whose viewer was opened and stepped to the end, or that had a note or "
                                     "annotation saved (rabbit cards, run-it-again results). Counted from the events recorded when that happened."},
    "hands_solved": {"label": "Hands solved", "unit": "hands", "group": "Study", "kind": "count", "filters": _HAND, "direction": "at_least",
                     "definition": "Distinct played hands whose solve finished in the period with a result (a finished or stopped solve), for "
                                   "assumed ranges. The hand filters apply to the hand solved."},
    "ev_given_up": {"label": "EV given up per solved decision", "unit": "bb", "group": "Study", "kind": "rate", "filters": _HAND,
                    "direction": "at_most",
                    "definition": "On the hands solved in the period: your decisions' EV below the best action, in big blinds, divided by the "
                                  "decisions compared (SolveManager.given_up). For assumed ranges, exploitable by the bound each solve shows."},
    "tournaments": {"label": "Tournaments finished", "unit": "tournaments", "group": "Tournaments", "kind": "count", "filters": _DATES,
                    "direction": "at_least",
                    "definition": "Sit-and-gos and multi-table events you played to their end (you busted out and the event was then run to its end, or "
                                  "you won it) that finished in the period, counted from the stored tournament rows. Abandoned events and cards-up "
                                  "practice events are not counted. Play chips only."},
    "tournament_cashes": {"label": "Tournaments in the money", "unit": "cashes", "group": "Tournaments", "kind": "count", "filters": _DATES,
                          "direction": "at_least",
                          "definition": "Finished tournaments in the period in which your place won a prize (a play-chip prize), from the stored rows. "
                                        "Abandoned and cards-up practice events are not counted."},
    "tournament_wins": {"label": "Tournaments won", "unit": "wins", "group": "Tournaments", "kind": "count", "filters": _DATES,
                        "direction": "at_least",
                        "definition": "Finished tournaments in the period in which you finished first, from the stored rows. Abandoned and cards-up "
                                      "practice events are not counted."},
    "concepts": {"label": "Concepts tested or submitted", "unit": "concepts", "group": "Study", "kind": "count", "filters": _DATES,
                 "direction": "at_least", "needs": ("concept_kind",),
                 "definition": "Distinct game concepts (by rules digest) that were simulated in the Design tab, or submitted, in the period. "
                               "Counted from events recorded since this tracker existed."},
    "study_minutes": {"label": "Study minutes", "unit": "minutes", "group": "Study", "kind": "count", "filters": _DATES, "direction": "at_least",
                      "definition": "Active minutes in Learn, Rules, every Solver tool and the Hands tab's reviewing, replaying and practice, from the "
                                    "activity table (a second counts only while the page is visible and you used it in the last 60 seconds; "
                                    "see My HUD). Days are the server's calendar days."},
    "active_days": {"label": "Active days", "unit": "days", "group": "Study", "kind": "count", "filters": _DATES, "direction": "at_least",
                    "definition": "Days with at least 10 minutes of active time or at least 20 finished hands (the same rule as the streak on My HUD). "
                                  "Days are the server's calendar days."},
    "study_ratio": {"label": "Study-to-play ratio", "unit": "per 100 hands", "group": "Study", "kind": "rate", "filters": _HAND,
                    "direction": "at_least",
                    "definition": "Hands reviewed plus drill questions answered, per 100 hands played, in the period."},
}
RATE_UNITS = ("%",)


# ---------------------------------------------------------------- time
def parse_day(text, name="date") -> date:
    if type(text) is not str or not DATE.fullmatch(text):
        raise ValueError(f"{name} must be a date like 2026-03-31")
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{name} is not a real date") from None


def zone_of(name) -> ZoneInfo:
    if type(name) is not str or not TZ_NAME.fullmatch(name):
        raise ValueError("tz must be a time zone name such as America/Toronto")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError(f"Unknown time zone {name}") from None


def stamp(dt) -> str:
    return dt.astimezone(timezone.utc).strftime(STAMP)


def from_stamp(text) -> datetime:
    return datetime.strptime(text, STAMP).replace(tzinfo=timezone.utc)


def local_midnight(day, zone) -> str:
    """The UTC timestamp of the start of a local day. A day that has a DST change is 23 or 25 hours long: its bounds are the real ones."""
    return stamp(datetime.combine(day, dtime(0, 0), tzinfo=zone))


def period_dates(period, day, week_start="monday"):
    """The first and last local date of the day / week / month that holds `day`."""
    if period == "day":
        return day, day
    if period == "week":
        start = day - timedelta(days=(day.weekday() - (6 if week_start == "sunday" else 0)) % 7)
        return start, start + timedelta(days=6)
    if period == "month":
        first = day.replace(day=1)
        nxt = (first + timedelta(days=32)).replace(day=1)
        return first, nxt - timedelta(days=1)
    raise ValueError("not a repeating period")


def next_day_label(period, last: date, today: date) -> str:
    if period == "day":
        return "tonight"
    if last - today <= timedelta(days=7) and period == "week":
        return last.strftime("%A")
    return f"{last:%b} {last.day}"


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value) -> str:
    return hashlib.sha256(canonical(value).encode()).hexdigest()[:16]


def num(value, digits=2):
    if value is None:
        return None
    value = round(float(value), digits)
    return int(value) if value == int(value) and abs(value) < 1e15 else value


# ---------------------------------------------------------------- validation
def _number(data, key, low, high, label=None):
    value = data.get(key)
    if type(value) not in (int, float) or isinstance(value, bool) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"{label or key} must be a number between {low} and {high}")
    return value


def _clean_filters(raw, metric):
    raw = {} if raw is None else raw
    if not isinstance(raw, dict):
        raise ValueError("filters must be an object")
    unknown = set(raw) - set(FILTER_KEYS)
    if unknown:
        raise ValueError("Unknown filter: " + ", ".join(sorted(map(str, unknown))))
    allowed = METRICS[metric]["filters"]
    out = {}
    for key, value in raw.items():
        if value in (None, "", [], False):
            continue
        if key not in allowed:
            raise ValueError(f"The filter {key} does not apply to {METRICS[metric]['label']}")
        if key in ("games", "table_sizes", "stakes", "sources"):
            if type(value) is not list or not 0 < len(value) <= 20:
                raise ValueError(f"{key} must be a list of up to 20 choices")
            if key == "games":
                if any(type(v) is not str or not GAME_KEY.fullmatch(v) for v in value):
                    raise ValueError("games must be game keys")
            elif key == "table_sizes":
                if any(type(v) is not int or isinstance(v, bool) or not 2 <= v <= 10 for v in value):
                    raise ValueError("table_sizes must be whole numbers from 2 to 10")
            elif key == "stakes":
                if any(type(v) is not str or not STAKE.fullmatch(v) for v in value):
                    raise ValueError("stakes must look like 1/2")
            elif any(v not in SOURCES for v in value):
                raise ValueError("sources must be from: " + ", ".join(SOURCES))
            out[key] = sorted(set(value), key=lambda v: (str(type(v)), v))
        elif key == "include_study":
            if value is not True:
                raise ValueError("include_study must be true or false")
            out[key] = True
        else:
            out[key] = parse_day(value, key).isoformat()
    if out.get("date_from") and out.get("date_to") and out["date_from"] > out["date_to"]:
        raise ValueError("date_from must not be after date_to")
    return out


def normalize(data, now: datetime, settings=None, current=None) -> dict:
    """A goal as it will be stored, from what the page sent. `current` is the goal being edited (its id, created and status stay)."""
    if not isinstance(data, dict):
        raise ValueError("The goal must be an object")
    metric = data.get("metric", (current or {}).get("metric"))
    if metric not in METRICS:
        raise ValueError("metric must be one of: " + ", ".join(METRICS))
    spec = METRICS[metric]
    title = data.get("title")
    if title is None and current:
        title = current["title"]
    if title in (None, ""):
        title = spec["label"]
    if type(title) is not str or not title.strip() or len(title.strip()) > MAX_TITLE:
        raise ValueError(f"The title must be 1 to {MAX_TITLE} characters")
    direction = data.get("direction", spec["direction"] if not current else current["direction"])
    if direction not in DIRECTIONS:
        raise ValueError("direction must be at_least or at_most")
    period = data.get("period", "week" if not current else current["period"])
    if period not in PERIODS:
        raise ValueError("period must be one of: " + ", ".join(PERIODS))
    target = _number(data, "target", -1_000_000, 1_000_000, "The target")
    if metric not in ("net_bb", "bb_per_100") and target < 0:
        raise ValueError("The target cannot be negative")
    if spec["unit"] == "%" and not 0 <= target <= 100:
        raise ValueError("A percentage target must be between 0 and 100")
    notes = data.get("notes", (current or {}).get("notes", ""))
    if type(notes) is not str or len(notes) > MAX_NOTES:
        raise ValueError(f"Notes can be at most {MAX_NOTES} characters")
    old = (current or {}).get("params", {})
    params = {}
    # the time zone and week start the periods are cut by
    tz = data.get("tz", old.get("tz") or (settings or {}).get("tz") or "UTC")
    zone_of(tz)
    params["tz"] = tz
    week_start = data.get("week_start", old.get("week_start") or (settings or {}).get("week_start") or "monday")
    if week_start not in WEEK_STARTS:
        raise ValueError("week_start must be monday or sunday")
    params["week_start"] = week_start
    params["filters"] = _clean_filters(data.get("filters", old.get("filters")), metric)
    needs = spec.get("needs", ())
    if "drill_type" in needs:
        kind = data.get("drill_type", old.get("drill_type", "any"))
        if kind != "any" and kind not in drills_module.TYPES:
            raise ValueError("drill_type must be any or one of: " + ", ".join(drills_module.TYPES))
        params["drill_type"] = kind
    if "concept_kind" in needs:
        kind = data.get("concept_kind", old.get("concept_kind", "either"))
        if kind not in ("either",) + CONCEPT_KINDS:
            raise ValueError("concept_kind must be tested, submitted or either")
        params["concept_kind"] = kind
    if metric == "games" and data.get("new_only", old.get("new_only")):
        params["new_only"] = True
    high = data.get("target_high", old.get("target_high"))
    if high not in (None, ""):
        if spec["kind"] != "rate" or direction != "at_least":
            raise ValueError("Only a rate goal of 'at least' can also have an upper limit")
        high = _number({"target_high": high}, "target_high", -1_000_000, 1_000_000, "The upper limit")
        if high < target:
            raise ValueError("The upper limit must not be below the target")
        params["target_high"] = high
    min_sample = data.get("min_sample", old.get("min_sample"))
    if min_sample not in (None, "", 0):
        if spec["kind"] != "rate":
            raise ValueError("A minimum sample applies to rate goals only")
        if type(min_sample) is not int or isinstance(min_sample, bool) or not 1 <= min_sample <= 100000:
            raise ValueError("min_sample must be a whole number from 1 to 100000")
        params["min_sample"] = min_sample
    due = data.get("due", (current or {}).get("due"))
    if period == "by_date":
        if due in (None, ""):
            raise ValueError("A goal by a date needs that date")
        due = parse_day(due, "due").isoformat()
        local_today = now.astimezone(zone_of(tz)).date()
        if not current and due < local_today.isoformat():
            raise ValueError("The date must not be in the past")
    else:
        if due not in (None, ""):
            raise ValueError("Only a goal by a date has a due date")
        due = None
    return {"title": title.strip(), "metric": metric, "params": params, "target": target, "direction": direction, "period": period,
            "due": due, "notes": notes}


# ---------------------------------------------------------------- templates
TEMPLATES = [
    {"key": "hands-week", "title": "Play 500 hands a week", "goal": {"metric": "hands", "target": 500, "direction": "at_least", "period": "week"}},
    {"key": "review-week", "title": "Review 10 hands a week",
     "goal": {"metric": "hands_reviewed", "target": 10, "direction": "at_least", "period": "week"}},
    {"key": "shove-drills", "title": "Shove-or-fold drills at 85% for 100 questions",
     "goal": {"metric": "drill_accuracy", "target": 85, "direction": "at_least", "period": "total", "drill_type": "shove", "min_sample": 100}},
    {"key": "paid-month", "title": "Keep 'paid too much' under 20% this month",
     "goal": {"metric": "paid_rate", "target": 20, "direction": "at_most", "period": "month"}},
    {"key": "new-games", "title": "Try 3 new games this month",
     "goal": {"metric": "games", "target": 3, "direction": "at_least", "period": "month", "new_only": True}},
    {"key": "solve-day", "title": "Solve one hand a day",
     "goal": {"metric": "hands_solved", "target": 1, "direction": "at_least", "period": "day"}},
]


# ---------------------------------------------------------------- the service
class GoalService:
    """Goals, their check-ins and their metrics, over `played.db`. `drills` and `solves` may be None (their metrics then say so)."""

    def __init__(self, history, drills=None, solves=None, clock=None):
        self.history = history
        self.drills = drills
        self.solves = solves
        self.clock = clock or history.clock

    # ---- plumbing
    def now(self) -> datetime:
        return self.clock().astimezone(timezone.utc).replace(microsecond=0)

    def _conn(self, create=True):
        return self.history.connect(create=create)

    def _read(self, sql, args=()):
        conn = self._conn(create=False)
        if conn is None:
            return []
        try:
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    def _scalar(self, sql, args=()) -> int:
        rows = self._read(sql, args)
        return rows[0]["n"] if rows else 0

    def _write(self, work):
        with self.history.lock:
            conn = self._conn()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    out = work(conn)
                    conn.execute("COMMIT")
                    return out
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    # ---- settings
    def settings(self, data=None) -> dict:
        if data and ("week_start" in data):
            value = data["week_start"]
            if value not in WEEK_STARTS:
                raise ValueError("week_start must be monday or sunday")
            self._write(lambda c: c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('goals_week_start', ?)", (value,)))
        rows = self._read("SELECT value FROM meta WHERE key = 'goals_week_start'")
        return {"week_start": rows[0]["value"] if rows else "monday", "week_starts": list(WEEK_STARTS)}

    def _defaults(self, data):
        tz = data.get("tz") if isinstance(data, dict) else None
        if tz is not None:
            zone_of(tz)
        return {"tz": tz, "week_start": self.settings()["week_start"]}

    # ---- storing goals
    @staticmethod
    def _goal(row) -> dict:
        out = dict(row)
        out["params"] = json.loads(out.pop("params_json") or "{}")
        return out

    def get(self, ident, with_archived=True) -> dict:
        if type(ident) is not str or not GOAL_ID.fullmatch(ident):
            raise ValueError("Unknown goal")
        rows = self._read("SELECT * FROM goals WHERE id = ?", (ident,))
        if not rows:
            raise ValueError("Unknown goal")
        return self._goal(rows[0])

    def all(self, archived=False) -> "list[dict]":
        rows = self._read("SELECT * FROM goals" + ("" if archived else " WHERE status != 'archived'") + " ORDER BY created, id")
        return [self._goal(r) for r in rows]

    def create(self, data) -> dict:
        now = self.now()
        goal = normalize(data, now, self._defaults(data))
        goal.update(id="g" + secrets.token_hex(5), created=stamp(now), status="active")

        def work(conn):
            if conn.execute("SELECT COUNT(*) FROM goals WHERE status != 'archived'").fetchone()[0] >= MAX_GOALS:
                raise ValueError(f"You can keep up to {MAX_GOALS} goals; archive or delete one first")
            conn.execute("INSERT INTO goals (id, created, title, metric, params_json, target, direction, period, due, status, notes)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (goal["id"], goal["created"], goal["title"], goal["metric"], canonical(goal["params"]), goal["target"],
                          goal["direction"], goal["period"], goal["due"], goal["status"], goal["notes"]))
        self._write(work)
        return {"goal": self.view(self.get(goal["id"]))}

    def update(self, data) -> dict:
        goal = self.get(data.get("id"))
        changes = {k: v for k, v in data.items() if k != "id"}
        status = changes.pop("status", None)
        if status is not None and status not in STATUSES:
            raise ValueError("status must be one of: " + ", ".join(STATUSES))
        if changes:
            merged = {"metric": goal["metric"], "title": goal["title"], "target": goal["target"], "direction": goal["direction"],
                      "period": goal["period"], "due": goal["due"], "notes": goal["notes"], "week_start": goal["params"].get("week_start"),
                      "tz": goal["params"].get("tz"), **changes}
            if "metric" in changes and changes["metric"] != goal["metric"]:
                raise ValueError("The metric of a goal cannot change: make a new goal")
            if "period" in changes and changes["period"] != goal["period"]:
                raise ValueError("The period of a goal cannot change: make a new goal (its check-ins belong to the old periods)")
            fresh = normalize({**merged}, self.now(), None, current=goal)
            if fresh["params"].get("tz") != goal["params"].get("tz") or fresh["params"].get("week_start") != goal["params"].get("week_start"):
                self.sync_goal(goal)               # periods closed so far are frozen under the old zone and week start
            self._write(lambda c: c.execute("UPDATE goals SET title=?, params_json=?, target=?, direction=?, due=?, notes=? WHERE id=?",
                                            (fresh["title"], canonical(fresh["params"]), fresh["target"], fresh["direction"], fresh["due"],
                                             fresh["notes"], goal["id"])))
        if status is not None and status != goal["status"]:
            self.set_status(goal["id"], status)
        return {"goal": self.view(self.get(goal["id"]))}

    def set_status(self, ident, status):
        goal = self.get(ident)
        if goal["status"] in ("active", "paused") and status in ("paused", "active", "archived", "done"):
            self.sync_goal(goal)       # freeze what closed while it was in its old state: a pause never rewrites earlier periods
        self._write(lambda c: c.execute("UPDATE goals SET status = ? WHERE id = ?", (status, ident)))

    def delete(self, data) -> dict:
        goal = self.get(data.get("id"))
        if data.get("confirm") is not True:
            raise ValueError("Deleting a goal needs confirm: true")

        def work(conn):
            conn.execute("DELETE FROM goal_checkins WHERE goal_id = ?", (goal["id"],))
            conn.execute("DELETE FROM goals WHERE id = ?", (goal["id"],))
        self._write(work)
        return {"deleted": goal["id"], "title": goal["title"]}

    # ---- periods
    def periods(self, goal, now: datetime) -> "list[dict]":
        """Every period of the goal from the one its creation falls in to the one running now (the last MAX_PERIODS)."""
        zone = zone_of(goal["params"].get("tz", "UTC"))
        week_start = goal["params"].get("week_start", "monday")
        created = from_stamp(goal["created"]).astimezone(zone).date()
        today = now.astimezone(zone).date()
        out = []
        if goal["period"] in ("total", "by_date"):
            first = created
            last = parse_day(goal["due"]) if goal["period"] == "by_date" else None
            filters = goal["params"].get("filters", {})
            if filters.get("date_from"):
                first = min(first, parse_day(filters["date_from"]))
            start = local_midnight(first, zone)
            end = local_midnight(last + timedelta(days=1), zone) if last else None
            return [{"key": "total" if goal["period"] == "total" else first.isoformat(), "first": first.isoformat(),
                     "last": last.isoformat() if last else None, "start": start, "end": end,
                     "closed": bool(end and end <= stamp(now))}]
        first, last = period_dates(goal["period"], created, week_start)
        while first <= today:
            end = local_midnight(last + timedelta(days=1), zone)
            out.append({"key": first.isoformat(), "first": first.isoformat(), "last": last.isoformat(),
                        "start": local_midnight(first, zone), "end": end, "closed": end <= stamp(now)})
            first, last = period_dates(goal["period"], last + timedelta(days=1), week_start)
        return out[-MAX_PERIODS:]

    @staticmethod
    def _window(goal, period):
        """The [start, end) UTC bounds of a period, cut down by the goal's date range."""
        start, end = period["start"], period["end"]
        zone = zone_of(goal["params"].get("tz", "UTC"))
        filters = goal["params"].get("filters", {})
        if filters.get("date_from"):
            low = local_midnight(parse_day(filters["date_from"]), zone)
            start = max(start, low) if start else low
        if filters.get("date_to"):
            high = local_midnight(parse_day(filters["date_to"]) + timedelta(days=1), zone)
            end = min(end, high) if end else high
        return start, end

    # ---- the hand filter, as SQL
    @staticmethod
    def _filter_sql(filters, alias=""):
        a = alias + "." if alias else ""
        clauses, args = [], []
        if filters.get("games"):
            clauses.append(f"{a}game IN ({','.join('?' * len(filters['games']))})")
            args += filters["games"]
        if filters.get("table_sizes"):
            clauses.append(f"{a}players IN ({','.join('?' * len(filters['table_sizes']))})")
            args += filters["table_sizes"]
        if filters.get("stakes"):
            parts = []
            for stake in filters["stakes"]:
                small, big = stake.split("/")
                parts.append(f"({a}small_blind = ? AND {a}big_blind = ?)")
                args += [int(small), int(big)]
            clauses.append("(" + " OR ".join(parts) + ")")
        if filters.get("sources"):
            clauses.append(f"{a}source IN ({','.join('?' * len(filters['sources']))})")
            args += filters["sources"]
        clauses.append(f"{a}status = 'complete'")
        if not filters.get("include_study"):
            clauses.append(f"{a}cards_up = 0")
        return clauses, args

    @staticmethod
    def _span(column, start, end):
        clauses, args = [], []
        if start:
            clauses.append(f"{column} >= ?")
            args.append(start)
        if end:
            clauses.append(f"{column} < ?")
            args.append(end)
        return clauses, args

    def _hand_extra(self, goal, start, end):
        """(clauses, args) for played.stats' `extra`: this goal's hands in the window (stats adds finished, and not-study, itself)."""
        filters = goal["params"].get("filters", {})
        clauses, args = self._filter_sql({**filters, "include_study": True})
        clauses = [c for c in clauses if "status" not in c]            # stats adds those
        span, span_args = self._span("played_at", start, end)
        return clauses + span, args + span_args

    def _hand_rows(self, goal, start, end, columns="id, session_id, played_at, game, result_bb"):
        filters = goal["params"].get("filters", {})
        clauses, args = self._filter_sql(filters)
        span, span_args = self._span("played_at", start, end)
        sql = f"SELECT {columns} FROM hands WHERE " + " AND ".join(clauses + span) + " ORDER BY played_at, session_id, seq, id"
        return self._read(sql, args + span_args)

    # ---- metrics
    def measure(self, goal, period, now: datetime, budget=None) -> dict:
        """The metric over one period: {value, n, unit, basis, detail, digest, pending, warning, thin}. Pure in the stored rows
        (a leak goal may first have to work out Decision maths for hands that have none stored: `pending` counts those still left)."""
        metric = goal["metric"]
        start, end = self._window(goal, period)
        cap = stamp(now)
        if end is not None and end > cap:
            end = None                                           # the period still running: up to now
        spec = METRICS[metric]
        method = getattr(self, "_m_" + metric)
        out = {"value": None, "n": 0, "unit": spec["unit"], "basis": "", "detail": {}, "pending": 0, "warning": None, "thin": False}
        out.update(method(goal, start, end, period, budget if budget is not None else {"left": EVAL_WORK}))
        if out["value"] is not None:
            out["value"] = num(out["value"], 2)
        if metric in ("net_bb", "bb_per_100") and out["n"] < LUCK_BELOW:
            out["warning"] = (f"Results are luck-heavy over small samples: this is {out['n']} hand{'' if out['n'] == 1 else 's'}, under "
                              f"{LUCK_BELOW:,}. Over a sample this small, chance moves the number far more than skill does.")
        out["digest"] = digest({"metric": metric, "value": out["value"], "n": out["n"], "detail": out["detail"]})
        return out

    def _stats(self, goal, start, end):
        include = bool(goal["params"].get("filters", {}).get("include_study"))
        return played.stats(self.history, None, None, include, extra=self._hand_extra(goal, start, end))

    def _stat_value(self, goal, start, end, pick, n_pick, basis):
        st = self._stats(goal, start, end)
        value, n = pick(st), n_pick(st)
        return {"value": value, "n": n, "basis": basis % n if "%" in basis else basis, "thin": n < THIN_BELOW,
                "detail": {"stats_digest": st["digest"], "hands": st["hands"]}}

    def _m_hands(self, goal, start, end, period, budget):
        st = self._stats(goal, start, end)
        return {"value": st["hands"], "n": st["hands"], "basis": "finished hands", "detail": {"stats_digest": st["digest"]}}

    def _m_sessions(self, goal, start, end, period, budget):
        rows = self._hand_rows(goal, start, end, "id, session_id")
        return {"value": len({r["session_id"] for r in rows}), "n": len(rows), "basis": "sessions with a counted hand",
                "detail": {"hands": len(rows)}}

    def _m_minutes(self, goal, start, end, period, budget):
        rows = self._hand_rows(goal, start, end, "id, played_at")
        times = [from_stamp(r["played_at"]) for r in rows]
        total, blocks, first = 0.0, 0, None
        for i, t in enumerate(times):
            if first is None:
                first, blocks = t, blocks + 1
            elif t - times[i - 1] > timedelta(minutes=GAP_MINUTES):
                total += (times[i - 1] - first).total_seconds()
                first, blocks = t, blocks + 1
        if first is not None:
            total += (times[-1] - first).total_seconds()
        return {"value": round(total / 60, 1), "n": len(rows), "basis": f"from {len(rows)} hand timestamps in {blocks} stretch(es) of play",
                "detail": {"hands": len(rows), "stretches": blocks, "gap_minutes": GAP_MINUTES}}

    def _m_games(self, goal, start, end, period, budget):
        rows = self._hand_rows(goal, start, end, "game")
        games = sorted({r["game"] for r in rows})
        if goal["params"].get("new_only"):
            earlier = {r["game"] for r in self._hand_rows(goal, None, start)} if start else set()
            games = [g for g in games if g not in earlier]
        return {"value": len(games), "n": len(rows), "basis": "games with a counted hand" + (", first played in this period" if goal["params"].get("new_only") else ""),
                "detail": {"games": games}}

    def _tournament_rows(self, goal, start, end):
        span, args = self._span("finished", start, end)
        return self._read("SELECT id, hero_place, hero_prize FROM tournaments WHERE " + " AND ".join(["status = 'finished'", "practice = 0"] + span)
                          + " ORDER BY finished, id", args)

    def _m_tournaments(self, goal, start, end, period, budget):
        rows = self._tournament_rows(goal, start, end)
        return {"value": len(rows), "n": len(rows), "basis": "finished tournaments", "detail": {"ids": [r["id"] for r in rows]}}

    def _m_tournament_cashes(self, goal, start, end, period, budget):
        rows = self._tournament_rows(goal, start, end)
        paid = [r["id"] for r in rows if (r["hero_prize"] or 0) > 0]
        return {"value": len(paid), "n": len(rows), "basis": "of %d finished tournaments" % len(rows), "detail": {"ids": paid}}

    def _m_tournament_wins(self, goal, start, end, period, budget):
        rows = self._tournament_rows(goal, start, end)
        won = [r["id"] for r in rows if r["hero_place"] == 1]
        return {"value": len(won), "n": len(rows), "basis": "of %d finished tournaments" % len(rows), "detail": {"ids": won}}

    def _m_net_bb(self, goal, start, end, period, budget):
        return self._stat_value(goal, start, end, lambda s: s["net_bb"], lambda s: s["hands"], "%d hands")

    def _m_bb_per_100(self, goal, start, end, period, budget):
        return self._stat_value(goal, start, end, lambda s: s["bb_per_100"], lambda s: s["hands"], "%d hands")

    def _m_vpip(self, goal, start, end, period, budget):
        return self._stat_value(goal, start, end, lambda s: s["vpip"]["pct"], lambda s: s["vpip"]["hands"], "%d hands where you had a decision before the flop")

    def _m_pfr(self, goal, start, end, period, budget):
        return self._stat_value(goal, start, end, lambda s: s["pfr"]["pct"], lambda s: s["pfr"]["hands"], "%d hands where you had a decision before the flop")

    def _m_three_bet(self, goal, start, end, period, budget):
        return self._stat_value(goal, start, end, lambda s: s["three_bet"]["pct"], lambda s: s["three_bet"]["hands"], "%d chances to 3-bet")

    def _m_aggression(self, goal, start, end, period, budget):
        return self._stat_value(goal, start, end, lambda s: s["aggression"]["factor"],
                                lambda s: s["aggression"]["bets_raises"] + s["aggression"]["calls"], "%d bets, raises and calls after the flop")

    def _m_flag_falls(self, goal, start, end, period, budget):
        st = self._stats(goal, start, end)
        t = st.get("time")
        return {"value": t["flag_falls"] if t else 0, "n": t["decisions"] if t else 0,
                "basis": "%d decisions on a chess clock" % (t["decisions"] if t else 0),
                "detail": {"stats_digest": st["digest"], "timed_hands": t["hands"] if t else 0}}

    def _m_avg_decision_time(self, goal, start, end, period, budget):
        st = self._stats(goal, start, end)
        t = st.get("time")
        n = t["decisions"] if t else 0
        return {"value": t["avg_decision_s"] if t else None, "n": n, "basis": "%d decisions on a chess clock" % n, "thin": n < THIN_BELOW,
                "detail": {"stats_digest": st["digest"], "timed_hands": t["hands"] if t else 0}}

    def _m_fold_to_bet(self, goal, start, end, period, budget):
        return self._stat_value(goal, start, end, lambda s: s["fold_to_bet"]["pct"], lambda s: s["fold_to_bet"]["hands"], "%d times you faced a bet after the flop")

    # leak goals
    def _evaluated(self, rows, budget):
        """Which of the hands have stored Decision maths (working out up to the budget's worth of the missing ones)."""
        have = {r["hand_id"] for r in self._read(
            "SELECT hand_id FROM evaluations WHERE evaluator = ? AND evaluator_version = ? AND params_digest = ?",
            (handmath.EVALUATOR, handmath.EVALUATOR_VERSION, played.params_digest(False)))}
        done, pending = [], []
        for r in rows:
            (done if r["id"] in have else pending).append(r)
        for r in list(pending):
            if budget.get("left", 0) <= 0:
                break
            try:
                played.evaluate_hand(self.history, r["session_id"], r["id"], False)
            except HandError:
                pass
            budget["left"] -= 1
            pending.remove(r)
            done.append(r)
        return done, pending

    def _leak(self, goal, start, end, budget, key):
        filters = goal["params"].get("filters", {})
        clauses, args = self._filter_sql(filters, "h")
        span, span_args = self._span("h.played_at", start, end)
        rows = self._read("SELECT h.id, h.session_id, s.hero FROM hands h JOIN sessions s ON s.id = h.session_id WHERE "
                          + " AND ".join(clauses + span) + " ORDER BY h.played_at, h.id", args + span_args)
        done, pending = self._evaluated(rows, budget)
        by_hero = {}
        for r in done:
            by_hero.setdefault(r["hero"], set()).add((r["session_id"], r["id"]))
        count = opportunities = rated = 0
        by_basis = {b: {"count": 0, "decisions": 0} for b in leaks.BASES}
        for hero, ids in sorted(by_hero.items()):
            block = leaks.report(None, hero, self.history, "played", None, False, bool(filters.get("include_study")), only=ids)["flags"][key]
            count += block["count"]
            opportunities += block["opportunities"]
            rated += block["rated"]
            for b in leaks.BASES:
                by_basis[b]["count"] += block["by_basis"][b]["count"]
                by_basis[b]["decisions"] += block["by_basis"][b]["decisions"]
        value = round(count * 100 / opportunities, 1) if opportunities else None
        noun = "calls" if key == "paid" else "folds facing a bet"
        basis = (f"{opportunities} {noun} in {len(done)} hands, on the numbers; equity basis: "
                 + ", ".join(f"{b} {by_basis[b]['decisions']}" for b in leaks.BASES if by_basis[b]["decisions"])
                 + (f"; {opportunities - rated} without a basis" if opportunities - rated else "")) if opportunities else f"no {noun} counted yet"
        return {"value": value, "n": opportunities, "basis": basis, "pending": len(pending), "thin": opportunities < LEAK_THIN,
                "detail": {"flagged": count, "opportunities": opportunities, "rated": rated, "by_basis": by_basis, "hands": len(done),
                           "evaluator": [handmath.EVALUATOR, handmath.EVALUATOR_VERSION]}}

    def _m_paid_rate(self, goal, start, end, period, budget):
        return self._leak(goal, start, end, budget, "paid")

    def _m_folded_ahead_rate(self, goal, start, end, period, budget):
        return self._leak(goal, start, end, budget, "folded_ahead")

    # drills
    def _drill_rows(self, goal, start, end):
        kind = goal["params"].get("drill_type", "any")
        clauses, args = self._span("answered", start, end)
        if kind != "any":
            clauses.append("type = ?")
            args.append(kind)
        conn = self._conn(create=False)
        if conn is None or self.drills is None:
            if conn is not None:
                conn.close()
            return [], []
        try:
            rows = self.drills._stat_rows(conn, " AND ".join(clauses), args)
            runs = [{"id": r["id"], "created": r["created"], "kind": r["kind"]} for r in conn.execute("SELECT id, created, kind FROM drill_runs")]
        finally:
            conn.close()
        return runs, rows

    def _m_drill_answers(self, goal, start, end, period, budget):
        runs, rows = self._drill_rows(goal, start, end)
        return {"value": len(rows), "n": len(rows), "basis": "drill answers", "detail": {"type": goal["params"].get("drill_type", "any")}}

    def _m_drill_accuracy(self, goal, start, end, period, budget):
        runs, rows = self._drill_rows(goal, start, end)
        st = drills_module.compute_stats(runs, rows)
        acc = None if st["accuracy"] is None else st["accuracy"] * 100
        return {"value": acc, "n": st["n"], "basis": f"{st['n']} answers (correct and mixed count as right)", "thin": st["n"] < 20,
                "detail": {"stats_digest": st["digest"], "type": goal["params"].get("drill_type", "any")}}

    def _m_missed_deck(self, goal, start, end, period, budget):
        if self.drills is None:
            return {"value": 0, "n": 0, "basis": "", "detail": {}}
        kind = goal["params"].get("drill_type", "any")
        types = drills_module.TYPES if kind == "any" else (kind,)
        deck = self.drills.missed(types, until=end)
        return {"value": len(deck), "n": len(deck), "basis": "questions whose latest answer was a miss", "detail": {"type": kind}}

    # events and solves
    def _m_hands_reviewed(self, goal, start, end, period, budget):
        clauses, args = self._filter_sql(goal["params"].get("filters", {}), "h")
        span, span_args = self._span("e.happened", start, end)
        rows = self._read("SELECT DISTINCT e.hand_id FROM hand_events e JOIN hands h ON h.id = e.hand_id WHERE "
                          + " AND ".join(clauses + span) + " ORDER BY e.hand_id", args + span_args)
        return {"value": len(rows), "n": len(rows), "basis": "hands with a recorded review", "detail": {"hands": [r["hand_id"] for r in rows]}}

    def _solved_rows(self, goal, start, end):
        clauses, args = self._filter_sql(goal["params"].get("filters", {}), "h")
        span, span_args = self._span("s.finished", start, end)
        return self._read(
            "SELECT s.hand_ref, MAX(s.finished) AS finished, h.session_id, ss.hero FROM solves s JOIN hands h ON s.hand_ref = h.session_id || '/' || h.id"
            " JOIN sessions ss ON ss.id = h.session_id WHERE s.source = 'played' AND s.kind = 'solve' AND s.status IN ('done', 'stopped')"
            " AND s.exploitability_pct IS NOT NULL AND " + " AND ".join(clauses + span) + " GROUP BY s.hand_ref, h.session_id, ss.hero ORDER BY s.hand_ref",
            args + span_args)

    def _m_hands_solved(self, goal, start, end, period, budget):
        rows = self._solved_rows(goal, start, end)
        return {"value": len(rows), "n": len(rows), "basis": "hands with a finished solve, for assumed ranges",
                "detail": {"hands": [r["hand_ref"] for r in rows]}}

    def _m_ev_given_up(self, goal, start, end, period, budget):
        rows = self._solved_rows(goal, start, end)
        if self.solves is None or not rows:
            return {"value": None, "n": 0, "basis": "no solved hands in this period", "detail": {"hands": len(rows)}}
        bb, decisions, hands = 0.0, 0, 0
        for hero in sorted({r["hero"] for r in rows}):
            got = self.solves.given_up(hero, refs={r["hand_ref"] for r in rows if r["hero"] == hero})
            bb, decisions, hands = bb + got["bb"], decisions + got["decisions"], hands + got["hands"]
        value = round(bb / decisions, 3) if decisions else None
        return {"value": value, "n": decisions, "basis": f"{decisions} decisions in {hands} solved hands, for assumed ranges",
                "thin": decisions < 10, "detail": {"bb": round(bb, 2), "decisions": decisions, "hands": hands}}

    def _m_concepts(self, goal, start, end, period, budget):
        kind = goal["params"].get("concept_kind", "either")
        clauses, args = self._span("happened", start, end)
        if kind != "either":
            clauses.append("kind = ?")
            args.append(kind)
        rows = self._read("SELECT DISTINCT kind, concept FROM concept_events" + (" WHERE " + " AND ".join(clauses) if clauses else "")
                          + " ORDER BY kind, concept", args)
        if kind == "either":
            value = len({r["concept"] for r in rows})
        else:
            value = len(rows)
        return {"value": value, "n": value, "basis": "concepts (by rules digest)", "detail": {"kind": kind}}

    def _m_study_ratio(self, goal, start, end, period, budget):
        hands = self._stats(goal, start, end)["hands"]
        reviewed = self._m_hands_reviewed(goal, start, end, period, budget)["value"]
        answers = self._m_drill_answers({**goal, "params": {"drill_type": "any"}}, start, end, period, budget)["value"]
        value = round((reviewed + answers) * 100 / hands, 2) if hands else None
        return {"value": value, "n": hands, "basis": f"{reviewed} hands reviewed and {answers} drill questions over {hands} hands",
                "thin": hands < THIN_BELOW, "detail": {"hands": hands, "reviewed": reviewed, "drills": answers}}

    def _activity_days(self, goal, start, end):
        """The server-calendar days (first, last as ISO text, either may be None) a period window covers, read on the goal's own dates."""
        zone = zone_of(goal["params"].get("tz", "UTC"))
        first = from_stamp(start).astimezone(zone).date().isoformat() if start else None
        last = (from_stamp(end) - timedelta(seconds=1)).astimezone(zone).date().isoformat() if end else None
        return first, last

    def _m_study_minutes(self, goal, start, end, period, budget):
        first, last = self._activity_days(goal, start, end)
        rows = activity_module.ActivityService(self.history, clock=self.clock).rows(first, last)
        seconds = sum(r["seconds"] for r in rows if activity_module.bucket_of(r["area"], r["tool"]) == "study")
        return {"value": round(seconds / 60, 1), "n": len(rows), "basis": "active minutes in study (activity table)",
                "detail": {"seconds": seconds, "first": first, "last": last}}

    def _m_active_days(self, goal, start, end, period, budget):
        first, last = self._activity_days(goal, start, end)
        days = hud_module.HudService(self.history, clock=self.clock).active_days(first, last)
        return {"value": len(days), "n": len(days), "basis": "days with 10 minutes active or 20 hands",
                "detail": {"days": days, "first": first, "last": last}}

    # ---- judging
    @staticmethod
    def judge(goal, m) -> str:
        """met, missed or nodata for one measurement of a closed (or running) period."""
        spec = METRICS[goal["metric"]]
        value = m["value"]
        if value is None:
            return "nodata"
        minimum = goal["params"].get("min_sample")
        if minimum and m["n"] < minimum:
            return "nodata"
        high = goal["params"].get("target_high")
        if goal["direction"] == "at_least":
            ok = value >= goal["target"] and (high is None or value <= high)
        else:
            ok = value <= goal["target"]
        return "met" if ok else "missed"

    # ---- check-ins
    def _checkins(self, goal, with_superseded=False):
        rows = self._read("SELECT * FROM goal_checkins WHERE goal_id = ?" + ("" if with_superseded else " AND superseded = 0")
                          + " ORDER BY period_start, rev", (goal["id"],))
        return rows

    def _closed_state(self, goal, period, now, budget, status):
        """One closed period as a check-in row, or None when it cannot be worked out yet (Decision maths still pending)."""
        if status == "paused":
            return {"state": "paused", "value": None, "met": 0, "digest": digest({"paused": period["key"]}), "detail": {}, "pending": 0}
        m = self.measure(goal, period, now, budget)
        if m["pending"]:
            return None
        state = self.judge(goal, m)
        return {"state": state, "value": m["value"], "met": int(state == "met"), "digest": m["digest"],
                "detail": {"n": m["n"], "basis": m["basis"], **m["detail"]}, "pending": 0}

    def sync_goal(self, goal, budget=None) -> dict:
        """Freeze every closed period that has no check-in yet. Returns how many were written and how many wait on Decision maths."""
        if goal["status"] in ("archived", "done"):
            return {"written": 0, "pending": 0}
        now = self.now()
        budget = budget if budget is not None else {"left": EVAL_WORK}
        have = {c["period_start"] for c in self._checkins(goal)}
        written, waiting = [], 0
        for period in self.periods(goal, now):
            if not period["closed"] or period["key"] in have:
                continue
            row = self._closed_state(goal, period, now, budget, goal["status"])
            if row is None:
                waiting += 1
                continue
            written.append((period, row))
        done = False
        if goal["period"] in ("total", "by_date") and not written:
            period = self.periods(goal, now)[0]
            if not period["closed"] and goal["direction"] == "at_least" and goal["status"] == "active":
                m = self.measure(goal, period, now, budget)
                if m["pending"]:
                    waiting += 1
                elif self.judge(goal, m) == "met" and period["key"] not in have:
                    written.append((period, {"state": "met", "value": m["value"], "met": 1, "digest": m["digest"],
                                             "detail": {"n": m["n"], "basis": m["basis"], **m["detail"]}, "pending": 0}))
        if written:
            stamp_now = stamp(now)

            def work(conn):
                for period, row in written:
                    conn.execute("INSERT OR IGNORE INTO goal_checkins (goal_id, period_start, rev, period_end, state, value, met, computed_at,"
                                 " stats_digest, superseded, detail_json) VALUES (?,?,1,?,?,?,?,?,?,0,?)",
                                 (goal["id"], period["key"], period["last"] or period["first"], row["state"], row["value"], row["met"],
                                  stamp_now, row["digest"], canonical(row["detail"])))
                if goal["period"] in ("total", "by_date") and goal["status"] == "active":
                    conn.execute("UPDATE goals SET status = 'done' WHERE id = ? AND status = 'active'", (goal["id"],))
            self._write(work)
        return {"written": len(written), "pending": waiting}

    def sync(self, data=None) -> dict:
        written, pending = 0, 0
        budget = {"left": EVAL_WORK}
        for goal in self.all():
            got = self.sync_goal(goal, budget)
            written += got["written"]
            pending += got["pending"]
        return {"written": written, "pending": pending}

    def recalculate(self, data) -> dict:
        """Recompute every closed period of the goal from the stored rows now. The rows replaced are kept, marked superseded."""
        goal = self.get(data.get("id"))
        now = self.now()
        budget = {"left": 10 ** 6}
        existing = {}
        for c in self._checkins(goal):
            existing[c["period_start"]] = c
        fresh, same, pauses = [], 0, 0
        for period in self.periods(goal, now):
            if not period["closed"]:
                continue
            old = existing.get(period["key"])
            if old is not None and old["state"] == "paused":
                pauses += 1                       # nothing to recompute: the goal was not being measured
                continue
            row = self._closed_state(goal, period, now, budget, "active")
            if old is not None and old["stats_digest"] == row["digest"] and old["state"] == row["state"]:
                same += 1
                continue
            fresh.append((period, row, old))
        stamp_now = stamp(now)

        def work(conn):
            for period, row, old in fresh:
                rev = 1
                if old is not None:
                    conn.execute("UPDATE goal_checkins SET superseded = 1 WHERE goal_id = ? AND period_start = ? AND rev = ?",
                                 (goal["id"], period["key"], old["rev"]))
                    rev = old["rev"] + 1
                conn.execute("INSERT INTO goal_checkins (goal_id, period_start, rev, period_end, state, value, met, computed_at,"
                             " stats_digest, superseded, detail_json) VALUES (?,?,?,?,?,?,?,?,?,0,?)",
                             (goal["id"], period["key"], rev, period["last"] or period["first"], row["state"], row["value"], row["met"],
                              stamp_now, row["digest"], canonical(row["detail"])))
        self._write(work)
        changed = [{"period": p["key"], "was": None if o is None else {"state": o["state"], "value": o["value"]},
                    "now": {"state": r["state"], "value": r["value"]}} for p, r, o in fresh if o is not None]
        return {"goal": self.view(self.get(goal["id"])), "recomputed": len(fresh), "unchanged": same, "paused_kept": pauses,
                "changed": changed, "superseded_kept": True}

    # ---- views
    @staticmethod
    def _history_rows(goal, periods, checkins, measured):
        """Closed periods oldest first: the frozen check-in when there is one, else what the rows give now (marked not frozen)."""
        out = []
        by = {c["period_start"]: c for c in checkins}
        for p in periods:
            if not p["closed"]:
                continue
            c = by.get(p["key"])
            if c is not None:
                out.append({"period_start": p["first"], "period_end": p["last"], "state": c["state"], "value": c["value"], "frozen": True,
                            "computed_at": c["computed_at"], "rev": c["rev"]})
            elif p["key"] in measured:
                row = measured[p["key"]]
                out.append({"period_start": p["first"], "period_end": p["last"], "state": row["state"], "value": row["value"], "frozen": False,
                            "computed_at": None, "rev": 0})
        return out

    @staticmethod
    def streaks(rows, current_met=False) -> dict:
        """Consecutive met periods. A missed period ends the streak; paused and no-data periods are skipped. `current_met` adds the
        period still running when it is already met."""
        run = best = 0
        for r in rows:
            if r["state"] == "met":
                run += 1
                best = max(best, run)
            elif r["state"] == "missed":
                run = 0
        current = run + (1 if current_met else 0)
        return {"current": current, "best": max(best, current), "met": sum(r["state"] == "met" for r in rows),
                "missed": sum(r["state"] == "missed" for r in rows), "skipped": sum(r["state"] in ("paused", "nodata") for r in rows),
                "rule": STREAK_RULE}

    def definition(self, goal) -> dict:
        spec = METRICS[goal["metric"]]
        p, f = goal["params"], goal["params"].get("filters", {})
        names = {k: v.name for k, v in hands_module.VARIANTS.items()}
        parts = []
        if f.get("games"):
            parts.append("games: " + ", ".join(names.get(g, g) for g in f["games"]))
        if f.get("table_sizes"):
            parts.append("table sizes: " + ", ".join(str(n) for n in f["table_sizes"]))
        if f.get("stakes"):
            parts.append("stakes: " + ", ".join(f["stakes"]))
        if f.get("sources"):
            parts.append("from: " + ", ".join(f["sources"]))
        if f.get("date_from") or f.get("date_to"):
            parts.append("dates: " + (f.get("date_from") or "the start") + " to " + (f.get("date_to") or "now"))
        if "drill_type" in p and p["drill_type"] != "any":
            parts.append("drill type: " + p["drill_type"])
        if p.get("concept_kind") and p["concept_kind"] != "either":
            parts.append("concepts " + p["concept_kind"])
        if p.get("min_sample"):
            parts.append(f"counts only with at least {p['min_sample']} in the sample")
        applies = spec["filters"]
        if "include_study" in applies:
            parts.append("study (cards-up) hands " + ("included" if f.get("include_study") else "excluded"))
        parts.append("unfinished hands never count")
        zone = zone_of(p.get("tz", "UTC"))
        since = from_stamp(goal["created"]).astimezone(zone).date().isoformat()
        period = {"day": "each day", "week": "each week (starting " + p.get("week_start", "monday").capitalize() + ")",
                  "month": "each calendar month", "total": f"in total since {f.get('date_from') or since}, with no deadline",
                  "by_date": f"from {f.get('date_from') or since} by {goal['due']}"}[goal["period"]]
        if goal["period"] in ("day", "week", "month"):
            parts.append("the first period counts from its start, including hands played before the goal was made")
        high = p.get("target_high")
        target = (f"at least {num(goal['target'])} and at most {num(high)}" if high is not None
                  else f"{'at least' if goal['direction'] == 'at_least' else 'at most'} {num(goal['target'])}") + f" {spec['unit']}"
        return {"metric": spec["definition"], "target": f"{spec['label']}: {target}, measured {period}.", "filters": "; ".join(parts),
                "time_zone": p.get("tz", "UTC"), "rules": [PAUSE_RULE, NODATA_RULE, STREAK_RULE], "honest": HONEST}

    def _pace(self, goal, spec, m, period, now: datetime) -> dict | None:
        if spec["kind"] != "count" or goal["direction"] != "at_least" or goal["period"] == "total":
            return None
        if m["value"] is None:
            return None
        zone = zone_of(goal["params"].get("tz", "UTC"))
        today = now.astimezone(zone).date()
        last = parse_day(period["last"])
        remaining = goal["target"] - m["value"]
        unit = spec["unit"]
        if remaining <= 0:
            return {"state": "met", "text": f"Met: {num(m['value'])} of {num(goal['target'])} {unit}."}
        start, end = from_stamp(period["start"]), from_stamp(period["end"])
        elapsed = min(1.0, max(0.0, (now - start).total_seconds() / (end - start).total_seconds()))
        expected = goal["target"] * elapsed
        need = math.ceil(remaining - 1e-9)
        label = next_day_label(goal["period"], last, today)
        days_left = max(1, (last - today).days + 1)
        if m["value"] + 1e-9 >= expected:
            return {"state": "on_pace", "text": f"On pace: {num(m['value'])} so far, about {num(expected, 1)} expected by now. {need} more by {label}.",
                    "expected": num(expected, 1), "need": need}
        per_day = f" (about {math.ceil(need / days_left)} a day)" if days_left > 1 else ""
        return {"state": "behind", "text": f"Behind: need {need} more {unit} by {label}{per_day}.", "expected": num(expected, 1), "need": need}

    def view(self, goal, now=None, budget=None, full=True) -> dict:
        """One goal with its current period, pace, history and streaks. Reads only: frozen check-ins are used where they exist,
        and closed periods without one are measured now and marked not frozen (`sync` writes them)."""
        now = now or self.now()
        spec = METRICS[goal["metric"]]
        budget = budget if budget is not None else {"left": EVAL_WORK}
        periods = self.periods(goal, now)
        checkins = self._checkins(goal)
        frozen = {c["period_start"] for c in checkins}
        closed = [p for p in periods if p["closed"]]
        measured = {}
        if goal["status"] in ("active", "paused", "done") and full:
            for p in closed[-MEASURE_LIMIT:]:
                if p["key"] in frozen:
                    continue
                if goal["status"] == "paused":
                    measured[p["key"]] = {"state": "paused", "value": None}
                    continue
                m = self.measure(goal, p, now, budget)
                if not m["pending"]:
                    measured[p["key"]] = {"state": self.judge(goal, m), "value": m["value"]}
        history = self._history_rows(goal, periods, checkins, measured)
        running = next((p for p in reversed(periods) if not p["closed"]), None)
        if running is None and periods:
            running = periods[-1]                    # a period that has ended and is the last one (a by-date goal after its date)
        current = None
        if running is not None:
            m = self.measure(goal, running, now, budget)
            state = self.judge(goal, m)
            current = self._current(goal, spec, m, state, running, now)
        out = {"id": goal["id"], "title": goal["title"], "metric": goal["metric"], "metric_label": spec["label"], "unit": spec["unit"],
               "kind": spec["kind"], "group": spec["group"], "target": goal["target"], "target_high": goal["params"].get("target_high"),
               "direction": goal["direction"], "period": goal["period"], "due": goal["due"], "status": goal["status"], "notes": goal["notes"],
               "created": goal["created"], "params": goal["params"], "current": current,
               "tz": goal["params"].get("tz", "UTC"), "week_start": goal["params"].get("week_start", "monday"),
               "history": history[-HISTORY_SHOWN:], "history_total": len(history),
               "streak": self.streaks(history, bool(current and current["met"] and goal["period"] in ("day", "week", "month"))),
               "definition": self.definition(goal)}
        return out

    def _current(self, goal, spec, m, state, period, now):
        target, high = goal["target"], goal["params"].get("target_high")
        value = m["value"]
        if state == "missed" and not period["closed"]:
            state = "open"                                   # the period is still running: not decided yet
        if value is None:
            progress = 0.0
        elif goal["direction"] == "at_least":
            top = high if high is not None else target
            progress = 1.0 if target <= 0 and value >= target else max(0.0, min(1.0, value / top)) if top > 0 else 0.0
        else:
            progress = max(0.0, min(1.0, value / target)) if target > 0 else (0.0 if value <= 0 else 1.0)
        pace = self._pace(goal, spec, m, period, now) if period["end"] else None
        if state == "nodata":
            minimum = goal["params"].get("min_sample")
            if value is not None and minimum and m["n"] < minimum:
                label = f"Needs {minimum - m['n']} more in the sample before it can be met ({m['n']} of {minimum} so far)."
            else:
                label = "No data yet in this period: nothing to measure."
            on_track = None
        elif pace is not None:
            on_track = pace["state"] in ("met", "on_pace")
            label = pace["text"]
        elif state == "met":
            on_track = True
            label = "Within the target right now." if goal["direction"] == "at_most" or high is not None else "Target reached."
        else:
            on_track = False
            label = "Outside the target right now."
            if high is not None and value is not None and value > high:
                label = "Above the upper limit right now."
            elif high is not None and value is not None:
                label = "Below the range right now."
        if period["end"] and value is not None and spec["kind"] in ("rate", "level", "result") and goal["period"] not in ("total",) and state != "nodata":
            label += " Measured over the period so far; it can still move."
        return {"period_start": period["first"], "period_end": period["last"], "value": value, "n": m["n"], "unit": spec["unit"],
                "met": state == "met", "state": state, "progress": round(progress, 4), "on_track": on_track, "pace": pace, "text": label,
                "basis": m["basis"], "warning": m["warning"], "thin": m["thin"], "pending": m["pending"],
                "closed": period["closed"], "ends": period["end"], "stats_digest": m["digest"]}

    # ---- listing, summary
    def list(self, data=None) -> dict:
        data = data or {}
        archived = data.get("archived") is True
        tz = data.get("tz")
        if tz is not None:
            zone_of(tz)
        now = self.now()
        budget = {"left": EVAL_WORK}
        goals = []
        for g in self.all(archived):
            if archived and g["status"] != "archived":
                continue
            view = self.view(g, now, budget)
            view["tz_mismatch"] = bool(tz and tz != view["tz"])
            goals.append(view)
        pending = sum((g["current"] or {}).get("pending", 0) for g in goals)
        return {"goals": goals, "items": self._items(goals), "summary": self._tally(goals), "pending": pending, "settings": self.settings(), "honest": HONEST,
                "browser_tz": tz, "now": stamp(now)}

    @staticmethod
    def _items(goals) -> list:
        items = []
        for g in goals:
            if g["status"] != "active" or not g["current"]:
                continue
            c = g["current"]
            items.append({"id": g["id"], "title": g["title"], "value": c["value"], "target": g["target"], "unit": g["unit"], "progress": c["progress"],
                          "on_track": c["on_track"], "text": c["text"], "state": c["state"], "period": g["period"],
                          "pace": (c["pace"] or {}).get("state")})
        return items

    @staticmethod
    def _tally(goals) -> dict:
        live = [g for g in goals if g["status"] == "active" and g["current"]]
        on = [g for g in live if g["current"]["on_track"]]
        return {"active": len(live), "on_track": len(on), "paused": sum(g["status"] == "paused" for g in goals),
                "met": sum(1 for g in live if g["current"]["met"])}

    def summary(self, data=None) -> dict:
        """A short form for the top bar and the Play tab: the counts and one line for each active goal."""
        out = self.list(data)
        items = out["items"]
        return {"summary": out["summary"], "items": items, "pending": out["pending"], "now": out["now"]}

    # ---- the data behind a goal
    def data(self, data) -> dict:
        """The rows a goal counts, for the period asked (the running one by default): its hands, drill answers, solves or events."""
        goal = self.get(data.get("id"))
        now = self.now()
        periods = self.periods(goal, now)
        key = data.get("period_start")
        if key is not None and (type(key) is not str):
            raise ValueError("period_start must be text")
        period = next((p for p in periods if p["first"] == key or p["key"] == key), None) if key else \
            next((p for p in reversed(periods) if not p["closed"]), periods[-1])
        if period is None:
            raise ValueError("That period is not one of this goal's periods")
        start, end = self._window(goal, period)
        metric = goal["metric"]
        filters = goal["params"].get("filters", {})
        out = {"goal": goal["id"], "title": goal["title"], "metric": metric, "period_start": period["first"], "period_end": period["last"],
               "limit": DATA_LIMIT, "kind": "hands", "rows": [], "total": 0, "note": "", "open": None}
        if metric in ("hands", "sessions", "minutes", "games", "net_bb", "bb_per_100", "vpip", "pfr", "three_bet", "aggression", "fold_to_bet",
                      "paid_rate", "folded_ahead_rate", "study_ratio", "flag_falls", "avg_decision_time"):
            rows = self._hand_rows(goal, start, end, "id, session_id, seq, played_at, game, hero_cards, result_bb, players, small_blind, big_blind")
            out.update(kind="hands", total=len(rows), rows=self._hand_view(rows[-DATA_LIMIT:][::-1]))
            if metric in ("paid_rate", "folded_ahead_rate"):
                out["open"] = "leaks"
                out["note"] = "The leak finder (Hands tab, Leak finder, source: Played) shows the same decisions with their pot odds and equity."
            if metric in ("vpip", "pfr", "three_bet", "aggression", "fold_to_bet"):
                out["note"] = "Board games only: hands of other games are in the list but not in the rate."
        elif metric == "hands_reviewed":
            clauses, args = self._filter_sql(filters, "h")
            span, span_args = self._span("e.happened", start, end)
            rows = self._read("SELECT h.id, h.session_id, h.seq, h.played_at, h.game, h.hero_cards, h.result_bb, h.players, h.small_blind, h.big_blind,"
                              " MAX(e.happened) AS reviewed FROM hand_events e JOIN hands h ON h.id = e.hand_id WHERE " + " AND ".join(clauses + span)
                              + " GROUP BY h.id, h.session_id, h.seq, h.played_at, h.game, h.hero_cards, h.result_bb, h.players, h.small_blind, h.big_blind"
                              " ORDER BY MAX(e.happened) DESC, h.id", args + span_args)
            out.update(kind="hands", total=len(rows), rows=self._hand_view(rows[:DATA_LIMIT]))
        elif metric in ("drill_answers", "drill_accuracy"):
            runs, rows = self._drill_rows(goal, start, end)
            out.update(kind="drills", total=len(rows), open="drills", rows=[
                {"run": r["run"], "n": r["n"], "answered": r["answered"], "type": r["type"], "grade": r["grade"], "hand": r["question"].get("hand", ""),
                 "spot": r["question"].get("spot", ""), "ev_given_up_bb": r["ev"]} for r in sorted(rows, key=lambda r: (r["answered"], r["run"], r["n"]), reverse=True)[:DATA_LIMIT]])
        elif metric == "missed_deck":
            kind = goal["params"].get("drill_type", "any")
            deck = self.drills.missed(drills_module.TYPES if kind == "any" else (kind,), until=end) if self.drills else []
            out.update(kind="deck", total=len(deck), open="drills", rows=[{"type": q.get("type"), "hand": q.get("hand", ""), "spot": q.get("spot", "")}
                                                                         for q in deck[:DATA_LIMIT]])
        elif metric in ("hands_solved", "ev_given_up"):
            rows = self._solved_rows(goal, start, end)
            out.update(kind="solves", total=len(rows), open="solved", rows=[{"hand": r["hand_ref"], "session": r["session_id"], "finished": r["finished"]}
                                                                           for r in rows[:DATA_LIMIT]])
        elif metric in ("study_minutes", "active_days"):
            first, last = self._activity_days(goal, start, end)
            table = hud_module.HudService(self.history, clock=self.clock).day_table(first, last)
            days = sorted(table, reverse=True)
            out.update(kind="days", total=len(days), open="hud", rows=[
                {"day": d, "study_seconds": table[d]["study"], "active_seconds": table[d]["seconds"], "hands": table[d]["hands"],
                 "active": hud_module.is_active_day(table[d]["seconds"], table[d]["hands"])} for d in days[:DATA_LIMIT]])
        elif metric == "concepts":
            clauses, args = self._span("happened", start, end)
            if goal["params"].get("concept_kind", "either") != "either":
                clauses.append("kind = ?")
                args.append(goal["params"]["concept_kind"])
            rows = self._read("SELECT kind, concept, MAX(happened) AS happened FROM concept_events" + (" WHERE " + " AND ".join(clauses) if clauses else "")
                              + " GROUP BY kind, concept ORDER BY MAX(happened) DESC", args)
            out.update(kind="concepts", total=len(rows), open="design", rows=rows[:DATA_LIMIT])
        return out

    @staticmethod
    def _hand_view(rows):
        return [{"session": r["session_id"], "id": r["id"], "n": r["seq"], "played_at": r["played_at"], "game": r["game"],
                 "game_name": played._game_name(r["game"]), "hero_cards": [r["hero_cards"][i:i + 2] for i in range(0, len(r["hero_cards"]), 2)],
                 "net_bb": r["result_bb"], "players": r["players"], "stakes": f"{r['small_blind']}/{r['big_blind']}",
                 **({"reviewed": r["reviewed"]} if "reviewed" in r else {})} for r in rows]

    # ---- the catalog the page builds its forms from
    def catalog(self, data=None) -> dict:
        stakes = self._read("SELECT DISTINCT small_blind, big_blind FROM hands ORDER BY big_blind, small_blind")
        sizes = self._read("SELECT DISTINCT players FROM hands ORDER BY players")
        games = [{"key": k, "name": v.name} for k, v in hands_module.VARIANTS.items() if not getattr(v, "research", "")]
        metrics = [{"key": k, "label": v["label"], "unit": v["unit"], "group": v["group"], "kind": v["kind"], "filters": list(v["filters"]),
                    "direction": v["direction"], "needs": list(v.get("needs", ())), "definition": v["definition"]} for k, v in METRICS.items()]
        return {"metrics": metrics, "templates": TEMPLATES, "games": games, "stakes": [f"{r['small_blind']}/{r['big_blind']}" for r in stakes],
                "table_sizes": [r["players"] for r in sizes], "sources": list(SOURCES), "periods": list(PERIODS), "drill_types": list(drills_module.TYPES),
                "settings": self.settings(), "honest": HONEST, "rules": [PAUSE_RULE, NODATA_RULE, STREAK_RULE]}

    # ---- events
    def event(self, data) -> dict:
        """A hand was reviewed: its viewer was stepped to the end (the page says so once per opening)."""
        kind = data.get("kind", "viewed-to-end")
        if kind not in EVENT_KINDS:
            raise ValueError("kind must be viewed-to-end or annotation")
        sid, hid = self.history._sid(data.get("session")), self.history._hid(data.get("id"))
        when = stamp(self.now())

        def work(conn):
            if not conn.execute("SELECT 1 FROM hands WHERE id = ? AND session_id = ? AND status = 'complete'", (hid, sid)).fetchone():
                raise ValueError("Unknown hand")
            conn.execute("INSERT OR IGNORE INTO hand_events (hand_id, kind, happened) VALUES (?,?,?)", (hid, kind, when))
        self._write(work)
        return {"recorded": True}

    # ---- weekly review and suggestions
    def review(self, data=None) -> dict:
        """The last finished week: goals met and missed, the biggest movers, and up to three goals suggested by rule from the data."""
        data = data or {}
        now = self.now()
        settings = self.settings()
        tz = data.get("tz")
        zone = zone_of(tz) if tz else zone_of("UTC")
        start, end = period_dates("week", now.astimezone(zone).date() - timedelta(days=7), settings["week_start"])
        met, missed, rows, movers = [], [], [], []
        budget = {"left": EVAL_WORK}
        for goal in self.all():
            if goal["status"] not in ("active", "paused"):
                continue
            view = self.view(goal, now, budget)
            week = [h for h in view["history"] if start.isoformat() <= h["period_end"] <= end.isoformat() and h["state"] in ("met", "missed")]
            if week:
                good = sum(h["state"] == "met" for h in week)
                row = {"id": goal["id"], "title": goal["title"], "met": good, "missed": len(week) - good, "periods": len(week), "period": goal["period"]}
                rows.append(row)
                (met if good == len(week) else missed).append(row)
            usable = [h for h in view["history"] if h["state"] in ("met", "missed") and h["value"] is not None]
            if len(usable) >= 2 and view["kind"] != "level":
                last, before = usable[-1], usable[-2]
                delta = last["value"] - before["value"]
                if delta:
                    toward = (delta > 0) == (goal["direction"] == "at_least")
                    movers.append({"id": goal["id"], "title": goal["title"], "unit": view["unit"], "was": before["value"], "now": last["value"],
                                   "delta": num(delta), "toward_target": toward, "size": abs(delta) / max(abs(goal["target"]), 1e-9)})
        movers.sort(key=lambda m: (-m["size"], m["id"]))
        for m in movers:
            m.pop("size")
        return {"week": {"start": start.isoformat(), "end": end.isoformat()}, "met": met, "missed": missed, "goals": rows, "movers": movers[:3],
                "suggestions": self.suggestions(), "pending": budget["left"] <= 0, "honest": HONEST}

    def suggestions(self) -> "list[dict]":
        """Up to three goals, each from a written rule applied to the person's own data. The rule is shown with the suggestion."""
        existing = {(g["metric"], canonical(g["params"].get("filters", {})), g["params"].get("drill_type")) for g in self.all()
                    if g["status"] in ("active", "paused")}
        now = self.now()
        out = []

        def offer(rule, reason, goal):
            marker = (goal["metric"], canonical(goal.get("filters", {})), goal.get("drill_type"))
            if marker not in existing and len(out) < 3:
                out.append({"rule": rule, "reason": reason, "goal": goal, "title": goal.get("title", METRICS[goal["metric"]]["label"])})
                existing.add(marker)

        # 1: the highest leak bucket with at least 20 decisions, from the Decision maths already stored
        stored = {r["hand_id"] for r in self._read("SELECT hand_id FROM evaluations WHERE evaluator = ? AND evaluator_version = ? AND params_digest = ?",
                                                    (handmath.EVALUATOR, handmath.EVALUATOR_VERSION, played.params_digest(False)))}
        hands = self._read("SELECT h.id, h.session_id, s.hero FROM hands h JOIN sessions s ON s.id = h.session_id WHERE h.status = 'complete' AND h.cards_up = 0")
        by_hero = {}
        for r in hands:
            if r["id"] in stored:
                by_hero.setdefault(r["hero"], set()).add((r["session_id"], r["id"]))
        best = None
        for hero, ids in sorted(by_hero.items()):
            report = leaks.report(None, hero, self.history, "played", None, False, False, only=ids)
            for dimension in ("street", "position", "bet_size", "stack_depth"):
                for b in report["breakdowns"][dimension]:
                    for flag, count, rate, key in (("paid", b["calls"], b["paid_rate"], "paid_rate"), ("folded_ahead", b["folds"], b["ahead_rate"], "folded_ahead_rate")):
                        if count >= LEAK_THIN and rate is not None and rate >= 25 and (best is None or rate > best[0]):
                            overall = report["flags"][flag]
                            best = (rate, key, dimension, b["label"], count, overall["rate"] or rate)
        if best:
            rate, key, dimension, label, count, overall = best
            target = max(10, 5 * int(overall // 5) - 5)
            what = "paid too much" if key == "paid_rate" else "folded with the odds"
            offer(f"The highest leak bucket with at least {LEAK_THIN} decisions and a rate of at least 25%.",
                  f"Your '{what}' rate is highest {dimension.replace('_', ' ')}-wise at '{label}': {rate}% of {count} decisions, on the numbers. "
                  f"Overall it is {overall}%.", {"metric": key, "target": target, "direction": "at_most", "period": "month"})
        # 2: a drill type under 70%
        if self.drills is not None:
            _, rows = self._drill_rows({"params": {"drill_type": "any"}}, None, None)
            for kind in drills_module.TYPES:
                items = [r for r in rows if r["type"] == kind]
                hits = sum(1 for r in items if r["grade"] in drills_module.HITS)
                if len(items) >= 10 and hits * 100 < 70 * len(items):
                    offer("A drill type with at least 10 answers and an accuracy under 70%.",
                          f"Your {kind} drill accuracy is {round(hits * 100 / len(items))}% over {len(items)} answers.",
                          {"metric": "drill_accuracy", "target": 80, "direction": "at_least", "period": "total", "drill_type": kind,
                           "min_sample": 25, "title": f"{kind.capitalize()} drills at 80% over 25 questions"})
                    break
        # 3: games never played
        played_games = {r["game"] for r in self._read("SELECT DISTINCT game FROM hands WHERE status = 'complete'")}
        unplayed = [v.name for k, v in hands_module.VARIANTS.items() if not getattr(v, "research", "") and k not in played_games]
        if unplayed and played_games:
            n = min(3, len(unplayed))
            offer("A shipped game with no played hands.", f"{len(unplayed)} games have no hands of yours yet, for example {unplayed[0]}.",
                  {"metric": "games", "target": n, "direction": "at_least", "period": "month", "new_only": True,
                   "title": f"Try {n} new game{'s' if n != 1 else ''} this month"})
        # 4: hands played but none reviewed this past week
        week_ago = stamp(now - timedelta(days=7))
        recent = self._scalar("SELECT COUNT(*) AS n FROM hands WHERE status = 'complete' AND cards_up = 0 AND played_at >= ?", (week_ago,))
        reviewed = self._scalar("SELECT COUNT(DISTINCT hand_id) AS n FROM hand_events WHERE happened >= ?", (week_ago,))
        if recent >= 20 and reviewed == 0:
            offer("At least 20 hands played in the last 7 days and none reviewed.", f"You played {recent} hands in the last 7 days and reviewed none.",
                  {"metric": "hands_reviewed", "target": min(10, max(3, recent // 10)), "direction": "at_least", "period": "week",
                   "title": f"Review {min(10, max(3, recent // 10))} hands a week"})
        # 5: plenty played, nothing solved
        total = self._scalar("SELECT COUNT(*) AS n FROM hands WHERE status = 'complete' AND cards_up = 0")
        solved = self._scalar("SELECT COUNT(*) AS n FROM solves WHERE source = 'played' AND kind = 'solve'")
        if total >= 50 and solved == 0:
            offer("At least 50 hands played and no hand ever solved.", f"You have {total} played hands and have not solved one.",
                  {"metric": "hands_solved", "target": 1, "direction": "at_least", "period": "week", "title": "Solve one hand a week"})
        return out

    # ---- routes
    def handle(self, route, data):
        data = data if isinstance(data, dict) else {}
        name = route[len("/api/goals/"):] if route.startswith("/api/goals/") else route
        table = {"catalog": self.catalog, "list": self.list, "summary": self.summary, "create": self.create, "update": self.update,
                 "delete": self.delete, "data": self.data, "sync": self.sync, "recalculate": self.recalculate, "review": self.review,
                 "settings": self.settings, "event": self.event}
        if name not in table:
            raise ValueError("Unknown operation")
        return table[name](data)


def record_concept(history, kind, rules_digest):
    """A concept was tested (simulated) or submitted: remembered for the concepts metric. Never raises (a goal must not break the Design tab)."""
    if kind not in CONCEPT_KINDS or type(rules_digest) is not str or not rules_digest or len(rules_digest) > 80 or history is None:
        return False
    try:
        with history.lock:
            conn = history.connect()
            try:
                conn.execute("INSERT OR IGNORE INTO concept_events (kind, concept, happened) VALUES (?,?,?)", (kind, rules_digest, history._stamp()))
            finally:
                conn.close()
        return True
    except (sqlite3.Error, OSError):
        return False
