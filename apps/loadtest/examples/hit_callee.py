"""An independent script that load-tests a callee with the apps.loadtest API.

    export SARVAM_API_KEY=...            # voices the questions (only for questions not yet cached)
    export SIMULATOR_TOKEN=...           # only if the callee sets SIMULATOR_TOKEN
    python apps/loadtest/examples/hit_callee.py wss://<host>/agent/<org>/<agent> questions.csv 20 [en]

Run it from the repository root (or put the root on PYTHONPATH). It starts 20 callers, one new
caller per second, each asking every question in questions.csv, and writes answers,
transcripts and recordings under ./loadtest-runs/.
"""
import asyncio
import sys

from apps.loadtest import LoadTestConfig, run_load_test


async def main(url: str, script: str, callers: int, language: str) -> None:
    cfg = LoadTestConfig(url=url, script=script, callers=callers, ramp_per_sec=1.0, language=language)
    summary = await run_load_test(cfg, progress=lambda line: print(line, file=sys.stderr))
    report = summary.report
    print("results:", summary.run_dir)
    print("peak concurrent calls:", report["peak_concurrency"])
    print("reply latency p95 (ms):", report["questions"]["reply_latency_ms"]["p95"])
    print(report["capacity"]["verdict"])


if __name__ == "__main__":
    if len(sys.argv) not in (4, 5):
        sys.exit(__doc__)
    asyncio.run(main(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4] if len(sys.argv) == 5 else "en"))
