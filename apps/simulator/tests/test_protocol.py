"""Wire protocol: must match what the telephony serializers in apps/telephony
(Plivo-compatible Vobiz/Plivo) actually send.

The downlink events are `playAudio` / `clearAudio`; older docs call them
`media` / `clear`. We accept both and the tests pin the real names. Audio is
base64 mu-law (8 kHz, default) or raw L16 (Vobiz at 16 kHz).
"""
import base64
import json

import pytest

from apps.simulator import audio, protocol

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


def test_parses_bot_event():
    e = protocol.parse_downlink(json.dumps({"event": "bot_event", "name": "interruption", "t_ms": 12.5}))
    assert (e.kind, e.name, e.t_ms) == ("bot_event", "interruption", 12.5)


def test_parses_simulator_start_handshake():
    s = protocol.parse_downlink(json.dumps({
        "event": "simulator_start", "server_t_ms": 3.0, "observer": True,
        "provider": "vobiz", "codec": "mulaw", "sample_rate": 8000}))
    assert s.kind == "simulator_start" and s.server_t_ms == 3.0
    assert (s.provider, s.codec, s.sample_rate) == ("vobiz", "mulaw", 8000)


def test_handshake_without_wire_format_is_unknown():
    assert protocol.parse_downlink(json.dumps({"event": "simulator_start"})).kind == "unknown"


def test_mulaw_downlink_is_decoded_to_pcm16():
    from apps.simulator import codec
    pcm = audio.tone(40, 8000, amp=9000)
    raw = json.dumps({"event": "playAudio", "media": {
        "contentType": "audio/x-mulaw", "sampleRate": 8000,
        "payload": base64.b64encode(codec.mulaw_encode(pcm)).decode()}})
    m = protocol.parse_downlink(raw)
    assert m.kind == "audio" and m.sample_rate == 8000 and len(m.pcm) == len(pcm)
    assert m.pcm == codec.mulaw_decode(codec.mulaw_encode(pcm))


def test_unknown_content_type_is_unknown_not_garbage_audio():
    raw = json.dumps({"event": "playAudio", "media": {
        "contentType": "audio/opus", "sampleRate": 8000,
        "payload": base64.b64encode(b"\x00\x01").decode()}})
    assert protocol.parse_downlink(raw).kind == "unknown"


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


def test_media_msg_mulaw_matches_what_the_serializer_expects():
    from apps.simulator import codec
    pcm = audio.tone(40, 8000, amp=9000)
    media = json.loads(protocol.media_msg(pcm, codec="mulaw", sample_rate=8000))["media"]
    assert media["contentType"] == "audio/x-mulaw" and media["sampleRate"] == 8000
    assert base64.b64decode(media["payload"]) == codec.mulaw_encode(pcm)


def test_media_msg_rejects_unknown_codec():
    with pytest.raises(ValueError):
        protocol.media_msg(PCM, codec="opus", sample_rate=8000)


def test_start_msg_can_carry_numbers():
    start = json.loads(protocol.start_msg("c", "s", from_number="+911", to_number="+912"))["start"]
    assert start["from"] == "+911" and start["to"] == "+912"
