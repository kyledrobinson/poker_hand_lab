"""Which engine computes a solve (pure Python, NumPy or the graphics card), the plan line shown before it starts, and the
record kept with it. The decision itself is `arraybackend.resolve`; this adds what a solve needs on top: the wider limits of
the array engines, the number type, a saved state that can only be continued on an array engine, and what to show.

Nothing here imports NumPy or CuPy at module level: with NumPy absent (or PHL_NO_NUMPY=1) everything resolves to the
pure-Python engine, exactly as before.
"""
from . import arraybackend as ab, solveengine as se

DTYPES = ('float64', 'float32', 'compact')          # 'compact': float32 arithmetic, regrets and strategy sums kept as 16-bit integers
LOG_LIMIT = 60


def clean_request(data, default_setting='auto'):
    """(setting, dtype or None) from a request body, validated. Raises ValueError with a sentence for the person."""
    data = data if isinstance(data, dict) else {}
    setting = data.get('engine', default_setting)
    if setting not in ab.SETTINGS:
        raise ValueError('The engine must be Automatic, Pure Python, NumPy or GPU.')
    dtype = data.get('dtype')
    if dtype in (None, '', 'default'):
        dtype = None
    elif dtype not in DTYPES:
        raise ValueError('The number type must be float64, float32 or compact.')
    return setting, dtype


def needs_array(spec):
    """True when a range is wider than the pure-Python engine takes (only the array engines can solve it)."""
    board, hands = se.hands_of(spec, 'gpu')           # the widest any engine takes; choose() checks the engine it picks
    limit = se.MAX_COMBOS[spec['street']]
    return any(len(h) > limit for h in hands)


def choose(spec, setting='auto', dtype=None, data_dir=None, allow_gpu=True, state=None, avail=None):
    """The engine for one solve: {setting, engine, dtype, reason, notes, units}. Raises ValueError (a sentence for the person)
    when the choice cannot be honoured: an explicit choice never falls back silently.

    `state`: the header of a saved state of these inputs, if one will be continued. A float32 state can only be continued on an
    array engine (it is not an exact image of a pure-Python state)."""
    spec = se.normalize(spec)
    street = spec['street']
    from . import arrayengine
    units = arrayengine.units_of(spec, 'gpu')                       # also refuses ranges past even the array engines' limit
    wide = needs_array(spec)
    try:
        res = ab.resolve(setting, units, data_dir, avail=avail, allow_gpu=allow_gpu, street=street)
    except ab.BackendUnavailable as exc:
        raise ValueError(str(exc)) from None
    engine, notes, reason = res['engine'], list(res['notes']), res['reason']
    available = avail if avail is not None else ab.available()
    saved = (state or {}).get('dtype', 'float64') if state else None
    must_array = wide or saved == 'float32'
    if engine == 'python' and must_array:
        why = (f'These ranges have more than {se.MAX_COMBOS[street]} hands on a side, which only NumPy or the GPU can solve.' if wide else
               'The saved state is float32, which only NumPy or the GPU can continue.')
        if setting == 'python':
            raise ValueError(why + ' Choose Automatic, NumPy or GPU.')
        if available['numpy'] is None:
            raise ValueError(why + ' NumPy is not installed: run  python -m pip install numpy  (see docs/GPU_SETUP.md).')
        engine, reason = 'numpy', 'Automatic: ' + why
    if engine == 'python':
        if dtype == 'compact':
            if setting == 'python':
                raise ValueError('Compact storage is for NumPy or the GPU. Choose Automatic, NumPy or GPU, or another number type.')
            notes.append('Compact storage applies to NumPy and the GPU only; this small solve runs in pure Python.')
        return {'setting': setting, 'engine': 'python', 'dtype': None, 'reason': reason, 'notes': notes, 'units': units}
    limits = se.combo_limits(engine)
    widest = max(len(h) for h in se.hands_of(spec, 'gpu')[1])
    if widest > limits[street]:
        raise ValueError(f'A range has {widest} hands after removing the board and {"the GPU" if engine == "gpu" else "NumPy"} takes at most '
                         f'{limits[street]} per side on the {street} (NumPy: {se.combo_limits("numpy")[street]}, GPU: {se.combo_limits("gpu")[street]}). '
                         'Narrow the range' + (', or choose the GPU if it takes more.' if engine == 'numpy' and se.combo_limits('gpu')[street] > limits[street] else '.'))
    default = 'float32' if engine == 'gpu' else 'float64'
    chosen = dtype or default
    compact = chosen == 'compact'
    if compact:
        chosen = 'float32'
    if saved == 'float32' and chosen != 'float32':
        notes.append('The saved state is float32, so this solve continues in float32.')
        chosen = 'float32'
    # Automatic may fall back to the compact state, but only when the plan would not otherwise fit (arrayengine.fit_plan)
    return {'setting': setting, 'engine': engine, 'dtype': chosen, 'compact': compact, 'auto_compact': setting == 'auto' and not compact,
            'reason': reason, 'notes': notes, 'units': units}


def label(choice):
    names = {'python': 'pure Python', 'numpy': 'NumPy', 'gpu': 'GPU'}
    out = names[choice['engine']]
    if choice.get('dtype'):
        out += f" ({choice['dtype']}{', compact 16-bit state' if choice.get('compact') else ''})"
    return out


def plan_line(spec, choice, base):
    """What the page shows before a solve starts: {engine, dtype, seconds_per_iteration, memory_mb, device_mb, line, ...}.
    `base` is the pure-Python estimate (seconds_per_iteration, memory_mb) of the same spec. Everything here is an estimate."""
    out = {'engine': choice['engine'], 'dtype': choice['dtype'], 'setting': choice['setting'], 'reason': choice['reason'],
           'notes': list(choice['notes']), 'seconds_per_iteration': base['seconds_per_iteration'], 'memory_mb': base['memory_mb'],
           'device_mb': None, 'fits': True}
    if choice['engine'] != 'python':
        from . import arrayengine
        kind = 'cupy' if choice['engine'] == 'gpu' else 'numpy'
        est = arrayengine.estimate_iteration_seconds(spec, kind, choice['dtype'], compact=bool(choice.get('compact')),
                                                     auto_compact=bool(choice.get('auto_compact')))
        out.update(seconds_per_iteration=round(est['seconds_per_iteration'], 5), fits=est['fits'], dtype=est['dtype'],
                   compact=bool(est.get('compact', choice.get('compact'))))
        out['notes'] += est['notes']
        if choice['engine'] == 'gpu':
            out['device_mb'] = est['memory_mb']                       # on the card; the computer's own memory is only the finished views
        else:
            out['memory_mb'] = base['memory_mb'] + est['memory_mb']
    where = f" on the card ({out['device_mb']} MB of its memory)" if out['device_mb'] is not None else ''
    out['line'] = (f"Engine: {label({**choice, 'dtype': out['dtype'], 'compact': out.get('compact', choice.get('compact'))})}; about {out['seconds_per_iteration']:.3g} s per iteration "
                   f"(an estimate from a quick measurement on this computer); memory about {out['memory_mb']} MB{where}.")
    return out


def environment(avail=None):
    """The versions kept with a solve so Compare two solves can show what produced each."""
    avail = avail if avail is not None else ab.available()
    gpu = avail.get('gpu') or {}
    return {'python': avail.get('python'), 'numpy': avail.get('numpy'), 'cupy': avail.get('cupy'), 'device': gpu.get('name'),
            'driver_version': gpu.get('driver_version'), 'runtime_version': gpu.get('runtime_version')}


def record(choice, engine=None, gpu_seconds=0.0, log=None):
    """The compute_json of a solve."""
    rec = {'setting': choice['setting'], 'engine': choice['engine'], 'dtype': choice['dtype'], 'compact': bool(choice.get('compact')), 'reason': choice['reason'],
           'notes': list(choice['notes']), 'versions': environment() if choice['engine'] != 'python' else {'python': environment()['python']}}
    if engine is not None and hasattr(engine, 'info'):
        try:
            info = engine.info()
            rec['dtype'] = info.get('dtype', rec['dtype'])
            rec['compact'] = bool(info.get('compact', rec['compact']))
            rec['chunk'] = info.get('chunk')
            rec['planned_mb'] = info.get('planned_mb')
            rec['notes'] = list(dict.fromkeys(rec['notes'] + list(info.get('notes') or [])))
        except Exception:                                              # a description must never break a finished solve
            pass
    if engine is not None and hasattr(engine, 'iso_info'):
        try:
            rec['isomorphism'] = engine.iso_info()          # per solve: was suit isomorphism used, and if not why
        except Exception:
            pass
    if gpu_seconds:
        rec['gpu_seconds'] = round(gpu_seconds, 1)
    if log:
        rec['log'] = list(log)[-LOG_LIMIT:]
    return rec


def describe(rec):
    """One line for Compare two solves."""
    if not rec:
        return 'pure Python'
    engine = rec.get('engine', 'python')
    names = {'python': 'pure Python', 'numpy': 'NumPy', 'gpu': 'GPU'}
    out = names.get(engine, engine)
    if rec.get('dtype'):
        out += f" {rec['dtype']}" + (' compact 16-bit state' if rec.get('compact') else '')
    v = rec.get('versions') or {}
    bits = []
    if engine != 'python':
        if v.get('numpy'):
            bits.append(f"NumPy {v['numpy']}")
        if engine == 'gpu':
            bits += [f"CuPy {v.get('cupy')}", str(v.get('device')), f"driver {v.get('driver_version')}"]
    if bits:
        out += ' (' + ', '.join(bits) + ')'
    return out


# --------------------------------------------------------------------------- the GPU self-test as a background job
class SelfTest:
    """Runs `python -m poker_lab.gpucheck` in its own process (a broken driver or a CUDA fault cannot take the server down with it)
    and reports its output and, when it ends, the files it wrote. One run at a time per data folder."""

    def __init__(self, data_dir):
        import threading
        self.dir = data_dir
        self.lock = threading.Lock()
        self.proc, self.started, self.finished, self.log, self.exit_code = None, None, None, [], None

    def running(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self):
        import subprocess
        import sys
        import threading
        from pathlib import Path
        from time import time
        with self.lock:
            if self.running():
                return self.status()
            root = Path(__file__).resolve().parent.parent
            self.log, self.exit_code, self.finished, self.started = [], None, None, time()
            self.proc = subprocess.Popen([sys.executable, '-m', 'poker_lab.gpucheck', '--data-dir', str(self.dir)], cwd=root,
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
            threading.Thread(target=self._read, args=(self.proc,), daemon=True).start()
        return self.status()

    def _read(self, proc):
        from time import time
        for line in proc.stdout:
            self.log.append(line.rstrip()[:300])
            del self.log[:-300]
        proc.wait()
        self.exit_code, self.finished = proc.returncode, time()

    def stop(self):
        if self.running():
            self.proc.terminate()

    def status(self):
        from time import time
        state = 'idle' if self.proc is None else ('running' if self.running() else 'finished')
        out = {'state': state, 'exit_code': self.exit_code, 'log': self.log[-12:], 'report': self.report()}
        if self.started:
            out['seconds'] = round((self.finished or time()) - self.started, 1)
        return out

    def report(self):
        """What the last run wrote (also from an earlier session): the readable text, the verdict, each check and the timings."""
        import json
        from pathlib import Path
        folder = Path(self.dir) / 'gpu-selftest'
        try:
            data = json.loads((folder / 'report.json').read_text(encoding='utf-8'))
            text = (folder / 'report.txt').read_text(encoding='utf-8')
        except (OSError, ValueError):
            return None
        error = None
        try:
            error = (folder / 'error.txt').read_text(encoding='utf-8')[:20000]
        except OSError:
            pass
        return {'text': text[:60000], 'verdict': data.get('verdict'), 'finished': data.get('finished'), 'environment': data.get('environment'),
                'checks': [{k: c.get(k) for k in ('name', 'what', 'passed', 'max_abs_difference', 'tolerance')} for c in data.get('checks', [])],
                'benchmark': data.get('benchmark', []), 'error': error, 'path': str(folder)}


_RUNNERS = {}


def self_test(data_dir):
    key = str(data_dir)
    if key not in _RUNNERS:
        _RUNNERS[key] = SelfTest(data_dir)
    return _RUNNERS[key]
