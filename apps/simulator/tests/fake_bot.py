"""In-process stand-in for the Voicera websocket (browser/vobiz protocol).

Behaviour knobs let tests exercise every verifier branch deterministically.
"""
import asyncio
import base64
import json

import websockets

from apps.simulator import audio

SR = 16000


class FakeBot:
    def __init__(self, speak_ms=3000, interruptible=True, min_interrupt_ms=0,
                 send_clear=True, send_events=True, reply_ms=300):
        self.speak_ms, self.interruptible = speak_ms, interruptible
        self.min_interrupt_ms, self.send_clear = min_interrupt_ms, send_clear
        self.send_events, self.reply_ms = send_events, reply_ms
        self.received_ms = 0.0
        self.got_start = None
        self.url = None
        self._server = None

    async def __aenter__(self):
        self._server = await websockets.serve(self._handler, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/test/agent/fake"
        return self

    async def __aexit__(self, *a):
        self._server.close()
        await self._server.wait_closed()

    async def _send_frames(self, ws, ms):
        for _ in range(ms // 20):
            if self._stop:
                return
            await ws.send(json.dumps({"event": "playAudio", "media": {
                "contentType": "audio/x-l16", "sampleRate": SR,
                "payload": base64.b64encode(audio.tone(20, SR, amp=8000)).decode()}}))
            await asyncio.sleep(0.02)

    async def _ev(self, ws, name):
        if self.send_events:
            await ws.send(json.dumps({"event": "bot_event", "name": name, "t_ms": 0}))

    async def _handler(self, ws):
        first = json.loads(await ws.recv())
        assert first["event"] == "start"
        self.got_start = first["start"]
        self._stop = False
        self._interrupted = False
        await ws.send(json.dumps({"event": "test_start", "server_t_ms": 0.0}))
        speaker = asyncio.create_task(self._speak(ws))
        loud = 0.0
        try:
            async for raw in ws:
                m = json.loads(raw)
                if m.get("event") == "stop":
                    break
                if m.get("event") != "media":
                    continue
                pcm = base64.b64decode(m["media"]["payload"])
                self.received_ms += audio.pcm_ms(pcm, SR)
                loud = loud + audio.pcm_ms(pcm, SR) if not audio.is_silent(pcm) else 0.0
                if (self.interruptible and not self._interrupted and not speaker.done()
                        and loud >= self.min_interrupt_ms):
                    self._interrupted = True
                    self._stop = True
                    if self.send_clear:
                        await ws.send(json.dumps({"event": "clearAudio"}))
                    await self._ev(ws, "interruption")
                    await self._ev(ws, "bot_stopped_speaking")
                    asyncio.create_task(self._reply(ws))
        finally:
            self._stop = True
            speaker.cancel()

    async def _speak(self, ws):
        await self._ev(ws, "bot_started_speaking")
        await self._send_frames(ws, self.speak_ms)
        if not self._stop:
            await self._ev(ws, "bot_stopped_speaking")

    async def _reply(self, ws):
        await asyncio.sleep(0.4)  # LLM+TTS latency; must exceed the verifier merge gap
        self._stop = False
        await ws.send(json.dumps({"event": "transcript", "role": "assistant",
                                  "content": "ज़रूर, मैं लिंक भेजती हूँ।", "timestamp": "t"}))
        await self._send_frames(ws, self.reply_ms)
