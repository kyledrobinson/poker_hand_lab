"""Win rate (docs/WINRATE_SPEC.md, Part B): the person's results by stack depth, position and table size, a four-line graph and the hands behind every figure.

Everything shown is a count or a sum taken from the stored hand records (`hand_facts`, one row per counted hand), or a number labelled as coming from the site's own equity
calculator (the all-in adjustment). Nothing here says how anyone should play or calls a result good or bad: a figure is a definition applied to the recorded hands.

* `hand_facts` (played.db migrations 22 and 24) is written when a hand is stored (`fill_quietly`, called from the recorders) and back-filled for older hands by a job. A report is one SQL
  aggregation over its indexed columns, so a hundred thousand hands are answered in well under a second.
* A report is cached against a change counter made of row counts and the largest row ids of the tables it reads. It never reads a file's modification time: the write-ahead log's
  changes on every connection close, which would stop a cache from ever being hit.
* The all-in adjustment (`ev_state`): where every player still in is all in before the river and every hole card in the pot is known, the hero's share of the pot on the cards
  alone (the site's calculator, `cardsup.equity_block`) times the pot after fees, minus what the hero put in; any other hand keeps its actual result. It is worked out by a job
  and kept per hand. Private to the account: nothing here is read by the feed, the site's totals or any admin page.
"""
import json
import math
import secrets
import threading
import time
from collections import OrderedDict

from . import beats
from . import hands as hands_module
from . import handstrength
from . import lines as lines_module
from . import omahagroups
from . import played as played_module
from .hands import HandError, replay

FACTS_VERSION = 4                             # 2: hand class, first-in chances and the strength groups (migration 24), and side pots in the all-in adjustment; 3: the pre-flop and flop lines (migration 25); 4: Omaha groups, strength and low flags (migration 27)
BUCKET_EDGES = (0, 10, 20, 40, 80, 120, 200)
BUCKET_LABELS = ("0-10", "10-20", "20-40", "40-80", "80-120", "120-200", "200+")
THIN_CELL = 200                               # under this many hands a row carries the small-sample flag
NO_RATE_BELOW = 50                            # under this many hands a row shows no bb per 100 hands
RANGE_MIN = 1000                              # hands needed before the range of the true win rate is shown
GRAPH_POINTS = 2000
LIST_PAGE = 50
LIST_MAX = 200
CACHE_KEEP = 24
AGGRESSIVE = played_module.AGGRESSIVE
POSITION_ORDER = ("UTG", "UTG1", "UTG2", "MP", "HJ", "CO", "BTN", "SB/BTN", "SB", "BB")      # the same order and gates as the page it sits beside
MIN_CELL = 5                                  # a hand class with fewer hands than this shows its count only
STRENGTH_STREETS = ("flop", "turn", "river", "showdown")
PF_ACTIONS = ("open", "limp", "call", "3bet", "4bet", "fold", "check", "none")
PF_LABELS = {"open": "Opened with a raise", "limp": "Limped", "call": "Called a raise", "3bet": "Raised over one raise (3-bet)", "4bet": "Raised over two or more raises (4-bet or more)",
             "fold": "Folded", "check": "Checked the big blind", "none": "No pre-flop decision"}
STAMP = "%Y-%m-%dT%H:%M:%SZ"

DEFINITIONS = [
    ("Hands", "Hands you were dealt in that count: finished hands with a known seat of yours, played here or imported, in a game with a flop. Hands played with the cards up (study), "
              "hands whose chips did not add up (flagged when imported) and games without a flop are left out."),
    ("Won", "The sum of your results in the hands, in chips and in big blinds (each hand's result divided by that hand's own big blind). Chips of different stakes or units are not like for like."),
    ("bb per 100 hands", "Won in big blinds times 100, divided by hands. Shown from 50 hands in a row; a row under 200 hands is marked as a small sample."),
    ("VPIP, PFR, 3-bet", "The site's own definitions (as on the Players page): VPIP is the share of hands with a pre-flop decision where your first action put chips in on purpose; PFR where you "
                         "bet, raised or went all in; 3-bet where you faced exactly one raise and raised again."),
    ("Went to showdown", "Hands where your own hand was shown down at the end, as a share of all hands. Won at showdown is the sum of your results in those hands; won without showdown is "
                         "the sum in all the others, so the two add up to Won."),
    ("Stack depth", "Your stack at the start of the hand, before blinds and antes, in big blinds. A bucket includes its lower edge: 10 big blinds is in 10-20, not 0-10. The effective stack "
                    "kept with each hand is the lower of your stack and the largest other stack dealt in."),
    ("In position", "After the flop you act last among the players who saw it (the button side); out of position means someone who saw the flop acts after you."),
    ("All-in adjusted", "Where every player still in is all in before the river and every hole card in the pot is known, your result is replaced by your share of the pot on the cards "
                        "alone (this site's calculator, with the board as it was when the last chips went in) times the pot after fees, minus what you put in. A hand with side pots is worked out "
                        "pot by pot: the main pot among everyone still in, each side pot among the players who put enough in to be in it (the other hands are dead cards), the fees shared "
                        "between the pots in proportion to their size. Any other hand keeps its actual result. Hands the calculator cannot do (a hand not fully shown, a run-twice hand, a game it does not cover) "
                        "are counted as not adjusted."),
    ("Spread and range", "Standard deviation per 100 hands is ten times the standard deviation of one hand's result in big blinds. The range is the win rate plus or minus 1.96 standard "
                         "errors, an approximate 95 percent range for the true win rate. It is shown from 1,000 hands."),
]
TOURNAMENT_NOTES = [
    "A win rate in big blinds from tournament chips is not money.",
    "Short stacks usually show a lower bb per 100 hands than deep stacks, because their hands end sooner and the blinds are a larger part of the stack.",
    "Bounty events add prizes that chips do not show, so chip results from them are not the whole result.",
    "This page reports chips and big blinds only. For money, see the Tournament results log.",
]
UNITS_NOTE = ("Chips are in each hand's own unit (cents for cash hands imported in money, chips otherwise), so chip totals from different stakes are not like for like; "
              "big blinds are.")


class WinrateError(HandError):
    pass


def bucket_of(stack_bb):
    """The index of the stack-depth bucket: the lower edge is included."""
    for i in range(len(BUCKET_EDGES) - 1, -1, -1):
        if stack_bb >= BUCKET_EDGES[i]:
            return i
    return 0


# ---------- one hand's figures ----------
def _rows(outcome, hero):
    keys = ("idx", "street", "seat", "is_hero", "action", "amount", "to_call", "pot_before", "stack")
    return [dict(zip(keys, r)) for r in played_module._action_rows(outcome, hero)]


def preflop_action(rows, seat):
    """open, limp, call, 3bet, 4bet, fold, check or none: the person's first pre-flop action, and how many raises came before it."""
    raises = 0
    for a in rows:
        if a["street"] != "Preflop":
            break
        if a["seat"] == seat:
            kind = a["action"]
            if kind == "fold":
                return "fold"
            if kind == "check":
                return "check"
            if kind == "call":
                return "limp" if raises == 0 else "call"
            return "open" if raises == 0 else "3bet" if raises == 1 else "4bet"
        if a["action"] in AGGRESSIVE:
            raises += 1
    return "none"


def in_position(rows, seat, count):
    """1 when the person acts last after the flop among the players who saw it, 0 when not, None when fewer than two saw it."""
    folded = {a["seat"] for a in rows if a["street"] == "Preflop" and a["action"] == "fold"}
    live = [s for s in range(count) if s not in folded]
    if seat in folded or len(live) < 2:
        return None
    if count == 2:
        return int(seat == 0)                  # heads-up the small blind is the button: it acts last after the flop
    return int(seat == max(live))              # the record lists the seats from the small blind round to the button


def _all_in_input(row, record, outcome, rows, seat, rake, tags):
    """(state, input) for the all-in adjustment of one hand: ('actual', None) when there is no such all-in, ('not_adjusted', None) when there is one the calculator cannot do,
    ('pending', {...}) when it can."""
    frames = outcome["frames"]
    last = frames[-2] if len(frames) > 1 and frames[-1].get("result") else frames[-1]
    players = last["players"]
    live = [p["name"] for p in players if not p["folded"]]
    hero = record["players"][seat]["name"]
    if len(live) < 2 or hero not in live or not rows or rows[-1]["street"] == "River":
        return "actual", None
    variant = hands_module.VARIANTS.get(row["game"])
    if tags.get("ran_twice") or tags.get("partial") or variant is None or variant.family != "board" or getattr(variant, "discard_at", 0) \
            or getattr(variant, "draw_after_flop", False) or getattr(variant, "use_at_most", 0) or getattr(variant, "research", ""):
        return "not_adjusted", None
    cards = {p["name"]: p["cards"] for p in record["players"]}
    if any(len(cards[n]) != variant.hole_cards for n in live):
        return "not_adjusted", None
    start = {p["name"]: p["stack"] for p in record["players"]}
    raw = {p["name"]: start[p["name"]] - p["stack"] for p in players}
    top = sorted(raw.values(), reverse=True)
    refund = top[0] - top[1] if len(top) > 1 and top[0] > top[1] else 0
    mine = raw[hero] - (refund if raw[hero] == top[0] and refund else 0)
    if refund:
        biggest = next(n for n in raw if raw[n] == top[0])
        raw[biggest] -= refund                                    # the part of the biggest bet nobody called is given back, so it is in no pot
    pot = sum(raw.values())
    count = {"Preflop": 0, "Flop": 3, "Turn": 4}[rows[-1]["street"]]
    keys = {n: ("hero" if n == hero else f"p{i}") for i, n in enumerate(live)}        # no player's name is kept in the row (names can be deleted from the store)
    pots = split_pots({keys[n]: raw[n] for n in live}, [raw[n] for n in raw if n not in live], list(keys.values()))
    return "pending", {"live": {keys[n]: "".join(cards[n]) for n in live}, "board": "".join(record["board"])[:count * 2], "pot": pot - rake, "pots": pots, "rake": rake, "contrib": mine,
                       "game": row["game"], "hero": "hero", "big": row["big_blind"]}


def split_pots(live_in, folded_in, order):
    """The main pot and each side pot of a hand: [{amount, eligible}] from what each player still in put in (after the uncalled part is given back), `live_in`, and what the players who
    folded put in, `folded_in` (a list). A pot is the slice of everyone's chips between two of the levels the players still in reached; only those who reached its top level can win
    it. Chips of a player who folded above the highest level join the last pot. `order` fixes the order of the names in each pot."""
    levels = sorted({v for v in live_in.values() if v > 0})
    everyone = list(live_in.values()) + list(folded_in)
    pots, low = [], 0
    for level in levels:
        pots.append({"amount": sum(min(v, level) - min(v, low) for v in everyone), "eligible": [n for n in order if live_in.get(n, 0) >= level]})
        low = level
    if pots:
        pots[-1]["amount"] += sum(max(0, v - low) for v in folded_in)
    return pots


def open_facts(rows, seat):
    """(first-in chance, opened) from the recorded actions: the person's first pre-flop action came with every player before them folded (no call and no raise yet), and whether that
    action was a bet, raise or all in."""
    raises = calls = 0
    for a in rows:
        if a["street"] != "Preflop":
            break
        if a["seat"] == seat:
            chance = raises == 0 and calls == 0
            return int(chance), int(chance and a["action"] in AGGRESSIVE)
        if a["action"] in AGGRESSIVE:
            raises += 1
        elif a["action"] == "call":
            calls += 1
    return 0, 0


def holdem_variant(game):
    """True for the games the range grid and the strength groups are defined for: two hole cards, a five-card board, high hand only."""
    variant = hands_module.VARIANTS.get(game)
    return variant is not None and beats.kind_of(variant) == "holdem"


def omaha_variant(game):
    """True for the games played by the Omaha rule (exactly two hole cards and exactly three board cards, four to six hole cards, a five-card board): PLO, 5- and 6-card PLO, the hi-lo
    games (their high side), Courchevel and Courchevel hi-lo. Dramaha (a draw after the flop) is not one."""
    v = hands_module.VARIANTS.get(game)
    return (v is not None and v.family == "board" and not v.draw_after_flop and not v.discard_at and not v.use_at_most and v.board_cards == 5 and 4 <= v.hole_cards <= 6
            and any(h.__name__ == "OmahaHoldemHand" for h in v.hand_types))


def hilo_variant(game):
    """True for an Omaha game with an eight-or-better low half."""
    v = hands_module.VARIANTS.get(game)
    return omaha_variant(game) and any(h.__name__ == "OmahaEightOrBetterLowHand" for h in v.hand_types)


def family_of(game):
    """'holdem', 'omaha' or None: which of the two Pre-flop and Hand strength pages a game belongs to."""
    return "holdem" if holdem_variant(game) else "omaha" if omaha_variant(game) else None


FAMILY_NAMES = {"holdem": "Hold'em", "omaha": "Omaha"}


def games_of(family):
    return sorted(k for k in hands_module.VARIANTS if family_of(k) == family)


def strength_facts(row, record, rows, seat, saw, went, dealt):
    """The strength group on each street the person saw (flop, turn, river, the showdown) and whether they put chips in on it (1) or only checked or folded (0), None when they had no
    decision there. `dealt` is how many board cards the hand dealt. For an Omaha hi-lo game `low_*` is 1 when a qualifying low was made (0 when not; None for every other game). Empty for a
    game with neither page and for a hand that did not see the flop."""
    out = {"str_flop": "", "str_turn": "", "str_river": "", "str_sd": "", "cont_flop": None, "cont_turn": None, "cont_river": None, "low_flop": None, "low_turn": None, "low_river": None,
           "low_sd": None}
    kind = family_of(row["game"])
    if not saw or kind is None:
        return out
    hero, board = record["players"][seat]["cards"], record["board"]
    if len(hero) != (2 if kind == "holdem" else hands_module.VARIANTS[row["game"]].hole_cards):
        return out
    classify = handstrength.classify if kind == "holdem" else handstrength.classify_omaha
    low = hilo_variant(row["game"])
    folded_on = next((a["street"] for a in rows if a["is_hero"] and a["action"] == "fold"), None)
    last = {"Preflop": 0, "Flop": 1, "Turn": 2, "River": 3}.get(folded_on, 3)
    reach = min(last, {3: 1, 4: 2, 5: 3}.get(dealt, 0))
    for number, name in enumerate(("flop", "turn", "river"), 1):
        if reach >= number:
            out["str_" + name] = classify(hero, board[:2 + number])
            if low:
                out["low_" + name] = int(handstrength.low_made(hero, board[:2 + number]))
            mine = [a for a in rows if a["is_hero"] and a["street"] == name.capitalize()]
            out["cont_" + name] = int(any(a["action"] in ("call", *AGGRESSIVE) for a in mine)) if mine else None
    if went and dealt == 5 and len(board) >= 5:
        out["str_sd"] = classify(hero, board[:5])
        if low:
            out["low_sd"] = int(handstrength.low_made(hero, board[:5]))
    return out


def facts_of(row, meta, record, outcome):
    """The columns of one hand's row of figures, or None when the hand has none (no known seat of the person's, a game without a flop, no blinds)."""
    hero = meta.get("hero")
    names = [p["name"] for p in record["players"]]
    big = row["big_blind"]
    if hero not in names or big <= 0 or not played_module._board_game(row["game"]):
        return None
    seat = names.index(hero)
    count = len(names)
    tags = meta.get("import_tags") or {}
    origin = meta.get("origin") or {}
    rows = _rows(outcome, hero)
    base = played_module._facts({"players": count}, rows)
    stacks = [p["stack"] for p in record["players"]]
    stack_bb = round(stacks[seat] / big, 2)
    eff_bb = round(min(stacks[seat], max(s for i, s in enumerate(stacks) if i != seat)) / big, 2)
    pf = preflop_action(rows, seat)
    folded_pre = pf == "fold"
    saw = int(not folded_pre and len(row["board"]) >= 6)
    went = int(row["went_to_showdown"])
    won_sd = int(went and row["result_chips"] > 0)
    ip = in_position(rows, seat, count) if saw else None
    tournament = meta.get("tournament")
    imported = row["source"] == "import"
    event = tournament if isinstance(tournament, dict) else {}
    state, ev_input = _all_in_input(row, record, outcome, rows, seat, int(meta.get("rake") or 0), tags)
    holdem = holdem_variant(row["game"]) and len(record["players"][seat]["cards"]) == 2
    omaha = omaha_variant(row["game"]) and len(record["players"][seat]["cards"]) == hands_module.VARIANTS[row["game"]].hole_cards
    first_in, opened = open_facts(rows, seat) if (holdem or omaha) else (0, 0)
    return {
        "counted": 1, "version": FACTS_VERSION, "session_id": row["session_id"], "seq": row["seq"], "played_at": row["played_at"], "day": row["played_at"][:10],
        "origin": "imported" if imported else "played", "site": (tags.get("site") or origin.get("site") or "") if imported else "",
        "site_hand_id": str(tags.get("site_hand_id") or origin.get("hand") or "") if imported else "",
        "tournament": int(bool(tournament)), "tournament_id": str(tags.get("tournament_id") or origin.get("tournament") or event.get("id") or ""),
        "buy_in": tags.get("buy_in"), "game": row["game"], "unit": meta.get("unit", "chips"), "big_blind": big, "table_size": count, "position": row["hero_position"] or "",
        "stack_bb": stack_bb, "eff_bb": eff_bb, "bucket": bucket_of(stack_bb), "vpip": int(bool(base["vpip"])), "pfr": int(bool(base["pfr"])),
        "three_bet_chance": int(bool(base["three_bet_chance"])), "three_bet": int(bool(base["three_bet"])), "saw_flop": saw, "went_sd": went, "won_sd": won_sd,
        "pf_action": pf, "ip": ip, "result_chips": row["result_chips"], "result_bb": row["result_bb"], "adj_chips": row["result_chips"], "adj_bb": row["result_bb"],
        "ev_state": state, "ev_input": json.dumps(ev_input, separators=(",", ":")) if ev_input else None, "ran_twice": int(bool(tags.get("ran_twice"))),
        "unbalanced": int(bool(tags.get("unbalanced"))), "partial": int(bool(tags.get("partial"))),
        "hole_class": played_module.hand_class(record["players"][seat]["cards"]) or "" if holdem else "", "open_chance": first_in, "open_raise": opened,
        "omaha_groups": omahagroups.text_of(record["players"][seat]["cards"]) if omaha else "",
        **strength_facts(row, record, rows, seat, saw, went, len(outcome["frames"][-1]["board"])), **lines_module.hand_lines(rows, seat, count, saw)}


COLUMNS = ("counted", "version", "session_id", "seq", "played_at", "day", "origin", "site", "site_hand_id", "tournament", "tournament_id", "buy_in", "game", "unit", "big_blind",
           "table_size", "position", "stack_bb", "eff_bb", "bucket", "vpip", "pfr", "three_bet_chance", "three_bet", "saw_flop", "went_sd", "won_sd", "pf_action", "ip",
           "result_chips", "result_bb", "adj_chips", "adj_bb", "ev_state", "ev_input", "ran_twice", "unbalanced", "partial",
           "hole_class", "open_chance", "open_raise", "str_flop", "str_turn", "str_river", "str_sd", "cont_flop", "cont_turn", "cont_river")
OMAHA_COLUMNS = ("omaha_groups", "low_flop", "low_turn", "low_river", "low_sd")                 # migration 27
FACT_COLUMNS = COLUMNS + lines_module.COLUMNS + OMAHA_COLUMNS   # what is written for a counted hand: the columns above, the lines of migration 25 and the Omaha columns of migration 27


def has_table(conn):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hand_facts'").fetchone() is not None


def fill_facts(conn, hand_id, outcome=None):
    """(Re)write the row of figures of one stored hand. `outcome` is the replay of the stored record when the caller has it (for a partial hand: the replay that finishes it; see
    ggimport.dummy_filled). Returns True when the hand counts."""
    row = conn.execute("SELECT id, session_id, seq, played_at, source, game, big_blind, players, hero_seat, hero_position, went_to_showdown, result_chips, result_bb, board, status,"
                       " cards_up, meta_json, record_json, record_z FROM hands WHERE id = ?", (hand_id,)).fetchone()
    earlier = conn.execute("SELECT ev_state, adj_chips, adj_bb FROM hand_facts WHERE hand_id = ?", (hand_id,)).fetchone()
    conn.execute("DELETE FROM hand_facts WHERE hand_id = ?", (hand_id,))
    if row is None:
        return False
    meta = json.loads(row["meta_json"])
    tags = meta.get("import_tags") or {}
    if row["cards_up"] or not (row["status"] == "complete" or (row["status"] == "abandoned" and tags.get("partial"))):
        return False
    facts = None
    try:
        record = json.loads(played_module.record_text(row))
        if outcome is None:
            if tags.get("partial"):
                from . import ggimport
                outcome = replay(ggimport.dummy_filled(record), with_equity=False)
            else:
                outcome = replay(record, with_equity=False)
        if outcome["complete"]:
            facts = facts_of(row, meta, record, outcome)
            if facts["ev_state"] == "pending" and earlier is not None and earlier["ev_state"] == "adjusted" and len(json.loads(facts["ev_input"]).get("pots", [])) <= 1:
                facts.update(ev_state="adjusted", adj_chips=earlier["adj_chips"], adj_bb=earlier["adj_bb"], ev_input=None)       # one pot: the result already worked out still stands
    except Exception:
        facts = None
    if facts is None:
        origin = meta.get("origin") or {}
        imported = row["source"] == "import"
        conn.execute("INSERT INTO hand_facts (hand_id, counted, version, session_id, seq, played_at, day, origin, site, site_hand_id) VALUES (?,0,?,?,?,?,?,?,?,?)",
                     (hand_id, FACTS_VERSION, row["session_id"], row["seq"], row["played_at"], row["played_at"][:10], "imported" if imported else "played",
                      (tags.get("site") or origin.get("site") or "") if imported else "", str(tags.get("site_hand_id") or origin.get("hand") or "") if imported else ""))
        return False
    conn.execute(f"INSERT INTO hand_facts (hand_id, {', '.join(FACT_COLUMNS)}) VALUES (?{', ?' * len(FACT_COLUMNS)})", (hand_id, *(facts[c] for c in FACT_COLUMNS)))
    return True


def fill_quietly(conn, hand_id, outcome=None):
    """fill_facts for the recorders: a failure here must never stop a hand being stored (the back-fill picks it up later)."""
    try:
        if not has_table(conn):
            return False
    except Exception:
        return False
    conn.execute("SAVEPOINT winrate_fill")
    try:
        done = fill_facts(conn, hand_id, outcome)
        conn.execute("RELEASE winrate_fill")
        return done
    except Exception:
        conn.execute("ROLLBACK TO winrate_fill")
        conn.execute("RELEASE winrate_fill")
        return False


PENDING_SQL = f"FROM hands h WHERE h.status = 'complete' AND h.cards_up = 0 AND NOT EXISTS (SELECT 1 FROM hand_facts f WHERE f.hand_id = h.id AND f.version >= {FACTS_VERSION})"


def pending_count(conn):
    return conn.execute("SELECT COUNT(*) " + PENDING_SQL).fetchone()[0] if has_table(conn) else 0


def backfill(history, progress=None, stop=None, skipped=None):
    """Write the row of figures of every finished hand that has none, 40 hands per transaction. Safe to stop and start again. Returns the number written."""
    skipped = skipped if skipped is not None else set()
    done = 0
    while not (stop and stop.is_set()):
        conn = history.connect(create=False)
        if conn is None:
            break
        try:
            if not has_table(conn):
                break
            ids = [r[0] for r in conn.execute("SELECT h.id " + PENDING_SQL + " ORDER BY h.played_at, h.id LIMIT ?", (40 + len(skipped),))]
        finally:
            conn.close()
        ids = [i for i in ids if i not in skipped][:40]
        if not ids:
            break
        with history.lock:
            conn = history.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for hid in ids:
                        conn.execute("SAVEPOINT one")
                        try:
                            fill_facts(conn, hid)
                            conn.execute("RELEASE one")
                            done += 1
                        except Exception:
                            conn.execute("ROLLBACK TO one")
                            conn.execute("RELEASE one")
                            skipped.add(hid)
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        if progress:
            progress(done)
    return done


def work_out(item):
    """The all-in adjustment of one pending hand: (equity share in percent of everything in the pots, adjusted chips, samples, exact) from the site's calculator, or None when it cannot be
    worked out. Each pot (the main pot and every side pot) is worked out among the players who can win it, with the cards of the other players still in as dead cards, and the person's
    share of each pot after its part of the fees is added up. A row written before side pots were counted has one pot."""
    from . import cardsup
    variant = hands_module.VARIANTS.get(item["game"])
    if variant is None:
        return None
    hero, live = item["hero"], item["live"]
    pots = item.get("pots") or [{"amount": item["pot"], "eligible": list(live)}]
    rake = item.get("rake", 0) if item.get("pots") else 0
    total = sum(p["amount"] for p in pots) or 1
    won = weight = 0.0
    samples, exact = None, True
    for pot in pots:
        if hero not in pot["eligible"] or not pot["amount"]:
            continue
        net = pot["amount"] - rake * pot["amount"] / total
        if len(pot["eligible"]) == 1:
            share = 1.0
        else:
            dead = "".join(cards for name, cards in live.items() if name not in pot["eligible"])
            block = cardsup.equity_block(variant, {n: live[n] for n in pot["eligible"]}, item["board"], dead, 0, None, None)
            if not block.get("available"):
                return None
            share = next(s["share"] for s in block["shares"] if s["name"] == hero)
            samples = block["samples"] if samples is None else min(samples, block["samples"])
            exact = exact and bool(block["exact"])
        won += share * net
        weight += share * pot["amount"]
    return {"pct": round(100 * weight / total, 1), "chips": won - item["contrib"], "samples": samples or 0, "exact": exact}


# ---------- the filters ----------
def _int(value, name, low, high):
    if value in (None, ""):
        return None
    if type(value) is not int or not low <= value <= high:
        raise WinrateError(f"{name} must be a whole number from {low} to {high}")
    return value


def _word(value, name, allowed=None, pattern=None):
    value = value or ""
    if type(value) is not str or len(value) > 40:
        raise WinrateError(f"{name} is not valid")
    if allowed is not None and value not in allowed:
        raise WinrateError(f"{name} must be one of: {', '.join(a for a in allowed if a)}")
    if pattern is not None and value and not pattern.fullmatch(value):
        raise WinrateError(f"{name} is not valid")
    return value


def check_filters(data):
    """The stacking filters of one request, checked: every one is optional, and an empty one is not applied."""
    import re
    data = data if isinstance(data, dict) else {}
    plain = re.compile(r"[A-Za-z0-9 _.'/+\-]{1,40}")
    flt = {"source": _word(data.get("source"), "source", ("", "both", "played", "imported")), "site": _word(data.get("site"), "site", pattern=plain),
           "kind": _word(data.get("kind"), "kind", ("", "cash", "tournament")), "game": _word(data.get("game"), "game", pattern=re.compile(r"[a-z0-9_:.\-]{1,40}")),
           "date_from": _word(data.get("date_from"), "date_from", pattern=re.compile(r"\d{4}-\d{2}-\d{2}")),
           "date_to": _word(data.get("date_to"), "date_to", pattern=re.compile(r"\d{4}-\d{2}-\d{2}")),
           "stakes_from": _int(data.get("stakes_from"), "stakes_from", 0, 10**9), "stakes_to": _int(data.get("stakes_to"), "stakes_to", 0, 10**9),
           "buyin_from": _int(data.get("buyin_from"), "buyin_from", 0, 10**9), "buyin_to": _int(data.get("buyin_to"), "buyin_to", 0, 10**9),
           "table_size": _int(data.get("table_size"), "table_size", 2, 10), "position": _word(data.get("position"), "position", pattern=re.compile(r"[A-Za-z0-9/]{1,10}")),
           "stack": _int(data.get("stack"), "stack", 0, len(BUCKET_EDGES) - 1), "ip": _word(data.get("ip"), "ip", ("", "ip", "oop")),
           "pf": _word(data.get("pf"), "pf", ("",) + PF_ACTIONS), "saw_flop": _word(data.get("saw_flop"), "saw_flop", ("", "yes", "no")),
           "showdown": _word(data.get("showdown"), "showdown", ("", "went", "not")),
           "hand_class": _word(data.get("hand_class"), "hand_class", pattern=re.compile(r"[AKQJT98765432]{2}[so]?")),
           "line": _word(data.get("line"), "line", ("",) + lines_module.LINE_IDS), "pot": _word(data.get("pot"), "pot", ("", "hu", "multi")),
           "tournament_id": _word(data.get("tournament_id"), "tournament_id", pattern=re.compile(r"\d{1,20}")),
           "group": _word(data.get("group"), "group", pattern=re.compile(r"[a-z]_[a-z0-9]{1,5}(?:\+[a-z]_[a-z0-9]{1,5})?")),
           "family": _word(data.get("family"), "family", ("", "holdem", "omaha"))}
    for token in (flt["group"] or "").split("+"):
        if token and token not in omahagroups.ALL_TOKENS:
            raise WinrateError("That starting-hand group is not one of the Omaha groups")
    if flt["source"] == "both":
        flt["source"] = ""
    if flt["date_from"] and flt["date_to"] and flt["date_from"] > flt["date_to"]:
        raise WinrateError("The first date is after the last one")
    for a, b in (("stakes_from", "stakes_to"), ("buyin_from", "buyin_to")):
        if flt[a] is not None and flt[b] is not None and flt[a] > flt[b]:
            raise WinrateError("A range starts above where it ends")
    return {k: v for k, v in flt.items() if v not in ("", None)}


def where_of(flt):
    where, args = ["counted = 1", "unbalanced = 0"], []

    def add(sql, *values):
        where.append(sql)
        args.extend(values)
    if flt.get("source"):
        add("origin = ?", flt["source"])
    if flt.get("site"):
        add("site = ?", flt["site"])
    if flt.get("kind"):
        add("tournament = ?", int(flt["kind"] == "tournament"))
    if flt.get("game"):
        add("game = ?", flt["game"])
    if flt.get("date_from"):
        add("day >= ?", flt["date_from"])
    if flt.get("date_to"):
        add("day <= ?", flt["date_to"])
    if "stakes_from" in flt:
        add("big_blind >= ?", flt["stakes_from"])
    if "stakes_to" in flt:
        add("big_blind <= ?", flt["stakes_to"])
    if "buyin_from" in flt:
        add("buy_in >= ?", flt["buyin_from"])
    if "buyin_to" in flt:
        add("buy_in <= ?", flt["buyin_to"])
    if "table_size" in flt:
        add("table_size = ?", flt["table_size"])
    if flt.get("position"):
        add("position = ?", flt["position"])
    if "stack" in flt:
        add("bucket = ?", flt["stack"])
    if flt.get("ip"):
        add("ip = ?", int(flt["ip"] == "ip"))
    if flt.get("pf"):
        add("pf_action = ?", flt["pf"])
    if flt.get("saw_flop"):
        add("saw_flop = ?", int(flt["saw_flop"] == "yes"))
    if flt.get("showdown"):
        add("went_sd = ?", int(flt["showdown"] == "went"))
    if flt.get("hand_class"):
        add("hole_class = ?", flt["hand_class"])
    if flt.get("line"):
        add("(" + lines_module.LINE_SQL[flt["line"]] + ")")
    if flt.get("pot"):
        add("fl_players = 2" if flt["pot"] == "hu" else "fl_players > 2")
    if flt.get("tournament_id"):                         # the tournament log's "Hands from this tournament" (docs/TOURNEY_IMPORT_SPEC.md)
        add("tournament = 1 AND tournament_id = ?", flt["tournament_id"])
    for token in (flt.get("group") or "").split("+"):    # an Omaha starting-hand group (or two at once, from the pair-by-suit matrix): the tokens are checked against the list of groups
        if token:
            add("(' ' || omaha_groups || ' ') LIKE ?", f"% {token} %")
    return " AND ".join(where), args


# ---------- the figures ----------
AGG = ("COUNT(*) AS n, COALESCE(SUM(pf_action <> 'none'), 0) AS decided, COALESCE(SUM(CASE WHEN pf_action <> 'none' THEN vpip END), 0) AS vpip, COALESCE(SUM(CASE WHEN pf_action <> 'none' THEN pfr END), 0) AS pfr, COALESCE(SUM(three_bet_chance), 0) AS tbc,"
       " COALESCE(SUM(three_bet), 0) AS tb, COALESCE(SUM(saw_flop), 0) AS saw, COALESCE(SUM(went_sd), 0) AS sd, COALESCE(SUM(won_sd), 0) AS wsd,"
       " COALESCE(SUM(result_chips), 0) AS chips, COALESCE(SUM(result_bb), 0) AS bb, COALESCE(SUM(result_bb * result_bb), 0) AS bb2,"
       " COALESCE(SUM(adj_chips), 0) AS adj_chips, COALESCE(SUM(adj_bb), 0) AS adj_bb,"
       " COALESCE(SUM(CASE WHEN went_sd = 1 THEN result_bb ELSE 0 END), 0) AS sd_bb, COALESCE(SUM(CASE WHEN went_sd = 1 THEN result_chips ELSE 0 END), 0) AS sd_chips,"
       " COALESCE(SUM(ev_state = 'adjusted'), 0) AS adjusted, COALESCE(SUM(ev_state = 'pending'), 0) AS pending, COALESCE(SUM(ev_state = 'not_adjusted'), 0) AS not_adjusted,"
       " COALESCE(SUM(unit = 'cents'), 0) AS cents")


def _pct(count, total):
    return round(count * 100 / total, 1) if total else None


def _share(count, total):
    return {"count": count, "of": total, "pct": _pct(count, total)}


def _cell(label, r, extra=None):
    n = r["n"]
    cell = {"label": label, "hands": n, "vpip": _pct(r["vpip"], r["decided"]), "pfr": _pct(r["pfr"], r["decided"]), "three_bet": _pct(r["tb"], r["tbc"]),
            "went_sd": _pct(r["sd"], n), "won_bb": round(r["bb"], 2), "adj_bb": round(r["adj_bb"], 2), "won_chips": r["chips"],
            "bb100": round(r["bb"] * 100 / n, 1) if n >= NO_RATE_BELOW else None, "adj_bb100": round(r["adj_bb"] * 100 / n, 1) if n >= NO_RATE_BELOW else None,
            "small_sample": n < THIN_CELL, "no_rate": n < NO_RATE_BELOW}
    cell.update(extra or {})
    return cell


def spread(n, total, total_sq):
    """(standard deviation of one hand in bb, per 100 hands, standard error of bb per 100 hands) or None under two hands."""
    if n < 2:
        return None
    var = max(0.0, (total_sq - total * total / n) / (n - 1))
    s = math.sqrt(var)
    return s, s * 10, 100 * s / math.sqrt(n)


def headline(r, conn_where):
    n = r["n"]
    out = {"hands": n, "vpip": _share(r["vpip"], r["decided"]), "pfr": _share(r["pfr"], r["decided"]), "three_bet": _share(r["tb"], r["tbc"]), "saw_flop": _share(r["saw"], n),
           "went_sd": _share(r["sd"], n), "won_sd": _share(r["wsd"], r["sd"]),
           "won_at_showdown_bb": round(r["sd_bb"], 2), "won_without_showdown_bb": round(r["bb"] - r["sd_bb"], 2),
           "won_at_showdown_chips": r["sd_chips"], "won_without_showdown_chips": r["chips"] - r["sd_chips"],
           "won_bb": round(r["bb"], 2), "won_chips": r["chips"], "adj_bb": round(r["adj_bb"], 2), "adj_chips": round(r["adj_chips"]),
           "bb100": round(r["bb"] * 100 / n, 1) if n >= NO_RATE_BELOW else None, "adj_bb100": round(r["adj_bb"] * 100 / n, 1) if n >= NO_RATE_BELOW else None,
           "small_sample": n < THIN_CELL, "no_rate": n < NO_RATE_BELOW,
           "adjusted": {"adjusted": r["adjusted"], "pending": r["pending"], "not_adjusted": r["not_adjusted"]}, "mixed_units": 0 < r["cents"] < n}
    sp = spread(n, r["bb"], r["bb2"])
    out["sd_per_hand_bb"] = round(sp[0], 2) if sp else None
    out["sd_per_100_bb"] = round(sp[1], 1) if sp and n >= NO_RATE_BELOW else None
    if n >= RANGE_MIN and sp:
        mid = r["bb"] * 100 / n
        out["range"] = {"low": round(mid - 1.96 * sp[2], 1), "high": round(mid + 1.96 * sp[2], 1), "approximate": True,
                        "label": "approximate 95 percent range of the true bb per 100 hands"}
        out["range_text"] = None
    else:
        out["range"] = None
        out["range_text"] = f"too few hands to say: the range needs at least {RANGE_MIN:,} hands and there are {n:,}" + (f" ({RANGE_MIN - n:,} more)" if n < RANGE_MIN else "")
    return out


class WinrateService:
    """/api/winrate/*: the figures of one `played.db`, cached against a change counter that reads no file's modification time."""

    KEEP_JOBS = 6

    def __init__(self, history):
        self.history = history
        self.lock = threading.RLock()
        self.cache = OrderedDict()
        self.computed = 0                    # how many answers were worked out (not served from the cache)
        self.jobs = {}
        self.skipped = set()
        self.paused = None                   # the kind of job (facts or ev) the person stopped and has not started again
        from . import outliers
        self.outliers = outliers.Outliers(self)      # the cuts, the walk and the saved views (outliers.py)

    # ---- the change counter
    def counter(self, conn):
        """What changes whenever the figures could: the number and largest id of the hands and of the rows of figures, how many are adjusted, waiting or flagged. No file is looked at."""
        parts = []
        for table, expr in (("hands", "COUNT(*), COALESCE(MAX(rowid), 0)"),
                            ("hand_facts", "COUNT(*), COALESCE(MAX(rowid), 0), COALESCE(SUM(rowid), 0), COALESCE(SUM(ev_state = 'adjusted'), 0), COALESCE(SUM(ev_state = 'pending'), 0),"
                                           " COALESCE(SUM(counted), 0), COALESCE(SUM(unbalanced), 0)")):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                parts += list(conn.execute(f"SELECT {expr} FROM {table}").fetchone())
        return tuple(parts)

    # ---- requests
    def handle(self, path, data):
        name = path[len("/api/winrate/"):] if path.startswith("/api/winrate/") else path
        if type(data) is not dict:
            raise WinrateError("A JSON object is needed")
        if name == "summary":
            return self.summary(data)
        if name == "graph":
            return self.graph(data)
        if name == "hands":
            return self.list_hands(data)
        if name == "range":
            return self.preflop_range(data)
        if name == "strength":
            return self.strength(data)
        if name in ("cuts", "walk", "views", "view-save", "view-rename", "view-delete"):
            return self.outliers.handle(name, data)
        if name == "status":
            return self.status()
        if name == "cancel":
            return self.cancel()
        if name == "start":
            return self.start(data.get("what"))
        if name == "job":
            return self.view(data.get("job"))
        raise ValueError("Unknown operation")

    def _cached(self, kind, flt, build):
        with self.lock:
            conn = self.history.connect(create=False)
            if conn is None:
                return build(None, flt)
            try:
                if not has_table(conn):
                    return build(None, flt)
                key = (kind, self.counter(conn), json.dumps(flt, sort_keys=True), self.paused)
                if key in self.cache:
                    self.cache.move_to_end(key)
                    return self.cache[key]
                out = build(conn, flt)
            finally:
                conn.close()
            self.computed += 1
            self.cache[key] = out
            while len(self.cache) > CACHE_KEEP:
                self.cache.popitem(last=False)
            return out

    def summary(self, data):
        flt = check_filters(data)
        return self._cached("summary", flt, self._summary)

    def graph(self, data):
        flt = check_filters(data)
        return self._cached("graph", flt, self._graph)

    def _empty(self, flt):
        return {"title": "Win rate", "filters": flt, "empty": True, "headline": headline({k: 0 for k in ("n", "decided", "vpip", "pfr", "tbc", "tb", "saw", "sd", "wsd", "chips", "bb", "bb2", "adj_chips",
                "adj_bb", "sd_bb", "sd_chips", "adjusted", "pending", "not_adjusted", "cents")}, None), "stack": [], "position": [], "table_size": [], "options": self._no_options(),
                "left_out": {"unbalanced": 0, "partial": 0}, "setup": self._setup(None), "notes": self._notes(False), "definitions": [{"term": t, "text": x} for t, x in DEFINITIONS]}

    @staticmethod
    def _no_options():
        return {"games": [], "sites": [], "positions": [], "table_sizes": [], "stack_buckets": list(BUCKET_LABELS), "pf_actions": [{"id": k, "label": PF_LABELS[k]} for k in PF_ACTIONS]}

    @staticmethod
    def _notes(tournament):
        return {"units": UNITS_NOTE, "sample": f"Under {THIN_CELL} hands in a row the figures are marked as a small sample, and under {NO_RATE_BELOW} hands no bb per 100 hands is shown.",
                "tournament": TOURNAMENT_NOTES if tournament else [], "cards_up": "Hands played with the cards up (study) are never counted."}

    def _paused(self, facts, ev):
        """{kind, state: 'paused'} while a job the person stopped still has work left, else None. The page starts the preparing job by itself while it has older hands to do and no job
        shows here, so a stopped one shows here until it is started again."""
        if (self.paused == "facts" and facts > 0) or (self.paused == "ev" and ev > 0):
            return {"state": "paused", "kind": self.paused}
        return None

    def _setup(self, conn):
        if conn is None:
            return {"pending_facts": 0, "pending_ev": 0, "job": self.running_job(), "paused": None}
        facts = pending_count(conn)
        ev = conn.execute("SELECT COUNT(*) FROM hand_facts WHERE ev_state = 'pending' AND counted = 1 AND unbalanced = 0").fetchone()[0]
        paused = self._paused(facts, ev)
        return {"pending_facts": facts, "pending_ev": ev, "job": self.running_job() or paused, "paused": paused}

    def _options(self, conn):
        games = [r[0] for r in conn.execute("SELECT DISTINCT game FROM hand_facts WHERE counted = 1")]
        sites = [r[0] for r in conn.execute("SELECT DISTINCT site FROM hand_facts WHERE counted = 1 AND origin = 'imported' AND site <> ''")]
        positions = [r[0] for r in conn.execute("SELECT DISTINCT position FROM hand_facts WHERE counted = 1 AND position <> ''")]
        sizes = [r[0] for r in conn.execute("SELECT DISTINCT table_size FROM hand_facts WHERE counted = 1")]
        return {"games": sorted(({"game": g, "name": played_module._game_name(g)} for g in games), key=lambda d: d["name"]), "sites": sorted(sites),
                "positions": sorted(positions, key=lambda p: (POSITION_ORDER.index(p) if p in POSITION_ORDER else len(POSITION_ORDER), p)), "table_sizes": sorted(sizes),
                "stack_buckets": list(BUCKET_LABELS), "pf_actions": [{"id": k, "label": PF_LABELS[k]} for k in PF_ACTIONS]}

    def _summary(self, conn, flt):
        if conn is None:
            return self._empty(flt)
        where, args = where_of(flt)
        total = conn.execute(f"SELECT {AGG} FROM hand_facts WHERE {where}", args).fetchone()
        tourney = conn.execute(f"SELECT 1 FROM hand_facts WHERE {where} AND tournament = 1 LIMIT 1", args).fetchone() is not None
        out = {"title": "Win rate", "filters": flt, "empty": total["n"] == 0, "headline": headline(total, where)}
        extra = conn.execute(f"SELECT COUNT(DISTINCT CASE WHEN tournament = 0 THEN session_id END) AS sessions,"
                             f" COUNT(DISTINCT CASE WHEN tournament = 1 AND tournament_id <> '' THEN tournament_id END) AS tournaments FROM hand_facts WHERE {where}", args).fetchone()
        out["headline"]["sessions"], out["headline"]["tournaments"] = extra["sessions"], extra["tournaments"]
        stack = {r["bucket"]: r for r in conn.execute(f"SELECT bucket, {AGG} FROM hand_facts WHERE {where} GROUP BY bucket", args)}
        out["stack"] = [_cell(BUCKET_LABELS[i] + " bb", stack[i], {"id": i, "filter": "stack"}) for i in range(len(BUCKET_LABELS)) if i in stack]
        pos = {r["position"]: r for r in conn.execute(f"SELECT position, {AGG} FROM hand_facts WHERE {where} GROUP BY position", args)}
        order = sorted(pos, key=lambda p: (POSITION_ORDER.index(p) if p in POSITION_ORDER else len(POSITION_ORDER), p))
        out["position"] = [_cell(p or "Unknown", pos[p], {"id": p, "filter": "position"}) for p in order]
        size = {r["table_size"]: r for r in conn.execute(f"SELECT table_size, {AGG} FROM hand_facts WHERE {where} GROUP BY table_size", args)}
        out["table_size"] = [_cell(f"{s} players", size[s], {"id": s, "filter": "table_size"}) for s in sorted(size)]
        base_where = "counted = 1"
        left = conn.execute(f"SELECT COALESCE(SUM(unbalanced), 0) AS u, COALESCE(SUM(partial), 0) AS p FROM hand_facts WHERE {base_where}").fetchone()
        out["left_out"] = {"unbalanced": left["u"], "partial": left["p"]}
        out["options"] = self._options(conn)
        out["setup"] = self._setup(conn)
        out["notes"] = self._notes(tourney)
        out["definitions"] = [{"term": t, "text": x} for t, x in DEFINITIONS]
        return out

    def _graph(self, conn, flt):
        empty = {"filters": flt, "hands": 0, "points": [], "step": 1, "max_points": GRAPH_POINTS}
        if conn is None:
            return empty
        where, args = where_of(flt)
        n = conn.execute(f"SELECT COUNT(*) FROM hand_facts WHERE {where}", args).fetchone()[0]
        if not n:
            return empty
        step = max(1, math.ceil(n / (GRAPH_POINTS - 2)))
        sql = (f"SELECT rn, won_bb, ev_bb, sd_bb, nosd_bb, won_chips, ev_chips, sd_chips, nosd_chips FROM ("
               f" SELECT rn, SUM(result_bb) OVER w AS won_bb, SUM(adj_bb) OVER w AS ev_bb,"
               f" SUM(CASE WHEN went_sd = 1 THEN result_bb ELSE 0 END) OVER w AS sd_bb, SUM(CASE WHEN went_sd = 0 THEN result_bb ELSE 0 END) OVER w AS nosd_bb,"
               f" SUM(result_chips) OVER w AS won_chips, SUM(adj_chips) OVER w AS ev_chips,"
               f" SUM(CASE WHEN went_sd = 1 THEN result_chips ELSE 0 END) OVER w AS sd_chips, SUM(CASE WHEN went_sd = 0 THEN result_chips ELSE 0 END) OVER w AS nosd_chips"
               f" FROM (SELECT ROW_NUMBER() OVER (ORDER BY played_at, session_id, seq, hand_id) AS rn, result_bb, adj_bb, result_chips, adj_chips, went_sd FROM hand_facts WHERE {where})"
               f" WINDOW w AS (ORDER BY rn ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)) WHERE rn = 1 OR rn = ? OR rn % ? = 0 ORDER BY rn")
        points = [{"n": r["rn"], "bb": {"won": round(r["won_bb"], 2), "ev": round(r["ev_bb"], 2), "sd": round(r["sd_bb"], 2), "nosd": round(r["nosd_bb"], 2)},
                   "chips": {"won": r["won_chips"], "ev": round(r["ev_chips"]), "sd": r["sd_chips"], "nosd": r["nosd_chips"]}}
                  for r in conn.execute(sql, [*args, n, step])]
        return {"filters": flt, "hands": n, "points": points, "step": step, "max_points": GRAPH_POINTS,
                "lines": [{"id": "won", "label": "Won"}, {"id": "ev", "label": "All-in adjusted"}, {"id": "sd", "label": "Won at showdown"}, {"id": "nosd", "label": "Won without showdown"}]}

    # ---- the Preflop range grid and the Hand strength table
    RANGE_DEFINITIONS = [
        ("Dealt", "Hands of that starting-hand class (pairs on the diagonal, suited above it, offsuit below it)."),
        ("VPIP", "Hands where your first pre-flop action put chips in on purpose (a call, bet, raise or all in), out of the hands where you had a pre-flop decision."),
        ("Open-raise", "Hands where you bet, raised or went all in as your first action, out of the hands where you were first to enter the pot: every player before you had folded, with no "
                       "call (limp) and no raise yet."),
        ("Call", "Hands where your first pre-flop action was a call (a limp, or a call of a raise), out of the hands where you had a pre-flop decision."),
        ("3-bet", "Hands where you raised after exactly one raise, out of the hands where you faced exactly one raise before your action (the site's definition, as on the Players page)."),
        ("Fold", "Hands where your first pre-flop action was a fold, out of the hands where you had a pre-flop decision."),
        ("bb per hand dealt", "The sum of your results in the hands of that class, in big blinds, divided by the hands dealt. The bb per 100 in the panel is the same figure times 100."),
    ]
    RANGE_NOTES = [
        f"A hand class with fewer than {MIN_CELL} hands shows its count only, greyed.",
        "There are 169 starting-hand classes. A single class needs thousands of hands overall before its figures mean much: a class seen a few dozen times can show a win rate that "
        "the next few dozen would change a lot.",
        "Only Hold'em hands are in the grid (two hole cards, a five-card board, high hand only). Hands of other games are left out and counted below it.",
    ]
    RANGE_FIELDS = ("COUNT(*) AS n, COALESCE(SUM(pf_action <> 'none'), 0) AS decided, COALESCE(SUM(CASE WHEN pf_action <> 'none' THEN vpip END), 0) AS vpip,"
                    " COALESCE(SUM(open_chance), 0) AS open_chance, COALESCE(SUM(open_raise), 0) AS open_raise, COALESCE(SUM(pf_action IN ('limp', 'call')), 0) AS calls,"
                    " COALESCE(SUM(three_bet_chance), 0) AS tbc, COALESCE(SUM(three_bet), 0) AS tb, COALESCE(SUM(pf_action = 'fold'), 0) AS folds,"
                    " COALESCE(SUM(result_bb), 0) AS bb, COALESCE(SUM(result_chips), 0) AS chips")

    @staticmethod
    def _class_cell(r):
        n = r["n"]
        return {"n": n, "decided": r["decided"], "vpip": r["vpip"], "open_chance": r["open_chance"], "open_raise": r["open_raise"], "calls": r["calls"], "three_bet_chance": r["tbc"],
                "three_bet": r["tb"], "folds": r["folds"], "bb": round(r["bb"], 2), "chips": r["chips"], "bb_per_hand": round(r["bb"] / n, 3) if n >= MIN_CELL else None,
                "bb100": round(r["bb"] * 100 / n, 1) if n >= MIN_CELL else None, "count_only": n < MIN_CELL, "small_sample": n < THIN_CELL}

    def _game_check(self, flt):
        """(ok, reason): the grid, the groups table and the strength groups are for Hold'em and for Omaha hands; a game filter on anything else gets a plain 'not available'."""
        game = flt.get("game")
        if game and family_of(game) is None:
            return False, (f"Not available for this game ({played_module._game_name(game)}): this page is for Hold'em hands (two hole cards, a five-card board, high hand only) and for "
                           "Omaha hands (four to six hole cards, exactly two used).")
        return True, ""

    def _family(self, conn, flt):
        """(family, [{id, label, hands}]): which page the figures are for. A game filter decides it; otherwise the one the request asked for when it has hands, else the one with more hands
        (Hold'em when they are level or there are none). The two are never added together: their groups mean different things."""
        game = flt.get("game")
        if game and family_of(game):
            return family_of(game), []
        counts = {"holdem": 0, "omaha": 0}
        where, args = where_of({k: v for k, v in flt.items() if k not in ("game", "group", "hand_class", "family")})
        for r in conn.execute(f"SELECT game, COUNT(*) FROM hand_facts WHERE {where} GROUP BY game", args):
            kind = family_of(r[0])
            if kind:
                counts[kind] += r[1]
        families = [{"id": k, "label": FAMILY_NAMES[k], "hands": counts[k]} for k in ("holdem", "omaha") if counts[k]]
        wanted = flt.get("family")
        if wanted and counts.get(wanted):
            return wanted, families
        return ("omaha" if counts["omaha"] > counts["holdem"] else "holdem"), families

    @staticmethod
    def _game_sql(family):
        names = games_of(family)
        return "game IN (" + ", ".join("?" * len(names)) + ")", names

    def preflop_range(self, data):
        flt = check_filters(data)
        return self._cached("range", flt, self._range)

    OMAHA_RANGE_DEFINITIONS = [
        ("Groups", "A group is a definition applied to your hole cards (four, five or six of them). A hand can be in several groups; the pair, suit and connection sections are three "
                   "different cuts of the same hands. The definitions are in the list below the table."),
        ("Dealt", "Hands in the group."),
        ("VPIP, Open-raise, Call, 3-bet, Fold, bb per hand", "The same figures, with the same definitions and the same gating, as the Hold'em grid: see its definitions."),
        ("Pair by suit", "One pair row per hand (double-paired first, then its highest pair), crossed with suitedness, so the cells add up to all the hands."),
    ]
    OMAHA_RANGE_NOTES = [
        f"A group with fewer than {MIN_CELL} hands shows its count only, greyed. Under {THIN_CELL} hands the row is marked as a small sample.",
        "A 13 by 13 grid has one cell per two-card hand, so it cannot show four, five or six cards; this is a table by group instead.",
        *omahagroups.NOTES,
        "Only Omaha hands played by the Omaha rule are here (PLO, 5- and 6-card PLO, the hi-lo games with their high side, Courchevel). Hands of other games are left out and counted below.",
    ]

    def _omaha_range(self, conn, flt, out):
        where, args = where_of(flt)
        gsql, gargs = self._game_sql("omaha")
        rows = conn.execute(f"SELECT omaha_groups, {self.RANGE_FIELDS} FROM hand_facts WHERE {where} AND {gsql} GROUP BY omaha_groups", [*args, *gargs]).fetchall()
        keys = ("n", "decided", "vpip", "open_chance", "open_raise", "calls", "tbc", "tb", "folds", "bb", "chips")
        parsed = [(set(r["omaha_groups"].split()), {k: r[k] for k in keys}) for r in rows]

        def total(*tokens):
            sums = dict.fromkeys(keys, 0)
            for have, vals in parsed:
                if all(t in have for t in tokens):
                    for k in keys:
                        sums[k] += vals[k]
            return self._class_cell(sums)
        out["total"] = total()
        out["groups"] = [{"token": t, "section": sec, "label": label, "definition": text, **total(t)} for t, sec, label, text in omahagroups.ROWS]
        out["sections"] = list(dict.fromkeys(g["section"] for g in out["groups"]))
        out["matrix"] = {"rows": [{"token": t, "label": l} for t, l in omahagroups.MAIN_ROWS], "cols": [{"token": t, "label": l} for t, l in omahagroups.SUIT_COLUMNS],
                         "cells": {f"{m}|{c}": total(m, c) for m, _ in omahagroups.MAIN_ROWS for c, _ in omahagroups.SUIT_COLUMNS}}
        out["other_games"] = conn.execute(f"SELECT COUNT(*) FROM hand_facts WHERE {where} AND NOT ({gsql})", [*args, *gargs]).fetchone()[0]
        no_pos = {k: v for k, v in flt.items() if k != "position"}
        where2, args2 = where_of(no_pos)
        seats = {r[0]: r[1] for r in conn.execute(f"SELECT position, COUNT(*) FROM hand_facts WHERE {where2} AND {gsql} GROUP BY position", [*args2, *gargs])}
        out["positions"] = [{"position": p, "hands": seats[p]} for p in sorted(seats, key=lambda p: (POSITION_ORDER.index(p) if p in POSITION_ORDER else len(POSITION_ORDER), p)) if p]
        out["notes"] = self.OMAHA_RANGE_NOTES
        out["definitions"] = [{"term": t, "text": x} for t, x in self.OMAHA_RANGE_DEFINITIONS] + [{"term": g["label"], "text": g["definition"]} for g in out["groups"]]
        return out

    def _range(self, conn, flt):
        ok, reason = self._game_check(flt)
        out = {"title": "Preflop range", "filters": flt, "available": ok, "reason": reason, "family": "holdem", "families": [], "kind": "grid", "classes": {}, "total": None, "positions": [],
               "other_games": 0, "min_cell": MIN_CELL, "notes": self.RANGE_NOTES, "definitions": [{"term": t, "text": x} for t, x in self.RANGE_DEFINITIONS]}
        if conn is None or not ok:
            return out
        out["family"], out["families"] = self._family(conn, flt)
        if out["family"] == "omaha":
            out["kind"] = "groups"
            out["classes"] = {}
            return self._omaha_range(conn, flt, out)
        where, args = where_of(flt)
        for r in conn.execute(f"SELECT hole_class, {self.RANGE_FIELDS} FROM hand_facts WHERE {where} AND hole_class <> '' GROUP BY hole_class", args):
            out["classes"][r["hole_class"]] = self._class_cell(r)
        out["total"] = self._class_cell(conn.execute(f"SELECT {self.RANGE_FIELDS} FROM hand_facts WHERE {where} AND hole_class <> ''", args).fetchone())
        out["other_games"] = conn.execute(f"SELECT COUNT(*) FROM hand_facts WHERE {where} AND hole_class = ''", args).fetchone()[0]
        no_pos = {k: v for k, v in flt.items() if k != "position"}
        where2, args2 = where_of(no_pos)
        seats = {r[0]: r[1] for r in conn.execute(f"SELECT position, COUNT(*) FROM hand_facts WHERE {where2} AND hole_class <> '' GROUP BY position", args2)}
        out["positions"] = [{"position": p, "hands": seats[p]} for p in sorted(seats, key=lambda p: (POSITION_ORDER.index(p) if p in POSITION_ORDER else len(POSITION_ORDER), p)) if p]
        return out

    def strength(self, data):
        flt = check_filters(data)
        return self._cached("strength", flt, self._strength)

    STRENGTH_DEFINITIONS = [
        ("Strength group", "The five-card hand your seven cards make under the site's own hand ranking, named in plain groups (see the list below). A pair that is on the board alone is not a pair of your own. "
                           "A pair and a draw together is counted as the pair."),
        ("Pairs", "Overpair: a pocket pair above every board card. Top pair: a hole card matching the highest board rank. Bottom pair: matching the lowest board rank, or a pocket pair under "
                  "every board card. Middle pair: any other pair of your own."),
        ("Draw only", "No pair of your own and a card to come that makes a straight or a flush the board alone does not make, counted with the site's hand ranking. Flush draw: four cards of "
                      "a suit with at least one in your hand. Open-ended: two or more ranks complete a straight. Gutshot: one rank does. Combo: a flush draw with a straight draw. "
                      "There are no draws on the river."),
        ("Ace-high or overcards", "No pair and no draw, and a hole card higher than every board card. Nothing: none of the above."),
        ("Street and hands", "A hand is in a street's table when you were still in it when that street's cards were dealt (cards dealt after everyone was all in count). Each hand is in one row "
                             "per street."),
        ("Continued", "Of the hands where you had a decision on that street, the share where you put chips in (bet, raise, call or all in) rather than only checking or folding."),
        ("Went to showdown, won at showdown", "Hands where your own hand was shown down, and those of them where you won chips. Net bb is the whole hand's result in big blinds, "
                                              "not only the part after that street."),
        ("bb per 100", "Net bb times 100 divided by hands, shown from 50 hands in a row; a row under 200 hands is a small sample."),
    ]

    OMAHA_STRENGTH_DEFINITIONS = [
        ("Strength group", "The five-card hand made by the Omaha rule: exactly two of your hole cards and exactly three board cards, with the site's own Omaha evaluator. It is named in the same "
                           "plain groups as the Hold'em table. A pair on the board alone is not a pair of your own; with four to six hole cards the pair of your own is the highest of: two "
                           "hole cards of one rank, or a hole card matching a board rank. A pair and a draw together is counted as the pair."),
        ("Pairs", "Overpair: two hole cards of one rank above every board card. Top pair: a hole card matching the highest board rank. Bottom pair: matching the lowest board rank, or a "
                  "pair in your hand under every board card. Middle pair: any other pair of your own."),
        ("Draw only", "No pair of your own and an unseen card to come that makes a flush or a straight, counted by brute force: every card you have not seen is tried and the hand it would "
                      "make is read with the same Omaha evaluator (the existing draw code is for Hold'em hands, so it is not used here). A card that makes both a flush and a straight "
                      "counts as a flush out. Flush draw: a card makes a flush. Nut flush draw: one of your two suited cards is the highest card of that suit not on the board. "
                      "Wrap: 13 or more cards make a straight. Open-ended: two or more ranks make a straight (under 13 cards). Gutshot: one rank does. Combo: a flush draw with a straight "
                      "draw. There are no draws on the river."),
        ("Ace-high or overcards", "No pair and no draw, and a hole card higher than every board card. Nothing: none of the above."),
        ("Street and hands", "A hand is in a street's table when you were still in it when that street's cards were dealt (cards dealt after everyone was all in count). Each hand is in one row "
                             "per street."),
        ("Continued", "Of the hands where you had a decision on that street, the share where you put chips in (bet, raise, call or all in) rather than only checking or folding."),
        ("Qualifying low made", "Only for the hi-lo games (PLO8, Big O, limit Omaha hi-lo, Courchevel hi-lo): of the hands in the row, those where exactly two hole cards and exactly three board "
                                "cards make an eight-or-better low on that street. The strength group is always for the high side; the low is an extra count."),
        ("Went to showdown, won at showdown", "Hands where your own hand was shown down, and those of them where you won chips. Net bb is the whole hand's result in big blinds, "
                                              "not only the part after that street."),
        ("bb per 100", "Net bb times 100 divided by hands, shown from 50 hands in a row; a row under 200 hands is a small sample."),
    ]

    def _strength(self, conn, flt):
        ok, reason = self._game_check(flt)
        out = {"title": "Hand strength", "filters": flt, "available": ok, "reason": reason, "family": "holdem", "families": [], "streets": {},
               "groups": [{"code": c, "label": handstrength.LABEL[c], "heading": handstrength.HEADING[c]} for c in handstrength.HOLDEM_CODES],
               "definitions": [{"term": t, "text": x} for t, x in self.STRENGTH_DEFINITIONS], "has_low": False,
               "notes": [f"Under {THIN_CELL} hands in a row the figures are marked as a small sample, and under {NO_RATE_BELOW} hands no bb per 100 hands is shown.", UNITS_NOTE]}
        if conn is None or not ok:
            return out
        out["family"], out["families"] = self._family(conn, flt)
        omaha = out["family"] == "omaha"
        if omaha:
            out["groups"] = [{"code": c, "label": handstrength.LABEL[c], "heading": handstrength.HEADING[c]} for c in handstrength.CODES]
            out["definitions"] = [{"term": t, "text": x} for t, x in self.OMAHA_STRENGTH_DEFINITIONS]
            out["notes"] = out["notes"] + [handstrength.OMAHA_NOTE]
        where, args = where_of(flt)
        gsql, gargs = self._game_sql(out["family"])
        column = {"flop": "str_flop", "turn": "str_turn", "river": "str_river", "showdown": "str_sd"}
        for street in STRENGTH_STREETS:
            col = column[street]
            cont = f"cont_{street}" if street != "showdown" else None
            low = {"flop": "low_flop", "turn": "low_turn", "river": "low_river", "showdown": "low_sd"}[street]
            extra = (f", COALESCE(SUM({cont} IS NOT NULL), 0) AS decisions, COALESCE(SUM({cont}), 0) AS continued" if cont else ", 0 AS decisions, 0 AS continued")
            extra += f", COALESCE(SUM({low} IS NOT NULL), 0) AS lowable, COALESCE(SUM({low}), 0) AS lows"
            rows = {r["code"]: r for r in conn.execute(f"SELECT {col} AS code, COUNT(*) AS n, COALESCE(SUM(went_sd), 0) AS sd, COALESCE(SUM(won_sd), 0) AS wsd,"
                                                       f" COALESCE(SUM(result_bb), 0) AS bb, COALESCE(SUM(result_chips), 0) AS chips{extra}"
                                                       f" FROM hand_facts WHERE {where} AND {gsql} AND {col} <> '' GROUP BY {col}", [*args, *gargs])}
            table = []
            for code in handstrength.CODES:
                r = rows.get(code)
                if r is None:
                    continue
                n = r["n"]
                row = {"code": code, "label": handstrength.LABEL[code], "heading": handstrength.HEADING[code], "hands": n,
                       "continued": _share(r["continued"], r["decisions"]) if cont else None, "went_sd": _share(r["sd"], n), "won_sd": _share(r["wsd"], r["sd"]),
                       "bb": round(r["bb"], 2), "chips": r["chips"], "bb100": round(r["bb"] * 100 / n, 1) if n >= NO_RATE_BELOW else None,
                       "small_sample": n < THIN_CELL, "no_rate": n < NO_RATE_BELOW}
                if omaha:
                    row["low"] = _share(r["lows"], r["lowable"]) if r["lowable"] else None
                    out["has_low"] = out["has_low"] or bool(r["lowable"])
                table.append(row)
            out["streets"][street] = {"rows": table, "hands": sum(t["hands"] for t in table)}
        out["other_games"] = conn.execute(f"SELECT COUNT(*) FROM hand_facts WHERE {where} AND saw_flop = 1 AND NOT ({gsql})", [*args, *gargs]).fetchone()[0]
        return out

    def list_hands(self, data):
        flt = check_filters(data)
        offset, limit = _int(data.get("offset", 0), "offset", 0, 10**7) or 0, _int(data.get("limit", LIST_PAGE), "limit", 1, LIST_MAX) or LIST_PAGE
        conn = self.history.connect(create=False)
        if conn is None:
            return {"total": 0, "offset": 0, "limit": limit, "hands": []}
        try:
            if not has_table(conn):
                return {"total": 0, "offset": 0, "limit": limit, "hands": []}
            where, args = where_of(flt)
            total = conn.execute(f"SELECT COUNT(*) FROM hand_facts WHERE {where}", args).fetchone()[0]
            rows = conn.execute(f"SELECT f.hand_id, f.session_id, f.seq, f.played_at, f.game, f.position, f.result_bb, f.result_chips, f.unit, f.tournament, f.origin, f.partial, f.big_blind,"
                                f" f.stack_bb, f.pf_action, f.str_flop, f.str_turn, f.str_river, h.hero_cards FROM (SELECT * FROM hand_facts WHERE {where} ORDER BY played_at, session_id, seq, hand_id LIMIT ? OFFSET ?) f"
                                f" LEFT JOIN hands h ON h.id = f.hand_id ORDER BY f.played_at, f.session_id, f.seq, f.hand_id", [*args, limit, offset]).fetchall()
        finally:
            conn.close()
        return {"total": total, "offset": offset, "limit": limit,
                "hands": [{"session": r["session_id"], "hand": r["hand_id"], "n": r["seq"], "time": r["played_at"], "game": r["game"], "game_name": played_module._game_name(r["game"]),
                           "position": r["position"], "cards": r["hero_cards"] or "", "bb": round(r["result_bb"], 2), "chips": r["result_chips"], "unit": r["unit"],
                           "tournament": bool(r["tournament"]), "imported": r["origin"] == "imported", "partial": bool(r["partial"]), "stack_bb": r["stack_bb"],
                           "pf_action": r["pf_action"], "value": handstrength.value_label(r["str_river"] or r["str_turn"] or r["str_flop"])} for r in rows]}

    def status(self):
        conn = self.history.connect(create=False)
        if conn is None or not has_table(conn):
            if conn is not None:
                conn.close()
            return {"counted": 0, "pending_facts": 0, "pending_ev": 0, "unbalanced": 0, "partial": 0, "job": self.running_job(), "paused": None}
        try:
            row = conn.execute("SELECT COALESCE(SUM(counted), 0) AS c, COALESCE(SUM(unbalanced), 0) AS u, COALESCE(SUM(partial), 0) AS p,"
                               " COALESCE(SUM(ev_state = 'pending' AND counted = 1 AND unbalanced = 0), 0) AS e FROM hand_facts").fetchone()
            facts = pending_count(conn)
            return {"counted": row["c"], "pending_facts": facts, "pending_ev": row["e"], "unbalanced": row["u"], "partial": row["p"], "job": self.running_job(),
                    "paused": self._paused(facts, row["e"])}
        finally:
            conn.close()

    # ---- jobs: the rows of figures for older hands, and the all-in adjustment
    def running_job(self):
        with self.lock:
            for job in self.jobs.values():
                if job["state"] == "running":
                    return self._public(job)
        return None

    @staticmethod
    def _public(job):
        return {k: v for k, v in job.items() if k not in ("thread", "started", "stop")}

    def start(self, what):
        if what not in ("facts", "ev"):
            raise WinrateError("what must be facts or ev")
        with self.lock:
            for job in self.jobs.values():
                if job["state"] == "running":
                    return self._public(job)
            self.paused = None
            job = {"id": secrets.token_hex(4), "kind": what, "state": "running", "phase": "Starting", "done": 0, "total": 0, "result": None, "error": None, "started": time.time(),
                   "stop": threading.Event()}
            self.jobs[job["id"]] = job
            for old in list(self.jobs)[:-self.KEEP_JOBS]:
                del self.jobs[old]
            thread = threading.Thread(target=self._run, args=(job,), name="winrate-" + what, daemon=True)
            job["thread"] = thread
            thread.start()
            return self._public(job)

    def cancel(self):
        """Ask the running job (if any) to stop. It finishes the hand or the batch it is on, keeps everything it has written, and ends as `cancelled`; starting the same kind of job again
        carries on with what is left. Returns the job, or {state: 'idle'} when nothing was running."""
        with self.lock:
            for job in self.jobs.values():
                if job["state"] == "running":
                    job["stop"].set()
                    job["phase"] = "Stopping after the current step"
                    return self._public(job)
        return {"state": "idle"}

    def view(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            if job is None:
                raise ValueError("Unknown job")
            return self._public(job)

    def wait(self, job_id, timeout=300):
        job = self.jobs[job_id]
        job["thread"].join(timeout)
        return self.view(job_id)

    def _run(self, job):
        try:
            if job["kind"] == "facts":
                conn = self.history.connect(create=False)
                total = pending_count(conn) if conn is not None else 0
                if conn is not None:
                    conn.close()
                job["total"] = total

                def progress(done):
                    job["done"], job["phase"] = done, f"Preparing your hands: {done:,} of {total:,}"
                job["result"] = {"written": backfill(self.history, progress, job["stop"], self.skipped)}
            else:
                job["result"] = self.work_out_all(job)
            if job["stop"].is_set():
                job["phase"], job["state"] = "Stopped: what is done is kept, and starting again carries on", "cancelled"
                self.paused = job["kind"]
            else:
                job["phase"], job["state"] = "Done", "done"
        except Exception as exc:                               # a job must always end with a state the page can show
            job["error"], job["state"] = (str(exc) or type(exc).__name__), "error"
        job["seconds"] = round(time.time() - job["started"], 2)

    def work_out_all(self, job=None, limit=None):
        """Work out the all-in adjustment of every hand waiting for it (or `limit` of them), a few at a time. Returns {adjusted, not_adjusted}."""
        conn = self.history.connect(create=False)
        if conn is None:
            return {"adjusted": 0, "not_adjusted": 0}
        try:
            rows = conn.execute("SELECT hand_id, ev_input, big_blind FROM hand_facts WHERE ev_state = 'pending' ORDER BY played_at, hand_id" + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
        finally:
            conn.close()
        total, adjusted, failed = len(rows), 0, 0
        if job is not None:
            job["total"] = total
        for done, r in enumerate(rows, 1):
            if job is not None and job["stop"].is_set():
                break
            try:
                got = work_out(json.loads(r["ev_input"]))
            except Exception:
                got = None
            with self.history.lock:
                conn = self.history.connect()
                try:
                    if got is None:
                        conn.execute("UPDATE hand_facts SET ev_state = 'not_adjusted', ev_input = NULL WHERE hand_id = ?", (r["hand_id"],))
                        failed += 1
                    else:
                        conn.execute("UPDATE hand_facts SET ev_state = 'adjusted', adj_chips = ?, adj_bb = ?, ev_input = NULL WHERE hand_id = ?",
                                     (got["chips"], got["chips"] / r["big_blind"], r["hand_id"]))
                        adjusted += 1
                finally:
                    conn.close()
            if job is not None:
                job["done"], job["phase"] = done, f"Working out all-in results with the site's calculator: {done:,} of {total:,}"
        return {"adjusted": adjusted, "not_adjusted": failed}
