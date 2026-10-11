"""``event_sink`` plumbing: run_telephony_bot -> run_pipeline -> test hooks."""

from __future__ import annotations

import importlib
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from apps.runtime.services.pipecat import pipeline as pipeline_mod


@pytest.fixture
def stubbed_pipeline(monkeypatch):
    llm = SimpleNamespace(services=[])
    components = SimpleNamespace(
        worker=MagicMock(name="worker"),
        user_aggregator=MagicMock(name="user_agg"),
        assistant_aggregator=MagicMock(name="asst_agg"),
        transcript_writer=None,
        metrics_writer=None,
        llm=llm,
    )
    monkeypatch.setattr(pipeline_mod, "build_pipeline_components", lambda **_: components)
    monkeypatch.setattr(pipeline_mod, "register_all_handlers", lambda *a, **k: None)
    monkeypatch.setattr(pipeline_mod, "run_with_lifecycle", AsyncMock())
    monkeypatch.setattr(pipeline_mod, "hold_from_behaviour", lambda *a, **k: None)
    spies = SimpleNamespace(
        events=MagicMock(name="register_simulator_events"),
        transcripts=MagicMock(name="register_simulator_transcripts"),
    )
    monkeypatch.setattr(pipeline_mod, "register_simulator_events", spies.events)
    monkeypatch.setattr(pipeline_mod, "register_simulator_transcripts", spies.transcripts)
    return components, spies


def _stt_tts_llm(llm):
    svc = SimpleNamespace(services=[])
    return svc, svc, llm


async def _run(components, sink):
    stt, tts, llm = _stt_tts_llm(components.llm)
    await pipeline_mod.run_pipeline(
        websocket=MagicMock(),
        org_id="org1",
        agent={"agent_id": "a1", "config": {}},
        serializer=MagicMock(),
        sample_rate=8000,
        stt=stt,
        tts=tts,
        llm=llm,
        event_sink=sink,
    )


@pytest.mark.asyncio
async def test_sink_registers_event_and_transcript_hooks(stubbed_pipeline):
    components, spies = stubbed_pipeline

    async def sink(_p): ...

    await _run(components, sink)
    spies.events.assert_called_once_with(components.worker, sink)
    spies.transcripts.assert_called_once_with(
        components.user_aggregator, components.assistant_aggregator, sink
    )


@pytest.mark.asyncio
async def test_no_sink_means_no_test_hooks(stubbed_pipeline):
    components, spies = stubbed_pipeline
    await _run(components, None)
    spies.events.assert_not_called()
    spies.transcripts.assert_not_called()


@pytest.mark.asyncio
async def test_run_telephony_bot_forwards_event_sink(monkeypatch):
    """conftest replaces ``runners`` with a mock; load the real module for this test."""
    monkeypatch.delitem(sys.modules, "apps.runtime.services.pipecat.runners")
    runners = importlib.import_module("apps.runtime.services.pipecat.runners")
    run_pipeline = AsyncMock()
    monkeypatch.setattr(runners, "run_pipeline", run_pipeline)
    monkeypatch.setattr(runners, "create_frame_serializer", lambda *a, **k: MagicMock())
    monkeypatch.setattr(runners, "get_pipeline_rate_resolver", lambda _p: None)

    async def sink(_p): ...

    await runners.run_telephony_bot(
        MagicMock(),
        org_id="org1",
        provider="vobiz",
        stream_sid="s",
        call_sid="c",
        call_id=None,
        agent={"agent_id": "a1"},
        sample_rate=8000,
        event_sink=sink,
    )
    assert run_pipeline.await_args.kwargs["event_sink"] is sink

    run_pipeline.reset_mock()
    await runners.run_telephony_bot(
        MagicMock(), org_id="org1", provider="vobiz", stream_sid="s", call_sid="c",
        call_id=None, agent={"agent_id": "a1"}, sample_rate=8000,
    )
    assert run_pipeline.await_args.kwargs["event_sink"] is None
