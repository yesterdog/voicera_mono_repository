"""Voicera websocket wire protocol (see voice_2_voice_server/serializer).

Real downlink names are `playAudio` / `clearAudio` (the docs say `media`/`clear`);
both are accepted. `transcript`, `bot_event` and `test_start` come from the
browser/test endpoints.
"""
import base64
import binascii
import json
from dataclasses import dataclass
from typing import Any, Optional

SAMPLE_RATE = 16000


@dataclass
class Msg:
    kind: str  # audio | clear | transcript | bot_event | test_start | unknown
    pcm: bytes = b""
    sample_rate: int = SAMPLE_RATE
    role: Optional[str] = None
    content: Optional[str] = None
    name: Optional[str] = None
    t_ms: Optional[float] = None
    server_t_ms: Optional[float] = None
    raw: Any = None


UNKNOWN = Msg("unknown")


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
        media = obj.get("media")
        payload = media.get("payload") if isinstance(media, dict) else None
        if not payload:
            return Msg("unknown")
        try:
            pcm = base64.b64decode(payload, validate=True)
        except (binascii.Error, ValueError):
            return Msg("unknown")
        return Msg("audio", pcm=pcm, sample_rate=int(media.get("sampleRate") or SAMPLE_RATE), raw=obj)
    if ev in ("clearAudio", "clear"):
        return Msg("clear", raw=obj)
    if ev == "transcript":
        return Msg("transcript", role=obj.get("role"), content=obj.get("content"), raw=obj)
    if ev == "bot_event":
        return Msg("bot_event", name=obj.get("name"), t_ms=obj.get("t_ms"), raw=obj)
    if ev == "test_start":
        return Msg("test_start", server_t_ms=obj.get("server_t_ms"), raw=obj)
    return Msg("unknown")


def start_msg(call_sid: str, stream_sid: str) -> str:
    return json.dumps({"event": "start", "start": {"callSid": call_sid, "streamSid": stream_sid}})


def media_msg(pcm: bytes, sample_rate: int = SAMPLE_RATE) -> str:
    if len(pcm) % 2:
        raise ValueError("L16 PCM must have an even number of bytes")
    return json.dumps({"event": "media", "media": {
        "contentType": "audio/x-l16", "sampleRate": sample_rate,
        "payload": base64.b64encode(pcm).decode()}})


def stop_msg(call_sid: str) -> str:
    return json.dumps({"event": "stop", "stop": {"callSid": call_sid}})
