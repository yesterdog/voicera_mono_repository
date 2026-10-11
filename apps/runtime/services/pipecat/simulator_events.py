"""Timestamped pipeline telemetry for the simulator testbot.

Only attached when a simulator session supplies an ``event_sink``; production
calls never construct these.
"""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Any

from loguru import logger
from pipecat.frames.frames import (
    BotStartedSpeakingFrame,
    BotStoppedSpeakingFrame,
    InterimTranscriptionFrame,
    InterruptionFrame,
    TranscriptionFrame,
    TTSStartedFrame,
    TTSStoppedFrame,
    UserStartedSpeakingFrame,
    UserStoppedSpeakingFrame,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed
from pipecat.processors.aggregators.llm_response_universal import (
    AssistantTurnStoppedMessage,
    UserTurnStoppedMessage,
)

EventSink = Callable[[dict[str, Any]], Awaitable[None]]

_EVENT_NAMES: tuple[tuple[type, str], ...] = (
    (UserStartedSpeakingFrame, "user_started_speaking"),
    (UserStoppedSpeakingFrame, "user_stopped_speaking"),
    (BotStartedSpeakingFrame, "bot_started_speaking"),
    (BotStoppedSpeakingFrame, "bot_stopped_speaking"),
    (TTSStartedFrame, "tts_started"),
    (TTSStoppedFrame, "tts_stopped"),
    (InterruptionFrame, "interruption"),
)

# An observer sees a frame once per processor hop; remember recent ids so each
# is reported once, bounded so a long call cannot grow memory.
_SEEN_LIMIT = 2048


class SimulatorEventObserver(BaseObserver):
    """Forward key frames to ``sink`` as ``{"event": "bot_event", ...}``.

    ``t_ms`` is server-monotonic milliseconds since the observer was created.
    The testbot timestamps arrival on its own clock; ``t_ms`` is informational.
    """

    def __init__(self, sink: EventSink) -> None:
        super().__init__()
        self._sink = sink
        self._t0 = time.monotonic()
        self._seen: OrderedDict[int, None] = OrderedDict()

    def _first_sight(self, frame: Any) -> bool:
        """True the first time this logical frame is seen.

        Besides being seen once per processor hop, Pipecat *broadcasts* some frames
        (bot started/stopped speaking, interruptions) as two sibling instances with
        different ids; ``broadcast_sibling_id`` links them so they count once.
        """
        sibling = getattr(frame, "broadcast_sibling_id", None)
        if frame.id in self._seen or (sibling is not None and sibling in self._seen):
            return False
        self._seen[frame.id] = None
        if len(self._seen) > _SEEN_LIMIT:
            self._seen.popitem(last=False)
        return True

    async def _emit(self, name: str, **extra: Any) -> None:
        payload = {
            "event": "bot_event",
            "name": name,
            "t_ms": round((time.monotonic() - self._t0) * 1000, 1),
            **extra,
        }
        try:
            await self._sink(payload)
        except Exception:  # telemetry must never break the call
            logger.debug("simulator event sink failed", exc_info=True)

    async def on_push_frame(self, data: FramePushed) -> None:
        frame = data.frame
        if isinstance(frame, TranscriptionFrame) and not isinstance(
            frame, InterimTranscriptionFrame
        ):
            if self._first_sight(frame):
                await self._emit("user_transcript", text=getattr(frame, "text", ""))
            return
        for frame_type, name in _EVENT_NAMES:
            if isinstance(frame, frame_type):
                if self._first_sight(frame):
                    await self._emit(name)
                return


def register_simulator_events(worker: Any, sink: EventSink) -> None:
    """Attach the telemetry observer to a ``PipelineWorker``."""
    worker.add_observer(SimulatorEventObserver(sink))
    logger.info("Simulator event observer registered")


def register_simulator_transcripts(
    user_aggregator: Any,
    assistant_aggregator: Any,
    sink: EventSink,
) -> None:
    """Forward finished user/assistant turns to ``sink`` as ``transcript`` events."""

    async def send(role: str, content: str, timestamp: str, interrupted: bool) -> None:
        if not content:
            return
        try:
            await sink(
                {
                    "event": "transcript",
                    "role": role,
                    "content": content,
                    "timestamp": timestamp,
                    "interrupted": interrupted,
                }
            )
        except Exception:
            logger.debug("simulator transcript sink failed", exc_info=True)

    @user_aggregator.event_handler("on_user_turn_stopped")
    async def on_user_turn_stopped(
        _aggregator: Any, _strategy: Any, message: UserTurnStoppedMessage
    ) -> None:
        await send("user", message.content, message.timestamp, False)

    @assistant_aggregator.event_handler("on_assistant_turn_stopped")
    async def on_assistant_turn_stopped(
        _aggregator: Any, message: AssistantTurnStoppedMessage
    ) -> None:
        await send("assistant", message.content, message.timestamp, bool(message.interrupted))
