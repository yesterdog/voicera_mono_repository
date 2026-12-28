"""Turn the raw results of a run into the numbers and files you read afterwards.

Pure functions over plain dicts (what the workers emitted), so a finished run can be
re-reported with ``python -m apps.loadtest report <run_dir>`` without touching the callee.
"""
from __future__ import annotations

import bisect
import csv
import json
import math
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from apps.simulator.metrics import percentile

# an outcome that counts against the callee (mirrors caller.FAILED_OUTCOMES; the master adds
# "worker_crashed", which is the load tool's own failure and is reported but not counted)
FAILED = frozenset({"dropped", "unresponsive", "connect_failed", "handshake_failed", "error"})
NOT_ATTEMPTED = frozenset({"skipped"})
UNANSWERED = frozenset({"no_answer", "stalled", "unheard"})   # no real answer: none, never finished, or it never heard the question
MIN_OPS_TO_JUDGE = 5
GENERATOR_LAG_WARN_MS = 100.0
GENERATOR_CPU_WARN_PCT = 90.0
LATE_TICK_WARN_RATIO = 0.02


def _r(x: Optional[float], digits: int = 1) -> Optional[float]:
    return None if x is None else round(x, digits)


def summarize(values: Iterable[Optional[float]]) -> Dict[str, Any]:
    v = [x for x in values if x is not None]
    if not v:
        return {"n": 0, "p50": None, "p90": None, "p95": None, "p99": None, "max": None, "mean": None}
    return {"n": len(v), "p50": _r(percentile(v, 50)), "p90": _r(percentile(v, 90)),
            "p95": _r(percentile(v, 95)), "p99": _r(percentile(v, 99)), "max": _r(max(v)),
            "mean": _r(sum(v) / len(v))}


class ActiveIndex:
    """How many calls were connected at a given moment (from each call's own interval)."""

    def __init__(self, calls: Sequence[Dict[str, Any]]):
        deltas: List[Tuple[float, int]] = []
        for c in calls:
            if c.get("connected_wall") is not None and c.get("end_wall") is not None:
                deltas.append((c["connected_wall"], 1))
                deltas.append((c["end_wall"], -1))
        deltas.sort()
        self._times = [t for t, _ in deltas]
        total, self._levels = 0, []
        for _, d in deltas:
            total += d
            self._levels.append(total)
        self.peak = max(self._levels, default=0)
        # The moment when the load falls below the peak for the last time. From then on the load goes down.
        last = max((i for i, lv in enumerate(self._levels) if lv == self.peak), default=None)
        self.peak_end = (self._times[last + 1] if last is not None and last + 1 < len(self._times)
                         else (self._times[-1] if self._times else 0.0))

    def at(self, t: float) -> int:
        i = bisect.bisect_right(self._times, t)
        return self._levels[i - 1] if i else 0

    def phase_at(self, t: float) -> str:
        """"up" while the load goes up or stays at the peak, "down" after the load has fallen below the peak."""
        return "up" if t < self.peak_end else "down"


def _questions(calls: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out = []
    for c in calls:
        for q in c.get("questions") or []:
            if q.get("status") == "cut":      # in flight when the caller hung up on time: neither answered nor failed
                continue
            out.append({**q, "call_id": c["call_id"], "caller_no": c.get("caller_no")})
    return out


def _bucket_width(peak: int) -> int:
    return max(1, math.ceil(peak / 10))


def _by_concurrency(calls, qs, index: ActiveIndex, slo_p95: float, slo_err: float) -> List[Dict[str, Any]]:
    if index.peak < 1:
        return []
    width = _bucket_width(index.peak)
    rows: Dict[Tuple[bool, int], Dict[str, Any]] = {}

    def row(t: float) -> Dict[str, Any]:
        # One row for each (phase, range of concurrent calls). The same number of calls can mean two things:
        # the load is going up, or the first calls have ended and the load is going down.
        level = index.at(t)
        b = max(0, (level - 1) // width) if level > 0 else 0
        phase = index.phase_at(t)
        return rows.setdefault((phase == "down", b), {"phase": phase, "lo": b * width + 1, "hi": (b + 1) * width,
                                                      "latencies": [], "questions": 0, "no_answer": 0,
                                                      "attempts": 0, "call_errors": 0})

    for q in qs:
        r = row(q.get("asked_wall") or 0.0)
        r["questions"] += 1
        if q.get("status") in UNANSWERED:
            r["no_answer"] += 1
        elif q.get("status") == "answered" and q.get("reply_latency_ms") is not None:
            r["latencies"].append(q["reply_latency_ms"])
    for c in calls:
        if c["outcome"] in NOT_ATTEMPTED:
            continue
        r = row(c.get("start_wall") or 0.0)
        r["attempts"] += 1
        if c["outcome"] in ("connect_failed", "handshake_failed"):
            r["call_errors"] += 1
        elif c["outcome"] in FAILED and c.get("end_wall"):
            row(c["end_wall"] - 0.001)["call_errors"] += 1
    out = []
    for b in sorted(rows):
        r = rows[b]
        ops = r["questions"] + r["attempts"]
        errors = r["no_answer"] + r["call_errors"]
        s = summarize(r["latencies"])
        rate = errors / ops if ops else None
        judged = ops >= MIN_OPS_TO_JUDGE
        passes = None
        if judged:
            passes = rate <= slo_err and (s["p95"] is None or s["p95"] <= slo_p95)
        out.append({"range": f"{r['lo']}-{r['hi']}", "phase": r["phase"], "lo": r["lo"], "hi": r["hi"],
                    "questions": r["questions"], "no_answer": r["no_answer"],
                    "connection_attempts": r["attempts"], "call_errors": r["call_errors"],
                    "reply_p50_ms": s["p50"], "reply_p95_ms": s["p95"], "error_rate": _r(rate, 4),
                    "passes_slo": passes})
    return out


def _by_position(qs) -> List[Dict[str, Any]]:
    if not qs:
        return []
    last = max(q["position"] for q in qs)
    size = max(1, math.ceil((last + 1) / 10))
    groups: Dict[int, List[Dict[str, Any]]] = {}
    for q in qs:
        groups.setdefault(q["position"] // size, []).append(q)
    out = []
    for g in sorted(groups):
        items = groups[g]
        s = summarize(q["reply_latency_ms"] for q in items if q["status"] == "answered")
        out.append({"questions": f"{g * size + 1}-{(g + 1) * size}", "asked": len(items),
                    "no_answer": sum(1 for q in items if q["status"] in UNANSWERED),
                    "reply_p50_ms": s["p50"], "reply_p95_ms": s["p95"]})
    return out


def _capacity(buckets, peak: int, slo_p95: float, slo_err: float) -> Dict[str, Any]:
    slo = {"reply_p95_ms": slo_p95, "error_rate": slo_err, "min_operations_per_range": MIN_OPS_TO_JUDGE}
    # Capacity is read where the load went up or stayed at the peak. Questions asked after the peak (the first
    # calls have ended and the load goes down) are judged apart. A failure there does not show that the callee
    # cannot carry that many calls: the same number of calls was carried without failure while the load went up.
    judged = [b for b in buckets if b.get("phase", "up") == "up" and b["passes_slo"] is not None]
    down = [b for b in buckets if b.get("phase") == "down"]
    down_failed = any(b["passes_slo"] is False for b in down)
    after_peak = ({"questions": sum(b["questions"] for b in down), "no_answer": sum(b["no_answer"] for b in down),
                   "call_errors": sum(b["call_errors"] for b in down)} if down_failed else None)
    also = ("" if not after_peak else
            f" After the peak, while the load went down, the SLO was breached too: {after_peak['no_answer']} of "
            f"{after_peak['questions']} questions were unanswered and {after_peak['call_errors']} calls failed.")
    if not judged:
        return {"slo": slo, "max_sustained_concurrency": None, "first_breach": None, "breach_after_peak": after_peak,
                "verdict": "Not enough data to judge capacity: too few questions and connections "
                           "were measured at any concurrency level." + also}
    last_pass = None
    for b in judged:
        if b["passes_slo"]:
            last_pass = b
            continue
        cap = last_pass["hi"] if last_pass else None
        where = "even at the lowest load" if cap is None else f"above {cap} concurrent calls"
        return {"slo": slo, "max_sustained_concurrency": cap, "first_breach": b["range"], "breach_after_peak": after_peak,
                "verdict": f"The SLO was first breached at {b['range']} concurrent calls "
                           f"(p95 {b['reply_p95_ms']} ms, error rate {b['error_rate']}), i.e. {where}." + also}
    if after_peak:
        return {"slo": slo, "max_sustained_concurrency": None, "first_breach": None, "breach_after_peak": after_peak,
                "verdict": f"The SLO held at every level while the load went up or stayed at the peak ({peak} concurrent "
                           f"calls), but it was breached after the peak, while the load went down: {after_peak['no_answer']} of "
                           f"{after_peak['questions']} questions were unanswered and {after_peak['call_errors']} calls failed. "
                           "The failure began when the load went down, not when it went up, so this run does not show a "
                           "limit of concurrent calls. This run does not show why. Check the callee's logs from the "
                           "time the first calls ended."}
    return {"slo": slo, "max_sustained_concurrency": None, "first_breach": None, "breach_after_peak": None,
            "verdict": f"The SLO held at every level reached (peak {peak} concurrent calls). "
                       "The callee's limit is above this; raise --callers to find it."}


def _generator(calls, timeline) -> Dict[str, Any]:
    lags = [r["gen_lag_ms"] for r in timeline if r.get("gen_lag_ms") not in (None, "")]
    cpus = [r["gen_cpu_pct"] for r in timeline if r.get("gen_cpu_pct") not in (None, "")]
    ticks = sum(c.get("ticks") or 0 for c in calls)
    late = sum(c.get("late_ticks") or 0 for c in calls)
    ratio = late / ticks if ticks else 0.0
    warnings = []
    if lags and max(lags) > GENERATOR_LAG_WARN_MS:
        warnings.append(f"The load generator's event loop lagged up to {max(lags):.0f} ms. Latencies "
                        "above include that delay; add workers (--workers) before trusting them.")
    if cpus and max(cpus) > GENERATOR_CPU_WARN_PCT:
        warnings.append(f"A load-generator worker used {max(cpus):.0f}% of a core. "
                        "Add workers or lower callers per worker.")
    if ratio > LATE_TICK_WARN_RATIO:
        warnings.append(f"{ratio:.1%} of the callers' 20 ms audio ticks were late; "
                        "audio timing (and recordings) on the caller side were affected.")
    return {"max_lag_ms": _r(max(lags) if lags else None), "max_cpu_pct": _r(max(cpus) if cpus else None),
            "late_tick_ratio": round(ratio, 5), "healthy": not warnings, "warnings": warnings}


def _callee(timeline, status: str) -> Dict[str, Any]:
    def col(name):
        return [r[name] for r in timeline if r.get(name) not in (None, "")]

    sessions, cpu, rss = col("callee_active_sessions"), col("callee_cpu_pct"), col("callee_rss_mb")
    lag = col("callee_loop_lag_p99_ms")
    return {"available": bool(sessions), "note": status,
            "max_active_sessions": max(sessions) if sessions else None,
            "max_cpu_pct": _r(max(cpu) if cpu else None), "max_rss_mb": _r(max(rss) if rss else None),
            "max_loop_lag_p99_ms": _r(max(lag) if lag else None),
            "max_open_fds": max(col("callee_open_fds"), default=None)}


def _error_kinds(calls) -> List[Dict[str, Any]]:
    kinds: Counter = Counter()
    for c in calls:
        if c["outcome"] in FAILED or c["outcome"] == "worker_crashed":
            reason = (c.get("reason") or "").strip()
            kinds[f"{c['outcome']}: {reason[:90]}" if reason else c["outcome"]] += 1
    return [{"error": k, "count": n} for k, n in kinds.most_common()]


def build_report(config: Dict[str, Any], run: Dict[str, Any], calls: List[Dict[str, Any]],
                 timeline: List[Dict[str, Any]]) -> Dict[str, Any]:
    slo_p95 = float(config.get("slo_p95_ms", 4000))
    slo_err = float(config.get("slo_error_rate", 0.05))
    attempted = [c for c in calls if c["outcome"] not in NOT_ATTEMPTED]
    counted = [c for c in attempted if c["outcome"] != "worker_crashed"]
    failed = [c for c in counted if c["outcome"] in FAILED]
    index = ActiveIndex(attempted)
    qs = _questions(attempted)
    answered = [q for q in qs if q["status"] == "answered"]
    no_answer = [q for q in qs if q["status"] in UNANSWERED]
    buckets = _by_concurrency(counted, qs, index, slo_p95, slo_err)
    recorded = [c for c in attempted if c.get("recording")]
    return {
        "run": run, "config": config,
        "calls": {
            "requested": run.get("callers_requested"), "attempted": len(attempted),
            "not_started": len(calls) - len(attempted),
            "by_outcome": dict(Counter(c["outcome"] for c in calls)),
            "failed": len(failed),
            "failure_rate": _r(len(failed) / len(counted), 4) if counted else None,
            "errors": _error_kinds(calls),
        },
        "peak_concurrency": index.peak,
        "timings": {"connect_ms": summarize(c.get("connect_ms") for c in attempted),
                    "handshake_ms": summarize(c.get("handshake_ms") for c in attempted),
                    "greeting_ms": summarize(c.get("greeting_ms") for c in attempted)},
        "questions": {
            "asked": len(qs), "answered": len(answered), "no_answer": len(no_answer),
            "unheard": sum(1 for q in qs if q["status"] == "unheard"),
            "answer_rate": _r(len(answered) / len(qs), 4) if qs else None,
            "reply_latency_ms": summarize(q["reply_latency_ms"] for q in answered),
            "first_audio_ms": summarize(q["first_audio_ms"] for q in answered),
            "answer_ms": summarize(q["answer_ms"] for q in answered),
            "max_gap_ms": summarize(q["max_gap_ms"] for q in answered),
            # the callee's own time to first byte per stage (the /agent route reports these)
            "server_stt_ms": summarize(q.get("server_stt_ms") for q in answered),
            "server_llm_ms": summarize(q.get("server_llm_ms") for q in answered),
            "server_tts_ms": summarize(q.get("server_tts_ms") for q in answered),
        },
        "by_concurrency": buckets,
        "by_question_position": _by_position(qs),
        "capacity": _capacity(buckets, index.peak, slo_p95, slo_err),
        "generator": _generator(attempted, timeline),
        "callee": _callee(timeline, run.get("stats_status", "")),
        "recordings": {"count": len(recorded),
                       "total_mb": round(sum(c.get("recording_bytes") or 0 for c in recorded) / 1e6, 1),
                       "truncated": sum(1 for c in recorded if c.get("recording_truncated"))},
    }


# ---------------------------------------------------------------------------------- markdown
def _table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join("-" if v is None else str(v) for v in r) + " |")
    return "\n".join(out)


def _s(label: str, s: Dict[str, Any]) -> List[Any]:
    return [label, s["n"], s["p50"], s["p90"], s["p95"], s["p99"], s["max"]]


def render_markdown(rep: Dict[str, Any]) -> str:
    run, calls, qs, cap = rep["run"], rep["calls"], rep["questions"], rep["capacity"]
    lines = [f"# Load test {run.get('run_id', '')}", ""]
    lines += [f"- Callee: `{run.get('target', '')}`",
              f"- Callers requested: {calls['requested']}, started: {calls['attempted']}, "
              f"peak concurrent: {rep['peak_concurrency']}, workers: {run.get('workers')}",
              f"- Duration: {run.get('duration_s')} s"
              + (", stopped early by the operator" if run.get("stopped") else ""),
              f"- Wire format: {run.get('wire', {}).get('codec')} at {run.get('wire', {}).get('sample_rate')} Hz", ""]
    if run.get("ramp_halted"):
        h = run["ramp_halted"]
        lines += [f"> **Ramp stopped** after {h['started']} callers ({h['active']} active): error rate "
                  f"{h['error_rate']:.1%} reached the limit.", ""]
    lines += ["## Capacity", "", cap["verdict"], "",
              f"SLO: reply latency p95 <= {cap['slo']['reply_p95_ms']} ms and error rate <= "
              f"{cap['slo']['error_rate']:.1%}. Error rate = (unanswered questions + failed connections "
              "and dropped calls) / (questions asked + connection attempts).", ""]
    if cap["max_sustained_concurrency"] is not None:
        lines += [f"**Highest concurrency within the SLO: {cap['max_sustained_concurrency']} calls.**", ""]
    lines += ["## Calls", "", _table(["Outcome", "Calls"], sorted(calls["by_outcome"].items())), ""]
    if calls["errors"]:
        lines += ["Errors:", "", _table(["Error", "Count"], [(e["error"], e["count"]) for e in calls["errors"]]), ""]
        if any("Call limit reached" in e["error"] for e in calls["errors"]):
            lines += ["> **The callee refused calls above its concurrency limit** (close code 1013, \"Call limit "
                      "reached\"). Voicera limits concurrent calls per organisation (default 10; the "
                      "organisation's `concurrent_call_limit`). Calls beyond it are refused at once, so this run "
                      "measured that limit, not what the callee could carry. Raise the limit to test higher.", ""]
    lines += ["Failure rate: " + ("-" if calls["failure_rate"] is None else f"{calls['failure_rate']:.1%}"), ""]
    if qs.get("unheard"):
        lines += [f"> **{qs['unheard']} question(s) were not heard.** The callee spoke after them (an idle prompt such as "
                  "\"are you still there?\", or a greeting that arrived late) but never reported that it understood "
                  "the question, so they count as unanswered. If the callee does not send RTVI user messages at all, "
                  "every reply is counted this way.", ""]
    t = rep["timings"]
    rows = [_s("connect", t["connect_ms"])]
    if t["handshake_ms"]["n"]:
        rows.append(_s("handshake (callee loads agent)", t["handshake_ms"]))
    rows += [_s("greeting (start sent -> first audio)", t["greeting_ms"]),
             _s("reply latency (question end -> agent speaks)", qs["reply_latency_ms"]),
             _s("first audio after question", qs["first_audio_ms"]),
             _s("answer length as heard", qs["answer_ms"]),
             _s("longest gap inside an answer", qs["max_gap_ms"])]
    for key, label in (("server_stt_ms", "callee speech-to-text, first byte"),
                       ("server_llm_ms", "callee language model, first byte"),
                       ("server_tts_ms", "callee text-to-speech, first byte")):
        if qs.get(key, {}).get("n"):
            rows.append(_s(label, qs[key]))
    lines += ["## Timings (ms)", "",
              _table(["Metric", "n", "p50", "p90", "p95", "p99", "max"], rows), ""]
    lines += [f"Questions: {qs['asked']} asked, {qs['answered']} answered, {qs['no_answer']} unanswered.", ""]
    if rep["by_concurrency"]:
        lines += ["## Reply latency by concurrent calls", "",
                  _table(["Concurrent calls", "Load", "Questions", "Unanswered", "Call errors", "Reply p50", "Reply p95",
                          "Error rate", "SLO"], [
                      (b["range"], "going up or at peak" if b["phase"] == "up" else "going down",
                       b["questions"], b["no_answer"], b["call_errors"], b["reply_p50_ms"],
                       b["reply_p95_ms"], b["error_rate"],
                       {True: "ok", False: "BREACH", None: "too few samples"}[b["passes_slo"]])
                      for b in rep["by_concurrency"]]), ""]
    if rep["by_question_position"]:
        lines += ["## Reply latency by question number", "",
                  "Separates the callee's growing conversation context from the effect of load.", "",
                  _table(["Questions", "Asked", "Unanswered", "Reply p50", "Reply p95"],
                         [(b["questions"], b["asked"], b["no_answer"], b["reply_p50_ms"], b["reply_p95_ms"])
                          for b in rep["by_question_position"]]), ""]
    g = rep["generator"]
    lines += ["## Load generator health", ""]
    lines += [f"- Max event-loop lag: {g['max_lag_ms']} ms, max worker CPU: {g['max_cpu_pct']}%, "
              f"late audio ticks: {g['late_tick_ratio']:.2%}"]
    lines += [f"- WARNING: {w}" for w in g["warnings"]] or ["- Healthy: the callers kept real-time pace."]
    lines += ["", "## Callee", ""]
    c = rep["callee"]
    if c["available"]:
        lines += [f"- Peak open sessions: {c['max_active_sessions']}, max CPU: {c['max_cpu_pct']}% of a core, "
                  f"max memory: {c['max_rss_mb']} MB, event-loop lag p99 (max): {c['max_loop_lag_p99_ms']} ms, "
                  f"open file descriptors: {c['max_open_fds']}"]
    else:
        lines += [f"- No callee statistics ({c['note'] or 'not collected'}). Use `docker stats` on the runtime."]
    r = rep["recordings"]
    lines += ["", f"Recordings: {r['count']} files, {r['total_mb']} MB" + (f", {r['truncated']} cut at the size cap" if r["truncated"] else ""), ""]
    return "\n".join(lines)


# ---------------------------------------------------------------------------------- files
ANSWER_COLUMNS = ["call_id", "caller_no", "position", "script_index", "language", "question", "status",
                  "reply_latency_ms", "first_audio_ms", "answer_ms", "answer_audio_ms", "max_gap_ms",
                  "interrupted", "server_stt_ms", "server_llm_ms", "server_tts_ms", "asked_at_utc",
                  "answer_text", "understood_text"]


def answer_rows(calls: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    rows = []
    for c in calls:
        for q in c.get("questions") or []:
            asked = (datetime.fromtimestamp(q["asked_wall"], timezone.utc).isoformat(timespec="milliseconds")
                     if q.get("asked_wall") else "")
            rows.append({"call_id": c["call_id"], "caller_no": c.get("caller_no"), "position": q["position"],
                         "script_index": q["index"], "language": q["language"], "question": q["question"],
                         "status": q["status"], "reply_latency_ms": _r(q.get("reply_latency_ms")),
                         "first_audio_ms": _r(q.get("first_audio_ms")), "answer_ms": _r(q.get("answer_ms")),
                         "answer_audio_ms": _r(q.get("answer_audio_ms")), "max_gap_ms": _r(q.get("max_gap_ms")),
                         "interrupted": q.get("interrupted", False),
                         "server_stt_ms": _r(q.get("server_stt_ms")), "server_llm_ms": _r(q.get("server_llm_ms")),
                         "server_tts_ms": _r(q.get("server_tts_ms")), "asked_at_utc": asked,
                         "answer_text": q.get("answer_text", ""), "understood_text": q.get("understood_text", "")})
    return rows


def write_answers_csv(path: Path, calls: Iterable[Dict[str, Any]]) -> int:
    rows = answer_rows(calls)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:   # BOM: Hindi opens correctly in spreadsheets
        w = csv.DictWriter(fh, fieldnames=ANSWER_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    return len(rows)


def write_timeline_csv(path: Path, timeline: List[Dict[str, Any]]) -> None:
    columns: List[str] = []
    for row in timeline:
        for k in row:
            if k not in columns:
                columns.append(k)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=columns)
        w.writeheader()
        w.writerows(timeline)


def read_timeline_csv(path: Path) -> List[Dict[str, Any]]:
    if not Path(path).exists():
        return []
    rows = []
    with open(path, encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            parsed: Dict[str, Any] = {}
            for k, v in row.items():
                if v in ("", None):
                    parsed[k] = None
                else:
                    try:
                        parsed[k] = float(v) if "." in v or "e" in v.lower() else int(v)
                    except ValueError:
                        parsed[k] = v
            rows.append(parsed)
    return rows


def write_report_files(run_dir: Path, report: Dict[str, Any]) -> None:
    (run_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (run_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")


def load_run(run_dir: Path) -> Tuple[Dict[str, Any], Dict[str, Any], List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Read a finished run back: (config, run info, calls, timeline)."""
    run_dir = Path(run_dir)
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    calls = [json.loads(line) for line in (run_dir / "calls.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    return config, run, calls, read_timeline_csv(run_dir / "timeline.csv")
