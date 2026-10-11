import asyncio

import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame, BotStoppedSpeakingFrame, InterimTranscriptionFrame,
    InterruptionFrame, TextFrame, TranscriptionFrame, TTSStartedFrame, TTSStoppedFrame,
    UserStartedSpeakingFrame, UserStoppedSpeakingFrame,
)
from pipecat.observers.base_observer import FramePushed

from utils.metrics.test_event_observer import TestEventObserver


def push(obs, frame):
    asyncio.run(obs.on_push_frame(FramePushed(source=None, destination=None, frame=frame,
                                              direction=None, timestamp=0)))


def collect():
    out = []

    async def cb(p):
        out.append(p)
    return out, TestEventObserver(cb)


@pytest.mark.parametrize("frame_cls,name", [
    (UserStartedSpeakingFrame, "user_started_speaking"),
    (UserStoppedSpeakingFrame, "user_stopped_speaking"),
    (BotStartedSpeakingFrame, "bot_started_speaking"),
    (BotStoppedSpeakingFrame, "bot_stopped_speaking"),
    (TTSStartedFrame, "tts_started"),
    (TTSStoppedFrame, "tts_stopped"),
    (InterruptionFrame, "interruption"),
])
def test_maps_frames_to_event_names(frame_cls, name):
    out, obs = collect()
    push(obs, frame_cls())
    assert len(out) == 1
    assert out[0]["event"] == "bot_event" and out[0]["name"] == name
    assert isinstance(out[0]["t_ms"], float)


def test_final_transcription_emitted_with_text_interim_ignored():
    out, obs = collect()
    push(obs, InterimTranscriptionFrame("हेलो", "u", "ts"))
    push(obs, TranscriptionFrame("हाँ बोलिए", "u", "ts"))
    assert [(o["name"], o.get("text")) for o in out] == [("user_transcript", "हाँ बोलिए")]


def test_same_frame_seen_at_multiple_hops_emitted_once():
    out, obs = collect()
    f = BotStartedSpeakingFrame()
    for _ in range(5):
        push(obs, f)
    assert len(out) == 1


def test_distinct_frames_both_emitted_and_time_non_decreasing():
    out, obs = collect()
    push(obs, BotStartedSpeakingFrame()); push(obs, BotStartedSpeakingFrame())
    assert len(out) == 2 and out[0]["t_ms"] <= out[1]["t_ms"]


def test_unrelated_frames_ignored():
    out, obs = collect()
    push(obs, TextFrame("hi"))
    assert out == []


def test_callback_errors_never_propagate():
    async def boom(_):
        raise RuntimeError("socket closed")
    obs = TestEventObserver(boom)
    push(obs, BotStartedSpeakingFrame())  # must not raise
