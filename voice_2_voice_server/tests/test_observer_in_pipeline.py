"""The observer must see frames in a *real* pipecat pipeline, not just when
hand-fed FramePushed objects."""
import asyncio

from pipecat.frames.frames import (
    BotStartedSpeakingFrame, BotStoppedSpeakingFrame, EndFrame,
    UserStartedSpeakingFrame, UserStoppedSpeakingFrame,
)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.runner import PipelineRunner
from pipecat.pipeline.task import PipelineParams, PipelineTask
from pipecat.processors.frame_processor import FrameProcessor

from utils.metrics.test_event_observer import TestEventObserver


class Passthrough(FrameProcessor):
    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        await self.push_frame(frame, direction)


def test_events_emitted_once_each_through_a_multi_hop_pipeline():
    got = []

    async def cb(p):
        got.append(p["name"])

    async def go():
        pipe = Pipeline([Passthrough(), Passthrough(), Passthrough()])
        task = PipelineTask(pipe, params=PipelineParams(), observers=[TestEventObserver(cb)])
        await task.queue_frames([
            UserStartedSpeakingFrame(), UserStoppedSpeakingFrame(),
            BotStartedSpeakingFrame(), BotStoppedSpeakingFrame(), EndFrame()])
        await PipelineRunner(handle_sigint=False).run(task)

    asyncio.run(go())
    # 3 hops per frame, but each frame must be reported exactly once
    for name in ["user_started_speaking", "user_stopped_speaking",
                 "bot_started_speaking", "bot_stopped_speaking"]:
        assert got.count(name) == 1, (name, got)
