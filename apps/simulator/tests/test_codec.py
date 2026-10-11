"""G.711 mu-law, implemented with numpy. ``audioop`` (stdlib, also what Pipecat's
own serializer uses) is the oracle when available."""

import numpy as np
import pytest

from apps.simulator import audio, codec

audioop = pytest.importorskip("audioop", reason="oracle needs stdlib audioop (<3.13)")


def test_matches_audioop_on_random_samples():
    rng = np.random.default_rng(1234)
    pcm = rng.integers(-32768, 32768, size=20000, dtype=np.int16).astype("<i2").tobytes()
    assert codec.mulaw_encode(pcm) == audioop.lin2ulaw(pcm, 2)


def test_decode_matches_audioop_for_every_byte_value():
    every = bytes(range(256))
    assert codec.mulaw_decode(every) == audioop.ulaw2lin(every, 2)


def test_extremes_and_zero_match_audioop():
    pcm = np.array([-32768, -32767, -1, 0, 1, 32766, 32767], dtype="<i2").tobytes()
    assert codec.mulaw_encode(pcm) == audioop.lin2ulaw(pcm, 2)


def test_silence_encodes_to_ff_and_decodes_to_zero():
    assert codec.mulaw_encode(audio.silence(10, 8000)) == b"\xff" * 80
    assert set(codec.mulaw_decode(b"\xff" * 10)) == {0}


def test_lengths():
    pcm = audio.tone(100, 8000)
    enc = codec.mulaw_encode(pcm)
    assert len(enc) == len(pcm) // 2
    assert len(codec.mulaw_decode(enc)) == len(pcm)
    assert codec.mulaw_encode(b"") == b"" and codec.mulaw_decode(b"") == b""


def test_odd_length_pcm_rejected():
    with pytest.raises(ValueError):
        codec.mulaw_encode(b"\x00\x01\x02")


def test_roundtrip_keeps_speech_level_audio_audible_and_close():
    pcm = audio.tone(200, 8000, amp=9000)
    back = np.frombuffer(codec.mulaw_decode(codec.mulaw_encode(pcm)), dtype="<i2").astype(float)
    orig = np.frombuffer(pcm, dtype="<i2").astype(float)
    assert not audio.is_silent(back.astype("<i2").tobytes())
    # mu-law keeps ~13 bits of range; relative error stays small at speech levels
    assert np.max(np.abs(back - orig)) / 9000 < 0.04
