import asyncio


def run(coro):
    return asyncio.run(coro)


import asyncio as _asyncio
import contextlib
import threading


@contextlib.contextmanager
def threaded_mock(cls=None, **kw):
    """A mock callee served from its own thread, for tests that call blocking code (the CLI)."""
    from .mock_callee import MockCallee

    loop = _asyncio.new_event_loop()
    ready = threading.Event()
    mock = (cls or MockCallee)(**kw)
    stop = {}

    def main():
        _asyncio.set_event_loop(loop)

        async def serve():
            async with mock:
                stop["event"] = _asyncio.Event()
                ready.set()
                await stop["event"].wait()

        loop.run_until_complete(serve())

    thread = threading.Thread(target=main, daemon=True)
    thread.start()
    assert ready.wait(10), "mock callee did not start"
    try:
        yield mock
    finally:
        loop.call_soon_threadsafe(stop["event"].set)
        thread.join(15)
        loop.close()
