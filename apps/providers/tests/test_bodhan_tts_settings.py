"""Bodhan TTS tells Pipecat its model, voice and language; what it sends to Bodhan is unchanged."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from pipecat.frames.frames import MetricsFrame, TTSAudioRawFrame
from pipecat.services.settings import is_given

from apps.providers.adapters.bodhan.tts import BodhanTTSService

# The ``instructions`` the adapter has always posted for these arguments (captured
# from the code before the settings change).
FROZEN_INSTRUCTIONS = '{"language":"hi","style":"default","pace":"moderate"}'


def _service(**kw) -> BodhanTTSService:
    return BodhanTTSService(api_key="test-key", model="IndicSpeak-v2", voice="amit", language="hi", **kw)


def _wav(pcm: bytes = b"\x01\x00\x02\x00") -> bytes:
    import struct

    fmt = struct.pack("<HHIIHH", 1, 1, 24000, 48000, 2, 16)
    return b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " + struct.pack("<I", 16) + fmt + b"data" + struct.pack("<I", len(pcm)) + pcm


class _FakeResponse:
    status_code = 200

    async def iter_bytes(self, size):
        yield _wav()


def _capture_requests(svc: BodhanTTSService) -> list[dict]:
    sent: list[dict] = []

    @asynccontextmanager
    async def create(**body):
        sent.append(body)
        yield _FakeResponse()

    svc._client = type(
        "C", (), {"audio": type("A", (), {"speech": type("S", (), {"with_streaming_response": type("W", (), {"create": staticmethod(create)})})})}
    )()
    return sent


def test_pipecat_is_told_the_model_voice_and_language() -> None:
    svc = _service()
    for field in ("model", "voice", "language"):
        assert is_given(getattr(svc._settings, field)), field  # no more "NOT_GIVEN" warning
    assert svc._settings.model == "IndicSpeak-v2"
    assert svc._settings.voice == "amit"
    assert svc._settings.language == "hi"


def test_the_tts_usage_line_carries_the_model() -> None:
    svc = _service()
    frames: list = []
    svc.push_frame = AsyncMock(side_effect=lambda frame, *a, **k: frames.append(frame))  # type: ignore[method-assign]
    with patch.object(BodhanTTSService, "usage_metrics_enabled", True):  # as when PipelineParams asks for it
        asyncio.run(svc.start_tts_usage_metrics("hello"))
    usage = [f for f in frames if isinstance(f, MetricsFrame)][0].data[0]
    assert usage.model == "IndicSpeak-v2"
    assert usage.value == 5


def test_the_request_sent_to_bodhan_is_unchanged() -> None:
    svc = _service()
    sent = _capture_requests(svc)

    async def run() -> list:
        return [f async for f in svc.run_tts("नमस्ते दुनिया", "ctx-1")]

    frames = asyncio.run(run())
    assert any(isinstance(f, TTSAudioRawFrame) for f in frames)
    assert len(sent) == 1
    body = sent[0]
    assert set(body) == {"model", "input", "voice", "instructions"}
    assert body["model"] == "IndicSpeak-v2" and body["voice"] == "amit" and body["input"] == "नमस्ते दुनिया"
    assert body["instructions"] == svc._instructions
    assert body == svc._request_params("नमस्ते दुनिया")
    # frozen copy of the exact body the adapter produced before this change
    assert body["instructions"] == FROZEN_INSTRUCTIONS

