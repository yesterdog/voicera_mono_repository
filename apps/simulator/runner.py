"""Execute one simulated call and return a JSON-ready result.

A run connects to the runtime's simulator WebSocket, waits until the agent has
been speaking for a while, makes the caller say the preset's line, watches how the
agent reacts and returns the verdict, metrics, event timeline, transcripts and
waveform peaks (plus the recorded audio files, for the caller to store).

The reply is *not* judged here: whether the agent's next answer addressed the
interruption needs a judge that does not exist yet, so that check is reported as
"no judge result" rather than guessed.
"""
import asyncio
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional

from . import audio, waveform
from .presets import priming_line, resolve
from .session import HandshakeError, Session
from .verifier import verify_backchannel, verify_barge_in

SynthFn = Callable[[str, str, int], Awaitable[bytes]]  # (text, language, sample_rate) -> PCM16

BACKCHANNEL_HOLD_S = 2.0
TRANSCRIPT_GRACE_S = 0.8   # a turn's text is reported just after the turn ends
_ARTIFACTS = ("bot.wav", "testbot.wav", "mixed.wav", "events.jsonl")
_TIMELINE_EVENTS = frozenset({
    "simulator_start", "bot_started_speaking", "bot_stopped_speaking", "tts_started", "tts_stopped",
    "user_started_speaking", "user_stopped_speaking", "user_transcript", "interruption",
    "clear_received", "barge_in_fired", "testbot_audio_start", "testbot_audio_end",
})


@dataclass
class RunRequest:
    url: str
    preset_id: str
    language: str
    out_dir: Path
    token: Optional[str] = None
    call_sid: str = "simulator-run"
    trigger_after_ms: Optional[int] = None   # default: the preset's
    greeting_timeout_s: float = 40.0
    reaction_timeout_s: float = 10.0
    reply_wait_s: float = 8.0
    followup_grace_s: float = 1.5    # a greeting may be followed straight away by a question
    prime_timeout_s: float = 20.0    # how long the agent gets to answer the priming line
    stop_window_ms: float = 6000.0
    bins: int = 600


@dataclass
class RunResult:
    doc: Dict[str, Any]
    files: Dict[str, Path] = field(default_factory=dict)


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), 1)


def describe_connection_error(exc: BaseException) -> str:
    """A message an operator can act on, from a connect/hang-up failure."""
    text = str(exc)
    code = re.search(r"code (\d+)", text)
    if code and code.group(1) == "1011":
        return (f"The agent's pipeline failed to start ({text}). Check the agent's speech-to-text, "
                "text-to-speech and language-model settings and that their provider keys are "
                "configured; the runtime log has the exact error.")
    if code and code.group(1) == "1008":
        return f"The runtime refused the simulator connection ({text})."
    if isinstance(exc, HandshakeError):
        return f"The runtime did not complete the simulator handshake: {text}"
    return f"Could not connect to the agent: {text}"


def _failed(doc: Dict[str, Any], message: str) -> None:
    doc["status"] = "failed"
    doc["error"] = message


def _timeline(session: Session) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for e in session.events.events:
        if e.name not in _TIMELINE_EVENTS:
            continue
        row: Dict[str, Any] = {"t_ms": _r(e.t_ms), "source": e.source, "name": e.name}
        for key in ("text", "label"):
            if e.data.get(key):
                row[key] = e.data[key]
        out.append(row)
    return out[:400]


async def execute_run(req: RunRequest, synth: SynthFn) -> RunResult:
    preset, text = resolve(req.preset_id, req.language)   # raises before any connection
    trigger = req.trigger_after_ms if req.trigger_after_ms is not None else preset.trigger_after_ms
    doc: Dict[str, Any] = {
        "status": "failed", "error": None, "provider": None, "codec": None, "sample_rate": None,
        "verdict": None, "metrics": {}, "events": [], "transcripts": [], "waveform": None,
        "caller": {"text": text, "language": req.language, "fire_ms": None, "end_ms": None,
                   "primed": False},
    }
    req.out_dir.mkdir(parents=True, exist_ok=True)
    try:
        async with Session(req.url, req.call_sid, req.call_sid, record_dir=req.out_dir,
                           token=req.token, handshake_timeout=10.0) as s:
            doc.update(provider=s.provider, codec=s.codec, sample_rate=s.sr)
            await _drive(req, preset, text, trigger, synth, s, doc)
    except (ConnectionError, OSError) as exc:
        if doc["error"] is None:
            _failed(doc, describe_connection_error(exc))
    files = {n: req.out_dir / n for n in _ARTIFACTS if (req.out_dir / n).exists()}
    return RunResult(doc=doc, files=files)


async def _drive(req: RunRequest, preset, text: str, trigger: int, synth: SynthFn,
                 s: Session, doc: Dict[str, Any]) -> None:
    if not await _reach_speaking(req, trigger, synth, s, doc):
        return

    speech_before = s.bot_speech_ms()
    try:
        pcm = await synth(text, req.language, s.sr)
    except Exception as exc:  # synthesis failures carry a safe, specific message
        _failed(doc, str(exc) or "The caller's speech could not be synthesised.")
        return

    fire = await s.send_audio(pcm, label=preset.kind)
    s.events.add(fire, "testbot", "barge_in_fired")
    end = s.now_ms()
    doc["caller"].update(fire_ms=_r(fire), end_ms=_r(end))

    sig = None
    if preset.kind == "barge_in":
        sig = await _await_reaction(s, fire, req.reaction_timeout_s)
        if sig is not None:
            reply = await _await_reply(s, sig.t_ms, req.reply_wait_s)
            if reply is not None:
                await _await_reply_end(s, reply.t_ms, req.reply_wait_s)
    else:
        await asyncio.sleep(BACKCHANNEL_HOLD_S)

    duration = s.now_ms()
    if preset.kind == "barge_in":
        verdict = verify_barge_in(
            fire, s.playout, s.events, next_reply_ok=None, require_content=False,
            stop_window_ms=req.stop_window_ms, observed_until_ms=duration)
    else:
        verdict = verify_backchannel(fire, s.playout, s.events, hold_ms=BACKCHANNEL_HOLD_S * 1000)

    reply = s.events.first("bot_started_speaking", after_ms=(sig.t_ms + 1) if sig else duration + 1,
                           source="bot")
    doc["metrics"] = {
        "stop_latency_ms": _r(verdict.stop_latency_ms),
        "signal_latency_ms": _r(verdict.signal_latency_ms),
        "reply_started": reply is not None,
        "reply_latency_ms": _r(max(0.0, reply.t_ms - end)) if reply else None,
        "caller_utterance_ms": _r(audio.pcm_ms(pcm, s.sr)),
        "agent_speech_before_ms": _r(speech_before),
        "interrupted": any(e.name in ("interruption", "clear_received") and e.t_ms >= fire
                           for e in s.events.events if e.source == "bot"),
        "duration_ms": _r(duration),
    }
    doc["verdict"] = verdict.to_dict()
    doc["events"] = _timeline(s)
    doc["transcripts"] = [{"t_ms": _r(t), "role": role, "content": content}
                          for t, role, content in s.transcripts]
    bot_pcm = s.recorder.bot_playout.render(duration)
    caller_pcm = s.recorder.testbot_playout.render(duration)
    doc["waveform"] = {
        "bins": req.bins, "bin_ms": _r(waveform.bin_ms(duration, req.bins)),
        "bot": waveform.peaks(bot_pcm, s.sr, req.bins),
        "testbot": waveform.peaks(caller_pcm, s.sr, req.bins),
    }
    doc["status"] = "completed"


def _agent_stopped(s: Session) -> bool:
    return bool(s.events.find("bot_stopped_speaking", source="bot")) and s.bot_speech_ms() == 0


async def _reach_speaking(req: RunRequest, trigger: int, synth: SynthFn, s: Session,
                          doc: Dict[str, Any]) -> bool:
    """Get the agent to the point where it has talked ``trigger`` ms and is still talking.

    A short greeting ends before that. The caller then asks the agent to say more
    (once), so there is a long answer to interrupt. Returns False after recording why
    the run cannot go on.
    """
    reached = lambda: s.bot_speech_ms() >= trigger  # noqa: E731
    try:
        await s.wait_for(lambda: reached() or _agent_stopped(s), timeout=req.greeting_timeout_s)
        if not reached():   # the greeting ended; give the agent a moment to carry on by itself
            await s.wait_for(reached, timeout=req.followup_grace_s)
        return True
    except TimeoutError:
        if not _agent_stopped(s):   # never started, or still talking in a way we cannot time
            _failed(doc, f"The agent did not start speaking within {req.greeting_timeout_s:.0f} s, so "
                         f"there was nothing to interrupt (it needs at least {trigger} ms of speech).")
            return False
    except ConnectionError as exc:
        _failed(doc, describe_connection_error(exc))
        return False

    spoke_ms = _agent_utterance_ms(s)
    try:
        pcm = await synth(priming_line(req.language), req.language, s.sr)
    except Exception as exc:
        _failed(doc, str(exc) or "The caller's speech could not be synthesised.")
        return False
    await s.send_audio(pcm, label="priming")
    doc["caller"]["primed"] = True
    try:
        await s.wait_for(reached, timeout=req.prime_timeout_s)
        return True
    except TimeoutError:
        _failed(doc, f"The agent's greeting lasted {spoke_ms:.0f} ms, shorter than the {trigger} ms "
                     f"needed to interrupt it. The caller asked it to say more, but it did not "
                     f"speak for {trigger} ms within {req.prime_timeout_s:.0f} s.")
    except ConnectionError as exc:
        _failed(doc, describe_connection_error(exc))
    return False


def _agent_utterance_ms(s: Session) -> float:
    started = s.events.find("bot_started_speaking", source="bot")
    stopped = s.events.find("bot_stopped_speaking", source="bot")
    if not started or not stopped:
        return 0.0
    return max(0.0, stopped[-1].t_ms - started[-1].t_ms)


async def _await_reaction(s: Session, fire: float, timeout_s: float):
    def reaction():
        return (s.events.first("interruption", after_ms=fire, source="bot")
                or s.events.first("clear_received", after_ms=fire, source="bot"))
    try:
        return await s.wait_for(reaction, timeout=timeout_s)
    except (TimeoutError, ConnectionError):
        return reaction()


async def _await_reply(s: Session, after_ms: float, timeout_s: float):
    try:
        return await s.wait_for(lambda: s.events.first("bot_started_speaking", after_ms=after_ms + 1,
                                                       source="bot"), timeout=timeout_s)
    except (TimeoutError, ConnectionError):
        return None


async def _await_reply_end(s: Session, reply_started_ms: float, timeout_s: float) -> None:
    """Let the reply finish so its transcript (reported when the turn ends) is captured.

    Bounded: a very long reply is cut off at ``timeout_s`` and simply has no transcript.
    """
    try:
        await s.wait_for(lambda: s.events.first("bot_stopped_speaking", after_ms=reply_started_ms + 1,
                                                source="bot"), timeout=timeout_s)
        await asyncio.sleep(TRANSCRIPT_GRACE_S)
    except (TimeoutError, ConnectionError):
        pass
