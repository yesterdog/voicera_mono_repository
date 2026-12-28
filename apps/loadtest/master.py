"""The master: prepares the run, starts the slave workers, merges what they report.

    from apps.loadtest import LoadTestConfig, run_load_test
    summary = asyncio.run(run_load_test(LoadTestConfig(url=..., script="questions.csv", callers=50)))
    print(summary.report["capacity"]["verdict"])

The master never makes a call itself. It probes the callee once (to learn the wire format),
synthesises the question audio once, then splits the callers across worker processes. Callers
start progressively (``ramp_per_sec``), and every worker reports over a pipe as JSON lines.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Deque, Dict, List, Optional

import httpx

from apps.simulator.metrics import percentile

from . import report as rpt
from .config import LoadTestConfig
from .pipecat_wire import PIPECAT
from .probe import Wire, probe_pipecat, probe_wire
from .script import Question, load_script
from .speech import BodhanSynth, SarvamSynth, SpeechCache, SynthFn

REPO_ROOT = Path(__file__).resolve().parents[2]
READY_TIMEOUT_S = 120.0
STOP_GRACE_S = 30.0
MIN_CALLS_TO_JUDGE_RAMP = 10
Progress = Callable[[str], None]


@dataclass
class Prepared:
    cfg: LoadTestConfig
    questions: List[Question]
    wire: Wire
    token: Optional[str]


@dataclass
class RunSummary:
    run_dir: Path
    report: Dict[str, Any]


@dataclass
class _Worker:
    id: int
    callers: List[Dict[str, Any]]
    proc: Optional[asyncio.subprocess.Process] = None
    ready: asyncio.Event = field(default_factory=asyncio.Event)
    done: bool = False
    stderr_tail: Deque[str] = field(default_factory=lambda: deque(maxlen=20))
    lag_ms: float = 0.0
    cpu_pct: float = 0.0


def _codec_for(sample_rate: int, provider: Optional[str], dialect: str = "simulator") -> str:
    if dialect == "pipecat":
        return PIPECAT
    return "l16" if sample_rate == 16000 and provider != "plivo" else "mulaw"


async def prepare(cfg: LoadTestConfig, *, synth: Optional[SynthFn] = None,
                  progress: Optional[Progress] = None) -> Prepared:
    """Everything that can fail before any load is generated: settings, script, reachability, speech."""
    say = progress or (lambda _m: None)
    cfg.validate()
    token = cfg.token or os.environ.get("SIMULATOR_TOKEN") or None
    questions = load_script(cfg.script, cfg.language, limit=cfg.questions_per_call, shuffle_seed=cfg.shuffle_seed)
    say(f"script: {len(questions)} questions ({len({q.key() for q in questions})} distinct)")
    if cfg.sample_rate:
        wire = Wire(_codec_for(cfg.sample_rate, cfg.provider, cfg.dialect()), cfg.sample_rate, cfg.provider, 0.0, 0.0)
    elif cfg.dialect() == "pipecat":
        wire = await probe_pipecat(cfg.wire_url(), connect_timeout=cfg.connect_timeout_s,
                                   handshake_timeout=cfg.handshake_timeout_s)
        say(f"callee reachable on the browser-call route: PCM at {wire.sample_rate} Hz, "
            f"connect {wire.connect_ms:.0f} ms, first audio {wire.handshake_ms:.0f} ms "
            "(this probe is recorded as one short web call)")
    else:
        wire = await probe_wire(cfg.wire_url(), token, connect_timeout=cfg.connect_timeout_s,
                                handshake_timeout=cfg.handshake_timeout_s)
        say(f"callee reachable: {wire.codec} at {wire.sample_rate} Hz, provider {wire.provider}, "
            f"connect {wire.connect_ms:.0f} ms, handshake {wire.handshake_ms:.0f} ms")
    api_key = cfg.sarvam_api_key or os.environ.get("SARVAM_API_KEY") or ""
    bodhan_key = cfg.bodhan_api_key or os.environ.get("BODHAN_TTS_API_KEY") or ""

    async def make() -> None:
        if synth is not None:
            cache = SpeechCache(cfg.speech_cache_dir(), cfg.speech_voice, synth)
            await cache.ensure(questions, wire.sample_rate)
        elif cfg.tts_provider == "bodhan":
            voice = None if cfg.speaker == "shubh" else cfg.speaker
            async with BodhanSynth(bodhan_key, voice) as bodhan:
                cache = SpeechCache(cfg.speech_cache_dir(), cfg.speech_voice, bodhan)
                await cache.ensure(questions, wire.sample_rate)
        else:
            async with SarvamSynth(api_key, cfg.speaker) as sarvam:
                cache = SpeechCache(cfg.speech_cache_dir(), cfg.speaker, sarvam)
                await cache.ensure(questions, wire.sample_rate)
        say(f"caller speech ready: {cache.synthesised} synthesised, {cache.reused} reused from the cache")

    await make()
    return Prepared(cfg, questions, wire, token)


class _Run:
    def __init__(self, prep: Prepared, run_dir: Path, progress: Progress, stop: asyncio.Event):
        self.prep, self.cfg, self.run_dir = prep, prep.cfg, run_dir
        self.say, self.stop = progress, stop
        self.workers: List[_Worker] = []
        self.calls: Dict[str, Dict[str, Any]] = {}
        self.started_ids: set = set()
        self.connected_ids: set = set()
        self.ended_ids: set = set()
        self.active = 0
        self.q_answered = self.q_unanswered = 0
        self.latencies: Deque[float] = deque(maxlen=3000)
        self.timeline: List[Dict[str, Any]] = []
        self.callee: Optional[Dict[str, Any]] = None
        self.poll_callee = self.cfg.stats and self.cfg.dialect() == "simulator"
        self.stats_status = ("not requested" if not self.cfg.stats else
                             "waiting for the first reading" if self.poll_callee else
                             "not available on the /agent route")
        self.ramp_halted: Optional[Dict[str, Any]] = None
        self.worker_problems: List[str] = []
        self.t_start = 0.0
        self._calls_file = open(run_dir / "calls.jsonl", "w", encoding="utf-8")

    # ---- events from workers ----------------------------------------------------------
    def on_event(self, w: _Worker, ev: Dict[str, Any]) -> None:
        kind = ev.get("type")
        if kind == "ready":
            w.ready.set()
        elif kind == "call_start":
            self.started_ids.add(ev["call"])
        elif kind == "call_connected":
            self.connected_ids.add(ev["call"])
            self.active += 1
        elif kind == "question":
            if ev.get("status") == "answered":
                self.q_answered += 1
                if ev.get("reply_latency_ms") is not None:
                    self.latencies.append(ev["reply_latency_ms"])
            elif ev.get("status") in ("no_answer", "stalled", "unheard"):
                self.q_unanswered += 1
        elif kind == "call_end":
            self._record(ev["result"])
            self._maybe_halt_ramp()
        elif kind == "call_skipped":
            self._record({"call_id": ev["call"], "caller_no": int(ev["call"][1:]), "outcome": "skipped",
                          "reason": "ramp stopped before this caller started", "questions": []})
        elif kind == "tick":
            w.lag_ms, w.cpu_pct = float(ev.get("lag_ms") or 0), float(ev.get("cpu_pct") or 0)
        elif kind == "done":
            w.done = True

    def _record(self, result: Dict[str, Any]) -> None:
        cid = result["call_id"]
        if cid in self.ended_ids:
            return
        self.ended_ids.add(cid)
        if cid in self.connected_ids:
            self.active = max(0, self.active - 1)
        self.calls[cid] = result
        self._calls_file.write(json.dumps(result, ensure_ascii=False) + "\n")
        self._calls_file.flush()

    def failed_count(self) -> int:
        return sum(1 for c in self.calls.values() if c["outcome"] in rpt.FAILED)

    def error_rate(self) -> float:
        return self.failed_count() / max(1, len(self.started_ids))

    def _maybe_halt_ramp(self) -> None:
        limit = self.cfg.stop_ramp_at_error_rate
        if limit is None or self.ramp_halted or len(self.started_ids) < MIN_CALLS_TO_JUDGE_RAMP:
            return
        rate = self.error_rate()
        if rate >= limit:
            self.ramp_halted = {"started": len(self.started_ids), "active": self.active, "error_rate": rate,
                                "at_s": round(time.time() - self.t_start, 1)}
            self.say(f"error rate {rate:.1%} reached {limit:.1%}: no more callers will be started")
            for w in self.workers:
                self.send(w, {"cmd": "halt_ramp"})

    def send(self, w: _Worker, cmd: Dict[str, Any]) -> None:
        try:
            if w.proc and w.proc.stdin and not w.proc.stdin.is_closing():
                w.proc.stdin.write((json.dumps(cmd) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    # ---- processes ---------------------------------------------------------------------
    async def spawn(self) -> None:
        cfg, prep = self.cfg, self.prep
        n = cfg.callers
        callers = [{"id": f"c{i:04d}", "no": i, "offset_s": off} for i, off in enumerate(cfg.start_offsets())]
        p = cfg.worker_count()
        public = asdict(cfg)
        public["token"] = public["sarvam_api_key"] = public["bodhan_api_key"] = None
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(
            p for p in (str(REPO_ROOT), os.environ.get("PYTHONPATH", "")) if p))
        env.pop("SARVAM_API_KEY", None)           # the workers never need the speech keys
        env.pop("BODHAN_TTS_API_KEY", None)
        env.pop("SIMULATOR_TOKEN", None)
        if prep.token:
            env["LOADTEST_TOKEN"] = prep.token
        self.workers = [_Worker(i, callers[i::p]) for i in range(p)]
        for w in self.workers:
            spec = {"worker": w.id, "config": public, "questions": [asdict(q) for q in prep.questions],
                    # absolute: the workers start in the repository root, not in our directory
                    "speech_dir": str(cfg.speech_cache_dir().resolve()), "sample_rate": prep.wire.sample_rate,
                    "codec": prep.wire.codec, "callers": w.callers, "run_dir": str(self.run_dir.resolve())}
            w.proc = await asyncio.create_subprocess_exec(
                sys.executable, "-m", "apps.loadtest.worker", cwd=str(REPO_ROOT), env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                limit=1 << 26, start_new_session=True)   # own session: Ctrl-C reaches the master only
            w.proc.stdin.write((json.dumps(spec, ensure_ascii=False) + "\n").encode())
            await w.proc.stdin.drain()

    async def _read_stdout(self, w: _Worker) -> None:
        try:
            while True:
                line = await w.proc.stdout.readline()
                if not line:
                    return
                try:
                    self.on_event(w, json.loads(line))
                except (ValueError, KeyError):
                    continue
        except (asyncio.LimitOverrunError, ValueError):
            self.worker_problems.append(f"worker {w.id}: an output line was too large to read")

    async def _read_stderr(self, w: _Worker) -> None:
        with open(self.run_dir / f"worker-{w.id}.log", "w", encoding="utf-8") as log:
            while True:
                line = await w.proc.stderr.readline()
                if not line:
                    return
                text = line.decode("utf-8", "replace").rstrip()
                w.stderr_tail.append(text)
                log.write(text + "\n")
                log.flush()

    async def wait_ready(self) -> None:
        """Every worker must say it is ready; one that exits first is reported at once."""
        async def one(w: _Worker) -> None:
            ready = asyncio.ensure_future(w.ready.wait())
            exited = asyncio.ensure_future(w.proc.wait())
            await asyncio.wait({ready, exited}, return_when=asyncio.FIRST_COMPLETED)
            for t in (ready, exited):
                t.cancel()
            if not w.ready.is_set():
                await asyncio.sleep(0.2)   # let the stderr reader catch the last lines
                tail = " | ".join(list(w.stderr_tail)[-4:]) or "no output"
                raise RuntimeError(f"worker {w.id} exited with code {w.proc.returncode} before it was ready: {tail}")

        try:
            await asyncio.wait_for(asyncio.gather(*(one(w) for w in self.workers)), READY_TIMEOUT_S)
        except asyncio.TimeoutError:
            late = [w.id for w in self.workers if not w.ready.is_set()]
            raise RuntimeError(f"workers {late} were not ready within {READY_TIMEOUT_S:.0f}s") from None

    async def kill_all(self) -> None:
        for w in self.workers:
            if w.proc and w.proc.returncode is None:
                try:
                    w.proc.kill()
                except ProcessLookupError:
                    pass
        for w in self.workers:
            if w.proc:
                await w.proc.wait()

    async def shutdown(self) -> None:
        """Ask every worker to hang up and exit; kill what has not exited after the grace period."""
        for w in self.workers:
            self.send(w, {"cmd": "stop"})
        deadline = time.monotonic() + STOP_GRACE_S
        for w in self.workers:
            if w.proc is None:
                continue
            try:
                await asyncio.wait_for(w.proc.wait(), max(0.1, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                self.worker_problems.append(f"worker {w.id} did not stop within {STOP_GRACE_S:.0f}s and was killed")
                try:
                    w.proc.kill()
                except ProcessLookupError:
                    pass

    # ---- sampling ----------------------------------------------------------------------
    async def poll_stats(self) -> None:
        cfg = self.cfg
        headers = {"X-Simulator-Token": self.prep.token} if self.prep.token else {}
        async with httpx.AsyncClient(timeout=3) as http:
            while True:
                try:
                    r = await http.get(cfg.stats_url(), headers=headers)
                    if r.status_code == 200:
                        self.callee, self.stats_status = r.json(), "ok"
                    elif r.status_code in (403, 404):
                        self.callee = None
                        self.stats_status = (
                            "the token was rejected by GET /simulator/stats" if r.status_code == 403
                            else "GET /simulator/stats not found (SIMULATOR_ENABLED off, or a runtime without it)")
                        return
                    else:
                        self.callee = None
                except httpx.HTTPError:
                    self.callee = None   # a saturated callee may miss a reading; keep trying
                await asyncio.sleep(1.0)

    def _row(self) -> Dict[str, Any]:
        c = self.callee or {}
        lag = c.get("loop_lag_ms") or {}
        return {
            "t": round(time.time(), 2), "elapsed_s": round(time.time() - self.t_start, 1),
            "active": self.active, "started": len(self.started_ids), "finished": len(self.ended_ids),
            "failed": self.failed_count(), "questions_answered": self.q_answered,
            "questions_unanswered": self.q_unanswered,
            "gen_lag_ms": round(max((w.lag_ms for w in self.workers), default=0.0), 1),
            "gen_cpu_pct": round(max((w.cpu_pct for w in self.workers), default=0.0), 1),
            "callee_active_sessions": c.get("active_sessions"), "callee_cpu_pct": c.get("cpu_pct"),
            "callee_rss_mb": c.get("rss_mb"), "callee_loop_lag_p99_ms": lag.get("p99"),
            "callee_loop_lag_max_ms": lag.get("max"), "callee_open_fds": c.get("open_fds"),
        }

    def _recorded_mb(self) -> float:
        total = 0
        try:
            for d in (self.run_dir / "calls").iterdir():
                f = d / "call.wav"
                if f.exists():
                    total += f.stat().st_size
        except OSError:
            pass
        return total / 1e6

    async def sample(self) -> None:
        tick = 0
        while True:
            await asyncio.sleep(1.0)
            row = self._row()
            self.timeline.append(row)
            tick += 1
            if tick % 5 == 0:
                p95 = percentile(list(self.latencies), 95)
                parts = [f"[{row['elapsed_s']:>6.0f}s] started {row['started']}/{self.cfg.callers}",
                         f"active {row['active']}", f"finished {row['finished']} (failed {row['failed']})",
                         f"answers {row['questions_answered']} (unanswered {row['questions_unanswered']})",
                         f"reply p95 {p95:.0f} ms" if p95 is not None else "reply p95 -",
                         f"gen lag {row['gen_lag_ms']:.0f} ms cpu {row['gen_cpu_pct']:.0f}%"]
                if row["callee_active_sessions"] is not None:
                    parts.append(f"callee sessions {row['callee_active_sessions']} cpu {row['callee_cpu_pct']}%")
                if self.cfg.record == "stereo" and tick % 15 == 0:
                    parts.append(f"recorded {self._recorded_mb():.0f} MB")
                self.say("  ".join(parts))

    # ---- after the workers are gone ----------------------------------------------------
    def account_for_crashes(self) -> None:
        for w in self.workers:
            rc = w.proc.returncode if w.proc else None
            if w.done and rc == 0:
                continue
            tail = " | ".join(list(w.stderr_tail)[-3:])
            self.worker_problems.append(f"worker {w.id} exited with code {rc} before finishing"
                                        + (f": {tail}" if tail else ""))
            for c in w.callers:
                if c["id"] in self.ended_ids:
                    continue
                started = c["id"] in self.started_ids
                self._record({
                    "call_id": c["id"], "caller_no": c["no"],
                    "outcome": "worker_crashed" if started else "skipped",
                    "reason": f"worker {w.id} exited with code {rc}", "questions": [],
                    "start_wall": time.time() if started else 0.0,
                    "connected_wall": None, "end_wall": time.time() if started else 0.0})

    def close(self) -> None:
        self._calls_file.close()


def _new_run_dir(out_dir: str) -> Path:
    base = Path(out_dir)
    base.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("run-%Y%m%d-%H%M%S")
    run_dir, n = base / stamp, 1
    while run_dir.exists():
        n += 1
        run_dir = base / f"{stamp}-{n}"
    (run_dir / "calls").mkdir(parents=True)
    return run_dir


async def run_load_test(cfg: LoadTestConfig, *, synth: Optional[SynthFn] = None,
                        progress: Optional[Progress] = None,
                        stop: Optional[asyncio.Event] = None) -> RunSummary:
    """Run the whole test and return where the results are. ``stop`` ends it early and cleanly."""
    say = progress or (lambda _m: None)
    stop = stop or asyncio.Event()
    prep = await prepare(cfg, synth=synth, progress=say)
    run_dir = _new_run_dir(cfg.out_dir)
    (run_dir / "config.json").write_text(json.dumps(cfg.public_dict(), indent=1), encoding="utf-8")
    run = _Run(prep, run_dir, say, stop)
    started_at = time.time()
    stopped = False
    try:
        await run.spawn()
        readers = [asyncio.create_task(run._read_stdout(w)) for w in run.workers]
        readers += [asyncio.create_task(run._read_stderr(w)) for w in run.workers]
        await run.wait_ready()
        run.t_start = time.time()
        t0 = run.t_start + 1.0
        for w in run.workers:
            run.send(w, {"cmd": "go", "t0": t0})
        each = (f"each talks for about {cfg.call_duration_s:.0f} s, cycling through {len(prep.questions)} questions"
                if cfg.call_duration_s else f"{len(prep.questions)} questions each")
        step = (f"{cfg.ramp_batch} new callers every {cfg.ramp_batch / cfg.ramp_per_sec:.2f} s" if cfg.ramp_batch > 1
                else f"one new caller every {1 / cfg.ramp_per_sec:.2f} s")
        say(f"{cfg.callers} callers over {len(run.workers)} worker(s), {step}, {each}"
            + (", hanging up on time" if cfg.hang_up_on_time else ""))
        background = [asyncio.create_task(run.sample())]
        if run.poll_callee:
            background.append(asyncio.create_task(run.poll_stats()))
        finished = asyncio.ensure_future(asyncio.gather(*readers))
        interrupts = [asyncio.ensure_future(stop.wait())]
        if cfg.max_duration_s:
            interrupts.append(asyncio.ensure_future(asyncio.sleep(cfg.max_duration_s)))
        await asyncio.wait([finished, *interrupts], return_when=asyncio.FIRST_COMPLETED)
        if not finished.done():
            stopped = True
            say("stopping: asking every caller to hang up")
            await run.shutdown()
            await finished
        for t in background + interrupts:
            t.cancel()
        await asyncio.gather(*(w.proc.wait() for w in run.workers))
        run.account_for_crashes()
        run.timeline.append(run._row())
    except BaseException:
        await run.kill_all()
        raise
    finally:
        run.close()
    ended_at = time.time()
    info = {
        "run_id": run_dir.name, "target": cfg.url, "started_at": started_at, "ended_at": ended_at,
        "duration_s": round(ended_at - started_at, 1), "callers_requested": cfg.callers,
        "workers": len(run.workers), "questions_per_call": len(prep.questions),
        "wire": {"codec": prep.wire.codec, "sample_rate": prep.wire.sample_rate, "provider": prep.wire.provider},
        "ramp_halted": run.ramp_halted, "stopped": stopped, "stats_status": run.stats_status,
        "worker_problems": run.worker_problems,
    }
    calls = sorted(run.calls.values(), key=lambda c: c.get("caller_no", 0))
    report = rpt.build_report(cfg.public_dict(), info, calls, run.timeline)
    (run_dir / "run.json").write_text(json.dumps(info, indent=1), encoding="utf-8")
    rpt.write_timeline_csv(run_dir / "timeline.csv", run.timeline)
    rpt.write_answers_csv(run_dir / "answers.csv", calls)
    with open(run_dir / "answers.jsonl", "w", encoding="utf-8") as fh:
        for row in rpt.answer_rows(calls):
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    rpt.write_report_files(run_dir, report)
    return RunSummary(run_dir, report)
