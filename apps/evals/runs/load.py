"""Load ramp (RN-9), the pure core: no caller, no network, no clock."""

from __future__ import annotations

import math
import random
from collections import Counter
from dataclasses import dataclass
from typing import Literal, NamedTuple, get_args

from apps.evals.common.config import Thresholds

StartMode = Literal["same_instant", "random"]
Verdict = Literal["pass", "fail", "blocked", "client_limited", "inconclusive"]
CallStatus = Literal["completed", "failed", "blocked", "client_error"]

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

    status: CallStatus
    """``blocked``: the target refused the call because of its own call limit.
    ``client_error``: the call failed on the eval agent's own side."""
    error: str | None = None
    greeting_delay_s: float | None = None
    reply_latencies_s: tuple[float, ...] = ()

    def __post_init__(self) -> None:
        if self.status not in get_args(CallStatus):
            raise ValueError(f"unknown call status {self.status!r}")


@dataclass(frozen=True)
class LevelSummary:
    """One level over all its rounds (S3-R5)."""

    level: int
    started: int
    completed: int
    silent: int
    """Completed calls with no reply latency."""
    failed: int
    blocked: int
    errors: dict[str, int]
    """Error to number of failed calls."""
    client_errors: dict[str, int]
    """Error to number of calls that failed on the eval agent's own side."""
    greeting_p50_s: float | None
    greeting_p90_s: float | None
    reply_p50_s: float | None
    reply_p90_s: float | None
    client_limited: bool
    """The eval agent's own CPU or event-loop delay passed its limit (S3-R8), or a
    call failed on its own side."""


def _percentile(values: list[float], percent: int) -> float | None:
    """Nearest rank: the smallest measured value that at least ``percent`` % of the
    values do not exceed. Never interpolated; None when nothing was measured."""
    if not values:
        return None
    return sorted(values)[math.ceil(percent * len(values) / 100) - 1]


def _by_error(outcomes: list[CallOutcome], status: str) -> dict[str, int]:
    """Error to number of calls with ``status``."""
    return dict(
        Counter(o.error or "no error recorded" for o in outcomes if o.status == status)
    )


def summarise_level(
    level: int, outcomes: list[CallOutcome], client_limited: bool
) -> LevelSummary:
    """Summarise every call placed at ``level``."""
    client_errors = _by_error(outcomes, "client_error")
    greetings = [
        o.greeting_delay_s for o in outcomes if o.greeting_delay_s is not None
    ]
    replies = [t for o in outcomes for t in o.reply_latencies_s]
    return LevelSummary(
        level=level,
        started=len(outcomes),
        completed=sum(o.status == "completed" for o in outcomes),
        silent=sum(
            o.status == "completed" and not o.reply_latencies_s for o in outcomes
        ),
        failed=sum(o.status == "failed" for o in outcomes),
        blocked=sum(o.status == "blocked" for o in outcomes),
        errors=_by_error(outcomes, "failed"),
        client_errors=client_errors,
        greeting_p50_s=_percentile(greetings, 50),
        greeting_p90_s=_percentile(greetings, 90),
        reply_p50_s=_percentile(replies, 50),
        reply_p90_s=_percentile(replies, 90),
        client_limited=client_limited or bool(client_errors),
    )


def judge_level(summary: LevelSummary, thresholds: Thresholds) -> Verdict:
    """S3-R7: failed calls and p90 reply latency must both be within config.

    A client-limited level measured the eval agent too, so it is neither the
    target's pass nor its failure. A pass needs every configured round (S3-R3)
    and a reply latency from every completed call; a failure already seen needs
    neither.
    """
    if summary.blocked:
        return "blocked"  # the target's call limit kept the level from full size
    if summary.client_limited:
        return "client_limited"
    load = thresholds.load
    p90 = summary.reply_p90_s
    if (
        summary.started and summary.failed / summary.started > load.pass_failed_ratio
    ) or (p90 is not None and p90 > thresholds.latency.reply_p90_max_s):
        return "fail"
    if (
        p90 is None
        or summary.silent
        or summary.started < summary.level * load.rounds_per_level
    ):
        return "inconclusive"
    return "pass"


def stop_reason(summary: LevelSummary, thresholds: Thresholds) -> str | None:
    """Why the ramp must stop after this level, or None to go on (S3-R6).

    The share is of the calls the target accepted: a refused call is no failure,
    and a call that failed on the eval agent's own side is left out.
    """
    ours = sum(summary.client_errors.values())
    accepted = summary.started - summary.blocked - ours
    limit = thresholds.load.stop_failed_ratio
    if not accepted or summary.failed / accepted <= limit:
        return None
    reason = (
        f"level {summary.level}: {summary.failed} of {accepted} calls failed, "
        f"over stop_failed_ratio {limit:g}"
    )
    if summary.client_limited:
        reason += (
            "; the eval agent was client-limited, "
            "so these failures cannot be attributed to the target"
        )
    return reason


class HighestPassing(NamedTuple):
    """The answer of one ramp, with what it could not judge above that answer."""

    level: int | None
    no_verdict_above: dict[int, Verdict]
    """Higher levels that are neither the target's pass nor its fail, and why."""


def highest_passing_level(
    summaries: list[LevelSummary], thresholds: Thresholds
) -> HighestPassing:
    """The largest level that meets the pass rule (S3-R7); ``level`` is None if none.

    ``summaries`` are the levels of one ramp, so of one start mode.
    """
    verdicts = {s.level: judge_level(s, thresholds) for s in summaries}
    best = max((n for n, v in verdicts.items() if v == "pass"), default=None)
    return HighestPassing(
        best,
        {
            n: v
            for n, v in verdicts.items()
            if v not in ("pass", "fail") and (best is None or n > best)
        },
    )
