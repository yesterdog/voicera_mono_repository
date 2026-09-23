"""VoiceLink frame serializer registration (requires pipecat).

Imported only by ``load_frame_serializers()`` — not loaded by the API.
"""

from __future__ import annotations

from typing import Any

from apps.telephony.providers.voicelink.serializers import VoiceLinkFrameSerializer
from apps.telephony.registry import register_frame_serializer


@register_frame_serializer("voicelink")
def create_frame_serializer(
    *,
    stream_sid: str,
    call_sid: str,
    sample_rate: int = 8000,
    **kwargs: Any,
):
    """Build a VoiceLink serializer.

    ``sample_rate`` here is the *pipeline's* internal rate (from the
    runtime's SAMPLE_RATE env), not VoiceLink's wire rate — VoiceLink
    always speaks 8kHz A-law on the wire regardless of that setting.
    """
    return VoiceLinkFrameSerializer(
        stream_sid=stream_sid,
        call_sid=call_sid,
        params=VoiceLinkFrameSerializer.InputParams(
            sample_rate=sample_rate,
            **kwargs,
        ),
    )
