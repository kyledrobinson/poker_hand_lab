"""File-backed experiment store.

Layout (one directory per experiment; PostgreSQL integration is planned):
  <root>/<experiment_id>/config.json      kind, parameters, seed, ruleset digest
  <root>/<experiment_id>/results.json
  <root>/<experiment_id>/policy.json
  <root>/<experiment_id>/events.jsonl     one hand-history event per line
  <root>/<experiment_id>/checkpoints/iter-<n>.json
Writes are atomic (temp file + replace) and JSON is canonical (sorted keys).
"""
import hashlib
import json
import os
from pathlib import Path
import re

_ID = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")


def canonical(data) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def config_digest(config: dict) -> str:
    return hashlib.sha256(canonical(config).encode()).hexdigest()


class ExperimentStore:
    def __init__(self, root):
        self.root = Path(root)

    def _dir(self, experiment_id: str) -> Path:
        if not _ID.match(experiment_id):
            raise ValueError("Invalid experiment id")
        return self.root / experiment_id

    def _write(self, path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(text, encoding="utf-8", newline="\n")
        os.replace(temp, path)

    def create(self, name: str, config: dict) -> str:
        """The id embeds the config digest; identical configs share one experiment."""
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "experiment"
        experiment_id = f"{slug}-{config_digest(config)[:12]}"
        self._write(self._dir(experiment_id) / "config.json", json.dumps(config, sort_keys=True, indent=2))
        return experiment_id

    def save_json(self, experiment_id: str, name: str, data) -> Path:
        if name not in ("results", "policy"):
            raise ValueError("Unknown document name")
        path = self._dir(experiment_id) / f"{name}.json"
        self._write(path, json.dumps(data, sort_keys=True, indent=2))
        return path

    def load_json(self, experiment_id: str, name: str):
        if name not in ("config", "results", "policy"):
            raise ValueError("Unknown document name")
        return json.loads((self._dir(experiment_id) / f"{name}.json").read_text(encoding="utf-8"))

    def save_events(self, experiment_id: str, events: list[dict]) -> Path:
        path = self._dir(experiment_id) / "events.jsonl"
        self._write(path, "".join(canonical(e) + "\n" for e in events))
        return path

    def load_events(self, experiment_id: str) -> list[dict]:
        return read_events(self._dir(experiment_id) / "events.jsonl")

    def save_checkpoint(self, experiment_id: str, iteration: int, data: dict) -> Path:
        path = self._dir(experiment_id) / "checkpoints" / f"iter-{iteration:08d}.json"
        self._write(path, canonical(data))
        return path

    def latest_checkpoint(self, experiment_id: str):
        files = sorted((self._dir(experiment_id) / "checkpoints").glob("iter-*.json"))
        return json.loads(files[-1].read_text(encoding="utf-8")) if files else None

    def list(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir() if (p / "config.json").is_file())


def read_events(path) -> list[dict]:
    with open(path, encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]
