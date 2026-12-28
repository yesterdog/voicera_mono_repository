"""Buffer Pipecat pipeline metrics and PUT them to the CallMetrics collection at call end."""

from __future__ import annotations

import math
from typing import Any, Literal

from loguru import logger

from apps.runtime.services.backend import backend_client

ProcessorStage = Literal["stt", "llm", "tts"]


def _model_to_dict(value: Any) -> Any:
    if value is None:
        return None
    if hasattr(value, "model_dump"):
        return value.model_dump()
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        return {k: _model_to_dict(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_model_to_dict(v) for v in value]
    return value


_NAME_SUFFIXES = (
    "STTService",
    "TTSService",
    "LLMService",
    "STT",
    "TTS",
    "LLM",
    "Service",
)


def _provider_of(processor: str) -> str:
    """``BodhanTTSService#3`` -> ``bodhan``; the class name minus its role suffix."""
    base = (processor or "").split("#", 1)[0]
    for suffix in _NAME_SUFFIXES:
        if base.endswith(suffix) and len(base) > len(suffix):
            base = base[: -len(suffix)]
            break
    return base.lower() or "unknown"


def _model_of(model: Any) -> str:
    """A service that exposes no model name (Pipecat passes ``None`` or "") is "unknown"."""
    return str(model if model is not None else "").strip() or "unknown"


# The API rejects usage lines with negative or non-finite numbers (422), which
# would lose the whole call's metrics; never send one.
def _count(value: Any) -> int:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0
    return int(number) if math.isfinite(number) and number > 0 else 0


def _seconds(value: Any) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    return number if math.isfinite(number) and number > 0 else 0.0


class CallMetricsWriter:
    """Accumulate pipeline metrics in memory and persist once when the call ends."""

    def __init__(
        self,
        *,
        org_id: str,
        call_id: str,
        session_label: str,
        processor_stages: dict[str, ProcessorStage] | None = None,
    ) -> None:
        self._org_id = org_id
        self._call_id = call_id
        self._session_label = session_label
        # Pipeline role map: FrameProcessor.name → stage. Prefer this over
        # guessing from class-name substrings (OrpheusTTS contains "STT").
        self._processor_stages = dict(processor_stages or {})
        self._flushed = False
        self._transport: dict[str, Any] | None = None
        self._turns: list[dict[str, Any]] = []
        self._latencies: dict[str, Any] = {
            "first_bot_speech_secs": None,
            "user_to_bot_secs": [],
            "breakdowns": [],
        }
        # Usage units (audio seconds, characters, tokens), summed per
        # (stage, processor, model).
        self._usage: dict[tuple[str, str, str | None], dict[str, Any]] = {}

    @property
    def call_id(self) -> str:
        return self._call_id

    def record_transport_report(self, report: Any) -> None:
        self._transport = {
            "start_time": report.start_time,
            "bot_connected_secs": report.bot_connected_secs,
            "client_connected_secs": report.client_connected_secs,
        }

    def record_turn_started(self, turn_number: int) -> None:
        self._turns.append({"turn_number": turn_number, "started": True})

    def record_turn_ended(
        self,
        turn_number: int,
        duration: float,
        was_interrupted: bool,
    ) -> None:
        self._turns.append(
            {
                "turn_number": turn_number,
                "duration_secs": duration,
                "was_interrupted": was_interrupted,
            }
        )

    def record_user_bot_latency(self, latency_seconds: float) -> None:
        self._latencies["user_to_bot_secs"].append(latency_seconds)

    def record_first_bot_speech_latency(self, latency_seconds: float) -> None:
        self._latencies["first_bot_speech_secs"] = latency_seconds

    def record_latency_breakdown(self, breakdown: Any) -> None:
        payload = _model_to_dict(breakdown)
        if isinstance(payload, dict) and self._processor_stages:
            for entry in payload.get("ttfb") or []:
                if not isinstance(entry, dict):
                    continue
                stage = self._processor_stages.get(entry.get("processor") or "")
                if stage:
                    entry["stage"] = stage
        self._latencies["breakdowns"].append(payload)

    def record_usage(
        self,
        stage: ProcessorStage,
        processor: str,
        model: str | None,
        *,
        characters: int = 0,
        audio_seconds: float = 0.0,
    ) -> None:
        """Add usage units: TTS ``characters`` or STT ``audio_seconds``."""
        model = _model_of(model)
        processor = str(processor or "")
        line = self._usage.setdefault(
            (stage, processor, model),
            {
                "stage": stage,
                "processor": processor,
                "provider": _provider_of(processor),
                "model": model,
                "characters": 0,
                "audio_seconds": 0.0,
                "events": 0,
            },
        )
        line["characters"] += _count(characters)
        line["audio_seconds"] += _seconds(audio_seconds)
        line["events"] += 1

    def record_llm_usage(
        self,
        processor: str,
        model: str | None,
        *,
        prompt_tokens: int,
        completion_tokens: int,
        total_tokens: int,
        cache_read_input_tokens: int | None = None,
        reasoning_tokens: int | None = None,
    ) -> None:
        """Add the tokens of one LLM completion.

        Each call is one completion's own usage (Pipecat reports a completion's
        final figures once, not a running total), so calls are simply added.
        ``cache_read_input_tokens`` and ``reasoning_tokens`` are breakdowns that
        stay ``None`` on the line until a provider reports them.
        """
        model = _model_of(model)
        processor = str(processor or "")
        line = self._usage.setdefault(
            ("llm", processor, model),
            {
                "stage": "llm",
                "processor": processor,
                "provider": _provider_of(processor),
                "model": model,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cache_read_input_tokens": None,
                "reasoning_tokens": None,
                "events": 0,
            },
        )
        line["prompt_tokens"] += _count(prompt_tokens)
        line["completion_tokens"] += _count(completion_tokens)
        line["total_tokens"] += _count(total_tokens)
        for key, value in (
            ("cache_read_input_tokens", cache_read_input_tokens),
            ("reasoning_tokens", reasoning_tokens),
        ):
            if value is not None:
                line[key] = (line[key] or 0) + _count(value)
        line["events"] += 1

    def _build_summary(self) -> dict[str, Any]:
        completed_turns = [turn for turn in self._turns if "duration_secs" in turn]
        user_latencies = self._latencies["user_to_bot_secs"]

        summary: dict[str, Any] = {
            "turn_count": len(completed_turns),
            "interrupted_turn_count": sum(
                1 for turn in completed_turns if turn.get("was_interrupted")
            ),
        }

        if user_latencies:
            summary["user_bot_latency_avg_secs"] = sum(user_latencies) / len(
                user_latencies
            )
            summary["user_bot_latency_min_secs"] = min(user_latencies)
            summary["user_bot_latency_max_secs"] = max(user_latencies)

        return summary

    def to_dict(self) -> dict[str, Any]:
        return {
            "summary": self._build_summary(),
            "transport": self._transport,
            "turns": self._turns,
            "latencies": self._latencies,
            "usage": list(self._usage.values()),
        }

    @property
    def has_content(self) -> bool:
        return bool(
            self._transport
            or self._turns
            or self._latencies["user_to_bot_secs"]
            or self._latencies["first_bot_speech_secs"] is not None
            or self._latencies["breakdowns"]
            or self._usage
        )

    async def flush(self) -> None:
        """PUT aggregated metrics to the CallMetrics collection (once per call)."""
        if self._flushed or not self._call_id:
            return

        self._flushed = True
        if not self.has_content:
            logger.debug(
                "Skipping metrics flush — no metrics collected call_id={}",
                self._call_id,
            )
            return

        try:
            await backend_client.upsert_call_metrics(
                self._call_id,
                self._org_id,
                self.to_dict(),
            )
            logger.info("Persisted call metrics call_id={}", self._call_id)
        except Exception:
            logger.warning(
                "Failed to persist call metrics call_id={}",
                self._call_id,
                exc_info=True,
            )
