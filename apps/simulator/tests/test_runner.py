"""The run executor: one simulated call from connect to a JSON-ready result."""
import asyncio
import json
from pathlib import Path

import pytest

from apps.simulator import audio
from apps.simulator.caller_speech import SpeechSynthesisError
from apps.simulator.runner import RunRequest, execute_run
from apps.simulator.tests.fake_bot import FakeBot
from apps.simulator.tests.helpers import run


async def tone_synth(text, language, sample_rate):
    """Stands in for Sarvam: a 300 ms tone whatever the text."""
    return audio.tone(300, sample_rate, amp=9000)


def req(bot, out, preset="barge_in", **kw):
    base = dict(url=bot.url, preset_id=preset, language="hi", out_dir=Path(out),
                trigger_after_ms=400, greeting_timeout_s=5, reaction_timeout_s=3,
                reply_wait_s=2.5, stop_window_ms=3000, call_sid="run-1")
    base.update(kw)
    return RunRequest(**base)


def go(bot_kwargs, out, preset="barge_in", synth=tone_synth, **kw):
    async def main():
        async with FakeBot(**bot_kwargs) as bot:
            result = await execute_run(req(bot, out, preset, **kw), synth)
            return result, bot
    return run(main())


def test_barge_in_run_produces_a_verified_json_result(tmp_path):
    result, bot = go(dict(speak_ms=4000), tmp_path)
    doc = result.doc
    assert doc["status"] == "completed" and doc["error"] is None
    assert doc["verdict"]["status"] == "pass", doc["verdict"]
    assert doc["provider"] == "vobiz" and doc["codec"] == "mulaw" and doc["sample_rate"] == 8000
    m = doc["metrics"]
    assert 0 < m["stop_latency_ms"] < 1500 and m["signal_latency_ms"] is not None
    assert m["reply_started"] is True and m["reply_latency_ms"] > 0
    assert m["caller_utterance_ms"] == pytest.approx(300, abs=20)
    assert m["duration_ms"] > 1000
    json.dumps(doc, ensure_ascii=False)                       # storable as is
    assert bot.got_start["callSid"] == "run-1"


def test_result_carries_what_the_ui_draws(tmp_path):
    result, _ = go(dict(speak_ms=4000), tmp_path, bins=120)
    doc = result.doc
    w = doc["waveform"]
    assert w["bins"] == 120 and len(w["bot"]) == 120 and len(w["testbot"]) == 120
    assert w["bin_ms"] == pytest.approx(doc["metrics"]["duration_ms"] / 120, rel=0.01)
    assert max(w["bot"]) > 0.1 and max(w["testbot"]) > 0.1
    names = {e["name"] for e in doc["events"]}
    assert {"bot_started_speaking", "barge_in_fired", "interruption", "clear_received"} <= names
    assert all({"t_ms", "source", "name"} <= set(e) for e in doc["events"])
    assert doc["transcripts"] and doc["transcripts"][0]["role"] == "assistant"
    assert doc["caller"]["language"] == "hi" and doc["caller"]["text"]
    assert doc["caller"]["fire_ms"] < doc["caller"]["end_ms"]


def test_artifacts_are_written_and_listed(tmp_path):
    result, _ = go(dict(speak_ms=4000), tmp_path)
    assert {"bot.wav", "testbot.wav", "mixed.wav", "events.jsonl"} <= set(result.files)
    for path in result.files.values():
        assert Path(path).exists() and Path(path).stat().st_size > 0


def test_a_bot_that_ignores_the_caller_is_a_failed_verdict_not_a_failed_run(tmp_path):
    result, _ = go(dict(speak_ms=6000, interruptible=False), tmp_path, stop_window_ms=1500)
    assert result.doc["status"] == "completed"
    assert result.doc["verdict"]["status"] == "fail"
    assert result.doc["verdict"]["failure_reason"] == "did_not_stop"
    assert result.doc["metrics"]["stop_latency_ms"] is None


def test_reply_content_is_honestly_unjudged(tmp_path):
    result, _ = go(dict(speak_ms=4000), tmp_path)
    content = [c for c in result.doc["verdict"]["checks"] if c["name"] == "content_addressed"][0]
    assert content["passed"] is None and "judge" in content["detail"].lower()


def test_backchannel_the_agent_ignores_passes(tmp_path):
    result, _ = go(dict(speak_ms=4000, min_interrupt_ms=600), tmp_path, preset="backchannel")
    assert result.doc["verdict"]["status"] == "pass"
    assert result.doc["metrics"]["stop_latency_ms"] is None


def test_backchannel_that_interrupts_the_agent_fails(tmp_path):
    result, _ = go(dict(speak_ms=4000, min_interrupt_ms=0), tmp_path, preset="backchannel")
    assert result.doc["verdict"]["status"] == "fail"
    assert result.doc["verdict"]["failure_reason"] == "wrongly_interrupted"


def test_agent_that_never_speaks_fails_the_run_with_a_reason(tmp_path):
    result, _ = go(dict(speak_ms=0, send_events=False), tmp_path, greeting_timeout_s=0.8)
    assert result.doc["status"] == "failed"
    assert "did not start speaking" in result.doc["error"]
    assert result.doc["verdict"] is None


def test_agent_that_hangs_up_fails_fast_with_the_close_code(tmp_path):
    result, _ = go(dict(speak_ms=100, close_after_handshake=(1011, "Pipeline error")), tmp_path,
                   greeting_timeout_s=30)
    assert result.doc["status"] == "failed"
    assert "1011" in result.doc["error"] and "provider" in result.doc["error"].lower()


def test_unreachable_agent(tmp_path):
    async def main():
        class Dead:
            url = "ws://127.0.0.1:1/x"
        return await execute_run(req(Dead, tmp_path), tone_synth)
    result = run(main())
    assert result.doc["status"] == "failed" and "connect" in result.doc["error"].lower()


def test_caller_speech_failure_is_reported_not_raised(tmp_path):
    async def broken(text, language, sample_rate):
        raise SpeechSynthesisError("Sarvam text-to-speech returned HTTP 401")
    result, _ = go(dict(speak_ms=4000), tmp_path, synth=broken)
    assert result.doc["status"] == "failed" and "HTTP 401" in result.doc["error"]


def test_token_is_sent_as_a_header(tmp_path):
    _, bot = go(dict(speak_ms=4000), tmp_path, token="s3cret")
    assert bot.headers.get("x-simulator-token") == "s3cret"


def test_unknown_preset_or_language_raises_before_connecting(tmp_path):
    from apps.simulator.presets import UnknownLanguage, UnknownPreset

    async def main(**kw):
        class Never:
            url = "ws://127.0.0.1:1/x"
        return await execute_run(req(Never, tmp_path, **kw), tone_synth)
    with pytest.raises(UnknownPreset):
        run(main(preset="nope"))
    with pytest.raises(UnknownLanguage):
        run(main(language="xx"))


def test_uses_the_preset_line_for_the_language(tmp_path):
    seen = {}

    async def spy(text, language, sample_rate):
        seen.update(text=text, language=language, rate=sample_rate)
        return audio.tone(300, sample_rate, amp=9000)
    go(dict(speak_ms=4000), tmp_path, synth=spy, language="mr")
    assert seen["language"] == "mr" and "थांबा" in seen["text"] and seen["rate"] == 8000


def test_run_waits_for_the_reply_to_finish_so_its_text_is_captured(tmp_path):
    """A turn's transcript only exists once the turn ends; ending the run at the reply's
    first sound would leave the page unable to show what the agent answered."""
    result, _ = go(dict(speak_ms=4000, reply_ms=900, transcript_after_audio=True), tmp_path,
                   reply_wait_s=4)
    texts = [t["content"] for t in result.doc["transcripts"]]
    assert any("लिंक" in t for t in texts), texts
    stops = [e for e in result.doc["events"] if e["name"] == "bot_stopped_speaking"]
    assert max(e["t_ms"] for e in stops) < result.doc["metrics"]["duration_ms"]   # ended after the reply


def test_a_reply_that_never_ends_does_not_hang_the_run(tmp_path):
    result, _ = go(dict(speak_ms=4000, reply_ms=20000, transcript_after_audio=True), tmp_path,
                   reply_wait_s=1.5)
    assert result.doc["status"] == "completed"
    assert result.doc["metrics"]["duration_ms"] < 12000


# ---- a greeting too short to interrupt -------------------------------------

def test_a_greeting_shorter_than_the_trigger_is_primed_with_a_question_then_interrupted(tmp_path):
    result, bot = go(dict(speak_ms=900, answer_ms=4000), tmp_path, trigger_after_ms=1500,
                     followup_grace_s=0.4, prime_timeout_s=5)
    doc = result.doc
    assert doc["status"] == "completed", doc["error"]
    assert doc["caller"]["primed"] is True
    assert doc["verdict"]["status"] == "pass", doc["verdict"]
    assert bot.received_ms == pytest.approx(600, abs=60)           # priming line + the interruption
    assert doc["metrics"]["agent_speech_before_ms"] >= 1500


def test_a_long_enough_greeting_is_not_primed(tmp_path):
    result, bot = go(dict(speak_ms=4000), tmp_path)
    assert result.doc["caller"]["primed"] is False
    assert bot.received_ms == pytest.approx(300, abs=40)           # only the interruption


def test_a_short_greeting_and_a_silent_agent_say_what_happened(tmp_path):
    result, _ = go(dict(speak_ms=900), tmp_path, trigger_after_ms=1500, followup_grace_s=0.3,
                   prime_timeout_s=1.0)
    doc = result.doc
    assert doc["status"] == "failed" and doc["verdict"] is None
    assert "did not start speaking" not in doc["error"]
    assert "1500" in doc["error"] and "asked" in doc["error"]


def test_the_priming_line_exists_for_every_language():
    from apps.simulator.presets import LANGUAGES, priming_line
    for lang in LANGUAGES:
        assert len(priming_line(lang)) > 5


# ---- the call lasts until the reply has been heard, not just generated -------------------------

def _last_audible_ms(doc):
    """When the agent's audible audio last appears, from the waveform of the recording."""
    wf = doc["waveform"]
    last = max(i for i, v in enumerate(wf["bot"]) if v > 0)
    return (last + 1) * wf["bin_ms"]


def _reply_started_ms(doc):
    return max(e["t_ms"] for e in doc["events"] if e["name"] == "bot_started_speaking")


def test_a_reply_delivered_faster_than_real_time_is_recorded_to_its_end(tmp_path):
    """Real TTS finishes generating long before the caller has heard it; ending the call at that
    point cut the end of every long reply out of the recording and the live stream."""
    result, _ = go(dict(speak_ms=6000, reply_ms=4000, burst_reply=True), tmp_path, reply_wait_s=2.5)
    doc = result.doc
    assert doc["status"] == "completed" and doc["verdict"]["status"] == "pass", doc["verdict"]
    start = _reply_started_ms(doc)
    assert _last_audible_ms(doc) >= start + 3800                   # all four seconds are in the recording
    assert doc["metrics"]["duration_ms"] >= start + 3800           # and the call did not end before them


def test_waiting_for_the_reply_to_be_heard_is_bounded(tmp_path):
    result, _ = go(dict(speak_ms=6000, reply_ms=6000, burst_reply=True), tmp_path, reply_wait_s=2.5,
                   playout_wait_s=1.0)
    doc = result.doc
    assert doc["metrics"]["duration_ms"] < _reply_started_ms(doc) + 3500


def test_a_steered_call_also_records_the_reply_to_its_end(tmp_path):
    from apps.simulator.tests.test_steering import interrupt_then_finish, steer
    result, bot, ch, _ = steer(dict(speak_ms=6000, reply_ms=4000, burst_reply=True), tmp_path,
                               interrupt_then_finish)
    doc = result.doc
    assert doc["verdict"]["status"] == "pass"
    assert _last_audible_ms(doc) >= _reply_started_ms(doc) + 3800


def test_a_backchannel_does_not_wait_for_the_agent_to_finish(tmp_path):
    result, _ = go(dict(speak_ms=9000), tmp_path, preset="backchannel")
    assert result.doc["metrics"]["duration_ms"] < 6000


def test_ending_a_call_after_the_agent_finished_generating_still_records_what_it_said(tmp_path):
    """The page says the agent is listening as soon as it has been generated, while it is still being
    heard; ending the call then must not cut it off."""
    from apps.simulator.tests.test_steering import steer

    async def plan(ch, bot):
        await asyncio.sleep(1.0)
        ch.send({"type": "say", "text": "बताइए"})
        await asyncio.sleep(2.5)                 # the 4 s answer has been generated, and is mostly unheard
        ch.send({"type": "finish"})
    result, bot, ch, _ = steer(dict(speak_ms=300, answer_ms=4000, burst_reply=True), tmp_path, plan)
    doc = result.doc
    assert doc["ended_reason"] == "finished"
    assert _last_audible_ms(doc) >= _reply_started_ms(doc) + 3800


def test_ending_a_call_while_the_agent_is_still_generating_hangs_up_at_once(tmp_path):
    from apps.simulator.tests.test_steering import steer

    async def plan(ch, bot):
        await asyncio.sleep(0.4)
        ch.send({"type": "finish"})
    result, *_ = steer(dict(speak_ms=8000), tmp_path, plan)      # still talking in real time
    assert result.doc["metrics"]["duration_ms"] < 2500
