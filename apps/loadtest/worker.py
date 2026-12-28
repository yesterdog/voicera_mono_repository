"""A slave process: runs its share of the callers and reports to the master on stdout.

Protocol (one JSON object per line).

stdin (master -> worker):
  line 1            the spec: config, questions, speech cache location, wire format, callers
  {"cmd":"go","t0":<epoch seconds>}   start the schedule (sent once every worker is ready)
  {"cmd":"halt_ramp"}                 do not start callers that have not started yet
  {"cmd":"stop"}                      hang up every call and exit (closing stdin does the same)

stdout (worker -> master): ready, call_start, call_connected, question, call_end,
  call_skipped, tick, done. Logs go to stderr; nothing else is ever written to stdout.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .caller import LoadCaller, QuestionResult
from .config import LoadTestConfig
from .script import Question
from .speech import SpeechBank

TICK_S = 1.0
LAG_SAMPLE_S = 0.1


def emit(obj: Dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def log(msg: str) -> None:
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


class Worker:
    def __init__(self, spec: Dict[str, Any], token: Optional[str]):
        self.spec = spec
        self.id = int(spec["worker"])
        self.cfg = LoadTestConfig(**spec["config"])
        self.token = token
        self.questions = [Question(**q) for q in spec["questions"]]
        self.callers: List[Dict[str, Any]] = spec["callers"]
        self.run_dir = Path(spec["run_dir"])
        self.stop = asyncio.Event()
        self.halted = asyncio.Event()
        self.go = asyncio.Event()
        self.t0 = 0.0
        self.active = 0
        self.lags: List[float] = []
        self.bank: Optional[SpeechBank] = None

    # ---- commands from the master ------------------------------------------------------
    async def _commands(self, reader: asyncio.StreamReader) -> None:
        while True:
            line = await reader.readline()
            if not line:                      # master closed stdin: wind down
                self.stop.set()
                self.go.set()
                return
            try:
                cmd = json.loads(line)
            except ValueError:
                continue
            name = cmd.get("cmd")
            if name == "go":
                self.t0 = float(cmd.get("t0") or time.time())
                self.go.set()
            elif name == "halt_ramp":
                self.halted.set()
            elif name == "stop":
                self.stop.set()
                self.go.set()

    # ---- health ------------------------------------------------------------------------
    async def _lag_sampler(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            before = loop.time()
            await asyncio.sleep(LAG_SAMPLE_S)
            self.lags.append(max(0.0, (loop.time() - before - LAG_SAMPLE_S) * 1000))

    async def _ticker(self) -> None:
        last_wall, last_cpu = time.monotonic(), time.process_time()
        while True:
            await asyncio.sleep(TICK_S)
            now, cpu = time.monotonic(), time.process_time()
            lags, self.lags = self.lags, []
            lags.sort()
            emit({"type": "tick", "worker": self.id, "t": time.time(), "active": self.active,
                  "lag_ms": lags[-1] if lags else 0.0,
                  "lag_p99_ms": lags[max(0, int(len(lags) * 0.99) - 1)] if lags else 0.0,
                  "cpu_pct": round((cpu - last_cpu) / max(1e-6, now - last_wall) * 100, 1)})
            last_wall, last_cpu = now, cpu

    # ---- one caller --------------------------------------------------------------------
    async def _start_delay(self, offset_s: float) -> bool:
        """Sleep until this caller's turn. False if the ramp was halted or the run stopped."""
        delay = self.t0 + offset_s - time.time()
        if delay > 0:
            waiters = [asyncio.ensure_future(e.wait()) for e in (self.halted, self.stop)]
            try:
                await asyncio.wait(waiters, timeout=delay, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waiters:
                    w.cancel()
        return not (self.halted.is_set() or self.stop.is_set())

    async def _one(self, info: Dict[str, Any]) -> None:
        call_id = info["id"]
        if not await self._start_delay(float(info["offset_s"])):
            emit({"type": "call_skipped", "call": call_id, "worker": self.id})
            return
        emit({"type": "call_start", "call": call_id, "worker": self.id, "t": time.time()})
        self.active += 1

        def on_q(qr: QuestionResult) -> None:
            emit({"type": "question", "call": call_id, "position": qr.position, "index": qr.index,
                  "status": qr.status, "reply_latency_ms": qr.reply_latency_ms,
                  "first_audio_ms": qr.first_audio_ms, "asked_wall": qr.asked_wall})

        caller = LoadCaller(
            self.cfg, self.bank, self.questions, call_id=call_id, caller_no=int(info["no"]),
            url=self.cfg.wire_url(), token=self.token, call_dir=self.run_dir / "calls" / call_id,
            record_cap_bytes=self.cfg.per_call_record_cap_bytes(), on_question=on_q,
            on_connected=lambda: emit({"type": "call_connected", "call": call_id, "t": time.time()}),
            stop=self.stop)
        try:
            result = await caller.run()
        finally:
            self.active -= 1
        emit({"type": "call_end", "call": call_id, "worker": self.id, "result": result.to_dict()})

    async def run(self, reader: asyncio.StreamReader) -> None:
        self.bank = SpeechBank.load(
            self.spec["speech_dir"], self.questions, self.cfg.speech_voice, int(self.spec["sample_rate"]),
            self.spec["codec"], keep_pcm=self.cfg.record == "stereo")
        cmds = asyncio.create_task(self._commands(reader))
        emit({"type": "ready", "worker": self.id, "pid": os.getpid(), "callers": len(self.callers)})
        await self.go.wait()
        background = [asyncio.create_task(self._lag_sampler()), asyncio.create_task(self._ticker())]
        try:
            await asyncio.gather(*(self._one(c) for c in self.callers))
        finally:
            for t in background + [cmds]:
                t.cancel()
        emit({"type": "done", "worker": self.id})


async def _main() -> int:
    reader = asyncio.StreamReader(limit=1 << 26)
    loop = asyncio.get_running_loop()
    await loop.connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin)
    first = await reader.readline()
    if not first:
        log("worker: no spec on stdin")
        return 2
    await Worker(json.loads(first), os.environ.get("LOADTEST_TOKEN") or None).run(reader)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(_main()))
    except KeyboardInterrupt:
        sys.exit(130)
