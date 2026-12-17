"""One caller against the mock callee: timings, answers, recording, and how a call can end."""
import wave

import pytest

from apps.loadtest.caller import (COMPLETED, CONNECT_FAILED, DROPPED, HANDSHAKE_FAILED, HUNG_UP,
                                  UNRESPONSIVE, LoadCaller)
from apps.loadtest.config import LoadTestConfig
from apps.loadtest.script import Question
from apps.loadtest.speech import SpeechBank
from apps.simulator import audio

from .helpers import run
from .mock_callee import MockCallee

QUESTIONS = [Question(i, f"question number {i}", "hi") for i in range(3)]


def make_cfg(**kw):
    base = dict(url="ws://127.0.0.1:1/simulator/agent/o/a", script="x.txt", think_time_s=0.05,
                answer_settle_s=0.1, answer_timeout_s=3, answer_max_s=6, greeting_timeout_s=3,
                connect_timeout_s=2, handshake_timeout_s=2)
    base.update(kw)
    return LoadTestConfig(**base)


def make_bank(cfg, sr=8000, codec="mulaw", questions=QUESTIONS):
    # a loud tone per question, long enough to count as speech
    return SpeechBank.from_pcm({q: audio.tone(400 + 100 * q.index, sr) for q in questions}, sr, codec,
                               keep_pcm=cfg.record == "stereo")


async def call(mock, cfg=None, questions=QUESTIONS, call_dir=None, **kw):
    cfg = cfg or make_cfg()
    bank = make_bank(cfg, mock.sr, mock.wire, questions)
    c = LoadCaller(cfg, bank, questions, call_id="c1", caller_no=0, url=mock.url, call_dir=call_dir, **kw)
    return await c.run()


def test_a_full_call_collects_every_answer_and_timing(tmp_path):
    async def go():
        async with MockCallee(reply_ms=150, answer_ms=400, greeting_ms=300) as mock:
            return await call(mock, call_dir=tmp_path / "c1")

    r = run(go())
    assert r.outcome == COMPLETED, r.reason
    assert r.questions_asked == r.questions_answered == 3
    assert [q.answer_text for q in r.questions] == ["Answer 1", "Answer 2", "Answer 3"]
    assert [q.understood_text for q in r.questions] == ["question 1", "question 2", "question 3"]
    assert r.greeting_text == "Namaste, how can I help?"
    assert r.connect_ms is not None and r.handshake_ms is not None and r.greeting_ms is not None
    for q in r.questions:
        assert q.status == "answered"
        # the mock waits 150 ms after its own end-of-turn detection (300 ms of silence)
        assert 400 < q.reply_latency_ms < 900, q.reply_latency_ms
        assert 300 < q.answer_ms < 900, q.answer_ms
        assert 350 < q.answer_audio_ms < 450
        assert q.asked_wall > 0 and not q.early_reply


def test_the_recording_is_stereo_and_as_long_as_the_call(tmp_path):
    async def go():
        async with MockCallee(answer_ms=400, greeting_ms=300) as mock:
            return await call(mock, call_dir=tmp_path / "c1")

    r = run(go())
    with wave.open(r.recording) as w:
        assert (w.getnchannels(), w.getframerate(), w.getsampwidth()) == (2, 8000, 2)
        seconds = w.getnframes() / w.getframerate()
    assert r.recording_bytes == int(seconds * 8000 * 4)
    assert not r.recording_truncated
    # about as long as the call took (frames are written once per 20 ms tick)
    assert abs(seconds - (r.end_wall - r.connected_wall)) < 1.0
    assert (tmp_path / "c1" / "transcript.json").exists()


def test_no_recording_when_switched_off(tmp_path):
    async def go():
        async with MockCallee() as mock:
            return await call(mock, make_cfg(record="none"), call_dir=tmp_path / "c1")

    r = run(go())
    assert r.outcome == COMPLETED and r.recording is None
    assert not (tmp_path / "c1" / "call.wav").exists()
    assert [q.answer_text for q in r.questions] == ["Answer 1", "Answer 2", "Answer 3"]


def test_the_recording_stops_at_its_size_cap(tmp_path):
    async def go():
        async with MockCallee() as mock:
            return await call(mock, call_dir=tmp_path / "c1", record_cap_bytes=40_000)

    r = run(go())
    assert r.recording_truncated and r.recording_bytes <= 40_000
    assert r.outcome == COMPLETED


def test_works_on_the_16k_wire_format(tmp_path):
    async def go():
        async with MockCallee(wire="l16") as mock:
            return await call(mock)

    r = run(go())
    assert r.outcome == COMPLETED and r.questions_answered == 3


def test_a_callee_that_hangs_up_politely_is_not_a_failure():
    async def go():
        async with MockCallee(hang_up_after=1) as mock:
            return await call(mock)

    r = run(go())
    assert r.outcome == HUNG_UP and not r.failed
    assert r.questions_answered == 1 and r.close_code == 1000


def test_a_dropped_call_is_a_failure_with_its_close_code():
    async def go():
        async with MockCallee(drop_after=1) as mock:
            return await call(mock)

    r = run(go())
    assert r.outcome == DROPPED and r.failed and r.close_code == 1011
    assert r.questions_answered == 1


def test_a_callee_that_stops_answering_ends_the_call_as_unresponsive():
    qs = [Question(i, f"q{i}", "hi") for i in range(6)]

    async def go():
        async with MockCallee(silent_after=1) as mock:
            return await call(mock, make_cfg(answer_timeout_s=1.0, abort_after_no_answers=2), questions=qs)

    r = run(go())
    assert r.outcome == UNRESPONSIVE and r.failed
    assert [q.status for q in r.questions] == ["answered", "no_answer", "no_answer"]


def test_a_wrong_token_is_a_handshake_failure_not_a_hang():
    async def go():
        async with MockCallee(token="right") as mock:
            cfg = make_cfg()
            bank = make_bank(cfg)
            return await LoadCaller(cfg, bank, QUESTIONS, call_id="c", caller_no=0, url=mock.url,
                                    token="wrong").run()

    r = run(go())
    assert r.outcome == HANDSHAKE_FAILED and r.failed
    assert r.close_code == 1008


def test_the_token_is_sent_when_it_is_right():
    async def go():
        async with MockCallee(token="right") as mock:
            cfg = make_cfg()
            return await LoadCaller(cfg, make_bank(cfg), QUESTIONS[:1], call_id="c", caller_no=0,
                                    url=mock.url, token="right").run()

    assert run(go()).outcome == COMPLETED


def test_nothing_listening_is_a_connect_failure():
    async def go():
        cfg = make_cfg()
        return await LoadCaller(cfg, make_bank(cfg), QUESTIONS, call_id="c", caller_no=0,
                                url="ws://127.0.0.1:9/simulator/agent/o/a").run()

    r = run(go())
    assert r.outcome == CONNECT_FAILED and r.failed and r.connect_ms is None


def test_a_wire_format_mismatch_is_reported_before_any_speech():
    async def go():
        async with MockCallee(wire="l16") as mock:
            cfg = make_cfg()
            bank = make_bank(cfg, sr=8000, codec="mulaw")   # prepared for the wrong format
            return await LoadCaller(cfg, bank, QUESTIONS, call_id="c", caller_no=0, url=mock.url).run()

    r = run(go())
    assert r.outcome == HANDSHAKE_FAILED and "l16" in r.reason


def test_stop_ends_the_call_gracefully_and_keeps_what_was_heard(tmp_path):
    import asyncio

    async def go():
        async with MockCallee(answer_ms=300) as mock:
            cfg = make_cfg(think_time_s=0.3)
            stop = asyncio.Event()
            many = [Question(i, f"q{i}", "hi") for i in range(50)]
            bank = make_bank(cfg, questions=many)
            caller = LoadCaller(cfg, bank, many, call_id="c", caller_no=0, url=mock.url, stop=stop,
                                call_dir=tmp_path / "c")
            task = asyncio.create_task(caller.run())
            await asyncio.sleep(2.5)
            stop.set()
            return await asyncio.wait_for(task, 5)

    r = run(go())
    assert r.outcome == "stopped" and not r.failed
    assert 1 <= r.questions_answered < 50
    assert r.recording_bytes > 0


def test_a_slow_callee_shows_up_in_the_latency():
    async def go():
        async with MockCallee(reply_ms=700) as mock:
            return await call(mock, questions=QUESTIONS[:1])

    r = run(go())
    assert r.questions[0].reply_latency_ms > 900


def test_questions_asked_in_the_scripts_order_keep_their_script_index():
    qs = [Question(7, "seventh", "hi"), Question(2, "second", "hi")]

    async def go():
        async with MockCallee() as mock:
            return await call(mock, questions=qs)

    r = run(go())
    assert [(q.position, q.index) for q in r.questions] == [(0, 7), (1, 2)]


# ---------------------------------------------------------------------------- a call of fixed length
def test_with_a_duration_the_caller_starts_over_when_the_script_runs_out():
    questions = QUESTIONS[:2]

    async def go():
        async with MockCallee(reply_ms=100, answer_ms=300, greeting_ms=300) as mock:
            return await call(mock, make_cfg(call_duration_s=5, record="none"), questions=questions)

    r = run(go())
    assert r.outcome == COMPLETED, r.reason
    asked = [q.index for q in r.questions]
    assert len(asked) >= 4 and asked[:4] == [0, 1, 0, 1]          # the same questions, again
    assert [q.position for q in r.questions] == list(range(len(asked)))
    assert all(q.status == "answered" for q in r.questions)
    # it stops asking once the time is up, and only the question in flight is finished
    assert 4.5 < r.end_wall - r.connected_wall < 8.5


def test_a_callee_that_hangs_up_during_a_timed_call_is_still_a_hang_up():
    async def go():
        async with MockCallee(reply_ms=100, answer_ms=300, greeting_ms=300, hang_up_after=1) as mock:
            return await call(mock, make_cfg(call_duration_s=30, record="none"), questions=QUESTIONS[:2])

    r = run(go())
    assert r.outcome == HUNG_UP and r.questions_answered == 1


def test_the_duration_must_be_sensible():
    from apps.loadtest.config import ConfigError
    for bad in (0, -5, 7200, 9000):
        with pytest.raises(ConfigError, match="call_duration_s"):
            make_cfg(call_duration_s=bad).validate()
    make_cfg(call_duration_s=120).validate()


def test_hanging_up_on_time_cuts_the_question_in_flight_and_does_not_count_it():
    async def go():
        async with MockCallee(reply_ms=100, answer_ms=6000, greeting_ms=300) as mock:
            cfg = make_cfg(call_duration_s=2.5, hang_up_on_time=True, record="none", answer_max_s=30)
            return await call(mock, cfg, questions=QUESTIONS[:2])

    import time
    t = time.monotonic()
    r = run(go())
    assert time.monotonic() - t < 5.5                    # it did not wait for the 6 s answer to finish
    assert r.outcome == COMPLETED, r.reason
    assert [q.status for q in r.questions] == ["cut"] and r.questions_asked == 0
    from apps.loadtest import report as rpt
    rep = rpt.build_report({"slo_p95_ms": 8000, "slo_error_rate": 0.05}, {"callers_requested": 1}, [r.to_dict()], [])
    assert rep["questions"]["asked"] == 0 and rep["calls"]["failure_rate"] == 0.0


def test_the_ramp_can_start_callers_in_steps():
    from apps.loadtest.config import ConfigError
    cfg = make_cfg(callers=100, ramp_per_sec=2.0, ramp_batch=10).validate()
    off = cfg.start_offsets()
    assert off[:10] == [0.0] * 10 and off[10:20] == [5.0] * 10 and off[90:] == [45.0] * 10
    assert make_cfg(callers=3, ramp_per_sec=2.0).start_offsets() == [0.0, 0.5, 1.0]      # one at a time, as before
    with pytest.raises(ConfigError, match="ramp_batch"):
        make_cfg(ramp_batch=0).validate()
    with pytest.raises(ConfigError, match="hang_up_on_time"):
        make_cfg(hang_up_on_time=True).validate()
