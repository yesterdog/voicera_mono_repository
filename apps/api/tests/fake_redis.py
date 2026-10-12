"""A small in-memory stand-in for the Redis list commands the simulator uses.

Like the real client behind ARQ it returns bytes.
"""
from __future__ import annotations

import asyncio


def _b(value) -> bytes:
    return value if isinstance(value, bytes) else str(value).encode()


class FakeRedis:
    def __init__(self) -> None:
        self.lists: dict[str, list[bytes]] = {}
        self.ttl: dict[str, int] = {}
        self.values: dict[str, bytes] = {}

    async def rpush(self, key, *values) -> int:
        self.lists.setdefault(key, []).extend(_b(v) for v in values)
        return len(self.lists[key])

    async def set(self, key, value, ex=None):
        self.values[key] = _b(value)
        if ex:
            self.ttl[key] = int(ex)
        return True

    async def get(self, key):
        return self.values.get(key)

    async def llen(self, key) -> int:
        return len(self.lists.get(key, []))

    async def lrange(self, key, start, end):
        items = self.lists.get(key, [])
        return items[start:] if end == -1 else items[start:end + 1]

    async def expire(self, key, seconds) -> bool:
        self.ttl[key] = int(seconds)
        return key in self.lists

    async def delete(self, *keys) -> int:
        removed = sum(1 for k in keys if self.lists.pop(k, None) is not None or self.values.pop(k, None) is not None)
        for k in keys:
            self.ttl.pop(k, None)
        return removed

    async def blpop(self, key, timeout=0):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + (timeout or 0)
        while True:
            items = self.lists.get(key)
            if items:
                return key.encode(), items.pop(0)
            if loop.time() >= deadline:
                return None
            await asyncio.sleep(0.005)
