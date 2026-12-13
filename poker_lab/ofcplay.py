"""The Play tab's Open-Face Chinese Pineapple (docs/OFC_SPEC.md): one person against the practice bot, or against two (three players, docs/MORE_GAMES2_SPEC.md), kept apart
from the betting-game machinery.

The game itself is `ofc.py` (rules, scoring, Fantasyland) and the opponent `ofcbot.py` (a stated simple method, never a claim of optimal play). This file is the service
between them and the page: open games live in memory (a few at a time, oldest dropped), a finished hand is one row of `ofc_hands` in played.db (migration 21), and the
routes are:

  /api/ofc/deal     start the next hand (a new session when none is named, with `players` 2 or 3); a bot moves first when it is left of the button
  /api/ofc/place    confirm the person's placements for the round; the bot answers; a finished hand is stored
  /api/ofc/state    the hand as the person may see it (after a reload)
  /api/ofc/check    the facts about rows as staged: each row's hand name, royalties in finished rows, whether the rows can no longer be valid
  /api/ofc/list     sessions (newest first), or the hands of one session with points and the running total; `offset` and `limit` (at most 50) page through both
  /api/ofc/replay   a stored hand, one frame per step
  /api/ofc/summary  the personal HUD's one tile: hands, points per hand, foul rate, Fantasyland entries (private: not in the site's totals or the feed)
  /api/ofc/delete   remove a session's stored hands, or with `n` one hand of it

What the person sees never contains the bot's undealt or pending cards, its discards (until the hand is over) or a face-down Fantasyland set. A test hook: `deal` takes
`fantasyland: [you, bot]` (or `[you, bot, bot]`: 0 or 14 to 17 cards each) to force a Fantasyland hand; there is no control for it on the page.
"""
from collections import OrderedDict
import json
import secrets
import threading

from . import fasteval, ofc, ofcbot
from .ofc import ROWS, OfcError
from .played import SESSION_ID

MAX_OPEN = 8                                 # games kept in memory per account
HUD_WARN = 50                                # under this many hands the personal HUD tile says the sample is small
PAGE = 50                                    # the most rows a list answers with; more are reached with `offset`
YOU, BOT = 0, 1                               # seat 0 is the person, seat 1 the first bot and (three players) seat 2 the second
HELPERS_NOTE = 'These lines state facts about the rows as placed. They are not advice.'


class Game:
    def __init__(self, ident, session, bots):
        self.id, self.session = ident, session
        self.bots = dict(bots)               # seat -> its Bot (one or two)
        self.bot = self.bots[BOT]
        self.lock = threading.RLock()
        self.moves = []                      # what the bot did since the person last acted (the page announces it)
        self.stored = 0                      # hands of this session already in the database
        self.finished = None                 # the record of the hand that just ended (its closing view)


def _stamp_now(history):
    return history._stamp()


class OfcService:
    def __init__(self, history):
        self.history = history
        self.games = OrderedDict()
        self.lock = threading.RLock()

    # ------------------------------------------------------------------ routes
    def handle(self, route, data):
        name = route.rsplit('/', 1)[-1]
        table = {'deal': self.deal, 'place': self.place, 'state': self.state, 'check': self.check, 'list': self.list, 'replay': self.replay, 'delete': self.delete, 'summary': self.summary}
        if name not in table:
            raise ValueError('Unknown operation')
        if type(data) is not dict:
            raise ValueError('The request must be an object')
        return table[name](data)

    # ------------------------------------------------------------------ games in memory
    def _sid(self, data, required=True):
        value = data.get('session')
        if value is None and not required:
            return None
        if type(value) is not str or not SESSION_ID.fullmatch(value):
            raise ValueError('Unknown session')
        return value

    def _remember(self, game):
        with self.lock:
            self.games[game.id] = game
            self.games.move_to_end(game.id)
            while len(self.games) > MAX_OPEN:
                self.games.popitem(last=False)

    def _game(self, ident, create=False, seed=None):
        with self.lock:
            game = self.games.get(ident)
            if game is not None:
                self.games.move_to_end(ident)
                return game
        records = self._stored(ident)
        if not records and not create:
            raise ValueError('Unknown session')
        if records:
            seed = records[0]['seed']
        session = ofc.Session.from_records(seed, records)
        game = Game(ident, session, self._bots(ident, seed, session.players))
        game.stored = len(records)
        self._remember(game)
        return game

    @staticmethod
    def _bot_seed(ident, seed):
        return f'{ident}|{seed}'

    def _bots(self, ident, seed, players):
        """One Bot for each bot seat. The first keeps the seed it has always had (a two-player session plays as before); the second has its own."""
        return {q: ofcbot.Bot(self._bot_seed(ident, seed) + ('' if q == BOT else f'|{q}')) for q in range(1, players)}

    # ------------------------------------------------------------------ the routes
    def deal(self, data):
        ident = self._sid(data, required=False)
        fl = data.get('fantasyland')
        players = data.get('players')
        if players is not None and (type(players) is not int or players not in ofc.PLAYERS):
            raise ValueError('players must be 2 or 3')
        if fl is not None:
            if type(fl) is not list or len(fl) not in ofc.PLAYERS or any(type(x) is not int or x not in (0, 14, 15, 16, 17) for x in fl):
                raise ValueError('fantasyland must be one card count for each player, each 0 or 14 to 17')
        seed = data.get('seed')
        if seed is not None and (type(seed) is not int or not 0 <= seed <= 2 ** 53):
            raise ValueError('The seed must be a whole number from 0 to 9007199254740992')
        if ident is None:
            players = 2 if players is None else players
            if fl is not None and len(fl) != players:
                raise ValueError(f'Give one Fantasyland count for each of the {players} players')
            ident = self.history.new_session_id()
            seed = secrets.randbelow(2 ** 31) if seed is None else seed
            game = Game(ident, ofc.Session(seed, players), self._bots(ident, seed, players))
            self._remember(game)
        else:
            game = self._game(ident, create=False)
            if players is not None and players != game.session.players:
                raise ValueError(f'This session has {game.session.players} players. Start a new session to change the number of players')
            if fl is not None and len(fl) != game.session.players:
                raise ValueError(f'Give one Fantasyland count for each of the {game.session.players} players')
        with game.lock:
            game.moves = []
            try:
                game.session.deal(None if fl is None else tuple(fl))
            except OfcError as e:
                raise ValueError(str(e))
            self._bot_plays(game)
            return self._view(game)

    def place(self, data):
        game = self._game(self._sid(data))
        with game.lock:
            hand = game.session.hand
            if hand is None or hand.terminal:
                raise ValueError('There is no hand in play: deal the next one')
            if hand.to_act != YOU:
                raise ValueError('It is not your turn')
            placements = data.get('placements')
            if type(placements) is not list or len(placements) > 20 or any(type(x) not in (list, tuple) or len(x) != 2 or type(x[0]) is not str or type(x[1]) is not str for x in placements):
                raise ValueError('placements must be a list of [card, row]')
            discard = data.get('discard')
            if discard is not None and type(discard) is not str:
                raise ValueError('discard must be a card')
            try:
                hand.place(YOU, [(c, r) for c, r in placements], discard)
            except OfcError as e:
                raise ValueError(str(e))
            game.moves = []
            self._bot_plays(game)
            return self._view(game)

    def state(self, data):
        game = self._game(self._sid(data))
        with game.lock:
            return self._view(game)

    def check(self, data):
        game = self._game(self._sid(data))
        with game.lock:
            hand = game.session.hand
            if hand is None or hand.terminal or hand.to_act != YOU:
                raise ValueError('There is no hand waiting for you')
            rows = data.get('rows')
            if type(rows) is not dict or set(rows) - set(ROWS):
                raise ValueError('rows must hold top, middle and bottom')
            staged = {}
            for r in ROWS:
                cards = rows.get(r, [])
                if type(cards) is not list or len(cards) > ofc.SIZE[r] or any(type(c) is not str for c in cards):
                    raise ValueError(f'The {r} row holds at most {ofc.SIZE[r]} cards')
                try:
                    staged[r] = [fasteval.card(c) for c in cards]
                except ValueError as e:
                    raise ValueError(str(e))
            mine = {r: set(hand.rows[YOU][r]) for r in ROWS}
            allowed = {c for r in ROWS for c in hand.rows[YOU][r]} | {ofc.to_int(c) for c in hand.pending}
            flat = [c for r in ROWS for c in staged[r]]
            if len(set(flat)) != len(flat) or any(c not in allowed for c in flat):
                raise ValueError('Rows may hold only the cards you have placed or been dealt, each once')
            for r in ROWS:                                           # confirmed cards stay where they are
                if not mine[r] <= set(staged[r]):
                    raise ValueError('Cards already confirmed cannot move')
            return self._facts(hand, staged)

    @staticmethod
    def _page(data, default):
        """`offset` and `limit` of a list request: whole numbers, the limit at most PAGE (a page is never longer than that)."""
        offset, limit = data.get('offset', 0), data.get('limit', default)
        if type(offset) is not int or not 0 <= offset <= 10 ** 7:
            raise ValueError('offset must be a whole number')
        if type(limit) is not int or not 1 <= limit <= PAGE:
            raise ValueError(f'limit must be a whole number from 1 to {PAGE}')
        return offset, limit

    def list(self, data):
        ident = self._sid(data) if data.get('session') is not None else None
        offset, limit = self._page(data, PAGE)
        conn = self.history.connect(create=False)
        try:
            have = conn is not None and self._table(conn)
            if ident is not None:
                count = conn.execute('SELECT COUNT(*) FROM ofc_hands WHERE session = ?', (ident,)).fetchone()[0] if have else 0
                rows = conn.execute('SELECT * FROM ofc_hands WHERE session = ? ORDER BY n LIMIT ? OFFSET ?', (ident, limit, offset)).fetchall() if have else []
                total = conn.execute('SELECT COALESCE(SUM(hero_points), 0) FROM ofc_hands WHERE session = ? AND n < ?', (ident, rows[0]['n'])).fetchone()[0] if rows else 0
                hands = []
                for r in rows:
                    total += r['hero_points']
                    hand = {'n': r['n'], 'played': r['played'], 'you': r['hero_points'], 'bot': r['bot_points'], 'total': total, 'you_foul': bool(r['hero_foul']),
                            'bot_foul': bool(r['bot_foul']), 'you_fantasyland': bool(r['hero_fl']), 'bot_fantasyland': bool(r['bot_fl']), 'players': r['players']}
                    if r['players'] == 3:
                        hand.update(bot2=r['bot2_points'], bot2_foul=bool(r['bot2_foul']), bot2_fantasyland=bool(r['bot2_fl']))
                    hands.append(hand)
                whole = conn.execute('SELECT COALESCE(SUM(hero_points), 0) FROM ofc_hands WHERE session = ?', (ident,)).fetchone()[0] if have else 0
                return {'session': ident, 'hands': hands, 'total': whole, 'count': count, 'offset': offset, 'limit': limit}
            if not have:
                return {'sessions': [], 'count': 0, 'offset': offset, 'limit': limit, 'open': self._open_summary()}
            count = conn.execute('SELECT COUNT(DISTINCT session) FROM ofc_hands').fetchone()[0]
            rows = conn.execute('SELECT session, MIN(played) AS started, MAX(played) AS last, COUNT(*) AS hands, SUM(hero_points) AS you, SUM(bot_points) AS bot, '
                                'MAX(players) AS players, SUM(bot2_points) AS bot2 '
                                'FROM ofc_hands GROUP BY session ORDER BY last DESC, session DESC LIMIT ? OFFSET ?', (limit, offset)).fetchall()
            return {'sessions': [{'session': r['session'], 'started': r['started'], 'last': r['last'], 'hands': r['hands'], 'you': r['you'], 'bot': r['bot'], 'players': r['players'],
                                  **({'bot2': r['bot2']} if r['players'] == 3 else {})} for r in rows],
                    'count': count, 'offset': offset, 'limit': limit, 'open': self._open_summary()}
        finally:
            if conn is not None:
                conn.close()

    def replay(self, data):
        ident = self._sid(data)
        n = data.get('n')
        if type(n) is not int or not 1 <= n <= 100000:
            raise ValueError('Unknown hand')
        conn = self.history.connect(create=False)
        if conn is None or not self._table(conn):
            if conn is not None:
                conn.close()
            raise ValueError('Unknown hand')
        try:
            row = conn.execute('SELECT * FROM ofc_hands WHERE session = ? AND n = ?', (ident, n)).fetchone()
            if row is None:
                raise ValueError('Unknown hand')
            before = conn.execute('SELECT COALESCE(SUM(hero_points), 0) FROM ofc_hands WHERE session = ? AND n < ?', (ident, n)).fetchone()[0]
            record = json.loads(row['record_json'])
        finally:
            conn.close()
        return {'session': ident, 'n': n, 'played': row['played'], 'players': row['players'], 'record': record, 'frames': ofc.frames(record), 'total_before': before,
                'total_after': before + row['hero_points']}

    def summary(self, data):
        """The personal HUD tile: every stored hand of this account, counted from `ofc_hands`. Nothing here reaches the site's totals, the feed or another account."""
        conn = self.history.connect(create=False)
        n = points = fouls = entries = three = three_points = 0
        try:
            if conn is not None and self._table(conn):
                n, points, fouls, entries, three, three_points = conn.execute(
                    'SELECT COUNT(*), COALESCE(SUM(hero_points), 0), COALESCE(SUM(hero_foul), 0), COALESCE(SUM(hero_fl > 0), 0), COALESCE(SUM(players = 3), 0), '
                    'COALESCE(SUM(CASE WHEN players = 3 THEN hero_points ELSE 0 END), 0) FROM ofc_hands').fetchone()
        finally:
            if conn is not None:
                conn.close()
        tile = {'show': n > 0, 'hands': n, 'points': points, 'points_per_hand': points / n if n else None, 'fouls': fouls, 'foul_rate': fouls / n if n else None,
                'fantasyland_entries': entries, 'three_handed_hands': three, 'three_handed_points': three_points, 'warning': None,
                'definition': 'Hands are finished Open-Face hands against the practice bot, or against two bots (three players). Points per hand is your total points over those hands '
                              '(the 1-6 method plus royalties; at a table of three it is the sum of your two pairings). '
                              'Foul rate is the share of hands in which your rows were not valid. A Fantasyland entry is a hand in which you were dealt a Fantasyland hand.'}
        if 0 < n < HUD_WARN:
            tile['warning'] = f'Only {n} hand{"s" if n != 1 else ""} so far: too few to say much. {HUD_WARN} or more is a start.'
        return {'tile': tile}

    def delete(self, data):
        """Remove a session's stored hands, or with `n` one hand of it. The next hand of a session counts on from the highest hand number still stored, so a hand removed from the middle never makes the next one clash with a stored number."""
        if data.get('all') is True:                              # every Open-Face hand of this account, in every session (nothing outside ofc_hands)
            return self._delete_all()
        ident = self._sid(data)
        n = data.get('n')
        if n is not None and (type(n) is not int or not 1 <= n <= 100000):
            raise ValueError('Unknown hand')
        with self.lock:
            game = self.games.get(ident)
            if n is not None and game is not None and game.session.hand is not None and not game.session.hand.terminal:
                raise ValueError('Finish the hand in play before removing a hand of this session')
            self.games.pop(ident, None)
        conn = self.history.connect(create=False)
        removed = 0
        left = 0
        if conn is not None:
            try:
                if self._table(conn):
                    with self.history.lock:
                        if n is None:
                            removed = conn.execute('DELETE FROM ofc_hands WHERE session = ?', (ident,)).rowcount
                        else:
                            removed = conn.execute('DELETE FROM ofc_hands WHERE session = ? AND n = ?', (ident, n)).rowcount
                        left = conn.execute('SELECT COUNT(*) FROM ofc_hands WHERE session = ?', (ident,)).fetchone()[0]
            finally:
                conn.close()
        return {'deleted': removed, 'remaining': left}

    def _delete_all(self):
        with self.lock:
            self.games.clear()
        conn = self.history.connect(create=False)
        removed = 0
        if conn is not None:
            try:
                if self._table(conn):
                    with self.history.lock:
                        removed = conn.execute('DELETE FROM ofc_hands').rowcount
            finally:
                conn.close()
        return {'deleted': removed, 'remaining': 0}

    # ------------------------------------------------------------------ the bot's turns
    def _bot_plays(self, game):
        hand = game.session.hand
        while not hand.terminal and hand.to_act != YOU:
            seat = hand.to_act
            placements, discard = game.bots[seat].decide(hand, seat)
            kind = hand.kind
            hand.place(seat, placements, discard)
            move = {'kind': kind, 'round': hand.steps[-1]['round'], 'hidden': bool(hand.fl[seat]), 'seat': seat}
            if not move['hidden']:
                move['placed'] = [list(x) for x in hand.steps[-1]['placed']]
            game.moves.append(move)
        if hand.terminal:
            self._store(game)

    # ------------------------------------------------------------------ storage
    @staticmethod
    def _table(conn):
        return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'ofc_hands'").fetchone() is not None

    def _stored(self, ident):
        conn = self.history.connect(create=False)
        if conn is None or not self._table(conn):
            if conn is not None:
                conn.close()
            return []
        try:
            return [json.loads(r['record_json']) for r in conn.execute('SELECT record_json FROM ofc_hands WHERE session = ? ORDER BY n', (ident,))]
        finally:
            conn.close()

    def _store(self, game):
        """Take a finished hand into the session and the database (once)."""
        session = game.session
        if session.hand is None or not session.hand.terminal:
            return
        record = session.close()
        res = record['result']
        third = session.players == 3                                  # the second bot's columns (migration 23); a two-player hand leaves them at 0
        with self.history.lock:
            conn = self.history.connect()
            try:
                conn.execute('INSERT OR IGNORE INTO ofc_hands (session, n, played, seed, hero_points, bot_points, hero_foul, bot_foul, hero_fl, bot_fl, record_json, '
                             'players, bot2_points, bot2_foul, bot2_fl) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                             (game.id, record['number'], _stamp_now(self.history), session.seed, res['points'][YOU], res['points'][BOT], int(not res['valid'][YOU]),
                              int(not res['valid'][BOT]), int(bool(record['fantasyland'][YOU])), int(bool(record['fantasyland'][BOT])),
                              json.dumps(record, sort_keys=True, separators=(',', ':')), session.players,
                              res['points'][2] if third else 0, int(not res['valid'][2]) if third else 0, int(bool(record['fantasyland'][2])) if third else 0))
            finally:
                conn.close()
        game.stored += 1
        game.finished = record

    def _open_summary(self):
        with self.lock:
            return [{'session': g.id, 'hands': len(g.session.hands), 'you': g.session.totals[YOU], 'bot': g.session.totals[BOT], 'players': g.session.players,
                     **({'bot2': g.session.totals[2]} if g.session.players == 3 else {})} for g in self.games.values()][-MAX_OPEN:]

    # ------------------------------------------------------------------ what the page gets
    def _view(self, game):
        session = game.session
        hand = session.hand
        finished = game.finished if hand is None else None
        if hand is None:                                  # the hand just ended and was closed into the session: show it
            if finished is None:
                raise ValueError('There is no hand in play: deal the next one')
            view = self._final_view(finished)
        else:
            view = hand.view(YOU)
            if hand.terminal:                             # not reached: _bot_plays stores and closes a finished hand
                view['facts'] = None
        out = {'session': game.id, 'seed': session.seed, 'number': view['number'], 'players': session.players, 'hand': view, 'moves': game.moves,
               'totals': {'you': session.totals[YOU], 'bot': session.totals[BOT], 'all': list(session.totals)}, 'hands_played': len(session.hands),
               'next_fantasyland': list(session.next_fl), 'note': HELPERS_NOTE}
        if session.players == 3:
            out['totals']['bot2'] = session.totals[2]
        if hand is not None and not hand.terminal:
            seats = {q: {r: ofc.row_name(r, hand.rows[q][r]) for r in ROWS} for q in range(1, session.players) if not hand.fl[q]}        # what the face-up rows already make: facts, as for your own
            if BOT in seats:
                out['opp_names'] = seats[BOT]
            out['seat_names'] = {str(q): names for q, names in seats.items()}
        if hand is not None and not hand.terminal and hand.to_act == YOU:
            staged = {r: list(hand.rows[YOU][r]) for r in ROWS}
            out['facts'] = self._facts(hand, staged)
        return out

    @staticmethod
    def _final_view(record):
        """A finished hand as the person sees it: everything is face up now."""
        rows = record['rows']
        n = len(rows)
        return {'number': record['number'], 'button': record['button'], 'seat': YOU, 'players': n, 'fantasyland': list(record['fantasyland']), 'to_act': None, 'kind': None, 'round': None,
                'rows': [rows[q] for q in range(n)], 'hidden_rows': [False] * n, 'placed': [13] * n, 'discard_counts': [len(record['discards'][q]) for q in range(n)],
                'terminal': True, 'pending': [], 'discards': record['discards'], 'result': record['result']}

    def _facts(self, hand, staged):
        """The row names, royalties in finished rows and the foul facts for rows as staged (card ints)."""
        out_rows = {}
        total = 0
        for r in ROWS:
            cards = staged[r]
            full = len(cards) == ofc.SIZE[r]
            roy = ofc.royalty(r, ofc.row_value(r, cards)) if full else 0
            total += roy
            out_rows[r] = {'name': ofc.row_name(r, cards), 'cards': len(cards), 'size': ofc.SIZE[r], 'full': full, 'royalty': roy}
        placed = sum(len(staged[r]) for r in ROWS)
        everything = placed == 13
        valid = ofc.is_valid(staged) if everything else None
        pool = hand.unseen_for(YOU)
        staged_cards = {c for r in ROWS for c in staged[r]}
        pool = pool + [ofc.to_int(c) for c in hand.pending if ofc.to_int(c) not in staged_cards]          # cards still in the tray may yet be placed
        cannot = valid is False or (valid is None and ofc.cannot_be_valid(staged, pool))
        return {'rows': out_rows, 'royalties': total, 'placed': placed, 'valid': valid, 'cannot_be_valid': bool(cannot),
                'fantasyland_cards': ofc.next_fantasyland(ofc.values_of(staged), bool(hand.fl[YOU])) if everything and valid else 0,
                'note': HELPERS_NOTE}
