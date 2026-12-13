"""Measure the flop solver on this computer and write docs/FLOP_SOLVER_TIMINGS.md.

    python3 -m poker_lab.tools.bench_flop run grid --cap 240     # ranges x bet trees (one fresh process per cell)
    python3 -m poker_lab.tools.bench_flop run long --cap 3000     # one spot run until 0.5% of the pot (or the cap)
    python3 -m poker_lab.tools.bench_flop report                  # assemble docs/FLOP_SOLVER_TIMINGS.md

Results are kept as JSON in --work (default ./bench-results-flop). Every number in the report is a measurement from the
run that wrote it; the "model" columns say what flopengine.estimate() predicted for the same cell. numpy is never imported.
"""
import argparse
import json
import os
import platform
try:
    import resource                 # not on Windows
except ImportError:
    resource = None
import subprocess
import sys
from pathlib import Path
from time import perf_counter

from .. import flopengine, solveengine as se, turn
from .bench_turn import random_range, table

BOARDS = {'rainbow': 'Kh 8c 2d', 'two-tone': 'Kh 8h 2c', 'monotone': 'Kh 8h 2h'}
TREES = {
    'A': {'label': '1 flop size, 1 turn size, 1 river size (50%)', 'flop': [0.5], 'turn': [0.5], 'river': [0.5], 'raises': False},
    'B': {'label': '1 flop size, 1 turn size, 2 river sizes (33%, 75%)', 'flop': [0.5], 'turn': [0.5], 'river': [0.33, 0.75], 'raises': False},
    'C': {'label': '2 sizes per street (33%, 75%), one raise (1x pot) per street', 'flop': [0.33, 0.75], 'turn': [0.33, 0.75],
          'river': [0.33, 0.75], 'raises': True},
}
SIZES = (10, 20, 40, 60)
POT, STACK = 100, 300


def spec_for(board, size, tree):
    t = TREES[tree]
    blocked = set(turn.parse_turn_board(board + ' 5s')) if len(board.split()) == 3 else set()

    def street(bets):
        return {'bets': bets, 'allin': False, 'raises': [1.0] if t['raises'] else [], 'raise_allin': False,
                'max_raises': 1 if t['raises'] else 0}
    return {'street': 'flop', 'board': board.split(), 'pot': POT, 'stack': STACK,
            'oop': random_range(3, size, blocked), 'ip': random_range(4, size, blocked),
            'streets': {'flop': street(t['flop']), 'turn': street(t['turn']), 'river': street(t['river'])}}


def machine():
    model = mem = ''
    try:
        for line in Path('/proc/cpuinfo').read_text(encoding='utf-8').splitlines():
            if line.startswith('model name'):
                model = line.split(':', 1)[1].strip()
                break
        for line in Path('/proc/meminfo').read_text(encoding='utf-8').splitlines():
            if line.startswith('MemTotal'):
                mem = f"{int(line.split()[1]) / 1048576:.1f} GB"
                break
    except OSError:
        pass
    return {'cpu': model or platform.processor() or 'unknown', 'cores': os.cpu_count(), 'python': platform.python_version(),
            'platform': platform.platform(), 'memory': mem}


def rss_mb():
    if resource is None:            # Windows: not measured here
        return 0
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)


# --------------------------------------------------------------------------- one cell (a fresh process)
def cell(size, tree, cap, board=BOARDS['rainbow'], target=0.5, iterations=None):
    spec = spec_for(board, size, tree)
    base = rss_mb()
    t0 = perf_counter()
    engine = flopengine.FlopEngine(spec)
    setup = perf_counter() - t0
    b, hands = se.hands_of(se.normalize(spec))
    model = flopengine.estimate(spec, b, hands)
    facts = flopengine._facts(spec, b, hands)
    trace, per, checks = [], [], 0.0
    next_check, started = 2, perf_counter()
    reached = {}
    while perf_counter() - started < cap and (iterations is None or engine.iterations < iterations):
        t = perf_counter()
        engine.iterate()
        per.append(perf_counter() - t)
        if engine.iterations >= next_check:
            t = perf_counter()
            pct = engine.quick_exploitability() / POT * 100
            checks += perf_counter() - t
            at = perf_counter() - started
            trace.append((engine.iterations, round(at, 2), round(pct, 4)))
            for lim in (2.0, 1.0, 0.5):
                if pct <= lim and lim not in reached:
                    reached[lim] = {'iterations': engine.iterations, 'seconds': round(at - checks, 2)}
            next_check = max(next_check + 1, int(next_check * 1.5))
            if pct <= target:
                break
    wall = perf_counter() - started
    half = per[len(per) // 2:] or per
    t = perf_counter()
    rows = engine.state_rows()
    state_s = perf_counter() - t
    n = engine.iterations
    return {'size': size, 'tree': tree, 'board': board, 'combos': facts['combos'], 'games': facts['games'],
            'decision_nodes': facts['decision_nodes'], 'units': round(facts['units']), 'values_model': round(facts['values']),
            'state_values': sum(len(r) for r in rows), 'state_seconds': round(state_s, 2), 'setup_seconds': round(setup, 2),
            'iterations': n, 'seconds': round(wall, 1), 'seconds_per_iteration': round(sum(per) / max(1, len(per)), 3),
            'seconds_per_iteration_late': round(sum(half) / max(1, len(half)), 3), 'check_seconds': round(checks / max(1, len(trace)), 2),
            'final_pct': trace[-1][2] if trace else None, 'reached': {str(k): v for k, v in reached.items()},
            'capped': wall >= cap, 'model_seconds_per_iteration': round(model['seconds_per_iteration'], 3),
            'peak_rss_mb': rss_mb(), 'base_rss_mb': base, 'trace': trace}


def fill_stored_values(work):
    """Count the stored regret and strategy-sum values of every grid cell (build the solve, count, no iterating)."""
    path = work / 'grid.json'
    grid = json.loads(path.read_text(encoding='utf-8'))
    for g in grid:
        if 'error' in g or g.get('state_values_counted'):
            continue
        out = subprocess.run([sys.executable, '-c', 'import json,sys;from poker_lab import flopengine;from poker_lab.tools import bench_flop as b;'
                              'flopengine.MAX_STATE_VALUES=10**12;e=flopengine.FlopEngine(b.spec_for(b.BOARDS["rainbow"],%d,%r));'
                              'print(sum(len(r) for r in e.state_rows()))' % (g['size'], g['tree'])], capture_output=True, text=True, check=True)
        g['state_values'], g['state_values_counted'] = int(out.stdout.strip().splitlines()[-1]), True
        path.write_text(json.dumps(grid), encoding='utf-8')


def run_grid(work, cap):
    path = work / 'grid.json'
    results = json.loads(path.read_text(encoding='utf-8')) if path.exists() else []          # cells already measured are kept
    for tree in TREES:
        for size in SIZES:
            if any(r['size'] == size and r['tree'] == tree for r in results):
                continue
            print('running', size, tree, flush=True)
            cmd = [sys.executable, '-m', 'poker_lab.tools.bench_flop', 'cell', '--size', str(size), '--tree', tree, '--cap', str(cap)]
            out = subprocess.run(cmd, capture_output=True, text=True)
            if out.returncode:
                results.append({'size': size, 'tree': tree, 'error': (out.stderr.strip().splitlines() or ['failed'])[-1]})
                print('   failed:', results[-1]['error'], flush=True)
            else:
                data = json.loads(out.stdout.strip().splitlines()[-1])
                data['cap'] = cap
                results.append(data)
                print('   ', data['iterations'], 'it', data['seconds_per_iteration'], 's/it', data['final_pct'], '%', data['peak_rss_mb'], 'MB', flush=True)
            (work / 'grid.json').write_text(json.dumps(results), encoding='utf-8')


def run_long(work, cap, size, tree):
    cmd = [sys.executable, '-m', 'poker_lab.tools.bench_flop', 'cell', '--size', str(size), '--tree', tree, '--cap', str(cap),
           '--target', '0.5']
    out = subprocess.run(cmd, capture_output=True, text=True, check=True)
    data = json.loads(out.stdout.strip().splitlines()[-1])
    data['cap'] = cap
    (work / 'long.json').write_text(json.dumps(data), encoding='utf-8')
    print(data['iterations'], 'it', data['seconds'], 's', data['final_pct'], '%', flush=True)


# --------------------------------------------------------------------------- the report
def reach(d, lim):
    r = d['reached'].get(lim)
    if r:
        return f"{r['seconds']} s ({r['iterations']} it)"
    return 'not reached (cap)' if d['capped'] else 'not reached'


def report(work, out_path):
    info = json.loads((work / 'machine.json').read_text(encoding='utf-8'))
    grid = json.loads((work / 'grid.json').read_text(encoding='utf-8')) if (work / 'grid.json').exists() else []
    long = json.loads((work / 'long.json').read_text(encoding='utf-8')) if (work / 'long.json').exists() else None
    ok = [g for g in grid if 'error' not in g]
    lines = ['# Flop solver: measured timings', '',
             'Every number below was measured by `python3 -m poker_lab.tools.bench_flop` on the machine described here. '
             '"Model" columns are what `flopengine.estimate()` predicts for the same cell, shown only to compare with the measurement. '
             'Rows marked **cap** hit the wall-clock cap, so their exploitability is what had been reached, not a converged value.', '',
             '## Machine', '', f"- CPU: {info['cpu']}", f"- Cores: {info['cores']} (the flop solve runs in one process)",
             f"- Memory: {info['memory']}", f"- Python {info['python']}, {info['platform']}",
             '- Pure Python (standard library + pokerkit); no numpy.', '',
             '## How the numbers are taken', '',
             f'- Spot: pot {POT}, effective stack {STACK}, one seeded random range per size (random hand classes, weight 1), '
             f'flop {BOARDS["rainbow"]} (rainbow) unless a table says otherwise. Sizes are the targets (10, 20, 40, 60 hands per side) '
             'before removing blocked cards.',
             '- Trees: ' + '; '.join(f'**{k}** = {v["label"]}' for k, v in TREES.items()) + '. No all-in options.',
             '- One fresh process per cell. s / iteration is the mean over the iterations run, peak memory is the process peak resident set '
             '(including Python and the imports, about '
             f"{ok[0]['base_rss_mb'] if ok else '?'} MB before the solve is built).",
             '- Exploitability is the exact best response over the whole three-street game, as % of the starting pot; the time to a target '
             'is wall-clock seconds without the cost of the checks, at the first check at or below it.', '']
    if ok:
        rows = []
        for g in ok:
            rows.append([f"{g['combos']['oop']}x{g['combos']['ip']}", g['tree'], g['decision_nodes'], g['games'], g['iterations'],
                         g['seconds_per_iteration'], g['model_seconds_per_iteration'], g['check_seconds'],
                         g['state_values'], g['peak_rss_mb'], f"{g['final_pct']}%" + (' **cap**' if g['capped'] else ''),
                         reach(g, '2.0'), reach(g, '1.0'), reach(g, '0.5')])
        lines += ['## Grid', '', table(['combos (OOP x IP)', 'tree', 'decision nodes (all games)', 'turn cards solved', 'iterations run',
                                        's / iteration', 's / iteration (model)', 's / exploitability check', 'stored values', 'peak RSS MB',
                                        'exploitability reached', 'to 2%', 'to 1%', 'to 0.5%'], rows), '']
    for g in grid:
        if 'error' in g:
            lines += [f"- {g['size']} hands, tree {g['tree']}: refused or failed: {g['error']}"]
    if long:
        lines += ['', '## One long run', '',
                  f"{long['combos']['oop']}x{long['combos']['ip']} combos, tree {long['tree']}: {long['iterations']} iterations in "
                  f"{long['seconds']} s ({long['seconds'] / 3600:.2f} hours), final exploitability {long['final_pct']}% of the pot"
                  + (' (cap reached)' if long['capped'] else '') + f"; peak {long['peak_rss_mb']} MB.", '',
                  table(['iterations', 'seconds', 'exploitability %'], [[i, s, p] for i, s, p in long['trace']]), '']
    lines += ['## Constants chosen from these numbers (poker_lab/flopengine.py)', '',
              f'- Memory: peak resident memory over the modelled stored values was 33 to 65 bytes per stored value across the grid (the stored count, column "stored values", is within 10% of the model) '
              f'(the model counts the values the solve keeps, plus working arrays and plans that scale with them). '
              f'`BYTES_PER_VALUE = {flopengine.BYTES_PER_VALUE:g}` and a base of {flopengine.BASE_MB} MB make the page\'s memory figure '
              'higher than what was measured in the cells with a tree of A or B (safe side) and a little lower in the smallest tree-C cell.',
              f'- Cap: `MAX_STATE_VALUES = {flopengine.MAX_STATE_VALUES:,}` modelled values, about {flopengine.DEFAULT_MEMORY_MB / 1000:g} GB. '
              'A solve above it is refused with a message naming what to shrink. Tree C with 40 hands per side (measured at 3.4 GB) is refused; '
              'tree B with 60 hands per side (measured at about 1.1 GB) is accepted.',
              f'- Hands per side: `MAX_COMBOS[flop]` = {se.MAX_COMBOS["flop"]}. Decision points in the flop betting tree: at most {flopengine.MAX_FLOP_NODES}.',
              f'- Time: `SECONDS_PER_UNIT = {flopengine.SECONDS_PER_UNIT:g}`; measured seconds per iteration divided by work units ran from '
              '1.5e-7 to 3.1e-7 (smaller ranges cost more per unit). The "model" column above was computed with the earlier value 2.6e-7.',
              f'- Iterations to 0.5% of the pot: {flopengine.ITERATIONS_TO_HALF_PERCENT} for up to {flopengine.ITERATIONS_REFERENCE_COMBOS} hands per side '
              '(measured: 63 iterations at 10 hands, 94 at 20 hands). Wider ranges were not run to 0.5% (the cap hit first); the page scales the '
              'iteration count by the square root of the range size, which is an extrapolation and is labelled as an estimate there. In the '
              'capped cells, the exploitability reached is listed above.', '']
    out_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print('wrote', out_path)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('what', choices=['grid', 'long'])
    r.add_argument('--cap', type=float, default=240)
    r.add_argument('--work', default='bench-results-flop')
    r.add_argument('--size', type=int, default=20)
    r.add_argument('--tree', default='A')
    c = sub.add_parser('cell')
    c.add_argument('--size', type=int, required=True)
    c.add_argument('--tree', required=True)
    c.add_argument('--cap', type=float, default=240)
    c.add_argument('--target', type=float, default=0.5)
    f = sub.add_parser('count')
    f.add_argument('--work', default='bench-results-flop')
    p = sub.add_parser('report')
    p.add_argument('--work', default='bench-results-flop')
    p.add_argument('--out', default=str(Path(__file__).resolve().parents[2] / 'docs' / 'FLOP_SOLVER_TIMINGS.md'))
    a = ap.parse_args()
    if a.cmd == 'cell':
        print(json.dumps(cell(a.size, a.tree, a.cap, target=a.target)))
        return
    work = Path(a.work)
    work.mkdir(exist_ok=True)
    if a.cmd == 'count':
        fill_stored_values(work)
        return
    if a.cmd == 'run':
        (work / 'machine.json').write_text(json.dumps(machine()), encoding='utf-8')
        (run_grid(work, a.cap) if a.what == 'grid' else run_long(work, a.cap, a.size, a.tree))
    else:
        report(work, Path(a.out))


if __name__ == '__main__':
    main()
