"""Build `poker_lab/data/omaha_rank_plo4.json`: the 16,432 four-card PLO hand classes ranked by all-in equity heads-up
against one uniformly random hand (random five-card boards, high hand only). See poker_lab/omaharank.py.

    python -m poker_lab.tools.build_omaha_ranking --measure 20            # time a small sample, estimate the full run
    python -m poker_lab.tools.build_omaha_ranking --boards 3000           # build (resumes from the progress file)
    python -m poker_lab.tools.build_omaha_ranking --boards 40000 --workers 30 --out my_rank.json   # a bigger machine

How the estimate is made (a seeded Monte Carlo with a stated sample size and a standard error for every class):
  * board number b is drawn from Random('omaha-rank|seed|b'): five cards, uniform over the deck;
  * one table gives the best five-card hand of every pair of unseen cards with exactly three board cards (about 11 ms),
    and in Omaha a hand's rank is the best of its six hole pairs, so a hand costs six lookups;
  * `opponents` random opposing hands are drawn from the cards the board leaves (shared by every class on that board);
  * every class is placed with a uniformly random assignment of its suit groups to suits; the deal counts only when the
    placement does not touch the board (rejection keeps every class's sample uniform), and against the opposing hands
    that do not touch the placement: a win scores 1, a tie 0.5;
  * a class's observation for a board is the mean score over those opponents; observations of different boards are
    independent, so the standard error of a class is sqrt(variance of its observations / their number).
Boards are cut into chunks of `--chunk` boards; chunk results are added in chunk order, so the numbers do not depend
on the number of workers. Progress is written after every chunk to the progress file (default: the output name plus
.progress) and a later run with the same settings continues from it. Works with the spawn start method (Windows).
"""
import argparse
from array import array
from datetime import datetime, timezone
import hashlib
from itertools import combinations, permutations
import json
import multiprocessing
import os
from pathlib import Path
from random import Random
import sys
import tempfile
import time

from poker_lab import fasteval, omaharange, omaharank

FORMAT = 1
OPPONENTS = 48
CHUNK = 25
PERMS = list(permutations(range(4)))
_W = {}


def _init_worker():
    """Per-process setup: the class list as flat (rank*4, group index) lists."""
    if _W:
        return
    tab = omaharange.table(4)
    _W['keys'] = [v.key for v in tab.views]
    _W['flat'] = [[(r * 4, gi) for gi, h in enumerate(v.hold) for r in h] for v in tab.views]


def run_chunk(args):
    """Boards [first, last) of a run: returns (observations per class, sum of observation, sum of squares) as arrays."""
    seed, first, last, opponents = args
    _init_worker()
    flat = _W['flat']
    nc = len(flat)
    cnt, tot, sq = array('d', [0.0]) * nc, array('d', [0.0]) * nc, array('d', [0.0]) * nc
    rank_hand = fasteval.rank_hand
    deck = range(52)
    for b in range(first, last):
        rng = Random(f'omaha-rank|{seed}|{b}')
        board = rng.sample(deck, 5)
        bmask = 0
        for c in board:
            bmask |= 1 << c
        unseen = [c for c in deck if not bmask >> c & 1]
        triples = list(combinations(board, 3))
        pr = [0] * 2704
        for a, c in combinations(unseen, 2):
            pr[a * 52 + c] = max(rank_hand((a, c) + t) for t in triples)
        opps = []
        for _ in range(opponents):
            o = sorted(rng.sample(unseen, 4))
            m = 0
            for c in o:
                m |= 1 << c
            opps.append((m, max(pr[o[i] * 52 + o[j]] for i in range(3) for j in range(i + 1, 4))))
        draws = [rng.random() for _ in range(nc)]
        for ci in range(nc):
            perm = PERMS[int(draws[ci] * 24)]
            cards = sorted([r4 + perm[gi] for r4, gi in flat[ci]])
            m = 0
            for c in cards:
                m |= 1 << c
            if m & bmask:
                continue
            c0, c1, c2, c3 = cards
            h = max(pr[c0 * 52 + c1], pr[c0 * 52 + c2], pr[c0 * 52 + c3], pr[c1 * 52 + c2], pr[c1 * 52 + c3], pr[c2 * 52 + c3])
            n = 0
            s = 0.0
            for om, orank in opps:
                if not om & m:
                    n += 1
                    if h > orank:
                        s += 1.0
                    elif h == orank:
                        s += 0.5
            if n:
                x = s / n
                cnt[ci] += 1.0
                tot[ci] += x
                sq[ci] += x * x
    return cnt, tot, sq


def _settings(args):
    return {'seed': args.seed, 'opponents': args.opponents, 'chunk': args.chunk, 'boards': args.boards}


def _write_json(path, data, compact=False):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name, suffix='.tmp')
    try:
        with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(data, f, separators=(',', ':') if compact else None)
        os.replace(temp, path)
    except BaseException:
        if os.path.exists(temp):
            os.unlink(temp)
        raise


def finish(args, acc, elapsed, workers):
    cnt, tot, sq = acc
    keys = _W['keys']
    rows = []
    for i, key in enumerate(keys):
        n = cnt[i]
        if n < 2:
            raise SystemExit(f'class {key} got only {n:g} observations; use more boards')
        eq = tot[i] / n
        var = max(0.0, (sq[i] - n * eq * eq) / (n - 1))
        rows.append((key, eq, (var / n) ** 0.5, n))
    rows.sort(key=lambda r: (-r[1], r[0]))
    ses = [r[2] for r in rows]
    ns = [r[3] for r in rows]
    meta = {
        'format': FORMAT, 'game': 'plo', 'version': 1,
        'label': omaharank.LABEL,
        'method': ('Seeded Monte Carlo: boards drawn at random, a shared set of random opposing hands per board, every '
                   'class placed with a random suit assignment (see poker_lab/tools/build_omaha_ranking.py). Equity is the '
                   'share of the pot against one random hand, a tie counting half. High hand only.'),
        'seed': args.seed, 'boards': args.boards, 'opponents_per_board': args.opponents, 'chunk': args.chunk,
        'samples_min': int(min(ns)), 'samples_mean': round(sum(ns) / len(ns), 1),
        'opponent_hands_per_class_mean': round(sum(ns) / len(ns) * args.opponents * 0.75, 1),
        'se_max': round(max(ses), 6), 'se_mean': round(sum(ses) / len(ses), 6),
        'se_median': round(sorted(ses)[len(ses) // 2], 6),
        'build_seconds': round(elapsed, 1), 'workers': workers, 'classes': len(rows),
        'order_digest': hashlib.sha256(' '.join(r[0] for r in rows).encode()).hexdigest()[:16],
        'created': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
        'python': sys.version.split()[0],
        'note': ('Classes whose equities are within their standard errors are in an arbitrary order. This is an '
                 'equity ranking, not a playability ranking and not a solved one.'),
    }
    data = dict(meta)
    data['order'] = ' '.join(r[0] for r in rows)
    data['eq'] = [int(round(r[1] * 10000)) for r in rows]
    data['se'] = [int(round(r[2] * 100000)) for r in rows]
    _write_json(args.out, data, compact=True)
    return meta, len(Path(args.out).read_bytes())


def build(args):
    chunks = [(args.seed, s, min(s + args.chunk, args.boards), args.opponents) for s in range(0, args.boards, args.chunk)]
    progress = Path(args.progress)
    nc = omaharange.table(4).views.__len__()
    acc = [array('d', [0.0]) * nc for _ in range(3)]
    done, elapsed = 0, 0.0
    if progress.exists() and not args.restart:
        try:
            saved = json.loads(progress.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise SystemExit(f'{progress} cannot be read; delete it or use --restart')
        if saved.get('settings') != _settings(args):
            raise SystemExit(f'{progress} was made with other settings {saved.get("settings")}; use --restart to start over')
        done, elapsed = saved['done'], saved['elapsed']
        acc = [array('d', saved[k]) for k in ('cnt', 'tot', 'sq')]
        print(f'resuming after {done} of {len(chunks)} chunks ({elapsed:.0f} s already spent)', flush=True)
    _init_worker()
    started = time.perf_counter()
    last_save = started
    todo = chunks[done:]

    def add(part):
        for a, b in zip(acc, part):
            for i, x in enumerate(b):
                a[i] += x

    def save(count):
        _write_json(progress, {'settings': _settings(args), 'done': count, 'elapsed': elapsed + time.perf_counter() - started,
                               'cnt': list(acc[0]), 'tot': list(acc[1]), 'sq': list(acc[2])}, compact=True)

    if args.workers > 1 and todo:
        ctx = multiprocessing.get_context('spawn')
        pool = ctx.Pool(args.workers, initializer=_init_worker)
        results = pool.imap(run_chunk, todo)
    else:
        pool, results = None, map(run_chunk, todo)
    try:
        for k, part in enumerate(results, 1):
            add(part)
            done += 1
            now = time.perf_counter()
            if now - last_save >= args.save_every or done == len(chunks):
                save(done)
                last_save = now
                rate = (now - started) / k
                print(f'{done}/{len(chunks)} chunks, {elapsed + now - started:.0f} s, about {rate * (len(chunks) - done):.0f} s to go', flush=True)
    finally:
        if pool is not None:
            pool.terminate()
            pool.join()
    total = elapsed + time.perf_counter() - started
    meta, size = finish(args, acc, total, args.workers)
    print(json.dumps({k: meta[k] for k in ('boards', 'opponents_per_board', 'samples_min', 'samples_mean', 'se_max', 'se_mean',
                                             'se_median', 'build_seconds', 'workers')}), f'file {args.out} {size} bytes', flush=True)


def measure(args):
    """Time a few boards and say what the full run would cost and how large its error would be."""
    _init_worker()
    n = args.measure
    t = time.perf_counter()
    cnt, tot, sq = run_chunk((args.seed, 0, n, args.opponents))
    secs = time.perf_counter() - t
    ses = []
    for i in range(len(cnt)):
        if cnt[i] >= 2:
            eq = tot[i] / cnt[i]
            ses.append((max(0.0, (sq[i] - cnt[i] * eq * eq) / (cnt[i] - 1)) / cnt[i]) ** 0.5)
    ses.sort()
    per_board = secs / n
    print(f'{n} boards in {secs:.1f} s = {per_board:.3f} s per board (one process)')
    print(f'standard error over classes with at least 2 observations: median {ses[len(ses) // 2]:.4f}, max {ses[-1]:.4f}')
    sd2 = (ses[len(ses) // 2] * n ** 0.5)
    for boards in (1000, 2000, 3000, 5000, 10000, 40000):
        print(f'  {boards:>6} boards: about {per_board * boards / 60:.1f} min on one process; median SE about {sd2 / boards ** 0.5:.4f}')


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    default_out = Path(__file__).resolve().parent.parent / 'data' / 'omaha_rank_plo4.json'
    ap.add_argument('--boards', type=int, default=3000, help='random boards (more boards, smaller error)')
    ap.add_argument('--opponents', type=int, default=OPPONENTS, help='random opposing hands per board')
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--chunk', type=int, default=CHUNK, help='boards per chunk (results are added in chunk order)')
    ap.add_argument('--workers', type=int, default=1, help='processes (use the number of cores)')
    ap.add_argument('--out', default=str(default_out))
    ap.add_argument('--progress', default=None, help='progress file (default: the output name + .progress)')
    ap.add_argument('--save-every', type=float, default=20.0, help='seconds between progress saves')
    ap.add_argument('--restart', action='store_true', help='ignore an existing progress file')
    ap.add_argument('--measure', type=int, default=0, help='time this many boards and print an estimate; writes nothing')
    args = ap.parse_args(argv)
    if args.boards < 2 or args.opponents < 1 or args.chunk < 1 or args.workers < 1:
        ap.error('boards must be at least 2; opponents, chunk and workers at least 1')
    args.progress = args.progress or str(args.out) + '.progress'
    if args.measure:
        measure(args)
    else:
        build(args)


if __name__ == '__main__':
    main()
