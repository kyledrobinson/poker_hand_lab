"""The shipped ranking behind `top N%` in the Omaha range language: four-card PLO hand classes ordered by equity.

WHAT IT IS (and the page says so wherever it is used): the 16,432 four-card hand classes (hands that differ only by
relabelling the suits) ranked by their all-in equity heads-up against one uniformly random four-card hand, over random
five-card boards, high hand only. It is an equity ranking. It is NOT a playability ranking, not solved, and not what any
player should open. Each class carries the standard error of its estimate; classes whose equities are within the error
of each other are in an arbitrary order. The data file `data/omaha_rank_plo4.json` records how it was made (seed, boards,
samples, the largest standard error, build seconds, version); `tools/build_omaha_ranking.py` builds it and can be rerun
on a bigger machine for a smaller error.

File format 1: {format, version, game, label, ..., order: "AK|QJ AK|Q|J ..." (classes, best first), eq: [equity * 10000],
se: [standard error * 100000]}, the two lists in the order of `order`. A class key is the suit holdings of a hand, e.g.
As Ks Qd Jd is 'AK|QJ' (see omaharange.class_key).

`top 20%` means the best classes holding 20% of all 270,725 hands; the class at the cut counts for the fraction of its
hands needed, so a slice of N% of the hands is exactly N% (and neighbouring slices add up).
"""
import json
from pathlib import Path
import threading

DATA = Path(__file__).parent / 'data'
FILES = {'plo': 'omaha_rank_plo4.json'}
LABEL = ('Ranked by all-in equity against one random hand, heads-up, high hand only. This is an equity ranking, not a '
         'playability ranking and not solved; classes whose equities are within the error shown are in an arbitrary order.')
TOTAL = 270725
CLASSES = 16432
_path = {}
_cache, _lock = {}, threading.Lock()


def use(path=None, game='plo'):
    """Point a game at another ranking file (tests, or a rebuilt file); None goes back to the shipped one."""
    with _lock:
        if path is None:
            _path.pop(game, None)
        else:
            _path[game] = Path(path)
        _cache.pop(game, None)


def path_for(game):
    return _path.get(game) or (DATA / FILES[game])


class Ranking:
    def __init__(self, meta, order, eq, se, intervals):
        self.meta, self.order, self.eq, self.se, self._iv = meta, order, eq, se, intervals
        self._pos = {k: i for i, k in enumerate(order)}

    def interval(self, key):
        try:
            return self._iv[key]
        except KeyError:
            raise ValueError(f'the class "{key}" is not in the ranking') from None

    def position(self, key):
        return self._pos[key]

    def describe(self, key):
        i = self._pos.get(key)
        if i is None:
            return None
        a, b = self._iv[key]
        return {'percentile': round((a + b) / 2 * 100, 2), 'equity': self.eq[i] / 10000, 'se': self.se[i] / 100000,
                'rank': i + 1}

    def public_meta(self):
        return {k: v for k, v in self.meta.items() if k not in ('order', 'eq', 'se')}


def load(game):
    """The ranking for a game. Raises ValueError with a plain sentence when there is none."""
    if game not in FILES:
        raise ValueError('There is no equity ranking for this game, so "top N%" cannot be used here')
    with _lock:
        got = _cache.get(game)
    if got is not None:
        return got
    path = path_for(game)
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except FileNotFoundError:
        raise ValueError(f'The equity ranking file ({path.name}) is missing. Build it with: '
                         'python -m poker_lab.tools.build_omaha_ranking') from None
    except (OSError, ValueError):
        raise ValueError(f'The equity ranking file ({path.name}) cannot be read') from None
    from . import omaharange                                  # late: omaharange imports this module
    try:
        order = data['order'].split(' ')
        eq, se = data['eq'], data['se']
        if data.get('format') != 1 or not len(order) == len(eq) == len(se) == CLASSES:
            raise KeyError('shape')
        iv, start = {}, 0
        for key in order:
            size = omaharange.class_size(omaharange.parse_class_key(key))
            iv[key] = (start / TOTAL, (start + size) / TOTAL)
            start += size
        if start != TOTAL or len(iv) != CLASSES:
            raise KeyError('classes')
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ValueError(f'The equity ranking file ({path.name}) is not in the expected form') from None
    meta = {k: v for k, v in data.items() if k not in ('order', 'eq', 'se')}
    out = Ranking(meta, order, eq, se, iv)
    with _lock:
        _cache[game] = out
    return out
