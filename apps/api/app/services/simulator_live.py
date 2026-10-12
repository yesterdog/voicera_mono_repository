"""Live link between the browser and the worker running a steered simulator call.

The API pushes the person's commands onto a Redis list and reads the call's live events
from another; the worker does the reverse through :class:`RedisChannel`, which is what
``apps.simulator.runner`` talks to. Both lists expire, so an abandoned call leaves nothing behind.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

logger = logging.getLogger(__name__)

LIVE_TTL_S = 3600
MAX_PENDING_COMMANDS = 20


class TooManyPending(Exception):
    """The worker is not keeping up with the commands waiting for it."""


def commands_key(run_id: str) -> str:
    return f"simulator:{run_id}:commands"


def live_key(run_id: str) -> str:
    return f"simulator:{run_id}:live"


def audio_key(run_id: str) -> str:
    return f"simulator:{run_id}:audio"


def format_key(run_id: str) -> str:
    return f"simulator:{run_id}:audio_format"


# The first byte of every stored audio item says what it is; the rest is PCM16 mono.
KIND_TO_BYTE = {"agent": b"\x00", "caller": b"\x01", "clear": b"\x02"}
BYTE_TO_KIND = {v[0]: k for k, v in KIND_TO_BYTE.items()}


async def push_command(redis: Any, run_id: str, command: dict[str, Any]) -> None:
    key = commands_key(run_id)
    if await redis.llen(key) >= MAX_PENDING_COMMANDS:
        raise TooManyPending(f"{MAX_PENDING_COMMANDS} commands are already waiting for the call")
    await redis.rpush(key, json.dumps(command, ensure_ascii=False))
    await redis.expire(key, LIVE_TTL_S)


async def read_live(redis: Any, run_id: str, after: int) -> tuple[list[dict[str, Any]], int]:
    """Live events from position ``after``, and the position to ask for next."""
    start = max(0, after)
    raw = await redis.lrange(live_key(run_id), start, -1)
    events: list[dict[str, Any]] = []
    for item in raw:
        try:
            events.append(json.loads(item))
        except ValueError:
            logger.warning("Dropping an unreadable live event for simulator run %s", run_id)
            events.append({"type": "unreadable"})
    return events, start + len(raw)


async def audio_position(redis: Any, run_id: str) -> int:
    """Where the audio list ends now: a listener starts here to hear the call live."""
    return int(await redis.llen(audio_key(run_id)))


async def read_audio(redis: Any, run_id: str, after: int) -> tuple[list[tuple[str, bytes]], int]:
    """Audio items from position ``after`` as ``(kind, pcm)``, and the position to ask for next."""
    start = max(0, after)
    raw = await redis.lrange(audio_key(run_id), start, -1)
    items: list[tuple[str, bytes]] = []
    for item in raw:
        kind = BYTE_TO_KIND.get(item[0]) if item else None
        if kind is not None:
            items.append((kind, bytes(item[1:])))
    return items, start + len(raw)


async def read_audio_format(redis: Any, run_id: str) -> Optional[dict[str, Any]]:
    raw = await redis.get(format_key(run_id))
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


async def clear(redis: Any, run_id: str) -> None:
    await redis.delete(commands_key(run_id), live_key(run_id), audio_key(run_id), format_key(run_id))


class RedisChannel:
    """The worker's side: implements ``apps.simulator.channel.CommandChannel``."""

    def __init__(self, redis: Any, run_id: str) -> None:
        self._redis, self._run_id = redis, run_id

    async def next_command(self, timeout_s: float) -> Optional[dict[str, Any]]:
        popped = await self._redis.blpop(commands_key(self._run_id), timeout=timeout_s)
        if not popped:
            return None
        try:
            command = json.loads(popped[1])
        except ValueError:
            logger.warning("Dropping an unreadable command for simulator run %s", self._run_id)
            return None
        return command if isinstance(command, dict) else None

    async def publish(self, event: dict[str, Any]) -> None:
        key = live_key(self._run_id)
        await self._redis.rpush(key, json.dumps(event, ensure_ascii=False))
        await self._redis.expire(key, LIVE_TTL_S)
        if event.get("type") == "audio_format":   # listeners that join later need it too
            fmt = {k: event[k] for k in ("sample_rate", "codec") if k in event}
            await self._redis.set(format_key(self._run_id), json.dumps(fmt), ex=LIVE_TTL_S)

    async def publish_audio(self, kind: str, pcm: bytes) -> None:
        key = audio_key(self._run_id)
        await self._redis.rpush(key, KIND_TO_BYTE[kind] + pcm)
        await self._redis.expire(key, LIVE_TTL_S)
