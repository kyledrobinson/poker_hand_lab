"""Server mode: accounts, sessions, invites, plans, entitlements, usage and the audit log, all in `site.db`.

Standard library only: hashlib.scrypt for passwords, secrets for tokens, hmac for constant-time compares, sqlite3.
Nothing in this file logs or returns a password, a session token, a reset token or an invite code after it was shown
once. Session tokens, reset tokens and invite codes are stored only as SHA-256 digests.
"""
import base64
import calendar
from contextlib import contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time

from . import quota

SESSION_IDLE = 14 * 86400
SESSION_ABSOLUTE = 60 * 86400
RESET_LIFETIME = 24 * 3600
TOUCH_EVERY = 60                      # seconds between `last_seen` writes for one session
MIN_PASSWORD = 10
MAX_PASSWORD = 200
SCRYPT = {'n': 2 ** 15, 'r': 8, 'p': 1}
SCRYPT_LENGTH = 32
INVITE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'      # no 0/O/1/I
EMAIL_SHAPE = re.compile(r"[^@\s<>\"'\\\x00-\x1f]{1,64}@[^@\s<>\"'\\\x00-\x1f]{1,189}\.[^@\s<>\"'\\\x00-\x1f]{2,24}")
USER_ID = re.compile(r'[0-9a-f]{16}')
PLAN_KEY = re.compile(r'[a-z][a-z0-9_-]{1,23}')

# A short list of passwords people really choose, written out here (lower case, compared lower-cased). Only entries
# of MIN_PASSWORD characters or more could ever matter; shorter ones are refused by the length rule anyway.
COMMON_PASSWORDS = frozenset('''
password123 password1234 password12345 password123456 passw0rd123 p@ssword123 p@ssw0rd123 password1! password! password@123
1234567890 12345678910 123456789012 1234567890123 12345678901 0123456789 0987654321 9876543210 1122334455 1111111111 0000000000
2222222222 1212121212 1231231231 123123123123 123456789a 123456789q 1q2w3e4r5t 1qaz2wsx3edc 1qazxsw23edc zaq12wsxcde 1q2w3e4r5t6y
qwertyuiop qwertyuiop1 qwerty1234 qwerty12345 qwerty123456 qwertyuiop123 qwertyuiopasdfghjkl asdfghjkl asdfghjkl1 asdfghjkl123 asdfghjkl;'
zxcvbnm123 zxcvbnmasdf qazwsxedcrfv qazwsxedc123 qwe123qwe123 qweasdzxc123 qweqweqwe1 abcdefghij abcdefghijk abcd123456 abcd1234567 abc1234567
iloveyou123 iloveyou1234 iloveyou12345 iloveyou! iloveyou2 iloveyou69 iloveyou143 ilovemyself ilovemyfamily ilovejesus ilovegod123 ilovemom123
welcome123 welcome1234 welcome12345 welcome@123 welcome123! letmein123 letmein1234 letmein12345 letmeinplease changeme123 changeme1234 changeme!
administrator administrator1 administrator123 admin123456 admin1234567 admin@123456 adminadmin adminadmin1 adminadmin123 rootroot123 superuser123
monkey12345 monkey123456 dragon12345 dragon123456 football123 football1234 baseball123 basketball1 basketball123 soccer12345 hockey12345
princess123 princess1234 sunshine123 sunshine1234 superman123 superman1234 batman12345 batman123456 starwars123 starwars1234 pokemon123 pokemon1234
trustno1234 trustno12345 mustang1234 michael1234 jennifer123 jordan12345 charlie1234 matthew1234 jessica1234 daniel12345 thomas12345 andrew12345
michelle123 ashley12345 nicole12345 hannah12345 brandon1234 samantha123 chocolate1 chocolate123 butterfly1 butterfly123 mypassword1 mypassword12
mypassword123 mypassword1234 thepassword1 passwordpassword password1password passwordabc1 passwordqwerty pass123456 pass1234567 pass12345678
test123456 test1234567 testtest123 testing1234 testing12345 qwertyqwerty 1password1 1password12 123qweasdzxc 123qwe123qwe 123qwe!@#qwe 1234qwer1234
11111111111 22222222222 12341234123 123412341234 112233445566 123454321123 987654321987 147258369147 1472583690 159753456852 741852963741 7894561230
4815162342 0147852369 9638527410 1357924680 2468013579 0192837465 5555555555 6666666666 7777777777 8888888888 9999999999 1234512345 1234554321
pokerface123 pokerface1234 pokerhandlab1 pokerplayer1 pokerplayer12 pokerstars123 texasholdem1 texasholdem123 holdem12345 allin123456 allin1234567
letmeinletmein loginlogin123 hello12345 hello123456 hello1234567 helloworld1 helloworld123 helloworld12 iamtheadmin1 secretpassword secret12345 secret123456
football1234567 basketball1234 trustnoone1 whatever123 whatever1234 internet123 internet1234 computer123 computer1234 corvette123 cheese12345
'''.split())


class AuthError(Exception):
    """A refusal that is safe to show to the person as written."""

    def __init__(self, message, status=400, retry_after=None):
        super().__init__(message)
        self.message, self.status, self.retry_after = message, status, retry_after


def now():
    return int(time.time())


def sha256(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


# ---------------------------------------------------------------- passwords
_HASHING = threading.BoundedSemaphore(2)       # scrypt is deliberately costly: never more than two at once


def _scrypt(password, salt, n, r, p):
    with _HASHING:
        return hashlib.scrypt(password.encode('utf-8'), salt=salt, n=n, r=r, p=p, dklen=SCRYPT_LENGTH,
                              maxmem=256 * n * r + 2 ** 20)


def hash_password(password, params=None):
    p = params or SCRYPT
    salt = secrets.token_bytes(16)
    digest = _scrypt(password, salt, p['n'], p['r'], p['p'])
    return '$'.join(('scrypt', str(p['n']), str(p['r']), str(p['p']),
                     base64.b64encode(salt).decode(), base64.b64encode(digest).decode()))


def verify_password(password, stored, params=None):
    """(matches, needs_rehash). Constant-time comparison of the derived keys."""
    wanted = params or SCRYPT
    try:
        scheme, n, r, p, salt, digest = stored.split('$')
        n, r, p = int(n), int(r), int(p)
        salt, digest = base64.b64decode(salt), base64.b64decode(digest)
        if scheme != 'scrypt' or n < 2 or n & (n - 1) or r < 1 or p < 1 or n > 2 ** 20:
            raise ValueError
    except (ValueError, TypeError):
        return False, False
    got = _scrypt(password, salt, n, r, p)
    ok = hmac.compare_digest(got, digest)
    return ok, ok and (n, r, p) != (wanted['n'], wanted['r'], wanted['p'])


def check_password_rules(password, email='', name=''):
    """Raises AuthError with the reason. At least 10 characters, not a very common password, not built from the
    person's own email or name, not one character repeated or a plain run."""
    if type(password) is not str:
        raise AuthError('The password must be text.')
    if len(password) < MIN_PASSWORD:
        raise AuthError(f'The password must be at least {MIN_PASSWORD} characters long.')
    if len(password) > MAX_PASSWORD:
        raise AuthError(f'The password can be at most {MAX_PASSWORD} characters long.')
    low = password.lower()
    local = email.split('@')[0].lower() if email else ''
    if low in COMMON_PASSWORDS or low.rstrip('!1.') in COMMON_PASSWORDS:
        raise AuthError('That password is on the list of very common passwords. Choose something less guessable.')
    if len(set(low)) <= 2:
        raise AuthError('That password is too repetitive. Choose something less guessable.')
    if (local and len(local) >= 4 and low in (local, email.lower())) or (name and low == name.lower()):
        raise AuthError('The password must not be your email address or your name.')
    runs = '0123456789abcdefghijklmnopqrstuvwxyz'
    if low in runs or low in runs[::-1] or low in 'qwertyuiopasdfghjklzxcvbnm':
        raise AuthError('That password is a plain run of keys. Choose something less guessable.')


def clean_email(value):
    if type(value) is not str:
        raise AuthError('Enter a valid email address.')
    email = value.strip().lower()
    if len(email) > 254 or not EMAIL_SHAPE.fullmatch(email):
        raise AuthError('Enter a valid email address.')
    return email


def clean_name(value):
    if type(value) is not str:
        raise AuthError('Enter a display name.')
    name = ' '.join(value.split())
    if not 1 <= len(name) <= 40 or any(ord(c) < 32 or c in '<>' for c in name):
        raise AuthError('The display name must be 1 to 40 characters, without < or >.')
    return name


# ---------------------------------------------------------------- the database
SCHEMA = [
    """CREATE TABLE users (
        id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE, name TEXT NOT NULL, pw_hash TEXT NOT NULL,
        created_at INTEGER NOT NULL, last_seen INTEGER, disabled INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE sessions (
        token_hash TEXT PRIMARY KEY, sid TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at INTEGER NOT NULL, last_seen INTEGER NOT NULL, ip TEXT, agent TEXT)""",
    "CREATE INDEX sessions_user ON sessions(user_id)",
    """CREATE TABLE invites (
        id INTEGER PRIMARY KEY AUTOINCREMENT, code_hash TEXT NOT NULL UNIQUE, hint TEXT NOT NULL, max_uses INTEGER NOT NULL,
        uses INTEGER NOT NULL DEFAULT 0, expires_at INTEGER, plan TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
        created_by TEXT, created_at INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE reset_tokens (
        token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0)""",
    "CREATE TABLE plans (key TEXT PRIMARY KEY, name TEXT NOT NULL, limits_json TEXT NOT NULL)",
    """CREATE TABLE entitlements (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        plan TEXT NOT NULL, granted_at INTEGER NOT NULL, expires_at INTEGER,
        source TEXT NOT NULL CHECK (source IN ('invite','admin','payment')), reference TEXT NOT NULL DEFAULT '')""",
    "CREATE INDEX entitlements_user ON entitlements(user_id)",
    """CREATE TABLE usage (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL, cpu_seconds REAL NOT NULL DEFAULT 0,
        gpu_seconds REAL NOT NULL DEFAULT 0, vision_reads INTEGER NOT NULL DEFAULT 0, vision_micro_usd INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, day))""",
    """CREATE TABLE vision_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, ts INTEGER NOT NULL, input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0, est_micro_usd INTEGER NOT NULL DEFAULT 0, ok INTEGER NOT NULL DEFAULT 0)""",
    "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE audit (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER NOT NULL, actor TEXT NOT NULL, action TEXT NOT NULL,
        target TEXT NOT NULL DEFAULT '', detail TEXT NOT NULL DEFAULT '', ip TEXT NOT NULL DEFAULT '')""",
    """CREATE TRIGGER audit_no_update BEFORE UPDATE ON audit BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END""",
    """CREATE TRIGGER audit_no_delete BEFORE DELETE ON audit BEGIN SELECT RAISE(ABORT, 'the audit log is append-only'); END""",
]
SCHEMA_VERSION = 6                      # 2: usage.gpu_seconds (GPU seconds accounted like CPU seconds); 3: the activity counters; 4: the graphics card queue, the worker token, solve events and feedback; 5: the welcome answer, thoughts and prompt answers; 6: hands sent from one account to another
# Added at version 3 (docs/HUD_SPEC.md, stage C). Created with IF NOT EXISTS on every start, so an older site.db gains them without a migration step.
# site_activity: the site's daily counters, what everyone sees as totals. user_activity: the same counters per account, read only by the admin's
# table and by the count of accounts behind a total; it goes when the account goes.
EXTRA_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS site_activity (
        day TEXT NOT NULL, key TEXT NOT NULL, value INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (day, key))""",
    """CREATE TABLE IF NOT EXISTS user_activity (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL, key TEXT NOT NULL, value INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (user_id, day, key))""",
    "CREATE INDEX IF NOT EXISTS user_activity_by_day ON user_activity(day, key)",
    # Added at version 4 (docs/GPU_WORKER_SPEC.md). Purely additive, so a version 3 file gains them on the next start.
    # gpu_worker: the one worker's token, stored only as a SHA-256 digest (the token has 256 bits of its own, so a plain digest is enough, as for sessions).
    """CREATE TABLE IF NOT EXISTS gpu_worker (
        id INTEGER PRIMARY KEY CHECK (id = 1), token_hash TEXT NOT NULL, created_at INTEGER NOT NULL,
        last_seen REAL, device TEXT NOT NULL DEFAULT '', version_ok INTEGER, info_json TEXT NOT NULL DEFAULT '{}')""",
    # gpu_jobs: the site-wide queue of solves that asked for the graphics card. The solve itself (inputs, folder, result) stays in the account's own
    # database and folder; this is only the line, the lease and the seconds used. `priority` is the plan's queue_priority when the job was queued.
    """CREATE TABLE IF NOT EXISTS gpu_jobs (
        id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, solve_id TEXT NOT NULL, street TEXT NOT NULL,
        priority INTEGER NOT NULL DEFAULT 0,
        state TEXT NOT NULL CHECK (state IN ('queued','leased','done','failed','cancelled')),
        queued_at REAL NOT NULL, leased_at REAL, lease_id TEXT, lease_expires REAL, finished_at REAL,
        requeues INTEGER NOT NULL DEFAULT 0, budget REAL, state_mb REAL NOT NULL DEFAULT 0, dtype TEXT, resume INTEGER NOT NULL DEFAULT 0,
        seconds REAL NOT NULL DEFAULT 0, gpu_seconds REAL NOT NULL DEFAULT 0, gpu_reported REAL NOT NULL DEFAULT 0,
        progress_json TEXT NOT NULL DEFAULT '{}', hold TEXT NOT NULL DEFAULT '', reason TEXT NOT NULL DEFAULT '')""",
    "CREATE INDEX IF NOT EXISTS gpu_jobs_line ON gpu_jobs(state, priority DESC, queued_at)",
    "CREATE INDEX IF NOT EXISTS gpu_jobs_solve ON gpu_jobs(solve_id)",
    # solve_events: one row each time a solve is asked for, finishes, fails or is cancelled, on either engine; the admin's usage figures read it.
    # user_id has no foreign key: an account that goes leaves the counts and loses its name (set to '').
    """CREATE TABLE IF NOT EXISTS solve_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, day TEXT NOT NULL, user_id TEXT NOT NULL DEFAULT '', solve_id TEXT NOT NULL,
        engine TEXT NOT NULL CHECK (engine IN ('processor','card')), street TEXT NOT NULL DEFAULT '',
        event TEXT NOT NULL CHECK (event IN ('asked','finished','failed','cancelled')), wait_seconds REAL, run_seconds REAL)""",
    "CREATE INDEX IF NOT EXISTS solve_events_day ON solve_events(day, engine, event)",
    "CREATE INDEX IF NOT EXISTS solve_events_solve ON solve_events(solve_id, event)",
    # solve_feedback: "Was this solve useful?", at most one row per solve (an answer, or a dismissal with useful NULL). Goes with the account.
    """CREATE TABLE IF NOT EXISTS solve_feedback (
        solve_id TEXT NOT NULL, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, ts REAL NOT NULL, street TEXT NOT NULL DEFAULT '',
        engine TEXT NOT NULL DEFAULT '', useful INTEGER, note TEXT NOT NULL DEFAULT '', wait_seconds REAL, run_seconds REAL,
        PRIMARY KEY (user_id, solve_id))""",
    "CREATE INDEX IF NOT EXISTS solve_feedback_ts ON solve_feedback(ts)",
    # Added at version 5 (docs/ONBOARDING_SPEC.md). Purely additive. Read only by the admin's "Testers and feedback" page; nothing here feeds the site-wide
    # totals, the feed or any page a tester can see. Every table goes with the account (foreign keys).
    # fb_welcome: the answer to "What do you most want from this?" (choices as a JSON list of ids, one line of text), or that the card was skipped.
    """CREATE TABLE IF NOT EXISTS fb_welcome (
        user_id TEXT NOT NULL PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, choices TEXT NOT NULL DEFAULT '[]', note TEXT NOT NULL DEFAULT '',
        skipped INTEGER NOT NULL DEFAULT 0, ts REAL NOT NULL, updated REAL NOT NULL)""",
    # fb_visits: how many sessions (visits at least 30 minutes apart) the account has had, and the newest changelog date it has seen.
    """CREATE TABLE IF NOT EXISTS fb_visits (
        user_id TEXT NOT NULL PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE, sessions INTEGER NOT NULL DEFAULT 0, last_visit REAL,
        news_seen TEXT NOT NULL DEFAULT '')""",
    # fb_prompts: each one-question prompt, once per account: shown, then answered or dismissed. A row, in any state, means it is never asked again.
    """CREATE TABLE IF NOT EXISTS fb_prompts (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, prompt TEXT NOT NULL, state TEXT NOT NULL CHECK (state IN ('shown','answered','dismissed')),
        ts REAL NOT NULL, PRIMARY KEY (user_id, prompt))""",
    # fb_items: every thought and prompt answer, as plain text, with the tab it was sent from.
    """CREATE TABLE IF NOT EXISTS fb_items (
        id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, kind TEXT NOT NULL CHECK (kind IN ('thought','prompt')),
        prompt TEXT NOT NULL DEFAULT '', about TEXT NOT NULL DEFAULT '', tab TEXT NOT NULL DEFAULT '', text TEXT NOT NULL, ts REAL NOT NULL,
        read INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS fb_items_ts ON fb_items(ts)",
    "CREATE INDEX IF NOT EXISTS fb_items_user ON fb_items(user_id, ts)",
    # Added at version 6 (docs/RANGE_QUIZ_SPEC.md, part 2). Purely additive. sent_hands: one row per hand one account sent to another, with a snapshot of the record
    # (never a journal entry, quiz row or tracker figure) in `record_z`. It goes with either account (foreign keys). `deleted_at` is the recipient removing it, or blocking
    # its sender: the record is emptied and the row stays only so the sender's list can say so. sent_blocks: a recipient no longer receiving from one sender.
    # sent_quota: sends per sender per day. Read by sendhand.py only; the admin sees counts, never the text or the hand.
    """CREATE TABLE IF NOT EXISTS sent_hands (
        id TEXT NOT NULL PRIMARY KEY, sender_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, recipient_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        sent_at REAL NOT NULL, game TEXT NOT NULL, game_name TEXT NOT NULL, stakes TEXT NOT NULL, hide_names INTEGER NOT NULL DEFAULT 1,
        message TEXT NOT NULL DEFAULT '', record_z BLOB NOT NULL, seen_at REAL, saved_at REAL, reply TEXT NOT NULL DEFAULT '', replied_at REAL, deleted_at REAL)""",
    "CREATE INDEX IF NOT EXISTS sent_hands_to ON sent_hands(recipient_id, sent_at)",
    "CREATE INDEX IF NOT EXISTS sent_hands_from ON sent_hands(sender_id, sent_at)",
    """CREATE TABLE IF NOT EXISTS sent_blocks (
        id TEXT NOT NULL PRIMARY KEY, recipient_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, sender_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
        at REAL NOT NULL, UNIQUE (recipient_id, sender_id))""",
    """CREATE TABLE IF NOT EXISTS sent_quota (
        user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE, day TEXT NOT NULL, n INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (user_id, day))""",
]
ACTIVITY_KEYS = ('hands', 'tournaments', 'solves', 'drills', 'active_seconds')


class SiteDB:
    def __init__(self, data_dir, params=None):
        self.dir = Path(data_dir)
        self.path = self.dir / 'site.db'
        self.params = params or SCRYPT
        self._ready = False
        self._lock = threading.Lock()
        self._dummy = None
        self._touched = {}
        self.init()

    # ---- connection and schema
    @contextmanager
    def conn(self):
        c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            c.row_factory = sqlite3.Row
            c.execute('PRAGMA foreign_keys = ON')
            c.execute('PRAGMA busy_timeout = 30000')
            yield c
        finally:
            c.close()

    @contextmanager
    def tx(self):
        with self.conn() as c:
            c.execute('BEGIN IMMEDIATE')
            try:
                yield c
            except BaseException:
                c.execute('ROLLBACK')
                raise
            else:
                c.execute('COMMIT')

    def init(self):
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            fresh = not self.path.exists()
            with self.conn() as c:
                c.execute('PRAGMA journal_mode = WAL')
                version = c.execute('PRAGMA user_version').fetchone()[0]
                if version == 0:
                    c.execute('BEGIN IMMEDIATE')
                    for statement in SCHEMA:
                        c.execute(statement)
                    c.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
                    c.execute('COMMIT')
                elif version > SCHEMA_VERSION:
                    raise RuntimeError('site.db was written by a newer version of Poker Hand Lab')
                elif version == 1:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute('ALTER TABLE usage ADD COLUMN gpu_seconds REAL NOT NULL DEFAULT 0')
                    c.execute('PRAGMA user_version = 2')
                    c.execute('COMMIT')
                c.execute('BEGIN IMMEDIATE')
                for statement in EXTRA_SCHEMA:
                    c.execute(statement)
                c.execute(f'PRAGMA user_version = {SCHEMA_VERSION}')
                c.execute('COMMIT')
                for key, plan in quota.DEFAULT_PLANS.items():
                    c.execute('INSERT OR IGNORE INTO plans (key, name, limits_json) VALUES (?,?,?)',
                              (key, plan['name'], json.dumps(plan['limits'], sort_keys=True)))
                c.execute('INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)', ('secret', secrets.token_hex(32)))
            if fresh:
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass

    # ---- settings
    def get_setting(self, key, default=None):
        with self.conn() as c:
            row = c.execute('SELECT value FROM settings WHERE key = ?', (key,)).fetchone()
        return row['value'] if row else default

    def set_setting(self, key, value):
        with self.conn() as c:
            c.execute('INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value',
                      (key, str(value)))

    def secret(self):
        return self.get_setting('secret').encode()

    # ---- audit
    def audit(self, actor, action, target='', detail='', ip=''):
        """One line in the append-only log. `detail` is short plain text; never put a secret in it."""
        with self.conn() as c:
            c.execute('INSERT INTO audit (ts, actor, action, target, detail, ip) VALUES (?,?,?,?,?,?)',
                      (now(), str(actor)[:80], str(action)[:60], str(target)[:120], str(detail)[:300], str(ip)[:64]))

    def audit_list(self, limit=200, offset=0):
        with self.conn() as c:
            rows = c.execute('SELECT * FROM audit ORDER BY id DESC LIMIT ? OFFSET ?', (limit, offset)).fetchall()
        return [dict(r) for r in rows]

    # ---- users
    def has_admin(self):
        with self.conn() as c:
            row = c.execute("SELECT 1 FROM entitlements e JOIN users u ON u.id = e.user_id WHERE e.plan = 'admin' "
                            "AND u.disabled = 0 AND (e.expires_at IS NULL OR e.expires_at > ?) LIMIT 1", (now(),)).fetchone()
        return row is not None

    def create_user(self, email, name, password, plan, source, reference='', expires_at=None, conn=None):
        """Create the account and its first entitlement. Returns the user id. Raises AuthError when the email is taken."""
        email, name = clean_email(email), clean_name(name)
        check_password_rules(password, email, name)
        stored = hash_password(password, self.params)
        ident = secrets.token_hex(8)
        try:
            with (self.tx() if conn is None else _Same(conn)) as c:
                c.execute('INSERT INTO users (id, email, name, pw_hash, created_at) VALUES (?,?,?,?,?)',
                          (ident, email, name, stored, now()))
                c.execute('INSERT INTO entitlements (user_id, plan, granted_at, expires_at, source, reference) VALUES (?,?,?,?,?,?)',
                          (ident, plan, now(), expires_at, source, reference))
        except sqlite3.IntegrityError:
            raise AuthError('That email address cannot be used.') from None
        return ident

    def user(self, ident):
        if type(ident) is not str or not USER_ID.fullmatch(ident):
            return None
        with self.conn() as c:
            row = c.execute('SELECT * FROM users WHERE id = ?', (ident,)).fetchone()
        return dict(row) if row else None

    def user_by_email(self, email):
        with self.conn() as c:
            row = c.execute('SELECT * FROM users WHERE email = ?', (str(email).strip().lower(),)).fetchone()
        return dict(row) if row else None

    def authenticate(self, email, password):
        """The user row when the password is right (rehashed if the stored parameters are old), else None. Takes the
        same time whether or not the email exists."""
        user = self.user_by_email(email) if type(email) is str else None
        if type(password) is not str or len(password) > MAX_PASSWORD:
            password = ''
        if user is None:
            if self._dummy is None:
                self._dummy = hash_password('not a real password', self.params)
            verify_password(password, self._dummy, self.params)
            return None
        ok, rehash = verify_password(password, user['pw_hash'], self.params)
        if not ok:
            return None
        if rehash:
            with self.conn() as c:
                c.execute('UPDATE users SET pw_hash = ? WHERE id = ?', (hash_password(password, self.params), user['id']))
        return user

    def verify_user_password(self, user_id, password):
        user = self.user(user_id)
        if user is None or type(password) is not str:
            return False
        ok, rehash = verify_password(password, user['pw_hash'], self.params)
        if ok and rehash:
            with self.conn() as c:
                c.execute('UPDATE users SET pw_hash = ? WHERE id = ?', (hash_password(password, self.params), user_id))
        return ok

    def set_password(self, user_id, password):
        user = self.user(user_id)
        if user is None:
            raise AuthError('Unknown account.', 404)
        check_password_rules(password, user['email'], user['name'])
        with self.conn() as c:
            c.execute('UPDATE users SET pw_hash = ? WHERE id = ?', (hash_password(password, self.params), user_id))

    def set_name(self, user_id, name):
        with self.conn() as c:
            c.execute('UPDATE users SET name = ? WHERE id = ?', (clean_name(name), user_id))

    def set_disabled(self, user_id, disabled):
        with self.tx() as c:
            c.execute('UPDATE users SET disabled = ? WHERE id = ?', (1 if disabled else 0, user_id))
            if disabled:
                c.execute('DELETE FROM sessions WHERE user_id = ?', (user_id,))

    def delete_user(self, user_id):
        with self.conn() as c:
            c.execute('DELETE FROM users WHERE id = ?', (user_id,))
            c.execute('DELETE FROM user_activity WHERE user_id = ?', (user_id,))      # the site's own totals stay: they name no one
            c.execute("UPDATE solve_events SET user_id = '' WHERE user_id = ?", (user_id,))   # likewise the solve counts; queue jobs and feedback go with the account (foreign keys)

    def list_users(self, search='', limit=200, offset=0):
        like = '%' + search.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_') + '%'
        with self.conn() as c:
            rows = c.execute("SELECT id, email, name, created_at, last_seen, disabled FROM users "
                             "WHERE (email LIKE ? ESCAPE '\\' OR name LIKE ? ESCAPE '\\' OR id = ?) ORDER BY created_at DESC LIMIT ? OFFSET ?",
                             (like, like, search, limit, offset)).fetchall()
        return [dict(r) for r in rows]

    def count_users(self):
        with self.conn() as c:
            return c.execute('SELECT COUNT(*) FROM users').fetchone()[0]

    # ---- sessions
    @staticmethod
    def csrf_for(token):
        return hmac.new(token.encode(), b'phl-csrf-v1', hashlib.sha256).hexdigest()

    def anon_csrf(self, anon):
        return hmac.new(self.secret(), b'anon:' + anon.encode(), hashlib.sha256).hexdigest()

    def create_session(self, user_id, ip='', agent=''):
        token = secrets.token_urlsafe(32)                       # 256 bits
        with self.conn() as c:
            c.execute('INSERT INTO sessions (token_hash, sid, user_id, created_at, last_seen, ip, agent) VALUES (?,?,?,?,?,?,?)',
                      (sha256(token), secrets.token_hex(6), user_id, now(), now(), str(ip)[:64], str(agent)[:120]))
            c.execute('UPDATE users SET last_seen = ? WHERE id = ?', (now(), user_id))
        return token

    def lookup_session(self, token):
        """{'user', 'sid', 'created_at', 'token_hash'} for a live session, else None. Expired and disabled sessions are removed."""
        if type(token) is not str or not 20 <= len(token) <= 80:
            return None
        digest = sha256(token)
        t = now()
        with self.conn() as c:
            row = c.execute('SELECT s.*, u.email, u.name, u.disabled FROM sessions s JOIN users u ON u.id = s.user_id '
                            'WHERE s.token_hash = ?', (digest,)).fetchone()
            if row is None:
                return None
            if t - row['last_seen'] > SESSION_IDLE or t - row['created_at'] > SESSION_ABSOLUTE or row['disabled']:
                c.execute('DELETE FROM sessions WHERE token_hash = ?', (digest,))
                return None
            if t - row['last_seen'] >= TOUCH_EVERY:
                c.execute('UPDATE sessions SET last_seen = ? WHERE token_hash = ?', (t, digest))
                c.execute('UPDATE users SET last_seen = ? WHERE id = ?', (t, row['user_id']))
        return {'user_id': row['user_id'], 'email': row['email'], 'name': row['name'], 'sid': row['sid'],
                'created_at': row['created_at'], 'token_hash': digest}

    def destroy_session(self, token):
        with self.conn() as c:
            c.execute('DELETE FROM sessions WHERE token_hash = ?', (sha256(token),))

    def destroy_all(self, user_id, keep_hash=None):
        with self.conn() as c:
            if keep_hash:
                c.execute('DELETE FROM sessions WHERE user_id = ? AND token_hash != ?', (user_id, keep_hash))
            else:
                c.execute('DELETE FROM sessions WHERE user_id = ?', (user_id,))

    def list_sessions(self, user_id):
        with self.conn() as c:
            rows = c.execute('SELECT sid, created_at, last_seen, agent, token_hash FROM sessions WHERE user_id = ? '
                             'ORDER BY last_seen DESC', (user_id,)).fetchall()
        return [dict(r) for r in rows]

    def revoke_sid(self, user_id, sid):
        with self.conn() as c:
            c.execute('DELETE FROM sessions WHERE user_id = ? AND sid = ?', (user_id, str(sid)))

    # ---- invites
    @staticmethod
    def normalise_code(code):
        return ''.join(ch for ch in str(code).upper() if ch in INVITE_ALPHABET)

    def create_invite(self, created_by, plan='tester', max_uses=1, expires_at=None, note=''):
        if plan not in self.plan_keys():
            raise AuthError('Unknown plan.')
        if type(max_uses) is not int or not 1 <= max_uses <= 10000:
            raise AuthError('Uses must be a whole number from 1 to 10000.')
        if expires_at is not None and (type(expires_at) is not int or expires_at <= now()):
            raise AuthError('The expiry must be in the future.')
        raw = ''.join(secrets.choice(INVITE_ALPHABET) for _ in range(16))
        code = '-'.join(raw[i:i + 4] for i in range(0, 16, 4))
        with self.conn() as c:
            cur = c.execute('INSERT INTO invites (code_hash, hint, max_uses, expires_at, plan, note, created_by, created_at) '
                            'VALUES (?,?,?,?,?,?,?,?)', (sha256(raw), raw[:4] + '-…', max_uses, expires_at, plan,
                                                       str(note)[:120], created_by, now()))
            ident = cur.lastrowid
        return {'id': ident, 'code': code}                      # shown once; only its digest is kept

    def list_invites(self):
        with self.conn() as c:
            rows = c.execute('SELECT id, hint, max_uses, uses, expires_at, plan, note, created_by, created_at, revoked '
                             'FROM invites ORDER BY id DESC').fetchall()
        t = now()
        out = []
        for r in rows:
            d = dict(r)
            d['status'] = ('revoked' if d['revoked'] else 'used up' if d['uses'] >= d['max_uses']
                           else 'expired' if d['expires_at'] and d['expires_at'] <= t else 'open')
            out.append(d)
        return out

    def revoke_invite(self, ident):
        with self.conn() as c:
            c.execute('UPDATE invites SET revoked = 1 WHERE id = ?', (ident,))

    def signup(self, code, email, name, password):
        """Create an account from an invite code. One transaction: the invite is used only if the account is created.
        Raises AuthError with a message that does not say whether the email already has an account."""
        digest = sha256(self.normalise_code(code))
        email, name = clean_email(email), clean_name(name)
        check_password_rules(password, email, name)
        # One message for a bad code and for an email that already has an account, so the answer never tells which.
        generic = 'The account could not be created. Check the invite code and your details; if you already have an account, sign in instead.'
        stored = hash_password(password, self.params)             # always spend the same time
        ident = secrets.token_hex(8)
        try:
            with self.tx() as c:
                inv = c.execute('SELECT * FROM invites WHERE code_hash = ?', (digest,)).fetchone()
                if (inv is None or inv['revoked'] or inv['uses'] >= inv['max_uses']
                        or (inv['expires_at'] is not None and inv['expires_at'] <= now())):
                    raise AuthError(generic)
                c.execute('INSERT INTO users (id, email, name, pw_hash, created_at) VALUES (?,?,?,?,?)',
                          (ident, email, name, stored, now()))
                c.execute('UPDATE invites SET uses = uses + 1 WHERE id = ?', (inv['id'],))
                c.execute('INSERT INTO entitlements (user_id, plan, granted_at, expires_at, source, reference) VALUES (?,?,?,?,?,?)',
                          (ident, inv['plan'], now(), None, 'invite', f'invite {inv["id"]}'))
        except sqlite3.IntegrityError:
            raise AuthError(generic) from None
        return ident

    # ---- password reset (admin issues a link; nothing is mailed)
    def issue_reset(self, user_id):
        token = secrets.token_urlsafe(32)
        with self.tx() as c:
            c.execute('UPDATE reset_tokens SET used = 1 WHERE user_id = ?', (user_id,))
            c.execute('INSERT INTO reset_tokens (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)',
                      (sha256(token), user_id, now(), now() + RESET_LIFETIME))
        return token

    def use_reset(self, token, password):
        """Set a new password with a one-time token. Ends every session of that account."""
        if type(token) is not str or not 20 <= len(token) <= 80:
            raise AuthError('That reset link is not valid or has expired.')
        digest = sha256(token)
        with self.tx() as c:
            row = c.execute('SELECT r.*, u.email, u.name FROM reset_tokens r JOIN users u ON u.id = r.user_id WHERE r.token_hash = ?',
                            (digest,)).fetchone()
            if row is None or row['used'] or row['expires_at'] <= now():
                raise AuthError('That reset link is not valid or has expired.')
            check_password_rules(password, row['email'], row['name'])
            c.execute('UPDATE reset_tokens SET used = 1 WHERE token_hash = ?', (digest,))
            c.execute('UPDATE users SET pw_hash = ? WHERE id = ?', (hash_password(password, self.params), row['user_id']))
            c.execute('DELETE FROM sessions WHERE user_id = ?', (row['user_id'],))
        return row['user_id']

    # ---- plans and entitlements
    def plan_keys(self):
        with self.conn() as c:
            return [r['key'] for r in c.execute('SELECT key FROM plans ORDER BY key')]

    def plans(self):
        with self.conn() as c:
            rows = c.execute('SELECT key, name, limits_json FROM plans ORDER BY key').fetchall()
        base = quota.DEFAULT_PLANS['tester']['limits']                 # a plan saved before a limit existed shows that limit's default
        return [{'key': r['key'], 'name': r['name'], 'limits': {**base, **json.loads(r['limits_json'])}} for r in rows]

    def plan_limits(self, key):
        with self.conn() as c:
            row = c.execute('SELECT limits_json FROM plans WHERE key = ?', (key,)).fetchone()
        limits = json.loads(row['limits_json']) if row else {}
        base = quota.DEFAULT_PLANS['tester']['limits']
        return {**base, **limits}

    def set_plan(self, key, name, limits):
        if not PLAN_KEY.fullmatch(str(key)):
            raise AuthError('A plan key is lower-case letters, digits, - and _ (2 to 24 characters).')
        if not 1 <= len(str(name)) <= 40:
            raise AuthError('A plan name is 1 to 40 characters.')
        try:
            limits = quota.clean_limits(limits, self.plan_limits(key) if key in self.plan_keys() else None)
        except ValueError as exc:
            raise AuthError(str(exc)) from None
        with self.conn() as c:
            c.execute('INSERT INTO plans (key, name, limits_json) VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET '
                      'name = excluded.name, limits_json = excluded.limits_json', (key, str(name), json.dumps(limits, sort_keys=True)))

    def entitlement(self, user_id):
        """The newest entitlement: {'plan', 'expires_at', 'expired', 'source', 'granted_at'}; None when there is none (read-only)."""
        with self.conn() as c:
            row = c.execute('SELECT * FROM entitlements WHERE user_id = ? ORDER BY granted_at DESC, id DESC LIMIT 1',
                            (user_id,)).fetchone()
        if row is None:
            return None
        d = dict(row)
        d['expired'] = d['expires_at'] is not None and d['expires_at'] <= now()
        return d

    def grant(self, user_id, plan, expires_at, source, reference=''):
        if plan not in self.plan_keys():
            raise AuthError('Unknown plan.')
        if source not in ('invite', 'admin', 'payment'):
            raise AuthError('Unknown source.')
        if expires_at is not None and type(expires_at) is not int:
            raise AuthError('The expiry must be a time.')
        with self.conn() as c:
            c.execute('INSERT INTO entitlements (user_id, plan, granted_at, expires_at, source, reference) VALUES (?,?,?,?,?,?)',
                      (user_id, plan, now(), expires_at, source, str(reference)[:120]))

    def entitlement_history(self, user_id):
        with self.conn() as c:
            return [dict(r) for r in c.execute('SELECT * FROM entitlements WHERE user_id = ? ORDER BY id DESC', (user_id,))]

    # ---- usage
    def add_cpu(self, user_id, seconds):
        if seconds <= 0:
            return
        day = quota.day_key()
        with self.conn() as c:
            c.execute('INSERT INTO usage (user_id, day, cpu_seconds) VALUES (?,?,?) ON CONFLICT(user_id, day) DO UPDATE SET '
                      'cpu_seconds = cpu_seconds + excluded.cpu_seconds', (user_id, day, float(seconds)))

    def add_gpu(self, user_id, seconds):
        if seconds <= 0:
            return
        day = quota.day_key()
        with self.conn() as c:
            c.execute('INSERT INTO usage (user_id, day, gpu_seconds) VALUES (?,?,?) ON CONFLICT(user_id, day) DO UPDATE SET '
                      'gpu_seconds = gpu_seconds + excluded.gpu_seconds', (user_id, day, float(seconds)))

    def usage_today(self, user_id):
        with self.conn() as c:
            row = c.execute('SELECT cpu_seconds, gpu_seconds, vision_reads, vision_micro_usd FROM usage WHERE user_id = ? AND day = ?',
                            (user_id, quota.day_key())).fetchone()
        return dict(row) if row else {'cpu_seconds': 0.0, 'gpu_seconds': 0.0, 'vision_reads': 0, 'vision_micro_usd': 0}

    def vision_counts(self, user_id):
        """(reads today, reads this month) for one user, and the site-wide reads today."""
        day, month = quota.day_key(), quota.month_key()
        with self.conn() as c:
            today = c.execute('SELECT COALESCE(SUM(vision_reads),0) FROM usage WHERE user_id = ? AND day = ?', (user_id, day)).fetchone()[0]
            monthly = c.execute("SELECT COALESCE(SUM(vision_reads),0) FROM usage WHERE user_id = ? AND day LIKE ?",
                                (user_id, month + '-%')).fetchone()[0]
            site = c.execute('SELECT COALESCE(SUM(vision_reads),0) FROM usage WHERE day = ?', (day,)).fetchone()[0]
        return today, monthly, site

    def record_vision(self, user_id, input_tokens, output_tokens, micro_usd, ok):
        day = quota.day_key()
        with self.tx() as c:
            c.execute('INSERT INTO vision_log (user_id, ts, input_tokens, output_tokens, est_micro_usd, ok) VALUES (?,?,?,?,?,?)',
                      (user_id, now(), int(input_tokens), int(output_tokens), int(micro_usd), 1 if ok else 0))
            c.execute('INSERT INTO usage (user_id, day, vision_reads, vision_micro_usd) VALUES (?,?,1,?) ON CONFLICT(user_id, day) '
                      'DO UPDATE SET vision_reads = vision_reads + 1, vision_micro_usd = vision_micro_usd + excluded.vision_micro_usd',
                      (user_id, day, int(micro_usd)))

    def vision_spend_micro(self, conn=None):
        """The site's estimated photo-reading spend (millionths of a dollar) since the budget was last reset."""
        if conn is None:
            with self.conn() as c:
                return self.vision_spend_micro(c)
        c = conn
        total = c.execute('SELECT COALESCE(SUM(vision_micro_usd),0) FROM usage').fetchone()[0]
        try:
            offset = int(self.get_setting('vision_spend_offset_micro', 0) or 0)
        except ValueError:
            offset = 0
        return max(0, total - offset)

    def reset_vision_budget(self):
        with self.conn() as c:
            total = c.execute('SELECT COALESCE(SUM(vision_micro_usd),0) FROM usage').fetchone()[0]
        self.set_setting('vision_spend_offset_micro', total)

    def reserve_vision(self, user_id, per_day, per_month, site_per_day, budget_micro=None):
        """Count one photo reading BEFORE it is sent, atomically, so two quick requests cannot both pass the limit.
        Returns None when allowed, else the reason (plain text)."""
        day, month = quota.day_key(), quota.month_key()
        with self.tx() as c:
            today = c.execute('SELECT COALESCE(SUM(vision_reads),0) FROM usage WHERE user_id = ? AND day = ?', (user_id, day)).fetchone()[0]
            monthly = c.execute('SELECT COALESCE(SUM(vision_reads),0) FROM usage WHERE user_id = ? AND day LIKE ?',
                                (user_id, month + '-%')).fetchone()[0]
            site = c.execute('SELECT COALESCE(SUM(vision_reads),0) FROM usage WHERE day = ?', (day,)).fetchone()[0]
            if per_day <= 0 or per_month <= 0:
                return 'Photo reading is not included in your plan. Ask the site owner if you would like it turned on.'
            if budget_micro is not None and self.vision_spend_micro(c) >= budget_micro:
                return 'Photo reading is paused for everyone: the site has used its photo-reading budget. The site owner can raise it.'
            if today >= per_day:
                return f'You have used your {per_day} photo readings for today. Try again tomorrow (UTC).'
            if monthly >= per_month:
                return f'You have used your {per_month} photo readings for this month.'
            if site >= site_per_day:
                return 'Photo reading is paused for today because the site reached its daily safety limit. Try again tomorrow.'
            c.execute('INSERT INTO usage (user_id, day, vision_reads) VALUES (?,?,1) ON CONFLICT(user_id, day) '
                      'DO UPDATE SET vision_reads = vision_reads + 1', (user_id, day))
        return None

    def vision_cost(self, user_id, input_tokens, output_tokens, micro_usd, ok):
        """Record what a reserved reading cost (the read itself was counted by `reserve_vision`)."""
        with self.tx() as c:
            c.execute('INSERT INTO vision_log (user_id, ts, input_tokens, output_tokens, est_micro_usd, ok) VALUES (?,?,?,?,?,?)',
                      (user_id, now(), int(input_tokens), int(output_tokens), int(micro_usd), 1 if ok else 0))
            c.execute('UPDATE usage SET vision_micro_usd = vision_micro_usd + ? WHERE user_id = ? AND day = ?',
                      (int(micro_usd), user_id, quota.day_key()))

    def usage_totals(self):
        with self.conn() as c:
            row = c.execute('SELECT COALESCE(SUM(cpu_seconds),0) AS cpu, COALESCE(SUM(gpu_seconds),0) AS gpu, COALESCE(SUM(vision_reads),0) AS reads, '
                            'COALESCE(SUM(vision_micro_usd),0) AS usd FROM usage WHERE day = ?', (quota.day_key(),)).fetchone()
        return dict(row)

    # ---- activity counters (docs/HUD_SPEC.md, stage C)
    @staticmethod
    def _counter_key(key):
        base, _, game = key.partition(':')
        if base == 'hands' and re.fullmatch(r'[A-Za-z0-9_.\-]{1,40}', game or 'x') or (base in ACTIVITY_KEYS and not game):
            return key
        raise ValueError('Unknown counter')

    def add_activity(self, user_id, day, key, n=1):
        """Add `n` to this account's counter and to the site's, on the server's calendar day `day`. Called when a hand, tournament, solve, drill answer
        or beat is stored, so no request ever has to read another account's database."""
        if n <= 0:
            return
        self._counter_key(key)
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day or ''):
            raise ValueError('Unknown day')
        with self.tx() as c:
            if c.execute('SELECT 1 FROM users WHERE id = ?', (user_id,)).fetchone() is None:
                return
            c.execute('INSERT INTO site_activity (day, key, value) VALUES (?,?,?) ON CONFLICT(day, key) DO UPDATE SET value = value + excluded.value', (day, key, int(n)))
            c.execute('INSERT INTO user_activity (user_id, day, key, value) VALUES (?,?,?,?) ON CONFLICT(user_id, day, key) DO UPDATE SET value = value + excluded.value',
                      (user_id, day, key, int(n)))

    @staticmethod
    def _span(first, last):
        clauses, args = [], []
        if first:
            clauses.append('day >= ?'); args.append(first)
        if last:
            clauses.append('day <= ?'); args.append(last)
        return (' AND ' + ' AND '.join(clauses) if clauses else ''), args

    def activity_totals(self, first=None, last=None):
        """{key: total} of the site's counters over the days first..last (ISO text; None is open). Reads only site_activity."""
        where, args = self._span(first, last)
        with self.conn() as c:
            rows = c.execute('SELECT key, SUM(value) AS v FROM site_activity WHERE 1 = 1' + where + ' GROUP BY key', args).fetchall()
        return {r['key']: r['v'] for r in rows}

    def activity_accounts(self, first=None, last=None, key=None):
        """How many accounts have something counted in the window (for `key` alone when given). A number only: never who."""
        where, args = self._span(first, last)
        if key:
            where += ' AND key = ?'
            args = args + [key]
        with self.conn() as c:
            return c.execute('SELECT COUNT(DISTINCT user_id) FROM user_activity WHERE value > 0' + where, args).fetchone()[0]

    def activity_game_accounts(self, first=None, last=None):
        """{game: number of accounts with hands of that game in the window}."""
        where, args = self._span(first, last)
        with self.conn() as c:
            rows = c.execute("SELECT key, COUNT(DISTINCT user_id) AS n FROM user_activity WHERE key LIKE 'hands:%' AND value > 0" + where + ' GROUP BY key', args).fetchall()
        return {r['key'][6:]: r['n'] for r in rows}

    def activity_by_user(self, first=None, last=None):
        """{user_id: {key: total}} for the admin's table. Not reachable from any route a non-admin can call."""
        where, args = self._span(first, last)
        with self.conn() as c:
            rows = c.execute("SELECT user_id, key, SUM(value) AS v FROM user_activity WHERE key NOT LIKE 'hands:%'" + where + ' GROUP BY user_id, key', args).fetchall()
        out = {}
        for r in rows:
            out.setdefault(r['user_id'], {})[r['key']] = r['v']
        return out

    def replace_activity(self, per_user):
        """Rebuild both counter tables from {user_id: {(day, key): n}} (the command-line rebuild)."""
        with self.tx() as c:
            c.execute('DELETE FROM site_activity')
            c.execute('DELETE FROM user_activity')
            site = {}
            for uid, counters in per_user.items():
                if c.execute('SELECT 1 FROM users WHERE id = ?', (uid,)).fetchone() is None:
                    continue
                for (day, key), n in counters.items():
                    if n > 0:
                        c.execute('INSERT INTO user_activity (user_id, day, key, value) VALUES (?,?,?,?)', (uid, day, key, int(n)))
                        site[(day, key)] = site.get((day, key), 0) + int(n)
            for (day, key), n in site.items():
                c.execute('INSERT INTO site_activity (day, key, value) VALUES (?,?,?)', (day, key, n))

    # ---- the graphics card worker's token (docs/GPU_WORKER_SPEC.md, A). Only a digest is kept; the token itself is shown once, by the command line.
    WORKER_PREFIX = 'phlw_'

    def worker_token_make(self, rotate=False):
        """Create the worker token and return it (the only time it exists in the clear). Refuses when one exists unless `rotate`."""
        token = self.WORKER_PREFIX + secrets.token_urlsafe(32)
        with self.tx() as c:
            have = c.execute('SELECT 1 FROM gpu_worker WHERE id = 1').fetchone()
            if have and not rotate:
                raise AuthError('A worker token already exists. Use --rotate to replace it (the old one stops working) or --revoke to remove it.')
            c.execute('INSERT INTO gpu_worker (id, token_hash, created_at) VALUES (1, ?, ?) ON CONFLICT(id) DO UPDATE SET token_hash = excluded.token_hash, '
                      "created_at = excluded.created_at, last_seen = NULL, device = '', version_ok = NULL, info_json = '{}'", (sha256(token), now()))
        return token

    def worker_token_revoke(self):
        with self.tx() as c:
            return c.execute('DELETE FROM gpu_worker WHERE id = 1').rowcount > 0

    def worker_token_ok(self, presented):
        """True when `presented` is the worker token. Compares digests in constant time; a missing or malformed value is simply False."""
        if type(presented) is not str or not 20 <= len(presented) <= 200 or not presented.startswith(self.WORKER_PREFIX):
            return False
        with self.conn() as c:
            row = c.execute('SELECT token_hash FROM gpu_worker WHERE id = 1').fetchone()
        return row is not None and hmac.compare_digest(row['token_hash'], sha256(presented))

    def worker_info(self):
        """What the admin sees of the worker: whether a token exists, when it was made, when the worker was last seen. Never the token or its digest."""
        with self.conn() as c:
            row = c.execute('SELECT created_at, last_seen, device, version_ok, info_json FROM gpu_worker WHERE id = 1').fetchone()
        if row is None:
            return {'configured': False}
        return {'configured': True, 'created_at': row['created_at'], 'last_seen': row['last_seen'], 'device': row['device'],
                'version_ok': None if row['version_ok'] is None else bool(row['version_ok']), 'info': json.loads(row['info_json'])}

    def worker_seen(self, device, version_ok, info, when=None):
        with self.conn() as c:
            c.execute('UPDATE gpu_worker SET last_seen = ?, device = ?, version_ok = ?, info_json = ? WHERE id = 1',
                      (time.time() if when is None else when, str(device)[:120], None if version_ok is None else int(bool(version_ok)),
                       json.dumps(info, sort_keys=True)[:2000]))

    def worker_touch(self, when=None):
        with self.conn() as c:
            c.execute('UPDATE gpu_worker SET last_seen = ? WHERE id = 1', (time.time() if when is None else when,))

    # ---- solve events and feedback (docs/GPU_WORKER_SPEC.md, F). Read only by the admin's queue page; nothing here feeds the site-wide totals.
    def log_solve_event(self, user_id, solve_id, engine, street, event, wait=None, run=None, when=None):
        when = time.time() if when is None else when
        with self.conn() as c:
            c.execute('INSERT INTO solve_events (ts, day, user_id, solve_id, engine, street, event, wait_seconds, run_seconds) VALUES (?,?,?,?,?,?,?,?,?)',
                      (when, quota.day_key(when), str(user_id), str(solve_id)[:40], engine, str(street)[:8], event,
                       None if wait is None else round(float(wait), 2), None if run is None else round(float(run), 2)))

    def solve_times(self, solve_id):
        """(engine, wait seconds, run seconds) of the latest finished run of a solve, or None."""
        with self.conn() as c:
            row = c.execute("SELECT engine, wait_seconds, run_seconds FROM solve_events WHERE solve_id = ? AND event = 'finished' ORDER BY id DESC LIMIT 1",
                            (solve_id,)).fetchone()
        return (row['engine'], row['wait_seconds'], row['run_seconds']) if row else None

    def feedback_answered(self, user_id):
        """The ids of this account's solves that have an answer or a dismissal (so the prompt is not shown again)."""
        with self.conn() as c:
            return {r['solve_id'] for r in c.execute('SELECT solve_id FROM solve_feedback WHERE user_id = ?', (user_id,))}

    def feedback_put(self, user_id, solve_id, street, engine, useful, note, wait, run):
        """Store the answer (useful True/False) or the dismissal (useful None). Once per solve: False when there already is a row."""
        with self.tx() as c:
            if c.execute('SELECT 1 FROM solve_feedback WHERE user_id = ? AND solve_id = ?', (user_id, solve_id)).fetchone():
                return False
            c.execute('INSERT INTO solve_feedback (solve_id, user_id, ts, street, engine, useful, note, wait_seconds, run_seconds) VALUES (?,?,?,?,?,?,?,?,?)',
                      (solve_id, user_id, time.time(), street, engine, None if useful is None else int(bool(useful)), note,
                       None if wait is None else round(float(wait), 2), None if run is None else round(float(run), 2)))
        return True

    def solve_usage(self, days=30, today=None):
        """Per UTC day for the last `days` days (newest first), by engine (processor, card): solves asked for, finished, failed, cancelled, and the
        median wait and run of those that finished. Read only by the admin's queue page."""
        today = today or quota.day_key()
        first = quota.day_key(calendar.timegm(time.strptime(today, '%Y-%m-%d')) - (days - 1) * 86400 + 12 * 3600)
        out = {}
        with self.conn() as c:
            rows = c.execute('SELECT day, engine, event, wait_seconds, run_seconds FROM solve_events WHERE day >= ?', (first,)).fetchall()
        for r in rows:
            cell = out.setdefault(r['day'], {}).setdefault(r['engine'], {'asked': 0, 'finished': 0, 'failed': 0, 'cancelled': 0, 'waits': [], 'runs': []})
            cell[r['event']] += 1
            if r['event'] == 'finished':
                if r['wait_seconds'] is not None:
                    cell['waits'].append(r['wait_seconds'])
                if r['run_seconds'] is not None:
                    cell['runs'].append(r['run_seconds'])
        result = []
        for i in range(days):
            day = quota.day_key(calendar.timegm(time.strptime(today, '%Y-%m-%d')) - i * 86400 + 12 * 3600)
            row = {'day': day}
            for engine in ('processor', 'card'):
                cell = out.get(day, {}).get(engine, {'asked': 0, 'finished': 0, 'failed': 0, 'cancelled': 0, 'waits': [], 'runs': []})
                row[engine] = {**{k: cell[k] for k in ('asked', 'finished', 'failed', 'cancelled')},
                               'median_wait': _median(cell['waits']), 'median_run': _median(cell['runs'])}
            result.append(row)
        return result

    def feedback_list(self, limit=200):
        """The answers (not the dismissals), newest first, with the account that gave them: for the admin only."""
        with self.conn() as c:
            rows = c.execute('SELECT f.solve_id, f.ts, f.street, f.engine, f.useful, f.note, f.wait_seconds, f.run_seconds, u.name, u.email FROM solve_feedback f '
                             'LEFT JOIN users u ON u.id = f.user_id WHERE f.useful IS NOT NULL ORDER BY f.ts DESC, f.rowid DESC LIMIT ?', (limit,)).fetchall()
            counts = c.execute('SELECT SUM(useful = 1), SUM(useful = 0), SUM(useful IS NULL) FROM solve_feedback').fetchone()
        return ([{'solve': r['solve_id'], 'ts': r['ts'], 'street': r['street'], 'engine': r['engine'], 'useful': bool(r['useful']), 'note': r['note'],
                  'wait_seconds': r['wait_seconds'], 'run_seconds': r['run_seconds'], 'account': r['name'] or r['email'] or ''} for r in rows],
                {'yes': counts[0] or 0, 'no': counts[1] or 0, 'dismissed': counts[2] or 0})

    def usage_for_admin(self, user_id):
        with self.conn() as c:
            rows = c.execute('SELECT day, cpu_seconds, gpu_seconds, vision_reads, vision_micro_usd FROM usage WHERE user_id = ? '
                             'ORDER BY day DESC LIMIT 31', (user_id,)).fetchall()
        return [dict(r) for r in rows]


def _median(values):
    if not values:
        return None
    ordered = sorted(values)
    mid = len(ordered) // 2
    return round(ordered[mid] if len(ordered) % 2 else (ordered[mid - 1] + ordered[mid]) / 2, 1)


def admin_exists(data_dir):
    """True when `<data_dir>/site.db` exists and holds a usable admin account. Creates nothing."""
    path = Path(data_dir) / 'site.db'
    if not path.is_file():
        return False
    try:
        c = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=10)
        try:
            row = c.execute("SELECT 1 FROM entitlements e JOIN users u ON u.id = e.user_id WHERE e.plan = 'admin' AND u.disabled = 0 "
                            "AND (e.expires_at IS NULL OR e.expires_at > ?) LIMIT 1", (now(),)).fetchone()
        finally:
            c.close()
    except sqlite3.Error:
        return False
    return row is not None


class _Same:
    """A context manager that hands back a connection somebody else opened and will commit."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, *exc):
        return False
