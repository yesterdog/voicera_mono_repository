"""Wire protocol: must match what voice_2_voice_server actually sends.

NOTE: docs/reference/websocket-api.md says downlink is `media`/`clear`, but the
real serializer emits `playAudio`/`clearAudio`. We accept both, and tests pin
the real names.
"""
import base64
import json

import pytest

from apps.simulator import protocol

PCM = b"\x01\x00\x02\x00" * 160


def _audio(event):
    return json.dumps({"event": event, "media": {
        "contentType": "audio/x-l16", "sampleRate": 16000,
        "payload": base64.b64encode(PCM).decode()}, "streamId": "s"})


@pytest.mark.parametrize("event", ["playAudio", "media"])
def test_parses_audio_downlink(event):
    m = protocol.parse_downlink(_audio(event))
    assert m.kind == "audio" and m.pcm == PCM and m.sample_rate == 16000


@pytest.mark.parametrize("event", ["clearAudio", "clear"])
def test_parses_clear(event):
    assert protocol.parse_downlink(json.dumps({"event": event})).kind == "clear"


def test_parses_transcript():
    m = protocol.parse_downlink(json.dumps(
        {"event": "transcript", "role": "assistant", "content": "नमस्ते", "timestamp": "t"}))
    assert (m.kind, m.role, m.content) == ("transcript", "assistant", "नमस्ते")


def test_parses_bot_event_and_test_start():
    e = protocol.parse_downlink(json.dumps({"event": "bot_event", "name": "interruption", "t_ms": 12.5}))
    assert (e.kind, e.name, e.t_ms) == ("bot_event", "interruption", 12.5)
    s = protocol.parse_downlink(json.dumps({"event": "test_start", "server_t_ms": 3.0}))
    assert (s.kind, s.server_t_ms) == ("test_start", 3.0)


@pytest.mark.parametrize("raw", ["not json", "[]", "{}", '{"event": "weird"}',
                                 '{"event":"playAudio"}', '{"event":"playAudio","media":{}}',
                                 '{"event":"playAudio","media":{"payload":"!!!notb64"}}'])
def test_garbage_never_raises(raw):
    assert protocol.parse_downlink(raw).kind == "unknown"


def test_bytes_input_ok():
    assert protocol.parse_downlink(_audio("playAudio").encode()).kind == "audio"


def test_uplink_builders_match_server_expectations():
    start = json.loads(protocol.start_msg("call1", "stream1"))
    assert start == {"event": "start", "start": {"callSid": "call1", "streamSid": "stream1"}}
    media = json.loads(protocol.media_msg(PCM))
    assert media["event"] == "media"
    assert media["media"]["contentType"] == "audio/x-l16"
    assert media["media"]["sampleRate"] == 16000
    assert base64.b64decode(media["media"]["payload"]) == PCM
    assert json.loads(protocol.stop_msg("call1")) == {"event": "stop", "stop": {"callSid": "call1"}}


def test_media_rejects_odd_length_pcm():
    with pytest.raises(ValueError):
        protocol.media_msg(b"\x00\x01\x02")
