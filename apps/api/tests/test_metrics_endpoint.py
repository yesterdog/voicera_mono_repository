"""GET /metrics: token protection, text format, caching and failure handling."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from app.config import settings
from app.routers import metrics
from app.services.usage_metrics import UsageCollector, make_registry
from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

TOKEN = "scrape-token-for-tests"


def _snapshot() -> dict[str, Any]:
    return {
        "names": {"org-1": "Acme Health", "org-2": 'Quote "Co"'},
        "usage": [
            {"org_id": "org-1", "provider": "bodhan", "model": "indic-transcribe",
             "asr_seconds": 90.5, "asr_lines": 2, "tts_characters": 0, "tts_lines": 0,
             "llm_prompt_tokens": 0, "llm_completion_tokens": 0, "llm_lines": 0},
            {"org_id": "org-1", "provider": "bodhan", "model": "indic-speak",
             "asr_seconds": 0, "asr_lines": 0, "tts_characters": 462, "tts_lines": 1,
             "llm_prompt_tokens": 0, "llm_completion_tokens": 0, "llm_lines": 0},
            {"org_id": "org-1", "provider": "openai", "model": "gemma-4",
             "asr_seconds": 0, "asr_lines": 0, "tts_characters": 0, "tts_lines": 0,
             "llm_prompt_tokens": 1000, "llm_completion_tokens": 200, "llm_lines": 3},
            {"org_id": "org-2", "provider": "bodhan", "model": "indic-transcribe",
             "asr_seconds": 12.0, "asr_lines": 1, "tts_characters": 0, "tts_lines": 0,
             "llm_prompt_tokens": 0, "llm_completion_tokens": 0, "llm_lines": 0},
        ],
        "calls": {"org-1": 7, "org-2": 1},
    }


class _Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def setup(monkeypatch: pytest.MonkeyPatch):
    fetches: list[int] = []
    behaviour: dict[str, Any] = {"snapshot": _snapshot(), "error": None}

    def fetch() -> dict[str, Any]:
        fetches.append(1)
        if behaviour["error"]:
            raise behaviour["error"]
        return behaviour["snapshot"]

    clock = _Clock()
    registry = make_registry(UsageCollector(fetch=fetch, ttl=lambda: 30.0, clock=clock))
    monkeypatch.setattr(metrics, "REGISTRY", registry)
    monkeypatch.setattr(metrics, "render", lambda registry=registry: metrics.generate_latest(registry))
    monkeypatch.setattr(settings, "METRICS_TOKEN", TOKEN)
    app = FastAPI()
    app.include_router(metrics.router)
    return TestClient(app), fetches, behaviour, clock


def _get(client: TestClient, token: str | None = TOKEN):
    headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
    return client.get("/metrics", headers=headers)


def test_disabled_when_no_token_is_configured(setup, monkeypatch) -> None:
    client, fetches, *_ = setup
    monkeypatch.setattr(settings, "METRICS_TOKEN", "")
    assert _get(client).status_code == 404
    assert _get(client, "").status_code == 404
    assert fetches == []  # never touched the database


def test_a_token_is_required(setup) -> None:
    client, fetches, *_ = setup
    assert _get(client, None).status_code == 401
    assert _get(client, "wrong").status_code == 401
    assert client.get("/metrics", headers={"Authorization": TOKEN}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": f"Basic {TOKEN}"}).status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer \u00e9\u00e9".encode()}).status_code == 401
    assert _get(client, None).headers["www-authenticate"] == "Bearer"
    assert fetches == []


def test_the_right_token_returns_prometheus_text(setup) -> None:
    client, *_ = setup
    response = _get(client)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    assert response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"


def _samples(text: str) -> dict[tuple[str, tuple[tuple[str, str], ...]], float]:
    """Parse exposition text with the reference parser: (name, sorted labels) -> value."""
    out = {}
    for family in text_string_to_metric_families(text):
        for sample in family.samples:
            out[(sample.name, tuple(sorted(sample.labels.items())))] = sample.value
    return out


def _key(name: str, **labels: str) -> tuple[str, tuple[tuple[str, str], ...]]:
    return name, tuple(sorted(labels.items()))


def test_series_for_a_fake_dataset(setup) -> None:
    client, *_ = setup
    response = _get(client)
    samples = _samples(response.text)
    org1 = {"org_id": "org-1", "org_name": "Acme Health"}
    assert samples[_key("voicera_usage_asr_seconds_total", **org1, provider="bodhan", model="indic-transcribe")] == 90.5
    assert samples[_key("voicera_usage_tts_characters_total", **org1, provider="bodhan", model="indic-speak")] == 462
    llm = {**org1, "provider": "openai", "model": "gemma-4"}
    assert samples[_key("voicera_usage_llm_tokens_total", **llm, kind="prompt")] == 1000
    assert samples[_key("voicera_usage_llm_tokens_total", **llm, kind="completion")] == 200
    assert samples[_key("voicera_calls_total", **org1)] == 7
    assert samples[_key("voicera_calls_total", org_id="org-2", org_name='Quote "Co"')] == 1
    assert samples[_key("voicera_usage_stale")] == 0
    assert "# TYPE voicera_usage_asr_seconds_total counter" in response.text
    assert len(samples) == 8


def test_a_stage_nobody_reported_has_no_series(setup) -> None:
    client, *_ = setup
    text = _get(client).text
    # bodhan reported no tokens and openai no audio: no zero-valued stand-ins.
    samples = _samples(text)
    names_by_provider = {}
    for name, labels in samples:
        names_by_provider.setdefault(dict(labels).get("provider"), set()).add(name)
    assert names_by_provider["openai"] == {"voicera_usage_llm_tokens_total"}
    assert "voicera_usage_llm_tokens_total" not in names_by_provider["bodhan"]
    assert not any(n == "voicera_usage_tts_characters_total" and dict(l)["org_id"] == "org-2" for n, l in samples)


def test_a_model_the_adapter_never_named_is_labelled_unknown(setup) -> None:
    client, _, behaviour, _ = setup
    behaviour["snapshot"] = {
        "names": {"org-1": "Acme"},
        "usage": [{"org_id": "org-1", "provider": "bodhan", "model": "unknown",
                   "asr_seconds": 0, "asr_lines": 0, "tts_characters": 462, "tts_lines": 1,
                   "llm_prompt_tokens": 0, "llm_completion_tokens": 0, "llm_lines": 0}],
        "calls": {"org-1": 1},
    }
    samples = _samples(_get(client).text)
    key = _key("voicera_usage_tts_characters_total", org_id="org-1", org_name="Acme", provider="bodhan", model="unknown")
    assert samples[key] == 462


def test_no_identifying_labels(setup) -> None:
    client, *_ = setup
    text = _get(client).text
    for forbidden in ("call_id", "phone", "transcript", "user", "email"):
        assert forbidden not in text


def test_scrapes_inside_the_cache_window_hit_the_database_once(setup) -> None:
    client, fetches, _, clock = setup
    for _ in range(5):
        assert _get(client).status_code == 200
    assert len(fetches) == 1
    clock.now += 29.0
    _get(client)
    assert len(fetches) == 1
    clock.now += 2.0  # past 30 s
    _get(client)
    assert len(fetches) == 2


def test_cache_picks_up_new_data_after_it_expires(setup) -> None:
    client, _, behaviour, clock = setup
    key = _key("voicera_calls_total", org_id="org-1", org_name="Acme Health")
    assert _samples(_get(client).text)[key] == 7
    behaviour["snapshot"] = {**_snapshot(), "calls": {"org-1": 8}}
    clock.now += 31.0
    assert _samples(_get(client).text)[key] == 8


def test_a_database_error_serves_the_previous_result_and_logs(setup, caplog) -> None:
    client, fetches, behaviour, clock = setup
    first = _get(client).text
    behaviour["error"] = RuntimeError("db down")
    clock.now += 31.0
    with caplog.at_level(logging.ERROR, logger="app.services.usage_metrics"):
        response = _get(client)
    assert response.status_code == 200
    assert _samples(response.text)[_key("voicera_calls_total", org_id="org-1", org_name="Acme Health")] == 7
    assert _samples(response.text)[_key("voicera_usage_stale")] == 1
    assert _samples(first)[_key("voicera_usage_stale")] == 0
    assert "Usage metrics refresh failed" in caplog.text
    # not retried on every scrape while the database is down
    _get(client)
    assert len(fetches) == 2
    # and recovery is picked up once the window passes
    behaviour["error"] = None
    clock.now += 31.0
    assert _samples(_get(client).text)[_key("voicera_usage_stale")] == 0


def test_a_database_error_with_nothing_cached_still_answers(setup) -> None:
    client, _, behaviour, _ = setup
    behaviour["error"] = RuntimeError("db down")
    response = _get(client)
    assert response.status_code == 200
    assert "voicera_usage_stale 1.0" in response.text
    assert "voicera_calls_total" not in response.text
