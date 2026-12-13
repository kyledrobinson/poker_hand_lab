"""ICM shove or fold: the two-player shove-or-fold game with prize equity (Malmuth-Harville) in place of chips.

One player (the shover, the small blind) may only shove all-in or fold, and one (the caller, the big blind) may only call or fold when
shoved at. Every other player is assumed to fold, so they only matter through their stacks: they post their ante, which is dead money,
and keep what they have. Each outcome of the hand leaves every player with some stack, and a player's utility in that outcome is the
prize equity of that stack under the Malmuth-Harville model (icm.py), computed exactly. A call is an all-in for the smaller of the two
stacks (the bigger stack keeps the rest); ties count as half a win and half a loss. Hands are the 169 starting-hand classes and the
matchup equities are the all-in equities of data/preflop_equity.json, the same table the chip-EV chart (pushfold.py) uses.

The utilities of the two players are not opposites (the other players gain or lose too), so this is not a zero-sum game. The solver
is regret matching with CFR+ updates and linear averaging, in the style of pushfold.py. How close the result is to equilibrium is
measured, not assumed: `nash_conv` is the sum of what each side could gain by best-responding to the other (in shares of the prize
pool), the strategies with the smallest value seen are kept, and the solve stops below TARGET or after MAX_ITERATIONS.

The same code solves the chip-EV version of the same spot (utility = chips), for the chart beside it. With two players left the two
games have the same equilibrium, which the tests check against pushfold.py.

What this is: the solved two-player shove-or-fold game under the Malmuth-Harville model, with everyone else assumed to fold. It is
not the solution to tournament poker, and not "GTO".
"""
from functools import lru_cache
import time

from . import icm
from .ranges import CLASSES, combos_of
from . import pushfold

try:
    from math import sumprod as _sumprod
except ImportError:                                  # Python before 3.12
    from operator import mul

    def _sumprod(a, b):
        return sum(map(mul, a, b))

MODEL_PHRASE = "the solved two-player shove-or-fold game under the Malmuth-Harville model, with everyone else assumed to fold"
TARGET = 0.000001            # stop once nash_conv (a share of the prize pool) is below this
MAX_ITERATIONS = 4000
CHECK_EVERY = 20
MAX_PLAYERS = icm.EXACT_MAX
ASSUMPTIONS = ("Two players act: the shover (small blind) may only shove all-in or fold, the caller (big blind) may only call or fold. Every other "
               "player folds and posts only the ante. No other bet size exists. Equities are all-in equities from the sampled 169x169 table, with "
               "no rake. Prize equity is the Malmuth-Harville model (a model: it ignores skill, position and the blinds still to come).")
NOT_CLAIMED = "This is not tournament-optimal play and not GTO: it is " + MODEL_PHRASE + "."


class ICMPushFoldError(icm.ICMError):
    pass


# ---------- the spot ----------
def _whole(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ICMPushFoldError(f"{name} must be a whole number from {low} to {high}")
    return value


def parse_spot(data):
    """A validated spot from a request: {stacks, payouts, sb, bb, ante, shover, caller} with 0-based players. Raises ICMPushFoldError."""
    if type(data) is not dict:
        raise ICMPushFoldError("The request must be an object")
    stacks, payouts = data.get("stacks"), data.get("payouts")
    if type(stacks) is not list or not 2 <= len(stacks) <= MAX_PLAYERS:
        raise ICMPushFoldError(f"Give 2 to {MAX_PLAYERS} stacks")
    if any(type(s) is not int or not 1 <= s <= 10 ** 9 for s in stacks):
        raise ICMPushFoldError("Stacks must be whole numbers of chips, at least 1")
    if type(payouts) is not list or not 1 <= len(payouts) <= len(stacks):
        raise ICMPushFoldError("Give one prize for each paid place, no more places than players")
    if any(type(p) not in (int, float) or p != p or not 0 < p <= 1e15 for p in payouts):
        raise ICMPushFoldError("Prizes must be numbers above zero")
    if any(payouts[i] < payouts[i + 1] for i in range(len(payouts) - 1)):
        raise ICMPushFoldError("Prizes must not increase from first place down")
    n = len(stacks)
    bb = _whole(data.get("bb"), "The big blind", 2, 10 ** 8)
    sb = _whole(data.get("sb"), "The small blind", 1, bb)
    ante = _whole(data.get("ante", 0), "The ante", 0, bb)
    shover, caller = data.get("shover"), data.get("caller")
    if type(shover) is not int or type(caller) is not int or not (1 <= shover <= n and 1 <= caller <= n) or shover == caller:
        raise ICMPushFoldError("Pick two different players: who shoves and who can call (numbered from 1)")
    shover, caller = shover - 1, caller - 1
    if stacks[shover] < bb + ante or stacks[caller] < bb + ante:
        raise ICMPushFoldError("The shover and the caller must each have at least the big blind plus the ante: a player with less is all in "
                               "just by posting, and then there is no decision to solve")
    if any(s < ante for s in stacks):
        raise ICMPushFoldError("Every player must be able to post the ante")
    return {"stacks": [int(s) for s in stacks], "payouts": [float(p) for p in payouts], "sb": sb, "bb": bb, "ante": ante,
            "shover": shover, "caller": caller}


def outcomes(spot):
    """The four ways the hand can end, as final stack lists: the shover folds, the shover shoves and the caller folds, the call and the
    shover wins, the call and the shover loses (a tie is half of each)."""
    stacks, ante, sb, bb = spot["stacks"], spot["ante"], spot["sb"], spot["bb"]
    s, c, n = spot["shover"], spot["caller"], len(stacks)
    others_ante = ante * (n - 2)
    base = [v - ante for v in stacks]                        # everyone has posted the ante
    E = min(stacks[s], stacks[c])                            # what each of the two puts in on a call, antes and blinds included

    def make(shover, caller):
        out = list(base)
        out[s], out[c] = shover, caller
        return out
    pot = n * ante + sb + bb
    return {
        "fold": make(stacks[s] - ante - sb, stacks[c] + others_ante + ante + sb),
        "no_call": make(stacks[s] + others_ante + ante + bb, stacks[c] - ante - bb),
        "win": make(stacks[s] + E + others_ante, stacks[c] - E),
        "lose": make(stacks[s] - E, stacks[c] + E + others_ante),
        "pot": pot, "risk": E,
    }


def _utilities(spot, mode):
    """For each outcome, (shover utility, caller utility) in shares of the pool (ICM) or of all the chips (chip-EV)."""
    outs = outcomes(spot)
    s, c = spot["shover"], spot["caller"]
    payouts = spot["payouts"]
    total_chips = sum(spot["stacks"])
    pool = sum(payouts[:len(spot["stacks"])])
    res = {}
    for key in ("fold", "no_call", "win", "lose"):
        stacks = outs[key]
        if mode == "icm":
            eq = icm.exact_equities(stacks, payouts)
            res[key] = (eq[s] / pool, eq[c] / pool)
        else:
            res[key] = (stacks[s] / total_chips, stacks[c] / total_chips)
    return res, outs


# ---------- the solver ----------
@lru_cache(maxsize=64)
def _solve(key):
    stacks, payouts, sb, bb, ante, shover, caller, mode = key
    spot = {"stacks": list(stacks), "payouts": list(payouts), "sb": sb, "bb": bb, "ante": ante, "shover": shover, "caller": caller}
    started = time.perf_counter()
    util, outs = _utilities(spot, mode)
    F_s, F_c = util["fold"]
    N_s, N_c = util["no_call"]
    W_s, W_c = util["win"]            # the shover wins the all-in
    L_s, L_c = util["lose"]           # the shover loses it
    data = pushfold.table()
    equity, weights, meta = data["equity"], data["weights"], data["meta"]
    n = len(CLASSES)
    total = float(sum(map(sum, weights)))
    pj = [[weights[a][b] / total for b in range(n)] for a in range(n)]
    prior = [sum(row) for row in pj]
    dW_s, dW_c = W_s - L_s, W_c - L_c                        # the shover's value of winning the all-in over losing it; the caller's value when the shover wins over when he loses
    # Ms[a][b]: chance of the pair times what a call is worth over a no-call to the shover; Mc[b][a]: the same for the caller
    Ms = [[pj[a][b] * (equity[a][b] * dW_s + L_s - N_s) for b in range(n)] for a in range(n)]
    Mc = [[pj[a][b] * (equity[a][b] * dW_c + L_c - N_c) for a in range(n)] for b in range(n)]
    base_s = [prior[a] * (N_s - F_s) for a in range(n)]

    def edge_s(a, y):
        return base_s[a] + _sumprod(Ms[a], y)

    def edge_c(b, x):
        return _sumprod(Mc[b], x)

    def nash_conv(x, y):
        es = [edge_s(a, y) for a in range(n)]
        ec = [edge_c(b, x) for b in range(n)]
        gain_s = sum(max(0.0, e) for e in es) - sum(x[a] * es[a] for a in range(n))
        gain_c = sum(max(0.0, e) for e in ec) - sum(y[b] * ec[b] for b in range(n))
        return gain_s + gain_c

    r_shove, r_fold, r_call, r_pass = [0.0] * n, [0.0] * n, [0.0] * n, [0.0] * n
    x, y = [0.5] * n, [0.5] * n
    x_sum, y_sum = [0.0] * n, [0.0] * n
    weight_sum = 0.0
    iteration, best, best_value = 0, None, float("inf")
    while iteration < MAX_ITERATIONS:
        iteration += 1
        for a in range(n):
            edge = edge_s(a, y)
            r_shove[a] = max(0.0, r_shove[a] + (1 - x[a]) * edge)
            r_fold[a] = max(0.0, r_fold[a] - x[a] * edge)
            both = r_shove[a] + r_fold[a]
            x[a] = r_shove[a] / both if both > 0 else 0.5
        for b in range(n):
            edge = edge_c(b, x)
            r_call[b] = max(0.0, r_call[b] + (1 - y[b]) * edge)
            r_pass[b] = max(0.0, r_pass[b] - y[b] * edge)
            both = r_call[b] + r_pass[b]
            y[b] = r_call[b] / both if both > 0 else 0.5
        weight_sum += iteration
        for k in range(n):
            x_sum[k] += iteration * x[k]
            y_sum[k] += iteration * y[k]
        if iteration % CHECK_EVERY == 0:
            xs, ys = [v / weight_sum for v in x_sum], [v / weight_sum for v in y_sum]
            value = nash_conv(xs, ys)
            if value < best_value:
                best, best_value = (xs, ys), value
            if value < TARGET:
                break
    if best is None or iteration % CHECK_EVERY:
        xs, ys = [v / weight_sum for v in x_sum], [v / weight_sum for v in y_sum]
        value = nash_conv(xs, ys)
        if value < best_value:
            best, best_value = (xs, ys), value
    xs, ys = best
    es = [edge_s(a, ys) for a in range(n)]
    reach = [sum(pj[a][b] * xs[a] for a in range(n)) for b in range(n)]
    ec = [(edge_c(b, xs) / reach[b]) if reach[b] > 1e-12 else None for b in range(n)]
    combos = [combos_of(c) for c in CLASSES]
    value_s = sum(prior[a] * F_s + xs[a] * es[a] for a in range(n))
    value_c = sum(pj[a][b] * (xs[a] * (ys[b] * (equity[a][b] * W_c + (1 - equity[a][b]) * L_c) + (1 - ys[b]) * N_c) + (1 - xs[a]) * F_c)
                  for a in range(n) for b in range(n))
    return {"mode": mode, "shove": [round(v, 4) for v in xs], "call": [round(v, 4) for v in ys],
            "shove_pct": round(100 * sum(c * v for c, v in zip(combos, xs)) / 1326, 3), "call_pct": round(100 * sum(c * v for c, v in zip(combos, ys)) / 1326, 3),
            "shove_edge": [None if prior[a] <= 0 else round(es[a] / prior[a], 6) for a in range(n)], "call_edge": [None if v is None else round(v, 6) for v in ec],
            "value_shover": value_s, "value_caller": value_c, "nash_conv": best_value, "iterations": iteration, "converged": best_value < TARGET,
            "target": TARGET, "seconds": round(time.perf_counter() - started, 3),
            "utilities": {"fold": [F_s, F_c], "no_call": [N_s, N_c], "win": [W_s, W_c], "lose": [L_s, L_c]},
            "equity_max_se_points": round(100 * meta["max_se"], 2), "equity_samples": meta["samples"]}


def _key(spot, mode):
    return (tuple(spot["stacks"]), tuple(spot["payouts"]), spot["sb"], spot["bb"], spot["ante"], spot["shover"], spot["caller"], mode)


def required_equity(util):
    """The caller's equity needed to call a shove: calling and winning is worth (1 - e) of the way from losing to winning, so call = fold
    at e = (N_c - L_c) / (W_c - L_c) where W_c is the caller's value when he wins and L_c when he loses. `util` is a solution's utilities."""
    win_c, lose_c, no_call_c = util["lose"][1], util["win"][1], util["no_call"][1]     # the caller wins when the shover loses
    span = win_c - lose_c
    return None if span <= 1e-15 else (no_call_c - lose_c) / span


def solve(data):
    """/api/icm/pushfold: the ICM solution and the chip-EV solution of the same spot, what changes, and the risk premium of the caller."""
    spot = parse_spot(data)
    started = time.perf_counter()
    icm_sol = _solve(_key(spot, "icm"))
    chip_sol = _solve(_key(spot, "chips"))
    pool = sum(spot["payouts"])
    outs = outcomes(spot)
    shift = lambda a, b: [round(p - q, 4) for p, q in zip(a, b)]
    req_icm, req_chip = required_equity(icm_sol["utilities"]), required_equity(chip_sol["utilities"])
    s, c = spot["shover"], spot["caller"]
    pair = icm.bubble_factor([float(v) for v in spot["stacks"]], spot["payouts"], c, s)
    risk_bb = outs["risk"] / spot["bb"]
    return {
        "spot": {**spot, "shover": s + 1, "caller": c + 1, "effective": outs["risk"], "effective_bb": round(risk_bb, 3), "n": len(spot["stacks"]),
                 "pool": pool, "paid": len(spot["payouts"])},
        "classes": CLASSES,
        "icm": {k: icm_sol[k] for k in ("shove", "call", "shove_pct", "call_pct", "shove_edge", "call_edge", "nash_conv", "iterations", "converged", "target", "seconds")},
        "chips": {k: chip_sol[k] for k in ("shove", "call", "shove_pct", "call_pct", "shove_edge", "call_edge", "nash_conv", "iterations", "converged", "target", "seconds")},
        "shove_shift": shift(icm_sol["shove"], chip_sol["shove"]), "call_shift": shift(icm_sol["call"], chip_sol["call"]),
        "values": {"icm": {"shover": icm_sol["value_shover"] * pool, "caller": icm_sol["value_caller"] * pool,
                           "fold": [v * pool for v in icm_sol["utilities"]["fold"]], "no_call": [v * pool for v in icm_sol["utilities"]["no_call"]],
                           "win": [v * pool for v in icm_sol["utilities"]["win"]], "lose": [v * pool for v in icm_sol["utilities"]["lose"]]}},
        "risk_premium": {"caller_icm": req_icm, "caller_chips": req_chip,
                         "points": None if req_icm is None or req_chip is None else round(100 * (req_icm - req_chip), 3),
                         "bubble_factor": pair["factor"],
                         "text": ("The caller's risk premium: the share of the pot the caller needs to win to break even on a call under the Malmuth-Harville model, "
                                  "minus the share he needs counting chips only. It is how many percentage points of equity the prizes add to a call.")},
        "nash_conv_pool_share": icm_sol["nash_conv"], "nash_conv_units": icm_sol["nash_conv"] * pool,
        "equity_max_se_points": icm_sol["equity_max_se_points"], "equity_samples": icm_sol["equity_samples"],
        "model": icm.MODEL, "model_phrase": MODEL_PHRASE, "assumptions": ASSUMPTIONS, "not_claimed": NOT_CLAIMED,
        "stop_rule": (f"The solve stops when the sum of what each side could gain by best-responding (nash_conv) is under {TARGET * 100:g}% of the prize pool, "
                      f"or after {MAX_ITERATIONS} iterations, and keeps the closest strategies it saw. Unlike the chip-EV game this one is not zero-sum, so the "
                      "number is a measured gap to equilibrium, not a guarantee."),
        "seconds": round(time.perf_counter() - started, 3),
    }


# ---------- presets ----------
def presets():
    """Spots to start from. Each is a complete request for `solve`."""
    return [
        {"key": "bubble9", "name": "Bubble of a 9-player sit-and-go",
         "about": "Four players left and three are paid (50/30/20). The short stack shoves from the small blind and the biggest stack can call; the other two fold.",
         "spot": {"stacks": [1800, 4500, 3600, 3600], "payouts": [4500, 2700, 1800], "sb": 100, "bb": 200, "ante": 25, "shover": 1, "caller": 2}},
        {"key": "three-handed", "name": "Three-handed",
         "about": "Three players left with 65/35 prizes, so the third player gets nothing. The shover is the small blind, the caller the big blind, the third player folds.",
         "spot": {"stacks": [1500, 3000, 2500], "payouts": [6500, 3500], "sb": 100, "bb": 200, "ante": 0, "shover": 1, "caller": 2}},
        {"key": "heads-up", "name": "Heads-up",
         "about": "Two players left. With two players the prize equity is a straight line in chips, so this chart is the same as the chip-EV chart.",
         "spot": {"stacks": [2400, 3600], "payouts": [6500, 3500], "sb": 100, "bb": 200, "ante": 0, "shover": 1, "caller": 2}},
    ]


# ---------- saving as a chart set to drill ----------
def _name(data):
    name = data.get("name")
    if name is None or name == "":
        return "ICM spot"
    if type(name) is not str or len(name.strip()) > 28 or any(ord(ch) < 32 for ch in name):
        raise ICMPushFoldError("The name can be at most 28 characters")
    return name.strip() or "ICM spot"


def save(lab, data):
    """/api/icm/save: save the ICM solution of a spot as a heads-up chart set (the shover's shove range as 'BTN/SB opens', the caller's call range
    as 'BB defence against a BTN/SB open') so Drills can ask about it. The solution is recomputed here, never taken from the page."""
    spot_data = {k: data.get(k) for k in ("stacks", "payouts", "sb", "bb", "ante", "shover", "caller")}
    if spot_data["ante"] is None:
        spot_data["ante"] = 0
    result = solve(spot_data)
    eff_bb = result["spot"]["effective_bb"]
    if eff_bb < 2:
        raise ICMPushFoldError("A saved chart set needs an effective stack of at least 2 big blinds")
    sp = result["spot"]
    shove = {c: v for c, v in zip(CLASSES, result["icm"]["shove"]) if v > 0.0}
    call = {c: v for c, v in zip(CLASSES, result["icm"]["call"]) if v > 0.0}
    n = sp["n"]
    desc = (f"{n} players, stacks {', '.join(str(v) for v in sp['stacks'])}, prizes {', '.join(f'{p:g}' for p in sp['payouts'])}, blinds {sp['sb']}/{sp['bb']}"
            f"{', ante ' + str(sp['ante']) if sp['ante'] else ''}; player {sp['shover']} shoves, player {sp['caller']} can call.")
    notes = (f"{result['not_claimed']} {result['assumptions']} {desc} In this set 'raise' means shove all-in and 'call' means call the all-in. "
             f"Solved to a gap of {result['nash_conv_pool_share'] * 100:.4f}% of the prize pool.")
    payload = {"name": f"ICM shove or fold: {_name(data)}", "table": "heads-up", "stack_bb": max(2, round(min(500, eff_bb), 1)),
               "notes": notes[:2000], "key_label": MODEL_PHRASE, "use": False,
               "charts": [{"spot": "open-btn", "actions": {"raise": shove}}, {"spot": "bb-vs-btn", "actions": {"3-bet": {}, "call": call}}]}
    saved = lab.charts.save(payload)
    return {"id": saved["id"], "name": saved["name"], "revision": saved["revision"], "stack_bb": saved["stack_bb"],
            "spots": [{"spot": "open-btn", "label": "BTN/SB opens (here: the shover's shove range)"}, {"spot": "bb-vs-btn", "label": "BB defence against an open (here: the caller's call range)"}],
            "note": "Saved to My preflop charts. Drills asks about it with the answer key named: " + MODEL_PHRASE + "."}


def route(lab, name, data):
    if name == "pushfold":
        return solve(data)
    if name == "presets":
        return {"presets": presets(), "model": icm.MODEL, "model_phrase": MODEL_PHRASE, "assumptions": ASSUMPTIONS, "not_claimed": NOT_CLAIMED}
    if name == "save":
        if lab is None or getattr(lab, "charts", None) is None:
            raise ICMPushFoldError("Saving needs the chart library")
        return save(lab, data)
    raise ICMPushFoldError("Unknown operation")
