"""The stud and draw families of the Design tab: a concept is a board game (today's builder), a stud game or a draw game.

A stud or draw concept is checked here (`normalize`), turned into a PokerKit game (`build_variant`: PokerKit streets from the
fields, see `mixed.build_state`) and described in words (`pattern`, `facts`, `sections`). Nothing here ranks a hand or
decides a winner: PokerKit's own hand types do (the rankings of `mixed.RANKINGS`), and a test checks every one of them, and every
split of two, against an independent evaluator.

The fields of a family are listed in STUD_FIELDS and DRAW_FIELDS. Every field changes what PokerKit deals or plays. A concept
stores `family` only when it is not a board game, so every concept saved before the families existed keeps exactly the fields,
and the digest, it always had.
"""
from math import comb

from . import button as buttons
from . import mixed
from .variants import Variant

FAMILIES = ("board", "stud", "draw")
FAMILY_TEXT = {
    "board": ("Shared board cards", "Hold'em and Omaha shapes: private cards plus a shared board, with an optional single draw."),
    "stud": ("Cards face up to each player", "Stud: each player is dealt cards one street at a time, some face down and some face up."),
    "draw": ("A draw game", "Draw: all cards are private and players exchange some of them between betting rounds."),
}
BETTINGS = ("no-limit", "pot-limit", "fixed-limit")
LAST = ("down", "up")
BRING = ("low", "high")
STUD_PLAYERS, DRAW_PLAYERS = (2, 8), (2, 6)
TOTAL_RANGE = (5, 7)
BET_CAP = (2, 8)
MAX_FIXED = 4000

# Field order is the order the page shows them. `fixed` fields are stored only for fixed-limit betting.
STUD_FIELDS = ("down_start", "up_start", "up_streets", "last_card", "ranking", "betting", "bring", "bring_in", "small_bet",
               "big_bet", "big_bet_from", "bet_cap", "ante", "players", "stack_bb")
DRAW_FIELDS = ("cards", "draws", "max_draw", "ranking", "betting", "small_blind", "big_blind", "small_bet", "big_bet",
               "big_bet_from", "bet_cap", "ante", "players", "stack_bb", "button", "streak_wins", "streak_big_blind")
FIXED_ONLY = {"stud": ("big_bet", "big_bet_from", "bet_cap"), "draw": ("small_bet", "big_bet", "big_bet_from", "bet_cap")}
SHARED = ("family", "name", "pitch", "clock")
STUD_KEYS = set(STUD_FIELDS) | set(SHARED)
DRAW_KEYS = set(DRAW_FIELDS) | set(SHARED)
LABELS = {"family": "Family", "down_start": "Cards dealt face down at the start", "up_start": "Cards dealt face up at the start",
          "up_streets": "Streets after that dealt face up", "last_card": "The last card", "ranking": "Hand ranking",
          "betting": "Betting", "bring": "Bring-in", "bring_in": "Bring-in", "small_bet": "Small bet", "big_bet": "Big bet",
          "big_bet_from": "Big bet from round", "bet_cap": "Bets in a round", "ante": "Ante", "players": "Players",
          "stack_bb": "Starting stack", "cards": "Cards dealt", "draws": "Draws", "max_draw": "Most cards per draw",
          "small_blind": "Small blind", "big_blind": "Big blind", "button": "Button"}

STUD_DEFAULT = {"family": "stud", "name": "My stud game", "pitch": "", "players": 6, "stack_bb": 100, "ante": 1,
                "betting": "fixed-limit", "down_start": 2, "up_start": 1, "up_streets": 3, "last_card": "down", "ranking": "high",
                "bring": "low", "bring_in": 2, "small_bet": 4, "big_bet": 8, "big_bet_from": 3, "bet_cap": 4}
DRAW_DEFAULT = {"family": "draw", "name": "My draw game", "pitch": "", "players": 6, "stack_bb": 100, "ante": 0,
                "betting": "fixed-limit", "small_blind": 1, "big_blind": 2, "cards": 5, "draws": 3, "max_draw": 5,
                "ranking": "low_27", "small_bet": 2, "big_bet": 4, "big_bet_from": 3, "bet_cap": 4}
DEFAULTS = {"stud": STUD_DEFAULT, "draw": DRAW_DEFAULT}

RANKING_NAMES = {"high": "high", "low_a5": "low A-5", "low_27": "low 2-7", "badugi": "badugi", "badugi_high": "badugi (aces high)"}
STUD_RANKING_NAMES = {"high": "High", "low_a5": "Low A-5 (razz)", "low_27": "Low 2-7",
                      "hilo8": "High-low split, low must be eight or better", "hilo": "High-low split, any low (no qualifier)"}


class FamilyError(ValueError):
    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


def family_of(concept) -> str:
    return concept.get("family", "board") if type(concept) is dict else "board"


def _whole(data, key, low, high, label, default):
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise FamilyError(f"{label} must be a whole number from {low} to {high}.", key)
    return value


def _choice(data, key, options, label, default):
    value = data.get(key, default)
    if value not in options or type(value) is not str:
        raise FamilyError(f"{label} must be one of: {', '.join(options)}.", key)
    return value


def tidy(data) -> dict:
    """A copy of a concept's fields without the ones that do not apply to what it is (set sizes of a pot-limit or no-limit game,
    the streak numbers of a rotating button): the page and the generator build concepts from the family's defaults with this."""
    family = data.get("family", "board")
    out = dict(data)
    if family in FIXED_ONLY and out.get("betting") != "fixed-limit":
        for key in FIXED_ONLY[family]:
            out.pop(key, None)
    if family == "draw" and out.get("button") != "winner":
        for key in ("button", "streak_wins", "streak_big_blind"):
            out.pop(key, None)
    return out


def draw_rankings():
    """Every ranking a draw game accepts: the five alone, and every split of two."""
    return list(mixed.DRAW_SINGLES) + list(mixed.DRAW_PAIRS)


def ranking_keys(family, text):
    return mixed.STUD_RANKINGS[text] if family == "stud" else mixed.ranking_keys(text)


def ranking_name(family, text) -> str:
    if family == "stud":
        return STUD_RANKING_NAMES[text]
    keys = ranking_keys("draw", text)
    return " + ".join(mixed.RANKINGS[k]["label"] if len(keys) > 1 else mixed.RANKINGS[k]["solo"] for k in keys) if len(keys) > 1 \
        else mixed.RANKINGS[keys[0]]["solo"]


def total_cards(concept) -> int:
    return concept["down_start"] + concept["up_start"] + concept["up_streets"] + 1


def max_players(concept) -> int:
    """The most players one 52-card deck serves: every player is dealt every card (stud) or the first hand (draw)."""
    each = total_cards(concept) if concept["family"] == "stud" else concept["cards"]
    low, high = STUD_PLAYERS if concept["family"] == "stud" else DRAW_PLAYERS
    return max(1, min(high, (52 - (1 if concept["family"] == "draw" else 0)) // each))


def rounds(concept) -> int:
    return concept["up_streets"] + 2 if concept["family"] == "stud" else concept["draws"] + 1


def unit(concept) -> int:
    """The chip unit stacks are counted in: the big blind of a draw game, the small bet of a stud game."""
    return concept["small_bet"] if concept["family"] == "stud" else concept["big_blind"]


def blinds_of(concept):
    """(small blind or bring-in, big blind or small bet)."""
    return (concept["bring_in"], concept["small_bet"]) if concept["family"] == "stud" else (concept["small_blind"], concept["big_blind"])


def deal_flags(concept) -> tuple:
    """Whether each stud card, in the order dealt, is face up."""
    return ((False,) * concept["down_start"] + (True,) * concept["up_start"] + (True,) * concept["up_streets"]
            + (concept["last_card"] == "up",))


def has_qualifier(concept) -> bool:
    """True when one share of the pot needs a qualifying hand (an eight-or-better low)."""
    if family_of(concept) == "board":
        return concept.get("pot") == "hilo"
    return "low_8" in ranking_keys(concept["family"], concept["ranking"])


def is_split(concept) -> bool:
    if family_of(concept) == "board":
        return concept.get("pot") == "hilo"
    return len(ranking_keys(concept["family"], concept["ranking"])) > 1


# ---------- validation ----------
def normalize(data, base):
    """A stud or draw concept, validated. `base` is the dict `concepts.normalize` has already read the shared fields into
    (name, pitch, ante and so on are validated here for these families); raises FamilyError naming the field."""
    family = data["family"]
    stud = family == "stud"
    default = DEFAULTS[family]
    allowed = STUD_KEYS if stud else DRAW_KEYS
    foreign = sorted(k for k in data if k not in allowed)
    if foreign:
        k = foreign[0]
        raise FamilyError(f"{k!r} is not a field of a {'stud' if stud else 'draw'} game." + (
            " Hole cards, the hand rule, the pot and the draw round belong to board games." if k in
            ("hole_cards", "use", "pot", "draw") else "") + (" Stud has no button." if stud and k in ("button", "streak_wins",
            "streak_big_blind") else "") + (" Stud has no blinds: it has a bring-in and bets." if stud and k in ("small_blind", "big_blind")
                                           else ""), k)
    betting = _choice(data, "betting", BETTINGS, "Betting", default["betting"])
    fixed = betting == "fixed-limit"
    out = {"family": family}
    out["players"] = _whole(data, "players", *(STUD_PLAYERS if stud else DRAW_PLAYERS), "Players", default["players"])
    out["stack_bb"] = _whole(data, "stack_bb", 20, 500, "Starting stack", default["stack_bb"])
    out["ante"] = _whole(data, "ante", 0, 1000, "Ante", default["ante"])
    out["betting"] = betting
    ranking_options = list(mixed.STUD_RANKINGS) if stud else draw_rankings()
    out["ranking"] = _choice(data, "ranking", ranking_options, "Hand ranking", default["ranking"])
    stray = [k for k in FIXED_ONLY[family] if k in data and not fixed]
    if stray:
        raise FamilyError(f"{LABELS[stray[0]]} applies to fixed-limit betting only; {betting} has no set bet sizes.", stray[0])
    if stud:
        out["down_start"] = _whole(data, "down_start", 1, 3, "Cards dealt face down at the start", default["down_start"])
        out["up_start"] = _whole(data, "up_start", 1, 2, "Cards dealt face up at the start", default["up_start"])
        out["up_streets"] = _whole(data, "up_streets", 1, 4, "Streets after that dealt face up", default["up_streets"])
        out["last_card"] = _choice(data, "last_card", LAST, "The last card", default["last_card"])
        out["bring"] = _choice(data, "bring", BRING, "Bring-in", default["bring"])
        out["bring_in"] = _whole(data, "bring_in", 1, 1000, "Bring-in", default["bring_in"])
        out["small_bet"] = _whole(data, "small_bet", 2, 1000, "Small bet", default["small_bet"])
        total = total_cards(out)
        if not TOTAL_RANGE[0] <= total <= TOTAL_RANGE[1]:
            raise FamilyError(f"This game would deal each player {total} cards ({out['down_start']} down and {out['up_start']} up to start, "
                              f"{out['up_streets']} more up, and the last card): a stud hand here is 5 to 7 cards.", "up_streets")
        if out["bring_in"] >= out["small_bet"]:
            raise FamilyError("The bring-in must be smaller than the small bet.", "bring_in")
        if out["ante"] > out["small_bet"]:
            raise FamilyError("The ante cannot be larger than the small bet.", "ante")
        if out["players"] * total > 52:
            raise FamilyError(f"{out['players']} players x {total} cards = {out['players'] * total} cards, and a deck has 52, so every "
                              f"player cannot be dealt every card (there is no shared last card here). Use at most {52 // total} players "
                              "or fewer cards.", "players")
    else:
        out["cards"] = _whole(data, "cards", 4, 7, "Cards dealt", default["cards"])
        out["draws"] = _whole(data, "draws", 1, 3, "Draws", default["draws"])
        out["max_draw"] = _whole(data, "max_draw", 1, out["cards"], "Most cards per draw", out["cards"])
        out["small_blind"] = _whole(data, "small_blind", 1, 1000, "Small blind", default["small_blind"])
        out["big_blind"] = _whole(data, "big_blind", 1, 1000, "Big blind", default["big_blind"])
        if out["small_blind"] > out["big_blind"]:
            raise FamilyError("The small blind cannot be larger than the big blind.", "small_blind")
        if out["ante"] > out["big_blind"]:
            raise FamilyError("The ante cannot be larger than the big blind.", "ante")
        keys = ranking_keys("draw", out["ranking"])
        needs = [mixed.RANKINGS[k]["label"] for k in keys if mixed.RANKINGS[k]["five"]]
        if needs and out["cards"] < 5:
            raise FamilyError(f"{ranking_name('draw', out['ranking'])} needs a five-card hand ({', '.join(needs)}), but only {out['cards']} "
                              "cards are dealt. Deal five or more cards, or rank by badugi (which needs four).", "cards")
        if out["players"] * out["cards"] + 1 > 52:
            raise FamilyError(f"{out['players']} players x {out['cards']} cards = {out['players'] * out['cards']} cards and a deck has 52 "
                              "(one card must stay to be burned before the first draw). Use fewer players or fewer cards.", "players")
        if "button" in data or data.get("button") is not None:
            if data.get("button") not in ("rotate", "winner"):
                raise FamilyError("Button must be one of: rotate, winner.", "button")
        if data.get("button") == "winner":
            out["button"] = "winner"
            out["streak_wins"] = _whole(data, "streak_wins", *buttons.WINS_RANGE, "Wins in a row for the streak", buttons.STREAK_WINS)
            out["streak_big_blind"] = _whole(data, "streak_big_blind", *buttons.BIG_RANGE, "Streak big blind (in big blinds)",
                                             buttons.STREAK_BIG_BLIND)
        elif "streak_wins" in data or "streak_big_blind" in data:
            raise FamilyError("The streak numbers belong to the winner's button: turn that on or remove them.", "streak_wins")
    if fixed:
        unit_ = out["small_bet"] if stud else out["big_blind"]
        if not stud:
            out["small_bet"] = _whole(data, "small_bet", 1, 1000, "Small bet", out["big_blind"])
        out["big_bet"] = _whole(data, "big_bet", out["small_bet"], MAX_FIXED, "Big bet (at least the small bet)", 2 * out["small_bet"])
        out["big_bet_from"] = _whole(data, "big_bet_from", 2, rounds(out), f"The round the big bet starts on (2 to {rounds(out)})",
                                     min(default["big_bet_from"], rounds(out)))
        out["bet_cap"] = _whole(data, "bet_cap", *BET_CAP, "Bets in a round", default["bet_cap"])
    return out


# ---------- the PokerKit game ----------
def rules_for(c) -> mixed.Rules:
    stud = c["family"] == "stud"
    fixed = c["betting"] == "fixed-limit"
    keys = ranking_keys(c["family"], c["ranking"])
    if stud:
        deal = deal_flags(c)
        small = c["small_bet"]
        return mixed.Rules("stud", keys, len(deal), deal, c["down_start"] + c["up_start"], 0, 0, c["bring"], c["betting"],
                           c["big_bet_from"] if fixed else 0, c["bet_cap"] if fixed else 0, 0,
                           0 if not fixed or c["big_bet"] == 2 * small else c["big_bet"])
    small = c["small_bet"] if fixed and c["small_bet"] != c["big_blind"] else 0
    eff = small or c["big_blind"]
    return mixed.Rules("draw", keys, c["cards"], (), 0, c["draws"], c["max_draw"], "", c["betting"],
                       c["big_bet_from"] if fixed else 0, c["bet_cap"] if fixed else 0, small,
                       0 if not fixed or c["big_bet"] == 2 * eff else c["big_bet"])


def pattern(c) -> str:
    """The dealing pattern in words: '2 down, 1 up; then 3 up; last card down: 7 cards'."""
    if c["family"] == "stud":
        parts = [f"{c['down_start']} down, {c['up_start']} up", f"then {c['up_streets']} up"]
        parts.append(f"last card {c['last_card']}")
        return "; ".join(parts) + f": {total_cards(c)} cards"
    split = "once" if c["draws"] == 1 else f"{c['draws']} times"
    limit = "" if c["max_draw"] == c["cards"] else f", at most {c['max_draw']} card{'s' if c['max_draw'] != 1 else ''} each time"
    return f"{c['cards']} cards, all private; exchange cards {split}{limit}"


def street_by_street(c) -> list:
    """One line per betting round: what has just been dealt, and the bet size."""
    out = []
    fixed = c["betting"] == "fixed-limit"
    if c["family"] == "stud":
        flags = deal_flags(c)
        first = c["down_start"] + c["up_start"]
        for number in range(1, rounds(c) + 1):
            name = mixed.stud_street_name(first, number - 1)
            if number == 1:
                dealt = f"{c['down_start']} card{'s' if c['down_start'] != 1 else ''} face down and {c['up_start']} face up"
            else:
                dealt = f"one card face {'up' if flags[first + number - 2] else 'down'}"
            size = ""
            if fixed:
                size = f" Bets are {c['big_bet'] if number >= c['big_bet_from'] else c['small_bet']}."
            out.append(f"{name}: {dealt}.{size}")
        return out
    for number in range(1, rounds(c) + 1):
        if number == 1:
            dealt = f"{c['cards']} cards face down"
            name = "Before the draw"
        else:
            dealt = "draw: each player in turn exchanges cards"
            name = f"After draw {number - 1}" if c["draws"] > 1 else "After the draw"
        size = ""
        if fixed:
            size = f" Bets are {c['big_bet'] if number >= c['big_bet_from'] else c['small_bet']}."
        out.append(f"{name}: {dealt}.{size}")
    return out


def summary(c) -> str:
    return (f"{pattern(c)}. {ranking_name(c['family'], c['ranking'])}; {c['betting']}."
            + (" The button goes to the winner of each hand." if c.get("button") == "winner" else "")
            + (" Thinking time is limited by a chess-style clock." if c.get("clock") else ""))


def build_variant(c) -> Variant:
    rules = rules_for(c)
    stud = c["family"] == "stud"
    types = mixed.hand_types_of(rules.rankings)
    pots = mixed.pot_labels(rules.rankings)
    ace_low = any(mixed.RANKINGS[k]["ace_low"] for k in rules.rankings)        # aces count low in some low or badugi half
    return Variant("concept", c["name"], summary(c), rules.cards, c["betting"], types, pots, board=False, board_cards=0,
                   family=c["family"], draws=0 if stud else c["draws"], group="Stud" if stud else "Draw",
                   table_sizes=tuple(range(2, max_players(c) + 1)), ace_low=ace_low, rules=rules)


# ---------- shipped games as presets ----------
def _preset(key, label, family, **fields):
    base = dict(DEFAULTS[family])
    base.update(fields)
    base.update(key=key, label=label, name=label)
    return base


PRESETS = [
    _preset("razz", "Razz", "stud", ranking="low_a5", bring="high", players=6),
    _preset("stud", "Seven-Card Stud", "stud", ranking="high", bring="low", players=6),
    _preset("stud8", "Seven-Card Stud Hi-Lo (8 or better)", "stud", ranking="hilo8", bring="low", players=6),
    _preset("badugi", "Badugi", "draw", cards=4, max_draw=4, ranking="badugi", players=6),
    _preset("badacey", "Badacey", "draw", cards=5, max_draw=5, ranking="badugi+low_a5", players=6),
    _preset("badeucy", "Badeucy", "draw", cards=5, max_draw=5, ranking="badugi_high+low_27", players=6),
    _preset("stud5low", "Five-Card Stud Low", "stud", down_start=1, up_start=1, up_streets=2, last_card="up", ranking="low_a5", bring="high",
            big_bet_from=3, players=6),
    _preset("lowball27", "2-7 Double Draw (fixed-limit)", "draw", cards=5, max_draw=5, draws=2, ranking="low_27", big_bet_from=2, players=6),
]

def shipped_of(preset_key):
    """The shipped game a preset reproduces, or None (the extra presets are designs, not shipped games)."""
    return preset_key if preset_key in ("razz", "stud", "stud8", "badugi", "badacey", "badeucy") else None


STUD_REFS = [{"label": p["label"], "fields": {k: p[k] for k in ("down_start", "up_start", "up_streets", "last_card", "ranking", "bring",
                                                               "betting", "big_bet_from", "bet_cap") if k in p}, "family": "stud"}
             for p in PRESETS if p["family"] == "stud" and shipped_of(p["key"])]
DRAW_REFS = [{"label": p["label"], "fields": {k: p[k] for k in ("cards", "draws", "max_draw", "ranking", "betting", "big_bet_from", "bet_cap")
                                              if k in p}, "family": "draw"}
             for p in PRESETS if p["family"] == "draw" and shipped_of(p["key"])]
STRUCTURE = {"stud": ("down_start", "up_start", "up_streets", "last_card", "ranking", "bring", "betting", "big_bet_from", "bet_cap"),
             "draw": ("cards", "draws", "max_draw", "ranking", "betting", "big_bet_from", "bet_cap")}


def differing(concept, ref_fields, family):
    """The structure fields in which a stud or draw concept differs from a reference of the same family."""
    out = []
    for field in STRUCTURE[family]:
        if field in ref_fields and field in concept and concept.get(field) != ref_fields[field]:
            out.append(field)
        elif field in ref_fields and field not in concept:
            out.append(field)
    return out


def closest(concept):
    """(label, [fields that differ]) of the nearest shipped game of the same family."""
    refs = STUD_REFS if concept["family"] == "stud" else DRAW_REFS
    best = None
    for ref in refs:
        diff = differing(concept, ref["fields"], concept["family"])
        if best is None or len(diff) < len(best[1]):
            best = (ref["label"], diff)
    return best


def distance_across(concept_family, other_family) -> int:
    """Distance between concepts of different families: every structure field of the concept's family counts, plus the family itself."""
    return len(STRUCTURE[concept_family]) + 1 if concept_family in STRUCTURE else len(STRUCTURE[other_family]) + 1


# ---------- facts ----------
def facts(c) -> list:
    out = []
    stud = c["family"] == "stud"
    total = total_cards(c) if stud else c["cards"]
    if stud:
        flags = deal_flags(c)
        out.append(f"Dealing: {pattern(c)}. "
                   f"{c['players']} players use {c['players'] * total} of 52 cards, so every player is dealt every card"
                   + (f" ({52 - c['players'] * total} cards left over for burns)." if 52 - c['players'] * total else " (no burn cards are possible; an unknown card is burned)."))
        out.append(f"{rounds(c)} betting rounds: " + "; ".join(street_by_street(c)[:1]) + f" The player showing the {'lowest' if c['bring'] == 'low' else 'highest'} "
                   f"up card is forced to open (the bring-in, {c['bring_in']} chips, or a bet of {c['small_bet']}); later rounds open with the "
                   f"best {'low' if mixed.RANKINGS[mixed.STUD_RANKINGS[c['ranking']][0]]['kind'] == 'low' else 'high'} hand showing.")
        out.append(f"At showdown each player makes their best five-card hand from {total} cards: {comb(total, 5)} possible five-card hands.")
    else:
        out.append(f"Dealing: {pattern(c)}. {c['players']} players are dealt {c['players'] * c['cards']} of 52 cards; "
                   f"replacements come from the deck, and when it runs out the discards and burned cards are shuffled back in.")
        keys = ranking_keys("draw", c["ranking"])
        if any(mixed.RANKINGS[k]["five"] for k in keys):
            out.append(f"Five-card hands are made from the best five of the {c['cards']} cards held: {comb(c['cards'], 5)} possible hands."
                       if c["cards"] > 5 else "A five-card hand uses every card held.")
    keys = ranking_keys(c["family"], c["ranking"])
    if len(keys) == 1:
        out.append(f"The pot goes to {mixed.RANKINGS[keys[0]]['text']}.")
    else:
        halves = " and ".join(f"half to {mixed.RANKINGS[k]['text']}" for k in keys)
        out.append(f"The pot is split in two: {halves}. One hand can win both halves.")
    unit_ = unit(c)
    stack = c["stack_bb"] * unit_
    if stud:
        out.append(f"Everyone starts with {stack:,} chips ({c['stack_bb']} small bets); ante {c['ante']}, bring-in {c['bring_in']}, small bet {c['small_bet']}.")
    else:
        out.append(f"Everyone starts with {stack:,} chips ({c['stack_bb']} big blinds), with blinds {c['small_blind']} and {c['big_blind']}"
                   + (f" and an ante of {c['ante']}." if c["ante"] else "."))
    if c["betting"] == "fixed-limit":
        out.append(f"Bets are {c['small_bet']} chips until round {c['big_bet_from'] - 1} and {c['big_bet']} from round {c['big_bet_from']} on, "
                   f"with at most {c['bet_cap']} bets or raises in a round (the first bet counts).")
    elif c["betting"] == "pot-limit":
        out.append("A raise can be as large as the pot after calling, and no larger; the smallest bet is "
                   f"{c['small_bet'] if stud else c['big_blind']}.")
    else:
        out.append(f"Any bet from the minimum raise up to a player's whole stack is allowed; the smallest bet is {c['small_bet'] if stud else c['big_blind']}.")
    if not stud and c.get("button") == "winner":
        out.append(f"After each hand the button moves to the seat of the hand's winner (for a split pot, the winner of the first half: "
                   f"{mixed.RANKINGS[keys[0]]['label']}). After {c['streak_wins']} wins in a row by one player the big blind posts "
                   f"{c['streak_big_blind']} bb until someone else wins a hand.")
    return out


def shape(c) -> str:
    stud = c["family"] == "stud"
    parts = [("stud" if stud else "draw") + f", {total_cards(c) if stud else c['cards']} cards", ranking_name(c["family"], c["ranking"]).lower(),
             c["betting"]]
    if not stud:
        parts.insert(2, f"{c['draws']} draw{'s' if c['draws'] != 1 else ''}")
    parts.append(f"{c['players']} players")
    if c.get("button") == "winner":
        parts.append("winner takes the button")
    return ", ".join(parts)


# ---------- the rules, in words (for the export and the Games and rules page) ----------
def sections(c) -> list:
    """[(heading, [paragraph | ("list", [items])])] for a stud or draw concept, composed from its fields."""
    stud = c["family"] == "stud"
    keys = ranking_keys(c["family"], c["ranking"])
    n = c["players"]
    unit_ = unit(c)
    out = []
    head = [pattern(c).capitalize() + f"; {ranking_name(c['family'], c['ranking']).lower()}; {c['betting']}"
            + ("; the button goes to the winner of each hand." if c.get("button") == "winner" else "."),
            ("list", [f"Players: {n}", ("Ante: " + (f"{c['ante']} from every player" if c["ante"] else "none"))]
             + ([f"Bring-in: {c['bring_in']}; small bet: {c['small_bet']}" + (f"; big bet: {c['big_bet']}" if c["betting"] == "fixed-limit" else "")]
                if stud else [f"Blinds: {c['small_blind']} (small) and {c['big_blind']} (big)"])
             + [f"Starting stacks: {c['stack_bb']} {'small bets' if stud else 'big blinds'} = {c['stack_bb'] * unit_:,} chips"])]
    out.append(("The game", head))
    flags = deal_flags(c) if stud else ()
    deal = ["A standard 52-card deck is shuffled. " + (f"Every player antes {c['ante']}. " if c["ante"] else "")
            + ("Each player is dealt " + f"{c['down_start']} card{'s' if c['down_start'] != 1 else ''} face down and {c['up_start']} face up. "
               if stud else f"Each player is dealt {c['cards']} cards face down. ")]
    lines = []
    if stud:
        first = c["down_start"] + c["up_start"]
        lines.append(f"{mixed.stud_street_name(first, 0)}: the player showing the {'lowest' if c['bring'] == 'low' else 'highest'} up card "
                     f"({'aces are high for this' if c['bring'] == 'low' else 'aces are low for this'}; suits break a tie, in alphabetical order of suit) "
                     f"must bring it in for {c['bring_in']}, or may complete the bet to {c['small_bet']}. Play continues to the left.")
        low_first = mixed.RANKINGS[keys[0]]["kind"] == "low"
        for number in range(2, rounds(c) + 1):
            card = flags[first + number - 2]
            lines.append(f"{mixed.stud_street_name(first, number - 1)}: each player still in is dealt one card face {'up' if card else 'down'}"
                         f"{' (a card is burned first when the deck can spare one)' if True else ''}. The player showing the best "
                         f"{'low' if low_first else 'high'} hand among the up cards acts first.")
        if low_first and keys[0] == "low_27":
            lines.append("The order of action uses PokerKit's lowest-hand ordering of the up cards (aces low), even though the showdown is deuce-to-seven.")
    else:
        lines.append("Before the draw: " + ("the small blind and big blind are posted; " if True else "") + "the player to the left of the big blind acts first"
                     + (" (heads-up, the small blind, who is also the button, starts)." if n == 2 else "."))
        for number in range(1, c["draws"] + 1):
            limit = "" if c["max_draw"] == c["cards"] else f" (at most {c['max_draw']})"
            lines.append(f"Draw {number}: starting left of the button, each player discards any number of cards{limit}, including none (standing pat), "
                         "and receives the same number of replacements from the deck; then betting follows"
                         + ("; the first to act is the first player still in left of the button." if number == 1 else "."))
        lines.append("If the deck runs out, the discards, burned cards and folded hands are shuffled and used.")
    lines.append("Showdown: the players still in show their hands and the pot is awarded as below. If everyone else folds, the last player wins the pot without showing.")
    out.append(("How a hand is dealt and played", deal + [("list", lines)]))
    fixed = c["betting"] == "fixed-limit"
    if fixed:
        text = [f"Fixed-limit: every bet and raise is {c['small_bet']} chips in rounds 1 to {c['big_bet_from'] - 1} and {c['big_bet']} chips from round "
                f"{c['big_bet_from']} on. At most {c['bet_cap']} bets or raises are allowed in a round, the first bet (or completing the bring-in) counting as one."]
    elif c["betting"] == "pot-limit":
        text = [f"Pot-limit: a bet or raise can be as large as the pot after calling, and no larger; the smallest bet or raise is {unit_}."]
    else:
        text = [f"No-limit: a bet or raise can be any amount from the minimum ({unit_}, or the last bet or raise) up to the player's whole stack."]
    out.append(("Betting", text))
    rank = []
    for k in keys:
        rank.append(f"{mixed.RANKINGS[k]['label'] if len(keys) > 1 else mixed.RANKINGS[k]['solo']}: {mixed.RANKINGS[k]['text']}.")
    if len(keys) == 1:
        out.append(("Who wins the pot", [f"The pot goes to {mixed.RANKINGS[keys[0]]['text']}."]))
    else:
        out.append(("Who wins the pot", ["The pot is split in two halves, each awarded separately; one hand can win both halves.",
                                         ("list", rank),
                                         "An odd chip goes to the first half (the pot is divided by PokerKit, and the first winner of a tie takes any remainder)."]))
    return out


def catalog() -> dict:
    """What the page needs for the family builder."""
    return {"families": [{"key": k, "label": FAMILY_TEXT[k][0], "about": FAMILY_TEXT[k][1]} for k in FAMILIES],
            "defaults": DEFAULTS,
            "stud_rankings": [{"key": k, "label": STUD_RANKING_NAMES[k]} for k in mixed.STUD_RANKINGS],
            "draw_rankings": [{"key": k, "label": ranking_name("draw", k), "five": any(mixed.RANKINGS[x]["five"] for x in ranking_keys("draw", k))}
                              for k in draw_rankings()],
            "stud_fields": list(STUD_FIELDS), "draw_fields": list(DRAW_FIELDS), "fixed_only": {k: list(v) for k, v in FIXED_ONLY.items()},
            "presets": PRESETS}
