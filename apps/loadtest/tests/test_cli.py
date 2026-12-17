import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from apps.loadtest import cli
from apps.loadtest.config import ConfigError
from apps.loadtest.script import load_script
from apps.loadtest.speech import SpeechCache
from apps.simulator import audio

from .helpers import run, threaded_mock

REPO = Path(__file__).resolve().parents[3]
QUESTIONS = "\n".join(f"question number {i}" for i in range(3))
URL = "ws://127.0.0.1:7860/simulator/agent/o/a"


def parse(*argv):
    return cli.make_parser().parse_args(["run", *argv])


@pytest.fixture
def script(tmp_path):
    f = tmp_path / "q.txt"
    f.write_text(QUESTIONS, encoding="utf-8")
    return f


@pytest.fixture
def seeded_cache(tmp_path, script):
    """Caller speech already cached, so the CLI needs no speech key."""
    async def synth(text, language, sr):
        return audio.tone(300 + 10 * len(text), sr)

    cache_dir = tmp_path / "speech"
    run(SpeechCache(cache_dir, "shubh", synth).ensure(load_script(str(script)), 8000))
    return cache_dir


def test_command_line_options_override_the_settings_file(tmp_path, script, monkeypatch):
    monkeypatch.delenv("SIMULATOR_TOKEN", raising=False)
    f = tmp_path / "s.json"
    f.write_text(json.dumps({"callers": 5, "ramp_per_sec": 2, "language": "mr"}))
    cfg = cli.build_config(parse("--url", URL, "--script", str(script), "--config", str(f), "--callers", "9"))
    assert (cfg.callers, cfg.ramp_per_sec, cfg.language) == (9, 2, "mr")


def test_the_callee_can_be_given_as_base_org_and_agent(script):
    cfg = cli.build_config(parse("--base", "https://voice.example.com", "--org", "o1", "--agent", "a1",
                                 "--script", str(script)))
    assert cfg.url == "wss://voice.example.com/agent/o1/a1"          # the browser-call route is the default
    cfg = cli.build_config(parse("--base", "https://voice.example.com", "--org", "o1", "--agent", "a1",
                                 "--route", "simulator", "--script", str(script)))
    assert cfg.url == "wss://voice.example.com/simulator/agent/o1/a1"


def test_secrets_come_from_the_environment_only(script, monkeypatch):
    monkeypatch.setenv("SIMULATOR_TOKEN", "tok")
    monkeypatch.setenv("SARVAM_API_KEY", "key")
    cfg = cli.build_config(parse("--url", URL, "--script", str(script)))
    assert (cfg.token, cfg.sarvam_api_key) == ("tok", "key")
    assert "tok" not in repr(cfg) and "key" not in repr(cfg)


def test_switches_map_to_settings(script):
    cfg = cli.build_config(parse("--url", URL, "--script", str(script), "--no-stats", "--record", "none",
                                 "--stop-ramp-at-error-rate", "0.4", "--provider", "plivo", "--workers", "2",
                                 "--callers", "6", "--abort-after-no-answers", "0"))
    assert (cfg.stats, cfg.record, cfg.stop_ramp_at_error_rate, cfg.provider) == (False, "none", 0.4, "plivo")
    assert cfg.abort_after_no_answers == 0


@pytest.mark.parametrize("argv,fragment", [
    (["--script", "q.txt"], "--url"),
    (["--url", URL], "--script"),
    (["--url", URL, "--script", "q.txt", "--callers", "0"], "at least 1"),
])
def test_missing_or_bad_options_are_explained(argv, fragment):
    with pytest.raises(ConfigError, match=fragment):
        cli.build_config(parse(*argv))


def test_main_returns_2_with_a_message_instead_of_a_traceback(capsys):
    assert cli.main(["run", "--url", URL]) == 2
    assert "error: missing --script" in capsys.readouterr().err
    assert cli.main(["run", "--url", URL, "--script", "/nope/q.txt"]) == 2
    assert "cannot read" in capsys.readouterr().err


def test_probe_prints_the_callee_wire_format(capsys):
    with threaded_mock(wire="l16") as mock:
        assert cli.main(["probe", "--url", mock.url]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["codec"], out["sample_rate"], out["provider"]) == ("l16", 16000, "vobiz")


def test_probe_failure_is_a_clear_exit_code(capsys):
    assert cli.main(["probe", "--url", "ws://127.0.0.1:9/simulator/agent/o/a"]) == 2
    assert "cannot connect" in capsys.readouterr().err


def test_dry_run_checks_everything_and_makes_no_calls(script, seeded_cache, capsys, tmp_path):
    with threaded_mock() as mock:
        code = cli.main(["run", "--url", mock.url, "--script", str(script), "--callers", "4",
                         "--cache-dir", str(seeded_cache), "--out", str(tmp_path / "out"), "--dry-run"])
        total = mock.total
    err = capsys.readouterr().err
    assert code == 0 and total == 1                      # only the probe connected
    assert "dry run OK: 4 callers x 3 questions" in err and "3 reused from the cache" in err
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").glob("run-*"))


def test_a_full_run_from_the_command_line(script, seeded_cache, tmp_path):
    with threaded_mock(answer_ms=300) as mock:
        env = dict(os.environ, PYTHONPATH=str(REPO))
        env.pop("SIMULATOR_TOKEN", None)
        proc = subprocess.run(
            [sys.executable, "-m", "apps.loadtest", "run", "--url", mock.url, "--script", str(script),
             "--callers", "3", "--workers", "1", "--ramp-per-sec", "3", "--think-time", "0.05",
             "--cache-dir", str(seeded_cache), "--out", str(tmp_path / "out"), "--no-stats"],
            cwd=REPO, env=env, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert "Run written to" in proc.stdout and "capacity:" in proc.stdout
    run_dir = next((tmp_path / "out").glob("run-*"))
    report = json.loads((run_dir / "report.json").read_text())
    assert report["calls"]["by_outcome"] == {"completed": 3}


def test_report_command_rebuilds_a_finished_run(script, seeded_cache, tmp_path, capsys):
    with threaded_mock(answer_ms=300) as mock:
        from apps.loadtest import LoadTestConfig
        from apps.loadtest.master import run_load_test
        cfg = LoadTestConfig(url=mock.url, script=str(script), callers=2, workers=1, ramp_per_sec=4,
                             think_time_s=0.05, answer_settle_s=0.1, stats=False, out_dir=str(tmp_path / "out"),
                             cache_dir=str(seeded_cache), sample_rate=8000)
        summary = run(run_load_test(cfg))
    capsys.readouterr()
    assert cli.main(["report", str(summary.run_dir), "--slo-p95-ms", "1"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Load test") and "SLO: reply latency p95 <= 1.0 ms" in out


def test_call_duration_is_a_command_line_option(script):
    cfg = cli.build_config(parse("--url", URL, "--script", str(script), "--call-duration", "120"))
    assert cfg.call_duration_s == 120
    assert cli.build_config(parse("--url", URL, "--script", str(script))).call_duration_s is None
