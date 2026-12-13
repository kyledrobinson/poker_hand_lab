"""Baseline opponents for PokerKit variants. These are heuristics, not solver output."""
from collections import Counter
from dataclasses import dataclass
from random import Random

from . import fasteval, fastshare, mixed, shorteval
from .contracts import Action
from .handmath import _share, stud_share
from .kuhn import KuhnGame
from .leduc import RANKS as LEDUC_RANKS
from .variants import HandSession, evaluate, is_pineapple


def live_opponents(session) -> int:
    """Players still contesting the pot besides the one to act (1 at a heads-up table)."""
    names = getattr(session, "names", None)
    return max(1, len(names) - len(session.folded) - 1) if names else 1


def draws_left(session) -> int:
    """Draws still to come in a draw game, counting the one being decided now."""
    state = session.state
    index = state.street_index or 0
    return session.variant.draws - index + 1 if state.stand_patter_or_discarder_index is not None else session.variant.draws - index


FAST_SHARES = True        # False: every bot uses the general PokerKit-evaluating code below (the reference the fast paths are tested against)


def stud_pot_share(session, seat: int, rng: Random, samples: int) -> float:
    """A stud hand's share against the up cards on the table: every other card is sampled from those nobody has seen.
    Seven-card games with a known ranking use `fastshare` (the same cards from the same generator, so the same number)."""
    state, holes, ups = session.state, session.holes, session.ups
    rivals = [i for i, live in enumerate(state.statuses) if live and i != seat]
    seen = [[c for c, up in zip(holes[i], ups[i]) if up] for i in rivals]
    dead = [c for i, live in enumerate(state.statuses) if not live for c, up in zip(holes[i], ups[i]) if up]
    kinds = fastshare.stud_kinds(session.variant) if FAST_SHARES else None
    if kinds:
        share = fastshare.stud_share(session.variant, kinds, holes[seat], seen, dead, rng, samples)
    else:
        share = stud_share(session.variant, holes[seat], seen, dead, rng, samples)
    return 1 / (len(rivals) + 1) if share is None else share


def draw_pot_share(session, seat: int, rng: Random, samples: int) -> float:
    """A draw hand's share by rollout: the other live hands are random, and every player, us included, draws the rest
    of the way by the simple rule of `mixed.keep_for_draw`. An estimate, not a solution."""
    variant, state = session.variant, session.state
    mine = list(session.holes[seat])
    rivals = [i for i, live in enumerate(state.statuses) if live and i != seat]
    rest = [c for c in session.full_deck if c not in mine]
    left = draws_left(session)
    # Every hand in the rollout is a full hand. In the middle of a draw round a player who has thrown cards and not yet been dealt the
    # replacements holds fewer; giving that rival a short random hand made the evaluator refuse it (a 400 at a six-handed Badacey table,
    # and the hand could not go on). Counting the full hand for everyone is also the fair estimate: they will hold a full hand at showdown.
    full = max([len(mine)] + [len(session.holes[i]) for i in rivals])
    if len(mine) != full:
        return 1 / (len(rivals) + 1)
    kinds = fastshare.draw_kinds(variant) if FAST_SHARES else None
    if kinds:
        return fastshare.draw_share(variant, kinds, mine, [full] * len(rivals), rest, left, rng, samples)
    size = len(mine)
    total = 0.0
    for _ in range(samples):
        pool, thrown = rng.sample(rest, len(rest)), []

        def take():
            if not pool:                                        # the discards are shuffled back in, as in the real game
                pool.extend(rng.sample(thrown, len(thrown)))
                thrown.clear()
            return pool.pop()

        hands = {"me": list(mine)}
        for n, i in enumerate(rivals):
            hands[n] = [take() for _ in range(full)]
        for round_left in range(left, 0, -1):
            out_by = {}
            for who, cards in hands.items():
                out = mixed.draw_cards(variant, cards, round_left)
                out_by[who] = out
                hands[who] = [c for c in cards if repr(c) not in out]
                thrown.extend(c for c in cards if repr(c) in out)
            for who, out in out_by.items():
                hands[who] = hands[who] + [take() for _ in out]
        total += _share({who: evaluate(variant, cards, ()) for who, cards in hands.items()}, "me")
    return total / samples


_CODES = {}


def _code(card):
    """A PokerKit card as the int fasteval ranks (cached)."""
    key = repr(card)
    value = _CODES.get(key)
    if value is None:
        value = _CODES[key] = fasteval.card(key)
    return value


def _holdem_share(variant, hole, board, rest, rng, samples, opponents, rank=fasteval.rank_hand):
    """`pot_share` for Texas Hold'em with the fast evaluator. It draws exactly the cards the general code draws (the same random
    calls) and fasteval orders hands and ties exactly as PokerKit does (tests/test_fasteval.py), so the answer is the same number,
    only sooner."""
    need_board = 5 - len(board)
    opponents = max(1, min(opponents, (len(rest) - need_board) // 2))
    mine_cards = [_code(c) for c in hole]
    board_cards = [_code(c) for c in board]
    codes = [_code(c) for c in rest]
    take = 2 * opponents + need_board
    total = 0.0
    for _ in range(samples):
        draw = [codes[i] for i in rng.sample(range(len(codes)), take)]
        full = board_cards + draw[2 * opponents:]
        mine = rank(mine_cards + full)
        beaten, tied = True, 0
        for i in range(opponents):
            other = rank(draw[2 * i:2 * i + 2] + full)
            if other > mine:
                beaten = False
                break
            if other == mine:
                tied += 1
        if beaten:
            total += 1 / (1 + tied)
    return total / samples


# ---------- Pineapple: one discard, and at most two hole cards at the showdown ----------
# The bots' discard is a simple rule of thumb, not a strategy claim. Before the flop (Pineapple) it keeps the two cards with the higher
# pre-flop point count (a Chen-style count: high cards, pairs, suited, close together). On the flop (Crazy Pineapple) it keeps the two
# cards that make the best hand with the flop, then the best draw (flush draws, straight draws), then the higher cards.
_CHEN = {12: 10.0, 11: 8.0, 10: 7.0, 9: 6.0}


def preflop_points(a: int, b: int) -> float:
    """A simple pre-flop point count of two cards given as fasteval codes (rank * 4 + suit): the higher card's points (A 10, K 8, Q 7,
    J 6, otherwise half the face value), doubled for a pair, +2 if suited, minus for gaps, +1 for a close pair of low cards. A tie goes
    to the higher cards."""
    ra, rb = a >> 2, b >> 2
    hi, lo = max(ra, rb), min(ra, rb)
    points = _CHEN.get(hi, (hi + 2) / 2) + lo * 0.01 + hi * 0.001           # the last two terms only break ties (the higher cards)
    if ra == rb:
        return max(5.0, points * 2)
    if a & 3 == b & 3:
        points += 2
    gap = hi - lo - 1
    points -= {0: 0, 1: 1, 2: 2, 3: 4}.get(gap, 5)
    if gap <= 1 and hi < 10:
        points += 1
    return points


def _straight_outs(ranks: set) -> int:
    """How many different ranks would complete a five-card straight from `ranks` (0 = deuce .. 12 = ace; the ace also plays low)."""
    outs = 0
    for extra in range(13):
        if extra in ranks:
            continue
        have = ranks | {extra}
        low = have | ({-1} if 12 in have else set())
        if any(all(r in low for r in range(start, start + 5)) for start in range(-1, 9)):
            outs += 1
    return outs


def _flop_key(pair, flop):
    """Sort key of a two-card holding with a flop (codes): the made hand's type, then its ranks, then the draws, then the pre-flop count."""
    made = fasteval.rank_hand(list(pair) + list(flop))
    cards = list(pair) + list(flop)
    suits = Counter(c & 3 for c in cards)
    flush_draw = 9 if max(suits.values()) == 4 else 0
    straight = 4 * _straight_outs({c >> 2 for c in cards}) if made >> 20 < 4 else 0
    category = made >> 20
    return (category, made if category else 0, flush_draw + straight, preflop_points(*pair))


def discard_choice(variant, cards, board=()):
    """The card a bot throws from three: the one not in the best two-card holding by the rule above. `cards` and `board` are fasteval
    codes. Returns the index (0 to 2) of the card to discard."""
    pairs = [(i, tuple(c for j, c in enumerate(cards) if j != i)) for i in range(3)]
    if variant.discard_at == 2 and len(board) >= 3:
        keep = max(pairs, key=lambda p: _flop_key(p[1], board[:3]))
    else:
        keep = max(pairs, key=lambda p: preflop_points(*p[1]))
    return keep[0]


def pineapple_discard(session, seat):
    """The card (as text) the built-in rule throws away from `seat`'s three hole cards."""
    hole = session.holes[seat]
    board = [_code(c) for c in session.board]
    return [repr(hole[discard_choice(session.variant, [_code(c) for c in hole], board)])]


def _best_two_of_three(cards, full):
    """The best hand (a fasteval rank) that uses at most two of three hole cards with a full board."""
    return max(fasteval.rank_hand([cards[i], cards[j]] + full) for i, j in ((0, 1), (0, 2), (1, 2)))


def own_discards(session, seat):
    """The cards `seat` has thrown away so far, as fasteval codes (the seat knows them, so they cannot come again)."""
    if hasattr(session, "events"):
        return [_code_of(c) for e in session.events if e["t"] == "draw" and e["p"] == seat for c in e["discard"]]
    name = session.names[seat]
    return [_code_of(c) for a in getattr(session, "log", []) if a["player"] == name and a["action"] == "draw" for c in a.get("discard", [])]


def _code_of(text):
    value = _CODES.get(text)
    if value is None:
        value = _CODES[text] = fasteval.card(text)
    return value


def pineapple_share(session, seat, rng, samples, opponents=1, rule_rivals=True):
    """Monte Carlo share of the pot of a Pineapple hand against `opponents` other hands (an estimate, nothing solved). What `seat`
    holds is counted as the rules count it:

    * Lazy Pineapple: three cards, at most two used at the showdown (the best of the three two-card subsets with the board), against
      rivals who also hold three random cards;
    * Pineapple and Crazy Pineapple: the hand is two cards. With three cards still in hand (the discard is to come) it is the two cards
      the bots' discard rule keeps. A rival's two cards are three random cards reduced by the same rule (`rule_rivals`), or just
      two random cards.

    Returns None when the hand is not in a state that this can count (no hole cards)."""
    variant = session.variant
    hole = session.holes[seat]
    if not hole:
        return None
    board = [_code(c) for c in session.board]
    mine = [_code(c) for c in hole]
    known = set(mine) | set(board) | set(own_discards(session, seat))
    rest = [c for c in range(52) if c not in known]
    need = 5 - len(board)
    lazy = variant.use_at_most > 0
    if not lazy and len(mine) == 3:
        mine = [c for j, c in enumerate(mine) if j != discard_choice(variant, mine, board)]
    held = 3 if lazy or rule_rivals else 2
    opponents = max(1, min(opponents, (len(rest) - need) // held))
    take = held * opponents + need
    if take > len(rest):
        return None
    total = 0.0
    for _ in range(samples):
        draw = rng.sample(rest, take)
        runout = board + draw[held * opponents:]
        if lazy:
            score = _best_two_of_three(mine, runout)
        else:
            score = fasteval.rank_hand(mine + runout)
        beaten, tied = True, 0
        for i in range(opponents):
            cards = draw[i * held:(i + 1) * held]
            if lazy:
                other = _best_two_of_three(cards, runout)
            else:
                if held == 3:
                    # a rival who discards before the flop does it blind, and one who discards on the flop sees the first three board cards
                    cards = [c for j, c in enumerate(cards) if j != discard_choice(variant, cards, board if variant.discard_at == 2 else [])]
                other = fasteval.rank_hand(cards + runout)
            if other > score:
                beaten = False
                break
            if other == score:
                tied += 1
        if beaten:
            total += 1 / (1 + tied)
    return total / samples


def study_share(session, seat, rng, samples, opponents=1):
    """The pot share the Play tab shows as "equity against random hands": `pot_share` for the other games. For Pineapple it is shown only
    when it is a real number for the cards held: Lazy Pineapple (three cards, at most two used) and, once the discard is done, Pineapple
    and Crazy Pineapple against random two-card hands. While a discard is still to come it is None, never a two-card Hold'em number."""
    if not is_pineapple(session.variant):
        return pot_share(session, seat, rng, samples, opponents)
    if session.variant.discard_at and len(session.holes[seat]) > 2:
        return None
    return pineapple_share(session, seat, rng, samples, opponents, rule_rivals=False)


STUDY_NOTE_PINEAPPLE = ("No equity figure while a discard is still to come: your hand is not two cards yet, and a Hold'em number for "
                        "three cards would be wrong. It appears after everyone has discarded.")


def pot_share(session, seat: int, rng: Random, samples: int = 40, opponents: int = 1) -> float:
    """Monte Carlo estimate of the share of the pot `seat` wins against `opponents` random hands.
    Future draws (Dramaha) are ignored, so this is a rough guide. Stud games sample against the visible up cards;
    draw games roll the draws out by a simple rule."""
    family = mixed.family_of(session.variant)
    if is_pineapple(session.variant):                # the bots' own estimate (see pineapple_share)
        share = pineapple_share(session, seat, rng, samples, opponents)
        return 1 / (opponents + 1) if share is None else share
    if family == "stud":
        return stud_pot_share(session, seat, rng, samples)
    if family == "draw":
        return draw_pot_share(session, seat, rng, samples)
    variant = session.variant
    hole, board = session.holes[seat], session.board
    known = set(hole) | set(board)
    rest = [c for c in session.full_deck if c not in known]
    if variant.key in ("nlhe", "lhe"):
        return _holdem_share(variant, hole, board, rest, rng, samples, opponents)
    if variant.short and FAST_SHARES:                # Short Deck: its own 36-card ranking (shorteval), never the 52-card one
        return _holdem_share(variant, hole, board, rest, rng, samples, opponents, shorteval.rank_hand)
    kinds = fastshare.omaha_kinds(variant) if FAST_SHARES else None
    if kinds:
        return fastshare.omaha_share(variant, kinds, hole, board, rest, rng, samples, opponents)
    need_board = variant.board_cards - len(board)
    size = variant.hole_cards
    opponents = max(1, min(opponents, (len(rest) - need_board) // size))
    total = 0.0
    for _ in range(samples):
        draw = rng.sample(rest, size * opponents + need_board)
        full = board + draw[size * opponents:]
        mine = evaluate(variant, hole, full)
        others = [evaluate(variant, draw[i * size:(i + 1) * size], full) for i in range(opponents)]
        live = [i for i in range(len(mine)) if mine[i] is not None or any(o[i] is not None for o in others)]
        for i in live:
            if mine[i] is None:
                continue
            rivals = [o[i] for o in others if o[i] is not None]
            best = max(rivals) if rivals else None
            if best is None or mine[i] > best:
                total += 1 / len(live)
            elif mine[i] == best:
                total += 1 / (1 + sum(r == best for r in rivals)) / len(live)
    return total / samples


def _preset(legal, label):
    presets = legal["raise"]["presets"]
    return next((p["to"] for p in presets if p["label"] == label), presets[-1]["to"])


def _open_stud(legal, strong, rng, chance=1.0):
    """The forced opening of a stud hand: bring it in, or complete the bet with a strong hand."""
    if legal.get("raise") and strong and rng.random() < chance:
        return {"kind": "raise", "to": legal["raise"]["min"]}
    return {"kind": "call"}


class RandomTableAgent:
    name = "random"

    def act(self, session: HandSession, seat: int, rng: Random) -> dict:
        legal = session.legal()
        if legal["kind"] == "draw":
            cards = [repr(c) for c in session.holes[seat]]
            return {"kind": "draw", "discard": rng.sample(cards, legal.get("min") or rng.randint(0, min(3, legal["max"])))}
        if legal.get("bring_in"):
            return _open_stud(legal, True, rng, 0.3)
        roll = rng.random()
        if legal["raise"] and roll < 0.3:
            return {"kind": "raise", "to": rng.choice(legal["raise"]["presets"])["to"]}
        if legal["fold"] and roll > 0.8:
            return {"kind": "fold"}
        return {"kind": "call"}


class EquityTableAgent:
    """Bets and calls according to estimated pot share and pot odds, with occasional bluffs."""
    name = "equity"

    def __init__(self, samples: int = 40):
        self.samples = samples                        # boards sampled per decision; fewer is faster and noisier

    def act(self, session: HandSession, seat: int, rng: Random) -> dict:
        legal = session.legal()
        if legal["kind"] == "draw":
            return {"kind": "draw", "discard": self.discards(session, seat)}
        rivals = live_opponents(session)
        share = pot_share(session, seat, rng, self.samples, rivals)
        fair = 1 / (rivals + 1)                       # an average hand's share against this many players
        if legal.get("bring_in"):
            return _open_stud(legal, share > fair + (1 - fair) * 0.36, rng, 0.7)
        strong = fair + (1 - fair) * 0.36             # 0.68 heads-up, lower with more players in
        good = fair + (1 - fair) * 0.24               # 0.62 heads-up
        decent = fair + (1 - fair) * 0.04             # 0.52 heads-up
        call, pot = legal["call"], session.pot
        raising = legal["raise"]
        if call > 0:
            odds = call / (pot + call)
            if raising and share > strong and rng.random() < 0.7:
                return {"kind": "raise", "to": _preset(legal, "Pot")}
            if share > odds + 0.04:
                return {"kind": "call"}
            if raising and rng.random() < 0.04 / rivals:
                return {"kind": "raise", "to": _preset(legal, "Min")}
            return {"kind": "fold"}
        if raising and (share > good or rng.random() < 0.1 / rivals):
            return {"kind": "raise", "to": _preset(legal, "¾ pot")}
        if raising and share > decent and rng.random() < 0.5:
            return {"kind": "raise", "to": _preset(legal, "½ pot")}
        return {"kind": "call"}

    @staticmethod
    def discards(session: HandSession, seat: int):
        """Keep made pairs or better; otherwise a four-flush; otherwise the two highest cards.
        The badugi and low draw games keep the best badugi subset instead (`mixed.keep_for_draw`)."""
        if mixed.family_of(session.variant) == "draw":
            return mixed.draw_cards(session.variant, session.holes[seat], draws_left(session))
        if session.variant.discard_at:               # Pineapple: one card goes, by the rule above
            return pineapple_discard(session, seat)
        cards = session.holes[seat]
        ranks = Counter(c.rank for c in cards)
        keep = [c for c in cards if ranks[c.rank] > 1]
        if not keep:
            suit, count = Counter(c.suit for c in cards).most_common(1)[0]
            if count >= 4:
                keep = [c for c in cards if c.suit == suit]
            else:
                order = "23456789TJQKA"
                keep = sorted(cards, key=lambda c: order.index(c.rank.value))[-2:]
        return [repr(c) for c in cards if c not in keep]


@dataclass(frozen=True)
class Knobs:
    """The few numbers that make one playing style. Thresholds are written as a fraction of the way from a
    fair share of the pot (1 / players) up to a certain win, so they mean the same at any table size."""
    floor: float        # share needed to open or call at all
    margin: float       # extra share over the pot odds needed to call a bet
    stubborn: float     # chance of calling a small bet it would otherwise fold
    raise_at: float     # share needed before it value-bets when it could check
    aggression: float   # chance of betting once it has that share
    reraise: float      # chance of raising over a bet with a strong share
    bluff: float        # chance of raising with a weak share
    size: str           # preset for value bets: "Min", "½ pot", "¾ pot", "Pot"
    bluff_size: str     # preset for bluffs
    shove: float        # chance of going all in whenever raising is possible


@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    about: str
    knobs: Knobs = None


PROFILES = (
    Profile("balanced", "Steady regular", "Bets its good hands, calls when the price is right, bluffs now and then. The default opponent."),
    Profile("tag", "Tight-aggressive", "Plays fewer hands, and bets and raises the ones it plays.",
            Knobs(floor=0.10, margin=0.05, stubborn=0.0, raise_at=0.16, aggression=0.85, reraise=0.6,
                  bluff=0.05, size="¾ pot", bluff_size="½ pot", shove=0.0)),
    Profile("lag", "Loose-aggressive", "Plays many hands, bets and raises often, and bluffs more.",
            Knobs(floor=-0.35, margin=0.0, stubborn=0.10, raise_at=-0.2, aggression=0.85, reraise=0.5,
                  bluff=0.4, size="¾ pot", bluff_size="¾ pot", shove=0.02)),
    Profile("maniac", "Maniac", "Raises almost anything, with big sizes and a lot of bluffs.",
            Knobs(floor=-0.5, margin=-0.05, stubborn=0.2, raise_at=-0.4, aggression=0.9, reraise=0.7,
                  bluff=0.6, size="Pot", bluff_size="Pot", shove=0.06)),
    Profile("kamikaze", "Kamikaze", "Shoves all in very often, before and after the flop.",
            Knobs(floor=-0.1, margin=0.0, stubborn=0.1, raise_at=0.0, aggression=0.5, reraise=0.5,
                  bluff=0.3, size="Pot", bluff_size="Pot", shove=0.55)),
    Profile("tight", "Tight-passive (rock)", "Few hands, mostly checks and calls, and rarely raises without a big hand.",
            Knobs(floor=0.14, margin=0.05, stubborn=0.0, raise_at=0.36, aggression=0.35, reraise=0.2,
                  bluff=0.0, size="½ pot", bluff_size="Min", shove=0.0)),
    Profile("nit", "Nit", "Folds nearly everything and continues only with very strong hands, betting small.",
            Knobs(floor=0.38, margin=0.08, stubborn=0.0, raise_at=0.42, aggression=0.5, reraise=0.3,
                  bluff=0.0, size="Min", bluff_size="Min", shove=0.0)),
    Profile("fish", "Calling station (fish)", "Plays most hands, calls too much, and rarely raises or folds to small bets.",
            Knobs(floor=-0.5, margin=-0.3, stubborn=0.9, raise_at=0.1, aggression=0.1, reraise=0.05,
                  bluff=0.01, size="½ pot", bluff_size="Min", shove=0.0)),
    Profile("tilt", "On tilt", "Plays like the steady regular until it loses a pot, then for the next 3 hands plays like the maniac."),
    Profile("random", "Random", "Acts at random: bets, folds and calls without looking at its cards."),
)
PROFILE_BY_KEY = {p.key: p for p in PROFILES}
PROFILE_BY_KEY["equity"] = PROFILE_BY_KEY["balanced"]          # the old name keeps working
TILT_HANDS = 3
MIXED_POOL = ("balanced", "tag", "lag", "maniac", "kamikaze", "tight", "nit", "fish")


def profile_catalog():
    return [{"key": p.key, "label": p.label, "about": p.about, "needs_table": p.key == "tilt"} for p in PROFILES]


def style_label(key):
    return PROFILE_BY_KEY[key].label


class StyleAgent:
    """A hand-tuned rule bot that imitates a playing style. It reads the same pot-share estimate and pot
    odds as the steady bot and bends them with its profile's knobs. It is not a model of real players."""

    def __init__(self, profile, samples: int = 40, noise: float = 0.0, slip: float = 0.0):
        profile = PROFILE_BY_KEY[profile] if type(profile) is str else profile
        if profile.knobs is None:
            raise ValueError(f"{profile.key} is not a knob-driven profile")
        self.profile, self.knobs, self.name, self.samples = profile, profile.knobs, profile.key, samples
        self.noise, self.slip = noise, slip           # Skill: the error added to its hand estimate, and how often it picks a bet size at random

    def act(self, session: HandSession, seat: int, rng: Random) -> dict:
        legal, k = session.legal(), self.knobs
        if legal["kind"] == "draw":
            if self.slip and rng.random() < self.slip / 2:
                cards = [repr(c) for c in session.holes[seat]]
                return {"kind": "draw", "discard": rng.sample(cards, legal.get("min") or rng.randint(0, min(2, len(cards), legal["max"])))}
            return {"kind": "draw", "discard": EquityTableAgent.discards(session, seat)}
        rivals = live_opponents(session)
        share = pot_share(session, seat, rng, self.samples, rivals)
        if self.noise:                                # a less skilled bot misjudges its hand by a random amount
            share = min(1.0, max(0.0, share + rng.gauss(0, self.noise)))
        fair = 1 / (rivals + 1)
        at = lambda t: fair + (1 - fair) * t
        call, pot, raising = legal["call"], session.pot, legal["raise"]
        if legal.get("bring_in"):
            return _open_stud(legal, share > at(k.raise_at), rng, k.aggression)
        shove = lambda: {"kind": "raise", "to": raising["max"]}

        def size(label):
            if self.slip and rng.random() < self.slip:        # a mis-sized bet: any of the presets, not the intended one
                return {"kind": "raise", "to": rng.choice(raising["presets"])["to"]}
            return {"kind": "raise", "to": _preset(legal, label)}
        if raising and k.shove and rng.random() < k.shove:
            return shove()
        if call > 0:
            odds = call / (pot + call)
            if raising and share > at(max(k.raise_at, 0.2)) and rng.random() < k.reraise:
                return size(k.size)
            if share > max(at(k.floor), odds + k.margin):
                return {"kind": "call"}
            if k.stubborn and rng.random() < k.stubborn * (1.0 if odds < 0.3 else 0.6):
                return {"kind": "call"}
            if raising and rng.random() < k.bluff / rivals / 2:
                return size(k.bluff_size)
            return {"kind": "fold"}
        if raising and share > at(k.raise_at) and rng.random() < k.aggression:
            return size(k.size)
        if raising and rng.random() < k.bluff / rivals:
            return size(k.bluff_size)
        return {"kind": "call"}


# ---------- per-seat tuning: six sliders on top of a style ----------
SLIDER_KEYS = ("tightness", "aggression", "bluffing", "stubbornness", "shove", "skill")
PACE_DEFAULT = 50             # the Pace of a seat on a chess clock: 0 fast .. 100 slow (see botclock.py)
SKILL_DEFAULT = 70            # the skill every preset has: 40 random boards per decision and no added error
SLIDERS = (
    ("tightness", "Tightness", "How few hands it plays: low plays almost anything, high folds all but the best."),
    ("aggression", "Aggression", "How often it bets or raises when it could check or call."),
    ("bluffing", "Bluffing", "How often it bets or raises with a weak hand."),
    ("stubbornness", "Stubbornness", "How often it calls without the odds for it."),
    ("shove", "Shove tendency", "How often it goes all in whenever it could raise."),
    ("skill", "Skill", "How accurately it judges its hand: more or fewer random boards per decision, and an error added to its estimate."),
)
# Knob = base value + (slider change from the base style) * scale; the sliders of a style are its knobs read back through these.
_RANGES = {"tightness": 1.3, "aggression": 1.0, "bluffing": 0.6, "stubbornness": 0.9, "shove": 0.55}
BALANCED_KNOBS = Knobs(floor=-0.5, margin=0.04, stubborn=0.0, raise_at=0.24, aggression=0.9, reraise=0.7,
                       bluff=0.09, size="¾ pot", bluff_size="Min", shove=0.0)


def _clamp(value, low, high):
    return max(low, min(high, value))


def base_knobs(key):
    """The knobs a style has. The steady regular, the tilt style and random are not built from knobs; a custom seat that starts
    from one of them starts from `BALANCED_KNOBS`, which only approximates the steady regular."""
    profile = PROFILE_BY_KEY.get(key)
    return profile.knobs if profile is not None and profile.knobs is not None else BALANCED_KNOBS


def preset_sliders(key):
    """The slider values (0 to 100) that read a style's knobs; skill is the default one."""
    k = base_knobs(key)
    return {"tightness": round(_clamp((k.floor + 0.8) / 1.3, 0, 1) * 100), "aggression": round(_clamp(k.aggression, 0, 1) * 100),
            "bluffing": round(_clamp(k.bluff / 0.6, 0, 1) * 100), "stubbornness": round(_clamp(k.stubborn / 0.9, 0, 1) * 100),
            "shove": round(_clamp(k.shove / 0.55, 0, 1) * 100), "skill": SKILL_DEFAULT}


def skill_effects(skill):
    """What a skill level does: random boards per decision, the error (standard deviation, in share of the pot) added to its hand
    estimate, and the chance that a bet or raise is sized at random instead of as intended."""
    if skill <= SKILL_DEFAULT:
        u = skill / SKILL_DEFAULT
        return {"samples": round(3 + 37 * u), "noise": round(0.15 * (1 - u), 4), "slip": round(0.35 * (1 - u), 4)}
    return {"samples": 40 + round(40 * (skill - SKILL_DEFAULT) / (100 - SKILL_DEFAULT)), "noise": 0.0, "slip": 0.0}


def skill_text(skill):
    e = skill_effects(skill)
    if not e["noise"]:
        return f"Skill {skill}: looks at {e['samples']} random boards per decision, no added error, bets the size it means to."
    return (f"Skill {skill}: looks at {e['samples']} random boards per decision (a skill of {SKILL_DEFAULT} looks at 40), adds an error of about "
            f"{e['noise']:.2f} to its hand estimate, and picks a bet size at random {round(e['slip'] * 100)}% of the time.")


def knobs_for(base, sliders):
    """The knobs of a custom seat: the base style's, moved by how far each slider is from that style's own."""
    k, was = base_knobs(base), preset_sliders(base)
    moved = {key: (sliders[key] - was[key]) / 100 * _RANGES[key] for key in _RANGES}
    return Knobs(floor=round(k.floor + moved["tightness"], 4), margin=round(k.margin + moved["tightness"] * 0.15, 4),
                 stubborn=round(_clamp(k.stubborn + moved["stubbornness"], 0, 1), 4),
                 raise_at=round(k.raise_at + moved["tightness"], 4),
                 aggression=round(_clamp(k.aggression + moved["aggression"], 0, 1), 4),
                 reraise=round(_clamp(k.reraise + moved["aggression"] * 0.8, 0, 1), 4),
                 bluff=round(_clamp(k.bluff + moved["bluffing"], 0, 1), 4), size=k.size, bluff_size=k.bluff_size,
                 shove=round(_clamp(k.shove + moved["shove"], 0, 1), 4))


def parse_setup(value, base="balanced"):
    """A seat setup from a request: {base: a style key, sliders: {six numbers 0 to 100}}. Returns the canonical setup
    {style, base, sliders, custom, label, knobs}: a setup whose sliders are exactly its base style's is that style, any other is
    "custom". Raises ValueError with a plain message."""
    if value is None:
        value = {}
    if type(value) is not dict:
        raise ValueError("A seat setup must be an object with a style and sliders")
    base = value.get("base", base)
    if type(base) is not str or base not in PROFILE_BY_KEY:
        raise ValueError("Unknown opponent style")
    base = PROFILE_BY_KEY[base].key
    sliders = dict(preset_sliders(base))
    given = value.get("sliders")
    if given is not None:
        if type(given) is not dict or set(given) - set(SLIDER_KEYS):
            raise ValueError("The sliders are: " + ", ".join(SLIDER_KEYS))
        for key, number in given.items():
            if type(number) is not int or not 0 <= number <= 100:
                raise ValueError(f"The {key} slider must be a whole number from 0 to 100")
            sliders[key] = number
    custom = sliders != preset_sliders(base)
    knobs = knobs_for(base, sliders)
    pace = value.get("pace", PACE_DEFAULT)          # how slowly it thinks on a chess clock (botclock.py); never makes a seat "custom"
    if type(pace) is not int or isinstance(pace, bool) or not 0 <= pace <= 100:
        raise ValueError("The pace must be a whole number from 0 to 100")
    return {"style": "custom" if custom else base, "base": base, "sliders": sliders, "custom": custom, "pace": pace,
            "label": "Custom" if custom else PROFILE_BY_KEY[base].label,
            "knobs": {f: getattr(knobs, f) for f in knobs.__dataclass_fields__}, "skill": skill_effects(sliders["skill"])}


def random_setup(seed, count=0):
    """A random personality drawn from the seed: every slider except skill is set at random, skill stays at the default."""
    rng = Random(seed * 104729 + count * 7919 + 11)
    sliders = {key: rng.randint(0, 100) for key in SLIDER_KEYS if key != "skill"}
    sliders["shove"] = min(sliders["shove"], rng.randint(0, 40))             # shoving every hand is rare, even for a random personality
    sliders["skill"] = SKILL_DEFAULT
    return parse_setup({"base": "balanced", "sliders": sliders})


def slider_catalog():
    return [{"key": k, "label": label, "about": about} for k, label, about in SLIDERS]


def make_tuned_agent(setup, samples: int = 40):
    """The agent for a setup (see `parse_setup`). `samples` is the table's usual boards per decision (40): skill scales it."""
    if not setup["custom"]:
        return None
    effects = setup["skill"]
    k = knobs_for(setup["base"], setup["sliders"])
    profile = Profile("custom", "Custom", "A style adjusted with the seat sliders.", k)
    return StyleAgent(profile, max(2, round(effects["samples"] * samples / 40)), effects["noise"], effects["slip"])


class TiltAgent:
    """The steady bot, or the maniac while `tilting`. Both read the same random numbers, so with no
    tilt this plays exactly like the steady bot and while tilting exactly like the maniac."""
    name = "tilt"

    def __init__(self, tilting: bool = False, samples: int = 40):
        self.tilting = bool(tilting)
        self.inner = StyleAgent("maniac", samples) if self.tilting else EquityTableAgent(samples)

    def act(self, session, seat, rng):
        return self.inner.act(session, seat, rng)


def make_agent(key, tilting: bool = False, samples: int = 40):
    """The table agent for a profile key (or the old `equity` / `random` names)."""
    if key not in PROFILE_BY_KEY:
        raise ValueError("Unknown opponent profile")
    key = PROFILE_BY_KEY[key].key
    if key == "random":
        return RandomTableAgent()
    if key == "balanced":
        return EquityTableAgent(samples)
    if key == "tilt":
        return TiltAgent(tilting, samples)
    return StyleAgent(key, samples)


def mixed_styles(seed: int, count: int):
    """A profile key per seat for a mixed table, drawn from the seed alone."""
    rng = Random(seed * 7919 + 13)
    return [rng.choice(MIXED_POOL) for _ in range(count)]


class ResearchBridgeAgent:
    """Lets a research agent (rule-based or a trained policy) play Kuhn or Leduc at the PokerKit
    table. The research engine is replayed alongside PokerKit, so the two must agree on every
    action; a mismatch raises instead of guessing."""

    def __init__(self, agent, game):
        self.agent, self.game, self.name = agent, game, agent.name

    def act(self, session: HandSession, seat: int, rng: Random) -> dict:
        ranks = [session.holes[0][0].rank.value, session.holes[1][0].rank.value]
        deal = tuple(ranks)
        if self.game.name == "leduc":
            board = (session.board[0].rank.value if session.board
                     else next(r for r in LEDUC_RANKS if ranks.count(r) < 2))
            deal += (board,)
        state = self.game.restore(deal)
        for kind in session.research_history:
            state = state.apply(Action(kind))
        observation = state.observe()
        legal = session.legal()
        if observation.player != seat or bool(legal["fold"]) != any(a.kind == "fold" for a in observation.legal_actions):
            raise RuntimeError("Research engine and PokerKit disagree about this decision")
        choice = self.agent.act(observation, rng).kind
        if choice in ("bet", "raise"):
            return {"kind": "raise", "to": legal["raise"]["min"]}
        return {"kind": "fold" if choice == "fold" else "call"}


def KuhnBridgeAgent(agent):
    return ResearchBridgeAgent(agent, KuhnGame())


def play_out(session: HandSession, agents, rngs) -> None:
    """Run a hand to the end with an agent in each seat."""
    while not session.terminal:
        seat = session.to_act
        session.act(seat, agents[seat].act(session, seat, rngs[seat]))
