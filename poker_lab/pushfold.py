"""Heads-up push/fold: the small blind may only shove all-in or fold, the big blind may only call or fold.

This is a solved game of its own, not Hold'em: no other bet size exists. It is solved over the 169 starting-hand
classes with CFR+ (alternating updates, linearly weighted average), using the all-in equity table in
data/preflop_equity.json (Monte Carlo, so each equity has a small sampling error that is reported alongside).
Class pairs are weighted by the number of ways both hands can be dealt together (card removal).

Money is in big blinds, counted from the start of the hand. The effective stack S is each player's whole
stack before antes and blinds. Posted amounts are capped at the stack. If the small blind folds he loses
what he posted; if the big blind folds to a shove the big blind loses what he posted; a call puts both
stacks in and the pot is split by all-in equity (ties count half).
"""
from functools import lru_cache
import json
from pathlib import Path
import time

try:
    from math import sumprod as _sumprod
except ImportError:                                  # Python before 3.12
    from operator import mul

    def _sumprod(a, b):
        return sum(map(mul, a, b))

from .ranges import CLASSES, combos_of

DATA = Path(__file__).parent / 'data' / 'preflop_equity.json'
SMALL_BLIND, BIG_BLIND = 0.5, 1.0
STACK_RANGE, MAX_ANTE = (1.0, 25.0), 0.5
TARGET = 0.0005             # stop once exploitability (bb per hand) is below this
MAX_ITERATIONS = 6000
ASSUMPTIONS = ('Heads-up. The small blind can only shove all-in or fold; the big blind can only call or fold. '
               'No other bet size exists, so this is not the solution to real Hold\'em. Equities are all-in '
               'equities from a sampled table, with no rake.')


@lru_cache(maxsize=1)
def table():
    try:
        data = json.loads(DATA.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ValueError('The equity table is missing. Run: python3 -m poker_lab.tools.build_preflop_equity') from None
    if data.get('classes') != CLASSES:
        raise ValueError('The equity table does not match the hand classes.')
    return data


def _number(value, name, low, high):
    if type(value) not in (int, float) or value != value or not low <= value <= high:
        raise ValueError(f'{name} must be a number from {low:g} to {high:g}')
    return round(float(value), 3)


def solve(stack_bb, ante=0):
    """Solve for an effective stack (big blinds, 1 to 25) and an ante per player (big blinds, 0 to 0.5)."""
    return _solve(_number(stack_bb, 'stack_bb', *STACK_RANGE), _number(ante, 'ante', 0, MAX_ANTE))


@lru_cache(maxsize=96)
def _solve(stack, ante):
    started = time.perf_counter()
    data = table()
    equity, weights, meta = data['equity'], data['weights'], data['meta']
    n = len(CLASSES)
    total = float(sum(map(sum, weights)))
    posted_sb, posted_bb = min(stack, SMALL_BLIND + ante), min(stack, BIG_BLIND + ante)
    dead = posted_sb + posted_bb          # what a shove gains over folding when the big blind folds, plus the fold loss
    # rows[a][b]: chance of the pair (a, b) times what a call is worth, to the small blind, over the big blind folding
    rows = [[weights[a][b] / total * (stack * (2 * equity[a][b] - 1) - posted_bb) for b in range(n)] for a in range(n)]
    cols = [list(c) for c in zip(*rows)]
    prior = [sum(weights[a]) / total for a in range(n)]              # chance the small blind holds class a

    def shove_edge(a, ys):                # small blind: shove minus fold, summed over the big blind's hands
        return dead * prior[a] + _sumprod(rows[a], ys)

    def exploitability(xs, ys):
        """Average of what each side gains by best-responding to the other's strategy, in bb per hand."""
        sb_best = -posted_sb + sum(max(0.0, shove_edge(a, ys)) for a in range(n))
        bb_best = -posted_sb + sum(xs[a] * dead * prior[a] for a in range(n))
        bb_best += sum(min(0.0, _sumprod(cols[b], xs)) for b in range(n))
        return (sb_best - bb_best) / 2

    r_shove, r_fold = [0.0] * n, [0.0] * n          # small blind regrets (CFR+: never below zero)
    r_call, r_pass = [0.0] * n, [0.0] * n           # big blind regrets
    x, y = [0.5] * n, [0.5] * n                     # current shove and call frequencies
    x_sum, y_sum = [0.0] * n, [0.0] * n
    weight_sum = 0.0
    iteration, best = 0, None
    while iteration < MAX_ITERATIONS:
        iteration += 1
        for a in range(n):
            edge = shove_edge(a, y)
            r_shove[a] = max(0.0, r_shove[a] + (1 - x[a]) * edge)
            r_fold[a] = max(0.0, r_fold[a] - x[a] * edge)
            both = r_shove[a] + r_fold[a]
            x[a] = r_shove[a] / both if both > 0 else 0.5
        for b in range(n):
            edge = -_sumprod(cols[b], x)             # call minus fold for the big blind
            r_call[b] = max(0.0, r_call[b] + (1 - y[b]) * edge)
            r_pass[b] = max(0.0, r_pass[b] - y[b] * edge)
            both = r_call[b] + r_pass[b]
            y[b] = r_call[b] / both if both > 0 else 0.5
        weight_sum += iteration
        for k in range(n):
            x_sum[k] += iteration * x[k]
            y_sum[k] += iteration * y[k]
        if iteration % 20 == 0:
            best = exploitability([v / weight_sum for v in x_sum], [v / weight_sum for v in y_sum])
            if best < TARGET:
                break
    xs, ys = [v / weight_sum for v in x_sum], [v / weight_sum for v in y_sum]
    best = exploitability(xs, ys)
    reach = [sum(weights[a][b] / total * xs[a] for a in range(n)) for b in range(n)]   # chance b faces a shove
    edge_call = [(-_sumprod(cols[b], xs) / reach[b]) if reach[b] > 1e-12 else None for b in range(n)]
    value = -posted_sb + sum(xs[a] * shove_edge(a, ys) for a in range(n))
    combos = [combos_of(c) for c in CLASSES]
    rd = lambda v: None if v is None else round(v, 5)
    return {
        'stack_bb': stack, 'ante': ante, 'small_blind': SMALL_BLIND, 'big_blind': BIG_BLIND,
        'classes': CLASSES,
        'shove': [round(v, 4) for v in xs], 'call': [round(v, 4) for v in ys],
        'shove_edge': [rd(shove_edge(a, ys) / prior[a]) for a in range(n)], 'call_edge': [rd(v) for v in edge_call],
        'shove_pct': round(100 * sum(c * v for c, v in zip(combos, xs)) / 1326, 3),
        'call_pct': round(100 * sum(c * v for c, v in zip(combos, ys)) / 1326, 3),
        'value_sb': round(value, 5),
        'exploitability': round(best, 6), 'converged': best < 0.001, 'target': 0.001,
        'iterations': iteration, 'seconds': round(time.perf_counter() - started, 3),
        'equity_max_se_points': round(100 * meta['max_se'], 2), 'equity_samples': meta['samples'],
        'assumptions': ASSUMPTIONS,
    }
