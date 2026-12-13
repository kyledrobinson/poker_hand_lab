"""Private tables: signed-in accounts play No-Limit Hold'em against each other with play chips, bots filling the empty seats.
Server mode only: local mode has no routes for this (server.py is the only caller).

Play chips only. Nothing here is money, a stake, a prize or a wager, nothing is transferable between accounts, and a stack exists
only inside one table in the server's memory (a restart ends every table; hands that were completed are already saved).

One authoritative `LiveTable` per table, behind ONE lock (`table.cond`). It reuses the ring game's engine: `LiveRing` is a
`ringplay.RingTable` (the button, the stacks, the seating order, the bots' styles and moods), each hand is a `RingSession`
(PokerKit) and the bots are `table_agents` agents. There is no second poker engine here.

Card secrecy. The hole cards live only in the table object. A player's view (`LiveTable.view`) is built from an explicit
allow-list of fields, field by field; it is never a full state with things taken out. The one function that lets a hole card
into a payload is `_cards_of`: your own cards always, another seat's only once the hand has ended in a showdown and that seat did
not fold. A folded or mucked hand is never sent to anyone but its owner.

Time is injected: `TableService.clock` gives the time for the timers (the action timer, bot delays, the 4 second pause between
hands, the away limits), so a test moves a fake clock and calls `tick`. The scheduler thread (`TableService.start`) only calls `tick`
about five times a second; a long-poll also ticks the table while it waits. A long-poll waits on the table's condition, which
releases the table's lock, and it holds no CPU slot of the site's job scheduler.
"""
import logging
import re
import secrets
import threading
import time
from collections import OrderedDict
from random import Random

from . import quota, ringplay, table_agents
from .quota import QuotaError
from .ringplay import RingError, RingTable
from .variants import VARIANTS

LOG = logging.getLogger('poker_lab.tables')

BLINDS = (1, 2)                 # play chips
SHORT_ANTE = 2                  # Short Deck: everyone antes this much and the button posts one blind of BLINDS[1] (no small or big blind)
START_BB = 100                  # a stack is 100 big blinds; Rebuy brings it back to that
SEATS = (2, 6)
TIMERS = (15, 30, 60)           # seconds per decision
DEFAULT_TIMER = 30
NAME_MAX = 40
DEAL_DELAY = 4.0                # seconds between the end of a hand and the next deal
SHOW_WINDOW = 6.0               # seconds a player who was not required to show has to press "Show cards" (longer than DEAL_DELAY on purpose)
BOT_DELAY = (0.5, 1.5)          # a bot's think time, drawn per decision
AWAY_SIT = 45.0                 # no poll from a seated player for this long: sitting out (auto check/fold) until they return
AWAY_RELEASE = 600.0            # ... and for this long: the seat is released
TIMEOUTS_OUT = 3                # timeouts in a row sit a player out
LOG_LINES = 14
TABLE_LOG_KEPT = 1000           # hands kept in "Hands at this table" (for the table's life)
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'      # no 0, O, 1, I
CODE_LENGTH = 8
CLOSED_KEPT = 100
GAMES = ('nlhe', 'plo', 'plo8', 'sd')                    # what a host can pick (the ring engine's own games)
GAME_NAMES = {'nlhe': "No-Limit Hold'em", 'plo': 'Pot-Limit Omaha', 'plo8': 'Pot-Limit Omaha Hi-Lo', 'sd': 'Short Deck'}
GAME_SHORT = {'nlhe': 'NLHE', 'plo': 'PLO', 'plo8': 'PLO8', 'sd': 'Short Deck'}
ROTATION = 'rotation'                                    # the host's pick of "Rotation" (two or more of GAMES, the game changes every N hands)
ROTATE_EVERY = 6
ROTATE_RANGE = (2, 20)
NO_TABLE = 'There is no table with that code, or you cannot see it.'      # the one answer for a wrong code, a missing table and a private one
FAIR_PLAY = ('This is a practice table among invited testers, played with play chips only. The site cannot stop two people sharing cards '
             'outside it. While you are dealt into a hand, the tools that compute with cards or ranges you can choose are off (hints, decision maths, '
             'What beats you, equity and range calculators, solvers, charts, ICM, trainers and drills, cards-up, rabbit, run it again, starting another game, '
             'the Win rate and leak-report numbers, imports). Rules, News, your journal, goals, tournament log, HUD, account and these tables stay open, '
             'and a saved hand can be reviewed once the hand is over.')
LOST_ON_RESTART = 'Tables live in the server\'s memory. If the server restarts, every table is gone (completed hands are already saved to each player\'s own record).'
HELP_OFF = 'Study tools that give live help are off while you are in a hand at a private table. Review the saved hand when it is over.'

# The live-help rule, as an ALLOW-LIST. While an account is dealt into a hand at a private table that is not over, server.py refuses every POST route
# except these (anything that is not named here stays refused, including routes added later). The Played replay (`/api/played/open`) is not on the list
# because it bundles Decision maths and equity panels; the Played list is, and the saved-hand rows only without the flag work (`flags: false`).
LIVE_OK_EXACT = frozenset('''
/api/games/list /api/games/rules
/api/report
/api/activity/beat /api/activity/status /api/sendhand/count
/api/played/list
/api/tracker/events /api/tracker/event-save /api/tracker/event-delete /api/tracker/list /api/tracker/save /api/tracker/delete
/api/tracker/figures /api/tracker/export /api/tracker/summary
'''.split())
LIVE_OK_PREFIXES = ('/api/auth/', '/api/account/',          # account and sign-in
                    '/api/admin/',                           # admin routes (siteapi still checks the account is an admin)
                    '/api/tables/',                          # these tables
                    '/api/feedback/',                        # News and Send a thought
                    '/api/journal/', '/api/goals/', '/api/hud/')


def live_ok(path, data=None):
    """True when this POST route may be used by an account that is dealt into a live hand at a private table."""
    if path in LIVE_OK_EXACT or path.startswith(LIVE_OK_PREFIXES):
        return True
    return path == '/api/played/session' and isinstance(data, dict) and data.get('flags') is False


def live_ok_attribute():
    """The allow-list as one word list for the page (a path, or a prefix ending in *): the page uses it while it starts up in the middle of a hand, so
    its own start-up requests that would be refused are not sent. The server stays the only judge; this is the same list."""
    return ' '.join(sorted(LIVE_OK_EXACT) + [p + '*' for p in LIVE_OK_PREFIXES])


def live_help(path, data=None):
    """True when this route is refused during a live hand (everything that is not on the allow-list)."""
    return not live_ok(path, data)


def plain(value, limit, what):
    """Plain text: control characters and angle brackets refused, spaces collapsed, 1 to `limit` characters."""
    if type(value) is not str:
        raise ValueError(f'{what} must be text')
    text = ' '.join(value.split())
    if not 1 <= len(text) <= limit or any(ord(c) < 32 or ord(c) == 127 or c in '<>' for c in text):
        raise ValueError(f'{what} must be 1 to {limit} characters, without < or >')
    return text


def new_code():
    return ''.join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


def clean_code(value):
    if type(value) is not str:
        return None
    code = value.strip().upper().replace('-', '').replace(' ', '')
    return code if len(code) == CODE_LENGTH and all(c in CODE_ALPHABET for c in code) else None


def auto_action(legal):
    """What the server plays for a player who ran out of time or is away: check when it is free, else fold."""
    return {'kind': 'fold'} if legal['fold'] else {'kind': 'call'}


# ---------------------------------------------------------------- the engine: the ring table with seats that people can hold
class LiveRing(RingTable):
    """The ring game's table for seats that are people or bots. Everything that carries from hand to hand (stacks, the button, bot
    styles and moods) is `RingTable`'s; what changes is who sits where: `human[seat]` marks a person (no agent), `avail[seat]`
    says whether the seat is dealt in this hand, and the seating, the button and the deal skip a seat that is not available."""

    def __init__(self, count, bot_style, seed, samples=40):
        super().__init__('nlhe', count, 0, ['balanced'] * count, BLINDS[0], BLINDS[1], START_BB, 'carry', ringplay.DEFAULT_REBUY_BB, seed,
                         'Seat 1', samples=samples, heads_up=True)
        self.styles = [bot_style] * count
        self.initial = list(self.styles)
        self.setups = [None] * count
        self.moods = {seat: 0 for seat in range(count)} if bot_style == 'tilt' else {}
        self.human = [False] * count
        self.avail = [False] * count
        self.names = [self.bot_name(seat) for seat in range(count)]
        self.stacks = [self.start] * count
        self.before = list(self.stacks)
        self.next_game = 'nlhe'                  # the game of the hand about to be dealt (the table sets it; a rotation changes it)

    def hand_setup(self, button, order):
        """The ring engine's hook, called once the button is known: the game and its blinds for THIS hand. The stacks do not change between games
        (every game's big blind is BLINDS[1]); Short Deck has one blind, the button's, and an ante from everyone."""
        v = VARIANTS[self.next_game]
        self.variant = v
        if v.short:
            self.small, self.big, self.ante = BLINDS[1], BLINDS[1], SHORT_ANTE
        else:
            self.small, self.big, self.ante = BLINDS[0], BLINDS[1], 0

    def _first_available(self):
        return [s for s in range(self.count) if self.avail[s] and self.stacks[s] > 0]

    def order_for(self, button):
        seats = [(button + 1 + i) % self.count for i in range(self.count)]
        listed = [s for s in seats if self.avail[s] and self.stacks[s] > 0]
        return [listed[-1], listed[0]] if len(listed) == 2 else listed

    def _next_button(self):
        if self.hands_dealt == 0 and self.avail[self.button] and self.stacks[self.button] > 0:
            return self.button
        seat = self.button
        for _ in range(self.count):
            seat = (seat + 1) % self.count
            if self.avail[seat] and self.stacks[seat] > 0:
                return seat
        raise RingError('Nobody has chips')

    def _prepare(self):
        if getattr(self, 'prepared', None) is not None:
            return self.prepared
        if len(self._first_available()) < 2:
            raise RingError('At least two seats with chips are needed')
        button = self._next_button()
        self.prepared = (button, self.order_for(button), [])
        return self.prepared

    def _new_session(self, record, viewer, seed):
        return ringplay.RingSession(record, record['players'][0]['name'], self.variant.key, 'fresh', seed)

    def _agent(self, seat):
        return None if self.human[seat] else super()._agent(seat)


# ---------------------------------------------------------------- seats
class Seat:
    """One chair. `kind` is 'empty', 'bot' or 'human'. A human has an account id, a time last heard from, and the counters for the timer
    and for sitting out. `pending` is a person who asked for this bot's chair while its hand is still being played (they sit when it ends)."""

    def __init__(self, n):
        self.n = n
        self.kind = 'empty'
        self.uid = None
        self.sitting_out = False
        self.reason = ''              # why they sit out: 'manual', 'timeouts' or 'away'
        self.timeouts = 0
        self.last_seen = 0.0
        self.leaving = False
        self.pending = None           # {'uid', 'name', 'last_seen'}
        self.joined = 0.0
        self.sit_next = False         # "Sit out next hand": sits out when the hand that is on ends
        self.leave_next = False       # "Leave after this hand"

    def human(self):
        return self.kind == 'human' and not self.leaving


class Finished:
    """Everything a finished hand needs after the next one has been dealt: who sat where, who won, which cards the engine showed, who pressed
    "Show cards", and the window in which they could. The hole cards stay in `hand` (the table's own object); no payload is ever built from here
    except through `LiveTable._cards_of`."""

    def __init__(self, table, now):
        hand, ring = table.hand, table.ring
        s = hand.summary
        self.hand, self.no = hand, ring.hands_dealt
        self.game = hand.variant.key
        self.names = dict(table.hand_names)                 # table seat -> name, as dealt
        self.by_name = dict(table.hand_by_name)
        self.humans = dict(table.hand_humans)               # name -> account id
        self.names_by_uid = {uid: name for name, uid in self.humans.items()}
        self.showdown = bool(s['showdown'])
        pushed = {}
        shown_by_engine = set()
        by_half = {}                                        # Hi-Lo: share of the pot (index into the game's pots) -> the names paid from it
        if self.showdown:                                   # PokerKit's own showing or mucking, in showdown order, and who was paid
            for op in hand.state.operations:
                kind = type(op).__name__
                if kind == 'HoleCardsShowingOrMucking' and op.hole_cards:
                    shown_by_engine.add(hand.names[op.player_index])
                elif kind == 'ChipsPushing':
                    for i, amount in enumerate(op.amounts):
                        if amount:
                            pushed[hand.names[i]] = pushed.get(hand.names[i], 0) + amount
                            by_half.setdefault(op.hand_type_index, set()).add(hand.names[i])
        self.halves = None
        if len(hand.variant.pots) > 1 and None not in by_half and len(by_half) == len(hand.variant.pots):      # a pot split between a high and a low: who took which half
            self.halves = [{'pot': str(label), 'winners': sorted(by_half[i])} for i, label in enumerate(hand.variant.pots)]
        live = [n for n in hand.names if n not in hand.folded]
        self.revealed = (shown_by_engine | set(pushed)) & set(live) if self.showdown else set()
        self.mucked = [n for n in live if self.showdown and n not in self.revealed]
        self.winners = [str(n) for n in s['winners']]
        self.pot = int(s['pot'])
        self.payoffs = {str(k): int(v) for k, v in s['payoffs'].items()}
        self.button = table.hand_names.get(ring.button)
        self.styles = {n: ring.style_label(self.by_name[n]) for n in hand.names if not ring.human[self.by_name[n]]}
        self.size, self.big_blinds = table.n, (ring.small, ring.big)
        self.eligible = {n for n in self.humans if n in live and n not in self.revealed}      # not required to show: may press Show cards
        self.until = now + SHOW_WINDOW
        self.shown = set()                                  # pressed Show cards

    def visible(self):
        return self.revealed | self.shown


class LiveTable:
    """One table: its seats, its hand, its clock, and the one lock around all of it."""

    def __init__(self, tid, name, n, bots, bot_style, timer, listed, owner_uid, owner_name, now, seed=None, delay_seed=None, games=('nlhe',),
                 rotate_every=ROTATE_EVERY):
        self.id, self.name, self.n, self.bots, self.bot_style, self.timer, self.listed = tid, name, n, bots, bot_style, timer, listed
        self.games, self.rotate_every = tuple(games), rotate_every      # one game, or two or more that take turns (the game changes every `rotate_every` hands)
        self.game_index, self.block_hand = 0, 0                         # which game is on and how many of its hands have been dealt in this block
        self.game_now = None                                            # the game block of the hand on the felt (set at the deal)
        self.fin = None                                                 # the finished hand that is still on the felt (a `Finished`)
        self.win = None                                                 # the finished hand whose show-cards window is open
        self.last_shown = []                                            # [{hand, name, cards}] shown on purpose after the most recent hand
        self.hand_log = []                                              # "Hands at this table": public facts only
        self.links = {}                                                 # uid -> {hand number: {'session', 'id'}} of that person's own saved copy
        self.owner_uid, self.owner_name = owner_uid, owner_name
        self.code = new_code()
        self.created = now
        self.cond = threading.Condition(threading.Lock())
        self.ring = LiveRing(n, bot_style, secrets.randbelow(2 ** 40) if seed is None else seed)
        self.rng = Random(secrets.randbits(48) if delay_seed is None else delay_seed)       # the bots' think times
        self.seats = [Seat(i) for i in range(n)]
        self.version = 1
        self.act_floor = 1            # the version at which the current decision opened: an action on an older view is stale
        self.phase = 'idle'           # idle (no hand), hand (being played), between (the last hand is on show until the next deal)
        self.hand = None              # the RingSession of the current or last hand
        self.hand_names = {}          # table seat -> name, as dealt this hand
        self.hand_humans = {}         # name -> account id, as dealt (a person who leaves still gets the hand saved)
        self.hand_by_name = {}        # name -> table seat
        self.live_uids = frozenset()  # accounts dealt into a hand that is not over (read without the lock by the study-tool guard)
        self.log = []
        self.logged = 0
        self.deadline = None          # when the human to act runs out of time
        self.bot_due = None           # when the bot to act acts
        self.next_deal_at = None
        self.saves = []               # finished hands waiting to be written into each person's own record
        self.banned = set()
        self.left = set()             # people whose "Leave after this hand" has been carried out (a poll still in flight is told so, not answered 404)
        self.closed = None            # the reason, once closed
        self.wait_hook = None         # tests: called (under the lock) each time a poller starts waiting
        self.last_actor = None
        for seat in range(n):
            self._make_bot(seat) if bots else self._make_empty(seat)
        self.owner_seat = self._sit(owner_uid, owner_name, now, 0)

    # ---- seats ----
    def _unique(self, base, seat):
        taken = {n.lower() for i, n in enumerate(self.ring.names) if i != seat}
        name, k = base, 2
        while name.lower() in taken:
            name = f'{base[:NAME_MAX - 4]} ({k})'
            k += 1
        return name

    def _stack_to(self, seat, value):
        """Set a chair's chips. A chair that is not in the hand being played has its own books: the chips that appear or go are not the hand's, so the
        hand's opening total moves with them (the table checks that chips are conserved when a hand ends)."""
        ring = self.ring
        if self.phase == 'hand':
            ring.before[seat] += value - ring.stacks[seat]
        ring.stacks[seat] = value

    def _make_bot(self, seat):
        s = self.seats[seat]
        s.kind, s.uid, s.sitting_out, s.reason, s.timeouts, s.leaving, s.pending = 'bot', None, False, '', 0, False, None
        s.sit_next = s.leave_next = False
        self.ring.human[seat] = False
        self.ring.names[seat] = self.ring.bot_name(seat)
        self._stack_to(seat, self.ring.start)

    def _make_empty(self, seat):
        s = self.seats[seat]
        s.kind, s.uid, s.sitting_out, s.reason, s.timeouts, s.leaving, s.pending = 'empty', None, False, '', 0, False, None
        s.sit_next = s.leave_next = False
        self.ring.human[seat] = False
        self.ring.names[seat] = f'Empty seat {seat + 1}'
        self._stack_to(seat, 0)

    def _sit(self, uid, name, now, seat):
        s = self.seats[seat]
        s.kind, s.uid, s.sitting_out, s.reason, s.timeouts, s.leaving, s.pending = 'human', uid, False, '', 0, False, None
        s.sit_next = s.leave_next = False
        s.last_seen = s.joined = now
        self.left.discard(uid)
        self.ring.human[seat] = True
        self.ring.names[seat] = self._unique(name, seat)
        self._stack_to(seat, self.ring.start)
        return seat

    def humans(self):
        return [s for s in self.seats if s.human()]

    def find(self, uid):
        """(seat, waiting): the seat this account holds or has asked for; None when it has none (someone who left is not a member)."""
        for s in self.seats:
            if s.human() and s.uid == uid:
                return s, False
            if s.pending is not None and s.pending['uid'] == uid:
                return s, True
        return None, False

    def has_member(self, uid):
        with self.cond:
            return self.find(uid)[0] is not None

    def human_count(self):
        return len(self.humans()) + sum(1 for s in self.seats if s.pending is not None)

    def in_hand(self, seat):
        return self.phase == 'hand' and seat in self.hand_names

    def seat_open(self):
        """The seat a new person would take: an empty one, else a bot's. None when every seat is a person's."""
        for kind in ('empty', 'bot'):
            for s in self.seats:
                if s.kind == kind and s.pending is None:
                    return s
        return None

    def free_seats(self):
        """The chairs a new person may take, for the seat picker: [{seat, kind}] (an empty chair, or a bot's)."""
        return [{'seat': s.n, 'kind': s.kind} for s in self.seats if s.kind in ('empty', 'bot') and s.pending is None]

    def join(self, uid, name, now, seat=None):
        if uid in self.banned:
            raise ValueError(NO_TABLE)
        held, _ = self.find(uid)
        if held is not None:
            return held
        if seat is None:
            free = self.seat_open()
        else:
            if type(seat) is not int or isinstance(seat, bool) or not 0 <= seat < self.n:
                raise QuotaError('Pick one of the free seats.', 400, code='seat')
            free = self.seats[seat]
            if free.kind not in ('empty', 'bot') or free.pending is not None:
                raise QuotaError('That seat is taken. Pick another.', 409, code='seat')
        if free is None:
            raise QuotaError('That table is full.', 409, code='full')
        if free.kind == 'bot' and self.in_hand(free.n):
            free.pending = {'uid': uid, 'name': name, 'last_seen': now}       # the bot finishes its hand; the person sits when it is over
        else:
            self._sit(uid, name, now, free.n)
        self._changed()
        return free

    def _apply_pending(self, now):
        for s in self.seats:
            if s.pending is not None and not self.in_hand(s.n):
                p = s.pending
                s.pending = None
                self._sit(p['uid'], p['name'], p['last_seen'], s.n)

    def leave(self, uid, now, removed=False, planned=False):
        """Give the seat up. Mid-hand the person is folded when it is their turn and the chair is cleared at the next deal."""
        seat, waiting = self.find(uid)
        if seat is None:
            return False
        if removed:
            self.banned.add(uid)
        elif planned:                                  # "Leave after this hand": the page still has a poll in flight, and is told so rather than answered 404
            self.left.add(uid)
        if waiting:
            seat.pending = None
        elif self.in_hand(seat.n):
            seat.leaving = True
            self._auto_turn(now)
        else:
            self._vacate(seat.n)
        self._changed()
        return True

    def _vacate(self, seat):
        self._make_bot(seat) if self.bots else self._make_empty(seat)

    def housekeeping(self, now):
        """Between hands only: leavers go, waiting people sit, bots under 40 big blinds are topped up, a person with no chips is left out."""
        waiting = set(self.win.eligible) if self.win is not None else set()          # seats that may still press Show cards
        for s in self.seats:
            if s.leaving:
                self._vacate(s.n)
            elif s.kind == 'human' and s.sit_next:                       # "Sit out next hand": out of the hand about to be dealt
                s.sit_next, s.sitting_out, s.reason = False, True, 'manual'
            if s.kind == 'human' and s.leave_next:
                if self.ring.names[s.n] in waiting:                      # a seat that may still press Show cards goes when that window closes
                    s.sitting_out, s.reason = True, 'manual'
                else:
                    self.leave(s.uid, now, planned=True)
        self._apply_pending(now)
        bots = [s.n for s in self.seats if s.kind == 'bot']
        self.ring.top_up([b for b in bots if self.ring.stacks[b] < self.ring.rebuy_level()])

    # ---- changes and the lock ----
    def _changed(self):
        self.version += 1
        self.cond.notify_all()

    def touch(self, uid, now):
        seat, waiting = self.find(uid)
        if seat is None:
            return
        if waiting:
            seat.pending['last_seen'] = now
            return
        seat.last_seen = now
        if seat.sitting_out and seat.reason == 'away':        # coming back after a lost connection needs no button; a manual or timeout sit-out does
            seat.sitting_out, seat.reason, seat.timeouts = False, '', 0
            self._changed()

    # ---- a hand ----
    def eligible(self):
        humans = [s for s in self.seats if s.human() and not s.sitting_out and self.ring.stacks[s.n] > 0]
        others = [s for s in self.seats if s.kind == 'bot']
        return bool(humans) and len(humans) + len(others) >= 2

    def _deal(self, now):
        self.housekeeping(now)
        ring = self.ring
        for s in self.seats:
            ring.avail[s.n] = s.kind == 'bot' or (s.human() and not s.sitting_out)
        if not self.eligible():
            self.phase = 'idle'
            self.next_deal_at = None
            return False
        ring.top_up([s.n for s in self.seats if s.kind == 'bot' and ring.stacks[s.n] <= 0])
        index, block_hand = self._next_slot()
        ring.next_game = self.games[index]
        try:
            ring.deal()
        except RingError:
            self.phase = 'idle'
            return False
        self.game_index, self.block_hand = index, block_hand
        self.fin = None
        self.game_now = self._game_block()
        self.hand = ring.session
        self.hand_names = {seat: ring.names[seat] for seat in ring.order}
        self.hand_by_name = {name: seat for seat, name in self.hand_names.items()}
        self.hand_humans = {self.hand_names[s.n]: s.uid for s in self.seats if s.human() and s.n in self.hand_names}
        self.live_uids = frozenset(self.hand_humans.values())
        self.phase, self.next_deal_at, self.log, self.logged, self.last_actor = 'hand', None, [], 0, None
        self._log_new()
        self._changed()
        self._arm(now)
        self._auto_turn(now)
        return True

    def _log_new(self):
        frames = self.hand.frames
        for frame in frames[self.logged:]:
            if frame and frame.get('note'):
                self.log.append(frame['note'])
        self.logged = len(frames)
        del self.log[:-LOG_LINES]

    def _note(self, text):
        self.log.append(text)
        del self.log[:-LOG_LINES]

    def _actor(self):
        """(table seat, PokerKit seat) of the player to act, or None."""
        hand = self.hand
        if self.phase != 'hand' or hand is None or hand.terminal:
            return None
        pk = hand.to_act
        return self.hand_by_name[hand.names[pk]], pk

    def _arm(self, now):
        """Open the decision of whoever is to act now: a person gets the action timer, a bot a short think."""
        self.deadline = self.bot_due = None
        actor = self._actor()
        if actor is None:
            return
        self.act_floor = self.version
        s = self.seats[actor[0]]
        if s.kind == 'human':
            self.deadline = now + self.timer
        else:
            self.bot_due = now + BOT_DELAY[0] + self.rng.random() * (BOT_DELAY[1] - BOT_DELAY[0])

    def _play(self, tseat, action, now):
        hand = self.hand
        hand.act(hand.seat_of[self.hand_names[tseat]], action)
        self.last_actor = tseat
        self._log_new()
        if hand.terminal:
            self._finish(now)
        else:
            self._changed()
            self._arm(now)

    def _finish(self, now):
        ring = self.ring
        ring.settle()
        self.close_window(now)                                    # an earlier hand's window never outlives the next hand's end
        fin = self.fin = Finished(self, now)
        self.last_shown = []
        self._log_hand(fin)
        if fin.eligible:
            self.win = fin                                        # the saves wait for the window to close: a pressed Show cards is part of everyone's record
        else:
            self._queue_saves(fin)
        self.live_uids = frozenset()
        self.phase, self.deadline, self.bot_due = 'between', None, None
        self.next_deal_at = now + DEAL_DELAY
        self._changed()

    def close_window(self, now):
        """The show-cards window is over (or the table is ending): the hand is saved for everyone as it was shown."""
        fin, self.win = self.win, None
        if fin is None:
            return
        self._queue_saves(fin)
        for s in self.seats:
            if s.kind == 'human' and s.leave_next and self.ring.names[s.n] in fin.eligible and not self.in_hand(s.n):
                self.leave(s.uid, now, planned=True)
        self._changed()

    def _next_slot(self):
        """(index of the game, hands dealt in its block including the one about to be dealt). A rotation moves on after `rotate_every` hands."""
        index, done = self.game_index, self.block_hand
        if len(self.games) > 1 and done >= self.rotate_every:
            index, done = (index + 1) % len(self.games), 0
        return index, done + 1

    def _game_block(self):
        """The game of the hand just dealt, and the rotation line: 'PLO · hand 3 of 6 · next: Short Deck'."""
        key = self.games[self.game_index]
        out = {'key': key, 'name': GAME_NAMES[key], 'short': GAME_SHORT[key], 'hole_cards': VARIANTS[key].hole_cards,
               'structure': VARIANTS[key].structure, 'rotation': None}
        if len(self.games) > 1:
            nxt = GAME_SHORT[self.games[(self.game_index + 1) % len(self.games)]]
            hand_in_block = self.block_hand
            out['rotation'] = {'games': [GAME_SHORT[g] for g in self.games], 'every': self.rotate_every, 'hand': hand_in_block, 'of': self.rotate_every,
                               'next': nxt, 'line': f'{GAME_SHORT[key]} · hand {hand_in_block} of {self.rotate_every} · next: {nxt}'}
        return out

    def _log_hand(self, fin):
        self.hand_log.append({'hand': fin.no, 'game': fin.game, 'game_name': GAME_NAMES[fin.game], 'winners': list(fin.winners), 'pot': fin.pot})
        del self.hand_log[:-TABLE_LOG_KEPT]

    def _auto_turn(self, now):
        """A person who is sitting out or has left plays check/fold as soon as it is their turn."""
        for _ in range(12):
            actor = self._actor()
            if actor is None:
                return
            s = self.seats[actor[0]]
            if s.kind == 'human' and (s.sitting_out or s.leaving):
                self._play(actor[0], auto_action(self.hand.legal()), now)
            else:
                return

    def tick(self, now):
        """Everything that is due at `now`: away limits, a person's timer, a bot's turn, the next deal. True when the table changed."""
        before = self.version
        if self.win is not None and now >= self.win.until:
            self.close_window(now)
        for s in self.seats:
            if s.kind == 'human' and not s.leaving:
                away = now - s.last_seen
                if away >= AWAY_RELEASE:
                    self.leave(s.uid, now)
                elif away >= AWAY_SIT and not s.sitting_out:
                    s.sitting_out, s.reason = True, 'away'
                    self._changed()
                    self._auto_turn(now)
            if s.pending is not None and now - s.pending['last_seen'] >= AWAY_RELEASE:
                s.pending = None
                self._changed()
        for _ in range(80):
            progressed = False
            if self.phase == 'hand':
                actor = self._actor()
                if actor is not None:
                    seat = self.seats[actor[0]]
                    if seat.kind == 'bot' and self.bot_due is not None and now >= self.bot_due:
                        self._bot_turn(actor, now)
                        progressed = True
                    elif seat.kind == 'human' and self.deadline is not None and now >= self.deadline:
                        self._timeout(seat, actor[0], now)
                        progressed = True
            elif self.phase == 'between':
                if self.next_deal_at is not None and now >= self.next_deal_at:
                    progressed = self._deal(now)
            elif self.phase == 'idle' and self.eligible():
                progressed = self._deal(now)
            if not progressed:
                break
        return self.version != before

    def _bot_turn(self, actor, now):
        tseat, pk = actor
        hand, ring = self.hand, self.ring
        try:
            action = ring.agents[pk].act(hand, pk, ring.rngs[pk])
            hand.act(pk, action)
        except Exception:
            LOG.warning('a bot action failed; it checks or folds instead', exc_info=True)
            hand.act(pk, auto_action(hand.legal()))
        self.last_actor = tseat
        self._log_new()
        if hand.terminal:
            self._finish(now)
        else:
            self._changed()
            self._arm(now)
        self._auto_turn(now)

    def _timeout(self, seat, tseat, now):
        seat.timeouts += 1
        self._note(f'{self.ring.names[tseat]} ran out of time')
        if seat.timeouts >= TIMEOUTS_OUT:
            seat.sitting_out, seat.reason = True, 'timeouts'
        self._play(tseat, auto_action(self.hand.legal()), now)
        self._auto_turn(now)

    # ---- what a person does ----
    def act(self, uid, hand_no, version, action, now):
        seat, waiting = self.find(uid)
        if seat is None or waiting:
            raise ValueError(NO_TABLE)
        self.tick(now)
        if type(hand_no) is not int or type(version) is not int or isinstance(hand_no, bool) or isinstance(version, bool):
            raise ValueError('hand and version must be whole numbers')
        if hand_no != self.ring.hands_dealt:
            raise QuotaError('That hand is over. Look at the table again.', 409, code='stale')
        if self.phase != 'hand':
            raise QuotaError('No hand is being played right now.', 409, code='stale')
        if version > self.version or version < self.act_floor:
            raise QuotaError('The table has moved on since you looked. Look at it again.', 409, code='stale')
        actor = self._actor()
        if actor is None or actor[0] != seat.n:
            raise QuotaError('It is not your turn.', 409, code='turn')
        if seat.sitting_out:
            raise QuotaError('You are sitting out. Press I\'m back to play.', 409, code='sitting-out')
        if type(action) is not dict or action.get('kind') not in ('fold', 'call', 'raise'):
            raise ValueError('The action must be fold, call or raise')
        clean = {'kind': action['kind']}
        if action['kind'] == 'raise':
            to = action.get('to')
            if type(to) is not int or isinstance(to, bool):
                raise ValueError('A raise needs a whole number to raise to')
            clean['to'] = to
        self._play(seat.n, clean, now)           # an illegal action raises here and changes nothing
        seat.timeouts = 0
        seat.last_seen = now
        self._auto_turn(now)

    def sit_out(self, uid, now):
        seat, waiting = self.find(uid)
        if seat is None:
            raise ValueError(NO_TABLE)
        if waiting:
            return
        seat.sit_next = False
        if not seat.sitting_out:
            seat.sitting_out, seat.reason = True, 'manual'
            self._changed()
            self._auto_turn(now)

    def back(self, uid, now):
        seat, waiting = self.find(uid)
        if seat is None:
            raise ValueError(NO_TABLE)
        seat.sit_next = False
        if not waiting and seat.sitting_out:
            seat.sitting_out, seat.reason, seat.timeouts = False, '', 0
            seat.last_seen = now
            self._changed()

    def sit_next(self, uid, on, now):
        """"Sit out next hand": while a hand that the person is in is on, a mark that sits them out when it ends (and can be taken back); otherwise
        the next hand is the next deal, so they sit out now."""
        seat, waiting = self.find(uid)
        if seat is None:
            raise ValueError(NO_TABLE)
        if type(on) is not bool:
            raise ValueError('on must be true or false')
        if waiting:
            return
        if on and not self.in_hand(seat.n):
            self.sit_out(uid, now)
            return
        if seat.sit_next != on:
            seat.sit_next = on
            self._changed()

    def leave_next(self, uid, on, now):
        """"Leave after this hand": a mark that gives the seat up when the hand that is on ends (and can be taken back). Between hands: leave now,
        unless the person still has Show cards open (they leave when that window closes)."""
        seat, waiting = self.find(uid)
        if seat is None:
            raise ValueError(NO_TABLE)
        if type(on) is not bool:
            raise ValueError('on must be true or false')
        if waiting:
            return
        if on and not self.in_hand(seat.n) and not (self.win is not None and self.ring.names[seat.n] in self.win.eligible):
            self.leave(uid, now)
            return
        if seat.leave_next != on:
            seat.leave_next = on
            self._changed()

    def show(self, uid, hand_no, now):
        """"Show cards": a player who was not required to show reveals their hole cards for that hand, inside the window. Nothing is revealed otherwise."""
        seat, waiting = self.find(uid)
        if seat is None or waiting:
            raise ValueError(NO_TABLE)
        self.tick(now)
        if type(hand_no) is not int or isinstance(hand_no, bool):
            raise ValueError('hand must be a whole number')
        win = self.win
        if win is None or win.no != hand_no:
            raise QuotaError('The time to show your cards is over.', 409, code='stale')
        name = win.names_by_uid.get(uid)
        if name is None or name not in win.eligible:
            raise QuotaError('You have nothing to show for that hand.', 409, code='show')
        if name not in win.shown:
            win.shown.add(name)
            self.last_shown = [e for e in self.last_shown if e['name'] != name]
            self.last_shown.append({'hand': win.no, 'name': name, 'cards': [repr(c) for c in win.hand.holes[win.hand.seat_of[name]]]})
            self._note(f'{name} shows {" ".join(self.last_shown[-1]["cards"])}')
            self._changed()

    def configure(self, uid, data, now):
        """The owner changes the action timer or bots on/off. Between hands only (never while a hand is being played)."""
        if uid != self.owner_uid:
            raise QuotaError('Only the host can do that.', 403, code='owner')
        timer, bots = data.get('timer'), data.get('bots')
        if timer is None and bots is None:
            raise ValueError('Change the timer or the bots')
        if self.phase == 'hand':
            raise QuotaError('That can be changed between hands, not while a hand is being played.', 409, code='between')
        if timer is not None and (type(timer) is not int or isinstance(timer, bool) or timer not in TIMERS):
            raise ValueError('The action timer is ' + ', '.join(map(str, TIMERS[:-1])) + ' or ' + str(TIMERS[-1]) + ' seconds')
        if bots is not None and type(bots) is not bool:
            raise ValueError('bots must be on or off')
        if timer is not None:
            self.timer = timer
        if bots is not None and bots != self.bots:
            self._apply_pending(now)                          # a person waiting for a bot's chair sits before the chairs change
            self.bots = bots
            for s in self.seats:
                if bots and s.kind == 'empty':
                    self._make_bot(s.n)
                elif not bots and s.kind == 'bot' and s.pending is None:
                    self._make_empty(s.n)
        self._changed()

    def rebuy(self, uid):
        seat, waiting = self.find(uid)
        if seat is None or waiting:
            raise ValueError(NO_TABLE)
        if self.in_hand(seat.n):
            raise ValueError('Wait until the hand is over to rebuy.')
        ring = self.ring
        if ring.stacks[seat.n] >= ring.start:
            raise ValueError('Your stack is already full.')
        was = ring.stacks[seat.n]
        ring.top_up([seat.n])
        if self.phase == 'hand':                      # a hand is on and this person is not in it: the chips they add are not part of that hand's books
            ring.before[seat.n] += ring.stacks[seat.n] - was
        self._changed()
        return {'stack': ring.stacks[seat.n]}

    # ---- saving ----
    def _queue_saves(self, fin):
        """The finished hand for each person who was dealt in, as a record of THEIR hand: their own cards, and the cards of anyone shown down or
        who pressed Show cards; no other seat's cards. A player who reached a showdown and mucked has no cards in anyone else's record: it
        carries a `mucked` marker instead (never stand-in cards: hands.replay settles the pots without showing them). (The table's seed is not
        part of it either: it would give the deck away.)"""
        hand, ring = fin.hand, self.ring
        names = list(hand.names)
        visible = fin.visible()
        for name, uid in fin.humans.items():
            record = hand.to_record(f'{hand.variant.name}, {len(names)} players at a private table', 'Played at a private table')
            mucked = []
            for p in record['players']:
                if p['name'] != name and p['name'] not in visible:
                    p['cards'] = []
                    if fin.showdown and p['name'] not in hand.folded:
                        mucked.append(p['name'])
            if mucked:
                record['mucked'] = mucked
            if fin.shown:
                record['shown'] = sorted(fin.shown)
            meta = {'kind': 'play', 'hero': name, 'opponent': {'key': 'private-table', 'label': 'Private table'}, 'seat': hand.seat_of[name],
                    'table': {'size': fin.size, 'hand': fin.no, 'stack_mode': 'play chips', 'button': fin.button, 'clock': None,
                              'styles': dict(fin.styles), 'setups': {}, 'setup_changes': []}}
            self.saves.append({'uid': uid, 'record': record, 'meta': meta, 'payoffs': dict(fin.payoffs), 'hand': fin.no})

    def take_saves(self):
        with self.cond:
            out, self.saves = self.saves, []
        return out

    def note_link(self, uid, hand_no, session, hand_id):
        """The service tells the table where one person's own copy of a hand was stored (their link in "Hands at this table")."""
        with self.cond:
            self.links.setdefault(uid, {})[hand_no] = {'session': str(session), 'id': str(hand_id)}

    def table_log(self, uid):
        """"Hands at this table": public facts about each hand (number, game, who won, the pot) and, for the asking person only, the link to their own saved copy."""
        mine, waiting = self.find(uid)
        if mine is None:
            raise ValueError(NO_TABLE)
        own = self.links.get(uid, {})
        return {'hands': [{'hand': int(e['hand']), 'game': str(e['game']), 'game_name': str(e['game_name']), 'winners': [str(n) for n in e['winners']],
                           'pot': int(e['pot']), 'link': dict(own[e['hand']]) if e['hand'] in own else None} for e in reversed(self.hand_log)]}

    # ---- what a person is shown: an explicit allow-list ----
    def _cards_of(self, viewer, tseat):
        """THE place a hole card can enter a payload. Your own seat: your cards. Another seat: its cards only when the hand ended in a showdown and
        the engine showed that seat (it won a share of a pot, or the rules made it show), or when that player pressed Show cards. A folded or
        mucked hand is never sent to anyone but its owner. Everything else: None."""
        hand, fin = self.hand, self.fin
        name = self.hand_names.get(tseat)
        if hand is None or name is None:
            return None
        if tseat == viewer or (fin is not None and fin.hand is hand and name in fin.visible()):
            return [repr(c) for c in hand.holes[hand.seat_of[name]]]
        return None

    @staticmethod
    def _legal(legal):
        """The decision offered to the person to act, copied field by field."""
        if legal is None or legal.get('kind') != 'bet':
            return None
        raise_ = legal.get('raise')
        return {'kind': 'bet', 'fold': bool(legal['fold']), 'call': int(legal['call']),
                'raise': None if raise_ is None else {'min': int(raise_['min']), 'max': int(raise_['max']), 'verb': str(raise_['verb']),
                                                      'step': int(raise_['step']),
                                                      'presets': [{'label': str(p['label']), 'to': int(p['to'])} for p in raise_['presets']]}}

    def _result(self):
        """How the finished hand ended, copied field by field. The hands of a seat that did not show are not in it (only that it mucked)."""
        hand, fin = self.hand, self.fin
        if hand is None or fin is None or fin.hand is not hand or not hand.terminal or hand.summary is None:
            return None
        s, visible = hand.summary, fin.visible()
        out = {'payoffs': {str(k): int(v) for k, v in s['payoffs'].items()}, 'winners': [str(n) for n in s['winners']], 'showdown': bool(s['showdown']),
               'pot': int(s['pot']), 'pots': [str(p) for p in s['pots']], 'game': str(fin.game),
               'hands': [{'name': str(h['name']), 'hands': [{'label': str(m['label']), 'cards': [str(c) for c in m['cards']], 'detail': str(m['detail'])}
                                                            if m is not None else {'label': str(s['pots'][i]), 'cards': [], 'detail': 'No qualifying hand'}
                                                            for i, m in enumerate(h['hands'])]} for h in s['hands'] if h['name'] in visible],
               'mucked': [str(n) for n in fin.mucked if n not in fin.shown], 'shown_by_choice': sorted(str(n) for n in fin.shown)}
        out['halves'] = None
        if fin.halves:                           # a split pot (Hi-Lo): who took which half (a winner has shown: the engine makes it)
            out['halves'] = [{'pot': str(h['pot']), 'winners': [str(n) for n in h['winners'] if n in visible]} for h in fin.halves]
        every = [set(h['winners']) for h in fin.halves or []]
        out['scoop'] = str(next(iter(every[0]))) if every and all(len(w) == 1 and w == every[0] for w in every) else None
        return out

    def _show_offer(self, uid, now):
        """The Show cards button of this person, while the window of their last hand is open (it outlives the next deal); None otherwise."""
        win = self.win
        if win is None:
            return None
        name = win.names_by_uid.get(uid)
        if name is None or name not in win.eligible:
            return None
        return {'hand': int(win.no), 'ms_left': max(0, int((win.until - now) * 1000)), 'total_ms': int(SHOW_WINDOW * 1000), 'pressed': name in win.shown}

    def view(self, uid, now):
        """The table as this account may see it. Raises ValueError for someone who is not at it."""
        ring, hand = self.ring, self.hand
        mine, waiting = self.find(uid)
        if mine is None:
            raise ValueError(NO_TABLE)
        me = mine.n
        frame = hand.frames[-1] if hand is not None and hand.frames else None
        by_name = {p['name']: p for p in frame['players']} if frame else {}
        actor = self._actor()
        holes = hand.variant.hole_cards if hand is not None else 2
        seats = []
        for s in self.seats:
            t = s.n
            name = ring.names[t]
            dealt = t in self.hand_names and hand is not None
            fp = by_name.get(self.hand_names[t]) if dealt else None
            cards = self._cards_of(me, t) if dealt and not waiting else (self._cards_of(-1, t) if dealt else None)
            folded = bool(fp and fp['folded'])
            seats.append({'seat': t, 'kind': 'you' if t == me and not waiting else s.kind, 'name': name if s.kind != 'empty' else '',
                          'stack': int(fp['stack'] if fp else ring.stacks[t]), 'bet': int(fp['bet']) if fp else 0,
                          'in_hand': bool(dealt), 'folded': folded, 'allin': bool(fp and fp['allin']),
                          'sitting_out': bool(s.sitting_out), 'leaving': bool(s.leaving), 'reserved': s.pending is not None,
                          'button': bool(hand is not None and t == ring.button and ring.hands_dealt > 0),
                          'position': str(fp['position']) if fp else '', 'cards': cards,
                          'count': holes if dealt and not folded else 0, 'to_act': bool(actor and actor[0] == t)})
        turn = None
        if actor is not None:
            human = self.seats[actor[0]].kind == 'human'
            turn = {'seat': actor[0], 'name': ring.names[actor[0]], 'human': human,
                    'ms_left': max(0, int((self.deadline - now) * 1000)) if human and self.deadline is not None else None,
                    'total_ms': self.timer * 1000 if human else None}
        my_turn = bool(actor and actor[0] == me and not waiting and not mine.sitting_out)
        you = {'seat': me, 'name': ring.names[me], 'waiting': bool(waiting), 'sitting_out': bool(mine.sitting_out), 'sit_reason': mine.reason,
               'timeouts': mine.timeouts, 'stack': int(ring.stacks[me]) if not waiting else 0, 'owner': uid == self.owner_uid,
               'hole': (self._cards_of(me, me) or []) if not waiting else [], 'to_act': my_turn,
               'legal': self._legal(hand.legal()) if my_turn else None,
               'can_rebuy': bool(not waiting and not self.in_hand(me) and ring.stacks[me] < ring.start),
               'sit_next': bool(mine.sit_next and not waiting), 'leave_next': bool(mine.leave_next and not waiting),
               'show': self._show_offer(uid, now) if not waiting else None}
        game = self.game_now or self._upcoming_game()
        state = {'id': self.id, 'name': self.name, 'version': self.version, 'hand': ring.hands_dealt, 'phase': self.phase,
                 'seats_total': self.n, 'blinds': list(BLINDS), 'timer': self.timer, 'bots': self.bots, 'bot_style': table_agents.style_label(self.bot_style),
                 'listed': self.listed, 'owner': uid == self.owner_uid, 'code': self.code if uid == self.owner_uid else None,
                 'game': game, 'games': [str(g) for g in self.games], 'hole_cards': int(game['hole_cards']),
                 'can_configure': bool(uid == self.owner_uid and self.phase != 'hand'),
                 'you': you, 'seats': seats, 'turn': turn, 'button': ring.button if ring.hands_dealt else None,
                 'board': [str(c) for c in frame['board']] if frame else [], 'street': str(frame['street']) if frame else '',
                 'pot': int(frame['pot']) if frame else 0, 'log': list(self.log), 'result': self._result(),
                 'last_shown': [{'hand': int(e['hand']), 'name': str(e['name']), 'cards': [str(c) for c in e['cards']]} for e in self.last_shown],
                 'log_count': len(self.hand_log),
                 'next_deal_in': round(max(0.0, self.next_deal_at - now), 1) if self.phase in ('idle', 'between') and self.next_deal_at is not None else None,
                 'sitting_out_note': 'You are sitting out: the table checks or folds for you until you press I\'m back.' if mine.sitting_out and not waiting else '',
                 'note': FAIR_PLAY}
        players = []
        if frame is not None:
            for p in frame['players']:
                t = self.hand_by_name[p['name']]
                players.append({'name': str(p['name']), 'label': str(p['name']), 'seat': t, 'position': str(p['position']), 'stack': int(p['stack']),
                                'bet': int(p['bet']), 'cards': self._cards_of(me, t) if not waiting else self._cards_of(-1, t),
                                'count': 0 if p['folded'] else holes, 'folded': bool(p['folded']), 'allin': bool(p['allin'])})
            state['frame'] = {'note': str(frame['note']), 'street': str(frame['street']), 'board': [str(c) for c in frame['board']], 'pot': int(frame['pot']),
                              'players': players, 'actor': frame['actor'] if isinstance(frame.get('actor'), int) else None, 'equity': None,
                              'result': self._result()}
        else:
            state['frame'] = None
        return state

    def _upcoming_game(self):
        key = self.games[self.game_index]
        out = {'key': key, 'name': GAME_NAMES[key], 'short': GAME_SHORT[key], 'hole_cards': VARIANTS[key].hole_cards,
               'structure': VARIANTS[key].structure, 'rotation': None}
        if len(self.games) > 1:
            out['rotation'] = {'games': [GAME_SHORT[g] for g in self.games], 'every': self.rotate_every, 'hand': 0, 'of': self.rotate_every,
                               'next': GAME_SHORT[key], 'line': 'Rotation: ' + ', '.join(GAME_SHORT[g] for g in self.games) + f' · every {self.rotate_every} hands'}
        return out

    def listing(self):
        return {'id': self.id, 'name': self.name, 'seats': self.n, 'humans': len(self.humans()), 'bots': self.bots,
                'bot_style': table_agents.style_label(self.bot_style), 'timer': self.timer, 'listed': self.listed, 'hands': self.ring.hands_dealt,
                'host': self.owner_name, 'open_seats': sum(1 for s in self.seats if s.kind != 'human' and s.pending is None) if self.seat_open() else 0,
                'free_seats': self.free_seats(), 'game': self.game_label(), 'games': list(self.games), 'rotation': len(self.games) > 1,
                'rotate_every': self.rotate_every if len(self.games) > 1 else None}

    def game_label(self):
        return 'Rotation: ' + ', '.join(GAME_SHORT[g] for g in self.games) if len(self.games) > 1 else GAME_NAMES[self.games[0]]

    def poll(self, uid, since, wait, now_fn):
        """The view for `uid`, at once when the table's version differs from `since`, else after up to `wait` seconds (real time) for a change.
        The wait is on the condition, which lets go of the table's lock: nothing else is held while a poller waits."""
        with self.cond:
            now = now_fn()
            self.touch(uid, now)
            self.tick(now)
            end = time.monotonic() + wait
            while since is not None and since == self.version and not self.closed and wait > 0:
                left = end - time.monotonic()
                if left <= 0:
                    break
                if self.wait_hook is not None:
                    self.wait_hook()
                self.cond.wait(min(left, 0.25))
                now = now_fn()
                self.touch(uid, now)
                self.tick(now)
            if self.closed:
                raise ValueError(NO_TABLE)
            return self.view(uid, now)


# ---------------------------------------------------------------- the service: the tables of the site, and the routes
class TableService:
    def __init__(self, guard, clock=time.monotonic, thread=True):
        self.g = guard
        self.clock = clock
        self.limits = dict(quota.TABLE_LIMITS)
        self.lock = threading.RLock()                 # the registry only: never held while a table's lock is waited on, and a table never takes it
        self.tables = OrderedDict()                   # id -> LiveTable
        self.closed = OrderedDict()                   # id -> {'members': set of uids, 'reason': text} (so a poll learns it ended)
        self.polls = {}                               # uid -> open long-polls
        self.polls_total = 0
        self.sessions = {}                            # (table id, uid) -> the played-hands session id of that person's sitting
        self.codes = quota.Backoff(free=self.limits['wrong_codes_free'], base=2.0, cap=300.0)
        self.stop_event = threading.Event()
        self.thread = None
        if thread:
            self.start()

    # ---- the scheduler thread: it only calls tick() ----
    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, daemon=True, name='tables')
            self.thread.start()

    def _loop(self):
        while not self.stop_event.wait(0.2):
            try:
                self.tick()
            except Exception:
                LOG.exception('tables tick')

    def stop(self):
        self.stop_event.set()
        for table in self._all():
            with table.cond:
                table.closed = table.closed or 'The server is stopping.'
                table.cond.notify_all()

    def _all(self):
        with self.lock:
            return list(self.tables.values())

    def tick(self, now=None):
        now = self.clock() if now is None else now
        for table in self._all():
            with table.cond:
                table.tick(now)
                empty = table.human_count() == 0
            self._flush(table)
            if empty:
                self.close(table.id, 'Everyone has left this table.')

    # ---- looking up ----
    def _visible(self, table, uid):
        return table.listed or table.owner_uid == uid or table.has_member(uid)

    def _need(self, uid, data):
        tid = data.get('id')
        if type(tid) is not str:
            raise QuotaError(NO_TABLE, 404, code='table')
        with self.lock:
            table = self.tables.get(tid)
        if table is None or not table.has_member(uid):
            raise QuotaError(NO_TABLE, 404, code='table')
        return table

    def in_live_hand(self, uid):
        """True when this account is dealt into a hand that is not over. Read without any lock (the sets are replaced whole)."""
        return any(uid in t.live_uids for t in self._all())

    def seated_count(self, uid):
        return sum(1 for t in self._all() if t.has_member(uid))

    # ---- routes (POST) ----
    def route(self, ctx, name, data):
        user = ctx.user
        if user['readonly']:
            raise QuotaError(self.g.read_only_message(ctx), 403, code='read-only')
        uid, now = user['id'], self.clock()
        if name == 'list':
            return self.lobby(uid)
        if name == 'mine':
            return self.mine(uid)
        if name == 'create':
            return self.create(user, data, now)
        if name == 'peek':
            return self.peek(user, data)
        if name == 'join':
            return self.join(user, data, now)
        table = self._need(uid, data)
        try:
            with table.cond:
                table.touch(uid, now)
                if name == 'act':
                    table.act(uid, data.get('hand'), data.get('version'), data.get('action'), now)
                    out = {'ok': True, 'version': table.version}
                elif name == 'sitout':
                    table.sit_out(uid, now)
                    out = {'ok': True, 'version': table.version}
                elif name == 'sitnext':
                    table.sit_next(uid, data.get('on', True), now)
                    out = {'ok': True, 'version': table.version}
                elif name == 'leavenext':
                    table.leave_next(uid, data.get('on', True), now)
                    out = {'ok': True, 'version': table.version}
                elif name == 'show':
                    table.show(uid, data.get('hand'), now)
                    out = {'ok': True, 'version': table.version}
                elif name == 'config':
                    table.configure(uid, data, now)
                    out = {'ok': True, 'version': table.version, 'timer': table.timer, 'bots': table.bots}
                elif name == 'log':
                    out = table.table_log(uid)
                elif name == 'back':
                    table.back(uid, now)
                    out = {'ok': True, 'version': table.version}
                elif name == 'rebuy':
                    out = {'ok': True, **table.rebuy(uid), 'version': table.version}
                elif name == 'leave':
                    table.leave(uid, now)
                    out = {'ok': True}
                elif name in ('remove', 'close'):
                    if table.owner_uid != uid:
                        raise QuotaError('Only the host can do that.', 403, code='owner')
                    if name == 'close':
                        out = None
                    else:
                        seat = data.get('seat')
                        victim = table.seats[seat] if type(seat) is int and not isinstance(seat, bool) and 0 <= seat < table.n else None
                        if victim is None or victim.kind != 'human' or victim.uid == uid:
                            raise ValueError('Pick another person\'s seat to remove')
                        table.leave(victim.uid, now, removed=True)
                        out = {'ok': True}
                else:
                    raise ValueError('Unknown operation')
        finally:
            self._flush(table)
        if name == 'close':
            self.close(table.id, 'The host closed this table.')
            return {'ok': True}
        if table.human_count() == 0:
            self.close(table.id, 'Everyone has left this table.')
        return out

    def lobby(self, uid):
        with self.lock:
            tables = list(self.tables.values())
        rows = []
        for t in tables:
            with t.cond:
                mine = t.find(uid)[0] is not None
                if not (t.listed or mine or t.owner_uid == uid):
                    continue
                row = {**t.listing(), 'seated': mine, 'mine': t.owner_uid == uid, 'code': t.code if t.owner_uid == uid else None}
            rows.append(row)
        lim = self.limits
        return {'tables': rows, 'limits': {'live': lim['max_live_tables'], 'hosted': lim['max_hosted_per_account'], 'seated': lim['max_seated_per_account']},
                'timers': list(TIMERS), 'seats': list(SEATS), 'bot_styles': [{'key': p.key, 'label': p.label} for p in table_agents.PROFILES],
                'blinds': list(BLINDS), 'note': FAIR_PLAY, 'restart_note': LOST_ON_RESTART, 'name_max': NAME_MAX,
                'games': [{'key': g, 'name': GAME_NAMES[g], 'short': GAME_SHORT[g], 'hole_cards': VARIANTS[g].hole_cards,
                           'structure': VARIANTS[g].structure} for g in GAMES],
                'rotation': {'key': ROTATION, 'every': ROTATE_EVERY, 'range': list(ROTATE_RANGE)}, 'show_seconds': int(SHOW_WINDOW)}

    def mine(self, uid):
        """The tables this account is seated at, for the "You are seated at ..." banner on every tab. It does not count as a poll: the away rule still
        applies to someone who has the site open but is not at the table. No cards, no codes."""
        rows = []
        for t in self._all():
            with t.cond:
                seat, waiting = t.find(uid)
                if seat is None:
                    continue
                rows.append({'id': t.id, 'name': t.name, 'seat': seat.n, 'waiting': bool(waiting), 'sitting_out': bool(seat.sitting_out and not waiting),
                             'game': t.game_label(), 'phase': t.phase})
        return {'tables': rows, 'live': bool(rows) and self.in_live_hand(uid)}

    def peek(self, user, data):
        """The free chairs of the table that a code (or a table id that the account may see) names, so a person can pick a seat before joining.
        A wrong code counts like a wrong code in `join` and gets the same answer."""
        uid = user['id']
        wait = self.codes.check(uid)
        if wait:
            raise QuotaError('Too many wrong codes. Wait a little before trying again.', 429, retry_after=wait, code='codes')
        table = self._find(uid, data)
        if table is None:
            if data.get('code') is not None:
                self.codes.fail(uid)
            raise QuotaError(NO_TABLE, 404, code='table')
        with table.cond:
            if uid in table.banned:
                self.codes.fail(uid)
                raise QuotaError(NO_TABLE, 404, code='table')
            held, _ = table.find(uid)
            return {'id': table.id, 'name': table.name, 'game': table.game_label(), 'seats': table.n, 'free_seats': table.free_seats(),
                    'seated': held is not None}

    def _find(self, uid, data):
        code, tid = data.get('code'), data.get('id')
        with self.lock:
            tables = list(self.tables.values())
        if code is not None:
            wanted = clean_code(code)
            return next((t for t in tables if wanted is not None and secrets.compare_digest(t.code, wanted)), None)
        if type(tid) is str:
            return (next((t for t in tables if t.id == tid and (t.listed or t.owner_uid == uid)), None)
                    or next((t for t in tables if t.id == tid and t.has_member(uid)), None))
        return None

    def create(self, user, data, now):
        name = plain(data.get('name'), NAME_MAX, 'The table name')
        n = data.get('seats', 6)
        if type(n) is not int or isinstance(n, bool) or not SEATS[0] <= n <= SEATS[1]:
            raise ValueError(f'A table has {SEATS[0]} to {SEATS[1]} seats')
        bots = data.get('bots', True)
        if type(bots) is not bool:
            raise ValueError('bots must be on or off')
        style = data.get('bot_style', 'balanced')
        if type(style) is not str or style not in table_agents.PROFILE_BY_KEY or style == 'equity':
            raise ValueError('Pick one of the opponent styles')
        timer = data.get('timer', DEFAULT_TIMER)
        if type(timer) is not int or timer not in TIMERS:
            raise ValueError('The action timer is ' + ', '.join(map(str, TIMERS[:-1])) + ' or ' + str(TIMERS[-1]) + ' seconds')
        listed = data.get('listed', False)
        if type(listed) is not bool:
            raise ValueError('listed must be on or off')
        games, every = self._games_of(data, n)
        uid, lim = user['id'], self.limits
        with self.lock:
            tables = list(self.tables.values())
            if len(tables) >= lim['max_live_tables']:
                raise QuotaError(f'The site already has {lim["max_live_tables"]} tables running. Try again later.', 429, code='table-limit')
            if sum(1 for t in tables if t.owner_uid == uid) >= lim['max_hosted_per_account']:
                raise QuotaError(f'You are already hosting {lim["max_hosted_per_account"]} tables, the most one account may host. Close one first.', 429, code='table-limit')
            if sum(1 for t in tables if t.has_member(uid)) >= lim['max_seated_per_account']:
                raise QuotaError(f'You are already seated at {lim["max_seated_per_account"]} tables, the most one account may sit at. Leave one first.', 429, code='table-limit')
            tid = secrets.token_hex(8)
            table = LiveTable(tid, name, n, bots, style, timer, listed, uid, user['name'], now, games=games, rotate_every=every)
            self.tables[tid] = table
        with table.cond:
            table.tick(now)
            return {'id': tid, 'code': table.code, 'version': table.version, 'restart_note': LOST_ON_RESTART}

    @staticmethod
    def _games_of(data, n):
        """The host's game: 'nlhe', 'plo', 'plo8', 'sd', or 'rotation' with `games` (two or more of those, each once) and `rotate_every` hands."""
        game = data.get('game', 'nlhe')
        if type(game) is not str or game not in GAMES + (ROTATION,):
            raise ValueError('Pick a game: ' + ', '.join(GAME_NAMES[g] for g in GAMES) + ' or Rotation')
        every = data.get('rotate_every', ROTATE_EVERY)
        if game != ROTATION:
            games = (game,)
            every = ROTATE_EVERY
        else:
            picked = data.get('games')
            if type(picked) is not list or not 2 <= len(picked) <= len(GAMES) or len(set(picked)) != len(picked) or any(type(g) is not str or g not in GAMES for g in picked):
                raise ValueError('A rotation needs two or more different games ticked')
            games = tuple(g for g in GAMES if g in picked)            # always in the same order, whatever order the host ticked them
            if type(every) is not int or isinstance(every, bool) or not ROTATE_RANGE[0] <= every <= ROTATE_RANGE[1]:
                raise ValueError(f'The game changes every {ROTATE_RANGE[0]} to {ROTATE_RANGE[1]} hands')
        for g in games:                                                   # a deck must hold the cards of a full table
            if not ringplay.fits(VARIANTS[g], n):
                raise ValueError(f'{GAME_NAMES[g]} cannot seat {n} players')
        return games, every

    def join(self, user, data, now):
        uid = user['id']
        wait = self.codes.check(uid)
        if wait:
            raise QuotaError('Too many wrong codes. Wait a little before trying again.', 429, retry_after=wait, code='codes')
        code, tid = data.get('code'), data.get('id')
        with self.lock:
            tables = list(self.tables.values())
            table = None
            if code is not None:
                wanted = clean_code(code)
                table = next((t for t in tables if wanted is not None and secrets.compare_digest(t.code, wanted)), None)
            elif type(tid) is str:
                table = next((t for t in tables if t.id == tid and (t.listed or t.owner_uid == uid)), None)
                if table is None:
                    table = next((t for t in tables if t.id == tid and t.has_member(uid)), None)
            if table is None:
                self.codes.fail(uid) if code is not None else None
                raise QuotaError(NO_TABLE, 404, code='table')
            lim = self.limits
            if not table.has_member(uid) and sum(1 for t in tables if t.has_member(uid)) >= lim['max_seated_per_account']:
                raise QuotaError(f'You are already seated at {lim["max_seated_per_account"]} tables, the most one account may sit at. Leave one first.', 429, code='table-limit')
            with table.cond:
                try:
                    table.join(uid, user['name'], now, data.get('seat'))
                except ValueError:
                    self.codes.fail(uid)
                    raise QuotaError(NO_TABLE, 404, code='table') from None
                table.tick(now)
                version = table.version
        self.codes.succeed(uid)
        return {'id': table.id, 'version': version}

    # ---- the state (GET): a long-poll ----
    def state(self, ctx, query):
        uid = ctx.user['id']
        tid = (query.get('id') or [''])[0]
        since_text = (query.get('since') or [''])[0]
        try:
            since = int(since_text) if since_text != '' else None
        except ValueError:
            raise ValueError('since must be a whole number') from None
        with self.lock:
            table = self.tables.get(tid)
            note = self.closed.get(tid)
        if table is None:
            if note is not None and uid in note['members']:
                note['members'].discard(uid)
                return {'closed': True, 'reason': note['reason'], 'id': tid}
            raise QuotaError(NO_TABLE, 404, code='table')
        if not table.has_member(uid):
            if uid in table.banned:                    # the host took this seat away: say so (only the person who sat there knows the id)
                return {'closed': True, 'reason': 'The host removed you from this table.', 'id': tid}
            if uid in table.left:
                return {'closed': True, 'reason': 'You left this table.', 'id': tid}
            raise QuotaError(NO_TABLE, 404, code='table')
        lim = self.limits
        wait = float(lim['poll_seconds'])
        requested = (query.get('wait') or [''])[0]
        if requested != '':
            try:
                wait = min(wait, max(0.0, float(requested)))
            except ValueError:
                raise ValueError('wait must be a number of seconds') from None
        with self.lock:
            if self.polls.get(uid, 0) >= lim['max_polls_per_account']:
                raise QuotaError('This account already has the most open table polls it may have. Close another tab at this table.', 429, retry_after=2, code='polls')
            if self.polls_total >= lim['max_polls_site']:
                wait = 0.0                                  # the site is full of waiting polls: answer at once (the page asks again)
            self.polls[uid] = self.polls.get(uid, 0) + 1
            self.polls_total += 1
        try:
            view = table.poll(uid, since, wait, self.clock)
        except ValueError:
            with self.lock:
                note = self.closed.get(tid)
            if note is not None and uid in note['members']:
                note['members'].discard(uid)
                return {'closed': True, 'reason': note['reason'], 'id': tid}
            if uid in table.banned:
                return {'closed': True, 'reason': 'The host removed you from this table.', 'id': tid}
            if uid in table.left:
                return {'closed': True, 'reason': 'You left this table.', 'id': tid}
            raise QuotaError(NO_TABLE, 404, code='table') from None
        finally:
            with self.lock:
                self.polls[uid] = max(0, self.polls.get(uid, 1) - 1)
                if not self.polls[uid]:
                    del self.polls[uid]
                self.polls_total = max(0, self.polls_total - 1)
        self._flush(table)
        return view

    # ---- closing ----
    def close(self, tid, reason):
        with self.lock:
            table = self.tables.pop(tid, None)
        if table is None:
            return False
        with table.cond:
            members = {s.uid for s in table.seats if s.kind == 'human' and not s.leaving} | {s.pending['uid'] for s in table.seats if s.pending}
            with self.lock:                                   # the note is there before any waiting poll wakes, so it is told the table closed (not answered 404)
                self.closed[tid] = {'members': members, 'reason': reason}
            table.close_window(self.clock())                  # a hand whose show-cards window was open is saved as it stands
            table.closed = reason
            table.live_uids = frozenset()
            table.version += 1
            table.cond.notify_all()
        self._flush(table)
        with self.lock:
            while len(self.closed) > CLOSED_KEPT:
                self.closed.popitem(last=False)
            for key in [k for k in self.sessions if k[0] == tid]:
                del self.sessions[key]
        return True

    def drop_user(self, uid):
        """An account was deleted: it leaves every table it was at."""
        for t in self._all():
            with t.cond:
                t.leave(uid, self.clock())

    # ---- the admin's list: never a card ----
    def admin(self, ctx, name, data):
        if name == 'tables':
            rows = []
            for t in self._all():
                with t.cond:
                    rows.append({'id': t.id, 'name': t.name, 'owner': t.owner_name, 'seats': t.n, 'humans': len(t.humans()), 'bots': t.bots,
                                 'hands': t.ring.hands_dealt, 'listed': t.listed, 'phase': t.phase, 'age_minutes': int((self.clock() - t.created) // 60),
                                 'game': t.game_label(), 'game_key': ROTATION if len(t.games) > 1 else t.games[0]})
            lim = self.limits
            by_game = {key: 0 for key in GAMES + (ROTATION,)}
            for row in rows:
                by_game[row['game_key']] += 1
            return {'tables': rows, 'limit': lim['max_live_tables'],
                    'by_game': [{'key': k, 'name': 'Rotation' if k == ROTATION else GAME_NAMES[k], 'tables': n} for k, n in by_game.items()]}
        if name == 'tables/close':
            tid = data.get('id')
            if type(tid) is not str or not self.close(tid, 'The site administrator closed this table.'):
                raise QuotaError('That table is already gone.', 404, code='table')
            return {'ok': True}
        raise ValueError('Unknown operation')

    # ---- writing finished hands into each person's own record ----
    def _flush(self, table):
        for item in table.take_saves():
            try:
                self._save(table, item)
            except Exception as exc:            # a hand that cannot be saved never stops the table
                LOG.warning('table hand not saved: %s', type(exc).__name__)

    def _save(self, table, item):
        g, uid = self.g, item['uid']
        user = g.load_user(uid)
        if user is None or user['readonly']:
            return
        bundle = g.bundles.get(uid)
        if g.storage.used(uid, bundle.root) > user['limits']['storage_mb'] * quota.MB:
            return
        history = bundle.lab.history
        with self.lock:
            key = (table.id, uid)
            if key not in self.sessions:
                self.sessions[key] = history.new_session_id()
            sid = self.sessions[key]
        stored = history.record(sid, item['record'], item['meta'], item['payoffs'])
        if stored and stored.get('id'):
            table.note_link(uid, item['hand'], stored['session'], stored['id'])
