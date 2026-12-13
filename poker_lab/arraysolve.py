"""Batched vector CFR+ on arrays (NumPy, or CuPy on a graphics card): river, turn and flop subgames of heads-up Hold'em.

This is the same algorithm as river.py, turn.py and flop.py (same betting trees and node ids, same chance weighting,
CFR+ with alternating updates and linear averaging, exact best response), written so that all runouts of a chance node
are processed in one array operation instead of a Python loop:

* State is dense: regrets and strategy sums of a decision node are one array [action, element, hand]. An "element"
  is one chance outcome (a river card; a (turn card, river card) pair on the flop), so a whole street's runouts are
  the element axis. Hands that hold a card of the runout are masked (zero reach, zero value).
* Showdown terminals: the hand ranks of every runout are computed once on the CPU (fasteval) and sorted. Each
  evaluation is then the same sorted sweep the reference uses, written as prefix sums over the sorted order with the
  card-removal correction taken from per-card prefix sums gathered per hand.
* Chance nodes: values of the runout elements are gathered back to the hands of the node above (each river card is read
  through its suit-isomorphism twin) and summed, weighted 1/44 (river) or 1/45 (turn), exactly as turn.py / flop.py.

Everything that touches the array library is a call on `xp` that exists in both NumPy and CuPy (`arraybackend.
SHARED_API`; tests/test_arraysolve.py fails if this file calls anything else on `xp`). Host-side set-up (ranks,
sorting, plans) uses NumPy as `np` and the project's own pure-Python helpers; the device sees only finished arrays.
Transfers are explicit: `be.to_device` once at set-up, `be.asnumpy` when a number is needed on the host.

The GPU path is untested on a GPU until `python -m poker_lab.gpucheck` passes on the machine that will use it.

Rows exported to / imported from the pure-Python engines use their state layout exactly (see `solveengine`), so a
float64 state can be continued on either engine.
"""
from array import array
from math import isfinite
from time import perf_counter

from . import arraybackend, fasteval, river, turn

UNSEEN_TURN, UNSEEN_FLOP = turn.UNSEEN, 45            # runout counts: river after a turn board, turn card after a flop
MEMORY_MARGIN = 0.15                                   # share of free device memory never planned for


class ArraySolveError(ValueError):
    """The solve cannot be done on the array engine as asked; the message says what to shrink or change."""


class OutOfMemoryPlan(ArraySolveError):
    pass


def _np():
    np = arraybackend.numpy()
    if np is None:
        raise arraybackend.BackendUnavailable('NumPy is not installed')
    return np


def python_sum_is_compensated():
    """CPython 3.12+ adds floats in `sum()` with Neumaier compensation. The pure-Python engines use `sum()` for strategy
    totals, node values and reach totals, so a bit-for-bit match of ties needs the same arithmetic (see `psum`)."""
    return sum([0.1] * 10) == 1.0


def psum(xp, terms):
    """sum() of a list of equally shaped arrays with CPython's own float algorithm (start 0, first term added plainly,
    then Neumaier-compensated additions, compensation added at the end). Used only in exact (float64) mode."""
    f = terms[0]
    c = None
    for x in terms[1:]:
        t = f + x
        e = xp.where(xp.absolute(f) >= xp.absolute(x), (f - t) + x, (x - t) + f)
        c = e if c is None else c + e
        f = t
    return f if c is None else f + c


def bytes_of(shape, itemsize):
    n = 1
    for s in shape:
        n *= s
    return n * itemsize


# --------------------------------------------------------------------------- static hand arrays
class Hands:
    """The two full hand lists of a game as arrays: card indices, identical-combo links, card incidence."""

    def __init__(self, be, hands):
        np = be.np
        self.be = be
        self.exact = be.dtype_name == 'float64' and python_sum_is_compensated()
        self.n = [len(h) for h in hands]
        self.ca_np = [np.array([h[0] for h in hs], dtype=np.int64) for hs in hands]
        self.cb_np = [np.array([h[1] for h in hs], dtype=np.int64) for hs in hands]
        self.w = [[float(h[2]) for h in hs] for hs in hands]
        position = [{(h[0], h[1]): i for i, h in enumerate(hs)} for hs in hands]
        self.same_np, self.has_np, self.inc_np = [], [], []
        for p in (0, 1):
            q = 1 - p
            same = [position[q].get((h[0], h[1]), -1) for h in hands[p]]
            self.has_np.append(np.array([1.0 if s >= 0 else 0.0 for s in same]))
            self.same_np.append(np.array([max(s, 0) for s in same], dtype=np.int64))
            inc = np.zeros((self.n[p], 52))
            inc[np.arange(self.n[p]), self.ca_np[p]] = 1.0
            inc[np.arange(self.n[p]), self.cb_np[p]] = 1.0
            self.inc_np.append(inc)
        d = be.to_device
        self.ca = [d(a) for a in self.ca_np]
        self.cb = [d(a) for a in self.cb_np]
        self.same = [d(a) for a in self.same_np]
        self.has = [d(a) for a in self.has_np]
        self.inc = [d(a) for a in self.inc_np]
        self.base_bytes = sum(a.nbytes for a in self.inc_np) // 8 * be.itemsize

    def compat(self, p, rq):
        """For each hand of p, the total reach of the opponent hands that share no card with it, summed in the same
        order as turn.Ctx.compat (index order, one running sum for the total and one per card), so that ties between
        actions come out the same way as in the pure-Python engine. rq: opponent reach [N, H_q], already zero for hands
        blocked by the element's cards. (On NumPy the sum over axis 1 of a 3-D array adds slice by slice, in order;
        tests/test_arraysolve.py checks that against a plain Python running sum.)"""
        xp, q = self.be.xp, 1 - p
        if self.exact:
            total = psum(xp, [rq[:, j:j + 1] for j in range(rq.shape[1])])
        else:
            total = xp.cumsum(rq, axis=1)[:, -1:]
        rc = xp.sum(rq[:, :, None] * self.inc[q][None, :, :], axis=1)
        return ((total - rc[:, self.ca[p]]) - rc[:, self.cb[p]]) + rq[:, self.same[p]] * self.has[p]


# --------------------------------------------------------------------------- chance maps and layers
class ChanceMap:
    """How the values of lower elements are read back by the elements above. For each upper element u there is a list of
    representative runouts r (the lower element `elem[u, r]`); each stands for one or more twin cards m (suit
    relabellings of it), and twin m reads hand i of the upper level from hand `src[p][m][u, r, i]` of the lower element,
    valid where `mask[p][m][u, r, i]` is 1 (the twin card can come, and hand i survives the upper board and does not
    hold it). Sums run in the order of turn.py: twins of one representative first, then the representatives."""

    def __init__(self, be, elem, src, mask):
        d = be.to_device
        self.elem = d(elem)[:, :, None]
        self.src = [[d(a) for a in per_p] for per_p in src]
        self.mask = [[d(a) for a in per_p] for per_p in mask]
        self.nbytes = elem.nbytes + sum(a.nbytes for per_p in src for a in per_p) + \
            sum(a.size for per_p in mask for a in per_p) * be.itemsize

    def gather(self, xp, v, p, scale):
        acc = None
        for src, mask in zip(self.src[p], self.mask[p]):
            g = v[self.elem, src] * mask
            acc = g if acc is None else acc + g
        return xp.sum(acc, axis=1) * scale


def chance_map(be, hands, per_upper, n_upper):
    """per_upper[u] = list over representatives of (lower element, [(card, sigma0, sigma1, alive0, alive1)...] twins):
    sigma[p][i] is the lower-world hand index of hand i of the upper element (full hand lists); alive[p][i] is 1 where
    the upper element holds hand i and the twin card is not in it."""
    np = be.np
    R = max(1, max((len(x) for x in per_upper), default=1))
    M = max(1, max((len(m) for x in per_upper for _, m in x), default=1))
    elem = np.zeros((n_upper, R), dtype=np.int64)
    src = [[np.zeros((n_upper, R, hands.n[p]), dtype=np.int64) for _ in range(M)] for p in (0, 1)]
    mask = [[np.zeros((n_upper, R, hands.n[p])) for _ in range(M)] for p in (0, 1)]
    for u, reps in enumerate(per_upper):
        for r, (lower, members) in enumerate(reps):
            elem[u, r] = lower
            for m, (sig, alive) in enumerate(members):
                for p in (0, 1):
                    src[p][m][u, r] = sig[p]
                    mask[p][m][u, r] = alive[p]
    return ChanceMap(be, elem, src, mask)


class Layer:
    """The elements of one chance level: which hands are alive in each, and (river level) their ranks."""

    def __init__(self, be, hands, valid, boards=None, chunk=None, store=True):
        np = be.np
        self.be, self.hands = be, hands
        self.n = valid[0].shape[0]
        self.valid_np = valid
        self.valid = [be.to_device(v) for v in valid]
        self.ranks = None
        self.nbytes = sum(v.nbytes for v in valid) // 8 * be.itemsize
        if boards is not None:
            self.ranks = RankData(be, hands, boards, valid, chunk, store)
            self.nbytes += self.ranks.nbytes


class RankData:
    """Per element: ranks and sort orders of both players' hands, precomputed on the CPU, and the sweep that turns an
    opponent reach vector into showdown values for every hand (prefix sums over the sorted order)."""

    def __init__(self, be, hands, boards, valid, chunk, store):
        np, xp = be.np, be.xp
        self.be, self.hands = be, hands
        N = len(boards)
        self.N = N
        self.chunk = chunk if chunk and chunk < N else N
        self.store = store
        ranks = [np.full((N, hands.n[p]), -1, dtype=np.int64) for p in (0, 1)]
        cache = {}
        for e, board in enumerate(boards):
            key = frozenset(board)
            rows = cache.get(key)
            if rows is None:
                rows = []
                for p in (0, 1):
                    row = np.full(hands.n[p], -1, dtype=np.int64)
                    for i in range(hands.n[p]):
                        a, b = int(hands.ca_np[p][i]), int(hands.cb_np[p][i])
                        if a not in key and b not in key:
                            row[i] = fasteval.rank_hand(list(board) + [a, b])
                    rows.append(row)
                cache[key] = rows
            for p in (0, 1):
                ranks[p][e] = rows[p]
        for p in (0, 1):                                     # a hand is alive exactly when it could be ranked
            valid_here = (ranks[p] >= 0)
            if not np.array_equal(valid_here, valid[p] > 0):
                raise ArraySolveError('Internal error: a hand is ranked on a board it is blocked by')
        BIG = 1 << 25
        rowoff = (np.arange(N, dtype=np.int64) * BIG)[:, None]
        self.p = []
        self.nbytes = 0
        d = be.to_device
        for p in (0, 1):
            q = 1 - p
            Hq, Hp = hands.n[q], hands.n[p]
            order = np.argsort(ranks[q], axis=1, kind='stable')
            sorted_r = np.take_along_axis(ranks[q], order, axis=1)
            flat = (sorted_r + rowoff).ravel()
            qkey = ranks[p] + rowoff
            base = (np.arange(N, dtype=np.int64) * Hq)[:, None]
            lo = np.searchsorted(flat, qkey.ravel(), side='left').reshape(N, Hp) - base
            hi = np.searchsorted(flat, qkey.ravel(), side='right').reshape(N, Hp) - base
            ca, cb = hands.ca_np[p][None, :], hands.cb_np[p][None, :]
            ent = {'order': d(order)}
            for tag, pos in (('B', lo), ('A', hi)):
                ent['pos' + tag] = d(np.maximum(pos - 1, 0))
                ent['m' + tag] = d((pos > 0).astype(np.float64))
                ent['ia' + tag] = d(np.maximum(pos - 1, 0) * 52 + ca)
                ent['ib' + tag] = d(np.maximum(pos - 1, 0) * 52 + cb)
            sa = hands.ca_np[q][order]
            sb = hands.cb_np[q][order]
            if store:
                oh = np.zeros((N, Hq, 52))
                rows_ix = np.arange(N)[:, None]
                cols_ix = np.arange(Hq)[None, :]
                oh[rows_ix, cols_ix, sa] = 1.0
                oh[rows_ix, cols_ix, sb] = 1.0
                ent['oh'] = d(oh)
                self.nbytes += oh.size * be.itemsize
            else:
                ent['sa'], ent['sb'] = d(sa), d(sb)
                self.nbytes += 2 * sa.nbytes
            self.nbytes += sum(order.nbytes for _ in (0,)) + 4 * Hp * N * 8 + 4 * Hp * N * be.itemsize // 2
            self.p.append(ent)
        self.ar52 = xp.arange(52) if not store else None

    def _oh(self, p, s, e):
        ent = self.p[p]
        if self.store:
            return ent['oh'][s:e]
        xp = self.be.xp
        a = (ent['sa'][s:e][:, :, None] == self.ar52).astype(self.be.dtype)
        b = (ent['sb'][s:e][:, :, None] == self.ar52).astype(self.be.dtype)
        return a + b

    def showdown(self, p, rq, c, pot, index_compat=False):
        """Value of a showdown for every hand of p (before masking blocked hands): chips collected minus the c chips each
        put in beyond `pot`, against the opponent reach rq [N, H_q]. The same arithmetic, in the same order, as
        turn.Ctx.showdown."""
        xp, hands = self.be.xp, self.hands
        ent = self.p[p]
        q = 1 - p
        Hq = hands.n[q]
        scale = pot + 2 * c
        parts = []
        for s in range(0, self.N, self.chunk):
            e = min(self.N, s + self.chunk)
            r = rq[s:e]
            rs = xp.take_along_axis(r, ent['order'][s:e], axis=1)
            cs = xp.cumsum(rs, axis=1)
            cum = xp.cumsum(rs[:, :, None] * self._oh(p, s, e), axis=1).reshape(e - s, Hq * 52)
            lowB = xp.take_along_axis(cs, ent['posB'][s:e], axis=1) * ent['mB'][s:e]
            lowA = xp.take_along_axis(cs, ent['posA'][s:e], axis=1) * ent['mA'][s:e]
            b_a = xp.take_along_axis(cum, ent['iaB'][s:e], axis=1) * ent['mB'][s:e]
            b_b = xp.take_along_axis(cum, ent['ibB'][s:e], axis=1) * ent['mB'][s:e]
            a_a = xp.take_along_axis(cum, ent['iaA'][s:e], axis=1) * ent['mA'][s:e]
            a_b = xp.take_along_axis(cum, ent['ibA'][s:e], axis=1) * ent['mA'][s:e]
            rsame = r[:, hands.same[p]] * hands.has[p]
            before = (lowB - b_a) - b_b
            share = 0.5 * ((((before + lowA) - a_a) - a_b) + rsame)
            last = cum[:, (Hq - 1) * 52:]
            if index_compat:                                  # river.py sums the compatible reach in index order
                compat = hands.compat(p, r)
            else:
                compat = ((cs[:, Hq - 1:] - last[:, hands.ca[p]]) - last[:, hands.cb[p]]) + rsame
            parts.append(share * scale - c * compat)
        return parts[0] if len(parts) == 1 else xp.concatenate(parts, axis=0)


# --------------------------------------------------------------------------- trees on layers
QMAX = 65535.0                                         # compact storage: 16-bit unsigned integers (regrets and strategy sums are never negative)


def quantise(be, x):
    """(codes uint16 [k, N, H], scale [k, N, 1]) for a non-negative array: one scale per row of H hands, the row's largest value
    mapping to 65535, rounded to nearest. Uses ndarray.max / .astype and xp.where only."""
    xp = be.xp
    scale = (x.max(axis=2, keepdims=True) / QMAX).astype(be.dtype)
    safe = xp.where(scale > 0.0, scale, xp.ones(scale.shape, dtype=be.dtype))
    codes = (x / safe + 0.5).astype('uint16')
    return codes, scale


def dequantise(be, packed):
    codes, scale = packed
    return codes.astype(be.dtype) * scale


class TreeRun:
    """One betting tree played on one layer: the regrets and strategy sums of its decision nodes."""

    def __init__(self, tree, layer, pot, kids, name):
        self.tree, self.layer, self.pot, self.kids, self.name = tree, layer, pot, kids, name
        self.regret, self.ssum = {}, {}

    def values_count(self, hands_n):
        return sum(len(nd.actions) * hands_n[nd.player] for nd in self.tree.decisions) * 2 * self.layer.n

    def allocate(self, be, hands):
        xp = be.xp
        for node in self.tree.decisions:
            shape = (len(node.actions), self.layer.n, hands.n[node.player])
            if be.compact:
                for table in (self.regret, self.ssum):
                    table[node.id] = (xp.zeros(shape, dtype='uint16'), xp.zeros(shape[:2] + (1,), dtype=be.dtype))
                continue
            self.regret[node.id] = xp.zeros(shape, dtype=be.dtype)
            self.ssum[node.id] = xp.zeros(shape, dtype=be.dtype)

    # a node's regrets or strategy sums as a dense array to compute with, and back. Without compact storage `load` is the stored array
    # itself (so in-place updates are the update) and `save` does nothing: nothing changes for the exact engines.
    def load(self, be, kind, nid):
        stored = getattr(self, kind)[nid]
        return dequantise(be, stored) if be.compact else stored

    def save(self, be, kind, nid, dense):
        if be.compact:
            getattr(self, kind)[nid] = quantise(be, dense)

    def state_bytes(self, be, hands_n):
        total = 0
        for nd in self.tree.decisions:
            rows = len(nd.actions) * self.layer.n
            total += 2 * (rows * hands_n[nd.player] * (2 if be.compact else be.itemsize) + (rows * be.itemsize if be.compact else 0))
        return total


class Kid:
    """What a showdown terminal of an upper tree stands for: a lower tree on the next level (`run`), or a plain showdown
    over every runout (`run` None). `up[e]` is the upper element lower element e belongs to; `post` lists the
    (ChanceMap, scale) steps that read the lower values back up (one step per chance node crossed)."""

    def __init__(self, layer, up, run, c0, pot, post, subtract):
        self.layer, self.up, self.run, self.c0, self.pot, self.post, self.subtract = layer, up, run, c0, pot, post, subtract


# --------------------------------------------------------------------------- the walks
class Core:
    """Passes shared by the river, turn and flop solvers. Subclasses build `self.root` (a TreeRun) and the chance maps."""

    be = None
    hands = None
    index_compat = False             # river.py's showdown sums the compatible reach in index order (turn.py: sorted order)
    locks = None                     # node id of the root tree -> (mask [1, H] bool, keep [1, H], probs [k] of [1, H]); see set_locks

    def set_locks(self, compiled):
        """Fix some (node, hand) strategies of the FIRST street's tree (locks.py form: {node id: (hand indices, probs[action][position])}).
        Locked entries use their probabilities as the current and the average strategy, and their regrets stay 0."""
        be = self.be
        np = be.np
        self.locks = {}
        for nid, (idx, probs) in (compiled or {}).items():
            node = self.root.tree.decisions[nid]
            h = self.hands.n[node.player]
            mask = np.zeros((1, h), dtype=bool)
            mask[0, list(idx)] = True
            keep = (~mask).astype(np.float64)
            rows = []
            for row in probs:
                full = np.zeros((1, h))
                full[0, list(idx)] = row
                rows.append(be.to_device(full.astype(be.np.float64 if be.dtype_name == 'float64' else be.np.float32)))
            self.locks[nid] = (be.to_device(mask), be.to_device(keep.astype(be.np.float64 if be.dtype_name == 'float64' else be.np.float32)), rows)

    def _locked(self, run, nid):
        return self.locks.get(nid) if (self.locks and run is self.root) else None

    def _fix(self, sigma, lock):
        """sigma (list of [N, H]) with the locked hands' probabilities written in."""
        xp = self.be.xp
        mask, _, rows = lock
        return [xp.where(mask, rows[a], sigma[a]) for a in range(len(sigma))]

    def add_up(self, terms):
        """sum() of the action terms: CPython's compensated sum in exact mode, a plain running sum otherwise."""
        if self.hands.exact:
            return psum(self.be.xp, terms)
        out = terms[0]
        for x in terms[1:]:
            out = out + x
        return out

    # -- strategies from regrets or strategy sums: rows [k, N, H] -> list of k arrays [N, H]
    def match(self, rows):
        k = rows.shape[0]
        tot = self.add_up([rows[a] for a in range(k)])
        posf = (tot > 0.0).astype(self.be.dtype)
        gap = 1.0 - posf
        safe = tot + gap
        fill = gap * (1.0 / k)
        return [rows[a] / safe + fill for a in range(k)]

    # -- values at the end of a branch
    def terminal(self, run, node, p, opp, own, mode, weight):
        xp = self.be.xp
        layer = run.layer
        if node.kind == 'show':
            if run.kids is None:
                v = layer.ranks.showdown(p, opp, node.c[0], run.pot, self.index_compat)
            else:
                v = self.lower(run, run.kids[node.tid], p, opp, own, mode, weight)
        else:
            compat = self.hands.compat(p, opp)
            paid = node.c[node.player]
            v = compat * (-paid) if node.player == p else compat * (run.pot + paid)
        return v * layer.valid[p]

    def lower(self, run, kid, p, opp, own, mode, weight):
        """The value, for the hands of the upper level, of a showdown terminal that continues to a lower level."""
        xp, hands = self.be.xp, self.hands
        q = 1 - p
        opp_low = opp[kid.up] * kid.layer.valid[q]
        if kid.run is None:
            v = kid.layer.ranks.showdown(p, opp_low, kid.c0, kid.pot)
        else:
            own_low = own[kid.up] * kid.layer.valid[p] if own is not None else None
            v = self.pass_run(kid.run, p, mode, opp_low, own_low, weight)
            if kid.subtract:
                v = v - kid.c0 * hands.compat(p, opp_low)
        for cmap, scale in kid.post:
            v = cmap.gather(xp, v, p, scale)
        return v

    def pass_run(self, run, p, mode, opp, own, weight):
        if mode == 'cfr':
            return self.cfr(run, p, opp, own, weight)
        return self.evaluate(run, p, mode == 'br', opp, own)

    def cfr(self, run, p, opp, own, weight):
        xp = self.be.xp

        def walk(node, opp, own):
            if node.kind != 'd':
                return self.terminal(run, node, p, opp, own, 'cfr', weight)
            nid = node.id
            regret = run.load(self.be, 'regret', nid)
            sigma = self.match(regret)
            lock = self._locked(run, nid)
            if lock is not None:
                sigma = self._fix(sigma, lock)
            children = node.children
            if node.player == p:
                ssum = run.load(self.be, 'ssum', nid)
                vals = []
                for a, child in enumerate(children):
                    nxt = own * sigma[a]
                    ssum[a] = ssum[a] + weight * nxt
                    vals.append(walk(child, opp, nxt))
                value = self.add_up([sigma[a] * vals[a] for a in range(len(vals))])
                for a in range(len(vals)):
                    regret[a] = xp.maximum((regret[a] + vals[a]) - value, 0.0)
                    if lock is not None:                          # a locked hand never learns: its regrets stay 0
                        regret[a] = regret[a] * lock[1]
                run.save(self.be, 'regret', nid, regret)
                run.save(self.be, 'ssum', nid, ssum)
                return value
            total = None
            for a, child in enumerate(children):
                v = walk(child, opp * sigma[a], own)
                total = v if total is None else total + v
            return total

        return walk(run.tree.root, opp, own)

    def evaluate(self, run, p, best, opp, own):
        """Values of p against the average strategy of the opponent; p best-responds (best) or follows its average."""
        xp = self.be.xp

        def walk(node, opp):
            if node.kind != 'd':
                return self.terminal(run, node, p, opp, own, 'br' if best else 'avg', 0.0)
            sigma = self.match(run.load(self.be, 'ssum', node.id))
            lock = self._locked(run, node.id)
            if lock is not None:
                sigma = self._fix(sigma, lock)
            children = node.children
            if node.player == p:
                vals = [walk(child, opp) for child in children]
                if best:
                    value = vals[0]
                    for a in range(1, len(vals)):
                        value = xp.maximum(value, vals[a])
                    if lock is not None:                          # best reply that still honours the lock
                        follow = self.add_up([sigma[a] * vals[a] for a in range(len(vals))])
                        value = xp.where(lock[0], follow, value)
                    return value
                return self.add_up([sigma[a] * vals[a] for a in range(len(vals))])
            total = None
            for a, child in enumerate(children):
                v = walk(child, opp * sigma[a])
                total = v if total is None else total + v
            return total

        return walk(run.tree.root, opp)

    # -- one iteration and the exploitability
    def iterate(self, count=1):
        for _ in range(count):
            self.iterations += 1
            weight = float(self.iterations)
            for p in (0, 1):
                self.pass_run(self.root, p, 'cfr', self.opp0[p], self.own1[p], weight)

    def _scalar(self, p, vec):
        host = self.be.asnumpy(vec)[0]
        return sum(w * float(v) for w, v in zip(self.hands.w[p], host.tolist())) / self.total

    def _top(self, p, mode):
        return self.pass_run(self.root, p, mode, self.opp0[p], self.ownw[p], 0.0)

    def quick_exploitability(self):
        best = [self._scalar(p, self._top(p, 'br')) for p in (0, 1)]
        return max(0.0, (best[0] + best[1] - self.pot) / 2)

    def exploitability(self):
        values = [self._scalar(p, self._top(p, 'avg')) for p in (0, 1)]
        best = [self._scalar(p, self._top(p, 'br')) for p in (0, 1)]
        gains = [max(0.0, best[p] - values[p]) for p in (0, 1)]
        return (gains[0] + gains[1]) / 2, values, best, gains

    # -- set-up shared by the solvers
    def _roots(self, root_layer):
        xp, be = self.be.xp, self.be
        w = [be.to_device(self.be.np.array([self.hands.w[p]])) for p in (0, 1)]
        self.opp0 = [w[1 - p] for p in (0, 1)]
        self.own1 = [xp.ones((1, self.hands.n[p]), dtype=be.dtype) for p in (0, 1)]
        self.ownw = w
        self.total = _root_total(self.hands, self.be.np)
        if self.total <= 0:
            raise ValueError('No hand in one range can ever meet a hand in the other (card removal leaves no deals)')

    def runs(self):
        """Every TreeRun, root first, in a fixed order."""
        seen, out = set(), []

        def visit(run):
            if id(run) in seen:
                return
            seen.add(id(run))
            out.append(run)
            if run.kids:
                for tid in sorted(run.kids):
                    if run.kids[tid].run is not None:
                        visit(run.kids[tid].run)
        visit(self.root)
        return out

    def allocate(self):
        for run in self.runs():
            run.allocate(self.be, self.hands)

    def values_count(self):
        return sum(r.values_count(self.hands.n) for r in self.runs())

    def release(self):
        for run in self.runs():
            run.regret.clear()
            run.ssum.clear()
        self.be.free()

    def close(self):
        self.release()


def _root_total(hands, np):
    """sum of weight * (opponent weight that shares no card), computed with the same Python code path as the reference
    (turn.Ctx.compat) so the normaliser has the same bits."""
    n = hands.n
    ca = [[int(x) for x in hands.ca_np[p]] for p in (0, 1)]
    cb = [[int(x) for x in hands.cb_np[p]] for p in (0, 1)]
    same = [[int(hands.same_np[p][i]) if hands.has_np[p][i] else n[1 - p] for i in range(n[p])] for p in (0, 1)]
    r = list(hands.w[1])
    rc = [0.0] * 52
    for a, b, v in zip(ca[1], cb[1], r):
        rc[a] += v
        rc[b] += v
    total = sum(r)
    rr = r + [0.0]
    compat = [total - rc[a] - rc[b] + rr[s] for a, b, s in zip(ca[0], cb[0], same[0])]
    return sum(w * c for w, c in zip(hands.w[0], compat))


# --------------------------------------------------------------------------- row export and import
def _to_array(a):
    out = array('d')
    out.frombytes(a.astype('float64').tobytes())
    return out


class StateMixin:
    """The state as the lists of rows the pure-Python engines write (solveengine.write_state), and the reverse.

    `groups()` lists (run, element, alive) in the order the pure-Python engine walks its states; `alive[p]` are the
    indices (into the full hand list) of the hands that survive that element's cards, which are the hands the
    pure-Python state holds rows for."""

    def groups(self):
        raise NotImplementedError

    def row_template(self):
        """Lengths of the rows `export_rows` gives, without moving any data."""
        out = []
        for run, e, alive in self.groups():
            for node in run.tree.decisions:
                out += [len(alive[node.player])] * (2 * len(node.actions))
        return out

    def export_rows(self):
        be = self.be
        host, rows = {}, []
        for run, e, alive in self.groups():
            for node in run.tree.decisions:
                key = (id(run), node.id)
                if key not in host:
                    host[key] = (be.asnumpy(run.load(be, 'regret', node.id)), be.asnumpy(run.load(be, 'ssum', node.id)))
                sel = alive[node.player]
                for src in host[key]:
                    for a in range(src.shape[0]):
                        rows.append(_to_array(src[a, e, sel]))
        return rows

    def import_rows(self, rows, iterations):
        be, np = self.be, self.be.np
        host, i = {}, 0
        for run, e, alive in self.groups():
            for node in run.tree.decisions:
                key = (id(run), node.id)
                if key not in host:
                    shape = run.load(be, 'regret', node.id).shape if not be.compact else run.regret[node.id][0].shape
                    host[key] = (np.zeros(shape), np.zeros(shape))
                sel = alive[node.player]
                k = len(node.actions)
                for dest in host[key]:
                    for a in range(k):
                        if i >= len(rows) or len(rows[i]) != len(sel):
                            raise ArraySolveError('The saved solve does not match these inputs')
                        dest[a, e, sel] = np.frombuffer(rows[i], dtype=np.float64)
                        i += 1
        if i != len(rows):
            raise ArraySolveError('The saved solve does not match these inputs')
        for run in self.runs():
            for node in run.tree.decisions:
                reg, ss = host[(id(run), node.id)]
                if be.compact:
                    run.save(be, 'regret', node.id, be.to_device(reg))
                    run.save(be, 'ssum', node.id, be.to_device(ss))
                else:
                    run.regret[node.id] = be.to_device(reg)
                    run.ssum[node.id] = be.to_device(ss)
        self.iterations = iterations

    def state_bytes(self):
        if self.be.compact:
            return sum(run.state_bytes(self.be, self.hands.n) for run in self.runs())
        return self.values_count() * self.be.itemsize


# --------------------------------------------------------------------------- the three solvers
def _alive(hands, valid_row):
    np = hands.be.np
    return [np.nonzero(valid_row[p] > 0)[0] for p in (0, 1)]


def _ones_layer(be, hands, n=1):
    np = be.np
    return Layer(be, hands, [np.ones((n, hands.n[p])) for p in (0, 1)])


class ArrayRiver(Core, StateMixin):
    """River.RiverSolver on arrays: one board of five cards, no chance node."""

    kind = 'river'
    index_compat = True

    def __init__(self, be, tree, hand_lists, board, chunk=None, store=True, allocate=True):
        np = be.np
        self.be, self.tree, self.board = be, tree, list(board)
        self.hands = Hands(be, hand_lists)
        valid = [np.ones((1, self.hands.n[p])) for p in (0, 1)]
        layer = Layer(be, self.hands, valid, boards=[self.board], chunk=chunk, store=store)
        self.pot = tree.pot
        self.root = TreeRun(tree, layer, tree.pot, None, 'river')
        self.iterations = 0
        self._roots(layer)
        self.layers = [layer]
        if allocate:
            self.allocate()

    def groups(self):
        return [(self.root, 0, [self.be.np.arange(n) for n in self.hands.n])]

    def layer_bytes(self):
        return sum(l.nbytes for l in self.layers) + self.hands.base_bytes


class ArrayTurn(Core, StateMixin):
    """turn.TurnSolver on arrays: the turn betting tree on one element, every river tree on one element per river card
    (suit-isomorphism representatives), the other river cards read through their twins."""

    kind = 'turn'

    def __init__(self, be, game, iso=True, chunk=None, store=True, allocate=True):
        np = be.np
        self.be, self.game = be, game
        self.hands = hands = Hands(be, game.hands)
        plan = game.make_plan(iso)
        self.plan, self.reps = plan, list(plan)
        self.pot = game.pot
        nr = len(self.reps)
        valid_r = [np.ones((nr, hands.n[p])) for p in (0, 1)]
        for r, rep in enumerate(self.reps):
            for p in (0, 1):
                valid_r[p][r] = ((hands.ca_np[p] != rep) & (hands.cb_np[p] != rep)).astype(np.float64)
        layer_r = Layer(be, hands, valid_r, boards=[game.board + [rep] for rep in self.reps], chunk=chunk, store=store)
        layer_u = _ones_layer(be, hands)
        self.layers = [layer_u, layer_r]
        self.cmap = _river_map(be, hands, game, plan, self.reps)
        up = be.to_device(np.zeros(nr, dtype=np.int64))
        scale = 1.0 / UNSEEN_TURN
        kids = {}
        self.river_runs = {}
        for t, term in enumerate(game.terms):
            tree = term['tree']
            if tree is None:
                kids[t] = Kid(layer_r, up, None, term['c0'], game.pot, [(self.cmap, scale)], False)
            else:
                run = TreeRun(tree, layer_r, tree.pot, None, f'river {t}')
                self.river_runs[t] = run
                kids[t] = Kid(layer_r, up, run, term['c0'], tree.pot, [(self.cmap, scale)], True)
        self.root = TreeRun(game.turn, layer_u, game.pot, kids, 'turn')
        self.iterations = 0
        self._roots(layer_u)
        if allocate:
            self.allocate()

    def groups(self):
        np = self.be.np
        full = [np.arange(n) for n in self.hands.n]
        out = [(self.root, 0, full)]
        layer_r = self.layers[1]
        for t in sorted(self.river_runs):
            for r in range(len(self.reps)):
                out.append((self.river_runs[t], r, _alive(self.hands, [layer_r.valid_np[0][r], layer_r.valid_np[1][r]])))
        return out

    def layer_bytes(self):
        return sum(l.nbytes for l in self.layers) + self.hands.base_bytes + self.cmap.nbytes


def _river_map(be, hands, game, plan, reps):
    """ChanceMap of a one-element upper level over the river cards of `game` (full hand lists)."""
    np = be.np
    per = []
    for r, rep in enumerate(reps):
        members = []
        for k, s0, s1 in plan[rep]:
            alive = [((hands.ca_np[p] != k) & (hands.cb_np[p] != k)).astype(np.float64) for p in (0, 1)]
            members.append(((np.array(s0, dtype=np.int64), np.array(s1, dtype=np.int64)), alive))
        per.append((r, members))
    return chance_map(be, hands, [per], 1)


class ArrayFlop(Core, StateMixin):
    """flop.FlopSolver on arrays: the flop betting tree on one element, a turn game per turn card (isomorphism
    representatives) and, below it, one river element per (turn card, river card). Cards are read back through twins."""

    kind = 'flop'

    def __init__(self, be, game, iso=True, chunk=None, store=True, allocate=True):
        from . import flop
        np = be.np
        self.be, self.game = be, game
        self.hands = hands = Hands(be, game.hands)
        self.pot = game.pot
        plan = game.make_plan(iso)
        self.plan, self.reps = plan, list(plan)
        terms = flop.terminals(game)
        self.terms = terms
        # the turn cards that leave both players a hand (the ones the pure-Python engine builds games for)
        self.tl, self.tl_alive, self.sub_plans = {}, [], []
        boards5, valid_r, up_r = [], [[], []], []
        rcards = []
        for T in self.reps:
            idx = [[i for i in range(hands.n[p]) if hands.ca_np[p][i] != T and hands.cb_np[p][i] != T] for p in (0, 1)]
            if not idx[0] or not idx[1]:
                continue
            e = len(self.tl_alive)
            self.tl[T] = e
            self.tl_alive.append(idx)
            filtered = [[game.hands[p][i] for i in idx[p]] for p in (0, 1)]
            sub = flop.SubGame(game.board + [T], game.pot, game.stack, filtered, game.sub_opts)
            sp = sub.make_plan(iso)
            self.sub_plans.append((T, idx, sp))
            for R in sp:
                boards5.append(game.board + [T, R])
                rcards.append((e, R))
                up_r.append(e)
                for p in (0, 1):
                    row = np.zeros(hands.n[p])
                    row[idx[p]] = 1.0
                    row *= ((hands.ca_np[p] != R) & (hands.cb_np[p] != R))
                    valid_r[p].append(row)
        ntl, nrl = len(self.tl_alive), len(boards5)
        valid_t = [np.zeros((ntl, hands.n[p])) for p in (0, 1)]
        for e, idx in enumerate(self.tl_alive):
            for p in (0, 1):
                valid_t[p][e, idx[p]] = 1.0
        layer_t = Layer(be, hands, valid_t)
        layer_r = Layer(be, hands, [np.array(valid_r[p]) for p in (0, 1)], boards=boards5, chunk=chunk, store=store)
        layer_u = _ones_layer(be, hands)
        self.layers = [layer_u, layer_t, layer_r]
        self.rcards = rcards
        # chance maps: flop -> turn cards, turn card -> river cards
        per = []
        for rep in self.reps:
            if rep not in self.tl:
                continue
            members = []
            for k, s0, s1 in plan[rep]:
                alive = [((hands.ca_np[p] != k) & (hands.cb_np[p] != k)).astype(np.float64) for p in (0, 1)]
                members.append(((np.array(s0, dtype=np.int64), np.array(s1, dtype=np.int64)), alive))
            per.append((self.tl[rep], members))
        self.cmap_u = chance_map(be, hands, [per], 1)
        per_t, offset = [], 0
        self.river_offset = {}
        for e, (T, idx, sp) in enumerate(self.sub_plans):
            pos = [{i: j for j, i in enumerate(idx[p])} for p in (0, 1)]
            self.river_offset[T] = offset
            reps_t = []
            for r, (R, members_) in enumerate(sp.items()):
                members = []
                for k, s0, s1 in members_:
                    sig, alive = [], []
                    for p, sg in ((0, s0), (1, s1)):
                        full = np.zeros(hands.n[p], dtype=np.int64)
                        al = np.zeros(hands.n[p])
                        for i in idx[p]:
                            if hands.ca_np[p][i] != k and hands.cb_np[p][i] != k:
                                full[i] = idx[p][sg[pos[p][i]]]
                                al[i] = 1.0
                        sig.append(full)
                        alive.append(al)
                    members.append((tuple(sig), alive))
                reps_t.append((offset + r, members))
            per_t.append(reps_t)
            offset += len(sp)
        self.cmap_t = chance_map(be, hands, per_t, ntl)
        up_t = be.to_device(np.zeros(ntl, dtype=np.int64))
        up_rl_flop = be.to_device(np.zeros(nrl, dtype=np.int64))
        up_rl = be.to_device(np.array(up_r, dtype=np.int64))
        s44, s45 = 1.0 / UNSEEN_TURN, 1.0 / UNSEEN_FLOP
        free = next(c for c in range(52) if c not in game.board and c not in (0, 1, 2, 3))
        dummy = [[(0, 1, 1.0, '2c2d')], [(2, 3, 1.0, '2h2s')]]
        kids = {}
        self.turn_runs, self.river_runs, self.sub_present = {}, {}, {}
        for f, term in enumerate(terms):
            if term['kind'] == 'allin':
                kids[f] = Kid(layer_r, up_rl_flop, None, term['c0'], game.pot, [(self.cmap_t, s44), (self.cmap_u, s45)], False)
                continue
            g = turn.Game(game.board + [free], term['pot'], term['stack'], dummy, game.sub_opts)
            tkids = {}
            for u, tt in enumerate(g.terms):
                tree = tt['tree']
                if tree is None:
                    tkids[u] = Kid(layer_r, up_rl, None, tt['c0'], term['pot'], [(self.cmap_t, s44)], False)
                else:
                    run = TreeRun(tree, layer_r, tree.pot, None, f'river {f}.{u}')
                    self.river_runs[(f, u)] = run
                    tkids[u] = Kid(layer_r, up_rl, run, tt['c0'], tree.pot, [(self.cmap_t, s44)], True)
            trun = TreeRun(g.turn, layer_t, term['pot'], tkids, f'turn {f}')
            self.turn_runs[f] = trun
            kids[f] = Kid(layer_t, up_t, trun, term['c0'], term['pot'], [(self.cmap_u, s45)], True)
            self.turn_trees = getattr(self, 'turn_trees', {})
            self.turn_trees[f] = g
        self.root = TreeRun(game.turn, layer_u, game.pot, kids, 'flop')
        self.iterations = 0
        self._roots(layer_u)
        if allocate:
            self.allocate()

    def groups(self):
        np = self.be.np
        hands = self.hands
        full = [np.arange(n) for n in hands.n]
        out = [(self.root, 0, full)]
        layer_r = self.layers[2]
        for f in sorted(self.turn_runs):
            for e, (T, idx, sp) in enumerate(self.sub_plans):
                if not _meet(hands, idx):
                    continue
                out.append((self.turn_runs[f], e, [np.array(idx[0], dtype=np.int64), np.array(idx[1], dtype=np.int64)]))
                for u in sorted(k[1] for k in self.river_runs if k[0] == f):
                    for r in range(len(sp)):
                        E = self.river_offset[T] + r
                        out.append((self.river_runs[(f, u)], E, _alive(hands, [layer_r.valid_np[0][E], layer_r.valid_np[1][E]])))
        return out

    def layer_bytes(self):
        return (sum(l.nbytes for l in self.layers) + self.hands.base_bytes + self.cmap_u.nbytes + self.cmap_t.nbytes)


def _meet(hands, idx):
    """Whether some hand of player 0 and some hand of player 1 in `idx` share no card."""
    for i in idx[0]:
        a, b = hands.ca_np[0][i], hands.cb_np[0][i]
        for j in idx[1]:
            c, d = hands.ca_np[1][j], hands.cb_np[1][j]
            if a != c and a != d and b != c and b != d:
                return True
    return False
