"""Leak finder: the Decision maths (`handmath.py`) added up over every saved hand for one player name.

This is pot-odds and equity arithmetic, "on the numbers". It is not a solver result, it never says what was
best, and small samples are labelled as such. Each saved hand is replayed once per file version (cached by hand
id, file size and modification time), so repeat reports are fast. Output is deterministic.
"""
import json
from threading import Lock

from . import clock as chess
from .hands import HandError, replay

THIN = 20                       # fewer decisions than this in a bucket: too few to read much into
WORST = 10
STREETS = ("Preflop", "Flop", "Turn", "River")
BASES = ("known", "random", "visible")          # "visible": stud equity against the hands that could still be held, given the up cards


def _streets_seen(tallies, mine):
    """The streets of the Hold'em-style games in their fixed order, then the stud and draw rounds that occur, in dealing order."""
    from . import mixed
    order = list(mixed.STUD_STREETS) + list(mixed.DRAW_STREETS)
    seen = {d["street"] for _, d in mine} | set(tallies["street"])
    extra = [s for s in order if s in seen] + sorted(seen - set(order) - set(STREETS))      # a designed stud game's own rounds ("5th street" is shared)
    return [(s, s) for s in STREETS] + [(s, s) for s in extra]
POSITION_ORDER = ("SB/BTN", "SB", "BB", "UTG", "UTG1", "UTG2", "MP", "HJ", "CO", "BTN")
PRESSURE_BUCKETS = (("comfortable", "comfortable (more time than the low-time line)"), ("low", "low time"), ("snap", "snap time"))
SIZE_BUCKETS = (("le33", "up to 33% of the pot"), ("34-66", "34-66%"), ("67-100", "67-100%"), ("gt100", "over 100%"))
DEPTH_BUCKETS = (("lt20", "under 20 big blinds"), ("20-50", "20-50"), ("50-100", "50-100"), ("gt100", "over 100"))

_cache = {}                     # (library root, hand id) -> (size, mtime_ns, extracted hand)
_lock = Lock()


# ---------- reading the library ----------
def _folders(library):
    root = library.root
    if not root.is_dir():
        return []
    return [folder for folder in sorted(root.iterdir()) if (folder / "hand.json").is_file()]


def _names(record):
    players = record.get("players") if isinstance(record, dict) else None
    out = []
    for player in players if isinstance(players, list) else []:
        if isinstance(player, dict) and isinstance(player.get("name"), str):
            out.append(player["name"])
    return out


def _read(folder):
    return json.loads((folder / "hand.json").read_text(encoding="utf-8"))


def players(library, played=None, source="library", session=None, study=False, only=None) -> list[dict]:
    """Every name across the hands, most frequent first (ties alphabetical). Hand files that cannot be read are ignored."""
    counts = {}
    for entry in _entries(library, played, source, session, False, study, only):
        try:
            names = set(_names(entry["read"]()))
        except (OSError, ValueError, HandError):
            continue
        for name in names:
            counts[name] = counts.get(name, 0) + 1
    return [{"name": name, "hands": count} for name, count in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


SOURCES = ("library", "played", "both")


def _entries(library, played=None, source="library", session=None, reveal=False, study=False, only=None):
    """The hands to read, as {id, key, path, read, title?}: the curated library, the played history, or both.
    A session limits the played hands to that one session. Cards-up study hands are left out unless `study`.
    `only` (a set of (session, hand) pairs) limits the played hands to those (goals)."""
    if source not in SOURCES:
        raise HandError("source must be library, played or both")
    out = []
    if source in ("library", "both") and library is not None:
        for folder in _folders(library):
            out.append({"id": folder.name, "key": (str(library.root), folder.name), "path": folder / "hand.json",
                        "read": lambda folder=folder: _read(folder)})
    if source in ("played", "both") and played is not None:
        for info in played.sessions():
            if session and info["id"] != session:
                continue
            for hid, stored in played.hands_of(info["id"], study=study):
                if only is not None and (info["id"], hid) not in only:
                    continue
                meta = stored["played"]
                out.append({"id": f"{info['id']}/{hid}", "key": (str(played.path), info["id"], hid, bool(reveal)),
                            "read": lambda sid=info["id"], hid=hid: played.viewable(sid, hid, reveal),
                            "evaluate": lambda sid=info["id"], hid=hid: _stored_extract(played, sid, hid, reveal),
                            "played": {"session": info["id"], "id": hid, "hero": meta["hero"], "n": meta["n"]},
                            "title": f"Played {meta['time'][:16].replace('T', ' ')} \u00b7 {meta['game_name']} vs {meta['opponent']['label']}"})
    return out


def hero_names(played, session=None) -> list[dict]:
    """The names the person has played under, most frequent first."""
    counts = {}
    for info in played.sessions() if played is not None else []:
        if session and info["id"] != session:
            continue
        counts[info["hero"]] = counts.get(info["hero"], 0) + info["hands"]
    return [{"name": n, "hands": c} for n, c in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]


# ---------- one replayed hand, reduced to what the report needs ----------
def _faced_percent(to_call, pot_before):
    """The bet faced as a whole percent of the pot before it (round half up, integer arithmetic)."""
    before = pot_before - to_call
    if before <= 0:
        return 10 ** 6
    return (200 * to_call + before) // (2 * before)


def _extract(hand_id, folder):
    return extract_record(hand_id, _read(folder))


def extract_record(hand_id, raw, salt=""):
    """One hand record reduced to what the report needs (replays it with the full Decision maths)."""
    out = replay(raw, salt=salt)
    record = out["record"]
    big = record["blinds"]["big"]
    seats = record["players"]
    payoffs = out["summary"]["payoffs"] if out["summary"] else None
    rows = {row["frame"]: row for row in out["review"]}
    decisions = []
    rule = (record.get("clock") or {}).get("rule")
    low_ms = max(round(rule["bank_s"] * 1000 * chess.LOW_SHARE), chess.LOW_MS) if rule else None
    for index, frame in enumerate(out["frames"]):
        d = frame.get("decision")
        if not d:
            continue
        actor = seats[frame["actor"]]
        clk = frame.get("clock") if rule else None
        pressure = None if not clk else "snap" if clk["snap"] else "low" if clk["before"] < low_ms else "comfortable"
        review = rows[index]
        faced = d["to_call"] > 0
        gap = None
        if review["equity"] is not None and review["pot_odds"] is not None:
            gap = round(abs(review["equity"] - review["pot_odds"]), 1)
        entry = {
            "player": actor["name"], "frame": index, "street": d["street"], "action": d["action"],
            "faced": faced, "to_call": d["to_call"], "faced_pct": _faced_percent(d["to_call"], d["pot_before"]) if faced else None,
            "stack": actor["stack"], "position": frame["players"][frame["actor"]]["position"],
            "flag": d["flag"], "basis": d["basis"], "pot_odds": review["pot_odds"], "equity": review["equity"],
            "call_ev": d.get("call_ev"), "verdict": d["verdict"], "gap": gap}
        if pressure is not None:                    # only a decision made on a chess clock has one (a hand without a clock extracts as it always did)
            entry["time_pressure"] = pressure
        decisions.append(entry)
    return {"id": hand_id, "title": record["title"], "game": out["variant_name"], "big": big,
            "names": [p["name"] for p in seats], "payoffs": payoffs, "decisions": decisions}


def _stored_extract(played, sid, hid, reveal):
    """A played hand's reduced form from its stored evaluation (worked out and stored the first time it is needed)."""
    from . import played as played_module
    return played_module.evaluate_hand(played, sid, hid, reveal)["extract"]


def _hand(entry):
    if entry.get("evaluate"):                        # played hands: the database holds the evaluation
        value = dict(entry["evaluate"]())
        value["id"] = entry["id"]
        value["title"] = entry["title"]
        value["played"] = entry["played"]
        return value
    info = entry["path"].stat()
    stamp = (info.st_size, info.st_mtime_ns)
    with _lock:
        hit = _cache.get(entry["key"])
    if hit and hit[0] == stamp:
        return hit[1]
    value = extract_record(entry["id"], entry["read"]())
    if entry.get("title"):
        value["title"] = entry["title"]
    if entry.get("played"):
        value["played"] = entry["played"]
    with _lock:
        _cache[entry["key"]] = (stamp, value)
    return value


# ---------- aggregation ----------
def _size_key(percent):
    return "le33" if percent <= 33 else "34-66" if percent <= 66 else "67-100" if percent <= 100 else "gt100"


def _depth_key(stack, big):
    return "lt20" if stack < 20 * big else "20-50" if stack < 50 * big else "50-100" if stack <= 100 * big else "gt100"


def _tally():
    return {"calls": 0, "paid": 0, "folds": 0, "folded_ahead": 0}


def _rate(count, total):
    return round(count * 100 / total, 1) if total else None


def _bucket(key, label, t):
    return {"key": key, "label": label, **t, "paid_rate": _rate(t["paid"], t["calls"]), "ahead_rate": _rate(t["folded_ahead"], t["folds"]),
            "thin_paid": t["calls"] < THIN, "thin_ahead": t["folds"] < THIN}


def _flag_block(count, opportunities, rated, by_basis_count, by_basis_total):
    return {"count": count, "rate": _rate(count, opportunities), "opportunities": opportunities, "rated": rated,
            "unrated": opportunities - rated, "thin": opportunities < THIN,
            "by_basis": {b: {"count": by_basis_count[b], "decisions": by_basis_total[b], "rate": _rate(by_basis_count[b], by_basis_total[b])}
                         for b in BASES}}


def _empty_report(player):
    return _build(player, [], [])


def _build(player, hands, skipped):
    mine = [(hand, d) for hand in hands for d in hand["decisions"] if d["player"] == player]
    calls = [x for x in mine if x[1]["action"] == "call"]
    folds = [x for x in mine if x[1]["action"] == "fold" and x[1]["faced"]]
    aggressive = [x for x in mine if x[1]["action"] in ("bet", "raise", "all-in")]
    paid = [x for x in calls if x[1]["flag"] == "paid"]
    ahead = [x for x in folds if x[1]["flag"] == "folded-ahead"]

    net_known = [(h, h["payoffs"][player]) for h in hands if h["payoffs"] and player in h["payoffs"]]
    totals = {"hands": len(hands), "decisions": len(mine), "calls": len(calls), "folds_facing_bet": len(folds),
              "bets_raises": len(aggressive), "net_chips": sum(v for _, v in net_known),
              "net_bb": round(sum(v / h["big"] for h, v in net_known), 2), "net_hands": len(net_known)}

    def block(group, flagged):
        rated = [x for x in group if x[1]["basis"]]
        count = {b: sum(1 for x in flagged if x[1]["basis"] == b) for b in BASES}
        total = {b: sum(1 for x in rated if x[1]["basis"] == b) for b in BASES}
        return _flag_block(len(flagged), len(group), len(rated), count, total)

    flags = {"paid": {**block(calls, paid), "cost": round(sum(-x[1]["call_ev"] for x in paid if x[1]["call_ev"] is not None), 1)},
             "folded_ahead": block(folds, ahead)}

    facing = calls + folds
    tallies = {name: {} for name in ("street", "game", "position", "bet_size", "stack_depth", "time_pressure")}
    for hand, d in facing:
        keys = {"street": d["street"], "game": hand["game"], "position": d["position"],
                "bet_size": _size_key(d["faced_pct"]), "stack_depth": _depth_key(d["stack"], hand["big"]),
                "time_pressure": d.get("time_pressure")}
        for name, key in keys.items():
            if key is None:
                continue                                    # a decision made without a clock has no time-pressure row
            t = tallies[name].setdefault(key, _tally())
            if d["action"] == "call":
                t["calls"] += 1
                t["paid"] += d["flag"] == "paid"
            else:
                t["folds"] += 1
                t["folded_ahead"] += d["flag"] == "folded-ahead"

    def fixed(name, order):
        return [_bucket(k, label, tallies[name].get(k, _tally())) for k, label in order]

    def seen(name, order=None):
        keys = tallies[name]
        names = sorted(keys, key=lambda k: (order.index(k) if order and k in order else len(order or ()), k)) if order else \
            sorted(keys, key=lambda k: (-(keys[k]["calls"] + keys[k]["folds"]), k))
        return [_bucket(k, k, keys[k]) for k in names]

    breakdowns = {"street": fixed("street", _streets_seen(tallies, mine)), "game": seen("game"), "position": seen("position", POSITION_ORDER),
                  "bet_size": fixed("bet_size", SIZE_BUCKETS), "stack_depth": fixed("stack_depth", DEPTH_BUCKETS)}
    if tallies["time_pressure"]:                           # only when some of the decisions were made on a chess clock
        breakdowns["time_pressure"] = fixed("time_pressure", PRESSURE_BUCKETS)

    flagged = [(h, d) for h, d in mine if d["flag"] and d["gap"] is not None]
    flagged.sort(key=lambda x: (-x[1]["gap"], x[0]["id"], x[1]["frame"]))
    worst = [{"hand_id": h["id"], "title": h["title"], **({"played": h["played"]} if h.get("played") else {}), "frame": d["frame"], "street": d["street"], "action": d["action"],
              "pot_odds": d["pot_odds"], "equity": d["equity"], "basis": d["basis"], "flag": d["flag"], "gap": d["gap"],
              "verdict": d["verdict"]} for h, d in flagged[:WORST]]

    aggression = []
    for street, _label in _streets_seen(tallies, mine):
        live = [d for _, d in mine if d["street"] == street and d["action"] != "fold"]
        agg = sum(1 for d in live if d["action"] in ("bet", "raise", "all-in"))
        aggression.append({"street": street, "bets_raises": agg, "non_fold": len(live), "share": _rate(agg, len(live))})

    return {"player": player, "totals": totals, "flags": flags, "breakdowns": breakdowns, "worst": worst,
            "aggression": aggression, "skipped": skipped, "thin_below": THIN}


def report(library, player, played=None, source="library", session=None, reveal=False, study=False, only=None) -> dict:
    if type(player) is not str or not 0 < len(player) <= 40:
        raise HandError("Choose a player name (up to 40 characters)")
    hands, skipped = [], []
    for entry in _entries(library, played, source, session, reveal, study, only):
        try:
            names = _names(entry["read"]())
        except (OSError, ValueError, HandError) as exc:
            skipped.append({"id": entry["id"], "reason": f"the hand file could not be read ({exc.__class__.__name__})"})
            continue
        if player not in names:
            continue
        try:
            hands.append(_hand(entry))
        except HandError as exc:
            skipped.append({"id": entry["id"], "reason": str(exc)})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            skipped.append({"id": entry["id"], "reason": f"the hand could not be replayed ({exc.__class__.__name__})"})
    return _build(player, hands, skipped)


def overview(library, player=None, played=None, source="library", session=None, reveal=False, study=False) -> dict:
    """What the route returns: the player list and the report for `player`. Without one, the most frequent name,
    or (for played hands only) the name the person plays under."""
    names = players(library, played, source, session, study)
    if player is None:
        heroes = hero_names(played, session) if source == "played" else []
        player = next((h["name"] for h in heroes if any(n["name"] == h["name"] for n in names)), None)
        player = player or (names[0]["name"] if names else None)
    return {"players": names, "source": source, "report": report(library, player, played, source, session, reveal, study)
            if player is not None else _empty_report(None)}
