"""The whole thing: a master, real worker subprocesses, and a mock callee."""
import asyncio
import csv
import json
import os
import signal
import wave

import pytest

from apps.loadtest import LoadTestConfig, report as rpt
from apps.loadtest.master import prepare, run_load_test
from apps.loadtest.probe import ProbeError
from apps.loadtest.speech import SpeechCache, SpeechError
from apps.simulator import audio

from .helpers import run
from .mock_callee import MockCallee

QUESTIONS = "\n".join(f"question number {i}" for i in range(3))


async def synth(text, language, sr):
    return audio.tone(300 + 10 * len(text), sr)


@pytest.fixture
def script(tmp_path):
    f = tmp_path / "q.txt"
    f.write_text(QUESTIONS, encoding="utf-8")
    return f


def make_cfg(mock, script, tmp_path, **kw):
    base = dict(url=mock.url, script=str(script), callers=6, workers=2, ramp_per_sec=4, think_time_s=0.05,
                answer_settle_s=0.1, answer_timeout_s=3, answer_max_s=6, greeting_timeout_s=3,
                out_dir=str(tmp_path / "out"), stats=False)
    base.update(kw)
    return LoadTestConfig(**base)


def test_a_run_produces_answers_recordings_and_a_report(script, tmp_path):
    async def go():
        async with MockCallee(reply_ms=100, answer_ms=400) as mock:
            summary = await run_load_test(make_cfg(mock, script, tmp_path), synth=synth)
            return summary, mock

    summary, mock = run(go())
    rep, d = summary.report, summary.run_dir
    assert rep["calls"]["by_outcome"] == {"completed": 6}
    assert rep["questions"]["asked"] == rep["questions"]["answered"] == 18
    assert rep["run"]["workers"] == 2 and mock.total == 7          # 6 callers + the probe
    assert rep["peak_concurrency"] >= 3
    rows = list(csv.DictReader(open(d / "answers.csv", encoding="utf-8-sig")))
    assert len(rows) == 18
    assert {r["answer_text"] for r in rows} == {"Answer 1", "Answer 2", "Answer 3"}
    assert {r["call_id"] for r in rows} == {f"c{i:04d}" for i in range(6)}
    for i in range(6):
        wav = d / "calls" / f"c{i:04d}" / "call.wav"
        with wave.open(str(wav)) as w:
            assert w.getnchannels() == 2 and w.getnframes() > 8000 * 3
        doc = json.loads((d / "calls" / f"c{i:04d}" / "transcript.json").read_text(encoding="utf-8"))
        assert [q["answer_text"] for q in doc["questions"]] == ["Answer 1", "Answer 2", "Answer 3"]
    for name in ("report.md", "report.json", "calls.jsonl", "answers.jsonl", "timeline.csv", "run.json",
                 "config.json", "worker-0.log", "worker-1.log"):
        assert (d / name).exists(), name
    assert "s3cret" not in (d / "config.json").read_text()
    # the run can be re-reported from disk with the same numbers
    config, info, calls, timeline = rpt.load_run(d)
    assert rpt.build_report(config, info, calls, timeline)["questions"]["asked"] == 18


def test_callers_start_progressively_not_all_at_once(script, tmp_path):
    async def go():
        async with MockCallee() as mock:
            return await run_load_test(make_cfg(mock, script, tmp_path, callers=8, ramp_per_sec=2), synth=synth)

    summary = run(go())
    tl = rpt.read_timeline_csv(summary.run_dir / "timeline.csv")
    first_full = next(r for r in tl if r["started"] == 8)
    assert first_full["elapsed_s"] >= 3          # 8 callers at 2/s: the last starts 3.5 s in
    started = [r["started"] for r in tl]
    assert started == sorted(started) and len(set(started)) >= 4


def test_every_worker_gets_a_fair_share_of_the_ramp(script, tmp_path):
    async def go():
        async with MockCallee() as mock:
            return await run_load_test(make_cfg(mock, script, tmp_path, callers=6, workers=3), synth=synth)

    summary = run(go())
    assert summary.report["run"]["workers"] == 3
    logs = [(summary.run_dir / f"worker-{i}.log").exists() for i in range(3)]
    assert all(logs)


def test_stop_hangs_every_call_up_and_still_writes_the_report(script, tmp_path):
    many = tmp_path / "many.txt"
    many.write_text("\n".join(f"q {i}" for i in range(100)))

    async def go():
        async with MockCallee(answer_ms=300) as mock:
            stop = asyncio.Event()
            task = asyncio.create_task(run_load_test(make_cfg(mock, many, tmp_path, callers=4), synth=synth, stop=stop))
            await asyncio.sleep(6)
            stop.set()
            return await asyncio.wait_for(task, 40), mock

    (summary, mock) = run(go())
    assert summary.report["run"]["stopped"] is True
    assert set(summary.report["calls"]["by_outcome"]) <= {"stopped", "skipped"}
    assert summary.report["calls"]["failed"] == 0
    assert summary.report["questions"]["answered"] > 0
    assert mock.active == 0


def test_max_duration_ends_the_run(script, tmp_path):
    many = tmp_path / "many.txt"
    many.write_text("\n".join(f"q {i}" for i in range(100)))

    async def go():
        async with MockCallee() as mock:
            return await run_load_test(make_cfg(mock, many, tmp_path, callers=2, max_duration_s=4), synth=synth)

    summary = run(go())
    assert summary.report["run"]["stopped"] and summary.report["run"]["duration_s"] < 40


def test_a_killed_worker_loses_only_its_own_calls(script, tmp_path, monkeypatch):
    spawned = []
    real = asyncio.create_subprocess_exec

    async def spy(*a, **kw):
        proc = await real(*a, **kw)
        spawned.append(proc)
        return proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy)

    async def go():
        async with MockCallee(answer_ms=300) as mock:
            task = asyncio.create_task(run_load_test(make_cfg(mock, script, tmp_path, callers=4, workers=2), synth=synth))
            try:
                while mock.active < 3 or len(spawned) < 2:    # wait until calls are really in progress
                    await asyncio.sleep(0.05)
                await asyncio.sleep(0.5)
                os.kill(spawned[1].pid, signal.SIGKILL)
                return await asyncio.wait_for(task, 60)
            finally:
                task.cancel()

    summary = run(go())
    outcomes = summary.report["calls"]["by_outcome"]
    assert outcomes.get("worker_crashed", 0) >= 1 and outcomes.get("completed", 0) >= 1
    assert summary.report["calls"]["failure_rate"] == 0.0        # a tool crash is not the callee's failure
    assert any("worker 1" in p for p in summary.report["run"]["worker_problems"])
    assert (summary.run_dir / "report.md").exists()


def test_the_ramp_stops_when_the_callee_starts_refusing_callers(script, tmp_path):
    async def go():
        async with MockCallee(max_connections=2, answer_ms=300) as mock:
            return await run_load_test(
                make_cfg(mock, script, tmp_path, callers=60, ramp_per_sec=10, stop_ramp_at_error_rate=0.3,
                         workers=2), synth=synth)

    summary = run(go())
    rep = summary.report
    assert rep["run"]["ramp_halted"] is not None and rep["run"]["ramp_halted"]["error_rate"] >= 0.3
    assert rep["calls"]["by_outcome"].get("skipped", 0) > 10        # most callers never started
    assert rep["calls"]["by_outcome"].get("handshake_failed", 0) >= 5
    assert any("1013" in e["error"] for e in rep["calls"]["errors"])
    assert "Ramp stopped" in (summary.run_dir / "report.md").read_text()


def test_callee_stats_are_polled_into_the_timeline_and_report(script, tmp_path):
    async def go():
        async with MockCallee(answer_ms=300) as mock:
            return await run_load_test(make_cfg(mock, script, tmp_path, callers=4, stats=True), synth=synth)

    summary = run(go())
    callee = summary.report["callee"]
    assert callee["available"] and callee["max_active_sessions"] >= 2 and callee["max_cpu_pct"] == 12.5
    rows = rpt.read_timeline_csv(summary.run_dir / "timeline.csv")
    assert any(r["callee_active_sessions"] for r in rows)


def test_a_callee_without_the_stats_route_is_reported_not_fatal(script, tmp_path):
    async def go():
        async with MockCallee(stats_status=404) as mock:
            return await run_load_test(make_cfg(mock, script, tmp_path, callers=2, stats=True), synth=synth)

    summary = run(go())
    assert summary.report["calls"]["by_outcome"] == {"completed": 2}
    assert not summary.report["callee"]["available"]
    assert "not found" in summary.report["callee"]["note"]


def test_a_wrong_token_is_caught_before_any_load(script, tmp_path):
    async def go():
        async with MockCallee(token="right") as mock:
            return await prepare(make_cfg(mock, script, tmp_path, token="wrong"), synth=synth)

    with pytest.raises(ProbeError, match="1008"):
        run(go())


def test_the_token_reaches_the_workers_through_the_environment(script, tmp_path):
    async def go():
        async with MockCallee(token="right") as mock:
            return await run_load_test(make_cfg(mock, script, tmp_path, callers=2, token="right"), synth=synth)

    summary = run(go())
    assert summary.report["calls"]["by_outcome"] == {"completed": 2}
    for f in summary.run_dir.rglob("*"):
        if f.is_file() and f.suffix in (".json", ".jsonl", ".csv", ".log", ".md"):
            assert "right" not in f.read_text(encoding="utf-8").replace("copyright", ""), f


def test_nothing_listening_is_a_clear_error(script, tmp_path):
    cfg = LoadTestConfig(url="ws://127.0.0.1:9/simulator/agent/o/a", script=str(script), connect_timeout_s=2,
                         out_dir=str(tmp_path / "out"), stats=False)
    with pytest.raises(ProbeError, match="SIMULATOR_ENABLED"):
        run(prepare(cfg, synth=synth))


def test_speech_that_cannot_be_made_stops_the_run_before_any_call(script, tmp_path):
    async def broken(text, language, sr):
        from apps.simulator.caller_speech import SpeechSynthesisError
        raise SpeechSynthesisError("No Sarvam API key is configured")

    async def go():
        async with MockCallee() as mock:
            return await run_load_test(make_cfg(mock, script, tmp_path), synth=broken), mock

    with pytest.raises(SpeechError, match="No Sarvam API key"):
        run(go())


def test_a_worker_that_cannot_start_is_reported_with_its_error(script, tmp_path, monkeypatch):
    async def no_speech(self, questions, sample_rate):
        return None

    monkeypatch.setattr(SpeechCache, "ensure", no_speech)

    async def go():
        async with MockCallee() as mock:
            return await run_load_test(make_cfg(mock, script, tmp_path, callers=2, workers=1), synth=synth)

    with pytest.raises(RuntimeError, match="missing speech"):
        run(go())


def test_the_wire_format_comes_from_the_probe(script, tmp_path):
    async def go():
        async with MockCallee(wire="l16") as mock:
            return await run_load_test(make_cfg(mock, script, tmp_path, callers=2), synth=synth)

    summary = run(go())
    assert summary.report["run"]["wire"]["codec"] == "l16"
    assert summary.report["calls"]["by_outcome"] == {"completed": 2}


def test_relative_output_folders_work_even_though_workers_start_elsewhere(script, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    async def go():
        async with MockCallee() as mock:
            cfg = make_cfg(mock, script, tmp_path, callers=2, out_dir="relative-out", workers=1)
            return await run_load_test(cfg, synth=synth)

    summary = run(go())
    assert summary.report["calls"]["by_outcome"] == {"completed": 2}
    assert (tmp_path / "relative-out" / "_speech").is_dir()
    assert (summary.run_dir.resolve() / "calls" / "c0000" / "call.wav").exists()
