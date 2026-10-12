"""Listening live: the audio of both sides is published as the call happens."""
import asyncio
from pathlib import Path

import pytest

from apps.simulator import audio
from apps.simulator.runner import MAX_AUDIO_CHUNK_BYTES, RunRequest, execute_run
from apps.simulator.session import Session
from apps.simulator.tests.fake_bot import FakeBot
from apps.simulator.tests.helpers import run
from apps.simulator.tests.test_steering import QueueChannel, Synth, interrupt_then_finish


class AudioChannel(QueueChannel):
    def __init__(self):
        super().__init__()
        self.audio = []   # (kind, pcm)

    async def publish_audio(self, kind, pcm):
        self.audio.append((kind, pcm))

    def total(self, kind):
        return sum(len(p) for k, p in self.audio if k == kind)


def request(bot, out, preset="steered", **kw):
    base = dict(url=bot.url, preset_id=preset, language="hi", out_dir=Path(out), call_sid="run-1",
                trigger_after_ms=400, greeting_timeout_s=5, reaction_timeout_s=3, reply_wait_s=2.5,
                stop_window_ms=3000, idle_timeout_s=30, max_duration_s=60, command_poll_s=0.05)
    base.update(kw)
    return RunRequest(**base)


def drive(bot_kwargs, out, channel, plan=None, preset="steered"):
    async def main():
        async with FakeBot(**bot_kwargs) as bot:
            task = asyncio.create_task(plan(channel, bot)) if plan else None
            result = await execute_run(request(bot, out, preset), Synth(), channel=channel)
            if task:
                await task
            return result, bot
    return run(main())


def test_the_session_reports_what_each_side_says_and_when_the_line_is_cut(tmp_path):
    taps = []

    async def main():
        async with FakeBot(speak_ms=2000) as bot:
            async with Session(bot.url, "c", "c", record_dir=tmp_path,
                               tap=lambda kind, pcm: taps.append((kind, pcm))) as s:
                await s.wait_for(lambda: s.bot_speech_ms() > 300, timeout=3)
                tone = audio.tone(300, s.sr, amp=9000)
                await s.send_audio(tone)
                await s.wait_for(lambda: any(k == "clear" for k, _ in taps), timeout=3)
                return tone
    tone = run(main())
    kinds = [k for k, _ in taps]
    assert {"agent", "caller", "clear"} <= set(kinds)
    assert b"".join(p for k, p in taps if k == "caller") == tone
    assert all(isinstance(p, bytes) and len(p) % 2 == 0 for _, p in taps)
    assert all(p == b"" for k, p in taps if k == "clear")
    assert kinds.index("agent") < kinds.index("caller") < kinds.index("clear")


def test_a_steered_call_publishes_both_sides_and_the_cut(tmp_path):
    ch = AudioChannel()
    result, bot = drive(dict(speak_ms=6000), tmp_path, ch, interrupt_then_finish)
    assert result.doc["verdict"]["status"] == "pass"
    assert ch.total("caller") == 4800                         # 300 ms of 8 kHz PCM16
    assert ch.total("agent") > 8000 * 2                       # seconds of the agent's audio
    assert any(k == "clear" for k, _ in ch.audio)
    fmt = ch.of("audio_format")
    assert fmt == [{"type": "audio_format", "sample_rate": 8000, "codec": "mulaw"}]
    assert ch.out.index(fmt[0]) < ch.out.index(ch.of("started")[0]) + 2


def test_audio_is_published_in_small_chunks(tmp_path):
    ch = AudioChannel()
    drive(dict(speak_ms=6000), tmp_path, ch, interrupt_then_finish)
    assert max(len(p) for k, p in ch.audio if k != "clear") <= MAX_AUDIO_CHUNK_BYTES


def test_the_audio_is_what_was_recorded(tmp_path):
    ch = AudioChannel()
    result, _ = drive(dict(speak_ms=6000), tmp_path, ch, interrupt_then_finish)
    caller = b"".join(p for k, p in ch.audio if k == "caller")
    assert caller == audio.tone(300, 8000, amp=9000)


def test_an_automatic_run_publishes_audio_and_events_too_and_never_reads_commands(tmp_path):
    ch = AudioChannel()
    ch.send({"type": "finish"})                                # must be left alone
    result, _ = drive(dict(speak_ms=4000), tmp_path, ch, preset="barge_in")
    assert result.doc["verdict"]["status"] == "pass"
    assert ch.total("agent") > 0 and ch.total("caller") > 0
    assert {"started", "event", "ended"} <= {e["type"] for e in ch.out}
    assert ch.of("ended")[0]["reason"] == "finished"
    assert ch.q.qsize() == 1


def test_a_run_that_fails_says_so_on_the_live_channel(tmp_path):
    ch = AudioChannel()
    result, _ = drive(dict(speak_ms=100, close_after_handshake=(1011, "Pipeline error")), tmp_path, ch,
                      preset="barge_in")
    assert result.doc["status"] == "failed"
    assert ch.of("ended")[0]["reason"] == "failed"


def test_a_channel_without_audio_support_still_works(tmp_path):
    ch = QueueChannel()                                         # no publish_audio
    result, _ = drive(dict(speak_ms=6000), tmp_path, ch, interrupt_then_finish)
    assert result.doc["status"] == "completed" and result.doc["verdict"]["status"] == "pass"
