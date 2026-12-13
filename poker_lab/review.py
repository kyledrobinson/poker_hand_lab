"""The session review (docs/SESSION_REVIEW_SPEC.md): one page that gathers what is worth looking at after a session, in order, with a link to the hand (and the step in it)
for every item. It gathers and links. It never says whether a play was good or bad: every figure is labelled for what it is, and every "reason" is a fact the stored record shows.

* A review is a pure function of the stored rows: the session's hands, the journal, the quiz rows, the activity table and, for the all-in section, the Decision maths already
  stored for a hand (it is never worked out here: a hand without stored maths is counted and named, not recomputed).
* `session` reviews one session, `today` every session that started on one local calendar day of the server's clock (or of the zone given). Both only read.
* `mark-reviewed` stamps the sessions as reviewed (or clears the stamp), `save-note` writes the free-text `notes` of one session (plain text, as typed). The stamp is the
  `reviewed` column of `sessions` (migration 20); the note is the `notes` column that was always there.
* Private to the account: nothing here is read by the feed, the site's totals or any admin page, and an export leaves the notes out unless the journal is asked for too.
"""
import json
import re
from datetime import datetime

from . import activity as act
from . import hands as hands_module
from . import hud, interest, journal as journal_module, played, readquiz
from .hands import HandError

MAX_NOTE = 4000                   # characters of a session note
POTS = 5                          # the biggest pots listed
MAX_POT_REPLAYS = 120             # hands replayed to settle the biggest pots (the stored actions already narrow it to a handful)
MAX_ALLIN_SCAN = 400              # showdown hands looked at for the all-in section in one review
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
SHARE_LABELS = readquiz.SHARE_LABELS
PART_WORDS = {
    "ahead": ("Share of the possible hands that were ahead of yours", readquiz.SHARE_LABELS),
    "ahead_of": ("Share of the possible hands yours was ahead of", readquiz.SHARE_LABELS),
    "equity": ("Your share of the pot against the hand shown, ties counting half", readquiz.EQUITY_LABELS),
    "type": ("Which kind of hand was ahead of yours most often", None),
}
FORMATS = {"play": "Play tab", "practice": "Hands-tab practice", "design": "Design tab", "import": "Imported hands"}
RULES = {
    "table_time": "Table time is the time from the first hand to the last of each stretch of play, a stretch being hands no more than 10 minutes apart (Play-tab hands only; the first hand starts the clock).",
    "net": "Net is the sum of your result in the session's counted hands (finished hands that were not played with the cards up). Big blinds are each hand's result over that hand's big blind; "
           "a mixed-game rotation is counted in its own unit.",
    "study": "Study time is what the activity tracker kept for that calendar day in Learn, Rules, Solver and the Hands tab (the Study bucket of My HUD). It is shown only when the tracker has some.",
    "pots": "A pot is the chips that were in the middle when the hand ended, in big blinds of that hand; chips of a bet that nobody called are not in it. Won and lost both count.",
    "reasons": "The reasons are the facts that make a hand appear in the worth-studying list (interest.py), in that list's own words. They describe the hand; they do not say how anyone played it.",
    "quiz": "Counted from the between-hands questions you answered or skipped after these hands. A guess is right when it is in the true bucket and close when it is one bucket away.",
    "allin": "Only hands that went to a showdown between two players with one of them all in, and only where Decision maths had already been stored for the hand. The expected share is your share of the "
             "pot against the hand actually held at the moment the last chips went in, as stored (a sample where there are very many boards). Luck is what you received of the pot minus that "
             "share of it, in chips. It says nothing about how the hand was played.",
}


def _cards(meta):
    cards = meta.get("hero_cards") or []
    return cards if isinstance(cards, list) else []


class ReviewService:
    """The reviews of one `played.db`. `clock` returns an aware datetime (the history's by default); `zone` is the calendar the days are cut on (None: the computer's own)."""

    def __init__(self, history, clock=None, zone=None):
        self.history = history
        self.clock = clock or history.clock
        self.zone = zone
        self.activity = act.ActivityService(history, clock=self.clock, zone=zone)

    # ---------- which sessions
    def _day(self, data):
        day = data.get("day")
        if day is None or day == "":
            return act.local_day(self.clock(), self.zone)[0]
        if type(day) is not str or not DAY.fullmatch(day):
            raise HandError("day must be a date like 2026-03-04")
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            raise HandError("day must be a date like 2026-03-04") from None
        return day

    def _on_day(self, day):
        """The sessions that started on local calendar day `day`, oldest first."""
        found = [i for i in self.history.sessions() if act.local_day(i["started"], self.zone)[0] == day]
        return sorted(found, key=lambda i: (i["started"], i["id"]))

    def _one(self, data):
        sid = self.history._sid(data.get("session"))
        return [self.history.session_info(sid)]

    # ---------- reading
    def review(self, infos, scope, day):
        ids = [i["id"] for i in infos]
        conn = self.history.connect(create=False)
        if conn is None or not infos:
            if conn is not None:
                conn.close()                # a day with no sessions: the file was opened and must not stay open (Windows cannot then move or delete it)
            return {"scope": scope, "day": day, "empty": True, "sessions": [], "header": None, "marked": [], "mistakes": [], "pots": [], "quiz": None, "allin": None,
                    "allin_left_out": None, "reviewed": False, "rules": RULES}
        try:
            marks = ",".join("?" * len(ids))
            rows = conn.execute("SELECT id, session_id, seq, played_at, source, game, small_blind, big_blind, players, opponent_profile, result_chips, result_bb, went_to_showdown,"
                                " cards_up, status, tournament_id, rotation_id, rotation_name, meta_json FROM hands WHERE session_id IN (" + marks + ")"
                                " ORDER BY played_at, session_id, seq", ids).fetchall()
            notes = {r["id"]: r["notes"] for r in conn.execute("SELECT id, notes FROM sessions WHERE id IN (" + marks + ")", ids)}
            uppers = {r["hand_id"]: r["upper"] for r in conn.execute(
                "SELECT a.hand_id, MAX(a.pot_before + a.amount) AS upper FROM actions a JOIN hands h ON h.id = a.hand_id WHERE h.session_id IN (" + marks + ")"
                " AND h.cards_up = 0 AND h.status = 'complete' GROUP BY a.hand_id", ids)}
            entries = conn.execute("SELECT j.id, j.hand_id, j.kind, j.step, j.step_street, j.step_label, j.body, j.tags_json, j.created FROM journal j JOIN hands h ON h.id = j.hand_id"
                                   " WHERE h.session_id IN (" + marks + ") ORDER BY h.played_at, h.session_id, h.seq, COALESCE(j.step, -1), j.created, j.rowid", ids).fetchall()
            quiz = conn.execute("SELECT q.id, q.hand_id, q.kind, q.street, q.choice_json, q.truth_json, q.grade FROM read_quiz q JOIN hands h ON h.id = q.hand_id"
                                " WHERE h.session_id IN (" + marks + ") ORDER BY h.played_at, h.session_id, h.seq, q.answered, q.rowid", ids).fetchall()
        finally:
            conn.close()
        where = {}
        for r in rows:
            meta = json.loads(r["meta_json"])
            where[r["id"]] = {"session": r["session_id"], "hand": r["id"], "n": r["seq"], "time": r["played_at"], "game": r["game"],
                              "game_name": meta.get("game_name", r["game"]), "hero_cards": _cards(meta)}
        counted = [r for r in rows if not r["cards_up"] and r["status"] == "complete"]
        marked, mistakes = [], []
        for e in entries:
            item = {**where[e["hand_id"]], "id": e["id"], "kind": e["kind"], "kind_name": journal_module.KIND_NAMES.get(e["kind"], e["kind"]), "step": e["step"],
                    "street": e["step_street"], "label": e["step_label"], "text": e["body"], "tags": json.loads(e["tags_json"]), "written": e["created"]}
            (marked if e["kind"] == "spider" else mistakes).append(item)
        allin, left_out = self._allin(counted, where)
        reviewed = all(i.get("reviewed") for i in infos)
        return {"scope": scope, "day": day, "empty": False, "header": self._header(infos, rows, counted, day),
                "marked": marked, "mistakes": mistakes, "pots": self._pots(counted, uppers, where), "quiz": self._quiz(quiz, where),
                "allin": allin, "allin_left_out": left_out,
                "sessions": [{"id": i["id"], "started": i["started"], "hands": i["hands"], "reviewed": i.get("reviewed"), "note": notes.get(i["id"], "")} for i in infos],
                "reviewed": reviewed, "rules": RULES}

    def _header(self, infos, rows, counted, day):
        games, tables = [], []
        for r in rows:
            name = json.loads(r["meta_json"]).get("game_name", r["game"])
            if r["rotation_name"] and r["rotation_name"] not in games:
                games.append(r["rotation_name"])
            elif not r["rotation_id"] and name not in games:
                games.append(name)
        for i in infos:
            mine = [r for r in rows if r["session_id"] == i["id"]]
            first = mine[0]
            if first["tournament_id"]:
                kind = "Tournament"
            elif first["rotation_id"]:
                kind = "Mixed-game rotation"
            elif first["source"] == "play":
                kind = "Cash table"
            else:
                kind = FORMATS.get(first["source"], first["source"])
            seats = max(r["players"] for r in mine)
            line = f"{kind}, {'heads-up' if seats == 2 else f'{seats} players'}"
            if i["opponent"] and first["source"] != "import":
                line += f", against {i['opponent']}"
            if line not in tables:
                tables.append(line)
        table = hud.pace_of([[r["played_at"] for r in counted if r["session_id"] == i["id"]] for i in infos])
        net_chips = sum(i["net_chips"] for i in infos)
        net_bb = round(sum(i["net_bb"] for i in infos), 1)
        study_day = day or act.local_day(infos[0]["started"], self.zone)[0]
        seconds = [r["seconds"] for r in self.activity.rows(study_day, study_day) if act.bucket_of(r["area"], r["tool"]) == "study"]
        started = min(i["started"] for i in infos)
        return {"games": games, "tables": tables, "sessions": len(infos), "started": started, "last": max(i["last"] for i in infos), "hands": sum(i["hands"] for i in infos),
                "counted": len(counted), "unfinished": sum(i["unfinished"] for i in infos), "cards_up": sum(i["cards_up"] for i in infos),
                "table_seconds": table["table_seconds"], "net_chips": net_chips, "net_bb": net_bb, "mixed_units": any(i.get("unit") for i in infos),
                "unit": next((i["unit"] for i in infos if i.get("unit")), None),
                "study": {"day": study_day, "seconds": sum(seconds)} if sum(seconds) else None}

    # ---------- the biggest pots
    def _replay(self, sid, hid):
        stored = self.history.load(sid, hid)
        record = {k: v for k, v in stored.items() if k != "played"}
        out = hands_module.replay(record, with_equity=False)
        last = max((i for i, f in enumerate(out["frames"]) if f.get("decision")), default=0)
        return stored, record, out, last

    def _pots(self, counted, uppers, where):
        """The five biggest pots by size in big blinds. The stored actions give each hand an upper bound (its largest pot-before plus the chips of an action), so hands are replayed
        for the settled pot from the largest bound down, and only until the fifth settled pot is at least as big as the next bound: the ranking is exact, with a handful of replays."""
        cand = sorted(((uppers.get(r["id"], 0) / max(1, r["big_blind"]), r) for r in counted), key=lambda c: (-c[0], c[1]["played_at"], c[1]["id"]))
        found = []
        for upper, r in cand[:MAX_POT_REPLAYS]:
            if len(found) >= POTS and upper < sorted((f["pot_bb"] for f in found), reverse=True)[POTS - 1]:
                break
            try:
                stored, record, out, last = self._replay(r["session_id"], r["id"])
            except HandError:
                continue
            pot = (out["summary"] or {}).get("pot")
            if pot is None:
                continue
            found.append({**where[r["id"]], "step": last, "pot": pot, "pot_bb": round(pot / max(1, r["big_blind"]), 1), "net_chips": r["result_chips"], "net_bb": r["result_bb"],
                          "result": "won" if r["result_chips"] > 0 else "lost" if r["result_chips"] < 0 else "even", "showdown": bool(r["went_to_showdown"]),
                          "_big": r["big_blind"]})
        found.sort(key=lambda f: (-f["pot_bb"], f["time"], f["hand"]))
        out = []
        for f in found[:POTS]:
            f["reasons"], f["listed"] = self._reasons(f["session"], f["hand"])
            f.pop("_big")
            out.append(f)
        return out

    def _reasons(self, sid, hid):
        """The worth-studying reasons of a hand, in interest.py's own words (a hand the replay cannot read has none)."""
        try:
            stored = self.history.load(sid, hid)
            record = self.history.viewable(sid, hid)
            event = stored["played"].get("tournament") or None
            if event and event.get("practice"):
                event = None
            evaluation = played.evaluation(self.history, sid, hid)
            result = interest.score(record, event, evaluation["summary"] if evaluation else None)
            return [r["text"] for r in result["reasons"]], bool(result["listed"])
        except Exception:
            return [], False

    # ---------- the quiz
    def _quiz(self, rows, where):
        if not rows:
            return None
        out = {"answered": 0, "right": 0, "close": 0, "missed": 0, "skipped": 0, "misses": []}
        for r in rows:
            grade = r["grade"]
            if grade == "counted":                                  # a range pick (kind 5) has no right or wrong to review
                continue
            if grade == "skipped":
                out["skipped"] += 1
                continue
            out["answered"] += 1
            out["missed" if grade == "wrong" else grade] += 1
            if grade != "wrong":
                continue
            choice, truth = json.loads(r["choice_json"]), json.loads(r["truth_json"])
            parts = []
            for c, part in zip(choice, truth):
                words, labels = PART_WORDS.get(part.get("what"), ("A question about the hand", None))
                if part.get("what") == "type":
                    parts.append({"question": words, "given": None, "true": part.get("type"), "value": None, "grade": "wrong"})
                    continue
                parts.append({"question": words, "given": labels[c] if labels and 0 <= c < len(labels) else None, "true": labels[part["bucket"]] if labels else None,
                              "value": part.get("value"), "grade": readquiz._part_grade(part, c)})
            out["misses"].append({**where[r["hand_id"]], "kind": r["kind"], "kind_name": readquiz.KIND_NAMES.get(r["kind"], ""), "street": r["street"],
                                  "step": self._street_step(where[r["hand_id"]], r["street"]), "parts": parts})
        return out

    def _street_step(self, at, street):
        """The frame of the replay where the question's street begins (None when it cannot be found)."""
        try:
            frames = self._replay(at["session"], at["hand"])[2]["frames"]
        except HandError:
            return None
        return next((i for i, f in enumerate(frames) if str(f.get("street", "")).lower() == street), None)

    # ---------- all-ins against expectation
    def _allin(self, counted, where):
        """(section or None, what was left out). Built only from Decision maths that is already stored: nothing is worked out here."""
        shown = [r for r in counted if r["went_to_showdown"]]
        items, unworked, unknown = [], 0, 0
        for r in shown[:MAX_ALLIN_SCAN]:
            try:
                stored, record, out, last = self._replay(r["session_id"], r["id"])
            except HandError:
                continue
            summary = out["summary"]
            frame = out["frames"][last]
            if not summary or not summary["showdown"] or not frame.get("decision"):
                continue
            live = [p for p in frame["players"] if not p["folded"]]
            hero = stored["played"]["hero"]
            if len(live) != 2 or not any(p["allin"] for p in live) or hero not in [p["name"] for p in live]:
                continue
            evaluation = played.evaluation(self.history, r["session_id"], r["id"])
            if evaluation is None:
                unworked += 1
                continue
            actor = record["players"][frame["actor"]]["name"]
            row = next((d for d in evaluation["extract"]["decisions"] if d["frame"] == last and d["player"] == actor), None)
            if row is None or row["equity"] is None or row["basis"] != "known":
                unknown += 1
                continue
            share = row["equity"] if actor == hero else 100 - row["equity"]
            start = next(p["stack"] for p in record["players"] if p["name"] == hero)
            put_in = start - next(p["stack"] for p in frame["players"] if p["name"] == hero)
            pot = summary["pot"]
            received = summary["payoffs"][hero] + put_in
            expected = share / 100 * pot
            other = next(p for p in record["players"] if p["name"] != hero and p["name"] in [q["name"] for q in live])
            items.append({**where[r["id"]], "step": last, "pot": pot, "pot_bb": round(pot / max(1, r["big_blind"]), 1), "share_pct": round(share, 1), "expected_chips": round(expected, 1),
                          "received_chips": round(received, 1), "luck_chips": round(received - expected, 1), "opponent_cards": other["cards"],
                          "result": "won" if summary["payoffs"][hero] > 0 else "lost" if summary["payoffs"][hero] < 0 else "split"})
        left_out = {"without_stored_maths": unworked, "without_known_cards": unknown, "scanned_all": len(shown) <= MAX_ALLIN_SCAN}
        if not items:
            return None, left_out if (unworked or unknown) else None
        return {"count": len(items), "total_chips": round(sum(i["luck_chips"] for i in items), 1), "items": items}, left_out

    # ---------- writing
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

    def mark_reviewed(self, data):
        on = data.get("reviewed", True)
        if type(on) is not bool:
            raise HandError("reviewed must be true or false")
        if data.get("session") not in (None, ""):
            ids = [i["id"] for i in self._one(data)]
        else:
            day = self._day(data)
            ids = [i["id"] for i in self._on_day(day)]
            if not ids:
                raise HandError("No session started on that day")
        stamp = self.history._stamp() if on else None

        def work(conn):
            for sid in ids:
                conn.execute("UPDATE sessions SET reviewed = ? WHERE id = ?", (stamp, sid))
            return {"reviewed": stamp, "sessions": ids}
        return self._write(work)

    def save_note(self, data):
        sid = self.history._sid(data.get("session"))
        note = data.get("note")
        if type(note) is not str:
            raise HandError("note must be text")
        if len(note) > MAX_NOTE:
            raise HandError(f"A session note can be up to {MAX_NOTE:,} characters; this one has {len(note):,}")

        def work(conn):
            if conn.execute("UPDATE sessions SET notes = ? WHERE id = ?", (note, sid)).rowcount != 1:
                raise HandError("Unknown session")
            return {"session": sid, "note": note}
        return self._write(work)

    def handle(self, path, data):
        name = path[len("/api/review/"):]
        if type(data) is not dict:
            raise HandError("A JSON object is needed")
        if name == "session":
            return self.review(self._one(data), "session", None)
        if name == "today":
            day = self._day(data)
            return self.review(self._on_day(day), "today", day)
        if name == "mark-reviewed":
            return self.mark_reviewed(data)
        if name == "save-note":
            return self.save_note(data)
        raise ValueError("Unknown operation")
