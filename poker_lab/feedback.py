"""Tester onboarding and feedback (docs/ONBOARDING_SPEC.md): the first-visit welcome and its one question, "Send a thought", three one-question prompts,
the "What's new" page and the admin's "Testers and feedback" view.

Server mode keeps everything in site.db (tables `fb_*`, site migration 5). Local mode has only the "What's new" page: `local_route` answers it from the shipped
file, and the browser remembers what it has seen. Feedback is read by the admin only: nothing here is counted in the site-wide totals, shown on the feed or
returned by a route a tester can call about anyone but themselves. User text is plain text from the request to the page: it is stored and returned as it was
written (control characters removed) and the pages put it in with textContent. The answer to the welcome question tunes one thing, the tab the site opens
first; nothing is hidden from anyone because of it.
"""
import csv
from datetime import datetime, timezone
import io
import json
from pathlib import Path
import re
import sqlite3
import threading

from .quota import QuotaError

DATA = Path(__file__).parent / 'data' / 'changelog.json'
WELCOME_TEXT_MAX = 300
THOUGHT_MAX = 1000
PROMPT_TEXT_MAX = 1000
NEWS_TITLE_MAX = 120
NEWS_BODY_MAX = 600
SESSION_GAP = 30 * 60                   # seconds: a visit this long after the last one is a new session
PROMPT_GAP = 10 * 60                    # seconds between two prompts being shown, so they never stack
LIVE_WINDOW = 30 * 60                   # a hand dealt this recently and not finished counts as in progress
THOUGHTS_PER_HOUR = 10
THOUGHTS_PER_DAY = 40
ADMIN_ITEMS = 500
ADMIN_ACCOUNTS = 1000
DATE = re.compile(r'\d{4}-\d{2}-\d{2}')

# (id, label, the tab the site opens first when this is the first thing ticked)
WELCOME_OPTIONS = (
    ('bots', 'Play against the bots', 'play'),
    ('review', 'Review my own hands', 'hands'),
    ('learn', 'Learn a new game', 'rules'),
    ('shortstack', 'Short-stack tournament practice', 'solver-tab'),
    ('solver', 'Solver study', 'solver-tab'),
    ('design', 'Design my own game', 'design'),
    ('looking', 'Just looking', 'research'),
)
CHOICES = {o[0]: o for o in WELCOME_OPTIONS}
START_DEFAULT = 'research'

TABS = ('research', 'play', 'hands', 'design', 'solver-tab', 'library', 'rules', 'hud', 'feed', 'news')
ABOUT = (('research', 'Learn'), ('play', 'Play'), ('hands', 'Hands'), ('design', 'Design'), ('solver-tab', 'Solver'), ('library', 'Experiments'),
         ('rules', 'Rules'), ('hud', 'My HUD'), ('feed', 'Site feed'), ('account', 'Account and sign-in'), ('other', 'Something else'))
ABOUT_IDS = {a[0] for a in ABOUT}

# id -> (question, what has to be true). One at a time, in this order, each at most once per account.
PROMPTS = (
    ('hands25', 'What is the most useful thing here so far?'),
    ('first_solve', 'What would have made that solve more useful to you?'),
    ('session3', 'What would make you come back tomorrow?'),
)
PROMPT_IDS = {p[0]: p[1] for p in PROMPTS}


class FeedbackError(ValueError):
    """A sentence for the person."""


# ---------------------------------------------------------------- checking what comes in
def clean_text(value, maximum, name='The text', required=False):
    """Plain text: control characters other than new lines are dropped, the ends trimmed. Returns '' for empty (an error when `required`)."""
    if type(value) is not str:
        raise FeedbackError(f'{name} must be text.')
    if len(value) > maximum * 4:
        raise FeedbackError(f'{name} is too long ({maximum} characters at most).')
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise FeedbackError(f'{name} has a character that cannot be stored.') from None
    text = value.replace('\r\n', '\n').replace('\r', '\n')
    text = ''.join(ch for ch in text if ch >= ' ' or ch == '\n').replace('\x7f', '').strip()
    if len(text) > maximum:
        raise FeedbackError(f'{name} is too long ({maximum} characters at most, this has {len(text)}).')
    if required and not text:
        raise FeedbackError('Write something first.')
    return text


def clean_choices(value):
    if not isinstance(value, list) or len(value) > len(WELCOME_OPTIONS) * 2:
        raise FeedbackError('The choices must be a list.')
    out = []
    for item in value:
        if type(item) is not str or item not in CHOICES:
            raise FeedbackError('One of those choices is not on the list.')
        if item not in out:
            out.append(item)
    return [o[0] for o in WELCOME_OPTIONS if o[0] in out]          # the card's order, whatever order they arrived in


def start_tab(choices):
    """The tab the site opens first: the first ticked choice in the card's order. Nothing else depends on the answer."""
    for ident, _, tab in WELCOME_OPTIONS:
        if ident in choices:
            return tab
    return START_DEFAULT


# ---------------------------------------------------------------- the changelog
_news_cache = {'mtime': None, 'entries': []}
_news_lock = threading.Lock()


def load_changelog(path=None):
    """Entries of `poker_lab/data/changelog.json` ({date, title, body, tab?}), newest first (the file's order breaks ties). Raises FeedbackError for a
    malformed file: it ships with the program, so a mistake there should be caught by the tests, not hidden."""
    raw = json.loads(Path(path or DATA).read_text(encoding='utf-8'))
    if not isinstance(raw, list):
        raise FeedbackError('The changelog must be a list.')
    out = []
    for i, item in enumerate(raw):
        if not isinstance(item, dict) or set(item) - {'date', 'title', 'body', 'tab'}:
            raise FeedbackError(f'Changelog entry {i + 1} has the wrong shape.')
        date, title, body, tab = item.get('date'), item.get('title'), item.get('body'), item.get('tab')
        if type(date) is not str or not DATE.fullmatch(date):
            raise FeedbackError(f'Changelog entry {i + 1} needs a date like 2026-12-05.')
        datetime.strptime(date, '%Y-%m-%d')
        if type(title) is not str or not title.strip() or len(title) > NEWS_TITLE_MAX:
            raise FeedbackError(f'Changelog entry {i + 1} needs a title of up to {NEWS_TITLE_MAX} characters.')
        if type(body) is not str or not body.strip() or len(body) > NEWS_BODY_MAX:
            raise FeedbackError(f'Changelog entry {i + 1} needs a body of up to {NEWS_BODY_MAX} characters.')
        if tab is not None and tab not in TABS:
            raise FeedbackError(f'Changelog entry {i + 1} names a tab that does not exist.')
        entry = {'date': date, 'title': title, 'body': body}
        if tab is not None:
            entry['tab'] = tab
        out.append(entry)
    return [e for _, e in sorted(enumerate(out), key=lambda p: (p[1]['date'], -p[0]), reverse=True)]


def changelog():
    """The shipped entries, read again only when the file changes."""
    try:
        mtime = DATA.stat().st_mtime
    except OSError:
        return []
    with _news_lock:
        if _news_cache['mtime'] != mtime:
            try:
                _news_cache['entries'] = load_changelog()
            except (ValueError, OSError):
                _news_cache['entries'] = []
            _news_cache['mtime'] = mtime
        return list(_news_cache['entries'])


def news_view(seen=None):
    """The page's data. `seen` is the newest date this account has opened the page at ('' for never); None for local mode, where the browser keeps it."""
    entries = changelog()
    newest = entries[0]['date'] if entries else ''
    out = {'entries': entries, 'newest': newest}
    if seen is not None:
        out['seen'] = seen
        out['unseen'] = sum(1 for e in entries if e['date'] > seen)
    return out


def local_route(name, data):
    """Local mode: the "What's new" page only. The browser remembers the newest date it has shown."""
    if name == 'news':
        return news_view(None)
    raise ValueError('That is only available on a site with accounts.')


# ---------------------------------------------------------------- the store
class FeedbackStore:
    def __init__(self, site):
        self.site = site

    # welcome
    def welcome(self, uid):
        with self.site.conn() as c:
            row = c.execute('SELECT choices, note, skipped, ts, updated FROM fb_welcome WHERE user_id = ?', (uid,)).fetchone()
        if row is None:
            return None
        return {'choices': json.loads(row['choices']), 'text': row['note'], 'skipped': bool(row['skipped']), 'at': row['ts'], 'updated': row['updated']}

    def save_welcome(self, uid, choices, note, skipped, now):
        with self.site.tx() as c:
            if c.execute('SELECT 1 FROM users WHERE id = ?', (uid,)).fetchone() is None:
                raise FeedbackError('Unknown account.')
            c.execute('INSERT INTO fb_welcome (user_id, choices, note, skipped, ts, updated) VALUES (?,?,?,?,?,?) '
                      'ON CONFLICT(user_id) DO UPDATE SET choices = excluded.choices, note = excluded.note, skipped = excluded.skipped, updated = excluded.updated',
                      (uid, json.dumps(choices), note, 1 if skipped else 0, now, now))

    # visits and what has been seen
    def visit(self, uid, now):
        """Count a session: the first visit, or one at least SESSION_GAP seconds after the last. Returns the session count."""
        with self.site.tx() as c:
            row = c.execute('SELECT sessions, last_visit FROM fb_visits WHERE user_id = ?', (uid,)).fetchone()
            if row is None:
                c.execute('INSERT INTO fb_visits (user_id, sessions, last_visit) VALUES (?,1,?)', (uid, now))
                return 1
            sessions = row['sessions']
            if row['last_visit'] is None or now - row['last_visit'] >= SESSION_GAP:
                sessions += 1
            c.execute('UPDATE fb_visits SET sessions = ?, last_visit = ? WHERE user_id = ?', (sessions, now, uid))
            return sessions

    def sessions(self, uid):
        with self.site.conn() as c:
            row = c.execute('SELECT sessions FROM fb_visits WHERE user_id = ?', (uid,)).fetchone()
        return row['sessions'] if row else 0

    def news_seen(self, uid):
        with self.site.conn() as c:
            row = c.execute('SELECT news_seen FROM fb_visits WHERE user_id = ?', (uid,)).fetchone()
        return row['news_seen'] if row else ''

    def set_news_seen(self, uid, date):
        with self.site.tx() as c:
            c.execute('INSERT INTO fb_visits (user_id, sessions, news_seen) VALUES (?,0,?) ON CONFLICT(user_id) DO UPDATE SET news_seen = '
                      'CASE WHEN excluded.news_seen > fb_visits.news_seen THEN excluded.news_seen ELSE fb_visits.news_seen END', (uid, date))

    # what the account has done (read from the site's own per-account counters)
    def counts(self, uid):
        with self.site.conn() as c:
            rows = c.execute("SELECT key, SUM(value) AS v FROM user_activity WHERE user_id = ? AND key IN ('hands','solves') GROUP BY key", (uid,)).fetchall()
        got = {r['key']: r['v'] for r in rows}
        return {'hands': got.get('hands', 0), 'solves': got.get('solves', 0)}

    # prompts
    def prompt_states(self, uid):
        with self.site.conn() as c:
            return {r['prompt']: (r['state'], r['ts']) for r in c.execute('SELECT prompt, state, ts FROM fb_prompts WHERE user_id = ?', (uid,))}

    def show_prompt(self, uid, prompt, now):
        """Mark a prompt shown. False when it was already shown (in any state): each is shown once."""
        with self.site.tx() as c:
            if c.execute('SELECT 1 FROM fb_prompts WHERE user_id = ? AND prompt = ?', (uid, prompt)).fetchone():
                return False
            c.execute("INSERT INTO fb_prompts (user_id, prompt, state, ts) VALUES (?,?, 'shown', ?)", (uid, prompt, now))
        return True

    def close_prompt(self, uid, prompt, state, now, item=None):
        """Move a shown prompt to answered or dismissed (once). `item` is the answer to store with it."""
        with self.site.tx() as c:
            row = c.execute('SELECT state FROM fb_prompts WHERE user_id = ? AND prompt = ?', (uid, prompt)).fetchone()
            if row is None or row['state'] != 'shown':
                return False
            c.execute('UPDATE fb_prompts SET state = ?, ts = ? WHERE user_id = ? AND prompt = ?', (state, now, uid, prompt))
            if item is not None:
                c.execute("INSERT INTO fb_items (user_id, kind, prompt, about, tab, text, ts) VALUES (?, 'prompt', ?, '', ?, ?, ?)",
                          (uid, prompt, item['tab'], item['text'], now))
        return True

    # thoughts
    def add_thought(self, uid, about, tab, text, now, hour_limit=THOUGHTS_PER_HOUR, day_limit=THOUGHTS_PER_DAY):
        """Store one thought unless the account has sent too many. Returns the id, or None when it is over the limit."""
        with self.site.tx() as c:
            hour = c.execute("SELECT COUNT(*) FROM fb_items WHERE user_id = ? AND kind = 'thought' AND ts > ?", (uid, now - 3600)).fetchone()[0]
            day = c.execute("SELECT COUNT(*) FROM fb_items WHERE user_id = ? AND kind = 'thought' AND ts > ?", (uid, now - 86400)).fetchone()[0]
            if hour >= hour_limit or day >= day_limit:
                return None
            cur = c.execute("INSERT INTO fb_items (user_id, kind, about, tab, text, ts) VALUES (?, 'thought', ?, ?, ?, ?)", (uid, about, tab, text, now))
            return cur.lastrowid

    # admin
    def items(self, kind='', prompt='', uid='', unread=False, limit=ADMIN_ITEMS, offset=0):
        where, args = [], []
        if kind:
            where.append('i.kind = ?')
            args.append(kind)
        if prompt:
            where.append('i.prompt = ?')
            args.append(prompt)
        if uid:
            where.append('i.user_id = ?')
            args.append(uid)
        if unread:
            where.append('i.read = 0')
        clause = (' WHERE ' + ' AND '.join(where)) if where else ''
        with self.site.conn() as c:
            total = c.execute('SELECT COUNT(*) FROM fb_items i' + clause, args).fetchone()[0]
            rows = c.execute('SELECT i.id, i.user_id, i.kind, i.prompt, i.about, i.tab, i.text, i.ts, i.read, u.name, u.email FROM fb_items i '
                             'JOIN users u ON u.id = i.user_id' + clause + ' ORDER BY i.ts DESC, i.id DESC LIMIT ? OFFSET ?', args + [limit, offset]).fetchall()
            unread_total = c.execute('SELECT COUNT(*) FROM fb_items WHERE read = 0').fetchone()[0]
        return [dict(r) for r in rows], total, unread_total

    def mark_read(self, ids=None, kind='', prompt='', uid='', read=True):
        """Mark items read (or unread): the given ids, or every item matching the filters when `ids` is None. Returns how many changed."""
        with self.site.tx() as c:
            if ids is not None:
                if not ids:
                    return 0
                marks = ','.join('?' * len(ids))
                cur = c.execute(f'UPDATE fb_items SET read = ? WHERE id IN ({marks})', [1 if read else 0] + list(ids))
                return cur.rowcount
            where, args = [], []
            for column, value in (('kind', kind), ('prompt', prompt), ('user_id', uid)):
                if value:
                    where.append(f'{column} = ?')
                    args.append(value)
            clause = (' WHERE ' + ' AND '.join(where)) if where else ''
            return c.execute('UPDATE fb_items SET read = ?' + clause, [1 if read else 0] + args).rowcount

    def accounts(self):
        """One row per account for the admin table: who, when joined and last seen, hands played, sessions, the welcome answer, items sent."""
        with self.site.conn() as c:
            users = c.execute('SELECT id, name, email, created_at, last_seen, disabled FROM users ORDER BY created_at DESC LIMIT ?', (ADMIN_ACCOUNTS,)).fetchall()
            hands = {r['user_id']: r['v'] for r in c.execute("SELECT user_id, SUM(value) AS v FROM user_activity WHERE key = 'hands' GROUP BY user_id")}
            visits = {r['user_id']: r['sessions'] for r in c.execute('SELECT user_id, sessions FROM fb_visits')}
            welcome = {r['user_id']: r for r in c.execute('SELECT user_id, choices, note, skipped, ts FROM fb_welcome')}
            sent = {r['user_id']: (r['n'], r['unread']) for r in c.execute('SELECT user_id, COUNT(*) AS n, SUM(read = 0) AS unread FROM fb_items GROUP BY user_id')}
        out = []
        for u in users:
            w = welcome.get(u['id'])
            n, unread = sent.get(u['id'], (0, 0))
            out.append({'id': u['id'], 'name': u['name'], 'email': u['email'], 'joined': u['created_at'], 'last_seen': u['last_seen'], 'disabled': bool(u['disabled']),
                        'hands': hands.get(u['id'], 0), 'sessions': visits.get(u['id'], 0), 'items': n, 'unread': unread or 0,
                        'welcome': None if w is None else {'choices': json.loads(w['choices']), 'text': w['note'], 'skipped': bool(w['skipped']), 'at': w['ts']}})
        return out


# ---------------------------------------------------------------- the service the server calls
class FeedbackService:
    ACCOUNT_ROUTES = ('welcome-get', 'welcome-save', 'thought', 'prompt-due', 'prompt-answer', 'prompt-dismiss', 'news', 'news-seen')
    WRITES = frozenset(('welcome-save', 'thought', 'prompt-answer', 'prompt-dismiss', 'news-seen'))

    def __init__(self, guard):
        self.g = guard
        self.store = FeedbackStore(guard.site)

    def now(self):
        return self.g.clock().timestamp()

    # ---- the account side: POST /api/feedback/<name>
    def route(self, ctx, name, data):
        if name not in self.ACCOUNT_ROUTES:
            raise ValueError('Unknown operation')
        user = ctx.user
        readonly = bool(user['readonly'])
        if name in self.WRITES and readonly:
            raise QuotaError(self.g.read_only_message(ctx), 403, code='read-only')
        try:
            return getattr(self, '_' + name.replace('-', '_'))(ctx, user, data)
        except FeedbackError as exc:
            raise ValueError(str(exc)) from None

    # ---- hand in progress
    def hand_live(self, uid):
        """True when this account has a hand dealt in the last half hour that is not finished. Prompts and the welcome never appear then."""
        try:
            history = self.g.bundles.get(uid).lab.history
            conn = history.connect(create=False) if history is not None else None
            if conn is None:
                return False
            try:
                rows = conn.execute("SELECT played_at FROM hands WHERE status = 'live'").fetchall()
            finally:
                conn.close()
        except (sqlite3.Error, AttributeError, OSError):
            return False
        now = datetime.now(timezone.utc)
        for row in rows:
            try:
                dealt = datetime.strptime(str(row['played_at'])[:19], '%Y-%m-%dT%H:%M:%S').replace(tzinfo=timezone.utc)
            except ValueError:
                return True
            if (now - dealt).total_seconds() < LIVE_WINDOW:
                return True
        return False

    # ---- welcome
    def _welcome_view(self, user):
        answer = self.store.welcome(user['id'])
        return {'options': [{'id': o[0], 'label': o[1]} for o in WELCOME_OPTIONS], 'max_text': WELCOME_TEXT_MAX, 'answer': answer,
                'tab': start_tab(answer['choices']) if answer and not answer['skipped'] else START_DEFAULT}

    def _welcome_get(self, ctx, user, data):
        """The card's data. `due` is true once per account (until it is saved or skipped), never for a read-only account and never during a hand.
        {visit: true}, sent once when the page loads, counts a session."""
        if data.get('visit') is True and not user['readonly']:
            self.store.visit(user['id'], self.now())
        out = self._welcome_view(user)
        busy = self.hand_live(user['id'])
        out['busy'] = busy
        out['due'] = out['answer'] is None and not user['readonly'] and not busy
        return out

    def _welcome_save(self, ctx, user, data):
        if data.get('skip') is True:
            if self.store.welcome(user['id']) is None:
                self.store.save_welcome(user['id'], [], '', True, self.now())
            return {'ok': True, **self._welcome_view(user)}
        choices = clean_choices(data.get('choices', []))
        note = clean_text(data.get('text', ''), WELCOME_TEXT_MAX, 'The line of text')
        if not choices and not note:
            raise FeedbackError('Tick something, write a line, or press Skip.')
        self.store.save_welcome(user['id'], choices, note, False, self.now())
        return {'ok': True, **self._welcome_view(user)}

    # ---- send a thought
    def _thought(self, ctx, user, data):
        text = clean_text(data.get('text', ''), THOUGHT_MAX, 'Your thought', required=True)
        about = data.get('about', '')
        if about not in ('', *ABOUT_IDS):
            raise FeedbackError('Choose one of the listed subjects, or leave it empty.')
        tab = data.get('tab', '')
        if tab not in ('', *TABS):
            raise FeedbackError('Choose one of the tabs of the site.')
        if self.store.add_thought(user['id'], about, tab, text, self.now()) is None:
            raise QuotaError('You have sent several thoughts in a short time. Wait a little and send it again.', 429, code='rate', retry_after=60)
        return {'ok': True}

    # ---- the three prompts
    def _prompt_due(self, ctx, user, data):
        """The one prompt to show now, or None. Each is shown once per account (this call is what marks it shown), only when its count is reached, never
        during a hand, never while the welcome is still waiting, and not within ten minutes of another. `more` says whether any is left to come."""
        uid = user['id']
        states = self.store.prompt_states(uid)
        more = any(p not in states for p, _ in PROMPTS)
        out = {'prompt': None, 'more': more and not user['readonly']}
        if not more or user['readonly'] or self.store.welcome(uid) is None or self.hand_live(uid):
            return out
        now = self.now()
        if any(now - ts < PROMPT_GAP for _, ts in states.values()):
            return out
        counts = self.store.counts(uid)
        reached = {'hands25': counts['hands'] >= 25, 'first_solve': counts['solves'] >= 1, 'session3': self.store.sessions(uid) >= 3}
        for ident, question in PROMPTS:
            if ident not in states and reached[ident] and self.store.show_prompt(uid, ident, now):
                out['prompt'] = {'id': ident, 'question': question, 'max_text': PROMPT_TEXT_MAX}
                out['more'] = any(p not in self.store.prompt_states(uid) for p, _ in PROMPTS)
                break
        return out

    def _prompt_ident(self, data):
        ident = data.get('prompt')
        if type(ident) is not str or ident not in PROMPT_IDS:
            raise FeedbackError('That is not one of the questions.')
        return ident

    def _prompt_answer(self, ctx, user, data):
        ident = self._prompt_ident(data)
        text = clean_text(data.get('text', ''), PROMPT_TEXT_MAX, 'Your answer', required=True)
        tab = data.get('tab', '')
        if tab not in ('', *TABS):
            raise FeedbackError('Choose one of the tabs of the site.')
        if not self.store.close_prompt(user['id'], ident, 'answered', self.now(), {'text': text, 'tab': tab}):
            raise FeedbackError('That question is not open.')
        return {'ok': True}

    def _prompt_dismiss(self, ctx, user, data):
        ident = self._prompt_ident(data)
        if not self.store.close_prompt(user['id'], ident, 'dismissed', self.now()):
            raise FeedbackError('That question is not open.')
        return {'ok': True}

    # ---- what's new
    def _news(self, ctx, user, data):
        return news_view(self.store.news_seen(user['id']))

    def _news_seen(self, ctx, user, data):
        newest = news_view()['newest']
        if newest:
            self.store.set_news_seen(user['id'], newest)
        return {'ok': True, **news_view(self.store.news_seen(user['id']))}

    # ---- the admin side: /api/admin/feedback, /api/admin/feedback/read, GET /api/admin/feedback-export
    def _filters(self, data):
        kind = data.get('kind', '')
        if kind not in ('', 'thought', 'prompt'):
            raise ValueError('kind must be thought or prompt, or empty')
        prompt = data.get('prompt', '')
        if prompt not in ('', *PROMPT_IDS):
            raise ValueError('That is not one of the questions.')
        uid = data.get('account', '')
        if type(uid) is not str or (uid and not re.fullmatch(r'[0-9a-f]{16}', uid)):
            raise ValueError('account must be an account id')
        unread = data.get('unread', False)
        if type(unread) is not bool:
            raise ValueError('unread must be true or false')
        return kind, prompt, uid, unread

    @staticmethod
    def _where(item):
        if item['kind'] == 'prompt':
            return PROMPT_IDS.get(item['prompt'], item['prompt'])
        label = dict(ABOUT).get(item['about'], '') if item['about'] else ''
        sent = dict(ABOUT).get(item['tab'], item['tab']) if item['tab'] else ''
        return f'About: {label}' + (f' (sent from {sent})' if sent and sent != label else '') if label else (f'Sent from {sent}' if sent else '')

    def _item(self, row):
        return {'id': row['id'], 'ts': row['ts'], 'kind': row['kind'], 'prompt': row['prompt'], 'question': PROMPT_IDS.get(row['prompt'], ''),
                'about': row['about'], 'tab': row['tab'], 'where': self._where(row), 'account': row['name'], 'account_id': row['user_id'], 'email': row['email'],
                'text': row['text'], 'read': bool(row['read'])}

    def admin(self, ctx, name, data):
        if name == 'feedback':
            kind, prompt, uid, unread = self._filters(data)
            limit = data.get('limit', 200)
            offset = data.get('offset', 0)
            if type(limit) is not int or not 1 <= limit <= ADMIN_ITEMS or type(offset) is not int or not 0 <= offset <= 10 ** 7:
                raise ValueError('limit must be 1 to %d and offset a whole number' % ADMIN_ITEMS)
            rows, total, unread_total = self.store.items(kind, prompt, uid, unread, limit, offset)
            accounts = self.store.accounts()
            counts = {o[0]: 0 for o in WELCOME_OPTIONS}
            answered = skipped = 0
            for a in accounts:
                w = a['welcome']
                if w is None:
                    continue
                if w['skipped']:
                    skipped += 1
                    continue
                answered += 1
                for c in w['choices']:
                    if c in counts:
                        counts[c] += 1
            return {'accounts': accounts, 'items': [self._item(r) for r in rows], 'count': total, 'unread': unread_total,
                    'totals': {'accounts': len(accounts), 'answered': answered, 'skipped': skipped, 'not_asked': len(accounts) - answered - skipped,
                               'choices': [{'id': o[0], 'label': o[1], 'count': counts[o[0]]} for o in WELCOME_OPTIONS]},
                    'filters': {'prompts': [{'id': p, 'question': q} for p, q in PROMPTS], 'kinds': ['thought', 'prompt']}}
        if name == 'feedback/read':
            read = data.get('read', True)
            if type(read) is not bool:
                raise ValueError('read must be true or false')
            ids = data.get('ids')
            if ids is not None:
                if not isinstance(ids, list) or len(ids) > ADMIN_ITEMS or any(type(i) is not int or isinstance(i, bool) for i in ids):
                    raise ValueError('ids must be a list of whole numbers')
                return {'ok': True, 'changed': self.store.mark_read(ids=ids, read=read)}
            kind, prompt, uid, _ = self._filters(data)
            return {'ok': True, 'changed': self.store.mark_read(None, kind, prompt, uid, read)}
        raise ValueError('Unknown operation')

    def export_csv(self, query):
        """The admin's CSV of the items matching the filters in the query string (kind, prompt, account, unread). Cells that a spreadsheet would read as a
        formula are marked with a leading apostrophe."""
        from urllib.parse import parse_qs
        q = {k: v[0] for k, v in parse_qs(query).items()}
        kind, prompt, uid, unread = self._filters({'kind': q.get('kind', ''), 'prompt': q.get('prompt', ''), 'account': q.get('account', ''),
                                                    'unread': q.get('unread') == '1'})
        rows, _, _ = self.store.items(kind, prompt, uid, unread, 100000, 0)
        out = io.StringIO()
        writer = csv.writer(out, lineterminator='\r\n')
        writer.writerow(['when (UTC)', 'kind', 'question', 'subject', 'sent from', 'account', 'email', 'read', 'text'])

        def safe(value):
            value = str(value)
            return "'" + value if value[:1] in ('=', '+', '-', '@', '\t', '\r') else value
        about, tabs = dict(ABOUT), dict(ABOUT)
        for row in rows:
            writer.writerow([datetime.fromtimestamp(row['ts'], timezone.utc).strftime('%Y-%m-%d %H:%M:%S'), row['kind'], safe(PROMPT_IDS.get(row['prompt'], '')),
                             about.get(row['about'], ''), tabs.get(row['tab'], row['tab']), safe(row['name']), safe(row['email']), 'yes' if row['read'] else 'no',
                             safe(row['text'])])
        return out.getvalue().encode('utf-8-sig')
