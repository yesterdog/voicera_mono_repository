"""Caller speech synthesis (Sarvam Bulbul). HTTP is mocked; no network."""
import base64
import io
import json
import wave

import httpx
import pytest

from apps.simulator import audio
from apps.simulator.caller_speech import SpeechSynthesisError, sarvam_tts

SR = 8000


def wav_b64(pcm: bytes, rate: int = SR, channels: int = 1) -> str:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(channels); w.setsampwidth(2); w.setframerate(rate); w.writeframes(pcm)
    return base64.b64encode(buf.getvalue()).decode()


def client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def run(coro):
    import asyncio
    return asyncio.run(coro)


def test_returns_pcm_and_sends_the_documented_request():
    pcm = audio.tone(300, SR)
    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["url"], seen["key"] = str(req.url), req.headers.get("api-subscription-key")
        seen["body"] = json.loads(req.content)
        return httpx.Response(200, json={"audios": [wav_b64(pcm)]})

    out = run(sarvam_tts("रुकिए", "hi", SR, "KEY123", http=client(handler)))
    assert out == pcm
    assert seen["url"] == "https://api.sarvam.ai/text-to-speech"
    assert seen["key"] == "KEY123"
    assert seen["body"]["target_language_code"] == "hi-IN"
    assert seen["body"]["speech_sample_rate"] == SR and seen["body"]["model"] == "bulbul:v3"
    assert seen["body"]["text"] == "रुकिए"


def test_marathi_language_code():
    seen = {}

    def handler(req):
        seen["lang"] = json.loads(req.content)["target_language_code"]
        return httpx.Response(200, json={"audios": [wav_b64(audio.tone(100, SR))]})

    run(sarvam_tts("थांबा", "mr", SR, "k", http=client(handler)))
    assert seen["lang"] == "mr-IN"


@pytest.mark.parametrize("status", [401, 403, 429, 500])
def test_http_errors_become_a_clear_error_without_leaking_the_key(status):
    def handler(req):
        return httpx.Response(status, json={"error": {"message": "bad key sk_SECRET"}})

    with pytest.raises(SpeechSynthesisError) as exc:
        run(sarvam_tts("x", "hi", SR, "sk_SECRET", http=client(handler)))
    assert str(status) in str(exc.value) and "sk_SECRET" not in str(exc.value)


def test_wrong_sample_rate_or_channels_is_rejected_not_played():
    def wrong_rate(req):
        return httpx.Response(200, json={"audios": [wav_b64(audio.tone(100, 16000), rate=16000)]})

    def stereo(req):
        return httpx.Response(200, json={"audios": [wav_b64(audio.tone(100, SR) * 2, channels=2)]})

    for h in (wrong_rate, stereo):
        with pytest.raises(SpeechSynthesisError):
            run(sarvam_tts("x", "hi", SR, "k", http=client(h)))


@pytest.mark.parametrize("payload", [{}, {"audios": []}, {"audios": ["!!notbase64"]}, {"audios": [base64.b64encode(b"junk").decode()]}])
def test_malformed_responses(payload):
    with pytest.raises(SpeechSynthesisError):
        run(sarvam_tts("x", "hi", SR, "k", http=client(lambda r: httpx.Response(200, json=payload))))


def test_missing_key_and_unsupported_language():
    with pytest.raises(SpeechSynthesisError, match="Sarvam"):
        run(sarvam_tts("x", "hi", SR, "", http=client(lambda r: httpx.Response(200))))
    with pytest.raises(SpeechSynthesisError, match="language"):
        run(sarvam_tts("x", "en", SR, "k", http=client(lambda r: httpx.Response(200))))


def test_network_failure_is_wrapped():
    def boom(req):
        raise httpx.ConnectError("no route")

    with pytest.raises(SpeechSynthesisError):
        run(sarvam_tts("x", "hi", SR, "k", http=client(boom)))
