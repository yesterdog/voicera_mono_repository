"""A stand-in for ``/agent/{org}/{agent}`` of a browser-type agent: Pipecat protobuf frames + RTVI.

It behaves like the real agent as seen on a live call: no handshake, a greeting that starts on its
own, audio paced in real time, ``bot-*`` / ``user-*`` RTVI messages, a final ``user-transcription``
after each question, ``bot-output`` for what it said and ``metrics`` with its stage timings.

It builds its frames with Pipecat's own generated classes, so it is an independent check of the
hand-written encoder and decoder in ``apps.loadtest.pipecat_wire``. State is per connection, so
many callers can use it at once. Knobs match ``MockCallee``.
"""
from __future__ import annotations

import asyncio
import json
from typing import Optional

import numpy as np
import websockets
from pipecat.frames.protobufs import frames_pb2

SR = 16000
FRAME_MS = 40            # the real agent sends 40 ms audio frames


def _msg(obj: dict) -> bytes:
    return frames_pb2.Frame(message=frames_pb2.MessageFrame(data=json.dumps({"label": "rtvi-ai", **obj}))).SerializeToString()


def _audio(pcm: bytes) -> bytes:
    return frames_pb2.Frame(audio=frames_pb2.AudioRawFrame(audio=pcm, sample_rate=SR, num_channels=1)).SerializeToString()


def _interruption() -> bytes:
    return frames_pb2.Frame(interruption=frames_pb2.InterruptionFrame()).SerializeToString()


class MockBrowserCallee:
    def __init__(self, *, greeting_ms: int = 400, answer_ms: int = 400, reply_ms: int = 100,
                 penalty_ms: float = 0.0, max_connections: Optional[int] = None,
                 hang_up_after: Optional[int] = None, drop_after: Optional[int] = None,
                 silent_after: Optional[int] = None, load_ms: int = 0, end_of_turn_ms: int = 300,
                 wait_for_start: bool = False, interrupt_first_answer: bool = False,
                 stall_after: Optional[int] = None, deaf_after: Optional[int] = None):
        self.greeting_ms, self.answer_ms, self.reply_ms, self.penalty_ms = greeting_ms, answer_ms, reply_ms, penalty_ms
        self.max_connections = max_connections
        self.hang_up_after, self.drop_after, self.silent_after = hang_up_after, drop_after, silent_after
        self.load_ms, self.end_of_turn_ms = load_ms, end_of_turn_ms
        self.wait_for_start = wait_for_start           # act like a phone agent: silent until a JSON start
        self.interrupt_first_answer = interrupt_first_answer
        self.stall_after = stall_after     # after this many answers: start one, then go silent but stay connected
        self.deaf_after = deaf_after       # after this many answers: hears nothing; says "are you still there?" instead
        self.active = self.peak = self.total = self.rejected = 0
        self.questions_heard = 0
        self.url = ""
        self._server = None

    async def __aenter__(self) -> "MockBrowserCallee":
        self._server = await websockets.serve(self._handler, "127.0.0.1", 0, compression=None, ping_interval=None)
        self.url = f"ws://127.0.0.1:{self._server.sockets[0].getsockname()[1]}/agent/org/mock"
        return self

    async def __aexit__(self, *exc) -> None:
        self._server.close()
        await self._server.wait_closed()

    async def _speak(self, ws, ms: int, text: str, *, timings: bool = False) -> None:
        n = SR * FRAME_MS // 1000
        t = np.arange(n) / SR
        frame = (6000 * np.sin(2 * np.pi * 300 * t)).astype("<i2").tobytes()
        await ws.send(_msg({"type": "bot-tts-started"}))
        if timings:
            await ws.send(_msg({"type": "metrics", "data": {"ttfb": [{"processor": "OpenAILLMService#1", "value": 0.8}]}}))
            await ws.send(_msg({"type": "metrics", "data": {"ttfb": [{"processor": "Maya2NativeTTSService#2", "value": 0.1}]}}))
        await ws.send(_msg({"type": "bot-started-speaking"}))
        await ws.send(_msg({"type": "bot-output", "data": {"text": text, "spoken": False, "spoken_status": "new"}}))
        for _ in range(max(1, ms // FRAME_MS)):
            await ws.send(_audio(frame))
            await asyncio.sleep(FRAME_MS / 1000)          # paced in real time, like the real transport
        await ws.send(_msg({"type": "bot-output", "data": {"text": text, "spoken": True, "spoken_status": "completed"}}))
        await ws.send(_msg({"type": "bot-tts-text", "data": {"text": text}}))
        await ws.send(_msg({"type": "bot-stopped-speaking"}))

    async def _handler(self, ws) -> None:
        self.total += 1
        self.active += 1
        self.peak = max(self.peak, self.active)
        pending: set[asyncio.Task] = set()
        try:
            if self.max_connections is not None and self.active > self.max_connections:
                self.rejected += 1
                await ws.close(1013, "overloaded")
                return
            if self.wait_for_start:
                await ws.recv()                      # a phone agent never speaks first
            if self.load_ms:
                await asyncio.sleep(self.load_ms / 1000)
            await ws.send(_msg({"type": "user-mute-started"}))
            await self._speak(ws, self.greeting_ms, "Hello you are speaking to a voice agent")
            await ws.send(_msg({"type": "user-mute-stopped"}))
            answered = 0
            speaking = False
            silent_ms = 0
            async for raw in ws:
                if isinstance(raw, str):
                    continue
                f = frames_pb2.Frame.FromString(raw)
                if f.WhichOneof("frame") != "audio":
                    continue
                pcm = np.frombuffer(f.audio.audio, dtype="<i2").astype(np.float64)
                loud = pcm.size and np.sqrt(np.mean(pcm ** 2)) > 500
                if loud:
                    if not speaking:
                        speaking = True
                        await ws.send(_msg({"type": "user-started-speaking"}))
                    silent_ms = 0
                elif speaking:
                    silent_ms += 1000 * pcm.size // SR
                    if silent_ms >= self.end_of_turn_ms:
                        speaking, silent_ms = False, 0
                        if self.deaf_after is not None and answered >= self.deaf_after:
                            # no transcript, no model text: the question was lost, and the idle prompt follows
                            task = asyncio.create_task(self._idle_prompt(ws))
                            pending.add(task)
                            task.add_done_callback(pending.discard)
                            continue
                        self.questions_heard += 1
                        answered += 1
                        if self.drop_after is not None and answered > self.drop_after:
                            await ws.close(1011, "Pipeline error")
                            return
                        if self.hang_up_after is not None and answered > self.hang_up_after:
                            await ws.close(1000, "goodbye")
                            return
                        await ws.send(_msg({"type": "user-transcription",
                                            "data": {"text": f"question {answered}", "final": False}}))
                        await ws.send(_msg({"type": "user-transcription",
                                            "data": {"text": f"question {answered}", "final": True}}))
                        await ws.send(_msg({"type": "user-llm-text", "data": {"text": f"question {answered}"}}))
                        await ws.send(_msg({"type": "user-stopped-speaking"}))
                        if self.silent_after is not None and answered > self.silent_after:
                            continue
                        task = asyncio.create_task(self._answer(ws, answered))
                        pending.add(task)
                        task.add_done_callback(pending.discard)
        except websockets.ConnectionClosed:
            pass
        finally:
            for t in pending:
                t.cancel()
            self.active -= 1

    async def _idle_prompt(self, ws) -> None:
        try:
            await asyncio.sleep(self.reply_ms / 1000)
            await self._speak(ws, self.answer_ms, "Are you still there?")
        except (websockets.ConnectionClosed, asyncio.CancelledError):
            pass

    async def _answer(self, ws, n: int) -> None:
        try:
            await ws.send(_msg({"type": "metrics", "data": {"ttfb": [{"processor": "IndicNemotronSTTService#3", "value": 0.4}]}}))
            await asyncio.sleep((self.reply_ms + self.penalty_ms * self.active) / 1000)
            if self.interrupt_first_answer and n == 1:
                await ws.send(_interruption())
            if self.stall_after is not None and n > self.stall_after:
                await ws.send(_msg({"type": "bot-tts-started"}))
                await ws.send(_msg({"type": "bot-started-speaking"}))
                for _ in range(3):
                    await ws.send(_audio(b"\x10\x10" * (SR * FRAME_MS // 1000)))
                await asyncio.sleep(3600)          # hung: no more audio, no stop message, socket stays open
                return
            await self._speak(ws, self.answer_ms, f"Answer {n}", timings=True)
        except (websockets.ConnectionClosed, asyncio.CancelledError):
            pass
