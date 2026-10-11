"""G.711 mu-law, vectorised with numpy (no ``audioop``: removed in Python 3.13).

Bit-exact with CPython's ``audioop.lin2ulaw`` / ``ulaw2lin``, which is what
Pipecat's telephony serializers use; the tests use ``audioop`` as the oracle.
"""

import numpy as np

_BIAS = 0x84
_CLIP14 = 8159  # clip of the 14-bit magnitude
_SEG_END = np.array([0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF], dtype=np.int32)


def mulaw_encode(pcm: bytes) -> bytes:
    """16-bit little-endian PCM -> mu-law bytes (half the length)."""
    if len(pcm) % 2:
        raise ValueError("L16 PCM must have an even number of bytes")
    if not pcm:
        return b""
    s = np.frombuffer(pcm, dtype="<i2").astype(np.int32) >> 2  # 14-bit, arithmetic shift
    mask = np.where(s < 0, 0x7F, 0xFF).astype(np.int32)
    mag = np.minimum(np.abs(s), _CLIP14) + (_BIAS >> 2)
    seg = (mag[:, None] > _SEG_END[None, :]).sum(axis=1).astype(np.int32)
    uval = np.where(seg >= 8, 0x7F, (seg << 4) | ((mag >> (seg + 1)) & 0xF))
    return (uval ^ mask).astype(np.uint8).tobytes()


def mulaw_decode(data: bytes) -> bytes:
    """mu-law bytes -> 16-bit little-endian PCM (twice the length)."""
    if not data:
        return b""
    u = (~np.frombuffer(data, dtype=np.uint8)).astype(np.int32) & 0xFF
    t = (((u & 0x0F) << 3) + _BIAS) << ((u & 0x70) >> 4)
    return np.where(u & 0x80, _BIAS - t, t - _BIAS).astype("<i2").tobytes()
