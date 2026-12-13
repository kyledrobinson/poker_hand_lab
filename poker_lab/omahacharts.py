"""Omaha chart sets: the user's own ranges for named spots, saved beside the Hold'em chart sets.

HONESTY: nothing here is solver output and none of it is advice. A chart set holds ranges the person wrote in the Omaha
range language (omaharange.py), or one starter built by a stated rule from the equity ranking ("Top-N% by raw equity (not a
strategy)"). Omaha is not solved on this site, and no built-in "recommended" chart is shipped.

A chart set is {id, name, kind: 'omaha', game: plo|plo5|plo6|plo8|bigo, table: heads-up|6-max|9-max, stack_bb, notes,
revision, updated, spots: [...]}. A spot is {id, name, preset?, actions: [{name, text}], origin?}: `name` is free text (or the
label of a preset spot from the Hold'em charts: the same positions and lines), `actions` are named ranges ("raise", "call",
"fold" or anything), each a range text. Sets are saved to `<out>/charts/<id>/charts.json` in the folder of the Hold'em sets
(that module skips files of another kind and this one skips theirs). Nothing is deleted.

Overlap and gaps are measured, not forbidden: `analyse` counts the combos that no action has, the combos in more than one
action and the combos whose weights add up to more than 100%. When a hand is graded in Drills the weights of the actions
are its frequencies; whatever is left over (and any action called "fold") is a fold, and weights above 100% are scaled
down so that they add up to 100%; the grade says so.
"""
from datetime import datetime, timezone
from itertools import combinations, islice
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

from . import charts, omaharange, omaharank

KIND = 'omaha'
FORMAT = 1
ID = re.compile(r'[a-z0-9-]{1,48}')
SPOT_ID = re.compile(r'[a-z0-9-]{1,40}')
MAX_NAME, MAX_NOTES, MAX_TEXT = 60, 2000, 4000
MAX_SPOTS, MAX_ACTIONS, MAX_ACTION_NAME = 60, 6, 30
STACK_RANGE = (2, 500)
EPS = 1e-9
HONEST = ('These are your own reference charts. Nothing here was solved: Omaha is not solved on this site, and a range written '
          'here is not a recommendation.')
EMPTY = ('There are no Omaha charts yet, and none are shipped: charts here are your own. Start a set below, or add one starter that '
         'is built only from the equity ranking and is named for what it is.')
STARTER_RULE = ('Top-N% by raw equity (not a strategy): the best N% of all four-card hands ranked by all-in equity against one '
                'random hand, heads-up. It ignores position, stack depth, the action and what anyone else does.')
STARTER_RANGE = (1, 100)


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


def _slug(name):
    slug = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:30].strip('-')
    return slug or 'spot'


def presets(table):
    """The preset spots (positions and lines) that the Hold'em charts use, for this table size."""
    return [{'id': s['id'], 'group': s['group'], 'label': s['label'], 'actions': s['actions']} for s in charts.spots(table)]


def catalog():
    return {'games': {k: omaharange.GAMES[k] for k in omaharange.GAMES}, 'tables': {t: presets(t) for t in charts.TABLES},
            'honest': HONEST, 'empty': EMPTY, 'starter_rule': STARTER_RULE, 'starter_range': list(STARTER_RANGE)}


# ---------------------------------------------------------------------------- validation
def validate_spot(game, table, spot, seen_ids):
    if type(spot) is not dict:
        raise ValueError('each spot must be an object')
    name = _text(spot.get('name'), 'A spot name', MAX_NAME, required=True)
    ident = spot.get('id')
    if ident is None:
        base = _slug(name)
        ident, k = base, 2
        while ident in seen_ids:
            ident, k = f'{base}-{k}', k + 1
    if type(ident) is not str or not SPOT_ID.fullmatch(ident):
        raise ValueError(f'"{name}": the spot id must be letters, digits and dashes')
    if ident in seen_ids:
        raise ValueError(f'The spot id "{ident}" appears twice')
    preset = spot.get('preset')
    if preset is not None and (type(preset) is not str or preset not in charts.spot_index(table)):
        raise ValueError(f'"{name}": "{preset}" is not a preset spot at a {table} table')
    actions, names = [], set()
    given = spot.get('actions', [])
    if type(given) is not list or len(given) > MAX_ACTIONS:
        raise ValueError(f'"{name}": give a list of at most {MAX_ACTIONS} actions')
    for a in given:
        if type(a) is not dict:
            raise ValueError(f'"{name}": each action must be an object with a name and a range text')
        an = _text(a.get('name'), f'"{name}": an action name', MAX_ACTION_NAME, required=True)
        if an.lower() in names:
            raise ValueError(f'"{name}": the action "{an}" appears twice')
        names.add(an.lower())
        text = _text(a.get('text', ''), f'"{name}" / {an}: the range', MAX_TEXT)
        try:
            omaharange.parse(text, game)
        except omaharange.RangeError as exc:
            raise ValueError(f'"{name}" / {an}: {exc}') from None
        actions.append({'name': an, 'text': text.strip()})
    out = {'id': ident, 'name': name, 'actions': actions}
    if preset:
        out['preset'] = preset
    origin = spot.get('origin')
    if origin is not None:
        if type(origin) is not dict or origin.get('kind') != 'starter':
            raise ValueError(f'"{name}": origin must describe a starter')
        pct = origin.get('pct')
        if type(pct) not in (int, float) or isinstance(pct, bool) or not STARTER_RANGE[0] <= pct <= STARTER_RANGE[1]:
            raise ValueError(f'"{name}": the starter percentage must be from {STARTER_RANGE[0]} to {STARTER_RANGE[1]}')
        out['origin'] = {'kind': 'starter', 'rule': STARTER_RULE, 'pct': pct}
    return out


def validate_set(data):
    """A chart set from outside (a request or a file), checked and cleaned. Raises ValueError."""
    if type(data) is not dict:
        raise ValueError('A chart set must be an object')
    game = data.get('game', 'plo')
    if game not in omaharange.GAMES:
        raise ValueError('game must be one of: ' + ', '.join(omaharange.GAMES))
    table = data.get('table', '6-max')
    if table not in charts.TABLES:
        raise ValueError('table must be one of: ' + ', '.join(charts.TABLES))
    stack = data.get('stack_bb', 100)
    if type(stack) not in (int, float) or isinstance(stack, bool) or stack != stack or not STACK_RANGE[0] <= stack <= STACK_RANGE[1]:
        raise ValueError(f'stack_bb must be a number from {STACK_RANGE[0]} to {STACK_RANGE[1]}')
    given = data.get('spots', [])
    if type(given) is not list or len(given) > MAX_SPOTS:
        raise ValueError(f'spots must be a list of at most {MAX_SPOTS}')
    spots, seen = [], set()
    for spot in given:
        clean = validate_spot(game, table, spot, seen)
        seen.add(clean['id'])
        spots.append(clean)
    return {'name': _text(data.get('name'), 'The name', MAX_NAME, required=True), 'kind': KIND, 'game': game, 'table': table,
            'stack_bb': stack, 'notes': _text(data.get('notes', ''), 'The notes', MAX_NOTES), 'spots': spots}


def starter(game, pct, name=None):
    """One starter set built only from the equity ranking: a spot whose one action is `top N%`."""
    if game != 'plo':
        raise ValueError('The starter is built from the four-card PLO equity ranking, which exists for Pot-Limit Omaha only')
    if type(pct) not in (int, float) or isinstance(pct, bool) or not STARTER_RANGE[0] <= pct <= STARTER_RANGE[1]:
        raise ValueError(f'The percentage must be a number from {STARTER_RANGE[0]} to {STARTER_RANGE[1]}')
    omaharank.load('plo')
    label = f'Top-{pct:g}% by raw equity (not a strategy)'
    return {'name': name or label, 'game': 'plo', 'table': '6-max', 'stack_bb': 100,
            'notes': STARTER_RULE,
            'spots': [{'name': label, 'actions': [{'name': 'raise', 'text': f'top {pct:g}%'}],
                       'origin': {'kind': 'starter', 'rule': STARTER_RULE, 'pct': pct}}]}


# ---------------------------------------------------------------------------- reading a chart for a hand
def spot_of(chart_set, spot_id):
    for s in chart_set['spots']:
        if s['id'] == spot_id:
            return s
    return None


def parsed_actions(chart_set, spot):
    return [(a['name'], omaharange.parse(a['text'], chart_set['game'])) for a in spot['actions']]


def is_fold(name):
    return name.strip().lower() == 'fold'


def explain(chart_set, spot, cards, parsed=None):
    """What a chart does with one hand: per action its weight and the clause of its range text that matched, the
    frequencies (a 'fold' action and the leftover are folds; weights above 100% are scaled down) and a note."""
    parsed = parsed if parsed is not None else parsed_actions(chart_set, spot)
    rows, total, fold = [], 0.0, 0.0
    for name, rng in parsed:
        w = rng.weight_of(cards)
        clause = rng.clause_of(cards)
        rows.append({'name': name, 'weight': round(w, 6), 'clause': None if clause is None else clause['text']})
        if is_fold(name):
            fold += w
        else:
            total += w
    over = total + fold > 1 + EPS
    scale = 1 / (total + fold) if over else 1.0
    freqs = {r['name']: r['weight'] * scale for r in rows if not is_fold(r['name'])}
    fold_freq = (fold * scale) + max(0.0, 1.0 - (total + fold) * scale)
    return {'actions': rows, 'freqs': freqs, 'fold': round(max(0.0, fold_freq), 6), 'scaled': over,
            'total': round(total + fold, 6), 'none_matched': all(r['clause'] is None for r in rows)}


# ---------------------------------------------------------------------------- overlap and gaps
def analyse(game, actions, examples=6):
    """Count what a spot's actions do to the hands: {total, covered, none, overlap, over, partial, per_action, examples,
    messages}. `actions` is [{'name', 'text'}]; counts are combos."""
    parsed = [(a['name'], omaharange.parse(a['text'], game)) for a in actions]
    n = omaharange.GAMES[game]
    total = omaharange.table(n).total
    per = [{'name': name, 'count': r.count, 'weight_total': r.weight_total, 'percent': round(r.percent, 3)} for name, r in parsed]
    out = {'total': total, 'per_action': per, 'covered': 0, 'none': total, 'overlap': 0, 'over': 0, 'partial': 0,
           'examples': {'none': [], 'overlap': [], 'over': []}}
    if not parsed:
        out['messages'] = ['No action has a range yet, so every combo has no action.']
        return out
    covered = overlap = over = partial = 0
    ex = out['examples']
    if not any(r.cards_mode for _, r in parsed):
        tab = omaharange.table(n)
        vecs = [omaharange.vec_items(r.items, tab, r.ctx) for _, r in parsed]
        for i, v in enumerate(tab.views):
            ws = [x[i] for x in vecs if x[i]]
            if not ws:
                if len(ex['none']) < examples and tab.cards_ok:
                    ex['none'].append(omaharange.hand_text(next(omaharange.orbit(v.hold))))
                continue
            combos, s = tab.combos[i], sum(ws)
            covered += combos
            if len(ws) >= 2:
                overlap += combos
                if len(ex['overlap']) < examples and tab.cards_ok:
                    ex['overlap'].append(omaharange.hand_text(next(omaharange.orbit(v.hold))))
            if s > 1 + EPS:
                over += combos
                if len(ex['over']) < examples and tab.cards_ok:
                    ex['over'].append(omaharange.hand_text(next(omaharange.orbit(v.hold))))
            elif s < 1 - EPS:
                partial += combos
    else:
        seen = {}
        for _, r in parsed:
            for cards, w in r.expand():
                seen.setdefault(cards, []).append(w)
        for cards, ws in seen.items():
            covered += 1
            if len(ws) >= 2:
                overlap += 1
                if len(ex['overlap']) < examples:
                    ex['overlap'].append(omaharange.hand_text(cards))
            if sum(ws) > 1 + EPS:
                over += 1
                if len(ex['over']) < examples:
                    ex['over'].append(omaharange.hand_text(cards))
            elif sum(ws) < 1 - EPS:
                partial += 1
        for cards in islice((c for c in combinations(range(52), 4) if c not in seen), examples):
            ex['none'].append(omaharange.hand_text(cards))
    out.update(covered=covered, none=total - covered, overlap=overlap, over=over, partial=partial)
    msgs = []
    if out['none']:
        msgs.append(f'These {out["none"]:,} combos have no action (none of the actions has them).')
    if overlap:
        msgs.append(f'These {overlap:,} combos are in more than one action.')
    if over:
        msgs.append(f'Of those, {over:,} have weights that add up to more than 100% (graded as if scaled down to 100%).')
    if partial:
        msgs.append(f'{partial:,} combos are only partly assigned: their weights add up to less than 100%, and the rest counts as a fold.')
    if not msgs:
        msgs.append('Every combo has exactly one action and nothing overlaps.')
    out['messages'] = msgs
    return out


# ---------------------------------------------------------------------------- plain-text export and import
def export_text(chart_set):
    lines = [f'# Omaha chart set: {chart_set["name"]}', f'# game: {chart_set["game"]}  table: {chart_set["table"]}  stack: {chart_set["stack_bb"]:g}']
    for s in chart_set['spots']:
        lines += ['', f'## {s["name"]}' + (f' [{s["preset"]}]' if s.get('preset') else '')]
        for a in s['actions']:
            lines.append(f'{a["name"]}: {a["text"]}')
    return '\n'.join(lines) + '\n'


def import_text(text, base=None):
    """Plain text (the export format) -> a chart set draft (not saved). Raises ValueError naming the line."""
    if type(text) is not str or len(text) > 200_000:
        raise ValueError('The text to import must be text of at most 200,000 characters')
    out = {'name': 'Imported Omaha charts', 'game': 'plo', 'table': '6-max', 'stack_bb': 100, 'notes': '', 'spots': []}
    if base:
        out.update({k: base[k] for k in ('name', 'game', 'table', 'stack_bb', 'notes') if k in base})
    spot = None
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line:
            continue
        m = re.fullmatch(r'#\s*Omaha chart set:\s*(.+)', line)
        if m:
            out['name'] = m.group(1).strip()
            continue
        m = re.fullmatch(r'#\s*game:\s*(\S+)\s+table:\s*(\S+)\s+stack:\s*([\d.]+)', line)
        if m:
            out['game'], out['table'] = m.group(1), m.group(2)
            out['stack_bb'] = float(m.group(3))
            continue
        if line.startswith('#') and not line.startswith('##'):
            continue
        if line.startswith('##'):
            m = re.fullmatch(r'##\s*(.*?)(?:\s*\[([a-z0-9-]+)\])?', line)
            if not m or not m.group(1):
                raise ValueError(f'Line {i}: a spot heading needs a name ("## Name")')
            spot = {'name': m.group(1), 'actions': []}
            if m.group(2):
                spot['preset'] = m.group(2)
            out['spots'].append(spot)
            continue
        if spot is None:
            raise ValueError(f'Line {i}: an action line must come after a spot heading ("## Name")')
        name, sep, rest = line.partition(':')
        if not sep or not name.strip():
            raise ValueError(f'Line {i}: write an action as "name: range text"')
        spot['actions'].append({'name': name.strip(), 'text': rest.strip()})
    return validate_set(out)


# ---------------------------------------------------------------------------- the library
class OmahaLibrary:
    """Omaha chart sets under `<root>/charts/<id>/charts.json` (the folder of the Hold'em sets). Nothing is deleted."""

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
        if type(data) is not dict or data.get('format') != FORMAT or data.get('id') != ident or data.get('kind') != KIND:
            raise ValueError('That is not an Omaha chart set')
        out = validate_set(data)
        out.update(id=ident, revision=int(data.get('revision', 1)), updated=data.get('updated'))
        return out

    def _write(self, ident, chart_set):
        folder = self._dir(ident)
        folder.mkdir(parents=True, exist_ok=True)
        payload = {'format': FORMAT, 'id': ident, **{k: chart_set[k] for k in
                   ('name', 'kind', 'game', 'table', 'stack_bb', 'notes', 'revision', 'updated', 'spots')}}
        handle, temp = tempfile.mkstemp(dir=folder, prefix='.charts-', suffix='.tmp')
        try:
            with os.fdopen(handle, 'w', encoding='utf-8', newline='\n') as f:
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
                    continue                              # a Hold'em set, a damaged folder or a foreign one is skipped
                out.append({'id': s['id'], 'name': s['name'], 'game': s['game'], 'table': s['table'], 'stack_bb': s['stack_bb'],
                            'revision': s['revision'], 'updated': s['updated'], 'spots': len(s['spots'])})
        return sorted(out, key=lambda s: (s['name'].lower(), s['id']))

    def open(self, ident):
        return self._read(ident)

    def save(self, data):
        """Create (no id) or update (id and the revision you opened) an Omaha chart set. Returns the saved set."""
        clean = validate_set(data)
        ident = data.get('id')
        now = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        if ident is None:
            ident = f'omaha-{charts._slug(clean["name"])[:30].strip("-") or "set"}-{secrets.token_hex(3)}'
            clean['revision'] = 1
        else:
            current = self._read(ident)
            seen = data.get('revision')
            if type(seen) is not int or seen != current['revision']:
                raise ValueError(f'"{current["name"]}" was saved again (revision {current["revision"]}) after you opened it '
                                 f'(revision {seen}). Open it again to see that version; nothing was overwritten.')
            clean['revision'] = current['revision'] + 1
        clean.update(id=ident, updated=now)
        self._write(ident, clean)
        return clean

    def duplicate(self, ident, name=None):
        source = self._read(ident)
        copy = {k: source[k] for k in ('game', 'table', 'stack_bb', 'notes', 'spots')}
        copy['name'] = name if name is not None else (source['name'][:MAX_NAME - 7] + ' (copy)')
        return self.save(copy)

    def put_range(self, data):
        """Save one range text into one action of one spot of a set (a new set, spot or action is made when needed).
        data: {set: id | None, set_name?, game?, spot: name, action: name, text}. Returns the saved set."""
        spot_name = _text(data.get('spot'), 'The spot name', MAX_NAME, required=True)
        action = _text(data.get('action'), 'The action name', MAX_ACTION_NAME, required=True)
        text = _text(data.get('text'), 'The range', MAX_TEXT)
        ident = data.get('set')
        if ident is None:
            base = {'name': _text(data.get('set_name', 'My Omaha chart'), 'The set name', MAX_NAME, required=True),
                    'game': data.get('game', 'plo'), 'table': '6-max', 'stack_bb': 100, 'notes': '', 'spots': []}
        else:
            base = self._read(ident)
        spot = next((s for s in base['spots'] if s['name'].lower() == spot_name.lower()), None)
        if spot is None:
            spot = {'name': spot_name, 'actions': []}
            base['spots'].append(spot)
        spot.pop('origin', None)
        found = next((a for a in spot['actions'] if a['name'].lower() == action.lower()), None)
        if found is None:
            spot['actions'].append({'name': action, 'text': text})
        else:
            found['text'] = text
        return self.save(base)
