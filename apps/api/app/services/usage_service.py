"""Per-organisation usage (ASR audio, TTS characters, LLM tokens) from CallMetrics.

The runtime writes one ``usage`` list per call (see
``apps/runtime/services/pipecat/metrics``); this module sums it with a Mongo
aggregation. Nothing here estimates: a metric nobody reported is ``None`` and its
``reported`` flag is ``False``, which is different from a reported zero.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Literal

from app.database import get_database

COLLECTION = "CallMetrics"

GroupBy = Literal["day", "provider", "model"]

# Widest range one request may scan; a wider one is a 422, not a slow query.
MAX_RANGE_DAYS = 366

# Per-call sums, produced by the first $group and summed again by the second.
_SUMS: dict[str, Any] = {
    "asr_seconds": {"stage": "stt", "field": "audio_seconds"},
    "tts_characters": {"stage": "tts", "field": "characters"},
    "llm_prompt_tokens": {"stage": "llm", "field": "prompt_tokens"},
    "llm_completion_tokens": {"stage": "llm", "field": "completion_tokens"},
    "llm_total_tokens": {"stage": "llm", "field": "total_tokens"},
}
# Number of usage lines per stage: > 0 means the stage was reported.
_COUNTS = {"asr_lines": "stt", "tts_lines": "tts", "llm_lines": "llm"}


def _safe_label(field: str) -> dict[str, Any]:
    """``field`` if it is a non-empty string, else "unknown".

    Only type and equality checks: DocumentDB/FerretDB evaluate every branch of
    ``$cond``, so a ``$strLenCP`` here would raise on a non-string and one badly
    stored document would fail the aggregation for the whole organisation.
    """
    return {
        "$cond": [
            {"$and": [{"$eq": [{"$type": field}, "string"]}, {"$ne": [field, ""]}]},
            field,
            "unknown",
        ]
    }


# Null, blank, missing or non-string values (documents written before the runtime
# normalised them, or garbage) group as "unknown".
MODEL_KEY: dict[str, Any] = _safe_label("$usage.model")
PROVIDER_KEY: dict[str, Any] = _safe_label("$usage.provider")


def _stage_is(stage: str) -> dict[str, Any]:
    return {"$eq": ["$usage.stage", stage]}


def _sum_of(stage: str, field: str) -> dict[str, Any]:
    return {
        "$sum": {
            "$cond": [_stage_is(stage), {"$ifNull": [f"$usage.{field}", 0]}, 0]
        }
    }


def range_bounds(start: date, end: date) -> tuple[str, str]:
    """``recorded_at`` is a UTC ISO string, so string order is time order.

    Returns [start 00:00, day after ``end`` 00:00): ``end`` is inclusive.
    """
    return (
        f"{start.isoformat()}T00:00:00",
        f"{(end + timedelta(days=1)).isoformat()}T00:00:00",
    )


def build_pipeline(
    org_id: str, start: date, end: date, group_by: GroupBy | Literal["total"]
) -> list[dict[str, Any]]:
    """Aggregation pipeline for one organisation.

    ``total`` puts every call in one group. Day and total keep calls that have no
    usage (they count as calls, with nothing reported); provider and model need a
    usage line to have a provider/model, so those calls drop out of those views.
    """
    lower, upper = range_bounds(start, end)
    keys: dict[str, Any] = {
        "day": {"$substr": ["$recorded_at", 0, 10]},
        "provider": PROVIDER_KEY,
        "model": MODEL_KEY,
        "total": "all",
    }
    keep_empty = group_by in ("day", "total")
    pipeline: list[dict[str, Any]] = [
        # org_id always comes from the caller's token, never from a request field.
        {"$match": {"org_id": org_id, "recorded_at": {"$gte": lower, "$lt": upper}}},
        # Never read the large turns / latencies arrays.
        {
            "$project": {
                "_id": 0,
                "call_id": 1,
                "recorded_at": 1,
                "usage.stage": 1,
                "usage.provider": 1,
                "usage.model": 1,
                "usage.audio_seconds": 1,
                "usage.characters": 1,
                "usage.prompt_tokens": 1,
                "usage.completion_tokens": 1,
                "usage.total_tokens": 1,
            }
        },
        {"$unwind": {"path": "$usage", "preserveNullAndEmptyArrays": keep_empty}},
    ]
    per_call: dict[str, Any] = {"_id": {"k": keys[group_by], "c": "$call_id"}}
    for name, spec in _SUMS.items():
        per_call[name] = _sum_of(spec["stage"], spec["field"])
    for name, stage in _COUNTS.items():
        per_call[name] = {"$sum": {"$cond": [_stage_is(stage), 1, 0]}}
    summed: dict[str, Any] = {"_id": "$_id.k", "calls": {"$sum": 1}}
    for name in (*_SUMS, *_COUNTS):
        summed[name] = {"$sum": f"${name}"}
    pipeline += [{"$group": per_call}, {"$group": summed}, {"$sort": {"_id": 1}}]
    return pipeline


def _metrics_from_row(row: dict[str, Any]) -> dict[str, Any]:
    asr_reported = int(row.get("asr_lines") or 0) > 0
    tts_reported = int(row.get("tts_lines") or 0) > 0
    llm_reported = int(row.get("llm_lines") or 0) > 0
    asr_seconds = float(row.get("asr_seconds") or 0.0) if asr_reported else None
    return {
        "calls": int(row.get("calls") or 0),
        "asr_seconds": None if asr_seconds is None else round(asr_seconds, 2),
        "asr_minutes": None if asr_seconds is None else round(asr_seconds / 60, 2),
        "tts_characters": int(row.get("tts_characters") or 0) if tts_reported else None,
        "llm_prompt_tokens": int(row.get("llm_prompt_tokens") or 0) if llm_reported else None,
        "llm_completion_tokens": (
            int(row.get("llm_completion_tokens") or 0) if llm_reported else None
        ),
        "llm_total_tokens": int(row.get("llm_total_tokens") or 0) if llm_reported else None,
        "reported": {"asr": asr_reported, "tts": tts_reported, "llm": llm_reported},
    }


def get_usage(
    org_id: str, start: date, end: date, group_by: GroupBy
) -> dict[str, Any]:
    """Usage of ``org_id`` for the inclusive date range ``start``..``end``."""
    collection = get_database()[COLLECTION]
    groups = [
        {"key": str(row["_id"]), **_metrics_from_row(row)}
        for row in collection.aggregate(build_pipeline(org_id, start, end, group_by))
    ]
    total_row = next(
        iter(collection.aggregate(build_pipeline(org_id, start, end, "total"))), {}
    )
    return {
        "org_id": org_id,
        "from_date": start.isoformat(),
        "to_date": end.isoformat(),
        "group_by": group_by,
        "groups": groups,
        "totals": _metrics_from_row(total_row),
    }
