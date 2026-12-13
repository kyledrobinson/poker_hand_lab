"""An Omaha range language (a practical subset of the familiar ProPokerTools style), pure Python, no dependencies.

What this is: a way to write down a set of starting hands, with weights, and to count and list it exactly. It says
nothing about what anyone should do with those hands. Every `top N%` in it is measured against the equity ranking
described in `omaharank.py` (all-in equity against one random hand, heads-up: not a playability ranking, not solved).

Text accepted today by the other Omaha tools stays valid: `omahaequity` and `omahariver` read lists of exact hands, one
per line with an optional weight (`AsKdQhJc 0.5`). In this language an exact hand is a pattern of four cards with suits
(`AsKdQhJc`), so `expand_hand_list` / `from_hand_list` convert between the two, and `omahaequity` accepts a range
text for a seat as well.

THE LANGUAGE (case matters for ranks and suits: ranks are capitals, suits are lowercase c d h s; words are any case)

  atoms
    AsKsQdJd         exact hand: these cards, nothing else      AsKs      any hand containing As and Ks
    AAxx  AA  KK     rank pattern: the hand contains these ranks (x is "any card"); KK is the same as KKxx
    AKQJ  T987       four ranks (a hand with exactly those ranks); AKxx contains an ace and a king
    B  M  L          one card from a rank class: B broadway T J Q K A, M middle 6 7 8 9, L low 2 3 4 5 (ace is high)
    [T-A]  [9JQ]  [2-5A]   one card from a set of ranks; spans and single ranks mix (e.g. [T-A][T-A]xx)
    ds  ss  r  mono  suit shape: ds = two or more suits with two or more cards each (4 cards: 2+2), ss = exactly one
                     suited pair and nothing more of a suit (4 cards: 2+1+1), r = rainbow (no two cards share a suit,
                     also written rainbow), mono = all one suit; other-suits = none of ds, ss, r (3+1 and mono)
    ass              suited ace: an ace and another card of its suit (also written nut-suited)
    pair             exactly one paired rank (2+1+1)    two-pair   two paired ranks (2+2), also written double-paired
    trips            three of a kind (3+1)              quads      four of a kind      unpaired   no two ranks equal
    paired           any rank twice or more             broadway   every card T or higher
    rundown          all ranks different and connected (ace high or low), rundown-1gap and rundown-2gap: that many
                     missing ranks in between in total (rundown-3gap too); positions for four cards:
                     rundown-1gap-top|middle|bottom (where the single gap is) and rundown-2gap-top|middle|bottom|split
    top 20%  10%-20% the hands ranked in that part of all hands by the equity ranking (four-card PLO only)
    cat-aaxx cat-kkjj cat-pairs cat-doublepaired cat-rundown cat-onegap cat-twogap cat-broadway cat-acesuited cat-other
                     the ten structure rows of the builder's matrix, exclusive and in this order: the first that fits
                     wins (AA in hand; else KK, QQ or JJ; else one other paired rank; else two paired ranks; else, for
                     unpaired hands, rundown / one gap / two gaps; else three or more broadway cards; else a suited ace;
                     else other). Four-card games only.
  operators (tightest first)
    !x   not        x:y   and (both)        x, y   or (also a space, a semicolon or a new line)        ( ... )
    x@50 weight in percent for the whole item before it (x:y@50); weights multiply inside an and.
    Later items win: in `AAxx, AAxx:ds@0` the double-suited aces are taken out again, `KK@0` removes kings.
  weights: the combos of an item count at its weight; a weight of 0 removes them.

`parse(text, game)` gives the canonical text, the exact number of combos and their weight total. Error messages name the
position and the token. `expand` yields the hands lazily, dead cards respected. Games: plo, plo8 (four cards), plo5,
bigo (five), plo6 (six). For five and six cards the language is the same where it is well defined: patterns without
suits, rank classes, suit shapes, pairs, rundowns, weights and the operators; exact cards, `ass`, `top` and the `cat-`
rows are four-card only and say so.
"""
from collections import Counter
from functools import lru_cache
from itertools import combinations, combinations_with_replacement, permutations, product
import re
import threading

from . import omahaeval
from . import omaharank

RANKS = '23456789TJQKA'
SUITS = 'cdhs'
GAMES = {k: v[0] for k, v in omahaeval.GAMES.items()}          # key -> hole cards
CLASS_SETS = {'B': frozenset(range(8, 13)), 'M': frozenset(range(4, 8)), 'L': frozenset(range(0, 4))}
MAX_TEXT = 6000
MAX_PAGE = 200

CATS = [('cat-aaxx', 'AAxx', 'a pair of aces in the hand'),
        ('cat-kkjj', 'KK-JJ', 'a pair of kings, queens or jacks (no aces pair)'),
        ('cat-pairs', 'other pairs', 'exactly one other paired rank'),
        ('cat-doublepaired', 'double-paired', 'two other paired ranks'),
        ('cat-rundown', 'rundowns', 'four connected ranks (ace high or low)'),
        ('cat-onegap', 'one-gap', 'four ranks with one missing rank inside'),
        ('cat-twogap', 'two-gap', 'four ranks with two missing ranks inside'),
        ('cat-broadway', 'broadway', 'three or more cards T or higher, otherwise unconnected'),
        ('cat-acesuited', 'ace-suited', 'a suited ace, otherwise none of the above'),
        ('cat-other', 'other', 'everything else')]
CAT_NAMES = [c[0] for c in CATS]
COLS = [('ds', 'double-suited'), ('ss', 'single-suited'), ('r', 'rainbow'), ('other-suits', 'other (3+1, mono)')]
ALIASES = {'rainbow': 'r', 'nut-suited': 'ass', 'double-suited': 'ds', 'single-suited': 'ss', 'suited-ace': 'ass',
           'double-paired': 'two-pair', 'doublepaired': 'two-pair', 'cat-doublepair': 'cat-doublepaired'}
SIMPLE = {'ds', 'ss', 'r', 'mono', 'other-suits', 'ass', 'pair', 'two-pair', 'trips', 'quads', 'unpaired', 'paired',
          'broadway'} | set(CAT_NAMES)
RUNDOWN = re.compile(r'rundown(?:-(\d)gap(?:-(top|middle|bottom|split))?)?')
WORD_STOP = ',:()!@; \t\r\n'


class RangeError(ValueError):
    """A range text that cannot be read. `pos` is the 1-based character position and `token` the text it points at."""

    def __init__(self, message, pos=None, token=None):
        self.reason, self.pos, self.token = message, pos, token
        where = '' if pos is None else f'Position {pos}' + (f', "{token}"' if token else '') + ': '
        super().__init__(where + message)


def _comb(n, k):
    from math import comb
    return comb(n, k)


# =========================================================================== views of a hand
class V:
    """What the atoms look at: ranks (descending, repeats kept), rank counts, the suit holdings, suit shape, cards."""
    __slots__ = ('n', 'ranks', 'mult', 'hold', 'prof', 'cards', 'key')

    def __init__(self, n, ranks, mult, prof, hold=None, cards=None, key=None):
        self.n, self.ranks, self.mult, self.prof, self.hold, self.cards, self.key = n, ranks, mult, prof, hold, cards, key


def _key_of(hold):
    return '|'.join(''.join(RANKS[r] for r in h) for h in hold)


def hold_of(cards):
    """The suit holdings of a hand (cards are ints rank*4+suit): a sorted tuple of rank tuples, one per suit used."""
    by = {}
    for c in cards:
        by.setdefault(c & 3, []).append(c >> 2)
    return tuple(sorted((tuple(sorted(v, reverse=True)) for v in by.values()), reverse=True))


def class_key(cards):
    """The suit-relabelling class of a hand as text, e.g. As Ks Qd Jd -> 'AK|QJ' (one group of ranks per suit used)."""
    return _key_of(hold_of(cards))


def parse_class_key(key):
    hold = []
    for part in key.split('|'):
        if not part or any(ch not in RANKS for ch in part):
            raise ValueError(f'"{key}" is not a hand class')
        hold.append(tuple(RANKS.index(ch) for ch in part))
    return tuple(sorted(hold, reverse=True))


def class_size(hold):
    """How many hands (with suits) belong to a class: ways to give each group its own suit."""
    k = len(hold)
    size = 24 // _fact(4 - k)
    for m in Counter(hold).values():
        size //= _fact(m)
    return size


def _fact(n):
    return 1 if n < 2 else n * _fact(n - 1)


def view_of_cards(cards, n=None):
    n = len(cards) if n is None else n
    hold = hold_of(cards)
    ranks = tuple(sorted((c >> 2 for c in cards), reverse=True))
    return V(n, ranks, Counter(ranks), tuple(sorted((len(h) for h in hold), reverse=True)), hold, tuple(sorted(cards)),
             _key_of(hold))


def orbit(hold, dead_mask=0):
    """Every hand (sorted card tuple) of a class, skipping hands that use a dead card."""
    seen = set()
    for suits in permutations(range(4), len(hold)):
        cards = tuple(sorted(r * 4 + s for h, s in zip(hold, suits) for r in h))
        if cards in seen:
            continue
        seen.add(cards)
        if dead_mask:
            m = 0
            for c in cards:
                m |= 1 << c
            if m & dead_mask:
                continue
        yield cards


# =========================================================================== the class tables (what a range is counted over)
class Table:
    """Every hand class of a game: for four cards the 16,432 suit classes, for five and six cards the (ranks, suit
    shape) cells. `combos[i]` is how many hands the entry stands for; `views[i]` is what the atoms look at."""

    def __init__(self, n, views, combos, cards_ok):
        self.n, self.views, self.combos, self.cards_ok = n, views, combos, cards_ok
        self.total = sum(combos)
        self.index = {v.key: i for i, v in enumerate(views)} if cards_ok else {}


def _classes4():
    subsets = {s: list(combinations(range(12, -1, -1), s)) for s in (1, 2, 3, 4)}
    out = []
    for sizes in ((4,), (3, 1), (2, 2), (2, 1, 1), (1, 1, 1, 1)):
        runs = []
        for s in sizes:
            if runs and runs[-1][0] == s:
                runs[-1][1] += 1
            else:
                runs.append([s, 1])
        for pick in product(*[combinations_with_replacement(subsets[s], k) for s, k in runs]):
            hold = tuple(sorted((h for group in pick for h in group), reverse=True))
            out.append(hold)
    out.sort(reverse=True)
    return out


def _build4():
    views, combos = [], []
    for hold in _classes4():
        ranks = tuple(sorted((r for h in hold for r in h), reverse=True))
        views.append(V(4, ranks, Counter(ranks), tuple(sorted((len(h) for h in hold), reverse=True)), hold, None, _key_of(hold)))
        combos.append(class_size(hold))
    return Table(4, views, combos, True)


@lru_cache(maxsize=None)
def _shape_ways(mults):
    """For a rank multiplicity pattern (sorted tuple, e.g. (2,1,1)): {suit shape: number of suit assignments}."""
    out = Counter()
    choices = [list(combinations(range(4), m)) for m in mults]
    for pick in product(*choices):
        counts = [0, 0, 0, 0]
        for subset in pick:
            for s in subset:
                counts[s] += 1
        out[tuple(sorted((c for c in counts if c), reverse=True))] += 1
    return dict(out)


def _buildn(n):
    views, combos = [], []
    for ms in combinations_with_replacement(range(12, -1, -1), n):
        mult = Counter(ms)
        if max(mult.values()) > 4:
            continue
        ranks = tuple(ms)
        ways = _shape_ways(tuple(sorted(mult.values(), reverse=True)))
        for shape in sorted(ways, reverse=True):
            views.append(V(n, ranks, mult, shape))
            combos.append(ways[shape])
    return Table(n, views, combos, False)


_TABLES, _TABLE_LOCK = {}, threading.Lock()


def table(n):
    with _TABLE_LOCK:
        if n not in _TABLES:
            _TABLES[n] = _build4() if n == 4 else _buildn(n)
        return _TABLES[n]


# =========================================================================== atoms
def _match(specs, cards):
    """Can every spec take its own card? specs: [(rank set, suit|None)], cards: [(rank, suit)]. Small backtracking."""
    used = [False] * len(cards)

    def go(i):
        if i == len(specs):
            return True
        want, suit = specs[i]
        for j, (r, s) in enumerate(cards):
            if not used[j] and r in want and (suit is None or s == suit):
                used[j] = True
                if go(i + 1):
                    return True
                used[j] = False
        return False
    return go(0)


def _gap_vector(v):
    """The gaps between consecutive ranks of a hand of all-different ranks (best of ace high and ace low), or None."""
    if len(v.mult) != v.n:
        return None
    r = sorted(v.mult, reverse=True)
    best = [a - b - 1 for a, b in zip(r, r[1:])]
    if r[0] == 12:
        low = r[1:] + [-1]
        alt = [a - b - 1 for a, b in zip(low, low[1:])]
        if sum(alt) < sum(best):
            best = alt
    return best


def _paired(v):
    return sum(1 for c in v.mult.values() if c >= 2)


def _ass(v):
    if v.hold is not None:
        return any(len(h) >= 2 and h[0] == 12 for h in v.hold)
    raise RangeError('the suited ace needs the suits of each card, which this game does not track here')


def _cat_of(v):
    m = v.mult
    if m.get(12, 0) >= 2:
        return 0
    if any(m.get(r, 0) >= 2 for r in (11, 10, 9)):
        return 1
    p = _paired(v)
    if p == 1:
        return 2
    if p >= 2:
        return 3
    tot = sum(_gap_vector(v))
    if tot <= 2:
        return 4 + tot
    if sum(1 for r in v.ranks if r >= 8) >= 3:
        return 7
    return 8 if _ass(v) else 9


def _kw(name, v):
    if name == 'ds':
        return sum(1 for s in v.prof if s >= 2) >= 2
    if name == 'ss':
        return sum(1 for s in v.prof if s >= 2) == 1 and v.prof[0] == 2
    if name == 'r':
        return v.prof[0] == 1
    if name == 'mono':
        return len(v.prof) == 1
    if name == 'other-suits':
        return not (_kw('ds', v) or _kw('ss', v) or _kw('r', v))
    if name == 'ass':
        return _ass(v)
    vals = sorted(v.mult.values(), reverse=True)
    if name == 'pair':
        return vals[0] == 2 and _paired(v) == 1
    if name == 'two-pair':
        return vals[0] == 2 and _paired(v) == 2
    if name == 'trips':
        return vals[0] == 3
    if name == 'quads':
        return vals[0] == 4
    if name == 'unpaired':
        return vals[0] == 1
    if name == 'paired':
        return vals[0] >= 2
    if name == 'broadway':
        return v.ranks[-1] >= 8
    if name.startswith('cat-'):
        return _cat_of(v) == CAT_NAMES.index(name)
    m = RUNDOWN.fullmatch(name)
    g = _gap_vector(v)
    if g is None:
        return False
    k = int(m.group(1)) if m.group(1) else 0
    if sum(g) != k:
        return False
    pos = m.group(2)
    if pos is None:
        return True
    g = tuple(g)
    if k == 1:
        return g == {'top': (1, 0, 0), 'middle': (0, 1, 0), 'bottom': (0, 0, 1)}[pos]
    if pos == 'split':
        return sum(1 for x in g if x) == 2
    return g == {'top': (2, 0, 0), 'middle': (0, 2, 0), 'bottom': (0, 0, 2)}[pos]


def _pat(specs, v):
    real = [s for s in specs if s[0] is not None]
    if v.cards is not None:
        cards = [(c >> 2, SUITS[c & 3]) for c in v.cards]
    else:
        cards = [(r, None) for r in v.ranks]
    return _match(real, cards)


class Ctx:
    """What an evaluation needs besides the hand: the ranking for `top` (looked up lazily) and a per-class memo."""

    def __init__(self, game):
        self.game = game
        self._rank = None

    def intervals(self):
        if self._rank is None:
            self._rank = omaharank.load(self.game)
        return self._rank


def _atom(node, v, ctx):
    kind = node[0]
    if kind == 'pat':
        return 1.0 if _pat(node[1], v) else None
    if kind == 'kw':
        return 1.0 if _kw(node[1], v) else None
    # top
    iv = ctx.intervals().interval(v.key)
    lo, hi = node[1] / 100.0, node[2] / 100.0
    a, b = iv
    if b <= a:
        return None
    ov = min(hi, b) - max(lo, a)
    if ov <= 1e-12:
        return None
    return min(1.0, ov / (b - a))


def ev(node, v, ctx):
    """Weight (0..1) of the hand under the node, or None when it does not match."""
    kind = node[0]
    if kind == 'not':
        return 1.0 if ev(node[1], v, ctx) is None else None
    if kind == 'and':
        w = 1.0
        for part in node[1]:
            r = ev(part, v, ctx)
            if r is None:
                return None
            w *= r
        return w
    if kind == 'group':
        return ev_items(node[1], v, ctx)
    return _atom(node, v, ctx)


def ev_items(items, v, ctx):
    out = None
    for node, w in items:
        r = ev(node, v, ctx)
        if r is not None:
            out = r * (1.0 if w is None else w)
    return out


def last_match(items, v, ctx):
    """Index of the item that decides this hand (the last one that matches), or None."""
    out = None
    for i, (node, _) in enumerate(items):
        if ev(node, v, ctx) is not None:
            out = i
    return out


def needs_cards(node):
    """Does the node name specific cards (a suit written next to a rank)? Those break the suit symmetry, so such a
    range cannot be counted class by class."""
    kind = node[0]
    if kind == 'pat':
        return any(s[1] is not None for s in node[1])
    if kind == 'not':
        return needs_cards(node[1])
    if kind == 'and':
        return any(needs_cards(p) for p in node[1])
    if kind == 'group':
        return any(needs_cards(n) for n, _ in node[1])
    return False


def uses_top(node):
    kind = node[0]
    if kind == 'top':
        return True
    if kind == 'not':
        return uses_top(node[1])
    if kind == 'and':
        return any(uses_top(p) for p in node[1])
    if kind == 'group':
        return any(uses_top(n) for n, _ in node[1])
    return False


# ---- vectors over a table (class-level evaluation of whole ranges at once)
_VEC, _VEC_LOCK = {}, threading.Lock()


def _atom_vec(node, tab, ctx):
    key = (tab.n, node) if node[0] != 'top' else None
    if key is not None:
        got = _VEC.get(key)
        if got is not None:
            return got
    vec = [_atom(node, v, ctx) for v in tab.views]
    if key is not None:
        with _VEC_LOCK:
            if len(_VEC) > 400:
                _VEC.clear()
            _VEC[key] = vec
    return vec


def vec(node, tab, ctx):
    kind = node[0]
    if kind == 'not':
        return [1.0 if x is None else None for x in vec(node[1], tab, ctx)]
    if kind == 'and':
        parts = [vec(p, tab, ctx) for p in node[1]]
        out = parts[0]
        for nxt in parts[1:]:
            out = [None if a is None or b is None else a * b for a, b in zip(out, nxt)]
        return list(out)
    if kind == 'group':
        return vec_items(node[1], tab, ctx)
    return _atom_vec(node, tab, ctx)


def vec_items(items, tab, ctx):
    out = [None] * len(tab.views)
    for node, w in items:
        got = vec(node, tab, ctx)
        if w is None:
            out = [o if g is None else g for o, g in zip(out, got)]
        else:
            out = [o if g is None else g * w for o, g in zip(out, got)]
    return out


# =========================================================================== reading the text
class _Parser:
    def __init__(self, text, n, game):
        self.t, self.n, self.game, self.i = text, n, game, 0

    def err(self, msg, start=None, token=None):
        start = self.i if start is None else start
        if token is None:
            j = start
            while j < len(self.t) and self.t[j] not in WORD_STOP:
                j += 1
            token = self.t[start:max(j, start + 1)]
        raise RangeError(msg, start + 1, token.strip())

    def ws(self):
        while self.i < len(self.t) and self.t[self.i] in ' \t\r\n':
            self.i += 1

    def items(self, closing):
        """item (sep item)* until `closing` (')' or end of text)."""
        out = []
        while True:
            self.ws()
            while self.i < len(self.t) and self.t[self.i] in ',;':
                self.i += 1
                self.ws()
            if self.i >= len(self.t):
                if closing:
                    self.err('a bracket was opened here and never closed', self.open_at, '(')
                return tuple(out)
            if self.t[self.i] == ')':
                if not closing:
                    self.err('this closing bracket has no opening bracket', token=')')
                return tuple(out)
            out.append(self.item())
            self.ws()
            if self.i < len(self.t) and self.t[self.i] in ':!@':
                self.err('did not expect this here (an item may end with one @weight; put operators between atoms)')

    def item(self):
        node = self.andexpr()
        self.ws()
        w = None
        if self.i < len(self.t) and self.t[self.i] == '@':
            start = self.i
            self.i += 1
            self.ws()
            j = self.i
            while j < len(self.t) and self.t[j] not in WORD_STOP:
                j += 1
            word = self.t[self.i:j]
            m = re.fullmatch(r'(\d+(?:\.\d+)?|\.\d+)%?', word)
            if not m:
                self.err('a weight is a percentage from 0 to 100, like @50', start, '@' + word)
            val = float(m.group(1))
            if val > 100:
                self.err('a weight cannot be more than 100', start, '@' + word)
            w = round(val / 100.0, 6)
            self.i = j
        return (node, w)

    def andexpr(self):
        parts = [self.unary()]
        while True:
            save = self.i
            self.ws()
            if self.i < len(self.t) and self.t[self.i] == ':':
                self.i += 1
                self.ws()
                parts.append(self.unary())
            else:
                self.i = save
                break
        return parts[0] if len(parts) == 1 else ('and', tuple(parts))

    def unary(self):
        self.ws()
        if self.i >= len(self.t):
            self.err('an item was expected here', token='')
        c = self.t[self.i]
        if c == '!':
            self.i += 1
            return ('not', self.unary())
        if c == '(':
            start = self.i
            self.i += 1
            self.open_at = start
            items = self.items(True)
            if not items:
                self.err('this bracket is empty', start, '()')
            self.i += 1                                     # the ')'
            return ('group', items)
        if c in ',:@)':
            self.err('an item was expected here')
        return self.atom()

    def word(self):
        j = self.i
        while j < len(self.t) and self.t[j] not in WORD_STOP:
            j += 1
        return j

    def atom(self):
        start = self.i
        j = self.word()
        word = self.t[start:j]
        low = word.lower()
        if low == 'top' or re.fullmatch(r'top\d[\d.]*%?', low):
            return self.top(start, j, word)
        m = re.fullmatch(r'(\d+(?:\.\d+)?)%-(\d+(?:\.\d+)?)%', word)
        if m:
            self.i = j
            return self.slice(start, word, float(m.group(1)), float(m.group(2)))
        if re.fullmatch(r'\d+(?:\.\d+)?%', word):
            self.err('a percentage on its own is not a hand: write top 20% or 10%-20%', start, word)
        self.i = j
        low = ALIASES.get(low, low)
        if low in SIMPLE or RUNDOWN.fullmatch(low):
            return self.keyword(low, start, word)
        return self.pattern(word, start)

    def top(self, start, j, word):
        if word.lower() == 'top':
            k = j
            while k < len(self.t) and self.t[k] in ' \t':
                k += 1
            e = k
            while e < len(self.t) and self.t[e] not in WORD_STOP:
                e += 1
            num = self.t[k:e]
        else:
            num, e = word[3:], j
        m = re.fullmatch(r'(\d+(?:\.\d+)?)%?', num)
        if not m:
            self.err('"top" needs a percentage, like top 20%', start, (word + ' ' + num).strip())
        self.i = e
        token = self.t[start:e]
        pct = float(m.group(1))
        if pct > 100:
            self.err('a percentage cannot be more than 100', start, token)
        return self.rank_node(start, token, 0.0, pct)

    def slice(self, start, token, lo, hi):
        if not 0 <= lo < hi <= 100:
            self.err('a slice needs 0 <= first < second <= 100, like 10%-20%', start, token)
        return self.rank_node(start, token, lo, hi)

    def rank_node(self, start, token, lo, hi):
        if self.n != 4 or self.game != 'plo':
            self.err('there is no equity ranking shipped for this game, so "top" and percentage slices cannot be used here '
                     '(a ranking exists only for four-card Pot-Limit Omaha, high hand only)', start, token)
        try:
            omaharank.load(self.game)
        except ValueError as exc:
            self.err(str(exc), start, token)
        return ('top', round(lo, 6), round(hi, 6))

    def keyword(self, name, start, word):
        if name.startswith('cat-') and self.n != 4:
            self.err('the structure rows are for four-card games only', start, word)
        if name == 'ass' and self.n != 4:
            self.err('the suited ace needs the suits of each card; it is for four-card games only', start, word)
        if name.startswith('cat-') and name not in CAT_NAMES:
            self.err('this is not a structure row (use ' + ', '.join(CAT_NAMES) + ')', start, word)
        m = RUNDOWN.fullmatch(name)
        if m:
            k, pos = (int(m.group(1)) if m.group(1) else 0), m.group(2)
            if m.group(1) is not None and not 1 <= k <= self.n - 1:
                self.err(f'a rundown of {self.n} cards can have 1 to {self.n - 1} gaps', start, word)
            if pos is not None:
                if self.n != 4:
                    self.err('gap positions are for four-card games only', start, word)
                if k == 1 and pos == 'split':
                    self.err('a single gap cannot be split (use top, middle or bottom)', start, word)
                if k > 2:
                    self.err('gap positions are given for one or two gaps only', start, word)
        return ('kw', name)

    def pattern(self, word, start):
        specs, i = [], 0
        while i < len(word):
            c = word[i]
            if c == '[':
                j = word.find(']', i)
                if j < 0:
                    self.err('this [ has no closing ]', start + i, word[i:])
                ranks = self.bracket(word[i + 1:j], start + i, word[i:j + 1])
                i = j + 1
            elif c in RANKS:
                ranks, i = frozenset([RANKS.index(c)]), i + 1
            elif c in 'xX':
                ranks, i = None, i + 1
            elif c in CLASS_SETS:
                ranks, i = CLASS_SETS[c], i + 1
            else:
                hint = ''
                if c.islower() and c.upper() in RANKS + 'BML':
                    hint = f' Ranks are written in capitals (try {c.upper()}).'
                elif c == '1' and word[i:i + 2] == '10':
                    hint = ' Write ten as T.'
                elif c == '+':
                    hint = ' A plus sign is not part of this language; list the hands or use [..] sets.'
                self.err(f'"{c}" is not a rank, x, B, M, L or a keyword.{hint}', start + i, word)
            suit = None
            if i < len(word) and word[i] in SUITS:
                suit = word[i]
                if ranks is None:
                    self.err('x cannot have a suit (write the rank)', start + i - 1, word)
                i += 1
            specs.append((ranks, suit))
        if not specs:
            self.err('nothing to read here', start, word)
        if len(specs) > self.n:
            self.err(f'a hand has {self.n} cards in this game, this pattern names {len(specs)}', start, word)
        if self.n != 4 and any(s[1] for s in specs):
            self.err('exact cards (suits written next to ranks) are for four-card games only', start, word)
        seen = set()
        for ranks, suit in specs:
            if suit and ranks is not None and len(ranks) == 1:
                card = (next(iter(ranks)), suit)
                if card in seen:
                    self.err(f'the card {RANKS[card[0]]}{suit} is named twice', start, word)
                seen.add(card)
        return ('pat', canon_specs(specs, self.n))

    def bracket(self, body, pos, token):
        out, i = set(), 0
        if not body:
            self.err('this [ ] set is empty', pos, token)
        while i < len(body):
            c = body[i]
            if c not in RANKS:
                self.err(f'"{c}" is not a rank (a [ ] set holds ranks and spans like T-A)', pos + 1 + i, token)
            if i + 2 < len(body) + 0 and body[i + 1] == '-':
                d = body[i + 2]
                if d not in RANKS:
                    self.err(f'"{d}" is not a rank', pos + 3 + i, token)
                a, b = sorted((RANKS.index(c), RANKS.index(d)))
                out.update(range(a, b + 1))
                i += 3
            else:
                out.add(RANKS.index(c))
                i += 1
        return frozenset(out)


def canon_specs(specs, n):
    """Specs in a fixed order, padded with x to the hand size: exact cards first, then sets from high to low."""
    real = [s for s in specs if s[0] is not None]

    def key(s):
        ranks, suit = s
        return (0 if suit is not None else 1, -max(ranks), -len(ranks), '' if suit is None else str(SUITS.index(suit)),
                tuple(sorted(ranks)))
    real.sort(key=key)
    real += [(None, None)] * (n - len(real))
    return tuple(real)


# =========================================================================== writing the text back
def _set_text(ranks):
    for name, s in CLASS_SETS.items():
        if ranks == s:
            return name
    r = sorted(ranks)
    if len(r) == 1:
        return RANKS[r[0]]
    parts, i = [], 0
    while i < len(r):
        j = i
        while j + 1 < len(r) and r[j + 1] == r[j] + 1:
            j += 1
        parts.append(RANKS[r[i]] if j == i else RANKS[r[i]] + RANKS[r[j]] if j == i + 1 else RANKS[r[i]] + '-' + RANKS[r[j]])
        i = j + 1
    return '[' + ''.join(parts) + ']'


def _weight_text(w):
    return '@' + ('%g' % round(w * 100, 4))


def node_text(node):
    kind = node[0]
    if kind == 'pat':
        return ''.join('x' if r is None else _set_text(r) + (s or '') for r, s in node[1])
    if kind == 'kw':
        return node[1]
    if kind == 'top':
        lo, hi = node[1], node[2]
        return f'top {hi:g}%' if lo == 0 else f'{lo:g}%-{hi:g}%'
    if kind == 'not':
        inner = node[1]
        return '!' + (node_text(inner) if inner[0] not in ('and',) else '(' + node_text(inner) + ')')
    if kind == 'and':
        return ':'.join(node_text(p) for p in node[1])
    return '(' + items_text(node[1]) + ')'


def items_text(items):
    return ', '.join(node_text(n) + ('' if w is None else _weight_text(w)) for n, w in items)


# =========================================================================== a parsed range
def hand_text(cards):
    return ''.join(RANKS[c >> 2] + SUITS[c & 3] for c in sorted(cards, key=lambda c: (-(c >> 2), c & 3)))


def cards_of(text, n=None):
    """'AsKdQhJc' or 'As Kd Qh Jc' -> sorted card ints (raises ValueError)."""
    s = re.sub(r'[\s,]+', '', text)
    if len(s) % 2:
        raise ValueError(f'"{text}" is not a list of cards')
    out = []
    for i in range(0, len(s), 2):
        r, su = s[i].upper(), s[i + 1].lower()
        if r not in RANKS or su not in SUITS:
            raise ValueError(f'"{s[i:i + 2]}" is not a card (use a rank and a suit, like Kh or 9s)')
        out.append(RANKS.index(r) * 4 + SUITS.index(su))
    if len(set(out)) != len(out):
        raise ValueError(f'"{text}" repeats a card')
    if n is not None and len(out) != n:
        raise ValueError(f'a hand has {n} cards in this game, not {len(out)}')
    return tuple(sorted(out))


class Range:
    """A parsed range. `canonical` is the text written back; `count` the exact number of combos with a weight above 0
    (live ones, with the dead cards removed); `weight_total` their weights added up; `percent` the share of all live
    hands (`weight_total` / hands that avoid the dead cards)."""

    def __init__(self, text, game, items, dead):
        self.text, self.game, self.items = text, game, items
        self.n = GAMES[game]
        self.dead = tuple(sorted(dead))
        self.dead_mask = 0
        for c in self.dead:
            self.dead_mask |= 1 << c
        self.ctx = Ctx(game)
        self.canonical = items_text(items)
        self.cards_mode = any(needs_cards(n) for n, _ in items)
        self.uses_top = any(uses_top(n) for n, _ in items)
        self._count = None
        self._hands = None

    # ---- counting
    def _class_weights(self):
        tab = table(self.n)
        if self.cards_mode:
            raise RuntimeError('class weights do not exist for ranges that name exact cards')
        return tab, vec_items(self.items, tab, self.ctx)

    def live_total(self):
        return _comb(52 - len(self.dead), self.n)

    def _compute(self):
        if self._count is not None:
            return
        if not self.cards_mode and not self.dead:
            tab, w = self._class_weights()
            count, total = 0, 0.0
            for combos, x in zip(tab.combos, w):
                if x:
                    count += combos
                    total += combos * x
        else:
            if self.dead and self.n != 4:
                raise RangeError('dead cards cannot be used when counting five- and six-card ranges (remove them, or use a four-card game)')
            count, total = 0, 0.0
            for _, x in self.expand():
                count += 1
                total += x
        self._count = (count, round(total, 6))

    @property
    def count(self):
        self._compute()
        return self._count[0]

    @property
    def weight_total(self):
        self._compute()
        return self._count[1]

    @property
    def percent(self):
        return 100.0 * self.weight_total / self.live_total()

    # ---- hands
    def weight_of(self, cards):
        """Weight (0 when out) of one exact hand, whatever it is made of; the hand must not use a dead card."""
        cards = tuple(cards)
        if self.dead_mask and any(self.dead_mask >> c & 1 for c in cards):
            return 0.0
        return ev_items(self.items, view_of_cards(cards, self.n), self.ctx) or 0.0

    def clause_of(self, cards):
        """The item (index, canonical text) of the range text that decides this hand, or None when no item matches."""
        i = last_match(self.items, view_of_cards(tuple(cards), self.n), self.ctx)
        if i is None:
            return None
        node, w = self.items[i]
        return {'index': i, 'text': node_text(node) + ('' if w is None else _weight_text(w)), 'weight': w}

    def expand(self):
        """Lazily yield (cards, weight) for every live hand with a weight above 0. Class by class, strongest first for
        four cards; the order is fixed."""
        if self.cards_mode:
            yield from self._expand_cards()
            return
        tab, w = self._class_weights()
        for i, x in enumerate(w):
            if not x:
                continue
            v = tab.views[i]
            if tab.cards_ok:
                for cards in orbit(v.hold, self.dead_mask):
                    yield cards, x
            else:
                for cards in _cell_hands(v, self.dead_mask):
                    yield cards, x

    def _candidates(self):
        """Hands to test when the range names exact cards: hands containing the cards an item names, or every hand."""
        live = [c for c in range(52) if not self.dead_mask >> c & 1]
        seen = set()
        tab = table(4)
        for node, _ in self.items:
            parts = node[1] if node[0] == 'and' else (node,)
            anchor = None
            for p in parts:
                if p[0] == 'pat':
                    fixed = [(next(iter(r)) * 4 + SUITS.index(s)) for r, s in p[1] if r is not None and s and len(r) == 1]
                    if fixed:
                        anchor = fixed
                        break
            if anchor is not None:
                if any(self.dead_mask >> c & 1 for c in anchor):
                    continue
                rest = [c for c in live if c not in anchor]
                for extra in combinations(rest, 4 - len(anchor)):
                    cards = tuple(sorted(anchor + list(extra)))
                    if cards not in seen:
                        seen.add(cards)
                        yield cards
            elif not needs_cards(node):
                w = vec(node, tab, self.ctx)
                for i, x in enumerate(w):
                    if x:
                        for cards in orbit(tab.views[i].hold, self.dead_mask):
                            if cards not in seen:
                                seen.add(cards)
                                yield cards
            else:
                free = [p for p in parts if not needs_cards(p)]
                if free:                                  # a part that does not name cards bounds the candidates
                    best = None
                    for p in free:
                        w = vec(p, tab, self.ctx)
                        size = sum(tab.combos[i] for i, x in enumerate(w) if x)
                        if best is None or size < best[0]:
                            best = (size, w)
                    for i, x in enumerate(best[1]):
                        if x:
                            for cards in orbit(tab.views[i].hold, self.dead_mask):
                                if cards not in seen:
                                    seen.add(cards)
                                    yield cards
                else:
                    for cards in combinations(live, 4):
                        if cards not in seen:
                            seen.add(cards)
                            yield cards

    def _expand_cards(self):
        for cards in sorted(self._candidates()):
            x = ev_items(self.items, view_of_cards(cards, 4), self.ctx)
            if x:
                yield cards, x

    # ---- pages of the list
    def page(self, sort='rank', descending=False, offset=0, limit=50):
        """A page of hands: [{cards, text, weight, class, percentile, equity}] and the total. Sorts: rank (the equity
        ranking, strongest first; hands without a ranking keep the table order), hand (alphabetical by class text) and
        weight. All of them sort whole classes, so a page of a huge range is cheap."""
        if sort not in ('rank', 'hand', 'weight'):
            raise ValueError('sort must be rank, hand or weight')
        limit = max(1, min(int(limit), MAX_PAGE))
        offset = max(0, int(offset))
        ranking = None
        if self.game == 'plo':
            try:
                ranking = omaharank.load('plo')
            except ValueError:
                ranking = None
        rows = []
        if self.cards_mode:
            for cards, x in self.expand():
                rows.append((class_key(cards), cards, x))
            rows.sort(key=lambda r: self._sort_key(r[0], r[2], sort, ranking))
            if descending:
                rows.reverse()
            total = len(rows)
            chosen = rows[offset:offset + limit]
            return {'total': total, 'hands': [self._row(k, c, x, ranking) for k, c, x in chosen]}
        tab, w = self._class_weights()
        order = [i for i, x in enumerate(w) if x]
        if tab.cards_ok:
            order.sort(key=lambda i: self._sort_key(tab.views[i].key, w[i], sort, ranking))
        if descending:
            order.reverse()
        total, skipped, out = 0, 0, []
        for i in order:
            v = tab.views[i]
            live = tab.combos[i]
            if tab.cards_ok and self.dead_mask:
                live = sum(1 for _ in orbit(v.hold, self.dead_mask))
            elif self.dead_mask:
                live = sum(1 for _ in _cell_hands(v, self.dead_mask))
            total += live
            if len(out) >= limit or not live:
                continue
            if skipped + live <= offset:
                skipped += live
                continue
            hands = orbit(v.hold, self.dead_mask) if tab.cards_ok else _cell_hands(v, self.dead_mask)
            for cards in hands:
                if skipped < offset:
                    skipped += 1
                    continue
                if len(out) < limit:
                    out.append(self._row(v.key or _cell_key(v), cards, w[i], ranking))
        return {'total': total, 'hands': out}

    @staticmethod
    def _sort_key(key, weight, sort, ranking):
        if sort == 'hand':
            return (key,)
        if sort == 'weight':
            return (-weight, key)
        if ranking is not None:
            return (ranking.position(key), key)
        return (0, key)

    @staticmethod
    def _row(key, cards, weight, ranking):
        info = ranking.describe(key) if ranking is not None and key else None
        return {'cards': [RANKS[c >> 2] + SUITS[c & 3] for c in sorted(cards, key=lambda c: (-(c >> 2), c & 3))],
                'text': hand_text(cards), 'weight': round(weight, 4), 'class': key,
                'percentile': None if info is None else info['percentile'], 'equity': None if info is None else info['equity']}

    # ---- the builder matrix
    def matrix(self):
        """Structure rows x suit columns: {rows, cols, cells: [[{total, in_range, weight}]]} counted in combos."""
        if self.n != 4:
            raise ValueError('the category matrix is for four-card games only')
        return matrix(self)

    def to_dict(self):
        return {'game': self.game, 'canonical': self.canonical, 'count': self.count, 'weight_total': self.weight_total,
                'percent': round(self.percent, 4), 'live_total': self.live_total(), 'dead': [hand_text_card(c) for c in self.dead],
                'items': len(self.items), 'uses_top': self.uses_top, 'exact_cards': self.cards_mode}


def hand_text_card(c):
    return RANKS[c >> 2] + SUITS[c & 3]


def _cell_hands(v, dead_mask=0):
    """Hands (sorted card tuples) with a cell's ranks and suit shape (five and six cards)."""
    ranks = sorted(v.mult, reverse=True)
    choices = [list(combinations(range(4), v.mult[r])) for r in ranks]
    for pick in product(*choices):
        counts = [0, 0, 0, 0]
        for subset in pick:
            for s in subset:
                counts[s] += 1
        if tuple(sorted((c for c in counts if c), reverse=True)) != v.prof:
            continue
        cards = tuple(sorted(r * 4 + s for r, subset in zip(ranks, pick) for s in subset))
        if dead_mask:
            m = 0
            for c in cards:
                m |= 1 << c
            if m & dead_mask:
                continue
        yield cards


def _cell_key(v):
    return ''.join(RANKS[r] for r in v.ranks) + '/' + ''.join(str(s) for s in v.prof)


# =========================================================================== entry points
def check_game(game):
    if game not in GAMES:
        raise ValueError('game must be one of: ' + ', '.join(GAMES))
    return GAMES[game]


def _dead_cards(dead, n):
    if dead in (None, '', []):
        return ()
    if type(dead) is str:
        try:
            cards = cards_of(dead)
        except ValueError as exc:
            raise RangeError('the dead cards: ' + str(exc)) from None
    elif type(dead) is list:
        try:
            cards = cards_of(' '.join(dead))
        except (ValueError, TypeError) as exc:
            raise RangeError('the dead cards: ' + str(exc)) from None
    else:
        raise RangeError('the dead cards must be text like "As Kd"')
    if len(cards) > 52 - n:
        raise RangeError('too many dead cards')
    return cards


def parse(text, game='plo', dead=None):
    """Read a range text for `game`. Returns a `Range` (see its properties). Raises RangeError (a ValueError) naming the
    position and the token that cannot be read."""
    n = check_game(game)
    if type(text) is not str:
        raise RangeError('the range must be text')
    if len(text) > MAX_TEXT:
        raise RangeError(f'that range text is too long (the limit is {MAX_TEXT} characters)')
    p = _Parser(text, n, game)
    items = p.items(False)
    return Range(text, game, items, _dead_cards(dead, n))


def canonical(text, game='plo'):
    return parse(text, game).canonical


def expand(text_or_range, game='plo', dead=None):
    """Lazily yield (cards, weight) for every live hand of a range text (or a parsed Range)."""
    rng = text_or_range if isinstance(text_or_range, Range) else parse(text_or_range, game, dead)
    return rng.expand()


def weight_of(text_or_range, cards, game='plo'):
    rng = text_or_range if isinstance(text_or_range, Range) else parse(text_or_range, game)
    return rng.weight_of(cards)


def from_hand_list(hands, game='plo'):
    """[(cards, weight 0..1)] -> a range text, one exact hand per item (weights as @percent when below 1)."""
    n = check_game(game)
    items = []
    for cards, w in hands:
        node = ('pat', canon_specs([(frozenset([c >> 2]), SUITS[c & 3]) for c in cards], n))
        items.append((node, None if w >= 1 else round(w, 6)))
    return items_text(tuple(items))


def expand_hand_list(text, game='plo', limit=None):
    """The hands of a range as the lines the Omaha equity and PLO river tools read: [(hand text, weight)]. With `limit`,
    raises ValueError when the range has more hands than that (the caller says what the cap is)."""
    rng = parse(text, game)
    if limit is not None and rng.count > limit:
        raise ValueError(f'this range has {rng.count:,} hands; the limit here is {limit:,}')
    return [(hand_text(c), w) for c, w in rng.expand()]


# ---- the matrix
_ROWCOL = {}


def _row_col(tab):
    """Per class of the four-card table: (row, col) of the builder matrix."""
    if 'rc' not in _ROWCOL:
        rows, cols = [], []
        for v in tab.views:
            rows.append(_cat_of(v))
            if _kw('ds', v):
                cols.append(0)
            elif _kw('ss', v):
                cols.append(1)
            elif _kw('r', v):
                cols.append(2)
            else:
                cols.append(3)
        _ROWCOL['rc'] = (rows, cols)
    return _ROWCOL['rc']


def matrix(rng):
    tab = table(4)
    rows, cols = _row_col(tab)
    w = rng._class_weights()[1] if not rng.cards_mode else None
    cells = [[{'total': 0, 'in_range': 0, 'weight': 0.0} for _ in COLS] for _ in CATS]
    if w is None:
        for cards, x in rng.expand():
            i = tab.index[class_key(cards)]
            c = cells[rows[i]][cols[i]]
            c['in_range'] += 1
            c['weight'] += x
    for i, v in enumerate(tab.views):
        live = tab.combos[i] if not rng.dead_mask else sum(1 for _ in orbit(v.hold, rng.dead_mask))
        c = cells[rows[i]][cols[i]]
        c['total'] += live
        if w is not None and w[i]:
            c['in_range'] += live
            c['weight'] += live * w[i]
    for row in cells:
        for c in row:
            c['weight'] = round(c['weight'], 4)
    return {'rows': [{'id': r[0], 'label': r[1], 'about': r[2]} for r in CATS],
            'cols': [{'id': c[0], 'label': c[1]} for c in COLS], 'cells': cells}


def cell_term(row, col):
    """The text that stands for one matrix cell."""
    if row not in CAT_NAMES or col not in [c[0] for c in COLS]:
        raise ValueError('that is not a cell of the matrix')
    return f'{row}:{col}'


def toggle_cell(text, row, col, game='plo'):
    """Edit the range text so that one matrix cell is added or taken out, and say what was done.
    - the exact term is in the text as an item: that item is removed;
    - the same term with weight 0 is in the text: that item is removed (the cell comes back as the rest of the text has it);
    - the cell is fully in the range already (some other item covers it): the term is appended with @0 (taken out);
    - otherwise the term is appended (put in at full weight)."""
    term = cell_term(row, col)
    rng = parse(text, game)
    items = list(rng.items)
    want = parse(term, game).items[0][0]
    for i in range(len(items) - 1, -1, -1):
        if items[i][0] == want:
            del items[i]
            return {'text': items_text(tuple(items)), 'did': 'removed'}
    probe = parse(term, game)
    tab = table(4)
    cover = vec_items(rng.items, tab, rng.ctx)
    cell = vec_items(probe.items, tab, probe.ctx)
    hit = [i for i, x in enumerate(cell) if x]
    if hit and all(cover[i] for i in hit):
        items.append((want, 0.0))
        return {'text': items_text(tuple(items)), 'did': 'taken out'}
    items.append((want, None))
    return {'text': items_text(tuple(items)), 'did': 'added'}


# ---- the builder's filter panel: it writes the text for you
FILTERS = {
    'pair': [('any', 'Any pairing', None), ('unpaired', 'No pair (four different ranks)', 'unpaired'), ('paired', 'Has a pair', 'paired'),
             ('aces', 'Pair of aces (AAxx)', 'AAxx'), ('bigpairs', 'Pair of K, Q or J', '(KKxx, QQxx, JJxx)'),
             ('doublepaired', 'Double-paired (two pair)', 'two-pair'), ('trips', 'Trips or quads', '(trips, quads)')],
    'suits': [('any', 'Any suits', None), ('ds', 'Double-suited', 'ds'), ('ds-ss', 'Double- or single-suited', '(ds, ss)'),
              ('ss', 'Single-suited only', 'ss'), ('r', 'Rainbow', 'r'), ('ass', 'Has a suited ace', 'ass')],
    'connect': [('any', 'Any connectedness', None), ('rundown', 'Rundown (four connected ranks)', 'rundown'),
                ('rundown-1', 'Rundown with at most one gap', '(rundown, rundown-1gap)'),
                ('rundown-2', 'Rundown with at most two gaps', '(rundown, rundown-1gap, rundown-2gap)')],
}


def filters_text(params, game='plo'):
    """Range text from the filter panel: {pair, suits, connect, high ('any' or a rank), top (0-100; 100 or None = no cut)}."""
    n = check_game(game)
    if type(params) is not dict:
        raise ValueError('The filters must be an object')
    parts = []
    for name in ('pair', 'suits', 'connect'):
        choice = params.get(name, 'any')
        opts = {o[0]: o[2] for o in FILTERS[name]}
        if choice not in opts:
            raise ValueError(f'{name} must be one of: ' + ', '.join(opts))
        if opts[choice]:
            if choice == 'ass' and n != 4:
                raise ValueError('The suited ace filter is for four-card games only')
            parts.append(opts[choice])
    high = params.get('high', 'any')
    if high != 'any':
        if type(high) is not str or high not in RANKS:
            raise ValueError('high must be any or a rank (2 to A)')
        if RANKS.index(high) > 0:
            parts.append(f'[{high}-A]' + 'x' * (n - 1))
    top = params.get('top')
    if top is not None and top != 100:
        if type(top) not in (int, float) or isinstance(top, bool) or not 0 <= top <= 100:
            raise ValueError('top must be a percentage from 0 to 100')
        if game != 'plo':
            raise ValueError('The top-% cut needs the equity ranking, which exists for four-card Pot-Limit Omaha only')
        parts.append(f'top {top:g}%')
    return ':'.join(parts) if parts else 'x' * n
