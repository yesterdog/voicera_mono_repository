"""Speak a line that may mix languages, returning the audio and how it was split."""
import asyncio
from typing import Any, Awaitable, Callable, Dict, List, Tuple

from .caller_speech import SpeechSynthesisError
from .languages import segment_by_language

SynthFn = Callable[[str, str, int], Awaitable[bytes]]   # (text, language, sample_rate) -> PCM16


async def speak_mixed(synth: SynthFn, text: str, base_language: str,
                      sample_rate: int) -> Tuple[bytes, List[Dict[str, Any]]]:
    """PCM16 of ``text`` with each run of words in the language of its script, plus the runs.

    The runs are synthesised at the same time and joined in text order. If any run cannot be
    spoken the whole line fails, so a half-spoken sentence is never sent.
    """
    segments = segment_by_language(text, base_language)
    if not segments:
        raise SpeechSynthesisError("There is nothing to say: the line is empty.")
    pcms = await asyncio.gather(*(synth(s.text, s.language, sample_rate) for s in segments))
    return b"".join(pcms), [{"language": s.language, "text": s.text} for s in segments]
