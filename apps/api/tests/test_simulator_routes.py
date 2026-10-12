"""Simulator HTTP API: org scoping, RBAC, filters, audio, run creation."""
from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.auth import get_current_user
from app.routers import simulator as router_mod
from app.services import simulator_service as svc
from app.services.agent_service import AgentNotFoundError
from tests.fake_mongo import FakeDatabase

ORG = "org1"


def user(email="admin@x.com", role="admin", org=ORG) -> dict[str, Any]:
    return {"email": email, "org_id": org, "role": role}


class Env:
    """One fake database, one acting user, patched collaborators."""

    def __init__(self, acting: dict[str, Any] | None = None) -> None:
        self.db = FakeDatabase()
        self.acting = acting or user()
        self.agents = {(ORG, "ag1"): {"agent_id": "ag1", "name": "Grievance Intake", "archived": False}}
        self.enqueue = AsyncMock()
        self.storage = MagicMock()
        self.storage.default_bucket = "voicera-calls"
        self.storage.object_exists.return_value = True
        self.patches = [
            patch.object(svc, "get_database", return_value=self.db),
            patch.object(router_mod, "enqueue_job", self.enqueue),
            patch.object(router_mod, "MinIOStorage", return_value=self.storage),
            patch.object(router_mod.agent_service, "get_agent", side_effect=self._get_agent),
        ]

    def _get_agent(self, org_id: str, agent_id: str) -> dict[str, Any]:
        try:
            return self.agents[(org_id, agent_id)]
        except KeyError:
            raise AgentNotFoundError(agent_id)

    def __enter__(self) -> "Env":
        for p in self.patches:
            p.start()
        app = FastAPI()
        app.include_router(router_mod.router, prefix="/api/v1")
        app.dependency_overrides[get_current_user] = lambda: self.acting
        self.client = TestClient(app)
        return self

    def __exit__(self, *exc) -> None:
        for p in self.patches:
            p.stop()

    def seed(self, org=ORG, by="admin@x.com", language="hi", created_at=None, **fields) -> dict[str, Any]:
        run = svc.create_run(org, by, agent_id="ag1", agent_name="Grievance Intake",
                             preset_id="barge_in", language=language)
        patch_ = dict(fields)
        if created_at:
            patch_["created_at"] = created_at
        if patch_:
            self.db["SimulatorRuns"].update_one({"run_id": run["run_id"]}, {"$set": patch_})
        return {**run, **patch_}


@pytest.fixture
def env():
    with Env() as e:
        yield e


def env_as(role, email="me@x.com", org=ORG):
    return Env(user(email, role, org))


# ---------------- presets ----------------
def test_presets(env):
    res = env.client.get("/api/v1/simulator/presets")
    assert res.status_code == 200
    body = res.json()
    ids = [p["id"] for p in body["presets"]]
    assert "barge_in" in ids and "backchannel" in ids
    assert body["presets"][0]["languages"][:2] == ["hi", "mr"]


# ---------------- create ----------------
def test_create_queues_a_run_and_enqueues_the_job(env):
    res = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "hi"})
    assert res.status_code == 202, res.text
    body = res.json()
    assert body["status"] == "queued" and body["agent_name"] == "Grievance Intake"
    assert body["created_by"] == "admin@x.com" and body["language"] == "hi" and body["kind"] == "barge_in"
    env.enqueue.assert_awaited_once()
    args = env.enqueue.await_args.args
    assert args[0].value == "run_simulation" and args[1:] == (ORG, body["run_id"])
    assert svc.get_run(ORG, body["run_id"])["status"] == "queued"


@pytest.mark.parametrize("payload,status", [
    ({"agent_id": "ag1", "preset": "nope", "language": "hi"}, 422),
    ({"agent_id": "ag1", "preset": "barge_in", "language": "xx"}, 422),
    ({"agent_id": "ag1", "preset": "barge_in"}, 422),
    ({"preset": "barge_in", "language": "hi"}, 422),
    ({"agent_id": "ghost", "preset": "barge_in", "language": "hi"}, 404),
])
def test_create_validation(env, payload, status):
    res = env.client.post("/api/v1/simulator/runs", json=payload)
    assert res.status_code == status
    env.enqueue.assert_not_awaited()
    assert env.db["SimulatorRuns"].count_documents({}) == 0


def test_cannot_run_an_agent_of_another_org(env):
    env.agents[("other", "ag9")] = {"agent_id": "ag9", "name": "X", "archived": False}
    res = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag9", "preset": "barge_in", "language": "hi"})
    assert res.status_code == 404


def test_archived_agents_are_refused(env):
    env.agents[(ORG, "ag1")]["archived"] = True
    res = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "hi"})
    assert res.status_code == 409


def test_enqueue_failure_marks_the_run_failed_and_returns_503(env):
    env.enqueue.side_effect = ConnectionError("redis down")
    res = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "hi"})
    assert res.status_code == 503
    run = env.db["SimulatorRuns"].docs[0]
    assert run["status"] == "failed" and "queue" in run["error"].lower()


def test_no_active_org_in_the_token_is_a_400():
    with Env(user(org=None)) as e:
        assert e.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "hi"}).status_code == 400
        assert e.client.get("/api/v1/simulator/runs").status_code == 400


@pytest.mark.parametrize("role", ["super_admin", "admin", "member"])
def test_every_role_can_start_a_run(role):
    with env_as(role) as e:
        res = e.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "barge_in", "language": "mr"})
        assert res.status_code == 202 and res.json()["created_by"] == "me@x.com"


# ---------------- list ----------------
def test_list_is_org_scoped_and_light(env):
    mine = env.seed(created_at="2026-10-02T10:00:00.000000Z")
    env.seed(org="other", created_at="2026-10-03T10:00:00.000000Z")
    body = env.client.get("/api/v1/simulator/runs").json()
    assert body["total"] == 1 and [r["run_id"] for r in body["runs"]] == [mine["run_id"]]
    row = body["runs"][0]
    assert not ({"events", "transcripts", "waveform"} & set(row))
    assert {"run_id", "status", "verdict_status", "created_by", "language", "agent_name", "stop_latency_ms"} <= set(row)


def test_members_see_the_whole_org_but_only_their_org():
    with env_as("member") as e:
        e.seed(by="someone.else@x.com")
        e.seed(org="other")
        assert e.client.get("/api/v1/simulator/runs").json()["total"] == 1


def test_list_filters_and_pagination(env):
    a = env.seed(by="a@x.com", language="hi", created_at="2026-10-01T10:00:00.000000Z", verdict_status="pass", status="completed")
    b = env.seed(by="b@x.com", language="mr", created_at="2026-10-03T10:00:00.000000Z", verdict_status="fail", status="completed")
    c = env.seed(by="a@x.com", language="hi", created_at="2026-10-05T23:59:59.999999Z", verdict_status="pass", status="completed")
    get = lambda q: env.client.get(f"/api/v1/simulator/runs?{q}").json()
    assert [r["run_id"] for r in get("")["runs"]] == [c["run_id"], b["run_id"], a["run_id"]]
    assert get("created_by=a@x.com")["total"] == 2
    assert get("language=mr")["total"] == 1
    assert get("language=hi&language=mr")["total"] == 3
    assert get("verdict=fail")["total"] == 1
    assert get("status=queued")["total"] == 0
    assert get("date_from=2026-10-02&date_to=2026-10-05")["total"] == 2          # inclusive end of day
    assert get("agent_id=ag1")["total"] == 3 and get("agent_id=zzz")["total"] == 0
    page = get("limit=1&offset=1")
    assert page["total"] == 3 and [r["run_id"] for r in page["runs"]] == [b["run_id"]]
    assert page["limit"] == 1 and page["offset"] == 1


@pytest.mark.parametrize("q", ["date_from=yesterday", "limit=0", "limit=1000", "offset=-1"])
def test_list_rejects_bad_parameters(env, q):
    assert env.client.get(f"/api/v1/simulator/runs?{q}").status_code == 422


def test_creators(env):
    env.seed(by="a@x.com"); env.seed(by="a@x.com"); env.seed(by="b@x.com"); env.seed(org="other", by="z@x.com")
    assert env.client.get("/api/v1/simulator/runs/creators").json() == {
        "creators": [{"email": "a@x.com", "count": 2}, {"email": "b@x.com", "count": 1}]}


# ---------------- detail ----------------
def test_detail_has_everything_the_page_draws(env):
    run = env.seed(events=[{"t_ms": 1, "source": "bot", "name": "x"}], waveform={"bins": 2, "bin_ms": 5, "bot": [0, 1], "testbot": [1, 0]},
                   transcripts=[{"t_ms": 1, "role": "assistant", "content": "नमस्ते"}], verdict={"status": "pass", "checks": []},
                   metrics={"stop_latency_ms": 2204.4})
    body = env.client.get(f"/api/v1/simulator/runs/{run['run_id']}").json()
    assert body["events"][0]["name"] == "x" and body["waveform"]["bins"] == 2
    assert body["transcripts"][0]["content"] == "नमस्ते" and body["metrics"]["stop_latency_ms"] == 2204.4
    assert "_id" not in body


def test_detail_hides_other_orgs_and_unknown_ids(env):
    other = env.seed(org="other")
    assert env.client.get(f"/api/v1/simulator/runs/{other['run_id']}").status_code == 404
    assert env.client.get("/api/v1/simulator/runs/nope").status_code == 404


def test_can_manage_flag_follows_the_rules():
    with env_as("member", "me@x.com") as e:
        mine = e.seed(by="me@x.com"); theirs = e.seed(by="x@x.com")
        assert e.client.get(f"/api/v1/simulator/runs/{mine['run_id']}").json()["can_manage"] is True
        assert e.client.get(f"/api/v1/simulator/runs/{theirs['run_id']}").json()["can_manage"] is False
        rows = {r["run_id"]: r["can_manage"] for r in e.client.get("/api/v1/simulator/runs").json()["runs"]}
        assert rows == {mine["run_id"]: True, theirs["run_id"]: False}


# ---------------- audio ----------------
def test_audio_streams_the_recorded_track(env):
    run = env.seed(artifacts={"bucket": "voicera-calls", "keys": {"mixed": "simulator/org1/r/mixed.wav"}})
    resp = MagicMock(); resp.stream.return_value = [b"RIFF", b"WAVE"]
    env.storage.client.get_object.return_value = resp
    res = env.client.get(f"/api/v1/simulator/runs/{run['run_id']}/audio/mixed")
    assert res.status_code == 200 and res.content == b"RIFFWAVE" and res.headers["content-type"] == "audio/wav"
    env.storage.client.get_object.assert_called_once_with("voicera-calls", "simulator/org1/r/mixed.wav")


@pytest.mark.parametrize("track,status", [("loud", 422), ("bot", 404)])
def test_audio_errors(env, track, status):
    run = env.seed(artifacts={"bucket": "voicera-calls", "keys": {"mixed": "k"}})
    assert env.client.get(f"/api/v1/simulator/runs/{run['run_id']}/audio/{track}").status_code == status


def test_audio_missing_when_no_artifacts_or_object_gone(env):
    bare = env.seed()
    assert env.client.get(f"/api/v1/simulator/runs/{bare['run_id']}/audio/bot").status_code == 404
    run = env.seed(artifacts={"bucket": "b", "keys": {"bot": "k"}})
    env.storage.object_exists.return_value = False
    assert env.client.get(f"/api/v1/simulator/runs/{run['run_id']}/audio/bot").status_code == 404


def test_audio_of_another_org_is_not_reachable(env):
    other = env.seed(org="other", artifacts={"bucket": "b", "keys": {"bot": "k"}})
    assert env.client.get(f"/api/v1/simulator/runs/{other['run_id']}/audio/bot").status_code == 404


# ---------------- delete + RBAC ----------------
@pytest.mark.parametrize("role,own,expected", [
    ("super_admin", False, 204), ("admin", False, 204), ("admin", True, 204),
    ("member", True, 204), ("member", False, 403),
])
def test_delete_follows_the_rbac_rules(role, own, expected):
    with env_as(role, "me@x.com") as e:
        run = e.seed(by="me@x.com" if own else "other@x.com")
        res = e.client.delete(f"/api/v1/simulator/runs/{run['run_id']}")
        assert res.status_code == expected
        assert e.db["SimulatorRuns"].count_documents({}) == (0 if expected == 204 else 1)


def test_delete_removes_stored_audio_but_survives_storage_errors(env):
    run = env.seed(artifacts={"bucket": "voicera-calls", "keys": {"bot": "k1", "mixed": "k2"}})
    env.storage.client.remove_object.side_effect = [RuntimeError("minio down"), None]
    assert env.client.delete(f"/api/v1/simulator/runs/{run['run_id']}").status_code == 204
    assert env.storage.client.remove_object.call_count == 2          # kept going after the first error
    assert env.db["SimulatorRuns"].count_documents({}) == 0


def test_delete_in_another_org_or_unknown_is_404(env):
    other = env.seed(org="other")
    assert env.client.delete(f"/api/v1/simulator/runs/{other['run_id']}").status_code == 404
    assert env.client.delete("/api/v1/simulator/runs/nope").status_code == 404
    assert env.db["SimulatorRuns"].count_documents({"org_id": "other"}) == 1
