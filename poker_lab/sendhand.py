"""Sending a hand to another account (docs/RANGE_QUIZ_SPEC.md, part 2). Server mode only: local mode has no such routes.

What goes: a COPY of one finished hand the sender played, as the record a viewer would get (the cards of players who did not reach a showdown are not in it), with
the players' names either kept or replaced the way the site feed does it (the sender "Anonymous", every other player a built-in bot), and a message of up to 300
characters. It is a snapshot in site.db. It never carries a journal entry, a between-hands quiz row, a tracker figure or anything else of the sender's account: the
snapshot is built from the hand's record keys alone. Deleting the sender's original hand leaves the copy alone; the sender can take back a copy the recipient has not saved.

Who: the feed shows handles, not account names, so the recipient is named by the exact email of the account. A mistyped, unknown, disabled, blocking or full account all
give the same answer, so the form cannot be used to find out who has an account here. The recipient sees the sender's display name (never an email).

Limits: at most 50 unread copies waiting for one recipient, at most 30 sends per sender per day, a message of at most 300 characters (so is a reply), and a snapshot of at
most MAX_RECORD bytes. A recipient can reply once, save the hand to their own library, delete it, or block the sender. The sender sees "seen" and any reply. The admin sees
counts of sends and receipts per account, never a hand or a message.

User text is plain text from the request to the page (control characters removed); the page puts it in with textContent.
"""
import json
import re
import secrets
import threading
from collections import OrderedDict
from datetime import datetime, timezone

from . import auth, feed, hands, played
from .hands import HandError
from .quota import QuotaError

MESSAGE_MAX = 300
UNREAD_CAP = 50                 # unread copies waiting for one recipient
DAILY_SENDS = 30                # per sender per day
MAX_RECORD = 100_000            # bytes of the record, before it is compressed
LIST_MAX = 100
KEEP = feed.KEEP_RECORD + ("title", "source")
NOT_DELIVERED = ("That hand could not be sent to that address. Check the email of the account. The account may not exist, may not take hands from you, or may have too many "
                 "waiting.")
ID = re.compile(r"[0-9a-f]{16}")


def plain(value, limit, what):
    """User text as plain text: control characters removed (a line break is kept), at most `limit` characters. ValueError saying what is wrong."""
    if type(value) is not str:
        raise ValueError(f"{what} must be text")
    text = "".join(" " if c == "\t" else c for c in value if c in "\n\t" or (ord(c) >= 32 and ord(c) != 127)).strip()
    if len(text) > limit:
        raise ValueError(f"{what} can be at most {limit} characters")
    return text


def stamp(ts):
    """A time as 2026-03-10T12:00Z (to the minute)."""
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%MZ") if ts else None


def _id(data, key="id"):
    value = data.get(key)
    if type(value) is not str or not ID.fullmatch(value):
        raise ValueError("Unknown hand")
    return value


class SendHandService:
    """The rules and the routes of /api/sendhand/*: send, look at the inbox and the sent list, open, save, reply, delete, retract and block."""

    def __init__(self, guard):
        self.g = guard
        self.site = guard.site
        self.cache = OrderedDict()                  # id -> replay (a replay costs a moment); dropped when the copy goes
        self.cache_lock = threading.Lock()
        self.replays = threading.BoundedSemaphore(2)

    # ---- the copy
    def snapshot(self, history, session, hand, hide, name):
        """(record, game, game name, stakes) of one of the sender's own finished hands, ready to store. ValueError (a plain message) when it cannot be sent."""
        try:
            stored, viewable = history.shareable(session, hand)
        except HandError as exc:
            raise ValueError(str(exc).replace("can go on the feed", "be sent")) from None
        meta = stored["played"]
        if viewable.get("variant") not in hands.RECORDED or viewable["variant"] == "concept":
            raise ValueError("Only hands of the built-in games can be sent")
        if hide:
            record = feed.anonymise(viewable, meta["hero"], feed.ANONYMOUS)
        else:
            record = {k: json.loads(json.dumps(viewable[k])) for k in feed.KEEP_RECORD if k in viewable}
        game_name = meta.get("game_name") or record["variant"]
        record["title"] = f"{game_name} hand sent by {name}"[:120]
        record["source"] = "Sent from another account"
        record = {k: v for k, v in hands.normalize(record).items() if k in KEEP}
        if len(json.dumps(record, sort_keys=True)) > MAX_RECORD:
            raise ValueError("That hand is too large to send")
        blinds = record["blinds"]
        stakes = f"{blinds['small']}/{blinds['big']}" + (f" ante {blinds['ante']}" if blinds.get("ante") else "")
        return record, record["variant"], game_name, stakes

    # ---- sending
    def send(self, ctx, data):
        uid, name = ctx.user["id"], ctx.user["name"]
        session, hand = _need(data, "session", 80), _need(data, "hand", 80)
        message = plain(data.get("message", ""), MESSAGE_MAX, "The message")
        hide = data.get("hide_names", True)
        if type(hide) is not bool:
            raise ValueError("hide_names must be true or false")
        try:
            email = auth.clean_email(data.get("email"))
        except auth.AuthError:
            raise ValueError(NOT_DELIVERED) from None
        bundle = ctx.bundle = self.g.bundles.get(uid)
        record, game, game_name, stakes = self.snapshot(bundle.lab.history, session, hand, hide, name)
        target = self.site.user_by_email(email)
        day, now = self.g.site_today().isoformat(), self.g.clock().timestamp()
        sid = secrets.token_hex(8)
        with self.site.tx() as c:
            used = c.execute("SELECT n FROM sent_quota WHERE user_id = ? AND day = ?", (uid, day)).fetchone()
            if used and used["n"] >= DAILY_SENDS:
                raise QuotaError(f"You have sent {DAILY_SENDS} hands today, the most for one day. Try again tomorrow.", 429, code="send-limit")
            if (target is None or target["disabled"] or target["id"] == uid
                    or c.execute("SELECT 1 FROM sent_blocks WHERE recipient_id = ? AND sender_id = ?", (target["id"], uid)).fetchone()
                    or c.execute("SELECT COUNT(*) FROM sent_hands WHERE recipient_id = ? AND seen_at IS NULL AND deleted_at IS NULL", (target["id"],)).fetchone()[0] >= UNREAD_CAP):
                raise ValueError(NOT_DELIVERED)
            c.execute("INSERT INTO sent_hands (id, sender_id, recipient_id, sent_at, game, game_name, stakes, hide_names, message, record_z) VALUES (?,?,?,?,?,?,?,?,?,?)",
                      (sid, uid, target["id"], now, game, game_name, stakes, 1 if hide else 0, message, played.pack(json.dumps(record, sort_keys=True))))
            c.execute("INSERT INTO sent_quota (user_id, day, n) VALUES (?,?,1) ON CONFLICT(user_id, day) DO UPDATE SET n = n + 1", (uid, day))
            c.execute("DELETE FROM sent_quota WHERE day < date(?, '-7 day')", (day,))
            n = c.execute("SELECT n FROM sent_quota WHERE user_id = ? AND day = ?", (uid, day)).fetchone()["n"]
        return {"id": sid, "to": target["name"], "sent_today": n, "left_today": DAILY_SENDS - n}

    # ---- lists
    def counts(self, uid):
        with self.site.conn() as c:
            unread = c.execute("SELECT COUNT(*) FROM sent_hands WHERE recipient_id = ? AND seen_at IS NULL AND deleted_at IS NULL", (uid,)).fetchone()[0]
        return {"unread": unread, "cap": UNREAD_CAP}

    def inbox(self, uid):
        with self.site.conn() as c:
            rows = c.execute("SELECT h.id, h.sent_at, h.game_name, h.stakes, h.message, h.seen_at, h.saved_at, h.reply, h.replied_at, u.name AS sender FROM sent_hands h "
                             "JOIN users u ON u.id = h.sender_id WHERE h.recipient_id = ? AND h.deleted_at IS NULL ORDER BY h.sent_at DESC, h.rowid DESC LIMIT ?",
                             (uid, LIST_MAX)).fetchall()
        items = [{"id": r["id"], "from": r["sender"], "at": stamp(r["sent_at"]), "game_name": r["game_name"], "stakes": r["stakes"], "message": r["message"],
                  "seen": r["seen_at"] is not None, "saved": r["saved_at"] is not None, "replied": r["replied_at"] is not None, "reply": r["reply"]} for r in rows]
        return {"items": items, **self.counts(uid)}

    def sent(self, uid):
        with self.site.conn() as c:
            rows = c.execute("SELECT h.id, h.sent_at, h.game_name, h.stakes, h.message, h.hide_names, h.seen_at, h.saved_at, h.reply, h.replied_at, h.deleted_at, u.name AS recipient "
                             "FROM sent_hands h JOIN users u ON u.id = h.recipient_id WHERE h.sender_id = ? ORDER BY h.sent_at DESC, h.rowid DESC LIMIT ?", (uid, LIST_MAX)).fetchall()
            used = c.execute("SELECT n FROM sent_quota WHERE user_id = ? AND day = ?", (uid, self.g.site_today().isoformat())).fetchone()
        items = [{"id": r["id"], "to": r["recipient"], "at": stamp(r["sent_at"]), "game_name": r["game_name"], "stakes": r["stakes"], "message": r["message"],
                  "hide_names": bool(r["hide_names"]), "seen": r["seen_at"] is not None, "seen_at": stamp(r["seen_at"]), "reply": r["reply"],
                  "removed": r["deleted_at"] is not None, "can_retract": r["saved_at"] is None and r["deleted_at"] is None} for r in rows]
        n = used["n"] if used else 0
        return {"items": items, "left_today": max(0, DAILY_SENDS - n), "daily_limit": DAILY_SENDS, "message_max": MESSAGE_MAX}

    # ---- one copy, for the recipient
    def _mine(self, c, uid, sid):
        row = c.execute("SELECT h.*, u.name AS sender FROM sent_hands h JOIN users u ON u.id = h.sender_id WHERE h.id = ? AND h.recipient_id = ? AND h.deleted_at IS NULL",
                        (sid, uid)).fetchone()
        if row is None:
            raise ValueError("Unknown hand")
        return row

    def open(self, ctx, sid):
        uid = ctx.user["id"]
        with self.site.conn() as c:
            row = self._mine(c, uid, sid)
        out = self._replay(row)
        if row["seen_at"] is None and not ctx.user["readonly"]:         # opening is how the sender comes to see "seen"; a read-only account can look without it
            with self.site.tx() as c:
                c.execute("UPDATE sent_hands SET seen_at = ? WHERE id = ? AND seen_at IS NULL", (self.g.clock().timestamp(), sid))
        return {**out, "sent": {"id": sid, "from": row["sender"], "at": stamp(row["sent_at"]), "message": row["message"], "saved": row["saved_at"] is not None,
                                "reply": row["reply"], "replied": row["replied_at"] is not None, "message_max": MESSAGE_MAX}}

    def _replay(self, row):
        sid = row["id"]
        with self.cache_lock:
            if sid in self.cache:
                self.cache.move_to_end(sid)
                return dict(self.cache[sid])
        record = json.loads(played.unpack(row["record_z"]))
        with self.replays:
            out = hands.replay(record, salt=sid)
        out.update(id=sid, photo=False)
        with self.cache_lock:
            self.cache[sid] = out
            while len(self.cache) > 16:
                self.cache.popitem(last=False)
        return dict(out)

    def _forget(self, *ids):
        with self.cache_lock:
            for sid in ids:
                self.cache.pop(sid, None)

    def save(self, ctx, sid):
        uid = ctx.user["id"]
        with self.site.conn() as c:
            row = self._mine(c, uid, sid)
        if row["saved_at"] is not None:
            raise ValueError("You already saved this hand to your library.")
        bundle = ctx.bundle = self.g.bundles.get(uid)
        self.g.check_storage(ctx, "/api/hands/save")
        record = json.loads(played.unpack(row["record_z"]))
        record["title"] = f"{row['game_name']} hand sent by {row['sender']}"[:120]
        record["source"] = f"Sent by {row['sender']}"[:120]
        saved = bundle.lab.library.save(record)
        with self.site.tx() as c:
            c.execute("UPDATE sent_hands SET saved_at = ? WHERE id = ?", (self.g.clock().timestamp(), sid))
        return {"id": saved, "title": record["title"]}

    def reply(self, ctx, sid, text):
        text = plain(text, MESSAGE_MAX, "The reply")
        if not text:
            raise ValueError("Write a reply first")
        with self.site.tx() as c:
            row = self._mine(c, ctx.user["id"], sid)
            if row["replied_at"] is not None:
                raise ValueError("You have already replied to this hand. One reply is all a copy takes.")
            c.execute("UPDATE sent_hands SET reply = ?, replied_at = ? WHERE id = ?", (text, self.g.clock().timestamp(), sid))
        return {"id": sid, "reply": text}

    def delete(self, ctx, sid):
        with self.site.tx() as c:
            self._mine(c, ctx.user["id"], sid)
            c.execute("UPDATE sent_hands SET deleted_at = ?, record_z = ?, message = '' WHERE id = ?", (self.g.clock().timestamp(), b"", sid))
        self._forget(sid)
        return {"ok": True}

    def block(self, ctx, sid):
        uid = ctx.user["id"]
        now = self.g.clock().timestamp()
        with self.site.tx() as c:
            row = self._mine(c, uid, sid)
            c.execute("INSERT OR IGNORE INTO sent_blocks (id, recipient_id, sender_id, at) VALUES (?,?,?,?)", (secrets.token_hex(8), uid, row["sender_id"], now))
            ids = [r[0] for r in c.execute("SELECT id FROM sent_hands WHERE recipient_id = ? AND sender_id = ? AND deleted_at IS NULL AND saved_at IS NULL", (uid, row["sender_id"]))]
            for one in ids:                                             # what the sender already sent and the person has not saved goes too
                c.execute("UPDATE sent_hands SET deleted_at = ?, record_z = ?, message = '' WHERE id = ?", (now, b"", one))
        self._forget(*ids)
        return {"blocked": row["sender"], "removed": len(ids)}

    def blocks(self, uid):
        with self.site.conn() as c:
            rows = c.execute("SELECT b.id, b.at, u.name FROM sent_blocks b JOIN users u ON u.id = b.sender_id WHERE b.recipient_id = ? ORDER BY b.at DESC", (uid,)).fetchall()
        return {"blocks": [{"id": r["id"], "name": r["name"], "at": stamp(r["at"])} for r in rows]}

    def unblock(self, uid, bid):
        with self.site.tx() as c:
            if c.execute("DELETE FROM sent_blocks WHERE id = ? AND recipient_id = ?", (bid, uid)).rowcount == 0:
                raise ValueError("Unknown block")
        return {"ok": True}

    # ---- one copy, for the sender
    def retract(self, ctx, sid):
        with self.site.tx() as c:
            row = c.execute("SELECT saved_at, deleted_at FROM sent_hands WHERE id = ? AND sender_id = ?", (sid, ctx.user["id"])).fetchone()
            if row is None:
                raise ValueError("Unknown hand")
            if row["saved_at"] is not None:
                raise ValueError("They have already saved that hand to their own library, so it cannot be taken back.")
            c.execute("DELETE FROM sent_hands WHERE id = ?", (sid,))
        self._forget(sid)
        return {"ok": True}

    # ---- the routes
    def route(self, ctx, name, data):
        g, uid = self.g, ctx.user["id"]
        if name == "count":
            return self.counts(uid)
        if name == "inbox":
            return self.inbox(uid)
        if name == "sent":
            return self.sent(uid)
        if name == "blocks":
            return self.blocks(uid)
        if name == "open":
            return self.open(ctx, _id(data))
        if ctx.user["readonly"]:
            raise QuotaError(g.read_only_message(ctx), 403, code="read-only")
        if name == "send":
            return self.send(ctx, data)
        if name == "save":
            return self.save(ctx, _id(data))
        if name == "reply":
            return self.reply(ctx, _id(data), data.get("text"))
        if name == "delete":
            return self.delete(ctx, _id(data))
        if name == "block":
            return self.block(ctx, _id(data))
        if name == "unblock":
            return self.unblock(uid, _id(data))
        if name == "retract":
            return self.retract(ctx, _id(data))
        raise ValueError("Unknown operation")

    def admin(self, ctx, name, data):
        """Counts of hands sent and received per account (never a hand or a message)."""
        if name != "sendhand":
            raise ValueError("Unknown operation")
        with self.site.conn() as c:
            rows = c.execute("SELECT u.email, u.name, (SELECT COUNT(*) FROM sent_hands WHERE sender_id = u.id) AS sent, "
                             "(SELECT COUNT(*) FROM sent_hands WHERE recipient_id = u.id) AS received, "
                             "(SELECT COUNT(*) FROM sent_blocks WHERE recipient_id = u.id) AS blocking FROM users u "
                             "WHERE sent > 0 OR received > 0 OR blocking > 0 ORDER BY sent DESC, received DESC, u.email LIMIT 500").fetchall()
            today = c.execute("SELECT COALESCE(SUM(n), 0) FROM sent_quota WHERE day = ?", (self.g.site_today().isoformat(),)).fetchone()[0]
        return {"accounts": [dict(r) for r in rows], "sent_today": today, "daily_limit": DAILY_SENDS, "unread_cap": UNREAD_CAP}


def _need(data, key, limit):
    v = data.get(key)
    if type(v) is not str or not v or len(v) > limit:
        raise ValueError(f"{key} is needed")
    return v
