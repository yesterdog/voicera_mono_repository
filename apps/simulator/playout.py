"""Model what the caller would actually *hear*.

The bot streams TTS faster than real time, so frame arrival != audibility.
Frames queue and play serially; `clearAudio` discards what has not played yet.
Interruption analysis must run on this, not on arrival times.
"""
from typing import List, Optional, Tuple

import numpy as np

from . import audio

BLOCK_MS = 10
# Silence shorter than this does not end a speech run. The ONE definition used both to
# time a barge-in (current_run_ms) and to verify it (run_end_ms, verifier).
DEFAULT_MERGE_GAP_MS = 100
# Audio arrives in ~20 ms packets, so "now" often lands just past the last received
# block of a bot that is still talking. Two packets of slack: that is arrival jitter,
# not silence.
JITTER_TOLERANCE_MS = 40
# Natural speech pauses between words and phrases are 150-500 ms. Judging whether the bot
# is *mid-utterance* (speaking when interrupted) must bridge them; judging where audio
# *stopped* must not, or a reply after a cut would be merged into the cut speech.
UTTERANCE_GAP_MS = 600


class _Seg:
    __slots__ = ("start", "pcm")

    def __init__(self, start: float, pcm: bytes):
        self.start, self.pcm = start, pcm


class Playout:
    def __init__(self, sample_rate: int = 16000):
        self.sr = sample_rate
        self._segs: List[_Seg] = []
        self._queue_end = 0.0

    def on_audio(self, t_ms: float, pcm: bytes) -> None:
        if not pcm:
            return
        start = max(t_ms, self._queue_end)
        self._segs.append(_Seg(start, pcm))
        self._queue_end = start + audio.pcm_ms(pcm, self.sr)

    def on_clear(self, t_ms: float) -> None:
        kept = []
        for s in self._segs:
            if s.start >= t_ms:
                continue
            end = s.start + audio.pcm_ms(s.pcm, self.sr)
            if end > t_ms:
                n = int((t_ms - s.start) * self.sr / 1000) * 2
                s.pcm = s.pcm[:n]
                if not s.pcm:
                    continue
            kept.append(s)
        self._segs = kept
        self._queue_end = min(self._queue_end, t_ms)

    # ---- analysis ----
    def _audible_blocks(self) -> List[Tuple[float, float]]:
        out = []
        size = int(self.sr * BLOCK_MS / 1000) * 2
        for s in self._segs:
            for i in range(0, len(s.pcm), size):
                blk = s.pcm[i:i + size]
                if not audio.is_silent(blk):
                    a = s.start + i / 2 / self.sr * 1000
                    out.append((a, a + audio.pcm_ms(blk, self.sr)))
        return out

    def speech_intervals(self, merge_gap_ms: float = DEFAULT_MERGE_GAP_MS) -> List[Tuple[float, float]]:
        merged: List[List[float]] = []
        for a, b in sorted(self._audible_blocks()):
            if merged and a - merged[-1][1] <= merge_gap_ms:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        return [(a, b) for a, b in merged]

    def is_audible_at(self, t_ms: float) -> bool:
        return any(a <= t_ms < b for a, b in self._audible_blocks())

    def audible_between(self, start_ms: float, end_ms: float) -> bool:
        """Is any audible audio playing within ``[start_ms, end_ms)``?"""
        return any(a < end_ms and b > start_ms for a, b in self._audible_blocks())

    def last_audible_end_ms_before(self, t_ms: float) -> Optional[float]:
        """End of the latest audible audio that began before ``t_ms`` (capped at ``t_ms``)."""
        ends = [min(b, t_ms) for a, b in self._audible_blocks() if a < t_ms]
        return max(ends) if ends else None

    def last_audible_end_ms(self) -> Optional[float]:
        blocks = self._audible_blocks()
        return max(b for _, b in blocks) if blocks else None

    def _run_containing(self, t_ms: float, merge_gap_ms: float) -> Optional[Tuple[float, float]]:
        for a, b in self.speech_intervals(merge_gap_ms):
            if a <= t_ms < b + JITTER_TOLERANCE_MS:
                return a, b
        return None

    def run_end_ms(self, t_ms: float, merge_gap_ms: float = DEFAULT_MERGE_GAP_MS) -> Optional[float]:
        run = self._run_containing(t_ms, merge_gap_ms)
        return run[1] if run else None

    def current_run_ms(self, t_ms: float, merge_gap_ms: float = DEFAULT_MERGE_GAP_MS) -> float:
        run = self._run_containing(t_ms, merge_gap_ms)
        return t_ms - run[0] if run else 0.0

    def render(self, total_ms: float) -> bytes:
        n = int(self.sr * total_ms / 1000)
        out = np.zeros(n, dtype="<i2")
        for s in self._segs:
            a = int(round(s.start * self.sr / 1000))
            if a >= n:
                continue
            x = np.frombuffer(s.pcm, dtype="<i2")[: n - a]
            out[a:a + len(x)] = x
        return out.tobytes()
