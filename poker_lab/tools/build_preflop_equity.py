"""Build poker_lab/data/preflop_equity.json: all-in equity of every starting-hand class against every other.

Run offline (about ten minutes on two cores):  python3 -m poker_lab.tools.build_preflop_equity

For classes A and B the table holds E[A][B], the share of the pot A wins (a tie counts half) when both
are all-in before the flop, averaged over every way the two hands can be dealt without sharing a card
(`weights[A][B]` counts those ordered combo pairs). Each cell is a Monte Carlo estimate. A sample unit is one
random compatible pair of combos plus 8 random boards; cells are sampled until the standard error across
units is small enough (or a cap is hit). Cells are filled for A before B in grid order, and the other
triangle is 1 - E, so E[A][B] + E[B][A] = 1 holds by construction (the independent check is the
known values in tests/test_pushfold.py). The seed fixes the result; worker count does not matter.
"""
import argparse
import json
import math
import sys
import time
from datetime import datetime, timezone
from multiprocessing import Pool
from pathlib import Path
from random import Random

from ..fasteval import DECK, class_combos, rank_hand
from ..ranges import CLASSES

OUT = Path(__file__).resolve().parent.parent / 'data' / 'preflop_equity.json'
BOARDS_PER_UNIT = 8
BATCH = 200
MIN_UNITS = 400
MAX_UNITS = 12000
TARGET_SE = 0.0034          # as a share of the pot; the reported maximum is what was actually reached
SEED = 20261115

COMBOS = {name: class_combos(name) for name in CLASSES}


def compatible(a, b):
    return [(x, y) for x in COMBOS[a] for y in COMBOS[b] if not set(x) & set(y)]


def cell(args):
    """Estimate E[i][j] for the class pair (i, j), i < j. Returns (i, j, equity, se, units)."""
    i, j, seed, target = args
    pairs = compatible(CLASSES[i], CLASSES[j])
    rng = Random(seed * 1_000_003 + i * 169 + j)
    n = total = square = 0
    while n < MAX_UNITS:
        for _ in range(BATCH):
            x, y = pairs[rng.randrange(len(pairs))]
            used = {*x, *y}
            avail = [c for c in DECK if c not in used]
            draw = rng.sample(avail, 5 * BOARDS_PER_UNIT)
            score = 0.0
            for k in range(0, 5 * BOARDS_PER_UNIT, 5):
                board = draw[k:k + 5]
                ra, rb = rank_hand([*x, *board]), rank_hand([*y, *board])
                score += 1.0 if ra > rb else 0.5 if ra == rb else 0.0
            mean = score / BOARDS_PER_UNIT
            total += mean
            square += mean * mean
            n += 1
        if n >= MIN_UNITS:
            var = max(square / n - (total / n) ** 2, 0.0)
            if math.sqrt(var / n) <= target:
                break
    var = max(square / n - (total / n) ** 2, 0.0)
    return i, j, total / n, math.sqrt(var / n), n


def build(seed=SEED, workers=2, target=TARGET_SE, only=None):
    started = time.time()
    jobs = [(i, j, seed, target) for i in range(169) for j in range(i + 1, 169)
            if only is None or (i, j) in only]
    equity = [[0.5] * 169 for _ in range(169)]
    se_max = se_sum = 0.0
    units = 0
    with Pool(workers) as pool:
        for done, (i, j, e, se, n) in enumerate(pool.imap_unordered(cell, jobs, chunksize=16), 1):
            equity[i][j], equity[j][i] = round(e, 5), round(1 - e, 5)
            se_max, se_sum, units = max(se_max, se), se_sum + se, units + n
            if done % 1000 == 0:
                print(f'{done}/{len(jobs)} cells, {time.time() - started:.0f}s', file=sys.stderr, flush=True)
    weights = [[len(compatible(a, b)) for b in CLASSES] for a in CLASSES]
    meta = {'samples': units * BOARDS_PER_UNIT, 'units': units, 'boards_per_unit': BOARDS_PER_UNIT, 'seed': seed,
            'max_se': round(se_max, 5), 'mean_se': round(se_sum / max(len(jobs), 1), 5),
            'target_se': target, 'cells': len(jobs), 'build_seconds': round(time.time() - started, 1),
            'generated': datetime.now(timezone.utc).strftime('%Y-%m-%d'),
            'note': 'equity is a share of the pot (ties count half); se is the standard error of one cell, as a share of the pot'}
    return {'meta': meta, 'classes': CLASSES, 'equity': equity, 'weights': weights}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--seed', type=int, default=SEED)
    parser.add_argument('--workers', type=int, default=2)
    args = parser.parse_args()
    data = build(args.seed, args.workers)
    OUT.parent.mkdir(exist_ok=True)
    OUT.write_text(json.dumps(data, separators=(',', ':')), encoding='utf-8')
    print(json.dumps(data['meta'], indent=1))


if __name__ == '__main__':
    main()
