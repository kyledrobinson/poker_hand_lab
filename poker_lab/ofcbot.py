"""The practice opponent of Open-Face Chinese Pineapple (docs/OFC_SPEC.md; at a table of three, two of them). A simple method, not a strong player: it is never solved, never GTO and never claimed optimal.

THE METHOD, in the words the rules page uses:
  * Normal rounds. List every legal placement of the cards in hand (for a draw: which card to discard, and where the other two go). Drop a placement when the rows as
    placed can no longer be valid, if any placement is left. For the first five cards, where there are over two hundred placements, keep the twelve best by a plain score
    (pairs, suits, order of the rows). Then, for each placement left, deal the cards nobody can see out at random N times (seeded, the same N deals for every placement), finish
    both hands with a fixed greedy rule (the next card goes where it makes a pair, then where it keeps a flush going, then to the row its rank suits; of three cards the one
    that helps least is thrown away), score the two finished hands with the real scoring (a foul loses, royalties count) and average. The placement with the best average is played.
  * Fantasyland setting. Every way of setting 13 of the 14 to 17 cards into 3, 5 and 5 is searched (branch and bound, exact): most royalty points among valid hands,
    then one that stays in Fantasyland, then the stronger bottom row. If the opponent is in Fantasyland its rows are face down, so the bot scores against the same quick
    arrangement of 14 random cards that a hurried player would make.
  * It does not look at the human's discards (it cannot) and it does not learn. The same seed gives the same moves.
"""
from itertools import combinations
import random
import time

from . import fasteval, ofc
from .ofc import ROWS, SIZE

BUDGET = 1000                # rollouts per decision at most (two players)
BUDGET_THREE = 800           # the same at a table of three: each rollout plays out three hands and scores two pairings, so fewer keep a decision under half a second on two cores (measured at about a quarter of a second at 1000 on a busy machine)
KEEP_INITIAL = 12             # placements of the first five cards that get rollouts
MIN_SAMPLES = 6
FL_SAMPLES = 10               # random Fantasyland hands the bot scores against when the other player is in it
ORDER = ('top', 'middle', 'bottom')


class Bot:
    def __init__(self, seed=0, budget=None, min_samples=MIN_SAMPLES):
        self.seed = seed
        self.budget = budget                             # None: the default of the table (BUDGET for two players, BUDGET_THREE for three)
        self.min_samples = min_samples
        self.last = {}                                   # what the last decision did: rollouts, candidates, seconds (for tests and for me to measure)

    # ------------------------------------------------------------------ the decision
    def decide(self, hand, p):
        """(placements, discard) for player p, whose turn it is in `hand`."""
        started = time.perf_counter()
        kind = hand.kind
        pending = list(hand.pending)
        if kind == 'fantasyland':
            solved = ofc.solve_fantasyland(ofc.ints(pending))
            placements = [[ofc.to_text(c), r] for r in ROWS for c in solved['rows'][r]]
            self.last = {'kind': kind, 'rollouts': 0, 'candidates': 1, 'seconds': time.perf_counter() - started, 'nodes': solved['nodes']}
            return placements, None
        rng = random.Random(f'phl-ofcbot|{self.seed}|{hand.seed}|{hand.number}|{hand.cursor}')
        budget = self.budget if self.budget is not None else BUDGET if hand.players == 2 else BUDGET_THREE
        mine = [list(hand.rows[p][r]) for r in ORDER]
        others = hand.others(p)                          # every other player's face-up rows are looked at: one opponent, or two
        hidden = {q: bool(hand.fl[q]) and not hand.terminal for q in others}
        theirs = {q: [[] for _ in ORDER] if hidden[q] else [list(hand.rows[q][r]) for r in ORDER] for q in others}      # a face-down Fantasyland set is not looked at
        unseen = hand.unseen_for(p)
        candidates = self.candidates(mine, [ofc.to_int(c) for c in pending], kind)
        doomed_free = []
        cache = {}
        pool = unseen
        for cand in candidates:
            rows = {r: cand['rows'][i] for i, r in enumerate(ORDER)}
            if not ofc.cannot_be_valid(rows, pool, cache):
                doomed_free.append(cand)
        if doomed_free:
            candidates = doomed_free
        if kind == 'initial' and len(candidates) > KEEP_INITIAL:
            candidates.sort(key=lambda c: static_score(c['rows']), reverse=True)
            candidates = candidates[:KEEP_INITIAL]
        steps = [(q, k) for q, k, _ in hand.plan[hand.cursor + 1:]]
        n = max(self.min_samples, budget // max(1, len(candidates)))
        if len(candidates) == 1:
            chosen = candidates[0]
            rollouts = 0
        else:
            deals = []
            for _ in range(n):
                cards = list(unseen)
                rng.shuffle(cards)
                deals.append(cards)
            samples = {q: self._fl_samples(rng, unseen) for q in others if hidden[q]}
            best, chosen, rollouts = None, None, 0
            for cand in candidates:
                total = 0
                for i, cards in enumerate(deals):
                    total += rollout(cand['rows'], theirs, steps, cards, p, {q: got[i % len(got)] for q, got in samples.items()})
                    rollouts += 1
                mean = total / n
                if best is None or mean > best:
                    best, chosen = mean, cand
        placements = [[ofc.to_text(c), ORDER[row]] for c, row in chosen['put']]
        discard = ofc.to_text(chosen['discard']) if chosen['discard'] is not None else None
        self.last = {'kind': kind, 'rollouts': rollouts, 'candidates': len(candidates), 'seconds': time.perf_counter() - started, 'budget': budget, 'players': hand.players}
        return placements, discard

    # ------------------------------------------------------------------ the legal placements
    @staticmethod
    def candidates(mine, pending, kind):
        """Every legal way to play `pending` (card ints) on `mine` (three lists in the order top, middle, bottom).
        Each is {'rows': the three lists after, 'put': [(card, row index)], 'discard': card or None}."""
        room = [SIZE[r] - len(mine[i]) for i, r in enumerate(ORDER)]
        out = []

        def spread(cards, discard):
            def go(i, used, put):
                if i == len(cards):
                    rows = [list(x) for x in mine]
                    for c, row in put:
                        rows[row].append(c)
                    out.append({'rows': rows, 'put': list(put), 'discard': discard})
                    return
                for row in range(3):
                    if used[row] < room[row]:
                        used[row] += 1
                        put.append((cards[i], row))
                        go(i + 1, used, put)
                        put.pop()
                        used[row] -= 1
            go(0, [0, 0, 0], [])
        if kind == 'initial':
            spread(pending, None)
        else:
            for j, thrown in enumerate(pending):
                spread([c for k, c in enumerate(pending) if k != j], thrown)
        return out

    # ------------------------------------------------------------------ the opponent in Fantasyland
    @staticmethod
    def _fl_samples(rng, unseen):
        """A few random 14-card hands arranged the quick way: best bottom, then best middle of what is left, then the best top."""
        out = []
        for _ in range(FL_SAMPLES):
            cards = rng.sample(unseen, 14)
            rows = {}
            pool = list(cards)
            for row in ('bottom', 'middle'):
                best = max(combinations(pool, 5), key=lambda cs: fasteval.rank_hand(cs))
                rows[row] = list(best)
                pool = [c for c in pool if c not in best]
            best = max(combinations(pool, 3), key=lambda cs: ofc.top_value(cs))
            rows['top'] = list(best)
            out.append([rows['top'], rows['middle'], rows['bottom']])
        return out


# ---------------------------------------------------------------------- the plain score used to keep twelve of the first-five placements
def static_score(rows):
    """Pairs, suits, order of the rows: nothing more."""
    total = 0.0
    strength = []
    for i, row in enumerate(rows):
        ranks = [c >> 2 for c in row]
        suits = [c & 3 for c in row]
        s = 0.0
        counts = {}
        for r in ranks:
            counts[r] = counts.get(r, 0) + 1
        for r, c in counts.items():
            if c == 2:
                s += 20 + r * (3 if i == 0 else 1.5)
            elif c == 3:
                s += 55 + r * 2
            elif c == 4:
                s += 120
        s += sum(ranks) * (0.5 if i == 0 else 0.8)
        if i > 0:
            for suit in set(suits):
                k = suits.count(suit)
                if k >= 2:
                    s += 5 * (k - 1) * (1.6 if k == len(row) else 1)
            sr = sorted(set(ranks))
            for a, b in zip(sr, sr[1:]):
                if b - a == 1:
                    s += 2.5
        if i == 0 and len(row) == 3 and not any(c >= 2 for c in counts.values()):
            s -= 2
        strength.append(s)
        total += s
    # an order the hand can still finish: top weaker than middle weaker than bottom (as estimated), and every row is not left empty
    t, m, b = strength
    if t > m + 12:
        total -= (t - m) * 0.8
    if m > b + 12:
        total -= (m - b) * 0.8
    for i in (0, 1, 2):
        if not rows[i]:
            total -= 3
    return total


# ---------------------------------------------------------------------- the fixed greedy rule
def _row_for(rows, c):
    """The row (0 top, 1 middle, 2 bottom) the next card goes to under the greedy rule, among rows with room; None when there is none."""
    r = c >> 2
    s = c & 3
    best_row, best = None, -1e9
    for i in (2, 1, 0):
        row = rows[i]
        size = 3 if i == 0 else 5
        if len(row) >= size:
            continue
        v = -abs(r - (2, 6, 10)[i]) * 0.9
        pair = 0
        for x in row:
            if x >> 2 == r:
                pair += 1
        if pair:
            if i == 0 and r < 9:
                v += 6                            # a low pair on top is worth little and is a risk
            else:
                v += 14 + 10 * pair
        if i and len(row) >= 2:
            k = 0
            for x in row:
                if x & 3 == s:
                    k += 1
            if k == len(row):
                v += 9
        if i == 0:
            v -= 3                                 # the top row fills last
        v -= 1.5 * len(row)
        if v > best:
            best, best_row = v, i
    return best_row


def _keep_value(rows, c):
    r, s = c >> 2, c & 3
    v = r * 0.6
    for row in rows:
        for x in row:
            if x >> 2 == r:
                v += 14
        if len(row) >= 2:
            k = 0
            for x in row:
                if x & 3 == s:
                    k += 1
            if k == len(row):
                v += 6
    return v


def _greedy(rows, cards, kind):
    """Play `cards` on `rows` (three lists, changed in place) by the fixed rule."""
    if kind == 'draw':
        drop = min(range(3), key=lambda j: _keep_value(rows, cards[j]))
        cards = [c for j, c in enumerate(cards) if j != drop]
    for c in sorted(cards, reverse=True):
        row = _row_for(rows, c)
        if row is None:                          # cannot happen with the 13 places the draws exactly fill
            for i in (2, 1, 0):
                if len(rows[i]) < (3 if i == 0 else 5):
                    row = i
                    break
        rows[row].append(c)


def rollout(mine, theirs, steps, deal, me, opp_fl):
    """One finished game from here, scored for `me`: the remaining steps are played by the greedy rule with cards from `deal` (a shuffled list of the unseen cards).
    `theirs` maps each other player's seat to the rows of theirs the bot can see; `opp_fl` maps a seat in face-down Fantasyland to a ready-made hand for it (any other seat: not
    there). At a table of three the points are the sum over the two pairings `me` is in, which is how the table scores them."""
    a = [list(x) for x in mine]
    b = {q: [list(x) for x in opp_fl[q]] if opp_fl.get(q) is not None else [list(x) for x in rows] for q, rows in theirs.items()}
    at = 0
    for q, kind in steps:
        n = 5 if kind == 'initial' else 3
        if kind == 'fantasyland':
            continue
        cards = deal[at:at + n]
        at += n
        _greedy(a if q == me else b[q], cards, kind)
    return sum(_points(a, rows) for rows in b.values())


def _points(a, b):
    """Points for hand `a` against `b`, both lists of three rows (top, middle, bottom): the real scoring."""
    ta, ma, ba = ofc.top_value(a[0]) if len(a[0]) == 3 else -1, ofc.five_value(a[1]) if len(a[1]) == 5 else -1, ofc.five_value(a[2]) if len(a[2]) == 5 else -1
    tb, mb, bb = ofc.top_value(b[0]) if len(b[0]) == 3 else -1, ofc.five_value(b[1]) if len(b[1]) == 5 else -1, ofc.five_value(b[2]) if len(b[2]) == 5 else -1
    ok_a = 0 <= ta <= ma <= ba
    ok_b = 0 <= tb <= mb <= bb
    ra = ofc.royalty('top', ta) + ofc.royalty('middle', ma) + ofc.royalty('bottom', ba) if ok_a else 0
    rb = ofc.royalty('top', tb) + ofc.royalty('middle', mb) + ofc.royalty('bottom', bb) if ok_b else 0
    if ok_a and ok_b:
        r1, r2, r3 = (ta > tb) - (ta < tb), (ma > mb) - (ma < mb), (ba > bb) - (ba < bb)
        line = r1 + r2 + r3
        if r1 == r2 == r3 == 1:
            line += ofc.SCOOP_BONUS
        elif r1 == r2 == r3 == -1:
            line -= ofc.SCOOP_BONUS
    elif ok_a:
        line = 3 + ofc.SCOOP_BONUS
    elif ok_b:
        line = -3 - ofc.SCOOP_BONUS
    else:
        line = 0
    return line + ra - rb
