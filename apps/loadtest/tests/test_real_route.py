"""The load caller against the REAL simulator route, Pipecat transport and serializers.

Only STT/LLM/TTS are replaced by the scripted bot from the simulator's own wire test, so no
credentials are needed. This proves the caller's assumptions about real frames and events
(not just those of our mock callee). Skipped when Pipecat is not installed.
"""
import wave

import pytest

pytest.importorskip("pipecat")
from apps.simulator.tests.test_wire_e2e import live_server  # noqa: E402,F401  (pytest fixture)

from apps.loadtest.caller import COMPLETED, LoadCaller  # noqa: E402
from apps.loadtest.config import LoadTestConfig  # noqa: E402
from apps.loadtest.probe import probe_wire  # noqa: E402
from apps.loadtest.script import Question  # noqa: E402
from apps.loadtest.speech import SpeechBank  # noqa: E402
from apps.simulator import audio  # noqa: E402

from .helpers import run  # noqa: E402

WIRES = [("mulaw", 8000), ("l16", 16000)]


def cfg(url):
    return LoadTestConfig(url=url, script="x", greeting_timeout_s=10, answer_timeout_s=6, answer_max_s=12,
                          think_time_s=0.1, answer_settle_s=0.4, handshake_timeout_s=10)


@pytest.mark.parametrize("codec,rate", WIRES)
def test_probe_learns_the_real_wire_format(live_server, codec, rate):
    url = live_server(rate)
    wire = run(probe_wire(url))
    assert (wire.codec, wire.sample_rate, wire.provider) == (codec, rate, "vobiz")


@pytest.mark.parametrize("codec,rate", WIRES)
def test_a_call_against_the_real_route_gets_its_answers_recorded(live_server, tmp_path, codec, rate):
    url = live_server(rate)
    qs = [Question(i, f"q{i}", "hi") for i in range(2)]
    bank = SpeechBank.from_pcm({q: audio.tone(500, rate, amp=9000) for q in qs}, rate, codec)
    result = run(LoadCaller(cfg(url), bank, qs, call_id="c1", caller_no=0, url=url,
                            call_dir=tmp_path / "c1").run())
    assert result.outcome == COMPLETED, result.reason
    assert result.dropped_frames == 0              # every real frame matched the announced format
    assert result.greeting_ms is not None and result.greeting_ms < 3000
    assert [q.status for q in result.questions] == ["answered", "answered"]
    for q in result.questions:
        # the scripted bot cuts in after 150 ms of speech and answers 0.5 s later: ~150 ms after the 500 ms question
        assert 0 < q.reply_latency_ms < 4000
        assert q.answer_audio_ms >= 300
    with wave.open(result.recording) as w:
        assert (w.getnchannels(), w.getframerate()) == (2, rate)
        assert w.getnframes() / rate > 6            # greeting + two questions and answers
