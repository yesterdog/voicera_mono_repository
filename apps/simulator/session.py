"""A live connection to the Voicera simulator websocket as a (simulated) caller."""
import asyncio
import tempfile
from typing import Callable, List, Optional, Tuple
from urllib.parse import urlsplit, urlunsplit

import websockets

from . import audio, protocol
from .events import Clock
from .playout import UTTERANCE_GAP_MS
from .recorder import RunRecorder

TOKEN_HEADER = "X-Simulator-Token"


class HandshakeError(ConnectionError):
    """The server did not announce (or announced an unexpected) wire format."""


def simulator_url(base: str, org_id: str, agent_id: str) -> str:
    """``http(s)://host`` or ``ws(s)://host`` -> ``ws(s)://host/simulator/agent/{org}/{agent}``."""
    parts = urlsplit(base)
    scheme = {"http": "ws", "https": "wss", "ws": "ws", "wss": "wss"}.get(parts.scheme)
    if scheme is None or not parts.netloc:
        raise ValueError(f"expected an http(s)/ws(s) base URL, got {base!r}")
    return urlunsplit((scheme, parts.netloc, f"/simulator/agent/{org_id}/{agent_id}", "", ""))


class Session:
    def __init__(self, url: str, call_sid: str, stream_sid: str, *, record_dir=None,
                 token: Optional[str] = None, expect_codec: Optional[str] = None,
                 expect_sample_rate: Optional[int] = None, handshake_timeout: float = 5.0,
                 connect_timeout: float = 5.0, keepalive: bool = True,
                 clock: Optional[Clock] = None,
                 tap: Optional[Callable[[str, bytes], None]] = None):
        self.url, self.call_sid, self.stream_sid = url, call_sid, stream_sid
        self.token = token
        self.expect_codec, self.expect_sample_rate = expect_codec, expect_sample_rate
        self.handshake_timeout, self.connect_timeout = handshake_timeout, connect_timeout
        self.keepalive = keepalive
        self.clock = clock or Clock()
        self._tap_fn = tap   # ("agent" | "caller" | "clear", PCM16) for live listening
        self._record_dir = record_dir or tempfile.mkdtemp(prefix="simulator-")
        # set by the handshake
        self.codec: Optional[str] = None
        self.sr: int = 0
        self.provider: Optional[str] = None
        self.recorder: Optional[RunRecorder] = None
        self.events = None
        self.playout = None
        self.transcripts: List[Tuple[float, str, str]] = []
        self.dropped_frames = 0
        self.error: Optional[BaseException] = None
        self.close_info: Optional[Tuple[Optional[int], str]] = None  # set when the server hangs up
        self._ws = None
        self._rx: Optional[asyncio.Task] = None
        self._ka: Optional[asyncio.Task] = None
        self._talking = False

    def _tap(self, kind: str, pcm: bytes) -> None:
        if self._tap_fn is None:
            return
        try:
            self._tap_fn(kind, pcm)
        except Exception:   # watching must never disturb the call
            pass

    def now_ms(self) -> float:
        return self.clock.ms()

    def bot_speech_ms(self) -> float:
        """How long the bot has been mid-utterance (0 if it is not speaking).

        The bot's own ``bot_started_speaking`` / ``bot_stopped_speaking`` events are
        authoritative: real speech has 150-500 ms pauses between phrases that audio
        alone would read as the end of speech. Without those events, fall back to
        audio with phrase pauses bridged.
        """
        started = self.events.find("bot_started_speaking", source="bot")
        stopped = self.events.find("bot_stopped_speaking", source="bot")
        if started or stopped:
            last_start = started[-1].t_ms if started else float("-inf")
            last_stop = stopped[-1].t_ms if stopped else float("-inf")
            return self.now_ms() - last_start if last_start > last_stop else 0.0
        return self.playout.current_run_ms(self.now_ms(), UTTERANCE_GAP_MS)

    async def __aenter__(self):
        headers = {TOKEN_HEADER: self.token} if self.token else None
        try:
            self._ws = await websockets.connect(self.url, open_timeout=self.connect_timeout,
                                                max_size=None, additional_headers=headers)
        except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
            raise ConnectionError(f"cannot connect to {self.url}: {e}") from e
        try:
            await self._ws.send(protocol.start_msg(self.call_sid, self.stream_sid))
            hello = await self._handshake()
        except BaseException:
            await self._ws.close()
            raise
        self.codec, self.sr, self.provider = hello.codec, hello.sample_rate, hello.provider
        self.recorder = RunRecorder(self._record_dir, self.sr)
        self.events, self.playout = self.recorder.events, self.recorder.bot_playout
        self.events.add(self.now_ms(), "bot", "simulator_start", server_t_ms=hello.server_t_ms,
                        provider=self.provider, codec=self.codec, sample_rate=self.sr)
        self._rx = asyncio.create_task(self._receive())
        if self.keepalive:
            self._ka = asyncio.create_task(self._keepalive())
        return self

    async def _handshake(self) -> protocol.Msg:
        async def wait() -> protocol.Msg:
            async for raw in self._ws:
                m = protocol.parse_downlink(raw)
                if m.kind == "simulator_start":
                    return m
            raise HandshakeError("connection closed before simulator_start")

        try:
            hello = await asyncio.wait_for(wait(), self.handshake_timeout)
        except asyncio.TimeoutError as e:
            raise HandshakeError(
                f"no simulator_start within {self.handshake_timeout:.1f}s; is {self.url} a "
                "simulator endpoint?") from e
        if self.expect_codec and hello.codec != self.expect_codec:
            raise HandshakeError(
                f"codec mismatch: expected {self.expect_codec}, server announced {hello.codec}")
        if self.expect_sample_rate and hello.sample_rate != self.expect_sample_rate:
            raise HandshakeError(f"sample rate mismatch: expected {self.expect_sample_rate}, "
                                 f"server announced {hello.sample_rate}")
        return hello

    async def _keepalive(self):
        """Stream silence in real time whenever the caller is not talking.

        A phone line never goes quiet on the wire: the agent's VAD needs the trailing
        silence to decide the caller has finished, and idle-audio watchdogs expect frames.
        """
        frame = protocol.media_msg(audio.silence(20, self.sr), codec=self.codec, sample_rate=self.sr)
        next_t = self.now_ms()
        try:
            while True:
                next_t += 20
                wait = (next_t - self.now_ms()) / 1000
                if wait > 0:
                    await asyncio.sleep(wait)
                else:
                    next_t = self.now_ms()  # fell behind; do not burst to catch up
                if not self._talking:
                    await self._ws.send(frame)
        except asyncio.CancelledError:
            raise
        except Exception:
            return  # connection gone; the receive loop reports it

    async def __aexit__(self, *exc):
        if self._ka:
            self._ka.cancel()
            try:
                await self._ka
            except (asyncio.CancelledError, Exception):
                pass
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
        self.recorder.finalize(self.now_ms(), {
            "url": self.url, "call_sid": self.call_sid, "provider": self.provider,
            "codec": self.codec, "dropped_frames": self.dropped_frames})

    async def _receive(self):
        try:
            async for raw in self._ws:
                t = self.now_ms()
                m = protocol.parse_downlink(raw)
                if m.kind == "audio":
                    if m.sample_rate != self.sr or m.codec != self.codec:
                        # wire format changed mid-call: never feed mismatched audio to the analysis
                        self.dropped_frames += 1
                        self.events.add(t, "testbot", "wire_format_mismatch",
                                        codec=m.codec, sample_rate=m.sample_rate)
                        continue
                    self.recorder.bot_audio(t, m.pcm)
                    self._tap("agent", m.pcm)
                elif m.kind == "clear":
                    self.recorder.clear(t)
                    self._tap("clear", b"")
                    self.events.add(t, "bot", "clear_received")
                elif m.kind == "transcript":
                    self.transcripts.append((t, m.role, m.content))
                    self.events.add(t, "bot", "transcript", role=m.role, content=m.content)
                elif m.kind == "bot_event":
                    extra = {k: v for k, v in (m.raw or {}).items()
                             if k not in ("event", "name", "t_ms")}
                    self.events.add(t, "bot", m.name, server_t_ms=m.t_ms, **extra)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # connection dropped etc.; surfaced via .error
            self.error = e
        finally:
            if self._ws is not None and self._ws.close_code is not None:
                self.close_info = (self._ws.close_code, self._ws.close_reason or "")
            elif self.error is not None:
                self.close_info = (None, str(self.error))

    async def wait_for(self, pred: Callable[[], object], timeout: float = 5.0, poll: float = 0.01):
        """Poll ``pred`` until truthy. Raises ``TimeoutError``, or ``ConnectionError`` as soon
        as the server has hung up while the condition is still unmet."""
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            val = pred()
            if val:
                return val
            if self.close_info is not None:
                code, reason = self.close_info
                raise ConnectionError(
                    f"server closed the connection (code {code}: {reason or 'no reason'}) "
                    "before the condition was met")
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError("condition not met within %.1fs" % timeout)
            await asyncio.sleep(poll)

    async def send_audio(self, pcm: bytes, label: str = "") -> float:
        """Send PCM (at ``self.sr``) paced in real time. Returns the start timestamp (ms)."""
        if len(pcm) % 2:
            raise ValueError("L16 PCM must have an even number of bytes")
        start = self.now_ms()
        self.events.add(start, "testbot", "testbot_audio_start", label=label)
        self._talking = True
        try:
            for i, c in enumerate(audio.chunk(pcm, self.sr, 20)):
                wait = (start + i * 20 - self.now_ms()) / 1000
                if wait > 0:
                    await asyncio.sleep(wait)
                t = self.now_ms()
                await self._ws.send(protocol.media_msg(c, codec=self.codec, sample_rate=self.sr))
                self.recorder.testbot_audio(t, c)
                self._tap("caller", c)
            wait = (start + audio.pcm_ms(pcm, self.sr) - self.now_ms()) / 1000
            if wait > 0:
                await asyncio.sleep(wait)
        finally:
            self._talking = False
        self.events.add(self.now_ms(), "testbot", "testbot_audio_end", label=label)
        return start
