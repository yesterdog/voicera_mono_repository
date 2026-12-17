"""``GET /simulator/stats``: the callee's own view of load, for the load-test tool."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest

from apps.runtime.routes import simulator
from apps.runtime.services.simulator_stats import SimulatorStats, stats

START = json.dumps({"event": "start", "start": {"callSid": "c1", "streamSid": "s1"}})
URL = "/simulator/agent/org1/agent1"


@pytest.fixture(autouse=True)
def fresh_stats(monkeypatch):
    fresh = SimulatorStats()
    monkeypatch.setattr(simulator, "stats", fresh)
    return fresh


@pytest.fixture
def backend(monkeypatch):
    fake = AsyncMock()
    fake.get_agent.return_value = {"agent_id": "agent1", "agent_category": "websocket"}
    monkeypatch.setattr(simulator, "backend_client", fake)
    return fake


def _enable(monkeypatch, token: str | None = None) -> None:
    monkeypatch.setenv("SIMULATOR_ENABLED", "1")
    if token is None:
        monkeypatch.delenv("SIMULATOR_TOKEN", raising=False)
    else:
        monkeypatch.setenv("SIMULATOR_TOKEN", token)


def test_stats_are_hidden_while_the_simulator_is_disabled(client, monkeypatch):
    monkeypatch.delenv("SIMULATOR_ENABLED", raising=False)
    assert client.get("/simulator/stats").status_code == 404


def test_stats_need_the_token_when_one_is_configured(client, monkeypatch):
    _enable(monkeypatch, token="s3cret")
    assert client.get("/simulator/stats").status_code == 403
    assert client.get("/simulator/stats", headers={"X-Simulator-Token": "nope"}).status_code == 403
    # never accepted from the URL: it would end up in access logs
    assert client.get("/simulator/stats?token=s3cret").status_code == 403
    ok = client.get("/simulator/stats", headers={"X-Simulator-Token": "s3cret"})
    assert ok.status_code == 200


def test_stats_report_the_expected_fields(client, monkeypatch):
    _enable(monkeypatch)
    body = client.get("/simulator/stats").json()
    assert body["active_sessions"] == 0 and body["peak_sessions"] == 0
    for key in ("total_sessions", "loop_lag_ms", "cpu_pct", "rss_mb", "open_fds",
                "threads", "cpu_count", "uptime_s", "pid"):
        assert key in body
    assert set(body["loop_lag_ms"]) == {"p50", "p99", "max", "samples"}


def test_session_counter_moves_with_the_connection(client, monkeypatch, backend, fresh_stats):
    _enable(monkeypatch)
    seen = {}

    async def fake_run(websocket, **kwargs):
        seen["during"] = fresh_stats.active
        seen["peak"] = fresh_stats.peak

    monkeypatch.setattr(simulator, "run_telephony_bot", AsyncMock(side_effect=fake_run))
    with client.websocket_connect(URL) as ws:
        ws.send_text(START)
        assert json.loads(ws.receive_text())["event"] == "simulator_start"
    assert seen == {"during": 1, "peak": 1}
    # the session is released when the call ends, and the totals remember it
    assert (fresh_stats.active, fresh_stats.peak, fresh_stats.total) == (0, 1, 1)


def test_counter_is_released_when_the_pipeline_fails(client, monkeypatch, backend, fresh_stats):
    _enable(monkeypatch)
    monkeypatch.setattr(
        simulator, "run_telephony_bot", AsyncMock(side_effect=RuntimeError("boom"))
    )
    with client.websocket_connect(URL) as ws:
        ws.send_text(START)
        ws.receive_text()
    assert fresh_stats.active == 0 and fresh_stats.total == 1


def test_rejected_connections_are_not_counted(client, monkeypatch, backend, fresh_stats):
    monkeypatch.delenv("SIMULATOR_ENABLED", raising=False)
    with pytest.raises(Exception):  # noqa: B017 - starlette raises WebSocketDisconnect
        with client.websocket_connect(URL):
            pass
    assert fresh_stats.total == 0


def test_the_module_singleton_is_what_the_route_uses_by_default():
    assert isinstance(stats, SimulatorStats)


def test_peak_never_drops_and_active_never_goes_negative():
    s = SimulatorStats()
    s.session_started()
    s.session_started()
    s.session_ended()
    s.session_ended()
    s.session_ended()  # a stray extra release must not go below zero
    assert (s.active, s.peak, s.total) == (0, 2, 2)
