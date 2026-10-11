import json

from apps.simulator.events import Clock, EventLog


def test_clock_is_relative_ms():
    t = [100.0]
    c = Clock(now=lambda: t[0])
    t[0] = 100.25
    assert c.ms() == 250.0


def test_log_orders_by_time_and_finds():
    log = EventLog()
    log.add(300, "testbot", "barge_in_fired")
    log.add(100, "bot", "bot_started_speaking")
    log.add(200, "bot", "bot_started_speaking")
    assert [e.t_ms for e in log.events] == [100, 200, 300]
    assert len(log.find("bot_started_speaking")) == 2
    assert log.first("barge_in_fired").t_ms == 300
    assert log.first("nope") is None
    assert log.find("bot_started_speaking", after_ms=150)[0].t_ms == 200


def test_jsonl_roundtrip_unicode(tmp_path):
    log = EventLog()
    log.add(1.5, "testbot", "utterance", text="रुकिए, मैं पेमेंट कर दूँगा")
    p = tmp_path / "e.jsonl"
    log.write_jsonl(p)
    raw = p.read_text(encoding="utf-8")
    assert "रुकिए" in raw  # not \u-escaped
    back = EventLog.read_jsonl(p)
    assert back.events[0].data["text"].startswith("रुकिए")
    assert json.loads(raw.splitlines()[0])["t_ms"] == 1.5


def test_read_rejects_corrupt_line(tmp_path):
    p = tmp_path / "e.jsonl"
    p.write_text('{"t_ms":1,"source":"bot","name":"x","data":{}}\nBROKEN\n')
    import pytest
    with pytest.raises(ValueError):
        EventLog.read_jsonl(p)
