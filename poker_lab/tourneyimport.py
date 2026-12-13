"""Tournament results from hand histories (docs/TOURNEY_IMPORT_SPEC.md): tournaments found in the imported hands are PROPOSALS for the tournament log, and a tolerant reader for
tournament summary text files fills in what the hands cannot say (the place, the field size, the prize).

What the hands give, per tournament number (and site): the tournament's name and buy-in where the header has them, the first and last hand time, the hands played, the hero's last
recorded stack, whether the last hand shows the hero busting, and the knockout money the text shows the hero winning. What no hand history gives is the finishing place or the prize,
so nothing here is ever added to the log by itself: the page shows the proposal, the person types or confirms the rest and presses Add (`add`), or presses "Add all as no cash"
for busts. A field that is not known stays blank (None): nothing is guessed.

* A BUST is a hand in which the hero started with chips and ended with none: the hand's result took the whole stack (the hero was all-in and lost).
* A RE-ENTRY is counted when a hand of the same tournament number shows the hero with chips again after a hand that was a bust: chips cannot come back any other way. Only a bust and a
  re-entry that are inside the imported hands can be seen; the stack the hero was seated with is reported, next to the starting stack when the first imported hand is level 1.
* The last hand is "a bust" only by that rule; otherwise the history simply stops (the person may have played on, or finished, or the rest was not imported).

Private to the account (the hands and the log are); nothing here is read by the feed, the site's totals or an admin page.
"""
import json
import re
import secrets
from decimal import Decimal, InvalidOperation

from . import played as played_module
from . import tracker
from .ggimport import BUY_IN, GAME_WORDS

BUST_RULE = ("A bust is a hand that ends with your stack at zero: you started it with chips and its result took all of them (you were all-in and lost). "
             "The hand histories do not say what place that was or whether it paid, so a bust is not a result until you type one.")
REENTRY_RULE = ("A re-entry is counted when a hand of the same tournament number shows you with chips again after a hand that was a bust: chips cannot come back any other way. "
                "Only busts and re-entries that are inside the hands you imported can be seen. The stack you were seated with is shown, next to the starting stack "
                "when your first imported hand of that tournament is level 1.")
BOUNTY_LABEL = "from hand histories"
MAX_LISTED = 200
MAX_NO_CASH = 200
SUMMARY_FIELDS = ("name", "buy_in", "fee", "currency", "entrants", "prize_pool", "started", "place", "prize", "bounty", "reentries")
ID_TEXT = re.compile(r"\d{1,20}")


class TourneyError(tracker.TrackerError):
    pass


# ======================================================================== the summary file reader
AMT = r"(?:C\$|CA\$|US\$|[$€£])?\s?\d[\d,]*(?:\.\d{1,2})?"
ID_RE = re.compile(r"(?i)tournament\s*(?:#|no\.?|number|id)?\s*[:#]?\s*(\d{4,})\b(?![/:-]\d)")
LINE_ID = re.compile(r"(?im)^[ \t]*(?:gg\s?poker\s+|pokerstars\s+)?tournament\s*(?:#|no\.?|number|id)?\s*[:#]?\s*(\d{4,})\b(?![/:-]\d)")
NAME_RE = re.compile(r"(?im)^[ \t]*tournament\s+name\s*[:\-]\s*(.+)$")
BUYIN_RE = re.compile(rf"(?i)\bbuy-?in\s*[:\-]?\s*({AMT})(?:\s*[+/]\s*({AMT}))?(?:\s*[+/]\s*({AMT}))?")
POOL_RE = re.compile(rf"(?i)\bprize\s*pool\s*[:\-]?\s*({AMT})")
ENTRANT_RES = [re.compile(r"(?i)(?<![\w-])(?:total\s+)?(?:entrants|entries|players|participants|field(?:\s+size)?)\s*[:\-]\s*(\d[\d,]*)"),
               re.compile(r"(?i)(?<![\w-])(\d[\d,]*)\s+(?:entrants|entries|players|participants)\b"),
               re.compile(r"(?i)\bplace\s*[:\-]?\s*\d[\d,]*\s*(?:/|of|out of)\s*(\d[\d,]*)")]
PLACE_RES = [re.compile(r"(?i)\b(?:you|hero)\s+finished(?:\s+the\s+tournament)?\s+(?:in\s+)?(\d[\d,]*)\s*(?:st|nd|rd|th)\b"),
             re.compile(r"(?i)\b(?:you|hero)\s+finished(?:\s+the\s+tournament)?\s+(?:in\s+)?(?:place\s*)?#?(\d[\d,]*)\b(?!\s*[:/.]\d)"),
             re.compile(r"(?i)\b(?:your\s+|hero'?s?\s+)?(?:final\s+|finishing\s+)?(?:place|rank|position|finish)\s*[:\-]\s*#?(\d[\d,]*)")]
PRIZE_RES = [re.compile(rf"(?i)\b(?:you|hero)\s+(?:received|won|earned|got)\s+(?:a\s+total\s+of\s+|total\s+of\s+)?({AMT})"),
             re.compile(rf"(?i)\breceived\s+(?:a\s+total\s+of\s+)?({AMT})"),
             re.compile(rf"(?i)\b(?:your\s+|hero'?s?\s+)?(?:prize|winnings?|payout)\b(?!\s*pool)\s*[:\-]\s*({AMT})")]
NO_PRIZE = re.compile(r"(?i)\b(?:did\s+not|didn'?t|do\s+not|does\s+not)\s+(?:cash|win|receive|finish\s+in\s+the\s+money|place\s+in\s+the\s+money)\b|\bno\s+prize\b|\bout\s+of\s+the\s+money\b|\bnot\s+in\s+the\s+money\b")
BOUNTY_RE = re.compile(rf"(?i)\b(?:bount(?:y|ies)|knock-?outs?)(?:\s+(?:won|earned|collected|received|total|prize|winnings))?\s*[:\-]\s*({AMT})")
REENTRY_RES = [re.compile(r"(?i)\bre-?entr(?:y|ies)(?:\s+(?:used|count|made))?\s*[:\-]\s*(\d+)\b"), re.compile(r"(?i)\byou\s+re-?entered\s+(\d+)\s+times?\b"),
               re.compile(r"(?i)\b(\d+)\s+re-?entr(?:y|ies)\b")]
START_RE = re.compile(r"(?i)\b(?:tournament\s+started|started|starts|start\s+time|start\s+date|began|begin)\s*[:\-]?\s*(\d{4})[/.-](\d{2})[/.-](\d{2})(?:[ T]+(\d{1,2}):(\d{2})(?::(\d{2}))?)?")
SKIP_NO_ID = "a tournament summary without a tournament number cannot be matched to a tournament, so it was not used"
SKIP_NO_FIELD = "a tournament summary whose fields (place, prize, entrants, buy-in, prize pool) were not understood was not used"


def cents_of(token):
    """'$1,692.50' as 169250; None when it is not an amount."""
    t = re.sub(r"[^\d.]", "", token or "")
    if not t or t.count(".") > 1:
        return None
    try:
        return int(Decimal(t) * 100)
    except InvalidOperation:
        return None


def currency_of(text):
    m = re.search(r"\b(USD|CAD|EUR|GBP)\b", text)
    if m:
        return m.group(1)
    if re.search(r"C\$|CA\$|CAD", text):
        return "CAD"
    for sign, code in (("€", "EUR"), ("£", "GBP"), ("$", "USD")):
        if sign in text:
            return code
    return None


def site_of(text):
    if re.search(r"(?i)gg\s?poker|pokercraft", text):
        return "GGPoker"
    if re.search(r"(?i)pokerstars", text):
        return "PokerStars"
    return ""


def _first(regexes, text):
    for rx in regexes:
        m = rx.search(text)
        if m:
            return m
    return None


def _whole(token):
    v = int(token.replace(",", ""))
    return v if v > 0 else None


def _clean_name(text):
    text = BUY_IN.sub(" ", text)
    text = GAME_WORDS.sub(" ", text)
    text = re.sub(r"(?i)\bsummary\b|\bresults?\b|\bgg\s?poker\b|\bpokerstars\b", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,:-")
    return text[:80] if re.search(r"[A-Za-z]{2}", text) else ""


def looks_like_summary(text):
    """True for text that is not a hand history and talks about a tournament with a number (or says 'tournament summary')."""
    head = text[:300_000]
    if re.search(r"(?m)^Poker Hand #|^[^\s#][^#\n]*\bHand #\d+:", head):
        return False
    return bool(re.search(r"(?i)\btournament\b", head)) and bool(ID_RE.search(head) or re.search(r"(?i)tournament\s+(?:summary|results?)", head))


def read_summaries(text, name=""):
    """([summary dict], [reason]): every tournament summary found in a text, and a reason for each block that was not used. Tolerant: a field that is not understood is left None
    (and named in `missing`); a block with no tournament number, or with a number but no understood field, is skipped with its reason. Never raises."""
    found, reasons = [], []
    starts = [(m.start(), m.group(1)) for m in LINE_ID.finditer(text)]
    blocks = []
    if len({i for _, i in starts}) >= 2:
        merged = []
        for pos, tid in starts:
            if not merged or merged[-1][1] != tid:
                merged.append((pos, tid))
        for k, (pos, tid) in enumerate(merged):
            end = merged[k + 1][0] if k + 1 < len(merged) else len(text)
            blocks.append((text[(0 if k == 0 else pos):end], tid))
    else:
        m = ID_RE.search(text)
        blocks.append((text, m.group(1) if m else None))
    for block, tid in blocks:
        if tid is None:
            reasons.append(SKIP_NO_ID)
            continue
        try:
            one = _read_block(block, tid)
        except Exception:                                               # a bug in reading one block must not stop the file
            one = None
        if one is None:
            reasons.append(SKIP_NO_FIELD)
        else:
            found.append(one)
    return found, reasons


def _read_block(block, tid):
    notes = []
    amount = lambda m, g=1: cents_of(m.group(g)) if m else None
    out = {"site": site_of(block), "tournament_id": tid, "name": "", "buy_in": None, "fee": None, "parts": [], "currency": None, "entrants": None, "prize_pool": None,
           "started": None, "place": None, "prize": None, "bounty": None, "reentries": None, "formats": []}
    m = NAME_RE.search(block)
    if m:
        out["name"] = _clean_name(m.group(1))
    else:
        for line in block.splitlines():
            hit = ID_RE.search(line)
            if hit and hit.group(1) == tid:
                out["name"] = _clean_name(line[hit.end():])
                break
    m = BUYIN_RE.search(block)
    if m:
        parts = [cents_of(g) for g in m.groups() if g]
        if parts and None not in parts:
            out["parts"] = parts
            out["buy_in"] = sum(parts)
            out["fee"] = parts[-1] if len(parts) == 2 else None             # "prize + fee"; three amounts are not labelled unless the text names them (the order varies)
            out["currency"] = currency_of(m.group(0))
    m = POOL_RE.search(block)
    out["prize_pool"] = amount(m)
    if out["currency"] is None and m:
        out["currency"] = currency_of(m.group(0))
    m = _first(ENTRANT_RES, block)
    out["entrants"] = _whole(m.group(1)) if m else None
    m = _first(PLACE_RES, block)
    out["place"] = _whole(m.group(1)) if m else None
    if out["place"] and out["entrants"] and out["place"] > out["entrants"]:
        notes.append("The place was larger than the number of entrants, so it was left blank.")
        out["place"] = None
    m = _first(PRIZE_RES, block)
    if m:
        out["prize"] = cents_of(m.group(1))
        if out["currency"] is None:
            out["currency"] = currency_of(m.group(0))
    elif NO_PRIZE.search(block):
        out["prize"] = 0
    m = BOUNTY_RE.search(block)
    out["bounty"] = amount(m)
    m = _first(REENTRY_RES, block)
    out["reentries"] = int(m.group(1)) if m else None
    m = START_RE.search(block)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if 2000 <= y <= 2100 and 1 <= mo <= 12 and 1 <= d <= 31:
            out["started"] = f"{y:04d}-{mo:02d}-{d:02d}" + (f"T{int(m.group(4)):02d}:{m.group(5)}:{m.group(6) or '00'}" if m.group(4) else "")
    head = (out["name"] + " " + " ".join(block.splitlines()[:3])).lower()
    if out["bounty"] is not None or re.search(r"\bbounty\b|\bpko\b|knock-?out", head):
        out["formats"].append("bounty")
    if re.search(r"freeze-?out", head):
        out["formats"].append("freezeout")
    if re.search(r"re-?entry|\brebuy", head):
        out["formats"].append("re-entry")
    if out["currency"] is None:
        out["currency"] = currency_of(block)
    if not any(out[k] is not None for k in ("buy_in", "entrants", "prize_pool", "place", "prize")):
        return None
    out["missing"] = [k for k in SUMMARY_FIELDS if out[k] in (None, "")]
    out["notes"] = notes
    return out


# ======================================================================== what the hands say
class Acc:
    """One tournament number's hands, taken in order."""

    def __init__(self, site, tid):
        self.site, self.tid = site, tid
        self.hands = self.unbalanced = 0
        self.first_at = self.last_at = None
        self.name, self.parts, self.buy_in, self.fee, self.currency = "", [], None, None, None
        self.formats = []
        self.bounty, self.bounty_lines = 0, 0
        self.stack_first = self.starting = None
        self.last_stack, self.last_bust, self.prev_bust = None, False, False
        self.reentries = []
        self.games = set()

    def add(self, when, known, tags, stack, net, game):
        self.hands += 1
        self.games.add(game)
        if known:
            self.first_at = when if self.first_at is None or when < self.first_at else self.first_at
            self.last_at = when if self.last_at is None or when > self.last_at else self.last_at
        if tags.get("tourney_name") and not self.name:
            self.name = tags["tourney_name"]
        if tags.get("buy_in") and self.buy_in is None:
            self.buy_in, self.fee, self.currency = tags["buy_in"], tags.get("buy_in_fee"), tags.get("currency")
            self.parts = list(tags.get("buy_in_parts") or [])
        if self.currency is None and tags.get("currency"):
            self.currency = tags["currency"]
        for f in tags.get("formats") or []:
            if f not in self.formats:
                self.formats.append(f)
        self.bounty += int(tags.get("bounty_cents") or 0)
        self.bounty_lines += int(tags.get("bounty_lines") or 0)
        if tags.get("unbalanced") or stack is None or stack < 0:
            self.unbalanced += 1                                        # counted, but its chips are not trusted
            return
        if self.stack_first is None:
            self.stack_first = stack
            if tags.get("level") == 1 and stack > 0:
                self.starting = stack
        if self.prev_bust and stack > 0:
            self.reentries.append({"at": when if known else None, "stack": stack, "matches_start": (stack == self.starting) if self.starting is not None else None})
        end = stack + net
        self.prev_bust = stack > 0 and end <= 0
        self.last_stack = max(0, end)
        self.last_bust = self.prev_bust


def scan(conn, only=None):
    """{(site, tournament id): Acc} for the imported tournament hands (optionally just the ids in `only`, digits)."""
    sql = "SELECT id, session_id, seq, played_at, hero_seat, game, result_chips, meta_json FROM hands WHERE source = 'import' AND meta_json LIKE '%\"tournament\":true%'"
    args = []
    if only:
        sql += " AND (" + " OR ".join("meta_json LIKE ?" for _ in only) + ")"
        args = [f'%"{i}"%' for i in only]
    sql += " ORDER BY played_at, session_id, seq"
    out = {}
    for row in conn.execute(sql, args).fetchall():
        meta = json.loads(row["meta_json"])
        tags, origin = meta.get("import_tags") or {}, meta.get("origin") or {}
        tid = str(tags.get("tournament_id") or origin.get("tournament") or "")
        if not tid or (only and tid not in only):
            continue
        site = str(tags.get("site") or origin.get("site") or "")
        stack = tags.get("hero_stack")
        net = int(row["result_chips"])
        scale = int(tags.get("chip_scale") or 1)
        if stack is None:                                               # hands imported before the exact stack was tagged: from the stored record
            rec = conn.execute("SELECT record_z, record_json FROM hands WHERE id = ?", (row["id"],)).fetchone()
            try:
                stack = json.loads(played_module.record_text(rec))["players"][row["hero_seat"]]["stack"]
            except (ValueError, KeyError, IndexError, TypeError):
                stack = None
        acc = out.get((site, tid))
        if acc is None:
            acc = out[(site, tid)] = Acc(site, tid)
        if scale > 1 and stack is not None:                             # a hand written in fractional chips was stored scaled to whole numbers: back to the text's chips
            stack, net = stack / scale, net / scale
        acc.add(row["played_at"], meta.get("time_known") is not False, tags, stack, net, row["game"])
    return out


def load_summaries(conn, keys=None):
    out = {}
    for r in conn.execute("SELECT * FROM tourney_summaries"):
        if keys is not None and (r["site"], r["tournament_id"]) not in keys:
            continue
        out[(r["site"], r["tournament_id"])] = {"site": r["site"], "tournament_id": r["tournament_id"], "name": r["name"], "buy_in": r["buy_in"], "fee": r["fee"],
                                                 "parts": json.loads(r["parts_json"]), "currency": r["currency"], "entrants": r["entrants"], "prize_pool": r["prize_pool"],
                                                 "started": r["started"], "place": r["place"], "prize": r["prize"], "bounty": r["bounty"], "reentries": r["reentries"],
                                                 "formats": json.loads(r["formats_json"]), "source": r["source"], "imported": r["imported"], "notes": json.loads(r["notes_json"])}
    return out


def store_summary(conn, s, source, stamp):
    """Keep one summary (a later file for the same tournament replaces the earlier one)."""
    conn.execute("INSERT OR REPLACE INTO tourney_summaries (site, tournament_id, name, buy_in, fee, parts_json, currency, entrants, prize_pool, started, place, prize, bounty, reentries,"
                 " formats_json, notes_json, source, imported) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (s["site"], s["tournament_id"], s["name"], s["buy_in"], s["fee"], json.dumps(s["parts"]), s["currency"], s["entrants"], s["prize_pool"], s["started"], s["place"],
                  s["prize"], s["bounty"], s["reentries"], json.dumps(s["formats"]), json.dumps(s.get("notes") or []), source[:120], stamp))


def match_summary(summaries, site, tid):
    """The summary for a tournament: the same site and number, or (a summary that did not name its site) the same number when exactly one tournament in the hands has it."""
    hit = summaries.get((site, tid))
    if hit is not None:
        return hit
    blank = summaries.get(("", tid))
    return blank


def _money_cur(c):
    return c if c in tracker.CURRENCIES else None


def proposal(acc, summary):
    """The JSON of one proposal: what is known, where it came from, and the form pre-filled with it (None is blank)."""
    s = summary or {}
    day = acc.first_at[:10] if acc and acc.first_at else (s.get("started") or "")[:10] or None
    parts = (acc.parts if acc and acc.parts else s.get("parts")) or []
    buy_in = (acc.buy_in if acc and acc.buy_in is not None else s.get("buy_in"))
    fee = (acc.fee if acc and acc.buy_in is not None else s.get("fee"))
    currency = _money_cur((acc.currency if acc else None) or s.get("currency"))
    name = (acc.name if acc and acc.name else "") or s.get("name") or ""
    site = (acc.site if acc else None) or s.get("site") or ""
    tid = acc.tid if acc else s["tournament_id"]
    formats = list(dict.fromkeys([*(acc.formats if acc else []), *(s.get("formats") or [])]))
    detected = len(acc.reentries) if acc else 0
    reentries = s["reentries"] if s.get("reentries") is not None else (detected if acc else None)
    differs = bool(acc and s.get("reentries") is not None and s["reentries"] != detected and acc.hands)
    has_result = s.get("place") is not None or s.get("prize") is not None
    bounty_hh = acc.bounty if acc and acc.bounty_lines else None
    bounty = s.get("bounty")
    if bounty is None and s.get("prize") is None:
        bounty = bounty_hh                                              # a summary's total may already hold the bounties, so the text's sum is only used without one
    bust = bool(acc and acc.last_bust)
    fee_cents = fee if (fee is not None and buy_in is not None) else None
    unlabelled = buy_in is not None and fee is None and len(parts) >= 3
    if unlabelled:
        fee_cents = 0                                                   # three amounts the text does not name: the whole total is the cost, no part is called the fee or the bounty
    form = {"name": name or f"{site or 'Imported'} tournament #{tid}", "site": site, "day": day, "buy_in": (buy_in - fee_cents) if fee_cents is not None else None,
            "fee": fee_cents, "currency": currency, "bullets": 1 + (reentries or 0), "field": s.get("entrants"), "place": s.get("place"), "cashed": s.get("prize"),
            "bounty": bounty, "tags": formats}
    return {"site": site, "tournament_id": tid, "name": name, "name_known": bool(name), "buy_in_total": buy_in, "buy_in_parts": parts, "buy_in_parts_labelled": not unlabelled, "currency": currency,
            "formats": formats, "first_at": acc.first_at if acc else None, "last_at": acc.last_at if acc else None, "day": day, "hands": acc.hands if acc else 0,
            "hands_unbalanced": acc.unbalanced if acc else 0, "last_stack": acc.last_stack if acc else None, "ends": "none" if not acc else ("bust" if bust else "stops"),
            "bust": bust, "reentries": detected, "reentry_stacks": acc.reentries if acc else [], "starting_stack": acc.starting if acc else None,
            "first_stack": acc.stack_first if acc else None, "reentries_differ": differs, "summary_reentries": s.get("reentries"),
            "bounty_hh": bounty_hh, "bounty_label": BOUNTY_LABEL if bounty_hh is not None else None,
            "summary": ({k: s.get(k) for k in ("name", "buy_in", "fee", "currency", "entrants", "prize_pool", "started", "place", "prize", "bounty", "reentries", "source", "notes")}
                        if summary else None), "from_summary": has_result, "origin": "summary" if has_result else "hands", "form": form}


class TourneyService:
    """The routes of `tracker/tourneys/*`, on one account's `played.db`."""

    def __init__(self, service):
        self.t = service
        self.history = service.history

    # ---- reading
    def _log_keys(self, conn):
        return {(r["tournament_site"], r["tournament_id"]) for r in conn.execute("SELECT DISTINCT tournament_site, tournament_id FROM tracker_entries WHERE tournament_id <> ''")}

    @staticmethod
    def _logged(keys, site, tid):
        return (site, tid) in keys or ("", tid) in keys

    def _proposals(self, conn, only=None):
        """(proposals, summaries): a proposal for every tournament number in the hands, newest first, with the summary that matches it, and one for a summary whose hands were
        never imported when that summary says the result."""
        found = scan(conn, only)
        summaries = load_summaries(conn)
        by_id = {}
        for (site, tid) in found:
            by_id.setdefault(tid, []).append(site)
        items, used = [], set()
        for (site, tid), acc in found.items():
            key = (site, tid) if (site, tid) in summaries else (("", tid) if ("", tid) in summaries and len(by_id[tid]) == 1 else None)
            if key:
                used.add(key)
            items.append(proposal(acc, summaries[key] if key else None))
        for key, s in summaries.items():
            if key in used or (only and key[1] not in only) or (key[0] == "" and key[1] in by_id):
                continue
            if s["place"] is not None or s["prize"] is not None:
                items.append(proposal(None, s))
        items.sort(key=lambda p: p["first_at"] or p["day"] or "", reverse=True)
        return items, summaries

    def find(self, data):
        include = data.get("include_dismissed", False)
        if type(include) is not bool:
            raise TourneyError("include_dismissed must be true or false")
        offset, limit = data.get("offset", 0), data.get("limit", MAX_LISTED)
        if type(offset) is not int or type(limit) is not int or offset < 0 or not 1 <= limit <= MAX_LISTED:
            raise TourneyError(f"offset must be 0 or more and limit from 1 to {MAX_LISTED}")
        empty = {"proposals": [], "total": 0, "offset": offset, "limit": limit, "in_log": 0, "dismissed": 0, "busts": 0, "summaries": 0, "bust_rule": BUST_RULE, "reentry_rule": REENTRY_RULE,
                 "hands_tournaments": 0, "currencies": list(tracker.CURRENCIES)}

        def work(conn):
            items, summaries = self._proposals(conn)
            keys = self._log_keys(conn)
            gone = {(r["site"], r["tournament_id"]) for r in conn.execute("SELECT site, tournament_id FROM tourney_dismissed")}
            open_items = [p for p in items if not self._logged(keys, p["site"], p["tournament_id"])]
            dismissed = [p for p in open_items if (p["site"], p["tournament_id"]) in gone]
            shown = open_items if include else [p for p in open_items if (p["site"], p["tournament_id"]) not in gone]
            for p in shown:
                p["dismissed"] = (p["site"], p["tournament_id"]) in gone
            return {**empty, "proposals": shown[offset:offset + limit], "total": len(shown), "in_log": len(items) - len(open_items), "dismissed": len(dismissed),
                    "busts": sum(1 for p in shown if p["bust"] and not p["dismissed"]), "summaries": len(summaries), "hands_tournaments": sum(1 for p in items if p["hands"])}
        return self.t._read(work, empty)

    def result(self, data):
        """The money result the log holds for a tournament number (the Win rate page shows it beside the chip result)."""
        tid = self._id(data.get("tournament_id"))
        site = data.get("site", "")
        if type(site) is not str or len(site) > tracker.MAX_LABEL:
            raise TourneyError("site must be text")

        def work(conn):
            rows = [tracker.entry_of(r) for r in conn.execute(f"SELECT {tracker.ENTRY_COLUMNS} FROM tracker_entries WHERE tournament_id = ? ORDER BY day, created", (tid,))
                    if not site or not r["tournament_site"] or r["tournament_site"] == site]
            if not rows:
                return {"found": False, "tournament_id": tid}
            cur = {}
            for r in rows:
                c = cur.setdefault(r["currency"], {"currency": r["currency"], "paid": 0, "returned": 0, "cashed": 0, "bounty": 0, "bullets": 0})
                c["paid"] += r["paid"]; c["returned"] += r["returned"]; c["cashed"] += r["cashed"]; c["bounty"] += r["bounty"]; c["bullets"] += r["bullets"]
            for c in cur.values():
                c["net"] = c["returned"] - c["paid"]
            return {"found": True, "tournament_id": tid, "entries": [{k: r[k] for k in ("id", "name", "day", "currency", "bullets", "place", "field", "cashed", "bounty", "paid", "returned", "net")}
                                                                    for r in rows], "totals": list(cur.values())}
        return self.t._read(work, {"found": False, "tournament_id": tid})

    # ---- writing: only on a click
    @staticmethod
    def _id(value):
        if type(value) is not str or not ID_TEXT.fullmatch(value):
            raise TourneyError("A tournament number is digits only")
        return value

    @staticmethod
    def _site(value):
        if value is None:
            return ""
        if type(value) is not str or len(value) > tracker.MAX_LABEL or re.search(r"[\x00-\x1f\x7f]", value):
            raise TourneyError("site must be text")
        return value.strip()

    def dismiss(self, data):
        tid, site = self._id(data.get("tournament_id")), self._site(data.get("site"))
        undo = data.get("undo", False)
        if type(undo) is not bool:
            raise TourneyError("undo must be true or false")
        stamp = self.history._stamp()

        def work(conn):
            if undo:
                conn.execute("DELETE FROM tourney_dismissed WHERE site = ? AND tournament_id = ?", (site, tid))
            else:
                conn.execute("INSERT OR REPLACE INTO tourney_dismissed (site, tournament_id, dismissed) VALUES (?,?,?)", (site, tid, stamp))
            return {"site": site, "tournament_id": tid, "dismissed": not undo, "count": conn.execute("SELECT COUNT(*) FROM tourney_dismissed").fetchone()[0]}
        return self.t._write(work)

    def _insert(self, conn, fields, stamp):
        return self.t._insert_entry(conn, fields, stamp)

    def add(self, data):
        """Add ONE proposal to the log, with what the person typed or confirmed. The place, field and cash are never filled in for them: a cash is typed, or `no_cash` is true."""
        tid, site = self._id(data.get("tournament_id")), self._site(data.get("site"))
        no_cash = data.get("no_cash", False)
        if type(no_cash) is not bool:
            raise TourneyError("no_cash must be true or false")
        if no_cash and data.get("cashed") not in (None, 0):
            raise TourneyError("An entry marked as no cash cannot also have a cash")
        if not no_cash and data.get("cashed") is None:
            raise TourneyError("Type what you cashed, or mark this tournament as no cash.")
        stamp = self.history._stamp()

        def work(conn):
            if self._logged(self._log_keys(conn), site, tid):
                raise TourneyError("That tournament is already in your log.")
            items, _ = self._proposals(conn, {tid})
            mine = next((p for p in items if p["tournament_id"] == tid and p["site"] == site), None) or next((p for p in items if p["tournament_id"] == tid and not site), None)
            if mine is None:
                raise TourneyError("That tournament was not found in your imported hands or summary files.")
            form = mine["form"]
            body = {k: data[k] for k in ("name", "day", "buy_in", "fee", "currency", "bullets", "field", "place", "cashed", "bounty", "note", "tags", "game") if k in data}
            for k in ("name", "day", "buy_in", "fee", "currency", "bullets"):         # what the hands (or the summary) say, where the person sent nothing
                if body.get(k) is None and form.get(k) is not None:
                    body[k] = form[k]
            if "tags" not in body:
                body["tags"] = form["tags"]
            if no_cash:
                body["cashed"] = 0
            body["site"] = data["site_label"] if "site_label" in data else mine["site"]
            fields = self.t._entry_fields(conn, {**body, "event": None})
            fields.update(tournament_id=tid, tournament_site=mine["site"], origin=mine["origin"])
            eid = self._insert(conn, fields, stamp)
            conn.execute("DELETE FROM tourney_dismissed WHERE site = ? AND tournament_id = ?", (mine["site"], tid))
            return {"entry": tracker.entry_of(conn.execute(f"SELECT {tracker.ENTRY_COLUMNS} FROM tracker_entries WHERE id = ?", (eid,)).fetchone())}
        return self.t._write(work)

    def add_no_cash(self, data):
        """"Add all as no cash" for busts: each listed tournament that the hands show busting, with nothing else saying it paid, is added with a cash of 0 and the place and field
        left blank. Anything that does not qualify is listed with its reason and is not added."""
        if data.get("confirm") is not True:
            raise TourneyError("Confirm: these tournaments are added as no cash, with the place and field left blank.")
        items = data.get("items")
        if type(items) is not list or not 1 <= len(items) <= MAX_NO_CASH:
            raise TourneyError(f"items must be a list of 1 to {MAX_NO_CASH} tournaments")
        wanted = []
        for it in items:
            if type(it) is not dict:
                raise TourneyError("Each item is a site and a tournament number")
            wanted.append((self._site(it.get("site")), self._id(it.get("tournament_id"))))
        stamp = self.history._stamp()

        def work(conn):
            ids = {t for _, t in wanted}
            proposals, _ = self._proposals(conn, ids if len(ids) <= 5 else None)
            by = {(p["site"], p["tournament_id"]): p for p in proposals}
            keys = self._log_keys(conn)
            gone = {(r["site"], r["tournament_id"]) for r in conn.execute("SELECT site, tournament_id FROM tourney_dismissed")}
            added, skipped = [], []
            for site, tid in dict.fromkeys(wanted):
                p = by.get((site, tid))
                why = None
                if p is None:
                    why = "not found in your imported hands"
                elif self._logged(keys, site, tid):
                    why = "already in your log"
                elif (site, tid) in gone:
                    why = "dismissed"
                elif not p["bust"]:
                    why = "the hand histories do not show you busting (the history simply stops)"
                elif p["summary"] and p["summary"].get("prize"):
                    why = "a summary file says it paid"
                elif not p["day"]:
                    why = "no date: the hands carry no time"
                elif p["form"]["buy_in"] is None or p["form"]["fee"] is None or p["form"]["currency"] is None:
                    why = "the buy-in, fee or currency is not known from the hands: add it with the form"
                if why:
                    skipped.append({"site": site, "tournament_id": tid, "reason": why})
                    continue
                f = p["form"]
                body = {"name": f["name"], "site": p["site"], "day": f["day"], "buy_in": f["buy_in"], "fee": f["fee"], "currency": f["currency"], "bullets": f["bullets"], "field": f["field"],
                        "place": f["place"], "cashed": 0, "bounty": f["bounty"] or 0, "tags": f["tags"], "event": None}
                try:
                    fields = self.t._entry_fields(conn, body)
                except tracker.TrackerError as e:
                    skipped.append({"site": site, "tournament_id": tid, "reason": str(e)})
                    continue
                fields.update(tournament_id=tid, tournament_site=p["site"], origin=p["origin"])
                self._insert(conn, fields, stamp)
                added.append({"site": site, "tournament_id": tid})
            return {"added": len(added), "skipped": skipped, "added_items": added}
        return self.t._write(work)
