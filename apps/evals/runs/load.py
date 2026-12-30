"""Load ramp (RN-9), the pure core: no caller, no network, no clock."""

from __future__ import annotations


def start_offsets(calls: int, mode: str, seed: int) -> list[float]:
    """Seconds after the level's start at which each call starts (S3-R2)."""
    return [0.0] * calls
