"""The browser-call wire format of ``/agent/{org}/{agent}``: Pipecat protobuf frames with RTVI messages.

This is the entrance the web "test call" button uses, so it is open on a normal deployment (no
``SIMULATOR_ENABLED``, no extra routing). A browser-type agent needs no handshake: the greeting
starts as soon as the socket opens. The caller sends 16-bit mono PCM and the agent sends back

* audio frames (paced in real time),
* an interruption frame when the caller talks over it (the same job as ``clearAudio``), and
* RTVI messages as JSON: ``bot-started-speaking``, ``bot-stopped-speaking``, ``user-transcription``,
  ``bot-output`` (the words it has said) and ``metrics`` (the agent's own stage timings).

The protobuf messages involved are tiny, so they are encoded and decoded here directly. That keeps
the load tool free of the Pipecat dependency; the tests check this module against Pipecat's own
generated classes.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Iterator, List, Optional, Tuple

PIPECAT = "pipecat"            # the ``codec`` name used for this wire format

# Frame { oneof frame { TextFrame text = 1; AudioRawFrame audio = 2; TranscriptionFrame transcription = 3;
#                       MessageFrame message = 4; InterruptionFrame interruption = 5; } }
_F_TEXT, _F_AUDIO, _F_TRANSCRIPTION, _F_MESSAGE, _F_INTERRUPTION = 1, 2, 3, 4, 5


def _varint_bytes(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(buf: bytes, i: int) -> Tuple[int, int]:
    result = shift = 0
    while True:
        if i >= len(buf):
            raise ValueError("truncated varint")
        b = buf[i]
        i += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, i
        shift += 7
        if shift > 63:
            raise ValueError("varint too long")


def _fields(buf: bytes) -> Iterator[Tuple[int, int, object]]:
    """Yield ``(field number, wire type, value)``; value is an int for varints, else bytes."""
    i, n = 0, len(buf)
    while i < n:
        key, i = _read_varint(buf, i)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _read_varint(buf, i)
        elif wire == 2:
            length, i = _read_varint(buf, i)
            if i + length > n:
                raise ValueError("truncated field")
            value, i = buf[i:i + length], i + length
        elif wire == 1:
            value, i = buf[i:i + 8], i + 8
        elif wire == 5:
            value, i = buf[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        yield number, wire, value


def encode_audio(pcm: bytes, sample_rate: int, channels: int = 1) -> bytes:
    """One ``Frame{audio}``: what the callee reads as an ``InputAudioRawFrame``."""
    inner = (b"\x1a" + _varint_bytes(len(pcm)) + pcm            # audio = 3
             + b"\x20" + _varint_bytes(sample_rate)             # sample_rate = 4
             + b"\x28" + _varint_bytes(channels))               # num_channels = 5
    return b"\x12" + _varint_bytes(len(inner)) + inner          # Frame.audio = 2


@dataclass
class Decoded:
    kind: str                  # audio | message | interruption | text | transcription
    pcm: bytes = b""
    sample_rate: int = 0
    channels: int = 1
    text: str = ""             # message: the JSON string; text/transcription: the text


def decode(data: bytes) -> Optional[Decoded]:
    """Parse one downlink frame. ``None`` for anything that is not understood (it is ignored)."""
    try:
        for number, wire, value in _fields(data):
            if wire != 2 or not isinstance(value, (bytes, bytearray)):
                continue
            if number == _F_AUDIO:
                d = Decoded("audio")
                for n, w, v in _fields(value):
                    if n == 3 and w == 2:
                        d.pcm = bytes(v)
                    elif n == 4 and w == 0:
                        d.sample_rate = int(v)
                    elif n == 5 and w == 0:
                        d.channels = int(v)
                return d
            if number == _F_MESSAGE:
                for n, w, v in _fields(value):
                    if n == 1 and w == 2:
                        return Decoded("message", text=bytes(v).decode("utf-8", "replace"))
                return Decoded("message")
            if number == _F_INTERRUPTION:
                return Decoded("interruption")
            if number in (_F_TEXT, _F_TRANSCRIPTION):
                text = ""
                for n, w, v in _fields(value):
                    if n == 3 and w == 2:
                        text = bytes(v).decode("utf-8", "replace")
                return Decoded("text" if number == _F_TEXT else "transcription", text=text)
    except (ValueError, IndexError):
        return None
    return None


# --------------------------------------------------------------------------- RTVI messages
# A normalised event is (kind, text, flag): the vocabulary the caller already understands.
Event = Tuple[str, str, bool]

_SIMPLE = {
    "bot-started-speaking": "bot_started_speaking",
    "bot-stopped-speaking": "bot_stopped_speaking",
    "user-started-speaking": "user_started_speaking",
    "user-stopped-speaking": "user_stopped_speaking",
    "bot-interrupted": "bot_interrupted",
}
_FINISHED = ("complete", "completed", "new")     # a bot-output status that is not an interruption


def parse_message(text: str) -> Optional[dict]:
    try:
        msg = json.loads(text)
    except ValueError:
        return None
    return msg if isinstance(msg, dict) and msg.get("label") == "rtvi-ai" else None


def event_of(msg: dict) -> Optional[Event]:
    """Map one RTVI message to a caller event, or ``None`` when it carries nothing we keep."""
    kind = msg.get("type")
    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
    if kind in _SIMPLE:
        return _SIMPLE[kind], "", False
    if kind == "user-transcription":
        # partial results stream in while the caller talks; only the final one is the sentence
        if data.get("final") and data.get("text"):
            return "user_transcript", str(data["text"]), False
        return None
    if kind == "user-llm-text":
        # the text the language model actually received for this turn: the best record of what was understood
        return ("user_llm_text", str(data["text"]), False) if data.get("text") else None
    if kind == "bot-output":
        # one message when a sentence is queued (spoken: false) and one when it has finished playing
        if not data.get("spoken"):
            return None
        status = str(data.get("spoken_status") or "")
        interrupted = bool(status) and status not in _FINISHED
        text = data.get("text") or ""
        if interrupted:
            progress = data.get("spoken_progress") or {}
            text = progress.get("accumulated_text") or text
        return ("transcript_assistant", str(text), interrupted) if text else None
    return None


def stage_timings(msg: dict) -> List[Tuple[str, float]]:
    """``(stage, ms)`` time-to-first-byte samples from a ``metrics`` message; stage is stt, llm or tts."""
    if msg.get("type") != "metrics":
        return []
    data = msg.get("data") if isinstance(msg.get("data"), dict) else {}
    out: List[Tuple[str, float]] = []
    for item in data.get("ttfb") or []:
        try:
            name = str(item.get("processor") or "").upper()
            value = float(item.get("value"))
        except (AttributeError, TypeError, ValueError):
            continue
        for stage in ("STT", "LLM", "TTS"):
            if stage in name:
                out.append((stage.lower(), value * 1000.0))
                break
    return out
