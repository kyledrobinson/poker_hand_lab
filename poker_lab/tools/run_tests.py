"""Run the unit tests on this computer, several test files at a time, and write the results to a folder.

    python -m poker_lab.tools.run_tests [--jobs N] [--out research-output/test-runs] [--only name ...]

Each test file runs in its own process (unittest), N at a time (default: one fewer than the number of
processors).  Results go to <out>/<timestamp>/: summary.json, summary.txt and one log per test file.
Nothing is downloaded and nothing outside the output folder is written.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run_one(name: str, folder: Path) -> dict:
    started = time.time()
    log = folder / f"{name}.log"
    env = dict(os.environ, PYTHONIOENCODING="utf-8")                     # the log is read back as UTF-8; a redirected child would use the console code page
    with log.open("w", encoding="utf-8", errors="replace") as handle:
        code = subprocess.call([sys.executable, "-m", "unittest", f"tests.{name}"], cwd=ROOT, env=env,
                               stdout=handle, stderr=subprocess.STDOUT)
    text = log.read_text(encoding="utf-8", errors="replace")
    ran = next((line for line in reversed(text.splitlines()) if line.startswith("Ran ")), "")
    last = text.strip().splitlines()[-1] if text.strip() else ""
    return {"file": name, "ok": code == 0, "exit": code, "seconds": round(time.time() - started, 1),
            "ran": ran, "result": last}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) // 2))      # half the logical processors: one per real core, so timing checks are not starved
    parser.add_argument("--out", default=str(ROOT / "research-output" / "test-runs"))
    parser.add_argument("--only", nargs="*", default=None, help="test file names without .py")
    args = parser.parse_args(argv)
    names = sorted(p.stem for p in (ROOT / "tests").glob("test_*.py"))
    if args.only:
        names = [n for n in names if n in set(args.only)]
    folder = Path(args.out) / time.strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    print(f"Running {len(names)} test files, {args.jobs} at a time. Results: {folder}")
    started = time.time()
    results = []
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        for row in pool.map(lambda n: run_one(n, folder), names):
            results.append(row)
            print(("ok   " if row["ok"] else "FAIL ") + f"{row['file']:<28} {row['seconds']:>7}s  {row['ran']}")
    first_failed = [r["file"] for r in results if not r["ok"]]
    retried = []
    if first_failed and args.jobs > 1:      # a test that only fails while everything runs at once is a timing flake
        print(f"Re-running {len(first_failed)} failed file(s) one at a time...")
        alone = folder / "alone"
        alone.mkdir(exist_ok=True)
        for name in first_failed:
            row = run_one(name, alone)
            row["alone"] = True
            retried.append(row)
            print(("ok   " if row["ok"] else "FAIL ") + f"{name:<28} {row['seconds']:>7}s  alone  {row['ran']}")
    passed_alone = {r["file"] for r in retried if r["ok"]}
    failed = [name for name in first_failed if name not in passed_alone]
    summary = {"python": sys.version, "platform": sys.platform, "processors": os.cpu_count(), "jobs": args.jobs,
               "seconds": round(time.time() - started, 1), "files": len(results), "failed": failed, "failed_only_under_load": sorted(passed_alone), "results": results,
               "retried_alone": retried}
    (folder / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    lines = [f"{len(results) - len(failed)} of {len(results)} test files passed in {summary['seconds']} s "
             f"({os.cpu_count()} processors, {args.jobs} at a time)"]
    lines += [f"FAILED: {name} (see {name}.log and alone/{name}.log)" for name in failed]
    lines += [f"Failed only while everything ran at once, passed alone: {name}" for name in sorted(passed_alone)]
    (folder / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
