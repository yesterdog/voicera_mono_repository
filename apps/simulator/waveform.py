"""Compact waveform peaks for drawing a timeline without shipping the audio."""
from typing import List

import numpy as np


def bin_ms(total_ms: float, bins: int) -> float:
    if bins <= 0:
        raise ValueError("bins must be positive")
    return total_ms / bins


def peaks(pcm: bytes, sample_rate: int, bins: int) -> List[float]:
    """Per-bin peak amplitude of 16-bit LE mono PCM, normalised to 0..1 (3 decimals)."""
    if bins <= 0:
        raise ValueError("bins must be positive")
    if len(pcm) < 2:
        return [0.0] * bins
    x = np.abs(np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.int32))
    edges = np.linspace(0, len(x), bins + 1).astype(int)
    out = []
    for i in range(bins):
        seg = x[edges[i]:edges[i + 1]]
        out.append(round(float(seg.max()) / 32768.0, 3) if len(seg) else 0.0)
    return out
