"""Publishing a call as it happens: events, transcripts and audio, each once."""
import asyncio
from typing import Any, Callable, Dict, List, Optional

from .channel import CommandChannel
from .record import TIMELINE_EVENTS, r, row
from .session import Session

MAX_AUDIO_CHUNK_BYTES = 3200   # 100 ms of 16 kHz PCM16; the unit of live audio
PUMP_INTERVAL_S = 0.1


class LivePump:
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
            if e.name in TIMELINE_EVENTS and id(e) not in self._events:
                self._events.add(id(e))
                await self._safely(self.channel.publish({"type": "event", **row(e)}))
        while self._transcripts < len(self.s.transcripts):
            t, role, content = self.s.transcripts[self._transcripts]
            self._transcripts += 1
            await self._safely(self.channel.publish(
                {"type": "transcript", "t_ms": r(t), "role": role, "content": content}))
        batch, self._buffer = self._buffer, []
        for kind, pcm in merge(batch):
            await self._safely(self._audio(kind, pcm))


def merge(frames: List[tuple]) -> List[tuple]:
    """Join consecutive 20 ms frames of one side into chunks of at most MAX_AUDIO_CHUNK_BYTES."""
    out: List[tuple] = []
    for kind, pcm in frames:
        if out and kind != "clear" and out[-1][0] == kind and len(out[-1][1]) + len(pcm) <= MAX_AUDIO_CHUNK_BYTES:
            out[-1] = (kind, out[-1][1] + pcm)
        else:
            out.append((kind, pcm))
    return out
