"""Gate + handshake logic for the /test/agent endpoint, kept free of the heavy
`api` package (which needs the pinned pipecat 0.0.98) so it is unit-testable."""
import json

import pytest

from utils.test_session import TestSessionGate, build_test_start, is_enabled


@pytest.mark.parametrize("val,expected", [
    (None, False), ("", False), ("0", False), ("false", False), ("no", False),
    ("1", True), ("true", True), ("TRUE", True), ("yes", True), (" 1 ", True),
])
def test_is_enabled_parses_env(val, expected):
    env = {} if val is None else {"TESTBOT_ENABLED": val}
    assert is_enabled(env) is expected


def test_gate_disabled_rejects():
    g = TestSessionGate(env={})
    ok, code, reason = g.check(token=None)
    assert not ok and code == 1008 and "disabled" in reason.lower()


def test_gate_enabled_without_token_secret_allows():
    assert TestSessionGate(env={"TESTBOT_ENABLED": "1"}).check(token=None)[0]


def test_gate_with_token_secret_requires_match():
    g = TestSessionGate(env={"TESTBOT_ENABLED": "1", "TESTBOT_TOKEN": "s3cret"})
    assert not g.check(token=None)[0]
    assert not g.check(token="wrong")[0]
    assert g.check(token="s3cret")[0]


def test_token_compare_is_constant_time_safe_for_non_str():
    g = TestSessionGate(env={"TESTBOT_ENABLED": "1", "TESTBOT_TOKEN": "s3cret"})
    assert not g.check(token=123)[0]


def test_build_test_start_message():
    m = json.loads(build_test_start(server_t_ms=12.5, observer_enabled=True))
    assert m == {"event": "test_start", "server_t_ms": 12.5, "observer": True}
