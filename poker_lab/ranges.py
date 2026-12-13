"""Hold'em range notation: parse and format ranges of the 169 starting-hand classes.

A range is {class: weight} where a class is 'AA' (pair), 'AKs' (suited) or 'AKo' (offsuit)
and the weight is a number above 0 and up to 1. Notation (comma, semicolon, space or newline separated):

    77+          pairs 77 up to AA            AKs, KQo       one class
    ATs+         ATs AJs AQs AKs              K9o+           K9o to KQo
    AK           both AKs and AKo             66-33          pairs from 66 down to 33
    A5s-A2s      same high card, a run        T9s-65s        same gap, sliding down
    AKs:0.5      weight 0.5 (also 50%)        77+:25%        a weight applies to the whole token

Later tokens replace earlier ones for the classes they name. The JavaScript parser in
static/grid.js follows the same rules and is checked against tests/range_vectors.json.
"""
import re

RANKS = 'AKQJT98765432'
INDEX = {r: i for i, r in enumerate(RANKS)}       # A = 0 (strongest)
MAX_TEXT = 4000


def classes():
    """All 169 classes in grid order (row by row, A first)."""
    out = []
    for i, hi in enumerate(RANKS):
        for j, lo in enumerate(RANKS):
            out.append(hi + hi if i == j else hi + lo + 's' if i < j else lo + hi + 'o')
    return out


CLASSES = classes()
CLASS_SET = frozenset(CLASSES)


def combos_of(name):
    return 6 if name[0] == name[1] else 4 if name[2] == 's' else 12


def make(hi, lo, suit):
    """Class name from two ranks given in any order; suit is 's', 'o' or '' (pairs)."""
    if hi == lo:
        return hi + hi
    if INDEX[hi] > INDEX[lo]:
        hi, lo = lo, hi
    return hi + lo + suit


_HAND = re.compile(r'^([AKQJT98765432])([AKQJT98765432])([so]?)$')
_WEIGHT = re.compile(r'^(\d+(?:\.\d+)?|\.\d+)(%?)$')


def _hand(text):
    m = _HAND.match(text)
    if not m:
        raise ValueError(f'"{text}" is not a hand. Use forms like AA, AKs, KQo or AK.')
    hi, lo, suit = m.groups()
    if hi == lo and suit:
        raise ValueError(f'"{text}" is not a hand: a pair has no suited or offsuit form.')
    if hi != lo and INDEX[hi] > INDEX[lo]:
        raise ValueError(f'"{text}": write the higher card first (AKs, not KAs).')
    return hi, lo, suit


def _expand_one(text):
    hi, lo, suit = _hand(text)
    if hi == lo:
        return [hi + hi]
    return [make(hi, lo, s) for s in ((suit,) if suit else 'so')]


def _plus(text):
    hi, lo, suit = _hand(text[:-1])
    if hi == lo:
        return [RANKS[i] * 2 for i in range(INDEX[hi], -1, -1)]
    out = []
    for k in range(INDEX[lo], INDEX[hi], -1):
        out.extend(make(hi, RANKS[k], s) for s in ((suit,) if suit else 'so'))
    return out


def _dash(text):
    left, right = text.split('-')
    a, b = _hand(left), _hand(right)
    if a[2] != b[2]:
        raise ValueError(f'"{text}": both ends of a range must be the same kind (both suited, both offsuit, or both pairs).')
    suits = (a[2],) if a[2] else 'so'
    if a[0] == a[1] and b[0] == b[1]:
        lo, hi = sorted((INDEX[a[0]], INDEX[b[0]]))
        return [RANKS[i] * 2 for i in range(lo, hi + 1)]
    if a[0] == a[1] or b[0] == b[1]:
        raise ValueError(f'"{text}": cannot mix a pair and a non-pair.')
    if a[0] == b[0]:                                           # same high card
        lo, hi = sorted((INDEX[a[1]], INDEX[b[1]]))
        return [make(a[0], RANKS[k], s) for k in range(lo, hi + 1) for s in suits]
    gap_a, gap_b = INDEX[a[1]] - INDEX[a[0]], INDEX[b[1]] - INDEX[b[0]]
    if gap_a != gap_b:
        raise ValueError(f'"{text}": the two ends must share the high card (A5s-A2s) or have the same gap (T9s-65s).')
    lo, hi = sorted((INDEX[a[0]], INDEX[b[0]]))
    return [make(RANKS[k], RANKS[k + gap_a], s) for k in range(lo, hi + 1) for s in suits]


def _weight(text):
    m = _WEIGHT.match(text)
    if not m:
        raise ValueError(f'"{text}" is not a weight. Use a number from 0 to 1, or a percentage such as 50%.')
    value = float(m.group(1)) / (100 if m.group(2) else 1)
    if not 0 <= value <= 1:
        raise ValueError(f'Weight "{text}" must be between 0 and 1 (or 0% and 100%).')
    return value


def parse_range(text):
    """Range notation -> {class: weight}; classes with weight 0 are left out. Raises ValueError."""
    if type(text) is not str:
        raise ValueError('The range must be text.')
    if len(text) > MAX_TEXT:
        raise ValueError('That range text is too long.')
    text = re.sub(r'\s*:\s*', ':', text)
    out = {}
    for token in re.split(r'[,;\s]+', text.strip()):
        if not token:
            continue
        body, has_weight, w = token.partition(':')
        weight = _weight(w) if has_weight else 1.0
        if body.endswith('+'):
            names = _plus(body)
        elif '-' in body:
            if body.count('-') != 1:
                raise ValueError(f'"{token}" has too many dashes.')
            names = _dash(body)
        else:
            names = _expand_one(body)
        for name in names:
            if weight > 0:
                out[name] = weight
            else:
                out.pop(name, None)
    return out


def _fmt_weight(w):
    return '' if w >= 1 else ':' + ('%g' % round(w, 4))


def _runs(indices):
    """Split sorted ints into runs of consecutive values."""
    runs = []
    for i in indices:
        if runs and i == runs[-1][-1] + 1:
            runs[-1].append(i)
        else:
            runs.append([i])
    return runs


def format_range(rng):
    """{class: weight} -> compact canonical notation (parse_range reads it back to the same range)."""
    for name, w in rng.items():
        if name not in CLASS_SET:
            raise ValueError(f'"{name}" is not a hand class.')
        if not 0 <= w <= 1:
            raise ValueError(f'Weight for {name} must be between 0 and 1.')
    rng = {k: round(float(v), 4) for k, v in rng.items()}
    rng = {k: v for k, v in rng.items() if v > 0}
    tokens = []
    for w in sorted(set(rng.values()), reverse=True):
        names = {k for k, v in rng.items() if v == w}
        suffix = _fmt_weight(w)
        for run in _runs(sorted(INDEX[n[0]] for n in names if n[0] == n[1])):
            top, bottom = RANKS[run[0]] * 2, RANKS[run[-1]] * 2
            tokens.append(top if len(run) == 1 else bottom + '+' if run[0] == 0 else top + '-' + bottom)
            tokens[-1] += suffix
        for kind in 'so':
            for hi in range(13):
                kick = sorted(INDEX[n[1]] for n in names if n[0] == RANKS[hi] and n[0] != n[1] and n[2] == kind)
                for run in _runs(kick):
                    top, bottom = RANKS[hi] + RANKS[run[0]] + kind, RANKS[hi] + RANKS[run[-1]] + kind
                    # "+" runs from the lowest kicker up to the card just below the high card
                    tokens.append((bottom if len(run) == 1 else bottom + '+' if run[0] == hi + 1
                                   else top + '-' + bottom) + suffix)
    return ', '.join(tokens)


def combo_count(rng):
    return sum(w * combos_of(n) for n, w in rng.items())
