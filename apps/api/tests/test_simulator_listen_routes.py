"""Listening to a running simulation: a short-lived ticket, then a WebSocket of audio."""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from unittest.mock import patch

import pytest
from starlette.websockets import WebSocketDisconnect

from app import auth
from app.routers import simulator as router_mod
from app.services import simulator_live as live
from tests.test_simulator_steering_routes import ORG, SteerEnv, steer_env


def run(coro):
    return asyncio.run(coro)


def publish_audio(env, run_id, kind, pcm=b"\x01\x00\x02\x00"):
    run(live.RedisChannel(env.redis, run_id).publish_audio(kind, pcm))


def announce(env, run_id, rate=8000):
    run(live.RedisChannel(env.redis, run_id).publish({"type": "audio_format", "sample_rate": rate, "codec": "mulaw"}))


def ticket(env, run_id):
    res = env.client.post(f"/api/v1/simulator/runs/{run_id}/listen-ticket")
    assert res.status_code == 200, res.text
    return res.json()["ticket"]


def listen(env, run_id, tk):
    return env.client.websocket_connect(f"/api/v1/simulator/runs/{run_id}/listen?ticket={tk}")


@pytest.fixture(autouse=True)
def quick_polling():
    with patch.object(router_mod, "LISTEN_POLL_S", 0.01), patch.object(router_mod, "LISTEN_STATUS_S", 0.05):
        yield


# ---------------- tickets ----------------
def test_a_member_of_the_organisation_gets_a_short_lived_ticket_for_one_run():
    with steer_env("member", "viewer@x.com") as env:
        run_ = env.steered(by="someone@x.com")
        payload = auth.verify_token(ticket(env, run_["run_id"]))
        assert payload["run_id"] == run_["run_id"] and payload["org_id"] == ORG
        assert payload["purpose"] == "simulator-listen"
        assert 0 < payload["exp"] - payload["iat"] <= 120
        assert "sub" not in payload   # so it can never be used as a login token


def test_a_ticket_is_not_a_login_token():
    with steer_env() as env:
        run_ = env.steered()
        tk = ticket(env, run_["run_id"])
        assert auth.verify_token(tk).get("sub") is None


def test_a_call_that_is_not_running_cannot_be_listened_to():
    with steer_env() as env:
        run_ = env.steered(status="completed")
        assert env.client.post(f"/api/v1/simulator/runs/{run_['run_id']}/listen-ticket").status_code == 409


def test_a_ticket_for_another_organisations_call_is_404():
    with steer_env("admin", "a@x.com", org="org2") as env:
        run_ = env.steered(org=ORG)
        assert env.client.post(f"/api/v1/simulator/runs/{run_['run_id']}/listen-ticket").status_code == 404


# ---------------- the stream ----------------
def test_the_stream_announces_the_format_then_carries_audio_published_afterwards():
    with steer_env() as env:
        r = env.steered()
        rid = r["run_id"]
        announce(env, rid)
        publish_audio(env, rid, "agent", b"\xaa\xaa")        # before connecting: not replayed
        with listen(env, rid, ticket(env, rid)) as ws:
            assert ws.receive_json() == {"type": "format", "sample_rate": 8000, "codec": "mulaw"}
            publish_audio(env, rid, "agent", b"\x01\x00\x02\x00")
            publish_audio(env, rid, "caller", b"\x03\x00")
            publish_audio(env, rid, "clear", b"")
            assert ws.receive_bytes() == b"\x00\x01\x00\x02\x00"
            assert ws.receive_bytes() == b"\x01\x03\x00"
            assert ws.receive_bytes() == b"\x02"


def test_the_stream_waits_for_the_format_if_the_worker_has_not_announced_it_yet():
    with steer_env() as env:
        rid = env.steered()["run_id"]
        with listen(env, rid, ticket(env, rid)) as ws:
            announce(env, rid, 16000)
            assert ws.receive_json()["sample_rate"] == 16000


def test_the_stream_ends_when_the_call_does():
    with steer_env() as env:
        rid = env.steered()["run_id"]
        announce(env, rid)
        with listen(env, rid, ticket(env, rid)) as ws:
            ws.receive_json()
            env.db["SimulatorRuns"].update_one({"run_id": rid}, {"$set": {"status": "completed"}})
            assert ws.receive_json() == {"type": "end"}
            with pytest.raises(WebSocketDisconnect):
                ws.receive_text()


@pytest.mark.parametrize("make", [
    lambda env, rid: "",
    lambda env, rid: "not-a-jwt",
    lambda env, rid: auth.create_access_token({"uid": "x", "org_id": ORG, "run_id": rid, "purpose": "other"},
                                              timedelta(seconds=60)),
    lambda env, rid: auth.create_access_token({"uid": "x", "org_id": ORG, "run_id": "someone-else",
                                               "purpose": "simulator-listen"}, timedelta(seconds=60)),
    lambda env, rid: auth.create_access_token({"uid": "x", "org_id": "org2", "run_id": rid,
                                               "purpose": "simulator-listen"}, timedelta(seconds=60)),
    lambda env, rid: auth.create_access_token({"uid": "x", "org_id": ORG, "run_id": rid,
                                               "purpose": "simulator-listen"}, timedelta(seconds=-5)),
    lambda env, rid: auth.create_access_token({"sub": "x@x.com", "org_id": ORG, "role": "admin"},
                                              timedelta(seconds=60)),   # a normal login token
])
def test_a_bad_ticket_is_refused(make):
    with steer_env() as env:
        rid = env.steered()["run_id"]
        announce(env, rid)
        with pytest.raises(WebSocketDisconnect) as exc:
            with listen(env, rid, make(env, rid)) as ws:
                ws.receive_json()
        assert exc.value.code == 1008


def test_a_ticket_for_a_run_that_was_deleted_is_refused():
    with steer_env() as env:
        rid = env.steered()["run_id"]
        tk = ticket(env, rid)
        env.db["SimulatorRuns"].delete_one({"run_id": rid})
        with pytest.raises(WebSocketDisconnect):
            with listen(env, rid, tk) as ws:
                ws.receive_json()
