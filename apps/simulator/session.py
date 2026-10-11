"""A live connection to the Voicera websocket as a (simulated) caller."""
import asyncio
import tempfile
from pathlib import Path
from typing import Callable, List, Optional, Tuple

import websockets

from . import audio, protocol
from .events import Clock
from .recorder import RunRecorder


class Session:
    def __init__(self, url: str, call_sid: str, stream_sid: str, record_dir=None,
                 sample_rate: int = 16000, connect_timeout: float = 5.0, clock: Optional[Clock] = None):
        self.url, self.call_sid, self.stream_sid = url, call_sid, stream_sid
        self.sr = sample_rate
        self.connect_timeout = connect_timeout
        self.clock = clock or Clock()
        self.recorder = RunRecorder(record_dir or tempfile.mkdtemp(prefix="testbot-"), sample_rate)
        self.events = self.recorder.events
        self.playout = self.recorder.bot_playout
        self.transcripts: List[Tuple[float, str, str]] = []
        self.test_start_received = False
        self.error: Optional[BaseException] = None
        self._ws = None
        self._rx: Optional[asyncio.Task] = None

    def now_ms(self) -> float:
        return self.clock.ms()

    def bot_speech_ms(self) -> float:
        return self.playout.current_run_ms(self.now_ms())

    async def __aenter__(self):
        try:
            self._ws = await websockets.connect(self.url, open_timeout=self.connect_timeout,
                                                max_size=None)
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
            raise ConnectionError(f"cannot connect to {self.url}: {e}") from e
        await self._ws.send(protocol.start_msg(self.call_sid, self.stream_sid))
        self._rx = asyncio.create_task(self._receive())
        return self

    async def __aexit__(self, *exc):
        try:
            await self._ws.send(protocol.stop_msg(self.call_sid))
        except Exception:
            pass
        try:
            await self._ws.close()
        except Exception:
            pass
        if self._rx:
            self._rx.cancel()
            try:
                await self._rx
            except (asyncio.CancelledError, Exception):
                pass
        self.recorder.finalize(self.now_ms(), {"url": self.url, "call_sid": self.call_sid})

    async def _receive(self):
        try:
            async for raw in self._ws:
                t = self.now_ms()
                m = protocol.parse_downlink(raw)
                if m.kind == "audio":
                    self.recorder.bot_audio(t, m.pcm)
                elif m.kind == "clear":
                    self.recorder.clear(t)
                    self.events.add(t, "bot", "clear_received")
                elif m.kind == "transcript":
                    self.transcripts.append((t, m.role, m.content))
                    self.events.add(t, "bot", "transcript", role=m.role, content=m.content)
                elif m.kind == "bot_event":
                    self.events.add(t, "bot", m.name, server_t_ms=m.t_ms)
                elif m.kind == "test_start":
                    self.test_start_received = True
                    self.events.add(t, "bot", "test_start", server_t_ms=m.server_t_ms)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # connection dropped etc.; surfaced via .error
            self.error = e

    async def wait_for(self, pred: Callable[[], object], timeout: float = 5.0, poll: float = 0.01):
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            val = pred()
            if val:
                return val
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("condition not met within %.1fs" % timeout)
            await asyncio.sleep(poll)

    async def send_audio(self, pcm: bytes, label: str = "") -> float:
        """Send audio paced in real time. Returns the start timestamp (ms)."""
        start = self.now_ms()
        self.events.add(start, "testbot", "testbot_audio_start", label=label)
        for i, c in enumerate(audio.chunk(pcm, self.sr, 20)):
            wait = (start + i * 20 - self.now_ms()) / 1000
            if wait > 0:
                await asyncio.sleep(wait)
            t = self.now_ms()
            await self._ws.send(protocol.media_msg(c, self.sr))
            self.recorder.testbot_audio(t, c)
        wait = (start + audio.pcm_ms(pcm, self.sr) - self.now_ms()) / 1000
        if wait > 0:
            await asyncio.sleep(wait)
        self.events.add(self.now_ms(), "testbot", "testbot_audio_end", label=label)
        return start
