"""The guided interview ("Describe your game"): questions for the designer, and what each answer does.

All questions live in QUESTIONS, in one place, so they can be edited here. Every choice carries `effects`, and an
effect is one of four real things:
  lock    {field: [allowed values]}      restricts a builder field (the generator's locks; one value fixes the field);
                                         `family` is a field too: the first question is which family of game it is
  prefs   {metric: (weight, mode, target)}   a ranking weight for the generator (see generator.METRICS)
  floor   n                              the generator's novelty floor
  method  name                           the generator's method
The text shown to the person ("Players: 5 or 6") is written from the effects by `rule_text`, so what the page says an
answer does is what it does. "No preference" is always allowed and has no effect.

A question or a choice may name the families it applies to (`families`, default all three: board, stud, draw), and a choice may
lock other fields in another family (`by_family`). An answer that does not apply to the chosen family is a named conflict;
a lock on a field the family does not have (the blinds of a stud game) is reported as not applicable.

`resolve(answers)` turns the answers into locks, ranking weights and, when they are enough, one exact concept: open
fields take stated defaults (listed), and answers that cannot hold together are reported by name.
"""
from itertools import islice, product

from . import concepts, families, generator
from .generator import FIELDS, LABELS, SPACE, STREAK, SPECS

NONE = "none"                                     # the choice id of "No preference"
MAX_NAME, MAX_PITCH = 60, 400


class InterviewError(ValueError):
    pass


ALL = families.FAMILIES
BOARD = ("board",)


def _c(cid, label, only=None, by_family=None, **effects):
    out = {"id": cid, "label": label, "effects": effects}
    if only:
        out["families"] = only
    if by_family:
        out["by_family"] = by_family
    return out


SINGLES = [k for k in families.draw_rankings() if "+" not in k]
SPLITS = ["badugi+low_a5", "badugi_high+low_27"] + [k for k in families.draw_rankings() if "+" in k and k not in ("badugi+low_a5", "badugi_high+low_27")]
QUESTIONS = [
    {"id": "family", "text": "Shared board cards, cards dealt face up to each player, or a draw game?", "kind": "single",
     "why": "This decides what kind of game it is. Hold'em and Omaha share community cards; stud deals each player some cards face up, round by round; "
            "in a draw game each player holds a hand and swaps cards for new ones. The next questions depend on the answer.",
     "choices": [_c("board", "Shared board cards, like Hold'em and Omaha", lock={"family": ["board"]}),
                 _c("stud", "Cards dealt face up to each player, like Seven-Card Stud", lock={"family": ["stud"]}),
                 _c("draw", "Swap cards for new ones, like Badugi or 2-7 lowball", lock={"family": ["draw"]})]},
    {"id": "studranking", "text": "In a stud game, how is the best hand decided?", "kind": "single", "families": ("stud",),
     "why": "The ranking is what the game is about: the best high hand, the lowest hand (a straight and a flush do not hurt a low in razz), or a split.",
     "choices": [_c("high", "The best high hand wins", lock={"family": ["stud"], "ranking": ["high"]}),
                 _c("razz", "The lowest hand wins (A-5: aces low, straights and flushes ignored)", lock={"family": ["stud"], "ranking": ["low_a5"]}),
                 _c("low27", "The lowest hand wins, 2-7: aces high, straights and flushes count against you", lock={"family": ["stud"], "ranking": ["low_27"]}),
                 _c("hilo8", "Split: half to the best high hand, half to the best low (eight or better)", lock={"family": ["stud"], "ranking": ["hilo8"]}),
                 _c("hilo", "Split: half to the best high hand, half to the best low (any low)", lock={"family": ["stud"], "ranking": ["hilo"]})]},
    {"id": "studdeal", "text": "In a stud game, how many cards does each player end up with?", "kind": "single", "families": ("stud",),
     "why": "More cards mean more betting rounds and more cards to choose a hand from. Five, six and seven cards are all dealt the same way: "
            "some down, some up, one more at every street, and the last one down in the longer games.",
     "choices": [_c("seven", "Seven: 2 down, 1 up, then 3 up, then the last card down", lock={"family": ["stud"], "down_start": [2], "up_start": [1], "up_streets": [3], "last_card": ["down"]}),
                 _c("six", "Six: 2 down, 1 up, then 2 up, then the last card down", lock={"family": ["stud"], "down_start": [2], "up_start": [1], "up_streets": [2], "last_card": ["down"]}),
                 _c("five", "Five: 1 down, 1 up, then 2 up, then the last card up", lock={"family": ["stud"], "down_start": [1], "up_start": [1], "up_streets": [2], "last_card": ["up"]})]},
    {"id": "studbring", "text": "In a stud game, who must start the betting?", "kind": "single", "families": ("stud",),
     "why": "The first round has no blinds: the player showing the lowest card (or in razz the highest) must put in a small forced bet, the bring-in.",
     "choices": [_c("lowcard", "The lowest up card brings it in", lock={"family": ["stud"], "bring": ["low"]}),
                 _c("highcard", "The highest up card brings it in", lock={"family": ["stud"], "bring": ["high"]})]},
    {"id": "drawcards", "text": "In a draw game, how many cards does each player hold?", "kind": "single", "families": ("draw",),
     "why": "A bigger hand has more ways to improve; a four-card hand suits Badugi, and a five-card hand any ranking.",
     "choices": [_c("d4", "Four cards", lock={"family": ["draw"], "cards": [4]}),
                 _c("d5", "Five cards", lock={"family": ["draw"], "cards": [5]}),
                 _c("d6", "Six cards, the best five count", lock={"family": ["draw"], "cards": [6]})]},
    {"id": "drawranking", "text": "In a draw game, how is the best hand decided?", "kind": "single", "families": ("draw",),
     "why": "One ranking gives one winner. A split pot gives half to the best hand by each of two rankings, so a hand that is only good at one of them still wins something.",
     "choices": [_c("dhigh", "The best high hand wins", lock={"family": ["draw"], "ranking": ["high"]}),
                 _c("dlow27", "The lowest hand wins, 2-7 (aces high, straights and flushes count)", lock={"family": ["draw"], "ranking": ["low_27"]}),
                 _c("dlowa5", "The lowest hand wins, A-5 (aces low, straights and flushes ignored)", lock={"family": ["draw"], "ranking": ["low_a5"]}),
                 _c("dbadugi", "Badugi: the best hand of different suits and ranks", lock={"family": ["draw"], "ranking": ["badugi"]}),
                 _c("dsplit", "A split pot: Badacey (badugi + A-5 low), Badeucy (badugi, aces high + 2-7 low) or another pairing",
                    lock={"family": ["draw"], "ranking": SPLITS})]},
    {"id": "draws", "text": "In a draw game, how many times can players swap cards?", "kind": "single", "families": ("draw",),
     "why": "Each draw is followed by a round of betting, so more draws mean more betting and a hand that keeps changing.",
     "choices": [_c("one", "Once", lock={"family": ["draw"], "draws": [1]}),
                 _c("two", "Twice", lock={"family": ["draw"], "draws": [2]}),
                 _c("three", "Three times", lock={"family": ["draw"], "draws": [3]})]},
    {"id": "drawlimit", "text": "In a draw game, how many cards may be swapped at once?", "kind": "single", "families": ("draw",),
     "why": "A limit stops a player throwing the whole hand away, and keeps what a player holds worth something.",
     "choices": [_c("anycards", "Any number, up to the whole hand", lock={"family": ["draw"], "max_draw": [0]}),
                 _c("max1", "At most one card", lock={"family": ["draw"], "max_draw": [1]}),
                 _c("max2", "At most two cards", lock={"family": ["draw"], "max_draw": [2]}),
                 _c("max3", "At most three cards", lock={"family": ["draw"], "max_draw": [3]})]},
    {"id": "audience", "families": BOARD, "text": "Who is it for?", "kind": "single",
     "why": "Newcomers cope with fewer cards and a simple way of making a hand; experienced players enjoy more cards and more combinations.",
     "choices": [
         _c("new", "People new to poker", lock={"hole_cards": [2, 3], "use": ["any"]}),
         _c("home", "A regular home game", lock={"hole_cards": [2, 3, 4]}),
         _c("expert", "Experienced players who want depth", lock={"hole_cards": [4, 5, 6], "use": ["two"]})]},
    {"id": "players", "text": "How many people at the table?", "kind": "single",
     "why": "The table size sets how many cards are dealt and how often someone has a strong hand.",
     "choices": [_c("heads", "Two (heads-up)", lock={"players": [2]}),
                 _c("small", "Three or four", lock={"players": [3, 4]}),
                 _c("full", "Five or six", lock={"players": [5, 6]})]},
    {"id": "cards", "families": BOARD, "text": "How many cards does each player hold, and how do they make a hand?", "kind": "single",
     "why": "This is the biggest change to how the game plays: Hold'em-style (use any five) or Omaha-style (exactly two hole cards and three from the board).",
     "choices": [_c("c2", "2 cards, use any five", lock={"hole_cards": [2], "use": ["any"]}),
                 _c("c3", "3 cards, use any five", lock={"hole_cards": [3], "use": ["any"]}),
                 _c("c4", "4 cards, exactly two of them", lock={"hole_cards": [4], "use": ["two"]}),
                 _c("c5", "5 cards, exactly two of them", lock={"hole_cards": [5], "use": ["two"]}),
                 _c("c6", "6 cards, exactly two of them", lock={"hole_cards": [6], "use": ["two"]})]},
    {"id": "pot", "families": BOARD, "text": "One winner, or a pot split between a high and a low hand?", "kind": "single",
     "why": "A split pot gives a second way to win, and more hands that are worth playing.",
     "choices": [_c("high", "One winner takes the pot (best high hand)", lock={"pot": ["high"]}),
                 _c("hilo", "Split: half to the best high hand, half to the best low (eight or better)", lock={"pot": ["hilo"]})]},
    {"id": "betting", "text": "How big should bets be allowed to get?", "kind": "single",
     "why": "Bet limits decide how much one decision can cost, and so how big the swings are.",
     "choices": [_c("fixed", "Small and fixed: set bet sizes", lock={"betting": ["fixed-limit"]}),
                 _c("pot", "Up to the size of the pot", lock={"betting": ["pot-limit"]}),
                 _c("any", "Anything, up to all your chips", lock={"betting": ["no-limit"]})]},
    {"id": "draw", "families": BOARD, "text": "Should players be able to swap cards?", "kind": "single",
     "why": "A draw round lets players change their hand after the flop, which adds a decision and uses more cards from the deck.",
     "choices": [_c("no", "No swapping", lock={"draw": [False]}),
                 _c("draw", "One draw round after the flop", lock={"draw": [True]})]},
    {"id": "stacks", "text": "How deep are the stacks: how long does a player's money last?", "kind": "single",
     "why": "Short stacks mean quick all-ins and an ante to keep the action going; deep stacks leave room to manoeuvre.",
     "choices": [_c("short", "Short and fast: 20 to 50 big blinds, with an ante", lock={"stack_bb": [20, 50], "ante": [1]}),
                 _c("standard", "Standard: 100 big blinds, blinds 1 and 2, no ante",
                    lock={"stack_bb": [100], "ante": [0], "small_blind": [1], "big_blind": [2]}),
                 _c("deep", "Deep: 200 big blinds, blinds 1 and 2, no ante",
                    lock={"stack_bb": [200], "ante": [0], "small_blind": [1], "big_blind": [2]})]},
    {"id": "button", "text": "Should winning change who has the button?", "kind": "single",
     "why": "The button decides who acts last and who posts the blinds. If it goes to the winner, winning gets stronger (late position) and, on a streak, "
            "the big blind grows, so a run of wins costs the others more.",
     "choices": [_c("rotate", "No: it moves one seat each hand, as usual", lock={"button": ["rotate"]}),
                 _c("wtb33", "Yes: the winner takes the button, and after 3 wins in a row the big blind is 3 big blinds",
                    lock={"button": ["winner"], "streak_wins": [3], "streak_big_blind": [3]}),
                 _c("wtb25", "Yes, and a harsher streak: after 2 wins in a row the big blind is 5 big blinds",
                    lock={"button": ["winner"], "streak_wins": [2], "streak_big_blind": [5]}),
                 _c("wtb42", "Yes, and a gentler streak: after 4 wins in a row the big blind is 2 big blinds",
                    lock={"button": ["winner"], "streak_wins": [4], "streak_big_blind": [2]})]},
    {"id": "action", "text": "How much action do you want to see?", "kind": "single",
     "why": "This does not change the rules. It sets what the generator ranks by, using what happens in test hands between the built-in bots.",
     "choices": [_c("early", "Most hands end early, before the flop", prefs={"preflop": (6, "high", None), "showdown": (3, "low", None)}),
                 _c("showdowns", "Lots of showdowns", prefs={"showdown": (6, "high", None), "preflop": (3, "low", None)}),
                 _c("allins", "Big pots and all-ins", prefs={"allin": (6, "high", None), "avg_pot": (3, "high", None)})]},
    {"id": "clock", "text": "Should thinking time be limited by a chess-style clock?", "kind": "single",
     "why": "A clock gives every player one bank of time for the whole session, with a little added at every hand. When it runs out the "
            "player checks if that is free and otherwise folds, then has only a few seconds per decision. Time is never bet or won, and the "
            "numbers are the designer's to set later: the presets are starting points that are not yet decided.",
     "choices": [_c("noclock", "No: take as long as you like", lock={"clock": ["off"]}),
                 _c("bullet", "Yes, fast: Bullet (2 minutes + 2 seconds a hand)", lock={"clock": ["bullet"]}),
                 _c("blitz", "Yes: Blitz (5 minutes + 5 seconds a hand)", lock={"clock": ["blitz"]}),
                 _c("rapid", "Yes, relaxed: Rapid (15 minutes + 10 seconds a hand)", lock={"clock": ["rapid"]})]},
    {"id": "novelty", "text": "How different from existing games should it be?", "kind": "single",
     "why": "The generator only proposes games that differ from every shipped game and every concept you have submitted in at least this many fields.",
     "choices": [_c("familiar", "Close to a game people know (at least 1 field different)", floor=1, method="variations"),
                 _c("twist", "A clear twist on one (at least 2 fields different)", floor=2, method="variations"),
                 _c("different", "Very different (at least 4 fields different)", floor=4, method="far")]},
    {"id": "title", "text": "What would you call it, and how would you pitch it in one sentence?", "kind": "text",
     "why": "Used as the game's name and pitch when you build it exactly. Optional: otherwise the name is made from the rules.",
     "choices": []},
    {"id": "never", "text": "Is there anything the game must never do?", "kind": "multi",
     "why": "Tick any that apply: each one rules out some options for good.",
     "choices": [_c("nosplit", "No split pots", lock={"pot": ["high"]},
                    by_family={"stud": {"ranking": ["high", "low_a5", "low_27"]}, "draw": {"ranking": SINGLES}}),
                 _c("nodraw", "No card swapping", only=("board", "stud"), lock={"draw": [False]}, by_family={"stud": {}}),
                 _c("max4", "No more than 4 hole cards", only=BOARD, lock={"hole_cards": [2, 3, 4]}),
                 _c("six", "It must work with six players", lock={"players": [6]})]},
]
QUESTION = {q["id"]: q for q in QUESTIONS}


# ---------- what the answers say ----------
def _words(field, values):
    return " or ".join(str(generator._say(field, v)) for v in values)


def _pref_text(metric, weight, mode, target):
    aim = {"high": "more is better", "low": "less is better", "near": f"close to {target}"}[mode]
    return f"ranking: {generator.METRIC[metric]['label']}, {aim} (weight {weight})"


def rule_text(effects, choice=None) -> str:
    """What a choice does, written from its effects (and, for a choice that locks other fields in another family, those)."""
    parts = [f"{LABELS[f]}: {_words(f, v)}" for f, v in effects.get("lock", {}).items()]
    for family, locks in ((choice or {}).get("by_family") or {}).items():
        extra = "; ".join(f"{LABELS[f]}: {_words(f, v)}" for f, v in locks.items()) or "already true"
        parts.append(f"in a {family} game {extra}")
    parts += [_pref_text(m, w, mode, t) for m, (w, mode, t) in effects.get("prefs", {}).items()]
    if "floor" in effects:
        parts.append(f"novelty floor {effects['floor']}")
    if "method" in effects:
        parts.append(f"method: {effects['method']}")
    return "; ".join(parts)


def questions_payload() -> list:
    """The questions for the page, each choice with the rule it applies."""
    return [{"id": q["id"], "text": q["text"], "why": q["why"], "kind": q["kind"],
             "choices": [{"id": NONE, "label": "No preference", "rule": "no effect: nothing is restricted or ranked for this question"}]
             + [{"id": c["id"], "label": c["label"], "rule": rule_text(c["effects"], c), "families": list(c.get("families") or q.get("families") or ALL)}
                                                                 for c in q["choices"]], "families": list(q.get("families") or ALL)}
            for q in QUESTIONS]


def check_answers(answers) -> dict:
    """Validated answers: {question id: choice id | [choice ids] | {name, pitch}}; 'No preference' answers are dropped."""
    if answers is None:
        return {}
    if type(answers) is not dict:
        raise InterviewError("The answers must be an object of question -> choice.")
    out = {}
    for qid, value in answers.items():
        question = QUESTION.get(qid)
        if question is None:
            raise InterviewError(f"There is no question called {qid!r}.")
        ids = {c["id"] for c in question["choices"]}
        if question["kind"] == "text":
            if value in (None, NONE):
                continue
            if type(value) is not dict or set(value) - {"name", "pitch"}:
                raise InterviewError("The name and pitch must be an object with name and pitch.")
            name, pitch = value.get("name", ""), value.get("pitch", "")
            if type(name) is not str or type(pitch) is not str or len(name.strip()) > MAX_NAME or len(pitch.strip()) > MAX_PITCH:
                raise InterviewError(f"The name can be at most {MAX_NAME} characters and the pitch at most {MAX_PITCH}.")
            if name.strip() or pitch.strip():
                out[qid] = {"name": name.strip(), "pitch": pitch.strip()}
        elif question["kind"] == "multi":
            if value in (None, NONE, []):
                continue
            if type(value) is not list or any(type(v) is not str or v not in ids for v in value) or len(set(value)) != len(value):
                raise InterviewError(f"“{question['text']}” has choices: {', '.join(sorted(ids))}.")
            out[qid] = [c["id"] for c in question["choices"] if c["id"] in value]
        else:
            if value in (None, NONE):
                continue
            if type(value) is not str or value not in ids:
                raise InterviewError(f"“{question['text']}” has choices: {NONE}, {', '.join(sorted(ids))}.")
            out[qid] = value
    return {q["id"]: out[q["id"]] for q in QUESTIONS if q["id"] in out}


def _answered(answers):
    """[(question, choice)] in question order, a choice per ticked box for the checklist."""
    for q in QUESTIONS:
        if q["id"] not in answers or q["kind"] == "text":
            continue
        chosen = answers[q["id"]] if q["kind"] == "multi" else [answers[q["id"]]]
        for cid in chosen:
            yield q, next(c for c in q["choices"] if c["id"] == cid)


def _label(q, c):
    return f"“{q['text']}” → {c['label']}"


# ---------- resolving ----------
def _choice_locks(choice, family):
    """The locks a choice applies in a family: its own, or what it says for that family."""
    by = choice.get("by_family") or {}
    return by[family] if family in by else choice["effects"].get("lock", {})


def _intersect(who, locks, conflicts, field, values, name):
    who.setdefault(field, []).append((name, values))
    current = locks.get(field)
    merged = list(values) if current is None else [v for v in current if v in values]
    if not merged:
        names = " and ".join(n for n, _ in who[field])
        have = " against ".join(_words(field, v) for _, v in who[field])
        conflicts.append(f"These answers cannot both hold: {names}. {LABELS[field]} would have to be {have} at the same time.")
        merged = current
    locks[field] = merged


def _family_of(answers):
    """(family, the answers that decided it, conflicts): the family lock of every answer, intersected."""
    locks, who, conflicts = {}, {}, []
    for q, choice in _answered(answers):
        values = choice["effects"].get("lock", {}).get("family")
        if values:
            _intersect(who, locks, conflicts, "family", values, _label(q, choice))
    family = (locks.get("family") or ["board"])[0]
    return family, [n for n, _ in who.get("family", [])], conflicts


NEUTRAL = {"button": "rotate"}
NO_BLINDS = {"stud": "Stud games have no blinds: the ante and the bring-in take their place.",
             "draw": "The blinds of a draw game stay at 1 and 2: they are not varied here."}


def _merge_locks(answers):
    """Intersect the locks of every answer. Returns (locks, who, conflicts, family, not_applicable): `who[field]` lists the answers
    behind a lock. An answer that does not apply to the family is a conflict; a lock on a field the family lacks is reported."""
    family, deciders, conflicts = _family_of(answers)
    if conflicts:
        return {}, {}, conflicts, family, []
    spec, locks, who, notes = SPECS[family], {}, {}, []
    for q, choice in _answered(answers):
        label = _label(q, choice)
        allowed = choice.get("families") or q.get("families") or ALL
        if family not in allowed:
            if q["id"] == "family":
                continue
            others = deciders if [n for n in deciders if n != label] else []
            why = (f" The answers {' and '.join(n for n in others if n != label)} make it a {family} game." if others
                   else f" The game is a {family} game unless you say otherwise.")
            conflicts.append(f"{label} applies only to {' or '.join(a + ' games' for a in allowed)}.{why}")
            continue
        for field, values in _choice_locks(choice, family).items():
            if field == "family":
                _intersect(who, locks, conflicts, field, values, label)
            elif field in spec.fields or field == generator.CLOCK_LOCK:
                _intersect(who, locks, conflicts, field, values, label)
            elif field in NEUTRAL and NEUTRAL[field] not in values:
                who_says = " and ".join(n for n in deciders if n != label)
                conflicts.append(f"{label}: a {family} game has no {LABELS[field].lower()} rule, so {_words(field, values)} cannot be had."
                                 + (f" The answers {who_says} make it a {family} game." if who_says else ""))
            elif field not in STREAK and field != "button":
                notes.append({"field": field, "label": LABELS[field], "answer": label,
                              "reason": NO_BLINDS.get(family, "not part of this game") if field in ("small_blind", "big_blind") else "this field is not part of this kind of game"})
    return locks, who, conflicts, family, notes


def _prefs(answers):
    prefs = {}
    for q, choice in _answered(answers):
        for metric, (weight, mode, target) in choice["effects"].get("prefs", {}).items():
            prefs[metric] = {"weight": weight, "mode": mode, "target": target}
    return prefs


def _generator_side(answers, locks, family="board"):
    floor, method = 1, None
    for q, choice in _answered(answers):
        floor = choice["effects"].get("floor", floor)
        method = choice["effects"].get("method", method)
    method = method or "sweep"
    base = None
    if method == "variations":                           # make variations of the shipped game that already fits the locks best
        def misses(ref):
            return sum(1 for f, v in ref["fields"].items() if f in locks and v not in locks[f])
        best = min(generator._refs(family), key=misses)
        if family == "board":
            preset = next((k for k, (label, *_rest) in concepts.SHIPPED.items() if label == best["label"]), None)
            base = {"preset": preset or "wtb"}
        else:
            base = {"preset": next(p["key"] for p in families.PRESETS if p["label"] == best["label"])}
    return floor, method, base


def _options(field, locks, spec):
    """Values to try for a field, the stated default first."""
    default = spec.default.get(field)
    allowed = locks.get(field) or ([default] + [v for v in spec.space[field] if v != default])
    return ([default] if default in allowed else []) + [v for v in allowed if v != default]


def _build(locks, who, family="board"):
    """The first concept (defaults first) that satisfies the locks and that PokerKit can deal; (concept, error)."""
    spec = SPECS[family]
    winner = "winner" in (locks.get("button") or [])
    fields = [f for f in spec.fields if f not in spec.streak or winner]
    options = [_options(f, locks, spec) for f in fields]
    last = None
    for combo in islice(product(*options), 4000):
        values = dict(zip(fields, combo))
        try:
            mode = (locks.get("clock") or ["off"])[0]
            if family == "board":
                if mode != "off":
                    values = {**values, "clock": {"mode": mode}}
                concept = concepts.normalize({**concepts.DEFAULT, **values, "name": "x", "pitch": ""})
            else:
                values = generator._assemble(values, spec)
                if mode != "off":
                    values["clock"] = {"mode": mode}
                concept = concepts.normalize({**values, "name": "x", "pitch": ""})
            return concepts.validate(concept), None
        except (concepts.ConceptError, families.FamilyError) as exc:
            last = exc
    return None, last


def resolve(answers, count=12) -> dict:
    """Everything the answers decide. {"ok": False, "conflicts": [...]} names the answers that cannot hold together."""
    answers = check_answers(answers)
    locks, who, conflicts, family, not_applicable = _merge_locks(answers)
    summary = [{"question": q["text"], "answer": c["label"], "rule": rule_text(c["effects"], c) or "no effect"} for q, c in _answered(answers)]
    title = answers.get("title")
    if title:
        summary.append({"question": QUESTION["title"]["text"], "answer": title["name"] or "(no name)",
                        "rule": "name: " + (title["name"] or "made from the rules") + ("; pitch: " + title["pitch"] if title["pitch"] else "")})
    floor, method, base = _generator_side(answers, locks, family)
    spec = SPECS[family]
    search_locks = {f: v for f, v in locks.items() if f in spec.fields or f == generator.CLOCK_LOCK}      # `family` is a setting of its own
    out = {"ok": not conflicts, "answers": answers, "summary": summary, "conflicts": conflicts, "locks": locks, "prefs": _prefs(answers),
           "family": family, "not_applicable": not_applicable,
           "generator": {"method": method, "floor": floor, "count": count, "base": base, "locks": search_locks, **({"family": family} if family != "board" else {})},
           "concept": None, "defaults": []}
    if conflicts:
        return out
    concept, error = _build(locks, who, family)
    if concept is None:
        if family == "board":
            touched = {error.field} if error is not None and error.field not in (None, "players") else set()
            if error is None or error.field == "players" or "cards" in str(error):
                touched |= {"players", "hole_cards", "draw", "use"}
        else:                                                                # a stud or draw error names every answer that set a field
            touched = set(who) - {"family"}
        names = [name for f in touched for name, _ in who.get(f, [])]
        names = list(dict.fromkeys(names))
        out.update(ok=False, conflicts=[f"These answers cannot be combined into a game PokerKit can deal: {' and '.join(names) or 'the answers given'}. "
                                        f"{error}" if error else "No game fits these answers."])
        return out
    if title:
        concept = {**concept, "name": title["name"] or generator.name_for(concept), "pitch": title["pitch"]}
    else:
        concept = {**concept, "name": generator.name_for(concept)}
    out["concept"] = concept
    for field in spec.fields:
        if field in spec.streak and concept.get("button") != "winner":
            continue
        fixed = locks.get(field)
        if fixed and len(fixed) == 1:
            continue
        reason = (f"your answers allow {_words(field, fixed)}; the first of them that works is used" if fixed
                  else "no answer decides it, so the builder's starting value is used")
        out["defaults"].append({"field": field, "label": LABELS[field], "value": str(generator._say(field, concept.get(field, spec.default.get(field, concepts.DEFAULT.get(field))))), "reason": reason})
    return out
