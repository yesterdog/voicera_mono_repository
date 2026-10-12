"""How a person steers a running simulated call.

The runner knows nothing about transport: it reads commands from, and publishes live
events to, a ``CommandChannel``. The worker supplies one backed by Redis; tests use an
in-memory queue.

Commands (dicts): ``{"type": "say", "text": ...}``, ``{"type": "interrupt"}``,
``{"type": "finish"}``. Anything else is rejected, never fatal.
"""
from typing import Any, Dict, Optional, Protocol

MAX_SAY_CHARS = 300


class CommandChannel(Protocol):
    async def next_command(self, timeout_s: float) -> Optional[Dict[str, Any]]:
        """The next command, or None if none arrived within ``timeout_s``."""

    async def publish(self, event: Dict[str, Any]) -> None:
        """Make a live event visible to whoever is watching the run."""

    # Optional: ``async def publish_audio(self, kind: str, pcm: bytes) -> None`` makes the call
    # audible live. ``kind`` is "agent" or "caller" (PCM16 mono at the call's rate), or "clear"
    # (empty: the agent's queued speech was cut). A channel without it is simply not listenable.


def validate_command(command: Any) -> Optional[str]:
    """None if the command can be carried out, else why it was rejected."""
    if not isinstance(command, dict):
        return "A command must be an object."
    kind = command.get("type")
    if kind in ("interrupt", "finish"):
        return None
    if kind == "say":
        text = command.get("text")
        if not isinstance(text, str) or not text.strip():
            return "There is nothing to say: the text is empty."
        if len(text.strip()) > MAX_SAY_CHARS:
            return f"The line is too long: at most {MAX_SAY_CHARS} characters."
        return None
    return f"Unknown command {kind!r}; expected say, interrupt or finish."
