"""Speech for the simulated caller: Sarvam Bulbul text-to-speech over REST."""
import base64
import binascii
import io
import wave
from typing import Optional

import httpx

from . import languages

SARVAM_TTS_URL = "https://api.sarvam.ai/text-to-speech"
DEFAULT_SPEAKER = "shubh"


class SpeechSynthesisError(RuntimeError):
    """The caller's line could not be synthesised. Messages never contain the API key."""


async def sarvam_tts(text: str, language: str, sample_rate: int, api_key: str, *,
                     speaker: str = DEFAULT_SPEAKER,
                     http: Optional[httpx.AsyncClient] = None) -> bytes:
    """Return 16-bit mono PCM of ``text`` at exactly ``sample_rate``."""
    if not api_key:
        raise SpeechSynthesisError(
            "No Sarvam API key is configured for this organisation; add it under Integrations "
            "so the simulated caller can speak.")
    try:
        code = languages.get(language).sarvam_code
    except languages.UnknownLanguage:
        raise SpeechSynthesisError(f"Caller speech does not support language {language!r}") from None
    body = {"text": text, "target_language_code": code, "speaker": speaker,
            "model": "bulbul:v3", "speech_sample_rate": sample_rate, "pace": 1.0}
    owns = http is None
    client = http or httpx.AsyncClient(timeout=40)
    try:
        try:
            res = await client.post(SARVAM_TTS_URL, json=body,
                                    headers={"api-subscription-key": api_key})
        except httpx.HTTPError as e:
            raise SpeechSynthesisError(f"Could not reach Sarvam text-to-speech: {type(e).__name__}") from e
    finally:
        if owns:
            await client.aclose()
    if res.status_code != 200:
        raise SpeechSynthesisError(f"Sarvam text-to-speech returned HTTP {res.status_code}")
    return _pcm_from_response(res, sample_rate)


def _pcm_from_response(res: httpx.Response, sample_rate: int) -> bytes:
    try:
        audios = res.json()["audios"]
        wav = base64.b64decode(audios[0], validate=True)
        with wave.open(io.BytesIO(wav)) as w:
            if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() != sample_rate:
                raise SpeechSynthesisError(
                    f"Sarvam returned {w.getframerate()} Hz/{w.getnchannels()} ch audio, "
                    f"expected {sample_rate} Hz mono")
            return w.readframes(w.getnframes())
    except SpeechSynthesisError:
        raise
    except (KeyError, IndexError, TypeError, ValueError, binascii.Error, wave.Error, EOFError) as e:
        raise SpeechSynthesisError("Sarvam text-to-speech returned an unreadable response") from e
