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
from .channel import MAX_CALL_S, CommandChannel, validate_command
from .mixed_speech import speak_mixed
from .presets import priming_line, resolve
from .session import HandshakeError, Session
from .verifier import verify_backchannel, verify_barge_in

SynthFn = Callable[[str, str, int], Awaitable[bytes]]  # (text, language, sample_rate) -> PCM16

BACKCHANNEL_HOLD_S = 2.0
TRANSCRIPT_GRACE_S = 0.8   # a turn's text is reported just after the turn ends
MAX_AUDIO_CHUNK_BYTES = 3200   # 100 ms of 16 kHz PCM16; the unit of live audio
PUMP_INTERVAL_S = 0.1
_ARTIFACTS = ("bot.wav", "testbot.wav", "mixed.wav", "events.jsonl")
_TIMELINE_EVENTS = frozenset({
    "simulator_start", "bot_started_speaking", "bot_stopped_speaking", "tts_started", "tts_stopped",
    "user_started_speaking", "user_stopped_speaking", "user_transcript", "interruption",
    "clear_received", "barge_in_fired", "testbot_audio_start", "testbot_audio_end", "human_say",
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
    playout_wait_s: float = 45.0     # how long to let the agent's reply keep playing after it was generated
    followup_grace_s: float = 1.5    # a greeting may be followed straight away by a question
    prime_timeout_s: float = 20.0    # how long the agent gets to answer the priming line
    idle_timeout_s: float = 120.0    # steered: end the call if nobody sends a command for this long
    max_duration_s: float = 600.0    # steered: hard limit on the call
    command_poll_s: float = 0.25     # steered: how long to wait for a command before checking the clock
    time_interval_s: float = 5.0     # steered: how often the time remaining is re-published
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


def _row(e) -> Dict[str, Any]:
    row: Dict[str, Any] = {"t_ms": _r(e.t_ms), "source": e.source, "name": e.name}
    for key in ("text", "label"):
        if e.data.get(key):
            row[key] = e.data[key]
    return row


def _timeline(session: Session) -> List[Dict[str, Any]]:
    return [_row(e) for e in session.events.events if e.name in _TIMELINE_EVENTS][:400]


async def execute_run(req: RunRequest, synth: SynthFn,
                      channel: Optional[CommandChannel] = None) -> RunResult:
    preset, text = resolve(req.preset_id, req.language)   # raises before any connection
    if preset.kind == "steered" and channel is None:
        raise ValueError("a steered run needs a command channel")
    trigger = req.trigger_after_ms if req.trigger_after_ms is not None else preset.trigger_after_ms
    doc: Dict[str, Any] = {
        "status": "failed", "error": None, "provider": None, "codec": None, "sample_rate": None,
        "verdict": None, "metrics": {}, "events": [], "transcripts": [], "waveform": None,
        "caller": {"text": text, "language": req.language, "fire_ms": None, "end_ms": None,
                   "primed": False},
    }
    if preset.kind == "steered":
        doc.update(injections=[], ended_reason=None)
    req.out_dir.mkdir(parents=True, exist_ok=True)
    pump = _LivePump(channel) if channel is not None else None
    try:
        async with Session(req.url, req.call_sid, req.call_sid, record_dir=req.out_dir,
                           token=req.token, handshake_timeout=10.0,
                           tap=pump.tap if pump else None) as s:
            doc.update(provider=s.provider, codec=s.codec, sample_rate=s.sr)
            if pump:
                await pump.begin(s)
            try:
                if preset.kind == "steered":
                    await _steer(req, text, synth, s, doc, channel, pump)
                else:
                    await _drive(req, preset, text, trigger, synth, s, doc)
            finally:
                if pump:
                    await pump.stop()
    except (ConnectionError, OSError) as exc:
        if doc["error"] is None:
            _failed(doc, describe_connection_error(exc))
    if pump:
        await pump.finish(doc.get("ended_reason") if doc["status"] == "completed" else "failed")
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

    if preset.kind == "barge_in":
        await _conclude_barge_in(req, s, doc, fire, end, pcm, speech_before)
    else:
        await asyncio.sleep(BACKCHANNEL_HOLD_S)
        duration = s.now_ms()
        verdict = verify_backchannel(fire, s.playout, s.events, hold_ms=BACKCHANNEL_HOLD_S * 1000)
        _record(req, s, doc, duration, verdict, _metrics(s, verdict, None, fire, end, pcm,
                                                        speech_before, duration))


async def _conclude_barge_in(req: RunRequest, s: Session, doc: Dict[str, Any], fire: float,
                             end: float, pcm: bytes, speech_before: float) -> None:
    """Watch how the agent reacts to the interruption fired at ``fire`` and record the verdict."""
    sig = await _await_reaction(s, fire, req.reaction_timeout_s)
    if sig is not None:
        reply = await _await_reply(s, sig.t_ms, req.reply_wait_s)
        if reply is not None:
            await _await_reply_end(s, reply.t_ms, req.reply_wait_s)
            await _await_playout_end(s, req.playout_wait_s)
    duration = s.now_ms()
    verdict = verify_barge_in(
        fire, s.playout, s.events, next_reply_ok=None, require_content=False,
        stop_window_ms=req.stop_window_ms, observed_until_ms=duration)
    _record(req, s, doc, duration, verdict,
            _metrics(s, verdict, sig, fire, end, pcm, speech_before, duration))


def _metrics(s: Session, verdict, sig, fire: float, end: float, pcm: bytes, speech_before: float,
             duration: float) -> Dict[str, Any]:
    reply = s.events.first("bot_started_speaking", after_ms=(sig.t_ms + 1) if sig else duration + 1,
                           source="bot")
    return {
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


def _record(req: RunRequest, s: Session, doc: Dict[str, Any], duration: float, verdict,
            metrics: Dict[str, Any]) -> None:
    doc["metrics"] = metrics
    doc["verdict"] = verdict.to_dict() if hasattr(verdict, "to_dict") else verdict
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


# ---- steered runs -------------------------------------------------------------

_NO_INTERRUPTION = {
    "status": "unverified", "verified": False, "failure_reason": "no_interruption",
    "stop_latency_ms": None, "signal_latency_ms": None,
    "checks": [{"name": "interruption_made", "passed": None,
                "detail": "The caller never interrupted the agent, so there is nothing to verify."}],
}


class _LivePump:
    """Publishes a call as it happens: its events, transcripts and audio, each once.

    Audio taps arrive from the receive loop (synchronously), so they are buffered here and
    sent from a background task every ``PUMP_INTERVAL_S`` in chunks of at most
    ``MAX_AUDIO_CHUNK_BYTES``. Publishing problems never disturb the call.
    """

    def __init__(self, channel: CommandChannel) -> None:
        self.channel = channel
        self.s: Optional[Session] = None
        self._buffer: List[tuple] = []
        self._events: set = set()
        self._transcripts = 0
        self._task: Optional[asyncio.Task] = None
        self._audio = getattr(channel, "publish_audio", None)
        self.time_source: Optional[Callable[[], Dict[str, Any]]] = None   # -> the "time" event
        self.time_interval_s = 5.0
        self._last_time = float("-inf")

    def tap(self, kind: str, pcm: bytes) -> None:
        if self._audio is not None:
            self._buffer.append((kind, pcm))

    async def begin(self, s: Session) -> None:
        self.s = s
        await self._safely(self.channel.publish(
            {"type": "audio_format", "sample_rate": s.sr, "codec": s.codec}))
        await self._safely(self.channel.publish({"type": "started"}))
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(PUMP_INTERVAL_S)
            await self.flush()

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None
        await self.flush()

    async def finish(self, reason: Optional[str]) -> None:
        await self._safely(self.channel.publish({"type": "ended", "reason": reason or "finished"}))

    async def _safely(self, awaitable) -> None:
        try:
            await awaitable
        except Exception:
            pass

    async def publish_time(self) -> None:
        if self.time_source is not None:
            self._last_time = asyncio.get_running_loop().time()
            await self._safely(self.channel.publish({"type": "time", **self.time_source()}))

    async def flush(self) -> None:
        if self.s is None:
            return
        if (self.time_source is not None
                and asyncio.get_running_loop().time() - self._last_time >= self.time_interval_s):
            await self.publish_time()
        for e in list(self.s.events.events):
            if e.name in _TIMELINE_EVENTS and id(e) not in self._events:
                self._events.add(id(e))
                await self._safely(self.channel.publish({"type": "event", **_row(e)}))
        while self._transcripts < len(self.s.transcripts):
            t, role, content = self.s.transcripts[self._transcripts]
            self._transcripts += 1
            await self._safely(self.channel.publish(
                {"type": "transcript", "t_ms": _r(t), "role": role, "content": content}))
        batch, self._buffer = self._buffer, []
        for kind, pcm in _merge(batch):
            await self._safely(self._audio(kind, pcm))


def _merge(frames: List[tuple]) -> List[tuple]:
    """Join consecutive 20 ms frames of one side into chunks of at most MAX_AUDIO_CHUNK_BYTES."""
    out: List[tuple] = []
    for kind, pcm in frames:
        if out and kind != "clear" and out[-1][0] == kind and len(out[-1][1]) + len(pcm) <= MAX_AUDIO_CHUNK_BYTES:
            out[-1] = (kind, out[-1][1] + pcm)
        else:
            out.append((kind, pcm))
    return out


async def _steer(req: RunRequest, interrupt_line: str, synth: SynthFn, s: Session,
                 doc: Dict[str, Any], channel: CommandChannel, pump: Optional["_LivePump"] = None) -> None:
    loop = asyncio.get_running_loop()
    began = loop.time()
    last_command = began
    last_interrupt = None   # (fire, end, pcm, speech_before)
    reason = None
    limit_s = float(req.max_duration_s)

    def clock() -> Dict[str, Any]:
        return {"remaining_s": round(max(0.0, limit_s - (loop.time() - began)), 1), "limit_s": limit_s}

    if pump is not None:
        pump.time_source, pump.time_interval_s = clock, req.time_interval_s
        await pump.publish_time()

    while reason is None:
        now = loop.time()
        if s.close_info is not None:
            reason = "hung_up"
        elif now - began >= limit_s:
            reason = "max_duration"
        elif now - last_command >= req.idle_timeout_s:
            reason = "idle"
        if reason:
            break
        command = await channel.next_command(req.command_poll_s)
        if command is None:
            continue
        last_command = loop.time()
        problem = validate_command(command)
        if problem:
            await channel.publish({"type": "rejected", "reason": problem})
            continue
        if command["type"] == "finish":
            reason = "finished"
            break
        if command["type"] == "extend":
            if limit_s + command["seconds"] > MAX_CALL_S:
                await channel.publish({"type": "rejected", "reason":
                    f"A call can be at most {MAX_CALL_S // 60} minutes long; this one is already "
                    f"{limit_s / 60:.0f} minutes."})
                continue
            limit_s += command["seconds"]
            await channel.publish({"type": "extended", "seconds": command["seconds"], "limit_s": limit_s})
            if pump is not None:
                await pump.publish_time()
            continue
        interrupting = command["type"] == "interrupt"
        text = interrupt_line if interrupting else command["text"].strip()
        try:
            pcm, segments = await speak_mixed(synth, text, req.language, s.sr)
        except Exception as exc:
            await channel.publish({"type": "rejected",
                                   "reason": str(exc) or "The caller's speech could not be synthesised."})
            continue
        speaking = s.bot_speech_ms() > 0
        speech_before = s.bot_speech_ms()
        fire = await s.send_audio(pcm, label=command["type"])
        end = s.now_ms()
        if interrupting:
            s.events.add(fire, "testbot", "barge_in_fired")
            last_interrupt = (fire, end, pcm, speech_before)
            doc["caller"].update(fire_ms=_r(fire), end_ms=_r(end))
        else:
            s.events.add(fire, "testbot", "human_say", text=text)
        injection = {"kind": command["type"], "text": text, "t_ms": _r(fire), "agent_speaking": speaking,
                     "languages": list(dict.fromkeys(seg["language"] for seg in segments)),
                     "segments": segments}
        doc["injections"].append(injection)
        await channel.publish({"type": "injected", **injection})

    doc["ended_reason"] = reason
    if last_interrupt is not None:
        fire, end, pcm, speech_before = last_interrupt
        await _conclude_barge_in(req, s, doc, fire, end, pcm, speech_before)
    else:
        if reason in ("finished", "idle") and s.bot_speech_ms() == 0:
            await _await_playout_end(s, req.playout_wait_s)   # generated, but not yet heard
        duration = s.now_ms()
        _record(req, s, doc, duration, dict(_NO_INTERRUPTION),
                {"interrupted": False, "duration_ms": _r(duration)})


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


async def _await_playout_end(s: Session, timeout_s: float) -> None:
    """Let the agent's speech finish *playing*, not just finish being generated.

    Text-to-speech is generated much faster than it is spoken, so the agent reports that it has
    stopped long before the caller has heard the end. Hanging up then would cut the end of the
    reply out of the recording and the live stream. Bounded by ``timeout_s``.
    """
    def finished() -> bool:
        end = s.playout.last_audible_end_ms()
        return end is None or s.now_ms() >= end
    try:
        await s.wait_for(finished, timeout=timeout_s)
    except (TimeoutError, ConnectionError):
        pass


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
