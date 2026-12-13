"""The Razz and Stud trainer (docs/STUD_TRAINER_SPEC.md): practice at the two skills stud games turn on, reading the upcards and remembering the dead cards.

Three drills, one page (Solver tab, "Stud and Razz trainer"):

* "dead": a third-street deal at an eight-handed table is shown for a few seconds while some players fold in turn, then a question about what was seen:
  how many cards of a rank are gone, which of four ranks is completely live, or how many of your outs (cards for an 8-low in Razz, cards of your suit in
  Seven-Card Stud and Stud Hi-Lo) are already showing. Every answer is a count of the dealt cards.
* "board": two to four hands on third to sixth street with the upcards shown: whose board is the best (lowest in Razz, highest in Stud and Stud Hi-Lo), who
  acts first, who brings it in. The answer is the seat PokerKit's own game class opens the betting with (`engine_opener`: the same `State` the Play tab
  deals, advanced to that street), and the ordering shown in the reveal uses PokerKit's own opening lookups. No hand evaluator is written here.
* "share": Razz on third or fourth street, your cards against one opponent's shown cards and the dead upcards: guess your share of the pot if all the cards
  are dealt out and nobody folds. The figure is a seeded sampled rollout through the site's Razz evaluation (`fastshare.stud_share`, tested to agree with
  PokerKit's own); the opponent's hole cards and every card still to come are drawn from the unseen cards. Scoring and wording as in the equity drill
  (`equitydrill`): mean error, lean, "close" within 5 points, never marked right or wrong.

HONESTY. It counts, ranks by the rules of the game and estimates. There are no starting-hand charts and no play-or-fold answers: the site has no solved
stud ranges and nothing here implies any. It never says what to do.

A run is a seeded list of questions, each a pure function of (setup, seed, question number) (`make_question`). A question never carries its answer: the
answer is worked out on the server when the reply arrives (`truth_of`). Results live in the drill tables of played.db (`drill_runs` kind "studdrill",
`drill_answers` type "studdrill", the numbers in the row's JSON); they are not counted in the site's totals and never go in the feed.
"""
from collections import Counter, OrderedDict
import hashlib
import json
import random
import secrets

from pokerkit import Card
from pokerkit.state import _HighHandOpeningLookup, _LowHandOpeningLookup

from . import fastshare, mixed, variants
from .drills import canonical, RUN_ID, SEED
from .equitydrill import CLOSE, EQUITY_SENTENCE, TRIVIAL, error_of, lean_sentence, _mean

VERSION = 1                                     # the question-generation version: stored with the run
KIND = TYPE = "studdrill"
KEY_VERSION = "1"
LABEL = "Stud and Razz trainer"
COUNTS = (10, 20)
DRILLS = {"dead": "Dead cards", "board": "Who is ahead on board", "share": "Share estimate"}
GAMES = {"razz": "Razz", "stud": "Seven-Card Stud", "stud8": "Seven-Card Stud Hi-Lo"}
SHOW = (3, 5, 8, 0)                             # seconds the deal stays up; 0 is until the person presses
STREETS = ("mixed", "3", "4")                   # the share drill's street: third, fourth or either
KIND_NAMES = {"count": "How many are gone", "live": "Which rank is live", "outs": "Outs already seen",
              "best": "Best board", "first": "Who acts first", "bring": "Who brings it in", "share": "Share estimate"}
DEAD_KINDS = ("count", "live", "outs")
BOARD_KINDS = ("best", "first", "bring")
SEATS = 8                                       # the dead-cards table
SAMPLES = 6000                                  # random deals in a share figure
HUD_WINDOW = 100
HUD_WARN = 30
TRIES = 8
MAX_CACHE = 256

RANKS = "23456789TJQKA"
SUITS = "cdhs"
DECK = [r + s for r in RANKS for s in SUITS]
SUIT_NAMES = {"c": "clubs", "d": "diamonds", "h": "hearts", "s": "spades"}
LOW_RANKS = "A2345678"                          # the ranks an 8-low is made of
RANK_WORD = {"A": "ace", "K": "king", "Q": "queen", "J": "jack", "T": "ten", "9": "nine", "8": "eight", "7": "seven", "6": "six", "5": "five", "4": "four",
             "3": "three", "2": "two"}
PLURAL = mixed._PLURAL
SIGNED = lambda v: f"{v:+.1f}"
STREET_NAMES = {3: "3rd street", 4: "4th street", 5: "5th street", 6: "6th street"}
NOT_OFFERED = ("There are no starting-hand charts here and no play-or-fold answers: the site has no solved stud ranges. The drills count dealt cards, "
               "rank boards by the rules of the game and estimate a share.")
DRILL_NOTES = {
    "dead": "A third-street deal is shown for a few seconds while some players fold in turn. Then one question about the cards you saw. Your own three "
            "cards and every upcard that was dealt count as seen, including the cards of the players who folded.",
    "board": "Two to four hands with their upcards showing. Whose board is the best, who acts first, or who brings it in, by the rules of the game. "
             "The answers come from PokerKit's own game rules.",
    "share": "Razz, third or fourth street: your cards against one opponent's shown cards and the dead upcards. Guess your share of the pot. "
             "The true figure is a sampled rollout, so it carries a small sampling error that the page states.",
}


# --------------------------------------------------------------------------- setup
def _text(value, name, allowed):
    if type(value) is not str or value not in allowed:
        raise ValueError(f"{name} must be one of: " + ", ".join(allowed))
    return value


def normalize_setup(raw):
    """The setup of a run, checked and completed. Raises ValueError with a message the page can show."""
    if type(raw) is not dict:
        raise ValueError("The setup must be an object")
    drill = _text(raw.get("drill", "dead"), "The drill", tuple(DRILLS))
    game = _text(raw.get("game", "razz"), "The game", tuple(GAMES))
    if drill == "share" and game != "razz":
        raise ValueError("The share estimate is offered for Razz only")
    show = raw.get("show", 5)
    if drill == "dead":
        if type(show) is not int or type(show) is bool or show not in SHOW:
            raise ValueError("The deal can stay up for " + ", ".join(str(s) for s in SHOW if s) + " seconds, or until you press (0)")
    else:
        show = 0
    street = _text(raw.get("street", "mixed"), "The street", STREETS) if drill == "share" else "mixed"
    return {"drill": drill, "game": game, "show": show, "street": street}


def rng_for(seed, n, salt=""):
    return random.Random(f"phl-studdrill|{VERSION}|{seed}|{n}|{salt}")


def _qkey(spec):
    return hashlib.sha256(canonical(spec).encode("utf-8")).hexdigest()[:12]


def _cards(texts):
    return list(Card.parse("".join(texts)))


def _plural(rank):
    return PLURAL[rank]


def _list_cards(cs):
    return " ".join(("10" if c[0] == "T" else c[0]) + c[1] for c in cs)


# --------------------------------------------------------------------------- the game's own rules (PokerKit)
_LOW = _LowHandOpeningLookup()
_HIGH = _HighHandOpeningLookup()


def _lookup(game):
    return _LOW if game == "razz" else _HIGH


def _filler(used, count):
    """Cards for the face-down places of a deal where only the upcards matter: they decide nothing about who opens."""
    out = [c for c in DECK if c not in used][:count]
    if len(out) < count:
        raise ValueError("The table needs more cards than a deck holds")
    return out


def engine_opener(game, seats, held):
    """The seat (0-based) PokerKit's own game class lets act first once every seat holds `held` cards. `seats` is each seat's cards as text in the order
    they were dealt (two down, then the upcards). This builds the same `State` the Play tab deals and advances it: the bring-in and a call from everyone
    each street, then the next card, so the opening rule of that street (highest or lowest card for the bring-in, highest or lowest hand showing after
    that) is the game's own."""
    n = len(seats)
    state = mixed.GAMES[game].create_state(variants.AUTOMATIONS, True, 1, 2, 4, 8, (400,) * n, n)
    queues = [_cards(s) for s in seats]

    def deal():
        while state.status:
            if state.can_burn_card():
                state.burn_card(variants.UNKNOWN)
            elif state.can_deal_hole():
                state.deal_hole(queues[state.hole_dealee_index].pop(0))
            else:
                break
    deal()
    while len(state.hole_cards[0]) < held:
        while state.status and state.actor_index is not None:
            if state.can_post_bring_in():
                state.post_bring_in()
            elif state.can_check_or_call():
                state.check_or_call()
            else:
                raise ValueError("The betting did not reach the next street")
        deal()
    return state.actor_index


def board_order(game, ups):
    """The seats (0-based) from the best board to the worst by the game's own lookup, as groups of equal boards: [[2], [0, 1]]. Razz ranks the lowest
    showing first, Stud and Stud Hi-Lo the highest. `ups` is each seat's upcards as text."""
    lookup = _lookup(game)
    entries = [lookup.get_entry_or_none(_cards(u)) for u in ups]
    keys = sorted(set(e.index for e in entries), reverse=(game != "razz"))
    return [[i for i, e in enumerate(entries) if e.index == k] for k in keys]


def board_text(game, ups):
    """A board in words, from counting its ranks: '7-5-3' for a Razz board, 'pair of 5s (5-5)' for a Stud one."""
    ace_low = game == "razz"
    ranks = mixed.ranks_text(ups, ace_low)
    counts = Counter(c[0] for c in ups)
    if game == "razz":
        paired = sorted((r for r, k in counts.items() if k > 1), key=mixed.rank_key(True))
        return ranks + (" (paired: " + ", ".join(f"two {_plural(r)}" if counts[r] == 2 else f"{counts[r]} {_plural(r)}" for r in paired) + ")" if paired else "")
    return f"{mixed._partial_high(ups)} ({ranks})"


# --------------------------------------------------------------------------- drill 1: dead cards
def _dead_deal(rng, game, show, want_suited):
    for _ in range(40):
        cards = rng.sample(DECK, SEATS * 3)
        seats = [{"seat": i + 1, "down": cards[3 * i:3 * i + 2], "up": cards[3 * i + 2]} for i in range(SEATS)]
        hero = rng.randrange(SEATS)
        h = seats[hero]
        mine = h["down"] + [h["up"]]
        if not want_suited or max(Counter(c[1] for c in mine).values()) >= 2:
            break
    opener = engine_opener(game, [s["down"] + [s["up"]] for s in seats], 3)
    k = rng.randint(2, 3 if show == 3 else 5)
    pool = [i for i in range(SEATS) if i != hero and i != opener]          # the player who brings it in has put chips in: he stays
    folders = rng.sample(pool, k)
    folders.sort(key=lambda i: (i - opener) % SEATS)                        # in turn, from the bring-in
    return seats, hero, opener, folders


def _seen_by(q):
    """What the hero has seen: (own cards, every dealt upcard, the other seats' upcards), as text."""
    hero = next(s for s in q["seats"] if s["hero"])
    own = list(hero["down"]) + [hero["up"]]
    ups = [s["up"] for s in q["seats"]]
    others = [s["up"] for s in q["seats"] if not s["hero"]]
    return own, ups, others


def _dead_question(setup, seed, n):
    game = setup["game"]
    rng = rng_for(seed, n, "dead")
    kind = rng.choices(DEAD_KINDS, weights=(4, 3, 3))[0]
    seats, hero, opener, folders = _dead_deal(rng, game, setup["show"], kind == "outs" and game != "razz")
    mine = seats[hero]["down"] + [seats[hero]["up"]]
    if kind == "outs" and game != "razz" and max(Counter(c[1] for c in mine).values()) < 2:
        kind = "count"                                                      # no two suited cards to draw to: ask for a count instead
    q = {"type": TYPE, "v": VERSION, "drill": "dead", "drill_name": DRILLS["dead"], "game": game, "game_name": GAMES[game], "n": n, "kind": kind,
         "kind_name": KIND_NAMES[kind], "street": 3, "street_name": STREET_NAMES[3], "show": setup["show"], "hero_seat": hero + 1, "bring_in": opener + 1,
         "folds": [i + 1 for i in folders],
         "seats": [{"seat": s["seat"], "hero": i == hero, "up": s["up"], "down": s["down"] if i == hero else 2, "folds": i in folders} for i, s in enumerate(seats)]}
    seen = mine + [s["up"] for s in seats]
    ranks_seen = Counter(c[0] for c in seen)
    if kind == "count":
        pool = sorted(ranks_seen) if rng.random() < 0.75 else list(RANKS)
        rank = rng.choice(pool)
        q["rank"] = rank
        q["options"] = [0, 1, 2, 3, 4]
        q["prompt"] = (f"How many {_plural(rank)} are gone? Count your own three cards and every upcard that was dealt, "
                       f"including the cards of the players who folded.")
    elif kind == "live":
        live = [r for r in RANKS if ranks_seen[r] == 0]
        used = [r for r in RANKS if ranks_seen[r] > 0]
        options = [rng.choice(live)] + rng.sample(used, 3)
        rng.shuffle(options)
        q["options"] = options
        q["prompt"] = ("Which of these ranks is completely live: none of its four cards has been seen, in your hand or in any upcard, "
                       "folded players' cards included?")
    elif game == "razz":
        held = {c[0] for c in mine}
        targets = [r for r in LOW_RANKS if r not in held]
        q["targets"] = targets
        q["options"] = list(range(0, 8))
        q["prompt"] = (f"You are playing for an 8-low with {_list_cards(mine)}. Every ace to eight whose rank is not already in your hand is a new low card for you "
                       f"({', '.join(('10' if r == 'T' else r) for r in targets)}). How many of those cards do you see in the other players' upcards, "
                       f"folded players' included?")
    else:
        suit = Counter(c[1] for c in mine).most_common(1)[0][0]
        k = sum(1 for c in mine if c[1] == suit)
        q["suit"] = suit
        q["options"] = list(range(0, 8))
        q["prompt"] = (f"You are playing for a flush with {_list_cards(mine)}, {k} of them {SUIT_NAMES[suit]}. There are {13 - k} more {SUIT_NAMES[suit]} you could "
                       f"draw. How many of those do you see in the other players' upcards, folded players' included?")
    q["qkey"] = _qkey({"d": "dead", "g": game, "s": [[s["seat"], s["up"], s["down"] if s["hero"] else 0] for s in q["seats"]], "k": kind,
                       "r": q.get("rank"), "o": q["options"], "f": q["folds"]})
    return q


def hero_down(q):
    return next(s for s in q["seats"] if s["hero"])["down"]


def _dead_truth(q):
    own, ups, others = _seen_by(q)
    kind = q["kind"]
    seen = list(hero_down(q)) + ups                                          # your two hidden cards and all eight upcards (yours included once)
    if kind == "count":
        rank = q["rank"]
        marked = [c for c in seen if c[0] == rank]
        n = len(marked)
        return {"answer": n, "marked": marked,
                "lines": [f"{n} of the four {_plural(rank)} {'is' if n == 1 else 'are'} gone: " + (_list_cards(marked) if marked else "none seen") + ".",
                          "That counts your own three cards and all eight upcards, the folded players' too."]}
    if kind == "live":
        counts = Counter(c[0] for c in seen)
        live = [r for r in q["options"] if counts[r] == 0]
        marked = [c for c in seen if c[0] in q["options"]]
        lines = [f"{_plural(live[0]).capitalize()} {'is' if len(live) == 1 else 'are'} completely live: none of the four has been seen."]
        for r in q["options"]:
            if counts[r]:
                lines.append(f"{counts[r]} of the {_plural(r)} {'is' if counts[r] == 1 else 'are'} gone: " + _list_cards([c for c in seen if c[0] == r]) + ".")
        return {"answer": live[0], "marked": marked, "lines": lines}
    if "targets" in q:
        marked = [c for c in others if c[0] in q["targets"]]
        word = "cards" if len(marked) != 1 else "card"
        return {"answer": len(marked), "marked": marked,
                "lines": [f"{len(marked)} {word} for an 8-low already showing in the other upcards: " + (_list_cards(marked) if marked else "none") + "."]}
    marked = [c for c in others if c[1] == q["suit"]]
    return {"answer": len(marked), "marked": marked,
            "lines": [f"{len(marked)} {SUIT_NAMES[q['suit']]} already showing in the other upcards: " + (_list_cards(marked) if marked else "none") + "."]}


# --------------------------------------------------------------------------- drill 2: who is ahead on board
def _tied_door(ups):
    ranks = [u[0][0] for u in ups]
    return len(set(ranks)) < len(ranks)


def _paired_board(ups):
    return any(len({c[0] for c in u}) < len(u) for u in ups)


def _clone_top(game, kind, ups, downs, rng):
    """Boards where a second seat shows the same ranks as the seat the game would open with (other suits), when the free cards allow it, so that the
    tie rules (suit for the bring-in, seat order for equal boards) are asked now and then."""
    used = {c for u in ups for c in u} | {c for d in downs for c in d}
    if kind == "bring":
        key = lambda i: (mixed.rank_key(game == "razz")(ups[i][0][0]), SUITS.index(ups[i][0][1]))
        top = max(range(len(ups)), key=key) if game == "razz" else min(range(len(ups)), key=key)
    else:
        top = board_order(game, ups)[0][0]
    other = rng.choice([i for i in range(len(ups)) if i != top])
    new, taken = [], set(used) - set(ups[other])
    for card in ups[top][:1] if kind == "bring" else ups[top]:
        free = [card[0] + sx for sx in SUITS if card[0] + sx not in taken and card[0] + sx != card]
        if not free:
            return ups
        pick = rng.choice(free)
        taken.add(pick)
        new.append(pick)
    out = [list(u) for u in ups]
    out[other] = new + out[other][len(new):]
    return out


def _board_question(setup, seed, n):
    game = setup["game"]
    rng = rng_for(seed, n, "board")
    kind = rng.choices(BOARD_KINDS, weights=(4, 4, 3))[0]
    street = 3 if kind == "bring" else rng.choice((4, 5, 6))
    players = rng.choice((2, 3, 4))
    held = 2 + (street - 2)
    want = rng.random() < 0.45                                             # now and then a tie or a pair showing, so the tie rules get asked
    tie = kind != "best" and players > 1 and rng.random() < 0.3             # and now and then two boards that rank exactly alike at the top
    cards, ups, downs = None, None, None
    for _ in range(60):
        cards = rng.sample(DECK, players * held)
        downs = [cards[i * held:i * held + 2] for i in range(players)]
        ups = [cards[i * held + 2:(i + 1) * held] for i in range(players)]
        if kind == "bring":
            ok = _tied_door(ups) if want else True
        else:
            ok = _paired_board(ups) if want else True
            if ok and kind == "best" and len(board_order(game, ups)[0]) != 1:
                ok = False                                                 # "the best board" needs one board that is best
        if ok and tie:
            ups = _clone_top(game, kind, ups, downs, rng)
        if ok:
            break
    else:
        cards = None
    if cards is None or (kind == "best" and len(board_order(game, ups)[0]) != 1):
        kind, want = "first", False
    seats = [{"seat": i + 1, "up": ups[i], "down": 2} for i in range(players)]
    rule = ("Razz: the lowest board is best, aces are low, straights and flushes do not count and a pair showing counts against a board."
            if game == "razz" else "The highest hand showing is best: a pair beats high cards, two pair beats a pair, and so on.")
    if kind == "bring":
        who = "the highest" if game == "razz" else "the lowest"
        prompt = f"{GAMES[game]}, 3rd street: who brings it in? The bring-in goes to the player showing {who} door card."
    elif kind == "first":
        prompt = f"{GAMES[game]}, {STREET_NAMES[street]}: who acts first?"
    else:
        prompt = (f"{GAMES[game]}, {STREET_NAMES[street]}: whose board is the best " + ("Razz board right now (the lowest showing)?" if game == "razz"
                  else "board right now (the highest hand showing)?"))
    q = {"type": TYPE, "v": VERSION, "drill": "board", "drill_name": DRILLS["board"], "game": game, "game_name": GAMES[game], "n": n, "kind": kind,
         "kind_name": KIND_NAMES[kind], "street": street, "street_name": STREET_NAMES[street], "seats": seats, "options": [s["seat"] for s in seats],
         "rule": rule, "prompt": prompt}
    q["qkey"] = _qkey({"d": "board", "g": game, "k": kind, "u": ups})
    return q


def _board_truth(q):
    game, kind, street = q["game"], q["kind"], q["street"]
    ups = [s["up"] for s in q["seats"]]
    used = {c for u in ups for c in u}
    fill = _filler(used, 2 * len(ups))
    per = [fill[2 * i:2 * i + 2] + ups[i] for i in range(len(ups))]
    opener = engine_opener(game, per, street)
    order = board_order(game, ups)
    seat = opener + 1
    lines = []
    if kind == "bring":
        door = [(i + 1, u[0]) for i, u in enumerate(ups)]
        door.sort(key=lambda p: (mixed.rank_key(game == "razz")(p[1][0]), "cdhs".index(p[1][1])), reverse=(game == "razz"))
        word = "highest" if game == "razz" else "lowest"
        lines.append(f"Seat {seat} brings it in with the {word} door card, {_list_cards([ups[opener][0]])}.")
        lines.append("Door cards, " + ("highest" if game == "razz" else "lowest") + " first: " + ", ".join(f"seat {s} {_list_cards([c])}" for s, c in door) + ".")
        best = door[0][1][0]
        if sum(1 for _, c in door if c[0] == best) > 1:
            lines.append("Two door cards share that rank, so the suit decides: clubs rank lowest, then diamonds, hearts and spades. "
                         + ("In Razz the higher suit brings it in." if game == "razz" else "In Stud the lower suit brings it in."))
    else:
        words = "lowest" if game == "razz" else "highest"
        lines.append(f"Seat {seat} " + ("has the best board" if kind == "best" else "acts first") + f": the {words} showing, {board_text(game, ups[opener])}.")
        ranked = []
        for group in order:
            ranked.append(" = ".join(f"seat {i + 1}" for i in group) + ": " + board_text(game, ups[group[0]]))
        lines.append("Boards, best to worst: " + "; ".join(ranked) + ".")
        if len(order[0]) > 1:
            lines.append("Two boards are exactly equal, so the player closest to the dealer's left acts first.")
        if game == "stud8":
            lines.append("In Stud Hi-Lo the highest hand showing opens the betting, as in Seven-Card Stud.")
    marked = list(ups[opener]) if kind != "bring" else [ups[opener][0]]
    return {"answer": seat, "marked": marked, "lines": lines}


# --------------------------------------------------------------------------- drill 3: share estimate (Razz)
def _share_question(setup, seed, n):
    rng = rng_for(seed, n, "share")
    street = rng.choice((3, 4)) if setup["street"] == "mixed" else int(setup["street"])
    last = None
    for attempt in range(TRIES):
        r = rng_for(seed, n, f"share-try{attempt}")
        ups_each = street - 2
        dead_n = r.randint(3, 6)
        cards = r.sample(DECK, 2 + ups_each + ups_each + dead_n)
        hero_down, hero_up = cards[:2], cards[2:2 + ups_each]
        opp_up = cards[2 + ups_each:2 + 2 * ups_each]
        dead = cards[2 + 2 * ups_each:]
        q = {"type": TYPE, "v": VERSION, "drill": "share", "drill_name": DRILLS["share"], "game": "razz", "game_name": "Razz", "n": n, "kind": "share",
             "kind_name": KIND_NAMES["share"], "street": street, "street_name": STREET_NAMES[street],
             "hero": {"down": hero_down, "up": hero_up}, "opponent": {"up": opp_up, "down": 2}, "dead": dead}
        q["prompt"] = (f"Razz, {STREET_NAMES[street]}: heads up against the player showing {_list_cards(opp_up)}, with {len(dead)} dead upcards. "
                       f"What is your share of the pot if all the cards are dealt out and nobody folds?")
        q["qkey"] = _qkey({"d": "share", "h": hero_down + hero_up, "o": opp_up, "x": dead})
        last = q
        pct = _share_truth(q)["pct"]
        if TRIVIAL[0] <= pct <= TRIVIAL[1]:
            break
    return last


_CACHE = OrderedDict()


def _share_truth(q):
    key = q["qkey"]
    if key in _CACHE:
        _CACHE.move_to_end(key)
        return _CACHE[key]
    variant = variants.VARIANTS["razz"]
    hole = _cards(q["hero"]["down"] + q["hero"]["up"])
    opp = [_cards(q["opponent"]["up"])]
    dead = _cards(q["dead"])
    rng = random.Random(f"phl-studdrill-share|{VERSION}|{key}")
    share = fastshare.stud_share(variant, fastshare.stud_kinds(variant), hole, opp, dead, rng, SAMPLES)
    pct = share * 100
    se = round((max(share * (1 - share), 0.0) / SAMPLES) ** 0.5 * 100, 2)
    shown = round(pct, 1)
    basis = {"source": "fastshare", "method": "sampled", "exact": False, "samples": SAMPLES, "se_points": se,
             "note": (f"Sampled, not exact: {SAMPLES:,} random deals through the site's Razz evaluation, standard error about {se:.1f} percentage points. "
                      "The opponent's hole cards and every card still to come are drawn from the cards nobody has seen.")}
    why = [f"Your hand now: {_razz_now(hole)}. The opponent shows {_list_cards(q['opponent']['up'])}. {len(q['dead'])} dead upcards are out of the deck."]
    out = {"pct": shown, "basis": basis, "why": why}
    _CACHE[key] = out
    while len(_CACHE) > MAX_CACHE:
        _CACHE.popitem(last=False)
    return out


def _razz_now(hole):
    texts = [repr(c) for c in hole]
    low = sorted({c[0] for c in texts if mixed.ACE_LOW.index(c[0]) <= 7}, key=mixed.ACE_LOW.index)
    return f"{len(low)} low card{'s' if len(low) != 1 else ''} of different ranks, eight or lower ({'-'.join(low)})" if low else "no card of eight or lower"


# --------------------------------------------------------------------------- questions and truth
def make_question(setup, seed, n):
    """Question number `n` (from 1) of a run with this setup and seed: always the same cards. It never contains its own answer."""
    drill = setup["drill"]
    q = _dead_question(setup, seed, n) if drill == "dead" else _board_question(setup, seed, n) if drill == "board" else _share_question(setup, seed, n)
    return q


def truth_of(q):
    """The answer of a question and the counted lines that explain it: {answer, lines, marked} (exact drills) or {pct, basis, why} (the share drill)."""
    if q["drill"] == "share":
        return _share_truth(q)
    return _dead_truth(q) if q["drill"] == "dead" else _board_truth(q)


def normalize_answer(q, raw):
    """The answer a person gave, checked against the question's own options."""
    if q["drill"] == "share":
        if type(raw) is not int or type(raw) is bool or not 0 <= raw <= 100:
            raise ValueError("Give a whole number from 0 to 100")
        return raw
    if q["kind"] == "live":
        if type(raw) is not str or raw not in q["options"]:
            raise ValueError("Pick one of the ranks shown")
        return raw
    if type(raw) is not int or type(raw) is bool or raw not in q["options"]:
        raise ValueError("Pick one of the answers shown")
    return raw


def answer_text(q, value):
    if q["kind"] == "live":
        return _plural(value)
    if q["drill"] == "board":
        return f"seat {value}"
    return str(value)


# --------------------------------------------------------------------------- scoring
def score_exact(rows):
    """The score of an exact-drill run as a pure function of stored rows [{n, kind, right}]: how many were right, by kind of question."""
    n = len(rows)
    right = sum(1 for r in rows if r["right"])
    by = {}
    for r in rows:
        by.setdefault(r["kind"], []).append(r["right"])
    return {"n": n, "right": right, "share": round(right / n, 4) if n else None,
            "by_kind": [{"kind": k, "name": KIND_NAMES[k], "n": len(v), "right": sum(v)} for k, v in by.items()]}


def score_share(rows):
    """The score of a share-estimate run from rows [{n, street, guess, true}]: mean absolute error in points, the signed mean (guess minus true), and the
    share within 5 and within 10 points. Never marked right or wrong."""
    errors = [error_of(r["guess"], r["true"]) for r in rows]
    n = len(rows)
    out = {"n": n, "mean_abs": _mean([abs(e) for e in errors]), "signed_mean": _mean(errors), "within5": sum(1 for e in errors if abs(e) <= 5),
           "within10": sum(1 for e in errors if abs(e) <= 10)}
    out["within5_share"] = round(out["within5"] / n, 4) if n else None
    out["within10_share"] = round(out["within10"] / n, 4) if n else None
    out["lean"] = lean_sentence(out["signed_mean"] if n else 0.0, n)
    by = {}
    for r, e in zip(rows, errors):
        by.setdefault(r["street"], []).append(e)
    out["by_street"] = [{"street": s, "name": STREET_NAMES[s], "n": len(by[s]), "mean_abs": _mean([abs(e) for e in by[s]]), "signed_mean": _mean(by[s]),
                         "within5": sum(1 for e in by[s] if abs(e) <= 5)} for s in (3, 4) if s in by]
    order = sorted(zip(rows, errors), key=lambda p: (-abs(p[1]), p[0]["n"]))
    out["worst"] = [{"n": r["n"], "street": r["street"], "guess": r["guess"], "true": r["true"], "error": e} for r, e in order[:3]]
    return out


# --------------------------------------------------------------------------- the service
def _check_run_id(value):
    if type(value) is not str or not RUN_ID.fullmatch(value):
        raise ValueError("That is not a drill run")
    return value


class StudTrainerService:
    """Runs and their answers, kept in the drill tables of played.db (`drill_runs`, `drill_answers`)."""

    def __init__(self, history):
        self.history = history

    # ---- storage
    def _need(self):
        if self.history is None:
            raise ValueError("The trainer keeps its results in the played-hand database, which needs PokerKit")

    def _connect(self, create=True):
        return self.history.connect(create=create)

    def _run(self, ident, conn=None):
        _check_run_id(ident)
        own = conn is None
        conn = conn or (self._connect(create=False) if self.history is not None else None)
        try:
            row = conn.execute("SELECT * FROM drill_runs WHERE id = ? AND kind = ?", (ident, KIND)).fetchone() if conn else None
        finally:
            if own and conn:
                conn.close()
        if row is None:
            raise ValueError("That drill run does not exist")
        return {"id": row["id"], "created": row["created"], "finished": row["finished"], "seed": row["seed"], "planned": row["planned"],
                "setup": json.loads(row["setup_json"]), "version": row["version"]}

    @staticmethod
    def _answers(conn, ident):
        return [dict(r) for r in conn.execute("SELECT * FROM drill_answers WHERE run_id = ? ORDER BY n", (ident,))]

    def _view(self, run, answers):
        return {"id": run["id"], "created": run["created"], "finished": run["finished"], "seed": run["seed"], "planned": run["planned"], "answered": len(answers),
                "active": run["finished"] is None, "setup": run["setup"], "drill": run["setup"]["drill"], "drill_name": DRILLS[run["setup"]["drill"]],
                "kind": KIND, "label": LABEL}

    @staticmethod
    def _progress(drill, answers, planned):
        details = [json.loads(a["detail_json"]) for a in answers]
        if drill == "share":
            errs = [d["error"] for d in details]
            return {"answered": len(answers), "planned": planned, "scored": len(errs), "mean_abs": _mean([abs(e) for e in errs]), "signed_mean": _mean(errs)}
        return {"answered": len(answers), "planned": planned, "right_so_far": sum(1 for d in details if d["right"])}

    # ---- routes
    def setup(self, data=None):
        return {"drills": [{"key": k, "name": v, "note": DRILL_NOTES[k]} for k, v in DRILLS.items()],
                "games": [{"key": k, "name": v} for k, v in GAMES.items()], "counts": list(COUNTS), "show": list(SHOW),
                "streets": [{"key": "mixed", "name": "3rd and 4th street"}, {"key": "3", "name": "3rd street"}, {"key": "4", "name": "4th street"}],
                "definition": EQUITY_SENTENCE, "close": CLOSE, "samples": SAMPLES, "not_offered": NOT_OFFERED}

    def _seed(self, data):
        seed = data.get("seed")
        if seed in (None, ""):
            return str(secrets.randbelow(900000) + 100000)
        if type(seed) is int and not isinstance(seed, bool) and 0 <= seed < 10 ** 12:
            return str(seed)
        if type(seed) is not str or not SEED.fullmatch(seed.strip()):
            raise ValueError("The seed can be letters, digits, dots, dashes and underscores, up to 40 characters")
        return seed.strip()

    def start(self, data):
        self._need()
        planned = data.get("count", 10)
        if type(planned) is bool or planned not in COUNTS:
            raise ValueError("count must be one of: " + ", ".join(str(c) for c in COUNTS))
        setup = normalize_setup(data.get("setup"))
        seed = self._seed(data)
        ident = self.history.new_session_id()
        run = {"id": ident, "created": self.history._stamp(), "finished": None, "seed": seed, "planned": planned, "setup": setup}
        first = make_question(setup, seed, 1)
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute("INSERT INTO drill_runs (id, created, finished, kind, seed, planned, timer_seconds, setup_json, version, repeat_of)"
                             " VALUES (?,?,?,?,?,?,?,?,?,?)", (ident, run["created"], None, KIND, seed, planned, setup["show"], canonical(setup), VERSION, None))
            finally:
                conn.close()
        return {"run": self._view(run, []), "question": first, "definition": EQUITY_SENTENCE}

    def question(self, data):
        self._need()
        run = self._run(data.get("run"))
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run["id"])
        finally:
            conn.close()
        if run["finished"] is not None:
            raise ValueError("This run is finished")
        n = len(answers) + 1
        if run["planned"] and n > run["planned"]:
            self._finish(run["id"])
            return {"run": self._view({**run, "finished": "now"}, answers), "done": True}
        return {"run": self._view(run, answers), "question": make_question(run["setup"], run["seed"], n),
                "progress": self._progress(run["setup"]["drill"], answers, run["planned"])}

    def answer(self, data):
        self._need()
        run = self._run(data.get("run"))
        if run["finished"] is not None:
            raise ValueError("This run is finished")
        conn = self._connect(create=False)
        try:
            answers = self._answers(conn, run["id"])
        finally:
            conn.close()
        n = data.get("n")
        if type(n) is not int or n != len(answers) + 1:
            raise ValueError(f"The next question is number {len(answers) + 1}" if type(n) is int and n > len(answers) else "That question was already answered")
        if run["planned"] and n > run["planned"]:
            raise ValueError("This run has no more questions")
        q = make_question(run["setup"], run["seed"], n)           # recomputed here, never taken from the page
        share = q["drill"] == "share"
        given = normalize_answer(q, data.get("guess") if share else data.get("answer"))
        millis = data.get("millis")
        if millis is not None and (type(millis) is not int or not 0 <= millis <= 36_000_000):
            raise ValueError("millis must be a whole number of milliseconds")
        t = truth_of(q)
        if share:
            error = error_of(given, t["pct"])
            close = abs(error) <= CLOSE
            grade = "close" if close else "counted"
            detail = {"drill": "share", "kind": "share", "street": q["street"], "guess": given, "true": t["pct"], "error": error, "basis": t["basis"], "why": t["why"]}
            label = "fastshare: sampled"
        else:
            right = given == t["answer"]
            grade = "right" if right else "not_right"
            close = None
            detail = {"drill": q["drill"], "kind": q["kind"], "street": q["street"], "answer": given, "answer_is": t["answer"], "right": right, "lines": t["lines"]}
            label = "counted from the deal" if q["drill"] == "dead" else "PokerKit game rules"
        now = self.history._stamp()
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    if conn.execute("SELECT 1 FROM drill_answers WHERE run_id = ? AND n = ?", (run["id"], n)).fetchone():
                        raise ValueError("That question was already answered")
                    conn.execute("INSERT INTO drill_answers (run_id, n, answered, type, qkey, question_json, answer, millis, grade, freq,"
                                 " ev_given_up_bb, key_id, key_version, key_label, detail_json, graded) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (run["id"], n, now, TYPE, q["qkey"], canonical(q), str(given), millis, grade, None, None, q["drill"], KEY_VERSION, label,
                                  canonical(detail), now))
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        answers.append({"detail_json": canonical(detail)})
        done = bool(run["planned"]) and n >= run["planned"]
        if done:
            self._finish(run["id"])
        out = {"n": n, "drill": q["drill"], "kind": q["kind"], "question": q, "done": done, "progress": self._progress(q["drill"], answers, run["planned"])}
        if share:
            out.update(guess=given, true=t["pct"], error=error, abs_error=abs(error), close=close, basis=t["basis"], why=t["why"], definition=EQUITY_SENTENCE)
            head = f"Your share was {t['pct']:.1f}%. You guessed {given}%"
            head += ": on the number." if error == 0 else f": {abs(error):.1f} points {'high' if error > 0 else 'low'}." + (" Close: within 5 points." if close else "")
            out["lines"] = [head, *t["why"]]
        else:
            out.update(answer=given, answer_is=t["answer"], answer_text=answer_text(q, t["answer"]), right=right, marked=t["marked"],
                       lines=[("Right. " if right else f"Not right: you answered {answer_text(q, given)}. ") + t["lines"][0], *t["lines"][1:]])
        return out

    def _finish(self, ident):
        with self.history.lock:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                n = conn.execute("SELECT COUNT(*) FROM drill_answers WHERE run_id = ?", (ident,)).fetchone()[0]
                if n:
                    conn.execute("UPDATE drill_runs SET finished = COALESCE(finished, ?) WHERE id = ?", (self.history._stamp(), ident))
                else:
                    conn.execute("DELETE FROM drill_runs WHERE id = ?", (ident,))       # a run nobody answered leaves nothing behind
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def finish(self, data):
        self._need()
        run = self._run(data.get("run"))
        self._finish(run["id"])
        try:
            return self.results({"run": run["id"]})
        except ValueError:
            return {"run": None, "empty": True}

    @staticmethod
    def _rows(conn, ident):
        out = []
        for r in conn.execute("SELECT n, question_json, detail_json FROM drill_answers WHERE run_id = ? AND type = ? ORDER BY n", (ident, TYPE)):
            q, d = json.loads(r["question_json"]), json.loads(r["detail_json"])
            out.append({"n": r["n"], "street": q["street"], "kind": q["kind"], "q": q, "d": d})
        return out

    @staticmethod
    def _score(drill, rows):
        if drill == "share":
            return score_share([{"n": r["n"], "street": r["street"], "guess": r["d"]["guess"], "true": r["d"]["true"]} for r in rows])
        return score_exact([{"n": r["n"], "kind": r["kind"], "right": r["d"]["right"]} for r in rows])

    def results(self, data):
        run = self._run(data.get("run"))
        conn = self._connect(create=False)
        try:
            rows = self._rows(conn, run["id"])
            answers = self._answers(conn, run["id"])
        finally:
            conn.close()
        if not rows:
            raise ValueError("Nothing was answered in this run")
        drill = run["setup"]["drill"]
        questions = []
        for r in rows:
            q, d = r["q"], r["d"]
            item = {"n": r["n"], "kind": q["kind"], "kind_name": q["kind_name"], "street": q["street"], "street_name": q["street_name"], "game": q["game"]}
            if drill == "share":
                item.update(cards=q["hero"]["down"] + q["hero"]["up"], guess=d["guess"], true=d["true"], error=d["error"], close=abs(d["error"]) <= CLOSE, basis=d["basis"])
            else:
                item.update(prompt=q["prompt"], answer=d["answer"], answer_is=d["answer_is"], right=d["right"],
                            answer_text=answer_text(q, d["answer"]), answer_is_text=answer_text(q, d["answer_is"]))
            questions.append(item)
        return {"run": self._view(run, answers), "drill": drill, "score": self._score(drill, rows), "questions": questions, "definition": EQUITY_SENTENCE, "close": CLOSE}

    def runs(self, data=None):
        if self.history is None:
            return {"runs": []}
        conn = self._connect(create=False)
        if conn is None:
            return {"runs": []}
        try:
            out = []
            for r in conn.execute("SELECT * FROM drill_runs WHERE kind = ? ORDER BY created DESC, id DESC LIMIT 30", (KIND,)).fetchall():
                run = {"id": r["id"], "created": r["created"], "finished": r["finished"], "seed": r["seed"], "planned": r["planned"], "setup": json.loads(r["setup_json"])}
                rows = self._rows(conn, run["id"])
                view = self._view(run, rows)
                sc = self._score(run["setup"]["drill"], rows)
                view.update({"mean_abs": sc["mean_abs"], "signed_mean": sc["signed_mean"]} if run["setup"]["drill"] == "share" else {"right": sc["right"]})
                out.append(view)
        finally:
            conn.close()
        return {"runs": out}

    def summary(self, data=None):
        """The HUD tile: for each drill, the questions answered over the last HUD_WINDOW (right of them for the exact drills; mean error and lean for the
        share estimate), and the sample-size warning under HUD_WARN questions."""
        if self.history is None:
            return {"tile": {"show": False}}
        conn = self._connect(create=False)
        if conn is None:
            return {"tile": {"show": False}}
        try:
            runs = conn.execute("SELECT COUNT(DISTINCT run_id) FROM drill_answers WHERE type = ?", (TYPE,)).fetchone()[0]
            per = {}
            for key in DRILLS:
                per[key] = [json.loads(r["detail_json"]) for r in conn.execute(
                    "SELECT detail_json FROM drill_answers WHERE type = ? AND key_id = ? ORDER BY answered DESC, rowid DESC LIMIT ?", (TYPE, key, HUD_WINDOW))]
                per[key + "_all"] = conn.execute("SELECT COUNT(*) FROM drill_answers WHERE type = ? AND key_id = ?", (TYPE, key)).fetchone()[0]
        finally:
            conn.close()
        drills = []
        for key, name in DRILLS.items():
            ds = per[key]
            n = len(ds)
            item = {"key": key, "name": name, "n": n, "total": per[key + "_all"], "warning": None}
            if key == "share":
                errs = [d["error"] for d in ds]
                item.update(mean_abs=_mean([abs(e) for e in errs]), signed_mean=_mean(errs), within5=sum(1 for e in errs if abs(e) <= CLOSE),
                            lean=lean_sentence(_mean(errs) if n else 0.0, n))
            else:
                item.update(right=sum(1 for d in ds if d["right"]))
            if 0 < n < HUD_WARN:
                item["warning"] = f"Only {n} {name.lower()} question{'s' if n != 1 else ''} so far: too few to say much. {HUD_WARN} or more is a start."
            drills.append(item)
        tile = {"show": any(d["n"] for d in drills), "runs": runs, "window": HUD_WINDOW, "drills": drills, "definition": EQUITY_SENTENCE,
                "warning": next((d["warning"] for d in drills if d["warning"]), None)}
        return {"tile": tile}

    def handle(self, route, data):
        name = route.rsplit("/", 1)[-1]
        table = {"setup": self.setup, "start": self.start, "question": self.question, "answer": self.answer, "finish": self.finish, "results": self.results,
                 "runs": self.runs, "summary": self.summary}
        if name not in table:
            raise ValueError("Unknown operation")
        if type(data) is not dict:
            raise ValueError("The request must be an object")
        return table[name](data)
