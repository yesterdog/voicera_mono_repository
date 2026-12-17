"""One throw-away connection that learns the callee's wire format and checks it is reachable."""
from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass
from typing import Optional

import websockets

from apps.simulator import protocol
from apps.simulator.session import TOKEN_HEADER

from . import pipecat_wire


class ProbeError(RuntimeError):
    """The callee could not be reached or did not behave like a simulator endpoint."""


@dataclass
class Wire:
    codec: str
    sample_rate: int
    provider: Optional[str]
    connect_ms: float
    handshake_ms: float


async def probe_wire(url: str, token: Optional[str] = None, *, connect_timeout: float = 10.0,
                     handshake_timeout: float = 30.0) -> Wire:
    headers = {TOKEN_HEADER: token} if token else None
    t0 = time.monotonic()
    try:
        ws = await websockets.connect(url, open_timeout=connect_timeout, max_size=None,
                                      additional_headers=headers, compression=None,
                                      ping_interval=None, close_timeout=3)
    except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
        raise ProbeError(
            f"cannot connect to {url}: {type(e).__name__}: {e}. Is the runtime up, is "
            "SIMULATOR_ENABLED=1 set on it, and is the token right?") from e
    connect_ms = (time.monotonic() - t0) * 1000
    try:
        sid = f"probe-{uuid.uuid4().hex[:8]}"
        t1 = time.monotonic()

        async def hello() -> protocol.Msg:
            async for raw in ws:
                m = protocol.parse_downlink(raw)
                if m.kind == "simulator_start":
                    return m
            raise ProbeError(f"the callee closed the connection ({ws.close_code}: {ws.close_reason or 'no reason'}) "
                             "before announcing its audio format; check the org/agent ids in the URL")

        try:
            await ws.send(protocol.start_msg(sid, sid))
            m = await asyncio.wait_for(hello(), handshake_timeout)
        except asyncio.TimeoutError as e:
            raise ProbeError(f"no simulator_start within {handshake_timeout:.0f}s; is {url} a simulator endpoint?") from e
        except websockets.WebSocketException as e:
            raise ProbeError(f"the callee closed the connection ({ws.close_code}: {ws.close_reason or e}) "
                             "before announcing its audio format") from e
        try:
            await ws.send(protocol.stop_msg(sid))
        except Exception:
            pass
        return Wire(m.codec, m.sample_rate, m.provider, connect_ms, (time.monotonic() - t1) * 1000)
    finally:
        try:
            await ws.close()
        except Exception:
            pass


async def probe_pipecat(url: str, *, connect_timeout: float = 10.0, handshake_timeout: float = 30.0) -> Wire:
    """One short real call to ``/agent/{org}/{agent}``: wait for the greeting's first audio frame.

    It learns the sample rate the callee really uses and proves that the agent answers on this route.
    The callee records it as a normal (very short) web call.
    """
    t0 = time.monotonic()
    try:
        ws = await websockets.connect(url, open_timeout=connect_timeout, max_size=None, compression=None,
                                      ping_interval=None, close_timeout=3)
    except (OSError, asyncio.TimeoutError, websockets.WebSocketException) as e:
        raise ProbeError(f"cannot connect to {url}: {type(e).__name__}: {e}. Is the host reachable "
                         "and does it forward /agent/* to the runtime?") from e
    connect_ms = (time.monotonic() - t0) * 1000
    try:
        t1 = time.monotonic()

        async def first_audio() -> pipecat_wire.Decoded:
            async for raw in ws:
                if isinstance(raw, str):
                    continue
                d = pipecat_wire.decode(raw)
                if d is not None and d.kind == "audio" and d.pcm:
                    return d
            raise ProbeError(f"the callee closed the connection ({ws.close_code}: {ws.close_reason or 'no reason'}) "
                             "before it spoke; check the org and agent ids in the URL")

        try:
            d = await asyncio.wait_for(first_audio(), handshake_timeout)
        except asyncio.TimeoutError as e:
            raise ProbeError(
                f"no audio within {handshake_timeout:.0f}s. The agent may be a phone (telephony) agent, which "
                "waits for a JSON start message; this route is for browser (web) agents.") from e
        except websockets.WebSocketException as e:
            raise ProbeError(f"the callee closed the connection ({ws.close_code}: {ws.close_reason or e}) "
                             "before it spoke") from e
        return Wire(pipecat_wire.PIPECAT, d.sample_rate, None, connect_ms, (time.monotonic() - t1) * 1000)
    finally:
        try:
            await ws.close()
        except Exception:
            pass
