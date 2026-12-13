"""Measure the turn-and-river solver on this computer and write docs/TURN_SOLVER_TIMINGS.md.

    python3 -m poker_lab.tools.bench_turn run grid        # ranges x bet trees (one fresh process per cell)
    python3 -m poker_lab.tools.bench_turn run ablate      # each optimisation on and off
    python3 -m poker_lab.tools.bench_turn run estimate    # the page's estimate against the measured grid
    python3 -m poker_lab.tools.bench_turn report          # assemble docs/TURN_SOLVER_TIMINGS.md

Results are kept as JSON in --work (default ./bench-results) so a section can be re-run on its own. Nothing here is
estimated: every number in the report is a measurement from the run that wrote it. numpy is never imported.
"""
import argparse
import json
import os
import platform
import random
try:
    import resource                 # not on Windows
except ImportError:
    resource = None
import subprocess
import sys
from pathlib import Path
from statistics import median
from time import perf_counter

from .. import river, turn, turnjobs

BOARDS = {'rainbow': 'Kh 8c 2d 5s', 'two-tone': 'Kh 8h 2c 5c', 'monotone': 'Kh 8h 5h 2h', 'paired two-tone': 'Kh Kd 5h 5d'}
TREES = {
    'A': {'label': '1 turn size + 1 river size', 'turn_sizes': [0.5], 'river_sizes': [0.5], 'raise_sizes': [], 'max_raises': 0},
    'B': {'label': '1 turn size + 2 river sizes', 'turn_sizes': [0.5], 'river_sizes': [0.33, 0.75], 'raise_sizes': [], 'max_raises': 0},
    'C': {'label': '2 + 2 sizes, one raise (1x pot) per street', 'turn_sizes': [0.33, 0.75], 'river_sizes': [0.33, 0.75],
          'raise_sizes': [1.0], 'max_raises': 1},
}
SIZES = (30, 60, 100, 150)
POT, STACK = 100, 300
RANKS = 'AKQJT98765432'


def random_range(seed, target, blocked):
    """About `target` combos made of random hand classes, every weight 1 (so the range is suit-symmetric)."""
    rng = random.Random(seed)
    classes = []
    for i, a in enumerate(RANKS):
        for j, b in enumerate(RANKS):
            if i == j:
                classes.append(a + a)
            elif i < j:
                classes += [a + b + 's', a + b + 'o']
    rng.shuffle(classes)
    out, total = {}, 0
    for name in classes:
        count = sum(1 for a, b in river._class_combos(name) if a not in blocked and b not in blocked)
        if count and total + count <= target:
            out[name] = 1
            total += count
        if total >= target - 1:
            break
    return out


def make_game(board, size, tree):
    blocked = set(turn.parse_turn_board(board))
    t = TREES[tree]
    return turn.prepare(board, POT, STACK, random_range(3, size, blocked), random_range(4, size, blocked),
                        t['turn_sizes'], False, t['river_sizes'], False, t['raise_sizes'], False, t['max_raises'],
                        combo_limit=1000)


def machine():
    model = ''
    try:
        for line in Path('/proc/cpuinfo').read_text(encoding='utf-8').splitlines():
            if line.startswith('model name'):
                model = line.split(':', 1)[1].strip()
                break
    except OSError:
        pass
    mem = ''
    try:
        for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
            if line.startswith('MemTotal'):
                mem = f"{int(line.split()[1]) / 1048576:.1f} GB"
                break
    except OSError:
        pass
    return {'cpu': model or platform.processor() or 'unknown', 'cores': os.cpu_count(), 'python': platform.python_version(),
            'platform': platform.platform(), 'memory': mem, 'default_workers': turn.default_workers()}


# --------------------------------------------------------------------------- one grid cell (a fresh process)
def cell(size, tree, cap, board=BOARDS['rainbow'], workers=1):
    game = make_game(board, size, tree)
    trace = []
    started = perf_counter()
    sol = turn.solve_game(game, target=0.005, time_limit=cap, workers=workers, trace=trace)
    wall = perf_counter() - started

    def first(limit):
        for it, _, pct, at in trace:
            if pct <= limit:
                return {'iterations': it, 'seconds': round(at, 2)}
        return None

    return {'size': size, 'tree': tree, 'board': board, 'combos': game.n, 'turn_nodes': len(game.turn.decisions),
            'calls_with_river': sum(1 for t in game.terms if t['tree'] is not None),
            'calls_all_in': sum(1 for t in game.terms if t['tree'] is None),
            'river_nodes': [len(t['tree'].decisions) for t in game.terms if t['tree'] is not None],
            'rivers_solved': len(game.make_plan(True)), 'decision_nodes': turn.node_count(game),
            'subgames': turn.state_count(game), 'iterations': sol.iterations, 'seconds': round(wall, 2),
            'solve_seconds': round(sol.solve_seconds, 2), 'seconds_per_iteration': round(sol.solve_seconds / max(1, sol.iterations), 4),
            'to_1pct': first(1.0), 'to_half_pct': first(0.5), 'final_pct': round(sol.expl / game.pot * 100, 4),
            'stopped': sol.stopped, 'capped': sol.stopped == 'time', 'work_units': round(turn.work_units(game)),
            'peak_rss_mb': round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024) if resource else 0, 'workers': sol.workers,
            'trace': [(i, round(s, 3), round(p, 4), round(w, 3)) for i, s, p, w in trace]}


def run_grid(work, cap):
    results = []
    for tree in TREES:
        for size in SIZES:
            cmd = [sys.executable, '-m', 'poker_lab.tools.bench_turn', 'cell', '--size', str(size), '--tree', tree,
                   '--cap', str(cap)]
            print('running', size, tree, flush=True)
            out = subprocess.run(cmd, capture_output=True, text=True, check=True)
            data = json.loads(out.stdout.strip().splitlines()[-1])
            print('   ', data['iterations'], 'iterations', data['seconds'], 's', data['final_pct'], '%',
                  'capped' if data['capped'] else '', flush=True)
            results.append(data)
            (work / 'grid.json').write_text(json.dumps(results), encoding='utf-8')


# --------------------------------------------------------------------------- ablations
def timed(game, workers=1, iso=True, precompute=True, cache=True, iterations=10, repeats=3):
    setups, per = [], []
    for _ in range(repeats):
        t0 = perf_counter()
        solver = turn.TurnSolver(game, workers, iso, precompute, cache)
        setups.append(perf_counter() - t0)
        solver.iterate(1)
        t1 = perf_counter()
        solver.iterate(iterations)
        per.append((perf_counter() - t1) / iterations)
        solver.close()
    return {'setup': round(median(setups), 3), 'per_iteration': round(median(per), 4), 'best_per_iteration': round(min(per), 4),
            'rivers_solved': len(game.make_plan(iso))}


def run_ablate(work, quick=False):
    out = {'switches': [], 'iso': [], 'workers': [], 'to_target': []}
    sizes = (60, 100) if not quick else (30,)
    for size in sizes:
        game = make_game(BOARDS['rainbow'], size, 'B')
        print('switches', size, flush=True)
        base = timed(game)
        for name, kw in (('all on (baseline)', {}), ('1. ranks and sort orders recomputed every pass', {'precompute': False}),
                         ('4. current strategy recomputed at every visit', {'cache': False}),
                         ('both off', {'precompute': False, 'cache': False})):
            r = timed(game, **kw) if kw else base
            out['switches'].append({'size': size, 'tree': 'B', 'name': name, **r,
                                    'relative': round(r['per_iteration'] / base['per_iteration'], 3)})
    for size in sizes:
        for bname, board in BOARDS.items():
            game = make_game(board, size, 'B')
            print('iso', size, bname, flush=True)
            on, off = timed(game, iso=True), timed(game, iso=False)
            out['iso'].append({'size': size, 'board': bname, 'cards': board, 'rivers_with': on['rivers_solved'],
                               'rivers_without': off['rivers_solved'], 'per_iteration_on': on['per_iteration'],
                               'per_iteration_off': off['per_iteration'], 'setup_on': on['setup'], 'setup_off': off['setup'],
                               'speedup': round(off['per_iteration'] / on['per_iteration'], 3)})
    cores = os.cpu_count() or 1
    for size in sizes:
        for tree in ('A', 'B', 'C') if size <= 60 else ('B',):
            game = make_game(BOARDS['rainbow'], size, tree)
            row = {'size': size, 'tree': tree, 'cores': cores}
            for workers in sorted({1, min(2, cores), cores}):
                print('workers', size, tree, workers, flush=True)
                row[f'w{workers}'] = timed(game, workers=workers, iterations=8, repeats=2)
            out['workers'].append(row)
    # the whole-solve effect: time to 1% of the pot, single process and with helpers, on a two-tone board
    game = make_game(BOARDS['two-tone'], 60, 'B')
    for label, kw in (('baseline, merged twins, one process', {}), ('twins not merged', {'iso': False}),
                      ('ranks recomputed every pass', {'precompute': False}), ('sigma cache off', {'cache': False}),
                      (f'{cores} helper processes', {'workers': cores})):
        print('to target', label, flush=True)
        trace = []
        sol = turn.solve_game(game, target=0.01, time_limit=240, trace=trace, **kw)
        out['to_target'].append({'name': label, 'size': 60, 'tree': 'B', 'board': 'two-tone', 'iterations': sol.iterations,
                                 'seconds': round(sol.seconds, 2), 'final_pct': round(sol.expl / game.pot * 100, 4),
                                 'stopped': sol.stopped, 'workers': sol.workers})
    (work / 'ablate.json').write_text(json.dumps(out), encoding='utf-8')
    return out


# --------------------------------------------------------------------------- the page's estimate against the measurements
def run_estimate(work):
    grid = json.loads((work / 'grid.json').read_text(encoding='utf-8'))
    rows = []
    unit = turnjobs.calibrate()
    for c in grid:
        game = make_game(c['board'], c['size'], c['tree'])
        est = turnjobs.estimate_seconds(game, 1)
        rows.append({'size': c['size'], 'tree': c['tree'], 'estimate': est, 'measured': c['to_half_pct']['seconds'] if c['to_half_pct'] else None,
                     'capped': c['capped'], 'seconds_per_iteration_measured': c['seconds_per_iteration'],
                     'seconds_per_iteration_model': round(unit * turn.work_units(game), 4)})
    out = {'unit': unit, 'iterations_constant': turnjobs.ITERATIONS_TO_TARGET, 'rows': rows}
    (work / 'estimate.json').write_text(json.dumps(out), encoding='utf-8')
    return out


# --------------------------------------------------------------------------- the report
def table(headers, rows):
    lines = ['| ' + ' | '.join(headers) + ' |', '|' + '|'.join(['---'] * len(headers)) + '|']
    lines += ['| ' + ' | '.join(str(x) for x in row) + ' |' for row in rows]
    return '\n'.join(lines)


def fmt_reach(r, capped):
    if r is None:
        return 'not reached' + (' (cap)' if capped else '')
    return f"{r['seconds']} s ({r['iterations']} it)"


def report(work, out_path):
    machine_info = json.loads((work / 'machine.json').read_text(encoding='utf-8'))
    grid = json.loads((work / 'grid.json').read_text(encoding='utf-8')) if (work / 'grid.json').exists() else []
    ab = json.loads((work / 'ablate.json').read_text(encoding='utf-8')) if (work / 'ablate.json').exists() else None
    est = json.loads((work / 'estimate.json').read_text(encoding='utf-8')) if (work / 'estimate.json').exists() else None
    numpy = json.loads((work / 'numpy.json').read_text(encoding='utf-8')) if (work / 'numpy.json').exists() else None
    lines = ['# Turn-and-river solver: measured timings', '',
             'Every number below was measured by `python3 -m poker_lab.tools.bench_turn` on the machine described here; '
             'nothing is estimated except where a column is called an estimate. Rows marked **cap** hit the wall-clock '
             'cap before reaching the target, so their time is the cap and their exploitability is what was reached.', '',
             '## Machine', '',
             f"- CPU: {machine_info['cpu']}", f"- Cores: {machine_info['cores']} (default workers = cores - 1 = {machine_info['default_workers']})",
             f"- Memory: {machine_info['memory']}", f"- Python {machine_info['python']}, {machine_info['platform']}",
             '- Pure Python (standard library + pokerkit); no numpy in the solver.', '',
             '## How the numbers are taken', '',
             f"- Spot: pot {POT}, effective stack {STACK} (stack-to-pot 3), one fixed seeded random range per size "
             '(random hand classes, weight 1, so the ranges are suit-symmetric), board Kh 8c 2d 5s (rainbow, so no river cards are '
             'merged) unless a table says otherwise.',
             '- "Combos" are the sizes after removing the board: the grid names are the targets (30, 60, 100, 150).',
             '- Bet trees: **A** = 1 turn size (50%) + 1 river size (50%); **B** = 1 turn size (50%) + 2 river sizes (33%, 75%); '
             '**C** = 2 turn sizes (33%, 75%) + 2 river sizes (33%, 75%) with one raise (1x pot) allowed per street. No all-in options '
             '(stacks are deep enough that they are not forced).',
             '- Exploitability is the exact best-response measure over the whole two-street game, as % of the starting pot. '
             'It is checked every few iterations (spaced so the checks cost about one eighth of the run); the time reported for a '
             'target is wall-clock seconds, checks included, at the first check at or below it, so it can overshoot the true '
             'crossing by a few iterations.',
             '- Each grid cell ran in its own fresh process, one solving process (workers = 1), with a hard cap '
             f"of {grid[0].get('cap', 300) if grid else 300} s.", '']
    if grid:
        lines += ['## Grid: time to 1% and 0.5% of the pot', '']
        rows = []
        for c in grid:
            rows.append([f"{c['combos'][0]}x{c['combos'][1]}", f"{c['tree']}", c['turn_nodes'], f"{c['subgames']} / {c['rivers_solved']}",
                         c['decision_nodes'], fmt_reach(c['to_1pct'], c['capped']), fmt_reach(c['to_half_pct'], c['capped']),
                         f"{c['final_pct']}%" + (' **cap**' if c['capped'] else ''), c['iterations'],
                         c['seconds_per_iteration'], c['peak_rss_mb']])
        lines += [table(['combos (OOP x IP)', 'tree', 'turn nodes', 'river subgames / cards', 'decision nodes (all)',
                         'to 1%', 'to 0.5%', 'final exploitability', 'iterations run', 's / iteration', 'peak RSS MB'], rows), '',
                  '"River subgames" is the number of (turn call x river card) river games solved at once; "decision nodes (all)" '
                  'counts every decision point held in memory (turn plus all river games). Times are single-process.', '']
        done = [c for c in grid if c['to_half_pct']]
        if done:
            lines += [f"Median iterations to reach 1% in the cells that got there: "
                      f"{median([c['to_1pct']['iterations'] for c in grid if c['to_1pct']])}; to reach 0.5%: "
                      f"{median([c['to_half_pct']['iterations'] for c in done])}.", '']
    if ab:
        lines += ['## What each optimisation is worth', '',
                  'Seconds per iteration (median of 3 fresh solvers, 10 iterations each, after one warm-up iteration; tree B, rainbow board). '
                  '"Relative" is time divided by the baseline: above 1 means the switch being off is slower, i.e. the optimisation helps.', '']
        lines += [table(['combos', 'configuration', 'setup s', 's / iteration', 'relative'],
                        [[r['size'], r['name'], r['setup'], r['per_iteration'], r['relative']] for r in ab['switches']]), '',
                  'Switches 1 and 4 are exact: the tests assert that the solution is bit-for-bit the same either way.', '',
                  '### Suit isomorphism (river cards that are the same up to relabelling suits)', '',
                  table(['combos', 'board', 'river cards solved (merged / unmerged)', 's / iteration merged', 's / iteration unmerged',
                         'speed-up', 'setup s (merged / unmerged)'],
                        [[r['size'], f"{r['board']} ({r['cards']})", f"{r['rivers_with']} / {r['rivers_without']}", r['per_iteration_on'],
                          r['per_iteration_off'], r['speedup'], f"{r['setup_on']} / {r['setup_off']}"] for r in ab['iso']]), '',
                  'Merging needs the board and both weighted ranges to look the same after the suit swap; it is checked on the real '
                  'weights and silently falls back to solving every card when it does not hold. A fully suit-symmetric range is the '
                  'best case; ranges with individual suited combos weighted differently merge less or not at all.', '',
                  '### Helper processes (river cards split over processes)', '',
                  table(['combos', 'tree', 'workers', 's / iteration', 'setup s', 'speed-up vs 1 process'],
                        [[r['size'], r['tree'], int(k[1:]), r[k]['per_iteration'], r[k]['setup'],
                          round(r['w1']['per_iteration'] / r[k]['per_iteration'], 2)]
                         for r in ab['workers'] for k in sorted(x for x in r if x.startswith('w'))]), '',
                  'Setup includes starting the helper processes (a fresh interpreter each, under the "spawn" start method that '
                  'Windows also uses). Results with helpers are bit-for-bit equal to single-process results (asserted in the tests).', '',
                  '### Whole-solve effect (60x60, tree B, two-tone board Kh 8h 2c 5c, target 1% of the pot)', '',
                  table(['configuration', 'seconds (wall, incl. setup)', 'iterations', 'exploitability reached', 'stopped'],
                        [[r['name'], r['seconds'], r['iterations'], f"{r['final_pct']}%", r['stopped']] for r in ab['to_target']]), '']
    if est:
        lines += ['## The page estimate against these measurements', '',
                  f"The page runs a short calibration solve on this computer and multiplies its measured cost per unit of work by the "
                  f"number of work units in your spot and by {est['iterations_constant']} iterations (140 for trees with more than 1500 decision nodes held at once, such as tree C), the counts taken from the grid above, and by a measured cost factor of {turnjobs.COST_FACTOR} (the calibration run is smaller than most spots and runs hotter in cache). "
                  'It is labelled an estimate. Against the grid (time to 0.5%):', '']
        rows = [[f"{r['size']}", r['tree'], r['estimate'], r['measured'] if r['measured'] is not None else ('cap' if r['capped'] else 'n/a'),
                 (round(r['estimate'] / r['measured'], 2) if r['measured'] else ''), r['seconds_per_iteration_model'],
                 r['seconds_per_iteration_measured']] for r in est['rows']]
        lines += [table(['combos', 'tree', 'estimate s', 'measured s to 0.5%', 'estimate / measured', 's / iteration model', 's / iteration measured'],
                        rows), '']
    if numpy:
        lines += ['## numpy what-if (throwaway script, not shipped)', '', numpy['text'], '']
    out_path.write_text('\n'.join(lines), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('cell')
    c.add_argument('--size', type=int, required=True)
    c.add_argument('--tree', choices=sorted(TREES), required=True)
    c.add_argument('--cap', type=float, default=300)
    c.add_argument('--workers', type=int, default=1)
    r = sub.add_parser('run')
    r.add_argument('section', choices=['grid', 'ablate', 'estimate', 'machine'])
    r.add_argument('--cap', type=float, default=300)
    r.add_argument('--quick', action='store_true')
    r.add_argument('--work', default='bench-results')
    rep = sub.add_parser('report')
    rep.add_argument('--work', default='bench-results')
    rep.add_argument('--out', default='docs/TURN_SOLVER_TIMINGS.md')
    args = parser.parse_args()
    if args.cmd == 'cell':
        print(json.dumps({**cell(args.size, args.tree, args.cap, workers=args.workers), 'cap': args.cap}))
        return
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    if args.cmd == 'report':
        report(work, Path(args.out))
        print('wrote', args.out)
        return
    if args.section == 'machine':
        (work / 'machine.json').write_text(json.dumps(machine()), encoding='utf-8')
    elif args.section == 'grid':
        run_grid(work, args.cap)
    elif args.section == 'ablate':
        run_ablate(work, args.quick)
    elif args.section == 'estimate':
        run_estimate(work)


if __name__ == '__main__':
    main()
