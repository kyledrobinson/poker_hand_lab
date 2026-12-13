"""My HUD (docs/HUD_SPEC.md, stage B): every number is a pure function of rows already stored in played.db, for a range of days, with a
digest like the session statistics. It reuses what exists: `played.stats` (hands, showdowns, the Hold'em tracker rates, their
definitions), `played.by_game` (a result in a game's own unit), `tourney.history_stats`, `drills.compute_stats` and the activity table.

Units are never added across games: a result is in big blinds for no-limit and pot-limit games and in big bets for fixed-limit games, and a
tournament hand's chips are not a result at all (the tournament rows say how the event went, in play chips). Days are the server's calendar
days, the same ones the activity table uses.
"""
import hashlib
import math
import re
from datetime import date, datetime, time, timedelta, timezone

from . import activity as act
from . import drills as drills_module
from . import hands as hands_module
from . import interest, played, tourney

RANGES = ("today", "7d", "30d", "all", "custom")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
MIN_TRACKER_HANDS = 100
ACTIVE_DAY_SECONDS, ACTIVE_DAY_HANDS = 600, 20
CALENDAR_WEEKS = 26
DATA_LIMIT = 100
MAX_SPAN_DAYS = 3660
STREAK_RULE = ("An active day is a day with at least 10 minutes of active time or at least 20 hands. A streak is consecutive active days. "
               "The current streak counts back from today, or from yesterday while today is not active yet, so a day is never lost before it ends.")
HAND_RULE = ("Hands counted: finished hands played on the Play tab (cash tables, mixed-game rotations and tournaments), in Hands-tab practice and at "
             "Design tables. Hands played with the cards up (study mode), unfinished hands and imported hand histories are left out and counted apart. "
             "Practice and Design hands are counted in their own columns and in the sum; tournament chips are not a result, so net results leave "
             "tournament hands out.")
COUNTED = "status = 'complete' AND cards_up = 0 AND source != 'import'"
CASH = "source = 'play' AND tournament_id IS NULL AND rotation_id IS NULL"
CATEGORY_SQL = ("CASE WHEN tournament_id IS NOT NULL THEN 'tournament' WHEN rotation_id IS NOT NULL THEN 'mixed' "
                "WHEN source = 'play' THEN 'cash' WHEN source = 'practice' THEN 'practice' ELSE 'design' END")
CATEGORIES = ("cash", "mixed", "tournament", "practice", "design")
TRACKER_GAMES = ("nlhe", "lhe")
TRACKER_STATS = (            # key in played.stats, label, definition name in played.DEFINITIONS
    ("vpip", "VPIP", "VPIP"), ("pfr", "Preflop raise", "Preflop raise (PFR)"), ("three_bet", "3-bet", "3-bet"),
    ("went_to_showdown", "Went to showdown (of all hands)", "Went to showdown"),
    ("won_showdown", "Won at showdown (net win)", "Won at showdown"), ("aggression", "Aggression factor", "Aggression by street"))
LEFT_OUT = [
    "Biggest pot: the stored actions give a bet or raise as the total for the street, not the chips added, and say nothing of an uncalled "
    "bet handed back, so a pot size cannot be read from them exactly. Biggest win and biggest loss (exact) are shown instead.",
    "Went to showdown as a share of flops seen, and won-any-part-of-the-pot at showdown: the first needs the flop to have been seen (not "
    "stored per hand, and not added to the shared statistics), the second needs to know which pot a chop or a side pot paid, and only the "
    "net result is stored. The figures shown are the ones the shared statistics define, with their denominators named.",
    "Fold to a 3-bet, steal and blind-defence rates, and anything by position: not stored per decision in a form that gives them exactly.",
]


def canonical(value):
    return played.canonical(value)


def _midnight(day: date, zone):
    local = datetime.combine(day, time()).replace(tzinfo=zone) if zone is not None else datetime.combine(day, time()).astimezone()
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_day(value, name):
    if type(value) is not str or not DAY.fullmatch(value):
        raise ValueError(f"{name} must be a date like 2026-03-04")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{name} must be a real date") from None


def level_of(seconds):
    """The shade of a calendar day from its active time: 0 none, then four steps (under 10 minutes, to 30, to 90, more)."""
    return 0 if seconds <= 0 else 1 if seconds < 600 else 2 if seconds < 1800 else 3 if seconds < 5400 else 4


def streaks(active_days, today: date):
    """(current, longest) over a set of active days (dates). See STREAK_RULE."""
    days = sorted(active_days)
    longest = run = 0
    previous = None
    for d in days:
        run = run + 1 if previous is not None and d - previous == timedelta(days=1) else 1
        longest = max(longest, run)
        previous = d
    have = set(days)
    cursor = today if today in have else today - timedelta(days=1)
    current = 0
    while cursor in have:
        current += 1
        cursor -= timedelta(days=1)
    return current, longest


def is_active_day(seconds, hands):
    return seconds >= ACTIVE_DAY_SECONDS or hands >= ACTIVE_DAY_HANDS


class HudService:
    def __init__(self, history, drills=None, solves=None, clock=None, zone=None):
        self.history = history
        self.drills = drills
        self.solves = solves
        self.clock = clock or history.clock
        self.zone = zone
        self.activity = act.ActivityService(history, clock=self.clock, zone=zone)

    # ---- days
    def today(self) -> date:
        return date.fromisoformat(act.local_day(self.clock(), self.zone)[0])

    def _zone(self):
        return self.zone                 # None: the computer's own time zone, with its own daylight-saving rules

    def span(self, data=None) -> dict:
        """The range asked for: {key, first, last (dates or None for all time), start, end (UTC stamps for `played_at` and friends), label}."""
        data = data or {}
        key = data.get("range", "7d")
        if key not in RANGES:
            raise ValueError("range must be one of: " + ", ".join(RANGES))
        today = self.today()
        if key == "all":
            first = last = None
        elif key == "custom":
            first, last = parse_day(data.get("from"), "from"), parse_day(data.get("to"), "to")
            if first > last:
                raise ValueError("from must not be after to")
            if (last - first).days >= MAX_SPAN_DAYS:
                raise ValueError("A custom range can cover at most ten years")
        else:
            last = today
            first = today - timedelta(days={"today": 0, "7d": 6, "30d": 29}[key])
        zone = self._zone()
        return {"key": key, "first": first.isoformat() if first else None, "last": last.isoformat() if last else None,
                "start": _midnight(first, zone) if first else None, "end": _midnight(last + timedelta(days=1), zone) if last else None,
                "label": {"today": "Today", "7d": "The last 7 days", "30d": "The last 30 days", "all": "All time"}.get(key)
                or f"{first.isoformat()} to {last.isoformat()}"}

    @staticmethod
    def _between(column, span):
        clauses, args = [], []
        if span["start"]:
            clauses.append(f"{column} >= ?"); args.append(span["start"])
        if span["end"]:
            clauses.append(f"{column} < ?"); args.append(span["end"])
        return clauses, args

    def _read(self, sql, args=()):
        conn = self.history.connect(create=False)
        if conn is None:
            return []
        try:
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    def _count(self, sql, args=()):
        rows = self._read(sql, args)
        return rows[0]["n"] if rows else 0

    # ---- the pieces
    def _activity_rows(self, span):
        return self.activity.rows(span["first"], span["last"])

    def _time(self, rows):
        by_bucket = {b: 0 for b in act.BUCKETS}
        tools = {}
        for r in rows:
            by_bucket[act.bucket_of(r["area"], r["tool"])] += r["seconds"]
            key = (r["area"], r["tool"])
            slot = tools.setdefault(key, {"area": r["area"], "tool": r["tool"], "seconds": 0, "beats": 0})
            slot["seconds"] += r["seconds"]
            slot["beats"] += r["beats"]
        listing = sorted(tools.values(), key=lambda t: (-t["seconds"], t["area"], t["tool"]))
        for t in listing:
            t["bucket"] = act.bucket_of(t["area"], t["tool"])
            t["name"] = act.AREA_NAMES[t["area"]] + (" · " + t["tool"] if t["tool"] else "")
        return {"seconds": by_bucket, "total": sum(by_bucket.values()), "tools": listing}

    def _hand_totals(self, span):
        clauses, args = self._between("played_at", span)
        where = " AND ".join([COUNTED] + clauses)
        counts = {c: 0 for c in CATEGORIES}
        for r in self._read(f"SELECT {CATEGORY_SQL} AS category, COUNT(*) AS n FROM hands WHERE {where} GROUP BY category", args):
            counts[r["category"]] = r["n"]
        sessions = self._count(f"SELECT COUNT(DISTINCT session_id) AS n FROM hands WHERE {where}", args)
        between = " AND ".join(["status = 'complete'"] + clauses)
        cards_up = self._count(f"SELECT COUNT(*) AS n FROM hands WHERE {between} AND cards_up = 1 AND source != 'import'", args)
        imported = self._count(f"SELECT COUNT(*) AS n FROM hands WHERE {between} AND source = 'import'", args)
        return {"by_category": counts, "hands": sum(counts.values()), "sessions": sessions, "excluded": {"cards_up": cards_up, "imported": imported}}

    def _tournaments(self, span):
        clauses, args = self._between("finished", span)
        rows = self._read("SELECT kind, game_name AS game, structure_name AS structure, mix_name AS mix, field, hero_place, hero_prize, buy_in "
                          "FROM tournaments WHERE " + " AND ".join(["status = 'finished'", "practice = 0", "hero_place IS NOT NULL"] + clauses)
                          + " ORDER BY started, id", args)
        total = tourney.history_stats(rows)["total"]
        return {k: total[k] for k in ("count", "cashes", "wins", "itm_pct", "avg_finish", "buy_ins", "prizes", "net", "roi_pct")}

    def _by_game(self, span):
        clauses, args = self._between("played_at", span)
        base = " AND ".join([COUNTED] + clauses)
        games = self._read(f"SELECT game, COUNT(*) AS n, SUM(tournament_id IS NOT NULL) AS tour FROM hands WHERE {base} GROUP BY game ORDER BY game", args)
        out = []
        for g in games:
            key = g["game"]
            rows = self._read("SELECT id, game, result_chips, big_blind FROM hands WHERE " + base + " AND tournament_id IS NULL AND game = ?", args + [key])
            fixed = key in hands_module.VARIANTS and hands_module.VARIANTS[key].structure == "fixed-limit"
            entry = {"game": key, "name": played._game_name(key), "hands": g["n"], "tournament_hands": g["tour"] or 0, "net_hands": len(rows),
                     "unit": "big bets" if fixed else "bb", "net_units": None, "net_chips": None, "per_100": None, "showdowns": None,
                     "biggest_win": None, "biggest_loss": None}
            if rows:
                rotation_rows = [{**r, "rotation_pos": 0} for r in rows]
                grouped = played.by_game(rotation_rows, {r["id"]: (r["big_blind"], "") for r in rows})
                if grouped:
                    entry.update(net_units=grouped[0]["net_units"], per_100=grouped[0]["per_100"], net_chips=grouped[0]["net_chips"])
                st = played.stats(self.history, None, key, False, extra=([c for c in ["tournament_id IS NULL", "source != 'import'"]] + clauses, list(args)))
                entry["showdowns"] = st["showdowns"]
                scale = 2 if fixed else 1
                for slot, pick in (("biggest_win", st["biggest_win"]), ("biggest_loss", st["biggest_loss"])):
                    if pick:
                        entry[slot] = {"units": round(pick["bb"] / scale, 4), "session": pick["session"], "id": pick["id"]}
            out.append(entry)
        return out

    def _tracker(self, span):
        clauses, args = self._between("played_at", span)
        out = []
        for key in TRACKER_GAMES:
            st = played.stats(self.history, None, key, False, extra=([CASH] + clauses, list(args)))
            if not st["hands"]:
                continue
            enough = st["hands"] >= MIN_TRACKER_HANDS
            defs = {d["name"]: d["text"] for d in st["definitions"]}
            stats = []
            for stat, label, defname in TRACKER_STATS:
                if stat == "aggression":
                    value, n = st["aggression"]["factor"], st["aggression"]["calls"]
                    sample = {"calls": st["aggression"]["calls"], "bets_raises": st["aggression"]["bets_raises"]}
                elif stat == "won_showdown":
                    value, n = st["showdowns"]["pct"], st["showdowns"]["hands"]
                    sample = {"hands": n, "count": st["showdowns"]["won"]}
                else:
                    share = st[stat]
                    value, n = share["pct"], share["hands"]
                    sample = {"hands": share["hands"], "count": share["count"]}
                stats.append({"key": stat, "label": label, "value": value if enough else None, "unit": "" if stat == "aggression" else "%",
                              "sample": sample, "n": n, "definition": defs[defname]})
            out.append({"game": key, "name": played._game_name(key), "hands": st["hands"], "enough": enough, "minimum": MIN_TRACKER_HANDS,
                        "stats": stats, "stats_digest": st["digest"]})
        return out

    def _drills(self, span):
        conn = self.history.connect(create=False)
        empty = {"answers": 0, "accuracy": None, "by_type": [], "runs": 0}
        if conn is None or self.drills is None:
            if conn is not None:
                conn.close()
            return empty
        try:
            clauses, args = self._between("answered", span)
            rows = self.drills._stat_rows(conn, " AND ".join(clauses), args)
            runs = [{"id": r["id"], "created": r["created"], "kind": r["kind"]} for r in conn.execute("SELECT id, created, kind FROM drill_runs")]
        finally:
            conn.close()
        st = drills_module.compute_stats(runs, rows)
        runs_with = len({r["run"] for r in rows})
        return {"answers": st["answers"], "accuracy": st["accuracy"], "hits": st["hits"], "runs": runs_with, "digest": st["digest"],
                "by_type": [{k: t[k] for k in ("key", "n", "hits", "accuracy", "avg_ev_given_up_bb")} for t in st["by_type"]]}

    def _solves(self, span):
        clauses, args = self._between("started", span)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._read("SELECT street, kind, status, hand_ref FROM solves" + where, args)
        groups = {}
        for r in rows:
            g = groups.setdefault((r["kind"], r["street"]), {"kind": r["kind"], "street": r["street"], "run": 0, "stored": 0})
            g["run"] += 1
            g["stored"] += r["status"] in ("done", "stopped")
        order = {"solve": 0, "locked": 1, "resolve": 2, "size": 3}
        streets = {"river": 0, "turn": 1, "flop": 2}
        return {"run": len(rows), "stored": sum(g["stored"] for g in groups.values()), "hands_sent": len({r["hand_ref"] for r in rows}),
                "groups": sorted(groups.values(), key=lambda g: (order.get(g["kind"], 9), streets.get(g["street"], 9)))}

    def _reviewed(self, span):
        clauses, args = self._between("happened", span)
        return self._count("SELECT COUNT(DISTINCT hand_id) AS n FROM hand_events" + (" WHERE " + " AND ".join(clauses) if clauses else ""), args)

    def day_table(self, first=None, last=None):
        """{date: {"seconds": active seconds, "hands": counted hands, buckets...}} for the days with either, over days first..last (ISO text)."""
        out = {}
        for r in self.activity.rows(first, last):
            d = out.setdefault(r["day"], {"seconds": 0, "hands": 0, **{b: 0 for b in act.BUCKETS}})
            d["seconds"] += r["seconds"]
            d[act.bucket_of(r["area"], r["tool"])] += r["seconds"]
        zone = self._zone()
        span = {"start": _midnight(date.fromisoformat(first), zone) if first else None,
                "end": _midnight(date.fromisoformat(last) + timedelta(days=1), zone) if last else None}
        clauses, args = self._between("played_at", span)
        for r in self._read("SELECT played_at FROM hands WHERE " + " AND ".join([COUNTED] + clauses), args):
            day = act.local_day(r["played_at"], zone)[0]
            d = out.setdefault(day, {"seconds": 0, "hands": 0, **{b: 0 for b in act.BUCKETS}})
            d["hands"] += 1
        return out

    def active_days(self, first=None, last=None):
        return sorted(day for day, d in self.day_table(first, last).items() if is_active_day(d["seconds"], d["hands"]))

    def _calendar(self):
        today = self.today()
        monday = today - timedelta(days=today.weekday())
        first = monday - timedelta(weeks=CALENDAR_WEEKS - 1)
        table = self.day_table()
        cells = []
        day = first
        while day <= today:
            d = table.get(day.isoformat(), {"seconds": 0, "hands": 0})
            cells.append({"day": day.isoformat(), "seconds": d["seconds"], "hands": d["hands"], "level": level_of(d["seconds"]),
                          "active": is_active_day(d["seconds"], d["hands"])})
            day += timedelta(days=1)
        active = {date.fromisoformat(k) for k, d in table.items() if is_active_day(d["seconds"], d["hands"])}
        current, longest = streaks(active, today)
        return {"first": first.isoformat(), "last": today.isoformat(), "weeks": CALENDAR_WEEKS, "cells": cells, "current_streak": current,
                "longest_streak": longest, "active_days": len(active), "rule": STREAK_RULE,
                "shading": "Shade shows active time: none, under 10 minutes, under 30, under 90, 90 minutes or more. The label is the hands that day."}

    # ---- the page
    def summary(self, data=None) -> dict:
        span = self.span(data)
        rows = self._activity_rows(span)
        totals = self._hand_totals(span)
        out = {"range": {k: span[k] for k in ("key", "first", "last", "label")}, "today": self.today().isoformat(),
               "totals": {**totals, "tournaments": self._tournaments(span), "time": self._time(rows)},
               "by_game": self._by_game(span),
               "study": {"time": [t for t in self._time(rows)["tools"] if t["bucket"] == "study"], "drills": self._drills(span),
                         "solves": self._solves(span), "hands_reviewed": self._reviewed(span)},
               "calendar": self._calendar(), "tracker": self._tracker(span), "left_out": LEFT_OUT,
               "rules": {"hands": HAND_RULE, "active_time": act.IDLE_RULE, "study": act.STUDY_RULE, "streak": STREAK_RULE,
                         "days": "Days are the server's calendar days (this computer's, in local mode)."},
               "tracking": self.activity.tracking()}
        out["digest"] = hashlib.sha256(canonical(out).encode("utf-8")).hexdigest()[:16]
        return out

    def chip(self, data=None) -> dict:
        today = self.today().isoformat()
        table = self.day_table(today, today).get(today, {"seconds": 0, "hands": 0})
        return {"day": today, "hands": table["hands"], "seconds": table["seconds"], "tracking": self.activity.tracking()}

    # ---- what a number is made of
    def rows(self, data) -> dict:
        """The rows behind a number: hands (by category and game), drill answers, solves, or reviewed hands, newest first."""
        span = self.span(data)
        kind = data.get("kind")
        if kind == "hands":
            category, game = data.get("category", ""), data.get("game", "")
            if category not in ("",) + CATEGORIES:
                raise ValueError("category must be one of: " + ", ".join(CATEGORIES))
            if type(game) is not str or (game and not re.fullmatch(r"[A-Za-z0-9_.\-]{1,40}", game)):
                raise ValueError("game must be a game key")
            clauses, args = self._between("played_at", span)
            where = [COUNTED] + clauses
            if category:
                where.append(f"{CATEGORY_SQL} = ?"); args = args + [category]
            if game:
                where.append("game = ?"); args = args + [game]
            sql = " AND ".join(where)
            total = self._count(f"SELECT COUNT(*) AS n FROM hands WHERE {sql}", args)
            rows = self._read("SELECT id, session_id, seq, played_at, game, hero_cards, result_bb, players, small_blind, big_blind FROM hands WHERE " + sql
                              + f" ORDER BY played_at DESC, session_id, seq DESC LIMIT {DATA_LIMIT}", args)
            from .goals import GoalService
            return {"kind": "hands", "total": total, "limit": DATA_LIMIT, "rows": GoalService._hand_view(rows)}
        if kind == "drills":
            clauses, args = self._between("answered", span)
            rows = self._read("SELECT run_id, n, answered, type, grade, ev_given_up_bb FROM drill_answers" + (" WHERE " + " AND ".join(clauses) if clauses else "")
                              + f" ORDER BY answered DESC, run_id, n DESC LIMIT {DATA_LIMIT}", args)
            return {"kind": "drills", "total": self.summary_count("drill_answers", "answered", span), "limit": DATA_LIMIT, "rows": rows}
        if kind == "solves":
            clauses, args = self._between("started", span)
            rows = self._read("SELECT id, hand_ref, street, kind, status, started FROM solves" + (" WHERE " + " AND ".join(clauses) if clauses else "")
                              + f" ORDER BY started DESC, id LIMIT {DATA_LIMIT}", args)
            return {"kind": "solves", "total": self.summary_count("solves", "started", span), "limit": DATA_LIMIT, "rows": rows}
        raise ValueError("kind must be hands, drills or solves")

    def summary_count(self, table, column, span):
        clauses, args = self._between(column, span)
        return self._count(f"SELECT COUNT(*) AS n FROM {table}" + (" WHERE " + " AND ".join(clauses) if clauses else ""), args)

    # ---- daily counters (stage C): the same numbers the site's counters keep, computed from this database's rows
    def counters(self):
        """{(day, key): n} over every stored row: hands ('hands' and 'hands:<game>'), tournaments finished, solves finished with a result,
        drill answers and active seconds, by the server's calendar day. The site's live counters add up to exactly this."""
        zone = self._zone()
        out = {}

        def add(day, key, n=1):
            out[(day, key)] = out.get((day, key), 0) + n
        for r in self._read("SELECT played_at, game FROM hands WHERE " + COUNTED):
            day = act.local_day(r["played_at"], zone)[0]
            add(day, "hands")
            add(day, "hands:" + r["game"])
        for r in self._read("SELECT finished FROM tournaments WHERE status = 'finished' AND practice = 0 AND finished IS NOT NULL"):
            add(act.local_day(r["finished"], zone)[0], "tournaments")
        for r in self._read("SELECT finished FROM solves WHERE status IN ('done', 'stopped') AND finished IS NOT NULL"):
            add(act.local_day(r["finished"], zone)[0], "solves")
        for r in self._read("SELECT answered FROM drill_answers WHERE type NOT IN ('eqdrill', 'studdrill', 'discard')"):       # the Equity drill and the Stud and Razz trainer are private: not in the site's totals
            add(act.local_day(r["answered"], zone)[0], "drills")
        for r in self._read("SELECT day, SUM(seconds) AS s FROM activity GROUP BY day"):
            if r["s"]:
                add(r["day"], "active_seconds", r["s"])
        return out

    # ---- worth studying (stage D): this computer's own recent hands above the threshold
    WORTH_DAYS, WORTH_SCAN, WORTH_LIST = 14, 150, 30

    def _seen(self):
        rows = self._read("SELECT value FROM meta WHERE key = 'hud.feed_seen'")
        return rows[0]["value"] if rows else ""

    def worth(self, data=None) -> dict:
        """The finished hands of the last two weeks whose score (interest.py) reaches the threshold, newest first, with the reasons. The score is a pure
        function of the stored hand and of its stored Decision maths when there is one; `new` marks hands newer than the last time the list was opened."""
        cutoff = (datetime.now(timezone.utc) if self.clock is None else self.clock()) - timedelta(days=self.WORTH_DAYS)
        stamp = cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
        rows = self._read("SELECT id, session_id, played_at, game, hero_cards, result_bb, small_blind, big_blind FROM hands WHERE " + COUNTED
                          + f" AND played_at >= ? ORDER BY played_at DESC, session_id, seq DESC LIMIT {self.WORTH_SCAN}", (stamp,))
        seen, marks = self._seen(), self.history.feed_marks()
        cache = self.__dict__.setdefault("_worth_cache", {})
        out, scanned = [], 0
        for r in rows:
            scanned += 1
            evaluation = played.evaluation(self.history, r["session_id"], r["id"])
            key = (r["id"], interest.VERSION, bool(evaluation))
            if key not in cache:
                try:
                    stored = self.history.load(r["session_id"], r["id"])
                    record = self.history.viewable(r["session_id"], r["id"])
                    cache[key] = (interest.score(record, (stored["played"].get("tournament") or None) if not (stored["played"].get("tournament") or {}).get("practice") else None,
                                                 evaluation["summary"] if evaluation else None), stored["played"].get("game_name", r["game"]))
                except Exception:                          # a hand the replay cannot read is not listed
                    cache[key] = (None, r["game"])
            result, name = cache[key]
            if result and result["listed"] and len(out) < self.WORTH_LIST:
                out.append({"session": r["session_id"], "id": r["id"], "played_at": r["played_at"], "game": r["game"], "game_name": name, "points": result["points"],
                            "reasons": result["reasons"], "new": r["played_at"] > seen, "shared": r["id"] in marks, "hero_cards": r["hero_cards"], "result_bb": r["result_bb"]})
        return {"hands": out, "new": sum(1 for h in out if h["new"]), "scanned": scanned, "days": self.WORTH_DAYS, "version": interest.VERSION, "threshold": interest.THRESHOLD,
                "rule": interest.RULE, "left_out": list(interest.LEFT_OUT), "reasons": interest.REASONS}

    def worth_seen(self, data=None) -> dict:
        """The list has been looked at: hands up to the newest one listed are no longer new."""
        listed = self.worth()["hands"]
        if listed:
            conn = self.history.connect()
            try:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('hud.feed_seen', ?)", (max(h["played_at"] for h in listed),))
            finally:
                conn.close()
        return {"new": 0}

    def local_panel(self, data=None):
        """The site panel for local mode: this computer's own totals (there is one user), labelled as such."""
        from . import siteactivity
        return siteactivity.panel_from(self.counters(), self.today(), scope="computer")

    def handle(self, path, data):
        name = path[len("/api/hud/"):]
        if name == "site":
            return self.local_panel(data)
        if name == "worth":
            return self.worth(data)
        if name == "worth-seen":
            return self.worth_seen(data)
        if name == "cockpit":
            return self.cockpit(data)
        if name == "summary":
            return self.summary(data)
        if name == "chip":
            return self.chip(data)
        if name == "rows":
            return self.rows(data)
        raise ValueError("Unknown operation")


# ======================================================================================================================================
# The cockpit (docs/HUD_COCKPIT_SPEC.md): one call that returns every instrument's number with its unit, its sample size and its definition.
# A pure function of the stored rows, built from the same rows and the same functions as the tables (played.by_game, drills, the activity table).
# Nothing here rates skill, form or mood: a pace is hands per hour, a result is a result, a recent result is a recent result.
# ======================================================================================================================================
LAP_GAP_SECONDS = 600            # hands more than 10 minutes apart start a new stretch of play (the same gap the "minutes played" goal uses)
MIN_LAP_HANDS, MIN_LAP_SECONDS = 5, 120      # a session paces the pace marks only with this much to go on
MIN_RATED_SESSIONS = 5           # the 90th-percentile line needs this many sessions of your own
THIN_PACE_HANDS = 20             # a pace over fewer hands is drawn as a thin sample
THIN_RESULT_HANDS = 100          # a result rate over fewer hands is "too few hands to mean much" (the hollow needle)
THIN_DRILL_ANSWERS = 20
TEMP_HANDS = 20
LAPS = 8
SERIES_POINTS = 400
GAME_KEY = re.compile(r"[A-Za-z0-9_.\-]{1,40}")
LATE_HOUR = 18                   # "no study time today" lights after 6 pm local
WORKED = ("The pace is hands per hour of table time. A stretch of play is a run of hands no more than 10 minutes apart inside one session; its table "
          "time runs from its first hand to its last, and the hands after the first count towards the pace. Play-tab hands only (cash, mixed, "
          "tournament); practice and Design hands have no table time.")


def _stamp_utc(text):
    return datetime.strptime(text[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def stretches(stamps):
    """The stretches of play in a list of hand timestamps: [(first, last, hands)] with hands no more than LAP_GAP_SECONDS apart."""
    out = []
    for t in sorted(_stamp_utc(s) for s in stamps):
        if out and (t - out[-1][1]).total_seconds() <= LAP_GAP_SECONDS:
            out[-1][1], out[-1][2] = t, out[-1][2] + 1
        else:
            out.append([t, t, 1])
    return [tuple(s) for s in out]


def pace_of(groups):
    """Pace over groups of hand timestamps (one group a session): {hands, stretches, table_seconds, timed_hands, pace}. Table time is the sum of
    the stretches' first-to-last times; the first hand of a stretch starts the clock, so the pace counts the hands after it."""
    hands = timed = seconds = count = 0
    for stamps in groups:
        for first, last, n in stretches(stamps):
            hands += n
            count += 1
            timed += n - 1
            seconds += int((last - first).total_seconds())
    return {"hands": hands, "stretches": count, "table_seconds": seconds, "timed_hands": timed,
            "pace": round(timed * 3600 / seconds, 2) if seconds > 0 else None}


def rated(p):
    return p["pace"] is not None and p["hands"] >= MIN_LAP_HANDS and p["table_seconds"] >= MIN_LAP_SECONDS


def percentile(values, p):
    """The nearest-rank percentile: the value at rank ceil(p * N) of the sorted values."""
    ordered = sorted(values)
    return ordered[max(1, math.ceil(p * len(ordered) - 1e-9)) - 1] if ordered else None


def nice_max(target, floor=0.0):
    """The smallest round number (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8 times a power of ten) at or above the target, for a dial's full scale."""
    target = max(float(target), float(floor), 1e-9)
    exp = 10 ** math.floor(math.log10(target))
    for m in (1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10):
        if m * exp >= target - 1e-9:
            return round(m * exp, 6)
    return round(10 * exp, 6)


def nice_major(maximum):
    """A tick spacing for a scale from 0 to `maximum` that gives 4 to 8 numbered ticks."""
    for k in (5, 4, 6, 8, 3, 10, 2):
        step = maximum / k
        mant = step / 10 ** math.floor(math.log10(step))
        if any(abs(mant - m) < 1e-9 for m in (1, 2, 2.5, 5)):
            return round(step, 6)
    return round(maximum / 5, 6)


def gear_of(streak):
    """The gear shown for a streak of active days: N (neutral) at none, 1 to 6, then 6+."""
    return "N" if streak <= 0 else str(streak) if streak <= 6 else "6+"


def lamps_of(facts):
    """The indicator lamps from plain facts (see `cockpit`). A lamp is lit only for a fact that needs attention; unlit ones keep their label."""
    worth, flags, goals = facts["worth_new"], facts["flags"], facts["goals_ending"]
    running, late, gpu = facts["running_tournaments"], facts["no_study_late"], facts["gpu_selftest"]
    plural = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"
    return [
        {"key": "worth", "label": f"Worth studying: {worth} new" if worth else "Worth studying", "lit": worth > 0, "count": worth, "href": "#hud",
         "target": "hud-worth-sec", "why": "Finished hands since you last opened the Worth studying list that reach its threshold."},
        {"key": "flags", "label": f"Decision maths flags: {flags}" if flags else "Decision maths flags", "lit": flags > 0, "count": flags, "href": "#hands",
         "why": "Decisions flagged by the stored Decision maths on hands in this range."},
        {"key": "goal", "label": "Goal ends today" if goals else "Goals", "lit": goals > 0, "count": goals, "href": "#goals",
         "why": f"{plural(goals, 'active goal')} that run out today and are not met yet." if goals else "No active goal runs out today."},
        {"key": "tournament", "label": "Unfinished tournament" if running else "Tournament", "lit": running > 0, "count": running, "href": "#play",
         "why": f"{plural(running, 'tournament')} started and not finished." if running else "No tournament is waiting to be finished."},
        {"key": "study", "label": "No study time today" if late else "Study time", "lit": bool(late), "count": 1 if late else 0, "href": "#solver-tab/drills",
         "why": "No study time stored today and it is after 6 pm." if late else "Lights after 6 pm on a day with no study time."},
        *([{"key": "gpu", "label": "GPU self-test needed" if gpu else "GPU self-test", "lit": True, "count": 1, "href": "#solver-tab/compute", "why": gpu}]
           if gpu else []),
    ]


def _cockpit_rows(svc):
    return svc._read("SELECT id, session_id, seq, played_at, game, source, result_chips, big_blind, tournament_id FROM hands WHERE " + COUNTED
                     + " ORDER BY played_at, session_id, seq")


def _unit_of(game):
    v = hands_module.VARIANTS.get(game)
    fixed = v is not None and v.structure == "fixed-limit"
    return ("big bets" if fixed else "bb"), (2 if fixed else 1)


def _prior_span(svc, span):
    if span["key"] == "all" or not span["first"]:
        return None
    first, last = date.fromisoformat(span["first"]), date.fromisoformat(span["last"])
    days = (last - first).days + 1
    pf, pl = first - timedelta(days=days), first - timedelta(days=1)
    return {"key": "prior", "first": pf.isoformat(), "last": pl.isoformat(), "start": _midnight(pf, svc._zone()), "end": _midnight(first, svc._zone()),
            "label": f"{pf.isoformat()} to {pl.isoformat()}" if days > 1 else pf.isoformat()}


def _local_now(svc):
    now = svc.clock()
    now = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now
    return now.astimezone(svc.zone) if svc.zone is not None else now.astimezone()


def _goal_facts(svc, today, tracking):
    """(the active daily study-minutes goal or None, how many other active goals run out today without being met)."""
    from . import goals as goals_module
    gs = goals_module.GoalService(svc.history, svc.drills, svc.solves, clock=svc.clock)
    study, ending = None, 0
    try:
        now = gs.now()
        for g in gs.all():
            if g["status"] != "active":
                continue
            if g["metric"] == "study_minutes" and g["period"] == "day" and g["direction"] == "at_least" and study is None:
                study = {"id": g["id"], "title": g["title"], "minutes": g["target"]}
            if g["period"] in ("day", "total"):
                continue
            local = now.astimezone(goals_module.zone_of(g["params"].get("tz", "UTC"))).date().isoformat()
            run = [p for p in gs.periods(g, now) if not p["closed"]]
            if run and run[-1]["last"] == local and not gs.view(g, now, {"left": 0}, full=False)["current"]["met"]:
                ending += 1
    except Exception:                                    # a goal the page cannot read must not take the cockpit down
        pass
    return study, ending


def cockpit(svc, data=None) -> dict:
    data = data or {}
    span = svc.span(data)
    want = data.get("game", "")
    if type(want) is not str or (want and not GAME_KEY.fullmatch(want)):
        raise ValueError("game must be a game key")
    today = svc.today()
    zone = svc._zone()
    rows = _cockpit_rows(svc)
    in_range = lambda r: (not span["start"] or r["played_at"] >= span["start"]) and (not span["end"] or r["played_at"] < span["end"])
    table = svc.day_table()
    totals = svc._hand_totals(span)
    tracking = svc.activity.tracking()

    # ---- games with a result in the range, and the one on the speedometer
    ranged = [r for r in rows if in_range(r) and r["tournament_id"] is None]
    counts = {}
    for r in ranged:
        counts[r["game"]] = counts.get(r["game"], 0) + 1
    listing = [{"game": k, "name": played._game_name(k), "hands": n, "unit": _unit_of(k)[0]} for k, n in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    game = want or (listing[0]["game"] if listing else "")
    unit, scale = _unit_of(game) if game else ("bb", 1)
    grows = [r for r in ranged if r["game"] == game]
    per_hand = [r["result_chips"] / (scale * r["big_blind"]) for r in grows]
    n = len(grows)
    per_100 = se = None
    if grows:
        grouped = played.by_game([{**r, "rotation_pos": 0} for r in grows], {r["id"]: (r["big_blind"], "") for r in grows})
        per_100, net_units = grouped[0]["per_100"], grouped[0]["net_units"]
    else:
        net_units = None
    if n >= 2:
        mean = sum(per_hand) / n
        se = round(100 * math.sqrt(sum((x - mean) ** 2 for x in per_hand) / (n - 1) / n), 2)
    top = nice_max(max(abs(per_100 or 0) * 1.3, 25))
    speedo = {"game": game, "name": played._game_name(game) if game else "", "unit": unit, "games": listing, "hands": n, "per_100": per_100, "net_units": net_units,
              "se": se, "low": None if per_100 is None or se is None else round(per_100 - se, 2), "high": None if per_100 is None or se is None else round(per_100 + se, 2),
              "thin": n < THIN_RESULT_HANDS, "minimum": THIN_RESULT_HANDS, "scale": {"min": -top, "max": top, "major": nice_major(top)},
              "definition": f"Net result per 100 hands in {unit}, from the {n} counted {played._game_name(game) if game else 'game'} hands in this range "
                            f"(cash, mixed, practice and Design tables; tournament chips are not a result). {'A big bet is twice the small bet. ' if unit == 'big bets' else ''}"
                            f"The shaded arc is one standard error either side, computed from the per-hand results: the wider it is, the less the number means. "
                            f"Under {THIN_RESULT_HANDS} hands the needle is hollow: too few hands to mean much."}

    # ---- temperature: the last 20 hands of the same game in the range
    last = grows[-TEMP_HANDS:]
    last_units = [r["result_chips"] / (scale * r["big_blind"]) for r in last]
    temp_net = round(sum(last_units), 2) if last else None
    temp_top = nice_max(max(abs(temp_net or 0) * 1.3, 30))
    temperature = {"game": game, "unit": unit, "net": temp_net, "hands": len(last), "of": TEMP_HANDS, "scale": {"min": -temp_top, "max": temp_top, "major": nice_major(temp_top)},
                   "definition": f"Recent results: the net result of the last {TEMP_HANDS} counted hands of this game in this range, in {unit}. A recent-results gauge and nothing more."}

    # ---- pace: play-tab hands, per session
    play = [r for r in rows if r["source"] == "play"]
    by_session = {}
    for r in play:
        by_session.setdefault(r["session_id"], []).append(r)
    ranged_sessions = {sid: [r["played_at"] for r in rs if in_range(r)] for sid, rs in by_session.items()}
    ranged_sessions = {sid: st for sid, st in ranged_sessions.items() if st}
    now_pace = pace_of(ranged_sessions.values())
    per_session = {sid: pace_of([st]) for sid, st in ranged_sessions.items()}
    best = max(((p["pace"], sid) for sid, p in per_session.items() if rated(p)), default=None)
    all_paces = [p["pace"] for p in (pace_of([[r["played_at"] for r in rs]]) for rs in by_session.values()) if rated(p)]
    red = percentile(all_paces, 0.9) if len(all_paces) >= MIN_RATED_SESSIONS else None
    top_pace = nice_max(max([now_pace["pace"] or 0, best[0] if best else 0, red or 0]) * 1.15, 60)
    tach = {"pace": now_pace["pace"], "unit": "hands per hour", "hands": now_pace["hands"], "stretches": now_pace["stretches"], "table_seconds": now_pace["table_seconds"],
            "thin": now_pace["hands"] < THIN_PACE_HANDS, "sessions": len(ranged_sessions),
            "peak": {"pace": best[0], "session": best[1], "hands": per_session[best[1]]["hands"]} if best else None,
            "red_from": red, "red_sessions": len(all_paces), "red_minimum": MIN_RATED_SESSIONS,
            "scale": {"min": 0, "max": top_pace, "major": nice_major(top_pace)},
            "definition": WORKED + " The marker is your best session's pace in this range"
                          + (f"; the red band starts at {red:g}, your own 90th-percentile session pace over {len(all_paces)} sessions of yours (your own top speed)."
                             if red is not None else f"; the red band appears once you have {MIN_RATED_SESSIONS} sessions with at least {MIN_LAP_HANDS} hands and {MIN_LAP_SECONDS // 60} minutes at the table.")}

    # ---- laps: the last sessions, newest first
    order = sorted(by_session.items(), key=lambda kv: (max(r["played_at"] for r in kv[1]), kv[0]), reverse=True)[:LAPS]
    laps = []
    for sid, rs in order:
        p = pace_of([[r["played_at"] for r in rs]])
        names = {}
        for r in rs:
            names[r["game"]] = names.get(r["game"], 0) + 1
        main = sorted(names.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        u, sc = _unit_of(main)
        cash = [r for r in rs if r["game"] == main and r["tournament_id"] is None]
        net = round(sum(r["result_chips"] / (sc * r["big_blind"]) for r in cash), 2) if cash else None
        first = min(rs, key=lambda r: r["seq"])
        laps.append({"session": sid, "first_hand": first["id"], "ended": max(r["played_at"] for r in rs), "game": main, "name": played._game_name(main),
                     "games": len(names), "hands": len(rs), "table_seconds": p["table_seconds"], "pace": p["pace"], "rated": rated(p),
                     "net": net, "unit": u, "net_hands": len(cash), "tournament": any(r["tournament_id"] is not None for r in rs),
                     "fastest": False, "best": False})
    paced = [l for l in laps if l["rated"]]
    if paced:
        top_lap = max(l["pace"] for l in paced)
        for l in paced:
            l["fastest"] = l["pace"] == top_lap
    for u in {l["unit"] for l in laps if l["net"] is not None}:
        same = [l for l in laps if l["net"] is not None and l["unit"] == u]
        if len(same) >= 2:
            high = max(l["net"] for l in same)
            for l in same:
                l["best"] = l["net"] == high and high > 0

    # ---- fuel: study time today against the user's goal, else their own recent days
    goal, ending = _goal_facts(svc, today, tracking)
    study_today = table.get(today.isoformat(), {}).get("study", 0)
    week = [(today - timedelta(days=i)).isoformat() for i in range(1, 8)]
    average = sum(table.get(d, {}).get("study", 0) for d in week) / 7
    if goal:
        ref = {"kind": "goal", "minutes": goal["minutes"], "title": goal["title"]}
    elif average > 0:
        ref = {"kind": "average", "minutes": round(average / 60, 1), "title": "vs your usual day"}
    else:
        ref = {"kind": "none", "minutes": 30, "title": "no earlier days to compare"}
    fuel = {"minutes": round(study_today / 60, 1), "seconds": study_today, "reference": ref, "tracking": tracking, "days": 7,
            "definition": "Study time today (Learn, Rules, every Solver tool, hand review and practice), from the active-time log, "
                          + ("against your daily study-minutes goal." if goal else "against your own daily average over the previous 7 days (days with none count as zero).")
                          + " " + act.IDLE_RULE}

    # ---- boost: drill accuracy in the range against the previous period of the same length
    now_d = svc._drills(span)
    prior = _prior_span(svc, span)
    before = svc._drills(prior) if prior else None
    pct = lambda d: None if not d or d["accuracy"] is None else round(d["accuracy"] * 100, 1)
    boost = {"accuracy": pct(now_d), "answers": now_d["answers"], "previous": None if before is None else {"accuracy": pct(before), "answers": before["answers"], "label": prior["label"]},
             "thin": now_d["answers"] < THIN_DRILL_ANSWERS, "minimum": THIN_DRILL_ANSWERS,
             "definition": "Drill accuracy: correct and mixed answers over all drill answers in this range, against your own previous period of the same length. "
                           "The answer key is named on each drill; it is not a solution to real poker."}

    # ---- gear and odometer
    active = {date.fromisoformat(k) for k, d in table.items() if is_active_day(d["seconds"], d["hands"])}
    current, longest = streaks(active, today)
    all_time = svc._count("SELECT COUNT(*) AS n FROM hands WHERE " + COUNTED)
    gear = {"streak": current, "longest": longest, "gear": gear_of(current),
            "definition": STREAK_RULE + " The gear is the streak, 1 to 6 and 6+ beyond; N is neutral, no streak today."}
    odometer = {"all_time": all_time, "trip": totals["hands"], "trip_label": span["label"], "sessions": totals["sessions"],
                "definition": "Hands: every finished hand counted on the Totals table (" + "cash, mixed, tournament, practice and Design hands" + "), all time; the trip meter is the same count for this range."}

    # ---- lamps
    worth_new = 0
    try:
        worth_new = svc.worth()["new"]
    except Exception:
        pass
    clauses, args = svc._between("h.played_at", span)
    flags = svc._count("SELECT COUNT(*) AS n FROM evaluation_decisions d JOIN hands h ON h.id = d.hand_id WHERE d.flag IS NOT NULL AND d.flag != '' AND d.evaluator = ? "
                       "AND d.evaluator_version = ? AND h.status = 'complete' AND h.cards_up = 0 AND h.source != 'import'" + "".join(" AND " + c for c in clauses),
                       [hands_evaluator()[0], hands_evaluator()[1]] + args)
    running = svc._count("SELECT COUNT(*) AS n FROM tournaments WHERE status = 'running'")
    late = tracking and all_time > 0 and _local_now(svc).hour >= LATE_HOUR and study_today == 0
    facts = {"worth_new": worth_new, "flags": flags, "goals_ending": ending, "running_tournaments": running, "no_study_late": late, "gpu_selftest": _gpu_reason(svc)}

    # ---- graphs
    cum, boundaries, previous, total = [], [], None, 0.0
    for i, (r, u) in enumerate(zip(grows, per_hand)):
        if previous is not None and r["session_id"] != previous:
            boundaries.append(i)
        previous = r["session_id"]
        total += u
        cum.append(round(total, 2))
    step = max(1, math.ceil(n / SERIES_POINTS))
    points = [{"n": 0, "v": 0.0}] + [{"n": i + 1, "v": cum[i]} for i in range(n) if (i + 1) % step == 0 or i == n - 1]
    last_day = date.fromisoformat(span["last"]) if span["last"] else today
    window = {"today": 7, "7d": 7, "30d": 30, "all": 30}.get(span["key"]) or min(90, (last_day - date.fromisoformat(span["first"])).days + 1)
    days = []
    for i in range(window - 1, -1, -1):
        d = (last_day - timedelta(days=i)).isoformat()
        row = table.get(d, {})
        days.append({"day": d, "hands": row.get("hands", 0), "play": row.get("play", 0), "study": row.get("study", 0),
                     "other": row.get("design", 0) + row.get("other", 0)})
    graphs = {"net": {"game": game, "unit": unit, "hands": n, "points": points, "step": step, "boundaries": boundaries, "final": cum[-1] if cum else 0.0,
                      "definition": f"Cumulative net result in {unit} over the {n} counted {played._game_name(game) if game else 'game'} hands in this range, oldest first; a faint tick marks "
                                    "where a new session starts and the line marks zero."},
              "days": days, "window": window,
              "definition": "Hands per day are the counted hands (the Totals table's count); active minutes per day are the time log's play and study time, "
                            "with Design and other time together as the rest."}
    out = {"range": {k: span[k] for k in ("key", "first", "last", "label")}, "today": today.isoformat(), "empty": all_time == 0, "tracking": tracking,
           "tach": tach, "speedo": speedo, "temperature": temperature, "fuel": fuel, "boost": boost, "gear": gear, "odometer": odometer,
           "lamps": lamps_of(facts), "laps": laps, "graphs": graphs,
           "honest": "Every needle is a number counted from your stored hands, drills and time, with the number of hands it covers. None of it rates skill, form or mood; "
                     "results over a small number of hands are mostly luck."}
    out["digest"] = hashlib.sha256(canonical(out).encode("utf-8")).hexdigest()[:16]
    return out


def hands_evaluator():
    from . import handmath
    return handmath.EVALUATOR, handmath.EVALUATOR_VERSION


def _gpu_reason(svc):
    """Why the GPU lamp is lit, or "": only when this server already reports a self-test that has not been run, is out of date or failed."""
    try:
        from . import arraybackend as ab
        status = ab.selftest_status(svc.solves.selftest_dir)
    except Exception:
        return ""
    return status["text"] if status.get("state") in ("not_run", "stale", "failed") else ""


HudService.cockpit = lambda self, data=None: cockpit(self, data)
