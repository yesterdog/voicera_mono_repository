"""RN-9 load ramp, the pure core: start offsets, level summaries and decisions."""

from __future__ import annotations

from apps.evals.runs.load import start_offsets


def test_same_instant_starts_every_call_at_zero() -> None:
    assert start_offsets(3, "same_instant", seed=1) == [0.0, 0.0, 0.0]
