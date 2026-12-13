"""Storage of the played-hand database: compressing old rows, measuring what is kept where, freeing solver states.

New hands are written compressed (played.py). Rows written before migration 5 keep their text in `record_json` /
`result_json` until `compress_step` converts them: each row is converted in its own transaction, only after the
compressed bytes decompress to exactly the same text and (for a hand) the record still hashes to the digest kept with it.
A row that fails either check is left as it was and counted. Stopping the server half way loses nothing: the next run
carries on with the rows that are still text.
"""
import json
import os
import threading
from pathlib import Path

from . import played

BATCH = 100
CATEGORY_LABELS = {"hands": "Hands", "evaluations": "Evaluations (Decision maths)", "solves": "Solves", "exports": "Exports",
                   "photos": "Photos", "reports": "Reports", "other": "Everything else (charts, concepts, library, experiments)"}


def _count(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()[0]


def progress(history) -> dict:
    """How far the conversion of older rows has got, from the rows themselves (nothing is remembered between runs)."""
    conn = history.connect(create=False)
    if conn is None:
        return {"hands_total": 0, "hands_done": 0, "evaluations_total": 0, "evaluations_done": 0, "failed": 0, "finished": True,
                "verified": None}
    try:
        out = {"hands_total": _count(conn, "SELECT COUNT(*) FROM hands"),
               "hands_done": _count(conn, "SELECT COUNT(*) FROM hands WHERE record_z IS NOT NULL"),
               "evaluations_total": _count(conn, "SELECT COUNT(*) FROM evaluations"),
               "evaluations_done": _count(conn, "SELECT COUNT(*) FROM evaluations WHERE result_z IS NOT NULL")}
        failed = conn.execute("SELECT value FROM meta WHERE key = 'compress_failed'").fetchone()
        out["failed"] = len(json.loads(failed[0])) if failed else 0
        verified = conn.execute("SELECT value FROM meta WHERE key = 'compress_verified'").fetchone()
        out["verified"] = json.loads(verified[0]) if verified else None
    finally:
        conn.close()
    out["finished"] = out["hands_done"] + out["failed"] >= out["hands_total"] and out["evaluations_done"] >= out["evaluations_total"]
    return out


def _failed_ids(conn):
    row = conn.execute("SELECT value FROM meta WHERE key = 'compress_failed'").fetchone()
    return set(json.loads(row[0])) if row else set()


def compress_step(history, limit=BATCH) -> dict:
    """Convert up to `limit` rows that are still text. Returns {"converted", "failed", "left"}; "left" is 0 when nothing is
    waiting any more (rows that failed their checks are not retried in the same run)."""
    converted = failed = 0
    conn = history.connect(create=False)
    if conn is None:
        return {"converted": 0, "failed": 0, "left": 0}
    try:
        skip = _failed_ids(conn)
        rows = conn.execute("SELECT id, record_json, meta_json, record_digest FROM hands WHERE record_z IS NULL AND record_json != ''"
                            " ORDER BY rowid LIMIT ?", (limit + len(skip),)).fetchall()
        for row in rows:
            if row["id"] in skip or converted + failed >= limit:
                continue
            text = row["record_json"]
            try:
                blob = played.pack(text)
                again = played.unpack(blob)
                record = json.loads(again)
                ok = again == text and played.digest_of(record, json.loads(row["meta_json"])) == row["record_digest"]
            except (ValueError, TypeError, OSError):
                ok = False
            if not ok:
                failed += 1
                skip.add(row["id"])
                continue
            with history.lock:
                conn.execute("BEGIN IMMEDIATE")
                done = conn.execute("UPDATE hands SET record_z = ?, record_json = '' WHERE id = ? AND record_z IS NULL AND record_json = ?",
                                    (blob, row["id"], text)).rowcount
                conn.execute("COMMIT")
            converted += done
        rows = conn.execute("SELECT hand_id, evaluator, evaluator_version, params_digest, result_json FROM evaluations"
                            " WHERE result_z IS NULL AND result_json != '' LIMIT ?", (limit,)).fetchall()
        for row in rows:
            text = row["result_json"]
            blob = played.pack(text)
            if played.unpack(blob) != text:
                failed += 1
                continue
            with history.lock:
                conn.execute("BEGIN IMMEDIATE")
                converted += conn.execute(
                    "UPDATE evaluations SET result_z = ?, result_json = '' WHERE hand_id = ? AND evaluator = ? AND evaluator_version = ?"
                    " AND params_digest = ? AND result_z IS NULL AND result_json = ?",
                    (blob, row["hand_id"], row["evaluator"], row["evaluator_version"], row["params_digest"], text)).rowcount
                conn.execute("COMMIT")
        if skip:
            with history.lock:
                conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('compress_failed', ?)", (json.dumps(sorted(skip)),))
        left = _count(conn, "SELECT COUNT(*) FROM hands WHERE record_z IS NULL AND record_json != ''") - len(skip) \
            + _count(conn, "SELECT COUNT(*) FROM evaluations WHERE result_z IS NULL AND result_json != ''")
    finally:
        conn.close()
    return {"converted": converted, "failed": failed, "left": max(0, left)}


def verify_all(history) -> dict:
    """Read every compressed row back: a hand must still hash to its digest, an evaluation must parse. Stored with the time."""
    conn = history.connect(create=False)
    if conn is None:
        return {"hands": 0, "ok": 0, "bad": []}
    bad, ok, total = [], 0, 0
    try:
        for row in conn.execute("SELECT id, record_json, record_z, meta_json, record_digest FROM hands"):
            total += 1
            try:
                record = json.loads(played.record_text(row))
                good = played.digest_of(record, json.loads(row["meta_json"])) == row["record_digest"]
            except (ValueError, TypeError, OSError):
                good = False
            if good:
                ok += 1
            elif row["record_z"] is not None:               # an unconverted row that never matched stays where it is, and is counted below
                bad.append(row["id"])
        for row in conn.execute("SELECT hand_id, result_json, result_z FROM evaluations"):
            try:
                json.loads(played.result_text(row))
            except (ValueError, TypeError, OSError):
                bad.append(row["hand_id"])
        out = {"hands": total, "ok": ok, "bad": bad, "at": history._stamp()}
        with history.lock:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('compress_verified', ?)", (json.dumps(out),))
    finally:
        conn.close()
    return out


class Compressor:
    """The background conversion of older rows. `start()` returns at once; `state()` says how it is going."""

    def __init__(self, history):
        self.history = history
        self.thread = None
        self.lock = threading.Lock()
        self.error = None

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self):
        with self.lock:
            if self.running():
                return False
            self.error = None
            self.thread = threading.Thread(target=self._run, daemon=True)
            self.thread.start()
            return True

    def _run(self):
        try:
            changed = 0
            while True:
                step = compress_step(self.history)
                changed += step["converted"]
                if step["left"] == 0 or (step["converted"] == 0 and step["failed"] == 0):
                    break
            if changed:
                verify_all(self.history)
                conn = self.history.connect(create=False)
                try:
                    conn.execute("VACUUM")                    # the freed pages only leave the file when it is rewritten
                except Exception:
                    pass
                finally:
                    conn.close()
        except Exception as exc:                              # never take the server down
            self.error = str(exc) or type(exc).__name__

    def wait(self, timeout=120):
        if self.thread is not None:
            self.thread.join(timeout)

    def state(self):
        return {**progress(self.history), "running": self.running(), "error": self.error}


# ---------- measuring ----------
def _tree(path: Path):
    """(files, bytes) of everything under a folder (a missing folder is empty). Symlinks are not followed."""
    files = size = 0
    if path.is_dir() and not path.is_symlink():
        for folder, _, names in os.walk(path):
            for name in names:
                try:
                    size += (Path(folder) / name).lstat().st_size
                    files += 1
                except OSError:
                    pass
    return files, size


def solver_states(history, root):
    """The state files of finished solves that could be deleted: [{"id","path","bytes"}]. A folder shared with a solve that is not
    finished is left alone (that one may still resume from it)."""
    conn = history.connect(create=False)
    if conn is None:
        return []
    out, base = [], Path(root) / "solves"
    try:
        rows = conn.execute("SELECT id, path, status FROM solves").fetchall()
    finally:
        conn.close()
    unfinished = {r["path"] for r in rows if r["status"] != "done"}
    seen = set()
    for r in rows:
        if r["status"] != "done" or r["path"] in unfinished or r["path"] in seen:
            continue
        seen.add(r["path"])
        state = base / r["path"] / "state.gz"
        if state.is_file() and not state.is_symlink() and state.parent.parent == base:
            out.append({"id": r["id"], "path": r["path"], "bytes": state.stat().st_size})
    return out


def delete_solver_states(history, root, confirm=False, solves=None) -> dict:
    """Without `confirm`: what would be freed. With it: delete those state files (results stay; a solve cannot be resumed or have
    its tree browsed afterwards, and the same inputs solved for another hand start again)."""
    found = solver_states(history, root)
    out = {"count": len(found), "bytes": sum(f["bytes"] for f in found), "deleted": False}
    if confirm:
        freed = 0
        for f in found:
            try:
                (Path(root) / "solves" / f["path"] / "state.gz").unlink()
                freed += f["bytes"]
            except OSError:
                pass
        if solves is not None:
            solves.loaded = None
        out.update(deleted=True, freed=freed)
    return out


def report(history, root) -> dict:
    """Sizes by category with row counts and compression ratio. Raw bytes are what the same data would take as plain JSON text."""
    root = Path(root)
    cats = {}
    conn = history.connect(create=False)
    raw_hands = packed_hands = rows_hands = raw_eval = packed_eval = rows_eval = solve_rows = 0
    deal_rows = 0
    if conn is not None:
        try:
            for row in conn.execute("SELECT record_json, record_z FROM hands"):
                rows_hands += 1
                if row["record_z"] is not None:
                    text = played.unpack(row["record_z"])
                    packed_hands += len(row["record_z"])
                else:
                    text = row["record_json"]
                    packed_hands += len(text.encode("utf-8"))
                raw_hands += len(text.encode("utf-8"))
            for row in conn.execute("SELECT result_json, result_z FROM evaluations"):
                rows_eval += 1
                if row["result_z"] is not None:
                    text = played.unpack(row["result_z"])
                    packed_eval += len(row["result_z"])
                else:
                    text = row["result_json"]
                    packed_eval += len(text.encode("utf-8"))
                raw_eval += len(text.encode("utf-8"))
            solve_rows = _count(conn, "SELECT COUNT(*) FROM solves")
            deal_rows = _count(conn, "SELECT COUNT(*) FROM deal_log")
        finally:
            conn.close()
    db_files, db_bytes = 0, 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(history.path) + suffix)
        if p.is_file():
            db_files += 1
            db_bytes += p.stat().st_size
    solves_files, solves_bytes = _tree(root / "solves")
    states = solver_states(history, root)
    exports_files, exports_bytes = _tree(root / "exports")
    reports_files, reports_bytes = _tree(root / "reports")
    photo_files = photo_bytes = 0
    library_files, library_bytes = _tree(root / "hands")
    if (root / "hands").is_dir():
        for folder in (root / "hands").iterdir():
            for p in folder.glob("photo.*"):
                try:
                    photo_files += 1
                    photo_bytes += p.stat().st_size
                except OSError:
                    pass
    ratio = lambda raw, packed: round(raw / packed, 2) if packed else None
    cats["hands"] = {"rows": rows_hands, "bytes": packed_hands, "raw_bytes": raw_hands, "ratio": ratio(raw_hands, packed_hands),
                     "note": "the replayable records inside played.db"}
    cats["evaluations"] = {"rows": rows_eval, "bytes": packed_eval, "raw_bytes": raw_eval, "ratio": ratio(raw_eval, packed_eval),
                           "note": "stored Decision maths inside played.db"}
    cats["solves"] = {"rows": solve_rows, "files": solves_files, "bytes": solves_bytes, "ratio": None,
                      "note": "state.gz and gzip-compressed result files under solves/"}
    cats["exports"] = {"rows": len([p for p in (root / "exports").iterdir() if p.is_dir()]) if (root / "exports").is_dir() else 0,
                       "files": exports_files, "bytes": exports_bytes, "ratio": None, "note": "copies of the database and CSV files under exports/"}
    cats["photos"] = {"rows": photo_files, "files": photo_files, "bytes": photo_bytes, "ratio": None, "note": "hand photos in the Hand library"}
    cats["reports"] = {"rows": len([p for p in (root / "reports").iterdir() if p.is_dir()]) if (root / "reports").is_dir() else 0,
                       "files": reports_files, "bytes": reports_bytes, "ratio": None, "note": "saved table reports"}
    everything_files, everything_bytes = _tree(root)
    other = max(0, everything_bytes - db_bytes - solves_bytes - exports_bytes - reports_bytes - photo_bytes)
    cats["other"] = {"rows": None, "files": max(0, everything_files - db_files - solves_files - exports_files - reports_files - photo_files),
                     "bytes": other, "ratio": None, "note": "charts, concepts, the rest of the Hand library, experiments"}
    return {"folder": str(root.resolve()), "database": str(history.path.resolve()), "db_bytes": db_bytes, "total_bytes": everything_bytes,
            "categories": [{"key": k, "label": CATEGORY_LABELS[k], **v} for k, v in cats.items()],
            "dealt": deal_rows, "compression": progress(history),
            "solver_states": {"count": len(states), "bytes": sum(s["bytes"] for s in states)}}


# ---------- the audit: every hand dealt on this site is in the database ----------
def audit(history) -> dict:
    """Totals of stored hands by source and status, the number dealt on this site (the append-only deal log), and the check
    'every hand id in the deal log is in the database' (a hand the person deleted is listed as deleted, not as missing)."""
    conn = history.connect(create=False)
    empty = {"stored": 0, "dealt": 0, "by_source": [], "missing": [], "deleted": 0, "before_log": 0, "consistent": True,
             "statuses": {"complete": 0, "live": 0, "abandoned": 0}}
    if conn is None:
        return empty
    try:
        by = conn.execute("SELECT source, status, COUNT(*) AS n FROM hands GROUP BY source, status ORDER BY source, status").fetchall()
        sources = {}
        for r in by:
            sources.setdefault(r["source"], {"source": r["source"], "complete": 0, "live": 0, "abandoned": 0, "dealt": 0})[r["status"]] = r["n"]
        for r in conn.execute("SELECT source, COUNT(*) AS n FROM deal_log GROUP BY source"):
            sources.setdefault(r["source"], {"source": r["source"], "complete": 0, "live": 0, "abandoned": 0, "dealt": 0})["dealt"] = r["n"]
        missing = [r["id"] for r in conn.execute(
            "SELECT d.id FROM deal_log d WHERE NOT EXISTS (SELECT 1 FROM hands h WHERE h.id = d.id)"
            " AND NOT EXISTS (SELECT 1 FROM deal_log_removed x WHERE x.id = d.id) ORDER BY d.dealt_at, d.id")]
        out = {"stored": _count(conn, "SELECT COUNT(*) FROM hands"), "dealt": _count(conn, "SELECT COUNT(*) FROM deal_log"),
               "by_source": list(sources.values()), "missing": missing[:50], "missing_count": len(missing),
               "deleted": _count(conn, "SELECT COUNT(*) FROM deal_log d WHERE EXISTS (SELECT 1 FROM deal_log_removed x WHERE x.id = d.id)"),
               "before_log": _count(conn, "SELECT COUNT(*) FROM hands h WHERE h.source != 'import' AND NOT EXISTS"
                                          " (SELECT 1 FROM deal_log d WHERE d.id = h.id)"),
               "statuses": {s: _count(conn, "SELECT COUNT(*) FROM hands WHERE status = ?", (s,)) for s in ("complete", "live", "abandoned")}}
        out["consistent"] = not missing
    finally:
        conn.close()
    return out
