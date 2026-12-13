"""The GGPoker / PokerCraft export text reader (docs/WINRATE_SPEC.md, Part A).

GG files look like PokerStars text with differences: "Poker Hand #HD..." (cash) or "#TM..." (tournament) headers, a literal "Hero" for the person,
anonymised ids for everyone else, capitalised actions ("Calls $0.50", "Raises $0.50 to $1.50"), straddles, run-it-twice sections, a fee list on the
"Total pot" line and bounty lines in knockout events.

The reader is tolerant. A hand it cannot understand is skipped with a counted reason (`handhistory.Fail`); a file never aborts. What it reads:

* cash (money amounts, kept in cents) and tournament (chips) hands of No-Limit Hold'em, Pot-Limit Omaha with four, five and six hole cards (and Hi/Lo), and fixed-limit
  Hold'em, all of which the replay engine records. Anything else (stud, short deck and so on) is a counted skip.
* antes, small and big blinds and an under-the-gun straddle (the engine records it as `blinds.straddle`). A straddle from another seat, a second straddle, a dead or
  missed blind, or an ante posted by one player only, is a counted skip.
* run it twice ("FIRST/SECOND FLOP, TURN, RIVER"): the first run is the record, the hand is marked `ran_twice`, and the money is the text's (both runs).
* a showdown where a hand was mucked and never shown: the engine cannot settle a pot it has not seen the cards of, so the stored record stops before the last action
  (`partial`), the replay says so, and every figure is still counted from the text. No card is ever invented for the record.
* the chip check: what went in (net of the uncalled bet returned) must equal what was collected plus the fees on the "Total pot" line. A hand that fails is imported
  but flagged `unbalanced`.
"""
import re
from decimal import Decimal

from . import handhistory as hh
from .handhistory import Fail
from .hands import HandError, replay
from .variants import VARIANTS

SITE = "GGPoker"
HEADER = re.compile(r"^Poker Hand #(?P<id>[A-Za-z]{1,4}\d+)\s*:\s*(?P<rest>.*)$")
DETECT = re.compile(r"^Poker Hand #[A-Za-z]{1,4}\d+\s*:", re.M)
TABLE = re.compile(r"^Table '(?P<name>.*)'[^']*?Seat #(?P<button>\d+) is the button")
CUR = hh.CURRENCY_SYMBOLS
SEAT = re.compile(rf"^Seat (?P<seat>\d+): (?P<name>.+?) \((?P<stack>[{CUR}]?\d[\d,]*(?:\.\d+)?)(?: in chips)?(?:,[^)]*)?\)(?P<tail>.*)$")
AMT = rf"[{CUR}]?\d[\d,]*(?:\.\d+)?"
ALL_IN = r"(?:\s+and is all-in|\s+all-in)?"
STREET = re.compile(r"^\*\*\* (?:(?P<run>FIRST|SECOND|THIRD) )?(?P<street>FLOP|TURN|RIVER) \*\*\* \[(?P<old>[^\]]*)\](?: \[(?P<new>[^\]]*)\])?")
NUM = r"\d[\d,]*(?:\.\d+)?"
LEVEL = re.compile(rf"Level\s*(?P<n>\d+)\s*\(\s*(?P<sb>{NUM})\s*/\s*(?P<bb>{NUM})(?:\s*\(\s*(?P<ante>{NUM})\s*\))?\s*\)")
CASH_BLINDS = re.compile(rf"\((?P<c1>[{CUR}]?)(?P<sb>\d[\d,]*(?:\.\d+)?)\s*/\s*(?P<c2>[{CUR}]?)(?P<bb>\d[\d,]*(?:\.\d+)?)(?:\s+(?P<code>[A-Z]{{3}}))?\)")
BUY_IN = re.compile(rf"(?<![\w.])[{CUR}]?(\d[\d,]*(?:\.\d{{1,2}})?)\s*\+\s*[{CUR}]?(\d[\d,]*(?:\.\d{{1,2}})?)(?:\s*\+\s*[{CUR}]?(\d[\d,]*(?:\.\d{{1,2}})?))?(?![\w.])")
STAMP = re.compile(r"(\d{4})/(\d{2})/(\d{2})\s+(\d{1,2}):(\d{2}):(\d{2})(?:\s+((?:UTC|GMT)\s?[+-]\d{1,2}(?::?\d{2})?|[A-Z]{1,5}(?![a-z])|[+-]\d{2}:?\d{2}))?")
BOUNTY_WON = re.compile(rf"(?i)\b(?:wins|won|receives?|collects?|collected|earns?|earned)\s+(?:the\s+)?([{CUR}]\d[\d,]*(?:\.\d+)?)\s+(?:knockout\s+)?bounty")
BOMB = re.compile(r"(?i)bomb[ -]?pot")
SHORT_DECK = re.compile(r"(?i)short[ -]?deck|\b6\s*\+\s*hold")
COURCHEVEL = re.compile(r"(?i)courchevel")
SETTLED = re.compile(r"(?i)\b(ev[ -]?cash[ -]?out|cash(?:ed|es)?[ -]?out|insurance)\b")
RUSH = re.compile(r"(?i)\brush")
AOF = re.compile(r"(?i)\baof\b|all[ -]?in[ -]or[ -]fold|\ballin\s*or\s*fold")
GAME_WORDS = re.compile(r"(?i)\b(?:hold'?em|omaha(?:\s*(?:hi[/ -]?lo|[568]))?|no[ -]?limit|pot[ -]?limit|fixed[ -]?limit|limit|nlh?|plo\d?)\b")
NOISE_WORDS = re.compile(r"(?i)(?:leaves|joins|disconnect|connected|timed out|has returned|sitting out|sits out|bounty|rabbit|insurance|bingo|fortune|jackpot|"
                         r"finished|eliminated|wins the|re-?buy|add-?on|said|chat|received|level|mucks|doesn'?t show|does not show|show your|waiting|sat down|stands up|ticket|satellite|package|seat in)")


def tournament_words(head_part, buy_in_match, parts):
    """(name, format words) from the tournament part of a header: the words left when the id, the buy-in amounts and the game are taken away (empty when nothing is left: the site
    gave no name), and 'bounty', 'freezeout' or 're-entry' only where the header says so (three buy-in amounts are a prize part, a bounty part and a fee: a knockout event)."""
    text = re.sub(r"^.*?Tournament\s*#\d+\s*,?\s*", "", head_part)
    if buy_in_match:
        text = text.replace(buy_in_match.group(0), " ")
    low = head_part.lower()
    formats = []
    if parts >= 3 or re.search(r"\bbounty\b|\bpko\b|knock-?out|\bko\b", low):
        formats.append("bounty")
    if "freezeout" in low or "freeze-out" in low:
        formats.append("freezeout")
    if re.search(r"re-?entry|\brebuy", low):
        formats.append("re-entry")
    text = GAME_WORDS.sub(" ", text)
    text = re.sub(r"\s+", " ", text).strip(" ,-:")
    return (text[:80] if re.search(r"[A-Za-z]{2}", text) else ""), formats


def label_parts(head_part, parts=None):
    """(labels, parts as written, header text without the labelled amounts): {'prize', 'bounty', 'fee'} in cents when the header itself names all three amounts ("Prize $4.55,
    Bounty $4.55, Fee $0.90" or "$4.55 Bounty + ..."), else (None, parts, header). A part is only labelled when the text says so; when `parts` (from "a+b+c") is given the labels must
    account for exactly those amounts."""
    cents = lambda text: int(Decimal(text.replace(",", "")) * 100)
    hits = {}
    for rx, which in ((rf"(?i)\b(prize|bounty|fee|rake)\b\s*[:=]?\s*[{CUR}]?({NUM})", (1, 2)), (rf"(?i)[{CUR}]?({NUM})\s*\(?\s*(prize|bounty|fee|rake)\b", (2, 1))):
        for m in re.finditer(rx, head_part):
            label = "fee" if m[which[0]].lower() == "rake" else m[which[0]].lower()
            hits.setdefault(label, (m.start(), m.end(), cents(m[which[1]])))
    if set(hits) == {"prize", "bounty", "fee"}:
        ordered = sorted(hits.values())
        written = [h[2] for h in ordered]
        if parts is None or sorted(written) == sorted(parts):
            text = head_part
            for start, end, _ in reversed(ordered):
                text = text[:start] + " " + text[end:]
            return {k: v[2] for k, v in hits.items()}, (parts if parts is not None else written), text
    return None, parts or [], head_part


def detect(text):
    return bool(DETECT.search(text))


def split(lines):
    """([chunk], stray): a chunk is [(line number, text)] for one hand; stray are the numbers of non-blank lines before the first hand."""
    starts = [i for i, text in enumerate(lines) if HEADER.match(text) and not text[:1].isspace()]
    stray = [i + 1 for i in range(starts[0]) if lines[i].strip()] if starts else []
    chunks = []
    for k, start in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(lines)
        while end > start + 1 and not lines[end - 1].strip():
            end -= 1
        chunks.append([(n + 1, lines[n]) for n in range(start, end)])
    return chunks, stray


def classify(rest):
    """(variant key, name) from the header's game words, or raises Fail."""
    low = rest.lower()
    if SHORT_DECK.search(low):
        raise Fail("Short Deck (6+) hold'em is not read by the importer: its antes, button blind and hand ranking differ from the games the site records")
    if COURCHEVEL.search(low):
        raise Fail("Courchevel is not read by the importer: its first flop card is dealt face up before the betting, which the text does not let the record hold")
    omaha = "omaha" in low or re.search(r"\bplo", low) is not None
    holdem = "hold" in low or re.search(r"\bnlh", low) is not None
    if not omaha and not holdem:
        raise Fail("the game is not recognised on the header line (the site records Hold'em and Omaha)")
    hilo = bool(re.search(r"hi[/ -]?lo|\bplo8|\bo8\b", low))
    size = 4
    if omaha:
        if re.search(r"\bplo\s*-?\s*5(?!\d)|\b5\s*-?\s*cards?\b|omaha\s*-?\s*5(?!\d)|\bo\s*-?\s*5\b", low):
            size = 5
        elif re.search(r"\bplo\s*-?\s*6(?!\d)|\b6\s*-?\s*cards?\b|omaha\s*-?\s*6(?!\d)|\bo\s*-?\s*6\b", low):
            size = 6
    if re.search(r"no[ -]?limit|\bnl\b", low):
        limit = "nl"
    elif re.search(r"pot[ -]?limit|\bpl\b|\bplo", low):
        limit = "pl"
    elif re.search(r"fixed[ -]?limit|\bfl\b|\blimit\b", low):
        limit = "fl"
    else:
        limit = "pl" if omaha else "nl"
    if omaha:
        if limit == "fl":
            if hilo and size == 4:
                return "lo8", VARIANTS["lo8"].name
            raise Fail("fixed-limit Omaha is not supported (the site records limit Omaha Hi/Lo)")
        if limit == "nl":
            raise Fail("No-Limit Omaha is not supported (the site records Pot-Limit Omaha)")
        key = {(4, False): "plo", (4, True): "plo8", (5, False): "plo5", (5, True): "bigo", (6, False): "plo6"}.get((size, hilo))
        if key is None:
            raise Fail("six-card Omaha Hi/Lo is not supported")
        return key, VARIANTS[key].name
    if hilo:
        raise Fail("Hold'em Hi/Lo is not a game the site records")
    if limit == "fl":
        return "lhe", VARIANTS["lhe"].name
    if limit == "pl":
        raise Fail("Pot-Limit Hold'em is not supported (the site records No-Limit Hold'em)")
    return "nlhe", VARIANTS["nlhe"].name


def _name_of(line, names):
    for name in names:
        if line.startswith(name + ": "):
            return name, line[len(name) + 2:], True
        if line.startswith(name + " "):
            return name, line[len(name) + 1:], False
    return None, line, False


def parse_hand(chunk, filename):
    names_seen = {}
    try:
        scale = 1
        while True:
            try:
                return _parse(chunk, filename, names_seen, scale)
            except Fail as fail:
                if fail.fractional and scale < 100:
                    scale *= 10                                       # fractional tournament chips ("0.5"): every amount of the hand is written in tenths (then hundredths) of a chip, exactly
                    continue
                raise
    except Fail as fail:
        if fail.line is None:
            fail.line = chunk[0][0]
        fail.names = names_seen
        raise


def _parse(chunk, filename, names_seen, scale=1):
    first, head = chunk[0]
    m = HEADER.match(head)
    rest = m["rest"]
    site_hand = m["id"]
    tournament = bool(re.search(r"Tournament\s*#\d+", rest))
    for no, text in chunk:
        if BOMB.search(text) and (no == first or text.startswith(("Table ", "***")) or re.search(r"(?i)\bposts?\b.*bomb", text)):
            raise Fail("a bomb pot hand (every player antes a fixed amount and the hand starts on the flop with no blinds) is not something the engine can replay", no)
    key, game_name = classify(rest)
    cash, currency, nominal, level = False, None, None, None
    if tournament:
        lv = LEVEL.search(rest)
        if lv:
            nominal = (hh.to_units(lv["sb"], False, first, scale), hh.to_units(lv["bb"], False, first, scale))
            level = int(lv["n"])
    else:
        cb = CASH_BLINDS.search(rest)
        if cb:
            cash = bool(cb["c1"] or cb["c2"] or cb["code"])
            sign = cb["c1"] or cb["c2"]
            currency = cb["code"] or {"$": "USD", "€": "EUR", "£": "GBP"}.get(sign, sign or None)          # a sign other than $, € or £ is kept as written, not turned into a code
            nominal = (hh.to_units(cb["sb"], cash, first), hh.to_units(cb["bb"], cash, first))
    stamp = STAMP.search(rest)
    played, zone = None, None
    if stamp:
        played, zone = hh._iso(*(int(x) for x in stamp.groups()[:6])), stamp.group(7)
    tournament_id = (re.search(r"Tournament\s*#(\d+)", rest) or [None, ""])[1]
    buy_in = buy_in_fee = buy_in_labels = None
    buy_in_parts, tourney_name, formats = [], "", []
    if tournament:
        head_part = whole_head = rest.split(" - ")[0]
        b = BUY_IN.search(head_part)
        if b:
            parts = [Decimal(x.replace(",", "")) for x in b.groups() if x]
            buy_in = int(sum(parts) * 100)                                  # the cost is the total of the parts, whatever order they are written in
            buy_in_parts = [int(x * 100) for x in parts]                    # as written
            buy_in_labels, _, _ = label_parts(head_part, buy_in_parts)
            if buy_in_labels:
                buy_in_fee = buy_in_labels["fee"]
            elif len(parts) == 2:
                buy_in_fee = buy_in_parts[-1]                               # "prize + fee"
            elif len(parts) == 1:
                buy_in_fee = 0
            # three amounts the header does not name: no part is called the fee or the bounty (prize+bounty+fee and prize+fee+bounty both occur)
        else:
            buy_in_labels, buy_in_parts, head_part = label_parts(head_part)          # "Prize $x Bounty $y Fee $z": the header names them
            if buy_in_labels:
                buy_in = sum(buy_in_parts)
                buy_in_fee = buy_in_labels["fee"]
        if buy_in is not None:
            currency = currency or next((code for sign, code in (("$", "USD"), ("€", "EUR"), ("£", "GBP")) if sign in whole_head), None) or next((c for c in CUR if c in whole_head), None)
        tourney_name, formats = tournament_words(head_part, b, len(buy_in_parts))
        if re.search(r"(?i)satellite", head_part) and "satellite" not in formats:
            formats.append("satellite")
    # --- table and seats ---
    if len(chunk) < 2 or not (t := TABLE.match(chunk[1][1])):
        raise Fail("the Table line is missing after the hand header", chunk[min(1, len(chunk) - 1)][0])
    table, button = t["name"], int(t["button"])
    if RUSH.search(rest) or RUSH.search(table):
        formats.append("rush")
    if AOF.search(rest) or AOF.search(table):
        formats.append("aof")
    seats, i = {}, 2
    while i < len(chunk) and (s := SEAT.match(chunk[i][1])):
        number = int(s["seat"])
        if number in seats:
            raise Fail(f"seat {number} is listed twice", chunk[i][0])
        out = any(w in s["tail"] for w in ("sitting out", "out of hand", "sits out"))
        seats[number] = {"name": s["name"], "token": s["stack"], "out": out, "line": chunk[i][0]}
        if tournament and re.search(r"(?i)\bbounty\b", chunk[i][1]) and "bounty" not in formats:
            formats.append("bounty")
        names_seen[s["name"]] = f"Seat {number}"
        i += 1
    if len(seats) < 2:
        raise Fail("fewer than two seats are listed", chunk[min(i, len(chunk) - 1)][0])
    if not tournament and not cash and any(c in seats[n]["token"] for n in seats for c in "$€£"):
        cash = True
    for seat in seats.values():
        seat["stack"] = hh.to_units(seat["token"], cash, seat["line"], scale)
    names = sorted((s["name"] for s in seats.values()), key=len, reverse=True)
    seat_of_name = {s["name"]: n for n, s in seats.items()}
    if len(seat_of_name) != len(seats):
        raise Fail("two seats have the same player name", first)

    def amount(token, no):
        return hh.to_units(token, cash, no, scale)

    invested = {n: 0 for n in names}
    street_bet = {n: 0 for n in names}
    returned, collected = {}, {}
    posts, ante_posts, actions, action_lines = [], {}, [], []
    cards, dealt, board, folded = {n: [] for n in names}, [], [], set()
    shown_summary = {}
    bounty_lines = []
    stated = {"total": None, "fees": None, "board": None}
    ran_twice, in_second = False, False
    section = "pre"
    for no, raw in chunk[i:]:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("*** "):
            if line.startswith("*** HOLE CARDS ***"):
                section = "play"
            elif line.startswith("*** SUMMARY ***"):
                section = "summary"
            elif re.match(r"^\*\*\* (?:(?:FIRST|SECOND|THIRD) )?SHOW ?DOWN \*\*\*", line):
                section = "play"
                if re.match(r"^\*\*\* (?:SECOND|THIRD)\b", line):
                    ran_twice = in_second = True
            elif (st := STREET.match(line)):
                section = "play"
                run = st["run"]
                if run in ("SECOND", "THIRD"):
                    ran_twice = in_second = True
                    continue
                if run == "FIRST":
                    ran_twice = True
                old = hh._cards(st["old"], "board", no)
                new = hh._cards(st["new"], "board", no) if st["new"] else []
                found = old + new
                want = {"FLOP": 3, "TURN": 4, "RIVER": 5}[st["street"]]
                if len(found) != want or (board and found[:len(board)] != board):
                    raise Fail(f"the {st['street'].lower()} does not follow the board before it", no)
                board = found
                street_bet = {n: 0 for n in names}
            elif section == "pre":
                section = "play"                                       # an unknown banner is not a reason to lose the hand
            continue
        if section == "summary":
            low = line.lower()
            if low.startswith("total pot"):
                total = re.match(rf"(?i)total pot\s*\(?\s*({AMT})", line)
                stated["total"] = amount(total[1], no) if total else None
                fees = 0
                for _, value in re.findall(rf"\|\s*([A-Za-z][A-Za-z ]*?)\s*\(?\s*({AMT})\s*\)?", line):
                    fees += amount(value, no)
                stated["fees"] = fees
            elif low.startswith("board"):
                if "[" in line and not ran_twice:
                    stated["board"] = hh._cards(re.search(r"\[([^\]]*)\]", line)[1], "board", no)
            elif (sl := re.match(r"^Seat (\d+): (.*)$", line)) and int(sl[1]) in seats:
                shown = re.search(r"\b(?:showed|mucked) \[([^\]]+)\]", sl[2])
                if shown:
                    shown_summary[seats[int(sl[1])]["name"]] = (hh._cards(shown[1], "shown cards", no), no)
            continue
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
            shown = re.match(r"^\s*\[([^\]]+)\]", line[len("Dealt to " + who):])           # the cards come after the whole name (a name can hold brackets)
            if shown:
                found = hh._cards(shown[1], f"{who}'s cards", no)
                if cards[who] and cards[who] != found:
                    raise Fail(f"{who}'s cards are given twice and differ", no)
                cards[who] = found
                dealt.append(who)
            continue
        name, body, colon = _name_of(line, names)
        settled = SETTLED.search(body if name is not None else line)
        if settled and not line.startswith(("Seat ", "Total pot")):
            word = re.sub(r"[ -]+", " ", settled[1].lower())
            kind = "an EV cash out" if word.startswith("ev") else "an insurance" if word == "insurance" else "a cash out"
            raise Fail(f"the hand was settled by {kind} line, so the money in the text is not what the cards alone give and the engine cannot replay it", no)
        if name is None:
            continue                                                   # a line about nobody at the table (a banner, a rabbit-hunt note): not part of the betting
        body = re.sub(r"\s*\[[^\]]*timed out[^\]]*\]\s*$", "", body).strip()
        if (c := re.match(rf"(?i)^collected ({AMT}) from (?:the )?(?:main |side )?pot(?:[ -]?\d+)?\b", body)):
            collected[name] = collected.get(name, 0) + amount(c[1], no)
            continue
        if re.search(r"(?i)bounty", body) and not re.match(r"(?i)^(?:posts|calls|bets|raises)", body):
            if (bw := BOUNTY_WON.search(body)):                          # money only: an amount with a currency sign (a bounty paid in chips is not money)
                bounty_lines.append((name, int(Decimal(bw[1].lstrip("$€£").replace(",", "")) * 100)))
            continue
        if (p := re.match(rf"(?i)^posts? (?:the )?ante\s*({AMT}){ALL_IN}$", body)):
            ante_posts[name] = amount(p[1], no)
            invested[name] += ante_posts[name]
            continue
        if (p := re.match(rf"(?i)^posts? (small|big) blind\s*({AMT}){ALL_IN}$", body)):
            value = amount(p[2], no)
            posts.append((p[1].lower(), name, value, no))
            invested[name] += value
            street_bet[name] += value
            continue
        if (p := re.match(rf"(?i)^(?:posts? (?:a |the )?)?straddle\s*({AMT}){ALL_IN}$", body)):
            value = amount(p[1], no)
            posts.append(("straddle", name, value, no))
            invested[name] += value
            street_bet[name] += value
            continue
        if (p := re.match(rf"(?i)^posts? (?:a |the |his |her )?dead (?:small |big )?blind\s*({AMT}){ALL_IN}$", body)):
            value = amount(p[1], no)
            posts.append(("dead", name, value, no))
            invested[name] += value                                    # dead money is not a bet: it does not count towards what the player has bet on the street
            continue
        if (p := re.match(rf"(?i)^posts? (?:a |the )?small (?:&|and) big blinds?\s*({AMT}){ALL_IN}$", body)):
            value = amount(p[1], no)
            if not nominal:
                raise Fail("a small-and-big-blind post needs the table's blinds on the header line to split it", no)
            live = min(nominal[1], value)
            posts.append(("both", name, value, no))
            invested[name] += value
            street_bet[name] += live
            continue
        if re.match(r"(?i)^posts?\b", body):
            raise Fail("this post is not one of: ante, small blind, big blind, straddle, dead blind, small and big blinds", no)
        if section == "pre":
            if NOISE_WORDS.search(body) or not colon:
                continue
            raise Fail(f"{name}: an action before the cards are dealt: {body[:30]}", no)
        if in_second and not re.match(r"(?i)^shows?\b", body):
            continue                                                   # the second run has no betting; only its results (collected lines) count
        if (p := re.match(r"(?i)^shows?\s*\[([^\]]+)\]", body)):
            found = hh._cards(p[1], f"{name}'s cards", no)
            if cards[name] and cards[name] != found:
                raise Fail(f"{name}'s cards are given twice and differ (shown)", no)
            cards[name] = found
            continue
        if re.match(r"(?i)^(?:mucks?(?: hand)?|doesn'?t show hand|does not show.*)$", body):
            continue
        low = body.lower()
        if low == "folds":
            actions.append({"player": name, "action": "fold"}); folded.add(name)
        elif low == "checks":
            actions.append({"player": name, "action": "check"})
        elif (p := re.match(rf"(?i)^calls\s*({AMT}){ALL_IN}$", body)):
            value = amount(p[1], no)
            invested[name] += value
            street_bet[name] += value
            actions.append({"player": name, "action": "call"})
        elif (p := re.match(rf"(?i)^bets\s*({AMT}){ALL_IN}$", body)):
            value = amount(p[1], no)
            invested[name] += value - street_bet[name]
            street_bet[name] = value
            actions.append({"player": name, "action": "bet", "amount": value})
        elif (p := re.match(rf"(?i)^raises\s*({AMT})\s*to\s*({AMT}){ALL_IN}$", body)):
            to = amount(p[2], no)
            invested[name] += to - street_bet[name]
            street_bet[name] = to
            actions.append({"player": name, "action": "raise", "amount": to})
        elif NOISE_WORDS.search(body):
            continue
        else:
            raise Fail(f"action not understood: {body[:40]}", no)
        action_lines.append(no)
    if not collected:
        raise Fail("no 'collected' line: the hand is cut off or its result is not in the text", chunk[-1][0])
    # --- who sits where ---
    active = sorted(n for n, s in seats.items() if not s["out"])
    if len(active) < 2 or len(active) > 9:
        raise Fail(f"{len(active)} players are dealt in; the site replays 2 to 9", first)
    def after(seat):
        return next((s for s in active if s > seat), active[0])
    if len(active) == 2:
        if button not in active:
            raise Fail("heads-up, the small blind must be on the button", first)
        sb_seat = button
        bb_seat = next(s for s in active if s != button)
    else:
        sb_seat = after(button)
        bb_seat = after(sb_seat)
    sb_name, bb_name = seats[sb_seat]["name"], seats[bb_seat]["name"]
    if ante_posts and not any(p[0] in ("small", "big") for p in posts):
        raise Fail("an ante-only hand (antes are posted and no blinds) is not something the engine can replay", first)
    small = [p for p in posts if p[0] == "small" and p[1] == sb_name]
    big = [p for p in posts if p[0] == "big" and p[1] == bb_name]
    if len(small) != 1:
        raise Fail("the small blind seat did not post a small blind (a missing small blind, which the record cannot hold: it always has one)" if not small else
                   "the small blind seat posted more than one small blind", (small or posts or [(0, 0, 0, first)])[0][3])
    if len(big) != 1:
        raise Fail("the big blind seat did not post a big blind (a missing big blind, which the record cannot hold)" if not big else "the big blind seat posted more than one big blind",
                   (big or posts or [(0, 0, 0, first)])[0][3])
    ring = active[active.index(sb_seat):] + active[:active.index(sb_seat)]
    order = [seats[s]["name"] for s in ring]
    for who in invested:
        if seat_of_name[who] not in active and (invested[who] or any(a["player"] == who for a in actions)):
            raise Fail(f"{who} is listed as sitting out but takes part in the hand", first)
    stacks = {seats[s]["name"]: seats[s]["stack"] for s in active}
    # --- extra posts: straddles (from any seat after the big blind, one or several), dead blinds, and blinds posted out of position ---
    big_value = nominal[1] if nominal else big[0][2]
    extras = {}
    for kind, who, value, no in posts:
        if (kind, who, value, no) in (small[0], big[0]):
            continue
        if seat_of_name[who] not in active:
            raise Fail(f"{who} posts while sitting out", no)
        if who in (sb_name, bb_name):
            raise Fail("a blind seat posts a second time (a straddle or a second blind from the small or big blind seat is not something the record can hold)", no)
        if len(active) < 3:
            raise Fail("an extra post heads-up is not something the site can replay", no)
        entry = extras.setdefault(who, {"live": 0, "dead": 0, "no": no})
        live, dead = {"straddle": (value, 0), "big": (value, 0), "dead": (0, value), "small": (0, value), "both": (min(big_value, value), max(0, value - big_value))}[kind]
        if live and entry["live"]:
            raise Fail(f"{who} posts two live blinds", no)
        if live and live < big_value:
            raise Fail("a live post smaller than the big blind (a short all-in post) is not something the record can hold", no)
        entry["live"] += live
        entry["dead"] += dead
    straddle, post_list = 0, []
    only = list(extras.items())
    if len(only) == 1 and only[0][1]["live"] > big_value and not only[0][1]["dead"] and ring.index(seat_of_name[only[0][0]]) == 2 and len(active) >= 3:
        straddle = only[0][1]["live"]                       # the single under-the-gun straddle keeps the record's own field
    else:
        for who in order:
            if who in extras:
                post_list.append({"player": who, **({"live": extras[who]["live"]} if extras[who]["live"] else {}), **({"dead": extras[who]["dead"]} if extras[who]["dead"] else {})})
        last = 0
        for item in post_list:
            if item.get("live", 0) > big_value:
                if item["live"] < last:
                    raise Fail("straddles are not in increasing amounts from one seat to the next, which the record cannot hold", extras[item["player"]]["no"])
                last = item["live"]
    if len(active) >= 3 and (straddle or post_list) and VARIANTS[key].structure == "fixed-limit":
        raise Fail("a straddle or an extra post in a fixed-limit game is not something the site can replay", first)
    ante = 0
    if ante_posts:
        ante = max(ante_posts.values())
        for who in order:
            if ante_posts.get(who) != min(ante, stacks[who]):
                raise Fail("antes are not posted by every player (a big-blind ante or an uneven ante is not something the site can replay)", first)
    small_value = nominal[0] if nominal else small[0][2]
    big_value = nominal[1] if nominal else big[0][2]
    if small[0][2] != min(small_value, stacks[sb_name] - ante_posts.get(sb_name, 0)) or big[0][2] != min(big_value, stacks[bb_name] - ante_posts.get(bb_name, 0)):
        raise Fail(f"the blinds posted ({small[0][2]}/{big[0][2]}) are not the table's blinds ({small_value}/{big_value})", small[0][3])
    for who in collected:
        if who not in stacks:
            raise Fail(f"{who} collects chips but is not in the hand", first)
    for who, (found, no) in shown_summary.items():
        if who in stacks and not cards[who]:
            cards[who] = found
    if stated["board"] is not None and stated["board"] != board:
        raise Fail("the board in the summary differs from the board dealt", chunk[-1][0])
    # --- who is the hero ---
    mine = [n for n in dict.fromkeys(dealt) if cards[n]]
    hero = "Hero" if "Hero" in mine else (mine[0] if len(mine) == 1 and "Hero" not in seat_of_name else None)       # the person is literally "Hero" in GG exports
    if hero is None and "Hero" in seat_of_name and seats[seat_of_name["Hero"]]["out"]:
        raise Fail("the hero is sitting out this hand", first)
    if hero is None and len(mine) > 1 and "Hero" not in seat_of_name:
        raise Fail("several players have cards on 'Dealt to' lines and none is called Hero, so which player is you is not known", first)
    if hero is None:
        raise Fail("the hero was not dealt in or is absent from the hand (no 'Dealt to Hero' line with cards)", first)
    if hero not in stacks:
        raise Fail("the hero is sitting out", first)
    # --- the chips ---
    net_invested = {n: invested[n] - returned.get(n, 0) for n in order}
    if any(v < 0 for v in net_invested.values()):
        raise Fail("an uncalled bet returned is larger than the chips the player put in", first)
    total_in, total_out = sum(net_invested.values()), sum(collected.get(n, 0) for n in order)
    unbalanced = None
    if stated["fees"] is not None:
        if total_out + stated["fees"] != total_in:
            unbalanced = f"chips collected ({total_out}) plus fees ({stated['fees']}) are not what went in ({total_in})"
        elif stated["total"] is not None and stated["total"] != total_in:
            unbalanced = f"the total pot in the text ({stated['total']}) is not what went in ({total_in})"
    elif total_out > total_in:
        unbalanced = f"more chips were collected ({total_out}) than went in ({total_in})"
    net = {n: collected.get(n, 0) - net_invested[n] for n in order}
    live = [n for n in order if n not in folded]
    went = len(live) > 1
    partial = went and any(not cards[n] for n in live)
    blinds = {"small": small_value, "big": big_value, "ante": ante, **({"straddle": straddle} if straddle else {}), **({"posts": post_list} if post_list else {})}
    players = [{"name": n, "stack": stacks[n], "cards": cards[n]} for n in order]
    record = {"title": f"{game_name} {small_value}/{big_value} #{site_hand}"[:120], "variant": key, "source": f"Imported from GGPoker text: {filename}"[:200],
              "blinds": blinds, "players": players, "board": board, "actions": actions}
    stored = {**record, "actions": actions[:-1]} if partial else record
    others = [stacks[n] for n in order if n != hero]
    tags = {"site": SITE, "site_hand_id": site_hand, "tournament_id": tournament_id, "buy_in": buy_in, "buy_in_fee": buy_in_fee, "currency": currency, "level": level,
            "big_blind": big_value, "table_size": len(order), "hero_stack": stacks[hero], "hero_stack_bb": round(stacks[hero] / big_value, 2),
            "effective_bb": round(min(stacks[hero], max(others)) / big_value, 2), "ran_twice": ran_twice, "unbalanced": unbalanced is not None,
            "partial": partial, "cash": not tournament, "chip_scale": scale, "formats": list(formats)}
    if tournament:                                                    # what the header and the text say about the event (the tournament log proposals read these)
        tags.update({"buy_in_parts": buy_in_parts, "buy_in_labels": buy_in_labels, "tourney_name": tourney_name,
                     "bounty_cents": sum(c for n, c in bounty_lines if n == hero), "bounty_lines": sum(1 for n, c in bounty_lines if n == hero)})
    return {"record": stored, "full_record": record, "format": "gg", "hero": hero, "hero_candidates": [hero], "unit": "cents" if cash else "chips", "currency": currency,
            "time": played, "time_zone": zone, "table": table,
            "origin": {"site": SITE, "hand": site_hand, "tournament": tournament_id or None},
            "seat_numbers": {seats[s]["name"]: s for s in active}, "action_lines": action_lines,
            "line_from": first, "line_to": chunk[-1][0], "label": f"#{site_hand}", "tournament": tournament,
            "posted": {n: ante_posts.get(n, 0) + sum(p[2] for p in posts if p[1] == n) for n in order},
            "expected": {"net": net, "rake": stated["fees"] or 0, "total": stated["total"], "pots": [], "collected": {n: collected.get(n, 0) for n in order},
                         "invested": net_invested, "live": live},
            "gg": {"tags": tags, "unbalanced_reason": unbalanced, "partial": partial, "ran_twice": ran_twice, "went": went, "live": live},
            "game_name": game_name}


def read(name, text_lines):
    """(items, notes) for one GG text; an item is ('hand', parsed) or ('fail', dict)."""
    chunks, stray = split(text_lines)
    notes = [f"Text before the first hand (lines {stray[0]} to {stray[-1]}) was ignored."] if stray else []
    items = []
    for chunk in chunks:
        items.append(hh._attempt(lambda c=chunk: parse_hand(c, name), chunk[0][0], chunk[-1][0], "#" + HEADER.match(chunk[0][1])["id"]))
    return items, notes


# ---------- verification ----------
def dummy_filled(record):
    """For the decision rows only, never stored or shown: a copy of the record with throw-away cards for the players whose hands were mucked (and the rest of the board),
    so a replay can reach the end and its rows be read."""
    vobj = VARIANTS[record["variant"]]
    used = {c for p in record["players"] for c in p["cards"]} | set(record["board"])
    spare = [r + s for s in "shdc" for r in "AKQJT98765432" if r + s not in used]
    players = []
    for p in record["players"]:
        if p["cards"]:
            players.append(p)
        else:
            take, spare = spare[:vobj.hole_cards], spare[vobj.hole_cards:]
            players.append({**p, "cards": take})
    board = list(record["board"])
    while len(board) < 5:
        board.append(spare.pop(0))
    return {**record, "players": players, "board": board}


def verify(parsed):
    """Replay the hand. Returns the outcome the decision rows and positions are read from: a complete one (for a partial hand, a replay of a copy with throw-away cards, used
    for nothing else). Raises Fail when the engine does not accept the actions."""
    gg = parsed["gg"]
    try:
        outcome = replay(parsed["record"], with_equity=False)
    except HandError as exc:
        message = str(exc)
        m = re.match(r"(?:Action|After action) (\d+)", message)
        line = parsed["action_lines"][int(m[1]) - 1] if m and int(m[1]) <= len(parsed["action_lines"]) else parsed["line_from"]
        raise Fail(f"the engine does not accept the hand: {message}", line) from None
    start = {p["name"]: p["stack"] for p in parsed["record"]["players"]}
    for p in outcome["frames"][0]["players"]:
        if start[p["name"]] - p["stack"] != parsed["posted"][p["name"]]:
            raise Fail(f"the engine's posts do not match the text: {p['name']} posted {start[p['name']] - p['stack']} in the replay and {parsed['posted'][p['name']]} in the text "
                       "(a post the record cannot hold)", parsed["line_from"])
    if gg["partial"]:
        try:
            outcome = replay(dummy_filled(parsed["full_record"]), with_equity=False)
        except HandError as exc:
            raise Fail(f"the engine does not accept the hand: {exc}", parsed["line_from"]) from None
        parsed["checked"] = "the actions replay up to the last action; the result is the text's (a hand was mucked and never shown)"
    elif not outcome["complete"]:
        raise Fail("the hand does not finish: " + outcome["frames"][-1]["note"], parsed["line_to"])
    else:
        parsed["checked"] = "the replay accepts the actions; the result is the text's"
        if not gg["ran_twice"]:
            payoffs = outcome["summary"]["payoffs"]
            collected, invested = parsed["expected"]["collected"], parsed["expected"]["invested"]
            for who in collected:
                gross = payoffs[who] + invested[who]
                if (gross > 1) != (collected[who] > 1) and not gg["unbalanced_reason"]:
                    gg["unbalanced_reason"] = f"the replay gives {who} {gross} of the pot but the text says {collected[who]} was collected"
    if gg["unbalanced_reason"]:
        gg["tags"]["unbalanced"] = True
    return outcome


def prepare(entry, options, source_name, import_time):
    """The record and played block as stored for one GG hand (the same shape handhistory.prepare gives, plus status and the site's own hand id)."""
    from . import played as played_module
    from .hands import normalize
    parsed, outcome = entry["parsed"], entry["outcome"]
    gg = parsed["gg"]
    hero = parsed["hero"]
    normal = normalize(parsed["record"])
    seats = normal["players"]
    seat = next(i for i, p in enumerate(seats) if p["name"] == hero)
    big = normal["blinds"]["big"]
    net = parsed["expected"]["net"][hero]
    others = [p["name"] for p in seats if p["name"] != hero]
    label = others[0] if len(others) == 1 else f"{len(others)} opponents"
    meta = {"kind": "import", "hero": hero, "opponent": {"key": "imported", "label": label[:40]}, "time": parsed["time"] or import_time,
            "time_known": parsed["time"] is not None, "time_zone": parsed["time_zone"], "game": normal["variant"], "game_name": outcome["variant_name"],
            "showdown": bool(gg["went"]), "stakes": {"small": normal["blinds"]["small"], "big": big, "stack_bb": seats[seat]["stack"] // big},
            "hero_cards": seats[seat]["cards"], "net_chips": net, "net_bb": round(net / big, 4), "unit": parsed["unit"], "currency": parsed["currency"],
            "pot": parsed["expected"]["total"], "rake": parsed["expected"]["rake"], "table": parsed["table"], "origin": parsed["origin"], "tournament": parsed["tournament"],
            "anonymised": False, "format": "gg", "checked": parsed["checked"], "import_tags": gg["tags"]}
    digest = played_module.digest_of(normal, {**meta, "session": None, "n": None})
    return {"record": normal, "meta": meta, "hero": hero, "digest": digest, "outcome": outcome, "went": bool(gg["went"] and hero in gg["live"]), "seat": seat, "mapping": {},
            "line_from": parsed["line_from"], "line_to": parsed["line_to"], "label": parsed["label"], "status": "abandoned" if gg["partial"] else "complete",
            "site_hand": (SITE, gg["tags"]["site_hand_id"]), "unbalanced_reason": gg["unbalanced_reason"]}
