"""Which hands are worth studying (docs/HUD_SPEC.md, stage D). A pure, versioned function of one stored hand: `score(record, ...)` gives a list of
reasons, each a plain statement of a fact in the record with its points, and the points add up to the score. A hand is listed when the score
reaches THRESHOLD. The same record always gives the same answer: no clock, no random numbers, nothing from outside the arguments.

Every reason is something the record shows exactly. These were left out because the stored record cannot support them (and the words that
would judge play are never used): a pot size for a hand that ended in a bet or raise (the uncalled part is not in the record), a "bluff" (a
bet that lost at showdown is shown as that, not as a bluff), the winning hand's class in low and short-deck games (the class names mean
something else there), a bubble when the event's paid places are not stored with the hand, and a lead change when a hand did not reach the
river with every live hand shown.
"""
from . import hands, handmath

VERSION = 1
THRESHOLD = 3
RARE = ("Full house", "Four of a kind", "Straight flush")
HIGH_TYPES = ("StandardHighHand", "OmahaHoldemHand")             # games whose best hand is the usual high hand
POT_RATIO = (0.5, 1.0)                                           # the pot as a share of every chip at the table when the hand began: 2 points, then 3 points
BIG_FOLD = 1.0                                                   # a fold facing a bet at least the size of the pot already in the middle

REASONS = {
    "allin": "A player was all in.",
    "showdown": "The hand went to showdown.",
    "pot": "The pot held a large share of the chips that were at the table.",
    "rare": "The winning hand was a full house or better.",
    "lead": "The player who was ahead after the turn did not win.",
    "river": "A river bet was called and the bettor lost at showdown.",
    "fold": "A player with shown cards folded to a bet at least the size of the pot.",
    "maths": "Decision maths flagged a decision.",
    "final": "Everyone left in the tournament was in the hand.",
    "bubble": "The tournament was on the bubble.",
    "bust": "A player lost the whole stack in a tournament hand.",
}
RULE = ("A hand scores the points of its reasons: all in 2, showdown 1, pot at least half the chips at the table 2 (all of them 3), winning full house or better 2, "
        "lead change on the river 2, river bet called and lost 2, shown cards folded to a pot-sized bet 2, Decision maths flag 2, last players of a tournament 1, "
        "bubble 2, bust-out 2. It is listed from %d points. Version %d." % (THRESHOLD, VERSION))
LEFT_OUT = (
    "Pot size for a hand that ended in a bet or raise: the uncalled part of the bet is not in the record.",
    "A called river bluff as such: a river bet that was called and lost is listed, but whether it was a bluff is not in the record.",
    "The winning hand's class in low, hi-lo and short-deck games: the class names do not rank the same way there.",
    "The bubble when the event's paid places are not stored with the hand (they are only stored once the event has finished).",
    "A lead change on the last card when the hand did not reach the river, or a live hand was not shown.",
)


def _round(x, d=2):
    return round(x + 1e-9, d)


def _facts(record):
    out = hands.replay(record, with_equity=False)
    seats = record["players"]
    decisions = []
    for index, frame in enumerate(out["frames"]):
        d = frame.get("decision")
        if d:
            decisions.append({**d, "frame": index, "name": seats[frame["actor"]]["name"], "street": d["street"]})
    return out, decisions


def _pot(out, decisions):
    """The pot that was contested, when the record shows it exactly: a hand that went to showdown ends in a check or a call."""
    if not decisions or not (out["summary"] or {}).get("showdown"):
        return None
    last = decisions[-1]
    if last["action"] == "call":
        return last["pot_before"] + last["amount"]
    if last["action"] == "check":
        return last["pot_before"]
    return None


def _lead(record, out):
    """(ahead on the turn, share, winner, winner's share) when the hand reached a showdown, every live hand was shown and the river card
    changed who was ahead. Counted over every river card (an exact count, no sampling)."""
    summary = out["summary"] or {}
    if not summary.get("showdown") or len(record["board"]) != 5 or hands.variant_of(record).family != "board":
        return None
    frame = next((f for f in reversed(out["frames"]) if len(f["board"]) == 4), None)
    if frame is None:
        return None
    live = [p for p in frame["players"] if not p["folded"]]
    if len(live) < 2 or any(len(p["cards"]) != hands.variant_of(record).hole_cards or "??" in p["cards"] for p in live):
        return None
    from pokerkit import Card
    variant = hands.variant_of(record)
    hole = {p["name"]: list(Card.parse("".join(p["cards"]))) for p in live}
    dead = [c for p in frame["players"] if p["folded"] for c in Card.parse("".join(p["cards"]))] if all(p["cards"] for p in frame["players"] if p["folded"]) else None
    if dead is None:
        return None
    result = handmath.known_equity(variant, hole, list(Card.parse("".join(frame["board"]))), dead, handmath.Budget(), 0)
    if not result.get("exact"):
        return None
    shares = {s["name"]: s["share"] for s in result["shares"]}
    ranked = sorted(shares.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None                                           # nobody was ahead
    leader, share = ranked[0]
    winners = summary["winners"]
    if leader in winners:
        return None
    won = max(winners, key=lambda n: (shares.get(n, 0), n))
    return leader, share, won, shares.get(won, 0)


def _river_bet(decisions, winners, showdown):
    if not showdown:
        return None
    river = [d for d in decisions if d["street"] == "River"]
    bets = [i for i, d in enumerate(river) if d["action"] in ("bet", "raise", "all-in")]
    if not bets:
        return None
    last = bets[-1]
    if not any(d["action"] == "call" for d in river[last + 1:]):
        return None
    who = river[last]["name"]
    return who if who not in winners else None


def _big_fold(record, decisions):
    shown = {p["name"] for p in record["players"] if p["cards"] and "??" not in p["cards"]}
    for d in decisions:
        if d["action"] != "fold" or d["street"] == "Preflop" or d["name"] not in shown or d["to_call"] <= 0:
            continue
        middle = d["pot_before"] - d["to_call"]
        if middle > 0 and d["to_call"] >= BIG_FOLD * middle:
            return d["name"], _round(d["to_call"] * 100.0 / middle, 0)
    return None


def score(record, tournament=None, evaluation=None):
    """The score of one hand record (as a viewer would get it: cards of players who folded without a showdown are not in it).
    `tournament`: {"players_left", "field"} and optionally "paid" (places paid) for a hand of an event; `evaluation`: the Decision maths summary
    of the hand ({"flags", "paid", "folded_ahead"}) when it has been worked out. Returns {"version", "points", "listed", "reasons", "keys"}."""
    out, decisions = _facts(record)
    summary = out["summary"] or {}
    showdown = bool(summary.get("showdown"))
    winners = summary.get("winners") or []
    reasons = []

    def add(key, points, text):
        reasons.append({"key": key, "points": points, "text": text})

    allin = sorted({d["name"] for d in decisions if d["all_in"]})
    if allin:
        add("allin", 2, f"{allin[0]} was all in." if len(allin) == 1 else f"{len(allin)} players were all in: {', '.join(allin)}.")
    if showdown:
        add("showdown", 1, "The hand went to showdown.")
    pot = _pot(out, decisions)
    if pot is not None:
        chips = sum(p["stack"] for p in record["players"])
        ratio = pot / chips if chips else 0
        if ratio >= POT_RATIO[0]:
            big = record["blinds"]["big"]
            add("pot", 3 if ratio >= POT_RATIO[1] else 2,
                f"The pot held {int(_round(ratio * 100, 0))}% of the chips that were at the table at the start ({_round(pot / big, 1):g} big blinds).")
    variant = hands.variant_of(record)
    if showdown and variant.hand_types and variant.hand_types[0].__name__ in HIGH_TYPES and "High hand" in (summary.get("pots") or []):
        rare = sorted({f"{p['name']} won with a {x['label'].lower()}" for p in summary["hands"] if p["name"] in winners for x in p["hands"] if x["label"] in RARE})
        if rare:
            add("rare", 2, "; ".join(rare) + ".")
    lead = _lead(record, out)
    if lead:
        add("lead", 2, f"After the turn {lead[0]} was ahead with {_round(lead[1] * 100, 1)}% of the pot against {_round(lead[3] * 100, 1)}% for {lead[2]}; {lead[2]} won.")
    bettor = _river_bet(decisions, winners, showdown)
    if bettor:
        add("river", 2, f"{bettor} bet or raised on the river, was called and lost at showdown.")
    fold = _big_fold(record, decisions)
    if fold:
        add("fold", 2, f"{fold[0]} folded to a bet of {int(fold[1])}% of the pot, with the cards shown.")
    if evaluation and evaluation.get("flags"):
        n = evaluation["flags"]
        add("maths", 2, f"Decision maths flagged {n} decision{'s' if n != 1 else ''}: {evaluation.get('paid', 0)} paid, {evaluation.get('folded_ahead', 0)} folded ahead.")
    if tournament:
        left, seats = tournament.get("players_left"), len(record["players"])
        if isinstance(left, int) and left >= 2 and left == seats:
            add("final", 1, "Heads-up: the last two players of the event." if left == 2 else f"The last {left} players of the event were in the hand.")
        paid = tournament.get("paid")
        if isinstance(left, int) and isinstance(paid, int) and paid >= 1 and left == paid + 1:
            add("bubble", 2, f"{left} players were left and {paid} places were paid.")
        pay = summary.get("payoffs") or {}
        stacks = {p["name"]: p["stack"] for p in record["players"]}
        busted = sorted(n for n, v in pay.items() if stacks.get(n) and v == -stacks[n])
        if busted:
            add("bust", 2, f"{', '.join(busted)} lost the whole stack in this hand.")
    points = sum(r["points"] for r in reasons)
    return {"version": VERSION, "points": points, "listed": points >= THRESHOLD, "reasons": reasons, "keys": [r["key"] for r in reasons]}


def line(handle, result, just=False):
    """The one line of the feed: "<handle> played a hand: <reasons>"."""
    verb = "just played" if just else "played"
    return f"{handle} {verb} a hand. " + " ".join(r["text"] for r in result["reasons"])
