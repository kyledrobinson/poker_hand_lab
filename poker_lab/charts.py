"""Preflop reference charts: the user's own ranges for fixed spots, saved to a folder on this computer.

HONESTY: nothing in this module is solver output. A chart set holds ranges the user painted or typed, or ranges
built by a stated rule from the all-in equity table (see `template`). Full preflop Hold'em is not solved here.

A chart set is {id, name, game: "nlhe", table, stack_bb, notes, use, revision, charts: [...]}.
A chart is {spot, actions: {action: {class: weight}}, origin?}. Per hand class the action weights add up to at
most 1; whatever is left over is a fold. Sets are saved to `<out>/charts/<id>/charts.json`. Nothing is deleted.
"""
from datetime import datetime, timezone
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

from . import pushfold
from .ranges import CLASSES, CLASS_SET, RANKS, combos_of, format_range, parse_range

GAME = 'nlhe'
FORMAT = 1
ID = re.compile(r'[a-z0-9-]{1,48}')
MAX_NAME, MAX_NOTES, MAX_RULE, MAX_KEY_LABEL = 60, 2000, 400, 300
STACK_RANGE = (2, 500)
RIVER_LIMIT = 250
EPS = 1e-9
HONEST = ('These are your own reference charts. Nothing here was solved; '
          'full preflop Hold\'em is not solved on this site.')

# table size -> positions in preflop acting order (the blinds act last)
TABLES = {
    'heads-up': ['btn', 'bb'],
    '6-max': ['utg', 'hj', 'co', 'btn', 'sb', 'bb'],
    '9-max': ['utg', 'utg1', 'utg2', 'mp', 'hj', 'co', 'btn', 'sb', 'bb'],
}
LABELS = {'btn': 'BTN', 'bb': 'BB', 'sb': 'SB', 'utg': 'UTG', 'utg1': 'UTG+1', 'utg2': 'UTG+2', 'mp': 'MP',
          'hj': 'HJ', 'co': 'CO'}
HU_LABELS = {'btn': 'BTN/SB'}
GROUPS = ('Opening', 'Facing an open', 'Facing a 3-bet', 'Big blind defence')
# the position names the Hands tab uses (hands.positions) -> chart positions, by number of players at the table
HANDS_LABELS = {
    2: {'SB/BTN': 'btn', 'BB': 'bb'},
    6: {'UTG': 'utg', 'MP': 'hj', 'CO': 'co', 'BTN': 'btn', 'SB': 'sb', 'BB': 'bb'},
    9: {'UTG': 'utg', 'UTG1': 'utg1', 'UTG2': 'utg2', 'MP': 'mp', 'HJ': 'hj', 'CO': 'co', 'BTN': 'btn',
        'SB': 'sb', 'BB': 'bb'},
}
SEATS = {'heads-up': 2, '6-max': 6, '9-max': 9}


def _label(table, pos):
    return (HU_LABELS if table == 'heads-up' else LABELS).get(pos) or LABELS[pos]


@lru_cache(maxsize=None)
def spots(table):
    """The fixed list of spots for a table size: [{id, group, label, actions, hero, villain}]."""
    if table not in TABLES:
        raise ValueError('table must be one of: ' + ', '.join(TABLES))
    pos = TABLES[table]
    name = lambda p: _label(table, p)
    out = []
    for p in pos[:-1]:                                   # everyone but the big blind can open
        out.append({'id': f'open-{p}', 'group': GROUPS[0], 'label': f'{name(p)} opens', 'actions': ['raise'],
                    'hero': p, 'villain': None})
    for i, opener in enumerate(pos[:-1]):                # hero acts after the opener (the big blind has its own group)
        for hero in pos[i + 1:-1]:
            out.append({'id': f'vs-open-{hero}-{opener}', 'group': GROUPS[1],
                        'label': f'{name(hero)} facing an open from {name(opener)}',
                        'actions': ['3-bet', 'call'], 'hero': hero, 'villain': opener})
    for i, opener in enumerate(pos[:-1]):
        for bettor in pos[i + 1:]:
            out.append({'id': f'vs-3bet-{opener}-{bettor}', 'group': GROUPS[2],
                        'label': f'{name(opener)} (opened) facing a 3-bet from {name(bettor)}',
                        'actions': ['4-bet', 'call'], 'hero': opener, 'villain': bettor})
    for opener in pos[:-1]:
        out.append({'id': f'bb-vs-{opener}', 'group': GROUPS[3], 'label': f'BB defence against a {name(opener)} open',
                    'actions': ['3-bet', 'call'], 'hero': 'bb', 'villain': opener})
    return out


@lru_cache(maxsize=None)
def spot_index(table):
    return {s['id']: s for s in spots(table)}


def catalog():
    """What the page needs to build its pickers: every table size with its positions and spots."""
    return {t: {'seats': SEATS[t], 'positions': [{'id': p, 'label': _label(t, p)} for p in TABLES[t]],
                'spots': spots(t)} for t in TABLES}


# ---------- validation ----------
def _number(value, what, low, high):
    if type(value) not in (int, float) or value != value or not low <= value <= high:
        raise ValueError(f'{what} must be a number from {low:g} to {high:g}')
    return value


def _text(value, what, limit, required=False):
    if type(value) is not str:
        raise ValueError(f'{what} must be text')
    value = value.strip() if required else value
    if required and not value:
        raise ValueError(f'{what} cannot be empty')
    if len(value) > limit:
        raise ValueError(f'{what} can be at most {limit} characters')
    if any(ord(ch) < 32 and ch not in '\n\t' for ch in value):
        raise ValueError(f'{what} contains characters that cannot be saved')
    return value


def _range(value, what):
    """{class: weight} -> a cleaned copy (weights rounded to 4 places, zeros dropped). Raises ValueError."""
    if type(value) is not dict:
        raise ValueError(f'{what} must be a range of hand classes')
    out = {}
    for name, weight in value.items():
        if name not in CLASS_SET:
            raise ValueError(f'{what}: "{name}" is not a hand class')
        if type(weight) not in (int, float) or weight != weight:
            raise ValueError(f'{what}: the weight of {name} must be a number')
        if not 0 <= weight <= 1:
            raise ValueError(f'{what}: the weight of {name} is {weight:g}; it must be between 0 and 1')
        weight = round(float(weight), 4)
        if weight > 0:
            out[name] = weight
    return out


def _origin(value):
    if value is None:
        return None
    if type(value) is not dict or value.get('kind') != 'template':
        raise ValueError('origin must describe a template')
    pct = value.get('pct', {})
    if type(pct) is not dict or not all(type(k) is str and type(v) in (int, float) and 0 <= v <= 100
                                        for k, v in pct.items()):
        raise ValueError('origin pct must give a percentage for each action')
    return {'kind': 'template', 'rule': _text(value.get('rule', ''), 'origin rule', MAX_RULE),
            'pct': {k: v for k, v in pct.items()}, 'edited': bool(value.get('edited', False))}


def validate_chart(table, chart):
    if type(chart) is not dict:
        raise ValueError('each chart must be an object')
    index = spot_index(table)
    spot = chart.get('spot')
    if type(spot) is not str or spot not in index:
        raise ValueError(f'"{spot}" is not a spot at a {table} table')
    allowed = index[spot]['actions']
    given = chart.get('actions', {})
    if type(given) is not dict:
        raise ValueError(f'{spot}: actions must be an object')
    unknown = [a for a in given if a not in allowed]
    if unknown:
        raise ValueError(f'{spot}: "{unknown[0]}" is not an action here (use {", ".join(allowed)})')
    actions = {a: _range(given.get(a, {}), f'{spot} {a}') for a in allowed}
    for name in CLASSES:
        total = sum(actions[a].get(name, 0) for a in allowed)
        if total > 1 + EPS:
            raise ValueError(f'{spot}: the actions for {name} add up to {total:.0%}; they cannot be more than 100% '
                             '(the rest is a fold)')
    out = {'spot': spot, 'actions': actions}
    origin = _origin(chart.get('origin'))
    if origin:
        out['origin'] = origin
    return out


def validate_set(data):
    """A chart set from outside (a request or a file), checked and cleaned. Raises ValueError."""
    if type(data) is not dict:
        raise ValueError('A chart set must be an object')
    table = data.get('table')
    if table not in TABLES:
        raise ValueError('table must be one of: ' + ', '.join(TABLES))
    if data.get('game', GAME) != GAME:
        raise ValueError('Only No-Limit Hold\'em charts are supported')
    stack = _number(data.get('stack_bb'), 'stack_bb', *STACK_RANGE)
    charts, seen = [], set()
    given = data.get('charts', [])
    if type(given) is not list:
        raise ValueError('charts must be a list')
    for chart in given:
        clean = validate_chart(table, chart)
        if clean['spot'] in seen:
            raise ValueError(f'The spot {clean["spot"]} appears twice')
        seen.add(clean['spot'])
        if any(clean['actions'].values()) or clean.get('origin'):
            charts.append(clean)
    charts.sort(key=lambda c: [s['id'] for s in spots(table)].index(c['spot']))
    out = {'name': _text(data.get('name'), 'The name', MAX_NAME, required=True), 'game': GAME, 'table': table,
           'stack_bb': stack, 'notes': _text(data.get('notes', ''), 'The notes', MAX_NOTES),
           'use': bool(data.get('use', False)), 'charts': charts}
    key_label = _text(data.get('key_label', ''), 'The answer-key label', MAX_KEY_LABEL)
    if key_label:                                            # set by the ICM shove-or-fold tool: what the answer key is, in words, for Drills
        out['key_label'] = key_label
    return out


# ---------- text import and export ----------
def export_action(chart_set, spot, action):
    """One action's range as range notation."""
    chart = _find(chart_set, spot)
    return format_range(chart['actions'].get(action, {})) if chart else ''


def import_action(chart_set, spot, action, text):
    """Set one action's range from range notation. The other actions of the spot are scaled down where a hand
    would otherwise add up to more than 100%. Returns the changed chart set (a copy). Raises ValueError."""
    table = chart_set['table']
    allowed = spot_index(table).get(spot)
    if not allowed or action not in allowed['actions']:
        raise ValueError(f'"{spot}" / "{action}" is not a spot and action at a {table} table')
    rng = _range(parse_range(text), f'{spot} {action}')
    out = json.loads(json.dumps(chart_set))
    extras = {k: out[k] for k in ('id', 'revision', 'updated') if k in out}
    chart = _find(out, spot)
    if chart is None:
        chart = {'spot': spot, 'actions': {a: {} for a in allowed['actions']}}
        out['charts'].append(chart)
    chart['actions'][action] = rng
    for name, w in rng.items():
        others = [a for a in allowed['actions'] if a != action and chart['actions'][a].get(name)]
        rest = sum(chart['actions'][a][name] for a in others)
        if rest + w > 1 + EPS:
            for a in others:
                chart['actions'][a][name] = round(chart['actions'][a][name] * (1 - w) / rest, 4)
                if chart['actions'][a][name] <= 0:
                    del chart['actions'][a][name]
    return {**validate_set(out), **extras}


# ---------- lookups ----------
def _find(chart_set, spot):
    return next((c for c in chart_set.get('charts', []) if c['spot'] == spot), None)


def lookup(chart_set, spot, hand_class):
    """{action: weight} for one hand class in one spot, with the leftover as 'fold'. None when the user has
    not filled in anything for that spot (an empty chart is not the same as 'always fold')."""
    if hand_class not in CLASS_SET:
        raise ValueError(f'"{hand_class}" is not a hand class')
    if spot not in spot_index(chart_set['table']):
        raise ValueError(f'"{spot}" is not a spot at a {chart_set["table"]} table')
    chart = _find(chart_set, spot)
    if chart is None or not any(chart['actions'].values()):
        return None
    out = {a: chart['actions'].get(a, {}).get(hand_class, 0.0) for a in spot_index(chart_set['table'])[spot]['actions']}
    out['fold'] = max(0.0, round(1 - sum(out.values()), 4))
    return out


def chart_ranges(chart_set, spot):
    """{action: {class: weight}} for a whole spot, or None when nothing is filled in."""
    if spot not in spot_index(chart_set['table']):
        raise ValueError(f'"{spot}" is not a spot at a {chart_set["table"]} table')
    chart = _find(chart_set, spot)
    if chart is None or not any(chart['actions'].values()):
        return None
    return {a: dict(r) for a, r in chart['actions'].items()}


# ---------- templates: ranked by all-in equity against a random hand ----------
@lru_cache(maxsize=1)
def ranking():
    """Hand classes best to worst by all-in equity against a random hand, from data/preflop_equity.json.
    Returns [(class, equity_vs_random, combos)]."""
    data = pushfold.table()
    out = []
    for i, name in enumerate(data['classes']):
        weights = data['weights'][i]
        out.append((name, sum(w * e for w, e in zip(weights, data['equity'][i])) / sum(weights), combos_of(name)))
    out.sort(key=lambda row: (-row[1], CLASSES.index(row[0])))
    return out


def _cut(target):
    """How many of the best classes bring the combo total closest to `target` combos (a tie takes fewer)."""
    best, total, best_gap = 0, 0, abs(target)
    for k, (_, _, combos) in enumerate(ranking(), 1):
        total += combos
        gap = abs(total - target)
        if gap < best_gap:
            best, best_gap = k, gap
    return best


def _percent(value, what):
    return _number(value, what, 0, 100)


def template_rule(actions, pcts):
    """The sentence that says exactly how a template was built."""
    parts, start = [], 0.0
    for a, p in zip(actions, pcts):
        if not p:
            continue
        parts.append(f'{a}: top {p:g}% of hands' if start == 0 else f'{a}: the next {p:g}% (hands ranked {start:g}% to {start + p:g}%)')
        start += p
    if not parts:
        return 'Template: nothing selected (every percentage was 0).'
    return ('Template: hands ranked by all-in equity against a random hand (from data/preflop_equity.json); '
            + '; '.join(parts) + '. Whole hand classes only. It ignores position, stack depth and what anyone else does.')


def template(table, stack_bb, pct_by_spot):
    """Equity-ranked template charts. pct_by_spot is {spot: pct | {action: pct}}: each action takes the next band of
    the ranking, in the order the spot lists its actions (a bare number is the first action). Returns the list
    of charts to merge into a set; each carries its rule in `origin`. Raises ValueError."""
    if table not in TABLES:
        raise ValueError('table must be one of: ' + ', '.join(TABLES))
    _number(stack_bb, 'stack_bb', *STACK_RANGE)
    if type(pct_by_spot) is not dict or not pct_by_spot:
        raise ValueError('pct_by_spot must give a percentage for at least one spot')
    index, ranked, out = spot_index(table), ranking(), []
    for spot, given in pct_by_spot.items():
        if spot not in index:
            raise ValueError(f'"{spot}" is not a spot at a {table} table')
        actions = index[spot]['actions']
        if type(given) in (int, float):
            given = {actions[0]: given}
        if type(given) is not dict or not given:
            raise ValueError(f'{spot}: give a percentage for each action')
        for a in given:
            if a not in actions:
                raise ValueError(f'{spot}: "{a}" is not an action here')
        pcts = [_percent(given.get(a, 0), f'{spot} {a} %') for a in actions]
        if sum(pcts) > 100 + EPS:
            raise ValueError(f'{spot}: the percentages add up to {sum(pcts):g}%, more than 100%')
        start, built = 0.0, {}
        for a, p in zip(actions, pcts):
            lo, hi = _cut(start / 100 * 1326), _cut((start + p) / 100 * 1326)
            built[a] = {name: 1.0 for name, _, _ in ranked[lo:hi]}
            start += p
        out.append({'spot': spot, 'actions': built,
                    'origin': {'kind': 'template', 'rule': template_rule(actions, pcts),
                               'pct': {a: p for a, p in zip(actions, pcts)}, 'edited': False}})
    return out


# ---------- the river: which spots did a replayed hand's preflop action pass through? ----------
def river_spots(table, preflop, players):
    """Map a hand's preflop action onto chart spots for the two players who are left, or None.

    `preflop` is [{position, action}] in order (positions as the Hands tab names them, actions fold/check/call/
    bet/raise/all-in); `players` is every seat's position at the table. Only two plain lines are mapped:
      one open-raise called by one player (everyone else folds), and
      one open-raise, one 3-bet, and the opener calls (everyone else folds).
    Anything else (limps, cold calls, a 4-bet, a preflop all-in, a table whose size differs from the chart set's)
    returns None. Result: {'reason'?, 'players': {position: {spot, action}}}."""
    seats = SEATS.get(table)
    ids = HANDS_LABELS.get(len(players)) if seats == len(players) else None
    if not ids:
        return None
    try:
        steps = [(ids[s['position']], s['action']) for s in preflop]
    except (KeyError, TypeError):
        return None
    raises = [(p, i) for i, (p, a) in enumerate(steps) if a in ('raise', 'bet')]
    if any(a == 'all-in' for _, a in steps) or not 1 <= len(raises) <= 2:
        return None
    first = raises[0][1]
    if any(a != 'fold' for _, a in steps[:first]):
        return None                                                    # a limp or check before the raise
    opener = raises[0][0]
    calls = [(p, i) for i, (p, a) in enumerate(steps) if a in ('call', 'check')]
    if len(raises) == 1:
        if len(calls) != 1 or calls[0][1] < first or calls[0][0] == opener:
            return None
        caller = calls[0][0]
        pair = {opener: ('open-' + opener, 'raise'),
                caller: (('bb-vs-' + opener) if caller == 'bb' else f'vs-open-{caller}-{opener}', 'call')}
    else:
        bettor = raises[1][0]
        if bettor == opener or len(calls) != 1 or calls[0][0] != opener or calls[0][1] < raises[1][1]:
            return None
        pair = {opener: (f'vs-3bet-{opener}-{bettor}', 'call'),
                bettor: (('bb-vs-' + opener) if bettor == 'bb' else f'vs-open-{bettor}-{opener}', '3-bet')}
    index = spot_index(table)
    if any(spot not in index for spot, _ in pair.values()):
        return None
    labels = {v: k for k, v in ids.items()}
    return {'players': {labels[p]: {'spot': spot, 'action': action} for p, (spot, action) in pair.items()}}


def _live(name, blocked):
    """How many of a class's combos survive the board cards."""
    if not blocked:
        return combos_of(name)
    hi, lo = name[0], name[1]
    suits = 'cdhs'
    if hi == lo:
        pairs = [(hi + a, hi + b) for i, a in enumerate(suits) for b in suits[i + 1:]]
    else:
        pairs = [(hi + a, lo + b) for a in suits for b in suits if (name[2] == 's') == (a == b)]
    return sum(1 for x, y in pairs if x not in blocked and y not in blocked)


def cap_range(rng, board, limit=RIVER_LIMIT):
    """Cut a range down so that no more than `limit` combos survive the board: the classes with the biggest
    weights stay, ties keep the stronger hand (all-in equity against a random hand). Returns (range, dropped)."""
    blocked = set(board or [])
    strength = {name: i for i, (name, _, _) in enumerate(ranking())}
    kept, total, dropped = {}, 0, 0
    for name in sorted(rng, key=lambda n: (-rng[n], strength[n])):
        n = _live(name, blocked)
        if not n:
            kept[name] = rng[name]           # blocked by the board: it adds no combos
        elif total + n <= limit:
            kept[name] = rng[name]
            total += n
        else:
            dropped += 1
    return kept, dropped


ENGINE_LIMITS = {'river': RIVER_LIMIT, 'turn': 150, 'flop': 60}      # combos per player after the board; = solveengine.MAX_COMBOS


def source_label(name, spot_label, action):
    """The one sentence every solver tool uses to say where a starting range came from."""
    return f"Starting range from your chart '{name}' ({spot_label}, {action})"


def left_out_note(dropped, limit):
    """What to say when `dropped` hand types had to be left out to stay under an engine's combo limit ('' when none)."""
    if not dropped:
        return ''
    return (f'{dropped} hand type{" with the smallest weight was" if dropped == 1 else "s with the smallest weights were"} '
            f'left out to stay under the {limit}-combo limit.')


def prefill_ranges(chart_set, preflop, players, board, live=None, limit=RIVER_LIMIT):
    """THE shared chart prefill for every Hold'em solver (river tool, turn tool, Solve this hand on any street).

    The two players' starting ranges from a chart set, or {'found': False, 'reason'}. Each range is capped to `limit`
    combos after the board by weight (ties keep the stronger hand). Result: {'found': True, 'limit', 'players':
    {position: {spot, spot_label, action, range, dropped, label, note}}} where `label` is the "Starting range from
    your chart ..." sentence and `note` says how many hand types were left out ('' when none)."""
    mapped = river_spots(chart_set['table'], preflop, players)
    if mapped is None or (live is not None and set(live) != set(mapped['players'])):
        return {'found': False, 'reason': 'This hand\'s preflop action does not match a spot in the chart set.'}
    out = {}
    for position, step in mapped['players'].items():
        ranges = chart_ranges(chart_set, step['spot'])
        rng = ranges.get(step['action']) if ranges else None
        info = spot_index(chart_set['table'])[step['spot']]
        if not rng:
            return {'found': False, 'reason': f'Nothing is filled in for "{info["label"]}", {step["action"]}.'}
        capped, dropped = cap_range(rng, board, limit)
        out[position] = {'spot': step['spot'], 'spot_label': info['label'], 'action': step['action'],
                         'range': capped, 'dropped': dropped,
                         'label': source_label(chart_set['name'], info['label'], step['action']),
                         'note': left_out_note(dropped, limit)}
    return {'found': True, 'limit': limit, 'players': out}


def river_ranges(chart_set, preflop, players, board, live=None, limit=RIVER_LIMIT):
    """Kept name: the river tool's call of `prefill_ranges`."""
    return prefill_ranges(chart_set, preflop, players, board, live, limit)


# ---------- the library ----------
def _slug(name):
    slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:36].strip('-')
    return slug or 'charts'


class ChartLibrary:
    """Chart sets saved under `<root>/charts/<id>/charts.json`. Nothing is ever deleted by this class."""

    def __init__(self, root):
        self.root = Path(root) / 'charts'

    def _dir(self, ident):
        if type(ident) is not str or not ID.fullmatch(ident):
            raise ValueError('That is not a chart set id')
        path = (self.root / ident).resolve()
        if path.parent != self.root.resolve():
            raise ValueError('That is not a chart set id')
        return path

    def _read(self, ident):
        path = self._dir(ident) / 'charts.json'
        try:
            data = json.loads(path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            raise ValueError('That chart set does not exist') from None
        except json.JSONDecodeError:
            raise ValueError('That chart set file is damaged') from None
        if type(data) is not dict or data.get('format') != FORMAT or data.get('id') != ident:
            raise ValueError('That chart set file is not in a format this version understands')
        out = validate_set(data)
        out.update(id=ident, revision=int(data.get('revision', 1)), updated=data.get('updated'))
        return out

    def _write(self, ident, chart_set):
        folder = self._dir(ident)
        folder.mkdir(parents=True, exist_ok=True)
        payload = {'format': FORMAT, 'id': ident, **{k: chart_set[k] for k in
                   ('name', 'game', 'table', 'stack_bb', 'notes', 'use', 'revision', 'updated', 'charts')},
                   **({'key_label': chart_set['key_label']} if chart_set.get('key_label') else {})}
        handle, temp = tempfile.mkstemp(dir=folder, prefix='.charts-', suffix='.tmp')
        try:
            with os.fdopen(handle, 'w', encoding='utf-8') as f:
                json.dump(payload, f, indent=1)
            os.replace(temp, folder / 'charts.json')
        except BaseException:
            if os.path.exists(temp):
                os.unlink(temp)
            raise

    def list(self):
        out = []
        if self.root.is_dir():
            for path in sorted(self.root.iterdir()):
                try:
                    s = self._read(path.name)
                except (ValueError, OSError):
                    continue                                     # a damaged or foreign folder is skipped, not fatal
                out.append({'id': s['id'], 'name': s['name'], 'table': s['table'], 'stack_bb': s['stack_bb'],
                            'use': s['use'], 'revision': s['revision'], 'updated': s['updated'],
                            'charts': len(s['charts'])})
        return sorted(out, key=lambda s: (s['name'].lower(), s['id']))

    def open(self, ident):
        return self._read(ident)

    def marked(self):
        """The chart set marked "Use at the table", or None."""
        for entry in self.list():
            if entry['use']:
                return self._read(entry['id'])
        return None

    def save(self, data):
        """Create (no id) or update (id and the revision you opened) a chart set. Returns the saved set."""
        clean = validate_set(data)
        ident = data.get('id')
        now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        if ident is None:
            ident = f'{_slug(clean["name"])}-{secrets.token_hex(3)}'
            clean['revision'] = 1
        else:
            current = self._read(ident)
            seen = data.get('revision')
            if type(seen) is not int or seen != current['revision']:
                raise ValueError(f'"{current["name"]}" was saved again (revision {current["revision"]}) after you opened it '
                                 f'(revision {seen}). Open it again to see that version; nothing was overwritten.')
            clean['revision'] = current['revision'] + 1
        clean.update(id=ident, updated=now)
        if clean['use']:                                         # only one set is used at the table at a time
            for other in self.list():
                if other['id'] != ident and other['use']:
                    old = self._read(other['id'])
                    old.update(use=False, revision=old['revision'] + 1, updated=now)
                    self._write(other['id'], old)
        self._write(ident, clean)
        return clean

    def duplicate(self, ident, name=None):
        """A copy under a new id (revision 1, not marked for use)."""
        source = self._read(ident)
        copy = {k: source[k] for k in ('game', 'table', 'stack_bb', 'notes', 'charts')}
        copy['name'] = name if name is not None else (source['name'][:MAX_NAME - 7] + ' (copy)')
        copy['use'] = False
        return self.save(copy)
