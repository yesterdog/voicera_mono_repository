import asyncio
import wave

import numpy as np
import pytest

from apps.loadtest.recorder import StereoRecorder
from apps.loadtest.script import Question
from apps.loadtest.speech import SpeechBank, SpeechCache, SpeechError, cache_file
from apps.simulator import audio, protocol
from apps.simulator.caller_speech import SpeechSynthesisError

from .helpers import run

QS = [Question(0, "first", "hi"), Question(1, "second", "hi"), Question(2, "first", "hi")]


class CountingSynth:
    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail or {}

    async def __call__(self, text, language, sr):
        self.calls.append((text, language, sr))
        outcome = self.fail.get(text)
        if isinstance(outcome, list):
            if outcome:
                raise SpeechSynthesisError(outcome.pop(0))
        elif outcome:
            raise SpeechSynthesisError(outcome)
        return audio.tone(200, sr)


# ---- cache ------------------------------------------------------------------------------
def test_each_distinct_question_is_synthesised_once(tmp_path):
    synth = CountingSynth()
    cache = SpeechCache(tmp_path, "shubh", synth)
    run(cache.ensure(QS, 8000))
    assert sorted(t for t, _l, _s in synth.calls) == ["first", "second"]   # 3 questions, 2 distinct
    assert cache.synthesised == 2
    again = SpeechCache(tmp_path, "shubh", synth)
    run(again.ensure(QS, 8000))
    assert len(synth.calls) == 2 and again.reused == 2 and again.synthesised == 0


def test_the_cache_is_keyed_by_rate_and_speaker(tmp_path):
    synth = CountingSynth()
    run(SpeechCache(tmp_path, "shubh", synth).ensure(QS[:1], 8000))
    run(SpeechCache(tmp_path, "shubh", synth).ensure(QS[:1], 16000))
    run(SpeechCache(tmp_path, "other", synth).ensure(QS[:1], 8000))
    assert len(synth.calls) == 3
    assert cache_file(tmp_path, QS[0], "shubh", 8000) != cache_file(tmp_path, QS[0], "shubh", 16000)


def test_a_corrupt_cache_file_is_replaced(tmp_path):
    synth = CountingSynth()
    path = cache_file(tmp_path, QS[0], "shubh", 8000)
    path.write_bytes(b"not a wav")
    run(SpeechCache(tmp_path, "shubh", synth).ensure(QS[:1], 8000))
    assert len(synth.calls) == 1 and path.stat().st_size > 100


def test_transient_errors_are_retried_and_permanent_ones_are_not(tmp_path):
    flaky = CountingSynth(fail={"first": ["Sarvam text-to-speech returned HTTP 429"] * 2})
    run(SpeechCache(tmp_path, "s", flaky, backoff_s=0.01).ensure(QS[:1], 8000))
    assert len(flaky.calls) == 3
    bad = CountingSynth(fail={"first": "No Sarvam API key is configured"})
    with pytest.raises(SpeechError, match="No Sarvam API key"):
        run(SpeechCache(tmp_path / "b", "s", bad, backoff_s=0.01).ensure(QS[:1], 8000))
    assert len(bad.calls) == 1


def test_a_failure_lists_the_questions_and_leaves_no_partial_file(tmp_path):
    synth = CountingSynth(fail={"second": "Sarvam text-to-speech returned HTTP 500"})
    cache = SpeechCache(tmp_path, "s", synth, retries=1, backoff_s=0.01)
    with pytest.raises(SpeechError, match=r"1 question\(s\).*question 2"):
        run(cache.ensure(QS, 8000))
    assert not cache_file(tmp_path, QS[1], "s", 8000).exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_synthesis_concurrency_is_bounded(tmp_path):
    live = peak = 0

    async def synth(text, language, sr):
        nonlocal live, peak
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(0.02)
        live -= 1
        return audio.tone(100, sr)

    many = [Question(i, f"q{i}", "hi") for i in range(12)]
    run(SpeechCache(tmp_path, "s", synth, concurrency=3).ensure(many, 8000))
    assert peak == 3


# ---- bank -------------------------------------------------------------------------------
def test_the_bank_encodes_whole_20ms_frames_ready_to_send(tmp_path):
    run(SpeechCache(tmp_path, "shubh", CountingSynth()).ensure(QS, 8000))
    bank = SpeechBank.load(tmp_path, QS, "shubh", 8000, "mulaw", keep_pcm=True)
    u = bank.utterance(QS[0])
    assert len(u) == 10 and u.total_ms == 200       # 200 ms of speech = ten 20 ms frames
    assert all(len(c) == 320 for c in u.pcm)         # 160 samples x 2 bytes
    assert bank.utterance(QS[0]) is bank.utterance(QS[2])   # same text, shared
    msg = u.messages[0]
    assert '"contentType": "audio/x-mulaw"' in msg and '"sampleRate": 8000' in msg
    assert protocol.parse_downlink(msg).kind == "audio"


def test_a_partial_last_frame_is_padded_so_every_frame_is_the_same_length():
    q = Question(0, "x", "hi")
    bank = SpeechBank.from_pcm({q: audio.tone(50, 8000)}, 8000, "l16")   # 400 samples = 2.5 frames
    u = bank.utterance(q)
    assert len(u) == 3 and all(len(c) == 320 for c in u.pcm)


def test_the_bank_keeps_no_pcm_when_not_recording(tmp_path):
    run(SpeechCache(tmp_path, "shubh", CountingSynth()).ensure(QS, 8000))
    bank = SpeechBank.load(tmp_path, QS, "shubh", 8000, "mulaw", keep_pcm=False)
    assert bank.utterance(QS[0]).pcm == [] and len(bank.utterance(QS[0]).messages) == 10


def test_a_missing_speech_file_names_the_question(tmp_path):
    with pytest.raises(SpeechError, match="question 1"):
        SpeechBank.load(tmp_path, QS, "shubh", 8000, "mulaw", keep_pcm=False)


# ---- recorder ---------------------------------------------------------------------------
def frame(value: int, n: int = 160) -> bytes:
    return np.full(n, value, dtype="<i2").tobytes()


def test_channels_are_caller_left_agent_right_and_stay_aligned(tmp_path):
    rec = StereoRecorder(tmp_path / "c.wav", 8000)
    for i in range(4):
        rec.write(frame(100 + i) if i < 2 else frame(0), frame(-1) if i % 2 else b"")   # b"": agent idle
    assert rec.close() == 4 * 160 * 4
    with wave.open(str(tmp_path / "c.wav")) as w:
        assert (w.getnchannels(), w.getframerate()) == (2, 8000)
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").reshape(-1, 2)
    left, right = data[:, 0], data[:, 1]
    assert list(left[::160]) == [100, 101, 0, 0] and list(right[::160]) == [0, -1, 0, -1]


def test_the_recorder_stops_at_its_cap_and_still_closes_a_valid_file(tmp_path):
    rec = StereoRecorder(tmp_path / "c.wav", 8000, cap_bytes=2000)
    for _ in range(50):
        rec.write(frame(5), frame(6))
    assert rec.truncated
    size = rec.close()
    assert 0 < size <= 2000
    with wave.open(str(tmp_path / "c.wav")) as w:
        assert w.getnframes() * 4 == size


def test_memory_stays_flat_for_a_long_call(tmp_path):
    rec = StereoRecorder(tmp_path / "c.wav", 8000)
    for _ in range(5000):   # 100 seconds
        rec.write(frame(1), frame(2))
    assert len(rec._buf) < 70 * 1024     # flushed to disk, not accumulated
    rec.close()
