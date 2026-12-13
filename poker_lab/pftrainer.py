"""The short-stack trainer: shove, call or fold from every seat, graded against the wider shove-or-fold model (pushfoldring.py).

HONESTY. Every reference answer here comes from a simplified model: each player may only shove all-in or fold (a later player only call or
fold), at most one player calls, and prizes are valued by the Malmuth-Harville model or by chips. It is never called GTO, optimal, solved poker
or correct play. Every question, answer and stored row names the model, and the result panel says in one sentence what it assumes and shows the
measured distance from equilibrium of that game.

A run is a seeded list of questions, each a pure function of (setup, seed, question number) (`make_question`): the same text always gives the
same table, stacks and hand. Two kinds are asked: "folded to you: shove or fold?" and "seat K shoves N big blinds: call or fold?". The answer is
graded by the drills' rule (the model's frequency for the chosen action: at least 50% matches, 20% to 50% is a mixed spot and accepted, under 20%
differs; when the model mixes between 20% and 80% either choice is marked fine) and costs the value of the choice over the better one.

Results live in the drill tables of played.db (`drill_runs` with kind "pfring", `drill_answers` with type "pfring"), so they show wherever drill
history shows and are counted by the HUD like every drill answer. No table of its own.
"""
from collections import Counter
import hashlib
import json
import random
import re
import secrets

from . import pushfoldring as pr
from .drills import MIXED_HIGH, MIXED_LOW, ACCEPT, canonical, class_of, HITS, GRADES, RUN_ID, SEED

VERSION = 1                                    # the question-generation version: stored with the run
KIND = TYPE = "pfring"
KEY_ID, KEY_VERSION = "pushfoldring", "1"
LABEL = "Short-stack trainer"
COUNTS = (10, 25, 50, 0)                       # 0: until stopped
MAX_LEFT = 300                                 # players left in the tournament, at most
STACK_BOUNDS = (2.0, 100.0)                    # big blinds, for the hero and the others
DEPTHS = ((6, "under 6 bb"), (10, "6 to 10 bb"), (15, "10 to 15 bb"), (None, "over 15 bb"))
SUITS = "cdhs"
RANK_CHARS = "AKQJT98765432"
ACTIONS = {"shove": [{"id": "S", "label": "Shove"}, {"id": "F", "label": "Fold"}], "call": [{"id": "C", "label": "Call"}, {"id": "F", "label": "Fold"}]}
GRADING_RULE = ("Grading: the model's frequency for the action you chose. At least 50% matches the model. Between 20% and 50% is a mixed spot and is "
                "accepted. Under 20% differs from the model. When the model mixes between 20% and 80% either choice is fine. The value given up is what "
                "the better action is worth over yours, in big blinds and in prize-pool share, against the model's own ranges.")
EXAMPLE_NOTE = "An example built from one day's screenshot of the Daily Deepstack $25: change anything you like."

PRESETS = [
    {"key": "daily-middle", "name": "Daily Deepstack $25, middle stage", "note": EXAMPLE_NOTE,
     "setup": {"players": 7, "sb": 800, "bb": 1600, "ante": 200, "hero_bb": [3, 20], "others": {"mode": "random", "low": 10, "high": 40},
               "prize": {"mode": "chips"}, "types": "mixed"}},
    {"key": "daily-bubble", "name": "Daily Deepstack $25, near the money", "note": EXAMPLE_NOTE + " The average stack of the other tables is assumed: 20 big blinds.",
     "setup": {"players": 9, "sb": 800, "bb": 1600, "ante": 200, "hero_bb": [3, 20], "others": {"mode": "random", "low": 8, "high": 30},
               "prize": {"mode": "table", "left": 20, "avg_bb": 20,
                         "payouts": [410.58, 349.84, 298.15, 254.10, 216.55, 184.56, 157.29, 134.05, 114.24, 82.97, 70.71, 60.26, 60.26, 51.36, 51.36,
                                     51.36, 51.36]}, "types": "mixed"}},
]


# --------------------------------------------------------------------------- setup
def _number(value, name, low, high):
    if type(value) is bool or not isinstance(value, (int, float)) or value != value or not low <= value <= high:
        raise ValueError(f"{name} must be a number from {low:g} to {high:g}")
    return float(value)


def _half(value):
    return round(value * 2) / 2


def _whole(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f"{name} must be a whole number from {low} to {high}")
    return value


def normalize_setup(raw):
    """The setup of a run or of "Try my hand", checked and completed. Raises ValueError with a message the page can show."""
    if type(raw) is not dict:
        raise ValueError("The setup must be an object")
    players = _whole(raw.get("players"), "Players at the table", pr.MIN_PLAYERS, pr.MAX_PLAYERS)
    bb = _whole(raw.get("bb"), "The big blind", 2, 10 ** 7)
    sb = _whole(raw.get("sb"), "The small blind", 1, bb)
    ante = _whole(raw.get("ante", 0), "The ante", 0, bb)
    hero = raw.get("hero_bb", [3, 20])
    if type(hero) is not list or len(hero) != 2:
        raise ValueError("The hero's stack range is two numbers of big blinds, from and to")
    lo, hi = (_half(_number(v, "A stack in big blinds", *STACK_BOUNDS)) for v in hero)
    if lo > hi:
        raise ValueError("The hero's stack range must go from the smaller number to the larger")
    others = raw.get("others", {"mode": "equal", "bb": 20})
    if type(others) is not dict or others.get("mode") not in ("equal", "random"):
        raise ValueError("The other stacks are either all equal or random between two bounds")
    if others["mode"] == "equal":
        other = {"mode": "equal", "bb": _half(_number(others.get("bb"), "The other stacks in big blinds", *STACK_BOUNDS))}
    else:
        a, b = (_half(_number(others.get(k), "A bound of the other stacks in big blinds", *STACK_BOUNDS)) for k in ("low", "high"))
        if a > b:
            raise ValueError("The lower bound of the other stacks must not exceed the upper bound")
        other = {"mode": "random", "low": a, "high": b}
    prize = raw.get("prize", {"mode": "chips"})
    if type(prize) is not dict or prize.get("mode") not in ("chips", "table"):
        raise ValueError("The prize setting is chip EV or a payout table")
    if prize["mode"] == "chips":
        prize = {"mode": "chips"}
    else:
        pays = prize.get("payouts")
        left = _whole(prize.get("left"), "Players left", players, MAX_LEFT)
        if type(pays) is not list or not 1 <= len(pays) <= min(left, 100):
            raise ValueError(f"Give one prize for each paid place: 1 to {min(left, 100)} prizes, no more than the players left")
        if any(type(p) is bool or not isinstance(p, (int, float)) or p != p or not 0 < p <= 1e12 for p in pays):
            raise ValueError("Prizes must be numbers above zero")
        if any(pays[i] < pays[i + 1] for i in range(len(pays) - 1)):
            raise ValueError("Prizes must not increase from first place down")
        prize = {"mode": "table", "payouts": [float(p) for p in pays], "left": left, "avg_bb": _half(_number(prize.get("avg_bb"), "The average stack in big blinds", 1, 500))}
    types = raw.get("types", "mixed")
    if types not in ("mixed", "shove", "call"):
        raise ValueError("The questions are shove or fold, call or fold, or both mixed")
    return {"players": players, "sb": sb, "bb": bb, "ante": ante, "hero_bb": [lo, hi], "others": other, "prize": prize, "types": types}


def _chips(bb_value, bb):
    return max(1, int(round(bb_value * bb)))


def prize_part(setup):
    """{payouts, others} for the model's spot from a setup's prize setting (the other tables are one average stack repeated)."""
    prize = setup["prize"]
    if prize["mode"] == "chips":
        return {}
    return {"payouts": prize["payouts"], "others": [_chips(prize["avg_bb"], setup["bb"])] * (prize["left"] - setup["players"])}


def prize_text(setup):
    prize = setup["prize"]
    if prize["mode"] == "chips":
        return "chip EV"
    return (f"prize equity (Malmuth-Harville): {prize['left']} players left, {len(prize['payouts'])} paid, the other tables at an average of "
            f"{prize['avg_bb']:g} big blinds")


def depth_of(stack_bb):
    for limit, label in DEPTHS:
        if limit is None or stack_bb < limit:
            return label
    return DEPTHS[-1][1]


def depth_order(label):
    return [d[1] for d in DEPTHS].index(label)


# --------------------------------------------------------------------------- questions
def rng_for(seed, n, salt=""):
    return random.Random(f"phl-pftrainer|{VERSION}|{seed}|{n}|{salt}")


def _qkey(spec):
    return hashlib.sha256(canonical(spec).encode("utf-8")).hexdigest()[:12]


def _stack(rng, setup, hero=False):
    if hero:
        lo, hi = setup["hero_bb"]
    elif setup["others"]["mode"] == "equal":
        return setup["others"]["bb"]
    else:
        lo, hi = setup["others"]["low"], setup["others"]["high"]
    return _half(rng.uniform(lo, hi))


def position_label(setup, button, seat):
    return pr.position_of(setup["players"], button, seat)


def make_question(setup, seed, n):
    """Question number `n` (from 1) of a run with this setup and seed: always the same table, stacks and hand."""
    rng = rng_for(seed, n)
    players, bb = setup["players"], setup["bb"]
    button = rng.randrange(players)
    sb_seat, bb_seat, order = pr.seat_roles(players, button)
    role = setup["types"] if setup["types"] != "mixed" else rng.choice(("shove", "call"))
    shover = rng.choice([s for s in order if s != bb_seat])
    hero = shover if role == "shove" else rng.choice(order[order.index(shover) + 1:])
    stacks_bb = [_stack(rng, setup) for _ in range(players)]
    stacks_bb[hero] = _stack(rng, setup, hero=True)
    if role == "call":                                     # a shove is a short-stack decision: the shover's stack is drawn like the hero's
        stacks_bb[shover] = _stack(rng, setup, hero=True)
    deck = [r + s for r in RANK_CHARS for s in SUITS]
    cards = rng.sample(deck, 2)
    cards.sort(key=lambda c: RANK_CHARS.index(c[0]))
    hand = class_of(cards)
    spot = {"stacks": [_chips(v, bb) for v in stacks_bb], "button": button + 1, "sb": setup["sb"], "bb": bb, "ante": setup["ante"], "shover": shover + 1,
            **prize_part(setup)}
    hero_pos, shover_pos = position_label(setup, button, hero), position_label(setup, button, shover)
    label = f"{hero_pos}: folded to you" if role == "shove" else f"{hero_pos} facing a {shover_pos} shove"
    q = {"type": TYPE, "v": VERSION, "n": n, "role": role, "hero": hero + 1, "shover": shover + 1, "hand": hand, "cards": cards,
         "stacks_bb": stacks_bb, "button": button + 1, "sb_seat": sb_seat + 1, "bb_seat": bb_seat + 1, "players": players, "sb": setup["sb"], "bb": bb,
         "ante": setup["ante"], "positions": [position_label(setup, button, i) for i in range(players)], "position": hero_pos, "shover_position": shover_pos,
         "hero_bb": stacks_bb[hero], "band": depth_of(stacks_bb[hero]), "spot": label, "actions": ACTIONS[role], "prize": prize_text(setup),
         "order": [i + 1 for i in order], "request": {**spot, "hero": hero + 1, "hand": hand}}
    q["qkey"] = _qkey({"request": q["request"], "cards": cards})
    q["prompt"] = (f"Folded to you in the {hero_pos}. Shove all-in or fold?" if role == "shove"
                   else f"The {shover_pos} shoves {stacks_bb[shover]:g} big blinds. You are in the {hero_pos}. Call or fold?")
    return q


# --------------------------------------------------------------------------- grading
def grade(q, action, result):
    """Grade `action` (an id of the question's actions) against the solved result of the question's request. Returns the grade, the frequency of
    the chosen action, the value given up (bb and prize-pool share) and the facts the answer shows."""
    hand = result["hand"]
    model_f = hand["frequency"]                              # how often the model shoves (or calls) with this hand
    chose_main = action == q["actions"][0]["id"]
    f = round(model_f if chose_main else 1.0 - model_f, 9)
    grade_name = "correct" if f >= ACCEPT else "mixed" if f >= MIXED_LOW else "wrong"
    mixed_spot = MIXED_LOW <= round(model_f, 9) <= MIXED_HIGH
    edge_share, edge_bb = hand["edge_share"], hand["edge_bb"]
    # `edge` is what shoving (or calling) is worth over folding: choosing it gains the edge, folding gains nothing, so the value given up by the
    # choice is the edge when the model prefers folding and a fold gives up the edge when the model prefers the action. Only a choice the model
    # takes under half the time counts as a disagreement.
    share_up = bb_up = 0.0
    if f < ACCEPT and edge_share is not None:
        if chose_main:
            share_up, bb_up = max(0.0, -edge_share), max(0.0, -edge_bb)
        else:
            share_up, bb_up = max(0.0, edge_share), max(0.0, edge_bb)
    return {"grade": grade_name, "freq": f, "model_freq": round(model_f, 9), "mixed_spot": mixed_spot, "given_up_bb": round(bb_up, 4), "given_up_share": round(share_up, 6),
            "edge_bb": edge_bb, "edge_share": edge_share}


def _pct(f):
    if f <= 0:
        return "0%"
    if f >= 0.995:
        return "100%"
    return "<1%" if f < 0.005 else f"{min(99, max(1, round(f * 100)))}%"


def _value_line(role, edge_bb, edge_share):
    sign = "+" if edge_bb >= 0 else "-"
    return (f"{'Shoving' if role == 'shove' else 'Calling'} is worth {sign}{abs(edge_bb):.2f} bb ({sign}{abs(edge_share) * 100:.3f}% of the prize pool) "
            "compared with folding, against the model's own ranges.")


def message(q, got):
    lines = [f"The model {'shoves' if q['role'] == 'shove' else 'calls'} with {q['hand']} {_pct(got['model_freq'])} of the time here."]
    if got["edge_bb"] is not None:
        lines.append(_value_line(q["role"], got["edge_bb"], got["edge_share"]))
    if got["mixed_spot"]:
        lines.insert(0, "Mixed in the model: either choice is fine.")
    elif got["grade"] == "wrong":
        lines.insert(0, "That differs from the model.")
    elif got["grade"] == "mixed":
        lines.insert(0, "Mixed in the model: accepted.")
    else:
        lines.insert(0, "That matches the model.")
    if got["given_up_bb"] > 0:
        lines.append(f"Given up by that choice: {got['given_up_bb']:.2f} bb ({got['given_up_share'] * 100:.3f}% of the prize pool).")
    return lines


def key_label(result):
    return f"{pr.MODEL_PHRASE} ({'chip EV' if result['mode'] == 'chips' else 'Malmuth-Harville prize equity'})"


# --------------------------------------------------------------------------- scoring
def score_rows(rows):
    """The score of answers, as a pure function of stored rows [{question, grade, ev (bb given up), detail}]: answered, agreed with the model,
    the value given up, split by seat (position) and by stack depth."""
    def summary(items):
        k = len(items)
        agreed = sum(1 for r in items if r["grade"] in HITS)
        return {"n": k, "agreed": agreed, "differed": k - agreed, "agree_rate": round(agreed / k, 4) if k else None,
                "given_up_bb": round(sum(r["bb"] for r in items), 4), "given_up_share": round(sum(r["share"] for r in items), 6)}

    items = []
    for r in rows:
        q, d = r["question"], r["detail"]
        items.append({"grade": r["grade"], "bb": float(r["ev"] or 0.0), "share": float(d.get("given_up_share") or 0.0), "position": q.get("position", ""),
                      "band": q.get("band", ""), "role": q.get("role", "")})

    def group(keyfn, order):
        bucket = {}
        for r in items:
            bucket.setdefault(keyfn(r), []).append(r)
        return [{"key": k, **summary(v)} for k, v in sorted(bucket.items(), key=lambda kv: order(kv[0]))]
    seats = {name: i for i, name in enumerate(["UTG", "UTG+1", "UTG+2", "LJ", "HJ", "CO", "BTN", "SB", "SB/BTN", "BB"])}
    out = summary(items)
    out["by_seat"] = group(lambda r: r["position"], lambda k: seats.get(k, 99))
    out["by_depth"] = group(lambda r: r["band"], lambda k: depth_order(k) if k in [d[1] for d in DEPTHS] else 99)
    out["by_role"] = group(lambda r: "shove or fold" if r["role"] == "shove" else "call or fold", lambda k: k)
    return out


# --------------------------------------------------------------------------- the service
def _check_run_id(value):
    if type(value) is not str or not RUN_ID.fullmatch(value):
        raise ValueError("That is not a drill run")
    return value


def try_hand(data):
    """/api/pftrainer/try: "Try my hand". {setup, stacks_bb: [by seat], button, hero, shover?, hand}. The same solved result panel as an answer.
    The blinds, ante and prize setting come from the setup; the stacks are given seat by seat."""
    setup = normalize_setup(data.get("setup"))
    stacks_bb = data.get("stacks_bb")
    n = setup["players"]
    if type(stacks_bb) is not list or len(stacks_bb) != n:
        raise ValueError(f"Give the stack of each of the {n} players in big blinds")
    stacks = [_chips(_number(v, "A stack in big blinds", 1, 500), setup["bb"]) for v in stacks_bb]
    button, hero = data.get("button"), data.get("hero")
    shover = data.get("shover", hero)
    request = {"stacks": stacks, "button": button, "sb": setup["sb"], "bb": setup["bb"], "ante": setup["ante"], "shover": shover, **prize_part(setup),
               "hero": hero, "hand": data.get("hand")}
    if request["hand"] is None:
        raise ValueError("Enter a hand: a class like A6o or two cards like Ah6d")
    result = pr.solve(request)                                   # PushFoldRingError (a ValueError) says what is wrong with the table
    block = result.pop("hand")
    role = "shove" if hero == shover else "call"
    lines = [f"The model {'shoves' if role == 'shove' else 'calls'} with {block['hand']} {_pct(block['frequency'])} of the time here."]
    if block["edge_bb"] is not None:
        lines.append(_value_line(role, block["edge_bb"], block["edge_share"]))
    if block["mixed"]:
        lines.insert(0, "Mixed in the model: either choice is fine.")
    result.update({"role": role, "hero": block["hero"], "hand": block["hand"], "hand_result": block, "prize": prize_text(setup), "actions": ACTIONS[role],
                   "lines": lines, "model_freq": block["frequency"], "edge_bb": block["edge_bb"], "edge_share": block["edge_share"]})
    return result


class TrainerService:
    """Runs and their answers, kept in the drill tables of played.db (`drill_runs`, `drill_answers`)."""

    def __init__(self, history):
        self.history = history

    # ---- storage
    def _need(self):
        if self.history is None:
            raise ValueError("The trainer keeps its results in the played-hand database, which needs PokerKit")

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
        counts = Counter(a["grade"] for a in answers)
        return {"id": run["id"], "created": run["created"], "finished": run["finished"], "seed": run["seed"], "planned": run["planned"],
                "answered": len(answers), "counts": {g: counts[g] for g in GRADES}, "active": run["finished"] is None, "setup": run["setup"], "kind": KIND,
                "label": LABEL}

    def _progress(self, answers, planned):
        gave = sum(float(a.get("ev_given_up_bb") or 0.0) for a in answers)
        counts = Counter(a["grade"] for a in answers)
        return {"answered": len(answers), "planned": planned, "counts": {g: counts[g] for g in GRADES}, "agreed": sum(1 for a in answers if a["grade"] in HITS),
                "given_up_bb": round(gave, 4)}

    # ---- routes
    def setup(self, data=None):
        return {"presets": PRESETS, "defaults": normalize_setup(PRESETS[0]["setup"]), "counts": list(COUNTS), "limits": {"players": [pr.MIN_PLAYERS, pr.MAX_PLAYERS],
                "stack_bb": list(STACK_BOUNDS), "left": MAX_LEFT}, "model": pr.MODEL_PHRASE, "assumptions": pr.ASSUMPTIONS, "not_claimed": pr.NOT_CLAIMED,
                "grading": GRADING_RULE, "depths": [d[1] for d in DEPTHS], "stack_depth_note": "Stack depth is your own stack in big blinds.",
                "positions": pr.POSITION_NAMES, "backend": pr.default_backend().name, "keys": {"S": "shove", "C": "call", "F": "fold"}}

    def start(self, data):
        self._need()
        setup = normalize_setup(data.get("setup"))
        planned = data.get("count", 10)
        if type(planned) is bool or planned not in COUNTS:
            raise ValueError("count must be one of: " + ", ".join(str(c) for c in COUNTS))
        seed = data.get("seed")
        if seed in (None, ""):
            seed = str(secrets.randbelow(900000) + 100000)
        elif type(seed) is int and not isinstance(seed, bool) and 0 <= seed < 10 ** 12:
            seed = str(seed)
        elif type(seed) is not str or not SEED.fullmatch(seed.strip()):
            raise ValueError("The seed can be letters, digits, dots, dashes and underscores, up to 40 characters")
        seed = seed.strip()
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
        return {"run": self._view(run, []), "question": first, "rules": {"grading": GRADING_RULE}, **self._model_block()}

    @staticmethod
    def _model_block():
        return {"model": pr.MODEL_PHRASE, "assumptions": pr.ASSUMPTIONS, "not_claimed": pr.NOT_CLAIMED}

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
        q = make_question(run["setup"], run["seed"], n)               # the question is recomputed here, never taken from the page
        action = data.get("action")
        if type(action) is not str or action not in {a["id"] for a in q["actions"]}:
            raise ValueError("Choose one of the answers to this question")
        millis = data.get("millis")
        if millis is not None and (type(millis) is not int or not 0 <= millis <= 36_000_000):
            raise ValueError("millis must be a whole number of milliseconds")
        result = pr.solve(q["request"])
        got = grade(q, action, result)
        detail = {"model": pr.MODEL_PHRASE, "mode": result["mode"], "mode_note": result["mode_note"], "role": q["role"], "position": q["position"],
                  "shover_position": q["shover_position"], "band": q["band"], "hero_bb": q["hero_bb"], "model_freq": got["model_freq"], "freq": got["freq"],
                  "mixed_spot": got["mixed_spot"], "edge_bb": got["edge_bb"], "edge_share": got["edge_share"], "given_up_share": got["given_up_share"],
                  "gap": {k: result["gap"][k] for k in ("nash_conv", "bb", "target", "converged", "iterations", "backend")}, "bb_per_share": result["bb_per_share"]}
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
                                 (run["id"], n, now, TYPE, q["qkey"], canonical({k: v for k, v in q.items() if k != "request"}), action, millis, got["grade"],
                                  got["freq"], got["given_up_bb"], KEY_ID, KEY_VERSION, key_label(result), canonical(detail), now))
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        from . import activity as activity_module
        self.history.emit("drills", activity_module.local_day(now)[0])
        answers.append({"n": n, "grade": got["grade"], "ev_given_up_bb": got["given_up_bb"]})
        done = bool(run["planned"]) and n >= run["planned"]
        if done:
            self._finish(run["id"])
        out = {k: v for k, v in result.items() if k != "hand"}
        out.update({"hand_result": result["hand"], "n": n, "grade": got["grade"], "accepted": got["grade"] in HITS, "chosen": action, "freq": got["freq"], "model_freq": got["model_freq"],
                    "mixed_spot": got["mixed_spot"], "lines": message(q, got), "given_up_bb": got["given_up_bb"],
                    "given_up_share": got["given_up_share"], "edge_bb": got["edge_bb"], "edge_share": got["edge_share"], "hand": q["hand"], "hero": q["hero"],
                    "role": q["role"], "actions": q["actions"], "prize": q["prize"], "question": q, "done": done, "progress": self._progress(answers, run["planned"]),
                    "key": {"id": KEY_ID, "version": KEY_VERSION, "label": key_label(result)}})
        return out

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

    def _rows(self, conn, ident=None):
        sql = "SELECT run_id, n, grade, ev_given_up_bb, question_json, detail_json FROM drill_answers WHERE type = ?" + (" AND run_id = ?" if ident else "") + " ORDER BY run_id, n"
        return [{"run": r["run_id"], "n": r["n"], "grade": r["grade"], "ev": r["ev_given_up_bb"], "question": json.loads(r["question_json"]),
                 "detail": json.loads(r["detail_json"])} for r in conn.execute(sql, (TYPE, ident) if ident else (TYPE,))]

    def results(self, data):
        run = self._run(data.get("run"))
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run["id"])
            rows = self._rows(conn, run["id"])
        finally:
            conn.close()
        if not answers:
            raise ValueError("Nothing was answered in this run")
        questions = [{"n": r["n"], "hand": r["question"]["hand"], "cards": r["question"]["cards"], "spot": r["question"]["spot"], "position": r["question"]["position"],
                      "band": r["question"]["band"], "role": r["question"]["role"], "grade": r["grade"],
                      "answer": a["answer"], "freq": a["freq"], "model_freq": r["detail"].get("model_freq"), "given_up_bb": a["ev_given_up_bb"],
                      "given_up_share": r["detail"].get("given_up_share"), "mode": r["detail"].get("mode")} for a, r in zip(answers, rows)]
        return {"run": self._view(run, answers), "score": score_rows(rows), "questions": questions, **self._model_block(), "rules": {"grading": GRADING_RULE}}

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
                answers = self._answers(conn, run["id"])
                view = self._view(run, answers)
                view["given_up_bb"] = round(sum(float(a.get("ev_given_up_bb") or 0.0) for a in answers), 4)
                out.append(view)
        finally:
            conn.close()
        return {"runs": out}

    def handle(self, route, data):
        name = route.rsplit("/", 1)[-1]
        table = {"setup": self.setup, "start": self.start, "question": self.question, "answer": self.answer, "finish": self.finish, "results": self.results,
                 "runs": self.runs, "try": try_hand}
        if name not in table:
            raise ValueError("Unknown operation")
        if type(data) is not dict:
            raise ValueError("The request must be an object")
        return table[name](data)
