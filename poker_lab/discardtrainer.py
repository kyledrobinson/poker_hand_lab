"""The Pineapple discard trainer (docs/DISCARD_TRAINER_SPEC.md): three hole cards (and the flop, in Crazy Pineapple), one card to throw away, and then your
share of the pot, if all the cards are dealt out and nobody folds, for each of the three hands you could keep.

HONESTY. Every figure comes from `rangeequity`, the site's own range calculator, with its own exact or sampled label and sample size (`equity(..., dead=...)`:
the discarded card is dead, so it is out of the deck for that keep's rollout and cannot come on the board). No calculator is written here. The three keeps are
worked out with the same seed and, because the hand and the dead card together are always the same three cards, over the very same runouts: common random
numbers, so the three figures are comparable. The opponent is the same for all three: one dealt hand (shown), or one of the readquiz teaching presets; the
opponent is a two-card Hold'em hand and its own discard is not modelled.

WORDING. The keep with the highest share is "the highest share of the three"; your pick is shown with how many points it is below that (0 if it is the
highest). When the top two are within the sampling error (within 0.5 point when the figures are exact) both count as highest. Nothing is called correct,
wrong or the best play: share when all-in is not the whole game, since a keep can play better or worse after the flop than its all-in share says, and the page
says so in one standing line. A question never carries its figures: they are worked out on the server when the pick arrives (`truth_of`, cached in memory).

Results live in the drill tables of played.db (`drill_runs` kind "discard", `drill_answers` type "discard", the figures in the row's JSON). They are not
counted in the site's totals and never go in the feed.
"""
from collections import OrderedDict
from math import hypot
import hashlib
import json
import random
import secrets

from . import fasteval, rangeequity, ranges
from .drills import canonical, RUN_ID, SEED
from .equitydrill import (PRESET_NOTE, ROLES, WIDTHS, WIDTH_WORDS, EQUITY_SENTENCE, names, ints, _by_rank, _range_live, range_name, range_notation, _mean)
from . import readquiz

VERSION = 1                                     # the question-generation version: stored with the run
KIND = TYPE = "discard"
KEY_VERSION = "1"
LABEL = "Pineapple discard"
COUNTS = (10, 20)
VARIANTS = {"pine": "Pineapple", "cpine": "Crazy Pineapple"}
VARIANT_WORDS = {"pine": "Pineapple: you discard before the flop, so no board is shown.",
                 "cpine": "Crazy Pineapple: you play the flop betting with all three, so the flop is shown, and then you discard."}
OPPONENTS = ("hand", "range")
TRIVIAL_GAP = 15.0                              # a question where one keep is more than this many points above both others is "trivial"
TIE_EXACT = 0.5                                 # exact figures this close at the top both count as highest
WITHIN = 1.0                                    # "within 1 point" of the highest
CLOSE_GAP = 4.0                                 # a question the generator aims for when it wants a close one
CLOSE_SHARE = 0.45                              # share of questions that ask for a close one
TRIVIAL_SHARE = 0.06                            # share of questions that accept a trivial deal (the rest are drawn again)
TRIES = 8
HUD_WINDOW = 100
HUD_WARN = 30
MAX_CACHE = 256

STANDING = ("Share when all the cards are dealt out is not the whole game: a keep can play better or worse after the flop than its all-in share says. "
            "This drill compares the three shares and nothing else.")
DEAD_NOTE = "The discarded card is out of the deck for that keep's rollout: it cannot come on the board and nobody holds it."
SAME_NOTE = "The three keeps use the same opponent and the same boards (common random numbers), so the three figures are comparable."
OPP_NOTE = "The opponent holds two cards as in Hold'em; their own discard is not modelled."
SHAPES = (("random", 4), ("pair_connector", 3), ("three_suited", 2), ("rundown", 2), ("pair_kicker", 1))


# --------------------------------------------------------------------------- setup
def _text(value, name, allowed):
    if type(value) is not str or value not in allowed:
        raise ValueError(f"{name} must be one of: " + ", ".join(allowed))
    return value


def normalize_setup(raw):
    """The setup of a run, checked and completed. Raises ValueError with a message the page can show."""
    if type(raw) is not dict:
        raise ValueError("The setup must be an object")
    return {"variant": _text(raw.get("variant", "pine"), "The game", tuple(VARIANTS)),
            "opponent": _text(raw.get("opponent", "hand"), "The opponent", OPPONENTS),
            "role": _text(raw.get("role", "any"), "The kind of range", ("any",) + ROLES),
            "width": _text(raw.get("width", "any"), "The width of the range", ("any",) + WIDTHS)}


# --------------------------------------------------------------------------- questions
def rng_for(seed, n, salt=""):
    return random.Random(f"phl-discard|{VERSION}|{seed}|{n}|{salt}")


def _qkey(spec):
    return hashlib.sha256(canonical(spec).encode("utf-8")).hexdigest()[:12]


def _card(rank, suit):
    return rank * 4 + suit


def _hero(rng, shape):
    """Three distinct cards of a shape: a pair with a suited connector, three to a flush, a rundown, a pair with a kicker, or anything."""
    if shape == "pair_connector":
        r = rng.randrange(13)
        s1, s2 = rng.sample(range(4), 2)
        r3 = r + rng.choice((-1, 1)) if 0 < r < 12 else (r + 1 if r == 0 else r - 1)
        return [_card(r, s1), _card(r, s2), _card(r3, s1)]
    if shape == "three_suited":
        s = rng.randrange(4)
        return [_card(r, s) for r in rng.sample(range(13), 3)]
    if shape == "rundown":
        r = rng.randrange(11)
        suits = [rng.randrange(4) for _ in range(3)]
        return [_card(r + i, suits[i]) for i in range(3)]
    if shape == "pair_kicker":
        r = rng.randrange(13)
        s1, s2 = rng.sample(range(4), 2)
        rest = [c for c in range(52) if c >> 2 != r]
        return [_card(r, s1), _card(r, s2), rng.choice(rest)]
    return rng.sample(range(52), 3)


def _deal(rng, variant, opponent):
    """(hero three, opponent two or None, board) as lists of int cards, all distinct. The hero's three and the flop are sorted high to low."""
    hero = _by_rank(_hero(rng, rng.choices([s for s, _ in SHAPES], weights=[w for _, w in SHAPES])[0]))
    rest = [c for c in range(52) if c not in hero]
    board = _by_rank(rng.sample(rest, 3)) if variant == "cpine" else []
    rest = [c for c in rest if c not in board]
    opp = _by_rank(rng.sample(rest, 2)) if opponent == "hand" else None
    return hero, opp, board


def build(variant, hero, board, opponent, role=None, width=None):
    """The public question: everything the page may see before it picks. `opponent` is a list of two int cards, or None for a range (`role`, `width`)."""
    q = {"type": TYPE, "v": VERSION, "variant": variant, "variant_name": VARIANTS[variant], "cards": names(hero), "board": names(board),
         "stage": VARIANT_WORDS[variant]}
    if opponent is not None:
        q["opponent"] = {"kind": "hand", "name": "One dealt hand", "cards": names(opponent)}
    else:
        parsed = ranges.parse_range(range_notation(role, width))
        live = _range_live(parsed, set(hero) | set(board))
        q["opponent"] = {"kind": "range", "role": role, "width": width, "name": range_name(role, width), "notation": range_notation(role, width),
                         "combos": int(round(sum(w for _, _, w in live))), "combos_total": int(round(sum(ranges.combos_of(n) * w for n, w in parsed.items()))),
                         "note": PRESET_NOTE}
    q["prompt"] = ("Which card do you throw away? Tap one of the three, then Confirm, or press 1, 2 or 3 and Enter."
                   if variant == "pine" else "Which card do you throw away after seeing the flop? Tap one of the three, then Confirm, or press 1, 2 or 3 and Enter.")
    q["qkey"] = _qkey({"g": variant, "h": q["cards"], "b": q["board"], "o": q["opponent"]})
    return q


def _candidate(setup, rng):
    variant = setup["variant"]
    role = width = None
    if setup["opponent"] == "range":
        role = setup["role"] if setup["role"] != "any" else rng.choice(ROLES)
        width = setup["width"] if setup["width"] != "any" else rng.choice(WIDTHS)
    hero, opp, board = _deal(rng, variant, setup["opponent"])
    return build(variant, hero, board, opp, role, width)


def make_question(setup, seed, n):
    """Question number `n` (from 1) of a run with this setup and seed: always the same cards. It never contains its own figures.

    Most deals that are trivial (one keep more than 15 points above both others) are drawn again, and about 45 in 100 questions ask for a close one
    (the top two within CLOSE_GAP points). That is rejection sampling on the gap, using the same figures the reveal shows."""
    mode = rng_for(seed, n, "mode")
    want_close = mode.random() < CLOSE_SHARE
    allow_trivial = mode.random() < TRIVIAL_SHARE
    fallback = last = None
    for attempt in range(TRIES):
        q = _candidate(setup, rng_for(seed, n, f"try{attempt}"))
        last = q
        gap = truth_of(q)["gap"]
        trivial = gap > TRIVIAL_GAP
        if trivial and not allow_trivial:
            continue
        if not want_close or gap <= CLOSE_GAP:
            return {**q, "n": n}
        if fallback is None or gap < truth_of(fallback)["gap"]:
            fallback = q
    return {**(fallback or last), "n": n}


# --------------------------------------------------------------------------- the figures (from the site's own calculator)
_CACHE = OrderedDict()


def highest_set(pcts, ses, exact):
    """The keeps that count as highest: the top one, and the second too when it is within the sampling error of it (within TIE_EXACT points when exact).
    `ses` are standard errors in points."""
    order = sorted(range(len(pcts)), key=lambda i: (-pcts[i], i))
    top, second = order[0], order[1]
    tol = TIE_EXACT if exact else hypot(ses[top], ses[second])
    out = [top]
    if round(pcts[top] - pcts[second], 6) <= tol:
        out.append(second)
    return sorted(out)


def points_below(pcts, pick):
    """How many points the pick is below the highest share (0 when it is the highest)."""
    return round(max(0.0, round(max(pcts) - pcts[pick], 6)), 1)


def gap_of(pcts):
    """Points between the highest and the second-highest keep."""
    a, b = sorted(pcts, reverse=True)[:2]
    return round(a - b, 1)


def calc(keep, discard, board, opponent, seed):
    """One keep's rollout: the site's range calculator with the discard dead. `keep` is two int cards, `opponent` a list of two int cards (one hand) or the
    parsed range text; the same arguments the tests call directly."""
    if isinstance(opponent, dict):
        range_b, combos = opponent, None
    else:
        opp = tuple(_by_rank(opponent))
        range_b, combos = {fasteval.hand_class(*opp): 1.0}, [opp]
    return rangeequity.equity(None, range_b, names(board) or None, seed, hero=_by_rank(keep), combos_b=combos, dead=[discard])


def seed_of(q):
    return int(q["qkey"][:7], 16)


def truth_of(q):
    """The three figures of a question: {keeps, basis, highest, gap}. Cached in memory by the question's key."""
    key = q["qkey"]
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    hero, board = ints(q["cards"]), ints(q["board"])
    o = q["opponent"]
    opponent = ints(o["cards"]) if o["kind"] == "hand" else ranges.parse_range(o["notation"])
    keeps = []
    for i, discard in enumerate(hero):
        keep = [c for j, c in enumerate(hero) if j != i]
        res = calc(keep, discard, board, opponent, seed_of(q))
        keeps.append({"index": i, "discard": q["cards"][i], "keep": names(keep), "pct": round(res["equity"]["a"] * 100, 1),
                      "se_points": round(res["se"] * 100, 3), "method": res["method"], "exact": res["exact"], "samples": res["samples"], "note": res["note"]})
    exact = all(k["exact"] for k in keeps)
    pcts, ses = [k["pct"] for k in keeps], [k["se_points"] for k in keeps]
    first = keeps[0]
    basis = {"source": "rangeequity", "method": "exact" if exact else "sampled", "exact": exact, "samples": min(k["samples"] for k in keeps),
             "same_samples": len({k["samples"] for k in keeps}) == 1, "note": first["note"], "se_points": max(ses)}
    out = {"keeps": keeps, "basis": basis, "highest": highest_set(pcts, ses, exact), "gap": gap_of(pcts)}
    _CACHE[key] = out
    while len(_CACHE) > MAX_CACHE:
        _CACHE.popitem(last=False)
    return out


# --------------------------------------------------------------------------- scoring
def score_rows(rows):
    """The score of a run as a pure function of stored rows [{n, variant, below, highest}]: how often the pick was the highest-share keep (a tie at the
    top counts for both), how often it was within 1 point of the highest, and the mean points given up."""
    n = len(rows)
    out = {"n": n, "highest": sum(1 for r in rows if r["highest"]), "within1": sum(1 for r in rows if r["highest"] or r["below"] <= WITHIN),
           "mean_below": _mean([r["below"] for r in rows])}
    out["highest_share"] = round(out["highest"] / n, 4) if n else None
    out["within1_share"] = round(out["within1"] / n, 4) if n else None
    by = {}
    for r in rows:
        by.setdefault(r["variant"], []).append(r)
    out["by_variant"] = [{"variant": v, "name": VARIANTS[v], "n": len(by[v]), "highest": sum(1 for r in by[v] if r["highest"]),
                          "within1": sum(1 for r in by[v] if r["highest"] or r["below"] <= WITHIN), "mean_below": _mean([r["below"] for r in by[v]])} for v in VARIANTS if v in by]
    order = sorted(rows, key=lambda r: (-r["below"], r["n"]))
    out["biggest"] = [{"n": r["n"], "variant": r["variant"], "below": r["below"]} for r in order[:3] if r["below"] > 0]
    return out


# --------------------------------------------------------------------------- the service
def _check_run_id(value):
    if type(value) is not str or not RUN_ID.fullmatch(value):
        raise ValueError("That is not a drill run")
    return value


class DiscardTrainerService:
    """Runs and their answers, kept in the drill tables of played.db (`drill_runs`, `drill_answers`)."""

    def __init__(self, history):
        self.history = history

    # ---- storage
    def _need(self):
        if self.history is None:
            raise ValueError("The drill keeps its results in the played-hand database, which needs PokerKit")

    def _connect(self, create=True):
        return self.history.connect(create=create)

    def _run(self, ident, conn=None):
        _check_run_id(ident)
        own = conn is None
        conn = conn or (self._connect(create=False) if self.history is not None else None)
        try:
            row = conn.execute("SELECT * FROM drill_runs WHERE id = ? AND kind = ?", (ident, KIND)).fetchone() if conn else None
        finally:
            if own and conn:
                conn.close()
        if row is None:
            raise ValueError("That drill run does not exist")
        return {"id": row["id"], "created": row["created"], "finished": row["finished"], "seed": row["seed"], "planned": row["planned"],
                "setup": json.loads(row["setup_json"]), "version": row["version"]}

    @staticmethod
    def _answers(conn, ident):
        return [dict(r) for r in conn.execute("SELECT * FROM drill_answers WHERE run_id = ? ORDER BY n", (ident,))]

    def _view(self, run, answers):
        return {"id": run["id"], "created": run["created"], "finished": run["finished"], "seed": run["seed"], "planned": run["planned"], "answered": len(answers),
                "active": run["finished"] is None, "setup": run["setup"], "kind": KIND, "label": LABEL}

    @staticmethod
    def _progress(answers, planned):
        ds = [json.loads(a["detail_json"]) for a in answers]
        return {"answered": len(ds), "planned": planned, "highest_so_far": sum(1 for d in ds if d["highest"]), "mean_below": _mean([d["below"] for d in ds])}

    # ---- routes
    def setup(self, data=None):
        return {"variants": [{"key": k, "name": v, "note": VARIANT_WORDS[k]} for k, v in VARIANTS.items()],
                "opponents": [{"key": "hand", "name": "One dealt hand"}, {"key": "range", "name": "A preset range"}], "counts": list(COUNTS),
                "roles": [{"key": r, "name": readquiz.PRESETS[r]["line"].capitalize()} for r in ROLES],
                "widths": [{"key": w, "name": f"{w} ({WIDTH_WORDS[w]})"} for w in WIDTHS], "preset_note": PRESET_NOTE, "definition": EQUITY_SENTENCE,
                "standing": STANDING, "dead_note": DEAD_NOTE, "same_note": SAME_NOTE, "opponent_note": OPP_NOTE}

    def _seed(self, data):
        seed = data.get("seed")
        if seed in (None, ""):
            return str(secrets.randbelow(900000) + 100000)
        if type(seed) is int and not isinstance(seed, bool) and 0 <= seed < 10 ** 12:
            return str(seed)
        if type(seed) is not str or not SEED.fullmatch(seed.strip()):
            raise ValueError("The seed can be letters, digits, dots, dashes and underscores, up to 40 characters")
        return seed.strip()

    def start(self, data):
        self._need()
        planned = data.get("count", 10)
        if type(planned) is bool or planned not in COUNTS:
            raise ValueError("count must be one of: " + ", ".join(str(c) for c in COUNTS))
        setup = normalize_setup(data.get("setup"))
        seed = self._seed(data)
        ident = self.history.new_session_id()
        run = {"id": ident, "created": self.history._stamp(), "finished": None, "seed": seed, "planned": planned, "setup": setup}
        first = make_question(setup, seed, 1)
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute("INSERT INTO drill_runs (id, created, finished, kind, seed, planned, timer_seconds, setup_json, version, repeat_of)"
                             " VALUES (?,?,?,?,?,?,?,?,?,?)", (ident, run["created"], None, KIND, seed, planned, 0, canonical(setup), VERSION, None))
            finally:
                conn.close()
        return {"run": self._view(run, []), "question": first, "standing": STANDING}

    def question(self, data):
        self._need()
        run = self._run(data.get("run"))
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run["id"])
        finally:
            conn.close()
        if run["finished"] is not None:
            raise ValueError("This run is finished")
        n = len(answers) + 1
        if run["planned"] and n > run["planned"]:
            self._finish(run["id"])
            return {"run": self._view({**run, "finished": "now"}, answers), "done": True}
        return {"run": self._view(run, answers), "question": make_question(run["setup"], run["seed"], n), "progress": self._progress(answers, run["planned"])}

    @staticmethod
    def _figures(q, t, pick):
        top = max(k["pct"] for k in t["keeps"])
        out = []
        for k in t["keeps"]:
            out.append({**k, "highest": k["index"] in t["highest"], "picked": k["index"] == pick, "below": points_below([x["pct"] for x in t["keeps"]], k["index"])})
        return out, top

    def answer(self, data):
        self._need()
        run = self._run(data.get("run"))
        if run["finished"] is not None:
            raise ValueError("This run is finished")
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run["id"])
        finally:
            conn.close()
        n = data.get("n")
        if type(n) is not int or n != len(answers) + 1:
            raise ValueError(f"The next question is number {len(answers) + 1}" if type(n) is int and n > len(answers) else "That question was already answered")
        if run["planned"] and n > run["planned"]:
            raise ValueError("This run has no more questions")
        pick = data.get("discard")
        if type(pick) is not int or type(pick) is bool or not 0 <= pick <= 2:
            raise ValueError("Pick one of the three cards to discard (0, 1 or 2)")
        millis = data.get("millis")
        if millis is not None and (type(millis) is not int or not 0 <= millis <= 36_000_000):
            raise ValueError("millis must be a whole number of milliseconds")
        q = make_question(run["setup"], run["seed"], n)           # recomputed here, never taken from the page
        t = truth_of(q)
        figures, top = self._figures(q, t, pick)
        mine = figures[pick]
        below = mine["below"]
        highest = mine["highest"]
        within1 = highest or below <= WITHIN
        grade = "highest" if highest else "within1" if within1 else "below"
        detail = {"discard": pick, "discard_card": q["cards"][pick], "pct": mine["pct"], "top": top, "below": below, "highest": highest, "within1": within1,
                  "figures": [{k: f[k] for k in ("index", "discard", "keep", "pct", "se_points", "samples", "method", "highest")} for f in figures],
                  "basis": t["basis"], "variant": q["variant"], "opponent": q["opponent"]["kind"], "qkey": q["qkey"]}
        label = f"{t['basis']['source']}: {t['basis']['method']}"
        now = self.history._stamp()
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if conn.execute("SELECT 1 FROM drill_answers WHERE run_id = ? AND n = ?", (run["id"], n)).fetchone():
                        raise ValueError("That question was already answered")
                    conn.execute("INSERT INTO drill_answers (run_id, n, answered, type, qkey, question_json, answer, millis, grade, freq,"
                                 " ev_given_up_bb, key_id, key_version, key_label, detail_json, graded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (run["id"], n, now, TYPE, q["qkey"], canonical(q), q["cards"][pick], millis, grade, None, None,
                                  t["basis"]["source"], KEY_VERSION, label, canonical(detail), now))
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        answers.append({"detail_json": canonical(detail)})
        done = bool(run["planned"]) and n >= run["planned"]
        if done:
            self._finish(run["id"])
        out = {"n": n, "pick": pick, "figures": figures, "top": top, "below": below, "highest": highest, "within1": within1, "highest_set": t["highest"],
               "basis": t["basis"], "question": q, "done": done, "progress": self._progress(answers, run["planned"]), "standing": STANDING,
               "dead_note": DEAD_NOTE, "same_note": SAME_NOTE, "opponent_note": OPP_NOTE, "tie": len(t["highest"]) > 1}
        out["lines"] = self._reveal_lines(out)
        return out

    @staticmethod
    def _reveal_lines(out):
        figs = out["figures"]
        mine = figs[out["pick"]]
        top_names = " or ".join(f"keep {' '.join(figs[i]['keep'])}" for i in out["highest_set"])
        head = f"You discarded {mine['discard']} and kept {' '.join(mine['keep'])}: {mine['pct']:.1f}%. "
        if mine["highest"]:
            why = f"within {TIE_EXACT:g} point of each other, as exact figures" if out["basis"]["exact"] else "within the sampling error of each other"
            head += "That is the highest share of the three" + (f" (the top two are {why}, so both count as highest)." if out["tie"] else ".")
        else:
            head += f"That is {mine['below']:.1f} point{'s' if mine['below'] != 1 else ''} below the highest share of the three ({top_names}, {out['top']:.1f}%)."
        return [head, out["standing"]]

    def _finish(self, ident):
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                n = conn.execute("SELECT COUNT(*) FROM drill_answers WHERE run_id = ?", (ident,)).fetchone()[0]
                if n:
                    conn.execute("UPDATE drill_runs SET finished = COALESCE(finished, ?) WHERE id = ?", (self.history._stamp(), ident))
                else:
                    conn.execute("DELETE FROM drill_runs WHERE id = ?", (ident,))       # a run nobody answered leaves nothing behind
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def finish(self, data):
        self._need()
        run = self._run(data.get("run"))
        self._finish(run["id"])
        try:
            return self.results({"run": run["id"]})
        except ValueError:
            return {"run": None, "empty": True}

    @staticmethod
    def _rows(conn, ident):
        out = []
        for r in conn.execute("SELECT n, question_json, detail_json FROM drill_answers WHERE run_id = ? AND type = ? ORDER BY n", (ident, TYPE)):
            q, d = json.loads(r["question_json"]), json.loads(r["detail_json"])
            out.append({"n": r["n"], "variant": d["variant"], "below": d["below"], "highest": d["highest"], "q": q, "d": d})
        return out

    def results(self, data):
        run = self._run(data.get("run"))
        conn = self._connect(create=False)
        try:
            rows = self._rows(conn, run["id"])
            answers = self._answers(conn, run["id"])
        finally:
            conn.close()
        if not rows:
            raise ValueError("Nothing was answered in this run")
        questions = [{"n": r["n"], "variant": r["variant"], "variant_name": VARIANTS[r["variant"]], "cards": r["q"]["cards"], "board": r["q"]["board"],
                      "opponent": r["q"]["opponent"], "discard_card": r["d"]["discard_card"], "pct": r["d"]["pct"], "top": r["d"]["top"], "below": r["below"],
                      "highest": r["highest"], "figures": r["d"]["figures"], "basis": r["d"]["basis"]} for r in rows]
        return {"run": self._view(run, answers), "score": score_rows(rows), "questions": questions, "standing": STANDING,
                "preset_note": PRESET_NOTE}

    def runs(self, data=None):
        if self.history is None:
            return {"runs": []}
        conn = self._connect(create=False)
        if conn is None:
            return {"runs": []}
        try:
            out = []
            for r in conn.execute("SELECT * FROM drill_runs WHERE kind = ? ORDER BY created DESC, id DESC LIMIT 30", (KIND,)).fetchall():
                run = {"id": r["id"], "created": r["created"], "finished": r["finished"], "seed": r["seed"], "planned": r["planned"], "setup": json.loads(r["setup_json"])}
                rows = self._rows(conn, run["id"])
                view = self._view(run, rows)
                sc = score_rows(rows)
                view.update(highest=sc["highest"], mean_below=sc["mean_below"], variant_name=VARIANTS[run["setup"]["variant"]])
                out.append(view)
        finally:
            conn.close()
        return {"runs": out}

    def summary(self, data=None):
        """The HUD tile "Pineapple discards": over the last HUD_WINDOW picks, how often the pick was the highest-share keep, how often within 1 point of it and
        the mean points given up, with the sample-size warning under HUD_WARN questions."""
        if self.history is None:
            return {"tile": {"show": False}}
        conn = self._connect(create=False)
        if conn is None:
            return {"tile": {"show": False}}
        try:
            runs = conn.execute("SELECT COUNT(DISTINCT run_id) FROM drill_answers WHERE type = ?", (TYPE,)).fetchone()[0]
            rows = conn.execute("SELECT detail_json FROM drill_answers WHERE type = ? ORDER BY answered DESC, rowid DESC LIMIT ?", (TYPE, HUD_WINDOW)).fetchall()
        finally:
            conn.close()
        ds = [json.loads(r["detail_json"]) for r in rows]
        n = len(ds)
        tile = {"show": n > 0, "runs": runs, "n": n, "window": HUD_WINDOW, "highest": sum(1 for d in ds if d["highest"]),
                "within1": sum(1 for d in ds if d["within1"]), "mean_below": _mean([d["below"] for d in ds]), "warning": None, "standing": STANDING}
        if 0 < n < HUD_WARN:
            tile["warning"] = f"Only {n} question{'s' if n != 1 else ''} so far: too few to say much. {HUD_WARN} or more is a start."
        return {"tile": tile}

    def handle(self, route, data):
        name = route.rsplit("/", 1)[-1]
        table = {"setup": self.setup, "start": self.start, "question": self.question, "answer": self.answer, "finish": self.finish, "results": self.results,
                 "runs": self.runs, "summary": self.summary}
        if name not in table:
            raise ValueError("Unknown operation")
        if type(data) is not dict:
            raise ValueError("The request must be an object")
        return table[name](data)
