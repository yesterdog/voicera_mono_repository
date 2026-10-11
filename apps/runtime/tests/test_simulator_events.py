"""Simulator event stream: observer, transcript hooks and wiring into a worker."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    EndFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    TextFrame,
    TranscriptionFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.observers.base_observer import FramePushed
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.aggregators.llm_response_universal import (
    AssistantTurnStoppedMessage,
    UserTurnStoppedMessage,
)
from pipecat.processors.frame_processor import FrameProcessor
from pipecat.workers.runner import WorkerRunner

from apps.runtime.services.pipecat.simulator_events import (
    SimulatorEventObserver,
    register_simulator_events,
    register_simulator_transcripts,
)


def push(observer: SimulatorEventObserver, frame: Any) -> None:
    asyncio.run(
        observer.on_push_frame(
            FramePushed(
                source=None, destination=None, frame=frame, direction=None, timestamp=0
            )
        )
    )


def collect() -> tuple[list[dict], SimulatorEventObserver]:
    out: list[dict] = []

    async def sink(payload: dict) -> None:
        out.append(payload)

    return out, SimulatorEventObserver(sink)


@pytest.mark.parametrize(
    "frame_cls,name",
    [
        (UserStartedSpeakingFrame, "user_started_speaking"),
        (UserStoppedSpeakingFrame, "user_stopped_speaking"),
        (BotStartedSpeakingFrame, "bot_started_speaking"),
        (BotStoppedSpeakingFrame, "bot_stopped_speaking"),
        (TTSStartedFrame, "tts_started"),
        (TTSStoppedFrame, "tts_stopped"),
        (InterruptionFrame, "interruption"),
    ],
)
def test_maps_frames_to_event_names(frame_cls, name):
    out, observer = collect()
    push(observer, frame_cls())
    assert len(out) == 1
    assert out[0]["event"] == "bot_event" and out[0]["name"] == name
    assert isinstance(out[0]["t_ms"], float)


def test_final_transcription_emitted_interim_ignored():
    out, observer = collect()
    push(observer, InterimTranscriptionFrame("हेलो", "u", "ts"))
    push(observer, TranscriptionFrame("हाँ बोलिए", "u", "ts"))
    assert [(o["name"], o.get("text")) for o in out] == [("user_transcript", "हाँ बोलिए")]


def test_same_frame_seen_at_many_hops_is_emitted_once():
    out, observer = collect()
    frame = BotStartedSpeakingFrame()
    for _ in range(5):
        push(observer, frame)
    assert len(out) == 1


def test_distinct_frames_emitted_and_time_non_decreasing():
    out, observer = collect()
    push(observer, BotStartedSpeakingFrame())
    push(observer, BotStartedSpeakingFrame())
    assert len(out) == 2 and out[0]["t_ms"] <= out[1]["t_ms"]


def test_unrelated_frames_ignored():
    out, observer = collect()
    push(observer, TextFrame("hi"))
    assert out == []


def test_sink_errors_never_propagate():
    async def boom(_payload: dict) -> None:
        raise RuntimeError("socket closed")

    push(SimulatorEventObserver(boom), BotStartedSpeakingFrame())  # must not raise


def test_seen_set_does_not_grow_without_bound():
    out, observer = collect()
    for _ in range(5000):
        push(observer, BotStartedSpeakingFrame())
    assert len(out) == 5000
    assert len(observer._seen) <= 2048  # bounded so a long call cannot leak memory


# ---- wiring into a worker -------------------------------------------------


class _FakeWorker:
    def __init__(self) -> None:
        self.observers: list[Any] = []

    def add_observer(self, observer: Any) -> None:
        self.observers.append(observer)


def test_register_simulator_events_attaches_observer():
    worker = _FakeWorker()

    async def sink(_p: dict) -> None: ...

    register_simulator_events(worker, sink)
    assert len(worker.observers) == 1
    assert isinstance(worker.observers[0], SimulatorEventObserver)


class _FakeAggregator:
    """Mimics Pipecat's ``event_handler`` decorator registry."""

    def __init__(self) -> None:
        self.handlers: dict[str, Any] = {}

    def event_handler(self, name: str):
        def deco(fn):
            self.handlers[name] = fn
            return fn

        return deco


def test_transcripts_forwarded_with_roles_and_interrupt_flag():
    user, assistant = _FakeAggregator(), _FakeAggregator()
    out: list[dict] = []

    async def sink(payload: dict) -> None:
        out.append(payload)

    register_simulator_transcripts(user, assistant, sink)

    async def go() -> None:
        await user.handlers["on_user_turn_stopped"](
            user, None, UserTurnStoppedMessage(content="हाँ बोलिए", timestamp="t1", user_id="u")
        )
        await assistant.handlers["on_assistant_turn_stopped"](
            assistant, AssistantTurnStoppedMessage(content="ज़रूर", interrupted=True, timestamp="t2")
        )
        await assistant.handlers["on_assistant_turn_stopped"](
            assistant, AssistantTurnStoppedMessage(content="", interrupted=False, timestamp="t3")
        )

    asyncio.run(go())
    assert out == [
        {"event": "transcript", "role": "user", "content": "हाँ बोलिए", "timestamp": "t1",
         "interrupted": False},
        {"event": "transcript", "role": "assistant", "content": "ज़रूर", "timestamp": "t2",
         "interrupted": True},
    ]


def test_transcript_sink_errors_never_propagate():
    user, assistant = _FakeAggregator(), _FakeAggregator()

    async def boom(_p: dict) -> None:
        raise RuntimeError("closed")

    register_simulator_transcripts(user, assistant, boom)
    asyncio.run(
        user.handlers["on_user_turn_stopped"](
            user, None, UserTurnStoppedMessage(content="x", timestamp="t", user_id="u")
        )
    )


# ---- a real pipecat worker -------------------------------------------------


class _Passthrough(FrameProcessor):
    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def test_events_reported_once_each_through_a_real_multi_hop_worker():
    names: list[str] = []

    async def sink(payload: dict) -> None:
        names.append(payload["name"])

    async def go() -> None:
        worker = PipelineWorker(
            Pipeline([_Passthrough(), _Passthrough(), _Passthrough()]),
            params=PipelineParams(),
            enable_rtvi=False,
            idle_timeout_secs=None,
        )
        register_simulator_events(worker, sink)
        await worker.queue_frames(
            [
                UserStartedSpeakingFrame(), UserStoppedSpeakingFrame(),
                BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(),
                InterruptionFrame(), EndFrame(),
            ]
        )
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()

    asyncio.run(go())
    for expected in (
        "user_started_speaking", "user_stopped_speaking",
        "bot_started_speaking", "bot_stopped_speaking", "interruption",
    ):
        assert names.count(expected) == 1, (expected, names)


# ---- broadcast frames: Pipecat emits each as TWO sibling frames with different ids ----
class _Broadcaster(FrameProcessor):
    """What the real output transport does for BotStarted/StoppedSpeaking."""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        if isinstance(frame, TextFrame):
            await self.broadcast_frame(BotStartedSpeakingFrame)
            await self.broadcast_frame(InterruptionFrame)
        await self.push_frame(frame, direction)


def test_broadcast_sibling_frames_are_reported_once():
    names: list[str] = []

    async def sink(payload: dict) -> None:
        names.append(payload["name"])

    async def go() -> None:
        worker = PipelineWorker(
            Pipeline([_Passthrough(), _Broadcaster(), _Passthrough()]),
            params=PipelineParams(), enable_rtvi=False, idle_timeout_secs=None,
        )
        register_simulator_events(worker, sink)
        await worker.queue_frames([TextFrame("go"), EndFrame()])
        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(worker)
        await runner.run()

    asyncio.run(go())
    assert names.count("bot_started_speaking") == 1, names
    assert names.count("interruption") == 1, names


def test_unlinked_distinct_frames_are_still_both_reported():
    out, observer = collect()
    push(observer, BotStartedSpeakingFrame())
    push(observer, BotStartedSpeakingFrame())
    assert len(out) == 2
