"""Caller behaviours: pure decision logic, no I/O (so it is fully unit-testable)."""
import random
import re
from dataclasses import dataclass
from typing import List, Optional

CONTENT_KINDS = ("backchannel", "interjection", "full")


def _num(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().casefold()


class BargeInPolicy:
    def __init__(self, trigger, max_per_call: int = 1, seed: int = 0, content: str = "full"):
        if not isinstance(trigger, dict) or "type" not in trigger:
            raise ValueError("barge_in trigger needs a 'type'")
        self.type = trigger["type"]
        if self.type == "after_ms":
            if not _num(trigger.get("ms")) or trigger["ms"] < 0:
                raise ValueError("after_ms needs ms >= 0")
            self.ms = float(trigger["ms"])
        elif self.type == "at_phrase":
            if not isinstance(trigger.get("phrase"), str) or not trigger["phrase"].strip():
                raise ValueError("at_phrase needs a non-empty phrase")
            self.phrase = _norm(trigger["phrase"])
        elif self.type == "random":
            lo, hi = trigger.get("min_ms"), trigger.get("max_ms")
            if not (_num(lo) and _num(hi)) or lo < 0 or lo > hi:
                raise ValueError("random needs 0 <= min_ms <= max_ms")
            self.min_ms, self.max_ms = float(lo), float(hi)
        else:
            raise ValueError(f"unknown barge_in trigger type: {self.type!r}")
        if content not in CONTENT_KINDS:
            raise ValueError(f"content must be one of {CONTENT_KINDS}")
        if not isinstance(max_per_call, int) or max_per_call < 1:
            raise ValueError("max_per_call must be an int >= 1")
        self.content, self.max_per_call = content, max_per_call
        self.fired = 0
        self._rng = random.Random(seed)
        self.current_threshold_ms: Optional[float] = None
        self.new_bot_turn()

    def new_bot_turn(self) -> None:
        if self.type == "random":
            self.current_threshold_ms = self._rng.uniform(self.min_ms, self.max_ms)
        elif self.type == "after_ms":
            self.current_threshold_ms = self.ms

    def mark_fired(self) -> None:
        self.fired += 1

    def should_fire(self, bot_speaking: bool, bot_speech_ms: float, bot_text: str = "") -> bool:
        if not bot_speaking or self.fired >= self.max_per_call:
            return False
        if self.type == "at_phrase":
            return self.phrase in _norm(bot_text)
        return bot_speech_ms >= self.current_threshold_ms


@dataclass
class Action:
    kind: str  # proceed | reask | fail
    text: Optional[str] = None


class ReAskPolicy:
    def __init__(self, max_retries: int, phrasings: List[str]):
        if not isinstance(max_retries, int) or isinstance(max_retries, bool) or max_retries < 0:
            raise ValueError("max_retries must be an int >= 0")
        if len(phrasings) < max_retries:
            raise ValueError("need at least max_retries phrasings")
        self.max_retries, self.phrasings = max_retries, list(phrasings)
        self.retries = 0
        self.total_reasks = 0

    def decide(self, valid: bool) -> Action:
        if valid:
            self.retries = 0
            return Action("proceed")
        if self.retries < self.max_retries:
            text = self.phrasings[self.retries]
            self.retries += 1
            self.total_reasks += 1
            return Action("reask", text)
        return Action("fail")


class FollowUpPolicy:
    def __init__(self, questions: List[str]):
        self._q = list(questions)

    def next_after(self, valid: bool) -> Optional[str]:
        if not valid or not self._q:
            return None
        return self._q.pop(0)
