"""VoiceLink WebSocket frame serializer (requires pipecat).

Import from this module explicitly so nothing pulls in pipecat at package
import time::

    from apps.telephony.providers.voicelink.serializers import VoiceLinkFrameSerializer

The INBOUND direction below is confirmed against a real captured call
(``apps/telephony/scripts/voicelink_capture.py``, 2026-09-23, 1790 frames,
37s, DID 919429397693). That capture is the source of truth — not any
third-party reference implementation. An earlier draft of this file
followed a different product's VoiceLink integration
(github.com/Harddiikk/dograh-voicelink-plugin) and got two things wrong
that the real capture caught: it assumed a ``connected`` preamble VoiceLink
does not send, and it assumed consistent JSON key casing, which VoiceLink
does not have. Do not consult that repo again for protocol questions —
build from captures.

Real start frame (verbatim, frame #1, sequence_number 0 — no ``connected``
preamble)::

    {"event": "start", "sequence_number": 0,
     "stream_sid": "stream_e3c49c6e-...", "timestamp": "...",
     "start": {"stream_sid": "stream_e3c49c6e-...",
               "call_sid": "e3c49c6e-...", "account_sid": "3561",
               "from": "9821444300", "to": "919429397693",
               "custom_parameters": {...},
               "media_format": {"encoding": "audio/alaw", "sample_rate": "8000"}}}

Real media frame (1788 of 1790 frames; every one exactly 160 bytes decoded
= 20ms of A-law @ 8kHz, no variation)::

    {"event": "media", "sequenceNumber": "1", "streamSid": "stream_e3c49c6e-...",
     "media": {"track": "inbound", "chunk": "1", "timestamp": "...",
               "payload": "<base64 A-law, 160 bytes decoded>"}}

Real stop frame — note it mixes both casings in the same object
(``accountSid`` next to ``call_sid``)::

    {"event": "stop", "sequenceNumber": "1789", "streamSid": "stream_e3c49c6e-...",
     "stop": {"accountSid": "1", "call_sid": "e3c49c6e-...", "timestamp": "..."}}

Casing is inconsistent BETWEEN frame types (``start`` is snake_case
throughout; ``media``/``stop`` are camelCase at the top level) and even
WITHIN one frame (``stop``). This serializer only ever reads ``event`` and
``media.payload`` from inbound JSON — both are casing-invariant — so it
doesn't need defensive key-picking itself, but any code elsewhere that
reads ``streamSid``/``stream_sid`` or ``callSid``/``call_sid`` must check
both spellings; see the fallback lists this added to in
``apps/runtime/routes/agent.py``. Also note ``sample_rate``, ``chunk`` and
``sequenceNumber`` are all STRINGS on the wire, not ints.

No ``connected`` preamble: VoiceLink's ``start`` is the first frame. The
runtime's default ``PreamblePolicy`` (no skip events) is correct as-is —
see ``apps/runtime/services/agent_routing.py``. Do not add a
``skip_events={"connected"}`` entry for ``voicelink``; an earlier draft did,
by analogy with NeuraCX, and it was wrong.

Codec: G.711 A-law (``audio/alaw``) @ 8kHz, confirmed both from VoiceLink's
own docs (https://app.voicelink.co.in/documentation/websocket-events/) and
the real capture. NOT mu-law.

OUTBOUND remains UNVERIFIED — no real audio has been sent to VoiceLink yet.
This follows VoiceLink's own documented example for outbound ``media``
(bare envelope, no ``stream_sid`` — unlike the inbound ``media`` frame's
top-level ``streamSid``)::

    {"event": "media", "media": {"payload": "<base64 A-law>"}}

and for the barge-in ``clear`` event, which VoiceLink's own docs example
does include a stream id for::

    {"event": "clear", "stream_sid": "<stream sid>"}

Confirm both against a real outbound exchange before trusting them.

No minimum outbound payload size is documented, and every observed
inbound chunk was a fixed 160 bytes (20ms) with no buffering on VoiceLink's
side — the opposite of NeuraCX, which silently drops frames under 1600 raw
bytes (see ``providers/neuracx/serializers.py``). This serializer does not
buffer outbound audio. If a real outbound exchange shows VoiceLink
rejecting small frames, add the same buffering pattern NeuraCX uses.

``VOICELINK_INBOUND_GAIN`` (default ``1.0``, i.e. off) optionally boosts
decoded inbound PCM before it reaches the pipeline. The first real capture
came back almost entirely silent (1783 of 1788 frames pure A-law silence,
RMS 8-9 throughout) — still being triaged as of this writing as either
nobody speaking or caller audio not reaching the stream (a known failure
mode on Indian carriers). This gain knob exists so a real quiet-audio
problem can be dialed in without a rebuild; it is not proven necessary yet.
RMS is logged periodically either way so the question can be settled from
logs on the next call.
"""

from __future__ import annotations

import base64
import json
import os

import numpy as np
from loguru import logger

from pipecat.audio.utils import alaw_to_pcm, create_stream_resampler, pcm_to_alaw
from pipecat.frames.frames import AudioRawFrame, Frame, InputAudioRawFrame, InterruptionFrame
from pipecat.processors.frame_processor import FrameProcessorSetup
from pipecat.serializers.base_serializer import FrameSerializer


class VoiceLinkFrameSerializer(FrameSerializer):
    """Serializer for VoiceLink's Twilio-media-streams-style WS protocol."""

    class InputParams(FrameSerializer.InputParams):
        """Configuration parameters for VoiceLinkFrameSerializer.

        Parameters:
            voicelink_sample_rate: Wire sample rate VoiceLink uses — fixed
                at 8000 Hz per both VoiceLink's docs and a real captured
                call. Not driven by the runtime's global SAMPLE_RATE env.
            sample_rate: Optional override for the pipeline's input rate.
        """

        voicelink_sample_rate: int = 8000
        sample_rate: int | None = None

    def __init__(
        self,
        stream_sid: str,
        call_sid: str | None = None,
        params: InputParams | None = None,
    ):
        params = params or VoiceLinkFrameSerializer.InputParams()
        super().__init__(params)
        self._params: VoiceLinkFrameSerializer.InputParams = params

        self._stream_sid = stream_sid
        self._call_sid = call_sid
        self._voicelink_sample_rate = self._params.voicelink_sample_rate
        self._sample_rate = 0  # Pipeline input rate, set in setup()

        self._input_resampler = create_stream_resampler(
            clear_after_secs=self._params.resampler_clear_after_secs
        )
        self._output_resampler = create_stream_resampler(
            clear_after_secs=self._params.resampler_clear_after_secs
        )

        # See module docstring — real problem on Indian carriers, not a
        # speculative feature. Off (1.0) unless explicitly tuned.
        self._inbound_gain = float(os.getenv("VOICELINK_INBOUND_GAIN", "1.0"))
        self._in_frame_count = 0

    async def setup(self, setup: FrameProcessorSetup):
        self._sample_rate = self._params.sample_rate or setup.audio_in_sample_rate

    async def serialize(self, frame: Frame) -> str | bytes | None:
        if isinstance(frame, InterruptionFrame):
            return json.dumps({"event": "clear", "stream_sid": self._stream_sid})

        if not isinstance(frame, AudioRawFrame):
            # Pipecat sends various control frames (Start/End/Cancel/etc);
            # VoiceLink has no in-band equivalent for those, so nothing to
            # emit.
            return None

        data = await pcm_to_alaw(
            frame.audio,
            frame.sample_rate,
            self._voicelink_sample_rate,
            self._output_resampler,
        )
        if not data:
            return None

        payload = base64.b64encode(data).decode("ascii")
        # Bare envelope, no stream_sid — matches VoiceLink's own documented
        # outbound example. UNVERIFIED against a real exchange; see module
        # docstring.
        return json.dumps({"event": "media", "media": {"payload": payload}})

    async def deserialize(self, data: str | bytes) -> Frame | None:
        if isinstance(data, bytes):
            try:
                data = data.decode("utf-8")
            except UnicodeDecodeError:
                return None

        try:
            msg = json.loads(data)
        except json.JSONDecodeError:
            return None

        event = msg.get("event")
        if event != "media":
            # connected/start are consumed pre-pipeline by the runtime's WS
            # route; mark/stop/transfer are informational only for now.
            if event == "transfer":
                logger.info(
                    f"VoiceLink transfer event for stream {self._stream_sid}: "
                    f"target={msg.get('target')}"
                )
            elif event in ("connected", "start", "stop", "mark"):
                logger.debug(f"VoiceLink inbound event={event}: {json.dumps(msg)[:600]}")
            else:
                logger.warning(
                    f"VoiceLink unrecognized inbound event={event}: {json.dumps(msg)[:600]}"
                )
            return None

        media = msg.get("media") or {}
        payload_b64 = media.get("payload")
        if not payload_b64:
            return None

        try:
            payload = base64.b64decode(payload_b64)
        except (ValueError, TypeError):
            logger.warning("VoiceLink serializer: base64 decode failed on media.payload")
            return None

        pcm = await alaw_to_pcm(
            payload,
            self._voicelink_sample_rate,
            self._sample_rate,
            self._input_resampler,
        )
        if not pcm:
            return None

        # See module docstring: inbound audio can land quieter than
        # expected on Indian carriers. Measure + optionally boost before
        # handing the frame to the pipeline; log periodically so the gain
        # can be tuned without a rebuild.
        samples = np.frombuffer(pcm, dtype=np.int16)
        self._in_frame_count += 1
        if self._inbound_gain != 1.0 and samples.size:
            boosted = np.clip(
                samples.astype(np.float32) * self._inbound_gain, -32768, 32767
            ).astype(np.int16)
            pcm = boosted.tobytes()
        if self._in_frame_count % 50 == 0 and samples.size:
            rms = float(np.sqrt(np.mean(samples.astype(np.float32) ** 2)))
            logger.info(
                f"VoiceLink inbound audio: rms={rms:.0f} gain={self._inbound_gain} "
                f"(frame {self._in_frame_count})"
            )

        return InputAudioRawFrame(
            audio=pcm,
            num_channels=1,
            sample_rate=self._sample_rate,
        )
