"""Players: per-player results and tendencies across every recorded hand (docs/PLAYERS_SPEC.md).

A player is one name on one source (a site, this site's own play, or one anonymised import); a bot is a player too, one per profile
("Maniac bots"). `hand_players` holds one row per seat of every finished hand. It is written when a hand is recorded and back-filled
for older hands from their stored records, by the same function (`fill_hand`), so the two cannot disagree.

Every statistic is a pure function of the stored `hand_players`, `hands` and `actions` rows, reusing the hero statistics' own
definitions (`played._facts`). Nothing here claims anything about a real person: results are "in the hands recorded here".
Names are never sent anywhere. A player's name can be hidden (an alias is shown and exported instead) or deleted from the database
(the stored records are rewritten to the alias, which changes their digests).
"""
import csv
import hashlib
import io
import json
import math
import re
import sqlite3
import threading
from datetime import datetime, timezone

from . import played as played_module
from .hands import HandError, replay

THIN_BELOW = 200                  # under this many hands a player's rates are marked "thin sample"
LABEL_FROM = 50                   # under this many hands no style label is given
STYLE_MIN_HANDS = 200             # "Play against this player's style" needs this many hands
BLUFF_MIN = 10                    # river bets/raises shown down needed before bluffing is read from them
FOLD_MIN = 30                     # chances to fold to a bet needed before stubbornness is read from them
MAX_ROWS = 3000                   # players listed in one answer
MAX_NOTE = 2000
MAX_TAGS = 12
TAG = re.compile(r"[a-z0-9][a-z0-9 _-]{0,23}")
CARD = re.compile(r"[2-9TJQKA][shdc]")
BOT_SUFFIX = " bots"
AGGRESSIVE = played_module.AGGRESSIVE
POSTFLOP = played_module.POSTFLOP

STYLE_RULES = [
    ("nit", "VPIP under 12%."),
    ("maniac", "VPIP 40% or more, and preflop raise 25% or more (or aggression factor 3 or more)."),
    ("calling station", "VPIP 28% or more, preflop raise 10% or less, and aggression factor under 1.5 (or none)."),
    ("loose-aggressive", "Any other VPIP of 28% or more."),
    ("tight-aggressive", "VPIP 12% to under 28%, preflop raise at least 60% of VPIP, and aggression factor 1 or more (or none)."),
    ("tight-passive", "Any other VPIP from 12% to under 28%."),
]

DEFINITIONS = [
    ("Who a player is", "One name on one source: a site named in the import, this site's own play (your name), or one anonymised import. The same name on two sources is two players until you merge them. "
     "A bot is one player per profile ('Maniac bots'); its hands are the hands of every seat that profile played, so a hand with three of them counts three times for the group."),
    ("Hands, net bb, bb/100", "Hands is the number of recorded hands the player was dealt into. Net bb is the sum of the player's result in each hand divided by that hand's big blind; bb/100 is net bb times 100 divided by hands. "
     "Imported hands: the importing player's own result is after rake as the text gave it; every other player's result is what the table paid, before any rake, because rake per player is not in the text."),
    ("Standard error of bb/100", "The standard deviation of the per-hand results (sample, n minus 1) divided by the square root of the hands, times 100. The range shown is 1.96 times that either side of bb/100. "
     "It assumes hands are independent and says how noisy the number is, not how good the player is."),
    ("VPIP, PFR, 3-bet, aggression, fold to bet, c-bet, showdown", "Exactly the definitions of the results view (see 'How these are counted' there), counted for this player's seat instead of yours."),
    ("Fold to 3-bet", "Of the hands where the player made the first raise before the flop and then another player raised, and the player had to act again, the share where the player folded."),
    ("Fold to c-bet (heads-up only)", "In two-player hands where the other player's last action before the flop was the last bet or raise and who then bet or went all in first on the flop (a c-bet by the results view's definition), "
     "of the player's decisions facing it, the share that were folds."),
    ("All-in rate", "The share of the player's hands where the player put the last chip in at any point."),
    ("Average bet size", "Over the player's opening bets and all-ins on the flop, turn and river (nothing to call), the bet as a percent of the pot before it. Raises are not counted: a raise-to depends on the bets before it."),
    ("Won at showdown", "Of the hands where the player's hand was shown down, the share where the player won chips."),
    ("Head-to-head", "Counted in hands where both players were dealt in. If both hands were shown down, the chips that moved between them are the smaller of the winner's gain and the loser's loss (the most that could have moved directly; "
     "money from other players is not credited). If neither was shown down and one player folded last, the other collected the pot and won chips, the chips that moved are the smaller of the winner's gain and the folder's loss. "
     "Hands that fit neither case count as hands together and move nothing."),
    ("Style label", "A rule on VPIP, preflop raise and aggression factor (thresholds below). No label under %d hands; under %d hands every rate is marked 'thin sample'." % (LABEL_FROM, THIN_BELOW)),
]


def _stamp():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def has_tables(conn) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='hand_players'").fetchone() is not None


# ---------- who is who ----------
def identity(meta, name, is_hero, session_id):
    """(key scope, name, source shown, is_bot, bot profile) of one seat of a stored hand."""
    kind = meta.get("kind")
    if kind == "import":
        if meta.get("anonymised") and not is_hero:
            return "anon:" + str(session_id), name, "Anonymised import", False, ""
        site = ((meta.get("origin") or {}).get("site") or "Imported").strip()[:40] or "Imported"
        return "site:" + site, name, site, False, ""
    if is_hero:
        return "local", name, "Play tab", False, ""
    profile = name.partition(" · ")[2].strip() if " · " in name else ""
    profile = (profile or str((meta.get("opponent") or {}).get("label") or "Bots")).strip()[:40] or "Bots"
    return "bots", profile + BOT_SUFFIX, "Bots", True, profile


def _resolve(conn, scope, name, label, is_bot, profile, played_at):
    found = conn.execute("SELECT player_id FROM player_keys WHERE source = ? AND name = ?", (scope, name)).fetchone()
    if found:
        return found["player_id"]
    pid = conn.execute("SELECT COALESCE(MAX(id), 0) + 1 FROM players").fetchone()[0]
    conn.execute("INSERT INTO players (id, name, alias, hidden, first_seen, last_seen, notes, tags, source, is_bot, bot_profile, name_deleted)"
                 " VALUES (?,?,?,?,?,?, '', '', ?,?,?, 0)",
                 (pid, name, name if is_bot else f"Player {pid}", 0, played_at, played_at, label, int(is_bot), profile))
    conn.execute("INSERT INTO player_keys (source, name, player_id) VALUES (?,?,?)", (scope, name, pid))
    return pid


def fill_hand(conn, hand_id, outcome=None) -> bool:
    """(Re)write the hand_players rows of one stored hand from what is stored. The same function runs when a hand is recorded
    (with the replay it already has) and when older hands are back-filled (replaying the stored record). Returns False when
    the hand is not finished. Raises when the stored record cannot be replayed."""
    row = conn.execute("SELECT id, session_id, played_at, players, big_blind, status, result_chips, meta_json, record_json, record_z"
                       " FROM hands WHERE id = ?", (hand_id,)).fetchone()
    conn.execute("DELETE FROM hand_players WHERE hand_id = ?", (hand_id,))
    if row is None or row["status"] != "complete":
        return False
    meta = json.loads(row["meta_json"])
    record = json.loads(played_module.record_text(row))
    if outcome is None:
        outcome = replay(record, with_equity=False)
    if not outcome["complete"] or not outcome["summary"]:
        return False
    summary = outcome["summary"]
    payoffs = summary["payoffs"]
    shown = {h["name"] for h in summary.get("hands") or []}
    first = outcome["frames"][0]["players"]
    all_in = {f["actor"] for f in outcome["frames"] if f.get("decision") and f["decision"].get("all_in")}
    big = row["big_blind"] or 1
    hero = meta.get("hero")
    for seat, p in enumerate(record["players"]):
        name = p["name"]
        is_hero = name == hero
        result = row["result_chips"] if is_hero else int(payoffs.get(name, 0))
        scope, key, label, is_bot, profile = identity(meta, name, is_hero, row["session_id"])
        pid = _resolve(conn, scope, key, label, is_bot, profile, row["played_at"])
        cards = "".join(p.get("cards") or [])
        conn.execute("INSERT INTO hand_players (hand_id, seat, player_id, position, started_chips, result_chips, result_bb, went_to_showdown,"
                     " won_showdown, is_hero, is_bot, bot_profile, all_in, cards) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (hand_id, seat, pid, (first[seat].get("position") or "") if seat < len(first) else "", int(p["stack"]), result,
                      round(result / big, 4), int(name in shown), int(name in shown and result > 0), int(is_hero), int(is_bot), profile,
                      int(seat in all_in), cards if name in shown and CARD.fullmatch(cards[:2] or "x") and len(cards) % 2 == 0 else ""))
        conn.execute("UPDATE players SET first_seen = MIN(first_seen, ?), last_seen = MAX(last_seen, ?) WHERE id = ?",
                     (row["played_at"], row["played_at"], pid))
    return True


def fill_quietly(conn, hand_id, outcome=None):
    """fill_hand for the recorders: a failure here must never stop a hand being stored (the back-fill picks it up later)."""
    if not has_tables(conn):
        return False
    conn.execute("SAVEPOINT players_fill")
    try:
        done = fill_hand(conn, hand_id, outcome)
        conn.execute("RELEASE players_fill")
        return done
    except Exception:
        conn.execute("ROLLBACK TO players_fill")
        conn.execute("RELEASE players_fill")
        return False


def prune(conn):
    """Players with no hands left (after a delete) go, with their keys, notes and tags. A merge that points at one is forgotten."""
    if not has_tables(conn):
        return 0
    gone = [r[0] for r in conn.execute("SELECT id FROM players p WHERE NOT EXISTS (SELECT 1 FROM hand_players h WHERE h.player_id = p.id)")]
    for pid in gone:
        conn.execute("DELETE FROM players WHERE id = ?", (pid,))
    if gone:
        conn.execute("DELETE FROM player_merges")
    return len(gone)


def backfill(history, stop=None, skipped=None) -> dict:
    """Fill hand_players for every finished hand that has none, 40 hands per transaction. Safe to stop and start again: it only
    ever looks for hands without rows. Returns {filled, failed}."""
    skipped = skipped if skipped is not None else set()
    filled = failed = 0
    while not (stop and stop.is_set()):
        conn = history.connect(create=False)
        if conn is None:
            break
        try:
            if not has_tables(conn):
                break
            ids = [r[0] for r in conn.execute(
                "SELECT h.id FROM hands h WHERE h.status = 'complete' AND NOT EXISTS (SELECT 1 FROM hand_players p WHERE p.hand_id = h.id)"
                " ORDER BY h.played_at, h.id LIMIT ?", (40 + len(skipped),))]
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
                            if fill_hand(conn, hid):
                                filled += 1
                            else:
                                skipped.add(hid)
                                failed += 1
                            conn.execute("RELEASE one")
                        except Exception:
                            conn.execute("ROLLBACK TO one")
                            conn.execute("RELEASE one")
                            skipped.add(hid)
                            failed += 1
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
    return {"filled": filled, "failed": failed}


def counts(conn) -> dict:
    """Do the stored rows agree with `hands`? Every finished hand should have one row per seat."""
    if not has_tables(conn):
        return {"hands": 0, "filled": 0, "pending": 0, "rows": 0, "expected_rows": 0, "ok": True}
    hands = conn.execute("SELECT COUNT(*) FROM hands WHERE status = 'complete'").fetchone()[0]
    filled = conn.execute("SELECT COUNT(DISTINCT p.hand_id) FROM hand_players p JOIN hands h ON h.id = p.hand_id WHERE h.status = 'complete'").fetchone()[0]
    rows = conn.execute("SELECT COUNT(*) FROM hand_players").fetchone()[0]
    expected = conn.execute("SELECT COALESCE(SUM(h.players), 0) FROM hands h WHERE h.status = 'complete' AND EXISTS"
                            " (SELECT 1 FROM hand_players p WHERE p.hand_id = h.id)").fetchone()[0]
    return {"hands": hands, "filled": filled, "pending": hands - filled, "rows": rows, "expected_rows": expected,
            "ok": hands == filled and rows == expected}


# ---------- filters ----------
def _text(value, what, limit=60):
    if value in (None, ""):
        return None
    if type(value) is not str or len(value) > limit:
        raise HandError(f"{what} must be text of up to {limit} characters")
    return value.strip() or None


def check_filters(flt):
    flt = flt if isinstance(flt, dict) else {}
    out = {"who": flt.get("who") or "", "game": _text(flt.get("game"), "game"), "stakes": _text(flt.get("stakes"), "stakes"),
           "source": _text(flt.get("source"), "source"), "tag": _text(flt.get("tag"), "tag", 24), "search": _text(flt.get("search"), "search", 40),
           "kind": flt.get("kind") or "", "date_from": _text(flt.get("date_from"), "date", 10), "date_to": _text(flt.get("date_to"), "date", 10)}
    if out["who"] not in ("", "human", "bot"):
        raise HandError("who must be human or bot")
    if out["kind"] not in ("", "cash", "tournament"):
        raise HandError("kind must be cash or tournament")
    for key in ("date_from", "date_to"):
        if out[key] and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", out[key]):
            raise HandError("dates are written like 2025-03-01")
    minimum = flt.get("min_hands", 0)
    if type(minimum) is not int or not 0 <= minimum <= 100000:
        raise HandError("min_hands must be a whole number from 0 to 100000")
    out["min_hands"] = minimum
    size = flt.get("table_size")
    if size not in (None, "") and (type(size) is not int or not 2 <= size <= 10):
        raise HandError("table_size must be from 2 to 10")
    out["table_size"] = size or None
    return out


def stakes_label(small, big, meta):
    if meta.get("unit") == "cents":
        sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get(meta.get("currency") or "", "")
        money = lambda v: f"{sym}{v / 100:.2f}" + ("" if sym else f" {meta.get('currency') or ''}".rstrip())
        return f"{money(small)}/{money(big)}"
    return f"{small}/{big}" + (" chips" if meta.get("tournament") else "")


# ---------- reading the rows ----------
def _chunks(items, size=400):
    items = list(items)
    for i in range(0, len(items), size):
        yield items[i:i + size]


def collect(conn, flt=None, player_ids=None, hand_ids=None):
    """Every hand_players row (as a dict) that fits the filters, with its hand's facts and the seat's own counted facts. Returns
    (rows, actions_by_hand). Finished hands only, and hands played with the cards up (study) are left out, as in the results view."""
    flt = flt or check_filters({})
    if not has_tables(conn):
        return [], {}
    where, args = ["h.status = 'complete'", "h.cards_up = 0"], []
    if flt["game"]:
        where.append("h.game = ?"); args.append(flt["game"])
    if flt["date_from"]:
        where.append("substr(h.played_at, 1, 10) >= ?"); args.append(flt["date_from"])
    if flt["date_to"]:
        where.append("substr(h.played_at, 1, 10) <= ?"); args.append(flt["date_to"])
    if flt["table_size"]:
        where.append("h.players = ?"); args.append(flt["table_size"])
    if player_ids is not None:
        player_ids = list(player_ids)
        if not player_ids:
            return [], {}
        where.append("p.player_id IN (%s)" % ",".join("?" * len(player_ids))); args += player_ids
    if hand_ids is not None:
        hand_ids = list(hand_ids)
        if not hand_ids:
            return [], {}
        where.append("p.hand_id IN (%s)" % ",".join("?" * len(hand_ids))); args += hand_ids
    sql = ("SELECT p.*, h.played_at, h.game, h.players AS table_size, h.small_blind, h.big_blind, h.session_id, h.seq, h.source AS kind, h.meta_json"
           " FROM hand_players p JOIN hands h ON h.id = p.hand_id WHERE " + " AND ".join(where) + " ORDER BY h.played_at, h.session_id, h.seq, h.id, p.seat")
    rows, meta_of = [], {}
    for r in conn.execute(sql, args):
        r = dict(r)
        hid = r["hand_id"]
        if hid not in meta_of:
            m = json.loads(r["meta_json"])
            meta_of[hid] = {"tournament": bool(m.get("tournament")), "label": stakes_label(r["small_blind"], r["big_blind"], m),
                            "unit": m.get("unit", "chips")}
        info = meta_of[hid]
        del r["meta_json"]
        r["tournament"], r["stakes"], r["unit"] = info["tournament"], info["label"], info["unit"]
        if flt["stakes"] and r["stakes"] != flt["stakes"]:
            continue
        if flt["kind"] and (r["tournament"] != (flt["kind"] == "tournament")):
            continue
        rows.append(r)
    acts = {}
    ids = sorted({r["hand_id"] for r in rows})
    for part in _chunks(ids):
        for a in conn.execute("SELECT * FROM actions WHERE hand_id IN (%s) ORDER BY hand_id, idx" % ",".join("?" * len(part)), part):
            acts.setdefault(a["hand_id"], []).append(dict(a))
    for r in rows:
        r["facts"] = seat_facts(r, acts.get(r["hand_id"], []))
    return rows, acts


def seat_facts(row, acts):
    """The counted facts of one seat of one hand: the results view's own (played._facts, with this seat as 'you') plus the ones only
    other players need (fold to 3-bet, fold to c-bet, bet sizes)."""
    seat, board = row["seat"], played_module._board_game(row["game"])
    hand = {"players": row["table_size"]}
    mine = [dict(a, is_hero=int(a["seat"] == seat)) for a in acts] if board else []
    facts = played_module._facts(hand, mine)
    facts.update(three_bet_fold_chance=False, three_bet_fold=False, cbet_fold_chance=False, cbet_fold=False, sizes={s: [] for s in POSTFLOP})
    if not board:
        return facts
    pre = [a for a in mine if a["street"] == "Preflop"]
    raises, opened, pending, done = 0, False, False, False
    for a in pre:
        if a["is_hero"]:
            if not opened and raises == 0 and a["action"] in AGGRESSIVE:
                opened = True
                raises = 1
            elif opened and pending and not done:
                facts["three_bet_fold_chance"], facts["three_bet_fold"], done = True, a["action"] == "fold", True
        elif a["action"] in AGGRESSIVE:
            raises += 1
            pending = pending or opened
    for a in mine:
        if a["is_hero"] and a["street"] in POSTFLOP and a["action"] in ("bet", "all-in") and a["to_call"] == 0 and a["pot_before"] > 0:
            facts["sizes"][a["street"]].append(a["amount"] * 100.0 / a["pot_before"])
    if row["table_size"] == 2 and acts:
        other = [dict(a, is_hero=int(a["seat"] != seat)) for a in acts]
        if played_module._facts(hand, other)["cbet"]:
            flop = [a for a in acts if a["street"] == "Flop"]
            bet_at = next((a["idx"] for a in flop if a["seat"] != seat), None)
            reply = next((a for a in flop if a["seat"] == seat and bet_at is not None and a["idx"] > bet_at and a["to_call"] > 0), None)
            if reply is not None:
                facts["cbet_fold_chance"], facts["cbet_fold"] = True, reply["action"] == "fold"
    return facts


# ---------- the numbers ----------
def _sd(values):
    n = len(values)
    if n < 2:
        return None
    mean = sum(values) / n
    return math.sqrt(sum((v - mean) ** 2 for v in values) / (n - 1))


def _share(count, total):
    return played_module._share(count, total)


def _group(rows, key):
    out = {}
    for r in rows:
        out.setdefault(key(r), []).append(r)
    return out


def style_of(hands, vpip, pfr, factor, bets):
    """The rule-based label (STYLE_RULES). None under LABEL_FROM hands or when VPIP or PFR cannot be worked out."""
    if hands < LABEL_FROM:
        return {"label": None, "reason": f"No style label under {LABEL_FROM} hands ({hands} recorded)."}
    if vpip is None or pfr is None:
        return {"label": None, "reason": "No preflop decisions recorded, so no style label."}
    af = factor if factor is not None else (None if not bets else 99.0)
    if vpip < 12:
        label = "nit"
    elif vpip >= 40 and (pfr >= 25 or (af is not None and af >= 3)):
        label = "maniac"
    elif vpip >= 28 and pfr <= 10 and (af is None or af < 1.5):
        label = "calling station"
    elif vpip >= 28:
        label = "loose-aggressive"
    elif pfr >= 0.6 * vpip and (af is None or af >= 1):
        label = "tight-aggressive"
    else:
        label = "tight-passive"
    return {"label": label, "reason": None}


def summarise(rows, detail=False):
    """The statistics of one player's rows (see DEFINITIONS). Every figure carries its own sample size."""
    n = len(rows)
    results = [r["result_bb"] for r in rows]
    net = round(sum(results), 4)
    facts = [r["facts"] for r in rows]
    deciding = [f for f in facts if f["decided_preflop"]]
    chances3 = [f for f in facts if f["three_bet_chance"]]
    fold3 = [f for f in facts if f["three_bet_fold_chance"]]
    cbets = [f for f in facts if f["cbet_chance"]]
    cfold = [f for f in facts if f["cbet_fold_chance"]]
    streets = {s: [sum(f["streets"][s][0] for f in facts), sum(f["streets"][s][1] for f in facts)] for s in POSTFLOP}
    bets, calls = sum(v[0] for v in streets.values()), sum(v[1] for v in streets.values())
    seen = [r for r in rows if r["went_to_showdown"]]
    factor = lambda b, c: round(b / c, 2) if c else None
    sd = _sd(results)
    se = round(sd / math.sqrt(n) * 100, 2) if sd is not None and n else None
    out = {"hands": n, "net_bb": net, "bb_per_100": round(net * 100 / n, 2) if n else None,
           "bb_per_100_se": se, "bb_per_100_range": [round(net * 100 / n - 1.96 * se, 1), round(net * 100 / n + 1.96 * se, 1)] if se is not None else None,
           "vpip": _share(sum(f["vpip"] for f in deciding), len(deciding)), "pfr": _share(sum(f["pfr"] for f in deciding), len(deciding)),
           "three_bet": _share(sum(f["three_bet"] for f in chances3), len(chances3)),
           "fold_to_three_bet": _share(sum(f["three_bet_fold"] for f in fold3), len(fold3)),
           "cbet": _share(sum(f["cbet"] for f in cbets), len(cbets)), "fold_to_cbet": _share(sum(f["cbet_fold"] for f in cfold), len(cfold)),
           "fold_to_bet": _share(sum(f["folds"] for f in facts), sum(f["fold_chances"] for f in facts)),
           "aggression": {"bets_raises": bets, "calls": calls, "factor": factor(bets, calls)},
           "aggression_by_street": {s: {"bets_raises": v[0], "calls": v[1], "factor": factor(*v)} for s, v in streets.items()},
           "went_to_showdown": _share(len(seen), n), "won_at_showdown": _share(sum(r["won_showdown"] for r in seen), len(seen)),
           "all_in": _share(sum(r["all_in"] for r in rows), n),
           "avg_bet_pct": {s: {"bets": len(sizes), "pct": round(sum(sizes) / len(sizes), 1) if sizes else None}
                           for s in POSTFLOP for sizes in [[x for f in facts for x in f["sizes"][s]]]},
           "thin": n < THIN_BELOW, "thin_below": THIN_BELOW}
    river = [(r, r["facts"]) for r in seen if r["facts"]["streets"]["River"][0] > 0]
    out["river_bet_showdowns"] = {"n": len(river), "lost": sum(1 for r, _ in river if not r["won_showdown"])}
    out["style"] = style_of(n, out["vpip"]["pct"], out["pfr"]["pct"], out["aggression"]["factor"], bets)
    if detail:
        def split(key, name=None):
            return sorted(({"label": k, "hands": len(g), "net_bb": round(sum(x["result_bb"] for x in g), 2),
                            "bb_per_100": round(sum(x["result_bb"] for x in g) * 100 / len(g), 1)} for k, g in _group(rows, key).items()),
                          key=lambda d: (-d["hands"], d["label"]))
        out["by_game"] = split(lambda r: played_module._game_name(r["game"]))
        out["by_stakes"] = split(lambda r: r["stakes"])
        out["by_table_size"] = split(lambda r: f"{r['table_size']}-handed")
        out["by_kind"] = split(lambda r: "Tournament" if r["tournament"] else "Cash")
        positions = []
        for k, g in _group([r for r in rows if r["position"]], lambda r: r["position"]).items():
            d = [x["facts"] for x in g if x["facts"]["decided_preflop"]]
            positions.append({"position": k, "hands": len(g), "net_bb": round(sum(x["result_bb"] for x in g), 2),
                              "vpip": _share(sum(f["vpip"] for f in d), len(d)), "pfr": _share(sum(f["pfr"] for f in d), len(d))})
        out["positions"] = sorted(positions, key=lambda d: (-d["hands"], d["position"]))
    return out


def thresholds():
    return {"thin_below": THIN_BELOW, "label_from": LABEL_FROM, "style_rules": [{"label": a, "rule": b} for a, b in STYLE_RULES],
            "style_min_hands": STYLE_MIN_HANDS}


def hidden_note():
    return "Results are in the hands recorded here. They say nothing about anyone's real profitability or skill."


# ---------- players ----------
def _player(conn, pid):
    if type(pid) is not int or isinstance(pid, bool):
        raise HandError("Unknown player")
    row = conn.execute("SELECT * FROM players WHERE id = ?", (pid,)).fetchone()
    if row is None:
        raise HandError("Unknown player")
    return row


def shown_name(p):
    """The name to show: the alias when hidden. A player whose name was deleted holds only the alias."""
    return p["alias"] if p["hidden"] or p["name_deleted"] else p["name"]


def public(p):
    return {"id": p["id"], "name": shown_name(p), "hidden": bool(p["hidden"]), "name_deleted": bool(p["name_deleted"]), "source": p["source"],
            "is_bot": bool(p["is_bot"]), "bot_profile": p["bot_profile"], "first_seen": p["first_seen"], "last_seen": p["last_seen"],
            "tags": [t for t in p["tags"].split(",") if t], "notes": p["notes"]}


def normalise_tags(value):
    if value is None:
        return ""
    items = value if type(value) is list else [t for t in str(value).split(",")] if type(value) is str else None
    if items is None:
        raise HandError("tags must be text or a list of text")
    out = []
    for t in items:
        if type(t) is not str:
            raise HandError("tags must be text")
        t = re.sub(r"\s+", " ", t.strip().lower())
        if not t:
            continue
        if not TAG.fullmatch(t):
            raise HandError("A tag is up to 24 letters, digits, spaces, dashes or underscores")
        if t not in out:
            out.append(t)
    if len(out) > MAX_TAGS:
        raise HandError(f"At most {MAX_TAGS} tags")
    return ",".join(out)


def listing(conn, flt=None):
    """The Players table: one row per player with the figures that fit the filters, and what the filter boxes offer."""
    flt = check_filters(flt)
    rows, _ = collect(conn, flt)
    people = {p["id"]: p for p in conn.execute("SELECT * FROM players")} if has_tables(conn) else {}
    options = {"games": {}, "stakes": {}, "sources": {}, "tags": {}}
    everything = rows if not any(v for k, v in flt.items() if k != "min_hands") else (collect(conn, check_filters({}))[0] if has_tables(conn) else [])
    for r in everything:
        options["games"][r["game"]] = played_module._game_name(r["game"])
        options["stakes"][r["stakes"]] = r["stakes"]
    for p in people.values():
        options["sources"][p["source"]] = p["source"]
        for t in p["tags"].split(","):
            if t:
                options["tags"][t] = t
    out = []
    for pid, mine in _group(rows, lambda r: r["player_id"]).items():
        p = people.get(pid)
        if p is None or len(mine) < flt["min_hands"]:
            continue
        if flt["who"] and bool(p["is_bot"]) != (flt["who"] == "bot"):
            continue
        if flt["source"] and p["source"] != flt["source"]:
            continue
        if flt["tag"] and flt["tag"] not in p["tags"].split(","):
            continue
        if flt["search"]:
            q = flt["search"].lower()
            if q not in p["alias"].lower() and (p["hidden"] or p["name_deleted"] or q not in p["name"].lower()):
                continue
        s = summarise(mine)
        out.append({**public(p), "hands": s["hands"], "net_bb": s["net_bb"], "bb_per_100": s["bb_per_100"], "vpip": s["vpip"], "pfr": s["pfr"],
                    "aggression_factor": s["aggression"]["factor"], "went_to_showdown": s["went_to_showdown"], "style": s["style"]["label"],
                    "thin": s["thin"], "is_hero": any(r["is_hero"] for r in mine), "notes": ""})
    out.sort(key=lambda d: (-d["hands"], d["name"], d["id"]))
    return {"players": out[:MAX_ROWS], "total": len(out), "truncated": len(out) > MAX_ROWS, "filters": flt,
            "options": {k: [{"value": a, "label": b} for a, b in sorted(v.items(), key=lambda kv: kv[1])] for k, v in options.items()},
            "thresholds": thresholds(), "note": hidden_note(), "definitions": [{"name": a, "text": b} for a, b in DEFINITIONS]}


def _lines(rows, acts_of):
    """The line a seat took in a hand, street by street, from the stored decisions."""
    out = []
    for street in ("Preflop", *POSTFLOP):
        mine = [a for a in acts_of if a["seat"] == rows["seat"] and a["street"] == street]
        if mine:
            out.append(f"{street}: " + ", ".join(a["action"] + (f" {a['amount']}" if a["action"] in ("bet", "raise") and a["amount"] else "") for a in mine))
    return " · ".join(out)


# ---------- ranges from the hands a player has shown ----------
SHOWN_MIN = 30                    # shown-down Hold'em hands needed before a range is offered
SPOT_MIN = 15                     # shown hands needed in a comparable spot (same position group and line) before it is used
GROUPS = {"early": "Early position (UTG to MP)", "late": "Late position (HJ, CO, button)", "blinds": "The blinds (SB, BB)",
          "hu-btn": "Heads-up, small blind / button", "hu-bb": "Heads-up, big blind"}
LINES = {"open": "Opened the pot with a raise", "limp": "Limped in", "call": "Called a raise", "3bet": "Raised over a raise (3-bet)",
         "4bet": "Raised again (4-bet or more)", "check": "Checked the big blind"}
SHOWN_HONEST = "hands they folded are never seen, so this is narrower and stronger than their real range"


def position_group(position, table_size):
    """The position group of a seat: early, late, blinds, or the two heads-up seats. None when the position is unknown."""
    if table_size == 2:
        return "hu-btn" if position == "SB/BTN" else "hu-bb" if position == "BB" else None
    if position in ("UTG", "UTG1", "UTG2", "MP"):
        return "early"
    if position in ("HJ", "CO", "BTN"):
        return "late"
    if position in ("SB", "BB"):
        return "blinds"
    return None


def preflop_line(acts, seat):
    """The line of a seat before the flop, from its first voluntary action: open (a raise with none before it), limp (a call with
    none before it), call (a call of a raise), 3bet, 4bet (a raise after two or more raises), or check (the big blind checking)."""
    raises = 0
    for a in sorted((a for a in acts if a["street"] == "Preflop"), key=lambda a: a["idx"]):
        if a["seat"] == seat and a["action"] != "fold":
            if a["action"] in AGGRESSIVE:
                return "open" if raises == 0 else "3bet" if raises == 1 else "4bet"
            if a["action"] == "call":
                return "limp" if raises == 0 else "call"
            return "check"
        if a["seat"] == seat:
            return None
        if a["action"] in AGGRESSIVE:
            raises += 1
    return None


def shown_hands(rows, acts):
    """[{cls, group, line}] for the Hold'em hands a player showed down (the cards are known only for those)."""
    out = []
    for r in rows:
        if r["went_to_showdown"] and r["game"] == "nlhe" and len(r["cards"]) == 4:
            cls = played_module.hand_class([r["cards"][:2], r["cards"][2:]])
            if cls:
                out.append({"cls": cls, "group": position_group(r["position"], r["table_size"]),
                            "line": preflop_line(acts.get(r["hand_id"], []), r["seat"])})
    return out


def shown_options(shown):
    """What the page offers: how many shown hands there are, and how they split by position group and line."""
    n = len(shown)
    out = {"shown_hands": n, "min": SHOWN_MIN, "spot_min": SPOT_MIN, "available": n >= SHOWN_MIN}
    if n >= SHOWN_MIN:
        out["groups"] = [{"key": k, "label": GROUPS[k], "n": sum(1 for h in shown if h["group"] == k)} for k in GROUPS]
        out["lines"] = [{"key": k, "label": LINES[k], "n": sum(1 for h in shown if h["line"] == k)} for k in LINES]
    return out


def shown_range(name, shown, group=None, line=None, board=None, limit=None, cards=None):
    """A weighted Hold'em range from a player's shown hands. Comparable spots first: the same position group and line when at
    least SPOT_MIN shown hands match, else the group alone, else the line alone, else every shown hand. A hand class's weight is
    its count over the largest count (the most often shown class is 1). Capped to `limit` combos after the board by weight, and the
    stated hand is put back when `cards` is given. Raises ValueError under SHOWN_MIN shown hands."""
    from . import charts, solveengine, solvehand
    if len(shown) < SHOWN_MIN:
        raise ValueError(f"{name} has {len(shown)} shown-down Hold'em hand{'' if len(shown) == 1 else 's'} here; a range from shown hands "
                         f"needs at least {SHOWN_MIN}.")
    tiers = []
    if group and line:
        tiers.append((group, line))
    if group:
        tiers.append((group, None))
    if line:
        tiers.append((None, line))
    chosen, used = (None, None), shown
    for g, l in tiers:
        found = [h for h in shown if (g is None or h["group"] == g) and (l is None or h["line"] == l)]
        if len(found) >= SPOT_MIN:
            chosen, used = (g, l), found
            break
    wanted = ", ".join(x for x in (GROUPS.get(group), LINES.get(line)) if x)
    if chosen == (None, None):
        basis = (f"all {len(shown)} shown hands" if not wanted else
                 f"all {len(shown)} shown hands (fewer than {SPOT_MIN} matched: {wanted})")
    else:
        basis = ", ".join(x for x in (GROUPS.get(chosen[0]), LINES.get(chosen[1])) if x)
        if chosen != (group, line):
            basis += f" (fewer than {SPOT_MIN} matched {wanted})"
    counts = {}
    for h in used:
        counts[h["cls"]] = counts.get(h["cls"], 0) + 1
    top = max(counts.values())
    rng = {c: round(n / top, 4) for c, n in counts.items()}
    dropped = 0
    if limit is not None:
        rng, dropped = charts.cap_range(rng, board or [], max(1, limit - (1 if cards else 0)))
    if cards:
        rng = solvehand.force_hands(rng, cards)
    return {"available": True, "name": name, "shown_hands": len(shown), "used": len(used), "basis": basis,
            "group": chosen[0], "line": chosen[1], "range": rng, "classes": len(rng), "dropped": dropped,
            "label": f"{name}'s range from {len(used)} shown hands: {SHOWN_HONEST}.",
            "note": charts.left_out_note(dropped, limit) if limit is not None else "",
            "honest": f"Built only from hands {name} showed down in the hands recorded here: {SHOWN_HONEST}. Edit it before solving."}


def player_view(conn, pid, flt=None):
    flt = check_filters(flt)
    p = _player(conn, pid)
    rows, acts = collect(conn, flt, player_ids=[pid])
    s = summarise(rows, detail=True)
    series, cumulative = [], 0.0
    for i, r in enumerate(rows, 1):
        cumulative = round(cumulative + r["result_bb"], 4)
        series.append({"hand": i, "bb": r["result_bb"], "cumulative": cumulative, "session": r["session_id"], "id": r["hand_id"]})
    ref = lambda r: {"session": r["session_id"], "id": r["hand_id"], "n": r["seq"], "time": r["played_at"], "game": played_module._game_name(r["game"]),
                     "stakes": r["stakes"], "bb": r["result_bb"], "position": r["position"], "cards": r["cards"], "seat": r["seat"]}
    shown = [{**ref(r), "line": _lines(r, acts.get(r["hand_id"], []))} for r in reversed(rows) if r["went_to_showdown"] and r["cards"]][:40]
    classes = {}
    for r in rows:
        if r["went_to_showdown"] and r["game"] == "nlhe" and len(r["cards"]) == 4:
            cls = played_module.hand_class([r["cards"][:2], r["cards"][2:]])
            if cls:
                c = classes.setdefault(cls, {"n": 0, "net_bb": 0.0})
                c["n"] += 1
                c["net_bb"] = round(c["net_bb"] + r["result_bb"], 4)
    shown_options_ = shown_options(shown_hands(rows, acts))
    wins = sorted(rows, key=lambda r: (-r["result_bb"], r["played_at"]))[:5]
    losses = sorted(rows, key=lambda r: (r["result_bb"], r["played_at"]))[:5]
    me = bool(conn.execute("SELECT 1 FROM hand_players WHERE player_id = ? AND is_hero = 1 LIMIT 1", (pid,)).fetchone())
    return {"player": {**public(p), "is_hero": me}, "stats": s, "series": series, "shown": shown, "grid": {"classes": classes, "shown_hands": sum(c["n"] for c in classes.values())}, "shown_range": shown_options_,
            "biggest_wins": [ref(r) for r in wins if r["result_bb"] > 0], "biggest_losses": [ref(r) for r in losses if r["result_bb"] < 0],
            "recent": [ref(r) for r in reversed(rows[-20:])], "merge": last_merge(conn), "filters": flt,
            "thresholds": thresholds(), "note": hidden_note(), "definitions": [{"name": a, "text": b} for a, b in DEFINITIONS],
            "can_style": style_gate(s), "digest": hashlib.sha256(played_module.canonical({k: s[k] for k in ("hands", "net_bb", "vpip", "pfr")}).encode()).hexdigest()[:16]}


def brief(conn, pid):
    """The compact card of the replay viewer."""
    p = _player(conn, pid)
    rows, _ = collect(conn, None, player_ids=[pid])
    s = summarise(rows)
    return {"player": {k: v for k, v in public(p).items() if k != "notes"}, "note": p["notes"][:300], "hands": s["hands"], "vpip": s["vpip"], "pfr": s["pfr"],
            "aggression_factor": s["aggression"]["factor"], "net_bb": s["net_bb"], "bb_per_100": s["bb_per_100"], "style": s["style"],
            "thin": s["thin"], "thin_below": THIN_BELOW, "disclaimer": hidden_note()}


def leaderboard(conn, flt=None):
    flt = check_filters(flt)
    rows, _ = collect(conn, flt)
    people = {p["id"]: p for p in conn.execute("SELECT * FROM players")} if has_tables(conn) else {}
    out = []
    for pid, mine in _group(rows, lambda r: r["player_id"]).items():
        p = people.get(pid)
        if p is None or len(mine) < max(flt["min_hands"], 1):
            continue
        if flt["who"] and bool(p["is_bot"]) != (flt["who"] == "bot"):
            continue
        s = summarise(mine)
        out.append({**public(p), "notes": "", "hands": s["hands"], "net_bb": s["net_bb"], "bb_per_100": s["bb_per_100"], "se": s["bb_per_100_se"],
                    "range": s["bb_per_100_range"], "thin": s["thin"]})
    out.sort(key=lambda d: (-(d["bb_per_100"] if d["bb_per_100"] is not None else -1e9), -d["hands"], d["id"]))
    return {"rows": out[:MAX_ROWS], "total": len(out), "min_hands": flt["min_hands"], "filters": flt,
            "confidence": "SE is the standard error of bb/100 from the per-hand results (sample standard deviation over the square root of the hands, times 100); "
                          "the range is 1.96 SE either side. It assumes independent hands. A wide range means the number could be mostly luck. " + hidden_note()}


# ---------- head to head ----------
def hero_ids(conn):
    return [r[0] for r in conn.execute("SELECT DISTINCT player_id FROM hand_players WHERE is_hero = 1")] if has_tables(conn) else []


def head_to_head(conn, a, b, flt=None):
    flt = check_filters(flt)
    a_ids = hero_ids(conn) if a == "hero" else [a]
    if a != "hero":
        _player(conn, a)
    _player(conn, b)
    if b in a_ids:
        raise HandError("Choose two different players")
    a_rows, acts = collect(conn, flt, player_ids=a_ids)
    b_rows, acts_b = collect(conn, flt, player_ids=[b])
    acts.update(acts_b)
    a_by, b_by = _group(a_rows, lambda r: r["hand_id"]), _group(b_rows, lambda r: r["hand_id"])
    together = sorted(set(a_by) & set(b_by))
    moved, counted, hands_out, b_rows_together = 0.0, 0, [], []
    for hid in together:
        last = (acts.get(hid) or [None])[-1]
        for ra in a_by[hid]:
            for rb in b_by[hid]:
                if ra["seat"] == rb["seat"]:
                    continue
                big = ra["big_blind"] or 1
                got = None
                if ra["went_to_showdown"] and rb["went_to_showdown"]:
                    got = 0
                    if ra["result_chips"] > 0 > rb["result_chips"]:
                        got = min(ra["result_chips"], -rb["result_chips"])
                    elif rb["result_chips"] > 0 > ra["result_chips"]:
                        got = -min(rb["result_chips"], -ra["result_chips"])
                elif not any(x["went_to_showdown"] for x in a_by[hid] + b_by[hid]) and last is not None and last["action"] == "fold":
                    if last["seat"] == rb["seat"] and ra["result_chips"] > 0 > rb["result_chips"]:
                        got = min(ra["result_chips"], -rb["result_chips"])
                    elif last["seat"] == ra["seat"] and rb["result_chips"] > 0 > ra["result_chips"]:
                        got = -min(rb["result_chips"], -ra["result_chips"])
                if got is not None:
                    counted += 1
                    moved += got / big
        b_rows_together += b_by[hid]
    s_b = summarise(b_rows_together)
    pa, pb = (None if a == "hero" else _player(conn, a)), _player(conn, b)
    ref = lambda hid: {"session": b_by[hid][0]["session_id"], "id": hid, "n": b_by[hid][0]["seq"], "time": b_by[hid][0]["played_at"]}
    return {"a": {"id": a, "name": "You (every name you played under)" if a == "hero" else shown_name(pa)}, "b": {"id": b, "name": shown_name(pb)},
            "hands_together": len(together), "counted_hands": counted, "net_bb_a": round(moved, 2), "net_bb_b": round(-moved, 2),
            "tendencies": s_b, "recent": [ref(h) for h in reversed(together[-10:])], "filters": flt,
            "definition": next(t for n, t in DEFINITIONS if n == "Head-to-head"), "note": hidden_note(),
            "tendencies_note": "The other player's own rates in the %d hands that included you. They are not split by who acted against whom." % len(together)}


# ---------- changing players ----------
def set_notes(conn, pid, notes=None, tags=None):
    _player(conn, pid)
    if notes is not None:
        if type(notes) is not str or len(notes) > MAX_NOTE:
            raise HandError(f"Notes are text of up to {MAX_NOTE} characters")
        conn.execute("UPDATE players SET notes = ? WHERE id = ?", (notes, pid))
    if tags is not None:
        conn.execute("UPDATE players SET tags = ? WHERE id = ?", (normalise_tags(tags), pid))
    return public(_player(conn, pid))


def set_hidden(conn, pid, hidden):
    p = _player(conn, pid)
    if type(hidden) is not bool:
        raise HandError("hidden must be true or false")
    if p["is_bot"]:
        raise HandError("The lab's own bots have no names to hide")
    if hidden and conn.execute("SELECT 1 FROM hand_players WHERE player_id = ? AND is_hero = 1 LIMIT 1", (pid,)).fetchone():
        raise HandError("This is you: your own name cannot be hidden because your results, goals and leak finder are kept under it. Use Delete name to replace it with an alias instead.")
    if p["name_deleted"] and not hidden:
        raise HandError("This player's name was deleted from the database; only the alias is left")
    conn.execute("UPDATE players SET hidden = ? WHERE id = ?", (int(hidden), pid))
    return public(_player(conn, pid))


def _json_text(text):
    return json.dumps(text)[1:-1]


def rewrite_player(conn, pid, alias=None):
    """Rewrite every name this player answers to, in every stored record, to the alias. The records stay replayable; their digests change (they
    cover the names), and so do the stored Decision-maths results that were sampled from the digest, which are dropped to be worked out again."""
    p = _player(conn, pid)
    alias = alias or p["alias"]
    keys = {r["name"] for r in conn.execute("SELECT name FROM player_keys WHERE player_id = ?", (pid,))} | {p["name"]}
    rows = conn.execute("SELECT hand_id, seat FROM hand_players WHERE player_id = ? ORDER BY hand_id, seat", (pid,)).fetchall()
    changed = 0
    for hid, seats in _group(rows, lambda r: r["hand_id"]).items():
        h = conn.execute("SELECT id, session_id, seq, record_json, record_z, meta_json, opponent_profile FROM hands WHERE id = ?", (hid,)).fetchone()
        record, meta = json.loads(played_module.record_text(h)), json.loads(h["meta_json"])
        taken = {x["name"] for i, x in enumerate(record["players"]) if i not in {s["seat"] for s in seats}}
        mapping = {}
        for i, s in enumerate(seats):
            old = record["players"][s["seat"]]["name"]
            new = alias if i == 0 else f"{alias} ({i + 1})"
            while new in taken:
                new += " (b)"
            taken.add(new)
            mapping[old] = new
        for x in record["players"]:
            x["name"] = mapping.get(x["name"], x["name"])
        for x in record["actions"]:
            if x.get("player") in mapping:
                x["player"] = mapping[x["player"]]
        if meta.get("hero") in mapping:
            meta["hero"] = mapping[meta["hero"]]
        if isinstance(meta.get("opponent"), dict) and meta["opponent"].get("label") in mapping:
            meta["opponent"]["label"] = mapping[meta["opponent"]["label"]]
        digest = played_module.digest_of(record, meta)
        if conn.execute("SELECT 1 FROM hands WHERE record_digest = ? AND id <> ?", (digest, hid)).fetchone():
            digest = hashlib.sha256((digest + str(h["seq"]) + h["session_id"]).encode()).hexdigest()
        opponent = mapping.get(h["opponent_profile"], h["opponent_profile"])
        conn.execute("UPDATE hands SET record_json = '', record_z = ?, meta_json = ?, record_digest = ?, opponent_profile = ? WHERE id = ?",
                     (played_module.pack(played_module.canonical(record)), played_module.canonical(meta), digest, opponent, hid))
        conn.execute("DELETE FROM evaluations WHERE hand_id = ?", (hid,))
        changed += 1
    for old in keys:
        conn.execute("UPDATE sessions SET hero = ? WHERE hero = ?", (alias, old))
        for table, columns in (("solves", ("title", "inputs_json", "note")),):
            for col in columns:
                conn.execute(f"UPDATE {table} SET {col} = REPLACE({col}, ?, ?)", (_json_text(old) if col == "inputs_json" else old,
                                                                                    _json_text(alias) if col == "inputs_json" else alias))
        conn.execute("UPDATE imports SET report_json = REPLACE(report_json, ?, ?)", (_json_text(old), _json_text(alias)))
        conn.execute("UPDATE imports SET kept_text = REPLACE(kept_text, ?, ?) WHERE kept_text IS NOT NULL", (old, alias))
    return changed


def delete_name(conn, pid, confirmed):
    p = _player(conn, pid)
    if confirmed is not True:
        raise HandError("Confirm deleting the name first")
    if p["is_bot"]:
        raise HandError("The lab's own bots have no names to delete")
    if p["name_deleted"]:
        raise HandError("This player's name is already deleted")
    solves = conn.execute("SELECT COUNT(*) FROM solves WHERE substr(hand_ref, instr(hand_ref, '/') + 1) IN (SELECT hand_id FROM hand_players WHERE player_id = ?)",
                          (pid,)).fetchone()[0]
    changed = rewrite_player(conn, pid)
    conn.execute("DELETE FROM player_keys WHERE player_id = ?", (pid,))
    conn.execute("UPDATE players SET name = alias, name_deleted = 1 WHERE id = ?", (pid,))
    conn.execute("DELETE FROM player_merges")
    return {"player": public(_player(conn, pid)), "hands_rewritten": changed, "solves_with_name": solves}


def last_merge(conn):
    r = conn.execute("SELECT * FROM player_merges ORDER BY id DESC LIMIT 1").fetchone() if has_tables(conn) else None
    if r is None:
        return None
    absorbed = json.loads(r["absorbed_json"])
    return {"kept_id": r["kept_id"], "absorbed_alias": absorbed["player"]["alias"] if absorbed["player"]["hidden"] else absorbed["player"]["name"],
            "created": r["created"], "hands": len(absorbed["seats"])}


def merge(conn, keep, absorb):
    a, b = _player(conn, keep), _player(conn, absorb)
    if keep == absorb:
        raise HandError("Choose two different players")
    if a["is_bot"] != b["is_bot"]:
        raise HandError("A bot group cannot be merged with a person")
    if a["is_bot"]:
        raise HandError("Bot groups are one player per profile already")
    if a["name_deleted"] or b["name_deleted"]:
        raise HandError("A player whose name was deleted cannot be merged")
    seats = [[r["hand_id"], r["seat"]] for r in conn.execute("SELECT hand_id, seat FROM hand_players WHERE player_id = ?", (absorb,))]
    keys = [[r["source"], r["name"]] for r in conn.execute("SELECT source, name FROM player_keys WHERE player_id = ?", (absorb,))]
    before = {k: a[k] for k in ("notes", "tags", "hidden", "first_seen", "last_seen")}
    notes = a["notes"] if not b["notes"] or b["notes"] in a["notes"] else (a["notes"] + "\n" if a["notes"] else "") + b["notes"]
    tags = normalise_tags(a["tags"].split(",") + b["tags"].split(","))
    after = {"notes": notes[:MAX_NOTE], "tags": tags, "hidden": int(a["hidden"] or b["hidden"]), "first_seen": min(a["first_seen"], b["first_seen"]),
             "last_seen": max(a["last_seen"], b["last_seen"])}
    conn.execute("DELETE FROM player_merges")
    conn.execute("INSERT INTO player_merges (id, created, kept_id, absorbed_json, before_json, after_json) VALUES (1,?,?,?,?,?)",
                 (_stamp(), keep, played_module.canonical({"player": dict(b), "seats": seats, "keys": keys}), played_module.canonical(before),
                  played_module.canonical(after)))
    conn.execute("UPDATE hand_players SET player_id = ? WHERE player_id = ?", (keep, absorb))
    conn.execute("UPDATE player_keys SET player_id = ? WHERE player_id = ?", (keep, absorb))
    conn.execute("UPDATE players SET notes = ?, tags = ?, hidden = ?, first_seen = ?, last_seen = ? WHERE id = ?",
                 (after["notes"], after["tags"], after["hidden"], after["first_seen"], after["last_seen"], keep))
    conn.execute("DELETE FROM players WHERE id = ?", (absorb,))
    return public(_player(conn, keep))


def split(conn, pid):
    """Undo the last merge, if the player is the one that kept the others' hands. Only the last merge can be undone."""
    r = conn.execute("SELECT * FROM player_merges ORDER BY id DESC LIMIT 1").fetchone()
    if r is None or r["kept_id"] != pid:
        raise HandError("Only the most recent merge can be split again, and only from the player it was merged into")
    kept = _player(conn, pid)
    absorbed = json.loads(r["absorbed_json"])
    before, after = json.loads(r["before_json"]), json.loads(r["after_json"])
    p = absorbed["player"]
    conn.execute("INSERT INTO players (id, name, alias, hidden, first_seen, last_seen, notes, tags, source, is_bot, bot_profile, name_deleted)"
                 " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", tuple(p[k] for k in ("id", "name", "alias", "hidden", "first_seen", "last_seen", "notes", "tags",
                                                                          "source", "is_bot", "bot_profile", "name_deleted")))
    for hid, seat in absorbed["seats"]:
        conn.execute("UPDATE hand_players SET player_id = ? WHERE hand_id = ? AND seat = ?", (p["id"], hid, seat))
    for source, name in absorbed["keys"]:
        conn.execute("UPDATE player_keys SET player_id = ? WHERE source = ? AND name = ?", (p["id"], source, name))
    for k in ("notes", "tags", "hidden"):
        if kept[k] == after[k]:                              # unchanged since the merge: put back what it was
            conn.execute(f"UPDATE players SET {k} = ? WHERE id = ?", (before[k], pid))
    for who in (pid, p["id"]):
        lo, hi = conn.execute("SELECT MIN(h.played_at), MAX(h.played_at) FROM hand_players x JOIN hands h ON h.id = x.hand_id WHERE x.player_id = ?", (who,)).fetchone()
        if lo:
            conn.execute("UPDATE players SET first_seen = ?, last_seen = ? WHERE id = ?", (lo, hi, who))
    conn.execute("DELETE FROM player_merges")
    return {"kept": public(_player(conn, pid)), "restored": public(_player(conn, p["id"]))}


def pick_list(conn, exclude=None, who=""):
    """Players to choose from when merging: id and the shown name only."""
    out = []
    for p in conn.execute("SELECT * FROM players ORDER BY alias, id") if has_tables(conn) else []:
        if p["id"] == exclude or p["is_bot"] or p["name_deleted"]:
            continue
        out.append({"id": p["id"], "name": shown_name(p), "source": p["source"]})
    return out


# ---------- hiding names where hands are shown ----------
def hand_mapping(conn, hand_id, record):
    """{name in this stored record: alias} for the hidden players of one hand. Empty when none is hidden."""
    if conn is None or not has_tables(conn):
        return {}
    out = {}
    for r in conn.execute("SELECT p.seat, x.alias FROM hand_players p JOIN players x ON x.id = p.player_id WHERE p.hand_id = ? AND x.hidden = 1", (hand_id,)):
        if r["seat"] < len(record["players"]):
            out[record["players"][r["seat"]]["name"]] = r["alias"]
    taken = {x["name"] for x in record["players"]} - set(out)
    for old in list(out):
        while out[old] in taken:
            out[old] += " (b)"
        taken.add(out[old])
    return out


def apply_mapping(record, mapping):
    if not mapping:
        return record
    out = json.loads(json.dumps(record))
    for x in out["players"]:
        x["name"] = mapping.get(x["name"], x["name"])
    for x in out["actions"]:
        if x.get("player") in mapping:
            x["player"] = mapping[x["player"]]
    for key in ("mucked", "shown"):                  # private tables: names a record marks (hands.normalize)
        if isinstance(out.get(key), list):
            out[key] = [mapping.get(n, n) for n in out[key]]
    return out


def apply_to_played(meta, mapping):
    """The played block of a hand as shown: the hero's and the opponent's names go through the same mapping."""
    if not mapping:
        return meta
    out = json.loads(json.dumps(meta))
    if out.get("hero") in mapping:
        out["hero"] = mapping[out["hero"]]
    if isinstance(out.get("opponent"), dict) and out["opponent"].get("label") in mapping:
        out["opponent"]["label"] = mapping[out["opponent"]["label"]]
    return out


def name_mask(conn):
    """{every name a hidden player answers to: its alias}, for lists that show a name without a hand (session rows, labels)."""
    if conn is None or not has_tables(conn):
        return {}
    out = {}
    for r in conn.execute("SELECT k.name, p.alias FROM player_keys k JOIN players p ON p.id = k.player_id WHERE p.hidden = 1"):
        out[r["name"]] = r["alias"]
    for r in conn.execute("SELECT name, alias FROM players WHERE hidden = 1"):
        out.setdefault(r["name"], r["alias"])
    return out


def history_mask(history):
    conn = history.connect(create=False) if history is not None else None
    if conn is None:
        return {}
    try:
        return name_mask(conn)
    finally:
        conn.close()


# ---------- exports ----------
CSV_COLUMNS = ("id", "name", "alias", "source", "kind", "hands", "net_bb", "bb_per_100", "bb_per_100_se", "vpip_pct", "vpip_hands", "pfr_pct", "aggression_factor",
               "went_to_showdown_pct", "won_at_showdown_pct", "style", "thin_sample", "first_seen", "last_seen", "tags")


def players_csv(conn, flt=None) -> str:
    """One row per player. A hidden player's alias stands in for the name (and its notes are left out)."""
    flt = check_filters(flt)
    rows, _ = collect(conn, flt)
    people = {p["id"]: p for p in conn.execute("SELECT * FROM players")} if has_tables(conn) else {}
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(CSV_COLUMNS)
    for pid, mine in sorted(_group(rows, lambda r: r["player_id"]).items()):
        p = people.get(pid)
        if p is None:
            continue
        s = summarise(mine)
        writer.writerow([pid, shown_name(p), p["alias"], p["source"], "bot" if p["is_bot"] else "human", s["hands"], s["net_bb"], s["bb_per_100"], s["bb_per_100_se"],
                         s["vpip"]["pct"], s["vpip"]["hands"], s["pfr"]["pct"], s["aggression"]["factor"], s["went_to_showdown"]["pct"], s["won_at_showdown"]["pct"],
                         s["style"]["label"] or "", int(s["thin"]), p["first_seen"], p["last_seen"], p["tags"]])
    return buf.getvalue()


def scrub_copy(path):
    """In a COPY of the database (an export, an account download): every hidden player's name is replaced by its alias, as in the app."""
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA foreign_keys = ON")
        if not has_tables(conn):
            return 0
        hidden = [r["id"] for r in conn.execute("SELECT id FROM players WHERE hidden = 1 AND name_deleted = 0")]
        conn.execute("BEGIN IMMEDIATE")
        for pid in hidden:
            rewrite_player(conn, pid)
            conn.execute("UPDATE players SET name = alias, notes = '' WHERE id = ?", (pid,))
            conn.execute("DELETE FROM player_keys WHERE player_id = ?", (pid,))
        conn.execute("DELETE FROM player_merges")
        conn.execute("COMMIT")
        return len(hidden)
    finally:
        conn.close()


def csv_from_file(path) -> str:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        return players_csv(conn)
    finally:
        conn.close()


# ---------- play against this player's style ----------
def style_gate(stats):
    if stats["hands"] < STYLE_MIN_HANDS:
        return {"ok": False, "reason": f"Needs at least {STYLE_MIN_HANDS} recorded hands to read a style from; {stats['hands']} so far."}
    return {"ok": True, "reason": ""}


def _clamp(v, lo=0, hi=100):
    return max(lo, min(hi, v))


def style_bot(conn, pid):
    """The bot knobs that imitate this player's measured rates, by a stated rule, over all of the player's recorded hands."""
    from . import table_agents
    p = _player(conn, pid)
    if p["is_bot"]:
        return {"ok": False, "reason": "This is one of the lab's own bots: choose it from the opponent list on the Play tab instead."}
    rows, _ = collect(conn, None, player_ids=[pid])
    s = summarise(rows)
    gate = style_gate(s)
    if not gate["ok"]:
        return gate
    default = table_agents.preset_sliders("balanced")
    vpip, pfr, af, bets = s["vpip"]["pct"], s["pfr"]["pct"], s["aggression"]["factor"], s["aggression"]["bets_raises"]
    sliders, rules = dict(default), []
    if vpip is not None:
        sliders["tightness"] = int(round(_clamp((60 - vpip) / 52 * 100)))
        rules.append(f"Tightness {sliders['tightness']}: VPIP {vpip}% over {s['vpip']['hands']} hands. VPIP 60% or more reads 0 (plays almost anything), 8% or less reads 100.")
    else:
        rules.append("Tightness left at the default: no preflop decisions recorded.")
    parts = []
    if af is not None or bets:
        parts.append(min(af if af is not None else 3.0, 3.0) / 3.0 * 100)
    if vpip and pfr is not None:
        parts.append(min(pfr / vpip, 1.0) * 100)
    if parts:
        sliders["aggression"] = int(round(_clamp(sum(parts) / len(parts))))
        rules.append(f"Aggression {sliders['aggression']}: the average of aggression factor {af if af is not None else 'n/a'} (3 or more reads 100) and PFR/VPIP "
                     f"{round(pfr / vpip, 2) if vpip and pfr is not None else 'n/a'} (1 reads 100).")
    else:
        rules.append("Aggression left at the default: no postflop or preflop-raise data.")
    rb = s["river_bet_showdowns"]
    if rb["n"] >= BLUFF_MIN:
        share = rb["lost"] / rb["n"]
        sliders["bluffing"] = int(round(_clamp(share / 0.6 * 100)))
        rules.append(f"Bluffing {sliders['bluffing']}: {rb['lost']} of {rb['n']} river bets or raises that were shown down lost ({round(share * 100)}%). 60% or more reads 100.")
    else:
        rules.append(f"Bluffing left at the default: only {rb['n']} river bets or raises were shown down (needs {BLUFF_MIN}).")
    ftb = s["fold_to_bet"]
    if ftb["hands"] >= FOLD_MIN and ftb["pct"] is not None:
        sliders["stubbornness"] = int(round(_clamp((70 - ftb["pct"]) / 60 * 100)))
        rules.append(f"Stubbornness {sliders['stubbornness']}: folded to {ftb['pct']}% of {ftb['hands']} bets faced on the flop, turn and river. Folding 70% or more reads 0, 10% or less reads 100.")
    else:
        rules.append(f"Stubbornness left at the default: only {ftb['hands']} bets faced (needs {FOLD_MIN}).")
    rules.append("Shove tendency and skill stay at the default: the hands do not measure them.")
    setup = table_agents.parse_setup({"base": "balanced", "sliders": sliders})
    name = shown_name(p)
    return {"ok": True, "setup": {"base": setup["base"], "sliders": setup["sliders"]}, "label": setup["label"], "custom": setup["custom"], "rules": rules,
            "hands": s["hands"], "name": name,
            "note": f"Bot modelled on {name}'s numbers: an imitation of the rates above, not that person."}


# ---------- the service the web layer calls ----------
class PlayerService:
    """/api/players/*: reads and the few writes, over `played.db`. The back-fill of older hands runs in the background."""

    def __init__(self, history):
        self.history = history
        self.skipped = set()
        self.thread = None
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.last = {"filled": 0, "failed": 0}

    def start(self):
        """Start the back-fill unless it is running or nothing is waiting. Returns True when it was started."""
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return False
            conn = self.history.connect(create=False)
            if conn is None:
                return False
            try:
                if not has_tables(conn):
                    return False
                waiting = conn.execute("SELECT COUNT(*) FROM hands h WHERE h.status = 'complete' AND NOT EXISTS"
                                       " (SELECT 1 FROM hand_players p WHERE p.hand_id = h.id)").fetchone()[0]
            finally:
                conn.close()
            if waiting <= len(self.skipped):
                return False
            self.stop.clear()
            self.thread = threading.Thread(target=self._run, name="players-backfill", daemon=True)
            self.thread.start()
            return True

    def _run(self):
        try:
            got = backfill(self.history, self.stop, self.skipped)
            self.last = {k: self.last[k] + got[k] for k in got}
        except Exception:
            pass

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def wait(self, timeout=60):
        thread = self.thread
        if thread is not None:
            thread.join(timeout)
        return not self.running()

    def backfill_now(self):
        got = backfill(self.history, None, self.skipped)
        return got

    def _read(self, fn):
        self.start()
        conn = self.history.connect(create=False)
        if conn is None:
            return fn(None)
        try:
            return fn(conn)
        finally:
            conn.close()

    def _write(self, fn):
        with self.history.lock:
            conn = self.history.connect()
            try:
                if not has_tables(conn):
                    raise HandError("Unknown player")
                conn.execute("BEGIN IMMEDIATE")
                try:
                    out = fn(conn)
                    conn.execute("COMMIT")
                    return out
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    def handle(self, route, data):
        data = data if isinstance(data, dict) else {}
        name = route[len("/api/players/"):] if route.startswith("/api/players/") else route
        table = {"status": self.status, "list": self.list, "player": self.player, "update": self.update, "hide": self.hide, "delete-name": self.delete_name,
                 "merge": self.merge, "split": self.split, "head-to-head": self.h2h, "card": self.card, "style-bot": self.style, "leaderboard": self.board,
                 "csv": self.csv, "pick": self.pick, "shown-range": self.shown_range}
        if name not in table:
            raise ValueError("Unknown operation")
        return table[name](data)

    # -- reads
    def status(self, data):
        def work(conn):
            c = counts(conn) if conn is not None else {"hands": 0, "filled": 0, "pending": 0, "rows": 0, "expected_rows": 0, "ok": True}
            skipped = min(len(self.skipped), c["pending"])
            return {**c, "running": self.running(), "skipped": skipped, "players": conn.execute("SELECT COUNT(*) FROM players").fetchone()[0] if conn is not None and has_tables(conn) else 0}
        return self._read(work)

    def list(self, data):
        def work(conn):
            if conn is None:
                return {"players": [], "total": 0, "truncated": False, "filters": check_filters(data.get("filters")), "options": {"games": [], "stakes": [], "sources": [], "tags": []},
                        "thresholds": thresholds(), "note": hidden_note(), "definitions": [{"name": a, "text": b} for a, b in DEFINITIONS], "backfill": self.status({})}
            out = listing(conn, data.get("filters"))
            out["backfill"] = {**counts(conn), "running": self.running()}
            return out
        return self._read(work)

    def player(self, data):
        return self._read(lambda conn: player_view(conn, data.get("id"), data.get("filters")) if conn is not None else _gone())

    def h2h(self, data):
        a = data.get("a", "hero")
        if a != "hero" and (type(a) is not int or isinstance(a, bool)):
            raise HandError("Unknown player")
        b = data.get("b")
        if type(b) is not int or isinstance(b, bool):
            raise HandError("Unknown player")
        return self._read(lambda conn: head_to_head(conn, a, b, data.get("filters")) if conn is not None else _gone())

    def card(self, data):
        session, hid, seat = data.get("session"), data.get("id"), data.get("seat")
        self.history._sid(session), self.history._hid(hid)
        if type(seat) is not int or isinstance(seat, bool) or not 0 <= seat < 10:
            raise HandError("Unknown seat")

        def work(conn):
            row = conn.execute("SELECT p.player_id FROM hand_players p JOIN hands h ON h.id = p.hand_id WHERE h.session_id = ? AND p.hand_id = ? AND p.seat = ?",
                               (session, hid, seat)).fetchone() if conn is not None and has_tables(conn) else None
            if row is None:
                return {"known": False, "reason": "No player record for this seat yet (older hands are still being counted, or this hand is not finished)."}
            return {"known": True, **brief(conn, row["player_id"])}
        return self._read(work)

    def shown_range(self, data):
        """A starting range from a player's shown hands: {id} for a player (page), or {session, id, seat} for the player in that seat of a
        played hand (the group and line of that very hand pick the comparable spot). Optional: limit, board, cards, group, line."""
        limit, board, cards = data.get("limit"), data.get("board") or [], data.get("cards")
        if limit is not None and (type(limit) is not int or isinstance(limit, bool) or not 1 <= limit <= 250):
            raise HandError("limit must be a whole number from 1 to 250")
        ok = lambda cs, n: type(cs) is list and len(cs) <= n and all(type(c) is str and CARD.fullmatch(c) for c in cs)
        if not ok(board, 5) or (cards is not None and (not ok(cards, 2) or len(cards) != 2)):
            raise HandError("board and cards must be cards like Kh")
        group, line = data.get("group"), data.get("line")
        if (group is not None and group not in GROUPS) or (line is not None and line not in LINES):
            raise HandError("Unknown position group or line")
        if data.get("session") is not None:
            self.history._sid(data.get("session")), self.history._hid(data.get("id"))
            seat = data.get("seat")
            if type(seat) is not int or isinstance(seat, bool) or not 0 <= seat < 10:
                raise HandError("Unknown seat")

        def work(conn):
            if conn is None or not has_tables(conn):
                return _gone()
            if data.get("session") is not None:
                row = conn.execute("SELECT p.player_id, p.position, h.players FROM hand_players p JOIN hands h ON h.id = p.hand_id"
                                   " WHERE h.session_id = ? AND p.hand_id = ? AND p.seat = ?", (data["session"], data["id"], seat)).fetchone()
                if row is None:
                    return {"available": False, "reason": "No player record for this seat yet (older hands are still being counted)."}
                pid, g = row["player_id"], position_group(row["position"], row["players"])
                acts_here = [dict(a) for a in conn.execute("SELECT * FROM actions WHERE hand_id = ? ORDER BY idx", (data["id"],))]
                here = (g, preflop_line(acts_here, seat))
            else:
                pid, here = data.get("id"), (group, line)
            p = _player(conn, pid)
            rows, acts = collect(conn, None, player_ids=[pid])
            shown = shown_hands(rows, acts)
            name = shown_name(p)
            if len(shown) < SHOWN_MIN:
                return {"available": False, "name": name, "shown_hands": len(shown), "min": SHOWN_MIN,
                        "reason": f"{name} has {len(shown)} shown-down Hold'em hand{'' if len(shown) == 1 else 's'} here; a range from shown hands needs at least {SHOWN_MIN}."}
            return shown_range(name, shown, here[0], here[1], board, limit, cards)
        return self._read(work)

    def style(self, data):
        return self._read(lambda conn: style_bot(conn, data.get("id")) if conn is not None else _gone())

    def board(self, data):
        return self._read(lambda conn: leaderboard(conn, data.get("filters")) if conn is not None else {"rows": [], "total": 0, "confidence": hidden_note()})

    def csv(self, data):
        def work(conn):
            return {"name": "players.csv", "csv": players_csv(conn, data.get("filters")) if conn is not None else ",".join(CSV_COLUMNS) + "\n"}
        return self._read(work)

    def pick(self, data):
        exclude = data.get("exclude")
        return self._read(lambda conn: {"players": pick_list(conn, exclude if type(exclude) is int else None) if conn is not None else []})

    # -- writes
    def update(self, data):
        return {"player": self._write(lambda c: set_notes(c, data.get("id"), data.get("notes"), data.get("tags")))}

    def hide(self, data):
        out = self._write(lambda c: set_hidden(c, data.get("id"), data.get("hidden")))
        exports = self.history.base / "exports"
        old = len([f for f in exports.iterdir() if f.is_dir()]) if exports.is_dir() else 0
        return {"player": out, "exports_made_earlier": old}

    def delete_name(self, data):
        return self._write(lambda c: delete_name(c, data.get("id"), data.get("confirm")))

    def merge(self, data):
        keep, absorb = data.get("keep"), data.get("absorb")
        return {"player": self._write(lambda c: merge(c, keep, absorb))}

    def split(self, data):
        return self._write(lambda c: split(c, data.get("id")))


def _gone():
    raise HandError("Unknown player")
