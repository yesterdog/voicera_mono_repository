"""Steering a running simulator call over HTTP: send commands, read live events."""
from __future__ import annotations

import asyncio
from unittest.mock import patch

import pytest

from app.routers import simulator as router_mod
from app.services import simulator_live as live
from app.services import simulator_service as svc
from tests.fake_redis import FakeRedis
from tests.test_simulator_routes import ORG, Env, user


class SteerEnv(Env):
    def __init__(self, acting=None) -> None:
        super().__init__(acting)
        self.redis = FakeRedis()

        async def get_redis():
            return self.redis
        self.patches.append(patch.object(router_mod, "get_arq_redis", get_redis))

    def steered(self, by="admin@x.com", status="running", org=ORG, **fields):
        run = svc.create_run(org, by, agent_id="ag1", agent_name="Grievance Intake",
                             preset_id="steered", language="hi")
        self.db["SimulatorRuns"].update_one({"run_id": run["run_id"]}, {"$set": {"status": status, **fields}})
        return run

    def send(self, run_id, body):
        return self.client.post(f"/api/v1/simulator/runs/{run_id}/commands", json=body)

    def live(self, run_id, after=0):
        return self.client.get(f"/api/v1/simulator/runs/{run_id}/live", params={"after": after})


def steer_env(role="admin", email="admin@x.com", org=ORG):
    return SteerEnv(user(email, role, org))


def pending(env, run_id):
    return [__import__("json").loads(x) for x in env.redis.lists.get(live.commands_key(run_id), [])]


# ---------------- sending commands ----------------
def test_the_creator_can_send_commands_to_their_running_call():
    with steer_env("member", "me@x.com") as env:
        run = env.steered(by="me@x.com")
        for body in ({"type": "say", "text": "आपका नाम?"}, {"type": "interrupt"}, {"type": "finish"}):
            assert env.send(run["run_id"], body).status_code == 202
        assert pending(env, run["run_id"]) == [
            {"type": "say", "text": "आपका नाम?"}, {"type": "interrupt"}, {"type": "finish"}]


def test_an_admin_can_steer_someone_elses_call():
    with steer_env("admin", "boss@x.com") as env:
        run = env.steered(by="me@x.com")
        assert env.send(run["run_id"], {"type": "interrupt"}).status_code == 202


def test_a_member_cannot_steer_someone_elses_call():
    with steer_env("member", "other@x.com") as env:
        run = env.steered(by="me@x.com")
        res = env.send(run["run_id"], {"type": "interrupt"})
        assert res.status_code == 403 and pending(env, run["run_id"]) == []


def test_another_organisations_call_does_not_exist():
    with steer_env("admin", "a@x.com", org="org2") as env:
        run = env.steered(by="a@x.com", org=ORG)
        assert env.send(run["run_id"], {"type": "interrupt"}).status_code == 404


@pytest.mark.parametrize("status", ["queued", "completed", "failed"])
def test_only_a_running_call_takes_commands(status):
    with steer_env() as env:
        run = env.steered(status=status)
        res = env.send(run["run_id"], {"type": "interrupt"})
        assert res.status_code == 409 and "running" in res.json()["detail"]


def test_an_automatic_run_cannot_be_steered():
    with steer_env() as env:
        run = env.seed(status="running")
        res = env.send(run["run_id"], {"type": "interrupt"})
        assert res.status_code == 409 and "steer" in res.json()["detail"]


@pytest.mark.parametrize("body", [
    {"type": "dance"}, {"type": "say"}, {"type": "say", "text": "  "}, {"type": "say", "text": "x" * 301}, {},
])
def test_invalid_commands_are_422(body):
    with steer_env() as env:
        run = env.steered()
        assert env.send(run["run_id"], body).status_code == 422
        assert pending(env, run["run_id"]) == []


def test_a_flood_of_commands_is_429():
    with steer_env() as env:
        run = env.steered()
        codes = [env.send(run["run_id"], {"type": "interrupt"}).status_code
                 for _ in range(live.MAX_PENDING_COMMANDS + 1)]
        assert codes[-1] == 429 and set(codes[:-1]) == {202}


def test_a_queue_outage_is_503_not_a_crash():
    with steer_env() as env:
        run = env.steered()

        async def broken():
            raise ConnectionError("redis down")
        with patch.object(router_mod, "get_arq_redis", broken):
            assert env.send(run["run_id"], {"type": "interrupt"}).status_code == 503


# ---------------- live events ----------------
def test_live_events_are_read_with_a_cursor_and_the_run_status():
    with steer_env("member", "viewer@x.com") as env:
        run = env.steered(by="someone@x.com")
        asyncio.run(live.RedisChannel(env.redis, run["run_id"]).publish({"type": "started"}))
        asyncio.run(live.RedisChannel(env.redis, run["run_id"]).publish({"type": "event", "name": "e"}))
        body = env.live(run["run_id"]).json()
        assert body["status"] == "running" and body["next"] == 2
        assert [e["type"] for e in body["events"]] == ["started", "event"]
        body = env.live(run["run_id"], after=2).json()
        assert body["events"] == [] and body["next"] == 2


def test_live_events_are_scoped_to_the_organisation():
    with steer_env("admin", "a@x.com", org="org2") as env:
        run = env.steered(org=ORG)
        assert env.live(run["run_id"]).status_code == 404


def test_a_finished_call_reports_its_status_and_no_stale_events():
    with steer_env() as env:
        run = env.steered(status="completed")
        body = env.live(run["run_id"]).json()
        assert body == {"status": "completed", "events": [], "next": 0}


def test_a_negative_cursor_is_422():
    with steer_env() as env:
        run = env.steered()
        assert env.live(run["run_id"], after=-1).status_code == 422


# ---------------- what the finished run shows ----------------
def test_the_run_detail_carries_what_the_person_did():
    with steer_env() as env:
        inj = [{"kind": "say", "text": "जी", "t_ms": 1200.0, "agent_speaking": False}]
        run = env.steered(status="completed", injections=inj, ended_reason="finished")
        body = env.client.get(f"/api/v1/simulator/runs/{run['run_id']}").json()
        assert body["injections"] == inj and body["ended_reason"] == "finished"


def test_an_automatic_run_has_no_injections():
    with steer_env() as env:
        run = env.seed(status="completed")
        body = env.client.get(f"/api/v1/simulator/runs/{run['run_id']}").json()
        assert body["injections"] == [] and body["ended_reason"] is None


# ---------------- the length of a call ----------------
def create(env, **extra):
    return env.client.post("/api/v1/simulator/runs", json={
        "agent_id": "ag1", "preset": "steered", "language": "hi", **extra})


def test_the_length_chosen_before_the_call_is_stored_and_returned():
    with steer_env() as env:
        res = create(env, max_duration_s=120)
        assert res.status_code == 202 and res.json()["max_duration_s"] == 120
        stored = env.db["SimulatorRuns"].find_one({"run_id": res.json()["run_id"]})
        assert stored["max_duration_s"] == 120


def test_an_assisted_call_without_a_chosen_length_gets_the_default():
    with steer_env() as env:
        assert create(env).json()["max_duration_s"] == svc.DEFAULT_CALL_S == 300


@pytest.mark.parametrize("seconds", [0, 29, 1801, -5])
def test_a_length_outside_the_allowed_range_is_422(seconds):
    with steer_env() as env:
        assert create(env, max_duration_s=seconds).status_code == 422
        assert env.db["SimulatorRuns"].count_documents({}) == 0


def test_the_limits_are_the_documented_ones():
    with steer_env() as env:
        assert create(env, max_duration_s=30).status_code == 202
        assert create(env, max_duration_s=1800).status_code == 202


def test_an_automatic_run_has_no_length_to_set():
    with steer_env() as env:
        res = env.client.post("/api/v1/simulator/runs", json={
            "agent_id": "ag1", "preset": "barge_in", "language": "hi", "max_duration_s": 120})
        assert res.status_code == 422 and "assisted" in res.json()["detail"]
        ok = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "hi"})
        assert ok.status_code == 202 and ok.json()["max_duration_s"] is None


def test_the_creator_can_extend_a_running_call():
    with steer_env("member", "me@x.com") as env:
        run_ = env.steered(by="me@x.com")
        assert env.send(run_["run_id"], {"type": "extend", "seconds": 60}).status_code == 202
        assert pending(env, run_["run_id"]) == [{"type": "extend", "seconds": 60}]


@pytest.mark.parametrize("body", [{"type": "extend"}, {"type": "extend", "seconds": 5},
                                  {"type": "extend", "seconds": 601}, {"type": "extend", "seconds": "60"}])
def test_a_bad_extension_is_422(body):
    with steer_env() as env:
        run_ = env.steered()
        assert env.send(run_["run_id"], body).status_code == 422


# ---------------- the caller speaks a language the agent has ----------------
def agent_with(env, primary, secondary=()):
    env.agents[(ORG, "ag1")] = {"agent_id": "ag1", "name": "Grievance Intake", "archived": False,
                                "config": {"language": {"primary": primary, "secondary": list(secondary)}}}


def test_the_caller_can_speak_any_language_the_agent_is_configured_for():
    with steer_env() as env:
        agent_with(env, "hi", ["mr"])
        assert create(env, ).status_code == 202
        res = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "mr"})
        assert res.status_code == 202


def test_the_caller_may_speak_a_language_the_agent_is_not_configured_for():
    """Testing how an agent copes with a caller in another language is a legitimate run."""
    with steer_env() as env:
        agent_with(env, "hi")
        for language in ("mr", "en", "ta"):
            res = env.client.post("/api/v1/simulator/runs",
                                  json={"agent_id": "ag1", "preset": "barge_in", "language": language})
            assert res.status_code == 202, language
            assert res.json()["language"] == language


def test_a_language_the_simulator_cannot_speak_is_still_refused():
    with steer_env() as env:
        agent_with(env, "hi", ["xx"])
        res = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "xx"})
        assert res.status_code == 422 and env.db["SimulatorRuns"].count_documents({}) == 0


def test_the_presets_offer_every_language_the_caller_can_speak():
    with steer_env() as env:
        presets = env.client.get("/api/v1/simulator/presets").json()["presets"]
        assert all(p["languages"][:3] == ["hi", "mr", "en"] and len(p["languages"]) == 10 for p in presets)


def test_an_agent_without_language_settings_is_not_restricted():
    with steer_env() as env:
        res = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "mr"})
        assert res.status_code == 202
