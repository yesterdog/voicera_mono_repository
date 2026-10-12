"""SimulatorRuns collection: storage, filters and access rules.

A run is one simulated call between the testbot (``apps/simulator``) and an agent.
Documents are always read and written scoped to ``org_id``.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from app.database import get_database
from app.database_init import ROLE_ADMIN, ROLE_SUPER_ADMIN
from apps.simulator.plan import Plan, plan_for_preset
from apps.simulator.presets import get_preset

logger = logging.getLogger(__name__)

COLLECTION = "SimulatorRuns"
DEFAULT_CALL_S = 300   # an assisted call lasts this long unless its creator chose otherwise
HEAVY_FIELDS = ("events", "transcripts", "waveform")
ADMIN_ROLES = frozenset({ROLE_SUPER_ADMIN, ROLE_ADMIN})
_TIME_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"  # fixed width, so string comparison orders by time
_DATE_ONLY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LIST_PROJECTION = {"_id": 0, **{f: 0 for f in HEAVY_FIELDS}}


class SimulatorRunNotFoundError(Exception):
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id
        super().__init__(f"Simulator run not found: {run_id}")


def _fmt(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(_TIME_FORMAT)


def now_iso() -> str:
    return _fmt(datetime.now(timezone.utc))


def normalize_bound(value: str, *, end: bool) -> str:
    """A date (UTC day) or an instant in any offset -> the fixed-width UTC string stored in created_at."""
    text = value.strip()
    try:
        if _DATE_ONLY.match(text):
            moment = datetime.fromisoformat(text).replace(tzinfo=timezone.utc)
            if end:
                moment = moment + timedelta(days=1) - timedelta(microseconds=1)
        else:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise ValueError(f"Invalid date {value!r}: use YYYY-MM-DD or an ISO 8601 timestamp") from exc
    return _fmt(moment)


def can_manage(user: dict[str, Any], run: dict[str, Any]) -> bool:
    """Admins manage every run in their organisation; others only their own."""
    if not user.get("org_id") or user.get("org_id") != run.get("org_id"):
        return False
    if user.get("role") in ADMIN_ROLES:
        return True
    email = str(user.get("email") or "").strip().lower()
    return bool(email) and email == str(run.get("created_by") or "").strip().lower()


def create_run(
    org_id: str,
    created_by: str,
    *,
    agent_id: str,
    agent_name: str,
    plan: Plan | None = None,
    preset_id: str | None = None,
    language: str | None = None,
    max_duration_s: int | None = None,
) -> dict[str, Any]:
    """Queue a run of ``plan``; or of an old scenario (``preset_id`` + ``language``), which is a plan."""
    if plan is None:
        if not (preset_id and language):
            raise ValueError("a run needs a plan, or a preset_id and a language")
        plan = plan_for_preset(preset_id, language, max_duration_s)
    preset = get_preset(preset_id or "call")
    legacy_auto = preset_id is not None and preset.kind in ("barge_in", "backchannel")
    doc: dict[str, Any] = {
        "run_id": uuid.uuid4().hex,
        "org_id": org_id,
        "agent_id": agent_id,
        "agent_name": agent_name,
        "created_by": created_by,
        "created_at": now_iso(),
        "started_at": None,
        "finished_at": None,
        "status": "queued",
        "preset_id": preset.id,
        "preset_label": preset.label,
        "kind": preset.kind,
        "language": plan.language,
        "max_duration_s": None if legacy_auto else plan.length_s,
        "plan": plan.to_dict(),
        "tests": plan.enabled_tests(),
        "results": [],
        "verdict_status": None,
        "failure_reason": None,
        "error": None,
        "verdict": None,
        "metrics": {},
        "events": [],
        "transcripts": [],
        "waveform": None,
        "caller": None,
        "provider": None,
        "codec": None,
        "sample_rate": None,
        "artifacts": None,
        "injections": [],
        "ended_reason": None,
    }
    get_database()[COLLECTION].insert_one(dict(doc))
    logger.info("Simulator run created run_id=%s org=%s agent=%s by=%s", doc["run_id"], org_id, agent_id, created_by)
    return doc


def get_run(org_id: str, run_id: str) -> dict[str, Any]:
    doc = get_database()[COLLECTION].find_one({"org_id": org_id, "run_id": run_id}, {"_id": 0})
    if not doc:
        raise SimulatorRunNotFoundError(run_id)
    return doc


def list_runs(
    org_id: str,
    *,
    date_from: str | None = None,
    date_to: str | None = None,
    created_by: str | None = None,
    languages: Iterable[str] | None = None,
    statuses: Iterable[str] | None = None,
    verdicts: Iterable[str] | None = None,
    agent_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    query: dict[str, Any] = {"org_id": org_id}
    created: dict[str, str] = {}
    if date_from:
        created["$gte"] = normalize_bound(date_from, end=False)
    if date_to:
        created["$lte"] = normalize_bound(date_to, end=True)
    if created:
        query["created_at"] = created
    if created_by:
        query["created_by"] = created_by
    if agent_id:
        query["agent_id"] = agent_id
    for field, values in (("language", languages), ("status", statuses), ("verdict_status", verdicts)):
        picked = [v for v in (values or []) if v]
        if picked:
            query[field] = {"$in": picked}

    collection = get_database()[COLLECTION]
    total = collection.count_documents(query)
    cursor = collection.find(query, _LIST_PROJECTION).sort([("created_at", -1)]).skip(offset).limit(limit)
    return list(cursor), total


def list_creators(org_id: str) -> list[dict[str, Any]]:
    collection = get_database()[COLLECTION]
    rows = [
        {"email": email, "count": collection.count_documents({"org_id": org_id, "created_by": email})}
        for email in collection.distinct("created_by", {"org_id": org_id})
    ]
    return sorted(rows, key=lambda r: (-r["count"], r["email"]))


def _patch(org_id: str, run_id: str, patch: dict[str, Any]) -> bool:
    result = get_database()[COLLECTION].update_one({"org_id": org_id, "run_id": run_id}, {"$set": patch})
    return result.matched_count > 0


def mark_running(org_id: str, run_id: str) -> bool:
    return _patch(org_id, run_id, {"status": "running", "started_at": now_iso()})


def fail_run(org_id: str, run_id: str, message: str) -> bool:
    return _patch(org_id, run_id, {"status": "failed", "error": message, "finished_at": now_iso()})


def complete_run(
    org_id: str,
    run_id: str,
    result: dict[str, Any],
    artifacts: dict[str, Any] | None,
) -> bool:
    """Store a finished run. ``result`` is the executor's document; False if the run was deleted."""
    verdict = result.get("verdict") or None
    return _patch(
        org_id,
        run_id,
        {
            "status": "completed" if result.get("status") == "completed" else "failed",
            "error": result.get("error"),
            "provider": result.get("provider"),
            "codec": result.get("codec"),
            "sample_rate": result.get("sample_rate"),
            "verdict": verdict,
            "verdict_status": verdict.get("status") if verdict else None,
            "failure_reason": verdict.get("failure_reason") if verdict else None,
            "metrics": result.get("metrics") or {},
            "events": result.get("events") or [],
            "transcripts": result.get("transcripts") or [],
            "waveform": result.get("waveform"),
            "caller": result.get("caller"),
            "injections": result.get("injections") or [],
            "results": result.get("results") or [],
            "ended_reason": result.get("ended_reason"),
            "artifacts": artifacts,
            "finished_at": now_iso(),
        },
    )


def delete_run(org_id: str, run_id: str) -> dict[str, Any]:
    """Remove a run; returns its document so the caller can clean up stored audio."""
    doc = get_run(org_id, run_id)
    get_database()[COLLECTION].delete_one({"org_id": org_id, "run_id": run_id})
    logger.info("Simulator run deleted run_id=%s org=%s", run_id, org_id)
    return doc
