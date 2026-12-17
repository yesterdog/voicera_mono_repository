"""Simulator WebSocket: drive an agent from the testbot with telemetry."""

from __future__ import annotations

import json
import time
from typing import Any

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from loguru import logger

from apps.runtime.constants import telephony_sample_rate
from apps.runtime.services.agent_routing import AgentRoutingError
from apps.runtime.services.backend import BackendError, backend_client
from apps.runtime.services.pipecat.runners import run_telephony_bot
from apps.runtime.services.simulator_session import (
    SimulatorGate,
    UnsupportedSimulatorProvider,
    build_simulator_start,
    is_enabled,
    resolve_provider,
)
from apps.runtime.services.simulator_stats import stats

router = APIRouter()

TOKEN_HEADER = "x-simulator-token"


async def _close(websocket: WebSocket, code: int, reason: str) -> None:
    try:
        await websocket.close(code=code, reason=reason[:120])
    except Exception:
        pass


@router.websocket("/simulator/agent/{org_id}/{agent_id}")
async def simulator_websocket(websocket: WebSocket, org_id: str, agent_id: str) -> None:
    """Run the agent's pipeline against the testbot's simulated provider stream.

    The wire protocol is the agent's own telephony provider, or ``?provider=``
    (``vobiz``/``plivo``) to choose one, defaulting to ``vobiz`` for agents with
    no telephony provider. Disabled unless ``SIMULATOR_ENABLED`` is set; ``SIMULATOR_TOKEN`` (if set)
    must be sent in the ``X-Simulator-Token`` header. No call log is created, so
    simulator traffic never reaches production call history or campaigns.
    """
    allowed, code, reason = SimulatorGate().check(websocket.headers.get(TOKEN_HEADER))
    if not allowed:
        logger.warning("Rejected simulator connection agent_id={}: {}", agent_id, reason)
        await websocket.close(code=code, reason=reason)
        return

    await websocket.accept()
    stats.session_started()
    call_sid: str | None = None
    try:
        agent = await backend_client.get_agent(agent_id, org_id)
        provider = resolve_provider(agent, websocket.query_params.get("provider"))
        sample_rate = telephony_sample_rate()

        try:
            data: dict[str, Any] = json.loads(await websocket.receive_text())
        except json.JSONDecodeError:
            data = {}
        if data.get("event") != "start":
            logger.warning("Simulator expected start event, got {!r}", data.get("event"))
            await _close(websocket, 1008, "Expected start event")
            return

        start_info = data.get("start") or {}
        call_sid = str(start_info.get("callSid") or start_info.get("callId") or "unknown")
        stream_sid = str(start_info.get("streamSid") or start_info.get("streamId") or "unknown")
        logger.info(
            "Simulator session agent_id={} provider={} call_sid={}", agent_id, provider, call_sid
        )

        async def event_sink(payload: dict[str, Any]) -> None:
            await websocket.send_text(json.dumps(payload, ensure_ascii=False))

        await websocket.send_text(
            build_simulator_start(
                server_t_ms=time.time() * 1000, provider=provider, sample_rate=sample_rate
            )
        )
        await run_telephony_bot(
            websocket,
            org_id=org_id,
            provider=provider,
            stream_sid=stream_sid,
            call_sid=call_sid,
            call_id=None,
            agent=agent,
            sample_rate=sample_rate,
            event_sink=event_sink,
        )
    except (AgentRoutingError, UnsupportedSimulatorProvider) as exc:
        logger.warning("Simulator rejected agent_id={}: {}", agent_id, exc)
        await _close(websocket, 1008, str(exc))
    except BackendError as exc:
        logger.error("Backend error for simulator agent {}: {}", agent_id, exc)
        await _close(websocket, 1011, str(exc))
    except WebSocketDisconnect:
        logger.info("Simulator disconnected agent_id={} call_sid={}", agent_id, call_sid)
    except Exception:
        logger.exception("Simulator pipeline failed agent_id={} call_sid={}", agent_id, call_sid)
        await _close(websocket, 1011, "Pipeline error")
    finally:
        stats.session_ended()


@router.get("/simulator/stats")
async def simulator_stats(request: Request) -> dict[str, Any]:
    """Open simulator sessions and process load, for the load-test tool.

    Gated like the WebSocket: 404 while ``SIMULATOR_ENABLED`` is off, 403 for a wrong or
    missing ``X-Simulator-Token`` when ``SIMULATOR_TOKEN`` is set.
    """
    if not is_enabled():
        raise HTTPException(status_code=404, detail="Not Found")
    allowed, _code, reason = SimulatorGate().check(request.headers.get(TOKEN_HEADER))
    if not allowed:
        raise HTTPException(status_code=403, detail=reason)
    return stats.snapshot()
