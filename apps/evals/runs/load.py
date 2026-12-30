"""Load ramp (RN-9), the pure core: no caller, no network, no clock."""

from __future__ import annotations

import random
from typing import Literal

StartMode = Literal["same_instant", "random"]

_RANDOM_WINDOW_S = 1.0  # S3-R2: the window is part of the start mode, not a threshold


def start_offsets(calls: int, mode: StartMode, seed: int) -> list[float]:
    """Seconds after the level's start at which each call starts (S3-R2)."""
    if mode == "same_instant":
        return [0.0] * calls
    if mode != "random":
        raise ValueError(f"unknown start mode {mode!r}")
    rng = random.Random(seed)
    return sorted(rng.random() * _RANDOM_WINDOW_S for _ in range(calls))
