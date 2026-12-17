"""A stand-in callee that serves many callers at once (state is per connection).

It speaks the simulator protocol: ``simulator_start``, a greeting, then it detects the end of
each spoken question (speech followed by silence) and answers it with events, a burst of
audio and a transcript. Knobs let a test make it slow down with load (``penalty_ms`` per open
connection) or refuse callers above a limit, so a load test can be checked against a known
"knee". Run it by hand with ``python -m apps.loadtest.tests.mock_callee --port 8765``.
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import time
from typing import Optional

import numpy as np
import websockets

from apps.simulator import codec

FRAME_MS = 20


class MockCallee:
    def __init__(self, *, wire: str = "mulaw", greeting_ms: int = 400, answer_ms: int = 400,
                 reply_ms: int = 100, penalty_ms: float = 0.0, max_connections: Optional[int] = None,
                 hang_up_after: Optional[int] = None, drop_after: Optional[int] = None,
                 silent_after: Optional[int] = None, handshake_ms: int = 0, token: Optional[str] = None,
                 end_of_turn_ms: int = 300, stats_status: Optional[int] = 200):
        self.wire = wire
        self.sr = 16000 if wire == "l16" else 8000
        self.greeting_ms, self.answer_ms, self.reply_ms = greeting_ms, answer_ms, reply_ms
        self.penalty_ms = penalty_ms
        self.max_connections = max_connections
        self.hang_up_after, self.drop_after, self.silent_after = hang_up_after, drop_after, silent_after
        self.handshake_ms, self.token, self.end_of_turn_ms = handshake_ms, token, end_of_turn_ms
        self.stats_status = stats_status       # HTTP status for GET /simulator/stats; None: not served
        self.active = self.peak = self.total = self.rejected = 0
        self.questions_heard = 0
        self.call_sids: list[str] = []
        self.url = ""
        self._server = None

    async def __aenter__(self) -> "MockCallee":
        self._server = await websockets.serve(self._handler, "127.0.0.1", 0, compression=None,
                                              ping_interval=None, process_request=self._http)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/simulator/agent/org/mock"
        return self

    async def __aexit__(self, *exc) -> None:
        self._server.close()
        await self._server.wait_closed()

    def _http(self, connection, request):
        """Answer ``GET /simulator/stats`` on the same port, like the real runtime."""
        if request.path != "/simulator/stats" or self.stats_status is None:
            return None
        if self.stats_status != 200:
            return connection.respond(self.stats_status, "stats unavailable\n")
        body = {"active_sessions": self.active, "peak_sessions": self.peak, "total_sessions": self.total,
                "cpu_pct": 12.5, "rss_mb": 300.0, "open_fds": 20,
                "loop_lag_ms": {"p50": 1.0, "p99": 3.0, "max": 5.0, "samples": 10}}
        return connection.respond(200, json.dumps(body))

    # ---- wire helpers ----------------------------------------------------
    def _audio(self, pcm: bytes) -> str:
        if self.wire == "mulaw":
            payload, ctype = codec.mulaw_encode(pcm), "audio/x-mulaw"
        else:
            payload, ctype = pcm, "audio/x-l16"
        return json.dumps({"event": "playAudio", "media": {
            "contentType": ctype, "sampleRate": self.sr, "payload": base64.b64encode(payload).decode()}})

    def _tone(self, ms: int) -> list[str]:
        n = int(self.sr * FRAME_MS / 1000)
        t = np.arange(n) / self.sr
        frame = (6000 * np.sin(2 * np.pi * 300 * t)).astype("<i2").tobytes()
        return [self._audio(frame)] * (ms // FRAME_MS)

    @staticmethod
    def _event(name: str, **extra) -> str:
        return json.dumps({"event": "bot_event", "name": name, "t_ms": time.monotonic() * 1000, **extra})

    async def _speak(self, ws, ms: int, text: str, heard: Optional[str] = None) -> None:
        if heard is not None:
            await ws.send(self._event("user_transcript", text=heard))
            await ws.send(json.dumps({"event": "transcript", "role": "user", "content": heard,
                                      "interrupted": False}))
        await ws.send(self._event("bot_started_speaking"))
        for frame in self._tone(ms):          # faster than real time, like real TTS
            await ws.send(frame)
        await asyncio.sleep(ms / 1000)         # ... then it takes that long to play out
        await ws.send(self._event("bot_stopped_speaking"))
        await ws.send(json.dumps({"event": "transcript", "role": "assistant", "content": text,
                                  "interrupted": False}))

    # ---- one connection --------------------------------------------------
    async def _handler(self, ws) -> None:
        self.total += 1
        if self.token is not None and ws.request.headers.get("X-Simulator-Token") != self.token:
            await ws.close(1008, "Invalid simulator token")
            return
        self.active += 1
        self.peak = max(self.peak, self.active)
        pending: set[asyncio.Task] = set()
        try:
            start = json.loads(await ws.recv())
            self.call_sids.append(str((start.get("start") or {}).get("callSid")))
            if self.max_connections is not None and self.active > self.max_connections:
                self.rejected += 1
                await ws.close(1013, "overloaded")
                return
            if self.handshake_ms:
                await asyncio.sleep(self.handshake_ms / 1000)
            await ws.send(json.dumps({"event": "simulator_start", "server_t_ms": time.time() * 1000,
                                      "observer": True, "provider": "vobiz", "codec": self.wire,
                                      "sample_rate": self.sr}))
            if self.greeting_ms:
                await self._speak(ws, self.greeting_ms, "Namaste, how can I help?")
            answered = 0
            heard_speech, silent_ms = False, 0
            async for raw in ws:
                msg = json.loads(raw)
                if msg.get("event") == "stop":
                    break
                if msg.get("event") != "media":
                    continue
                data = base64.b64decode(msg["media"]["payload"])
                pcm = codec.mulaw_decode(data) if self.wire == "mulaw" else data
                loud = np.sqrt(np.mean(np.frombuffer(pcm, dtype="<i2").astype(np.float64) ** 2)) > 500
                if loud:
                    heard_speech, silent_ms = True, 0
                elif heard_speech:
                    silent_ms += FRAME_MS
                    if silent_ms >= self.end_of_turn_ms:
                        heard_speech, silent_ms = False, 0
                        self.questions_heard += 1
                        answered += 1
                        if self.drop_after is not None and answered > self.drop_after:
                            await ws.close(1011, "Pipeline error")
                            return
                        if self.hang_up_after is not None and answered > self.hang_up_after:
                            await ws.close(1000, "goodbye")
                            return
                        if self.silent_after is not None and answered > self.silent_after:
                            continue   # stops answering
                        task = asyncio.create_task(self._answer(ws, answered))
                        pending.add(task)
                        task.add_done_callback(pending.discard)
        except websockets.ConnectionClosed:
            pass
        finally:
            for t in pending:
                t.cancel()
            self.active -= 1

    async def _answer(self, ws, n: int) -> None:
        try:
            await asyncio.sleep((self.reply_ms + self.penalty_ms * self.active) / 1000)
            await self._speak(ws, self.answer_ms, f"Answer {n}", heard=f"question {n}")
        except (websockets.ConnectionClosed, asyncio.CancelledError):
            pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Mock Voicera callee for trying the load test")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--reply-ms", type=int, default=150)
    ap.add_argument("--answer-ms", type=int, default=1500)
    ap.add_argument("--penalty-ms", type=float, default=15.0, help="extra reply delay per open call")
    ap.add_argument("--max-connections", type=int, default=None)
    ns = ap.parse_args()

    async def main() -> None:
        mock = MockCallee(reply_ms=ns.reply_ms, answer_ms=ns.answer_ms, penalty_ms=ns.penalty_ms,
                          max_connections=ns.max_connections)
        server = await websockets.serve(mock._handler, "127.0.0.1", ns.port, compression=None,
                                        ping_interval=None)
        print(f"mock callee ready: ws://127.0.0.1:{ns.port}/simulator/agent/org/mock", flush=True)
        await server.serve_forever()

    asyncio.run(main())
