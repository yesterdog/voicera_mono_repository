import pytest

from apps.simulator import audio, waveform

SR = 8000


def test_length_is_exactly_bins():
    assert len(waveform.peaks(audio.tone(1000, SR), SR, 100)) == 100
    assert len(waveform.peaks(audio.tone(37, SR), SR, 100)) == 100  # shorter than bins: padded


def test_silence_is_flat_and_tone_is_visible():
    assert set(waveform.peaks(audio.silence(500, SR), SR, 50)) == {0.0}
    p = waveform.peaks(audio.tone(500, SR, amp=16384), SR, 50)
    assert all(0.45 <= v <= 0.5 for v in p)          # 16384 / 32768


def test_values_are_normalised_and_rounded():
    p = waveform.peaks(audio.tone(500, SR, amp=32767), SR, 20)
    assert max(p) <= 1.0 and all(round(v, 3) == v for v in p)


def test_loud_then_quiet_shows_the_shape():
    pcm = audio.tone(500, SR, amp=20000) + audio.silence(500, SR)
    p = waveform.peaks(pcm, SR, 10)
    assert min(p[:5]) > 0.5 and max(p[5:]) == 0.0


def test_empty_audio_and_bad_bins():
    assert waveform.peaks(b"", SR, 8) == [0.0] * 8
    with pytest.raises(ValueError):
        waveform.peaks(audio.tone(10, SR), SR, 0)


def test_bin_ms():
    assert waveform.bin_ms(10_000, 500) == 20
    with pytest.raises(ValueError):
        waveform.bin_ms(1000, 0)
