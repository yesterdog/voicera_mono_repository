"""Built-in simulation presets: what the simulated caller does and says.

A preset names a *kind* of check (a barge-in, or a backchannel that must not
interrupt) and the caller's line in each supported language.
"""
from dataclasses import dataclass
from typing import Dict, List, Tuple

LANGUAGES = ("hi", "mr")


class UnknownPreset(ValueError):
    pass


class UnknownLanguage(ValueError):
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
            "kind": self.kind, "languages": sorted(self.utterances),
            "trigger_after_ms": self.trigger_after_ms,
        }


_PRESETS: Tuple[Preset, ...] = (
    Preset(
        id="barge_in",
        label="Barge-in",
        description="The caller interrupts the agent mid-sentence with a real question. "
                    "The agent should stop quickly and answer.",
        kind="barge_in",
        utterances={
            "hi": "रुकिए, मुझे कुछ पूछना है।",
            "mr": "थांबा, मला काहीतरी विचारायचं आहे.",
        },
        trigger_after_ms=2500,
    ),
    Preset(
        id="backchannel",
        label="Backchannel (should not interrupt)",
        description="The caller makes a short acknowledging sound while the agent talks. "
                    "A well-tuned agent keeps going.",
        kind="backchannel",
        utterances={"hi": "हाँ।", "mr": "हो."},
        trigger_after_ms=2500,
    ),
    Preset(
        id="steered",
        label="Assisted (you steer the caller)",
        description="You decide what the caller says and when to interrupt, while the call is live. "
                    "The last interruption you make is verified like an automatic barge-in.",
        kind="steered",
        utterances={
            "hi": "रुकिए, मुझे कुछ पूछना है।",
            "mr": "थांबा, मला काहीतरी विचारायचं आहे.",
        },
        trigger_after_ms=0,
    ),
)


# Said when the agent's greeting is too short to interrupt: asks it to say more, so
# there is a long answer to barge in on. Not part of the check itself.
_PRIMING_LINES: Dict[str, str] = {
    "hi": "जी, कृपया मुझे विस्तार से बताइए।",
    "mr": "हो, कृपया मला सविस्तर सांगा.",
}


def priming_line(language: str) -> str:
    line = _PRIMING_LINES.get(language)
    if not line:
        raise UnknownLanguage(f"no priming line for language {language!r}")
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
