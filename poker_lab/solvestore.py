"""Compact on-disk storage of a solve's strategies (docs/SOLVER_STORAGE_TIMINGS.md, stage 3b).

A stored solve keeps the engine's regrets and strategy sums as rows of numbers (the same rows for every engine, see
`solveengine.state_rows`). Format 1 is those rows as float64 inside a gzip stream: exact, so a solve resumes bit for bit. Format 2 is the
same gzip stream (so the file name, the header line and `gzip.open` all keep working) with every row quantised:

    header line (JSON): the format-1 keys plus  "format": 2, "quant": {...what was measured when it was written...}
    per row:  1 byte kind   0 raw float64 (a row with a negative or non-finite value: nothing is lost)
                            1 all zero (nothing else follows)
                            16 sixteen-bit codes      8 eight-bit codes
              8 bytes       the row's scale, a float64 (kinds 16 and 8 only)
              n codes       row value = code * scale; code = round(value / scale), scale = the row's largest value / 65535 (or / 255);
                            sixteen-bit codes are written as two byte planes (all high bytes, then all low bytes), which deflates better

The stated bounds (tests/test_solvertactics.py checks them on every save):
  * sixteen-bit: no value is off by more than 1/131070 of its row's largest value (half a code step);
  * eight-bit: used for a row only when the measured largest error on that row is under 0.1% of the row's mean value (so a row of
    near-identical values can use it, any row with spread cannot); its error is at most 1/510 of the row's
    largest value. Every other row stays sixteen-bit.
A solve written this way continues from where it stopped but not bit for bit (the numbers moved by at most the bounds above).
Everything here is the standard library; NumPy, when it is installed, only makes the quantising faster (the same IEEE operations, so the
same codes).
"""
import gzip
import queue
import sys
import threading
from array import array
from math import isfinite

FORMAT = 2
STEP16, STEP8 = 65535.0, 255.0
BOUND_16 = 1.0 / (2 * STEP16)                      # largest error of a sixteen-bit row, as a share of the row's largest value
BOUND_8 = 1.0 / (2 * STEP8)
EIGHT_BIT_RULE = 0.001                             # eight-bit only when its measured largest error is under this share of the row's mean (measured: docs/SOLVER_STORAGE_TIMINGS.md)
RAW, ZERO, Q16, Q8 = 0, 1, 16, 8
_BIG = sys.byteorder == 'big'
_SLACK = 1.0 + 1e-9                                # float arithmetic in the bound test

try:
    import numpy as _np
except ImportError:                                # the pure-Python path gives the same codes
    _np = None


class StoreError(ValueError):
    pass


GZIP_LEVEL = 1                                     # measured on a 117 MB body (tests/test_solvertactics.py has the numbers): level 1 is the fastest, 1.3% bigger than 6; level 9 is slower and not smaller


class ThreadedGzip:
    """A write-only file that gzips on a second thread (zlib lets go of the interpreter lock), so the next rows are encoded while the last
    ones are compressed. The bytes are those a plain `gzip.GzipFile` of the same level writes. `close()` finishes the member (not `fileobj`) and
    raises what went wrong on the thread; call it on every way out."""

    def __init__(self, fileobj, level=GZIP_LEVEL):
        self._gz = gzip.GzipFile(fileobj=fileobj, mode='wb', compresslevel=level)
        self._queue = queue.Queue(maxsize=4)
        self._error = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            blob = self._queue.get()
            if blob is None:
                return
            if self._error is None:
                try:
                    self._gz.write(blob)
                except BaseException as exc:
                    self._error = exc

    def write(self, blob):
        if self._error is not None:
            raise self._error
        self._queue.put(bytes(blob))
        return len(blob)

    def close(self):
        self._queue.put(None)
        self._thread.join()
        try:
            self._gz.close()
        finally:
            if self._error is not None:
                raise self._error


def _codes(values, scale, top):
    """Round-to-nearest codes of non-negative `values` (floor(v / scale + 0.5), capped at `top`)."""
    if _np is not None and len(values) > 64:
        a = _np.frombuffer(values, dtype=_np.float64) if isinstance(values, array) else _np.asarray(values, dtype=_np.float64)
        c = _np.floor(a / scale + 0.5)
        _np.minimum(c, top, out=c)
        return c.astype(_np.uint32).tolist()
    out = []
    for v in values:
        c = int(v / scale + 0.5)
        out.append(top if c > top else c)
    return out


def encode_row(values, allow8=False):
    """(bytes, kind, largest relative error) for one row of floats."""
    n = len(values)
    if n == 0:
        return bytes([ZERO]), ZERO, 0.0
    lo, hi = min(values), max(values)
    if lo < 0 or not isfinite(hi) or not isfinite(lo):
        a = array('d', values)
        if _BIG:
            a.byteswap()
        return bytes([RAW]) + a.tobytes(), RAW, 0.0
    if hi == 0:
        return bytes([ZERO]), ZERO, 0.0
    mean = sum(values) / n
    if allow8:
        scale = hi / STEP8
        codes = _codes(values, scale, 255)
        err = max(abs(v - c * scale) for v, c in zip(values, codes))
        if err < EIGHT_BIT_RULE * mean:
            return bytes([Q8]) + array('d', [scale]).tobytes() + bytes(codes), Q8, err / hi
    scale = hi / STEP16
    codes = _codes(values, scale, 65535)
    err = max(abs(v - c * scale) for v, c in zip(values, codes))
    raw = array('H', codes)
    if _BIG:
        raw.byteswap()
    b = raw.tobytes()
    head = bytes([Q16]) + array('d', [scale]).tobytes()
    return head + b[1::2] + b[0::2], Q16, err / hi


BATCH_VALUES = 1 << 20                              # values collected from consecutive NumPy rows before one vectorised encode


def _encode_batch(rows):
    """(bytes, counts, largest relative error) for a list of float64 NumPy rows, the same bytes and numbers `encode_row` gives row by row
    (sixteen-bit codec only): the codes, scales and errors are found for every row in a few array passes instead of a Python loop."""
    np = _np
    m = len(rows)
    n = np.fromiter((len(r) for r in rows), dtype=np.int64, count=m)
    counts = {Q16: 0, Q8: 0, ZERO: 0, RAW: 0}
    kind = np.full(m, ZERO, dtype=np.int64)
    scale = np.zeros(m, dtype=np.float64)
    err_rel = 0.0
    full = np.nonzero(n > 0)[0]
    q = full[:0]
    if len(full):
        flat = np.concatenate([rows[i] for i in full])
        nf = n[full]
        starts = np.zeros(len(full), dtype=np.int64)
        np.cumsum(nf[:-1], out=starts[1:])
        lo, hi = np.minimum.reduceat(flat, starts), np.maximum.reduceat(flat, starts)
        raw = ~((lo >= 0) & np.isfinite(hi) & np.isfinite(lo))
        zero = ~raw & (hi == 0)
        isq = ~raw & ~zero
        kind[full[raw]] = RAW
        q = full[isq]
        if len(q):
            vals = flat if isq.all() else flat[np.repeat(isq, nf)]
            nq, hq = nf[isq], hi[isq]
            sq = hq / STEP16
            scale[q], kind[q] = sq, Q16
            per = np.repeat(sq, nq)
            codes = np.floor(vals / per + 0.5)
            np.minimum(codes, 65535, out=codes)
            codes = codes.astype(np.uint32)
            qstarts = np.zeros(len(q), dtype=np.int64)
            np.cumsum(nq[:-1], out=qstarts[1:])
            err = np.maximum.reduceat(np.abs(vals - codes * per), qstarts)
            err_rel = float((err / hq).max())
    size = np.where(kind == Q16, 9 + 2 * n, np.where(kind == RAW, 1 + 8 * n, 1))
    off = np.zeros(m, dtype=np.int64)
    np.cumsum(size[:-1], out=off[1:])
    out = np.empty(int(size.sum()), dtype=np.uint8)
    out[off] = kind
    if len(q):
        oq = off[q]
        out[(oq + 1)[:, None] + np.arange(8)] = scale[q].astype(np.float64).view(np.uint8).reshape(-1, 8)     # the scale in native byte order, as `array('d')` writes it
        r = np.repeat(np.arange(len(q)), nq)
        hi_pos = oq[r] + 9 + (np.arange(len(vals)) - qstarts[r])
        out[hi_pos] = codes >> 8                                  # byte planes: all high bytes, then all low bytes
        out[hi_pos + nq[r]] = codes & 255
    for i in np.nonzero(kind == RAW)[0]:
        out[off[i] + 1:off[i] + 1 + 8 * n[i]] = np.frombuffer(rows[i].astype('<f8').tobytes(), dtype=np.uint8)
    for k, key in ((Q16, 'rows16'), (ZERO, 'rows0'), (RAW, 'rowsraw')):
        counts[key] = int((kind == k).sum())
    return out.tobytes(), counts, err_rel


def write_rows(f, rows, codec='q16'):
    """Write `rows` (float lists / arrays) quantised to `f`. Returns {'codec', 'rows16', 'rows8', 'rows0', 'rowsraw', 'max_rel_error'}.
    With NumPy and the sixteen-bit codec, consecutive float64 NumPy rows are encoded together (`_encode_batch`: identical bytes)."""
    if codec not in ('q16', 'q8'):
        raise StoreError('The storage codec must be q16 or q8')
    stats = {'codec': codec, 'rows16': 0, 'rows8': 0, 'rows0': 0, 'rowsraw': 0, 'max_rel_error': 0.0,
             'bound_16': BOUND_16, 'bound_8_rule': f'under {EIGHT_BIT_RULE:.0%} of the row mean'}
    batch, held = [], 0

    def flush():
        nonlocal batch, held
        if batch:
            blob, counts, err = _encode_batch(batch)
            f.write(blob)
            for key in ('rows16', 'rows0', 'rowsraw'):
                stats[key] += counts[key]
            if err > stats['max_rel_error']:
                stats['max_rel_error'] = err
            batch, held = [], 0

    for row in rows:
        if _np is not None and codec == 'q16' and type(row) is _np.ndarray and row.dtype == _np.float64 and row.ndim == 1:
            batch.append(row)
            held += len(row)
            if held >= BATCH_VALUES:
                flush()
            continue
        flush()
        blob, kind, err = encode_row(row, codec == 'q8')
        f.write(blob)
        stats[{Q16: 'rows16', Q8: 'rows8', ZERO: 'rows0', RAW: 'rowsraw'}[kind]] += 1
        if err > stats['max_rel_error']:
            stats['max_rel_error'] = err
    flush()
    return stats


def read_rows(f, template):
    """The rows (new float64 arrays) of a format-2 stream; `template` gives the row lengths (ints or sized rows)."""
    out = []
    for row in template:
        n = row if isinstance(row, int) else len(row)
        out.append(_read_row(f, n))
    if f.read(1):
        raise StoreError('The saved solve does not match these inputs')
    return out


def _take(f, size):
    data = f.read(size)
    if len(data) != size:
        raise StoreError('The saved solve is cut short')
    return data


def _read_row(f, n):
    kind = _take(f, 1)[0]
    if kind == ZERO:
        return array('d', bytes(8 * n))
    if kind == RAW:
        a = array('d')
        a.frombytes(_take(f, 8 * n))
        if _BIG:
            a.byteswap()
        return a
    scale_a = array('d')
    scale_a.frombytes(_take(f, 8))
    if _BIG:
        scale_a.byteswap()
    scale = scale_a[0]
    if kind == Q8:
        codes = _take(f, n)
        return array('d', [c * scale for c in codes])
    if kind == Q16:
        planes = _take(f, 2 * n)
        raw = bytearray(2 * n)
        raw[1::2], raw[0::2] = planes[:n], planes[n:]
        a = array('H')
        a.frombytes(bytes(raw))
        if _BIG:
            a.byteswap()
        return array('d', [c * scale for c in a])
    raise StoreError('The saved solve uses a storage format this version does not know')


def error_of(original, restored):
    """Largest |original - restored| over every row, as a share of that row's largest value (0 for a row of zeros)."""
    worst = 0.0
    for a, b in zip(original, restored):
        hi = max(a) if len(a) else 0.0
        if hi > 0 and isfinite(hi):
            worst = max(worst, max(abs(x - y) for x, y in zip(a, b)) / hi)
    return worst
