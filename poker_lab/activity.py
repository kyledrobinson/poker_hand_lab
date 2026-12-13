"""Active time on the site (docs/HUD_SPEC.md, stage A).

The page counts a second only while it is visible and there was a pointer, key, wheel or touch input in the last 60 seconds, and sends
the seconds it counted every 15 seconds. This file is the server's side: it checks each beat against a fixed list of areas and tools,
caps it at 20 seconds, and refuses to count more time than has really passed (a token bucket that refills in real time), so a client
that sends beats faster than real time gains nothing. Time is kept per local calendar day of the server, area, tool and game.

Nothing typed, no coordinates and no addresses are ever sent or kept: only an area name, a tool name, a game key and a number of seconds.
"""
from datetime import datetime, timedelta, timezone
import re

MAX_BEAT = 20                 # seconds one beat may carry
CREDIT_CAP_MS = 20_000        # the most real time that can be banked: an idle site never builds up a stock of time to spend later
IDLE_RULE = ("Active time counts a second only while this page is visible and you used the pointer, a key, the wheel or a touch in the "
             "last 60 seconds. Time away, in another tab or sitting idle is not counted.")
STUDY_RULE = ("Study is time in Learn, Rules, every Solver tool (drills and stored-solve trees included) and, on the Hands tab, reviewing and "
              "replaying hands and practice. Play is time at the Play tab's tables. Design is time on the Design tab (its own bucket). "
              "Everything else (importing hand histories, the Experiments tab, this page) is shown as Other.")
GAME = re.compile(r"[A-Za-z0-9_.\-]{0,40}")
MAX_ROWS_PER_DAY = 300        # distinct (area, tool, game) rows a day may hold: a client cannot grow the table without bound

DRILL_TOOLS = ("drills-shove", "drills-chart", "drills-solved", "drills-deck", "drills-ochart", "drills-ahead", "drills-inout")
SOLVER_TOOLS = ("shove", "river", "turn", "equity", "icm", "icm-shove", "pftrainer", "equitydrill", "studtrainer", "discardtrainer", "omaha-equity", "plo-river", "omaha-ranges", "solved", "charts",
                "compute", "drills", "tree") + DRILL_TOOLS
AREAS = {                      # area -> the tools it may carry ('' is "no finer tool")
    "learn": ("", "goals"),
    "play": ("", "cash", "mixed", "tournament"),
    "hands": ("", "replay", "practice", "review", "import"),
    "design": ("", "build", "table"),
    "solver": ("",) + SOLVER_TOOLS,
    "experiments": ("",),
    "rules": ("",),
    "hud": ("",),
}
AREA_NAMES = {"learn": "Learn", "play": "Play", "hands": "Hands", "design": "Design", "solver": "Solver", "experiments": "Experiments",
              "rules": "Rules", "hud": "My HUD"}
GAME_AREAS = ("play", "design", "hands")        # the areas whose time may name a game
BUCKETS = ("play", "study", "design", "other")


def bucket_of(area, tool=""):
    """The one definition of Play, Study, Design and Other (STUDY_RULE says it in words)."""
    if area == "play":
        return "play"
    if area == "design":
        return "design"
    if area in ("learn", "rules", "solver") or (area == "hands" and tool != "import"):
        return "study"
    return "other"


def zone_of(zone):
    return zone if zone is not None else datetime.now().astimezone().tzinfo


def local_day(value, zone=None):
    """(YYYY-MM-DD, offset from UTC in minutes) of a datetime or an ISO timestamp, on the server's calendar (or `zone`'s)."""
    if isinstance(value, str):
        value = datetime.strptime(value[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    local = value.astimezone(zone) if zone is not None else value.astimezone()
    offset = local.utcoffset()
    return local.strftime("%Y-%m-%d"), int(offset.total_seconds() // 60) if offset else 0


def clean_beat(data):
    """(area, tool, game, seconds) of a beat, or ValueError. Area and tool come from the fixed list, the game from a strict pattern."""
    if type(data) is not dict:
        raise ValueError("Expected a JSON object")
    area, tool, game, seconds = data.get("area"), data.get("tool", ""), data.get("game", ""), data.get("seconds")
    if type(area) is not str or area not in AREAS:
        raise ValueError("area must be one of: " + ", ".join(AREAS))
    if type(tool) is not str or tool not in AREAS[area]:
        raise ValueError("That tool is not one of the tools of this area")
    if type(game) is not str or not GAME.fullmatch(game) or (game and area not in GAME_AREAS):
        raise ValueError("game must be a game key")
    if type(seconds) is not int or isinstance(seconds, bool) or seconds < 0:
        raise ValueError("seconds must be a whole number of seconds, 0 or more")
    return area, tool, game, min(seconds, MAX_BEAT)


class ActivityService:
    """The activity table of one `played.db`. `clock` returns an aware datetime (the history's clock by default); `zone` is the calendar
    the days are cut on (None: the computer's own time zone)."""

    def __init__(self, history, clock=None, zone=None):
        self.history = history
        self.clock = clock or history.clock
        self.zone = zone

    # ---- settings (kept in the `meta` table, so they travel with the database)
    def _meta(self, conn, key, default=None):
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def tracking(self) -> bool:
        conn = self.history.connect(create=False)
        if conn is None:
            return True
        try:
            return self._meta(conn, "activity.track", "1") != "0"
        finally:
            conn.close()

    def set_tracking(self, on) -> dict:
        if type(on) is not bool:
            raise ValueError("on must be true or false")
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('activity.track', ?)", ("1" if on else "0",))
            finally:
                conn.close()
        return self.status()

    # ---- a beat
    def beat(self, data) -> dict:
        area, tool, game, claimed = clean_beat(data)
        now = self.clock()
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        now_ms = int(now.timestamp() * 1000)
        parts = []
        with self.history.lock:
            conn = self.history.connect()
            try:
                if self._meta(conn, "activity.track", "1") == "0":
                    return {"tracking": False, "stored": 0}
                conn.execute("BEGIN IMMEDIATE")
                try:
                    last = self._meta(conn, "activity.last")
                    credit = int(self._meta(conn, "activity.credit", "0") or 0)
                    credit = CREDIT_CAP_MS if last is None else min(CREDIT_CAP_MS, credit + max(0, now_ms - int(last)))
                    accepted = min(claimed, MAX_BEAT, credit // 1000)
                    credit -= accepted * 1000
                    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('activity.last', ?)", (str(now_ms),))
                    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('activity.credit', ?)", (str(credit),))
                    if accepted > 0:
                        parts = self._split(now, accepted)
                        for number, (day, offset, seconds) in enumerate(parts):
                            fresh = conn.execute("SELECT 1 FROM activity WHERE day = ? AND area = ? AND tool = ? AND game = ?",
                                                 (day, area, tool, game)).fetchone() is None
                            if fresh and conn.execute("SELECT COUNT(*) FROM activity WHERE day = ?", (day,)).fetchone()[0] >= MAX_ROWS_PER_DAY:
                                area_, tool_, game_ = "hud", "", ""           # a day with too many kinds of rows: further time goes to one row
                            else:
                                area_, tool_, game_ = area, tool, game
                            conn.execute(
                                "INSERT INTO activity (day, area, tool, game, seconds, beats, utc_offset) VALUES (?,?,?,?,?,?,?) "
                                "ON CONFLICT(day, area, tool, game) DO UPDATE SET seconds = seconds + excluded.seconds, "
                                "beats = beats + excluded.beats, utc_offset = excluded.utc_offset",
                                (day, area_, tool_, game_, seconds, 1 if number == len(parts) - 1 else 0, offset))
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        for day, _, seconds in parts:             # the site's counters (server mode), by the day each part fell on
            self.history.emit("active_seconds", day, "", seconds)
        return {"tracking": True, "stored": sum(p[2] for p in parts), "claimed": claimed}

    def _split(self, end, seconds):
        """The day parts of the `seconds` that ended at `end`: [(day, offset, seconds)]. A beat that crosses the local midnight is
        divided there, so each day holds only time that was on it."""
        zone = zone_of(self.zone)
        start = end - timedelta(seconds=seconds)
        d_end, off_end = local_day(end, zone)
        d_start, off_start = local_day(start, zone)
        if d_start == d_end:
            return [(d_end, off_end, seconds)]
        local_end = end.astimezone(zone)
        midnight = local_end.replace(hour=0, minute=0, second=0, microsecond=0)
        before = int(min(seconds, max(0, round((midnight - start).total_seconds()))))
        return [(d_start, off_start, before), (d_end, off_end, seconds - before)] if before else [(d_end, off_end, seconds)]

    # ---- reading
    def rows(self, first=None, last=None):
        """Rows of the activity table for the days first..last (inclusive, YYYY-MM-DD), oldest first."""
        conn = self.history.connect(create=False)
        if conn is None:
            return []
        try:
            where, args = [], []
            if first:
                where.append("day >= ?"); args.append(first)
            if last:
                where.append("day <= ?"); args.append(last)
            return [dict(r) for r in conn.execute("SELECT day, area, tool, game, seconds, beats, utc_offset FROM activity"
                                                  + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY day, area, tool, game", args)]
        finally:
            conn.close()

    def status(self) -> dict:
        rows = self.rows()
        days = sorted({r["day"] for r in rows})
        return {"tracking": self.tracking(), "days": len(days), "seconds": sum(r["seconds"] for r in rows), "first_day": days[0] if days else None,
                "last_day": days[-1] if days else None, "rule": IDLE_RULE, "study_rule": STUDY_RULE, "beat_seconds": 15, "max_beat": MAX_BEAT}

    def delete_log(self, confirm) -> dict:
        if confirm is not True:
            raise ValueError("Confirm to delete the time log")
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                days = conn.execute("SELECT COUNT(DISTINCT day) FROM activity").fetchone()[0]
                seconds = conn.execute("SELECT COALESCE(SUM(seconds), 0) FROM activity").fetchone()[0]
                conn.execute("DELETE FROM activity")
                conn.execute("COMMIT")
            finally:
                conn.close()
        return {"deleted_days": days, "deleted_seconds": seconds}

    def handle(self, path, data):
        name = path[len("/api/activity/"):]
        if name == "beat":
            return self.beat(data)
        if name == "status":
            return self.status()
        if name == "track":
            return self.set_tracking(data.get("on"))
        if name == "delete":
            return self.delete_log(data.get("confirm"))
        raise ValueError("Unknown operation")
