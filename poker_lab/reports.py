"""Problem reports: everything needed to reproduce what the user saw, saved to a folder on this computer.

Nothing here talks to the network. Each report is one folder, `reports/<UTC time>-<4 hex>/`, holding
`report.json` and (optionally) `table.png`.
"""
import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import secrets
import sys

MAX_NOTE = 2000
MAX_IMAGE = 4 * 1024 * 1024
PNG_MAGIC = b'\x89PNG\r\n\x1a\n'
DATA_URL = 'data:'


def _versions():
    from importlib import metadata

    def version(name):
        try:
            return metadata.version(name)
        except metadata.PackageNotFoundError:
            return None
    package = None
    for name in ('poker-lab', 'poker_lab'):
        package = package or version(name)
    return {'python': sys.version.split()[0], 'pokerkit': version('pokerkit'), 'poker_lab': package}


def folder(root):
    return Path(root) / 'reports'


def summary(root):
    path = folder(root)
    count = sum(1 for p in path.iterdir() if (p / 'report.json').is_file()) if path.is_dir() else 0
    return {'count': count, 'folder': str(path.resolve())}


def session_state(session):
    """The engine-side state of a live Play or practice session, including hidden cards."""
    if not isinstance(session, dict):
        return None
    if 'hand' in session:
        hand = session['hand']
        return {'kind': 'play', 'variant': hand.variant.key, 'hero_seat': session.get('seat'),
                'seed': session.get('seed'), 'holes': [[repr(c) for c in h] for h in hand.holes],
                'board': [repr(c) for c in hand.board], 'events': list(hand.events),
                'stacks': list(hand.state.stacks), 'pot': hand.pot, 'terminal': hand.terminal,
                'folded': hand.folded, 'research_history': list(hand.research_history)}
    if 'practice' in session:
        hand = session['practice']
        return {'kind': 'practice', 'record': hand.record, 'hero': hand.hero, 'variant': hand.variant.key,
                'cards_mode': hand.cards, 'seed': session.get('seed'), 'names': list(hand.names),
                'holes': [[repr(c) for c in h] for h in hand.holes], 'board': [repr(c) for c in hand.board],
                'stacks': list(hand.state.stacks), 'pot': hand.pot, 'terminal': hand.terminal,
                'frames': hand.frames}
    return None


def _image(data):
    if not isinstance(data, str) or not data.startswith(DATA_URL) or ';base64,' not in data:
        raise ValueError('image must be a base64 data URL')
    encoded = data.split(';base64,', 1)[1]
    if len(encoded) > MAX_IMAGE * 4 // 3 + 8:
        raise ValueError('The picture is too large (4 MB at most)')
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError('image is not valid base64') from None
    if len(raw) > MAX_IMAGE:
        raise ValueError('The picture is too large (4 MB at most)')
    if not raw.startswith(PNG_MAGIC):      # the declared type is never trusted
        raise ValueError('The picture is not a PNG image')
    return raw


def save(root, data, session=None):
    """Validate and write one report. Returns {'id', 'path'}; raises ValueError for bad input."""
    if type(data) is not dict:
        raise ValueError('Expected a JSON object')
    note = data.get('note', '')
    if type(note) is not str:
        raise ValueError('note must be text')
    if len(note) > MAX_NOTE:
        raise ValueError(f'The note is too long ({MAX_NOTE} characters at most)')
    context = data.get('context', {})
    if type(context) is not dict:
        raise ValueError('context must be an object')
    image = data.get('image')
    png = _image(image) if image not in (None, '') else None
    base = folder(root)
    base.mkdir(parents=True, exist_ok=True)
    base = base.resolve()
    stamp = datetime.now(timezone.utc)
    for _ in range(50):
        ident = f"{stamp.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}"
        target = base / ident
        try:
            target.mkdir()
            break
        except FileExistsError:
            continue
    else:
        raise ValueError('Could not create a report folder')
    if target.resolve().parent != base:
        raise ValueError('Invalid report location')
    report = {'id': ident, 'note': note, 'context': context, 'received_at': stamp.isoformat(),
              'server': _versions(), 'session': session_state(session), 'image': 'table.png' if png else None}
    (target / 'report.json').write_text(json.dumps(report, indent=2, default=str), encoding='utf-8')
    if png:
        (target / 'table.png').write_bytes(png)
    return {'id': ident, 'path': str(target)}
