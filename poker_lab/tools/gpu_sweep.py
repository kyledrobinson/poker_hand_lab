"""Time the graphics card against NumPy on this computer across river, turn and flop spots from small to the largest the site allows.

    python -m poker_lab.tools.gpu_sweep                  # the full sweep (about 20 to 40 minutes)
    python -m poker_lab.tools.gpu_sweep --quick          # the smaller half of each street (a few minutes)

One fresh process per cell (so a crash or an out-of-memory in one cell cannot spoil the rest), each cell stopped after --cap seconds.
Writes <out>/sweep.json after every cell and <out>/sweep.txt at the end. Every number is a measurement from this run on this machine;
nothing here is an estimate, and it says nothing about other computers. It downloads nothing and changes no setting.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import subprocess

from .bench_array import run_cell, TREES

# street -> (tree, sizes): hands per player. The last size of each street is the array engine's cap.
PLAN = {'river': [('B', (50, 120, 250, 400, 600)), ('C', (120, 250))],
        'turn': [('A', (30, 60, 100, 200, 400)), ('B', (60, 100))],
        'flop': [('A', (10, 20, 40, 60, 80, 100))]}
ENGINES = ('numpy32', 'gpu32')
# Sizes ABOVE what the site offers today, to find out what this card can actually take. These cells lift the site's size limit inside
# the benchmark process only (nothing on the site changes) and are how a bigger limit for the card would be justified.
BEYOND = {'flop': [('A', (100, 150, 200, 300), ('numpy32', 'gpu32')), ('A', (400, 600), ('gpu32',)), ('C', (60, 100, 200), ('gpu32',))],
          'turn': [('A', (600, 800), ('numpy32', 'gpu32')), ('C', (200, 400), ('numpy32', 'gpu32'))]}


def lifted_cell(street, size, tree, engine, cap):
    """One cell in a fresh process with the size limits lifted (see BEYOND)."""
    cmd = [sys.executable, '-m', 'poker_lab.tools.gpu_sweep', '--cell', street, str(size), tree, engine, str(cap)]
    out = subprocess.run(cmd, capture_output=True, text=True)
    if out.returncode:
        return {'street': street, 'size': size, 'tree': tree, 'engine': engine, 'error': (out.stderr.strip().splitlines() or ['failed'])[-1]}
    return json.loads(out.stdout.strip().splitlines()[-1])


def line(r):
    if r.get('error'):
        return f"{r['street']:5} {r['size']:4} hands  tree {r['tree']}  {r['engine']:8}  FAILED: {r['error']}"
    info = r.get('info') or {}
    memory = f"{info.get('planned_mb', 0)} MB planned" + (f", chunk {info['chunk']}" if info.get('chunk') else '')
    return (f"{r['street']:5} {r['size']:4} hands  tree {r['tree']}  {r['engine']:8}  {r['seconds_per_iteration']:.4f} s/iteration  "
            f"{r['iterations']:5} iterations in {r['seconds']:.1f} s  reached {r['final_pct']:.3f}% of the pot  setup {r['setup_seconds']:.1f} s  {memory}"
            + ('  (stopped at the time cap)' if r.get('capped') else ''))


def table(results, started, cap):
    out = ['Graphics card sweep', '===================', f'started {started}; each cell stopped after {cap:.0f} s', '',
           'Trees: ' + '; '.join(f"{k} = {v['label']}" for k, v in TREES.items()), '']
    out += [line(r) for r in results]
    if any(r.get('info', {}).get('device_total_mb') for r in results if r.get('engine') == 'gpu32'):
        g = next(r['info'] for r in results if r.get('engine') == 'gpu32' and r.get('info'))
        out += ['', f"Card memory: {g.get('device_total_mb')} MB total, {g.get('device_free_mb')} MB free when the first card cell started"]
    out += ['', 'Card against NumPy on the same spot (seconds per iteration; above 1x the card is faster)']
    by = {}
    for r in results:
        by.setdefault((r['street'], r['size'], r['tree']), {})[r['engine']] = r
    for (street, size, tree), cells in by.items():
        cpu, gpu = cells.get('numpy32'), cells.get('gpu32')
        if cpu and gpu and not cpu.get('error') and not gpu.get('error') and gpu['seconds_per_iteration'] > 0:
            out.append(f"  {street:5} {size:4} hands  tree {tree}:  {cpu['seconds_per_iteration'] / gpu['seconds_per_iteration']:.2f}x")
        else:
            why = (gpu or {}).get('error') or (cpu or {}).get('error') or 'not run'
            out.append(f"  {street:5} {size:4} hands  tree {tree}:  no comparison ({why})")
    out += ['', 'Only this run speaks for this computer. A cell that stopped at the time cap is still a fair seconds-per-iteration figure,',
            'but its "reached" figure is where it had got to, not where it would end.']
    return '\n'.join(out) + '\n'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--out', default='research-output/gpu-selftest')
    parser.add_argument('--cap', type=float, default=45, help='seconds a cell may run')
    parser.add_argument('--quick', action='store_true')
    parser.add_argument('--streets', nargs='*', choices=sorted(PLAN))
    parser.add_argument('--beyond', action='store_true', help='only the sizes above the site limit (writes sweep-big.*)')
    parser.add_argument('--cell', nargs=5, metavar=('STREET', 'SIZE', 'TREE', 'ENGINE', 'CAP'), help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.cell:
        from .. import solveengine
        from .bench_array import cell
        for limits in (solveengine.MAX_COMBOS_ARRAY, solveengine.MAX_COMBOS):
            for key in limits:
                limits[key] = 10 ** 6
        street, size, tree, engine, cap = args.cell
        print(json.dumps(cell(street, int(size), tree, engine, float(cap))))
        return 0
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    started = time.strftime('%Y-%m-%dT%H:%M:%S')
    if args.beyond:
        cells = [(street, tree, size, engines) for street in (args.streets or BEYOND) for tree, sizes, engines in BEYOND.get(street, ())
                 for size in (sizes[:1] if args.quick else sizes)]
    else:
        cells = [(street, tree, size, ENGINES) for street in (args.streets or PLAN) for tree, sizes in PLAN[street]
                 for size in (sizes[:max(2, len(sizes) // 2)] if args.quick else sizes)]
    name = 'sweep-big' if args.beyond else 'sweep'
    print(f'{sum(len(c[3]) for c in cells)} cells, up to {args.cap:.0f} s each plus setup. Results: {out.resolve()}', flush=True)
    results = []
    for street, tree, size, engines in cells:
        for engine in engines:
            r = lifted_cell(street, size, tree, engine, args.cap) if args.beyond else run_cell(street, size, tree, engine, args.cap)
            r.setdefault('street', street), r.setdefault('size', size), r.setdefault('tree', tree), r.setdefault('engine', engine)
            results.append(r)
            print(line(r), flush=True)
            (out / f'{name}.json').write_bytes(json.dumps({'started': started, 'cap': args.cap, 'results': results}, indent=1).encode('utf-8'))
    text = table(results, started, args.cap)
    (out / f'{name}.txt').write_bytes(text.encode('utf-8'))
    print('\n' + text, flush=True)
    return 0 if all(not r.get('error') for r in results) else 1


if __name__ == '__main__':
    sys.exit(main())
