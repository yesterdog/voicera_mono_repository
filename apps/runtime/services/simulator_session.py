"""Gate, provider support and handshake for the simulator route.

The simulator route lets the testbot (``apps/simulator``) drive an agent over
a telephony media-stream protocol while receiving ``bot_event`` telemetry. It is OFF unless ``SIMULATOR_ENABLED`` is truthy and can
additionally require a shared secret in the ``X-Simulator-Token`` header.
"""

from __future__ import annotations

import hmac
import json
import os
from collections.abc import Mapping

SUPPORTED_PROVIDERS = frozenset({"vobiz", "plivo"})
DEFAULT_PROVIDER = "vobiz"
_TRUTHY = {"1", "true", "yes", "on"}


class UnsupportedSimulatorProvider(ValueError):
    """The agent's telephony provider has no simulator wire protocol."""


def is_enabled(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get("SIMULATOR_ENABLED", "")).strip().lower() in _TRUTHY


class SimulatorGate:
    """Decide whether a simulator connection may proceed."""

    def __init__(self, env: Mapping[str, str] | None = None) -> None:
        self._env = os.environ if env is None else env

    def check(self, token: object) -> tuple[bool, int, str]:
        """Return ``(allowed, close_code, reason)``."""
        if not is_enabled(self._env):
            return False, 1008, "Simulator endpoint disabled"
        secret = self._env.get("SIMULATOR_TOKEN")
        if secret:
            if not isinstance(token, str) or not hmac.compare_digest(
                token.encode(), secret.encode()
            ):
                return False, 1008, "Invalid simulator token"
        return True, 0, ""


def ensure_supported_provider(provider: str | None) -> str:
    name = (provider or "").strip().lower()
    if name not in SUPPORTED_PROVIDERS:
        raise UnsupportedSimulatorProvider(
            f"Simulator supports {sorted(SUPPORTED_PROVIDERS)}, got {provider!r}"
        )
    return name


def resolve_provider(agent: Mapping[str, object], requested: str | None) -> str:
    """Pick the telephony wire protocol the simulator speaks for ``agent``.

    The simulator only needs a media-stream protocol, not a provisioned phone
    application, so any agent can be driven:

    * an explicit ``requested`` provider wins;
    * otherwise a telephony agent uses its own configured provider;
    * otherwise (websocket-category agents) ``DEFAULT_PROVIDER``.
    """
    if requested:
        return ensure_supported_provider(requested)
    category = str(agent.get("agent_category") or "websocket").strip().lower()
    if category == "telephony":
        telephony = agent.get("telephony") or {}
        return ensure_supported_provider(
            telephony.get("provider") if isinstance(telephony, Mapping) else None
        )
    return DEFAULT_PROVIDER


def wire_format(provider: str, sample_rate: int) -> dict[str, object]:
    """Audio encoding the provider serializer uses on the wire.

    ``VobizFrameSerializer`` sends raw L16 PCM at 16 kHz and falls back to the
    Plivo serializer's mu-law otherwise; the Plivo serializer is always mu-law.
    """
    codec = "l16" if provider == "vobiz" and sample_rate == 16000 else "mulaw"
    return {"codec": codec, "sample_rate": sample_rate}


def build_simulator_start(*, server_t_ms: float, provider: str, sample_rate: int) -> str:
    """First message to the client: what to expect on the wire."""
    return json.dumps(
        {
            "event": "simulator_start",
            "server_t_ms": server_t_ms,
            "observer": True,
            "provider": provider,
            **wire_format(provider, sample_rate),
        },
        ensure_ascii=False,
    )
