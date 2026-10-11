from dataclasses import dataclass
from typing import Any, Dict, List

# threshold name -> (metric name, kind)
SPEC = {
    "barge_in_stop_ms_max": ("barge_in_stop_ms", "max"),
    "turn_latency_p95_ms_max": ("turn_latency_p95_ms", "max"),
    "dead_air_ms_max": ("dead_air_ms", "max"),
    "reasks_max": ("reasks", "max"),
    "goal_completed": ("goal_completed", "eq"),
}


@dataclass
class AssertionResult:
    name: str
    passed: bool
    actual: Any
    limit: Any


def evaluate(metrics: Dict[str, Any], thresholds: Dict[str, Any]) -> List[AssertionResult]:
    out = []
    for name, limit in thresholds.items():
        if name not in SPEC:
            raise ValueError(f"unknown threshold: {name}")
        metric, kind = SPEC[name]
        actual = metrics.get(metric)
        if actual is None:
            passed = False  # a metric we could not measure never passes
        elif kind == "max":
            passed = actual <= limit
        else:
            passed = actual is limit or actual == limit
        out.append(AssertionResult(name, passed, actual, limit))
    return out
