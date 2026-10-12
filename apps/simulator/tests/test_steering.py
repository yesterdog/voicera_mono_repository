"""A person steers the simulated caller during a run: say a line, interrupt now, finish."""
import asyncio
from pathlib import Path

import pytest

from apps.simulator import audio
from apps.simulator.presets import get_preset
from apps.simulator.runner import RunRequest, execute_run
from apps.simulator.tests.fake_bot import FakeBot
from apps.simulator.tests.helpers import run


class QueueChannel:
    """What the worker's Redis channel does, in memory."""

    def __init__(self):
        self.q = asyncio.Queue()
        self.out = []

    def send(self, *commands):
        for c in commands:
            self.q.put_nowait(c)

    async def next_command(self, timeout_s):
        try:
            return await asyncio.wait_for(self.q.get(), timeout_s)
        except asyncio.TimeoutError:
            return None

    async def publish(self, event):
        self.out.append(event)

    def of(self, kind):
        return [e for e in self.out if e.get("type") == kind]


class Synth:
    def __init__(self, fail=False):
        self.calls, self.fail = [], fail

    async def __call__(self, text, language, sample_rate):
        self.calls.append((text, language))
        if self.fail:
            raise RuntimeError("Sarvam said no")
        return audio.tone(300, sample_rate, amp=9000)


def request(bot, out, **kw):
    base = dict(url=bot.url, preset_id="steered", language="hi", out_dir=Path(out), call_sid="run-1",
                reaction_timeout_s=3, reply_wait_s=2.5, stop_window_ms=3000,
                idle_timeout_s=30, max_duration_s=60, command_poll_s=0.05)
    base.update(kw)
    return RunRequest(**base)


def steer(bot_kwargs, out, plan, synth=None, **kw):
    """Run a steered call; ``plan(channel)`` is an async function that issues the commands."""
    synth = synth or Synth()

    async def main():
        ch = QueueChannel()
        async with FakeBot(**bot_kwargs) as bot:
            planner = asyncio.create_task(plan(ch, bot))
            result = await execute_run(request(bot, out, **kw), synth, channel=ch)
            await planner
            return result, bot, ch, synth
    return run(main())


async def interrupt_then_finish(ch, bot):
    await asyncio.sleep(0.8)
    ch.send({"type": "interrupt"}, {"type": "finish"})


def test_interrupting_a_speaking_agent_is_verified_like_an_automatic_barge_in(tmp_path):
    result, bot, ch, synth = steer(dict(speak_ms=6000), tmp_path, interrupt_then_finish)
    doc = result.doc
    assert doc["status"] == "completed", doc["error"]
    assert doc["verdict"]["status"] == "pass", doc["verdict"]
    assert doc["injections"] == [{
        "kind": "interrupt", "text": get_preset("steered").utterances["hi"],
        "t_ms": pytest.approx(doc["injections"][0]["t_ms"]), "agent_speaking": True}]
    assert doc["caller"]["fire_ms"] == doc["injections"][0]["t_ms"]
    assert synth.calls == [(get_preset("steered").utterances["hi"], "hi")]
    assert bot.received_ms == pytest.approx(300, abs=40)
    assert doc["metrics"]["interrupted"] is True and doc["metrics"]["stop_latency_ms"] > 0
    assert doc["ended_reason"] == "finished"
    assert any(e["name"] == "barge_in_fired" for e in doc["events"])


def test_a_typed_line_is_spoken_as_typed(tmp_path):
    async def plan(ch, bot):
        await asyncio.sleep(0.5)
        ch.send({"type": "say", "text": "आपका नाम क्या है?"}, {"type": "finish"})
    result, bot, ch, synth = steer(dict(speak_ms=300), tmp_path, plan)
    assert synth.calls == [("आपका नाम क्या है?", "hi")]
    inj = result.doc["injections"][0]
    assert inj["kind"] == "say" and inj["text"] == "आपका नाम क्या है?"
    assert bot.received_ms == pytest.approx(300, abs=40)
    assert any(e["name"] == "human_say" and e.get("text") == "आपका नाम क्या है?"
               for e in result.doc["events"])


def test_a_call_without_an_interruption_has_nothing_to_verify(tmp_path):
    async def plan(ch, bot):
        await asyncio.sleep(0.5)
        ch.send({"type": "say", "text": "ठीक है"}, {"type": "finish"})
    result, *_ = steer(dict(speak_ms=300), tmp_path, plan)
    v = result.doc["verdict"]
    assert v["status"] == "unverified" and v["failure_reason"] == "no_interruption"
    assert result.doc["status"] == "completed"


def test_interrupting_a_silent_agent_is_recorded_and_not_a_pass(tmp_path):
    async def plan(ch, bot):
        await asyncio.sleep(1.2)          # the 300 ms greeting is long over
        ch.send({"type": "interrupt"}, {"type": "finish"})
    result, *_ = steer(dict(speak_ms=300), tmp_path, plan)
    assert result.doc["injections"][0]["agent_speaking"] is False
    assert result.doc["verdict"]["status"] != "pass"


def test_bad_commands_are_rejected_and_the_call_goes_on(tmp_path):
    async def plan(ch, bot):
        await asyncio.sleep(0.4)
        ch.send({"type": "dance"}, {"type": "say", "text": "   "}, {"type": "say", "text": "x" * 400},
                {"type": "say"}, {"type": "finish"})
    result, bot, ch, synth = steer(dict(speak_ms=300), tmp_path, plan)
    assert len(ch.of("rejected")) == 4
    assert synth.calls == [] and bot.received_ms == 0
    assert result.doc["injections"] == [] and result.doc["status"] == "completed"


def test_a_speech_failure_is_reported_and_the_call_goes_on(tmp_path):
    async def plan(ch, bot):
        await asyncio.sleep(0.4)
        ch.send({"type": "say", "text": "नमस्ते"}, {"type": "finish"})
    result, bot, ch, _ = steer(dict(speak_ms=300), tmp_path, plan, synth=Synth(fail=True))
    rejected = ch.of("rejected")
    assert len(rejected) == 1 and "Sarvam said no" in rejected[0]["reason"]
    assert result.doc["status"] == "completed" and result.doc["injections"] == []


def test_an_abandoned_call_ends_after_the_idle_timeout(tmp_path):
    async def plan(ch, bot):
        pass
    result, *_ = steer(dict(speak_ms=300), tmp_path, plan, idle_timeout_s=0.6)
    assert result.doc["ended_reason"] == "idle" and result.doc["status"] == "completed"


def test_a_call_cannot_run_past_the_maximum_duration(tmp_path):
    async def plan(ch, bot):
        for _ in range(30):                # a user who keeps the call busy, never finishing
            await asyncio.sleep(0.1)
            ch.send({"type": "say", "text": "जी"})
    result, *_ = steer(dict(speak_ms=300), tmp_path, plan, max_duration_s=1.0, idle_timeout_s=30)
    assert result.doc["ended_reason"] == "max_duration"


def test_the_agent_hanging_up_ends_the_call(tmp_path):
    async def plan(ch, bot):
        pass
    result, *_ = steer(dict(speak_ms=100, close_after_handshake=(1000, "bye")), tmp_path, plan)
    assert result.doc["ended_reason"] == "hung_up"


def test_everything_that_happens_is_published_live(tmp_path):
    result, bot, ch, _ = steer(dict(speak_ms=6000), tmp_path, interrupt_then_finish)
    kinds = {e["type"] for e in ch.out}
    assert {"started", "event", "injected", "transcript", "ended"} <= kinds
    injected = ch.of("injected")[0]
    assert injected["kind"] == "interrupt" and injected["agent_speaking"] is True
    assert any(e["name"] == "bot_started_speaking" for e in ch.of("event"))
    assert ch.of("ended")[0]["reason"] == "finished"
    # nothing is published twice
    keys = [(e["t_ms"], e["name"]) for e in ch.of("event")]
    assert len(keys) == len(set(keys))


def test_a_steered_run_needs_a_channel_and_fails_before_connecting(tmp_path):
    async def main():
        async with FakeBot() as bot:
            with pytest.raises(ValueError, match="channel"):
                await execute_run(request(bot, tmp_path), Synth())
            assert bot.got_start is None
    run(main())
