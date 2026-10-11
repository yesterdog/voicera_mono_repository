"""End-to-end: Session <-> fake Voicera simulator websocket -> verifier.
Real-time paced, so thresholds are generous; the point is each verdict branch
is reachable over both wire formats the runtime can use."""
import asyncio
import json

import pytest

from apps.simulator import audio
from apps.simulator.session import HandshakeError, Session
from apps.simulator.tests.fake_bot import FakeBot
from apps.simulator.tests.helpers import run
from apps.simulator.verifier import verify_backchannel, verify_barge_in

WIRES = ["mulaw", "l16"]


async def fire_when_bot_talking(s, ms=300, after_ms=500, amp=9000):
    await s.wait_for(lambda: s.bot_speech_ms() >= after_ms, timeout=5)
    return await s.send_audio(audio.tone(ms, s.sr, amp=amp), label="barge_in")


# ---------------- handshake ----------------
@pytest.mark.parametrize("wire,rate", [("mulaw", 8000), ("l16", 16000)])
def test_session_adopts_the_announced_wire_format(tmp_path, wire, rate):
    async def go():
        async with FakeBot(speak_ms=200, wire=wire) as bot:
            async with Session(bot.url, "call-1", "stream-1", record_dir=tmp_path) as s:
                return s.codec, s.sr, s.provider, bot.got_start
    codec_, sr, provider, start = run(go())
    assert (codec_, sr, provider) == (wire, rate, "vobiz")
    assert start == {"callSid": "call-1", "streamSid": "stream-1"}


def test_mismatch_with_expectation_fails_loudly(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100, wire="mulaw") as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path, expect_codec="l16"):
                pass
    with pytest.raises(HandshakeError, match="codec"):
        run(go())


def test_missing_handshake_is_an_error_not_a_hang(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100, handshake=False) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path, handshake_timeout=0.5):
                pass
    with pytest.raises(HandshakeError, match="simulator_start"):
        run(go())


def test_token_is_sent_as_a_header_not_in_the_url(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path, token="s3cret"):
                pass
            return bot.headers, bot.url
    headers, url = run(go())
    assert headers.get("x-simulator-token") == "s3cret" and "s3cret" not in url


# ---------------- verdicts ----------------
@pytest.mark.parametrize("wire", WIRES)
def test_full_interruption_is_verified(tmp_path, wire):
    async def go():
        async with FakeBot(speak_ms=3000, wire=wire) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s)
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
                fire = await fire_when_bot_talking(s)
                await asyncio.sleep(1.4)
                return verify_barge_in(fire, s.playout, s.events, next_reply_ok=True,
                                       stop_window_ms=1000, observed_until_ms=s.now_ms())
    r = run(go())
    assert r.status == "fail" and r.failure_reason == "did_not_stop"


def test_audio_stops_without_signal_is_flagged(tmp_path):
    async def go():
        async with FakeBot(speak_ms=4000, send_clear=False, send_events=False) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s)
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
                fire = await s.send_audio(audio.tone(200, s.sr, amp=9000), label="late")
                return verify_barge_in(fire, s.playout, s.events, next_reply_ok=True)
    r = run(go())
    assert r.status == "invalid" and r.failure_reason == "not_speaking"


def test_backchannel_does_not_interrupt_bot_with_min_duration(tmp_path):
    async def go():
        async with FakeBot(speak_ms=2500, min_interrupt_ms=400) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s, ms=120)
                await asyncio.sleep(1.0)
                return verify_backchannel(fire, s.playout, s.events)
    assert run(go()).status == "pass"


def test_backchannel_that_wrongly_interrupts_fails(tmp_path):
    async def go():
        async with FakeBot(speak_ms=2500, min_interrupt_ms=0) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                fire = await fire_when_bot_talking(s, ms=120)
                await asyncio.sleep(0.6)
                return verify_backchannel(fire, s.playout, s.events)
    r = run(go())
    assert r.status == "fail" and r.failure_reason == "wrongly_interrupted"


# ---------------- plumbing ----------------
@pytest.mark.parametrize("wire", WIRES)
def test_send_audio_is_paced_and_arrives_intact(tmp_path, wire):
    async def go():
        async with FakeBot(speak_ms=100, wire=wire) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                t0 = s.now_ms()
                await s.send_audio(audio.tone(400, s.sr, amp=9000), label="x")
                return s.now_ms() - t0, bot.received_ms
    elapsed, received = run(go())
    assert 330 <= elapsed <= 900 and received == pytest.approx(400, abs=20)   # loud audio only


def test_send_audio_rejects_odd_length_pcm(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await s.send_audio(b"\x00\x01\x02")
    with pytest.raises(ValueError):
        run(go())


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
                await s.send_audio(audio.tone(100, s.sr, amp=9000), label="hello")
                return s.events
    ev = run(go())
    st, en = ev.first("testbot_audio_start"), ev.first("testbot_audio_end")
    assert st.data["label"] == "hello" and en.t_ms - st.t_ms >= 80


def test_session_writes_replayable_artifacts_on_close(tmp_path):
    async def go():
        async with FakeBot(speak_ms=300) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await asyncio.sleep(0.5)
                return s.sr
    sr = run(go())
    summ = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summ["duration_ms"] > 400 and summ["sample_rate"] == sr
    assert summ["meta"]["codec"] == "mulaw"
    assert (tmp_path / "frames.jsonl").read_text().strip()


def test_simulator_url_helper():
    from apps.simulator.session import simulator_url
    assert simulator_url("http://localhost:7860/", "org1", "ag1") == \
        "ws://localhost:7860/simulator/agent/org1/ag1"
    assert simulator_url("https://voice.example.com", "o", "a") == \
        "wss://voice.example.com/simulator/agent/o/a"
    assert simulator_url("ws://h:1", "o", "a") == "ws://h:1/simulator/agent/o/a"
    with pytest.raises(ValueError):
        simulator_url("ftp://h", "o", "a")


# ---------------- real speech has pauses; real servers can hang up ----------------
def test_bot_speech_ms_spans_natural_pauses(tmp_path):
    """Timing a barge-in off the bot's own speaking events, not off 'continuous audio':
    a bot pausing 400 ms between phrases is still mid-utterance."""
    async def go():
        async with FakeBot(speak_ms=3500, pause_ms=400, phrase_ms=700) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await s.wait_for(lambda: s.bot_speech_ms() >= 2200, timeout=6)
                return s.bot_speech_ms(), len(s.playout.speech_intervals())
    ms, runs = run(go())
    assert ms >= 2200 and runs >= 2          # several audio runs, one utterance


def test_server_hangup_fails_fast_instead_of_timing_out(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100, close_after_handshake=(1011, "Pipeline error")) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                t0 = s.now_ms()
                try:
                    await s.wait_for(lambda: False, timeout=10)
                finally:
                    waited = s.now_ms() - t0
                return waited
    with pytest.raises(ConnectionError, match="1011"):
        run(go())


def test_wait_for_still_returns_if_the_condition_was_already_true(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100, close_after_handshake=(1000, "bye")) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await asyncio.sleep(0.2)
                return await s.wait_for(lambda: "done", timeout=1)
    assert run(go()) == "done"


# ---------------- a phone line streams audio continuously, silence included ----------------
@pytest.mark.parametrize("wire", WIRES)
def test_keepalive_streams_silence_when_the_caller_is_quiet(tmp_path, wire):
    """The agent's VAD needs trailing silence to decide the caller finished talking."""
    async def go():
        async with FakeBot(speak_ms=100, wire=wire, interruptible=False) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await asyncio.sleep(0.8)
                return bot.received_total_ms, bot.received_ms
    total, loud = run(go())
    assert 600 <= total <= 1000 and loud == 0


def test_stream_is_continuous_across_an_utterance(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100, interruptible=False) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                t0 = s.now_ms()
                await asyncio.sleep(0.3)
                await s.send_audio(audio.tone(400, s.sr, amp=9000), label="x")
                await asyncio.sleep(0.3)
                return s.now_ms() - t0, bot.received_total_ms, bot.received_ms
    elapsed, total, loud = run(go())
    assert loud == pytest.approx(400, abs=20)
    # no gap and no double-send: the bot received about as much audio as wall-clock elapsed
    assert abs(total - elapsed) < 120


def test_keepalive_can_be_disabled(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100, interruptible=False) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path, keepalive=False) as s:
                await asyncio.sleep(0.5)
                return bot.received_total_ms
    assert run(go()) == 0


def test_keepalive_silence_is_not_recorded_as_testbot_audio(tmp_path):
    async def go():
        async with FakeBot(speak_ms=100, interruptible=False) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await asyncio.sleep(0.5)
    run(go())
    frames = [json.loads(l) for l in (tmp_path / "frames.jsonl").read_text().splitlines()]
    assert not [f for f in frames if f["dir"] == "testbot"]


def test_bot_event_payload_fields_are_kept_in_the_event_log(tmp_path):
    """The observer's user_transcript carries what the agent heard in `text`."""
    async def go():
        async with FakeBot(speak_ms=100, extra_events=[
                {"name": "user_transcript", "text": "रुकिए, मुझे कुछ पूछना है।"}]) as bot:
            async with Session(bot.url, "c", "s", record_dir=tmp_path) as s:
                await s.wait_for(lambda: s.events.first("user_transcript"), timeout=3)
                return s.events.first("user_transcript")
    ev = run(go())
    assert ev.data["text"] == "रुकिए, मुझे कुछ पूछना है।"
    assert ev.data["server_t_ms"] == 1.0 and "event" not in ev.data and "name" not in ev.data
