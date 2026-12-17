import csv
import json

from apps.loadtest import report as rpt


def call(no, start, end, outcome="completed", questions=(), reason="", connected="auto", **kw):
    return {"call_id": f"c{no:04d}", "caller_no": no, "outcome": outcome, "reason": reason,
            "start_wall": start, "connected_wall": start if connected == "auto" else connected,
            "end_wall": end, "connect_ms": 5.0, "handshake_ms": 20.0, "greeting_ms": 300.0,
            "ticks": 1000, "late_ticks": 0, "questions": list(questions), **kw}


def q(position, asked, latency, status="answered", text="answer"):
    return {"position": position, "index": position, "question": f"question {position}", "language": "hi",
            "status": status, "asked_wall": asked, "reply_latency_ms": latency if status == "answered" else None,
            "first_audio_ms": latency, "answer_ms": 1000.0, "answer_audio_ms": 1000.0, "max_gap_ms": 0.0,
            "interrupted": False, "answer_text": text, "understood_text": "heard"}


def waves(levels, slo_breach_above=None, latency_per_call=100.0, unanswered_at=None):
    """Level L: L calls open together in their own time window, each asks 6 questions."""
    calls, n = [], 0
    for level in levels:
        t0 = 100.0 * level
        for _ in range(level):
            qs = []
            for k in range(6):
                bad = unanswered_at is not None and level >= unanswered_at
                qs.append(q(k, t0 + 5 + 5 * k, latency_per_call * level,
                            status="no_answer" if bad and k % 2 else "answered"))
            calls.append(call(n, t0, t0 + 50, questions=qs))
            n += 1
    return calls


CFG = {"slo_p95_ms": 450, "slo_error_rate": 0.05}
RUN = {"callers_requested": 99, "run_id": "r", "wire": {"codec": "mulaw", "sample_rate": 8000}}


def build(calls, timeline=(), cfg=CFG):
    return rpt.build_report(cfg, dict(RUN), calls, list(timeline))


def test_summarize_percentiles_and_empty():
    s = rpt.summarize([10, 20, 30, 40, None])
    assert (s["n"], s["p50"], s["max"], s["mean"]) == (4, 20, 40, 25)
    assert rpt.summarize([])["p50"] is None


def test_active_index_counts_overlapping_calls():
    idx = rpt.ActiveIndex([call(0, 0, 10), call(1, 5, 15), call(2, 20, 30, connected=None)])
    assert [idx.at(t) for t in (-1, 0, 4, 5, 9.9, 10, 12, 16, 25)] == [0, 1, 1, 2, 2, 1, 1, 0, 0]
    assert idx.peak == 2


def test_the_knee_is_found_where_the_latency_slo_breaks():
    rep = build(waves(range(1, 9)))
    cap = rep["capacity"]
    assert cap["max_sustained_concurrency"] == 4        # 400 ms <= 450 ms, 500 ms is not
    assert cap["first_breach"] == "5-5"
    assert "5-5" in cap["verdict"] and "above 4" in cap["verdict"]
    by = {b["range"]: b for b in rep["by_concurrency"]}
    assert by["3-3"]["passes_slo"] is True and by["6-6"]["passes_slo"] is False
    assert by["3-3"]["reply_p95_ms"] == 300


def test_unanswered_questions_breach_the_slo_even_when_latency_is_fine():
    rep = build(waves(range(1, 7), unanswered_at=4), cfg={"slo_p95_ms": 10_000, "slo_error_rate": 0.05})
    assert rep["capacity"]["max_sustained_concurrency"] == 3
    assert rep["by_concurrency"][3]["no_answer"] > 0


def test_no_breach_says_the_limit_is_higher_than_what_was_tried():
    rep = build(waves(range(1, 4)), cfg={"slo_p95_ms": 100_000, "slo_error_rate": 0.5})
    assert rep["capacity"]["first_breach"] is None
    assert "raise --callers" in rep["capacity"]["verdict"]


def test_too_little_data_is_not_a_verdict():
    rep = build([call(0, 0, 5, questions=[q(0, 1, 100.0)])])
    assert rep["capacity"]["max_sustained_concurrency"] is None
    assert "Not enough data" in rep["capacity"]["verdict"]


def test_failures_hang_ups_skips_and_crashes_are_told_apart():
    calls = [
        call(0, 0, 100), call(1, 0, 40, outcome="hung_up", reason="goodbye"),
        call(2, 0, 30, outcome="dropped", reason="1011: Pipeline error"),
        call(3, 0, 30, outcome="dropped", reason="1011: Pipeline error"),
        call(4, 1, 1, outcome="connect_failed", connected=None, reason="InvalidStatus: HTTP 403"),
        call(5, 2, 20, outcome="unresponsive", reason="3 questions in a row got no answer"),
        call(6, 0, 10, outcome="worker_crashed", reason="worker 1 exited with code -9"),
        {"call_id": "c0007", "caller_no": 7, "outcome": "skipped", "questions": []},
        call(8, 0, 90, outcome="stopped"),
    ]
    c = build(calls)["calls"]
    assert c["attempted"] == 8 and c["not_started"] == 1
    assert c["failed"] == 4                       # 2 dropped + connect_failed + unresponsive
    assert c["failure_rate"] == round(4 / 7, 4)   # the crashed call is the tool's, not the callee's
    assert c["by_outcome"]["hung_up"] == 1 and c["by_outcome"]["worker_crashed"] == 1
    top = c["errors"][0]
    assert top == {"error": "dropped: 1011: Pipeline error", "count": 2}
    assert any(e["error"].startswith("worker_crashed") for e in c["errors"])


def test_latency_by_question_number_separates_context_growth_from_load():
    qs = [q(i, 10 + i, 100 + 10 * i) for i in range(40)]
    rep = build([call(0, 0, 100, questions=qs)])
    pos = rep["by_question_position"]
    assert pos[0]["questions"] == "1-4" and pos[-1]["questions"] == "37-40" and len(pos) == 10
    assert pos[0]["reply_p50_ms"] < pos[-1]["reply_p50_ms"]


def test_generator_health_warns_when_the_load_tool_was_the_bottleneck():
    healthy = build([call(0, 0, 10)], [{"gen_lag_ms": 5, "gen_cpu_pct": 30}])["generator"]
    assert healthy["healthy"] and healthy["warnings"] == []
    rep = build([call(0, 0, 10, ticks=1000, late_ticks=100)],
                [{"gen_lag_ms": 450, "gen_cpu_pct": 97}, {"gen_lag_ms": 10, "gen_cpu_pct": 50}])
    g = rep["generator"]
    assert not g["healthy"] and len(g["warnings"]) == 3
    assert g["max_lag_ms"] == 450 and g["late_tick_ratio"] == 0.1


def test_callee_figures_come_from_the_timeline_when_available():
    rows = [{"callee_active_sessions": 10, "callee_cpu_pct": 55.0, "callee_rss_mb": 800.0,
             "callee_loop_lag_p99_ms": 12.0, "callee_open_fds": 90},
            {"callee_active_sessions": 30, "callee_cpu_pct": 99.0, "callee_rss_mb": 1500.0,
             "callee_loop_lag_p99_ms": 250.0, "callee_open_fds": 200}]
    c = build([call(0, 0, 10)], rows)["callee"]
    assert c["available"] and (c["max_active_sessions"], c["max_cpu_pct"], c["max_rss_mb"]) == (30, 99.0, 1500.0)
    assert c["max_loop_lag_p99_ms"] == 250.0
    none = rpt.build_report(CFG, {**RUN, "stats_status": "not found"}, [call(0, 0, 10)], [])["callee"]
    assert not none["available"] and none["note"] == "not found"


def test_the_markdown_report_states_the_verdict_and_warnings():
    run = {**RUN, "target": "ws://x/simulator/agent/o/a", "workers": 2, "duration_s": 12.0,
           "ramp_halted": {"started": 20, "active": 8, "error_rate": 0.4}}
    md = rpt.render_markdown(rpt.build_report(CFG, run, waves(range(1, 8)), [{"gen_lag_ms": 500, "gen_cpu_pct": 10}]))
    assert "Highest concurrency within the SLO: 4 calls" in md
    assert "Ramp stopped" in md and "WARNING" in md and "BREACH" in md
    assert "## Reply latency by question number" in md


def test_answers_csv_keeps_hindi_and_every_answer(tmp_path):
    qs = [q(0, 1700000000.5, 800.0, text="गेहूं का भाव 2200 रुपये है"), q(1, 1700000010.0, None, status="no_answer")]
    calls = [call(0, 0, 10, questions=qs)]
    path = tmp_path / "answers.csv"
    assert rpt.write_answers_csv(path, calls) == 2
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")                  # BOM so spreadsheets open Hindi correctly
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    assert rows[0]["answer_text"] == "गेहूं का भाव 2200 रुपये है" and rows[0]["reply_latency_ms"] == "800.0"
    assert rows[0]["asked_at_utc"].startswith("2023-11-14T22:13:20.5")
    assert rows[1]["status"] == "no_answer" and rows[1]["reply_latency_ms"] == ""


def test_a_finished_run_can_be_reported_again_from_its_files(tmp_path):
    calls = waves(range(1, 6))
    timeline = [{"t": 1.0, "elapsed_s": 1.0, "active": 3, "gen_lag_ms": 4.0, "callee_cpu_pct": None}]
    (tmp_path / "config.json").write_text(json.dumps(CFG))
    (tmp_path / "run.json").write_text(json.dumps(RUN))
    (tmp_path / "calls.jsonl").write_text("\n".join(json.dumps(c) for c in calls) + "\n")
    rpt.write_timeline_csv(tmp_path / "timeline.csv", timeline)
    config, run, loaded, tl = rpt.load_run(tmp_path)
    assert tl[0]["gen_lag_ms"] == 4.0 and tl[0]["callee_cpu_pct"] is None and tl[0]["active"] == 3
    again = rpt.build_report(config, run, loaded, tl)
    assert again["capacity"] == build(calls, timeline)["capacity"]
    rpt.write_report_files(tmp_path, again)
    assert (tmp_path / "report.md").read_text().startswith("# Load test")
