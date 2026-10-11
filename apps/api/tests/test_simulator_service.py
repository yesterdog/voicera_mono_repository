"""SimulatorRuns storage, filters and access rules."""
from __future__ import annotations

from unittest.mock import patch

import pytest

from app.services import simulator_service as svc
from tests.fake_mongo import FakeDatabase


@pytest.fixture
def db():
    fake = FakeDatabase()
    with patch.object(svc, "get_database", return_value=fake):
        yield fake


def make(org="org1", by="a@x.com", **kw):
    base = dict(agent_id="ag1", agent_name="Agent One", preset_id="barge_in", language="hi")
    base.update(kw)
    return svc.create_run(org, by, **base)


def stamp(db, run_id, created_at, **extra):
    """Pin created_at (and any other field) so date filters are deterministic."""
    db["SimulatorRuns"].update_one({"run_id": run_id}, {"$set": {"created_at": created_at, **extra}})


# ---------------- create / get ----------------
def test_create_run_is_queued_and_org_scoped(db):
    run = make()
    assert run["status"] == "queued" and run["org_id"] == "org1" and run["created_by"] == "a@x.com"
    assert run["kind"] == "barge_in" and run["preset_label"] == "Barge-in"
    assert run["agent_name"] == "Agent One" and run["language"] == "hi"
    assert run["verdict_status"] is None and run["error"] is None
    assert len(run["run_id"]) >= 32
    assert run["created_at"].endswith("Z") and "T" in run["created_at"]


def test_run_ids_are_unique(db):
    assert make()["run_id"] != make()["run_id"]


def test_get_run_returns_full_document_only_for_its_org(db):
    run = make()
    assert svc.get_run("org1", run["run_id"])["run_id"] == run["run_id"]
    with pytest.raises(svc.SimulatorRunNotFoundError):
        svc.get_run("org2", run["run_id"])
    with pytest.raises(svc.SimulatorRunNotFoundError):
        svc.get_run("org1", "nope")


# ---------------- lifecycle ----------------
def test_lifecycle_queued_running_completed(db):
    run = make()
    rid = run["run_id"]
    svc.mark_running("org1", rid)
    assert svc.get_run("org1", rid)["status"] == "running"
    assert svc.get_run("org1", rid)["started_at"]
    result = {"status": "completed", "error": None, "provider": "vobiz", "codec": "mulaw",
              "sample_rate": 8000, "verdict": {"status": "pass", "failure_reason": None},
              "metrics": {"stop_latency_ms": 2204.4, "signal_latency_ms": 2073.7, "duration_ms": 9000},
              "events": [{"t_ms": 1, "source": "bot", "name": "x"}], "transcripts": [],
              "waveform": {"bins": 4, "bin_ms": 1, "bot": [0, 1, 0, 0], "testbot": [0, 0, 1, 0]},
              "caller": {"text": "t", "language": "hi", "fire_ms": 1, "end_ms": 2}}
    svc.complete_run("org1", rid, result, {"bucket": "b", "keys": {"bot": "k"}})
    done = svc.get_run("org1", rid)
    assert done["status"] == "completed" and done["finished_at"]
    assert done["verdict_status"] == "pass" and done["metrics"]["stop_latency_ms"] == 2204.4
    assert done["artifacts"] == {"bucket": "b", "keys": {"bot": "k"}}
    assert done["waveform"]["bins"] == 4


def test_completed_run_with_a_failed_verdict_keeps_the_verdict(db):
    rid = make()["run_id"]
    svc.complete_run("org1", rid, {"status": "completed", "verdict": {"status": "fail", "failure_reason": "did_not_stop"},
                                   "metrics": {}, "events": [], "transcripts": [], "waveform": None,
                                   "caller": {}, "error": None}, None)
    got = svc.get_run("org1", rid)
    assert got["verdict_status"] == "fail" and got["failure_reason"] == "did_not_stop"


def test_failed_run_stores_the_message(db):
    rid = make()["run_id"]
    svc.fail_run("org1", rid, "The agent did not start speaking")
    got = svc.get_run("org1", rid)
    assert got["status"] == "failed" and got["error"] == "The agent did not start speaking"
    assert got["finished_at"] and got["verdict_status"] is None


def test_runner_failure_result_is_stored_as_failed(db):
    rid = make()["run_id"]
    svc.complete_run("org1", rid, {"status": "failed", "error": "pipeline 1011", "verdict": None,
                                   "metrics": {}, "events": [], "transcripts": [], "waveform": None,
                                   "caller": {}}, None)
    assert svc.get_run("org1", rid)["status"] == "failed"


def test_updates_to_a_deleted_run_are_a_quiet_no_op(db):
    rid = make()["run_id"]
    svc.delete_run("org1", rid)
    assert svc.mark_running("org1", rid) is False
    assert svc.fail_run("org1", rid, "x") is False
    assert svc.complete_run("org1", rid, {"status": "completed", "verdict": None, "metrics": {}, "events": [],
                                          "transcripts": [], "waveform": None, "caller": {}}, None) is False


# ---------------- list / filters ----------------
def seed(db):
    rows = [
        ("org1", "a@x.com", "ag1", "hi", "2026-10-01T10:00:00.000000Z", "pass"),
        ("org1", "b@x.com", "ag1", "mr", "2026-10-03T12:00:00.000000Z", "fail"),
        ("org1", "a@x.com", "ag2", "hi", "2026-10-05T23:59:59.999999Z", "pass"),
        ("org1", "c@x.com", "ag2", "mr", "2026-10-06T00:00:00.000000Z", "warn"),
        ("org2", "a@x.com", "ag1", "hi", "2026-10-03T00:00:00.000000Z", "pass"),
    ]
    ids = []
    for org, by, ag, lang, at, verdict in rows:
        r = make(org, by, agent_id=ag, language=lang)
        stamp(db, r["run_id"], at, verdict_status=verdict, status="completed")
        ids.append(r["run_id"])
    return ids


def ids_of(runs):
    return [r["run_id"] for r in runs]


def test_list_is_org_scoped_newest_first_with_total(db):
    ids = seed(db)
    runs, total = svc.list_runs("org1")
    assert total == 4 and ids_of(runs) == [ids[3], ids[2], ids[1], ids[0]]
    assert svc.list_runs("org2")[1] == 1
    assert svc.list_runs("nobody") == ([], 0)


def test_heavy_fields_are_not_in_list_rows(db):
    seed(db)
    runs, _ = svc.list_runs("org1")
    assert all(not ({"events", "transcripts", "waveform"} & set(r)) for r in runs)
    assert all("run_id" in r and "verdict_status" in r for r in runs)


def test_pagination(db):
    ids = seed(db)
    page, total = svc.list_runs("org1", limit=2, offset=1)
    assert total == 4 and ids_of(page) == [ids[2], ids[1]]


def test_date_range_is_inclusive_at_both_ends(db):
    ids = seed(db)
    runs, total = svc.list_runs("org1", date_from="2026-10-03", date_to="2026-10-05")
    assert sorted(ids_of(runs)) == sorted([ids[1], ids[2]]) and total == 2   # the 23:59:59.999999 one is in
    assert svc.list_runs("org1", date_from="2026-10-06")[1] == 1
    assert svc.list_runs("org1", date_to="2026-10-01")[1] == 1


def test_date_bounds_accept_full_instants_in_any_offset(db):
    ids = seed(db)
    # 2026-10-03T17:30+05:30 == 12:00Z, exactly the second run
    runs, _ = svc.list_runs("org1", date_from="2026-10-03T17:30:00+05:30", date_to="2026-10-03T17:30:00+05:30")
    assert ids_of(runs) == [ids[1]]


def test_bad_date_is_a_value_error(db):
    with pytest.raises(ValueError):
        svc.list_runs("org1", date_from="yesterday")


def test_filter_by_creator_language_status_verdict_and_agent(db):
    ids = seed(db)
    assert ids_of(svc.list_runs("org1", created_by="a@x.com")[0]) == [ids[2], ids[0]]
    assert sorted(ids_of(svc.list_runs("org1", languages=["mr"])[0])) == sorted([ids[3], ids[1]])
    assert svc.list_runs("org1", languages=["hi", "mr"])[1] == 4
    assert svc.list_runs("org1", verdicts=["fail", "warn"])[1] == 2
    assert svc.list_runs("org1", agent_id="ag2")[1] == 2
    assert svc.list_runs("org1", statuses=["queued"])[1] == 0
    assert svc.list_runs("org1", created_by="a@x.com", languages=["hi"], verdicts=["pass"])[1] == 2


def test_empty_language_list_means_no_filter(db):
    seed(db)
    assert svc.list_runs("org1", languages=[])[1] == 4
    assert svc.list_runs("org1", languages=None)[1] == 4


def test_creators_with_counts_scoped_to_the_org(db):
    seed(db)
    assert svc.list_creators("org1") == [
        {"email": "a@x.com", "count": 2}, {"email": "b@x.com", "count": 1}, {"email": "c@x.com", "count": 1}]
    assert svc.list_creators("org2") == [{"email": "a@x.com", "count": 1}]


# ---------------- delete + access ----------------
def test_delete_returns_the_document_for_artifact_cleanup(db):
    rid = make()["run_id"]
    svc.complete_run("org1", rid, {"status": "completed", "verdict": None, "metrics": {}, "events": [],
                                   "transcripts": [], "waveform": None, "caller": {}}, {"bucket": "b", "keys": {"bot": "k"}})
    gone = svc.delete_run("org1", rid)
    assert gone["artifacts"]["keys"] == {"bot": "k"}
    with pytest.raises(svc.SimulatorRunNotFoundError):
        svc.get_run("org1", rid)


def test_delete_in_another_org_is_not_found(db):
    rid = make("org1")["run_id"]
    with pytest.raises(svc.SimulatorRunNotFoundError):
        svc.delete_run("org2", rid)
    assert svc.get_run("org1", rid)


@pytest.mark.parametrize("role,own,expected", [
    ("super_admin", False, True), ("admin", False, True),
    ("member", True, True), ("member", False, False),
    (None, True, True), (None, False, False), ("viewer", False, False),
])
def test_can_manage_rule(role, own, expected):
    user = {"email": "me@x.com", "org_id": "org1", "role": role}
    run = {"created_by": "me@x.com" if own else "other@x.com", "org_id": "org1"}
    assert svc.can_manage(user, run) is expected


def test_cannot_manage_a_run_of_another_org_even_as_admin():
    assert svc.can_manage({"email": "a", "org_id": "org1", "role": "admin"},
                          {"created_by": "a", "org_id": "org2"}) is False


def test_email_comparison_is_case_insensitive():
    assert svc.can_manage({"email": "Me@X.com", "org_id": "o", "role": "member"},
                          {"created_by": "me@x.com", "org_id": "o"}) is True
