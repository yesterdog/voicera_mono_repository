"""Built-in simulation presets: what the simulated caller does and says.

A preset names a *kind* of check (a barge-in, or a backchannel that must not
interrupt) and the caller's line in each supported language.
"""
from dataclasses import dataclass
from typing import Dict, List, Tuple

from . import languages
from .languages import UnknownLanguage  # noqa: F401  (re-exported: one class for both errors)

LANGUAGES = tuple(languages.codes())


class UnknownPreset(ValueError):
    pass


@dataclass(frozen=True)
class Preset:
    id: str
    label: str
    description: str
    kind: str                     # "barge_in" | "backchannel" | "steered": selects the verdict
    utterances: Dict[str, str]    # language -> what the caller says
    trigger_after_ms: int         # caller speaks once the agent has talked this long

    def to_dict(self) -> dict:
        return {
            "id": self.id, "label": self.label, "description": self.description,
            "kind": self.kind, "languages": [c for c in LANGUAGES if c in self.utterances],
            "trigger_after_ms": self.trigger_after_ms,
        }


# The caller's lines. Hindi and Marathi were written with native speakers in mind; the other
# languages are drafts that should be reviewed by a native speaker before they are relied on.
_INTERRUPTION: Dict[str, str] = {   # "Wait, I have something to ask."
    "hi": "रुकिए, मुझे कुछ पूछना है।",
    "mr": "थांबा, मला काहीतरी विचारायचं आहे.",
    "en": "Wait, I need to ask something.",
    "bn": "দাঁড়ান, আমার একটা প্রশ্ন আছে।",
    "ta": "கொஞ்சம் நில்லுங்கள், எனக்கு ஒரு கேள்வி இருக்கிறது.",
    "te": "ఆగండి, నాకు ఒక ప్రశ్న ఉంది.",
    "gu": "ઊભા રહો, મારે કંઈક પૂછવું છે.",
    "kn": "ನಿಲ್ಲಿಸಿ, ನನಗೆ ಒಂದು ಪ್ರಶ್ನೆ ಇದೆ.",
    "ml": "ഒരു നിമിഷം, എനിക്കൊരു ചോദ്യമുണ്ട്.",
    "pa": "ਰੁਕੋ, ਮੈਨੂੰ ਕੁਝ ਪੁੱਛਣਾ ਹੈ।",
}
_ACKNOWLEDGEMENT: Dict[str, str] = {   # "Yes." — a sound that must not interrupt
    "hi": "हाँ।", "mr": "हो.", "en": "Yes.", "bn": "হ্যাঁ।", "ta": "ஆமாம்.", "te": "అవును.",
    "gu": "હા.", "kn": "ಹೌದು.", "ml": "അതെ.", "pa": "ਹਾਂ ਜੀ।",
}

_PRESETS: Tuple[Preset, ...] = (
    Preset(
        id="barge_in",
        label="Barge-in",
        description="The caller interrupts the agent mid-sentence with a real question. "
                    "The agent should stop quickly and answer.",
        kind="barge_in",
        utterances=_INTERRUPTION,
        trigger_after_ms=2500,
    ),
    Preset(
        id="backchannel",
        label="Backchannel (should not interrupt)",
        description="The caller makes a short acknowledging sound while the agent talks. "
                    "A well-tuned agent keeps going.",
        kind="backchannel",
        utterances=_ACKNOWLEDGEMENT,
        trigger_after_ms=2500,
    ),
    Preset(
        id="call",
        label="Call",
        description="A call to your agent. By default the caller just listens; tick what to test, and "
                    "step in by hand at any time.",
        kind="call",
        utterances=_INTERRUPTION,
        trigger_after_ms=0,
    ),
    Preset(
        id="steered",
        label="Assisted (you steer the caller)",
        description="You decide what the caller says and when to interrupt, while the call is live. "
                    "The last interruption you make is verified like an automatic barge-in.",
        kind="steered",
        utterances=_INTERRUPTION,
        trigger_after_ms=0,
    ),
)


# Said when the agent's greeting is too short to interrupt: asks it to say more, so
# there is a long answer to barge in on. Not part of the check itself.
_PRIMING_LINES: Dict[str, str] = {   # "Yes, please tell me in detail."
    "hi": "जी, कृपया मुझे विस्तार से बताइए।",
    "mr": "हो, कृपया मला सविस्तर सांगा.",
    "en": "Yes, please tell me in detail.",
    "bn": "হ্যাঁ, দয়া করে বিস্তারিত বলুন।",
    "ta": "ஆம், தயவுசெய்து விரிவாகச் சொல்லுங்கள்.",
    "te": "అవును, దయచేసి వివరంగా చెప్పండి.",
    "gu": "હા, કૃપા કરીને વિગતવાર કહો.",
    "kn": "ಹೌದು, ದಯವಿಟ್ಟು ವಿವರವಾಗಿ ಹೇಳಿ.",
    "ml": "അതെ, ദയവായി വിശദമായി പറയൂ.",
    "pa": "ਹਾਂ, ਕਿਰਪਾ ਕਰਕੇ ਵਿਸਥਾਰ ਨਾਲ ਦੱਸੋ।",
}


_CONTINUE_LINES: Dict[str, str] = {   # "Okay, please go on." — a full sentence, so the agent treats it as a turn
    "hi": "ठीक है, आगे बताइए।",
    "mr": "ठीक आहे, पुढे सांगा.",
    "en": "Okay, please go on.",
    "bn": "ঠিক আছে, বলতে থাকুন।",
    "ta": "சரி, தயவுசெய்து தொடருங்கள்.",
    "te": "సరే, దయచేసి చెప్పండి.",
    "gu": "ઠીક છે, આગળ કહો.",
    "kn": "ಸರಿ, ದಯವಿಟ್ಟು ಮುಂದುವರಿಸಿ.",
    "ml": "ശരി, ദയവായി തുടരൂ.",
    "pa": "ਠੀਕ ਹੈ, ਅੱਗੇ ਦੱਸੋ।",
}


_FOLLOWUP_LINES: Dict[str, str] = {   # "Can you explain that again in simple words?" — about the agent's last answer
    "hi": "क्या आप यह आसान शब्दों में फिर से समझा सकते हैं?",
    "mr": "तुम्ही हे सोप्या शब्दांत पुन्हा समजावून सांगाल का?",
    "en": "Can you explain that again in simple words?",
    "bn": "আপনি কি এটা সহজ কথায় আবার বুঝিয়ে বলতে পারবেন?",
    "ta": "இதை எளிய வார்த்தைகளில் மீண்டும் விளக்க முடியுமா?",
    "te": "మీరు దీన్ని సులభమైన మాటల్లో మళ్లీ వివరించగలరా?",
    "gu": "શું તમે આ સરળ શબ્દોમાં ફરીથી સમજાવી શકો?",
    "kn": "ನೀವು ಇದನ್ನು ಸರಳ ಮಾತುಗಳಲ್ಲಿ ಮತ್ತೊಮ್ಮೆ ವಿವರಿಸಬಹುದೇ?",
    "ml": "ഇത് ലളിതമായ വാക്കുകളിൽ ഒന്നുകൂടി വിശദീകരിക്കാമോ?",
    "pa": "ਕੀ ਤੁਸੀਂ ਇਹ ਸੌਖੇ ਸ਼ਬਦਾਂ ਵਿੱਚ ਦੁਬਾਰਾ ਸਮਝਾ ਸਕਦੇ ਹੋ?",
}


def followup_line(language: str) -> str:
    """The generic follow-up question, asked about whatever the agent has just said."""
    line = _FOLLOWUP_LINES.get(language)
    if not line:
        raise UnknownLanguage(f"no follow-up line for language {language!r}")
    return line


def continue_line(language: str) -> str:
    line = _CONTINUE_LINES.get(language)
    if not line:
        raise UnknownLanguage(f"no continue line for language {language!r}")
    return line


def priming_line(language: str) -> str:
    line = _PRIMING_LINES.get(language)
    if not line:
        raise UnknownLanguage(f"no priming line for language {language!r}")
    return line


def interruption_line(language: str) -> str:
    """The short question the caller interrupts with, unless the plan supplies its own words."""
    line = _INTERRUPTION.get(language)
    if not line:
        raise UnknownLanguage(f"no interruption line for language {language!r}")
    return line


def acknowledgement_line(language: str) -> str:
    """The sound the caller makes in a backchannel test."""
    line = _ACKNOWLEDGEMENT.get(language)
    if not line:
        raise UnknownLanguage(f"no acknowledgement line for language {language!r}")
    return line


def list_presets() -> List[Preset]:
    return list(_PRESETS)


def get_preset(preset_id: str) -> Preset:
    for p in _PRESETS:
        if p.id == preset_id:
            return p
    raise UnknownPreset(f"unknown preset {preset_id!r}; expected one of {[p.id for p in _PRESETS]}")


def resolve(preset_id: str, language: str) -> Tuple[Preset, str]:
    preset = get_preset(preset_id)
    text = preset.utterances.get(language)
    if not text:
        raise UnknownLanguage(f"preset {preset_id!r} has no line for language {language!r}")
    return preset, text
