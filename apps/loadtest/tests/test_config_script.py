import json

import pytest

from apps.loadtest.config import ConfigError, LoadTestConfig, load_config_file
from apps.loadtest.script import ScriptError, load_script

URL = "ws://localhost:7860/simulator/agent/org1/agent1"


def cfg(**kw):
    return LoadTestConfig(url=URL, script="q.txt", **kw)


# ---- config -----------------------------------------------------------------------------
def test_defaults_are_valid():
    assert cfg().validate().callers == 10


@pytest.mark.parametrize("kw,fragment", [
    (dict(url="http://x/simulator/agent/a/b"), "ws://"),
    (dict(url="ws://x/other/path"), "/simulator/agent/"),
    (dict(callers=0), "at least 1"),
    (dict(callers=5000), "allow_large"),
    (dict(workers=0), "workers"),
    (dict(callers=2, workers=3), "more than callers"),
    (dict(ramp_per_sec=0), "ramp_per_sec"),
    (dict(record="wav"), "record"),
    (dict(provider="twilio"), "provider"),
    (dict(answer_timeout_s=30, answer_max_s=10), "answer_max_s"),
    (dict(think_time_s=-1), "negative"),
    (dict(sample_rate=44100), "8000 or 16000"),
    (dict(stop_ramp_at_error_rate=0), "stop_ramp"),
    (dict(questions_per_call=0), "questions_per_call"),
    (dict(max_duration_s=0), "max_duration_s"),
])
def test_bad_settings_are_refused_with_the_reason(kw, fragment):
    base = dict(url=URL, script="q.txt")
    base.update(kw)
    with pytest.raises(ConfigError, match=fragment):
        LoadTestConfig(**base).validate()


def test_large_runs_need_an_explicit_ok():
    assert cfg(callers=5000, allow_large=True).validate().callers == 5000


def test_worker_count_is_derived_from_callers_and_never_exceeds_them():
    assert cfg(callers=1).worker_count() == 1
    assert cfg(callers=3, workers=2).worker_count() == 2
    assert 1 <= cfg(callers=500).worker_count() <= 5


def test_provider_is_added_to_the_wire_url_once():
    assert cfg().wire_url() == URL
    assert cfg(provider="plivo").wire_url() == URL + "?provider=plivo"
    c = LoadTestConfig(url=URL + "?provider=vobiz&x=1", script="q", provider="plivo")
    assert c.wire_url().count("provider=") == 1 and "x=1" in c.wire_url() and "plivo" in c.wire_url()


def test_stats_url_follows_the_scheme_and_host():
    assert cfg().stats_url() == "http://localhost:7860/simulator/stats"
    assert LoadTestConfig(url="wss://h.example/simulator/agent/a/b", script="q").stats_url() == \
        "https://h.example/simulator/stats"


def test_secrets_never_appear_in_the_public_dict_or_repr():
    c = cfg(token="s3cret", sarvam_api_key="key-123")
    d = c.public_dict()
    assert d["token"] == "***" and d["sarvam_api_key"] == "***"
    assert "s3cret" not in json.dumps(d) and "s3cret" not in repr(c) and "key-123" not in repr(c)
    assert cfg().public_dict()["token"] is None


def test_the_recording_budget_is_shared_between_callers():
    assert cfg(callers=10, max_record_gb=10).per_call_record_cap_bytes() == 1024 ** 3
    assert cfg(record="none").per_call_record_cap_bytes() == 0


def test_a_settings_file_refuses_secrets_and_unknown_keys(tmp_path):
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"callers": 5, "ramp_per_sec": 2}))
    assert load_config_file(str(f)) == {"callers": 5, "ramp_per_sec": 2}
    f.write_text(json.dumps({"token": "x"}))
    with pytest.raises(ConfigError, match="environment"):
        load_config_file(str(f))
    f.write_text(json.dumps({"callerz": 5}))
    with pytest.raises(ConfigError, match="unknown"):
        load_config_file(str(f))
    f.write_text("[1]")
    with pytest.raises(ConfigError, match="JSON object"):
        load_config_file(str(f))


# ---- script -----------------------------------------------------------------------------
def test_txt_script_skips_blank_and_comment_lines(tmp_path):
    f = tmp_path / "q.txt"
    f.write_text("# header\n\nwhat is the price of wheat?\n  second   question \n", encoding="utf-8")
    qs = load_script(str(f))
    assert [(q.index, q.text, q.language) for q in qs] == [
        (0, "what is the price of wheat?", "hi"), (1, "second question", "hi")]


def test_csv_script_with_header_and_per_question_language(tmp_path):
    f = tmp_path / "q.csv"
    f.write_text("question,language\nगेहूं का भाव क्या है?,hi\nwhat is a mandi?,en\nno language here\n",
                 encoding="utf-8-sig")
    qs = load_script(str(f), default_language="mr")
    assert [(q.text, q.language) for q in qs] == [
        ("गेहूं का भाव क्या है?", "hi"), ("what is a mandi?", "en"), ("no language here", "mr")]


def test_json_script_accepts_strings_and_objects(tmp_path):
    f = tmp_path / "q.json"
    f.write_text(json.dumps(["a one", {"question": "b two", "language": "ta"}]), encoding="utf-8")
    assert [(q.text, q.language) for q in load_script(str(f))] == [("a one", "hi"), ("b two", "ta")]


@pytest.mark.parametrize("name,body,fragment", [
    ("q.csv", "question,language\nhello,xx\n", "line 2: unsupported language"),
    ("q.json", "{}", "list of questions"),
    ("q.json", "[1]", "item 1"),
    ("q.json", "not json", "not valid JSON"),
    ("q.txt", "\n\n# only comments\n", "no questions"),
])
def test_script_problems_name_the_line(tmp_path, name, body, fragment):
    f = tmp_path / name
    f.write_text(body, encoding="utf-8")
    with pytest.raises(ScriptError, match=fragment):
        load_script(str(f))


def test_missing_script_and_bad_default_language_are_errors(tmp_path):
    with pytest.raises(ScriptError, match="cannot read"):
        load_script(str(tmp_path / "nope.txt"))
    f = tmp_path / "q.txt"
    f.write_text("hello\n")
    with pytest.raises(ScriptError, match="unsupported language"):
        load_script(str(f), default_language="klingon")


def test_limit_and_seeded_shuffle_are_deterministic(tmp_path):
    f = tmp_path / "q.txt"
    f.write_text("\n".join(f"question {i}" for i in range(20)))
    first = load_script(str(f), shuffle_seed=7)
    again = load_script(str(f), shuffle_seed=7)
    assert [q.index for q in first] == [q.index for q in again] != list(range(20))
    assert sorted(q.index for q in first) == list(range(20))   # index stays the script position
    assert [q.index for q in load_script(str(f), limit=3)] == [0, 1, 2]
    assert len(load_script(str(f), shuffle_seed=7, limit=5)) == 5


def test_question_keys_distinguish_text_and_language():
    from apps.loadtest.script import Question
    assert Question(0, "a", "hi").key() == Question(9, "a", "hi").key()
    assert Question(0, "a", "hi").key() != Question(0, "a", "en").key()
