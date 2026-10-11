"""Verdicts that need independent evidence, not just a transcript."""
from dataclasses import dataclass, field
from typing import List, Optional

from .events import EventLog
from .playout import DEFAULT_MERGE_GAP_MS, UTTERANCE_GAP_MS, Playout

BOT_SIGNALS = ("clear_received", "interruption")
# After the bot signals an interruption its audio must go quiet. A reply cannot start this
# soon (it needs STT, an LLM and TTS), so audio in this window means it did not stop.
QUIET_FROM_MS = 60
QUIET_TO_MS = 140
# The `interruption` event is observed upstream of the output transport, so the wire's
# clearAudio (what the caller's line actually receives) follows it by ~100-150 ms.
CLEAR_LAG_MS = 500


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
    signal_latency_ms: Optional[float] = None  # caller starts talking -> bot reacts

    @property
    def verified(self) -> bool:
        return self.status == "pass"

    def to_dict(self):
        return {"status": self.status, "verified": self.verified,
                "failure_reason": self.failure_reason, "stop_latency_ms": self.stop_latency_ms,
                "signal_latency_ms": self.signal_latency_ms,
                "checks": [c.__dict__ for c in self.checks]}


def _signal_text(event) -> str:
    """How a bot reaction reads in the evidence shown to people."""
    name = "clearAudio" if event.name == "clear_received" else "interruption event"
    return f"{name} at {event.t_ms:.0f} ms"


def _first_signal(events: EventLog, lo: float, hi: float):
    """Earliest bot reaction (clearAudio or interruption event) within ``[lo, hi]``."""
    best = None
    for name in BOT_SIGNALS:
        for e in events.find(name, after_ms=lo, source="bot"):
            if e.t_ms <= hi and (best is None or e.t_ms < best.t_ms):
                best = e
    return best


def verify_barge_in(fire_ms: float, playout: Playout, events: EventLog, *,
                    next_reply_ok: Optional[bool], max_stop_ms: Optional[float] = None,
                    stop_window_ms: float = 2000, require_content: bool = True,
                    expect_blocked: bool = False, observed_until_ms: Optional[float] = None,
                    merge_gap_ms: float = DEFAULT_MERGE_GAP_MS,
                    utterance_gap_ms: float = UTTERANCE_GAP_MS) -> BargeInResult:
    """Did the bot really stop for a caller who started talking at ``fire_ms``?

    * *Speaking* is judged over a whole utterance (phrase pauses bridged).
    * *Stopped* is anchored on the bot's own reaction (``clearAudio`` or the
      ``interruption`` event), so a reply that starts soon after the cut is never
      merged into the cut speech; audio must also be quiet right after that signal.

    When the bot gives *no* signal, a reply cannot be told apart from a phrase pause,
    so the verdict assumes a reply starts later than ``utterance_gap_ms`` (STT + LLM +
    TTS comfortably exceed it).
    """
    names = ["speaking_at_fire", "audio_stopped", "bot_signal", "content_addressed"]
    checks = [Check(n, None, "not evaluated") for n in names]

    signal_latency: Optional[float] = None

    def done(status, reason, latency=None):
        return BargeInResult(status, reason, latency, checks, signal_latency)

    utter_end = playout.run_end_ms(fire_ms, utterance_gap_ms)
    speaking = utter_end is not None
    checks[0] = Check(names[0], speaking, "agent audible when the caller started talking"
                      if speaking else "agent was silent when the caller started talking; nothing was interrupted")
    if not speaking:
        return done("invalid", "not_speaking")

    sig = _first_signal(events, fire_ms, fire_ms + stop_window_ms)
    if sig is None:
        latency = max(0.0, utter_end - fire_ms)
        still_playing = latency > stop_window_ms or (
            observed_until_ms is not None and utter_end >= observed_until_ms - 50)
        if still_playing:
            checks[1] = Check(names[1], False, f"agent still audible after the {stop_window_ms:.0f} ms window")
            return done("warn" if expect_blocked else "fail", "did_not_stop")
        checks[1] = Check(names[1], True, f"agent audio ended {latency:.0f} ms after the caller started")
        checks[2] = Check(names[2], False, "no clearAudio or interruption event from the agent in the window")
        return done("fail", "no_bot_signal", latency)

    signal_latency = max(0.0, sig.t_ms - fire_ms)
    # What the caller's line hears is the wire's clearAudio; if it follows the event
    # closely, that is the moment of the cut.
    clear = next((e for e in events.find("clear_received", after_ms=sig.t_ms, source="bot")
                  if e.t_ms <= sig.t_ms + CLEAR_LAG_MS), None)
    cut_ms = clear.t_ms if clear else sig.t_ms
    if playout.audible_between(cut_ms + QUIET_FROM_MS, cut_ms + QUIET_TO_MS):
        checks[1] = Check(names[1], False, f"agent kept playing audio after the {_signal_text(sig)}")
        checks[2] = Check(names[2], True, _signal_text(sig))
        return done("warn" if expect_blocked else "fail", "did_not_stop")

    stop_end = playout.run_end_ms(cut_ms, merge_gap_ms)
    if stop_end is None:
        stop_end = playout.last_audible_end_ms_before(cut_ms)
    latency = max(0.0, (stop_end if stop_end is not None else fire_ms) - fire_ms)
    checks[1] = Check(names[1], True, f"agent audio ended {latency:.0f} ms after the caller started")
    checks[2] = Check(names[2], True, _signal_text(sig))

    if max_stop_ms is not None and latency > max_stop_ms:
        checks[3] = Check(names[3], None, "skipped: too slow")
        return done("fail", "too_slow", latency)
    if next_reply_ok is True:
        checks[3] = Check(names[3], True, "the agent's next reply addressed the interruption")
        return done("pass", None, latency)
    if next_reply_ok is False:
        checks[3] = Check(names[3], False, "the agent's next reply ignored what the caller said")
        return done("fail", "ignored_content", latency)
    checks[3] = Check(names[3], None, "no judge result")
    if require_content:
        return done("unverified", "content_unchecked", latency)
    return done("pass", None, latency)


def verify_backchannel(fire_ms: float, playout: Playout, events: EventLog, *,
                       hold_ms: float = 1500,
                       utterance_gap_ms: float = UTTERANCE_GAP_MS) -> BargeInResult:
    """Negative control: a short 'hmm' must NOT make the bot stop."""
    checks = [Check("speaking_at_fire", None), Check("not_interrupted", None)]
    if playout.run_end_ms(fire_ms, utterance_gap_ms) is None:
        checks[0] = Check("speaking_at_fire", False, "agent was silent when the caller made the sound")
        return BargeInResult("invalid", "not_speaking", None, checks)
    checks[0] = Check("speaking_at_fire", True)
    sig = _first_signal(events, fire_ms, fire_ms + hold_ms)
    if sig:
        checks[1] = Check("not_interrupted", False, _signal_text(sig))
        return BargeInResult("fail", "wrongly_interrupted", None, checks)
    checks[1] = Check("not_interrupted", True, "agent kept going (no clearAudio or interruption event)")
    return BargeInResult("pass", None, None, checks)
