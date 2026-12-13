"""Decision maths for replayed hands: pot odds, equity arithmetic and break-even figures.

This is arithmetic, not a solution of the game. It ignores future betting and the ranges the
players hold, so nothing here is called optimal or a solver result. Pot and odds figures come
exactly from the engine's chip counts; equity figures that are sampled say so and carry their
sample count.
"""
from itertools import combinations
from math import comb
from random import Random

from pokerkit import Deck

from .variants import deck_of, evaluate

EVALUATOR = "decision-maths"
EVALUATOR_VERSION = 1         # bump whenever a number or flag this module produces can change (a test pins a fixture)
FLAG_MARGIN = 5.0             # percentage points between equity and pot odds before a verdict leans either way
# Measured cost of one hand evaluation, by hole-card count (milliseconds). Used to keep a replay fast:
# the sample count is chosen from this table, never from the clock, so results stay deterministic.
EVAL_MS = {2: 0.24, 4: 0.9, 5: 1.4, 6: 2.1}
REPLAY_BUDGET_MS = 2200.0     # rough total for every equity calculation in one replay
RANDOM_EXTRA_MS = 1200.0      # random-hand equity is also worked out beside known equity only while this much budget is left
KNOWN_CAP_MS = 2000.0         # most one "against the hands held" calculation may spend in Hold'em
KNOWN_CAP_OMAHA_MS = 1200.0   # the same for the Omaha family, whose hands cost far more to evaluate
RANDOM_CAP_MS = 300.0         # most one "against random hands" calculation may spend
MIN_RANDOM_SAMPLES = 40
MAX_RANDOM_SAMPLES = 800
MIN_KNOWN_SAMPLES = 100
MAX_KNOWN_SAMPLES = 4000


def eval_cost(variant) -> float:
    return EVAL_MS.get(variant.hole_cards, 2.1) * (1 + 0.6 * (len(variant.hand_types) - 1))


class Budget:
    """Deterministic spending plan: each equity calculation is charged its modelled cost."""

    def __init__(self, total=REPLAY_BUDGET_MS):
        self.left = total

    def allow(self, cap):
        return max(25.0, min(cap, self.left))

    def spend(self, ms):
        self.left -= ms


def _share(made_by_player, mine):
    """Pot share of `mine` among the evaluated hands (split pots count fractionally)."""
    live = [i for i in range(len(next(iter(made_by_player.values())))) if any(m[i] is not None for m in made_by_player.values())]
    total = 0.0
    for i in live:
        best = max(m[i] for m in made_by_player.values() if m[i] is not None)
        winners = [n for n, m in made_by_player.items() if m[i] is not None and m[i] == best]
        if mine in winners:
            total += 1 / len(winners) / len(live)
    return total


def known_equity(variant, hands, board, dead, budget, seed=0):
    """Every live hand known: shares over all remaining boards when that is cheap enough, else sampled."""
    from .hands import equities
    unit = eval_cost(variant) * len(hands)
    ceiling = KNOWN_CAP_MS if variant.hole_cards == 2 else KNOWN_CAP_OMAHA_MS
    # Counting every board is allowed whenever it fits the ceiling, even if the budget is spent; sampling uses what is left.
    result = equities(variant, hands, board, dead, seed, max_ms=budget.allow(ceiling), min_samples=MIN_KNOWN_SAMPLES, exact_ms=ceiling)
    budget.spend(result["samples"] * unit)
    return result


def random_equity(variant, hole, board, dead, opponents, seed, budget):
    """Share of the pot `hole` wins against `opponents` random hands. Sampled and seeded.
    Returns (share, samples, opponents_used)."""
    known = set(hole) | set(board) | set(dead)
    rest = [c for c in deck_of(variant) if c not in known]       # Short Deck deals its 36 cards, never a two to five
    size, need = variant.hole_cards, 5 - len(board)
    opponents = max(1, min(opponents, (len(rest) - need) // size))
    unit = eval_cost(variant) * (1 + opponents)
    samples = int(max(MIN_RANDOM_SAMPLES, min(MAX_RANDOM_SAMPLES, budget.allow(RANDOM_CAP_MS) / unit)))
    rng = Random(seed)
    total = 0.0
    for _ in range(samples):
        draw = rng.sample(rest, size * opponents + need)
        full = list(board) + draw[size * opponents:]
        made = {"me": evaluate(variant, list(hole), full)}
        for i in range(opponents):
            made[i] = evaluate(variant, draw[i * size:(i + 1) * size], full)
        total += _share(made, "me")
    budget.spend(samples * unit)
    return total / samples, samples, opponents


def stud_share(variant, hole, opponent_ups, dead, rng, samples):
    """Sampled share of the pot (split pots count fractionally) of a stud hand against opponents of whom only the up
    cards are known: everything else, their down cards and every card still to come for them and for us, is
    drawn from the cards nobody has seen. Returns None when the unseen cards cannot cover the hands."""
    STUD_CARDS = variant.hole_cards                  # cards a hand has at the end (seven in Seven-Card Stud)
    known = set(hole) | {c for ups in opponent_ups for c in ups} | set(dead)
    rest = [c for c in Deck.STANDARD if c not in known]
    needs = [STUD_CARDS - len(hole)] + [STUD_CARDS - len(ups) for ups in opponent_ups]
    if sum(needs) > len(rest):
        return None
    total = 0.0
    for _ in range(samples):
        draw = rng.sample(rest, sum(needs))
        made = {"me": evaluate(variant, list(hole) + draw[:needs[0]], [])}
        at = needs[0]
        for i, ups in enumerate(opponent_ups):
            made[i] = evaluate(variant, list(ups) + draw[at:at + needs[i + 1]], [])
            at += needs[i + 1]
        total += _share(made, "me")
    return total / samples


def stud_equity(variant, hole, opponent_ups, dead, seed, budget):
    """The equity a stud player has against the up cards on the table, as (share, samples, opponents) or None.
    The sample count comes from the cost table, never the clock, so a replay gives the same number every time."""
    unit = eval_cost(variant) * (1 + len(opponent_ups)) * 0.3
    samples = int(max(MIN_RANDOM_SAMPLES, min(MAX_RANDOM_SAMPLES, budget.allow(RANDOM_CAP_MS) / unit)))
    share = stud_share(variant, hole, opponent_ups, dead, Random(seed), samples)
    if share is None:
        return None
    budget.spend(samples * unit)
    return share, samples, len(opponent_ups)


# ---------- the numbers ----------
def pct(value) -> float:
    return round(value * 100, 1)


def _plain(percent) -> str:
    return f"{round(percent):d}%"


def _odds_to_one(pot, call) -> str:
    ratio = round(pot / call, 1)
    return f"{ratio:g}"


def decide(*, name, street, to_call, pot, stack, effective, did, amount, bet_before, top_bet,
           all_in=False, known=None, random=None, money=lambda n: f"{n:,}", visible=None, no_equity=None) -> dict:
    """Build the decision record for one action, from chip counts taken before it was applied.
    `known` is (share, exact) against the hands actually held; `random` is (share, samples, opponents)
    against random hands; `visible` (stud) is (share, samples, opponents) against the up cards on the table
    with every unseen card sampled. Any may be None when it cannot be computed; `no_equity` then says why."""
    out = {"street": street, "to_call": to_call, "pot_before": pot, "stack": stack,
           "spr": round(effective / pot, 1) if pot else None, "action": did, "amount": amount, "all_in": all_in}
    equity = basis = None
    exact = False
    if known is not None:
        out["equity_known"] = pct(known[0])
        out["equity_known_exact"] = bool(known[1])
        equity, basis, exact = known[0], "known", bool(known[1])
    if random is not None:
        out["equity_random"] = pct(random[0])
        out["equity_random_samples"] = random[1]
        out["equity_random_opponents"] = random[2]
        if equity is None:
            equity, basis, exact = random[0], "random", False
    if visible is not None:
        out["equity_visible"] = pct(visible[0])
        out["equity_visible_samples"] = visible[1]
        out["equity_visible_opponents"] = visible[2]
        if equity is None:
            equity, basis, exact = visible[0], "visible", False
    out["basis"] = basis
    if no_equity and equity is None:
        out["no_equity"] = no_equity
    facing = to_call > 0
    need = to_call / (pot + to_call) if facing else None
    if facing:
        out["pot_odds"] = pct(need)
        out["odds_to_one"] = float(f"{pot / to_call:.1f}")
    if did in ("bet", "raise", "all-in"):
        risk = amount - bet_before
        out["risk"] = risk
        if top_bet == 0:
            if pot:                                   # a stud hand without antes can open with nothing in the pot
                out["size_pct"] = round(amount / pot * 100)
        else:
            out["size_pct"] = round((amount - top_bet) / (pot + to_call) * 100)
        out["bluff_breakeven"] = pct(risk / (risk + pot))
        out["defend"] = pct(pot / (pot + risk))
    if did == "call" and equity is not None:
        out["call_ev"] = round(equity * (pot + to_call) - to_call, 1)     # win the pot plus our call, or lose the call
        out["ev_basis"] = basis
    if did == "fold" and facing and equity is not None:
        out["equity_given_up"] = pct(equity)
    gap = None if equity is None or need is None else (equity - need) * 100
    flag = None
    if gap is not None:
        if did == "call" and gap < -FLAG_MARGIN:
            flag = "paid"
        elif did == "fold" and gap > FLAG_MARGIN:
            flag = "folded-ahead"
    out["flag"] = flag
    out["verdict"] = _verdict(out, equity, basis, gap, exact if basis else False, money)
    return out


def _basis_phrase(basis):
    return {"known": "against the hands held", "visible": "against the up cards showing"}.get(basis, "against random hands")


def _own(equity, basis, exact):
    """'about 38% against the hands held' (no 'about' when every board was counted)."""
    return f"{'' if exact else 'about '}{_plain(equity * 100)} {_basis_phrase(basis)}"


def _lean(gap, favour, against):
    if gap > FLAG_MARGIN:
        return f" The numbers favour {favour}."
    if gap < -FLAG_MARGIN:
        return f" The numbers favour {against}."
    return " Close on the numbers."


def _verdict(d, equity, basis, gap, exact, money) -> str:
    did, pot, call = d["action"], d["pot_before"], d["to_call"]
    own = _own(equity, basis, exact) if equity is not None else None
    if did == "bring-in":
        return f"Brought it in for {money(d['amount'])}: the opening card made this a forced bet, not a choice."
    if did == "fold":
        if not call:
            return "Folded when checking was free."
        text = f"Folded getting {_odds_to_one(pot, call)} to 1, needing {_plain(d['pot_odds'])} to call"
        if own is None:
            return text + ". " + (d.get("no_equity") or "The cards are not all known, so no equity figure.")
        return text + f", with {own}." + _lean(gap, "calling", "folding")
    if did == "check":
        return "Checked" + (f" with {own}." if own else ".")
    if did == "call":
        words = f"Called {'all in for ' if d['all_in'] else ''}{money(call)} into {money(pot)}: needed {_plain(d['pot_odds'])}"
        if own is None:
            return words + " to break even. " + (d.get("no_equity") or "The cards are not known, so no equity figure.")
        ev = d["call_ev"]
        result = (f"Calling shows a profit of about {money(round(ev))} on these numbers." if round(ev) > 0 else
                  f"Calling shows a loss of about {money(round(-ev))} on these numbers." if round(ev) < 0 else
                  "Calling shows about break-even on these numbers.")
        return words + f", had {own}. {result}" + _lean(gap, "calling", "folding")
    # bet, raise, all in
    if did == "all-in":
        head = f"Went all in for {money(d['amount'])} into {money(pot)}"
    elif did == "bet":
        head = (f"Bet {money(d['amount'])} into {money(pot)} ({d['size_pct']}% of the pot)" if "size_pct" in d
                else f"Bet {money(d['amount'])} into an empty pot")
    else:
        head = f"Raised to {money(d['amount'])} ({d['size_pct']}% of the pot after calling)"
    text = (head + f". A pure bluff needs folds about {_plain(d['bluff_breakeven'])} of the time; "
            f"defending at least {_plain(d['defend'])} stops it from profiting.")
    return text + (f" Their hand had {own}." if own else "")


def review_row(frame_index, player, decision) -> dict:
    equity = decision.get("equity_known") if decision["basis"] == "known" else \
        decision.get("equity_visible") if decision["basis"] == "visible" else decision.get("equity_random")
    return {"frame": frame_index, "player": player, "street": decision["street"], "action": decision["action"],
            "amount": decision["amount"], "pot_odds": decision.get("pot_odds"),
            "equity": equity if decision["basis"] else None, "basis": decision["basis"],
            "flag": decision["flag"], "verdict": decision["verdict"]}
