"""Hand records: a saved real hand that PokerKit replays step by step.

A record lists the players in order starting with the small blind (then big blind,
then the rest in the order they act before the flop, ending with the button), their
starting stacks, any known hole cards, the blinds and ante, the actions in order,
and the board. Streets are not written down: the engine knows when each one ends.

Replaying validates the record. Wrong turn order, illegal sizes, duplicate cards or a
missing board card are reported with the action number, and nothing is guessed.
"""
import hashlib
import json
import os
from pathlib import Path
from random import Random
import re
from itertools import combinations
from math import comb

from pokerkit import Card, Deck

from . import drawmath, mixed, researchhands
from .handmath import RANDOM_EXTRA_MS, Budget, decide, known_equity, random_equity, review_row, stud_equity
from .variants import PINEAPPLE, VARIANTS, create_state, deck_of, evaluate, describe, street_name

FORMAT = 1
PLAYABLE = ("nlhe", "plo", "plo5", "plo6", "plo8", "bigo")
SHORTDECK_COURCHEVEL = ("sd", "cour", "cour8")        # Short Deck (36 cards, one button blind), Courchevel and Courchevel Hi-Lo (five hole cards, a door card before the first bet)
# The stud and draw games (see mixed.py). Their records list a stud player's cards in the order dealt (two down, four up,
# one down; "??" stands for a down card nobody saw), and a draw player's first cards plus the discards and new cards of
# each draw. They have no board.
MIXED = ("razz", "stud", "stud8", "badugi", "badacey", "badeucy", "td27")
# The fixed-limit versions of Hold'em and Omaha Hi-Lo (the limit games of a HORSE or 8-game rotation). Photo reading stays with PLAYABLE.
LIMIT = ("lhe", "lo8")
# Games a record can hold. Dramaha is here because a played hand carries its draw; the typing editor still offers PLAYABLE only.
# The Pineapple games (variants.PINEAPPLE, imported above, in all three betting structures): three hole cards, one discarded (Pineapple, Crazy Pineapple) or at most two used (Lazy).
RECORDED = PLAYABLE + ("dramaha",) + PINEAPPLE + SHORTDECK_COURCHEVEL + MIXED + LIMIT
ACTIONS = ("fold", "check", "call", "bet", "raise", "allin", "draw", "bringin")
# What the Hands-tab editor can type: the board games, Dramaha, and the stud and draw games.
EDITABLE = PLAYABLE + ("dramaha",) + PINEAPPLE + SHORTDECK_COURCHEVEL + MIXED + LIMIT
# The street each of a stud player's seven cards is dealt on.
STUD_STREET_OF_CARD = ("third street", "third street", "third street", "fourth street", "fifth street", "sixth street", "seventh street")
TAILS = {0: [], 1: ["BTN"], 2: ["CO", "BTN"], 3: ["UTG", "CO", "BTN"], 4: ["UTG", "MP", "CO", "BTN"],
         5: ["UTG", "UTG1", "MP", "CO", "BTN"], 6: ["UTG", "UTG1", "MP", "HJ", "CO", "BTN"],
         7: ["UTG", "UTG1", "UTG2", "MP", "HJ", "CO", "BTN"]}
STREETS = ("Preflop", "Flop", "Turn", "River")
# Why a decision has no equity figure, for the games where it is not simply "the cards are not all known".
NO_EQUITY = {"draw": "Equity is worked out only once the last draw is done; before that the cards can still change."}
NO_EQUITY_PINEAPPLE = ("Equity against the hands actually held is worked out only after everyone has discarded, with two cards each; "
                       "before that the cards can still change, and a random-hand figure would not match how the discards are chosen.")
SUIT_WORD = {"♠": "s", "♥": "h", "♦": "d", "♣": "c"}
CARD = re.compile(r"(10|[2-9TJQKA])([shdc])")
PHOTO_TYPES = {"image/png": (b"\x89PNG\r\n\x1a\n", "png"), "image/jpeg": (b"\xff\xd8\xff", "jpg"),
               "image/webp": (b"RIFF", "webp")}
MAX_PHOTO = 12 * 1024 * 1024


class HandError(ValueError):
    pass


def concept_variant(concept):
    """The Variant of a designed game recorded inside a hand ("variant": "concept"). Raises HandError for a concept that does not validate."""
    from . import concepts
    try:
        return concepts.build_variant(concepts.normalize(concept)), concepts.normalize(concept)
    except concepts.ConceptError as exc:
        raise HandError(f"The designed game in this record is not valid: {exc}") from None


def variant_of(record):
    """The Variant a record is of: a shipped game, or the designed game it carries."""
    key = record.get("variant", "nlhe")
    if key == "concept":
        return concept_variant(record.get("concept"))[0]
    return VARIANTS[key]


def parse_cards(text, what, unknown=False) -> list[str]:
    """Accepts 'Ah 9d', 'AhKd', '10h', 'A♥'. Returns ['Ah', '9d']. With `unknown`, '??' is a card nobody saw."""
    if type(text) is list:
        text = " ".join(str(t) for t in text)
    if type(text) is not str:
        raise HandError(f"{what}: cards must be text such as 'Ah Kd'")
    clean = text.strip()
    for symbol, letter in SUIT_WORD.items():
        clean = clean.replace(symbol, letter)
    clean = re.sub(r"[\s,]+", "", clean)
    clean = re.sub(r"[a-z]", lambda m: m.group().upper() if m.group() in "tjqka" else m.group(), clean)
    clean = re.sub(r"[SHDC]", lambda m: m.group().lower(), clean)
    cards, position = [], 0
    while position < len(clean):
        if unknown and clean.startswith("??", position):
            cards.append("??")
            position += 2
            continue
        match = CARD.match(clean, position)
        if not match:
            raise HandError(f"{what}: could not read a card at '{clean[position:position + 3]}' (use rank then suit, like Ah or 10s)")
        cards.append(("T" if match.group(1) == "10" else match.group(1)) + match.group(2))
        position = match.end()
    return cards


def _check_deck(vobj, cards, where):
    """A card the game's deck does not hold (a two to a five in Short Deck, whose deck has 36 cards) is refused by name."""
    if not getattr(vobj, "short", False):
        return
    for card in cards:
        if card != "??" and card[0] in "2345":
            raise HandError(f"{card} is not in the Short Deck deck ({where}): it has 36 cards, 6 to Ace, with no twos, threes, fours or fives")


def positions(count: int, family: str = "board", variant=None) -> list[str]:
    if variant is not None and variant.short and count > 2:
        # Short Deck: the seat after the button acts first before the flop, the button last (it posts the blind), so the names run from under the gun.
        return TAILS[count] if count in TAILS else [f"Seat {i + 1}" for i in range(count - 1)] + ["BTN"]
    if family == "stud":                      # no blinds: seats in dealing order, the dealer last
        return ["BTN", "Seat 1"] if count == 2 else [f"Seat {i + 1}" for i in range(count - 1)] + ["BTN"]
    if count == 2:
        return ["SB/BTN", "BB"]
    return ["SB", "BB"] + TAILS[count - 2]


def _whole(value, what, low=0):
    if type(value) is not int or value < low:
        raise HandError(f"{what} must be a whole number of at least {low}")
    return value


def _draw_entry(action, number, hole, seen, reshuffles=False):
    """A draw: the cards thrown away and the cards that replaced them. When the cards are not known (a record
    with a bot's hand hidden) only `count` is kept."""
    if action.get("count") is not None:
        count = action["count"]
        if type(count) is not int or not 0 <= count <= hole or action.get("discard") or action.get("cards"):
            raise HandError(f"Action {number}: a draw with a count must not list cards, and the count is 0 to {hole}")
        return {"count": count}
    discard, new = parse_cards(action.get("discard", ""), f"Action {number} discard"), parse_cards(action.get("cards", ""), f"Action {number} new cards")
    if len(discard) != len(new) or len(discard) > hole or len(set(discard)) != len(discard):
        raise HandError(f"Action {number}: a draw needs as many new cards as discarded ones (up to {hole}), with no repeats")
    for card in new:
        if card in seen and not reshuffles:
            raise HandError(f"{card} appears twice ({seen[card]} and a drawn card)")
        seen[card] = "a drawn card"
    return {"discard": discard, "cards": new}


def _discard_entry(action, number, seen):
    """A Pineapple discard: the one card thrown away (written "discard": "7s", or a list of one card), or, when the card is not
    known (another player's hand that was never shown), only `count: 1`. Nothing comes back, so there are no new cards."""
    if action.get("cards"):
        raise HandError(f"Action {number}: a Pineapple discard brings no new card")
    if action.get("count") is not None:
        if action["count"] != 1 or action.get("discard"):
            raise HandError(f"Action {number}: a Pineapple player discards exactly one card")
        return {"count": 1}
    discard = parse_cards(action.get("discard", ""), f"Action {number} discard")
    if len(discard) != 1:
        raise HandError(f"Action {number}: a Pineapple player discards exactly one card (you cannot keep all three)")
    return {"discard": discard}


def _street_of_card(vobj, position):
    """The street a stud player's card number `position` (from 0) is dealt on."""
    rules = vobj.rules if VARIANTS.get(vobj.key) is not vobj else None
    if rules is None:
        return STUD_STREET_OF_CARD[position]
    return mixed.stud_street_name(rules.first, max(0, position - rules.first + 1))


def _stud_cards(cards, name, fresh=False, vobj=None):
    """A stud player's cards in the order dealt: none (not allowed: the up cards decide who acts) or the cards of the first street
    up to a whole hand (3 to 7 in Seven-Card Stud), whose up cards are known; the down cards may be "??"."""
    total = mixed.stud_cards(vobj) if vobj is not None else mixed.STUD_CARDS
    first = vobj.rules.first if vobj is not None and vobj.rules is not None else 3
    if not cards and fresh:
        return
    if not cards:
        raise HandError(f"{name}'s cards are needed: in stud the up cards decide who acts (write ?? for a down card nobody saw)")
    if not first <= len(cards) <= total:
        raise HandError(f"{name} has {len(cards)} cards; this stud hand has {first} to {total}: the first street deals {first}, then one more on each later street"
                        if vobj is not None and vobj.rules is not None and VARIANTS.get(vobj.key) is not vobj else
                        f"{name} has {len(cards)} cards; a stud hand has 3 to 7: two down and one up on third street, then one more on each later street")
    for position in (mixed.up_positions(vobj) if vobj is not None else mixed.UP_POSITIONS):
        if position < len(cards) and cards[position] == "??":
            raise HandError(f"{name}'s card number {position + 1} ({_street_of_card(vobj, position) if vobj is not None else STUD_STREET_OF_CARD[position]}) "
                            "is dealt face up, so it cannot be ??: the up cards decide who acts")


from .clock import clock_text


def _clock_entry(value, number):
    """The time one action took on a chess-clock table: ms charged, the clock before and after, whether it was a flag fall and
    whether it was a snap decision."""
    if type(value) is not dict:
        raise HandError(f"Action {number}: the clock entry must be an object")
    out = {}
    for key in ("ms", "before", "after"):
        number_ = value.get(key)
        if type(number_) is not int or isinstance(number_, bool) or not 0 <= number_ <= 10 ** 9:
            raise HandError(f"Action {number}: the clock's {key} must be a whole number of milliseconds")
        out[key] = number_
    for key in ("flag", "snap"):
        if type(value.get(key, False)) is not bool:
            raise HandError(f"Action {number}: the clock's {key} must be true or false")
        out[key] = value.get(key, False)
    return out


def _clock_table(value, names):
    """The table's clock rule and every player's clock when the hand was dealt (after the increment)."""
    from . import clock as chess
    if type(value) is not dict:
        raise HandError("The clock must be an object")
    try:
        rule = chess.ClockRule.parse(value.get("rule"), ranges=False)
    except chess.ClockError as exc:
        raise HandError(str(exc)) from None
    if rule is None:
        raise HandError("The clock needs a rule")
    start = value.get("start")
    if type(start) is not dict or set(start) != set(names):
        raise HandError("The clock needs every player's time at the deal")
    for name, ms in start.items():
        if type(ms) is not int or isinstance(ms, bool) or not 0 <= ms <= 10 ** 9:
            raise HandError(f"{name}'s clock must be a whole number of milliseconds")
    grace = value.get("grace_ms", chess.GRACE_MS)
    if type(grace) is not int or not 0 <= grace <= 10_000:
        raise HandError("The grace must be a whole number of milliseconds")
    inc = value.get("increment_ms", {})
    if type(inc) is not dict or any(k not in names or type(v) is not int or v < 0 for k, v in inc.items()):
        raise HandError("The increments must name players and whole milliseconds")
    return {"rule": rule.to_dict(), "grace_ms": grace, "start": dict(start), "increment_ms": dict(inc)}


def _marked(value, key, players, vobj):
    """The names a record marks as `mucked` (their cards are not in the record: a replay settles the showdown without ever showing them) or
    `shown` (shown on purpose after the hand). Each must be a player of the hand; a mucked player has no cards listed."""
    if value in (None, []):
        return []
    if type(value) is not list or not all(type(v) is str for v in value):
        raise HandError(f"{key} must be a list of player names")
    by_name = {p["name"].lower(): p for p in players}
    out = []
    for name in value:
        player = by_name.get(name.strip().lower())
        if player is None:
            raise HandError(f"{key}: there is no player called {name!r}")
        if key == "mucked":
            if vobj.family != "board" or player["cards"]:
                raise HandError(f"{key}: {player['name']} must have no cards in the record (a board game)")
        if player["name"] not in out:
            out.append(player["name"])
    return out


def _posts(value, players, vobj, big, straddle):
    """The extra posts of a hand (`blinds.posts`), checked: a list of {player, live, dead} for seats after the big blind of a no-limit or pot-limit board game with three or more
    players. `live` is a bet posted before the cards (a straddle, or a blind posted out of position); `dead` is money in the pot that is not a bet (a dead blind). Straddles (a live post
    above the big blind) must not fall in a smaller amount than an earlier seat's."""
    if value in (None, []):
        return []
    if type(value) is not list or len(value) > 8:
        raise HandError("blinds.posts must be a list of at most eight posts")
    if vobj.family != "board" or vobj.short or vobj.structure == "fixed-limit" or len(players) < 3:
        raise HandError("Extra posts are for a no-limit or pot-limit board game with three or more players")
    if straddle:
        raise HandError("Use either blinds.straddle or blinds.posts, not both")
    index = {p["name"].lower(): i for i, p in enumerate(players)}
    out, seen, last = [], set(), 0
    for number, post in enumerate(value, 1):
        if type(post) is not dict or type(post.get("player")) is not str or post["player"].strip().lower() not in index:
            raise HandError(f"Post {number}: it must name a player of the hand")
        seat = index[post["player"].strip().lower()]
        live, dead = _whole(post.get("live", 0), f"Post {number}: the live amount"), _whole(post.get("dead", 0), f"Post {number}: the dead amount")
        if seat < 2:
            raise HandError(f"Post {number}: the small and big blind seats cannot post again")
        if seat in seen or not (live or dead) or (live and live < big) or live > big * 50 or dead > big * 50:
            raise HandError(f"Post {number}: a seat posts once, a live post is at least the big blind, and no post is above fifty big blinds")
        if live > big:
            if live < last:
                raise HandError(f"Post {number}: straddles must not get smaller from one seat to the next")
            last = live
        seen.add(seat)
        out.append((seat, {"player": players[seat]["name"], **({"live": live} if live else {}), **({"dead": dead} if dead else {})}))
    return [p for _, p in sorted(out, key=lambda t: t[0])]


def post_seats(blinds, players):
    """[(seat, live, dead)] of a normalized record's extra posts (seats counted from the small blind)."""
    index = {p["name"]: i for i, p in enumerate(players)}
    return [(index[p["player"]], p.get("live", 0), p.get("dead", 0)) for p in blinds.get("posts") or []]


def normalize(record: dict, fresh: bool = False) -> dict:
    """Strict validation of everything that can be checked without the engine. `fresh` (practice and the ring table,
    which deal their own cards) lets a stud player's cards be blank."""
    if type(record) is not dict:
        raise HandError("A hand record must be an object")
    if record.get("variant") in researchhands.RESEARCH:          # Kuhn and Leduc have their own small record (researchhands.py)
        return researchhands.normalize(record)
    variant = record.get("variant", "nlhe")
    concept = None
    if variant == "concept":                                       # a designed game that is not a shipped one: its rules travel with the hand
        vobj, concept = concept_variant(record.get("concept"))
    elif variant not in RECORDED:
        raise HandError("Hand records support: " + ", ".join(VARIANTS[k].name for k in RECORDED))
    else:
        vobj = VARIANTS[variant]
    title = record.get("title", "")
    if type(title) is not str or not title.strip() or len(title) > 120:
        raise HandError("Give the hand a title (up to 120 characters)")
    blinds = record.get("blinds", {})
    if type(blinds) is not dict:
        raise HandError("blinds must be an object with small, big and ante")
    stud = vobj.family == "stud"
    big = _whole(blinds.get("big"), "Small bet" if stud else "Button blind" if vobj.short else "Big blind", 1)
    small = big if vobj.short else _whole(blinds.get("small"), "Bring-in" if stud else "Small blind", 1)      # Short Deck has one blind, the button's: the record carries it as both numbers so nothing reads a small blind
    ante = _whole(blinds.get("ante", 0), "Ante")
    if stud and small >= big:
        raise HandError("The bring-in must be smaller than the small bet")
    if small > big:
        raise HandError("The small blind cannot be larger than the big blind")
    post = blinds.get("post")           # what the big blind seat posts when it is more than the big blind (streak blind)
    if post is not None:
        post = _whole(post, "The big blind post", big)
        if post > big * 10:
            raise HandError("The big blind post can be at most ten big blinds")
    straddle = blinds.get("straddle")   # an under-the-gun straddle (a board game with three or more players): what the third seat posts, at least the big blind
    if straddle is not None:
        straddle = _whole(straddle, "The straddle", big)
        if stud or vobj.short or vobj.family != "board" or len(record.get("players") or []) < 3 or straddle > big * 50:
            raise HandError("A straddle is for a board game with three or more players, at most fifty big blinds")
    players = record.get("players")
    if type(players) is not list or not 2 <= len(players) <= 9:
        raise HandError("A hand needs 2 to 9 players, listed from the small blind round to the button")
    hole = vobj.hole_cards
    out_players, names, seen = [], set(), {}
    for index, player in enumerate(players):
        if type(player) is not dict:
            raise HandError(f"Player {index + 1} must be an object")
        name = player.get("name")
        if type(name) is not str or not name.strip() or len(name) > 40:
            raise HandError(f"Player {index + 1} needs a name (up to 40 characters)")
        name = name.strip()
        if name.lower() in names:
            raise HandError(f"Two players are called {name}")
        names.add(name.lower())
        stack = _whole(player.get("stack"), f"{name}'s stack", 1)
        cards = parse_cards(player.get("cards", ""), f"{name}'s cards", unknown=stud)
        if stud:
            _stud_cards(cards, name, fresh, vobj)
        elif cards and len(cards) != hole:
            raise HandError(f"{name} has {len(cards)} cards; {vobj.name} uses {hole} (or leave them blank if unknown)")
        _check_deck(vobj, cards, f"{name}'s cards")
        for card in cards:
            if card in seen and card != "??":
                raise HandError(f"{card} appears twice ({seen[card]} and {name})")
            seen[card] = name
        out_players.append({"name": name, "stack": stack, "cards": cards})
    posts = _posts(blinds.get("posts"), out_players, vobj, big, straddle)
    board = parse_cards(record.get("board", ""), "Board")
    if vobj.family != "board":
        if board:
            raise HandError(f"{vobj.name} has no board")
    elif len(board) not in ((0, 1, 3, 4, 5) if vobj.door else (0, 3, 4, 5)):
        raise HandError("The board must have " + ("0, 1 (the door card), 3, 4 or 5 cards" if vobj.door else "0, 3, 4 or 5 cards"))
    _check_deck(vobj, board, "the board")
    for card in board:
        if card in seen:
            raise HandError(f"{card} appears twice ({seen[card]} and the board)")
        seen[card] = "the board"
    actions = record.get("actions", [])
    if type(actions) is not list or len(actions) > 400:
        raise HandError("actions must be a list")
    lookup = {p["name"].lower(): i for i, p in enumerate(out_players)}
    out_actions = []
    for number, action in enumerate(actions, 1):
        if type(action) is not dict:
            raise HandError(f"Action {number} must be an object")
        who, kind = action.get("player"), action.get("action")
        if type(who) is not str or who.strip().lower() not in lookup:
            raise HandError(f"Action {number}: there is no player called {who!r}")
        if kind not in ACTIONS:
            raise HandError(f"Action {number}: use one of {', '.join(ACTIONS)}")
        entry = {"player": out_players[lookup[who.strip().lower()]]["name"], "action": kind}
        if kind in ("bet", "raise"):
            entry["amount"] = _whole(action.get("amount"), f"Action {number}: the amount to bet or raise to", 1)
        if kind == "bringin" and not stud:
            raise HandError(f"Action {number}: {vobj.name} has no bring-in")
        if kind == "draw":
            if not (vobj.draw_after_flop or vobj.draws or vobj.discard_at):
                raise HandError(f"Action {number}: {vobj.name} has no " + ("discard" if vobj.use_at_most else "draw"))
            if vobj.discard_at:
                entry.update(_discard_entry(action, number, seen))
            else:
                limit = min(hole, vobj.rules.max_draw) if vobj.rules is not None and vobj.rules.max_draw else hole
                entry.update(_draw_entry(action, number, limit, seen, reshuffles=bool(vobj.draws)))
        if action.get("clock") is not None:             # chess-clock tables: what the decision cost (clock.py)
            entry["clock"] = _clock_entry(action["clock"], number)
        out_actions.append(entry)
    source = record.get("source", "")
    if type(source) is not str or len(source) > 200:
        raise HandError("source must be short text")
    out = {"format": FORMAT, "title": title.strip(), "variant": variant, "source": source.strip(),
           "blinds": {"small": small, "big": big, "ante": ante, **({"post": post} if post not in (None, big) else {}), **({"straddle": straddle} if straddle else {}), **({"posts": posts} if posts else {})},
           "players": out_players, "board": board, "actions": out_actions}
    for key in ("mucked", "shown"):                  # private tables: names whose cards were mucked (not in the record, never shown) or shown on purpose
        marked = _marked(record.get(key), key, out_players, vobj)
        if marked:
            out[key] = marked
    if concept is not None:
        out["concept"] = concept
    if record.get("clock") is not None:
        out["clock"] = _clock_table(record["clock"], [p["name"] for p in out_players])
    return out


# ---------- equity ----------
def equities(variant, hands: dict, board: list, dead: list, seed: int = 0, max_ms=None, min_samples=200, exact_ms=None):
    """Each player's share of the pot over all (or sampled) remaining boards.
    Exact when at most two cards are to come, otherwise 4,000 seeded samples. With `max_ms` (replay passes it),
    big Omaha games that would take longer than that are sampled with fewer boards, chosen from a cost table
    rather than the clock so the answer stays the same on every run."""
    from .handmath import eval_cost
    known = {c for cards in hands.values() for c in cards} | set(board) | set(dead)
    rest = [c for c in deck_of(variant) if c not in known]       # Short Deck: the 36 cards
    need = 5 - len(board)
    unit = eval_cost(variant) * len(hands)
    affordable = None if max_ms is None else int(max(min_samples, min(4000, max_ms / unit)))
    if need <= 2 and (affordable is None or comb(len(rest), need) <= max(affordable, (exact_ms or 0) / unit)):
        runouts, exact = list(combinations(rest, need)), True
    else:
        rng = Random(seed)
        count = 4000 if affordable is None else affordable
        runouts, exact = [rng.sample(rest, need) for _ in range(count)], False
    totals = {name: 0.0 for name in hands}
    for extra in runouts:
        full = board + list(extra)
        made = {name: evaluate(variant, cards, full) for name, cards in hands.items()}
        live = [i for i in range(len(variant.hand_types)) if any(m[i] is not None for m in made.values())]
        for i in live:
            best = max(m[i] for m in made.values() if m[i] is not None)
            winners = [name for name, m in made.items() if m[i] is not None and m[i] == best]
            for name in winners:
                totals[name] += 1 / len(winners) / len(live)
    return {"exact": exact, "samples": len(runouts),
            "shares": [{"name": name, "share": total / len(runouts)} for name, total in totals.items()]}


# ---------- shared by replay and practice ----------
def money(n):
    return f"{n:,}"


def street_label(board_length: int) -> str:
    return STREETS[min(board_length and board_length - 2, 3)] if board_length > 1 else "Preflop"      # one board card is Courchevel's door card: still before the flop


def opening_note(variant, blinds, posters=()):
    """The line of the first frame: what was posted and that the cards are dealt. `posters` names the seat that paid the button blind."""
    ante = f" Everyone antes {money(blinds['ante'])}." if blinds["ante"] else ""
    if variant.short:
        who = f"{posters[0]} posts" if posters else "The button posts"
        return f"{ante.strip()} {who} the button blind of {money(blinds['big'])}. Cards are dealt.".strip()
    big_note = f" ({blinds['post'] // blinds['big']} big blinds)" if blinds.get("post") and blinds["post"] % blinds["big"] == 0 else ""
    if blinds.get("posts"):
        said = []
        for post in blinds["posts"]:
            if post.get("live"):
                said.append(f"{post['player']} posts {money(post['live'])}" + (" (a straddle)" if post["live"] > blinds["big"] else " (a live blind)"))
            if post.get("dead"):
                said.append(f"{post['player']} posts a dead blind of {money(post['dead'])}")
        return f"Blinds {money(blinds['small'])} and {money(blinds['big'])} are posted. " + "; ".join(said) + f".{ante} Cards are dealt."
    if blinds.get("straddle"):
        return f"Blinds {money(blinds['small'])} and {money(blinds['big'])} and a straddle of {money(blinds['straddle'])} are posted.{ante} Cards are dealt."
    return f"Blinds {money(blinds['small'])} and {money(blinds.get('post', blinds['big']))}{big_note} are posted.{ante} Cards are dealt."


def _held(variant, state, seat, frames, index):
    """How many hole cards a seat holds in a frame. Pineapple players hold three and then two (a discard); once the hand is over
    PokerKit has emptied the holes (and those of a player who folded), so the last frame's count stands."""
    if not variant.discard_at:
        return variant.hole_cards
    if state.status and state.statuses[seat]:
        return len(state.hole_cards[seat])
    before = frames[-1]["players"][index]["count"] if frames and frames[-1] is not None else None
    return variant.hole_cards if before is None else before


def snapshot(frames, state, players, seat_of, labels, variant, start, hole, board, folded, note,
             actor=None, result=None, equity=None, ups=None, draws=None, bring_in=None, street=None, counts=None):
    """Append one frame: the table as it stands, with the payout held back until the result frame
    (PokerKit pays the pot the instant the last card lands or the last player folds).
    Stud and draw games also pass `ups` (per player, which cards are face up), `draws` (per player, the number of
    cards each draw replaced), `bring_in` (the name of the player who brought it in) and the street's name."""
    hold = not state.status and result is None and frames and frames[-1] is not None
    seats = []
    for index, player in enumerate(players):
        seat = seat_of[player["name"]]
        before = frames[-1]["players"][index] if hold else None
        cards = [None if c == "??" else c for c in (repr(c) for c in hole[player["name"]])]
        entry = {"name": player["name"], "position": labels[index],
                 "stack": before["stack"] if hold else state.stacks[seat],
                 "bet": before["bet"] if hold else state.bets[seat], "cards": cards if any(cards) else None,
                 "count": _held(variant, state, seat, frames, index) if counts is None else counts[player["name"]],
                 "folded": player["name"] in folded,
                 "allin": state.stacks[seat] == 0 and player["name"] not in folded}
        if ups is not None:
            entry["up"] = list(ups[player["name"]])
            entry["draws"] = list(draws[player["name"]]) if draws is not None else []
            entry["bring_in"] = player["name"] == bring_in
        seats.append(entry)
    frames.append({"note": note, "street": street or street_label(len(board)), "board": [repr(c) for c in board],
                   "pot": frames[-1]["pot"] if hold or result is not None else sum(start) - sum(state.stacks),
                   "players": seats, "actor": actor, "equity": equity, "result": result})


def summarize(variant, players, order, state, hole, board, folded, frames):
    """The result of a finished hand: (summary, closing note). Needs every showdown hand known."""
    payoffs = {players[index]["name"]: state.payoffs[seat] for seat, index in enumerate(order)}
    live = [p["name"] for p in players if p["name"] not in folded]
    showdown = len(live) > 1
    hands, made = [], {}
    if showdown:
        for name in live:
            made[name] = evaluate(variant, hole[name], board)
            hands.append({"name": name, "hands": [describe(m) for m in made[name]]})
    winners = [n for n, v in payoffs.items() if v > 0]
    pot = frames[-1]["pot"]
    note = (" and ".join(winners) + f" win{'s' if len(winners) == 1 else ''} the pot of {money(pot)}"
            if winners else "The pot is returned")
    out = {"payoffs": payoffs, "winners": winners, "showdown": showdown, "hands": hands, "pot": pot,
           "pots": list(variant.pots)}
    if showdown and len(variant.pots) > 1 and variant.family != "board":      # which hand takes which half, and who scooped
        out["halves"] = halves(variant, made, hands)
        sole = {h["winners"][0] for h in out["halves"] if len(h["winners"]) == 1}
        every = all(h["qualified"] and len(h["winners"]) == 1 for h in out["halves"])
        out["scoop"] = next(iter(sole)) if every and len(sole) == 1 else None
        return out, note + ". " + explain_halves(out)
    return out, note + "."


def halves(variant, made, hands):
    """For each share of the pot, the players whose hand is best at it (none where no hand qualifies, as with no
    eight-or-better low, when the best high hand takes that half too) and how that hand reads."""
    out = []
    for index, label in enumerate(variant.pots):
        held = {name: m[index] for name, m in made.items() if m[index] is not None}
        best = max(held.values()) if held else None
        winners = [name for name, hand in held.items() if hand == best]
        text = next((h["hands"][index]["detail"] for h in hands if h["name"] == winners[0]), None) if winners else None
        out.append({"pot": label, "hand": text, "winners": winners, "qualified": bool(held)})
    return out


def explain_halves(summary):
    """One sentence on the split: 'High: Ann (aces up). Low: Bob (7-5-4-3-A low). Bob scoops.'"""
    parts = []
    for half in summary["halves"]:
        short = half["pot"].split(" (")[0]
        if not half["qualified"]:
            parts.append(f"{short}: nobody qualifies, so the best high hand takes that half too.")
        else:
            parts.append(f"{short}: {' and '.join(half['winners'])} ({half['hand']}).")
    tail = f"{summary['scoop']} scoops." if summary.get("scoop") else ""
    return " ".join(parts + ([tail] if tail else []))


def _same_rules(known, variant):
    """A stud or draw game is a shipped one only when its dealing, draws, bring-in and bet sizes by round are the same too."""
    a, b = known.rules, variant.rules
    if a is None or b is None:
        return a is None and b is None
    return a.structure_key() == b.structure_key() and known.family == variant.family


def shipped_key(variant):
    """The key of the shipped game whose rules `variant` has, or None. A designed game (Design tab) that is
    exactly a shipped one counts, so its hands can be recorded and replayed."""
    if VARIANTS.get(variant.key) is variant:
        return variant.key if variant.key in RECORDED else None
    for key in RECORDED:
        known = VARIANTS[key]
        if (known.hole_cards, known.structure, known.hand_types, known.pots, known.draw_after_flop, known.board_cards,
                known.discard_at, known.use_at_most, known.short, known.door) == \
                (variant.hole_cards, variant.structure, variant.hand_types, variant.pots, variant.draw_after_flop, variant.board_cards,
                 variant.discard_at, variant.use_at_most, variant.short, variant.door) \
                and _same_rules(known, variant):
            return key
    return None


# ---------- replay ----------
def replay(record: dict, with_equity: bool = True, salt: str = "") -> dict:
    """`salt` (played hands pass their record digest and the evaluator version) is mixed into every sampling seed, so
    sampled equities are a fixed function of the stored hand; the empty default leaves the library numbers as they were.
    A record with `mucked` names (a private table's hand whose losing cards were never shown) is settled with stand-in hands that
    lose, and the stand-ins are taken out of everything returned: no card, no hand name, no equity of theirs (see `_replay_mucked`)."""
    record = normalize(record)
    if record.get("mucked") and record["variant"] not in researchhands.RESEARCH:
        return _replay_mucked(record, with_equity, salt)
    out = _replay(record, with_equity, salt)
    out.pop("_pushed", None)
    return out


def _replay_mucked(record, with_equity, salt):
    variant = variant_of(record)
    muck = set(record["mucked"])
    taken = {c for p in record["players"] for c in p["cards"]} | set(record["board"])
    spare = [repr(c) for c in deck_of(variant) if repr(c) not in taken]
    rng = Random(int(hashlib.sha256(json.dumps(record, sort_keys=True).encode("utf-8")).hexdigest()[:15], 16))
    names = [p["name"] for p in record["players"] if p["name"] in muck]
    need = variant.hole_cards * len(names)
    filled = None
    for _ in range(300):
        if need > len(spare):
            break
        draw = rng.sample(spare, need)
        trial = {**record, "players": [{**p, "cards": draw[names.index(p["name"]) * variant.hole_cards:][:variant.hole_cards]} if p["name"] in muck else p
                                       for p in record["players"]]}
        try:
            out = _replay(trial, False, salt, hidden=muck)
        except HandError:
            continue
        pushed = out.get("_pushed") or {}
        if out["complete"] and not any(pushed.get(n) for n in muck):        # a stand-in that wins nothing: the pots go where they went
            filled = trial
            break
    if filled is None:
        raise HandError("The hand could not be settled without the cards that were mucked")
    out = _replay(filled, with_equity, salt, hidden=muck)
    out.pop("_pushed", None)
    for frame in out["frames"]:
        for p in frame["players"]:
            if p["name"] in muck:
                p["cards"], p["mucked"] = None, True
        result = frame.get("result")
        if result is not None:
            result["hands"] = [h for h in result["hands"] if h["name"] not in muck]
    if out["summary"] is not None:
        out["summary"]["hands"] = [h for h in out["summary"]["hands"] if h["name"] not in muck]
        out["summary"]["mucked"] = [n for n in names]
    out["record"] = record
    out["mucked"] = names
    return out


def _open_at(state, count, straddlers):
    """Make the seat after the last straddle (or the seat after the big blind when there is none) the first to act before the flop, as the table has it. A live blind posted out of
    position is not a straddle, and the engine alone would open after it."""
    if state.actor_index is None:
        return
    want = ((max(straddlers) + 1) if straddlers else 2) % count
    for step in range(count):
        seat = (want + step) % count
        if seat in state.actor_indices:
            while state.actor_indices[0] != seat:
                state.actor_indices.rotate(-1)
            return


def _replay(record: dict, with_equity: bool = True, salt: str = "", hidden=frozenset()) -> dict:
    if record["variant"] in researchhands.RESEARCH:
        return researchhands.replay(record, with_equity, salt)
    variant = variant_of(record)
    fam = variant.family
    players, blinds = record["players"], record["blinds"]
    count = len(players)
    # PokerKit puts the big blind in seat 0 when heads-up.
    order = [1, 0] if count == 2 else list(range(count))
    seat_of = {players[index]["name"]: seat for seat, index in enumerate(order)}
    start = [players[index]["stack"] for index in order]
    try:
        extra = [(seat_of[players[seat]["name"]], live, dead) for seat, live, dead in post_seats(blinds, players)]
        state = create_state(variant, start, (blinds["small"], blinds["big"]), blinds["ante"], blinds.get("post"), blinds.get("straddle"), extra or None)
    except ValueError as exc:
        raise HandError(f"Could not set up the hand: {exc}") from None
    labels = positions(count, fam, variant)
    hole = {p["name"]: list(Card.parse("".join(p["cards"]))) for p in players}
    # Stud and draw games: what each player holds (count), which cards are face up, and what each draw replaced.
    held = {p["name"]: 0 for p in players}
    got = {p["name"]: [] for p in players}         # stud: every card dealt, in order ("??" for one nobody saw)
    ups = {p["name"]: [] for p in players}
    draw_log = {p["name"]: [] for p in players}
    bring_in = []                   # the name of the player who brought it in
    draws_done = 0
    board_left = list(Card.parse("".join(record["board"])))
    board, folded, frames, cache = [], set(), [], {}
    unknown = list(Card.parse("??"))[0]
    replacements = {}               # player name -> cards still to arrive after a draw

    budget = Budget() if with_equity else None
    random_cache, review = {}, []

    drew = False                    # Dramaha and the Pineapple games with a discard: True once the draw (discard) round is complete
    thrown_away = []                # Pineapple: every discarded card whose face is in the record (dead cards for the equity)
    own_seen = {p["name"]: [] for p in players}      # draw games: the cards each player has thrown away (their own information)
    draw_maths = with_equity and drawmath.shipped(variant)

    def draw_context(name, kind, live, to_call=0, pot=0, taken=None):
        """Draw maths of one decision (hand named, discards compared with the bots' rule), from this player's own cards and own
        discards only. None when the hand is not all known. The counting and the simulation are fetched when a step is viewed."""
        if not draw_maths or len(hole[name]) != variant.hole_cards:
            return None
        return drawmath.frame_context(variant.key, [repr(c) for c in hole[name]], own_seen[name], variant.draws - draws_done,
                                      max(1, len(live) - 1), kind, to_call, pot, taken)


    def known_for(live):
        """Equity against the hands actually held, when every live hand is known (cached per live set and street).
        Not worked out while a draw is still to come: it would ignore the cards that will change."""
        if not (with_equity and len(live) > 1 and all(hole[n] for n in live)) or (variant.draw_after_flop and not drew):
            return None
        if hidden and any(n in hidden for n in live):          # a mucked hand is a stand-in: no equity is worked out from it
            return None
        if variant.discard_at and (not drew or any(len(hole[n]) != 2 for n in live)):     # Pineapple: only the two-card hands that are left
            return None
        if fam == "stud" or fam == "draw" and draws_done < variant.draws:   # stud hands are not all dealt yet; draws may still change the cards
            return None
        key = (tuple(live), len(board), draws_done)
        if key not in cache:
            dead = [c for p in players if p["name"] not in live for c in hole[p["name"]]] + list(thrown_away)       # discards are dead cards
            cache[key] = known_equity(variant, {n: hole[n] for n in live}, board, dead, budget, salt or 0)
        return cache[key]

    def frame(note, actor=None, result=None, street=None):
        live = [p["name"] for p in players if p["name"] not in folded]
        if fam == "board":
            equity = known_for(live) if result is None and len(board) < 5 else None
            snapshot(frames, state, players, seat_of, labels, variant, start, hole, board, folded, note, actor, result, equity)
        else:
            snapshot(frames, state, players, seat_of, labels, variant, start, got if fam == "stud" else hole, board, folded, note,
                     actor, result, None, ups, draw_log, bring_in[0] if bring_in else None, street or street_now(), held)

    last_street = [None]

    def street_now():
        """The street (stud) or betting round (draw) now; the result frame keeps the last one the hand reached."""
        if not state.status and last_street[0]:
            return last_street[0]
        last_street[0] = street_name(variant, state.street_index, state.stand_patter_or_discarder_index is not None)
        return last_street[0]

    def deal_replacement():
        name = players[order[state.hole_dealee_index]]["name"]
        card = replacements[name].pop(0)
        if fam == "draw" and card is not unknown:               # after a reshuffle a card may come round again, but never to two hands at once
            for other in players:
                if other["name"] not in folded and card in hole[other["name"]]:
                    raise HandError(f"{repr(card)} is dealt to {name} while {other['name']} still holds it")
        state.deal_hole(card)
        held[name] += 1
        ups[name].append(False)
        if card is not unknown:
            hole[name].append(card)

    def deal(announce=True):
        dealt = []
        batch = []                                                  # stud: the cards of the street being dealt
        batch_street = None

        def flush():
            """One frame for a stud street: who was dealt what face up."""
            if not batch or not announce:
                batch.clear()
                return
            shown = [f"{n} {c}" for n, c, up in batch if up]
            text = ", ".join(shown) if shown else "one card face down to each player"
            frame(f"{street_name(variant, batch_street)}: {text}", street=street_name(variant, batch_street))
            batch.clear()

        while state.status:
            if state.can_burn_card():
                state.burn_card(unknown)
            elif state.can_deal_hole():
                seat = state.hole_dealee_index
                name = players[order[seat]]["name"]
                if replacements.get(name):                      # the cards that replace a draw
                    deal_replacement()
                    continue
                given = len(state.hole_cards[seat])
                if fam == "stud":
                    if state.street_index != batch_street:
                        flush()
                        batch_street = state.street_index
                    card = hole[name][given] if given < len(hole[name]) else unknown
                    if repr(card) == "??" and given in mixed.up_positions(variant):
                        raise HandError(f"{name} is dealt card number {given + 1}, which is face up, but the record lists only "
                                        f"{len(hole[name])} card{'s' if len(hole[name]) != 1 else ''} for {name}.")
                    dealing = state.deal_hole(card)
                    got[name].append(card)
                    ups[name].append(bool(dealing.statuses[-1]))         # read from the operation: a showdown can kill the hand at once
                    batch.append((name, repr(card), ups[name][-1]))
                else:
                    state.deal_hole(hole[name][given] if hole[name] else unknown)
                    ups[name].append(False)
                held[name] += 1
            elif state.can_deal_board():
                if not board_left:
                    raise HandError(f"The hand reaches the {STREETS[min(len(board) - 1, 3) if len(board) > 1 else 1].lower()}, "
                                    f"but the board has only {len(board)} card{'s' if len(board) != 1 else ''}. Add the missing board cards.")
                card = board_left.pop(0)
                state.deal_board(card)
                board.append(card)
                dealt.append(card)
                if len(board) >= 3 and not state.can_deal_board():
                    name = STREETS[len(board) - 2]
                    frame(f"{name}: {' '.join(repr(c) for c in (board if len(board) == 3 else dealt[-1:]))}")
                    dealt = []
            else:
                break
        flush()

    posted = [f"{p['name']} posts the {'small' if labels[i].startswith('SB') else 'big'} blind"
              for i, p in enumerate(players[:2])]
    try:
        deal(announce=False)
    except ValueError as exc:
        raise HandError(str(exc)) from None
    if any(live for _, live, _ in extra):                 # the engine opens after the largest bet; at a table the first to act is the seat after the last straddle (or the one after the big blind)
        _open_at(state, count, [seat for seat, live, _ in extra if live > blinds["big"]])
    ante_note = f" Everyone antes {money(blinds['ante'])}." if blinds["ante"] else ""
    clocks_now = None
    if record.get("clock"):
        clocks_now = {n: {"ms": ms, "text": clock_text(ms), "snap": ms <= 0} for n, ms in record["clock"]["start"].items()}
    frames.insert(0, None)
    frame(opening_note(variant, blinds, [players[order[seat]]["name"] for seat in range(count) if state.bets[seat]]))
    frames[0] = frames.pop()
    if clocks_now is not None:
        frames[0]["clocks"] = {n: dict(c) for n, c in clocks_now.items()}

    def stamp(action_clock, who):
        """Chess-clock tables: the clocks after this action, and what the action cost."""
        if clocks_now is None or action_clock is None:
            return
        clocks_now[who] = {"ms": action_clock["after"], "text": clock_text(action_clock["after"]), "snap": action_clock["after"] <= 0}
        frames[-1]["clocks"] = {n: dict(c) for n, c in clocks_now.items()}
        frames[-1]["clock"] = {**action_clock, "player": who}
        if action_clock["flag"]:                                   # the log line of a flag fall, as it was at the table
            words = {"fold": "folded", "check": "checked", "call": "checked", "draw": "discarded the last card dealt" if variant.discard_at else "stood pat",
                     "bringin": "brought it in"}.get(kind)
            if words:
                frames[-1]["note"] = f"{who} · Time: {words}"

    for number, action in enumerate(record["actions"], 1):
        name, kind = action["player"], action["action"]
        seat = seat_of[name]
        if not state.status:
            raise HandError(f"Action {number} ({name} {kind}): the hand is already over")
        drawer = state.stand_patter_or_discarder_index
        if kind == "draw" or drawer is not None:
            if drawer is None:
                raise HandError(f"Action {number}: {name} cannot draw now; there is no draw at this point of the hand")
            if drawer != seat or kind != "draw":
                turn = players[order[drawer]]["name"]
                word = "discard" if variant.discard_at else "draw"
                raise HandError(f"Action {number}: it is {turn}'s turn to {word}" if drawer != seat else
                                f"Action {number}: {name} must discard a card now" if variant.discard_at else
                                f"Action {number}: {name} must draw (or stand pat) now")
            thrown = action.get("discard")
            ctx_draw = None
            if thrown is not None and draw_maths:
                live_now = [p["name"] for p in players if p["name"] not in folded]
                try:
                    ctx_draw = draw_context(name, "draw", live_now, taken=[repr(c) for c in Card.parse("".join(thrown))])
                except (ValueError, drawmath.DrawMathError):
                    ctx_draw = None
            try:
                if thrown is None:                              # a hidden hand: only the number of cards is known
                    count = action["count"]
                    gone, incoming = list(state.hole_cards[seat])[:count], [unknown] * count
                else:
                    gone = list(Card.parse("".join(thrown)))
                    incoming = [] if variant.discard_at else list(Card.parse("".join(action["cards"])))
                    if not hole[name]:
                        raise HandError(f"Action {number}: {name}'s hand is not known, so the draw cannot name cards")
                    missing = [repr(c) for c in gone if c not in hole[name]]
                    if missing:
                        raise HandError(f"Action {number}: {name} does not hold {', '.join(missing)} to discard")
                state.stand_pat_or_discard(gone)
            except HandError:
                raise
            except (ValueError, KeyError, IndexError) as exc:
                raise HandError(f"Action {number} ({name} draw): {exc}") from None
            if thrown is not None:
                hole[name] = [c for c in hole[name] if c not in gone]
            held[name] -= len(gone)
            draw_log[name].append(len(gone))
            replacements[name] = incoming
            while state.status and state.can_deal_hole() and replacements.get(players[order[state.hole_dealee_index]]["name"]):
                deal_replacement()
            if state.stand_patter_or_discarder_index is None:
                drew = True
                draws_done += 1
                cache.clear()
            if variant.discard_at:
                word = f"{name} discards {repr(gone[0]) if thrown is not None else 'a card'}"
                if thrown is not None:
                    thrown_away.extend(gone)
            else:
                word = f"{name} draws {len(gone)} card{'s' if len(gone) != 1 else ''}" if gone else f"{name} stands pat"
            frame(word, actor=players.index(next(p for p in players if p["name"] == name)),
                  street=street_name(variant, state.street_index, True) if fam == "draw" else None)
            if ctx_draw is not None:
                frames[-1]["drawmath"] = ctx_draw
                row = drawmath.draw_row(variant.key, ctx_draw, name)
                review.append({"frame": len(frames) - 1, "player": name, "street": frames[-1]["street"], "action": "draw",
                               "amount": len(gone), "pot_odds": None, "equity": None, "basis": None, "flag": None,
                               "verdict": row["sentence"], "note": row["note"]})
            if thrown is not None:
                own_seen[name].extend(repr(c) for c in gone)
            stamp(action.get("clock"), name)
            try:
                deal()
            except HandError:
                raise
            except ValueError as exc:
                raise HandError(f"After action {number}: {exc}") from None
            continue
        if state.actor_index != seat:
            turn = players[order[state.actor_index]]["name"] if state.actor_index is not None else "nobody"
            raise HandError(f"Action {number}: it is {turn}'s turn, not {name}'s" + (f" (on {street_now()})" if fam != "board" else ""))
        # What the actor faces, read from the engine before the action changes anything.
        live_before = [p["name"] for p in players if p["name"] not in folded]
        top_bet, bet_before, stack = max(state.bets), state.bets[seat], state.stacks[seat]
        pot_before, to_call = sum(start) - sum(state.stacks), min(max(state.bets) - state.bets[seat], state.stacks[seat])
        behind = [state.stacks[seat_of[n]] for n in live_before if n != name]
        effective = min(stack, max(behind)) if behind else stack
        did = shown = None
        cur_street = street_now() if fam != "board" else street_label(len(board))
        try:
            if kind == "bringin":
                if not state.bring_in_status:
                    raise HandError(f"Action {number}: {name} cannot bring it in now; there is no bring-in to post")
                amount = state.post_bring_in().amount
                bring_in.append(name)
                note, did, shown = f"{name} brings it in for {money(amount)}", "bring-in", amount
            elif kind == "fold":
                state.fold()
                folded.add(name)
                note, did, shown = f"{name} folds", "fold", 0
            elif kind in ("check", "call"):
                amount = state.check_or_call().amount
                if (kind == "check") != (amount == 0):
                    raise HandError(f"Action {number}: {name} cannot {kind} here; "
                                    + ("there is a bet of " + money(amount) + " to call" if amount else "there is nothing to call"))
                note = f"{name} calls {money(amount)}" if amount else f"{name} checks"
                did, shown = ("call" if amount else "check"), amount
            else:
                total = state.stacks[seat] + state.bets[seat]
                to = total if kind == "allin" else action["amount"]
                if kind == "allin" and (to <= max(state.bets) or not state.can_complete_bet_or_raise_to(to)):
                    amount = state.check_or_call().amount          # all in for less than the bet
                    note, did, shown = f"{name} calls all in for {money(amount)}", "call", amount
                else:
                    opening = max(state.bets) == 0
                    completing = fam == "stud" and state.street_index == 0 and bool(state.completion_status)
                    state.complete_bet_or_raise_to(to)
                    note = (f"{name} goes all in for {money(to)}" if state.stacks[seat] == 0
                            else f"{name} completes to {money(to)}" if completing
                            else f"{name} bets {money(to)}" if opening else f"{name} raises to {money(to)}")
                    did, shown = ("all-in" if state.stacks[seat] == 0 else "bet" if opening else "raise"), to
        except HandError:
            raise
        except ValueError as exc:
            raise HandError(f"Action {number} ({name} {kind}): {exc}" + (f" (on {cur_street})" if fam != "board" else "")) from None
        # Decision maths (the board has not changed yet, so equity is the actor's at the moment of choosing).
        known = known_for(live_before)
        known = (next(s["share"] for s in known["shares"] if s["name"] == name), known["exact"]) if known else None
        rand = visible = None
        if fam == "stud":
            mine = got[name]
            if with_equity and len(live_before) > 1 and mine and all(repr(c) != "??" for c in mine):
                seen_up = {n: [c for c, u in zip(got[n], ups[n]) if u] for n in got}
                key = (name, len(mine), tuple(live_before))
                if key not in random_cache:
                    seed = (f"{salt}|" if salt else "") + f"{name}|{len(mine)}|{len(live_before)}|" + "".join(repr(c) for c in mine) \
                        + "|" + "".join(repr(c) for n in sorted(seen_up) for c in seen_up[n])
                    random_cache[key] = stud_equity(variant, mine, [seen_up[n] for n in live_before if n != name],
                                                    [c for n in got if n not in live_before for c, u in zip(got[n], ups[n]) if u], seed, budget)
                visible = random_cache[key]
        elif (with_equity and hole[name] and name not in hidden and fam == "board" and len(live_before) > 1 and not variant.discard_at
              and (known is None or budget.left >= RANDOM_EXTRA_MS)):          # Pineapple with a discard: no random-hand figure
            key = (name, len(board), len(live_before))
            if key not in random_cache:
                seed = (f"{salt}|" if salt else "") + f"{name}|{len(board)}|{len(live_before)}|" + "".join(repr(c) for c in hole[name] + board)
                random_cache[key] = random_equity(variant, hole[name], board, [], len(live_before) - 1, seed, budget)
            rand = random_cache[key]
        decision = decide(name=name, street=cur_street, to_call=to_call, pot=pot_before, stack=stack,
                          effective=effective, did=did, amount=shown, bet_before=bet_before, top_bet=top_bet,
                          all_in=state.stacks[seat] == 0 and did != "fold", known=known, random=rand, money=money,
                          visible=visible, no_equity=NO_EQUITY_PINEAPPLE if variant.discard_at else NO_EQUITY.get(fam))
        frame(note, actor=players.index(next(p for p in players if p["name"] == name)), street=cur_street if fam != "board" else None)
        frames[-1]["decision"] = decision
        if draw_maths:
            try:
                ctx_bet = draw_context(name, "bet", live_before, to_call, pot_before)
            except (ValueError, drawmath.DrawMathError):
                ctx_bet = None
            if ctx_bet is not None:
                frames[-1]["drawmath"] = ctx_bet
        stamp(action.get("clock"), name)
        review.append(review_row(len(frames) - 1, name, decision))
        try:
            deal()
        except HandError:
            raise
        except ValueError as exc:
            raise HandError(f"After action {number}: {exc}. Players who reach showdown need their cards filled in.") from None

    complete = not state.status
    summary = None
    if complete:
        live = [p["name"] for p in players if p["name"] not in folded]
        missing = [n for n in live if not hole[n] or any(repr(c) == "??" for c in hole[n])] if len(live) > 1 else []
        if missing:
            raise HandError(f"{' and '.join(missing)} reached showdown, so they need their cards filled in.")
        summary, note = summarize(variant, players, order, state, hole, board, folded, frames)
        frame(note, result=summary)
        seat_name = {seat: name for name, seat in seat_of.items()}
        pushed = {name: 0 for name in seat_name.values()}            # chips each player was paid out of a pot (a mucked hand is only settled if it was paid none)
        for op in state.operations:
            if type(op).__name__ == "ChipsPushing":
                for i, amount in enumerate(op.amounts):
                    pushed[seat_name[i]] += amount
        if draw_maths and len(live) > 1:                # the final cards of everyone at the showdown, each named and placed in the ranking
            finals = [{"name": n, "ctx": drawmath.frame_context(variant.key, [repr(c) for c in hole[n]], own_seen[n], 0, len(live) - 1, "final")}
                      for n in live if len(hole[n]) == variant.hole_cards]
            if finals:
                frames[-1]["drawfinal"] = finals
    else:
        if state.actor_index is None:              # betting is over but PokerKit cannot show down unknown cards
            missing = [p["name"] for p in players if p["name"] not in folded
                       and (not hole[p["name"]] or any(repr(c) == "??" for c in hole[p["name"]]))]
            raise HandError(f"{' and '.join(missing) or 'Someone'} reached showdown, so they need their cards filled in.")
        waiting = players[order[state.actor_index]]["name"] if state.actor_index is not None else None
        frames[-1]["note"] += f" — the record stops here{', with ' + waiting + ' to act' if waiting else ''}."
    if clocks_now is not None:                         # every frame shows the clocks as they stood
        last = None
        for one in frames:
            if "clocks" in one:
                last = one["clocks"]
            elif last is not None:
                one["clocks"] = last
    return {"record": record, "frames": frames, "complete": complete, "summary": summary,
            "variant_name": variant.name, "review": review, "family": fam, "_pushed": pushed if complete else None,
            **({"draw_maths": {"game": variant.key, "explain": drawmath.EXPLAIN[variant.key] if variant.key in drawmath.EXPLAIN else
                               " ".join(drawmath.EXPLAIN[h] for h in variant.rules.rankings), "model": drawmath.MODEL_VERSION}}
               if draw_maths else {})}


# ---------- storage ----------
class HandLibrary:
    def __init__(self, root):
        self.root = Path(root) / "hands"

    @staticmethod
    def _check(hand_id):
        if type(hand_id) is not str or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,90}", hand_id):
            raise HandError("Unknown hand")
        return hand_id

    def save(self, record: dict) -> str:
        outcome = replay(record, with_equity=False)            # never store a hand the engine rejects
        record = outcome["record"]
        digest = hashlib.sha256(json.dumps(record, sort_keys=True).encode()).hexdigest()[:8]
        slug = re.sub(r"[^a-z0-9]+", "-", record["title"].lower()).strip("-")[:60] or "hand"
        hand_id = f"{slug}-{digest}"
        folder = self.root / hand_id
        folder.mkdir(parents=True, exist_ok=True)
        temp = folder / "hand.json.tmp"
        temp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(temp, folder / "hand.json")
        return hand_id

    def load(self, hand_id: str) -> dict:
        path = self.root / self._check(hand_id) / "hand.json"
        if not path.is_file():
            raise HandError("Unknown hand")
        return json.loads(path.read_text(encoding="utf-8"))

    def photo_path(self, hand_id: str):
        folder = self.root / self._check(hand_id)
        return next((p for p in sorted(folder.glob("photo.*")) if p.suffix[1:] in ("png", "jpg", "webp")), None)

    def save_photo(self, hand_id: str, content_type: str, data: bytes) -> None:
        self.load(hand_id)
        if content_type not in PHOTO_TYPES:
            raise HandError("Photos must be PNG, JPEG or WebP")
        magic, extension = PHOTO_TYPES[content_type]
        if not data.startswith(magic) or (extension == "webp" and data[8:12] != b"WEBP"):
            raise HandError("That file is not a valid image of the type it claims to be")
        if len(data) > MAX_PHOTO:
            raise HandError("Photos can be at most 12 MB")
        folder = self.root / hand_id
        temp = folder / "photo.tmp"
        temp.write_bytes(data)
        os.replace(temp, folder / f"photo.{extension}")

    def list(self) -> list[dict]:
        if not self.root.is_dir():
            return []
        out = []
        for folder in sorted(self.root.iterdir()):
            path = folder / "hand.json"
            if path.is_file():
                record = json.loads(path.read_text(encoding="utf-8"))
                out.append({"id": folder.name, "title": record["title"], "variant": VARIANTS[record["variant"]].name,
                            "players": len(record["players"]), "source": record.get("source", ""),
                            "photo": self.photo_path(folder.name) is not None})
        return out
