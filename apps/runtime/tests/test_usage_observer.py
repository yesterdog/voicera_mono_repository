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
        MetricsFrame(
            data=[
                TTFBMetricsData(processor="BodhanTTSService#1", value=0.3),
                LLMUsageMetricsData(
                    processor="OpenAILLMService#4",
                    value=LLMTokenUsage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
                ),
            ]
        ),
    )
    assert writer.to_dict()["usage"] == []
    assert not writer.has_content


def test_usage_alone_makes_the_writer_flush() -> None:
    writer = _writer()
    writer.record_usage("tts", "BodhanTTSService#1", "indic-speak", characters=10)
    assert writer.has_content


def test_provider_is_the_class_name_without_its_role_suffix() -> None:
    assert _provider_of("BodhanSTTService#2") == "bodhan"
    assert _provider_of("BodhanTTSService#3") == "bodhan"
    assert _provider_of("") == "unknown"
