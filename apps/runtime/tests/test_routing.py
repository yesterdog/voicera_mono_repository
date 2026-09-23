"""Runtime routing tests for telephony vs websocket agents."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient


def _telephony_agent(provider: str = "plivo") -> dict[str, Any]:
    return {
        "agent_id": "agent-1",
        "org_id": "org-1",
        "name": "Tel Agent",
        "agent_category": "telephony",
        "telephony": {"provider": provider},
    }


def _websocket_agent() -> dict[str, Any]:
    return {
        "agent_id": "agent-2",
        "org_id": "org-1",
        "name": "WS Agent",
        "agent_category": "websocket",
        "telephony": None,
    }


@patch("apps.runtime.routes.telephony.backend_client.get_agent", new_callable=AsyncMock)
def test_answer_rejects_websocket_agent(
    get_agent_mock: AsyncMock,
    client: TestClient,
) -> None:
    get_agent_mock.return_value = _websocket_agent()

    response = client.post(
        "/answer",
        params={"agent_id": "agent-2", "org_id": "org-1"},
        data={"event": "answer"},
    )

    assert response.status_code == 400
    assert "telephony" in response.text.lower()


@patch("apps.runtime.routes.telephony.backend_client.get_agent", new_callable=AsyncMock)
def test_answer_uses_agent_provider(
    get_agent_mock: AsyncMock,
    client: TestClient,
) -> None:
    get_agent_mock.return_value = _telephony_agent(provider="plivo")

    response = client.post(
        "/answer",
        params={"agent_id": "agent-1", "org_id": "org-1"},
        data={"event": "answer"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    assert "/agent/org-1/agent-1" in response.text
    assert "<Stream" in response.text


@patch("apps.runtime.routes.agent.run_websocket_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.create_web_call", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_websocket_agent_auto_creates_call_id(
    get_agent_mock: AsyncMock,
    create_web_call_mock: AsyncMock,
    run_websocket_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    agent = _websocket_agent()
    get_agent_mock.return_value = agent
    create_web_call_mock.return_value = {"call_id": "call-web-1"}

    with client.websocket_connect("/agent/org-1/agent-2") as websocket:
        websocket.close()

    create_web_call_mock.assert_awaited_once_with("org-1", "agent-2")
    run_websocket_bot_mock.assert_awaited_once()
    _, kwargs = run_websocket_bot_mock.await_args
    assert kwargs["call_id"] == "call-web-1"
    assert kwargs["org_id"] == "org-1"
    assert kwargs["agent"] == agent


@patch("apps.runtime.routes.agent.run_websocket_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.create_web_call", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_call", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_websocket_agent_reuses_query_call_id(
    get_agent_mock: AsyncMock,
    get_call_mock: AsyncMock,
    create_web_call_mock: AsyncMock,
    run_websocket_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    agent = _websocket_agent()
    get_agent_mock.return_value = agent
    get_call_mock.return_value = {
        "call_id": "call-web-existing",
        "call_type": "web",
        "agent_id": "agent-2",
        "custom_variables": {"name": "Jane"},
    }

    with client.websocket_connect(
        "/agent/org-1/agent-2?call_id=call-web-existing"
    ) as websocket:
        websocket.close()

    create_web_call_mock.assert_not_awaited()
    get_call_mock.assert_awaited_once_with("call-web-existing", "org-1")
    run_websocket_bot_mock.assert_awaited_once()
    _, kwargs = run_websocket_bot_mock.await_args
    assert kwargs["call_id"] == "call-web-existing"
    assert kwargs["custom_variables"] == {"name": "Jane"}


@patch("apps.runtime.routes.agent.run_telephony_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_telephony_agent_routes_to_telephony_bot(
    get_agent_mock: AsyncMock,
    run_telephony_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    agent = _telephony_agent(provider="vobiz")
    get_agent_mock.return_value = agent

    start_payload = {
        "event": "start",
        "start": {
            "callSid": "call-123",
            "streamSid": "stream-456",
        },
    }

    with client.websocket_connect("/agent/org-1/agent-1") as websocket:
        websocket.send_json(start_payload)
        websocket.close()

    run_telephony_bot_mock.assert_awaited_once()
    _, kwargs = run_telephony_bot_mock.await_args
    assert kwargs["provider"] == "vobiz"
    assert kwargs["call_sid"] == "call-123"
    assert kwargs["stream_sid"] == "stream-456"
    assert kwargs["agent"] == agent


@patch("apps.runtime.routes.agent.run_telephony_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_telephony_agent_missing_provider_closes_socket(
    get_agent_mock: AsyncMock,
    run_telephony_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    agent = _telephony_agent()
    agent["telephony"] = {}
    get_agent_mock.return_value = agent

    with client.websocket_connect("/agent/org-1/agent-1"):
        pass

    run_telephony_bot_mock.assert_not_awaited()


@patch("apps.runtime.routes.agent.run_telephony_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_neuracx_agent_skips_connected_preamble_before_start(
    get_agent_mock: AsyncMock,
    run_telephony_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    """NeuraCX sends a bare `connected` ack before `start` — the route must
    tolerate it via the provider's registered preamble policy, using
    `room_id` (NeuraCX has no streamSid/streamId) as the stream_sid."""
    agent = _telephony_agent(provider="neuracx")
    get_agent_mock.return_value = agent

    with client.websocket_connect("/agent/org-1/agent-1") as websocket:
        websocket.send_json({"event": "connected"})
        websocket.send_json(
            {
                "event": "start",
                "start": {
                    "room_id": "room-789",
                    "call_id": "call-456",
                    "cli": "+911234567890",
                    "dni": "+919876543210",
                },
            }
        )
        websocket.close()

    run_telephony_bot_mock.assert_awaited_once()
    _, kwargs = run_telephony_bot_mock.await_args
    assert kwargs["provider"] == "neuracx"
    assert kwargs["call_sid"] == "call-456"
    assert kwargs["stream_sid"] == "room-789"


@patch("apps.runtime.routes.agent.run_telephony_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_vobiz_agent_still_rejects_non_start_first_frame(
    get_agent_mock: AsyncMock,
    run_telephony_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    """Regression guard: providers without a registered preamble policy
    (the default) must still require `start` as the very first frame —
    the NeuraCX preamble-skip addition must not loosen this for anyone
    else."""
    agent = _telephony_agent(provider="vobiz")
    get_agent_mock.return_value = agent

    with client.websocket_connect("/agent/org-1/agent-1") as websocket:
        websocket.send_json({"event": "connected"})
        websocket.close()

    run_telephony_bot_mock.assert_not_awaited()


@patch("apps.runtime.routes.agent.run_telephony_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_voicelink_agent_start_is_first_frame_no_preamble(
    get_agent_mock: AsyncMock,
    run_telephony_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    """VoiceLink sends `start` as the literal first frame — confirmed from a
    real captured call, sequence_number 0, no `connected` ack first (unlike
    NeuraCX). Registering a skip_events={"connected"} preamble policy for it
    by analogy with NeuraCX was tried and was wrong: the route would have
    consumed `start` as the preamble and then hung waiting for a second one
    that never arrives. voicelink deliberately has no _PREAMBLE_POLICIES
    entry, falling through to the default (no skips, start_event="start").

    Field shape is the real captured start frame's snake_case
    ``stream_sid``/``call_sid`` inside ``start`` — neither was in
    agent.py's fallback chains before this provider was added."""
    agent = _telephony_agent(provider="voicelink")
    get_agent_mock.return_value = agent

    with client.websocket_connect("/agent/org-1/agent-1") as websocket:
        websocket.send_json(
            {
                "event": "start",
                "sequence_number": 0,
                "stream_sid": "stream_e3c49c6e-b366-4e6f-9681-68c1673c5efd",
                "start": {
                    "stream_sid": "stream_e3c49c6e-b366-4e6f-9681-68c1673c5efd",
                    "call_sid": "e3c49c6e-b366-4e6f-9681-68c1673c5efd",
                    "account_sid": "3561",
                    "from": "9821444300",
                    "to": "919429397693",
                    "media_format": {"encoding": "audio/alaw", "sample_rate": "8000"},
                },
            }
        )
        websocket.close()

    run_telephony_bot_mock.assert_awaited_once()
    _, kwargs = run_telephony_bot_mock.await_args
    assert kwargs["provider"] == "voicelink"
    assert kwargs["call_sid"] == "e3c49c6e-b366-4e6f-9681-68c1673c5efd"
    assert kwargs["stream_sid"] == "stream_e3c49c6e-b366-4e6f-9681-68c1673c5efd"


@patch("apps.runtime.routes.agent.run_telephony_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_voicelink_agent_rejects_connected_as_first_frame(
    get_agent_mock: AsyncMock,
    run_telephony_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    """Companion to the test above: since voicelink has no preamble policy,
    a `connected` event (which VoiceLink never actually sends, but which
    would be silently skipped if a NeuraCX-style policy were mistakenly
    added back) must be rejected as the first frame, same as Vobiz."""
    agent = _telephony_agent(provider="voicelink")
    get_agent_mock.return_value = agent

    with client.websocket_connect("/agent/org-1/agent-1") as websocket:
        websocket.send_json({"event": "connected"})
        websocket.close()

    run_telephony_bot_mock.assert_not_awaited()


@patch("apps.runtime.routes.agent.run_telephony_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.run_websocket_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.create_web_call", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_call", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_browser_client_drives_telephony_agent_with_websocket_pipeline(
    get_agent_mock: AsyncMock,
    get_call_mock: AsyncMock,
    create_web_call_mock: AsyncMock,
    run_websocket_bot_mock: AsyncMock,
    run_telephony_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    """"Test on Browser" on a NeuraCX/Asterisk agent must not wait for the
    provider's text preamble (a browser sends binary audio) — it takes the
    websocket path with the registered web call."""
    get_agent_mock.return_value = _telephony_agent(provider="neuracx")
    get_call_mock.return_value = {
        "call_id": "call-web-tel",
        "call_type": "web",
        "agent_id": "agent-2",
        "custom_variables": {},
    }

    with client.websocket_connect(
        "/agent/org-1/agent-2?call_id=call-web-tel&client=browser"
    ) as websocket:
        websocket.close()

    run_telephony_bot_mock.assert_not_awaited()
    run_websocket_bot_mock.assert_awaited_once()
    _, kwargs = run_websocket_bot_mock.await_args
    assert kwargs["call_id"] == "call-web-tel"
    create_web_call_mock.assert_not_awaited()


@patch("apps.runtime.routes.agent.run_telephony_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.run_websocket_bot", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_call", new_callable=AsyncMock)
@patch("apps.runtime.routes.agent.backend_client.get_agent", new_callable=AsyncMock)
def test_registered_web_call_alone_selects_browser_path_for_telephony_agent(
    get_agent_mock: AsyncMock,
    get_call_mock: AsyncMock,
    run_websocket_bot_mock: AsyncMock,
    run_telephony_bot_mock: AsyncMock,
    client: TestClient,
) -> None:
    get_agent_mock.return_value = _telephony_agent(provider="asterisk")
    get_call_mock.return_value = {
        "call_id": "call-web-tel-2",
        "call_type": "web",
        "agent_id": "agent-2",
    }

    with client.websocket_connect("/agent/org-1/agent-2?call_id=call-web-tel-2") as websocket:
        websocket.close()

    run_telephony_bot_mock.assert_not_awaited()
    run_websocket_bot_mock.assert_awaited_once()
