"""Re-solving a sub-tree of a stored solve from frozen ranges (docs/SOLVER_TACTICS_SPEC.md, stage 2).

From a finished solve, at any decision node on the flop, turn or river: both players' ranges at that node are the weights they reach it
with under the stored average strategies (their range weight times the probabilities of their own actions on the way), the pot and
stacks are the node's, the board is the board as it stands. A new solve of the street from that node onward is built from those, with the
bet sizes the person chooses. This is the plain kind of re-solve: the opponent's range is FROZEN at what the parent strategy reaches
with. Its convergence number is "within this sub-tree, ranges frozen"; it is not an exploitability of the whole game, no safety is
claimed, and there is no gadget game.

`locate` reads the node out of an engine; `build_spec` makes the spec of the new solve; `size_specs` makes one spec per bet size.
"""
from . import locks as lk, solveengine as se, tactics, turn
from .river import card_index, card_name
from .tactics import TacticsError

WEIGHT_FLOOR = 1e-9
MAX_SIZES = 6
FROZEN_SENTENCE = ('Solved from frozen ranges: both ranges are what the parent solve reaches this node with, and they stay fixed. '
                   'This number is a convergence figure within this sub-tree, ranges frozen. It is not an exploitability of the whole game.')
CONVERGENCE_LABEL = 'within this sub-tree, ranges frozen'
BANNER = ('Re-solved from frozen ranges: both ranges are what the parent solve reaches this node with, and they stay fixed. '
          'This number is a convergence figure within this sub-tree, ranges frozen. It is not an exploitability of the whole game.')


def ref_of(steps):
    """A short text for a position: 'a1.a0.cAh.a2' (action numbers and cards)."""
    return '.'.join(f"a{s['a']}" if 'a' in s else f"c{s['card']}" for s in steps)


def steps_of(ref):
    out = []
    for part in (ref.split('.') if ref else []):
        if part[:1] == 'a' and part[1:].isdigit():
            out.append({'a': int(part[1:])})
        elif part[:1] == 'c' and len(part) == 3:
            card_index(part[1:])
            out.append({'card': part[1:]})
        else:
            raise TacticsError('That is not a position in the tree')
    return out


def _next_level(e, level, pending, card):
    """The level (tree, strategies, hand-index maps, pot, stack) below a showdown terminal once `card` has come."""
    if pending is None or pending.kind != 'show':
        raise TacticsError('A card can only come after a call or a check-check')
    tid = getattr(pending, 'tid', -1)
    if e.kind == 'turn' and level['depth'] == 0:
        term = e.game.terms[tid]
        if term['tree'] is None:
            raise TacticsError('That line is all-in on the turn: the rest is a showdown, so there is nothing to re-solve')
        sol = e.solution
        if card not in e.game.cards:
            raise TacticsError('That card is already on the board')
        ctx = sol._ctx_for(card)
        tree = term['tree']
        return {'tree': tree, 'avg': sol.river_average(tid, card), 'idx': ctx.idx, 'pot': tree.pot, 'stack': tree.stack,
                'street': 'river', 'depth': 1}
    if e.kind == 'flop' and level['depth'] == 0:
        sol = e.solution
        term = sol.terms[tid]
        if term['kind'] != 'turn':
            raise TacticsError('That line is all-in on the flop: the rest is a showdown, so there is nothing to re-solve')
        if card not in e.game.cards:
            raise TacticsError('That card is already on the board')
        got = sol._sub_solver(tid, card)
        if got is None:
            raise TacticsError('No hands of both players can meet with that card out')
        solver, sub = got
        idx = [[e.game.position[p][(h[0], h[1])] for h in solver.game.hands[p]] for p in (0, 1)]
        return {'tree': solver.game.turn, 'avg': solver.state.averages(), 'idx': idx, 'pot': term['pot'], 'stack': term['stack'],
                'street': 'turn', 'depth': 1, 'solver': solver, 'sub': sub}
    if e.kind == 'flop' and level['depth'] == 1:
        solver, sub = level['solver'], level['sub']
        term = solver.game.terms[tid]
        if term['tree'] is None:
            raise TacticsError('That line is all-in on the turn: the rest is a showdown, so there is nothing to re-solve')
        if card not in solver.game.cards:
            raise TacticsError('That card is already on the board')
        ctx = sub._ctx_for(card)
        tree = term['tree']
        idx = [[level['idx'][p][j] for j in ctx.idx[p]] for p in (0, 1)]
        return {'tree': tree, 'avg': sub.river_average(tid, card), 'idx': idx, 'pot': tree.pot, 'stack': tree.stack,
                'street': 'river', 'depth': 2}
    raise TacticsError('There is no later street to go to here')


def locate(engine, steps):
    """The node at `steps` (action numbers and cards, as the viewer walks them) of a finalized engine.

    Returns {street, board, pot, stack, node, start, reach, hands, level_tree} where `reach[p]` is player p's weight for every combo of the
    parent's full hand list, `start` is the betting state to begin the sub-tree from ({'c', 'player', 'used'}, None at the start of a street)
    and `pot` / `stack` are what the street began with."""
    e = tactics.inner(engine)
    kind, tree, avg, hands = tactics.first_street(engine)
    reach = tactics.input_weights(hands)
    level = {'tree': tree, 'avg': avg, 'idx': [list(range(len(h))) for h in hands], 'pot': e.spec['pot'], 'stack': e.spec['stack'],
             'street': e.spec['street'], 'depth': 0}
    board = list(e.spec['board'])
    node, pending, used = tree.root, None, [0, 0]
    trail = []
    for step in steps:
        if 'a' in step:
            if node is None:
                raise TacticsError('That line has ended, so there is no later action')
            a = step['a']
            if type(a) is not int or not 0 <= a < len(node.children):
                raise TacticsError('That action does not exist at this node')
            p = node.player
            sigma = level['avg'][node.id][a]
            for j, i in enumerate(level['idx'][p]):
                reach[p][i] *= sigma[j]
            trail.append(node.actions[a]['label'])
            if node.actions[a]['type'] == 'raise':
                used[p] += 1
            child = node.children[a]
            if child.kind == 'd':
                node, pending = child, None
            else:
                node, pending = None, child
        else:
            card = card_index(step['card'])
            level = _next_level(e, level, pending, card)
            board.append(card_name(card))
            trail.append(card_name(card))
            for p in (0, 1):
                for i, h in enumerate(hands[p]):
                    if card in (h[0], h[1]):
                        reach[p][i] = 0.0
            node, pending, used = level['tree'].root, None, [0, 0]
    if node is None:
        raise TacticsError('That position is not a decision: the betting has ended there')
    at_root = node is level['tree'].root
    start = None if at_root else {'c': [node.c[0], node.c[1]], 'player': node.player, 'used': list(used)}
    return {'street': level['street'], 'board': board, 'pot': level['pot'], 'stack': level['stack'], 'node': node, 'start': start,
            'reach': reach, 'hands': hands, 'tree': level['tree'], 'steps': list(steps), 'trail': trail}


def ranges_from(found, floor=WEIGHT_FLOOR):
    """{combo: weight} for each side from the located reach. Raises TacticsError when a side never reaches the node."""
    out = {}
    for p, side in ((0, 'oop'), (1, 'ip')):
        rng = {}
        for h, w in zip(found['hands'][p], found['reach'][p]):
            if w > floor:
                rng[h[3]] = round(min(1.0, w), 12)
        if not rng:
            raise TacticsError(f"The {'out-of-position' if p == 0 else 'in-position'} player never reaches this node with these strategies, "
                               'so there is no range to re-solve with. Pick a node that is reached.')
        out[side] = rng
    return out


def build_spec(parent_spec, found, sizes=None, locks=None, floor=WEIGHT_FLOOR):
    """The spec of the re-solve of `found`. `sizes` ({street: {bets, allin, raises, raise_allin, max_raises}}) replaces the parent's sizes for
    the streets from the node's on (the person may change them); `locks` go on the first street of the new solve."""
    street = found['street']
    ranges = ranges_from(found, floor)
    keep = se._streets_from(street)
    streets = {}
    for st in keep:
        base = (sizes or {}).get(st) or parent_spec['streets'].get(st)
        if base is None:
            raise TacticsError(f'The sizes for the {st} are missing')
        streets[st] = dict(base)
    spec = {'street': street, 'board': list(found['board']), 'pot': found['pot'], 'stack': found['stack'], 'oop': ranges['oop'],
            'ip': ranges['ip'], 'streets': streets}
    if found['start'] is not None:
        spec['start'] = found['start']
    if locks:
        spec['locks'] = locks
    return se.normalize(spec)


def size_specs(spec, sizes):
    """One spec per bet size: the node's street with that single size (as the bet, or as the raise when the node faces a bet). Same ranges,
    same everything else. Returns [(size, spec)]."""
    street = spec['street']
    tree = lk.first_street_tree(spec)
    types = {a['type'] for a in tree.root.actions}
    out = []
    for size in sizes:
        cfg = dict(spec['streets'][street])
        if 'bet' in types:
            cfg['bets'] = [size]
            cfg['allin'] = False
        elif 'raise' in types:
            cfg['raises'] = [size]
            cfg['raise_allin'] = False
            cfg['max_raises'] = max(1, cfg.get('max_raises', 1))
        else:
            raise TacticsError('Nobody can bet or raise at this node, so there is no size to search')
        out.append((size, se.normalize({**spec, 'streets': {**spec['streets'], street: cfg}})))
    return out


def clean_sizes(values):
    if not isinstance(values, list) or not 1 <= len(values) <= MAX_SIZES:
        raise TacticsError(f'Give from 1 to {MAX_SIZES} sizes')
    out = []
    for v in values:
        if type(v) is bool or not isinstance(v, (int, float)) or not 0.02 <= v <= 10:
            raise TacticsError('Sizes are fractions of the pot from 0.02 to 10 (25% is 0.25)')
        out.append(round(float(v), 6))
    return sorted(set(out))


def size_of(spec):
    """The single size a size-search spec was solved with (a fraction of the pot), or None."""
    cfg = spec['streets'][spec['street']]
    if len(cfg['bets']) == 1 and not cfg['allin']:
        return cfg['bets'][0]
    if len(cfg['raises']) == 1 and not cfg['raise_allin']:
        return cfg['raises'][0]
    return None


def size_row(engine, spec):
    """For a finished single-size re-solve: the value of the player who bets (or raises) at the start node, and the mix of the other
    player's fold / call / raise over their range as it faces that bet. The mix weighs each of their hands by its range weight and by
    how much of the bettor's betting range can be dealt alongside it, so card removal counts."""
    kind, tree, avg, hands = tactics.first_street(engine)
    node = tree.root
    a = next((i for i, act in enumerate(node.actions) if act['type'] in ('bet', 'raise')), None)
    if a is None:
        raise TacticsError('No bet or raise at the start of this sub-tree')
    p, q = node.player, 1 - node.player
    head = engine.header()
    values = head['values']
    value = values['oop' if p == 0 else 'ip']
    bet_reach = [h[2] * s for h, s in zip(hands[p], avg[node.id][a])]
    child = node.children[a]
    out = {'bettor': 'out of position' if p == 0 else 'in position', 'bettor_value': round(float(value), 3),
           'caller_value': round(float(values['ip' if p == 0 else 'oop']), 3),
           'bet_frequency': round(sum(bet_reach) / (sum(h[2] for h in hands[p]) or 1.0), 4)}
    if child.kind != 'd' or sum(bet_reach) <= 0:
        out['mix'] = None
        return out
    seen = [0.0] * 52
    for h, r in zip(hands[p], bet_reach):
        seen[h[0]] += r
        seen[h[1]] += r
    both = {}
    for h, r in zip(hands[p], bet_reach):
        both[(h[0], h[1])] = both.get((h[0], h[1]), 0.0) + r
    total = sum(bet_reach)
    weights = []
    for h in hands[q]:
        w = h[2] * (total - seen[h[0]] - seen[h[1]] + both.get((h[0], h[1]), 0.0))
        weights.append(max(w, 0.0))
    wsum = sum(weights)
    mix = {'fold': 0.0, 'call': 0.0, 'raise': 0.0}
    for ai, act in enumerate(child.actions):
        key = act['type'] if act['type'] in mix else None
        if key is None or wsum <= 0:
            continue
        mix[key] += sum(w * s for w, s in zip(weights, avg[child.id][ai])) / wsum
    out['mix'] = {k: round(v, 4) for k, v in mix.items()}
    return out
