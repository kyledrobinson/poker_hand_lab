"""Node locking: the acting player's strategy is fixed by the person at chosen decision nodes of the first street of a solve.

A lock set is plain data, part of a solve's inputs (so part of its digest, stored with it, exported and imported with it):

    {node key: {hand: {action label: probability}}}

* node key   "root" for the first decision of the solve's first street, then "root/1", "root/1/0": the action numbers (as
             listed in the node) taken from the root. (Action numbers, not the b/c/x path text: two bet sizes share a letter.)
* hand       a hand class ("AKs", "QQ", "T9o") for every combo of the class in the range, or one combo ("AhKd"). A combo
             entry wins over the entry of its class. Hands that are not mentioned keep solving freely.
* action     the label the node lists for it ("Check", "Bet 33", "Call 50"); the probabilities of a hand sum to 1.

What a lock does in CFR (the published idea of node locking, written here against our own engines): regrets are never updated
for a locked (node, hand), and the locked probabilities are used both as the current strategy and as the average strategy there.
Everything else solves as usual. Locks sit on the first street of the solve (river: any node; turn: the turn betting; flop: the
flop betting). A later street is locked by re-solving from that node (Stage 2) and locking inside the re-solve.

`compile_spec` turns a lock set into what the engines use: {node id: (hand indices, probabilities[action][position])}, with every
probability divided by its hand's sum so the two engines read the same floats. Refusals are `SpecError` sentences that name the
node, hand or action at fault.
"""
from math import isfinite

from . import river
from .river import card_index, card_name, class_name

TOLERANCE = 1e-6
MAX_NODES = 60
MAX_HANDS_PER_NODE = 1326


class LockError(ValueError):
    """A lock set that cannot be applied; the message says which part."""


def node_key(steps):
    return 'root' + ''.join(f'/{int(s)}' for s in steps)


def parse_key(key):
    """Action numbers from a node key, or raise LockError."""
    if type(key) is not str or not (key == 'root' or key.startswith('root/')):
        raise LockError(f'"{key}" is not a node: node keys look like root or root/1/0')
    parts = key.split('/')[1:]
    try:
        out = [int(p) for p in parts]
    except ValueError:
        raise LockError(f'"{key}" is not a node: node keys look like root or root/1/0') from None
    if any(x < 0 or x > 20 for x in out):
        raise LockError(f'"{key}" is not a node')
    return out


# --------------------------------------------------------------------------- shape only (spec normalisation)
def normalize(locks):
    """The canonical form of a lock set (sorted, plain floats) after a shape check. {} when there is nothing."""
    if locks in (None, {}):
        return {}
    if not isinstance(locks, dict):
        raise LockError('The locks must be an object: node -> hand -> action -> probability')
    if len(locks) > MAX_NODES:
        raise LockError(f'At most {MAX_NODES} nodes can be locked in one solve')
    out = {}
    for key in sorted(locks):
        parse_key(key)
        hands = locks[key]
        if not isinstance(hands, dict) or not hands:
            raise LockError(f'The lock at {key} has no hands')
        if len(hands) > MAX_HANDS_PER_NODE:
            raise LockError(f'The lock at {key} names more than {MAX_HANDS_PER_NODE} hands')
        entry = {}
        for hand in sorted(hands):
            acts = hands[hand]
            if type(hand) is not str or not hand:
                raise LockError(f'A hand at {key} is not text')
            if not isinstance(acts, dict) or not acts:
                raise LockError(f'The lock for {hand} at {key} has no actions')
            clean = {}
            for label in sorted(acts):
                p = acts[label]
                if type(label) is not str or type(p) is bool or not isinstance(p, (int, float)) or not isfinite(p) or not 0 <= p <= 1:
                    raise LockError(f'The probability of "{label}" for {hand} at {key} must be a number from 0 to 1')
                clean[label] = float(p)
            entry[hand] = clean
        out[key] = entry
    return out


# --------------------------------------------------------------------------- against the tree and the ranges
def keyed_nodes(tree):
    """{node key: decision node} for every decision node of a Tree, found by walking action numbers from the root."""
    out = {}

    def walk(node, steps):
        out[node_key(steps)] = node
        for a, child in enumerate(node.children):
            if child.kind == 'd':
                walk(child, steps + [a])

    if tree.root is not None:
        walk(tree.root, [])
    return out


def trail_names(tree):
    """{node key: 'Check › Bet 33'} the actions taken from the root, in the node's own words ('The first decision' for the root)."""
    out = {}

    def walk(node, steps, words):
        out[node_key(steps)] = ' › '.join(words) if words else 'The first decision'
        for a, child in enumerate(node.children):
            if child.kind == 'd':
                walk(child, steps + [a], words + [node.actions[a]['label']])

    if tree.root is not None:
        walk(tree.root, [], [])
    return out


def keys_by_id(tree):
    return {node.id: key for key, node in keyed_nodes(tree).items()}


def _hand_indices(hands, hand, player_name, key):
    """Indices (into the player's combo list) a hand key refers to, and whether it is a single combo."""
    if type(hand) is str and len(hand) == 4:
        try:
            a, b = card_index(hand[:2]), card_index(hand[2:])
        except ValueError:
            raise LockError(f'"{hand}" at {key} is not a hand (use AKs, QQ, or a combo like AhKd)') from None
        if a == b:
            raise LockError(f'"{hand}" at {key} uses the same card twice')
        name = card_name(max(a, b)) + card_name(min(a, b))
        for i, h in enumerate(hands):
            if h[3] == name:
                return [i], True
        raise LockError(f'{hand} is not in the {player_name} range (it may be blocked by the board or have weight 0), so it cannot be locked at {key}')
    cls = _class_of(hand)
    if cls is None:
        raise LockError(f'"{hand}" at {key} is not a hand (use AKs, AKo, QQ, or a combo like AhKd)')
    found = [i for i, h in enumerate(hands) if class_name(h[0], h[1]) == cls]
    if not found:
        raise LockError(f'{hand} is not in the {player_name} range, so it cannot be locked at {key}')
    return found, False


def _class_of(text):
    """'AKs' / 'AKo' / 'AA' in canonical case, or None (a bare 'AK' is ambiguous and refused)."""
    if type(text) is not str:
        return None
    combos = river._class_combos(text)
    if combos is None or (len(text) == 2 and text[0].upper() != text[1].upper()):
        return None
    return class_name(*combos[0])


def compile_tree(locks, tree, hands, names=('out-of-position', 'in-position')):
    """Validate `locks` (already `normalize`d) against a betting tree and the two combo lists; return
    {node id: (indices, probs[action][position])}. Raises LockError naming what is wrong."""
    if not locks:
        return {}
    nodes = keyed_nodes(tree)
    out = {}
    for key, per_hand in locks.items():
        node = nodes.get(key)
        if node is None:
            raise LockError(f'There is no decision node {key} in this solve. Locks go on the first betting round; '
                            'to lock a later street, re-solve from that node first.')
        player = node.player
        labels = [a['label'] for a in node.actions]
        chosen = {}
        classes = sorted(((h, a) for h, a in per_hand.items() if not (len(h) == 4)), key=lambda x: x[0])
        combos = [(h, a) for h, a in per_hand.items() if len(h) == 4]
        for hand, acts in classes + combos:           # classes first, a combo entry overrides its class
            idx, _ = _hand_indices(hands[player], hand, names[player], key)
            for label in acts:
                if label not in labels:
                    raise LockError(f'"{label}" is not an action at {key} (this node offers {", ".join(labels)})')
            total = sum(acts.values())
            if abs(total - 1.0) > TOLERANCE:
                raise LockError(f'The probabilities for {hand} at {key} add up to {total:.6g}, not 1')
            row = [acts.get(label, 0.0) / total for label in labels]
            for i in idx:
                chosen[i] = row
        order = sorted(chosen)
        out[node.id] = (order, [[chosen[i][a] for i in order] for a in range(len(labels))])
    return out


def players_of(tree, compiled):
    return sorted({tree.decisions[nid].player for nid in compiled})


# --------------------------------------------------------------------------- for a spec
def first_street_tree(spec):
    """The betting tree of the first street of a spec, built without ranges."""
    from . import flop, solveengine as se, turn
    street = spec['street']
    start = spec.get('start')
    if street == 'river':
        c = spec['streets']['river']
        return river.Tree(spec['pot'], spec['stack'], c['bets'], c['allin'], c['raises'], c['raise_allin'], c['max_raises'],
                          start=start)
    dummy = [[(0, 1, 1.0, '2c2d')], [(2, 3, 1.0, '2h2s')]]
    board = [card_index(c) for c in spec['board']]
    if street == 'turn':
        return turn.Game(board, spec['pot'], spec['stack'], dummy, se.game_opts(spec)).turn
    return flop.make_game(board, spec['pot'], spec['stack'], dummy, se.game_opts(spec)).turn


def compile_spec(spec, tree, hands):
    """The engine form of spec['locks'] (a normalised spec), or {} when it has none."""
    locks = spec.get('locks')
    if not locks:
        return {}
    return compile_tree(locks, tree, hands)


def check_spec(spec):
    """Validate a normalised spec's locks against its first-street tree and ranges. Raises LockError."""
    locks = spec.get('locks')
    if not locks:
        return
    from . import solveengine as se
    board, hands = se.hands_of(spec, 'gpu')
    compile_tree(locks, first_street_tree(spec), hands)


def action_labels(tree):
    """{node key: [action labels]} for describing locks in words."""
    return {key: [a['label'] for a in node.actions] for key, node in keyed_nodes(tree).items()}


# --------------------------------------------------------------------------- what a locked solve reports
def lock_fields(spec, tree, compiled, exact, pot):
    """The numbers a locked solve shows in place of one exploitability figure.

    `exact` is (mean gap, values, best, gains) from the engine, where each player's best reply is constrained to honour that
    player's own locks. Per player: their value, the value of their (constrained) best reply to the other's final strategy and the
    gap between them. The unlocked player's gap is (a); the locked player's gap, over their free decisions only, is (b).
    The cost of the lock and what the opponent gains need the unlocked solve of the same spot: `lock_compare` below."""
    _, values, best, gains = exact
    locked = players_of(tree, compiled)
    players = []
    for p in (0, 1):
        players.append({'player': p, 'locked': p in locked, 'value': values[p], 'best_reply_value': best[p], 'gap': gains[p],
                        'gap_pct_pot': gains[p] / pot * 100 if pot else 0.0})
    nodes = len(compiled)
    hands = sum(len(v[0]) for v in compiled.values())
    return {'locked_players': locked, 'players': players, 'nodes': nodes, 'hands': hands,
            'text': LOCK_TEXT}


LOCK_TEXT = ('A locked solve gives the best replies around a strategy you fixed. It is not an exploitability: the unlocked player is '
             'compared with a best reply to the final strategies, and the locked player is compared with the best reply that still '
             'honours the lock.')


def lock_compare(locked, unlocked, pot):
    """(c) what the lock costs the locked player and (d) what the opponent gains, from the stored values of this solve and of the
    unlocked solve of the same spot. `locked` and `unlocked` are the headers' 'values' ({'oop','ip'}) with 'locked_players'."""
    keys = ('oop', 'ip')
    out = []
    for p in locked['locked_players']:
        k, o = keys[p], keys[1 - p]
        cost = locked['values'][k] - unlocked['values'][k]
        gain = locked['values'][o] - unlocked['values'][o]
        out.append({'player': p, 'lock_cost': cost, 'lock_cost_pct_pot': cost / pot * 100 if pot else 0.0,
                    'opponent_gain': gain, 'opponent_gain_pct_pot': gain / pot * 100 if pot else 0.0})
    return out
