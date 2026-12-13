"""Rabbit hunt and "run it again": what-ifs about a hand that is over. Nothing here changes a hand or moves a chip.

Rabbit hunt reveals the cards the hand would have dealt next, taken from the hand's own deck order exactly as the engine
would have dealt them (burn cards included, so the cards are the ones really next, not just the next ones in the deck):
the rest of the board for a flop game, each player's next up and down cards for a stud game. A draw game has no rabbit:
what comes next depends on discards that were never made.

Run it again deals the rest of the board again from the cards nobody has seen, N times, from a stated seed, and reports
each runout (up to ten) and how the pot would have split. It needs the hands of everyone still in at the end of the betting.

Both only ever use what the person is allowed to know: their own cards, and the others' only when the table was played
with the cards up or when a review chose to show folded cards.
"""
from random import Random

from pokerkit import Card, Deck

from . import hands as hands_module
from . import mixed
from .variants import UNKNOWN, describe, evaluate

STREET_OF_BOARD = {3: "Flop", 4: "Turn", 5: "River"}
RERUN_COUNTS = (1, 3, 10, 100)
LIST_RUNOUTS_UP_TO = 10
HONEST = "What-if: this is not part of the recorded hand. No chips move."
DRAW_REASON = ("Not offered for draw games: the cards that would have come next depend on the discards, and the discards were "
               "never made.")


SHORT_DOOR_REASON = ("Not offered for Short Deck and Courchevel: the rabbit hunt and Run it again deal from a 52-card deck and a flop of three cards "
                     "together, and neither fits a 36-card deck or a flop that starts with a door card.")


PINEAPPLE_REASON = ("Not offered for the Pineapple games yet: the order the cards would have come in is replayed for the games without a "
                    "discard, and the Pineapple discard has not been checked against it.")


class RabbitError(ValueError):
    pass


# ---------- the engine's dealing, replayed on a copy of the deck ----------
def remaining_board_streets(have: int) -> list[int]:
    """The board cards still to come as the engine deals them: [3, 1, 1] from nothing, [1, 1] after the flop, [1] after the turn."""
    if have not in (0, 3, 4, 5):
        raise RabbitError("The board has an unusual number of cards")
    return {0: [3, 1, 1], 3: [1, 1], 4: [1], 5: []}[have]


def board_runout(variant, deck, have, known=()):
    """What the engine would deal next on the board. `deck` is the hand's deck as the engine holds it (the next card is the
    LAST one); `known` is cards promised for the board before the deck is used (a staged board). Returns
    [{"street", "burned", "cards"}] without changing its arguments. A street burns a card only while the deck can still
    cover every board card to come, the engine's own rule."""
    pool, promised, board_now, out = list(deck), list(known), have, []
    for count in remaining_board_streets(have):
        coming = max(0, variant.board_cards - board_now - len(promised))
        burned = pool.pop() if len(pool) > coming else None
        cards = []
        for _ in range(count):
            if promised:
                cards.append(promised.pop(0))
            elif pool:
                cards.append(pool.pop())
            else:
                raise RabbitError("The deck ran out")
        board_now += count
        out.append({"street": STREET_OF_BOARD[board_now], "burned": None if burned is None else repr(burned), "cards": [repr(c) for c in cards]})
    return out


def stud_runout(deck, live):
    """What the engine would deal next in stud. `live` maps a seat to how many cards that player holds. Each remaining street
    burns a card while every live player can still be dealt every card owed, then deals one card to each live seat in seat order.
    Returns {seat: [card, ...]} and the streets dealt."""
    pool, held, out, streets = list(deck), dict(live), {seat: [] for seat in live}, 0
    while held and min(held.values()) < mixed.STUD_CARDS:
        owed = sum(mixed.STUD_CARDS - n for n in held.values())
        if len(pool) - 1 >= owed:
            pool.pop()
        for seat in sorted(held):
            if not pool:
                raise RabbitError("The deck ran out")
            out[seat].append(repr(pool.pop()))
            held[seat] += 1
        streets += 1
    return {"streets": streets, "cards": out}


# ---------- a hand the engine is holding (or held), seen the same way whichever session type it is ----------
class Hand:
    """What the rabbit and rerun code need from a finished hand: the variant, the replay of its record, the deck as the engine
    holds it, and who the viewer may see. `deck`/`known` are None for a hand whose deck order was not kept."""

    def __init__(self, variant, out, deck=None, known=(), hero=None, up_all=False, deck_note=None):
        self.variant, self.out, self.deck, self.known = variant, out, deck, list(known)
        self.hero, self.up_all, self.deck_note = hero, up_all, deck_note

    def visible(self, name):
        return name == self.hero or self.up_all


def from_session(variant, out, obj, hero, up_all=False):
    """A live HandSession or RingSession (after it ended) together with the replay of its record."""
    return Hand(variant, out, deck=list(obj.deck), known=list(getattr(obj, "known_board", []) or []), hero=hero, up_all=up_all)


def deck_note(variant, out, obj):
    """What a stored hand keeps of its deck order: the cards that would have come next (see `offered`). None when not offered."""
    hand = Hand(variant, out, deck=list(obj.deck), known=list(getattr(obj, "known_board", []) or []))
    why = hunt_reason(hand)
    if why:
        return None
    return hunt_cards(hand)


NO_DECK = ("This hand's deck order was not kept (it was played before decks were stored, or it was imported), so the cards that "
           "would have come cannot be known.")
RANDOM_HONEST = ("Dealt at random: these cards are drawn at random from the cards you cannot see, from the seed shown. They are NOT the cards "
                 "that would have come, and they are not part of the recorded hand. No chips move.")


def _structure_reason(hand: Hand):
    """Why there is nothing to deal for this hand (whatever is known about its deck), or None."""
    variant, out = hand.variant, hand.out
    if variant.research:
        return "Not offered for Kuhn and Leduc."
    if variant.family == "draw":
        return DRAW_REASON
    if variant.discard_at or variant.use_at_most:
        return PINEAPPLE_REASON
    if variant.short or variant.door:
        return SHORT_DOOR_REASON
    if not out["complete"]:
        return "The hand is not over."
    board = out["frames"][-1]["board"]
    if variant.family == "board":
        if variant.draw_after_flop and len(board) < 4:
            return DRAW_REASON
        if len(board) >= variant.board_cards:
            return "Every card was already dealt."
    elif variant.family == "stud":
        if variant.key == "concept":
            return "Rabbit hunting is offered for the shipped stud games only."
        live = _live_seats(out)
        if not live or all(n >= mixed.STUD_CARDS for n in live.values()):
            return "Every card was already dealt."
    return None


def hunt_reason(hand: Hand):
    """Why a rabbit hunt is not offered for this hand, or None when it is."""
    why = _structure_reason(hand)
    if why:
        return why
    if hand.deck is None and hand.deck_note is None:
        return NO_DECK
    return None


def random_reason(hand: Hand):
    """Why "Deal the rest at random" is not offered, or None when it is. It stands in for a rabbit hunt only where the real
    cards cannot be known: it is never offered beside a hand whose deck order is known."""
    why = _structure_reason(hand)
    if why:
        return why
    if hand.deck is None and hand.deck_note is None:
        return None
    return "This hand's real next cards are known: use Rabbit hunt."


def random_cards(hand: Hand, seed: int):
    """The rest of the hand dealt at random from the cards the viewer cannot see (not the board and not any card shown in the
    hand), in the same shape as `hunt_cards`. The same seed gives the same cards."""
    variant, out = hand.variant, hand.out
    last = out["frames"][-1]
    seen = {c for c in last["board"]}
    for p in last["players"]:
        seen.update(c for c in (p["cards"] or []) if c and c != "??")
    pool = [repr(c) for c in Deck.STANDARD if repr(c) not in seen]
    rng = Random(seed)
    if variant.family == "board":
        have = len(last["board"])
        cards = rng.sample(pool, variant.board_cards - have)
        streets, at = [], 0
        for count in remaining_board_streets(have):
            at += count
            streets.append({"street": STREET_OF_BOARD[have + at], "burned": None, "cards": cards[at - count:at]})
        return {"kind": "board", "have": have, "streets": streets}
    held = _live_seats(out)
    names = [p["name"] for p in out["record"]["players"]]
    owed = sum(mixed.STUD_CARDS - n for n in held.values())
    drawn = rng.sample(pool, owed)
    nxt = {i: [] for i in held}
    streets = 0
    while any(held[i] < mixed.STUD_CARDS for i in held):
        for i in sorted(held):
            if held[i] < mixed.STUD_CARDS:
                nxt[i].append(drawn.pop())
                held[i] += 1
        streets += 1
    return {"kind": "stud", "streets": streets, "players": [{"name": names[i], "next": cards} for i, cards in sorted(nxt.items())]}


def _live_seats(out):
    """Stud: how many cards each player still in at the end holds (keyed by the player's index in the record)."""
    last = out["frames"][-1]
    return {i: p["count"] for i, p in enumerate(last["players"]) if not p["folded"]}


def hunt_cards(hand: Hand):
    """The cards that would have come (see `board_runout`/`stud_runout`), or the stored note of them."""
    if hand.deck_note is not None:
        return hand.deck_note
    variant, out = hand.variant, hand.out
    if variant.family == "board":
        streets = board_runout(variant, hand.deck, len(out["frames"][-1]["board"]), hand.known)
        return {"kind": "board", "have": len(out["frames"][-1]["board"]), "streets": streets}
    names = [p["name"] for p in out["record"]["players"]]
    run = stud_runout(hand.deck, _live_seats(out))
    return {"kind": "stud", "streets": run["streets"],
            "players": [{"name": names[i], "next": cards} for i, cards in sorted(run["cards"].items())]}


# ---------- what the hands would have made ----------
def _cards_of(player):
    return [c for c in (player["cards"] or [])]


def _parse(cards):
    return list(Card.parse("".join(cards)))


def hunt(hand: Hand, seed=None) -> dict:
    """The rabbit hunt: the cards, and what each hand the viewer may see would have made. With a `seed` it is the random
    deal instead, for a hand whose real next cards are not known: the same result, marked "random" and worded as such."""
    if seed is None:
        why = hunt_reason(hand)
        if why:
            raise RabbitError(why)
        note = hunt_cards(hand)
    else:
        why = random_reason(hand)
        if why:
            raise RabbitError(why)
        if type(seed) is not int or not 0 <= seed < 2 ** 53:
            raise RabbitError("The seed must be a whole number")
        note = random_cards(hand, seed)
    last = hand.out["frames"][-1]
    out = _hunt_board(hand, note, last) if note["kind"] == "board" else _hunt_stud(hand, note, last)
    if seed is not None:
        out.update(random=True, seed=seed, honest=RANDOM_HONEST)
        out["lines"] = [line.replace("would have made", "would make").replace("would have won", "would win") for line in out["lines"]]
    return out


def _hunt_board(hand, note, last):
    variant = hand.variant
    final = list(last["board"]) + [c for street in note["streets"] for c in street["cards"]]
    rows, hidden, made = [], [], {}
    for p in last["players"]:
        mine = _cards_of(p)
        if not hand.visible(p["name"]) or not mine:
            hidden.append(p["name"])
            continue
        shares = evaluate(variant, _parse(mine), _parse(final))
        made[p["name"]] = shares
        rows.append({"name": p["name"], "you": p["name"] == hand.hero, "folded": p["folded"], "cards": mine,
                     "made": [None if s is None else describe(s) for s in shares]})
    winners = _winners(variant, made)
    for row in rows:
        row["wins"] = [i for i, w in enumerate(winners) if row["name"] in w]
    lines = _lines(variant, rows, winners, hidden, "board")
    return {"kind": "board", "have": note["have"], "streets": note["streets"], "board": final, "hands": rows, "hidden": hidden,
            "winners": winners, "lines": lines, "pots": list(variant.pots), "honest": HONEST}


def _winners(variant, made):
    """Per share of the pot, the names whose hand is best among those given (a share nobody qualifies for has none)."""
    out = []
    for i in range(len(variant.pots)):
        held = {n: m[i] for n, m in made.items() if m[i] is not None}
        best = max(held.values()) if held else None
        out.append([n for n, h in held.items() if h == best] if held else [])
    return out


def _lines(variant, rows, winners, hidden, kind):
    who = lambda r: "You" if r["you"] else r["name"]
    verb = lambda r, a, b: a if r["you"] else b
    lines = []
    for r in rows:
        parts = [f"{m['detail']}" if m else "no qualifying hand" for m in r["made"]]
        label = [p.split(" (")[0] for p in variant.pots]
        text = " and ".join(parts) if len(parts) == 1 else "; ".join(f"{l.lower()}: {t}" for l, t in zip(label, parts))
        won = [i for i, w in enumerate(winners) if r["name"] in w]
        tail = ""
        if won and len(rows) > 1:
            tail = f", {verb(r, 'which wins', 'which would have won')}" + ("" if len(variant.pots) == 1 else " " + " and ".join(variant.pots[i].split(" (")[0].lower() for i in won))
        lines.append(f"{who(r)} {verb(r, 'would have made', 'would have made')} {text}{tail}.")
    if hidden:
        lines.append("Not shown: " + ", ".join(hidden) + " (their cards are hidden at this table).")
    return lines


def _hunt_stud(hand, note, last):
    variant = hand.variant
    rows, made, hidden = [], {}, []
    by_name = {p["name"]: p for p in last["players"]}
    for entry in note["players"]:
        p = by_name[entry["name"]]
        shown = []
        for offset, card in enumerate(entry["next"]):
            index = p["count"] + offset
            up = index in mixed.up_positions(variant)
            shown.append({"card": card if (up or hand.visible(p["name"])) else None, "up": up})
        row = {"name": p["name"], "you": p["name"] == hand.hero, "folded": False, "next": shown, "cards": _cards_of(p), "made": []}
        mine = _cards_of(p)
        if hand.visible(p["name"]) and mine and all(c is not None for c in mine):
            full = mine + entry["next"]
            if len(full) == mixed.stud_cards(variant):
                shares = evaluate(variant, _parse(full), [])
                made[p["name"]] = shares
                row["made"] = [None if s is None else describe(s) for s in shares]
        else:
            hidden.append(p["name"])
        rows.append(row)
    winners = _winners(variant, made) if len(made) == len(rows) else [[] for _ in variant.pots]
    for row in rows:
        row["wins"] = [i for i, w in enumerate(winners) if row["name"] in w]
    lines = _lines(variant, [r for r in rows if r["made"]], winners, hidden, "stud")
    return {"kind": "stud", "streets": note["streets"], "hands": rows, "hidden": hidden, "winners": winners, "lines": lines,
            "pots": list(variant.pots), "honest": HONEST}


# ---------- run it again ----------
def situation(hand: Hand):
    """What a rerun starts from: the board when the betting ended and the hands still in then. Returns (dict, None) or (None, reason)."""
    variant, out = hand.variant, hand.out
    if variant.research or variant.family != "board" or variant.draw_after_flop:
        return None, "Run it again is for the board games without a draw."
    if variant.discard_at or variant.use_at_most:
        return None, "Run it again is not offered for the Pineapple games yet: the discard has not been checked against the replayed deck."
    if variant.short or variant.door:
        return None, SHORT_DOOR_REASON
    actions = [i for i, f in enumerate(out["frames"]) if f["actor"] is not None]
    if not actions:
        return None, "Nobody acted in this hand."
    at = out["frames"][actions[-1]]
    board = list(at["board"])
    last = out["frames"][-1]
    live = [p for p in last["players"] if not p["folded"]]
    if len(live) < 2:
        return None, "Run it again needs two or more hands still in when the betting ended; here everyone else folded."
    if len(board) >= variant.board_cards:
        return None, "No cards were left to come when the betting ended."
    unknown = [p["name"] for p in live if not hand.visible(p["name"]) or not _cards_of(p)]
    if unknown:
        return None, ("Run it again needs every hand still in to be known; " + ", ".join(unknown)
                      + " " + ("is" if len(unknown) == 1 else "are") + " hidden. Play with the cards up, or show folded cards in a review.")
    dead = [c for p in last["players"] if p["folded"] and hand.visible(p["name"]) for c in _cards_of(p)]
    return {"board": board, "live": {p["name"]: _cards_of(p) for p in live}, "dead": dead,
            "street": STREET_OF_BOARD.get(len(board), "Preflop") if board else "Preflop"}, None


def rerun_reason(hand: Hand):
    return situation(hand)[1]


def rerun(hand: Hand, n: int, seed: int) -> dict:
    """Deal the rest of the board again `n` times from the unseen cards with `seed`."""
    if n not in RERUN_COUNTS:
        raise RabbitError("Run it again 1, 3, 10 or 100 times")
    if type(seed) is not int or not 0 <= seed < 2 ** 53:
        raise RabbitError("The seed must be a whole number")
    start, reason = situation(hand)
    if reason:
        raise RabbitError(reason)
    variant = hand.variant
    board, live, dead = start["board"], start["live"], start["dead"]
    known = {c for cards in live.values() for c in cards} | set(board) | set(dead)
    pool = [c for c in Deck.STANDARD if repr(c) not in known]
    need = variant.board_cards - len(board)
    rng = Random(seed)
    names = list(live)
    totals = {n_: 0.0 for n_ in names}
    sole = {n_: 0 for n_ in names}                  # runouts a hand wins every share of the pot alone
    listed = []
    for _ in range(n):
        extra = [repr(c) for c in rng.sample(pool, need)]
        full = board + extra
        made = {name: evaluate(variant, _parse(cards), _parse(full)) for name, cards in live.items()}
        winners = _winners(variant, made)
        live_shares = [i for i, w in enumerate(winners) if w]
        for i in live_shares:
            for name in winners[i]:
                totals[name] += 1 / len(winners[i]) / len(live_shares)
        scoop = {name for name in names if live_shares and all(winners[i] == [name] for i in live_shares)}
        for name in scoop:
            sole[name] += 1
        if n <= LIST_RUNOUTS_UP_TO:
            listed.append({"cards": extra, "board": full,
                           "winners": [list(w) for w in winners],
                           "made": {name: [None if s is None else describe(s)["detail"] for s in shares] for name, shares in made.items()}})
    split = [{"name": name, "share": totals[name] / n, "equity_pct": round(100 * totals[name] / n, 1), "scoops": sole[name]} for name in names]
    from .hands import equities
    eq = equities(variant, {name: _parse(cards) for name, cards in live.items()}, _parse(board), _parse(dead), 0, max_ms=2500)
    return {"n": n, "seed": seed, "street": start["street"], "board": board, "hands": [{"name": nm, "cards": live[nm]} for nm in names],
            "runouts": listed, "split": split, "pots": list(variant.pots),
            "equity": {"exact": eq["exact"], "samples": eq["samples"],
                       "shares": [{"name": s["name"], "share": s["share"], "pct": round(100 * s["share"], 1)} for s in eq["shares"]]},
            "honest": HONEST}


def default_seed(identity: str, n: int) -> int:
    """A seed for the person who did not choose one: a fixed function of the hand and the count, shown with the result."""
    import hashlib
    return int(hashlib.sha256(f"{identity}|{n}".encode()).hexdigest()[:10], 16)


# ---------- the site side: sessions, stored hands, routes ----------
def _session_parts(lab, session):
    """(variant, finished engine hand, record, hero name) of a web session whose hand is over, or raises RabbitError."""
    from . import ringplay
    if session.get("ring") is not None:
        table = session["ring"]
        obj = table.session
        if obj is None or not obj.terminal:
            raise RabbitError("The hand is not over")
        return obj.variant, obj, ringplay._parts(table, obj)[0], table.hero
    if session.get("practice") is not None:
        obj = session["practice"]
        if not obj.terminal:
            raise RabbitError("The hand is not over")
        return obj.variant, obj, lab.practice_parts(session)[0], obj.hero
    obj = session.get("hand")
    if obj is None or not obj.terminal:
        raise RabbitError("The hand is not over")
    return obj.variant, obj, lab.heads_parts(session, False)[0], session["hero_name"]


def live_hand(lab, session) -> Hand:
    variant, obj, record, hero = _session_parts(lab, session)
    out = hands_module.replay(record, with_equity=False)
    return Hand(variant, out, deck=list(obj.deck), known=list(getattr(obj, "known_board", []) or []), hero=hero,
                up_all=bool(session.get("cards_up")))


def stored_hand(lab, session_id, hand_id, show_folded=False) -> Hand:
    stored = lab.history.load(session_id, hand_id)
    meta = stored["played"]
    record = lab.history.viewable(session_id, hand_id, show_folded)
    out = hands_module.replay(record, with_equity=False)
    note = lab.history.annotation(session_id, hand_id, "deck")
    return Hand(hands_module.variant_of(record), out, deck=None, hero=meta["hero"],
                up_all=bool(show_folded or meta.get("cards_up")), deck_note=note)


def offers(hand: Hand) -> dict:
    """What the person may do with this finished hand, and why not when they may not."""
    why_hunt, why_again, why_random = hunt_reason(hand), rerun_reason(hand), random_reason(hand)
    return {"hunt": {"offered": why_hunt is None, "reason": why_hunt}, "again": {"offered": why_again is None, "reason": why_again},
            "random": {"offered": why_random is None, "reason": why_random}, "counts": list(RERUN_COUNTS)}


def keep_deck(lab, session) -> None:
    """When a hand has just been stored: keep the cards it would have dealt next with it (an annotation), so a review can rabbit hunt
    later. Never raises: a hand without one simply cannot be rabbit hunted from a review."""
    try:
        result = session.get("recorded")
        if not result or not result.get("ok") or not result.get("id"):
            return
        variant, obj, record, hero = _session_parts(lab, session)
        out = hands_module.replay(record, with_equity=False)
        note = deck_note(variant, out, obj)
        if note is not None:
            lab.history.annotate(result["session"], result["id"], "deck", note)
    except Exception:
        pass


def whatif_view(lab, session) -> dict | None:
    """The offers for the `whatif` field of a finished hand's view (None when something stops them being worked out)."""
    try:
        return offers(live_hand(lab, session))
    except Exception:
        return None


def _target(lab, data):
    """The hand a request is about: ('live', hand, session) for a token, ('played', hand, (sid, hid)) or ('library', hand, None)."""
    token = data.get("token")
    if token is not None:
        session = lab.sessions.get(token) if type(token) is str else None
        if session is None:
            raise RabbitError("That hand is no longer available.")
        return "live", live_hand(lab, session), session
    played = data.get("played")
    if played is not None:
        if type(played) is not dict or type(played.get("show_folded", False)) is not bool:
            raise RabbitError("played must give a session and a hand id")
        sid, hid = played.get("session"), played.get("id")
        return "played", stored_hand(lab, sid, hid, played.get("show_folded", False)), (sid, hid)
    if data.get("library") is not None:
        out = hands_module.replay(lab.library.load(data.get("library")), with_equity=False)
        return "library", Hand(hands_module.variant_of(out["record"]), out, hero=None, up_all=True), None
    raise RabbitError("Say which hand: a token, a played hand or a library hand")


def _where(kind, extra, lab):
    """(session id, hand id) to keep an annotation under, or None."""
    if kind == "played":
        return extra
    if kind == "live":
        recorded = extra.get("recorded") or {}
        return (recorded["session"], recorded["id"]) if recorded.get("ok") and recorded.get("id") else None
    return None


def route(lab, name, data):
    """/api/rabbit/offers, /hunt, /again and /stored."""
    kind, hand, extra = _target(lab, data)
    where = _where(kind, extra, lab)
    if name == "offers":
        return offers(hand)
    if name == "hunt":
        result = hunt(hand)
        result["stored"] = False
        if where:
            lab.history.annotate(where[0], where[1], "rabbit", result)
            result["stored"] = True
        return result
    if name == "random":
        seed = data.get("seed")
        if seed is None:
            identity = "|".join(map(str, where)) if where else str(hand.out["record"]["title"]) + "|" + str(hand.out["record"]["actions"])
            seed = default_seed(identity, "random")
        result = hunt(hand, seed)
        result["stored"] = False                      # a random deal is not a fact about the hand: it is never kept beside it
        return result
    if name == "again":
        count = data.get("n")
        if type(count) is not int:
            raise RabbitError("Run it again 1, 3, 10 or 100 times")
        seed = data.get("seed")
        if seed is None:
            identity = "|".join(map(str, where)) if where else str(hand.out["record"]["title"]) + "|" + str(hand.out["record"]["actions"])
            seed = default_seed(identity, count)
        result = rerun(hand, count, seed)
        result["stored"] = False
        if where:
            lab.history.annotate(where[0], where[1], f"rerun-{count}", result)
            result["stored"] = True
        return result
    if name == "stored":
        if not where:
            return {"hunt": None, "reruns": {}}
        found = lab.history.annotations(where[0], where[1])
        return {"hunt": found.get("rabbit"), "reruns": {k: v for k, v in found.items() if k.startswith("rerun-")}}
    raise RabbitError("Unknown operation")
