"""Shared test helpers."""

import asyncio

SR = 16000


def run(coro):
    return asyncio.run(coro)
