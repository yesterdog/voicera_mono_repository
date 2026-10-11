"""``/simulator/agent/{org_id}/{agent_id}``: gated simulator entry point."""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
from starlette.websockets import WebSocketDisconnect

from apps.runtime.routes import simulator
from apps.runtime.services.backend import BackendError

START = json.dumps({"event": "start", "start": {"callSid": "c1", "streamSid": "s1"}})
URL = "/simulator/agent/org1/agent1"


def _agent(provider: str = "vobiz", category: str = "telephony") -> dict:
    return {
        "agent_id": "agent1",
        "name": "Loan reminder",
        "agent_category": category,
        "telephony": {"provider": provider},
    }


@pytest.fixture
def backend(monkeypatch):
    fake = AsyncMock()
    fake.get_agent.return_value = _agent()
    monkeypatch.setattr(simulator, "backend_client", fake)
    return fake


@pytest.fixture
def runner(monkeypatch):
    run = AsyncMock()
    monkeypatch.setattr(simulator, "run_telephony_bot", run)
    return run


def _enable(monkeypatch, token: str | None = None) -> None:
    monkeypatch.setenv("SIMULATOR_ENABLED", "1")
    if token is None:
        monkeypatch.delenv("SIMULATOR_TOKEN", raising=False)
    else:
        monkeypatch.setenv("SIMULATOR_TOKEN", token)


def test_disabled_by_default_rejects_before_touching_backend(client, monkeypatch, backend, runner):
    monkeypatch.delenv("SIMULATOR_ENABLED", raising=False)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(URL):
            pass
    backend.get_agent.assert_not_called()
    runner.assert_not_called()


def test_token_required_when_configured(client, monkeypatch, backend, runner):
    _enable(monkeypatch, token="s3cret")
    for headers in ({}, {"X-Simulator-Token": "nope"}):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(URL, headers=headers):
                pass
    # the secret must not be accepted from the URL (it would end up in access logs)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(URL + "?token=s3cret"):
            pass
    runner.assert_not_called()
    with client.websocket_connect(URL, headers={"X-Simulator-Token": "s3cret"}) as ws:
        ws.send_text(START)
        assert json.loads(ws.receive_text())["event"] == "simulator_start"


def test_handshake_announces_wire_format_and_runs_the_pipeline(client, monkeypatch, backend, runner):
    _enable(monkeypatch)
    monkeypatch.setenv("SAMPLE_RATE", "8000")
    with client.websocket_connect(URL) as ws:
        ws.send_text(START)
        hello = json.loads(ws.receive_text())
    assert hello["event"] == "simulator_start"
    assert (hello["provider"], hello["codec"], hello["sample_rate"]) == ("vobiz", "mulaw", 8000)
    assert hello["observer"] is True and isinstance(hello["server_t_ms"], (int, float))

    kwargs = runner.await_args.kwargs
    assert kwargs["org_id"] == "org1" and kwargs["provider"] == "vobiz"
    assert kwargs["call_sid"] == "c1" and kwargs["stream_sid"] == "s1"
    assert kwargs["sample_rate"] == 8000
    assert callable(kwargs["event_sink"])


def test_no_call_log_is_created_for_test_sessions(client, monkeypatch, backend, runner):
    """Test calls must not pollute production call logs/campaign state."""
    _enable(monkeypatch)
    with client.websocket_connect(URL) as ws:
        ws.send_text(START)
        ws.receive_text()
    assert runner.await_args.kwargs["call_id"] is None
    backend.create_inbound_call.assert_not_called()
    backend.get_call.assert_not_called()
    backend.update_call.assert_not_called()


def test_event_sink_writes_json_to_the_client(client, monkeypatch, backend, runner):
    _enable(monkeypatch)

    async def fake_run(websocket, **kwargs):
        await kwargs["event_sink"]({"event": "bot_event", "name": "interruption", "t_ms": 1.0})
        await kwargs["event_sink"]({"event": "transcript", "role": "assistant", "content": "नमस्ते"})

    runner.side_effect = fake_run
    with client.websocket_connect(URL) as ws:
        ws.send_text(START)
        assert json.loads(ws.receive_text())["event"] == "simulator_start"
        assert json.loads(ws.receive_text())["name"] == "interruption"
        assert json.loads(ws.receive_text())["content"] == "नमस्ते"


def test_sixteen_khz_vobiz_is_announced_as_l16(client, monkeypatch, backend, runner):
    _enable(monkeypatch)
    monkeypatch.setenv("SAMPLE_RATE", "16000")
    with client.websocket_connect(URL) as ws:
        ws.send_text(START)
        hello = json.loads(ws.receive_text())
    assert (hello["codec"], hello["sample_rate"]) == ("l16", 16000)


@pytest.mark.parametrize(
    "agent,query",
    [
        (_agent(provider="vi"), ""),            # telephony agent on an unsupported provider
        (_agent(provider=""), ""),              # telephony agent with no provider
        (_agent(category="websocket"), "?provider=twilio"),  # unsupported override
    ],
)
def test_unsupported_wire_format_is_closed_with_a_reason(client, monkeypatch, backend, runner, agent, query):
    _enable(monkeypatch)
    backend.get_agent.return_value = agent
    with client.websocket_connect(URL + query) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1008
    runner.assert_not_called()


def test_websocket_agent_needs_no_telephony_and_defaults_to_vobiz(client, monkeypatch, backend, runner):
    """Browser-category agents have no provider application; the simulator can still
    drive them over a telephony wire format."""
    _enable(monkeypatch)
    monkeypatch.setenv("SAMPLE_RATE", "8000")
    backend.get_agent.return_value = {"agent_id": "agent1", "agent_category": "websocket"}
    with client.websocket_connect(URL) as ws:
        ws.send_text(START)
        hello = json.loads(ws.receive_text())
    assert (hello["provider"], hello["codec"]) == ("vobiz", "mulaw")
    assert runner.await_args.kwargs["provider"] == "vobiz"


def test_provider_query_overrides_the_agents_provider(client, monkeypatch, backend, runner):
    _enable(monkeypatch)
    with client.websocket_connect(URL + "?provider=plivo") as ws:
        ws.send_text(START)
        hello = json.loads(ws.receive_text())
    assert hello["provider"] == "plivo"
    assert runner.await_args.kwargs["provider"] == "plivo"


def test_backend_error_closes_with_1011(client, monkeypatch, backend, runner):
    _enable(monkeypatch)
    backend.get_agent.side_effect = BackendError("agent not found")
    with client.websocket_connect(URL) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1011
    runner.assert_not_called()


@pytest.mark.parametrize("first", [json.dumps({"event": "media"}), "not json"])
def test_first_message_must_be_start(client, monkeypatch, backend, runner, first):
    _enable(monkeypatch)
    with client.websocket_connect(URL) as ws:
        ws.send_text(first)
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_text()
    assert exc.value.code == 1008
    runner.assert_not_called()
