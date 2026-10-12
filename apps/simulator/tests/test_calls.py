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


def plan(language="hi", respond=False, **behaviours):
    """A plan whose caller stays silent unless a test says otherwise (``respond=True`` makes it reply)."""
    return P.parse_plan({"call": {"language": language, "respond": respond}, "behaviours": behaviours})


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
    assert barge["stop_latency_ms"] is not None and barge["checks"] and barge["manual_overlap"] is False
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
    assert doc["metrics"]["stop_latency_ms"] is not None       # the headline numbers come from the interruption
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

def test_stepping_in_does_not_stop_a_test_that_was_asked_for(tmp_path):
    """The person chose the test; saying something does not cancel it."""
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send({"type": "say", "text": "जी"})
        await asyncio.sleep(3.0)
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=8000, interruptible=False), tmp_path,
                      plan(barge_in={"on": True, "after_ms": 1500}), plan_fn)
    doc = result.doc
    assert by_test(doc)["barge_in"]["status"] != "skipped"
    assert sorted(i["source"] for i in doc["injections"]) == ["auto", "human"]


def test_a_test_the_call_ended_before_reaching_is_skipped(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=8000, interruptible=False), tmp_path,
                      plan(barge_in={"on": True, "after_ms": 6000}), plan_fn)
    barge = by_test(result.doc)["barge_in"]
    assert barge["status"] == "skipped" and barge["failure_reason"] == "call_ended"


def test_a_person_barging_in_is_verified_like_an_automatic_barge_in(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.8)
        ch.send({"type": "interrupt"}, {"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=6000), tmp_path, plan(), plan_fn)
    doc = result.doc
    manual = by_test(doc)["manual_barge_in"]
    assert manual["status"] == "pass" and manual["source"] == "human" and manual["stop_latency_ms"] is not None
    assert synth.calls == [("रुकिए, मुझे कुछ पूछना है।", "hi")]
    assert [(i["kind"], i["source"]) for i in doc["injections"]] == [("interrupt", "human")]
    assert doc["verdict"]["status"] == "pass"


def test_every_barge_in_a_person_makes_has_its_own_result(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.8)
        ch.send({"type": "interrupt"})
        await asyncio.sleep(2.6)             # the agent's long reply is under way
        ch.send({"type": "interrupt"})
        await asyncio.sleep(1.5)
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=6000, reply_ms=6000), tmp_path, plan(), plan_fn)
    manual = [r for r in result.doc["results"] if r["test"] == "manual_barge_in"]
    assert len(manual) == 2 and all(r["source"] == "human" for r in manual)
    assert [r["status"] for r in manual] == ["pass", "pass"]
    assert manual[0]["fire_ms"] < manual[1]["fire_ms"]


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


# ---- behaviours switched on while the call is running ----------------------------------------

def arm(**kw):
    return {"type": "barge_in", "on": True, **kw}


def test_a_barge_in_ticked_during_the_call_fires_when_the_agent_next_speaks_long_enough(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.4)
        ch.send(arm(after_ms=800))
        await asyncio.sleep(3.0)
        ch.send({"type": "barge_in", "on": False}, {"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=9000), tmp_path, plan(), plan_fn)
    doc = result.doc
    results = [r for r in doc["results"] if r["test"] == "barge_in"]
    assert len(results) == 1 and results[0]["status"] == "pass" and results[0]["source"] == "auto"
    assert doc["ended_reason"] == "finished"
    assert synth.calls[0][0] == "रुकिए, मुझे कुछ पूछना है।"
    armed = [e for e in ch.of("armed") if e["behaviour"] == "barge_in"]
    assert [(e["on"], e.get("after_ms")) for e in armed] == [(True, 800), (False, None)]


def test_a_ticked_barge_in_repeats_on_every_agent_turn_until_it_is_unticked(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.4)
        ch.send(arm(after_ms=500))
        await asyncio.sleep(6.5)             # interrupt the greeting, then the long reply, then again
        ch.send({"type": "barge_in", "on": False})
        await asyncio.sleep(0.3)
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=9000, reply_ms=9000), tmp_path, plan(), plan_fn)
    results = [r for r in result.doc["results"] if r["test"] == "barge_in"]
    assert len(results) >= 2
    assert all(r["status"] == "pass" for r in results), [(r["status"], r["failure_reason"]) for r in results]
    assert [r["fire_ms"] for r in results] == sorted(r["fire_ms"] for r in results)
    assert result.doc["verdict"]["status"] == "pass"


def test_unticking_stops_the_repeats(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.4)
        ch.send(arm(after_ms=500))
        await asyncio.sleep(1.2)             # the greeting has been interrupted; the long reply has not begun
        ch.send({"type": "barge_in", "on": False})
        await asyncio.sleep(4.0)
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=9000, reply_ms=9000), tmp_path, plan(), plan_fn)
    assert len([r for r in result.doc["results"] if r["test"] == "barge_in"]) == 1


def test_the_settings_of_a_ticked_barge_in_can_be_changed_and_its_words_are_used(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.4)
        ch.send(arm(after_ms=600, text="फ़ीस कितनी है?"))
        await asyncio.sleep(2.5)
        ch.send({"type": "barge_in", "on": False}, {"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=9000), tmp_path, plan(), plan_fn)
    assert synth.calls[0] == ("फ़ीस कितनी है?", "hi")


@pytest.mark.parametrize("command", [
    {"type": "barge_in"},
    {"type": "barge_in", "on": "yes"},
    {"type": "barge_in", "on": True, "after_ms": 10},
    {"type": "barge_in", "on": True, "after_ms": 999999},
    {"type": "barge_in", "on": True, "after_ms": 2.5},
    {"type": "barge_in", "on": True, "text": "x" * 301},
    {"type": "barge_in", "on": True, "text": "  "},
])
def test_a_bad_barge_in_setting_is_refused_and_arms_nothing(tmp_path, command):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.4)
        ch.send(command)
        await asyncio.sleep(1.5)
        ch.send({"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=9000), tmp_path, plan(), plan_fn)
    assert len(ch.of("rejected")) == 1 and [e for e in ch.of("armed") if e["behaviour"] == "barge_in"] == []
    assert result.doc["results"] == [] and synth.calls == []


def test_a_call_with_a_ticked_barge_in_is_not_ended_by_it(tmp_path):
    """Only a plan's own tests end the call; a person who ticked a box is still there."""
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm(after_ms=500))
        await asyncio.sleep(3.5)
        assert not bot.closed
        ch.send({"type": "finish"})
    result, *_ = call(dict(speak_ms=4000), tmp_path, plan(), plan_fn)
    assert result.doc["ended_reason"] == "finished"


def test_each_result_is_published_as_it_is_known(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.4)
        ch.send(arm(after_ms=500))
        await asyncio.sleep(3.0)
        ch.send({"type": "barge_in", "on": False}, {"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=9000), tmp_path, plan(), plan_fn)
    published = ch.of("result")
    assert [p["result"]["test"] for p in published] == ["barge_in"]
    assert published[0]["result"]["status"] == "pass"


# ---- the caller replies to the agent by default -----------------------------------------------

def test_the_caller_replies_after_each_agent_turn_and_never_over_it(tmp_path):
    from apps.simulator.presets import continue_line, priming_line
    result, bot, ch, synth = call(dict(speak_ms=900, answer_ms=1500, repeat_answers=True), tmp_path,
                                  plan(respond=True), max_duration_s=15)
    doc = result.doc
    replies = [i for i in doc["injections"] if i["kind"] == "reply"]
    assert len(replies) >= 3 and all(i["source"] == "auto" for i in replies)
    assert [i["text"] for i in replies[:3]] == [priming_line("hi"), continue_line("hi"), priming_line("hi")]
    assert doc["ended_reason"] == "max_duration" and doc["results"] == []
    for reply in replies:                               # each reply starts after the agent has finished, not during it
        assert not any(s_ <= reply["t_ms"] < e_ for s_, e_ in _agent_turns(doc))


def _agent_turns(doc):
    starts = [e["t_ms"] for e in doc["events"] if e["name"] == "bot_started_speaking"]
    stops = [e["t_ms"] for e in doc["events"] if e["name"] == "bot_stopped_speaking"]
    return list(zip(starts, stops))


def test_the_caller_stops_replying_when_there_is_nothing_more_to_answer(tmp_path):
    result, *_ = call(dict(speak_ms=500), tmp_path, plan(respond=True), max_duration_s=4)
    assert [i["kind"] for i in result.doc["injections"]] == ["reply"]      # one reply to the greeting, then silence


def test_a_caller_told_not_to_reply_only_listens(tmp_path):
    result, bot, ch, synth = call(dict(speak_ms=500), tmp_path, plan(respond=False), max_duration_s=3)
    assert result.doc["injections"] == [] and synth.calls == [] and bot.received_ms == 0


def test_replying_can_be_switched_off_and_on_during_the_call(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send({"type": "respond", "on": False})
        await asyncio.sleep(2.5)                       # the greeting ended; nothing may be said
        ch.send({"type": "respond", "on": True})
        await asyncio.sleep(2.5)
        ch.send({"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=500, answer_ms=1000, repeat_answers=True), tmp_path,
                                  plan(respond=True), plan_fn)
    replies = [i for i in result.doc["injections"] if i["kind"] == "reply"]
    assert replies and replies[0]["t_ms"] > 2500       # none while it was off
    states = [(e["behaviour"], e["on"]) for e in ch.of("armed") if e["behaviour"] == "respond"]
    assert states == [("respond", True), ("respond", False), ("respond", True)]


def test_the_caller_waits_until_the_agents_speech_has_been_heard(tmp_path):
    """The agent can deliver a long answer in an instant; the caller replies once it has finished playing."""
    async def plan_fn(ch, bot):
        await asyncio.sleep(1.0)
        ch.send({"type": "say", "text": "बताइए"})       # make the agent give its 4 s answer, delivered at once
        await asyncio.sleep(9.0)
        ch.send({"type": "finish"})
    result, bot, ch, synth = call(dict(speak_ms=300, answer_ms=4000, burst_reply=True), tmp_path,
                                  plan(respond=True), plan_fn)
    doc = result.doc
    answer_start = max(e["t_ms"] for e in doc["events"] if e["name"] == "bot_started_speaking")
    later = [i for i in doc["injections"] if i["kind"] == "reply" and i["t_ms"] > 1500]
    assert later and later[0]["t_ms"] >= answer_start + 3800


def test_with_replies_on_the_barge_in_does_not_also_ask_the_agent_for_more(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm(after_ms=1500))
        await asyncio.sleep(6.0)
        ch.send({"type": "barge_in", "on": False}, {"type": "finish"})
    result, *_ = call(dict(speak_ms=700, answer_ms=5000, repeat_answers=True), tmp_path, plan(respond=True), plan_fn)
    kinds = [i["kind"] for i in result.doc["injections"]]
    assert "priming" not in kinds and "reply" in kinds and "barge_in" in kinds
