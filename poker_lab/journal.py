"""The hand journal (docs/JOURNAL_SPEC.md): the person's own words about hands they played. An entry belongs to one played hand and, optionally, to one
moment in it. The three kinds are Spider sense (something stood out), Unforgettable mistake (to be remembered) and Note. The site never judges an entry, never
rewrites it and never grades a play: it stores the text it was given and returns the same text.

* Entries live in the `journal` table of `played.db` (migration 18) and go with their hand. They are private to the account: nothing here is read by the feed, the
  site's totals or an admin page, and an export leaves them out unless the person asks for them (`prepare_copy`).
* `step` is the frame number of the hand's replay (the number the Hands tab's step list and `Step n of m` use, counted from 0). The street and a short label of the
  moment are kept beside it, worked out from the replay when the entry is saved, so an entry still reads if the replay changes later.
* "Mark this spot" at a table keeps its marks in memory, keyed by the id of the hand in progress, until the hand is recorded; then each becomes a Spider sense entry
  with no text at the step it was made on (`PlayHistory` tells `_hook` when a live hand is completed or abandoned). A hand that is never recorded drops its marks.
"""
import csv
import io
import json
import re
import secrets
import sqlite3
import threading
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from . import hands
from .hands import HandError

KINDS = ("spider", "mistake", "note")
KIND_NAMES = {"spider": "Spider sense", "mistake": "Unforgettable mistake", "note": "Note"}
MAX_TEXT = 4000                   # characters of one entry
MAX_TAGS = 8                      # tags on one entry
MAX_TAG = 24                      # characters of one tag
MAX_LABEL = 80                    # characters of the label of a moment
REREAD_DAYS = 14                  # a mistake not re-read for this long is mentioned on the HUD
PAGE = 25                         # entries to a page of the journal page, by default
MAX_PAGE = 100
MAX_PINNED = 500                  # unforgettable mistakes sent with the first page
MAX_MARK_HANDS = 64               # hands in progress whose marks are kept in memory
MAX_MARKS = 50                    # marks on one hand in progress
ENTRY_ID = re.compile(r"[0-9a-f]{16}")
STAMP = "%Y-%m-%dT%H:%M:%SZ"
COLUMNS = "id, hand_id, kind, step, step_street, step_label, body, tags_json, created, edited, last_reread"


class JournalError(HandError):
    pass


# ---------- checking what the page sends ----------
def clean_kind(value):
    if type(value) is not str or value not in KINDS:
        raise JournalError("kind must be one of: " + ", ".join(KINDS))
    return value


def clean_text(value):
    """The text exactly as given (0 to 4,000 characters). It is never trimmed, escaped or interpreted."""
    if type(value) is not str:
        raise JournalError("text must be text")
    if len(value) > MAX_TEXT:
        raise JournalError(f"An entry can be up to {MAX_TEXT:,} characters; this one has {len(value):,}")
    return value


def clean_tags(value):
    """A list of up to 8 tags of 1 to 24 characters each (surrounding spaces dropped, repeats ignoring case dropped)."""
    if value is None:
        return []
    if type(value) is not list:
        raise JournalError("tags must be a list")
    out = []
    for tag in value:
        if type(tag) is not str:
            raise JournalError("A tag must be text")
        tag = tag.strip()
        if not 1 <= len(tag) <= MAX_TAG:
            raise JournalError(f"A tag must be 1 to {MAX_TAG} characters")
        if tag.lower() not in [t.lower() for t in out]:
            out.append(tag)
    if len(out) > MAX_TAGS:
        raise JournalError(f"An entry can have up to {MAX_TAGS} tags")
    return out


def _clean_id(value):
    if type(value) is not str or not ENTRY_ID.fullmatch(value):
        raise JournalError("That entry was not found.")
    return value


def _page(data):
    offset, limit = data.get("offset", 0), data.get("limit", PAGE)
    if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= MAX_PAGE:
        raise JournalError(f"offset must be 0 or more and limit from 1 to {MAX_PAGE}")
    return offset, limit


# ---------- a moment in a hand, in words ----------
def _money(value):
    return f"{value:,}" if type(value) is int else str(value)


def moment(frames, step, hero_seat):
    """(street, label) of frame `step` of a replay. The label says what the person was looking at, from the action alone (no names, no cards, no verdict):
    "Turn, facing a bet of 1,200", "Flop, your raise to 30", "The deal", "River dealt"."""
    frame = frames[step]
    street = str(frame.get("street") or "")
    d = frame.get("decision") or None
    if d:
        action, amount = str(d.get("action") or ""), d.get("amount")
        mine = frame.get("actor") == hero_seat
        sized = {"bet": "bet of", "raise": "raise to", "call": "call of", "all-in": "all-in of"}.get(action)
        if mine:
            what = f"your {sized} {_money(amount)}" if sized and amount else f"your {action}"
        elif action == "all-in":
            what = f"facing an all-in of {_money(amount)}"
        elif action in ("bet", "raise"):
            what = f"facing a {sized} {_money(amount)}"
        else:
            what = f"after a {action}" if action else "after an action"
        label = f"{street}, {what}"
    elif frame.get("result"):
        label = "End of the hand"
    elif step == 0:
        label = "The deal"
    else:
        label = f"{street} dealt"
    return street, label[:MAX_LABEL]


def entry_of(row, hand=None):
    """The JSON of one stored entry (`hand` adds where the hand is, for the page's links)."""
    out = {"id": row["id"], "hand_id": row["hand_id"], "kind": row["kind"], "kind_name": KIND_NAMES.get(row["kind"], row["kind"]), "step": row["step"],
           "street": row["step_street"], "label": row["step_label"], "text": row["body"], "tags": json.loads(row["tags_json"]),
           "created": row["created"], "edited": row["edited"], "last_reread": row["last_reread"]}
    if hand is not None:
        out.update(hand)
    return out


def counts(history):
    """{hand id: number of entries} for the hands that have any (the Played list marks them)."""
    conn = history.connect(create=False)
    if conn is None:
        return {}
    try:
        return {r["hand_id"]: r["n"] for r in conn.execute("SELECT hand_id, COUNT(*) AS n FROM journal GROUP BY hand_id")}
    except sqlite3.OperationalError:                       # a database held back before migration 18 (only a test holds one back)
        return {}
    finally:
        conn.close()


def of_hand(history, hand_id):
    """The entries of one hand, in step order, as plain dicts (kind, moment and the person's own words): what the coach's hand walk-through shows back to the person.
    Nothing from here goes into a write-up request, a digest or anything shared."""
    conn = history.connect(create=False)
    if conn is None:
        return []
    try:
        rows = conn.execute(f"SELECT {COLUMNS} FROM journal WHERE hand_id = ? ORDER BY COALESCE(step, -1), created, rowid", (hand_id,)).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [{k: v for k, v in entry_of(r).items() if k in ("kind", "kind_name", "step", "label", "text", "tags")} for r in rows]


def prepare_copy(path, include):
    """An export's copy of the database: its journal entries are removed (and overwritten, not just unlinked) unless `include`. Returns how many it holds."""
    conn = sqlite3.connect(path, isolation_level=None)
    try:
        if not include and any(c[1] == "notes" for c in conn.execute("PRAGMA table_info(sessions)")) \
                and conn.execute("SELECT 1 FROM sessions WHERE notes != '' LIMIT 1").fetchone():
            conn.execute("PRAGMA secure_delete = ON")                   # the free-text note on a session (session review page) is as private as a journal entry
            conn.execute("UPDATE sessions SET notes = ''")
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'journal'").fetchone():
            return 0
        if include:
            return conn.execute("SELECT COUNT(*) FROM journal").fetchone()[0]
        if conn.execute("SELECT 1 FROM journal LIMIT 1").fetchone():
            conn.execute("PRAGMA secure_delete = ON")
            conn.execute("DELETE FROM journal")
            conn.execute("VACUUM")
        return 0
    finally:
        conn.close()


def entries_csv(conn):
    """Every entry as CSV (for an export the person asked to include them in)."""
    out = io.StringIO()
    writer = csv.writer(out)
    columns = ("id", "hand_id", "kind", "step", "step_street", "step_label", "body", "tags_json", "created", "edited", "last_reread")
    writer.writerow(columns)
    writer.writerows([tuple(r) for r in conn.execute(f"SELECT {', '.join(columns)} FROM journal ORDER BY created, rowid")])
    return out.getvalue()


def reminder(stale):
    """The one line on the HUD, or None when nothing is waiting."""
    if not stale:
        return None
    if stale == 1:
        return "1 mistake you wanted to remember has not been re-read in two weeks"
    return f"{stale} mistakes you wanted to remember have not been re-read in two weeks"


class JournalService:
    """The journal of one `played.db`. `target(token)` (the lab's journal_target) says which hand a table is playing: (history session id, hand id)."""

    def __init__(self, history, target=None):
        self.history = history
        self.target = target
        self.marks = OrderedDict()                          # id of a hand in progress -> {"sid", "steps": [frame numbers]}
        self.lock = threading.Lock()
        history.hooks.append(self._hook)

    # ---- the hand an entry belongs to
    def _hand(self, session, hand):
        """The stored hand, or an 'Unknown hand' error. A hand still being played cannot be written about."""
        sid, hid = self.history._sid(session), self.history._hid(hand)
        conn = self.history.connect(create=False)
        row = None
        if conn is not None:
            try:
                row = conn.execute("SELECT id, status FROM hands WHERE session_id = ? AND id = ?", (sid, hid)).fetchone()
            finally:
                conn.close()
        if row is None:
            raise HandError("Unknown hand")
        if row["status"] == "live":
            raise JournalError("This hand is still being played. Write about it once it has ended.")
        return sid, hid

    def _replay(self, sid, hid):
        """(frames of the replay, the hero's seat) of a stored hand (no equity work, the cards are not read)."""
        stored = self.history.load(sid, hid)
        record = {k: v for k, v in stored.items() if k != "played"}
        hero = stored["played"]["hero"]
        seat = next((i for i, p in enumerate(record["players"]) if p["name"] == hero), None)
        return hands.replay(record, with_equity=False)["frames"], seat

    def _where(self, conn, hid):
        row = conn.execute("SELECT session_id, seq, game, played_at, meta_json FROM hands WHERE id = ?", (hid,)).fetchone()
        return self._hand_info(hid, row)

    @staticmethod
    def _hand_info(hid, row):
        meta = json.loads(row["meta_json"])
        return {"session": row["session_id"], "hand": hid, "n": row["seq"], "game": row["game"], "game_name": meta.get("game_name", row["game"]),
                "time": row["played_at"], "hero_cards": meta.get("hero_cards", [])}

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
        finally:
            conn.close()

    # ---- saving, editing, deleting
    def save(self, data):
        stamp = self.history._stamp()
        if data.get("id") is not None:
            return self._edit(data, stamp)
        sid, hid = self._hand(data.get("session"), data.get("hand"))
        kind = clean_kind(data.get("kind"))
        text, tags = clean_text(data.get("text", "")), clean_tags(data.get("tags"))
        step, street, label = self._moment(sid, hid, data.get("step"))
        eid = secrets.token_hex(8)

        def work(conn):
            conn.execute("INSERT INTO journal (id, hand_id, kind, step, step_street, step_label, body, tags_json, created, edited) VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (eid, hid, kind, step, street, label, text, json.dumps(tags, ensure_ascii=False), stamp, stamp))
            return entry_of(conn.execute(f"SELECT {COLUMNS} FROM journal WHERE id = ?", (eid,)).fetchone(), self._where(conn, hid))
        return {"entry": self._write(work)}

    def _moment(self, sid, hid, step):
        """(step, street, label) for the `step` an entry names: null or absent is the whole hand."""
        if step is None:
            return None, "", ""
        if type(step) is not int or step < 0:
            raise JournalError("step must be a frame number of the hand, or null for the whole hand")
        frames, seat = self._replay(sid, hid)
        if step >= len(frames):
            raise JournalError(f"This hand has {len(frames)} steps; step {step} is not one of them")
        street, label = moment(frames, step, seat)
        return step, street, label

    def _edit(self, data, stamp):
        eid = _clean_id(data.get("id"))

        def work(conn):
            row = conn.execute(f"SELECT {COLUMNS} FROM journal WHERE id = ?", (eid,)).fetchone()
            if row is None:
                raise JournalError("That entry was not found.")
            kind = clean_kind(data["kind"]) if "kind" in data else row["kind"]
            text = clean_text(data["text"]) if "text" in data else row["body"]
            tags = clean_tags(data["tags"]) if "tags" in data else json.loads(row["tags_json"])
            step, street, label = row["step"], row["step_street"], row["step_label"]
            if "step" in data and data["step"] != row["step"]:
                hand = conn.execute("SELECT session_id FROM hands WHERE id = ?", (row["hand_id"],)).fetchone()
                step, street, label = self._moment(hand["session_id"], row["hand_id"], data["step"])
            conn.execute("UPDATE journal SET kind = ?, step = ?, step_street = ?, step_label = ?, body = ?, tags_json = ?, edited = ? WHERE id = ?",
                         (kind, step, street, label, text, json.dumps(tags, ensure_ascii=False), stamp, eid))
            return entry_of(conn.execute(f"SELECT {COLUMNS} FROM journal WHERE id = ?", (eid,)).fetchone(), self._where(conn, row["hand_id"]))
        return {"entry": self._write(work)}

    def delete(self, data):
        eid = _clean_id(data.get("id"))

        def work(conn):
            if not conn.execute("DELETE FROM journal WHERE id = ?", (eid,)).rowcount:
                raise JournalError("That entry was not found.")
            return {"deleted": eid}
        return self._write(work)

    def reread(self, data):
        """Mark an unforgettable mistake as re-read now."""
        eid = _clean_id(data.get("id"))
        stamp = self.history._stamp()

        def work(conn):
            row = conn.execute(f"SELECT {COLUMNS} FROM journal WHERE id = ?", (eid,)).fetchone()
            if row is None:
                raise JournalError("That entry was not found.")
            if row["kind"] != "mistake":
                raise JournalError("Only an unforgettable mistake is marked as re-read")
            conn.execute("UPDATE journal SET last_reread = ? WHERE id = ?", (stamp, eid))
            return {"entry": entry_of(conn.execute(f"SELECT {COLUMNS} FROM journal WHERE id = ?", (eid,)).fetchone(), self._where(conn, row["hand_id"]))}
        return self._write(work)

    # ---- reading
    def for_hand(self, data):
        sid, hid = self.history._sid(data.get("session")), self.history._hid(data.get("id"))

        def work(conn):
            if not conn.execute("SELECT 1 FROM hands WHERE session_id = ? AND id = ?", (sid, hid)).fetchone():
                raise HandError("Unknown hand")
            rows = conn.execute(f"SELECT {COLUMNS} FROM journal WHERE hand_id = ? ORDER BY COALESCE(step, -1), created, rowid", (hid,)).fetchall()
            where = self._where(conn, hid)
            return {"entries": [entry_of(r, where) for r in rows]}
        return self._read(work, None) or self._unknown()

    @staticmethod
    def _unknown():
        raise HandError("Unknown hand")

    def listing(self, data):
        """The journal page: filters (kind, tag, game, text), a page of entries newest first, counts per kind for those filters, and on the first page every
        unforgettable mistake, oldest first."""
        offset, limit = _page(data)
        kind, tag, game, text = data.get("kind") or "", data.get("tag") or "", data.get("game") or "", data.get("text") or ""
        if kind and kind not in KINDS:
            raise JournalError("kind must be one of: " + ", ".join(KINDS))
        for name, value, size in (("tag", tag, MAX_TAG), ("game", game, 40), ("text", text, 100)):
            if type(value) is not str or len(value) > size:
                raise JournalError(f"{name} must be text of up to {size} characters")
        needle, wanted = text.strip().lower(), tag.strip().lower()

        def work(conn):
            rows = conn.execute(f"SELECT j.{COLUMNS.replace(', ', ', j.')}, h.session_id, h.seq, h.game, h.played_at, h.meta_json FROM journal j JOIN hands h ON h.id = j.hand_id"
                                + (" WHERE h.game = ?" if game else "") + " ORDER BY j.created DESC, j.rowid DESC", (game,) if game else ()).fetchall()
            fits = []
            for r in rows:
                tags = json.loads(r["tags_json"])
                if wanted and wanted not in [t.lower() for t in tags]:
                    continue
                if needle and needle not in (r["body"] + "\n" + r["step_label"] + "\n" + " ".join(tags)).lower():
                    continue
                fits.append(r)
            per = {k: sum(1 for r in fits if r["kind"] == k) for k in KINDS}
            shown = [r for r in fits if not kind or r["kind"] == kind]
            make = lambda r: entry_of(r, self._hand_info(r["hand_id"], r))
            out = {"entries": [make(r) for r in shown[offset:offset + limit]], "total": len(shown), "offset": offset, "limit": limit,
                   "counts": {**per, "all": len(fits)}}
            if offset == 0:                                 # the ones to re-read: all of them, whatever the filters, oldest first
                old = conn.execute(f"SELECT j.{COLUMNS.replace(', ', ', j.')}, h.session_id, h.seq, h.game, h.played_at, h.meta_json FROM journal j JOIN hands h ON h.id = j.hand_id"
                                   " WHERE j.kind = 'mistake' ORDER BY j.created, j.rowid LIMIT ?", (MAX_PINNED,)).fetchall()
                out["pinned"] = [make(r) for r in old]
            games = conn.execute("SELECT DISTINCT h.game FROM journal j JOIN hands h ON h.id = j.hand_id ORDER BY h.game").fetchall()
            out["games"] = [{"key": g["game"], "name": hands.VARIANTS[g["game"]].name if g["game"] in hands.VARIANTS else g["game"]} for g in games]
            return out
        empty = {"entries": [], "total": 0, "offset": offset, "limit": limit, "counts": {**{k: 0 for k in KINDS}, "all": 0}, "games": [],
                 **({"pinned": []} if offset == 0 else {})}
        return self._read(work, empty)

    def tags(self, data=None):
        def work(conn):
            seen = {}
            for r in conn.execute("SELECT tags_json FROM journal"):
                for tag in json.loads(r["tags_json"]):
                    low = tag.lower()
                    seen[low] = (seen[low][0], seen[low][1] + 1) if low in seen else (tag, 1)
            return {"tags": [{"tag": t, "count": n} for t, n in sorted(seen.values(), key=lambda v: (-v[1], v[0].lower()))]}
        return self._read(work, {"tags": []})

    def summary(self, data=None):
        """Counts for the HUD: per kind, and the unforgettable mistakes not re-read for 14 days (counted from the day they were written when never re-read)."""
        cutoff = (self.history.clock().astimezone(timezone.utc) - timedelta(days=REREAD_DAYS)).strftime(STAMP)

        def work(conn):
            per = {k: 0 for k in KINDS}
            for r in conn.execute("SELECT kind, COUNT(*) AS n FROM journal GROUP BY kind"):
                per[r["kind"]] = r["n"]
            stale = conn.execute("SELECT COUNT(*) FROM journal WHERE kind = 'mistake' AND COALESCE(last_reread, created) <= ?", (cutoff,)).fetchone()[0]
            return {**per, "all": sum(per.values()), "stale": stale, "stale_days": REREAD_DAYS, "sentence": reminder(stale)}
        return self._read(work, {**{k: 0 for k in KINDS}, "all": 0, "stale": 0, "stale_days": REREAD_DAYS, "sentence": None})

    # ---- marks made at a table
    def _live(self, data):
        if self.target is None:
            raise JournalError("Marking a spot is not available here.")
        sid, hid = self.target(data.get("token"))
        stored = self.history.load(sid, hid)
        if stored["played"].get("status") != "live":                              # left behind (abandoned) or already recorded
            raise JournalError("There is no hand in progress to mark.")
        record = {k: v for k, v in stored.items() if k != "played"}
        step = len(hands.replay(record, with_equity=False)["frames"]) - 1          # the moment on the table now: the last frame of the hand so far
        return sid, hid, step

    def mark(self, data):
        sid, hid, step = self._live(data)
        with self.lock:
            held = self.marks.setdefault(hid, {"sid": sid, "steps": []})
            self.marks.move_to_end(hid)
            while len(self.marks) > MAX_MARK_HANDS:
                self.marks.popitem(last=False)
            already = step in held["steps"]
            if not already:
                if len(held["steps"]) >= MAX_MARKS:
                    raise JournalError(f"A hand can hold {MAX_MARKS} marks")
                held["steps"].append(step)
            return {"marked": True, "already": already, "step": step, "count": len(held["steps"])}

    def unmark(self, data):
        sid, hid, step = self._live(data)
        with self.lock:
            held = self.marks.get(hid)
            removed = bool(held) and step in held["steps"]
            if removed:
                held["steps"].remove(step)
                if not held["steps"]:
                    self.marks.pop(hid, None)
            return {"marked": False, "removed": removed, "step": step, "count": len(held["steps"]) if held and hid in self.marks else 0}

    def pending(self, hid):
        """The frame numbers marked on a hand still in progress."""
        with self.lock:
            return list(self.marks.get(hid, {}).get("steps", []))

    def _hook(self, event, sid, hid, result):
        """From PlayHistory: a live hand was completed (its marks become entries at the steps they were made on) or abandoned (its marks are dropped)."""
        with self.lock:
            held = self.marks.pop(hid, None)
        if event != "recorded" or not held or not held["steps"]:
            return
        frames, seat = self._replay(sid, hid)
        stamp = self.history._stamp()

        def work(conn):
            for step in sorted(held["steps"]):
                if step >= len(frames):
                    step = len(frames) - 1
                street, label = moment(frames, step, seat)
                conn.execute("INSERT INTO journal (id, hand_id, kind, step, step_street, step_label, body, tags_json, created, edited) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (secrets.token_hex(8), hid, "spider", step, street, label, "", "[]", stamp, stamp))
        self._write(work)

    # ---- routes
    def handle(self, path, data):
        name = path[len("/api/journal/"):]
        if type(data) is not dict:
            raise JournalError("A JSON object is needed")
        if name == "list":
            return self.listing(data)
        if name == "for-hand":
            return self.for_hand(data)
        if name == "save":
            return self.save(data)
        if name == "delete":
            return self.delete(data)
        if name == "reread":
            return self.reread(data)
        if name == "tags":
            return self.tags(data)
        if name == "mark":
            return self.mark(data)
        if name == "unmark":
            return self.unmark(data)
        if name == "summary":
            return self.summary(data)
        raise ValueError("Unknown operation")
