"""Import text hand histories into the played-hand database (`played.db`).

Three text formats are read and turned into the site's own replayable hand record (see `hands.py`):
  1. PokerStars-style text for Hold'em and Omaha cash and tournament hands,
  2. the Hands tab's own action lines, many hands separated by blank lines (see `SITE_FORMAT_HELP`),
  3. PHH, the open Poker Hand History format (PokerKit's own reader is used for the file itself).

Nothing is guessed. A hand is stored only when `hands.replay` accepts it AND the result the engine works out matches
what the text says (each player's collected chips, the total pot, the side pots, the rake). A hand that does not verify is
listed in the import report with its line numbers and a reason. Money is converted to whole units exactly (cents for cash
amounts with a currency sign, chips otherwise); an amount that is not a whole number of units is a failure, not a rounding.

Importing never opens a network connection. Folder import only reads, and never writes to that folder.
"""
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import hands as hands_module
from . import played as played_module
from .hands import HandError, normalize, parse_cards, replay
from .variants import VARIANTS

MAX_TOTAL_BYTES = 10 * 1024 * 1024             # text sent from the browser (files and pasted text together)
MAX_REQUEST_BYTES = 12 * 1024 * 1024           # the JSON request that carries it
FOLDER_MAX_FILES = 200
FOLDER_MAX_FILE = 10 * 1024 * 1024
FOLDER_MAX_TOTAL = 50 * 1024 * 1024
EXTENSIONS = (".txt", ".phh", ".phhs")
CHUNK = 100                                    # hands per database transaction
MAX_LISTED = 300                               # failures listed in a preview (the report keeps up to MAX_REPORTED)
MAX_REPORTED = 3000
FORMATS = {"pokerstars": "PokerStars-style text", "site": "Hand Lab action lines", "phh": "PHH (Poker Hand History)", "gg": "GGPoker / PokerCraft text"}
SESSION_RULE = "One session per table name in each file (and per hero name), in the order the hands appear."

SITE_FORMAT_HELP = (
    "Title: Bluff catch\n"
    "Game: nlhe\n"
    "Blinds: 50/100 ante 10\n"
    "Hero: Alice\n"
    "Player: Alice 10000 AhKd\n"
    "Player: Bob 9500\n"
    "Board: Jh Qs 7s Th 3d\n"
    "Alice: raise 300\n"
    "Bob: call\n")


class Fail(Exception):
    """A hand that could not be imported: why, and the line of the text it is about."""

    def __init__(self, reason, line=None):
        super().__init__(reason)
        self.reason, self.line, self.names, self.fractional = reason, line, {}, False


# ---------- small shared helpers ----------
def _lines(text):
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    return [line[1:] if line[:1] == "\ufeff" else line for line in text.split("\n")]          # a byte-order mark can also begin a later line (files joined end to end)


CURRENCY_SYMBOLS = "$€£₮¥₹₩₽"                 # signs an amount may carry; only $, € and £ are named as a currency, the others are kept as written
THOUSANDS = re.compile(r"^\d{1,3}(?:,\d{3})+(?:\.\d+)?$")


def to_units(token, cash, line=None, scale=1):
    """An amount written in the text as whole units: cents when `cash`, chips (times `scale`) otherwise. Exact, or a failure. A comma is read only as a thousands separator
    ("1,234.50"); "1,5" is not guessed at. `scale` is 1 unless a tournament hand writes fractional chips and every amount of the hand is scaled to whole numbers."""
    clean = token.strip().lstrip(CURRENCY_SYMBOLS).strip()
    if "," in clean:
        if not THOUSANDS.match(clean):
            raise Fail(f"'{token}' has a comma that is not a thousands separator, so the amount is not read (nothing is guessed)", line)
        clean = clean.replace(",", "")
    try:
        value = Decimal(clean)
    except InvalidOperation:
        raise Fail(f"'{token}' is not an amount", line) from None
    scaled = value * 100 if cash else value * scale
    if scaled != scaled.to_integral_value():
        failure = Fail(f"{token} is not a whole number of {'cents' if cash else 'chips'}, and nothing is rounded", line)
        failure.fractional = not cash
        raise failure
    return int(scaled)


def layer_pots(contributions, live):
    """The main pot and side pots from what each player put in (uncalled chips already taken out): the pot for each level
    of commitment, merged while the same players are still eligible for it. Lowest level first."""
    pots, last, previous = [], None, 0
    for level in sorted({c for c in contributions.values() if c > 0}):
        amount = sum(min(c, level) - min(c, previous) for c in contributions.values())
        eligible = frozenset(n for n in live if contributions[n] >= level)
        if pots and eligible == last:
            pots[-1] += amount
        else:
            pots.append(amount)
        last, previous = eligible, level
    return pots


def _iso(year, month, day, hour=0, minute=0, second=0):
    try:
        return datetime(year, month, day, hour, minute, second).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return None


# ---------- format 1: PokerStars-style text ----------
GAMES = {("Hold'em", "No Limit"): "nlhe", ("Omaha", "Pot Limit"): "plo", ("5 Card Omaha", "Pot Limit"): "plo5",
         ("6 Card Omaha", "Pot Limit"): "plo6", ("Omaha Hi/Lo", "Pot Limit"): "plo8", ("5 Card Omaha Hi/Lo", "Pot Limit"): "bigo"}
HEADER = re.compile(r"^(?P<site>[^#\n]*?)\bHand #(?P<id>\d+):\s*(?P<rest>.*)$")
GAME = re.compile(r"(?P<game>(?:[56] Card )?(?:Hold'em|Omaha(?: Hi/Lo)?))\s+(?P<limit>No Limit|Pot Limit|Limit)")
LEVEL = re.compile(r"Level\s+[IVXLCDM\d]+\s*\((?P<sb>[\d,]+)/(?P<bb>[\d,]+)\)")
CASH_BLINDS = re.compile(r"\((?P<c1>[$€£]?)(?P<sb>[\d.,]+)\s*/\s*(?P<c2>[$€£]?)(?P<bb>[\d.,]+)(?:\s+(?P<code>[A-Z]{3}))?\)")
STAMP = re.compile(r"(\d{4})/(\d{2})/(\d{2})\s+(\d{1,2}):(\d{2}):(\d{2})(?:\s+([A-Z]{1,5}))?")
TABLE = re.compile(r"^Table '(?P<name>.*)'.*?Seat #(?P<button>\d+) is the button")
SEAT = re.compile(r"^Seat (?P<seat>\d+): (?P<name>.+?) \((?P<stack>[^\s,)]+) in chips[^)]*\)(?P<tail>.*)$")
AMT = r"[$€£]?\d[\d,]*(?:\.\d+)?"
ALL_IN = r"(?: and is all-in)?"
STREET = re.compile(r"^\*\*\* (?P<street>FLOP|TURN|RIVER) \*\*\* \[(?P<old>[^\]]*)\](?: \[(?P<new>[^\]]*)\])?")
NOISE = re.compile(r"(?: leaves the table| joins the table| has timed out(?: while (?:being )?disconnected)?| has returned"
                   r"| is disconnected| is connected| will be allowed to play after the button| is sitting out| said, .*"
                   r"| was removed from the table.*| finished the tournament in .*| wins the tournament.*"
                   r"| wins the \$?[\d.,]+ .*| re-buys.*| has left the table.*)$")
LOOSE_NOISE = re.compile(r"^(?:Dealer:.*|.* said, .*|.*: sits out|.*: is sitting out)$")


def _name_of(line, names):
    """The player a line starts with, found from the seat list (names can hold spaces): (name, text after it)."""
    for name in names:
        if line.startswith(name + ": "):
            return name, line[len(name) + 2:], True
        if line.startswith(name + " "):
            return name, line[len(name) + 1:], False
    return None, line, False


def _cards(text, what, line):
    try:
        return parse_cards(text, what)
    except HandError as exc:
        raise Fail(str(exc), line) from None


def parse_pokerstars_hand(chunk, filename):
    """One hand: `chunk` is [(line number, text)]. Returns the parsed hand or raises Fail."""
    names_seen = {}
    try:
        return _pokerstars(chunk, filename, names_seen)
    except Fail as fail:
        fail.names = names_seen
        raise


def _pokerstars(chunk, filename, names_seen):
    first, head = chunk[0]
    m = HEADER.match(head)
    rest = m["rest"]
    tournament = bool(re.search(r"Tournament #\d+", rest))
    g = GAME.search(rest)
    if not g:
        raise Fail("the game is not recognised on the header line", first)
    key = GAMES.get((g["game"], g["limit"]))
    if key is None:
        raise Fail(f"{g['game']} {g['limit']} is not supported (the site replays No-Limit Hold'em and the Pot-Limit Omaha games)", first)
    cash, currency, nominal = False, None, None
    if tournament:
        lv = LEVEL.search(rest)
        if lv:
            nominal = (int(lv["sb"].replace(",", "")), int(lv["bb"].replace(",", "")))
    else:
        cb = CASH_BLINDS.search(rest)
        if cb:
            cash = bool(cb["c1"] or cb["c2"] or cb["code"])
            currency = cb["code"] or {"$": "USD", "€": "EUR", "£": "GBP"}.get(cb["c1"] or cb["c2"])
            nominal = (to_units(cb["sb"], cash, first), to_units(cb["bb"], cash, first))
    stamp = STAMP.search(rest)
    played, zone = None, None
    if stamp:
        played, zone = _iso(*(int(x) for x in stamp.groups()[:6])), stamp.group(7)
    # --- table and seats ---
    if len(chunk) < 2 or not (t := TABLE.match(chunk[1][1])):
        raise Fail("the Table line is missing after the hand header", chunk[min(1, len(chunk) - 1)][0])
    table, button = t["name"], int(t["button"])
    seats, i = {}, 2
    while i < len(chunk) and (s := SEAT.match(chunk[i][1])):
        number = int(s["seat"])
        if number in seats:
            raise Fail(f"seat {number} is listed twice", chunk[i][0])
        tail = s["tail"].strip()
        seats[number] = {"name": s["name"], "token": s["stack"], "out": "sitting out" in tail or "out of hand" in tail, "line": chunk[i][0]}
        names_seen[s["name"]] = f"Seat {number}"
        i += 1
    if len(seats) < 2:
        raise Fail("fewer than two seats are listed", chunk[min(i, len(chunk) - 1)][0])
    if not tournament and not cash and any(c in seats[n]["token"] for n in seats for c in "$€£"):
        cash = True
    for number, seat in seats.items():
        seat["stack"] = to_units(seat["token"], cash, seat["line"])
    names = sorted((s["name"] for s in seats.values()), key=len, reverse=True)
    seat_of_name = {s["name"]: n for n, s in seats.items()}
    if len(seat_of_name) != len(seats):
        raise Fail("two seats have the same player name", first)
    # --- the hand itself ---
    invested = {n: 0 for n in names}
    street_bet = {n: 0 for n in names}
    returned, collected = {}, {}
    posts, ante_posts, actions, action_lines = [], {}, [], []
    cards, dealt, board, folded = {n: [] for n in names}, [], [], set()
    shown_summary = {}
    stated = {"total": None, "rake": 0, "pots": [], "board": None}
    section, top = "pre", 0

    def amount(token, no):
        return to_units(token, cash, no)

    def set_cards(name, found, no, how):
        if cards[name] and cards[name] != found:
            raise Fail(f"{name}'s cards are given twice and differ ({how})", no)
        cards[name] = found

    for no, raw in chunk[i:]:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("*** "):
            if re.match(r"^\*\*\* (FIRST|SECOND|THIRD)\b", line) or "RUN" in line.split("***")[1]:
                raise Fail("run it twice (more than one board) is not supported", no)
            if line.startswith("*** HOLE CARDS ***"):
                section = "play"
            elif line.startswith("*** SUMMARY ***"):
                section = "summary"
            elif line.startswith("*** SHOW DOWN ***") or line.startswith("*** SHOWDOWN ***"):
                section = "play"
            elif (st := STREET.match(line)):
                section = "play"
                old = _cards(st["old"], "board", no)
                new = _cards(st["new"], "board", no) if st["new"] else []
                found = old + new
                want = {"FLOP": 3, "TURN": 4, "RIVER": 5}[st["street"]]
                if len(found) != want or (board and found[:len(board)] != board):
                    raise Fail(f"the {st['street'].lower()} does not follow the board before it", no)
                board = found
                street_bet = {n: 0 for n in names}
            else:
                raise Fail(f"section line not understood: {line[:40]}", no)
            continue
        if section == "summary":
            if line.startswith("Total pot"):
                total = re.match(rf"Total pot ({AMT})", line)
                stated["total"] = amount(total[1], no) if total else None
                stated["pots"] = [(kind, amount(a, no)) for kind, a in re.findall(rf"(Main pot|Side pot(?:-\d+)?) ({AMT})", line)]
                for word in ("Rake", "Jackpot"):
                    r = re.search(rf"\b{word} ({AMT})", line)
                    if r:
                        stated["rake"] += amount(r[1], no)
            elif line.startswith("Board"):
                stated["board"] = _cards(re.search(r"\[([^\]]*)\]", line)[1] if "[" in line else "", "board", no)
            elif (sl := re.match(r"^Seat (\d+): (.*)$", line)) and int(sl[1]) in seats:
                shown = re.search(r"\b(?:showed|mucked) \[([^\]]+)\]", sl[2])
                if shown:
                    shown_summary[seats[int(sl[1])]["name"]] = (_cards(shown[1], "shown cards", no), no)
            continue
        name, body, colon = _name_of(line, names)
        if line.startswith("Uncalled bet"):
            u = re.match(rf"^Uncalled bet \(({AMT})\) returned to (.+)$", line)
            if not u or u[2] not in seat_of_name:
                raise Fail("the uncalled-bet line is not understood", no)
            returned[u[2]] = returned.get(u[2], 0) + amount(u[1], no)
            continue
        if line.startswith("Dealt to "):
            who = next((n for n in names if line.startswith("Dealt to " + n)), None)
            if who is None:
                raise Fail("'Dealt to' names someone who is not in the seat list", no)
            shown = re.match(r"^Dealt to .*? \[([^\]]+)\]", line)
            if shown:
                set_cards(who, _cards(shown[1], f"{who}'s cards", no), no, "Dealt to")
                dealt.append(who)
            continue
        if name is None:
            if LOOSE_NOISE.match(line):
                continue
            raise Fail(f"line not understood: {line[:50]}", no)
        if not colon:
            c = re.match(rf"^collected ({AMT}) from (?:the )?(?:main |side )?pot(?:[ -]?\d+)?\s*$", body)
            if c:
                collected[name] = collected.get(name, 0) + amount(c[1], no)
                continue
            if NOISE.match(" " + body):
                continue
            raise Fail(f"line not understood: {line[:50]}", no)
        # a line "Name: what they did"
        body = re.sub(r"\s*\[[^\]]*timed out[^\]]*\]\s*$", "", body)
        if (p := re.match(rf"^posts the ante ({AMT}){ALL_IN}$", body)):
            if section != "pre":
                raise Fail("an ante is posted after the cards are dealt", no)
            ante_posts[name] = amount(p[1], no)
            invested[name] += ante_posts[name]
            continue
        if (p := re.match(rf"^posts (small|big) blind ({AMT}){ALL_IN}$", body)):
            if section != "pre":
                raise Fail("a blind is posted after the cards are dealt", no)
            value = amount(p[2], no)
            posts.append((p[1], name, value, no))
            invested[name] += value
            street_bet[name] += value
            continue
        if re.match(r"^posts (small & big blinds|a dead|the straddle|straddle)", body) or body.startswith("posts"):
            raise Fail("this post (a dead blind, a blind posted by a new player, or a straddle) is not something the site can replay", no)
        if body in ("sits out", "is sitting out"):
            continue
        if section == "pre":
            raise Fail(f"{name}: an action before the cards are dealt", no)
        if (p := re.match(r"^shows \[([^\]]+)\]", body)):
            set_cards(name, _cards(p[1], f"{name}'s cards", no), no, "shown")
            continue
        if body in ("mucks hand", "doesn't show hand") or re.match(r"^mucks hand", body):
            continue
        top_bet = max(street_bet.values())
        if body == "folds":
            actions.append({"player": name, "action": "fold"}); folded.add(name)
        elif body == "checks":
            actions.append({"player": name, "action": "check"})
        elif (p := re.match(rf"^calls ({AMT}){ALL_IN}$", body)):
            value = amount(p[1], no)
            invested[name] += value
            street_bet[name] += value
            actions.append({"player": name, "action": "call"})
        elif (p := re.match(rf"^bets ({AMT}){ALL_IN}$", body)):
            value = amount(p[1], no)
            invested[name] += value - street_bet[name]
            street_bet[name] = value
            actions.append({"player": name, "action": "bet", "amount": value})
        elif (p := re.match(rf"^raises ({AMT}) to ({AMT}){ALL_IN}$", body)):
            by, to = amount(p[1], no), amount(p[2], no)
            if to - top_bet != by:
                raise Fail(f"{name} 'raises {p[1]} to {p[2]}' but the bet to beat was {top_bet}", no)
            invested[name] += to - street_bet[name]
            street_bet[name] = to
            actions.append({"player": name, "action": "raise", "amount": to})
        else:
            raise Fail(f"{name}: action not understood: {body[:40]}", no)
        action_lines.append(no)
    if not collected:
        raise Fail("no 'collected' line: the result of the hand is not in the text", chunk[-1][0])
    # --- who sits where ---
    active = sorted(n for n, s in seats.items() if not s["out"])
    if len(active) < 2 or len(active) > 9:
        raise Fail(f"{len(active)} players are dealt in; the site replays 2 to 9", first)
    small = [p for p in posts if p[0] == "small"]
    big = [p for p in posts if p[0] == "big"]
    if len(small) != 1 or len(big) != 1:
        raise Fail("the hand does not have exactly one small blind and one big blind post (a missed or dead blind is not something the site can replay)", posts[0][3] if posts else first)
    sb_name, bb_name = small[0][1], big[0][1]
    for who in (sb_name, bb_name):
        if seat_of_name[who] not in active:
            raise Fail(f"{who} posts a blind while sitting out", small[0][3])

    def after(seat):
        return next((s for s in active if s > seat), active[0])
    sb_seat, bb_seat = seat_of_name[sb_name], seat_of_name[bb_name]
    if len(active) == 2:
        if sb_seat != button or bb_seat == button:
            raise Fail("heads-up, the small blind must be on the button", small[0][3])
    elif sb_seat != after(button) or bb_seat != after(sb_seat):
        raise Fail("the blinds were not posted by the next two seated players after the button (a dead or missed blind), which the site cannot replay", small[0][3])
    ring = active[active.index(sb_seat):] + active[:active.index(sb_seat)]
    order = [seats[s]["name"] for s in ring]
    for who in invested:                              # everyone who is not dealt in must have done nothing
        if seat_of_name[who] not in active and (invested[who] or any(a["player"] == who for a in actions)):
            raise Fail(f"{who} is listed as sitting out but takes part in the hand", first)
    stacks = {seats[s]["name"]: seats[s]["stack"] for s in active}
    # --- antes and blinds against the header ---
    ante = 0
    if ante_posts:
        ante = max(ante_posts.values())
        for who in order:
            if ante_posts.get(who) != min(ante, stacks[who]):
                raise Fail(f"{who} did not post the ante the others posted ({ante}); the site replays an ante from every player", first)
    small_value = nominal[0] if nominal else small[0][2]
    big_value = nominal[1] if nominal else big[0][2]
    if small[0][2] != min(small_value, stacks[sb_name] - ante_posts.get(sb_name, 0)) or big[0][2] != min(big_value, stacks[bb_name] - ante_posts.get(bb_name, 0)):
        raise Fail(f"the blinds posted ({small[0][2]}/{big[0][2]}) are not the table's blinds ({small_value}/{big_value})", small[0][3])
    for who in collected:
        if who not in stacks:
            raise Fail(f"{who} collects chips but is not in the hand", first)
    # --- summary details ---
    for who, (found, no) in shown_summary.items():
        if who in stacks and not cards[who]:
            cards[who] = found
        elif who in stacks and cards[who] != found:
            raise Fail(f"{who}'s cards in the summary differ from the ones shown", no)
    if stated["board"] is not None and stated["board"] != board:
        raise Fail("the board in the summary differs from the board dealt", chunk[-1][0])
    net_invested = {n: invested[n] - returned.get(n, 0) for n in order}
    if any(v < 0 for v in net_invested.values()):
        raise Fail("an uncalled bet returned is larger than the chips the player put in", first)
    expected = {"net": {n: collected.get(n, 0) - net_invested[n] for n in order}, "rake": stated["rake"], "total": stated["total"],
                "pots": [a for _, a in stated["pots"]], "collected": {n: collected.get(n, 0) for n in order},
                "invested": net_invested, "live": [n for n in order if n not in folded]}
    mine = [n for n in dealt if len(cards[n]) >= 1]
    record = {"title": f"{g['game']} {nominal[0]}/{nominal[1]} #{m['id']}" if nominal else f"{g['game']} #{m['id']}",
              "variant": key, "source": f"Imported from PokerStars-style text: {filename}"[:200],
              "blinds": {"small": small_value, "big": big_value, "ante": ante},
              "players": [{"name": n, "stack": stacks[n], "cards": cards[n]} for n in order], "board": board, "actions": actions}
    record["title"] = record["title"][:120]
    return {"record": record, "format": "pokerstars", "hero": mine[0] if len(mine) == 1 else None, "hero_candidates": mine,
            "unit": "cents" if cash else "chips", "currency": currency, "time": played, "time_zone": zone, "table": table,
            "origin": {"site": m["site"].strip() or "PokerStars", "hand": m["id"], "tournament": (re.search(r"Tournament #(\d+)", rest) or [None, None])[1]},
            "seat_numbers": {seats[s]["name"]: s for s in active}, "expected": expected, "action_lines": action_lines,
            "line_from": first, "line_to": chunk[-1][0], "label": f"#{m['id']}", "tournament": tournament}


def split_pokerstars(lines):
    """[(first line number, [(line number, text)])] for each hand, and the numbers of non-blank lines before the first hand."""
    starts = [i for i, text in enumerate(lines) if HEADER.match(text) and not text[:1].isspace()]
    stray = [i + 1 for i in range(starts[0]) if lines[i].strip()] if starts else []
    chunks = []
    for k, start in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(lines)
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        chunks.append([(n + 1, lines[n]) for n in range(start, end)])
    return chunks, stray


# ---------- format 2: the site's own action lines ----------
SITE_GAMES = {"nlhe": "nlhe", "holdem": "nlhe", "nolimitholdem": "nlhe", "texasholdem": "nlhe", "plo": "plo", "omaha": "plo",
              "potlimitomaha": "plo", "plo5": "plo5", "5cardplo": "plo5", "5cardomaha": "plo5", "plo6": "plo6", "6cardplo": "plo6",
              "6cardomaha": "plo6", "plo8": "plo8", "plohilo": "plo8", "omahahilo": "plo8", "omaha8": "plo8", "bigo": "bigo",
              "5cardplo8": "bigo"}
SITE_KEYS = ("title", "game", "source", "blinds", "ante", "played", "hero", "player", "board", "net")
SITE_ACTION = re.compile(r"^(.+?)\s*:\s*(fold|check|call|bet|raise|allin|all-in|all in)s?\s*(?:to\s*)?([\d,]*)$", re.I)
SITE_PLAYER = re.compile(r'^(?:"(?P<q>[^"]+)"|(?P<n>\S+))\s+(?P<stack>[\d,]+)(?:\s+(?P<cards>.+))?$')


def parse_site_hand(block, filename):
    names_seen = {}
    try:
        return _site(block, filename, names_seen)
    except Fail as fail:
        fail.names = names_seen
        raise


def _site(block, filename, names_seen):
    first = block[0][0]
    f = {"title": None, "game": "nlhe", "source": None, "ante": 0, "played": None, "hero": None, "board": [], "net": None}
    blinds, players, actions, action_lines = None, [], [], []
    for no, raw in block:
        line = raw.strip()
        key = line.split(":", 1)[0].strip().lower() if ":" in line else ""
        if key in SITE_KEYS and not SITE_ACTION.match(line):
            value = line.split(":", 1)[1].strip()
            if key == "player":
                p = SITE_PLAYER.match(value)
                if not p:
                    raise Fail('a Player line is "Player: Name stack cards", for example "Player: Alice 10000 AhKd" (a name with spaces goes in quotes)', no)
                name = p["q"] or p["n"]
                names_seen[name] = f"Seat {len(players) + 1}"
                players.append({"name": name, "stack": int(p["stack"].replace(",", "")), "cards": _cards(p["cards"] or "", f"{name}'s cards", no)})
            elif key == "blinds":
                b = re.match(r"^(\d[\d,]*)\s*/\s*(\d[\d,]*)(?:\s+ante\s+(\d[\d,]*))?$", value, re.I)
                if not b:
                    raise Fail('Blinds is written like "50/100" or "50/100 ante 10"', no)
                blinds = (int(b[1].replace(",", "")), int(b[2].replace(",", "")))
                if b[3]:
                    f["ante"] = int(b[3].replace(",", ""))
            elif key == "ante":
                if not re.fullmatch(r"\d[\d,]*", value):
                    raise Fail("Ante is a whole number", no)
                f["ante"] = int(value.replace(",", ""))
            elif key == "game":
                code = SITE_GAMES.get(re.sub(r"[^a-z0-9]", "", value.lower()))
                if code is None:
                    raise Fail(f"Game '{value[:30]}' is not one the site can replay (use nlhe, plo, plo5, plo6, plo8 or bigo)", no)
                f["game"] = code
            elif key == "board":
                f["board"] = _cards(value, "Board", no)
            elif key == "played":
                d = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?$", value)
                iso = _iso(*(int(x or 0) for x in d.groups())) if d else None
                if not iso:
                    raise Fail('Played is written like "2024-03-11 20:15"', no)
                f["played"] = iso
            elif key == "net":
                f["net"] = {}
                for part in value.split(","):
                    n = re.match(r"^\s*(.+?)\s*[: ]\s*([+\-−]?\d[\d,]*)\s*$", part)
                    if not n:
                        raise Fail('Net is written like "Net: Alice +1200, Bob -1200"', no)
                    f["net"][n[1]] = int(n[2].replace("−", "-").replace(",", ""))
            else:
                f[key] = value
            continue
        a = SITE_ACTION.match(line)
        if not a:
            raise Fail(f"line not understood: {line[:50]} (write an action as \"Name: raise 6000\")", no)
        action = {"player": a[1].strip(), "action": a[2].lower().replace(" ", "").replace("-", "")}
        if a[3]:
            action["amount"] = int(a[3].replace(",", ""))
        actions.append(action)
        action_lines.append(no)
    if blinds is None:
        raise Fail("a Blinds line is needed (for example Blinds: 50/100)", first)
    if len(players) < 2:
        raise Fail("two or more Player lines are needed", first)
    record = {"title": (f["title"] or f"Imported hand at line {first}")[:120], "variant": f["game"],
              "source": (f["source"] or f"Imported from Hand Lab action lines: {filename}")[:200],
              "blinds": {"small": blinds[0], "big": blinds[1], "ante": f["ante"]}, "players": players, "board": f["board"], "actions": actions}
    names = [p["name"] for p in players]
    hero = None
    if f["hero"]:
        hero = next((n for n in names if n.lower() == f["hero"].lower()), None)
        if hero is None:
            raise Fail(f"Hero {f['hero'][:30]} is not one of the Player lines", first)
    elif sum(1 for p in players if p["cards"]) == 1:
        hero = next(p["name"] for p in players if p["cards"])
    expected = None
    if f["net"] is not None:
        lowered = {n.lower(): n for n in names}
        net = {}
        for who, value in f["net"].items():
            if who.lower() not in lowered:
                raise Fail(f"Net names {who[:30]}, who is not a player", first)
            net[lowered[who.lower()]] = value
        expected = {"net": {n: net.get(n, 0) for n in names}, "rake": 0, "total": None, "pots": [], "collected": None, "invested": None, "live": None}
    return {"record": record, "format": "site", "hero": hero, "hero_candidates": [hero] if hero else [], "unit": "chips", "currency": None,
            "time": f["played"], "time_zone": None, "table": "", "origin": {"site": "Hand Lab", "hand": None, "tournament": None},
            "seat_numbers": {n: i + 1 for i, n in enumerate(names)}, "expected": expected, "action_lines": action_lines,
            "line_from": first, "line_to": block[-1][0], "label": record["title"], "tournament": False}


def split_site(lines):
    blocks, current = [], []
    for n, raw in enumerate(lines, 1):
        if not raw.strip():
            if current:
                blocks.append(current)
            current = []
        elif not raw.lstrip().startswith("#"):
            current.append((n, raw))
    if current:
        blocks.append(current)
    return blocks


# ---------- format 3: PHH ----------
PHH_VARIANTS = {"NT": "nlhe", "PO": "plo"}


def _phh_error_line(exc, start):
    m = re.search(r"line (\d+)", str(exc))
    return start + int(m[1]) - 1 if m else start


def parse_phh_hand(text, start, filename, number):
    names_seen = {}
    try:
        return _phh(text, start, filename, number, names_seen)
    except Fail as fail:
        fail.names = names_seen
        raise


def _phh(text, start, filename, number, names_seen):
    from pokerkit.notation import HandHistory
    try:
        hh = HandHistory.loads(text)
    except Exception as exc:                          # the reader raises TOML, key and value errors alike
        raise Fail(f"the PHH file could not be read: {str(exc)[:120]}", _phh_error_line(exc, start)) from None
    code = hh.variant
    if code not in PHH_VARIANTS:
        raise Fail(f"PHH game {code} is not supported (the site replays NT, no-limit hold'em, and PO, pot-limit Omaha)", start)
    stacks = list(hh.starting_stacks)
    count = len(stacks)
    names = list(hh.players) if hh.players else [f"Player {i + 1}" for i in range(count)]
    if len(names) != count or len(set(names)) != count:
        raise Fail("the player list does not match the starting stacks", start)
    for i, n in enumerate(names):
        names_seen[n] = f"Seat {(hh.seats[i] if hh.seats else i + 1)}"
    if any(not isinstance(v, int) for v in stacks + list(hh.antes) + list(hh.blinds_or_straddles or [])):
        raise Fail("amounts that are not whole numbers are not supported", start)
    blinds = list(hh.blinds_or_straddles or [])
    posting = [i for i, v in enumerate(blinds) if v]
    if len(posting) != 2 or hh.bring_in:
        raise Fail("the hand must have exactly two blinds (straddles and bring-ins are not something the site can replay)", start)
    low, high = sorted(posting, key=lambda i: (blinds[i], -i))
    sb_seat, bb_seat = (low, high) if blinds[low] != blinds[high] else ((1, 0) if count == 2 else (0, 1))
    if count == 2:
        ok = sb_seat == 1 and bb_seat == 0
    else:
        ok = sb_seat == 0 and bb_seat == 1
    if not ok:
        raise Fail("the blind seats are not in the order the site replays (small blind first; heads-up the button posts the small blind)", start)
    if len(set(hh.antes)) > 1 and any(hh.antes):
        raise Fail("antes differ between players", start)
    if hh.min_bet is not None and hh.min_bet != blinds[bb_seat]:
        raise Fail("the minimum bet is not the big blind", start)
    order = [1, 0] if count == 2 else list(range(count))           # record order -> seat
    # walk the actions, tracking what is needed to tell a check from a call
    stack_left = list(stacks)
    street_bet = [0] * count
    for seat, value in enumerate(hh.antes):
        stack_left[seat] -= min(value, stack_left[seat])
    for seat in posting:
        paid = min(blinds[seat], stack_left[seat])
        stack_left[seat] -= paid
        street_bet[seat] = paid
    cards, board, actions, folded, action_lines = [[] for _ in range(count)], [], [], set(), []
    for number_, act in enumerate(hh.actions, 1):
        parts = act.split()
        if parts[:2] == ["d", "dh"]:
            seat = int(parts[2][1:]) - 1
            if seat >= count or "?" in parts[3]:
                if seat >= count:
                    raise Fail(f"action {number_}: no such player", start)
                continue
            cards[seat] = _cards(parts[3], f"{names[seat]}'s cards", start)
            continue
        if parts[:2] == ["d", "db"]:
            board += _cards(parts[2], "board", start)
            street_bet = [0] * count
            continue
        if not re.fullmatch(r"p\d+", parts[0]) or len(parts) < 2:
            raise Fail(f"action {number_} ({act[:30]}) is not supported", start)
        seat = int(parts[0][1:]) - 1
        if seat >= count:
            raise Fail(f"action {number_}: no such player", start)
        who, kind = names[seat], parts[1]
        top = max(street_bet)
        if kind == "f":
            actions.append({"player": who, "action": "fold"}); folded.add(seat)
        elif kind == "cc":
            owe = min(top - street_bet[seat], stack_left[seat])
            actions.append({"player": who, "action": "call" if top > street_bet[seat] else "check"})
            stack_left[seat] -= owe
            street_bet[seat] += owe
        elif kind == "cbr" and len(parts) == 3 and parts[2].isdigit():
            to = int(parts[2])
            actions.append({"player": who, "action": "raise" if top else "bet", "amount": to})
            stack_left[seat] -= to - street_bet[seat]
            street_bet[seat] = to
        elif kind == "sm":
            if len(parts) == 3 and "?" not in parts[2]:
                cards[seat] = _cards(parts[2], f"{who}'s cards", start)
            continue
        else:
            raise Fail(f"action {number_} ({act[:30]}) is not supported", start)
        action_lines.append(start)
    hole = VARIANTS[PHH_VARIANTS[code]].hole_cards
    players = [{"name": names[seat], "stack": stacks[seat], "cards": cards[seat]} for seat in order]
    expected = None
    if hh.finishing_stacks:
        fin = list(hh.finishing_stacks)
        if len(fin) != count:
            raise Fail("finishing_stacks does not match the number of players", start)
        expected = {"net": {names[seat]: fin[seat] - stacks[seat] for seat in range(count)}, "rake": 0, "total": None, "pots": [],
                    "collected": None, "invested": None, "live": None}
    y, mo, d = hh.year, hh.month, hh.day
    played = _iso(y, mo, d, *(((hh.time.hour, hh.time.minute, hh.time.second)) if hh.time else (0, 0, 0))) if y and mo and d else None
    label = f"hand {hh.hand}" if hh.hand is not None else f"hand {number}"
    title = f"{VARIANTS[PHH_VARIANTS[code]].name} {blinds[sb_seat]}/{blinds[bb_seat]} {label}"[:120]
    record = {"title": title, "variant": PHH_VARIANTS[code], "source": f"Imported from PHH: {filename}"[:200],
              "blinds": {"small": blinds[sb_seat], "big": blinds[bb_seat], "ante": max(hh.antes) if hh.antes else 0},
              "players": players, "board": board, "actions": actions}
    known = [names[s] for s in range(count) if len(cards[s]) == hole]
    return {"record": record, "format": "phh", "hero": None, "hero_candidates": known, "unit": "chips", "currency": hh.currency,
            "time": played, "time_zone": hh.time_zone, "table": str(hh.table) if hh.table is not None else "",
            "origin": {"site": hh.venue or "PHH", "hand": str(hh.hand) if hh.hand is not None else None, "tournament": None},
            "seat_numbers": {names[s]: (hh.seats[s] if hh.seats else s + 1) for s in range(count)}, "expected": expected,
            "action_lines": action_lines, "line_from": start, "line_to": start + text.count("\n"), "label": label, "tournament": False}


def split_phh(lines, name):
    """PHH: one hand per file, or a .phhs file with a [1], [2]... table for each hand. [(first line, text)]"""
    heads = [i for i, text in enumerate(lines) if re.fullmatch(r"\[\d+\]\s*", text)]
    if not heads:
        return [(1, "\n".join(lines))]
    out = []
    for k, i in enumerate(heads):
        end = heads[k + 1] if k + 1 < len(heads) else len(lines)
        out.append((i + 2, "\n".join(lines[i + 1:end])))
    return out


# ---------- reading a text: format, hands ----------
def detect_format(name, text):
    low = name.lower()
    if low.endswith((".phh", ".phhs")):
        return "phh"
    from . import ggimport
    if ggimport.detect(text.lstrip("\ufeff")):
        return "gg"
    if re.search(r"^[^\s#][^#\n]*\bHand #\d+:", text, re.M):
        return "pokerstars"
    if re.search(r"^\s*variant\s*=", text, re.M) and re.search(r"^\s*actions\s*=", text, re.M):
        return "phh"
    if re.search(r"^\s*(Players?|Blinds)\s*:", text, re.I | re.M):
        return "site"
    return None


def read_text(name, text):
    """(format, [item]) where an item is ('hand', parsed) or ('fail', Fail-like dict). Never raises for bad hands."""
    fmt = detect_format(name, text)
    lines = _lines(text)
    items, notes = [], []
    if fmt is None:
        return None, items, ["No hand histories were recognised in this text."]
    if fmt == "pokerstars":
        chunks, stray = split_pokerstars(lines)
        if stray:
            notes.append(f"Text before the first hand (lines {stray[0]} to {stray[-1]}) was ignored.")
        for chunk in chunks:
            items.append(_attempt(lambda c=chunk: parse_pokerstars_hand(c, name), chunk[0][0], chunk[-1][0], "#" + HEADER.match(chunk[0][1])["id"]))
    elif fmt == "gg":
        from . import ggimport
        items, notes = ggimport.read(name, lines)
    elif fmt == "site":
        for block in split_site(lines):
            items.append(_attempt(lambda b=block: parse_site_hand(b, name), block[0][0], block[-1][0], f"hand at line {block[0][0]}"))
    else:
        for k, (start, body) in enumerate(split_phh(lines, name), 1):
            items.append(_attempt(lambda b=body, s=start, k=k: parse_phh_hand(b, s, name, k), start, start + body.count("\n"), f"hand {k}"))
    return fmt, items, notes


def _attempt(work, line_from, line_to, label):
    try:
        return ("hand", work())
    except Fail as fail:
        return ("fail", {"line_from": line_from, "line_to": line_to, "line": fail.line, "reason": fail.reason, "label": label, "names": fail.names})


# ---------- verification: the engine against what the text says ----------
def verify(parsed):
    """Replay the hand and compare the engine's result with the text's. Returns the replay outcome, or raises Fail."""
    record, expected = parsed["record"], parsed["expected"]
    try:
        outcome = replay(record, with_equity=False)
    except HandError as exc:
        message = str(exc)
        m = re.match(r"(?:Action|After action) (\d+)", message)
        line = parsed["action_lines"][int(m[1]) - 1] if m and int(m[1]) <= len(parsed["action_lines"]) else parsed["line_from"]
        raise Fail(f"the engine does not accept the hand: {message}", line) from None
    if not outcome["complete"]:
        raise Fail("the hand does not finish: " + outcome["frames"][-1]["note"], parsed["line_to"])
    payoffs = outcome["summary"]["payoffs"]
    parsed["checked"] = "replay only (the text states no result)"
    if expected is None or expected["net"] is None:
        return outcome
    net, rake = expected["net"], expected["rake"]
    shares = {n: payoffs[n] - net[n] for n in net}
    if rake == 0 and any(shares.values()):
        who = next(n for n, v in shares.items() if v)
        raise Fail(f"the result does not match: the text has {who} {_signed(net[who])} and the replay has {_signed(payoffs[who])}", parsed["line_to"])
    if rake:
        if any(v < 0 for v in shares.values()) or sum(shares.values()) != rake:
            raise Fail(f"the result does not match: the replay's pot minus the text's collected chips is {sum(shares.values())}, the text states a rake of {rake}", parsed["line_to"])
        if expected["collected"] and any(shares[n] and not expected["collected"][n] for n in shares):
            raise Fail("the replay has a player winning chips who collected nothing in the text", parsed["line_to"])
    if expected["invested"] is not None:
        pot = sum(expected["invested"].values())
        if expected["total"] is not None and expected["total"] != pot:
            raise Fail(f"the total pot in the text ({expected['total']}) is not what the players put in ({pot})", parsed["line_to"])
        if expected["total"] is not None and sum(expected["collected"].values()) + rake != expected["total"]:
            raise Fail(f"the chips collected ({sum(expected['collected'].values())}) plus the rake ({rake}) are not the total pot ({expected['total']})", parsed["line_to"])
        if len(expected["pots"]) >= 2:
            computed = layer_pots(expected["invested"], set(expected["live"]))
            if computed != expected["pots"]:
                raise Fail(f"the side pots in the text {expected['pots']} are not what the bets make: {computed}", parsed["line_to"])
        parsed["checked"] = "the replay's result, the total pot" + (", the side pots" if len(expected["pots"]) >= 2 else "") + " and every player's collected chips match the text" + (f" (rake {rake})" if rake else "")
    else:
        parsed["checked"] = "the replay's final result matches the result given in the file"
    parsed["pot"] = sum(expected["invested"].values()) if expected["invested"] else outcome["summary"]["pot"]
    return outcome


def _signed(n):
    return f"{'+' if n > 0 else '−' if n < 0 else ''}{abs(n)}"


# ---------- an analysed import ----------
class Progress:
    def __init__(self, job=None):
        self.job = job

    def set(self, phase, done=None, total=None):
        if self.job is not None:
            self.job["phase"] = phase
            if done is not None:
                self.job["done"], self.job["total"] = done, total


def validate_options(options):
    options = options if isinstance(options, dict) else {}
    out = {"anonymise": options.get("anonymise", False), "keep_text": options.get("keep_text", False), "hero": options.get("hero") or None}
    for key in ("anonymise", "keep_text"):
        if type(out[key]) is not bool:
            raise ValueError(f"{key} must be true or false")
    if out["hero"] is not None and (type(out["hero"]) is not str or not out["hero"].strip() or len(out["hero"].strip()) > 40):
        raise ValueError("The hero name must be text of up to 40 characters")
    out["hero"] = out["hero"].strip() if out["hero"] else None
    if out["anonymise"] and out["keep_text"]:
        raise ValueError("The original text cannot be kept while other players' names are replaced: the text contains those names. Tick one of the two.")
    return out


def analyse(sources, progress=None):
    """Read and verify every hand of every source. Each source: {name, text, digest, format, hands: [...], failed: [...], notes: []}.
    A verified hand is a dict {"parsed", "outcome"}; a failed one the dict read_text gives."""
    progress = progress or Progress()
    found = []
    for source in sources:
        text = source["text"]
        fmt, items, notes = read_text(source["name"], text)
        found.append({"name": source["name"], "format": fmt, "digest": hashlib.sha256(text.encode("utf-8")).hexdigest(), "bytes": len(text.encode("utf-8")), "text": text,
                      "lines": text.count("\n") + 1, "items": items, "notes": notes, "hands": [], "failed": []})
    total = sum(len(s["items"]) for s in found)
    done = 0
    for source in found:
        for kind, item in source["items"]:
            progress.set(f"Checking hands: {done} of {total}", done, total)
            done += 1
            if kind == "fail":
                source["failed"].append(item)
                continue
            try:
                if item["format"] == "gg":
                    from . import ggimport
                    outcome = ggimport.verify(item)
                else:
                    outcome = verify(item)
            except Fail as fail:
                source["failed"].append({"line_from": item["line_from"], "line_to": item["line_to"], "line": fail.line, "reason": fail.reason,
                                         "label": item["label"], "names": {n: f"Seat {s}" for n, s in item["seat_numbers"].items()}})
                continue
            source["hands"].append({"parsed": item, "outcome": outcome})
        del source["items"]
    progress.set(f"Checked {total} hands", total, total)
    return found


def _rename(record, mapping):
    out = json.loads(json.dumps(record))
    for p in out["players"]:
        p["name"] = mapping.get(p["name"], p["name"])
    for a in out["actions"]:
        a["player"] = mapping.get(a["player"], a["player"])
    return out


def anonymise_map(parsed, hero):
    """Each other player becomes 'Seat N' (the seat number of the table, so a player keeps one name through a file)."""
    taken = {hero.lower()}
    mapping = {}
    for p in parsed["record"]["players"]:
        if p["name"] == hero:
            continue
        label = f"Seat {parsed['seat_numbers'].get(p['name'], len(mapping) + 1)}"
        while label.lower() in taken:
            label += " (b)"
        taken.add(label.lower())
        mapping[p["name"]] = label
    return mapping


def resolve_hero(parsed, options):
    """The hero's name for a hand: the one the text names ('Dealt to'), or the one the person chose. None when neither."""
    if parsed["hero"]:
        return parsed["hero"]
    wanted = options.get("hero")
    if wanted:
        return next((p["name"] for p in parsed["record"]["players"] if p["name"].lower() == wanted.lower()), False)
    return None


def prepare(entry, options, source_name, import_time):
    """The record and played block as they will be stored for one verified hand. Returns None when the hero is still unknown,
    False when the chosen hero name is not at this table."""
    parsed, outcome = entry["parsed"], entry["outcome"]
    if parsed["format"] == "gg":
        from . import ggimport
        return ggimport.prepare(entry, options, source_name, import_time)
    hero = resolve_hero(parsed, options)
    if not hero:
        return hero
    mapping = anonymise_map(parsed, hero) if options["anonymise"] else {}
    normal = _rename(outcome["record"], mapping)
    normalize(normal)                                   # the renamed record must still be a valid record
    seats = normal["players"]
    others = [mapping.get(n, n) for n in (p["name"] for p in parsed["record"]["players"]) if n != hero]
    seat = next(i for i, p in enumerate(seats) if p["name"] == hero)
    big = normal["blinds"]["big"]
    net = (parsed["expected"]["net"] if parsed["expected"] and parsed["expected"]["net"] is not None else outcome["summary"]["payoffs"])[hero]
    shown = {h["name"] for h in outcome["summary"]["hands"]} if outcome["summary"] else set()
    known = parsed["time"] is not None
    label = others[0] if len(others) == 1 else f"{len(others)} opponents"
    meta = {"kind": "import", "hero": hero, "opponent": {"key": "imported", "label": label[:40]}, "time": parsed["time"] or import_time,
            "time_known": known, "time_zone": parsed["time_zone"], "game": normal["variant"], "game_name": outcome["variant_name"],
            "showdown": bool(outcome["summary"]["showdown"]),
            "stakes": {"small": normal["blinds"]["small"], "big": big, "stack_bb": seats[seat]["stack"] // big},
            "hero_cards": seats[seat]["cards"], "net_chips": net, "net_bb": round(net / big, 4), "unit": parsed["unit"],
            "currency": parsed["currency"], "pot": parsed.get("pot"), "rake": parsed["expected"]["rake"] if parsed["expected"] else 0,
            "table": parsed["table"], "origin": parsed["origin"], "tournament": parsed["tournament"], "anonymised": bool(mapping),
            "format": parsed["format"], "checked": parsed["checked"]}
    digest = played_module.digest_of(normal, {**meta, "session": None, "n": None})
    return {"record": normal, "meta": meta, "hero": hero, "digest": digest, "outcome": outcome, "went": hero in shown, "seat": seat,
            "mapping": mapping, "line_from": parsed["line_from"], "line_to": parsed["line_to"], "label": parsed["label"],
            "site_hand": (parsed["origin"]["site"], parsed["origin"]["hand"]) if parsed["origin"].get("hand") else None}


def _redact(text, names, hero, anonymise):
    if not anonymise or not text:
        return text
    for name, label in sorted(names.items(), key=lambda kv: -len(kv[0])):
        if name != hero and name:
            text = text.replace(name, label)
    return text


def _failure_row(source, f, options, hero=None):
    return {"file": source["name"], "line_from": f["line_from"], "line_to": f["line_to"], "line": f["line"], "hand": f["label"],
            "reason": _redact(f["reason"], f.get("names", {}), hero, options["anonymise"])}


def game_label(entry):
    meta = entry["meta"]
    small, big = meta["stakes"]["small"], meta["stakes"]["big"]
    if meta["unit"] == "cents":
        sym = {"USD": "$", "EUR": "€", "GBP": "£"}.get(meta["currency"] or "", "")
        money = lambda v: f"{sym}{v / 100:.2f}" + ("" if sym else f" {meta['currency'] or ''}")
        stakes = f"{money(small)}/{money(big)}"
    else:
        stakes = f"{small}/{big} chips" + (" (tournament)" if meta["tournament"] else "")
    return f"{meta['game_name']} {stakes}"


def preview(analysis, options, history, import_time):
    """What an import would do, without doing it."""
    options = validate_options(options)
    files, failures, games, heroes, times, candidates = [], [], {}, {}, [], {}
    verified = needs_hero = new = duplicates = unknown_time = wrong_hero = 0
    keys = set()
    conn = history.connect(create=False) if history is not None else None
    try:
        for source in analysis:
            ok = bad = 0
            for entry in source["hands"]:
                verified += 1
                ready = prepare(entry, options, source["name"], import_time)
                if ready is None or ready is False:
                    if ready is None:
                        needs_hero += 1
                        for n in entry["parsed"]["record"]["players"]:
                            candidates[n["name"]] = candidates.get(n["name"], 0) + 1
                    else:
                        wrong_hero += 1
                        failures.append(_failure_row(source, {"line_from": entry["parsed"]["line_from"], "line_to": entry["parsed"]["line_to"], "line": None,
                                                              "label": entry["parsed"]["label"], "reason": f"the name {options['hero']} is not at this table", "names": {}}, options))
                    continue
                ok += 1
                heroes[ready["hero"]] = heroes.get(ready["hero"], 0) + 1
                if entry["parsed"]["time"]:
                    times.append(entry["parsed"]["time"])
                else:
                    unknown_time += 1
                label = game_label(ready)
                games[label] = games.get(label, 0) + 1
                dup = ready["digest"] in keys or (conn is not None and conn.execute("SELECT 1 FROM hands WHERE record_digest = ?", (ready["digest"],)).fetchone())
                keys.add(ready["digest"])
                duplicates += bool(dup)
                new += not dup
            for f in source["failed"]:
                bad += 1
                failures.append(_failure_row(source, f, options))
            files.append({"name": source["name"], "format": source["format"], "format_name": FORMATS.get(source["format"], "not recognised"),
                          "hands": len(source["hands"]) + len(source["failed"]), "verified": len(source["hands"]), "failed": len(source["failed"]),
                          "notes": source["notes"]})
    finally:
        if conn is not None:
            conn.close()
    found = verified + sum(len(s["failed"]) for s in analysis)
    return {"files": files, "formats": sorted({FORMATS[f["format"]] for f in files if f["format"]}), "hands_found": found, "verified": verified,
            "failed": sum(len(s["failed"]) for s in analysis), "hero_not_at_table": wrong_hero,
            "needs_hero": needs_hero, "hero_candidates": [{"name": n, "hands": c} for n, c in sorted(candidates.items(), key=lambda kv: (-kv[1], kv[0]))[:12]],
            "heroes": [{"name": n, "hands": c} for n, c in sorted(heroes.items(), key=lambda kv: (-kv[1], kv[0]))],
            "date_from": min(times) if times else None, "date_to": max(times) if times else None, "no_date": unknown_time,
            "games": [{"label": k, "hands": v} for k, v in sorted(games.items())], "new": new, "already_imported": duplicates,
            "failures": failures[:MAX_LISTED], "failures_total": len(failures), "session_rule": SESSION_RULE,
            "anonymise": options["anonymise"]}


# ---------- storing ----------
def _session_id(first_time, source_digest, table, hero):
    stamp = first_time.replace("-", "").replace(":", "").replace("T", "-").rstrip("Z")
    return f"{stamp}-" + hashlib.sha256(f"{source_digest}|{table}|{hero}".encode()).hexdigest()[:6]


def commit(history, analysis, options, progress, clock=None):
    """Store the verified hands. Returns {"files": [...], totals}. Each file gets one `imports` row (the report)."""
    options = validate_options(options)
    progress = progress or Progress()
    now = (clock or (lambda: datetime.now(timezone.utc)))().strftime("%Y-%m-%dT%H:%M:%SZ")
    total = sum(len(s["hands"]) for s in analysis)
    done = 0
    out = {"files": [], "added": 0, "duplicates": 0, "failed": 0, "sessions": 0}
    history.connect().close()                                                  # make sure the database and its tables exist
    for source in analysis:
        failures = [_failure_row(source, f, options) for f in source["failed"]]
        duplicates, added, groups = [], [], {}
        for entry in source["hands"]:
            ready = prepare(entry, options, source["name"], now)
            if ready is None or ready is False:
                reason = "the text does not say which player you are, and no name was chosen" if ready is None else f"the name {options['hero']} is not at this table"
                failures.append(_failure_row(source, {"line_from": entry["parsed"]["line_from"], "line_to": entry["parsed"]["line_to"], "line": None,
                                                      "label": entry["parsed"]["label"], "reason": reason, "names": {}}, options))
                continue
            groups.setdefault((entry["parsed"]["table"], ready["hero"]), []).append(ready)
        import_id = secrets.token_hex(6)
        sessions_made = set()
        with history.lock:
            conn = history.connect()
            try:
                conn.execute("INSERT INTO imports (id, imported_at, filename, format, text_digest, hands_ok, hands_failed, hands_duplicate, options_json, report_json, kept_text)"
                             " VALUES (?,?,?,?,?,0,0,0,?,'{}',NULL)", (import_id, now, source["name"], source["format"] or "", source["digest"], played_module.canonical(options)))
            finally:
                conn.close()
        for (table, hero), readies in groups.items():
            known = [r["meta"]["time"] for r in readies if r["meta"]["time_known"]]
            first_time = min(known) if known else now
            sid = _session_id(first_time, source["digest"], table, hero)
            name = f"Imported: {source['name']}" + (f" · table {table}" if table else "")
            for start in range(0, len(readies), CHUNK):
                with history.lock:
                    conn = history.connect()
                    try:
                        conn.execute("BEGIN IMMEDIATE")
                        try:
                            for ready in readies[start:start + CHUNK]:
                                done += 1
                                if already_imported(conn, ready):
                                    duplicates.append({"line_from": ready["line_from"], "line_to": ready["line_to"], "hand": ready["label"]})
                                    continue
                                if not conn.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,)).fetchone():
                                    conn.execute("INSERT INTO sessions (id, started, ended, name, hero, notes) VALUES (?,?,?,?,?, '')",
                                                 (sid, first_time, first_time, name[:200], hero))
                                    sessions_made.add(sid)
                                new_id = _insert(conn, sid, ready)
                                conn.execute("INSERT INTO import_hands (import_id, hand_id, line_from, line_to) VALUES (?,?,?,?)",
                                             (import_id, new_id, ready["line_from"], ready["line_to"]))
                                added.append(new_id)
                            conn.execute("COMMIT")
                        except BaseException:
                            if conn.in_transaction:
                                conn.execute("ROLLBACK")
                            raise
                    finally:
                        conn.close()
                progress.set(f"Saving: {done} of {total} hands", done, total)
        report = {"file": source["name"], "format": source["format"], "format_name": FORMATS.get(source["format"], "not recognised"), "imported_at": now,
                  "hands_found": len(source["hands"]) + len(source["failed"]), "added": len(added), "duplicates": len(duplicates), "failed": len(failures),
                  "failures": failures[:MAX_REPORTED], "duplicate_hands": duplicates[:MAX_REPORTED], "notes": source["notes"],
                  "options": {"anonymise": options["anonymise"], "keep_text": options["keep_text"], "hero_chosen": options["hero"]},
                  "session_rule": SESSION_RULE, "sessions": len(sessions_made)}
        with history.lock:
            conn = history.connect()
            try:
                if not added and not failures:                    # a pure re-import: nothing was added, nothing is kept
                    conn.execute("DELETE FROM imports WHERE id = ?", (import_id,))
                    report["id"] = None
                else:
                    conn.execute("UPDATE imports SET hands_ok = ?, hands_failed = ?, hands_duplicate = ?, report_json = ?, kept_text = ? WHERE id = ?",
                                 (len(added), len(failures), len(duplicates), played_module.canonical(report),
                                  source["text"] if options["keep_text"] else None, import_id))
                    report["id"] = import_id
            finally:
                conn.close()
        out["files"].append(report)
        out["added"] += len(added); out["duplicates"] += len(duplicates); out["failed"] += len(failures); out["sessions"] += len(sessions_made)
    return out


def already_imported(conn, ready):
    """True when this hand is stored already: the same record and played block, or (for a site that numbers its hands) the same site hand id."""
    if conn.execute("SELECT 1 FROM hands WHERE record_digest = ?", (ready["digest"],)).fetchone():
        return True
    site = ready.get("site_hand")
    if site and site[1]:
        try:
            return conn.execute("SELECT 1 FROM hand_facts WHERE site = ? AND site_hand_id = ?", site).fetchone() is not None
        except Exception:
            return False
    return False


def _insert(conn, sid, ready):
    meta, normal = dict(ready["meta"]), ready["record"]
    n = conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM hands WHERE session_id = ?", (sid,)).fetchone()[0]
    meta.update(session=sid, n=n)
    digest = played_module.digest_of(normal, meta)
    assert digest == ready["digest"], "the digest of an imported hand must not depend on its place in a session"
    new_id = f"{n:04d}-{digest[:6]}"
    attempt = 0
    while conn.execute("SELECT 1 FROM hands WHERE id = ?", (new_id,)).fetchone():
        attempt += 1
        new_id = f"{n:04d}-" + hashlib.sha256(f"{digest}{attempt}".encode()).hexdigest()[:6]
    seats, seat, big = normal["players"], ready["seat"], normal["blinds"]["big"]
    position = ready["outcome"]["frames"][0]["players"][seat].get("position") or ""
    conn.execute(
        "INSERT INTO hands (id, session_id, seq, played_at, source, game, small_blind, big_blind, ante, players,"
        " hero_seat, hero_position, opponent_profile, seed, hero_cards, board, result_chips, result_bb,"
        " went_to_showdown, record_json, record_z, record_digest, meta_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (new_id, sid, n, meta["time"], "import", normal["variant"], normal["blinds"]["small"], big, normal["blinds"].get("ante", 0), len(seats),
         seat, position, meta["opponent"]["label"], "", "".join(seats[seat]["cards"]), "".join(normal["board"]), meta["net_chips"], meta["net_bb"],
         int(ready["went"]), "", played_module.pack(played_module.canonical(normal)), digest, played_module.canonical(meta)))
    conn.executemany("INSERT INTO actions (hand_id, idx, street, seat, is_hero, action, amount, to_call, pot_before, stack_before) VALUES (?,?,?,?,?,?,?,?,?,?)",
                     [(new_id, *row) for row in played_module._action_rows(ready["outcome"], ready["hero"])])
    conn.execute("UPDATE sessions SET ended = MAX(ended, ?), started = MIN(started, ?) WHERE id = ?", (meta["time"], meta["time"], sid))
    status = ready.get("status", "complete")
    if status != "complete":                              # a hand whose stored record stops before the showdown (see ggimport): it is counted on the Win rate page only
        conn.execute("UPDATE hands SET status = ? WHERE id = ?", (status, new_id))
    reuse = ready["outcome"] if not ready["mapping"] else None      # the replay already done is the stored record's own unless names were replaced
    from . import players as players_module               # the per-seat rows of the Players page (from the stored, possibly renamed, record)
    players_module.fill_quietly(conn, new_id, reuse if status == "complete" else None)
    from . import winrate                                  # the row of figures for the Win rate page
    winrate.fill_quietly(conn, new_id, reuse)
    return new_id


# ---------- reading sources: pasted text, uploaded files, a folder ----------
def read_folder(path):
    """The .txt, .phh and .phhs files directly inside a folder, read-only. Returns ([{name, text}], listing)."""
    if type(path) is not str or not path.strip() or len(path) > 1000 or "\x00" in path:
        raise ValueError("Type the path of a folder on this computer")
    folder = Path(os.path.expanduser(path.strip()))
    if not folder.is_absolute():
        raise ValueError("Type the full path of the folder (on Windows it starts with a drive letter such as C:\\, elsewhere with /)")
    if not folder.exists():
        raise ValueError("That folder does not exist")
    if not folder.is_dir():
        raise ValueError("That path is not a folder")
    listing, skipped, sources, total = [], [], [], 0
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name.lower())
    except OSError as exc:
        raise ValueError(f"The folder cannot be read: {exc.strerror or exc}") from None
    for entry in entries:
        if not entry.name.lower().endswith(EXTENSIONS):
            continue
        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
            skipped.append({"name": entry.name, "reason": "not a plain file"})
            continue
        size = entry.stat(follow_symlinks=False).st_size
        if size > FOLDER_MAX_FILE:
            skipped.append({"name": entry.name, "reason": f"larger than {FOLDER_MAX_FILE // 1024 // 1024} MB"})
            continue
        if len(listing) >= FOLDER_MAX_FILES or total + size > FOLDER_MAX_TOTAL:
            raise ValueError(f"The folder holds more than {FOLDER_MAX_FILES} files or {FOLDER_MAX_TOTAL // 1024 // 1024} MB of hand histories. Use a smaller folder.")
        listing.append({"name": entry.name, "bytes": size})
        total += size
    return listing, skipped, str(folder.resolve()), total


def load_folder(path):
    listing, skipped, resolved, total = read_folder(path)
    sources = []
    for item in listing:
        try:
            raw = (Path(resolved) / item["name"]).read_bytes()
            sources.append({"name": item["name"], "text": raw.decode("utf-8-sig")})
        except UnicodeDecodeError:
            skipped.append({"name": item["name"], "reason": "not UTF-8 text"})
        except OSError as exc:
            skipped.append({"name": item["name"], "reason": exc.strerror or "cannot be read"})
    return sources, skipped, resolved


def sources_from(data):
    """The texts to read, from a request: `folder`, or `files` [{name, text}] (pasted text is a file called 'Pasted text')."""
    skipped, resolved = [], None
    if data.get("folder") not in (None, ""):
        sources, skipped, resolved = load_folder(data.get("folder"))
    else:
        files = data.get("files")
        if type(files) is not list or not files or len(files) > 400:
            raise ValueError("Choose files or paste text to import")
        sources, total = [], 0
        for item in files:
            if type(item) is not dict or type(item.get("text")) is not str or type(item.get("name")) is not str:
                raise ValueError("Each file needs a name and its text")
            name = re.sub(r"[\x00-\x1f]", "", item["name"].replace("\\", "/").rsplit("/", 1)[-1]).strip()[:120] or "Pasted text"
            if name != "Pasted text" and not name.lower().endswith(EXTENSIONS):
                raise ValueError(f"{name}: only .txt, .phh and .phhs files can be imported")
            total += len(item["text"].encode("utf-8"))
            sources.append({"name": name, "text": item["text"]})
        if total > MAX_TOTAL_BYTES:
            raise ValueError(f"That is more than {MAX_TOTAL_BYTES // 1024 // 1024} MB of text. Import fewer files at a time.")
    if not sources:
        raise ValueError("There are no .txt, .phh or .phhs files to read")
    if not any(s["text"].strip() for s in sources):
        raise ValueError("The text is empty")
    return sources, skipped, resolved


# ---------- a hand read from an image (vision.py): rendered as action lines and imported like any other text ----------
READ_SOURCE = "GGPoker PokerCraft image"
READ_FILE = "Read from an image"
SITE_ACTION_WORDS = re.compile(r"(?:fold|check|call|bet|raise|allin|all-in)s?", re.I)


def site_names(names):
    """{name: name the action-line format can carry}. Spaces become underscores; double quotes, colons, control characters and a leading # go
    (the format splits an action at the first colon, quotes a name only in Player lines and reads a line starting with # as a comment). A name
    that would read as an action word, or is empty or twice the same once cleaned (case ignored, as the engine compares names), is made distinct."""
    out, used = {}, set()
    for number, name in enumerate(names, 1):
        new = re.sub(r"[\x00-\x1f\x7f]", "", re.sub(r"\s+", "_", name.strip()))
        new = re.sub(r"[\":\u201c\u201d]", "", new).lstrip("#")[:40] or f"Player{number}"
        if SITE_ACTION_WORDS.fullmatch(new):
            new += "_"
        base, count = new, 1
        while new.lower() in used:
            count += 1
            new = f"{base[:36]}_{count}"
        used.add(new.lower())
        out[name] = new
    return out


def _header(key, value, limit):
    """One header line's value: a single line that cannot be mistaken for an action line ('Title: fold')."""
    value = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", value)).strip()[:limit]
    return value + (" ." if SITE_ACTION.match(f"{key}: {value}") else "")


def read_record_text(record, hero):
    """(action-line text, hero's name in it, {old name: new name} for the names that changed) for a hand read from an image.
    The record must pass the engine's own validation; only the games and actions the action-line format can say are written."""
    record = normalize(record)
    if record["variant"] not in SITE_GAMES.values():
        raise ValueError("That game cannot be saved from an image yet")
    wanted = hero.strip().lower() if type(hero) is str else ""
    chosen = next((p["name"] for p in record["players"] if p["name"].lower() == wanted), None) if wanted else None
    if chosen is None:
        raise ValueError("Choose which player you are, one of the players in the hand, before saving it")
    mapping = site_names([p["name"] for p in record["players"]])
    blinds = record["blinds"]
    base = (record["source"] or READ_SOURCE)
    lines = [f"Title: {_header('Title', record['title'], 120)}", f"Game: {record['variant']}",
             f"Source: {_header('Source', base + ' (read from an image by Claude; the replay accepted it)', 200)}",
             f"Blinds: {blinds['small']}/{blinds['big']}" + (f" ante {blinds['ante']}" if blinds["ante"] else ""), f"Hero: {mapping[chosen]}"]
    for p in record["players"]:
        lines.append(f"Player: {mapping[p['name']]} {p['stack']}" + (f" {' '.join(p['cards'])}" if p["cards"] else ""))
    if record["board"]:
        lines.append("Board: " + " ".join(record["board"]))
    for a in record["actions"]:
        if not SITE_ACTION_WORDS.fullmatch(a["action"]):
            raise ValueError(f"Action '{a['action']}' cannot be saved from an image")
        lines.append(f"{mapping[a['player']]}: {a['action']}" + (f" {a['amount']}" if a.get("amount") else ""))
    return "\n".join(lines) + "\n", mapping[chosen], {old: new for old, new in mapping.items() if old != new}


# ---------- the service the web server calls ----------
class ImportService:
    """Preview and import jobs run in their own threads; the web server's lab lock is never held while they work."""
    KEEP = 12

    def __init__(self, history):
        self.history = history
        self.jobs = {}
        self.lock = threading.Lock()
        self.uploads = None
        self.bulk_cap = None                              # bytes allowed in one bulk upload (the server sets it from the plan)

    def bulk(self):
        from . import bulkimport
        if self.uploads is None:
            self.uploads = bulkimport.Uploads(self.history.base)
        return bulkimport

    def accept_upload(self, batch, name, size, read, cap=None):
        """One file of a bulk upload, streamed to a private folder (see bulkimport). Returns the batch's state."""
        module = self.bulk()
        try:
            return self.uploads.accept(batch, name, size, read, cap or self.bulk_cap or module.LOCAL_MAX_BYTES)
        except module.UploadError as exc:
            raise ValueError(str(exc)) from None

    def bulk_start(self, data):
        module = self.bulk()
        options = validate_options(data.get("options"))
        try:
            batch = self.uploads.take(data.get("batch"))
        except module.UploadError as exc:
            raise ValueError(str(exc)) from None
        dry = data.get("dry_run") is True                 # "Check a file first": the same reading and counting, nothing written
        job = {"id": secrets.token_hex(4), "kind": "bulk", "state": "running", "phase": "Checking" if dry else "Reading", "done": 0, "total": max(1, batch.bytes), "result": None,
               "error": None, "skipped": [], "folder": None, "started": time.time(), "dry_run": dry, "skipped_text": ""}
        with self.lock:
            self.jobs[job["id"]] = job
            for old in list(self.jobs)[:-self.KEEP]:
                del self.jobs[old]
        thread = threading.Thread(target=self._run_bulk, args=(job, batch, options, dry), daemon=True)
        job["thread"] = thread
        thread.start()
        return self.view(job["id"])

    def _run_bulk(self, job, batch, options, dry=False):
        module = self.bulk()
        try:
            job["result"] = module.BulkImport(self.history, batch, options, self.bulk_cap or module.LOCAL_MAX_BYTES, job, dry).run()
            job["phase"] = "Done"
            job["state"] = "done"
        except Exception as exc:                          # a job must always end with a state the page can show
            shutil.rmtree(batch.folder, ignore_errors=True)
            job["error"], job["state"] = (str(exc) or type(exc).__name__), "error"
        job["seconds"] = round(time.time() - job["started"], 2)

    def handle(self, path, data):
        name = path[len("/api/import/"):]
        if name == "bulk-info":
            module = self.bulk()
            cap = self.bulk_cap or module.LOCAL_MAX_BYTES
            return {"max_bytes": cap, "max_files": module.MAX_FILES, "max_members": module.MAX_MEMBERS, "max_hands": module.MAX_HANDS, "formats": FORMATS}
        if name == "bulk-start":
            return self.bulk_start(data)
        if name == "skipped":
            return self.skipped_download(data.get("job"))
        if name == "bulk-forget":
            self.bulk()
            return self.uploads.forget(data.get("batch") if type(data.get("batch")) is str else "")
        if name == "info":
            return {"max_bytes": MAX_TOTAL_BYTES, "folder_max_files": FOLDER_MAX_FILES, "folder_max_bytes": FOLDER_MAX_TOTAL,
                    "extensions": list(EXTENSIONS), "formats": FORMATS, "session_rule": SESSION_RULE, "site_format": SITE_FORMAT_HELP}
        if name == "folder":
            listing, skipped, resolved, total = read_folder(data.get("path"))
            return {"path": resolved, "files": listing, "skipped": skipped, "bytes": total,
                    "message": f"Will read {len(listing)} file{'' if len(listing) == 1 else 's'} ({total:,} bytes) directly inside {resolved}. Nothing is written there."}
        if name in ("preview", "start"):
            sources, skipped, resolved = sources_from(data)
            options = validate_options(data.get("options"))
            return self.start(name, sources, options, skipped, resolved)
        if name == "job":
            return self.view(data.get("job"))
        if name == "reports":
            return {"imports": self.reports()}
        if name == "report":
            return self.report(data.get("id"))
        if name == "text":
            return self.kept_text(data.get("id"))
        if name == "forget-text":
            return self.forget_text(data.get("id"))
        raise ValueError("Unknown operation")

    def save_read(self, data):
        """Stores a hand read from an image in played hands, through the same checks an import gets (the engine's replay must accept it, the
        hero must be one of the players). {"record", "hero"} in; out: {"saved", "duplicate", "id", "session", "hero", "renamed", "message"}."""
        if type(data.get("record")) is not dict:
            raise ValueError("There is no hand to save")
        text, hero, renamed = read_record_text(data["record"], data.get("hero"))
        analysis = analyse([{"name": READ_FILE, "text": text}])
        found = analysis[0]
        if found["failed"] or len(found["hands"]) != 1:
            raise ValueError("The hand was not saved: " + (found["failed"][0]["reason"] if found["failed"] else "the engine did not accept it"))
        options = validate_options({"hero": hero})
        stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        digest = prepare(found["hands"][0], options, READ_FILE, stamp)["digest"]
        report = commit(self.history, analysis, options, None)["files"][0]
        if report["failed"]:
            raise ValueError("The hand was not saved: " + report["failures"][0]["reason"])
        conn = self.history.connect()
        try:
            row = conn.execute("SELECT id, session_id FROM hands WHERE record_digest = ?", (digest,)).fetchone()
        finally:
            conn.close()
        duplicate = not report["added"]
        note = (f" Names changed so the format can carry them: {', '.join(f'{o} became {n}' for o, n in renamed.items())}." if renamed else "")
        return {"saved": not duplicate, "duplicate": duplicate, "id": row["id"] if row else None, "session": row["session_id"] if row else None,
                "hero": hero, "renamed": renamed,
                "message": ("This hand is already in your played hands, so it was not stored twice." if duplicate else "Saved to your played hands.") + note}

    def start(self, kind, sources, options, skipped=(), resolved=None):
        job = {"id": secrets.token_hex(4), "kind": kind, "state": "running", "phase": "Reading", "done": 0, "total": 0, "result": None, "error": None,
               "skipped": list(skipped), "folder": resolved, "started": time.time()}
        with self.lock:
            self.jobs[job["id"]] = job
            for old in list(self.jobs)[:-self.KEEP]:
                del self.jobs[old]
        thread = threading.Thread(target=self._run, args=(job, kind, sources, options), daemon=True)
        job["thread"] = thread
        thread.start()
        return self.view(job["id"])

    def _run(self, job, kind, sources, options):
        progress = Progress(job)
        try:
            analysis = analyse(sources, progress)
            if kind == "preview":
                stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                job["result"] = preview(analysis, options, self.history, stamp)
            else:
                job["result"] = commit(self.history, analysis, options, progress)
            job["phase"] = "Done"
            job["state"] = "done"
        except Exception as exc:                          # a job must always end with a state the page can show
            job["error"], job["state"] = (str(exc) or type(exc).__name__), "error"
        job["seconds"] = round(time.time() - job["started"], 2)

    def view(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
        if job is None:
            raise ValueError("Unknown job")
        return {k: v for k, v in job.items() if k not in ("thread", "started", "skipped_text")}

    def skipped_download(self, job_id):
        """The "What was skipped" text of one bulk job of this account, as it was uploaded (see bulkimport.BulkImport.skipped_text). Private: a job id of another account is not found."""
        with self.lock:
            job = self.jobs.get(job_id if type(job_id) is str else "")
        if job is None or job.get("kind") != "bulk":
            raise ValueError("Unknown job")
        if job["state"] == "running":
            raise ValueError("The import is still running: the skipped hands are available when it ends")
        text = job.get("skipped_text") or ""
        if not text:
            raise ValueError("This job has no skipped hands to download")
        return {"name": "skipped-hands.txt", "text": text, "hands": text.count("\n==== "), "dry_run": bool(job.get("dry_run"))}

    def wait(self, job_id, timeout=300):
        job = self.jobs[job_id]
        job["thread"].join(timeout)
        return self.view(job_id)

    # -- saved reports --
    def reports(self):
        conn = self.history.connect(create=False)
        if conn is None:
            return []
        try:
            rows = conn.execute("SELECT id, imported_at, filename, format, hands_ok, hands_failed, hands_duplicate, kept_text IS NOT NULL AS kept"
                                " FROM imports ORDER BY imported_at DESC, id").fetchall()
        finally:
            conn.close()
        return [{"id": r["id"], "imported_at": r["imported_at"], "filename": r["filename"], "format": FORMATS.get(r["format"], r["format"]),
                 "hands_ok": r["hands_ok"], "hands_failed": r["hands_failed"], "hands_duplicate": r["hands_duplicate"], "text_kept": bool(r["kept"])} for r in rows]

    def _row(self, import_id):
        if type(import_id) is not str or not re.fullmatch(r"[0-9a-f]{12}", import_id):
            raise ValueError("Unknown import")
        conn = self.history.connect(create=False)
        row = conn.execute("SELECT * FROM imports WHERE id = ?", (import_id,)).fetchone() if conn else None
        if conn:
            conn.close()
        if row is None:
            raise ValueError("Unknown import")
        return row

    def report(self, import_id):
        row = self._row(import_id)
        out = json.loads(row["report_json"])
        out.update(id=row["id"], text_kept=row["kept_text"] is not None, hands_ok=row["hands_ok"])
        return out

    def kept_text(self, import_id):
        row = self._row(import_id)
        if row["kept_text"] is None:
            raise ValueError("The original text of this import was not kept")
        return {"id": row["id"], "filename": row["filename"], "text": row["kept_text"]}

    def forget_text(self, import_id):
        self._row(import_id)
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute("UPDATE imports SET kept_text = NULL WHERE id = ?", (import_id,))
            finally:
                conn.close()
        return {"forgotten": True}
