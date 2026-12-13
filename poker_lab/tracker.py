"""The tournament tracker (docs/TOURNEY_TRACKER_SPEC.md): a private log of the person's own real-money tournament entries, with the arithmetic done and the
uncertainty shown. It is bookkeeping. The site never says whether to play, never predicts a result, and labels every estimate.

* Events (things played again and again) and entries (what was played) live in the `tracker_events` and `tracker_entries` tables of `played.db` (migration 19).
  Money is whole cents everywhere it is stored or sent; a figure that is worked out (a rate, a standard error) is a float in the answer and says so.
* An entry keeps its own copy of the name, buy-in and fee, so changing or deleting an event never rewrites a result.
* Currencies are never mixed: every figure is for one currency (CAD, USD, EUR or GBP, no conversion).
* Private to the account: nothing here is read by the feed, the site's totals or any admin page. The account's own export carries it (played.sqlite and two CSV files).
"""
import csv
import io
import json
import math
import re
import secrets
import sqlite3
from collections import Counter
from datetime import date, timedelta

from . import tourney, troi, tvariance
from .hands import HandError

CURRENCIES = ("CAD", "USD", "EUR", "GBP")
MAX_EVENTS = 200
MAX_ENTRIES = 50000
MAX_NAME = 80
MAX_LABEL = 40                    # site and game labels
MAX_NOTE = 1000
MAX_BULLETS = 100
MAX_CENTS = 100_000_000           # 1,000,000.00 in one amount
MAX_FIELD = 1_000_000
MAX_TAGS = 8
MAX_TAG = 24
PAGE = 25
MAX_PAGE = 100
CSV_CHARS = 1_000_000
CSV_ROWS = 2000
CSV_SHOWN = 200                   # rows of an import preview sent back (the counts are always complete)
MIN_BULLETS = 30                  # fewer bullets than this: no range, only the sentence and the raw totals
SERIES_POINTS = 600
MAX_TOURNEY_ID = 20
ORIGINS = ("", "hands", "summary")
FIRST_DAY = date(2000, 1, 1)
ID = re.compile(r"[0-9a-f]{16}")
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
MONTH = re.compile(r"\d{4}-\d{2}")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
EVENT_COLUMNS = "id, name, site, game, buy_in, fee, currency, field, payouts_json, created, updated"
ENTRY_COLUMNS = ("id, event_id, name, site, game, currency, day, bullets, buy_in, fee, field, place, cashed, bounty, note, tags_json, created, edited, "
                 "tournament_site, tournament_id, origin")                       # the last three are migration 26's: the imported tournament an entry is linked to, and where it came from
CSV_COLUMNS = ("date", "event", "site", "game", "currency", "bullets", "buy_in", "fee", "field", "place", "cashed", "bounty", "tags", "note")
NOT_ENOUGH = "Not enough entries yet to tell a winning record from luck."
ASSUMPTION = "This assumes every entrant is equally likely to finish anywhere. It describes the structure of the event, not you and not any result to come."

# The example event, taken from one day's screenshot of a daily event (113 entries, 17 places paid). It is an example the person adds and then edits.
EXAMPLE = {"name": "Daily Deepstack $25", "site": "", "game": "", "buy_in": 2300, "fee": 200, "currency": "CAD", "field": 113,
           "payouts": {"kind": "amounts", "values": [41058, 34984, 29815, 25410, 21655, 18456, 15729, 13405, 11424, 8297, 7071, 6026, 6026, 5136, 5136, 5136, 5136]}}

DEFINITIONS = [
    {"name": "Entries", "text": "How many tournaments you entered. A re-entry in the same tournament is another bullet of the same entry."},
    {"name": "Bullets", "text": "How many times you bought in. An entry of 2 bullets cost two buy-ins and two fees."},
    {"name": "Paid in", "text": "Everything you paid: for each entry, bullets times (buy-in plus fee)."},
    {"name": "Returned", "text": "Everything that came back: cashes plus bounties."},
    {"name": "Net", "text": "Returned minus paid in. Negative is a loss."},
    {"name": "ROI", "text": "Net divided by paid in, as a percentage. It is a record of what happened, not a promise of what will."},
    {"name": "Cash rate", "text": "Entries with a cash divided by entries. A bounty alone does not count as a cash."},
    {"name": "Average buy-in", "text": "Paid in divided by bullets, so it includes the fee."},
    {"name": "Best cash", "text": "The largest single amount cashed (bounties not included)."},
    {"name": "Longest run without a cash", "text": "The most entries in a row, oldest first by date, with no cash."},
    {"name": "Average finish", "text": "For entries with both a place and a field size: the place divided by the field, averaged. Smaller is nearer the top; 'top 20%' is a place a fifth of the way down the field."},
    {"name": "How sure is this?", "text": "The standard error of ROI. With n entries, paid in P(i), returned R(i), and r = total returned / total paid in, it is "
            "sqrt(n/(n-1) * sum((R(i) - r*P(i))^2)) / total paid in. About two-thirds of the time the true figure is within one standard error of the measured one, if results "
            "keep coming from the same game. It is shown from 30 bullets; with fewer the site shows only the raw totals."},
]

ROI_DEFINITIONS = [
    {"name": "Total cost", "text": "Everything paid in for the entries in the row: bullets times (buy-in plus fee)."},
    {"name": "Total returned", "text": "Prizes plus bounties of those entries."},
    {"name": "Profit", "text": "Total returned minus total cost."},
    {"name": "ROI", "text": "Profit divided by total cost, as a percentage: a record of what happened in your log, not a promise."},
    {"name": "Re-entries", "text": "Bullets beyond the first of each entry."},
    {"name": "In the money", "text": "Entries with a cash divided by entries; a bounty alone is not a cash."},
    {"name": "Average finish", "text": "For entries with a place and a field size: the average of place divided by field, shown as 'top N%'. Smaller is nearer the top."},
    {"name": "Biggest cash", "text": "The largest single amount cashed (bounties not included)."},
    {"name": "Range", "text": "From 30 entries a row shows the 95% range of its true ROI, with its method: the finishing-place model of the Variance section when the row is one logged event whose "
                             "field and payouts are known (and has no bounties), otherwise a seeded bootstrap over your own entries. Under 30 entries: too few to say, and no range."},
]


class TrackerError(HandError):
    pass


# ---------- checking what the page sends ----------
def _int(value, name, low, high, optional=False):
    if value is None and optional:
        return None
    if type(value) is not int or not low <= value <= high:
        raise TrackerError(f"{name} must be a whole number from {low:,} to {high:,}" if not optional else f"{name} must be empty or a whole number from {low:,} to {high:,}")
    return value


def _cents(value, name):
    if type(value) is not int or not 0 <= value <= MAX_CENTS:
        raise TrackerError(f"{name} must be whole cents from 0 to {MAX_CENTS:,}")
    return value


def _text(value, name, size, required=False, lines=False):
    if type(value) is not str:
        raise TrackerError(f"{name} must be text")
    if not lines:
        value = value.strip()
    if len(value) > size:
        raise TrackerError(f"{name} can be up to {size:,} characters; this one has {len(value):,}")
    if required and not value.strip():
        raise TrackerError(f"{name} cannot be empty")
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]" if lines else r"[\x00-\x1f\x7f]", value):
        raise TrackerError(f"{name} cannot hold control characters")
    return value


def clean_tags(value):
    if value is None:
        return []
    if type(value) is not list:
        raise TrackerError("tags must be a list")
    out = []
    for tag in value:
        if type(tag) is not str:
            raise TrackerError("A tag must be text")
        tag = tag.strip()
        if not 1 <= len(tag) <= MAX_TAG:
            raise TrackerError(f"A tag must be 1 to {MAX_TAG} characters")
        if ";" in tag or re.search(r"[\x00-\x1f\x7f]", tag):
            raise TrackerError("A tag cannot hold a semicolon or a control character")
        if tag.lower() not in [t.lower() for t in out]:
            out.append(tag)
    if len(out) > MAX_TAGS:
        raise TrackerError(f"An entry can have up to {MAX_TAGS} tags")
    return out


def clean_currency(value):
    if type(value) is not str or value not in CURRENCIES:
        raise TrackerError("currency must be one of: " + ", ".join(CURRENCIES))
    return value


def clean_day(value, name="date", latest=None):
    if type(value) is not str or not DAY.fullmatch(value):
        raise TrackerError(f"{name} must be a date written YYYY-MM-DD")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise TrackerError(f"{name} is not a real date") from None
    if day < FIRST_DAY or (latest is not None and day > latest):
        raise TrackerError(f"{name} must be between 2000-01-01 and tomorrow")
    return value


def clean_tournament_id(value):
    """'' or the digits of a site's tournament number (the link from a log entry to its imported hands)."""
    if value is None or value == "":
        return ""
    if type(value) is not str or not re.fullmatch(rf"\d{{1,{MAX_TOURNEY_ID}}}", value):
        raise TrackerError(f"The tournament number is digits only, up to {MAX_TOURNEY_ID}")
    return value


def clean_id(value, what="entry"):
    if type(value) is not str or not ID.fullmatch(value):
        raise TrackerError(f"That {what} was not found.")
    return value


def clean_payouts(value, field, buy_in):
    """None, or {"kind": "percent", "values": basis points by place} or {"kind": "amounts", "values": cents by place}, checked like `tourney.parse_payouts`."""
    if value is None:
        return None
    if type(value) is not dict or value.get("kind") not in ("percent", "amounts") or type(value.get("values")) is not list:
        raise TrackerError("The payout table must be a kind (percent or amounts) and a list of values by place")
    kind, values = value["kind"], value["values"]
    if any(type(v) is not int for v in values):
        raise TrackerError("Payouts are whole numbers: basis points (4100 is 41.00%) for percent, whole cents for amounts")
    try:
        if kind == "percent":
            tourney.parse_payouts([v / 100 for v in values], field or tourney.MAX_PAID)
        else:
            if not 1 <= len(values) <= min(field or tourney.MAX_PAID, tourney.MAX_PAID):
                raise TrackerError(f"The payout table needs 1 to {min(field or tourney.MAX_PAID, tourney.MAX_PAID)} places")
            if any(not 0 < v <= MAX_CENTS for v in values):
                raise TrackerError("Each payout must be above 0")
            if any(values[i] < values[i + 1] for i in range(len(values) - 1)):
                raise TrackerError("A payout cannot be larger than the one for the place above it")
    except TrackerError:
        raise
    except ValueError as e:
        raise TrackerError(str(e)) from None
    return {"kind": kind, "values": list(values)}


# ---------- money as text ----------
def money(cents):
    """Whole cents as '1,234.56' (integer arithmetic only)."""
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}{cents // 100:,}.{cents % 100:02d}"


def plain_money(cents):
    return f"{cents // 100}.{cents % 100:02d}"


def parse_cents(text):
    """'23', '23.5' or '23.00' as whole cents; None when it is not an amount."""
    m = re.fullmatch(r"(\d{1,9})(?:\.(\d{1,2}))?", text.strip())
    if not m:
        return None
    return int(m.group(1)) * 100 + int((m.group(2) or "0").ljust(2, "0"))


# ---------- the figures ----------
def payout_profile(buy_in, fee, field, payouts):
    """What the structure of an event gives an average entrant, or None when the field size or the payout table is unknown. Every number is an estimate that assumes
    every entrant is equally likely to finish in every place: the prizes are shared out as the table says, `field` entrants, the rest get nothing."""
    if not field or not payouts or buy_in + fee <= 0:
        return None
    values = payouts["values"]
    if payouts["kind"] == "percent":
        prizes = tourney.prize_amounts(values, buy_in * field)
    else:
        prizes = list(values)
    if len(prizes) > field:
        return None
    pool = sum(prizes)
    mean = pool / field
    sd = math.sqrt(max(0.0, sum(p * p for p in prizes) / field - mean * mean))
    cost = buy_in + fee
    return {"estimate": True, "field": field, "places_paid": len(prizes), "paid_share": len(prizes) / field, "pool": pool, "avg_return": mean,
            "avg_roi": mean / cost - 1, "sd_return": sd, "cost": cost, "fee_share": fee / cost, "first_prize": prizes[0], "min_cash": prizes[-1],
            "text": f"If every entrant were equally likely to finish anywhere, an average entry would get back {money(round(mean))} of the {money(cost)} it costs "
                    f"(an ROI of {(mean / cost - 1) * 100:.1f}%), with a spread of about {money(round(sd))} either side. The fee is {fee / cost * 100:.1f}% of the cost of an entry, "
                    f"so an entry has to return more than {money(cost)} on average to break even. " + ASSUMPTION}


def figures(rows):
    """The figures for entries of ONE currency (dicts as `entry_of` makes them). Money stays whole cents; rates are floats."""
    rows = sorted(rows, key=lambda r: (r["day"], r["created"], r.get("_rowid", 0)))
    n = len(rows)
    bullets = sum(r["bullets"] for r in rows)
    paid = sum(r["paid"] for r in rows)
    cashed = sum(r["cashed"] for r in rows)
    bounty = sum(r["bounty"] for r in rows)
    returned = cashed + bounty
    out = {"entries": n, "bullets": bullets, "paid": paid, "cashed": cashed, "bounty": bounty, "returned": returned, "net": returned - paid, "roi": None, "cash_count": 0,
           "cash_rate": None, "avg_buy_in": None, "best_cash": None, "longest_dry": 0, "avg_finish": None, "sure": None, "series": [], "series_sampled": False}
    if not n:
        out["sure"] = {"enough": False, "range": False, "text": NOT_ENOUGH}
        return out
    out["cash_count"] = sum(1 for r in rows if r["cashed"] > 0)
    out["cash_rate"] = out["cash_count"] / n
    if bullets:
        out["avg_buy_in"] = paid / bullets
    if paid > 0:
        out["roi"] = returned / paid - 1
    best = max(rows, key=lambda r: r["cashed"])
    if best["cashed"] > 0:
        out["best_cash"] = {"cents": best["cashed"], "day": best["day"], "name": best["name"]}
    run = longest = 0
    for r in rows:
        run = run + 1 if r["cashed"] == 0 else 0
        longest = max(longest, run)
    out["longest_dry"] = longest
    known = [r["place"] / r["field"] for r in rows if r["place"] is not None and r["field"]]
    if known:
        out["avg_finish"] = {"share": sum(known) / len(known), "n": len(known)}
    out["sure"] = how_sure(rows, paid, returned, bullets)
    cum = bounty_cum = 0
    series = []
    for i, r in enumerate(rows, 1):
        cum += r["returned"] - r["paid"]
        bounty_cum += r["bounty"]
        series.append({"n": i, "day": r["day"], "cum": cum, "bounty": bounty_cum})
    if len(series) > SERIES_POINTS:                         # a long record is thinned for the chart (the last point always stays)
        step = math.ceil(len(series) / SERIES_POINTS)
        series = [p for i, p in enumerate(series) if i % step == 0 or i == len(series) - 1]
        out["series_sampled"] = True
    out["series"] = series
    return out


def how_sure(rows, paid, returned, bullets):
    """The standard error of ROI and the sentences that go with it (see DEFINITIONS). Under 30 bullets: the sentence alone."""
    n = len(rows)
    if bullets < MIN_BULLETS or n < 2 or paid <= 0:
        return {"enough": False, "range": False, "text": NOT_ENOUGH}
    r = returned / paid
    spread = sum((x["returned"] - r * x["paid"]) ** 2 for x in rows)
    se = math.sqrt(n / (n - 1) * spread) / paid
    roi = r - 1
    points = se * 100
    text = (f"ROI {roi * 100:.0f}% ± {points:.0f} points (about two-thirds of the time the true figure is inside that range, if results keep coming from the same game)")
    includes_zero = roi - se <= 0 <= roi + se
    if includes_zero:
        text += ". " + NOT_ENOUGH
    return {"enough": True, "range": True, "roi": roi, "se": se, "se_points": points, "low": roi - se, "high": roi + se, "includes_zero": includes_zero, "text": text}


# ---------- one stored row as JSON ----------
def entry_of(row):
    returned = row["cashed"] + row["bounty"]
    paid = row["bullets"] * (row["buy_in"] + row["fee"])
    return {"id": row["id"], "event_id": row["event_id"], "name": row["name"], "site": row["site"], "game": row["game"], "currency": row["currency"], "day": row["day"],
            "bullets": row["bullets"], "buy_in": row["buy_in"], "fee": row["fee"], "field": row["field"], "place": row["place"], "cashed": row["cashed"],
            "bounty": row["bounty"], "paid": paid, "returned": returned, "net": returned - paid, "note": row["note"], "tags": json.loads(row["tags_json"]),
            "created": row["created"], "edited": row["edited"], "tournament_id": row["tournament_id"], "tournament_site": row["tournament_site"], "origin": row["origin"]}


def event_of(row, entries=None):
    payouts = json.loads(row["payouts_json"]) if row["payouts_json"] else None
    out = {"id": row["id"], "name": row["name"], "site": row["site"], "game": row["game"], "buy_in": row["buy_in"], "fee": row["fee"], "currency": row["currency"],
           "field": row["field"], "payouts": payouts, "created": row["created"], "updated": row["updated"],
           "profile": payout_profile(row["buy_in"], row["fee"], row["field"], payouts)}
    if entries is not None:
        out["entries"] = entries
    return out


def _csv_safe(text):
    """A spreadsheet runs a cell that starts with = + - or @: such a text is written with a leading apostrophe, which the import takes off again."""
    return "'" + text if text[:1] in ("=", "+", "-", "@", "'") else text


def _csv_plain(text):
    return text[1:] if text[:1] == "'" and text[1:2] in ("=", "+", "-", "@", "'") else text


class TrackerService:
    """The tracker of one `played.db`."""

    def __init__(self, history):
        self.history = history
        from . import tourneyimport                           # the proposals and summary files (tourneyimport.py); it needs this module loaded first
        self.tourneys = tourneyimport.TourneyService(self)

    # ---- connections
    def _write(self, work):
        with self.history.lock:
            conn = self.history.connect()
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

    def _read(self, work, empty=None):
        conn = self.history.connect(create=False)
        if conn is None:
            return empty
        try:
            return work(conn)
        except sqlite3.OperationalError:                      # a database held back before migration 19 (only a test holds one back)
            return empty
        finally:
            conn.close()

    def _today(self):
        return self.history.clock().date()

    def _latest(self):
        return self._today() + timedelta(days=1)

    # ---- events
    def _event_row(self, conn, eid):
        row = conn.execute(f"SELECT {EVENT_COLUMNS} FROM tracker_events WHERE id = ?", (eid,)).fetchone()
        if row is None:
            raise TrackerError("That event was not found.")
        return row

    def _event_fields(self, data, old=None):
        """The fields of an event from what was sent (on top of `old` when editing), checked."""
        keep = (lambda k: data[k] if k in data else (old[k] if old is not None else None))
        if "name" not in data and old is None:
            raise TrackerError("An event needs a name")
        name = _text(keep("name"), "name", MAX_NAME, required=True)
        site = _text(keep("site") or "", "site", MAX_LABEL)
        game = _text(keep("game") or "", "game", MAX_LABEL)
        buy_in, fee = _cents(keep("buy_in") if keep("buy_in") is not None else 0, "buy_in"), _cents(keep("fee") if keep("fee") is not None else 0, "fee")
        if buy_in + fee <= 0:
            raise TrackerError("An event needs a buy-in or a fee above 0")
        currency = clean_currency(keep("currency") or "CAD")
        field = _int(keep("field"), "field", 2, MAX_FIELD, optional=True)
        if "payouts" in data:
            raw = data["payouts"]
        else:
            raw = json.loads(old["payouts_json"]) if old is not None and old["payouts_json"] else None
        payouts = clean_payouts(raw, field, buy_in)
        return name, site, game, buy_in, fee, currency, field, payouts

    def events(self, data=None):
        def work(conn):
            counts = {r["event_id"]: r["n"] for r in conn.execute("SELECT event_id, COUNT(*) AS n FROM tracker_entries WHERE event_id IS NOT NULL GROUP BY event_id")}
            rows = conn.execute(f"SELECT {EVENT_COLUMNS} FROM tracker_events ORDER BY name COLLATE NOCASE").fetchall()
            example_added = any(r["name"].lower() == EXAMPLE["name"].lower() for r in rows)
            total = conn.execute("SELECT COUNT(*) FROM tracker_entries").fetchone()[0]
            return {"events": [event_of(r, counts.get(r["id"], 0)) for r in rows], "example": EXAMPLE, "example_added": example_added, "entries_total": total,
                    "currencies": list(CURRENCIES), "definitions": DEFINITIONS, "limits": self.limits()}
        return self._read(work, {"events": [], "example": EXAMPLE, "example_added": False, "entries_total": 0, "currencies": list(CURRENCIES), "definitions": DEFINITIONS,
                                 "limits": self.limits()})

    @staticmethod
    def limits():
        return {"events": MAX_EVENTS, "entries": MAX_ENTRIES, "name": MAX_NAME, "label": MAX_LABEL, "note": MAX_NOTE, "bullets": MAX_BULLETS, "tags": MAX_TAGS, "tag": MAX_TAG,
                "csv_chars": CSV_CHARS, "csv_rows": CSV_ROWS, "min_bullets": MIN_BULLETS, "max_cents": MAX_CENTS}

    def event_save(self, data):
        stamp = self.history._stamp()
        example = data.get("example")
        if example is not None:
            if example is not True or len(data) != 1:
                raise TrackerError("example is only true, on its own")
            data = {**EXAMPLE}
        editing = data.get("id") is not None

        def work(conn):
            old = self._event_row(conn, clean_id(data["id"], "event")) if editing else None
            name, site, game, buy_in, fee, currency, field, payouts = self._event_fields(data, old)
            if conn.execute("SELECT 1 FROM tracker_events WHERE name = ? COLLATE NOCASE AND id IS NOT ?", (name, old["id"] if old else None)).fetchone():
                raise TrackerError("You already have an event with that name.")
            stored = json.dumps(payouts, separators=(",", ":")) if payouts else None
            if old is None:
                if conn.execute("SELECT COUNT(*) FROM tracker_events").fetchone()[0] >= MAX_EVENTS:
                    raise TrackerError(f"You can keep up to {MAX_EVENTS} events")
                eid = secrets.token_hex(8)
                conn.execute(f"INSERT INTO tracker_events ({EVENT_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?)", (eid, name, site, game, buy_in, fee, currency, field, stored, stamp, stamp))
            else:
                eid = old["id"]
                conn.execute("UPDATE tracker_events SET name = ?, site = ?, game = ?, buy_in = ?, fee = ?, currency = ?, field = ?, payouts_json = ?, updated = ? WHERE id = ?",
                             (name, site, game, buy_in, fee, currency, field, stored, stamp, eid))
            linked = 0
            link = data.get("link_entry")
            if link is not None:                                 # "keep this as an event": the entry, and every other unlinked entry of that name, join it
                clean_id(link)
                first = conn.execute("SELECT name, currency FROM tracker_entries WHERE id = ?", (link,)).fetchone()
                if first is None:
                    raise TrackerError("That entry was not found.")
                linked = conn.execute("UPDATE tracker_entries SET event_id = ? WHERE event_id IS NULL AND name = ? COLLATE NOCASE AND currency = ?",
                                      (eid, first["name"], first["currency"])).rowcount
            count = conn.execute("SELECT COUNT(*) FROM tracker_entries WHERE event_id = ?", (eid,)).fetchone()[0]
            return {"event": event_of(self._event_row(conn, eid), count), "linked": linked}
        return self._write(work)

    def event_delete(self, data):
        eid = clean_id(data.get("id"), "event")
        if data.get("confirm") is not True:
            raise TrackerError("Confirm the delete: the event goes, and the entries stay in your log with their own names and amounts.")

        def work(conn):
            self._event_row(conn, eid)
            kept = conn.execute("SELECT COUNT(*) FROM tracker_entries WHERE event_id = ?", (eid,)).fetchone()[0]
            conn.execute("DELETE FROM tracker_events WHERE id = ?", (eid,))
            return {"deleted": eid, "entries_kept": kept}
        return self._write(work)

    # ---- entries
    def _entry_fields(self, conn, data, old=None):
        """The fields of an entry from what was sent (on top of `old` when editing), checked. A new event brings its name, site, game, currency, buy-in and fee unless sent."""
        merged = dict(old) if old is not None else {}
        if "event" in data and data["event"] != merged.get("event_id"):
            if data["event"] is None:
                merged["event_id"] = None
            else:
                ev = self._event_row(conn, clean_id(data["event"], "event"))
                merged["event_id"] = ev["id"]
                for key in ("name", "site", "game", "currency", "buy_in", "fee"):
                    if key not in data:
                        merged[key] = ev[key]
        for key in ("name", "site", "game", "currency", "day", "bullets", "buy_in", "fee", "field", "place", "cashed", "bounty", "note", "tournament_site", "tournament_id"):
            if key in data:
                merged[key] = data[key]
        if "tags" in data:
            merged["tags"] = data["tags"]
        elif old is not None:
            merged["tags"] = json.loads(old["tags_json"])
        if merged.get("name") is None:
            raise TrackerError("An entry needs an event or a name")
        if merged.get("buy_in") is None or merged.get("fee") is None:
            raise TrackerError("An entry needs a buy-in and a fee (0.00 if there is none)")
        day = merged.get("day") if merged.get("day") is not None else self._today().isoformat()
        field = _int(merged.get("field"), "field", 2, MAX_FIELD, optional=True)
        place = _int(merged.get("place"), "place", 1, MAX_FIELD, optional=True)
        if place is not None and field is not None and place > field:
            raise TrackerError("The place cannot be below the last in the field")
        buy_in, fee = _cents(merged["buy_in"], "buy_in"), _cents(merged["fee"], "fee")
        if buy_in + fee <= 0:
            raise TrackerError("An entry needs a buy-in or a fee above 0")
        return {"event_id": merged.get("event_id"), "name": _text(merged["name"], "name", MAX_NAME, required=True), "site": _text(merged.get("site") or "", "site", MAX_LABEL),
                "game": _text(merged.get("game") or "", "game", MAX_LABEL), "currency": clean_currency(merged.get("currency") or "CAD"),
                "day": clean_day(day, "date", self._latest()), "bullets": _int(merged.get("bullets", 1), "bullets", 1, MAX_BULLETS), "buy_in": buy_in, "fee": fee,
                "field": field, "place": place, "cashed": _cents(merged.get("cashed", 0), "cashed"), "bounty": _cents(merged.get("bounty", 0), "bounty"),
                "note": _text(merged.get("note") or "", "note", MAX_NOTE, lines=True), "tags": clean_tags(merged["tags"]) if merged.get("tags") is not None else [],
                "tournament_id": clean_tournament_id(merged.get("tournament_id")),
                "tournament_site": _text(merged.get("tournament_site") or "", "tournament_site", MAX_LABEL) if clean_tournament_id(merged.get("tournament_id")) else "",
                "origin": merged.get("origin") if merged.get("origin") in ORIGINS else ""}

    def _insert_entry(self, conn, f, stamp):
        """One new entry (fields as `_entry_fields` gives them, plus optionally tournament_site, tournament_id and origin); its id."""
        if conn.execute("SELECT COUNT(*) FROM tracker_entries").fetchone()[0] >= MAX_ENTRIES:
            raise TrackerError(f"You can keep up to {MAX_ENTRIES:,} entries")
        eid = secrets.token_hex(8)
        conn.execute(f"INSERT INTO tracker_entries ({ENTRY_COLUMNS}) VALUES ({','.join('?' * 21)})",
                     (eid, f["event_id"], f["name"], f["site"], f["game"], f["currency"], f["day"], f["bullets"], f["buy_in"], f["fee"], f["field"], f["place"], f["cashed"],
                      f["bounty"], f["note"], json.dumps(f["tags"], ensure_ascii=False), stamp, stamp, f.get("tournament_site", ""), f.get("tournament_id", ""), f.get("origin", "")))
        return eid

    def save(self, data):
        stamp = self.history._stamp()
        editing = data.get("id") is not None

        def work(conn):
            old = None
            if editing:
                old = conn.execute(f"SELECT {ENTRY_COLUMNS} FROM tracker_entries WHERE id = ?", (clean_id(data["id"]),)).fetchone()
                if old is None:
                    raise TrackerError("That entry was not found.")
            f = self._entry_fields(conn, data, old)
            if old is None:
                eid = self._insert_entry(conn, f, stamp)
            else:
                eid = old["id"]
                conn.execute("UPDATE tracker_entries SET event_id = ?, name = ?, site = ?, game = ?, currency = ?, day = ?, bullets = ?, buy_in = ?, fee = ?, field = ?, place = ?,"
                             " cashed = ?, bounty = ?, note = ?, tags_json = ?, edited = ?, tournament_site = ?, tournament_id = ? WHERE id = ?",
                             (f["event_id"], f["name"], f["site"], f["game"], f["currency"], f["day"], f["bullets"], f["buy_in"], f["fee"], f["field"], f["place"], f["cashed"],
                              f["bounty"], f["note"], json.dumps(f["tags"], ensure_ascii=False), stamp, f["tournament_site"], f["tournament_id"], eid))
            out = {"entry": entry_of(conn.execute(f"SELECT {ENTRY_COLUMNS} FROM tracker_entries WHERE id = ?", (eid,)).fetchone())}
            if old is None and f["event_id"] is None:             # the first entry for a new name: the page offers to keep it as an event
                known = conn.execute("SELECT 1 FROM tracker_events WHERE name = ? COLLATE NOCASE", (f["name"],)).fetchone()
                earlier = conn.execute("SELECT COUNT(*) FROM tracker_entries WHERE name = ? COLLATE NOCASE AND id != ?", (f["name"], eid)).fetchone()[0]
                out["offer_event"] = not known and not earlier
            return out
        return self._write(work)

    def delete(self, data):
        eid = clean_id(data.get("id"))
        if data.get("confirm") is not True:
            raise TrackerError("Confirm the delete.")

        def work(conn):
            if not conn.execute("DELETE FROM tracker_entries WHERE id = ?", (eid,)).rowcount:
                raise TrackerError("That entry was not found.")
            return {"deleted": eid}
        return self._write(work)

    # ---- reading, with filters
    def _filters(self, data):
        event = data.get("event") or None
        if event is not None:
            event = clean_id(event, "event")
        day_from = clean_day(data["from"], "from") if data.get("from") else None
        day_to = clean_day(data["to"], "to") if data.get("to") else None
        if day_from and day_to and day_from > day_to:
            raise TrackerError("from cannot be after to")
        tag = data.get("tag") or ""
        if type(tag) is not str or len(tag) > MAX_TAG:
            raise TrackerError(f"tag must be text of up to {MAX_TAG} characters")
        currency = data.get("currency") or None
        if currency is not None:
            clean_currency(currency)
        return event, day_from, day_to, tag.strip().lower(), currency

    def _rows(self, conn, filters, currency_free=False):
        """The entries that pass the filters (every currency when none is chosen), as (dict with `_rowid`) in log order."""
        event, day_from, day_to, tag, currency = filters
        if event is not None:
            self._event_row(conn, event)
        out = []
        for row in conn.execute(f"SELECT rowid AS _rowid, {ENTRY_COLUMNS} FROM tracker_entries ORDER BY day, created, rowid"):
            if (event is not None and row["event_id"] != event) or (day_from and row["day"] < day_from) or (day_to and row["day"] > day_to):
                continue
            if currency and row["currency"] != currency:
                continue
            e = entry_of(row)
            if tag and tag not in [t.lower() for t in e["tags"]]:
                continue
            e["_rowid"] = row["_rowid"]
            out.append(e)
        return out

    @staticmethod
    def _main_currency(rows):
        counts = Counter(r["currency"] for r in rows)
        return max(CURRENCIES, key=lambda c: (counts[c], -CURRENCIES.index(c))) if counts else None

    @staticmethod
    def _per_currency(rows):
        counts = Counter(r["currency"] for r in rows)
        return [{"currency": c, "entries": counts[c]} for c in CURRENCIES if counts[c]]

    def listing(self, data):
        offset, limit = data.get("offset", 0), data.get("limit", PAGE)
        if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= MAX_PAGE:
            raise TrackerError(f"offset must be 0 or more and limit from 1 to {MAX_PAGE}")
        filters = self._filters(data)

        def work(conn):
            rows = self._rows(conn, filters)
            newest = list(reversed(rows))
            seen = {}                                      # the tags of the whole log (for the filter), a tag and its other capitals counted together
            for r in self._rows(conn, (None, None, None, "", None)):
                for t in r["tags"]:
                    seen[t.lower()] = (seen[t.lower()][0], seen[t.lower()][1] + 1) if t.lower() in seen else (t, 1)
            return {"entries": [{k: v for k, v in r.items() if k != "_rowid"} for r in newest[offset:offset + limit]], "total": len(rows), "offset": offset, "limit": limit,
                    "currencies": self._per_currency(rows),
                    "tags": [{"tag": t, "count": n} for t, n in sorted(seen.values(), key=lambda kv: (-kv[1], kv[0].lower()))]}
        return self._read(work, {"entries": [], "total": 0, "offset": offset, "limit": limit, "currencies": [], "tags": []})

    def figures(self, data):
        filters = self._filters({**data, "currency": None})            # the currency is chosen after the filters, so the page can offer the others

        def work(conn):
            rows = self._rows(conn, filters)
            currency = data.get("currency") or self._main_currency(rows)
            if currency is not None:
                clean_currency(currency)
            mine = [r for r in rows if r["currency"] == currency]
            out = figures(mine)
            event_row = self._event_row(conn, filters[0]) if filters[0] else None
            profile = None
            if event_row is not None and event_row["currency"] == currency:
                profile = payout_profile(event_row["buy_in"], event_row["fee"], event_row["field"], json.loads(event_row["payouts_json"]) if event_row["payouts_json"] else None)
            out.update({"currency": currency, "currencies": self._per_currency(rows), "definitions": DEFINITIONS, "event": event_row["name"] if event_row else None, "profile": profile})
            return out
        empty = figures([])
        empty.update({"currency": None, "currencies": [], "definitions": DEFINITIONS, "event": None, "profile": None})
        return self._read(work, empty)

    def summary(self, data=None):
        """The HUD tile: this month's entries, net and ROI for the main currency. `has` is false until there is one entry."""
        data = data or {}
        month = data.get("month")
        if month is None:
            month = self._today().strftime("%Y-%m")
        elif type(month) is not str or not MONTH.fullmatch(month) or not "01" <= month[5:] <= "12":
            raise TrackerError("month must be written YYYY-MM")

        def work(conn):
            rows = self._rows(conn, (None, None, None, "", None))
            currency = self._main_currency(rows)
            if currency is None:
                return {"has": False}
            mine = [r for r in rows if r["currency"] == currency and r["day"].startswith(month)]
            f = figures(mine)
            sentence = (f"{plural(f['entries'], 'entry', 'entries')} this month ({currency}), net {money(f['net'])}"
                        + (f", ROI {f['roi'] * 100:.1f}%" if f["roi"] is not None else "") + ".") if f["entries"] else f"No entries this month ({currency})."
            return {"has": True, "month": month, "currency": currency, "entries": f["entries"], "bullets": f["bullets"], "paid": f["paid"], "net": f["net"], "roi": f["roi"],
                    "sentence": sentence, "caution": NOT_ENOUGH if f["bullets"] < MIN_BULLETS else None, "total": len(rows)}
        return self._read(work, {"has": False})

    # ---- ROI tables (docs/TOURNEY_IMPORT_SPEC.md, section 2; the arithmetic is in troi.py)
    def roi(self, data):
        """ROI by buy-in band, site, month and format tag for the entries of one currency, with the filters of `figures`. A range is given from 30 entries, with its method named."""
        seed = data.get("seed", troi.BOOT_SEED)
        if type(seed) is not int or not 0 <= seed <= troi.SEED_MAX:
            raise TrackerError(f"seed must be a whole number from 0 to {troi.SEED_MAX:,}")
        filters = self._filters({**data, "currency": None})

        def work(conn):
            rows = self._rows(conn, filters)
            currency = data.get("currency") or self._main_currency(rows)
            if currency is not None:
                clean_currency(currency)
            events = {}
            for e in conn.execute(f"SELECT {EVENT_COLUMNS} FROM tracker_events"):
                events[e["id"]] = {"field": e["field"], "payouts": json.loads(e["payouts_json"]) if e["payouts_json"] else None, "buy_in": e["buy_in"], "fee": e["fee"],
                                   "currency": e["currency"]}
            mine = [r for r in rows if r["currency"] == currency]
            return {"currency": currency, "currencies": self._per_currency(rows), **troi.tables(mine, events, money, seed), "min_entries": troi.MIN_ENTRIES, "standing": troi.STANDING,
                    "seed": seed, "definitions": ROI_DEFINITIONS}
        return self._read(work, {"currency": None, "currencies": [], **troi.tables([], {}, money), "min_entries": troi.MIN_ENTRIES, "standing": troi.STANDING, "seed": seed,
                                 "definitions": ROI_DEFINITIONS})

    # ---- CSV
    def export(self, data):
        filters = self._filters(data)

        def work(conn):
            out = io.StringIO(newline="")
            writer = csv.writer(out, lineterminator="\n")
            writer.writerow(CSV_COLUMNS)
            rows = self._rows(conn, filters)
            for r in rows:
                writer.writerow([r["day"], _csv_safe(r["name"]), _csv_safe(r["site"]), _csv_safe(r["game"]), r["currency"], r["bullets"], plain_money(r["buy_in"]), plain_money(r["fee"]),
                                 "" if r["field"] is None else r["field"], "" if r["place"] is None else r["place"], plain_money(r["cashed"]), plain_money(r["bounty"]),
                                 _csv_safe("; ".join(r["tags"])), _csv_safe(r["note"])])
            return {"csv": out.getvalue(), "name": f"tournament-results-{self._today().strftime('%Y%m%d')}.csv", "rows": len(rows)}
        return self._read(work, {"csv": ",".join(CSV_COLUMNS) + "\n", "name": f"tournament-results-{self._today().strftime('%Y%m%d')}.csv", "rows": 0})

    def _parse_csv(self, conn, text):
        """(rows to add, refused rows [(line, reason)], total rows). Nothing is written."""
        if type(text) is not str:
            raise TrackerError("csv must be text")
        if len(text) > CSV_CHARS:
            raise TrackerError(f"A file can hold up to {CSV_CHARS:,} characters; this one has {len(text):,}")
        reader = csv.DictReader(io.StringIO(text, newline=""))
        try:
            names = [(h or "").strip().lower() for h in (reader.fieldnames or [])]
        except csv.Error as e:
            raise TrackerError(f"That is not a CSV file: {e}") from None
        if not names:
            raise TrackerError("The file is empty")
        for needed in ("date", "event"):
            if needed not in names:
                raise TrackerError(f"The first row must name the columns, and it needs a '{needed}' column. Columns it can use: {', '.join(CSV_COLUMNS)}")
        reader.fieldnames = names
        events = {r["name"].lower(): r for r in conn.execute(f"SELECT {EVENT_COLUMNS} FROM tracker_events")}
        have = Counter(self._key(entry_of(r)) for r in conn.execute(f"SELECT {ENTRY_COLUMNS} FROM tracker_entries"))
        seen, good, refused, total = Counter(), [], [], 0
        try:
            for raw in reader:
                if not any((v or "").strip() for k, v in raw.items() if k is not None and isinstance(v, str)):
                    continue
                total += 1
                if total > CSV_ROWS:
                    raise TrackerError(f"Import up to {CSV_ROWS:,} rows at a time")
                line = reader.line_num
                try:
                    entry = self._csv_row(raw, events)
                except TrackerError as e:
                    refused.append((line, str(e)))
                    continue
                key = self._key(entry)
                seen[key] += 1
                if seen[key] <= have[key]:
                    refused.append((line, "Already in your log"))
                    continue
                good.append((line, entry))
        except csv.Error as e:
            raise TrackerError(f"That is not a CSV file: {e}") from None
        return good, refused, total

    @staticmethod
    def _key(e):
        return (e["day"], e["name"].lower(), e["currency"], e["bullets"], e["buy_in"], e["fee"], e["field"], e["place"], e["cashed"], e["bounty"], e["note"],
                tuple(e["tags"] if type(e["tags"]) is list else json.loads(e["tags"])))

    def _csv_row(self, raw, events):
        cell = lambda k: (raw.get(k) or "").strip() if isinstance(raw.get(k), str) else ""
        text = lambda k: _csv_plain(raw.get(k) or "") if isinstance(raw.get(k), str) else ""
        name = text("event").strip()
        if not name:
            raise TrackerError("No event name")
        if len(name) > MAX_NAME:
            raise TrackerError(f"The event name is over {MAX_NAME} characters")
        ev = events.get(name.lower())

        def whole(key, low, high, default=None):
            v = cell(key)
            if not v:
                return default
            if not re.fullmatch(r"\d{1,9}", v) or not low <= int(v) <= high:
                raise TrackerError(f"{key} must be a whole number from {low:,} to {high:,}")
            return int(v)

        def amount(key, default=None):
            v = cell(key)
            if not v:
                return default
            c = parse_cents(v)
            if c is None or c > MAX_CENTS:
                raise TrackerError(f"{key} must be an amount like 25.00")
            return c
        try:
            day = clean_day(cell("date"), "date", self._latest())
            buy_in, fee = amount("buy_in", ev["buy_in"] if ev else None), amount("fee", ev["fee"] if ev else None)
            if buy_in is None or fee is None:
                raise TrackerError("No buy-in or fee, and no event of that name to take them from")
            if buy_in + fee <= 0:
                raise TrackerError("The buy-in or the fee must be above 0")
            currency = cell("currency").upper() or (ev["currency"] if ev else "CAD")
            clean_currency(currency)
            field, place = whole("field", 2, MAX_FIELD), whole("place", 1, MAX_FIELD)
            if field is not None and place is not None and place > field:
                raise TrackerError("The place is below the last in the field")
            tags = clean_tags([t for t in (text("tags").split(";")) if t.strip()])
            return {"event_id": ev["id"] if ev else None, "name": name, "site": _text(text("site") or (ev["site"] if ev else ""), "site", MAX_LABEL),
                    "game": _text(text("game") or (ev["game"] if ev else ""), "game", MAX_LABEL), "currency": currency, "day": day, "bullets": whole("bullets", 1, MAX_BULLETS, 1),
                    "buy_in": buy_in, "fee": fee, "field": field, "place": place, "cashed": amount("cashed", 0), "bounty": amount("bounty", 0),
                    "note": _text(text("note"), "note", MAX_NOTE, lines=True), "tags": tags}
        except TrackerError:
            raise
        except ValueError as e:
            raise TrackerError(str(e)) from None

    def import_preview(self, data):
        """What a file would add and what it would refuse, with the reasons. Nothing is written."""
        conn = self.history.connect()
        try:
            good, refused, total = self._parse_csv(conn, data.get("csv"))
            room = MAX_ENTRIES - conn.execute("SELECT COUNT(*) FROM tracker_entries").fetchone()[0]
        finally:
            conn.close()
        return {"rows": total, "will_add": len(good), "refused_count": len(refused), "over_limit": max(0, len(good) - room),
                "add": [{"line": ln, **{k: e[k] for k in ("day", "name", "currency", "bullets", "buy_in", "fee", "field", "place", "cashed", "bounty")}} for ln, e in good[:CSV_SHOWN]],
                "refused": [{"line": ln, "reason": why} for ln, why in refused[:CSV_SHOWN]], "truncated": len(good) > CSV_SHOWN or len(refused) > CSV_SHOWN}

    def import_commit(self, data):
        if data.get("confirm") is not True:
            raise TrackerError("Confirm the import after reading the preview.")
        stamp = self.history._stamp()

        def work(conn):
            good, refused, total = self._parse_csv(conn, data.get("csv"))
            if not good:
                raise TrackerError("Nothing to import: no row passed the checks.")
            if conn.execute("SELECT COUNT(*) FROM tracker_entries").fetchone()[0] + len(good) > MAX_ENTRIES:
                raise TrackerError(f"That would take your log past {MAX_ENTRIES:,} entries")
            for _, f in good:
                self._insert_entry(conn, f, stamp)
            return {"added": len(good), "refused": len(refused), "rows": total}
        return self._write(work)

    # ---- the account's own export
    def csv_tables(self, conn):
        """(events csv, entries csv) of everything, for the account's export."""
        out = []
        for table, columns in (("tracker_events", EVENT_COLUMNS), ("tracker_entries", ENTRY_COLUMNS)):
            buf = io.StringIO(newline="")
            writer = csv.writer(buf, lineterminator="\n")
            names = [c.strip() for c in columns.split(",")]
            writer.writerow(names)
            writer.writerows([tuple(r) for r in conn.execute(f"SELECT {columns} FROM {table} ORDER BY created, id")])
            out.append(buf.getvalue())
        return out

    # ---- variance (docs/ROI_SIM_SPEC.md; the arithmetic is in tvariance.py)
    VARIANCE_KEY = "tracker_variance"
    QUICK_SHOWN = 300                                     # places a quick fill writes into the text box (a longer table is used whole by the answer, and the page says so)

    def variance_run(self, data):
        """The model's answer for numbers typed in. Pure arithmetic: it reads nothing of the account, and the server runs it as a CPU-slot job."""
        try:
            return tvariance.run(data)
        except tvariance.VarianceError as e:
            raise TrackerError(str(e)) from None

    def variance_defaults(self, data):
        """The site's payout table for a field (the quick fill), as text when it is short enough for the box."""
        try:
            if type(data) is not dict or type(data.get("buy_in")) is not int or not 0 < data["buy_in"] <= MAX_CENTS:
                raise tvariance.VarianceError("buy_in must be whole cents above 0")
            field = data.get("field")
            if type(field) is not int or not 2 <= field <= tvariance.MAX_FIELD:
                raise tvariance.VarianceError(f"field must be a whole number from 2 to {tvariance.MAX_FIELD:,}")
            prizes = tvariance.quick_payouts(field, data["buy_in"], data.get("top_percent"))
        except tvariance.VarianceError as e:
            raise TrackerError(str(e)) from None
        shown = len(prizes) <= self.QUICK_SHOWN
        return {"places": len(prizes), "first": prizes[0], "last": prizes[-1], "total": sum(prizes), "text": tvariance.prize_text(prizes) if shown else "",
                "text_shown": shown, "note": f"{len(prizes):,} places paid" + ("" if shown else "; the table is too long for the box, so the answer uses it whole")}

    def variance_prefill(self, data):
        """What the log can fill in: the events that have a field size and payouts (usable for 'Use this event') and the results so far for an event (or for the whole log in its
        main currency): entries (bullets), entries with a cash, total returned and total paid, in cents."""
        event = clean_id(data["event"], "event") if data.get("event") else None

        def work(conn):
            events = []
            for r in conn.execute(f"SELECT {EVENT_COLUMNS} FROM tracker_events ORDER BY name COLLATE NOCASE"):
                payouts = json.loads(r["payouts_json"]) if r["payouts_json"] else None
                usable = bool(r["field"] and payouts and r["buy_in"] > 0)
                item = {"id": r["id"], "name": r["name"], "buy_in": r["buy_in"], "fee": r["fee"], "currency": r["currency"], "field": r["field"], "usable": usable}
                if usable:
                    prizes = tourney.prize_amounts(payouts["values"], r["buy_in"] * r["field"]) if payouts["kind"] == "percent" else list(payouts["values"])
                    item["places"] = len(prizes)
                    item["payouts_text"] = tvariance.prize_text(prizes)
                events.append(item)
            rows = self._rows(conn, (event, None, None, "", None))
            currency = None
            if event is not None:
                currency = self._event_row(conn, event)["currency"]
            else:
                currency = self._main_currency(rows)
            mine = [r for r in rows if r["currency"] == currency]
            actual = None
            if mine:
                actual = {"entries": sum(r["bullets"] for r in mine), "cashes": sum(1 for r in mine if r["cashed"] > 0), "returned": sum(r["returned"] for r in mine),
                          "paid": sum(r["paid"] for r in mine), "currency": currency, "logged_entries": len(mine)}
            return {"events": events, "actual": actual}
        return self._read(work, {"events": [], "actual": None})

    def variance_save(self, data):
        """Save these assumptions (the form's inputs, not the results): a small JSON in the account's `meta` table. Nothing is stored unless this is pressed."""
        a = data.get("assumptions")
        if type(a) is not dict:
            raise TrackerError("assumptions must be the form's inputs")
        keep = {k: a[k] for k in ("buy_in", "fee", "field", "currency", "roi", "unit", "payouts_text", "top_percent", "entries", "seed") if k in a}
        try:
            tvariance.clean_request(keep)
        except tvariance.VarianceError as e:
            raise TrackerError(str(e)) from None
        text = json.dumps(keep, separators=(",", ":"))
        if len(text) > 200_000:
            raise TrackerError("Those assumptions are too large to keep")
        stamp = self.history._stamp()
        self._write(lambda conn: conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (self.VARIANCE_KEY, json.dumps({"saved": stamp, "assumptions": keep}))))
        return {"saved": stamp, "assumptions": keep}

    def variance_load(self, data=None):
        def work(conn):
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (self.VARIANCE_KEY,)).fetchone()
            return json.loads(row["value"]) if row else {"saved": None, "assumptions": None}
        return self._read(work, {"saved": None, "assumptions": None})

    def variance_forget(self, data=None):
        gone = self._write(lambda conn: conn.execute("DELETE FROM meta WHERE key = ?", (self.VARIANCE_KEY,)).rowcount)
        return {"forgotten": bool(gone)}

    def handle(self, path, data):
        name = path[len("/api/tracker/"):]
        if type(data) is not dict:
            raise TrackerError("A JSON object is needed")
        routes = {"events": self.events, "event-save": self.event_save, "event-delete": self.event_delete, "list": self.listing, "save": self.save, "delete": self.delete,
                  "figures": self.figures, "export": self.export, "import-preview": self.import_preview, "import-commit": self.import_commit, "summary": self.summary,
                  "variance/run": self.variance_run, "variance/defaults": self.variance_defaults, "variance/prefill": self.variance_prefill, "variance/save": self.variance_save,
                  "variance/load": self.variance_load, "variance/forget": self.variance_forget, "roi": self.roi,
                  "tourneys/find": self.tourneys.find, "tourneys/add": self.tourneys.add, "tourneys/add-no-cash": self.tourneys.add_no_cash, "tourneys/dismiss": self.tourneys.dismiss,
                  "tourneys/result": self.tourneys.result}
        if name not in routes:
            raise ValueError("Unknown operation")
        return routes[name](data)


def plural(n, one, many):
    return f"{n} {one if n == 1 else many}"
