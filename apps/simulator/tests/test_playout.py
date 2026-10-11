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


def test_one_run_definition_shared_by_session_clock_and_verifier():
    """`current_run_ms` (used to time a barge-in) and `run_end_ms` (used to verify
    it) must agree on what one continuous speech run is, or a barge-in can be
    timed against a run the verifier then refuses to recognise."""
    p = Playout(SR)
    p.on_audio(0, F(200))
    p.on_audio(350, F(200))  # 150 ms of silence in between
    assert p.current_run_ms(400) == 50     # a new run began at 350
    assert p.run_end_ms(400) == 550
    q = Playout(SR)
    q.on_audio(0, F(200))
    q.on_audio(260, F(200))  # 60 ms gap: still one run for both
    assert q.current_run_ms(300) == 300
    assert q.run_end_ms(300) == 460


def test_arrival_jitter_does_not_read_as_silence():
    """Real-time audio arrives in 20 ms packets, so 'now' regularly lands just
    after the last received block. That must still count as speaking."""
    p = Playout(SR)
    p.on_audio(0, F(200))
    assert p.run_end_ms(200) == 200      # exactly at the end
    assert p.run_end_ms(230) == 200      # 30 ms late: jitter, still the same run
    assert p.current_run_ms(230) == 230
    assert p.run_end_ms(260) is None     # beyond two packets: really silent
    assert p.current_run_ms(260) == 0


# ---- natural speech has pauses; the caller must not mistake them for silence ----
def test_audible_between():
    p = Playout(SR)
    p.on_audio(0, F(200))
    p.on_audio(500, F(100))
    assert p.audible_between(100, 150)
    assert p.audible_between(190, 260)        # overlaps the end of the first block
    assert not p.audible_between(210, 490)
    assert p.audible_between(450, 520)


def test_last_audible_end_before():
    p = Playout(SR)
    p.on_audio(0, F(200))
    p.on_audio(500, F(100))
    assert p.last_audible_end_ms_before(400) == 200
    assert p.last_audible_end_ms_before(550) == 550   # block in progress counts up to t
    assert p.last_audible_end_ms_before(0) is None


def test_utterance_gap_bridges_natural_pauses_but_default_does_not():
    from apps.simulator.playout import UTTERANCE_GAP_MS
    p = Playout(SR)
    p.on_audio(0, F(500))
    p.on_audio(900, F(500))      # 400 ms phrase pause, then more speech
    assert p.run_end_ms(300) == 500                          # packet-level run ends at the pause
    assert p.run_end_ms(300, merge_gap_ms=UTTERANCE_GAP_MS) == 1400   # one utterance
    assert p.current_run_ms(1200, merge_gap_ms=UTTERANCE_GAP_MS) == 1200
