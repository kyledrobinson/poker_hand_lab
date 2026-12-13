"""Array backend: NumPy and (when it is installed and has passed its self-test) CuPy, behind one small object.

The project rule "standard library + pokerkit only" has one exception: the array solvers (`arraysolve.py`) may use
NumPy and CuPy when they are installed. Nothing here is imported by the pure-Python engines, and every function in
this file works, unchanged, with neither installed. Setting the environment variable PHL_NO_NUMPY=1 makes this module
behave as if NumPy were absent (CuPy needs NumPy, so it is then absent too); the test suite runs both ways.

The GPU path is written against the API NumPy and CuPy share (`SHARED_API` below, with the CuPy documentation page
for each entry in docs/GPU_SETUP.md). It cannot be run where there is no graphics card, so it is UNTESTED ON A GPU
until `python -m poker_lab.gpucheck` passes on the machine that will use it. Nothing in this file says how fast
the GPU is: a GPU timing may only come from that self-test, on that machine.

    available()            what is installed and whether a GPU can be used, never raises
    get(kind, dtype, seed) a `Backend`: xp, asnumpy, to_device, sync, free, dtype, seed
    resolve(setting, ...)  which engine a job should use for the person's "Solver engine" setting
"""
from importlib import import_module
import json
import os
from pathlib import Path
import sys
from time import time

ENV_NO_NUMPY = 'PHL_NO_NUMPY'
SETTINGS = ('auto', 'python', 'numpy', 'gpu')
SETTING_LABELS = {'auto': 'Automatic', 'python': 'Pure Python', 'numpy': 'NumPy (CPU)', 'gpu': 'GPU (CuPy)'}
SELFTEST_FILE = 'gpu-selftest.json'

# Every `xp.` call the array solvers make. tests/test_arraysolve.py reads arraysolve.py and fails if it calls anything
# else on `xp`, so this list is the whole of the NumPy/CuPy surface the GPU path relies on.
SHARED_API = (
    'absolute', 'arange', 'asarray', 'concatenate', 'cumsum', 'float32', 'float64', 'maximum', 'ones', 'sum',
    'take_along_axis', 'where', 'zeros',
)
# `asarray`, `float32` and `float64` are used by this module (Backend.to_device and the dtype); the rest are the calls
# arraysolve.py makes. Nothing else is called on the array module. Host-side preparation (card ranks, sorting, searchsorted,
# index tables) uses NumPy itself, never CuPy, and the finished arrays are copied to the device with to_device.
# Array members the solvers also use on device arrays: ndarray.astype (also to 'uint16' for compact storage), ndarray.max(axis, keepdims), .reshape, .ravel, .shape, .dtype, basic and integer-array
# indexing, broadcasting arithmetic and comparisons (standard ndarray behaviour in both libraries).

# What the CuPy documentation (v14.1.1 reference pages, the stable memory guide; looked up while writing this) says about every
# CuPy call this code relies on: name -> (signature as documented, one-line description as documented, page).
_DOCS = 'https://docs.cupy.dev/en/v14.1.1/reference/generated/'
CUPY_DOCS = {
    'cupy.absolute': ('cupy.absolute(x, /, out=None, *, casting=\'same_kind\', dtype=None)', 'Elementwise absolute value function.', _DOCS + 'cupy.absolute.html'),
    'cupy.arange': ('cupy.arange(start, stop=None, step=1, dtype=None)', 'Returns an array with evenly spaced values within a given interval.', _DOCS + 'cupy.arange.html'),
    'cupy.asarray': ('cupy.asarray(a, dtype=None, order=None, *, copy=None, blocking=False)', 'Converts an object to array.', _DOCS + 'cupy.asarray.html'),
    'cupy.concatenate': ('cupy.concatenate(tup, axis=0, out=None, *, dtype=None, casting=\'same_kind\')', 'Joins arrays along an axis.', _DOCS + 'cupy.concatenate.html'),
    'cupy.cumsum': ('cupy.cumsum(a, axis=None, dtype=None, out=None)', 'Returns the cumulative sum of an array along a given axis.', _DOCS + 'cupy.cumsum.html'),
    'cupy.maximum': ('cupy.maximum(x1, x2, /, out=None, *, casting=\'same_kind\', dtype=None)', 'Takes the maximum of two arrays elementwise.', _DOCS + 'cupy.maximum.html'),
    'cupy.ones': ('cupy.ones(shape, dtype=float, order=\'C\')', 'Returns a new array of given shape and dtype, filled with ones.', _DOCS + 'cupy.ones.html'),
    'cupy.sum': ('cupy.sum(a, axis=None, dtype=None, out=None, keepdims=False)', 'Returns the sum of an array along given axes.', _DOCS + 'cupy.sum.html'),
    'cupy.take_along_axis': ('cupy.take_along_axis(a, indices, axis)', 'Take values from the input array by matching 1d index and data slices.', _DOCS + 'cupy.take_along_axis.html'),
    'cupy.where': ('cupy.where(condition, x=None, y=None)', 'Return elements, either from x or y, depending on condition.', _DOCS + 'cupy.where.html'),
    'cupy.zeros': ('cupy.zeros(shape, dtype=float, order=\'C\')', 'Returns a new array of given shape and dtype, filled with zeros.', _DOCS + 'cupy.zeros.html'),
    'cupy.asnumpy': ('cupy.asnumpy(a, stream=None, order=\'C\', out=None, *, blocking=True)', 'Returns an array on the host memory from an arbitrary source array.', _DOCS + 'cupy.asnumpy.html'),
    'cupy.float32 / cupy.float64': ('dtype objects', 'Not looked up on a page of their own: used only as the dtype argument of the functions above, which the pages above document as taking a dtype.', _DOCS + 'cupy.zeros.html'),
    'cupy.ndarray.astype / reshape / ravel': ('methods of cupy.ndarray', 'Casts the array to given data type. / Returns an array of a different shape and the same content. / Returns an array flattened into one dimension.', _DOCS + 'cupy.ndarray.html'),
    'cupy.cuda.runtime.getDeviceCount / getDeviceProperties(int device) / memGetInfo / driverGetVersion / runtimeGetVersion / deviceSynchronize':
        ('wrappers of the CUDA Runtime API', 'CuPy wraps CUDA Runtime APIs to provide the native CUDA operations (runtimeGetVersion: the version of the CUDA Runtime statically linked to CuPy); the page lists the functions without further description, so their behaviour is that of the NVIDIA CUDA Runtime API of the same names.', 'https://docs.cupy.dev/en/latest/reference/cuda.html'),
    'cupy.get_default_memory_pool().free_all_blocks() / cupy.get_default_pinned_memory_pool().free_all_blocks()':
        ('pool.free_all_blocks()', 'You can clear the memory pool by calling free_all_blocks (the pool caches allocated blocks; memory is returned to the system only by this call).', 'https://docs.cupy.dev/en/stable/user_guide/memory.html'),
    'cupy.__version__': ('str', 'Not looked up in the reference pages above: read only to record the version in the self-test file, inside a try block that falls back to "unknown".', 'https://docs.cupy.dev/en/stable/'),
}

# Job sizes (modelled work units per iteration, `arrayengine.units_of`) above which an array engine is chosen by Automatic,
# per street. NUMPY_MIN_UNITS is read from the ladder in docs/ARRAY_SOLVER_TIMINGS.md (measured on NumPy here, float64):
# the smallest size measured at which NumPy was faster than pure Python; None = NumPy float64 was slower at every size
# measured on that street (the river: its sums are replicated one by one to match the reference bit for bit), so Automatic
# keeps pure Python there. An explicit choice of NumPy is always honoured.
# The graphics card has no measured value until a self-test has run on a card: the self-test writes its own thresholds
# (per street, None = the card did not beat NumPy there) into gpu-selftest.json.
NUMPY_MIN_UNITS = {'river': None, 'turn': 3.8e4, 'flop': 2.8e6}
GPU_MIN_UNITS_DEFAULT = None


def numpy_min_units(street):
    return NUMPY_MIN_UNITS.get(street, NUMPY_MIN_UNITS['turn'])


class BackendUnavailable(Exception):
    """The engine asked for cannot be used here; the message says why in words meant for the person."""


# --------------------------------------------------------------------------- what is installed
def numpy():
    """The numpy module, or None when it is absent or PHL_NO_NUMPY=1."""
    if os.environ.get(ENV_NO_NUMPY, '') not in ('', '0'):
        return None
    try:
        return import_module('numpy')
    except Exception:                       # absent or broken: the same for our purposes
        return None


def _import_cupy():
    """(module, error text). A module that imports but does not work counts as broken (error set)."""
    if numpy() is None:
        return None, None
    try:
        return import_module('cupy'), None
    except ImportError as exc:
        if getattr(exc, 'name', None) == 'cupy' or 'No module named' in str(exc) and 'cupy' in str(exc):
            return None, None                # simply not installed
        return None, f'CuPy is installed but could not be loaded: {exc}'
    except Exception as exc:                 # a broken install can raise anything
        return None, f'CuPy is installed but could not be loaded ({exc.__class__.__name__}: {exc})'


def _probe_gpu(cp):
    """Device facts and a tiny real computation, or an error text. Never raises."""
    try:
        count = int(cp.cuda.runtime.getDeviceCount())
    except Exception as exc:
        return None, f'CuPy is installed but found no usable CUDA device ({exc.__class__.__name__}: {exc})'
    if count < 1:
        return None, 'CuPy is installed but no CUDA graphics card was found'
    try:
        props = cp.cuda.runtime.getDeviceProperties(0)
        name = props['name']
        name = name.decode() if isinstance(name, (bytes, bytearray)) else str(name)
        free, total = cp.cuda.runtime.memGetInfo()
        check = cp.asarray([1.0, 2.0, 3.0])
        if float(check.sum()) != 6.0:
            return None, 'CuPy is installed but a test sum on the card gave the wrong answer'
        info = {'name': name, 'memory_total': int(total), 'memory_free': int(free),
                'devices': count, 'compute_capability': _capability(props)}
        for key, fn in (('driver_version', 'driverGetVersion'), ('runtime_version', 'runtimeGetVersion')):
            try:
                info[key] = int(getattr(cp.cuda.runtime, fn)())
            except Exception:
                info[key] = None
        return info, None
    except Exception as exc:
        return None, f'CuPy is installed but the card could not be used ({exc.__class__.__name__}: {exc})'


def _capability(props):
    try:
        return f'{props["major"]}.{props["minor"]}'
    except Exception:
        return None


def available():
    """{numpy: version|None, cupy: version|None, gpu: {name, memory_total, memory_free, ...}|None, error: text|None,
    python: version}. Never raises: a present-but-broken CuPy is reported as cupy=None with the reason in `error`."""
    out = {'python': sys.version.split()[0], 'numpy': None, 'cupy': None, 'gpu': None, 'error': None,
           'numpy_disabled_by_env': os.environ.get(ENV_NO_NUMPY, '') not in ('', '0')}
    np = numpy()
    if np is not None:
        try:
            out['numpy'] = str(np.__version__)
        except Exception:
            out['numpy'] = 'unknown'
    cp, error = _import_cupy()
    if error:
        out['error'] = error
        return out
    if cp is None:
        return out
    info, error = _probe_gpu(cp)
    if error:
        out['error'] = error
        return out
    try:
        out['cupy'] = str(cp.__version__)
    except Exception:
        out['cupy'] = 'unknown'
    out['gpu'] = info
    return out


# --------------------------------------------------------------------------- the backend object
def _meminfo_host():
    try:
        with open('/proc/meminfo') as f:
            for line in f:
                if line.startswith('MemAvailable:'):
                    free = int(line.split()[1]) * 1024
                elif line.startswith('MemTotal:'):
                    total = int(line.split()[1]) * 1024
            return free, total
    except (OSError, ValueError, UnboundLocalError):
        pass
    if os.name == 'nt':                       # Windows has no /proc/meminfo and no os.sysconf: ask the system directly
        try:
            import ctypes

            class _Status(ctypes.Structure):
                _fields_ = [('dwLength', ctypes.c_ulong), ('dwMemoryLoad', ctypes.c_ulong), ('ullTotalPhys', ctypes.c_ulonglong),
                            ('ullAvailPhys', ctypes.c_ulonglong), ('ullTotalPageFile', ctypes.c_ulonglong),
                            ('ullAvailPageFile', ctypes.c_ulonglong), ('ullTotalVirtual', ctypes.c_ulonglong),
                            ('ullAvailVirtual', ctypes.c_ulonglong), ('ullAvailExtendedVirtual', ctypes.c_ulonglong)]
            status = _Status()
            status.dwLength = ctypes.sizeof(_Status)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)) and status.ullTotalPhys:
                return int(status.ullAvailPhys), int(status.ullTotalPhys)
        except Exception:
            pass
    try:
        total = os.sysconf('SC_PHYS_PAGES') * os.sysconf('SC_PAGE_SIZE')
        return total // 2, total
    except (ValueError, OSError, AttributeError):
        return 2 * 1024 ** 3, 4 * 1024 ** 3


class Backend:
    """One array library plus the policy around it.

    xp                the module (numpy or cupy); the only thing arraysolve calls array functions on
    asnumpy(a)        a host numpy array (a copy on the GPU)
    to_device(a, dt)  a device array from host data (dtype defaults to the backend's)
    sync()            wait for the device (a no-op on NumPy)
    free()            release cached device memory (the memory pool); a no-op on NumPy
    dtype             xp.float64 or xp.float32; float32 is the default on the GPU, float64 on NumPy
    seed              the one seed everything random in tests and benchmarks derives from (the solvers themselves use
                      no random numbers: CFR+ here is deterministic, so the same inputs and engine give the same bytes)
    """

    def __init__(self, name, xp, np, dtype_name, seed, cupy=None, compact=False):
        self.name, self.xp, self.np, self.cupy = name, xp, np, cupy
        self.compact = compact          # regrets and strategy sums kept as 16-bit integers with a scale per row (float32 arithmetic)
        self.dtype_name = dtype_name
        self.dtype = getattr(xp, dtype_name)
        self.itemsize = 8 if dtype_name == 'float64' else 4
        self.seed = seed
        self.fake = False

    # -- transfers (explicit, so a device copy is never hidden)
    def asnumpy(self, a):
        if self.cupy is not None:
            return self.cupy.asnumpy(a)
        return self.np.asarray(a)

    def to_device(self, a, dtype=None):
        host = self.np.asarray(a)
        return self.xp.asarray(host, dtype=dtype if dtype is not None else (self.dtype if host.dtype.kind == 'f' else None))

    def sync(self):
        if self.cupy is not None:
            self.cupy.cuda.runtime.deviceSynchronize()

    def free(self):
        if self.cupy is not None:
            try:
                self.cupy.get_default_memory_pool().free_all_blocks()
                self.cupy.get_default_pinned_memory_pool().free_all_blocks()
            except Exception:
                pass

    def mem_info(self):
        """(free bytes, total bytes) of the device, or of the computer's memory on NumPy."""
        if self.cupy is not None:
            free, total = self.cupy.cuda.runtime.memGetInfo()
            return int(free), int(total)
        return _meminfo_host()

    def is_oom(self, exc):
        """True for an out-of-memory error of this backend (so a caller can fall back instead of failing)."""
        if isinstance(exc, MemoryError):
            return True
        if self.cupy is not None:
            names = []
            for path in ('cuda.memory.OutOfMemoryError', 'cuda.runtime.CUDARuntimeError'):
                obj = self.cupy
                try:
                    for part in path.split('.'):
                        obj = getattr(obj, part)
                    names.append(obj)
                except AttributeError:
                    continue
            if names and isinstance(exc, tuple(names)):
                return 'memory' in str(exc).lower() or exc.__class__.__name__ == 'OutOfMemoryError'
        return False

    def rng(self, offset=0):
        """A seeded host random generator for tests and benchmarks."""
        import random
        return random.Random(self.seed * 1000003 + offset)

    def describe(self):
        return {'engine': self.name, 'dtype': self.dtype_name, 'seed': self.seed,
                'library': None if self.name == 'numpy' else getattr(self.cupy, '__version__', None),
                'numpy': getattr(self.np, '__version__', None)}


def get(kind='numpy', dtype=None, seed=0, compact=False):
    """A `Backend`. kind: 'numpy', or 'cupy'/'gpu'. dtype: 'float64' or 'float32' (defaults: float64 on NumPy, float32
    on the GPU). Raises BackendUnavailable with a message for the person when it cannot be had."""
    np = numpy()
    if kind in ('cupy', 'gpu'):
        if np is None:
            raise BackendUnavailable('NumPy is not installed, and the graphics card needs it too.')
        cp, error = _import_cupy()
        if cp is None:
            raise BackendUnavailable(error or 'CuPy is not installed. See docs/GPU_SETUP.md.')
        info, error = _probe_gpu(cp)
        if error:
            raise BackendUnavailable(error)
        name = 'cupy'
        dtype = dtype or 'float32'
        xp = cp
    elif kind == 'numpy':
        if np is None:
            raise BackendUnavailable('NumPy is not installed' + (' (it is switched off by PHL_NO_NUMPY).'
                                     if os.environ.get(ENV_NO_NUMPY, '') not in ('', '0') else '.'))
        name, dtype, xp, cp = 'numpy', dtype or 'float64', np, None
    else:
        raise BackendUnavailable(f'Unknown array engine "{kind}"')
    if compact:
        if dtype == 'float64':
            raise BackendUnavailable('Compact storage works with float32 arithmetic, not float64')
        dtype = 'float32'
    if dtype not in ('float64', 'float32'):
        raise BackendUnavailable('The number type must be float64 or float32')
    return Backend(name, xp, np, dtype, seed, cp, compact)


# --------------------------------------------------------------------------- the self-test record
def selftest_path(data_dir):
    return Path(data_dir) / SELFTEST_FILE


def read_selftest(data_dir):
    """The stored self-test report or None (also None when the file is unreadable)."""
    try:
        with open(selftest_path(data_dir), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError, TypeError):
        return None


def selftest_status(data_dir=None, avail=None):
    """{state, text, gpu_ok, min_units}: state is 'not_installed', 'not_run', 'stale', 'failed' or 'passed'.
    The result belongs to the CuPy and driver versions it was run with and stops counting when they change."""
    avail = avail if avail is not None else available()
    if avail['cupy'] is None:
        text = avail['error'] or 'CuPy is not installed (no graphics card engine).'
        return {'state': 'not_installed', 'text': text, 'gpu_ok': False, 'min_units': None}
    report = read_selftest(data_dir) if data_dir else None
    if report is None:
        return {'state': 'not_run', 'text': 'The GPU self-test has not been run on this computer. The GPU is not used until it passes.',
                'gpu_ok': False, 'min_units': None}
    env = report.get('environment') or {}
    now_gpu = avail['gpu'] or {}
    same = (env.get('cupy') == avail['cupy'] and env.get('driver_version') == now_gpu.get('driver_version')
            and env.get('runtime_version') == now_gpu.get('runtime_version') and env.get('name') == now_gpu.get('name'))
    if not same:
        return {'state': 'stale', 'text': 'CuPy, the driver or the card changed since the GPU self-test ran. Run it again; '
                                          'the GPU is not used until it passes.', 'gpu_ok': False, 'min_units': None}
    if not report.get('passed'):
        return {'state': 'failed', 'text': 'The GPU self-test failed: ' + str(report.get('reason') or 'see the report') +
                                           '. The GPU is switched off.', 'gpu_ok': False, 'min_units': None}
    return {'state': 'passed', 'text': 'The GPU self-test passed on this computer.', 'gpu_ok': True,
            'min_units': report.get('threshold_units'), 'finished': report.get('finished')}


def diagnostics(data_dir=None, setting='auto'):
    """Everything the engine setting shows: what is installed, the self-test state and the chosen setting."""
    avail = available()
    return {'setting': setting if setting in SETTINGS else 'auto', 'settings': [{'value': s, 'label': SETTING_LABELS[s]} for s in SETTINGS],
            'available': avail, 'selftest': selftest_status(data_dir, avail),
            'numpy_min_units': dict(NUMPY_MIN_UNITS)}


def resolve(setting, units=None, data_dir=None, avail=None, allow_gpu=True, street='turn'):
    """Which engine runs a job: {engine: 'python'|'numpy'|'gpu', setting, reason, notes}.

    Automatic picks the GPU only when the self-test has passed on this machine (and the plan allows it) and the job is
    bigger than the threshold that self-test measured; else NumPy when it is installed and the job is big enough to
    beat the pure-Python engine (the threshold measured in docs/ARRAY_SOLVER_TIMINGS.md); else pure Python. An explicit
    choice that cannot be honoured raises BackendUnavailable with the reason; it never falls back silently."""
    if setting not in SETTINGS:
        setting = 'auto'
    avail = avail if avail is not None else available()
    status = selftest_status(data_dir, avail)
    notes = []
    if setting == 'python':
        return {'engine': 'python', 'setting': setting, 'reason': 'Pure Python was chosen.', 'notes': notes}
    if setting == 'numpy':
        if avail['numpy'] is None:
            raise BackendUnavailable('NumPy was chosen but it is not installed. Run  python -m pip install numpy')
        return {'engine': 'numpy', 'setting': setting, 'reason': 'NumPy was chosen.', 'notes': notes}
    if setting == 'gpu':
        if not allow_gpu:
            raise BackendUnavailable('Your plan does not include the GPU (or today\'s GPU minutes are used up).')
        if not status['gpu_ok']:
            raise BackendUnavailable('The GPU cannot be used: ' + status['text'])
        return {'engine': 'gpu', 'setting': setting, 'reason': 'The GPU was chosen and its self-test has passed.', 'notes': notes}
    # automatic
    cpu_min = numpy_min_units(street)
    big = cpu_min is not None and (units is None or units >= cpu_min)
    gpu_min = None
    measured = False                                   # the self-test measured the card on this street
    if status['gpu_ok']:
        table = status['min_units']
        if isinstance(table, dict) and street in table:
            gpu_min, measured = table[street], True
        elif isinstance(table, (int, float)) and not isinstance(table, bool):
            gpu_min, measured = table, True
    if allow_gpu and status['gpu_ok'] and (not measured and status['min_units'] is None or measured and gpu_min is not None
                                           and (units is None or units >= gpu_min)):
        return {'engine': 'gpu', 'setting': setting, 'reason': 'Automatic: the GPU self-test passed and this job is big enough to benefit.', 'notes': notes}
    if status['gpu_ok'] and allow_gpu:
        notes.append('The GPU self-test did not measure the GPU faster than NumPy for a job this size, so it runs on the CPU.')
    elif avail['cupy'] is not None:
        notes.append(status['text'])
    if avail['numpy'] is not None and big:
        return {'engine': 'numpy', 'setting': setting, 'reason': 'Automatic: NumPy is installed and this job is big enough to benefit.', 'notes': notes}
    if avail['numpy'] is not None:
        notes.append('Measured on this kind of job, the pure-Python engine is as fast as NumPy, so it runs there.')
    return {'engine': 'python', 'setting': setting, 'reason': 'Automatic: ' + ('NumPy is not installed.' if avail['numpy'] is None
                                                                            else 'NumPy is not faster for this job.'), 'notes': notes}


def now():
    return time()
