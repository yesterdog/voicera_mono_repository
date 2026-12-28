"""The Bodhan (IndicSpeak-v2) voice for the callers: request shape, WAV parsing, resampling, config."""
import json
import struct

import httpx
import numpy as np
import pytest

from apps.loadtest.config import ConfigError, LoadTestConfig
from apps.loadtest.speech import (BodhanSynth, bodhan_voice, pcm_from_streamed_wav,
                                  resample_pcm16)
from apps.simulator.caller_speech import SpeechSynthesisError

from .helpers import run

URL = "wss://example.test/agent/org1/agent1"


def sine(freq, rate, ms=500, amp=8000):
    t = np.arange(int(rate * ms / 1000)) / rate
    return (amp * np.sin(2 * np.pi * freq * t)).astype("<i2").tobytes()


def wav(pcm, rate, *, dummy_sizes=False, channels=1, bits=16, fmt=1, extra_chunk=False):
    fmt_chunk = b"fmt " + struct.pack("<IHHIIHH", 16, fmt, channels, rate, rate * channels * bits // 8,
                                      channels * bits // 8, bits)
    extra = b"LIST" + struct.pack("<I", 3) + b"abc" + b"\x00" if extra_chunk else b""   # odd size, padded
    size = 0xFFFFFFFF if dummy_sizes else len(pcm)
    riff = 0xFFFFFFFF if dummy_sizes else 4 + len(fmt_chunk) + len(extra) + 8 + len(pcm)
    return b"RIFF" + struct.pack("<I", riff) + b"WAVE" + fmt_chunk + extra + b"data" + struct.pack("<I", size) + pcm


# ---- WAV parsing ------------------------------------------------------------------------
def test_streamed_wav_with_dummy_sizes_is_read():
    pcm = sine(300, 24000)
    got, rate = pcm_from_streamed_wav(wav(pcm, 24000, dummy_sizes=True))
    assert (got, rate) == (pcm, 24000)


def test_an_extra_odd_sized_chunk_before_the_audio_is_skipped():
    pcm = sine(300, 24000)
    assert pcm_from_streamed_wav(wav(pcm, 24000, extra_chunk=True)) == (pcm, 24000)


def test_a_dangling_odd_byte_is_dropped():
    pcm = sine(300, 24000)
    got, _ = pcm_from_streamed_wav(wav(pcm, 24000, dummy_sizes=True) + b"\x01")
    assert got == pcm


@pytest.mark.parametrize("bad", [b"", b"not a wav file at all", wav(b"\0\0", 24000, channels=2),
                                 wav(b"\0\0", 24000, bits=8), wav(b"\0\0", 24000, fmt=3)])
def test_audio_that_is_not_16_bit_mono_pcm_is_refused(bad):
    with pytest.raises(SpeechSynthesisError):
        pcm_from_streamed_wav(bad)


# ---- resampling -------------------------------------------------------------------------
def test_resampling_24k_to_16k_keeps_length_and_a_speech_tone():
    pcm = sine(1000, 24000, ms=1000)
    out = resample_pcm16(pcm, 24000, 16000)
    x = np.frombuffer(out, "<i2").astype(float)
    assert len(x) == 16000
    mid = x[2000:-2000]                                   # ignore the filter's edges
    assert 0.9 * 8000 / np.sqrt(2) < np.sqrt(np.mean(mid ** 2)) < 1.1 * 8000 / np.sqrt(2)


def test_resampling_removes_what_16k_cannot_carry():
    pcm = sine(10000, 24000, ms=1000)                     # above the 8 kHz Nyquist of the output
    x = np.frombuffer(resample_pcm16(pcm, 24000, 16000), "<i2").astype(float)
    assert np.sqrt(np.mean(x[2000:-2000] ** 2)) < 300     # would alias into the passband if unfiltered


def test_resampling_to_the_same_rate_is_a_no_op():
    pcm = sine(500, 16000)
    assert resample_pcm16(pcm, 16000, 16000) is pcm and resample_pcm16(b"", 24000, 16000) == b""


# ---- the request ------------------------------------------------------------------------
def synth_with(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return BodhanSynth("k-test", http=client, **kw)


def test_request_is_shaped_like_the_bodhan_guide_and_returns_16k_pcm():
    seen = {}

    def handler(request):
        seen.update(url=str(request.url), auth=request.headers["authorization"], body=json.loads(request.content))
        return httpx.Response(200, content=wav(sine(400, 24000), 24000, dummy_sizes=True))

    out = run(synth_with(handler)("What is the tallest mountain?", "en", 16000))
    assert seen["url"] == "https://api.bodhan.ai/v1/audio/speech" and seen["auth"] == "Bearer k-test"
    body = seen["body"]
    assert (body["model"], body["input"], body["voice"]) == ("IndicSpeak-v2", "What is the tallest mountain?", "amit")
    assert json.loads(body["instructions"]) == {"language": "en", "pace": "moderate"}   # a JSON object sent as a string
    assert len(out) == 2 * 8000 and len(out) % 2 == 0                                   # 0.5 s at 16 kHz


def test_a_named_voice_is_sent_as_given():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, content=wav(sine(400, 24000), 24000))

    run(synth_with(handler, voice="kavya")("namaste", "hi", 16000))
    assert seen["voice"] == "kavya"


@pytest.mark.parametrize("status", [401, 403, 422, 429, 503])
def test_http_errors_become_speech_errors_that_the_cache_can_retry_on(status):
    synth = synth_with(lambda request: httpx.Response(status, json={"error": "nope"}))
    with pytest.raises(SpeechSynthesisError, match=f"HTTP {status}") as e:
        run(synth("hello", "en", 16000))
    assert "k-test" not in str(e.value)                  # the key never appears in a message


def test_no_key_is_a_clear_error_and_no_request_is_made():
    calls = []
    synth = BodhanSynth("", http=httpx.AsyncClient(transport=httpx.MockTransport(lambda r: calls.append(r))))
    with pytest.raises(SpeechSynthesisError, match="BODHAN_TTS_API_KEY"):
        run(synth("hello", "en", 16000))
    assert calls == []


def test_a_language_without_a_default_voice_needs_a_named_one():
    with pytest.raises(SpeechSynthesisError, match="default voice"):
        bodhan_voice("ur", None)
    assert bodhan_voice("ur", "saba") == "saba" and bodhan_voice("mr", None) == "chinmay"


# ---- config -----------------------------------------------------------------------------
def cfg(**kw):
    return LoadTestConfig(url=URL, script="questions.txt", **kw).validate()


def test_sarvam_stays_the_default_and_its_cache_key_is_unchanged():
    c = cfg(language="en")
    assert c.tts_provider == "sarvam" and c.speech_voice == "shubh"


def test_bodhan_gets_its_own_cache_key_so_it_never_reuses_sarvam_audio():
    assert cfg(language="en", tts_provider="bodhan").speech_voice == "bodhan:amit"
    assert cfg(language="hi", tts_provider="bodhan", speaker="kavya").speech_voice == "bodhan:kavya"


def test_an_unknown_tts_provider_is_refused():
    with pytest.raises(ConfigError, match="tts_provider"):
        cfg(tts_provider="espeak")


def test_the_bodhan_key_is_masked_in_the_saved_config_and_the_repr():
    c = cfg(bodhan_api_key="k-secret")
    assert c.public_dict()["bodhan_api_key"] == "***"
    assert "k-secret" not in json.dumps(c.public_dict()) and "k-secret" not in repr(c)
