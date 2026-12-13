"""PLO river solves the user chose to keep (the "Keep this solve for Drills" box of the PLO river solver).

A kept solve is one JSON file `<out>/plo_solves/<id>.json`: the solver's own answer (every decision, strategy and EV for the
hands the user listed) and the big blind that turns chips into bb. The id is a digest of the inputs, so keeping the same
solve again replaces the same file. The ranges in it are the user's own lists, never a model of what anyone holds.
"""
import hashlib
import json
from pathlib import Path
import re
import time

ID = re.compile(r'[0-9a-f]{16}')
MAX_KEPT = 200
MAX_BYTES = 4_000_000


def _digest(value, n=16):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()[:n]


def title_of(result):
    return f"{result['game_name']} river {' '.join(result['board'])}"


def meta_of(ident, record):
    result = record['result']
    return {'id': ident, 'saved': record['saved'], 'bb': record['bb'], 'game': result['game'], 'game_name': result['game_name'],
            'board': result['board'], 'pot': result['pot'], 'stack': result['stack'], 'title': title_of(result),
            'street': 'river', 'exploitability_pct': result['exploitability']['pct_pot'], 'iterations': result['iterations'],
            'hands': {'oop': len(result['hands'][0]), 'ip': len(result['hands'][1])}}


class PloSolves:
    def __init__(self, root):
        self.dir = Path(root) / 'plo_solves'

    def _path(self, ident):
        if type(ident) is not str or not ID.fullmatch(ident):
            raise ValueError('That is not a kept PLO solve')
        return self.dir / f'{ident}.json'

    def save(self, result, bb):
        if type(bb) is bool or not isinstance(bb, (int, float)) or not 0 < bb <= result['pot'] * 1000:
            raise ValueError('The big blind must be a number above 0 (in the same chips as the pot)')
        key = {k: result[k] for k in ('game', 'board', 'pot', 'stack', 'hands', 'input_weights', 'sizes')}
        key['bb'] = float(bb)
        ident = _digest(key)
        record = {'id': ident, 'saved': time.strftime('%Y-%m-%dT%H:%M:%S'), 'bb': float(bb), 'result': result}
        text = json.dumps(record, separators=(',', ':'))
        if len(text) > MAX_BYTES:
            raise ValueError('That solve is too large to keep')
        self.dir.mkdir(parents=True, exist_ok=True)
        if not self._path(ident).exists() and len(list(self.dir.glob('*.json'))) >= MAX_KEPT:
            raise ValueError(f'{MAX_KEPT} PLO solves are already kept. Delete some first.')
        tmp = self.dir / f'{ident}.tmp'
        tmp.write_text(text, encoding='utf-8')
        tmp.replace(self._path(ident))
        return meta_of(ident, record)

    def get(self, ident):
        path = self._path(ident)
        try:
            return json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            raise ValueError('That kept PLO solve no longer exists') from None

    def list(self):
        out = []
        if self.dir.is_dir():
            for path in self.dir.glob('*.json'):
                try:
                    out.append(meta_of(path.stem, json.loads(path.read_text(encoding='utf-8'))))
                except (OSError, ValueError, KeyError):
                    continue
        return sorted(out, key=lambda m: m['saved'], reverse=True)

    def delete(self, ident):
        try:
            self._path(ident).unlink()
        except FileNotFoundError:
            pass
        return {'deleted': ident}
