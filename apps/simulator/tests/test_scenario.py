import copy

import pytest

from apps.simulator.scenario import ScenarioError, load_scenario

BASE = {
    "name": "barge-in mid sentence", "agent_id": "agent-123", "language": "hi",
    "seed": 42, "goal": "Confirm EMI payment",
}


def mk(**over):
    d = copy.deepcopy(BASE)
    d.update(over)
    return d


def test_minimal_valid_gets_defaults():
    s = load_scenario(mk())
    assert s.temperature == 0.0 and s.persona == "cooperative"
    assert s.max_duration_s == 120 and s.tags == [] and s.thresholds == {}
    assert s.behaviors == {} and s.turns == []


@pytest.mark.parametrize("missing", ["name", "agent_id", "language", "seed", "goal"])
def test_required_fields(missing):
    d = mk(); d.pop(missing)
    with pytest.raises(ScenarioError, match=missing):
        load_scenario(d)


def test_unknown_top_level_key_rejected():
    with pytest.raises(ScenarioError, match="bogus"):
        load_scenario(mk(bogus=1))


@pytest.mark.parametrize("lang", ["en", "HI", "", None, "hin"])
def test_language_must_be_hi_or_mr(lang):
    with pytest.raises(ScenarioError, match="language"):
        load_scenario(mk(language=lang))


def test_marathi_ok():
    assert load_scenario(mk(language="mr")).language == "mr"


@pytest.mark.parametrize("seed", ["42", 4.2, True, None])
def test_seed_must_be_int(seed):
    with pytest.raises(ScenarioError, match="seed"):
        load_scenario(mk(seed=seed))


@pytest.mark.parametrize("t", [-0.1, 1.5, "0"])
def test_temperature_range(t):
    with pytest.raises(ScenarioError, match="temperature"):
        load_scenario(mk(temperature=t))


@pytest.mark.parametrize("v", [0, -5, "9"])
def test_max_duration_positive(v):
    with pytest.raises(ScenarioError, match="max_duration_s"):
        load_scenario(mk(max_duration_s=v))


def test_behaviors_validated():
    ok = {"barge_in": {"trigger": {"type": "after_ms", "ms": 800}, "content": "full", "max_per_call": 1},
          "re_ask": {"max_retries": 2, "phrasings": ["a", "b"]},
          "follow_up": {"questions": ["q1"]}}
    s = load_scenario(mk(behaviors=ok))
    assert s.behaviors["barge_in"]["trigger"]["ms"] == 800


@pytest.mark.parametrize("bad", [
    {"barge_in": {"trigger": {"type": "x"}}},
    {"barge_in": {"content": "full"}},                       # trigger missing
    {"barge_in": {"trigger": {"type": "after_ms", "ms": 1}, "extra": 1}},
    {"re_ask": {"max_retries": 3, "phrasings": ["a"]}},
    {"re_ask": {"max_retries": -1, "phrasings": []}},
    {"follow_up": {"questions": "not a list"}},
    {"unknown_behavior": {}},
])
def test_bad_behaviors(bad):
    with pytest.raises(ScenarioError):
        load_scenario(mk(behaviors=bad))


def test_thresholds_validated():
    s = load_scenario(mk(thresholds={"barge_in_stop_ms_max": 500, "goal_completed": True}))
    assert s.thresholds["barge_in_stop_ms_max"] == 500
    for bad in ({"barge_in_stop_ms_max": -1}, {"nope": 1}, {"goal_completed": "yes"},
                {"turn_latency_p95_ms_max": "fast"}):
        with pytest.raises(ScenarioError):
            load_scenario(mk(thresholds=bad))


def test_turn_expectations():
    turns = [{"say": "हाँ, बोलिए।", "expect": {"type": "regex", "value": r"EMI|किस्त"}},
             {"say": "ठीक है", "expect": {"type": "exact", "value": "धन्यवाद"}},
             {"say": "और?", "expect": {"type": "semantic", "value": "confirms payment link", "threshold": 0.8}}]
    assert len(load_scenario(mk(turns=turns)).turns) == 3
    for bad in ([{"say": ""}], [{"say": "x", "expect": {"type": "regex", "value": "("}}],
                [{"say": "x", "expect": {"type": "semantic", "value": "v", "threshold": 2}}],
                [{"say": "x", "expect": {"type": "magic", "value": "v"}}], [{"expect": {}}]):
        with pytest.raises(ScenarioError):
            load_scenario(mk(turns=bad))


def test_yaml_file_roundtrip_utf8(tmp_path):
    p = tmp_path / "s.yaml"
    p.write_text("""
name: मराठी re-ask
agent_id: a1
language: mr
seed: 7
goal: अपॉइंटमेंट बुक करणे
tags: [smoke, mr]
behaviors:
  re_ask: {max_retries: 1, phrasings: ["पुन्हा सांगा"]}
""", encoding="utf-8")
    s = load_scenario(p)
    assert s.name == "मराठी re-ask" and s.behaviors["re_ask"]["phrasings"] == ["पुन्हा सांगा"]


def test_config_hash_is_stable_and_sensitive():
    a, b = load_scenario(mk()), load_scenario(mk())
    assert a.config_hash() == b.config_hash()
    assert a.config_hash() != load_scenario(mk(seed=43)).config_hash()


def test_non_mapping_rejected(tmp_path):
    p = tmp_path / "bad.yaml"; p.write_text("- just\n- a list\n")
    with pytest.raises(ScenarioError):
        load_scenario(p)
