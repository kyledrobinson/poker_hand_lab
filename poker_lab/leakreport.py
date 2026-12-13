"""Where I lose (docs/LEAK_REPORT_SPEC.md): one page that reads the hands the person played here or imported and shows where the chips went.

Everything in it is a count or a sum taken from the stored hand records, or a number labelled as coming from the site's own calculator (the all-in equity). It never says
how anyone should play and never calls a situation good or bad: a situation is a plain definition computed from the recorded actions, and the rows are sorted by their net result.

* The hands are read through `players.collect` (the one place that decides which hands count, which seat is whose and what a seat's position was), so the numbers agree with the
  Players page. The situations are worked out from the same `actions` rows the other statistics use.
* A report is a pure function of the stored rows and the filters. It is cached against a change counter of the hand store (see `LeakReportService.counter`), so the same request is
  answered from memory until a hand, a journal entry, a quiz answer or a drill answer changes.
* The all-in equities are worked out by the site's calculator (`cardsup.equity_block`) a few at a time, on request, and kept in memory: a report shows the ones worked out so far
  and says how many are still waiting.
* Private to the account: it reads only this account's `played.db`. Nothing here is read by the feed, the site's totals or any admin page.
"""
import json
import os
import threading
import time
from collections import OrderedDict
from datetime import timedelta, timezone

from . import played as played_module
from . import players as players_module
from .hands import HandError

AGGRESSIVE = played_module.AGGRESSIVE
POSTFLOP = played_module.POSTFLOP
STREET_ORDER = ("Preflop", "Flop", "Turn", "River")
POSITION_ORDER = ("UTG", "UTG1", "UTG2", "MP", "HJ", "CO", "BTN", "SB/BTN", "SB", "BB")
BOARD_STREETS = {0: "Preflop", 3: "Flop", 4: "Turn", 5: "River"}

THIN_CELL = 200                   # under this many hands a position or street row carries the small-sample warning
NO_RATE_BELOW = 50                # under this many hands a row shows no bb per 100 hands
SHORT_STACK_BB = 15               # "short-stacked": the hand started with fewer big blinds than this
TOP = 10                          # the biggest single losses and wins listed
LIST_MAX = 100                    # hands linked from one situation row
CHANGE_DAYS = 30                  # "What changed" compares this many days with the same number before
CHANGE_MIN = 30                   # hands needed in a situation in both periods before the comparison is shown
CHANGE_ROWS = 3                   # the largest loss situations compared
EQUITY_BATCH = 40                 # all-in equities worked out by one request at most
EQUITY_SECONDS = 4.0              # and no longer than this
EQUITY_KEEP = 20000               # worked-out equities kept in memory
CACHE_KEEP = 8                    # reports kept in memory
STAMP = "%Y-%m-%dT%H:%M:%SZ"

TITLE = "Where I lose"
STANDING_NOTE = ("Small samples swing a lot, and a situation that loses chips can still be played well. These are counts and sums from your hand records, "
                 "not a verdict on how anything was played. A hand can be in more than one situation, so the rows do not add up to the total.")
UNIT_NOTE = ("Big blinds are each hand's result divided by that hand's own big blind (tournament hands use the blinds of their level). Chips are in each hand's own unit "
             "(cents for cash hands imported in money), so chip totals from different stakes are not like for like.")
SAMPLE_NOTE = (f"Under {THIN_CELL} hands in a row the figures are marked as a small sample, and under {NO_RATE_BELOW} hands no big blinds per 100 hands is shown.")
SORT_NOTE = "Rows are sorted by net result, the most negative first. The hands behind a row are listed smallest result first."

SITUATIONS = [
    ("call_raise_fold_flop", "Called a raise pre-flop, then folded on the flop",
     "You called a pre-flop raise and then folded when it was your turn on the flop."),
    ("three_streets_lost", "Called on the flop, turn and river, then lost at showdown",
     "You called a bet on each of the flop, the turn and the river, the hand went to showdown and you lost chips."),
    ("raised_folded_reraise", "Raised, then folded to a re-raise",
     "You bet or raised, an opponent raised again on the same street, and you then folded on that street."),
    ("bb_folded_single_raise", "Folded the big blind to a single raise",
     "You were in the big blind, exactly one player had raised before it was your turn, and you folded."),
    ("river_call_won", "Went to showdown after calling a river bet: won",
     "You called a bet on the river, the hand went to showdown and you won chips."),
    ("river_call_lost", "Went to showdown after calling a river bet: lost",
     "You called a bet on the river, the hand went to showdown and you lost chips."),
    ("river_call_even", "Went to showdown after calling a river bet: broke even",
     "You called a bet on the river, the hand went to showdown and your result was zero."),
    ("allin_pre_won", "All in pre-flop: won",
     "Your last chips went in before the flop (you took no later action) and you won chips."),
    ("allin_pre_lost", "All in pre-flop: lost",
     "Your last chips went in before the flop (you took no later action) and you lost chips."),
    ("allin_pre_even", "All in pre-flop: broke even",
     "Your last chips went in before the flop (you took no later action) and your result was zero."),
    ("short_stack", f"Short-stacked, under {SHORT_STACK_BB} big blinds",
     f"You started the hand with fewer than {SHORT_STACK_BB} big blinds."),
    ("against_leader", "Against the chip leader of the table, in tournaments",
     "A tournament hand where one other player started with more chips than everyone else at the table and that player and you both put chips in "
     "(a call, bet, raise or all-in; the forced blinds and antes do not count)."),
]
EVEN_ROWS = {"river_call_even", "allin_pre_even"}                 # shown only when there is such a hand
TITLES = {key: title for key, title, _ in SITUATIONS}

SCOPE_NOTES = {
    "position": "Your seat for the hand: the position the hand record gives you (heads-up the two seats are SB/BTN and BB).",
    "street": "The last street you were still in: the street you folded on, or else the last street the board reached (the river when the board was complete).",
    "journal": "Your own marks (Spider sense) and pinned Unforgettable mistakes, grouped by the tags you gave them; the result is the sum over the hands that carry them, each hand once.",
}


class LeakReportError(HandError):
    pass


# ---------- what the page sends ----------
def check_filters(data):
    """The filters of one report: game, date range, source (played, imported, or both) and unit (bb: hands that have blinds; chips: every hand)."""
    data = data if isinstance(data, dict) else {}
    base = players_module.check_filters({"game": data.get("game"), "date_from": data.get("date_from"), "date_to": data.get("date_to")})
    source = data.get("source") or ""
    if source not in ("", "both", "played", "imported"):
        raise LeakReportError("source must be played, imported or both")
    unit = data.get("unit") or "bb"
    if unit not in ("bb", "chips"):
        raise LeakReportError("unit must be bb or chips")
    if base["date_from"] and base["date_to"] and base["date_from"] > base["date_to"]:
        raise LeakReportError("The first date is after the last one")
    return {"game": base["game"] or "", "date_from": base["date_from"] or "", "date_to": base["date_to"] or "",
            "source": "" if source in ("", "both") else source, "unit": unit}


# ---------- reading one hand ----------
def _street_reached(row, mine, board_len, board_game):
    """The last street the person was still in (a fold counts for the street it happened on)."""
    for a in mine:
        if a["action"] == "fold":
            return a["street"]
    if board_game:
        return BOARD_STREETS.get(board_len, "River" if board_len > 5 else "Flop")
    return mine[-1]["street"] if mine else "Preflop"


def _voluntary(a):
    return a["action"] in ("call", "bet", "raise", "all-in") and a["amount"] > 0


def situations_of(row, acts, others_started, board_game):
    """The ids of the situations (SITUATIONS) one hand is in, from the hero's seat and the recorded actions (`acts`, in order). Pure."""
    seat = row["seat"]
    found = []
    mine = [a for a in acts if a["seat"] == seat]
    result = row["result_chips"]
    went = bool(row["went_to_showdown"])
    # pre-flop: a call of a raise, then a fold on the flop; the big blind folding to a single raise
    raises, called_raise, first_pre = 0, False, True
    bb_fold_single = False
    for a in acts:
        if a["street"] != "Preflop":
            break
        if a["seat"] == seat:
            if first_pre and row["position"] == "BB" and a["action"] == "fold" and raises == 1:
                bb_fold_single = True
            first_pre = False
            if a["action"] == "call" and raises >= 1:
                called_raise = True
        if a["action"] in AGGRESSIVE:
            raises += 1
    if called_raise and any(a["street"] == "Flop" and a["action"] == "fold" for a in mine):
        found.append("call_raise_fold_flop")
    if bb_fold_single:
        found.append("bb_folded_single_raise")
    # called on each of the three streets, and lost at showdown
    if went and result < 0 and all(any(a["street"] == s and a["action"] == "call" for a in mine) for s in POSTFLOP):
        found.append("three_streets_lost")
    # raised, an opponent raised again on the same street, then folded
    street, raised, reraised = None, False, False
    for a in acts:
        if a["street"] != street:
            street, raised, reraised = a["street"], False, False
        if a["seat"] == seat:
            if a["action"] in AGGRESSIVE:
                raised, reraised = True, False
            elif a["action"] == "fold" and raised and reraised:
                found.append("raised_folded_reraise")
                break
        elif a["action"] in AGGRESSIVE and raised:
            reraised = True
    # went to showdown after calling a river bet
    if went and any(a["street"] == "River" and a["action"] == "call" for a in mine):
        found.append("river_call_won" if result > 0 else "river_call_lost" if result < 0 else "river_call_even")
    # all in before the flop: the last chips went in pre-flop and there is no later action of the person's
    if row["all_in"] and any(a["street"] == "Preflop" and a["action"] != "fold" for a in mine) and not any(a["street"] != "Preflop" for a in mine):
        found.append("allin_pre_won" if result > 0 else "allin_pre_lost" if result < 0 else "allin_pre_even")
    big = row["big_blind"]
    if big > 0 and row["started_chips"] < SHORT_STACK_BB * big:
        found.append("short_stack")
    if row["tournament"] and others_started:
        top = max(others_started.values())
        everyone = sorted(list(others_started.values()) + [row["started_chips"]], reverse=True)
        if top > row["started_chips"] and everyone[0] > everyone[1]:
            leader = next(s for s, c in others_started.items() if c == top)
            if any(_voluntary(a) for a in mine) and any(a["seat"] == leader and _voluntary(a) for a in acts):
                found.append("against_leader")
    return found


# ---------- the report ----------
class LeakReportService:
    """/api/leakreport/*: the report of one `played.db`, cached against its change counter."""

    def __init__(self, history, players=None):
        self.history = history
        self.players = players                                       # the player service, asked to read hands that are not read yet
        self.lock = threading.RLock()
        self.cache = OrderedDict()
        self.equities = {}                                           # hand id -> {"pct": hero share in percent or None, "samples": n, "exact": bool}
        self.computed = 0                                            # how many reports were worked out (not answered from the cache)

    # ---- the change counter
    def counter(self, conn=None):
        """What changes whenever the hand store, the journal or the quiz and drill answers do: row counts, largest ids and sums of the columns a report reads in the tables it reads.
        No file's size or modification time is used (a write-ahead log's time moves on every checkpoint, which made a second identical request miss the cache). Two requests
        with the same counter get the same report."""
        own = conn is None
        conn = conn or self.history.connect(create=False)
        if conn is None:
            return ()
        try:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            parts = []
            for table, extra in (("hands", "COALESCE(MAX(rowid), 0), COALESCE(SUM(rowid), 0), COALESCE(SUM(result_chips), 0), COALESCE(SUM(went_to_showdown), 0), COALESCE(SUM(status = 'complete'), 0)"),
                                 ("hand_players", "COUNT(DISTINCT hand_id), COALESCE(SUM(is_hero), 0)"), ("players", "COALESCE(MAX(id), 0), COALESCE(SUM(id), 0)"),
                                 ("player_merges", "COALESCE(MAX(id), 0)"), ("journal", "COALESCE(MAX(edited), '')"),
                                 ("read_quiz", "COALESCE(MAX(answered), '')"), ("drill_answers", "COALESCE(MAX(rowid), 0)")):
                if table in names:
                    parts += list(conn.execute(f"SELECT COUNT(*), {extra} FROM {table}").fetchone())
            return tuple(parts)
        finally:
            if own:
                conn.close()

    # ---- requests
    def handle(self, path, data):
        name = path[len("/api/leakreport/"):] if path.startswith("/api/leakreport/") else path
        if type(data) is not dict:
            raise LeakReportError("A JSON object is needed")
        if name == "report":
            return self.report(data)
        if name == "equity":
            return self.work_out_equities(data)
        raise ValueError("Unknown operation")

    def report(self, data):
        flt = check_filters(data)
        return self._entry(flt)[0]

    def _entry(self, flt):
        """(report, private extras) for the filters, from the cache when nothing changed."""
        with self.lock:
            conn = self.history.connect(create=False)
            if conn is None:
                return self._empty(flt), {"pending": []}
            try:
                key = (self.counter(conn), json.dumps(flt, sort_keys=True), len(self.equities))
                if key in self.cache:
                    self.cache.move_to_end(key)
                    return self.cache[key]
                if self.players is not None:
                    try:
                        self.players.start()
                    except Exception:
                        pass
                entry = self._build(conn, flt)
            finally:
                conn.close()
            self.computed += 1
            self.cache[key] = entry
            while len(self.cache) > CACHE_KEEP:
                self.cache.popitem(last=False)
            return entry

    def _empty(self, flt):
        return {"title": TITLE, "filters": flt, "empty": True, "hands": 0, "groups": [], "biggest": {"losses": [], "wins": []}, "journal": None, "drills": [], "changed": None,
                "left_out": {"no_hero": 0, "no_blinds": 0}, "equity": {"candidates": 0, "have": 0, "pending": 0}, "games": [], "notes": self._notes()}

    @staticmethod
    def _notes():
        return {"standing": STANDING_NOTE, "units": UNIT_NOTE, "sample": SAMPLE_NOTE, "sort": SORT_NOTE, "scopes": SCOPE_NOTES,
                "cards_up": "Hands played with the cards up (study) are never counted."}

    # ---- working out the report
    def _build(self, conn, flt):
        if not players_module.has_tables(conn):
            return self._empty(flt), {"pending": []}
        bb_mode = flt["unit"] == "bb"
        collected, acts = players_module.collect(conn, players_module.check_filters({"game": flt["game"], "date_from": flt["date_from"], "date_to": flt["date_to"]}),
                                                 player_ids=players_module.hero_ids(conn))
        rows = [r for r in collected if r["is_hero"]]
        if flt["source"]:
            rows = [r for r in rows if (r["kind"] == "import") == (flt["source"] == "imported")]
        no_blinds = 0
        if bb_mode:
            kept = [r for r in rows if r["big_blind"] > 0]
            no_blinds = len(rows) - len(kept)
            rows = kept
        extra = {r["id"]: r for r in conn.execute("SELECT id, hero_cards, board FROM hands WHERE status = 'complete' AND cards_up = 0")}
        started = self._table_stacks(conn, [r["hand_id"] for r in rows if r["tournament"]])
        names = {}
        hands = []
        for r in rows:
            hid = r["hand_id"]
            a = acts.get(hid, [])
            board_game = played_module._board_game(r["game"])
            mine = [x for x in a if x["seat"] == r["seat"]]
            board = extra[hid]["board"] if hid in extra else ""
            others = {s: c for s, c in started.get(hid, {}).items() if s != r["seat"]}
            names.setdefault(r["game"], played_module._game_name(r["game"]))
            hands.append({"row": r, "street": _street_reached(r, mine, len(board) // 2, board_game),
                          "situations": situations_of(r, a, others, board_game), "cards": extra[hid]["hero_cards"] if hid in extra else ""})
        pending = self._equity_candidates(conn, hands, acts)
        have = sum(1 for hid in (p[0] for p in pending) if hid in self.equities)
        value = (lambda h: h["row"]["result_bb"]) if bb_mode else (lambda h: h["row"]["result_chips"])
        report = {"title": TITLE, "filters": flt, "empty": not hands, "hands": len(hands), "games": sorted(({"game": g, "name": n} for g, n in names.items()), key=lambda d: d["name"]),
                  "left_out": {"no_hero": self._without_hero(conn, flt), "no_blinds": no_blinds},
                  "groups": self._groups(hands, names, bb_mode), "biggest": self._biggest(hands, value, bb_mode),
                  "journal": self._journal(conn, hands, bb_mode), "drills": self._drills(),
                  "changed": self._changed(hands, bb_mode), "notes": self._notes(),
                  "equity": {"candidates": len(pending), "have": have, "pending": len(pending) - have}}
        return report, {"pending": pending}

    @staticmethod
    def _table_stacks(conn, ids):
        """{hand id: {seat: chips at the start of the hand}} for the tournament hands (who the table's chip leader was)."""
        out = {}
        for part in players_module._chunks(ids, 400):
            for r in conn.execute("SELECT hand_id, seat, started_chips FROM hand_players WHERE hand_id IN (%s)" % ",".join("?" * len(part)), part):
                out.setdefault(r["hand_id"], {})[r["seat"]] = r["started_chips"]
        return out

    @staticmethod
    def _without_hero(conn, flt):
        """Finished hands that fit the date, game and source filters but have no seat of the person's (the hand record does not say which seat was theirs, or it is not read yet)."""
        where, args = ["h.status = 'complete'", "h.cards_up = 0", "NOT EXISTS (SELECT 1 FROM hand_players p WHERE p.hand_id = h.id AND p.is_hero = 1)"], []
        if flt["game"]:
            where.append("h.game = ?"); args.append(flt["game"])
        if flt["date_from"]:
            where.append("substr(h.played_at, 1, 10) >= ?"); args.append(flt["date_from"])
        if flt["date_to"]:
            where.append("substr(h.played_at, 1, 10) <= ?"); args.append(flt["date_to"])
        if flt["source"]:
            where.append("h.source " + ("=" if flt["source"] == "imported" else "!=") + " 'import'")
        return conn.execute("SELECT COUNT(*) FROM hands h WHERE " + " AND ".join(where), args).fetchone()[0]

    # ---- tables
    @staticmethod
    def _cell(label, items, bb_mode):
        n = len(items)
        chips = sum(h["row"]["result_chips"] for h in items)
        bb = round(sum(h["row"]["result_bb"] for h in items), 2) if bb_mode else None
        return {"label": label, "hands": n, "net_chips": chips, "net_bb": bb,
                "bb_per_100": round(bb * 100 / n, 1) if bb_mode and n >= NO_RATE_BELOW else None,
                "small_sample": n < THIN_CELL, "no_rate": n < NO_RATE_BELOW or not bb_mode}

    @staticmethod
    def _ref(h, bb_mode):
        r = h["row"]
        return {"session": r["session_id"], "hand": r["hand_id"], "n": r["seq"], "time": r["played_at"], "game": r["game"], "game_name": played_module._game_name(r["game"]),
                "position": r["position"], "cards": h["cards"], "chips": r["result_chips"], "bb": round(r["result_bb"], 2) if bb_mode else None, "stakes": r["stakes"],
                "tournament": bool(r["tournament"]), "imported": r["kind"] == "import"}

    def _situation_rows(self, hands, bb_mode):
        by = {key: [] for key, _, _ in SITUATIONS}
        for h in hands:
            for s in h["situations"]:
                by[s].append(h)
        out = []
        for key, title, definition in SITUATIONS:
            items = by[key]
            if key in EVEN_ROWS and not items:
                continue
            net_chips = sum(h["row"]["result_chips"] for h in items)
            net_bb = round(sum(h["row"]["result_bb"] for h in items), 2) if bb_mode else None
            ordered = sorted(items, key=(lambda h: (h["row"]["result_bb"], h["row"]["played_at"], h["row"]["hand_id"])) if bb_mode
                             else (lambda h: (h["row"]["result_chips"], h["row"]["played_at"], h["row"]["hand_id"])))
            n = len(items)
            row = {"id": key, "title": title, "definition": definition, "count": n, "net_chips": net_chips, "net_bb": net_bb,
                   "avg_chips": round(net_chips / n, 1) if n else None, "avg_bb": round(net_bb / n, 2) if bb_mode and n else None,
                   "hands": [self._ref(h, bb_mode) for h in ordered[:LIST_MAX]], "more": max(0, n - LIST_MAX)}
            if key.startswith("allin_pre"):
                row["equity"] = self._equity_line(items)
            out.append(row)
        out.sort(key=lambda r: ((r["net_bb"] if bb_mode else r["net_chips"]) if r["count"] else float("inf"), r["title"]))
        return out

    def _equity_line(self, items):
        """The all-in equity of the hands of one row that were worked out: the hero's share by the site's calculator, on the cards alone (None when none were)."""
        got = [self.equities[h["row"]["hand_id"]] for h in items if self.equities.get(h["row"]["hand_id"], {}).get("pct") is not None]
        if not got:
            return None
        return {"hands": len(got), "average_pct": round(sum(g["pct"] for g in got) / len(got), 1), "of": len(items),
                "label": "All-in equity from this site's calculator: your share of the pot on the cards alone, before any later betting."}

    def _groups(self, hands, names, bb_mode):
        by_game = {}
        for h in hands:
            by_game.setdefault(h["row"]["game"], []).append(h)
        groups = []
        for game in sorted(by_game, key=lambda g: names[g]):
            items = by_game[game]
            positions = {}
            streets = {}
            for h in items:
                positions.setdefault(h["row"]["position"] or "Unknown", []).append(h)
                streets.setdefault(h["street"], []).append(h)
            p_order = sorted(positions, key=lambda p: (POSITION_ORDER.index(p) if p in POSITION_ORDER else len(POSITION_ORDER), p))
            s_order = sorted(streets, key=lambda s: (STREET_ORDER.index(s) if s in STREET_ORDER else len(STREET_ORDER), s))
            groups.append({"game": game, "name": names[game], "total": self._cell("All hands", items, bb_mode),
                           "positions": [self._cell(p, positions[p], bb_mode) for p in p_order],
                           "streets": [self._cell(s, streets[s], bb_mode) for s in s_order],
                           "situations": self._situation_rows(items, bb_mode)})
        return groups

    def _biggest(self, hands, value, bb_mode):
        ordered = sorted(hands, key=lambda h: (value(h), h["row"]["played_at"], h["row"]["hand_id"]))
        losses = [h for h in ordered if value(h) < 0][:TOP]
        wins = [h for h in reversed(ordered) if value(h) > 0][:TOP]
        wins.sort(key=lambda h: (-value(h), h["row"]["played_at"], h["row"]["hand_id"]))
        return {"losses": [self._ref(h, bb_mode) for h in losses], "wins": [self._ref(h, bb_mode) for h in wins]}

    # ---- the person's own notes
    def _journal(self, conn, hands, bb_mode):
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        if "journal" not in names or not hands:
            return None
        by_hand = {h["row"]["hand_id"]: h for h in hands}
        kinds = {"spider": [0, {}], "mistake": [0, {}]}
        for r in conn.execute("SELECT hand_id, kind, tags_json FROM journal WHERE kind IN ('spider', 'mistake') ORDER BY created, rowid"):
            h = by_hand.get(r["hand_id"])
            if h is None:
                continue
            kinds[r["kind"]][0] += 1
            tags = []
            for tag in json.loads(r["tags_json"]):
                if tag.lower() not in {t.lower() for t in tags}:
                    tags.append(tag)
            for tag in tags or [""]:
                slot = kinds[r["kind"]][1].setdefault(tag.lower(), {"tag": tag, "entries": 0, "hands": {}})
                slot["entries"] += 1
                slot["hands"][r["hand_id"]] = h
        out = {}
        for kind, (entries, groups) in kinds.items():
            rows = []
            for slot in groups.values():
                items = list(slot["hands"].values())
                rows.append({"tag": slot["tag"], "entries": slot["entries"], "hands": len(items), "net_chips": sum(h["row"]["result_chips"] for h in items),
                             "net_bb": round(sum(h["row"]["result_bb"] for h in items), 2) if bb_mode else None,
                             "refs": [self._ref(h, bb_mode) for h in sorted(items, key=lambda h: (h["row"]["played_at"], h["row"]["hand_id"]))[:LIST_MAX]]})
            rows.sort(key=lambda r: (r["net_bb"] if bb_mode else r["net_chips"], r["tag"]))
            distinct = {hid: h for slot in groups.values() for hid, h in slot["hands"].items()}
            out[kind] = {"entries": entries, "hands": len(distinct), "groups": rows,
                         "net_chips": sum(h["row"]["result_chips"] for h in distinct.values()),
                         "net_bb": round(sum(h["row"]["result_bb"] for h in distinct.values()), 2) if bb_mode else None}
        if not out["spider"]["entries"] and not out["mistake"]["entries"]:
            return None
        return {"spider": {**out["spider"], "title": "Marks (Spider sense)"}, "mistake": {**out["mistake"], "title": "Pinned unforgettable mistakes"}, "note": SCOPE_NOTES["journal"]}

    def _drills(self):
        """One line each from the between-hands quiz and the equity drill, in their own summaries' words (nothing is worked out here)."""
        lines = []
        try:
            from . import readquiz
            w = readquiz.ReadQuizService(self.history, clock=self.history.clock).summary()["windows"]["all"]
            if w["answered"]:
                text = (f"Between-hands quiz: {w['answered']} answered; {w['right']} in the true bucket, {w['close']} one bucket away, {w['wrong']} further away"
                        + (f", {w['skipped']} skipped" if w["skipped"] else "") + ".")
                if w["direction"]["sentence"]:
                    text += " " + w["direction"]["sentence"]
                lines.append({"id": "quiz", "text": text})
        except Exception:
            pass
        try:
            from . import equitydrill
            tile = equitydrill.EquityDrillService(self.history).summary()["tile"]
            if tile.get("show"):
                text = f"Equity drill: the last {tile['n']} questions. {tile['lean']}"
                if tile.get("warning"):
                    text += " " + tile["warning"]
                lines.append({"id": "equity", "text": text})
        except Exception:
            pass
        return lines

    # ---- what changed
    def _changed(self, hands, bb_mode):
        now = self.history.clock().astimezone(timezone.utc)
        edges = [(now - timedelta(days=2 * CHANGE_DAYS)).strftime(STAMP), (now - timedelta(days=CHANGE_DAYS)).strftime(STAMP), now.strftime(STAMP)]
        key = (lambda h: h["row"]["result_bb"]) if bb_mode else (lambda h: h["row"]["result_chips"])
        totals = {s: [] for s, _, _ in SITUATIONS if s not in EVEN_ROWS}
        for h in hands:
            for s in h["situations"]:
                if s in totals:
                    totals[s].append(h)
        worst = sorted((s for s in totals if totals[s] and sum(key(h) for h in totals[s]) < 0), key=lambda s: (sum(key(h) for h in totals[s]), s))[:CHANGE_ROWS]
        lines = []
        for s in worst:
            before = [h for h in totals[s] if edges[0] < h["row"]["played_at"] <= edges[1]]
            last = [h for h in totals[s] if edges[1] < h["row"]["played_at"] <= edges[2]]
            if len(before) < CHANGE_MIN or len(last) < CHANGE_MIN:
                continue
            avg = lambda items: round(sum(key(h) for h in items) / len(items), 2 if bb_mode else 1)
            unit = "bb" if bb_mode else "chips"
            lines.append({"id": s, "title": TITLES[s], "last": {"hands": len(last), "average": avg(last)}, "before": {"hands": len(before), "average": avg(before)}, "unit": unit,
                          "text": f"{TITLES[s]}: the last {CHANGE_DAYS} days {len(last)} hands, an average of {avg(last):+g} {unit} a hand; the {CHANGE_DAYS} days before "
                                  f"{len(before)} hands, {avg(before):+g} {unit} a hand."})
        return {"days": CHANGE_DAYS, "minimum": CHANGE_MIN, "lines": lines} if lines else None

    # ---- the all-in equities
    def _equity_candidates(self, conn, hands, acts):
        """[(hand id, game, {seat name: cards})] for the all-in pre-flop hands where every hand that was still in at the last chip went in was shown down."""
        cand = [h for h in hands if any(s.startswith("allin_pre") for s in h["situations"]) and h["row"]["went_to_showdown"]]
        out = []
        seats = {}
        for part in players_module._chunks([h["row"]["hand_id"] for h in cand], 400):
            for r in conn.execute("SELECT hand_id, seat, went_to_showdown, cards FROM hand_players WHERE hand_id IN (%s)" % ",".join("?" * len(part)), part):
                seats.setdefault(r["hand_id"], []).append(r)
        for h in cand:
            hid = h["row"]["hand_id"]
            folded = {a["seat"] for a in acts.get(hid, []) if a["street"] == "Preflop" and a["action"] == "fold"}
            live = [r for r in seats.get(hid, []) if r["seat"] not in folded]
            if len(live) < 2 or any(not r["went_to_showdown"] or not r["cards"] for r in live):
                continue
            if sum(1 for r in seats[hid] if r["went_to_showdown"]) != len(live):
                continue
            out.append((hid, h["row"]["game"], {f"s{r['seat']}": r["cards"] for r in live}, f"s{h['row']['seat']}"))
        return out

    def work_out_equities(self, data):
        """Work out some more of the waiting all-in equities with the site's calculator (a few seconds at most), then return the report."""
        flt = check_filters(data)
        with self.lock:
            entry = self._entry(flt)
            pending = [p for p in entry[1]["pending"] if p[0] not in self.equities]
            from . import cardsup, hands as hands_module
            end = time.monotonic() + EQUITY_SECONDS
            done = 0
            for hid, game, live, hero in pending[:EQUITY_BATCH]:
                if time.monotonic() > end:
                    break
                variant = hands_module.VARIANTS.get(game)
                result = None
                try:
                    block = cardsup.equity_block(variant, live, [], [], 0, None, None) if variant is not None else {"available": False}
                    if block.get("available"):
                        share = next(s for s in block["shares"] if s["name"] == hero)
                        result = {"pct": share["pct"], "samples": block["samples"], "exact": bool(block["exact"])}
                except Exception:
                    result = None
                self.equities[hid] = result or {"pct": None, "samples": 0, "exact": False}
                done += 1
            while len(self.equities) > EQUITY_KEEP:
                self.equities.pop(next(iter(self.equities)))
            report = self._entry(flt)[0]
            return {**report, "worked_out": done}
