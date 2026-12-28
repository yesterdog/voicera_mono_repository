"""``python -m apps.loadtest`` : run, probe, synth, report."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from . import report as rpt
from .config import ConfigError, LoadTestConfig, load_config_file
from .master import prepare, run_load_test
from .probe import ProbeError, probe_pipecat, probe_wire
from .script import ScriptError
from .speech import SpeechError


def _say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _target(ns: argparse.Namespace) -> Optional[str]:
    if ns.url:
        return ns.url
    if ns.base and ns.org and ns.agent:
        from apps.simulator.session import simulator_url
        url = simulator_url(ns.base, ns.org, ns.agent)
        if getattr(ns, "route", "agent") == "agent":
            url = url.replace("/simulator/agent/", "/agent/", 1)
        return url
    return None


def _add_target(p: argparse.ArgumentParser) -> None:
    g = p.add_argument_group("callee")
    g.add_argument("--url", help="wss://host/agent/<org>/<agent> (the browser-call route, open on a normal "
                                 "deployment) or ws(s)://host:7860/simulator/agent/<org>/<agent>")
    g.add_argument("--base", help="runtime base URL, e.g. http://localhost:7860 (with --org and --agent)")
    g.add_argument("--org")
    g.add_argument("--agent")
    g.add_argument("--route", choices=["agent", "simulator"], default="agent",
                   help="with --base: which entrance to dial (default: agent, the browser-call route)")
    g.add_argument("--provider", choices=["vobiz", "plivo"], help="simulator route only: wire format (default: the agent's own, else vobiz)")
    g.add_argument("--token", help="X-Simulator-Token (default: $SIMULATOR_TOKEN)")


def _add_run_options(p: argparse.ArgumentParser) -> None:
    _add_target(p)
    p.add_argument("--config", help="JSON file of settings; command-line options win")
    p.add_argument("--script", help="question file (.txt, .csv or .json)")
    p.add_argument("--language", help="language of the questions (default hi)")
    p.add_argument("--tts-provider", dest="tts_provider", choices=["sarvam", "bodhan"],
                   help="who speaks for the callers (default sarvam; bodhan needs $BODHAN_TTS_API_KEY)")
    p.add_argument("--speaker", help="voice of the callers: a Sarvam speaker (default shubh) or, with bodhan, an IndicSpeak-v2 voice (default: one per language)")
    p.add_argument("--callers", type=int, help="how many callers (default 10)")
    p.add_argument("--ramp-per-sec", type=float, help="new callers started per second (default 1)")
    p.add_argument("--workers", type=int, help="slave processes (default: one per ~100 callers)")
    p.add_argument("--questions-per-call", type=int, help="ask only the first N questions of the script")
    p.add_argument("--shuffle-seed", type=int, help="shuffle the script (same order for every caller)")
    p.add_argument("--think-time", type=float, dest="think_time_s", help="seconds to pause after an answer")
    p.add_argument("--greeting-timeout", type=float, dest="greeting_timeout_s")
    p.add_argument("--answer-timeout", type=float, dest="answer_timeout_s", help="seconds the answer may take to START")
    p.add_argument("--answer-max", type=float, dest="answer_max_s", help="seconds an answer may take to FINISH")
    p.add_argument("--answer-stall", type=float, dest="answer_stall_s",
                   help="the callee sending nothing for this many seconds in the middle of an answer ends the call "
                        "as unresponsive (default 30)")
    p.add_argument("--abort-after-no-answers", type=int, help="end a call after N unanswered questions in a row (0 = never)")
    p.add_argument("--call-duration", type=float, dest="call_duration_s",
                   help="each call lasts about this many seconds: it keeps asking, starting over from the "
                        "first question when the script runs out (default: ask the script once)")
    p.add_argument("--ramp-batch", type=int, dest="ramp_batch",
                   help="start this many callers together at each step; the step is batch / --ramp-per-sec "
                        "seconds (10 callers every 5 s: --ramp-batch 10 --ramp-per-sec 2)")
    p.add_argument("--hang-up-on-time", action="store_true", default=None, dest="hang_up_on_time",
                   help="with --call-duration: hang up exactly then, even in the middle of a question "
                        "(that question is marked 'cut' and not counted)")
    p.add_argument("--max-call", type=float, dest="max_call_s", help="longest a single call may last, seconds")
    p.add_argument("--max-duration", type=float, dest="max_duration_s", help="stop the whole test after this many seconds")
    p.add_argument("--stop-ramp-at-error-rate", type=float, help="stop adding callers when this share of calls failed (0-1)")
    p.add_argument("--sample-rate", type=int, choices=[8000, 16000], help="skip the probe call and use this rate")
    p.add_argument("--out", dest="out_dir", help="where runs are written (default loadtest-runs)")
    p.add_argument("--record", choices=["stereo", "none"], help="record each call as a stereo WAV (default) or not")
    p.add_argument("--max-record-gb", type=float, help="disk budget for all recordings (default 20)")
    p.add_argument("--no-stats", action="store_true", help="do not poll GET /simulator/stats on the callee")
    p.add_argument("--slo-p95-ms", type=float, help="reply latency p95 that counts as healthy (default 4000)")
    p.add_argument("--slo-error-rate", type=float, help="error rate that counts as healthy (default 0.05)")
    p.add_argument("--allow-large", action="store_true", help="allow more than 2000 callers")
    p.add_argument("--cache-dir", help="where caller speech is cached")


_OPTION_FIELDS = ["script", "language", "speaker", "tts_provider", "callers", "ramp_per_sec", "ramp_batch", "hang_up_on_time", "workers", "questions_per_call",
                  "shuffle_seed", "think_time_s", "greeting_timeout_s", "answer_timeout_s", "answer_max_s", "answer_stall_s",
                  "abort_after_no_answers", "call_duration_s", "max_call_s", "max_duration_s", "stop_ramp_at_error_rate",
                  "sample_rate", "out_dir", "record", "max_record_gb", "slo_p95_ms", "slo_error_rate", "cache_dir",
                  "provider"]


def build_config(ns: argparse.Namespace) -> LoadTestConfig:
    data = load_config_file(ns.config) if getattr(ns, "config", None) else {}
    for name in _OPTION_FIELDS:
        value = getattr(ns, name, None)
        if value is not None:
            data[name] = value
    url = _target(ns)
    if url:
        data["url"] = url
    if getattr(ns, "no_stats", False):
        data["stats"] = False
    if getattr(ns, "allow_large", False):
        data["allow_large"] = True
    data["token"] = getattr(ns, "token", None) or os.environ.get("SIMULATOR_TOKEN") or None
    data["sarvam_api_key"] = os.environ.get("SARVAM_API_KEY") or None
    data["bodhan_api_key"] = os.environ.get("BODHAN_TTS_API_KEY") or None
    missing = [k for k in ("url", "script") if not data.get(k)]
    if missing:
        raise ConfigError("missing " + " and ".join(
            "--url (or --base/--org/--agent)" if k == "url" else "--script" for k in missing))
    return LoadTestConfig(**data).validate()


def _print_summary(summary) -> None:
    rep = summary.report
    c, q = rep["calls"], rep["questions"]
    print(f"\nRun written to {summary.run_dir}")
    print(f"  calls: {c['attempted']} started, {c['failed']} failed ({c['by_outcome']})")
    print(f"  questions: {q['asked']} asked, {q['answered']} answered, {q['no_answer']} unanswered")
    lat = q["reply_latency_ms"]
    print(f"  reply latency ms: p50 {lat['p50']}  p95 {lat['p95']}  max {lat['max']}   peak concurrency {rep['peak_concurrency']}")
    print(f"  capacity: {rep['capacity']['verdict']}")
    for w in rep["generator"]["warnings"]:
        print(f"  WARNING: {w}")
    for p in rep["run"].get("worker_problems") or []:
        print(f"  WARNING: {p}")
    print(f"  report: {summary.run_dir / 'report.md'}")
    _write_proof(summary.run_dir)


def _write_proof(run_dir: Path) -> None:
    """Also write proof.html, the one-page report for people, into every run folder.

    It is a separate script (examples/proof_html.py) and is run as one, without a baseline run. To compare with
    a one-call baseline, run the script again with ``--baseline <run folder>``. A failure here never fails the run."""
    script = Path(__file__).resolve().parent / "examples" / "proof_html.py"
    try:
        done = subprocess.run([sys.executable, str(script), str(run_dir)], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  WARNING: proof.html was not written: {e}")
        return
    if done.returncode == 0:
        print(f"  proof: {Path(run_dir) / 'proof.html'}")
    else:
        print(f"  WARNING: proof.html was not written: {(done.stderr or done.stdout).strip()[-200:]}")


async def _run(cfg: LoadTestConfig, dry_run: bool) -> int:
    if dry_run:
        prep = await prepare(cfg, progress=_say)
        _say(f"dry run OK: {cfg.callers} callers x {len(prep.questions)} questions, "
             f"{cfg.worker_count()} worker(s), ramp {cfg.ramp_per_sec}/s, "
             f"full ramp takes {(-(-cfg.callers // cfg.ramp_batch) - 1) * cfg.ramp_batch / cfg.ramp_per_sec:.0f} s")
        return 0
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    hits = {"n": 0}

    def on_signal() -> None:
        hits["n"] += 1
        if hits["n"] == 1:
            _say("\ninterrupted: asking the callers to hang up (press Ctrl-C again to abort now)")
            stop.set()
        else:
            os._exit(130)

    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, on_signal)
    summary = await run_load_test(cfg, progress=_say, stop=stop)
    _print_summary(summary)
    return 0


async def _probe(cfg: LoadTestConfig) -> int:
    token = cfg.token
    if cfg.dialect() == "pipecat":
        wire = await probe_pipecat(cfg.wire_url(), connect_timeout=cfg.connect_timeout_s,
                                   handshake_timeout=cfg.handshake_timeout_s)
        print(json.dumps({"url": cfg.wire_url(), "route": "agent", "codec": wire.codec,
                          "sample_rate": wire.sample_rate, "provider": None,
                          "connect_ms": round(wire.connect_ms, 1),
                          "first_audio_ms": round(wire.handshake_ms, 1)}, indent=1))
        return 0
    wire = await probe_wire(cfg.wire_url(), token, connect_timeout=cfg.connect_timeout_s,
                            handshake_timeout=cfg.handshake_timeout_s)
    print(json.dumps({"url": cfg.wire_url(), "route": "simulator", "codec": wire.codec,
                      "sample_rate": wire.sample_rate,
                      "provider": wire.provider, "connect_ms": round(wire.connect_ms, 1),
                      "handshake_ms": round(wire.handshake_ms, 1)}, indent=1))
    return 0


async def _synth(cfg: LoadTestConfig) -> int:
    await prepare(cfg, progress=_say)
    print(f"speech cache: {cfg.speech_cache_dir()}")
    return 0


def _report(ns: argparse.Namespace) -> int:
    config, run, calls, timeline = rpt.load_run(Path(ns.run_dir))
    if ns.slo_p95_ms is not None:
        config["slo_p95_ms"] = ns.slo_p95_ms
    if ns.slo_error_rate is not None:
        config["slo_error_rate"] = ns.slo_error_rate
    report = rpt.build_report(config, run, calls, timeline)
    rpt.write_report_files(Path(ns.run_dir), report)
    print(rpt.render_markdown(report))
    _write_proof(Path(ns.run_dir))
    return 0


def make_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m apps.loadtest",
                                 description="Load-test one Voicera callee with N simulated callers over WSS.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    run_p = sub.add_parser("run", help="start the load test")
    _add_run_options(run_p)
    run_p.add_argument("--dry-run", action="store_true", help="check everything and prepare speech, make no calls")
    probe_p = sub.add_parser("probe", help="connect once and print the callee's wire format")
    _add_run_options(probe_p)
    synth_p = sub.add_parser("synth", help="prepare (cache) the caller's speech without calling")
    _add_run_options(synth_p)
    rep_p = sub.add_parser("report", help="rebuild the report of a finished run")
    rep_p.add_argument("run_dir")
    rep_p.add_argument("--slo-p95-ms", type=float)
    rep_p.add_argument("--slo-error-rate", type=float)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    ap = make_parser()
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == "report":
            return _report(ns)
        if ns.cmd == "probe":
            return asyncio.run(_probe(_probe_config(ns)))
        cfg = build_config(ns)
        if ns.cmd == "synth":
            return asyncio.run(_synth(cfg))
        return asyncio.run(_run(cfg, ns.dry_run))
    except (ConfigError, ScriptError, SpeechError, ProbeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


def _probe_config(ns: argparse.Namespace) -> LoadTestConfig:
    url = _target(ns)
    if not url:
        raise ConfigError("missing --url (or --base/--org/--agent)")
    return LoadTestConfig(url=url, script="-", provider=ns.provider,
                          token=ns.token or os.environ.get("SIMULATOR_TOKEN") or None).validate()
