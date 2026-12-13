"""ICM, the Independent Chip Model in its Malmuth-Harville form: what a stack is worth in prize money.

The model: the player who finishes first is drawn with probability stack / total chips; remove him and draw second place
the same way from the chips that are left, and so on down the paid places. It is a model, not the truth: it assumes that a
player's chance to take each place depends on chip counts alone (no skill, no position, no future blind levels), so it
tends to over-value short stacks and under-value chip leaders. Every number this module returns is "under the
Malmuth-Harville model".

`equities` is exact for up to `EXACT_MAX` players with chips: a dynamic program over the set of players already placed
(2^n sets times n, not n! orders). Beyond that it is a seeded Monte Carlo of the same draw, and says so, with a standard
error for every player. (The draw is done with exponential clocks: giving player i an Exp(stack_i) time and ranking by
time is exactly the sequential draw, which makes a sample cheap.)
"""
from heapq import nsmallest
from math import sqrt
from random import Random

MODEL = "Malmuth-Harville"
MODEL_NOTE = ("ICM (the Malmuth-Harville model) turns chip counts into prize equity by drawing the places one after another, "
              "each in proportion to the chips still in play. It is a model: it ignores skill, position and the blinds to come.")
EXACT_MAX = 12                 # exact for this many players with chips; more than that is sampled
MC_MAX_PLAYERS = 200
DEFAULT_SAMPLES = 20000
MAX_SAMPLES = 200000


class ICMError(ValueError):
    """Bad stacks or payouts; the web layer reports the text."""


def _check(stacks, payouts):
    if type(stacks) not in (list, tuple) or not 2 <= len(stacks) <= MC_MAX_PLAYERS:
        raise ICMError(f"Give between 2 and {MC_MAX_PLAYERS} stacks")
    if type(payouts) not in (list, tuple) or not 1 <= len(payouts) <= MC_MAX_PLAYERS:
        raise ICMError("Give at least one prize")
    for s in stacks:
        if type(s) not in (int, float) or s != s or s < 0 or s > 1e12:
            raise ICMError("Stacks must be numbers of zero or more")
    for p in payouts:
        if type(p) not in (int, float) or p != p or p < 0 or p > 1e15:
            raise ICMError("Prizes must be numbers of zero or more")
    if any(payouts[i] < payouts[i + 1] for i in range(len(payouts) - 1)):
        raise ICMError("Prizes must not increase from first place down")
    if sum(1 for s in stacks if s > 0) < 1:
        raise ICMError("At least one player needs chips")
    return [float(s) for s in stacks], [float(p) for p in payouts]


def _prize(payouts, place):
    return payouts[place] if place < len(payouts) else 0.0


def _exact(stacks, payouts):
    """Equities of the players with chips, by the subset recursion. Returns a list aligned with `stacks`."""
    live = [i for i, s in enumerate(stacks) if s > 0]
    n = len(live)
    s = [stacks[i] for i in live]
    total = sum(s)
    places = min(n, len(payouts))              # a player with chips finishing below the last prize gets nothing
    full = 1 << n
    sums = [0.0] * full
    for mask in range(1, full):
        low = mask & -mask
        sums[mask] = sums[mask ^ low] + s[low.bit_length() - 1]
    prob = [0.0] * full
    prob[0] = 1.0
    eq = [0.0] * n
    pop = [0] * full
    for mask in range(1, full):
        pop[mask] = pop[mask >> 1] + (mask & 1)
    for mask in range(full):
        p = prob[mask]
        k = pop[mask]
        if p == 0.0 or k >= places:
            continue
        rest = total - sums[mask]
        prize = _prize(payouts, k)
        for i in range(n):
            bit = 1 << i
            if mask & bit:
                continue
            q = p * s[i] / rest
            eq[i] += q * prize
            prob[mask | bit] += q
    out = [0.0] * len(stacks)
    for slot, i in enumerate(live):
        out[i] = eq[slot]
    # players with no chips share the places below the last player with chips (they are already out)
    broke = [i for i, v in enumerate(stacks) if v <= 0]
    if broke:
        share = sum(_prize(payouts, k) for k in range(n, n + len(broke))) / len(broke)
        for i in broke:
            out[i] = share
    return out


def _sample(stacks, payouts, samples, seed):
    live = [i for i, v in enumerate(stacks) if v > 0]
    n = len(live)
    places = min(n, len(payouts))
    rng = Random(f"icm:{seed}")
    rates = [stacks[i] for i in live]
    total = [0.0] * n
    square = [0.0] * n
    prizes = [_prize(payouts, k) for k in range(places)]
    for _ in range(samples):
        times = [rng.expovariate(r) for r in rates]
        top = nsmallest(places, range(n), key=times.__getitem__)
        for place, slot in enumerate(top):
            total[slot] += prizes[place]
            square[slot] += prizes[place] * prizes[place]
    mean = [t / samples for t in total]
    se = [sqrt(max(0.0, square[i] / samples - mean[i] ** 2) / samples) for i in range(n)]
    out, err = [0.0] * len(stacks), [0.0] * len(stacks)
    for slot, i in enumerate(live):
        out[i], err[i] = mean[slot], se[slot]
    broke = [i for i, v in enumerate(stacks) if v <= 0]
    if broke:
        share = sum(_prize(payouts, k) for k in range(n, n + len(broke))) / len(broke)
        for i in broke:
            out[i] = share
    return out, err


def equities(stacks, payouts, samples=DEFAULT_SAMPLES, seed=0, force_sample=False):
    """Prize equity of every stack under the Malmuth-Harville model.

    Returns {"equity": [...], "method": "exact" | "sampled", "se": [...] or None, "samples", "seed", "model", "pool"}.
    `payouts` are prizes by place (any unit: money, percent, chips); places beyond the list are worth nothing. Equities
    sum to the prize money that can be won (the sum of the first `len(stacks)` prizes)."""
    stacks, payouts = _check(stacks, payouts)
    live = sum(1 for s in stacks if s > 0)
    pool = sum(payouts[:len(stacks)])
    if live <= EXACT_MAX and not force_sample:
        return {"equity": _exact(stacks, payouts), "method": "exact", "se": None, "samples": None, "seed": None,
                "model": MODEL, "pool": pool}
    if type(samples) is not int or not 100 <= samples <= MAX_SAMPLES:
        raise ICMError(f"samples must be a whole number from 100 to {MAX_SAMPLES}")
    eq, se = _sample(stacks, payouts, samples, seed)
    return {"equity": eq, "method": "sampled", "se": se, "samples": samples, "seed": seed, "model": MODEL, "pool": pool}


def exact_equities(stacks, payouts):
    """The exact equities as a plain list (up to EXACT_MAX players with chips); the solver's inner loop uses this."""
    stacks, payouts = _check(stacks, payouts)
    if sum(1 for s in stacks if s > 0) > EXACT_MAX:
        raise ICMError(f"The exact calculation is for up to {EXACT_MAX} players with chips")
    return _exact(stacks, payouts)


def chip_equities(stacks, payouts):
    """What the same stacks are worth if every chip were worth the same (chip-EV): the share of the prize money in proportion to chips."""
    stacks, payouts = _check(stacks, payouts)
    total = sum(stacks)
    pool = sum(payouts[:len(stacks)])
    return [pool * s / total for s in stacks]


def bubble_factor(stacks, payouts, hero, villain):
    """The bubble factor of `hero` against `villain`: (equity hero loses by losing an all-in against villain) divided by (equity hero
    gains by winning it), for a showdown of the smaller of the two stacks. A factor of 1 is chip-EV (money won is worth what money lost
    costs); at 2 the hero needs twice the chips-at-risk odds: against an even-money all-in, he needs BF / (1 + BF) of the pot. Returns
    {"factor", "required_equity", "now", "win", "lose", "risk"}. Under the Malmuth-Harville model."""
    stacks, payouts = _check(stacks, payouts)
    n = len(stacks)
    if not (type(hero) is int and type(villain) is int and 0 <= hero < n and 0 <= villain < n and hero != villain):
        raise ICMError("Pick two different players")
    if stacks[hero] <= 0 or stacks[villain] <= 0:
        raise ICMError("Both players need chips")
    risk = min(stacks[hero], stacks[villain])
    now = equities(stacks, payouts)["equity"][hero]

    def after(delta):
        moved = list(stacks)
        moved[hero] += delta
        moved[villain] -= delta
        return equities(moved, payouts)["equity"][hero]

    win, lose = after(risk), after(-risk)
    gain, loss = win - now, now - lose
    if gain <= 1e-12:
        return {"factor": None, "required_equity": None, "now": now, "win": win, "lose": lose, "risk": risk}
    factor = loss / gain
    return {"factor": factor, "required_equity": factor / (1 + factor), "now": now, "win": win, "lose": lose, "risk": risk}


def table(stacks, payouts, samples=DEFAULT_SAMPLES, seed=0):
    """Everything the ICM calculator shows: per player equity, share of the pool, the chip-EV share, and the difference."""
    stacks, payouts = _check(stacks, payouts)
    result = equities(stacks, payouts, samples, seed)
    pool = result["pool"]
    chips = chip_equities(stacks, payouts)
    rows = []
    for i, s in enumerate(stacks):
        e = result["equity"][i]
        rows.append({"player": i + 1, "stack": s, "equity": e, "pct": 100 * e / pool if pool else 0.0, "chip_ev": chips[i],
                     "chip_pct": 100 * chips[i] / pool if pool else 0.0, "diff": e - chips[i],
                     "se": None if result["se"] is None else result["se"][i]})
    return {"rows": rows, "pool": pool, "method": result["method"], "samples": result["samples"], "seed": result["seed"],
            "model": MODEL, "note": MODEL_NOTE}
