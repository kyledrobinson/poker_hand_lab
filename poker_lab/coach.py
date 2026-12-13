"""Study coach (docs/STUDY_COACH_SPEC.md): where the person's own stored decisions differed from named yardsticks the site already computes.

There is no ground truth for how to play most of these games, so nothing here says what was right, wrong or best. A finding is always "where your
play differed from a NAMED yardstick, how often, on how many opportunities, with what confidence, and what that is estimated to have cost by that
yardstick when the yardstick gives a cost". Results (winning or losing) are never evidence: no yardstick below reads a result. Small samples are
labelled and rank low. Everything is a pure, versioned function of stored rows (`analyse`), with a digest like the other statistics.

Reuse, not parallel versions. The numbers come from the modules that already compute them:
  price against equity   leaks.extract_record via played.evaluate_hand (the stored Decision maths: flags, equity, pot odds, call EV), leaks' bucket rules
  your own chart         played.chart_check (the same mapping off_chart uses) over charts.lookup
  push/fold, ICM         pushfold.solve and icmpushfold.solve (the tools' own stack limits and edges)
  stored solves          solvejobs.SolveManager.overlay (the stored solved line laid over the hand)
  draw games             drawmath.options and the bots' draw rule (drawmath.frame_context)
Where a yardstick cannot be applied exactly to a kind of hand it is left out for that kind (LEFT_OUT says which and why).
"""
import hashlib
import json
import math
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone

from . import charts as charts_module
from . import drawmath, handmath, hands as hands_module, icmpushfold, journal as journal_module, leaks, played, pushfold, vision
from .hands import HandError
from .ranges import CLASSES

COACH_VERSION = 1
FACTS_VERSION = 1                 # bump when the cached per-hand facts (push/fold, ICM, draws) can change
TOP = 5                           # areas to work on shown first
MAX_AREAS = 12
MAX_EXAMPLES = 5
MIN_DIFFER = 2                    # a finding needs the play to have differed at least this many times ...
MIN_RATE = 10.0                   # ... and in at least this percent of the opportunities, or it is listed under what held up
HELD_MIN = 5                      # opportunities needed before "held up" is said
PLAN_MIN = 10                     # opportunities an area needs before a study plan item is built from it
PRICE_MARGIN = {"known": 5.0, "random": 10.0, "visible": 10.0}     # percentage points: see YARDSTICKS["price"]
CHART_MIN = 0.05                  # the chart gives the action taken less than this weight: it differs
SOLVE_FREQ = 0.05                 # the stored solve takes the action taken less often than this: it differs
SHOVE_FREQ = 0.2                  # the shove-or-fold game takes the action taken less often than this: it differs (the line the Drills grading uses)
DRAW_MARGIN = 10.0                # points of chance of the game's broadest named target another option had over the option taken
STACK_BANDS = ((1, 5), (5, 10), (10, 15), (15, 20), (20, 25))
BIG_LOSS_BB = 30
AFTER_HANDS = 10
GAME_KEY = re.compile(r"[A-Za-z0-9_.\-]{1,40}")

CONFIDENCE = (                    # (opportunities below, key, label, rank weight, plain statement)
    (10, "very-small", "Very small sample", 0.1, "Under 10 opportunities: too few to conclude anything."),
    (30, "small", "Small sample", 0.3, "10 to 29 opportunities: a hint, not a pattern."),
    (100, "moderate", "Moderate sample", 0.7, "30 to 99 opportunities: worth watching."),
    (None, "larger", "Larger sample", 1.0, "100 or more opportunities."),
)
CONFIDENCE_RULE = ("Confidence comes from the number of opportunities only: under 10 very small, under 30 small, under 100 moderate, 100 or more larger. "
                   "Areas are ranked by the share of opportunities that differed times a weight for the sample size (0.1, 0.3, 0.7, 1.0), "
                   "so a small sample ranks below a large one with the same rate.")
LISTING_RULE = (f"An area is listed when the play differed at least {MIN_DIFFER} times and in at least {MIN_RATE:g}% of the opportunities. "
                f"With {HELD_MIN} or more opportunities and less than that, it is listed under what held up.")

YARDSTICKS = {
    "price": {
        "name": "price against equity (Decision maths)",
        "definition": ("For a call or a fold facing a bet after the flop (or in a draw or stud round), the price to call as a share of the pot against the "
                       "hand's equity: against the hands actually held when they were shown, else against random hands, else against the cards showing."),
        "limits": ("Pot odds and equity arithmetic only: it ignores future betting and the ranges the players hold. Equity against the hands held uses the "
                   "opponent's real cards, which you could not see. Equity against random hands is generous to a fold, because a bet usually means more than a "
                   "random hand. A decision counts as differing when the equity and the price are more than 5 points apart (against the hands held) or "
                   "more than 10 points apart (sampled against random hands or the cards showing), the margin of a sampled estimate. Preflop decisions are left out."),
    },
    "chart": {
        "name": "your own preflop chart",
        "definition": ("The chart set marked 'Use at the table': what it gives the action you took in the same heads-up spot, for the hand you held. "
                       "It differs when the chart gives that action less than 5%."),
        "limits": ("A chart is your own plan, not a solved answer, so there is no cost figure. Only heads-up No-Limit Hold'em hands at the chart's stack depth are "
                   "compared, and only the first preflop action (button/small blind opens, big blind answers an open-raise)."),
    },
    "pushfold": {
        "name": "the solved heads-up shove-or-fold game",
        "definition": ("Heads-up, the small blind may only shove or fold and the big blind may only call or fold (pushfold.py), for the stack depth of the hand "
                       "(rounded to the nearest half big blind, 1 to 25 bb). It differs when that game takes the action you took less than 20% of the time with your hand."),
        "limits": ("This is a model with no other bet size, not Hold'em. Hands where you did something the model does not have (limp or a smaller raise) are not "
                   "compared and are counted apart. The EV difference is the tool's own figure, in big blinds, for your hand against the model's other side."),
    },
    "icm": {
        "name": "the ICM shove-or-fold model",
        "definition": ("The two-player shove-or-fold game under the Malmuth-Harville model with everyone else folding (icmpushfold.py), for final-table hands "
                       "with three or more players where every player left was at the table and the event's prizes are stored. It differs when the model takes "
                       "the action you took less than 20% of the time with your hand."),
        "limits": ("A model of prize equity, not a ruling on how to play the hand. The EV difference is the tool's figure in shares of the prize pool, so it is shown as a "
                   "percent of the pool."),
    },
    "solve": {
        "name": "your stored solves",
        "definition": ("For hands you solved on the Solver tab (a finished or stopped solve with the hand's own line): the solved strategy for your exact hand "
                       "at each of your decisions. It differs when the solve takes the action you took less than 5% of the time."),
        "limits": ("A solve is for the two ranges and bet sizes that were entered, which are assumptions, and it is exploitable by the amount shown. A difference "
                   "smaller than that amount is shown as too close to call and not counted. Re-solved sub-trees and locked solves have no hand laid over them and are not used."),
    },
    "draw": {
        "name": "the exact draw chances (Draw maths)",
        "definition": ("For a draw decision in 2-7 Triple Draw, Badugi, Badacey or Badeucy: the chance of reaching the game's broadest named target (counted exactly "
                       "over the cards you could not see) for the discard you made against the other listed options. It differs when another option had at least "
                       "10 points more chance."),
        "limits": ("One draw at a time: it does not weigh later draws, the pot or what opponents hold, and nobody has solved these games. A simulated chance is "
                   "compared only when the gap is larger than the sum of both margins."),
    },
    "botrule": {
        "name": "the built-in bots' draw rule",
        "definition": "What the bots at this site's tables would keep and throw from the same hand (drawmath.bots_discard): a stated rule of thumb.",
        "limits": "A rule of thumb that the site's bots follow. It is not a solution and does not say what is best.",
    },
}
LEFT_OUT = (
    "Price against equity is not applied to preflop decisions (the arithmetic ignores the betting still to come, which matters most there), to hands without a stored "
    "Decision maths result, or to games where equity is not worked out (draw games).",
    "Your own preflop chart is applied only to heads-up No-Limit Hold'em hands at the stack depth of the marked chart set, for the first preflop action. "
    "Ring and six-max hands are not compared because the chart spots do not map exactly to them.",
    "Push/fold is applied only to heads-up No-Limit Hold'em hands with 1 to 25 big blinds (blinds in the ratio 1 to 2, ante up to half a big blind) where the "
    "small blind shoved or folded, or the big blind faced a shove. Limps and small raises are outside the model.",
    "ICM shove-or-fold is applied only to tournament hands of three or more players where every player left was at the table, the others folded before the small blind "
    "acted and the event's prizes are stored (they are stored once the event has finished).",
    "Stored solves are used only for hands solved from the hand viewer (not re-solves or locked solves) and only for decisions the solve's tree holds exactly.",
    "Draw yardsticks are applied only to the four shipped draw games. A designed draw game is not compared.",
    "Estimated costs are given only where the yardstick gives one: chips of expected value for price against equity, big blinds for the shove-or-fold game and "
    "stored solves, share of the prize pool for ICM. Charts and the bots' rule give none. Rotation hands and games without a big blind have no cost figure.",
)
JUDGEMENT_NOTE = ("Plain counts with no yardstick behind them. They are not ranked and say nothing about how well you played: they are here for your own "
                  "judgement, each with the number of hands it is based on.")


# ---------------------------------------------------------------- small pure helpers
def canonical(value):
    return played.canonical(value)


def rate_of(count, total):
    return round(count * 100.0 / total, 1) if total else None


def wilson(count, total, z=1.96):
    """95% Wilson score interval for a share, in percent (None when there are no opportunities)."""
    if not total:
        return None
    p = count / total
    d = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / d
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / d
    return [round(max(0.0, centre - half) * 100, 1), round(min(1.0, centre + half) * 100, 1)]


def confidence_of(n):
    for below, key, label, weight, text in CONFIDENCE:
        if below is None or n < below:
            return {"key": key, "label": label, "weight": weight, "text": text, "n": n}
    raise AssertionError("unreachable")


def to_unit(chips, hand):
    """Chips in the unit of the hand's game: big blinds, or big bets for a fixed-limit game; None where no unit applies."""
    unit, big = hand.get("unit"), hand.get("big")
    if chips is None or not unit or not big:
        return None
    return chips / big if unit == "bb" else chips / (2.0 * big)


def _money(x):
    return f"{x:.1f}".rstrip("0").rstrip(".") if x is not None else "n/a"


def _basis_phrase(basis):
    return {"known": "against the hands held", "visible": "against the cards showing"}.get(basis, "against random hands")


# ---------------------------------------------------------------- candidates: one per yardstick and kind of decision
def _bucket_rows(items, keyer, order=None):
    """[{key, label, opportunities, count, rate, thin}] for the items grouped by keyer(item) -> (key, label) or None."""
    groups = {}
    for item in items:
        got = keyer(item)
        if got is None:
            continue
        slot = groups.setdefault(got[0], {"key": got[0], "label": got[1], "opportunities": 0, "count": 0})
        slot["opportunities"] += 1
        slot["count"] += 1 if item["differs"] else 0
    rows = list(groups.values())
    if order:
        rows.sort(key=lambda r: (order.index(r["key"]) if r["key"] in order else len(order), r["key"]))
    else:
        rows.sort(key=lambda r: (-r["opportunities"], r["key"]))
    for r in rows:
        r["rate"] = rate_of(r["count"], r["opportunities"])
        r["thin"] = r["opportunities"] < leaks.THIN
    return rows


def _item(hand, frame, differs, note, **extra):
    return {"ref": hand["ref"], "session": hand.get("session"), "id": hand.get("id"), "game": hand.get("game"), "game_name": hand.get("game_name"),
            "frame": frame, "differs": bool(differs), "note": note, **extra}


def cand_price(hands):
    """Yardstick a: calls and folds facing a bet, price against the stored equity estimate."""
    calls, folds = [], []
    for h in hands:
        for d in h.get("decisions", []):
            if d.get("action") not in ("call", "fold") or not d.get("faced") or not d.get("basis") or d.get("street") == "Preflop":
                continue
            if d.get("equity") is None or d.get("pot_odds") is None or d.get("gap") is None:
                continue
            margin = PRICE_MARGIN.get(d["basis"], 10.0)
            call = d["action"] == "call"
            differs = d["gap"] > margin and d.get("flag") == ("paid" if call else "folded-ahead")
            chips = None
            if differs:
                if call and d.get("call_ev") is not None:
                    chips = -d["call_ev"]
                elif not call and d["pot_odds"] > 0:
                    chips = d["to_call"] * (d["equity"] / d["pot_odds"] - 1)
            cost = to_unit(chips, h)
            note = (f"{d['street']}: {'called' if call else 'folded'} facing {d['to_call']}, the price was {d['pot_odds']:g}% and the equity estimate "
                    f"{d['equity']:g}% {_basis_phrase(d['basis'])}")
            (calls if call else folds).append(_item(h, d["frame"], differs, note, street=d["street"], basis=d["basis"], gap=d["gap"], faced_pct=d.get("faced_pct"),
                                                    stack=d.get("stack"), big=h.get("big"), cost=cost, unit=h.get("unit") if cost is not None else None))
    out = []
    for fid, items, kind in (("price-calls", calls, "call"), ("price-folds", folds, "fold")):
        weak = kind == "fold"
        out.append({
            "id": fid, "yardstick": "price", "items": items, "weak": weak, "kind": kind,
            "title": ("Calls after the flop priced above the equity estimate" if kind == "call" else "Folds after the flop priced below the equity estimate"),
            "held_title": ("Calls after the flop priced within the equity estimate" if kind == "call" else "Folds after the flop priced within the equity estimate"),
            "action": "calls facing a bet" if kind == "call" else "folds facing a bet",
            "cost_how": ("estimated chips of expected value given up on each differing call: the equity estimate times the pot after calling, minus the call "
                         "(the stored Decision maths call EV)" if kind == "call" else
                         "estimated chips of expected value a call would have shown on the same equity estimate: the equity against the price, times the call, minus the call"),
            "breakdowns": [("street", "By street", lambda i: (i["street"], i["street"]), list(leaks.STREETS)),
                           ("bet_size", "By bet size faced", lambda i: None if i.get("faced_pct") is None else (leaks._size_key(i["faced_pct"]), dict(leaks.SIZE_BUCKETS)[leaks._size_key(i["faced_pct"])]),
                            [k for k, _ in leaks.SIZE_BUCKETS]),
                           ("stack_depth", "By stack depth", lambda i: None if not i.get("big") or i.get("stack") is None else
                            (leaks._depth_key(i["stack"], i["big"]), dict(leaks.DEPTH_BUCKETS)[leaks._depth_key(i["stack"], i["big"])]), [k for k, _ in leaks.DEPTH_BUCKETS])],
            "extra": {"basis": {b: sum(1 for i in items if i["basis"] == b) for b in leaks.BASES if any(i["basis"] == b for i in items)}},
            "step": {"kind": "review", "label": "Review these hands at the decision"},
        })
    return out


def cand_chart(hands, chart_set):
    spots = {}
    for h in hands:
        c = h.get("chart")
        if not c:
            continue
        weight = c["weights"].get(c["did"], 0.0)
        differs = weight < CHART_MIN
        says = ", ".join(f"{a} {round(w * 100)}%" for a, w in sorted(c["weights"].items(), key=lambda kv: (-kv[1], kv[0])) if w > 0) or "nothing"
        note = f"{c['spot']}: you chose {c['did']} with {c['hand_class']}; your chart gives {says}"
        spots.setdefault(c["spot_id"], {"label": c["spot"], "chart_id": c.get("chart_id"), "items": []})["items"].append(
            _item(h, c.get("frame"), differs, note, spot=c["spot"], did=c["did"]))
    out = []
    name = chart_set["name"] if chart_set else None
    for spot_id in sorted(spots):
        s = spots[spot_id]
        out.append({
            "id": f"chart-{spot_id}", "yardstick": "chart", "ystick": {"name": f"your own preflop chart '{name}'" if name else YARDSTICKS["chart"]["name"]},
            "items": s["items"], "weak": False, "kind": "chart",
            "title": f"{s['label']}: actions that differ from your chart", "held_title": f"{s['label']}: actions that matched your chart",
            "action": "first action in this spot", "cost_how": None, "breakdowns": [],
            "step": {"kind": "drill", "label": f"Drill 'My preflop chart: {s['label']}'", "drill": {"kind": "chart", "set": s["chart_id"], "spot": spot_id}, "hash": "#solver-tab/charts",
                     "hash_label": "Open the chart editor"},
        })
    return out


def _band(stack):
    for lo, hi in STACK_BANDS:
        if stack <= hi:
            return (f"{lo}-{hi}", f"{lo} to {hi} bb", lo, hi)
    return (f"{STACK_BANDS[-1][0]}-{STACK_BANDS[-1][1]}", f"{STACK_BANDS[-1][0]} to {STACK_BANDS[-1][1]} bb", *STACK_BANDS[-1])


def cand_pushfold(hands):
    out = []
    for role, fid, title, action in (("shove", "pushfold-shove", "Small blind: shove-or-fold decisions that differ from the solved game", "shove-or-fold decisions as the small blind"),
                                     ("call", "pushfold-call", "Big blind: calls and folds against a shove that differ from the solved game", "calls and folds against a shove")):
        items, outside = [], 0
        for h in hands:
            p = h.get("pushfold")
            if not p or p["role"] != role:
                continue
            if p.get("outside"):
                outside += 1
                continue
            differs = p["freq"] < SHOVE_FREQ
            cost = max(0.0, p["edge_bb"]) if differs and p.get("edge_bb") is not None else None
            bk = _band(p["stack_bb"])
            note = (f"{p['stack_bb']:g} bb, {p['hand_class']}: you chose to {p['did']}; the solved game does that {round(p['freq'] * 100)}% of the time"
                    + (f", an EV difference of about {_money(cost)} bb" if cost is not None else ""))
            items.append(_item(h, p.get("frame"), differs, note, band=bk[0], band_label=bk[1], lo=bk[2], hi=bk[3], cost=cost, unit="bb" if cost is not None else None,
                               stack_bb=p["stack_bb"]))
        if not items:
            continue
        worst = max(items, key=lambda i: (i["differs"], i["cost"] or 0.0))
        out.append({
            "id": fid, "yardstick": "pushfold", "items": items, "weak": False, "kind": role, "title": title,
            "held_title": title.replace("that differ from", "that matched"), "action": action,
            "cost_how": "estimated: the shove-or-fold tool's EV of your hand's other action minus the one you took, in big blinds, for each differing decision",
            "breakdowns": [("stack", "By stack depth", lambda i: (i["band"], i["band_label"]), [f"{lo}-{hi}" for lo, hi in STACK_BANDS])],
            "extra": {"outside_the_model": outside},
            "step": {"kind": "drill", "label": "Drill shove or fold at " + worst["band_label"], "drill": {"kind": "shove", "lo": worst["lo"], "hi": worst["hi"], "role": role},
                     "hash": "#solver-tab/shove", "hash_label": "Open the shove-or-fold chart"},
        })
    return out


def cand_icm(hands):
    out = []
    for role, fid, title, action in (("shove", "icm-shove", "Final table: shove-or-fold decisions that differ from the ICM model", "shove-or-fold decisions as the small blind"),
                                     ("call", "icm-call", "Final table: calls and folds against a shove that differ from the ICM model", "calls and folds against a shove")):
        items = []
        for h in hands:
            p = h.get("icm")
            if not p or p["role"] != role:
                continue
            differs = p["freq"] < SHOVE_FREQ
            cost = max(0.0, p["edge_pct"]) if differs and p.get("edge_pct") is not None else None
            note = (f"{p['players']} players left, {p['hand_class']}: you chose to {p['did']}; the model does that {round(p['freq'] * 100)}% of the time"
                    + (f", about {_money(cost)}% of the prize pool in the model" if cost is not None else ""))
            items.append(_item(h, p.get("frame"), differs, note, cost=cost, unit="% of the prize pool" if cost is not None else None))
        if items:
            out.append({"id": fid, "yardstick": "icm", "items": items, "weak": False, "kind": role, "title": title,
                        "held_title": title.replace("that differ from", "that matched"), "action": action,
                        "cost_how": "estimated: the ICM tool's gain in prize equity of the action it prefers over the one you took, as a share of the prize pool (a model)",
                        "breakdowns": [], "step": {"kind": "hash", "label": "Open the ICM shove-or-fold tool", "hash": "#solver-tab/icm-shove"}})
    return out


def cand_solve(hands):
    items = []
    for h in hands:
        for d in h.get("solve") or []:
            if d["too_close"]:
                differs = False
            else:
                differs = d["freq"] < SOLVE_FREQ
            cost = max(0.0, d["given_up_bb"]) if differs else None
            note = (f"{d['street']}: you chose {d['taken_label']}; the solve takes it {round(d['freq'] * 100, 1):g}% of the time with your hand"
                    + (f" and gives up about {_money(cost)} bb for the ranges entered" if cost is not None else "")
                    + (" (too close to call at this accuracy)" if d["too_close"] else ""))
            items.append(_item(h, d["frame"], differs, note, street=d["street"], cost=cost, unit="bb" if cost is not None else None,
                               too_close=d["too_close"], solve=d.get("solve_id"), exploitability_pct=d.get("exploitability_pct")))
    if not items:
        return []
    return [{"id": "solve-actions", "yardstick": "solve", "items": items, "weak": False, "kind": "solve",
             "title": "Decisions on hands you solved that the solve rarely takes", "held_title": "Decisions on hands you solved that the solve takes at least sometimes",
             "action": "decisions on solved hands",
             "cost_how": "estimated: the EV the solve gives up for your hand by the action you took, in big blinds, for the ranges and bet sizes entered",
             "breakdowns": [("street", "By street", lambda i: None if not i.get("street") else (i["street"], i["street"]), list(leaks.STREETS))],
             "extra": {"too_close": sum(1 for i in items if i["too_close"])},
             "step": {"kind": "review", "label": "Review these solved decisions"}}]


def cand_draw(hands):
    options, rule = [], []
    for h in hands:
        for d in h.get("draws") or []:
            took = f"drew {d['count']}" if d["count"] else "stood pat"
            if d.get("gain") is not None:
                differs = d["gain"] >= DRAW_MARGIN and d["gain"] > d.get("margin", 0.0)
                note = (f"{took}: {d['made_taken']:g}% to reach {d['target']}; {d['other']} had {d['made_best']:g}% "
                        f"({'counted exactly' if d['exact'] else 'simulated, margin about ' + str(d.get('margin')) + ' points'})")
                options.append(_item(h, d["frame"], differs, note, draws_left=d["draws_left"]))
            matched = d["matched"]
            bots = f"draw {d['bots_count']}" if d["bots_count"] else "stand pat"
            rule.append(_item(h, d["frame"], not matched, f"{took}; the built-in bots' rule would {bots}", took=took, bots=bots))
    out = []
    if options:
        out.append({"id": "draw-options", "yardstick": "draw", "items": options, "weak": False, "kind": "draw",
                    "title": "Draws where another option had a higher chance of the broadest target", "held_title": "Draws that were within 10 points of the best option listed",
                    "action": "draws", "cost_how": None, "breakdowns": [("left", "By draws left", lambda i: (str(i["draws_left"]), f"{i['draws_left']} draw(s) left"), None)],
                    "step": {"kind": "review", "label": "Review these draws"}})
    if rule:
        out.append({"id": "draw-botrule", "yardstick": "botrule", "items": rule, "weak": False, "kind": "draw",
                    "title": "Draws that differ from the built-in bots' rule", "held_title": "Draws that matched the built-in bots' rule", "action": "draws",
                    "cost_how": None, "breakdowns": [("took", "By what you did", lambda i: (i["took"], i["took"]), None)],
                    "step": {"kind": "review", "label": "Review these draws"}})
    return out


def candidates(hands, chart_set=None):
    return cand_price(hands) + cand_chart(hands, chart_set) + cand_pushfold(hands) + cand_icm(hands) + cand_solve(hands) + cand_draw(hands)


# ---------------------------------------------------------------- from candidates to findings
def _cost(items, how):
    """{parts: [{unit, amount}], costed, differing, how} or None. Units are never added together."""
    differing = [i for i in items if i["differs"]]
    costed = [i for i in differing if i.get("cost") is not None and i.get("unit")]
    if not costed:
        return None
    by = {}
    for i in costed:
        by[i["unit"]] = by.get(i["unit"], 0.0) + i["cost"]
    parts = [{"unit": u, "amount": round(a, 1)} for u, a in sorted(by.items())]
    text = " and ".join(f"{_money(p['amount'])} {p['unit']}" for p in parts)
    return {"parts": parts, "costed": len(costed), "differing": len(differing), "how": how,
            "text": f"estimated {text}" + (f" (from {len(costed)} of the {len(differing)} differing decisions that carry a figure)" if len(costed) != len(differing) else "")}


def _examples(items, limit=MAX_EXAMPLES):
    diff = [i for i in items if i["differs"]]
    diff.sort(key=lambda i: (-(i.get("cost") or 0.0), -(i.get("gap") or 0.0), i["ref"], i["frame"] if i["frame"] is not None else -1))
    out, seen = [], set()
    for i in diff:
        key = (i["ref"], i["frame"])
        if key in seen:
            continue
        seen.add(key)
        out.append({"session": i["session"], "id": i["id"], "frame": i["frame"], "game_name": i.get("game_name"), "note": i["note"]})
        if len(out) >= limit:
            break
    return out


def _step(cand, examples):
    step = dict(cand["step"])
    if step["kind"] == "review":
        step["hands"] = [{"session": e["session"], "id": e["id"], "frame": e["frame"]} for e in examples]
        step["label"] = f"{step['label']} ({len(examples)})" if examples else step["label"]
    return {k: v for k, v in step.items() if v is not None}


def _previous(cand, prev):
    if prev is None:
        return None
    other = next((c for c in prev if c["id"] == cand["id"]), None)
    n = len(other["items"]) if other else 0
    k = sum(1 for i in other["items"] if i["differs"]) if other else 0
    return {"opportunities": n, "count": k, "rate": rate_of(k, n)}


def _trend(rate, n, prev):
    if prev is None:
        return None
    if n < 10 or prev["opportunities"] < 10 or rate is None or prev["rate"] is None:
        return {"arrow": "unknown", "text": "Too few opportunities in one of the two periods to compare."}
    diff = rate - prev["rate"]
    arrow = "up" if diff >= 5 else "down" if diff <= -5 else "same"
    word = {"up": "higher than", "down": "lower than", "same": "about the same as"}[arrow]
    return {"arrow": arrow, "text": f"{rate:g}% now, {word} {prev['rate']:g}% in the previous equal period ({prev['count']} of {prev['opportunities']})."}


def assemble(cand, prev=None):
    """(kind, finding): kind is 'area', 'held' or None (too few opportunities to say either)."""
    items = cand["items"]
    n = len(items)
    k = sum(1 for i in items if i["differs"])
    rate = rate_of(k, n)
    ystick = {**YARDSTICKS[cand["yardstick"]], **cand.get("ystick", {}), "key": cand["yardstick"]}
    conf = confidence_of(n)
    area = k >= MIN_DIFFER and rate is not None and rate >= MIN_RATE
    held = not area and n >= HELD_MIN
    if not (area or held):
        return None, None
    examples = _examples(items)
    base = {"id": cand["id"], "yardstick": ystick, "opportunities": n, "count": k, "rate": rate, "interval": wilson(k, n), "confidence": conf,
            "weak_yardstick": bool(cand.get("weak")), "left_out": {k_: v for k_, v in (cand.get("extra") or {}).items() if k_ == "outside_the_model"}}
    if area:
        prev_block = _previous(cand, prev)
        cost = _cost(items, cand.get("cost_how"))
        rows = []
        for key, label, keyer, order in cand["breakdowns"]:
            rows.append({"key": key, "label": label, "buckets": _bucket_rows(items, keyer, order)})
        where = None
        best = None
        for block in rows:
            for b in block["buckets"]:
                if b["count"] >= 2 and b["opportunities"] >= 5 and (best is None or (b["count"], b["rate"]) > (best[1]["count"], best[1]["rate"])):
                    best = (block["label"].lower(), b)
        if best and best[1]["count"] < k or (best and len(best[1:]) and best[1]["rate"] > (rate or 0)):
            where = f"Most clearly {best[0]}: {best[1]['label']}, {best[1]['count']} of {best[1]['opportunities']} ({best[1]['rate']:g}%)."
        finding = {**base, "kind": "area", "title": cand["title"],
                   "sentence": f"{k} of {n} times ({rate:g}%) your {cand['action']} differed from {ystick['name']}.",
                   "previous": prev_block, "trend": _trend(rate, n, prev_block), "cost": cost, "breakdowns": rows, "where": where,
                   "examples": examples, "next_step": _step(cand, examples),
                   "score": round((rate or 0) / 100.0 * conf["weight"] * (0.5 if cand.get("weak") else 1.0), 4),
                   "notes": ([f"{(cand.get('extra') or {}).get('outside_the_model', 0)} hands where you did something the model does not have (a limp or a smaller raise) are not counted here."]
                             if (cand.get("extra") or {}).get("outside_the_model") else [])
                   + ([f"{(cand.get('extra') or {}).get('too_close', 0)} decisions were too close to call at the solve's accuracy and are not counted."]
                      if (cand.get("extra") or {}).get("too_close") else [])
                   + (["Weak yardstick: " + ystick["limits"].split(". ")[1] + "."] if cand.get("weak") else []),
                   "basis": (cand.get("extra") or {}).get("basis")}
        return "area", finding
    finding = {**base, "kind": "held", "title": cand["held_title"],
               "sentence": f"{n - k} of {n} times ({rate_of(n - k, n):g}%) your {cand['action']} did not differ from {ystick['name']}.",
               "examples": [], "score": 0.0}
    return "held", finding


def _hand_members(cands):
    """{finding id: [(ref, frame), ...]} for every differing item (not only the five examples)."""
    return {c["id"]: [(i["ref"], i["frame"]) for i in c["items"] if i["differs"]] for c in cands}


def analyse(hands, prev_hands=None, chart_set=None, plain_ctx=None):
    """The whole review of a list of hand facts: {areas, held, judgement, members, version, digest}. Pure and deterministic. `prev_hands` is the previous
    equal period for the comparison (None when there is none)."""
    cands = candidates(hands, chart_set)
    prev = None if prev_hands is None else candidates(prev_hands, chart_set)
    areas, held = [], []
    for c in cands:
        kind, f = assemble(c, prev)
        if kind == "area":
            areas.append(f)
        elif kind == "held":
            held.append(f)
    areas.sort(key=lambda f: (-f["score"], -f["count"], f["id"]))
    held.sort(key=lambda f: (-f["opportunities"], f["id"]))
    judgement = judgement_groups(hands, plain_ctx or {})
    out = {"version": COACH_VERSION, "areas": areas[:MAX_AREAS], "held": held, "judgement": judgement, "hands": len(hands),
           "members": _hand_members(cands), "plan": study_plan(areas)}
    out["digest"] = hashlib.sha256(canonical({"v": COACH_VERSION, "areas": out["areas"], "held": out["held"], "judgement": judgement, "plan": out["plan"]}).encode("utf-8")).hexdigest()[:16]
    return out


# ---------------------------------------------------------------- the study plan: built only from the findings
def _plan_item(f):
    step, fid, n = f["next_step"], f["id"], f["count"]
    ex = f["examples"]
    base = {"id": fid + ":plan", "finding": fid, "step": step}
    if fid.startswith("chart-") and step.get("drill"):
        label = step["label"].replace("Drill ", "", 1)
        return {**base, "text": f"20 questions of {label}", "goal": {"title": f"20 chart questions: {label}"[:80], "metric": "drill_answers", "drill_type": "chart",
                                                                      "target": 20, "direction": "at_least", "period": "week"}}
    if fid.startswith("pushfold-") and step.get("drill"):
        where = step["label"].replace("Drill ", "", 1)
        return {**base, "text": f"20 questions: {where}", "goal": {"title": f"20 questions: {where}"[:80], "metric": "drill_answers", "drill_type": "shove",
                                                                    "target": 20, "direction": "at_least", "period": "week"}}
    count = max(1, min(len(ex), MAX_EXAMPLES)) if ex else 1
    nouns = {"price-calls": "calls after the flop", "price-folds": "folds after the flop", "solve-actions": "solved decisions", "draw-options": "draws",
             "draw-botrule": "draws", "icm-shove": "final-table shove-or-fold hands", "icm-call": "final-table calls and folds"}
    noun = nouns.get(fid, "hands")
    return {**base, "text": f"Review these {count} {noun}", "goal": {"title": f"Review {count} {noun} this week"[:80], "metric": "hands_reviewed", "target": count,
                                                                      "direction": "at_least", "period": "week"}}


def study_plan(areas):
    """Up to three items, each a concrete action with its link and its goal, built only from the listed areas that rest on at least PLAN_MIN opportunities."""
    ok = [f for f in areas if f["opportunities"] >= PLAN_MIN]
    items, used = [], set()
    for f in ok:
        if len(items) >= 3:
            break
        if f["yardstick"]["key"] in used and len(ok) > len(items) + 1 and any(g["yardstick"]["key"] not in used for g in ok[len(items) + 1:]):
            continue                                                  # prefer three different yardsticks when there are that many
        used.add(f["yardstick"]["key"])
        items.append(_plan_item(f))
    return {"items": items, "rule": f"Built only from the areas above that rest on at least {PLAN_MIN} opportunities: up to three, the highest ranked first, from different "
                                    "yardsticks where there are that many. Each is a concrete action and, where it can be counted, a goal for this week.",
            "empty": "No area rests on enough hands yet to base a plan on." if not items else ""}


# ---------------------------------------------------------------- plain counts: never ranked
def _vpip_rate(rows):
    known = [r for r in rows if r.get("vpip") is not None]
    return rate_of(sum(1 for r in known if r["vpip"]), len(known)), len(known)


def _per_hand(rows):
    return round(sum(r["net_bb"] for r in rows) / len(rows), 2) if rows else None


def judgement_groups(hands, ctx):
    """The plain-count patterns of yardstick-free group f. Each carries n; none is ranked or called a weakness."""
    groups = []
    # f1: showdowns by street of the last bet called
    streets = {}
    for h in hands:
        p = h.get("plain") or {}
        if p.get("showdown") and p.get("last_call_street"):
            slot = streets.setdefault(p["last_call_street"], {"label": p["last_call_street"], "showdowns": 0, "won": 0})
            slot["showdowns"] += 1
            slot["won"] += 1 if p.get("won") else 0
    order = list(leaks.STREETS)
    rows = sorted(streets.values(), key=lambda r: (order.index(r["label"]) if r["label"] in order else len(order), r["label"]))
    total = sum(r["showdowns"] for r in rows)
    groups.append({"id": "plain-showdown", "title": "Showdowns reached, by the street of the last bet that was called", "n": total,
                   "rows": [{**r, "rate": rate_of(r["won"], r["showdowns"])} for r in rows],
                   "text": ("Of the hands that reached showdown, how many were won (a net win), by the street on which the last called bet was made. Counts only."
                            if total else "No showdown with a called bet in this range."), "unit": "hands"})
    nl = [h for h in hands if (h.get("plain") or {}).get("nl_cash")]
    # f2: the hands after a pot of 30 bb or more was lost
    by_session = {}
    for h in nl:
        by_session.setdefault(h["plain"]["session"], []).append(h)
    after, losses, loss_refs = [], 0, set()
    for sid, rows_ in by_session.items():
        rows_.sort(key=lambda h: (h["played_at"], h["plain"]["seq"]))
        for idx, h in enumerate(rows_):
            if h["plain"]["net_bb"] <= -BIG_LOSS_BB:
                losses += 1
                loss_refs.add(h["ref"])
                for nxt in rows_[idx + 1: idx + 1 + AFTER_HANDS]:
                    after.append(nxt)
    after_refs = {h["ref"] for h in after}
    after = [h for h in nl if h["ref"] in after_refs]
    rest = [h for h in nl if h["ref"] not in after_refs and h["ref"] not in loss_refs]
    pa, na = _vpip_rate([h["plain"] for h in after])
    pr, nr = _vpip_rate([h["plain"] for h in rest])
    groups.append({"id": "plain-after-loss", "title": f"The {AFTER_HANDS} hands after losing a pot of {BIG_LOSS_BB} bb or more (No-Limit Hold'em cash)",
                   "n": len(after), "losses": losses,
                   "rows": [{"label": f"The {AFTER_HANDS} hands after such a loss", "hands": len(after), "vpip": pa, "vpip_hands": na,
                             "result_per_hand_bb": _per_hand([h["plain"] for h in after])},
                            {"label": "All your other hands", "hands": len(rest), "vpip": pr, "vpip_hands": nr, "result_per_hand_bb": _per_hand([h["plain"] for h in rest])}],
                   "text": ((f"{losses} such loss{'es' if losses != 1 else ''} in this range. VPIP (hands in which you put chips in before the flop beyond the blind) and the average "
                             "result per hand, for the hands that followed within the same session and for the rest. Counts only; the losing hands themselves are in neither row.")
                            if losses else f"No pot of {BIG_LOSS_BB} bb or more was lost in this range, so there is nothing to compare."), "unit": "hands"})
    # f3: time of day and how long into the session
    zone_bands = (("0-5", "Midnight to 6am"), ("6-11", "6am to noon"), ("12-17", "Noon to 6pm"), ("18-23", "6pm to midnight"))

    def band_of(hour):
        return next(k for k, _ in zone_bands if int(k.split("-")[0]) <= hour <= int(k.split("-")[1]))
    tod = {k: [] for k, _ in zone_bands}
    for h in nl:
        if h["plain"].get("hour") is not None:
            tod[band_of(h["plain"]["hour"])].append(h["plain"])
    groups.append({"id": "plain-time-of-day", "title": "By time of day (No-Limit Hold'em cash)", "n": sum(len(v) for v in tod.values()),
                   "rows": [_split_row(label, tod[k]) for k, label in zone_bands if tod[k]],
                   "text": "Hands, VPIP and the average result per hand by the local hour the hand was played. Counts only.", "unit": "hands"})
    lengths = (("0-29", "First 30 minutes", 0, 30), ("30-59", "30 to 60 minutes in", 30, 60), ("60-119", "1 to 2 hours in", 60, 120), ("120+", "More than 2 hours in", 120, 10 ** 9))
    ses = {k: [] for k, *_ in lengths}
    for h in nl:
        minute = h["plain"].get("minute_in_session")
        if minute is not None:
            ses[next(k for k, _l, lo, hi in lengths if lo <= minute < hi)].append(h["plain"])
    groups.append({"id": "plain-session-length", "title": "By how long into the session (No-Limit Hold'em cash)", "n": sum(len(v) for v in ses.values()),
                   "rows": [_split_row(label, ses[k]) for k, label, *_ in lengths if ses[k]],
                   "text": "Hands, VPIP and the average result per hand by the time since the first hand of the same session. Counts only.", "unit": "hands"})
    for g in groups:
        g["thin"] = g["n"] < 100
        g["small_note"] = "Under 100 hands: results over this few hands are mostly luck." if g["n"] < 100 else ""
    return groups


def _split_row(label, rows):
    v, nv = _vpip_rate(rows)
    return {"label": label, "hands": len(rows), "vpip": v, "vpip_hands": nv, "result_per_hand_bb": _per_hand(rows)}


# ---------------------------------------------------------------- facts from the stored rows
def _ref(sid, hid):
    return f"{sid}/{hid}"


def _shoving(action, stack, ante):
    return action.get("action") in ("allin", "all-in") or (action.get("action") in ("bet", "raise") and (action.get("amount") or 0) >= stack - ante)


def pushfold_fact(stored):
    """The heads-up shove-or-fold comparison of one stored hand, or None when the model cannot be applied exactly."""
    meta = stored["played"]
    if meta.get("game") != "nlhe" or len(stored["players"]) != 2:
        return None
    blinds, hero = stored["blinds"], meta["hero"]
    big, small, ante = blinds["big"], blinds["small"], blinds.get("ante", 0)
    if not big or small * 2 != big or ante > big / 2:
        return None
    me = next((p for p in stored["players"] if p["name"] == hero), None)
    if me is None or len(me.get("cards") or []) != 2:
        return None
    stacks = [p["stack"] for p in stored["players"]]
    eff = min(stacks) / big
    if not 1 <= eff <= 25:
        return None
    actions = stored["actions"]
    if not actions:
        return None
    sb = stored["players"][0]
    hero_is_sb = sb["name"] == hero
    cls = played.hand_class(me["cards"])
    if cls not in CLASSES:
        return None
    stack = max(1.0, min(25.0, round(eff * 2) / 2))
    ante_bb = round(ante / big, 3)
    base = {"stack_bb": stack, "hand_class": cls, "ante_bb": ante_bb}
    if hero_is_sb:
        first = actions[0]
        if first["player"] != hero:
            return None
        if first["action"] == "fold":
            did = "fold"
        elif _shoving(first, sb["stack"], ante):
            did = "shove"
        else:
            return {**base, "role": "shove", "outside": True, "did": first["action"]}
        frame_index = 0
    else:
        if len(actions) < 2 or actions[0]["player"] == hero or not _shoving(actions[0], sb["stack"], ante) or actions[1]["player"] != hero:
            return None
        second = actions[1]["action"]
        did = "fold" if second == "fold" else "call" if second in ("call", "allin", "all-in") else None
        if did is None:
            return None
        frame_index = 1
    sol = pushfold.solve(stack, ante_bb)
    i = CLASSES.index(cls)
    if hero_is_sb:
        p_act = sol["shove"][i]
        edge = sol["shove_edge"][i]            # shove minus fold, in big blinds, for this hand
        taken = p_act if did == "shove" else 1 - p_act
        give = None if edge is None else (edge if did == "fold" else -edge)
    else:
        p_act = sol["call"][i]
        edge = sol["call_edge"][i]              # call minus fold
        taken = p_act if did == "call" else 1 - p_act
        give = None if edge is None else (edge if did == "fold" else -edge)
    return {**base, "role": "shove" if hero_is_sb else "call", "did": did, "freq": round(taken, 4), "edge_bb": None if give is None else round(give, 4),
            "exploitability_bb": sol["exploitability"], "equity_se_points": sol["equity_max_se_points"], "action_index": frame_index}


def icm_fact(stored, prizes):
    """The ICM shove-or-fold comparison of a final-table hand of three or more players, or None when it cannot be applied exactly."""
    meta = stored["played"]
    players = stored["players"]
    n = len(players)
    if meta.get("game") != "nlhe" or n < 3 or not prizes or n > icmpushfold.MAX_PLAYERS:
        return None
    hero, blinds = meta["hero"], stored["blinds"]
    me = next((p for p in players if p["name"] == hero), None)
    if me is None or len(me.get("cards") or []) != 2:
        return None
    ante = blinds.get("ante", 0)
    actions = stored["actions"]
    if len(actions) < n - 1:
        return None
    early = players[2:]
    if [a["player"] for a in actions[:n - 2]] != [p["name"] for p in early] or any(a["action"] != "fold" for a in actions[:n - 2]):
        return None                                                    # somebody before the small blind did not fold
    sb_name, bb_name = players[0]["name"], players[1]["name"]
    shover_action = actions[n - 2]
    if shover_action["player"] != sb_name:
        return None
    hero_sb = hero == sb_name
    if hero_sb:
        if shover_action["action"] == "fold":
            did = "fold"
        elif _shoving(shover_action, players[0]["stack"], ante):
            did = "shove"
        else:
            return None
        if did == "fold" and len(actions) > n - 1:
            return None
    elif hero == bb_name:
        if not _shoving(shover_action, players[0]["stack"], ante) or len(actions) < n or actions[n - 1]["player"] != hero:
            return None
        second = actions[n - 1]["action"]
        did = "fold" if second == "fold" else "call" if second in ("call", "allin", "all-in") else None
        if did is None:
            return None
    else:
        return None
    cls = played.hand_class(me["cards"])
    spot = {"stacks": [p["stack"] for p in players], "payouts": list(prizes[:n]), "sb": blinds["small"], "bb": blinds["big"], "ante": ante, "shover": 1, "caller": 2}
    try:
        sol = icmpushfold.solve(spot)
    except (ValueError, icmpushfold.ICMPushFoldError):
        return None
    i = CLASSES.index(cls)
    model = sol["icm"]
    if hero_sb:
        p_act, edge = model["shove"][i], model["shove_edge"][i]
        taken = p_act if did == "shove" else 1 - p_act
    else:
        p_act, edge = model["call"][i], model["call_edge"][i]
        taken = p_act if did == "call" else 1 - p_act
    give = None if edge is None else (edge if did == "fold" else -edge)
    return {"role": "shove" if hero_sb else "call", "did": did, "hand_class": cls, "players": n, "freq": round(taken, 4),
            "edge_pct": None if give is None else round(give * 100, 3), "nash_conv_pool_share": model["nash_conv"]}


def _broad(row):
    """The chance of the game's broadest named target for one draw option, in percent: the mean over the game's halves."""
    values = []
    for half in row["halves"]:
        targets = half["targets"]
        values.append((targets[0] if half["half"].startswith("badugi") else targets[-1])["p"])
    return round(100.0 * sum(values) / len(values), 1)


def _target_label(row):
    half = row["halves"][0]
    t = half["targets"][0] if half["half"].startswith("badugi") else half["targets"][-1]
    return t["label"]


def draw_facts(history, sid, hid, hero):
    """One entry per hero draw of a stored draw hand: the exact option table against the option taken, and the bots' rule."""
    record = history.viewable(sid, hid, False)
    out = hands_module.replay(record, salt=history.salt(sid, hid))
    names = [p["name"] for p in record["players"]]
    facts = []
    for index, frame in enumerate(out["frames"]):
        ctx = frame.get("drawmath")
        if not ctx or ctx.get("kind") != "draw" or names[frame["actor"]] != hero or "taken" not in ctx:
            continue
        taken = list(ctx["taken"])
        bots = list(ctx.get("bots_discard") or [])
        entry = {"frame": index, "game": ctx["game"], "count": len(taken), "matched": bool(ctx["matched"]), "bots_count": len(bots), "draws_left": ctx["draws_left"]}
        try:
            table = drawmath.options(ctx["game"], ctx["hand"], ctx["seen"], ctx["draws_left"], taken=taken, seed=f"{sid}/{hid}/{index}", salt=history.salt(sid, hid))
        except (ValueError, drawmath.DrawMathError):
            table = None
        if table:
            mine = next((r for r in table["options"] if r.get("taken")), None)
            if mine is not None:
                best, best_gain = None, 0.0
                for r in table["options"]:
                    if r is mine:
                        continue
                    margin = (mine["margin"] or 0.0) + (r["margin"] or 0.0)
                    gain = _broad(r) - _broad(mine)
                    if best is None or gain - margin > best_gain - best[1]:
                        best, best_gain = (r, margin), gain
                if best is not None:
                    row, margin = best
                    entry.update(made_taken=_broad(mine), made_best=_broad(row), gain=round(best_gain, 1), margin=round(margin, 1), exact=mine["exact"] and row["exact"],
                                 target=_target_label(mine), other="drawing " + str(row["count"]) if row["count"] else "standing pat")
        facts.append(entry)
    return facts


# ---------------------------------------------------------------- the optional Claude write-up (stage 3)
MAX_PAYLOAD_HANDS = 8
CLAUDE_MAX_TOKENS = 1200
PRICE_IN_MICRO, PRICE_OUT_MICRO = 3_000_000, 15_000_000        # micro-dollars per million tokens: a rough, stated estimate for the preview only
CLAUDE_SYSTEM = (
    "You write a short study note for one poker player from a list of findings that a poker study site computed from the player's own stored hands. "
    "Use only the findings, numbers and example hands in the user message, which is JSON. Rules: "
    "1. Refer to each finding by its id in square brackets, for example [price-calls], and never mention an id that is not in the message. "
    "2. Quote numbers exactly as they appear in the message and never introduce a number that is not in it: no new percentages, sums, averages or counts. "
    "3. Say which yardstick each finding is measured against, that a yardstick is a calculation and not the truth about the game, and the sample-size confidence; "
    "say plainly when a sample is small. "
    "4. Never call any play a mistake, wrong, bad, optimal or GTO, and never use winning or losing as evidence. "
    "5. Mention what held up, and finish with the next step the message gives for each finding. "
    "Plain text only, no markdown headings, under 350 words.")
JUDGING = re.compile(r"\b(mistakes?|wrong|bad|optimal|gto|blunders?|errors?|incorrect)\b", re.I)
NUMBER = re.compile(r"(?<![\w.])\d+(?:\.\d+)?")
ID_REF = re.compile(r"\[([a-z0-9][a-z0-9\-]*)\]")


def claude_status():
    """Whether a write-up can be sent from here: the same key rules as the photo reading (vision.py), and the model it names (PHL_COACH_MODEL, else the photo model)."""
    import os
    st = vision.status()
    return {"available": st["available"], "model": os.environ.get("PHL_COACH_MODEL", "").strip() or st["model"], "setup": st["setup"]}


def _numbers(text):
    out = set()
    for m in NUMBER.findall(text):
        v = float(m)
        out.add(round(v, 4))
    return out


def validate_note(text, payload):
    """Warnings (plain sentences) for a reply that mentions a finding id the site did not supply, a figure it cannot match to the numbers it did supply, or a judging word.
    The note is still stored and shown with its warnings: the page never presents an unchecked figure as the site's own."""
    warnings = []
    ids = {f["id"] for f in payload["findings"]} | {h["id"] for h in payload["held_up"]}
    unknown = sorted({m for m in ID_REF.findall(text) if m not in ids})
    if unknown:
        warnings.append("This note refers to finding ids the site did not supply: " + ", ".join(unknown) + ".")
    known = _numbers(canonical(payload))
    known |= {round(v) for v in known} | {float(round(v)) for v in known}
    body = re.sub(r"(?m)^\s*\d+[.)]\s", "", text)                       # list markers are not figures
    body = ID_REF.sub("", body)
    stray = sorted({m for m in NUMBER.findall(body) if round(float(m), 4) not in known})
    if stray:
        warnings.append("This note contains a figure the site could not match to its numbers: " + ", ".join(stray) + ".")
    word = JUDGING.search(text)
    if word:
        warnings.append(f"This note uses the word '{word.group(0)}', which the site does not use for these findings.")
    return warnings


# ---------------------------------------------------------------- the service
def _counted():
    from . import hud as hud_module
    return hud_module.COUNTED


def _check_game(game):
    if game in (None, ""):
        return None
    if type(game) is not str or not GAME_KEY.fullmatch(game):
        raise ValueError("game must be a game key")
    return game


class CoachService:
    """Gathers the stored facts for a range and runs `analyse` over them. Reads the played database only; writes only its own two tables
    (the per-hand fact cache and the optional Claude write-up)."""

    WORK_SECONDS = 6.0               # wall-clock seconds of Decision maths and fact work one request may spend (the page asks again when `pending` is above 0)

    def __init__(self, history, hud=None, charts=None, solves=None, goals=None, clock=None, transport=None, claude_gate=None):
        self.history, self.hud, self.charts, self.solves, self.goals = history, hud, charts, solves, goals
        self.clock = clock
        self.transport = transport              # tests inject the Claude transport here (see write())
        self.claude_gate = claude_gate          # server mode: a callable(kind, data) that checks the plan's allowance and records the cost
        self._solve_cache = {}

    # ---- reading rows
    def _read(self, sql, args=()):
        conn = self.history.connect(create=False)
        if conn is None:
            return []
        try:
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    def _spans(self, data):
        span = self.hud.span(data)
        prev = None
        if span["first"] and span["last"]:
            first = datetime.strptime(span["first"], "%Y-%m-%d").date()
            last = datetime.strptime(span["last"], "%Y-%m-%d").date()
            days = (last - first).days + 1
            pfirst, plast = first - timedelta(days=days), first - timedelta(days=1)
            try:
                prev = self.hud.span({"range": "custom", "from": pfirst.isoformat(), "to": plast.isoformat()})
            except ValueError:
                prev = None
        return span, prev

    COLUMNS = ("h.id AS id, h.session_id AS session, h.seq, h.played_at, h.game, h.players, h.hero_cards, h.hero_position, h.result_bb, h.result_chips, "
               "h.small_blind, h.big_blind, h.ante, h.went_to_showdown, h.tournament_id, h.players_left, h.rotation_id, h.board, s.hero")

    def _rows(self, span, game):
        from . import hud as hud_module
        clauses, args = self.hud._between("h.played_at", span)
        where = [hud_module.COUNTED.replace("status", "h.status").replace("cards_up", "h.cards_up").replace("source", "h.source")] + clauses
        if game:
            where.append("h.game = ?")
            args = args + [game]
        return self._read(f"SELECT {self.COLUMNS} FROM hands h JOIN sessions s ON s.id = h.session_id WHERE " + " AND ".join(where)
                          + " ORDER BY h.played_at, h.session_id, h.seq", args)

    def _rows_by_ref(self, refs):
        out = []
        for ref in refs:
            sid, _, hid = ref.partition("/")
            try:
                self.history._sid(sid), self.history._hid(hid)
            except HandError:
                continue
            out += self._read(f"SELECT {self.COLUMNS} FROM hands h JOIN sessions s ON s.id = h.session_id WHERE h.session_id = ? AND h.id = ?", (sid, hid))
        return out

    def games(self):
        from . import hud as hud_module
        rows = self._read("SELECT game, COUNT(*) AS n FROM hands WHERE " + hud_module.COUNTED + " GROUP BY game ORDER BY n DESC, game")
        return [{"game": r["game"], "name": played._game_name(r["game"]), "hands": r["n"]} for r in rows]

    # ---- the cached per-hand facts
    def _facts_version(self):
        return f"{FACTS_VERSION}|{handmath.EVALUATOR_VERSION}|{drawmath.MODEL_VERSION}"

    def _cached(self, hid):
        rows = self._read("SELECT version, facts_json FROM coach_facts WHERE hand_id = ?", (hid,))
        if rows and rows[0]["version"] == self._facts_version():
            return json.loads(rows[0]["facts_json"])
        return None

    def _store(self, hid, facts):
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute("INSERT OR REPLACE INTO coach_facts (hand_id, version, facts_json) VALUES (?,?,?)", (hid, self._facts_version(), canonical(facts)))
            except sqlite3.IntegrityError:                            # the hand was deleted meanwhile
                pass
            finally:
                conn.close()

    def _expensive(self, row, stored):
        """The push/fold, ICM and draw facts of one hand (what is worth caching)."""
        facts = {}
        game = row["game"]
        if game == "nlhe" and row["players"] == 2:
            facts["pushfold"] = pushfold_fact(stored)
        if row.get("tournament_id") and row["players"] >= 3 and row.get("players_left") == row["players"]:
            prizes = self.history.tournament_prizes(row["tournament_id"])
            facts["icm"] = icm_fact(stored, prizes)
        if game in drawmath.GAMES:
            facts["draws"] = draw_facts(self.history, row["session"], row["id"], row["hero"])
        return facts

    def _zone(self):
        return self.hud._zone() if self.hud is not None else None

    def _local_hour(self, stamp):
        when = datetime.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
        zone = self._zone()
        return (when.astimezone(zone) if zone is not None else when.astimezone()).hour

    def _unit_of(self, row):
        if row.get("rotation_id"):
            return None
        variant = hands_module.VARIANTS.get(row["game"])
        if variant is None or not row["big_blind"]:
            return None
        return "big bets" if variant.structure == "fixed-limit" else "bb"

    def _actions(self, ids):
        out = {}
        ids = list(ids)
        for i in range(0, len(ids), 400):
            chunk = ids[i:i + 400]
            for r in self._read("SELECT hand_id, idx, street, seat, is_hero, action, amount, to_call, pot_before, stack_before FROM actions WHERE hand_id IN ("
                                + ",".join("?" * len(chunk)) + ") ORDER BY hand_id, idx", chunk):
                out.setdefault(r["hand_id"], []).append(r)
        return out

    def facts(self, rows, chart_set, budget, now):
        """(facts, pending): the hand facts of `rows`, in order. Hands whose Decision maths or expensive facts are not stored yet are worked out until
        `budget` seconds are used; the rest are counted in `pending` and left out."""
        acts = self._actions(r["id"] for r in rows)
        started = time.monotonic()
        out, pending, worked = [], 0, 0
        solved = self._solved(rows)
        sessions = {}
        for row in rows:
            sid, hid = row["session"], row["id"]
            ev = played.evaluation(self.history, sid, hid)          # the stored Decision maths when the person has opened the hand; read, never written, here
            cached = self._cached(hid)
            missing = cached is None or (ev is None and "decisions" not in cached)
            if missing and worked and time.monotonic() - started > budget:
                pending += 1                                          # work not stored yet and this request's time is used up: the page asks again
                continue
            if missing:
                worked += 1
            stored = None
            if missing or (chart_set and row["game"] == "nlhe" and row["players"] == 2):
                try:
                    stored = self.history.load(sid, hid)
                except HandError:
                    continue
            if missing:
                # The same numbers evaluate_hand would store, kept in the coach's own cache: looking at the coach must not change which hands the Worth studying list scores.
                try:
                    cached = {} if cached is None else dict(cached)
                    if cached.get("_expensive") is None:
                        cached.update(self._expensive(row, stored))
                        cached["_expensive"] = True
                except (HandError, ValueError, KeyError, TypeError, drawmath.DrawMathError):
                    cached = {"_expensive": True}
                if ev is None:
                    try:
                        extracted = leaks.extract_record(hid, self.history.viewable(sid, hid, False), salt=self.history.salt(sid, hid, handmath.EVALUATOR_VERSION))
                    except (HandError, ValueError, KeyError, TypeError):
                        continue                                      # a hand the replay cannot read is not used
                    cached["decisions"] = extracted["decisions"]
                self._store(hid, cached)
            hero = row["hero"]
            all_decisions = ev["extract"]["decisions"] if ev is not None else cached["decisions"]
            decisions = [d for d in all_decisions if d["player"] == hero]
            if cached is None or (chart_set and row["game"] == "nlhe" and row["players"] == 2):
                stored = self.history.load(sid, hid)
            if cached is None:
                try:
                    cached = self._expensive(row, stored)
                except (HandError, ValueError, KeyError, TypeError, drawmath.DrawMathError):
                    cached = {}
                self._store(hid, cached)
            chart = None
            if chart_set and stored is not None:
                found = played.chart_check(stored, chart_set)
                if found:
                    chart = {**found, "frame": next((d["frame"] for d in decisions if d["street"] == "Preflop"), None)}
            pf = cached.get("pushfold")
            if pf:
                pf = {**pf, "frame": next((d["frame"] for d in decisions if d["street"] == "Preflop" and d["action"] != "post"), None)}
            ic = cached.get("icm")
            if ic:
                ic = {**ic, "frame": next((d["frame"] for d in decisions if d["street"] == "Preflop"), None)}
            calls = [d for d in all_decisions if d["action"] == "call" and d["player"] == hero]
            facts_acts = acts.get(hid, [])
            unit = self._unit_of(row)
            nl_cash = row["game"] == "nlhe" and not row.get("tournament_id") and not row.get("rotation_id")
            started_at = sessions.setdefault(sid, row["played_at"])
            minute = None
            if nl_cash:
                try:
                    t0 = datetime.strptime(started_at[:19], "%Y-%m-%dT%H:%M:%S")
                    t1 = datetime.strptime(row["played_at"][:19], "%Y-%m-%dT%H:%M:%S")
                    minute = int((t1 - t0).total_seconds() // 60)
                except ValueError:
                    minute = None
            vpip = None
            if nl_cash and facts_acts:
                vpip = bool(played._facts({"players": row["players"]}, facts_acts)["vpip"])
            out.append({"ref": _ref(sid, hid), "session": sid, "id": hid, "played_at": row["played_at"], "game": row["game"], "game_name": played._game_name(row["game"]),
                        "unit": unit, "big": row["big_blind"], "players": row["players"], "hero": hero, "tournament": bool(row.get("tournament_id")),
                        "decisions": decisions, "chart": chart, "pushfold": pf, "icm": ic, "solve": solved.get(_ref(sid, hid)), "draws": cached.get("draws"),
                        "plain": {"showdown": bool(row["went_to_showdown"]), "last_call_street": calls[-1]["street"] if calls else None, "won": row["result_chips"] > 0,
                                  "net_bb": row["result_bb"], "vpip": vpip, "hour": self._local_hour(row["played_at"]) if nl_cash else None, "session": sid, "seq": row["seq"],
                                  "minute_in_session": minute, "nl_cash": nl_cash}})
        return out, pending

    def _solved(self, rows):
        """{ref: [decision, ...]} for the hero's decisions in the stored solve of each hand (the most accurate one), from the stored solved lines."""
        if self.solves is None or not rows:
            return {}
        refs = {_ref(r["session"], r["id"]): r["hero"] for r in rows}
        try:
            solve_rows = self.solves._rows("WHERE status IN ('done', 'stopped') AND exploitability_pct IS NOT NULL AND source = 'played' AND kind = 'solve'")
        except (sqlite3.Error, OSError):
            return {}
        best = {}
        for r in solve_rows:
            if r["hand_ref"] in refs and (r["hand_ref"] not in best or (r["exploitability_pct"], r["id"]) < (best[r["hand_ref"]]["exploitability_pct"], best[r["hand_ref"]]["id"])):
                best[r["hand_ref"]] = r
        out = {}
        for ref, r in best.items():
            key = (r["id"], r.get("finished"), r["status"])
            if key not in self._solve_cache:
                try:
                    self._solve_cache[key] = self.solves.overlay({"solve": r["id"]}).get("overlay")
                except (OSError, ValueError, KeyError):
                    self._solve_cache[key] = None
            got = self._solve_cache[key]
            if not got:
                continue
            mine = []
            for d in got["decisions"]:
                m = d.get("mine")
                if not m or d.get("approximate") or d.get("status") != "ok" or not m.get("reaches") or got["sides"][d["side"]]["name"] != refs[ref]:
                    continue
                mine.append({"frame": d["frame"], "street": d["street"], "taken_label": d["taken_label"], "freq": float(m["strategy"][d["taken"]]),
                             "given_up_bb": float(m["given_up_bb"]), "too_close": bool(m["too_close"]), "best_label": m["best_label"], "solve_id": r["id"],
                             "exploitability_pct": r["exploitability_pct"]})
            if mine:
                out[ref] = mine
        return out

    # ---- the chart set
    def _chart_set(self):
        if self.charts is None:
            return None
        try:
            return self.charts.marked()
        except (ValueError, OSError):
            return None

    # ---- findings
    def _run(self, data):
        """(full analysis with its members, facts, the chart set, pending) for the range and game asked for."""
        data = data if isinstance(data, dict) else {}
        game = _check_game(data.get("game"))
        budget = data.get("work_seconds", self.WORK_SECONDS)
        if type(budget) not in (int, float) or isinstance(budget, bool) or not 0 <= budget <= 600:
            raise ValueError("work_seconds must be a number from 0 to 600")
        span, prev_span = self._spans(data)
        chart_set = self._chart_set()
        facts, pending = self.facts(self._rows(span, game), chart_set, budget, None)
        prev_facts, prev_pending = None, 0
        if prev_span is not None:
            prev_rows = self._rows(prev_span, game)
            prev_facts, prev_pending = self.facts(prev_rows, chart_set, budget, None) if pending == 0 else ([], len(prev_rows))
        out = analyse(facts, prev_facts if prev_pending == 0 else None, chart_set)
        out.update(range={k: span[k] for k in ("key", "first", "last", "label")}, game=game, games=self.games(), pending=pending, previous_pending=prev_pending,
                   complete=pending == 0 and prev_pending == 0, previous=None if prev_span is None else {"first": prev_span["first"], "last": prev_span["last"]},
                   chart=None if not chart_set else {"id": chart_set["id"], "name": chart_set["name"], "table": chart_set["table"], "stack_bb": chart_set["stack_bb"]},
                   yardsticks={k: {kk: v[kk] for kk in ("name", "definition", "limits")} for k, v in YARDSTICKS.items()}, left_out=list(LEFT_OUT),
                   rules={"confidence": CONFIDENCE_RULE, "listing": LISTING_RULE, "judgement": JUDGEMENT_NOTE,
                          "honest": ("Each item is where your play differed from a named yardstick, on how many opportunities, and with what confidence. A yardstick is a "
                                     "calculation, not the truth about the game, and results (winning or losing) are never used as evidence.")})
        return out, facts, chart_set

    def findings(self, data=None):
        return self._slim(self._run(data)[0])

    @staticmethod
    def _slim(out):
        """Members are kept inside the service for the chips and the walk-through; the page gets counts, not every pair."""
        out = dict(out)
        out["member_counts"] = {k: len(v) for k, v in out.pop("members").items()}
        return out

    # ---- chips on the Worth studying list
    def worth(self, data=None):
        """{hands: {ref: [{id, title}]}}: for each hand on the Worth studying list, the listed areas (of the range asked for) that it has a differing decision in."""
        out, _, chart_set = self._run(data)
        titles = {a["id"]: a["title"] for a in out["areas"]}
        listed = self.hud.worth()["hands"] if self.hud is not None else []
        rows = self._rows_by_ref([_ref(h["session"], h["id"]) for h in listed])
        facts, pending = self.facts(rows, chart_set, 0 if out["pending"] else self.WORK_SECONDS, None)
        mine = {}
        for c in candidates(facts, chart_set):
            if c["id"] not in titles:
                continue
            for item in c["items"]:
                if item["differs"]:
                    slot = mine.setdefault(item["ref"], {})
                    slot.setdefault(c["id"], {"id": c["id"], "title": titles[c["id"]], "frame": item["frame"]})
        return {"hands": {ref: sorted(v.values(), key=lambda x: x["id"]) for ref, v in mine.items()}, "areas": [{"id": k, "title": v} for k, v in titles.items()],
                "pending": pending + out["pending"], "digest": out["digest"]}

    # ---- the walk-through of one hand
    def walk(self, data):
        data = data if isinstance(data, dict) else {}
        sid, hid = data.get("session"), data.get("id")
        listed = self.hud.worth()["hands"] if self.hud is not None else []
        order = [{"session": h["session"], "id": h["id"]} for h in listed]
        if not sid or not hid:
            if order:
                sid, hid = order[0]["session"], order[0]["id"]
            else:
                rows = self._read("SELECT id, session_id FROM hands WHERE " + _counted() + " ORDER BY played_at DESC LIMIT 1")
                if not rows:
                    return {"hand": None, "order": [], "steps": [], "text": "No finished hand to walk through yet."}
                sid, hid = rows[0]["session_id"], rows[0]["id"]
        sid, hid = self.history._sid(sid), self.history._hid(hid)
        rows = self._rows_by_ref([_ref(sid, hid)])
        if not rows:
            raise ValueError("Unknown hand")
        chart_set = self._chart_set()
        facts, pending = self.facts(rows, chart_set, 600, None)
        if not facts:
            raise ValueError("That hand cannot be read")
        fact = facts[0]
        hero_ds = {d["frame"]: d for d in fact["decisions"]}
        lines, loose = {}, []
        for c in candidates([fact], chart_set):
            ystick = {**YARDSTICKS[c["yardstick"]], **c.get("ystick", {})}
            for item in c["items"]:
                line = {"finding": c["id"], "yardstick": ystick["name"], "note": item["note"], "differs": item["differs"], "title": c["title"]}
                if item["frame"] in hero_ds:
                    lines.setdefault(item["frame"], []).append(line)
                else:
                    loose.append(line)
        steps = []
        for frame, d in sorted(hero_ds.items()):
            margin = PRICE_MARGIN.get(d["basis"]) if d.get("basis") else None
            steps.append({"frame": frame, "street": d["street"], "action": d["action"], "to_call": d["to_call"], "faced": d["faced"], "pot_odds": d["pot_odds"],
                          "equity": d["equity"], "basis": d["basis"], "basis_text": _basis_phrase(d["basis"]) if d.get("basis") else None, "margin_points": margin,
                          "call_ev": d["call_ev"], "verdict": d["verdict"], "yardsticks": lines.get(frame, [])})
        pos = next((i for i, o in enumerate(order) if o["session"] == sid and o["id"] == hid), None)
        return {"hand": {"session": sid, "id": hid, "game_name": fact["game_name"], "played_at": fact["played_at"], "in_worth_list": pos is not None},
                "steps": steps, "hand_notes": loose, "order": order, "index": pos,
                "journal": journal_module.of_hand(self.history, hid),          # the person's own entries on this hand, shown back to the person only (never in a write-up, a digest or a share)
                "previous": None if pos in (None, 0) else order[pos - 1], "next": None if pos is None or pos + 1 >= len(order) else order[pos + 1],
                "text": ("Each step shows what the stored Decision maths and the yardsticks say about one decision of yours. Equity against the hands held uses the other "
                         "player's real cards, which you could not see; the margin is the size of difference that counts as a difference.")}

    # ---- the study plan becomes goals
    def plan_add(self, data):
        data = data if isinstance(data, dict) else {}
        ids = data.get("items")
        if type(ids) is not list or not ids or len(ids) > 3 or not all(type(i) is str for i in ids):
            raise ValueError("items must list one to three plan item ids")
        if self.goals is None:
            raise ValueError("Goals are not available")
        tz = data.get("tz")
        plan = self._run({k: data.get(k) for k in ("range", "from", "to", "game") if data.get(k) is not None})[0]["plan"]["items"]
        by_id = {i["id"]: i for i in plan}
        for ident in ids:
            if ident not in by_id:
                raise ValueError("That plan item is not in the plan any more")
        made = []
        for ident in ids:
            goal = {k: v for k, v in by_id[ident]["goal"].items()}
            if tz:
                goal["tz"] = tz
            made.append(self.goals.create(goal)["goal"])
        return {"goals": made}

    def status(self, data=None):
        return {"version": COACH_VERSION, "claude": claude_status()}

    # ---- Stage 3: "Have Claude write this up" (opt-in per click)
    def _example_text(self, ex):
        """One example hand as plain text for the write-up: positions only (Hero and Villain), the hero's own cards, the board and the actions in order. No names,
        no opponent cards, no result."""
        stored = self.history.load(ex["session"], ex["id"])
        hero = stored["played"]["hero"]
        names, n = {}, 0
        for p in stored["players"]:
            if p["name"] == hero:
                names[p["name"]] = "Hero"
            else:
                n += 1
                names[p["name"]] = "Villain" if len(stored["players"]) == 2 else f"Villain {n}"
        b = stored["blinds"]
        me = next(p for p in stored["players"] if p["name"] == hero)
        acts = []
        for a in stored["actions"]:
            who = names.get(a["player"], "Villain")
            if a["action"] == "draw":
                acts.append(f"{who} drew {len(a.get('discard') or [])}")
            else:
                acts.append(f"{who} {a['action']}" + (f" {a['amount']}" if a.get("amount") else ""))
        seats = ", ".join(f"{names[p['name']]} stack {p['stack']}" for p in stored["players"])
        text = (f"{stored['played'].get('game_name', stored.get('variant', ''))}, blinds {b['small']}/{b['big']}" + (f", ante {b['ante']}" if b.get("ante") else "")
                + f". {seats}. Hero holds {' '.join(me.get('cards') or [])}."
                + (f" Board {' '.join(stored['board'])}." if stored.get("board") else "") + " Actions in order: " + "; ".join(acts) + ".")
        return text[:900]

    def payload(self, data):
        """(payload, analysis): exactly what a write-up request would send, built only from the computed findings. Raises while hands are still being worked out."""
        out, _, _ = self._run(data)
        if out["pending"] or out["previous_pending"]:
            raise ValueError("Some hands are still being worked out. Wait for the coach page to finish, then ask again.")
        shown = 0
        findings = []
        for f in out["areas"][:TOP]:
            ex_texts = []
            for ex in f["examples"][:2]:
                if shown >= MAX_PAYLOAD_HANDS:
                    break
                try:
                    ex_texts.append({"frame": ex["frame"], "hand": self._example_text(ex)})
                    shown += 1
                except (HandError, KeyError, StopIteration):
                    continue
            findings.append({
                "id": f["id"], "title": f["title"], "yardstick": f["yardstick"]["name"], "yardstick_definition": f["yardstick"]["definition"],
                "yardstick_limits": f["yardstick"]["limits"], "opportunities": f["opportunities"], "differed": f["count"], "percent_differed": f["rate"],
                "interval_percent": f["interval"], "confidence": f["confidence"]["label"], "confidence_rule": f["confidence"]["text"],
                "estimated_cost": f["cost"]["text"] if f["cost"] else None, "previous_period": f["trend"]["text"] if f["trend"] else None,
                "where": f["where"], "next_step": f["next_step"]["label"], "examples": ex_texts})
        payload = {"range": out["range"]["label"], "game": next((g["name"] for g in out["games"] if g["game"] == out["game"]), "all games"), "hands_read": out["hands"],
                   "coach_version": out["version"], "findings": findings,
                   "held_up": [{"id": h["id"], "title": h["title"], "opportunities": h["opportunities"], "matched": h["opportunities"] - h["count"], "yardstick": h["yardstick"]["name"]}
                               for h in out["held"][:6]],
                   "study_plan": [{"finding": i["finding"], "text": i["text"]} for i in out["plan"]["items"]]}
        return payload, out

    def _request(self, payload, model):
        return {"model": model, "max_tokens": CLAUDE_MAX_TOKENS, "system": CLAUDE_SYSTEM,
                "messages": [{"role": "user", "content": canonical(payload)}]}

    def preview(self, data):
        """What a write-up would send, before anything is sent: the exact payload, its size, that it costs money, and whether it can be sent now."""
        payload, out = self.payload(data)
        st = claude_status()
        request = self._request(payload, st["model"])
        chars = len(canonical(request["messages"][0]["content"])) + len(CLAUDE_SYSTEM)
        tokens_in = math.ceil(chars / 3.5)
        digest = hashlib.sha256(canonical({"payload": payload, "system": CLAUDE_SYSTEM, "model": st["model"]}).encode("utf-8")).hexdigest()[:16]
        low = (tokens_in * PRICE_IN_MICRO + 400 * PRICE_OUT_MICRO) / 1e6
        high = (tokens_in * PRICE_IN_MICRO + CLAUDE_MAX_TOKENS * PRICE_OUT_MICRO) / 1e6
        return {"available": st["available"], "model": st["model"], "digest": digest, "payload": payload, "payload_text": json.dumps(payload, indent=1, sort_keys=True),
                "system": CLAUDE_SYSTEM, "input_tokens_estimate": tokens_in, "max_output_tokens": CLAUDE_MAX_TOKENS,
                "cost_estimate_usd": [round(low / 1e6, 4), round(high / 1e6, 4)],
                "cost_text": (f"Sending this costs money: about {tokens_in} input tokens and up to {CLAUDE_MAX_TOKENS} output tokens, which is roughly "
                              f"${low / 1e6:.3f} to ${high / 1e6:.3f} at ${PRICE_IN_MICRO / 1e6:g} and ${PRICE_OUT_MICRO / 1e6:g} per million tokens (a rough estimate: your account's own price list decides)."),
                "sends": ("Only the computed findings of this range: the area titles, the yardstick names and definitions, the counts, rates and confidence labels, the estimated costs, "
                          f"the next steps, and up to {MAX_PAYLOAD_HANDS} example hands as plain text with Hero and Villain in place of names, your own hole cards, the board and the actions. "
                          "No names, no opponent hole cards, no results, no notes, no account details."),
                "setup": None if st["available"] else st["setup"], "digest_of_findings": out["digest"]}

    def write(self, data, transport=None, gate=None):
        """Send the previewed findings to the Anthropic API (only when the person pressed the button for exactly this preview) and store the note.
        `transport(request, key)` can be injected like vision.read_photo's; `gate` (server mode) has before() to reserve the plan's allowance and after(usage, ok)."""
        data = data if isinstance(data, dict) else {}
        if data.get("confirm") is not True:
            raise ValueError("Writing this up costs money and sends the previewed findings: it needs confirm: true")
        pre = self.preview(data)
        if data.get("digest") != pre["digest"]:
            raise ValueError("The findings changed since the preview was shown: look at the preview again before sending")
        key = vision.api_key()
        if not key:
            raise ValueError("The Claude write-up is not set up. " + vision.status()["setup"])
        request = self._request(pre["payload"], pre["model"])
        if gate is not None:
            gate.before()
        ok, usage = False, {}
        try:
            answer = (transport or self.transport or vision._http)(request, key)
            usage = answer.get("usage", {}) if isinstance(answer, dict) else {}
            text = "".join(b.get("text", "") for b in answer.get("content", []) if b.get("type") == "text").strip()
            if not text:
                raise ValueError("Claude returned no text")
            ok = True
        finally:
            if gate is not None:
                gate.after(usage, ok)
        text = text[:6000]
        warnings = validate_note(text, pre["payload"])
        span = self.hud.span(data)
        first, last = span["first"] or "all", span["last"] or "all"
        game = _check_game(data.get("game")) or ""
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute("INSERT OR REPLACE INTO coach_notes (created, first_day, last_day, game, coach_version, digest, model, note, warnings_json) VALUES (?,?,?,?,?,?,?,?,?)",
                             (self.history._stamp(), first, last, game, COACH_VERSION, pre["digest_of_findings"], pre["model"], text, canonical(warnings)))
            finally:
                conn.close()
        return {"note": self._note_view(first, last, game, current=pre["digest_of_findings"]), "usage_seen": bool(usage)}

    def _note_view(self, first, last, game, current=None):
        rows = self._read("SELECT * FROM coach_notes WHERE first_day = ? AND last_day = ? AND game = ?", (first, last, game))
        if not rows:
            return None
        r = rows[0]
        stale = None if current is None else (r["digest"] != current or r["coach_version"] != COACH_VERSION)
        return {"text": r["note"], "created": r["created"], "model": r["model"], "coach_version": r["coach_version"], "digest": r["digest"], "range": {"first": first, "last": last},
                "game": game, "warnings": json.loads(r["warnings_json"]), "stale": stale,
                "label": f"Written by Claude ({r['model']}) from the numbers the site computed for this range, on {r['created'][:10]}. It is not a new analysis and can be wrong: check it against the findings above."}

    def note(self, data):
        data = data if isinstance(data, dict) else {}
        span = self.hud.span(data)
        first, last = span["first"] or "all", span["last"] or "all"
        game = _check_game(data.get("game")) or ""
        current = None
        out, _, _ = self._run({**{k: data.get(k) for k in ("range", "from", "to", "game") if data.get(k) is not None}, "work_seconds": 0})
        if not out["pending"] and not out["previous_pending"]:
            current = out["digest"]
        view = self._note_view(first, last, game, current=current)
        if view is not None and current is None:
            view["label"] += " Whether it is out of date is not known until every hand in the range has been worked out."
        return {"note": view}

    def note_delete(self, data):
        data = data if isinstance(data, dict) else {}
        span = self.hud.span(data)
        first, last = span["first"] or "all", span["last"] or "all"
        game = _check_game(data.get("game")) or ""
        with self.history.lock:
            conn = self.history.connect()
            try:
                cur = conn.execute("DELETE FROM coach_notes WHERE first_day = ? AND last_day = ? AND game = ?", (first, last, game))
            finally:
                conn.close()
        return {"deleted": cur.rowcount}

    # ---- handle (routes under /api/coach/)
    def handle(self, path, data):
        name = path[len("/api/coach/"):] if path.startswith("/api/coach/") else path
        data = data if isinstance(data, dict) else {}
        table = {"findings": self.findings, "worth": self.worth, "walk": self.walk, "plan-add": self.plan_add, "status": self.status, "preview": self.preview,
                 "write": self.write, "note": self.note, "note-delete": self.note_delete}
        if name not in table:
            raise ValueError("Unknown operation")
        return table[name](data)
