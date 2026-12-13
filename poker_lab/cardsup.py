"""Cards up (docs/RABBIT_CARDSUP_SPEC.md section B): a study mode where every hand is shown to the viewer.

Showing the cards changes nothing about play: the bots are never given this flag and decide from the same state either way.
What it adds is live equity for every hand still in, and pot odds for the player to act. Hands played this way are recorded
with `cards_up: true` and kept out of results, the leak finder and drill statistics unless asked for."""
from __future__ import annotations

from . import mixed
from .rabbit import _parse

NOTICE = ("Cards-up study mode: every hand is shown. This hand is recorded as study and is left out of your results, "
          "leak finder and drill statistics.")
BANNER = "Cards up: study hand, left out of your results"
LIVE_MS = 300                                          # the clock-free budget handed to the equity count (see hands.equities)


class CardsUpError(ValueError):
    pass


def flag(data) -> bool:
    value = data.get("cards_up", False)
    if type(value) is not bool:
        raise CardsUpError("cards_up must be true or false")
    return value


def _unavailable(reason):
    return {"available": False, "reason": reason, "shares": [], "pot_odds": None}


def equity_block(variant, live: dict, board: list, dead: list, pot: int, to_call: int | None, hero: str | None) -> dict:
    """Equity of every hand still in, with the pot odds for the player to act. `live` maps name -> hole cards (strings)."""
    if variant.family != "board" or getattr(variant, "draw_after_flop", False) or variant.research:
        return _unavailable("Live equity is shown for the board games without a draw; the cards are face up here but no equity is counted.")
    if getattr(variant, "discard_at", 0) or getattr(variant, "use_at_most", 0):
        return _unavailable("Live equity is not shown for the Pineapple games: with three hole cards and a discard it would not be a Hold'em number.")
    if len(live) < 2:
        return _unavailable("Only one hand is left in.")
    if any(not cards for cards in live.values()):
        return _unavailable("A hand has no cards yet.")
    from .hands import equities
    result = equities(variant, {n: _parse(c) for n, c in live.items()}, _parse(board), _parse(dead), 0, max_ms=LIVE_MS)
    shares = [{"name": s["name"], "pct": round(100 * s["share"], 1), "share": s["share"]} for s in result["shares"]]
    odds = None
    if to_call is not None and hero in live and to_call > 0:
        mine = next(s["share"] for s in result["shares"] if s["name"] == hero)
        need = to_call / (pot + to_call)
        odds = {"to_call": to_call, "pot": pot, "needed_pct": round(100 * need, 1), "equity_pct": round(100 * mine, 1),
                "enough": mine >= need,
                "text": (f"Calling {to_call} to win {pot + to_call}: you need {100 * need:.1f}% and have {100 * mine:.1f}% "
                         "of the pot on the cards alone (later betting is not counted)")}
    return {"available": True, "reason": None, "exact": result["exact"], "samples": result["samples"], "shares": shares,
            "pot_odds": odds, "notice": NOTICE, "banner": BANNER}


def heads_block(session, hand) -> dict | None:
    """Equity block of a heads-up Play-tab hand, or None when the table is not cards up."""
    if not session.get("cards_up"):
        return None
    seat = session["seat"]
    hero = session.get("hero_name") or "You"
    names = {seat: hero, 1 - seat: "Opponent"}
    if hand.terminal:
        return {"available": False, "reason": "The hand is over.", "shares": [], "pot_odds": None, "notice": NOTICE, "banner": BANNER}
    live = {names[s]: [repr(c) for c in hand.holes[s]] for s in (0, 1)}
    legal = hand.legal() if hand.to_act == seat else None
    to_call = legal["call"] if legal and legal.get("kind") == "bet" else None
    out = equity_block(hand.variant, live, [repr(c) for c in hand.board], [], hand.pot, to_call, hero)
    out["notice"], out["banner"] = NOTICE, BANNER
    out["seats"] = {names[s]: s for s in (0, 1)}
    return out


def ring_block(session, hand) -> dict | None:
    """The same for a ring table or a practice hand (`hand` is a practice.RingSession)."""
    if not session.get("cards_up"):
        return None
    if hand.terminal:
        return {"available": False, "reason": "The hand is over.", "shares": [], "pot_odds": None, "notice": NOTICE, "banner": BANNER}
    frame = hand.frames[-1]
    live = {p["name"]: p["cards"] for p in frame["players"] if not p["folded"] and p["cards"]}
    dead = [c for p in frame["players"] if p["folded"] and p["cards"] for c in p["cards"]]
    legal = hand.legal() if hand.to_act == hand.hero_seat else None
    to_call = legal["call"] if legal and legal.get("kind") == "bet" else None
    out = equity_block(hand.variant, live, list(frame["board"]), dead, hand.pot, to_call, hand.hero)
    out["notice"], out["banner"] = NOTICE, BANNER
    return out


# ---------- deal a spot: choose the cards, the rest are random from the seed ----------
class SpotError(ValueError):
    pass


def _card(value):
    """One staged cell: a card such as 'As', or None for an unset cell."""
    if value in (None, ""):
        return None
    from pokerkit import Card
    if type(value) is not str:
        raise SpotError("A card is written like As or 7h")
    try:
        cards = list(Card.parse(value))
    except Exception:
        raise SpotError(f"{value!r} is not a card; write it like As or 7h") from None
    if len(cards) != 1:
        raise SpotError(f"{value!r} is not one card")
    return repr(cards[0])


def stage(variant, count: int, spot, seed: int) -> dict:
    """Validate a staged spot and fill every unset hole card (of a hand that has any card set) and every unset flop/turn/river card
    that comes before a set one with a card drawn from the seed.
    `spot` is {"hands": [per seat: hole_cards cells], "board": [up to five cells]}. Returns {"hands": [per seat: [] or the full hole
    cards], "board": the known board prefix (0, 3, 4 or 5 cards), "set": how many cells were chosen, "random": how many were drawn}.
    Stud and draw games deal in more than one round, so their unset cells are left to the seeded deal (see `stage_rounds`)."""
    from random import Random
    from .variants import deck_of
    if variant.research:
        raise SpotError(f"{variant.name} cannot be staged: a spot is dealt in the PokerKit games, not in Kuhn or Leduc.")
    if variant.family != "board":
        return stage_rounds(variant, count, spot)
    if type(spot) is not dict:
        raise SpotError("spot must give hands and a board")
    hands, board = spot.get("hands", []), spot.get("board", [])
    if type(hands) is not list or len(hands) > count or any(type(h) is not list or len(h) > variant.hole_cards for h in hands):
        raise SpotError(f"Each of the {count} seats takes up to {variant.hole_cards} hole cards")
    if type(board) is not list or len(board) > variant.board_cards:
        raise SpotError(f"The board takes up to {variant.board_cards} cards")
    cells = [[_card(c) for c in h] + [None] * (variant.hole_cards - len(h)) for h in hands]
    cells += [[None] * variant.hole_cards for _ in range(count - len(cells))]
    bcells = [_card(c) for c in board] + [None] * (variant.board_cards - len(board))
    chosen = [c for row in cells for c in row if c] + [c for c in bcells if c]
    seen = set()
    for card in chosen:
        if card in seen:
            raise SpotError(f"{card} is chosen twice; a deck has one of each card")
        seen.add(card)
    last = max((i for i, c in enumerate(bcells) if c), default=-1)
    prefix = 0 if last < 0 else max(3, last + 1)
    deck = [repr(c) for c in deck_of(variant)]
    for card in chosen:
        if card not in deck:
            raise SpotError(f"{card} is not in the {len(deck)}-card deck of {variant.name}")
    pool = [c for c in deck if c not in seen]
    rng = Random(seed * 31 + 7)
    rng.shuffle(pool)
    drawn = 0
    holes = []
    for row in cells:
        if any(row):
            full = []
            for c in row:
                if c is None:
                    c = pool.pop()
                    drawn += 1
                full.append(c)
            holes.append(full)
        else:
            holes.append([])
    known = []
    for i in range(prefix):
        c = bcells[i]
        if c is None:
            c = pool.pop()
            drawn += 1
        known.append(c)
    return {"hands": holes, "board": known, "set": len(chosen), "random": drawn}


def stage_rounds(variant, count: int, spot) -> dict:
    """A staged spot for a stud or draw game. `spot` is {"hands": [per seat: up to N cells]} where N is seven (stud: the cards in the
    order dealt, the first two and the last face down, the third to the sixth face up) or the starting hand (draw). A cell is a card or
    null. Cells left null are dealt from the seeded deck when their turn comes. Returns {"hands": [per seat: N cells], "board": [],
    "set": chosen cells, "random": 0, "rounds": True}."""
    if type(spot) is not dict:
        raise SpotError("spot must give hands")
    if spot.get("board") not in (None, [], ()) and any(c not in (None, "") for c in spot.get("board")):
        raise SpotError(f"{variant.name} has no board")
    size = mixed.stud_cards(variant) if variant.family == "stud" else variant.hole_cards
    hands = spot.get("hands", [])
    what = (("seven cards (two down, four up, one down)" if size == mixed.STUD_CARDS else f"{size} cards in the order dealt")
            if variant.family == "stud" else f"a starting hand of {size} cards")
    if type(hands) is not list or len(hands) > count or any(type(h) is not list or len(h) > size for h in hands):
        raise SpotError(f"Each of the {count} seats takes {what}")
    cells = [[_card(c) for c in h] + [None] * (size - len(h)) for h in hands]
    cells += [[None] * size for _ in range(count - len(cells))]
    seen = {}
    for seat, row in enumerate(cells):
        for card in row:
            if card is None:
                continue
            if card in seen:
                raise SpotError(f"{card} is chosen twice (seat {seen[card] + 1} and seat {seat + 1}); a deck has one of each card")
            seen[card] = seat
    return {"hands": cells, "board": [], "set": len(seen), "random": 0, "rounds": True}
