"""Notify an external service when an inbound telephony call ends.

Enabled by setting ``CALL_END_WEBHOOK_URL`` (and ``CALL_END_WEBHOOK_TOKEN``,
sent as ``X-Trigger-Token``). Used by ``feedback_caller/`` to ring NeuraCX
callers back for feedback; the receiver decides whether to act.

Fire-and-forget: never delays or fails the call teardown. Calls we placed
ourselves are skipped — outbound requests tag the stream with
``custom_param.voicera_direction = "outbound"``, which NeuraCX echoes back in
``start.custom_parameters`` (NeuraCX's ``cli``/``dni`` alone look the same for
both directions).
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx
from loguru import logger

_tasks: set[asyncio.Task] = set()


def notify_call_ended(
    *,
    provider: str | None,
    org_id: str,
    agent_id: str,
    call_sid: str | None,
    start_info: dict[str, Any],
    duration_seconds: float,
) -> None:
    url = (os.environ.get("CALL_END_WEBHOOK_URL") or "").strip()
    if not url or not start_info:
        return
    custom = start_info.get("custom_parameters") or start_info.get("customParameters") or {}
    if isinstance(custom, dict) and str(custom.get("voicera_direction", "")).lower() == "outbound":
        return
    payload = {
        "provider": provider,
        "org_id": org_id,
        "agent_id": agent_id,
        "call_sid": call_sid,
        "caller": start_info.get("cli") or start_info.get("from"),
        "called": start_info.get("dni") or start_info.get("to"),
        "duration_seconds": round(duration_seconds, 1),
    }
    task = asyncio.create_task(_post(url, payload))
    _tasks.add(task)  # keep a reference until done
    task.add_done_callback(_tasks.discard)


async def _post(url: str, payload: dict[str, Any]) -> None:
    headers = {"X-Trigger-Token": os.environ.get("CALL_END_WEBHOOK_TOKEN", "")}
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.post(url, json=payload, headers=headers)
        logger.info(
            "Call-end webhook call_sid={} -> {} {}",
            payload.get("call_sid"),
            resp.status_code,
            resp.text[:200],
        )
    except Exception as exc:
        logger.warning("Call-end webhook failed call_sid={}: {}", payload.get("call_sid"), exc)
