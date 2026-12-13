"""Shove or fold from any seat at a table of 2 to 9: the wider model behind the short-stack trainer.

The hand is folded to one player (the shover), who may shove all-in or fold. Each player still to act, in order, may then call or fold. The
simplification, stated on every result: AT MOST ONE PLAYER CALLS. The first caller who calls ends the action and everyone behind him folds.
Two callers are rare at these depths and ignoring them is the standard chart-maker's shortcut. A caller who folds can still be followed by a
later caller who calls, so a caller's range depends on who is behind him.

Money. Everyone posts the ante, the small blind and the big blind post theirs, and all of it is dead money. A call is an all-in for the
smaller of the two stacks (the bigger stack keeps the rest), the winner takes the pot, ties split it. If the shover folds the hand is
assumed to go to the big blind; if everyone folds to the shove the shover takes the dead money. A player who is all-in just by posting has
no decision: he is treated as folded and his posted chips stay in the pot (his side pot is ignored). With two players left this is exactly
`icmpushfold.py`; with the shover on the button, two blinds behind and a small blind who cannot call it is that model again with the small
blind's chips as dead money. The tests check both.

Utilities. Each outcome leaves every player a stack, and a player's utility is the prize equity of his stack under the Malmuth-Harville
model (icm.py), exact, as a share of the prize pool; or his share of the chips ("chip EV") when no payouts are given. The other tables can be
given as a list of stacks. With up to `icm.EXACT_MAX` players in all the equity is the exact calculation of icm.py. When more players than that
are left and the other tables' stacks are all equal (an average stack) it is the same exact Malmuth-Harville draw computed over the table
plus a group of equal stacks (`_grouped_equities`). When more are left and the other stacks differ, the model uses chip EV and says so.

Hands are the 169 classes with the sampled all-in equities and card-removal weights of data/preflop_equity.json, as icmpushfold.py does.
CARD REMOVAL, exactly: the shover's class and each single caller's class are dealt together from one deck (the pair weights of the table:
a hand and a hand that cannot share its cards are not dealt together). Between two callers there is NO removal: given the shover's hand, each
caller's hand is drawn independently from the cards the shover left, so two callers can hold the same card in the model; the cards of
folded players are not removed from the called hand's equity either. This is the error of treating the callers independently; it is small when
the shover's hand dominates the removal and grows with the number of callers.

The solve is regret matching with CFR+ updates and linear averaging (the scheme of pushfold.py and icmpushfold.py), the shover first and then
all callers, alternating. The game is not zero-sum, so how close the result is to an equilibrium of this simplified game is MEASURED, never
assumed: `nash_conv` is the sum over all players of what each could gain by best-responding to the others, in shares of the prize pool (or of
the chips) and in big blinds. The best strategies seen are kept; the solve stops below TARGET, after MAX_ITERATIONS or after MAX_SECONDS (shorter without NumPy), and says which.

What this is: a simplified model (shove or fold, at most one caller, Malmuth-Harville or chip EV). It is not GTO, not optimal play and not the
solution to tournament poker.
"""
from functools import lru_cache
import time

from . import icm, pushfold
from .ranges import CLASSES, INDEX, RANKS, combos_of

try:
    import numpy as _np
except ImportError:                                  # NumPy is optional: the same maths runs on plain lists
    _np = None

try:
    from math import sumprod as _sumprod
except ImportError:                                  # Python before 3.12
    from operator import mul

    def _sumprod(a, b):
        return sum(map(mul, a, b))

MIN_PLAYERS, MAX_PLAYERS = 2, 9
MAX_OTHERS = 400
MAX_ITERATIONS = 2500
MAX_SECONDS = 12.0           # a solve stops after this long and reports the gap it reached
MAX_SECONDS_PYTHON = 8.0     # without NumPy a nine-handed solve from the first seat takes about ten seconds: it stops here and says so
TARGET = 0.000001            # stop once the sum of best-response gains is under this share of the prize pool (0.0001%), the target of icmpushfold.py
CHECK_EVERY = 20
MODEL_PHRASE = "a simplified shove-or-fold model in which at most one player calls, with prize equity by Malmuth-Harville or by chips"
ASSUMPTIONS = ("The hand is folded to one player who may only shove all-in or fold; each later player may only call or fold; at most one player calls "
               "(the first to call ends the action and the rest fold). No other bet size exists. Blinds and antes are dead money. Hands are the 169 "
               "classes with all-in equities from a sampled table, no rake. Card removal is exact between the shover's hand and one caller's hand "
               "and is ignored between callers. Prize equity is the Malmuth-Harville model, which ignores skill, position and the blinds to come.")
NOT_CLAIMED = "This is not GTO, not optimal play and not the solution to tournament poker: it is " + MODEL_PHRASE + "."


class PushFoldRingError(icm.ICMError):
    pass


# ---------- vectors: NumPy arrays, or lists with the few operators the solver uses ----------
class _L(list):
    """A list that adds, subtracts and multiplies like a vector (and with a number): just enough for the solver when NumPy is absent."""
    __slots__ = ()

    def __add__(self, o):
        return _L(a + b for a, b in zip(self, o)) if isinstance(o, list) else _L(a + o for a in self)
    __radd__ = __add__

    def __sub__(self, o):
        return _L(a - b for a, b in zip(self, o)) if isinstance(o, list) else _L(a - o for a in self)

    def __rsub__(self, o):
        return _L(o - a for a in self)

    def __mul__(self, o):
        return _L(a * b for a, b in zip(self, o)) if isinstance(o, list) else _L(a * o for a in self)
    __rmul__ = __mul__

    def __neg__(self):
        return _L(-a for a in self)


class _Backend:
    """The only operations that differ between NumPy and plain lists."""

    def __init__(self, use_numpy):
        self.numpy = bool(use_numpy and _np is not None)
        self.name = "numpy" if self.numpy else "python"

    def vec(self, values):
        return _np.array(values, dtype=float) if self.numpy else _L(values)

    def mat(self, rows):
        return _np.array(rows, dtype=float) if self.numpy else [list(r) for r in rows]

    def ones(self, n):
        return _np.ones(n) if self.numpy else _L([1.0] * n)

    def zeros(self, n):
        return _np.zeros(n) if self.numpy else _L([0.0] * n)

    def mv(self, m, v):
        return m @ v if self.numpy else _L([_sumprod(r, v) for r in m])

    def dot(self, a, b):
        return float(a @ b) if self.numpy else _sumprod(a, b)

    def pos(self, v):
        return _np.maximum(v, 0.0) if self.numpy else _L(a if a > 0.0 else 0.0 for a in v)

    def total(self, v):
        return float(v.sum()) if self.numpy else sum(v)

    def plain(self, v):
        return [float(a) for a in v]


BACKENDS = {"numpy": _Backend(True), "python": _Backend(False)}


def default_backend():
    return BACKENDS["numpy"] if _np is not None else BACKENDS["python"]


# ---------- the spot ----------
def _whole(value, name, low, high):
    if type(value) is not int or not low <= value <= high:
        raise PushFoldRingError(f"{name} must be a whole number from {low} to {high}")
    return value


def seat_roles(n, button):
    """Seats are 0-based here. Returns (sb, bb, order) with `order` the seats in the order they act before the flop (the big blind last).
    Heads-up the button is the small blind."""
    if n == 2:
        sb = button
        bb = 1 - button
        return sb, bb, [sb, bb]
    sb, bb = (button + 1) % n, (button + 2) % n
    return sb, bb, [(bb + 1 + i) % n for i in range(n)]


POSITION_NAMES = {
    2: ["SB/BTN", "BB"],
    3: ["BTN", "SB", "BB"],
    4: ["CO", "BTN", "SB", "BB"],
    5: ["HJ", "CO", "BTN", "SB", "BB"],
    6: ["LJ", "HJ", "CO", "BTN", "SB", "BB"],
    7: ["UTG", "LJ", "HJ", "CO", "BTN", "SB", "BB"],
    8: ["UTG", "UTG+1", "LJ", "HJ", "CO", "BTN", "SB", "BB"],
    9: ["UTG", "UTG+1", "UTG+2", "LJ", "HJ", "CO", "BTN", "SB", "BB"],
}


def position_of(n, button, seat):
    """The usual name of a 0-based seat's position (UTG, HJ, CO, BTN, SB, BB...)."""
    _, _, order = seat_roles(n, button)
    return POSITION_NAMES[n][order.index(seat)]


def parse_spot(data):
    """A validated spot from a request. Seats are numbered from 1 in the request and 0-based in the returned spot.
    Request: {stacks: [chips by seat], button: seat, sb, bb, ante?, shover: seat, payouts?: [prizes], others?: [stacks at other tables]}.
    No payouts means chip EV. Raises PushFoldRingError."""
    if type(data) is not dict:
        raise PushFoldRingError("The request must be an object")
    stacks = data.get("stacks")
    if type(stacks) is not list or not MIN_PLAYERS <= len(stacks) <= MAX_PLAYERS:
        raise PushFoldRingError(f"Give {MIN_PLAYERS} to {MAX_PLAYERS} stacks, one for each player at the table")
    if any(type(s) is not int or not 1 <= s <= 10 ** 9 for s in stacks):
        raise PushFoldRingError("Stacks must be whole numbers of chips, at least 1")
    n = len(stacks)
    bb = _whole(data.get("bb"), "The big blind", 2, 10 ** 8)
    sb = _whole(data.get("sb"), "The small blind", 1, bb)
    ante = _whole(data.get("ante", 0), "The ante", 0, bb)
    button, shover = data.get("button"), data.get("shover")
    if type(button) is not int or not 1 <= button <= n:
        raise PushFoldRingError(f"The button must be a seat from 1 to {n}")
    if type(shover) is not int or not 1 <= shover <= n:
        raise PushFoldRingError(f"The shover must be a seat from 1 to {n}")
    button, shover = button - 1, shover - 1
    sb_seat, bb_seat, order = seat_roles(n, button)
    if shover == bb_seat:
        raise PushFoldRingError("The big blind cannot be the shover: when the hand is folded to him there is nothing to decide")
    posted = [ante + (sb if i == sb_seat else bb if i == bb_seat else 0) for i in range(n)]
    for i, s in enumerate(stacks):
        if s < posted[i]:
            raise PushFoldRingError(f"Player {i + 1} cannot post what the seat owes ({posted[i]} chips): give every player at least that many chips")
    if stacks[shover] < bb + ante:
        raise PushFoldRingError("The shover needs at least the big blind plus the ante: with less he is all in just by posting and nothing is left to decide")
    others = data.get("others", [])
    if others is None:
        others = []
    if type(others) is not list or len(others) > MAX_OTHERS or any(type(s) is not int or not 1 <= s <= 10 ** 9 for s in others):
        raise PushFoldRingError(f"others must be a list of up to {MAX_OTHERS} stack sizes (whole chips) of the players at other tables")
    payouts = data.get("payouts")
    if payouts is not None:
        if type(payouts) is not list or not 1 <= len(payouts) <= n + len(others):
            raise PushFoldRingError("Give one prize for each paid place, no more places than players left")
        if any(type(p) not in (int, float) or p != p or not 0 < p <= 1e15 for p in payouts):
            raise PushFoldRingError("Prizes must be numbers above zero")
        if any(payouts[i] < payouts[i + 1] for i in range(len(payouts) - 1)):
            raise PushFoldRingError("Prizes must not increase from first place down")
        payouts = [float(p) for p in payouts]
    elif others:
        raise PushFoldRingError("Stacks at other tables only matter with a payout table")
    idx = order.index(shover)
    callers = [seat for seat in order[idx + 1:] if stacks[seat] > posted[seat]]
    if not callers:
        raise PushFoldRingError("Nobody behind the shover can call (everyone behind is all in by posting): there is nothing to solve")
    return {"stacks": list(stacks), "button": button, "sb": sb, "bb": bb, "ante": ante, "shover": shover, "sb_seat": sb_seat, "bb_seat": bb_seat,
            "order": order, "posted": posted, "callers": callers, "payouts": payouts, "others": [int(v) for v in others]}


def outcomes(spot):
    """Every way the hand can end, as the final stack of each player at the table: 'fold' (the shover folds, the big blind takes the dead
    money), 'none' (everyone folds to the shove), ('win', j) and ('lose', j) (caller j calls and the shover wins or loses; a tie is half of each).
    Also the chips at risk of each call."""
    stacks, posted, s = spot["stacks"], spot["posted"], spot["shover"]
    n = len(stacks)
    base = [stacks[i] - posted[i] for i in range(n)]
    total = sum(posted)
    out = {}
    fold = list(base)
    fold[spot["bb_seat"]] += total
    out["fold"] = fold
    none = list(base)
    none[s] += total
    out["none"] = none
    risk = {}
    for j in spot["callers"]:
        E = min(stacks[s], stacks[j])
        D = total - posted[s] - posted[j]
        win, lose = list(base), list(base)
        win[s], win[j] = stacks[s] + E + D, stacks[j] - E
        lose[s], lose[j] = stacks[s] - E, stacks[j] + E + D
        out[("win", j)], out[("lose", j)] = win, lose
        risk[j] = E
    return out, risk


# ---------- prize equity ----------
def _grouped_equities(live, group_n, group_stack, payouts):
    """Exact Malmuth-Harville equities of the table's players (stacks `live`, all above zero) when `group_n` other players all have the stack
    `group_stack`: the draw of icm.py over the subsets of the table's players and the number of the group already placed. Returns the equity
    of each player in `live`. Only places that are paid are followed."""
    k = len(live)
    places = min(k + group_n, len(payouts))
    full = 1 << k
    sums = [0.0] * full
    for mask in range(1, full):
        low = mask & -mask
        sums[mask] = sums[mask ^ low] + live[low.bit_length() - 1]
    pop = [0] * full
    for mask in range(1, full):
        pop[mask] = pop[mask >> 1] + (mask & 1)
    total = sums[full - 1] + group_n * group_stack
    prob = [[0.0] * (group_n + 1) for _ in range(full)]
    prob[0][0] = 1.0
    eq = [0.0] * k
    for mask in range(full):
        row = prob[mask]
        for g in range(group_n + 1):
            p = row[g]
            if p == 0.0:
                continue
            place = pop[mask] + g
            if place >= places:
                continue
            rest = total - sums[mask] - g * group_stack
            prize = payouts[place]
            for i in range(k):
                bit = 1 << i
                if mask & bit:
                    continue
                q = p * live[i] / rest
                eq[i] += q * prize
                prob[mask | bit][g] += q
            if g < group_n:
                row[g + 1] += p * (group_n - g) * group_stack / rest
    return eq


def _equity_function(spot, mode):
    """Returns (function from final table stacks to each player's utility, scale in chips per unit of utility, method text).
    Utilities are shares of the prize pool (ICM) or of the table's chips (chip EV)."""
    n = len(spot["stacks"])
    payouts, others = spot["payouts"], spot["others"]
    if mode == "chips":
        total = float(sum(spot["stacks"]))
        return (lambda stacks: [s / total for s in stacks]), total, "chips"
    everyone = n + len(others)
    pool = sum(payouts[:everyone])
    chips_all = float(sum(spot["stacks"]) + sum(others))
    if everyone <= icm.EXACT_MAX:
        def exact(stacks):
            return [v / pool for v in icm.exact_equities(list(stacks) + others, payouts)[:n]]
        return exact, chips_all, "exact"
    group = others[0]

    def grouped(stacks):
        live = [i for i, s in enumerate(stacks) if s > 0]
        eq = _grouped_equities([float(stacks[i]) for i in live], len(others), float(group), payouts)
        out = [0.0] * n
        for slot, i in enumerate(live):
            out[i] = eq[slot] / pool
        broke = [i for i in range(n) if stacks[i] <= 0]
        if broke:
            alive = len(live) + len(others)
            share = sum(payouts[k] for k in range(alive, min(alive + len(broke), len(payouts)))) / len(broke)
            for i in broke:
                out[i] = share / pool
        return out
    return grouped, chips_all, "exact, other tables as one group of equal stacks"


def resolve_mode(spot):
    """('icm' or 'chips', note). Chip EV is used when there are no payouts, or when more players are left than the exact calculation does and the
    other tables' stacks are not all equal."""
    if spot["payouts"] is None:
        return "chips", "Chip EV was chosen: no payout table was given."
    everyone = len(spot["stacks"]) + len(spot["others"])
    if everyone > icm.EXACT_MAX and len(set(spot["others"])) > 1:
        return "chips", (f"Chip EV is used: {everyone} players are left, more than the {icm.EXACT_MAX} the exact Malmuth-Harville calculation handles, "
                         "and the other tables' stacks differ. Give them as one average stack to get prize equity.")
    return "icm", ""


# ---------- the equity table ----------
@lru_cache(maxsize=2)
def _tables(backend_name):
    be = BACKENDS[backend_name]
    data = pushfold.table()
    equity, weights = data["equity"], data["weights"]
    n = len(CLASSES)
    total = float(sum(map(sum, weights)))
    pj = [[weights[a][b] / total for b in range(n)] for a in range(n)]
    prior = [sum(row) for row in pj]
    cond = [[pj[a][b] / prior[a] for b in range(n)] for a in range(n)]
    ce = [[cond[a][b] * equity[a][b] for b in range(n)] for a in range(n)]
    pe = [[pj[a][b] * equity[a][b] for b in range(n)] for a in range(n)]
    transpose = lambda m: [list(col) for col in zip(*m)]
    return {"cond": be.mat(cond), "ce": be.mat(ce), "pjt": be.mat(transpose(pj)), "pet": be.mat(transpose(pe)), "prior": be.vec(prior),
            "meta": data["meta"], "combos": [combos_of(c) for c in CLASSES]}


# ---------- the solver ----------
@lru_cache(maxsize=48)
def _solve(key):
    stacks, button, sb, bb, ante, shover, payouts, others, mode, backend_name, max_iter, max_seconds, target = key
    be = BACKENDS[backend_name]
    started = time.perf_counter()
    spot = parse_spot({"stacks": list(stacks), "button": button + 1, "sb": sb, "bb": bb, "ante": ante, "shover": shover + 1,
                       "payouts": None if payouts is None else list(payouts), "others": list(others)})
    util_of, chips_scale, method = _equity_function(spot, mode)
    outs, risk = outcomes(spot)
    U = {k: util_of(v) for k, v in outs.items()}
    s, callers = spot["shover"], spot["callers"]
    K = len(callers)
    t = _tables(backend_name)
    n = len(CLASSES)
    prior, cond, ce, pjt, pet = t["prior"], t["cond"], t["ce"], t["pjt"], t["pet"]
    F_s, N_s = U["fold"][s], U["none"][s]
    Sw = [U[("win", j)][s] for j in callers]
    Sl = [U[("lose", j)][s] for j in callers]
    # for caller j: what he gets if nobody calls, and if caller k calls and the shover wins or loses
    Cn = [U["none"][j] for j in callers]
    Cw = [[U[("win", k)][j] for k in callers] for j in callers]
    Cl = [[U[("lose", k)][j] for k in callers] for j in callers]
    one = be.ones(n)

    def parts(ys):
        """q_j(a): chance caller j calls a shove of class a; A_j(a): chance he calls and the shover wins (ties half). Both given the shover's hand."""
        qs = [be.mv(cond, y) for y in ys]
        As = [be.mv(ce, y) for y in ys]
        return qs, As

    def reach(qs):
        """G_j(a): chance the action reaches caller j (all callers before him fold) given the shover's hand a; G[K] is that nobody calls."""
        G = [one]
        for q in qs:
            G.append(G[-1] * (1.0 - q))
        return G

    def shover_edge(qs, As, G):
        value = G[K] * N_s
        for j in range(K):
            value = value + G[j] * (As[j] * Sw[j] + (qs[j] - As[j]) * Sl[j])
        return prior * (value - F_s)

    def caller_edges(x, qs, As, G):
        out = []
        for j in range(K):
            cont = Cn[j]                                    # what caller j gets when he folds: what the callers behind him do
            for k in range(K - 1, j, -1):
                cont = As[k] * Cw[j][k] + (qs[k] - As[k]) * Cl[j][k] + (1.0 - qs[k]) * cont
            w = x * G[j]
            call_win, call_lose = Cw[j][j], Cl[j][j]
            out.append(be.mv(pet, w) * (call_win - call_lose) + be.mv(pjt, w * (call_lose - cont)))
        return out

    def gap(x, ys):
        qs, As = parts(ys)
        G = reach(qs)
        es = shover_edge(qs, As, G)
        ecs = caller_edges(x, qs, As, G)
        total = be.total(be.pos(es)) - be.dot(x, es)
        for y, ec in zip(ys, ecs):
            total += be.total(be.pos(ec)) - be.dot(y, ec)
        return total

    r_shove, r_fold = be.zeros(n), be.zeros(n)
    r_call, r_pass = [be.zeros(n) for _ in range(K)], [be.zeros(n) for _ in range(K)]
    x = be.vec([0.5] * n)
    ys = [be.vec([0.5] * n) for _ in range(K)]
    x_sum, y_sum = be.zeros(n), [be.zeros(n) for _ in range(K)]
    weight_sum = 0.0
    iteration, best, best_value, stopped = 0, None, float("inf"), "iterations"

    def mix(r_a, r_b):
        both = r_a + r_b
        if be.numpy:
            return _np.where(both > 0, r_a / _np.where(both > 0, both, 1.0), 0.5)
        return _L(a / c if c > 0 else 0.5 for a, c in zip(r_a, both))
    while True:
        iteration += 1
        qs, As = parts(ys)
        G = reach(qs)
        edge = shover_edge(qs, As, G)
        r_shove = be.pos(r_shove + (1.0 - x) * edge)
        r_fold = be.pos(r_fold - x * edge)
        x = mix(r_shove, r_fold)
        ecs = caller_edges(x, qs, As, G)
        for j in range(K):
            r_call[j] = be.pos(r_call[j] + (1.0 - ys[j]) * ecs[j])
            r_pass[j] = be.pos(r_pass[j] - ys[j] * ecs[j])
            ys[j] = mix(r_call[j], r_pass[j])
        weight_sum += iteration
        x_sum = x_sum + x * float(iteration)
        y_sum = [a + b * float(iteration) for a, b in zip(y_sum, ys)]
        if iteration % CHECK_EVERY == 0:
            xs, yav = x_sum * (1.0 / weight_sum), [v * (1.0 / weight_sum) for v in y_sum]
            value = gap(xs, yav)
            if value < best_value:
                best, best_value = (xs, yav), value
            if value < target:
                stopped = "target"
                break
            if iteration >= max_iter:
                break
            if time.perf_counter() - started > max_seconds:
                stopped = "time"
                break
    if best is None or iteration % CHECK_EVERY:
        xs, yav = x_sum * (1.0 / weight_sum), [v * (1.0 / weight_sum) for v in y_sum]
        value = gap(xs, yav)
        if value < best_value:
            best, best_value = (xs, yav), value
    xs, yav = best
    qs, As = parts(yav)
    G = reach(qs)
    es = shover_edge(qs, As, G)
    ecs = caller_edges(xs, qs, As, G)
    xl, yl = be.plain(xs), [be.plain(y) for y in yav]
    prior_l = be.plain(prior)
    combos = t["combos"]
    pct = lambda v: round(100 * sum(c * f for c, f in zip(combos, v)) / 1326, 3)
    bb_per_share = chips_scale / bb
    shove_edge = [None if prior_l[a] <= 0 else es_a / prior_l[a] for a, es_a in enumerate(be.plain(es))]
    callers_out = []
    pjt_rows = t["pjt"]
    for j, seat in enumerate(callers):
        w = xs * G[j]
        faced = be.mv(pjt_rows, w)                         # chance the shover shoves, the action reaches j, and j holds class b
        faced_l = be.plain(faced)
        edge = [None if faced_l[b] < 1e-12 else be.plain(ecs[j])[b] / faced_l[b] for b in range(n)]
        callers_out.append({"seat": seat, "call": yl[j], "call_pct": pct(yl[j]), "edge": edge,
                            "faces_pct": round(100 * be.dot(prior, w), 4),
                            "calls_pct_of_deals": round(100 * sum(f * ff for f, ff in zip(yl[j], faced_l)), 4)})
    return {"mode": mode, "method": method, "shove": xl, "shove_pct": pct(xl), "shove_edge": shove_edge, "callers": callers_out,
            "shoves_pct_of_deals": round(100 * be.dot(prior, xs), 4),
            "nash_conv": best_value, "nash_conv_bb": best_value * bb_per_share, "iterations": iteration, "stopped": stopped,
            "converged": best_value < target, "target": target, "seconds": round(time.perf_counter() - started, 3), "backend": backend_name,
            "bb_per_share": bb_per_share, "risk": {seat: risk[seat] for seat in callers},
            "utilities": {"fold": U["fold"][s], "none": U["none"][s]},
            "equity_max_se_points": round(100 * t["meta"]["max_se"], 2), "equity_samples": t["meta"]["samples"]}


def _key(spot, mode, backend, max_iter, max_seconds, target):
    return (tuple(spot["stacks"]), spot["button"], spot["sb"], spot["bb"], spot["ante"], spot["shover"],
            None if spot["payouts"] is None else tuple(spot["payouts"]), tuple(spot["others"]), mode, backend, max_iter, max_seconds, target)


def solve_spot(spot, backend=None, max_iterations=MAX_ITERATIONS, max_seconds=None, target=TARGET):
    """The solution of a parsed spot (cached by spot). `backend` is "numpy" or "python" (default: NumPy when it is installed). `max_seconds`
    defaults to MAX_SECONDS with NumPy and MAX_SECONDS_PYTHON without."""
    mode, note = resolve_mode(spot)
    name = backend or default_backend().name
    if name not in BACKENDS or (name == "numpy" and _np is None):
        raise PushFoldRingError("The NumPy backend is not available here")
    if max_seconds is None:
        max_seconds = MAX_SECONDS if name == "numpy" else MAX_SECONDS_PYTHON
    sol = _solve(_key(spot, mode, name, max_iterations, max_seconds, target))
    return {**sol, "mode_note": note}


# ---------- hands ----------
def parse_hand(hand):
    """A class name ('A6o', 'AKs', 'QQ') from a class or from two cards ('Ah', '6d') as a string 'Ah6d' or a list. Raises PushFoldRingError."""
    if type(hand) is list and len(hand) == 2 and all(type(c) is str for c in hand):
        hand = hand[0] + hand[1]
    if type(hand) is not str:
        raise PushFoldRingError("The hand must be a class like A6o or two cards like Ah6d")
    text = hand.strip().replace(" ", "")
    if len(text) in (2, 3) and text[0].upper() in RANKS and text[1].upper() in RANKS:
        hi, lo = text[0].upper(), text[1].upper()
        suit = text[2].lower() if len(text) == 3 else ""
        if hi == lo and not suit:
            return hi + lo
        if hi != lo and suit in ("s", "o"):
            return (hi + lo if INDEX[hi] < INDEX[lo] else lo + hi) + suit
    if len(text) == 4 and text[0].upper() in RANKS and text[2].upper() in RANKS and text[1].lower() in "cdhs" and text[3].lower() in "cdhs":
        a, b = text[0].upper(), text[2].upper()
        if text[:2].lower() == text[2:].lower():
            raise PushFoldRingError("The two cards must be different")
        if a == b:
            return a + b
        return (a + b if INDEX[a] < INDEX[b] else b + a) + ("s" if text[1].lower() == text[3].lower() else "o")
    raise PushFoldRingError("The hand must be a class like A6o or two cards like Ah6d")


def _round(v, digits=6):
    return None if v is None else round(v, digits)


def _hand_block(sol, spot, hero, cls):
    """What the model does with one hand class for `hero` (a 0-based seat): the frequency and the value of the action over folding."""
    a = CLASSES.index(cls)
    n = len(spot["stacks"])
    if hero == spot["shover"]:
        freq, edge, action = sol["shove"][a], sol["shove_edge"][a], "shove"
        range_pct = sol["shove_pct"]
    else:
        entry = next((c for c in sol["callers"] if c["seat"] == hero), None)
        if entry is None:
            raise PushFoldRingError("That player cannot call this shove: he is all in by posting, or acts before the shover")
        freq, edge, action, range_pct = entry["call"][a], entry["edge"][a], "call", entry["call_pct"]
    # how this hand ranks inside the range: the share of the range's combos that are stronger (higher frequency), for reading the top-X%
    return {"hero": hero + 1, "position": position_of(n, spot["button"], hero), "hand": cls, "action": action, "frequency": round(freq, 4),
            "mixed": 0.2 <= freq <= 0.8, "edge_share": _round(edge), "edge_bb": _round(None if edge is None else edge * sol["bb_per_share"], 4),
            "edge_text": ("the value of shoving over folding" if action == "shove" else "the value of calling over folding"),
            "range_pct": range_pct, "defined": edge is not None}


def solve(data, backend=None):
    """/api/pfring/solve: the solution of one spot. {stacks, button, sb, bb, ante?, shover, payouts?, others?, hero?, hand?}: every range, the
    measured gap, and (with hero and hand) what the model does with that hand."""
    spot = parse_spot(data)
    started = time.perf_counter()
    sol = solve_spot(spot, backend)
    n = len(spot["stacks"])
    bb = spot["bb"]
    ranges = [{"seat": spot["shover"] + 1, "position": position_of(n, spot["button"], spot["shover"]), "role": "shove", "freq": [round(v, 4) for v in sol["shove"]],
               "pct": sol["shove_pct"], "edge": [_round(v) for v in sol["shove_edge"]], "of_deals_pct": sol["shoves_pct_of_deals"]}]
    for c in sol["callers"]:
        ranges.append({"seat": c["seat"] + 1, "position": position_of(n, spot["button"], c["seat"]), "role": "call", "freq": [round(v, 4) for v in c["call"]],
                       "pct": c["call_pct"], "edge": [_round(v) for v in c["edge"]], "faces_pct": c["faces_pct"], "of_deals_pct": c["calls_pct_of_deals"],
                       "at_risk_bb": round(sol["risk"][c["seat"]] / bb, 3)})
    out = {
        "spot": {"stacks": spot["stacks"], "stacks_bb": [round(v / bb, 2) for v in spot["stacks"]], "n": n, "button": spot["button"] + 1,
                 "sb_seat": spot["sb_seat"] + 1, "bb_seat": spot["bb_seat"] + 1, "sb": spot["sb"], "bb": bb, "ante": spot["ante"],
                 "shover": spot["shover"] + 1, "callers": [c + 1 for c in spot["callers"]], "order": [i + 1 for i in spot["order"]],
                 "positions": [position_of(n, spot["button"], i) for i in range(n)], "payouts": spot["payouts"], "others": spot["others"],
                 "players_left": n + len(spot["others"]), "paid": None if spot["payouts"] is None else len(spot["payouts"])},
        "classes": CLASSES, "ranges": ranges,
        "mode": sol["mode"], "mode_note": sol["mode_note"], "equity_method": sol["method"],
        "gap": {"nash_conv": sol["nash_conv"], "bb": round(sol["nash_conv_bb"], 6), "target": sol["target"], "converged": sol["converged"],
                "stopped": sol["stopped"], "iterations": sol["iterations"], "seconds": sol["seconds"], "backend": sol["backend"],
                "unit": "a share of the prize pool" if sol["mode"] == "icm" else "a share of the table's chips",
                "text": (f"Measured distance from equilibrium of this simplified game: players could gain at most {sol['nash_conv_bb']:.4f} big blinds "
                         f"in total ({sol['nash_conv'] * 100:.4f}% of {'the prize pool' if sol['mode'] == 'icm' else 'the table chips'}) by best-responding. "
                         f"{'Reached the target.' if sol['converged'] else 'The target was not reached; this is the closest the solve got.'}")},
        "bb_per_share": sol["bb_per_share"], "equity_max_se_points": sol["equity_max_se_points"], "equity_samples": sol["equity_samples"],
        "model": MODEL_PHRASE, "assumptions": ASSUMPTIONS, "not_claimed": NOT_CLAIMED,
        "model_sentence": model_sentence(spot, sol),
        "seconds": round(time.perf_counter() - started, 3),
    }
    hero, hand = data.get("hero"), data.get("hand")
    if hand is not None or hero is not None:
        if hero is None or hand is None:
            raise PushFoldRingError("Give both hero (a seat) and hand to ask about one hand")
        if type(hero) is not int or not 1 <= hero <= n:
            raise PushFoldRingError(f"hero must be a seat from 1 to {n}")
        out["hand"] = _hand_block(sol, spot, hero - 1, parse_hand(hand))
    return out


def model_sentence(spot, sol):
    """The one sentence every screen that shows a reference range carries."""
    n = len(spot["stacks"])
    prizes = ("chip EV" if sol["mode"] == "chips" else "prize equity by the Malmuth-Harville model"
              + ("" if sol["method"] == "exact" else " (other tables as one average stack)"))
    return (f"Reference answers come from a simplified model, not from GTO or optimal play: {n} players, each may only shove all-in or fold, at most one "
            f"player calls, {prizes}, blinds and antes as dead money, card removal exact against one caller and ignored between callers.")


def route(lab, name, data):
    if type(data) is not dict:
        raise PushFoldRingError("The request must be an object")
    if name == "solve":
        return solve(data)
    if name == "info":
        return info()
    raise PushFoldRingError("Unknown operation")


def info():
    return {"model": MODEL_PHRASE, "assumptions": ASSUMPTIONS, "not_claimed": NOT_CLAIMED, "min_players": MIN_PLAYERS, "max_players": MAX_PLAYERS,
            "target": TARGET, "max_iterations": MAX_ITERATIONS, "exact_max": icm.EXACT_MAX, "backend": default_backend().name,
            "positions": POSITION_NAMES}
