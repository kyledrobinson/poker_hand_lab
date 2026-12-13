"""Site activity (docs/HUD_SPEC.md, stage C): totals for today, the last 7 days and all time.

Local mode: one person, one computer: the totals are that computer's own, labelled "This computer".
Server mode: daily counters kept in site.db (`site_activity`), each increased at the moment a hand, a tournament, a solve, a drill answer or a beat is
stored, so no request ever opens another account's database. What anyone sees is totals only: no name, no row of one person. A window in which
fewer than MIN_ACCOUNTS accounts did anything shows no numbers at all (with two accounts, one could subtract their own figures and read the other's),
and a game played by fewer than MIN_ACCOUNTS accounts in the window is not listed by name. `rebuild` recomputes the counters from the user databases
(an offline command: `python -m poker_lab.admin rebuild-activity`).
"""
from datetime import date, timedelta
from pathlib import Path

from . import activity as act

MIN_ACCOUNTS = 3
KEYS = ("hands", "tournaments", "solves", "drills", "active_seconds")
WINDOWS = (("today", "Today", 0), ("week", "The last 7 days", 6), ("all", "All time", None))
PRIVACY = ("Totals only: no names and no one person's hands. The site owner can see your totals, not your hands. "
           "Numbers appear for a period only when at least 3 accounts were active in it.")
DEFINITIONS = ("Hands: finished hands at the Play tab's tables, in Hands-tab practice and at Design tables (not cards-up study hands, unfinished hands or imported hand histories). "
               "Tournaments: events played to their end, not practice. Solves: hand solves that reached a stored result. Drill answers: every answer in Drills. "
               "Active hours: time the page was open and in use (the same rule as My HUD). Days are the server's calendar days.")


def _game_name(key):
    from . import played
    return played._game_name(key)


def _span(today: date, back):
    return (None, None) if back is None else ((today - timedelta(days=back)).isoformat(), today.isoformat())


def _figures(totals, show_game=None):
    games = [{"game": k[6:], "name": _game_name(k[6:]), "hands": v} for k, v in totals.items()
             if k.startswith("hands:") and (show_game is None or show_game(k[6:]))]
    games.sort(key=lambda g: (-g["hands"], g["name"]))
    return {"hands": totals.get("hands", 0), "tournaments": totals.get("tournaments", 0), "solves": totals.get("solves", 0),
            "drills": totals.get("drills", 0), "active_seconds": totals.get("active_seconds", 0), "by_game": games}


def panel_from(counters, today: date, scope="computer"):
    """The panel for one computer, from {(day, key): n}. No suppression: it is the person's own data."""
    windows = {}
    for key, label, back in WINDOWS:
        first, last = _span(today, back)
        totals = {}
        for (day, k), n in counters.items():
            if (first is None or day >= first) and (last is None or day <= last):
                totals[k] = totals.get(k, 0) + n
        windows[key] = {"label": label, "shown": True, **_figures(totals)}
    return {"scope": scope, "title": "This computer", "windows": windows, "definitions": DEFINITIONS,
            "note": "These are this computer's own totals: there is one person here."}


def panel(site, today: date):
    """The site-wide panel from the counters in site.db. Every number is a sum over accounts; see the module text for what is held back."""
    windows = {}
    for key, label, back in WINDOWS:
        first, last = _span(today, back)
        accounts = site.activity_accounts(first, last)
        if accounts < MIN_ACCOUNTS:
            windows[key] = {"label": label, "shown": False, "accounts": f"fewer than {MIN_ACCOUNTS}",
                            "why": f"Fewer than {MIN_ACCOUNTS} accounts were active in this period, so no numbers are shown: with so few, one person's activity could be read off them."}
            continue
        per_game = site.activity_game_accounts(first, last)
        figures = _figures(site.activity_totals(first, last), lambda g: per_game.get(g, 0) >= MIN_ACCOUNTS)
        windows[key] = {"label": label, "shown": True, "accounts": accounts, **figures,
                        "games_note": "Games played by fewer than 3 accounts in the period are not listed by name; they are in the total."}
    return {"scope": "site", "title": "Site activity", "windows": windows, "definitions": DEFINITIONS, "privacy": PRIVACY, "min_accounts": MIN_ACCOUNTS}


def admin_table(site, today: date, users):
    """Per-account totals for the admin: for each of `users` (rows of the users table), hands, tournaments, solves, drill answers, active hours and last
    seen, over today / 7 days / all time. Admin only: the route that calls it checks."""
    out = []
    by_window = {}
    for key, _, back in WINDOWS:
        first, last = _span(today, back)
        by_window[key] = site.activity_by_user(first, last)
    for u in users:
        row = {"id": u["id"], "name": u["name"], "email": u["email"], "last_seen": u["last_seen"], "windows": {}}
        for key, _, _ in WINDOWS:
            mine = by_window[key].get(u["id"], {})
            row["windows"][key] = {k: mine.get(k, 0) for k in KEYS}
        out.append(row)
    return {"windows": [{"key": k, "label": label} for k, label, _ in WINDOWS], "accounts": out}


def rebuild(site, data_dir, zone=None):
    """Recompute both counter tables from the user databases. Hands, tournaments, solves and drill answers that were deleted are gone from the
    totals; an account that was deleted contributes nothing. Returns what was rebuilt."""
    from . import hud, played
    per_user, accounts = {}, 0
    for user in site.list_users('', 1_000_000, 0):
        root = Path(data_dir) / "users" / user["id"]
        if not (root / "played.db").is_file():
            continue
        history = played.PlayHistory(root)
        per_user[user["id"]] = hud.HudService(history, zone=zone).counters()
        accounts += 1
    site.replace_activity(per_user)
    return {"accounts": accounts, "rows": sum(len(v) for v in per_user.values())}
