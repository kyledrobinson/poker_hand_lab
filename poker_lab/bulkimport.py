"""Bulk import of hand-history files (docs/WINRATE_SPEC.md, Part A): many .txt files, or one .zip of them, posted to the server and read as one job with a progress line.

Uploads are untrusted input and are never named by what the sender calls them:

* every file of an upload batch is streamed to a file with a generated name in a private folder (`imports-tmp/<batch>/f0001.bin`); the name the sender gave is kept only as text to show,
  reduced to its last path part, and is never used as a path. A batch is private to the account (server mode gives each account its own folder and its own service).
* limits (module constants; the server-mode size is the plan's `bulk_import_mb`, 20 MB by default): 200 MB per upload in local mode, 500 files, 2,000 zip members, 50,000 hands.
* zip guards: only `.txt` members; a member that is itself a zip (by name or by its first bytes), an encrypted member, a directory, a link, a name with a drive, a leading slash or `..`,
  or a member that expands more than 200 times, is skipped with a counted reason; the total uncompressed size is capped at five times the upload limit, and the bytes actually read are
  counted, not the size a member claims.
* a file is read as a stream in segments cut where a hand begins, so a 200 MB file is never held in memory; bytes that are not UTF-8 are replaced, never an error.

A dry run ("Check a file first": `dry_run` on the same start call) reads, verifies and counts everything the same way and writes nothing to the database: the summary says what would be imported,
which hands are already stored (or repeated inside the upload) and why the rest would be skipped.

The first 200 skipped hands are kept as text, exactly as uploaded, with the reason above each, for the "What was skipped" download (`skipped_text`). The text stays in the memory of the job of the
account that uploaded it, and is returned only to that account by `import/skipped`; it is never written to disk or to the database.

A hand the reader cannot use is skipped with a counted reason; a file never stops the job. The job's result lists files, hands found, imported, duplicates, skipped with the five most common
reasons (each with a count and one example file and line number).
"""
import hashlib
import io
import json
import re
import secrets
import shutil
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from . import handhistory as hh
from . import played as played_module

MB = 1024 * 1024
LOCAL_MAX_BYTES = 200 * MB
SERVER_MAX_BYTES = 20 * MB                       # the default plan limit `bulk_import_mb` (quota.py)
MAX_FILES = 500
MAX_MEMBERS = 2000
MAX_HANDS = 50_000
UNCOMPRESSED_FACTOR = 5                          # total uncompressed bytes of a zip may be this many times the upload limit
MAX_RATIO = 200                                  # one member may not expand more than this many times
SEGMENT = 8 * MB                                 # a stream is cut into segments of about this size, at the start of a hand
SEGMENT_HARD = 64 * MB                           # a hand-free stretch longer than this ends the file
CHUNK = 100                                      # hands per database transaction
SKIPPED_HANDS = 200                              # skipped hands kept as text for the download
SKIPPED_HAND_LINES = 300                         # lines of one skipped hand kept (a hand is never this long; an unrecognised stretch of text can be)
SKIPPED_TEXT_NOTE = ("This file holds the hands that were skipped, as they were uploaded (the opponent ids are the ones the site wrote). Nothing here was changed except that "
                     "line endings are written as new lines.")
KEEP_BATCHES = 4
STALE_SECONDS = 6 * 3600
BATCH = re.compile(r"[0-9a-f]{12}")
HAND_START = re.compile(r"^(?:Poker Hand #[A-Za-z]{1,4}\d+\s*:|[^\s#][^#\n]*\bHand #\d+:)")
FILE_WORDS = "A hand-history file ends in .txt; a zip holds .txt files."


class UploadError(ValueError):
    pass


def display_name(name):
    """The last part of a name the sender gave, with control characters and quotes removed: text to show, never a path."""
    name = re.sub(r"[\x00-\x1f\x7f\"<>]", "", str(name).replace("\\", "/").rsplit("/", 1)[-1]).strip()
    return name[:120] or "file"


class Batch:
    def __init__(self, folder):
        self.id = folder.name
        self.folder = folder
        self.files = []                          # {"name", "path", "bytes", "digest", "zip"}
        self.bytes = 0
        self.created = time.time()


class Uploads:
    """Upload batches of one account: files streamed to a private folder, counted against the limits, handed to the job that reads them."""

    def __init__(self, root):
        self.root = Path(root) / "imports-tmp"
        self.batches = {}
        self.lock = threading.Lock()
        self.sweep(0)

    def sweep(self, older=STALE_SECONDS):
        """Remove folders of batches nobody is using any more (after a restart, or a batch that was never started)."""
        if not self.root.is_dir():
            return
        now = time.time()
        with self.lock:
            for entry in self.root.iterdir():
                if entry.is_dir() and BATCH.fullmatch(entry.name) and entry.name not in self.batches:
                    try:
                        if now - entry.stat().st_mtime >= older:
                            shutil.rmtree(entry, ignore_errors=True)
                    except OSError:
                        pass
            for key in [k for k, b in self.batches.items() if now - b.created > STALE_SECONDS]:
                shutil.rmtree(self.batches.pop(key).folder, ignore_errors=True)

    def accept(self, batch_id, name, size, read, cap=LOCAL_MAX_BYTES):
        """Store one file of an upload. `read(n)` gives up to n bytes of the body, `size` is its declared length. Returns the batch's state."""
        shown = display_name(name)
        low = shown.lower()
        if not low.endswith((".txt", ".zip")):
            raise UploadError(f"{shown}: only .txt files, or one .zip of them, can be imported. {FILE_WORDS}")
        if type(size) is not int or size <= 0:
            raise UploadError("The file is empty")
        with self.lock:
            if batch_id in (None, ""):
                while len(self.batches) >= KEEP_BATCHES:
                    shutil.rmtree(self.batches.pop(next(iter(self.batches))).folder, ignore_errors=True)
                self.root.mkdir(parents=True, exist_ok=True)
                folder = self.root / secrets.token_hex(6)
                folder.mkdir()
                batch = Batch(folder)
                self.batches[batch.id] = batch
            else:
                batch = self.batches.get(batch_id if type(batch_id) is str and BATCH.fullmatch(batch_id) else "")
                if batch is None:
                    raise UploadError("That upload is no longer there. Choose the files again.")
            is_zip = low.endswith(".zip")
            if batch.files and (is_zip or batch.files[0]["zip"]):
                raise UploadError("Choose either one .zip or several .txt files, not both.")
            if len(batch.files) >= MAX_FILES:
                raise UploadError(f"At most {MAX_FILES} files can be imported at once.")
            if batch.bytes + size > cap:
                raise UploadError(f"That is more than {cap // MB} MB in one upload. Import fewer files at a time.")
            path = batch.folder / f"f{len(batch.files) + 1:04d}.bin"
            entry = {"name": shown, "path": path, "bytes": 0, "digest": "", "zip": is_zip}
            batch.files.append(entry)
            batch.bytes += size                  # reserved while the body arrives
        digest, left = hashlib.sha256(), size
        try:
            with open(path, "wb") as out:
                while left > 0:
                    chunk = read(min(65536, left))
                    if not chunk:
                        raise UploadError("The upload ended early")
                    out.write(chunk)
                    digest.update(chunk)
                    left -= len(chunk)
        except BaseException:
            with self.lock:
                batch.files.remove(entry)
                batch.bytes -= size
            path.unlink(missing_ok=True)
            raise
        entry["bytes"], entry["digest"] = size, digest.hexdigest()
        return self.state(batch)

    @staticmethod
    def state(batch):
        return {"batch": batch.id, "files": [{"name": f["name"], "bytes": f["bytes"]} for f in batch.files], "bytes": batch.bytes, "zip": bool(batch.files and batch.files[0]["zip"])}

    def forget(self, batch_id):
        with self.lock:
            batch = self.batches.pop(batch_id, None)
        if batch is not None:
            shutil.rmtree(batch.folder, ignore_errors=True)
        return {"forgotten": batch is not None}

    def take(self, batch_id):
        """The batch for a job (it leaves the list; the job removes its folder when it ends)."""
        with self.lock:
            batch = self.batches.pop(batch_id if type(batch_id) is str else "", None)
        if batch is None or not batch.files:
            raise UploadError("That upload is no longer there. Choose the files again.")
        return batch


# ---------- reading ----------
def segments(stream, limit=SEGMENT, hard=SEGMENT_HARD):
    """(first line number, text, bytes read) for each segment of a binary stream, cut where a hand begins; bytes that are not UTF-8 are replaced. Never raises for bad content."""
    text = io.TextIOWrapper(stream, encoding="utf-8", errors="replace", newline=None)
    try:
        lines, size, number, first, cut = [], 0, 0, 1, None
        for raw in text:
            number += 1
            if number == 1:
                raw = raw.lstrip("﻿")
            n = len(raw.encode("utf-8", "replace"))
            if size >= limit and HAND_START.match(raw):
                yield first, "".join(lines), size
                lines, size, first = [], 0, number
            elif size >= hard:
                yield first, "".join(lines), size
                raise UploadError(f"no hand begins within {hard // MB} MB of text, so the rest of this file was not read")
            lines.append(raw)
            size += n
        if lines:
            yield first, "".join(lines), size
    finally:
        text.close()


def reason_key(reason, names):
    """The reason without the numbers and the players' names in it, so the same reason counts as one."""
    for name in sorted(names or (), key=len, reverse=True):
        if name:
            reason = reason.replace(name, "a player")
    reason = re.sub(r"[$€£]?\d[\d.,]*", "N", reason)
    return reason.strip()[:160]


class Tally:
    """The counts of one import job, and the five most common reasons with one example each."""

    def __init__(self):
        self.files, self.found, self.imported, self.duplicates, self.skipped = [], 0, 0, 0, 0
        self.would_import = 0                    # a dry run: hands that a real import would store
        self.formats = {}                        # hand-format tags seen in the hands read (rush, aof, ...), counted
        self.reasons = {}
        self.flags = {"unbalanced": 0, "partial": 0, "ran_twice": 0}
        self.notes = []
        self.tourney_ids = set()                 # tournament numbers of the hands imported by this job (the tournament log's proposals)
        self.summaries = {"read": 0, "partial": 0, "skipped": 0}

    def skip(self, reason, file, line, names=None):
        self.skipped += 1
        key = reason_key(reason, names)
        slot = self.reasons.setdefault(key, {"reason": key, "count": 0, "example": {"file": file, "line": line}})
        slot["count"] += 1

    def result(self, extra=None):
        top = sorted(self.reasons.values(), key=lambda r: (-r["count"], r["reason"]))[:5]
        return {"files": len(self.files), "hands_found": self.found, "imported": self.imported, "would_import": self.would_import, "duplicates": self.duplicates,
                "skipped": self.skipped, "top_reasons": top, "formats": dict(sorted(self.formats.items())),
                "reasons_total": len(self.reasons), "flagged": dict(self.flags), "file_list": self.files[:MAX_FILES], "notes": self.notes[:20],
                "tournaments": {"in_new_hands": len(self.tourney_ids), "summary_files": dict(self.summaries)}, **(extra or {})}


class BulkImport:
    """The job: read every file of a batch, hand by hand, and store what verifies. Runs in the thread of an ImportService job."""

    def __init__(self, history, batch, options, cap, job=None, dry=False):
        self.history, self.batch, self.cap, self.job = history, batch, cap, job
        self.dry = bool(dry)                                            # read and count only: nothing is written to the database
        self.skipped_hands = []                                         # [{"file", "line_from", "line_to", "label", "reason", "text"}], the first SKIPPED_HANDS
        self.seen = set()                                               # a dry run: the digests and site hand ids of the hands it has counted already (a repeat is a duplicate)
        self._segment = None
        self.options = hh.validate_options(options)
        self.tally = Tally()
        self.done_bytes = 0
        self.total_bytes = max(1, batch.bytes)
        self.now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.stopped = False

    def phase(self, text):
        if self.job is not None:
            self.job["phase"] = text
            self.job["done"], self.job["total"] = min(self.done_bytes, self.total_bytes), self.total_bytes

    def run(self):
        history = self.history
        if not self.dry:
            history.connect().close()                                   # the database and its tables exist
        try:
            for entry in self.batch.files:
                if self.stopped:
                    break
                if entry["zip"]:
                    self.read_zip(entry)
                else:
                    with open(entry["path"], "rb") as stream:
                        self.read_stream(entry["name"], stream, entry["digest"], entry["bytes"])
                    self.done_bytes += entry["bytes"]
        finally:
            shutil.rmtree(self.batch.folder, ignore_errors=True)
            if self.job is not None:
                self.job["skipped_text"] = self.skipped_text() if self.skipped_hands else ""
        self.phase(f"Checked: {self.tally.would_import:,} would be imported" if self.dry else f"Done: {self.tally.imported:,} imported")
        kept = len(self.skipped_hands)
        return self.tally.result({"limits": self.limits_note(), "dry_run": self.dry, "skipped_download": {"hands_kept": kept, "hands_skipped": self.tally.skipped, "limit": SKIPPED_HANDS}})

    def skipped_text(self):
        """The text of the "What was skipped" download: each kept skipped hand with its reason above it."""
        mode = "A check of the files (nothing was imported)" if self.dry else "An import"
        total = self.tally.skipped
        kept = self.skipped_hands
        out = [f"What was skipped. {mode}: {self.tally.found:,} hands found, {total:,} skipped.",
               f"The first {len(kept):,} skipped hand{'' if len(kept) == 1 else 's'} {'is' if len(kept) == 1 else 'are'} below" + (f" (of {total:,}; hands the reader could not even find the start of are not included)." if total > len(kept) else "."),
               SKIPPED_TEXT_NOTE, ""]
        for k, hand in enumerate(kept, 1):
            where = f"lines {hand['line_from']} to {hand['line_to']}" if hand["line_from"] else "no line number"
            out += [f"==== {k} of {len(kept)} ====", f"Reason: {hand['reason']}", f"File: {hand['file']}, {where}" + (f", hand {hand['label']}" if hand["label"] else ""), "----", hand["text"], ""]
        return "\n".join(out) + "\n"

    def keep_skipped(self, label, offset, line_from, line_to, hand_label, reason):
        """Keep the text of a skipped hand (the lines of the segment being read) for the download, while there is room."""
        if len(self.skipped_hands) >= SKIPPED_HANDS or self._segment is None:
            return
        lines = self._segment["lines"]
        if lines is None:
            lines = self._segment["lines"] = self._segment["text"].split("\n")
        body = lines[max(0, line_from - 1):max(0, line_to)]
        if len(body) > SKIPPED_HAND_LINES:
            body = body[:SKIPPED_HAND_LINES] + [f"[{len(body) - SKIPPED_HAND_LINES:,} more lines are not shown here]"]
        text = "\n".join(x.rstrip("\r") for x in body).strip("\n")
        self.skipped_hands.append({"file": label, "line_from": line_from + offset - 1, "line_to": line_to + offset - 1, "label": hand_label, "reason": reason, "text": text})

    @staticmethod
    def limits_note():
        return {"max_files": MAX_FILES, "max_members": MAX_MEMBERS, "max_hands": MAX_HANDS}

    # -- a zip
    def read_zip(self, entry):
        tally = self.tally
        try:
            zf = zipfile.ZipFile(entry["path"])
        except (zipfile.BadZipFile, OSError):
            tally.skip("the zip file could not be opened (it is damaged or not a zip)", entry["name"], None)
            return
        with zf:
            infos = zf.infolist()
            if len(infos) > MAX_MEMBERS:
                tally.notes.append(f"{entry['name']} holds {len(infos):,} members; only the first {MAX_MEMBERS:,} were considered.")
                infos = infos[:MAX_MEMBERS]
            allowance = self.cap * UNCOMPRESSED_FACTOR
            used = 0
            for info in infos:
                if self.stopped:
                    return
                name = display_name(info.filename)
                bad = self.member_problem(info, allowance - used)
                if bad:
                    if not info.is_dir():
                        tally.skip(bad, f"{entry['name']}: {name}", None)
                    continue
                try:
                    with zf.open(info) as raw:
                        head = raw.read(4)
                    if head[:2] == b"PK":
                        tally.skip("a zip inside a zip is not opened", f"{entry['name']}: {name}", None)
                        continue
                    with zf.open(info) as raw:
                        counting = _Capped(raw, min(info.file_size + 1, allowance - used + 1))
                        self.read_stream(f"{entry['name']}: {name}", io.BufferedReader(counting), None, info.file_size)
                        used += counting.read_bytes
                        if counting.exceeded:
                            tally.skip("the member expanded past what its header said, so the rest was not read (zip-bomb guard)", f"{entry['name']}: {name}", None)
                            allowance = 0
                except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError) as exc:
                    tally.skip(f"the member could not be read ({type(exc).__name__}): a damaged or encrypted zip entry", f"{entry['name']}: {name}", None)
                self.done_bytes += info.compress_size

    @staticmethod
    def member_problem(info, room):
        name = info.filename.replace("\\", "/")
        if info.is_dir():
            return "a folder"
        if info.flag_bits & 0x1:
            return "an encrypted zip member is not opened"
        if (info.external_attr >> 28) in (0xA,) or ((info.external_attr >> 16) & 0o170000) == 0o120000:
            return "a link inside a zip is not opened"
        if not name.lower().endswith(".txt"):
            return "a zip member that is not a .txt file is not read"
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or ".." in name.split("/"):
            return "a zip member with an absolute or parent-folder name is not read"
        if info.file_size > room:
            return "the zip's total uncompressed size is over the limit (zip-bomb guard)"
        if info.compress_size and info.file_size / info.compress_size > MAX_RATIO:
            return f"a member that expands more than {MAX_RATIO} times is not read (zip-bomb guard)"
        return None

    # -- a stream of text
    def read_stream(self, label, stream, digest, size):
        tally = self.tally
        report = {"name": label, "format": None, "found": 0, "imported": 0, "duplicates": 0, "skipped": 0}
        tally.files.append(report)
        digest = digest or hashlib.sha256(label.encode("utf-8")).hexdigest()
        state = {"import_id": None, "groups": {}, "added": [], "failures": [], "duplicate_hands": []}
        try:
            for first, text, nbytes in segments(stream):
                self.segment(label, first, text, report, state, digest)
                if tally.found >= MAX_HANDS or self.stopped:
                    break
        except UploadError as exc:
            tally.skip(str(exc), label, None)
        finally:
            self.finish_file(label, report, state, digest)

    def summary_segment(self, label, first, text, report):
        """A tournament summary text (not a hand history): kept for the tournament log's proposals. A block it cannot use is skipped with a counted reason."""
        from . import tourneyimport
        tally = self.tally
        found, reasons = tourneyimport.read_summaries(text, label)
        report["format"] = "summary"
        for reason in reasons:
            tally.skip(reason, label, first)
            tally.summaries["skipped"] += 1
            report["skipped"] += 1
        if found and not self.dry:
            with self.history.lock:
                conn = self.history.connect()
                try:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        for one in found:
                            tourneyimport.store_summary(conn, one, label.rsplit(": ", 1)[-1], self.now)
                        conn.execute("COMMIT")
                    except BaseException:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
                finally:
                    conn.close()
        for one in found:
            tally.summaries["read"] += 1
            tally.summaries["partial"] += bool(one["missing"] and any(k in one["missing"] for k in ("place", "prize", "entrants")))
            report["found"] += 1
            report["imported"] += 1

    def segment(self, label, first, text, report, state, digest):
        tally = self.tally
        from . import tourneyimport
        self._segment = {"text": text, "lines": None, "first": first}
        if tourneyimport.looks_like_summary(text):
            self.summary_segment(label, first, text, report)
            return
        fmt, items, notes = hh.read_text(label.rsplit(": ", 1)[-1], text)
        if fmt is None:
            if text.strip():
                tally.skip("no hand histories were recognised in this text", label, first)
                report["skipped"] += 1
                self.keep_skipped(label, first, 1, min(len(text.split("\n")), 40), "", "no hand histories were recognised in this text (the start of it is shown)")
            return
        report["format"] = fmt
        batch = []
        for kind, item in items:
            if tally.found >= MAX_HANDS:
                tally.notes.append(f"The {MAX_HANDS:,} hands limit was reached; the rest of {label} and any later files were not read.")
                self.stopped = True
                break
            tally.found += 1
            report["found"] += 1
            if kind == "fail":
                self.fail(label, report, state, item, first)
                continue
            entry = self.verified(label, report, state, item, first)
            if entry is None:
                continue
            batch.append(entry)
            if len(batch) >= CHUNK:
                self.store(label, report, state, batch, digest)
                batch = []
            if tally.found % 25 == 0:
                self.phase(self.progress_text(label))
        if batch:
            self.store(label, report, state, batch, digest)
        self.phase(self.progress_text(label))

    def progress_text(self, label):
        t = self.tally
        return f"Checking {label}: {t.found:,} hands found, {t.would_import:,} would be imported" if self.dry else f"Reading {label}: {t.found:,} hands found, {t.imported:,} imported"

    def fail(self, label, report, state, item, offset):
        line = (item["line"] or item["line_from"]) + offset - 1
        report["skipped"] += 1
        self.tally.skip(item["reason"], label, line, item.get("names"))
        self.keep_skipped(label, offset, item["line_from"], item["line_to"], item.get("label") or "", item["reason"] + (f" (line {line})" if line else ""))
        if len(state["failures"]) < hh.MAX_REPORTED:
            state["failures"].append({"file": label, "line_from": item["line_from"] + offset - 1, "line_to": item["line_to"] + offset - 1, "line": line, "hand": item["label"],
                                      "reason": item["reason"]})

    def verified(self, label, report, state, parsed, offset):
        """The hand, replayed and prepared for storing; None (counted as skipped, with a reason) when it cannot be."""
        try:
            if parsed["format"] == "gg":
                from . import ggimport
                outcome = ggimport.verify(parsed)
            else:
                outcome = hh.verify(parsed)
            ready = hh.prepare({"parsed": parsed, "outcome": outcome}, self.options, label, self.now)
            if ready is None or ready is False:
                raise hh.Fail("the text does not say which player you are, so the hand cannot be counted as yours", parsed["line_from"])
        except hh.Fail as fail:
            self.fail(label, report, state, {"line": fail.line, "line_from": parsed["line_from"], "line_to": parsed["line_to"], "reason": fail.reason, "label": parsed["label"],
                                             "names": fail.names}, offset)
            return None
        except Exception as exc:                                          # a bug in reading one hand must not stop the file
            self.fail(label, report, state, {"line": None, "line_from": parsed["line_from"], "line_to": parsed["line_to"], "reason": f"the hand could not be read ({type(exc).__name__})",
                                             "label": parsed["label"]}, offset)
            return None
        ready["line_from"] += offset - 1
        ready["line_to"] += offset - 1
        ready["_table"] = parsed["table"]
        return ready

    def count_flags(self, ready):
        flags = ready["meta"].get("import_tags") or {}
        if flags.get("tournament_id"):
            self.tally.tourney_ids.add((flags.get("site"), flags["tournament_id"]))
        for flag in ("unbalanced", "partial", "ran_twice"):
            self.tally.flags[flag] += bool(flags.get(flag))
        for tag in flags.get("formats") or []:
            if tag in ("rush", "aof", "satellite"):
                self.tally.formats[tag] = self.tally.formats.get(tag, 0) + 1
        if (flags.get("chip_scale") or 1) > 1:
            self.tally.formats["fractional chips"] = self.tally.formats.get("fractional chips", 0) + 1

    def check(self, label, report, state, readies):
        """A dry run: the hands that verified are looked up (read only) and counted as new or duplicate, as a real import would. Nothing is written."""
        tally = self.tally
        conn = self.history.connect(create=False)
        try:
            for ready in readies:
                site = ready.get("site_hand")
                keys = [("digest", ready["digest"])] + ([("site", site)] if site and site[1] else [])
                if any(k in self.seen for k in keys) or (conn is not None and hh.already_imported(conn, ready)):
                    tally.duplicates += 1
                    report["duplicates"] += 1
                    continue
                self.seen.update(keys)
                tally.would_import += 1
                report["would_import"] = report.get("would_import", 0) + 1
                self.count_flags(ready)
        finally:
            if conn is not None:
                conn.close()

    def store(self, label, report, state, readies, digest):
        history, tally = self.history, self.tally
        if self.dry:
            return self.check(label, report, state, readies)
        if state["import_id"] is None:
            state["import_id"] = secrets.token_hex(6)
            with history.lock:
                conn = history.connect()
                try:
                    conn.execute("INSERT INTO imports (id, imported_at, filename, format, text_digest, hands_ok, hands_failed, hands_duplicate, options_json, report_json, kept_text)"
                                 " VALUES (?,?,?,?,?,0,0,0,?,'{}',NULL)", (state["import_id"], self.now, label[:200], report["format"] or "", digest, played_module.canonical(self.options)))
                finally:
                    conn.close()
        with history.lock:
            conn = history.connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for ready in readies:
                        if hh.already_imported(conn, ready):
                            state["duplicate_hands"].append({"line_from": ready["line_from"], "line_to": ready["line_to"], "hand": ready["label"]})
                            tally.duplicates += 1
                            report["duplicates"] += 1
                            continue
                        key = (ready["_table"], ready["hero"])
                        sid = state["groups"].get(key)
                        if sid is None:
                            known = ready["meta"]["time"] if ready["meta"]["time_known"] else self.now
                            sid = hh._session_id(known, digest, key[0], key[1])
                            state["groups"][key] = sid
                        if not conn.execute("SELECT 1 FROM sessions WHERE id = ?", (sid,)).fetchone():
                            first_time = ready["meta"]["time"]
                            conn.execute("INSERT INTO sessions (id, started, ended, name, hero, notes) VALUES (?,?,?,?,?, '')",
                                         (sid, first_time, first_time, (f"Imported: {label}" + (f" · table {key[0]}" if key[0] else ""))[:200], ready["hero"]))
                        new_id = hh._insert(conn, sid, ready)
                        conn.execute("INSERT INTO import_hands (import_id, hand_id, line_from, line_to) VALUES (?,?,?,?)", (state["import_id"], new_id, ready["line_from"], ready["line_to"]))
                        state["added"].append(new_id)
                        tally.imported += 1
                        report["imported"] += 1
                        self.count_flags(ready)
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    def finish_file(self, label, report, state, digest):
        history = self.history
        report["skipped"] = len(state["failures"]) if report["skipped"] < len(state["failures"]) else report["skipped"]
        if state["import_id"] is None:
            return
        body = {"file": label, "format": report["format"], "format_name": hh.FORMATS.get(report["format"], "not recognised"), "imported_at": self.now,
                "hands_found": report["found"], "added": len(state["added"]), "duplicates": len(state["duplicate_hands"]), "failed": len(state["failures"]),
                "failures": state["failures"][:hh.MAX_REPORTED], "duplicate_hands": state["duplicate_hands"][:hh.MAX_REPORTED], "notes": [],
                "options": {"anonymise": False, "keep_text": False, "hero_chosen": None}, "session_rule": hh.SESSION_RULE, "sessions": len(state["groups"]), "bulk": True}
        with history.lock:
            conn = history.connect()
            try:
                if not state["added"] and not state["failures"]:
                    conn.execute("DELETE FROM imports WHERE id = ?", (state["import_id"],))
                else:
                    body["id"] = state["import_id"]
                    conn.execute("UPDATE imports SET hands_ok = ?, hands_failed = ?, hands_duplicate = ?, report_json = ? WHERE id = ?",
                                 (len(state["added"]), len(state["failures"]), len(state["duplicate_hands"]), played_module.canonical(body), state["import_id"]))
            finally:
                conn.close()


class _Capped(io.RawIOBase):
    """A binary stream that stops after `limit` bytes and says whether it was cut: the bytes really inflated are counted, whatever the zip header claims."""

    def __init__(self, raw, limit):
        super().__init__()
        self.raw, self.limit, self.read_bytes, self.exceeded = raw, limit, 0, False

    def readable(self):
        return True

    def readinto(self, b):
        room = self.limit - self.read_bytes
        if room <= 0:
            self.exceeded = True
            return 0
        data = self.raw.read(min(len(b), room))
        self.read_bytes += len(data)
        if self.read_bytes >= self.limit:
            self.exceeded = True
        b[:len(data)] = data
        return len(data)
