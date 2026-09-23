"""VoiceLink call-status pingback normalisation.

VoiceLink POSTs a call-lifecycle event to a webhook URL: ``call.initiated``,
``call.ringing``, ``call.answered``, ``call.completed``, ``call.ended``, or
``call.failed`` (event names per VoiceLink's own docs at
https://app.voicelink.co.in/documentation/webhook/). This normalises the
pingback into the same vendor-agnostic shape
``apps.telephony.webhooks.parse_webhook_form`` already understands for
Vobiz/Plivo, so the shared hangup-handling path in
``apps/runtime/routes/telephony.py`` can process it unchanged.

CAUTION: VoiceLink's own doc example shows flat top-level fields
(``callId``, ``fromNumber``, ``toNumber``, ``direction``, ``callStatus``,
``duration``, ``recordingUrl``, ``customParameters``), but a real captured
call's WS frames (see ``providers/voicelink/serializers.py``'s module
docstring) showed VoiceLink mixing snake_case and camelCase within a
single JSON object on that channel — evidence enough that this pingback's
field casing shouldn't be assumed either. This looks in both a flat and a
nested (``call``/``data``) location defensively. Confirm against a real
pingback before relying on this in production — no real VoiceLink status
pingback has been captured yet, only the WS media stream has.
VoiceLink's webhooks are also unsigned — no signature verification is
possible, so the shared hangup path should not treat this pingback as an
authorization boundary by itself.
"""

from __future__ import annotations

from typing import Any, Mapping

_TERMINAL_EVENTS = frozenset({"call.completed", "call.ended", "call.failed"})


def _get(payload: Mapping[str, Any], *keys: str) -> Any:
    """Look up the first present key, checking top level and a nested
    ``call``/``data`` sub-object (see module docstring)."""
    for src in (payload, payload.get("call"), payload.get("data")):
        if not isinstance(src, Mapping):
            continue
        for key in keys:
            value = src.get(key)
            if value:
                return value
    return None


def normalize_status_webhook(payload: Mapping[str, Any]) -> dict[str, str]:
    """Map a VoiceLink status pingback onto the shared webhook field names."""
    event = str(payload.get("event") or "").strip().lower()

    out: dict[str, str] = {}
    call_id = _get(payload, "callId", "call_id")
    if call_id:
        out["call_id"] = str(call_id)
    from_number = _get(payload, "fromNumber", "from_number", "from")
    if from_number:
        out["From"] = str(from_number)
    to_number = _get(payload, "toNumber", "to_number", "to")
    if to_number:
        out["To"] = str(to_number)
    direction = _get(payload, "direction")
    if direction:
        out["Direction"] = str(direction)
    call_status = _get(payload, "callStatus", "call_status")

    if event in _TERMINAL_EVENTS:
        out["Event"] = "hangup"
        out["CallStatus"] = str(call_status or event)
    elif event:
        out["Event"] = event
        if call_status:
            out["CallStatus"] = str(call_status)
    return out
