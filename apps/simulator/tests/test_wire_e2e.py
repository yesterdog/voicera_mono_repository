"""Wire-level end-to-end: ``Session`` <-> the REAL simulator route <-> the REAL
Pipecat FastAPI transport, Vobiz/Plivo serializer and event observer.

Only STT/LLM/TTS are replaced by a scripted bot, so no provider credentials are
needed. This is what proves the testbot's protocol assumptions (``playAudio`` /
``clearAudio`` framing, mu-law and L16 codecs, the interruption signal) against
the actual serializers rather than against our own fake.
"""
import asyncio
import json
import threading
import time
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("pipecat")
import uvicorn  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from pipecat.frames.frames import (  # noqa: E402
    InputAudioRawFrame,
    StartFrame,
    TTSAudioRawFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
)
from pipecat.pipeline.pipeline import Pipeline  # noqa: E402
from pipecat.pipeline.worker import PipelineParams, PipelineWorker  # noqa: E402
from pipecat.processors.frame_processor import FrameProcessor  # noqa: E402
from pipecat.transports.websocket.fastapi import (  # noqa: E402
    FastAPIWebsocketParams,
    FastAPIWebsocketTransport,
)
from pipecat.workers.runner import WorkerRunner  # noqa: E402

from apps.runtime.routes import simulator as route  # noqa: E402
from apps.runtime.services.pipecat.simulator_events import register_simulator_events  # noqa: E402
from apps.simulator import audio  # noqa: E402
from apps.simulator.session import Session  # noqa: E402
from apps.simulator.tests.helpers import run  # noqa: E402
from apps.simulator.verifier import verify_backchannel, verify_barge_in  # noqa: E402
from apps.telephony.serializers import create_frame_serializer  # noqa: E402


class ScriptedBot(FrameProcessor):
    """Stands in for STT -> LLM -> TTS.

    Pushes TTS audio far faster than real time (as a real TTS does), and when the
    caller talks over it for ``loud_ms`` it raises a real ``InterruptionFrame``.
    """

    def __init__(self, sample_rate: int, speak_ms: int = 4000, loud_ms: int = 150):
        super().__init__()
        self._sr, self._speak_ms, self._loud_ms = sample_rate, speak_ms, loud_ms
        self._speaking = False
        self._loud = 0.0

    async def _say(self, ms: int) -> None:
        self._speaking = True
        await self.push_frame(TTSStartedFrame())
        for _ in range(ms // 20):
            await self.push_frame(
                TTSAudioRawFrame(audio.tone(20, self._sr, amp=8000), self._sr, 1)
            )
        await self.push_frame(TTSStoppedFrame())

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, StartFrame):
            await self.push_frame(frame, direction)
            await self._say(self._speak_ms)
            return
        if isinstance(frame, InputAudioRawFrame) and self._speaking:
            self._loud = 0.0 if audio.is_silent(frame.audio) else self._loud + audio.pcm_ms(
                frame.audio, frame.sample_rate
            )
            if self._loud >= self._loud_ms:
                self._speaking = False
                await self.broadcast_interruption()
                self.create_task(self._reply())
        await self.push_frame(frame, direction)

    async def _reply(self) -> None:
        await asyncio.sleep(0.5)
        await self._say(400)


def scripted_pipeline(loud_ms: int):
    async def run_scripted(websocket, *, provider, stream_sid, call_sid, sample_rate,
                           event_sink, **_):
        serializer = create_frame_serializer(
            provider, stream_sid=stream_sid, call_sid=call_sid, sample_rate=sample_rate,
            websocket=websocket,
        )
        transport = FastAPIWebsocketTransport(
            websocket=websocket,
            params=FastAPIWebsocketParams(
                audio_in_enabled=True, audio_out_enabled=True,
                add_wav_header=False, serializer=serializer,
            ),
        )
        worker = PipelineWorker(
            Pipeline([transport.input(), ScriptedBot(sample_rate, loud_ms=loud_ms),
                      transport.output()]),
            params=PipelineParams(audio_in_sample_rate=sample_rate,
                                  audio_out_sample_rate=sample_rate),
            idle_timeout_secs=None,
            enable_rtvi=False,
        )
        register_simulator_events(worker, event_sink)

        @transport.event_handler("on_client_disconnected")
        async def _bye(_t, _c):
            await worker.cancel()

        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()

    return run_scripted


@pytest.fixture
def live_server(monkeypatch):
    """The real simulator router on a real socket, scripted pipeline behind it."""
    backend = AsyncMock()
    backend.get_agent.return_value = {
        "agent_id": "a1", "agent_category": "telephony", "telephony": {"provider": "vobiz"},
    }
    monkeypatch.setattr(route, "backend_client", backend)
    monkeypatch.setenv("SIMULATOR_ENABLED", "1")
    monkeypatch.delenv("SIMULATOR_TOKEN", raising=False)

    started = {}

    def start(sample_rate: int, loud_ms: int = 150):
        monkeypatch.setenv("SAMPLE_RATE", str(sample_rate))
        monkeypatch.setattr(route, "run_telephony_bot", scripted_pipeline(loud_ms))
        app = FastAPI()
        app.include_router(route.router)
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0,
                                               log_level="warning", ws="websockets"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        deadline = time.time() + 10
        while not server.started and time.time() < deadline:
            time.sleep(0.02)
        assert server.started, "uvicorn did not start"
        port = server.servers[0].sockets[0].getsockname()[1]
        started.update(server=server, thread=thread)
        return f"ws://127.0.0.1:{port}/simulator/agent/org1/a1"

    yield start
    if started:
        started["server"].should_exit = True
        started["thread"].join(timeout=10)


WIRES = [("mulaw", 8000), ("l16", 16000)]


@pytest.mark.parametrize("codec,rate", WIRES)
def test_handshake_announces_what_the_real_serializer_sends(live_server, tmp_path, codec, rate):
    url = live_server(rate)

    async def go():
        async with Session(url, "call-1", "stream-1", record_dir=tmp_path) as s:
            await s.wait_for(lambda: s.bot_speech_ms() > 200, timeout=8)
            return s.codec, s.sr, s.provider, s.dropped_frames
    got_codec, got_rate, provider, dropped = run(go())
    assert (got_codec, got_rate, provider) == (codec, rate, "vobiz")
    assert dropped == 0  # every real frame matched the announced format


@pytest.mark.parametrize("codec,rate", WIRES)
def test_barge_in_is_verified_against_the_real_pipeline(live_server, tmp_path, codec, rate):
    url = live_server(rate)

    async def go():
        async with Session(url, "c", "s", record_dir=tmp_path) as s:
            await s.wait_for(lambda: s.bot_speech_ms() >= 600, timeout=8)
            fire = await s.send_audio(audio.tone(400, s.sr, amp=9000), label="barge_in")
            await s.wait_for(lambda: s.events.first("interruption", after_ms=fire), timeout=5)
            # the bot talks again after the cut: that is its reply to the interruption
            await asyncio.sleep(1.2)
            reply = [iv for iv in s.playout.speech_intervals() if iv[0] > fire + 300]
            verdict = verify_barge_in(
                fire, s.playout, s.events, next_reply_ok=bool(reply),
                stop_window_ms=2000, observed_until_ms=s.now_ms(),
            )
            return verdict, s
    verdict, s = run(go())
    assert verdict.status == "pass", verdict.to_dict()
    assert verdict.stop_latency_ms < 1500
    # all three independent pieces of evidence exist
    assert s.events.first("clear_received") is not None              # real clearAudio
    assert s.events.first("interruption", source="bot") is not None  # real InterruptionFrame
    assert s.events.first("bot_started_speaking") is not None
    assert (tmp_path / "bot.wav").exists()


def test_short_backchannel_does_not_interrupt_the_real_pipeline(live_server, tmp_path):
    url = live_server(8000, loud_ms=300)  # bot ignores caller audio shorter than 300 ms

    async def go():
        async with Session(url, "c", "s", record_dir=tmp_path) as s:
            await s.wait_for(lambda: s.bot_speech_ms() >= 600, timeout=8)
            fire = await s.send_audio(audio.tone(100, s.sr, amp=9000), label="hmm")
            await asyncio.sleep(1.0)
            return verify_backchannel(fire, s.playout, s.events), s
    verdict, s = run(go())
    assert verdict.status == "pass", verdict.to_dict()
    assert s.events.first("clear_received") is None
