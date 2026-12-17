"""Caller speech: each distinct question is synthesised once, cached on disk, then replayed.

Every caller asks the same questions, so one synthesis per question serves all of them:
the audio is identical to what a per-caller call to the speech service would return, at
1/N of the cost. The cache is keyed by text, language, speaker and sample rate, so a rerun
(or a worker process) reuses the files.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable, Dict, Iterable, List, Optional, Tuple, Union

import httpx

from apps.simulator import audio, protocol

from . import pipecat_wire
from apps.simulator.caller_speech import SpeechSynthesisError, sarvam_tts

from .script import Question

SynthFn = Callable[[str, str, int], Awaitable[bytes]]   # (text, language, sample_rate) -> PCM16 mono
FRAME_MS = 20
_RETRYABLE = ("HTTP 429", "HTTP 5", "Could not reach")


class SpeechError(RuntimeError):
    """One or more questions could not be turned into speech."""


def cache_file(directory: Path, question: Question, speaker: str, sample_rate: int) -> Path:
    digest = hashlib.sha1(
        f"{question.language}\0{speaker}\0{sample_rate}\0{question.text}".encode("utf-8")).hexdigest()
    return Path(directory) / f"{digest[:20]}.wav"


def read_wav(path: Path, sample_rate: int) -> bytes:
    with wave.open(str(path), "rb") as w:
        if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != sample_rate:
            raise SpeechError(f"{path.name}: expected {sample_rate} Hz mono 16-bit audio")
        return w.readframes(w.getnframes())


def _valid(path: Path, sample_rate: int) -> bool:
    try:
        return len(read_wav(path, sample_rate)) > 0
    except (OSError, EOFError, wave.Error, SpeechError):
        return False


class SarvamSynth:
    """``SynthFn`` backed by Sarvam Bulbul; one shared HTTP client for the whole run."""

    def __init__(self, api_key: str, speaker: str = "shubh"):
        self.api_key, self.speaker = api_key, speaker
        self._http: Optional[httpx.AsyncClient] = None

    async def __aenter__(self) -> "SarvamSynth":
        self._http = httpx.AsyncClient(timeout=40)
        return self

    async def __aexit__(self, *exc) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def __call__(self, text: str, language: str, sample_rate: int) -> bytes:
        return await sarvam_tts(text, language, sample_rate, self.api_key,
                                speaker=self.speaker, http=self._http)


class SpeechCache:
    def __init__(self, directory, speaker: str, synth: SynthFn, *, concurrency: int = 4,
                 retries: int = 4, backoff_s: float = 1.0):
        self.dir = Path(directory)
        self.speaker, self.synth = speaker, synth
        self.concurrency, self.retries, self.backoff_s = concurrency, retries, backoff_s
        self.synthesised = 0
        self.reused = 0

    async def _one(self, q: Question, sample_rate: int, sem: asyncio.Semaphore) -> Optional[str]:
        path = cache_file(self.dir, q, self.speaker, sample_rate)
        if _valid(path, sample_rate):
            self.reused += 1
            return None
        async with sem:
            last: Optional[Exception] = None
            for attempt in range(self.retries + 1):
                try:
                    pcm = await self.synth(q.text, q.language, sample_rate)
                    if not pcm:
                        raise SpeechSynthesisError("the speech service returned no audio")
                    tmp = path.with_suffix(f".{os.getpid()}.tmp")
                    audio.write_wav(tmp, pcm, sample_rate)
                    os.replace(tmp, path)
                    self.synthesised += 1
                    return None
                except SpeechSynthesisError as e:
                    last = e
                    if attempt == self.retries or not any(m in str(e) for m in _RETRYABLE):
                        break
                    await asyncio.sleep(self.backoff_s * 2 ** attempt)
            return f"question {q.index + 1}: {last}"

    async def ensure(self, questions: Iterable[Question], sample_rate: int) -> None:
        """Make sure every distinct question has its audio file; raise listing any that failed."""
        self.dir.mkdir(parents=True, exist_ok=True)
        unique: Dict[str, Question] = {}
        for q in questions:
            unique.setdefault(q.key(), q)
        sem = asyncio.Semaphore(self.concurrency)
        problems = [p for p in await asyncio.gather(*(self._one(q, sample_rate, sem)
                                                      for q in unique.values())) if p]
        if problems:
            shown = "; ".join(problems[:5]) + (f"; and {len(problems) - 5} more" if len(problems) > 5 else "")
            raise SpeechError(f"could not synthesise {len(problems)} question(s): {shown}")


@dataclass
class Utterance:
    """One question as ready-to-send 20 ms wire frames (and their PCM for the recording)."""
    messages: List[Union[str, bytes]]
    pcm: List[bytes]
    total_ms: float

    def __len__(self) -> int:
        return len(self.messages)


class SpeechBank:
    """Everything a worker sends, encoded once and shared by all of its callers."""

    def __init__(self, sample_rate: int, codec: str, keep_pcm: bool):
        self.sr, self.codec, self.keep_pcm = sample_rate, codec, keep_pcm
        self.frame_bytes = int(sample_rate * FRAME_MS / 1000) * 2
        silent = audio.silence(FRAME_MS, sample_rate)
        self.silence_msg = self._media(silent)
        self.silence_pcm = silent
        self._by_key: Dict[str, Utterance] = {}

    def _media(self, pcm: bytes) -> Union[str, bytes]:
        """One 20 ms frame in the callee's wire format."""
        if self.codec == pipecat_wire.PIPECAT:
            return pipecat_wire.encode_audio(pcm, self.sr)
        return protocol.media_msg(pcm, codec=self.codec, sample_rate=self.sr)

    def _encode(self, pcm: bytes) -> Utterance:
        messages, chunks = [], []
        for c in audio.chunk(pcm, self.sr, FRAME_MS):
            if len(c) < self.frame_bytes:
                c = c + b"\x00" * (self.frame_bytes - len(c))
            messages.append(self._media(c))
            if self.keep_pcm:
                chunks.append(c)
        return Utterance(messages, chunks, len(messages) * FRAME_MS)

    @classmethod
    def load(cls, directory, questions: Iterable[Question], speaker: str, sample_rate: int,
             codec: str, keep_pcm: bool) -> "SpeechBank":
        bank = cls(sample_rate, codec, keep_pcm)
        for q in questions:
            if q.key() in bank._by_key:
                continue
            path = cache_file(Path(directory), q, speaker, sample_rate)
            try:
                bank._by_key[q.key()] = bank._encode(read_wav(path, sample_rate))
            except (OSError, EOFError, wave.Error) as e:
                raise SpeechError(f"missing speech for question {q.index + 1}: {path.name} ({e})") from e
        return bank

    @classmethod
    def from_pcm(cls, mapping: Dict[Question, bytes], sample_rate: int, codec: str,
                 keep_pcm: bool = True) -> "SpeechBank":
        """Build a bank straight from PCM (used by tests and one-off scripts)."""
        bank = cls(sample_rate, codec, keep_pcm)
        for q, pcm in mapping.items():
            bank._by_key[q.key()] = bank._encode(pcm)
        return bank

    def utterance(self, q: Question) -> Utterance:
        return self._by_key[q.key()]

    def __contains__(self, q: Question) -> bool:
        return q.key() in self._by_key
