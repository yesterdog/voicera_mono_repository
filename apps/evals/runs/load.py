"""Load ramp (RN-9), the pure core: no caller, no network, no clock."""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass
from typing import Literal

StartMode = Literal["same_instant", "random"]

_RANDOM_WINDOW_S = 1.0  # S3-R2: the window is part of the start mode, not a threshold


def start_offsets(calls: int, mode: StartMode, seed: int) -> list[float]:
    """Seconds after the level's start at which each call starts (S3-R2)."""
    if mode == "same_instant":
        return [0.0] * calls
    if mode != "random":
        raise ValueError(f"unknown start mode {mode!r}")
    rng = random.Random(seed)
    return sorted(rng.random() * _RANDOM_WINDOW_S for _ in range(calls))


@dataclass(frozen=True)
class CallOutcome:
    """What the load run keeps of one call. Times are seconds, None when not measured."""

    status: Literal["completed", "failed", "blocked"]
    """``blocked``: the target refused the call because of its own call limit."""
    error: str | None = None
    greeting_delay_s: float | None = None
    reply_latencies_s: tuple[float, ...] = ()


@dataclass(frozen=True)
class LevelSummary:
    """One level over all its rounds (S3-R5)."""

    level: int
    started: int
    completed: int
    failed: int
    blocked: int
    errors: dict[str, int]
    """Error to number of failed calls."""


def summarise_level(
    level: int, outcomes: list[CallOutcome], client_limited: bool
) -> LevelSummary:
    """Summarise every call placed at ``level``."""
    failed = [o for o in outcomes if o.status == "failed"]
    return LevelSummary(
        level=level,
        started=len(outcomes),
        completed=sum(o.status == "completed" for o in outcomes),
        failed=len(failed),
        blocked=sum(o.status == "blocked" for o in outcomes),
        errors=dict(Counter(o.error or "no error recorded" for o in failed)),
    )
