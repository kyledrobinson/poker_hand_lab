"""Turning a reviewed hand into a solve, and the solve back into an answer about the hand.

`analyze(out)` reads a hand replay (`hands.replay` output, played or library) and finds the street the subgame
starts on: the earliest postflop street whose start has exactly two players, neither all-in. Hands that cannot be
solved come back with the exact reason. Nothing here is a claim about preflop or about three or more players.

`default_streets` composes each street's betting tree from the sizes the hand ACTUALLY used (as pot fractions, so the
real line is in the tree) plus the alternatives the user keeps. `map_line` walks the real line through that tree and
says, action by action, whether it is represented exactly, approximated (and how) or has left the tree.
`overlay` puts a solved engine's answer over the real decisions: what the solved strategy does with the hand that
was actually held, what each action was worth, and what the action taken gave up.
"""
from . import omahariver, river, solveengine as se, turn

STREET_NAMES = {'flop': 'flop', 'turn': 'turn', 'river': 'river'}
NEXT = {'flop': 'turn', 'turn': 'river'}
DEFAULT_BETS = (0.33, 0.75)
DEFAULT_RAISE = 1.0
DEFAULT_MAX_RAISES = 1
TOLERANCE = 0.04                # a default size this close (in pot fractions) to a size the hand used is not added
HONEST = ('A solve is "this street onward, heads-up, for the two ranges and the bet sizes listed". '
          'The ranges are assumptions. Change them and the answer changes.')


# --------------------------------------------------------------------------- reading the hand
def _no(reason):
    return {'solvable': False, 'reason': reason}


def _cards(player):
    cards = player.get('cards')
    return list(cards) if isinstance(cards, list) and len(cards) == 2 and all(isinstance(c, str) and len(c) == 2 and '?' not in c for c in cards) else None


def _plo_river_spot(frames):
    """True when the hand reaches a river with exactly two players left and chips behind (the PLO river solver's spot)."""
    for f in frames:
        if len(f['board']) == 5:
            live = [p for p in f['players'] if not p['folded']]
            return len(live) == 2 and all(p['stack'] > 0 for p in live)
    return False


def analyze(out, start=None):
    """Which street a hand can be solved from, and everything the solve setup needs to know about the hand.
    `start` asks for a later street than the earliest one (a smaller solve); it must be one of plan['available']."""
    record = out['record']
    if record.get('variant') != 'nlhe':
        game = record.get('variant')
        if game in omahariver.GAMES_SOLVED and _plo_river_spot(out['frames']):
            name = omahariver.GAME_NAMES[game]
            return _no(f"This is a {name} hand, and Solve this hand plays No-Limit Hold'em only (Omaha and "
                       "Dramaha hands cannot be solved here). Its river can be solved in the PLO river solver instead: "
                       "heads-up, for hands you list, with pot-limit bet sizes"
                       + (" (the pot split between the best high hand and the best eight-or-better low)." if omahariver.HILO[game] else "."))
        if game in ('td27', 'badugi', 'badacey', 'badeucy'):
            return {**_no("Nobody has a solver for this game here, so there is no solved line to show. The Draw maths panel beside "
                          "the replay has exact counts and a simulation for each draw instead."), 'no_solver': True}
        return _no(f"{out.get('variant_name', 'This game')} is not supported: the solvers play No-Limit Hold'em only "
                   "(Omaha, Dramaha, stud and draw hands cannot be solved).")
    frames = out['frames']
    first = {}
    for i, f in enumerate(frames):
        first.setdefault(f['street'].lower(), i)
    if 'flop' not in first:
        return _no('The hand ended before the flop, so there is nothing after the flop to solve.')
    cands, multiway, allin_street = [], False, None
    for street in ('flop', 'turn', 'river'):
        if street not in first:
            break
        f = frames[first[street]]
        live = [(i, p) for i, p in enumerate(f['players']) if not p['folded']]
        if len(live) > 2:
            multiway = True
            continue
        if len(live) == 2:
            if any(p['allin'] or p['stack'] <= 0 for _, p in live):
                allin_street = allin_street or street
                break
            cands.append((street, first[street], live))
    found = None
    if cands:
        found = next((c for c in cands if c[0] == start), cands[0]) if start else cands[0]
    if found is None:
        if allin_street == 'flop':
            return _no('Everyone left in was all-in before the flop: nothing is left to decide after it, so there is nothing to solve.')
        if allin_street:
            return _no(f'The last two players were all-in by the {allin_street}: nothing is left to decide, so there is nothing to solve.')
        if multiway:
            return _no('Three or more players were still in on every street the hand reached: the solvers are heads-up only.')
        return _no('The hand ended before two players were left to play a street.')
    street, at, live = found
    f = frames[at]
    n = len(f['players'])
    oop_i = next(i for i, _ in live if i == 1) if n == 2 else live[0][0]
    ip_i = next(i for i, _ in live if i != oop_i)
    stack = min(f['players'][oop_i]['stack'], f['players'][ip_i]['stack'])
    sides = {'oop': oop_i, 'ip': ip_i}
    side_of = {oop_i: 'oop', ip_i: 'ip'}
    streets = [s for s in ('flop', 'turn', 'river') if s in first and s in se._streets_from(street)]
    bounds = {s: first[s] for s in streets}
    actions, later = [], {}
    for s in streets[1:]:
        later[s] = frames[first[s]]['board'][-1]
    effective = {}
    for s in streets:
        g = frames[first[s]]
        effective[s] = min(p['stack'] for i, p in enumerate(g['players']) if i in side_of)
    for i, fr in enumerate(frames):
        d = fr.get('decision')
        if not d or fr['street'].lower() not in streets or i < at or fr.get('actor') not in side_of:
            continue
        actions.append({'frame': i, 'street': fr['street'].lower(), 'side': side_of[fr['actor']], 'kind': d['action'],
                        'amount': d['amount'] or 0, 'to_call': d['to_call']})
    pots = {s: frames[first[s]]['pot'] for s in streets}
    plan = {'solvable': True, 'street': street, 'engine': street, 'start_frame': at, 'board': list(f['board']),
            'pot': f['pot'], 'stack': stack, 'bb': record['blinds']['big'], 'title': record.get('title', ''),
            'sides': {k: {'index': v, 'name': f['players'][v]['name'], 'position': f['players'][v]['position'],
                          'cards': _cards(f['players'][v])} for k, v in sides.items()},
            'seats': [p['position'] for p in f['players']],
            'preflop': [{'position': fr['players'][fr['actor']]['position'], 'action': fr['decision']['action']}
                        for fr in frames if fr['street'] == 'Preflop' and fr.get('actor') is not None and fr.get('decision')],
            'actions': actions, 'cards': later, 'pots': pots, 'effective': effective, 'streets': streets,
            'complete': bool(out.get('complete')), 'available': [c[0] for c in cands]}
    plan['actual'] = actual_sizes(plan)
    return plan


def actual_sizes(plan):
    """For each street the hand reached: the bet and raise sizes used (as pot fractions), whether an all-in was
    used, the most raises either player made, and anything that cannot be written as a size the engines accept."""
    out = {s: {'bets': [], 'raises': [], 'allin': False, 'raise_allin': False, 'max_raises': 0, 'notes': []}
           for s in plan['streets']}
    c = {s: {'oop': 0, 'ip': 0} for s in plan['streets']}
    count = {s: {'oop': 0, 'ip': 0} for s in plan['streets']}
    for a in plan['actions']:
        s, me = a['street'], a['side']
        you = 'ip' if me == 'oop' else 'oop'
        u, cc, pot = out[s], c[s], plan['pots'][s]
        if a['kind'] == 'call':
            cc[me] += a['amount']
        elif a['kind'] in ('bet', 'raise', 'all-in'):
            to = a['amount']
            eff = plan['effective'][s]
            full = to >= eff or a['kind'] == 'all-in'
            if cc[you] == 0 and cc[me] == 0:                       # an opening bet
                if full:
                    u['allin'] = True
                else:
                    u['bets'].append(to / pot)
            else:
                count[s][me] += 1
                if full:
                    u['raise_allin'] = True
                else:
                    after = pot + 2 * cc[you]
                    u['raises'].append((to - cc[you]) / after)
            cc[me] = to
    for s, u in out.items():
        u['bets'] = _close(u['bets'])
        u['raises'] = _close(u['raises'])
        mr = max(count[s].values())
        u['max_raises'] = min(2, mr)
        if mr > 2:
            u['notes'].append(f'A player raised {mr} times on the {s}; the trees allow at most 2 raises per player, so the later raises are approximated.')
        for kind, label in (('bets', 'bet'), ('raises', 'raise')):
            lo, hi = se.SIZE_LIMITS
            if any(not lo <= x <= hi for x in u[kind]):
                u['notes'].append(f'A {s} {label} is outside {lo:.0%} to {hi:.0%} of the pot and will be approximated.')
                u[kind] = [min(hi, max(lo, x)) for x in u[kind]]
        if len(u['bets']) > se.MAX_BET_SIZES or len(u['raises']) > se.MAX_RAISE_SIZES:
            u['notes'].append(f'More than {se.MAX_RAISE_SIZES} different sizes were used on the {s}; some are approximated.')
            u['bets'], u['raises'] = u['bets'][:se.MAX_BET_SIZES], u['raises'][:se.MAX_RAISE_SIZES]
    return out


def _close(values):
    out = []
    for v in sorted(values):
        v = round(v, 6)
        if v not in out:
            out.append(v)
    return out


# --------------------------------------------------------------------------- the trees of a hand solve
def _merge(actual, defaults, limit):
    out = list(actual)
    for d in defaults:
        if len(out) >= limit:
            break
        if all(abs(d - a) >= TOLERANCE for a in out):
            out.append(d)
    return sorted(out)


def default_streets(plan, bet_defaults=DEFAULT_BETS, raise_defaults=(DEFAULT_RAISE,), max_raises=DEFAULT_MAX_RAISES):
    """The sizes of each street's tree: what the hand used, plus the alternatives (33% and 75% bets and a pot-size
    raise, one raise per player, unless told otherwise). The hand's own sizes are always kept."""
    out = {}
    for s in plan['streets']:
        a = plan['actual'][s]
        mr = max(a['max_raises'], max_raises)
        raises = _merge(a['raises'], raise_defaults if mr else (), se.MAX_RAISE_SIZES) if mr else []
        bets = _merge(a['bets'], bet_defaults, se.MAX_BET_SIZES)
        if not bets and not a['allin']:
            bets = [bet_defaults[0]]
        out[s] = {'bets': bets, 'allin': a['allin'], 'raises': raises, 'raise_allin': a['raise_allin'] and bool(mr),
                  'max_raises': mr}
        if mr and not raises and not out[s]['raise_allin']:
            out[s]['raises'] = [DEFAULT_RAISE]
    return out


def fit_streets(plan, streets, ranges=None):
    """Shrink the alternatives (never the sizes the hand used) until the trees fit the engine's node limits.
    Returns (streets, notes)."""
    notes = []
    streets = {s: dict(v) for s, v in streets.items()}
    for _ in range(40):
        spec = {'street': plan['street'], 'board': plan['board'], 'pot': plan['pot'], 'stack': plan['stack'],
                'oop': {'AA': 1}, 'ip': {'KK': 1}, 'streets': streets}
        try:
            se.estimate_trees(spec)
            return streets, notes
        except se.SpecError as exc:
            problem = str(exc)
        changed = False
        for s in reversed(plan['streets']):
            cfg, a = streets[s], plan['actual'][s]
            extra = [x for x in cfg['raises'] if x not in a['raises']]
            if cfg['max_raises'] > a['max_raises']:
                cfg['max_raises'] = a['max_raises']
                if not cfg['max_raises']:
                    cfg['raises'], cfg['raise_allin'] = [], False
                notes.append(f'The {s} raises were dropped to keep the tree inside the limits.')
                changed = True
            elif extra:
                cfg['raises'] = [x for x in cfg['raises'] if x not in extra[-1:]]
                changed = True
            else:
                extra = [x for x in cfg['bets'] if x not in a['bets']]
                if extra:
                    cfg['bets'] = [x for x in cfg['bets'] if x != extra[-1]]
                    if not cfg['bets'] and not cfg['allin']:
                        cfg['bets'] = [DEFAULT_BETS[0]]
                    changed = True
            if changed:
                break
        if not changed:
            notes.append(problem)
            return streets, notes
    return streets, notes


GUESS_COMBOS = {'river': 120, 'turn': 70, 'flop': 40}      # size of the wide default guess, per engine


def ranges_for(plan, limit=None):
    """A wide default guess for each player (clearly a guess): the best hand classes by all-in equity until the
    engine's guess size is reached, holding the actual hands when they are known."""
    from . import charts
    out = {}
    blocked = set(plan['board'])
    size = min((limit or 999) - 2, GUESS_COMBOS[plan['street']])
    for side in ('oop', 'ip'):
        rng, total = {}, 0
        for name, _, _ in charts.ranking():
            n = charts._live(name, blocked)
            if not n or total + n > size:
                continue
            rng[name] = 1
            total += n
        out[side] = force_hands(rng, plan['sides'][side]['cards'])
    return out


def force_hands(rng, cards, floor=se.RANGE_FLOOR):
    """The range with the player's actual hand in it at weight `floor` or more (stated to the person)."""
    if not cards:
        return dict(rng)
    a, b = river.card_index(cards[0]), river.card_index(cards[1])
    hi, lo = max(a, b), min(a, b)
    out = dict(rng)
    combo = river.card_name(hi) + river.card_name(lo)
    have = river.expand_range(out, [], 'range')
    weight = next((w for x, y, w, _ in have if (x, y) == (hi, lo)), 0)
    if weight < floor:
        out[combo] = floor
    return out


def fit_range(rng, board, limit, cards=None):
    """Cut a range to `limit` combos by weight (ties keep the stronger hand), then put the actual hand back.
    Returns (range, how many hand classes were dropped)."""
    from . import charts
    kept, dropped = charts.cap_range({k: v for k, v in rng.items() if len(k) <= 3}, list(board), max(1, limit - 1))
    kept.update({k: v for k, v in rng.items() if len(k) == 4})
    return force_hands(kept, cards), dropped


def suggest_ranges(plan, chart_set=None, limit=None):
    """Starting ranges for the setup step: the user's marked preflop chart set when the hand's preflop line maps
    onto it (the same `charts.prefill_ranges` and the same labels as the river and turn tools), else the default
    guess. Returns {'oop', 'ip', 'sources': {side: text}, 'notes': [...], 'limit'}."""
    from . import charts
    limit = limit or se.MAX_COMBOS[plan['street']]
    guess = ranges_for(plan, limit)
    out = {'oop': guess['oop'], 'ip': guess['ip'], 'limit': limit, 'notes': [],
           'sources': {s: 'A wide default guess. Edit it to what you think they hold.' for s in ('oop', 'ip')}}
    found = None
    if chart_set:
        try:        # one slot is kept free for the player's actual hand, which is forced in afterwards
            found = charts.prefill_ranges(chart_set, plan['preflop'], plan['seats'], plan['board'],
                                          [plan['sides']['oop']['position'], plan['sides']['ip']['position']],
                                          max(1, limit - 1))
        except (ValueError, KeyError):
            found = None
    if found and found.get('found'):
        for side in ('oop', 'ip'):
            mine = found['players'].get(plan['sides'][side]['position'])
            if not mine:
                continue
            out[side] = force_hands(mine['range'], plan['sides'][side]['cards'])
            out['sources'][side] = (mine['label'] + '. These are your own reference ranges, not solver output.')
            if mine['dropped']:
                out['notes'].append(f'{side.upper()}: ' + mine['note'])
    elif chart_set:
        out['notes'].append((found or {}).get('reason') or 'The hand\'s preflop line does not match your marked chart set.')
    for side in ('oop', 'ip'):
        if plan['sides'][side]['cards']:
            out['notes'].append(f"{plan['sides'][side]['name']}'s actual hand ({' '.join(plan['sides'][side]['cards'])}) is always in the range, "
                                f"at weight {se.RANGE_FLOOR} or the range's own weight if that is higher.")
    return out


def build_spec(plan, oop, ip, streets):
    return {'street': plan['street'], 'board': list(plan['board']), 'pot': plan['pot'], 'stack': plan['stack'],
            'oop': oop, 'ip': ip, 'streets': streets}


# --------------------------------------------------------------------------- the real line in the tree
def _tree(street, pot, stack, cfg):
    cls = turn.RiverTree if street == 'river' else turn.TurnTree
    return cls(pot, stack, cfg['bets'], cfg['allin'], cfg['raises'], cfg['raise_allin'], cfg['max_raises'])


def _match(node, act, effective):
    """(action index, exact?) for a real action at a tree node; (None, False) when the tree has nothing like it."""
    kinds = {a['type']: i for i, a in enumerate(node.actions)}
    kind = act['kind']
    if kind in ('fold', 'check', 'call'):
        return (kinds[kind], True) if kind in kinds else (None, False)
    aggressive = [i for i, a in enumerate(node.actions) if a['type'] in ('bet', 'raise')]
    if not aggressive:
        return None, False
    to = act['amount']
    full = kind == 'all-in' or to >= effective
    if full:
        allin = [i for i in aggressive if node.actions[i]['allin']]
        if allin:
            return allin[0], True
    for i in aggressive:
        a = node.actions[i]
        if not a['allin'] and abs(a['to'] - to) <= 0.51:
            return i, True
    best = min(aggressive, key=lambda i: abs(node.actions[i]['to'] - to))
    return best, False


def map_line(spec, plan):
    """Walk the real actions through the trees of `spec`. One entry per real action on the solved streets:
    {frame, street, side, steps (the way to the node where it was taken), index (the tree action it maps to),
    exact, approximate (True from the first approximated action on), status 'ok' | 'off-tree', note}."""
    spec = se.normalize(spec)
    cur, pot, stack = spec['street'], spec['pot'], spec['stack']
    tree = _tree(cur, pot, stack, spec['streets'][cur])
    node, pending, steps, out, approx, lost = tree.root, None, [], [], False, None
    for act in plan['actions']:
        row = {'frame': act['frame'], 'street': act['street'], 'side': act['side'], 'kind': act['kind'], 'amount': act['amount']}
        out.append(row)
        if lost:
            row.update(status='off-tree', note=lost, approximate=True)
            continue
        if act['street'] != cur:
            if pending is None or NEXT.get(cur) != act['street'] or pending.c[0] >= tree.stack:
                lost = 'The real line left the tree before this action.'
                row.update(status='off-tree', note=lost, approximate=True)
                continue
            pot, stack = tree.pot + 2 * pending.c[0], tree.stack - pending.c[0]
            cur = act['street']
            tree = _tree(cur, pot, stack, spec['streets'][cur])
            node, pending = tree.root, None
            steps.append({'card': plan['cards'][cur]})
        if node is None or node.player != (0 if act['side'] == 'oop' else 1):
            lost = 'The real line left the tree before this action.'
            row.update(status='off-tree', note=lost, approximate=True)
            continue
        idx, exact = _match(node, act, plan['effective'][cur])
        if idx is None:
            lost = f'The tree has no {act["kind"]} at this point, so the line is not followed from here.'
            row.update(status='off-tree', note=lost, approximate=True)
            continue
        row.update(status='ok', steps=list(steps), index=idx, exact=exact, approximate=approx, action=node.actions[idx])
        if not exact:
            tree_to = node.actions[idx]['to']
            row['note'] = (f'The real {act["kind"]} to {_n(act["amount"])} is approximated by {node.actions[idx]["label"].lower()} '
                           f'(to {_n(tree_to)}) in the tree.')
            approx = True
        steps.append({'a': idx})
        child = node.children[idx]
        if child.kind == 'd':
            node = child
        elif child.kind == 'fold':
            node, pending = None, None
            lost = 'The hand ended here.'
        else:
            node, pending = None, child
    return out


def _n(x):
    return str(int(x)) if x == int(x) else f'{x:.2f}'


def line_report(mapping):
    """What the setup step says about the real line: ('exact' | 'approximated' | 'left', sentence)."""
    taken = [m for m in mapping if m['status'] != 'off-tree' or m.get('note') != 'The hand ended here.']
    bad = [m for m in taken if m['status'] == 'off-tree']
    soft = [m for m in taken if m['status'] == 'ok' and not m['exact']]
    if bad:
        return 'left', bad[0].get('note') or 'The real line leaves the tree.'
    if soft:
        return 'approximated', ' '.join(m['note'] for m in soft) + ' The overlay is approximate from the first of these on.'
    return 'exact', 'Every real action is a branch of this tree, so the real line can be followed exactly.'


# --------------------------------------------------------------------------- the answer over the hand
def combo_index(hands, cards):
    """Index of the actual hand in a player's combo list, or None."""
    if not cards:
        return None
    a, b = river.card_index(cards[0]), river.card_index(cards[1])
    name = river.card_name(max(a, b)) + river.card_name(min(a, b))
    try:
        return hands.index(name)
    except ValueError:
        return None


def overlay(engine, spec, plan, mapping, info):
    """The solved line: one record per real decision on the solved streets, from `engine` (finalised) and the
    mapping. `info` carries the solve's status, iterations, exploitability and so on."""
    head = engine.header()
    expl_chips = head['exploitability']['chips']
    bb = plan['bb'] or 1
    decisions, first_approx, totals = [], None, {'oop': 0.0, 'ip': 0.0}
    for m in mapping:
        d = {'frame': m['frame'], 'street': m['street'], 'side': m['side'], 'kind': m['kind'], 'amount': m['amount'],
             'status': m['status'], 'approximate': bool(m.get('approximate')), 'note': m.get('note')}
        who = plan['sides'][m['side']]
        d['name'], d['position'] = who['name'], who['position']
        if m['status'] != 'ok':
            decisions.append(d)
            first_approx = d['frame'] if first_approx is None else first_approx
            continue
        view = engine.view(m['steps'])
        entry = view['entry']
        if entry is None or entry['player'] != (0 if m['side'] == 'oop' else 1):
            d.update(status='off-tree', note='The solve has no node here.')
            decisions.append(d)
            continue
        if not m.get('exact') or m.get('approximate'):
            first_approx = d['frame'] if first_approx is None else first_approx
        d.update(board=view['board'], steps=m['steps'], taken=m['index'], taken_label=m['action']['label'], exact=bool(m.get('exact')),
                 node={k: entry.get(k) for k in ('id', 'player', 'actions', 'pot', 'committed', 'reach', 'freq', 'strategy',
                                                 'action_ev', 'ev', 'weight')},
                 children=[({'end': c['end']} if 'end' in c else {'end': 'continues'}) for c in entry['children']])
        j = combo_index(head['hands'][entry['player']], who['cards'])
        if j is not None and entry.get('freq') is not None and entry['strategy'][j] is not None:
            evs = entry['action_ev'][j]
            best = max(range(len(evs)), key=lambda i: evs[i])
            give = evs[best] - evs[m['index']]
            reaches = (entry['weight'][j] or 0) > 0
            d['mine'] = {'index': j, 'hand': head['hands'][entry['player']][j], 'strategy': entry['strategy'][j],
                         'action_ev': evs, 'ev': entry['ev'][j], 'best': best, 'reaches': reaches,
                         'given_up': round(give, 4), 'given_up_bb': round(give / bb, 4),
                         'too_close': give < max(expl_chips, 1e-9) and give > 0,
                         'best_label': entry['actions'][best]['label'], 'evs_bb': [round(x / bb, 3) for x in evs]}
            if not d['approximate']:
                totals[m['side']] += max(0.0, give) / bb
        elif j is not None:
            d['mine'] = None
        decisions.append(d)
    return {'honest': HONEST, 'street': plan['street'], 'engine': spec['street'], 'bb': bb,
            'players': head['players'], 'hands': head['hands'], 'classes': head['classes'],
            'sides': {k: {'name': v['name'], 'position': v['position'], 'cards': v['cards']} for k, v in plan['sides'].items()},
            'exploitability': head['exploitability'], 'info': info, 'approximate_from': first_approx,
            'decisions': decisions, 'given_up_bb': {k: round(v, 4) for k, v in totals.items()},
            'values': head.get('values'), **({'locked': True, 'lock': head['lock'], 'lock_keys': head['lock_keys']} if head.get('locked') else {})}
