"""Drills for Omaha: three question types that use the existing drill run mechanics (drills.py): seeded, stored, re-gradable.

HONESTY. Each type names the answer key it is graded against, and none of them is a solution to Omaha:

    ochart   "your own Omaha chart '<name>' (not solved)": the ranges the person wrote for a spot of an Omaha chart set. The
             weights of the actions are the frequencies (a "fold" action and whatever is left over are folds; weights above
             100% are scaled down to 100%). Feedback shows which clause of the range text matched, or that none did, and the
             hand's place in the equity ranking.
    ahead    "all-in equity from the Omaha equity tool, counted over N boards, +/- x points": two four-card hands, preflop or on
             a flop or turn, and the person picks the favourite and, if they like, the equity band of the favourite (five
             bands). A question is generated only when the gap between the two equities is more than three times its own
             standard error (and at least 2 points); a flop or turn is counted exactly (no error). A band is accepted when the
             favourite's equity +/- two standard errors reaches it.
    inout    "exact: the hand is tested against the range text by the rules of the Omaha range language": a range text and a
             hand; is the hand in the range? Nothing is estimated.

Grading follows drills.py (an action the key takes at least 50% of the time is correct, and so on) except "ahead": the
favourite is right or wrong; with a band chosen, a right favourite with the wrong band is "mixed" (counted as not missed,
worded as a band miss). Every question is a pure function of (setup, seed, number).
"""
from collections import OrderedDict
from itertools import islice
import threading

from . import omahacharts, omahaequity, omaharange, omaharank

TYPES = ('ochart', 'ahead', 'inout')
LABELS = {'ochart': 'My Omaha chart', 'ahead': 'Which hand is ahead', 'inout': 'In or out'}
HANDS = ('any', 'playable', 'border')
STREETS = ('preflop', 'flop', 'turn', 'mixed')
LEVELS = (1, 2, 3, 'mixed')
BANDS = ((0.50, 0.55), (0.55, 0.60), (0.60, 0.70), (0.70, 0.80), (0.80, 1.0001))
BAND_LABELS = ('50-55%', '55-60%', '60-70%', '70-80%', '80% or more')
BORDER_WINDOW = 40                 # classes either side in the equity ranking that make a class borderline
GAP_SIGMAS, MIN_GAP = 3.0, 0.02
SAMPLES = {'quick': 1000, 'full': 8000}
KEY_INOUT = 'exact: the hand is tested against this range text by the rules of the Omaha range language (no estimate involved)'
HONEST = ('My Omaha chart: your own chart, which was not solved. Which hand is ahead: all-in equity from the Omaha equity tool, with '
          'the number of boards counted and the error shown. In or out: exact, by the rules of the range language. None of these is '
          'a solved Omaha range.')
BAND_RULE = ('A question is asked only when the two equities differ by more than three times their standard error and by at least 2 '
             'points (a flop or turn is counted exactly). If you choose a band, it counts when the favourite\'s equity, give or take '
             'two standard errors, reaches it; a right favourite with the wrong band is graded "mixed".')
DEFINITIONS = [
    ('Omaha rows and columns', 'Hands are sorted into the ten structure rows and four suit columns of the Omaha range builder (each hand falls in exactly '
                               'one row: the first that fits). "Which hand is ahead" is counted under the hand that is actually ahead.'),
]


def _d():
    from . import drills
    return drills


# ----------------------------------------------------------------------------- small helpers
def names(cards):
    return [omaharange.RANKS[c >> 2] + omaharange.SUITS[c & 3] for c in sorted(cards, key=lambda c: (-(c >> 2), c & 3))]


def cell_of(cards):
    """(row id, column id) of the builder matrix for a four-card hand."""
    v = omaharange.view_of_cards(tuple(cards), len(cards))
    if v.n != 4:
        return None, None
    row = omaharange.CAT_NAMES[omaharange._cat_of(v)]
    for col in ('ds', 'ss', 'r'):
        if omaharange._kw(col, v):
            return row, col
    return row, 'other-suits'


def rank_info(cards):
    if len(cards) != 4:
        return None
    try:
        return omaharank.load('plo').describe(omaharange.class_key(cards))
    except ValueError:
        return None


def rank_line(info):
    if not info:
        return None
    return (f'By the equity ranking this hand is in the top {info["percentile"]:.1f}% of all four-card hands (equity {info["equity"] * 100:.1f}% '
            f'+/- {info["se"] * 100:.1f} points against one random hand). That is an equity ranking, not a playability ranking and not solved.')


def _cat(cards):
    row, col = cell_of(cards)
    return [row, col] if row else None


def answer_label(question, answer):
    if question['type'] == 'ahead' and answer:
        head, _, band = answer.partition('#')
        word = f'Hand {head} is ahead'
        return word + (f', {BAND_LABELS[int(band)]}' if band.isdigit() else '')
    return {a['id']: a['label'] for a in question['actions']}.get(answer, '')


# ----------------------------------------------------------------------------- setup
def normalize(kind, raw, keys):
    D = _d()
    if kind == 'ochart':
        if keys.omaha is None:
            raise ValueError('Omaha chart sets are not available')
        chart_set = keys.omaha.open(raw.get('set'))
        spots = raw.get('spots')
        have = [s['id'] for s in chart_set['spots'] if s['actions']]
        if spots is None or spots == []:
            spots = have
        if type(spots) is not list or len(spots) > 60 or not all(type(s) is str for s in spots):
            raise ValueError('spots must be a list of spot ids')
        for s in spots:
            if s not in have:
                raise ValueError(f'"{s}" is not a spot with a range written in "{chart_set["name"]}". Write one first or leave it out.')
        if not spots:
            raise ValueError(f'Nothing is written in "{chart_set["name"]}" yet, so there is nothing to drill.')
        hands = raw.get('hands', 'any')
        if hands not in HANDS:
            raise ValueError('hands must be any, playable or border')
        if hands == 'border':
            if chart_set['game'] != 'plo':
                raise ValueError('Borderline hands are found with the equity ranking, which exists for four-card Pot-Limit Omaha only')
            for s in spots:
                if any(r.cards_mode for _, r in omahacharts.parsed_actions(chart_set, omahacharts.spot_of(chart_set, s))):
                    raise ValueError('Borderline hands cannot be found for a range that names exact cards. Use "playable" or "any".')
            omaharank.load('plo')
        order = [s['id'] for s in chart_set['spots']]
        return {'set': chart_set['id'], 'spots': sorted(set(spots), key=order.index), 'hands': hands}
    if kind == 'ahead':
        street = raw.get('street', 'mixed')
        if street not in STREETS:
            raise ValueError('street must be one of: ' + ', '.join(STREETS))
        band = raw.get('bands', True)
        if type(band) is not bool:
            raise ValueError('bands must be true or false')
        return {'street': street, 'bands': band}
    if kind == 'inout':
        level = raw.get('level', 'mixed')
        if level not in LEVELS or type(level) is bool:
            raise ValueError('level must be 1, 2, 3 or mixed')
        text = raw.get('text')
        if text in (None, ''):
            text = None
        else:
            if type(text) is not str or len(text) > 400:
                raise ValueError('The range text can be at most 400 characters')
            try:
                rng = omaharange.parse(text, 'plo')
            except omaharange.RangeError as exc:
                raise ValueError(str(exc)) from None
            if not 0 < rng.count < rng.live_total():
                raise ValueError('That range has every hand or none, so there is nothing to ask. Write one that has some hands in and some out.')
        return {'level': level, 'text': text}
    raise ValueError('Unknown kind of drill')


# ----------------------------------------------------------------------------- the three question makers
def make(keys, kind, setup, seed, n):
    D = _d()
    rng = D.rng_for(seed, n, 'omaha')
    if kind == 'ochart':
        return _ochart(keys, setup, rng)
    if kind == 'ahead':
        return _ahead(setup, rng)
    return _inout(setup, rng)


# ---- my Omaha chart
def _border_keys(parsed, tab, game):
    ranking = omaharank.load('plo')
    vecs = [omaharange.vec_items(r.items, tab, r.ctx) for _, r in parsed]
    inn, frac = {}, set()
    for i, v in enumerate(tab.views):
        ws = [x[i] for x in vecs if x[i]]
        inn[v.key] = bool(ws)
        if ws and sum(ws) < 1 - 1e-9:
            frac.add(v.key)
    flags = [1 if inn[k] else 0 for k in ranking.order]
    prefix = [0]
    for f in flags:
        prefix.append(prefix[-1] + f)
    out = set(frac)
    for p in range(len(flags)):
        lo, hi = max(0, p - BORDER_WINDOW), min(len(flags), p + BORDER_WINDOW + 1)
        s = prefix[hi] - prefix[lo]
        if 0 < s < hi - lo:
            out.add(ranking.order[p])
    return out


def deal_for_chart(rng, mode, parsed, game):
    n = omaharange.GAMES[game]
    if mode == 'any':
        return tuple(sorted(rng.sample(range(52), n)))
    if any(r.cards_mode for _, r in parsed):
        pool = sorted({c for _, r in parsed for c, _w in islice(r.expand(), 20000)})
        return rng.choice(pool) if pool else tuple(sorted(rng.sample(range(52), n)))
    tab = omaharange.table(n)
    vecs = [omaharange.vec_items(r.items, tab, r.ctx) for _, r in parsed]
    idx = [i for i in range(len(tab.views)) if any(v[i] for v in vecs)]
    if mode == 'border':
        keys = _border_keys(parsed, tab, game)
        near = [i for i in range(len(tab.views)) if tab.views[i].key in keys]
        idx = near or idx
    if not idx:
        return tuple(sorted(rng.sample(range(52), n)))
    i = rng.choices(idx, weights=[tab.combos[j] for j in idx], k=1)[0]
    v = tab.views[i]
    hands = list(omaharange.orbit(v.hold)) if tab.cards_ok else list(omaharange._cell_hands(v))
    return rng.choice(hands)


def _ochart(keys, setup, rng):
    D = _d()
    chart_set = keys.omaha.open(setup['set'])
    spot_id = rng.choice(setup['spots'])
    spot = omahacharts.spot_of(chart_set, spot_id)
    if spot is None or not spot['actions']:
        raise ValueError(f'Nothing is written for that spot in the chart set "{chart_set["name"]}" any more')
    parsed = omahacharts.parsed_actions(chart_set, spot)
    cards = deal_for_chart(rng, setup['hands'], parsed, chart_set['game'])
    acts = [a['name'] for a in spot['actions'] if not omahacharts.is_fold(a['name'])]
    actions = [{'id': a, 'label': a, 'key': str(i + 1)} for i, a in enumerate(acts)] + [{'id': 'fold', 'label': 'Fold', 'key': 'f'}]
    text = ' '.join(names(cards))
    spec = {'set': setup['set'], 'spot': spot_id, 'hand': omaharange.hand_text(cards)}
    cat = _cat(cards)
    if cat:
        spec['cat'] = cat
    return {'type': 'ochart', 'hand': omaharange.hand_text(cards), 'cards': names(cards), 'spot': spot['name'], 'actions': actions, 'spec': spec,
            'prompt': f'{spot["name"]}. {omaharange.GAMES[chart_set["game"]]}-card hand, {chart_set["table"]} table, about {chart_set["stack_bb"]:g} bb deep. '
                      'What does your chart do with this hand?',
            'context': f"Answer key: your own Omaha chart '{chart_set['name']}' (not solved).", 'band': ''}


def key_ochart(keys, spec):
    D = _d()
    chart_set = keys.omaha.open(spec['set'])
    spot = omahacharts.spot_of(chart_set, spec['spot'])
    if spot is None or not spot['actions']:
        raise ValueError(f'Nothing is written for that spot in "{chart_set["name"]}" any more')
    cards = omaharange.cards_of(spec['hand'])
    ex = omahacharts.explain(chart_set, spot, cards)
    freqs = dict(ex['freqs'])
    freqs['fold'] = ex['fold']
    info = rank_info(cards)
    texts = [[a['name'], a['text']] for a in spot['actions']]
    return {'id': f'{spec["set"]}/{spec["spot"]}', 'label': f"your own Omaha chart '{chart_set['name']}' (not solved)",
            'version': f'r{chart_set["revision"]}-' + D._digest(texts, 8), 'freqs': freqs, 'ev_bb': None,
            'detail': {'set': chart_set['name'], 'revision': chart_set['revision'], 'spot_name': spot['name'], 'clauses': ex['actions'],
                       'scaled': ex['scaled'], 'total_weight': ex['total'], 'none_matched': ex['none_matched'], 'rank': info,
                       'game': chart_set['game']}}


# ---- which hand is ahead
_CACHE, _LOCK = OrderedDict(), threading.Lock()


def pair_equity(a, b, board, seed, samples):
    """Equity of two exact hands (seeded, cached): the omahaequity result, cached so grading and re-grading do not recount."""
    key = (a, b, board, seed, samples)
    with _LOCK:
        if key in _CACHE:
            _CACHE.move_to_end(key)
            return _CACHE[key]
    res = omahaequity.equity('plo', [{'hand': ' '.join(names(a))}, {'hand': ' '.join(names(b))}], board=' '.join(names(board)),
                             seed=seed, samples=samples, time_limit=60)
    with _LOCK:
        _CACHE[key] = res
        while len(_CACHE) > 400:
            _CACHE.popitem(last=False)
    return res


def _band_of(eq):
    for i, (lo, hi) in enumerate(BANDS):
        if lo <= eq < hi:
            return i
    return len(BANDS) - 1


def _ahead(setup, rng):
    street = setup['street'] if setup['street'] != 'mixed' else rng.choice(('preflop', 'flop', 'turn'))
    blen = {'preflop': 0, 'flop': 3, 'turn': 4}[street]
    for _ in range(40):
        deal = rng.sample(range(52), 8 + blen)
        a, b, board = tuple(sorted(deal[:4])), tuple(sorted(deal[4:8])), tuple(sorted(deal[8:]))
        seed = rng.randrange(2 ** 31)
        if street == 'preflop':
            quick = pair_equity(a, b, board, seed, SAMPLES['quick'])
            if abs(2 * quick['players'][0]['equity'] - 1) < 0.05:
                continue
            samples = SAMPLES['full']
        else:
            samples = SAMPLES['quick']                          # exact on a flop or turn, so the number is not used
        res = pair_equity(a, b, board, seed, samples)
        eq = res['players'][0]['equity']
        gap = abs(2 * eq - 1)
        se = res['players'][0]['se']
        if gap < MIN_GAP or (se is not None and gap <= GAP_SIGMAS * 2 * se):
            continue
        break
    else:
        raise ValueError('Could not deal two hands whose equities differ clearly enough. Try another seed.')
    fav = 'A' if eq > 0.5 else 'B'
    fav_cards = a if fav == 'A' else b
    spec = {'a': omaharange.hand_text(a), 'b': omaharange.hand_text(b), 'board': omaharange.hand_text(board) if board else '', 'street': street,
            'seed': seed, 'samples': samples, 'bands': setup['bands']}
    cat = _cat(fav_cards)
    if cat:
        spec['cat'] = cat
    where = 'before the flop (no board yet)' if street == 'preflop' else f'on the {street}, board {" ".join(names(board))}'
    return {'type': 'ahead', 'hand': f'{spec["a"]} vs {spec["b"]}', 'cards': names(a), 'spot': street, 'band': '',
            'ahead': {'a': names(a), 'b': names(b), 'board': names(board), 'street': street, 'bands': setup['bands'],
                      'band_labels': list(BAND_LABELS)},
            'actions': [{'id': 'A', 'label': 'Hand A is ahead', 'key': 'a'}, {'id': 'B', 'label': 'Hand B is ahead', 'key': 'b'}], 'spec': spec,
            'prompt': f'Four-card Pot-Limit Omaha, all-in {where}. Which hand has more equity?',
            'context': 'Answer key: all-in equity from the Omaha equity tool (counted for you; the number of boards and the error are shown after you answer).'}


def key_ahead(spec):
    D = _d()
    a, b = omaharange.cards_of(spec['a']), omaharange.cards_of(spec['b'])
    board = omaharange.cards_of(spec['board']) if spec['board'] else ()
    res = pair_equity(a, b, board, spec['seed'], spec['samples'])
    pa, pb = res['players']
    eq_a, se = pa['equity'], pa['se']
    eq_f = max(eq_a, 1 - eq_a)
    fav = 'A' if eq_a > 0.5 else 'B'
    err = 0.0 if se is None else se
    lo, hi = _band_of(eq_f - 2 * err), _band_of(eq_f + 2 * err)
    if res['exact']:
        words = {'flop': 'turn and river pairs', 'turn': 'river cards'}[spec['street']]
        label = (f'all-in equity from the Omaha equity tool, counted exactly over all {res["runouts"]:,} {words} (no sampling error)')
        method = {'exact': True, 'runouts': res['runouts']}
    else:
        label = (f'all-in equity from the Omaha equity tool, counted over {res["samples"]:,} random boards, +/- {2 * se * 100:.2f} points on the gap '
                 f'(standard error {se * 100:.2f} points on each equity)')
        method = {'exact': False, 'samples': res['samples'], 'seed': spec['seed']}
    return {'id': f'ahead:{D._digest([spec["a"], spec["b"], spec["board"], spec["seed"], spec["samples"]], 10)}', 'label': label,
            'version': D._digest([round(eq_a, 6), res['exact'], res['samples'], res['runouts']], 10), 'freqs': {fav: 1.0, ('B' if fav == 'A' else 'A'): 0.0}, 'ev_bb': None,
            'detail': {'equity_a': round(eq_a, 6), 'equity_b': round(1 - eq_a, 6), 'se': se, 'gap': round(abs(2 * eq_a - 1), 6), 'favourite': fav,
                       'band': _band_of(eq_f), 'band_ok': list(range(lo, hi + 1)), 'method': method, 'street': spec['street'],
                       'board': spec['board']}}


def grade_ahead(question, answer, key):
    """Grade 'A', 'B' or 'A#3' (favourite and band) against an `ahead` key; None is a timeout."""
    D = _d()
    d = key['detail']
    out = {'key_id': key['id'], 'key_version': key['version'], 'key_label': key['label']}
    freqs = {'A': float(key['freqs'].get('A', 0.0)), 'B': float(key['freqs'].get('B', 0.0))}
    detail = {'freqs': freqs, 'chosen': answer, 'best_ev': None, 'ev_bb': None, **d}
    fav = d['favourite']
    if answer is None:
        out.update(grade='timeout', freq=None, mixed_spot=False, ev_given_up_bb=None, detail=detail,
                   message=f'Time ran out. Hand {fav} was ahead ({_pct(max(d["equity_a"], d["equity_b"]))}).')
        return out
    head, _, band = answer.partition('#')
    if head not in ('A', 'B') or (band and (not band.isdigit() or int(band) >= len(BANDS))):
        raise ValueError('That is not one of the answers to this question')
    right = head == fav
    band_i = int(band) if band else None
    shown = _pct(max(d['equity_a'], d['equity_b']))
    if not right:
        grade, msg = 'wrong', f'Not the favourite: hand {fav} has {shown}, hand {head} has {_pct(min(d["equity_a"], d["equity_b"]))}.'
    elif band_i is None:
        grade, msg = 'correct', f'Correct: hand {fav} is ahead with {shown}.'
    elif band_i in d['band_ok']:
        grade, msg = 'correct', f'Correct: hand {fav} is ahead with {shown}, in the {BAND_LABELS[band_i]} band.'
    else:
        grade, msg = 'mixed', (f'Right favourite, band off: hand {fav} has {shown}, in the {BAND_LABELS[d["band"]]} band '
                               f'(you said {BAND_LABELS[band_i]}).')
    detail.update(band_chosen=band_i, band_miss=bool(grade == 'mixed'), favourite_right=right)
    out.update(grade=grade, freq=1.0 if right else 0.0, mixed_spot=False, ev_given_up_bb=None, detail=detail, message=msg)
    return out


def _pct(v):
    return f'{v * 100:.1f}%'


# ---- in or out
ATOMS_PATTERN = ['AAxx', 'KKxx', 'QQxx', 'JJxx', 'TTxx', 'AKxx', 'AQxx', 'KQxx', 'AJxx', 'JT98', 'T987', '9876', 'AKQJ', 'KQJT', 'A2xx', 'A3xx', 'A5xx',
                 'AAKK', 'KKQQ', 'Bxxx', 'BBxx', 'BBBx', 'BBBB', 'MMxx', 'MMMM', 'LLxx', 'BBLL', 'BMLx', 'A[T-K]xx', '[9-K]MMx']
ATOMS_SHAPE = ['ds', 'ss', 'r', 'ass', 'ds', 'ss', 'other-suits']
ATOMS_STRUCT = ['pair', 'two-pair', 'trips', 'unpaired', 'rundown', 'rundown-1gap', 'rundown-2gap', 'rundown-1gap-top', 'rundown-1gap-middle',
                'rundown-1gap-bottom', 'broadway', 'paired']
ATOMS_TOP = ['top 5%', 'top 10%', 'top 20%', 'top 30%', '10%-20%']


def make_range_text(rng, level, top_ok):
    lead = ATOMS_PATTERN + ATOMS_STRUCT + (ATOMS_TOP if top_ok else [])
    pick = rng.choice
    if level == 1:
        return pick(lead + ATOMS_SHAPE)
    if level == 2:
        return f'{pick(ATOMS_PATTERN + ATOMS_STRUCT)}:{"!" if rng.random() < 0.3 else ""}{pick(ATOMS_SHAPE + ATOMS_STRUCT[:4])}'
    form = rng.randrange(4)
    if form == 0:
        return f'{pick(lead)}:{pick(ATOMS_SHAPE)}, {pick(ATOMS_PATTERN)}:{pick(ATOMS_SHAPE)}'
    if form == 1:
        base = pick(ATOMS_PATTERN + ATOMS_STRUCT)
        return f'{base}, {base}:{pick(ATOMS_SHAPE)}@0'
    if form == 2:
        return f'({pick(ATOMS_PATTERN)}, {pick(ATOMS_PATTERN)}):{pick(ATOMS_SHAPE)}'
    return f'{pick(lead)}:!{pick(ATOMS_SHAPE)}, {pick(ATOMS_STRUCT)}:{pick(ATOMS_SHAPE)}'


def _parts_true(rng_obj, cards):
    """For a near-miss search: how many of the top-level 'and' parts of the first item are true for a hand."""
    node = rng_obj.items[0][0]
    parts = node[1] if node[0] == 'and' else (node,)
    v = omaharange.view_of_cards(cards, 4)
    return sum(1 for p in parts if omaharange.ev(p, v, rng_obj.ctx) is not None)


def _inout(setup, rng):
    D = _d()
    top_ok = True
    try:
        omaharank.load('plo')
    except ValueError:
        top_ok = False
    text = setup.get('text')
    if text is None:
        level = setup['level'] if setup['level'] != 'mixed' else rng.choice((1, 2, 2, 3))
        for _ in range(60):
            candidate = make_range_text(rng, level, top_ok)
            try:
                r = omaharange.parse(candidate, 'plo')
            except omaharange.RangeError:
                continue
            if 0.01 <= r.weight_total / r.live_total() <= 0.6:
                text = r.canonical
                break
        else:
            raise ValueError('Could not write a range for this question')
    r = omaharange.parse(text, 'plo')
    want_in = rng.random() < 0.5
    found = None
    if want_in:
        for _ in range(900):
            cards = tuple(sorted(rng.sample(range(52), 4)))
            if r.weight_of(cards) > 0:
                found = cards
                break
    else:
        best = None
        for _ in range(30):
            cards = tuple(sorted(rng.sample(range(52), 4)))
            if r.weight_of(cards) > 0:
                continue
            score = _parts_true(r, cards)
            if best is None or score > best[0]:
                best = (score, cards)
        found = best[1] if best else None
    if found is None:
        cards = tuple(sorted(rng.sample(range(52), 4)))
    else:
        cards = found
    spec = {'text': text, 'hand': omaharange.hand_text(cards)}
    cat = _cat(cards)
    if cat:
        spec['cat'] = cat
    return {'type': 'inout', 'hand': omaharange.hand_text(cards), 'cards': names(cards), 'spot': 'range language', 'band': '', 'spec': spec,
            'actions': [{'id': 'in', 'label': 'In the range', 'key': 'i'}, {'id': 'out', 'label': 'Not in the range', 'key': 'o'}],
            'prompt': f'Is this hand in the range  {text}  ?',
            'context': 'A hand is in the range when some item of the text matches it with a weight above 0 (later items win). Answer key: ' + KEY_INOUT + '.'}


def key_inout(spec):
    D = _d()
    r = omaharange.parse(spec['text'], 'plo')
    cards = omaharange.cards_of(spec['hand'])
    w = r.weight_of(cards)
    clause = r.clause_of(cards)
    v = omaharange.view_of_cards(cards, 4)
    items = []
    for node, weight in r.items:
        parts = node[1] if node[0] == 'and' else (node,)
        items.append({'text': omaharange.node_text(node) + ('' if weight is None else omaharange._weight_text(weight)),
                      'matched': omaharange.ev(node, v, r.ctx) is not None,
                      'parts': [[omaharange.node_text(p), omaharange.ev(p, v, r.ctx) is not None] for p in parts]})
    inside = w > 0
    return {'id': f'inout:{D._digest(spec["text"], 8)}', 'label': KEY_INOUT, 'version': D._digest([r.canonical, 1], 8),
            'freqs': {'in': 1.0 if inside else 0.0, 'out': 0.0 if inside else 1.0}, 'ev_bb': None,
            'detail': {'range': r.canonical, 'weight': w, 'clause': clause, 'items': items, 'rank': rank_info(cards)}}


# ----------------------------------------------------------------------------- explanations
def why(q, got):
    d = got['detail']
    label = {a['id']: a['label'] for a in q['actions']}
    t = q['type']
    lines = []
    if t == 'ochart':
        lines.append('How your chart plays this hand: ' + ', '.join(
            f'{label[a].lower()} {int(round(f * 100))}%' for a, f in d['freqs'].items() if a in label and (f > 0.0005 or a == d['chosen'])) + '.')
        if d['none_matched']:
            lines.append('No clause of any range text in this spot matched this hand, so your chart folds it.')
        for c in d['clauses']:
            lines.append(f'{c["name"]}: ' + (f'matched by the clause "{c["clause"]}"' + (f' at weight {int(round(c["weight"] * 100))}%.' if c['weight'] < 0.9999 else '.')
                                            if c['clause'] else 'no clause matched.'))
        if d['scaled']:
            lines.append(f'The weights of the actions add up to {int(round(d["total_weight"] * 100))}%, more than 100%, so they were scaled down to add up to 100%.')
        rl = rank_line(d['rank'])
        if rl:
            lines.append(rl)
        lines.append('This is your own chart, so there are no EVs: it says what you decided to do, not what is best.')
    elif t == 'inout':
        lines.append(f'The range reads as: {d["range"]}.')
        if d['clause']:
            lines.append(f'The hand is in: the deciding item is "{d["clause"]["text"]}"' + (f' (weight {int(round(d["weight"] * 100))}%).' if d['weight'] < 0.9999 else '.'))
        else:
            lines.append('No item of the text matches this hand, so it is out.')
        for it in d['items']:
            lines.append(f'Item "{it["text"]}": ' + ('matches' if it['matched'] else 'does not match') + (
                ' (' + ', '.join(f'{p} {"yes" if ok else "no"}' for p, ok in it['parts']) + ')' if len(it['parts']) > 1 else '') + '.')
        if d['weight'] == 0 and d['clause'] is None and d['items'] and any(i['matched'] for i in d['items']):
            lines.append('An item matched with weight 0 (an @0 item takes hands out).')
        rl = rank_line(d['rank'])
        if rl:
            lines.append(rl)
    else:
        lines.append(f'All-in equity: hand A {_pct(d["equity_a"])}, hand B {_pct(d["equity_b"])}; hand {d["favourite"]} is ahead by {d["gap"] * 100:.1f} points.')
        m = d['method']
        lines.append(f'Counted exactly over all {m["runouts"]:,} possible runouts, so there is no sampling error.' if m['exact']
                     else f'Counted over {m["samples"]:,} random boards (seed {m["seed"]}): standard error {d["se"] * 100:.2f} points on each equity, so the gap is known to about +/- {2 * d["se"] * 100:.2f}.')
        lines.append(f'The favourite\'s equity is in the {BAND_LABELS[d["band"]]} band' + (f' (bands {", ".join(BAND_LABELS[i] for i in d["band_ok"])} are accepted because of the error).' if len(d['band_ok']) > 1 else '.'))
        lines.append('This is all-in equity arithmetic with no more betting. It does not say what to do in a real hand.')
    return lines


def grid_note(q):
    if q['type'] == 'ochart':
        return "The 13x13 Hold'em grid does not apply to Omaha hands. The key above is your own chart's play with this exact hand."
    if q['type'] == 'ahead':
        return 'There is no grid for this question: the numbers above are all-in equity for the two hands shown.'
    return 'There is no grid for this question: the lines above show which part of the range text matched.'


# ----------------------------------------------------------------------------- results by structure row and suit column
def stats_block(rows, summary):
    """The Omaha breakdown for the answers that carry a hand structure (rows x columns of the range builder), or None."""
    cell = {}
    for r in rows:
        spec = r['question'].get('spec') or {}
        cat = spec.get('cat')
        if cat and r['type'] in TYPES:
            cell.setdefault((cat[0], cat[1]), []).append(r)
    if not cell:
        return None
    row_ids = omaharange.CAT_NAMES
    col_ids = [c[0] for c in omaharange.COLS]

    def one(items):
        s = summary(items)
        return {'n': s['n'], 'misses': s['misses'], 'accuracy': s['accuracy']}
    cells = [[one(cell[(rid, cid)]) if (rid, cid) in cell else None for cid in col_ids] for rid in row_ids]
    by_row = [{'key': rid, 'label': omaharange.CATS[i][1], **one([x for (a, b), v in cell.items() if a == rid for x in v])}
              for i, rid in enumerate(row_ids) if any(a == rid for a, _ in cell)]
    by_col = [{'key': cid, 'label': omaharange.COLS[i][1], **one([x for (a, b), v in cell.items() if b == cid for x in v])}
              for i, cid in enumerate(col_ids) if any(b == cid for _, b in cell)]
    return {'rows': [{'id': c[0], 'label': c[1]} for c in omaharange.CATS], 'cols': [{'id': c[0], 'label': c[1]} for c in omaharange.COLS],
            'cells': cells, 'by_row': by_row, 'by_col': by_col, 'definitions': [{'name': a, 'text': b} for a, b in DEFINITIONS]}


# ----------------------------------------------------------------------------- the setup page
def catalog(keys):
    sets = []
    if keys.omaha is not None:
        for s in keys.omaha.list():
            try:
                full = keys.omaha.open(s['id'])
            except (ValueError, OSError):
                continue
            spots = [{'id': x['id'], 'label': x['name'], 'group': 'Your spots'} for x in full['spots'] if x['actions']]
            if spots:
                sets.append({'id': s['id'], 'name': s['name'], 'game': s['game'], 'table': s['table'], 'stack_bb': s['stack_bb'],
                             'revision': s['revision'], 'spots': spots})
    ranking = None
    try:
        ranking = omaharank.load('plo').public_meta()
    except ValueError:
        pass
    return {'honest': HONEST, 'ochart_sets': sets, 'hands': list(HANDS), 'streets': list(STREETS), 'levels': list(LEVELS),
            'band_labels': list(BAND_LABELS), 'band_rule': BAND_RULE, 'labels': dict(LABELS), 'ranking': ranking,
            'keys': {'ochart': "your own Omaha chart '<name>' (not solved)",
                     'ahead': 'all-in equity from the Omaha equity tool, counted over N boards, +/- x points',
                     'inout': 'exact: tested against the range text by the rules of the range language'}}
