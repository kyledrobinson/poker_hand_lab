"""Reading a finished solve for the two tactics tools: node locking (presets computed from the solve itself) and re-solving a sub-tree
(the reach of both ranges at a node, from the stored average strategies, at full precision).

Everything here reads an engine that has been `finalize`d (a stored solve opened by `solvejobs`); it never changes one.
"""
from types import SimpleNamespace

from . import fasteval, locks as lk, river, turn
from .river import card_name

MEDIAN = 0.5


class TacticsError(ValueError):
    """The request cannot be answered for this solve; the message says why."""


def inner(engine):
    """The pure-Python engine behind an engine (an array engine keeps its finished answer in one)."""
    return getattr(engine, '_ref', None) or engine


def first_street(engine):
    """(kind, tree of the first street, exact average strategies {node id: rows}, [oop hands, ip hands]) of a finalized engine."""
    e = inner(engine)
    if e.kind == 'river':
        return e.kind, e.solver.tree, e.solver.average_strategies(), e.hands
    return e.kind, e.game.turn, e.solver.state.averages(), e.game.hands


def input_weights(hands):
    return [[float(h[2]) for h in hs] for hs in hands]


def walk(engine, steps):
    """Walk action numbers from the root of the first street. Returns (node, reach, board_cards) where reach[p] is player p's reach
    per hand (range weight times the average strategy at p's own nodes on the way). Raises TacticsError when the path leaves the
    first street (a card, a terminal) or the action does not exist."""
    kind, tree, avg, hands = first_street(engine)
    reach = input_weights(hands)
    node = tree.root
    for a in steps:
        if type(a) is not int or not 0 <= a < len(node.children):
            raise TacticsError('That action does not exist at this node')
        p = node.player
        sigma = avg[node.id][a]
        reach[p] = [r * s for r, s in zip(reach[p], sigma)]
        child = node.children[a]
        if child.kind != 'd':
            raise TacticsError('That line ends the betting round, so there is no later decision on this street')
        node = child
    return node, reach


# --------------------------------------------------------------------------- equity against a weighted range
def _runouts(board, count):
    cards = [c for c in range(52) if c not in board]
    if count == 0:
        return [()]
    if count == 1:
        return [(c,) for c in cards]
    return [(a, b) for i, a in enumerate(cards) for b in cards[i + 1:]]


def equity_against(board, hands, p, opp_weight):
    """Equity (0..1, ties half) of each hand of player p against the weighted hands of the other player, over every runout of the
    board, with card removal exact. `board` is a list of card indices (3, 4 or 5); hands[q] are (a, b, w, label); opp_weight[j] is
    the weight of the other player's hand j. Hands with no live opponent get None."""
    q = 1 - p
    n = [len(h) for h in hands]
    num, den = [0.0] * n[p], [0.0] * n[p]
    need = 5 - len(board)
    for extra in _runouts(board, need):
        if need == 2:
            first, last = list(board) + [extra[0]], extra[1]
        elif need == 1:
            first, last = list(board), extra[0]
        else:
            first, last = list(board[:4]), board[4]
        dead = set(first)
        idx = [[i for i in range(n[s]) if hands[s][i][0] not in dead and hands[s][i][1] not in dead] for s in (0, 1)]
        pos = [{i: j for j, i in enumerate(ix)} for ix in idx]
        sub = [[hands[s][i] for i in idx[s]] for s in (0, 1)]
        position = [{(h[0], h[1]): k for k, h in enumerate(sub[s])} for s in (0, 1)]
        game = SimpleNamespace(board=first, n=[len(x) for x in sub], ca=[[h[0] for h in sub[s]] for s in (0, 1)],
                               cb=[[h[1] for h in sub[s]] for s in (0, 1)])
        game.same = [[position[1 - s].get((h[0], h[1]), game.n[1 - s]) for h in sub[s]] for s in (0, 1)]
        if not game.n[0] or not game.n[1]:
            continue
        ctx = turn.Ctx(game, last)
        # ctx.idx indexes the already-filtered lists; map the opponent weights through the same filtering
        r = [opp_weight[idx[q][j]] for j in ctx.idx[q]]
        if not any(r):
            continue
        share = ctx.showdown(p, r, 0, 1)
        compat = ctx.compat(p, r)
        for k, j in enumerate(ctx.idx[p]):
            i = idx[p][j]
            num[i] += share[k]
            den[i] += compat[k]
    return [(a / b if b > 1e-15 else None) for a, b in zip(num, den)]


# --------------------------------------------------------------------------- presets for a lock
def _rows(avg_rows, n):
    return [[avg_rows[a][i] for a in range(len(avg_rows))] for i in range(n)]


def _normal(row):
    t = sum(row)
    return [x / t for x in row]


def draft(engine, key, preset='solved'):
    """The lock rows for the node `key` of a stored solve, computed from the solve itself.

    preset 'solved'      every hand keeps its solved strategy at the node (a lock equal to the solve: costs about nothing)
           'check-all'   the whole range checks
           'never-fold'  nobody folds to this bet (a folding hand's mass moves to its other actions in proportion, else to the call)
           'never-bluff' a hand bets or raises only if it beats the median hand of the range that calls (equity against the calling
                         range at least 50%); the other hands take their solved non-betting actions
    Returns {'key', 'player', 'actions', 'rows' {combo: {action label: probability}}, 'rule', 'preset'}."""
    steps = lk.parse_key(key)
    kind, tree, avg, hands = first_street(engine)
    node, reach = walk(engine, steps)
    p = node.player
    labels = [a['label'] for a in node.actions]
    types = [a['type'] for a in node.actions]
    sigma = _rows(avg[node.id], len(hands[p]))
    rule, out = 'Every hand keeps the strategy this solve found at this node.', sigma
    if preset == 'solved':
        pass
    elif preset == 'check-all':
        if 'check' not in types:
            raise TacticsError('This node has no check: there is nothing to check here')
        c = types.index('check')
        out = [[1.0 if a == c else 0.0 for a in range(len(labels))] for _ in sigma]
        rule = 'Every hand checks.'
    elif preset == 'never-fold':
        if 'fold' not in types:
            raise TacticsError('Nobody is facing a bet at this node, so there is no fold to remove')
        f = types.index('fold')
        call = types.index('call')
        out = []
        for row in sigma:
            rest = [0.0 if a == f else x for a, x in enumerate(row)]
            if sum(rest) <= 1e-12:
                rest = [1.0 if a == call else 0.0 for a in range(len(row))]
            out.append(_normal(rest))
        rule = 'No hand folds. A hand that folded keeps its other actions in the same proportions (or calls if it had no other action).'
    elif preset == 'never-bluff':
        bets = [a for a, t in enumerate(types) if t in ('bet', 'raise')]
        if not bets:
            raise TacticsError('There is no bet or raise at this node, so there is nothing to bluff with')
        opp = 1 - p
        freq = []
        for a in bets:                                           # the bet the solve uses most (else the smallest) defines the calling range
            freq.append(sum(r * x for r, x in zip(reach[p], avg[node.id][a])))
        chosen = bets[max(range(len(bets)), key=lambda k: (freq[k], -k))]
        child = node.children[chosen]
        if child.kind != 'd':
            calling = list(reach[opp])
        else:
            call_idx = next((i for i, t in enumerate(child.actions) if t['type'] == 'call'), None)
            if call_idx is None:
                calling = list(reach[opp])
            else:
                calling = [r * s for r, s in zip(reach[opp], avg[child.id][call_idx])]
        board = [river.card_index(c) for c in engine_board(engine)]
        eq = equity_against(board, hands, p, calling)
        out, value_hands = [], 0
        for i, row in enumerate(sigma):
            beats = eq[i] is not None and eq[i] >= MEDIAN
            if beats:
                out.append(list(row))
                value_hands += 1
                continue
            rest = [0.0 if a in bets else x for a, x in enumerate(row)]
            if sum(rest) <= 1e-12:
                pick = types.index('check') if 'check' in types else (types.index('call') if 'call' in types else types.index('fold'))
                rest = [1.0 if a == pick else 0.0 for a in range(len(row))]
            out.append(_normal(rest))
        rule = (f'The calling range is the {hands_name(opp)} hands that call {labels[chosen]} in this solve, weighted by how often they get here and call. '
                'A hand that does not beat the median hand of that range (its equity against the whole calling range is under 50%) never bets or '
                'raises here: it takes its solved non-betting actions instead. Hands that do beat it keep their solved strategy.')
    else:
        raise TacticsError('Unknown preset')
    rows = {hands[p][i][3]: {labels[a]: out[i][a] for a in range(len(labels))} for i in range(len(sigma))}
    return {'key': key, 'player': p, 'actions': labels, 'rows': rows, 'rule': rule, 'preset': preset}


def hands_name(p):
    return 'out-of-position' if p == 0 else 'in-position'


def engine_board(engine):
    e = inner(engine)
    if e.kind == 'river':
        return [card_name(c) for c in e.board]
    return [card_name(c) for c in e.game.board]
