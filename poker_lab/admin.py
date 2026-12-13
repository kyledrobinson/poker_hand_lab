"""Server-mode administration from the terminal.

    python -m poker_lab.admin create-admin --data-dir DIR [--email E] [--name N]
    python -m poker_lab.admin list-users   --data-dir DIR
    python -m poker_lab.admin backup       --data-dir DIR [--to FOLDER] [--databases-only]
    python -m poker_lab.admin check        --data-dir DIR
    python -m poker_lab.admin rebuild-activity --data-dir DIR
    python -m poker_lab.admin worker-token --data-dir DIR [--rotate | --revoke | --status]

rebuild-activity recomputes the site's daily activity counters (the totals panel and the admin's per-account table) from every account's own
database. Run it with the site stopped. Hands and the like that an account deleted are gone from the totals afterwards.

worker-token makes the token the graphics card worker (python -m poker_lab.worker, see docs/GPU_WORKER.md) sends to this site. It is printed once, here, and
only a hash of it is kept; if it is lost, --rotate makes a new one and the old one stops working. --revoke removes it. With a token in place the command
(or --status) lists when the worker was last seen and never shows the token.

The admin password is asked for on the terminal (getpass) and is never an argument or printed.
"""
import argparse
from datetime import datetime, timezone
import getpass
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import sys

from . import auth, quota

SKIP_DIRS = {'backups', 'logs'}
SKIP_SUFFIXES = ('.tmp', '-wal', '-shm', '-journal')
DB_SUFFIXES = ('.db', '.sqlite')


def _site(data_dir):
    return auth.SiteDB(data_dir)


def create_admin(args):
    data = Path(args.data_dir)
    site = _site(data)
    email = args.email or input('Admin email (used to sign in): ').strip()
    name = args.name or input('Display name: ').strip()
    password = getpass.getpass('Password (at least 10 characters): ')
    if password != getpass.getpass('Again: '):
        print('The two passwords differ.', file=sys.stderr)
        return 1
    try:
        uid = site.create_user(email, name, password, 'admin', 'admin', 'created from the command line')
    except auth.AuthError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    site.audit('cli', 'admin-created', uid, '', '')
    print(f'Admin account created ({email}). Start the site with:  python -m poker_lab.web --server --data-dir {args.data_dir}')
    return 0


def list_users(args):
    if not (Path(args.data_dir) / 'site.db').is_file():
        print('No site.db there yet.', file=sys.stderr)
        return 1
    site = _site(args.data_dir)
    rows = site.list_users('', 100000, 0)
    print(f'{len(rows)} account(s)')
    for r in rows:
        ent = site.entitlement(r['id'])
        plan = (ent['plan'] + (' (ended)' if ent['expired'] else '')) if ent else 'none'
        seen = datetime.fromtimestamp(r['last_seen'], timezone.utc).strftime('%Y-%m-%d %H:%M') if r['last_seen'] else 'never'
        size = quota.tree_size(Path(args.data_dir) / 'users' / r['id'])
        print(f"{r['id']}  {r['email']:<32} {r['name'][:20]:<20} {plan:<18} last seen {seen}  {size / 1048576:.1f} MB" + ('  DISABLED' if r['disabled'] else ''))
    return 0


def rebuild_activity(args):
    if not (Path(args.data_dir) / 'site.db').is_file():
        print('No site.db there yet.', file=sys.stderr)
        return 1
    from . import siteactivity
    out = siteactivity.rebuild(_site(args.data_dir), args.data_dir)
    print(f"Rebuilt the activity counters from {out['accounts']} account database(s) ({out['rows']} daily counters).")
    return 0


def worker_token(args):
    if not (Path(args.data_dir) / 'site.db').is_file():
        print('No site.db there yet.', file=sys.stderr)
        return 1
    site = _site(args.data_dir)
    if args.revoke:
        gone = site.worker_token_revoke()
        site.audit('cli', 'worker-token-revoked', '', '', '')
        print('The worker token was removed. The worker can no longer connect.' if gone else 'There was no worker token.')
        return 0
    info = site.worker_info()
    if args.status or (info['configured'] and not args.rotate):
        if not info['configured']:
            print('No worker token yet. Run this command without options to make one.')
            return 0
        seen = datetime.fromtimestamp(info['last_seen'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC') if info['last_seen'] else 'never'
        made = datetime.fromtimestamp(info['created_at'], timezone.utc).strftime('%Y-%m-%d %H:%M UTC')
        print(f"A worker token exists (made {made}). The worker was last seen: {seen}" + (f" ({info['device']})" if info['device'] else '') + '.')
        if not args.status:
            print('The token itself is not stored and cannot be shown. Use --rotate to make a new one (the old one stops working) or --revoke to remove it.')
        return 0
    try:
        token = site.worker_token_make(rotate=args.rotate)
    except auth.AuthError as exc:
        print(exc.message, file=sys.stderr)
        return 1
    site.audit('cli', 'worker-token-rotated' if args.rotate else 'worker-token-created', '', '', '')
    print('Worker token (shown only now: copy it into worker_token.txt on the PC that has the graphics card):')
    print()
    print('    ' + token)
    print()
    print('Only a hash of it is kept on the server.')
    return 0


def _backup_db(source, target):
    target.parent.mkdir(parents=True, exist_ok=True)
    src = sqlite3.connect(f'file:{source}?mode=ro', uri=True, timeout=60)
    try:
        dst = sqlite3.connect(target)
        try:
            src.backup(dst)
            dst.execute('PRAGMA journal_mode = DELETE')
        finally:
            dst.close()
    finally:
        src.close()


def backup(args):
    data = Path(args.data_dir).resolve()
    if not data.is_dir():
        print('That data folder does not exist.', file=sys.stderr)
        return 1
    stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')
    dest = Path(args.to).resolve() / stamp if args.to else data / 'backups' / stamp
    if dest == data or data in dest.parents and dest.relative_to(data).parts[0] != 'backups':
        print('Put the backup in the "backups" folder of the data folder or on another drive.', file=sys.stderr)
        return 1
    dest.mkdir(parents=True, exist_ok=False)
    try:
        os.chmod(dest, 0o700)
    except OSError:
        pass
    databases = files = 0
    for base, dirs, names in os.walk(data):
        rel_base = Path(base).relative_to(data)
        dirs[:] = [d for d in dirs if not (rel_base == Path('.') and d in SKIP_DIRS) and not os.path.islink(os.path.join(base, d))]
        for name in sorted(names):
            full = Path(base) / name
            if full.is_symlink() or name.endswith(SKIP_SUFFIXES):
                continue
            target = dest / rel_base / name
            if name.endswith(DB_SUFFIXES):
                try:
                    _backup_db(full, target)
                    databases += 1
                except sqlite3.Error as exc:
                    print(f'WARNING: could not copy {rel_base / name}: {type(exc).__name__}', file=sys.stderr)
            elif not args.databases_only:
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    shutil.copy2(full, target)
                    files += 1
                except OSError as exc:
                    print(f'WARNING: could not copy {rel_base / name}: {type(exc).__name__}', file=sys.stderr)
    print(f'Backup written to {dest}: {databases} database(s) copied with the SQLite backup API' +
          ('' if args.databases_only else f', {files} other file(s) copied'))
    return 0


def check(args):
    data = Path(args.data_dir)
    problems, warnings = [], []

    def ok(message):
        print('ok    ' + message)

    def warn(message):
        warnings.append(message)
        print('WARN  ' + message)

    def fail(message):
        problems.append(message)
        print('FAIL  ' + message)

    if not data.is_dir():
        fail('the data folder does not exist')
        return 1
    ok(f'data folder exists: {data.resolve()}')
    package = Path(__file__).resolve().parent
    if package in data.resolve().parents or data.resolve() == package:
        fail('the data folder is inside the program folder; the static files and the data must not share a place')
    try:
        probe = data / '.write-test'
        probe.write_text('x', encoding='utf-8')
        probe.unlink()
        ok('the data folder is writable')
    except OSError:
        fail('the data folder is not writable by this user')
    site_db = data / 'site.db'
    if not site_db.is_file():
        fail('no site.db: run create-admin first')
    else:
        ok('site.db exists')
        if os.name == 'posix':
            mode = stat.S_IMODE(site_db.stat().st_mode)
            if mode & 0o077:
                fail(f'site.db is readable by other users on this machine (mode {oct(mode)}); run: chmod 600 {site_db}')
            else:
                ok('site.db is private to this user')
            dmode = stat.S_IMODE(data.stat().st_mode)
            if dmode & 0o007:
                warn(f'the data folder is open to everyone on this machine (mode {oct(dmode)}); consider chmod 750 or 700')
        if auth.admin_exists(data):
            ok('an admin account exists')
        else:
            fail('there is no usable admin account (create one with create-admin)')
    free = quota.free_bytes(data)
    if free is None:
        warn('could not read free disk space')
    elif free < 2 * 1024 ** 3:
        warn(f'only {free / 1024 ** 3:.1f} GB free in the data folder; solves and storage quotas need room')
    else:
        ok(f'{free / 1024 ** 3:.0f} GB free')
    if os.environ.get('ANTHROPIC_API_KEY', '').strip():
        ok('ANTHROPIC_API_KEY is set in the environment (photo reading can be turned on per plan)')
    else:
        ok('ANTHROPIC_API_KEY is not set: photo reading will say it is not set up')
    for folder in (Path.cwd(), data):
        if (folder / 'anthropic_api_key.txt').exists():
            warn(f'a key file exists in {folder}. Server mode ignores key files, but remove it from any folder the site can reach')
    for name, label in (('terms.md', 'Terms'), ('privacy.md', 'Privacy')):
        if (data / name).is_file():
            ok(f'{label} page: {name} found (the site links to it)')
        else:
            warn(f'{label} page: no {name} in the data folder, so the site shows no {label} link. Add your own text before inviting the public')
    try:
        import pokerkit  # noqa: F401
        ok('pokerkit is installed')
    except ImportError:
        fail('pokerkit is not installed (pip install pokerkit==0.7.7)')
    if sys.version_info < (3, 11):
        warn('Python older than 3.11: PokerKit needs 3.11 or newer')
    print(f'{len(problems)} problem(s), {len(warnings)} warning(s)')
    return 1 if problems else 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog='python -m poker_lab.admin', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', required=True)
    for name, fn, text in (('create-admin', create_admin, 'create the first (or another) admin account'),
                           ('list-users', list_users, 'list accounts'),
                           ('backup', backup, 'consistent copy of every database into a dated folder'),
                           ('check', check, 'check permissions, free space and configuration'),
                           ('rebuild-activity', rebuild_activity, 'recompute the site activity counters from the account databases'),
                           ('worker-token', worker_token, 'make, replace or remove the graphics card worker\'s token')):
        p = sub.add_parser(name, help=text)
        p.add_argument('--data-dir', required=True)
        p.set_defaults(fn=fn)
        if name == 'create-admin':
            p.add_argument('--email')
            p.add_argument('--name')
        if name == 'worker-token':
            group = p.add_mutually_exclusive_group()
            group.add_argument('--rotate', action='store_true', help='make a new token; the old one stops working')
            group.add_argument('--revoke', action='store_true', help='remove the token')
            group.add_argument('--status', action='store_true', help='say when the worker was last seen (never shows the token)')
        if name == 'backup':
            p.add_argument('--to', help='a folder (for example on another drive); a dated folder is made inside it')
            p.add_argument('--databases-only', action='store_true', help='copy only the SQLite files')
    args = parser.parse_args(argv)
    return args.fn(args)


if __name__ == '__main__':
    sys.exit(main())
