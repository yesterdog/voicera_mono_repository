"""Starting a call from a plan: validation, snapshot, summary, and the old scenarios as plans."""
from __future__ import annotations

import pytest

from app.services import simulator_service as svc
from tests.test_simulator_steering_routes import ORG, SteerEnv, steer_env


def start(env, plan, **extra):
    return env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "plan": plan, **extra})


BARGE = {"call": {"language": "hi"}, "behaviours": {"barge_in": {"on": True}}}


def stored(env, run_id):
    return env.db["SimulatorRuns"].find_one({"run_id": run_id})


def test_a_run_is_started_from_a_plan():
    with steer_env() as env:
        res = start(env, {"call": {"language": "mr", "length_s": 120},
                          "behaviours": {"barge_in": {"on": True}, "backchannel": {"on": True}}})
        assert res.status_code == 202, res.text
        body = res.json()
        assert body["tests"] == ["backchannel", "barge_in"] and body["language"] == "mr"
        assert body["kind"] == "call" and body["preset_label"] == "Call" and body["max_duration_s"] == 120
        env.enqueue.assert_awaited_once()


def test_the_run_keeps_the_resolved_plan_it_will_run_with():
    with steer_env() as env:
        run_id = start(env, BARGE).json()["run_id"]
        doc = stored(env, run_id)
        assert doc["plan"] == {
            "version": 1, "call": {"language": "hi", "length_s": 300, "respond": True},
            "behaviours": {"barge_in": {"on": True, "after_ms": 2500, "text": None}}}
        assert doc["tests"] == ["barge_in"]
        detail = env.client.get(f"/api/v1/simulator/runs/{run_id}").json()
        assert detail["plan"] == doc["plan"] and detail["results"] == []


def test_a_plan_with_nothing_ticked_is_a_smooth_call():
    with steer_env() as env:
        res = start(env, {"call": {"language": "hi"}})
        assert res.status_code == 202 and res.json()["tests"] == []


@pytest.mark.parametrize("plan,fragment", [
    ({}, "call"),
    ({"call": {"language": "xx"}}, "language"),
    ({"call": {"language": "hi", "length_s": 5}}, "length_s"),
    ({"call": {"language": "hi"}, "behaviours": {"noise": {"on": True}}}, "noise"),
    ({"call": {"language": "hi"}, "behaviours": {"barge_in": {"on": True, "after_ms": 5}}}, "after_ms"),
])
def test_an_invalid_plan_is_422_and_says_what_is_wrong(plan, fragment):
    with steer_env() as env:
        res = start(env, plan)
        assert res.status_code == 422
        messages = " ".join(item["msg"] for item in res.json()["detail"])
        assert fragment in messages
        assert env.db["SimulatorRuns"].count_documents({}) == 0


def test_a_run_needs_a_plan_or_an_old_scenario_but_not_both():
    with steer_env() as env:
        url = "/api/v1/simulator/runs"
        assert env.client.post(url, json={"agent_id": "ag1"}).status_code == 422
        both = env.client.post(url, json={"agent_id": "ag1", "plan": BARGE, "preset": "barge_in", "language": "hi"})
        assert both.status_code == 422


def test_an_old_scenario_becomes_a_plan():
    with steer_env() as env:
        res = env.client.post("/api/v1/simulator/runs", json={"agent_id": "ag1", "preset": "backchannel",
                                                             "language": "hi"})
        assert res.status_code == 202
        doc = stored(env, res.json()["run_id"])
        assert doc["plan"]["behaviours"] == {"backchannel": {"on": True}} and doc["tests"] == ["backchannel"]
        assert res.json()["preset_label"].startswith("Backchannel")


def test_the_list_shows_which_tests_each_run_had():
    with steer_env() as env:
        start(env, BARGE)
        start(env, {"call": {"language": "hi"}})
        rows = env.client.get("/api/v1/simulator/runs").json()["runs"]
        assert sorted(tuple(r["tests"]) for r in rows) == [(), ("barge_in",)]


def test_the_catalogue_describes_the_tests_for_the_create_page():
    with steer_env() as env:
        body = env.client.get("/api/v1/simulator/catalogue").json()
        assert [t["id"] for t in body["tests"]] == ["barge_in", "follow_up", "backchannel"]
        assert body["call"]["length_s"]["default"] == 300 and "hi" in body["call"]["languages"]


def test_the_results_of_a_finished_call_are_returned():
    with steer_env() as env:
        run_id = start(env, BARGE).json()["run_id"]
        results = [{"test": "barge_in", "status": "pass", "source": "auto", "checks": []}]
        env.db["SimulatorRuns"].update_one({"run_id": run_id}, {"$set": {"results": results, "status": "completed"}})
        detail = env.client.get(f"/api/v1/simulator/runs/{run_id}").json()
        assert detail["results"] == results


def test_any_running_call_takes_commands_not_only_a_special_kind():
    with steer_env() as env:
        run_id = start(env, BARGE).json()["run_id"]
        env.db["SimulatorRuns"].update_one({"run_id": run_id}, {"$set": {"status": "running"}})
        assert env.send(run_id, {"type": "interrupt", "text": "फ़ीस कितनी है?"}).status_code == 202
        assert env.send(run_id, {"type": "interrupt", "text": "  "}).status_code == 422


def test_a_run_from_before_plans_still_shows_what_it_tested():
    with steer_env() as env:
        for kind, expected in (("barge_in", ["barge_in"]), ("backchannel", ["backchannel"]), ("steered", [])):
            run = env.seed(kind=kind)
            env.db["SimulatorRuns"].update_one({"run_id": run["run_id"]}, {"$set": {"tests": None, "plan": None}})
            rows = {r["run_id"]: r for r in env.client.get("/api/v1/simulator/runs").json()["runs"]}
            assert rows[run["run_id"]]["tests"] == expected, kind


def test_the_automatic_barge_in_can_be_switched_on_and_off_during_a_call():
    with steer_env() as env:
        run_id = start(env, {"call": {"language": "hi"}}).json()["run_id"]
        env.db["SimulatorRuns"].update_one({"run_id": run_id}, {"$set": {"status": "running"}})
        assert env.send(run_id, {"type": "barge_in", "on": True, "after_ms": 3000, "text": "फ़ीस?"}).status_code == 202
        assert env.send(run_id, {"type": "barge_in", "on": False}).status_code == 202
        from tests.test_simulator_steering_routes import pending
        assert pending(env, run_id) == [
            {"type": "barge_in", "on": True, "after_ms": 3000, "text": "फ़ीस?"},
            {"type": "barge_in", "on": False},
        ]


@pytest.mark.parametrize("body", [
    {"type": "barge_in"},
    {"type": "barge_in", "on": True, "after_ms": 10},
    {"type": "barge_in", "on": True, "after_ms": "3000"},
    {"type": "barge_in", "on": True, "text": "x" * 301},
])
def test_a_bad_barge_in_setting_is_422(body):
    with steer_env() as env:
        run_id = start(env, {"call": {"language": "hi"}}).json()["run_id"]
        env.db["SimulatorRuns"].update_one({"run_id": run_id}, {"$set": {"status": "running"}})
        assert env.send(run_id, body).status_code == 422


def test_the_catalogue_says_which_behaviours_can_be_switched_on_during_a_call():
    with steer_env() as env:
        tests = env.client.get("/api/v1/simulator/catalogue").json()["tests"]
        assert {t["id"]: t["live"] for t in tests} == {
            "barge_in": True, "follow_up": True, "backchannel": False}


def test_a_plain_call_replies_to_the_agent_by_default_and_a_plan_can_turn_that_off():
    with steer_env() as env:
        plain = start(env, {"call": {"language": "hi"}}).json()["run_id"]
        silent = start(env, {"call": {"language": "hi", "respond": False}}).json()["run_id"]
        assert stored(env, plain)["plan"]["call"]["respond"] is True
        assert stored(env, silent)["plan"]["call"]["respond"] is False
        assert start(env, {"call": {"language": "hi", "respond": "no"}}).status_code == 422


def test_the_replies_can_be_switched_off_during_a_call():
    with steer_env() as env:
        run_id = start(env, {"call": {"language": "hi"}}).json()["run_id"]
        env.db["SimulatorRuns"].update_one({"run_id": run_id}, {"$set": {"status": "running"}})
        assert env.send(run_id, {"type": "respond", "on": False}).status_code == 202
        assert env.send(run_id, {"type": "respond"}).status_code == 422


# ---- follow-up questions ---------------------------------------------------------------------

def test_a_run_can_be_started_with_follow_up_questions():
    with steer_env() as env:
        res = start(env, {"call": {"language": "hi"}, "behaviours": {"follow_up": {"on": True, "questions": ["फ़ीस?"]}}})
        assert res.status_code == 202, res.text
        assert res.json()["tests"] == ["follow_up"]
        assert stored(env, res.json()["run_id"])["plan"]["behaviours"] == {
            "follow_up": {"on": True, "questions": ["फ़ीस?"]}}


@pytest.mark.parametrize("plan,fragment", [
    ({"call": {"language": "hi", "respond": False}, "behaviours": {"follow_up": {"on": True}}}, "repl"),
    ({"call": {"language": "hi"}, "behaviours": {"follow_up": {"on": True, "questions": "x"}}}, "questions"),
    ({"call": {"language": "hi"}, "behaviours": {"follow_up": {"on": True, "depth": 2}}}, "depth"),
])
def test_a_bad_follow_up_plan_is_422_and_says_what_is_wrong(plan, fragment):
    with steer_env() as env:
        res = start(env, plan)
        assert res.status_code == 422
        assert fragment in " ".join(item["msg"] for item in res.json()["detail"])


def test_the_follow_up_questions_can_be_switched_on_and_off_during_a_call():
    with steer_env() as env:
        run_id = start(env, {"call": {"language": "hi"}}).json()["run_id"]
        env.db["SimulatorRuns"].update_one({"run_id": run_id}, {"$set": {"status": "running"}})
        assert env.send(run_id, {"type": "follow_up", "on": True, "questions": ["फ़ीस?", "कब?"]}).status_code == 202
        assert env.send(run_id, {"type": "follow_up", "on": True}).status_code == 202
        assert env.send(run_id, {"type": "follow_up", "on": False}).status_code == 202
        from tests.test_simulator_steering_routes import pending
        assert pending(env, run_id) == [
            {"type": "follow_up", "on": True, "questions": ["फ़ीस?", "कब?"]},
            {"type": "follow_up", "on": True},
            {"type": "follow_up", "on": False},
        ]


@pytest.mark.parametrize("body", [
    {"type": "follow_up"},
    {"type": "follow_up", "on": True, "questions": "फ़ीस?"},
    {"type": "follow_up", "on": True, "questions": [1]},
    {"type": "follow_up", "on": True, "questions": ["x" * 301]},
    {"type": "follow_up", "on": True, "questions": ["a"] * 6},
])
def test_a_bad_follow_up_command_is_422(body):
    with steer_env() as env:
        run_id = start(env, {"call": {"language": "hi"}}).json()["run_id"]
        env.db["SimulatorRuns"].update_one({"run_id": run_id}, {"$set": {"status": "running"}})
        assert env.send(run_id, body).status_code == 422
