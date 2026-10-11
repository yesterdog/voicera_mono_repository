"""Voicera simulator wire protocol (Plivo-compatible JSON; see apps/telephony).

Downlink events are ``playAudio`` / ``clearAudio`` (older docs call them
``media`` / ``clear``; both are accepted). Audio is base64 mu-law (8 kHz, the
runtime default) or raw L16 (Vobiz at 16 kHz). Uplink is a ``start`` event then
``media`` frames. The server opens with ``simulator_start`` announcing the wire
format; ``bot_event`` and ``transcript`` carry telemetry.
"""
import base64
import binascii
import json
from dataclasses import dataclass
from typing import Any, Optional

from . import codec as g711

CODECS = ("mulaw", "l16")
_CONTENT_TYPE = {"mulaw": "audio/x-mulaw", "l16": "audio/x-l16"}
_DEFAULT_RATE = {"mulaw": 8000, "l16": 16000}
_BY_CONTENT_TYPE = {v: k for k, v in _CONTENT_TYPE.items()}


@dataclass
class Msg:
    kind: str  # audio | clear | transcript | bot_event | simulator_start | unknown
    pcm: bytes = b""
    sample_rate: int = 0
    role: Optional[str] = None
    content: Optional[str] = None
    name: Optional[str] = None
    t_ms: Optional[float] = None
    server_t_ms: Optional[float] = None
    provider: Optional[str] = None
    codec: Optional[str] = None
    raw: Any = None


def _audio(obj: dict) -> Msg:
    media = obj.get("media")
    if not isinstance(media, dict) or not media.get("payload"):
        return Msg("unknown")
    wire = _BY_CONTENT_TYPE.get(media.get("contentType"))
    if wire is None:
        return Msg("unknown")
    try:
        data = base64.b64decode(media["payload"], validate=True)
    except (binascii.Error, ValueError):
        return Msg("unknown")
    rate = media.get("sampleRate")
    rate = int(rate) if isinstance(rate, (int, float)) and rate else _DEFAULT_RATE[wire]
    pcm = g711.mulaw_decode(data) if wire == "mulaw" else data
    return Msg("audio", pcm=pcm, sample_rate=rate, codec=wire, raw=obj)


def _handshake(obj: dict) -> Msg:
    wire, rate = obj.get("codec"), obj.get("sample_rate")
    if wire not in CODECS or not isinstance(rate, int) or isinstance(rate, bool) or rate <= 0:
        return Msg("unknown")
    return Msg("simulator_start", server_t_ms=obj.get("server_t_ms"), provider=obj.get("provider"),
               codec=wire, sample_rate=rate, raw=obj)


def parse_downlink(data) -> Msg:
    try:
        if isinstance(data, (bytes, bytearray)):
            data = data.decode("utf-8")
        obj = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return Msg("unknown")
    if not isinstance(obj, dict):
        return Msg("unknown")
    ev = obj.get("event")
    if ev in ("playAudio", "media"):
        return _audio(obj)
    if ev in ("clearAudio", "clear"):
        return Msg("clear", raw=obj)
    if ev == "transcript":
        return Msg("transcript", role=obj.get("role"), content=obj.get("content"), raw=obj)
    if ev == "bot_event":
        return Msg("bot_event", name=obj.get("name"), t_ms=obj.get("t_ms"), raw=obj)
    if ev == "simulator_start":
        return _handshake(obj)
    return Msg("unknown")


def start_msg(call_sid: str, stream_sid: str, *, from_number: Optional[str] = None,
              to_number: Optional[str] = None) -> str:
    start = {"callSid": call_sid, "streamSid": stream_sid}
    if from_number:
        start["from"] = from_number
    if to_number:
        start["to"] = to_number
    return json.dumps({"event": "start", "start": start})


def media_msg(pcm: bytes, *, codec: str = "l16", sample_rate: int = 16000) -> str:
    if len(pcm) % 2:
        raise ValueError("L16 PCM must have an even number of bytes")
    if codec not in CODECS:
        raise ValueError(f"unknown codec {codec!r}; expected one of {CODECS}")
    payload = g711.mulaw_encode(pcm) if codec == "mulaw" else pcm
    return json.dumps({"event": "media", "media": {
        "contentType": _CONTENT_TYPE[codec], "sampleRate": sample_rate,
        "payload": base64.b64encode(payload).decode()}})


def stop_msg(call_sid: str) -> str:
    return json.dumps({"event": "stop", "stop": {"callSid": call_sid}})
