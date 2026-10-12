"""The languages the simulated caller can speak, and how a mixed-language line is split.

A person steering a call may type a line that mixes languages ("मुझे अपनी EMI की due date
बताइए"). Each run of words is spoken in the language of its script, so Hindi with English
interspersed sounds like a person code-switching rather than one voice mangling the other language.
"""
import unicodedata
from dataclasses import dataclass
from typing import Dict, List, Optional


class UnknownLanguage(ValueError):
    pass


@dataclass(frozen=True)
class Language:
    code: str          # the agent's canonical language id
    name: str
    sarvam_code: str   # target_language_code for Sarvam speech
    script: str


_LANGUAGES = (
    Language("hi", "Hindi", "hi-IN", "Devanagari"),
    Language("mr", "Marathi", "mr-IN", "Devanagari"),
    Language("en", "English", "en-IN", "Latin"),
    Language("bn", "Bengali", "bn-IN", "Bengali"),
    Language("ta", "Tamil", "ta-IN", "Tamil"),
    Language("te", "Telugu", "te-IN", "Telugu"),
    Language("gu", "Gujarati", "gu-IN", "Gujarati"),
    Language("kn", "Kannada", "kn-IN", "Kannada"),
    Language("ml", "Malayalam", "ml-IN", "Malayalam"),
    Language("pa", "Punjabi", "pa-IN", "Gurmukhi"),
)
_BY_CODE: Dict[str, Language] = {lang.code: lang for lang in _LANGUAGES}

_BLOCKS = (   # (first, last, script)
    (0x0900, 0x097F, "Devanagari"), (0x0980, 0x09FF, "Bengali"), (0x0A00, 0x0A7F, "Gurmukhi"),
    (0x0A80, 0x0AFF, "Gujarati"), (0x0B80, 0x0BFF, "Tamil"), (0x0C00, 0x0C7F, "Telugu"),
    (0x0C80, 0x0CFF, "Kannada"), (0x0D00, 0x0D7F, "Malayalam"),
)


def codes() -> List[str]:
    return [lang.code for lang in _LANGUAGES]


def get(code: str) -> Language:
    try:
        return _BY_CODE[code]
    except KeyError:
        raise UnknownLanguage(f"unknown language {code!r}; expected one of {codes()}") from None


def script_of(ch: str) -> Optional[str]:
    """The script a letter (or its vowel sign) is written in; None for digits, punctuation, spaces
    and letters of scripts the caller cannot speak."""
    if unicodedata.category(ch)[0] not in "LM":
        return None
    cp = ord(ch)
    if cp < 0x250:
        return "Latin" if ch.isalpha() else None
    for first, last, script in _BLOCKS:
        if first <= cp <= last:
            return script
    return None


@dataclass(frozen=True)
class Segment:
    language: str
    text: str


def _language_for(script: str, base: Language) -> str:
    if base.script == script:
        return base.code
    return next(lang.code for lang in _LANGUAGES if lang.script == script)


def segment_by_language(text: str, base_language: str) -> List[Segment]:
    """Split ``text`` into runs, each spoken in the language of its script.

    Digits, punctuation and spaces stay with the words next to them; letters of scripts the caller
    cannot speak stay in whatever language surrounds them. Where two languages share a script
    (Hindi and Marathi), ``base_language`` decides.
    """
    base = get(base_language)
    runs: List[List[str]] = []          # [script, text]
    prefix = ""
    for ch in text:
        script = script_of(ch)
        if script is None:
            if runs:
                runs[-1][1] += ch
            else:
                prefix += ch
        elif runs and runs[-1][0] == script:
            runs[-1][1] += ch
        else:
            runs.append([script, (prefix if not runs else "") + ch])
    if not runs:
        stripped = text.strip()
        return [Segment(base.code, stripped)] if stripped else []
    segments: List[Segment] = []
    for script, chunk in runs:
        language, chunk = _language_for(script, base), chunk.strip()
        if not chunk:
            continue
        if segments and segments[-1].language == language:
            segments[-1] = Segment(language, f"{segments[-1].text} {chunk}")
        else:
            segments.append(Segment(language, chunk))
    return segments
