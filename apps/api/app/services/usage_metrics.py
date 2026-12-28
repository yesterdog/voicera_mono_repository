"""Prometheus view of per-organisation usage, computed from CallMetrics.

Series (all counters; ``org_name`` is the organisation's current name)::

    voicera_usage_asr_seconds_total{org_id,org_name,provider,model}
    voicera_usage_tts_characters_total{org_id,org_name,provider,model}
    voicera_usage_llm_tokens_total{org_id,org_name,provider,model,kind="prompt|completion"}
    voicera_calls_total{org_id,org_name}
    voicera_usage_stale   (gauge: 1 while the last database refresh failed)

Cardinality: orgs x provider x model, per metric. A deployment with 50 orgs, 3
STT/TTS/LLM providers and 2 models each stays in the low thousands of series. The
labels carry no transcripts, phone numbers, call ids or user names. A stage that
nobody reported has no series at all, which is "not reported", not zero. Renaming
an organisation starts a new ``org_name`` series; use ``org_id`` to join history.

The counters are sums over every stored call, computed from the database on every
scrape (``METRICS_CACHE_SECS`` = 0, the default), so they survive restarts and
every API worker reports the same value. They can fall if call records are
deleted, which Prometheus reads as a counter reset.

``METRICS_CACHE_SECS`` > 0 reuses one aggregation per worker for that long. Each
worker has its own copy, so consecutive scrapes landing on different workers can
see a smaller value than before; Prometheus then counts a reset and rate() /
increase() over-report. Only enable it on a single worker. With the cache off,
the aggregation reads only the fields it sums (a ``$project`` first), never the
turn and latency arrays.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from prometheus_client import CollectorRegistry
from prometheus_client.core import CounterMetricFamily, GaugeMetricFamily

from app.config import settings
from app.database import get_database

logger = logging.getLogger(__name__)

_USAGE_LABELS = ["org_id", "org_name", "provider", "model"]


# Docs written before the runtime normalised it can hold a null or blank model.
MODEL_KEY: dict[str, Any] = {
    "$cond": [
        {"$gt": [{"$strLenCP": {"$ifNull": ["$usage.model", ""]}}, 0]},
        "$usage.model",
        "unknown",
    ]
}


def _stage_sum(stage: str, field: str) -> dict[str, Any]:
    return {
        "$sum": {
            "$cond": [{"$eq": ["$usage.stage", stage]}, {"$ifNull": [f"$usage.{field}", 0]}, 0]
        }
    }


def _stage_lines(stage: str) -> dict[str, Any]:
    return {"$sum": {"$cond": [{"$eq": ["$usage.stage", stage]}, 1, 0]}}


USAGE_PIPELINE: list[dict[str, Any]] = [
    # Keep the large turns/latencies arrays out of the scan.
    {
        "$project": {
            "_id": 0,
            "org_id": 1,
            "usage.stage": 1,
            "usage.provider": 1,
            "usage.model": 1,
            "usage.audio_seconds": 1,
            "usage.characters": 1,
            "usage.prompt_tokens": 1,
            "usage.completion_tokens": 1,
        }
    },
    {"$unwind": "$usage"},
    {
        "$group": {
            "_id": {
                "org": "$org_id",
                "provider": {"$ifNull": ["$usage.provider", "unknown"]},
                "model": MODEL_KEY,
            },
            "asr_seconds": _stage_sum("stt", "audio_seconds"),
            "tts_characters": _stage_sum("tts", "characters"),
            "llm_prompt_tokens": _stage_sum("llm", "prompt_tokens"),
            "llm_completion_tokens": _stage_sum("llm", "completion_tokens"),
            "asr_lines": _stage_lines("stt"),
            "tts_lines": _stage_lines("tts"),
            "llm_lines": _stage_lines("llm"),
        }
    },
]
CALLS_PIPELINE: list[dict[str, Any]] = [
    {"$project": {"_id": 0, "org_id": 1}},
    {"$group": {"_id": "$org_id", "calls": {"$sum": 1}}}
]


def fetch_snapshot() -> dict[str, Any]:
    """Read the totals from the database (raises on a database error)."""
    db = get_database()
    names = {
        str(doc.get("org_id")): str(doc.get("name") or "")
        for doc in db["Organizations"].find({}, {"org_id": 1, "name": 1})
    }
    usage = [
        {
            "org_id": str(row["_id"]["org"]),
            "provider": str(row["_id"]["provider"]),
            "model": str(row["_id"]["model"]),
            **{k: row.get(k) or 0 for k in row if k != "_id"},
        }
        for row in db["CallMetrics"].aggregate(USAGE_PIPELINE)
    ]
    calls = {str(row["_id"]): int(row["calls"]) for row in db["CallMetrics"].aggregate(CALLS_PIPELINE)}
    return {"names": names, "usage": usage, "calls": calls}


class UsageCollector:
    """Prometheus collector over :func:`fetch_snapshot`.

    With ``ttl`` 0 nothing is kept between scrapes: each one reads the database,
    and a failed read emits only ``voicera_usage_stale`` = 1 (no counters, so no
    value that another worker may already have passed). With ``ttl`` > 0 one
    snapshot is reused for that long and, on an error, the last good one is
    served; see the module docstring for why that can make counters dip.
    """

    def __init__(
        self,
        fetch: Callable[[], dict[str, Any]] = fetch_snapshot,
        ttl: Callable[[], float] = lambda: settings.METRICS_CACHE_SECS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._ttl = ttl
        self._clock = clock
        self._lock = threading.Lock()
        self._snapshot: dict[str, Any] | None = None
        self._fetched_at = 0.0
        self._stale = False

    def _current(self) -> tuple[dict[str, Any] | None, bool]:
        with self._lock:
            now = self._clock()
            ttl = self._ttl()
            if ttl <= 0:
                try:
                    return self._fetch(), False
                except Exception:  # never fail a scrape; say the data is missing
                    logger.exception("Usage metrics refresh failed; emitting no counters")
                    return None, True
            if self._snapshot is not None and now - self._fetched_at < ttl:
                return self._snapshot, self._stale
            try:
                self._snapshot = self._fetch()
                self._stale = False
            except Exception:  # never fail a scrape: keep serving the last good result
                logger.exception("Usage metrics refresh failed; serving the previous result")
                self._stale = True
            # Also after a failure: wait out the TTL instead of retrying every scrape.
            self._fetched_at = now
            return self._snapshot, self._stale

    def collect(self) -> Iterable[Any]:
        snapshot, stale = self._current()
        stale_gauge = GaugeMetricFamily(
            "voicera_usage_stale",
            "1 while the last refresh from the database failed (old values, or none, are served)",
        )
        stale_gauge.add_metric([], 1.0 if stale else 0.0)
        if snapshot is None:
            yield stale_gauge
            return
        names = snapshot["names"]

        def org(org_id: str) -> list[str]:
            return [org_id, names.get(org_id, "")]

        asr = CounterMetricFamily(
            "voicera_usage_asr_seconds", "Audio seconds streamed to speech-to-text", labels=_USAGE_LABELS
        )
        tts = CounterMetricFamily(
            "voicera_usage_tts_characters", "Characters sent to text-to-speech", labels=_USAGE_LABELS
        )
        llm = CounterMetricFamily(
            "voicera_usage_llm_tokens", "LLM tokens", labels=[*_USAGE_LABELS, "kind"]
        )
        for row in sorted(snapshot["usage"], key=lambda r: (r["org_id"], r["provider"], r["model"])):
            labels = [*org(row["org_id"]), row["provider"], row["model"]]
            if row.get("asr_lines"):
                asr.add_metric(labels, float(row["asr_seconds"]))
            if row.get("tts_lines"):
                tts.add_metric(labels, float(row["tts_characters"]))
            if row.get("llm_lines"):
                llm.add_metric([*labels, "prompt"], float(row["llm_prompt_tokens"]))
                llm.add_metric([*labels, "completion"], float(row["llm_completion_tokens"]))
        calls = CounterMetricFamily("voicera_calls", "Calls with recorded metrics", labels=["org_id", "org_name"])
        for org_id, count in sorted(snapshot["calls"].items()):
            calls.add_metric(org(org_id), float(count))
        yield from (asr, tts, llm, calls, stale_gauge)


def make_registry(collector: UsageCollector | None = None) -> CollectorRegistry:
    registry = CollectorRegistry(auto_describe=False)
    registry.register(collector or UsageCollector())
    return registry


REGISTRY = make_registry()
