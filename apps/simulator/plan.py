"""The call plan: what a simulated call should test, as validated data.

A plan is a small document (YAML/JSON) that the create page, a file and the API all share. It has
a ``call`` (language, length) and ``behaviours`` (what to test). With no behaviour switched on it
describes a smooth call: the caller listens and never interrupts. Unknown keys are refused, so a
setting can never silently do nothing, and every problem is reported at once.
"""
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from . import languages
from .channel import (DEFAULT_AFTER_MS, MAX_AFTER_MS, MAX_CALL_S, MAX_FOLLOW_UPS, MAX_SAY_CHARS,
                      MIN_AFTER_MS, MIN_CALL_S, questions_problem)

VERSION = 1
DEFAULT_LENGTH_S = 300
LENGTH_OPTIONS_S = [60, 120, 300, 600, 900, 1800]
_TOP_KEYS = ("version", "call", "behaviours")
_EXECUTION_ORDER = ("backchannel", "barge_in")    # the agent must still be talking for both
_KNOWN = _EXECUTION_ORDER + ("follow_up",)


class PlanError(ValueError):
    """The plan is not valid; ``problems`` lists everything that is wrong with it."""

    def __init__(self, problems: List[str]) -> None:
        self.problems = list(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class BargeIn:
    after_ms: int = DEFAULT_AFTER_MS
    text: Optional[str] = None        # None: the language's default interruption line


@dataclass(frozen=True)
class Backchannel:
    pass


@dataclass(frozen=True)
class FollowUp:
    questions: Tuple[str, ...] = ()   # asked in turn, one after each answer; empty: one generic question


@dataclass(frozen=True)
class Plan:
    language: str
    length_s: int = DEFAULT_LENGTH_S
    respond: bool = True          # the caller replies after each agent turn; off, it only listens
    barge_in: Optional[BargeIn] = None
    backchannel: Optional[Backchannel] = None
    follow_up: Optional[FollowUp] = None

    def timed_tests(self) -> List[str]:
        """The tests that fire at a moment of the agent's speech, in the order they run."""
        return [name for name in _EXECUTION_ORDER if getattr(self, name) is not None]

    def enabled_tests(self) -> List[str]:
        """Every test this plan runs. Follow-up questions are asked in the conversation, after the timed tests."""
        return self.timed_tests() + (["follow_up"] if self.follow_up is not None else [])

    def to_dict(self) -> Dict[str, Any]:
        behaviours: Dict[str, Any] = {}
        if self.backchannel is not None:
            behaviours["backchannel"] = {"on": True}
        if self.barge_in is not None:
            behaviours["barge_in"] = {"on": True, "after_ms": self.barge_in.after_ms,
                                      "text": self.barge_in.text}
        if self.follow_up is not None:
            behaviours["follow_up"] = {"on": True, "questions": list(self.follow_up.questions)}
        return {"version": VERSION,
                "call": {"language": self.language, "length_s": self.length_s, "respond": self.respond},
                "behaviours": behaviours}


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _unknown(where: str, block: Dict[str, Any], allowed) -> List[str]:
    return [f"{where}: unknown setting {key!r} (known: {', '.join(allowed)})"
            for key in block if key not in allowed]


def _parse_call(raw: Any, problems: List[str]) -> Optional[Dict[str, Any]]:
    if not isinstance(raw, dict):
        problems.append("call: required, with at least a language")
        return None
    problems += _unknown("call", raw, ("language", "length_s", "respond"))
    language = raw.get("language")
    if language is None:
        problems.append("call.language: required")
    elif language not in languages.codes():
        problems.append(f"call.language: {language!r} is not a language the caller can speak "
                        f"({', '.join(languages.codes())})")
    length = raw.get("length_s", DEFAULT_LENGTH_S)
    if not _is_int(length) or not MIN_CALL_S <= length <= MAX_CALL_S:
        problems.append(f"call.length_s: must be a whole number of seconds from {MIN_CALL_S} to {MAX_CALL_S}")
    respond = raw.get("respond", True)
    if not isinstance(respond, bool):
        problems.append("call.respond: must be true or false")
    return {"language": language, "length_s": length, "respond": respond}


def _parse_barge_in(block: Dict[str, Any], problems: List[str]) -> BargeIn:
    problems += _unknown("behaviours.barge_in", block, ("on", "after_ms", "text"))
    after = block.get("after_ms", DEFAULT_AFTER_MS)
    if not _is_int(after) or not MIN_AFTER_MS <= after <= MAX_AFTER_MS:
        problems.append(f"behaviours.barge_in.after_ms: must be a whole number of milliseconds "
                        f"from {MIN_AFTER_MS} to {MAX_AFTER_MS}")
    text = block.get("text")
    if text is not None:
        if not isinstance(text, str) or not text.strip() or len(text.strip()) > MAX_SAY_CHARS:
            problems.append(f"behaviours.barge_in.text: must be 1 to {MAX_SAY_CHARS} characters, or left out")
        else:
            text = text.strip()
    return BargeIn(after_ms=after if _is_int(after) else DEFAULT_AFTER_MS,
                   text=text if isinstance(text, str) else None)


def _parse_follow_up(block: Dict[str, Any], problems: List[str]) -> FollowUp:
    problems += _unknown("behaviours.follow_up", block, ("on", "questions"))
    questions = block.get("questions", [])
    problem = questions_problem(questions)
    if problem:
        problems.append(f"behaviours.follow_up.questions: {problem}")
        return FollowUp()
    return FollowUp(questions=tuple(q.strip() for q in questions))


def parse_plan(data: Any) -> Plan:
    """Validate ``data`` and return the plan; raises :class:`PlanError` listing every problem."""
    if not isinstance(data, dict):
        raise PlanError(["plan: must be an object"])
    problems: List[str] = _unknown("plan", data, _TOP_KEYS)
    if "version" in data and data["version"] != VERSION:
        problems.append(f"version: only version {VERSION} is supported")
    call = _parse_call(data.get("call"), problems)
    raw_behaviours = data.get("behaviours", {})
    if not isinstance(raw_behaviours, dict):
        problems.append("behaviours: must be an object")
        raw_behaviours = {}

    barge_in = backchannel = follow_up = None
    for name, block in raw_behaviours.items():
        if name not in _KNOWN:
            problems.append(f"behaviours.{name}: not available (known: {', '.join(sorted(_KNOWN))})")
            continue
        if not isinstance(block, dict):
            problems.append(f"behaviours.{name}: must be an object such as {{\"on\": true}}")
            continue
        on = block.get("on", True)
        if not isinstance(on, bool):
            problems.append(f"behaviours.{name}.on: must be true or false")
            continue
        if name == "barge_in":
            parsed = _parse_barge_in(block, problems)
            barge_in = parsed if on else None
        elif name == "follow_up":
            parsed_follow = _parse_follow_up(block, problems)
            follow_up = parsed_follow if on else None
        else:
            problems += _unknown("behaviours.backchannel", block, ("on",))
            backchannel = Backchannel() if on else None
    if follow_up is not None and call is not None and call["respond"] is False:
        problems.append("behaviours.follow_up: needs the caller to reply to the agent (call.respond), "
                        "because a follow-up question follows an answer")
    if problems or call is None:
        raise PlanError(problems)
    return Plan(language=call["language"], length_s=call["length_s"], respond=call["respond"],
                barge_in=barge_in, backchannel=backchannel, follow_up=follow_up)


def plan_for_preset(preset_id: str, language: str, max_duration_s: Optional[int] = None) -> Plan:
    """The plan an old scenario stands for. Raises ``ValueError`` for an unknown scenario or language."""
    from . import presets   # presets re-exports this module's neighbours; import late to keep the graph acyclic
    preset = presets.get_preset(preset_id)
    languages.get(language)
    length = max_duration_s or DEFAULT_LENGTH_S
    # The scripted scenarios keep a silent caller, so their measurements stay exactly what they were.
    if preset.kind == "barge_in":
        return Plan(language=language, length_s=length, respond=False, barge_in=BargeIn())
    if preset.kind == "backchannel":
        return Plan(language=language, length_s=length, respond=False, backchannel=Backchannel())
    return Plan(language=language, length_s=length)      # a plain call a person can step into


def catalogue() -> Dict[str, Any]:
    """Everything the create page needs to draw its form, so adding a test needs no page code."""
    return {
        "version": VERSION,
        "call": {
            "languages": languages.codes(),
            "length_s": {"default": DEFAULT_LENGTH_S, "min": MIN_CALL_S, "max": MAX_CALL_S,
                         "options": list(LENGTH_OPTIONS_S)},
            "respond": {"default": True},
        },
        "tests": [
            {
                "id": "barge_in",
                "live": True,       # can be switched on during a call
                "label": "Barge-in",
                "description": "The caller interrupts the agent mid-sentence. The agent should stop quickly "
                               "and answer.",
                "settings": [
                    {"key": "after_ms", "label": "Interrupt after the agent has spoken for",
                     "type": "milliseconds", "default": DEFAULT_AFTER_MS,
                     "min": MIN_AFTER_MS, "max": MAX_AFTER_MS},
                    {"key": "text", "label": "What the caller says (optional)", "type": "text",
                     "default": None, "optional": True, "max_length": MAX_SAY_CHARS,
                     "help": "Leave empty to use a short question in the caller's language."},
                ],
            },
            {
                "id": "follow_up",
                "live": True,
                "label": "Follow-up questions",
                "description": "After the agent's first answer the caller asks something more, and the agent "
                               "should answer that too. Needs the caller to reply to the agent.",
                "settings": [
                    {"key": "questions", "label": "What the caller asks (optional, one per line)",
                     "type": "lines", "default": [], "optional": True, "max_items": MAX_FOLLOW_UPS,
                     "max_length": MAX_SAY_CHARS,
                     "help": "Asked in turn, one after each answer. Leave empty for one general question, "
                             "such as asking the agent to explain its answer again."},
                ],
            },
            {
                "id": "backchannel",
                "live": False,      # only a plan (for CI) runs it
                "label": "Backchannel (should not interrupt)",
                "description": "The caller makes a short acknowledging sound while the agent talks. A "
                               "well-tuned agent keeps going.",
                "settings": [],
            },
        ],
    }
