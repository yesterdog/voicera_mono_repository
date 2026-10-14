"""In-process stand-in for the Voicera simulator websocket.

Speaks the Plivo/Vobiz JSON protocol (mu-law 8 kHz or L16 16 kHz) and announces
it with a ``simulator_start`` handshake, like ``/simulator/agent/...``. Behaviour
knobs let tests exercise every verdict branch deterministically.
"""
import asyncio
import base64
import json

import websockets

from apps.simulator import audio, codec


class FakeBot:
    def __init__(self, speak_ms=3000, interruptible=True, min_interrupt_ms=0,
                 send_clear=True, send_events=True, reply_ms=300,
                 wire="mulaw", sample_rate=None, handshake=True, announce=None,
                 pause_ms=0, phrase_ms=0, close_after_handshake=None, extra_events=(),
                 transcript_after_audio=False, answer_ms=0, burst_reply=False, repeat_answers=False,
                 hang_up_at_answer=0):
        self.speak_ms, self.interruptible = speak_ms, interruptible
        self.min_interrupt_ms, self.send_clear = min_interrupt_ms, send_clear
        self.send_events, self.reply_ms = send_events, reply_ms
        self.wire = wire
        self.sr = sample_rate or (16000 if wire == "l16" else 8000)
        self.handshake = handshake
        self.announce = announce  # override the announced wire format (mismatch tests)
        self.pause_ms, self.phrase_ms = pause_ms, phrase_ms  # natural phrase pauses inside one utterance
        self.close_after_handshake = close_after_handshake  # (code, reason)
        self.transcript_after_audio = transcript_after_audio  # real turns report text when they end
        self.repeat_answers = repeat_answers   # answer every caller turn, not only the first
        self.burst_reply = burst_reply  # the reply is delivered faster than real time, as real TTS is
        self.hang_up_at_answer = hang_up_at_answer   # if >0: hang up instead of giving this answer (1 = the first)
        self.answers = 0              # answers given (or refused by hanging up) so far
        self.answer_ms = answer_ms    # if >0: a caller who speaks after the greeting ended gets a long answer
        self.extra_events = list(extra_events)  # raw bot_event payloads sent after the handshake
        self.received_ms = 0.0        # non-silent caller audio only
        self.received_total_ms = 0.0  # everything, including keepalive silence
        self.got_start = None
        self.closed = False
        self.headers = None
        self.url = None
        self._server = None

    async def __aenter__(self):
        self._server = await websockets.serve(self._handler, "127.0.0.1", 0)
        port = self._server.sockets[0].getsockname()[1]
        self.url = f"ws://127.0.0.1:{port}/simulator/agent/org/fake"
        return self

    async def __aexit__(self, *a):
        self._server.close()
        await self._server.wait_closed()

    # ---- wire helpers -------------------------------------------------
    def _audio_msg(self, pcm: bytes) -> str:
        if self.wire == "mulaw":
            payload, ctype = codec.mulaw_encode(pcm), "audio/x-mulaw"
        else:
            payload, ctype = pcm, "audio/x-l16"
        return json.dumps({"event": "playAudio", "media": {
            "contentType": ctype, "sampleRate": self.sr,
            "payload": base64.b64encode(payload).decode()}, "streamId": "s"})

    def _decode_uplink(self, media: dict) -> bytes:
        raw = base64.b64decode(media["payload"])
        return codec.mulaw_decode(raw) if media.get("contentType") == "audio/x-mulaw" else raw

    async def _send_frames(self, ws, ms, burst=False):
        sent_in_phrase = 0
        for _ in range(ms // 20):
            if self._stop:
                return
            if self.pause_ms and self.phrase_ms and sent_in_phrase >= self.phrase_ms:
                await asyncio.sleep(self.pause_ms / 1000)   # silence between phrases
                sent_in_phrase = 0
                continue
            await ws.send(self._audio_msg(audio.tone(20, self.sr, amp=8000)))
            if not burst:
                await asyncio.sleep(0.02)
            sent_in_phrase += 20

    async def _ev(self, ws, name):
        if self.send_events:
            await ws.send(json.dumps({"event": "bot_event", "name": name, "t_ms": 0}))

    # ---- session ------------------------------------------------------
    async def _handler(self, ws):
        self.headers = dict(ws.request.headers)
        first = json.loads(await ws.recv())
        assert first["event"] == "start"
        self.got_start = first["start"]
        self._stop = False
        self._interrupted = False
        self._answered = False
        self._answer_speaking = False
        if self.handshake:
            hello = {"event": "simulator_start", "server_t_ms": 0.0, "observer": True,
                     "provider": "vobiz", "codec": self.wire, "sample_rate": self.sr}
            hello.update(self.announce or {})
            await ws.send(json.dumps(hello))
        if self.close_after_handshake:
            code, reason = self.close_after_handshake
            await ws.close(code=code, reason=reason)
            return
        for extra in self.extra_events:
            await ws.send(json.dumps({"event": "bot_event", "t_ms": 1.0, **extra}))
        speaker = asyncio.create_task(self._speak(ws))
        loud = 0.0
        run_counts = True
        try:
            async for raw in ws:
                m = json.loads(raw)
                if m.get("event") == "stop":
                    break
                if m.get("event") != "media":
                    continue
                pcm = self._decode_uplink(m["media"])
                ms = audio.pcm_ms(pcm, self.sr)
                self.received_total_ms += ms
                if not audio.is_silent(pcm):
                    self.received_ms += ms
                was_quiet = loud == 0.0
                loud = loud + ms if not audio.is_silent(pcm) else 0.0
                if loud and was_quiet:     # a new burst of caller speech: could it interrupt the answer?
                    run_counts = (not self._answered) or self._answer_speaking
                if not loud:
                    run_counts = True
                if (self.answer_ms and speaker.done() and not self._answered and loud > 0):
                    self.answers += 1
                    if self.hang_up_at_answer and self.answers == self.hang_up_at_answer:
                        await ws.close()
                        break
                    self._answered = True
                    run_counts = False       # the rest of this utterance is what the answer is for
                    speaker = asyncio.create_task(self._answer(ws))
                elif (self.interruptible and not self._interrupted and not speaker.done()
                        and run_counts and (not self._answered or self._answer_speaking)
                        and loud > 0 and loud >= self.min_interrupt_ms):  # silence never interrupts
                    self._interrupted = True
                    self._stop = True
                    if self.send_clear:
                        await ws.send(json.dumps({"event": "clearAudio", "streamId": "s"}))
                    await self._ev(ws, "interruption")
                    await self._ev(ws, "bot_stopped_speaking")
                    run_counts = False       # the rest of this burst is what the reply answers
                    speaker = asyncio.create_task(self._reply(ws))   # a reply can itself be interrupted
        finally:
            self._stop = True
            self.closed = True
            speaker.cancel()

    async def _speak(self, ws):
        await self._ev(ws, "bot_started_speaking")
        await self._send_frames(ws, self.speak_ms)
        if not self._stop:
            await self._ev(ws, "bot_stopped_speaking")

    async def _answer(self, ws):
        await asyncio.sleep(0.5)
        await self._ev(ws, "bot_started_speaking")
        self._answer_speaking = True
        await self._send_frames(ws, self.answer_ms, burst=self.burst_reply)
        if not self._stop:
            await self._ev(ws, "bot_stopped_speaking")
        if self.repeat_answers:
            self._answered, self._answer_speaking = False, False   # ready to answer the next caller turn

    async def _reply(self, ws):
        await asyncio.sleep(0.8)  # STT+LLM+TTS latency; realistic replies start later than
                                   # UTTERANCE_GAP_MS, which the no-signal verdict relies on
        self._stop = False
        self._interrupted = False     # the reply is a new turn that can be interrupted in its turn
        transcript = json.dumps({"event": "transcript", "role": "assistant",
                                 "content": "ज़रूर, मैं लिंक भेजती हूँ।", "timestamp": "t",
                                 "interrupted": False})
        if not self.transcript_after_audio:
            await ws.send(transcript)
        await self._ev(ws, "bot_started_speaking")
        await self._send_frames(ws, self.reply_ms, burst=self.burst_reply)
        await self._ev(ws, "bot_stopped_speaking")
        if self.transcript_after_audio:
            await ws.send(transcript)
