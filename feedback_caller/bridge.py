"""One feedback call: NeuraCX WebSocket audio <-> Gemini Live.

NeuraCX sends the callee's audio as PCM16 @ 8 kHz; Gemini Live takes PCM16 @
16 kHz in and returns PCM16 @ 24 kHz. We resample in both directions and pace
the outbound audio to NeuraCX at real time in 1600-byte frames (sending faster
than real time is what made the Voicera bot sound choppy on NeuraCX).

The conversation logic lives entirely in Gemini's system instruction; this
module only moves audio, records what both sides said, and hangs up when the
model calls ``end_call``. It deliberately does not interpret the feedback.
"""

from __future__ import annotations

import asyncio
import audioop  # stdlib until 3.13; the image pins 3.12
import base64
import json
import logging
import time
from dataclasses import dataclass, field

from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai import types

from neuracx import FRAME_BYTES, FRAME_SECONDS, WIRE_RATE, exit_message, media_message

log = logging.getLogger("feedback.bridge")

GEMINI_IN_RATE = 16000
GEMINI_OUT_RATE = 24000

SYSTEM_INSTRUCTION = """You are making a short phone call to someone who, a moment ago, finished a call with our dog-information voice assistant.
Your only job is to collect their feedback about that call.

1. Greet them briefly. Say you are calling from the dog information line about the call they just made, and ask how it was / if they have any feedback.
2. Listen to everything they say without interrupting. If they stop talking, you may ask once: "Anything else you'd like to add?"
3. Thank them for the feedback and say goodbye. Then call the end_call tool.

Rules:
- Keep every sentence short and warm. You are on a phone line.
- Do not analyse, summarise, rate, judge, explain, argue with or answer their feedback, and do not ask follow-up questions about its content.
- Do not answer dog questions or anything else — this call is only for feedback. If asked, politely say they can call the line again.
- If they say they are busy, can't talk, or don't want to give feedback, thank them, say goodbye and call end_call.
- Reply in the language the person speaks; start in English (Indian English)."""

END_CALL = types.FunctionDeclaration(
    name="end_call",
    description="Hang up the phone call. Call this right after you have said goodbye.",
)


@dataclass
class Transcript:
    turns: list[dict] = field(default_factory=list)
    _open: dict[str, list[str]] = field(default_factory=lambda: {"caller": [], "assistant": []})

    def add(self, role: str, text: str) -> None:
        if text:
            self._open[role].append(text)

    def flush(self, role: str) -> None:
        text = "".join(self._open[role]).strip()
        self._open[role] = []
        if text:
            self.turns.append({"role": role, "text": text, "at": time.time()})

    def flush_all(self) -> None:
        # Caller speech precedes the assistant's reply to it.
        self.flush("caller")
        self.flush("assistant")


@dataclass
class CallResult:
    room_id: str | None = None
    neuracx_call_id: str | None = None
    started_at: float | None = None
    ended_at: float | None = None
    end_reason: str | None = None
    transcript: Transcript = field(default_factory=Transcript)
    caller_audio: bytearray = field(default_factory=bytearray)  # PCM16 @ 8 kHz, as received


class FeedbackBridge:
    def __init__(self, ws: WebSocket, *, api_key: str, model: str, voice: str | None, max_seconds: int):
        self.ws = ws
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.voice = voice
        self.max_seconds = max_seconds
        self.result = CallResult()
        self._out = bytearray()  # PCM16 @ 8 kHz waiting to be paced out
        self._in_state = None
        self._out_state = None
        self._last_model_audio = 0.0
        self._end_requested = asyncio.Event()
        self._closed = asyncio.Event()

    # -- NeuraCX handshake -------------------------------------------------

    def _apply_start(self, data: dict) -> None:
        start = data.get("start") or {}
        self.result.room_id = data.get("room_id") or start.get("room_id")
        self.result.neuracx_call_id = str(start.get("call_id") or "") or None
        log.info("NeuraCX start room=%s call_id=%s format=%s",
                 self.result.room_id, self.result.neuracx_call_id, start.get("media_format"))

    # -- tasks ---------------------------------------------------------------

    async def _neuracx_to_gemini(self, session) -> None:
        try:
            while True:
                data = json.loads(await self.ws.receive_text())
                event = data.get("event")
                if event == "media":
                    pcm8 = base64.b64decode((data.get("media") or {}).get("payload") or "")
                    if len(pcm8) % 2:
                        pcm8 = pcm8[:-1]
                    if not pcm8:
                        continue
                    self.result.caller_audio.extend(pcm8)
                    pcm16k, self._in_state = audioop.ratecv(pcm8, 2, 1, WIRE_RATE, GEMINI_IN_RATE, self._in_state)
                    await session.send_realtime_input(
                        audio=types.Blob(data=pcm16k, mime_type=f"audio/pcm;rate={GEMINI_IN_RATE}")
                    )
                elif event == "stop":
                    reason = (data.get("stop") or {}).get("reason")
                    log.info("NeuraCX stop: %s", reason)
                    self.result.end_reason = self.result.end_reason or f"callee/platform ended: {reason}"
                    return
        except WebSocketDisconnect:
            self.result.end_reason = self.result.end_reason or "websocket disconnected"

    async def _gemini_to_buffer(self, session) -> None:
        while True:
            async for msg in session.receive():
                sc = msg.server_content
                if sc:
                    if sc.interrupted:
                        # Callee barged in: drop audio we haven't played yet.
                        self._out.clear()
                        self.result.transcript.flush("assistant")
                    if sc.input_transcription and sc.input_transcription.text:
                        self.result.transcript.add("caller", sc.input_transcription.text)
                    if sc.model_turn:
                        self.result.transcript.flush("caller")
                        for part in sc.model_turn.parts or []:
                            if part.inline_data and part.inline_data.data:
                                pcm8, self._out_state = audioop.ratecv(
                                    part.inline_data.data, 2, 1, GEMINI_OUT_RATE, WIRE_RATE, self._out_state
                                )
                                self._out.extend(pcm8)
                                self._last_model_audio = time.monotonic()
                    if sc.output_transcription and sc.output_transcription.text:
                        self.result.transcript.add("assistant", sc.output_transcription.text)
                    if sc.turn_complete:
                        self.result.transcript.flush_all()
                if msg.tool_call:
                    for fc in msg.tool_call.function_calls or []:
                        log.info("Gemini tool call %s", fc.name)
                        await session.send_tool_response(
                            function_responses=[types.FunctionResponse(id=fc.id, name=fc.name, response={"ok": True})]
                        )
                        if fc.name == "end_call":
                            self.result.end_reason = "assistant ended call after feedback"
                            self._end_requested.set()
                if msg.go_away:
                    log.warning("Gemini go_away: %s", msg.go_away)

    async def _pace_out(self) -> None:
        """Send buffered audio to NeuraCX at real time, one 100 ms frame per tick."""
        next_at = time.monotonic()
        while not self._closed.is_set():
            frame = b""
            if len(self._out) >= FRAME_BYTES:
                frame = bytes(self._out[:FRAME_BYTES])
                del self._out[:FRAME_BYTES]
            elif self._out and time.monotonic() - self._last_model_audio > 0.3:
                # Tail of an utterance: pad to the minimum frame size.
                frame = bytes(self._out) + b"\x00" * (FRAME_BYTES - len(self._out))
                self._out.clear()
            if frame:
                await self.ws.send_text(media_message(frame))
                next_at = max(next_at + FRAME_SECONDS, time.monotonic() - FRAME_SECONDS)
            else:
                next_at = time.monotonic() + 0.02
            await asyncio.sleep(max(0.0, next_at - time.monotonic()))

    async def _hang_up_when_done(self) -> None:
        try:
            await asyncio.wait_for(self._end_requested.wait(), timeout=self.max_seconds)
            # Let the goodbye finish playing before hanging up.
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and (self._out or time.monotonic() - self._last_model_audio < 1.0):
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.6)
        except asyncio.TimeoutError:
            self.result.end_reason = f"max duration {self.max_seconds}s reached"
            log.warning("Feedback call hit max duration; hanging up")
        if self.result.room_id:
            try:
                await self.ws.send_text(exit_message(self.result.room_id, "feedback call complete"))
            except Exception:  # socket may already be gone
                pass

    # -- entry point ---------------------------------------------------------

    async def run(self, start_message: dict) -> CallResult:
        """Run the call; ``start_message`` is NeuraCX's already-received ``start`` event."""
        self._apply_start(start_message)
        self.result.started_at = time.time()

        speech = None
        if self.voice:
            speech = types.SpeechConfig(
                voice_config=types.VoiceConfig(prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=self.voice))
            )
        config = types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            system_instruction=SYSTEM_INSTRUCTION,
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
            tools=[types.Tool(function_declarations=[END_CALL])],
            speech_config=speech,
        )
        async with self.client.aio.live.connect(model=self.model, config=config) as session:
            # Prompt the model to open the conversation as soon as the callee answers.
            await session.send_realtime_input(text="(The person has just picked up the phone.)")
            tasks = [
                asyncio.create_task(self._neuracx_to_gemini(session), name="in"),
                asyncio.create_task(self._gemini_to_buffer(session), name="model"),
                asyncio.create_task(self._pace_out(), name="out"),
                asyncio.create_task(self._hang_up_when_done(), name="hangup"),
            ]
            done, pending = await asyncio.wait(
                [t for t in tasks if t.get_name() in ("in", "hangup", "model")],
                return_when=asyncio.FIRST_COMPLETED,
            )
            for t in done:
                if t.exception():
                    log.error("Task %s failed: %r", t.get_name(), t.exception())
                    self.result.end_reason = self.result.end_reason or f"error: {t.exception()!r}"
            self._closed.set()
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.result.transcript.flush_all()
        self.result.ended_at = time.time()
        try:
            await self.ws.close()
        except Exception:
            pass
        return self.result
