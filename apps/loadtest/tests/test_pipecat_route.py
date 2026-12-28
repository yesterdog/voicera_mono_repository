"""The browser-call route ``/agent/{org}/{agent}``: Pipecat protobuf frames and RTVI messages.

The wire module is checked against Pipecat's own serializer; the caller, the probe and the whole
master run are checked against ``MockBrowserCallee``, which was modelled on a capture of a real agent.
"""
import csv
import json
import wave

import pytest
from pipecat.frames.frames import InputAudioRawFrame, OutputAudioRawFrame
from pipecat.frames.protobufs import frames_pb2
from pipecat.serializers.protobuf import ProtobufFrameSerializer

from apps.loadtest import LoadTestConfig, pipecat_wire as pw
from apps.loadtest import cli
from apps.loadtest.caller import (COMPLETED, DROPPED, HUNG_UP, UNRESPONSIVE, LoadCaller)
from apps.loadtest.config import ConfigError
from apps.loadtest.master import run_load_test
from apps.loadtest.probe import ProbeError, probe_pipecat
from apps.loadtest.script import Question
from apps.loadtest.speech import SpeechBank
from apps.simulator import audio

from .helpers import run, threaded_mock
from .mock_browser_callee import MockBrowserCallee

SR = 16000
QUESTIONS = [Question(i, f"question number {i}", "en") for i in range(3)]
PCM = bytes(range(256)) * 5


# ---------------------------------------------------------------------------- the wire module
def test_audio_frames_mean_the_same_to_pipecat_as_the_ones_it_makes_itself():
    mine = pw.encode_audio(PCM, SR)
    theirs = run(ProtobufFrameSerializer().serialize(OutputAudioRawFrame(audio=PCM, sample_rate=SR, num_channels=1)))
    a, b = frames_pb2.Frame.FromString(mine).audio, frames_pb2.Frame.FromString(theirs).audio
    assert (a.audio, a.sample_rate, a.num_channels) == (b.audio, b.sample_rate, b.num_channels)
    # and what pipecat sends is understood by the decoder here
    d = pw.decode(theirs)
    assert (d.kind, d.pcm, d.sample_rate, d.channels) == ("audio", PCM, SR, 1)
    frame = run(ProtobufFrameSerializer().deserialize(mine))
    assert isinstance(frame, InputAudioRawFrame)
    assert (frame.audio, frame.sample_rate, frame.num_channels) == (PCM, SR, 1)


def test_every_downlink_frame_kind_is_decoded():
    def wrap(**kw):
        return frames_pb2.Frame(**kw).SerializeToString()

    d = pw.decode(wrap(audio=frames_pb2.AudioRawFrame(audio=PCM, sample_rate=SR, num_channels=1, id=7, name="x")))
    assert (d.kind, d.pcm, d.sample_rate, d.channels) == ("audio", PCM, SR, 1)
    d = pw.decode(wrap(message=frames_pb2.MessageFrame(data='{"label": "rtvi-ai", "type": "x"}')))
    assert (d.kind, d.text) == ("message", '{"label": "rtvi-ai", "type": "x"}')
    assert pw.decode(wrap(interruption=frames_pb2.InterruptionFrame())).kind == "interruption"
    d = pw.decode(wrap(text=frames_pb2.TextFrame(text="hello")))
    assert (d.kind, d.text) == ("text", "hello")
    d = pw.decode(wrap(transcription=frames_pb2.TranscriptionFrame(text="hi there")))
    assert (d.kind, d.text) == ("transcription", "hi there")


@pytest.mark.parametrize("junk", [b"", b"\xff\xff\xff", b"\x12\x05ab", b"\x12\xff\xff\xff\xff\x0f", b"not protobuf"])
def test_junk_is_ignored_not_fatal(junk):
    assert pw.decode(junk) is None


def test_rtvi_messages_become_the_events_the_caller_understands():
    ev = pw.event_of
    assert ev({"type": "bot-started-speaking"}) == ("bot_started_speaking", "", False)
    assert ev({"type": "bot-stopped-speaking"}) == ("bot_stopped_speaking", "", False)
    assert ev({"type": "user-started-speaking"}) == ("user_started_speaking", "", False)
    # partial transcripts are ignored; the final one is what the agent understood
    assert ev({"type": "user-transcription", "data": {"text": "what is the", "final": False}}) is None
    assert ev({"type": "user-transcription", "data": {"text": "what is the tallest", "final": True}}) == (
        "user_transcript", "what is the tallest", False)
    # what the language model received is kept too, and is preferred when the final transcript was cut short
    assert ev({"type": "user-llm-text", "data": {"text": "what is the tallest mountain"}}) == (
        "user_llm_text", "what is the tallest mountain", False)
    # a sentence is reported twice; only the one that has been spoken is kept
    queued = {"type": "bot-output", "data": {"text": "Mount Everest", "spoken": False, "spoken_status": "new"}}
    said = {"type": "bot-output", "data": {"text": "Mount Everest", "spoken": True, "spoken_status": "completed"}}
    assert ev(queued) is None
    assert ev(said) == ("transcript_assistant", "Mount Everest", False)
    cut = {"type": "bot-output", "data": {"text": "Mount Everest is high", "spoken": True,
                                           "spoken_status": "interrupted",
                                           "spoken_progress": {"accumulated_text": "Mount Ever"}}}
    assert ev(cut) == ("transcript_assistant", "Mount Ever", True)
    for ignored in ("metrics", "bot-tts-started", "bot-llm-text", "user-mute-started"):
        assert ev({"type": ignored}) is None
    assert pw.parse_message("not json") is None
    assert pw.parse_message(json.dumps({"label": "other", "type": "x"})) is None


def test_stage_timings_from_a_metrics_message():
    msg = {"type": "metrics", "data": {"ttfb": [{"processor": "IndicNemotronSTTService#64", "value": 0.469},
                                                  {"processor": "OpenAILLMService#126", "value": 3.13},
                                                  {"processor": "Maya2NativeTTSService#55", "value": 0.103},
                                                  {"processor": "SomethingElse#1", "value": 9}],
                                       "processing": [{"processor": "OpenAILLMService#126", "value": 3.3}]}}
    got = pw.stage_timings(msg)
    assert [s for s, _ in got] == ["stt", "llm", "tts"]
    assert [round(v) for _, v in got] == [469, 3130, 103]
    assert pw.stage_timings({"type": "metrics"}) == [] and pw.stage_timings({"type": "other"}) == []


# ---------------------------------------------------------------------------- settings and options
def test_both_routes_are_accepted_and_the_wire_follows_the_path():
    cfg = LoadTestConfig(url="wss://h.example/agent/o1/a1", script="q.txt").validate()
    assert cfg.dialect() == "pipecat"
    assert LoadTestConfig(url="ws://h/simulator/agent/o1/a1", script="q.txt").validate().dialect() == "simulator"


@pytest.mark.parametrize("url", ["wss://h/agent/o1", "wss://h/agent/o1/a1/extra", "wss://h/other/o1/a1",
                                 "wss://h/simulator/agent/o1"])
def test_a_path_that_is_not_an_agent_route_is_refused(url):
    with pytest.raises(ConfigError, match="/agent/<org>/<agent>"):
        LoadTestConfig(url=url, script="q.txt").validate()


def test_a_provider_makes_no_sense_on_the_browser_route():
    with pytest.raises(ConfigError, match="simulator"):
        LoadTestConfig(url="wss://h/agent/o/a", script="q.txt", provider="plivo").validate()


def test_base_org_agent_dial_the_browser_route_unless_asked_otherwise():
    p = cli.make_parser()
    ns = p.parse_args(["run", "--base", "https://sandbox.example", "--org", "o1", "--agent", "a1", "--script", "q"])
    assert cli._target(ns) == "wss://sandbox.example/agent/o1/a1"
    ns = p.parse_args(["run", "--base", "https://sandbox.example", "--org", "o1", "--agent", "a1",
                       "--route", "simulator", "--script", "q"])
    assert cli._target(ns) == "wss://sandbox.example/simulator/agent/o1/a1"


# ---------------------------------------------------------------------------- one caller
def make_cfg(mock, **kw):
    base = dict(url=mock.url, script="x.txt", think_time_s=0.05, answer_settle_s=0.1, answer_timeout_s=3,
                answer_max_s=6, greeting_timeout_s=3, connect_timeout_s=2, handshake_timeout_s=2)
    base.update(kw)
    return LoadTestConfig(**base)


def make_bank(cfg, questions=QUESTIONS):
    return SpeechBank.from_pcm({q: audio.tone(400 + 100 * q.index, SR) for q in questions}, SR, pw.PIPECAT,
                               keep_pcm=cfg.record == "stereo")


async def call(mock, cfg=None, questions=QUESTIONS, call_dir=None, **kw):
    cfg = cfg or make_cfg(mock)
    c = LoadCaller(cfg, make_bank(cfg, questions), questions, call_id="c1", caller_no=0, url=mock.url,
                   call_dir=call_dir, **kw)
    return await c.run()


def test_a_call_collects_answers_transcripts_timings_and_the_callees_own_stage_times(tmp_path):
    async def go():
        async with MockBrowserCallee(reply_ms=150, answer_ms=400, greeting_ms=400, load_ms=200) as mock:
            return await call(mock, call_dir=tmp_path / "c1")

    r = run(go())
    assert r.outcome == COMPLETED, r.reason
    assert r.questions_asked == r.questions_answered == 3
    assert [q.answer_text for q in r.questions] == ["Answer 1", "Answer 2", "Answer 3"]
    assert [q.understood_text for q in r.questions] == ["question 1", "question 2", "question 3"]
    assert r.greeting_text == "Hello you are speaking to a voice agent"
    assert r.connect_ms is not None and r.handshake_ms is None       # no handshake on this route
    assert r.greeting_ms >= 200                                         # includes the callee's load time
    for q in r.questions:
        assert q.status == "answered" and not q.early_reply and not q.interrupted
        assert 300 < q.reply_latency_ms < 1500, q.reply_latency_ms
        assert 300 < q.answer_audio_ms < 600
        assert q.server_stt_ms == pytest.approx(400) and q.server_llm_ms == pytest.approx(800)
        assert q.server_tts_ms == pytest.approx(100)
    with wave.open(r.recording) as w:
        assert (w.getnchannels(), w.getframerate()) == (2, SR)
    assert (tmp_path / "c1" / "transcript.json").exists()


def test_the_caller_sends_no_token_and_no_stop_message_to_a_browser_agent():
    async def go():
        async with MockBrowserCallee() as mock:
            cfg = make_cfg(mock, token="secret-token", record="none")
            return await call(mock, cfg)

    assert run(go()).outcome == COMPLETED


def test_an_interruption_frame_clears_the_agents_audio_and_the_call_goes_on():
    async def go():
        async with MockBrowserCallee(answer_ms=400, interrupt_first_answer=True) as mock:
            return await call(mock, make_cfg(mock, record="none"))

    r = run(go())
    assert r.outcome == COMPLETED and r.questions_answered == 3


def test_the_ways_a_browser_call_can_end():
    async def ends(**knobs):
        async with MockBrowserCallee(**knobs) as mock:
            return await call(mock, make_cfg(mock, record="none", abort_after_no_answers=2, answer_timeout_s=1.5))

    drop = run(ends(drop_after=1))
    assert drop.outcome == DROPPED and drop.close_code == 1011 and drop.questions_answered == 1
    bye = run(ends(hang_up_after=2))
    assert bye.outcome == HUNG_UP and bye.close_code == 1000 and bye.questions_answered == 2
    quiet = run(ends(silent_after=1))
    assert quiet.outcome == UNRESPONSIVE and quiet.questions_answered == 1
    full = run(ends(max_connections=0))
    assert full.outcome == DROPPED and full.close_code == 1013 and full.questions_asked <= 1


# ---------------------------------------------------------------------------- the probe
def test_the_probe_learns_the_sample_rate_from_the_first_audio_frame():
    async def go():
        async with MockBrowserCallee(load_ms=150) as mock:
            return await probe_pipecat(mock.url, connect_timeout=2, handshake_timeout=3), mock

    wire, mock = run(go())
    assert (wire.codec, wire.sample_rate, wire.provider) == (pw.PIPECAT, SR, None)
    assert wire.handshake_ms >= 100 and mock.total == 1


def test_the_probe_explains_a_phone_agent_that_waits_for_a_start_message():
    async def go():
        async with MockBrowserCallee(wait_for_start=True) as mock:
            await probe_pipecat(mock.url, connect_timeout=2, handshake_timeout=1)

    with pytest.raises(ProbeError, match="telephony"):
        run(go())


def test_the_probe_reports_a_closed_or_unreachable_callee():
    async def closed():
        async with MockBrowserCallee(max_connections=0) as mock:
            await probe_pipecat(mock.url, handshake_timeout=2)

    with pytest.raises(ProbeError, match="1013"):
        run(closed())
    with pytest.raises(ProbeError, match="cannot connect"):
        run(probe_pipecat("ws://127.0.0.1:9/agent/o/a", connect_timeout=1))


# ---------------------------------------------------------------------------- the whole run
async def synth(text, language, sr):
    return audio.tone(300 + 10 * len(text), sr)


def test_a_full_run_against_a_browser_agent(tmp_path):
    script = tmp_path / "q.txt"
    script.write_text("\n".join(q.text for q in QUESTIONS), encoding="utf-8")

    async def go():
        async with MockBrowserCallee(reply_ms=100, answer_ms=400) as mock:
            cfg = LoadTestConfig(url=mock.url, script=str(script), callers=4, workers=2, ramp_per_sec=4,
                                 think_time_s=0.05, answer_settle_s=0.1, answer_timeout_s=3, answer_max_s=6,
                                 greeting_timeout_s=3, out_dir=str(tmp_path / "out"), language="en")
            return await run_load_test(cfg, synth=synth), mock

    summary, mock = run(go())
    rep, d = summary.report, summary.run_dir
    assert rep["calls"]["by_outcome"] == {"completed": 4}
    assert rep["questions"]["asked"] == rep["questions"]["answered"] == 12
    assert mock.total == 5                                               # 4 callers + the probe
    assert rep["run"]["wire"]["codec"] == "pipecat" and rep["run"]["wire"]["sample_rate"] == SR
    assert rep["run"]["stats_status"] == "not available on the /agent route"
    assert rep["questions"]["server_llm_ms"]["n"] == 12
    assert rep["questions"]["server_llm_ms"]["p50"] == pytest.approx(800)
    rows = list(csv.DictReader(open(d / "answers.csv", encoding="utf-8-sig")))
    assert len(rows) == 12 and {r["answer_text"] for r in rows} == {"Answer 1", "Answer 2", "Answer 3"}
    assert all(float(r["server_stt_ms"]) == pytest.approx(400) for r in rows)
    md = (d / "report.md").read_text()
    assert "callee language model, first byte" in md and "handshake (callee loads agent)" not in md
    for i in range(4):
        with wave.open(str(d / "calls" / f"c{i:04d}" / "call.wav")) as w:
            assert w.getframerate() == SR and w.getnchannels() == 2


# ---------------------------------------------------------------------------- the command line
def test_probe_and_dry_run_from_the_command_line(tmp_path, capsys):
    script = tmp_path / "q.txt"
    script.write_text("one question\nanother question\n", encoding="utf-8")
    with threaded_mock(MockBrowserCallee) as mock:
        assert cli.main(["probe", "--url", mock.url]) == 0
        out = json.loads(capsys.readouterr().out)
        assert (out["route"], out["codec"], out["sample_rate"]) == ("agent", "pipecat", SR)
        assert out["first_audio_ms"] >= 0
        # no speech key and no cache needed when every question is already cached
        cache = tmp_path / "speech"
        from apps.loadtest.speech import SpeechCache
        from apps.loadtest.script import load_script
        run(SpeechCache(cache, "shubh", synth).ensure(load_script(str(script), "en"), SR))
        code = cli.main(["run", "--url", mock.url, "--script", str(script), "--language", "en", "--callers", "3",
                         "--cache-dir", str(cache), "--out", str(tmp_path / "out"), "--dry-run"])
        total = mock.total
    err = capsys.readouterr().err
    assert code == 0 and total == 2                                      # the two probes, no calls
    assert "dry run OK: 3 callers x 2 questions" in err


def test_the_text_the_model_received_wins_over_a_cut_short_final_transcript():
    c = LoadCaller(LoadTestConfig(url="wss://h/agent/o/a", script="q.txt"), make_bank(
        LoadTestConfig(url="wss://h/agent/o/a", script="q.txt", record="none")), QUESTIONS, call_id="c", caller_no=0,
        url="wss://h/agent/o/a")
    from apps.loadtest.caller import QuestionResult
    c.result.questions = [QuestionResult(0, 0, "q", "en", "answered", ask_ms=100.0, reply_start_ms=900.0)]
    c._log = [(500.0, "user_transcript", "what is the longest river in the wor", False),
              (600.0, "user_llm_text", "what is the longest river in the world", False),
              (1200.0, "transcript_assistant", "The Nile", False)]
    c._attach_texts()
    assert c.result.questions[0].understood_text == "what is the longest river in the world"
    assert c.result.questions[0].answer_text == "The Nile"
    c._log = c._log[:1] + c._log[2:]                       # no model text: fall back to the final transcript
    c.result.questions[0].understood_text = ""
    c._attach_texts()
    assert c.result.questions[0].understood_text == "what is the longest river in the wor"


def test_a_final_question_that_was_never_spoken_does_not_take_the_text_of_the_earlier_ones():
    cfg = LoadTestConfig(url="wss://h/agent/o/a", script="q.txt", record="none")
    c = LoadCaller(cfg, make_bank(cfg), QUESTIONS, call_id="c", caller_no=0, url="wss://h/agent/o/a")
    from apps.loadtest.caller import QuestionResult
    c.result.questions = [QuestionResult(0, 0, "q1", "en", "answered", ask_ms=100.0, reply_start_ms=900.0),
                          QuestionResult(1, 1, "q2", "en", "answered", ask_ms=2000.0, reply_start_ms=2800.0),
                          QuestionResult(2, 2, "q3", "en", "cut")]           # the call ended before it was spoken: ask_ms stays 0.0
    c._log = [(500.0, "user_llm_text", "first question", False), (2400.0, "user_llm_text", "second question", False)]
    c._attach_texts()
    assert [q.understood_text for q in c.result.questions] == ["first question", "second question", ""]


# ---------------------------------------------------------------------------- a callee that stalls
def test_a_callee_that_goes_silent_mid_answer_is_a_stalled_call_not_an_answer():
    async def go():
        async with MockBrowserCallee(reply_ms=50, answer_ms=300, stall_after=1) as mock:
            cfg = make_cfg(mock, record="none", answer_stall_s=1.0, answer_max_s=20, answer_timeout_s=5)
            return await call(mock, cfg, questions=QUESTIONS)

    import time
    t = time.monotonic()
    r = run(go())
    assert time.monotonic() - t < 12                      # it did not wait out answer_max_s
    assert r.outcome == UNRESPONSIVE and "sent nothing for 1 s" in r.reason
    assert [q.status for q in r.questions] == ["answered", "stalled"]
    assert r.questions_answered == 1 and r.questions_asked == 2
    assert r.failed

    # the report counts it as a failure and does not call the run healthy
    from apps.loadtest import report as rpt
    d = r.to_dict()
    rep = rpt.build_report({"slo_p95_ms": 8000, "slo_error_rate": 0.05}, {"callers_requested": 1}, [d], [])
    assert rep["questions"]["asked"] == 2 and rep["questions"]["answered"] == 1 and rep["questions"]["no_answer"] == 1
    assert rep["calls"]["by_outcome"] == {"unresponsive": 1} and rep["calls"]["failure_rate"] == 1.0
    assert "sent nothing for 1 s" in rep["calls"]["errors"][0]["error"]


def test_an_idle_prompt_after_a_lost_question_is_not_an_answer():
    async def go():
        async with MockBrowserCallee(reply_ms=50, answer_ms=300, deaf_after=1) as mock:
            return await call(mock, make_cfg(mock, record="none"), questions=QUESTIONS)

    r = run(go())
    assert [q.status for q in r.questions] == ["answered", "unheard", "unheard"]
    assert r.questions_answered == 1 and r.questions_asked == 3
    assert r.questions[1].answer_text == "Are you still there?" and r.questions[1].understood_text == ""

    # the report counts what the callee never heard as unanswered, keeps it out of the latency, and says so
    from apps.loadtest import report as rpt
    rep = rpt.build_report({"slo_p95_ms": 8000, "slo_error_rate": 0.05}, {"callers_requested": 1}, [r.to_dict()], [])
    q = rep["questions"]
    assert (q["asked"], q["answered"], q["no_answer"], q["unheard"]) == (3, 1, 2, 2)
    assert q["reply_latency_ms"]["n"] == 1
    assert "2 question(s) were not heard" in rpt.render_markdown(rep)


def test_the_report_explains_a_call_limit_rejection():
    from apps.loadtest import report as rpt
    from .test_report import call as fake_call
    calls = [fake_call(i, 100.0 + i, 100.2 + i, outcome="dropped", reason="1013: Call limit reached",
                       connected=100.0 + i) for i in range(3)]
    rep = rpt.build_report({"slo_p95_ms": 8000, "slo_error_rate": 0.05}, {"callers_requested": 3, "run_id": "r"},
                           calls, [])
    md = rpt.render_markdown(rep)
    assert "refused calls above its concurrency limit" in md and "concurrent_call_limit" in md
