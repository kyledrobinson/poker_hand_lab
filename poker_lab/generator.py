"""Concept generator: propose game concepts from the builder's real options, and rank them by what happened.

Pure functions only (the background job lives in `generatorjobs.py`). A generated concept is a combination of the
options the Design tab's builder offers, so each one is checked with `concepts.normalize` and by dealing a hand in
PokerKit (`concepts.validate`) before it is kept. Names and pitches are composed by fixed rules from the options; no
language model writes anything. The ranking is arithmetic on counts from test hands between the built-in equity
bots: it never says a game is balanced, fair, fun or solved.
"""
from itertools import product
from random import Random

from . import button as buttons
from . import clock as chess
from . import concepts, families, mixed

FIELDS = ("hole_cards", "use", "pot", "betting", "draw", "players", "small_blind", "big_blind", "ante", "stack_bb",
          "button", "streak_wins", "streak_big_blind")
STREAK = ("streak_wins", "streak_big_blind")           # only part of a concept whose button goes to the winner
# What each field may take when it is not locked: the options the builder is meant to be used with. Locks may use any
# value the builder accepts (DOMAIN), not only these.
SPACE = {"hole_cards": [2, 3, 4, 5, 6], "use": list(concepts.USES), "pot": list(concepts.POTS),
         "betting": list(concepts.BETTINGS), "draw": [False, True], "players": [2, 3, 4, 5, 6],
         "small_blind": [1, 2], "big_blind": [2, 3], "ante": [0, 1], "stack_bb": [20, 50, 100, 200],
         "button": list(concepts.BUTTONS), "streak_wins": [2, 3, 4], "streak_big_blind": [2, 3, 5]}
DOMAIN = {"hole_cards": (2, 6), "players": (2, 6), "small_blind": (1, 1000), "big_blind": (1, 1000), "ante": (0, 1000),
          "stack_bb": (20, 500), "streak_wins": buttons.WINS_RANGE, "streak_big_blind": buttons.BIG_RANGE}
CHOICES = {"use": concepts.USES, "pot": concepts.POTS, "betting": concepts.BETTINGS, "button": concepts.BUTTONS,
           "draw": (False, True), "clock": ("off",) + tuple(chess.PRESET_NAMES)}
# The stud and draw families search their own fields (families.py). Fixed bet sizes, the stud bring-in and the draw blinds are not
# searched: a candidate takes the family's starting values for them.
STUD_FIELDS = ("down_start", "up_start", "up_streets", "last_card", "ranking", "betting", "bring", "big_bet_from", "players", "ante", "stack_bb")
DRAW_FIELDS = ("cards", "draws", "max_draw", "ranking", "betting", "big_bet_from", "players", "ante", "stack_bb", "button",
               "streak_wins", "streak_big_blind")
STUD_SPACE = {"down_start": [1, 2, 3], "up_start": [1, 2], "up_streets": [1, 2, 3, 4], "last_card": list(families.LAST),
              "ranking": list(mixed.STUD_RANKINGS), "betting": list(concepts.BETTINGS), "bring": list(families.BRING),
              "big_bet_from": [2, 3, 4], "players": [2, 3, 4, 5, 6], "ante": [0, 1], "stack_bb": [20, 50, 100, 200]}
# max_draw 0 is "any number of cards" (the whole hand)
DRAW_SPACE = {"cards": [4, 5, 6], "draws": [1, 2, 3], "max_draw": [0, 1, 2, 3], "ranking": families.draw_rankings(),
              "betting": list(concepts.BETTINGS), "big_bet_from": [2, 3, 4], "players": [2, 3, 4, 5, 6], "ante": [0, 1],
              "stack_bb": [20, 50, 100, 200], "button": list(concepts.BUTTONS), "streak_wins": [2, 3, 4], "streak_big_blind": [2, 3, 5]}
FAMILY_DOMAIN = {"down_start": (1, 3), "up_start": (1, 2), "up_streets": (1, 4), "big_bet_from": (2, 6), "players": (2, 8), "ante": (0, 1000),
                 "stack_bb": (20, 500), "cards": (4, 7), "draws": (1, 3), "max_draw": (0, 7), "streak_wins": buttons.WINS_RANGE,
                 "streak_big_blind": buttons.BIG_RANGE}
FAMILY_CHOICES = {"last_card": families.LAST, "ranking": tuple(mixed.STUD_RANKINGS) + tuple(k for k in families.draw_rankings() if k not in mixed.STUD_RANKINGS),
                  "betting": concepts.BETTINGS, "bring": families.BRING, "button": concepts.BUTTONS}
FAMILY_DOMAIN_NAMES = families.FAMILIES
FAMILY_FIELD_LIST = {"board": None, "stud": STUD_FIELDS, "draw": DRAW_FIELDS}
FAMILY_SPACE = {"stud": STUD_SPACE, "draw": DRAW_SPACE}
CLOCK_LOCK = "clock"      # not one of FIELDS: an opt-in lock. The generator only varies the clock when it is locked to some modes
LABELS = {**{k: v for k, v in families.LABELS.items() if k not in ("players", "ante", "betting", "button", "stack_bb")},
          "hole_cards": "Hole cards", "use": "Hands are made from", "pot": "Pot", "betting": "Betting", "draw": "Draw round",
          "players": "Players", "small_blind": "Small blind", "big_blind": "Big blind", "ante": "Ante",
          "stack_bb": "Starting stack (big blinds)", "button": "Button", "streak_wins": "Wins in a row for the streak",
          "streak_big_blind": "Streak big blind (big blinds)", "clock": "Thinking time", "family": "Family"}

VALUE_TEXT = {"use": {"any": "any five cards", "two": "exactly two hole cards"},
              "pot": {"high": "high only", "hilo": "hi-lo"}, "draw": {False: "no", True: "yes"},
              "button": {"rotate": "rotating button", "winner": "winner takes the button"},
              "clock": {"off": "no clock", "bullet": "Bullet chess clock (2:00 + 2 s)", "blitz": "Blitz chess clock (5:00 + 5 s)",
                        "rapid": "Rapid chess clock (15:00 + 10 s)"}}
METHODS = {
    "variations": "Variations: take a base concept and change 1 to 3 of its fields.",
    "sweep": "Sweep: every combination of the allowed values when there are no more than the count of them; otherwise a "
             "seeded, evenly spread (low-discrepancy) sample of them.",
    "far": "Far from everything: from a seeded random pool, repeatedly take the concept whose nearest neighbour "
           "(shipped games, submitted concepts, and concepts already picked) differs in the most fields.",
}
COUNT_RANGE, FLOOR_RANGE, HANDS_RANGE, BUDGET_RANGE = (5, 40), (0, 6), (50, 300), (30, 1800)
MAX_NOTE = 400

# Shipped games the builder can express, as the fields that define them. Dramaha is not here: a concept cannot ask for
# its hole-cards-only half of the pot, so there is nothing to compare. The Winner Takes the Button preset also fixes
# the table size and the streak numbers.
SHIPPED_REFS = [{"label": label, "fields": {"hole_cards": hole, "use": use, "pot": pot, "betting": betting,
                                            "draw": False, "button": "rotate"}}
                for label, hole, use, pot, betting in concepts.SHIPPED.values()]
SHIPPED_REFS.append({"label": "Winner Takes the Button", "fields": {
    "hole_cards": 2, "use": "any", "pot": "high", "betting": "no-limit", "draw": False, "button": "winner", "players": 6,
    "streak_wins": buttons.STREAK_WINS, "streak_big_blind": buttons.STREAK_BIG_BLIND}})


class GeneratorError(ValueError):
    """Settings that cannot be used, in plain English."""


class Spec:
    """What the generator searches for one family: the builder fields, the values tried for each, the fields that belong to the winner's
    button, the domain and choices a lock may use, and the starting values of the family."""

    def __init__(self, family):
        self.family = family
        if family == "board":
            self.fields, self.space, self.streak, self.domain, self.choices, self.default = FIELDS, SPACE, STREAK, DOMAIN, CHOICES, concepts.DEFAULT
        else:
            self.fields, self.space, self.domain, self.choices = FAMILY_FIELD_LIST[family], FAMILY_SPACE[family], FAMILY_DOMAIN, FAMILY_CHOICES
            self.streak = STREAK if family == "draw" else ()
            self.default = families.DEFAULTS[family]
        self.has_button = "button" in self.fields

    def __repr__(self):
        return f"Spec({self.family})"


SPECS = {family: Spec(family) for family in families.FAMILIES}


# ---------- settings ----------
def _value_ok(field, value, spec=SPECS["board"]):
    if field in spec.choices:
        return any(value == option and type(value) is type(option) for option in spec.choices[field])
    low, high = spec.domain[field]
    return type(value) is int and low <= value <= high


def check_locks(locks, spec=SPECS["board"]):
    """Locks as {field: [allowed values]} (a bare value means a set of one). Every value must be one the builder accepts."""
    if locks is None:
        return {}
    if type(locks) is not dict:
        raise GeneratorError("Locks must be an object of field -> allowed values.")
    out = {}
    for field, allowed in locks.items():
        if field not in spec.fields and field != CLOCK_LOCK:
            raise GeneratorError(f"{field!r} is not a field of the {'builder' if spec.family == 'board' else spec.family + ' builder'}.")
        values = allowed if type(allowed) is list else [allowed]
        if not values or len(values) > 40:
            raise GeneratorError(f"{LABELS[field]}: allow at least one value.")
        clean = []
        for value in values:
            if not _value_ok(field, value, spec):
                raise GeneratorError(f"{LABELS[field]}: {value!r} is not a value the builder accepts.")
            if value not in clean:
                clean.append(value)
        out[field] = clean
    return out


def _int(data, key, low, high, label, default):
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise GeneratorError(f"{label} must be a whole number from {low} to {high}.")
    return value


def check_settings(data) -> dict:
    """The generator's settings from a request body, validated. Raises GeneratorError."""
    if type(data) is not dict:
        raise GeneratorError("Settings must be an object.")
    method = data.get("method", "variations")
    if method not in METHODS:
        raise GeneratorError(f"Method must be one of: {', '.join(METHODS)}.")
    family = data.get("family", "board")
    if family not in families.FAMILIES:
        raise GeneratorError(f"Family must be one of: {', '.join(families.FAMILIES)}.")
    out = {"method": method, "count": _int(data, "count", *COUNT_RANGE, "Count", 12),
            "seed": _int(data, "seed", 0, 2 ** 53 - 1, "Seed", 1), "floor": _int(data, "floor", *FLOOR_RANGE, "Novelty floor", 1),
            "hands": _int(data, "hands", *HANDS_RANGE, "Hands per candidate", 100),
            "budget_seconds": _int(data, "budget_seconds", *BUDGET_RANGE, "Time budget (seconds)", 300),
            "locks": check_locks(data.get("locks"), SPECS[family])}
    if family != "board":                                   # a board run keeps the settings (and the stored runs) it always had
        out["family"] = family
    return out


# ---------- distance from shipped and submitted games ----------
CROSS = {"board": 6, "stud": 9, "draw": 7}      # the structure fields of each family: a concept of another family differs in all of them, and in the family


def spec_of(concept) -> Spec:
    return SPECS[families.family_of(concept)]


def cross_distance(a, b) -> int:
    """How far apart two concepts of different families are: every structure field of the larger family, plus the family itself."""
    return max(CROSS[a], CROSS[b]) + 1


def full(concept) -> dict:
    """A concept with the button fields spelled out (older ones lack them)."""
    out = dict(concept)
    if families.family_of(concept) != "stud":
        out.setdefault("button", "rotate")
    return out


def differing(concept, ref, family=None) -> list[str]:
    """The builder fields in which `concept` differs from `ref` (a concept, or a shipped game's defining fields).
    Streak numbers only count when both sides have the winner's button."""
    spec = SPECS[family or families.family_of(concept)]
    concept, out = full(concept), []
    for field in spec.fields:
        if field not in ref:
            continue
        if field in spec.streak and not (concept.get("button") == "winner" and ref.get("button") == "winner"):
            continue
        if concept.get(field) != ref[field]:
            out.append(field)
    return out


def _structure_differing(concept, ref):
    """Stud and draw: the structure fields in which a concept differs from a shipped game of the same family."""
    return families.differing(concept, ref["fields"], families.family_of(concept))


def _refs(family):
    return {"board": SHIPPED_REFS, "stud": families.STUD_REFS, "draw": families.DRAW_REFS}[family]


def novelty(concept, submitted) -> dict:
    """Fewest differing fields to any shipped game, and to any shipped game or submitted concept, with the nearest. A game of
    another family is as far away as `cross_distance`."""
    family = families.family_of(concept)
    near, closest, closest_diff = None, None, None
    for other_family in families.FAMILIES:
        for ref in _refs(other_family):
            if other_family != family:
                diff, n = None, cross_distance(family, other_family)
            elif family == "board":
                diff = differing(concept, ref["fields"])
                n = len(diff)
            else:
                diff = _structure_differing(concept, ref)
                n = len(diff)
            if near is None or n < near:
                near, closest, closest_diff = n, ref["label"], diff
    everything, nearest = near, closest
    for other in submitted:
        other_concept = other["concept"]
        other_family = families.family_of(other_concept)
        n = cross_distance(family, other_family) if other_family != family else len(differing(concept, full(other_concept)))
        if n < everything:
            everything, nearest = n, other_concept["name"]
    return {"shipped": near, "all": everything, "closest": closest, "differs": closest_diff, "nearest": nearest}


# ---------- names and pitches, by rule ----------
def _say(field, value):
    if field == "family":
        return {"board": "shared board cards", "stud": "stud (face-up cards)", "draw": "draw"}[value]
    if field == "max_draw" and value == 0:
        return "any number"
    if field == "ranking":
        family = "stud" if value in ("hilo8", "hilo") else "draw"
        return families.ranking_name(family, value)
    if field in ("last_card", "bring"):
        return {"down": "face down", "up": "face up", "low": "lowest up card", "high": "highest up card"}[value]
    return VALUE_TEXT[field][value] if field in VALUE_TEXT else str(value)


def name_for(c) -> str:
    """e.g. "5-card hi-lo, pot-limit, winner's button": parts in a fixed order, dropped from the end past 60 characters."""
    family = families.family_of(c)
    if family != "board":
        return _family_name(c)
    parts = [f"{c['hole_cards']}-card {'hi-lo' if c['pot'] == 'hilo' else 'high'}", c["betting"]]
    if c["use"] == "two":
        parts.append("use two")
    elif c["hole_cards"] > 2:
        parts.append("use any")
    if c["draw"]:
        parts.append("with a draw")
    if c.get("button") == "winner":
        parts.append("winner's button")
    if c.get("clock"):
        parts.append(f"{c['clock']['mode'].capitalize()} clock")
    if c["players"] != 6:
        parts.append(f"{c['players']}-max")
    if c["stack_bb"] != 100:
        parts.append(f"{c['stack_bb']} bb")
    if (c["small_blind"], c["big_blind"]) != (1, 2):
        parts.append(f"blinds {c['small_blind']}/{c['big_blind']}")
    if c["ante"]:
        parts.append("ante")
    return _fit(parts)


def _fit(parts) -> str:
    name = parts[0]
    for part in parts[1:]:
        if len(name) + 2 + len(part) > 60:
            break
        name += ", " + part
    return name


def _family_name(c) -> str:
    """e.g. "7-card stud low A-5 (razz), fixed-limit, 6-max" or "5-card draw badugi + low A-5, 3 draws, pot-limit"."""
    stud = c["family"] == "stud"
    rank = families.ranking_name(c["family"], c["ranking"]).replace("High-low split, low must be eight or better", "hi-lo 8 or better") \
        .replace("High-low split, any low (no qualifier)", "hi-lo").replace("Low A-5 (razz)", "razz").replace("Hand", "hand")
    if stud:
        parts = [f"{families.total_cards(c)}-card stud {rank.lower()}", c["betting"]]
        if c["bring"] == "high":
            parts.append("high card brings in")
    else:
        parts = [f"{c['cards']}-card draw {rank.lower()}", f"{c['draws']} draw{'s' if c['draws'] != 1 else ''}", c["betting"]]
        if c["max_draw"] != c["cards"]:
            parts.append(f"draw at most {c['max_draw']}")
        if c.get("button") == "winner":
            parts.append("winner's button")
    if c.get("clock"):
        parts.append(f"{c['clock']['mode'].capitalize()} clock")
    if c["players"] != 6:
        parts.append(f"{c['players']}-max")
    if c["stack_bb"] != 100:
        parts.append(f"{c['stack_bb']} {'sb' if stud else 'bb'}")
    if c["ante"]:
        parts.append("ante")
    return _fit(parts)


def pitch_for(c, info) -> str:
    """The differences from the closest shipped game, then the table settings. Everything is read off the concept."""
    family = families.family_of(c)
    if family != "board":
        text = _family_pitch(c, info)
        return text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1].rstrip() + "…"
    ref = next(r for r in SHIPPED_REFS if r["label"] == info["closest"])["fields"]
    if info["differs"]:
        changes = "; ".join(f"{LABELS[f].lower()}: {_say(f, c[f])} (not {_say(f, ref[f])})" for f in info["differs"])
        text = f"Closest shipped game: {info['closest']}. Differs in {changes}."
    else:
        text = f"Same game rules as {info['closest']}."
    text += (f" Table: {c['players']} players, blinds {c['small_blind']}/{c['big_blind']}"
             + (f", ante {c['ante']}" if c["ante"] else "") + f", {c['stack_bb']} bb stacks.")
    return text if len(text) <= MAX_NOTE else text[:MAX_NOTE - 1].rstrip() + "…"


def _family_pitch(c, info) -> str:
    stud = c["family"] == "stud"
    ref = next((r for r in _refs(c["family"]) if r["label"] == info["closest"]), None)
    if ref is None:
        text = f"{families.pattern(c).capitalize()}; {families.ranking_name(c['family'], c['ranking']).lower()}; {c['betting']}."
    elif info["differs"]:
        changes = "; ".join(f"{LABELS[f].lower()}: {_say(f, c[f]) if f in c else 'not applicable'} (not {_say(f, ref['fields'][f])})" for f in info["differs"])
        text = f"Closest shipped game: {info['closest']}. Differs in {changes}."
    else:
        text = f"Same game rules as {info['closest']}."
    text += (f" Table: {c['players']} players, ante {c['ante']}, bring-in {c['bring_in']}, small bet {c['small_bet']}, {c['stack_bb']} small bets."
             if stud else f" Table: {c['players']} players, blinds {c['small_blind']}/{c['big_blind']}"
             + (f", ante {c['ante']}" if c["ante"] else "") + f", {c['stack_bb']} bb stacks.")
    return text


# ---------- candidate pool ----------
def _reason(exc) -> str:
    message = str(exc)
    if "52" in message and "cards" in message:
        return "not enough cards in the deck"
    if "a stud hand here is 5 to 7 cards" in message:
        return "a stud hand must be 5 to 7 cards"
    if "needs a five-card hand" in message:
        return "the ranking needs a five-card hand"
    if message.startswith("The round the big bet starts on"):
        return "the big bet starts on a round the game does not have"
    if message.startswith("PokerKit could not run"):
        return "PokerKit could not run it"
    return message.rstrip(".") or type(exc).__name__


class Pool:
    """Collects valid, distinct, sufficiently novel candidates and counts what it throws away, and why."""

    def __init__(self, floor, submitted, family="board"):
        self.floor, self.submitted, self.family = floor, submitted, family
        self.seen, self.dropped, self.considered, self.found = set(), {}, 0, []
        self.clock_modes = []          # the modes the clock lock allows; candidates take them in turn (empty: no clock is added)

    def drop(self, reason):
        self.dropped[reason] = self.dropped.get(reason, 0) + 1

    def vet(self, values):
        """normalize, de-duplicate by rules digest, apply the novelty floor. Returns (concept, novelty) or None."""
        self.considered += 1
        mode = self.clock_modes[(self.considered - 1) % len(self.clock_modes)] if self.clock_modes else "off"
        if mode != "off":
            values = {**values, "clock": {"mode": mode}}
        try:
            concept = concepts.normalize({"name": "x", "pitch": "", **values})
        except concepts.ConceptError as exc:
            self.drop(_reason(exc))
            return None
        digest = concepts.rules_digest(concept)
        if digest in self.seen:
            self.drop("duplicate of another candidate")
            return None
        self.seen.add(digest)
        info = novelty(concept, self.submitted)
        if info["all"] < self.floor:
            self.drop(f"below the novelty floor of {self.floor}")
            return None
        return concept, info

    def accept(self, concept, info):
        """Deal a hand to prove PokerKit runs it; keep it if it does."""
        try:
            concepts.validate(concept)
        except concepts.ConceptError as exc:
            self.drop(_reason(exc))
            return None
        except (ValueError, IndexError, KeyError, TypeError, RuntimeError) as exc:
            self.drop(_reason(concepts.ConceptError(f"PokerKit could not run this game: {exc}")))
            return None
        concept = {**concept, "name": name_for(concept), "pitch": pitch_for(concept, info)}
        entry = {"index": len(self.found) + 1, "name": concept["name"], "pitch": concept["pitch"], "concept": concept,
                 "digest": concepts.rules_digest(concept), "novelty": info["shipped"], "novelty_all": info["all"],
                 "closest": info["closest"], "differs": info["differs"], "nearest": info["nearest"]}
        self.found.append(entry)
        return entry


def _options(field, locks, spec=SPECS["board"]):
    return list(locks.get(field) or spec.space[field])


def _assemble(values, spec=SPECS["board"]):
    """A builder-shaped dict from field values (streak fields only with the winner's button; a stud or draw concept starts
    from its family's starting values, with the sizes of fixed-limit bets only for fixed-limit betting)."""
    out = {f: v for f, v in values.items() if f in spec.fields}
    if spec.family == "board":
        if out.get("button") != "winner":
            for f in STREAK:
                out.pop(f, None)
        return out
    out = {**spec.default, **out}
    if spec.family == "draw":
        if out.get("max_draw", 0) == 0 or out["max_draw"] > out["cards"]:
            out["max_draw"] = out["cards"]
        if out.get("button") != "winner":
            for f in STREAK:
                out.pop(f, None)
        rounds = out["draws"] + 1
    else:
        rounds = out["up_streets"] + 2
    out["big_bet_from"] = min(out["big_bet_from"], rounds)                 # a game with fewer rounds starts its big bet later
    return families.tidy(out)


def space_size(locks, spec=SPECS["board"]) -> int:
    base = 1
    for field in spec.fields:
        if field != "button" and field not in spec.streak:
            base *= len(_options(field, locks, spec))
    if not spec.has_button:
        return base
    buttons_ = _options("button", locks, spec)
    streaks = len(_options("streak_wins", locks, spec)) * len(_options("streak_big_blind", locks, spec))
    return base * sum(streaks if b == "winner" else 1 for b in buttons_)


def _enumerate(locks, spec=SPECS["board"]):
    plain = [f for f in spec.fields if f != "button" and f not in spec.streak]
    for combo in product(*(_options(f, locks, spec) for f in plain)):
        values = dict(zip(plain, combo))
        if not spec.has_button:
            yield values
            continue
        for b in _options("button", locks, spec):
            if b == "winner":
                for wins, bb in product(_options("streak_wins", locks, spec), _options("streak_big_blind", locks, spec)):
                    yield {**values, "button": b, "streak_wins": wins, "streak_big_blind": bb}
            else:
                yield {**values, "button": b}


PRIMES = (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37, 41)


def halton(index, base) -> float:
    fraction, result = 1.0, 0.0
    while index > 0:
        fraction /= base
        result += fraction * (index % base)
        index //= base
    return result


def _sample(locks, rng, count, spec=SPECS["board"]):
    """`count` evenly spread points of the allowed space (a Halton sequence, shifted by the seed)."""
    shifts = [rng.random() for _ in spec.fields]
    for i in range(count):
        values = {}
        for d, field in enumerate(spec.fields):
            options = _options(field, locks, spec)
            u = (halton(100 + i, PRIMES[d]) + shifts[d]) % 1.0
            values[field] = options[min(int(u * len(options)), len(options) - 1)]
        yield values


# ---------- the three methods ----------
def _streak_default(field, locks, rng, spec=SPECS["board"]):
    return rng.choice(locks[field]) if locks.get(field) else spec.default[field]


def _variations(pool, settings, base, rng, spec=SPECS["board"]):
    """1 to 3 field changes of the base. Locks are applied to the base first (a locked field that holds some other value
    takes one of the allowed ones); locked fields can then only move within their allowed values."""
    locks, want = settings["locks"], settings["count"]
    start = {f: base[f] for f in spec.fields if f in base}
    if spec.has_button:
        start.setdefault("button", "rotate")
    for field, allowed in locks.items():
        if field == CLOCK_LOCK or (field in spec.streak and start.get("button") != "winner"):
            continue
        if start.get(field) not in allowed:
            start[field] = rng.choice(allowed)
    if spec.has_button and start["button"] == "winner":
        for field in spec.streak:
            start.setdefault(field, _streak_default(field, locks, rng, spec))
    winner = spec.has_button and start["button"] == "winner"
    moves = {f: [v for v in _options(f, locks, spec) if v != start.get(f)] for f in spec.fields if f not in spec.streak or winner}
    movable = [f for f, options in moves.items() if options]
    if not movable:
        pool.vet(_assemble(start, spec))        # nothing can change: the base itself is the only concept (it counts as duplicate or novelty)
        return
    for _ in range(max(300, want * 60)):
        if len(pool.found) >= want:
            return
        values = dict(start)
        for field in rng.sample(movable, min(len(movable), rng.randint(1, 3))):
            values[field] = rng.choice(moves[field])
        if spec.has_button and values["button"] == "winner":
            for field in spec.streak:                         # the winner button brings the streak numbers with it
                values.setdefault(field, _streak_default(field, locks, rng, spec))
        vetted = pool.vet(_assemble(values, spec))
        if vetted:
            pool.accept(*vetted)


def _sweep(pool, settings, rng, spec=SPECS["board"]):
    locks, want = settings["locks"], settings["count"]
    if space_size(locks, spec) <= want:
        stream = _enumerate(locks, spec)
        limit = want
    else:
        stream = _sample(locks, rng, max(2000, want * 80), spec)
        limit = want
    for values in stream:
        if len(pool.found) >= limit:
            return
        vetted = pool.vet(_assemble(values, spec))
        if vetted:
            pool.accept(*vetted)


def _far(pool, settings, rng, spec=SPECS["board"]):
    locks, want = settings["locks"], settings["count"]
    candidates = []
    for _ in range(max(300, want * 30)):
        values = {f: rng.choice(_options(f, locks, spec)) for f in spec.fields}
        vetted = pool.vet(_assemble(values, spec))
        if vetted:
            candidates.append(vetted)
    nearest = [info["all"] for _, info in candidates]
    live = list(range(len(candidates)))
    while live and len(pool.found) < want:
        best = max(live, key=lambda i: (nearest[i], -int(concepts.rules_digest(candidates[i][0]), 16)))
        live.remove(best)
        concept, info = candidates[best]
        entry = pool.accept(concept, info)
        if entry is None:
            continue                                         # it could not run: it never counts as a neighbour
        entry["far_distance"] = nearest[best]
        for i in live:
            nearest[i] = min(nearest[i], len(differing(candidates[i][0], full(concept))))


def generate(settings, base=None, submitted=()) -> dict:
    """The candidate list for validated `settings` (see `check_settings`). `base` is a normalized concept (needed for
    "variations"); `submitted` is a list of {"concept": ...} records the novelty floor also compares with.
    The same inputs always give the same list. Returns {"candidates", "dropped", "considered", "space_size", "short"}."""
    rng = Random(settings["seed"])
    family = settings.get("family", "board")
    spec = SPECS[family]
    pool = Pool(settings["floor"], list(submitted), family)
    pool.clock_modes = list(settings["locks"].get(CLOCK_LOCK) or [])
    method = settings["method"]
    if method == "variations":
        if base is None:
            raise GeneratorError("Pick a base concept to make variations of.")
        if families.family_of(base) != family:
            raise GeneratorError(f"The base concept is a {families.family_of(base)} game but this run makes {family} games: pick a base of the same family.")
        _variations(pool, settings, base, rng, spec)
    elif method == "sweep":
        _sweep(pool, settings, rng, spec)
    else:
        _far(pool, settings, rng, spec)
    short = None
    if len(pool.found) < settings["count"]:
        short = (f"Only {len(pool.found)} of the {settings['count']} asked for could be made: the constraints, the novelty floor "
                 f"and what PokerKit can run leave no more distinct concepts" + (" in what was tried." if method != "sweep" else "."))
    return {"candidates": pool.found, "dropped": dict(sorted(pool.dropped.items())), "considered": pool.considered,
            "space_size": space_size(settings["locks"], spec), "short": short}


# ---------- what the test hands measured ----------
# id, label, unit (share | bb | count | per-second | bb-per-100), the definition shown on the page, and the direction a
# plain reading of "more" has (used only as the starting choice of the ranking control).
METRICS = [
    {"id": "novelty", "label": "Distance from shipped games", "unit": "fields", "source": "the rules",
     "definition": "How many of the builder's fields (hole cards, hand rule, pot, betting, draw, button) differ from the shipped "
                   "game that is nearest to this concept. Not a measure of play; it is counted from the rules."},
    {"id": "showdown", "label": "Showdown rate", "unit": "share", "source": "test hands",
     "definition": "Share of test hands in which cards were turned over at a showdown (the hand did not end with everyone but one folding)."},
    {"id": "avg_pot", "label": "Average pot (bb)", "unit": "bb", "source": "test hands",
     "definition": "Average chips paid out of the pot, blinds and antes included, divided by the big blind."},
    {"id": "preflop", "label": "Ended before the flop", "unit": "share", "source": "test hands",
     "definition": "Share of test hands in which no board card was dealt (everyone but one player folded before the flop)."},
    {"id": "split", "label": "Split-pot rate", "unit": "share", "source": "test hands",
     "definition": "Share of test hands in which PokerKit paid at least one pot to more than one player (a tie, or the two halves of a hi-lo pot)."},
    {"id": "low", "label": "Low qualified", "unit": "share", "source": "test hands",
     "definition": "Hi-lo concepts only: share of test hands that reached a showdown where at least one player still in held an eight-or-better low."},
    {"id": "allin", "label": "All-in rate", "unit": "share", "source": "test hands",
     "definition": "Share of test hands in which at least one player had every chip in the pot at some point."},
    {"id": "actions", "label": "Decisions per hand", "unit": "count", "source": "test hands",
     "definition": "Average number of decisions per hand (folds, checks and calls, bets and raises, draws). A count of what the bots did, "
                   "not a measure of how hard the decisions are."},
    {"id": "spread", "label": "Positional spread (bb/100)", "unit": "bb100", "source": "test hands",
     "definition": "Largest minus smallest net result, in big blinds per 100 hands, between the seats. Noisy at this sample size: "
                   "with a few hundred hands, luck alone moves a seat by tens of bb/100, so read it only as 'how big were the swings between seats here'."},
    {"id": "streak", "label": "Streak-blind share", "unit": "share", "source": "test hands",
     "definition": "Winner-takes-the-button concepts only: share of test hands dealt with the enlarged streak big blind."},
    {"id": "speed", "label": "Simulation speed (hands/s)", "unit": "rate", "source": "this computer",
     "definition": "Test hands played per second of wall-clock time on this computer, with whatever else it was doing. It depends on the "
                   "machine's load as well as on the game."},
]
RANKABLE = [m["id"] for m in METRICS]
METRIC = {m["id"]: m for m in METRICS}
MODES = ("high", "low", "near")
DEFAULT_MODE = {"novelty": "high", "avg_pot": "high", "speed": "high"}


def metrics_from(sim, concept) -> dict:
    """The metric values for one candidate from the dictionary `concepts.simulate` returned (None when not applicable)."""
    n = sim.get("hands") or 0
    out = {m["id"]: None for m in METRICS if m["id"] != "novelty"}
    if n:
        pos = [p["net_bb_per_100"] for p in sim["positions"] if p["net_bb_per_100"] is not None]
        out.update(showdown=sim["showdown_share"], avg_pot=sim["avg_pot_bb"], preflop=sim["preflop_share"],
                   split=sim["split_share"], allin=sim.get("allin_share"), actions=sim["avg_actions"],
                   spread=(max(pos) - min(pos)) if pos else None)
        if families.has_qualifier(concept):                   # only a game with a qualifying low has a share of hands where it was met
            out["low"] = sim["low_qualified_share"]
        if concept.get("button") == "winner" and sim.get("wtb"):
            out["streak"] = sim["wtb"]["winner"]["streak_blind_share"]
        if sim.get("seconds"):
            out["speed"] = n / sim["seconds"]
    return out


def test_record(sim, concept) -> dict:
    """What is stored with a tested candidate."""
    return {"hands": sim["hands"], "requested": sim["requested"], "seconds": sim["seconds"], "seed": sim["seed"],
            "timed_out": bool(sim.get("timed_out")), "error": sim.get("error"), "metrics": metrics_from(sim, concept)}


# ---------- ranking ----------
def default_prefs() -> dict:
    """No claim about what is good: the default is to rank by distance from shipped games."""
    return {m: {"weight": 1 if m == "novelty" else 0, "mode": DEFAULT_MODE.get(m, "high"), "target": None} for m in RANKABLE}


def check_prefs(data) -> dict:
    prefs = default_prefs()
    if data is None:
        return prefs
    if type(data) is not dict:
        raise GeneratorError("Ranking preferences must be an object.")
    for key, value in data.items():
        if key not in prefs:
            raise GeneratorError(f"{key!r} is not something that can be ranked by.")
        if type(value) is not dict:
            raise GeneratorError(f"The setting for {METRIC[key]['label']} must be an object.")
        weight, mode, target = value.get("weight", 0), value.get("mode", prefs[key]["mode"]), value.get("target")
        if type(weight) not in (int, float) or isinstance(weight, bool) or not 0 <= weight <= 10:
            raise GeneratorError(f"The weight for {METRIC[key]['label']} must be a number from 0 to 10.")
        if mode not in MODES:
            raise GeneratorError(f"The aim for {METRIC[key]['label']} must be one of: {', '.join(MODES)}.")
        if target is not None and (type(target) not in (int, float) or isinstance(target, bool) or not -1e6 <= target <= 1e6):
            raise GeneratorError(f"The target for {METRIC[key]['label']} must be a number.")
        if mode == "near" and target is None and weight > 0:
            raise GeneratorError(f"Give a target for {METRIC[key]['label']}, or choose high or low.")
        prefs[key] = {"weight": weight, "mode": mode, "target": target}
    return prefs


def _value(candidate, metric):
    if metric == "novelty":
        return candidate["novelty"]
    test = candidate.get("test")
    if not test or not test["hands"] or test.get("error"):
        return None
    return test["metrics"].get(metric)


def _fmt(metric, x):
    unit = METRIC[metric]["unit"]
    return f"{x * 100:g}%" if unit == "share" else f"{x:g}"


def formula(prefs) -> str:
    """The score formula in words, with the numbers now in force."""
    used = [(m, p) for m, p in prefs.items() if p["weight"] > 0]
    head = ("score = (sum of weight x component) / (sum of weights). Each component runs from 0 to 1 over the candidates in this run: "
            "'high' is (value - lowest) / (highest - lowest); 'low' is (highest - value) / (highest - lowest); "
            "'near T' is 1 - |value - T| / (the largest distance from T among the candidates). If every candidate has the same value the component is 1; "
            "a candidate with no value for a metric (not tested, an engine error, or the metric does not apply) gets 0 for it. Ties are broken by the rules digest.")
    if not used:
        return head + " Every weight is 0, so the order is the rules digest and nothing is being ranked."
    parts = []
    for m, p in used:
        aim = {"high": "high", "low": "low", "near": f"near {_fmt(m, p['target'])}" if p["target"] is not None else "near ?"}[p["mode"]]
        parts.append(f"{METRIC[m]['label']} {aim} (weight {p['weight']:g})")
    return head + " In force now: " + "; ".join(parts) + "."


def rank(candidates, prefs) -> list[dict]:
    """Order the candidates. Returns [{"digest", "rank", "score", "components"}], best first; score is None when no weight is set."""
    used = [(m, p) for m, p in prefs.items() if p["weight"] > 0]
    spans = {}
    for m, _ in used:
        values = [v for v in (_value(c, m) for c in candidates) if v is not None]
        spans[m] = (min(values), max(values)) if values else None
    total = sum(p["weight"] for _, p in used)
    rows = []
    for c in candidates:
        components, score = {}, None
        if used:
            score = 0.0
            for m, p in used:
                x, span = _value(c, m), spans[m]
                if x is None or span is None:
                    comp = 0.0
                else:
                    lo, hi = span
                    if p["mode"] == "near":
                        far = max(abs(lo - p["target"]), abs(hi - p["target"]))
                        comp = 1.0 if far == 0 else 1 - abs(x - p["target"]) / far
                    elif hi == lo:
                        comp = 1.0
                    else:
                        comp = (x - lo) / (hi - lo) if p["mode"] == "high" else (hi - x) / (hi - lo)
                components[m] = comp
                score += p["weight"] * comp
            score /= total
        rows.append({"digest": c["digest"], "score": score, "components": components})
    rows.sort(key=lambda r: (-(r["score"] if r["score"] is not None else 0.0), r["digest"]))
    for place, row in enumerate(rows, 1):
        row["rank"] = place
    return rows


def family_fields(family) -> list:
    spec = SPECS[family]
    return [{"key": f, "label": LABELS[f], "values": spec.space[f], "texts": [_say(f, v) for v in spec.space[f]],
             "streak": f in spec.streak} for f in spec.fields]


def options_payload() -> dict:
    """What the page needs to draw its controls."""
    return {"fields": [{"key": f, "label": LABELS[f], "values": SPACE[f],
                        "texts": [_say(f, v) for v in SPACE[f]], "streak": f in STREAK} for f in FIELDS],
            "families": {"stud": family_fields("stud"), "draw": family_fields("draw")},
            "methods": METHODS, "metrics": METRICS, "defaults": check_settings({}), "prefs": default_prefs(),
            "ranges": {"count": COUNT_RANGE, "floor": FLOOR_RANGE, "hands": HANDS_RANGE, "budget": BUDGET_RANGE},
            "shipped": [r["label"] for r in SHIPPED_REFS], "formula": formula(default_prefs())}
