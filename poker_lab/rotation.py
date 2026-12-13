"""Mixed-game rotations for a table on the Play tab: HORSE, the 8-game, HOSE, an Omaha mix, a draw mix, a custom list and
dealer's choice.

This module is pure: no files, no clock, no randomness except the seeded picks of a bot dealer. It says WHICH game the next
hand is and at WHAT stakes; dealing the hand, the chips, the bots and the records stay in `ringplay.py` (`RotationTable`).

A rotation is an ordered list of entries (a game, its betting structure and a stakes multiplier) and a change rule:

* ``hands``   the game changes after every N hands (default 8);
* ``orbit``   it changes when the button is back where the block began (see `orbit_done`);
* ``dealer``  the player on the button names the game: for the next hand, or (scope ``orbit``) for the whole next orbit.

Stakes. One base stake `B` (a whole number, a multiple of 4 so that every game gets whole chips). In a mix with a limit game `B`
is the small bet: Limit Hold'em and Omaha Hi-Lo have a big blind of `B` (the small bet) and a small blind of `B/2`, stud has an
ante of `B/4`, a bring-in of `B/2` and a small bet of `B`, a draw game has blinds `B/2` and `B`. The big-bet games (no-limit and
pot-limit) of such a mix play at a stated fraction `f` of that: a big blind of `f * B` and a small blind half of it. The default
`f = 1/2` is the usual 8-game way: blinds of 1/4 and 1/2 of the small bet. A mix with no limit game at all (the Omaha mix) has
nothing to scale against: `B` is its big blind. Every number a game needs is derived here from `B` for each hand.
"""
import hashlib
import json
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from random import Random

from .variants import VARIANTS, deck_of

CHANGE_RULES = ("hands", "orbit", "dealer")
RULE_NAMES = {"hands": "Every N hands", "orbit": "Every orbit of the button", "dealer": "Dealer's choice"}
SCOPES = ("hand", "orbit")                       # dealer's choice: a pick holds for one hand, or for one orbit
DEFAULT_HANDS = 8
HANDS_RANGE = (1, 100)                           # the hands of a block: the mix's number, or a slot's own
ORBITS_RANGE = (1, 10)                           # orbits of the button in a block, when each slot has its own number
CONCEPT_PREFIX = "concept:"                      # a game saved from the Design tab is named "concept:<library id>" in a mix
BIG_FRACTIONS = ("1/4", "1/2", "1")              # blinds of a no-limit or pot-limit game in a mix with limit games, against the small bet
DEFAULT_BIG_FRACTION = "1/2"
DEFAULT_BASE = 4                                 # the small bet of a limit mix (a stud ante of 1, bring-in 2, bets 4 and 8)
BASE_RANGE = (4, 1000)
DEFAULT_STACK = 100                              # in units of the base stake
STACK_RANGE = (10, 500)
MAX_GAMES = 32                                   # every shipped game (27 now) fits in one custom mix

# What a preset plays, in order. Games are variant keys; the betting structure of each is the variant's own.
PRESETS = {
    "horse": ("HORSE", ("lhe", "lo8", "razz", "stud", "stud8"),
              "Hold'em, Omaha Hi-Lo, Razz, Seven-Card Stud and Stud Hi-Lo, all fixed-limit."),
    "eight": ("8-game", ("td27", "lhe", "lo8", "razz", "stud", "stud8", "nlhe", "plo"),
              "2-7 Triple Draw, Limit Hold'em, Limit Omaha Hi-Lo, Razz, Stud, Stud Hi-Lo, then No-Limit Hold'em and Pot-Limit Omaha "
              "at a fraction of the limit stakes."),
    "hose": ("HOSE", ("lhe", "lo8", "stud", "stud8"),
             "HORSE without Razz: Limit Hold'em, Limit Omaha Hi-Lo, Seven-Card Stud and Stud Hi-Lo."),
    "omaha": ("Omaha mix", ("plo", "plo5", "plo6", "plo8", "bigo"),
              "Pot-Limit Omaha with four, five and six cards, then the two hi-lo versions."),
    "draw": ("Draw mix", ("badugi", "badacey", "badeucy", "td27"),
             "Badugi, Badacey, Badeucy and 2-7 Triple Draw: every game has three draws."),
    "dealer": ("Dealer's choice", None, "The player on the button names the game. Every game the table size allows is on offer."),
    "custom": ("Custom mix", None, "Pick the games and their order."),
}
PRESET_ORDER = ("horse", "eight", "hose", "omaha", "draw", "dealer", "custom")
DEFAULT_RULE = {"dealer": "dealer"}              # the rule a preset starts with (the others start with every N hands)


class RotationError(ValueError):
    """A rotation the request asked for that cannot be run; the web layer reports the text."""


class GameMissing(RotationError):
    """A game of a mix that is no longer there (a game key this copy does not know, a designed game that was deleted or no longer
    qualifies). `label` is how the person knows it."""

    def __init__(self, label, message=None):
        super().__init__(message or f"This mix uses a game that is no longer available: {label}")
        self.label = label


def mixable():
    """Every game a custom mix or dealer's choice may use: the PokerKit games of the Play tab (not Kuhn or Leduc)."""
    return [k for k, v in VARIANTS.items() if not v.research]


# ---------- table sizes ----------
def cards_needed(variant, count):
    return variant.hole_cards * count * (2 if variant.draw_after_flop else 1) + variant.board_cards


def _variant(item):
    """The Variant of a game key, or of an Entry (which carries its own: a designed game is not in VARIANTS)."""
    return item.variant if isinstance(item, Entry) else VARIANTS[item]


def game_sizes(key):
    """The table sizes a game can seat at a ring table, heads-up included (every game plays heads-up there). A board game
    needs every player's cards and the board from one deck of 52; a stud or draw game has its own list (see variants.py).
    `key` may be an Entry: a designed game seats what its own cards allow (the burn cards and a draw's replacements count)."""
    if isinstance(key, Entry) and key.concept is not None:
        return _concept_sizes(key)
    v = _variant(key)
    if v.family != "board":
        return tuple(sorted({2, *v.table_sizes}))
    return tuple(n for n in range(2, 10) if cards_needed(v, n) <= len(deck_of(v)))


def _concept_sizes(entry):
    v = entry.variant
    if v.family != "board":
        return tuple(sorted({2, *v.table_sizes}))
    from . import concepts
    concept = json.loads(entry.concept[3])
    return tuple(n for n in range(2, 10) if sum(concepts.cards_needed({**concept, "players": n})) <= 52)


def rotation_sizes(keys):
    """The sizes every game of the list can seat (keys, or entries)."""
    keys = list(keys)
    if not keys:
        return ()
    out = set(game_sizes(keys[0]))
    for key in keys[1:]:
        out &= set(game_sizes(key))
    return tuple(sorted(out))


def sizes_note(keys):
    """One line saying which sizes the mix offers and why it stops there."""
    keys = list(dict.fromkeys(keys))
    sizes = rotation_sizes(keys)
    if not sizes:
        return "No table size suits every game in this list."
    top = max(sizes)
    stops = [_variant(k).name for k in keys if max(game_sizes(k)) == top]
    ceiling = max(game_sizes(k)[-1] for k in keys)
    span = f"{sizes[0]} to {top}" if len(sizes) > 1 else str(top)
    if top == ceiling and len(keys) > 1 and len(stops) == len(keys):
        return f"{span} players: every game in this mix seats that many."
    return f"{span} players: {_join(stops)} seat{'s' if len(stops) == 1 else ''} up to {top} here, so the whole mix does."


def _join(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def pool_for(count):
    """Dealer's choice with the default list: every game that can be dealt to `count` players."""
    return [k for k in mixable() if count in game_sizes(k)]


def preset_sizes(preset, games=None):
    """The table sizes a preset can be played at. Dealer's choice with no list of its own seats 2 to 9: at each size it offers the
    games that size allows."""
    if preset == "dealer" and games is None:
        return tuple(n for n in range(2, 10) if len(pool_for(n)) >= 2)
    return rotation_sizes(PRESETS[preset][1] if preset not in ("custom", "dealer") else _games(games))


def catalog():
    """What the page needs to build the mixed-games controls (no table is needed for any of it)."""
    out = []
    for key in PRESET_ORDER:
        name, listed, about = PRESETS[key]
        item = {"key": key, "name": name, "about": about, "rule": DEFAULT_RULE.get(key, "hands"), "games": list(listed or ()),
                "editable": listed is None}
        if listed:
            item["sizes"] = list(rotation_sizes(listed))
            item["sizes_note"] = sizes_note(listed)
            item["limit"] = any(VARIANTS[k].structure == "fixed-limit" for k in listed)
        elif key == "dealer":
            item["sizes"] = list(preset_sizes("dealer"))
            item["sizes_note"] = "2 to 9 players: at each size the games on offer are the ones that size can be dealt."
        out.append(item)
    return {"presets": out, "rules": [{"key": k, "label": RULE_NAMES[k]} for k in CHANGE_RULES],
            "big_fractions": list(BIG_FRACTIONS), "default_big_fraction": DEFAULT_BIG_FRACTION, "default_hands": DEFAULT_HANDS,
            "hands_range": list(HANDS_RANGE), "default_base": DEFAULT_BASE, "base_range": list(BASE_RANGE),
            "default_stack": DEFAULT_STACK, "stack_range": list(STACK_RANGE), "max_games": MAX_GAMES,
            "orbits_range": list(ORBITS_RANGE), "default_orbits": 1, "concept_prefix": CONCEPT_PREFIX,
            "games": [{"key": k, "name": VARIANTS[k].name, "group": VARIANTS[k].group, "structure": VARIANTS[k].structure,
                       "sizes": list(game_sizes(k))} for k in mixable()]}


def size_problem(keys, count):
    """Why a table of `count` cannot play this list of games, or None."""
    sizes = rotation_sizes(keys)
    if count in sizes:
        return None
    blockers = [_variant(k).name for k in dict.fromkeys(keys) if count not in game_sizes(k)]
    return (f"{_join(blockers)} cannot be dealt to {count} players here. This mix seats {sizes[0]} to {sizes[-1]}." if sizes
            else "No table size suits every game in this list.")


# ---------- the rotation ----------
@lru_cache(maxsize=64)
def _concept_variant(text):
    from . import concepts
    return concepts.build_variant(json.loads(text))


@dataclass(frozen=True)
class Entry:
    game: str                  # variant key, or "concept:<library id>" for a game designed on the Design tab
    structure: str             # "fixed-limit", "pot-limit" or "no-limit" (the variant's own)
    mult: Fraction             # stakes multiplier of the base stake
    hands: object = None       # hands of this game's block under "every N hands" (None: the mix's own number)
    orbits: object = None      # orbits of this game's block under "every orbit" (None: one)
    concept: object = None     # a designed game: (library id, name, rules digest, the normalized concept as JSON text), else None

    @property
    def variant(self):
        return VARIANTS[self.game] if self.concept is None else _concept_variant(self.concept[3])

    @property
    def name(self):
        return self.variant.name

    def to_dict(self):
        out = {"game": self.game, "structure": self.structure, "mult": str(self.mult)}
        if self.hands is not None:
            out["hands"] = self.hands
        if self.orbits is not None:
            out["orbits"] = self.orbits
        if self.concept is not None:
            out["concept"] = {"id": self.concept[0], "name": self.concept[1], "digest": self.concept[2]}
        return out


@dataclass(frozen=True)
class Rotation:
    id: str
    name: str
    entries: tuple
    rule: str = "hands"
    n: int = DEFAULT_HANDS
    scope: str = "hand"
    big_fraction: str = DEFAULT_BIG_FRACTION

    @property
    def games(self):
        return tuple(e.game for e in self.entries)

    @property
    def has_limit(self):
        return any(e.structure == "fixed-limit" for e in self.entries)

    @property
    def unit(self):
        """The unit the base stake is in: the small bet of a limit mix, the big blind of a mix with no limit game."""
        return "small bet" if self.has_limit else "big blind"

    def to_dict(self):
        return {"id": self.id, "name": self.name, "rule": self.rule, "n": self.n, "scope": self.scope,
                "big_fraction": self.big_fraction, "unit": self.unit, "entries": [e.to_dict() for e in self.entries]}

    @classmethod
    def from_dict(cls, data):
        """A rotation from `to_dict()` as an earlier version stored it: entries without lengths are read with the mix's own number
        (and one orbit), exactly as they were played then. Games are the shipped ones (a designed game is not rebuilt from this)."""
        if type(data) is not dict or type(data.get("entries")) is not list:
            raise RotationError("A stored rotation needs its entries")
        items = []
        for e in data["entries"]:
            if type(e) is not dict or type(e.get("game")) is not str or e["game"].startswith(CONCEPT_PREFIX):
                raise RotationError("A stored rotation can only be read back for the shipped games")
            items.append({k: e[k] for k in ("game", "hands", "orbits") if k in e})
        rule = data.get("rule", "hands")
        fraction = data.get("big_fraction", DEFAULT_BIG_FRACTION)
        entries = entries_for(items, fraction if type(fraction) is str else DEFAULT_BIG_FRACTION)
        n = data.get("n", DEFAULT_HANDS)
        if rule not in CHANGE_RULES or type(n) is not int or not HANDS_RANGE[0] <= n <= HANDS_RANGE[1] or data.get("scope", "hand") not in SCOPES:
            raise RotationError("A stored rotation has a rule, number of hands or scope this copy does not know")
        return cls(str(data.get("id", "custom")), str(data.get("name", "Custom mix")), entries, rule, n, data.get("scope", "hand"),
                   fraction if type(fraction) is str else DEFAULT_BIG_FRACTION)


def entries_for(items, big_fraction=DEFAULT_BIG_FRACTION):
    """The entries of a list of games, with each one's stakes multiplier: 1 for every game except the big-bet games of a mix
    that has a limit game, which take `big_fraction`. An item is a game key, or a dict {game, structure, hands, orbits, concept}
    (what `_slots` makes)."""
    if big_fraction not in BIG_FRACTIONS:
        raise RotationError("The big-bet fraction must be one of " + ", ".join(BIG_FRACTIONS))
    slots = [{"game": i} if type(i) is str else dict(i) for i in items]
    for slot in slots:
        if slot.get("structure") is None:
            slot["structure"] = VARIANTS[slot["game"]].structure
    scale = Fraction(big_fraction) if any(s["structure"] == "fixed-limit" for s in slots) else Fraction(1)
    return tuple(Entry(s["game"], s["structure"], Fraction(1) if s["structure"] == "fixed-limit" else scale, s.get("hands"), s.get("orbits"),
                       s.get("concept")) for s in slots)


def custom_id(keys, items=None):
    """The id of a custom mix: its games in order (and, only when a game has a length of its own, those too, so a mix without any
    keeps the id it always had)."""
    text = ",".join(keys)
    lengths = [(s.get("hands"), s.get("orbits")) for s in items or () if type(s) is dict]
    if any(h is not None or o is not None for h, o in lengths):
        text += "|" + ",".join(f"{h or ''}/{o or ''}" for h, o in lengths)
    return "custom-" + hashlib.sha1(text.encode()).hexdigest()[:8]


def build(preset, games=None, rule=None, n=DEFAULT_HANDS, scope="hand", big_fraction=DEFAULT_BIG_FRACTION, count=None, concepts=None,
          ident=None, name=None):
    """A validated Rotation. `games` is used by "custom" and "dealer" (dealer's choice with a smaller list than every game): game
    keys, or {game, hands, orbits} to give a game its own length; `concepts(id)` finds a designed game of the library (see
    `_slots`). `count` (the table size), when given, must be a size every game can seat. `ident` and `name` replace the id and
    name of a custom mix (a saved mix is played under its own)."""
    if preset not in PRESETS:
        raise RotationError("Pick one of the mixes: " + ", ".join(PRESET_ORDER))
    pname, listed, _ = PRESETS[preset]
    custom = preset == "custom" or (preset == "dealer" and games is not None)
    if custom:
        items = _slots(games, concepts)
    elif preset == "dealer":
        items = mixable() if count is None else [k for k in mixable() if count in game_sizes(k)]
    else:
        items = list(listed)
    rule = rule if rule is not None else DEFAULT_RULE.get(preset, "hands")
    if rule not in CHANGE_RULES:
        raise RotationError("The change rule must be one of: " + ", ".join(CHANGE_RULES))
    if type(n) is not int or not HANDS_RANGE[0] <= n <= HANDS_RANGE[1]:
        raise RotationError(f"The number of hands must be a whole number from {HANDS_RANGE[0]} to {HANDS_RANGE[1]}")
    if scope not in SCOPES:
        raise RotationError("The dealer's choice scope must be hand or orbit")
    if rule == "dealer" and len(items) < 2:
        raise RotationError("Dealer's choice needs at least two games to choose from")
    entries = entries_for(items, big_fraction)
    if count is not None:
        problem = size_problem(entries, count)
        if problem:
            raise RotationError(problem)
    keys = [e.game for e in entries]
    code = custom_id(keys, items) if custom and preset == "custom" else custom_id(keys) if custom else preset
    return Rotation(ident or code, name or pname, entries, rule, n, scope, big_fraction)


def _slots(games, concepts=None):
    """The games of a custom mix as slots {game, structure, hands, orbits, concept}. An item is a game key, or an object with a
    `game` and optionally `hands` (1 to 100) and `orbits` (1 to 10); a designed game is "concept:<id>" and is looked up with
    `concepts(id)`, which gives (id, name, digest, concept JSON) or raises (GameMissing when it is gone, RotationError when the
    game cannot be used in a mix). Each game can be in the mix once."""
    if type(games) is not list or not games:
        raise RotationError("Pick at least one game")
    if len(games) > MAX_GAMES:
        raise RotationError(f"A mix has at most {MAX_GAMES} games")
    out = []
    for item in games:
        if type(item) is str:
            key, hands, orbits = item, None, None
        elif type(item) is dict:
            extra = set(item) - {"game", "hands", "orbits", "name", "digest"}
            if extra:
                raise RotationError("A game of the mix has a field this copy does not know: " + ", ".join(sorted(map(str, extra))))
            key, hands, orbits = item.get("game"), item.get("hands"), item.get("orbits")
        else:
            raise RotationError("Unknown game in the mix")
        if type(key) is not str:
            raise RotationError("Unknown game in the mix")
        for label, value, (low, high) in (("hands", hands, HANDS_RANGE), ("orbits", orbits, ORBITS_RANGE)):
            if value is not None and (type(value) is not int or not low <= value <= high):
                raise RotationError(f"The number of {label} of a game must be a whole number from {low} to {high}")
        slot = {"game": key, "hands": hands, "orbits": orbits, "concept": None}
        if key.startswith(CONCEPT_PREFIX):
            if concepts is None:
                raise RotationError("A designed game can be used in a mix of your own games only")
            slot["concept"] = tuple(concepts(key[len(CONCEPT_PREFIX):]))
            slot["structure"] = json.loads(slot["concept"][3])["betting"]
        elif key not in VARIANTS or VARIANTS[key].research:
            raise RotationError("Unknown game in the mix")
        out.append(slot)
    keys = [s["game"] for s in out]
    if len(set(keys)) != len(keys):
        raise RotationError("Each game can be in the mix once")
    return out


def _games(games):
    """The game keys of a list of games (see `_slots`; no designed games here)."""
    return [s["game"] for s in _slots(games)]


def parse(data, count=None, concepts=None):
    """A Rotation from a request block {preset, games, rule, n, scope, big_fraction}. Raises RotationError."""
    if type(data) is not dict:
        raise RotationError("rotation must be an object")
    fraction = data.get("big_fraction", DEFAULT_BIG_FRACTION)
    if type(fraction) is not str:
        raise RotationError("The big-bet fraction must be one of " + ", ".join(BIG_FRACTIONS))
    return build(data.get("preset"), data.get("games"), data.get("rule"), data.get("n", DEFAULT_HANDS), data.get("scope", "hand"),
                 fraction, count, concepts)


# ---------- stakes ----------
def stakes(entry, base):
    """What one hand of this entry is dealt with, from the base stake: {"ante", "small", "big"} in the meaning of the table
    (stud: small is the bring-in and big the small bet; draw and board games: the blinds). Raises RotationError when a game
    would need a fraction of a chip."""
    if type(base) is not int or not BASE_RANGE[0] <= base <= BASE_RANGE[1] or base % 4:
        raise RotationError(f"The base stake must be a whole number from {BASE_RANGE[0]} to {BASE_RANGE[1]}, a multiple of 4")
    v = entry.variant
    unit = Fraction(base) * entry.mult
    ante = unit / 4 if v.family == "stud" else unit if v.short else Fraction(0)       # stud: ante, bring-in, small bet; Short Deck: an ante equal to its one blind; everything else: blinds
    small, big = unit / 2, unit
    if v.short:
        small = unit                    # the button blind is the only blind: it is also the "small" figure the tables carry
    for label, value in (("ante", ante), ("small", small), ("big", big)):
        if value.denominator != 1:
            need = next(b for b in range(4, 4 * 1000, 4) if all(
                x.denominator == 1 for x in (Fraction(b) * entry.mult / 4 if v.family == "stud" else Fraction(0), Fraction(b) * entry.mult / 2)))
            raise RotationError(f"{v.name} would need a fractional {label} at a base stake of {base} and a multiplier of {entry.mult}: "
                                f"use a base stake that is a multiple of {need}")
    out = {"ante": int(ante), "small": int(small), "big": int(big)}
    if out["small"] < 1:
        raise RotationError("The stakes are too small to deal this game")
    return out


def check_stakes(rotation, base):
    """Derive every entry once so a bad base stake is reported before the table is built."""
    return [stakes(e, base) for e in rotation.entries]


def stack_chips(base, units):
    if type(units) is not int or not STACK_RANGE[0] <= units <= STACK_RANGE[1]:
        raise RotationError(f"The starting stack must be a whole number of {STACK_RANGE[0]} to {STACK_RANGE[1]} units of the base stake")
    return units * base


# ---------- the button, orbits and blocks ----------
def _dist(button, seat, count):
    """How many seats forward from `button` (1 to count) `seat` is."""
    return (seat - button - 1) % count + 1


def next_button(button, active, count):
    """The seat with the button after `button`: the next seat with chips going round. The button always lands on a seat in
    play (a dead button does not exist here); with one seat left it stays."""
    seats = sorted(set(active))
    if not seats:
        raise RotationError("Nobody has chips")
    for step in range(1, count + 1):
        seat = (button + step) % count
        if seat in seats:
            return seat
    return button


def orbit_done(anchor, button, active, count):
    """True when the hand just dealt with the button on `button` finishes an orbit that began with the button on `anchor`: the
    next button would land on the anchor seat or jump over it. This covers a seat that busts mid-orbit (the orbit is shorter),
    the anchor seat itself busting (the orbit ends when the button would pass it), a table that shrinks to heads-up (two
    hands, the button alternating) and a lone seat (every hand is an orbit)."""
    nb = next_button(button, active, count)
    return _dist(button, anchor, count) <= _dist(button, nb, count)


def orbit_length(anchor, button, active, count, done=0):
    """Hands in the orbit counting the `done` already played and the one with the button on `button`, if nobody leaves."""
    n, b = done + 1, button
    while not orbit_done(anchor, b, active, count) and n < done + count + 1:
        b = next_button(b, active, count)
        n += 1
    return n


def pick(rotation, seed, hand_number, seat, allowed=None):
    """A bot dealer's choice: uniform over the allowed list (default the whole rotation), drawn from the seed, the number of the
    hand and the seat alone, so the same table gives the same picks. Returns an index into `rotation.entries`."""
    indices = list(range(len(rotation.entries))) if allowed is None else list(allowed)
    if not indices:
        raise RotationError("There is no game to choose")
    return Random(f"pick:{seed}:{hand_number}:{seat}").choice(indices)


@dataclass(frozen=True)
class Plan:
    """What the hand about to be dealt is, for the table strip and the record."""
    index: int                 # position in the rotation's entries
    entry: Entry
    hand_in_block: int         # 1-based
    block_len: object          # hands in this block (an int; for orbits it assumes nobody leaves); None for a dealer's pick of one hand
    changed: bool              # the game is not the one of the previous hand
    next_index: object         # the game after this block, or None when a dealer's pick decides it
    chooser: object            # the seat that named the game (dealer's choice), else None
    orbits: int = 1            # orbits of the button in this block (the "every orbit" rule; 1 otherwise)

    def to_dict(self):
        return {"index": self.index, "pos": self.index + 1, "entry": self.entry.to_dict(), "hand_in_block": self.hand_in_block,
                "block_len": self.block_len, "changed": self.changed, "next_index": self.next_index, "chooser": self.chooser,
                "orbits": self.orbits}


class Tracker:
    """Where a table is in its rotation. Call `plan` before each hand and `done` after it (in that order). Plain data, so a
    test can rebuild one and a table can keep it between hands. A game's own length (`Entry.hands`, `Entry.orbits`) replaces the
    mix's number for its block; without one the block is what it always was."""

    def __init__(self, rotation, count):
        self.rotation, self.count = rotation, count
        self.index = 0            # the game of the current block
        self.played = 0           # hands already played in the current block
        self.anchor = None        # the seat that had the button when the block (or, with several orbits, the current orbit) began
        self.last = None          # the index of the previous hand's game
        self.chooser = None       # dealer's choice: the seat that named the current block's game
        self.hand_number = 0      # hands planned so far
        self.orbits_done = 0      # "every orbit": orbits of the current block already finished
        self.prior = 0            # hands in those orbits
        self.new_orbit = False    # the next hand opens another orbit of the same block

    # -- the length of a block --
    def _hands(self, index):
        return self.rotation.entries[index].hands or self.rotation.n

    def _orbits(self, index):
        return (self.rotation.entries[index].orbits or 1) if self.rotation.rule == "orbit" else 1

    # -- dealer's choice --
    def needs_choice(self):
        """True when the next hand's game has to be named by the button player before it can be planned."""
        r = self.rotation
        return r.rule == "dealer" and (r.scope == "hand" or self.played == 0)

    def choose(self, index, seat):
        if not 0 <= index < len(self.rotation.entries):
            raise RotationError("That game is not on offer")
        self.index, self.chooser = index, seat

    # -- one hand --
    def plan(self, button, active):
        """The plan for the hand with the button on `button` and these seats in play."""
        r = self.rotation
        if self.rotation.rule == "dealer" and self.needs_choice() and self.chooser is None:
            raise RotationError("The dealer has not named a game")
        if self.played == 0 or self.new_orbit:
            self.anchor, self.new_orbit = button, False
        index = self.index
        length = self._block_len(button, active)
        nxt = None if r.rule == "dealer" else (index + 1) % len(r.entries)
        plan = Plan(index, r.entries[index], self.played + 1, length, self.last != index, nxt,
                    self.chooser if r.rule == "dealer" else None, self._orbits(index))
        self.hand_number += 1
        return plan

    def _block_len(self, button, active):
        r = self.rotation
        if r.rule == "hands":
            return self._hands(self.index)
        if r.rule == "dealer" and r.scope == "hand":
            return 1
        here = orbit_length(self.anchor, button, active, self.count, self.played - self.prior)
        return self.prior + here + (self._orbits(self.index) - self.orbits_done - 1) * len(set(active))

    def done(self, button, active):
        """The hand with the button on `button` has been played: close the block when it is over. `active` is who is in play for
        the next hand. Returns True when the next hand starts a new block."""
        r = self.rotation
        self.last = self.index
        self.played += 1
        if r.rule == "hands":
            over = self.played >= self._hands(self.index)
        elif r.rule == "dealer" and r.scope == "hand":
            over = True
        else:
            over = orbit_done(self.anchor, button, active, self.count)
            if over and r.rule == "orbit":
                self.orbits_done += 1
                if self.orbits_done < self._orbits(self.index):       # more orbits of this game: the next hand opens the next one
                    over, self.prior, self.new_orbit = False, self.played, True
        if over:
            self.played = self.prior = self.orbits_done = 0
            self.new_orbit = False
            if r.rule == "dealer":
                self.chooser = None
            else:
                self.index = (self.index + 1) % len(r.entries)
        return over
