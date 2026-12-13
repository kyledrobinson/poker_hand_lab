"""The site's feed of hands worth studying (docs/HUD_SPEC.md, stage D). Server mode only; strictly opt-in.

What is shared, and how: a hand is COPIED when it is shared into the site's own database. The copy is the record as a viewer would get it, with the
person's name replaced by their chosen handle (or "Anonymous") and the bots named as built-in bots; it carries no account id, no session id and
none of the player-profile data, and its time is rounded to the minute. Which account shared a copy is kept in a separate table that no reader route
selects from (it exists so the sharer can take the copy off, so an account's deletion takes its copies off, and so the daily limit can be counted).
Reading the feed never opens any account's database. Hands appear only after they are finished.
"""
import hashlib
import json
import re
import secrets
import threading
from collections import OrderedDict
from datetime import datetime, timezone

from . import hands, interest, played
from .quota import QuotaError

DAILY_SHARES = 30             # shares per account per day, automatic and manual together
FEED_CAP = 2000               # hands kept on the feed; the oldest go first
PAGE = 40
HANDLE = re.compile(r"[A-Za-z0-9 _-]{3,20}")
ANONYMOUS = "Anonymous"
KEEP_RECORD = ("format", "variant", "blinds", "players", "board", "actions")
SCHEMA = [
    """CREATE TABLE IF NOT EXISTS feed_hands (
        id TEXT NOT NULL PRIMARY KEY, digest TEXT NOT NULL UNIQUE, at TEXT NOT NULL, handle TEXT NOT NULL, game TEXT NOT NULL, game_name TEXT NOT NULL,
        stakes TEXT NOT NULL, keys TEXT NOT NULL, reasons_json TEXT NOT NULL, points INTEGER NOT NULL, version INTEGER NOT NULL, record_z BLOB NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS feed_by_time ON feed_hands (at DESC)",
    # Which account shared which copy. Never selected by a reader route.
    """CREATE TABLE IF NOT EXISTS feed_owner (
        feed_id TEXT NOT NULL PRIMARY KEY REFERENCES feed_hands(id) ON DELETE CASCADE, user_id TEXT NOT NULL, day TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS feed_owner_by_user ON feed_owner (user_id)",
    """CREATE TABLE IF NOT EXISTS feed_settings (
        user_id TEXT NOT NULL PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, share INTEGER NOT NULL DEFAULT 0, handle TEXT)""",
    "CREATE UNIQUE INDEX IF NOT EXISTS feed_handle_unique ON feed_settings (lower(handle)) WHERE handle IS NOT NULL",
    """CREATE TABLE IF NOT EXISTS feed_quota (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, day))""",
]


def validate_handle(value):
    """The handle, or ValueError saying what is wrong. None or "" means Anonymous (returned as None)."""
    if value is None or value == "":
        return None
    if type(value) is not str:
        raise ValueError("The handle must be text")
    if not HANDLE.fullmatch(value):
        raise ValueError("A handle is 3 to 20 characters: letters, digits, spaces, hyphens and underscores")
    if value != value.strip() or "  " in value:
        raise ValueError("A handle cannot start or end with a space or have two spaces in a row")
    if not re.search(r"[A-Za-z0-9]", value):
        raise ValueError("A handle needs at least one letter or digit")
    low = value.lower()
    if low == ANONYMOUS.lower() or low.startswith("built-in bot") or low in ("admin", "administrator", "site owner", "owner"):
        raise ValueError("That handle is reserved")
    if re.search(r"\bat\b.*\bdot\b|\bdot\b.*\bcom\b|\bgmail\b|\bhotmail\b|\byahoo\b|\boutlook\b", low):
        raise ValueError("A handle cannot look like an email address")
    return value


def minute(stamp):
    """An ISO stamp rounded down to the minute: 2026-03-10T12:00:41Z -> 2026-03-10T12:00Z."""
    return stamp[:16] + "Z"


def bot_names(record, hero):
    labels = {p.label for p in __import__("poker_lab.table_agents", fromlist=["PROFILES"]).PROFILES}
    others = [p["name"] for p in record["players"] if p["name"] != hero]
    plain = [re.sub(r" \(bot\)$", "", n) for n in others]
    if len(set(plain)) == len(plain) and all(n in labels for n in plain):
        return {n: f"{b} (built-in bot)" for n, b in zip(others, plain)}
    return {n: f"Built-in bot {i + 1}" for i, n in enumerate(others)}


def anonymise(record, hero, alias):
    """A copy of the record that names nobody: the person is `alias`, every other player a built-in bot. Only the keys a replay needs are kept."""
    names = {hero: alias, **bot_names(record, hero)}
    out = {k: json.loads(json.dumps(record[k])) for k in KEEP_RECORD if k in record}
    for player in out["players"]:
        player["name"] = names[player["name"]]
    for action in out["actions"]:
        action["player"] = names[action["player"]]
    if len({p["name"].lower() for p in out["players"]}) != len(out["players"]):
        raise ValueError("That hand cannot be shared under this handle")
    return out


def digest_of(record):
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


class FeedStore:
    """The feed's tables in site.db. Methods that serve readers return rows without any account column."""

    def __init__(self, site):
        self.site = site
        with site.conn() as c:
            for statement in SCHEMA:
                c.execute(statement)

    # settings
    def settings(self, uid):
        with self.site.conn() as c:
            row = c.execute("SELECT share, handle FROM feed_settings WHERE user_id = ?", (uid,)).fetchone()
        return {"share": bool(row["share"]), "handle": row["handle"]} if row else {"share": False, "handle": None}

    def save_settings(self, uid, share, handle):
        import sqlite3
        try:
            with self.site.tx() as c:
                if c.execute("SELECT 1 FROM users WHERE id = ?", (uid,)).fetchone() is None:
                    raise ValueError("Unknown account")
                c.execute("INSERT INTO feed_settings (user_id, share, handle) VALUES (?,?,?) ON CONFLICT(user_id) DO UPDATE SET share = excluded.share, handle = excluded.handle",
                          (uid, 1 if share else 0, handle))
        except sqlite3.IntegrityError:
            raise ValueError("That handle is already taken") from None

    def enabled(self):
        return self.site.get_setting("feed_enabled", "1") == "1"

    def set_enabled(self, on):
        self.site.set_setting("feed_enabled", "1" if on else "0")

    # quota
    def take_share(self, uid, day, limit=DAILY_SHARES):
        """Count one share against today's limit; False when the limit is used up."""
        with self.site.tx() as c:
            row = c.execute("SELECT n FROM feed_quota WHERE user_id = ? AND day = ?", (uid, day)).fetchone()
            if row and row["n"] >= limit:
                return False
            c.execute("INSERT INTO feed_quota (user_id, day, n) VALUES (?,?,1) ON CONFLICT(user_id, day) DO UPDATE SET n = n + 1", (uid, day))
            c.execute("DELETE FROM feed_quota WHERE day < date(?, '-7 day')", (day,))
        return True

    def used_today(self, uid, day):
        with self.site.conn() as c:
            row = c.execute("SELECT n FROM feed_quota WHERE user_id = ? AND day = ?", (uid, day)).fetchone()
        return row["n"] if row else 0

    # hands
    def add(self, uid, day, row, cap=FEED_CAP):
        """Insert one copy. Returns (feed id, True); (the id, False) when this account's copy of the same hand is already there; (None, False) when
        another account's identical copy is."""
        import sqlite3
        fid = secrets.token_hex(8)
        with self.site.tx() as c:
            same = c.execute("SELECT id FROM feed_hands WHERE digest = ?", (row["digest"],)).fetchone()
            if same:
                own = c.execute("SELECT 1 FROM feed_owner WHERE feed_id = ? AND user_id = ?", (same["id"], uid)).fetchone()
                return (same["id"], False) if own else (None, False)
            c.execute("INSERT INTO feed_hands (id, digest, at, handle, game, game_name, stakes, keys, reasons_json, points, version, record_z) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                      (fid, row["digest"], row["at"], row["handle"], row["game"], row["game_name"], row["stakes"], " " + " ".join(row["keys"]) + " ",
                       json.dumps(row["reasons"]), row["points"], row["version"], played.pack(json.dumps(row["record"], sort_keys=True))))
            c.execute("INSERT INTO feed_owner (feed_id, user_id, day) VALUES (?,?,?)", (fid, uid, day))
            extra = c.execute("SELECT COUNT(*) FROM feed_hands").fetchone()[0] - cap
            if extra > 0:
                c.execute("DELETE FROM feed_hands WHERE id IN (SELECT id FROM feed_hands ORDER BY at, rowid LIMIT ?)", (extra,))
        return fid, True

    def public(self, r, mine=False):
        return {"id": r["id"], "handle": r["handle"], "at": r["at"], "game": r["game"], "game_name": r["game_name"], "stakes": r["stakes"],
                "points": r["points"], "version": r["version"], "reasons": json.loads(r["reasons_json"]), "mine": mine}

    def listing(self, uid, game=None, reason=None, offset=0, limit=PAGE):
        where, args = [], []
        if game:
            where.append("game = ?"); args.append(game)
        if reason:
            where.append("keys LIKE ?"); args.append(f"% {reason} %")
        sql = ("SELECT id, handle, at, game, game_name, stakes, points, version, reasons_json FROM feed_hands"
               + (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY at DESC, rowid DESC LIMIT ? OFFSET ?")
        with self.site.conn() as c:
            rows = c.execute(sql, (*args, limit, offset)).fetchall()
            mine = {r[0] for r in c.execute("SELECT feed_id FROM feed_owner WHERE user_id = ?", (uid,)).fetchall()}
            games = [dict(r) for r in c.execute("SELECT game, game_name, COUNT(*) AS n FROM feed_hands GROUP BY game ORDER BY n DESC, game").fetchall()]
            total = c.execute("SELECT COUNT(*) FROM feed_hands" + (" WHERE " + " AND ".join(where) if where else ""), args).fetchone()[0]
        return [self.public(r, r["id"] in mine) for r in rows], games, total

    def get(self, fid):
        if not re.fullmatch(r"[0-9a-f]{16}", str(fid)):
            return None
        with self.site.conn() as c:
            return c.execute("SELECT id, digest, handle, at, game, game_name, stakes, points, version, reasons_json, record_z FROM feed_hands WHERE id = ?", (fid,)).fetchone()

    def owner(self, fid):
        with self.site.conn() as c:
            row = c.execute("SELECT user_id FROM feed_owner WHERE feed_id = ?", (fid,)).fetchone()
        return row["user_id"] if row else None

    def mine(self, uid):
        with self.site.conn() as c:
            return [r[0] for r in c.execute("SELECT feed_id FROM feed_owner WHERE user_id = ? ORDER BY rowid", (uid,)).fetchall()]

    def remove(self, fid):
        with self.site.tx() as c:
            return c.execute("DELETE FROM feed_hands WHERE id = ?", (fid,)).rowcount > 0

    def count(self):
        with self.site.conn() as c:
            return c.execute("SELECT COUNT(*) FROM feed_hands").fetchone()[0]

    def forget(self, uid):
        """An account is going: its copies and settings go with it."""
        with self.site.tx() as c:
            c.execute("DELETE FROM feed_hands WHERE id IN (SELECT feed_id FROM feed_owner WHERE user_id = ?)", (uid,))
            c.execute("DELETE FROM feed_settings WHERE user_id = ?", (uid,))
            c.execute("DELETE FROM feed_quota WHERE user_id = ?", (uid,))

    def admin_rows(self, limit=200):
        with self.site.conn() as c:
            rows = c.execute("SELECT id, handle, at, game, game_name, stakes, points, version, reasons_json FROM feed_hands ORDER BY at DESC, rowid DESC LIMIT ?", (limit,)).fetchall()
        return [self.public(r) for r in rows]


class FeedService:
    """The feed's rules: who may share what, building the copy, reading it, studying it, taking it off."""

    def __init__(self, guard):
        self.g = guard
        self.store = FeedStore(guard.site)
        self.sync = False                       # tests: share automatically on the calling thread
        self.cache = OrderedDict()              # feed id -> replay with Decision maths (a replay with equities costs about a second)
        self.cache_lock = threading.Lock()
        self.replays = threading.BoundedSemaphore(2)

    # ---- building a copy
    def build(self, history, session, hand, handle):
        """The row for one of the person's own finished hands. Raises ValueError (a plain message) when it cannot be shared."""
        stored, viewable = history.shareable(session, hand)
        meta = stored["played"]
        if viewable.get("variant") not in hands.RECORDED or viewable["variant"] == "concept":
            raise ValueError("Only hands of the built-in games can go on the feed")
        alias = handle or ANONYMOUS
        record = anonymise(viewable, meta["hero"], alias)
        record["title"] = f"{meta.get('game_name') or record['variant']} hand shared by {alias}"
        record["source"] = f"From the feed, played by {alias}"
        record = hands.normalize(record)
        record = {k: v for k, v in record.items() if k in KEEP_RECORD + ("title", "source")}
        tournament = meta.get("tournament") or None
        context = None
        if tournament and not tournament.get("practice"):
            context = {"players_left": tournament.get("players_left"), "field": tournament.get("field"), "paid": history.tournament_paid(tournament.get("id"))}
        evaluation = None
        try:
            evaluation = played.evaluate_hand(history, session, hand)["summary"]
        except Exception:                                    # the maths could not be worked out: the hand is scored without it
            evaluation = None
        result = interest.score(record, context, evaluation)
        blinds = record["blinds"]
        return {"digest": digest_of(record), "at": minute(meta["time"]), "handle": alias, "game": record["variant"], "game_name": meta.get("game_name") or record["variant"],
                "stakes": f"{blinds['small']}/{blinds['big']}" + (f" ante {blinds['ante']}" if blinds.get("ante") else ""),
                "keys": result["keys"], "reasons": result["reasons"], "points": result["points"], "version": result["version"], "record": record, "listed": result["listed"]}

    def share(self, uid, bundle, session, hand, auto=False):
        """Put one hand on the feed. Returns {"id", "new"}; raises ValueError / QuotaError with a message for the person."""
        if not self.store.enabled():
            raise QuotaError("The feed is switched off on this site.", 403, code="feed-off")
        setting = self.store.settings(uid)
        if not setting["share"]:
            raise QuotaError("Sharing is off. Turn on \"Share my interesting hands on the site feed\" first.", 403, code="feed-share-off")
        history = bundle.lab.history
        row = self.build(history, session, hand, setting["handle"])
        if auto and not row["listed"]:
            return None
        day = self.g.site_today().isoformat()
        if self.store.used_today(uid, day) >= DAILY_SHARES:
            raise QuotaError(f"You have shared {DAILY_SHARES} hands today, the most for one day. Try again tomorrow.", 429, code="feed-limit")
        fid, new = self.store.add(uid, day, row)
        if fid is None:
            raise ValueError("That hand is already on the feed")
        if new:
            self.store.take_share(uid, day)
        history.feed_mark(hand, fid)
        return {"id": fid, "new": new}

    def consider(self, uid, bundle):
        """Called after a finished hand: share it when the person opted in and the hand is above the threshold. Never raises."""
        try:
            if not self.store.enabled() or not self.store.settings(uid)["share"]:
                return
            latest = bundle.lab.history.latest_counted()
            if latest is None:
                return
            self.share(uid, bundle, latest[0], latest[1], auto=True)
        except Exception:
            return

    def consider_later(self, uid, bundle):
        if self.sync:
            return self.consider(uid, bundle)
        threading.Thread(target=self.consider, args=(uid, bundle), daemon=True).start()

    # ---- reading
    def opened(self, fid):
        row = self.store.get(fid)
        if row is None:
            raise ValueError("Unknown hand")
        with self.cache_lock:
            if fid in self.cache:
                self.cache.move_to_end(fid)
                return row, self.cache[fid]
        record = json.loads(played.unpack(row["record_z"]))
        with self.replays:
            out = hands.replay(record, salt=row["digest"])
        out.update(id=row["id"], photo=False, feed={"handle": row["handle"], "at": row["at"], "game_name": row["game_name"], "stakes": row["stakes"],
                                                    "reasons": json.loads(row["reasons_json"]), "points": row["points"]})
        with self.cache_lock:
            self.cache[fid] = out
            while len(self.cache) > 24:
                self.cache.popitem(last=False)
        return row, out

    def study(self, uid, bundle, fid):
        row = self.store.get(fid)
        if row is None:
            raise ValueError("Unknown hand")
        record = json.loads(played.unpack(row["record_z"]))
        record["title"] = f"{row['game_name']} hand from the feed ({row['handle']})"[:120]
        record["source"] = f"From the feed, played by {row['handle']}"
        return {"id": bundle.lab.library.save(record), "title": record["title"]}

    # ---- the person's own
    def remove(self, uid, fid, bundle=None, admin=False):
        if self.store.get(fid) is None:
            raise ValueError("Unknown hand")
        if not admin and self.store.owner(fid) != uid:
            raise ValueError("Unknown hand")             # the same answer for a hand that is not theirs: nothing is revealed
        self.store.remove(fid)
        if bundle is not None:
            bundle.lab.history.feed_unmark(fid)
        return {"ok": True}

    def remove_all(self, uid, bundle=None):
        ids = self.store.mine(uid)
        for fid in ids:
            self.store.remove(fid)
            if bundle is not None:
                bundle.lab.history.feed_unmark(fid)
        return {"removed": len(ids)}

    def mine(self, uid, bundle):
        live = set(self.store.mine(uid))
        return {hand: fid for hand, fid in bundle.lab.history.feed_marks().items() if fid in live}

    # ---- the routes
    def route(self, ctx, name, data):
        g, user = self.g, ctx.user
        uid = user["id"]
        text = lambda key, n=64: _text(data, key, n)
        if name == "settings":
            day = g.site_today().isoformat()
            return {**self.store.settings(uid), "enabled": self.store.enabled(), "shared": len(self.store.mine(uid)), "daily_limit": DAILY_SHARES,
                    "left_today": max(0, DAILY_SHARES - self.store.used_today(uid, day)), "rule": interest.RULE, "version": interest.VERSION,
                    "threshold": interest.THRESHOLD, "left_out": list(interest.LEFT_OUT), "reasons": interest.REASONS}
        if not self.store.enabled():
            raise QuotaError("The feed is switched off on this site.", 403, code="feed-off")
        if name == "list":
            game, reason = data.get("game") or None, data.get("reason") or None
            if game is not None and not re.fullmatch(r"[A-Za-z0-9_.\-]{1,40}", str(game)):
                raise ValueError("Unknown game")
            if reason is not None and reason not in interest.REASONS:
                raise ValueError("Unknown reason")
            offset = data.get("offset", 0)
            if type(offset) is not int or not 0 <= offset <= FEED_CAP:
                raise ValueError("offset must be a whole number")
            rows, games, total = self.store.listing(uid, game, reason, offset)
            now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
            for r in rows:
                r["line"] = interest.line(r["handle"], {"reasons": r["reasons"]}, just=_minutes_between(r["at"], now) <= 10)
            return {"hands": rows, "games": games, "total": total, "offset": offset, "page": PAGE, "reasons": interest.REASONS, "rule": interest.RULE}
        if name == "open":
            row, out = self.opened(text("id", 32))
            return out
        if user["readonly"]:
            raise QuotaError(g.read_only_message(ctx), 403, code="read-only")
        if name == "save":
            share, handle = data.get("share"), validate_handle(data.get("handle"))
            if type(share) is not bool:
                raise ValueError("share must be true or false")
            before = self.store.settings(uid)
            self.store.save_settings(uid, share, handle)
            return {**self.store.settings(uid), "shared": len(self.store.mine(uid)), "turned_off": before["share"] and not share}
        ctx.bundle = g.bundles.get(uid)
        if name == "share":
            return self.share(uid, ctx.bundle, text("session", 80), text("hand", 80))
        if name == "remove":
            return self.remove(uid, text("id", 32), ctx.bundle)
        if name == "remove-all":
            return self.remove_all(uid, ctx.bundle)
        if name == "mine":
            return {"hands": self.mine(uid, ctx.bundle)}
        if name == "study":
            g.check_storage(ctx, "/api/hands/save")
            return self.study(uid, ctx.bundle, text("id", 32))
        raise ValueError("Unknown operation")

    def admin(self, ctx, name, data):
        if name == "feed":
            return {"enabled": self.store.enabled(), "hands": self.store.admin_rows(), "total": self.store.count()}
        if name == "feed/remove":
            fid = _text(data, "id", 32)
            if self.store.get(fid) is None:
                raise ValueError("Unknown hand")
            self.store.remove(fid)
            return {"ok": True}
        if name == "feed/switch":
            on = data.get("on")
            if type(on) is not bool:
                raise ValueError("on must be true or false")
            self.store.set_enabled(on)
            return {"enabled": self.store.enabled()}
        raise ValueError("Unknown operation")


def _text(data, key, limit):
    v = data.get(key)
    if type(v) is not str or not v or len(v) > limit:
        raise ValueError(f"{key} is needed")
    return v


def _minutes_between(a, b):
    fmt = "%Y-%m-%dT%H:%MZ"
    return (datetime.strptime(b, fmt) - datetime.strptime(a, fmt)).total_seconds() / 60
