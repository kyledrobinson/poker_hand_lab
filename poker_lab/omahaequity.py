"""All-in equity for Omaha games: PLO, 5-card PLO, 6-card PLO, PLO8 (hi-lo) and Big O (5-card hi-lo).

What this is: equity arithmetic. Every player is all-in with no more betting, and the answer is the share of the
pot each one takes on average over the cards still to come. It is not a solver and says nothing about what anyone
should do. Hands are ranked by `omahaeval` (exactly two hole cards and exactly three board cards), which is
cross-checked against PokerKit.

Each seat is one of
  an exact hand            "As Kd Qh Jc" (4, 5 or 6 cards, depending on the game)
  a short list of hands    one per line with an optional weight; the seat holds one of them, chosen with that
                           weight, and a list that cannot be dealt together with the other seats is skipped
  a random hand            any hand that no other seat, the board or the dead cards use

How the number is obtained:
  exact       every seat is an exact hand or a short list, the board has 3, 4 or 5 cards, and the work is small
              enough (turn and river always; a flop when every seat is one exact hand): every runout (and every
              joint choice from the lists) is counted once
  sampled     otherwise a seeded random sample of deals, with the standard error of each equity, stopping early
              if the time cap is reached (the result then says so and reports the samples it did get)
Hi-lo games (PLO8, Big O): half the pot goes to the best high hand and half to the best qualifying eight-or-better
low; when no low qualifies the high hand takes all of it. Ties split their half. Odd-chip rounding is ignored.
"""
from bisect import bisect_left
from itertools import combinations, product
from math import sqrt
from random import Random
from time import perf_counter

from . import fasteval, omahaeval, omaharange

RANKS = '23456789TJQKA'
SUITS = 'cdhs'
GAME_NAMES = {'plo': 'Pot-Limit Omaha', 'plo5': '5-Card PLO', 'plo6': '6-Card PLO', 'plo8': 'PLO Hi-Lo (PLO8)',
              'bigo': 'Big O (5-Card PLO8)'}
MIN_PLAYERS, MAX_PLAYERS = 2, 6
MAX_LIST = 300                  # hands in one seat's list
TIME_LIMIT = 15.0               # seconds; a sampled run stops here and reports what it has
DEFAULT_SAMPLES = 10000
MAX_SAMPLES = 100000
EXACT_EVALS = 30000             # exact only when runouts x hands to evaluate is at most this (about 4 s alone)
EXACT_JOINT = 400000            # ... and runouts x joint list choices is at most this
STREETS = {0: 'preflop', 3: 'flop', 4: 'turn', 5: 'river'}
NOTE = ('All-in equity: every player is all-in with no more betting. It is arithmetic over the cards to come, not '
        'advice about what to do.')


# --------------------------------------------------------------------------- parsing
def card_of(text):
    if type(text) is not str or len(text) != 2 or text[0].upper() not in RANKS or text[1].lower() not in SUITS:
        shown = text if type(text) is str else '?'
        hint = ' Write ten as T.' if shown.startswith('10') else ''
        raise ValueError(f'"{shown}" is not a card (use a rank and a suit, like Kh or 9s).{hint}')
    return RANKS.index(text[0].upper()) * 4 + SUITS.index(text[1].lower())


def parse_cards(value, what='cards'):
    """Cards from text ('As Kd', 'AsKd', commas allowed) or a list of card strings -> list of ints (may repeat)."""
    if value is None:
        return []
    if type(value) is str:
        tokens = value.replace(',', ' ').split()
    elif type(value) is list:
        tokens = value
    else:
        raise ValueError(f'The {what} must be text like "As Kd Qh Jc"')
    out = []
    for t in tokens:
        if type(t) is str and len(t) > 2 and len(t) % 2 == 0:
            out.extend(card_of(t[i:i + 2]) for i in range(0, len(t), 2))
        else:
            out.append(card_of(t))
    return out


def _distinct(cards, what):
    seen = set()
    for c in cards:
        if c in seen:
            raise ValueError(f'The card {fasteval.card_name(c)} appears twice in the {what}')
        seen.add(c)
    return cards


def parse_board(board):
    cards = _distinct(parse_cards(board, 'board'), 'board')
    if len(cards) not in STREETS:
        raise ValueError(f'The board needs 0, 3, 4 or 5 cards (got {len(cards)})')
    return cards


def _weight(token):
    try:
        text = token.strip()
        w = float(text[:-1]) / 100 if text.endswith('%') else float(text)
    except ValueError:
        return None
    return w if w == w and w not in (float('inf'), float('-inf')) else None


def parse_hand_list(value, n, what='list', limit=MAX_LIST):
    """One hand per line (or a list of strings / [hand, weight] pairs / {'hand', 'weight'}) -> [(cards tuple, weight)]."""
    if type(value) is str:
        rows = [(i + 1, line.strip(), None) for i, line in enumerate(value.replace(';', '\n').splitlines()) if line.strip()]
    elif type(value) is list:
        rows = []
        for i, item in enumerate(value):
            if type(item) is dict:
                rows.append((i + 1, item.get('hand'), item.get('weight')))
            elif type(item) is list and len(item) == 2:
                rows.append((i + 1, item[0], item[1]))
            else:
                rows.append((i + 1, item, None))
    else:
        raise ValueError(f'The {what} must be one hand per line')
    out, seen = [], {}
    for line_no, hand, weight in rows:
        label = f'line {line_no}'
        if type(hand) is str:
            tokens = hand.replace(',', ' ').split()
            if weight is None and len(tokens) > 1:
                try:
                    parse_cards(tokens[-1])
                    tail_is_cards = True
                except ValueError:
                    tail_is_cards = False
                if not tail_is_cards:
                    w = _weight(tokens[-1])
                    if w is not None:
                        weight, tokens = w, tokens[:-1]
            hand = ' '.join(tokens)
        try:
            cards = parse_cards(hand, 'hand')
            _distinct(cards, 'hand')
            if len(cards) != n:
                raise ValueError(f'a hand has {n} cards here, not {len(cards)}')
            if weight is None:
                weight = 1.0
            elif type(weight) is str:
                weight = _weight(weight)
            if type(weight) is bool or not isinstance(weight, (int, float)) or weight is None or not 0 < weight <= 1000:
                raise ValueError('the weight must be a number above 0 (up to 1000), like 0.5 or 50%')
        except ValueError as exc:
            raise ValueError(f'In the {what}, {label}: {exc}') from None
        key = frozenset(cards)
        if key in seen:
            raise ValueError(f'In the {what}, {label}: the same hand as line {seen[key]}')
        seen[key] = line_no
        out.append((tuple(sorted(cards)), float(weight)))
    if len(out) > limit:
        raise ValueError(f'The {what} has {len(out)} hands; the limit is {limit}')
    return out


RANGE_MAX = 300000              # hands a seat given as a range text may have (it is always sampled when it is that large)


def _seats(players, n, game=None):
    if type(players) is not list or not MIN_PLAYERS <= len(players) <= MAX_PLAYERS:
        raise ValueError(f'Give {MIN_PLAYERS} to {MAX_PLAYERS} players')
    seats = []
    for i, p in enumerate(players):
        name = f'Player {i + 1}'
        if type(p) is not dict:
            raise ValueError(f'{name} must be a hand, a list of hands or a random hand')
        try:
            if p.get('random'):
                seats.append({'kind': 'random', 'cards': None, 'hands': None})
            elif p.get('range') not in (None, ''):
                if type(p['range']) is not str:
                    raise ValueError('the range must be text in the Omaha range language')
                try:
                    rng = omaharange.parse(p['range'], game or {4: 'plo', 5: 'plo5', 6: 'plo6'}[n])
                except omaharange.RangeError as exc:
                    raise ValueError(f'the range: {exc}') from None
                if rng.count == 0:
                    raise ValueError('the range has no hands')
                if rng.count > RANGE_MAX:
                    raise ValueError(f'the range has {rng.count:,} hands; a seat can take at most {RANGE_MAX:,} (narrow it)')
                hands = [(cards, float(w)) for cards, w in rng.expand()]
                seats.append({'kind': 'list', 'cards': None, 'hands': hands, 'range': rng.canonical})
            elif p.get('hands') not in (None, '', []):
                hands = parse_hand_list(p['hands'], n, 'list')
                if len(hands) == 1:
                    seats.append({'kind': 'exact', 'cards': hands[0][0], 'hands': None})
                else:
                    seats.append({'kind': 'list', 'cards': None, 'hands': hands})
            elif p.get('hand') not in (None, ''):
                cards = parse_cards(p['hand'], 'hand')
                _distinct(cards, 'hand')
                if len(cards) != n:
                    raise ValueError(f'a hand has {n} cards here, not {len(cards)}')
                seats.append({'kind': 'exact', 'cards': tuple(sorted(cards)), 'hands': None})
            else:
                raise ValueError('no hand given (type a hand, a list of hands or choose a random hand)')
        except ValueError as exc:
            raise ValueError(f'{name}: {exc}') from None
        seats[-1]['name'] = name
    return seats


# --------------------------------------------------------------------------- scoring
def _score(highs, lows, hilo):
    """Per seat (high part, low part) of the pot, and whether any low qualified."""
    n = len(highs)
    top = max(highs)
    hw = [i for i in range(n) if highs[i] == top]
    if hilo:
        qual = [l for l in lows if l is not None]
        if qual:
            best = min(qual)
            lw = [i for i in range(n) if lows[i] == best]
            hi = [0.0] * n
            lo = [0.0] * n
            for i in hw:
                hi[i] = 0.5 / len(hw)
            for i in lw:
                lo[i] = 0.5 / len(lw)
            return hi, lo, True
    hi = [0.0] * n
    for i in hw:
        hi[i] = 1.0 / len(hw)
    return hi, [0.0] * n, False


class _Tally:
    def __init__(self, seats):
        n = len(seats)
        self.w = 0.0
        self.eq = [0.0] * n
        self.eq2 = [0.0] * n
        self.win = [0.0] * n
        self.tie = [0.0] * n
        self.hi = [0.0] * n
        self.lo = [0.0] * n
        self.qual = 0.0
        self.count = 0

    def add(self, hi, lo, qualified, weight=1.0):
        self.w += weight
        self.count += 1
        if qualified:
            self.qual += weight
        for i, (h, l) in enumerate(zip(hi, lo)):
            s = h + l
            self.eq[i] += weight * s
            self.eq2[i] += weight * s * s
            self.hi[i] += weight * h
            self.lo[i] += weight * l
            if s > 0.999999:
                self.win[i] += weight
            elif s > 0:
                self.tie[i] += weight


def _mask(cards):
    m = 0
    for c in cards:
        m |= 1 << c
    return m


def _rank_seat(cards, full, triples, hilo):
    hi = omahaeval.high_rank(cards, full, triples)
    return hi, (omahaeval.low_rank(cards, full) if hilo else None)


# --------------------------------------------------------------------------- the main entry point
def equity(game, players, board=None, dead=None, seed=0, samples=None, time_limit=TIME_LIMIT, allow_exact=True):
    """Equity of 2-6 seats in `game` ('plo', 'plo5', 'plo6', 'plo8', 'bigo'). Returns a JSON-ready dict.

    players: list of {'hand': 'As Kd Qh Jc'} | {'hands': 'one hand per line, optional weight'} | {'random': True}
    board: 0, 3, 4 or 5 cards; dead: cards known to be out of play. seed makes a sampled run repeatable;
    samples sets the size of a sampled run (default 10000); time_limit caps a sampled run in seconds;
    allow_exact=False forces sampling (used by the tests to check the sampler against the exact count)."""
    started = perf_counter()
    if game not in omahaeval.GAMES:
        raise ValueError('Choose a game: PLO, 5-card PLO, 6-card PLO, PLO8 or Big O')
    n, hilo = omahaeval.GAMES[game]
    if type(seed) is not int or type(seed) is bool or not 0 <= seed < 2 ** 32:
        raise ValueError('The seed must be a whole number')
    if samples is None:
        samples = DEFAULT_SAMPLES
    if type(samples) is not int or type(samples) is bool or not 100 <= samples <= MAX_SAMPLES:
        raise ValueError(f'Samples must be a whole number from 100 to {MAX_SAMPLES}')
    if type(time_limit) not in (int, float) or not 0.5 <= time_limit <= 60:
        raise ValueError('The time limit must be from 0.5 to 60 seconds')
    board = parse_board(board)
    dead = _distinct(parse_cards(dead, 'dead cards'), 'dead cards')
    seats = _seats(players, n, game)
    bmask = _mask(board)
    if _mask(dead) & bmask:
        c = next(c for c in dead if bmask >> c & 1)
        raise ValueError(f'The card {fasteval.card_name(c)} is both a dead card and on the board')
    blocked = bmask | _mask(dead)
    # fixed hands first: they may not share a card with the board, the dead cards or each other
    used = blocked
    for s in seats:
        if s['kind'] == 'exact':
            for c in s['cards']:
                if used >> c & 1:
                    where = ('the board' if bmask >> c & 1 else 'the dead cards' if blocked >> c & 1
                             else 'another hand')
                    raise ValueError(f'{s["name"]}: the card {fasteval.card_name(c)} is already used by {where}')
                used |= 1 << c
    # list seats: drop hands that can never be dealt (they use a board, dead or fixed-hand card)
    for s in seats:
        if s['kind'] == 'list':
            kept = [(h, w) for h, w in s['hands'] if not _mask(h) & used]
            s['dropped'] = len(s['hands']) - len(kept)
            if not kept:
                raise ValueError(f'{s["name"]}: every hand in the list uses a card that is on the board, dead or '
                                 'in another fixed hand')
            s['hands'] = kept
    randoms = sum(s['kind'] == 'random' for s in seats)
    universe = [c for c in range(52) if not used >> c & 1]
    lists = [s for s in seats if s['kind'] == 'list']
    k = 5 - len(board)
    if len(universe) < k + randoms * n + sum(n for s in lists):
        raise ValueError('Not enough cards left in the deck for that many players')
    mode, joint = 'sampled', None
    if allow_exact and not randoms and len(board) >= 3:
        runouts = _comb(len(universe), k)
        distinct = sum(len(s['hands']) for s in lists) + sum(s['kind'] == 'exact' for s in seats)
        size = 1
        for s in lists:
            size *= len(s['hands'])
        if runouts * distinct <= EXACT_EVALS and runouts * size <= EXACT_JOINT:
            joint = _joint(lists)
            if not joint:
                raise ValueError('These lists of hands can never be dealt together: every choice shares a card')
            mode = 'exact'
    if mode == 'exact':
        tally, capped = _exact(seats, lists, joint, board, universe, hilo, started, time_limit), False
    else:
        tally, capped = _sample(seats, lists, board, universe, hilo, n, Random(seed), samples, started, time_limit)
    result = _report(game, n, hilo, seats, board, dead, tally, mode, capped, seed, started, universe)
    if mode == 'exact':
        result['runouts'] = _comb(len(universe), k)
        _extras(result, seats, board, universe, hilo)
    return result


def _comb(n, k):
    from math import comb
    return comb(n, k)


def _joint(lists):
    """Every choice of one hand per list seat with no card in common: [(ids, mask, weight)] (ids index each list)."""
    if not lists:
        return [((), 0, 1.0)]
    out = []
    masks = [[_mask(h) for h, _ in s['hands']] for s in lists]
    for ids in product(*[range(len(s['hands'])) for s in lists]):
        m, ok, w = 0, True, 1.0
        for si, i in enumerate(ids):
            hm = masks[si][i]
            if m & hm:
                ok = False
                break
            m |= hm
            w *= lists[si]['hands'][i][1]
        if ok:
            out.append((ids, m, w))
    return out


def _exact(seats, lists, joint, board, universe, hilo, started, time_limit):
    tally = _Tally(seats)
    k = 5 - len(board)
    list_seats = [i for i, s in enumerate(seats) if s['kind'] == 'list']
    hand_masks = [[_mask(h) for h, _ in s['hands']] for s in lists]
    for run in combinations(universe, k):
        full = board + list(run)
        rmask = _mask(run)
        triples = omahaeval.board_triples(full)
        base = [None] * len(seats)
        for i, s in enumerate(seats):
            if s['kind'] == 'exact':
                base[i] = _rank_seat(s['cards'], full, triples, hilo)
        cache = {}
        for ids, m, w in joint:
            if m & rmask:
                continue
            row = list(base)
            for si, i in enumerate(ids):
                got = cache.get((si, i))
                if got is None:
                    got = cache[(si, i)] = (_rank_seat(lists[si]['hands'][i][0], full, triples, hilo)
                                            if not hand_masks[si][i] & rmask else None)
                row[list_seats[si]] = got
            hi, lo, q = _score([r[0] for r in row], [r[1] for r in row], hilo)
            tally.add(hi, lo, q, w)
        if perf_counter() - started > time_limit * 2:
            raise ValueError('That exact count took too long. Add a card to the board or make the lists shorter.')
    return tally


def _sample(seats, lists, board, universe, hilo, n, rng, samples, started, time_limit):
    tally = _Tally(seats)
    list_cum = []
    for s in lists:
        cum, total = [], 0.0
        for _, w in s['hands']:
            total += w
            cum.append(total)
        list_cum.append((cum, total))
    list_idx = [i for i, s in enumerate(seats) if s['kind'] == 'list']
    random_idx = [i for i, s in enumerate(seats) if s['kind'] == 'random']
    k = 5 - len(board)
    capped = False
    rejected = 0
    for done in range(samples):
        if done % 32 == 31 and perf_counter() - started > time_limit:
            capped = True
            break
        # lists by rejection so that the joint chance of a deal is proportional to the product of the weights
        for _try in range(500):
            m, picks = 0, []
            ok = True
            for si, (cum, total) in enumerate(list_cum):
                j = bisect_left(cum, rng.random() * total)
                j = min(j, len(cum) - 1)
                hm = _mask(lists[si]['hands'][j][0])
                if m & hm:
                    ok = False
                    break
                m |= hm
                picks.append(j)
            if ok:
                break
            rejected += 1
        else:
            raise ValueError('These lists of hands almost always share a card, so they cannot be sampled fairly. '
                             'Make the lists less alike.')
        free = [c for c in universe if not m >> c & 1]
        deal = rng.sample(free, len(random_idx) * n + k)
        hands = [None] * len(seats)
        for i, s in enumerate(seats):
            if s['kind'] == 'exact':
                hands[i] = s['cards']
        for si, i in enumerate(list_idx):
            hands[i] = lists[si]['hands'][picks[si]][0]
        pos = 0
        for i in random_idx:
            hands[i] = tuple(deal[pos:pos + n])
            pos += n
        full = board + deal[pos:pos + k]
        triples = omahaeval.board_triples(full)
        row = [_rank_seat(h, full, triples, hilo) for h in hands]
        hi, lo, q = _score([r[0] for r in row], [r[1] for r in row], hilo)
        tally.add(hi, lo, q)
    return tally, capped


def _report(game, n, hilo, seats, board, dead, tally, mode, capped, seed, started, universe):
    total = tally.w or 1.0
    players = []
    for i, s in enumerate(seats):
        eq = tally.eq[i] / total
        entry = {'name': s['name'], 'kind': s['kind'], 'equity': round(eq, 6),
                 'win': round(tally.win[i] / total, 6), 'tie': round(tally.tie[i] / total, 6),
                 'hand': [fasteval.card_name(c) for c in sorted(s['cards'], reverse=True)] if s['kind'] == 'exact' else None,
                 'hands': len(s['hands']) if s['kind'] == 'list' else None,
                 'dropped': s.get('dropped', 0) if s['kind'] == 'list' else None, 'range': s.get('range')}
        if mode == 'sampled' and tally.count > 1:
            var = max(0.0, tally.eq2[i] / total - eq * eq) * tally.count / (tally.count - 1)
            entry['se'] = round(sqrt(var / tally.count), 6)
        else:
            entry['se'] = None
        if hilo:
            entry['hi'] = round(tally.hi[i] / total, 6)
            entry['lo'] = round(tally.lo[i] / total, 6)
        players.append(entry)
    out = {'game': game, 'game_name': GAME_NAMES[game], 'hilo': hilo, 'hole_cards': n,
           'board': [fasteval.card_name(c) for c in board], 'dead': [fasteval.card_name(c) for c in dead],
           'street': STREETS[len(board)], 'exact': mode == 'exact', 'capped': capped, 'seed': seed,
           'players': players, 'note': NOTE}
    out['runouts'] = None
    out['samples'] = None if mode == 'exact' else tally.count
    if hilo:
        out['low_qualifies'] = round(tally.qual / total, 6)
    out['seconds'] = round(perf_counter() - started, 3)
    return out


def _extras(result, seats, board, universe, hilo):
    """Made hand now and (exact hands only, flop or turn) the next cards that give each seat the best high hand."""
    n = len(seats)
    exact_all = all(s['kind'] == 'exact' for s in seats)
    if len(board) >= 3:
        triples = omahaeval.board_triples(board)
        for entry, s in zip(result['players'], seats):
            if s['kind'] != 'exact':
                continue
            high = omahaeval.high_rank(s['cards'], board, triples)
            now = {'high': omahaeval.category(high)}
            if hilo:
                low = omahaeval.low_rank(s['cards'], board)
                now['low'] = omahaeval.describe_low(low) if low is not None else None
            entry['now'] = now
    if exact_all and len(board) in (3, 4):
        outs = [[] for _ in range(n)]
        ties = [[] for _ in range(n)]
        for c in universe:
            full = board + [c]
            triples = omahaeval.board_triples(full)
            highs = [omahaeval.high_rank(s['cards'], full, triples) for s in seats]
            top = max(highs)
            winners = [i for i in range(n) if highs[i] == top]
            for i in winners:
                (outs if len(winners) == 1 else ties)[i].append(fasteval.card_name(c))
        for entry, o, t in zip(result['players'], outs, ties):
            entry['outs'] = o
            entry['tie_outs'] = t
        result['outs_note'] = ('Outs are the next cards after which this hand has the best high hand outright '
                               '(ties listed separately). Counted exactly; high hand only.')
