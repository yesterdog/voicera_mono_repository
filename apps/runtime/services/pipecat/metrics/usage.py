"""Count billable STT/TTS units from Pipecat usage metrics.

Pipecat services report what they consumed in ``MetricsFrame`` s when
``PipelineParams.enable_usage_metrics`` is on:

* TTS: ``TTSUsageMetricsData.value`` = characters sent for synthesis
* STT: ``STTUsageMetricsData.value.audio_seconds`` = audio submitted since the
  last report (a delta; consumers sum it)

Those are the units a provider such as Bodhan bills on (₹ per audio minute for
STT, ₹ per 10,000 input characters for TTS). This observer sums them into the
call's ``CallMetricsWriter``; it never sees or stores the text itself.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

from pipecat.frames.frames import MetricsFrame
from pipecat.metrics.metrics import STTUsageMetricsData, TTSUsageMetricsData
from pipecat.observers.base_observer import BaseObserver, FramePushed

from apps.runtime.services.pipecat.metrics.writer import CallMetricsWriter

# An observer sees a frame once per hop it makes through the pipeline, so the
# same MetricsFrame arrives many times. Remember the last ids to count it once.
_SEEN_LIMIT = 512


class UsageObserver(BaseObserver):
    """Feed STT audio seconds and TTS characters into a ``CallMetricsWriter``."""

    def __init__(self, writer: CallMetricsWriter) -> None:
        super().__init__()
        self._writer = writer
        self._seen: OrderedDict[int, None] = OrderedDict()

    def _first_sight(self, frame_id: int) -> bool:
        if frame_id in self._seen:
            return False
        self._seen[frame_id] = None
        if len(self._seen) > _SEEN_LIMIT:
            self._seen.popitem(last=False)
        return True

    async def on_push_frame(self, data: FramePushed) -> None:
        frame: Any = data.frame
        if not isinstance(frame, MetricsFrame) or not self._first_sight(frame.id):
            return
        for item in frame.data:
            if isinstance(item, TTSUsageMetricsData):
                self._writer.record_usage(
                    "tts", item.processor, item.model, characters=int(item.value)
                )
            elif isinstance(item, STTUsageMetricsData):
                self._writer.record_usage(
                    "stt",
                    item.processor,
                    item.model,
                    audio_seconds=float(item.value.audio_seconds),
                )
