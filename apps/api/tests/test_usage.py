"""GET /api/v1/usage and the usage stored with call metrics."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from app.auth import get_current_user
from app.database_init import _ensure_call_metrics
from app.routers import usage
from app.services import usage_service
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_call_metrics import _METRICS_STORE, _patch_metrics_db
from test_call_artifacts import _CALL_STORE, _make_client, _sample_call_doc


def _client(org_id: str | None = "org-1") -> TestClient:
    app = FastAPI()
    app.include_router(usage.router, prefix="/api/v1")
    app.dependency_overrides[get_current_user] = lambda: {
        "email": "a@example.com",
        "org_id": org_id,
        "role": "admin",
    }
    return TestClient(app)


def _row(key: Any = "2026-03-01", **overrides: Any) -> dict[str, Any]:
    row: dict[str, Any] = {
        "_id": key,
        "calls": 2,
        "asr_seconds": 90.0,
        "asr_lines": 2,
        "tts_characters": 500,
        "tts_lines": 2,
        "llm_prompt_tokens": 1000,
        "llm_completion_tokens": 200,
        "llm_total_tokens": 1200,
        "llm_lines": 2,
    }
    row.update(overrides)
    return row


@pytest.fixture
def aggregate():
    """Replace the collection; ``pipelines`` records each pipeline sent to it."""
    pipelines: list[list[dict[str, Any]]] = []
    state: dict[str, Any] = {"groups": [], "total": {}}

    def run(pipeline: list[dict[str, Any]]):
        pipelines.append(pipeline)
        is_total = pipeline[-3]["$group"]["_id"]["k"] == "all"
        return iter([state["total"]] if is_total and state["total"] else [] if is_total else state["groups"])

    collection = MagicMock()
    collection.aggregate.side_effect = run
    db = {usage_service.COLLECTION: collection}
    with patch("app.services.usage_service.get_database", return_value=db):
        yield state, pipelines


def test_groups_and_totals_are_shaped_with_minutes(aggregate) -> None:
    state, _ = aggregate
    state["groups"] = [_row("2026-03-01"), _row("2026-03-02", asr_seconds=30.0)]
    state["total"] = _row("all", calls=4, asr_seconds=120.0)

    body = _client().get("/api/v1/usage?from=2026-03-01&to=2026-03-02").json()

    assert body["org_id"] == "org-1"
    assert (body["from"], body["to"], body["group_by"]) == ("2026-03-01", "2026-03-02", "day")
    first = body["groups"][0]
    assert first["key"] == "2026-03-01"
    assert first["asr_seconds"] == 90.0 and first["asr_minutes"] == 1.5
    assert first["tts_characters"] == 500
    assert first["llm_prompt_tokens"] == 1000 and first["llm_total_tokens"] == 1200
    assert first["reported"] == {"asr": True, "tts": True, "llm": True}
    assert body["totals"]["calls"] == 4 and body["totals"]["asr_minutes"] == 2.0


def test_minutes_are_rounded_to_two_decimals(aggregate) -> None:
    state, _ = aggregate
    state["groups"] = [_row(asr_seconds=100.0)]
    body = _client().get("/api/v1/usage?from=2026-03-01&to=2026-03-01").json()
    assert body["groups"][0]["asr_minutes"] == 1.67


def test_tokens_nobody_reported_are_null_not_zero(aggregate) -> None:
    state, _ = aggregate
    state["groups"] = [
        _row(
            "bodhan",
            llm_prompt_tokens=0,
            llm_completion_tokens=0,
            llm_total_tokens=0,
            llm_lines=0,
        )
    ]
    body = _client().get("/api/v1/usage?group_by=provider").json()
    group = body["groups"][0]
    assert group["llm_prompt_tokens"] is None
    assert group["llm_completion_tokens"] is None
    assert group["llm_total_tokens"] is None
    assert group["reported"]["llm"] is False
    assert group["reported"]["asr"] is True


def test_calls_without_usage_count_as_calls_but_report_nothing(aggregate) -> None:
    state, _ = aggregate
    state["groups"] = [
        {"_id": "2026-03-01", "calls": 3, "asr_seconds": 0, "asr_lines": 0,
         "tts_characters": 0, "tts_lines": 0, "llm_prompt_tokens": 0,
         "llm_completion_tokens": 0, "llm_total_tokens": 0, "llm_lines": 0}
    ]
    group = _client().get("/api/v1/usage").json()["groups"][0]
    assert group["calls"] == 3
    assert group["asr_seconds"] is None and group["asr_minutes"] is None
    assert group["tts_characters"] is None
    assert group["reported"] == {"asr": False, "tts": False, "llm": False}


def test_empty_range_gives_no_groups_and_empty_totals(aggregate) -> None:
    body = _client().get("/api/v1/usage").json()
    assert body["groups"] == []
    assert body["totals"]["calls"] == 0
    assert body["totals"]["asr_minutes"] is None


def test_org_comes_from_the_token_and_a_query_parameter_is_ignored(aggregate) -> None:
    _, pipelines = aggregate
    response = _client("org-1").get("/api/v1/usage?org_id=org-2&from=2026-03-01&to=2026-03-02")
    assert response.status_code == 200
    assert response.json()["org_id"] == "org-1"
    assert pipelines  # every pipeline filters on the token's org
    for pipeline in pipelines:
        assert pipeline[0]["$match"]["org_id"] == "org-1"


def test_two_orgs_get_pipelines_for_their_own_org_only(aggregate) -> None:
    _, pipelines = aggregate
    _client("org-A").get("/api/v1/usage")
    _client("org-B").get("/api/v1/usage")
    orgs = [p[0]["$match"]["org_id"] for p in pipelines]
    assert orgs == ["org-A", "org-A", "org-B", "org-B"]


def test_a_token_without_an_org_is_rejected(aggregate) -> None:
    assert _client(None).get("/api/v1/usage").status_code == 400


def test_range_is_inclusive_of_the_last_day(aggregate) -> None:
    _, pipelines = aggregate
    _client().get("/api/v1/usage?from=2026-03-01&to=2026-03-31")
    window = pipelines[0][0]["$match"]["recorded_at"]
    assert window == {"$gte": "2026-03-01T00:00:00", "$lt": "2026-04-01T00:00:00"}


def test_default_range_is_the_last_30_days_ending_today(aggregate) -> None:
    _, pipelines = aggregate
    today = datetime.now(timezone.utc).date()
    body = _client().get("/api/v1/usage").json()
    assert body["to"] == today.isoformat()
    assert (today - date.fromisoformat(body["from"])).days == 29


@pytest.mark.parametrize(
    "query",
    [
        "from=not-a-date",
        "to=2026-13-40",
        "from=2026-03-05&to=2026-03-01",
        "from=2024-01-01&to=2026-03-01",
        "group_by=org",
        "to=9999-12-31",
        "from=9999-12-31&to=9999-12-31",
    ],
)
def test_bad_parameters_are_422(aggregate, query: str) -> None:
    assert _client().get(f"/api/v1/usage?{query}").status_code == 422


@pytest.mark.parametrize("group_by", ["day", "provider", "model"])
def test_group_by_changes_the_group_key(aggregate, group_by: str) -> None:
    _, pipelines = aggregate
    _client().get(f"/api/v1/usage?group_by={group_by}")
    key = pipelines[0][-3]["$group"]["_id"]["k"]
    expected = {
        "day": {"$substr": ["$recorded_at", 0, 10]},
        "provider": usage_service.PROVIDER_KEY,
        "model": usage_service.MODEL_KEY,
    }[group_by]
    assert key == expected


def test_unknown_model_group_is_shown_as_unknown(aggregate) -> None:
    state, _ = aggregate
    state["groups"] = [_row("unknown", asr_lines=0, asr_seconds=0, llm_lines=0)]
    group = _client().get("/api/v1/usage?group_by=model").json()["groups"][0]
    assert group["key"] == "unknown" and group["tts_characters"] == 500


def test_label_keys_never_call_a_string_function_on_unchecked_input() -> None:
    # $strLenCP raises on a non-string (and $cond evaluates both branches), so
    # one badly stored doc would fail the whole org's aggregation.
    for key, field in ((usage_service.MODEL_KEY, "$usage.model"), (usage_service.PROVIDER_KEY, "$usage.provider")):
        assert "$strLenCP" not in str(key)
        condition, then, otherwise = key["$cond"]
        assert {"$eq": [{"$type": field}, "string"]} in condition["$and"]
        assert {"$ne": [field, ""]} in condition["$and"]
        assert (then, otherwise) == (field, "unknown")


def test_only_day_and_total_keep_calls_with_no_usage() -> None:
    kept = {
        g: usage_service.build_pipeline("o", date(2026, 3, 1), date(2026, 3, 1), g)[2]["$unwind"][
            "preserveNullAndEmptyArrays"
        ]
        for g in ("day", "provider", "model", "total")
    }
    assert kept == {"day": True, "provider": False, "model": False, "total": True}


# --- stored with the call metrics -----------------------------------------


@_patch_metrics_db("app.services.call_metrics_service.get_database")
@_patch_metrics_db("app.services.call_log_service.get_database")
def test_usage_is_stored_with_the_call_metrics_and_returned(
    _call_log_db: MagicMock, _metrics_db: MagicMock
) -> None:
    _CALL_STORE.clear()
    _METRICS_STORE.clear()
    _CALL_STORE["call-abc-123"] = _sample_call_doc()
    line = {"stage": "stt", "processor": "BodhanSTTService#2", "provider": "bodhan",
            "model": "indic-transcribe", "audio_seconds": 52.26, "events": 3}
    client = _make_client()

    response = client.put("/api/v1/calls/call-abc-123/metrics", json={"usage": [line]})

    assert response.status_code == 200
    assert _METRICS_STORE["call-abc-123"]["usage"] == [{**line}]
    assert response.json()["usage"] == [line]


@_patch_metrics_db("app.services.call_metrics_service.get_database")
@_patch_metrics_db("app.services.call_log_service.get_database")
def test_usage_is_write_once(_call_log_db: MagicMock, _metrics_db: MagicMock) -> None:
    _CALL_STORE.clear()
    _METRICS_STORE.clear()
    _CALL_STORE["call-abc-123"] = _sample_call_doc()
    client = _make_client()
    first = {"stage": "tts", "provider": "bodhan", "characters": 10}
    client.put("/api/v1/calls/call-abc-123/metrics", json={"usage": [first]})
    client.put(
        "/api/v1/calls/call-abc-123/metrics",
        json={"usage": [{"stage": "tts", "provider": "bodhan", "characters": 999}]},
    )
    assert _METRICS_STORE["call-abc-123"]["usage"] == [first]


@_patch_metrics_db("app.services.call_metrics_service.get_database")
@_patch_metrics_db("app.services.call_log_service.get_database")
def test_a_call_without_usage_still_stores(_call_log_db: MagicMock, _metrics_db: MagicMock) -> None:
    _CALL_STORE.clear()
    _METRICS_STORE.clear()
    _CALL_STORE["call-abc-123"] = _sample_call_doc()
    response = _make_client().put("/api/v1/calls/call-abc-123/metrics", json={"summary": {}})
    assert response.status_code == 200
    assert response.json()["usage"] == []


def test_org_recorded_at_index_is_created_idempotently() -> None:
    collection = MagicMock()
    db = MagicMock()
    db.__getitem__.return_value = collection
    _ensure_call_metrics(db, {"CallMetrics"})
    _ensure_call_metrics(db, {"CallMetrics"})
    names = [c.kwargs["name"] for c in collection.create_index.call_args_list]
    assert names.count("org_recorded_at_index") == 2  # same name each time: a no-op in Mongo
    keys = [c.args[0] for c in collection.create_index.call_args_list if c.kwargs["name"] == "org_recorded_at_index"]
    assert keys[0] == [("org_id", 1), ("recorded_at", 1)]


# --- usage lines are validated when written ----------------------------------

_GOOD = {"stage": "stt", "processor": "BodhanSTTService#2", "provider": "bodhan",
         "model": "indic-transcribe", "audio_seconds": 1.5, "events": 1}


def _put(usage: Any):
    return _make_client().put("/api/v1/calls/call-abc-123/metrics", json={"usage": usage})


@pytest.mark.parametrize(
    "bad",
    [
        {**_GOOD, "model": 5},
        {**_GOOD, "provider": {"x": 1}},
        {**_GOOD, "stage": "asr"},
        {**_GOOD, "stage": None},
        {**_GOOD, "audio_seconds": -1},
        {**_GOOD, "audio_seconds": "abc"},
        {**_GOOD, "audio_seconds": 1e12},
        {**_GOOD, "characters": -5},
        {**_GOOD, "prompt_tokens": 2**70},
        {**_GOOD, "events": -1},
        "not-a-line",
        7,
    ],
)
@_patch_metrics_db("app.services.call_metrics_service.get_database")
@_patch_metrics_db("app.services.call_log_service.get_database")
def test_a_bad_usage_line_is_rejected_and_nothing_is_stored(
    _call_log_db: MagicMock, _metrics_db: MagicMock, bad: Any
) -> None:
    _CALL_STORE.clear()
    _METRICS_STORE.clear()
    _CALL_STORE["call-abc-123"] = _sample_call_doc()
    assert _put([_GOOD, bad]).status_code == 422
    assert _METRICS_STORE == {}


@_patch_metrics_db("app.services.call_metrics_service.get_database")
@_patch_metrics_db("app.services.call_log_service.get_database")
def test_nan_and_infinity_are_rejected_with_422_not_a_server_error(
    _call_log_db: MagicMock, _metrics_db: MagicMock
) -> None:
    from app.auth import verify_api_key
    from app.main import app as real_app
    from app.routers import calls
    from app.utils.validation import validation_error_handler
    from fastapi.exceptions import RequestValidationError

    # main.py installs the handler; a bare test app needs it too.
    assert real_app.exception_handlers[RequestValidationError] is validation_error_handler
    _CALL_STORE.clear()
    _METRICS_STORE.clear()
    _CALL_STORE["call-abc-123"] = _sample_call_doc()
    app = FastAPI()
    app.include_router(calls.router, prefix="/api/v1")
    app.add_exception_handler(RequestValidationError, validation_error_handler)
    app.dependency_overrides[get_current_user] = lambda: {"email": "a@b.c", "org_id": "org-1", "role": "admin"}
    app.dependency_overrides[verify_api_key] = lambda: True
    client = TestClient(app)
    for literal in ("NaN", "Infinity", "-Infinity"):
        response = client.put(
            "/api/v1/calls/call-abc-123/metrics",
            content=f'{{"usage":[{{"stage":"stt","audio_seconds":{literal}}}]}}',
            headers={"content-type": "application/json"},
        )
        assert response.status_code == 422, literal
        assert "finite" in response.text
    assert _METRICS_STORE == {}


@_patch_metrics_db("app.services.call_metrics_service.get_database")
@_patch_metrics_db("app.services.call_log_service.get_database")
def test_too_many_usage_lines_are_rejected(_call_log_db: MagicMock, _metrics_db: MagicMock) -> None:
    _CALL_STORE.clear()
    _CALL_STORE["call-abc-123"] = _sample_call_doc()
    assert _put([_GOOD] * 101).status_code == 422


@_patch_metrics_db("app.services.call_metrics_service.get_database")
@_patch_metrics_db("app.services.call_log_service.get_database")
def test_a_runtime_line_is_stored_as_sent_and_unknown_keys_are_dropped(
    _call_log_db: MagicMock, _metrics_db: MagicMock
) -> None:
    _CALL_STORE.clear()
    _METRICS_STORE.clear()
    _CALL_STORE["call-abc-123"] = _sample_call_doc()
    llm = {"stage": "llm", "processor": "OpenAILLMService#4", "provider": "openai", "model": "unknown",
           "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
           "cache_read_input_tokens": None, "reasoning_tokens": None, "events": 1}
    assert _put([llm, {**_GOOD, "surprise": "x"}]).status_code == 200
    stored = _METRICS_STORE["call-abc-123"]["usage"]
    assert stored[0] == {k: v for k, v in llm.items() if v is not None}
    assert stored[1] == _GOOD


def test_the_earliest_day_with_the_default_range_is_422_not_a_server_error(aggregate) -> None:
    # 29 days before 0001-01-01 does not exist.
    assert _client().get("/api/v1/usage?to=0001-01-01").status_code == 422


def test_the_handler_is_a_plain_function_so_the_blocking_aggregation_runs_in_a_thread() -> None:
    import inspect

    assert not inspect.iscoroutinefunction(usage.get_org_usage)


def test_the_scan_reads_only_what_it_sums() -> None:
    pipeline = usage_service.build_pipeline("o", date(2026, 3, 1), date(2026, 3, 2), "day")
    assert "$match" in pipeline[0] and pipeline[0]["$match"]["org_id"] == "o"
    projected = pipeline[1]["$project"]
    assert not {"turns", "latencies", "transport", "summary"} & set(projected)
    assert {"call_id", "recorded_at", "usage.stage"} <= set(projected)
