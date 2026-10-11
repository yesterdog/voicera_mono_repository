import wave

import pytest

from apps.simulator import audio

SR = 16000


def test_tone_and_silence_lengths():
    assert len(audio.silence(100, SR)) == SR * 100 // 1000 * 2
    assert len(audio.tone(100, SR)) == SR * 100 // 1000 * 2


def test_rms_and_silence_detection():
    assert audio.rms(audio.silence(20, SR)) == 0
    assert audio.rms(audio.tone(20, SR, amp=8000)) > 4000
    assert audio.is_silent(audio.silence(20, SR))
    assert not audio.is_silent(audio.tone(20, SR, amp=8000))
    # quiet hiss under threshold counts as silence
    assert audio.is_silent(audio.tone(20, SR, amp=50), threshold=200)


def test_frame_ms():
    assert audio.pcm_ms(audio.silence(250, SR), SR) == 250


def test_chunk_exact_and_remainder():
    pcm = audio.tone(70, SR)
    chunks = list(audio.chunk(pcm, SR, ms=20))
    assert [audio.pcm_ms(c, SR) for c in chunks] == [20, 20, 20, 10]
    assert b"".join(chunks) == pcm


def test_write_wav_roundtrip(tmp_path):
    pcm = audio.tone(100, SR)
    p = tmp_path / "a.wav"
    audio.write_wav(p, pcm, SR)
    with wave.open(str(p)) as w:
        assert (w.getnchannels(), w.getsampwidth(), w.getframerate()) == (1, 2, SR)
        assert w.readframes(w.getnframes()) == pcm


def test_mix_clips_and_pads():
    a = audio.tone(100, SR, amp=30000)
    b = audio.tone(50, SR, amp=30000)
    m = audio.mix(a, b)
    assert len(m) == len(a)
    import numpy as np
    arr = np.frombuffer(m, dtype="<i2")
    assert arr.max() <= 32767 and arr.min() >= -32768
