"""How a person steers a running simulated call.

The runner knows nothing about transport: it reads commands from, and publishes live
events to, a ``CommandChannel``. The worker supplies one backed by Redis; tests use an
in-memory queue.

Commands (dicts): ``{"type": "say", "text": ...}``, ``{"type": "interrupt"}`` (optionally ``"text"``),
``{"type": "barge_in", "on": bool, "after_ms": N, "text": ...}`` (switch the automatic barge-in
on or off), ``{"type": "follow_up", "on": bool, "questions": [...]}`` (switch the follow-up questions on or off),
``{"type": "extend", "seconds": N}`` (add time to the call), ``{"type": "finish"}``.
Anything else is rejected, never fatal.
"""
from typing import Any, Dict, Optional, Protocol

MAX_SAY_CHARS = 300
MIN_CALL_S = 30         # shortest call a person can ask for
MAX_CALL_S = 1800       # longest call, extensions included (30 minutes)
MIN_EXTEND_S = 10
MAX_EXTEND_S = 600
MIN_AFTER_MS = 500      # barge-in: how long the agent must have spoken before the caller interrupts
MAX_AFTER_MS = 60000
DEFAULT_AFTER_MS = 2500
MAX_FOLLOW_UPS = 5      # follow-up questions in one call


class CommandChannel(Protocol):
    async def next_command(self, timeout_s: float) -> Optional[Dict[str, Any]]:
        """The next command, or None if none arrived within ``timeout_s``."""

    async def publish(self, event: Dict[str, Any]) -> None:
        """Make a live event visible to whoever is watching the run."""

    # Optional: ``async def publish_audio(self, kind: str, pcm: bytes) -> None`` makes the call
    # audible live. ``kind`` is "agent" or "caller" (PCM16 mono at the call's rate), or "clear"
    # (empty: the agent's queued speech was cut). A channel without it is simply not listenable.


def questions_problem(questions: Any) -> Optional[str]:
    """None if ``questions`` is a usable list of follow-up questions (it may be empty), else why not."""
    if not isinstance(questions, (list, tuple)):
        return "The questions must be a list."
    if len(questions) > MAX_FOLLOW_UPS:
        return f"Ask at most {MAX_FOLLOW_UPS} follow-up questions."
    for question in questions:
        if not isinstance(question, str) or not question.strip() or len(question.strip()) > MAX_SAY_CHARS:
            return f"Each question must be 1 to {MAX_SAY_CHARS} characters."
    return None


def validate_command(command: Any) -> Optional[str]:
    """None if the command can be carried out, else why it was rejected."""
    if not isinstance(command, dict):
        return "A command must be an object."
    kind = command.get("type")
    if kind == "finish":
        return None
    if kind == "interrupt":      # optionally with the caller's own words
        text = command.get("text")
        if text is not None and (not isinstance(text, str) or not text.strip()
                                 or len(text.strip()) > MAX_SAY_CHARS):
            return f"The interruption must be 1 to {MAX_SAY_CHARS} characters, or left out."
        return None
    if kind == "respond":        # whether the caller replies after each agent turn
        return None if isinstance(command.get("on"), bool) else "Say whether the caller should reply."
    if kind == "barge_in":       # switch the automatic barge-in on or off while the call runs
        on = command.get("on")
        if not isinstance(on, bool):
            return "Say whether the barge-in is on or off."
        if not on:
            return None
        after = command.get("after_ms", DEFAULT_AFTER_MS)
        if isinstance(after, bool) or not isinstance(after, int) or not MIN_AFTER_MS <= after <= MAX_AFTER_MS:
            return f"Interrupt after a whole number of milliseconds from {MIN_AFTER_MS} to {MAX_AFTER_MS}."
        text = command.get("text")
        if text is not None and (not isinstance(text, str) or not text.strip()
                                 or len(text.strip()) > MAX_SAY_CHARS):
            return f"The interruption must be 1 to {MAX_SAY_CHARS} characters, or left out."
        return None
    if kind == "follow_up":      # ask the agent follow-up questions after its answers
        on = command.get("on")
        if not isinstance(on, bool):
            return "Say whether the follow-up questions are on or off."
        return questions_problem(command["questions"]) if on and "questions" in command else None
    if kind == "extend":
        seconds = command.get("seconds")
        if isinstance(seconds, bool) or not isinstance(seconds, int):
            return "Extending needs a whole number of seconds."
        if not MIN_EXTEND_S <= seconds <= MAX_EXTEND_S:
            return f"Extend by between {MIN_EXTEND_S} and {MAX_EXTEND_S} seconds."
        return None
    if kind == "say":
        text = command.get("text")
        if not isinstance(text, str) or not text.strip():
            return "There is nothing to say: the text is empty."
        if len(text.strip()) > MAX_SAY_CHARS:
            return f"The line is too long: at most {MAX_SAY_CHARS} characters."
        return None
    return f"Unknown command {kind!r}; expected say, interrupt, barge_in, follow_up, respond, extend or finish."
