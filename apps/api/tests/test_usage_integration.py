"""Usage aggregation against a real FerretDB / DocumentDB.

Uses a throwaway database that is dropped afterwards. Run with:

    USAGE_TEST_MONGODB_URI=mongodb://admin:<password>@localhost:27018/ \\
    python -m pytest apps/api/tests/test_usage_integration.py -q
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any
from unittest.mock import patch

import pytest
from app.database_init import _ensure_call_metrics
from app.services import usage_service
from pymongo import MongoClient
from pymongo.database import Database

MONGODB_URI = os.getenv("USAGE_TEST_MONGODB_URI", "")

pytestmark = pytest.mark.skipif(
    not MONGODB_URI, reason="Set USAGE_TEST_MONGODB_URI to run usage integration tests"
)


def _stt(seconds: float, model: str = "indic-transcribe") -> dict[str, Any]:
    return {"stage": "stt", "processor": "BodhanSTTService#1", "provider": "bodhan",
            "model": model, "characters": 0, "audio_seconds": seconds, "events": 1}


def _tts(chars: int) -> dict[str, Any]:
    return {"stage": "tts", "processor": "BodhanTTSService#2", "provider": "bodhan",
            "model": "indic-speak", "characters": chars, "audio_seconds": 0.0, "events": 1}


def _llm(prompt: int, completion: int) -> dict[str, Any]:
    return {"stage": "llm", "processor": "OpenAILLMService#3", "provider": "openai",
            "model": "gemma-4", "prompt_tokens": prompt, "completion_tokens": completion,
            "total_tokens": prompt + completion, "events": 1}


def _doc(org: str, call: str, day: str, usage: list[dict[str, Any]] | None) -> dict[str, Any]:
    doc: dict[str, Any] = {"org_id": org, "call_id": call,
                           "recorded_at": f"{day}T10:30:00.123456+00:00"}
    if usage is not None:
        doc["usage"] = usage
    return doc


@pytest.fixture(scope="module")
def db() -> Iterator[Database]:
    client: MongoClient = MongoClient(MONGODB_URI, serverSelectionTimeoutMS=3000)
    database = client[f"usage_test_{uuid.uuid4().hex[:8]}"]
    _ensure_call_metrics(database, set())
    database["CallMetrics"].insert_many(
        [
            _doc("A", "a1", "2026-03-01", [_stt(60), _tts(100), _llm(1000, 100)]),
            _doc("A", "a2", "2026-03-01", [_stt(30), _stt(30, "other"), _tts(50)]),
            _doc("A", "a3", "2026-03-02", [_stt(120)]),
            _doc("A", "a4", "2026-03-03", None),  # an old call: no usage at all
            _doc("A", "a5", "2026-03-03", []),
            _doc("A", "a6", "2026-03-04", [_stt(600)]),  # outside the range below
            _doc("B", "b1", "2026-03-01", [_stt(9999), _tts(9999), _llm(9999, 9999)]),
            # Poisoned docs written before validation existed: one bad doc must not
            # break the org's usage or /metrics.
            _doc("P", "p1", "2026-03-01", [_stt(60), {**_tts(5), "model": 5}]),
            _doc("P", "p2", "2026-03-01", [{**_stt(30), "provider": {"x": 1}, "model": ["a"]}]),
            _doc("P", "p3", "2026-03-01", [{**_stt(1), "audio_seconds": "abc"}, {"stage": 7}]),
            _doc("P", "p4", "2026-03-01", "garbage"),
            _doc("P", "p5", "2026-03-01", [1, 2, None]),
            # Docs whose adapter exposed no model name: null, blank, or missing.
            _doc("C", "c1", "2026-03-01", [{**_tts(10), "model": None}]),
            _doc("C", "c2", "2026-03-01", [{**_tts(20), "model": ""}]),
            _doc("C", "c3", "2026-03-01", [{k: v for k, v in _tts(30).items() if k != "model"}]),
        ]
    )
    try:
        yield database
    finally:
        client.drop_database(database.name)
        client.close()


@pytest.fixture
def usage(db: Database):
    with patch("app.services.usage_service.get_database", return_value=db):
        yield lambda org, group_by="day": usage_service.get_usage(
            org, date(2026, 3, 1), date(2026, 3, 3), group_by
        )


def test_totals_for_one_org_ignore_other_orgs_and_dates(usage) -> None:
    totals = usage("A")["totals"]
    assert totals["calls"] == 5
    assert totals["asr_seconds"] == 240.0 and totals["asr_minutes"] == 4.0
    assert totals["tts_characters"] == 150
    assert (totals["llm_prompt_tokens"], totals["llm_total_tokens"]) == (1000, 1100)


def test_org_b_sees_only_its_own_calls(usage) -> None:
    totals = usage("B")["totals"]
    assert totals["calls"] == 1 and totals["asr_seconds"] == 9999.0
    assert usage("nobody")["totals"]["calls"] == 0


def test_by_day_counts_a_call_once_and_keeps_calls_without_usage(usage) -> None:
    groups = {g["key"]: g for g in usage("A")["groups"]}
    assert list(groups) == ["2026-03-01", "2026-03-02", "2026-03-03"]
    assert groups["2026-03-01"]["calls"] == 2  # a2 has two STT lines, still one call
    assert groups["2026-03-01"]["asr_seconds"] == 120.0
    assert groups["2026-03-02"]["reported"] == {"asr": True, "tts": False, "llm": False}
    assert groups["2026-03-02"]["llm_total_tokens"] is None
    assert groups["2026-03-03"]["calls"] == 2
    assert groups["2026-03-03"]["asr_seconds"] is None


def test_by_provider_and_model(usage) -> None:
    providers = {g["key"]: g for g in usage("A", "provider")["groups"]}
    assert set(providers) == {"bodhan", "openai"}
    assert providers["bodhan"]["asr_seconds"] == 240.0
    assert providers["bodhan"]["llm_total_tokens"] is None  # bodhan reports no tokens
    assert providers["openai"]["llm_total_tokens"] == 1100
    assert providers["openai"]["asr_seconds"] is None
    models = {g["key"]: g for g in usage("A", "model")["groups"]}
    assert models["other"]["asr_seconds"] == 30.0
    assert models["indic-transcribe"]["asr_seconds"] == 210.0


def test_the_org_recorded_at_index_exists(db: Database) -> None:
    assert "org_recorded_at_index" in db["CallMetrics"].index_information()


def test_metrics_snapshot_sums_every_org_from_the_database(db: Database) -> None:
    from app.services.usage_metrics import fetch_snapshot

    db["Organizations"].insert_many(
        [{"org_id": "A", "name": "Org A"}, {"org_id": "B", "name": "Org B"}]
    )
    with patch("app.services.usage_metrics.get_database", return_value=db):
        snapshot = fetch_snapshot()
    assert snapshot["names"] == {"A": "Org A", "B": "Org B"}
    assert {k: v for k, v in snapshot["calls"].items() if k != "P"} == {"A": 6, "B": 1, "C": 3}
    rows = {(r["org_id"], r["provider"], r["model"]): r for r in snapshot["usage"]}
    stt = rows[("A", "bodhan", "indic-transcribe")]
    assert stt["asr_seconds"] == 60 + 30 + 120 + 600 and stt["asr_lines"] == 4
    assert rows[("A", "bodhan", "other")]["asr_seconds"] == 30
    assert rows[("A", "openai", "gemma-4")]["llm_prompt_tokens"] == 1000
    assert rows[("A", "openai", "gemma-4")]["tts_lines"] == 0
    assert rows[("B", "bodhan", "indic-speak")]["tts_characters"] == 9999


def test_a_missing_or_blank_model_is_grouped_as_unknown(usage, db: Database) -> None:
    models = {g["key"]: g for g in usage("C", "model")["groups"]}
    assert list(models) == ["unknown"]
    assert models["unknown"]["tts_characters"] == 60 and models["unknown"]["calls"] == 3
    from app.services.usage_metrics import fetch_snapshot

    with patch("app.services.usage_metrics.get_database", return_value=db):
        rows = [r for r in fetch_snapshot()["usage"] if r["org_id"] == "C"]
    assert [(r["model"], r["tts_characters"]) for r in rows] == [("unknown", 60)]


def test_poisoned_stored_docs_do_not_break_the_usage_endpoint(usage) -> None:
    totals = usage("P")["totals"]
    assert totals["calls"] == 5
    assert totals["asr_seconds"] == 90.0  # the two numeric lines; "abc" is ignored
    assert totals["tts_characters"] == 5
    for group_by in ("day", "provider", "model"):
        assert usage("P", group_by)["groups"]
    models = {g["key"] for g in usage("P", "model")["groups"]}
    assert models <= {"indic-transcribe", "indic-speak", "unknown"} and "unknown" in models


def test_poisoned_stored_docs_do_not_break_the_metrics_snapshot(db: Database) -> None:
    from app.services.usage_metrics import fetch_snapshot

    with patch("app.services.usage_metrics.get_database", return_value=db):
        snapshot = fetch_snapshot()
    rows = [r for r in snapshot["usage"] if r["org_id"] == "P"]
    assert sum(r["asr_seconds"] for r in rows) == 90.0
    assert {r["model"] for r in rows} <= {"indic-transcribe", "indic-speak", "unknown"}
    assert snapshot["calls"]["P"] == 5
