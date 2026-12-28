"""Count STT seconds, TTS characters and LLM tokens from Pipecat usage metrics.

Pipecat services report what they consumed in ``MetricsFrame`` s when
``PipelineParams.enable_usage_metrics`` is on:

* TTS: ``TTSUsageMetricsData.value`` = characters sent for synthesis
* STT: ``STTUsageMetricsData.value.audio_seconds`` = audio submitted since the
  last report (a delta; consumers sum it)
* LLM: ``LLMUsageMetricsData.value`` = token counts of ONE completion. Pipecat's
  OpenAI-compatible base service keeps the latest usage chunk of a stream (some
  servers send a cumulative snapshot per chunk) and reports it once after the
  stream ends, in a ``finally`` so a cancelled response is counted too; the
  Anthropic and Google services likewise report once per completion. So each
  frame is that completion's own total and frames are added, never replaced.
  A service that reports no usage emits no frame (or an all-zero one), and
  nothing is recorded for it: "not reported" is not the same as zero.

This observer sums them into the call's ``CallMetricsWriter``; it never sees or
stores the text itself.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Any

from pipecat.frames.frames import MetricsFrame
from pipecat.metrics.metrics import (
    LLMUsageMetricsData,
    STTUsageMetricsData,
    TTSUsageMetricsData,
)
from pipecat.observers.base_observer import BaseObserver, FramePushed

from apps.runtime.services.pipecat.metrics.writer import CallMetricsWriter

# An observer sees a frame once per hop it makes through the pipeline, so the
# same MetricsFrame arrives many times. Remember the last ids to count it once.
_SEEN_LIMIT = 512


class UsageObserver(BaseObserver):
    """Feed STT audio seconds, TTS characters and LLM tokens into a ``CallMetricsWriter``."""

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
            elif isinstance(item, LLMUsageMetricsData):
                tokens = item.value
                if not (
                    tokens.prompt_tokens
                    or tokens.completion_tokens
                    or tokens.total_tokens
                ):
                    continue
                self._writer.record_llm_usage(
                    item.processor,
                    item.model,
                    prompt_tokens=int(tokens.prompt_tokens),
                    completion_tokens=int(tokens.completion_tokens),
                    total_tokens=int(tokens.total_tokens),
                    cache_read_input_tokens=tokens.cache_read_input_tokens,
                    reasoning_tokens=tokens.reasoning_tokens,
                )
