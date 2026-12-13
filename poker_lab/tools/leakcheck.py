"""Find files and databases a test leaves open, by running the test (not by reading the code).

    python -m poker_lab.tools.leakcheck tests.test_played [tests.test_x ...] [--jobs 2] [--json out.json]

Each test module runs in its own process (several at a time with --jobs).  In that process the tests run in-process, one by one;
after each test's cleanups, WITHOUT gc.collect(), the tool lists every file descriptor that still points at a .db, .db-wal, .db-shm,
.gz, .json or .txt file under the temp directory (Linux: /proc/self/fd), and every sqlite3 connection or file object that is still
open, with the line that opened it (25 frames: recorded by wrapping sqlite3.connect and open(), because tracemalloc over a whole test module
makes numeric tests 40 times slower; --tracemalloc turns real tracemalloc on, and it is on by default where /proc/self/fd is missing).  CPython frees an object the moment its last reference goes, so anything
still open here is held by something or sits in a reference cycle.  Every ResourceWarning is captured the same way (the allocation
site of each unclosed connection or file).  On a system without /proc/self/fd (Windows, macOS) only the object scan, the
ResourceWarnings and one gc.collect() at the end of the module are used.

Exit status 1 when anything leaked, or a module has a failing test or did not run (it was not fully checked).  Nothing is written outside the optional --json file."""
from __future__ import annotations

import argparse
import gc
import json
import os
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest
import warnings
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SUFFIXES = (".db", ".db-wal", ".db-shm", ".gz", ".json", ".txt")
FRAMES = 25
HERE = Path(__file__).resolve()


def temp_roots():
    roots = set()
    for base in {tempfile.gettempdir(), os.environ.get("TMPDIR", "")}:
        if base:
            try:
                roots.add(os.path.realpath(base))
            except OSError:
                pass
    return roots


def watched(path: str, roots) -> bool:
    clean = path[:-len(" (deleted)")] if path.endswith(" (deleted)") else path
    real = os.path.normcase(clean)
    return clean.endswith(SUFFIXES) and any(real.startswith(os.path.normcase(r) + os.sep) for r in roots)


def open_descriptors(roots) -> dict:
    """{fd: path} of the descriptors on a watched file; {} where /proc/self/fd does not exist."""
    out = {}
    folder = "/proc/self/fd"
    if not os.path.isdir(folder):
        return out
    for name in os.listdir(folder):
        try:
            target = os.readlink(os.path.join(folder, name))
        except OSError:
            continue
        if target.startswith("/") and watched(target, roots):
            out[int(name)] = target
    return out


SITES = {}                                                                     # id(object) -> (type name, frames, serial number): where each connection / file was opened
SERIAL = [0]
CURRENT = ["(loading)"]                                                        # the test that is running, for the ResourceWarnings that arrive from a collection


def caller_frames(skip=2):
    out, frame = [], sys._getframe(skip)
    while frame is not None and len(out) < FRAMES:
        out.append(f"{frame.f_code.co_filename}:{frame.f_lineno}")
        frame = frame.f_back
    return out[::-1]                                                           # oldest first, like tracemalloc


def remember(obj, frames):
    SERIAL[0] += 1
    SITES[id(obj)] = (type(obj).__name__, frames, SERIAL[0])                              # not dropped when the object dies: a ResourceWarning is raised while it is being freed
    if len(SITES) > 20000:
        for old in list(SITES)[:5000]:
            SITES.pop(old, None)


def opened_at(obj):
    if tracemalloc.is_tracing():
        trace = tracemalloc.get_object_traceback(obj)
        if trace is not None:
            return frames_of(trace)
    entry = SITES.get(id(obj))
    return entry[1] if entry and entry[0] == type(obj).__name__ else []


def install_recorders():
    """Wrap sqlite3.connect, builtins.open and io.open so that every connection and file knows the line that opened it."""
    import builtins
    import io
    import sqlite3
    real_connect, real_open = sqlite3.connect, io.open

    def connect(*args, **kw):
        conn = real_connect(*args, **kw)
        remember(conn, caller_frames())
        return conn

    def opener(*args, **kw):
        handle = real_open(*args, **kw)
        remember(handle, caller_frames())
        return handle
    sqlite3.connect, io.open, builtins.open = connect, opener, opener
    return real_connect, real_open


def frames_of(trace):
    """tracemalloc frames, oldest first, as 'file:line'."""
    if trace is None:
        return []
    return [f"{f.filename}:{f.lineno}" for f in trace]


def site_of(frames):
    """The innermost frame in the site or its tests (the line that opened it), else the innermost non-library frame."""
    own = [f for f in frames if str(ROOT) in f and "/tools/leakcheck.py" not in f.replace("\\", "/")]
    pick = own[-1] if own else (frames[-1] if frames else "unknown")
    try:
        return str(Path(pick.rsplit(":", 1)[0]).relative_to(ROOT).as_posix()) + ":" + pick.rsplit(":", 1)[1]
    except ValueError:
        return pick


def scan_objects(roots, seen, since=0, older=None):
    """Open sqlite3 connections and raw file objects that gc can still see (no collection is run).  seen: ids already reported;
    since: ignore what was opened before this serial number (a class-level fixture that its tearDownClass closes later);
    older: when given, the paths of those older objects are added to it."""
    import sqlite3
    found = []
    for obj in gc.get_objects():
        kind = type(obj)
        if issubclass(kind, sqlite3.Connection):
            try:
                rows = obj.execute("PRAGMA database_list").fetchall()
            except sqlite3.ProgrammingError as exc:
                if "closed" in str(exc).lower():
                    continue
                rows = []                                                      # opened in another thread: path unknown
            except sqlite3.Error:
                rows = []
            path = next((r[2] for r in rows if r[2]), "")
            if rows and not path:
                continue                                                       # in-memory
            if path and not watched(os.path.realpath(path), roots) and not watched(path, roots):
                continue
            label = f"sqlite3.Connection {path or '(path unknown: other thread)'}"
        elif kind.__name__ in ("FileIO", "BufferedReader", "BufferedWriter", "BufferedRandom", "TextIOWrapper") and getattr(obj, "closed", True) is False:
            name = getattr(obj, "name", "")
            if kind.__name__ != "FileIO" and not isinstance(name, str):
                continue
            if not isinstance(name, str) or not watched(os.path.realpath(name), roots):
                continue
            label = f"file {name}"
        else:
            continue
        entry = SITES.get(id(obj))
        if entry and entry[0] == kind.__name__ and entry[2] <= since:
            if older is not None:
                older.add(label.split(" ", 1)[1])
            continue
        key = (id(obj), label)
        if key in seen:
            continue
        seen.add(key)
        found.append({"what": label, "frames": opened_at(obj)})
    unique = {}
    for item in found:                                                         # a text file is three objects (wrapper, buffer, raw): keep the one with a recorded site
        if item["what"] not in unique or (item["frames"] and not unique[item["what"]]["frames"]):
            unique[item["what"]] = item
    return list(unique.values())


class LeakResult(unittest.TextTestResult):
    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        self.roots = temp_roots()
        self.leaks = []
        self.seen = set()
        self.before = {}
        self.started_at = 0
        self.warned = []
        self.current = "(module level)"

    def startTest(self, test):
        super().startTest(test)
        self.current = CURRENT[0] = test.id()
        self.before = open_descriptors(self.roots)
        self.started_at = SERIAL[0]

    def stopTest(self, test):                                                   # called after the test's cleanups
        super().stopTest(test)
        after = open_descriptors(self.roots)
        new = {fd: p for fd, p in after.items() if self.before.get(fd) != p}
        if new:
            self.record(test.id(), new)
        self.before = after

    def record(self, test_id, new):
        older = set()
        objects = scan_objects(self.roots, self.seen, self.started_at, older)
        for item in objects:
            self.leaks.append({"test": test_id, "what": item["what"], "opened_at": site_of(item["frames"]), "frames": item["frames"]})
        named = {item["what"].split(" ", 1)[1] for item in objects}
        for fd, path in sorted(new.items()):
            plain = path[:-len(" (deleted)")] if path.endswith(" (deleted)") else path
            if any(plain == n or os.path.realpath(n) == plain for n in named):
                continue                                                        # already listed through its object
            if any(plain.startswith(n + "-") or os.path.realpath(n) + "-" == plain[:len(os.path.realpath(n)) + 1] for n in named):
                continue                                                        # a connection's own -wal / -shm / -journal files
            if plain in older or os.path.realpath(plain) in {os.path.realpath(o) for o in older}:
                continue                                                        # an extra descriptor of a database a class fixture already had open
            held = set(self.before.values())
            if any(plain.endswith(tail) and plain[:-len(tail)] in held for tail in ("-wal", "-shm", "-journal")):
                continue                                                        # the log files of a database that was already open when the test began
            self.leaks.append({"test": test_id, "what": f"fd {fd} -> {path}", "opened_at": "no live Python object found (os.open, or held by C code)", "frames": []})


def run_module(name: str, use_tracemalloc=None) -> dict:
    """Run one test module in this process and return {'module', 'tests', 'ok', 'leaks': [...], 'warnings': [...]}."""
    if use_tracemalloc is None:
        use_tracemalloc = not os.path.isdir("/proc/self/fd")
    if use_tracemalloc:
        tracemalloc.start(FRAMES)
    real_connect, real_open = install_recorders()
    captured = []
    result = None
    stream = open(os.devnull, "w", encoding="utf-8")
    with warnings.catch_warnings(record=True):
        warnings.simplefilter("always", ResourceWarning)
        original = warnings._showwarnmsg_impl

        def on_warning(msg):                                                   # format now: the source object is going away
            if issubclass(msg.category, ResourceWarning):
                captured.append({"during": CURRENT[0], "message": str(msg.message),
                                 "frames": opened_at(msg.source) if msg.source is not None else []})
        warnings._showwarnmsg_impl = on_warning
        try:
            suite = unittest.defaultTestLoader.loadTestsFromName(name)
            runner = unittest.TextTestRunner(stream=stream, verbosity=0, resultclass=LeakResult, warnings=None)
            result = runner.run(suite)
            result.current = CURRENT[0] = "(module level: class fixtures and teardown)"
            if not open_descriptors(result.roots) and sys.platform != "linux":
                gc.collect()                                                    # no /proc: let ResourceWarning speak
            leftover = {fd: p for fd, p in open_descriptors(result.roots).items() if result.before.get(fd) != p}      # not those already listed
            if leftover:
                result.record("(after the module's class-level teardown)", leftover)
        finally:
            import builtins
            import io
            import sqlite3
            sqlite3.connect, io.open, builtins.open = real_connect, real_open, real_open
            warnings._showwarnmsg_impl = original
    stream.close()
    leaks = result.leaks
    for item in captured:
        item["opened_at"] = site_of(item["frames"])
    return {"module": name, "tests": result.testsRun, "ok": result.wasSuccessful(), "failures": len(result.failures) + len(result.errors),
            "leaks": leaks, "warnings": captured}


def show(report: dict, verbose=False) -> list[str]:
    lines = [f"{report['module']}: {report['tests']} tests, {len(report['leaks'])} open at the end of a test, {len(report['warnings'])} ResourceWarning(s)"
             + ("" if report["ok"] else f"  ({report['failures']} test failure(s): the module itself is not green)")]
    for leak in report["leaks"]:
        lines.append(f"  LEAK in {leak['test']}\n       {leak['what']}\n       opened at {leak['opened_at']}")
        if verbose:
            lines += [f"         {f}" for f in leak["frames"]]
    for item in report["warnings"]:
        lines.append(f"  WARNING during {item['during']}\n       {item['message']}\n       allocated at {item['opened_at']}")
        if verbose:
            lines += [f"         {f}" for f in item["frames"]]
    return lines


def run_child(name: str, extra=()) -> dict:
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    proc = subprocess.run([sys.executable, str(HERE), "--child", name, *extra], cwd=ROOT, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    marker = "LEAKCHECK-JSON "
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith(marker):
            return json.loads(line[len(marker):])
    return {"module": name, "tests": 0, "ok": False, "failures": 1, "leaks": [], "warnings": [],
            "crashed": (proc.stderr or proc.stdout)[-800:]}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("modules", nargs="*", help="test modules, e.g. tests.test_played")
    parser.add_argument("--jobs", type=int, default=2, help="modules at a time, one process each (default 2)")
    parser.add_argument("--json", default=None, help="also write the full report to this file")
    parser.add_argument("--frames", action="store_true", help="print the whole allocation stack of each leak")
    parser.add_argument("--tracemalloc", action="store_true", help="use tracemalloc (25 frames) for the open sites: exact, but slow on numeric tests")
    parser.add_argument("--child", default=None, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.child:
        sys.path.insert(0, str(ROOT))
        report = run_module(args.child, args.tracemalloc or None)
        print("LEAKCHECK-JSON " + json.dumps(report))
        return 0
    if not args.modules:
        parser.error("name at least one test module")
    started = time.time()
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        reports = list(pool.map(lambda m: run_child(m, ["--tracemalloc"] if args.tracemalloc else []), args.modules))
    total = 0
    for report in reports:
        print("\n".join(show(report, args.frames)))
        if report.get("crashed"):
            print("  the child process produced no report:\n    " + report["crashed"].replace("\n", "\n    "))
        total += len(report["leaks"]) + len(report["warnings"])
    print(f"{total} leak report(s) in {len(reports)} module(s), {round(time.time() - started, 1)} s")
    if args.json:
        Path(args.json).write_text(json.dumps(reports, indent=1), encoding="utf-8")
    return 1 if total or any(r.get("crashed") or not r["ok"] for r in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
