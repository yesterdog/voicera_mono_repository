"""Constant-memory call recording: one stereo WAV, caller on the left, agent on the right."""
from __future__ import annotations

import wave
from pathlib import Path
from typing import Optional

import numpy as np

FLUSH_BYTES = 64 * 1024


class StereoRecorder:
    """Writes the call as it happens, one 20 ms frame pair at a time.

    The caller feeds exactly one caller frame and one agent frame per tick, so both tracks
    stay aligned by construction and memory use does not grow with the length of the call.
    Writing stops quietly at ``cap_bytes`` (``truncated`` is then True).
    """

    def __init__(self, path, sample_rate: int, cap_bytes: int = 0):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.sample_rate = sample_rate
        self.cap_bytes = cap_bytes
        self.bytes_written = 0
        self.truncated = False
        self._buf = bytearray()
        self._wav: Optional[wave.Wave_write] = wave.open(str(self.path), "wb")
        self._wav.setnchannels(2)
        self._wav.setsampwidth(2)
        self._wav.setframerate(sample_rate)

    def write(self, caller_pcm: bytes, agent_pcm: bytes) -> None:
        if self._wav is None or self.truncated:
            return
        n = max(len(caller_pcm), len(agent_pcm)) // 2
        left = np.zeros(n, dtype="<i2")
        right = np.zeros(n, dtype="<i2")
        if caller_pcm:
            left[: len(caller_pcm) // 2] = np.frombuffer(caller_pcm, dtype="<i2")
        if agent_pcm:
            right[: len(agent_pcm) // 2] = np.frombuffer(agent_pcm, dtype="<i2")
        frame = np.empty(2 * n, dtype="<i2")
        frame[0::2], frame[1::2] = left, right
        data = frame.tobytes()
        if self.cap_bytes and self.bytes_written + len(self._buf) + len(data) > self.cap_bytes:
            self.truncated = True
            return
        self._buf += data
        if len(self._buf) >= FLUSH_BYTES:
            self._flush()

    def _flush(self) -> None:
        if self._wav is not None and self._buf:
            self._wav.writeframes(bytes(self._buf))
            self.bytes_written += len(self._buf)
            self._buf.clear()

    def close(self) -> int:
        """Finish the file (patches the WAV header) and return the audio bytes written."""
        if self._wav is not None:
            self._flush()
            self._wav.close()
            self._wav = None
        return self.bytes_written
