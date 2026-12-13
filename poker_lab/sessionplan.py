"""Tonight's plan (docs/SESSION_PLAN_SPEC.md): a short study session proposed from numbers the site already holds, so nobody has to choose among fifteen tools.

The planner (`build`) is a pure function of a dict of summaries, a length, a date and a shuffle count: no database, no clock, no randomness unless the shuffle count is above
zero (then it is seeded by the date and that count). It never works out a figure of its own. Every number in a "why" line is a number one of the site's modules already
produced (`gather` asks each module's own summary), and every minimum sample is that module's own constant (`readquiz.TILE_MINIMUM`, `equitydrill.HUD_WARN`, and so on).
The one ratio taken here is "answers off the tool's own mark over answers", used only to put skills in order; the page says so.

The rule, in order:
  1. Hands of the last session that are not marked reviewed.
  2. The measured skill with the largest share of answers off its own tool's mark, with at least that tool's minimum sample.
  3. One thing not tried yet (or with too few answers to show a figure: "not enough yet") in a game played in the last 30 days.
  4. A pinned journal entry not re-read in the journal's own number of days.
  Time left is filled with the next skill by rule 2, then the largest losing situations of "Where I lose" that have its minimum sample. Ties: the least recently practised.

Wording: a block is "suggested" and "because <a number>". Nothing here judges the player, tells anyone what to do, or calls anything solved or optimal.

A block's link opens the tool already set up (see `link`; each tool's page reads its own parameters from the address). Done and Skip are remembered for the day in the `meta` table
of the account's played.db (key `sessionplan.<day>`); nothing here is written to the study-time or goal counters, which the opened tools already feed. Private to the account.
"""
import json
import random
import re
from urllib.parse import urlencode

from . import discardtrainer, equitydrill, journal as journal_module, leakreport, ofcplay, pftrainer, readquiz, studtrainer
from . import activity as act

LENGTHS = (15, 30, 45)
MIN_BLOCKS, MAX_BLOCKS = 3, 5
GAMES_DAYS = 30
PF_WINDOW = 100                   # answers looked at, the same window the sibling trainers' tiles use
PF_MIN = 30                       # pftrainer states no minimum of its own; this is the 30-question line its sibling trainers' tiles warn under
LEAK_ROWS = 3
KEEP_KEY = "sessionplan."
BLOCK_ID = re.compile(r"[a-z0-9][a-z0-9:_.\-]{0,79}")

QUIZ_GAMES = ("nlhe", "lhe", "plo", "plo5", "plo6")
EQ_GAMES = ("nlhe", "plo")
STUD_GAMES = ("razz", "stud", "stud8")
DISCARD_GAMES = ("pine", "cpine")
GAME_WORDS = {"nlhe": "No-Limit Hold'em", "lhe": "Limit Hold'em", "plo": "Pot-Limit Omaha", "plo5": "5-card Omaha", "plo6": "6-card Omaha", "razz": "Razz",
              "stud": "Seven-Card Stud", "stud8": "Seven-Card Stud Hi-Lo", "pine": "Pineapple", "cpine": "Crazy Pineapple"}
STUD_WORDS = {"dead": ("dead-card drill", "dead-card"), "board": ("who-is-ahead drill", "who-is-ahead"), "share": ("share estimate", "share estimate")}

RULES = (
    "1. Hands from your last session that are not marked reviewed come first.",
    "2. Then the measured skill with the largest share of answers off its own tool's mark (the right bucket, within 5 points, the highest-share keep, the model's frequency, a valid "
    "Open-Face layout), once it has at least the questions that tool needs before it shows a figure. A view you saved on the Win rate page (\"Mark for study\") that still holds hands "
    "is offered right after it, as \"Review hands from\" and its name.",
    f"3. Then one thing you have not tried yet in a game you played in the last {GAMES_DAYS} days. A skill with some answers but fewer than that tool needs is \"not enough yet\" "
    "and can only appear here.",
    f"4. Then one pinned journal entry that has not been re-read in {journal_module.REREAD_DAYS} days.",
    "Time left is filled with the next skill by rule 2, then the largest losing situations in Where I lose that have enough hands. Ties go to the one practised least recently. "
    "Nothing is random unless you press Shuffle, and then it is seeded by the date and the number of presses, so a reload shows the same plan.",
)
STARTER_NOTE = "There is nothing stored yet to build a plan from. This starter plan will use your own numbers once there are some."


# --------------------------------------------------------------------------- links
def link(tool, **params):
    """The address that opens `tool` already set up. Parameters are validated by each tool's own setup rules (tests/test_sessionplan.py asserts that)."""
    query = ("?" + urlencode(params)) if params else ""
    if tool in ("equitydrill", "studtrainer", "discardtrainer", "pftrainer"):
        return f"#solver-tab/{tool}{query}"
    if tool == "play":
        return f"#play{query}"
    if tool == "review":
        return f"#hands/review/{params['session']}"
    if tool == "leaks":
        return "#hands/leaks" + (f"/{params['game']}" if params.get("game") else "")
    if tool == "journal":
        return "#hands/journal"
    if tool == "views":
        return "#hands/winrate" + (("?" + urlencode(sorted(params.items()))) if params else "")
    if tool == "rules":
        return f"#rules/{params['game']}"
    if tool == "learn":
        return "#tour"
    raise ValueError(f"unknown tool {tool}")


def _plural(n, one, many):
    return one if n == 1 else many


def _sizes(minutes_and_titles, href):
    """[{minutes, title, href}] from [(minutes, title)] and a function (index) -> href."""
    return [{"minutes": m, "title": t, "href": href(i)} for i, (m, t) in enumerate(minutes_and_titles)]


def _top_game(games, wanted):
    """The wanted game key with the most hands in `games` ([{game, hands}]), or None when none was played."""
    best = None
    for g in games or []:
        if g.get("game") in wanted and g.get("hands", 0) > 0 and (best is None or g["hands"] > best["hands"]):
            best = g
    return best


def _hands_of(games, wanted):
    return sum(g.get("hands", 0) for g in games or [] if g.get("game") in wanted)


# --------------------------------------------------------------------------- the candidates
def _cand(cid, tool, rule, why, sizes, share=None, last=None):
    return {"id": cid, "tool": tool, "rule": rule, "why": why, "sizes": sizes, "share": share, "last": last or ""}


def _when(day, today):
    from datetime import date
    try:
        gap = (date.fromisoformat(today) - date.fromisoformat(day)).days
    except ValueError:
        return day
    return "today" if gap == 0 else "yesterday" if gap == 1 else day


def review_candidate(s):
    sessions = s.get("sessions") or []
    last = next((x for x in sessions if x.get("counted", 0) > 0), None)
    if last is None or last.get("reviewed"):
        return None
    n = last["counted"]
    when = _when(last.get("day", ""), s.get("day", ""))
    title = f"Review your last session ({n} {_plural(n, 'hand', 'hands')})"
    sizes = _sizes([(5, title), (10, title)], lambda i: link("review", session=last["id"]))
    return _cand(f"review:{last['id']}", "review", 1, f"Suggested because {n} {_plural(n, 'hand', 'hands')} from {when} {_plural(n, 'is', 'are')} not marked reviewed.", sizes)


def _quiz_sizes(games_wanted, s):
    top = _top_game(s.get("games"), games_wanted)
    game = top["game"] if top else "nlhe"
    return _sizes([(5, "Play 5 hands with the between-hands quiz on"), (10, "Play 10 hands with the between-hands quiz on"), (15, "Play 15 hands with the between-hands quiz on"),
                   (20, "Play 20 hands with the between-hands quiz on")], lambda i: link("play", game=game, quiz=1))


def _eq_sizes(s):
    top = _top_game(s.get("games"), EQ_GAMES)
    game = top["game"] if top else "nlhe"
    name = GAME_WORDS[game]
    return _sizes([(5, f"Equity drill, {name}: 10 questions"), (10, f"Equity drill, {name}: 20 questions")],
                  lambda i: link("equitydrill", game=game, street="mixed", opponent="hand", count=(10, 20)[i]))


def view_candidate(s):
    """Rule 2 style: the newest view saved on the Win rate page ("Mark for study") that still holds hands. The only number is how many hands the Win rate page counts in it now."""
    for v in s.get("views") or []:
        n = v.get("hands", 0)
        if n > 0 and v.get("filters"):
            title = f"Review hands from: {v['name']}"
            return _cand(f"view:{v['id']}", "views", 2, f"Suggested because you marked it for study and it holds {n:,} {_plural(n, 'hand', 'hands')}.",
                         _sizes([(10, title), (15, title)], lambda i: link("views", **v["filters"])))
    return None


def _stud_game(s, drill):
    if drill == "share":
        return "razz"
    top = _top_game(s.get("games"), STUD_GAMES)
    return top["game"] if top else "razz"


def _stud_sizes(s, drill):
    game = _stud_game(s, drill)
    name = STUD_WORDS[drill][0]
    params = {"drill": drill, "game": game}
    if drill == "share":
        params["street"] = "mixed"
    return _sizes([(5, f"{GAME_WORDS[game]} {name}: 10 questions"), (10, f"{GAME_WORDS[game]} {name}: 20 questions")],
                  lambda i: link("studtrainer", **params, count=(10, 20)[i]))


def _discard_sizes(s):
    top = _top_game(s.get("games"), DISCARD_GAMES)
    variant = top["game"] if top else "pine"
    return _sizes([(5, f"{GAME_WORDS[variant]} discard drill: 10 questions"), (10, f"{GAME_WORDS[variant]} discard drill: 20 questions")],
                  lambda i: link("discardtrainer", variant=variant, opponent="hand", count=(10, 20)[i]))


def _pf_sizes(s):
    preset = pftrainer.PRESETS[0]["key"]
    return _sizes([(5, "Short-stack trainer: 10 questions"), (10, "Short-stack trainer: 25 questions"), (20, "Short-stack trainer: 50 questions")],
                  lambda i: link("pftrainer", preset=preset, count=(10, 25, 50)[i]))


def _ofc_sizes(s):
    return _sizes([(5, "Play 3 Open-Face hands"), (10, "Play 6 Open-Face hands")], lambda i: link("play", game="ofc"))


def skills(s):
    """The measured skills that have their tool's minimum sample, as candidates with the share of answers off the tool's mark."""
    out, last = [], s.get("last") or {}
    q = s.get("quiz")
    if q and q.get("answered", 0) >= readquiz.TILE_MINIMUM:
        n, right = q["answered"], q["right"]
        out.append(_cand("skill:quiz", "quiz", 2, f"Suggested because {right} of {n} between-hands answers in the last 30 days were in the true bucket.",
                         _quiz_sizes(QUIZ_GAMES, s), (n - right) / n, last.get("quiz")))
    e = s.get("eqdrill")
    if e and e.get("show") and e.get("n", 0) >= equitydrill.HUD_WARN:
        n, near, lean = e["n"], e["within5"], e.get("signed_mean") or 0.0
        way = "have no lean on average" if abs(lean) < 0.5 else f"run {abs(lean):.1f} points {'high' if lean > 0 else 'low'} on average"
        out.append(_cand("skill:eqdrill", "eqdrill", 2, f"Suggested because {n - near} of your last {n} equity guesses were more than {int(equitydrill.CLOSE)} points from the figure, and they {way}.",
                         _eq_sizes(s), (n - near) / n, last.get("eqdrill")))
    st = s.get("studtrainer")
    for d in (st or {}).get("drills", []):
        if d.get("key") not in STUD_WORDS or d.get("n", 0) < studtrainer.HUD_WARN:
            continue
        n, key = d["n"], d["key"]
        if key == "share":
            hit, text = d["within5"], f"{d['within5']} of your last {n} share estimates in Razz were within {int(equitydrill.CLOSE)} points"
        else:
            hit, text = d["right"], f"{d['right']} of your last {n} {STUD_WORDS[key][1]} questions were right"
        out.append(_cand(f"skill:stud:{key}", f"stud:{key}", 2, f"Suggested because {text}.", _stud_sizes(s, key), (n - hit) / n, last.get(f"stud:{key}")))
    dt = s.get("discardtrainer")
    if dt and dt.get("show") and dt.get("n", 0) >= discardtrainer.HUD_WARN:
        n, top = dt["n"], dt["highest"]
        gap = dt.get("mean_below")
        tail = f"; the picks were on average {gap:.1f} points below the highest" if gap else ""
        out.append(_cand("skill:discard", "discard", 2, f"Suggested because {top} of your last {n} Pineapple discards kept the highest-share cards{tail}.",
                         _discard_sizes(s), (n - top) / n, last.get("discard")))
    pf = s.get("pftrainer")
    if pf and pf.get("n", 0) >= PF_MIN:
        n, differed = pf["n"], pf["differed"]
        out.append(_cand("skill:pftrainer", "pftrainer", 2, f"Suggested because {differed} of your last {n} short-stack answers differed from the model's frequency.",
                         _pf_sizes(s), differed / n, last.get("pftrainer")))
    o = s.get("ofc")
    if o and o.get("hands", 0) >= ofcplay.HUD_WARN:
        n, fouls = o["hands"], o["fouls"]
        out.append(_cand("skill:ofc", "ofc", 2, f"Suggested because {fouls} of your {n} Open-Face hands were fouled ({fouls * 100 / n:.1f}%).",
                         _ofc_sizes(s), fouls / n, last.get("ofc")))
    return out


def untried(s):
    """Rule 3: tools with no answers (or fewer than their minimum) in a game played in the last 30 days, never-tried first, then by hands played."""
    games, out = s.get("games") or [], []

    def add(cid, tool, wanted, n, minimum, words, sizes, unit):
        hands = _hands_of(games, wanted)
        if hands <= 0 or n >= minimum:
            return
        top = _top_game(games, wanted)
        if n == 0:
            why = f"Suggested because you played {top['hands']} {GAME_WORDS.get(top['game'], top['game'])} hands in the last {GAMES_DAYS} days and have answered 0 {words} {unit}."
        else:
            why = f"Suggested because {n} of the {minimum} {words} {unit} this tool needs before it shows a figure are answered: not enough yet."
        out.append((0 if n == 0 else 1, -hands, cid, _cand(cid, tool, 3, why, sizes, last=(s.get("last") or {}).get(tool))))

    q = s.get("quiz") or {}
    add("new:quiz", "quiz", QUIZ_GAMES, q.get("answered", 0), readquiz.TILE_MINIMUM, "between-hands", _quiz_sizes(QUIZ_GAMES, s), "questions")
    e = s.get("eqdrill") or {}
    add("new:eqdrill", "eqdrill", EQ_GAMES, e.get("n", 0), equitydrill.HUD_WARN, "equity", _eq_sizes(s), "questions")
    for d in (s.get("studtrainer") or {}).get("drills", []):
        key = d.get("key")
        if key in STUD_WORDS:
            wanted = ("razz",) if key == "share" else STUD_GAMES
            add(f"new:stud:{key}", f"stud:{key}", wanted, d.get("n", 0), studtrainer.HUD_WARN,
                _stud_label(s, key), _stud_sizes(s, key), "questions")
    dt = s.get("discardtrainer") or {}
    add("new:discard", "discard", DISCARD_GAMES, dt.get("n", 0), discardtrainer.HUD_WARN, "Pineapple discard", _discard_sizes(s), "questions")
    tournament = sum(g.get("tournament_hands", 0) for g in games)
    if tournament > 0 and (s.get("pftrainer") or {}).get("n", 0) < PF_MIN:
        n = (s.get("pftrainer") or {}).get("n", 0)
        why = (f"Suggested because you played {tournament} tournament hands in the last {GAMES_DAYS} days and have answered 0 short-stack questions." if n == 0
               else f"Suggested because {n} of the {PF_MIN} short-stack questions needed before the numbers say much are answered: not enough yet.")
        out.append((0 if n == 0 else 1, -tournament, "new:pftrainer", _cand("new:pftrainer", "pftrainer", 3, why, _pf_sizes(s), last=(s.get("last") or {}).get("pftrainer"))))
    return out


def _stud_label(s, key):
    return f"{GAME_WORDS[_stud_game(s, key)]} {STUD_WORDS[key][1]}"


def journal_candidate(s):
    j = s.get("journal") or {}
    stale = j.get("stale", 0)
    if stale <= 0:
        return None
    days = j.get("stale_days", journal_module.REREAD_DAYS)
    return _cand("journal", "journal", 4, f"Suggested because {stale} pinned journal {_plural(stale, 'entry has', 'entries have')} not been re-read in {days} days.",
                 _sizes([(5, "Re-read a pinned journal entry")], lambda i: link("journal")))


def leak_candidates(s):
    """The largest losing situations of Where I lose that have its minimum sample (`leakreport.NO_RATE_BELOW` hands), biggest loss first."""
    rows = []
    for g in (s.get("leaks") or {}).get("groups", []):
        for r in g.get("situations", []):
            net = r.get("net_bb")
            if net is not None and net < 0 and r.get("count", 0) >= leakreport.NO_RATE_BELOW:
                rows.append((net, g["game"], r["id"], g.get("name", g["game"]), r))
    rows.sort(key=lambda t: (t[0], t[1], t[2]))
    out = []
    for net, game, rid, name, r in rows[:LEAK_ROWS]:
        title = f"Where I lose: {r['title']}"
        why = f"Suggested because it came up in {r['count']} {name} hands with a net of {net:+.1f} big blinds."
        out.append(_cand(f"leak:{game}:{rid}", f"leak:{game}:{rid}", "fill", why, _sizes([(5, title)], lambda i, game=game: link("leaks", game=game))))
    return out


def starter_candidates(s):
    hands = sum(x.get("counted", 0) for x in s.get("sessions") or [])
    play = _sizes([(10, "Play 10 hands")], lambda i: link("play", game="nlhe"))
    eq = _sizes([(5, "Equity drill, No-Limit Hold'em: 10 questions")], lambda i: link("equitydrill", game="nlhe", street="mixed", opponent="hand", count=10))
    return [_cand("starter:tutorial", "learn", "starter", f"Suggested because {hands} hands and 0 drill answers are stored so far.",
                  _sizes([(5, "Do the next tutorial step")], lambda i: link("learn"))),
            _cand("starter:equity", "eqdrill", "starter", "Suggested because the equity drill has 0 answers so far and takes ten questions to start.", eq),
            _cand("starter:play", "play", "starter", f"Suggested because {hands} hands are stored so far.", play),
            _cand("starter:rules", "rules", "starter", f"Suggested because {hands} hands are stored so far, and each rules page says how a hand is dealt.",
                  _sizes([(5, "Read one rules page")], lambda i: link("rules", game="nlhe")))]


def padding_candidates(s):
    """Used only when fewer than three blocks were found: the starter things, each with a stored number to be because of."""
    n_eq = (s.get("eqdrill") or {}).get("n", 0)
    hands = sum(x.get("counted", 0) for x in s.get("sessions") or [])
    kinds = len(s.get("games") or [])
    eq = _sizes([(5, "Equity drill, No-Limit Hold'em: 10 questions"), (10, "Equity drill, No-Limit Hold'em: 20 questions")],
                lambda i: link("equitydrill", game="nlhe", street="mixed", opponent="hand", count=(10, 20)[i]))
    play = _sizes([(5, "Play 5 hands"), (10, "Play 10 hands")], lambda i: link("play", game="nlhe"))
    return [_cand("pad:equity", "eqdrill", "pad", f"Suggested because {n_eq} equity {_plural(n_eq, 'answer is', 'answers are')} stored so far.", eq),
            _cand("pad:play", "play", "pad", f"Suggested because {hands} hands are stored so far.", play),
            _cand("pad:rules", "rules", "pad", f"Suggested because {kinds} {_plural(kinds, 'game was', 'games were')} played in the last {GAMES_DAYS} days.",
                  _sizes([(5, "Read one rules page")], lambda i: link("rules", game="nlhe")))]


# --------------------------------------------------------------------------- the plan
def is_empty(s):
    """True when nothing at all is stored to plan from: the starter plan."""
    if any(x.get("counted", 0) for x in s.get("sessions") or []):
        return False
    if (s.get("quiz") or {}).get("answered", 0) or (s.get("eqdrill") or {}).get("n", 0) or (s.get("discardtrainer") or {}).get("n", 0):
        return False
    if (s.get("pftrainer") or {}).get("n", 0) or (s.get("ofc") or {}).get("hands", 0) or (s.get("journal") or {}).get("all", 0):
        return False
    return not any(d.get("total", 0) or d.get("n", 0) for d in (s.get("studtrainer") or {}).get("drills", []))


def _order(items, rng):
    items = list(items)
    if rng is not None:
        rng.shuffle(items)
    return items


def candidates(s, shuffle=0, skipped=()):
    """The ordered candidate list for rules 1 to 4 and the fill, with blocks the person skipped left out (so the next one takes the place)."""
    rng = random.Random(f"phl-sessionplan|{s.get('day', '')}|{shuffle}") if shuffle else None
    ranked = sorted(skills(s), key=lambda c: (-c["share"], c["last"], c["id"]))          # worst share first; ties: practised longest ago (blank = never) first
    ranked = _order(ranked, rng) if rng else ranked
    pool = sorted(untried(s), key=lambda t: (t[0], t[1], t[2]))
    pool = [t[3] for t in pool]
    pool = _order(pool, rng) if rng else pool
    first_tool = ranked[0]["tool"] if ranked else None
    seq = [review_candidate(s)]
    seq += ranked[:1]
    seq += [view_candidate(s)]
    seq += [next((c for c in pool if c["tool"] != first_tool), None)]
    seq += [journal_candidate(s)]
    seq += ranked[1:]
    seq += leak_candidates(s)
    out, seen_tools = [], set()
    for c in seq:
        if c is None or c["id"] in skipped or c["tool"] in seen_tools:
            continue
        seen_tools.add(c["tool"])
        out.append(c)
    return out


def _fit(cands, minutes):
    """Choose the candidates that fit and the size of each: smallest sizes in priority order, then grow in priority order while time is left."""
    chosen, total = [], 0
    for c in cands:
        if len(chosen) == MAX_BLOCKS:
            break
        m = c["sizes"][0]["minutes"]
        if total + m <= minutes:
            chosen.append({"c": c, "i": 0})
            total += m
    grew = True
    while grew:
        grew = False
        for item in chosen:
            sizes, i = item["c"]["sizes"], item["i"]
            if i + 1 < len(sizes) and total + sizes[i + 1]["minutes"] - sizes[i]["minutes"] <= minutes:
                total += sizes[i + 1]["minutes"] - sizes[i]["minutes"]
                item["i"] += 1
                grew = True
    return chosen, total


def build(summaries, minutes, day=None, shuffle=0, skipped=()):
    """The plan for `minutes` (15, 30 or 45): {day, minutes, shuffle, starter, blocks, planned_minutes, rules, ...}. Pure: the same summaries, length, date and shuffle count
    always give the same plan."""
    if minutes not in LENGTHS:
        raise ValueError("The length is 15, 30 or 45 minutes")
    s = dict(summaries or {})
    s["day"] = day or s.get("day", "")
    if type(shuffle) is not int or shuffle < 0:
        raise ValueError("shuffle must be a whole number from 0")
    starter = is_empty(s)
    cands = [c for c in (starter_candidates(s) if starter else candidates(s, shuffle, set(skipped))) if c["id"] not in set(skipped)]
    chosen, total = _fit(cands, minutes)
    if len(chosen) < MIN_BLOCKS:
        have = {item["c"]["tool"] for item in chosen}
        extra = [c for c in padding_candidates(s) if c["tool"] not in have and c["id"] not in set(skipped)]
        chosen, total = _fit([item["c"] for item in chosen] + extra, minutes)
    blocks = []
    for item in chosen:
        c, size = item["c"], item["c"]["sizes"][item["i"]]
        blocks.append({"id": c["id"], "tool": c["tool"], "rule": c["rule"], "title": size["title"], "minutes": size["minutes"], "why": c["why"], "href": size["href"]})
    return {"day": s["day"], "minutes": minutes, "shuffle": shuffle, "starter": starter, "starter_note": STARTER_NOTE if starter else None, "blocks": blocks,
            "planned_minutes": total, "rules": list(RULES), "lengths": list(LENGTHS)}


def all_lines(summaries, shuffles=(0, 1, 2, 3)):
    """Every `why` and title the planner can produce for these summaries, for the wording scan in the tests."""
    lines = set()
    for m in LENGTHS:
        for n in shuffles:
            for b in build(summaries, m, summaries.get("day"), n)["blocks"]:
                lines.update((b["why"], b["title"]))
    lines.update(RULES)
    lines.add(STARTER_NOTE)
    return lines


def facts(s):
    """Plain lines for the head of the page, from the study numbers the HUD already holds."""
    st = s.get("study") or {}
    out = []
    if st.get("seconds_today") is not None:
        out.append(f"Active time today: {round(st['seconds_today'] / 60)} minutes.")
    if st.get("streak") is not None:
        out.append(f"Current streak: {st['streak']} {_plural(st['streak'], 'day', 'days')} (longest {st.get('longest', 0)}).")
    return out


# --------------------------------------------------------------------------- reading the modules (their own summaries)
def _try(work, default=None):
    try:
        return work()
    except Exception:
        return default


def gather(lab):
    """The summaries dict from one account's services. Every part is that module's own number, or missing when the module is not there or has nothing."""
    s = {}
    hud = getattr(lab, "hud", None)
    history = lab.history
    zone = getattr(hud, "zone", None) if hud is not None else None
    s["day"] = hud.today().isoformat() if hud is not None else act.local_day(history.clock(), zone)[0]
    s["sessions"] = [{"id": i["id"], "day": act.local_day(i["started"], zone)[0], "counted": i.get("counted", 0), "reviewed": bool(i.get("reviewed"))}
                     for i in (history.sessions() if history is not None else [])][:10]
    summary = _try(lambda: hud.summary({"range": "30d"})) if hud is not None else None
    if summary:
        s["games"] = [{"game": g["game"], "name": g["name"], "hands": g["hands"], "tournament_hands": g["tournament_hands"]} for g in summary["by_game"]]
        cal = summary.get("calendar") or {}
        chip = _try(hud.chip) or {}
        s["study"] = {"streak": cal.get("current_streak"), "longest": cal.get("longest_streak"), "seconds_today": chip.get("seconds")}
    if getattr(lab, "readquiz", None) is not None:
        w = _try(lambda: lab.readquiz.summary()["windows"]["30d"])
        if w:
            s["quiz"] = {k: w[k] for k in ("answered", "right", "close", "wrong", "skipped")}
    if getattr(lab, "equitydrill", None) is not None:
        t = _try(lambda: lab.equitydrill.summary()["tile"])
        if t and t.get("show"):
            s["eqdrill"] = {k: t[k] for k in ("show", "n", "within5", "mean_abs", "signed_mean")}
    if getattr(lab, "studtrainer", None) is not None:
        t = _try(lambda: lab.studtrainer.summary()["tile"])
        if t and t.get("drills"):
            s["studtrainer"] = {"drills": [{k: d.get(k) for k in ("key", "n", "total", "right", "within5")} for d in t["drills"]]}
    if getattr(lab, "discardtrainer", None) is not None:
        t = _try(lambda: lab.discardtrainer.summary()["tile"])
        if t and t.get("show"):
            s["discardtrainer"] = {k: t[k] for k in ("show", "n", "highest", "mean_below")}
    pf = getattr(lab, "pftrainer", None)
    if pf is not None:
        def rows():
            conn = pf._connect(create=False)
            if conn is None:
                return None
            try:
                return pf._rows(conn)
            finally:
                conn.close()
        got = _try(rows)
        if got:
            sc = pftrainer.score_rows(got[-PF_WINDOW:])
            s["pftrainer"] = {"n": sc["n"], "agreed": sc["agreed"], "differed": sc["differed"]}
    if getattr(lab, "leakreport", None) is not None:
        r = _try(lambda: lab.leakreport.report({"unit": "bb"}))
        if r and not r.get("empty"):
            s["leaks"] = {"groups": [{"game": g["game"], "name": g["name"], "situations": [{k: x[k] for k in ("id", "title", "count", "net_bb")} for x in g["situations"]]}
                                     for g in r["groups"]]}
    if getattr(lab, "winrate", None) is not None:
        v = _try(lambda: lab.winrate.outliers.plan_views())
        if v:
            s["views"] = [{k: x[k] for k in ("id", "name", "hands", "filters")} for x in v]
    if getattr(lab, "journal", None) is not None:
        j = _try(lab.journal.summary)
        if j:
            s["journal"] = {"stale": j["stale"], "stale_days": j["stale_days"], "all": j["all"]}
    if getattr(lab, "ofc", None) is not None:
        t = _try(lambda: lab.ofc.summary({})["tile"])
        if t:
            s["ofc"] = {"hands": t["hands"], "fouls": t["fouls"]}
    s["last"] = _last_practised(history)
    return s


def _last_practised(history):
    """When each tool was last used: the newest answer stored for it (for breaking ties). A missing tool is simply absent."""
    out = {}
    conn = history.connect(create=False) if history is not None else None
    if conn is None:
        return out
    try:
        for tool, kind in (("eqdrill", "eqdrill"), ("discard", "discard"), ("pftrainer", "pfring")):
            row = _try(lambda: conn.execute("SELECT MAX(answered) FROM drill_answers WHERE type = ?", (kind,)).fetchone())
            if row and row[0]:
                out[tool] = row[0]
        for r in _try(lambda: conn.execute("SELECT key_id, MAX(answered) AS at FROM drill_answers WHERE type = ? GROUP BY key_id", (studtrainer.TYPE,)).fetchall(), []):
            out[f"stud:{r['key_id']}"] = r["at"]
        row = _try(lambda: conn.execute("SELECT MAX(answered) FROM read_quiz").fetchone())
        if row and row[0]:
            out["quiz"] = row[0]
    finally:
        conn.close()
    return out


# --------------------------------------------------------------------------- the service: what is remembered for the day, and the routes
class PlanError(ValueError):
    pass


class SessionPlanService:
    """/api/sessionplan/*: the plan for the account's own numbers, and what was done or skipped today."""

    def __init__(self, history, lab):
        self.history = history
        self.lab = lab

    def _day(self):
        hud = getattr(self.lab, "hud", None)
        return hud.today().isoformat() if hud is not None else act.local_day(self.history.clock())[0]

    # ---- what is remembered: one JSON value in the meta table, for today only
    def _state(self, day):
        empty = {"done": {}, "skipped": [], "shuffle": 0}
        conn = self.history.connect(create=False)
        if conn is None:
            return empty
        try:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (KEEP_KEY + day,)).fetchone()
        finally:
            conn.close()
        if row is None:
            return empty
        try:
            got = json.loads(row[0])
        except ValueError:
            return empty
        return {"done": got.get("done") if isinstance(got.get("done"), dict) else {}, "skipped": [x for x in got.get("skipped", []) if isinstance(x, str)],
                "shuffle": got.get("shuffle") if type(got.get("shuffle")) is int and got["shuffle"] >= 0 else 0}

    def _save(self, day, state):
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute("DELETE FROM meta WHERE key LIKE ? AND key != ?", (KEEP_KEY + "%", KEEP_KEY + day))      # an earlier day is forgotten
                    conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (KEEP_KEY + day, json.dumps(state, sort_keys=True)))
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    # ---- the plan, with today's marks applied
    def _length(self, data):
        minutes = data.get("minutes", 30)
        if type(minutes) is bool or minutes not in LENGTHS:
            raise PlanError("The length is 15, 30 or 45 minutes")
        return minutes

    def plan(self, data=None):
        data = data or {}
        minutes = self._length(data)
        day = self._day()
        summaries = gather(self.lab)
        summaries["day"] = day
        return self._view(summaries, minutes, day, self._state(day))

    def _view(self, summaries, minutes, day, state):
        out = build(summaries, minutes, day, state["shuffle"], state["skipped"])
        done = state["done"]
        for b in out["blocks"]:
            b["state"] = "done" if b["id"] in done else "open"
        shown = {b["id"] for b in out["blocks"]}
        out["done_minutes"] = sum(int(v.get("minutes", 0)) for v in done.values() if isinstance(v, dict))
        out["done_earlier"] = [{"id": k, "title": v.get("title", ""), "minutes": int(v.get("minutes", 0))} for k, v in sorted(done.items()) if k not in shown and isinstance(v, dict)]
        out["skipped"] = len(state["skipped"])
        out["finished"] = bool(out["blocks"]) and all(b["state"] == "done" for b in out["blocks"])
        out["facts"] = facts(summaries)
        return out

    def mark(self, data):
        minutes = self._length(data)
        block, how = data.get("block"), data.get("state")
        if type(block) is not str or not BLOCK_ID.fullmatch(block):
            raise PlanError("That is not a block of the plan")
        if how not in ("done", "skip", "open"):
            raise PlanError("state must be done, skip or open")
        day = self._day()
        summaries = gather(self.lab)
        summaries["day"] = day
        state = self._state(day)
        current = {b["id"]: b for b in build(summaries, minutes, day, state["shuffle"], state["skipped"])["blocks"]}
        if how == "open":
            state["done"].pop(block, None)
            state["skipped"] = [x for x in state["skipped"] if x != block]
        else:
            if block not in current:
                raise PlanError("That block is not in the plan any more")
            if how == "done":
                state["done"][block] = {"title": current[block]["title"], "minutes": current[block]["minutes"]}
            else:
                state["done"].pop(block, None)
                if block not in state["skipped"]:
                    state["skipped"].append(block)
        self._save(day, state)
        return self._view(summaries, minutes, day, state)

    def shuffle(self, data):
        minutes = self._length(data)
        day = self._day()
        summaries = gather(self.lab)
        summaries["day"] = day
        state = self._state(day)
        state["shuffle"] += 1
        self._save(day, state)
        return self._view(summaries, minutes, day, state)

    def reset(self, data):
        """Bring skipped blocks back and return to the standard order: clears the skips and the shuffle, keeps what was done."""
        minutes = self._length(data)
        day = self._day()
        summaries = gather(self.lab)
        summaries["day"] = day
        state = self._state(day)
        state["skipped"], state["shuffle"] = [], 0
        self._save(day, state)
        return self._view(summaries, minutes, day, state)

    def handle(self, path, data):
        name = path[len("/api/sessionplan/"):] if path.startswith("/api/sessionplan/") else path
        if type(data) is not dict:
            raise PlanError("A JSON object is needed")
        table = {"plan": self.plan, "mark": self.mark, "shuffle": self.shuffle, "reset": self.reset}
        if name not in table:
            raise ValueError("Unknown operation")
        return table[name](data)
