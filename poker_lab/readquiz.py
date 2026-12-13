"""Between-hands quiz (docs/READ_QUIZ_SPEC.md): after a hand in which the person saw the flop, one question about the hand just played,
counted from the cards of that hand. It asks and it counts. It never says what the person should have done, and nothing here calls any
game or spot solved or optimal.

* Kind 1, how many hands were ahead of yours on a street you reached (`beats.analyse`).
* Kind 2, which kind of hand was ahead of yours most often (the by-type counts of the same analysis).
* Kind 3, your share against the one opponent hand the finished hand showed, worked out exactly from the cards still to come.
* Kind 4, on a street where you bet or raised: the share of hands you were ahead of and the share ahead of you.
* Kind 5, Hold'em only, against the one opponent hand the finished hand showed: "Put him on a range". It has no right option and scores nothing: after the pick it
  counts, for each of four preset ranges, the combinations, whether the hand he showed is inside, your all-in share against it and how many of it are ahead of you.

Hold'em (`beats` covers nlhe and lhe) is exact. Omaha without a low half is the sampled share, and says "about".

The answer is worked out here and kept here: `question` gives the page a payload with no figure of the answer in it, and `answer` grades from
the server's own copy, kept in memory, small and capped. Opponent cards are used only when the finished hand shows them to the person: a
showdown the person was part of, or a hand played with the cards up. Cards of players who folded in a showdown, and every card of a hand that
ended without one, are never read.
"""
import hashlib
import json
import sqlite3
import threading
from collections import Counter, OrderedDict
from datetime import timedelta, timezone
from itertools import combinations
from math import sqrt
from random import Random

from . import beats, fasteval, hands, omahaeval, rangeequity, ranges, variants
from .hands import HandError

VERSION = 1                          # bump when a number this module produces can change
KINDS = (1, 2, 3, 4, 5)
KIND_NAMES = {1: "How many beat you", 2: "Which kind beats you most", 3: "Your share against the hand shown", 4: "Value and bluff targets", 5: "Put him on a range"}
STREETS = ("flop", "turn", "river")
BOARD_LEN = {"flop": 3, "turn": 4, "river": 5}
SHARE_EDGES = (5, 15, 30, 50)
SHARE_LABELS = ("under 5%", "5 to 15%", "15 to 30%", "30 to 50%", "over 50%")
EQUITY_EDGES = (10, 25, 45, 55, 75, 90)
EQUITY_LABELS = ("under 10%", "10 to 25%", "25 to 45%", "45 to 55%", "55 to 75%", "75 to 90%", "over 90%")
MAX_BUTTONS = 5                      # kind 2: hand types offered
MAX_PENDING = 32                     # questions kept in memory waiting for an answer
MAX_MS = 3_600_000                   # an hour: a card left open overnight is not a thinking time
TILE_MINIMUM = 10                    # answered questions (last 30 days) before the HUD tile shows
GRADES = ("right", "close", "wrong", "skipped", "counted")      # kind 5 is "counted": it has no right option, so it is never right, close or wrong
HOLDEM_GAMES = ("nlhe", "lhe")       # kind 5 is for these
HEADING = "What am I getting value from? What am I bluffing out?"
WORDS = {2: "two-card", 4: "four-card", 5: "five-card", 6: "six-card"}
SUITS = {"s": "♠", "h": "♥", "d": "♦", "c": "♣"}
VALUE_PART = ("a", "ahead_of", "What share of the possible hands were you ahead of? Those are the most hands that could pay a value bet.")
BLUFF_PART = ("b", "ahead", "What share of the possible hands were ahead of you? Those are the hands a bluff has to fold out.")
GRADE_WORDS = {"right": "Right.", "close": "Close: one bucket away.", "wrong": "Not that bucket.", "skipped": "Skipped."}
GRADE_WORDS_TYPE = {"right": "Right.", "wrong": "Not that one."}


# ---------- kind 5: the preset ranges ----------
# TEACHING PRESETS, NOT MEASUREMENTS OF ANY PLAYER. These ranges, in the site's range notation (ranges.py), are round numbers chosen so a person can compare
# four named shapes of range against one board. Nobody measured what a real opponent opens, calls, 3-bets or limps with, and nothing here says what he did hold.
# Per what he did before the flop: "tight" is the top of it, "core" the middle, "wide" all of it (each at most 400 combinations, the limit of rangeequity).
PRESETS = {
    "opened": {"verb": "raise", "line": "raised before the flop",
               "tight": "QQ+, AKs, AKo",
               "core": "66+, ATs+, KJs+, QJs, JTs, AJo+, KQo",
               "wide": "22+, A2s+, K9s+, Q9s+, J9s+, T9s, 98s, 87s, 76s, 65s, A9o+, KTo+, QTo+, JTo"},
    "called": {"verb": "call with", "line": "called a raise before the flop",
               "tight": "99+, AQs+, AKo",
               "core": "66+, A9s+, KTs+, QTs+, JTs, T9s, 98s, AJo+, KQo",
               "wide": "22+, A2s+, K8s+, Q9s+, J9s+, T8s+, 97s+, 86s+, 76s, 65s, 54s, A9o+, KTo+, QTo+, JTo"},
    "threebet": {"verb": "re-raise with", "line": "re-raised before the flop",
                 "tight": "QQ+, AKs, AKo",
                 "core": "99+, AJs+, KQs, AQo+",
                 "wide": "66+, A2s+, KTs+, QJs, JTs, T9s, 98s, AJo+, KQo"},
    "limped": {"verb": "limp with", "line": "limped before the flop",
               "tight": "88+, AJs+, AQo+",
               "core": "22+, A2s+, KTs+, QTs+, JTs, T9s, 98s, 87s, AJo+, KQo",
               "wide": "22+, A2s+, K7s+, Q8s+, J8s+, T8s+, 97s+, 86s+, 76s, 65s, A7o+, K9o+, QTo+, JTo"},
}
# The four options, in the order shown: key, name, which of the preset's three notations, the narrowing rule for the board, and the rule in words.
OPTIONS5 = (
    ("strong", "Very strong only", "tight", "strong", "sets, two pair or better, overpairs"),
    ("value", "Value and strong draws", "core", "continue", "a pair, or a draw with 8 or more outs"),
    ("wide", "Anything he would {verb} before the flop", "wide", "any", None),
    ("weak", "Mostly bluffs and weak pairs", "wide", "weak", "no pair, or a pair below top pair, and nothing stronger"),
)
NARROWING = ("How the board narrows them: first each range loses the combinations that use a card on the board or one of yours. “Very strong only” keeps two pair or better that "
             "uses a card he holds, and overpairs. “Value and strong draws” keeps hands with at least a pair using a card he holds, or a straight or flush draw with 8 or more outs "
             "(there are no draws on the river). “Anything he would…” keeps everything left. “Mostly bluffs and weak pairs” keeps hands with no pair or a pair below top pair, and nothing stronger. "
             "These are teaching presets, not measurements of any player.")
RANGE_PROMPT = "Which of these best describes the hands he could have here?"
RANGE_NOTE = ("There is no right option and nothing here is scored. The four ranges are teaching presets, and every combination in a range counts as equally likely. "
              "Shares are all-in, with no more betting.")


class QuizError(HandError):
    pass


# ---------- small helpers ----------
def bucket(value, edges):
    """Index of the bucket a figure falls in: the number of edges at or below it."""
    return sum(1 for edge in edges if value >= edge)


def text(card):
    """'Ts' -> '10♠' for the card text of a prompt."""
    return ("10" if card[0] == "T" else card[0]) + SUITS.get(card[1], "")


def cards_text(cards):
    return " ".join(text(c) for c in cards)


def pct1(x):
    return round(x * 100, 1)


def _count(n):
    return f"{int(n):,}"


# ---------- the hand, as the person could see it ----------
def hand_view(history, hand_id):
    """What the quiz may know of one finished hand: the person's cards, the board, what the person did on each street and, only when the hand showed
    them, the one-or-more opponent hands. Raises HandError for a hand that is not there or not finished."""
    hid = history._hid(hand_id)
    conn = history.connect(create=False)
    row = conn.execute("SELECT session_id, game, hero_seat, status, cards_up FROM hands WHERE id = ?", (hid,)).fetchone() if conn else None
    if conn:
        conn.close()
    if row is None:
        raise HandError("Unknown hand")
    if row["status"] != "complete":
        raise HandError("That hand is not finished, so it has no question.")
    sid, game = row["session_id"], row["game"]
    out = {"hand": hid, "game": game, "covered": False, "hero": None, "hole": [], "board": [], "reached": [], "actions": {}, "live": {},
           "shown": {}, "cards_up": bool(row["cards_up"]), "log": []}
    variant = variants.VARIANTS.get(game)
    if variant is None or beats.kind_of(variant) is None or variant.door:
        out["why"] = ("The quiz is not offered for Courchevel: its first flop card is dealt before the betting, and the questions assume the whole flop arrives together."
                      if variant is not None and variant.door else
                      beats.why_not(variant) if variant is not None else "That game is not one this quiz covers.")
        return out
    played = history.load(sid, hid)["played"]
    record = history.viewable(sid, hid, False)                    # the cards of players who did not reach a showdown are removed here
    players = record["players"]
    hero = players[row["hero_seat"]]
    out.update(covered=True, hero=hero["name"], hole=list(hero["cards"]), board=list(record["board"]))
    frames = hands.replay(record, with_equity=False)["frames"]
    names = [p["name"] for p in players]
    folds = {s: [] for s in ("Preflop", "Flop", "Turn", "River")}
    taken = {s: [] for s in folds}
    for frame in frames:
        d = frame.get("decision")
        if not d:
            continue
        who = names[frame["actor"]]
        out["log"].append({"who": who, "street": d["street"].lower(), "action": d["action"], "amount": int(d["amount"] or 0), "to_call": int(d["to_call"])})    # what everyone did is public
        if d["action"] == "fold":
            folds[d["street"]].append(who)
        if who == hero["name"]:
            taken[d["street"]].append({"action": d["action"], "amount": int(d["amount"] or 0), "to_call": int(d["to_call"])})
    gone = set(folds["Preflop"])
    live_at = {}
    for street in STREETS:
        live_at[street] = [n for n in names if n not in gone]
        gone |= set(folds[street.capitalize()])
    out["reached"] = [s for s in STREETS if len(out["board"]) >= BOARD_LEN[s] and hero["name"] in live_at[s]]
    out["actions"] = {s: taken[s.capitalize()] for s in STREETS}
    out["live"] = {s: [n for n in live_at[s] if n != hero["name"]] for s in STREETS}
    folded_ever = {n for fs in folds.values() for n in fs}
    up = out["cards_up"] or bool(played.get("cards_up"))
    if up or (hero["name"] not in folded_ever and played.get("showdown")):
        for p in players:                                          # the hands the finished hand showed: those still in at a showdown the person was part of, or every hand with the cards up
            if p["name"] != hero["name"] and len(p.get("cards") or []) == variant.hole_cards and (up or p["name"] not in folded_ever):
                out["shown"][p["name"]] = list(p["cards"])
    return out


def aggressive(action):
    return action["action"] in ("bet", "raise") or (action["action"] == "all-in" and action["amount"] > action["to_call"])


# ---------- exact share against one hand ----------
def share_against(view, street, opponent):
    """Exact share of the runouts you win against `opponent` (ties count half) from `street`'s board, and for each next card the share after it.
    Returns {wins, ties, losses, runouts, pct, next: [(card, pct)]}."""
    game = beats.game_of(view["game"])
    kind = beats.kind_of(game)
    hole = beats.cards_of(view["hole"], "hole cards")
    theirs = beats.cards_of(opponent, "opponent cards")
    board = beats.cards_of(view["board"][:BOARD_LEN[street]], "board")
    used = set(hole) | set(theirs) | set(board)
    rest = [c for c in range(52) if c not in used]
    to_come = 5 - len(board)

    def rank_of(cards, full):
        if kind == "holdem":
            return fasteval.rank_hand(list(cards) + full)
        return omahaeval.high_rank(list(cards), full)

    def outcome(full):
        mine, other = rank_of(hole, full), rank_of(theirs, full)
        return 1 if mine > other else 0 if mine < other else 0.5

    wins = ties = losses = 0
    per_card = {c: [0.0, 0] for c in rest}
    for extra in combinations(rest, to_come):
        got = outcome(board + list(extra))
        wins += got == 1
        ties += got == 0.5
        losses += got == 0
        for c in extra:                                             # a runout counts for each card in it: the share after that card is dealt next
            per_card[c][0] += got
            per_card[c][1] += 1
    runouts = wins + ties + losses
    nxt = [(fasteval.card_name(c), round(v[0] / v[1] * 100, 1)) for c, v in per_card.items() if v[1]]
    return {"wins": int(wins), "ties": int(ties), "losses": int(losses), "runouts": int(runouts),
            "pct": round((wins + ties / 2) / runouts * 100, 1), "next": nxt}


# ---------- building a question ----------
def _rng(view, seed, label):
    return Random(f"readquiz|{VERSION}|{view['hand']}|{seed}|{label}")


def _qid(view, seed, kind, street):
    return hashlib.sha256(f"{VERSION}|{view['hand']}|{seed}|{kind}|{street}".encode()).hexdigest()[:16]


def _options(labels):
    return [{"value": i, "label": label} for i, label in enumerate(labels)]


def _candidates(view):
    """{kind: [streets]} the finished hand supports, before the by-type check of kind 2 (that one needs the count)."""
    if not view["covered"] or not view["reached"]:
        return {}
    out = {1: list(view["reached"]), 2: list(view["reached"])}
    three = []
    for street in view["reached"]:
        if street == "river":
            continue
        live = view["live"][street]
        if len(live) == 1 and live[0] in view["shown"]:
            three.append(street)
    if three:
        out[3] = three
    four = [s for s in view["reached"] if any(aggressive(a) for a in view["actions"][s])]
    if four:
        out[4] = four
    if view["game"] in HOLDEM_GAMES:                               # kind 5: one opponent left, his hand shown, and what he did before the flop is on record
        five = [s for s in view["reached"] if len(view["live"][s]) == 1 and view["live"][s][0] in view["shown"] and preflop_role(view, view["live"][s][0])]
        if five:
            out[5] = five
    return out


def no_question_reason(view):
    if not view["covered"]:
        return view.get("why") or "That game is not one this quiz covers."
    if not view["reached"]:
        return "You did not see the flop in that hand, so there is no question."
    return "That hand supports no question."


def _kind2_ok(spot):
    rows = spot["by_type"]
    if len(rows) < 2:
        return False
    if not spot["sampled"]:
        counts = sorted((r["count"] for r in rows), reverse=True)
        return counts[0] > counts[1]
    counts = sorted((r["pct"] * spot["sample"] / 100 for r in rows), reverse=True)
    low, high = counts[1], counts[0]
    return high - low >= 2 * sqrt(max(1.0, high + low))            # the top two are apart by more than the sample's margin


def _pick(kinds, last_kinds, rng):
    """The kind that was asked longest ago; never the same kind three times running while another is possible."""
    last = [k for k in last_kinds if k in KINDS]
    pool = sorted(kinds)
    if len(last) >= 2 and last[-1] == last[-2] and last[-1] in pool and len(pool) > 1:
        pool.remove(last[-1])
    age = {k: i for i, k in enumerate(last)}                       # later is more recent; never asked is -1
    oldest = min(age.get(k, -1) for k in pool)
    return rng.choice([k for k in pool if age.get(k, -1) == oldest])


def question(view, seed=0, last_kinds=()):
    """One question about a finished hand, or None when the hand supports none. Returns {"id", "kind", "street", "public", "private"}: `public`
    is what the page gets, `private` what grading needs (the true figures). The same hand, seed and last kinds give the same question."""
    wanted = _candidates(view)
    if not wanted:
        return None
    spots = {}

    def spot(street):
        if street not in spots:
            spots[street] = beats.analyse(view["game"], view["hole"], view["board"][:BOARD_LEN[street]])
        return spots[street]

    def build5(street):
        if street not in built5:
            base = _base(view, seed, 5, street)
            built5[street] = _kind5(view, base, _context(base, street), street)
        return built5[street]

    built5 = {}
    rng = _rng(view, seed, "pick")
    while wanted:
        kind = _pick(wanted, last_kinds, rng)
        streets = wanted[kind]
        if kind == 2:                                              # only streets where one kind is clearly the most
            streets = [s for s in streets if _kind2_ok(spot(s))]
        if kind == 5:                                              # only streets where all four ranges have combinations left on this board
            streets = [s for s in streets if build5(s) is not None]
        if not streets:
            del wanted[kind]
            continue
        street = _rng(view, seed, f"street{kind}").choice(streets)
        break
    else:
        return None
    if kind == 5:
        return build5(street)
    base = _base(view, seed, kind, street)
    context = _context(base, street)
    if kind == 3:
        return _kind3(view, base, context, street)
    analysis = spot(street)
    base["sampled"] = analysis["sampled"]
    if kind == 1:
        return _kind1(base, context, analysis)
    if kind == 2:
        return _kind2(base, context, analysis)
    return _kind4(view, base, context, street, analysis)


def _base(view, seed, kind, street):
    return {"id": _qid(view, seed, kind, street), "kind": kind, "kind_name": KIND_NAMES[kind], "street": street, "game": view["game"],
            "hand": view["hand"], "hole": list(view["hole"]), "board": list(view["board"][:BOARD_LEN[street]]), "version": VERSION}


def _context(base, street):
    return f"On the {street} ({cards_text(base['board'])}) you held {cards_text(base['hole'])}"


def _share_prompt(analysis, who):
    words = WORDS[len(analysis["hole"])]
    return f"Of the {_count(analysis['total'])} {words} hands an opponent could hold, about what share {who}?"


def _finish(base, public, private):
    return {"id": base["id"], "kind": base["kind"], "street": base["street"], "public": {**base, **public}, "private": private}


def _kind1(base, context, analysis):
    part = {"id": "a", "prompt": _share_prompt(analysis, "was ahead of you"), "options": _options(SHARE_LABELS)}
    value = analysis["ahead_pct"]
    private = {"parts": [{"id": "a", "what": "ahead", "value": value, "bucket": bucket(value, SHARE_EDGES), "labels": list(SHARE_LABELS)}],
               "analysis": analysis}
    return _finish(base, {"prompt": context + ".", "heading": None, "choose": 1, "parts": [part]}, private)


def _kind2(base, context, analysis):
    rows = analysis["by_type"]

    def weight(row):
        return row["pct"] if analysis["sampled"] else row["count"]
    top = sorted(rows, key=lambda r: (-weight(r), beats.TYPES.index(r["type"])))[:MAX_BUTTONS]
    shown = sorted(top, key=lambda r: beats.TYPES.index(r["type"]))              # button order is hand rank, not size
    labels = [r["type"] for r in shown]
    most = max(rows, key=weight)["type"]
    part = {"id": "a", "prompt": "Among the hands that were ahead of you, which kind of hand " + ("did the sample show most often?" if analysis["sampled"]
            else "had the most combinations?"), "options": _options(labels)}
    private = {"parts": [{"id": "a", "what": "type", "type": most, "index": labels.index(most), "labels": labels}], "analysis": analysis}
    return _finish(base, {"prompt": context + ".", "heading": None, "choose": 1, "parts": [part]}, private)


def _kind3(view, base, context, street):
    opponent = view["live"][street][0]
    cards = view["shown"][opponent]
    got = share_against(view, street, cards)
    left = 5 - len(base["board"])
    part = {"id": "a", "prompt": f"With {'one card' if left == 1 else 'two cards'} to come, how often did you win against {cards_text(cards)}? Ties count half.",
            "options": _options(EQUITY_LABELS)}
    private = {"parts": [{"id": "a", "what": "equity", "value": got["pct"], "bucket": bucket(got["pct"], EQUITY_EDGES), "labels": list(EQUITY_LABELS)}],
               "share": got, "against": list(cards), "to_come": left}
    return _finish({**base, "against": list(cards)}, {"prompt": context + ".", "heading": None, "choose": 1, "parts": [part], "sampled": False}, private)


def _kind4(view, base, context, street, analysis):
    verb = "raised" if any(aggressive(a) and a["to_call"] > 0 for a in view["actions"][street]) else "bet"
    behind = analysis["behind_pct"] if analysis["sampled"] else round(analysis["behind"] / analysis["total"] * 100, 1)
    parts, secret = [], []
    for pid, what, prompt in (VALUE_PART, BLUFF_PART):
        value = behind if what == "ahead_of" else analysis["ahead_pct"]
        parts.append({"id": pid, "prompt": prompt, "options": _options(SHARE_LABELS)})
        secret.append({"id": pid, "what": what, "value": value, "bucket": bucket(value, SHARE_EDGES), "labels": list(SHARE_LABELS)})
    note = "These are counted over every " + WORDS[len(analysis["hole"])] + " holding an opponent could have" + (" (a sample, so each is about)." if analysis["sampled"] else ".")
    return _finish(base, {"prompt": f"{context}, and you {verb}.", "heading": HEADING, "choose": 2, "parts": parts, "note": note}, {"parts": secret, "analysis": analysis})


# ---------- kind 5: put him on a range ----------
def preflop_role(view, who):
    """What `who` did before the flop, from the hand's own record: opened, called, threebet (a re-raise), limped; None when he did nothing there."""
    raises, role = 0, None
    for m in view["log"]:
        if m["street"] != "preflop":
            continue
        agg = aggressive(m)
        if m["who"] == who:
            if agg:
                role = "opened" if raises == 0 else "threebet"
            elif m["action"] in ("call", "all-in", "check") and role is None:
                role = "limped" if raises == 0 else "called"
        raises += agg
    return role


def opponent_line(view, who, street):
    """One sentence of what `who` did, through `street`, in the words of the record: 'He raised before the flop, bet the flop and called your turn raise.'"""
    me = view["hero"]
    phrases = []
    for st in ("preflop",) + STREETS[:STREETS.index(street) + 1]:
        aggs, last = 0, None
        for m in (m for m in view["log"] if m["street"] == st):
            agg = aggressive(m)
            if m["who"] == who:
                mine = last == me
                if st == "preflop":
                    if agg:
                        phrases.append("raised before the flop" if aggs == 0 else "re-raised before the flop" if aggs == 1 else "raised again before the flop")
                    elif m["action"] == "fold":
                        phrases.append("folded before the flop")
                    elif m["action"] == "check":
                        phrases.append("checked his option before the flop")
                    else:
                        phrases.append("limped before the flop" if aggs == 0 else "called your raise before the flop" if mine else "called a raise before the flop")
                elif agg:
                    phrases.append(f"bet the {st}" if aggs == 0 else f"raised your {st} bet" if mine and aggs == 1 else f"raised on the {st}")
                elif m["action"] == "check":
                    phrases.append(f"checked the {st}")
                elif m["action"] == "fold":
                    phrases.append(f"folded on the {st}")
                else:
                    phrases.append(f"called your {st} {'bet' if aggs == 1 else 'raise'}" if mine else f"called on the {st}")
            if agg:
                aggs += 1
                last = m["who"]
    body = phrases[0] if len(phrases) == 1 else " and ".join(phrases) if len(phrases) == 2 else ", ".join(phrases[:-1]) + ", and " + phrases[-1]
    return "He " + body + "."


def _board_category(board):
    if len(board) == 5:
        return fasteval.rank_hand(board) >> 20
    counts = sorted(Counter(c >> 2 for c in board).values(), reverse=True)
    return 7 if counts[0] == 4 else 3 if counts[0] == 3 else 2 if counts[0] == 2 and len(counts) > 1 and counts[1] == 2 else 1 if counts[0] == 2 else 0


def _traits(hole, board, board_cat):
    """What the narrowing rules ask about one two-card holding on one board: strong, weak, continues (a pair with a card of his own, or a draw of 8 or more outs)."""
    ranks = {c >> 2 for c in board}
    top = max(ranks)
    pocket = hole[0] >> 2 == hole[1] >> 2
    paired = pocket or any(c >> 2 in ranks for c in hole)
    full = fasteval.rank_hand(board + list(hole)) >> 20
    better = full > board_cat
    strong = (pocket and hole[0] >> 2 > top) or (full >= 2 and better)
    weak = not strong and not any(c >> 2 == top for c in hole)
    made = paired or (better and full >= 4)
    outs = 0
    if not made and len(board) < 5:
        used = set(board) | set(hole)
        for c in range(52):
            if c in used:
                continue
            after = fasteval.rank_hand(board + list(hole) + [c]) >> 20
            if after >= 4 and (len(board) < 4 or after > fasteval.rank_hand(board + [c]) >> 20):
                outs += 1
    return {"strong": strong, "weak": weak, "continue": made or outs >= 8, "any": True}


def range_options(role, hole, board, actual):
    """The four preset ranges for `role`, narrowed for this board: [{key, name, detail, combos, inside}], or None when one of them has no combination left or is
    past rangeequity's limit. `combos` are (high card, low card) int pairs; `inside` is whether `actual` (his shown cards) is among them."""
    preset = PRESETS[role]
    dead = set(hole) | set(board)
    board_cat = _board_category(board)
    seen = {}
    want = tuple(sorted(actual, reverse=True))
    out = []
    for key, name, which, rule, words in OPTIONS5:
        notation = preset[which]
        combos = []
        for cls in ranges.parse_range(notation):
            for a, b in fasteval.class_combos(cls):
                if a in dead or b in dead:
                    continue
                pair = (max(a, b), min(a, b))
                if pair not in seen:
                    seen[pair] = _traits(pair, board, board_cat)
                if seen[pair][rule]:
                    combos.append(pair)
        combos.sort()
        if not combos or len(combos) > rangeequity.MAX_COMBOS:
            return None
        detail = f"Before the flop: {notation}. " + (f"On this board: {words}." if words else "No narrowing for the board.")
        out.append({"key": key, "name": name.format(verb=preset["verb"]), "detail": detail, "combos": combos, "inside": want in combos})
    return out


def _kind5(view, base, context, street):
    opponent = view["live"][street][0]
    actual = beats.cards_of(view["shown"][opponent], "opponent cards")
    hole, board = beats.cards_of(view["hole"], "hole cards"), beats.cards_of(base["board"], "board")
    options = range_options(preflop_role(view, opponent), hole, board, actual)
    if options is None:
        return None
    part = {"id": "a", "prompt": RANGE_PROMPT, "options": [{"value": i, "label": o["name"], "detail": o["detail"]} for i, o in enumerate(options)]}
    private = {"parts": [{"id": "a", "what": "range", "labels": [o["key"] for o in options]}], "options": options, "actual": view["shown"][opponent],
               "hole": hole, "board": board}
    public = {"prompt": context + ".", "line": opponent_line(view, opponent, street), "heading": None, "choose": 1, "parts": [part], "note": NARROWING + " " + RANGE_NOTE,
              "sampled": False}
    return _finish(base, public, private)


def _reveal5(q, picked):
    """The counts shown after the pick: for every option, its combinations, whether his shown hand is inside, your all-in share and how many of it are ahead of you."""
    private = q["private"]
    hole, board = private["hole"], private["board"]
    rows = []
    for i, o in enumerate(private["options"]):
        ahead, tied, behind, _, _ = beats.count_holdem(hole, board, [(a, b, 1.0) for a, b in o["combos"]])
        row = {"key": o["key"], "name": o["name"], "detail": o["detail"], "picked": i == picked, "combos": len(o["combos"]), "inside": o["inside"],
               "ahead": int(ahead), "tied": int(tied), "behind": int(behind), "equity": None, "equity_error": None}
        try:
            got = rangeequity.equity(None, {fasteval.hand_class(a, b): 1.0 for a, b in o["combos"]}, beats.names(board), 0, hero=list(hole), combos_b=o["combos"])
            row["equity"] = {"pct": round(got["equity"]["a"] * 100, 1), "method": got["method"], "exact": got["exact"], "samples": got["samples"],
                             "se_pct": round(got["se"] * 100, 2), "note": got["note"]}
        except ValueError as exc:
            row["equity_error"] = str(exc)
        rows.append(row)
    return rows


def _grade5(q, answer):
    private = q["private"]
    choice = clean_choice(q, answer)
    rows = _reveal5(q, choice[0])
    picked = rows[choice[0]]
    inside = [r["name"] for r in rows if r["inside"]]
    shown = cards_text(private["actual"])
    if not inside:
        says = f"The hand he showed, {shown}, was inside none of the {len(rows)} ranges."
    elif len(inside) == len(rows):
        says = f"The hand he showed, {shown}, was inside all {len(rows)} ranges."
    else:
        says = f"The hand he showed, {shown}, was inside {len(inside)} of the {len(rows)} ranges: " + ("; ".join(inside)) + "."
    return {"id": q["id"], "kind": 5, "street": q["street"], "grade": "counted", "choice": choice,
            "truth": [{"id": "a", "what": "range", "option": picked["key"], "value": "inside" if picked["inside"] else "outside"}], "parts": [],
            "words": "Counted, not scored: there is no right option here.", "lines": [f"You picked “{picked['name']}”. His hand was {'inside' if picked['inside'] else 'outside'} it.", says],
            "by_type": [], "helped": [], "sampled": False, "shown": list(private["actual"]), "ranges": rows,
            "note": "Each range counts every combination in it as equally likely, and the shares are all-in with no more betting. The ranges are teaching presets, not measurements of any player."}


# ---------- grading ----------
def _part_grade(part, chosen):
    if part["what"] == "type":
        return "right" if chosen == part["index"] else "wrong"
    gap = abs(chosen - part["bucket"])
    return "right" if gap == 0 else "close" if gap == 1 else "wrong"


def _overall(grades):
    return "wrong" if "wrong" in grades else "close" if "close" in grades else "right"


def clean_choice(q, answer):
    """The list of button numbers of an answer (one per part), or ValueError."""
    if type(answer) is not dict:
        raise QuizError("An answer is a JSON object")
    parts = q["private"]["parts"]
    choice = answer.get("choice", answer.get("choices"))
    if type(choice) is int:
        choice = [choice]
    if type(choice) is not list or len(choice) != len(parts) or any(type(c) is not int for c in choice):
        raise QuizError("Choose a button for each part of the question")
    for c, part in zip(choice, parts):
        if not 0 <= c < len(part["labels"]):
            raise QuizError("That is not one of the buttons")
    return choice


def grade(q, answer):
    """Grade an answer: {"choice": n} (kind 4: a list of two) or {"skip": true}. Returns the result the page shows after answering. Raises QuizError
    for an answer that is not one of the question's buttons."""
    private = q["private"]
    if type(answer) is dict and answer.get("skip") is True:
        return {"id": q["id"], "kind": q["kind"], "street": q["street"], "grade": "skipped", "choice": [], "truth": _truth(private), "parts": []}
    if q["kind"] == 5:
        return _grade5(q, answer)
    choice = clean_choice(q, answer)
    rows, grades = [], []
    for c, part in zip(choice, private["parts"]):
        g = _part_grade(part, c)
        grades.append(g)
        row = {"id": part["id"], "what": part["what"], "grade": g, "chosen": part["labels"][c], "true": part["labels"][part["index"] if part["what"] == "type" else part["bucket"]],
               "words": (GRADE_WORDS_TYPE if part["what"] == "type" else GRADE_WORDS)[g]}
        if part["what"] != "type":
            row.update(value=part["value"], direction="exact" if c == part["bucket"] else "low" if c < part["bucket"] else "high")
        rows.append(row)
    result = {"id": q["id"], "kind": q["kind"], "street": q["street"], "grade": _overall(grades), "choice": choice, "truth": _truth(private), "parts": rows}
    result["words"] = GRADE_WORDS[result["grade"]] if q["kind"] != 2 else GRADE_WORDS_TYPE[result["grade"]]
    result.update(_detail(q))
    return result


def _truth(private):
    return [{k: v for k, v in part.items() if k != "labels"} for part in private["parts"]]


def _detail(q):
    """The figures, the by-type breakdown and the one sentence about what the count assumes."""
    private = q["private"]
    if q["kind"] == 3:
        got = private["share"]
        before = got["pct"]
        helped = sorted((c for c, after in got["next"] if after > before), key=lambda c: (-fasteval.RANK_CHARS.index(c[0]), c[1]))
        lines = [f"Against {cards_text(private['against'])} you won {got['pct']}% of the time (ties count half): {_count(got['wins'])} runouts won, "
                 f"{_count(got['ties'])} tied and {_count(got['losses'])} lost, of {_count(got['runouts'])}."]
        lines.append(f"{len(helped)} of the {len(got['next'])} possible next cards raised your share above {before}%." if helped else
                     f"None of the {len(got['next'])} possible next cards raised your share above {before}%.")
        return {"lines": lines, "by_type": [], "helped": [{"card": c, "text": text(c)} for c in helped], "sampled": False,
                "note": "This share treats every unseen card as equally likely to come, and says nothing about how either hand was played."}
    analysis = private["analysis"]
    words = WORDS[len(analysis["hole"])]
    if analysis["sampled"]:
        lines = [f"About {analysis['ahead_pct']}% of possible hands were ahead of you (a sample of {_count(analysis['sample'])} of {_count(analysis['total'])} holdings, "
                 f"about ±{2 * analysis['se_pct']:.1f} points). About {analysis['behind_pct']}% were behind you and about {analysis['tied_pct']}% level."]
    else:
        lines = [f"{_count(analysis['ahead'])} of {_count(analysis['total'])} possible hands were ahead of you ({analysis['ahead_pct']}%). "
                 f"You were ahead of {_count(analysis['behind'])} ({round(analysis['behind'] / analysis['total'] * 100, 1)}%) and level with {_count(analysis['tied'])}."]
    return {"lines": lines, "by_type": analysis["by_type"], "helped": [], "sampled": analysis["sampled"],
            "note": f"This count treats every {words} holding as equally likely, including hands nobody would play that way."}


# ---------- the service: routes, memory and storage ----------
def _clean_hand(value):
    if value is not None and type(value) is not str:
        raise QuizError("hand must be a hand id")
    return value


class ReadQuizService:
    """The quiz of one `played.db`: questions kept in memory until answered (capped), answers stored in `read_quiz`. `clock` returns an aware
    datetime (the history's clock by default)."""

    def __init__(self, history, clock=None):
        self.history = history
        self.clock = clock or history.clock
        self.pending = OrderedDict()                              # question id -> {"q", "asked"}
        self.lock = threading.Lock()

    def _ms(self):
        return int(self.clock().timestamp() * 1000)

    def _rows(self, sql, args=()):
        conn = self.history.connect(create=False)
        if conn is None:
            return []
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    # ---- question
    def last_hand(self):
        rows = self._rows("SELECT id FROM hands WHERE source = 'play' AND status = 'complete' ORDER BY played_at DESC, rowid DESC LIMIT 1")
        return rows[0]["id"] if rows else None

    def last_kinds(self):
        rows = self._rows("SELECT kind FROM read_quiz ORDER BY answered DESC, rowid DESC LIMIT 6")
        return [r["kind"] for r in reversed(rows)]

    def question(self, data):
        seed = data.get("seed", 0)
        if type(seed) is not int or not 0 <= seed < 2 ** 31:
            raise QuizError("seed must be a whole number from 0 to 2^31 - 1")
        hid = _clean_hand(data.get("hand")) or self.last_hand()
        if hid is None:
            return {"question": None, "reason": "There is no finished hand yet."}
        view = hand_view(self.history, hid)
        if self._rows("SELECT 1 FROM read_quiz WHERE hand_id = ?", (hid,)):
            return {"question": None, "reason": "This hand's question was already answered or skipped."}
        q = question(view, seed, self.last_kinds())
        if q is None:
            return {"question": None, "reason": no_question_reason(view)}
        with self.lock:
            self.pending[q["id"]] = {"q": q, "asked": self._ms()}
            self.pending.move_to_end(q["id"])
            while len(self.pending) > MAX_PENDING:
                self.pending.popitem(last=False)
        return {"question": q["public"], "reason": None}

    # ---- answer
    def answer(self, data):
        qid = data.get("id")
        if type(qid) is not str:
            raise QuizError("id must be the id of a question")
        with self.lock:
            held = self.pending.get(qid)
        if held is None:
            raise QuizError("That question is no longer available. It may already have been answered, or the server was restarted.")
        q = held["q"]
        result = grade(q, data)                                    # a bad choice raises here and the question stays open
        ms = max(0, min(MAX_MS, self._ms() - held["asked"]))
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute("INSERT INTO read_quiz (id, answered, hand_id, game, kind, street, choice_json, truth_json, grade, ms) VALUES (?,?,?,?,?,?,?,?,?,?)",
                             (q["id"], self.history._stamp(), q["public"]["hand"], q["public"]["game"], q["kind"], q["street"],
                              json.dumps(result["choice"]), json.dumps(result["truth"]), result["grade"], ms))
            except sqlite3.IntegrityError:
                raise QuizError("That hand is no longer stored, or this question was already answered.") from None
            finally:
                conn.close()
        with self.lock:
            self.pending.pop(qid, None)
        if result["grade"] == "skipped":
            return {"result": {"id": q["id"], "grade": "skipped"}}
        return {"result": result}

    # ---- summary
    def summary(self, data=None):
        now = self.clock()
        cuts = {"all": None, "7d": now - timedelta(days=7), "30d": now - timedelta(days=30)}
        rows = self._rows("SELECT kind, street, grade, choice_json, truth_json, answered FROM read_quiz ORDER BY answered")
        windows = {}
        for name, cut in cuts.items():
            stamp = cut.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if cut else ""
            windows[name] = _window([r for r in rows if r["answered"] >= stamp])
        thirty = windows["30d"]
        picked, inside = thirty["range"]["picked"], thirty["range"]["inside"]
        tile = {"show": thirty["answered"] >= TILE_MINIMUM or picked >= TILE_MINIMUM, "counts": thirty["answered"] >= TILE_MINIMUM, "minimum": TILE_MINIMUM, "days": 30,
                "answered": thirty["answered"], "right": thirty["right"], "close": thirty["close"], "wrong": thirty["wrong"], "skipped": thirty["skipped"],
                "sentence": thirty["direction"]["sentence"], "range_picked": picked, "range_inside": inside,
                "range_sentence": f"His hand was inside the range you picked {inside} of {picked} times." if picked else None}
        return {"windows": windows, "tile": tile, "rule": SUMMARY_RULE}

    def handle(self, path, data):
        name = path[len("/api/readquiz/"):]
        if type(data) is not dict:
            raise QuizError("A JSON object is needed")
        if name == "question":
            return self.question(data)
        if name == "answer":
            return self.answer(data)
        if name == "summary":
            return self.summary(data)
        raise ValueError("Unknown operation")


SUMMARY_RULE = ("Counted from the questions you answered or skipped after your own hands. A guess is right when it is in the true bucket and close when it is "
                "one bucket away. Which way a guess missed is counted only for the questions that ask for a share.")


def _blank():
    return {"answered": 0, "right": 0, "close": 0, "wrong": 0, "skipped": 0, "counted": 0}


def _tally(into, grade):
    into[grade] += 1
    if grade not in ("skipped", "counted"):                         # "counted" is a range pick (kind 5): it is neither right nor wrong, so it is not an answer to grade
        into["answered"] += 1


def _window(rows):
    total, kinds, streets = _blank(), {k: _blank() for k in KINDS}, {s: _blank() for s in STREETS}
    way = {"ahead": {"too_low": 0, "too_high": 0, "exact": 0}, "ahead_of": {"too_low": 0, "too_high": 0, "exact": 0}, "equity": {"too_low": 0, "too_high": 0, "exact": 0}}
    by_street = {s: {"too_low": 0, "too_high": 0, "exact": 0} for s in STREETS}
    picks = {"picked": 0, "inside": 0}
    for r in rows:
        for into in (total, kinds[r["kind"]], streets[r["street"]]):
            _tally(into, r["grade"])
        if r["grade"] == "skipped":
            continue
        choice, truth = json.loads(r["choice_json"]), json.loads(r["truth_json"])
        if r["grade"] == "counted":
            picks["picked"] += 1
            picks["inside"] += bool(truth and truth[0].get("value") == "inside")
            continue
        for c, part in zip(choice, truth):
            if "bucket" not in part:
                continue
            key = "exact" if c == part["bucket"] else "too_low" if c < part["bucket"] else "too_high"
            way[part["what"]][key] += 1
            if part["what"] == "ahead":
                by_street[r["street"]][key] += 1
    shares = way["ahead"]
    sentence = None
    n = sum(shares.values())
    if n >= 5:
        sentence = (f"On the questions about hands that were ahead of you, your guess was too low {shares['too_low']} times, too high {shares['too_high']} times "
                    f"and in the right bucket {shares['exact']} times.")
        for street in STREETS:
            s = by_street[street]
            missed = s["too_low"] + s["too_high"]
            if missed >= 5 and max(s["too_low"], s["too_high"]) >= 0.7 * missed:
                side = "low" if s["too_low"] > s["too_high"] else "high"
                sentence += f" On the {street}, {max(s['too_low'], s['too_high'])} of {missed} misses were too {side}."
    return {"questions": total["answered"] + total["skipped"] + total["counted"], **total, "range": picks, "by_kind": [{"kind": k, "name": KIND_NAMES[k], **kinds[k]} for k in KINDS],
            "by_street": [{"street": s, **streets[s]} for s in STREETS],
            "direction": {"hands_ahead_of_you": shares, "hands_you_were_ahead_of": way["ahead_of"], "share_against_hand_shown": way["equity"],
                          "hands_ahead_of_you_by_street": by_street, "sentence": sentence}}
