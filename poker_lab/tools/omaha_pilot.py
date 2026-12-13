"""The Omaha after-the-fact solving pilot: how long a solve takes, whether about 600 hands a side is enough for the answer to repeat,
and how big a stored solve is. Heads-up pot-limit Omaha, from the flop of hands that were actually played.

    python -m poker_lab.tools.omaha_pilot                              # the last 8 qualifying played PLO hands
    python -m poker_lab.tools.omaha_pilot --last 3 --size 300 --minutes 5
    python -m poker_lab.tools.omaha_pilot --hand 20261203-201500-ab12cd/0004-1f2e3d --hand ...
    python -m poker_lab.tools.omaha_pilot --self-test                  # tiny spots, device against the pure-Python reference

What it does for each hand: builds the flop spot (pot and stacks from the replay; each player's range is an ASSUMPTION, a seeded sample of
--size hands from a slice of the PLO4 equity ranking chosen from how the player entered the pot), solves it for --seeds different range
samples, each until --minutes pass or exploitability is under --target percent of the pot, and compares the samples with each other: the hero's
actual hand at each of the hero's decisions on the line played; each side's action frequencies at the root and after a bet; the same by hand
category; each side's value. Everything is a measurement from this run on this machine. A solve is of a REDUCED GAME (N listed hands a side, the
listed bet sizes); it is not a solution of Omaha, not GTO and not optimal. Writes <out>/<timestamp>/pilot.json and pilot.txt.
"""
import argparse
import json
import os
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

from .. import arraybackend, omahapilot as P, omahasolve as O, played, river
from ..hands import HandError

SEEDS, MINUTES, TARGET, CHECK_EVERY, SCAN = 2, 10.0, 1.0, 10, 600
DEFAULT_SIZE = {'cupy': 600, 'numpy': 50}              # hands a side by default: the card's limit; on NumPy a smaller size (measured: 50 hands, about 1 s per iteration)
STORE_SECONDS_PER_VALUE = 5.2e-8                        # measured here (2 cores, NumPy): 3.47 s to store a 66.5M-value flop state; another machine will differ
MIN_CAT_HANDS = 20                                      # hands a category needs in both samples to be compared
CAVEAT = O.CAVEAT + ' The ranges are assumptions: each is a seeded sample from a slice of an equity ranking chosen from how the player entered the pot.'


# --------------------------------------------------------------------------- engine and memory
def detect_engine(setting='auto', dtype=None):
    """(backend, notes). 'auto' uses the graphics card when CuPy and a card work, else NumPy (float64)."""
    avail = arraybackend.available()
    notes = []
    kind = setting
    if setting == 'auto':
        kind = 'cupy' if avail['cupy'] and avail['gpu'] else 'numpy'
        if kind == 'numpy':
            notes.append('No usable graphics card was found (' + (avail['error'] or 'CuPy is not installed') + '): running on NumPy, on the processor, '
                         'with a smaller default size. Run this again on the machine with the card for the real pilot.')
    be = arraybackend.get('cupy' if kind in ('gpu', 'cupy') else 'numpy', dtype)
    return be, notes


def estimate_store_seconds(spec, be):
    """(values, seconds): an ESTIMATE of how long storing one solve of this spot takes, from the planned state size and the rate measured on
    the machine this was written on. The real time depends on this machine's processor and disk; each solve reports its own."""
    spec = O.normalize(spec, 'cupy' if be.name == 'cupy' else 'numpy')
    level = O.Level(spec['street'], spec['pot'], spec['stack'], spec['streets'])
    values = O.plan_memory(spec['street'], level, [len(spec['oop']), len(spec['ip'])], be.itemsize)['state'] // be.itemsize
    return values, values * STORE_SECONDS_PER_VALUE


def peak_memory_mb():
    """This process's peak memory in MB (peak resident set on Linux and macOS, peak working set on Windows); 0.0 when it cannot be found."""
    try:
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(peak / (1e6 if sys.platform == 'darwin' else 1e3), 1)
    except ImportError:
        pass
    try:
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD), ('PeakWorkingSetSize', ctypes.c_size_t),
                        ('WorkingSetSize', ctypes.c_size_t), ('QuotaPeakPagedPoolUsage', ctypes.c_size_t),
                        ('QuotaPagedPoolUsage', ctypes.c_size_t), ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t),
                        ('QuotaNonPagedPoolUsage', ctypes.c_size_t), ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t)]
        c = Counters()
        c.cb = ctypes.sizeof(Counters)
        ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.windll.kernel32.GetCurrentProcess(), ctypes.byref(c), c.cb)
        return round(c.PeakWorkingSetSize / 1e6, 1)
    except Exception:
        return 0.0


def device_used_bytes(be):
    """Memory the card reports in use right now (total minus free), or None on NumPy."""
    if be.cupy is None:
        return None
    free, total = be.mem_info()
    return int(total - free)


# --------------------------------------------------------------------------- one solve
def solve_spot(spot, be, minutes, target, check_every, workdir, store=True, batch=True):
    """Solve a spot built by `omahapilot.build_spot` and read what the comparisons need from it. Returns (record, extract)."""
    started = time.perf_counter()
    solve = O.OmahaSolve(spot['spec'], be, batch_terminals=batch)
    setup = time.perf_counter() - started
    trajectory, iterate_seconds, check_seconds = [], 0.0, 0.0
    deadline = time.perf_counter() + minutes * 60
    stopped, time_to_target = 'time', None
    t_solve = time.perf_counter()
    per_iteration = 0.0
    while True:
        t = time.perf_counter()
        solve.iterate(1)
        dt = time.perf_counter() - t
        iterate_seconds += dt
        per_iteration = max(per_iteration * 0.9, dt)
        it = solve.iterations
        if it % check_every == 0:
            t = time.perf_counter()
            pct = solve.quick_exploitability() / spot['spec']['pot'] * 100
            check_seconds += time.perf_counter() - t
            at = time.perf_counter() - t_solve
            trajectory.append({'iteration': it, 'seconds': round(at, 3), 'exploitability_pct_pot': round(pct, 4)})
            if pct <= target:
                stopped, time_to_target = 'target', round(at, 3)
                break
        if time.perf_counter() + 3 * per_iteration > deadline:
            break
    solve_seconds = time.perf_counter() - t_solve
    final = solve.exploitability()
    if not trajectory or trajectory[-1]['iteration'] != solve.iterations:
        trajectory.append({'iteration': solve.iterations, 'seconds': round(time.perf_counter() - t_solve, 3),
                           'exploitability_pct_pot': round(final['pct_pot'], 4)})
    if stopped == 'time' and final['pct_pot'] <= target:
        stopped, time_to_target = 'target', round(solve_seconds, 3)
    extract = read_solve(solve, spot)
    record = {'engine': solve.be.describe()['engine'], 'dtype': solve.be.dtype_name, 'hands_a_side': solve.n, 'tree': solve.tree_sizes(),
              'runout_elements': solve.choice['plan']['runout_elements'], 'sign_matrices_resident': solve.choice['resident'],
              'chunk': solve.choice['chunk'], 'setup_seconds': round(setup, 3), 'iterations': solve.iterations,
              'seconds_per_iteration': round(iterate_seconds / max(1, solve.iterations), 5), 'solve_seconds': round(solve_seconds, 3),
              'check_seconds': round(check_seconds, 3), 'stopped': stopped, 'seconds_to_target': time_to_target, 'target_pct_pot': target,
              'exploitability_pct_pot': round(final['pct_pot'], 5), 'exploitability_chips': round(final['chips'], 5),
              'trajectory': trajectory, 'values_chips': [round(v, 4) for v in final['values']],
              'value_share_of_pot': [round(v, 5) for v in final['value_share']], 'device_array_bytes': solve.device_bytes(),
              'planned_bytes': solve.choice['plan']['total'], 'peak_process_memory_mb': peak_memory_mb(),
              'device_used_bytes_at_end': device_used_bytes(be), 'showdown': solve.engine.showdown_stats()}
    if store:
        path = Path(workdir) / 'stored.state.gz'
        wrote = solve.write_state(str(path), 'q16', workdir)
        record['stored'] = {'bytes': wrote['bytes'], 'codec': 'q16 (solvestore format 2, gzip)', 'rows': wrote['rows'], 'values': wrote['values'],
                            'seconds': round(wrote['seconds'], 2), 'max_relative_error': wrote['stats']['max_rel_error']}
        try:
            path.unlink()
        except OSError:
            pass
    solve.close()
    return record, extract


# --------------------------------------------------------------------------- reading a solve
def _weighted_frequencies(solve, steps):
    """The range-weighted frequency of each action at the flop-tree node reached by `steps` (actions only): own reach times the total reach
    of the opponent hands that share no card with it, as `river._report` weights them. Returns {'player', 'actions', 'freq', 'hands',
    'strategy' [alive hand][action], 'alive', 'weight'}."""
    eng = solve.engine
    np = solve.be.np
    h = eng.hands
    reach = [np.array(h.w[0]), np.array(h.w[1])]
    prefix = []
    for step in list(steps) + [None]:
        node = solve.average_strategy(prefix)
        pl = node['player']
        sigma = np.array(node['strategy'])
        if step is None:
            break
        reach[pl] = reach[pl] * sigma[:, step['a']]
        prefix.append(step)
    q = 1 - pl
    meet = h.c_np if pl == 0 else h.c_np.T
    compat = meet @ reach[q]
    weight = reach[pl] * compat
    mass = float(weight.sum())
    freq = (weight @ sigma / mass).tolist() if mass > 0 else None
    return {'player': pl, 'node': node['node'], 'actions': node['actions'], 'freq': freq, 'hands': len(sigma), 'strategy': sigma, 'weight': weight}


def named_nodes(level):
    """The flop-tree nodes the comparisons read, as lines of steps: the root, after a check, after the smallest bet, after check then bet."""
    root = level.tree.root
    out = {'root': []}
    kinds = [a['type'] for a in root.actions]
    if 'check' in kinds:
        out['after check'] = [{'a': kinds.index('check')}]
    if 'bet' in kinds:
        out['after a bet'] = [{'a': kinds.index('bet')}]
    if 'check' in kinds and 'bet' in kinds:
        node = root.children[kinds.index('check')]
        if node.kind == 'd':
            k2 = [a['type'] for a in node.actions]
            if 'bet' in k2:
                out['check, then a bet'] = [{'a': kinds.index('check')}, {'a': k2.index('bet')}]
    return out


def read_solve(solve, spot):
    """Everything the comparisons need from a finished solve (so the solve itself can be freed)."""
    info, spec = spot['info'], solve.spec
    np = solve.be.np
    hero_side = 0 if info['hero_side'] == 'oop' else 1
    hero_text = O.hand_text(tuple(sorted((river.card_index(c) for c in info['hero_cards']), reverse=True)))
    side_rows = spec['oop'] if hero_side == 0 else spec['ip']
    hero_index = next((i for i, (t, _) in enumerate(side_rows) if t == hero_text), None)
    out = {'nodes': {}, 'categories': {}, 'hero_line': []}
    for name, steps in named_nodes(solve.level).items():
        got = _weighted_frequencies(solve, steps)
        out['nodes'][name] = {'player': got['player'], 'actions': got['actions'], 'freq': got['freq']}
        if name in ('root', 'after check'):                    # by hand category, for the side that acts there
            hands = solve.hands_lists[got['player']]
            cats = P.categories(info['board'], hands)
            per = {}
            for cat in sorted(set(cats)):
                idx = [i for i, c in enumerate(cats) if c == cat]
                wt = got['weight'][idx]
                mass = float(wt.sum())
                per[cat] = {'hands': len(idx), 'freq': (wt @ got['strategy'][idx] / mass).tolist() if mass > 0 else None}
            out['categories'][name] = {'player': got['player'], 'actions': got['actions'], 'by_category': per}
    line = P.map_line(spot['hand'], solve.level)
    for step in line:
        if 'ended' in step and 'node' not in step:
            out['hero_line'].append(step)
            continue
        entry = {k: v for k, v in step.items() if k != 'steps'}
        if step['side'] == hero_side and step.get('node') is not None and hero_index is not None:
            node = solve.average_strategy(step['steps'])
            if hero_index in node['alive']:
                row = node['strategy'][node['alive'].index(hero_index)]
                entry['hero_strategy'] = [float(x) for x in row]
                entry['actions'] = node['actions']
        out['hero_line'].append(entry)
    out['values'] = solve.exploitability()['value_share']
    return out


# --------------------------------------------------------------------------- agreement between two samples of one hand
def _pp(a, b):
    return abs(a - b) * 100


def compare(a, b):
    """The four agreement figures between two extracts (range samples of one hand), with the detail behind each.
    Differences are in percentage points (of frequency, or of the pot for values)."""
    out = {}
    # 1. the hero's actual hand along the line played
    rows, worst = [], None
    for sa, sb in zip(a['hero_line'], b['hero_line']):
        if 'hero_strategy' not in sa or 'hero_strategy' not in sb:
            continue
        diffs = [_pp(x, y) for x, y in zip(sa['hero_strategy'], sb['hero_strategy'])]
        rows.append({'street': sa['street'], 'played': sa['played'], 'mapped_to': sa.get('label'), 'exact': sa.get('exact'), 'note': sa.get('note', ''),
                     'actions': sa['actions'], 'sample_a': [round(x, 4) for x in sa['hero_strategy']], 'sample_b': [round(x, 4) for x in sb['hero_strategy']],
                     'max_diff_pp': round(max(diffs), 3)})
        worst = max(worst or 0.0, max(diffs))
    out['hero'] = {'decisions': rows, 'max_diff_pp': None if worst is None else round(worst, 3)}
    # 2. range-wide frequencies at the root and after a bet
    nodes, worst = {}, None
    for name in a['nodes']:
        if name not in b['nodes'] or a['nodes'][name]['freq'] is None or b['nodes'][name]['freq'] is None:
            continue
        fa, fb = a['nodes'][name]['freq'], b['nodes'][name]['freq']
        d = max(_pp(x, y) for x, y in zip(fa, fb))
        nodes[name] = {'player': a['nodes'][name]['player'], 'actions': a['nodes'][name]['actions'], 'sample_a': [round(x, 4) for x in fa],
                       'sample_b': [round(x, 4) for x in fb], 'max_diff_pp': round(d, 3)}
        worst = max(worst or 0.0, d)
    out['range'] = {'nodes': nodes, 'max_diff_pp': None if worst is None else round(worst, 3)}
    # 3. by hand category, categories with enough hands in both samples
    cats, worst = {}, None
    for name, ca in a['categories'].items():
        cb = b['categories'].get(name)
        if not cb:
            continue
        for cat, ea in ca['by_category'].items():
            eb = cb['by_category'].get(cat)
            if not eb or ea['hands'] < MIN_CAT_HANDS or eb['hands'] < MIN_CAT_HANDS or ea['freq'] is None or eb['freq'] is None:
                continue
            d = max(_pp(x, y) for x, y in zip(ea['freq'], eb['freq']))
            cats[f'{name}: {cat}'] = {'hands': [ea['hands'], eb['hands']], 'actions': ca['actions'], 'sample_a': [round(x, 4) for x in ea['freq']],
                                      'sample_b': [round(x, 4) for x in eb['freq']], 'max_diff_pp': round(d, 3)}
            worst = max(worst or 0.0, d)
    out['category'] = {'categories': cats, 'max_diff_pp': None if worst is None else round(worst, 3), 'min_hands': MIN_CAT_HANDS}
    # 4. each side's value as a share of the pot
    va, vb = a['values'], b['values']
    out['value'] = {'sample_a': [round(x, 5) for x in va], 'sample_b': [round(x, 5) for x in vb],
                    'max_diff_pp_of_pot': round(max(_pp(x, y) for x, y in zip(va, vb)), 3)}
    out['summary'] = {'hero_pp': out['hero']['max_diff_pp'], 'range_pp': out['range']['max_diff_pp'], 'category_pp': out['category']['max_diff_pp'],
                      'value_pp_of_pot': out['value']['max_diff_pp_of_pot']}
    return out


# --------------------------------------------------------------------------- choosing hands
def pick_hands(history, last, wanted):
    """([(key, record)], [(key, reason)]): `wanted` ('SESSION/ID' texts) or the last `last` qualifying played PLO hands, newest first."""
    chosen, skipped = [], []
    if wanted:
        for key in wanted:
            sid, _, hid = key.partition('/')
            try:
                record = history.load(sid, hid)
            except HandError as exc:
                skipped.append((key, f'cannot be opened: {exc}'))
                continue
            try:
                P.read_hand(record)
                chosen.append((key, record))
            except P.SpotRefused as exc:
                skipped.append((key, str(exc)))
        return chosen, skipped
    scanned = 0
    for info in history.sessions():
        for hid, record in reversed(history.hands_of(info['id'])):
            if (record.get('played') or {}).get('game') != 'plo':
                continue
            scanned += 1
            key = f'{info["id"]}/{hid}'
            try:
                P.read_hand(record)
                chosen.append((key, record))
            except P.SpotRefused as exc:
                skipped.append((key, str(exc)))
            if len(chosen) >= last or scanned >= SCAN:
                return chosen, skipped
    return chosen, skipped


# --------------------------------------------------------------------------- the report
def fmt(x, digits=2, none='-'):
    return none if x is None else f'{x:.{digits}f}'


def text_report(doc):
    out = ['Omaha after-the-fact solving pilot', '=' * 34, '', doc['caveat'], '',
           f'Command: {doc["command"]}', f'Started {doc["started"]}; engine {doc["engine"]["engine"]} ({doc["engine"]["dtype"]}), device: {doc["engine"]["device"]}.']
    out += doc['engine']['notes']
    out += ['', f'Settings: {doc["settings"]["size"]} hands a side, {doc["settings"]["seeds"]} range samples per hand, up to {doc["settings"]["minutes"]} minutes per solve '
            f'or exploitability under {doc["settings"]["target_pct_pot"]}% of the pot (checked every {doc["settings"]["check_every"]} iterations).',
            f'Bet sizes (pot fractions, same each street): {doc["settings"]["tree"]}']
    est = doc.get('store_estimate')
    if est:
        out += [f'Estimate made before the run (not a measurement): storing about {est["values_per_solve"] / 1e6:.0f} million numbers per solve takes about '
                f'{est["seconds_per_solve"]} s, {est["note"]}. The measured storing time of each solve is below.']
    out += ['']
    for h in doc['hands']:
        out += [f'--- Hand {h["hand"]} ---', f'Hero {h["hero"]} ({"out of position" if h["hero_side"] == "oop" else "in position"}) holding {" ".join(h["hero_cards"])}; '
                f'board {" ".join(h["board"])}; pot {h["pot"]}, effective stack {h["stack"]}.']
        out += [f'  {k}: {v["role"]}, entered the pot by "{v["entered"]}"; assumed range: {v["assumed_slice"]} ({v["pool_hands"]} hands possible); forced in: ' +
                ('; '.join(f'{f["hand"]} ({"inside" if f["inside_slice"] else "outside"} the slice, weight {f["weight_used"]})' for f in v['forced_in']) or 'none') for k, v in h['ranges'].items()]
        out += ['  ' + n for n in h['notes']]
        for i, s in enumerate(h['solves']):
            out += [f'  sample {i}: {s["hands_a_side"][0]} v {s["hands_a_side"][1]} hands; tree {s["tree"]}; {s["iterations"]} iterations, {s["seconds_per_iteration"]} s per iteration '
                    f'(setup {s["setup_seconds"]} s); stopped on {s["stopped"]}; exploitability {s["exploitability_pct_pot"]}% of the pot'
                    + (f'; reached the target after {s["seconds_to_target"]} s' if s['seconds_to_target'] is not None else '')
                    + f'; values {s["value_share_of_pot"]} of the pot; arrays {s["device_array_bytes"] / 1e6:.0f} MB, process peak {s["peak_process_memory_mb"]} MB'
                    + (f'; stored {s["stored"]["bytes"]} bytes in {s["stored"]["seconds"]} s (solving took {s["solve_seconds"]} s)' if 'stored' in s else '')]
            out += ['    trajectory (iteration: % of pot): ' + ', '.join(f'{t["iteration"]}: {t["exploitability_pct_pot"]}' for t in s['trajectory'])]
        for ag in h['agreement']:
            out += [f'  samples {ag["pair"][0]} and {ag["pair"][1]}:']
            hero = ag['hero']
            out += [f'    1. hero\'s hand along the line played (largest difference {fmt(hero["max_diff_pp"])} percentage points):']
            for d in hero['decisions']:
                acts = ' / '.join(d['actions'])
                out += [f'       {d["street"]}: played {d["played"]}' + ('' if d['exact'] else f' (mapped to {d["mapped_to"]}: {d["note"]})') + f'; actions {acts}; '
                        f'sample {ag["pair"][0]} {d["sample_a"]} sample {ag["pair"][1]} {d["sample_b"]}; difference {d["max_diff_pp"]}']
            if not hero['decisions']:
                out += ['       (no decision of the hero on the line lies inside the tree)']
            out += [f'    2. range-wide frequencies (largest difference {fmt(ag["range"]["max_diff_pp"])} percentage points):']
            for name, d in ag['range']['nodes'].items():
                out += [f'       {name} ({"OOP" if d["player"] == 0 else "IP"} acts): ' + ' / '.join(d['actions']) + f'; sample {ag["pair"][0]} {d["sample_a"]} sample {ag["pair"][1]} {d["sample_b"]}; difference {d["max_diff_pp"]}']
            cat = ag['category']
            out += [f'    3. by hand category on the flop, categories with at least {cat["min_hands"]} hands in both samples '
                    f'(largest difference {fmt(cat["max_diff_pp"])} percentage points):']
            for name, d in cat['categories'].items():
                out += [f'       {name} ({d["hands"][0]} and {d["hands"][1]} hands): ' + ' / '.join(d['actions']) + f'; {d["sample_a"]} against {d["sample_b"]}; difference {d["max_diff_pp"]}']
            if not cat['categories']:
                out += ['       (no category has enough hands in both samples)']
            v = ag['value']
            out += [f'    4. value as a share of the pot (OOP, IP): sample {ag["pair"][0]} {v["sample_a"]} sample {ag["pair"][1]} {v["sample_b"]}; '
                    f'largest difference {v["max_diff_pp_of_pot"]} percentage points of the pot']
        out += ['']
    if doc['skipped']:
        out += ['Skipped hands:'] + [f'  {x["hand"]}: {x["reason"]}' for x in doc['skipped']] + ['']
    out += ['Summary (one row per hand and pair of samples; differences in percentage points; each figure is the largest difference found)', '']
    head = ['hand', 'time to target (s)', 'storing (s)', 'final exploitability (% pot)', 'hero line pp', 'range-wide pp', 'category pp', 'value pp of pot']
    rows = []
    for h in doc['hands']:
        for ag in h['agreement']:
            a, b = h['solves'][ag['pair'][0]], h['solves'][ag['pair'][1]]
            t = [x['seconds_to_target'] for x in (a, b)]
            ttt = ' / '.join(fmt(x, 1, 'not reached') for x in t)
            stored = ' / '.join(fmt(x['stored']['seconds'], 1, 'not stored') if 'stored' in x else 'not stored' for x in (a, b))
            rows.append([h['hand'] + f' ({ag["pair"][0]},{ag["pair"][1]})', ttt, stored, ' / '.join(fmt(x['exploitability_pct_pot'], 3) for x in (a, b)),
                         fmt(ag['summary']['hero_pp']), fmt(ag['summary']['range_pp']), fmt(ag['summary']['category_pp']), fmt(ag['summary']['value_pp_of_pot'])])
    widths = [max(len(str(r[i])) for r in rows + [head]) for i in range(len(head))]
    for r in [head] + rows:
        out.append('  '.join(str(c).ljust(w) for c, w in zip(r, widths)))
    out += ['', CAVEAT, f'Output folder: {doc["output_folder"]}']
    return '\n'.join(out) + '\n'


# --------------------------------------------------------------------------- the self-test
def _random_hands(rng, board, n):
    cards = [c for c in range(52) if c not in board]
    seen, out = set(), []
    while len(out) < n:
        h = tuple(sorted(rng.sample(cards, 4), reverse=True))
        if h not in seen:
            seen.add(h)
            out.append((O.hand_text(h), round(rng.uniform(0.2, 1.0), 2)))
    return out


def self_test_spots():
    """Three tiny built-in spots (river, turn, flop) with fixed random hands: (name, spec, iterations)."""
    import random
    spots = []
    for street, board, n, its, stack in (('river', ['Ks', '7d', '2c', '9h', '3s'], 20, 60, 300), ('turn', ['Ks', '7d', '2c', '9h'], 8, 10, 300),
                                         ('flop', ['Ks', '7d', '2c'], 5, 3, 60)):
        rng = random.Random(11)
        cards = [river.card_index(c) for c in board]
        spots.append((street, {'street': street, 'board': board, 'pot': 100, 'stack': stack, 'oop': _random_hands(rng, cards, n),
                               'ip': _random_hands(rng, cards, n), 'streets': O.default_streets(street)}, its))
    return spots


def self_test(be, out=print):
    """Solve the tiny spots on `be` and with the pure-Python reference and compare. Returns {'passed', 'checks', ...}. On a graphics card `be` should be
    float64 (the comparison is to 1e-9); the river checks every stored regret and strategy sum, the turn and flop checks the exploitability and values
    (an exact tie between two actions can resolve differently when sums are added in a different order; the exploitability does not change)."""
    from .. import omahareference as R
    import numpy as _np
    checks, passed = [], True
    for street, spec, its in self_test_spots():
        t = time.perf_counter()
        ref = R.ReferenceSolver(spec)
        ref.iterate(its)
        re = ref.exploitability()
        ref_seconds = time.perf_counter() - t
        t = time.perf_counter()
        solve = O.OmahaSolve(spec, be, exact_sums=False)
        solve.iterate(its)
        ex = solve.exploitability()
        dev_seconds = time.perf_counter() - t
        d_expl = abs(ex['chips'] - re['chips'])
        d_val = max(abs(a - b) for a, b in zip(ex['values'], re['values']))
        if street == 'river':
            da, dr = solve.engine.state_dict(), ref.state_dict()
            d_state = max(float(_np.abs(da[k] - _np.array(dr[k])).max()) / (1 + float(_np.abs(da[k]).max())) for k in da)
            tol = 1e-9 if be.dtype_name == 'float64' else 1e-3
            ok = d_state <= tol and d_expl <= tol * 100
            row = {'spot': street, 'max_relative_state_difference': d_state, 'exploitability_difference_chips': d_expl, 'values_difference_chips': d_val, 'tolerance': tol}
        else:
            tol = 1e-6 if be.dtype_name == 'float64' else 1e-2
            ok = d_expl <= tol and d_val <= tol * 1000
            row = {'spot': street, 'exploitability_difference_chips': d_expl, 'values_difference_chips': d_val, 'tolerance': tol}
        row.update(passed=bool(ok), device_seconds=round(dev_seconds, 3), reference_seconds=round(ref_seconds, 3), exploitability_pct_pot=round(ex['pct_pot'], 5),
                   reference_exploitability_pct_pot=round(re['pct_pot'], 5))
        solve.close()
        checks.append(row)
        passed = passed and ok
        out(f'  {street:5} {"PASS" if ok else "FAIL"}  exploitability {ex["pct_pot"]:.5f}% of the pot on the device, {re["pct_pot"]:.5f}% in the reference; '
            f'difference {d_expl:.3g} chips; values differ by {d_val:.3g} chips' + (f'; largest state difference {row["max_relative_state_difference"]:.3g}' if street == 'river' else ''))
    return {'passed': passed, 'checks': checks, 'engine': be.describe()}


# --------------------------------------------------------------------------- main
def parse_args(argv):
    p = argparse.ArgumentParser(prog='python -m poker_lab.tools.omaha_pilot', description=__doc__.split('\n\n')[0])
    p.add_argument('--last', type=int, default=8, help='the last N played PLO hands that qualify (default 8)')
    p.add_argument('--hand', action='append', default=[], metavar='SESSION/ID', help='a played hand to use (repeat for more)')
    p.add_argument('--seeds', type=int, default=SEEDS, help='range samples per hand (default 2)')
    p.add_argument('--size', type=int, default=None, help='hands a side (default: the largest the engine allows, 600 on a card; 50 on NumPy)')
    p.add_argument('--minutes', type=float, default=MINUTES, help='time a solve may take (default 10)')
    p.add_argument('--target', type=float, default=TARGET, help='stop when exploitability is under this percent of the pot (default 1.0)')
    p.add_argument('--check-every', type=int, default=CHECK_EVERY, help='iterations between exploitability checks (default 10)')
    p.add_argument('--data', default=None, help='folder holding played.db (default: research-output next to the package)')
    p.add_argument('--out', default=None, help='where the output folder goes (default: <data>/omaha-pilot)')
    p.add_argument('--engine', choices=('auto', 'numpy', 'gpu'), default='auto')
    p.add_argument('--float64', action='store_true', help='use float64 numbers (the default on NumPy; float32 on a card)')
    p.add_argument('--bets', type=float, nargs='*', default=None, help='bet sizes as pot fractions, each street (default 0.66)')
    p.add_argument('--raises', type=float, nargs='*', default=None, help='raise sizes as pot fractions, each street (default 1.0)')
    p.add_argument('--max-raises', type=int, default=None, help='raises per player per street (default 2)')
    p.add_argument('--no-allin', action='store_true', help='no all-in bets or raises')
    p.add_argument('--no-store', action='store_true', help='skip writing the compact stored form (its size is then not measured)')
    p.add_argument('--no-batch', action='store_true', help='evaluate showdown terminals one by one (slower; for comparison)')
    p.add_argument('--self-test', action='store_true', help='solve tiny built-in spots on the engine and compare with the reference, then stop')
    return p.parse_args(argv)


def default_data():
    return Path(__file__).resolve().parent.parent.parent / 'research-output'


def main(argv=None, out=print):
    if out is print:
        for stream in (sys.stdout, sys.stderr):            # a console on a legacy code page must not stop a line from printing (player names, folders)
            try:
                stream.reconfigure(errors='replace')
            except (AttributeError, ValueError):
                pass
    args = parse_args(argv)
    started = datetime.now(timezone.utc)
    data = Path(args.data) if args.data else default_data()
    stamp = started.strftime('%Y%m%d-%H%M%S')
    folder = (Path(args.out) if args.out else data / 'omaha-pilot') / stamp
    try:
        be, notes = detect_engine(args.engine, 'float64' if args.float64 else None)
    except arraybackend.BackendUnavailable as exc:
        out(f'The engine cannot be used: {exc}')
        return 2
    gpu = be.name == 'cupy'
    device = (arraybackend.available()['gpu'] or {}).get('name', 'graphics card') if gpu else 'processor (NumPy)'
    for n in notes:
        out(n)
    if args.self_test:
        folder.mkdir(parents=True, exist_ok=True)
        out(f'Self-test on {device}, {be.dtype_name}: tiny spots solved here and by the pure-Python reference.')
        if gpu and be.dtype_name != 'float64':
            be = arraybackend.get('cupy', 'float64')
            out('(the comparison uses float64 on the card; the pilot itself uses float32)')
        result = self_test(be, out)
        result['caveat'] = CAVEAT
        (folder / 'self-test.json').write_text(json.dumps(result, indent=1), encoding='utf-8')
        out('Self-test ' + ('PASSED' if result['passed'] else 'FAILED') + f'. Output folder: {folder}')
        return 0 if result['passed'] else 1
    size = args.size or DEFAULT_SIZE['cupy' if gpu else 'numpy']
    limit = O.hand_limit(be.name, 'flop')
    if size > limit:
        out(f'--size {size} is above the flop limit of {limit} hands a side on this engine; using {limit}.')
        size = limit
    if args.seeds < 2:
        out('At least two range samples are needed to compare; using 2.')
        args.seeds = 2
    history = played.PlayHistory(data)
    chosen, skipped = pick_hands(history, args.last, args.hand)
    if not chosen:
        out('No qualifying played hand was found in ' + str(data / 'played.db') + '.')
        for key, why in skipped[:20]:
            out(f'  skipped {key}: {why}')
        return 3
    tree = {}
    if args.bets is not None:
        tree['bets'] = args.bets
    if args.raises is not None:
        tree['raises'] = args.raises
    if args.max_raises is not None:
        tree['max_raises'] = args.max_raises
    if args.no_allin:
        tree.update(allin=False, raise_allin=False)
    folder.mkdir(parents=True, exist_ok=True)
    command = 'python -m poker_lab.tools.omaha_pilot ' + ' '.join(argv if argv is not None else sys.argv[1:])
    doc = {'tool': 'omaha_pilot', 'caveat': CAVEAT, 'command': command.strip(), 'started': started.isoformat(timespec='seconds'),
           'engine': {**be.describe(), 'device': device, 'notes': list(notes)},
           'settings': {'size': size, 'seeds': args.seeds, 'minutes': args.minutes, 'target_pct_pot': args.target, 'check_every': args.check_every,
                        'tree': {**P.DEFAULT_TREE, **tree}, 'float64': be.dtype_name == 'float64'},
           'hands': [], 'skipped': [{'hand': k, 'reason': why} for k, why in skipped], 'output_folder': str(folder)}
    out(f'Engine {be.name} ({be.dtype_name}) on {device}: {len(chosen)} hand(s), {args.seeds} samples each, {size} hands a side, up to {args.minutes} minutes a solve '
        f'(so at most about {len(chosen) * args.seeds * args.minutes:.0f} minutes plus set-up).')
    if not args.no_store:
        try:
            spot0 = P.build_spot(P.read_hand(chosen[0][1]), size, 0, tree, hand_key=chosen[0][0])
            values, per_store = estimate_store_seconds(spot0['spec'], be)
            total = len(chosen) * args.seeds
            doc['store_estimate'] = {'values_per_solve': values, 'seconds_per_solve': round(per_store, 1), 'solves': total,
                                     'note': 'an estimate from the rate measured on another machine, not a measurement of this one'}
            out(f'Estimate (not a promise): storing each solve is about {values / 1e6:.0f} million numbers, about {per_store:.0f} s each from the rate measured on another '
                f'machine, so about {total * per_store / 60:.0f} minutes of storing over {total} solves, added to the solving time above. Each solve prints its own storing time.')
        except Exception as exc:                              # an estimate must never stop the run
            out(f'No estimate of the storing time could be made ({exc}); each solve prints its own.')
    for key, record in chosen:
        hand = P.read_hand(record)
        extracts, solves, infos = [], [], []
        for k in range(args.seeds):
            spot = P.build_spot(hand, size, k, tree, hand_key=key)
            spot['hand'] = hand
            out(f'  {key} sample {k}: solving {len(spot["spec"]["oop"])} v {len(spot["spec"]["ip"])} hands ...')
            try:
                record_k, extract = solve_spot(spot, be, args.minutes, args.target, args.check_every, folder, not args.no_store, not args.no_batch)
            except (O.SpecError, O.ArraySolveError) as exc:
                out(f'    refused: {exc}')
                doc['skipped'].append({'hand': key, 'reason': str(exc)})
                solves = None
                break
            out(f'    {record_k["iterations"]} iterations, {record_k["seconds_per_iteration"]} s each, exploitability {record_k["exploitability_pct_pot"]}% of the pot, '
                f'stopped on {record_k["stopped"]}')
            if 'stored' in record_k:
                out(f'    stored in {record_k["stored"]["seconds"]} s ({record_k["stored"]["bytes"] / 1e6:.1f} MB); solving took {record_k["solve_seconds"]} s')
            solves.append(record_k)
            extracts.append(extract)
            infos.append(spot['info'])
        if not solves:
            continue
        info = infos[0]
        agreement = []
        for i in range(len(extracts)):
            for j in range(i + 1, len(extracts)):
                agreement.append({'pair': [i, j], **compare(extracts[i], extracts[j])})
        doc['hands'].append({'hand': key, 'hero': info['hero'], 'hero_side': info['hero_side'], 'hero_cards': info['hero_cards'], 'board': info['board'],
                             'pot': info['pot'], 'stack': info['stack'], 'ranges': infos[0]['ranges'], 'notes': info['notes'],
                             'ranges_by_sample': [i['ranges'] for i in infos], 'solves': solves, 'agreement': agreement,
                             'line': extracts[0]['hero_line'], 'assumption': info['assumption']})
    (folder / 'pilot.json').write_text(json.dumps(doc, indent=1, default=str), encoding='utf-8')
    (folder / 'pilot.txt').write_text(text_report(doc), encoding='utf-8')
    out(f'Output folder: {folder}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
