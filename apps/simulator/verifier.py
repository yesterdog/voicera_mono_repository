"""Verdicts that need independent evidence, not just a transcript."""
from dataclasses import dataclass, field
from typing import List, Optional

from .events import EventLog
from .playout import DEFAULT_MERGE_GAP_MS, Playout

BOT_SIGNALS = ("clear_received", "interruption")


@dataclass
class Check:
    name: str
    passed: Optional[bool]  # None = skipped / could not be evaluated
    detail: str = ""


@dataclass
class BargeInResult:
    status: str  # pass | fail | warn | invalid | unverified
    failure_reason: Optional[str]
    stop_latency_ms: Optional[float]
    checks: List[Check] = field(default_factory=list)

    @property
    def verified(self) -> bool:
        return self.status == "pass"

    def to_dict(self):
        return {"status": self.status, "verified": self.verified,
                "failure_reason": self.failure_reason, "stop_latency_ms": self.stop_latency_ms,
                "checks": [c.__dict__ for c in self.checks]}


def _signal(events: EventLog, lo: float, hi: float):
    for name in BOT_SIGNALS:
        for e in events.find(name, after_ms=lo, source="bot"):
            if e.t_ms <= hi:
                return e
    return None


def verify_barge_in(fire_ms: float, playout: Playout, events: EventLog, *,
                    next_reply_ok: Optional[bool], max_stop_ms: Optional[float] = None,
                    stop_window_ms: float = 2000, require_content: bool = True,
                    expect_blocked: bool = False, observed_until_ms: Optional[float] = None,
                    merge_gap_ms: float = DEFAULT_MERGE_GAP_MS) -> BargeInResult:
    names = ["speaking_at_fire", "audio_stopped", "bot_signal", "content_addressed"]
    checks = [Check(n, None, "not evaluated") for n in names]

    def done(status, reason, latency=None):
        return BargeInResult(status, reason, latency, checks)

    run_end = playout.run_end_ms(fire_ms, merge_gap_ms)
    speaking = run_end is not None
    checks[0] = Check(names[0], speaking, "bot audible when testbot started speaking"
                      if speaking else "bot was silent at fire time; test did not interrupt anything")
    if not speaking:
        return done("invalid", "not_speaking")

    latency = max(0.0, run_end - fire_ms)
    still_playing = observed_until_ms is not None and run_end >= observed_until_ms - 50
    stopped = latency <= stop_window_ms and not still_playing
    checks[1] = Check(names[1], stopped,
                      f"bot audio ended {latency:.0f} ms after fire" if stopped
                      else f"bot still audible after {stop_window_ms:.0f} ms window")
    if not stopped:
        return done("warn" if expect_blocked else "fail", "did_not_stop")

    sig = _signal(events, fire_ms, fire_ms + stop_window_ms)
    checks[2] = Check(names[2], sig is not None,
                      f"{sig.name} at {sig.t_ms:.0f} ms" if sig else "no clearAudio/interruption from bot in window")
    if sig is None:
        return done("fail", "no_bot_signal", latency)

    if max_stop_ms is not None and latency > max_stop_ms:
        checks[3] = Check(names[3], None, "skipped: too slow")
        return done("fail", "too_slow", latency)

    if next_reply_ok is True:
        checks[3] = Check(names[3], True, "next bot reply addressed the interruption")
        return done("pass", None, latency)
    if next_reply_ok is False:
        checks[3] = Check(names[3], False, "next bot reply ignored the interrupting content")
        return done("fail", "ignored_content", latency)
    checks[3] = Check(names[3], None, "no judge result")
    if require_content:
        return done("unverified", "content_unchecked", latency)
    return done("pass", None, latency)


def verify_backchannel(fire_ms: float, playout: Playout, events: EventLog, *,
                       hold_ms: float = 1500, merge_gap_ms: float = DEFAULT_MERGE_GAP_MS) -> BargeInResult:
    """Negative control: a short 'hmm' must NOT make the bot stop."""
    checks = [Check("speaking_at_fire", None), Check("not_interrupted", None)]
    if playout.run_end_ms(fire_ms, merge_gap_ms) is None:
        checks[0] = Check("speaking_at_fire", False, "bot silent at fire time")
        return BargeInResult("invalid", "not_speaking", None, checks)
    checks[0] = Check("speaking_at_fire", True)
    sig = _signal(events, fire_ms, fire_ms + hold_ms)
    if sig:
        checks[1] = Check("not_interrupted", False, f"{sig.name} at {sig.t_ms:.0f} ms")
        return BargeInResult("fail", "wrongly_interrupted", None, checks)
    checks[1] = Check("not_interrupted", True, "no clearAudio/interruption from bot")
    return BargeInResult("pass", None, None, checks)
