"""Execute one simulated call and return a JSON-ready result.

A run connects to the runtime's simulator WebSocket and carries out a *plan* (see ``plan.py``):
a smooth call, or one that also tests a barge-in or a backchannel, which a person may step into
(see ``calls.py``). It returns the verdict, per-test results, metrics, event timeline,
transcripts and waveform peaks, plus the recorded audio files for the caller to store.

The reply is *not* judged here: whether the agent's next answer addressed the interruption needs
a judge that does not exist yet, so that check is reported as "no judge result" rather than guessed.
"""
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Optional

from . import presets
from .calls import run_call
from .channel import CommandChannel
from .live import MAX_AUDIO_CHUNK_BYTES, LivePump  # noqa: F401  (MAX_AUDIO_CHUNK_BYTES is re-exported)
from .plan import Plan, plan_for_preset
from .record import describe_connection_error, failed
from .session import Session

SynthFn = Callable[[str, str, int], Awaitable[bytes]]  # (text, language, sample_rate) -> PCM16

_ARTIFACTS = ("bot.wav", "testbot.wav", "mixed.wav", "events.jsonl")


@dataclass
class RunRequest:
    url: str
    out_dir: Path
    plan: Optional[Plan] = None          # what to do; or name an old scenario with preset_id + language
    preset_id: Optional[str] = None
    language: Optional[str] = None
    token: Optional[str] = None
    call_sid: str = "simulator-run"
    trigger_after_ms: Optional[int] = None   # overrides every test's "speak after" time (tests only)
    greeting_timeout_s: float = 40.0
    reaction_timeout_s: float = 10.0
    reply_wait_s: float = 8.0
    playout_wait_s: float = 45.0     # how long to let the agent's reply keep playing after it was generated
    followup_grace_s: float = 1.5    # a greeting may be followed straight away by a question
    prime_timeout_s: float = 20.0    # how long the agent gets to answer the priming line
    idle_timeout_s: float = 120.0    # end the call if a person took part and then went quiet this long
    max_duration_s: Optional[float] = None   # hard limit on the call; default the plan's length
    command_poll_s: float = 0.25     # how long to wait for a command before checking the clock
    reply_delay_s: float = 1.0       # how long the caller waits after the agent finishes before it replies
    time_interval_s: float = 5.0     # how often the time remaining is re-published
    stop_window_ms: float = 6000.0
    bins: int = 600


@dataclass
class RunResult:
    doc: Dict[str, Any]
    files: Dict[str, Path] = field(default_factory=dict)


def resolve_plan(req: RunRequest) -> Plan:
    """The plan to run; raises before any connection for an unknown scenario or language."""
    if req.plan is not None:
        return req.plan
    if req.preset_id and req.language:
        return plan_for_preset(req.preset_id, req.language)
    raise ValueError("a run needs a plan, or a preset_id and a language")


def _first_line(plan: Plan) -> str:
    """The line the caller is expected to speak first, for the result's ``caller`` block."""
    tests = plan.enabled_tests()
    if tests and tests[0] == "backchannel":
        return presets.acknowledgement_line(plan.language)
    return (plan.barge_in.text if plan.barge_in and plan.barge_in.text else
            presets.interruption_line(plan.language))


async def execute_run(req: RunRequest, synth: SynthFn,
                      channel: Optional[CommandChannel] = None) -> RunResult:
    plan = resolve_plan(req)
    doc: Dict[str, Any] = {
        "status": "failed", "error": None, "provider": None, "codec": None, "sample_rate": None,
        "plan": plan.to_dict(), "verdict": None, "results": [], "injections": [], "ended_reason": None,
        "metrics": {}, "events": [], "transcripts": [], "waveform": None,
        "caller": {"text": _first_line(plan), "language": plan.language, "fire_ms": None,
                   "end_ms": None, "primed": False},
    }
    req.out_dir.mkdir(parents=True, exist_ok=True)
    pump = LivePump(channel) if channel is not None else None
    try:
        async with Session(req.url, req.call_sid, req.call_sid, record_dir=req.out_dir,
                           token=req.token, handshake_timeout=10.0,
                           tap=pump.tap if pump else None) as s:
            doc.update(provider=s.provider, codec=s.codec, sample_rate=s.sr)
            if pump:
                await pump.begin(s)
            try:
                await run_call(req, plan, synth, s, doc, channel, pump)
            finally:
                if pump:
                    await pump.stop()
    except (ConnectionError, OSError) as exc:
        if doc["error"] is None:
            failed(doc, describe_connection_error(exc))
    if pump:
        await pump.finish(doc.get("ended_reason") if doc["status"] == "completed" else "failed")
    files = {n: req.out_dir / n for n in _ARTIFACTS if (req.out_dir / n).exists()}
    return RunResult(doc=doc, files=files)
