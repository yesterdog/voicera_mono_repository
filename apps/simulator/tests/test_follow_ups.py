"""Follow-up questions: after the agent's first real answer the caller asks something more, and the
test is whether the agent answers that too. The answer's content is not judged here."""
import asyncio

import pytest

from apps.simulator.channel import validate_command
from apps.simulator.presets import continue_line, followup_line, priming_line
from apps.simulator.tests.test_calls import _agent_turns, by_test, call, plan

ANSWERING = dict(speak_ms=500, answer_ms=1000, repeat_answers=True)    # greets, then answers every caller turn
QUICK = dict(reply_delay_s=0.2, max_duration_s=30)


def kinds(doc):
    return [i["kind"] for i in doc["injections"]]


def follow_ups(doc):
    return [r for r in doc["results"] if r["test"] == "follow_up"]


def test_the_follow_up_is_asked_after_the_agents_first_answer_not_after_its_greeting(tmp_path):
    result, bot, ch, synth = call(ANSWERING, tmp_path, plan(respond=True, follow_up={"on": True}), **QUICK)
    doc = result.doc
    assert kinds(doc) == ["reply", "follow_up"]                  # the greeting got an ordinary reply
    assert doc["injections"][0]["text"] == priming_line("hi")
    assert doc["injections"][1]["text"] == followup_line("hi") and doc["injections"][1]["source"] == "auto"
    assert [r["status"] for r in follow_ups(doc)] == ["pass"]
    assert doc["ended_reason"] == "tests_complete" and doc["verdict"]["status"] == "pass"


def test_the_follow_up_waits_for_the_agent_to_finish_and_is_never_said_over_it(tmp_path):
    result, *_ = call(ANSWERING, tmp_path, plan(respond=True, follow_up={"on": True}), **QUICK)
    asked = next(i for i in result.doc["injections"] if i["kind"] == "follow_up")
    assert not any(s_ <= asked["t_ms"] < e_ for s_, e_ in _agent_turns(result.doc))


def test_the_result_says_what_was_asked_and_how_quickly_the_agent_answered(tmp_path):
    short = "कब?"      # a short question ends before the fake agent starts answering, so the wait is measurable
    result, *_ = call(ANSWERING, tmp_path, plan(respond=True, follow_up={"on": True, "questions": [short]}), **QUICK)
    res = follow_ups(result.doc)[0]
    assert res["source"] == "auto" and res["question"] == short and res["index"] == 0
    assert res["fire_ms"] is not None and res["failure_reason"] is None
    assert res["metrics"]["reply_started"] is True and res["metrics"]["reply_latency_ms"] > 0
    assert [c["name"] for c in res["checks"]] == ["agent_replied"] and res["checks"][0]["passed"] is True


def test_several_questions_are_asked_in_turn_each_after_an_answer_with_its_own_result(tmp_path):
    questions = ["फ़ीस कितनी है?", "कब तक भरनी है?"]
    result, bot, ch, synth = call(ANSWERING, tmp_path,
                                  plan(respond=True, follow_up={"on": True, "questions": questions}), **QUICK)
    doc = result.doc
    assert kinds(doc) == ["reply", "follow_up", "follow_up"]
    assert [i["text"] for i in doc["injections"][1:]] == questions
    assert [(r["index"], r["question"], r["status"]) for r in follow_ups(doc)] == [
        (0, questions[0], "pass"), (1, questions[1], "pass")]
    assert bot.answers == 3


def test_an_agent_that_does_not_answer_the_follow_up_fails(tmp_path):
    result, *_ = call(dict(speak_ms=500, answer_ms=1000), tmp_path, plan(respond=True, follow_up={"on": True}),
                      reply_wait_s=1.5, **QUICK)
    res = follow_ups(result.doc)[0]
    assert res["status"] == "fail" and res["failure_reason"] == "no_reply"
    assert res["checks"][0]["passed"] is False and res["metrics"]["reply_started"] is False
    assert result.doc["verdict"]["status"] == "fail"


def test_an_agent_that_hangs_up_instead_of_answering_fails_with_that_reason(tmp_path):
    result, *_ = call(dict(ANSWERING, hang_up_at_answer=2), tmp_path,
                      plan(respond=True, follow_up={"on": True}), reply_wait_s=1.5, **QUICK)
    res = follow_ups(result.doc)[0]
    assert res["status"] == "fail" and res["failure_reason"] == "hung_up"


def test_a_question_the_call_ended_before_asking_is_skipped_not_failed(tmp_path):
    """The agent never gave an answer to follow up on, and the call ran out of time."""
    result, *_ = call(dict(speak_ms=500), tmp_path,
                      plan(respond=True, follow_up={"on": True, "questions": ["एक?", "दो?"]}),
                      reply_delay_s=0.2, max_duration_s=4)
    assert [(r["status"], r["failure_reason"], r["index"]) for r in follow_ups(result.doc)] == [
        ("skipped", "call_ended", 0), ("skipped", "call_ended", 1)]
    assert "follow_up" not in kinds(result.doc)


def test_once_the_questions_are_done_the_caller_goes_on_replying_if_a_person_is_there(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send({"type": "respond", "on": True})      # a person takes part, so the call is not ended by the tests
        await asyncio.sleep(9.0)
        ch.send({"type": "finish"})
    result, *_ = call(ANSWERING, tmp_path, plan(respond=True, follow_up={"on": True}), plan_fn, **QUICK)
    seen = kinds(result.doc)
    assert seen.count("follow_up") == 1 and seen[-1] == "reply" and result.doc["ended_reason"] == "finished"


# ---- ticking it during the call ----------------------------------------------------------------

def arm(**kw):
    return {"type": "follow_up", "on": True, **kw}


def test_a_follow_up_ticked_during_the_call_is_asked_after_the_next_answer(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm(questions=["और बताइए?"]))
        await asyncio.sleep(6.0)
        ch.send({"type": "finish"})
    result, bot, ch, synth = call(ANSWERING, tmp_path, plan(respond=True), plan_fn, **QUICK)
    doc = result.doc
    assert "follow_up" in kinds(doc) and doc["ended_reason"] == "finished"
    assert [r["status"] for r in follow_ups(doc)] == ["pass"]
    armed = [e for e in ch.of("armed") if e["behaviour"] == "follow_up"]
    assert [(e["on"], e.get("questions")) for e in armed] == [(True, ["और बताइए?"]), (False, None)]


def test_the_page_is_told_when_the_last_question_has_been_asked(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm(questions=["एक?", "दो?"]))
        await asyncio.sleep(7.0)
        ch.send({"type": "finish"})
    result, bot, ch, synth = call(ANSWERING, tmp_path, plan(respond=True), plan_fn, **QUICK)
    assert len(follow_ups(result.doc)) == 2
    states = [e["on"] for e in ch.of("armed") if e["behaviour"] == "follow_up"]
    assert states == [True, False]
    off = next(e for e in ch.of("armed") if e["behaviour"] == "follow_up" and not e["on"])
    last_question = next(e for e in ch.of("injected") if e["text"] == "दो?")
    assert ch.out.index(off) > ch.out.index(last_question)      # not before the last question was spoken


def test_a_bare_tick_during_the_call_uses_the_generic_question(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm())
        await asyncio.sleep(6.0)
        ch.send({"type": "finish"})
    result, *_ = call(ANSWERING, tmp_path, plan(respond=True), plan_fn, **QUICK)
    asked = [i["text"] for i in result.doc["injections"] if i["kind"] == "follow_up"]
    assert asked == [followup_line("hi")]


def test_unticking_drops_the_questions_that_were_not_asked_yet(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm(questions=["एक?", "दो?"]), {"type": "follow_up", "on": False})
        await asyncio.sleep(6.0)
        ch.send({"type": "finish"})
    result, bot, ch, synth = call(ANSWERING, tmp_path, plan(respond=True), plan_fn, **QUICK)
    assert "follow_up" not in kinds(result.doc) and follow_ups(result.doc) == []
    assert [e["on"] for e in ch.of("armed") if e["behaviour"] == "follow_up"] == [True, False]


def test_ticking_it_again_starts_the_questions_over(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm(questions=["पुराना?"]), arm(questions=["नया?"]))
        await asyncio.sleep(6.0)
        ch.send({"type": "finish"})
    result, *_ = call(ANSWERING, tmp_path, plan(respond=True), plan_fn, **QUICK)
    assert [i["text"] for i in result.doc["injections"] if i["kind"] == "follow_up"] == ["नया?"]


def test_a_follow_up_cannot_be_ticked_while_the_caller_is_not_replying(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm())
        await asyncio.sleep(0.5)
        ch.send({"type": "finish"})
    result, bot, ch, synth = call(ANSWERING, tmp_path, plan(respond=False), plan_fn, **QUICK)
    assert any("repl" in e["reason"].lower() for e in ch.of("rejected"))
    assert [e for e in ch.of("armed") if e["behaviour"] == "follow_up"] == []


def test_switching_replies_off_while_follow_ups_wait_drops_them_and_says_so(tmp_path):
    async def plan_fn(ch, bot):
        await asyncio.sleep(0.3)
        ch.send(arm(), {"type": "respond", "on": False})
        await asyncio.sleep(3.0)
        ch.send({"type": "finish"})
    result, bot, ch, synth = call(ANSWERING, tmp_path, plan(respond=True), plan_fn, **QUICK)
    assert "follow_up" not in kinds(result.doc)
    assert [(e["on"]) for e in ch.of("armed") if e["behaviour"] == "follow_up"] == [True, False]


def test_each_follow_up_result_is_published_as_it_is_known(tmp_path):
    result, bot, ch, synth = call(ANSWERING, tmp_path, plan(respond=True, follow_up={"on": True}), **QUICK)
    published = [e["result"] for e in ch.of("result") if e["result"]["test"] == "follow_up"]
    assert [r["status"] for r in published] == ["pass"]


# ---- the command ---------------------------------------------------------------------------------

@pytest.mark.parametrize("command", [
    {"type": "follow_up", "on": True},
    {"type": "follow_up", "on": False},
    {"type": "follow_up", "on": True, "questions": []},
    {"type": "follow_up", "on": True, "questions": ["फ़ीस?", "कब?"]},
])
def test_valid_follow_up_commands_are_accepted(command):
    assert validate_command(command) is None


@pytest.mark.parametrize("command", [
    {"type": "follow_up"},
    {"type": "follow_up", "on": "yes"},
    {"type": "follow_up", "on": True, "questions": "फ़ीस?"},
    {"type": "follow_up", "on": True, "questions": [1]},
    {"type": "follow_up", "on": True, "questions": [" "]},
    {"type": "follow_up", "on": True, "questions": ["x" * 301]},
    {"type": "follow_up", "on": True, "questions": ["a?"] * 6},
])
def test_bad_follow_up_commands_are_refused(command):
    assert validate_command(command)
