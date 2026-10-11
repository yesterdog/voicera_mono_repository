"""Strict, versionable scenario files. Unknown keys are errors, not ignored."""
import copy
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

import yaml

from .assertions import SPEC
from .behaviors import BargeInPolicy, ReAskPolicy

LANGS = ("hi", "mr")
TOP_KEYS = {"name", "agent_id", "language", "seed", "goal", "persona", "temperature",
            "max_duration_s", "turns", "behaviors", "thresholds", "tags"}
REQUIRED = ("name", "agent_id", "language", "seed", "goal")


class ScenarioError(ValueError):
    pass


def _num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


@dataclass
class Scenario:
    name: str
    agent_id: str
    language: str
    seed: int
    goal: str
    persona: str = "cooperative"
    temperature: float = 0.0
    max_duration_s: float = 120
    turns: List[Dict[str, Any]] = field(default_factory=list)
    behaviors: Dict[str, Any] = field(default_factory=dict)
    thresholds: Dict[str, Any] = field(default_factory=dict)
    tags: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return copy.deepcopy(self.__dict__)

    def config_hash(self) -> str:
        blob = json.dumps(self.to_dict(), sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _only(d, allowed, where):
    extra = set(d) - set(allowed)
    if extra:
        raise ScenarioError(f"{where}: unknown key(s) {sorted(extra)}")


def _validate_behaviors(b, seed):
    if not isinstance(b, dict):
        raise ScenarioError("behaviors must be a mapping")
    _only(b, {"barge_in", "re_ask", "follow_up"}, "behaviors")
    try:
        if "barge_in" in b:
            c = b["barge_in"]
            _only(c, {"trigger", "content", "max_per_call"}, "behaviors.barge_in")
            if "trigger" not in c:
                raise ScenarioError("behaviors.barge_in: trigger is required")
            BargeInPolicy(c["trigger"], c.get("max_per_call", 1), seed, c.get("content", "full"))
        if "re_ask" in b:
            c = b["re_ask"]
            _only(c, {"max_retries", "phrasings"}, "behaviors.re_ask")
            if not isinstance(c.get("phrasings"), list):
                raise ScenarioError("behaviors.re_ask: phrasings must be a list")
            ReAskPolicy(c.get("max_retries"), c["phrasings"])
        if "follow_up" in b:
            c = b["follow_up"]
            _only(c, {"questions"}, "behaviors.follow_up")
            q = c.get("questions")
            if not isinstance(q, list) or not all(isinstance(x, str) and x for x in q):
                raise ScenarioError("behaviors.follow_up: questions must be a list of strings")
    except ScenarioError:
        raise
    except (ValueError, TypeError, AttributeError) as e:
        raise ScenarioError(f"behaviors: {e}") from e


def _validate_turns(turns):
    if not isinstance(turns, list):
        raise ScenarioError("turns must be a list")
    for i, t in enumerate(turns):
        w = f"turns[{i}]"
        if not isinstance(t, dict):
            raise ScenarioError(f"{w}: must be a mapping")
        _only(t, {"say", "expect"}, w)
        if not isinstance(t.get("say"), str) or not t["say"].strip():
            raise ScenarioError(f"{w}: 'say' is required and must be non-empty")
        e = t.get("expect")
        if e is None:
            continue
        _only(e, {"type", "value", "threshold"}, f"{w}.expect")
        if e.get("type") not in ("exact", "regex", "semantic"):
            raise ScenarioError(f"{w}.expect: type must be exact|regex|semantic")
        if not isinstance(e.get("value"), str):
            raise ScenarioError(f"{w}.expect: value must be a string")
        if e["type"] == "regex":
            try:
                re.compile(e["value"])
            except re.error as ex:
                raise ScenarioError(f"{w}.expect: bad regex: {ex}") from ex
        if "threshold" in e:
            if e["type"] != "semantic" or not _num(e["threshold"]) or not 0 <= e["threshold"] <= 1:
                raise ScenarioError(f"{w}.expect: threshold must be 0..1 and only for semantic")


def _validate_thresholds(t):
    if not isinstance(t, dict):
        raise ScenarioError("thresholds must be a mapping")
    for k, v in t.items():
        if k not in SPEC:
            raise ScenarioError(f"thresholds: unknown key {k!r}")
        if SPEC[k][1] == "eq":
            if not isinstance(v, bool):
                raise ScenarioError(f"thresholds.{k} must be true/false")
        elif not _num(v) or v < 0:
            raise ScenarioError(f"thresholds.{k} must be a number >= 0")


def load_scenario(src) -> Scenario:
    if isinstance(src, (str, Path)):
        src = yaml.safe_load(Path(src).read_text(encoding="utf-8"))
    if not isinstance(src, dict):
        raise ScenarioError("scenario must be a mapping")
    d = copy.deepcopy(src)
    for k in REQUIRED:
        if k not in d:
            raise ScenarioError(f"missing required field: {k}")
    _only(d, TOP_KEYS, "scenario")
    if d["language"] not in LANGS:
        raise ScenarioError(f"language must be one of {LANGS}")
    if not isinstance(d["seed"], int) or isinstance(d["seed"], bool):
        raise ScenarioError("seed must be an integer")
    for k in ("name", "agent_id", "goal"):
        if not isinstance(d[k], str) or not d[k].strip():
            raise ScenarioError(f"{k} must be a non-empty string")
    d.setdefault("persona", "cooperative")
    d.setdefault("temperature", 0.0)
    d.setdefault("max_duration_s", 120)
    if not _num(d["temperature"]) or not 0 <= d["temperature"] <= 1:
        raise ScenarioError("temperature must be a number in 0..1")
    if not _num(d["max_duration_s"]) or d["max_duration_s"] <= 0:
        raise ScenarioError("max_duration_s must be a number > 0")
    if not isinstance(d.get("tags", []), list):
        raise ScenarioError("tags must be a list")
    d["temperature"] = float(d["temperature"])
    d.setdefault("turns", [])
    d.setdefault("behaviors", {})
    d.setdefault("thresholds", {})
    d.setdefault("tags", [])
    _validate_turns(d["turns"])
    _validate_behaviors(d["behaviors"], d["seed"])
    _validate_thresholds(d["thresholds"])
    return Scenario(**d)
