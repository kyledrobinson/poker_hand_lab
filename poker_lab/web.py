"""Local-only HTML application sharing the CLI's research engine and artifacts."""
import argparse
from dataclasses import asdict
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
import json
import re
from pathlib import Path
from random import Random
import secrets
import sqlite3
from collections import OrderedDict
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from .agents import RandomAgent, KuhnRuleAgent, TabularPolicyAgent
from .cfr import CFRTrainer, exploitability, policy_value
from .events import replay_log, split_hands
from .kuhn import KuhnGame
from .leduc import LeducGame
from .rulesets import KUHN, Ruleset
from .simulation import MatchConfig, run_match, run_tournament
from .store import ExperimentStore
from . import plosolves, vision, reports, ranges, pushfold, river, rangeequity, charts, turnjobs, solvejobs, drills
from . import omahaequity, omahariver, storage, omahaapi, activity, hud
from . import coach
from . import pushfoldring, pftrainer
from .trainer import decision_values, review_line
try:                                   # PokerKit is optional; without it only the Kuhn research tools run
    from . import variants, table_agents, hands, practice, concepts, played, handmath, wtb, ringplay, generatorjobs, interview, conceptexport, rabbit, cardsup, seats, games, goals, botclock, designclock
    from . import clock as chess
    from . import families
    from . import tourneyplay, tourneystore, icmtools
    from . import drawmath, beats, readquiz, journal, tracker, review, equitydrill, studtrainer, discardtrainer, ofcplay, sessionplan
except ImportError:
    variants = table_agents = hands = practice = concepts = played = handmath = wtb = ringplay = generatorjobs = interview = conceptexport = rabbit = cardsup = seats = games = goals = botclock = designclock = chess = families = None
    tourneyplay = tourneystore = icmtools = None
    drawmath = beats = readquiz = journal = tracker = review = equitydrill = studtrainer = discardtrainer = ofcplay = sessionplan = None
try:                                   # text hand-history import (see handhistory.py); needs PokerKit like the rest of the played-hand code
    from . import handhistory
except ImportError:
    handhistory = None
try:                                   # saved mixes of the mixed table (see mixes.py)
    from . import mixes
except ImportError:
    mixes = None
try:                                   # per-player results across every recorded hand (see players.py)
    from . import players as players_module
except ImportError:
    players_module = None
try:                                   # the "Where I lose" report over the person's own hands (see leakreport.py)
    from . import leakreport
except ImportError:
    leakreport = None
try:                                   # the Win rate page over the person's own hands (see winrate.py)
    from . import winrate
except ImportError:                                  # pragma: no cover  (PokerKit missing)
    winrate = None

STATIC = Path(__file__).parent / 'static'
DEFAULT_STAKES = (1, 2, 100)          # small blind, big blind, starting stack in big blinds
TABLE_ID = re.compile(r'[A-Za-z0-9_-]{8,40}')
MOOD_LIMIT = 200


def integer(data, key, low, high):
    value = data.get(key)
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{key} must be an integer between {low} and {high}')
    return value


class Lab:
    def __init__(self, root):
        self.root = root
        self.store = ExperimentStore(root)
        self.game = KuhnGame()
        self.games = {'kuhn': self.game, 'leduc': LeducGame()}
        self.sessions = {}
        self.pause_allowed = True    # local, single-user play may pause the chess clocks; server mode turns this off
        self.machine_dir = root      # where a measurement of this computer is kept (tourneycalib.py); server mode points it at the site's folder
        self.shared = False          # server mode: one computer for many accounts
        self.moods = OrderedDict()   # table id -> hands of tilt left for the opponent (bounded)
        self.library = hands.HandLibrary(root) if hands else None
        self.charts = charts.ChartLibrary(root)
        self.plo_solves = plosolves.PloSolves(root)
        self.omaha = omahaapi.OmahaService(root)                          # Omaha range builder and chart sets (omahaapi.py)
        self.history = played.PlayHistory(root) if played else None       # every finished hand (see played.py)
        self.flags = played.Flags(self.history) if played else None
        self.eval_jobs = played.EvaluationJobs(self.history) if played else None
        self.solves = solvejobs.SolveManager(root, self.history, self.solve_open, self.marked_charts) if played else None
        self.drills = drills.DrillService(self.history, self.charts, self.solves, self.plo_solves, self.omaha.library) if played else None     # see drills.py
        self.goals = goals.GoalService(self.history, self.drills, self.solves) if played else None         # see goals.py
        self.activity = activity.ActivityService(self.history) if played else None                         # active time on the site (activity.py)
        self.hud = hud.HudService(self.history, self.drills, self.solves) if played else None              # the personal HUD (hud.py)
        self.pftrainer = pftrainer.TrainerService(self.history)                                            # the short-stack trainer: runs go in the drill tables (pftrainer.py)
        self.equitydrill = equitydrill.EquityDrillService(self.history) if played and equitydrill else None                     # the equity guessing drill: runs go in the drill tables (equitydrill.py)
        self.studtrainer = studtrainer.StudTrainerService(self.history) if played and studtrainer else None                      # the Razz and Stud trainer: runs go in the drill tables (studtrainer.py)
        self.discardtrainer = discardtrainer.DiscardTrainerService(self.history) if played and discardtrainer else None                # the Pineapple discard drill: runs go in the drill tables (discardtrainer.py)
        self.ofc = ofcplay.OfcService(self.history) if played and ofcplay else None                                                   # Open-Face Chinese Pineapple against the practice bot (ofcplay.py)
        self.readquiz = readquiz.ReadQuizService(self.history) if played and readquiz else None            # the between-hands quiz (readquiz.py)
        self.journal = journal.JournalService(self.history, self.journal_target) if played and journal else None            # the hand journal (journal.py)
        self.review = review.ReviewService(self.history) if played and review else None                                       # the session review page (review.py)
        self.tracker = tracker.TrackerService(self.history) if played and tracker else None                                  # the tournament tracker (tracker.py)
        self.coach = coach.CoachService(self.history, self.hud, self.charts, self.solves, self.goals) if played else None     # the study coach (coach.py)
        self.imports = handhistory.ImportService(self.history) if handhistory and played else None       # text hand histories into played.db
        self.players = players_module.PlayerService(self.history) if players_module and played else None  # per-player results (players.py)
        self.winrate = winrate.WinrateService(self.history) if winrate and played else None      # the Win rate page (winrate.py)
        self.leakreport = leakreport.LeakReportService(self.history, self.players) if leakreport and players_module and played else None   # the "Where I lose" page (leakreport.py)
        self.sessionplan = sessionplan.SessionPlanService(self.history, self) if played and sessionplan else None                     # Tonight's plan: a study session from your own numbers (sessionplan.py)
        self.compressor = storage.Compressor(self.history) if played else None     # rows written before migration 5, packed in the background
        if self.history is not None and self.history.path.exists():
            self.history.abandon_live()                                   # nothing is being played at start: a hand left live was left behind
            self.compressor.start()
            if self.players is not None:
                self.players.start()                                      # hands recorded before the players tables existed get their rows
        self.auto_sessions = {}      # practice / design: one history session per server run
        self.concept_library = concepts.ConceptLibrary(root) if concepts else None
        self.last_tests = {}     # rules digest -> the latest simulation summary of that concept
        self.generator = generatorjobs.GeneratorJobs(root, self.concept_library) if concepts else None     # see generatorjobs.py
        self.seed_examples()
        self.lock = Lock()   # one engine job at a time; the server itself is threaded

    def solve_open(self, source, data):
        """A played or library hand as the solver setup reads it (no equity work: only the structure matters)."""
        self.need_pokerkit()
        if source == 'played':
            return hands.replay(self.history.viewable(data.get('session'), data.get('id'), data.get('show_folded', False) is True),
                                with_equity=False)
        return hands.replay(self.library.load(data.get('id')), with_equity=False)

    def marked_charts(self):
        try:
            return self.charts.marked()
        except (ValueError, OSError):
            return None

    def agent(self, name, game='kuhn'):
        if name == 'random':
            return RandomAgent()
        if name == 'rule' and game == 'kuhn':
            return KuhnRuleAgent()
        if type(name) is str and name.startswith('policy:'):
            if self.store.load_json(name[7:], 'config').get('game', 'kuhn') != game:
                raise ValueError('That policy was trained for a different game')
            return TabularPolicyAgent(self.store.load_json(name[7:], 'policy'), name=name)
        raise ValueError('Unknown agent')

    def seed_examples(self):
        """On first run, put the bundled example hand in the library so the tab is not empty."""
        if self.library is None or self.library.list():
            return
        for path in sorted((STATIC.parent / 'examples').glob('*.json')):
            try:
                self.library.save(json.loads(path.read_text(encoding='utf-8')))
            except ValueError:
                pass

    def catalog(self):
        runs = []
        for ident in self.store.list():
            config = self.store.load_json(ident, 'config')
            try:
                result = self.store.load_json(ident, 'results')
            except FileNotFoundError:
                result = None
            runs.append({'id': ident, 'config': config, 'result': result,
                         'policy': (self.store._dir(ident) / 'policy.json').is_file(),
                         'replay': (self.store._dir(ident) / 'events.jsonl').is_file()})
        drafts = [json.loads(path.read_text(encoding='utf-8'))
                  for path in sorted((STATIC.parent / 'drafts').glob('*.json'))]
        return {'runs': runs, 'ruleset': KUHN.to_dict(), 'drafts': drafts,
                'variants': self.variant_catalog(),
                'profiles': table_agents.profile_catalog() if table_agents else [],
                'stakes': {'small_blind': DEFAULT_STAKES[0], 'big_blind': DEFAULT_STAKES[1], 'stack_bb': DEFAULT_STAKES[2]},
                'hands': self.library.list() if self.library else [],
                'vision': vision.status(),
                'reports': reports.summary(self.root),
                'ring': ringplay.catalog() if ringplay else None,
                'tourney': tourneyplay.catalog(tourneyplay.costs_of(self)) if tourneyplay else None,
                'clock': {**chess.catalog(), 'pause_allowed': self.pause_allowed, 'bot_model': botclock.MODEL} if chess else None,
                'seat_tuning': seats.catalog() if seats else None,
                'hand_variants': [{'key': k, 'name': variants.VARIANTS[k].name, 'hole_cards': variants.VARIANTS[k].hole_cards}
                                  for k in hands.PLAYABLE] if hands else [],
                'editor_variants': [{'key': k, 'name': variants.VARIANTS[k].name, 'hole_cards': variants.VARIANTS[k].hole_cards,
                                    'family': variants.VARIANTS[k].family, 'draws': variants.VARIANTS[k].draws,
                                    'draw_after_flop': bool(variants.VARIANTS[k].draw_after_flop),
                                    'discard': bool(variants.VARIANTS[k].discard_at),
                                    'short': bool(variants.VARIANTS[k].short), 'door': variants.VARIANTS[k].door}
                                   for k in hands.EDITABLE] if hands else []}

    def dispatch(self, route, data):
        KUHN.require_executable()
        if route == '/api/train':
            name = data.get('game', 'kuhn')
            if name not in self.games:
                raise ValueError('Unknown game')
            game = self.games[name]
            # Leduc is about 400 times larger than Kuhn, so its budget and checkpoint spacing differ.
            iterations = integer(data, 'iterations', 1, 10000 if name == 'kuhn' else 1000)
            chunk = 250 if name == 'kuhn' else 50
            trainer = CFRTrainer(game, data.get('algorithm'))
            config = {'kind': 'training', 'game': name, 'engine': name + '-v1', 'algorithm': trainer.variant,
                      'iterations': iterations, 'chance': 'full-tree; no sampling'}
            if name == 'kuhn':
                config.update(ruleset=KUHN.to_dict(), ruleset_digest=KUHN.digest)
            ident = self.store.create(f'web-training-{name}', config)
            checkpoint = self.store.latest_checkpoint(ident)
            if checkpoint:
                trainer = CFRTrainer.from_dict(game, checkpoint)
            curve = []
            while trainer.iteration < iterations:
                trainer.train(min(chunk, iterations - trainer.iteration))
                curve.append({'iteration': trainer.iteration,
                              'exploitability': exploitability(game, trainer.average_policy())})
                self.store.save_checkpoint(ident, trainer.iteration, trainer.to_dict())
            policy = trainer.average_policy()
            result = {'iterations': trainer.iteration, 'exploitability': exploitability(game, policy),
                      'value': policy_value(game, policy), 'curve': curve, 'information_sets': len(policy)}
            if checkpoint and not curve:
                try:
                    result = self.store.load_json(ident, 'results')
                except FileNotFoundError:
                    pass
            self.store.save_json(ident, 'policy', policy)
            self.store.save_json(ident, 'results', result)
            return {'id': ident, 'result': result, 'policy': policy}
        if route in ('/api/match', '/api/tournament'):
            config = MatchConfig('kuhn', integer(data, 'hands', 4, 20000),
                                 integer(data, 'seed', 0, 2**53-1))
            names = data.get('agents', [])
            if type(names) is not list or not 2 <= len(names) <= 6:
                raise ValueError('Select 2 to 6 agents')
            agents = [self.agent(n) for n in names]
            if route == '/api/match' and len(agents) != 2:
                raise ValueError('A match needs exactly two agents')
            outcome = (run_match(self.game, *agents, config) if route == '/api/match'
                       else run_tournament(self.game, agents, config))
            saved_config = {**config.to_dict(), 'kind': route[5:], 'agents': names,
                            'ruleset': KUHN.to_dict(), 'ruleset_digest': KUHN.digest}
            ident = self.store.create('web-' + route[5:], saved_config)
            result = outcome.get('result', outcome)
            self.store.save_json(ident, 'results', result)
            if 'events' in outcome:
                self.store.save_events(ident, outcome['events'])
            return {'id': ident, 'result': result}
        if route == '/api/replay':
            events = self.store.load_events(data['id'])
            count = replay_log(self.game, events)
            # JSON numbers above 2**53 lose precision in browsers. Keep recorded
            # 64-bit seed values exact in the research replay view.
            for event in events:
                if 'deal_seed' in event:
                    event['deal_seed'] = str(event['deal_seed'])
            return {'verified': count, 'hands': split_hands(events)}
        if route == '/api/policy':
            return self.store.load_json(data['id'], 'policy')
        if route == '/api/play/start':
            self.need_pokerkit()
            if len(self.sessions) >= 100:
                self.sessions.pop(next(iter(self.sessions)))
            seed = integer(data, 'seed', 0, 2**53-1)
            seat = data.get('seat', 0)
            if type(seat) is not int or seat not in (0, 1):
                raise ValueError('seat must be 0 or 1')
            variant = variants.VARIANTS.get(data.get('variant', 'kuhn'))
            if variant is None:
                raise ValueError('Unknown variant')
            blinds, stacks = self.stakes(variant, data)
            table = data.get('table')
            if table is not None and (type(table) is not str or not TABLE_ID.fullmatch(table)):
                raise ValueError('table must be 8 to 40 letters, digits, dashes or underscores')
            opponent = data.get('opponent')
            tilting = opponent == 'tilt' and table is not None and self.moods.get(table, 0) > 0
            agent = self.table_agent(variant, opponent, tilting)
            setup = seats.heads_setup(variant, data.get('setup'), opponent)
            agent = table_agents.make_tuned_agent(setup, 40) or agent if setup else agent
            ante = self.ante(variant, data)
            if variant.family != 'board' and not stacks:
                stacks = variant.stacks
            hand = variants.HandSession(variant.key, seed, stacks, blinds, ante) if stacks else variants.HandSession(variant.key, seed)
            token = secrets.token_urlsafe(24)
            hero = played.hero_name(data.get('player_name'))
            history_id = data.get('session')
            history_id = self.history.new_session_id() if history_id in (None, '') else self.history._sid(history_id)
            self.sessions[token] = {'hand': hand, 'seat': seat, 'sent': 0, 'rng': Random(seed + 1), 'seed': seed,
                                    'agent': agent, 'profile': opponent, 'table': table, 'mood_done': False,
                                    'reference': self.reference(hand.variant, data.get('reference')),
                                    'current': None, 'review': [], 'hero_name': hero, 'session_id': history_id,
                                    'kind': 'play', 'recorded': None, 'cards_up': cardsup.flag(data),
                                    'setups': {1 - seat: {'base': setup['base'], 'sliders': setup['sliders']}} if setup else {}}
            return self.play_view(token)
        if route == '/api/play/action':
            self.need_pokerkit()
            token = data.get('token')
            if token not in self.sessions:
                raise ValueError('That hand is no longer available. Deal a new one.')
            session = self.sessions[token]
            if session['hand'].to_act != session['seat']:
                raise ValueError('No decision is pending for you in this hand')
            hand = session['hand']
            before = len(hand.research_history)
            hand.act(session['seat'], data.get('action'))
            current = session['current']
            if current is not None and len(hand.research_history) > before:
                session['review'].append({**current, **review_line(current, hand.research_history[before])})
            session['current'] = None
            return self.play_view(token)
        if route in ('/api/practice/start', '/api/practice/action'):
            self.need_pokerkit()
            return self.practice(route, data)
        if route.startswith('/api/hands/'):
            self.need_pokerkit()
            if route == '/api/hands/replay':
                return hands.replay(data.get('record'))
            if route == '/api/hands/save':
                return {'id': self.library.save(data.get('record'))}
            if route == '/api/hands/open':
                out = hands.replay(self.library.load(data.get('id')))
                out.update(id=data['id'], photo=self.library.photo_path(data['id']) is not None)
                return out
            if route == '/api/hands/leaks':
                from . import leaks
                reveal = data.get('show_folded', False)
                if type(reveal) is not bool:
                    raise ValueError('show_folded must be true or false')
                session = data.get('session')
                if session not in (None, ''):
                    self.history._sid(session)
                study = data.get('include_cards_up', False)
                if type(study) is not bool:
                    raise ValueError('include_cards_up must be true or false')
                out = leaks.overview(self.library, data.get('player'), self.history, data.get('source', 'library'),
                                     session or None, reveal, study)
                out['sessions'] = [{'id': s['id'], 'name': s['name'], 'hands': s['hands']} for s in self.history.sessions()]
                out['hero_names'] = leaks.hero_names(self.history)
                if self.solves is not None and out['report'].get('player') and out['source'] != 'library':
                    out['solved'] = self.solves.given_up(out['report']['player'], session or None)
                return out
            raise ValueError('Unknown operation')
        if route.startswith('/api/ring/'):
            self.need_pokerkit()
            return ringplay.route(self, route[10:], data)
        if route.startswith('/api/mixes/'):
            self.need_pokerkit()
            return mixes.route(self, route[11:], data)
        if route.startswith('/api/tourney/'):
            self.need_pokerkit()
            try:
                return tourneyplay.route(self, route[13:], data)
            except tourneystore.StoreError as exc:
                raise ValueError(str(exc)) from None
        if route.startswith('/api/icm/'):
            return icmtools.route(self, route[9:], data)
        if route.startswith('/api/seat/'):
            self.need_pokerkit()
            return seats.route(self, route[10:], data)
        if route.startswith('/api/games/'):
            self.need_pokerkit()
            try:
                return games.route(self, route[11:], data)
            except games.GamesError as exc:
                raise ValueError(str(exc)) from None
        if route.startswith('/api/rabbit/'):
            self.need_pokerkit()
            try:
                return rabbit.route(self, route[12:], data)
            except rabbit.RabbitError as exc:
                raise ValueError(str(exc)) from None
        if route.startswith('/api/played/'):
            self.need_pokerkit()
            return self.played_route(route[12:], data)
        if route.startswith('/api/concepts/'):
            self.need_pokerkit()
            return self.concept_route(route[14:], data)
        if route.startswith('/api/interview/'):
            self.need_pokerkit()
            if route == '/api/interview/questions':
                return {'questions': interview.questions_payload()}
            if route == '/api/interview/resolve':
                count = data.get('count', 12)
                if type(count) is not int or not 5 <= count <= 40:
                    raise ValueError('How many games must be a whole number from 5 to 40')
                return interview.resolve(data.get('answers'), count)
            raise ValueError('Unknown operation')
        if route == '/api/drawmath':             # exact counts and a seeded simulation for the draw games (see drawmath.py)
            self.need_pokerkit()
            return drawmath.route(data)
        if route == '/api/beats':                # hands that are ahead of yours: a count, never advice (see beats.py)
            self.need_pokerkit()
            return beats.route(data)
        if route == '/api/pushfold':
            return pushfold.solve(data.get('stack_bb'), data.get('ante', 0))
        if route == '/api/ranges/parse':
            parsed = ranges.parse_range(data.get('text'))
            return {'classes': len(parsed), 'combos': ranges.combo_count(parsed),
                    'text': ranges.format_range(parsed), 'range': parsed}
        if route == '/api/river/solve':
            return self.river_solve(data)
        if route == '/api/ranges/equity':
            return rangeequity.equity(data.get('a'), data.get('b'), data.get('board'), data.get('seed', 0))
        if route == '/api/omaha/equity':
            return omahaequity.equity(data.get('game'), data.get('players'), data.get('board'), data.get('dead'),
                                      data.get('seed', 0), data.get('samples'))
        if route == '/api/plo/river':
            options = {key: data[key] for key in ('game', 'bet_sizes', 'bet_allin', 'raise_sizes', 'raise_allin', 'max_raises')
                       if key in data}
            keep = data.get('keep_bb')                 # "Keep this solve for Drills": the big blind, in the same chips
            if keep is not None and not isinstance(keep, (int, float)) or keep is True or keep is False:
                raise ValueError('The big blind must be a number above 0')
            out = omahariver.solve(data.get('board'), data.get('pot'), data.get('stack'), data.get('oop'),
                                   data.get('ip'), **options)
            if keep is not None:
                out['kept'] = self.plo_solves.save(out, keep)
            return out
        if route == '/api/plo/saved':
            return {'solves': self.plo_solves.list()}
        if route == '/api/plo/saved-delete':
            return self.plo_solves.delete(data.get('id'))
        if route == '/api/plo/games':
            return {'games': omahariver.games()}
        if route == '/api/plo/range':
            return omahariver.helper(data.get('board'), data.get('kind'), data.get('cards'), data.get('pool'),
                                     data.get('top'), data.get('game', 'plo'), data.get('category'))
        if route.startswith('/api/charts/'):
            return self.chart_route(route[12:], data)
        if route.startswith('/api/feedback/'):                  # local mode has the "What's new" page only; accounts, welcome and thoughts are server mode (feedback.py)
            from . import feedback
            return feedback.local_route(route[len('/api/feedback/'):], data)
        if route == '/api/report':
            token = data.get('token')
            session = self.sessions.get(token) if type(token) is str else None
            return reports.save(self.root, data, session)
        if route == '/api/rules/validate':
            rule = Ruleset.parse(data)
            try:
                rule.require_executable()
                status = 'Executable canonical Kuhn ruleset'
            except ValueError as exc:
                status = str(exc)
            return {'digest': rule.digest, 'status': status, 'name': rule.name,
                    'executable': status.startswith('Executable'),
                    'unresolved': list(rule.unresolved)}
        raise ValueError('Unknown operation')

    def played_route(self, name, data):
        """The played-hand history: sessions, their hands, opening one for the viewer, copying and deleting."""
        reveal = data.get('show_folded', False)
        if type(reveal) is not bool:
            raise ValueError('show_folded must be true or false')
        if name == 'list':
            return played.listing(self.history, self.flags, data.get('filters'), reveal)
        if name == 'session':
            chosen = data.get('flags', True)
            try:
                chart_set = self.charts.marked()
            except (ValueError, OSError):
                chart_set = None
            return played.session_view(self.history, self.flags, data.get('id'), data.get('filters'), reveal,
                                       played.MAX_FLAG_WORK if chosen else 0, chart_set)
        if name == 'stats':
            study = data.get('include_cards_up', False)
            if type(study) is not bool:
                raise ValueError('include_cards_up must be true or false')
            return played.stats(self.history, data.get('session') or None, data.get('game'), study)
        if name == 'open':
            return self.history.open(data.get('session'), data.get('id'), reveal)
        if name == 'cards':                # every player's cards at the end of one of your own hands, folded ones included (no equity work)
            self.need_pokerkit()
            last = hands.replay(self.history.viewable(data.get('session'), data.get('id'), True), with_equity=False)['frames'][-1]
            seen = hands.replay(self.history.viewable(data.get('session'), data.get('id'), False), with_equity=False)['frames'][-1]
            shown = {p['name'] for p in seen['players'] if any(p.get('cards') or [])}
            return {'players': [{'name': p['name'], 'cards': p.get('cards') or [], 'folded': bool(p.get('folded')),
                                 'hidden': p['name'] not in shown} for p in last['players']]}
        if name == 'new-session':
            return {'id': self.history.new_session_id()}
        if name == 'delete':
            if data.get('all') is True:
                return self.history.delete_all()
            return self.history.delete_session(data.get('id'))
        if name == 'save-to-library':
            return {'id': self.history.save_to_library(self.library, data.get('session'), data.get('id'), data.get('title'), reveal)}
        if name == 'reevaluate':
            return self.eval_jobs.start(data.get('scope'), data.get('session'), data.get('id'), reveal)
        if name == 'job':
            return self.eval_jobs.view(data.get('job'))
        if name == 'versions':
            return {'evaluator': handmath.EVALUATOR, 'current': handmath.EVALUATOR_VERSION,
                    'stored': played.evaluation_versions(self.history)}
        if name == 'changes':
            old, new = data.get('from'), data.get('to', handmath.EVALUATOR_VERSION)
            if type(old) is not int or type(new) is not int:
                raise ValueError('from and to must be evaluator version numbers')
            return {'from': old, 'to': new, 'hands': played.changes_between(self.history, old, new, reveal)}
        if name == 'abandon':
            kind = data.get('kind')
            if kind not in (None, 'play', 'practice', 'design'):
                raise ValueError('kind must be play, practice or design')
            return {'abandoned': self.history.abandon_live(keep=(), source=kind)}
        if name == 'storage':
            return {**storage.report(self.history, self.root), 'compressor': self.compressor.state()}
        if name == 'compress':
            started = self.compressor.start()
            return {'started': started, **self.compressor.state()}
        if name == 'delete-solver-states':
            return storage.delete_solver_states(self.history, self.root, data.get('confirm') is True, self.solves)
        if name == 'audit':
            return storage.audit(self.history)
        if name == 'export':
            return played.export_db(self.history, data.get('include_journal', False))
        if name == 'exports':
            return {'exports': played.list_exports(self.history), 'database': str(self.history.path.resolve())}
        if name == 'import':
            return played.import_db(self.history, data.get('name'))
        raise ValueError('Unknown operation')

    def chart_route(self, name, data):
        """The user's own preflop reference charts (nothing here is solver output)."""
        if name == 'list':
            return {'sets': self.charts.list(), 'tables': charts.catalog(), 'honest': charts.HONEST,
                    'folder': str(self.charts.root.resolve())}
        if name == 'open':
            return self.charts.open(data.get('id'))
        if name == 'save':
            if data.get('duplicate') is not None:
                return self.charts.duplicate(data['duplicate'], data.get('name'))
            return self.charts.save(data)
        if name == 'template':
            return {'charts': charts.template(data.get('table'), data.get('stack_bb'), data.get('pct_by_spot'))}
        if name == 'lookup':
            return self.chart_lookup(data)
        raise ValueError('Unknown operation')

    def chart_lookup(self, data):
        """One hand class in one spot, or (with `preflop`) the two river players' ranges. No `id` means the set
        marked "Use at the table"; a set that does not fit the situation answers found: false."""
        ident = data.get('id')
        chart_set = self.charts.open(ident) if ident is not None else self.charts.marked()
        if chart_set is None:
            return {'found': False, 'reason': 'No chart set is marked for use at the table.'}
        base = {'id': chart_set['id'], 'name': chart_set['name'], 'table': chart_set['table'],
                'stack_bb': chart_set['stack_bb'], 'label': f"from your chart '{chart_set['name']}'", 'solved': False}
        table, depth = data.get('table'), data.get('stack_bb')
        if table is not None and table != chart_set['table']:
            return {**base, 'found': False, 'reason': f"The chart set is for a {chart_set['table']} table."}
        if depth is not None:
            if type(depth) not in (int, float) or abs(depth - chart_set['stack_bb']) > 0.01:
                return {**base, 'found': False, 'reason': f"The chart set is for {chart_set['stack_bb']:g} bb stacks."}
        if 'preflop' in data:
            line, players, board = data.get('preflop'), data.get('players'), data.get('board', [])
            ok = (type(line) is list and len(line) <= 60 and type(players) is list and len(players) <= 9
                  and all(type(p) is str and len(p) <= 12 for p in players)
                  and all(type(s) is dict and type(s.get('position')) is str and type(s.get('action')) is str for s in line)
                  and type(board) is list and len(board) <= 5
                  and all(type(c) is str and re.fullmatch(r'[2-9TJQKA][cdhs]', c) for c in board))
            if not ok:
                raise ValueError('preflop, players and board are not in the expected form')
            engine = data.get('engine', 'river')
            if engine not in charts.ENGINE_LIMITS:
                raise ValueError('engine must be river, turn or flop')
            return {**base, **charts.prefill_ranges(chart_set, line, players, board, data.get('live'),
                                                    charts.ENGINE_LIMITS[engine]), 'engine': engine}
        spot, hand_class = data.get('spot'), data.get('hand_class')
        if type(spot) is not str:
            raise ValueError('spot must be text')
        info = charts.spot_index(chart_set['table']).get(spot)
        if info is None:
            return {**base, 'found': False, 'reason': 'That spot does not exist at this table size.'}
        base.update(spot=spot, spot_label=info['label'])
        if hand_class is None:
            found = charts.chart_ranges(chart_set, spot)
            return {**base, 'found': found is not None, 'ranges': found}
        found = charts.lookup(chart_set, spot, hand_class)
        return {**base, 'found': found is not None, 'actions': found, 'hand_class': hand_class}

    def practice(self, route, data):
        """Take one player's seat in a saved hand; the others are baseline agents."""
        if route == '/api/practice/start':
            seed = integer(data, 'seed', 0, 2**53-1)
            opponents = data.get('opponents', 'equity')
            self.check_opponents(opponents)
            hand = practice.RingSession(self.practice_record(data), data.get('hero'),
                                        data.get('variant'), data.get('cards', 'same'), seed)
            if len(self.sessions) >= 100:
                self.sessions.pop(next(iter(self.sessions)))
            count = len(hand.names)
            token = secrets.token_urlsafe(24)
            agents, styles = self.bot_table(opponents, seed, count)
            self.sessions[token] = {'practice': hand, 'sent': 0, 'seed': seed, 'agents': agents, 'styles': styles,
                                    'rngs': [Random(seed * 16 + seat + 1) for seat in range(count)],
                                    'kind': 'practice', 'opponents': opponents, 'recorded': None, 'cards_up': cardsup.flag(data)}
        else:
            token = data.get('token')
            session = self.sessions.get(token) if type(token) is str else None
            if session is None or 'practice' not in session:
                raise ValueError('That hand is no longer available. Deal a new one.')
            hand = session['practice']
            if hand.to_act != hand.hero_seat:
                raise ValueError('No decision is pending for you in this hand')
            hand.act(hand.hero_seat, data.get('action'))
        return self.practice_view(token)

    def practice_record(self, data):
        """The hand to practise: a library hand (`id`), or a played hand (`played`: session, id, show_folded)."""
        source = data.get('played')
        if source is None:
            return self.library.load(data.get('id'))
        if type(source) is not dict or type(source.get('show_folded', False)) is not bool:
            raise ValueError('played must give a session and a hand id')
        return self.history.viewable(source.get('session'), source.get('id'), source.get('show_folded', False))

    @staticmethod
    def check_opponents(opponents):
        ok = type(opponents) is str and (opponents == 'mixed' or (opponents in table_agents.PROFILE_BY_KEY and opponents != 'tilt'))
        if not ok:
            raise ValueError('opponents must be a profile, "mixed", "equity" or "random" '
                             '(the on-tilt profile needs memory across hands, so it is only on the Play tab)')

    @staticmethod
    def bot_table(opponents, seed, count):
        """One agent per seat and the style label of each seat. The hero's own seat gets an agent that is never used."""
        Lab.check_opponents(opponents)
        keys = table_agents.mixed_styles(seed, count) if opponents == 'mixed' else [opponents] * count
        agents = [table_agents.make_agent(key) for key in keys]
        labels = [None if key == 'equity' else table_agents.style_label(key) for key in keys]
        return agents, labels

    @staticmethod
    def wtb_hand(session):
        """A new hand at a winner-button table: the bots keep their seats and styles, but PokerKit's seat order changes
        every hand, so line the agents and random streams up with it."""
        table, hand = session['wtb'], session['practice']
        seats = [table.seat_of_name(name) for name in hand.names]
        session['agents'] = [session['seat_agents'][seat] for seat in seats]
        session['styles'] = [session['seat_styles'][seat] for seat in seats]
        session['rngs'] = table.rngs()
        session['sent'], session['recorded'] = 0, None

    # ---- the chess clock at the Design table ----
    def design_clock_start(self, session, concept, table):
        """A concept with a clock gets a DesignTable: the clocks of the table session, kept with the hand."""
        if not concept.get('clock'):
            return
        hand = session['practice']
        session['dclock'] = designclock.DesignTable(concept, hand, session['agents'], session['rngs'],
                                                    table.hand_seed if table is not None else session['seed'] * 100003, table)

    def design_next_hand(self, session):
        """The next hand of a clocked table with the rotating button: the button moves one seat, clocks and banks go on."""
        design = session['dclock']
        concept, seed = session['concept'], session['seed']
        number = design.hands_dealt
        hand = concepts.new_session(concept, seed * 100003 + number, session['position'], session['rotation'] + number)
        session['practice'], session['sent'], session['recorded'] = hand, 0, None
        session['rngs'] = [Random((seed * 100003 + number) * 16 + seat + 1) for seat in range(len(hand.names))]
        session.pop('live', None)
        design.bind(hand, session['agents'], session['rngs'], seed * 100003 + number)

    def design_clock_settled(self, session):
        """A flag fall the server's timer applied ended or moved the hand: keep the stored record in step (never raises)."""
        hand = session['practice']
        try:
            if hand.terminal:
                if 'wtb' in session:
                    session['wtb'].settle()
                self.record_practice(session)
            else:
                self.live_sync(session, lambda: self.practice_parts(session, True))
        except Exception:
            pass

    def design_view(self, token):
        """The view of a Design table, and the server's timer armed for the person's open decision."""
        view = self.practice_view(token)
        session = self.sessions[token]
        if session.get('dclock') is not None:
            ringplay.arm_timer(self, token, session)
        return view

    def practice_view(self, token):
        session = self.sessions[token]
        hand = session['practice']
        design = session.get('dclock')
        if design is not None:
            design.expire()
            design.advance()
        else:
            hand.play_agents(session['agents'], session['rngs'])
        if not hand.terminal:
            self.live_sync(session, lambda: self.practice_parts(session, True))
        view = hand.view(session['sent'], up_all=bool(session.get('cards_up')))
        view['cards_up'] = cardsup.ring_block(session, hand)
        session['sent'] = view['frame_count']
        view['token'] = token
        view['recorded'] = self.record_practice(session) if hand.terminal else None
        view['whatif'] = rabbit.whatif_view(self, session) if hand.terminal else None
        if design is not None:
            view['clock'] = design.clock_view()
            view['notices'], design.notices = list(design.notices), []
        styles = {name: label for name, label in zip(hand.names, session.get('styles', [])) if label and name != hand.hero}
        view['styles'] = styles
        for frame in view['frames']:
            for player in frame['players']:
                if player['name'] in styles:
                    player['label'] = f"{player['name']} · {styles[player['name']]}"
        if 'wtb' in session:
            if hand.terminal:
                session['wtb'].settle()
            view = session['wtb'].present(view)
        return view

    def concept_route(self, name, data):
        """The Design tab: check, test, play and submit a custom game concept."""
        if name == 'check':
            rules = concepts.rules_text(data.get('concept'))
            try:
                concept = concepts.validate(data.get('concept'))
            except concepts.ConceptError as exc:
                return {'ok': False, 'error': str(exc), 'field': exc.field, 'rules': rules}
            return {'ok': True, 'concept': concept, 'facts': concepts.facts(concept), 'rules': rules,
                    'family': concepts.family_of(concept), 'pattern': concepts.pattern(concept)}
        if name == 'simulate':
            concept = concepts.validate(data.get('concept'))
            result = concepts.simulate(concept, data.get('hands', 100), data.get('seed', 0))
            if len(self.last_tests) >= 50:
                self.last_tests.pop(next(iter(self.last_tests)))
            self.last_tests[result['digest']] = result
            goals.record_concept(self.history, 'tested', result['digest'])        # for the goals tracker; never raises
            return result
        if name == 'play/start':
            concept = concepts.validate(data.get('concept'))
            seed = integer(data, 'seed', 0, 2**53-1)
            opponents = data.get('opponents', 'equity')
            self.check_opponents(opponents)
            table = None
            if concept.get('button') == 'winner':          # a continuing session: stacks, button and streak carry over
                table = wtb.WinnerTable(concept, seed, data.get('position', 0))
                hand = table.deal()
            else:
                hand = concepts.new_session(concept, seed, data.get('position', 0), data.get('rotation', 0))
            if len(self.sessions) >= 100:
                gone = next(iter(self.sessions))
                self.sessions.pop(gone)
                ringplay.cancel_timer(self, gone)
            count = len(hand.names)
            token = secrets.token_urlsafe(24)
            agents, styles = self.bot_table(opponents, seed, count)
            if table is not None:
                self.sessions[token] = {'practice': hand, 'wtb': table, 'sent': 0, 'seed': seed, 'seat_agents': agents,
                                        'seat_styles': styles, 'kind': 'design', 'opponents': opponents, 'recorded': None,
                                        'cards_up': cardsup.flag(data)}
                self.wtb_hand(self.sessions[token])
                self.design_clock_start(self.sessions[token], concept, table)
                return self.design_view(token)
            self.sessions[token] = {'practice': hand, 'sent': 0, 'seed': seed, 'agents': agents, 'styles': styles,
                                    'rngs': [Random(seed * 16 + seat + 1) for seat in range(count)],
                                    'kind': 'design', 'opponents': opponents, 'recorded': None, 'cards_up': cardsup.flag(data),
                                    'concept': concept, 'position': data.get('position', 0), 'rotation': data.get('rotation', 0)}
            self.design_clock_start(self.sessions[token], concept, None)
            return self.design_view(token)
        if name in ('play/action', 'play/state'):
            token = data.get('token')
            session = self.sessions.get(token) if type(token) is str else None
            if session is not None and session.get('dclock') is not None:          # a clocked table: the server stamps the action
                if name == 'play/action':
                    if session['practice'].terminal or session['practice'].to_act != session['practice'].hero_seat:
                        raise ValueError('No decision is pending for you in this hand')
                    session['dclock'].act(data.get('action'))
                return self.design_view(token)
            if name == 'play/state':
                raise ValueError('That table has no clock.')
            return self.practice('/api/practice/action', data)
        if name in ('play/next', 'play/rebuy'):
            token = data.get('token')
            session = self.sessions.get(token) if type(token) is str else None
            clocked = session is not None and session.get('dclock') is not None
            if session is None or ('wtb' not in session and not (clocked and name == 'play/next')):
                raise ValueError('That table is no longer available. Deal a new one.')
            hand = session['practice']
            if not hand.terminal:
                raise ValueError('Finish the hand first.')
            if 'wtb' not in session:                      # a clocked table with the rotating button: the next hand, clocks carried over
                self.design_next_hand(session)
                return self.design_view(token)
            table = session['wtb']
            table.settle()
            if name == 'play/rebuy':
                table.rebuy()
                return {'ok': True, 'wtb': table.status()}
            session['practice'] = table.deal()
            self.wtb_hand(session)
            if clocked:
                session['dclock'].bind(session['practice'], session['agents'], session['rngs'], table.hand_seed)
            return self.design_view(token)
        if name == 'submit':
            concept = concepts.validate(data.get('concept'))
            provenance = self.generator.provenance(data.get('generator'), concept)
            answers = interview.check_answers(data['interview']) if data.get('interview') else None
            if answers is None and provenance and provenance.get('interview'):
                answers = provenance['interview']
            saved = self.concept_library.submit(concept, data.get('notes', ''), data.get('id'),
                                                self.last_tests.get(concepts.rules_digest(concept)), provenance, answers or None)
            goals.record_concept(self.history, 'submitted', concepts.rules_digest(concept))
            return saved
        if name in ('export', 'rules'):
            bundle = self.concept_bundle(data)
            if name == 'rules':
                return {'text': conceptexport.markdown(bundle['concept'], bundle['revision'], bundle['test'] or (bundle['provenance'] or {}).get('test'),
                                                       bundle['provenance'], bundle['interview'])}
            return conceptexport.write(self.root, bundle)
        if name == 'import':
            try:
                got = conceptexport.parse(data.get('file'))
            except conceptexport.ExportError as exc:
                raise ValueError(str(exc)) from None
            out = self.concept_library.submit(got['concept'], got['notes'], None, got['test'], got['provenance'], got['interview'], got['imported'])
            out['concept'] = got['concept']
            out['message'] = ('Imported as a new concept, revision 1 (the file was revision %d). ' % got['imported']['revision']) + out['message']
            return out
        if name == 'list':
            return {'concepts': self.concept_library.list(), 'presets': concepts.PRESETS + families.PRESETS, 'defaults': concepts.DEFAULT,
                    'positions': {str(n): hands.positions(n) for n in range(2, 7)},
                    'stud_positions': {str(n): hands.positions(n, 'stud') for n in range(2, 9)},
                    'families': families.catalog(),
                    'folder': str(self.concept_library.root.resolve())}
        if name == 'open':
            return self.concept_library.open(data.get('id'))
        raise ValueError('Unknown operation')

    def concept_bundle(self, data):
        """What an export is made of: from a submitted concept (id), or from a concept as the page has it (builder, generator result)."""
        record = self.concept_library.open(data['id']) if data.get('id') else None
        concept = concepts.validate(data['concept'] if data.get('concept') is not None else (record or {}).get('concept'))
        revision, notes, answers, provenance, test = 0, data.get('notes', ''), None, None, None
        if type(notes) is not str or len(notes) > concepts.MAX_NOTES:
            raise ValueError('Designer notes can be at most %d characters' % concepts.MAX_NOTES)
        if record is not None and concepts.rules_digest(record['concept']) == concepts.rules_digest(concept) and record['concept']['name'] == concept['name']:
            revision, provenance, test = record['revision'], record.get('provenance'), record.get('simulation')
            answers = record.get('interview')
            if 'notes' not in data:
                notes = record['notes']
        if data.get('generator') and provenance is None:
            provenance = self.generator.provenance(data['generator'], concept)
        if data.get('interview'):
            answers = interview.check_answers(data['interview'])
        answers = answers or (provenance or {}).get('interview')
        test = test or self.last_tests.get(concepts.rules_digest(concept))
        return conceptexport.bundle(concept, revision, notes, answers or None, provenance, test)

    def play_view(self, token):
        session = self.sessions[token]
        hand, seat = session['hand'], session['seat']
        while not hand.terminal and hand.to_act != seat:
            hand.act(hand.to_act, session['agent'].act(hand, hand.to_act, session['rng']))
        if hand.terminal and not session['mood_done'] and session['table'] and not hand.variant.research:
            session['mood_done'] = True
            self.note_result(session['table'], hand.state.payoffs[1 - seat])
        if not hand.terminal:
            self.live_sync(session, lambda: self.heads_parts(session, True)[:2])
        view = hand.view(seat, session['sent'], up_all=bool(session.get('cards_up')))
        view['cards_up'] = cardsup.heads_block(session, hand)
        session['sent'] = view['event_count']
        view['token'] = token
        view['solver'] = self.solver_view(session)
        view['opponent_profile'] = self.profile_name(session['profile'])
        view['session'] = session['session_id']
        view['recorded'] = self.record_finished(session) if hand.terminal else None
        view['whatif'] = rabbit.whatif_view(self, session) if hand.terminal else None
        view['opponent_mood'] = None
        if hand.terminal and session['profile'] == 'tilt' and session['table']:    # never shown mid-hand
            left = self.moods.get(session['table'], 0)
            view['opponent_mood'] = f'tilting, {left} hand{"" if left == 1 else "s"} left' if left else 'steady'
        return view

    # ---- recording: a hand is written when it is dealt, kept up to date at every action, completed when it ends ----
    def history_sid(self, session):
        """The played-history session a hand of this web session belongs to."""
        if session.get('session_id'):
            return session['session_id']
        kind = session.get('kind', 'practice')
        return self.auto_sessions.setdefault(kind, self.history.new_session_id())

    def live_sync(self, session, make, table_id=''):
        """Write (first time) or update the live row of the hand in progress. `make()` returns (record, meta). Never raises: a hand
        that cannot be stored is reported in the audit (its deal is logged first) and play goes on."""
        hand = session.get('practice') if session.get('practice') is not None else session.get('hand')
        live = session.get('live')
        if live is not None and live['hand'] is not hand:
            live = None                                              # a new hand at the same table
        if session.get('recorded') is not None and live is not None and live['hand'] is hand:
            return
        try:
            record, meta = make()
            if session.get('cards_up'):
                meta['cards_up'] = True
            if session.get('staged'):
                meta['staged'] = True
            sid = self.history_sid(session)
            if live is None:
                info = self.history.deal(sid, record, meta, table_id or str(session.get('table') or ''))
                session['live'] = {'hand': hand, 'sid': sid, 'id': info['id']}
                self.history.abandon_live(keep={info['id']}, source=meta['kind'])
            else:
                self.history.update_live(sid, live['id'], record)
            session.pop('live_error', None)
        except Exception as exc:
            session['live_error'] = str(exc) or type(exc).__name__

    def live_id(self, session):
        """The id a finished hand is completed under (the row written at the deal), or None."""
        hand = session.get('practice') if session.get('practice') is not None else session.get('hand')
        live = session.get('live')
        return live['id'] if live is not None and live['hand'] is hand else None

    def journal_target(self, token):
        """(history session id, id of the hand in progress) of the Play-tab table `token`, for the journal's marks. A ValueError when the table is gone, is not a
        Play-tab table or has no unfinished hand of the person's."""
        with self.lock:
            session = self.sessions.get(token) if type(token) is str else None
            if session is None:
                raise ValueError('That table is no longer available.')
            hand = session.get('practice') if session.get('practice') is not None else session.get('hand')
            live = session.get('live')
            if (session.get('kind') != 'play' or hand is None or live is None or live['hand'] is not hand or getattr(hand, 'terminal', False)
                    or session.get('recorded') is not None):
                raise ValueError('There is no hand in progress to mark.')
            return live['sid'], live['id']

    def heads_parts(self, session, partial):
        """(record, meta, payoffs) of a heads-up Play-tab hand, as it stands or as it ended."""
        hand, seat = session['hand'], session['seat']
        hero = session['hero_name']
        if hand.variant.research:
            profile = session['profile']
            label = ('Random' if profile == 'random' else 'Trained policy' if type(profile) is str and profile.startswith('policy:')
                     else 'Rule bot' if hand.variant.kuhn else 'Random')
            key = profile if type(profile) is str else 'rule'
        else:
            key = session['profile'] if session['profile'] in table_agents.PROFILE_BY_KEY else 'balanced'
            label = table_agents.PROFILE_BY_KEY[key].label
            key = table_agents.PROFILE_BY_KEY[key].key
        bot = played.opponent_name(label, hero)
        record = played.record_from_hand_session(hand, seat, hero, bot, f'{hand.variant.name} vs {label}', partial=partial)
        payoffs = {hero: hand.state.payoffs[seat], bot: hand.state.payoffs[1 - seat]} if hand.terminal else None
        meta = {'kind': 'play', 'hero': hero, 'opponent': {'key': key, 'label': label}, 'seed': session['seed'], 'seat': seat}
        meta.update(seats.meta_for(self, session))
        return record, meta, payoffs

    def record_finished(self, session):
        """Complete the stored hand of a finished Play-tab hand, once (or store it now if it was never written at the deal).
        Whatever goes wrong here is reported in the result and never stops play."""
        if session['recorded'] is not None:
            return session['recorded']
        try:
            if self.live_id(session) is None:                       # finished before anything was written (a hand the bot ended at the deal)
                self.live_sync(session, lambda: self.heads_parts(session, True)[:2])
            record, meta, payoffs = self.heads_parts(session, False)
            if session.get('cards_up'):
                meta['cards_up'] = True
            if session.get('staged'):
                meta['staged'] = True
            result = {'ok': True, **self.history.record(self.history_sid(session), record, meta, payoffs, self.live_id(session))}
        except Exception as exc:        # a failure to save must never break play
            result = {'ok': False, 'reason': str(exc) or type(exc).__name__}
        session['recorded'] = result
        rabbit.keep_deck(self, session)
        return result

    def practice_parts(self, session, partial=False):
        """(record, meta) of a Hands-tab practice or Design-tab hand as it stands (to_record needs a finished hand unless partial)."""
        hand = session['practice']
        kind = session.get('kind', 'practice')
        key = session.get('opponents')
        label = ('Mixed table' if key == 'mixed' else table_agents.PROFILE_BY_KEY[key].label) if key else 'Bots'
        record = hand.to_record(f"{hand.variant.name} practice" if kind == 'practice' else hand.variant.name,
                                'Played in Hands-tab practice' if kind == 'practice' else 'Played on the Design tab', partial=partial)
        if kind == 'design':
            record['title'] = hand.record['title'][:120] or 'Designed game'
            if session.get('dclock') is not None:
                record['clock'] = session['dclock'].record_clock()
        meta = {'kind': kind, 'hero': hand.hero, 'opponent': {'key': key or 'bots', 'label': label},
                'seed': session['seed'], 'seat': hand.hero_seat}
        meta.update(seats.meta_for(self, session))
        return record, meta

    def record_practice(self, session):
        """The same for a finished Hands-tab practice or Design-tab hand."""
        if session.get('recorded') is not None:
            return session['recorded']
        hand = session['practice']
        try:
            if self.live_id(session) is None:
                self.live_sync(session, lambda: self.practice_parts(session, True))
            record, meta = self.practice_parts(session)
            if session.get('cards_up'):
                meta['cards_up'] = True
            if session.get('staged'):
                meta['staged'] = True
            result = {'ok': True, **self.history.record(self.history_sid(session), record, meta, dict(hand.summary['payoffs']),
                                                        self.live_id(session))}
        except hands.HandError as exc:
            result = {'ok': False, 'reason': str(exc)}
        except Exception as exc:
            result = {'ok': False, 'reason': str(exc) or type(exc).__name__}
        session['recorded'] = result
        rabbit.keep_deck(self, session)
        return result

    @staticmethod
    def profile_name(key):
        known = table_agents.PROFILE_BY_KEY.get(key) if table_agents else None
        return {'key': known.key, 'label': known.label} if known else None

    def note_result(self, table, opponent_payoff):
        """Tilt memory: a lost pot sets the opponent's mood to three hands of tilt, any other result cools it by one."""
        left = table_agents.TILT_HANDS if opponent_payoff < 0 else max(0, self.moods.get(table, 0) - 1)
        self.moods.pop(table, None)
        self.moods[table] = left
        while len(self.moods) > MOOD_LIMIT:
            self.moods.popitem(last=False)

    @staticmethod
    def stakes(variant, data):
        """(blinds, stacks) from small_blind, big_blind and stack_bb. Omitted means today's defaults;
        Kuhn and Leduc have fixed antes and bets, so they accept only the defaults."""
        own = variant.stakes[1:] if variant.family != 'board' or variant.short else DEFAULT_STAKES[:2]      # a stud or draw game (and Short Deck) has its own default stakes
        small = data.get('small_blind', own[0])
        big = data.get('big_blind', own[1])
        depth = data.get('stack_bb', DEFAULT_STAKES[2])
        for name, value in (('small_blind', small), ('big_blind', big), ('stack_bb', depth)):
            if type(value) is not int:
                raise ValueError(f'{name} must be a whole number')
        if variant.research:
            if (small, big, depth) != DEFAULT_STAKES:
                raise ValueError('Kuhn and Leduc have fixed antes and bets')
            return None, None
        if variant.family == 'stud':
            if not 1 <= small < big <= 1000:
                raise ValueError('The bring-in must be a whole number smaller than the small bet, and the small bet at most 1000')
        elif not 1 <= small <= big <= 1000:
            raise ValueError('Blinds must be whole numbers with 1 <= small blind <= big blind <= 1000')
        if not 10 <= depth <= 500:
            raise ValueError('stack_bb must be a whole number from 10 to 500' if variant.family != 'stud'
                             else 'The starting stack must be a whole number of small bets from 10 to 500')
        if variant.short:                   # one blind, the button's: it is also the "small blind" so every table sees one number
            return (big, big), (big * depth, big * depth)
        if (small, big, depth) == DEFAULT_STAKES and variant.family == 'board':
            return (1, 2), None
        return (small, big), (big * depth, big * depth)

    @staticmethod
    def ante(variant, data):
        """The ante a stud or draw game is dealt with: the game's own when the request gives none."""
        if variant.family == 'board' and not variant.short:
            return 0
        ante = data.get('ante', variant.stakes[0])
        if type(ante) is not int or not 0 <= ante <= 1000:
            raise ValueError('The ante must be a whole number from 0 to 1000')
        return ante

    def reference(self, variant, name):
        """The solved policy to judge play against: the requested one, else the saved training run
        for this game with the lowest exploitability. None when there is nothing saved."""
        game = variant.research
        if not game:
            return None
        if name is not None:
            if type(name) is not str or not name.startswith('policy:'):
                raise ValueError('reference must be "policy:<experiment id>"')
            ident = name[7:]
            if self.store.load_json(ident, 'config').get('game', 'kuhn') != game:
                raise ValueError('That policy was trained for a different game')
        else:
            best = None
            for candidate in self.store.list():
                try:
                    config = self.store.load_json(candidate, 'config')
                    result = self.store.load_json(candidate, 'results')
                    ok = (self.store._dir(candidate) / 'policy.json').is_file()
                    value = result['exploitability']
                except (FileNotFoundError, KeyError, ValueError):
                    continue
                if (config.get('kind') == 'training' and config.get('game', 'kuhn') == game and ok
                        and type(value) in (int, float) and (best is None or value < best[0])):
                    best = (value, candidate)
            if best is None:
                return None
            ident = best[1]
        config, result = self.store.load_json(ident, 'config'), self.store.load_json(ident, 'results')
        label = f"{variant.name} · {str(config.get('algorithm', 'cfr')).upper()} · {result.get('iterations', config.get('iterations'))} iterations"
        return {'policy': self.store.load_json(ident, 'policy'), 'label': label,
                'exploitability': result['exploitability'], 'game': self.games[game]}

    def solver_view(self, session):
        hand, seat = session['hand'], session['seat']
        mine = not hand.terminal and hand.to_act == seat
        if not hand.variant.research:
            current = None
            if mine:
                legal = hand.legal()
                call = legal['call'] if legal['kind'] == 'bet' else 0
                pot = hand.pot
                equity = table_agents.study_share(hand, seat, Random(session['seed'] * 1000 + len(hand.events)), 300)
                current = {'pot_odds': call / (pot + call) if call > 0 else None, 'to_call': call,
                           'pot': pot, 'equity': equity}
                if equity is None:                  # Pineapple with a discard to come: no number rather than a two-card one
                    current['equity_note'] = table_agents.STUDY_NOTE_PINEAPPLE
                if drawmath is not None and hand.family == 'draw':
                    own = [c for e in hand.events if e['t'] == 'draw' and e['p'] == seat for c in e['discard']]
                    current['draw'] = drawmath.session_context(hand, seat, own, 1)
            return {'kind': 'estimate', 'current': current}
        reference = session['reference']
        if reference is None:
            return {'kind': 'unsolved-yet',
                    'message': f'Solve {hand.variant.name} on the Learn tab to get solver feedback here.'}
        if mine and session['current'] is None:
            card = hand.holes[seat][0].rank.value
            board = hand.board[0].rank.value if hand.board else None
            history = list(hand.research_history)
            report = decision_values(reference['game'], reference['policy'], history, seat, card, board)
            session['current'] = {'street': hand.street, 'history': history, **report}
        return {'kind': 'solved', 'label': reference['label'], 'exploitability': reference['exploitability'],
                'current': session['current'] if mine else None, 'review': session['review'],
                'hand_loss': sum(line['loss'] for line in session['review'])}

    @staticmethod
    def river_solve(data):
        """One river for two given ranges. The time and accuracy targets are fixed here, not by the request."""
        def player_range(value):
            return ranges.parse_range(value) if type(value) is str else value
        options = {key: data[key] for key in ('bet_sizes', 'bet_allin', 'raise_sizes', 'raise_allin', 'max_raises') if key in data}
        return river.solve(data.get('board'), data.get('pot'), data.get('stack'),
                           player_range(data.get('oop')), player_range(data.get('ip')), **options)

    @staticmethod
    def need_pokerkit():
        if variants is None:
            raise ValueError('PokerKit is not installed. Close this window, run "pip install pokerkit", and start again.')

    def table_agent(self, variant, name, tilting=False):
        if variant.research:
            if type(name) is not str or name == 'equity':
                name = 'rule' if variant.kuhn else 'random'
            return table_agents.ResearchBridgeAgent(self.agent(name, variant.research), self.games[variant.research])
        if name is None:
            name = 'balanced'
        if type(name) is str and name in table_agents.PROFILE_BY_KEY:
            return table_agents.make_agent(name, tilting)
        raise ValueError('That opponent cannot play this variant')

    def variant_catalog(self):
        if variants is None:
            return []
        return [{'key': v.key, 'name': v.name, 'summary': v.summary, 'hole_cards': v.hole_cards,
                 'structure': v.structure, 'pots': list(v.pots), 'kuhn': v.kuhn,
                 'research': v.research, 'board_cards': v.board_cards, 'stacks': list(v.stacks),
                 'family': v.family, 'group': v.group, 'draws': v.draws, 'stakes': list(v.stakes),
                 'table_sizes': list(v.table_sizes), 'discard_at': v.discard_at, 'use_at_most': v.use_at_most,
                 'short': v.short, 'door': v.door}
                for v in variants.VARIANTS.values()]


def lab_get(handler, lab, path, shape=None):
    """The GET routes that read one folder's data: the catalog, concept export downloads and saved hand photos.
    True when `path` was one of them (the response has been sent). `shape` lets server mode adjust the catalog."""
    shape = shape or (lambda result: result)
    if path == '/api/catalog':
        with lab.lock:
            handler.send(200, shape(lab.catalog()))
        return True
    if path.startswith('/api/export/') and lab.library is not None:
        parts = path[len('/api/export/'):].split('/')
        try:
            if len(parts) != 2:
                raise conceptexport.ExportError('Unknown export file.')
            content, mime = conceptexport.read_file(lab.root, parts[0], parts[1])
        except conceptexport.ExportError as exc:
            handler.send(404, {'error': str(exc)})
            return True
        handler.send(200, content, mime, (('Content-Disposition', f'attachment; filename="{parts[0]}-{parts[1]}"'),))
        return True
    if path == '/api/hands/photo':
        try:
            with lab.lock:
                photo = lab.library.photo_path(parse_qs(urlsplit(handler.path).query).get('id', [''])[0]) if lab.library else None
        except ValueError:
            photo = None
        if photo is None:
            handler.send(404, {'error': 'No photo'})
            return True
        mime = {'png': 'image/png', 'jpg': 'image/jpeg', 'webp': 'image/webp'}[photo.suffix[1:]]
        handler.send(200, photo.read_bytes(), mime)
        return True
    return False


def route_post(lab, turn_jobs, path, data):
    """The JSON POST routes of one folder's lab. Local mode calls it with the one lab; server mode with the signed-in user's."""
    if path.startswith('/api/turn/'):
        return turn_jobs.handle(path, data)         # a solve runs for minutes: other pages must stay usable
    elif path.startswith('/api/solve/') and lab.solves is not None:
        return lab.solves.handle(path, data)        # hand solves queue and run without the lab lock
    elif path.startswith('/api/generator/') and lab.generator is not None:
        return lab.generator.handle(path, data)     # generator runs test candidates in the background, without the lab lock
    elif path.startswith('/api/import/') and lab.imports is not None:
        return lab.imports.handle(path, data)       # imports are background jobs: they never hold the lab lock
    elif path == '/api/hands/save-read' and lab.imports is not None:
        return lab.imports.save_read(data)          # a hand read from an image goes into played.db through the import path, one hand, no lab lock
    elif path.startswith(('/api/omaharange/', '/api/omahacharts/')):
        return lab.omaha.handle(path, data)         # range arithmetic and the user's own chart files: no lab lock
    elif path.startswith('/api/drills/') and lab.drills is not None:
        return lab.drills.handle(path, data)        # drill questions read stored solves, so no lab lock
    elif path.startswith('/api/pftrainer/'):
        return lab.pftrainer.handle(path, data)     # a solve is pure arithmetic and the runs are rows of the drill tables: no lab lock
    elif path.startswith('/api/equitydrill/') and lab.equitydrill is not None:
        return lab.equitydrill.handle(path, data)   # the calculators are pure arithmetic and the runs are rows of the drill tables: no lab lock
    elif path.startswith('/api/ofc/') and lab.ofc is not None:
        return lab.ofc.handle(path, data)           # the bot's turns are short CPU work and the hands are rows of ofc_hands: no lab lock
    elif path.startswith('/api/studtrainer/') and lab.studtrainer is not None:
        return lab.studtrainer.handle(path, data)   # counting, PokerKit's opening rules and a sampled share; the runs are rows of the drill tables: no lab lock
    elif path.startswith('/api/discardtrainer/') and lab.discardtrainer is not None:
        return lab.discardtrainer.handle(path, data)   # the calculator is pure arithmetic and the runs are rows of the drill tables: no lab lock
    elif path.startswith('/api/pfring/'):
        return pushfoldring.route(lab, path[len('/api/pfring/'):], data)
    elif path.startswith('/api/goals/') and lab.goals is not None:
        return lab.goals.handle(path, data)         # goals read the database and stored solves, so no lab lock
    elif path.startswith('/api/hud/') and lab.hud is not None:
        return lab.hud.handle(path, data)           # the HUD reads the database: no lab lock
    elif path.startswith('/api/readquiz/') and lab.readquiz is not None:
        return lab.readquiz.handle(path, data)      # the quiz reads the database and keeps its open questions in memory: no lab lock
    elif path.startswith('/api/journal/') and lab.journal is not None:
        return lab.journal.handle(path, data)       # the journal reads and writes its own table of the database: no lab lock
    elif path.startswith('/api/review/') and lab.review is not None:
        return lab.review.handle(path, data)        # a review reads the database (and writes one note and one stamp): no lab lock
    elif path.startswith('/api/tracker/') and lab.tracker is not None:
        return lab.tracker.handle(path, data)       # the tracker reads and writes its own tables of the database: no lab lock
    elif path.startswith('/api/coach/') and lab.coach is not None:
        return lab.coach.handle(path, data)         # the coach reads the database and stored solves: no lab lock
    elif path.startswith('/api/activity/') and lab.activity is not None:
        return lab.activity.handle(path, data)      # beats of active time: a tiny write to the database, no lab lock
    elif path.startswith('/api/winrate/') and lab.winrate is not None:
        return lab.winrate.handle(path, data)       # SQL over hand_facts and a thread job for the back-fill: no lab lock
    elif path.startswith('/api/leakreport/') and lab.leakreport is not None:
        return lab.leakreport.handle(path, data)    # the report reads the database and keeps worked-out equities in memory: no lab lock
    elif path.startswith('/api/sessionplan/') and lab.sessionplan is not None:
        return lab.sessionplan.handle(path, data)   # the plan reads each module's own summary and keeps one value of the day in the meta table: no lab lock
    elif path.startswith('/api/players/') and lab.players is not None:
        return lab.players.handle(path, data)       # players read the database; the back-fill runs on its own thread
    else:
        with lab.lock:
            return lab.dispatch(path, data)


def make_services(root):
    """The objects one folder's requests use: the lab and its background turn solves."""
    return Lab(root), turnjobs.Jobs()


def make_server(port=8765, root='research-output', guard=None, host='127.0.0.1'):
    """The local server (one folder, no login), or with a `server.Guard` the multi-user server (see server.py)."""
    if guard is None:
        lab = Lab(root)
        turn_jobs = turnjobs.Jobs()      # background turn solves; they never hold lab.lock
    else:
        lab = turn_jobs = None           # server mode: every request gets its own user's objects from the guard

    class Handler(BaseHTTPRequestHandler):
        timeout = 20   # an idle browser connection must never hold a worker forever

        def log_message(self, *args):
            pass

        def send(self, status, body, mime='application/json', headers=()):
            if guard is not None:
                if not isinstance(body, bytes):
                    body = guard.clean(getattr(self, 'ctx', None), body)
                content = body if isinstance(body, bytes) else json.dumps(body, allow_nan=False).encode()
                guard.start_response(self, status, len(content), mime, headers)
                if status not in (204, 304):
                    self.wfile.write(content)
                return
            content = body if isinstance(body, bytes) else json.dumps(body, allow_nan=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(content)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            for key, value in headers:
                self.send_header(key, value)
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' blob:; frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(content)

        def send_error(self, code, message=None, explain=None):
            if guard is None:
                return super().send_error(code, message, explain)
            self.close_connection = True
            self.send(code, {'error': message or 'The request could not be handled.'})

        def allowed(self):
            host = self.headers.get('Host')
            allowed = {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}
            origin = self.headers.get('Origin')
            return host in allowed and (origin is None or origin in {'http://' + h for h in allowed})

        def do_GET(self):
            if guard is not None:
                return guard.serve_get(self, lab_get)
            if not self.allowed():
                return self.send(403, {'error': 'Local origin required'})
            path = urlsplit(self.path).path
            if path == '/favicon.ico':
                return self.send(204, b'', 'image/x-icon')
            if lab_get(self, lab, path):
                return
            # Any plainly named file in the static folder is served, so adding a script or
            # stylesheet never needs a matching code change (or a stale server to be restarted).
            name = 'index.html' if path == '/' else path[1:]
            mime = {'html': 'text/html', 'js': 'text/javascript', 'css': 'text/css'}.get(name.rsplit('.', 1)[-1])
            if not re.fullmatch(r'[a-z0-9_-]+\.(html|js|css)', name) or not (STATIC / name).is_file():
                return self.send(404, {'error': 'Not found'})
            mime += '; charset=utf-8'
            self.send(200, (STATIC / name).read_bytes(), mime)

        def do_POST(self):
            if guard is not None:
                return guard.serve_post(self, route_post)
            if self.allowed() and urlsplit(self.path).path == '/api/hands/read-photo':
                # Sends this one image to the Claude API (only when the user asks) and returns a draft. The body is the raw image, or
                # JSON {"images": [{"type", "data": base64}], "hint": {...}} for an image the browser cut into tiles.
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if self.headers.get('Content-Type', '').split(';')[0].strip() == 'application/json':
                        if not 0 < size <= vision.MAX_JSON_BYTES:
                            raise ValueError('The image is too large to be read automatically. Save a smaller copy and try again.')
                        data = json.loads(self.rfile.read(size))
                        if type(data) is not dict:
                            raise ValueError('Expected a JSON object')
                        return self.send(200, vision.read_images(*vision.parts_from_request(data)))
                    if not 0 < size <= vision.MAX_BYTES:
                        raise ValueError('To be read automatically a photo must be under 3.7 MB. Save a smaller copy and try again.')
                    body = self.rfile.read(size)
                    return self.send(200, vision.read_photo(self.headers.get('Content-Type', ''), body))
                except (ValueError, OSError) as exc:
                    return self.send(400, {'error': str(exc)})
            if self.allowed() and urlsplit(self.path).path == '/api/hands/share-image':
                # Fetches the one image a GGPoker share link points to (vision.fetch_share holds the address rules) and hands it to the page,
                # which cuts it into tiles. The title and hero from the share page travel in percent-encoded headers.
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if not 0 < size <= 4096:
                        raise ValueError('Invalid request size')
                    data = json.loads(self.rfile.read(size))
                    if type(data) is not dict:
                        raise ValueError('Expected a JSON object')
                    got = vision.fetch_share(data.get('url'))
                    return self.send(200, got['image'], got['content_type'], vision.share_headers(got))
                except (ValueError, OSError) as exc:
                    return self.send(400, {'error': str(exc)})
            if self.allowed() and urlsplit(self.path).path == '/api/hands/photo':
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if lab.library is None:
                        raise ValueError('PokerKit is not installed')
                    if not 0 < size <= hands.MAX_PHOTO:
                        raise ValueError('Photos can be at most 12 MB')
                    body = self.rfile.read(size)
                    with lab.lock:
                        lab.library.save_photo(parse_qs(urlsplit(self.path).query).get('id', [''])[0],
                                               self.headers.get('Content-Type', ''), body)
                    return self.send(200, {'saved': True})
                except (ValueError, OSError) as exc:
                    return self.send(400, {'error': str(exc)})
            if self.allowed() and urlsplit(self.path).path == '/api/import/upload':
                # One file of a bulk hand-history upload, streamed to a private folder in 64 KB pieces (bulkimport.py holds the limits).
                try:
                    size = int(self.headers.get('Content-Length', '0'))
                    if lab.imports is None:
                        raise ValueError('Importing is not available')
                    query = parse_qs(urlsplit(self.path).query)
                    return self.send(200, lab.imports.accept_upload(query.get('batch', [''])[0] or None, query.get('name', [''])[0], size, self.rfile.read))
                except (ValueError, OSError) as exc:
                    return self.send(400, {'error': str(exc)})
            if not self.allowed() or self.headers.get('Content-Type') != 'application/json':
                return self.send(403, {'error': 'Local JSON requests only'})
            try:
                size = int(self.headers.get('Content-Length', '0'))
                limit = (6 * 1024 * 1024 if urlsplit(self.path).path == '/api/report'
                         else handhistory.MAX_REQUEST_BYTES if handhistory and urlsplit(self.path).path.startswith('/api/import/') else 65536)
                if not 0 < size <= limit:
                    raise ValueError('Invalid request size')
                data = json.loads(self.rfile.read(size))
                if type(data) is not dict:
                    raise ValueError('Expected a JSON object')
                path = urlsplit(self.path).path
                result = route_post(lab, turn_jobs, path, data)
                self.send(200, result)
            except (ValueError, KeyError, TypeError, OSError, sqlite3.Error) as exc:
                self.send(400, {'error': str(exc)})

    if guard is not None:
        from .server import ServerHTTP
        Handler.server_version, Handler.sys_version = 'PokerHandLab', ''
        Handler.timeout = 15
        server = ServerHTTP((host, port), Handler, guard)
        return server
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    return server


class _Out(argparse.Action):
    def __call__(self, parser, namespace, values, option_string=None):
        namespace.out, namespace.out_given = values, True


class _DataDir(argparse.Action):
    """`--data-dir` is the same option as `--out` (the last one given wins) and is also remembered under its own name."""

    def __call__(self, parser, namespace, values, option_string=None):
        namespace.data_dir = namespace.out = values


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--out', default='research-output', action=_Out,
                        help='the folder that holds everything the site saves (played hands, solves, exports, library); '
                             'it can be on another drive (local mode only; server mode uses --data-dir)')
    parser.add_argument('--data-dir', dest='data_dir', default=None, action=_DataDir,
                        help='the same folder under a plainer name; in server mode it is where site.db and every user\'s data live')
    parser.add_argument('--server', action='store_true',
                        help='multi-user server mode: sign-in, one data folder per user, limits and an admin area (see docs/DEPLOY.md)')
    parser.add_argument('--host', default='127.0.0.1', help='address to listen on (server mode only; default 127.0.0.1)')
    parser.add_argument('--trust-proxy', action='store_true', dest='trust_proxy',
                        help='server mode behind a reverse proxy: read the client address and scheme from X-Forwarded-For / -Proto')
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.server:
        if args.host != '127.0.0.1' or args.trust_proxy:
            parser.error('--host and --trust-proxy are only for --server mode; the local site always listens on 127.0.0.1')
        server = make_server(args.port, args.out)
        print(f'Poker Hand Lab: http://127.0.0.1:{server.server_port}', flush=True)
    else:
        from . import auth, server as server_mode
        if getattr(args, 'out_given', False) and args.out != args.data_dir:
            parser.error('--out is not allowed with --server: everything is kept under --data-dir')
        if not args.data_dir:
            parser.error('--server needs --data-dir')
        if not auth.admin_exists(args.data_dir):
            parser.error('there is no admin account yet. Create one first:  python -m poker_lab.admin create-admin --data-dir '
                         + args.data_dir)
        server_mode.configure_logging(args.data_dir)
        guard = server_mode.Guard(args.data_dir, make_services, trust_proxy=args.trust_proxy)
        server = make_server(args.port, args.data_dir, guard, args.host)
        print(f'Poker Hand Lab (server mode): http://{args.host}:{server.server_port}', flush=True)
        try:
            import signal
            signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
        except (ValueError, OSError, AttributeError):
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
