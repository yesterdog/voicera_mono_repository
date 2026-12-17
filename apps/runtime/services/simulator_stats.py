"""Live capacity numbers for the simulator route, read by the load-test tool.

``GET /simulator/stats`` (gated like the simulator WebSocket) returns how many simulator
sessions are open and how busy this process is, so a load test can line the callee's CPU,
memory and event-loop lag up against what the callers measured.

Standard library only (psutil is not a runtime dependency). Fields the platform cannot
report are ``null``, never guessed.
"""

from __future__ import annotations

import asyncio
import math
import os
import threading
import time
from collections import deque
from typing import Any

SAMPLE_INTERVAL_S = 0.1
WINDOW_SAMPLES = 600  # about one minute of event-loop lag samples


def _percentile(values: list[float], p: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, math.ceil(p / 100 * len(ordered)) - 1)]


def _rss_mb() -> float | None:
    """Current resident memory (Linux ``/proc``); ``None`` elsewhere."""
    try:
        with open("/proc/self/statm", encoding="ascii") as fh:
            pages = int(fh.read().split()[1])
        return round(pages * os.sysconf("SC_PAGE_SIZE") / 1024 / 1024, 1)
    except (OSError, ValueError, IndexError, AttributeError):
        return None


def _open_fds() -> int | None:
    try:
        return len(os.listdir("/proc/self/fd"))
    except OSError:
        return None


class SimulatorStats:
    def __init__(self) -> None:
        self.active = 0
        self.peak = 0
        self.total = 0
        self._started = time.monotonic()
        self._lags: deque[float] = deque(maxlen=WINDOW_SAMPLES)
        self._sampler: asyncio.Task[None] | None = None
        self._cpu_mark = (time.monotonic(), time.process_time())

    def session_started(self) -> None:
        self.active += 1
        self.total += 1
        self.peak = max(self.peak, self.active)
        self.ensure_sampler()

    def session_ended(self) -> None:
        self.active = max(0, self.active - 1)

    def ensure_sampler(self) -> None:
        """Start the event-loop lag sampler on the running loop (once)."""
        if self._sampler is not None and not self._sampler.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._sampler = loop.create_task(self._sample())

    async def _sample(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            before = loop.time()
            await asyncio.sleep(SAMPLE_INTERVAL_S)
            self._lags.append(max(0.0, (loop.time() - before - SAMPLE_INTERVAL_S) * 1000))

    def _cpu_pct(self) -> float | None:
        """CPU use of this process since the previous snapshot (100 = one full core)."""
        now, cpu = time.monotonic(), time.process_time()
        last_now, last_cpu = self._cpu_mark
        self._cpu_mark = (now, cpu)
        if now - last_now < 0.05:
            return None
        return round((cpu - last_cpu) / (now - last_now) * 100, 1)

    def snapshot(self) -> dict[str, Any]:
        self.ensure_sampler()
        lags = list(self._lags)
        return {
            "active_sessions": self.active,
            "peak_sessions": self.peak,
            "total_sessions": self.total,
            "loop_lag_ms": {
                "p50": _percentile(lags, 50),
                "p99": _percentile(lags, 99),
                "max": max(lags) if lags else None,
                "samples": len(lags),
            },
            "cpu_pct": self._cpu_pct(),
            "rss_mb": _rss_mb(),
            "open_fds": _open_fds(),
            "threads": threading.active_count(),
            "cpu_count": os.cpu_count(),
            "uptime_s": round(time.monotonic() - self._started, 1),
            "pid": os.getpid(),
        }


stats = SimulatorStats()
