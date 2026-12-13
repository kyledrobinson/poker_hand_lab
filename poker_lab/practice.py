"""Practise a saved hand: one player of a hand record is taken by a person, the others by baseline agents.

`RingSession` is one PokerKit hand for 2 to 9 players. It takes its seats, stacks, blinds, ante and
names from a hand record, and (optionally) the cards the record knows. It keeps frames in exactly
the shape `hands.replay` produces, so the ring table can draw them; `view` hides everything the hero
may not see yet.
"""
from random import Random

from pokerkit import Card

from . import drawmath, hands, mixed
from .variants import VARIANTS, UNKNOWN, HandSession, IllegalTableAction, Variant, create_state, deck_of, describe, evaluate, street_name


class IllegalPracticeAction(IllegalTableAction):
    """An action the hero (or an agent) is not allowed to take. A ValueError, so the web layer reports it."""


class RingSession:
    @property
    def drawing(self) -> bool:
        """True while a draw round (concept games only) is waiting for a player's discards."""
        return bool(self.state.status) and self.state.stand_patter_or_discarder_index is not None

    def __init__(self, record, hero, variant_key=None, cards="same", seed=0, stack=None, staged=None):
        record = hands.normalize(record, fresh=True)
        variant_key = variant_key or record["variant"]
        if not isinstance(variant_key, Variant) and variant_key not in hands.RECORDED:   # a Variant object: a designed concept
            raise IllegalPracticeAction("Practice supports: " + ", ".join(VARIANTS[k].name for k in hands.RECORDED))
        if cards not in ("same", "fresh", "shuffle"):
            raise IllegalPracticeAction("cards must be 'same', 'fresh' or 'shuffle'")
        if type(seed) is not int:
            raise IllegalPracticeAction("seed must be a whole number")
        self.players = record["players"]
        names = [p["name"] for p in self.players]
        if hero not in names:
            raise IllegalPracticeAction(f"There is no player called {hero!r} in this hand")
        self.record, self.hero = record, hero
        self.concept = None                                  # set by concepts.new_session for a designed game
        self.variant = variant_key if isinstance(variant_key, Variant) else VARIANTS[variant_key]
        self.family = self.variant.family
        # Stud and draw games are always dealt fresh: their saved cards come in more than one deal.
        self.cards = cards if cards != "fresh" and variant_key == record["variant"] and self.family == "board" else "fresh"
        blinds, count = record["blinds"], len(self.players)
        need = self.variant.hole_cards * count * (2 if self.variant.draw_after_flop else 1) + self.variant.board_cards
        if self.family != "board":
            if count > max(self.variant.table_sizes + (2,)):
                raise IllegalPracticeAction(f"{self.variant.name} seats up to {max(self.variant.table_sizes)} players "
                                            f"(stud deals every player seven cards from one deck of 52; a draw game "
                                            f"reuses its discards).")
        elif need > len(deck_of(self.variant)):
            raise IllegalPracticeAction(f"{count} players need {need} cards for {self.variant.name}, "
                                        f"and its deck has {len(deck_of(self.variant))}. Choose another game or fewer players.")
        # PokerKit puts the big blind in seat 0 when heads-up.
        self.order = [1, 0] if count == 2 else list(range(count))
        self.seat_of = {self.players[index]["name"]: seat for seat, index in enumerate(self.order)}
        self.names = [self.players[index]["name"] for index in self.order]
        self.start = tuple(self.players[index]["stack"] for index in self.order)
        self.labels = hands.positions(count, self.family, self.variant)
        self.blinds = (blinds["small"], blinds["big"])
        self.state = create_state(self.variant, self.start, (blinds["small"], blinds["big"]), blinds["ante"], blinds.get("post"))
        self._reshuffle = Random(seed * 7919 + 17)           # orders the discards if a draw game runs out of cards
        # PokerKit pre-shuffles its deck with the global RNG; sort first so the seed alone decides.
        self.full_deck = tuple(sorted(self.state.deck_cards, key=repr))
        known_hole = [[] for _ in range(count)]
        self.known_board = []
        if self.cards == "same":
            for seat, index in enumerate(self.order):
                known_hole[seat] = list(Card.parse("".join(self.players[index]["cards"])))
            self.known_board = list(Card.parse("".join(record["board"])))
        elif self.cards == "shuffle":
            known_hole, self.known_board = self._shuffled_known(seed)
            if not any(known_hole) and not self.known_board:
                self.cards = "fresh"                 # nothing was known, so a shuffle is just a fresh deal
        # A staged stud or draw deal (cardsup.stage): per record player, cells that are a card or None. A set cell is dealt when its turn
        # comes (the cards in the order dealt: a stud player's seven, a draw player's first hand); the others come from the seeded deck.
        self.staged_hole = None
        if staged is not None and self.family != "board":
            if type(staged) is not list or len(staged) != count:
                raise IllegalPracticeAction("A staged deal needs a list of cells for every player")
            self.staged_hole = [[None if c is None else list(Card.parse(c))[0] for c in staged[self.order[seat]]] for seat in range(count)]
        self._dealt_n = [0] * count                      # cards dealt to each seat so far (a draw's replacements are not staged)
        taken = {c for cards_ in known_hole for c in cards_} | set(self.known_board)
        for cells in self.staged_hole or []:
            taken |= {c for c in cells if c is not None}
        self.known_hole = known_hole
        self.deck = [c for c in self.full_deck if c not in taken]
        Random(seed).shuffle(self.deck)
        if stack:                                # tests: these cards come off the top, in this order
            top = list(Card.parse("".join(stack)))
            self.deck = [c for c in self.deck if c not in top] + top[::-1]
        self.reshuffles = 0                      # how often the discards had to be shuffled back in
        self.holes = [[] for _ in range(count)]
        self.ups = [[] for _ in range(count)]    # per card: True when it is dealt face up (stud)
        self.got = [[] for _ in range(count)]    # every card a player was dealt, in order (what a record keeps)
        self.draw_log = {name: [] for name in self.names}
        self.bring_in = None                     # the name of the player who brought it in (stud)
        self.board = []
        self.folded = set()
        self.frames, self.reveal, self.summary = [], [], None
        self.runout = False                      # betting is over with players all in: hands are shown
        self.log = []                            # every action in hand-record form, for saving the hand when it ends
        self._draws = {}                         # seat -> the log entry of its latest draw, to add the replacement cards
        self._deal()
        self.first_holes = [list(cards_) for cards_ in self.holes]     # the cards dealt before any draw
        ante = f" Everyone antes {hands.money(blinds['ante'])}." if blinds["ante"] else ""
        big_note = f" ({blinds['post'] // blinds['big']} big blinds)" if blinds.get("post") and blinds["post"] % blinds["big"] == 0 else ""
        if self.family == "stud":
            rules = self.variant.rules
            first = rules.deal[:rules.first] if rules is not None and rules.deal else (False, False, True)
            words = {1: "one", 2: "two", 3: "three"}
            down, up = first.count(False), first.count(True)
            self._frame(f"{'Everyone antes ' + hands.money(blinds['ante']) + '. ' if blinds['ante'] else ''}Cards are dealt: "
                        f"{words.get(down, down)} down and {words.get(up, up)} up.")
        else:
            self._frame(hands.opening_note(self.variant, blinds, [self.names[seat] for seat in range(count) if self.state.bets[seat]]))
        if self.terminal and self.summary is None:         # every stack went in with the blinds and antes (a tournament's short stacks): nobody acts
            self._after_action()

    # ---- queries (the surface the table agents use) ----
    @property
    def terminal(self) -> bool:
        return not self.state.status

    @property
    def to_act(self):
        if not self.state.status:
            return None
        return self.state.stand_patter_or_discarder_index if self.drawing else self.state.actor_index

    @property
    def pot(self) -> int:
        return sum(self.start) - sum(self.state.stacks)

    @property
    def hero_seat(self) -> int:
        return self.seat_of[self.hero]

    bring_in_pending = HandSession.bring_in_pending
    raise_cap_reached = HandSession.raise_cap_reached

    def legal(self):
        return HandSession.legal(self)          # same sizes, presets and fold rule as the Play tab

    def _next_card(self):
        """The next card of the deck; a draw game that has used every card shuffles its discards back in (see HandSession)."""
        if not self.deck:
            pool = sorted(self.state.reserved_cards, key=repr)
            self._reshuffle.shuffle(pool)
            self.deck = pool
            self.reshuffles += 1
            if not self.deck:
                raise RuntimeError("the deck ran out with no discards to reuse")
        return self.deck.pop()

    def _burn(self):
        """A stud street burns a real card only while every live player can still be dealt every card owed."""
        if self.family != "stud":
            return None
        owed = sum(self.variant.hole_cards - len(self.state.hole_cards[i]) for i, live in enumerate(self.state.statuses) if live)
        return self.deck.pop() if len(self.deck) - 1 >= owed else UNKNOWN

    def _shuffled_known(self, seed):
        """Pool the record's known cards (hole cards in record order, then the board), shuffle the pool with the
        seed, and deal it back: each player who had known cards gets as many hole cards as before, and the board
        takes what is left. Returns (known hole cards by seat, known board cards)."""
        owners = [(p, list(Card.parse("".join(p["cards"])))) for p in self.players if p["cards"]]
        board = list(Card.parse("".join(self.record["board"])))
        pool = sorted([c for _, cards_ in owners for c in cards_] + board, key=repr)
        Random(seed).shuffle(pool)
        known_hole, cursor = [[] for _ in self.names], 0
        for player, cards_ in owners:
            known_hole[self.seat_of[player["name"]]] = pool[cursor:cursor + len(cards_)]
            cursor += len(cards_)
        return known_hole, pool[cursor:cursor + self.variant.board_cards]

    # ---- chance ----
    def _flush_stud(self, batch):
        """One frame for a stud street that has just been dealt: who got which face-up card."""
        if batch and self.frames:
            shown = [f"{self.names[seat]} {card}" for seat, card, up, _ in batch if up]
            text = ", ".join(shown) if shown else "one card face down to each player"
            street = street_name(self.variant, batch[0][3])
            self._frame(f"{street}: {text}", street=street)
        batch.clear()

    def _deal(self):
        state, dealt, batch = self.state, [], []
        while state.status:
            if state.can_burn_card():
                if self.family == "board":
                    # Nine players of a five- or six-card game leave no spare card to burn; burn an unknown one then.
                    coming = max(0, self.variant.board_cards - len(self.board) - len(self.known_board))
                    state.burn_card(self.deck.pop() if len(self.deck) > coming else UNKNOWN)
                elif self.family == "stud":
                    state.burn_card(self._burn())
                else:
                    state.burn_card(self._next_card())
            elif state.can_deal_hole():
                seat = state.hole_dealee_index
                given = self._dealt_n[seat]
                if self.family != "board":
                    cell = self.staged_hole[seat][given] if self.staged_hole and given < len(self.staged_hole[seat]) else None
                    card = cell if cell is not None else self._next_card()
                else:
                    card = self.known_hole[seat][given] if self.known_hole[seat] and given < len(self.known_hole[seat]) else self.deck.pop()
                self._dealt_n[seat] += 1
                if self.family == "stud" and batch and batch[0][3] != state.street_index:
                    self._flush_stud(batch)
                dealing = state.deal_hole(card)
                self.holes[seat].append(card)
                self.ups[seat].append(bool(dealing.statuses[-1]))      # read from the operation: a showdown can kill the hand at once
                if self.family == "stud":
                    self.got[seat].append(card)
                    batch.append((seat, repr(card), self.ups[seat][-1], state.street_index))
                elif self.family == "draw" and seat in self._draws and len(self._draws[seat]["cards"]) < len(self._draws[seat]["discard"]):
                    self._draws[seat]["cards"].append(repr(card))
            elif state.can_deal_board():
                card = self.known_board.pop(0) if self.known_board else self.deck.pop()
                state.deal_board(card)
                self.board.append(card)
                dealt.append(card)
                if len(self.board) >= 3 and not state.can_deal_board():
                    shown = self.board if len(self.board) == 3 else dealt[-1:]        # Courchevel: the flop is its door card and the two that follow
                    self._frame(f"{hands.STREETS[len(self.board) - 2]}: {' '.join(repr(c) for c in shown)}")
                    dealt = []
            else:
                break
        self._flush_stud(batch)

    def _frame(self, note, actor=None, result=None, street=None):
        if self.family == "board":
            hole = {self.names[seat]: self.holes[seat] for seat in range(len(self.names))}
            hands.snapshot(self.frames, self.state, self.players, self.seat_of, self.labels, self.variant, self.start,
                           hole, self.board, self.folded, note, actor, result)
        else:
            source = self.got if self.family == "stud" else self.holes
            hole = {self.names[seat]: source[seat] for seat in range(len(self.names))}
            ups = {self.names[seat]: self.ups[seat] for seat in range(len(self.names))}
            counts = {self.names[seat]: len(self.holes[seat]) if self.family == "draw" else len(self.got[seat])
                      for seat in range(len(self.names))}
            hands.snapshot(self.frames, self.state, self.players, self.seat_of, self.labels, self.variant, self.start,
                           hole, self.board, self.folded, note, actor, result, None, ups, self.draw_log, self.bring_in,
                           street or self.street_now(), counts)
        self.reveal.append(self.runout or (result is not None and result["showdown"]))

    def street_now(self):
        return street_name(self.variant, self.state.street_index, self.drawing)

    def _after_action(self):
        state = self.state
        if state.status and state.actor_index is None and not self.drawing:
            live = [n for n in self.names if n not in self.folded]
            with_chips = [n for n in live if state.stacks[self.seat_of[n]] > 0]
            if len(live) > 1 and len(with_chips) <= 1:
                self.runout = True
        self._deal()
        if self.terminal and self.summary is None:
            hole = {self.names[seat]: self.holes[seat] for seat in range(len(self.names))}
            self.summary, note = hands.summarize(self.variant, self.players, self.order, self.state, hole,
                                                 self.board, self.folded, self.frames)
            self._frame(note, result=self.summary)

    # ---- decisions ----
    def act(self, seat, action):
        state = self.state
        if type(action) is not dict or self.to_act != seat:
            raise IllegalPracticeAction("It is not that seat's turn")
        legal, kind, name = self.legal(), action.get("kind"), self.names[seat]
        actor = self.order[seat]
        if legal["kind"] == "draw":
            discard = action.get("discard", [])
            mine = [repr(c) for c in self.holes[seat]]
            if kind != "draw":
                raise IllegalPracticeAction("Choose the cards to discard")
            if (type(discard) is not list or len(set(discard)) != len(discard)
                    or any(type(c) is not str or c not in mine for c in discard)):
                raise IllegalPracticeAction("Discards must be distinct cards from your own hand")
            if len(discard) < legal.get("min", 0):
                raise IllegalPracticeAction("Discard one card: in Pineapple you cannot keep all three")
            if len(discard) > legal["max"]:
                raise IllegalPracticeAction(f"At most {legal['max']} card{'s' if legal['max'] != 1 else ''} can be exchanged in one draw"
                                            if not legal.get("discard_one") else "Discard exactly one card")
            cards = [c for c in self.holes[seat] if repr(c) in discard]
            state.stand_pat_or_discard(cards)
            keep = [i for i, c in enumerate(self.holes[seat]) if repr(c) not in discard]
            self.holes[seat] = [self.holes[seat][i] for i in keep]
            self.ups[seat] = [self.ups[seat][i] for i in keep]
            self.draw_log[name].append(len(cards))
            self._draws[seat] = {"player": name, "action": "draw", "discard": [repr(c) for c in cards], "cards": []}
            self.log.append(self._draws[seat])
            if self.variant.discard_at:                       # Pineapple: nothing is dealt back; the frame says what the viewer may know
                shown = repr(cards[0]) if name == self.hero else "a card"
                self._frame(f"{name} discards {shown}", actor)
                self._after_action()
                return
            while state.status and (state.can_burn_card() or state.can_deal_hole()):      # the replacements, so the frame shows the new hand
                if state.can_burn_card():
                    state.burn_card(self._next_card())
                    continue
                dealee = state.hole_dealee_index
                card = self._next_card() if self.family != "board" else self.deck.pop()
                state.deal_hole(card)
                self.holes[dealee].append(card)
                self.ups[dealee].append(False)
                self._draws[dealee]["cards"].append(repr(card))
            self._frame(f"{name} draws {len(cards)} card{'s' if len(cards) != 1 else ''}" if cards else f"{name} stands pat", actor,
                        street=street_name(self.variant, state.street_index, True) if self.family == "draw" else None)
            self._after_action()
            return
        cur_street = self.street_now() if self.family != "board" else None      # the round this action belongs to
        if kind == "fold":
            if not legal["fold"]:
                raise IllegalPracticeAction("The bring-in is forced: bring it in or complete the bet" if legal.get("bring_in")
                                            else "You can check for free, so folding is not offered")
            state.fold()
            self.folded.add(name)
            note = f"{name} folds"
            self.log.append({"player": name, "action": "fold"})
        elif kind == "call" and legal.get("bring_in"):
            amount = state.post_bring_in().amount
            self.bring_in = name
            note = f"{name} brings it in for {hands.money(amount)}"
            self.log.append({"player": name, "action": "bringin"})
        elif kind == "call":
            amount = state.check_or_call().amount
            note = f"{name} calls {hands.money(amount)}" if amount else f"{name} checks"
            self.log.append({"player": name, "action": "call" if amount else "check"})
        elif kind == "raise":
            to, raising = action.get("to"), legal["raise"]
            if raising is None:
                raise IllegalPracticeAction("Betting or raising is not possible here")
            if type(to) is not int or not raising["min"] <= to <= raising["max"]:
                raise IllegalPracticeAction(f"Amount must be a whole number from {raising['min']} to {raising['max']}")
            opening = max(state.bets) == 0
            completing = raising.get("verb") == "Complete"
            state.complete_bet_or_raise_to(to)
            self.log.append({"player": name, "action": "bet" if opening else "raise", "amount": to})
            note = (f"{name} goes all in for {hands.money(to)}" if state.stacks[seat] == 0
                    else f"{name} completes to {hands.money(to)}" if completing
                    else f"{name} bets {hands.money(to)}" if opening else f"{name} raises to {hands.money(to)}")
        else:
            raise IllegalPracticeAction("Unknown action")
        self._frame(note, actor, street=cur_street)
        self._after_action()

    def play_agents(self, agents, rngs):
        """Let the agents act until the hero must decide or the hand is over."""
        while not self.terminal and self.to_act != self.hero_seat:
            seat = self.to_act
            self.act(seat, agents[seat].act(self, seat, rngs[seat]))

    # ---- saving ----
    def to_record(self, title, source="", partial=False) -> dict:
        """This hand as a hand record that `hands.replay` can replay: the cards as dealt, the actions as taken.
        A hand of a shipped game (a designed game that matches one counts) is recorded under that game's key; any other designed
        game is recorded as "concept" with the whole normalized concept inside, so the replay can build its rules again. With
        `partial` a hand still in progress gives its record so far."""
        key = hands.shipped_key(self.variant)
        concept = getattr(self, "concept", None)
        if key is None and concept is None:
            raise hands.HandError(f"{self.variant.name} is not one of the shipped games, so a replay could not reproduce it")
        if not self.terminal and not partial:
            raise hands.HandError("The hand is not finished")
        blinds = self.record["blinds"]
        dealt = self.got if self.family == "stud" else self.first_holes
        out = {"title": title, "variant": key or "concept", "source": source, "blinds": dict(blinds),
               "players": [{"name": p["name"], "stack": p["stack"],
                            "cards": [repr(c) for c in dealt[self.seat_of[p["name"]]]]} for p in self.players],
               "board": [repr(c) for c in self.board], "actions": [dict(a) for a in self.log]}
        if key is None:
            out["concept"] = dict(concept)
        return out

    # ---- what the hero may see ----
    def view(self, since=0, up_all=False):
        frames = []
        for index in range(max(0, since), len(self.frames)):
            frame, shown = self.frames[index], self.reveal[index]
            if up_all:                                  # cards-up table: every hand is shown to the viewer
                players = [dict(p) for p in frame["players"]]
            elif self.family == "stud":                  # up cards are public; down cards only for the hero or at a showdown
                players = [{**p, "cards": p["cards"] if p["name"] == self.hero or (shown and not p["folded"]) else
                            [c if up else None for c, up in zip(p["cards"] or [], p["up"])]} for p in frame["players"]]
            else:
                players = [{**p, "cards": p["cards"] if p["name"] == self.hero or (shown and not p["folded"]) else None}
                           for p in frame["players"]]
            frames.append({**frame, "players": players, "equity": None})
        mine = self.to_act == self.hero_seat
        return {"frames": frames, "frame_count": len(self.frames), "hero": self.hero, "to_act": mine,
                "legal": self.legal() if mine else None, "terminal": self.terminal, "summary": self.summary,
                "variant": self.variant.key, "variant_name": self.variant.name, "cards": self.cards,
                "made": self.made(self.hero_seat), "pots": list(self.variant.pots),
                **({"draw_hand": self.draw_hand()} if self.family == "draw" else {})}

    def draw_hand(self):
        """Draw games: the hero's hand named in the game's own terms (see drawmath.py), or None."""
        if not drawmath.shipped(self.variant) or len(self.holes[self.hero_seat]) != self.variant.rules.cards:
            return None
        return drawmath.read_hand(self.variant.key, [repr(c) for c in self.holes[self.hero_seat]])["text"]

    def made(self, seat):
        """What the seat has so far, one entry per share of the pot (a stud or draw hand is read from the cards held now)."""
        if self.family == "board":
            if self.variant.discard_at and len(self.holes[seat]) > 2:        # a discard is still to come: the hand is not two cards yet
                return [None] * len(self.variant.pots)
            return [describe(h) for h in evaluate(self.variant, self.holes[seat], self.board)]
        return mixed.readout(self.variant, self.holes[seat])
