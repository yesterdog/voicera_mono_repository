"""Gate + handshake for the /test/agent endpoint.

Kept free of the heavy `api` package so it can be unit-tested without the
pinned pipecat. The endpoint is OFF unless TESTBOT_ENABLED is truthy, and can
additionally require a shared TESTBOT_TOKEN.
"""
import hmac
import json
import os
from typing import Mapping, Optional, Tuple

_TRUTHY = {"1", "true", "yes", "on"}


def is_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get("TESTBOT_ENABLED", "")).strip().lower() in _TRUTHY


class TestSessionGate:
    __test__ = False

    def __init__(self, env: Optional[Mapping[str, str]] = None):
        self._env = os.environ if env is None else env

    def check(self, token) -> Tuple[bool, int, str]:
        if not is_enabled(self._env):
            return False, 1008, "Test endpoint disabled"
        secret = self._env.get("TESTBOT_TOKEN")
        if secret:
            if not isinstance(token, str) or not hmac.compare_digest(token.encode(), secret.encode()):
                return False, 1008, "Invalid test token"
        return True, 0, ""


def build_test_start(server_t_ms: float, observer_enabled: bool) -> str:
    return json.dumps({"event": "test_start", "server_t_ms": server_t_ms, "observer": observer_enabled})
