"""STT seconds and TTS characters reach the CallMetricsWriter exactly once."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

from pipecat.frames.frames import MetricsFrame
from pipecat.metrics.metrics import (
    LLMTokenUsage,
    LLMUsageMetricsData,
    STTUsage,
    STTUsageMetricsData,
    TTFBMetricsData,
    TTSUsageMetricsData,
)

from apps.runtime.services.pipecat.metrics.usage import UsageObserver
from apps.runtime.services.pipecat.metrics.writer import CallMetricsWriter, _provider_of


def _writer() -> CallMetricsWriter:
    return CallMetricsWriter(org_id="org-1", call_id="call-1", session_label="s")


def _push(observer: UsageObserver, frame: MetricsFrame) -> None:
    asyncio.run(observer.on_push_frame(SimpleNamespace(frame=frame)))


def test_tts_characters_and_stt_seconds_are_summed_per_processor() -> None:
    writer = _writer()
    observer = UsageObserver(writer)
    tts = "BodhanTTSService#3"
    stt = "BodhanSTTService#2"
    _push(observer, MetricsFrame(data=[TTSUsageMetricsData(processor=tts, model="indic-speak", value=120)]))
    _push(observer, MetricsFrame(data=[TTSUsageMetricsData(processor=tts, model="indic-speak", value=80)]))
    _push(
        observer,
        MetricsFrame(
            data=[
                STTUsageMetricsData(
                    processor=stt, model="indic-transcribe", value=STTUsage(audio_seconds=4.5)
                )
            ]
        ),
    )
    _push(
        observer,
        MetricsFrame(
            data=[
                STTUsageMetricsData(
                    processor=stt, model="indic-transcribe", value=STTUsage(audio_seconds=1.5)
                )
            ]
        ),
    )

    lines = {line["stage"]: line for line in writer.to_dict()["usage"]}
    assert lines["tts"]["characters"] == 200
    assert lines["tts"]["provider"] == "bodhan"
    assert lines["tts"]["model"] == "indic-speak"
    assert lines["tts"]["events"] == 2
    assert lines["stt"]["audio_seconds"] == 6.0
    assert lines["stt"]["model"] == "indic-transcribe"


def test_a_frame_seen_at_every_hop_is_counted_once() -> None:
    writer = _writer()
    observer = UsageObserver(writer)
    frame = MetricsFrame(data=[TTSUsageMetricsData(processor="BodhanTTSService#1", value=50)])
    for _ in range(6):  # the observer sees one frame once per processor hop
        _push(observer, frame)
    assert writer.to_dict()["usage"][0]["characters"] == 50


def test_other_metrics_are_ignored() -> None:
    writer = _writer()
    observer = UsageObserver(writer)
    _push(
        observer,
        MetricsFrame(data=[TTFBMetricsData(processor="BodhanTTSService#1", value=0.3)]),
    )
    assert writer.to_dict()["usage"] == []
    assert not writer.has_content


def _llm_frame(prompt: int, completion: int, total: int | None = None, **extra) -> MetricsFrame:
    return MetricsFrame(
        data=[
            LLMUsageMetricsData(
                processor="OpenAILLMService#4",
                model="gemma-4",
                value=LLMTokenUsage(
                    prompt_tokens=prompt,
                    completion_tokens=completion,
                    total_tokens=prompt + completion if total is None else total,
                    **extra,
                ),
            )
        ]
    )


def test_llm_tokens_are_summed_across_completions_of_one_call() -> None:
    # Pipecat reports one MetricsFrame per completion (the final usage of that
    # request, not a running total), so separate frames are added together.
    writer = _writer()
    observer = UsageObserver(writer)
    _push(observer, _llm_frame(100, 20, cache_read_input_tokens=40))
    _push(observer, _llm_frame(130, 35, reasoning_tokens=5))
    (line,) = writer.to_dict()["usage"]
    assert line["stage"] == "llm"
    assert line["provider"] == "openai"
    assert line["model"] == "gemma-4"
    assert (line["prompt_tokens"], line["completion_tokens"], line["total_tokens"]) == (230, 55, 285)
    assert line["cache_read_input_tokens"] == 40
    assert line["reasoning_tokens"] == 5
    assert line["events"] == 2


def test_an_llm_frame_seen_at_every_hop_is_counted_once() -> None:
    writer = _writer()
    observer = UsageObserver(writer)
    frame = _llm_frame(10, 5)
    for _ in range(6):
        _push(observer, frame)
    assert writer.to_dict()["usage"][0]["total_tokens"] == 15


def test_llm_usage_with_no_tokens_records_nothing() -> None:
    # A provider that reports nothing (or an all-zero placeholder) must stay
    # "not reported" downstream, never become a zero or an estimate.
    writer = _writer()
    observer = UsageObserver(writer)
    _push(observer, _llm_frame(0, 0, 0))
    assert writer.to_dict()["usage"] == []
    assert not writer.has_content


def test_two_stt_services_in_one_call_are_kept_per_processor_and_not_doubled() -> None:
    # Language-switch pools hold several STT services; each counts only audio it
    # was handed, so lines stay separate per processor and sum without overlap.
    writer = _writer()
    observer = UsageObserver(writer)
    for processor, seconds in (("BodhanSTTService#2", 3.0), ("BodhanSTTService#5", 2.0)):
        frame = MetricsFrame(
            data=[
                STTUsageMetricsData(
                    processor=processor, model="indic-transcribe", value=STTUsage(audio_seconds=seconds)
                )
            ]
        )
        _push(observer, frame)
        _push(observer, frame)  # same frame seen again at a later hop
    lines = {line["processor"]: line["audio_seconds"] for line in writer.to_dict()["usage"]}
    assert lines == {"BodhanSTTService#2": 3.0, "BodhanSTTService#5": 2.0}


def test_usage_alone_makes_the_writer_flush() -> None:
    writer = _writer()
    writer.record_usage("tts", "BodhanTTSService#1", "indic-speak", characters=10)
    assert writer.has_content


def test_provider_is_the_class_name_without_its_role_suffix() -> None:
    assert _provider_of("BodhanSTTService#2") == "bodhan"
    assert _provider_of("BodhanTTSService#3") == "bodhan"
    assert _provider_of("") == "unknown"


def test_a_service_without_a_model_name_is_recorded_as_unknown() -> None:
    # Pipecat reports the model its service exposes; some adapters expose none.
    writer = _writer()
    observer = UsageObserver(writer)
    _push(observer, MetricsFrame(data=[TTSUsageMetricsData(processor="BodhanTTSService#3", model=None, value=40)]))
    _push(observer, MetricsFrame(data=[TTSUsageMetricsData(processor="BodhanTTSService#3", model="", value=2)]))
    _push(observer, MetricsFrame(data=[TTSUsageMetricsData(processor="BodhanTTSService#3", model="  ", value=3)]))
    (line,) = writer.to_dict()["usage"]
    assert line["model"] == "unknown"
    assert line["characters"] == 45


def test_the_writer_never_emits_an_invalid_usage_line() -> None:
    # The API rejects negative, non-finite or non-string values; the runtime must
    # not send them, whatever a provider's metrics contain.
    import math

    writer = _writer()
    writer.record_usage("stt", "BodhanSTTService#1", 5, audio_seconds=float("nan"))
    writer.record_usage("stt", "BodhanSTTService#1", 5, audio_seconds=-3.0)  # type: ignore[arg-type]
    writer.record_usage("stt", "BodhanSTTService#1", 5, audio_seconds=float("inf"))  # type: ignore[arg-type]
    writer.record_usage("tts", "BodhanTTSService#2", None, characters=-4)
    writer.record_llm_usage("OpenAILLMService#3", "m", prompt_tokens=-1, completion_tokens=2, total_tokens=2)
    for line in writer.to_dict()["usage"]:
        assert isinstance(line["model"], str) and isinstance(line["processor"], str)
        for key, value in line.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                assert math.isfinite(value) and value >= 0, (key, value)
    stt = next(l for l in writer.to_dict()["usage"] if l["stage"] == "stt")
    assert stt["model"] == "5" and stt["audio_seconds"] == 0.0


def test_a_nan_usage_value_does_not_break_the_observer() -> None:
    writer = _writer()
    observer = UsageObserver(writer)
    frame = MetricsFrame(
        data=[
            STTUsageMetricsData(
                processor="BodhanSTTService#2", model="m", value=STTUsage(audio_seconds=float("nan"))
            )
        ]
    )
    _push(observer, frame)
    assert writer.to_dict()["usage"][0]["audio_seconds"] == 0.0
