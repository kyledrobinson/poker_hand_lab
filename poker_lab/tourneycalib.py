"""How big a field this computer can deal: the cost table measured on the machine that runs the site (docs/TOURNEY_FIELD_SPEC.md, section B).

`tourneyplay.COSTS` is a default table measured on a development machine. A calibration run plays real hands at a full table of every game
with the real bots and the quick bots (the same work as `python -m poker_lab.tools.measure_tournament_costs`) and stores the result in
`tourney_costs.json` in the data folder together with what it was measured on: the number of processors, the system, a short hash of the
computer's name, the Python version and a digest of the code that decides how fast a hand is dealt. `tourneyplay.max_tables` uses the file
when it is there, is valid and still fits this computer and this code; otherwise it is ignored and the default table is used. A file from
another computer (the data folder was copied), from older code or damaged is never trusted.

The run is a background thread, bounded in time, with progress, and it can be stopped. On a shared site (server mode) only the administrator
starts it and the file lives in the site's data folder; until then the site keeps the default table. Stdlib only, no processes are started.
"""
import hashlib
import json
import math
import os
import platform
import threading
import time
from pathlib import Path
from random import Random

from . import ringplay, rotation as rotations, table_agents, tourney
from .practice import RingSession
from .variants import VARIANTS

FILE = "tourney_costs.json"
VERSION = 1
BUDGET_SECONDS = 45.0                # the measuring time of a full run (the whole run, with the set-up, is about a minute)
SHORT_SECONDS = 6.0                  # a short run: fewer hands per game, a few seconds, less exact
ABORT_FACTOR = 3.0                   # a run that is still on its first round after this many times its budget is given up
CHUNK_HANDS = 2                      # hands per game and bot setting in one round of a full run (Hold'em plays five times as many: it is cheap)
MAX_ROUNDS = 12
COST_RANGE = (0.05, 120000.0)        # milliseconds a hand may cost in a stored table
# The code whose speed decides what a hand costs: when any of it changes the stored table is out of date.
CODE_FILES = ("fastshare.py", "table_agents.py", "fasteval.py", "shorteval.py", "omahaeval.py", "drawmath.py", "mixed.py", "variants.py", "handmath.py", "practice.py")


def code_digest():
    """A digest of the source files that decide how fast a hand is dealt (line endings do not matter, so a Windows checkout agrees)."""
    base = Path(__file__).parent
    h = hashlib.sha256()
    for name in CODE_FILES:
        try:
            data = (base / name).read_bytes().replace(b"\r\n", b"\n")
        except OSError:
            data = b"missing"
        h.update(name.encode() + b"\0" + hashlib.sha256(data).digest())
    return h.hexdigest()[:16]


_DIGEST = []


def machine():
    """What a table is measured on. The computer's name is kept only as a short hash."""
    return {"cpus": os.cpu_count() or 1, "system": platform.system(), "machine": platform.machine(),
            "python": ".".join(platform.python_version_tuple()[:2]),
            "node": hashlib.sha256(platform.node().encode("utf-8", "replace")).hexdigest()[:12]}


def _path(folder):
    return Path(folder) / FILE


def validate(data, keys):
    """The costs in a stored calibration, {game: (real bots ms, quick bots ms)}, or raises ValueError with the reason it is not usable."""
    if type(data) is not dict or data.get("version") != VERSION:
        raise ValueError("not a calibration this version reads")
    table = data.get("costs")
    if type(table) is not dict:
        raise ValueError("no costs")
    out = {}
    for key in keys:
        row = table.get(key)
        if type(row) is not list or len(row) != 2 or any(type(v) not in (int, float) or isinstance(v, bool) or not math.isfinite(v)
                                                          or not COST_RANGE[0] <= v <= COST_RANGE[1] for v in row):
            raise ValueError(f"the cost of {key} is missing or not a sensible number")
        out[key] = (float(row[0]), float(row[1]))
    if type(data.get("machine")) is not dict or type(data.get("code")) is not str:
        raise ValueError("it does not say what it was measured on")
    return out


def stale_reason(data):
    """Why a stored calibration no longer fits this computer and this code, or None when it does."""
    here, then = machine(), data["machine"]
    for key, name in (("cpus", "the number of processors"), ("system", "the operating system"), ("machine", "the processor type"),
                      ("python", "the Python version"), ("node", "the computer")):
        if then.get(key) != here[key]:
            return f"{name} is not the one it was measured on"
    if data["code"] != (_DIGEST[0] if _DIGEST else _remember_digest()):
        return "the code that deals the hands has changed since"
    return None


def _remember_digest():
    _DIGEST.append(code_digest())
    return _DIGEST[0]


_CACHE = {}


def load(folder, keys):
    """(costs or None, status) for the data folder. The costs are used only when the file is valid and not stale; the status says what is stored
    and why it is or is not used, in words the lobby shows."""
    path = _path(folder)
    try:
        stat = path.stat()
    except OSError:
        return None, {"state": "default", "text": "The limits come from the default table, which was measured on another computer."}
    mark = (str(path), stat.st_mtime_ns, stat.st_size, tuple(keys))
    hit = _CACHE.get(mark)
    if hit is not None:
        return hit
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        costs = validate(data, keys)
    except (OSError, ValueError) as exc:
        result = (None, {"state": "invalid", "text": f"The stored measurement was ignored ({exc}). The limits come from the default table."})
    else:
        why = stale_reason(data)
        info = {"measured": data.get("measured"), "cpus": data["machine"].get("cpus"), "seconds": data.get("seconds"), "short": bool(data.get("short"))}
        if why:
            result = (None, {"state": "stale", "text": f"A measurement from {str(data.get('measured', ''))[:10] or 'earlier'} was ignored because {why}. "
                                                         "The limits come from the default table.", **info})
        else:
            result = (costs, {"state": "measured", "text": f"The limits come from a measurement on this computer ({info['cpus']} processors, "
                                                            f"{str(info['measured'] or '')[:10]}).", **info})
    if len(_CACHE) > 64:
        _CACHE.clear()
    _CACHE[mark] = result
    return result


def costs(folder, keys):
    return load(folder, keys)[0]


def save(folder, table, hands, seconds, short):
    """Store a finished measurement (atomically: a half-written file is never read)."""
    data = {"version": VERSION, "measured": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "seconds": round(seconds, 1), "short": bool(short),
            "machine": machine(), "code": _DIGEST[0] if _DIGEST else _remember_digest(), "hands": hands,
            "costs": {k: [round(v[0], 1), round(v[1], 1)] for k, v in table.items()}}
    path = _path(folder)
    Path(folder).mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(temp, path)
    return data


def forget(folder):
    """Go back to the default table."""
    try:
        _path(folder).unlink()
    except FileNotFoundError:
        pass


def one_game(key, samples, hands, bb=100, first=0):
    """Play `hands` real hands of a game at its largest table (at most nine seats), stacks 40 big blinds, mixed bot styles, fixed seeds (hand
    numbers from `first`), every seat a bot with `samples` boards per decision. Returns {ms: milliseconds a hand took, actions, seats}."""
    v = VARIANTS[key]
    seats = min(9, max(rotations.game_sizes(key)))
    level = {"sb": bb // 2, "bb": bb, "ante": 0}
    small, big, ante = tourney.stakes_for(v.family, v.structure, level, v.short)
    styles = table_agents.mixed_styles(11, seats)
    started = time.perf_counter()
    actions = 0
    for h in range(first, first + hands):
        record = {"title": "cost", "variant": key, "blinds": {"small": small, "big": big, "ante": ante}, "board": "", "actions": [],
                  "players": [{"name": f"P{i}", "stack": 40 * bb, "cards": ""} for i in range(seats)]}
        session = RingSession(record, "P0", key, "fresh", h)
        agents = [table_agents.make_agent(styles[i], False, samples) for i in range(seats)]
        rngs = [Random(h * 16 + i) for i in range(seats)]
        table_agents.play_out(session, agents, rngs)
        actions += len(session.log)
    return {"ms": (time.perf_counter() - started) / hands * 1000, "actions": actions / hands, "seats": seats}


class Calibration:
    """One measurement at a time for one data folder, in a background thread."""

    def __init__(self, folder, games, measure):
        """`games` are the game keys; `measure(game, policy, hands, first)` plays that many real hands and returns the milliseconds a hand took."""
        self.folder, self.games, self.measure = Path(folder), list(games), measure
        self.lock = threading.Lock()
        self.stop_flag = threading.Event()
        self.thread = None
        self.state = {"running": False, "percent": 0, "round": 0, "rounds": 0, "game": None, "elapsed": 0.0, "error": None, "finished": False, "short": False}

    def status(self):
        with self.lock:
            return dict(self.state)

    def start(self, short=False):
        with self.lock:
            if self.state["running"]:
                raise ValueError("A measurement is already running")
            self.stop_flag.clear()
            rounds = 2 if short else MAX_ROUNDS
            self.state = {"running": True, "percent": 0, "round": 0, "rounds": rounds, "game": None, "elapsed": 0.0, "error": None,
                          "finished": False, "short": bool(short), "budget": SHORT_SECONDS if short else BUDGET_SECONDS}
            self.thread = threading.Thread(target=self._run, args=(bool(short),), name="tourney-calibration", daemon=True)
            self.thread.start()
        return self.status()

    def stop(self):
        self.stop_flag.set()
        return self.status()

    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def _run(self, short):
        started = time.perf_counter()
        budget = SHORT_SECONDS if short else BUDGET_SECONDS
        chunk = 1 if short else CHUNK_HANDS
        rounds = 2 if short else MAX_ROUNDS
        total_ms = {(g, p): 0.0 for g in self.games for p in ("same", "quick")}
        hands = {(g, p): 0 for g in self.games for p in ("same", "quick")}
        try:
            for rnd in range(rounds):
                for game in self.games:
                    for policy in ("same", "quick"):
                        if self.stop_flag.is_set():
                            self._set(running=False, error="Stopped. The earlier table is still in use.", elapsed=round(time.perf_counter() - started, 1))
                            return
                        elapsed = time.perf_counter() - started
                        if rnd > 0 and elapsed >= budget:
                            raise _Done()
                        if rnd == 0 and elapsed >= budget * ABORT_FACTOR:
                            raise ValueError("This computer is too slow to measure in about a minute. The earlier table is still in use.")
                        n = chunk * (5 if game in ("nlhe", "lhe") else 1)
                        self._set(game=game, elapsed=round(elapsed, 1), round=rnd + 1, percent=min(99, round(100 * elapsed / budget)))
                        ms = self.measure(game, policy, n, hands[(game, policy)])
                        total_ms[(game, policy)] += ms * n
                        hands[(game, policy)] += n
            raise _Done()
        except _Done:
            pass
        except Exception as exc:                          # a failed run keeps the earlier table
            self._set(running=False, error=str(exc), elapsed=round(time.perf_counter() - started, 1))
            return
        table = {g: (total_ms[(g, "same")] / hands[(g, "same")], total_ms[(g, "quick")] / hands[(g, "quick")]) for g in self.games}
        try:
            save(self.folder, table, {g: hands[(g, "same")] for g in self.games}, time.perf_counter() - started, short)
        except OSError as exc:
            self._set(running=False, error=f"The measurement could not be stored: {exc}", elapsed=round(time.perf_counter() - started, 1))
            return
        self._set(running=False, finished=True, percent=100, game=None, elapsed=round(time.perf_counter() - started, 1))


class _Done(Exception):
    pass
