"""Call-end webhook (feedback_caller trigger): skip rules and payload shape."""

from __future__ import annotations

import asyncio

import pytest

from apps.runtime.services import call_end_webhook

START = {
    "room_id": "10031_20105_ROOM",
    "call_id": "20105",
    "cli": "+919821444300",
    "dni": "+919188921002",
    "custom_parameters": {},
}


@pytest.fixture
def posted(monkeypatch):
    sent: list[tuple[str, dict]] = []

    async def fake_post(url, payload):
        sent.append((url, payload))

    monkeypatch.setattr(call_end_webhook, "_post", fake_post)
    monkeypatch.setenv("CALL_END_WEBHOOK_URL", "http://feedback/trigger")
    return sent


def _notify(**overrides) -> None:
    kwargs = dict(
        provider="neuracx",
        org_id="04f9d4",
        agent_id="agent-1",
        call_sid="20105",
        start_info=START,
        duration_seconds=12.34,
    )
    kwargs.update(overrides)
    call_end_webhook.notify_call_ended(**kwargs)


def _run(fn) -> None:
    async def main():
        fn()
        await asyncio.sleep(0)

    asyncio.run(main())


def test_inbound_call_posts_caller_and_called(posted) -> None:
    _run(_notify)
    assert posted == [
        (
            "http://feedback/trigger",
            {
                "provider": "neuracx",
                "org_id": "04f9d4",
                "agent_id": "agent-1",
                "call_sid": "20105",
                "caller": "+919821444300",
                "called": "+919188921002",
                "duration_seconds": 12.3,
            },
        )
    ]


def test_calls_we_placed_are_skipped(posted) -> None:
    outbound = {**START, "custom_parameters": {"voicera_direction": "outbound"}}
    _run(lambda: _notify(start_info=outbound))
    assert posted == []


def test_disabled_without_url(posted, monkeypatch) -> None:
    monkeypatch.delenv("CALL_END_WEBHOOK_URL")
    _run(_notify)
    assert posted == []
