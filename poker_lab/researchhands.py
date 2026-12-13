"""Hand records for the two research games, Kuhn and Leduc, so that a Play-tab hand of either is stored and replays.

A record has the same shape as every other hand record (players, cards, board, actions) with these rules:
  * two players, listed in the order they act (seat 0 first; neither game has a button or blinds), stacks 3 (Kuhn) and 13 (Leduc);
  * `blinds` is always small 1, big 1, ante 1: both players ante one chip and bets are fixed by the game;
  * each player holds one card ("Js", "Qh"...); Leduc's public card is the record's board, written once round 2 begins;
  * actions are check, bet, call, fold and (Leduc) raise. A bet or raise names the size it is made to in its round.
The replay uses `kuhn.py` and `leduc.py`, the same state machines the solvers are checked against, for who may act, what is legal,
when the hand ends and what it pays, and builds frames in the shape `hands.replay` builds so the table renderer shows them.
"""
from collections import Counter

from . import handmath, kuhn, leduc
from .contracts import Action

RESEARCH = ("kuhn", "leduc")
STACKS = {"kuhn": 3, "leduc": 13}
DECKS = {"kuhn": ("Js", "Qs", "Ks"), "leduc": ("Js", "Jh", "Qs", "Qh", "Ks", "Kh")}
RANK_NAMES = {"J": "jack", "Q": "queen", "K": "king"}
POT_LABEL = {"kuhn": "High card", "leduc": "Best hand"}
LABELS = ("Seat 1", "Seat 2")
NO_EQUITY = "Equity is not worked out for Kuhn and Leduc: the Learn tab solves them exactly."
KINDS = {"kuhn": ("check", "bet", "call", "fold"), "leduc": ("check", "bet", "call", "fold", "raise")}
BLINDS = {"small": 1, "big": 1, "ante": 1}


def _error(message):
    from .hands import HandError
    return HandError(message)


def is_research(variant) -> bool:
    return variant in RESEARCH


def normalize(record: dict) -> dict:
    """Validation of a Kuhn or Leduc record without the engine. A player whose cards are not known has none (a folded hand)."""
    variant = record.get("variant")
    title = record.get("title", "")
    if type(title) is not str or not title.strip() or len(title) > 120:
        raise _error("Give the hand a title (up to 120 characters)")
    blinds = record.get("blinds", BLINDS)
    if blinds != BLINDS:
        raise _error("Kuhn and Leduc have fixed antes and bets: small 1, big 1, ante 1")
    players = record.get("players")
    if type(players) is not list or len(players) != 2:
        raise _error("A Kuhn or Leduc hand has exactly two players, listed in the order they act")
    deck, names, seen, out_players = DECKS[variant], set(), Counter(), []
    for index, player in enumerate(players):
        if type(player) is not dict:
            raise _error(f"Player {index + 1} must be an object")
        name = player.get("name")
        if type(name) is not str or not name.strip() or len(name) > 40:
            raise _error(f"Player {index + 1} needs a name (up to 40 characters)")
        name = name.strip()
        if name.lower() in names:
            raise _error(f"Two players are called {name}")
        names.add(name.lower())
        if player.get("stack") != STACKS[variant]:
            raise _error(f"{name}'s stack must be {STACKS[variant]} in {variant.capitalize()}")
        cards = _cards(player.get("cards", []), f"{name}'s cards", deck)
        if len(cards) > 1:
            raise _error(f"{name} has {len(cards)} cards; {variant.capitalize()} deals one")
        seen.update(cards)
        out_players.append({"name": name, "stack": player["stack"], "cards": cards})
    board = _cards(record.get("board", []), "Board", deck)
    if len(board) > (1 if variant == "leduc" else 0):
        raise _error("Kuhn has no board" if variant == "kuhn" else "Leduc has one board card")
    seen.update(board)
    for card, count in seen.items():
        if count > 1:
            raise _error(f"{card} appears twice")
    actions = record.get("actions", [])
    if type(actions) is not list or len(actions) > 20:
        raise _error("actions must be a list")
    lookup = {p["name"].lower(): p["name"] for p in out_players}
    out_actions = []
    for number, action in enumerate(actions, 1):
        if type(action) is not dict:
            raise _error(f"Action {number} must be an object")
        who, kind = action.get("player"), action.get("action")
        if type(who) is not str or who.strip().lower() not in lookup:
            raise _error(f"Action {number}: there is no player called {who!r}")
        if kind not in KINDS[variant]:
            raise _error(f"Action {number}: {variant.capitalize()} has {', '.join(KINDS[variant])}")
        entry = {"player": lookup[who.strip().lower()], "action": kind}
        if kind in ("bet", "raise"):
            if type(action.get("amount")) is not int or action["amount"] < 1:
                raise _error(f"Action {number}: the amount to bet or raise to must be a whole number")
            entry["amount"] = action["amount"]
        out_actions.append(entry)
    source = record.get("source", "")
    if type(source) is not str or len(source) > 200:
        raise _error("source must be short text")
    return {"format": 1, "title": title.strip(), "variant": variant, "source": source.strip(), "blinds": dict(BLINDS),
            "players": out_players, "board": board, "actions": out_actions}


def _cards(value, what, deck):
    if type(value) is str:
        value = [value[i:i + 2] for i in range(0, len(value.strip()), 2)] if value.strip() else []
    if type(value) is not list:
        raise _error(f"{what}: cards must be a list such as ['Js']")
    for card in value:
        if card not in deck:
            raise _error(f"{what}: {card!r} is not a card of this game ({', '.join(deck)})")
    return list(value)


def money(n):
    return f"{n:,}"


def _fill(variant, players, board):
    """Cards for the state machine: the known ones, and stand-ins for a card nobody saw (only a fold can then end the hand)."""
    used = [c for p in players for c in p["cards"]] + list(board)
    out = []
    for p in players:
        if p["cards"]:
            out.append(p["cards"][0])
        else:
            pick = next(c for c in DECKS[variant] if c not in used)
            used.append(pick)
            out.append(pick)
    extra = board[0] if board else next(c for c in DECKS[variant] if c not in used)
    return out, extra


def _initial(variant, cards, extra):
    if variant == "kuhn":
        return kuhn.KuhnState((cards[0][0], cards[1][0]))
    return leduc.LeducState((cards[0][0], cards[1][0]), extra[0])


def replay(record: dict, with_equity: bool = True, salt: str = "") -> dict:
    """Replay a Kuhn or Leduc record. Returns what `hands.replay` returns (record, frames, complete, summary, variant_name, review, family)."""
    record = normalize(record)
    variant = record["variant"]
    players, board = record["players"], record["board"]
    names = [p["name"] for p in players]
    unknown = [p["name"] for p in players if not p["cards"]]
    cards, extra = _fill(variant, players, board)
    state = _initial(variant, cards, extra)
    start = STACKS[variant]
    frames, review = [], []
    paid = [1, 1]                       # chips in the pot from each player so far (the ante and earlier rounds)
    level = [0, 0]                      # chips each player has put in this round
    shown_board = []

    def frame(note, actor=None, result=None, street=None, hold=False):
        stacks = [start - paid[i] - level[i] for i in (0, 1)]
        pot = sum(paid) + sum(level)
        entries = []
        for i, p in enumerate(players):
            entries.append({"name": p["name"], "position": LABELS[i], "stack": stacks[i], "bet": level[i],
                            "cards": list(p["cards"]) if p["cards"] else None, "count": 1,
                            "folded": folded[i], "allin": stacks[i] == 0 and not folded[i]})
        frames.append({"note": note, "street": street or _street(state, variant), "board": list(shown_board), "pot": pot,
                       "players": entries, "actor": actor, "equity": None, "result": result})

    folded = [False, False]
    frame(f"Both players ante 1. Cards are dealt, one each.")
    for number, action in enumerate(record["actions"], 1):
        if state.terminal:
            raise _error(f"Action {number} ({action['player']} {action['action']}): the hand is already over")
        who = state.observe().player
        name, kind = action["player"], action["action"]
        if names[who] != name:
            raise _error(f"Action {number}: it is {names[who]}'s turn, not {name}'s")
        legal = [a.kind for a in state.observe().legal_actions]
        if kind not in legal:
            raise _error(f"Action {number} ({name} {kind}): {variant.capitalize()} allows {', '.join(legal)} here")
        rounds_now = len(state.rounds) if variant == "leduc" else 1
        round_index = rounds_now - 1
        size = leduc.BET[round_index] if variant == "leduc" else 1
        top = max(level)
        mine = level[who]
        pot_before = sum(paid) + sum(level)
        to_call = top - mine
        stack_before = start - paid[who] - level[who]
        if kind in ("bet", "raise"):
            to = size if kind == "bet" else top + size
            if action["amount"] != to:
                raise _error(f"Action {number} ({name} {kind}): in this round a {kind} is to {to}, not {action['amount']}")
        street = _street(state, variant)
        state = state.apply(Action(kind))
        if kind == "fold":
            folded[who] = True
            note, did, shown = f"{name} folds", "fold", 0
        elif kind == "check":
            note, did, shown = f"{name} checks", "check", 0
        elif kind == "call":
            level[who] = top
            note, did, shown = f"{name} calls {money(to_call)}", "call", to_call
        else:
            level[who] = to
            opening = top == 0
            note = f"{name} {'bets' if opening else 'raises to'} {money(to)}"
            did, shown = ("bet" if opening else "raise"), to
        decision = handmath.decide(name=name, street=street, to_call=to_call, pot=pot_before, stack=stack_before,
                                   effective=min(stack_before, start - paid[1 - who] - level[1 - who] + 0), did=did, amount=shown,
                                   bet_before=mine, top_bet=top, all_in=False, known=None, random=None, money=money, visible=None,
                                   no_equity=NO_EQUITY)
        frame(note, actor=who, street=street)
        frames[-1]["decision"] = decision
        review.append(handmath.review_row(len(frames) - 1, name, decision))
        if variant == "leduc" and not state.terminal and state.history and state.history[-1] == leduc.ROUND_BREAK:
            for i in (0, 1):                                   # the first round is over: its bets go into the pot
                paid[i] += level[i]
                level[i] = 0
            if not board:
                raise _error("The hand reaches round 2, but the record has no board card")
            shown_board.append(board[0])
            frame(f"Round 2: the board card is {board[0]}", street="Round 2")
    complete = state.terminal
    summary = None
    if complete:
        if variant == "leduc" and len(state.rounds) == 2 and not shown_board:
            shown_board.append(board[0] if board else extra)
        showdown = state.history[-1] != "fold"
        if showdown and unknown:
            raise _error(f"{' and '.join(unknown)} reached showdown, so they need their cards filled in.")
        if showdown and variant == "leduc" and not board:
            raise _error("The hand reaches showdown, but the record has no board card")
        for i in (0, 1):
            paid[i] += level[i]
            level[i] = 0
        value = state.payoffs()
        payoffs = {names[0]: value[0], names[1]: value[1]}
        hands, winners = [], [n for n, v in payoffs.items() if v > 0]
        if showdown:
            for i, p in enumerate(players):
                hands.append({"name": p["name"], "hands": [_describe(variant, p["cards"][0], board[0] if board else None)]})
        pot = sum(paid)
        if value[0] == 0 and value[1] == 0 and showdown:
            note = f"The pot of {money(pot)} is split"
        else:
            note = " and ".join(winners) + f" win{'s' if len(winners) == 1 else ''} the pot of {money(pot)}"
        summary = {"payoffs": payoffs, "winners": winners, "showdown": showdown, "hands": hands, "pot": pot, "pots": [POT_LABEL[variant]]}
        final = [start - paid[i] + (pot if names[i] in winners and len(winners) == 1 else pot // 2 if showdown and not winners else 0)
                 for i in (0, 1)]
        frame(note + ".", result=summary, street="Showdown" if showdown else frames[-1]["street"])
        for i in (0, 1):
            frames[-1]["players"][i]["stack"] = final[i]
            frames[-1]["players"][i]["bet"] = 0
            frames[-1]["players"][i]["allin"] = False
        frames[-1]["pot"] = pot
    else:
        who = state.observe().player
        frames[-1]["note"] += f" — the record stops here, with {names[who]} to act."
    return {"record": record, "frames": frames, "complete": complete, "summary": summary,
            "variant_name": "Kuhn poker" if variant == "kuhn" else "Leduc hold'em", "review": review, "family": "board"}


def _street(state, variant):
    if variant == "kuhn":
        return "Betting"
    return f"Round {len(state.rounds)}" if not state.terminal else "Round " + str(len(state.rounds))


def _describe(variant, card, board):
    rank = card[0]
    if variant == "leduc" and board and board[0] == rank:
        return {"label": "Pair", "cards": [card, board], "detail": f"pair of {RANK_NAMES[rank]}s with the board"}
    return {"label": "High card", "cards": [card], "detail": f"{RANK_NAMES[rank]} high"}


# ---------- a played hand as a record ----------
def record_from_session(session, hero_seat, hero, opponent, title, source="Played on the Play tab") -> dict:
    """A Kuhn or Leduc HandSession (variants.py) as a record. Works at any point of the hand: a hand still in progress gives its
    actions so far. The players are listed in PokerKit's seat order, which is the order they act in these games."""
    variant = session.variant.key
    names = {hero_seat: hero, 1 - hero_seat: opponent}
    board, actions = [], []
    for event in session.events:
        if event["t"] == "board":
            board.append(event["card"])
        elif event["t"] == "act":
            entry = {"player": names[event["p"]], "action": event["kind"]}
            if event["kind"] in ("bet", "raise"):
                entry["amount"] = event["to"]
            actions.append(entry)
    return {"title": title, "variant": variant, "source": source, "blinds": dict(BLINDS),
            "players": [{"name": names[seat], "stack": session.start[seat], "cards": [repr(c) for c in session.holes[seat]]}
                        for seat in (0, 1)],
            "board": board, "actions": actions}
