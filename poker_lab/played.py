"""Played-hand history: every hand finished on the Play tab (and in Hands-tab practice and the Design tab's
"Play a hand") is saved as a normal hand record that `hands.replay` can replay exactly.

Everything lives in one SQLite database, `<out>/played.db` (schema: `schemas/played.sql`), kept apart from the curated
Hand library (`hands/`). The earlier layout, `played/<session-id>/<nnnn>-<hex>.json`, is imported once and then left alone.

Nothing here is a solver result. Every hand is replayed once before it is stored, and a hand whose replay does
not reproduce the payoffs it was played to is refused, so what is on disk is always something the viewer can show.
"""
import csv
import gzip
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import zlib
from datetime import datetime, timezone
from pathlib import Path

from . import hands as hands_module
from . import handmath, mixed, researchhands
from .hands import HandError, replay

SESSION_ID = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
HAND_ID = re.compile(r"\d{4,6}-[0-9a-f]{6}")
DEFAULT_HERO = "You"
KINDS = ("play", "practice", "design")
ANNOTATION_KIND = re.compile(r"deck|rabbit|rerun-(1|3|10|100)")
KIND_NAMES = {"play": "Play tab", "practice": "Hands-tab practice", "design": "Design tab", "import": "Imported hand history"}
RANKS = "AKQJT98765432"
MAX_FLAG_WORK = 10            # hands whose Decision maths may be worked out in one request (the page asks again)


def hero_name(value) -> str:
    """The name the person plays under; blank means the default."""
    if value is None or (type(value) is str and not value.strip()):
        return DEFAULT_HERO
    if type(value) is not str or len(value.strip()) > 40:
        raise HandError("Your name must be text of up to 40 characters")
    return re.sub(r"\s+", " ", value.strip())


def opponent_name(label: str, hero: str) -> str:
    """The bot is named by its profile; never the same name as the person."""
    name = label[:40] if label else "Opponent"
    return name if name.lower() != hero.lower() else (name[:33] + " (bot)")


def hand_class(cards) -> str | None:
    """'AKs', 'AKo' or 'KK' for two cards written like 'Ah'; None for anything else."""
    if len(cards) != 2:
        return None
    (a, b) = sorted(cards, key=lambda c: RANKS.index(c[0]))
    if a[0] == b[0]:
        return a[0] + b[0]
    return a[0] + b[0] + ("s" if a[1] == b[1] else "o")


# ---------- turning a finished table into a record ----------
def record_from_hand_session(session, hero_seat, hero, opponent, title, source="Played on the Play tab", partial=False) -> dict:
    """A heads-up Play-tab hand (variants.HandSession) as a hand record. Players are listed small blind first;
    heads-up that is PokerKit seat 1 (the button). Every card the engine dealt is written down. With `partial` a hand still
    being played gives the record so far (its actions up to now)."""
    if not session.terminal and not partial:
        raise HandError("The hand is not finished")
    if session.variant.research:
        return researchhands.record_from_session(session, hero_seat, hero, opponent, title, source)
    key = hands_module.shipped_key(session.variant)
    if key is None:
        raise HandError("That game is not one the hand records can hold")
    names = {hero_seat: hero, 1 - hero_seat: opponent}
    first = {0: [], 1: []}
    board, actions, entries = [], [], {}
    for event in session.events:
        kind = event["t"]
        if kind == "hole":
            if entries:                                  # after a draw: the cards that replace the discards
                entries[event["p"]]["cards"].append(event["card"])
            else:
                first[event["p"]].append(event["card"])
        elif kind == "board":
            board.append(event["card"])
        elif kind == "draw":
            entries[event["p"]] = {"player": names[event["p"]], "action": "draw", "discard": list(event["discard"]), "cards": []}
            actions.append(entries[event["p"]])
        elif kind == "act":
            entries = {}
            if event["kind"] in ("bet", "raise"):
                actions.append({"player": names[event["p"]], "action": event["kind"], "amount": event["to"]})
            else:
                actions.append({"player": names[event["p"]], "action": event["kind"]})
    big = session.blinds[1]
    return {"title": title, "variant": key, "source": source,
            "blinds": {"small": session.blinds[0], "big": big, "ante": getattr(session, "ante", 0)},
            "players": [{"name": names[seat], "stack": session.start[seat], "cards": first[seat]} for seat in (1, 0)],
            "board": board, "actions": actions}


def strip_private(record: dict, hero: str, played: dict) -> dict:
    """The record as the person could know it: when the hand did not reach a showdown, every other player's cards
    (and the cards of their draws) are removed. A showdown hand is returned unchanged."""
    if played.get("showdown") or played.get("cards_up"):      # a hand played with the cards up showed every hand to its viewer
        return record
    out = json.loads(json.dumps(record))
    shown = hands_module.variant_of(out)
    stud = shown.family == "stud"
    shown_on_purpose = set(out.get("shown") or [])        # a private table's player pressed "Show cards": their cards are part of the hand as it was shown
    for player in out["players"]:
        if player["name"] != hero and player["name"] not in shown_on_purpose:
            # A stud hand keeps the cards everyone saw (the up cards decide who acts); its down cards become "??".
            player["cards"] = [c if i in mixed.up_positions(shown) else "??" for i, c in enumerate(player["cards"])] if stud else []
    for action in out["actions"]:
        if action["action"] == "draw" and action["player"] != hero:
            count = action["count"] if "count" in action else len(action.get("discard", []))
            who = action["player"]
            action.clear()
            action.update({"player": who, "action": "draw", "count": count})
    return out


# ---------- storage: one SQLite database ----------
SCHEMA_FILE = Path(__file__).with_name("schemas") / "played.sql"
EVALUATION_DECISIONS = ("pot_odds", "equity", "basis", "flag", "call_ev")


def canonical(value) -> str:
    """The one JSON text a value is hashed as: sorted keys, no spaces."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def pack(text: str) -> bytes:
    """Canonical JSON text as it is kept in the database: zlib at level 9."""
    return zlib.compress(text.encode("utf-8"), 9)


def unpack(blob) -> str:
    return zlib.decompress(bytes(blob)).decode("utf-8")


def record_text(row) -> str:
    """The canonical JSON of a hand's record, whichever way the row keeps it. The one reader of hands.record_z / record_json."""
    return unpack(row["record_z"]) if row["record_z"] is not None else row["record_json"]


def result_text(row) -> str:
    """The same for an evaluation row (evaluations.result_z / result_json)."""
    return unpack(row["result_z"]) if row["result_z"] is not None else row["result_json"]


RECORD_COLUMNS = "record_json, record_z"
RESULT_COLUMNS = "result_json, result_z"


def digest_of(record, meta) -> str:
    """sha256 over the replayable record and the played block (who, when, result). Equal digests are the same hand
    played at the same time, so two plays of one deal are two hands, and an import never double-counts one.
    An imported hand (kind "import") is the same hand wherever it is filed, so its place (session, number) is left out,
    and so is its time when the text gave none (the import time stored there is not part of the hand)."""
    if meta.get("kind") == "import":
        skip = {"session", "n"} | ({"time"} if meta.get("time_known") is False else set())
        meta = {k: v for k, v in meta.items() if k not in skip}
        record = {k: v for k, v in record.items() if k != "source"}          # the file it came from is not part of the hand
    return hashlib.sha256((canonical(record) + "\n" + canonical(meta)).encode("utf-8")).hexdigest()


def _migrations():
    parts = re.split(r"^-- migration (\d+)\s*$", SCHEMA_FILE.read_text(encoding="utf-8"), flags=re.M)
    return [(int(parts[i]), parts[i + 1]) for i in range(1, len(parts), 2)]


def _statements(sql):
    return [s.strip() for s in re.sub(r"--[^\n]*", "", sql).split(";") if s.strip()]


def migrate(conn, stamp) -> int:
    """Apply every migration newer than what the database holds. Safe to run again: it then does nothing."""
    have = 0
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'").fetchone():
        have = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]
    for version, sql in _migrations():
        if version <= have:
            continue
        for statement in _statements(sql):
            conn.execute(statement)
        conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, ?)", (version, stamp))
        have = version
    return have


def schema_version(conn) -> int:
    return conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version").fetchone()[0]


def _action_rows(outcome, hero):
    """The raw facts the statistics need, one row per decision: taken from the replay's decision records, so they are
    exactly what the viewer shows."""
    seats = outcome["record"]["players"]
    rows = []
    for frame in outcome["frames"]:
        d = frame.get("decision")
        if not d:
            continue
        seat = frame["actor"]
        rows.append((len(rows), d["street"], seat, int(seats[seat]["name"] == hero), d["action"], int(d["amount"] or 0),
                     int(d["to_call"]), int(d["pot_before"]), int(d["stack"])))
    return rows


def clock_meta(outcome, hero):
    """What the hero's clock did in this hand, for the time statistics: one entry per decision {street, ms, before, after, flag, snap}.
    None for a hand played without a clock. Taken from the replay, so it is what the viewer shows."""
    rule = (outcome["record"].get("clock") or {}).get("rule")
    if not rule:
        return None
    seats = outcome["record"]["players"]
    decisions = []
    for frame in outcome["frames"]:
        d, c = frame.get("decision"), frame.get("clock")
        if d and c and seats[frame["actor"]]["name"] == hero:
            decisions.append({"street": d["street"], "ms": c["ms"], "before": c["before"], "after": c["after"],
                              "flag": bool(c["flag"]), "snap": bool(c["snap"])})
    return {"rule": rule, "decisions": decisions}


class PlayHistory:
    """Every finished hand, in `<out>/played.db`. Each call opens its own short-lived connection (WAL mode, foreign
    keys on) and writes happen in one immediate transaction, so the threaded server and background jobs can share it.
    Hands from the earlier file layout (`<out>/played/<session>/…json`) are imported once, the first time the database
    is opened; the files are left where they are."""

    def __init__(self, root, clock=None):
        self.base = Path(root)
        self.root = self.base / "played"                    # the earlier file layout (import only)
        self.path = self.base / "played.db"
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.lock = threading.RLock()
        self._ready = False
        self.listeners = []                                 # server mode: told when something countable is stored (see emit)
        self.hooks = []                                     # told when a live hand is completed or abandoned (the journal carries its marks across, see journal.py)

    def _hook(self, event, sid, hid, result=None):
        """Tell the hooks that live hand `hid` was recorded (`result` is what record returned) or abandoned. A hook failing never reaches the caller."""
        for hook in list(self.hooks):
            try:
                hook(event, sid, hid, result)
            except Exception:
                pass

    def emit(self, key, day, game="", n=1):
        """Tell the listeners (the site's daily counters, in server mode) that `n` things of kind `key` (hands, tournaments, solves, drills,
        active_seconds) were stored on the server's calendar day `day`. A listener failing never reaches the caller: the counters can be rebuilt."""
        for listener in list(self.listeners):
            try:
                listener(key, day, game, n)
            except Exception:
                pass

    # -- ids --
    @staticmethod
    def _sid(session_id):
        if type(session_id) is not str or not SESSION_ID.fullmatch(session_id):
            raise HandError("Unknown session")
        return session_id

    @staticmethod
    def _hid(hand_id):
        if type(hand_id) is not str or not HAND_ID.fullmatch(hand_id):
            raise HandError("Unknown hand")
        return hand_id

    def new_session_id(self) -> str:
        """A fresh id. Nothing is stored until the first hand is recorded, so an unused id costs nothing."""
        return self.clock().strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)

    def _stamp(self):
        return self.clock().strftime("%Y-%m-%dT%H:%M:%SZ")

    # -- connections --
    def _legacy_sessions(self):
        if not self.root.is_dir():
            return []
        return [f for f in sorted(self.root.iterdir())
                if not f.is_symlink() and f.is_dir() and SESSION_ID.fullmatch(f.name)]

    def connect(self, create=True):
        """A connection, or None when there is nothing yet and `create` is false."""
        if not self._ready:
            with self.lock:
                if not self._ready:
                    if not self.path.exists() and not create and not self._legacy_sessions():
                        return None
                    self._initialise()
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 30000")
        except BaseException:
            conn.close()                                      # a file that is not a database, or locked: the caller never gets the handle to close
            raise
        return conn

    def _initialise(self):
        self.base.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("BEGIN IMMEDIATE")
            migrate(conn, self._stamp())
            conn.execute("COMMIT")
        finally:
            conn.close()
        self._ready = True
        self._import_legacy()

    def _import_legacy(self):
        folders = self._legacy_sessions()
        if not folders:
            return
        conn = self.connect()
        try:
            if conn.execute("SELECT 1 FROM meta WHERE key = 'legacy_imported'").fetchone():
                return
        finally:
            conn.close()
        for folder in folders:
            try:
                info = json.loads((folder / "session.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for path in sorted(p for p in folder.glob("*.json") if HAND_ID.fullmatch(p.stem)):
                try:
                    stored = json.loads(path.read_text(encoding="utf-8"))
                    meta = stored["played"]
                    record = {k: v for k, v in stored.items() if k != "played"}
                    payoffs = {p["name"]: 0 for p in record["players"]}
                    payoffs[meta["hero"]] = meta["net_chips"]
                    self._store(folder.name, record, meta, session_name=info.get("name"), session_started=info.get("started"),
                                hand_id=path.stem, check=None)
                except (OSError, ValueError, KeyError, HandError):
                    continue
        conn = self.connect()
        try:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('legacy_imported', ?)", (self._stamp(),))
        finally:
            conn.close()

    # -- writing --
    def record(self, session_id, record, meta, payoffs, hand_id=None) -> dict:
        """Store one finished hand. `payoffs` is what the table paid each name; the replay must agree.
        With `hand_id` (a hand written at the deal by `deal`) that row is completed in place.
        Returns {session, id, n}. Raises HandError (nothing is stored) when the hand cannot be reproduced."""
        sid = self._sid(session_id)
        if meta["hero"] not in payoffs:
            raise HandError("the hero is not one of the players")
        out = self._store(sid, record, dict(meta), check=payoffs, payoffs=payoffs, live_id=hand_id)
        if hand_id and out.get("id"):
            self._hook("recorded", sid, out["id"], out)
        return out

    def deal(self, session_id, record, meta, table_id="") -> dict:
        """Write a hand at the moment it is dealt: status 'live', every card already known, no result. The deal log gets its
        row in the same transaction. Returns {session, id, n}."""
        sid = self._sid(session_id)
        hid = self.log_deal(sid, meta.get("kind", "play"), record.get("variant", ""), table_id)
        return self._store(sid, record, dict(meta), status="live", hand_id=hid, table_id=table_id)

    def log_deal(self, session_id, source, game, table_id="") -> str:
        """The append-only deal log: one row per hand dealt on this site, written before anything else about the hand, so a hand
        that could not be stored shows up in the audit as missing instead of not at all. Returns the id the hand will be stored under."""
        sid = self._sid(session_id)
        with self.lock:
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    n = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM hands WHERE session_id = ?", (sid,)).fetchone()[0]
                    while True:
                        hid = f"{n:04d}-{secrets.token_hex(3)}"
                        if not conn.execute("SELECT 1 FROM deal_log WHERE id = ?", (hid,)).fetchone() \
                                and not conn.execute("SELECT 1 FROM hands WHERE id = ?", (hid,)).fetchone():
                            break
                    conn.execute("INSERT INTO deal_log (id, dealt_at, source, game, table_id) VALUES (?,?,?,?,?)",
                                 (hid, self._stamp(), source, str(game), str(table_id or "")))
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        return hid

    def update_live(self, session_id, hand_id, record) -> dict:
        """The hand so far (the actions taken up to now) replaces what the live row held. A hand that is no longer live is left alone."""
        sid = self._sid(session_id)
        return self._store(sid, record, {}, status="live", live_id=self._hid(hand_id))

    def abandon(self, session_id, hand_id) -> bool:
        """A live hand the person left (new deal, other game, page closed) becomes 'abandoned'. True when it changed."""
        return self._set_abandoned(session=self._sid(session_id), hand=self._hid(hand_id)) > 0

    def abandon_live(self, keep=(), source=None) -> int:
        """Every live hand not in `keep` becomes abandoned (at server start nothing is being played, so keep is empty). With
        `source` (play, practice or design) only the hands of that kind: one hand of a kind is in progress at a time."""
        return self._set_abandoned(keep=set(keep), source=source)

    def _set_abandoned(self, session=None, hand=None, keep=None, source=None) -> int:
        conn = self.connect(create=False)
        if conn is None:
            return 0
        changed = 0
        with self.lock:
            try:
                where, args = "status = 'live'", []
                if hand:
                    where += " AND id = ? AND session_id = ?"
                    args += [hand, session]
                if source:
                    where += " AND source = ?"
                    args.append(source)
                targets = [r["id"] for r in conn.execute(f"SELECT id FROM hands WHERE {where}", args)
                           if keep is None or r["id"] not in keep]
                for hid in targets:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        row = conn.execute(f"SELECT {RECORD_COLUMNS}, meta_json, status FROM hands WHERE id = ?", (hid,)).fetchone()
                        if row is None or row["status"] != "live":
                            conn.execute("ROLLBACK")
                            continue
                        meta = {**json.loads(row["meta_json"]), "status": "abandoned"}
                        digest = digest_of(json.loads(record_text(row)), meta)
                        if conn.execute("SELECT 1 FROM hands WHERE record_digest = ? AND id != ?", (digest, hid)).fetchone():
                            digest = hashlib.sha256((digest + hid).encode()).hexdigest()
                        conn.execute("UPDATE hands SET status = 'abandoned', meta_json = ?, record_digest = ? WHERE id = ?",
                                     (canonical(meta), digest, hid))
                        conn.execute("COMMIT")
                        changed += 1
                        self._hook("abandoned", None, hid)
                    except BaseException:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
            finally:
                conn.close()
        return changed

    def _store(self, sid, record, meta, check=None, payoffs=None, session_name=None, session_started=None, hand_id=None,
               status="complete", live_id=None, table_id=""):
        outcome = replay(record, with_equity=False)
        live = status != "complete"
        if check is not None and (not outcome["complete"] or outcome["summary"]["payoffs"] != check):
            raise HandError("a replay of the hand did not reproduce what was played, so it was not stored")
        if not live and not outcome["complete"] and payoffs is not None:
            raise HandError("The hand is not finished")
        normal = outcome["record"]
        if (payoffs is not None or live) and not live_id:
            meta["time"] = self._stamp()                      # taken before the database is opened, as it always was
        with self.lock:
            conn = self.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    return self._write(conn, sid, normal, outcome, meta, payoffs, session_name, session_started, hand_id, status,
                                       live_id, table_id)
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    def _write(self, conn, sid, normal, outcome, meta, payoffs, session_name, session_started, hand_id, status, live_id, table_id):
        live = status != "complete"
        existing = conn.execute(f"SELECT id, seq, played_at, status, meta_json FROM hands WHERE id = ? AND session_id = ?",
                                (live_id, sid)).fetchone() if live_id else None
        if live_id and existing is None:
            raise HandError("Unknown hand")
        if existing is not None and existing["status"] != "live":
            conn.execute("ROLLBACK")
            return {"session": sid, "id": existing["id"], "n": existing["seq"], "unchanged": True}
        if existing is not None:
            meta = {**json.loads(existing["meta_json"]), **{k: v for k, v in meta.items() if k not in ("time", "n", "session")}}
        hero = meta["hero"]
        big = normal["blinds"]["big"]
        seats = normal["players"]
        seat = next((i for i, p in enumerate(seats) if p["name"] == hero), None)
        if seat is None:
            raise HandError("the hero is not one of the players")
        first = outcome["frames"][0]
        position = first["players"][seat].get("position") or ""
        shown = {h["name"] for h in outcome["summary"]["hands"]} if outcome["summary"] else set()
        if payoffs is not None or live:                           # a fresh hand: the meta is completed here
            variant_name = outcome["variant_name"]
            fresh = {"session": sid, "time": meta.get("time") or self._stamp(), "game": normal["variant"], "game_name": variant_name,
                     "showdown": bool(outcome["summary"]["showdown"]) if outcome["summary"] else False,
                     "stakes": {"small": normal["blinds"]["small"], "big": big,
                                "stack_bb": next(p["stack"] for p in seats if p["name"] == hero) // big},
                     "hero_cards": seats[seat]["cards"],
                     "net_chips": payoffs[hero] if payoffs is not None else 0,
                     "net_bb": round(payoffs[hero] / big, 4) if payoffs is not None else 0}
            meta = {**meta, **fresh}
            timed = clock_meta(outcome, hero)
            if timed is not None:
                meta["clock"] = timed
            if live:
                meta["status"] = status
            else:
                meta.pop("status", None)
        rows = _action_rows(outcome, hero)
        have = conn.execute("SELECT id, started FROM sessions WHERE id = ?", (sid,)).fetchone()
        started = (have["started"] if have else session_started) or meta.get("time") or self._stamp()
        if existing is not None:
            n, new_id = existing["seq"], existing["id"]
        else:
            n = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM hands WHERE session_id = ?", (sid,)).fetchone()[0]
            want = meta.get("n") if hand_id else None
            if want and not conn.execute("SELECT 1 FROM hands WHERE session_id = ? AND seq = ?", (sid, want)).fetchone():
                n = want
            new_id = None
        meta["n"] = n
        digest = digest_of(normal, meta)
        clash = conn.execute("SELECT id FROM hands WHERE record_digest = ?", (digest,)).fetchone()
        if clash and (existing is None or clash["id"] != existing["id"]):
            if existing is None and not live:
                conn.execute("ROLLBACK")
                return {"session": sid, "id": None, "n": None, "duplicate": True}
            digest = hashlib.sha256((digest + str(n) + sid).encode()).hexdigest()       # a live copy of a hand: never a duplicate
        flags = (int(bool(meta.get("cards_up"))), int(bool(meta.get("staged"))))
        common = (meta["time"], meta["kind"], normal["variant"], normal["blinds"]["small"], big, normal["blinds"].get("ante", 0),
                  len(seats), seat, position, meta["opponent"]["label"], str(meta.get("seed", "")), "".join(seats[seat]["cards"]),
                  "".join(normal["board"]), meta["net_chips"], meta["net_bb"], int(hero in shown))
        blob = pack(canonical(normal))
        if existing is not None:
            conn.execute(
                "UPDATE hands SET played_at = ?, source = ?, game = ?, small_blind = ?, big_blind = ?, ante = ?, players = ?, hero_seat = ?,"
                " hero_position = ?, opponent_profile = ?, seed = ?, hero_cards = ?, board = ?, result_chips = ?, result_bb = ?,"
                " went_to_showdown = ?, record_json = '', record_z = ?, record_digest = ?, meta_json = ?, status = ?, cards_up = ?,"
                " staged = ? WHERE id = ?", (*common, blob, digest, canonical(meta), status, *flags, new_id))
            conn.execute("DELETE FROM actions WHERE hand_id = ?", (new_id,))
        else:
            new_id = hand_id if hand_id and not conn.execute("SELECT 1 FROM hands WHERE id = ?", (hand_id,)).fetchone() \
                else f"{n:04d}-{digest[:6]}"
            while conn.execute("SELECT 1 FROM hands WHERE id = ?", (new_id,)).fetchone():
                new_id = f"{n:04d}-" + hashlib.sha256((new_id + digest).encode()).hexdigest()[:6]
            if not have:
                label = session_name or f"{KIND_NAMES.get(meta['kind'], 'Play tab')}, {started[:10]} {started[11:16]}"
                conn.execute("INSERT INTO sessions (id, started, ended, name, hero, notes) VALUES (?,?,?,?,?, '')",
                             (sid, started, meta["time"], label, hero))
            if schema_version(conn) < 5:                 # a database still at version 4 or older (only a test holds one back): the old columns
                conn.execute(
                    "INSERT INTO hands (id, session_id, seq, played_at, source, game, small_blind, big_blind, ante, players,"
                    " hero_seat, hero_position, opponent_profile, seed, hero_cards, board, result_chips, result_bb,"
                    " went_to_showdown, record_json, record_digest, meta_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (new_id, sid, n, *common, canonical(normal), digest, canonical(meta)))
            else:
                conn.execute(
                    "INSERT INTO hands (id, session_id, seq, played_at, source, game, small_blind, big_blind, ante, players,"
                    " hero_seat, hero_position, opponent_profile, seed, hero_cards, board, result_chips, result_bb,"
                    " went_to_showdown, record_json, record_z, record_digest, meta_json, status, cards_up, staged)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (new_id, sid, n, *common, "", blob, digest, canonical(meta), status, *flags))
            if live and meta.get("kind") != "import":
                conn.execute("INSERT OR IGNORE INTO deal_log (id, dealt_at, source, game, table_id) VALUES (?,?,?,?,?)",
                             (new_id, meta["time"], meta["kind"], normal["variant"], str(table_id or "")))
        conn.executemany("INSERT INTO actions (hand_id, idx, street, seat, is_hero, action, amount, to_call,"
                         " pot_before, stack_before) VALUES (?,?,?,?,?,?,?,?,?,?)", [(new_id, *row) for row in rows])
        if schema_version(conn) >= 9:                            # the rotation a hand was part of (NULL for a single-game hand)
            rotation = meta.get("rotation") or {}
            conn.execute("UPDATE hands SET rotation_id = ?, rotation_name = ?, rotation_pos = ? WHERE id = ?",
                         (rotation.get("id"), rotation.get("name"), rotation.get("pos"), new_id))
        if schema_version(conn) >= 10:                           # the tournament a hand was part of (NULL for every other hand)
            event = meta.get("tournament") or {}
            conn.execute("UPDATE hands SET tournament_id = ?, level = ?, players_left = ?, table_no = ? WHERE id = ?",
                         (event.get("id"), event.get("level"), event.get("players_left"), event.get("table_no"), new_id))
        conn.execute("UPDATE sessions SET ended = MAX(ended, ?) WHERE id = ?", (meta["time"], sid))
        from . import players as players_module                  # the per-seat rows of the Players page; a failure here never stops the hand being stored
        players_module.fill_quietly(conn, new_id, outcome if status == "complete" else None)
        from . import winrate                                    # the row of figures for the Win rate page; a failure here never stops the hand being stored either
        winrate.fill_quietly(conn, new_id, outcome if status == "complete" else None)
        conn.execute("COMMIT")
        if status == "complete" and meta.get("kind") != "import" and not flags[0]:        # a finished hand that counts (not imported, not cards-up)
            from . import activity as activity_module
            self.emit("hands", activity_module.local_day(meta["time"])[0], normal["variant"])
        return {"session": sid, "id": new_id, "n": n}

    # -- reading --
    def _infos(self, conn, only=None):
        where, args = ("WHERE s.id = ?", (only,)) if only else ("", ())
        sessions = conn.execute(
            "SELECT s.id, s.started, s.ended, s.name, s.hero, COUNT(h.id) AS hands, COALESCE(SUM(CASE WHEN h.cards_up = 0 AND h.status = 'complete' THEN h.result_chips ELSE 0 END), 0) AS chips,"
            " COALESCE(SUM(CASE WHEN h.cards_up = 0 AND h.status = 'complete' THEN 1 ELSE 0 END), 0) AS counted,"
            " COALESCE(SUM(CASE WHEN h.status != 'complete' THEN 1 ELSE 0 END), 0) AS unfinished,"
            " COALESCE(SUM(h.cards_up), 0) AS study,"
            f" COALESCE(SUM(CASE WHEN h.cards_up = 0 AND h.status = 'complete' THEN h.result_bb ELSE 0 END), 0) AS bb FROM sessions s JOIN hands h ON h.session_id = s.id {where}"
            " GROUP BY s.id", args).fetchall()
        out = []
        for row in sessions:
            hands = conn.execute("SELECT seq, source, game, opponent_profile, small_blind, big_blind, meta_json FROM hands"
                                 " WHERE session_id = ? ORDER BY seq", (row["id"],)).fetchall()
            games, opponents = [], []
            for h in hands:
                if h["game"] not in games:
                    games.append(h["game"])
                if h["opponent_profile"] not in opponents:
                    opponents.append(h["opponent_profile"])
            first = hands[0]
            stack_bb = json.loads(first["meta_json"])["stakes"]["stack_bb"]
            out.append({"id": row["id"], "started": row["started"], "kind": first["source"], "hero": row["hero"], "name": row["name"],
                        "games": games, "stakes": {"small": first["small_blind"], "big": first["big_blind"], "stack_bb": stack_bb},
                        "opponent": opponents[0] if len(opponents) == 1 else "Several", "opponents": opponents,
                        "hands": row["hands"], "counted": row["counted"], "unfinished": row["unfinished"], "cards_up": row["study"], "net_chips": row["chips"], "net_bb": round(row["bb"], 4), "last": row["ended"]})
        for item in out:                                         # a rotation table: the mix, and one unit for the whole session (below)
            item["rotation"], item["unit"] = None, None
            mixed = conn.execute("SELECT result_chips, cards_up, status, meta_json FROM hands WHERE session_id = ? AND rotation_id IS NOT NULL"
                                 " ORDER BY seq", (item["id"],)).fetchall() if schema_version(conn) >= 9 else []
            if mixed:
                first = json.loads(mixed[0]["meta_json"])["rotation"]
                item["rotation"] = {"id": first["id"], "name": first["name"], "hands": len(mixed)}
                item["unit"] = first.get("unit", "small bet")
                if len(mixed) == item["hands"]:                  # every hand is a rotation hand: net_bb is chips over the base stake, not over a big blind
                    item["net_bb"] = round(sum(r["result_chips"] / json.loads(r["meta_json"])["rotation"]["base"] for r in mixed
                                               if not r["cards_up"] and r["status"] == "complete"), 4)
        reviewed = {r["id"]: r["reviewed"] for r in conn.execute("SELECT id, reviewed FROM sessions")} if schema_version(conn) >= 20 else {}
        for item in out:                                         # when the person marked the session reviewed (session review page), or None
            item["reviewed"] = reviewed.get(item["id"])
        from . import players as players_module
        mask = players_module.name_mask(conn)                    # players the person chose to hide are shown under their aliases
        if mask:
            for item in out:
                item["opponent"] = mask.get(item["opponent"], item["opponent"])
                item["opponents"] = [mask.get(o, o) for o in item["opponents"]]
        return out

    def sessions(self) -> list[dict]:
        """Every session that has at least one hand, newest first."""
        conn = self.connect(create=False)
        if conn is None:
            return []
        try:
            return sorted(self._infos(conn), key=lambda i: (i["started"], i["id"]), reverse=True)
        finally:
            conn.close()

    def session_info(self, session_id) -> dict:
        conn = self.connect(create=False)
        try:
            found = self._infos(conn, self._sid(session_id)) if conn else []
        finally:
            if conn:
                conn.close()
        if not found:
            raise HandError("Unknown session")
        return found[0]

    @staticmethod
    def _stored(row):
        return {**json.loads(record_text(row)), "played": json.loads(row["meta_json"])}

    def load(self, session_id, hand_id) -> dict:
        conn = self.connect(create=False)
        row = None
        if conn:
            try:
                row = conn.execute(f"SELECT {RECORD_COLUMNS}, meta_json FROM hands WHERE session_id = ? AND id = ?",
                                   (self._sid(session_id), self._hid(hand_id))).fetchone()
            finally:
                conn.close()
        if row is None:
            self._sid(session_id), self._hid(hand_id)
            raise HandError("Unknown hand")
        return self._stored(row)

    def digest(self, session_id, hand_id) -> str:
        conn = self.connect(create=False)
        row = conn.execute("SELECT record_digest FROM hands WHERE session_id = ? AND id = ?", (self._sid(session_id), self._hid(hand_id))).fetchone() if conn else None
        if conn:
            conn.close()
        if row is None:
            raise HandError("Unknown hand")
        return row["record_digest"]

    def salt(self, session_id, hand_id, version=None) -> str:
        """What is mixed into this hand's sampling seeds: its digest and the evaluator version."""
        return f"{self.digest(session_id, hand_id)}|{handmath.EVALUATOR}|{handmath.EVALUATOR_VERSION if version is None else version}"

    def hands_of(self, session_id, study=False, unfinished=False) -> list[tuple[str, dict]]:
        """(hand id, hand with its played block) for the hands of the session, in the order they were played. Unless asked for,
        hands played with the cards up (study mode) and hands that were never finished are left out: they are not results."""
        conn = self.connect(create=False)
        if conn is None:
            return []
        try:
            rows = conn.execute(f"SELECT id, {RECORD_COLUMNS}, meta_json FROM hands WHERE session_id = ?"
                                + ("" if study else " AND cards_up = 0") + ("" if unfinished else " AND status = 'complete'")
                                + " ORDER BY seq", (self._sid(session_id),)).fetchall()
        finally:
            conn.close()
        return [(r["id"], self._stored(r)) for r in rows]

    def verify(self, session_id, hand_id) -> bool:
        """True when the stored record and played block still hash to the digest kept with them."""
        stored = self.load(session_id, hand_id)
        meta = stored["played"]
        return digest_of({k: v for k, v in stored.items() if k != "played"}, meta) == self.digest(session_id, hand_id)

    def viewable(self, session_id, hand_id, show_folded=False) -> dict:
        """The hand as the viewer gets it. Unless `show_folded`, the cards of players who did not reach a showdown
        are removed here, before the replay, so they never reach the browser."""
        stored = self.load(session_id, hand_id)
        played = stored["played"]
        record = {k: v for k, v in stored.items() if k != "played"}
        record = record if show_folded else strip_private(record, played["hero"], played)
        return self._hide_names(hand_id, record)

    def _mapping(self, hand_id, record):
        from . import players as players_module
        conn = self.connect(create=False)
        if conn is None:
            return {}
        try:
            return players_module.hand_mapping(conn, hand_id, record)
        finally:
            conn.close()

    def _hide_names(self, hand_id, record):
        """The names of players the person chose to hide are replaced by their aliases wherever a hand is shown (players.py)."""
        from . import players as players_module
        return players_module.apply_mapping(record, self._mapping(hand_id, record))

    def _played_block(self, hand_id, stored):
        from . import players as players_module
        record = {k: v for k, v in stored.items() if k != "played"}
        return players_module.apply_to_played(stored["played"], self._mapping(hand_id, record))

    def open(self, session_id, hand_id, show_folded=False) -> dict:
        stored = self.load(session_id, hand_id)
        out = replay(self.viewable(session_id, hand_id, show_folded), salt=self.salt(session_id, hand_id))
        out.update(id=hand_id, photo=False, played=self._played_block(hand_id, stored), source_kind="played",
                   folded_hidden=(not show_folded and not stored["played"].get("showdown") and not stored["played"].get("cards_up")
                                      and len(stored["players"]) > 1))
        return out

    # -- copying out --
    def save_to_library(self, library, session_id, hand_id, title, show_folded=False) -> str:
        """Copy one hand into the curated library under a title. The copy is what the viewer would show."""
        if type(title) is not str or not title.strip() or len(title) > 120:
            raise HandError("Give the hand a title (up to 120 characters)")
        record = dict(self.viewable(session_id, hand_id, show_folded))
        record.update(title=title.strip(), source="Saved from played hands")
        return library.save(record)

    # -- what-if annotations (never part of the record or its digest) --
    def annotate(self, session_id, hand_id, kind, data) -> None:
        """Keep one what-if result beside a hand: 'rabbit', 'rerun-<n>' or 'deck' (the cards the hand would have dealt next).
        One row per kind; a second write replaces the first."""
        sid, hid = self._sid(session_id), self._hid(hand_id)
        if type(kind) is not str or not ANNOTATION_KIND.fullmatch(kind):
            raise HandError("Unknown annotation")
        blob = pack(canonical(data))
        with self.lock:
            conn = self.connect(create=False)
            if conn is None:
                raise HandError("Unknown hand")
            try:
                if not conn.execute("SELECT 1 FROM hands WHERE id = ? AND session_id = ?", (hid, sid)).fetchone():
                    raise HandError("Unknown hand")
                conn.execute("INSERT OR REPLACE INTO annotations (hand_id, kind, created, data_z) VALUES (?,?,?,?)",
                             (hid, kind, self._stamp(), blob))
                try:                                          # a saved annotation counts as a review (the goals tracker)
                    conn.execute("INSERT OR IGNORE INTO hand_events (hand_id, kind, happened) VALUES (?, 'annotation', ?)", (hid, self._stamp()))
                except sqlite3.OperationalError:              # a database held at an older schema by a test
                    pass
            finally:
                conn.close()

    def annotation(self, session_id, hand_id, kind):
        found = self.annotations(session_id, hand_id, kind)
        return found.get(kind)

    def annotations(self, session_id, hand_id, kind=None) -> dict:
        sid, hid = self._sid(session_id), self._hid(hand_id)
        conn = self.connect(create=False)
        if conn is None:
            return {}
        try:
            rows = conn.execute("SELECT a.kind, a.data_z FROM annotations a JOIN hands h ON h.id = a.hand_id WHERE h.id = ? AND h.session_id = ?"
                                + (" AND a.kind = ?" if kind else "") + " ORDER BY a.kind", (hid, sid, *([kind] if kind else []))).fetchall()
        finally:
            conn.close()
        return {r["kind"]: json.loads(unpack(r["data_z"])) for r in rows}

    # -- the site's feed (stage D): which hands this account shared, and the facts a share needs --
    def shareable(self, session_id, hand_id):
        """(stored hand, viewable record) of a finished hand that is the person's own result: not cards-up study, not unfinished, not imported."""
        sid, hid = self._sid(session_id), self._hid(hand_id)
        conn = self.connect(create=False)
        row = None
        if conn:
            try:
                row = conn.execute("SELECT status, cards_up, source FROM hands WHERE session_id = ? AND id = ?", (sid, hid)).fetchone()
            finally:
                conn.close()
        if row is None:
            raise HandError("Unknown hand")
        if row["status"] != "complete" or row["cards_up"] or row["source"] == "import":
            raise HandError("Only a finished hand you played yourself can go on the feed (not a study hand with the cards up, an unfinished hand or an imported one)")
        return self.load(sid, hid), self.viewable(sid, hid)

    def tournament_paid(self, tournament_id):
        """How many places the event paid, once it has finished (stored with its result); None before that."""
        if not tournament_id:
            return None
        conn = self.connect(create=False)
        if conn is None:
            return None
        try:
            row = conn.execute("SELECT result_z FROM tournaments WHERE id = ? AND status = 'finished'", (str(tournament_id),)).fetchone()
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()
        if row is None or row["result_z"] is None:
            return None
        prizes = json.loads(unpack(row["result_z"])).get("prizes")
        return len(prizes) if isinstance(prizes, list) else None

    def tournament_prizes(self, tournament_id):
        """The prize amounts of a finished event (largest first) as stored with its result; None before it has finished."""
        if not tournament_id:
            return None
        conn = self.connect(create=False)
        if conn is None:
            return None
        try:
            row = conn.execute("SELECT result_z FROM tournaments WHERE id = ? AND status = 'finished'", (str(tournament_id),)).fetchone()
        except sqlite3.OperationalError:
            return None
        finally:
            conn.close()
        if row is None or row["result_z"] is None:
            return None
        prizes = json.loads(unpack(row["result_z"])).get("prizes")
        return [p for p in prizes if type(p) in (int, float)] if isinstance(prizes, list) else None

    def latest_counted(self):
        """(session id, hand id) of the newest finished hand that counts (the one a share looks at after a hand ends), or None."""
        conn = self.connect(create=False)
        if conn is None:
            return None
        try:
            row = conn.execute("SELECT session_id, id FROM hands WHERE status = 'complete' AND cards_up = 0 AND source != 'import' ORDER BY played_at DESC, seq DESC LIMIT 1").fetchone()
        finally:
            conn.close()
        return (row["session_id"], row["id"]) if row else None

    def feed_marks(self, hand_ids=None):
        """{hand id: feed id} of the hands this account has on the site's feed."""
        conn = self.connect(create=False)
        if conn is None:
            return {}
        try:
            rows = conn.execute("SELECT hand_id, feed_id FROM feed_shared").fetchall()
        except sqlite3.OperationalError:
            return {}
        finally:
            conn.close()
        return {r["hand_id"]: r["feed_id"] for r in rows if hand_ids is None or r["hand_id"] in hand_ids}

    def feed_mark(self, hand_id, feed_id):
        with self.lock:
            conn = self.connect()
            try:
                conn.execute("INSERT OR REPLACE INTO feed_shared (hand_id, feed_id, shared) VALUES (?,?,?)", (self._hid(hand_id), feed_id, self._stamp()))
            finally:
                conn.close()

    def feed_unmark(self, feed_id):
        with self.lock:
            conn = self.connect(create=False)
            if conn is None:
                return
            try:
                conn.execute("DELETE FROM feed_shared WHERE feed_id = ?", (feed_id,))
            finally:
                conn.close()

    # -- deleting (rows of this database only) --
    def delete_session(self, session_id) -> dict:
        sid = self._sid(session_id)
        with self.lock:
            conn = self.connect(create=False)
            if conn is None:
                raise HandError("Unknown session")
            try:
                conn.execute("BEGIN IMMEDIATE")
                count = conn.execute("SELECT COUNT(*) FROM hands WHERE session_id = ?", (sid,)).fetchone()[0]
                if not count:
                    conn.execute("ROLLBACK")
                    raise HandError("Unknown session")
                conn.execute("INSERT OR IGNORE INTO deal_log_removed (id, removed_at) SELECT id, ? FROM deal_log WHERE id IN"
                             " (SELECT id FROM hands WHERE session_id = ?)", (self._stamp(), sid))
                conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
                # an import whose hands are all gone goes with them (including any original text kept for it)
                conn.execute("DELETE FROM imports WHERE hands_ok > 0 AND NOT EXISTS (SELECT 1 FROM import_hands i WHERE i.import_id = imports.id)")
                from . import players as players_module
                players_module.prune(conn)                    # players whose hands are all gone go too (names, notes and tags with them)
                conn.execute("COMMIT")
            finally:
                conn.close()
        return {"sessions": 1, "hands": count}

    def delete_all(self) -> dict:
        with self.lock:
            conn = self.connect(create=False)
            if conn is None:
                return {"sessions": 0, "hands": 0}
            try:
                conn.execute("BEGIN IMMEDIATE")
                sessions = conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0]
                count = conn.execute("SELECT COUNT(*) FROM hands").fetchone()[0]
                conn.execute("INSERT OR IGNORE INTO deal_log_removed (id, removed_at) SELECT id, ? FROM deal_log WHERE id IN"
                             " (SELECT id FROM hands)", (self._stamp(),))
                conn.execute("DELETE FROM sessions")
                conn.execute("DELETE FROM imports WHERE hands_ok > 0")
                from . import players as players_module
                players_module.prune(conn)
                conn.execute("COMMIT")
            finally:
                conn.close()
        return {"sessions": sessions, "hands": count}


# ---------- reading played hands: filters and Decision-maths flags ----------
def search_matches(query: str, cards) -> bool:
    """Text search over the hero's starting cards. 'AKs' and 'AKo' mean those hand classes in Hold'em, 'KK' or 'AK'
    mean any hand holding those ranks (Omaha included), 'AhKd' means those exact cards."""
    text = re.sub(r"[\s,]+", "", query or "")
    if not text:
        return True
    ranks = [c[0] for c in cards]
    flat = text.upper()
    pair = re.fullmatch(r"([2-9TJQKA])([2-9TJQKA])([SO]?)", flat)
    if pair:
        a, b, kind = pair.groups()
        need = [a, b]
        if not all(ranks.count(r) >= need.count(r) for r in set(need)):
            return False
        if not kind:
            return True
        if a == b:
            return False                                    # a pair is neither suited nor offsuit
        both = [(x, y) for i, x in enumerate(cards) for y in cards[i + 1:] if sorted((x[0], y[0])) == sorted(need)]
        return any((x[1] == y[1]) == (kind == "S") for x, y in both)
    try:
        wanted = hands_module.parse_cards(text, "search")
    except HandError:
        return False
    return bool(wanted) and all(card in cards for card in wanted)


# ---------- evaluations: stored, versioned Decision maths ----------
def params_digest(show_folded) -> str:
    return hashlib.sha256(canonical({"show_folded": bool(show_folded)}).encode()).hexdigest()[:12]


def _summarise(extracted, hero):
    mine = [d for d in extracted["decisions"] if d["player"] == hero]
    return {"decisions": len(mine), "flags": sum(1 for d in mine if d["flag"]),
            "paid": sum(1 for d in mine if d["flag"] == "paid"),
            "folded_ahead": sum(1 for d in mine if d["flag"] == "folded-ahead"),
            "first_decision": next((d["frame"] for d in mine), None),
            "first_flag": next((d["frame"] for d in mine if d["flag"]), None)}


def evaluate_hand(history, sid, hid, reveal=False, version=None) -> dict:
    """Work out (and store) the Decision maths of one hand from its stored record. The sampling seed comes from the hand's
    digest and the evaluator version, so the same hand gives the same numbers on any machine. Returns the stored result
    {"summary": ..., "extract": ...}; an existing row for this version is returned as it is."""
    version = handmath.EVALUATOR_VERSION if version is None else version
    params = params_digest(reveal)
    found = evaluation(history, sid, hid, reveal, version)
    if found is not None:
        return found
    from . import leaks
    stored = history.load(sid, hid)
    hero = stored["played"]["hero"]
    extracted = leaks.extract_record(hid, history.viewable(sid, hid, reveal), salt=history.salt(sid, hid, version))
    result = {"summary": _summarise(extracted, hero), "extract": extracted}
    with history.lock:
        conn = history.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("DELETE FROM evaluations WHERE hand_id = ? AND evaluator = ? AND evaluator_version = ? AND params_digest = ?",
                         (hid, handmath.EVALUATOR, version, params))
            conn.execute("INSERT INTO evaluations (hand_id, evaluator, evaluator_version, params_digest, created, result_json, result_z)"
                         " VALUES (?,?,?,?,?,?,?)", (hid, handmath.EVALUATOR, version, params, history._stamp(), "", pack(canonical(result))))
            conn.executemany(
                "INSERT INTO evaluation_decisions (hand_id, evaluator, evaluator_version, params_digest, idx, pot_odds, equity, basis, flag, call_ev)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                [(hid, handmath.EVALUATOR, version, params, i, d["pot_odds"], d["equity"], d["basis"], d["flag"], d["call_ev"])
                 for i, d in enumerate(extracted["decisions"])])
            conn.execute("COMMIT")
        except HandError:
            raise
        except sqlite3.IntegrityError:                    # the hand was deleted while it was being worked out
            if conn.in_transaction:
                conn.execute("ROLLBACK")
        finally:
            conn.close()
    return result


def evaluation(history, sid, hid, reveal=False, version=None):
    """The stored result for this evaluator version, or None."""
    version = handmath.EVALUATOR_VERSION if version is None else version
    conn = history.connect(create=False)
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT e.result_json, e.result_z FROM evaluations e JOIN hands h ON h.id = e.hand_id WHERE h.session_id = ? AND e.hand_id = ?"
                           " AND e.evaluator = ? AND e.evaluator_version = ? AND e.params_digest = ?",
                           (history._sid(sid), history._hid(hid), handmath.EVALUATOR, version, params_digest(reveal))).fetchone()
    finally:
        conn.close()
    return json.loads(result_text(row)) if row else None


class Flags:
    """Decision-maths flags per played hand (calls that paid too much, folds that gave up good odds), read from the stored
    evaluation for the current evaluator version and worked out (once) when there is none."""

    def __init__(self, history):
        self.history = history

    def cached(self, sid, hid, reveal):
        found = evaluation(self.history, sid, hid, reveal)
        return found["summary"] if found else None

    def get(self, sid, hid, reveal):
        return evaluate_hand(self.history, sid, hid, reveal)["summary"]


def evaluation_versions(history) -> list[int]:
    conn = history.connect(create=False)
    if conn is None:
        return []
    try:
        return [r[0] for r in conn.execute("SELECT DISTINCT evaluator_version FROM evaluations WHERE evaluator = ? ORDER BY 1", (handmath.EVALUATOR,))]
    finally:
        conn.close()


def changes_between(history, old, new, reveal=False) -> list[dict]:
    """Hands whose flag counts differ between two evaluator versions (both must be stored for the hand)."""
    conn = history.connect(create=False)
    if conn is None:
        return []
    params = params_digest(reveal)
    try:
        rows = conn.execute(
            "SELECT h.session_id, h.id, h.seq, a.result_json AS was, a.result_z AS was_z, b.result_json AS now, b.result_z AS now_z FROM evaluations a"
            " JOIN evaluations b ON b.hand_id = a.hand_id AND b.evaluator = a.evaluator AND b.params_digest = a.params_digest"
            " JOIN hands h ON h.id = a.hand_id WHERE a.evaluator = ? AND a.evaluator_version = ? AND b.evaluator_version = ?"
            " AND a.params_digest = ? ORDER BY h.played_at, h.id", (handmath.EVALUATOR, old, new, params)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        was = json.loads(unpack(r["was_z"]) if r["was_z"] is not None else r["was"])["summary"]
        now = json.loads(unpack(r["now_z"]) if r["now_z"] is not None else r["now"])["summary"]
        if was != now:
            out.append({"session": r["session_id"], "id": r["id"], "n": r["seq"], "was": was["flags"], "now": now["flags"]})
    return out


class EvaluationJobs:
    """Background re-evaluation: one hand, a session or everything, recomputed from the stored records into a new
    evaluations row for the chosen version. Runs in its own thread without holding the history lock while it works."""

    KEEP = 12

    def __init__(self, history):
        self.history = history
        self.jobs = {}
        self.lock = threading.Lock()

    def start(self, scope, session=None, hand=None, reveal=False, version=None) -> dict:
        history = self.history
        conn = history.connect(create=False)
        targets = []
        if conn is not None:
            try:
                if scope == "hand":
                    targets = [(r["session_id"], r["id"]) for r in conn.execute(
                        "SELECT session_id, id FROM hands WHERE session_id = ? AND id = ?", (history._sid(session), history._hid(hand)))]
                elif scope == "session":
                    targets = [(r["session_id"], r["id"]) for r in conn.execute(
                        "SELECT session_id, id FROM hands WHERE session_id = ? ORDER BY seq", (history._sid(session),))]
                elif scope == "all":
                    targets = [(r["session_id"], r["id"]) for r in conn.execute("SELECT session_id, id FROM hands ORDER BY played_at, id")]
                else:
                    raise HandError("scope must be hand, session or all")
            finally:
                conn.close()
        elif scope not in ("hand", "session", "all"):
            raise HandError("scope must be hand, session or all")
        version = handmath.EVALUATOR_VERSION if version is None else version
        job = {"id": secrets.token_hex(4), "scope": scope, "total": len(targets), "done": 0, "failed": 0, "state": "running",
               "version": version, "evaluator": handmath.EVALUATOR, "error": None}
        with self.lock:
            self.jobs[job["id"]] = job
            for old in list(self.jobs)[:-self.KEEP]:
                del self.jobs[old]
        thread = threading.Thread(target=self._run, args=(job, targets, reveal), daemon=True)
        thread.start()
        job["thread"] = thread
        return self.view(job["id"])

    def _run(self, job, targets, reveal):
        try:
            for sid, hid in targets:
                try:
                    self._redo(sid, hid, reveal, job["version"])
                except HandError:
                    job["failed"] += 1
                job["done"] += 1
            job["state"] = "done"
        except Exception as exc:
            job["error"], job["state"] = str(exc) or type(exc).__name__, "error"

    def _redo(self, sid, hid, reveal, version):
        conn = self.history.connect(create=False)
        try:
            conn.execute("DELETE FROM evaluations WHERE hand_id = ? AND evaluator = ? AND evaluator_version = ? AND params_digest = ?",
                         (hid, handmath.EVALUATOR, version, params_digest(reveal)))
        finally:
            conn.close()
        evaluate_hand(self.history, sid, hid, reveal, version)

    def view(self, job_id) -> dict:
        with self.lock:
            job = self.jobs.get(job_id)
        if job is None:
            raise HandError("Unknown job")
        return {k: v for k, v in job.items() if k != "thread"}

    def wait(self, job_id, timeout=120):
        job = self.jobs[job_id]
        job["thread"].join(timeout)
        return self.view(job_id)


def chart_check(stored, chart_set):
    """Where the person's first heads-up preflop action stands against their own chart ("Use at the table"), or None when the chart cannot
    be applied exactly to this hand. Only a mapped spot that the chart has filled in counts, and only for a Hold'em hand at the stack depth
    and table size the chart is for. Returns {chart, spot, spot_id, did, weights, says}: `weights` is what the chart gives each action of the
    spot (fold is the rest), `says` the one action it gives full weight (None for a mixed answer). This compares with the person's own chart,
    which is not a solver's answer."""
    from . import charts
    meta = stored["played"]
    if not chart_set or chart_set.get("table") != "heads-up" or meta["game"] != "nlhe" or len(stored["players"]) != 2:
        return None
    big, hero = stored["blinds"]["big"], meta["hero"]
    me = next(p for p in stored["players"] if p["name"] == hero)
    if abs(me["stack"] / big - chart_set["stack_bb"]) > 0.01 or len(me["cards"]) != 2:
        return None
    actions = stored["actions"]
    mine = next((i for i, a in enumerate(actions) if a["player"] == hero), None)
    if mine is None:
        return None
    if stored["players"][0]["name"] == hero:                      # small blind / button: opens
        spot, sees = "open-btn", None
    else:                                                          # big blind: answers an open-raise
        if mine != 1 or actions[0]["action"] not in ("bet", "raise", "allin"):
            return None
        spot, sees = "bb-vs-btn", "raise"
    label = charts.spot_index("heads-up")[spot]["label"]
    cls = hand_class(me["cards"])
    try:
        wanted = charts.lookup(chart_set, spot, cls)
    except ValueError:
        return None
    if wanted is None:
        return None
    pure = [a for a, w in wanted.items() if w >= 0.9999]
    raised = actions[mine]["action"] in ("bet", "raise", "allin")
    folded = actions[mine]["action"] == "fold"
    if spot == "open-btn":
        did = "raise" if raised else "fold" if folded else "limp"
    else:
        did = "3-bet" if raised else "fold" if folded else "call"
    return {"chart": chart_set["name"], "chart_id": chart_set.get("id"), "spot": label, "spot_id": spot, "hand_class": cls, "did": did,
            "weights": {k: float(v) for k, v in wanted.items()}, "says": pure[0] if len(pure) == 1 else None}


def off_chart(stored, chart_set):
    """Where the person's first heads-up preflop action differed from their own chart ("Use at the table"), or None.
    Only a mapped spot with a pure answer counts (the chart says one action for every combo of that hand), and only
    for a Hold'em hand at the stack depth and table size the chart is for. This compares with the person's own chart,
    which is not a solver's answer."""
    found = chart_check(stored, chart_set)
    if found is None or found["says"] is None or found["did"] == found["says"]:
        return None                                                # not applicable, a mixed answer (any of its actions is on the chart), or a match
    past = {"raise": "raised", "fold": "folded", "call": "called", "3-bet": "3-bet", "limp": "limped"}
    return {"chart": found["chart"], "spot": found["spot"], "says": found["says"], "did": found["did"],
            "text": f"Off your chart: chart says {found['says']}, you {past[found['did']]}"}


def _rotation_of(meta):
    """The rotation block of a hand as the lists show it, or None for a hand of a single game."""
    r = meta.get("rotation")
    return None if not r else {"id": r["id"], "name": r["name"], "pos": r["pos"], "of": r["of"], "hand_in_block": r.get("hand_in_block"),
                               "block_len": r.get("block_len")}


def _row(hid, stored, flags, chart_set=None, mask=None, journal=0):
    meta = stored["played"]
    finished = meta.get("status", "complete") == "complete"
    return {"off_chart": off_chart(stored, chart_set), "id": hid, "session": meta["session"], "n": meta["n"], "time": meta["time"], "game": meta["game"],
            "game_name": meta["game_name"], "stakes": meta["stakes"], "opponent": (mask or {}).get(meta["opponent"]["label"], meta["opponent"]["label"]),
            "hero_cards": meta["hero_cards"], "net_chips": meta["net_chips"] if finished else None,
            "net_bb": meta["net_bb"] if finished else None, "status": meta.get("status", "complete"),
            "unfinished": not finished, "cards_up": bool(meta.get("cards_up")), "staged": bool(meta.get("staged")),
            "showdown": meta["showdown"], "kind": meta.get("kind"), "unit": meta.get("unit", "chips"), "currency": meta.get("currency"),
            "rotation": _rotation_of(meta), "journal": journal,
            "flags": None if flags is None else flags["flags"],
            "decisions": None if flags is None else flags["decisions"],
            "first_decision": None if flags is None else flags["first_decision"]}


def _check_filters(flt):
    flt = flt if isinstance(flt, dict) else {}
    result, text = flt.get("result"), flt.get("text", "")
    if result not in (None, "", "won", "lost"):
        raise HandError("result must be won or lost")
    if type(text) is not str or len(text) > 40:
        raise HandError("The search text can be up to 40 characters")
    for key in ("game", "session"):
        if flt.get(key) not in (None, "") and type(flt[key]) is not str:
            raise HandError(f"{key} must be text")
    if flt.get("session"):
        PlayHistory._sid(flt["session"])
    mix = flt.get("rotation")
    if mix not in (None, "") and (type(mix) is not str or not re.fullmatch(r"[a-z0-9-]{1,40}", mix)):
        raise HandError("rotation must be the id of a mix")
    return {"game": flt.get("game") or None, "session": flt.get("session") or None, "rotation": mix or None, "result": result or None,
            "flagged": bool(flt.get("flagged")), "journal": bool(flt.get("journal")), "unreviewed": bool(flt.get("unreviewed")), "text": text.strip()}


def _fits(stored, flt, flags, journal=1):
    """`journal` is how many journal entries the hand has (only the "has journal entries" filter reads it)."""
    meta = stored["played"]
    if flt["result"] == "won" and meta["net_chips"] <= 0 or flt["result"] == "lost" and meta["net_chips"] >= 0:
        return False
    if flt["text"] and not search_matches(flt["text"], meta["hero_cards"]):
        return False
    if flt["journal"] and not journal:
        return False
    return not flt["flagged"] or bool(flags and flags["flags"])


def listing(history, flags, flt=None, reveal=False, work=MAX_FLAG_WORK) -> dict:
    """Sessions newest first, with how many of their hands fit the filters. Flagged-only needs each hand's flags;
    up to `work` uncomputed hands are worked out per call and `pending` says how many remain."""
    flt = _check_filters(flt)
    sessions, pending, games, mixes = [], 0, {}, {}
    from . import journal as journal_module
    notes = journal_module.counts(history) if flt["journal"] else {}
    for info in history.sessions():
        for key in info.get("games", []):
            games[key] = _game_name(key) if key == "concept" or key in hands_module.VARIANTS else key
        if info.get("rotation"):
            mixes[info["rotation"]["id"]] = info["rotation"]["name"]
        if flt["session"] and info["id"] != flt["session"] or flt["game"] and flt["game"] not in info.get("games", []):
            continue
        if flt["rotation"] and (info.get("rotation") or {}).get("id") != flt["rotation"]:
            continue
        if flt["unreviewed"] and info.get("reviewed"):
            continue
        shown = info["hands"]
        if flt["result"] or flt["text"] or flt["flagged"] or flt["journal"]:
            shown = 0
            for hid, stored in history.hands_of(info["id"], study=True, unfinished=True):
                meta = stored["played"]
                if flt["game"] and meta["game"] != flt["game"] or flt["rotation"] and (meta.get("rotation") or {}).get("id") != flt["rotation"]:
                    continue
                got = flags.cached(info["id"], hid, reveal) if flt["flagged"] else None
                if flt["flagged"] and got is None:
                    if work > 0:
                        work -= 1
                        got = flags.get(info["id"], hid, reveal)
                    else:
                        pending += 1
                        continue
                shown += _fits(stored, flt, got, notes.get(hid, 0))
            if not shown:
                continue
        sessions.append({**info, "shown": shown})
    return {"sessions": sessions, "games": [{"key": k, "name": n} for k, n in sorted(games.items(), key=lambda kv: kv[1])],
            "rotations": [{"id": k, "name": n} for k, n in sorted(mixes.items(), key=lambda kv: kv[1])], "pending": pending, "total_hands": sum(s["hands"] for s in history.sessions()), "filters": flt}


def session_view(history, flags, session_id, flt=None, reveal=False, work=MAX_FLAG_WORK, chart_set=None) -> dict:
    """One session's hands (newest hand last), each with its flag count, plus what the scoreboard needs to be restored."""
    flt = _check_filters(flt)
    info = history.session_info(session_id)
    from . import players as players_module
    mask = players_module.history_mask(history)
    from . import journal as journal_module
    notes = journal_module.counts(history)
    rows, pending, won = [], 0, 0
    everything = history.hands_of(session_id, study=True, unfinished=True)
    for hid, stored in everything:
        meta = stored["played"]
        won += meta["net_chips"] > 0 and not meta.get("cards_up") and meta.get("status", "complete") == "complete"
        if flt["game"] and meta["game"] != flt["game"] or flt["rotation"] and (meta.get("rotation") or {}).get("id") != flt["rotation"]:
            continue
        got = flags.cached(session_id, hid, reveal)
        if got is None and work > 0:
            work -= 1
            got = flags.get(session_id, hid, reveal)
        elif got is None:
            pending += 1
        if flt["flagged"] and got is None:
            continue
        if _fits(stored, flt, got, notes.get(hid, 0)):
            rows.append(_row(hid, stored, got, chart_set, mask, notes.get(hid, 0)))
    return {"session": info, "hands": rows, "pending": pending,
            "score": {"hands": info["counted"], "won": won, "net": info["net_chips"], "bb": info["net_bb"]}}


# ---------- session results: statistics counted from the stored rows ----------
AGGRESSIVE = ("bet", "raise", "all-in")
POSTFLOP = ("Flop", "Turn", "River")

DEFINITIONS = [
    ("Hands, net bb, bb/100", "Hands is the number of stored hands. Net bb is the sum of each hand's result divided by that hand's big blind. bb/100 is net bb times 100 divided by hands."),
    ("VPIP", "Of the hands where you had a decision before the flop, the share where your first action put chips in on purpose: a call (a small blind completing counts), a bet, a raise or an all-in. Checking the big blind and folding do not count."),
    ("Preflop raise (PFR)", "Of the same hands, the share where you bet, raised or went all in before the flop."),
    ("3-bet", "Of the hands where, before the flop, you faced exactly one raise by another player and had not raised yet, the share where you raised again. The blinds are not raises."),
    ("Aggression by street", "On the flop, turn and river: bets, raises and all-ins divided by calls. Checks and folds are not counted. Shown as 'none' when you made no calls."),
    ("Went to showdown", "The share of all hands where your own hand was shown down at the end."),
    ("Won at showdown", "Of the hands where your hand was shown down, the share where you won chips."),
    ("Fold to bet", "On the flop, turn and river, of your decisions with something to call, the share that were folds."),
    ("Time on the clock", "Only for hands played on a chess clock. Average time per decision is the time the clock was charged for your decisions (the raw time less the 300 ms grace, up to the whole bank at a flag fall), by street; "
     "'won' and 'lost' pots are the hands where your result was above or below zero. A flag fall is a decision where your time ran out and the table checked or folded for you; a hand in snap mode is one where at least one of your decisions was made in snap time."),
    ("C-bet (heads-up only)", "In two-player hands where your last action before the flop was the last bet or raise of the round, of the hands where you then had a flop decision with nothing to call, the share where you bet or went all in."),
]


def _game_name(key):
    return hands_module.VARIANTS[key].name if key in hands_module.VARIANTS else "Designed game"


def _board_game(key):
    variant = hands_module.VARIANTS.get(key)
    return variant is None or (getattr(variant, "family", "board") == "board" and not getattr(variant, "research", ""))


def _pct(count, total):
    return round(count * 100 / total, 1) if total else None


def _share(count, total):
    return {"hands": total, "count": count, "pct": _pct(count, total)}


def _facts(hand, acts):
    mine = [a for a in acts if a["is_hero"]]
    pre = [a for a in acts if a["street"] == "Preflop"]
    my_pre = [a for a in pre if a["is_hero"]]
    out = {"vpip": any(a["action"] in ("call", *AGGRESSIVE) for a in my_pre), "pfr": any(a["action"] in AGGRESSIVE for a in my_pre),
           "decided_preflop": bool(my_pre), "three_bet_chance": False, "three_bet": False,
           "fold_chances": 0, "folds": 0, "cbet_chance": False, "cbet": False, "streets": {s: [0, 0] for s in POSTFLOP}}
    raises, mine_raised = 0, False
    for a in pre:
        if a["is_hero"]:
            if raises == 1 and not mine_raised:
                out["three_bet_chance"] = True
                out["three_bet"] = a["action"] in AGGRESSIVE
                break
            mine_raised = mine_raised or a["action"] in AGGRESSIVE
        elif a["action"] in AGGRESSIVE:
            raises += 1
    for a in mine:
        if a["street"] in POSTFLOP:
            if a["action"] in AGGRESSIVE:
                out["streets"][a["street"]][0] += 1
            elif a["action"] == "call":
                out["streets"][a["street"]][1] += 1
            if a["to_call"] > 0:
                out["fold_chances"] += 1
                out["folds"] += a["action"] == "fold"
    aggressors = [a for a in pre if a["action"] in AGGRESSIVE]
    if hand["players"] == 2 and aggressors and aggressors[-1]["is_hero"]:
        first = next((a for a in mine if a["street"] == "Flop"), None)
        if first is not None and first["to_call"] == 0:
            out["cbet_chance"] = True
            out["cbet"] = first["action"] in ("bet", "all-in")
    return out


STREAK_ORDER = ("Preflop", "Flop", "Turn", "River")


def time_stats(rows, timed):
    """The hero's thinking time over the hands that were played on a chess clock (None when none was): average time per decision by
    street, in pots won and in pots lost, flag falls, and hands with a snap-time decision. Counts and averages of stored decisions."""
    mine = [(r, timed[r["id"]]) for r in rows if timed.get(r["id"])]
    if not mine:
        return None
    by_street, won, lost = {}, [0, 0], [0, 0]
    flags = snap_hands = decisions = total = 0
    for r, clock in mine:
        spent = [d["ms"] for d in clock["decisions"]]
        decisions += len(spent)
        total += sum(spent)
        flags += sum(1 for d in clock["decisions"] if d["flag"])
        snap_hands += any(d["snap"] for d in clock["decisions"])
        for d in clock["decisions"]:
            slot = by_street.setdefault(d["street"], [0, 0])
            slot[0] += d["ms"]
            slot[1] += 1
        bucket = won if r["result_chips"] > 0 else lost if r["result_chips"] < 0 else None
        if bucket is not None:
            bucket[0] += sum(spent)
            bucket[1] += len(spent)
    avg = lambda a: round(a[0] / a[1] / 1000, 2) if a[1] else None
    order = [s for s in STREAK_ORDER if s in by_street] + sorted(s for s in by_street if s not in STREAK_ORDER)
    return {"hands": len(mine), "decisions": decisions, "flag_falls": flags, "snap_hands": snap_hands,
            "avg_decision_s": round(total / decisions / 1000, 2) if decisions else None,
            "avg_s_by_street": {s: {"decisions": by_street[s][1], "avg_s": avg(by_street[s])} for s in order},
            "won_pots": {"decisions": won[1], "avg_s": avg(won)}, "lost_pots": {"decisions": lost[1], "avg_s": avg(lost)}}


def stats(history, session=None, game=None, include_study=False, extra=None) -> dict:
    """The results of the hero's played hands (one session, or all of them): a line of cumulative big blinds, tiles, and the
    Hold'em starting-hand grid. Every number is a pure function of the stored `hands` and `actions` rows (see DEFINITIONS),
    so the same rows always give the same output, and `digest` is a hash of that output.
    `extra` is (clauses, args) for more conditions on the `hands` columns (the goals tracker's period, table size, stake and
    source filters); the hands it leaves out are not counted anywhere, so every number follows the same filtered set."""
    if session:
        history._sid(session)
    if game is not None and type(game) is not str:
        raise HandError("game must be text")
    if session:
        history.session_info(session)                       # raises for an unknown session
    rows, acts, excluded, bases = [], {}, {"cards_up": 0, "unfinished": 0}, {}
    timed_hands = {}
    conn = history.connect(create=False)
    if conn is not None:
        try:
            where, args = ["status = 'complete'"], []
            if not include_study:
                where.append("cards_up = 0")
            if session:
                where.append("session_id = ?"); args.append(session)
            if game:
                where.append("game = ?"); args.append(game)
            more, more_args = (list(extra[0]), list(extra[1])) if extra else ([], [])
            where += more
            args += more_args
            for left, count in (("cards_up", "cards_up = 1 AND status = 'complete'"), ("unfinished", "status != 'complete'")):
                excluded[left] = 0 if (left == "cards_up" and include_study) else conn.execute(
                    "SELECT COUNT(*) FROM hands WHERE " + count + (" AND session_id = ?" if session else "") + (" AND game = ?" if game else "")
                    + "".join(" AND " + c for c in more), [a for a in (session, game) if a] + more_args).fetchone()[0]
            rows = [dict(r) for r in conn.execute(
                "SELECT id, session_id, seq, played_at, game, players, hero_cards, result_chips, result_bb, went_to_showdown, big_blind,"
                + (" rotation_id, rotation_pos" if schema_version(conn) >= 9 else " NULL AS rotation_id, NULL AS rotation_pos") + " FROM hands"
                + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY played_at, session_id, seq, id", args)]
            # a rotation hand: the base stake it was dealt from, and its unit
            for t in conn.execute("SELECT id, meta_json FROM hands WHERE rotation_id IS NOT NULL"
                                  + (" AND " + " AND ".join(where) if where else ""), args) if schema_version(conn) >= 9 else ():
                try:
                    block = json.loads(t["meta_json"])["rotation"]
                    bases[t["id"]] = (block["base"], block.get("unit", "small bet"), block.get("concept"))
                except (ValueError, KeyError, TypeError):
                    continue
            for a in conn.execute("SELECT a.* FROM actions a WHERE a.hand_id IN (SELECT id FROM hands"
                                  + (" WHERE " + " AND ".join(where) if where else "") + ") ORDER BY a.hand_id, a.idx", args):
                acts.setdefault(a["hand_id"], []).append(dict(a))
            for t in conn.execute("SELECT id, meta_json FROM hands WHERE meta_json LIKE '%\"clock\"%'"
                                  + (" AND " + " AND ".join(where) if where else ""), args):
                try:
                    timed_hands[t["id"]] = json.loads(t["meta_json"]).get("clock")
                except ValueError:
                    continue
        finally:
            conn.close()
    n = len(rows)
    for r in rows:      # the unit of every hand's result: its own big blind, or for a rotation hand the base stake (games of a mix have different big blinds)
        r["ubb"] = round(r["result_chips"] / bases[r["id"]][0], 4) if r["id"] in bases else r["result_bb"]
    total_bb = round(sum(r["ubb"] for r in rows), 4)
    cumulative, series, facts = 0.0, [], []
    for number, r in enumerate(rows, 1):
        cumulative = round(cumulative + r["ubb"], 4)
        series.append({"hand": number, "session": r["session_id"], "id": r["id"], "bb": r["ubb"], "cumulative": cumulative})
        facts.append(_facts(r, acts.get(r["id"], [])) if _board_game(r["game"]) else _facts(r, []))
    pick = lambda r: ({"bb": r["ubb"], "session": r["session_id"], "id": r["id"], "n": r["seq"]} if r else None)
    wins, losses = [r for r in rows if r["ubb"] > 0], [r for r in rows if r["ubb"] < 0]
    seen = [r for r in rows if r["went_to_showdown"]]
    deciding = [f for f in facts if f["decided_preflop"]]
    streets = {s: [sum(f["streets"][s][0] for f in facts), sum(f["streets"][s][1] for f in facts)] for s in POSTFLOP}
    bets, calls = sum(v[0] for v in streets.values()), sum(v[1] for v in streets.values())
    factor = lambda b, c: round(b / c, 2) if c else None
    chances = [f for f in facts if f["three_bet_chance"]]
    cbets = [f for f in facts if f["cbet_chance"]]
    classes, skipped = {}, {}
    for r in rows:
        cards = [r["hero_cards"][i:i + 2] for i in range(0, len(r["hero_cards"]), 2)]
        cls = hand_class(cards) if r["game"] == "nlhe" else None
        if cls:
            c = classes.setdefault(cls, {"n": 0, "net_bb": 0.0})
            c["n"] += 1
            c["net_bb"] = round(c["net_bb"] + r["result_bb"], 4)
        else:
            tag = r["game"] + ("?" if r["game"] == "nlhe" and not r["hero_cards"] else "")     # "?": an imported hand whose hole cards are not known
            skipped[tag] = skipped.get(tag, 0) + 1
    other = {}
    for r in rows:
        if not _board_game(r["game"]):
            other[_game_name(r["game"])] = other.get(_game_name(r["game"]), 0) + 1
    notes = []
    if other:
        notes.append("%s counted in hands, results and showdowns only. VPIP, preflop raise, 3-bet, aggression by street, fold to bet and "
                     "c-bet are defined by the preflop and flop streets of the board games, so these hands are left out of them. The starting-hand grid "
                     "is Hold'em only." % ", ".join(f"{c} {name} hand{'s' if c != 1 else ''}" for name, c in sorted(other.items())))
    if excluded["cards_up"]:
        notes.append("%d hand%s played with the cards up (study mode) %s left out of these results, because you saw every hand's cards."
                     % (excluded["cards_up"], "" if excluded["cards_up"] == 1 else "s", "is" if excluded["cards_up"] == 1 else "are"))
    if excluded["unfinished"]:
        notes.append("%d unfinished hand%s %s left out: no result." % (excluded["unfinished"], "" if excluded["unfinished"] == 1 else "s",
                                                                    "is" if excluded["unfinished"] == 1 else "are"))
    timed = time_stats(rows, timed_hands)
    out = {"hands": n, "net_bb": total_bb, "excluded": excluded, "time": timed, "study_included": bool(include_study), "net_chips": sum(r["result_chips"] for r in rows),
           "bb_per_100": round(total_bb * 100 / n, 2) if n else None,
           "biggest_win": pick(max(wins, key=lambda r: (r["ubb"], r["played_at"]), default=None)),
           "biggest_loss": pick(min(losses, key=lambda r: (r["ubb"], r["played_at"]), default=None)),
           "showdowns": {"hands": len(seen), "won": sum(r["result_chips"] > 0 for r in seen),
                         "pct": _pct(sum(r["result_chips"] > 0 for r in seen), len(seen))},
           "went_to_showdown": _share(len(seen), n),
           "vpip": _share(sum(f["vpip"] for f in deciding), len(deciding)),
           "pfr": _share(sum(f["pfr"] for f in deciding), len(deciding)),
           "three_bet": _share(sum(f["three_bet"] for f in chances), len(chances)),
           "fold_to_bet": _share(sum(f["folds"] for f in facts), sum(f["fold_chances"] for f in facts)),
           "cbet": _share(sum(f["cbet"] for f in cbets), len(cbets)),
           "aggression": {"bets_raises": bets, "calls": calls, "factor": factor(bets, calls)},
           "aggression_by_street": {s: {"bets_raises": v[0], "calls": v[1], "factor": factor(*v)} for s, v in streets.items()},
           "series": series, "grid": {"classes": classes, "skipped": [{"game": _game_name(g.rstrip("?")) + (" (hole cards not known)" if g.endswith("?") else ""), "hands": c} for g, c in sorted(skipped.items())]},
           "thin_below": 30, "session": session or None, "game": game or None, "notes": notes,
           "evaluator": {"name": handmath.EVALUATOR, "version": handmath.EVALUATOR_VERSION},
           "definitions": [{"name": a, "text": b} for a, b in DEFINITIONS]}
    if bases:                                                           # a mixed-game rotation: results by game, each in its own unit
        out.update(mixed_units=True, unit=next(iter(bases.values()))[1] + "s", by_game=by_game(rows, bases))
        out["notes"] = out["notes"] + ["Hands from a mixed-game rotation: net chips are comparable, but a big blind is a different size in each game, so the "
                                      "results above are in the base stake of the mix (%s) and the table below counts each game in its own unit."
                                      % out["unit"]]
    out["digest"] = hashlib.sha256(canonical(out).encode()).hexdigest()[:16]
    return out


def by_game(rows, bases):
    """The rotation hands of `rows` grouped by game, in the order the mix lists them: hands, net chips, and the net result in the game's
    own unit: big bets for a fixed-limit game (a big bet is twice the small bet, and the big-blind column of those games is the small
    bet) and big blinds for the no-limit and pot-limit games. Different units are never added together."""
    out = {}
    for r in rows:
        if r["id"] not in bases:
            continue
        ref = bases[r["id"]][2] if len(bases[r["id"]]) > 2 else None          # a designed game of a mix: told apart by its library id
        if ref:
            key, name, structure = "concept:" + ref["id"], ref["name"], ref.get("structure", "")
        else:
            v = hands_module.VARIANTS.get(r["game"])
            key, name, structure = r["game"], _game_name(r["game"]), v.structure if v else ""
        fixed = structure == "fixed-limit"
        entry = out.setdefault(key, {"game": key, "name": name, "pos": r["rotation_pos"], "hands": 0, "net_chips": 0,
                                     "net_units": 0.0, "unit": "big bets" if fixed else "bb", "structure": structure})
        entry["hands"] += 1
        entry["net_chips"] += r["result_chips"]
        entry["net_units"] = round(entry["net_units"] + r["result_chips"] / ((2 if fixed else 1) * r["big_blind"]), 4)
        entry["pos"] = min(entry["pos"], r["rotation_pos"] or entry["pos"])
    for entry in out.values():
        entry["per_100"] = round(entry["net_units"] * 100 / entry["hands"], 2)
    return sorted(out.values(), key=lambda e: (e["pos"] or 0, e["game"]))


# ---------- export and import ----------
HAND_COLUMNS = ("id", "session_id", "seq", "played_at", "source", "game", "small_blind", "big_blind", "ante", "players", "hero_seat",
                "hero_position", "opponent_profile", "seed", "hero_cards", "board", "result_chips", "result_bb", "went_to_showdown", "record_digest",
                "rotation_id", "rotation_name", "rotation_pos")
ACTION_COLUMNS = ("hand_id", "idx", "street", "seat", "is_hero", "action", "amount", "to_call", "pot_before", "stack_before")
DRILL_RUN_COLUMNS = ("id", "created", "finished", "kind", "seed", "planned", "timer_seconds", "version", "repeat_of")
DRILL_ANSWER_COLUMNS = ("run_id", "n", "answered", "type", "qkey", "answer", "millis", "grade", "freq", "ev_given_up_bb", "key_id",
                        "key_version", "key_label", "graded")
GOAL_COLUMNS = ("id", "created", "title", "metric", "params_json", "target", "direction", "period", "due", "status", "notes")
CHECKIN_COLUMNS = ("goal_id", "period_start", "rev", "period_end", "state", "value", "met", "computed_at", "stats_digest", "superseded",
                   "detail_json")
TOURNAMENT_COLUMNS = ("id", "kind", "game", "game_name", "structure_name", "seed", "field", "started", "finished", "status", "buy_in", "practice",
                      "steps", "hero_place", "hero_prize", "mix_name")
ACTIVITY_COLUMNS = ("day", "area", "tool", "game", "seconds", "beats", "utc_offset")
OFC_COLUMNS = ("session", "n", "played", "seed", "hero_points", "bot_points", "hero_foul", "bot_foul", "hero_fl", "bot_fl", "record_json",
               "players", "bot2_points", "bot2_foul", "bot2_fl")      # Open-Face Chinese Pineapple hands (ofc.py); the last four are migration 23's (three players)
EXPORT_NAME = re.compile(r"\d{8}-\d{6}(-\d+)?")


def export_db(history, include_journal=False) -> dict:
    """A consistent copy of the database plus CSV of `hands` and `actions` in `<out>/exports/<timestamp>/`. The person's journal entries are private: the copy
    has none unless `include_journal` (then they are in the copy and in journal.csv, and the answer says how many)."""
    if type(include_journal) is not bool:
        raise HandError("include_journal must be true or false")
    stamp = history.clock().strftime("%Y%m%d-%H%M%S")
    parent = history.base / "exports"
    folder, extra = parent / stamp, 1
    while folder.exists():
        extra += 1
        folder = parent / f"{stamp}-{extra}"
    conn = history.connect()
    try:
        folder.mkdir(parents=True)
        copy = sqlite3.connect(folder / "played.sqlite")
        try:
            conn.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
        finally:
            copy.close()
        from . import players as players_module
        hidden = players_module.scrub_copy(folder / "played.sqlite")       # names the person hid are aliases in the copy, as in the app
        from . import journal as journal_module
        counts = {"journal": journal_module.prepare_copy(folder / "played.sqlite", include_journal)}      # the copy holds no journal entry unless asked
        for table, columns in (("hands", HAND_COLUMNS), ("actions", ACTION_COLUMNS)):
            order = "played_at, session_id, seq" if table == "hands" else "hand_id, idx"
            with open(folder / f"{table}.csv", "w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(columns)
                rows = conn.execute(f"SELECT {', '.join(columns)} FROM {table} ORDER BY {order}").fetchall()
                writer.writerows([tuple(r) for r in rows])
                counts[table] = len(rows)
        files = ["played.sqlite", "hands.csv", "actions.csv"]
        # The records themselves, uncompressed JSON (one hand per line) inside one gzip file: for loading into another database.
        from_copy = sqlite3.connect(folder / "played.sqlite")                # the records come from the copy, so hidden names stay hidden here too
        from_copy.row_factory = sqlite3.Row
        try:
            with gzip.open(folder / "records.jsonl.gz", "wb", compresslevel=9) as handle:
                for row in from_copy.execute(f"SELECT id, session_id, {RECORD_COLUMNS}, meta_json FROM hands ORDER BY played_at, session_id, seq"):
                    line = {"id": row["id"], "session_id": row["session_id"], "record": json.loads(record_text(row)),
                            "played": json.loads(row["meta_json"])}
                    handle.write((canonical(line) + "\n").encode("utf-8"))
            if players_module.has_tables(from_copy):
                (folder / "players.csv").write_text(players_module.players_csv(from_copy), encoding="utf-8", newline="")
                counts["players"] = from_copy.execute("SELECT COUNT(*) FROM players").fetchone()[0]
        finally:
            from_copy.close()
        files.append("records.jsonl.gz")
        if "players" in counts:
            files.append("players.csv")
        if include_journal and counts["journal"]:
            (folder / "journal.csv").write_text(journal_module.entries_csv(conn), encoding="utf-8", newline="")
            files.append("journal.csv")
        from . import tracker as tracker_module
        for table, text in zip(("tracker_events", "tracker_entries"), tracker_module.TrackerService(history).csv_tables(conn)):     # the tournament tracker's own log: the account's own export carries it
            counts[table] = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            if counts[table] > 0:
                (folder / f"{table}.csv").write_text(text, encoding="utf-8", newline="")
                files.append(f"{table}.csv")
        for table, columns in (("drill_runs", DRILL_RUN_COLUMNS), ("drill_answers", DRILL_ANSWER_COLUMNS),
                               ("goals", GOAL_COLUMNS), ("goal_checkins", CHECKIN_COLUMNS),
                               ("tournaments", TOURNAMENT_COLUMNS), ("activity", ACTIVITY_COLUMNS), ("ofc_hands", OFC_COLUMNS)):   # drill results, goals, tournaments, active time and Open-Face hands, when there are any
            order = {"drill_runs": "created, id", "drill_answers": "run_id, n", "goals": "created, id", "goal_checkins": "goal_id, period_start, rev",
                     "tournaments": "started, id", "activity": "day, area, tool, game", "ofc_hands": "session, n"}[table]
            rows = conn.execute(f"SELECT {', '.join(columns)} FROM {table} ORDER BY {order}").fetchall()
            counts[table] = len(rows)
            if rows:
                with open(folder / f"{table}.csv", "w", newline="", encoding="utf-8") as handle:
                    writer = csv.writer(handle)
                    writer.writerow(columns)
                    writer.writerows([tuple(r) for r in rows])
                files.append(f"{table}.csv")
    finally:
        conn.close()
    return {"folder": str(folder.resolve()), "name": folder.name, "hands": counts["hands"], "actions": counts["actions"],
            "drill_runs": counts["drill_runs"], "drill_answers": counts["drill_answers"], "goals": counts["goals"],
            "goal_checkins": counts["goal_checkins"], "tournaments": counts["tournaments"], "activity_rows": counts["activity"], "ofc_hands": counts["ofc_hands"], "players": counts.get("players", 0), "hidden_names_replaced": hidden, "journal_included": include_journal,
            "journal_entries": counts["journal"], "tracker_entries": counts["tracker_entries"], "files": files}


def list_exports(history) -> list[dict]:
    parent = history.base / "exports"
    if not parent.is_dir():
        return []
    out = []
    for folder in sorted(parent.iterdir(), reverse=True):
        if EXPORT_NAME.fullmatch(folder.name) and not folder.is_symlink() and (folder / "played.sqlite").is_file():
            out.append({"name": folder.name, "folder": str(folder.resolve())})
    return out


def import_db(history, name) -> dict:
    """Merge an export from `<out>/exports/<name>/played.sqlite` into this database, skipping hands whose digest is already here."""
    if type(name) is not str or not EXPORT_NAME.fullmatch(name):
        raise HandError("Choose one of the exports listed")
    source = history.base / "exports" / name / "played.sqlite"
    if source.is_symlink() or not source.is_file():
        raise HandError("That export was not found")
    with history.lock:
        conn = history.connect()
        try:
            conn.execute("ATTACH DATABASE ? AS other", (str(source),))
            try:
                theirs = conn.execute("SELECT COALESCE(MAX(version), 0) FROM other.schema_version").fetchone()[0]
            except sqlite3.DatabaseError:
                raise HandError("That file is not a played-hand database") from None
            if theirs != schema_version(conn):
                raise HandError(f"That export uses schema version {theirs}; this copy reads version {schema_version(conn)}")
            added = skipped = notes = 0
            arrived = []                                         # (played_at, game) of the finished hands that count, for the site's counters
            conn.execute("BEGIN IMMEDIATE")
            try:
                for h in conn.execute("SELECT * FROM other.hands ORDER BY played_at, session_id, seq").fetchall():
                    if conn.execute("SELECT 1 FROM main.hands WHERE record_digest = ?", (h["record_digest"],)).fetchone():
                        skipped += 1
                        continue
                    s = conn.execute("SELECT * FROM other.sessions WHERE id = ?", (h["session_id"],)).fetchone()
                    if not conn.execute("SELECT 1 FROM main.sessions WHERE id = ?", (h["session_id"],)).fetchone():
                        conn.execute("INSERT INTO main.sessions (id, started, ended, name, hero, notes) VALUES (?,?,?,?,?,?)",
                                     (s["id"], s["started"], s["ended"], s["name"], s["hero"], s["notes"]))
                    new_id = h["id"]
                    if conn.execute("SELECT 1 FROM main.hands WHERE id = ?", (new_id,)).fetchone():
                        new_id = f"{h['seq']:04d}-{h['record_digest'][:6]}"
                    seq = h["seq"]
                    if conn.execute("SELECT 1 FROM main.hands WHERE session_id = ? AND seq = ?", (h["session_id"], seq)).fetchone():
                        seq = conn.execute("SELECT MAX(seq) + 1 FROM main.hands WHERE session_id = ?", (h["session_id"],)).fetchone()[0]
                    values = dict(h)
                    values.update(id=new_id, seq=seq)
                    names = list(values)
                    conn.execute(f"INSERT INTO main.hands ({', '.join(names)}) VALUES ({', '.join('?' * len(names))})", [values[k] for k in names])
                    conn.execute(f"INSERT INTO main.actions ({', '.join(ACTION_COLUMNS)}) SELECT ?, {', '.join(ACTION_COLUMNS[1:])}"
                                 " FROM other.actions WHERE hand_id = ?", (new_id, h["id"]))
                    conn.execute("INSERT INTO main.evaluations (hand_id, evaluator, evaluator_version, params_digest, created, result_json, result_z)"
                                 " SELECT ?, evaluator, evaluator_version, params_digest, created, result_json, result_z"
                                 " FROM other.evaluations WHERE hand_id = ?", (new_id, h["id"]))
                    conn.execute("INSERT INTO main.evaluation_decisions SELECT ?, evaluator, evaluator_version, params_digest, idx, pot_odds,"
                                 " equity, basis, flag, call_ev FROM other.evaluation_decisions WHERE hand_id = ?", (new_id, h["id"]))
                    conn.execute("UPDATE main.sessions SET ended = MAX(ended, ?) WHERE id = ?", (h["played_at"], h["session_id"]))
                    conn.execute("INSERT OR IGNORE INTO main.deal_log (id, dealt_at, source, game, table_id)"
                                 " SELECT ?, dealt_at, source, game, table_id FROM other.deal_log WHERE id = ?", (new_id, h["id"]))
                    conn.execute("INSERT OR IGNORE INTO main.hand_events (hand_id, kind, happened)"
                                 " SELECT ?, kind, happened FROM other.hand_events WHERE hand_id = ?", (new_id, h["id"]))
                    conn.execute("INSERT OR IGNORE INTO main.annotations (hand_id, kind, created, data_z)"
                                 " SELECT ?, kind, created, data_z FROM other.annotations WHERE hand_id = ?", (new_id, h["id"]))
                    if conn.execute("SELECT 1 FROM other.sqlite_master WHERE name = 'journal'").fetchone():      # journal entries the export was made with
                        notes += conn.execute("INSERT OR IGNORE INTO main.journal (id, hand_id, kind, step, step_street, step_label, body, tags_json, created,"
                                              " edited, last_reread) SELECT id, ?, kind, step, step_street, step_label, body, tags_json, created, edited,"
                                              " last_reread FROM other.journal WHERE hand_id = ?", (new_id, h["id"])).rowcount
                    for link in conn.execute("SELECT * FROM other.import_hands WHERE hand_id = ?", (h["id"],)).fetchall():   # where an imported hand came from
                        conn.execute("INSERT OR IGNORE INTO main.imports SELECT * FROM other.imports WHERE id = ?", (link["import_id"],))
                        conn.execute("INSERT OR IGNORE INTO main.import_hands (import_id, hand_id, line_from, line_to) VALUES (?,?,?,?)",
                                     (link["import_id"], new_id, link["line_from"], link["line_to"]))
                    added += 1
                    if h["status"] == "complete" and not h["cards_up"] and h["source"] != "import":
                        arrived.append((h["played_at"], h["game"]))
                drills = conn.execute("SELECT COUNT(*) FROM other.drill_answers o WHERE NOT EXISTS (SELECT 1 FROM main.drill_answers m"
                                      " WHERE m.run_id = o.run_id AND m.n = o.n)").fetchone()[0]
                goals = conn.execute("SELECT COUNT(*) FROM other.goals o WHERE NOT EXISTS (SELECT 1 FROM main.goals m WHERE m.id = o.id)").fetchone()[0]
                for table in ("drill_runs", "drill_answers", "drill_grade_history", "goals", "goal_checkins", "concept_events", "activity"):  # these merge by their own ids (an active-time row already here is kept as it is: importing the same export again never adds time)
                    names = ", ".join(r[1] for r in conn.execute(f"PRAGMA main.table_info({table})"))
                    conn.execute(f"INSERT OR IGNORE INTO main.{table} ({names}) SELECT {names} FROM other.{table}")
                ofc_added = 0
                if conn.execute("SELECT 1 FROM other.sqlite_master WHERE name = 'ofc_hands'").fetchone():        # Open-Face hands merge by (session, n): the same export twice adds nothing
                    have = {r[1] for r in conn.execute("PRAGMA other.table_info(ofc_hands)")}          # an export made before migration 23 has fewer columns: the new ones take their defaults (a two-player hand)
                    names = ", ".join(c for c in OFC_COLUMNS if c in have)
                    ofc_added = conn.execute(f"INSERT OR IGNORE INTO main.ofc_hands ({names}) SELECT {names} FROM other.ofc_hands").rowcount
                tournaments = 0
                if conn.execute("SELECT 1 FROM other.sqlite_master WHERE name = 'tournaments'").fetchone():
                    # Finished and abandoned events come across with their stack graph and the other tables' hands. An event still running is
                    # left behind: it could not be resumed here without clashing with one running in this copy.
                    for t in conn.execute("SELECT id, session_id FROM other.tournaments WHERE status != 'running'").fetchall():
                        if conn.execute("SELECT 1 FROM main.tournaments WHERE id = ?", (t["id"],)).fetchone():
                            continue
                        if t["session_id"] and not conn.execute("SELECT 1 FROM main.sessions WHERE id = ?", (t["session_id"],)).fetchone():
                            conn.execute("INSERT OR IGNORE INTO main.sessions (id, started, ended, name, hero, notes)"
                                         " SELECT id, started, ended, name, hero, notes FROM other.sessions WHERE id = ?", (t["session_id"],))
                        for table in ("tournaments", "tournament_hands", "tournament_points"):
                            names = ", ".join(r[1] for r in conn.execute(f"PRAGMA main.table_info({table})"))
                            key = "id" if table == "tournaments" else "tournament_id"
                            conn.execute(f"INSERT OR IGNORE INTO main.{table} ({names}) SELECT {names} FROM other.{table} WHERE {key} = ?", (t["id"],))
                        tournaments += 1
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.execute("DETACH DATABASE other")
        finally:
            conn.close()
    from . import activity as activity_module
    for stamp, game in arrived:
        history.emit("hands", activity_module.local_day(stamp)[0], game)
    from . import players as players_module
    players_module.backfill(history)                       # the merged hands get their per-seat rows (the players of the other database are not merged: names are rebuilt from the records)
    return {"added": added, "skipped": skipped, **({"drill_answers": drills} if drills else {}), **({"goals": goals} if goals else {}),
            **({"tournaments": tournaments} if tournaments else {}), **({"journal": notes} if notes else {}), **({"ofc_hands": ofc_added} if ofc_added else {})}
