"""Playout model: the bot sends TTS faster than real time, so *arrival* time is
not *audible* time. Interruption analysis must run on what the caller would
actually have heard, and `clearAudio` drops whatever has not played yet."""
from apps.simulator import audio
from apps.simulator.playout import Playout

SR = 16000
F = lambda ms, amp=8000: audio.tone(ms, SR, amp=amp)


def burst(p, t, total_ms, frame_ms=20):
    for _ in range(total_ms // frame_ms):
        p.on_audio(t, F(frame_ms))


def test_realtime_frames_play_at_arrival():
    p = Playout(SR)
    for i in range(10):
        p.on_audio(i * 20, F(20))
    assert p.is_audible_at(50) and not p.is_audible_at(250)
    assert p.last_audible_end_ms() == 200


def test_fast_burst_plays_back_serially_not_at_arrival():
    p = Playout(SR)
    burst(p, 0, 2000)  # 2 s of audio arrives instantly
    assert p.is_audible_at(1500)
    assert p.last_audible_end_ms() == 2000


def test_clear_drops_unplayed_audio():
    p = Playout(SR)
    burst(p, 0, 2000)
    p.on_clear(500)
    assert p.is_audible_at(400)
    assert not p.is_audible_at(600)
    assert p.last_audible_end_ms() == 500


def test_clear_truncates_frame_in_progress():
    p = Playout(SR)
    p.on_audio(0, F(100))
    p.on_clear(30)
    assert p.last_audible_end_ms() == 30


def test_audio_after_clear_plays_from_arrival():
    p = Playout(SR)
    burst(p, 0, 1000)
    p.on_clear(200)
    p.on_audio(900, F(100))
    assert not p.is_audible_at(500)
    assert p.is_audible_at(950)
    assert p.last_audible_end_ms() == 1000


def test_silence_frames_are_not_audible_but_take_time():
    p = Playout(SR)
    p.on_audio(0, audio.silence(100, SR))
    p.on_audio(0, F(100))
    assert not p.is_audible_at(50)
    assert p.is_audible_at(150)


def test_speech_intervals_merge_small_gaps():
    p = Playout(SR)
    p.on_audio(0, F(200))
    p.on_audio(200, audio.silence(100, SR))
    p.on_audio(300, F(200))
    p.on_audio(1000, F(100))
    assert p.speech_intervals(merge_gap_ms=150) == [(0, 500), (1000, 1100)]
    assert p.speech_intervals(merge_gap_ms=0) == [(0, 200), (300, 500), (1000, 1100)]


def test_speech_run_end_for_time():
    p = Playout(SR)
    p.on_audio(0, F(200))
    p.on_audio(1000, F(100))
    assert p.run_end_ms(100, merge_gap_ms=150) == 200
    assert p.run_end_ms(500, merge_gap_ms=150) is None  # nothing audible at 500
    assert p.run_end_ms(1050, merge_gap_ms=150) == 1100


def test_render_places_audio_at_correct_offset():
    import numpy as np
    p = Playout(SR)
    p.on_audio(500, F(100))
    pcm = p.render(total_ms=1000)
    assert len(pcm) == audio.silence(1000, SR).__len__()
    arr = np.frombuffer(pcm, dtype="<i2")
    assert np.abs(arr[: SR * 400 // 1000]).max() == 0
    assert np.abs(arr[SR * 500 // 1000 : SR * 600 // 1000]).max() > 1000
    assert np.abs(arr[SR * 650 // 1000 :]).max() == 0
