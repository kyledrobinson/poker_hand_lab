"""The routes of the Omaha range builder and the Omaha chart sets (`/api/omaharange/<op>`, `/api/omahacharts/<op>`).

Everything here is arithmetic on the user's own range text or storage of the user's own charts. Nothing is a solved Omaha
range (see omaharange.py, omaharank.py and omahacharts.py for what each number means)."""
from time import perf_counter

from . import omahacharts, omaharange, omaharank, omahariver

HONEST = ('This is a range builder. Nothing here is a solved Omaha range: it counts and lists the hands your text describes. '
          '"Top N%" means the best N% of all hands by all-in equity against one random hand (an equity ranking, not a playability '
          'ranking), and classes within the error shown are in an arbitrary order.')
LANGUAGE = [
    ('AsKsQdJd', 'An exact hand.'),
    ('AsKs', 'Any hand that contains these cards.'),
    ('AAxx  KK  AKQJ  T987', 'Rank patterns: the hand contains these ranks (x is any card; KK means KKxx; AKQJ is exactly those four ranks).'),
    ('B  M  L', 'One card from a rank class: B broadway (T J Q K A), M middle (6 7 8 9), L low (2 3 4 5); for example BBxx.'),
    ('[T-A]  [9JQ]', 'One card from a set of ranks, written like [T-A][T-A]xx.'),
    ('ds  ss  r  mono', 'Suit shape: double-suited, single-suited (one suited pair only), rainbow, all one suit.'),
    ('ass', 'A suited ace: an ace and another card of its suit (also nut-suited).'),
    ('pair  two-pair  trips  quads', 'Rank structure: one pair, two pair (double-paired), three of a kind, four of a kind. Also unpaired and paired.'),
    ('rundown  rundown-1gap  rundown-2gap', 'Four ranks all different and connected, with that many missing ranks in between. Where the gap is: rundown-1gap-top, '
                                            '-middle, -bottom; rundown-2gap-top, -middle, -bottom, -split.'),
    ('top 20%  10%-20%', 'The best 20% of all hands, or a slice of them, by the equity ranking (four-card PLO only).'),
    ('!x    x:y    x, y    ( )', 'Not; and; or (a comma, a space or a new line); brackets.'),
    ('x@50', 'A weight in percent for the item before it. Later items win, so AAxx, AAxx:ds@0 takes the double-suited aces out again.'),
]


class OmahaService:
    def __init__(self, root):
        self.library = omahacharts.OmahaLibrary(root)

    # ------------------------------------------------------------------ routes
    def handle(self, route, data):
        name = route.rsplit('/', 1)[-1]
        if route.startswith('/api/omaharange/'):
            table = {'info': self.info, 'parse': self.parse, 'hands': self.hands, 'toggle': self.toggle, 'filters': self.filters,
                     'river': self.river}
        else:
            table = {'catalog': self.charts_catalog, 'list': self.charts_list, 'open': self.charts_open, 'save': self.charts_save,
                     'analyse': self.charts_analyse, 'starter': self.charts_starter, 'export': self.charts_export,
                     'import': self.charts_import, 'put-range': self.charts_put}
        if name not in table:
            raise ValueError('Unknown operation')
        if type(data) is not dict:
            raise ValueError('The request must be an object')
        return table[name](data)

    # ------------------------------------------------------------------ the builder
    @staticmethod
    def _game(data):
        game = data.get('game', 'plo')
        if type(game) is not str:
            raise ValueError('game must be text')
        omaharange.check_game(game)
        return game

    def info(self, data):
        ranking, why = None, None
        try:
            ranking = omaharank.load('plo').public_meta()
        except ValueError as exc:
            why = str(exc)
        return {'honest': HONEST, 'language': [{'text': a, 'meaning': b} for a, b in LANGUAGE],
                'games': [{'key': k, 'name': omahariver.GAME_NAMES[k], 'hole_cards': n, 'hilo': omahariver.HILO[k],
                           'ranking': k == 'plo', 'matrix': n == 4, 'river_cap': omahariver.hand_cap(k)}
                          for k, n in omaharange.GAMES.items()],
                'rows': [{'id': c[0], 'label': c[1], 'about': c[2]} for c in omaharange.CATS],
                'cols': [{'id': c[0], 'label': c[1]} for c in omaharange.COLS],
                'filters': {k: [{'id': o[0], 'label': o[1]} for o in v] for k, v in omaharange.FILTERS.items()},
                'ranks': omaharange.RANKS, 'ranking': ranking, 'ranking_label': omaharank.LABEL, 'ranking_error': why,
                'page_max': omaharange.MAX_PAGE, 'max_text': omaharange.MAX_TEXT}

    def parse(self, data):
        """Live parse: the canonical text, the exact count and the matrix; a text that cannot be read comes back as
        ok: false with the position and the token (not as an HTTP error, so typing never fills the console)."""
        game, started = self._game(data), perf_counter()
        try:
            rng = omaharange.parse(data.get('text', ''), game, data.get('dead'))
            out = {'ok': True, **rng.to_dict()}
            if data.get('matrix') and rng.n == 4:
                out['matrix'] = rng.matrix()
            if rng.uses_top:
                out['ranking'] = omaharank.load('plo').public_meta()
        except omaharange.RangeError as exc:
            return {'ok': False, 'error': str(exc), 'reason': exc.reason, 'pos': exc.pos, 'token': exc.token, 'game': game}
        out['seconds'] = round(perf_counter() - started, 3)
        return out

    def hands(self, data):
        game = self._game(data)
        rng = omaharange.parse(data.get('text', ''), game, data.get('dead'))
        page = rng.page(sort=data.get('sort', 'rank'), descending=data.get('descending') is True,
                        offset=_int(data, 'offset', 0, 10 ** 9, 0), limit=_int(data, 'limit', 1, omaharange.MAX_PAGE, 25))
        page['game'] = game
        page['ranked'] = game == 'plo'
        return page

    def toggle(self, data):
        game = self._game(data)
        if omaharange.GAMES[game] != 4:
            raise ValueError('The category matrix is for four-card games only')
        row, col, text = data.get('row'), data.get('col'), data.get('text', '')
        if type(row) is not str or type(col) is not str or type(text) is not str:
            raise ValueError('row, col and text must be text')
        try:
            return omaharange.toggle_cell(text, row, col, game)
        except omaharange.RangeError as exc:
            raise ValueError(str(exc)) from None

    def filters(self, data):
        game = self._game(data)
        text = omaharange.filters_text(data.get('filters', {}), game)
        return {'text': text, 'canonical': omaharange.parse(text, game).canonical}

    def river(self, data):
        """The hands of a range for the PLO river solver: its text lines, without the hands that use a board card, or a
        plain refusal when the range is wider than that solver's cap for the game."""
        game = self._game(data)
        board = omaharange.cards_of(data.get('board', '')) if data.get('board') else ()
        if len(board) != 5:
            raise ValueError('The PLO river solver needs a board of five cards')
        cap = omahariver.hand_cap(game)
        try:
            rng = omaharange.parse(data.get('text', ''), game, data['board'] if omaharange.GAMES[game] == 4 else None)
        except omaharange.RangeError as exc:
            raise ValueError(str(exc)) from None
        mask = 0
        for c in board:
            mask |= 1 << c
        lines, count = [], 0
        for cards, w in rng.expand():
            if mask & sum(1 << c for c in cards):
                continue
            count += 1
            if count > cap:
                break
            lines.append(omaharange.hand_text(cards) + ('' if w >= 1 else f' {w:g}'))
        if count > cap:
            total = rng.count if omaharange.GAMES[game] == 4 else None
            have = f'{total:,} hands' if total is not None else f'more than {cap:,} hands'
            return {'ok': False, 'too_wide': True, 'cap': cap, 'count': total,
                    'message': f'This range has {have} on this board; the PLO river solver takes at most {cap} per player for this game. '
                               'Narrow it (for example add :ds, or use a smaller top N%) and try again.'}
        if not lines:
            raise ValueError('This range has no hands left on this board')
        return {'ok': True, 'cap': cap, 'count': len(lines), 'hands': '\n'.join(lines), 'game': game}

    # ------------------------------------------------------------------ chart sets
    def charts_catalog(self, data):
        return omahacharts.catalog()

    def charts_list(self, data):
        return {'sets': self.library.list(), **omahacharts.catalog(), 'folder': str(self.library.root.resolve())}

    def charts_open(self, data):
        return self.library.open(data.get('id'))

    def charts_save(self, data):
        if data.get('duplicate') is not None:
            return self.library.duplicate(data['duplicate'], data.get('name'))
        return self.library.save(data)

    def charts_analyse(self, data):
        game = self._game(data)
        actions = data.get('actions')
        if type(actions) is not list or len(actions) > omahacharts.MAX_ACTIONS:
            raise ValueError('actions must be a list of at most %d' % omahacharts.MAX_ACTIONS)
        for a in actions:
            if type(a) is not dict or type(a.get('name')) is not str or type(a.get('text')) is not str:
                raise ValueError('each action needs a name and a range text')
        try:
            return omahacharts.analyse(game, actions)
        except omaharange.RangeError as exc:
            raise ValueError(str(exc)) from None

    def charts_starter(self, data):
        return omahacharts.starter(self._game(data), data.get('pct'))

    def charts_export(self, data):
        return {'text': omahacharts.export_text(self.library.open(data.get('id')))}

    def charts_import(self, data):
        return omahacharts.import_text(data.get('text'))

    def charts_put(self, data):
        return self.library.put_range(data)


def _int(data, name, low, high, default):
    value = data.get(name, default)
    if type(value) is bool or type(value) is not int or not low <= value <= high:
        raise ValueError(f'{name} must be a whole number from {low} to {high}')
    return value
