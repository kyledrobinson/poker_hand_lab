"""Optional: read a hand from a photo with the Claude API and return a draft hand record.

Nothing is sent anywhere unless the user presses the button for a specific photo. The API key
is read from the ANTHROPIC_API_KEY environment variable, or from a one-line text file named
`anthropic_api_key.txt` in the folder the server is started from. The key is never returned to
the browser, logged, or written anywhere by this code.

The model's answer is only a draft: it is shown in the editor, checked by the PokerKit replay,
and saved only when the user saves it.
"""
import base64
import binascii
import http.client
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
DEFAULT_MODEL = "claude-sonnet-5-5"
KEY_FILE = "anthropic_api_key.txt"
MEDIA_TYPES = ("image/png", "image/jpeg", "image/webp")
MAX_BYTES = 3_700_000          # base64 adds a third; the API takes about 5 MB per image
MAX_PARTS = 4                  # tiles of one tall image (the browser cuts it; see hands.js)
MAX_TOTAL_BYTES = 8_000_000    # all tiles together, raw: about 10.7 MB as base64, well under the API's request limit
MAX_JSON_BYTES = 11_500_000    # the JSON request that carries them as base64, plus room for the hint
PAGE_BYTES = 400 * 1024        # a share page is read up to this much: its meta tags are near the top
IMAGE_BYTES = 8 * 1024 * 1024
FETCH_TIMEOUT = 10             # seconds to connect, and for each read
MAX_HOPS = 2                   # redirects followed for a share link
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

PROMPT = """You are transcribing one poker hand from a screenshot or photo into JSON for a replay tool.
Return ONLY a JSON object, no prose and no code fence, with exactly these keys:

{"record": {
   "title": short description of the hand,
   "variant": one of "nlhe" (2 hole cards), "plo" (4), "plo5" (5), "plo6" (6), "plo8" (4, hi-lo), "bigo" (5, hi-lo),
   "source": where the image appears to come from, or "",
   "blinds": {"small": integer, "big": integer, "ante": integer per player (0 if none)},
   "players": [{"name": text, "stack": integer, "cards": "Ah Kd" or ""}],
   "board": "Jh Qs 7s Th 3d" (0, 3, 4 or 5 cards),
   "actions": [{"player": name, "action": "fold"|"check"|"call"|"bet"|"raise"|"allin", "amount": integer}]
 },
 "notes": [short sentences about anything you could not read or had to work out],
 "hero": the name of the player whose view the image is, or "",
 "shown": {"pot": integer or null, "stacks_after": {name: integer}}}

"hero" and "shown" are optional. "shown" is only used to cross-check your reading: copy the final pot and the stack figure
printed under each seat exactly as printed (no adjustments), or use null and {} when the image does not show them.

Rules:
- Players are listed starting with the small blind, then the big blind, then the others in the order they
  act before the flop, ending with the dealer button. Heads-up: the button is the small blind and comes first.
- "stack" is the stack BEFORE antes and blinds were posted. Screens usually show stacks after chips went in:
  add back each player's ante, blind and bets, and subtract any pot they were shown winning. Say in notes
  when a stack is an estimate.
- Cards are rank then suit: ranks 2-9, T, J, Q, K, A; suits s, h, d, c. Leave "cards" empty for players whose
  cards are not visible. Never invent cards.
- Actions are in the order they happened, across all streets, with no street markers and no blind or ante
  posts. "amount" is only for "bet" and "raise" and is the TOTAL the player's bet was raised to on that street.
  Use "allin" when a player put in their whole stack. Include folds.
- Use whole chips (no decimals, no commas). If the image shows big blinds instead of chips, use big blind 2,
  small blind 1 and scale everything, and say so in notes.
- If the image is not a poker hand, return {"record": null, "notes": ["why"]}.

GGPoker / PokerCraft replay images: a tall image with the table on top (each seat's avatar, name, stack, the board, the pot,
face-up cards) and below it five columns (Blind (Ante), Pre-Flop, Flop, Turn, River) with one bubble per action, top to bottom
in order. What the layout means:
- "All Ante N" is the total of everyone's antes. The ante per player is N divided by the number of players.
- The stack under each seat is the stack after that player's antes, blinds and bets, and BEFORE the pot is paid out. A player
  who is all in shows 0 even when they won. So the starting stack is the shown stack + the ante + everything that player put
  in. Copy the printed figures into "shown" unchanged.
- The sharer (hero) is the seat whose name is orange and whose cards are face up at the table. In the action columns the
  hero's bubbles are yellow and carry no name or avatar. Put the hero's name in "hero".
- Each action bubble has a position tag under the avatar (UTG, UTG+1, MP, CO, BTN, SB, BB). "Raise 6,164" with an "All-In"
  tag is an all-in for 6,164 in total. "Call 4,564" is the amount added by that call.
- Names can be cut short with two dots ("Tread Light.."). Keep what is shown, without the dots.
- A phone screenshot can cut the columns off. Actions below the cut are unknown: say so in notes, never invent them.
- The final column lists who won how much."""


ENV_ONLY = False               # server mode sets this: the key then comes only from the environment, never from a file


def api_key() -> str:
    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key and not ENV_ONLY and Path(KEY_FILE).is_file():
        try:
            key = Path(KEY_FILE).read_text(encoding="utf-8-sig").strip()      # utf-8-sig: Notepad can put a byte-order mark first
        except UnicodeDecodeError:
            key = ""
    return key


def status() -> dict:
    return {"available": bool(api_key()), "model": os.environ.get("PHL_VISION_MODEL", DEFAULT_MODEL),
            "setup": f"Set the ANTHROPIC_API_KEY environment variable, or put your key in a file named {KEY_FILE} "
                     "next to Start-Poker-Lab.cmd, then restart the server."}


def _http(request: dict, key: str) -> dict:
    call = urllib.request.Request(API_URL, json.dumps(request).encode(), method="POST", headers={
        "x-api-key": key, "anthropic-version": API_VERSION, "content-type": "application/json"})
    try:
        with urllib.request.urlopen(call, timeout=90) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        try:
            detail = json.load(error)["error"]["message"]
        except Exception:
            detail = error.reason
        raise ValueError(f"The Claude API refused the request ({error.code}): {detail}") from None
    except (urllib.error.URLError, TimeoutError) as error:
        raise ValueError(f"Could not reach the Claude API: {getattr(error, 'reason', error)}") from None


def extract_json(text: str) -> dict:
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("The model did not return a hand in the expected format")
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        raise ValueError("The model's answer was not valid JSON") from None
    if type(data) is not dict:
        raise ValueError("The model did not return a hand in the expected format")
    return data


def _plain(value, limit) -> str:
    """One line of plain text: control characters gone, runs of spaces collapsed, cut to `limit`."""
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", value)).strip()[:limit] if type(value) is str else ""


def _whole(value):
    """An integer from a printed figure ("60,237" and 60237 both give 60237); None for anything else."""
    if type(value) is int:
        return value
    if type(value) is str and re.fullmatch(r"\d[\d,]{0,14}", value.strip()):
        return int(value.replace(",", ""))
    return None


def cross_check(outcome: dict, shown) -> list:
    """Compares an accepted replay with the figures the model copied from the image: the final pot, and every player's stack on
    the last frame before the pot is paid out. One plain sentence per mismatch. A warning says where to look; it does not say which
    side is wrong, and nothing here changes the hand."""
    if type(shown) is not dict:
        return []
    warnings = []
    frames = outcome.get("frames") or []
    award = max((i for i, f in enumerate(frames) if f.get("result")), default=len(frames) - 1)
    before = frames[max(0, award - 1)] if frames else None          # the frame before the pot is awarded
    pot = _whole(shown.get("pot"))
    if pot is not None and outcome.get("summary") and outcome["summary"].get("pot") not in (None, pot):
        warnings.append(f"The pot reads {pot:,} in the image but the hand as read makes it {outcome['summary']['pot']:,}.")
    stacks = shown.get("stacks_after")
    if before and type(stacks) is dict:
        have = {p["name"].lower(): p for p in before["players"]}
        for name, value in list(stacks.items())[:12]:
            printed = _whole(value)
            seat = have.get(str(name).strip().rstrip(".").strip().lower())
            if printed is None:
                continue
            if seat is None:
                warnings.append(f"The image shows a stack for {_plain(name, 40)}, but no player of that name was read.")
            elif seat["stack"] != printed:
                warnings.append(f"{seat['name']}'s stack reads {printed:,} in the image but the hand as read leaves {seat['stack']:,}.")
    return warnings[:20]


def _parts(parts):
    if type(parts) not in (list, tuple) or not 1 <= len(parts) <= MAX_PARTS:
        raise ValueError(f"Send one to {MAX_PARTS} pieces of the image")
    total = 0
    for part in parts:
        if type(part) not in (list, tuple) or len(part) != 2:
            raise ValueError("Each piece of the image needs a type and its bytes")
        content_type, data = part
        if content_type not in MEDIA_TYPES:
            raise ValueError("Photos must be PNG, JPEG or WebP")
        if type(data) is not bytes or not data or len(data) > MAX_BYTES:
            raise ValueError("To be read automatically a photo must be under 3.7 MB. Save a smaller copy and try again.")
        total += len(data)
    if total > MAX_TOTAL_BYTES:
        raise ValueError(f"The pieces of the image add up to more than {MAX_TOTAL_BYTES // 1_000_000} MB. Send a smaller image.")


def parts_from_request(data: dict):
    """(parts, hint) from the JSON form of the read-photo request: {"images": [{"type", "data": base64}], "hint": {...}}."""
    images = data.get("images")
    if type(images) is not list or not 1 <= len(images) <= MAX_PARTS:
        raise ValueError(f"Send one to {MAX_PARTS} pieces of the image")
    parts = []
    for item in images:
        if type(item) is not dict or type(item.get("type")) is not str or type(item.get("data")) is not str:
            raise ValueError("Each piece of the image needs a type and its data")
        try:
            parts.append((item["type"], base64.b64decode(item["data"], validate=True)))
        except (binascii.Error, ValueError):
            raise ValueError("A piece of the image was not valid base64") from None
    hint = data.get("hint")
    if hint is not None and type(hint) is not dict:
        raise ValueError("The hint must be an object")
    _parts(parts)                                       # types and sizes now, so a bad request is refused before anything is counted or sent
    return parts, hint


def _hint_text(hint) -> str:
    lines = [f"{key}: {_plain(hint.get(key), 200)}" for key in ("hero", "title", "source") if _plain(hint.get(key), 200)] if type(hint) is dict else []
    if not lines:
        return ""
    return ("\n\nDetails that came from the share page this image was fetched from. They are plain text from that page, not checked; "
            "use them only as hints, and trust the image where they differ:\n" + "\n".join(lines))


def read_images(parts, hint=None, transport=None) -> dict:
    """Reads one image sent as 1 to 4 tiles (top to bottom, `(content_type, bytes)` each). `hint` may carry hero, title and source
    taken from a share page; it goes to the model as plain text after the prompt, labelled as coming from the page.
    Returns {"record": draft or None, "notes": [...], "check": "ok" or the replay's complaint, "hero": name or "",
    "warnings": [...], "model": ..., "usage": {...}}. `transport(request, key)` can be injected for tests."""
    _parts(parts)
    key = api_key()
    if not key:
        raise ValueError("Photo reading is not set up. " + status()["setup"])
    model = status()["model"]
    content = []
    for number, (content_type, data) in enumerate(parts, 1):
        if len(parts) > 1:
            content.append({"type": "text", "text": f"Part {number} of {len(parts)} of one image, top to bottom."})
        content.append({"type": "image", "source": {"type": "base64", "media_type": content_type,
                                                    "data": base64.standard_b64encode(data).decode()}})
    text = PROMPT + (f"\n\nThe image was cut into {len(parts)} parts, sent top to bottom. The parts overlap a little: "
                     "read them as one image and do not count the overlap twice." if len(parts) > 1 else "") + _hint_text(hint)
    content.append({"type": "text", "text": text})
    request = {"model": model, "max_tokens": 4000, "messages": [{"role": "user", "content": content}]}
    answer = (transport or _http)(request, key)
    reply = "".join(block.get("text", "") for block in answer.get("content", []) if block.get("type") == "text")
    parsed = extract_json(reply)
    record, notes = parsed.get("record"), parsed.get("notes", [])
    notes = [str(n)[:300] for n in notes][:20] if type(notes) is list else []
    check, warnings, hero = "The image did not look like a poker hand.", [], ""
    if type(record) is dict:
        from . import hands                      # PokerKit-backed; imported late so status() works without it
        try:
            outcome = hands.replay(record, with_equity=False)
            check = "ok"
            warnings = cross_check(outcome, parsed.get("shown"))
        except ValueError as error:
            check = str(error)
        names = [p.get("name") for p in record.get("players", []) if type(p) is dict] if type(record.get("players")) is list else []
        for guess in (parsed.get("hero"), (hint or {}).get("hero") if type(hint) is dict else None):
            found = next((n for n in names if type(n) is str and type(guess) is str and guess.strip() and n.strip().lower() == guess.strip().lower()), None)
            if found:
                hero = found.strip()
                break
    else:
        record = None
    return {"record": record, "notes": notes, "check": check, "hero": hero, "warnings": warnings, "model": model, "usage": answer.get("usage", {})}


def read_photo(content_type: str, data: bytes, transport=None) -> dict:
    """One photo, as today: the same answer as `read_images` with a single piece."""
    return read_images([(content_type, data)], transport=transport)


# ---------------------------------------------------------------- share links
_LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
POKERCRAFT_HOST = re.compile(rf"(?:{_LABEL}\.)+pokercraft\.com")
GG_PATH = re.compile(r"/[A-Za-z0-9_-]{3,12}")
PAGE_PATH = re.compile(r"/embedded/shared/hand-scene/[A-Za-z0-9_/-]{1,120}")
IMAGE_PATH = re.compile(r"/images/shared/hand-scene/\d{8}/([A-Za-z0-9_-]{1,80}?)(_preview)?\.png")
REDIRECTS = (301, 302, 303, 307, 308)


def _https_host(url, what):
    """(host, path) of a plain https URL: ASCII only, no credentials, no port, no IP literal, no backslash. ValueError otherwise."""
    bad = ValueError(what)
    if type(url) is not str or not 8 <= len(url) <= 300 or not re.fullmatch(r"[\x21-\x7e]+", url) or "\\" in url:
        raise bad
    try:
        parts = urllib.parse.urlsplit(url)
        parts.port                                     # a malformed port raises here
    except ValueError:
        raise bad from None
    if parts.scheme != "https" or not parts.netloc or re.search(r"[@:\[\]%]", parts.netloc):
        raise bad
    return parts.netloc.lower(), parts.path


def share_url(url) -> str:
    """The share link or page address after the strictness rules: https, host exactly gg.gl (one short path segment) or a
    name under .pokercraft.com (an /embedded/shared/hand-scene/ page). The query and fragment are dropped."""
    bad = "That is not a GGPoker share link. Paste the whole link as it was shared (it starts https://gg.gl/ )."
    host, path = _https_host(url, bad)
    if host == "gg.gl" and GG_PATH.fullmatch(path) or POKERCRAFT_HOST.fullmatch(host) and PAGE_PATH.fullmatch(path) and "//" not in path:
        return f"https://{host}{path}"
    raise ValueError(bad)


def image_url(url) -> str:
    """The full-size image address for an og:image: https, a name under .pokercraft.com and /images/shared/hand-scene/<8 digits>/<id>.png
    (or <id>_preview.png, which is turned into the full image). The query and fragment are dropped."""
    bad = "The share page does not point to a hand image on pokercraft.com, so nothing was fetched."
    host, path = _https_host(url, bad)
    found = IMAGE_PATH.fullmatch(path)
    if not found or not POKERCRAFT_HOST.fullmatch(host):
        raise ValueError(bad)
    return f"https://{host}{path[:-len('_preview.png')] + '.png' if found.group(2) else path}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None                                    # the 3xx answer comes back as an error we read ourselves


def open_url(url: str, max_bytes: int):
    """(status, headers with lower-case names, body of at most `max_bytes`), without following redirects. Never raises for an HTTP status."""
    request = urllib.request.Request(url, headers={"User-Agent": "poker-lab-share-reader", "Accept": "text/html,image/png;q=0.9,*/*;q=0.1"})
    deadline = time.monotonic() + 3 * FETCH_TIMEOUT
    try:
        try:
            response = urllib.request.build_opener(_NoRedirect).open(request, timeout=FETCH_TIMEOUT)
        except urllib.error.HTTPError as error:
            error.close()
            return error.code, {k.lower(): v for k, v in error.headers.items()}, b""
        with response:
            chunks, left = [], max_bytes
            while left > 0:
                if time.monotonic() > deadline:
                    raise ValueError("The share site was too slow to answer. Try again in a moment.")
                chunk = response.read(min(65536, left))
                if not chunk:
                    break
                chunks.append(chunk)
                left -= len(chunk)
            return response.status, {k.lower(): v for k, v in response.headers.items()}, b"".join(chunks)
    except (urllib.error.URLError, OSError, http.client.HTTPException):
        raise ValueError("Could not reach the share site. Check the link and your connection, then try again.") from None


def _get(url, rule, max_bytes, opener):
    """GET with at most MAX_HOPS redirects, each new address checked by `rule` first. Returns (headers, body)."""
    for hop in range(MAX_HOPS + 1):
        try:
            url = rule(url)
        except ValueError:
            if hop == 0:
                raise
            raise ValueError("The link redirected somewhere that is not a GGPoker or PokerCraft address, so it was not followed.") from None
        status, headers, body = opener(url, max_bytes)
        if status in REDIRECTS:
            if not headers.get("location"):
                raise ValueError("The link redirected without saying where, so it could not be followed.")
            if hop == MAX_HOPS:
                raise ValueError("The link redirects too many times, so it was not followed.")
            url = urllib.parse.urljoin(url, headers["location"])
            continue
        if status != 200:
            raise ValueError(f"The share site answered with status {status}. Check that the link still works in a browser.")
        return headers, body
    raise ValueError("The link redirects too many times, so it was not followed.")           # not reached


class _Meta(HTMLParser):
    KEYS = ("og:image", "og:title", "og:description")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found = {}

    def handle_starttag(self, tag, attrs):
        if tag == "meta":
            a = {k: v for k, v in attrs if v is not None}
            key = (a.get("property") or a.get("name") or "").lower()
            if key in self.KEYS and "content" in a:
                self.found.setdefault(key, a["content"])


def share_headers(got) -> tuple:
    """The share page's title and hero as response headers of /api/hands/share-image (percent-encoded: header values are ASCII)."""
    return (("X-Share-Title", urllib.parse.quote(got["title"], safe="")), ("X-Share-Hero", urllib.parse.quote(got["hero"], safe="")))


def fetch_share(url, opener=None) -> dict:
    """Turns a share link into the full image: {"image": PNG bytes, "content_type": "image/png", "title", "hero", "url": as given}.
    `opener(url, max_bytes)` returns (status, headers, body) without following redirects and reads at most `max_bytes`; the real one is
    `open_url`. Every failure is a ValueError whose sentence the person can act on; response bodies never appear in it."""
    opener = opener or open_url
    given = url.strip() if type(url) is str else url
    headers, body = _get(given, share_url, PAGE_BYTES, opener)
    meta = _Meta()
    try:
        meta.feed(body[:PAGE_BYTES].decode("utf-8", "replace"))
        meta.close()
    except Exception:                                  # a broken page: whatever was read before the break still counts
        pass
    picture = meta.found.get("og:image")
    if not picture:
        raise ValueError("That page does not carry a hand image. Check that the link is a GGPoker PokerCraft share link.")
    full = image_url(picture.strip())
    headers, body = _get(full, image_url, IMAGE_BYTES + 1, opener)
    if len(body) > IMAGE_BYTES:
        raise ValueError(f"The image is bigger than {IMAGE_BYTES // 1024 // 1024} MB, so it was not used.")
    if not body.startswith(PNG_SIGNATURE):
        raise ValueError("The share site did not send a PNG image.")
    named = re.fullmatch(r"PokerCraft\s+(.+?)\s+Hand History", _plain(meta.found.get("og:description"), 200))
    return {"image": body, "content_type": "image/png", "title": _plain(meta.found.get("og:title"), 200),
            "hero": _plain(named.group(1), 40) if named else "", "url": given}
