"""Tournament records in played.db (migration 10, schemas/played.sql): the saved state of an event between hands (so an unfinished one
survives a restart), the finishing order, the other tables' hands in compact form, the stack graph, and the history numbers, which are
pure functions of the stored rows with a digest, like the session statistics.

Play chips only. Nothing here talks to the engine: it stores and reads what tourneyplay.py gives it.
"""
import hashlib
import json
import re

from . import played, tourney as T

TID = re.compile(r"[0-9a-f]{12}")
STATE_BYTES_WARN = 2_000_000


class StoreError(ValueError):
    pass


def _tid(value):
    if type(value) is not str or not TID.fullmatch(value):
        raise StoreError("Unknown tournament")
    return value


def _json(blob):
    return json.loads(played.unpack(blob))


def _pack(value):
    return played.pack(played.canonical(value))


class Store:
    def __init__(self, history):
        self.db = history

    def _conn(self):
        return self.db.connect()

    def _now(self):
        return self.db._stamp()

    def _write(self, work):
        with self.db.lock:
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

    # ---- writing ----
    def create(self, tid, config, session_id, game, game_name, state):
        """A new event. One unfinished event per kind: the lobby offers Resume or Abandon for it, so starting another is refused."""
        _tid(tid)

        def work(conn):
            held = conn.execute("SELECT id FROM tournaments WHERE status = 'running' AND kind = ?", (config["kind"],)).fetchone()
            if held:
                name = "sit-and-go" if config["kind"] == "sng" else "multi-table event"
                raise StoreError(f"You have an unfinished {name}. Resume it or abandon it first.")
            now = self._now()
            conn.execute("INSERT INTO tournaments (id, kind, game, game_name, structure_json, structure_name, seed, field, started, updated,"
                         " status, session_id, buy_in, practice, steps, state_z, mix_name) VALUES (?,?,?,?,?,?,?,?,?,?, 'running', ?,?,?, 0, ?, ?)",
                         (tid, config["kind"], game, game_name, played.canonical(config["structure"]), config["structure"]["name"], config["seed"],
                          config["field"], now, now, session_id, config["buy_in"], int(bool(config["cards_up"])), _pack(state),
                          (config.get("opponents") or {}).get("name")))
        self._write(work)

    def save(self, tid, state, tournament, step_hands, view):
        """After a step: the state, the other tables' hands of that step, the point on the stack graph."""
        _tid(tid)

        def work(conn):
            hero = tournament.player(tournament.hero)
            conn.execute("UPDATE tournaments SET state_z = ?, updated = ?, steps = ?, hero_place = ?, hero_prize = ? WHERE id = ?",
                         (_pack(state), self._now(), tournament.step, hero["place"], hero["prize"] if hero["place"] else None, tid))
            if step_hands:
                conn.execute("INSERT OR REPLACE INTO tournament_hands (tournament_id, step, hands_z) VALUES (?,?,?)",
                             (tid, tournament.step, _pack(step_hands)))
            hero = view["hero"]
            conn.execute("INSERT OR REPLACE INTO tournament_points (tournament_id, step, level, players_left, hero_stack, average_stack)"
                         " VALUES (?,?,?,?,?,?)", (tid, tournament.step, view["level"], view["players_left"], hero["stack"], view["average_stack"]))
        self._write(work)

    def finish(self, tid, tournament, config, tuned=None):
        """The event is over: the finishing order, the hero's place and prize. `tuned` says which bots the player changed from the seat panel
        ({player id: the setup's name}); the mix the opponents were drawn from is kept with the result."""
        _tid(tid)
        rows = tournament.result()
        for row in rows:
            row["tuned"] = (tuned or {}).get(row["id"])
        hero = tournament.player(tournament.hero)
        payload = {"order": rows, "pool": tournament.pool, "prizes": tournament.prizes, "bps": tournament.bps, "steps": tournament.step,
                   "events": tournament.events[-T.EVENT_LIMIT:], "structure": tournament.structure, "game_name": tournament.game_label,
                   "field": tournament.field, "buy_in": tournament.buy_in, "hero": tournament.hero, "mix": config.get("opponents"),
                   "game_mix": (config.get("rotation") or {}).get("saved")}          # the saved mix the games came from, as it was when the event began

        def work(conn):
            conn.execute("UPDATE tournaments SET status = 'finished', finished = ?, updated = ?, steps = ?, hero_place = ?, hero_prize = ?,"
                         " result_z = ?, state_z = NULL WHERE id = ? AND status = 'running'",
                         (self._now(), self._now(), tournament.step, hero["place"], hero["prize"], _pack(payload), tid))
        self._write(work)
        conn = self._conn()
        try:
            row = conn.execute("SELECT finished, practice FROM tournaments WHERE id = ? AND status = 'finished'", (tid,)).fetchone()
        finally:
            conn.close()
        if row is not None and not row["practice"]:             # an event that counts (not cards-up practice) finished: the site's counters
            from . import activity as activity_module
            self.db.emit("tournaments", activity_module.local_day(row["finished"])[0])

    def abandon(self, tid):
        _tid(tid)

        def work(conn):
            row = conn.execute("SELECT status FROM tournaments WHERE id = ?", (tid,)).fetchone()
            if row is None:
                raise StoreError("Unknown tournament")
            if row["status"] != "running":
                raise StoreError("That tournament is already over")
            conn.execute("UPDATE tournaments SET status = 'abandoned', updated = ?, state_z = NULL WHERE id = ?", (self._now(), tid))
            return {"ok": True, "id": tid}
        return self._write(work)

    def delete(self, tid):
        _tid(tid)

        def work(conn):
            for table in ("tournament_hands", "tournament_points"):
                conn.execute(f"DELETE FROM {table} WHERE tournament_id = ?", (tid,))
            conn.execute("DELETE FROM tournaments WHERE id = ?", (tid,))
        self._write(work)

    # ---- reading ----
    def load(self, tid):
        _tid(tid)
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise StoreError("Unknown tournament")
        out = dict(row)
        out["state"] = _json(row["state_z"]) if row["state_z"] is not None else None
        return out

    def unfinished(self):
        """The unfinished events, at most one per kind: what the lobby offers to resume."""
        conn = self._conn()
        try:
            rows = conn.execute("SELECT id, kind, game_name, structure_name, field, started, updated, steps, practice, state_z FROM tournaments"
                                " WHERE status = 'running' ORDER BY updated DESC").fetchall()
        finally:
            conn.close()
        out, seen = [], set()
        for r in rows:
            if r["kind"] in seen:
                continue
            seen.add(r["kind"])
            state = _json(r["state_z"]) if r["state_z"] is not None else None
            left = None
            hero_out = False
            if state:
                players = state["tournament"]["players"]
                left = sum(1 for p in players if p["alive"])
                hero_out = not players[state["tournament"]["hero"]]["alive"]
            out.append({"game_mix": ((state["config"].get("rotation") or {}).get("saved") if state else None),
                        "id": r["id"], "kind": r["kind"], "game_name": r["game_name"], "structure": r["structure_name"], "field": r["field"],
                        "started": r["started"], "updated": r["updated"], "steps": r["steps"], "players_left": left, "hero_out": hero_out,
                        "practice": bool(r["practice"])})
        return {"unfinished": out}

    def results(self, tid):
        """Everything the results page shows: the finishing order with prizes, the hero's hands, the stack graph, the biggest results and
        the bust-out hand. A pure function of the stored rows."""
        _tid(tid)
        conn = self._conn()
        try:
            row = conn.execute("SELECT * FROM tournaments WHERE id = ?", (tid,)).fetchone()
            if row is None:
                raise StoreError("Unknown tournament")
            hands = [dict(r) for r in conn.execute(
                "SELECT id, session_id, seq, played_at, game, small_blind, big_blind, ante, hero_cards, board, result_chips, result_bb, went_to_showdown,"
                " level, players_left, table_no FROM hands WHERE tournament_id = ? AND status = 'complete' ORDER BY seq", (tid,)).fetchall()]
            points = [dict(r) for r in conn.execute("SELECT step, level, players_left, hero_stack, average_stack FROM tournament_points"
                                                    " WHERE tournament_id = ? ORDER BY step", (tid,)).fetchall()]
            bg = conn.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(hands_z)), 0) FROM tournament_hands WHERE tournament_id = ?", (tid,)).fetchone()
        finally:
            conn.close()
        result = _json(row["result_z"]) if row["result_z"] is not None else None
        out = {"id": tid, "kind": row["kind"], "game_name": row["game_name"], "structure": row["structure_name"], "field": row["field"],
               "status": row["status"], "started": row["started"], "finished": row["finished"], "buy_in": row["buy_in"], "practice": bool(row["practice"]),
               "hero_place": row["hero_place"], "hero_prize": row["hero_prize"], "steps": row["steps"], "seed": row["seed"], "session_id": row["session_id"],
               "order": result["order"] if result else None, "pool": result["pool"] if result else row["buy_in"] * row["field"],
               "mix": result.get("mix") if result else None, "mix_name": row["mix_name"],
               "game_mix": result.get("game_mix") if result else self._running_game_mix(row),
               "by_style": T.style_results(result["order"]) if result else None,
               "prizes": result["prizes"] if result else None, "hands": hands, "points": points,
               "levels": _level_lines(points),
               "biggest": sorted(hands, key=lambda h: -abs(h["result_chips"]))[:5],
               "other_table_hands": {"steps": bg[0], "bytes": bg[1]},
               "events": result["events"] if result else None,
               "note": "Play chips only. Stacks are shown at the start of each of your hands; the other tables' hands are kept in compact form."}
        out["bust_hand"] = hands[-1] if hands and row["status"] == "finished" and row["hero_place"] not in (None, 1) else None
        return out

    @staticmethod
    def _running_game_mix(row):
        """The saved mix a running event plays (its snapshot is in the saved state), or None."""
        if row["state_z"] is None:
            return None
        return ((_json(row["state_z"])["config"].get("rotation")) or {}).get("saved")

    def hands_of_step(self, tid, step):
        """The compact hands dealt at the other tables on one step."""
        _tid(tid)
        conn = self._conn()
        try:
            row = conn.execute("SELECT hands_z FROM tournament_hands WHERE tournament_id = ? AND step = ?", (tid, step)).fetchone()
        finally:
            conn.close()
        return _json(row["hands_z"]) if row else []

    def history(self):
        """Finished events that count (not the cards-up practice ones): count, in the money, average finish, play-chip ROI, by kind, game and
        structure, with a digest of the numbers."""
        conn = self._conn()
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT kind, game_name AS game, structure_name AS structure, mix_name AS mix, field, hero_place, hero_prize, buy_in FROM tournaments"
                " WHERE status = 'finished' AND practice = 0 AND hero_place IS NOT NULL ORDER BY started, id").fetchall()]
            running = conn.execute("SELECT COUNT(*) FROM tournaments WHERE status = 'running'").fetchone()[0]
            practice = conn.execute("SELECT COUNT(*) FROM tournaments WHERE status = 'finished' AND practice = 1").fetchone()[0]
            recent = [dict(r) for r in conn.execute(
                "SELECT id, kind, game, game_name, structure_name, mix_name, field, started, finished, hero_place, hero_prize, buy_in, practice, status,"
                " CASE WHEN game LIKE 'mix-%' THEN result_z END AS result_z FROM tournaments WHERE status IN ('finished', 'abandoned') ORDER BY started DESC, id LIMIT 30").fetchall()]
            for r in recent:                                     # an event played from a saved mix keeps that mix's name and games with it
                blob, game = r.pop("result_z"), r.pop("game")
                r["game_mix"] = _json(blob).get("game_mix") if blob is not None and str(game).startswith("mix-") else None
        finally:
            conn.close()
        stats = T.history_stats(rows)
        digest = hashlib.sha256(played.canonical(stats).encode("utf-8")).hexdigest()
        return {"stats": stats, "digest": digest, "unfinished": running, "practice_finished": practice, "recent": recent,
                "definitions": ["ROI = (prizes - buy-ins) / buy-ins, in play chips. In the money = a place that won a prize.",
                                "Average finish is the mean place; as a share of the field it is (place - 1) / (field - 1).",
                                "Abandoned events and events played with the cards up (practice) are not counted."]}


def _level_lines(points):
    """Where each level began on the stack graph: the step of the first point at each level."""
    seen, out = set(), []
    for p in points:
        if p["level"] not in seen:
            seen.add(p["level"])
            out.append({"level": p["level"], "step": p["step"]})
    return out
