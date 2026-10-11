"""/test/agent endpoint wiring. Needs the pinned pipecat (api.* imports it), so it
skips cleanly elsewhere. The real bot pipeline is replaced by a stub that emits
bot events through the callback the endpoint passes in."""
import json

import pytest

pytest.importorskip("pipecat.processors.aggregators.openai_llm_context")
from starlette.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

import api.server as server  # noqa: E402

START = json.dumps({"event": "start", "start": {"callSid": "c1", "streamSid": "s1"}})


@pytest.fixture
def stubbed(monkeypatch):
    calls = {"meetings": [], "bot_kwargs": None}

    async def fake_cfg(agent_id):
        return {"agent_type": "t", "org_id": "org1"} if agent_id != "missing" else None

    async def fake_meeting(payload):
        calls["meetings"].append(payload)

    async def fake_bot(ws, stream_sid, call_sid, agent_type, cfg, **kw):
        calls["bot_kwargs"] = {"stream_sid": stream_sid, "call_sid": call_sid, **kw}
        await kw["event_callback"]({"event": "bot_event", "name": "bot_started_speaking", "t_ms": 1.0})
        await kw["transcript_callback"]("assistant", "नमस्ते", "ts")

    monkeypatch.setattr(server, "fetch_agent_config_from_backend", fake_cfg)
    monkeypatch.setattr(server, "create_meeting_in_backend", fake_meeting)
    monkeypatch.setattr(server, "bot", fake_bot)
    return calls


def test_disabled_by_default_rejects(monkeypatch, stubbed):
    monkeypatch.delenv("TESTBOT_ENABLED", raising=False)
    with TestClient(server.app) as c, pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/test/agent/a1"):
            pass
    assert stubbed["meetings"] == []


def test_enabled_handshake_events_and_meeting_tag(monkeypatch, stubbed):
    monkeypatch.setenv("TESTBOT_ENABLED", "1")
    monkeypatch.delenv("TESTBOT_TOKEN", raising=False)
    with TestClient(server.app) as c, c.websocket_connect("/test/agent/a1") as ws:
        ws.send_text(START)
        first = json.loads(ws.receive_text())
        assert first["event"] == "test_start" and first["observer"] is True
        assert isinstance(first["server_t_ms"], (int, float))
        ev = json.loads(ws.receive_text())
        assert (ev["event"], ev["name"]) == ("bot_event", "bot_started_speaking")
        tr = json.loads(ws.receive_text())
        assert tr["event"] == "transcript" and tr["content"] == "नमस्ते"
    m = stubbed["meetings"][0]
    assert m["call_type"] == "test" and m["meeting_id"] == "c1" and m["org_id"] == "org1"
    assert stubbed["bot_kwargs"]["provider"] == "browser"
    assert stubbed["bot_kwargs"]["sample_rate"] == 16000


def test_token_required_when_configured(monkeypatch, stubbed):
    monkeypatch.setenv("TESTBOT_ENABLED", "1")
    monkeypatch.setenv("TESTBOT_TOKEN", "s3cret")
    with TestClient(server.app) as c:
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/test/agent/a1"):
                pass
        with pytest.raises(WebSocketDisconnect):
            with c.websocket_connect("/test/agent/a1?token=nope"):
                pass
        with c.websocket_connect("/test/agent/a1?token=s3cret") as ws:
            ws.send_text(START)
            assert json.loads(ws.receive_text())["event"] == "test_start"


def test_unknown_agent_closes_without_creating_meeting(monkeypatch, stubbed):
    monkeypatch.setenv("TESTBOT_ENABLED", "1")
    with TestClient(server.app) as c, c.websocket_connect("/test/agent/missing") as ws:
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert stubbed["meetings"] == []


def test_non_start_first_message_does_not_start_bot(monkeypatch, stubbed):
    monkeypatch.setenv("TESTBOT_ENABLED", "1")
    with TestClient(server.app) as c, c.websocket_connect("/test/agent/a1") as ws:
        ws.send_text(json.dumps({"event": "media"}))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert stubbed["bot_kwargs"] is None and stubbed["meetings"] == []
