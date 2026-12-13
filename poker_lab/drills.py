"""Drills: practice questions graded deterministically against an answer key that is always named.

HONESTY. A drill is only as good as its answer key, so every question, every grade and every stored row says which of
three keys it was graded against, and nothing is ever called GTO for real poker:

    shove    "the solved shove-or-fold game": heads-up, the small blind may only shove or fold and the big blind may
             only call or fold (`pushfold.solve`). Not the solution to real Hold'em.
    chart    "your own chart '<name>' (not solved)": the ranges the person painted in "My preflop charts".
    solved   "a solve of this spot for assumed ranges, exploitable by at most X% of the pot": a stored finished solve
             of a reviewed hand (`solvejobs`). The ranges in it are assumptions.

Grading is one rule for every key. The key gives how often it takes each action with the dealt hand (`f` is the
frequency of the action the person chose):

    f >= 50%            correct
    20% <= f < 50%      mixed: "mixed spot: either is fine"; accepted, not a miss, counted apart from `correct`
    f < 20%             wrong
    (when 20% <= f <= 80% the answer always says "mixed spot: either is fine" and states f, even if it is also correct)
    solved keys only:   a choice below 20% whose EV is within the solve's own exploitability bound of the best action
                        is "too close to call at this accuracy" and counts as mixed, not wrong
    timer ran out       timeout: counts as a miss, has no EV given up

EV given up (bb) is the best action's EV minus the chosen action's EV for that hand where the key has EVs (the
shove-or-fold game and solves; a person's own chart has none).

Every question is a pure function of (run setup, seed, question number): `make_question`. Nothing in the answer
affects the next question, except in a missed-hands deck, whose order is a pure function of the stored answers
(`deck_state`). Stats are pure functions of stored rows (`compute_stats`). Grades are kept with the answer key's id
and version, so a re-grade after a chart edit or a solver change can recompute them: the old grade rows are kept in
`drill_grade_history`.
"""
from collections import Counter
import hashlib
import json
import random
import re
import secrets
import sqlite3

from . import pushfold
from .ranges import CLASSES, CLASS_SET, combos_of

QUESTION_VERSION = 1
TYPES = ('shove', 'chart', 'solved', 'ochart', 'ahead', 'inout')      # the last three are in omahadrills.py
OMAHA_TYPES = ('ochart', 'ahead', 'inout')
KINDS = TYPES + ('deck',)
COUNTS = (10, 25, 50, 0)                      # 0: until stopped (a deck: until it is empty)
TIMERS = (0, 5, 10, 20, 30, 60)               # seconds per question; 0 is off
BANDS = ((1, 5), (5, 10), (10, 15), (15, 20), (20, 25))
STACK_RANGE = (1.0, 25.0)
GAP_RANGE = (0.01, 2.0)
DEFAULT_GAP = 0.25
MIXED_LOW, MIXED_HIGH, ACCEPT = 0.2, 0.8, 0.5
DECK_LIMIT = (3, 50, 20)                      # min, max, default
DECK_RETURN, DECK_TRIES = 3, 3
EPS = 1e-9
RUN_ID = re.compile(r'\d{8}-\d{6}-[0-9a-f]{6}')
SEED = re.compile(r'[A-Za-z0-9_.-]{1,40}')
SUITS = 'cdhs'
GRADES = ('correct', 'mixed', 'wrong', 'timeout')
HITS = ('correct', 'mixed')

KEY_SHOVE = 'the solved shove-or-fold game'
HONEST = ('Every drill names its answer key. Shove or fold: the solved shove-or-fold game, where the small blind may only '
          'shove or fold and the big blind may only call or fold. My chart: your own chart, which was not solved. Solved '
          'spots: a solve of that spot for the ranges that were assumed, exploitable by at most the percentage shown. '
          'None of these is the solution to real poker. My Omaha chart: your own Omaha chart, not solved. Which hand is ahead: all-in '
          'equity from the Omaha equity tool, with the number of boards counted and the error shown. In or out: exact, by the rules of '
          'the Omaha range language.')
GRADING_RULE = ('Grading: an action the answer key takes at least 50% of the time with your hand is correct. Between 20% and '
                '80% the spot is mixed and either action is fine (the frequency is shown). Under 20% is wrong, unless a '
                'solve cannot tell the two choices apart within its own accuracy ("too close to call"). A timer that runs '
                'out is a miss.')
DECK_RULE = (f'Missed hands deck: every question whose latest answer was wrong or timed out, oldest miss first. Answer it right '
             f'and it leaves the deck. Answer it wrong and it returns {DECK_RETURN} questions later, at most {DECK_TRIES} times in one run.')
DEFINITIONS = [
    ('Accuracy', 'Correct and mixed answers (not misses) divided by all answered questions. Correct counts only answers the key takes at least 50% of the time.'),
    ('Average EV given up', 'Mean over the answers whose key has EVs (the shove-or-fold game and solves; your own chart has none) of the best action\'s EV minus the EV of the action chosen, in big blinds.'),
    ('Miss', 'A wrong answer or a timeout. The heat map shows misses divided by questions for each starting-hand class.'),
    ('Stack band', 'Shove-or-fold questions grouped by the effective stack: 1 to under 5 bb, 5 to under 10 bb, and so on, with 20 to 25 bb including 25.'),
]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _digest(value, size=12):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()[:size]


def pct(f):
    if f <= 0:
        return '0%'
    if f >= 0.995:
        return '100%'
    if f < 0.005:
        return '<1%'
    return f'{min(99, max(1, round(f * 100)))}%'


def bbs(v, digits=2):
    sign = '+' if v > 0 else '-' if v < 0 else ''
    return f'{sign}{abs(v):.{digits}f} bb'


def class_cards(name):
    """The suited combinations of a hand class as [(card, card)], in a fixed order."""
    a, b = name[0], name[1]
    if a == b:
        return [(a + s, a + t) for i, s in enumerate(SUITS) for t in SUITS[i + 1:]]
    return [(a + s, b + t) for s in SUITS for t in SUITS if (name[2] == 's') == (s == t)]


def class_of(cards):
    """'AKs', 'AKo' or 'KK' for two cards written like 'Ah'."""
    order = 'AKQJT98765432'
    (a, b) = sorted(cards, key=lambda c: order.index(c[0]))
    if a[0] == b[0]:
        return a[0] + b[0]
    return a[0] + b[0] + ('s' if a[1] == b[1] else 'o')


def band_of(stack):
    for lo, hi in BANDS:
        if stack < hi or hi == BANDS[-1][1]:
            return f'{lo}-{hi} bb'
    return f'{BANDS[-1][0]}-{BANDS[-1][1]} bb'


def _band_sort(label):
    if label.startswith('under'):                       # the short-stack trainer's bands (pftrainer.py): under 6 bb, 6 to 10 bb, 10 to 15 bb, over 15 bb
        return 0.0
    return float(re.match(r'\D*(\d+(?:\.\d+)?)', label).group(1))


def rng_for(seed, n, salt=''):
    """The random stream of question `n`: the same text always gives the same numbers."""
    return random.Random(f'phl-drill|{QUESTION_VERSION}|{seed}|{n}|{salt}')


# --------------------------------------------------------------------------- grading
def judge(freq):
    """(grade, mixed_spot) for the frequency with which the key takes the chosen action."""
    mixed = MIXED_LOW - EPS <= freq <= MIXED_HIGH + EPS
    if freq >= ACCEPT - EPS:
        return 'correct', mixed
    if freq >= MIXED_LOW - EPS:
        return 'mixed', True
    return 'wrong', False


def _verdict(grade, chosen, label_of, freqs, mixed, too_close=None):
    """The one sentence about the grade."""
    best = max(freqs, key=lambda a: (freqs[a], a))
    shown = ', '.join(f'{label_of[a].lower()} {pct(freqs[a])}' for a in freqs if a in label_of and (freqs[a] > 0.0005 or a == chosen))
    if grade == 'timeout':
        return f'Time ran out. The key\'s most frequent action here is {label_of[best].lower()} ({shown}).'
    if too_close:
        return (f'Too close to call at this accuracy: {label_of[chosen].lower()} instead of {label_of[too_close["best"]].lower()} changes this hand\'s EV by '
                f'only {too_close["give_bb"]:.2f} bb, less than the solve\'s own error (exploitability about {too_close["expl_bb"]:.2f} bb). Counted as mixed ({shown}).')
    if grade == 'wrong':
        return f'Not what the key does: it takes {label_of[chosen].lower()} only {pct(freqs[chosen])} of the time here ({shown}).'
    if mixed:
        return f'Mixed spot: either is fine. The key takes {label_of[chosen].lower()} {pct(freqs[chosen])} of the time here ({shown}).'
    return f'Correct. The key takes {label_of[chosen].lower()} {pct(freqs[chosen])} of the time here.'


def grade_answer(question, answer, key):
    """Grade `answer` (an action id, or None for a timeout) against `key` (see `Keys`). Returns the grade row's fields:
    {grade, freq, mixed_spot, ev_given_up_bb, message, key_id, key_version, key_label, detail}."""
    if question.get('type') == 'ahead':
        from . import omahadrills
        return omahadrills.grade_ahead(question, answer, key)
    actions = question['actions']
    label_of = {a['id']: a['label'] for a in actions}
    freqs = {a['id']: float(key['freqs'].get(a['id'], 0.0)) for a in actions}
    ev = key.get('ev_bb')
    best = max(ev, key=lambda a: (ev[a], a)) if ev else None
    out = {'key_id': key['id'], 'key_version': key['version'], 'key_label': key['label']}
    detail = {'freqs': {a: round(f, 4) for a, f in freqs.items()}, 'chosen': answer, 'best_ev': best,
              'ev_bb': {a: round(v, 4) for a, v in ev.items()} if ev else None}
    detail.update(key.get('detail', {}))
    if answer is None:
        out.update(grade='timeout', freq=None, mixed_spot=False, ev_given_up_bb=None, detail=detail,
                   message=_verdict('timeout', None, label_of, freqs, False))
        return out
    if answer not in freqs:
        raise ValueError('That is not one of the answers to this question')
    f = freqs[answer]
    grade, mixed = judge(f)
    give = round(max(0.0, ev[best] - ev[answer]), 4) if ev else None
    too_close = None
    if key.get('close') is not None and grade == 'wrong' and give is not None:
        bound = key['close']['bound_bb']
        if give <= max(bound, EPS):
            grade, mixed = 'mixed', True
            too_close = {'best': best, 'give_bb': give, 'expl_bb': bound}
    detail.update(too_close=bool(too_close), mixed_spot=mixed)
    out.update(grade=grade, freq=round(f, 4), mixed_spot=mixed, ev_given_up_bb=give, detail=detail,
               message=_verdict(grade, answer, label_of, freqs, mixed, too_close))
    return out


# --------------------------------------------------------------------------- the three answer keys
def _colour(actions):
    """Colour token per action (the page maps it to a CSS variable): fold, pass, allin, agg0..agg3."""
    out, k = [], 0
    for a in actions:
        t = a.get('type')
        if t == 'fold':
            out.append('fold')
        elif t in ('check', 'call'):
            out.append('pass')
        elif a.get('allin'):
            out.append('allin')
        else:
            out.append(f'agg{min(k, 3)}')
            k += 1
    return out


def _key_letter(kind, index):
    return {'shove': 's', 'fold': 'f', 'call': 'c', 'raise': 'r', '3-bet': '3', '4-bet': '4', 'check': 'x'}.get(kind, str(index + 1))


class Keys:
    """Answer keys, read fresh every time (a key is whatever the chart or the stored solve says now)."""

    def __init__(self, charts, solves, plo=None, omaha=None):
        self.charts, self.solves, self.plo, self.omaha = charts, solves, plo, omaha

    # ---- the shove-or-fold game
    @staticmethod
    def shove(spec):
        sol = pushfold.solve(spec['stack'], 0)
        i = sol['classes'].index(spec['hand'])
        role = spec['role']
        f = sol['shove' if role == 'shove' else 'call'][i]
        edge = sol['shove_edge' if role == 'shove' else 'call_edge'][i]
        if edge is None:
            raise ValueError('The small blind never shoves in a way that reaches this decision')
        act = 'shove' if role == 'shove' else 'call'
        key_id = f'pushfold:{spec["stack"]:g}:{role}'
        return {'id': key_id, 'label': KEY_SHOVE, 'version': _digest([spec['stack'], role, f, edge, sol['exploitability']]),
                'freqs': {act: f, 'fold': 1 - f}, 'ev_bb': {act: edge, 'fold': 0.0},
                'detail': {'stack_bb': spec['stack'], 'role': role, 'edge_bb': edge, 'exploitability_bb': sol['exploitability'],
                           'shove_pct': sol['shove_pct'], 'call_pct': sol['call_pct'], 'equity_se_points': sol['equity_max_se_points']}}

    @staticmethod
    def shove_grid(spec):
        sol = pushfold.solve(spec['stack'], 0)
        role = spec['role']
        freq, edge = sol['shove' if role == 'shove' else 'call'], sol['shove_edge' if role == 'shove' else 'call_edge']
        act = 'shove' if role == 'shove' else 'call'
        actions = [{'label': act.capitalize(), 'color': 'allin' if role == 'shove' else 'pass'}, {'label': 'Fold', 'color': 'fold'}]
        values = {c: ([freq[i], 1 - freq[i]] if edge[i] is not None else None) for i, c in enumerate(sol['classes'])}
        return {'actions': actions, 'values': values,
                'note': f'How often the solved game {"shoves" if role == "shove" else "calls"} each starting hand at {spec["stack"]:g} bb. '
                        + ('' if role == 'shove' else 'Greyed hands are never faced with a shove in this game.')}

    # ---- the user's own chart
    def chart(self, spec):
        from . import charts as charts_module
        chart_set = self.charts.open(spec['set'])
        look = charts_module.lookup(chart_set, spec['spot'], spec['hand'])
        ranges = charts_module.chart_ranges(chart_set, spec['spot'])
        if look is None or ranges is None:
            raise ValueError(f'Nothing is painted for "{spec["spot"]}" in the chart set "{chart_set["name"]}" any more')
        return {'id': f'{spec["set"]}/{spec["spot"]}', 'label': f"your own chart '{chart_set['name']}' ({chart_set.get('key_label') or 'not solved'})",
                'version': f'r{chart_set["revision"]}-' + _digest(ranges, 8), 'freqs': dict(look), 'ev_bb': None,
                'detail': {'set': chart_set['name'], 'revision': chart_set['revision']}, 'ranges': ranges,
                'chart_set': chart_set}

    def chart_grid(self, spec, key):
        from . import charts as charts_module
        info = charts_module.spot_index(key['chart_set']['table'])[spec['spot']]
        acts = info['actions']
        actions = [{'label': a.capitalize(), 'color': c} for a, c in zip(acts, _colour([{'type': 'call' if a == 'call' else 'raise'} for a in acts]))]
        actions.append({'label': 'Fold', 'color': 'fold'})
        values = {}
        for c in CLASSES:
            got = charts_module.lookup(key['chart_set'], spec['spot'], c)
            values[c] = [got[a] for a in acts] + [got['fold']]
        return {'actions': actions, 'values': values,
                'note': f"What your own chart '{key['chart_set']['name']}' does with each starting hand in this spot. "
                        + (f"It is {key['chart_set']['key_label']}." if key['chart_set'].get('key_label') else 'It was not solved.')}

    # ---- a stored solve
    def solve_meta(self, ident):
        row = self.solves._row(ident)
        if row is None:
            raise ValueError('A solve this drill uses no longer exists')
        inputs = json.loads(row['inputs_json'])
        plan = inputs['plan']
        return {'row': row, 'bb': plan['bb'] or 1, 'title': row['title'], 'street': row['street'],
                'positions': {k: v['position'] for k, v in plan['sides'].items()}}

    def node(self, spec):
        out = self.solves.node({'solve': spec['solve'], 'steps': spec['steps']})
        view, head = out['view'], out['header']
        entry = view['entry']
        if entry is None or not entry.get('freq'):
            raise ValueError('That point is not reached in this solve any more')
        return out, view, head, entry

    # ---- a kept PLO river solve (ids look like "plo:<id>")
    def plo_solved(self, spec):
        if self.plo is None:
            raise ValueError('A solve this drill uses no longer exists')
        record = self.plo.get(spec['solve'][4:])
        result, bb = record['result'], record['bb']
        node = next((n for n in result['nodes'] if n['id'] == spec['node']), None)
        if node is None or not node.get('freq'):
            raise ValueError('That point is not reached in this solve any more')
        try:
            j = result['hands'][node['player']].index(spec['combo'])
        except ValueError:
            raise ValueError("That hand is not in the solve's range") from None
        strat, evs = node['strategy'][j], node['action_ev'][j]
        if strat is None or not (node['weight'][j] or 0) > 0:
            raise ValueError('That hand does not reach this point in the solve')
        expl = result['exploitability']
        bound_bb = round(expl['chips'] / bb, 4)
        label = (f"a {result['game_name']} river solve for ranges you listed yourself (assumptions, not anyone's real range), "
                 f"exploitable by at most {expl['pct_pot']:.2f}% of the pot")
        version = _digest([record['id'], result['iterations'], expl['chips'], strat, evs])
        return {'id': f'plo:{record["id"]}', 'label': label, 'version': version,
                'freqs': {str(i): strat[i] for i in range(len(strat))},
                'ev_bb': {str(i): evs[i] / bb for i in range(len(evs))},
                'close': {'bound_bb': bound_bb},
                'detail': {'exploitability_pct_pot': expl['pct_pot'], 'exploitability_bb': bound_bb, 'iterations': result['iterations'],
                           'solve': spec['solve'], 'ev_hand_bb': round(node['ev'][j] / bb, 4), 'game': result['game'],
                           'game_name': result['game_name']},
                '_plo': (record, node)}

    def solved(self, spec):
        if spec['solve'].startswith('plo:'):
            return self.plo_solved(spec)
        meta = self.solve_meta(spec['solve'])
        out, view, head, entry = self.node(spec)
        player = entry['player']
        try:
            j = head['hands'][player].index(spec['combo'])
        except ValueError:
            raise ValueError('That hand is not in the solve\'s range') from None
        strat = entry['strategy'][j]
        if strat is None or not (entry['weight'][j] or 0) > 0:
            raise ValueError('That hand does not reach this point in the solve')
        bb = meta['bb']
        evs = entry['action_ev'][j]
        expl = head['exploitability']
        label = f"a solve of this spot for assumed ranges, exploitable by at most {expl['pct_pot']:.2f}% of the pot"
        version = _digest([meta['row']['inputs_digest'], out['solve']['iterations'], expl['chips'], strat, evs])
        bound_bb = round(expl['chips'] / bb, 4)
        return {'id': f'solve:{spec["solve"]}', 'label': label, 'version': version,
                'freqs': {str(i): strat[i] for i in range(len(strat))},
                'ev_bb': {str(i): evs[i] / bb for i in range(len(evs))},
                'close': {'bound_bb': bound_bb},
                'detail': {'exploitability_pct_pot': expl['pct_pot'], 'exploitability_bb': bound_bb, 'iterations': out['solve']['iterations'],
                           'solve': spec['solve'], 'ev_hand_bb': round(entry['ev'][j] / bb, 4)},
                '_node': (meta, view, head, entry)}

    def solved_grid(self, key):
        if '_plo' in key:
            record, node = key['_plo']
            acts = node['actions']
            return {'actions': [{'label': a['label'], 'color': c} for a, c in zip(acts, _colour(acts))], 'values': {}, 'none': True,
                    'note': "The Hold'em grid does not apply to Omaha hands, so there is none here. The key above is this exact hand's "
                            'strategy in your solve.'}
        meta, view, head, entry = key['_node']
        p = entry['player']
        agg = {}
        for i, name in enumerate(head['hands'][p]):
            w = entry['weight'][i]
            if not (w and w > 0) or not entry['strategy'][i]:
                continue
            c = head['classes'][p][i]
            o = agg.setdefault(c, [0.0, [0.0] * len(entry['actions'])])
            o[0] += w
            for a, s in enumerate(entry['strategy'][i]):
                o[1][a] += w * s
        values = {c: [round(x / w, 4) for x in f] for c, (w, f) in agg.items()}
        colours = _colour(entry['actions'])
        return {'actions': [{'label': a['label'], 'color': col} for a, col in zip(entry['actions'], colours)], 'values': values,
                'note': 'The mix of actions across the hands of this range that reach this point (hands that are not in the range here are blank).'}

    def for_question(self, question):
        spec = question['spec']
        if question['type'] in OMAHA_TYPES:
            from . import omahadrills
            if question['type'] == 'ochart':
                return omahadrills.key_ochart(self, spec)
            return omahadrills.key_ahead(spec) if question['type'] == 'ahead' else omahadrills.key_inout(spec)
        if question['type'] == 'shove':
            return self.shove(spec)
        if question['type'] == 'chart':
            return self.chart(spec)
        return self.solved(spec)

    def grid(self, question, key):
        if question['type'] in OMAHA_TYPES:
            from . import omahadrills
            return {'none': True, 'actions': [], 'values': {}, 'note': omahadrills.grid_note(question)}
        if question['type'] == 'shove':
            return self.shove_grid(question['spec'])
        if question['type'] == 'chart':
            return self.chart_grid(question['spec'], key)
        return self.solved_grid(key)


# --------------------------------------------------------------------------- questions
def _qkey(kind, spec):
    return _digest({'t': kind, 's': spec}, 16)


def _weighted(rng, items, weights):
    return rng.choices(items, weights=weights, k=1)[0]


def _shove_question(setup, seed, n):
    rng = rng_for(seed, n)
    lo, hi = setup['band']
    stacks = [lo + 0.5 * k for k in range(int(round((hi - lo) / 0.5)) + 1)]
    stack = rng.choice(stacks)
    role = setup['role'] if setup['role'] != 'mixed' else rng.choice(('shove', 'call'))
    sol = pushfold.solve(stack, 0)
    edges = sol['shove_edge'] if role == 'shove' else sol['call_edge']
    pool = [(c, edges[i]) for i, c in enumerate(sol['classes']) if edges[i] is not None]
    if setup.get('borderline'):
        near = [(c, e) for c, e in pool if abs(e) <= setup['gap']]
        if not near:                                          # no hand is that close: take the five closest
            near = sorted(pool, key=lambda p: (abs(p[1]), CLASSES.index(p[0])))[:5]
        pool = near
    hand = _weighted(rng, [c for c, _ in pool], [combos_of(c) for c, _ in pool])
    cards = list(rng.choice(class_cards(hand)))
    spec = {'stack': stack, 'role': role, 'hand': hand, 'cards': cards}
    if role == 'shove':
        prompt = (f'You are the small blind (on the button) with {stack:g} bb effective. Blinds 0.5 and 1, no ante. '
                  'It is your turn: shove all-in or fold?')
        actions = [{'id': 'shove', 'label': 'Shove', 'key': 's'}, {'id': 'fold', 'label': 'Fold', 'key': 'f'}]
        spot = 'Shover (small blind)'
    else:
        prompt = (f'You are the big blind with {stack:g} bb effective. Blinds 0.5 and 1, no ante. '
                  'The small blind shoves all-in. Call or fold?')
        actions = [{'id': 'call', 'label': 'Call', 'key': 'c'}, {'id': 'fold', 'label': 'Fold', 'key': 'f'}]
        spot = 'Caller (big blind)'
    return {'type': 'shove', 'hand': hand, 'cards': cards, 'prompt': prompt, 'actions': actions, 'spot': spot,
            'band': band_of(stack), 'stack_bb': stack, 'role': role, 'spec': spec,
            'context': f'Effective stack {stack:g} bb. Answer key: {KEY_SHOVE}.'}


def _chart_question(keys, setup, seed, n):
    from . import charts as charts_module
    rng = rng_for(seed, n)
    chart_set = keys.charts.open(setup['set'])
    spot = rng.choice(setup['spots'])
    info = charts_module.spot_index(chart_set['table']).get(spot)
    if info is None:
        raise ValueError(f'"{spot}" is not a spot of the chart set "{chart_set["name"]}"')
    pool = list(CLASSES)
    if setup.get('hands') == 'playable':
        ranges = charts_module.chart_ranges(chart_set, spot) or {}
        pool = [c for c in CLASSES if any(r.get(c, 0) > 0 for r in ranges.values())] or pool
    hand = _weighted(rng, pool, [combos_of(c) for c in pool])
    cards = list(rng.choice(class_cards(hand)))
    acts = info['actions']
    actions = [{'id': a, 'label': a.capitalize(), 'key': _key_letter(a, i)} for i, a in enumerate(acts)] + [{'id': 'fold', 'label': 'Fold', 'key': 'f'}]
    spec = {'set': setup['set'], 'spot': spot, 'hand': hand, 'cards': cards}
    return {'type': 'chart', 'hand': hand, 'cards': cards, 'spot': info['label'], 'actions': actions, 'spec': spec,
            'prompt': f'{info["label"]}. {chart_set["table"]} table, about {chart_set["stack_bb"]:g} bb deep. What does your chart do with this hand?',
            'context': f"Answer key: your own chart '{chart_set['name']}' ({chart_set.get('key_label') or 'not solved'})."}


def _answer_actions(acts):
    """The answer buttons of a solved question: id, label (with the bet size) and the key that picks it."""
    letters = []
    k = 0
    for a in acts:
        if a['type'] in ('fold', 'check', 'call'):
            letters.append({'fold': 'f', 'check': 'x', 'call': 'c'}[a['type']])
        elif a.get('allin'):
            letters.append('a')
        else:
            k += 1
            letters.append(str(k))
    return [{'id': str(j), 'label': (f"{a['label']} ({+a['pct']}% pot)" if a['type'] in ('bet', 'raise') and a.get('pct') is not None and not a.get('allin') else a['label']),
             'key': letters[j]} for j, a in enumerate(acts)]


def _plo_question(keys, sid, rng):
    """A question from a kept PLO river solve: a decision point (more likely the more often play reaches it) and one of the
    hands of that player's list that reaches it (more likely the heavier its weight)."""
    if keys.plo is None:
        raise ValueError('A solve this drill uses no longer exists')
    record = keys.plo.get(sid[4:])
    result, bb = record['result'], record['bb']
    nodes = [n for n in result['nodes'] if n.get('freq') and (n.get('reach') or 0) >= 0.02]
    if not nodes:
        raise ValueError('That solve has no decision to ask about')
    node = nodes[_weighted(rng, list(range(len(nodes))), [n['reach'] for n in nodes])]
    p = node['player']
    live = [i for i in range(len(result['hands'][p])) if (node['weight'][i] or 0) > 0 and node['strategy'][i]]
    i = _weighted(rng, live, [node['weight'][k] for k in live])
    combo = result['hands'][p][i]
    cards = [combo[k:k + 2] for k in range(0, len(combo), 2)]
    pot_bb = node['pot'] / bb
    facing = abs(node['committed'][0] - node['committed'][1]) / bb
    who = result['players'][p].lower()
    prompt = (f'{result["game_name"]} river solve, {who}. Board {" ".join(result["board"])}. Pot {pot_bb:g} bb'
              + (f', facing a bet of {facing:g} bb' if facing > 0 else ', no bet to face') + '. What do you do?')
    summary = (f"Kept solve of {result['game_name']}, river {' '.join(result['board'])}. {result['game_name']} ranges in it were listed by you "
               f"and are assumptions. {len(live)} hands reach this point; {node['reach'] * 100:.0f}% of the time play gets here.")
    return {'type': 'solved', 'hand': combo, 'cards': cards, 'spot': f'river, {who}, {result["game_name"]}', 'actions': _answer_actions(node['actions']),
            'prompt': prompt, 'spec': {'solve': sid, 'node': node['id'], 'combo': combo, 'hand': combo}, 'board': result['board'],
            'pot_bb': round(pot_bb, 3), 'facing_bb': round(facing, 3), 'trail': [], 'street': 'river',
            'solve_title': f"{result['game_name']} river {' '.join(result['board'])}", 'game': result['game'], 'context': summary, 'band': ''}


def _solved_question(keys, setup, seed, n):
    rng = rng_for(seed, n)
    fixed = setup.get('node')
    sid = fixed['solve'] if fixed else rng.choice(setup['solves'])
    if sid.startswith('plo:'):
        return _plo_question(keys, sid, rng)
    meta = keys.solve_meta(sid)

    def node(steps):
        return keys.solves.node({'solve': sid, 'steps': steps})

    def settle(steps, out):
        """Pick cards until the view is a decision node."""
        for _ in range(4):
            v = out['view']
            if not v['chance']:
                break
            steps.append({'card': rng.choice(v['chance']['cards'])['card']})
            out = node(steps)
        return out

    steps, out = None, None
    if fixed:
        steps = [dict(s) for s in fixed['steps']]
        out = node(steps)
    else:
        for _ in range(6):
            depth = rng.choice((0, 0, 1, 1, 2, 3))
            steps = []
            out = node(steps)
            taken = 0
            while taken < depth:
                v = out['view']
                if v['chance']:
                    steps.append({'card': rng.choice(v['chance']['cards'])['card']})
                    out = node(steps)
                    continue
                e = v['entry']
                if not e or not e.get('freq'):
                    break
                options = [i for i, c in enumerate(e['children']) if 'end' not in c and e['freq'][i] > 0.01]
                if not options:
                    break
                i = _weighted(rng, options, [e['freq'][i] for i in options])
                steps.append({'a': i})
                out = node(steps)
                taken += 1
            out = settle(steps, out)
            e = out['view']['entry']
            if e and e.get('freq'):
                break
        else:
            steps, out = [], node([])
    out = settle(steps, out)
    view, head, entry = out['view'], out['header'], out['view']['entry']
    if entry is None or not entry.get('freq'):
        raise ValueError('That point is not reached in this solve')
    p = entry['player']
    live = [i for i, name in enumerate(head['hands'][p]) if (entry['weight'][i] or 0) > 0 and entry['strategy'][i]]
    i = _weighted(rng, live, [entry['weight'][k] for k in live])
    combo = head['hands'][p][i]
    cards = [combo[:2], combo[2:]]
    bb = meta['bb']
    side = 'oop' if p == 0 else 'ip'
    pot_bb = entry['pot'] / bb
    committed = entry.get('committed') or [0, 0]
    facing = abs(committed[0] - committed[1]) / bb
    street = view['street']
    who = f"{head['players'][p].lower()} ({meta['positions'][side]})"
    prompt = (f'{street.capitalize()} solve, {who}. Board {" ".join(view["board"])}. Pot {pot_bb:g} bb'
              + (f', facing a bet of {facing:g} bb' if facing > 0 else ', no bet to face') + '. What do you do?')
    actions = _answer_actions(entry['actions'])
    spec = {'solve': sid, 'steps': steps, 'combo': combo, 'hand': class_of(cards)}
    summary = (f"Solve '{meta['title']}' ({meta['street']} onward). The ranges in it are assumptions. "
               f"{len(live)} hands reach this point; {entry['reach'] * 100:.0f}% of the time play gets here.")
    return {'type': 'solved', 'hand': class_of(cards), 'cards': cards, 'spot': f'{street}, {head["players"][p].lower()}', 'actions': actions,
            'prompt': prompt, 'spec': spec, 'board': view['board'], 'pot_bb': round(pot_bb, 3), 'facing_bb': round(facing, 3),
            'trail': view['trail'], 'street': street, 'solve_title': meta['title'], 'context': summary,
            'band': ''}


def make_question(keys, kind, setup, seed, n):
    """Question number `n` (from 1) of a run of this kind, setup and seed: always the same question."""
    if kind in OMAHA_TYPES:
        from . import omahadrills
        q = omahadrills.make(keys, kind, setup, seed, n)
    elif kind == 'shove':
        q = _shove_question(setup, seed, n)
    elif kind == 'chart':
        q = _chart_question(keys, setup, seed, n)
    elif kind == 'solved':
        q = _solved_question(keys, setup, seed, n)
    elif kind == 'pfring':
        raise ValueError('That run belongs to the Short-stack trainer (Solver tab). Resume or repeat it there.')
    elif kind == 'eqdrill':
        raise ValueError('That run belongs to the Equity drill (Solver tab). Resume or repeat it there.')
    elif kind == 'studdrill':
        raise ValueError('That run belongs to the Stud and Razz trainer (Solver tab). Resume or repeat it there.')
    elif kind == 'discard':
        raise ValueError('That run belongs to the Pineapple discard drill (Solver tab). Resume or repeat it there.')
    else:
        raise ValueError('Unknown kind of drill')
    q.update(v=QUESTION_VERSION, n=n, qkey=_qkey(q['type'], q['spec']))
    return q


def public(question):
    """What the page may see before answering: everything but the spec the key is looked up with."""
    return {k: v for k, v in question.items() if k != 'spec'}


# --------------------------------------------------------------------------- missed-hands deck
def is_miss(grade):
    return grade in ('wrong', 'timeout')


def deck_state(deck, grades):
    """The missed-hands deck is played in a fixed order from the stored answers, so it is a pure function of them.
    `deck` is the list of questions; `grades` is {n: grade} for the answered questions 1..k.
    Returns (index of the deck question to ask next or None when the deck is empty, how many are still waiting)."""
    queue = list(range(len(deck)))
    tries = Counter()
    n = 0
    while queue:
        n += 1
        i = queue.pop(0)
        if n not in grades:
            return i, len(queue) + 1
        if is_miss(grades[n]) and tries[i] < DECK_TRIES:
            tries[i] += 1
            queue.insert(min(DECK_RETURN, len(queue)), i)
    return None, 0


# --------------------------------------------------------------------------- stats
def compute_stats(runs, rows):
    """Results of drills as a pure function of stored rows. `runs` is [{id, created, kind}]; `rows` is the answers:
    [{run, n, answered, type, grade, ev, question}], where `question` is the stored question (type, hand, spot, band...)."""
    rows = sorted((r for r in rows if r['type'] not in ('eqdrill', 'studdrill', 'discard')), key=lambda r: (r['run'], r['n']))     # the Equity drill (equitydrill.py) guesses a number: it has no hits or misses
    counts = Counter(r['grade'] for r in rows)
    n = len(rows)
    hits = counts['correct'] + counts['mixed']

    def summary(items):
        k = len(items)
        h = sum(1 for r in items if r['grade'] in HITS)
        ev = [r['ev'] for r in items if r['ev'] is not None]
        return {'n': k, 'hits': h, 'correct': sum(1 for r in items if r['grade'] == 'correct'),
                'misses': sum(1 for r in items if is_miss(r['grade'])),
                'accuracy': round(h / k, 4) if k else None,
                'avg_ev_given_up_bb': round(sum(ev) / len(ev), 4) if ev else None, 'ev_n': len(ev)}

    def group(keyfn, order):
        bucket = {}
        for r in rows:
            k = keyfn(r)
            if k:
                bucket.setdefault(k, []).append(r)
        return [{'key': k, **summary(v)} for k, v in sorted(bucket.items(), key=lambda kv: order(kv[0]))]

    heat = {}
    for c in CLASSES:
        items = [r for r in rows if r['question'].get('hand') == c and r['type'] not in OMAHA_TYPES]
        if items:
            s = summary(items)
            heat[c] = {'n': s['n'], 'misses': s['misses'], 'rate': round(s['misses'] / s['n'], 4),
                       'avg_ev_given_up_bb': s['avg_ev_given_up_bb']}
    trend = []
    for run in sorted(runs, key=lambda r: (r['created'], r['id'])):
        items = [r for r in rows if r['run'] == run['id']]
        if items:
            s = summary(items)
            trend.append({'run': run['id'], 'created': run['created'], 'kind': run['kind'], 'n': s['n'], 'accuracy': s['accuracy'],
                          'avg_ev_given_up_bb': s['avg_ev_given_up_bb']})
    out = {'answers': n, 'runs': len(trend), **summary(rows), 'counts': {g: counts[g] for g in GRADES}, 'hits': hits,
           'by_type': group(lambda r: r['type'], lambda k: TYPES.index(k) if k in TYPES else len(TYPES)),     # the short-stack trainer's rows (type pfring, pftrainer.py) come after these
           'by_band': group(lambda r: r['question'].get('band') or None, _band_sort),
           'by_spot': group(lambda r: r['question'].get('spot') or None, lambda k: k),
           'by_class': group(lambda r: (r['question'].get('hand') or None) if r['type'] not in OMAHA_TYPES else None, lambda k: CLASSES.index(k)),
           'heat': heat, 'trend': trend, 'definitions': [{'name': a, 'text': b} for a, b in DEFINITIONS]}
    from . import omahadrills
    omaha = omahadrills.stats_block([r for r in rows if r['type'] in OMAHA_TYPES], summary)
    if omaha:
        out['omaha'] = omaha                                  # only when there are Omaha answers, so Hold'em digests do not change
    out['digest'] = hashlib.sha256(canonical(out).encode()).hexdigest()[:16]
    return out


# --------------------------------------------------------------------------- setup
def _number(value, name, low, high):
    if type(value) is bool or not isinstance(value, (int, float)) or value != value or not low <= value <= high:
        raise ValueError(f'{name} must be a number from {low:g} to {high:g}')
    return float(value)


def _half(v):
    return round(v * 2) / 2


def normalize_setup(kind, raw, keys):
    """The setup of a run, checked and completed (snapshots of the chart spots and the solves are taken here, so a
    repeated run asks the same questions). Raises ValueError with a message the page can show."""
    if type(raw) is not dict:
        raise ValueError('The drill setup must be an object')
    if kind in OMAHA_TYPES:
        from . import omahadrills
        return omahadrills.normalize(kind, raw, keys)
    if kind == 'shove':
        band = raw.get('band', [5, 10])
        if type(band) is not list or len(band) != 2:
            raise ValueError('The stack band must be two numbers, from and to')
        lo = _half(_number(band[0], 'The lowest stack', *STACK_RANGE))
        hi = _half(_number(band[1], 'The highest stack', *STACK_RANGE))
        if lo > hi:
            raise ValueError('The lowest stack cannot be above the highest')
        role = raw.get('role', 'mixed')
        if role not in ('shove', 'call', 'mixed'):
            raise ValueError('role must be shove, call or mixed')
        if type(raw.get('borderline', False)) is not bool:
            raise ValueError('borderline must be true or false')
        out = {'band': [lo, hi], 'role': role, 'borderline': raw.get('borderline', False)}
        out['gap'] = round(_number(raw.get('gap', DEFAULT_GAP), 'The EV gap', *GAP_RANGE), 3)
        return out
    if kind == 'chart':
        from . import charts as charts_module
        ident = raw.get('set')
        chart_set = keys.charts.open(ident)
        spots = raw.get('spots')
        if spots is None or spots == []:
            spots = [s['id'] for s in charts_module.spots(chart_set['table']) if charts_module.chart_ranges(chart_set, s['id'])]
        if type(spots) is not list or len(spots) > 60 or not all(type(s) is str for s in spots):
            raise ValueError('spots must be a list of spot ids')
        index = charts_module.spot_index(chart_set['table'])
        for s in spots:
            if s not in index:
                raise ValueError(f'"{s}" is not a spot at a {chart_set["table"]} table')
            if not charts_module.chart_ranges(chart_set, s):
                raise ValueError(f'Nothing is painted for "{index[s]["label"]}" in "{chart_set["name"]}". Paint it first or leave it out.')
        if not spots:
            raise ValueError(f'Nothing is painted in "{chart_set["name"]}" yet, so there is nothing to drill.')
        hands = raw.get('hands', 'all')
        if hands not in ('all', 'playable'):
            raise ValueError('hands must be all or playable')
        return {'set': ident, 'spots': sorted(set(spots), key=lambda s: [x['id'] for x in charts_module.spots(chart_set['table'])].index(s)),
                'hands': hands}
    if kind == 'solved':
        listed = {r['id']: r for r in keys.solves.list({})['solves'] if _usable(r)}
        if keys.plo is not None:
            listed.update({f"plo:{m['id']}": m for m in keys.plo.list()})
        if not listed:
            raise ValueError('There are no finished solves yet. Open a reviewed hand on the Hands tab, press "Solve this hand", '
                             'and come back when it has finished.')
        ids = raw.get('solves')
        node = raw.get('node')
        if node is not None:
            if type(node) is not dict or node.get('solve') not in listed or node['solve'].startswith('plo:') or type(node.get('steps')) is not list:
                raise ValueError('That solve is not one of the finished solves')
            steps = []
            for s in node['steps']:
                if type(s) is dict and type(s.get('a')) is int and set(s) == {'a'}:
                    steps.append({'a': s['a']})
                elif type(s) is dict and type(s.get('card')) is str and set(s) == {'card'}:
                    steps.append({'card': s['card']})
                else:
                    raise ValueError('A step must be an action number or a card')
            keys.node({'solve': node['solve'], 'steps': steps})
            return {'solves': [node['solve']], 'node': {'solve': node['solve'], 'steps': steps}}
        if ids is None or ids == []:
            ids = sorted(listed)
        if type(ids) is not list or len(ids) > 200 or not all(type(i) is str for i in ids):
            raise ValueError('solves must be a list of solve ids')
        for i in ids:
            if i not in listed:
                raise ValueError('One of those solves is not finished or no longer exists')
        return {'solves': sorted(set(ids)), 'node': None}
    raise ValueError('Unknown kind of drill')


def _usable(row):
    return (row.get('status') in ('done', 'stopped') and row.get('has_state') and row.get('exploitability_pct') is not None
            and row.get('kind', 'solve') == 'solve')            # a locked solve or a re-solved sub-tree is not an answer key


# --------------------------------------------------------------------------- the service: runs stored in played.db
def _check_run_id(value):
    if type(value) is not str or not RUN_ID.fullmatch(value):
        raise ValueError('That is not a drill run')
    return value


def _choice(data, name, allowed, default):
    value = data.get(name, default)
    if type(value) is bool or value not in allowed:
        raise ValueError(f'{name} must be one of: ' + ', '.join(str(a) for a in allowed))
    return value


class DrillService:
    """Drill runs and their answers (tables `drill_runs`, `drill_answers`, `drill_grade_history` of played.db)."""

    def __init__(self, history, charts, solves, plo=None, omaha=None):
        self.history, self.charts, self.solves, self.plo, self.omaha = history, charts, solves, plo, omaha
        self.keys = Keys(charts, solves, plo, omaha)

    # ---- rows
    def _connect(self, create=True):
        return self.history.connect(create=create)

    @staticmethod
    def _run_dict(row):
        return {'id': row['id'], 'created': row['created'], 'finished': row['finished'], 'kind': row['kind'], 'seed': row['seed'],
                'planned': row['planned'], 'timer': row['timer_seconds'], 'setup': json.loads(row['setup_json']),
                'version': row['version'], 'repeat_of': row['repeat_of']}

    def _run(self, ident, conn=None):
        _check_run_id(ident)
        own = conn is None
        conn = conn or self._connect(create=False)
        try:
            row = conn.execute('SELECT * FROM drill_runs WHERE id = ?', (ident,)).fetchone() if conn else None
        finally:
            if own and conn:
                conn.close()
        if row is None:
            raise ValueError('That drill run does not exist')
        return self._run_dict(row)

    @staticmethod
    def _answers(conn, ident):
        return [dict(r) for r in conn.execute('SELECT * FROM drill_answers WHERE run_id = ? ORDER BY n', (ident,))]

    def _view(self, run, answers):
        counts = Counter(a['grade'] for a in answers)
        out = {k: run[k] for k in ('id', 'created', 'finished', 'kind', 'seed', 'planned', 'timer', 'repeat_of')}
        setup = run['setup']
        out['setup'] = {k: v for k, v in setup.items() if k != 'deck'}
        out.update(answered=len(answers), counts={g: counts[g] for g in GRADES}, active=run['finished'] is None)
        if run['kind'] == 'deck':
            out['deck_size'] = len(setup['deck'])
        return out

    # ---- starting
    def start(self, data):
        if self.history is None:
            raise ValueError('Drills need the played-hand database, which needs PokerKit')
        repeat = data.get('repeat')
        if repeat is not None:
            src = self._run(repeat)
            if src['kind'] == 'deck':
                raise ValueError('A missed-hands deck is built from your history each time, so it cannot be repeated. Start a new one.')
            kind, seed, planned, timer = src['kind'], src['seed'], src['planned'], src['timer']
            setup = src['setup']                           # the stored snapshot: the same spots, chart set and solves
        else:
            kind = _choice(data, 'kind', KINDS, None)
            planned = 0 if kind == 'deck' else _choice(data, 'count', COUNTS, 10)
            timer = _choice(data, 'timer', TIMERS, 0)
            seed = data.get('seed')
            if seed in (None, ''):
                seed = str(secrets.randbelow(900000) + 100000)
            elif type(seed) is int and not isinstance(seed, bool) and 0 <= seed < 10 ** 12:
                seed = str(seed)
            elif type(seed) is not str or not SEED.fullmatch(seed.strip()):
                raise ValueError('The seed can be letters, digits, dots, dashes and underscores, up to 40 characters')
            seed = seed.strip()
            setup = self._deck_setup(data.get('setup') or {}) if kind == 'deck' else normalize_setup(kind, data.get('setup') or {}, self.keys)
        ident = self.history.new_session_id()
        run = {'id': ident, 'created': self.history._stamp(), 'finished': None, 'kind': kind, 'seed': seed, 'planned': planned,
               'timer': timer, 'setup': setup, 'version': QUESTION_VERSION, 'repeat_of': repeat}
        first = self._next_question(run, [])               # a setup that cannot ask question 1 is refused now
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute('INSERT INTO drill_runs (id, created, finished, kind, seed, planned, timer_seconds, setup_json, version, repeat_of)'
                             ' VALUES (?,?,?,?,?,?,?,?,?,?)', (ident, run['created'], None, kind, seed, planned, timer, canonical(setup),
                                                                QUESTION_VERSION, repeat))
            finally:
                conn.close()
        return {'run': self._view(run, []), 'question': public(first) if first else None, 'rules': {'grading': GRADING_RULE, 'deck': DECK_RULE}}

    def _deck_setup(self, raw):
        types = raw.get('types', list(TYPES))
        if type(types) is not list or not types or not all(t in TYPES for t in types):
            raise ValueError('types must be a list of: ' + ', '.join(TYPES))
        low, high, default = DECK_LIMIT
        limit = raw.get('limit', default)
        if type(limit) is not int or not low <= limit <= high:
            raise ValueError(f'limit must be a whole number from {low} to {high}')
        deck, skipped = [], 0
        for q in self.missed(types):
            if len(deck) >= limit:
                break
            try:
                self.keys.for_question(q)
            except (ValueError, KeyError, OSError, IndexError):
                skipped += 1
                continue
            deck.append(q)
        if not deck:
            raise ValueError('There is nothing to re-drill: no question in your history has a latest answer that was wrong or timed out'
                             + (f' with an answer key that still exists ({skipped} lost theirs)' if skipped else '') + '.')
        return {'types': sorted(set(types), key=TYPES.index), 'limit': limit, 'deck': deck, 'skipped': skipped}

    # ---- the missed-hands deck
    def missed(self, types=TYPES, until=None):
        """The deck's questions, oldest miss first: each distinct question whose latest answer was wrong or timed out.
        `until` (a UTC timestamp) counts only the answers given before it: the deck as it stood then (goals check-ins)."""
        conn = self._connect(create=False)
        if conn is None:
            return []
        try:
            # rowid is insertion order: timestamps have one-second resolution, so two runs answered within the same
            # second would otherwise be ordered by their random run ids and an older miss could mask a newer right answer
            rows = conn.execute('SELECT rowid AS seq, run_id, n, answered, type, qkey, question_json, grade FROM drill_answers'
                                + (' WHERE answered < ?' if until else '') + ' ORDER BY rowid', (until,) if until else ()).fetchall()
        finally:
            conn.close()
        latest = {}
        for r in rows:
            latest[r['qkey']] = r
        out = [r for r in latest.values() if is_miss(r['grade']) and r['type'] in types]
        out.sort(key=lambda r: r['seq'])
        return [json.loads(r['question_json']) for r in out]

    # ---- asking and answering
    def _next_question(self, run, answers):
        n = len(answers) + 1
        if run['kind'] == 'deck':
            i, _ = deck_state(run['setup']['deck'], {a['n']: a['grade'] for a in answers})
            if i is None:
                return None
            return {**run['setup']['deck'][i], 'n': n}
        if run['planned'] and n > run['planned']:
            return None
        return make_question(self.keys, run['kind'], run['setup'], run['seed'], n)

    def question(self, data):
        run = self._run(data.get('run'))
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run['id'])
        finally:
            conn.close()
        if run['finished'] is not None:
            raise ValueError('This run is finished')
        q = self._next_question(run, answers)
        if q is None:
            self._finish(run['id'])
            return {'run': self._view({**run, 'finished': 'now'}, answers), 'done': True}
        out = {'run': self._view(run, answers), 'question': public(q)}
        if run['kind'] == 'deck':
            _, left = deck_state(run['setup']['deck'], {a['n']: a['grade'] for a in answers})
            out['waiting'] = left
        return out

    def answer(self, data):
        run = self._run(data.get('run'))
        if run['finished'] is not None:
            raise ValueError('This run is finished')
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run['id'])
        finally:
            conn.close()
        n = data.get('n')
        if type(n) is not int or n != len(answers) + 1:
            raise ValueError(f'The next question is number {len(answers) + 1}' if type(n) is int and n > len(answers) else 'That question was already answered')
        q = self._next_question(run, answers)
        if q is None:
            raise ValueError('This run has no more questions')
        timeout = data.get('timeout') is True
        action = data.get('action')
        millis = data.get('millis')
        if millis is not None and (type(millis) is not int or not 0 <= millis <= 36_000_000):
            raise ValueError('millis must be a whole number of milliseconds')
        if timeout:
            if not run['timer']:
                raise ValueError('This run has no timer')
            action = None
        elif type(action) is not str or action not in {a['id'] for a in q['actions']}:
            raise ValueError('Choose one of the answers to this question')
        if not timeout and data.get('band') is not None:
            band = data['band']
            if q['type'] != 'ahead' or not q.get('ahead', {}).get('bands') or type(band) is not int or not 0 <= band < 5:
                raise ValueError('That question has no equity band to choose')
            action = f'{action}#{band}'
        key = self.keys.for_question(q)
        got = grade_answer(q, action, key)
        grid = self.keys.grid(q, key)
        now = self.history._stamp()
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    if conn.execute('SELECT 1 FROM drill_answers WHERE run_id = ? AND n = ?', (run['id'], n)).fetchone():
                        raise ValueError('That question was already answered')
                    conn.execute('INSERT INTO drill_answers (run_id, n, answered, type, qkey, question_json, answer, millis, grade, freq,'
                                 ' ev_given_up_bb, key_id, key_version, key_label, detail_json, graded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                                 (run['id'], n, now, q['type'], q['qkey'], canonical(q), action or '', millis, got['grade'], got['freq'],
                                  got['ev_given_up_bb'], got['key_id'], got['key_version'], got['key_label'], canonical(got['detail']), now))
                    conn.execute('COMMIT')
                except BaseException:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                    raise
            finally:
                conn.close()
        from . import activity as activity_module
        self.history.emit('drills', activity_module.local_day(now)[0])
        answers.append({'n': n, 'grade': got['grade']})
        done = (bool(run['planned']) and n >= run['planned']) or (run['kind'] == 'deck' and deck_state(
            run['setup']['deck'], {a['n']: a['grade'] for a in answers})[0] is None)
        if done:
            self._finish(run['id'])
        counts = Counter(a['grade'] for a in answers)
        badge = None
        if q['type'] == 'ahead' and got['grade'] == 'mixed':
            badge = 'Right favourite, band off'
        return {'n': n, 'grade': got['grade'], 'badge': badge, 'accepted': got['grade'] in HITS, 'freq': got['freq'], 'mixed_spot': got['mixed_spot'],
                'message': got['message'], 'key': {'id': got['key_id'], 'version': got['key_version'], 'label': got['key_label']},
                'chosen': action, 'actions': q['actions'], 'freqs': got['detail']['freqs'], 'ev_given_up_bb': got['ev_given_up_bb'],
                'ev_bb': got['detail']['ev_bb'], 'why': self._why(q, got), 'detail': got['detail'] if q['type'] in OMAHA_TYPES else None, 'grid': grid, 'hand': q['hand'], 'done': done,
                'progress': {'answered': len(answers), 'planned': run['planned'], 'counts': {g: counts[g] for g in GRADES}}}

    @staticmethod
    def _why(q, got):
        if q['type'] in OMAHA_TYPES:
            from . import omahadrills
            return omahadrills.why(q, got)
        d, label = got['detail'], {a['id']: a['label'] for a in q['actions']}
        lines = [f'How the key plays this hand: ' + ', '.join(f'{label[a].lower()} {pct(f)}' for a, f in d['freqs'].items()) + '.']
        if q['type'] == 'shove':
            word = 'Shoving' if d['role'] == 'shove' else 'Calling'
            lines.append(f'{word} is worth {bbs(d["edge_bb"])} compared with folding at {d["stack_bb"]:g} bb in this game.')
            lines.append(f'The game shoves {d["shove_pct"]:.1f}% of hands and the big blind calls {d["call_pct"]:.1f}%. Exploitability {d["exploitability_bb"]:.4f} bb per hand; '
                         f'equity table error up to ±{d["equity_se_points"]:.2f} points.')
        elif q['type'] == 'chart':
            lines.append('This is your own chart, so there are no EVs: it says what you decided to do, not what is best.')
        else:
            evs = d['ev_bb']
            lines.append('EV of each action with this hand: ' + ', '.join(f'{label[a].lower()} {bbs(v)}' for a, v in evs.items()) + '.')
            if got['ev_given_up_bb'] is not None:
                lines.append(f'You gave up {got["ev_given_up_bb"]:.2f} bb against the best action.' if got['ev_given_up_bb'] > 0 else 'That was the best action by EV.')
            lines.append(f'The solve\'s exploitability is {d["exploitability_pct_pot"]:.2f}% of the pot (about {d["exploitability_bb"]:.2f} bb). '
                         'Differences smaller than that are too close to call.')
        return lines

    def _finish(self, ident):
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute('BEGIN IMMEDIATE')
                n = conn.execute('SELECT COUNT(*) FROM drill_answers WHERE run_id = ?', (ident,)).fetchone()[0]
                if n:
                    conn.execute('UPDATE drill_runs SET finished = COALESCE(finished, ?) WHERE id = ?', (self.history._stamp(), ident))
                else:
                    conn.execute('DELETE FROM drill_runs WHERE id = ?', (ident,))       # a run nobody answered leaves nothing behind
                conn.execute('COMMIT')
            except BaseException:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                raise
            finally:
                conn.close()

    def finish(self, data):
        run = self._run(data.get('run'))
        self._finish(run['id'])
        try:
            return self.results({'run': run['id']})
        except ValueError:
            return {'run': None, 'empty': True}

    # ---- reading results
    def _stat_rows(self, conn, where='', args=()):
        rows = conn.execute('SELECT run_id, n, answered, type, grade, ev_given_up_bb, question_json FROM drill_answers'
                            + (f' WHERE {where}' if where else '') + ' ORDER BY run_id, n', args).fetchall()
        return [{'run': r['run_id'], 'n': r['n'], 'answered': r['answered'], 'type': r['type'], 'grade': r['grade'],
                 'ev': r['ev_given_up_bb'], 'question': json.loads(r['question_json'])} for r in rows]

    def stats(self, data):
        kind = data.get('type')
        if kind is not None and kind not in TYPES:
            raise ValueError('type must be one of: ' + ', '.join(TYPES))
        run = data.get('run')
        conn = self._connect(create=False)
        if conn is None:
            return {'stats': compute_stats([], []), 'type': kind, 'run': run}
        try:
            where, args = [], []
            if run:
                where.append('run_id = ?')
                args.append(_check_run_id(run))
                self._run(run, conn)
            if kind:
                where.append('type = ?')
                args.append(kind)
            rows = self._stat_rows(conn, ' AND '.join(where), args)
            runs = [{'id': r['id'], 'created': r['created'], 'kind': r['kind']} for r in conn.execute('SELECT id, created, kind FROM drill_runs')]
        finally:
            conn.close()
        return {'stats': compute_stats(runs, rows), 'type': kind, 'run': run}

    def results(self, data):
        run = self._run(data.get('run'))
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run['id'])
            rows = self._stat_rows(conn, 'run_id = ?', (run['id'],))
        finally:
            conn.close()
        if not answers:
            raise ValueError('Nothing was answered in this run')
        from . import omahadrills
        labels = {}
        questions = []
        for a, r in zip(answers, rows):
            q = r['question']
            label = {x['id']: x['label'] for x in q['actions']}
            questions.append({'n': a['n'], 'type': a['type'], 'hand': q['hand'], 'cards': q['cards'], 'spot': q['spot'], 'grade': a['grade'],
                              'answer': a['answer'], 'answer_label': label.get(a['answer'], '') or (omahadrills.answer_label(q, a['answer']) if q['type'] in OMAHA_TYPES else ''), 'freq': a['freq'], 'millis': a['millis'],
                              'ev_given_up_bb': a['ev_given_up_bb'], 'key_label': a['key_label'], 'key_version': a['key_version']})
        stats = compute_stats([{'id': run['id'], 'created': run['created'], 'kind': run['kind']}], rows)
        return {'run': self._view(run, answers), 'stats': stats, 'questions': questions, 'rules': {'grading': GRADING_RULE, 'deck': DECK_RULE}}

    def run(self, data):
        run = self._run(data.get('run'))
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run['id'])
        finally:
            conn.close()
        return {'run': self._view(run, answers)}

    def runs(self, data=None):
        conn = self._connect(create=False)
        if conn is None:
            return {'runs': []}
        try:
            rows = conn.execute('SELECT * FROM drill_runs ORDER BY created DESC, id DESC LIMIT 30').fetchall()
            out = []
            for r in rows:
                run = self._run_dict(r)
                out.append(self._view(run, self._answers(conn, run['id'])))
        finally:
            conn.close()
        return {'runs': out}

    # ---- deleting
    def _delete_runs(self, ident=None):
        """Delete one run (or every run when `ident` is None) with its answers and the grades it had before a re-grade
        (those go with the answers through the foreign keys). A run that repeated a deleted one is kept, and no longer
        names it. Returns the number of runs and answers removed."""
        with self.history.lock:
            conn = self._connect(create=False)
            if conn is None:
                return 0, 0
            try:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    where, args = ('WHERE id = ?', (ident,)) if ident else ('', ())
                    runs = conn.execute(f'SELECT COUNT(*) FROM drill_runs {where}', args).fetchone()[0]
                    answers = conn.execute('SELECT COUNT(*) FROM drill_answers' + (' WHERE run_id = ?' if ident else ''), args).fetchone()[0]
                    if ident:
                        conn.execute('UPDATE drill_runs SET repeat_of = NULL WHERE repeat_of = ?', (ident,))
                    else:
                        conn.execute('UPDATE drill_runs SET repeat_of = NULL')
                    conn.execute(f'DELETE FROM drill_runs {where}', args)
                    conn.execute('COMMIT')
                except BaseException:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                    raise
            finally:
                conn.close()
        return runs, answers

    def delete(self, data):
        """Delete one run: {run}. The page asks first; the answer keys, charts and solves are not touched."""
        run = self._run(data.get('run'))
        runs, answers = self._delete_runs(run['id'])
        return {'deleted': runs, 'answers': answers}

    def delete_all(self, data):
        """Delete every run: needs {confirm: true}, so a stray request cannot empty the history."""
        if data.get('confirm') is not True:
            raise ValueError('Deleting every drill run needs confirm: true')
        runs, answers = self._delete_runs()
        return {'deleted': runs, 'answers': answers}

    # ---- re-grading
    def regrade(self, data):
        """Grade the stored answers again against the answer keys as they are now. An answer whose key changed gets a new
        grade row; the one it had is kept in `drill_grade_history`. Answers whose key no longer exists keep their grade."""
        run = data.get('run')
        if run is not None:
            _check_run_id(run)
        conn = self._connect(create=False)
        if conn is None:
            return {'checked': 0, 'changed': 0, 'rekeyed': 0, 'unavailable': 0, 'unchanged': 0, 'changes': []}
        try:
            rows = [dict(r) for r in conn.execute('SELECT * FROM drill_answers' + (' WHERE run_id = ?' if run else '') + ' ORDER BY run_id, n',
                                                  (run,) if run else ())]
        finally:
            conn.close()
        if run and not rows:
            self._run(run)
        out = {'checked': len(rows), 'changed': 0, 'rekeyed': 0, 'unavailable': 0, 'unchanged': 0, 'changes': []}
        cache = {}
        for r in rows:
            q = json.loads(r['question_json'])
            try:
                ident = (q['type'], canonical(q['spec']))
                if ident not in cache:
                    cache[ident] = self.keys.for_question(q)
                new = grade_answer(q, r['answer'] or None, cache[ident])
            except (ValueError, KeyError, OSError, IndexError):
                out['unavailable'] += 1
                continue
            if new['key_version'] == r['key_version'] and new['grade'] == r['grade']:
                out['unchanged'] += 1
                continue
            out['rekeyed' if new['grade'] == r['grade'] else 'changed'] += 1
            if new['grade'] != r['grade']:
                out['changes'].append({'run': r['run_id'], 'n': r['n'], 'hand': q['hand'], 'spot': q['spot'], 'was': r['grade'], 'now': new['grade']})
            self._replace_grade(r, new)
        out['changes'] = out['changes'][:50]
        return out

    def _replace_grade(self, old, new):
        now = self.history._stamp()
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute('BEGIN IMMEDIATE')
                try:
                    rev = conn.execute('SELECT COALESCE(MAX(rev), 0) + 1 FROM drill_grade_history WHERE run_id = ? AND n = ?',
                                       (old['run_id'], old['n'])).fetchone()[0]
                    conn.execute('INSERT INTO drill_grade_history (run_id, n, rev, graded, key_id, key_version, key_label, grade, freq,'
                                 ' ev_given_up_bb, detail_json) VALUES (?,?,?,?,?,?,?,?,?,?,?)',
                                 (old['run_id'], old['n'], rev, old['graded'], old['key_id'], old['key_version'], old['key_label'],
                                  old['grade'], old['freq'], old['ev_given_up_bb'], old['detail_json']))
                    conn.execute('UPDATE drill_answers SET grade = ?, freq = ?, ev_given_up_bb = ?, key_id = ?, key_version = ?, key_label = ?,'
                                 ' detail_json = ?, graded = ? WHERE run_id = ? AND n = ?',
                                 (new['grade'], new['freq'], new['ev_given_up_bb'], new['key_id'], new['key_version'], new['key_label'],
                                  canonical(new['detail']), now, old['run_id'], old['n']))
                    conn.execute('COMMIT')
                except BaseException:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                    raise
            finally:
                conn.close()

    # ---- what the setup page needs
    def catalog(self, data=None):
        sets = []
        try:
            from . import charts as charts_module
            for s in self.charts.list():
                try:
                    full = self.charts.open(s['id'])
                except (ValueError, OSError):
                    continue
                spots = [{'id': x['id'], 'label': x['label'], 'group': x['group'], 'filled': charts_module.chart_ranges(full, x['id']) is not None}
                         for x in charts_module.spots(full['table'])]
                if any(x['filled'] for x in spots):
                    sets.append({'id': s['id'], 'name': s['name'], 'table': s['table'], 'stack_bb': s['stack_bb'], 'revision': s['revision'],
                                 'spots': spots})
        except (ValueError, OSError):
            pass
        solves = []
        try:
            for r in self.solves.list({})['solves']:
                if _usable(r):
                    solves.append({'id': r['id'], 'title': r['title'] or r['hand_ref'], 'street': r['street'], 'status': r['status'],
                                   'exploitability_pct': r['exploitability_pct'], 'iterations': r['iterations']})
        except (ValueError, OSError, sqlite3.Error):
            pass
        if self.plo is not None:
            for m in self.plo.list():
                solves.append({'id': f"plo:{m['id']}", 'title': f"{m['title']} (ranges you listed)", 'street': 'river', 'status': 'done',
                               'exploitability_pct': m['exploitability_pct'], 'iterations': m['iterations'], 'game': m['game']})
        deck = self.missed(TYPES)
        return {'honest': HONEST, 'grading_rule': GRADING_RULE, 'deck_rule': DECK_RULE, 'bands': [list(b) for b in BANDS],
                'counts': list(COUNTS), 'timers': list(TIMERS), 'gap': {'default': DEFAULT_GAP, 'range': list(GAP_RANGE)},
                'stack_range': list(STACK_RANGE), 'deck_limit': list(DECK_LIMIT), 'keys': {'shove': KEY_SHOVE, 'chart': "your own chart '<name>' (not solved)",
                'solved': 'a solve of this spot for assumed ranges, exploitable by at most X% of the pot'},
                'charts': sets, 'solves': solves, 'deck': {'count': len(deck), 'by_type': {t: sum(1 for q in deck if q['type'] == t) for t in TYPES}},
                'recent': self.runs()['runs'][:8], 'omaha': self._omaha_catalog()}

    def _omaha_catalog(self):
        from . import omahadrills
        try:
            return omahadrills.catalog(self.keys)
        except (ValueError, OSError):
            return None

    def deck(self, data):
        types = data.get('types', list(TYPES))
        if type(types) is not list or not all(t in TYPES for t in types):
            raise ValueError('types must be a list of: ' + ', '.join(TYPES))
        deck = self.missed(types)
        return {'count': len(deck), 'by_type': {t: sum(1 for q in deck if q['type'] == t) for t in TYPES}, 'rule': DECK_RULE}

    def handle(self, route, data):
        name = route.rsplit('/', 1)[-1]
        table = {'catalog': self.catalog, 'start': self.start, 'question': self.question, 'answer': self.answer, 'finish': self.finish,
                 'run': self.run, 'runs': self.runs, 'results': self.results, 'stats': self.stats, 'regrade': self.regrade, 'deck': self.deck,
                 'delete': self.delete, 'delete-all': self.delete_all}
        if name not in table:
            raise ValueError('Unknown operation')
        return table[name](data)

