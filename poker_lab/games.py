"""The Games and rules page: every playable game in one list, its plain-language rules, key facts, and a sample hand.

Three kinds of entry: the shipped games (variants.VARIANTS), concepts submitted from the Design tab, and the ruleset
drafts in poker_lab/drafts. Nothing here is hand-written per game: facts come from the game's own definition, concept
rules come from conceptexport.sections (the same text the concept export prints), and the sample hand is dealt by the
engine and described from the events the replay records."""
import json
from pathlib import Path
from random import Random

from . import concepts, conceptexport, families, hands, ofc, played, practice, ringplay, table_agents, variants

DRAFTS = Path(__file__).resolve().parent / "drafts"
# A draft that stands for a game the Design tab can play: ruleset_id and revision -> the concept preset it loads.
DRAFT_PRESETS = {("winner-takes-the-button", 2): "wtb", ("chess-clock-poker", 1): "clock"}
SAMPLE_SIZE = 4
SAMPLE_STACK_BB = 100


class GamesError(ValueError):
    pass


def _join(items):
    items = list(items)
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _facts_shipped(v):
    out = []
    if v.family == "stud":
        out.append(["Cards", f"{v.hole_cards} cards each, dealt over several streets; some face up, some face down"])
    elif v.family == "draw":
        out.append(["Cards", f"{v.hole_cards} cards each, all private, with {v.draws} draw rounds to change them"])
    elif v.kuhn:
        out.append(["Cards", "One private card each, from a three-card deck (J, Q, K)"])
    elif v.board_cards:
        out.append(["Cards", f"{v.hole_cards} private card{'s' if v.hole_cards != 1 else ''} each"
                    + f" and {v.board_cards} shared board card{'s' if v.board_cards != 1 else ''}"])
    if v.short:
        out.append(["Deck", "36 cards: the twos, threes, fours and fives are removed, so sixes are the lowest cards"])
        out.append(["Antes and blind", "Everyone antes and the button posts a blind; there is no small or big blind"])
        out.append(["Ranking", "PokerKit's Short Deck ranking: a flush beats a full house, a straight beats three of a kind, and A-6-7-8-9 is the lowest straight"])
    if v.door:
        out.append(["Door card", "The first flop card is dealt face up before the first betting round; the other two flop cards follow it"])
    if v.discard_at:
        when = "after the pre-flop betting, before the flop" if v.discard_at == 1 else "after the flop betting, before the turn"
        out.append(["Discard", f"Every player discards one of the three hole cards {when}. Nothing is dealt back: the hand is two cards from then on."])
    if v.use_at_most:
        out.append(["Showdown", f"There is no discard. A hand uses at most {v.use_at_most} of the three hole cards (none, one or two, with the board), never all three."])
    out.append(["Betting", v.structure])
    if len(v.pots) == 1:
        out.append(["Pot", f"One pot, won by: {v.pots[0].lower()}"])
    else:
        out.append(["Pot", "Split in " + str(len(v.pots)) + " halves: " + _join(p.lower() for p in v.pots)])
    return out


def reminder(v):
    """The two-line rules reminder a mixed table shows when the game changes: what the game is, then its betting and pot."""
    facts = dict((a, b) for a, b in _facts_shipped(v))
    return [v.summary, f"{v.structure.capitalize()} betting. {facts['Pot']}."]


def _sizes_text(sizes):
    if not sizes:
        return "Heads-up only (two players)"
    return f"Heads-up, and {sizes[0]} to {sizes[-1]} players at a full table"


def _shipped(v):
    sizes = ringplay.sizes_for(v) if ringplay.playable(v) else []
    facts = _facts_shipped(v)
    facts.append(["Table sizes", _sizes_text(sizes)])
    return {"key": v.key, "kind": "shipped", "name": v.name, "group": v.group, "summary": v.summary, "facts": facts,
            "sizes": sizes, "play": {"tab": "play", "game": v.key}, "reason": None,
            "practise": bool(sizes), "practise_reason": None if sizes else "This game is played heads-up only: Kuhn and Leduc are the solved games, not full-table games.",
            "sample": True}


def _ofc_entry():
    """Open-Face Chinese Pineapple: its own engine and board, not a betting game (ofc.py); the rules text is generated from the engine's tables."""
    return {"key": "ofc", "kind": "ofc", "name": "OFC Pineapple", "group": "Open-Face", "summary": ofc.SUMMARY, "facts": [list(f) for f in ofc.FACTS],
            "sizes": [], "play": {"tab": "play", "game": "ofc"}, "reason": None, "practise": False,
            "practise_reason": "Open-Face is played against the practice bot (heads-up) or two of them (three players), on its own board.", "sample": False}


def _concept_facts(concept):
    """The facts of a designed game, from its fields (a stud or draw game: its dealing, ranking and betting)."""
    if families.family_of(concept) != "board":
        return [["Cards", families.pattern(concept)],
                ["Pot", ("One pot, won by: " + families.ranking_name(concept["family"], concept["ranking"]).lower())
                 if not families.is_split(concept) else "Split in two halves: " + families.ranking_name(concept["family"], concept["ranking"])],
                ["Betting", concept["betting"]],
                ["Table sizes", f"{concept['players']} players (the Design tab plays this game against bots)"]]
    return [["Cards", f"{concept['hole_cards']} private cards each and 5 shared board cards"
             + (", with one draw round" if concept["draw"] else "")],
            ["Betting", concept["betting"]],
            ["Pot", "Split between high and low" if concept["pot"] == "hilo" else "Best high hand takes the pot"],
            ["Table sizes", f"{concept['players']} players (the Design tab plays this game against bots)"]]


def _concept_entry(record):
    concept = record["concept"]
    facts = _concept_facts(concept)
    return {"key": "c-" + record["id"], "kind": "concept", "name": concept["name"], "group": "Your designs",
            "summary": concept.get("pitch") or concepts.shape(concept), "facts": facts, "sizes": [concept["players"]],
            "play": {"tab": "design", "concept_id": record["id"]}, "reason": None,
            "practise": False, "practise_reason": "A designed game is played at its own table in the Design tab, against bots: that is what Play this game does.",
            "sample": True}


def _draft_entry(draft):
    key = f"draft-{draft['ruleset_id']}-r{draft['revision']}"
    preset = DRAFT_PRESETS.get((draft["ruleset_id"], draft["revision"]))
    facts = [["Players", str(draft.get("players", "?"))], ["Button", str(draft.get("button_policy", "?"))],
             ["Open questions", str(len(draft.get("unresolved", [])))]]
    if draft.get("clock"):
        rule = draft["clock"]["rule"]
        facts.append(["Clock", f"{rule['mode'].capitalize()}: {rule['bank_s']} s bank + {rule['increment_s']} s per hand (not yet decided)"])
    entry = {"key": key, "kind": "draft", "name": draft["name"], "group": "Ruleset drafts",
             "summary": f"Revision {draft['revision']} of the {draft['ruleset_id'].replace('-', ' ')} ruleset.",
             "facts": facts, "sizes": [draft["players"]] if draft.get("players") else [], "play": None, "reason": None,
             "practise": False, "practise_reason": None, "sample": False, "digest": None}
    if preset:
        concept = _preset_concept(preset)
        entry["play"] = {"tab": "design", "concept": concept}
        entry["sample"] = True
        entry["practise_reason"] = "A designed game is played at its own table in the Design tab, against bots: that is what Play this game does."
    else:
        entry["reason"] = (f"This draft still has {len(draft.get('unresolved', []))} open questions, so there is nothing to run: "
                           "a ruleset with open questions cannot be played. A later revision of this ruleset, if one has a game "
                           "in the Design tab, can be played from its own entry.")
        entry["practise_reason"] = entry["reason"]
    return entry


def _preset_concept(key):
    preset = next((p for p in concepts.PRESETS if p["key"] == key), None)
    if preset is None:
        raise GamesError("Unknown preset")
    fields = {k: v for k, v in preset.items() if k not in ("key", "label")}
    return concepts.normalize({**concepts.DEFAULT, **fields})


def drafts():
    out = []
    if DRAFTS.is_dir():
        for path in sorted(DRAFTS.glob("*.json")):
            try:
                out.append(json.loads(path.read_text(encoding="utf-8")))
            except ValueError:
                continue
    return out


def listing(lab):
    """Every game with what the page needs: a name, facts, and whether (and how) each button works."""
    entries = [_shipped(v) for v in variants.VARIANTS.values()]
    order = {"Hold'em and Omaha": 0, "Pineapple": 1, "Stud": 2, "Draw": 3, "Research": 4}
    entries.sort(key=lambda e: (order.get(e["group"], 9)))
    entries.append(_ofc_entry())
    library = getattr(lab, "concept_library", None)
    if library is not None:
        for row in library.list():
            try:
                entries.append(_concept_entry(library.open(row["id"])))
            except (ValueError, KeyError, TypeError, OSError):
                continue
    entries.extend(_draft_entry(d) for d in drafts())
    return {"games": entries}


def _blocks(items):
    out = []
    for item in items:
        if isinstance(item, tuple) and item and item[0] == "list":
            out.append({"list": [str(x) for x in item[1]]})
        else:
            out.append({"p": str(item)})
    return out


def _entry(lab, key):
    if type(key) is not str:
        raise GamesError("Pick a game")
    for entry in listing(lab)["games"]:
        if entry["key"] == key:
            return entry
    raise GamesError("That game is not in the list")


def rules(lab, key):
    """The rules of a concept or draft as paragraphs and lists (a shipped game's rules are the page's own, in rules.js)."""
    entry = _entry(lab, key)
    out = {"entry": entry, "sections": []}
    if entry["kind"] == "concept":
        record = lab.concept_library.open(key[2:])
        out["sections"] = [{"heading": h, "blocks": _blocks(items)} for h, items in conceptexport.sections(record["concept"])]
    elif entry["kind"] == "ofc":
        out["sections"] = [{"heading": h, "blocks": _blocks(items)} for h, items in ofc.rules_sections()]
    elif entry["kind"] == "draft":
        draft = next(d for d in drafts() if f"draft-{d['ruleset_id']}-r{d['revision']}" == key)
        if entry["play"]:
            concept = entry["play"]["concept"]
            out["sections"] = [{"heading": h, "blocks": _blocks(items)} for h, items in conceptexport.sections(concept)]
        else:
            out["sections"] = [{"heading": "Open questions", "blocks": [
                {"p": "These are not settled, so this ruleset cannot be run yet:"}, {"list": list(draft.get("unresolved", []))}]}]
    return out


# ---------- the sample hand ----------
def _caption_street(frame, before):
    name = frame["street"]
    if name == before:
        return ""
    return f"{name} betting. "


def captions(frames):
    """One short caption per replay frame, built from the frame itself: the engine's own note, the street, the pot and
    the board. The wording is generic (it names what happened, never what the game 'should' do)."""
    out, street, board = [], None, 0
    for number, frame in enumerate(frames):
        note, pot = frame["note"], frame["pot"]
        lead = _caption_street(frame, street)
        if number == 0:
            text = f"{note} The pot is {pot} so far."
        elif " folds" in note:
            text = f"{lead}{note}. That player gives up the hand and puts in no more chips. The pot stays at {pot}."
        elif " checks" in note:
            text = f"{lead}{note}. There is nothing to call, so the action passes. The pot is {pot}."
        elif " calls" in note:
            text = f"{lead}{note}, matching the bet. The pot is now {pot}."
        elif any(w in note for w in (" bets ", " raises ", " completes ", " brings it in", " goes all in")):
            text = f"{lead}{note}. The others must call, raise or fold. The pot is now {pot}."
        elif " discards " in note:
            text = f"{lead}{note}. Nothing is dealt back, so the hand is two cards from now on. The pot is {pot}."
        elif " draws " in note or "stands pat" in note:
            text = f"{lead}{note}. In a draw round players change cards before the next betting. The pot is {pot}."
        elif " wins" in note or " split" in note or "wins" in note:
            text = f"{note} The hand is over."
        else:
            text = f"{lead}{note} The pot is {pot}."
        if len(frame.get("board") or []) > board:
            board = len(frame["board"])
            text += f" Board: {' '.join(frame['board'])}."
        street = frame["street"]
        out.append(text.replace("  ", " ").replace("..", ".").strip())
    return out


def _play_all(session, agents, rngs):
    while not session.terminal:
        seat = session.to_act
        session.act(seat, agents[seat].act(session, seat, rngs[seat]))


def _sample_record(lab, entry, seed):
    kind = entry["kind"]
    if kind == "shipped":
        v = variants.VARIANTS[entry["key"]]
        if v.research:
            hand = variants.HandSession(v.key, seed)
            agents = [lab.table_agent(v, "rule" if v.kuhn else "random") for _ in range(2)]
            rngs = [Random(seed * 2 + i) for i in range(2)]
            _play_all(hand, agents, rngs)
            return played.record_from_hand_session(hand, 0, "Player 1", "Player 2", f"{v.name}, a sample hand", "Sample hand")
        count = min(SAMPLE_SIZE, max(entry["sizes"]))
        stakes = v.stakes or (0, 1, 2)
        small, big = (stakes[1], stakes[2]) if v.family != "board" or v.short else (1, 2)
        ante = stakes[0] if v.family != "board" or v.short else 0
        table = ringplay.RingTable(v.key, count, 0, [None] + ["balanced"] * (count - 1), small, big, SAMPLE_STACK_BB,
                                   seed=seed, hero="Seat 1", ante=ante)
        session = table.deal()
        _play_all(session, table.agents, table.rngs)
        return session.to_record(f"{v.name}, a sample hand", "Sample hand")
    concept = entry["play"]["concept"] if kind == "draft" else lab.concept_library.open(entry["key"][2:])["concept"]
    session = concepts.new_session(concept, seed)
    agent = table_agents.make_agent("balanced", False, 40)
    rngs = [Random(seed * 16 + i) for i in range(len(session.names))]
    _play_all(session, [agent] * len(session.names), rngs)
    return session.to_record(f"{concept['name']}, a sample hand", "Sample hand")


def sample(lab, key, seed):
    """A hand dealt from `seed` and played by the built-in bots in every seat, replayed with a caption per step."""
    if type(seed) is not int or not 0 <= seed < 2 ** 31:
        raise GamesError("seed must be a whole number")
    entry = _entry(lab, key)
    if not entry["sample"]:
        raise GamesError(entry.get("reason") or "No sample hand for this game")
    record = _sample_record(lab, entry, seed)
    out = hands.replay(record, with_equity=False)
    out["captions"] = captions(out["frames"])
    out["sample"] = {"key": key, "seed": seed, "name": entry["name"],
                     "about": "Dealt from the seed and played by the built-in rule bots in every seat. The captions are made from the engine's events."}
    return out


def route(lab, name, data):
    if type(data) is not dict:
        raise GamesError("A request must be an object")
    if name == "list":
        return listing(lab)
    if name == "rules":
        return rules(lab, data.get("key"))
    if name == "sample":
        return sample(lab, data.get("key"), data.get("seed", 1))
    raise ValueError("Unknown operation")
