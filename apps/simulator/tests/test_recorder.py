import json
import wave

import numpy as np

from apps.simulator import audio
from apps.simulator.recorder import RunRecorder

SR = 16000


def read(p):
    with wave.open(str(p)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2"), w.getframerate()


def test_finalize_writes_all_artifacts(tmp_path):
    r = RunRecorder(tmp_path, SR)
    r.bot_audio(500, audio.tone(100, SR, amp=8000))
    r.testbot_audio(800, audio.tone(100, SR, amp=8000))
    r.event(500, "bot", "bot_started_speaking")
    r.finalize(duration_ms=1000, meta={"scenario": "मराठी", "seed": 7})
    for f in ["bot.wav", "testbot.wav", "mixed.wav", "events.jsonl", "frames.jsonl", "summary.json"]:
        assert (tmp_path / f).exists(), f
    summ = json.loads((tmp_path / "summary.json").read_text(encoding="utf-8"))
    assert summ["meta"]["scenario"] == "मराठी" and summ["duration_ms"] == 1000


def test_tracks_are_time_aligned_and_equal_length(tmp_path):
    r = RunRecorder(tmp_path, SR)
    r.bot_audio(500, audio.tone(100, SR, amp=8000))
    r.testbot_audio(800, audio.tone(100, SR, amp=8000))
    r.finalize(duration_ms=1000, meta={})
    bot, sr = read(tmp_path / "bot.wav"); tb, _ = read(tmp_path / "testbot.wav"); mix, _ = read(tmp_path / "mixed.wav")
    assert sr == SR and len(bot) == len(tb) == len(mix) == SR
    ms = lambda a, s, e: np.abs(a[SR * s // 1000: SR * e // 1000]).max()
    assert ms(bot, 0, 450) == 0 and ms(bot, 500, 600) > 1000 and ms(bot, 650, 1000) == 0
    assert ms(tb, 0, 750) == 0 and ms(tb, 800, 900) > 1000
    assert ms(mix, 500, 600) > 1000 and ms(mix, 800, 900) > 1000


def test_clear_flushes_unplayed_bot_audio(tmp_path):
    r = RunRecorder(tmp_path, SR)
    for _ in range(100):          # 2 s arrives instantly
        r.bot_audio(0, audio.tone(20, SR, amp=8000))
    r.clear(500)
    r.finalize(duration_ms=2000, meta={})
    bot, _ = read(tmp_path / "bot.wav")
    ms = lambda s, e: np.abs(bot[SR * s // 1000: SR * e // 1000]).max()
    assert ms(0, 480) > 1000 and ms(520, 2000) == 0


def test_raw_frames_are_replayable(tmp_path):
    r = RunRecorder(tmp_path, SR)
    pcm = audio.tone(20, SR, amp=8000)
    r.bot_audio(10, pcm); r.testbot_audio(20, pcm); r.clear(30)
    r.finalize(duration_ms=100, meta={})
    rows = [json.loads(l) for l in (tmp_path / "frames.jsonl").read_text().splitlines()]
    assert [(x["dir"], x["t_ms"]) for x in rows] == [("bot", 10), ("testbot", 20), ("clear", 30)]
    import base64
    assert base64.b64decode(rows[0]["pcm_b64"]) == pcm


def test_audio_past_duration_is_truncated_not_crashing(tmp_path):
    r = RunRecorder(tmp_path, SR)
    r.bot_audio(900, audio.tone(500, SR, amp=8000))
    r.finalize(duration_ms=1000, meta={})
    bot, _ = read(tmp_path / "bot.wav")
    assert len(bot) == SR
