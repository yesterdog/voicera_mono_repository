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


BODHAN_TTS_URL = "https://api.bodhan.ai/v1/audio/speech"
BODHAN_TTS_MODEL = "IndicSpeak-v2"
BODHAN_DEFAULT_VOICES = {   # a male voice per language from the Bodhan early-access guide
    # English: the guide's s_* English voices returned HTTP 500 for every request on 2026-12-27 (a male and a
    # female one, repeatedly), while amit speaks English ({"language": "en"}) fine, so amit is the default.
    # Only en and hi were tried against the live service; the others are the guide's voices, untried.
    "en": "amit", "hi": "amit", "mr": "chinmay", "bn": "sourav", "ta": "arun", "te": "vamsi",
    "gu": "parth", "kn": "adarsh", "ml": "kiran", "pa": "manpreet",
}


def bodhan_voice(language: str, voice: Optional[str]) -> str:
    """The Bodhan voice to use: the one asked for, else a default male voice for the language."""
    if voice:
        return voice
    try:
        return BODHAN_DEFAULT_VOICES[language]
    except KeyError:
        raise SpeechSynthesisError(f"Bodhan has no default voice for language {language!r}; pass --speaker") from None


def resample_pcm16(pcm: bytes, src_rate: int, dst_rate: int) -> bytes:
    """16-bit mono PCM from ``src_rate`` to ``dst_rate`` with a low-pass filter (no scipy needed)."""
    if src_rate == dst_rate or not pcm:
        return pcm
    import math
    import numpy as np
    x = np.frombuffer(pcm[:len(pcm) // 2 * 2], dtype="<i2").astype(np.float64)
    g = math.gcd(src_rate, dst_rate)
    up, down = dst_rate // g, src_rate // g
    taps = 100 * max(up, down) + 1                      # windowed-sinc low-pass, cut at the lower Nyquist
    cutoff = 0.95 * 0.5 / max(up, down)                 # in cycles per sample of the up-sampled signal
    n = np.arange(taps) - taps // 2
    h = np.sinc(2 * cutoff * n) * 2 * cutoff * np.kaiser(taps, 8.6) * up
    stuffed = np.zeros(len(x) * up)
    stuffed[::up] = x
    y = np.convolve(stuffed, h, mode="same")[::down]
    return np.clip(np.rint(y), -32768, 32767).astype("<i2").tobytes()


def pcm_from_streamed_wav(data: bytes) -> Tuple[bytes, int]:
    """(16-bit mono PCM, sample rate) from a WAV that may have dummy sizes, as a streamed reply does."""
    if len(data) < 12 or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        raise SpeechSynthesisError("Bodhan text-to-speech did not return a WAV file")
    pos, rate = 12, None
    while pos + 8 <= len(data):
        chunk, size = data[pos:pos + 4], int.from_bytes(data[pos + 4:pos + 8], "little")
        body = pos + 8
        if chunk == b"fmt " and size >= 16:
            fmt, channels = int.from_bytes(data[body:body + 2], "little"), int.from_bytes(data[body + 2:body + 4], "little")
            rate, bits = int.from_bytes(data[body + 4:body + 8], "little"), int.from_bytes(data[body + 14:body + 16], "little")
            if fmt != 1 or channels != 1 or bits != 16:
                raise SpeechSynthesisError("Bodhan returned audio that is not 16-bit mono PCM")
        elif chunk == b"data":
            if rate is None:
                raise SpeechSynthesisError("Bodhan WAV has no fmt chunk")
            pcm = data[body:]
            return pcm[:len(pcm) // 2 * 2], rate
        pos = body + size + (size & 1)
    raise SpeechSynthesisError("Bodhan WAV has no audio")


class BodhanSynth:
    """``SynthFn`` backed by Bodhan IndicSpeak-v2 (POST /v1/audio/speech, 24 kHz WAV), resampled to the call's rate."""

    def __init__(self, api_key: str, voice: Optional[str] = None, *, pace: str = "moderate",
                 url: str = BODHAN_TTS_URL, http: Optional[httpx.AsyncClient] = None):
        self.api_key, self.voice, self.pace, self.url = api_key, voice, pace, url
        self._http, self._owns = http, http is None

    async def __aenter__(self) -> "BodhanSynth":
        if self._http is None:
            self._http = httpx.AsyncClient(timeout=60)
        return self

    async def __aexit__(self, *exc) -> None:
        if self._owns and self._http is not None:
            await self._http.aclose()

    async def __call__(self, text: str, language: str, sample_rate: int) -> bytes:
        if not self.api_key:
            raise SpeechSynthesisError(
                "No Bodhan API key is configured; export BODHAN_TTS_API_KEY (a key made for IndicSpeak-v2)")
        import json
        body = {"model": BODHAN_TTS_MODEL, "input": text, "voice": bodhan_voice(language, self.voice),
                "instructions": json.dumps({"language": language, "pace": self.pace})}
        client = self._http or httpx.AsyncClient(timeout=60)
        try:
            res = await client.post(self.url, json=body, headers={"Authorization": f"Bearer {self.api_key}"})
        except httpx.HTTPError as e:
            raise SpeechSynthesisError(f"Could not reach Bodhan text-to-speech: {type(e).__name__}") from e
        finally:
            if self._http is None:
                await client.aclose()
        if res.status_code != 200:
            raise SpeechSynthesisError(f"Bodhan text-to-speech returned HTTP {res.status_code}")
        pcm, rate = pcm_from_streamed_wav(res.content)
        return resample_pcm16(pcm, rate, sample_rate)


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
