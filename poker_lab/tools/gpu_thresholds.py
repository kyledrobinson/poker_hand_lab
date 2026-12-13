"""Set the sizes from which "Automatic" uses the graphics card, from this computer's own sweep measurements.

    python -m poker_lab.tools.gpu_thresholds [DATA_FOLDER]          (default research-output)

Reads <data>/gpu-selftest/sweep.json and sweep-big.json (written by poker_lab.tools.gpu_sweep), and for each street takes the smallest
measured job size from which the card beat NumPy by at least 1.2x in EVERY measured spot of that size or larger (None when there is
no such size). Writes <data>/gpu-selftest/sweep-thresholds.json and, when the card's self-test record exists, has passed and is for
the same card, driver and CuPy, puts the thresholds into it. Standard library only; it measures nothing itself.
"""
import json
import sys
import time
from pathlib import Path

MARGIN = 1.2


def rows_from(folder):
    cells = {}
    for name in ('sweep.json', 'sweep-big.json'):
        path = folder / name
        if not path.is_file():
            continue
        for r in json.loads(path.read_text(encoding='utf-8')).get('results', []):
            if r.get('error') or not r.get('units') or not r.get('seconds_per_iteration'):
                continue
            cells.setdefault((r['street'], r['size'], r['tree'], r['units']), {})[r['engine']] = r['seconds_per_iteration']
    rows = []
    for (street, size, tree, units), by in cells.items():
        if 'numpy32' in by and 'gpu32' in by:
            rows.append({'street': street, 'size': size, 'tree': tree, 'units': units, 'ratio': by['numpy32'] / by['gpu32']})
    return rows


def thresholds(rows, margin=MARGIN):
    """({street: units or None}, [sentences])."""
    table, notes = {}, []
    for street in sorted({r['street'] for r in rows}):
        mine = sorted((r for r in rows if r['street'] == street), key=lambda r: r['units'])
        start = None
        for i, r in enumerate(mine):
            if all(x['ratio'] >= margin for x in mine[i:]):
                start = r
                break
        table[street] = start['units'] if start else None
        if start:
            notes.append(f"{street}: the card beat NumPy by {margin}x or more in every measured spot from {start['units']} work units up "
                         f"({start['size']} hands, tree {start['tree']}: {start['ratio']:.1f}x), so Automatic uses it from that size.")
        else:
            best = max(mine, key=lambda r: r['ratio'])
            notes.append(f"{street}: the card did not stay ahead of NumPy at the largest measured sizes (best {best['ratio']:.2f}x), so Automatic keeps NumPy.")
    return table, notes


def main(argv=None):
    data = Path((argv or sys.argv[1:] or ['research-output'])[0])
    folder = data / 'gpu-selftest'
    rows = rows_from(folder)
    if not rows:
        print('No sweep results with both NumPy and the card were found in', folder)
        return 2
    table, notes = thresholds(rows)
    record_path = data / 'gpu-selftest.json'
    record = json.loads(record_path.read_text(encoding='utf-8')) if record_path.is_file() else None
    out = {'threshold_units': table, 'notes': notes, 'margin': MARGIN, 'spots': len(rows), 'written': time.strftime('%Y-%m-%dT%H:%M:%S'),
           'environment': (record or {}).get('environment')}
    (folder / 'sweep-thresholds.json').write_bytes(json.dumps(out, indent=1).encode('utf-8'))
    print('\n'.join(notes))
    if record and record.get('passed'):
        record['threshold_units'] = table
        record['threshold_source'] = f"sweep of {len(rows)} spots, {out['written']}"
        record_path.write_bytes(json.dumps(record).encode('utf-8'))
        print('The self-test record now carries these sizes.')
    else:
        print('No passed self-test record: nothing was switched on. Run Run-GPU-Check.cmd first.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
