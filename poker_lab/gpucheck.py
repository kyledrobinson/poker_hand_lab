"""GPU self-test and benchmark:  python -m poker_lab.gpucheck [--data-dir DIR] [--quick] [--no-bench]

Runs on the graphics card (CuPy) a fixed set of small river, turn and flop solves and compares each with the pure-Python
reference engine, lists every check as pass or fail with the largest difference found and the tolerance, times pure Python
against NumPy against the card on three sizes, and writes everything to <data>/gpu-selftest/:

    report.json   environment, every check (expected, actual max abs difference, tolerance, pass), benchmark, verdict
    report.txt    the same in words
    error.txt     only when something raised: the traceback plus the CuPy / NumPy / driver versions

and the record that switches the card on for "Automatic" to <data>/gpu-selftest.json (see arraybackend.selftest_status).
It never needs the web server. Exit status: 0 every check passed, 1 a check failed, 2 no usable card, 3 the check itself broke.

Untested on a GPU until this passes on your machine: nothing here claims the card works, only what was measured by this run.
"""
import argparse
import json
import os
import platform
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from time import perf_counter

from . import arraybackend, ranges, solveengine as se

REPORT_DIR = 'gpu-selftest'
FORMAT = 1

# Tolerances, in chips of a 100-chip pot (the same spots every run).
# The card adds numbers in a different order from the pure-Python engine, and CFR+ clamps regrets at zero, so a regret that is
# exactly 0 on the CPU and 1e-16 on the card changes a strategy completely (a tie flips): after the same iterations the two
# strategies can differ a lot while both are equally good. So correctness is judged by quantities a tie cannot move much:
#   exploitability and game values against the reference after the same number of iterations (a flipped tie moved them by at
#     most 0.014 chips, in float64 summed in a different order and in float32, on NumPy runs over these spots; the bounds below keep a
#     margin of 3.5 over that, and wrong arithmetic moves these numbers by tenths of a chip or more);
#   consistency: the card's own exploitability against the same number computed on the CPU from the strategy the card exports. These
#     use the identical strategy, so only arithmetic differs and the tolerance is tight (it catches a wrong showdown, chance
#     weight, card removal or best-response step, and a wrong export);
#   the toy game with a known equilibrium.
# float64 on NumPy follows the pure-Python engine bit for bit (tests/test_arraysolve.py asserts 1e-6 there); the card is held to the bounds above.
TOL = {'f64_expl': 0.05, 'f64_values': 0.05, 'f32_expl': 0.05, 'f32_values': 0.05, 'consistency_f64': 1e-6, 'consistency_f32': 1e-3,
       'analytic_bet_share': 0.02, 'analytic_defence': 0.015, 'determinism': 1e-3,
       'compact_expl': 0.05, 'compact_values': 0.05, 'consistency_compact': 1e-3}

GRID_NOTE = 'Pot 100, effective stack 300, no all-in; hands are random weight-1 classes (seeded) so the spots are the same every run.'


def _cfg(bets, raises=()):
    return {'bets': list(bets), 'allin': False, 'raises': list(raises), 'raise_allin': False, 'max_raises': 1 if raises else 0}


def spots(quick=False):
    """The fixed solves: name -> (spec, iterations for the float32 comparison)."""
    from .tools.bench_array import spec_for
    out = {
        'river': (spec_for('river', 40, 'B'), 60 if quick else 120),
        'turn': (spec_for('turn', 14, 'A'), 30 if quick else 60),
        'flop': (spec_for('flop', 3, 'A'), 3 if quick else 6),
    }
    # a raise tree on the turn exercises the sizes-by-node arrays the plain trees do not
    spec = spec_for('turn', 10, 'A')
    spec['streets']['turn'] = _cfg([0.5], [1.0])
    spec['streets']['river'] = _cfg([0.5])
    out['turn_raise'] = (spec, 20 if quick else 40)
    return out


def toy_spec():
    return se.normalize({'street': 'river', 'board': ['Kh', 'Kd', '2c', '5d', '9s'], 'pot': 100, 'stack': 1000,
                         'oop': {'KcKs': 1, **{k: 1 for k in ['QcJc', 'QdJd', 'QhJh', 'QsJs', 'QcJd', 'QdJc', 'QhJs', 'QsJh']}},
                         'ip': {'AA': 1}, 'streets': {'river': _cfg([1.0])}})


# --------------------------------------------------------------------------- helpers
def now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def versions(avail=None):
    avail = avail if avail is not None else arraybackend.available()
    gpu = avail.get('gpu') or {}
    return {'python': avail.get('python') or platform.python_version(), 'platform': platform.platform(), 'numpy': avail.get('numpy'),
            'cupy': avail.get('cupy'), 'name': gpu.get('name'), 'driver_version': gpu.get('driver_version'),
            'runtime_version': gpu.get('runtime_version'), 'compute_capability': gpu.get('compute_capability'),
            'memory_total': gpu.get('memory_total'), 'memory_free': gpu.get('memory_free'), 'devices': gpu.get('devices'),
            'error': avail.get('error')}


def max_diff(a, b, relative=False):
    """Largest absolute (or relative to max(1, |expected|)) difference of two numbers or equally shaped nested lists."""
    if isinstance(a, (list, tuple)):
        if not isinstance(b, (list, tuple)) or len(a) != len(b):
            return float('inf')
        return max([max_diff(x, y, relative) for x, y in zip(a, b)] or [0.0])
    try:
        d = abs(float(a) - float(b))
    except (TypeError, ValueError):
        return float('inf')
    if d != d:
        return float('inf')
    return d / max(1.0, abs(float(a))) if relative else d


def check(name, what, expected, actual, tolerance, relative=False, detail=''):
    diff = max_diff(expected, actual, relative)
    return {'name': name, 'what': what, 'expected': _short(expected), 'actual': _short(actual), 'max_abs_difference': diff,
            'tolerance': tolerance, 'relative': relative, 'passed': bool(diff <= tolerance), 'detail': detail}


def _short(v):
    if isinstance(v, (list, tuple)):
        flat = [x for row in v for x in (row if isinstance(row, (list, tuple)) else [row])]
        return {'count': len(flat), 'first': [round(float(x), 6) for x in flat[:4]]}
    return round(float(v), 8)


_REFERENCE = {}


def run_reference(spec, iterations):
    """The pure-Python result (kept for the life of the process: the reference never changes between the checks)."""
    key = (json.dumps(spec, sort_keys=True, default=str), iterations)
    if key not in _REFERENCE:
        _REFERENCE[key] = _run_reference(spec, iterations)
    return _REFERENCE[key]


def _run_reference(spec, iterations):
    eng = se.make_engine(spec, 'python')
    try:
        for _ in range(iterations):
            eng.iterate()
        out = eng.numbers()
        rows = [[float(x) for x in r] for r in eng.state_rows()]
        return {'expl': out['exploitability_chips'], 'values': out['values'], 'rows': rows}
    finally:
        eng.close()


def run_candidate(make, spec, dtype, iterations):
    eng = make(spec, dtype)
    try:
        for _ in range(iterations):
            eng.iterate()
        out = eng.numbers()
        rows = [[float(x) for x in r] for r in eng.state_rows()]
        info = eng.info() if hasattr(eng, 'info') else {}
        return {'expl': out['exploitability_chips'], 'values': out['values'], 'rows': rows, 'info': info, 'iterations': eng.iterations}
    finally:
        eng.close()


# --------------------------------------------------------------------------- the checks
def host_numbers(spec, rows, iterations):
    """Exploitability and values computed on the CPU, in float64, from the strategy state a device engine exported."""
    eng = se.make_engine(spec, 'python')
    try:
        eng.set_state_rows([list(r) for r in rows], iterations)
        out = eng.numbers()
        return out['exploitability_chips'], out['values']
    finally:
        eng.close()


def correctness(make, quick=False, log=lambda s: None, only=None):
    checks = []
    for name, (spec, iters) in spots(quick).items():
        if only and name not in only:
            continue
        spec = se.normalize(spec)
        log(f'check {name}: pure-Python reference, {iters} iterations')
        ref = run_reference(spec, iters)
        for dtype, tag in (('float64', 'f64'), ('float32', 'f32')):
            log(f'check {name}: {dtype} on the card')
            c = run_candidate(make, spec, dtype, iters)
            checks.append(check(f'{name}_{dtype}_exploitability', f'{name}: {dtype} exploitability after {iters} iterations (chips) against the pure-Python engine',
                                ref['expl'], c['expl'], TOL[tag + '_expl']))
            checks.append(check(f'{name}_{dtype}_values', f'{name}: {dtype} game values after {iters} iterations (chips) against the pure-Python engine',
                                ref['values'], c['values'], TOL[tag + '_values']))
            h_expl, h_values = host_numbers(spec, c['rows'], c['iterations'])
            checks.append(check(f'{name}_{dtype}_consistency', f"{name}: {dtype} the card's exploitability and values equal the CPU's for the strategy the card exports",
                                [h_expl] + h_values, [c['expl']] + c['values'], TOL['consistency_' + tag]))
            if tag == 'f32':
                last = c
        checks += compact_checks(make, name, spec, iters, ref, log)
        if name == 'turn':
            again = run_candidate(make, spec, 'float32', iters)
            checks.append(check('determinism_float32', 'turn: the same float32 solve twice gives the same exploitability and values',
                                [last['expl']] + last['values'], [again['expl']] + again['values'], TOL['determinism']))
            free, planned = last['info'].get('device_free_mb'), last['info'].get('planned_mb')
            if free is not None and planned is not None:
                checks.append({'name': 'memory_plan', 'what': 'turn: the memory the plan asked for fits in the device memory reported free (MB)',
                               'expected': free, 'actual': planned, 'max_abs_difference': max(0, planned - free), 'tolerance': 0,
                               'relative': False, 'passed': planned <= free, 'detail': ''})
    if not only or 'toy' in only:
        checks += analytic(make, log)
    return checks


def compact_checks(make, name, spec, iters, ref, log=lambda s: None):
    """The optional compact 16-bit state (regrets and strategy sums kept as 16-bit integers with a scale per row, float32 arithmetic) on the
    card, held to the same bounds as float32 against the pure-Python engine. These checks never decide whether the card is switched on:
    only the compact mode depends on them. Untested on a card until this runs on one."""
    log(f'check {name}: compact 16-bit state on the card')
    try:
        c = run_candidate(make, spec, 'compact', iters)
    except (ValueError, arraybackend.BackendUnavailable) as exc:
        return [{'name': f'{name}_compact_build', 'what': f'{name}: the compact 16-bit state can be built on the card', 'expected': 'built', 'actual': str(exc)[:200],
                 'max_abs_difference': float('inf'), 'tolerance': 0, 'relative': False, 'passed': False, 'detail': 'optional', 'optional': True}]
    out = [check(f'{name}_compact_exploitability', f'{name}: compact 16-bit exploitability after {iters} iterations (chips) against the pure-Python engine',
                 ref['expl'], c['expl'], TOL['compact_expl'], detail='optional'),
           check(f'{name}_compact_values', f'{name}: compact 16-bit game values after {iters} iterations (chips) against the pure-Python engine',
                 ref['values'], c['values'], TOL['compact_values'], detail='optional')]
    h_expl, h_values = host_numbers(spec, c['rows'], c['iterations'])
    out.append(check(f'{name}_compact_consistency', f"{name}: compact 16-bit: the card's exploitability and values equal the CPU's for the strategy it exports",
                     [h_expl] + h_values, [c['expl']] + c['values'], TOL['consistency_compact'], detail='optional'))
    for item in out:
        item['optional'] = True
    return out


def analytic(make, log=lambda s: None):
    """The toy game with a known equilibrium (nuts and air against bluff-catchers), solved on the device."""
    log('check analytic toy game')
    spec = toy_spec()
    eng = make(spec, 'float64')
    try:
        while eng.iterations < 6000:
            eng.iterate()
            if eng.iterations % 100 == 0 and eng.quick_exploitability() <= 0.05:
                break
        eng.finalize('target', 0.0)
        nodes = eng.view([])['entry']
        names = eng.header()['hands'][0]
        bet = [i for i, a in enumerate(nodes['actions']) if a['type'] == 'bet'][0]
        nuts = names.index('KsKc')
        value = nodes['strategy'][nuts][bet]
        bluffs = sum(s[bet] for i, s in enumerate(nodes['strategy']) if i != nuts)
        facing = eng.view([{'a': bet}])['entry']
        call = [i for i, a in enumerate(facing['actions']) if a['type'] == 'call'][0]
        pot, size = 100, 100
        out = [check('toy_bluff_share', 'toy: bluffs / (bluffs + value bets) = bet / (pot + 2 bet)', size / (pot + 2 * size),
                     bluffs / (bluffs + value), TOL['analytic_bet_share'], detail=f'{eng.iterations} iterations'),
               check('toy_defence', 'toy: the bluff-catcher calls pot / (pot + bet) of the time', pot / (pot + size), facing['freq'][call],
                     TOL['analytic_defence'])]
        out.append(check('toy_value_bet', 'toy: the nuts bet (share, expected at least 0.98)', 1.0, min(1.0, value), 0.02))
        return out
    finally:
        eng.close()


# --------------------------------------------------------------------------- the benchmark
def bench_spots(quick=False):
    """Three sizes, one per street (pure Python is slow on the flop, so that one is small)."""
    from .tools.bench_array import spec_for
    spots_ = [('river', 'river 250 hands', spec_for('river', 250, 'B')), ('turn', 'turn 100 hands', spec_for('turn', 100, 'B')),
              ('flop', 'flop 20 hands', spec_for('flop', 20, 'A'))]
    return spots_[:2] if quick else spots_


def seconds_per_iteration(make_engine, iterations, sync=None):
    eng = make_engine()
    try:
        eng.iterate()                                    # warm-up: kernel compilation, memory pool
        if sync:
            sync()
        t0 = perf_counter()
        for _ in range(iterations):
            eng.iterate()
        if sync:
            sync()
        return (perf_counter() - t0) / iterations
    finally:
        eng.close()


def benchmark(make, quick=False, log=lambda s: None, cpu_make=None):
    from . import arrayengine
    cpu_make = cpu_make or (lambda spec, dtype: se.make_engine(spec, 'numpy', dtype))
    rows = []
    for street, name, spec in bench_spots(quick):
        spec = se.normalize(spec)
        log(f'benchmark {name}')
        row = {'name': name, 'street': street, 'units': round(arrayengine.units_of(spec))}
        row['python'] = seconds_per_iteration(lambda: se.make_engine(spec, 'python'), 3)
        if arraybackend.numpy() is not None:
            row['numpy_float64'] = seconds_per_iteration(lambda: cpu_make(spec, 'float64'), 5)
        row['gpu_float32'] = seconds_per_iteration(lambda: make(spec, 'float32'), 10)
        if row.get('numpy_float64'):
            row['gpu_vs_numpy'] = row['numpy_float64'] / row['gpu_float32']
        row['gpu_vs_python'] = row['python'] / row['gpu_float32']
        rows.append(row)
    return rows


def threshold_from(rows, margin=1.2):
    """({street: units or None}, note). The card is chosen by Automatic for a street only at the benchmarked size or larger, and
    only where it beat NumPy by `margin` there; None = it did not (explicit GPU choice still works). Streets not benchmarked
    are absent (Automatic then uses NumPy for them)."""
    table, notes = {}, []
    for r in rows:
        if r.get('gpu_vs_numpy') is None:
            continue
        won = r['gpu_vs_numpy'] >= margin
        table[r['street']] = r['units'] if won else None
        notes.append(f"{r['street']}: the card was {r['gpu_vs_numpy']:.2f}x NumPy at {r['units']} work units, " +
                     ('so Automatic uses it from that size up.' if won else 'not enough faster, so Automatic keeps NumPy there.'))
    if not table:
        return None, 'NumPy was not available to compare with; Automatic will use the card for every size.'
    return table, ' '.join(notes)


# --------------------------------------------------------------------------- report
def verdict_of(checks, avail):
    failed = [c for c in checks if not c['passed'] and not c.get('optional')]      # the optional compact-mode checks do not decide the verdict
    if failed:
        worst = failed[0]
        more = f' (and {len(failed) - 1} more)' if len(failed) > 1 else ''
        return False, f"{worst['name']} differs by {worst['max_abs_difference']:.3g} (tolerance {worst['tolerance']:g}){more}"
    return True, 'every check passed'


def render_text(report):
    env, v = report['environment'], report['verdict']
    lines = ['GPU self-test report', '=' * 20, f"started {report['started']}  finished {report.get('finished')}  ({report.get('seconds', 0):.0f} s)", '',
             'Environment', f"  Python {env['python']} on {env['platform']}", f"  NumPy {env['numpy']}   CuPy {env['cupy']}",
             f"  Card: {env['name']}   compute capability {env['compute_capability']}   devices {env['devices']}",
             f"  Driver {env['driver_version']}   CUDA runtime {env['runtime_version']}",
             f"  Memory: {_mb(env['memory_total'])} total, {_mb(env['memory_free'])} free"]
    if env.get('error'):
        lines.append(f"  Problem: {env['error']}")
    lines += ['', 'Checks (the card against the pure-Python engine; max difference must not exceed the tolerance)']
    for c in report['checks']:
        lines.append(f"  [{'PASS' if c['passed'] else 'FAIL'}] {c['what']}: difference {c['max_abs_difference']:.3g}, tolerance {c['tolerance']:g}"
                     + (' (relative)' if c['relative'] else '') + (f" ({c['detail']})" if c['detail'] else ''))
    if not report['checks']:
        lines.append('  (not run)')
    optional = [c for c in report['checks'] if c.get('optional')]
    if optional:
        lines.append(f"  Compact 16-bit mode (optional, does not affect the verdict): {'all' if all(c['passed'] for c in optional) else 'NOT all'} "
                     f"of its {len(optional)} checks passed. It is untested on a card until this run says so.")
    if report.get('benchmark'):
        lines += ['', 'Benchmark (seconds per iteration, lower is better)']
        for r in report['benchmark']:
            lines.append(f"  {r['name']} ({r['units']} work units): pure Python {r['python']:.4f}, NumPy float64 {r.get('numpy_float64', float('nan')):.4f}, "
                         f"card float32 {r['gpu_float32']:.4f}  ->  card is {r['gpu_vs_python']:.1f}x pure Python"
                         + (f", {r['gpu_vs_numpy']:.2f}x NumPy" if r.get('gpu_vs_numpy') else ''))
        lines.append('  ' + report['threshold_note'])
    lines += ['', 'Verdict', f"  {'PASSED' if v['passed'] else 'FAILED'}: {v['reason']}.",
              '  ' + ('The card is switched on for Automatic on this computer, for these CuPy and driver versions.' if v['passed']
                      else 'The card is switched off. Nothing uses it until this check passes.'),
              '  Only this run speaks for the card; it says nothing about other machines.']
    return '\n'.join(lines) + '\n'


def _mb(n):
    return 'unknown' if n is None else f'{n / 2 ** 20:.0f} MB'


def write_report(data_dir, report, error_text=None):
    folder = Path(data_dir) / REPORT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'report.json').write_text(json.dumps(report, indent=1), encoding='utf-8')
    (folder / 'report.txt').write_text(render_text(report), encoding='utf-8')
    if error_text is not None:
        (folder / 'error.txt').write_text(error_text, encoding='utf-8')
    elif (folder / 'error.txt').exists():
        (folder / 'error.txt').unlink()


def write_record(data_dir, avail, passed, reason, threshold):
    """The record `arraybackend.selftest_status` reads: tied to the CuPy, driver, runtime and card of this run."""
    v = versions(avail)
    record = {'passed': bool(passed), 'reason': reason, 'threshold_units': threshold, 'finished': now(),
              'environment': {'cupy': v['cupy'], 'driver_version': v['driver_version'], 'runtime_version': v['runtime_version'], 'name': v['name']}}
    path = arraybackend.selftest_path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    if passed:                                  # sizes measured by a fuller sweep on this same card, driver and CuPy win over the short benchmark
        try:
            sweep = json.loads((path.parent / 'gpu-selftest' / 'sweep-thresholds.json').read_text(encoding='utf-8'))
            if sweep.get('environment') == record['environment'] and isinstance(sweep.get('threshold_units'), dict):
                record['threshold_units'] = sweep['threshold_units']
                record['threshold_source'] = f"sweep of {sweep.get('spots')} spots, {sweep.get('written')}"
        except (OSError, ValueError):
            pass
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(record, indent=1), encoding='utf-8')
    os.replace(tmp, path)
    return record


def run(data_dir, make=None, avail=None, quick=False, bench=True, log=print, cpu_make=None, only=None):
    """Run the whole self-test and write its files. `make(spec, dtype)` builds a device engine (default: the real card);
    tests pass fakes. Returns (report, exit status)."""
    started, t0 = now(), perf_counter()
    avail = avail if avail is not None else arraybackend.available()
    report = {'format': FORMAT, 'started': started, 'environment': versions(avail), 'note': GRID_NOTE, 'tolerances': TOL, 'checks': [],
              'benchmark': [], 'threshold_units': None, 'threshold_note': '', 'verdict': {'passed': False, 'reason': ''}}
    if avail['gpu'] is None:
        reason = ('no GPU found: ' + avail['error']) if avail['error'] else (
            'the GPU software (CuPy) is not installed yet, so the card was not looked for. This says nothing about '
            'your card. Run Install-GPU-Solver.cmd first, then run this check again (see docs/GPU_SETUP.md)')
        report['verdict'] = {'passed': False, 'reason': reason}
        report.update(finished=now(), seconds=perf_counter() - t0)
        write_report(data_dir, report)
        return report, 2
    make = make or (lambda spec, dtype: se.make_engine(spec, 'gpu', 'float32', compact=True) if dtype == 'compact'
                    else se.make_engine(spec, 'gpu', dtype))
    code = 0
    try:
        report['checks'] = correctness(make, quick, log, only)
        passed, reason = verdict_of(report['checks'], avail)
        if passed and bench:
            report['benchmark'] = benchmark(make, quick, log, cpu_make)
            report['threshold_units'], report['threshold_note'] = threshold_from(report['benchmark'])
        report['verdict'] = {'passed': passed, 'reason': reason}
        code = 0 if passed else 1
        report.update(finished=now(), seconds=perf_counter() - t0)
        write_report(data_dir, report)
        write_record(data_dir, avail, passed, reason, report['threshold_units'])
    except BaseException as exc:                                    # includes KeyboardInterrupt: say what happened, then leave
        text = ''.join(traceback.format_exc()) + '\nVersions\n' + json.dumps(versions(avail), indent=1) + '\n'
        reason = f'the check stopped with an error ({exc.__class__.__name__}: {exc}); see error.txt'
        report['verdict'] = {'passed': False, 'reason': reason}
        report.update(finished=now(), seconds=perf_counter() - t0)
        write_report(data_dir, report, text)
        try:
            write_record(data_dir, avail, False, reason, None)
        except OSError:
            pass
        if isinstance(exc, (KeyboardInterrupt, SystemExit)):
            raise
        code = 3
    return report, code


def default_data_dir():
    return str(Path(__file__).resolve().parent.parent / 'research-output')


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m poker_lab.gpucheck', description=__doc__.split('\n\n')[0])
    parser.add_argument('--data-dir', default=None, help='where to write gpu-selftest/ (default: research-output next to the package)')
    parser.add_argument('--quick', action='store_true', help='fewer iterations and two benchmark sizes')
    parser.add_argument('--no-bench', action='store_true', help='correctness checks only')
    args = parser.parse_args(argv)
    data_dir = args.data_dir or default_data_dir()
    report, code = run(data_dir, quick=args.quick, bench=not args.no_bench, log=lambda s: print(s, flush=True))
    print(render_text(report))
    print(f'Files are in {Path(data_dir) / REPORT_DIR}')
    return code


if __name__ == '__main__':
    sys.exit(main())
