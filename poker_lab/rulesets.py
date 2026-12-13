"""Strict v1 ruleset parser; drafts may exist but cannot be executed."""
from dataclasses import dataclass
import hashlib
import json

from .button import validate_rules


@dataclass(frozen=True)
class Ruleset:
    schema_version: int
    ruleset_id: str
    revision: int
    name: str
    variant: str
    players: int
    button_policy: str
    unresolved: tuple[str, ...]
    rules: dict = None          # optional structured rules (Winner Takes the Button drafts); absent for the others
    clock: dict = None          # optional chess-clock rules (clock.draft_r1); absent for the others

    @classmethod
    def parse(cls, data: dict) -> "Ruleset":
        fields = set(cls.__dataclass_fields__)
        if type(data) is not dict or not fields - {"rules", "clock"} <= set(data) <= fields:
            raise ValueError("Ruleset must contain exactly the v1 schema fields")
        for key in ("schema_version", "revision", "players"):
            if type(data[key]) is not int:
                raise ValueError(f"{key} must be an integer")
        if data["schema_version"] != 1 or data["revision"] < 1:
            raise ValueError("Unsupported schema version or invalid revision")
        for key in ("ruleset_id", "name", "variant", "button_policy"):
            if type(data[key]) is not str or not data[key].strip():
                raise ValueError(f"{key} must be a nonempty string")
        if data["variant"] not in ("kuhn", "leduc", "nlh"):
            raise ValueError("Unsupported variant")
        if not 2 <= data["players"] <= 9:
            raise ValueError("Player count must be 2..9")
        if data["variant"] in ("kuhn", "leduc") and data["players"] != 2:
            raise ValueError("Small research games require two players")
        if data["button_policy"] not in ("alternating", "standard", "winner"):
            raise ValueError("Unsupported button policy")
        if ((data["variant"] in ("kuhn", "leduc"))
                != (data["button_policy"] == "alternating")):
            raise ValueError("Button policy conflicts with variant")
        if (type(data["unresolved"]) is not list
                or any(type(x) is not str or not x.strip() for x in data["unresolved"])
                or len(set(data["unresolved"])) != len(data["unresolved"])):
            raise ValueError("unresolved must contain unique nonempty questions")
        if "rules" in data:
            if data["button_policy"] != "winner":
                raise ValueError("Structured rules are only defined for the winner button policy")
            validate_rules(data["rules"])
        if "clock" in data:
            if data["variant"] != "nlh":
                raise ValueError("A clock is only defined for no-limit hold'em drafts")
            validate_clock(data["clock"])
        return cls(**{**data, "unresolved": tuple(data["unresolved"])})

    def to_dict(self) -> dict:
        out = {**self.__dict__, "unresolved": list(self.unresolved)}
        if out["rules"] is None:
            del out["rules"]
        if out["clock"] is None:
            del out["clock"]
        return out

    @property
    def digest(self) -> str:
        return hashlib.sha256(json.dumps(self.to_dict(), sort_keys=True,
                             separators=(",", ":")).encode()).hexdigest()

    def require_executable(self) -> None:
        if self.unresolved:
            raise ValueError("Explicit rule confirmation required: " + "; ".join(self.unresolved))
        if self.variant != "kuhn":
            raise ValueError("Only canonical Kuhn is executable in milestone 1")


def validate_clock(clock):
    """The chess-clock block of a draft: the rule in numbers, the decided rules and the not-yet-decided defaults, in words."""
    from .clock import ClockError, ClockRule
    if type(clock) is not dict or set(clock) != {"rule", "decided", "defaults_not_yet_decided"}:
        raise ValueError("clock must have exactly: rule, decided, defaults_not_yet_decided")
    try:
        if ClockRule.parse(clock["rule"]) is None:
            raise ValueError("clock.rule must switch a clock on")
    except ClockError as exc:
        raise ValueError(f"clock.rule: {exc}") from None
    for key in ("decided", "defaults_not_yet_decided"):
        items = clock[key]
        if type(items) is not list or not items or any(type(x) is not str or not x.strip() for x in items):
            raise ValueError(f"clock.{key} must be a nonempty list of sentences")


KUHN = Ruleset.parse({"schema_version": 1, "ruleset_id": "canonical-kuhn", "revision": 1,
                     "name": "Canonical Kuhn", "variant": "kuhn", "players": 2,
                     "button_policy": "alternating", "unresolved": []})
