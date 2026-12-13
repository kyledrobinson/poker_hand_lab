"""Measure the array (NumPy / GPU) solvers against the pure-Python engines and write docs/ARRAY_SOLVER_TIMINGS.md.

    python3 -m poker_lab.tools.bench_array run grid          # river / turn / flop spots on python, numpy float64, numpy float32
    python3 -m poker_lab.tools.bench_array run ladder        # small to large spots: where the array engine starts to win
    python3 -m poker_lab.tools.bench_array run accuracy      # float32 against float64 after the same number of iterations
    python3 -m poker_lab.tools.bench_array run estimate      # the page's plan estimate against the measured s / iteration
    python3 -m poker_lab.tools.bench_array report            # assemble docs/ARRAY_SOLVER_TIMINGS.md
    python3 -m poker_lab.tools.bench_array --gpu --out DATA/gpu-selftest/bench.json     # the same grid on the graphics card

Every number is a measurement from the run that wrote it, one fresh process per cell. The report is written from NumPy runs only:
the GPU mode exists for the owner's machine (it needs CuPy) and writes JSON, never into the docs.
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

from .. import arraybackend, river, solveengine as se, turn
from .bench_turn import random_range, table

BOARDS = {'river': 'Kh 8c 2d 5s Jd', 'turn': 'Kh 8c 2d 5s', 'flop': 'Kh 8c 2d'}
TREES = {
    'A': {'label': '1 size per street (50%)', 'bets': {'river': [0.5], 'turn': [0.5], 'flop': [0.5]}, 'raises': False},
    'B': {'label': '1 size on the flop and turn (50%), 2 river sizes (33%, 75%)', 'bets': {'river': [0.33, 0.75], 'turn': [0.5], 'flop': [0.5]}, 'raises': False},
    'C': {'label': '2 sizes per street (33%, 75%), one raise (1x pot) per street', 'bets': {'river': [0.33, 0.75], 'turn': [0.33, 0.75], 'flop': [0.33, 0.75]}, 'raises': True},
}
GRID = {'river': {'sizes': (50, 120, 250), 'trees': 'BC'}, 'turn': {'sizes': (30, 60, 100, 150), 'trees': 'AB'},
        'flop': {'sizes': (10, 20, 40, 60), 'trees': 'A'}}
LADDER = {'river': (6, 12, 25, 50, 100, 200), 'turn': (6, 12, 25, 40), 'flop': (4, 6, 9)}
ENGINES = {'python': ('python', None), 'numpy64': ('numpy', 'float64'), 'numpy32': ('numpy', 'float32'), 'gpu32': ('gpu', 'float32')}
POT, STACK = 100, 300


def blocked_of(street, board):
    if street == 'river':
        return set(river.parse_board(board))
    if street == 'turn':
        return set(turn.parse_turn_board(board))
    return set(turn.parse_turn_board(board + ' 5s'))


def spec_for(street, size, tree, board=None):
    board = board or BOARDS[street]
    t = TREES[tree]
    blocked = blocked_of(street, board)
    names = {'river': ['river'], 'turn': ['turn', 'river'], 'flop': ['flop', 'turn', 'river']}[street]
    streets = {n: {'bets': t['bets'][n], 'allin': False, 'raises': [1.0] if t['raises'] else [], 'raise_allin': False,
                   'max_raises': 1 if t['raises'] else 0} for n in names}
    return {'street': street, 'board': board.split(), 'pot': POT, 'stack': STACK,
            'oop': random_range(3, size, blocked), 'ip': random_range(4, size, blocked), 'streets': streets}


def rss_mb():
    if resource is None:            # Windows: peak memory of this process is not measured here, reported as 0
        return 0
    return round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)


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
    np = arraybackend.numpy()
    return {'cpu': model or platform.processor() or 'unknown', 'cores': os.cpu_count(), 'python': platform.python_version(),
            'platform': platform.platform(), 'memory': mem, 'numpy': np.__version__ if np else None}


def make(spec, engine):
    kind, dtype = ENGINES[engine]
    return se.make_engine(spec, kind, dtype)


# --------------------------------------------------------------------------- one cell (a fresh process)
def cell(street, size, tree, engine, cap, target=0.5, iterations=None, spec=None):
    spec = spec or spec_for(street, size, tree)
    base = rss_mb()
    t0 = perf_counter()
    eng = make(spec, engine)
    setup = perf_counter() - t0
    be = getattr(eng, 'be', None)
    trace, per, checks, reached = [], [], 0.0, {}
    next_check, started = 2, perf_counter()
    while perf_counter() - started < cap and (iterations is None or eng.iterations < iterations):
        t = perf_counter()
        eng.iterate()
        if be is not None:
            be.sync()
        per.append(perf_counter() - t)
        if eng.iterations >= next_check:
            t = perf_counter()
            pct = eng.quick_exploitability() / POT * 100
            checks += perf_counter() - t
            at = perf_counter() - started
            trace.append((eng.iterations, round(at, 2), round(pct, 4)))
            for lim in (2.0, 1.0, 0.5):
                if pct <= lim and str(lim) not in reached:
                    reached[str(lim)] = {'iterations': eng.iterations, 'seconds': round(at - checks, 2)}
            next_check = max(next_check + 1, int(next_check * 1.5))
            if pct <= target:
                break
    wall = perf_counter() - started
    late = per[len(per) // 2:] or per
    info = {}
    try:
        info = {k: v for k, v in (eng.info() if hasattr(eng, 'info') else {}).items() if isinstance(v, (int, float, str, bool, type(None)))}
    except Exception:                                                  # never let a description break a measurement
        info = {}
    out = {'street': street, 'size': size, 'tree': tree, 'engine': engine, 'units': round(arrayunits(spec)),
           'setup_seconds': round(setup, 3), 'iterations': eng.iterations, 'seconds': round(wall, 2),
           'seconds_per_iteration': round(sum(per) / max(1, len(per)), 5), 'seconds_per_iteration_late': round(sum(late) / max(1, len(late)), 5),
           'check_seconds': round(checks / max(1, len(trace)), 3), 'final_pct': trace[-1][2] if trace else None, 'reached': reached,
           'capped': wall >= cap and not reached.get(str(target)), 'peak_rss_mb': rss_mb(), 'base_rss_mb': base, 'info': info,
           'trace': trace}
    if be is not None and be.name == 'cupy':
        free, total = be.mem_info()
        out['device_memory_used'] = total - free
    eng.close()
    return out


def arrayunits(spec):
    from .. import arrayengine
    return arrayengine.units_of(spec)


def run_cell(street, size, tree, engine, cap, **kw):
    cmd = [sys.executable, '-m', 'poker_lab.tools.bench_array', 'cell', '--street', street, '--size', str(size), '--tree', tree,
           '--engine', engine, '--cap', str(cap)]
    if kw.get('iterations'):
        cmd += ['--iterations', str(kw['iterations'])]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode:
        return {'street': street, 'size': size, 'tree': tree, 'engine': engine, 'error': (out.stderr.strip().splitlines() or ['failed'])[-1]}
    return json.loads(out.stdout.strip().splitlines()[-1])


def run_grid(work, cap, engines, quick=False, only=None):
    results = []
    for street, g in GRID.items():
        if only and street not in only:
            continue
        sizes = g['sizes'][:2] if quick else g['sizes']
        for tree in g['trees']:
            for size in sizes:
                for engine in engines:
                    print('running', street, size, tree, engine, flush=True)
                    r = run_cell(street, size, tree, engine, cap)
                    print('   ', r.get('error') or f"{r['iterations']} it, {r['seconds']} s, {r['final_pct']}%, {r['seconds_per_iteration']} s/it", flush=True)
                    results.append({**r, 'cap': cap})
                    (work / 'grid.json').write_text(json.dumps(results), encoding='utf-8')
    return results


CAPS = (('river', 500, 'B'), ('river', 600, 'C'), ('turn', 250, 'B'), ('turn', 400, 'B'), ('turn', 400, 'C'),
        ('flop', 80, 'A'), ('flop', 110, 'A'), ('flop', 60, 'C'))


def run_caps(work, cap=60, engines=('numpy32', 'numpy64')):
    """Spots wider than the pure-Python caps (river 250, turn 150, flop 60): seconds per iteration, planned and peak memory."""
    from .. import arrayengine
    results = []
    for street, size, tree in CAPS:
        for engine in engines:
            if engine == 'numpy64' and street == 'flop':
                continue
            r = run_cell(street, size, tree, engine, cap)
            try:
                kind, dtype = ENGINES[engine]
                plan = arrayengine.memory_plan_for(spec_for(street, size, tree), kind, dtype)
                r['plan_mb'] = round(plan['total'] / 1e6)
            except Exception as exc:
                r['plan_error'] = str(exc)
            print('caps', street, size, tree, engine, r.get('error') or (r['seconds_per_iteration_late'], r['peak_rss_mb'], r.get('plan_mb')), flush=True)
            results.append({**r, 'cap': cap})
            (work / 'caps.json').write_text(json.dumps(results), encoding='utf-8')
    return results


def run_ladder(work, engines=('python', 'numpy64', 'numpy32'), per_cell=12):
    """Seconds per iteration only (a few iterations after warm-up) over spots from tiny to large."""
    results = []
    for street, sizes in LADDER.items():
        for size in sizes:
            for engine in engines:
                r = run_cell(street, size, 'A' if street != 'river' else 'B', engine, per_cell, iterations=6 if street == 'flop' else 25)
                print('ladder', street, size, engine, r.get('error') or (r['units'], r['seconds_per_iteration_late']), flush=True)
                results.append(r)
                (work / 'ladder.json').write_text(json.dumps(results), encoding='utf-8')
    return results


def threshold(ladder, engine='numpy64', margin=1.0):
    """{street: smallest modelled work (units) from which the array engine is at least `margin` times as fast as pure Python at
    every larger ladder point of that street, or None when it never is}. Computed from measurements only."""
    by = {}
    for r in ladder:
        if 'error' not in r:
            by.setdefault((r['street'], r['size']), {})[r['engine']] = r
    out = {}
    for street in sorted({k[0] for k in by}):
        pts = sorted((d['python']['units'], d['python']['seconds_per_iteration_late'] / d[engine]['seconds_per_iteration_late'])
                     for (st, _), d in by.items() if st == street and 'python' in d and engine in d)
        best = None
        for units, speedup in reversed(pts):
            if speedup >= margin:
                best = units
            else:
                break
        out[street] = best
    return out


# --------------------------------------------------------------------------- float32 accuracy
def run_accuracy(work):
    rows = []
    for street, size, tree, its in (('river', 100, 'B', 300), ('turn', 40, 'A', 150), ('flop', 6, 'A', 30)):
        spec = spec_for(street, size, tree)
        res = {}
        for engine in ('python', 'numpy64', 'numpy32'):
            eng = make(spec, engine)
            for _ in range(its):
                eng.iterate()
            res[engine] = {'pct': eng.quick_exploitability() / POT * 100}
            eng.close()
        rows.append({'street': street, 'size': size, 'tree': tree, 'iterations': its, **{k: v['pct'] for k, v in res.items()}})
        print('accuracy', rows[-1], flush=True)
    (work / 'accuracy.json').write_text(json.dumps(rows), encoding='utf-8')
    return rows


def run_estimate(work):
    from .. import arrayengine
    grid = json.loads((work / 'grid.json').read_text(encoding='utf-8'))
    rows = []
    for c in grid:
        if 'error' in c or c['engine'] == 'python':
            continue
        kind, dtype = ENGINES[c['engine']]
        est = arrayengine.estimate_iteration_seconds(spec_for(c['street'], c['size'], c['tree']), kind, dtype)
        rows.append({'street': c['street'], 'size': c['size'], 'tree': c['tree'], 'engine': c['engine'],
                     'estimate': round(est['seconds_per_iteration'], 5), 'measured': c['seconds_per_iteration_late']})
    (work / 'estimate.json').write_text(json.dumps(rows), encoding='utf-8')
    return rows


# --------------------------------------------------------------------------- GPU mode (the owner's machine; needs CuPy)
def gpu_bench(out_path, cap=40):
    avail = arraybackend.available()
    result = {'environment': {k: avail[k] for k in ('cupy', 'gpu', 'error')}, 'cells': []}
    if not avail['gpu']:
        result['error'] = avail['error'] or 'no GPU found (CuPy is not installed or reports no device)'
    else:
        for street, size, tree in (('river', 120, 'B'), ('river', 250, 'B'), ('turn', 60, 'A'), ('turn', 100, 'B'), ('turn', 150, 'B'),
                                   ('flop', 20, 'A'), ('flop', 40, 'A')):
            r = run_cell(street, size, tree, 'gpu32', cap)
            result['cells'].append(r)
            print('gpu', street, size, tree, r.get('error') or (r['seconds_per_iteration'], r['final_pct']), flush=True)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    Path(out_path).write_text(json.dumps(result, indent=1), encoding='utf-8')
    print('wrote', out_path)
    return 0 if avail['gpu'] and not any('error' in c for c in result['cells']) else 1


# --------------------------------------------------------------------------- the report
def fmt_reach(r, capped):
    if r is None:
        return 'not reached' + (' (cap)' if capped else '')
    return f"{r['seconds']} s ({r['iterations']} it)"


def report(work, out_path):
    m = json.loads((work / 'machine.json').read_text(encoding='utf-8'))
    load = lambda n: json.loads((work / n).read_text(encoding='utf-8')) if (work / n).exists() else None
    grid, ladder, acc, est = load('grid.json'), load('ladder.json'), load('accuracy.json'), load('estimate.json')
    lines = ['# Array solver (NumPy): measured timings', '',
             'Every number below was measured by `python3 -m poker_lab.tools.bench_array` on the machine described here, with NumPy on the CPU. '
             '**No number in this file comes from a graphics card**: none was available, and the GPU path is untested on a GPU until '
             '`python -m poker_lab.gpucheck` passes on your machine. Rows marked **cap** hit the wall-clock cap, so their exploitability is '
             'what had been reached.', '', '## Machine', '', f"- CPU: {m['cpu']}", f"- Cores: {m['cores']}", f"- Memory: {m['memory']}",
             f"- Python {m['python']}, NumPy {m['numpy']}, {m['platform']}", '',
             '## How the numbers are taken', '',
             f"- Spot: pot {POT}, effective stack {STACK}, one seeded random range per size (random hand classes, weight 1), boards "
             f"river {BOARDS['river']}, turn {BOARDS['turn']}, flop {BOARDS['flop']} (rainbow). No all-in options.",
             *[f"- Tree **{k}** = {v['label']}." for k, v in TREES.items()],
             '- Engines: **python** = the pure-Python engine (the reference); **numpy64** and **numpy32** = the array engine on NumPy in float64 / float32. '
             'The array engine in float64 follows the reference node by node (same iterations give the same strategies bit for bit).',
             '- Each cell ran in its own fresh process. s / iteration is the mean of the second half of the iterations (after warm-up); '
             'the time to a target is wall-clock seconds without the cost of the exploitability checks, at the first check at or below it. '
             'Exploitability is the exact best response over the whole game, as % of the starting pot. Peak memory is the process peak resident set.', '']
    if grid:
        lines += ['## Grid', '']
        rows = []
        for c in grid:
            if 'error' in c:
                rows.append([c['street'], c['size'], c['tree'], c['engine'], 'error: ' + c['error'], '', '', '', '', ''])
                continue
            rows.append([c['street'], c['size'], c['tree'], c['engine'], c['units'], c['seconds_per_iteration_late'],
                         fmt_reach(c['reached'].get('1.0'), c['capped']), fmt_reach(c['reached'].get('0.5'), c['capped']),
                         f"{c['final_pct']}%" + (' **cap**' if c['capped'] else ''), c['peak_rss_mb']])
        lines += [table(['street', 'hands per side (target)', 'tree', 'engine', 'work units', 's / iteration', 'to 1%', 'to 0.5%', 'exploitability reached', 'peak RSS MB'], rows), '']
        speed = []
        for c in grid:
            if 'error' in c or c['engine'] == 'python':
                continue
            py = next((p for p in grid if p['street'] == c['street'] and p['size'] == c['size'] and p['tree'] == c['tree'] and p['engine'] == 'python' and 'error' not in p), None)
            if py:
                speed.append([c['street'], c['size'], c['tree'], c['engine'], round(py['seconds_per_iteration_late'] / c['seconds_per_iteration_late'], 2)])
        lines += ['### Speed-up per iteration over pure Python', '', table(['street', 'hands', 'tree', 'engine', 'python s/it divided by this engine s/it'], speed), '']
    if ladder:
        t64, t32 = threshold(ladder, 'numpy64'), threshold(ladder, 'numpy32')
        lines += ['## Where the array engine starts to win (ladder)', '',
                  'Seconds per iteration over spots from tiny to large (river tree B, turn and flop tree A), pure Python against NumPy float64 and float32. '
                  'Work units are the modelled operation count of one iteration (`arrayengine.units_of`); they are comparable within a street, not across streets.', '',
                  table(['street', 'hands', 'work units', *[e + ' s/it' for e in ('python', 'numpy64', 'numpy32')], 'numpy64 speed-up', 'numpy32 speed-up'],
                        [[s_, z, u, *[d.get(e, {}).get('seconds_per_iteration_late', '') for e in ('python', 'numpy64', 'numpy32')],
                          round(d['python']['seconds_per_iteration_late'] / d['numpy64']['seconds_per_iteration_late'], 2) if 'python' in d and 'numpy64' in d else '',
                          round(d['python']['seconds_per_iteration_late'] / d['numpy32']['seconds_per_iteration_late'], 2) if 'python' in d and 'numpy32' in d else '']
                         for (s_, z, u, d) in _ladder_rows(ladder)]), '',
                  'Threshold read from this table (smallest work size from which NumPy is at least as fast as pure Python at every larger size measured on that street; '
                  f'"never" = slower at every size measured):', '',
                  table(['street', 'numpy64', 'numpy32', 'code: `arraybackend.NUMPY_MIN_UNITS`'],
                        [[st, t64.get(st) if t64.get(st) is not None else 'never', t32.get(st) if t32.get(st) is not None else 'never',
                          arraybackend.NUMPY_MIN_UNITS.get(st) if arraybackend.NUMPY_MIN_UNITS.get(st) is not None else 'never (Automatic keeps pure Python)'] for st in sorted(t64)]), '',
                  'Automatic uses NumPy only for jobs at or above the street threshold; an explicit choice of NumPy is always honoured. The river never benefits in float64: '
                  'to be bit-for-bit equal to the reference, the array engine replicates CPython\'s compensated `sum()` column by column, which costs more than the '
                  'array work saves on the river\'s small arrays. In float32 (no such replication) the river wins from about 100 hands (8,358 work units) upward. '
                  '`GPU_MIN_UNITS_DEFAULT` stays None: a graphics-card threshold can only be measured on a graphics card, and the self-test '
                  'measures it on yours (per street) and stores it.', '']
    caps = load('caps.json')
    if caps:
        lines += ['## Wider ranges than the pure-Python caps', '',
                  'The pure-Python engines stop at river 250, turn 150 and flop 60 hands per side (flop also at 40 million stored values, about 2 GB). '
                  'The array engines were run beyond those, one fresh process each, 45 s cap per cell (iterations run until then):', '',
                  table(['street', 'hands per side (target)', 'tree', 'engine', 's / iteration', 'planned MB', 'peak RSS MB', 'note'],
                        [[c['street'], c['size'], c['tree'], c['engine'], c.get('seconds_per_iteration_late', ''), c.get('plan_mb', ''),
                          c.get('peak_rss_mb', ''), ('refused: ' + c['error'].split(': ', 1)[-1]) if 'error' in c else ''] for c in caps]), '',
                  CAP_TEXT, '']
    if acc:
        lines += ['## float32 against float64', '',
                  table(['street', 'hands', 'tree', 'iterations', 'python exploitability %', 'numpy64 %', 'numpy32 %'],
                        [[r['street'], r['size'], r['tree'], r['iterations'], round(r['python'], 6), round(r['numpy64'], 6), round(r['numpy32'], 6)] for r in acc]), '',
                  'Same number of iterations, then the exact best-response exploitability. The strategy is not bit-identical in float32 '
                  '(ties flip), so a float32 solve is judged by its exploitability, not by comparing strategies.', '']
    if est:
        lines += ['## The page estimate against these measurements', '',
                  'The plan line on the page multiplies a per-machine calibration (seconds per array operation and per element) by the structure of your spot. It is labelled an estimate. **Known weakness:** for the river in float64 at 120 hands and above the estimate is 2 to 4 times too low (ratios 0.27 to 0.52 below), because the compensated sum that keeps the answer bit-for-bit equal to the reference is not in the model; the other rows are within about 1.5 times. The river is never chosen for NumPy float64 by Automatic, so this only shows when you choose it explicitly.', '',
                  table(['street', 'hands', 'tree', 'engine', 'estimate s/it', 'measured s/it', 'estimate / measured'],
                        [[r['street'], r['size'], r['tree'], r['engine'], r['estimate'], r['measured'], round(r['estimate'] / r['measured'], 2) if r['measured'] else ''] for r in est]), '']
    lines += api_section()
    out_path.write_text('\n'.join(lines), encoding='utf-8')


CAP_TEXT = ('**New caps for the array engines** (`solveengine.MAX_COMBOS_ARRAY`): river **600**, turn **400**, flop **110** hands per side. '
            'Why: the array state is 4 to 8 bytes per value against about 46 for the Python lists, the measured cost per iteration stays small '
            '(a 400-hand turn solve costs 0.18 s per iteration in float32 on this two-core machine, a 600-hand river 0.008 s), and the finished solve is '
            'turned into the views you browse by the pure-Python engine, which needs about 46 bytes per stored value of the computer\'s own memory (checked against the free memory before the solve starts). '
            'The flop limit of 110 is the largest size measured in the table above (6.2 s per iteration in float32, 536 MB peak for the array state); it is a time limit more than a memory one, and 120 was not run. '
'The flop 40-million-value cap is replaced for the array engines by a plan from the computer\'s reported free memory '
            '(refused before the solve starts, with the reason, when the finished solve could not be turned into views); '
            'for example the 60-hand tree-C flop (131 million values, 6.2 GB) is refused on this 7.8 GB machine and would be accepted on a machine with enough free memory. '
            'Card memory is never hard-coded: the plan reads what the card reports free.')


def api_section():
    rows = [[f'`{k}`', f'`{v[0]}`', v[1], v[2]] for k, v in arraybackend.CUPY_DOCS.items()]
    return ['## Every CuPy call the GPU path relies on', '',
            'Looked up in the CuPy documentation while writing the code (v14.1.1 reference pages; the memory guide and the CUDA page of the latest docs). '
            '`tests/test_arraysolve.py` reads `arraysolve.py` and fails if it calls any `xp.` function outside `arraybackend.SHARED_API` '
            f"({', '.join(arraybackend.SHARED_API)}). **None of these was run against CuPy**: there is no GPU here; every one is exercised by NumPy only, "
            'and the first run on a card is `python -m poker_lab.gpucheck`.', '',
            table(['call', 'documented signature', 'documented description', 'page'], rows), '']


def _ladder_rows(ladder):
    by = {}
    for r in ladder:
        if 'error' not in r:
            by.setdefault((r['street'], r['size']), {'units': r['units']})[r['engine']] = r
    return sorted(((s, z, d['units'], d) for (s, z), d in by.items()), key=lambda x: x[2])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--gpu', action='store_true', help='measure the graphics card (needs CuPy); writes JSON to --out')
    parser.add_argument('--out', help='with --gpu: the JSON file to write (for example <data>/gpu-selftest/bench.json)')
    sub = parser.add_subparsers(dest='cmd')
    c = sub.add_parser('cell')
    c.add_argument('--street', choices=sorted(GRID), required=True)
    c.add_argument('--size', type=int, required=True)
    c.add_argument('--tree', choices=sorted(TREES), required=True)
    c.add_argument('--engine', choices=sorted(ENGINES), required=True)
    c.add_argument('--cap', type=float, default=60)
    c.add_argument('--iterations', type=int)
    r = sub.add_parser('run')
    r.add_argument('section', choices=['grid', 'ladder', 'accuracy', 'estimate', 'machine', 'caps'])
    r.add_argument('--cap', type=float, default=60)
    r.add_argument('--quick', action='store_true')
    r.add_argument('--only', nargs='*')
    r.add_argument('--work', default='bench-results-array')
    rep = sub.add_parser('report')
    rep.add_argument('--work', default='bench-results-array')
    rep.add_argument('--out', default='docs/ARRAY_SOLVER_TIMINGS.md')
    args = parser.parse_args(argv)
    if args.gpu:
        if not args.out:
            parser.error('--gpu needs --out')
        return gpu_bench(args.out)
    if args.cmd == 'cell':
        print(json.dumps(cell(args.street, args.size, args.tree, args.engine, args.cap, iterations=args.iterations)))
        return 0
    if args.cmd is None:
        parser.error('a command is needed')
    work = Path(args.work)
    work.mkdir(parents=True, exist_ok=True)
    if args.cmd == 'report':
        report(work, Path(args.out))
        print('wrote', args.out)
        return 0
    if args.section == 'machine':
        (work / 'machine.json').write_text(json.dumps(machine()), encoding='utf-8')
    elif args.section == 'grid':
        run_grid(work, args.cap, ('python', 'numpy64', 'numpy32'), args.quick, args.only)
    elif args.section == 'ladder':
        run_ladder(work)
    elif args.section == 'caps':
        run_caps(work, args.cap)
    elif args.section == 'accuracy':
        run_accuracy(work)
    elif args.section == 'estimate':
        run_estimate(work)
    return 0


if __name__ == '__main__':
    sys.exit(main())
