"""The equity guessing drill (docs/EQUITY_DRILL_SPEC.md): see a spot, guess your share of the pot if all the cards were dealt out and nobody folded,
see the real number, and track how far off you run and in which direction.

HONESTY. Every number shown comes from the site's own calculators and carries their own label: `rangeequity` for Hold'em (exact, sampled, or the shipped
preflop table) and `omahaequity` for Pot-Limit Omaha (exact or sampled, with its sample size). Nothing here works out an equity of its own. The one-line
"why" is built from counted facts only: the cards that put one hand ahead (counted with the site's own evaluators), the rule-of-two-and-four estimate
beside the true figure, and, against a range, how many of its combinations are ahead of you now (`beats.count_holdem`). It estimates and counts. It
never says what to do and no question is "correct" or "wrong": within 5 points is called "close" and nothing else is graded.

Games offered: No-Limit Hold'em (against one shown hand, a preset range, or a showdown from the person's own hands) and Pot-Limit Omaha (against one
shown hand). The two-card stage of Pineapple is not offered: neither module gives a labelled number for it. The preset ranges are the between-hands quiz's
(`readquiz.PRESETS`): teaching presets, round numbers, not measurements of any player.

A run is a seeded list of questions, each a pure function of (setup, seed, question number) (`make_question`): the same text always gives the same
cards. A question never carries its answer: the true equity is worked out on the server when the guess arrives (`truth_of`, cached in memory). When a
candidate spot is trivial (true equity above 95 or below 5) the generator draws again, so trivial spots stay well under one in ten.

Results live in the drill tables of played.db (`drill_runs` with kind "eqdrill", `drill_answers` with type "eqdrill"; the per-question numbers are in the
row's JSON). They are not counted in the site's totals and never go in the feed.
"""
from collections import OrderedDict
import hashlib
import json
import random
import secrets

from . import beats, fasteval, omahaequity, omahaeval, rangeequity, ranges, readquiz
from .drills import canonical, RUN_ID, SEED

VERSION = 1                                     # the question-generation version: stored with the run
KIND = TYPE = "eqdrill"
KEY_VERSION = "1"
LABEL = "Equity drill"
COUNTS = (10, 20)
GAMES = {"nlhe": "No-Limit Hold'em", "plo": "Pot-Limit Omaha"}
STREETS = ("preflop", "flop", "turn", "mixed")
STREET_NAMES = {"preflop": "Pre-flop", "flop": "Flop", "turn": "Turn"}
BOARD_LEN = {"preflop": 0, "flop": 3, "turn": 4}
OPPONENTS = ("hand", "range", "mine")
ROLES = tuple(readquiz.PRESETS)                 # opened, called, threebet, limped
WIDTHS = ("tight", "core", "wide")
CLOCK_BOUNDS = (5, 300)                         # seconds per question, when the clock is on
CLOSE = 5.0                                     # within this many points the page says "close"
TRIVIAL = (5.0, 95.0)                           # a spot whose true equity is outside this is "trivial"
TRIES = 8                                       # candidates drawn for a question before a trivial one is accepted
SIMILAR_DRAWS = 4000                            # deals looked at for a spot of the same kind as a miss
PLO_PREFLOP_SAMPLES = 4000
HAND_POOL = 400                                 # the person's most recent finished Hold'em hands looked at for "from my hands"
MIN_MINE = 5
MAX_CACHE = 256
HUD_WINDOW = 100
HUD_WARN = 30

EQUITY_SENTENCE = "Equity is your share of the pot if all the cards were dealt out and nobody folded."
PRESET_NOTE = ("These ranges are teaching presets: round numbers chosen so a person can compare shapes of range, from the between-hands quiz. "
               "Nobody measured what a real opponent holds, and every combination counts as equally likely.")
WIDTH_WORDS = {"tight": "the top of it", "core": "the middle of it", "wide": "all of it"}
LABELS = ("draw", "overcards", "no pair", "pair", "two pair or better")


# --------------------------------------------------------------------------- setup
def _text(value, name, allowed):
    if type(value) is not str or value not in allowed:
        raise ValueError(f"{name} must be one of: " + ", ".join(allowed))
    return value


def normalize_setup(raw):
    """The setup of a run, checked and completed. Raises ValueError with a message the page can show."""
    if type(raw) is not dict:
        raise ValueError("The setup must be an object")
    game = _text(raw.get("game", "nlhe"), "The game", tuple(GAMES))
    street = _text(raw.get("street", "mixed"), "The street", STREETS)
    opponent = _text(raw.get("opponent", "hand"), "The opponent", OPPONENTS)
    role = _text(raw.get("role", "any"), "The kind of range", ("any",) + ROLES)
    width = _text(raw.get("width", "any"), "The width of the range", ("any",) + WIDTHS)
    clock = raw.get("clock", 0)
    if type(clock) is bool or type(clock) is not int or not (clock == 0 or CLOCK_BOUNDS[0] <= clock <= CLOCK_BOUNDS[1]):
        raise ValueError(f"The clock is off (0) or {CLOCK_BOUNDS[0]} to {CLOCK_BOUNDS[1]} seconds a question")
    if game == "plo" and opponent != "hand":
        raise ValueError("Pot-Limit Omaha is offered against one shown hand only: the preset ranges are Hold'em ranges and there is no Omaha hand history here")
    out = {"game": game, "street": street, "opponent": opponent, "role": role, "width": width, "clock": clock}
    if "similar" in raw:
        sim = raw["similar"]
        if type(sim) is not dict:
            raise ValueError("A similar spot needs its kind")
        out["similar"] = {"street": _text(sim.get("street"), "The street", tuple(BOARD_LEN)), "matchup": _text_any(sim.get("matchup"), "The matchup"),
                          "opponent": _text(sim.get("opponent"), "The opponent", ("hand", "range")),
                          "role": _text(sim.get("role", "any"), "The kind of range", ("any",) + ROLES), "width": _text(sim.get("width", "any"), "The width of the range", ("any",) + WIDTHS)}
    return out


def _text_any(value, name):
    if type(value) is not str or not 1 <= len(value) <= 120:
        raise ValueError(f"{name} must be text")
    return value


def public_setup(setup):
    """The setup as the page may see it: no stored spots."""
    return {k: v for k, v in setup.items() if k != "spots"}


# --------------------------------------------------------------------------- cards and labels
def names(cs):
    return [fasteval.card_name(c) for c in cs]


def ints(texts):
    return [beats.card(t) for t in texts]


def _by_rank(cs):
    return sorted(cs, reverse=True)


def _rank(game, hole, board):
    if game == "nlhe":
        return fasteval.rank_hand(list(hole) + list(board))
    return omahaeval.high_rank(list(hole), list(board))


def _pre_label(a, b):
    """The matchup before the flop, hero `a` against `b` (two int cards each), in words about ranks only."""
    ar, br = [c >> 2 for c in a], [c >> 2 for c in b]
    a_pair, b_pair = ar[0] == ar[1], br[0] == br[1]
    if a_pair and b_pair:
        return "pair v pair"
    if a_pair or b_pair:
        pair, other = (ar[0], br) if a_pair else (br[0], ar)
        if pair in other:
            side = "pair v a card of its rank" if a_pair else "a card of its rank v pair"
        elif min(other) > pair:
            side = "pair v overcards" if a_pair else "overcards v pair"
        elif max(other) < pair:
            side = "pair v undercards" if a_pair else "undercards v pair"
        else:
            side = "pair v one over, one under" if a_pair else "one over, one under v pair"
        return side
    if set(ar) & set(br):
        return "shares a card"
    return "{} v {}".format("suited" if a[0] & 3 == a[1] & 3 else "offsuit", "suited" if b[0] & 3 == b[1] & 3 else "offsuit")


def _plo_pre_label(cs):
    ranks = sorted({c >> 2 for c in cs})
    if len(ranks) < len(cs):
        return "pair"
    if len(ranks) == 4 and ranks[-1] - ranks[0] <= 4:
        return "rundown"
    suits = [c & 3 for c in cs]
    if any(c >> 2 == 12 and suits.count(c & 3) >= 2 for c in cs):
        return "ace-suited"
    return "other"


def _label(game, hole, board, pre_other=None):
    """What a hand is on this board, in one of LABELS (before the flop, see _pre_label)."""
    hole, board = list(hole), list(board)
    rank = _rank(game, hole, board)
    cat = rank >> 20
    if cat < 4:
        used = set(hole) | set(board)
        completes = 0
        for c in range(52):
            if c not in used and _rank(game, hole, board + [c]) >> 20 in (4, 5):
                completes += 1
        if completes >= 4:
            return "draw"
    if cat == 0:
        return "overcards" if game == "nlhe" and min(c >> 2 for c in hole) > max(c >> 2 for c in board) else "no pair"
    return "pair" if cat == 1 else "two pair or better"


def matchup_of(game, hero, board, opponent):
    """The hand-class matchup of a spot: 'pair v overcards' and the like. `opponent` is a list of cards, or a range's name."""
    if type(opponent) is str:
        head = _plo_pre_label(hero) if (game == "plo" and not board) else ("pair" if hero[0] >> 2 == hero[1] >> 2 else "high cards") if not board else _label(game, hero, board)
        return f"{head} v {opponent}"
    if not board:
        return _pre_label(hero, opponent) if game == "nlhe" else f"{_plo_pre_label(hero)} v {_plo_pre_label(opponent)}"
    return f"{_label(game, hero, board)} v {_label(game, opponent, board)}"


# --------------------------------------------------------------------------- the preset ranges
def range_name(role, width):
    return f"{readquiz.PRESETS[role]['line'].capitalize()}, {width}"


def range_notation(role, width):
    return readquiz.PRESETS[role][width]


def _range_live(parsed, dead):
    return [(a, b, w) for name, w in parsed.items() for a, b in fasteval.class_combos(name) if a not in dead and b not in dead]


def presets():
    """The preset ranges as the page lists them: every role and width, with the notation and its combination count before any card is removed."""
    out = []
    for role in ROLES:
        for width in WIDTHS:
            parsed = ranges.parse_range(range_notation(role, width))
            out.append({"role": role, "width": width, "name": range_name(role, width), "notation": range_notation(role, width),
                        "combos": int(round(sum(ranges.combos_of(n) * w for n, w in parsed.items())))})
    return out


# --------------------------------------------------------------------------- questions
def rng_for(seed, n, salt=""):
    return random.Random(f"phl-eqdrill|{VERSION}|{seed}|{n}|{salt}")


def _qkey(spec):
    return hashlib.sha256(canonical(spec).encode("utf-8")).hexdigest()[:12]


def _cards_text(cs):
    return " ".join(names(cs))


def _deal(rng, game, n_board, opponent):
    """(hero, opponent or None, board) as lists of int cards, all distinct. The board's flop is sorted high to low; the turn card comes last."""
    hole = 2 if game == "nlhe" else 4
    need = hole + (hole if opponent == "hand" else 0) + n_board
    cs = rng.sample(range(52), need)
    hero = _by_rank(cs[:hole])
    opp = _by_rank(cs[hole:2 * hole]) if opponent == "hand" else None
    board = cs[len(cs) - n_board:] if n_board else []
    board = _by_rank(board[:3]) + board[3:]
    return hero, opp, board


def build(game, street, hero, board, opponent, source, role=None, width=None, hand_note=None):
    """The public question: everything the page may see before it guesses. `opponent` is a list of int cards or None (a range: `role`, `width`)."""
    q = {"type": TYPE, "v": VERSION, "game": game, "game_name": GAMES[game], "street": street, "street_name": STREET_NAMES[street], "source": source,
         "cards": names(hero), "board": names(board), "actions": [], "band": ""}
    if opponent is not None:
        q["opponent"] = {"kind": "hand", "cards": names(opponent)}
        q["matchup"] = matchup_of(game, hero, board, opponent)
    else:
        parsed = ranges.parse_range(range_notation(role, width))
        dead = set(hero) | set(board)
        live = _range_live(parsed, dead)
        name = range_name(role, width)
        q["opponent"] = {"kind": "range", "role": role, "width": width, "name": name, "notation": range_notation(role, width), "combos": int(round(sum(w for _, _, w in live))),
                         "combos_total": int(round(sum(ranges.combos_of(n) * w for n, w in parsed.items()))), "note": PRESET_NOTE}
        q["matchup"] = matchup_of(game, hero, board, name)
    q["hand"] = " ".join(q["cards"])
    q["spot"] = f"{STREET_NAMES[street]}: {q['matchup']}"
    q["prompt"] = f"{q['game_name']}, {STREET_NAMES[street].lower()}: what is your share of the pot if all the cards are dealt out and nobody folds?"
    if hand_note:
        q["from"] = hand_note
    q["qkey"] = _qkey({"g": q["game"], "h": q["cards"], "b": q["board"], "o": q["opponent"]})
    return q


def _pick_range(rng, setup):
    role = setup["role"] if setup["role"] != "any" else rng.choice(ROLES)
    width = setup["width"] if setup["width"] != "any" else rng.choice(WIDTHS)
    return role, width


def _candidate(setup, street, rng):
    game = setup["game"]
    sim = setup.get("similar")
    kind = sim["opponent"] if sim else setup["opponent"]
    role, width = (None, None)
    if kind == "range":
        role, width = _pick_range(rng, sim if sim else setup)
    hero, opp, board = _deal(rng, game, BOARD_LEN[street], "hand" if kind == "hand" else "range")
    return build(game, street, hero, board, opp, "generated", role, width)


def _street_of(setup, rng):
    if setup.get("similar"):
        return setup["similar"]["street"]
    return setup["street"] if setup["street"] != "mixed" else rng.choice(("preflop", "flop", "turn"))


def _spot_question(setup, n):
    """A question made from one of the person's own showdowns: the cards were chosen when the run started and are kept in the setup."""
    spots = setup.get("spots") or []
    if not 1 <= n <= len(spots):
        raise ValueError("This run has no more questions")
    s = spots[n - 1]
    hero, opp, board = ints(s["hero"]), ints(s["opp"]), ints(s["board"])
    return build("nlhe", s["street"], hero, board, opp, "mine", hand_note=s.get("note"))


def make_question(setup, seed, n):
    """Question number `n` (from 1) of a run with this setup and seed: always the same cards. It never contains its own answer."""
    if setup["opponent"] == "mine" and not setup.get("similar"):
        return {**_spot_question(setup, n), "n": n}
    street = _street_of(setup, rng_for(seed, n, "street"))
    sim = setup.get("similar")
    last = None
    for attempt in range(TRIES):
        rng = rng_for(seed, n, f"try{attempt}")
        if sim:
            q = None
            for _ in range(SIMILAR_DRAWS):
                cand = _candidate(setup, street, rng)
                if cand["matchup"] == sim["matchup"]:
                    q = cand
                    break
            if q is None:
                raise ValueError(f"No spot like \"{sim['matchup']}\" turned up on the {street}. Start an ordinary run instead.")
        else:
            q = _candidate(setup, street, rng)
        last = q
        if not trivial(truth_of(q)["pct"]):
            break
    return {**last, "n": n}


def trivial(pct):
    return pct > TRIVIAL[1] or pct < TRIVIAL[0]


# --------------------------------------------------------------------------- the true figure (from the site's own calculators)
_CACHE = OrderedDict()


def _hero_opp(q):
    hero, board = ints(q["cards"]), ints(q["board"])
    opp = ints(q["opponent"]["cards"]) if q["opponent"]["kind"] == "hand" else None
    return hero, opp, board


def _rangeequity_hand(hero, opp, board):
    cls = fasteval.hand_class(*_by_rank(opp))
    return rangeequity.equity(None, {cls: 1.0}, names(board) or None, 0, hero=hero, combos_b=[tuple(_by_rank(opp))] if board else None)


def _basis_holdem(res):
    return {"source": "rangeequity", "method": res["method"], "exact": res["exact"], "samples": res["samples"], "se_points": round(res["se"] * 100, 3),
            "note": res["note"]}


def _outs_lines(game, hero, opp, board, pct, street):
    """Counted facts for one hand against another on the flop or turn: who is ahead now, the cards that change that, and the rule-of-two-and-four estimate
    beside the true figure."""
    used = set(hero) | set(opp) | set(board)
    unseen = [c for c in range(52) if c not in used]
    h, o = _rank(game, hero, board), _rank(game, opp, board)
    mult, word = (4, "four") if street == "flop" else (2, "two")
    flips = {"you": 0, "they": 0}
    for c in unseen:
        nb = board + [c]
        hr, orr = _rank(game, hero, nb), _rank(game, opp, nb)
        flips["you"] += hr > orr and h <= o
        flips["they"] += orr > hr and o <= h
    if h == o:
        return [f"The two hands rank level now. Of the {len(unseen)} unseen cards, {flips['you']} put you ahead and {flips['they']} put them ahead on the next card; "
                f"your share if all the cards are dealt is {pct:.1f}%."]
    side, outs = ("you", flips["you"]) if h < o else ("they", flips["they"])
    true = pct if side == "you" else 100.0 - pct
    est = min(100, outs * mult)
    who = "You are behind now" if side == "you" else "You are ahead now"
    cards = f"{outs} of the {len(unseen)} unseen cards put you ahead on the next card" if side == "you" else \
        f"{outs} of the {len(unseen)} unseen cards put them ahead on the next card"
    whose = "your" if side == "you" else "their"
    return [f"{who}. {cards}. The rule of {word} ({outs} x {mult}) gives about {est}% for {whose} side; the calculator's figure for {whose} side is {true:.1f}%."]


def _why_hand(game, hero, opp, board, street, pct):
    if street in ("flop", "turn"):
        return _outs_lines(game, hero, opp, board, pct, street)
    if game == "nlhe":
        h, o = _rank(game, hero, []), _rank(game, opp, [])
        standing = "ahead of" if h > o else "behind" if h < o else "level with"
        return [f"With no board yet, your two cards rank {standing} theirs (a pair or the high cards). That counts the cards held, not your share: the table gives {pct:.1f}%."]
    return [f"Before the flop there is no board to count against in Omaha, so no count is given. The calculator's figure is {pct:.1f}%."]


def _why_range(hero, board, name, live_cards_dead, parsed):
    live = _range_live(parsed, live_cards_dead)
    ahead, tied, behind, _, _ = beats.count_holdem(hero, board, live)
    total = int(round(ahead + tied + behind))
    return [f"Of the {total} combinations left in {name}, {int(round(ahead))} are ahead of you now, {int(round(tied))} are level and {int(round(behind))} are behind."]


def truth_of(q):
    """The true equity of a question and where it came from: {pct, basis, why}. Cached in memory by the question's key."""
    key = q["qkey"]
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    game, street = q["game"], q["street"]
    hero, opp, board = _hero_opp(q)
    if game == "nlhe" and opp is not None:
        res = _rangeequity_hand(hero, opp, board)
        pct, basis = res["equity"]["a"] * 100, _basis_holdem(res)
        why = _why_hand(game, hero, opp, board, street, pct)
    elif game == "nlhe":
        parsed = ranges.parse_range(q["opponent"]["notation"])
        res = rangeequity.equity(None, parsed, names(board) or None, 0, hero=hero)
        pct, basis = res["equity"]["a"] * 100, _basis_holdem(res)
        why = _why_range(hero, board, q["opponent"]["name"], set(hero) | set(board), parsed)
    else:
        seed = int(q["qkey"][:7], 16)
        res = omahaequity.equity("plo", [{"hand": _cards_text(hero)}, {"hand": _cards_text(opp)}], names(board), None, seed,
                                 samples=None if board else PLO_PREFLOP_SAMPLES)
        me = res["players"][0]
        pct = me["equity"] * 100
        se = round((me["se"] or 0.0) * 100, 3)
        basis = {"source": "omahaequity", "method": "exact" if res["exact"] else "sampled", "exact": res["exact"], "samples": res["samples"], "se_points": se,
                 "note": ("Exact: every runout counted." if res["exact"] else f"Sampled: {res['samples']:,} random deals, standard error {se:.2f} percentage points.")}
        why = _why_hand(game, hero, opp, board, street, pct)
    shown = round(pct, 1)
    out = {"pct": shown, "basis": basis, "why": why}
    _CACHE[key] = out
    while len(_CACHE) > MAX_CACHE:
        _CACHE.popitem(last=False)
    return out


# --------------------------------------------------------------------------- scoring
def error_of(guess, true):
    """Signed error in points: positive when the guess was above the true figure."""
    return round(guess - true, 1)


def lean_sentence(signed, n):
    if n == 0:
        return "Nothing was guessed."
    if abs(signed) < 0.5:
        return f"Your guesses had no lean on average ({signed:+.1f} points)."
    return f"You guessed {abs(signed):.1f} points {'high' if signed > 0 else 'low'} on average."


def _mean(values):
    return round(sum(values) / len(values), 2) if values else None


def score_rows(rows):
    """The score of a run as a pure function of stored rows [{n, street, matchup, guess (None: timed out), true}]: mean absolute error in points, the
    signed mean (guess minus true), and the share within 5 and within 10 points. Timed-out questions are counted apart."""
    scored = [r for r in rows if r["guess"] is not None]
    errors = [error_of(r["guess"], r["true"]) for r in scored]
    n = len(scored)
    out = {"n": n, "timeouts": len(rows) - n, "mean_abs": _mean([abs(e) for e in errors]), "signed_mean": _mean(errors),
           "within5": sum(1 for e in errors if abs(e) <= 5), "within10": sum(1 for e in errors if abs(e) <= 10)}
    out["within5_share"] = round(out["within5"] / n, 4) if n else None
    out["within10_share"] = round(out["within10"] / n, 4) if n else None
    out["lean"] = lean_sentence(out["signed_mean"] if n else 0.0, n)
    by = {}
    for r, e in zip(scored, errors):
        by.setdefault(r["street"], []).append(e)
    out["by_street"] = [{"street": s, "name": STREET_NAMES[s], "n": len(by[s]), "mean_abs": _mean([abs(e) for e in by[s]]), "signed_mean": _mean(by[s]),
                         "within5": sum(1 for e in by[s] if abs(e) <= 5)} for s in BOARD_LEN if s in by]
    order = sorted(zip(scored, errors), key=lambda p: (-abs(p[1]), p[0]["n"]))
    out["worst"] = [{"n": r["n"], "street": r["street"], "matchup": r["matchup"], "guess": r["guess"], "true": r["true"], "error": e} for r, e in order[:3]]
    return out


# --------------------------------------------------------------------------- hands of one's own
def own_spots(history, street, count, seed):
    """Spots from the person's own finished Hold'em hands that reached a showdown against exactly one shown hand, at a street they saw. Chosen with `seed`;
    spots whose true equity is trivial are used last. Returns [{street, hero, opp, board, note}] (cards as text)."""
    conn = history.connect(create=False)
    if conn is None:
        return []
    try:
        rows = conn.execute("SELECT id, session_id, played_at FROM hands WHERE status = 'complete' AND game IN ('nlhe', 'lhe') "
                            "ORDER BY played_at DESC, rowid DESC LIMIT ?", (HAND_POOL,)).fetchall()
    finally:
        conn.close()
    pool = []
    for r in rows:
        try:
            view = readquiz.hand_view(history, r["id"])
            if not view["covered"] or len(view["shown"]) != 1:
                continue
            if not history.load(r["session_id"], r["id"])["played"].get("showdown"):
                continue                                          # a hand with the cards up is not a showdown the person reached
        except Exception:                                         # a hand the replay cannot read is not offered
            continue
        opp = next(iter(view["shown"].values()))
        for s in ("preflop",) + tuple(view["reached"]):
            if street in ("mixed", s) and s in BOARD_LEN:
                pool.append({"street": s, "hero": list(view["hole"]), "opp": list(opp), "board": list(view["board"][:BOARD_LEN[s]]),
                             "note": f"Your hand of {r['played_at'][:10]}"})
    random.Random(f"phl-eqdrill-mine|{VERSION}|{seed}").shuffle(pool)
    good, easy = [], []
    for s in pool:
        q = build("nlhe", s["street"], ints(s["hero"]), ints(s["board"]), ints(s["opp"]), "mine")
        try:
            (easy if trivial(truth_of(q)["pct"]) else good).append(s)
        except ValueError:
            continue
        if len(good) >= count:
            break
    return (good + easy[:max(0, min(len(easy), count // 10))])[:count]


# --------------------------------------------------------------------------- the service
def _check_run_id(value):
    if type(value) is not str or not RUN_ID.fullmatch(value):
        raise ValueError("That is not a drill run")
    return value


class EquityDrillService:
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
                "setup": json.loads(row["setup_json"]), "version": row["version"], "clock": row["timer_seconds"]}

    @staticmethod
    def _answers(conn, ident):
        return [dict(r) for r in conn.execute("SELECT * FROM drill_answers WHERE run_id = ? ORDER BY n", (ident,))]

    def _view(self, run, answers):
        return {"id": run["id"], "created": run["created"], "finished": run["finished"], "seed": run["seed"], "planned": run["planned"], "answered": len(answers),
                "active": run["finished"] is None, "setup": public_setup(run["setup"]), "kind": KIND, "label": LABEL, "clock": run.get("clock", 0)}

    @staticmethod
    def _progress(answers, planned):
        errs = []
        for a in answers:
            d = json.loads(a["detail_json"])
            if d.get("guess") is not None:
                errs.append(d["error"])
        return {"answered": len(answers), "planned": planned, "scored": len(errs), "mean_abs": _mean([abs(e) for e in errs]), "signed_mean": _mean(errs)}

    # ---- routes
    def setup(self, data=None):
        return {"games": [{"key": k, "name": v} for k, v in GAMES.items()], "streets": [{"key": s, "name": STREET_NAMES.get(s, "Mixed streets")} for s in STREETS],
                "opponents": [{"key": "hand", "name": "One shown hand"}, {"key": "range", "name": "A preset range"}, {"key": "mine", "name": "From my own hands"}],
                "counts": list(COUNTS), "clock": list(CLOCK_BOUNDS), "roles": [{"key": r, "name": readquiz.PRESETS[r]["line"].capitalize()} for r in ROLES],
                "widths": [{"key": w, "name": f"{w} ({WIDTH_WORDS[w]})"} for w in WIDTHS], "presets": presets(), "preset_note": PRESET_NOTE,
                "definition": EQUITY_SENTENCE, "close": CLOSE,
                "not_offered": "The two-card stage of Pineapple is not offered: neither equity calculator on the site gives a labelled number for it."}

    def _seed(self, data):
        seed = data.get("seed")
        if seed in (None, ""):
            return str(secrets.randbelow(900000) + 100000)
        if type(seed) is int and not isinstance(seed, bool) and 0 <= seed < 10 ** 12:
            return str(seed)
        if type(seed) is not str or not SEED.fullmatch(seed.strip()):
            raise ValueError("The seed can be letters, digits, dots, dashes and underscores, up to 40 characters")
        return seed.strip()

    def _similar_setup(self, ref):
        if type(ref) is not dict:
            raise ValueError("Say which question to deal more of")
        run = self._run(ref.get("run"))
        n = ref.get("n")
        if type(n) is not int or type(n) is bool:
            raise ValueError("Say which question to deal more of")
        conn = self._connect(create=False)
        try:
            row = conn.execute("SELECT question_json FROM drill_answers WHERE run_id = ? AND n = ?", (run["id"], n)).fetchone()
        finally:
            conn.close()
        if row is None:
            raise ValueError("That question was not answered")
        q = json.loads(row["question_json"])
        opp = q["opponent"]
        sim = {"street": q["street"], "matchup": q["matchup"], "opponent": opp["kind"]}
        if opp["kind"] == "range":
            sim.update(role=opp["role"], width=opp["width"])
        return normalize_setup({"game": q["game"], "street": q["street"], "opponent": opp["kind"], "similar": sim, "clock": run["setup"].get("clock", 0)})

    def start(self, data):
        self._need()
        planned = data.get("count", 10)
        if type(planned) is bool or planned not in COUNTS:
            raise ValueError("count must be one of: " + ", ".join(str(c) for c in COUNTS))
        setup = self._similar_setup(data["similar"]) if data.get("similar") is not None else normalize_setup(data.get("setup"))
        seed = self._seed(data)
        if setup["opponent"] == "mine" and not setup.get("similar"):
            spots = own_spots(self.history, setup["street"], planned, seed)
            if len(spots) < MIN_MINE:
                raise ValueError(f"Only {len(spots)} of your hands reached a showdown against one shown hand at that street, so there is nothing to deal yet. "
                                 f"At least {MIN_MINE} are needed. Play or import more hands, or pick another opponent.")
            setup["spots"] = spots
            planned = len(spots)
        ident = self.history.new_session_id()
        run = {"id": ident, "created": self.history._stamp(), "finished": None, "seed": seed, "planned": planned, "setup": setup, "clock": setup["clock"]}
        first = make_question(setup, seed, 1)                    # a setup that cannot be dealt says so here, before anything is stored
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute("INSERT INTO drill_runs (id, created, finished, kind, seed, planned, timer_seconds, setup_json, version, repeat_of)"
                             " VALUES (?,?,?,?,?,?,?,?,?,?)", (ident, run["created"], None, KIND, seed, planned, setup["clock"], canonical(setup), VERSION, None))
            finally:
                conn.close()
        return {"run": self._view(run, []), "question": first, "definition": EQUITY_SENTENCE}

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
        guess = data.get("guess")
        timed_out = guess is None
        if timed_out:
            if not run["clock"]:
                raise ValueError("Give a whole number from 0 to 100")
        elif type(guess) is not int or not 0 <= guess <= 100:
            raise ValueError("Give a whole number from 0 to 100")
        millis = data.get("millis")
        if millis is not None and (type(millis) is not int or not 0 <= millis <= 36_000_000):
            raise ValueError("millis must be a whole number of milliseconds")
        q = make_question(run["setup"], run["seed"], n)           # recomputed here, never taken from the page
        t = truth_of(q)
        error = None if timed_out else error_of(guess, t["pct"])
        close = None if timed_out else abs(error) <= CLOSE
        grade = "timeout" if timed_out else "close" if close else "counted"
        detail = {"guess": guess, "true": t["pct"], "error": error, "abs_error": None if timed_out else abs(error), "basis": t["basis"], "why": t["why"],
                  "game": q["game"], "street": q["street"], "matchup": q["matchup"], "opponent": q["opponent"]["kind"], "source": q["source"],
                  "timed_out": timed_out}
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
                                 (run["id"], n, now, TYPE, q["qkey"], canonical(q), "" if timed_out else str(guess), millis, grade, None, None,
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
        out = {"n": n, "guess": guess, "timed_out": timed_out, "true": t["pct"], "error": error, "abs_error": None if timed_out else abs(error), "close": close,
               "basis": t["basis"], "why": t["why"], "question": q, "done": done, "progress": self._progress(answers, run["planned"]), "definition": EQUITY_SENTENCE}
        out["lines"] = self._reveal_lines(out)
        return out

    @staticmethod
    def _reveal_lines(out):
        if out["timed_out"]:
            return [f"Time ran out. Your share was {out['true']:.1f}%."]
        e = out["error"]
        way = "high" if e > 0 else "low"
        head = f"Your share was {out['true']:.1f}%. You guessed {out['guess']}%"
        if e == 0:
            head += ": on the number."
        else:
            head += f": {abs(e):.1f} points {way}." + (" Close: within 5 points." if out["close"] else "")
        return [head, *out["why"]]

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

    def _rows(self, conn, ident):
        out = []
        for r in conn.execute("SELECT n, question_json, detail_json FROM drill_answers WHERE run_id = ? AND type = ? ORDER BY n", (ident, TYPE)):
            q, d = json.loads(r["question_json"]), json.loads(r["detail_json"])
            out.append({"n": r["n"], "street": q["street"], "matchup": q["matchup"], "guess": d["guess"], "true": d["true"], "q": q, "d": d})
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
        score = score_rows(rows)
        questions = [{"n": r["n"], "street": r["street"], "street_name": STREET_NAMES[r["street"]], "matchup": r["matchup"], "game": r["q"]["game"],
                      "cards": r["q"]["cards"], "board": r["q"]["board"], "opponent": r["q"]["opponent"], "guess": r["guess"], "true": r["true"], "error": r["d"]["error"],
                      "close": (abs(r["d"]["error"]) <= CLOSE) if r["d"]["error"] is not None else None, "basis": r["d"]["basis"]} for r in rows]
        return {"run": self._view(run, answers), "score": score, "questions": questions, "definition": EQUITY_SENTENCE, "close": CLOSE}

    def runs(self, data=None):
        if self.history is None:
            return {"runs": []}
        conn = self._connect(create=False)
        if conn is None:
            return {"runs": []}
        try:
            out = []
            for r in conn.execute("SELECT * FROM drill_runs WHERE kind = ? ORDER BY created DESC, id DESC LIMIT 30", (KIND,)).fetchall():
                run = {"id": r["id"], "created": r["created"], "finished": r["finished"], "seed": r["seed"], "planned": r["planned"],
                       "setup": json.loads(r["setup_json"]), "clock": r["timer_seconds"]}
                rows = self._rows(conn, run["id"])
                view = self._view(run, rows)
                sc = score_rows(rows)
                view.update(mean_abs=sc["mean_abs"], signed_mean=sc["signed_mean"], scored=sc["n"])
                out.append(view)
        finally:
            conn.close()
        return {"runs": out}

    def summary(self, data=None):
        """The HUD tile: runs, the mean error over the last HUD_WINDOW questions, the signed lean, and the sample-size warning under HUD_WARN questions."""
        if self.history is None:
            return {"tile": {"show": False}}
        conn = self._connect(create=False)
        if conn is None:
            return {"tile": {"show": False}}
        try:
            runs = conn.execute("SELECT COUNT(DISTINCT run_id) FROM drill_answers WHERE type = ?", (TYPE,)).fetchone()[0]
            rows = conn.execute("SELECT detail_json FROM drill_answers WHERE type = ? AND grade != 'timeout' ORDER BY answered DESC, rowid DESC LIMIT ?",
                                (TYPE, HUD_WINDOW)).fetchall()
        finally:
            conn.close()
        errs = [json.loads(r["detail_json"])["error"] for r in rows]
        n = len(errs)
        tile = {"show": n > 0, "runs": runs, "n": n, "window": HUD_WINDOW, "mean_abs": _mean([abs(e) for e in errs]), "signed_mean": _mean(errs),
                "within5": sum(1 for e in errs if abs(e) <= CLOSE), "warning": None, "definition": EQUITY_SENTENCE}
        tile["lean"] = lean_sentence(tile["signed_mean"] if n else 0.0, n)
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
