"""The core promise: an interruption is *verified* only with independent evidence."""
import pytest

from apps.simulator import audio
from apps.simulator.events import EventLog
from apps.simulator.playout import Playout
from apps.simulator.verifier import verify_backchannel, verify_barge_in

SR = 16000
F = lambda ms: audio.tone(ms, SR, amp=8000)


def bot_talking(total_ms=3000, clear_at=None):
    p = Playout(SR)
    for i in range(total_ms // 20):
        p.on_audio(i * 20, F(20))  # real-time stream
    if clear_at is not None:
        p.on_clear(clear_at)
    return p


def log_with(*items):
    log = EventLog()
    for t, name in items:
        log.add(t, "bot", name)
    return log


def check(res, name):
    return next(c for c in res.checks if c.name == name)


def test_verified_when_all_evidence_present():
    # the session flushes its playout at the instant it logs clearAudio, so they agree
    p = bot_talking(clear_at=1050)
    log = log_with((1050, "clear_received"), (1060, "interruption"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True)
    assert r.verified and r.status == "pass" and r.failure_reason is None
    assert r.stop_latency_ms == 50
    assert [c.name for c in r.checks] == [
        "speaking_at_fire", "audio_stopped", "bot_signal", "content_addressed"]
    assert all(c.passed for c in r.checks)


def test_invalid_when_bot_not_speaking_at_fire():
    p = bot_talking(total_ms=500)
    r = verify_barge_in(2000, p, EventLog(), next_reply_ok=True)
    assert not r.verified and r.status == "invalid" and r.failure_reason == "not_speaking"
    assert r.stop_latency_ms is None


def test_fail_when_bot_keeps_talking():
    p = bot_talking(total_ms=5000)
    r = verify_barge_in(1000, p, EventLog(), next_reply_ok=True, stop_window_ms=1500)
    assert r.status == "fail" and r.failure_reason == "did_not_stop"
    assert not check(r, "audio_stopped").passed


def test_fail_when_audio_stops_without_bot_signal():
    # bot happened to finish its sentence: audio ends but no clear/interruption
    p = bot_talking(total_ms=1100)
    r = verify_barge_in(1000, p, EventLog(), next_reply_ok=True)
    assert r.status == "fail" and r.failure_reason == "no_bot_signal"
    assert check(r, "audio_stopped").passed and not check(r, "bot_signal").passed


def test_signal_before_fire_does_not_count():
    p = bot_talking(clear_at=1100)
    log = log_with((900, "interruption"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True)
    assert r.failure_reason == "no_bot_signal"


def test_signal_outside_window_does_not_count():
    p = bot_talking(clear_at=1100)
    log = log_with((9000, "interruption"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True, stop_window_ms=2000)
    assert r.failure_reason == "no_bot_signal"


def test_fail_too_slow():
    p = bot_talking(clear_at=1900)
    log = log_with((1900, "clear_received"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True, max_stop_ms=500)
    assert r.status == "fail" and r.failure_reason == "too_slow" and r.stop_latency_ms == 900


def test_boundary_latency_passes():
    p = bot_talking(clear_at=1500)
    log = log_with((1500, "clear_received"))
    assert verify_barge_in(1000, p, log, next_reply_ok=True, max_stop_ms=500).verified


def test_fail_when_reply_ignores_content():
    p = bot_talking(clear_at=1100)
    log = log_with((1100, "clear_received"))
    r = verify_barge_in(1000, p, log, next_reply_ok=False)
    assert r.status == "fail" and r.failure_reason == "ignored_content"


def test_unchecked_content_is_not_verified_by_default():
    p = bot_talking(clear_at=1100)
    log = log_with((1100, "clear_received"))
    r = verify_barge_in(1000, p, log, next_reply_ok=None)
    assert not r.verified and r.failure_reason == "content_unchecked"
    r2 = verify_barge_in(1000, p, log, next_reply_ok=None, require_content=False)
    assert r2.verified


def test_expected_block_downgrades_to_warn():
    # greeting guard: bot is *supposed* to ignore the interruption
    p = bot_talking(total_ms=5000)
    r = verify_barge_in(1000, p, EventLog(), next_reply_ok=None,
                        stop_window_ms=1500, expect_blocked=True)
    assert r.status == "warn" and r.failure_reason == "did_not_stop" and not r.verified


def test_expect_blocked_but_it_stopped_is_still_pass():
    p = bot_talking(clear_at=1100)
    log = log_with((1100, "clear_received"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True, expect_blocked=True)
    assert r.status == "pass"


def test_to_dict_is_json_serialisable():
    import json
    p = bot_talking(clear_at=1100)
    r = verify_barge_in(1000, p, log_with((1100, "clear_received")), next_reply_ok=True)
    d = json.loads(json.dumps(r.to_dict()))
    assert d["status"] == "pass" and d["checks"][0]["name"] == "speaking_at_fire"


# ---- negative control: backchannel must NOT interrupt ----
def test_backchannel_pass_when_bot_continues():
    p = bot_talking(total_ms=3000)
    r = verify_backchannel(1000, p, EventLog())
    assert r.status == "pass"


def test_backchannel_fail_when_bot_wrongly_interrupted():
    p = bot_talking(clear_at=1100)
    r = verify_backchannel(1000, p, log_with((1100, "clear_received")))
    assert r.status == "fail" and r.failure_reason == "wrongly_interrupted"


def test_backchannel_fail_on_interruption_event_even_if_audio_continues():
    p = bot_talking(total_ms=3000)
    r = verify_backchannel(1000, p, log_with((1050, "interruption")))
    assert r.failure_reason == "wrongly_interrupted"


def test_backchannel_invalid_when_bot_silent():
    p = bot_talking(total_ms=500)
    r = verify_backchannel(2000, p, EventLog())
    assert r.status == "invalid" and r.failure_reason == "not_speaking"


def test_still_audible_at_end_of_observation_means_not_stopped():
    # verifying too early must not read "no stop seen yet" as "stopped quickly"
    p = bot_talking(total_ms=1600)  # only 1.6 s observed, bot still talking
    r = verify_barge_in(1000, p, EventLog(), next_reply_ok=True,
                        stop_window_ms=2000, observed_until_ms=1600)
    assert r.failure_reason == "did_not_stop"


def test_fast_follow_up_reply_is_not_merged_into_interrupted_speech():
    # bot cut at 1100, then starts its reply only 150 ms later: stop time must be 1100
    p = bot_talking(clear_at=1100)
    p.on_audio(1250, F(300))
    log = log_with((1100, "clear_received"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True, observed_until_ms=2000)
    assert r.status == "pass" and r.stop_latency_ms == 100


def test_fire_within_arrival_jitter_of_the_end_still_counts_as_speaking():
    # bot's last audible block ended at 1100; the testbot fires 30 ms later (jitter)
    p = bot_talking(total_ms=1100)
    r = verify_barge_in(1130, p, EventLog(), next_reply_ok=True)
    assert r.failure_reason == "no_bot_signal"   # judged on evidence, not called invalid
    assert r.checks[0].passed is True


def test_fire_well_after_the_bot_finished_is_still_invalid():
    p = bot_talking(total_ms=1100)
    assert verify_barge_in(1300, p, EventLog(), next_reply_ok=True).status == "invalid"


def test_stop_latency_is_never_negative():
    p = bot_talking(clear_at=1100)
    log = log_with((1100, "clear_received"))
    r = verify_barge_in(1120, p, log, next_reply_ok=True)   # bot already cut 20 ms earlier
    assert r.stop_latency_ms == 0


# ---- real speech: pauses inside an utterance, replies shortly after a cut ----
def speech(*segments):
    """Playout from (start_ms, end_ms) speech segments, 20 ms frames."""
    p = Playout(SR)
    for a, b in segments:
        for t in range(a, b, 20):
            p.on_audio(t, F(20))
    return p


def test_fire_during_a_phrase_pause_still_counts_as_speaking():
    p = speech((0, 1000), (1300, 1400))     # 300 ms pause, speech resumes, then cut at 1400
    p.on_clear(1400)
    log = log_with((1400, "clear_received"))
    r = verify_barge_in(1150, p, log, next_reply_ok=True, observed_until_ms=3000)
    assert r.status == "pass", r.to_dict()
    assert r.stop_latency_ms == 250


def test_bot_that_resumes_after_a_pause_is_not_read_as_stopped():
    p = speech((0, 1000), (1300, 2500))     # kept talking after the pause; never reacted
    r = verify_barge_in(900, p, EventLog(), next_reply_ok=True,
                        stop_window_ms=3000, observed_until_ms=2500)
    assert r.failure_reason == "did_not_stop"


def test_reply_half_a_second_after_the_cut_is_not_merged_into_the_cut_speech():
    p = speech((0, 1100), (1600, 2000))     # cut at 1100, reply starts 500 ms later
    log = log_with((1100, "clear_received"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True, observed_until_ms=2500)
    assert r.status == "pass", r.to_dict()
    assert r.stop_latency_ms == 100


def test_interruption_event_but_audio_keeps_playing_is_a_failure():
    p = speech((0, 3000))                   # bot says it interrupted, yet audio never stops
    log = log_with((1050, "interruption"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True, observed_until_ms=3000)
    assert r.status == "fail" and r.failure_reason == "did_not_stop"


def test_earliest_signal_wins():
    p = speech((0, 1200))
    p.on_clear(1200)
    log = log_with((1200, "clear_received"), (1100, "interruption"))
    r = verify_barge_in(1000, p, log, next_reply_ok=True, observed_until_ms=2500)
    assert r.checks[2].detail.startswith("interruption")


def test_backchannel_tolerates_phrase_pauses():
    p = speech((0, 1000), (1300, 3000))
    assert verify_backchannel(1150, p, EventLog()).status == "pass"


# ---- observed on the real pipeline: the `interruption` event precedes the wire's clearAudio ----
def test_interruption_event_slightly_before_clearaudio_is_one_interruption():
    p = speech((0, 1500))
    p.on_clear(1132)                                   # what the caller's line actually does
    log = log_with((1000, "interruption"), (1132, "clear_received"))
    r = verify_barge_in(800, p, log, next_reply_ok=True, observed_until_ms=3000)
    assert r.status == "pass", r.to_dict()
    assert r.stop_latency_ms == 332                     # caller hears silence at the clearAudio
    assert r.signal_latency_ms == 200                   # the bot reacted at the interruption event


def test_clear_arriving_long_after_the_interruption_event_is_not_trusted():
    p = speech((0, 3000))
    p.on_clear(1700)
    log = log_with((1000, "interruption"), (1700, "clear_received"))   # 700 ms lag
    r = verify_barge_in(800, p, log, next_reply_ok=True, observed_until_ms=3000)
    assert r.failure_reason == "did_not_stop"           # audio played on well after the event


def test_signal_latency_is_reported_for_a_plain_clear():
    p = speech((0, 1100))
    p.on_clear(1100)
    r = verify_barge_in(1000, p, log_with((1100, "clear_received")), next_reply_ok=True,
                        observed_until_ms=2500)
    assert r.signal_latency_ms == 100 and r.stop_latency_ms == 100
    assert r.to_dict()["signal_latency_ms"] == 100


def test_no_signal_means_no_signal_latency():
    r = verify_barge_in(1000, speech((0, 5000)), EventLog(), next_reply_ok=True,
                        stop_window_ms=1500, observed_until_ms=5000)
    assert r.signal_latency_ms is None


# ---- the evidence text is shown to people: it must say "agent" and "caller", not internals ----
import re


def _all_details(*results):
    return " ".join(c.detail for r in results for c in r.checks)


def test_evidence_text_never_leaks_internal_names():
    passed = verify_barge_in(1000, bot_talking(clear_at=1050), log_with((1050, "clear_received")),
                             next_reply_ok=True)
    invalid = verify_barge_in(2000, bot_talking(total_ms=500), EventLog(), next_reply_ok=True)
    kept = verify_barge_in(1000, bot_talking(total_ms=5000), EventLog(), next_reply_ok=True,
                           stop_window_ms=1500)
    silent_end = verify_barge_in(1000, bot_talking(total_ms=1100), EventLog(), next_reply_ok=True)
    slow = verify_barge_in(1000, bot_talking(clear_at=1900), log_with((1900, "clear_received")),
                           next_reply_ok=True, max_stop_ms=500)
    ignored = verify_barge_in(1000, bot_talking(clear_at=1100), log_with((1100, "clear_received")),
                              next_reply_ok=False)
    unjudged = verify_barge_in(1000, bot_talking(clear_at=1100), log_with((1100, "clear_received")),
                               next_reply_ok=None, require_content=False)
    playing_on = verify_barge_in(1000, speech((0, 3000)), log_with((1050, "interruption")),
                                 next_reply_ok=True, observed_until_ms=3000)
    bc_ok = verify_backchannel(1000, bot_talking(total_ms=3000), EventLog())
    bc_bad = verify_backchannel(1000, bot_talking(clear_at=1100), log_with((1100, "clear_received")))
    bc_silent = verify_backchannel(2000, bot_talking(total_ms=500), EventLog())
    text = _all_details(passed, invalid, kept, silent_end, slow, ignored, unjudged, playing_on,
                        bc_ok, bc_bad, bc_silent)
    assert text.strip()
    assert not re.search(r"\b(testbot|bot|clear_received|barge_in)\b", text, re.I), text
    assert "agent" in text.lower() and "caller" in text.lower()


def test_signal_names_are_human_readable():
    p = speech((0, 1200)); p.on_clear(1200)
    r = verify_barge_in(1000, p, log_with((1100, "interruption"), (1200, "clear_received")),
                        next_reply_ok=True, observed_until_ms=2500)
    assert r.checks[2].detail == "interruption event at 1100 ms"
    p2 = speech((0, 1100)); p2.on_clear(1100)
    r2 = verify_barge_in(1000, p2, log_with((1100, "clear_received")), next_reply_ok=True, observed_until_ms=2500)
    assert r2.checks[2].detail == "clearAudio at 1100 ms"
