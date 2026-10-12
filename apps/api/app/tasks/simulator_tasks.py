"""Background job: execute one queued simulator run."""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path
from typing import Any

from app.config import settings
from app.services import agent_service, auth_service, simulator_live, simulator_service
from app.services.agent_service import AgentNotFoundError
from app.services.simulator_service import SimulatorRunNotFoundError
from app.storage.minio_client import MinIOStorage
from apps.simulator.caller_speech import sarvam_tts
from apps.simulator.plan import parse_plan
from apps.simulator.runner import RunRequest, execute_run
from apps.simulator.session import simulator_url

logger = logging.getLogger(__name__)

_TRACKS = ("bot", "testbot", "mixed")
_UNEXPECTED = "The simulation hit an unexpected error. Check the worker logs and try again."


def _fail(org_id: str, run_id: str, message: str) -> None:
    simulator_service.fail_run(org_id, run_id, message)


async def _upload(storage: MinIOStorage, org_id: str, run_id: str, files: dict[str, Path]) -> dict[str, Any]:
    keys: dict[str, str] = {}
    for track in _TRACKS:
        path = files.get(f"{track}.wav")
        if path is None or not Path(path).exists():
            continue
        key = f"simulator/{org_id}/{run_id}/{track}.wav"
        await storage.put_object_bytes(key, Path(path).read_bytes(), content_type="audio/wav")
        keys[track] = key
    return {"bucket": storage.default_bucket, "keys": keys}


def _remove(storage: MinIOStorage, artifacts: dict[str, Any]) -> None:
    for key in (artifacts.get("keys") or {}).values():
        try:
            storage.client.remove_object(artifacts["bucket"], key)
        except Exception:
            logger.warning("Could not remove simulator audio %s", key, exc_info=True)


async def run_simulation(ctx: dict[str, Any], org_id: str, run_id: str) -> None:
    """Run the queued simulation ``run_id``; every outcome is written back to the run."""
    try:
        run = simulator_service.get_run(org_id, run_id)
    except SimulatorRunNotFoundError:
        logger.info("Simulator run %s no longer exists; skipping", run_id)
        return
    if run.get("status") != "queued":
        logger.info("Simulator run %s is %s; not running it again", run_id, run.get("status"))
        return

    simulator_service.mark_running(org_id, run_id)
    redis = ctx.get("redis")
    steered = run.get("kind") == "steered"
    try:
        if steered and redis is None:
            _fail(org_id, run_id, "The live channel is unavailable, so this call cannot be steered.")
            return
        # Every run publishes its events and audio so it can be watched and heard live;
        # only a steered run reads commands from the channel.
        channel = simulator_live.RedisChannel(redis, run_id) if redis is not None else None
        try:
            agent_service.get_agent(org_id, run["agent_id"])
        except AgentNotFoundError:
            _fail(org_id, run_id, "The agent for this run no longer exists.")
            return
        credentials = auth_service.get_provider_auth(org_id, "sarvam")
        api_key = ((credentials or {}).get("auth") or {}).get("api_key")
        if not api_key:
            _fail(org_id, run_id, "The simulated caller speaks with Sarvam, but no Sarvam API key is "
                                  "configured for this organisation. Add it under Integrations.")
            return

        async def synth(text: str, language: str, sample_rate: int) -> bytes:
            return await sarvam_tts(text, language, sample_rate, api_key)

        with tempfile.TemporaryDirectory(prefix="simulator-run-") as tmp:
            result = await execute_run(
                RunRequest(
                    url=simulator_url(settings.SIMULATOR_RUNTIME_URL, org_id, run["agent_id"]),
                    plan=parse_plan(run["plan"]) if run.get("plan") else None,
                    preset_id=run["preset_id"], language=run["language"], out_dir=Path(tmp),
                    token=settings.SIMULATOR_TOKEN or None, call_sid=run_id,
                    max_duration_s=run.get("max_duration_s") or simulator_service.DEFAULT_CALL_S),
                synth, channel=channel,
            )
            storage = MinIOStorage()
            try:
                artifacts = await _upload(storage, org_id, run_id, result.files)
            except Exception:
                logger.exception("Could not store audio for simulator run %s", run_id)
                _fail(org_id, run_id, "The simulation finished but its audio could not be stored.")
                return
        if not simulator_service.complete_run(org_id, run_id, result.doc, artifacts):
            _remove(storage, artifacts)  # the run was deleted while it was executing
    except Exception:
        logger.exception("Simulator run %s failed unexpectedly", run_id)
        _fail(org_id, run_id, _UNEXPECTED)
    finally:
        if redis is not None:
            try:
                await simulator_live.clear(redis, run_id)
            except Exception:
                logger.warning("Could not clear live data for simulator run %s", run_id, exc_info=True)
