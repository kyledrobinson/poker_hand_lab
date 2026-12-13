"""The ICM tools of the Solver tab, as web routes: the calculator here, the two-player shove-or-fold solver in icmpushfold.py.

Everything is the Malmuth-Harville model (icm.py) and says so. Nothing here is advice for a real game.
"""
from . import icm

MAX_MATRIX = 12                 # the bubble-factor matrix is shown for this many players or fewer


def _numbers(data, key):
    value = data.get(key)
    if type(value) is not list:
        raise icm.ICMError(f"{key} must be a list of numbers")
    return value


def calc(data):
    """/api/icm/calc {stacks, payouts, samples?, seed?, hero?, villain?}: each player's equity (in prize units and as a share of the pool), the
    chip-EV share for comparison, the difference, and the bubble factor between any two players (the whole matrix up to 12 players)."""
    stacks, payouts = _numbers(data, "stacks"), _numbers(data, "payouts")
    samples = data.get("samples", icm.DEFAULT_SAMPLES)
    seed = data.get("seed", 0)
    if type(seed) is not int or not 0 <= seed < 2 ** 53:
        raise icm.ICMError("seed must be a whole number")
    out = icm.table(stacks, payouts, samples if type(samples) is int else -1, seed)
    out["payouts"] = [float(p) for p in payouts]
    out["paid"] = len(payouts)
    n = len(stacks)
    live = [i for i, s in enumerate(stacks) if s > 0]
    exact = out["method"] == "exact"
    out["bubble"] = None
    if exact and len(live) <= MAX_MATRIX:
        matrix = [[None] * n for _ in range(n)]
        for i in live:
            for j in live:
                if i != j:
                    matrix[i][j] = round(icm.bubble_factor(stacks, payouts, i, j)["factor"] or 0, 4) or None
        out["bubble"] = matrix
    pair = data.get("pair")
    out["pair"] = None
    if pair is not None:
        if type(pair) is not list or len(pair) != 2 or any(type(v) is not int for v in pair):
            raise icm.ICMError("pair must be two player numbers")
        out["pair"] = icm.bubble_factor(stacks, payouts, pair[0] - 1, pair[1] - 1)
        out["pair"]["players"] = pair
    out["definition"] = ("Bubble factor of A against B: the prize equity A loses by losing an all-in against B, divided by the equity A gains by winning it "
                         "(the all-in is the smaller of the two stacks). 1 means chips are worth what chips cost; the higher it is, the more equity A needs to call. "
                         "A needs BF / (1 + BF) of the pot to break even against an even-money all-in.")
    return out


def route(lab, name, data):
    if type(data) is not dict:
        raise icm.ICMError("The request must be an object")
    if name == "calc":
        return calc(data)
    if name in ("pushfold", "save", "presets"):
        from . import icmpushfold
        return icmpushfold.route(lab, name, data)
    raise icm.ICMError("Unknown operation")
