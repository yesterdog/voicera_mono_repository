"""End-to-end: Session <-> fake Voicera websocket -> verifier. Real-time paced, so
thresholds are generous; the point is each verdict branch is reachable."""
import asyncio
import json

import pytest

from apps.simulator.tests.helpers import SR, run
from apps.simulator.tests.fake_bot import FakeBot
from apps.simulator import audio
from apps.simulator.session import Session
from apps.simulator.verifier import verify_backchannel, verify_barge_in


async def fire_when_bot_talking(s, pcm, after_ms=500):
    await s.wait_for(lambda: s.bot_speech_ms() >= after_ms, timeout=5)
    return await s.send_audio(pcm, label="barge_in")


def test_handshake_sends_start_and_receives_test_start(tmp_path):
    async def go():
        async with FakeBot(speak_ms=200) as bot:
            async with Session(bot.url, "call-1", "stream-1", record_dir=tmp_path) as s:
                await s.wait_for(lambda: s.test_start_received, timeout=3)
            assert bot.got_start == {"callSid": "call-1", "streamSid": "stream-1"}
    run(go())


def test_full_interruption_is_verified(tmp_path):
    async def go():
        async with FakeBot(speak_ms=3000) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s, audio.tone(300, SR, amp=9000))
                s.events.add(fire, "testbot", "barge_in_fired")
                await s.wait_for(lambda: s.transcripts, timeout=3)
                await asyncio.sleep(0.2)
                r = verify_barge_in(fire, s.playout, s.events, next_reply_ok=True,
                                    stop_window_ms=2000, observed_until_ms=s.now_ms())
                return r, s
    r, s = run(go())
    assert r.status == "pass", r.to_dict()
    assert 0 <= r.stop_latency_ms < 800
    assert s.transcripts[0][1] == "assistant" and "लिंक" in s.transcripts[0][2]
    assert (tmp_path / "bot.wav").exists() and (tmp_path / "events.jsonl").exists()


def test_non_interruptible_bot_fails(tmp_path):
    async def go():
        async with FakeBot(speak_ms=4000, interruptible=False) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s, audio.tone(300, SR, amp=9000))
                await asyncio.sleep(1.4)
                return verify_barge_in(fire, s.playout, s.events, next_reply_ok=True,
                                       stop_window_ms=1000, observed_until_ms=s.now_ms())
    r = run(go())
    assert r.status == "fail" and r.failure_reason == "did_not_stop"


def test_audio_stops_without_signal_is_flagged(tmp_path):
    async def go():
        async with FakeBot(speak_ms=4000, send_clear=False, send_events=False) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s, audio.tone(300, SR, amp=9000))
                await s.wait_for(lambda: s.transcripts, timeout=3)
                return verify_barge_in(fire, s.playout, s.events, next_reply_ok=True,
                                       stop_window_ms=2000, observed_until_ms=s.now_ms())
    r = run(go())
    assert r.status == "fail" and r.failure_reason == "no_bot_signal"


def test_firing_after_bot_finished_is_invalid(tmp_path):
    async def go():
        async with FakeBot(speak_ms=400) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await s.wait_for(lambda: s.events.first("bot_stopped_speaking"), timeout=3)
                await asyncio.sleep(0.4)
                fire = await s.send_audio(audio.tone(200, SR, amp=9000), label="late")
                return verify_barge_in(fire, s.playout, s.events, next_reply_ok=True)
    r = run(go())
    assert r.status == "invalid" and r.failure_reason == "not_speaking"


def test_backchannel_does_not_interrupt_bot_with_min_duration(tmp_path):
    async def go():
        async with FakeBot(speak_ms=2500, min_interrupt_ms=400) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s, audio.tone(120, SR, amp=9000))
                await asyncio.sleep(1.0)
                return verify_backchannel(fire, s.playout, s.events)
    assert run(go()).status == "pass"


def test_backchannel_that_wrongly_interrupts_fails(tmp_path):
    async def go():
        async with FakeBot(speak_ms=2500, min_interrupt_ms=0) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s, audio.tone(120, SR, amp=9000))
                await asyncio.sleep(0.6)
                return verify_backchannel(fire, s.playout, s.events)
    r = run(go())
    assert r.status == "fail" and r.failure_reason == "wrongly_interrupted"


def test_send_audio_is_paced_in_real_time(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                t0 = s.now_ms()
                await s.send_audio(audio.tone(400, SR, amp=9000), label="x")
                return s.now_ms() - t0, bot.received_ms
    elapsed, received = run(go())
    assert 330 <= elapsed <= 900 and received == pytest.approx(400, abs=20)


def test_wait_for_times_out_loudly(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await s.wait_for(lambda: False, timeout=0.3)
    with pytest.raises(TimeoutError):
        run(go())


def test_connection_failure_is_a_clear_error(tmp_path):
    async def go():
        async with Session("ws://127.0.0.1:1/x", "c", "s", record_dir=tmp_path, connect_timeout=1):
            pass
    with pytest.raises(ConnectionError):
        run(go())


def test_events_log_testbot_audio_boundaries(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await s.send_audio(audio.tone(100, SR, amp=9000), label="hello")
                return s.events
    ev = run(go())
    st, en = ev.first("testbot_audio_start"), ev.first("testbot_audio_end")
    assert st.data["label"] == "hello" and en.t_ms - st.t_ms >= 80


def test_session_writes_replayable_artifacts_on_close(tmp_path):
    async def go():
        async with FakeBot(speak_ms=300) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await asyncio.sleep(0.5)
    run(go())
    summ = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summ["duration_ms"] > 400
    assert (tmp_path / "frames.jsonl").read_text().strip()
