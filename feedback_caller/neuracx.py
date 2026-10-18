"""NeuraCX outbound-dial (OBD) client and the WS media framing it expects.

Facts below were established against the live BSNL instance (see
apps/telephony/scripts/neuracx_obd_call.py and apps/telephony/providers/neuracx/):
- POST {base}/api/obd/calls with x-client-id / x-api-key headers.
- Status callback field is ``call_events_webhook`` (not the docs' ``pingback_url``)
  and the URL must be whitelisted in the portal, else HTTP 403.
- ``ref_id`` must be alphanumeric.
- Wire audio is base64 PCM16 mono 8 kHz. Outbound media must be the bare
  ``{"event": "media", "media": {"payload": ...}}`` envelope, each payload at
  least 1600 raw bytes, sent at real-time pace.
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path

import httpx

log = logging.getLogger("feedback.neuracx")

WIRE_RATE = 8000
FRAME_BYTES = 1600  # 100 ms of PCM16 @ 8 kHz; NeuraCX rejects smaller payloads
FRAME_SECONDS = FRAME_BYTES / (WIRE_RATE * 2)


class OBDError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"NeuraCX OBD {status}: {body}")
        self.status = status
        self.body = body


def load_creds(path: Path) -> tuple[str, str]:
    """Read a labelled creds file: a line containing "client" and one containing "key"."""
    client_id = api_key = None
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        label, _, value = line.replace("=", ":", 1).partition(":")
        if not value:
            label, value = line.rsplit(None, 1)
        label, value = label.strip().lower(), value.strip()
        if "client" in label:
            client_id = value
        elif "key" in label:
            api_key = value
    if not client_id or not api_key:
        raise ValueError(f"could not find client id / api key in {path}")
    return client_id, api_key


async def initiate_call(
    *,
    base_url: str,
    creds: tuple[str, str],
    from_number: str,
    to_number: str,
    ref_id: str,
    stream_url: str,
    status_url: str | None,
    max_stream_seconds: int,
    custom_param: dict[str, str],
) -> dict:
    """Ask NeuraCX to dial ``to_number`` and stream the answered call to ``stream_url``.

    If ``status_url`` is rejected as not whitelisted, retries once without
    status callbacks so the call still goes out.
    """
    client_id, api_key = creds
    payload: dict = {
        "from_number": from_number,
        "to_number": to_number,
        "dial_request_expiry": 60,
        "timeout": 30,
        "ref_id": ref_id,
        "next_action_by_api": False,
        "recording": False,
        "stream": {
            "enabled": True,
            "record": False,
            "stream_url": stream_url,
            "stream_direction": "bidirectional",
            "start_phase": "answered",
            "chunk_size": FRAME_BYTES,
            "duration": max_stream_seconds,
            "custom_param": custom_param,
        },
    }
    if status_url:
        payload["call_events_webhook"] = status_url
        payload["call_events"] = {
            k: True for k in ("initiated", "ringing", "answered", "completed", "failed", "expired")
        }
    headers = {"Content-Type": "application/json", "x-client-id": client_id, "x-api-key": api_key}
    url = f"{base_url.rstrip('/')}/api/obd/calls"
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(url, json=payload, headers=headers)
        if resp.status_code == 403 and status_url and "webhook" in resp.text.lower():
            log.warning(
                "Status URL %s not whitelisted in the NeuraCX portal; placing call without status callbacks",
                status_url,
            )
            payload.pop("call_events_webhook")
            payload.pop("call_events")
            resp = await client.post(url, json=payload, headers=headers)
    if resp.status_code >= 300:
        raise OBDError(resp.status_code, resp.text)
    return resp.json()


def media_message(pcm8k: bytes) -> str:
    return json.dumps({"event": "media", "media": {"payload": base64.b64encode(pcm8k).decode("ascii")}})


def exit_message(room_id: str, reason: str) -> str:
    return json.dumps({"event": "exit", "room_id": room_id, "reason": reason})
