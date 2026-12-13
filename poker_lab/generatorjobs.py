"""Generator runs for the web page: generate candidates, test each one in the background, rank, save, list.

Like `turnjobs.py`, a run has its own thread and the server's lock is NOT held while it works; this module keeps its
own lock around the job table. One run at a time (every test already uses a core). Every finished candidate is saved
at once to <out>/concepts/_runs/<id>.json, so Stop (or the time budget, or a restart) keeps what had finished.
"""
from collections import OrderedDict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import threading
import time

from . import concepts, families, generator, interview as interviews

KEEP_JOBS = 12
RUN_ID = re.compile(r"run-[0-9a-f]{8}")
STATES = ("running", "done", "stopped", "budget", "error")


class GeneratorJobs:
    def __init__(self, root, library):
        self.dir = Path(root) / "concepts" / "_runs"
        self.library = library
        self.lock = threading.Lock()
        self.jobs = OrderedDict()

    # ---- requests
    def handle(self, route, data):
        name = route[len("/api/generator/"):]
        if name == "options":
            return self.options()
        if name == "start":
            return self.start(data)
        if name == "status":
            return self.find(data).view()
        if name == "stop":
            return self.stop(data)
        if name == "result":
            return self.result(data)
        if name == "rank":
            return self.rank(data)
        if name == "runs":
            return {"runs": self.runs()}
        raise ValueError("Unknown operation")

    @staticmethod
    def _id(data):
        ident = data.get("run")
        if type(ident) is not str or not RUN_ID.fullmatch(ident):
            raise ValueError("That run is not available.")
        return ident

    def find(self, data):
        ident = self._id(data)
        with self.lock:
            job = self.jobs.get(ident)
        if job is None:
            return _Stored(self, ident)                       # an earlier session's run: only what was saved
        return job

    def options(self):
        out = generator.options_payload()
        out["runs"] = self.runs()
        out["presets"] = [{"key": p["key"], "label": p["label"], "family": p.get("family", "board")}
                          for p in concepts.PRESETS + families.PRESETS]
        out["submitted"] = [{"id": c["id"], "name": c["name"], "shape": c["shape"]} for c in self.library.list()]
        out["folder"] = str(self.dir.resolve())
        return out

    def _base(self, data):
        """The base concept for "variations": {"preset": key}, {"submitted": id} or {"concept": {...}}."""
        spec = data.get("base")
        if spec is None:
            return None, None
        if type(spec) is not dict or len(spec) != 1:
            raise ValueError("The base must be a shipped game, a submitted concept, or a concept.")
        (kind, value), = spec.items()
        if kind == "preset":
            preset = next((p for p in concepts.PRESETS + families.PRESETS if p["key"] == value), None)
            if preset is None:
                raise ValueError("Unknown shipped game.")
            if preset.get("family", "board") != "board":
                concept = concepts.normalize({k: v for k, v in preset.items() if k not in ("key", "label", "pitch")})
                return concept, {"label": preset["label"], "concept": concept}
            fields = {k: preset[k] for k in ("hole_cards", "use", "pot", "betting", "players", "button", "streak_wins",
                                             "streak_big_blind") if k in preset}
            concept = concepts.normalize({**concepts.DEFAULT, "name": preset["label"][:60], **fields})
            return concept, {"label": preset["label"], "concept": concept}
        if kind == "submitted":
            concept = self.library.open(value)["concept"]
            return concept, {"label": concept["name"], "concept": concept}
        if kind == "concept":
            concept = concepts.normalize(value)
            return concept, {"label": concept["name"], "concept": concept}
        raise ValueError("The base must be a shipped game, a submitted concept, or a concept.")

    def start(self, data):
        base, base_info = self._base(data)
        if base is not None and "family" not in data and families.family_of(base) != "board":
            data = {**data, "family": families.family_of(base)}                     # variations of a stud or draw game stay in its family
        settings = generator.check_settings(data)
        answers = interviews.check_answers(data.get("interview")) if data.get("interview") else None
        if settings["method"] == "variations" and base is None:
            raise ValueError("Pick a base concept to make variations of.")
        with self.lock:
            if any(job.status == "running" for job in self.jobs.values()):
                raise ValueError("A generator run is still going. Stop it or wait for it to finish.")
            ident = "run-" + secrets.token_hex(4)
            job = Job(self, ident, settings, base, base_info if settings["method"] == "variations" else None)
            job._record["interview"] = answers or None
            self.jobs[ident] = job
            while len(self.jobs) > KEEP_JOBS:
                victim = next((k for k, j in self.jobs.items() if j.status != "running"), None)
                if victim is None:
                    break
                del self.jobs[victim]
        job.thread = threading.Thread(target=job.run, daemon=True)
        job.thread.start()
        return job.view()

    def stop(self, data):
        job = self.find(data)
        if isinstance(job, Job) and job.status == "running":
            job.stop.set()
            if job.thread is not None:
                job.thread.join(30)
        return job.view()

    def result(self, data):
        return self.find(data).record()

    def rank(self, data):
        record = self.find(data).record()
        prefs = generator.check_prefs(data.get("prefs"))
        return {"run": record["id"], "order": generator.rank(record["candidates"], prefs), "formula": generator.formula(prefs)}

    # ---- storage
    def path(self, ident):
        if not RUN_ID.fullmatch(ident):
            raise ValueError("That run is not available.")
        return self.dir / f"{ident}.json"

    def save(self, record):
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.path(record["id"])
        temp = path.with_suffix(".json.tmp")
        temp.write_text(json.dumps(record, indent=1, sort_keys=True, allow_nan=False), encoding="utf-8")
        os.replace(temp, path)

    def load(self, ident):
        path = self.path(ident)
        if not path.is_file():
            raise ValueError("That run is not available.")
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("status") == "running":                   # the server stopped while it ran
            record["status"] = "stopped"
            record["message"] = "The server stopped before this run finished; the candidates that had been tested are kept."
        return record

    def runs(self):
        out = []
        if self.dir.is_dir():
            for path in self.dir.glob("run-*.json"):
                try:
                    with self.lock:
                        live = self.jobs.get(path.stem)
                    record = live.record() if live is not None else self.load(path.stem)
                    s = record["settings"]
                    out.append({"id": record["id"], "created": record["created"], "status": record["status"], "method": s["method"],
                                "seed": s["seed"], "count": s["count"], "tested": len(record["candidates"]),
                                "base": (record.get("base") or {}).get("label"), "message": record.get("message", "")})
                except (ValueError, KeyError, TypeError, OSError):
                    continue                                       # a damaged file never hides the others
        return sorted(out, key=lambda r: (r["created"], r["id"]), reverse=True)[:50]

    # ---- provenance for a submitted concept
    def provenance(self, ref, concept):
        """What to store with a submitted concept that came from a run: the settings and seed that reproduce it, and what
        was measured. Taken from the stored run, never from the page. None when the page names no run."""
        if ref is None:
            return None
        if type(ref) is not dict or type(ref.get("digest")) is not str:
            raise ValueError("Unknown generator run.")
        record = self.find({"run": ref.get("run")}).record()
        found = next((c for c in record["candidates"] if c["digest"] == ref["digest"]), None)
        if found is None or found["digest"] != concepts.rules_digest(concept):
            raise ValueError("That concept is not one this run produced and tested.")
        s = record["settings"]
        return {"run": record["id"], "created": record["created"], "method": s["method"], "seed": s["seed"], "count": s["count"],
                "floor": s["floor"], "locks": s["locks"], "hands": s["hands"], "budget_seconds": s["budget_seconds"],
                "base": record.get("base"), "candidate": found["index"], "compared_with_submitted": record["compared_with_submitted"],
                "test": found["test"], "interview": record.get("interview"),
                "how_to_reproduce": "The same method, seed, count, floor, locks and base give the same list of candidates, "
                                    "provided the same concepts are submitted; the test hands use the same seed."}


class _Stored:
    """A run from an earlier session: what was saved, read only."""

    def __init__(self, jobs, ident):
        self.jobs, self.ident = jobs, ident
        self.status = "stopped"

    def record(self):
        return self.jobs.load(self.ident)

    def view(self):
        record = self.record()
        return {"run": record["id"], "status": record["status"], "phase": "finished", "generated": record["generated"],
                "tested": len(record["candidates"]), "current": None, "elapsed": record["seconds"],
                "budget_seconds": record["settings"]["budget_seconds"], "message": record.get("message", "")}


class Job:
    def __init__(self, jobs, ident, settings, base, base_info):
        self.jobs, self.id, self.settings, self.base = jobs, ident, settings, base
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.thread = None
        self.status, self.phase = "running", "generating"
        self.started = time.monotonic()
        self.finished = None
        self.current = None
        self.hands_done = 0
        self.message = ""
        self._record = {"id": ident, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"), "status": "running",
                        "settings": settings, "base": base_info, "generated": 0, "considered": 0, "dropped": {}, "short": None,
                        "space_size": None, "compared_with_submitted": 0, "candidates": [], "untested": [], "seconds": 0.0,
                        "message": "", "honesty": "Counts of what happened in test hands between the built-in equity bots. "
                                                  "They do not say a game is balanced, fair, fun or solved."}

    def tick(self, done):
        self.hands_done = done

    def record(self):
        with self.lock:
            return json.loads(json.dumps(self._record))

    def view(self):
        with self.lock:
            r = self._record
            return {"run": self.id, "status": self.status, "phase": self.phase, "generated": r["generated"],
                    "tested": len(r["candidates"]), "current": dict(self.current, hands_done=self.hands_done) if self.current else None,
                    "elapsed": round((self.finished or time.monotonic()) - self.started, 1),
                    "budget_seconds": self.settings["budget_seconds"], "message": self.message}

    def _save(self, **changes):
        with self.lock:
            self._record.update(changes)
            self._record["seconds"] = round((self.finished or time.monotonic()) - self.started, 2)
            snapshot = json.loads(json.dumps(self._record))
        self.jobs.save(snapshot)

    def _finish(self, status, message):
        with self.lock:
            self.status, self.phase, self.message, self.current = status, "finished", message, None
            self.finished = time.monotonic()
        self._save(status=status, message=message)

    def run(self):
        settings = self.settings
        try:
            submitted = [self.jobs.library.open(item["id"]) for item in self.jobs.library.list()]
            made = generator.generate(settings, self.base, submitted)
            candidates = made["candidates"]
            self._save(generated=len(candidates), considered=made["considered"], dropped=made["dropped"], short=made["short"],
                       space_size=made["space_size"], compared_with_submitted=len(submitted))
            with self.lock:
                self.phase = "testing"
            deadline = self.started + settings["budget_seconds"]
            total = len(candidates)
            for i, candidate in enumerate(candidates):
                if self.stop.is_set():
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                limit = max(1.0, remaining / (total - i))         # each untested candidate gets an equal share of what is left
                with self.lock:
                    self.current = {"index": i + 1, "of": total, "name": candidate["name"], "hands": settings["hands"]}
                    self.hands_done = 0
                try:
                    sim = concepts.simulate(candidate["concept"], settings["hands"], settings["seed"], time_limit=limit,
                                            stop=self.stop, tick=self.tick)
                except Exception as exc:                          # a failure is a finding about the candidate, not a reason to lose the run
                    sim = {"hands": 0, "requested": settings["hands"], "seconds": 0.0, "seed": settings["seed"], "stopped": False,
                           "error": {"hand": 0, "message": str(exc) or type(exc).__name__}, "positions": []}
                if sim.get("stopped"):
                    break                                          # the one being tested when Stop was pressed is not finished: not kept
                candidate["test"] = generator.test_record(sim, candidate["concept"]) if sim["hands"] else {
                    "hands": 0, "requested": sim["requested"], "seconds": sim["seconds"], "seed": sim["seed"], "timed_out": False,
                    "error": sim.get("error"), "metrics": generator.metrics_from(sim, candidate["concept"])}
                with self.lock:
                    self._record["candidates"].append(candidate)
                self._save()
            left = candidates[len(self._record["candidates"]):]
            self._save(untested=[{"index": c["index"], "name": c["name"], "digest": c["digest"]} for c in left])
            tested = len(self._record["candidates"])
            seconds = round(time.monotonic() - self.started, 1)
            if not left:
                self._finish("done", f"Tested {tested} of {total} candidates in {seconds} s.")
            elif self.stop.is_set():
                self._finish("stopped", f"Stopped: kept the {tested} candidate{'s' if tested != 1 else ''} that had finished; {len(left)} not tested.")
            else:
                self._finish("budget", f"The time budget of {settings['budget_seconds']} s ran out: kept the {tested} candidate"
                                       f"{'s' if tested != 1 else ''} tested; {len(left)} not tested.")
        except BaseException as exc:                              # never lose the thread; say what happened on the page
            text = str(exc) if isinstance(exc, ValueError) else f"The generator stopped unexpectedly ({exc.__class__.__name__}: {exc})."
            self._finish("error", text)
