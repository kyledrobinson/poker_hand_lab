"""Saved mixes for the Play tab's mixed table (docs/MIX_BUILDER_SPEC.md): a named custom mix kept in `played.db` (table `mixes`, migration 17),
the games of the Design tab as slots of a mix, and one mix as a small JSON file to send to someone.

A mix is a definition {rule, n, scope, big_fraction, games}. `games` lists the slots in order: {"game": <game key or "concept:<library id>">}
with an optional `hands` (1 to 100) or `orbits` (1 to 10) of its own and, for a designed game, the `name` it had when it was added. The same
rules `rotation.py` applies to a custom mix check it on the way in and on the way out; a stored mix that names a game that is gone is
reported, never an error of the table.

A designed game may be a slot only if the engine can play it (the test "Play this game" uses), a mix can place its stakes (its bet sizes follow the
mix's base stake the way a shipped game's do: a fixed-limit game must have the usual small bet and big bet), and the built-in bots can play it
(a short test table is dealt). Nothing here claims any game is solved or balanced.
"""
import json
import re
import secrets
import sqlite3
from fractions import Fraction

from . import concepts, families, rotation
from .rotation import CONCEPT_PREFIX, GameMissing, RotationError
from .variants import VARIANTS

NAME_MAX = 40
MAX_MIXES = 40
IMPORT_MAX = 20000                     # characters of an imported mix file (a full mix of 24 games is well under 2,000)
EXPORT_FORMAT = "poker-lab-mix"
EXPORT_VERSION = 1
MIX_ID = re.compile(r"[0-9a-f]{8}")
CONCEPT_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,90}")
DEFINITION_KEYS = ("rule", "n", "scope", "big_fraction", "games")
RENAMED_NOTE = "A hand keeps the name its mix had when it was dealt: renaming a saved mix does not change hands already played."


class MixError(ValueError):
    """A mix request that cannot be done; the web layer reports the text."""


def clean_name(name):
    if type(name) is not str or not name.isprintable():
        raise MixError(f"Give the mix a name of 1 to {NAME_MAX} characters")
    name = " ".join(name.split())
    if not 1 <= len(name) <= NAME_MAX:
        raise MixError(f"Give the mix a name of 1 to {NAME_MAX} characters")
    return name


# ---------- designed games ----------
_PROBED = {}                           # rules digest -> None, or why the bots could not play it


def check_concept(concept, probe=True):
    """Raise RotationError (with a sentence) when this designed game cannot be a slot of a mix. `concept` is a normalized concept."""
    name = concept.get("name", "This game")
    no = lambda why: RotationError(f"{name} cannot be used in a mix: {why}")
    try:
        concepts.validate(concept)
    except concepts.ConceptError as exc:
        raise no(f"the engine cannot play it ({exc})") from None
    if concept.get("button") == "winner":
        raise no("it moves the button to the winner, which is a rule of the Design tab; a mix moves the button the usual way")
    if concept.get("clock"):
        raise no("it has its own chess clock, which a mixed table does not run. Take the clock off the concept, or use the table's clock setting")
    if concept.get("betting") not in ("fixed-limit", "pot-limit", "no-limit"):
        raise no("its betting structure is not one a mix can scale (fixed-limit, pot-limit or no-limit)")
    if families.family_of(concept) != "board":
        rules = families.rules_for(concept)
        if rules.small_bet or rules.big_bet:
            raise no("its bet sizes are fixed numbers, so they would not follow the mix's base stake. "
                     "Give it the usual sizes (small bet equal to the big blind, big bet twice the small bet)")
    if probe:
        reason = _probe(concept)
        if reason:
            raise no(f"the bots could not play it ({reason})")


def _probe(concept):
    """Deal two hands of the game at a small table with the built-in bots (hero calls or stands pat). None when it ran, else the reason."""
    from . import ringplay
    digest = concepts.rules_digest(concept)
    if digest in _PROBED:
        return _PROBED[digest]
    text = json.dumps(concept, sort_keys=True)
    try:
        entry = rotation.Entry("concept:probe", concept["betting"], Fraction(1), None, None, ("probe", concept["name"], digest, text))
        rot = rotation.Rotation("probe", "Probe", (entry,))
        sizes = rotation.game_sizes(entry)
        count = 3 if 3 in sizes else sizes[0]
        styles = [None] + ["balanced"] * (count - 1)
        table = ringplay.RotationTable(rot, count, 0, styles, 4, 100, "cash", 40, 1, "You", 2, None, mixed="same")
        for _ in range(2):
            session = table.deal()
            table.advance()
            for _ in range(400):
                if session.terminal:
                    break
                legal = session.legal()
                table.act({"kind": "draw", "discard": []} if legal["kind"] == "draw" else {"kind": "call"})
            else:
                raise RuntimeError("a hand did not finish")
            table.settle()
        reason = None
    except Exception as exc:                     # any failure of the engine or the bots is the finding
        reason = (str(exc) or type(exc).__name__)[:160]
    if len(_PROBED) >= 200:
        _PROBED.pop(next(iter(_PROBED)))
    _PROBED[digest] = reason
    return reason


def concept_resolver(lab, probe=True):
    """`concepts(id)` for `rotation.build`: (id, name, rules digest, concept JSON) of a designed game of this account's library, or
    GameMissing when it is not there, RotationError when it cannot be used in a mix."""
    memo = {}

    def resolve(cid):
        if cid in memo:
            if isinstance(memo[cid], Exception):
                raise memo[cid]
            return memo[cid]
        try:
            library = getattr(lab, "concept_library", None)
            if library is None or type(cid) is not str or not CONCEPT_ID.fullmatch(cid):
                raise GameMissing(str(cid)[:60])
            try:
                record = library.open(cid)
            except (concepts.ConceptError, OSError, ValueError):
                raise GameMissing(cid) from None
            concept = record["concept"]
            check_concept(concept, probe)
            out = (cid, concept["name"], concepts.rules_digest(concept), json.dumps(concept, sort_keys=True))
        except RotationError as exc:
            memo[cid] = exc
            raise
        memo[cid] = out
        return out
    return resolve


# ---------- definitions ----------
def shape(data, shipped_only=True):
    """The definition as it is kept (a dict with exactly the keys of DEFINITION_KEYS, games as slots), from a request, an imported file
    or a stored row. Raises RotationError. With `shipped_only` False a game key this copy does not know is let through (it is
    reported as missing instead): a stored mix is read that way."""
    if type(data) is not dict:
        raise RotationError("A mix is an object with its games, rule and numbers")
    extra = set(data) - set(DEFINITION_KEYS)
    if extra:
        raise RotationError("A mix has a field this copy does not know: " + ", ".join(sorted(map(str, extra))))
    rule = data.get("rule", "hands")
    n = data.get("n", rotation.DEFAULT_HANDS)
    scope = data.get("scope", "hand")
    fraction = data.get("big_fraction", rotation.DEFAULT_BIG_FRACTION)
    if rule not in rotation.CHANGE_RULES:
        raise RotationError("The change rule must be one of: " + ", ".join(rotation.CHANGE_RULES))
    if type(n) is not int or not rotation.HANDS_RANGE[0] <= n <= rotation.HANDS_RANGE[1]:
        raise RotationError(f"The number of hands must be a whole number from {rotation.HANDS_RANGE[0]} to {rotation.HANDS_RANGE[1]}")
    if scope not in rotation.SCOPES:
        raise RotationError("The dealer's choice scope must be hand or orbit")
    if fraction not in rotation.BIG_FRACTIONS:
        raise RotationError("The big-bet fraction must be one of " + ", ".join(rotation.BIG_FRACTIONS))
    games = data.get("games")
    if type(games) is not list or not games:
        raise RotationError("Pick at least one game")
    if len(games) > rotation.MAX_GAMES:
        raise RotationError(f"A mix has at most {rotation.MAX_GAMES} games")
    if rule == "dealer" and len(games) < 2:
        raise RotationError("Dealer's choice needs at least two games to choose from")
    slots, seen = [], set()
    for item in games:
        slot = {"game": item} if type(item) is str else item
        if type(slot) is not dict or type(slot.get("game")) is not str:
            raise RotationError("Unknown game in the mix")
        extra = set(slot) - {"game", "hands", "orbits", "name", "digest"}
        if extra:
            raise RotationError("A game of the mix has a field this copy does not know: " + ", ".join(sorted(map(str, extra))))
        key = slot["game"]
        out = {"game": key}
        for label, value, (low, high) in (("hands", slot.get("hands"), rotation.HANDS_RANGE), ("orbits", slot.get("orbits"), rotation.ORBITS_RANGE)):
            if value is not None:
                if type(value) is not int or not low <= value <= high:
                    raise RotationError(f"The number of {label} of a game must be a whole number from {low} to {high}")
                out[label] = value
        if key.startswith(CONCEPT_PREFIX):
            if not CONCEPT_ID.fullmatch(key[len(CONCEPT_PREFIX):]):
                raise RotationError("Unknown game in the mix")
            name = slot.get("name", "")
            if type(name) is not str or len(name) > 60:
                raise RotationError("The name of a designed game must be text of at most 60 characters")
            if name:
                out["name"] = name
        elif shipped_only and (key not in VARIANTS or VARIANTS[key].research):
            raise RotationError("Unknown game in the mix")
        if key in seen:
            raise RotationError("Each game can be in the mix once")
        seen.add(key)
        slots.append(out)
    return {"rule": rule, "n": n, "scope": scope, "big_fraction": fraction, "games": slots}


def build_rotation(definition, resolver, count=None, ident=None, name=None):
    """The Rotation of a (shaped) definition: the same custom-mix rules as a table started from the page. Raises RotationError."""
    return rotation.build("custom", definition["games"], definition["rule"], definition["n"], definition["scope"], definition["big_fraction"],
                          count, resolver, ident, name)


def normalized(definition, resolver):
    """Validate a definition from the page or a file against this account's library and give it back in the form it is kept in (a designed
    game carries its name). Raises RotationError."""
    definition = shape(definition)
    rot = build_rotation(definition, resolver)
    games = []
    for slot, entry in zip(definition["games"], rot.entries):
        out = dict(slot)
        out.pop("digest", None)
        if entry.concept is not None:
            out["name"] = entry.concept[1]
        games.append(out)
    return {**definition, "games": games}


def inspect(stored, resolver):
    """A stored definition (JSON text) read back with the same checks: {definition, ok, problem, missing}. A game that is gone, or a
    designed game that no longer qualifies, makes the mix unusable and says which; the rest of the table never sees it."""
    try:
        definition = shape(json.loads(stored), shipped_only=False)
    except (ValueError, RotationError) as exc:
        return {"definition": None, "ok": False, "problem": "This mix is damaged and cannot be read: " + str(exc), "missing": []}
    missing, reasons = [], []
    for slot in definition["games"]:
        key = slot["game"]
        if key.startswith(CONCEPT_PREFIX):
            try:
                resolver(key[len(CONCEPT_PREFIX):])
            except RotationError as exc:
                missing.append(slot.get("name") or key[len(CONCEPT_PREFIX):])
                if not isinstance(exc, GameMissing):
                    reasons.append(str(exc))
        elif key not in VARIANTS or VARIANTS[key].research:
            missing.append(key)
    if missing:
        problem = "This mix uses a game that is no longer available: " + ", ".join(missing)
        return {"definition": definition, "ok": False, "problem": problem + (". " + " ".join(reasons) if reasons else ""), "missing": missing}
    try:
        build_rotation(definition, resolver)
    except RotationError as exc:
        return {"definition": definition, "ok": False, "problem": str(exc), "missing": []}
    return {"definition": definition, "ok": True, "problem": None, "missing": []}


def _game_names(definition):
    if definition is None:
        return []
    return [{"game": s["game"], "name": s.get("name") or (VARIANTS[s["game"]].name if s["game"] in VARIANTS else s["game"][len(CONCEPT_PREFIX):]
                                                         if s["game"].startswith(CONCEPT_PREFIX) else s["game"]),
             "hands": s.get("hands"), "orbits": s.get("orbits")} for s in definition["games"]]


def _summary(definition):
    if definition is None:
        return ""
    n = len(definition["games"])
    rule = {"hands": f"every {definition['n']} hands unless a game has its own number", "orbit": "every orbit of the button unless a game has its own number",
            "dealer": "dealer's choice"}[definition["rule"]]
    return f"{n} game{'s' if n != 1 else ''}, {rule}"


# ---------- the store ----------
def _item(row, resolver):
    info = inspect(row["definition_json"], resolver)
    d = info["definition"]
    return {"id": row["id"], "name": row["name"], "created": row["created"], "updated": row["updated"], "ok": info["ok"], "problem": info["problem"],
            "missing": info["missing"], "rule": d and d["rule"], "n": d and d["n"], "scope": d and d["scope"], "big_fraction": d and d["big_fraction"],
            "games": _game_names(d), "summary": _summary(d), "definition": d}


def _mix_id(value):
    if type(value) is not str or not MIX_ID.fullmatch(value):
        raise MixError("Unknown mix")
    return value


def _rows(conn):
    return conn.execute("SELECT id, name, definition_json, created, updated FROM mixes ORDER BY name COLLATE NOCASE").fetchall()


def _row(conn, mix_id):
    row = conn.execute("SELECT id, name, definition_json, created, updated FROM mixes WHERE id = ?", (_mix_id(mix_id),)).fetchone()
    if row is None:
        raise MixError("Unknown mix")
    return row


def _by_name(conn, name):
    return conn.execute("SELECT id, name FROM mixes WHERE name = ? COLLATE NOCASE", (name,)).fetchone()


def _write(history, work):
    """Run `work(conn)` in one immediate transaction of the played database."""
    with history.lock:
        conn = history.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                out = work(conn)
                conn.execute("COMMIT")
                return out
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()


def _read(history, work):
    conn = history.connect()
    try:
        return work(conn)
    finally:
        conn.close()


def _count(conn):
    return conn.execute("SELECT COUNT(*) FROM mixes").fetchone()[0]


def _store(history, name, definition, replace):
    """Create a mix, or (same name, `replace`) change the one with that name. Returns the answer of the save route."""
    stamp = history._stamp()
    text = json.dumps(definition, sort_keys=True, separators=(",", ":"))

    def work(conn):
        old = _by_name(conn, name)
        if old is not None and not replace:
            return {"saved": False, "exists": True, "id": old["id"], "name": old["name"],
                    "message": f"A mix called \"{old['name']}\" already exists. Replace it with this one?"}
        if old is not None:
            conn.execute("UPDATE mixes SET name = ?, definition_json = ?, updated = ? WHERE id = ?", (name, text, stamp, old["id"]))
            return {"saved": True, "replaced": True, "id": old["id"], "name": name}
        if _count(conn) >= MAX_MIXES:
            raise MixError(f"You can keep at most {MAX_MIXES} saved mixes. Delete one first.")
        for _ in range(20):
            mix_id = secrets.token_hex(4)
            if not conn.execute("SELECT 1 FROM mixes WHERE id = ?", (mix_id,)).fetchone():
                break
        conn.execute("INSERT INTO mixes (id, name, definition_json, created, updated) VALUES (?,?,?,?,?)", (mix_id, name, text, stamp, stamp))
        return {"saved": True, "replaced": False, "id": mix_id, "name": name}
    try:
        return _write(history, work)
    except sqlite3.IntegrityError:
        raise MixError("A mix with that name already exists") from None


def saved_rotation(lab, mix_id, count=None):
    """The Rotation of a saved mix for a table: played under the mix's id and name. Raises RotationError with the sentence that says why not."""
    row = _read(lab.history, lambda conn: _row(conn, mix_id))
    resolver = concept_resolver(lab)
    info = inspect(row["definition_json"], resolver)
    if not info["ok"]:
        raise RotationError(info["problem"])
    return build_rotation(info["definition"], resolver, count, "mix-" + row["id"], row["name"])


def stored_all(lab):
    """Every saved mix of this account, in name order, as (row, `inspect` answer): what the tournament lobby lists."""
    if getattr(lab, "history", None) is None:
        return []
    resolver = concept_resolver(lab, probe=False)
    return _read(lab.history, lambda conn: [(r, inspect(r["definition_json"], resolver)) for r in _rows(conn)])


def stored_one(lab, mix_id):
    """One saved mix of this account as (row, `inspect` answer). Raises MixError("Unknown mix") when it is not there."""
    if getattr(lab, "history", None) is None:
        raise MixError("Unknown mix")
    resolver = concept_resolver(lab, probe=False)
    row = _read(lab.history, lambda conn: _row(conn, mix_id))
    return row, inspect(row["definition_json"], resolver)


def export_text(name, definition):
    return json.dumps({"format": EXPORT_FORMAT, "version": EXPORT_VERSION, "name": name, "definition": definition}, indent=2, sort_keys=True)


def parse_import(file):
    """(name, definition) of an imported mix file, or MixError. The file is data only: its fields are checked one by one."""
    if type(file) is not dict:
        raise MixError("That is not a mix file")
    try:
        size = len(json.dumps(file))
    except (TypeError, ValueError):
        raise MixError("That is not a mix file") from None
    if size > IMPORT_MAX:
        raise MixError("That file is too large to be a mix")
    if file.get("format") != EXPORT_FORMAT:
        raise MixError("That is not a mix file from this site")
    if file.get("version") != EXPORT_VERSION:
        raise MixError(f"This copy reads mix files of version {EXPORT_VERSION}")
    extra = set(file) - {"format", "version", "name", "definition"}
    if extra:
        raise MixError("The mix file has a field this copy does not know: " + ", ".join(sorted(map(str, extra))))
    name = clean_name(file.get("name"))
    try:
        definition = shape(file.get("definition"))
    except RotationError as exc:
        raise MixError(str(exc)) from None
    return name, definition


# ---------- routes ----------
def route(lab, name, data):
    """/api/mixes/<name>: list, open, save, rename, duplicate, delete, export, import, games, check."""
    history = lab.history
    if type(data) is not dict:
        raise MixError("The request must be an object")
    if name == "list":
        resolver = concept_resolver(lab, probe=False)
        items = _read(history, lambda conn: [_item(r, resolver) for r in _rows(conn)])
        for item in items:
            item.pop("definition")
        return {"mixes": items, "max": MAX_MIXES, "name_max": NAME_MAX, "note": RENAMED_NOTE}
    if name == "open":
        resolver = concept_resolver(lab)
        return _read(history, lambda conn: _item(_row(conn, data.get("id")), resolver))
    if name == "games":
        return games(lab)
    if name == "check":
        return check(lab, data.get("id"))
    if name == "save":
        mix_name = clean_name(data.get("name"))
        if data.get("replace") not in (None, True, False):
            raise MixError("replace must be true or false")
        try:
            definition = normalized(data.get("definition"), concept_resolver(lab))
        except RotationError as exc:
            raise MixError(str(exc)) from None
        return _store(history, mix_name, definition, data.get("replace") is True)
    if name == "rename":
        new = clean_name(data.get("name"))

        def work(conn):
            row = _row(conn, data.get("id"))
            other = _by_name(conn, new)
            if other is not None and other["id"] != row["id"]:
                raise MixError(f"A mix called \"{other['name']}\" already exists")
            conn.execute("UPDATE mixes SET name = ?, updated = ? WHERE id = ?", (new, history._stamp(), row["id"]))
            return {"id": row["id"], "name": new, "was": row["name"], "note": RENAMED_NOTE}
        try:
            return _write(history, work)
        except sqlite3.IntegrityError:
            raise MixError("A mix with that name already exists") from None
    if name == "duplicate":
        def work(conn):
            row = _row(conn, data.get("id"))
            if _count(conn) >= MAX_MIXES:
                raise MixError(f"You can keep at most {MAX_MIXES} saved mixes. Delete one first.")
            wanted = clean_name(data["name"]) if data.get("name") is not None else f"Copy of {row['name']}"[:NAME_MAX].rstrip()
            candidate, n = wanted, 1
            while _by_name(conn, candidate) is not None:
                n += 1
                tail = f" {n}"
                candidate = wanted[:NAME_MAX - len(tail)].rstrip() + tail
            stamp = history._stamp()
            mix_id = secrets.token_hex(4)
            while conn.execute("SELECT 1 FROM mixes WHERE id = ?", (mix_id,)).fetchone():
                mix_id = secrets.token_hex(4)
            conn.execute("INSERT INTO mixes (id, name, definition_json, created, updated) VALUES (?,?,?,?,?)",
                         (mix_id, candidate, row["definition_json"], stamp, stamp))
            return {"saved": True, "id": mix_id, "name": candidate, "from": row["id"]}
        return _write(history, work)
    if name == "delete":
        if data.get("confirm") is not True:
            raise MixError("Deleting a mix needs confirm: true")

        def work(conn):
            row = _row(conn, data.get("id"))
            conn.execute("DELETE FROM mixes WHERE id = ?", (row["id"],))
            return {"deleted": True, "id": row["id"], "name": row["name"]}
        return _write(history, work)
    if name == "export":
        row = _read(history, lambda conn: _row(conn, data.get("id")))
        info = inspect(row["definition_json"], concept_resolver(lab, probe=False))
        if info["definition"] is None:
            raise MixError(info["problem"])
        slug = re.sub(r"[^a-z0-9]+", "-", row["name"].lower()).strip("-")[:30] or "mix"
        return {"filename": f"{slug}.mix.json", "name": row["name"], "text": export_text(row["name"], info["definition"]), "ok": info["ok"],
                "problem": info["problem"]}
    if name == "import":
        mix_name, definition = parse_import(data.get("file"))
        if data.get("name") is not None:
            mix_name = clean_name(data["name"])
        out = _store(history, mix_name, definition, data.get("replace") is True)
        if out.get("saved"):
            info = inspect(json.dumps(definition), concept_resolver(lab, probe=False))
            out.update(ok=info["ok"], problem=info["problem"])
        return out
    raise MixError("Unknown operation")


def games(lab):
    """The designed games of this account's library for the builder's "My games": each with whether it can be a slot (the quick checks;
    the bots are tried when one is added, see `check`) and why not."""
    library = getattr(lab, "concept_library", None)
    out = []
    for item in (library.list() if library is not None else []):
        try:
            record = library.open(item["id"])
            check_concept(record["concept"], probe=False)
            ok, reason = True, None
            entry_sizes = list(rotation.game_sizes(rotation.Entry(
                CONCEPT_PREFIX + item["id"], record["concept"]["betting"], Fraction(1), None, None,
                (item["id"], record["concept"]["name"], "", json.dumps(record["concept"], sort_keys=True)))))
        except RotationError as exc:
            ok, reason, entry_sizes = False, str(exc), []
        except (concepts.ConceptError, OSError, ValueError, KeyError):
            ok, reason, entry_sizes = False, "This game could not be read from the library.", []
        out.append({"key": CONCEPT_PREFIX + item["id"], "id": item["id"], "name": item["name"], "shape": item["shape"], "ok": ok, "reason": reason,
                    "sizes": entry_sizes})
    return {"games": out}


def check(lab, concept_id):
    """Is this designed game usable in a mix, with the bots tried? {ok, key, id, name, reason, sizes}."""
    resolver = concept_resolver(lab)
    key = CONCEPT_PREFIX + str(concept_id)
    try:
        cid, name, digest, text = resolver(concept_id)
    except RotationError as exc:
        return {"ok": False, "key": key, "id": concept_id, "name": None, "reason": str(exc) if not isinstance(exc, GameMissing)
                else "That game is not in your library any more.", "sizes": []}
    entry = rotation.Entry(key, json.loads(text)["betting"], Fraction(1), None, None, (cid, name, digest, text))
    return {"ok": True, "key": key, "id": cid, "name": name, "reason": None, "sizes": list(rotation.game_sizes(entry))}
