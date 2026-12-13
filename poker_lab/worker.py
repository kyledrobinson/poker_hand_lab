"""The graphics card worker:  python -m poker_lab.worker --server https://your-site [--token-file worker_token.txt] [--once] [--poll 10] [--allow-cpu]

Runs on the computer that has the graphics card. It only ever makes outgoing HTTPS requests to the site (nothing listens here): it claims the next job
from the site's card queue, solves it with the same array engine the site uses (`solveengine`), reports progress, and uploads the finished solve.
The site then stores it exactly as if it had solved it itself (docs/GPU_WORKER.md).

What it will and will not do:
  * It builds a solve only from the job's spec, through `solveengine.normalize` and the existing engines, with the number type the site asked for, so the
    numbers do not depend on which machine ran them. It never runs, imports or opens anything else the site sends; the job is JSON data and one saved-state file.
  * It writes only inside its own working folder (`--work-dir`, default `worker-data`), one folder per job, under a name that is checked to be the job id.
  * The token comes from the environment (PHL_WORKER_TOKEN) or a file (`--token-file`, default `worker_token.txt`). It is never printed, never in an error,
    never a command line argument. HTTPS is required unless the site is on this computer (localhost), and certificates are always checked: a bad one stops
    the worker with a sentence.
  * It uses the card only when the GPU self-test on this computer has passed (`python -m poker_lab.gpucheck`). `--allow-cpu` lets it solve on NumPy instead,
    for testing; those solves record that they were made without the card.
  * One job at a time. It keeps a checkpoint of the job it holds, so stopping and starting it again carries on where it was. Ctrl+C finishes cleanly: the
    job goes back to its place in the site's line.
  * One line per event (claimed, progress, finished) and no account names.
"""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import shutil
import signal
import ssl
import sys
import time
from time import perf_counter
from urllib import error as urlerror, parse as urlparse, request as urlrequest

from . import arraybackend as ab, gpuqueue, solvecompute as sc, solveengine as se, solvehand as sh

TOKEN_FILE = 'worker_token.txt'
WORK_DIR = 'worker-data'
LOCAL_HOSTS = ('localhost', '127.0.0.1', '::1')
JOB_ID = re.compile(r'[0-9a-f]{16}')
REPORT_EVERY = 10.0                       # seconds between progress reports (the lease is two minutes)
CHECKPOINT_EVERY = 60.0
KEEP_DAYS = 14                            # old job folders in the working folder are removed after this long
MAX_STATE_MB = 500


class WorkerError(Exception):
    """Something the operator has to act on; the message is a sentence."""


class Offline(Exception):
    """The site could not be reached right now (not a certificate problem)."""


# --------------------------------------------------------------------------- talking to the site
def check_url(server):
    """The site's base address. https only, unless it is this computer (local development)."""
    parts = urlparse.urlsplit(str(server or '').strip())
    host = (parts.hostname or '').lower()
    if parts.scheme not in ('http', 'https') or not host or parts.username or parts.password:
        raise WorkerError('The site address must look like https://poker.example.com (no user name or password in it).')
    if parts.scheme == 'http' and host not in LOCAL_HOSTS:
        raise WorkerError('The site address must start with https:// (plain http is only accepted for localhost).')
    return f'{parts.scheme}://{parts.netloc}'


def load_token(path, env=None):
    """The worker token from PHL_WORKER_TOKEN, else from the file. Never echoed: a problem is described without it."""
    env = os.environ if env is None else env
    token = (env.get('PHL_WORKER_TOKEN') or '').strip()
    if not token:
        try:
            token = Path(path).read_text(encoding='utf-8-sig').strip()          # utf-8-sig: Notepad and PowerShell can put a byte-order mark first
        except UnicodeDecodeError:
            raise WorkerError(f'The worker token file {path} is not plain text (PowerShell can save it as UTF-16). Save the one line again as plain UTF-8 text.') from None
        except OSError:
            raise WorkerError(f'No worker token found. Make one on the site\'s computer with  python -m poker_lab.admin worker-token --data-dir <its data folder>  '
                              f'and put it in {path} next to this program (or in the PHL_WORKER_TOKEN environment variable).') from None
    if not token.startswith('phlw_') or not 20 <= len(token) <= 200 or not token.isascii() or any(ch.isspace() for ch in token):
        raise WorkerError('The worker token does not look right (it starts with phlw_ and is one line). Copy it again from where the site printed it.')
    return token


class Http:
    """POST JSON with the bearer token. Certificates are checked by the default context and there is no way to turn that off."""

    def __init__(self, base, token, timeout=120):
        self.base, self.token, self.timeout = base, token, timeout

    def __call__(self, route, body):
        data = json.dumps(body, allow_nan=False).encode('utf-8')
        request = urlrequest.Request(f'{self.base}/api/worker/{route}', data=data, method='POST',
                                     headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + self.token, 'User-Agent': 'poker-lab-worker/1'})
        try:
            with urlrequest.urlopen(request, timeout=self.timeout) as reply:
                return reply.status, self._json(reply.read())
        except urlerror.HTTPError as exc:
            try:
                return exc.code, self._json(exc.read())
            finally:
                exc.close()
        except (urlerror.URLError, OSError) as exc:
            reason = getattr(exc, 'reason', exc)
            if isinstance(reason, ssl.SSLCertVerificationError) or isinstance(exc, ssl.SSLCertVerificationError):
                raise WorkerError('The site\'s security certificate could not be verified, so the worker will not connect. Check the address, the date on this '
                                  'computer, and the certificate on the site. Certificate checking cannot be turned off.') from None
            raise Offline(type(reason).__name__) from None

    @staticmethod
    def _json(raw):
        try:
            out = json.loads(raw)
            return out if isinstance(out, dict) else {}
        except ValueError:
            return {}


# --------------------------------------------------------------------------- the engine this computer uses
def pick_engine(data_dir, allow_cpu, avail=None):
    """(engine, device name, device MB or None). The card when its self-test passed here; NumPy only with --allow-cpu; else a sentence."""
    avail = avail if avail is not None else ab.available()
    status = ab.selftest_status(data_dir, avail)
    if status['gpu_ok'] and avail.get('gpu'):
        gpu = avail['gpu']
        return 'gpu', gpu['name'], int(gpu['memory_total'] // 1000000)
    if allow_cpu and avail.get('numpy'):
        return 'numpy', 'CPU (NumPy), no graphics card', None
    why = status['text'] if not status['gpu_ok'] else 'No graphics card was found.'
    raise WorkerError(f'The graphics card cannot be used here: {why} Run the self-test (Run-GPU-Check.cmd) first. '
                      'To try the worker without a card, add --allow-cpu (it solves on NumPy and says so).')


# --------------------------------------------------------------------------- the worker
class Worker:
    def __init__(self, post, work_dir, engine, device, device_mb=None, max_state_mb=MAX_STATE_MB, say=print, poll=10.0, sleep=time.sleep,
                 report_every=REPORT_EVERY, checkpoint_every=CHECKPOINT_EVERY):
        self.post, self.engine_kind, self.device, self.device_mb, self.max_state_mb = post, engine, device, device_mb, max_state_mb
        self.say, self.poll, self.sleep = say, poll, sleep
        self.report_every, self.checkpoint_every = report_every, checkpoint_every
        self.root = Path(work_dir).resolve() / 'jobs'
        self.root.mkdir(parents=True, exist_ok=True)
        self.stopping = False
        self.last_wait = poll
        self.tidy()

    def request_stop(self, *_):
        self.stopping = True

    def tidy(self):
        """Remove job folders nobody has touched for KEEP_DAYS (a job that was cancelled while this worker was off)."""
        cutoff = time.time() - KEEP_DAYS * 86400
        for folder in self.root.iterdir():
            try:
                if folder.is_dir() and JOB_ID.fullmatch(folder.name) and folder.stat().st_mtime < cutoff:
                    shutil.rmtree(folder, ignore_errors=True)
            except OSError:
                continue

    def pause(self, seconds):
        end = perf_counter() + seconds
        while not self.stopping and perf_counter() < end:
            self.sleep(min(0.5, max(0.0, end - perf_counter())))

    # ---- the loop
    def run(self, once=False):
        """0 when it ended normally (once, or stopped with Ctrl+C); raises WorkerError for what needs the operator."""
        warned = False
        while not self.stopping:
            try:
                job = self.claim()
            except Offline as exc:
                if not warned:
                    self.say(f'The site cannot be reached right now ({exc}). Trying again every {self.poll:g} seconds.')
                    warned = True
                if once:
                    return 1
                self.pause(self.poll)
                continue
            warned = False
            if job is None:
                if once:
                    self.say('Nothing is waiting in the line.')
                    return 0
                self.pause(self.last_wait)
                continue
            self.solve(job)
            if once:
                return 0
        self.say('Stopped.')
        return 0

    def claim(self):
        status, body = self.post('claim', {'device': self.device, 'engine': self.engine_kind,
                                           'limits': {'device_mb': self.device_mb, 'max_state_mb': self.max_state_mb}, 'version': gpuqueue.solver_version()})
        if status == 401:
            raise WorkerError('The site did not accept the worker token (it was replaced or removed, or it is wrong). Get the current one from the site\'s computer.')
        if status == 409:
            raise WorkerError(str(body.get('error') or 'The site and this worker run different versions of the solver. Update this computer\'s poker_lab folder.'))
        if status == 429:
            self.last_wait = float(max(self.poll, 30))
            return None
        if status != 200:
            raise Offline(f'status {status}')
        job = body.get('job')
        self.last_wait = float(body.get('wait_seconds') or self.poll) if isinstance(body.get('wait_seconds'), (int, float)) else self.poll
        return job if isinstance(job, dict) else None

    # ---- one job
    def solve(self, job):
        ident = job.get('id')
        if type(ident) is not str or not JOB_ID.fullmatch(ident):
            self.say('The site sent a job this worker does not understand; ignoring it.')
            return
        short = ident[:6]
        folder = self.root / ident
        folder.mkdir(exist_ok=True)
        engine = None
        try:
            spec, plan, target, budget, dtype = self.check(job)
            self.say(f'Claimed a {spec["street"]} job ({short}).')
            engine = se.make_engine(spec, self.engine_kind, dtype, compact=False, auto_compact=False)
            if engine.state_dtype() != dtype:
                raise se.SpecError(f'The card cannot hold this solve in {dtype} numbers, and the site asked for exactly those so that results do not depend on the machine.')
            outcome = self.run_job(job, ident, short, folder, engine, spec, plan, target, budget, dtype)
        except (se.SpecError, ab.BackendUnavailable, ValueError) as exc:
            self.give_up(job, short, folder, str(exc) or 'The job could not be solved here.')
            return
        except WorkerError:
            raise
        except Offline:
            self.say(f'Lost the connection to the site during job {short}; the checkpoint is kept.')
            return
        except Exception as exc:                                             # never a traceback with paths: the class name is enough for the site to show
            self.give_up(job, short, folder, f'The worker stopped unexpectedly ({exc.__class__.__name__}).')
            return
        finally:
            if engine is not None:
                engine.close()
        if outcome == 'stopped':
            self.say(f'Stopped: job {short} went back to its place in the line; its checkpoint is kept.')
        elif outcome:
            shutil.rmtree(folder, ignore_errors=True)

    def check(self, job):
        """The pieces of a job, checked. The spec goes through the same normalisation the site uses; nothing else in the job is looked at as code."""
        spec = se.normalize(job.get('spec'))
        if spec['street'] != job.get('street'):
            raise ValueError('The job does not match its own spec.')
        plan = job.get('plan')
        if not isinstance(plan, dict):
            raise ValueError('The job has no plan to lay the answer over the hand with.')
        target = job.get('target_pct')
        budget = job.get('budget_seconds')
        dtype = job.get('dtype')
        if type(target) not in (int, float) or not 0.01 <= target <= 50 or dtype not in ('float32', 'float64'):
            raise ValueError('The job has a target or number type this worker does not accept.')
        if budget is not None and (type(budget) not in (int, float) or not 1 <= budget <= 3.6e6):
            raise ValueError('The job has a time budget this worker does not accept.')
        if job.get('engine') != 'gpu' or not isinstance(job.get('lease'), str):
            raise ValueError('The job is not one for the graphics card.')
        return spec, plan, float(target), (float(budget) if budget else None), dtype

    def start_from(self, job, folder, engine):
        """(seconds already spent, history) after loading the best checkpoint: this worker's own if it is as far along as the site's, else the site's."""
        local, meta = folder / 'state.gz', folder / 'meta.json'
        given = job.get('checkpoint') if isinstance(job.get('checkpoint'), dict) else None
        far = 0
        if local.is_file():
            try:
                far = se.read_header(local).get('iterations', 0)
            except (OSError, ValueError, EOFError):
                far = 0
        if given is not None and isinstance(given.get('file'), str) and (given.get('iterations') or 0) > far:
            sent = folder / 'from-site.gz'
            try:
                sent.write_bytes(base64.b64decode(given['file'], validate=True))
                se.read_state(engine, sent)
                self.say(f'Continuing from the site\'s saved state at iteration {engine.iterations}.')
                return float(job.get('seconds_before') or 0.0), list(job.get('history') or [])
            except (ValueError, se.SpecError, OSError, EOFError):
                self.say('The saved state the site sent could not be used; starting this job from the beginning.')
            finally:
                sent.unlink(missing_ok=True)
            return 0.0, []
        if far:
            try:
                se.read_state(engine, local)
                saved = json.loads(meta.read_text(encoding='utf-8'))
                self.say(f'Continuing from this computer\'s checkpoint at iteration {engine.iterations}.')
                return float(saved.get('seconds', 0.0)), list(saved.get('history', []))
            except (ValueError, se.SpecError, OSError, EOFError):
                self.say('This computer\'s checkpoint could not be read; starting this job from the beginning.')
        return 0.0, []

    def checkpoint(self, folder, engine, seconds, history):
        se.write_state(engine, folder / 'state.gz')
        (folder / 'meta.json').write_text(json.dumps({'seconds': seconds, 'history': history[-gpuqueue.HISTORY_KEEP:]}), encoding='utf-8')

    def report(self, job, engine, seconds, gpu_seconds, history, note=''):
        """One progress report; True when the site says to stop (the job was cancelled or the lease was lost)."""
        pct = history[-1][2] if history else None
        try:
            status, body = self.post('progress', {'id': job['id'], 'lease': job['lease'], 'iterations': engine.iterations, 'exploitability': pct,
                                                  'seconds': round(seconds, 2), 'gpu_seconds': round(gpu_seconds, 2), 'note': note,
                                                  'history': history[-80:]})
        except Offline:
            return False                                                      # keep solving; the lease is two minutes long
        if status == 200 and not body.get('cancel'):
            return False
        return True

    def run_job(self, job, ident, short, folder, engine, spec, plan, target, budget, dtype):
        """Iterate to the target or the budget (the loop of SolveManager._run, so the stopping rule is the same), report, and upload. 'stopped', True or False."""
        before, history = self.start_from(job, folder, engine)
        pot = engine.pot
        started = last_report = last_cp = perf_counter()
        deadline = started + budget if budget else None
        check_time = per_iter = check_cost = 0.0
        next_check = engine.iterations + (3 if engine.iterations == 0 else 1)
        reason = 'time'
        while True:
            t0 = perf_counter()
            engine.iterate()
            per_iter = max(per_iter * 0.9, perf_counter() - t0)
            it = engine.iterations
            hit = False
            if it >= next_check:
                c0 = perf_counter()
                expl = engine.quick_exploitability()
                check_cost = perf_counter() - c0
                check_time += check_cost
                pct = expl / pot * 100
                history.append([it, round(before + perf_counter() - started - check_time, 2), round(pct, 4)])
                hit = pct <= target
                next_check = it + max(1 if it < 20 else 2, int(check_cost * 8 / max(per_iter, 1e-9)))
            if hit:
                reason = 'target'
                break
            if self.stopping:
                self.checkpoint(folder, engine, before + perf_counter() - started, history)
                self.post_quiet('release', {'id': ident, 'lease': job['lease']})
                return 'stopped'
            if deadline and perf_counter() + 4 * per_iter + check_cost > deadline:
                break
            now = perf_counter()
            if now - last_report >= self.report_every:
                last_report = now
                elapsed = before + now - started
                if self.report(job, engine, elapsed, self.card_seconds(now - started), history):
                    self.say(f'Job {short} was cancelled by the site; stopping it.')
                    shutil.rmtree(folder, ignore_errors=True)
                    return None
                self.say(f'Job {short}: iteration {it}, {history[-1][2]:g}% of the pot' if history else f'Job {short}: iteration {it}.')
            if now - last_cp >= self.checkpoint_every:
                last_cp = now
                self.checkpoint(folder, engine, before + now - started, history)
        seconds = before + perf_counter() - started
        gpu_seconds = self.card_seconds(perf_counter() - started)
        engine.finalize(reason, seconds)
        head = engine.header()
        pct = head['exploitability']['pct_pot']
        self.checkpoint(folder, engine, seconds, history)                      # also what is uploaded; if the upload fails, a restart finds it
        info = {'id': job.get('solve'), 'partial': False, 'iterations': engine.iterations, 'seconds': round(seconds, 1), 'target_pct': target,
                'status': 'done', 'stop_reason': reason, 'exploitability_pct': pct}
        overlay = sh.overlay(engine, spec, plan, sh.map_line(spec, plan), info)
        record = sc.record({'setting': 'card', 'engine': self.engine_kind, 'dtype': dtype, 'reason': '', 'notes': []}, engine, gpu_seconds)
        body = {'id': ident, 'lease': job['lease'], 'reason': reason, 'iterations': engine.iterations, 'exploitability_pct': pct, 'seconds': round(seconds, 2),
                'gpu_seconds': round(gpu_seconds, 2), 'history': history[-gpuqueue.HISTORY_KEEP:],
                'compute': {k: record.get(k) for k in ('engine', 'versions', 'notes', 'isomorphism') if record.get(k) is not None},
                'state': base64.b64encode((folder / 'state.gz').read_bytes()).decode('ascii'), 'overlay': overlay}
        return self.upload(short, body)

    def card_seconds(self, solving):
        """Seconds the card was in use: the time spent solving. A solve on the CPU (--allow-cpu) uses none, and the site charges none."""
        return float(solving) if self.engine_kind == 'gpu' else 0.0

    def upload(self, short, body):
        for attempt in range(6):
            try:
                status, reply = self.post('complete', body)
            except Offline:
                self.say(f'Could not reach the site to hand in job {short}; trying again in {self.poll:g} seconds.')
                self.pause(self.poll)
                if self.stopping:
                    return 'stopped'
                continue
            if status == 200:
                self.say(f'Finished job {short}: {body["iterations"]} iterations, {body["exploitability_pct"]:g}% of the pot, handed in.')
                return True
            self.say(f'The site did not accept job {short}: {reply.get("error") or "status " + str(status)}')
            return True                                                        # refused: the site has ended the job; nothing more to do with it
        self.say(f'Job {short} could not be handed in; its checkpoint is kept.')
        return 'stopped'

    def give_up(self, job, short, folder, reason):
        self.say(f'Job {short} cannot be solved here: {reason}')
        self.post_quiet('fail', {'id': job.get('id'), 'lease': job.get('lease'), 'reason': reason[:gpuqueue.REASON_MAX]})
        shutil.rmtree(folder, ignore_errors=True)

    def post_quiet(self, route, body):
        try:
            self.post(route, body)
        except Offline:
            pass


# --------------------------------------------------------------------------- the command line
def main(argv=None):
    for stream in (sys.stdout, sys.stderr):                # a console on a legacy code page must not stop a line from printing
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog='python -m poker_lab.worker', description=__doc__.split('\n\n')[0])
    parser.add_argument('--server', required=True, help='the site, for example https://poker.example.com (https only, except localhost)')
    parser.add_argument('--token-file', default=TOKEN_FILE, help=f'a file holding the worker token (default {TOKEN_FILE}); PHL_WORKER_TOKEN is used first when set')
    parser.add_argument('--once', action='store_true', help='solve one job (if one is waiting) and stop')
    parser.add_argument('--poll', type=float, default=10.0, help='seconds to wait between asking for work when none is waiting (default 10)')
    parser.add_argument('--allow-cpu', action='store_true', help='solve on NumPy when no card passed its self-test (for testing)')
    parser.add_argument('--work-dir', default=WORK_DIR, help=f'where checkpoints are kept (default {WORK_DIR})')
    parser.add_argument('--data-dir', default=None, help='where the GPU self-test record is (default: research-output next to the program)')
    parser.add_argument('--max-state-mb', type=int, default=MAX_STATE_MB, help=f'the largest saved state this worker will take (default {MAX_STATE_MB} MB)')
    args = parser.parse_args(argv)
    try:
        from .gpucheck import default_data_dir
        base = check_url(args.server)
        token = load_token(args.token_file)
        engine, device, device_mb = pick_engine(args.data_dir or default_data_dir(), args.allow_cpu)
        worker = Worker(Http(base, token), args.work_dir, engine, device, device_mb, args.max_state_mb, poll=max(2.0, args.poll))
        if hasattr(signal, 'SIGINT') and sys.platform != 'emscripten':
            signal.signal(signal.SIGINT, worker.request_stop)
        print(f'Worker ready: {device}. Asking {urlparse.urlsplit(base).netloc} for work. Press Ctrl+C to stop (a job in progress goes back in line).', flush=True)
        return worker.run(once=args.once)
    except WorkerError as exc:
        print(str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
