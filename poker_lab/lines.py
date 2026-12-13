"""Pre-flop and flop lines for the Win rate page (docs/OUTLIERS_SPEC.md, section 1): what the person did at each decision point, worked out from the recorded actions of one hand, and the
list of rows the page shows (each a count of hands taken out of the hands where the chance came up).

Nothing here judges play. A line is a definition applied to the recorded actions; the definitions are shown on the page (`ROWS` holds them, one line each). The per-hand values are
stored in `hand_facts` (played.db migration 25) and the page counts them with SQL; `LINE_SQL` is the SQL form of each row's "taken" hands (the `line` filter) and `ROWS` also keeps the
same test in Python for the rows built from grouped counts. Both forms are checked against each other and against a recount in tests/test_outliers.py.

Words used by the definitions:
* A raise is a bet, a raise or an all in (the site's own use, as on the Players page).
* "Facing a raise" is counted from the first pre-flop action of the person: raises by every player before it. Posting a blind or an ante is not a raise.
* The pre-flop aggressor is the player who made the last raise before the flop. The flop line belongs to hands where the person saw the flop.
* In or out of position is the site's own: acting last among the players who saw the flop, or not (winrate.in_position).
"""

AGGRESSIVE = ("bet", "raise", "all-in")
STREETS = ("preflop", "flop", "turn", "river")
COLUMNS = ("pf_open", "pf_limp", "pf_cold", "pf_sq", "pf_vs3", "pf_four", "fl_players", "fl_cbet", "fl_vs_cbet", "fl_probe", "fl_donk", "fl_xr", "tn_barrel", "last_in")
TEXT_COLUMNS = tuple(c for c in COLUMNS if c != "fl_players")


def _answer(action):
    """raise, call or fold: how an action answers a bet or a raise."""
    return "raise" if action in AGGRESSIVE else "call" if action == "call" else "fold" if action == "fold" else "check"


def empty():
    out = {c: "" for c in TEXT_COLUMNS}
    out["fl_players"] = 0
    return out


def preflop_lines(rows, seat):
    """The pre-flop columns. The person's first action is looked at with the raises and callers before it:
    pf_open: first in (no call and no raise before): raise, call (an open limp) or fold.
    pf_limp: no raise before, something to call: raise, call (a limp) or fold. (The big blind's free check is none of these.)
    pf_cold: facing at least one raise, the person not in a blind: raise, call (a cold call) or fold.
    pf_sq: facing exactly one raise with at least one call after it: raise (a squeeze), call or fold.
    pf_vs3: the person's first action was a raise with no raise before it, and their next action came after exactly one more raise (a 3-bet): call, fold or raise.
    pf_four: a raise when two or more raises came before the person's first action, or a raise answering a 3-bet (raise); other when the person had that chance and did not raise."""
    out = {"pf_open": "", "pf_limp": "", "pf_cold": "", "pf_sq": "", "pf_vs3": "", "pf_four": ""}
    raises = calls = since = 0                       # raises so far, calls so far, calls since the last raise
    mine = 0
    first_raise_free = False
    for a in rows:
        if a["street"] != "Preflop":
            break
        if a["seat"] == seat:
            mine += 1
            answer = _answer(a["action"])
            if mine == 1:
                if answer != "check":
                    if raises == 0 and calls == 0:
                        out["pf_open"] = answer
                    if raises == 0 and a["to_call"] > 0:
                        out["pf_limp"] = answer
                    if raises >= 1 and seat not in (0, 1):
                        out["pf_cold"] = answer
                    if raises == 1 and since >= 1:
                        out["pf_sq"] = answer
                    if raises >= 2:
                        out["pf_four"] = "raise" if answer == "raise" else "other"
                first_raise_free = raises == 0 and answer == "raise"
            elif mine == 2 and first_raise_free and raises == 2:
                out["pf_vs3"] = answer
                out["pf_four"] = "raise" if answer == "raise" else "other"
        if a["action"] in AGGRESSIVE:
            raises += 1
            since = 0
        elif a["action"] == "call":
            calls += 1
            since += 1
    return out


def flop_lines(rows, seat, count, saw):
    """The flop and turn columns for a hand where the person saw the flop.
    fl_players: how many players saw the flop.
    fl_cbet: the person made the last raise before the flop and their first flop action had nothing to call: bet (a continuation bet) or check.
    fl_vs_cbet: another player who made the last raise before the flop made the first bet on the flop, and the person's first action after it: fold, call or raise.
    fl_probe: the person was not the pre-flop aggressor, the aggressor had checked before them and nothing was bet: bet or check.
    fl_donk: as above but the person acted before the aggressor on the flop: bet (a donk bet) or check.
    fl_xr: the person's first flop action was a check, another player then bet, and the person's next action: raise (a check-raise), call or fold.
    tn_barrel: the person made a continuation bet and their first turn action had nothing to call: bet (a second barrel) or check."""
    out = {"fl_cbet": "", "fl_vs_cbet": "", "fl_probe": "", "fl_donk": "", "fl_xr": "", "tn_barrel": "", "fl_players": 0}
    if not saw:
        return out
    folded = {a["seat"] for a in rows if a["street"] == "Preflop" and a["action"] == "fold"}
    out["fl_players"] = count - len(folded)
    pre = [a for a in rows if a["street"] == "Preflop" and a["action"] in AGGRESSIVE]
    aggressor = pre[-1]["seat"] if pre else None
    flop = [a for a in rows if a["street"] == "Flop"]
    mine = [a for a in flop if a["seat"] == seat]
    if aggressor is not None and mine:
        first = mine[0]
        if aggressor == seat:
            if first["to_call"] == 0 and first["action"] in ("check", *AGGRESSIVE):
                out["fl_cbet"] = "bet" if first["action"] in AGGRESSIVE else "check"
        else:
            bets = [a for a in flop if a["action"] in AGGRESSIVE]
            if bets and bets[0]["seat"] == aggressor and bets[0]["action"] == "bet":
                reply = next((a for a in mine if a["idx"] > bets[0]["idx"]), None)
                if reply is not None:
                    out["fl_vs_cbet"] = _answer(reply["action"])
            theirs = [a for a in flop if a["seat"] == aggressor]
            if theirs and first["to_call"] == 0 and first["action"] in ("check", *AGGRESSIVE):
                kind = "bet" if first["action"] in AGGRESSIVE else "check"
                out["fl_donk" if theirs[0]["idx"] > first["idx"] else "fl_probe"] = kind
    if mine and mine[0]["action"] == "check":
        later = next((a for a in flop if a["idx"] > mine[0]["idx"] and a["seat"] != seat and a["action"] in AGGRESSIVE), None)
        if later is not None:
            reply = next((a for a in mine if a["idx"] > later["idx"]), None)
            if reply is not None:
                out["fl_xr"] = _answer(reply["action"])
    if out["fl_cbet"] == "bet":
        turn = [a for a in rows if a["street"] == "Turn" and a["seat"] == seat]
        if turn and turn[0]["to_call"] == 0 and turn[0]["action"] in ("check", *AGGRESSIVE):
            out["tn_barrel"] = "bet" if turn[0]["action"] in AGGRESSIVE else "check"
    return out


def last_in(rows, seat):
    """The street (preflop, flop, turn, river) of the last chips the person put in on purpose (a call, bet, raise or all in); empty when they put none in (blinds and antes only)."""
    got = ""
    for a in rows:
        if a["seat"] == seat and a["action"] in ("call", *AGGRESSIVE):
            got = a["street"].lower()
    return got


def hand_lines(rows, seat, count, saw):
    """Every column of this module for one hand: `rows` are the hand's decisions (winrate._rows), `seat` the person's seat, `count` the players dealt in, `saw` 1 when they saw the flop."""
    out = empty()
    out.update(preflop_lines(rows, seat))
    out.update(flop_lines(rows, seat, count, saw))
    out["last_in"] = last_in(rows, seat)
    return out


# ---------------------------------------------------------------- the rows the page shows
# (id, family, group, label, chance test, taken test, SQL of the hands taken, phrase, "all the others", one-line definition)
# The tests take one group of hands as a dict of the grouped columns (see outliers.FAMILY_COLUMNS) and say whether the chance came up and whether the line was taken there.
BLINDS = ("SB", "BB", "SB/BTN")


def _row(rid, fam, group, label, chance, taken, sql, phrase, others, text):
    return {"id": rid, "family": fam, "group": group, "label": label, "chance": chance, "taken": taken, "sql": sql, "phrase": phrase, "others": others, "text": text}


ROWS = [
    _row("pf_open_raise", "pf", "First action before the flop", "Open-raise", lambda g: g["pf_open"] != "", lambda g: g["pf_open"] == "raise", "pf_open = 'raise'",
         "In the hands where you open-raised", "all your other hands",
         "Open-raise: your first action was a raise, with every player before you folded (no call and no raise yet). Chances: hands where you were first to enter the pot."),
    _row("pf_limp", "pf", "First action before the flop", "Limp", lambda g: g["pf_limp"] != "", lambda g: g["pf_limp"] == "call", "pf_limp = 'call'",
         "In the hands where you limped", "all your other hands",
         "Limp: your first action was a call with no raise before it (first in or behind other limpers). Chances: hands where you had something to call and no raise had been made."),
    _row("pf_cold_call", "pf", "First action before the flop", "Cold-call a raise", lambda g: g["pf_cold"] != "", lambda g: g["pf_cold"] == "call", "pf_cold = 'call'",
         "In the hands where you cold-called a raise", "all your other hands",
         "Cold-call: your first action was a call facing at least one raise, from a seat that is not a blind. Chances: such hands."),
    _row("pf_3bet", "pf", "First action before the flop", "3-bet", lambda g: g["three_bet_chance"] == 1, lambda g: g["three_bet"] == 1, "three_bet = 1",
         "In the hands where you 3-bet", "all your other hands",
         "3-bet: you raised after exactly one raise by another player and with no raise of your own yet (the site's definition, as in the headline). Chances: hands where you faced exactly that."),
    _row("pf_squeeze", "pf", "First action before the flop", "Squeeze", lambda g: g["pf_sq"] != "", lambda g: g["pf_sq"] == "raise", "pf_sq = 'raise'",
         "In the hands where you squeezed", "all your other hands",
         "Squeeze: your first action was a raise facing exactly one raise and at least one call after it. Chances: hands where you faced exactly that."),
    _row("pf_call_3bet", "pf", "After opening and meeting a 3-bet", "Call a 3-bet", lambda g: g["pf_vs3"] != "", lambda g: g["pf_vs3"] == "call", "pf_vs3 = 'call'",
         "In the hands where you called a 3-bet", "all your other hands",
         "Call a 3-bet: you raised with no raise before you, and your next action came after exactly one more raise; you called. Chances: those hands."),
    _row("pf_fold_3bet", "pf", "After opening and meeting a 3-bet", "Fold to a 3-bet", lambda g: g["pf_vs3"] != "", lambda g: g["pf_vs3"] == "fold", "pf_vs3 = 'fold'",
         "In the hands where you folded to a 3-bet", "all your other hands", "Fold to a 3-bet: the same chances as above; you folded."),
    _row("pf_4bet", "pf", "After opening and meeting a 3-bet", "4-bet or more", lambda g: g["pf_four"] != "", lambda g: g["pf_four"] == "raise", "pf_four = 'raise'",
         "In the hands where you made a 4-bet or more", "all your other hands",
         "4-bet or more: you raised when two or more raises had come before your first action, or raised in answer to a 3-bet of your own opening raise. Chances: hands where either came up."),
    _row("pf_fold", "pf", "Folds and the big blind", "Fold", lambda g: g["pf_action"] not in ("check", "none"), lambda g: g["pf_action"] == "fold", "pf_action = 'fold'",
         "In the hands where you folded before the flop", "all your other hands",
         "Fold: your first action was a fold. Chances: hands where you had something to call or raise to (not the big blind's free check)."),
    _row("pf_walk", "pf", "Folds and the big blind", "Walk (everyone folded to your big blind)", lambda g: g["position"] == "BB", lambda g: g["pf_action"] == "none" and g["position"] == "BB",
         "pf_action = 'none' AND position = 'BB'", "In the hands where everyone folded to your big blind", "all your other hands",
         "Walk: you were the big blind and every other player folded, so you had no decision. Chances: hands where you were the big blind."),
    _row("pf_bb_check", "pf", "Folds and the big blind", "Checked the big-blind option", lambda g: g["position"] == "BB", lambda g: g["pf_action"] == "check" and g["position"] == "BB", "pf_action = 'check' AND position = 'BB'",
         "In the hands where you checked your big blind", "all your other hands",
         "Big-blind check: you were the big blind, nobody raised, and you checked. Chances: hands where you were the big blind."),
    _row("fl_cbet", "fl", "As the pre-flop aggressor", "Continuation bet made", lambda g: g["fl_cbet"] != "", lambda g: g["fl_cbet"] == "bet", "fl_cbet = 'bet'",
         "In the hands where you made a continuation bet", "all your other hands",
         "Continuation bet: you made the last raise before the flop, and your first flop action, with nothing to call, was a bet. Chances: hands where you were that player and had that decision."),
    _row("fl_cbet_check", "fl", "As the pre-flop aggressor", "Continuation bet checked", lambda g: g["fl_cbet"] != "", lambda g: g["fl_cbet"] == "check", "fl_cbet = 'check'",
         "In the hands where you checked as the pre-flop aggressor", "all your other hands", "The same chances as the continuation bet; your first flop action was a check."),
    _row("tn_barrel", "fl", "As the pre-flop aggressor", "Second barrel made (turn)", lambda g: g["tn_barrel"] != "", lambda g: g["tn_barrel"] == "bet", "tn_barrel = 'bet'",
         "In the hands where you bet the turn after a continuation bet", "all your other hands",
         "Second barrel: you made a continuation bet, and your first turn action, with nothing to call, was a bet. Chances: hands where you made a continuation bet and had that turn decision."),
    _row("tn_barrel_check", "fl", "As the pre-flop aggressor", "Second barrel given up (turn)", lambda g: g["tn_barrel"] != "", lambda g: g["tn_barrel"] == "check", "tn_barrel = 'check'",
         "In the hands where you checked the turn after a continuation bet", "all your other hands", "The same chances as the second barrel; your first turn action was a check."),
    _row("fl_vs_cbet_fold", "fl", "Facing a continuation bet", "Folded", lambda g: g["fl_vs_cbet"] != "", lambda g: g["fl_vs_cbet"] == "fold", "fl_vs_cbet = 'fold'",
         "In the hands where you folded to a continuation bet", "all your other hands",
         "Facing a continuation bet: another player who made the last raise before the flop made the first bet on the flop. Your first action after it: fold, call or raise."),
    _row("fl_vs_cbet_call", "fl", "Facing a continuation bet", "Called", lambda g: g["fl_vs_cbet"] != "", lambda g: g["fl_vs_cbet"] == "call", "fl_vs_cbet = 'call'",
         "In the hands where you called a continuation bet", "all your other hands", "The same chances; you called."),
    _row("fl_vs_cbet_raise", "fl", "Facing a continuation bet", "Raised", lambda g: g["fl_vs_cbet"] != "", lambda g: g["fl_vs_cbet"] == "raise", "fl_vs_cbet = 'raise'",
         "In the hands where you raised a continuation bet", "all your other hands", "The same chances; you raised."),
    _row("fl_probe_bet", "fl", "As a caller when checked to", "Bet (probe or stab)", lambda g: g["fl_probe"] != "", lambda g: g["fl_probe"] == "bet", "fl_probe = 'bet'",
         "In the hands where you bet after the pre-flop aggressor checked", "all your other hands",
         "Probe or stab: you were not the pre-flop aggressor, the aggressor checked before you and nothing was bet; you bet. Chances: hands where that was your decision."),
    _row("fl_probe_check", "fl", "As a caller when checked to", "Checked", lambda g: g["fl_probe"] != "", lambda g: g["fl_probe"] == "check", "fl_probe = 'check'",
         "In the hands where you checked after the pre-flop aggressor checked", "all your other hands", "The same chances; you checked."),
    _row("fl_xr_raise", "fl", "After checking and facing a bet", "Check-raise made", lambda g: g["fl_xr"] != "", lambda g: g["fl_xr"] == "raise", "fl_xr = 'raise'",
         "In the hands where you check-raised on the flop", "all your other hands",
         "Check-raise: your first flop action was a check, another player then bet, and your next action was a raise. Chances: hands where you checked and then faced a bet."),
    _row("fl_xr_call", "fl", "After checking and facing a bet", "Check-call", lambda g: g["fl_xr"] != "", lambda g: g["fl_xr"] == "call", "fl_xr = 'call'",
         "In the hands where you checked and called on the flop", "all your other hands", "The same chances; you called."),
    _row("fl_xr_fold", "fl", "After checking and facing a bet", "Check-fold", lambda g: g["fl_xr"] != "", lambda g: g["fl_xr"] == "fold", "fl_xr = 'fold'",
         "In the hands where you checked and folded on the flop", "all your other hands", "The same chances; you folded."),
    _row("fl_donk_bet", "fl", "Acting before the pre-flop aggressor", "Donk bet", lambda g: g["fl_donk"] != "", lambda g: g["fl_donk"] == "bet", "fl_donk = 'bet'",
         "In the hands where you bet into the pre-flop aggressor", "all your other hands",
         "Donk bet: you were not the pre-flop aggressor, you acted before the aggressor on the flop with nothing to call, and you bet. Chances: hands where that was your decision."),
    _row("fl_donk_check", "fl", "Acting before the pre-flop aggressor", "Checked", lambda g: g["fl_donk"] != "", lambda g: g["fl_donk"] == "check", "fl_donk = 'check'",
         "In the hands where you checked to the pre-flop aggressor", "all your other hands", "The same chances; you checked."),
]
NOT_COMPARED = frozenset(("pf_fold", "pf_walk", "pf_bb_check", "pf_fold_3bet", "fl_vs_cbet_fold", "fl_xr_fold"))      # a fold, a walk or a free check ends the hand: shown, never marked
BY_ID = {r["id"]: r for r in ROWS}
LINE_SQL = {r["id"]: r["sql"] for r in ROWS}
LINE_IDS = tuple(LINE_SQL)
FAMILY_COLUMNS = {"pf": ("pf_open", "pf_limp", "pf_cold", "three_bet_chance", "three_bet", "pf_sq", "pf_vs3", "pf_four", "pf_action"),
                  "fl": ("fl_cbet", "tn_barrel", "fl_vs_cbet", "fl_probe", "fl_donk", "fl_xr")}
FAMILY_TITLE = {"pf": "Pre-flop action", "fl": "Flop action"}
