"""16-bit little-endian mono PCM helpers."""
import math
import wave
from pathlib import Path
from typing import Iterator

import numpy as np

DEFAULT_SILENCE_RMS = 300.0


def pcm_ms(pcm: bytes, sr: int) -> float:
    return len(pcm) / 2 / sr * 1000


def silence(ms: float, sr: int) -> bytes:
    return b"\x00\x00" * int(sr * ms / 1000)


def tone(ms: float, sr: int, freq: float = 440.0, amp: int = 8000) -> bytes:
    n = int(sr * ms / 1000)
    t = np.arange(n) / sr
    return (amp * np.sin(2 * math.pi * freq * t)).astype("<i2").tobytes()


def rms(pcm: bytes) -> float:
    if not pcm:
        return 0.0
    a = np.frombuffer(pcm, dtype="<i2").astype(np.float64)
    return float(np.sqrt(np.mean(a * a)))


def is_silent(pcm: bytes, threshold: float = DEFAULT_SILENCE_RMS) -> bool:
    return rms(pcm) < threshold


def chunk(pcm: bytes, sr: int, ms: int = 20) -> Iterator[bytes]:
    size = int(sr * ms / 1000) * 2
    for i in range(0, len(pcm), size):
        yield pcm[i:i + size]


def write_wav(path, pcm: bytes, sr: int) -> None:
    with wave.open(str(Path(path)), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm)


def mix(a: bytes, b: bytes) -> bytes:
    n = max(len(a), len(b)) // 2
    x = np.zeros(n, dtype=np.int32)
    y = np.zeros(n, dtype=np.int32)
    x[: len(a) // 2] = np.frombuffer(a, dtype="<i2")
    y[: len(b) // 2] = np.frombuffer(b, dtype="<i2")
    return np.clip(x + y, -32768, 32767).astype("<i2").tobytes()
