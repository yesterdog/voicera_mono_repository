"""Gate, supported providers and handshake for the simulator route."""

from __future__ import annotations

import json

import pytest

from apps.runtime.services.simulator_session import (
    SimulatorGate,
    UnsupportedSimulatorProvider,
    build_simulator_start,
    ensure_supported_provider,
    is_enabled,
    resolve_provider,
    wire_format,
)


@pytest.mark.parametrize(
    "value,expected",
    [
        (None, False), ("", False), ("0", False), ("false", False), ("no", False),
        ("1", True), ("true", True), ("TRUE", True), ("yes", True), (" 1 ", True),
    ],
)
def test_is_enabled_parses_env(value, expected):
    env = {} if value is None else {"SIMULATOR_ENABLED": value}
    assert is_enabled(env) is expected


def test_gate_disabled_rejects():
    ok, code, reason = SimulatorGate(env={}).check(token=None)
    assert not ok and code == 1008 and "disabled" in reason.lower()


def test_gate_enabled_without_secret_allows():
    assert SimulatorGate(env={"SIMULATOR_ENABLED": "1"}).check(token=None)[0]


def test_gate_with_secret_requires_exact_match():
    gate = SimulatorGate(env={"SIMULATOR_ENABLED": "1", "SIMULATOR_TOKEN": "s3cret"})
    assert not gate.check(token=None)[0]
    assert not gate.check(token="wrong")[0]
    assert not gate.check(token="s3cre")[0]
    assert gate.check(token="s3cret")[0]


def test_gate_token_of_wrong_type_is_rejected_not_raised():
    gate = SimulatorGate(env={"SIMULATOR_ENABLED": "1", "SIMULATOR_TOKEN": "s3cret"})
    assert not gate.check(token=123)[0]


def test_gate_rejection_never_reveals_the_secret():
    gate = SimulatorGate(env={"SIMULATOR_ENABLED": "1", "SIMULATOR_TOKEN": "s3cret"})
    assert "s3cret" not in gate.check(token="nope")[2]


@pytest.mark.parametrize("provider", ["vobiz", "plivo", "VOBIZ", " Plivo "])
def test_supported_providers(provider):
    assert ensure_supported_provider(provider) in {"vobiz", "plivo"}


@pytest.mark.parametrize("provider", ["vi", "twilio", "", None])
def test_unsupported_providers_rejected(provider):
    with pytest.raises(UnsupportedSimulatorProvider):
        ensure_supported_provider(provider)


@pytest.mark.parametrize(
    "provider,rate,codec",
    [
        ("vobiz", 16000, "l16"),   # VobizFrameSerializer: raw PCM at 16 kHz
        ("vobiz", 8000, "mulaw"),  # default telephony path
        ("plivo", 8000, "mulaw"),
        ("plivo", 16000, "mulaw"),  # Plivo serializer is always mu-law
    ],
)
def test_wire_format_matches_the_serializer(provider, rate, codec):
    assert wire_format(provider, rate) == {"codec": codec, "sample_rate": rate}


def test_build_simulator_start_message():
    msg = json.loads(build_simulator_start(server_t_ms=12.5, provider="vobiz", sample_rate=8000))
    assert msg == {
        "event": "simulator_start",
        "server_t_ms": 12.5,
        "observer": True,
        "provider": "vobiz",
        "codec": "mulaw",
        "sample_rate": 8000,
    }


# ---- which wire format to speak ------------------------------------------


def _agent(category, provider=None):
    agent = {"agent_category": category}
    if provider is not None:
        agent["telephony"] = {"provider": provider}
    return agent


def test_telephony_agent_uses_its_own_provider():
    assert resolve_provider(_agent("telephony", "plivo"), None) == "plivo"
    assert resolve_provider(_agent("telephony", " Vobiz "), None) == "vobiz"


def test_websocket_agent_defaults_to_vobiz_wire_format():
    assert resolve_provider(_agent("websocket"), None) == "vobiz"
    assert resolve_provider({}, None) == "vobiz"  # category defaults to websocket


def test_explicit_provider_overrides_the_agent():
    assert resolve_provider(_agent("telephony", "vobiz"), "plivo") == "plivo"
    assert resolve_provider(_agent("websocket"), " Plivo ") == "plivo"


@pytest.mark.parametrize("requested", ["vi", "twilio"])
def test_unsupported_override_rejected(requested):
    with pytest.raises(UnsupportedSimulatorProvider):
        resolve_provider(_agent("websocket"), requested)


@pytest.mark.parametrize("provider", ["vi", "", None])
def test_telephony_agent_with_unsupported_provider_needs_an_override(provider):
    with pytest.raises(UnsupportedSimulatorProvider):
        resolve_provider(_agent("telephony", provider), None)
    assert resolve_provider(_agent("telephony", provider), "vobiz") == "vobiz"
