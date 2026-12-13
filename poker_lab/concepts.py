"""Game concepts: a custom poker game described by a handful of options, built on PokerKit.

Every option changes what PokerKit deals or plays. `normalize` validates a concept in plain English,
`build_variant` turns it into a `Variant` the existing table code understands, `simulate` plays it between
the built-in equity bots and reports only what happened, and `ConceptLibrary` saves submissions to a folder.

Nothing here claims a concept is balanced or solved: the simulation is "what happened in N hands".
"""
from datetime import datetime, timezone
import hashlib
import json
import os
from math import comb
from pathlib import Path
from random import Random
import re
import secrets
import time

from pokerkit import EightOrBetterLowHand, OmahaEightOrBetterLowHand, OmahaHoldemHand, StandardHighHand

from . import botclock
from . import button as buttons
from . import clock as chess
from . import families
from . import hands as records
from .practice import RingSession
from .table_agents import EquityTableAgent
from .variants import Variant, create_state, describe, evaluate

BURNS = 3                                 # flop, turn and river are each preceded by a burn card
BOARD = 5
USES = ("any", "two")
POTS = ("high", "hilo")
BETTINGS = ("no-limit", "pot-limit", "fixed-limit")
BUTTONS = ("rotate", "winner")           # the button moves one seat each hand, or goes to the hand's winner
MAX_NOTES = 2000
TIME_LIMIT = 20.0                         # seconds of simulation before it stops and reports what finished
HERO = "You"

# One entry per shipped game the concept model can express. Dramaha is left out on purpose: it awards half
# the pot to a hand made of hole cards only, which a concept cannot ask for.
SHIPPED = {
    "nlhe": ("No-Limit Hold'em", 2, "any", "high", "no-limit"),
    "plo": ("Pot-Limit Omaha", 4, "two", "high", "pot-limit"),
    "plo5": ("5-Card PLO", 5, "two", "high", "pot-limit"),
    "plo6": ("6-Card PLO", 6, "two", "high", "pot-limit"),
    "plo8": ("PLO Hi-Lo (PLO8)", 4, "two", "hilo", "pot-limit"),
    "bigo": ("Big O (5-Card PLO8)", 5, "two", "hilo", "pot-limit"),
}
PRESETS = [{"key": key, "label": label, "hole_cards": hole, "use": use, "pot": pot, "betting": betting}
           for key, (label, hole, use, pot, betting) in SHIPPED.items()]
# The Winner Takes the Button game as the designer described it: Hold'em, six players, the button goes to the winner.
PRESETS.append({"key": "clock", "label": "Chess-clock Hold'em (6-max, Blitz)", "name": "Chess-clock Hold'em",
                "hole_cards": 2, "use": "any", "pot": "high", "betting": "no-limit", "players": 6,
                "clock": {"mode": "blitz", "bank_s": 300, "increment_s": 5, "snap_s": chess.SNAP_DEFAULT, "cap": False}})
PRESETS.append({"key": "wtb", "label": "Winner Takes the Button (6-max Hold'em)", "name": "Winner Takes the Button",
                "hole_cards": 2, "use": "any", "pot": "high", "betting": "no-limit", "players": 6, "button": "winner",
                "streak_wins": buttons.STREAK_WINS, "streak_big_blind": buttons.STREAK_BIG_BLIND})
DEFAULT = {"name": "My game", "pitch": "", "hole_cards": 4, "use": "two", "pot": "high", "betting": "pot-limit",
           "draw": False, "players": 6, "small_blind": 1, "big_blind": 2, "ante": 0, "stack_bb": 100,
           "button": "rotate", "streak_wins": buttons.STREAK_WINS, "streak_big_blind": buttons.STREAK_BIG_BLIND}


class ConceptError(ValueError):
    """A concept that cannot be saved or run. `field` names the form field to fix, when there is one."""

    def __init__(self, message, field=None):
        super().__init__(message)
        self.field = field


def _whole(data, key, low, high, label):
    value = data.get(key, DEFAULT[key] if key in ("pitch", "draw", "ante", "streak_wins", "streak_big_blind") else None)
    if type(value) is not int or not low <= value <= high:
        raise ConceptError(f"{label} must be a whole number from {low} to {high}.", key)
    return value


def _choice(data, key, options, label):
    value = data.get(key)
    if value not in options:
        raise ConceptError(f"{label} must be one of: {', '.join(options)}.", key)
    return value


def cards_needed(concept):
    """(dealt to players, board, burns, worst-case draw replacements)."""
    hole = concept["players"] * concept["hole_cards"]
    return hole, BOARD, BURNS, hole if concept["draw"] else 0


def normalize(data) -> dict:
    """Strict validation of everything that can be checked without dealing. Returns a clean copy."""
    if type(data) is not dict:
        raise ConceptError("A concept must be an object with the form's fields.")
    name = data.get("name")
    if type(name) is not str or not 1 <= len(name.strip()) <= 60:
        raise ConceptError("Give the game a name of 1 to 60 characters.", "name")
    pitch = data.get("pitch", "")
    if type(pitch) is not str or len(pitch.strip()) > 400:
        raise ConceptError("The pitch can be at most 400 characters.", "pitch")
    family = data.get("family", "board")
    if family not in families.FAMILIES:
        raise ConceptError(f"Family must be one of: {', '.join(families.FAMILIES)}.", "family")
    if family != "board":
        return _normalize_family(data, name.strip(), pitch.strip(), family)
    if "family" in data and data["family"] == "board" and any(k in data for k in ("down_start", "up_start", "up_streets", "last_card", "ranking",
                                                                                    "bring", "bring_in", "cards", "draws", "max_draw")):
        raise ConceptError("A board game has no stud or draw fields: remove them or change the family.", "family")
    draw = data.get("draw", False)
    if type(draw) is not bool:
        raise ConceptError("Draw must be on or off.", "draw")
    concept = {"name": name.strip(), "pitch": pitch.strip(),
               "hole_cards": _whole(data, "hole_cards", 2, 6, "Hole cards"),
               "use": _choice(data, "use", USES, "Use"),
               "pot": _choice(data, "pot", POTS, "Pot"),
               "betting": _choice(data, "betting", BETTINGS, "Betting"),
               "draw": draw,
               "players": _whole(data, "players", 2, 6, "Players"),
               "small_blind": _whole(data, "small_blind", 1, 1000, "Small blind"),
               "big_blind": _whole(data, "big_blind", 1, 1000, "Big blind"),
               "ante": _whole(data, "ante", 0, 1000, "Ante"),
               "stack_bb": _whole(data, "stack_bb", 20, 500, "Starting stack")}
    # `button` and the streak fields are only stored when the button goes to the winner, so every concept saved before
    # they existed (and every ordinary rotating one) keeps exactly the fields, and the digest, it always had.
    if _choice({"button": data.get("button", "rotate")}, "button", BUTTONS, "Button") == "winner":
        concept["button"] = "winner"
        concept["streak_wins"] = _whole(data, "streak_wins", *buttons.WINS_RANGE, "Wins in a row for the streak")
        concept["streak_big_blind"] = _whole(data, "streak_big_blind", *buttons.BIG_RANGE, "Streak big blind (in big blinds)")
    # `clock` is stored only when there is one (a chess-style clock: see clock.py), so every concept saved before it existed keeps
    # exactly the fields, and the digest, it always had.
    if data.get("clock") is not None:
        try:
            rule = chess.ClockRule.parse(data["clock"])
        except chess.ClockError as exc:
            raise ConceptError(str(exc), "clock") from None
        if rule is not None:
            concept["clock"] = rule.to_dict()
    if concept["small_blind"] > concept["big_blind"]:
        raise ConceptError("The small blind cannot be larger than the big blind.", "small_blind")
    if concept["ante"] > concept["big_blind"]:
        raise ConceptError("The ante cannot be larger than the big blind.", "ante")
    hole, board, burns, replace = cards_needed(concept)
    if hole + board + burns + replace > 52:
        parts = f"{concept['players']} players x {concept['hole_cards']} hole cards = {hole}, plus {board} board and {burns} burn cards"
        if replace:
            parts += f", plus up to {replace} replacement cards if everyone draws"
        raise ConceptError(f"This game needs {hole + board + burns + replace} cards ({parts}), and a deck has 52. "
                           "Use fewer players or fewer hole cards" + (", or turn the draw off." if replace else "."),
                           "players")
    return concept


def _normalize_family(data, name, pitch, family):
    """A stud or draw concept (see families.py): the family's fields, the chess clock, nothing else."""
    try:
        concept = families.normalize(data, None)
    except families.FamilyError as exc:
        raise ConceptError(str(exc), exc.field) from None
    concept = {"name": name, "pitch": pitch, **concept}
    if data.get("clock") is not None:
        try:
            rule = chess.ClockRule.parse(data["clock"])
        except chess.ClockError as exc:
            raise ConceptError(str(exc), "clock") from None
        if rule is not None:
            concept["clock"] = rule.to_dict()
    return concept


def family_of(concept) -> str:
    return families.family_of(concept)


def pattern(concept) -> str:
    """The dealing pattern in words, for the "Does it run?" panel."""
    if family_of(concept) != "board":
        return families.pattern(concept)
    text = f"{concept['hole_cards']} private cards each, then a three-card flop, a turn and a river"
    return text + (", with one draw round after the flop betting" if concept.get("draw") else "")


def unit(concept) -> int:
    """The chip unit that stacks and results are counted in: the big blind (a stud game: its small bet)."""
    return families.unit(concept) if family_of(concept) == "stud" else concept["big_blind"]


def build_variant(concept) -> Variant:
    """The PokerKit game for a normalized concept."""
    concept = normalize(concept)
    if family_of(concept) != "board":
        return families.build_variant(concept)
    two, hilo = concept["use"] == "two", concept["pot"] == "hilo"
    high = OmahaHoldemHand if two else StandardHighHand
    low = OmahaEightOrBetterLowHand if two else EightOrBetterLowHand
    types, pots = ((high, low), ("High hand", "Low hand (8 or better)")) if hilo else ((high,), ("High hand",))
    summary = (f"{concept['hole_cards']} hole cards, " + ("use exactly two of them" if two else "use any five of the cards")
               + (", one draw after the flop" if concept["draw"] else "") + f". {concept['betting']}"
               + (", high-low split" if hilo else "") + "."
               + (" The button goes to the winner of each hand." if concept.get("button") == "winner" else "")
               + (" Thinking time is limited by a chess-style clock." if concept.get("clock") else ""))
    return Variant("concept", concept["name"], summary, concept["hole_cards"], concept["betting"], types, pots,
                   draw_after_flop=concept["draw"])


def rules_text(data):
    """The designer's rules and the cases he has not decided (with the default used) for what `data` asks for: the winner button
    (worded for its streak numbers) and the chess clock. None when it asks for neither. `decided` / `undecided` are the button's
    (empty without it); `clock` holds the clock's. Works on an unchecked concept so the page can show the rules while some other
    field is still wrong."""
    if type(data) is not dict:
        return None
    winner = data.get("button") == "winner"
    rule = None
    if type(data.get("clock")) is dict:
        try:
            rule = chess.ClockRule.parse(data["clock"])
        except chess.ClockError:
            rule = chess.ClockRule.parse({"mode": "blitz"})          # a clock that is wrong shows the rules of the default one
    if not winner and rule is None:
        return None
    out = {"decided": [], "undecided": []}
    if winner:
        wins, bb = data.get("streak_wins"), data.get("streak_big_blind")
        if type(wins) is not int or not buttons.WINS_RANGE[0] <= wins <= buttons.WINS_RANGE[1]:
            wins = buttons.STREAK_WINS
        if type(bb) is not int or not buttons.BIG_RANGE[0] <= bb <= buttons.BIG_RANGE[1]:
            bb = buttons.STREAK_BIG_BLIND
        out = {"decided": buttons.decided(wins, bb), "undecided": buttons.undecided(bb)}
    if rule is not None:
        out["clock"] = {"decided": list(chess.DECIDED), "undecided": chess.undecided(rule), "label": rule.label()}
    return out


def digest(concept) -> str:
    return hashlib.sha256(json.dumps(concept, sort_keys=True).encode()).hexdigest()[:16]


def rules_digest(concept) -> str:
    """The same for everything that changes play (not the name or the pitch)."""
    return digest({k: v for k, v in concept.items() if k not in ("name", "pitch")})


def shape(concept) -> str:
    """One line: '5 cards, use two, pot-limit, hi-lo, 6 players'."""
    if family_of(concept) != "board":
        return families.shape(concept) + (f", {chess.PRESET_NAMES.get(concept['clock']['mode'], 'Custom')} clock" if concept.get("clock") else "")
    return ", ".join([f"{concept['hole_cards']} cards", f"use {concept['use']}", concept["betting"],
                      "hi-lo" if concept["pot"] == "hilo" else "high only"]
                     + (["with a draw"] if concept["draw"] else []) + [f"{concept['players']} players"]
                     + (["winner takes the button"] if concept.get("button") == "winner" else [])
                     + ([f"{chess.PRESET_NAMES.get(concept['clock']['mode'], 'Custom')} clock"] if concept.get("clock") else []))


def table_record(concept, position=0, rotation=0) -> dict:
    """A hand record (what RingSession reads) for one table: the person plus bots, button rotated `rotation` seats.
    `position` is the person's seat on the first hand, counted from the small blind."""
    count = concept["players"]
    if type(position) is not int or not 0 <= position < count:
        raise ConceptError(f"Pick a position from 1 to {count}.", "position")
    if type(rotation) is not int or rotation < 0:
        raise ConceptError("rotation must be a whole number.", "rotation")
    small, big = families.blinds_of(concept) if family_of(concept) != "board" else (concept["small_blind"], concept["big_blind"])
    stack = concept["stack_bb"] * big
    people = [HERO if who == position else f"Bot {who + 1}" for who in range(count)]
    ordered = [None] * count
    for who, name in enumerate(people):
        ordered[(who + rotation) % count] = {"name": name, "stack": stack, "cards": ""}
    return {"title": concept["name"], "variant": "nlhe", "players": ordered, "board": "", "actions": [],
            "blinds": {"small": small, "big": big, "ante": concept["ante"]}}


def new_session(concept, seed, position=0, rotation=0) -> RingSession:
    """A fresh hand of the concept at a table of bots. PokerKit trouble is reported as a ConceptError."""
    variant = build_variant(concept)
    try:
        session = RingSession(table_record(concept, position, rotation), HERO, variant, "fresh", seed)
        session.concept = concept
        return session
    except ConceptError:
        raise
    except (ValueError, IndexError, KeyError, TypeError, RuntimeError) as exc:
        raise ConceptError(f"PokerKit could not run this game: {exc}") from None


def validate(concept) -> dict:
    """normalize, then deal one hand to prove PokerKit accepts the combination (for a winner-button concept, the first
    hand of its continuing session and, with the streak blind, the shortest streak hand as well)."""
    concept = normalize(concept)
    if concept.get("button") == "winner":
        from . import wtb
        try:
            wtb.probe(concept)
        except ConceptError:
            raise
        except (ValueError, IndexError, KeyError, TypeError, RuntimeError) as exc:
            raise ConceptError(f"PokerKit could not run this game: {exc}") from None
        return concept
    new_session(concept, 0)
    return concept


def _closest(concept):
    best = None
    for key, (label, hole, use, pot, betting) in SHIPPED.items():
        differs = [text for text, same in (("hole cards", hole == concept["hole_cards"]), ("use", use == concept["use"]),
                                           ("pot", pot == concept["pot"]), ("betting", betting == concept["betting"]),
                                           ("draw", not concept["draw"]),
                                           ("button", concept.get("button", "rotate") == "rotate")) if not same]
        if best is None or len(differs) < len(best[1]):
            best = (label, differs)
    return best


def _clock_fact(c) -> str:
    rule = chess.ClockRule.parse(c["clock"])
    return (f"Chess clock ({rule.label()}): each player has one bank of {chess.clock_text(rule.bank_ms)} for the whole session, "
            f"{rule.increment_s} s more at every deal, and it runs only on their turn. At zero they check if that is free, "
            f"otherwise fold, then get {rule.snap_s} s per decision until an increment gives the clock time again. "
            "Time is never bet, won or lost with chips.")


def facts(concept) -> list[str]:
    """True statements computed from the concept, for display under the form."""
    c, out = normalize(concept), []
    if family_of(c) != "board":
        out = families.facts(c)
        if c.get("clock"):
            out.append(_clock_fact(c))
        label, differs = families.closest(c)
        out.append(f"Closest shipped game: {label}" + (f" (differs in: {', '.join(families.LABELS[f].lower() for f in differs)})." if differs else " (the same rules)."))
        return out
    hole, board, burns, replace = cards_needed(c)
    if c["use"] == "two":
        mine = comb(c["hole_cards"], 2)
        out.append(f"Each player has {mine} two-card combination{'s' if mine != 1 else ''} to pair with {comb(board, 3)} "
                   f"three-card board combinations, so {mine * comb(board, 3)} possible five-card hands at showdown.")
    else:
        out.append(f"At showdown each player picks the best five of {c['hole_cards'] + board} cards: "
                   f"{comb(c['hole_cards'] + board, 5)} possible five-card hands.")
    out.append(f"{hole + board} of 52 cards are dealt ({hole} hole cards and {board} board cards), plus {burns} burn cards, "
               f"leaving {52 - hole - board - burns} unused" + (f"; a draw could need up to {replace} of them." if replace else "."))
    big = c["big_blind"]
    stack = c["stack_bb"] * big
    out.append(f"Everyone starts with {stack:,} chips ({c['stack_bb']} big blinds), with blinds {c['small_blind']} and {big}"
               + (f" and an ante of {c['ante']}, which adds {c['ante'] * c['players'] / big:.2g} big blinds to every pot." if c["ante"] else "."))
    if c["betting"] == "fixed-limit":
        out.append(f"Bets are {big} chips before the turn and {2 * big} on the turn and river, with at most four bets a round.")
    elif c["betting"] == "pot-limit":
        out.append("A raise can be as large as the pot after calling, and no larger.")
    else:
        out.append("Any bet from the minimum raise up to a player's whole stack is allowed.")
    if c["pot"] == "hilo":
        out.append("The pot is split between the best high hand and the best low hand of five cards ranked eight or lower "
                   "(no pairs); with no qualifying low the high hand takes everything.")
    if c["draw"]:
        out.append(f"After the flop betting each player may discard up to {c['hole_cards']} hole cards and receive replacements, then betting continues.")
    if c.get("button") == "winner":
        out.append(f"After each hand the button moves to the seat of the hand's winner. After {c['streak_wins']} wins in a row by "
                   f"one player the big blind posts {c['streak_big_blind']} bb (a live blind: {c['streak_big_blind'] * big:,} chips "
                   f"at these blinds) until someone else wins a hand.")
    if c.get("clock"):
        out.append(_clock_fact(c))
    label, differs = _closest(c)
    out.append(f"Closest shipped game: {label}" + (f" (differs in: {', '.join(differs)})." if differs else " (the same rules)."))
    return out


# ---------- the live tester ----------
def _winning_labels(session):
    """At a showdown: the winning high-hand label, and whether a low qualified for any live player."""
    live = [i for i, name in enumerate(session.names) if name not in session.folded]
    made = [evaluate(session.variant, session.holes[seat], session.board) for seat in live]
    top = [m[0] for m in made if m[0] is not None]
    high = describe(max(top))["label"] if top else None
    low = len(session.variant.hand_types) > 1 and any(m[1] is not None for m in made)
    return high, low


def _ended_first_round(session):
    """True when the hand ended in the first betting round: no board card (board games), no card dealt after the first street (stud),
    no draw taken (draw games)."""
    if session.family == "stud":
        return all(len(cards) <= session.variant.rules.first for cards in session.got)
    if session.family == "draw":
        return not any(entry.get("action") == "draw" for entry in session.log)
    return not session.board


def _pot_and_split(session):
    """The chips that were in the pot, and whether more than one player was paid out of it (PokerKit's own
    ChipsPushing operations record both)."""
    pushes = [op for op in session.state.operations if type(op).__name__ == "ChipsPushing"]
    total = sum(sum(op.amounts) for op in pushes)
    paid = {}                                   # a split game pushes each half of a pot separately, so group the pushes by pot
    for op in pushes:
        paid.setdefault(getattr(op, "pot_index", 0), set()).update(i for i, a in enumerate(op.amounts) if a)
    return total, any(len(players) > 1 for players in paid.values())


def simulate(concept, hands=100, seed=0, time_limit=TIME_LIMIT, stop=None, tick=None) -> dict:
    """Play `hands` hands with an equity bot in every seat, a fresh shuffle per hand and the button rotating.
    Everything returned is a count of what happened. Stops at `time_limit` seconds, or at the first engine error.
    `stop` (an object with is_set(), e.g. threading.Event) ends it early with "stopped" true; `tick(done)` is called
    after every hand (the generator uses both). A concept with a chess clock is played twice, with simulated clocks and with
    none, on the same shuffles, and the report carries both (see clocksim.py)."""
    concept = normalize(concept)
    if type(hands) is not int or not 20 <= hands <= 500:
        raise ConceptError("Hands must be a whole number from 20 to 500.", "hands")
    if type(seed) is not int or not 0 <= seed < 2 ** 53:
        raise ConceptError("seed must be a whole number.", "seed")
    if concept.get("button") == "winner":
        from . import wtb
        return wtb.simulate(concept, hands, seed, time_limit, stop, tick)
    if concept.get("clock"):
        from . import clocksim
        return clocksim.simulate(concept, hands, seed, time_limit, stop, tick)
    return play_tests(concept, hands, seed, time_limit, stop, tick)


def play_tests(concept, hands, seed, time_limit=TIME_LIMIT, stop=None, tick=None, clocks=None, digest=None) -> dict:
    """The test hands themselves. With `clocks` (a clock.TableClocks, simulated time) every decision is charged a bot's thinking
    time and a flag fall plays the flag-fall action; the report then has a `clock` block. `digest` names the concept the figures
    belong to when it is not this one (the same game with its clock taken off)."""
    count, big = concept["players"], unit(concept)
    family = family_of(concept)
    labels = records.positions(count, family)
    agent = EquityTableAgent(samples=10)           # quick bots: the test is about the game, not the bots
    started = time.monotonic()
    from . import clocksim                      # imported here: clocksim imports this module
    clocksim_tally = _NoTally() if clocks is None else clocksim.Tally(count)
    totals = {"showdown": 0, "preflop": 0, "pot": 0, "biggest": 0, "split": 0, "low": 0, "actions": 0, "allin": 0}
    net = [0] * count
    categories = {}
    done, error, timed_out, stopped = 0, None, False, False
    for number in range(hands):
        if stop is not None and stop.is_set():
            stopped = True
            break
        if time.monotonic() - started > time_limit:
            timed_out = True
            break
        try:
            session = new_session(concept, seed * 100003 + number, 0, number)
            rngs = [Random((seed * 100003 + number) * 16 + s + 1) for s in range(count)]
            actions, allin = 0, False
            if clocks is not None:
                clocks.deal(range(count))                          # everyone is dealt in: the increment at every deal
            names = [HERO] + [f"Bot {who + 1}" for who in range(1, count)]
            while not session.terminal:
                seat = session.to_act
                if clocks is None:
                    session.act(seat, agent.act(session, seat, rngs[seat]))
                else:
                    seat_name = session.names[seat]
                    action, turn, _ = botclock.decide(session, seat, names.index(seat_name), agent, rngs[seat], clocks,
                                                      seed * 100003 + number, actions)
                    session.act(seat, action)
                    clocksim_tally.add(number, names.index(seat_name), turn)
                actions += 1
                allin = allin or 0 in session.state.stacks        # somebody put every chip in at some point
            payoffs = session.summary["payoffs"]
            if sum(payoffs.values()) != 0:
                raise RuntimeError(f"payoffs sum to {sum(payoffs.values())}, not zero")
            pot, split = _pot_and_split(session)
            summary = session.summary
            high, low = (_winning_labels(session) if summary["showdown"] else (None, False))
            first_round = _ended_first_round(session)
        except Exception as exc:           # an engine failure is a finding about the concept: report it, do not hide it
            error = {"hand": number + 1, "message": str(exc) or type(exc).__name__}
            break
        done += 1
        totals["actions"] += actions
        totals["allin"] += allin
        totals["pot"] += pot
        totals["biggest"] = max(totals["biggest"], pot)
        totals["split"] += split
        totals["showdown"] += bool(summary["showdown"])
        totals["preflop"] += first_round
        totals["low"] += low
        if high:
            categories[high] = categories.get(high, 0) + 1
        for index, player in enumerate(session.players):
            net[index] += payoffs[player["name"]]
        if tick is not None:
            tick(done)
    seconds = time.monotonic() - started
    per = lambda n: n / done if done else None
    ranked = sorted(categories.items(), key=lambda kv: (-kv[1], kv[0]))
    out = {"hands": done, "requested": hands, "seed": seed, "players": count, "digest": digest or rules_digest(concept),
           "timed_out": timed_out, "stopped": stopped, "error": error, "seconds": round(seconds, 2), "hilo": families.is_split(concept),
           "family": family, "showdown_share": per(totals["showdown"]), "preflop_share": per(totals["preflop"]), "allin_share": per(totals["allin"]),
           "avg_pot_bb": totals["pot"] / done / big if done else None,
           "biggest_pot_bb": totals["biggest"] / big if done else None,
           "split_share": per(totals["split"]),
           "low_qualified_share": per(totals["low"]) if families.has_qualifier(concept) else None,
           "categories": [{"label": label, "count": n, "share": n / totals["showdown"]} for label, n in ranked],
           "avg_actions": per(totals["actions"]),
           "positions": [{"position": labels[i], "net_bb_per_100": (net[i] / big) / done * 100 if done else None}
                         for i in range(count)]}
    if clocks is not None:
        out["clock"] = clocksim_tally.figures(clocks, done, [HERO] + [f"Bot {who + 1}" for who in range(1, count)])
    return out


class _NoTally:
    def add(self, *args):
        pass


# ---------- submissions ----------
class ConceptLibrary:
    """Submitted concepts, one folder each: <root>/concepts/<id>/concept.json."""

    def __init__(self, root):
        self.root = Path(root) / "concepts"

    @staticmethod
    def _check(concept_id):
        if type(concept_id) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,90}", concept_id):
            raise ConceptError("Unknown concept.")
        return concept_id

    def folder(self, concept_id):
        return self.root / self._check(concept_id)

    def _read(self, concept_id):
        path = self.folder(concept_id) / "concept.json"
        if not path.is_file():
            raise ConceptError("Unknown concept.")
        return json.loads(path.read_text(encoding="utf-8"))

    def _new_id(self, name):
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:40].strip("-") or "concept"
        for _ in range(50):
            candidate = f"{slug}-{secrets.token_hex(3)}"
            if not (self.root / candidate).exists():
                return candidate
        raise ConceptError("Could not create a folder for this concept.")

    def submit(self, concept, notes="", concept_id=None, simulation=None, provenance=None, interview=None, imported=None) -> dict:
        concept = validate(concept)
        if type(notes) is not str or len(notes) > MAX_NOTES:
            raise ConceptError(f"Designer notes can be at most {MAX_NOTES} characters.", "notes")
        if simulation is not None and simulation.get("digest") != rules_digest(concept):
            simulation = None                                  # a test of some other concept is never attached
        old = self._read(concept_id) if concept_id is not None else None
        if provenance is None and old is not None and old.get("provenance") and rules_digest(old["concept"]) == rules_digest(concept):
            provenance = old["provenance"]                     # the same rules as a generated concept keep where they came from
        if interview is None and old is not None and old.get("interview"):
            interview = old["interview"]                       # the interview answers stay until others are given
        if imported is None and old is not None:
            imported = old.get("imported")
        # `provenance` (the generator run that made the concept) joins the digest only when there is one, so every
        # concept saved before the generator existed keeps its digest.
        content = digest({"concept": concept, "notes": notes, "simulation": simulation,
                          **({"provenance": provenance} if provenance else {}), **({"interview": interview} if interview else {}),
                          **({"imported": imported} if imported else {})})
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if old is not None and old["digest"] == content:
            return {"id": old["id"], "path": str(self.folder(old["id"]).resolve()), "revision": old["revision"],
                    "changed": False, "test_attached": old["simulation"] is not None,
                    "message": f"No changes since revision {old['revision']}."}
        ident = old["id"] if old else self._new_id(concept["name"])
        revision = old["revision"] + 1 if old else 1
        history = (old["history"] if old else []) + [{"revision": revision, "digest": content, "saved": now}]
        record = {"id": ident, "revision": revision, "digest": content, "concept": concept, "notes": notes,
                  "simulation": simulation, "created": old["created"] if old else now, "updated": now, "history": history}
        for key, value in (("provenance", provenance), ("interview", interview), ("imported", imported)):
            if value:
                record[key] = value
        folder = self.root / ident
        folder.mkdir(parents=True, exist_ok=True)
        temp = folder / "concept.json.tmp"
        temp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(temp, folder / "concept.json")
        message = f"Saved as revision {revision}. " + ("The test hands on this exact concept are stored with it."
                                                       if simulation else "No test was run on this exact concept, so none is stored.")
        if provenance:
            message += (f" The generator settings and seed ({provenance['method']}, seed {provenance['seed']}, run {provenance['run']}) "
                        "and the figures from its test hands are stored with it.")
        return {"id": ident, "path": str(folder.resolve()), "revision": revision, "changed": True,
                "test_attached": simulation is not None, "message": message}

    def open(self, concept_id) -> dict:
        record = self._read(concept_id)
        record["path"] = str(self.folder(concept_id).resolve())
        return record

    def list(self) -> list[dict]:
        out = []
        if self.root.is_dir():
            for folder in self.root.iterdir():
                path = folder / "concept.json"
                if path.is_file():
                    try:
                        record = json.loads(path.read_text(encoding="utf-8"))
                        out.append({"id": record["id"], "name": record["concept"]["name"], "revision": record["revision"],
                                    "shape": shape(record["concept"]), "updated": record["updated"],
                                    "test": record["simulation"] is not None, "generated": bool(record.get("provenance")),
                                    "path": str(folder.resolve())})
                    except (ValueError, KeyError, TypeError):
                        continue                               # a damaged folder never hides the others
        return sorted(out, key=lambda r: (r["updated"], r["id"]), reverse=True)
