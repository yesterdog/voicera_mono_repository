"""The ARQ job that executes one queued simulator run."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.services import simulator_service as svc
from app.services.agent_service import AgentNotFoundError
from app.tasks import simulator_tasks as tasks
from app.tasks.arq import WorkerSettings
from app.tasks.function_names import FunctionNames
from apps.simulator.runner import RunResult
from app.services import simulator_live as live
from tests.fake_mongo import FakeDatabase
from tests.fake_redis import FakeRedis

ORG = "org1"
DONE_DOC = {
    "status": "completed", "error": None, "provider": "vobiz", "codec": "mulaw", "sample_rate": 8000,
    "verdict": {"status": "pass", "failure_reason": None, "stop_latency_ms": 2204.4},
    "metrics": {"stop_latency_ms": 2204.4, "duration_ms": 9000.0}, "events": [], "transcripts": [],
    "waveform": {"bins": 2, "bin_ms": 1, "bot": [0, 1], "testbot": [1, 0]}, "caller": {"text": "t"},
}


class Env:
    def __init__(self, tmp_path: Path, *, key: str | None = "sk_sarvam", agent=True, preset="barge_in") -> None:
        self.db = FakeDatabase()
        self.tmp = tmp_path
        self.storage = MagicMock()
        self.storage.default_bucket = "voicera-calls"
        self.storage.put_object_bytes = AsyncMock()
        self.execute = AsyncMock(side_effect=self._execute)
        self.tts = AsyncMock(return_value=b"\x00\x00")
        self.seen = SimpleNamespace(request=None, status_during=None, synth=None)
        self.result_doc = dict(DONE_DOC)
        self.tracks = ("bot.wav", "testbot.wav", "mixed.wav", "events.jsonl")
        self.key = key
        self.agent = agent
        self.run = None
        self.preset = preset
        self.redis = FakeRedis()

    async def _execute(self, req, synth, channel=None):
        self.seen.request, self.seen.synth, self.seen.channel = req, synth, channel
        self.seen.status_during = svc.get_run(ORG, self.run["run_id"])["status"]
        files = {}
        for name in self.tracks:
            p = self.tmp / name
            p.write_bytes(b"RIFF" + name.encode())
            files[name] = p
        return RunResult(doc=self.result_doc, files=files)

    def __enter__(self):
        self.patches = [
            patch.object(svc, "get_database", return_value=self.db),
            patch.object(tasks, "execute_run", self.execute),
            patch.object(tasks, "sarvam_tts", self.tts),
            patch.object(tasks, "MinIOStorage", return_value=self.storage),
            patch.object(tasks.auth_service, "get_provider_auth",
                         return_value={"auth": {"api_key": self.key}} if self.key else None),
            patch.object(tasks.agent_service, "get_agent",
                         side_effect=(lambda o, a: {"agent_id": a, "name": "A"}) if self.agent
                         else AgentNotFoundError("ag1")),
            patch.object(tasks.settings, "SIMULATOR_RUNTIME_URL", "http://runtime:7860"),
            patch.object(tasks.settings, "SIMULATOR_TOKEN", "tok"),
        ]
        for p in self.patches:
            p.start()
        self.run = svc.create_run(ORG, "me@x.com", agent_id="ag1", agent_name="A", preset_id=self.preset, language="hi")
        return self

    def __exit__(self, *exc):
        for p in self.patches:
            p.stop()

    def go(self, run_id: str | None = None):
        return asyncio.run(tasks.run_simulation({"redis": self.redis}, ORG, run_id or self.run["run_id"]))

    def doc(self):
        return svc.get_run(ORG, self.run["run_id"])


def test_happy_path_completes_the_run_and_stores_audio(tmp_path):
    with Env(tmp_path) as e:
        e.go()
        d = e.doc()
        assert d["status"] == "completed" and d["verdict_status"] == "pass"
        assert d["metrics"]["stop_latency_ms"] == 2204.4 and d["waveform"]["bins"] == 2
        keys = {t: f"simulator/{ORG}/{e.run['run_id']}/{t}.wav" for t in ("bot", "testbot", "mixed")}
        assert d["artifacts"] == {"bucket": "voicera-calls", "keys": keys}
        uploaded = {c.args[0]: c.kwargs for c in e.storage.put_object_bytes.await_args_list}
        assert set(uploaded) == set(keys.values())           # events.jsonl is not uploaded
        assert all(kw["content_type"] == "audio/wav" for kw in uploaded.values())


def test_the_run_is_marked_running_while_it_executes(tmp_path):
    with Env(tmp_path) as e:
        e.go()
        assert e.seen.status_during == "running" and e.doc()["started_at"]


def test_request_targets_the_runtime_simulator_route(tmp_path):
    with Env(tmp_path) as e:
        e.go()
        req = e.seen.request
        assert req.url == f"ws://runtime:7860/simulator/agent/{ORG}/ag1"
        assert (req.token, req.call_sid, req.preset_id, req.language) == ("tok", e.run["run_id"], "barge_in", "hi")


def test_caller_speech_uses_the_organisations_sarvam_key(tmp_path):
    with Env(tmp_path, key="sk_orgkey") as e:
        e.go()
        asyncio.run(e.seen.synth("रुकिए", "hi", 8000))
        e.tts.assert_awaited_once()
        assert e.tts.await_args.args[:3] == ("रुकिए", "hi", 8000) and e.tts.await_args.args[3] == "sk_orgkey"


def test_missing_sarvam_key_fails_the_run_with_guidance_and_never_connects(tmp_path):
    with Env(tmp_path, key=None) as e:
        e.go()
        d = e.doc()
        assert d["status"] == "failed" and "Sarvam" in d["error"] and "Integrations" in d["error"]
        e.execute.assert_not_awaited()


def test_a_deleted_agent_fails_the_run(tmp_path):
    with Env(tmp_path, agent=False) as e:
        e.go()
        assert e.doc()["status"] == "failed" and "agent" in e.doc()["error"].lower()
        e.execute.assert_not_awaited()


def test_runner_reported_failure_is_stored_with_its_message(tmp_path):
    with Env(tmp_path) as e:
        e.result_doc = {**DONE_DOC, "status": "failed", "error": "The agent's pipeline failed to start (code 1011)",
                        "verdict": None, "metrics": {}, "waveform": None}
        e.go()
        d = e.doc()
        assert d["status"] == "failed" and "1011" in d["error"] and d["verdict_status"] is None


def test_unexpected_errors_are_generic_and_do_not_leak_details(tmp_path):
    with Env(tmp_path) as e:
        e.execute.side_effect = RuntimeError("secret internal detail sk_leak")
        e.go()
        d = e.doc()
        assert d["status"] == "failed" and "sk_leak" not in d["error"] and "secret" not in d["error"]


@pytest.mark.parametrize("state", ["running", "completed", "failed"])
def test_a_run_that_is_not_queued_is_left_alone(tmp_path, state):
    with Env(tmp_path) as e:
        e.db["SimulatorRuns"].update_one({"run_id": e.run["run_id"]}, {"$set": {"status": state}})
        e.go()
        e.execute.assert_not_awaited()
        assert e.doc()["status"] == state


def test_unknown_run_is_a_no_op(tmp_path):
    with Env(tmp_path) as e:
        e.go("does-not-exist")
        e.execute.assert_not_awaited()


def test_audio_is_removed_if_the_run_was_deleted_while_executing(tmp_path):
    with Env(tmp_path) as e:
        async def execute_then_delete(req, synth, channel=None):
            res = await e._execute(req, synth, channel)
            svc.delete_run(ORG, e.run["run_id"])
            return res
        e.execute.side_effect = execute_then_delete
        e.go()
        assert e.db["SimulatorRuns"].count_documents({}) == 0
        assert e.storage.client.remove_object.call_count == 3


def test_upload_failure_fails_the_run(tmp_path):
    with Env(tmp_path) as e:
        e.storage.put_object_bytes.side_effect = OSError("minio down")
        e.go()
        assert e.doc()["status"] == "failed" and "audio" in e.doc()["error"].lower()


def test_job_is_registered_with_the_worker_and_a_generous_timeout():
    names = {getattr(f, "name", getattr(f, "__name__", None)): f for f in WorkerSettings.functions}
    assert FunctionNames.RUN_SIMULATION.value in names
    assert getattr(names["run_simulation"], "timeout_s", None) >= 2400



# ---------------- steered runs ----------------
def test_a_steered_run_gets_a_channel_for_its_own_run(tmp_path):
    with Env(tmp_path, preset="steered") as e:
        e.go()
        ch = e.seen.channel
        assert isinstance(ch, live.RedisChannel)
        asyncio.run(live.push_command(e.redis, e.run["run_id"], {"type": "finish"}))
        assert asyncio.run(ch.next_command(0.1)) == {"type": "finish"}
        assert e.seen.request.preset_id == "steered"


def test_an_automatic_run_gets_a_channel_too_so_it_can_be_listened_to(tmp_path):
    with Env(tmp_path) as e:
        e.go()
        assert isinstance(e.seen.channel, live.RedisChannel)


def test_a_steered_call_cannot_outlive_the_job_timeout(tmp_path):
    with Env(tmp_path, preset="steered") as e:
        e.go()
        names = {getattr(f, "name", None): f for f in WorkerSettings.functions}
        timeout = names["run_simulation"].timeout_s
        from apps.simulator.channel import MAX_CALL_S
        assert MAX_CALL_S + 300 <= timeout   # even the longest call leaves room for the verdict and the upload


def test_live_data_is_cleared_when_a_steered_run_ends(tmp_path):
    with Env(tmp_path, preset="steered") as e:
        asyncio.run(live.push_command(e.redis, e.run["run_id"], {"type": "interrupt"}))   # never read
        asyncio.run(live.RedisChannel(e.redis, e.run["run_id"]).publish({"type": "started"}))
        e.go()
        assert e.redis.lists == {}


def test_live_data_including_audio_is_cleared_after_an_automatic_run_too(tmp_path):
    with Env(tmp_path) as e:
        ch = live.RedisChannel(e.redis, e.run["run_id"])
        asyncio.run(ch.publish_audio("agent", b"\x00\x00"))
        asyncio.run(ch.publish({"type": "audio_format", "sample_rate": 8000, "codec": "mulaw"}))
        e.go()
        assert e.redis.lists == {} and e.redis.values == {}


def test_live_data_is_cleared_even_when_the_run_crashes(tmp_path):
    with Env(tmp_path, preset="steered") as e:
        e.execute.side_effect = RuntimeError("boom")
        asyncio.run(live.RedisChannel(e.redis, e.run["run_id"]).publish({"type": "started"}))
        e.go()
        assert e.doc()["status"] == "failed" and e.redis.lists == {}


def test_what_the_person_did_is_stored_with_the_run(tmp_path):
    with Env(tmp_path, preset="steered") as e:
        e.result_doc = {**DONE_DOC, "ended_reason": "finished",
                        "injections": [{"kind": "interrupt", "text": "t", "t_ms": 5.0, "agent_speaking": True}]}
        e.go()
        assert e.doc()["injections"][0]["kind"] == "interrupt" and e.doc()["ended_reason"] == "finished"


def test_the_length_the_person_chose_is_the_limit_of_the_call(tmp_path):
    with Env(tmp_path, preset="steered") as e:
        e.db["SimulatorRuns"].update_one({"run_id": e.run["run_id"]}, {"$set": {"max_duration_s": 90}})
        e.go()
        assert e.seen.request.max_duration_s == 90


def test_a_steered_run_stored_without_a_length_uses_the_default(tmp_path):
    with Env(tmp_path, preset="steered") as e:
        e.go()
        assert e.seen.request.max_duration_s == svc.DEFAULT_CALL_S
