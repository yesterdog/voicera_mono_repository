"""Emit timestamped pipeline events for the simulator/testbot.

Only attached when a test endpoint passes an ``event_callback``; production
calls never construct this observer.
"""

from __future__ import annotations

import time
from typing import Any, Awaitable, Callable, Dict, Set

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

EventCallback = Callable[[Dict[str, Any]], Awaitable[None]]

try:  # pipecat 0.0.98 still has the legacy class; 1.x removed it
    from pipecat.frames.frames import StartInterruptionFrame as _LegacyInterruption
except ImportError:  # pragma: no cover
    _LegacyInterruption = InterruptionFrame

_EVENT_NAMES = (
    (UserStartedSpeakingFrame, "user_started_speaking"),
    (UserStoppedSpeakingFrame, "user_stopped_speaking"),
    (BotStartedSpeakingFrame, "bot_started_speaking"),
    (BotStoppedSpeakingFrame, "bot_stopped_speaking"),
    (TTSStartedFrame, "tts_started"),
    (TTSStoppedFrame, "tts_stopped"),
    (InterruptionFrame, "interruption"),
    (_LegacyInterruption, "interruption"),
)


class TestEventObserver(BaseObserver):
    """Forwards key frames to ``callback`` as ``{event: "bot_event", ...}`` dicts.

    ``t_ms`` is server-monotonic milliseconds since the observer was created, so
    the testbot can align it with its own clock via the ``test_start`` handshake.
    """

    __test__ = False  # not a pytest class

    def __init__(self, callback: EventCallback):
        super().__init__()
        self._callback = callback
        self._t0 = time.monotonic()
        self._seen: Set[int] = set()  # an observer sees each frame once per hop

    async def _emit(self, name: str, **extra: Any) -> None:
        payload = {
            "event": "bot_event",
            "name": name,
            "t_ms": round((time.monotonic() - self._t0) * 1000, 1),
            **extra,
        }
        try:
            await self._callback(payload)
        except Exception:
            pass  # telemetry must never break the call

    async def on_push_frame(self, data: FramePushed):
        frame = data.frame
        if frame.id in self._seen:
            return

        if isinstance(frame, TranscriptionFrame) and not isinstance(
            frame, InterimTranscriptionFrame
        ):
            self._seen.add(frame.id)
            await self._emit("user_transcript", text=getattr(frame, "text", ""))
            return

        for frame_type, name in _EVENT_NAMES:
            if isinstance(frame, frame_type):
                self._seen.add(frame.id)
                await self._emit(name)
                return
