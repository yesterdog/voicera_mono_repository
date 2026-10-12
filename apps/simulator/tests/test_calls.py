"""A call driven by a plan: smooth by default, tests when ticked, a person can step in at any time."""
import asyncio
from pathlib import Path

import pytest

from apps.simulator import audio
from apps.simulator import plan as P
from apps.simulator.calls import overall
from apps.simulator.runner import RunRequest, execute_run
from apps.simulator.tests.fake_bot import FakeBot
from apps.simulator.tests.helpers import run
from apps.simulator.tests.test_live_audio import AudioChannel


class LengthSynth:
    """A short sound for a short line, a longer one for a sentence (as real speech would be)."""

    def __init__(self, delay_s=0.0):
        self.calls = []
        self.delay_s = delay_s     # how long a real voice takes to produce the line

    async def __call__(self, text, language, sample_rate):
        self.calls.append((text, language))
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        return audio.tone(min(1200, 100 + 40 * len(text)), sample_rate, amp=9000)


def plan(language="hi", **behaviours):
    return P.parse_plan({"call": {"language": language}, "behaviours": behaviours})


def request(bot, out, the_plan, **kw):
    base = dict(url=bot.url, out_dir=Path(out), plan=the_plan, call_sid="run-1", greeting_timeout_s=5,
                reaction_timeout_s=3, reply_wait_s=2.5, stop_window_ms=3000, idle_timeout_s=30,
                max_duration_s=60, command_poll_s=0.05, playout_wait_s=5)
    base.update(kw)
    return RunRequest(**base)


def call(bot_kwargs, out, the_plan, plan_fn=None, channel=True, synth=None, **kw):
    synth = synth or LengthSynth()

    async def main():
        ch = AudioChannel() if channel else None
        async with FakeBot(**bot_kwargs) as bot:
            task = asyncio.create_task(plan_fn(ch, bot)) if plan_fn else None
            result = await execute_run(request(bot, out, the_plan, **kw), synth, channel=ch)
            if task:
                await task
            return result, bot, ch, synth
    return run(main())


def by_test(doc):
    return {r["test"]: r for r in doc["results"]}


# ---- the smooth call ------------------------------------------------------------------------

def test_a_plan_with_nothing_ticked_is_a_smooth_call_that_runs_to_its_length(tmp_path):
    result, bot, ch, synth = call(dict(speak_ms=300), tmp_path, plan(), max_duration_s=1.5)
    doc = result.doc
    assert doc["status"] == "completed" and doc["ended_reason"] == "max_duration"
    assert doc["results"] == [] and doc["verdict"] is None and doc["injections"] == []
    assert synth.calls == [] and bot.received_ms == 0                    # the caller only listened
    assert doc["metrics"]["duration_ms"] >= 1400


def test_a_person_can_end_a_smooth_call(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.5)
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=300), tmp_path, plan(), plan_fn)
    assert result.doc["ended_reason"] == "finished" and result.doc["results"] == []


def test_a_smooth_call_is_not_ended_for_being_quiet(tmp_path):
    """Idleness only means something once a person has taken part."""
    result, *_ = call(dict(speak_ms=300), tmp_path, plan(), idle_timeout_s=0.4, max_duration_s=1.5)
    assert result.doc["ended_reason"] == "max_duration"


def test_once_a_person_has_taken_part_a_quiet_call_is_ended(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.4)
        ch.send({"type": "say", "text": "जी"})
    result, *_ = call(dict(speak_ms=300), tmp_path, plan(), plan_fn, idle_timeout_s=0.8, max_duration_s=5)
    assert result.doc["ended_reason"] == "idle"


# ---- tests that run by themselves -----------------------------------------------------------

def test_a_barge_in_test_runs_by_itself_and_ends_the_call_when_it_is_done(tmp_path):
    result, bot, ch, synth = call(dict(speak_ms=6000), tmp_path,
                                  plan(barge_in={"on": True, "after_ms": 500}))
    doc = result.doc
    assert doc["ended_reason"] == "tests_complete"
    barge = by_test(doc)["barge_in"]
    assert barge["status"] == "pass" and barge["source"] == "auto" and barge["verified"] is True
    assert barge["stop_latency_ms"] > 0 and barge["checks"] and barge["manual_overlap"] is False
    assert [i["kind"] for i in doc["injections"]] == ["barge_in"] and doc["injections"][0]["source"] == "auto"
    assert doc["verdict"]["status"] == "pass"
    assert ch.of("ended")[0]["reason"] == "tests_complete"


def test_a_test_runs_without_a_command_channel_too(tmp_path):
    result, *_ = call(dict(speak_ms=6000), tmp_path, plan(barge_in={"on": True, "after_ms": 500}),
                      channel=False)
    assert result.doc["ended_reason"] == "tests_complete" and by_test(result.doc)["barge_in"]["status"] == "pass"


def test_the_interruption_uses_the_plans_own_words(tmp_path):
    result, bot, ch, synth = call(dict(speak_ms=6000), tmp_path,
                                  plan(barge_in={"on": True, "after_ms": 500, "text": "रुकिए, फ़ीस कितनी है?"}))
    assert synth.calls == [("रुकिए, फ़ीस कितनी है?", "hi")]
    assert result.doc["injections"][0]["text"] == "रुकिए, फ़ीस कितनी है?"


def test_the_default_interruption_is_in_the_calls_language(tmp_path):
    result, bot, ch, synth = call(dict(speak_ms=6000), tmp_path, plan("en", barge_in={"on": True, "after_ms": 500}))
    assert synth.calls == [("Wait, I need to ask something.", "en")]


def test_a_backchannel_test_passes_when_the_agent_keeps_talking(tmp_path):
    result, *_ = call(dict(speak_ms=9000, min_interrupt_ms=600), tmp_path,
                      plan(backchannel={"on": True}), trigger_after_ms=400)
    doc = result.doc
    assert by_test(doc)["backchannel"]["status"] == "pass" and doc["ended_reason"] == "tests_complete"
    assert doc["injections"][0]["kind"] == "backchannel"


def test_several_tests_run_in_turn_in_one_call(tmp_path):
    result, *_ = call(dict(speak_ms=12000, min_interrupt_ms=600), tmp_path,
                      plan(backchannel={"on": True}, barge_in={"on": True, "after_ms": 500}),
                      trigger_after_ms=400)
    doc = result.doc
    assert [r["test"] for r in doc["results"]] == ["backchannel", "barge_in"]
    assert [r["status"] for r in doc["results"]] == ["pass", "pass"]
    assert doc["metrics"]["stop_latency_ms"] > 0       # the headline numbers come from the interruption
    assert [i["kind"] for i in doc["injections"]] == ["backchannel", "barge_in"]
    assert doc["verdict"]["status"] == "pass"


def test_a_short_greeting_is_primed_so_there_is_something_to_interrupt(tmp_path):
    result, bot, ch, synth = call(dict(speak_ms=900, answer_ms=4000), tmp_path,
                                  plan(barge_in={"on": True, "after_ms": 1500}),
                                  followup_grace_s=0.4, prime_timeout_s=5)
    doc = result.doc
    assert by_test(doc)["barge_in"]["status"] == "pass"
    assert [i["kind"] for i in doc["injections"]] == ["priming", "barge_in"]
    assert doc["caller"]["primed"] is True


def test_an_agent_that_never_speaks_fails_a_call_that_needs_it_to(tmp_path):
    result, *_ = call(dict(speak_ms=0, send_events=False), tmp_path,
                      plan(barge_in={"on": True, "after_ms": 500}), greeting_timeout_s=0.8)
    assert result.doc["status"] == "failed" and "did not start speaking" in result.doc["error"]


def test_an_agent_that_hangs_up_before_a_test_could_run_fails_the_call(tmp_path):
    result, *_ = call(dict(speak_ms=100, close_after_handshake=(1011, "Pipeline error")), tmp_path,
                      plan(barge_in={"on": True, "after_ms": 500}))
    assert result.doc["status"] == "failed" and "1011" in result.doc["error"]


def test_an_agent_that_hangs_up_on_a_smooth_call_just_ends_it(tmp_path):
    result, *_ = call(dict(speak_ms=100, close_after_handshake=(1000, "bye")), tmp_path, plan())
    assert result.doc["status"] == "completed" and result.doc["ended_reason"] == "hung_up"


# ---- a person steps in ----------------------------------------------------------------------

def test_a_person_stepping_in_pauses_the_tests_that_have_not_run(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send({"type": "say", "text": "जी"})
        await asyncio.sleep(1.0)
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=8000, interruptible=False), tmp_path,
                      plan(barge_in={"on": True, "after_ms": 3000}), plan_fn)
    doc = result.doc
    assert doc["ended_reason"] == "finished"
    barge = by_test(doc)["barge_in"]
    assert barge["status"] == "skipped" and barge["failure_reason"] == "manually_steered"
    assert [(i["kind"], i["source"]) for i in doc["injections"]] == [("say", "human")]


def test_the_call_goes_on_after_the_tests_were_paused(tmp_path):
    """Skipped tests must not end the call: the person is still there."""
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send({"type": "say", "text": "जी"})
        await asyncio.sleep(1.2)
        assert not bot.closed
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=8000, interruptible=False), tmp_path,
                      plan(barge_in={"on": True, "after_ms": 3000}), plan_fn)
    assert result.doc["ended_reason"] == "finished"


def test_a_person_barging_in_is_verified_like_an_automatic_barge_in(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.8)
        ch.send({"type": "interrupt"}, {"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=6000), tmp_path, plan(), plan_fn)
    doc = result.doc
    manual = by_test(doc)["manual_barge_in"]
    assert manual["status"] == "pass" and manual["source"] == "human" and manual["stop_latency_ms"] > 0
    assert synth.calls == [("रुकिए, मुझे कुछ पूछना है।", "hi")]
    assert [(i["kind"], i["source"]) for i in doc["injections"]] == [("interrupt", "human")]
    assert doc["verdict"]["status"] == "pass"


def test_a_person_can_barge_in_with_their_own_words(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.8)
        ch.send({"type": "interrupt", "text": "फ़ीस कितनी है? what is the fee"}, {"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=6000), tmp_path, plan(), plan_fn)
    assert result.doc["injections"][0]["text"] == "फ़ीस कितनी है? what is the fee"
    assert result.doc["injections"][0]["languages"] == ["hi", "en"]
    assert by_test(result.doc)["manual_barge_in"]["status"] == "pass"


def test_speaking_over_a_running_test_marks_it_as_interfered_with(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(1.2)                       # the automatic barge-in has fired and is being observed
        ch.send({"type": "say", "text": "जी"})
    result, *_ = call(dict(speak_ms=6000), tmp_path, plan(barge_in={"on": True, "after_ms": 500}), plan_fn)
    assert by_test(result.doc)["barge_in"]["manual_overlap"] is True


# ---- results ---------------------------------------------------------------------------------

@pytest.mark.parametrize("statuses,expected", [
    ([], None),
    (["pass"], "pass"),
    (["pass", "fail", "warn"], "fail"),
    (["pass", "warn"], "warn"),
    (["skipped", "pass"], "skipped"),
    (["unverified", "pass"], "unverified"),
    (["invalid", "warn"], "invalid"),
    (["skipped"], "skipped"),
])
def test_the_overall_result_is_the_worst_one(statuses, expected):
    results = [{"test": f"t{i}", "status": s, "failure_reason": s if s != "pass" else None, "checks": [],
                "verified": s == "pass", "stop_latency_ms": None, "signal_latency_ms": None}
               for i, s in enumerate(statuses)]
    worst = overall(results)
    assert (worst["status"] if worst else None) == expected


def test_the_overall_result_carries_the_worst_tests_checks():
    results = [
        {"test": "a", "status": "pass", "failure_reason": None, "checks": [{"name": "ok"}], "verified": True,
         "stop_latency_ms": 1.0, "signal_latency_ms": 1.0},
        {"test": "b", "status": "fail", "failure_reason": "did_not_stop", "checks": [{"name": "bad"}],
         "verified": False, "stop_latency_ms": None, "signal_latency_ms": None},
    ]
    worst = overall(results)
    assert worst["failure_reason"] == "did_not_stop" and worst["checks"] == [{"name": "bad"}]
    assert set(worst) == {"status", "verified", "failure_reason", "stop_latency_ms", "signal_latency_ms", "checks"}


# ---- the caller must reach the agent while it is audible ------------------------------------

def test_a_slow_voice_and_a_pausing_agent_do_not_make_the_caller_miss_the_agent(tmp_path):
    """Real agents pause between sentences for longer than the caller can ignore, and a real voice takes
    time to produce a line. The caller prepares its line while it waits and fires only while the agent can
    be heard, so the test measures the agent and not the timing of the caller."""
    result, *_ = call(dict(speak_ms=12000, phrase_ms=1500, pause_ms=1000), tmp_path,
                      plan(barge_in={"on": True, "after_ms": 1000}), synth=LengthSynth(delay_s=0.8))
    barge = by_test(result.doc)["barge_in"]
    assert barge["status"] == "pass", barge
    assert barge["checks"][0]["passed"] is True
