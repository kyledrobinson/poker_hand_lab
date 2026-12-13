"""Turning a played pot-limit Omaha hand into a reduced-game spot for `omahasolve` (stage 1 of after-the-fact PLO solving).

A spot starts on the flop of a hand that was played heads-up from the flop on. Pot and stacks come from the replay at the start of
the flop. Each player's flop range is an ASSUMPTION, not a measurement: a seeded sample of N four-card hands from a slice of the
shipped PLO4 equity ranking (`omaharank`), the slice chosen from how that player entered the pot pre-flop (`PREFLOP_SLICES`).
The hero's actual hand is always one of the hero's N hands, and so is the opponent's when it is known; the output says which
hands were put in by hand and whether each lay inside the assumed slice.

Nothing here solves anything and nothing is a solution of Omaha: the result of solving a spot is the equilibrium-seeking answer to
a reduced game with N listed hands a side (see `omahasolve`). Refusals are sentences (`SpotRefused`), listed by the pilot.
"""
import hashlib
import heapq
import json
from math import log
from random import Random

from . import hands as hands_module, omahaeval, omaharange, omaharank, omahasolve, river
from .solveengine import RANGE_FLOOR

# PLACEHOLDERS to be tuned, NOT measurements: how each player's pre-flop route maps to a slice of the PLO4 equity ranking
# (omaharank: the best classes first, the share counted in hands). (top, removed): the hands in the top `top` share of the
# ranking without the best `removed` share, as fractions of all 270,725 four-card hands. "removed" models a player who would have
# re-raised with the very best hands instead of calling.
PREFLOP_SLICES = {
    'raised first in': (0.30, 0.0),
    'called a raise': (0.45, 0.08),
    '3-bet': (0.10, 0.0),
    'called a 3-bet': (0.20, 0.04),
    '4-bet or more': (0.04, 0.0),
    'called a 4-bet or more': (0.08, 0.02),
    'limped': (0.60, 0.12),
    'checked the big blind': (0.70, 0.0),
}
# One table of default betting-tree sizes (pot fractions), overridable from the pilot's command line.
DEFAULT_TREE = {'bets': [0.66], 'raises': [1.0], 'max_raises': 2, 'allin': True, 'raise_allin': True}
FORCED_WEIGHT_OUTSIDE = RANGE_FLOOR       # weight of a forced-in hand that lies outside the assumed slice (solveengine's floor)
NOTE = omahasolve.CAVEAT


class SpotRefused(ValueError):
    """The hand cannot become a spot; the message says why, in a sentence."""


# --------------------------------------------------------------------------- reading a hand
def _aggressive(d):
    if d['action'] in ('raise', 'bet'):
        return True
    return d['action'] == 'all-in' and d['amount'] > d['to_call']


def entry_of(name, preflop):
    """How `name` entered the pot pre-flop, a key of `PREFLOP_SLICES`, from the pre-flop decisions [(player, decision)] in order."""
    raises, last = 0, None
    for who, d in preflop:
        if who == name and d['action'] != 'fold':
            last = ('raise' if _aggressive(d) else 'call' if d['action'] in ('call', 'all-in') else 'check', raises)
        if _aggressive(d):
            raises += 1
    if last is None:
        return None
    kind, level = last
    if kind == 'raise':
        return 'raised first in' if level == 0 else '3-bet' if level == 1 else '4-bet or more'
    if kind == 'call':
        return 'limped' if level == 0 else 'called a raise' if level == 1 else 'called a 3-bet' if level == 2 else 'called a 4-bet or more'
    return 'checked the big blind'


def read_hand(record, hero=None):
    """Replay a hand record (a dict as `played.PlayHistory.load` returns, the `played` block optional) and return what a spot needs, or
    raise SpotRefused. Returns {'hero', 'players' [names], 'cards' {name: [cards]}, 'flop' [3 cards], 'board' [all cards dealt],
    'pot', 'stacks' {name: chips at the start of the flop}, 'oop', 'ip', 'entry' {name: key}, 'line' [decisions from the flop on],
    'blinds', 'variant'}."""
    played = record.get('played') or {}
    hero = hero or played.get('hero')
    plain = {k: v for k, v in record.items() if k != 'played'}
    variant = plain.get('variant')
    if variant in ('plo5', 'plo6'):
        raise SpotRefused('This is five- or six-card Omaha; only four-card pot-limit Omaha is supported in this stage')
    if variant in ('plo8', 'bigo'):
        raise SpotRefused('This is a hi-lo game; only high-only pot-limit Omaha is supported in this stage')
    if variant != 'plo':
        raise SpotRefused(f'This is not pot-limit Omaha (it is "{variant}")')
    try:
        out = hands_module.replay(plain, with_equity=False)
    except hands_module.HandError as exc:
        raise SpotRefused(f'The hand does not replay: {exc}') from None
    frames = out['frames']
    flop_at = next((i for i, f in enumerate(frames) if len(f['board']) >= 3 and f['actor'] is None and f['note'].startswith('Flop')), None)
    if flop_at is None:
        raise SpotRefused('No flop was dealt in this hand')
    flop = frames[flop_at]
    live = [p for p in flop['players'] if not p['folded']]
    if len(live) > 2:
        raise SpotRefused(f'{len(live)} players saw the flop; only heads-up pots are supported in this stage')
    if len(live) < 2:                                              # pragma: no cover (a hand ends when one player is left)
        raise SpotRefused('Fewer than two players are left on the flop')
    names = [p['name'] for p in live]
    if hero not in names:
        raise SpotRefused('The hero did not see the flop')
    if any(p['stack'] <= 0 for p in live):
        raise SpotRefused('A player was all-in before the flop, so there is no betting to solve')
    decisions = [(frames[i]['players'][frames[i]['actor']]['name'], frames[i]['decision']) for i in range(len(frames))
                 if frames[i].get('decision') and frames[i]['actor'] is not None]
    pre = [(who, d) for who, d in decisions if d['street'] == 'Preflop']
    line = [(who, d) for who, d in decisions if d['street'] != 'Preflop' and who in names]
    if not line:
        raise SpotRefused('There was no betting after the flop was dealt')
    cards = {p['name']: [c for c in (p.get('cards') or []) if c] for p in plain['players']}
    if len(cards.get(hero, [])) != 4:
        raise SpotRefused('The hero\'s four cards are not in the record')
    entries = {n: entry_of(n, pre) for n in names}
    for n in names:
        if entries[n] is None:
            raise SpotRefused(f'{n} never entered the pot before the flop, so there is no pre-flop route to build a range from')
    oop = line[0][0]
    return {'hero': hero, 'players': names, 'cards': cards, 'flop': list(flop['board'][:3]), 'board': list(plain['board']),
            'pot': flop['pot'], 'stacks': {p['name']: p['stack'] for p in live}, 'oop': oop, 'ip': next(n for n in names if n != oop),
            'entry': entries, 'line': line, 'blinds': plain['blinds'], 'variant': variant}


# --------------------------------------------------------------------------- ranges
def slice_weights(top, removed, ranking=None):
    """{class key: weight 0..1}: the share of each class of the PLO4 ranking that lies in the slice (removed, top] of the hands, by position
    in the ranking (a class cut by an edge counts for the fraction of its hands inside)."""
    ranking = ranking or omaharank.load('plo')
    out = {}
    for key in ranking.order:
        a, b = ranking.interval(key)
        if b <= removed:
            continue
        if a >= top:
            break
        inside = min(b, top) - max(a, removed)
        if inside > 0:
            out[key] = inside / (b - a)
    return out


_POOLS = {}


def slice_pool(top, removed, dead):
    """[(four cards sorted high to low, weight)] of every hand in the slice that holds none of the dead cards; cached."""
    key = (top, removed, tuple(sorted(dead)))
    if key not in _POOLS:
        dead_mask = sum(1 << c for c in dead)
        pool = []
        for ckey, w in slice_weights(top, removed).items():
            for cards in omaharange.orbit(omaharange.parse_class_key(ckey), dead_mask):
                pool.append((tuple(sorted(cards, reverse=True)), w))
        pool.sort()
        _POOLS.clear()                                    # one slice at a time is enough; keeps memory small
        _POOLS[key] = pool
    return _POOLS[key]


def inside_slice(cards, top, removed):
    """Weight (0 outside) of one hand's class in the slice."""
    key = omaharange.class_key(list(cards))
    a, b = omaharank.load('plo').interval(key)
    inside = min(b, top) - max(a, removed)
    return inside / (b - a) if inside > 0 else 0.0


def seed_of(*parts):
    """A reproducible integer seed from text parts."""
    return int(hashlib.sha256('/'.join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


def sample_range(top, removed, dead, size, seed, forced=()):
    """A seeded weighted sample of `size` hands from the slice (without replacement, a hand's chance of being drawn proportional to its
    weight in the slice; a drawn hand carries weight 1). `forced` hands are always in, and count towards `size`. Returns (hands as
    [(c1, c2, c3, c4, weight)], forced report [{'hand', 'inside_slice', 'weight'}], pool size)."""
    dead = set(dead)
    pool = slice_pool(top, removed, dead)
    rows, report, taken = [], [], set()
    for cards in forced:
        cards = tuple(sorted(cards, reverse=True))
        w = inside_slice(cards, top, removed)
        report.append({'hand': omahasolve.hand_text(cards), 'inside_slice': w > 0, 'slice_weight': round(w, 6),
                       'weight_used': 1.0 if w > 0 else FORCED_WEIGHT_OUTSIDE})
        rows.append(cards + (1.0 if w > 0 else FORCED_WEIGHT_OUTSIDE,))
        taken.add(cards)
    rng = Random(seed)
    need = max(0, size - len(rows))
    keys = []
    for cards, w in pool:
        if cards in taken:
            continue
        # Efraimidis-Spirakis: the `need` largest u ** (1 / w) are a sample without replacement with chances proportional to w
        key = log(rng.random() or 1e-300) / w
        if len(keys) < need:
            heapq.heappush(keys, (key, cards))
        elif need and key > keys[0][0]:
            heapq.heapreplace(keys, (key, cards))
    rows += [cards + (1.0,) for _, cards in sorted(keys, key=lambda kc: kc[1])]
    if len(rows) < size and len(pool) + len(taken) < size:
        pass                                              # a slice smaller than `size` simply gives fewer hands (the output says how many)
    return rows, report, len(pool)


# --------------------------------------------------------------------------- the spot
def build_spot(hand, size, seed_index=0, tree=None, hand_key=''):
    """The solve spec and everything needed to read the answer, for a hand from `read_hand`. `size`: hands a side. `seed_index` picks which
    range sample (the pilot compares sample 0 with sample 1). `tree`: overrides of DEFAULT_TREE. Returns {'spec', 'info'}."""
    tree = {**DEFAULT_TREE, **(tree or {})}
    hero = hand['hero']
    opp = next(n for n in hand['players'] if n != hero)
    flop = [river.card_index(c) for c in hand['flop']]
    forced_by, ranges, reports, pools = {}, {}, {}, {}
    for name in hand['players']:
        mine = [river.card_index(c) for c in hand['cards'].get(name, [])]
        known = len(mine) == 4 and not set(mine) & set(flop)
        if name == hero and not known:
            raise SpotRefused('The hero\'s hand holds a card of the flop')
        top, removed = PREFLOP_SLICES[hand['entry'][name]]
        seed = seed_of(hand_key, name, seed_index)
        rows, report, pool = sample_range(top, removed, flop, size, seed, [mine] if known else [])
        ranges[name], reports[name], pools[name] = rows, report, pool
    side = {hand['oop']: 'oop', hand['ip']: 'ip'}
    stack = min(hand['stacks'].values())
    spec = {'street': 'flop', 'board': hand['flop'], 'pot': hand['pot'], 'stack': stack,
            'oop': [[omahasolve.hand_text(h[:4]), h[4]] for h in ranges[hand['oop']]],
            'ip': [[omahasolve.hand_text(h[:4]), h[4]] for h in ranges[hand['ip']]],
            'streets': omahasolve.default_streets('flop', **{k: v for k, v in tree.items() if k in ('bets', 'raises', 'max_raises', 'allin', 'raise_allin')})}
    notes = []
    if len(set(hand['stacks'].values())) > 1:
        notes.append(f'Stacks were {hand["stacks"]}; the solve uses the effective stack {stack}.')
    desc = {}
    for name in hand['players']:
        top, removed = PREFLOP_SLICES[hand['entry'][name]]
        cut = f' with the top {removed:.0%} removed' if removed else ''
        desc[name] = {'role': side[name], 'entered': hand['entry'][name], 'assumed_slice': f'top {top:.0%} of the PLO4 equity ranking{cut}',
                      'slice_top': top, 'slice_removed': removed, 'pool_hands': pools[name], 'hands_listed': len(ranges[name]),
                      'forced_in': reports[name], 'sampling': 'seeded weighted sample without replacement; sampled hands carry weight 1',
                      'seed': seed_of(hand_key, name, seed_index)}
    info = {'hand': hand_key, 'hero': hero, 'opponent': opp, 'hero_side': side[hero], 'oop': hand['oop'], 'ip': hand['ip'],
            'board': hand['flop'], 'pot': hand['pot'], 'stack': stack, 'stacks': hand['stacks'], 'seed_index': seed_index,
            'size': size, 'ranges': desc, 'tree': {k: tree[k] for k in sorted(tree)}, 'notes': notes,
            'assumption': 'The ranges are ASSUMPTIONS (PREFLOP_SLICES in omahapilot.py are placeholders to be tuned, not measurements), '
                          f'each a seeded sample of {size} hands. ' + NOTE,
            'hero_cards': hand['cards'][hero], 'opponent_cards_known': len(hand['cards'].get(opp, [])) == 4}
    return {'spec': spec, 'info': info}


# --------------------------------------------------------------------------- the line actually played, mapped into the tree
def map_line(hand, level):
    """Walk the actions actually played from the flop through the betting trees. Returns a list of steps
    [{'street', 'player' (name), 'side' (0 oop, 1 ip), 'steps' (the line of {'a'}/{'card'} before this decision), 'node' (id), 'action' index
    taken, 'label', 'played' (text), 'exact' (False when a size was mapped to the nearest), 'note'}] up to the point where the
    played line leaves the tree (a size or action the tree has no counterpart for ends it, and the entry says so)."""
    names_side = {hand['oop']: 0, hand['ip']: 1}
    board = list(hand['board'])
    steps, out = [], []
    lv, node = level, level.tree.root
    street_cards = {'Flop': 3, 'Turn': 4, 'River': 5}
    current = 'Flop'
    pending = None
    for who, d in hand['line']:
        if d['street'] != current:                                 # the betting of the street before ended: its card is dealt
            if pending is None or len(board) < street_cards[d['street']]:
                break
            entry = pending['level']
            if entry is None:
                out.append({'ended': 'a player was all-in, so the line has no more decisions'})
                break
            steps.append({'card': board[street_cards[d['street']] - 1]})
            lv, node, current, pending = entry, entry.tree.root, d['street'], None
        if node is None:
            break
        side = names_side[who]
        if node.player != side:                                    # pragma: no cover (the tree and the hand disagree about whose turn it is)
            out.append({'ended': 'the tree and the hand disagree about who acts'})
            break
        pick, exact, note = _match_action(node, d)
        if pick is None:
            out.append({'street': current, 'player': who, 'side': side, 'steps': list(steps), 'node': node.id, 'action': None,
                        'played': _played_text(d), 'note': note, 'ended': 'the tree has no action like that here'})
            break
        out.append({'street': current, 'player': who, 'side': side, 'steps': list(steps), 'node': node.id, 'action': pick,
                    'label': node.actions[pick]['label'], 'played': _played_text(d), 'exact': exact, 'note': note})
        steps.append({'a': pick})
        child = node.children[pick]
        if child.kind == 'd':
            node = child
        elif child.kind == 'fold':
            break
        else:
            pending = lv.below[child.tid] if lv.street != 'river' else {'level': None}
            node = None
    return out


def _played_text(d):
    a = d['action']
    return a if a in ('fold', 'check', 'call') else f'{a} {d["amount"]}'


def _match_action(node, d):
    """(index of the tree action closest to what was played, exact?, note)."""
    kinds = {'fold': 'fold', 'check': 'check', 'call': 'call', 'bet': 'bet', 'raise': 'raise', 'all-in': 'bet' if not d['to_call'] else 'raise'}
    want = kinds.get(d['action'])
    cands = [i for i, a in enumerate(node.actions) if a['type'] == want]
    if want == 'raise' and not cands:
        cands = [i for i, a in enumerate(node.actions) if a['type'] == 'raise']
    if not cands:
        return None, False, f'the tree has no "{d["action"]}" here'
    if want in ('fold', 'check', 'call'):
        return cands[0], True, ''
    amount = d['amount']
    if d.get('all_in'):
        allin = [i for i in cands if node.actions[i]['allin']]
        if allin:
            return allin[0], True, ''
    best = min(cands, key=lambda i: abs(node.actions[i]['to'] - amount))
    got = node.actions[best]['to']
    if got == amount:
        return best, True, ''
    return best, False, f'played {d["action"]} to {amount}; the tree has {node.actions[best]["label"]} (to {got}), the nearest size'


# --------------------------------------------------------------------------- hand categories on the flop
def categories(flop, hands):
    """A small made-hand / draw classifier on the flop for each hand [(c1..c4, w)]: 'straight or better', 'trips', 'two pair', 'pair + draw', 'pair',
    'draw', 'weak draw', 'nothing'. Made hands are `omahaeval.high_rank` on the flop (exactly two hole cards and all three flop cards). A draw
    counts the turn cards that would make a straight or better (exactly two hole cards and three board cards): 8 or more is a draw, 4 to 7 a
    weak draw."""
    flop = [river.card_index(c) if isinstance(c, str) else int(c) for c in flop]
    turn_cards = [c for c in range(52) if c not in flop]
    out = []
    for h in hands:
        hole = [int(c) for c in h[:4]]
        rank = omahaeval.high_rank(hole, flop)
        cat = rank >> 20
        outs = 0
        if cat < 4:
            for t in turn_cards:
                if t in hole:
                    continue
                if omahaeval.high_rank(hole, flop + [t]) >> 20 >= 4:
                    outs += 1
        if cat >= 4:
            out.append('straight or better')
        elif cat == 3:
            out.append('trips')
        elif cat == 2:
            out.append('two pair')
        elif cat == 1:
            out.append('pair + draw' if outs >= 8 else 'pair')
        else:
            out.append('draw' if outs >= 8 else 'weak draw' if outs >= 4 else 'nothing')
    return out


def hand_key_text(session, hand_id):
    return f'{session}/{hand_id}'


def dump(obj):
    return json.dumps(obj, indent=1, sort_keys=True, default=str)
