"""Simulator API: start simulated calls against an agent and review the results.

Every route is scoped to the organisation in the caller's token. Everyone in the
organisation can start and view runs; deleting follows ``simulator_service.can_manage``
(admins: any run; members: their own).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response, WebSocket, status
from fastapi.responses import StreamingResponse

from app.auth import create_access_token, get_current_user, verify_token
from app.models.simulator import (
    SimulatorCommand,
    SimulatorCreators,
    SimulatorLive,
    SimulatorPresets,
    SimulatorRunCreate,
    SimulatorRunDetail,
    SimulatorRunList,
    SimulatorRunSummary,
)
from app.services import agent_service, simulator_live, simulator_service
from app.services.agent_service import AgentNotFoundError
from app.services.simulator_service import SimulatorRunNotFoundError
from app.storage.minio_client import MinIOStorage
from app.storage.minio_stream import stream_minio_object
from app.tasks.arq import enqueue_job, get_arq_redis
from app.tasks.function_names import FunctionNames
from apps.simulator import plan as plan_mod
from apps.simulator import presets as presets_mod
from apps.simulator.channel import validate_command

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/simulator", tags=["simulator"])

LISTEN_PURPOSE = "simulator-listen"
LISTEN_TICKET_TTL = timedelta(seconds=60)
LISTEN_POLL_S = 0.05       # how often new audio is looked for
LISTEN_STATUS_S = 1.0      # how often the run's status is checked
LISTEN_FORMAT_WAIT_S = 30.0

Track = Literal["bot", "testbot", "mixed"]


def _require_org(current_user: dict[str, Any]) -> str:
    org_id = current_user.get("org_id")
    if not org_id:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No active organisation in token")
    return str(org_id)


def _not_found(exc: SimulatorRunNotFoundError) -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, str(exc))


_LEGACY_TESTS = {"barge_in": ["barge_in"], "backchannel": ["backchannel"]}


def _tests_of(doc: dict[str, Any]) -> list[str]:
    """What the run tested; a run from before plans is described by its scenario."""
    tests = doc.get("tests")
    return list(tests) if tests is not None else list(_LEGACY_TESTS.get(str(doc.get("kind")), []))


def _summary(doc: dict[str, Any], current_user: dict[str, Any]) -> dict[str, Any]:
    metrics = doc.get("metrics") or {}
    return {
        **{k: doc.get(k) for k in (
            "run_id", "agent_id", "agent_name", "created_by", "created_at", "started_at", "finished_at",
            "status", "preset_id", "preset_label", "kind", "language", "verdict_status", "failure_reason",
            "error", "max_duration_s")},
        "tests": _tests_of(doc),
        "stop_latency_ms": metrics.get("stop_latency_ms"),
        "signal_latency_ms": metrics.get("signal_latency_ms"),
        "duration_ms": metrics.get("duration_ms"),
        "can_manage": simulator_service.can_manage(current_user, doc),
    }


@router.get("/presets", response_model=SimulatorPresets)
async def list_presets(_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"presets": [p.to_dict() for p in presets_mod.list_presets()]}


@router.get("/catalogue")
async def get_catalogue(_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    """What a plan can contain: the tests, their settings and defaults, the languages and lengths."""
    return plan_mod.catalogue()


@router.post("/runs", response_model=SimulatorRunSummary, status_code=status.HTTP_202_ACCEPTED)
async def create_run(
    body: SimulatorRunCreate,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """Queue a simulated call against one of the organisation's agents, from a plan or an old scenario."""
    org_id = _require_org(current_user)
    legacy_preset = None
    if body.plan is not None:
        if body.preset or body.language or body.max_duration_s is not None:
            raise HTTPException(422, "Give a plan, or an old scenario (preset and language), not both")
        try:
            plan = plan_mod.parse_plan(body.plan)
        except plan_mod.PlanError as exc:
            raise HTTPException(422, [{"msg": problem} for problem in exc.problems]) from exc
    else:
        if not (body.preset and body.language):
            raise HTTPException(422, "A run needs a plan (or, for an old scenario, a preset and a language)")
        try:
            legacy_preset = presets_mod.resolve(body.preset, body.language)[0]
        except (presets_mod.UnknownPreset, presets_mod.UnknownLanguage) as exc:
            raise HTTPException(422, str(exc)) from exc
        if body.max_duration_s is not None and legacy_preset.kind != "steered":
            raise HTTPException(422, "Only assisted calls have a length to set: automatic runs end by themselves")
        plan = plan_mod.plan_for_preset(body.preset, body.language, body.max_duration_s)
    try:
        agent = agent_service.get_agent(org_id, body.agent_id)
    except AgentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    if agent.get("archived"):
        raise HTTPException(status.HTTP_409_CONFLICT, "Archived agents cannot be simulated")

    run = simulator_service.create_run(
        org_id, str(current_user["email"]), agent_id=body.agent_id,
        agent_name=str(agent.get("name") or body.agent_id), plan=plan, preset_id=body.preset)
    try:
        await enqueue_job(FunctionNames.RUN_SIMULATION, org_id, run["run_id"])
    except Exception as exc:
        logger.exception("Could not enqueue simulator run %s", run["run_id"])
        simulator_service.fail_run(
            org_id, run["run_id"], "Could not queue the run: the job queue is unavailable. Try again shortly.")
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The job queue is unavailable") from exc
    return _summary(run, current_user)


@router.get("/runs", response_model=SimulatorRunList)
async def list_runs(
    date_from: str | None = Query(None, description="YYYY-MM-DD or ISO timestamp, inclusive"),
    date_to: str | None = Query(None, description="YYYY-MM-DD or ISO timestamp, inclusive"),
    created_by: str | None = None,
    agent_id: str | None = None,
    language: list[str] | None = Query(None),
    status_: list[str] | None = Query(None, alias="status"),
    verdict: list[str] | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    org_id = _require_org(current_user)
    try:
        rows, total = simulator_service.list_runs(
            org_id, date_from=date_from, date_to=date_to, created_by=created_by, agent_id=agent_id,
            languages=language, statuses=status_, verdicts=verdict, limit=limit, offset=offset)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"runs": [_summary(r, current_user) for r in rows], "total": total, "limit": limit, "offset": offset}


@router.get("/runs/creators", response_model=SimulatorCreators)
async def list_creators(current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return {"creators": simulator_service.list_creators(_require_org(current_user))}


@router.get("/runs/{run_id}", response_model=SimulatorRunDetail)
async def get_run(run_id: str, current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    org_id = _require_org(current_user)
    try:
        doc = simulator_service.get_run(org_id, run_id)
    except SimulatorRunNotFoundError as exc:
        raise _not_found(exc) from exc
    keys = ((doc.get("artifacts") or {}).get("keys")) or {}
    return {
        **_summary(doc, current_user),
        **{k: doc.get(k) for k in ("provider", "codec", "sample_rate", "verdict", "waveform", "caller")},
        "metrics": doc.get("metrics") or {},
        "events": doc.get("events") or [],
        "transcripts": doc.get("transcripts") or [],
        "audio_tracks": sorted(t for t in keys if t in ("bot", "testbot", "mixed")),
        "injections": doc.get("injections") or [],
        "results": doc.get("results") or [],
        "plan": doc.get("plan"),
        "ended_reason": doc.get("ended_reason"),
    }


def _redis_unavailable(exc: Exception) -> HTTPException:
    logger.exception("Simulator live channel unavailable")
    return HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "The live channel is unavailable")


@router.post("/runs/{run_id}/commands", status_code=status.HTTP_202_ACCEPTED)
async def send_command(
    run_id: str,
    body: SimulatorCommand,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, str]:
    """Tell the simulated caller of a running call what to do (the creator or an admin)."""
    org_id = _require_org(current_user)
    try:
        doc = simulator_service.get_run(org_id, run_id)
    except SimulatorRunNotFoundError as exc:
        raise _not_found(exc) from exc
    if not simulator_service.can_manage(current_user, doc):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the creator or an admin can step into this call")
    if doc.get("status") != "running":
        raise HTTPException(status.HTTP_409_CONFLICT, "The call is not running, so it cannot take commands")
    command = body.model_dump(exclude_none=True)
    problem = validate_command(command)
    if problem:
        raise HTTPException(422, problem)
    try:
        redis = await get_arq_redis()
        await simulator_live.push_command(redis, run_id, command)
    except simulator_live.TooManyPending as exc:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(exc)) from exc
    except Exception as exc:
        raise _redis_unavailable(exc) from exc
    return {"status": "accepted"}


@router.get("/runs/{run_id}/live", response_model=SimulatorLive)
async def get_live(
    run_id: str,
    after: int = Query(0, ge=0, description="Position of the first live event wanted"),
    current_user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    """What is happening on a call right now: events from ``after`` on, plus the run's status."""
    org_id = _require_org(current_user)
    try:
        doc = simulator_service.get_run(org_id, run_id)
    except SimulatorRunNotFoundError as exc:
        raise _not_found(exc) from exc
    if doc.get("status") not in ("queued", "running"):
        return {"status": doc.get("status"), "events": [], "next": after}
    try:
        redis = await get_arq_redis()
        events, nxt = await simulator_live.read_live(redis, run_id, after)
    except Exception as exc:
        raise _redis_unavailable(exc) from exc
    return {"status": doc.get("status"), "events": events, "next": nxt}


@router.get("/runs/{run_id}/audio/{track}")
async def get_run_audio(
    run_id: str,
    track: Track,
    current_user: dict[str, Any] = Depends(get_current_user),
) -> StreamingResponse:
    org_id = _require_org(current_user)
    try:
        doc = simulator_service.get_run(org_id, run_id)
    except SimulatorRunNotFoundError as exc:
        raise _not_found(exc) from exc
    artifacts = doc.get("artifacts") or {}
    key = (artifacts.get("keys") or {}).get(track)
    if not key:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"No {track} audio for this run")
    storage = MinIOStorage()
    bucket = artifacts.get("bucket") or storage.default_bucket
    if not storage.object_exists(bucket, key):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Audio file not found")
    return stream_minio_object(storage, bucket, key, "audio/wav")


@router.delete("/runs/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_run(run_id: str, current_user: dict[str, Any] = Depends(get_current_user)) -> Response:
    org_id = _require_org(current_user)
    try:
        doc = simulator_service.get_run(org_id, run_id)
    except SimulatorRunNotFoundError as exc:
        raise _not_found(exc) from exc
    if not simulator_service.can_manage(current_user, doc):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only the creator or an admin can delete this run")
    removed = simulator_service.delete_run(org_id, run_id)
    artifacts = removed.get("artifacts") or {}
    if artifacts.get("keys"):
        storage = MinIOStorage()
        bucket = artifacts.get("bucket") or storage.default_bucket
        for key in artifacts["keys"].values():
            try:
                storage.client.remove_object(bucket, key)
            except Exception:  # the run is gone either way; a leftover file is only storage
                logger.warning("Could not remove simulator audio %s/%s", bucket, key, exc_info=True)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/runs/{run_id}/listen-ticket")
async def listen_ticket(run_id: str, current_user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    """A one-minute ticket to open the audio stream of a running call (a browser WebSocket cannot
    send the Bearer header). It names one run, and has no ``sub``, so it is no login token."""
    org_id = _require_org(current_user)
    try:
        doc = simulator_service.get_run(org_id, run_id)
    except SimulatorRunNotFoundError as exc:
        raise _not_found(exc) from exc
    if doc.get("status") not in ("queued", "running"):
        raise HTTPException(status.HTTP_409_CONFLICT, "The call is not running, so there is nothing to listen to")
    ticket = create_access_token(
        {"uid": current_user.get("email"), "org_id": org_id, "run_id": run_id, "purpose": LISTEN_PURPOSE},
        LISTEN_TICKET_TTL)
    return {"ticket": ticket, "expires_in": int(LISTEN_TICKET_TTL.total_seconds())}


def _listen_ticket_org(ticket: str, run_id: str) -> str | None:
    payload = verify_token(ticket) if ticket else None
    if not payload or payload.get("purpose") != LISTEN_PURPOSE or payload.get("run_id") != run_id:
        return None
    return payload.get("org_id") or None


def _is_live(org_id: str, run_id: str) -> bool | None:
    """True while the run is queued or running, False once it has ended, None if it is gone."""
    try:
        return simulator_service.get_run(org_id, run_id).get("status") in ("queued", "running")
    except SimulatorRunNotFoundError:
        return None


@router.websocket("/runs/{run_id}/listen")
async def listen(websocket: WebSocket, run_id: str, ticket: str = "") -> None:
    """Stream a running call's audio: a JSON ``format`` message, then binary frames (a kind byte,
    0 agent / 1 caller / 2 the agent's queued speech was cut, then PCM16 mono), then ``end``."""
    org_id = _listen_ticket_org(ticket, run_id)
    if org_id is None or _is_live(org_id, run_id) is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    loop = asyncio.get_running_loop()
    watcher = asyncio.create_task(websocket.receive())   # completes when the browser goes away
    try:
        redis = await get_arq_redis()
        deadline = loop.time() + LISTEN_FORMAT_WAIT_S
        fmt = await simulator_live.read_audio_format(redis, run_id)
        while fmt is None and loop.time() < deadline and not watcher.done():
            if not _is_live(org_id, run_id):
                break
            await asyncio.sleep(LISTEN_POLL_S)
            fmt = await simulator_live.read_audio_format(redis, run_id)
        if fmt is None:
            await websocket.send_json({"type": "end"})
            await websocket.close()
            return
        await websocket.send_json({"type": "format", **fmt})

        cursor = await simulator_live.audio_position(redis, run_id)
        next_status = loop.time() + LISTEN_STATUS_S
        ended = False
        while not watcher.done():
            items, cursor = await simulator_live.read_audio(redis, run_id, cursor)
            for kind, pcm in items:
                await websocket.send_bytes(simulator_live.KIND_TO_BYTE[kind] + pcm)
            if ended:
                break
            if loop.time() >= next_status:
                next_status = loop.time() + LISTEN_STATUS_S
                ended = not _is_live(org_id, run_id)
                if ended:
                    continue          # one more read for what arrived since, then end
            await asyncio.sleep(LISTEN_POLL_S)
        if not watcher.done():
            await websocket.send_json({"type": "end"})
            await websocket.close()
    except Exception:
        logger.debug("Simulator listen stream for %s closed", run_id, exc_info=True)
    finally:
        watcher.cancel()
