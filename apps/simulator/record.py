"""Turning a finished call into the JSON-ready result document."""
import re
from typing import Any, Dict, List, Optional

from . import audio, waveform
from .session import HandshakeError, Session

TIMELINE_EVENTS = frozenset({
    "simulator_start", "bot_started_speaking", "bot_stopped_speaking", "tts_started", "tts_stopped",
    "user_started_speaking", "user_stopped_speaking", "user_transcript", "interruption",
    "clear_received", "barge_in_fired", "testbot_audio_start", "testbot_audio_end", "human_say",
})


def r(x: Optional[float]) -> Optional[float]:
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


def failed(doc: Dict[str, Any], message: str) -> None:
    doc["status"] = "failed"
    doc["error"] = message


def row(e) -> Dict[str, Any]:
    out: Dict[str, Any] = {"t_ms": r(e.t_ms), "source": e.source, "name": e.name}
    for key in ("text", "label"):
        if e.data.get(key):
            out[key] = e.data[key]
    return out


def timeline(session: Session) -> List[Dict[str, Any]]:
    return [row(e) for e in session.events.events if e.name in TIMELINE_EVENTS][:400]


def metrics(s: Session, verdict, sig, fire: float, end: float, pcm: bytes, speech_before: float,
            observed_until: float) -> Dict[str, Any]:
    """What the caller measured around one interruption or acknowledgement."""
    reply = s.events.first("bot_started_speaking", after_ms=(sig.t_ms + 1) if sig else observed_until + 1,
                           source="bot")
    return {
        "stop_latency_ms": r(verdict.stop_latency_ms),
        "signal_latency_ms": r(verdict.signal_latency_ms),
        "reply_started": reply is not None,
        "reply_latency_ms": r(max(0.0, reply.t_ms - end)) if reply else None,
        "caller_utterance_ms": r(audio.pcm_ms(pcm, s.sr)),
        "agent_speech_before_ms": r(speech_before),
        "interrupted": any(e.name in ("interruption", "clear_received") and e.t_ms >= fire
                           for e in s.events.events if e.source == "bot"),
        "duration_ms": r(observed_until),
    }


def record_outputs(s: Session, doc: Dict[str, Any], duration: float, bins: int) -> None:
    """Events, transcripts and the waveform of the finished call."""
    doc["events"] = timeline(s)
    doc["transcripts"] = [{"t_ms": r(t), "role": role, "content": content}
                          for t, role, content in s.transcripts]
    bot_pcm = s.recorder.bot_playout.render(duration)
    caller_pcm = s.recorder.testbot_playout.render(duration)
    doc["waveform"] = {
        "bins": bins, "bin_ms": r(waveform.bin_ms(duration, bins)),
        "bot": waveform.peaks(bot_pcm, s.sr, bins),
        "testbot": waveform.peaks(caller_pcm, s.sr, bins),
    }
    doc["status"] = "completed"
