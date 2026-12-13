"""Playing a tournament (see tourney.py for the rules and the pure state): the hero's table is a `TournamentTable` (a `RingTable` whose
seats are re-drawn between hands as players bust or move), every other table is dealt by the same bot engine, one hand per step, in step
with the hero's hand. No result is faked: a background table is a real PokerKit hand played by the same rule bots, and its hand is kept
in a compact form (who, stacks, actions as letters, the seed that makes the cards).

PLAY CHIPS ONLY: no money is involved anywhere.

Nothing here is a solver; the bots are the built-in hand-tuned rule bots.
"""
import hashlib
import math
import secrets
import time
from random import Random

from . import icm, played, ringplay, rotation as rotations, table_agents, tourney as T, tourneycalib, tourneystore
from .practice import RingSession
from .ringplay import RingError, RingTable
from .variants import VARIANTS, is_pineapple

QUICK_SAMPLES = 6                 # boards a "quick" bot looks at per decision (the usual table uses 40)
DEFAULT_SAMPLES = 40
WAIT_TARGET_MS = 1500             # the wait between the hero's hands that the field size is capped for
ADVANCE_BUDGET_MS = 1200          # the most background work one request does (watch / finish modes)
MAX_ADVANCE_STEPS = 400
POLICIES = ("same", "quick")
POLICY_NAMES = {"same": "The same bots as at your table",
                "quick": "Quick bots on the other tables (the same styles, but each decision looks at only 6 random boards instead of 40, so their judgement of a hand is rougher)"}

# Milliseconds of one hand at one full table (the game's largest table, stacks about 40 big blinds), measured on a 2-core machine by
# `python -m poker_lab.tools.measure_tournament_costs` (with the fast equity code of fastshare.py); docs/TOURNAMENT_TIMINGS.md has the run, and
# the slower numbers from before that code. These are the defaults: a calibration run on the machine that runs the site replaces them.
# {game: (same bots, quick bots)}.
COSTS = {"nlhe": (8.0, 4.9), "plo": (25.9, 11.0), "plo5": (29.4, 12.6), "plo6": (43.4, 20.3), "plo8": (46.8, 18.9), "bigo": (60.4, 20.7), "lhe": (12.7, 6.2), "lo8": (56.2, 31.6), "dramaha": (28.3, 13.8), "razz": (14.4, 5.9), "badugi": (62.0, 19.5), "stud": (28.9, 5.8), "stud8": (25.3, 8.4), "badacey": (98.1, 15.2), "badeucy": (89.9, 14.8), "td27": (43.0, 9.7),
         "sd": (10.6, 4.4), "cour": (35.0, 15.0), "cour8": (62.8, 27.9),
         "pine": (32.2, 10.8), "cpine": (72.8, 10.8), "lpine": (18.9, 9.0),
         "fpine": (56.3, 15.8), "fcpine": (256.1, 45.6), "flpine": (38.9, 13.6), "ppine": (29.6, 10.5), "pcpine": (94.8, 17.3), "plpine": (20.3, 8.2)}


SPOT_NOTE_SHORT = ("The ICM shove-or-fold charts are not available for this game: they are models of 52-card Hold'em with a small and a big blind, "
                   "and Short Deck has 36 cards and one button blind.")
SPOT_NOTE_COURCHEVEL = ("The ICM shove-or-fold charts are not available for this game: they are models of Hold'em with two hole cards, "
                        "and a Courchevel hand has five.")
SPOT_NOTE_PINEAPPLE = ("The ICM shove-or-fold charts are not available for this game: they are models of Hold'em with two hole cards, "
                       "and a Pineapple hand has three until the discard.")


class TourneyPlayError(RingError):
    pass


# ---------- what a game costs, and the field it can offer ----------
def cost_ms(game, policy="same", costs=None):
    row = (costs or COSTS).get(game)
    if row is None:
        raise TourneyPlayError("This game has no measured cost")
    return row[0 if policy == "same" else 1]


def max_tables(games, policy="same", costs=None):
    """How many tables the wait target allows when the other tables play these games with this policy (the hero's table is dealt hand by hand
    as the person plays, so it costs no wait): at most MAX_TABLES. 1 means only a sit-and-go."""
    worst = max(cost_ms(g, policy, costs) for g in games)
    return max(1, min(T.MAX_TABLES, 1 + int(WAIT_TARGET_MS // worst)))


def quick_needed(games, costs=None):
    """The quick setting is offered only for games whose real bots are too slow for a full 20-table field."""
    return max_tables(games, "same", costs) < T.MAX_TABLES


def seat_limit(games):
    """The most players one table can seat for every game in the list (and at most nine)."""
    sizes = rotations.rotation_sizes(list(games))
    return max(sizes) if sizes else 0


def field_limit(games, kind, policy, seats, costs=None):
    if kind == "sng":
        return seats
    return max_tables(games, policy, costs) * seats


FIELD_PICKS = (9, 16, 18, 27, 45, 90, 180)       # the quick picks of the lobby: a sit-and-go, and the usual multi-table sizes


def layout(field, seats):
    """The table sizes of a field at `seats` a table, biggest first: as many tables as needed, the players dealt round-robin (the same split
    `tourney.Tournament` makes). 16 at 9 seats is [8, 8]; 16 at 6 seats is [6, 5, 5]."""
    count = max(1, math.ceil(field / seats))
    base, extra = divmod(field, count)
    return [base + 1] * extra + [base] * (count - extra)


def layout_text(field, sizes):
    """"16 players: 2 tables of 8" or "16 players: 3 tables: 6, 5 and 5" (the words of the lobby)."""
    if len(sizes) == 1:
        return f"{field} players: one table"
    if len(set(sizes)) == 1:
        return f"{field} players: {len(sizes)} tables of {sizes[0]}"
    runs = [(n, sizes.count(n)) for n in sorted(set(sizes), reverse=True)]
    if len(sizes) <= 4:
        return f"{field} players: {len(sizes)} tables: " + ", ".join(str(n) for n in sizes[:-1]) + f" and {sizes[-1]}"
    return f"{field} players: {len(sizes)} tables, " + " and ".join(f"{c} of {n}" for n, c in runs)


def field_picks(games, seats, policy="same", costs=None):
    """The quick picks the lobby shows for these games at this table size: each size in FIELD_PICKS that is allowed, with its layout stated.
    A pick up to one table is a sit-and-go; a bigger one is a multi-table event, allowed when the wait target and the table cap allow it."""
    limit = field_limit(games, "mtt", policy, seats, costs)
    out = []
    for field in FIELD_PICKS:
        sizes = layout(field, seats)
        kind = "sng" if field <= seats else "mtt"
        if kind == "mtt" and (field > limit or len(sizes) > T.MAX_TABLES):
            continue
        out.append({"field": field, "kind": kind, "tables": len(sizes), "sizes": sizes, "text": layout_text(field, sizes)
                    + (" (sit-and-go)" if kind == "sng" else "")})
    return out


def playable_games():
    """The games a tournament can be played in: the playable ones whose cost per hand is measured (COSTS), which the wait target needs."""
    return [k for k, v in VARIANTS.items() if ringplay.playable(v) and k in COSTS]


def catalog(costs=None):
    """What the lobby needs, with no table: structures, games with their limits, the mixes. `costs` are the calibrated costs of this
    computer (see `costs_of`), when there are any."""
    table = costs or COSTS
    games = []
    for key in playable_games():
        v = VARIANTS[key]
        sizes = rotations.game_sizes(key)
        item = {"key": key, "name": v.name, "family": v.family, "structure": v.structure, "max_seats": max(sizes), "sizes": list(sizes)}
        if key in table:
            item.update(ms_same=table[key][0], ms_quick=table[key][1], max_tables_same=max_tables([key], "same", costs),
                        max_tables_quick=max_tables([key], "quick", costs), quick=quick_needed([key], costs))
        games.append(item)
    mixes = [{"key": k, "name": rotations.PRESETS[k][0], "about": rotations.PRESETS[k][2], "games": list(rotations.PRESETS[k][1]),
              "sizes": list(rotations.rotation_sizes(rotations.PRESETS[k][1]))}
             for k in rotations.PRESET_ORDER if rotations.PRESETS[k][1]]
    return {"structures": [{"key": k, "name": T.PRESETS[k]["name"], "kind": T.PRESETS[k]["kind"], "about": T.PRESETS[k]["about"],
                            "start_stack": T.PRESETS[k]["start_stack"], "length": T.PRESETS[k]["length"],
                            "levels": T.PRESETS[k]["levels"]} for k in T.PRESET_ORDER],
            "games": games, "mixes": mixes, "kinds": list(T.KINDS), "max_field": T.MAX_FIELD, "max_tables": T.MAX_TABLES,
            "buy_in": T.DEFAULT_BUY_IN, "buy_in_range": list(T.BUY_IN_RANGE), "level_hands": list(T.LEVEL_HANDS), "level_minutes": list(T.LEVEL_MINUTES),
            "mix_presets": [{"key": key, "name": name, "about": about} for key, name, about, _ in MIX_PRESETS], "styles": list(STYLE_KEYS),
            "mix_line": MIX_LINE, "wait_target_ms": WAIT_TARGET_MS, "policies": [{"key": k, "label": POLICY_NAMES[k]} for k in POLICIES],
            "quick_samples": QUICK_SAMPLES, "icm_exact_max": icm.EXACT_MAX, "model": icm.MODEL,
            "honest": ("Play chips only: there is no money in this game. The other players are the built-in rule bots, not people. Tables you are not at "
                       "are really dealt, hand by hand, by the same bots."),
            "rules": [
                "All tables play in step: one hand on every table for each hand at yours, and levels count those hands.",
                "A player with no chips is out. Players out on the same hand finish in order of their stack at the start of that hand; equal stacks tie and share the prizes.",
                "The button moves to the next player with chips (no dead button). Heads-up the button is the small blind.",
                "Balancing: when the biggest table has two or more players more than the smallest, the player who would be the next big blind moves, and sits as the big blind of his new table.",
                "A table breaks when the players left fit one table fewer; the last break redraws the final table.",
                "After the last level the blinds double every level, so every tournament ends.",
                "Limit games: the big blind is the small bet. Stud: the big blind is the small bet, the small blind the bring-in, and the ante is the level's ante (a quarter of the big blind if the level has none)."]}


# ---------- the opponents: one style for all, a mixed table, or a mix you choose ----------
STYLE_KEYS = tuple(p.key for p in table_agents.PROFILES)                   # the ten built-in styles, in the order of the lobby
OPPONENT_MODES = ("same", "mixed", "chosen")
# Presets that fill the counts of "Choose the mix": a share of the opponents per style (the last rows are rounded to whole players).
MIX_PRESETS = (
    ("mixed-bag", "Mixed bag", "An even spread over all ten styles.", {k: 1 for k in STYLE_KEYS}),
    ("tight-field", "Tight field", "Mostly tight-aggressive players, rocks and nits, with a few steady regulars.",
     {"tag": 3, "tight": 3, "nit": 3, "balanced": 1}),
    ("loose-wild", "Loose and wild", "Loose-aggressive players, maniacs, kamikazes, calling stations and a few on tilt.",
     {"lag": 6, "maniac": 5, "kamikaze": 3, "fish": 4, "tilt": 2}),
    ("regulars-maniacs", "Mostly regulars with two maniacs", "Steady regulars and tight-aggressive players, and two maniacs.",
     {"balanced": 3, "tag": 2}),
    ("stations", "Calling stations", "Mostly calling stations, with a few steady regulars and rocks.", {"fish": 14, "balanced": 3, "tight": 3}),
)
MIX_BY_KEY = {key: (name, about, weights) for key, name, about, weights in MIX_PRESETS}


def _apportion(weights, total):
    """Whole numbers in proportion to `weights` that add up to `total` (largest remainders; ties go to the earlier style)."""
    names = [k for k in STYLE_KEYS if weights.get(k)]
    if not names or total <= 0:
        return {}
    whole = sum(weights[k] for k in names)
    raw = {k: total * weights[k] / whole for k in names}
    out = {k: int(raw[k]) for k in names}
    for k in sorted(names, key=lambda n: (-(raw[n] - out[n]), STYLE_KEYS.index(n)))[:total - sum(out.values())]:
        out[k] += 1
    return {k: v for k, v in out.items() if v}


def preset_counts(key, bots):
    """The counts a preset gives for this many opponents: {style: count}, in the order of the lobby, adding up to `bots`."""
    if key not in MIX_BY_KEY:
        raise TourneyPlayError("Unknown field mix: " + ", ".join(MIX_BY_KEY))
    weights = MIX_BY_KEY[key][2]
    if key == "regulars-maniacs":                              # exactly two maniacs (fewer when there are fewer opponents), the rest as the weights say
        maniacs = min(2, bots)
        rest = _apportion(weights, bots - maniacs)
        rest["maniac"] = maniacs
        return {k: rest[k] for k in STYLE_KEYS if rest.get(k)}
    return _apportion(weights, bots)


def parse_counts(counts, bots):
    """Validated counts of a chosen mix: {style: count} with whole numbers that add up to `bots` (styles with none left out, lobby order)."""
    if type(counts) is not dict:
        raise TourneyPlayError(f"Choose the styles of all {bots} opponents")
    for key, n in counts.items():
        if key not in STYLE_KEYS:
            raise TourneyPlayError("Unknown opponent style: " + str(key)[:30])
        if type(n) is not int or n < 0:
            raise TourneyPlayError("Each count must be a whole number, 0 or more")
    total = sum(counts.values())
    if total != bots:
        raise TourneyPlayError(f"Choose {bots} opponent{'' if bots == 1 else 's'}: {total} of {bots} chosen" + (f" ({total - bots} too many)" if total > bots else f" ({bots - total} to go)") + ".")
    return {k: counts[k] for k in STYLE_KEYS if counts.get(k)}


def mix_name(opponents, bots):
    """What the history calls this field: the preset a chosen mix equals, 'Custom mix', 'Mixed table', or 'All <style>'."""
    mode = opponents["mode"]
    if mode == "same":
        return "All " + table_agents.PROFILE_BY_KEY[opponents["style"]].label
    if mode == "mixed":
        return "Mixed table"
    for key, name, _, _ in MIX_PRESETS:
        if preset_counts(key, bots) == opponents["counts"]:
            return name
    return "Custom mix"


def parse_opponents(data, field):
    """The validated opponents of a request: {mode, style | counts, name}. Raises TourneyPlayError."""
    opponents = data.get("opponents") or {"mode": "same", "style": "balanced"}
    mode = opponents.get("mode", "same") if type(opponents) is dict else None
    if mode not in OPPONENT_MODES:
        raise TourneyPlayError("opponents must say mode: same, mixed or chosen")
    out = {"mode": mode}
    if mode == "chosen":
        out["counts"] = parse_counts(opponents.get("counts"), field - 1)
    else:
        style = opponents.get("style", "balanced")
        if type(style) is not str or style not in table_agents.PROFILE_BY_KEY:
            raise TourneyPlayError("Unknown opponent style")
        out["style"] = table_agents.PROFILE_BY_KEY[style].key
    out["name"] = mix_name(out, field - 1)
    return out


def chosen_styles(seed, counts):
    """One style per opponent from the chosen counts, in an order drawn from the tournament's seed alone."""
    pool = [k for k in STYLE_KEYS for _ in range(counts.get(k, 0))]
    Random(f"mix:{seed}").shuffle(pool)
    return pool


# ---------- a request, validated ----------
def _whole(data, key, low, high, default=None):
    value = data.get(key, default)
    if type(value) is not int or not low <= value <= high:
        raise TourneyPlayError(f"{key} must be a whole number from {low} to {high}")
    return value


MIX_LINE = ("A mix changes game every N hands of the tournament (one hand on every table counts as one), not when the blinds go up.")
MIX_OWN_LINE = "A game with a number of hands of its own in your mix plays that many; the others play the mix's own number."


def _slots_of(entries):
    """The games of a mix with their own number of hands, for the saved config: [{game, hands or None}]."""
    return [{"game": e.game, "hands": e.hands} for e in entries]


def _saved_mix(data, lab):
    """The rotation block of a request that names one of this account's saved mixes: its games and lengths copied (a snapshot, so a later edit
    or delete of the mix changes nothing about this event). Raises TourneyPlayError with the sentence that says why not."""
    from . import mixes
    mix_id = data.get("saved")
    if type(mix_id) is not str or lab is None:
        raise TourneyPlayError("Pick one of your saved mixes")
    try:
        row, info = mixes.stored_one(lab, mix_id)
    except mixes.MixError:
        raise TourneyPlayError("Unknown mix: it is not among your saved mixes") from None
    why = mix_problem(info)
    if why:
        raise TourneyPlayError(f"{row['name']}: {why}")
    d = info["definition"]
    try:
        rot = rotations.build("custom", d["games"], "hands", d["n"], big_fraction=d["big_fraction"], ident="mix-" + row["id"], name=row["name"])
    except rotations.RotationError as exc:
        raise TourneyPlayError(f"{row['name']}: {exc}") from None
    names = [{"game": e.game, "name": VARIANTS[e.game].name, "hands": e.hands} for e in rot.entries]
    return rot, {"preset": "custom", "games": list(rot.games), "slots": _slots_of(rot.entries), "n": rot.n, "big_fraction": rot.big_fraction,
                 "name": rot.name, "id": rot.id,
                 "saved": {"id": row["id"], "name": row["name"], "rule": d["rule"], "n": d["n"], "games": names}}


def mix_problem(info):
    """Why a saved mix (an `inspect` answer of mixes.py) cannot be a tournament's game list, or None. A game with no measured cost, or a designed
    game, is named; nothing is dropped from the list silently."""
    d = info["definition"]
    if d is None:
        return info["problem"]
    for slot in d["games"]:
        key = slot["game"]
        if key.startswith(rotations.CONCEPT_PREFIX):
            return f"contains {slot.get('name') or key[len(rotations.CONCEPT_PREFIX):]}, which is not available in tournaments yet (a game from the Design tab has no measured cost)"
    for slot in d["games"]:
        key = slot["game"]
        if key in VARIANTS and key not in COSTS:
            return f"contains {VARIANTS[key].name}, which is not available in tournaments yet"
    if not info["ok"]:
        return info["problem"]
    if d["rule"] == "dealer":
        return "uses dealer's choice, which is not a tournament format"
    sizes = rotations.rotation_sizes([s["game"] for s in d["games"]])
    if not sizes or max(sizes) < 3:
        return "no table size suits every game in this mix"
    return None


def my_mixes(lab, costs=None):
    """The saved mixes of this account for the lobby: each with whether a tournament can use it, and the reason when not. Never drops one."""
    from . import mixes
    out = []
    for row, info in mixes.stored_all(lab):
        d = info["definition"]
        why = mix_problem(info)
        item = {"key": "my:" + row["id"], "id": row["id"], "name": row["name"], "enabled": why is None, "reason": why,
                "rule": d and d["rule"], "n": d and d["n"],
                "games": [{"game": s["game"], "name": s.get("name") or (VARIANTS[s["game"]].name if s["game"] in VARIANTS else s["game"]), "hands": s.get("hands")}
                          for s in (d["games"] if d else [])]}
        if why is None:
            keys = [s["game"] for s in d["games"]]
            item.update(sizes=list(rotations.rotation_sizes(keys)), max_tables_same=max_tables(keys, "same", costs),
                        max_tables_quick=max_tables(keys, "quick", costs), quick=quick_needed(keys, costs),
                        order=" then ".join(f"{g['name']} ({g['hands'] or d['n']})" for g in item["games"]))
        out.append(item)
    return {"mixes": out, "line": MIX_LINE, "own_line": MIX_OWN_LINE}


def _basics(data, costs=None, lab=None):
    """The game (or mix), table size and bot policy of a request: (games, rotation, game, sizes, seats, policy). Raises TourneyPlayError."""
    mix = data.get("rotation")
    if mix is not None:
        if data.get("game") not in (None, ""):
            raise TourneyPlayError("Pick one game or a mix, not both")
        if type(mix) is dict and "saved" in mix:
            if set(mix) != {"saved"}:
                raise TourneyPlayError("A saved mix is named by its id alone")
            rot, rotation = _saved_mix(mix, lab)
            games, game = list(rot.games), None
        else:
            try:
                rot = rotations.parse({**(mix if type(mix) is dict else {}), "rule": "hands"}) if type(mix) is dict else None
            except rotations.RotationError as exc:
                raise TourneyPlayError(str(exc)) from None
            if rot is None or rot.rule != "hands" or (mix.get("preset") == "dealer"):
                raise TourneyPlayError("A tournament mix changes the game every N hands: dealer's choice and orbit changes are not offered")
            games = list(rot.games)
            rotation = {"preset": mix.get("preset"), "games": list(rot.games) if mix.get("preset") in ("custom",) else None, "n": rot.n,
                        "big_fraction": rot.big_fraction, "name": rot.name, "id": rot.id}
            if any(e.hands is not None for e in rot.entries):
                rotation["slots"] = _slots_of(rot.entries)
            game = None
    else:
        game = data.get("game", "nlhe")
        v = VARIANTS.get(game) if type(game) is str else None
        if not ringplay.playable(v):
            raise TourneyPlayError("Tournaments are played in the PokerKit games, not in Kuhn or Leduc")
        games, rotation = [game], None
    left_out = [VARIANTS[g].name for g in games if g not in COSTS]
    if left_out:
        raise TourneyPlayError(f"{', '.join(left_out)} {'is' if len(left_out) == 1 else 'are'} not offered in tournaments yet: the cost of a hand "
                               "has not been measured for it")
    sizes = rotations.rotation_sizes(games)
    if not sizes or max(sizes) < 3:
        raise TourneyPlayError("No table size suits every game in this list")
    seats = data.get("seats", min(9, max(sizes)))
    if type(seats) is not int or seats not in sizes or seats < 2:
        raise TourneyPlayError("seats must be one of: " + ", ".join(str(n) for n in sizes))
    policy = data.get("policy", "same")
    if policy not in POLICIES:
        raise TourneyPlayError("policy must be same or quick")
    if policy == "quick" and not quick_needed(games, costs):
        raise TourneyPlayError("The quick setting is only offered for games whose real bots are too slow for a full field")
    return games, rotation, game, sizes, seats, policy


def parse_config(data, costs=None, lab=None):
    """The validated configuration of a tournament from a request. Everything the page says is checked here. `costs` are the calibrated
    costs of this computer, when there are any (see `costs_of`); the default table is used otherwise."""
    if type(data) is not dict:
        raise TourneyPlayError("The request must be an object")
    kind = data.get("kind", "sng")
    if kind not in T.KINDS:
        raise TourneyPlayError("kind must be sng or mtt")
    seed = _whole(data, "seed", 0, 2 ** 53 - 1, 0)
    games, rotation, game, sizes, seats, policy = _basics(data, costs, lab)
    structure = data.get("structure")
    if type(structure) is str:
        try:
            structure_key, structure = structure, T.preset_structure(structure)
        except T.TourneyError as exc:
            raise TourneyPlayError(str(exc)) from None
    else:
        structure_key = None
        try:
            structure = T.parse_structure(structure)
        except T.TourneyError as exc:
            raise TourneyPlayError(str(exc)) from None
    field = _whole(data, "field", 2, T.MAX_FIELD, 9 if kind == "sng" else 18)
    limit = field_limit(games, kind, policy, seats, costs)
    if kind == "sng" and field > seats:
        raise TourneyPlayError(f"A sit-and-go has one table: at most {seats} players here")
    if kind == "mtt":
        if field <= seats:
            raise TourneyPlayError(f"A multi-table event needs more than {seats} players")
        if field > limit:
            tables = max_tables(games, policy, costs)
            why = (f"At most {tables} tables with these bots keeps the wait between your hands under about 1.5 seconds"
                   if tables < T.MAX_TABLES else f"At most {T.MAX_TABLES} tables")
            raise TourneyPlayError(f"{why}: {limit} players at {seats} seats.")
    buy_in = _whole(data, "buy_in", *T.BUY_IN_RANGE, T.DEFAULT_BUY_IN)
    payouts = data.get("payouts")
    payout_mode = "survivor" if payouts == "survivor" else "table"       # the one named format; anything else is a list of percentages or nothing
    try:
        bps = (T.bps_of(T.survivor_prizes(field, buy_in)) if payout_mode == "survivor"
               else T.default_payouts(field) if payouts is None else T.parse_payouts(payouts, field))
    except T.TourneyError as exc:
        raise TourneyPlayError(str(exc)) from None
    opponents = parse_opponents(data, field)
    return {"kind": kind, "game": game, "rotation": rotation, "games": games, "seats": seats, "policy": policy, "structure": structure,
            "structure_key": structure_key, "field": field, "buy_in": buy_in, "bps": bps, "payout_mode": payout_mode, "seed": seed,
            "opponents": opponents,
            "hero_name": played.hero_name(data.get("player_name")), "cards_up": bool(data.get("cards_up") is True)}


def game_label(config):
    if config["rotation"]:
        return config["rotation"]["name"]
    return VARIANTS[config["game"]].name


def game_id(config):
    return config["rotation"]["id"] if config["rotation"] else config["game"]


def _seed_of(*parts):
    return int(hashlib.sha256(":".join(str(p) for p in parts).encode()).hexdigest()[:12], 16)


# ---------- the game ----------
class TourneyGame:
    """A tournament being played: the pure `Tournament`, the rule that picks each hand's game, the bots' setups, and the hero's table."""

    def __init__(self, config, tournament=None, pid_setups=None, hands_dealt=0, tid=None, session_id=None, factory=None):
        self.config = config
        self.id = tid or secrets.token_hex(6)
        self.session_id = session_id
        self.factory = factory or table_agents.make_agent
        self.samples = DEFAULT_SAMPLES
        self.quick = QUICK_SAMPLES if config["policy"] == "quick" else DEFAULT_SAMPLES
        self.pid_setups = {int(k): v for k, v in (pid_setups or {}).items()}          # pid -> parsed seat setup (see table_agents.parse_setup)
        self.games = list(config["games"])
        self.per_game = config["rotation"]["n"] if config["rotation"] else 1
        self.rotation = None
        self.lengths = [1]                                    # hands of each game's block (a single game: every hand is its block)
        if config["rotation"]:
            r = config["rotation"]
            slots = r.get("slots")                            # a game with a number of its own (a saved mix, or a custom list with lengths)
            self.rotation = rotations.build(r["preset"], [dict(s) for s in slots] if slots else r["games"], "hands", r["n"],
                                            big_fraction=r["big_fraction"], ident=r["id"] if slots else None, name=r["name"] if slots else None)
            self.lengths = [e.hands or r["n"] for e in self.rotation.entries]
        if tournament is None:
            seed, field = config["seed"], config["field"]
            opp = config["opponents"]
            styles = [None] + (table_agents.mixed_styles(seed, field)[1:] if opp["mode"] == "mixed" else chosen_styles(seed, opp["counts"])
                               if opp["mode"] == "chosen" else [opp["style"]] * (field - 1))
            names = self._names(config["hero_name"], styles)
            tournament = T.Tournament(config["structure"], field, seed, config["kind"], config["seats"], [b / 100 for b in config["bps"]], config["buy_in"],
                                      config["hero_name"], styles, names, game_label(config), payout_mode=config.get("payout_mode", "table"))
        self.t = tournament
        self.hero_name = tournament.player(tournament.hero)["name"]
        self.hands_dealt = hands_dealt
        self.table = None
        self.info = None               # begin_step's answer for the hand being played
        self.stepped = True            # the step of the last hand is complete (no hand in progress)
        self.new_events = []
        self.step_hands = []           # compact hands of the last step's background tables
        self.hero_out = not tournament.player(tournament.hero)["alive"]
        self.table_events = []

    @staticmethod
    def _names(hero, styles):
        out = [hero]
        for pid in range(1, len(styles)):
            out.append(f"Bot {pid} · {ringplay.SHORT[styles[pid]]}")
        if hero.lower() in {n.lower() for n in out[1:]}:
            out[0] = hero[:33] + " (you)"
        return out

    # ---- which game, which bot ----
    def block_at(self, step):
        """(position in the mix, hand of the block 1-based, hands in the block) of a step (1-based): the blocks follow each other, each as long as
        its game's own number of hands (the mix's number for a game with none), and then the mix starts again."""
        pos = (step - 1) % sum(self.lengths)
        for index, length in enumerate(self.lengths):
            if pos < length:
                return index, pos + 1, length
            pos -= length
        raise AssertionError("unreachable")

    def game_at(self, step):
        """The game of this step (1-based): one game, or the mix's block for this hand count."""
        return self.games[self.block_at(step)[0]]

    def plan_at(self, step):
        r = self.rotation
        if r is None:
            return None
        idx, inside, length = self.block_at(step)
        return rotations.Plan(idx, r.entries[idx], inside, length, step > 1 and inside == 1 and len(r.entries) > 1,
                              (idx + 1) % len(r.entries), None)

    def style_of(self, pid):
        setup = self.pid_setups.get(pid)
        if setup is not None:
            return setup["base"]
        return self.t.players[pid]["style"] or "balanced"

    def agent_for(self, pid, samples):
        setup = self.pid_setups.get(pid)
        if setup is not None and setup["custom"]:
            return table_agents.make_tuned_agent(setup, samples)
        return self.factory(self.style_of(pid), self.t.players[pid]["mood"] > 0, samples)

    def tuned(self):
        """The bots the player changed from the seat panel: {player id: the name of the setup it has now}."""
        return {pid: setup["label"] for pid, setup in sorted(self.pid_setups.items())}

    def shown_style(self, pid):
        """The style a seat shows now: its drawn style, or "custom" once the sliders were moved."""
        setup = self.pid_setups.get(pid)
        return "custom" if setup is not None and setup["custom"] else self.style_of(pid)

    def field_mix(self):
        """The opponents by style: how many started and how many are left (by the style each seat shows now), for the details panel."""
        t = self.t
        started, left = {}, {}
        for p in t.players:
            if p["id"] == t.hero:
                continue
            started[p["style"]] = started.get(p["style"], 0) + 1
            if p["alive"]:
                shown = self.shown_style(p["id"])
                left[shown] = left.get(shown, 0) + 1
        rows = [{"style": k, "started": started.get(k, 0), "left": left.get(k, 0)} for k in STYLE_KEYS + ("custom",) if started.get(k) or left.get(k)]
        return {"name": self.config["opponents"].get("name"), "mode": self.config["opponents"]["mode"], "rows": rows, "tuned": len(self.pid_setups)}

    def remember_setup(self, pid, setup):
        if setup is None:
            self.pid_setups.pop(pid, None)
        else:
            self.pid_setups[pid] = setup

    # ---- the hero's table ----
    def make_table(self):
        self.table = TournamentTable(self)
        return self.table

    def begin_hand(self, now=None):
        """The next step: settle the level, seat the hero's table as it now is, and say what is dealt. The caller then deals it."""
        t = self.t
        if now is not None:
            t.tick(now)
        self.info = t.begin_step()
        self.stepped = False
        self.new_events = []
        if self.table is not None and not self.hero_out:
            self.table.begin(self.info)
        return self.info

    def finish_hand(self):
        """The hero's hand is over: play every other table's hand, apply the step, save nothing (the caller saves). Idempotent."""
        if self.stepped:
            return self.new_events
        t, table = self.t, self.table
        tno = t.hero_table()
        stacks = {pid: table.stacks[seat] for seat, pid in enumerate(table.pids)}
        t.record(tno, stacks, table.button)
        self.table.pull_moods()
        self._play_tables(skip=tno)
        return self._close_step()

    def _close_step(self):
        t = self.t
        self.new_events = t.end_step()
        self.stepped = True
        self.hero_out = not t.player(t.hero)["alive"]
        return self.new_events

    def _play_tables(self, skip=None):
        """Deal this step's hand at every table except `skip` (the hero's, played by the person)."""
        self.step_hands = []
        info = self.info
        for no, ts in info["tables"].items():
            if no == skip:
                continue
            stacks, button, compact = self.play_table(no, ts, info["level"], info["step"])
            self.t.record(no, stacks, button)
            self.step_hands.append(compact)

    def play_table(self, no, ts, level, step):
        """One real hand at one table, dealt and played by the bots. Returns ({pid: stack after}, the button seat, the compact record)."""
        seats, stacks, count = ts["seats"], ts["stacks"], len(ts["seats"])
        button = ts["button"] if ts["fresh"] else (ts["button"] + 1) % count
        order = [(button + 1 + i) % count for i in range(count)]
        if count == 2:
            order = [order[-1], order[0]]
        key = self.game_at(step)
        variant = VARIANTS[key]
        small, big, ante = T.stakes_for(variant.family, variant.structure, level, variant.short)
        names = [f"P{seats[i]}" for i in order]
        record = {"title": f"Table {no}", "variant": key, "blinds": {"small": small, "big": big, "ante": ante}, "board": "", "actions": [],
                  "players": [{"name": names[j], "stack": stacks[order[j]], "cards": ""} for j in range(count)]}
        seed = _seed_of("hand", self.t.seed, step, no)
        session = RingSession(record, names[0], key, "fresh", seed)
        session.blinds = (small, big)
        samples = self.quick
        agents, rngs = [], []
        for name in session.names:
            pid = int(name[1:])
            agents.append(self.agent_for(pid, samples))
            rngs.append(Random(seed * 16 + seats.index(pid) + 1))
        table_agents.play_out(session, agents, rngs)
        out = {}
        for name in session.names:
            out[int(name[1:])] = session.state.stacks[session.seat_of[name]]
        if sum(out.values()) != sum(stacks):
            raise RuntimeError("chips were not conserved in a background hand")
        hits = ringplay.tilt_hits(session, big)
        for name in session.names:
            pid = int(name[1:])
            p = self.t.players[pid]
            if p["style"] == "tilt" and not (self.pid_setups.get(pid) or {}).get("custom") and self.style_of(pid) == "tilt":
                p["mood"] = table_agents.TILT_HANDS if name in hits else max(0, p["mood"] - 1)
        order_pids = [int(n[1:]) for n in session.names]
        before = [stacks[seats.index(p)] for p in order_pids]
        compact = {"t": no, "n": step, "lv": level["index"] + 1, "g": key, "x": seed, "p": order_pids, "s": before,
                   "a": _letters(session), "d": [out[p] - b for p, b in zip(order_pids, before)],
                   "sd": 1 if session.summary and session.summary.get("showdown") else 0}
        return out, button, compact

    # ---- after the hero is out, or for a bot-only run ----
    def play_step_bots(self, now=None):
        """A whole step with nobody at the keyboard: every table (the hero's included) is dealt by the bots."""
        if now is not None:
            self.t.tick(now)
        self.info = self.t.begin_step()
        self.new_events = []
        self._play_tables()
        return self._close_step()

    def advance(self, steps=1, budget_ms=ADVANCE_BUDGET_MS):
        """Play steps with the bots, at most `steps` and at most the time budget. Returns {steps, events, done}."""
        started = time.perf_counter()
        events, done_steps = [], 0
        while not self.t.finished and done_steps < steps:
            events += self.play_step_bots()
            done_steps += 1
            if (time.perf_counter() - started) * 1000 >= min(budget_ms, ADVANCE_BUDGET_MS):
                break
        return {"steps": done_steps, "events": events, "done": self.t.finished}

    def run_to_end(self):
        while not self.t.finished:
            self.play_step_bots()
        return self.t

    # ---- what the page sees ----
    def pid_name(self, pid):
        return self.t.players[pid]["name"]

    def spot_link(self):
        """The data for "Check this spot" when the hero is at 15 big blinds or fewer and the field is small enough for ICM, else None."""
        t, view = self.t, None
        alive = t.alive()
        hero = t.player(t.hero)
        lv = t.blinds()
        if self.spot_note() or not hero["alive"] or len(alive) > icm.EXACT_MAX or len(alive) < 2 or hero["stack"] > 15 * lv["bb"] or hero["stack"] < lv["bb"] + lv["ante"]:
            return None
        others = [p for p in alive if p["id"] != t.hero]
        caller = max(others, key=lambda p: (p["stack"], -p["id"]))
        order = [hero] + others
        spot = {"stacks": [p["stack"] for p in order], "payouts": list(t.prizes)[:len(order)], "sb": lv["sb"], "bb": lv["bb"], "ante": lv["ante"],
                "shover": 1, "caller": 2 + others.index(caller)}                 # players are numbered from 1, the hero first: the tool's own numbering
        from . import icmpushfold
        try:
            icmpushfold.parse_spot(spot)
        except icm.ICMError:
            return None
        return {**spot, "names": [p["name"] for p in order]}

    def spot_note(self):
        """Why the ICM shove-or-fold link is not offered for the hand being played, or None: the charts are models of Hold'em with two cards."""
        if self.t.finished:
            return None
        variant = VARIANTS[self.game_at(self.t.step + 1)]
        if variant.short:
            return SPOT_NOTE_SHORT
        if variant.door:
            return SPOT_NOTE_COURCHEVEL
        return SPOT_NOTE_PINEAPPLE if is_pineapple(variant) else None

    def view(self):
        out = self.t.view()
        out.update(id=self.id, game=self.config["game"], game_name=game_label(self.config), policy=self.config["policy"],
                   practice=bool(self.config["cards_up"]), hero_out=self.hero_out, hands_dealt=self.hands_dealt,
                   new_events=list(self.new_events), spot=self.spot_link(), spot_note=self.spot_note(), seats=self.config["seats"], field_mix=self.field_mix(),
                   rotation=None if not self.rotation else {"name": self.rotation.name, "n": self.per_game, "lengths": list(self.lengths),
                                                          "mix": (self.config["rotation"].get("saved") or None)},
                   next_game=self.game_at(self.t.step + 1) if not self.t.finished else None)
        tno = self.t.hero_table()
        if tno is not None and tno in self.t.tables:
            lv = self.t.blinds()
            out["hero_table"] = {"no": tno, "players": [{"name": self.pid_name(pid), "stack": self.t.players[pid]["stack"],
                                                          "bb": round(self.t.players[pid]["stack"] / lv["bb"], 1), "hero": pid == self.t.hero}
                                                         for pid in self.t.tables[tno]["seats"]]}
        return out

    # ---- saving ----
    def state(self):
        return {"config": self.config, "tournament": self.t.to_dict(), "pid_setups": {str(k): v for k, v in self.pid_setups.items()},
                "hands_dealt": self.hands_dealt, "session_id": self.session_id}

    @classmethod
    def from_state(cls, tid, state, factory=None):
        config = state["config"]
        tournament = T.Tournament.from_dict(state["tournament"])
        return cls(config, tournament, state.get("pid_setups"), state.get("hands_dealt", 0), tid, state.get("session_id"), factory)


def _letters(session):
    """The hand's actions in a few letters: seat-in-hand then f fold, c call, k check, b bet, r raise, i bring-in, d draw (with the count)."""
    code = {"fold": "f", "call": "c", "check": "k", "bet": "b", "raise": "r", "bringin": "i", "draw": "d"}
    seat = {name: i for i, name in enumerate(session.names)}
    out = []
    for entry in session.log:
        extra = entry.get("amount", "") if entry["action"] != "draw" else len(entry.get("discard", []))
        out.append(f"{seat[entry['player']]}{code.get(entry['action'], '?')}{extra}")
    return " ".join(out)


# ---------- the hero's table ----------
class TournamentTable(RingTable):
    """The hero's table of a tournament: a `RingTable` whose seats are the players of one tournament table, re-drawn between hands from the
    tournament (a bust-out leaves, a move or a break brings new players). No rebuys. Blinds, ante and game come from the level and the step."""

    def __init__(self, game):
        t = game.t
        tno = t.hero_table()
        seats = t.tables[tno]["seats"]
        key = game.game_at(t.step + 1)
        variant = VARIANTS[key]
        hero_seat = seats.index(t.hero)
        styles = [None if pid == t.hero else game.style_of(pid) for pid in seats]
        RingTable.__init__(self, variant, len(seats), hero_seat, styles, 1, 2, 100, "carry", 1, t.seed, game.config["hero_name"], game.samples,
                           game.factory, mixed=game.config["opponents"]["mode"], heads_up=True)
        self.game = game
        self.hero = game.hero_name
        self.rotation = game.rotation
        self.plan = None
        self.awaiting = None
        self.base = 1
        self.tracker = None
        self.picks = []
        self.owed = None
        self.tournament = game.id
        self.level = t.blinds()
        self.step_no = t.step + 1
        self.hands_dealt = game.hands_dealt
        self.reseat()

    # ---- seating from the tournament ----
    def reseat(self):
        """Take the seats, stacks, styles, setups, moods and button from the tournament's table for the hero (between hands only)."""
        game, t = self.game, self.game.t
        tno = t.hero_table()
        tbl = t.tables[tno]
        self.table_no = tno
        self.pids = list(tbl["seats"])
        self.count = len(self.pids)
        self.hero_seat = self.pids.index(t.hero)
        self.styles = [None if pid == t.hero else game.style_of(pid) for pid in self.pids]
        self.initial = [None if pid == t.hero else (t.players[pid]["style"] or "balanced") for pid in self.pids]
        self.setups = [None if pid == t.hero else game.pid_setups.get(pid) for pid in self.pids]
        self.paces = [(game.pid_setups.get(pid) or {}).get("pace", table_agents.PACE_DEFAULT) for pid in self.pids]
        self.stacks = [t.players[pid]["stack"] for pid in self.pids]
        self.moods = {seat: t.players[pid]["mood"] for seat, pid in enumerate(self.pids)
                      if pid != t.hero and self.styles[seat] == "tilt" and not self.is_custom(seat)}
        self.button, self.button_fresh = tbl["button"], tbl["fresh"]
        self.names = [self.hero if pid == t.hero else self.bot_name(seat) for seat, pid in enumerate(self.pids)]
        self.before = list(self.stacks)
        self.start = t.structure["start_stack"]
        self.prepared = None
        self.pending_hero = None
        self.settled = True
        self.session = None

    def bot_name(self, seat):
        return f"Bot {self.pids[seat]} · {self.short(seat)}"

    def name_prefix(self, seat):
        return f"Bot {self.pids[seat]} · "

    def begin(self, info):
        """The tournament has begun a step: use its level, game and table before the deal."""
        self.level, self.step_no = info["level"], info["step"]
        self.reseat()

    def _next_button(self):
        if self.button_fresh and self.stacks[self.button] > 0:
            self.button_fresh = False
            return self.button
        seat = self.button
        for _ in range(self.count):
            seat = (seat + 1) % self.count
            if self.stacks[seat] > 0:
                return seat
        raise RingError("Nobody has chips")

    def blocked(self):
        return None

    def rebuy_now(self):
        raise RingError("There are no rebuys in a tournament")

    def can_rebuy(self):
        return False

    def move_hero(self, seat):
        raise RingError("You cannot choose your seat in a tournament: the draw and the table moves decide it")

    def hand_setup(self, button, order):
        game = self.game
        key = game.game_at(self.step_no)
        self.variant = VARIANTS[key]
        self.small, self.big, self.ante = T.stakes_for(self.variant.family, self.variant.structure, self.level, self.variant.short)
        self.base = self.big
        self.plan = game.plan_at(self.step_no)

    def deal(self):
        session = RingTable.deal(self)
        self.game.hands_dealt = self.hands_dealt
        return session

    def settle(self):
        return RingTable.settle(self)

    def pull_moods(self):
        """Hand the tilt moods back to the tournament's players (they travel with the player, not the seat)."""
        for seat, left in self.moods.items():
            self.game.t.players[self.pids[seat]]["mood"] = left

    # ---- seat panel changes belong to the player, so they follow him from table to table ----
    def tune(self, seat, given):
        out = RingTable.tune(self, seat, given)
        self.game.remember_setup(self.pids[seat], self.setups[seat])
        return out

    def reset_seat(self, seat):
        out = RingTable.reset_seat(self, seat)
        self.game.remember_setup(self.pids[seat], None)
        return out

    # ---- what the record and the page say ----
    def tourney_meta(self):
        t = self.game.t
        return {"id": self.game.id, "kind": t.kind, "level": self.level["index"] + 1, "players_left": len(t.alive()), "table_no": self.table_no,
                "step": self.step_no, "structure": t.structure["name"], "field": t.field, "game_label": self.game.config and game_label(self.game.config),
                "practice": bool(self.game.config["cards_up"])}

    def _name(self, index):
        """The name of a game of the mix (the table strip of `RotationTable.block`, which this table borrows, asks for it)."""
        return self.rotation.entries[index].name

    def rotation_meta(self):
        plan, r = self.plan, self.rotation
        return {"id": r.id, "name": r.name, "pos": plan.index + 1, "of": len(r.entries), "game": plan.entry.game, "structure": plan.entry.structure,
                "mult": "1", "rule": r.rule, "n": r.n, "scope": r.scope, "hand_in_block": plan.hand_in_block, "block_len": plan.block_len,
                "base": self.big, "big_fraction": r.big_fraction, "unit": "big blind", "chooser": None}

    def status(self):
        out = RingTable.status(self)
        out["rotation"] = ringplay.RotationTable.block(self) if self.rotation is not None and self.plan is not None else None
        out["table_no"] = self.table_no
        out["tournament"] = True
        return out

    def label(self):
        return "Tournament field" if self.mixed == "mixed" else RingTable.label(self)


# ---------- the web side ----------
def _view_of(game, out):
    out["tourney"] = game.view()
    return out


def _session_of(lab, data):
    token = data.get("token")
    session = lab.sessions.get(token) if type(token) is str else None
    if session is None or session.get("tourney") is None:
        raise TourneyPlayError("That tournament is no longer open here. Resume it from the lobby.")
    return token, session, session["tourney"]


def _store(lab):
    return tourneystore.Store(lab.history)


def _save(lab, game):
    """Save the whole tournament after a step (state, the other tables' hands, the stack point)."""
    store = _store(lab)
    t = game.t
    store.save(game.id, game.state(), t, game.step_hands, game.view())
    game.step_hands = []
    if t.finished:
        store.finish(game.id, t, game.config, game.tuned())


def _open_session(lab, game, table, data=None):
    token = secrets.token_urlsafe(24)
    session = {"ring": table, "tourney": game, "practice": None, "sent": 0, "seed": game.t.seed, "kind": "play", "recorded": None,
               "session_id": game.session_id, "hero_name": table.hero, "table_id": secrets.token_hex(6), "cards_up": game.config["cards_up"]}
    if len(lab.sessions) >= ringplay.TABLE_LIMIT:
        gone = next(iter(lab.sessions))
        lab.sessions.pop(gone)
        ringplay.cancel_timer(lab, gone)
    lab.sessions[token] = session
    return token, session


def _deal(lab, token, session, game):
    """Deal the hero's next hand (the step has begun) and give the page its view, with the tournament block."""
    table = session["ring"]
    game.begin_hand(time.monotonic())
    table.deal()
    session.update(practice=table.session, sent=0, recorded=None, staged=False)
    out = ringplay._view(lab, token, session)
    return _finish_if_over(lab, token, session, game, _view_of(game, out))      # a hand can be over at the deal: every stack in with the blinds


def _over(token, game):
    """The view of a tournament the hero is out of, or that is over: no table, only the tournament."""
    return {"token": token, "tourney_over": True, "tourney": game.view(), "frames": [], "frame_count": 0, "terminal": True, "to_act": False,
            "legal": None, "summary": None}


def machine_dir(lab):
    """The folder a calibration of this computer lives in: the lab's own data folder, or on a shared site the site's data folder."""
    return getattr(lab, "machine_dir", None) or lab.root


def costs_of(lab):
    """The calibrated costs of this computer, {game: (real bots ms, quick bots ms)}, or None to use the default table (see tourneycalib.py)."""
    return tourneycalib.costs(machine_dir(lab), playable_games())


def measure_hands(game, policy, hands, first):
    """What a calibration plays: `hands` real hands of a game with the real bots (or the quick bots); the milliseconds a hand took."""
    return tourneycalib.one_game(game, DEFAULT_SAMPLES if policy == "same" else QUICK_SAMPLES, hands, first=first)["ms"]


_JOBS = {}


def calibration_of(lab):
    """The calibration job of this lab's machine folder (one at a time)."""
    folder = str(machine_dir(lab))
    job = _JOBS.get(folder)
    if job is None:
        job = _JOBS[folder] = tourneycalib.Calibration(folder, playable_games(), measure_hands)
    return job


def calibration_view(lab, admin=True):
    """What the lobby shows about the measurement of this computer: what is stored and used, a job that is running, and the table in use."""
    job = calibration_of(lab)
    costs, status = tourneycalib.load(machine_dir(lab), playable_games())
    table = costs or COSTS
    return {"stored": status, "job": job.status(), "can_run": admin or not getattr(lab, "shared", False), "shared": bool(getattr(lab, "shared", False)),
            "games": {k: {"ms_same": table[k][0], "ms_quick": table[k][1], "max_tables": max_tables([k], "same", costs)} for k in playable_games()},
            "defaults_used": costs is None, "cpus": tourneycalib.machine()["cpus"], "budget_seconds": tourneycalib.BUDGET_SECONDS,
            "short_seconds": tourneycalib.SHORT_SECONDS}


def calibrate(lab, data):
    """/api/tourney/calibrate: action status (default), start (short: true for a few seconds), stop, or forget (back to the default table)."""
    action = data.get("action", "status") if type(data) is dict else "status"
    job = calibration_of(lab)
    if action not in ("status", "start", "stop", "forget"):
        raise TourneyPlayError("action must be status, start, stop or forget")
    admin = not getattr(lab, "shared", False) or data.get("_admin") is True        # on a shared site the request layer says who is the administrator
    if action != "status":
        if not admin:
            raise TourneyPlayError("Only the administrator can measure this site's computer")
        if action == "start":
            short = data.get("short", False)
            if type(short) is not bool:
                raise TourneyPlayError("short must be true or false")
            try:
                job.start(short)
            except ValueError as exc:
                raise TourneyPlayError(str(exc)) from None
        elif action == "stop":
            job.stop()
        else:
            if job.status()["running"]:
                raise TourneyPlayError("A measurement is running: stop it first")
            tourneycalib.forget(machine_dir(lab))
    return calibration_view(lab, admin)


def _start(lab, data):
    config = parse_config(data, costs_of(lab), lab)
    game = TourneyGame(config)
    history_id = data.get("session")
    game.session_id = lab.history.new_session_id() if history_id in (None, "") else lab.history._sid(history_id)
    table = game.make_table()
    store = _store(lab)
    try:
        store.create(game.id, config, game.session_id, game_id(config), game_label(config), game.state())
    except tourneystore.StoreError as exc:
        raise TourneyPlayError(str(exc)) from None
    token, session = _open_session(lab, game, table)
    try:
        view = _deal(lab, token, session, game)
    except BaseException:
        store.delete(game.id)
        lab.sessions.pop(token, None)
        raise
    ringplay.arm_timer(lab, token, session)
    return view


def _resume(lab, data):
    tid = data.get("id")
    store = _store(lab)
    for token, session in lab.sessions.items():
        game = session.get("tourney")
        if game is not None and game.id == tid and not game.t.finished and session.get("ring") is not None:
            table = session["ring"]
            if table.session is not None and not table.session.terminal:           # left in the middle of a hand: it goes on where it was
                session["sent"] = 0
                return _view_of(game, ringplay._view(lab, token, session))
            if table.session is not None and not game.stepped:
                ringplay._view(lab, token, session)
                _finish_if_over(lab, token, session, game, {"terminal": True})
            return _deal_next(lab, token, session, game)
    try:
        row = store.load(tid)
    except tourneystore.StoreError as exc:
        raise TourneyPlayError(str(exc)) from None
    if row["status"] != "running":
        raise TourneyPlayError("That tournament is over")
    game = TourneyGame.from_state(tid, row["state"])
    if game.hero_out:
        token = secrets.token_urlsafe(24)
        lab.sessions[token] = {"tourney": game, "ring": None}
        return _over(token, game)
    table = game.make_table()
    token, session = _open_session(lab, game, table)
    view = _deal(lab, token, session, game)
    ringplay.arm_timer(lab, token, session)
    return view


def _deal_next(lab, token, session, game):
    table = session["ring"]
    if game.t.finished or game.hero_out:
        return _over(token, game)
    return _deal(lab, token, session, game)


def _finish_if_over(lab, token, session, game, out):
    """After the hero's hand ended (the ring view settled and recorded it): play the other tables, apply the step, save."""
    if not out.get("terminal") or game.stepped:
        return out
    started = time.perf_counter()
    game.finish_hand()
    ms = round((time.perf_counter() - started) * 1000)
    _save(lab, game)
    view = game.view()
    view["step_ms"] = ms
    out["tourney"] = view
    out["table"] = session["ring"].status()
    return out


def route(lab, name, data):
    """/api/tourney/<operation>: preview, mymixes, start, state, action, next, advance, resume, abandon, list, results, history."""
    if name == "preview":
        try:
            return preview(lab, data)
        except TourneyPlayError as exc:                      # a setting being typed is not an error of the page: the lobby shows the reason
            return {"error": str(exc)}
    if name == "calibrate":
        return calibrate(lab, data)
    if name == "mix":                                         # the counts a preset gives for this many opponents, or what a set of counts is called
        try:
            bots = _whole(data, "bots", 1, T.MAX_FIELD - 1)
            if data.get("preset") is not None:
                return {"counts": preset_counts(data["preset"], bots), "bots": bots}
            return {"counts": parse_counts(data.get("counts"), bots), "bots": bots}
        except TourneyPlayError as exc:
            return {"error": str(exc)}
    if name == "picks":
        try:
            costs = costs_of(lab)
            games, _, _, _, seats, policy = _basics(data if type(data) is dict else {}, costs, lab)
        except TourneyPlayError as exc:
            return {"error": str(exc), "picks": []}
        return {"picks": field_picks(games, seats, policy, costs), "seats": seats, "max_tables": max_tables(games, policy, costs)}
    if name == "mymixes":                                    # this account's saved mixes, each usable or with the reason it is not
        return my_mixes(lab, costs_of(lab))
    if name == "start":
        return _start(lab, data)
    if name == "list":
        return _store(lab).unfinished()
    if name == "resume":
        return _resume(lab, data)
    if name == "abandon":
        tid = data.get("id")
        for token, session in list(lab.sessions.items()):
            if session.get("tourney") is not None and session["tourney"].id == tid:
                lab.sessions.pop(token)
                ringplay.cancel_timer(lab, token)
        return _store(lab).abandon(tid)
    if name == "results":
        return _store(lab).results(data.get("id"))
    if name == "history":
        return _store(lab).history()
    token, session, game = _session_of(lab, data)
    if name in ("state", "action"):
        if session.get("ring") is None:
            return _over(token, game)
        out = ringplay.route(lab, name, data)
        out = _view_of(game, out)
        return _finish_if_over(lab, token, session, game, out)
    if name == "next":
        table = session.get("ring")
        if table is not None and table.session is not None and not table.session.terminal:
            raise TourneyPlayError("Finish the hand first.")
        if table is not None and table.session is not None and not game.stepped:
            ringplay._view(lab, token, session)                           # settle a hand that ended without the page asking
            _finish_if_over(lab, token, session, game, {"terminal": True})
        return _deal_next(lab, token, session, game) if table is not None else _over(token, game)
    if name == "advance":
        if not game.hero_out and not game.t.finished:
            raise TourneyPlayError("You are still in: play your hand")
        steps = _whole(data, "steps", 1, MAX_ADVANCE_STEPS, 1)
        budget = _whole(data, "budget_ms", 1, ADVANCE_BUDGET_MS, ADVANCE_BUDGET_MS)
        result = game.advance(steps, budget)
        _save(lab, game)
        out = _over(token, game)
        out["advance"] = result
        return out
    raise TourneyPlayError("Unknown operation")


def preview(lab, data):
    """/api/tourney/preview: what a configuration would be (the structure's levels, the payout table with prizes, the field limits and why),
    checked by the same code that starts it."""
    costs = costs_of(lab)
    config = parse_config(data, costs, lab)
    games = config["games"]
    prizes = T.prizes_for(config["payout_mode"], config["bps"], config["field"], config["buy_in"])
    families = {}
    for key in games:
        v = VARIANTS[key]
        families[key] = [T.stakes_for(v.family, v.structure, lv, v.short) for lv in config["structure"]["levels"][:3]]
    sizes = layout(config["field"], config["seats"]) if config["kind"] == "mtt" else [config["field"]]
    tables = len(sizes)
    return {"name": game_label(config), "kind": config["kind"], "field": config["field"], "seats": config["seats"], "tables": tables,
            "sizes": sizes, "layout": layout_text(config["field"], sizes), "opponents": config["opponents"],
            "structure": config["structure"], "payouts": [{"place": i + 1, "pct": b / 100, "prize": p} for i, (b, p) in enumerate(zip(config["bps"], prizes))],
            "payout_note": T.payout_note(config["field"], config["bps"], config["payout_mode"]), "payout_mode": config["payout_mode"], "pool": config["buy_in"] * config["field"], "buy_in": config["buy_in"],
            "limit": field_limit(games, config["kind"], config["policy"], config["seats"], costs), "max_tables": max_tables(games, config["policy"], costs),
            "quick_offered": quick_needed(games, costs), "policy": config["policy"], "stakes": families,
            "wait_ms": None if config["kind"] == "sng" else min(WAIT_TARGET_MS * 2, round((tables - 1) * max(cost_ms(g, config["policy"], costs) for g in games)))}
