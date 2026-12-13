"""Run the browser checks (browser_checks/*_e2e.py): real pages driven by Playwright.

    python -m poker_lab.tools.run_browser_checks [--jobs 1] [--only navslide playfit ...] [--out DIR]

Each script runs in its own process (one at a time unless --jobs says otherwise) with a time limit of 20 minutes. A script that
fails is run once more, alone. Logs and screenshots go to <out>/<timestamp>/ (default research-output/browser-checks/). One line
per script, then a summary; the exit status is 1 when any script failed. Needs Playwright (Install-Browser-Checks.cmd)."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent.parent.parent
CHECKS = ROOT / 'browser_checks'
TIMEOUT = 20 * 60
COUNT = re.compile(r'^\s*(\d+) passed, (\d+) failed\b', re.M)
KNOWN = re.compile(r'^KNOWN FAILURES (\[.*\])(?:\s+\(\d+ assertion\(s\)\))?\s*$', re.M)


def parse_counts(text):
    """(passed, failed) from the last 'N passed, M failed' line of a script's output, or None when there is no such line."""
    found = COUNT.findall(text or '')
    return (int(found[-1][0]), int(found[-1][1])) if found else None


def parse_known(text):
    """The list of known-failure descriptions a script printed, or []."""
    found = KNOWN.findall(text or '')
    if not found:
        return []
    try:
        return json.loads(found[-1])
    except ValueError:
        return []


def discover(only=None):
    scripts = sorted(CHECKS.glob('*_e2e.py'))
    if only:
        wanted = {o.removesuffix('_e2e').removesuffix('.py') for o in only}
        scripts = [s for s in scripts if s.name.removesuffix('_e2e.py') in wanted]
        missing = wanted - {s.name.removesuffix('_e2e.py') for s in scripts}
        if missing:
            raise SystemExit('no such check: ' + ', '.join(sorted(missing)))
    return scripts


def run_one(script, run_dir, attempt=1):
    name = script.name.removesuffix('_e2e.py')
    env = dict(os.environ, PYTHONIOENCODING='utf-8', PYTHONUTF8='1', PHL_CHECK_OUT=str(run_dir))
    log = run_dir / (f'{name}.log' if attempt == 1 else f'{name}.retry.log')
    t0 = time.time()
    try:
        proc = subprocess.run([sys.executable, str(script)], cwd=str(ROOT), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              timeout=TIMEOUT)
        output = proc.stdout.decode('utf-8', 'replace')
        code = proc.returncode
    except subprocess.TimeoutExpired as exc:
        output = (exc.stdout or b'').decode('utf-8', 'replace') + f'\nTIMEOUT after {TIMEOUT} s\n'
        code = -1
    with open(log, 'w', encoding='utf-8') as f:
        f.write(output)
    counts = parse_counts(output)
    ok = code == 0 and counts is not None and counts[1] == 0
    return {'name': name, 'ok': ok, 'seconds': time.time() - t0, 'counts': counts, 'known': parse_known(output), 'code': code,
            'log': str(log), 'tail': output.strip().splitlines()[-3:]}


def line(result):
    counts = f'{result["counts"][0]} passed, {result["counts"][1]} failed' if result['counts'] else f'no count line (exit {result["code"]})'
    known = f'  ({len(result["known"])} known)' if result['known'] else ''
    return f'{"ok  " if result["ok"] else "FAIL"} {result["name"]:<14}{result["seconds"]:>7.1f}s  {counts}{known}'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--jobs', type=int, default=1, help='scripts to run at the same time (default 1: the checks are timing-sensitive)')
    parser.add_argument('--only', nargs='+', metavar='NAME', help='run only these checks, e.g. navslide playfit')
    parser.add_argument('--out', default=None, help='where the logs and screenshots go (default research-output/browser-checks)')
    args = parser.parse_args(argv)
    try:
        import playwright  # noqa: F401
    except ImportError:
        print('Playwright is not installed. Run Install-Browser-Checks.cmd first.')
        return 2
    scripts = discover(args.only)
    if not scripts:
        print('no browser checks found in', CHECKS)
        return 2
    base = Path(args.out) if args.out else ROOT / 'research-output' / 'browser-checks'
    run_dir = base / datetime.now().strftime('%Y%m%d-%H%M%S')
    run_dir.mkdir(parents=True, exist_ok=True)
    print(f'{len(scripts)} check(s); logs and screenshots in {run_dir}', flush=True)
    t0 = time.time()

    def work(script):
        result = run_one(script, run_dir)
        print(line(result), flush=True)
        return result

    if args.jobs > 1:
        with ThreadPoolExecutor(args.jobs) as pool:
            results = list(pool.map(work, scripts))
    else:
        results = [work(s) for s in scripts]
    by_name = {s.name.removesuffix('_e2e.py'): s for s in scripts}
    for i, result in enumerate(results):
        if not result['ok']:
            print(f'retrying {result["name"]} once, alone ...', flush=True)
            again = run_one(by_name[result['name']], run_dir, attempt=2)
            print(line(again), flush=True)
            if again['ok']:
                again['retried'] = True
            else:
                again['tail'] = result['tail'] + again['tail']
            results[i] = again
    bad = [r for r in results if not r['ok']]
    for r in bad:
        print(f'--- {r["name"]}: last lines of {r["log"]}')
        for t in r['tail']:
            print('   ', t)
    known = sum(len(r['known']) for r in results)
    print(f'{len(results) - len(bad)} of {len(results)} checks ok, {len(bad)} failed, {known} known site fault(s), '
          f'{time.time() - t0:.0f}s. Logs: {run_dir}', flush=True)
    return 1 if bad else 0


if __name__ == '__main__':
    sys.exit(main())
