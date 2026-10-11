import asyncio
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

SR = 16000


def run(coro):
    return asyncio.run(coro)
