"""The live channel between the browser (via the API) and the worker running a steered call."""
from __future__ import annotations

import asyncio

import pytest

from app.services import simulator_live as live
from tests.fake_redis import FakeRedis

RUN = "run1"


def run(coro):
    return asyncio.run(coro)


def test_commands_arrive_in_order_and_once():
    async def main():
        r = FakeRedis()
        ch = live.RedisChannel(r, RUN)
        await live.push_command(r, RUN, {"type": "say", "text": "एक"})
        await live.push_command(r, RUN, {"type": "interrupt"})
        assert await ch.next_command(0.1) == {"type": "say", "text": "एक"}
        assert await ch.next_command(0.1) == {"type": "interrupt"}
        assert await ch.next_command(0.05) is None
    run(main())


def test_an_unreadable_command_is_dropped_not_fatal():
    async def main():
        r = FakeRedis()
        await r.rpush(live.commands_key(RUN), b"{not json")
        assert await live.RedisChannel(r, RUN).next_command(0.1) is None
    run(main())


def test_published_events_are_read_in_pages_with_a_cursor():
    async def main():
        r = FakeRedis()
        ch = live.RedisChannel(r, RUN)
        for i in range(3):
            await ch.publish({"type": "event", "name": f"e{i}", "text": "नमस्ते"})
        events, nxt = await live.read_live(r, RUN, 0)
        assert [e["name"] for e in events] == ["e0", "e1", "e2"] and nxt == 3
        assert events[0]["text"] == "नमस्ते"
        events, nxt = await live.read_live(r, RUN, 2)
        assert [e["name"] for e in events] == ["e2"] and nxt == 3
        assert await live.read_live(r, RUN, 3) == ([], 3)
    run(main())


def test_live_data_expires():
    async def main():
        r = FakeRedis()
        await live.RedisChannel(r, RUN).publish({"type": "started"})
        await live.push_command(r, RUN, {"type": "finish"})
        assert r.ttl[live.live_key(RUN)] == live.LIVE_TTL_S
        assert r.ttl[live.commands_key(RUN)] == live.LIVE_TTL_S
    run(main())


def test_clear_removes_both_lists():
    async def main():
        r = FakeRedis()
        await live.RedisChannel(r, RUN).publish({"type": "started"})
        await live.push_command(r, RUN, {"type": "finish"})
        await live.clear(r, RUN)
        assert r.lists == {}
    run(main())


def test_pending_commands_are_limited():
    async def main():
        r = FakeRedis()
        for _ in range(live.MAX_PENDING_COMMANDS):
            await live.push_command(r, RUN, {"type": "interrupt"})
        with pytest.raises(live.TooManyPending):
            await live.push_command(r, RUN, {"type": "interrupt"})
    run(main())


def test_runs_do_not_see_each_others_data():
    async def main():
        r = FakeRedis()
        await live.RedisChannel(r, "a").publish({"type": "started"})
        assert await live.read_live(r, "b", 0) == ([], 0)
    run(main())


# ---------------- audio ----------------
def test_audio_is_stored_with_its_kind_and_read_back_with_a_cursor():
    async def main():
        r = FakeRedis()
        ch = live.RedisChannel(r, RUN)
        await ch.publish_audio("agent", b"\x01\x02\x03\x04")
        await ch.publish_audio("caller", b"\x05\x06")
        await ch.publish_audio("clear", b"")
        items, nxt = await live.read_audio(r, RUN, 0)
        assert items == [("agent", b"\x01\x02\x03\x04"), ("caller", b"\x05\x06"), ("clear", b"")] and nxt == 3
        items, nxt = await live.read_audio(r, RUN, 2)
        assert items == [("clear", b"")] and nxt == 3
        assert await live.audio_position(r, RUN) == 3
        assert r.ttl[live.audio_key(RUN)] == live.LIVE_TTL_S
    run(main())


def test_the_audio_format_is_kept_for_late_listeners():
    async def main():
        r = FakeRedis()
        assert await live.read_audio_format(r, RUN) is None
        await live.RedisChannel(r, RUN).publish({"type": "audio_format", "sample_rate": 8000, "codec": "mulaw"})
        assert await live.read_audio_format(r, RUN) == {"sample_rate": 8000, "codec": "mulaw"}
        events, _ = await live.read_live(r, RUN, 0)
        assert events[0]["type"] == "audio_format"
    run(main())


def test_an_unknown_audio_kind_is_dropped_on_read():
    async def main():
        r = FakeRedis()
        await r.rpush(live.audio_key(RUN), b"\x09zz", b"")
        assert await live.read_audio(r, RUN, 0) == ([], 2)
    run(main())


def test_clear_also_removes_audio_and_format():
    async def main():
        r = FakeRedis()
        ch = live.RedisChannel(r, RUN)
        await ch.publish_audio("agent", b"\x00\x00")
        await ch.publish({"type": "audio_format", "sample_rate": 8000, "codec": "mulaw"})
        await live.clear(r, RUN)
        assert r.lists == {} and r.values == {}
    run(main())
