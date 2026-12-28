#!/usr/bin/env python3
"""Turn one load-test run folder into a single, self-contained HTML page (inline SVG, no scripts).

    python apps/loadtest/examples/proof_html.py loadtest-runs/run-XXXX [--baseline loadtest-runs/run-YYYY] [--out page.html]

The page answers one question: at how many simultaneous calls did the agent start to fail?
The text of the page is written in simple, short sentences (ASD-STE100 style).
Everything on the page is computed from the files of the run (calls/*/transcript.json and config.json),
so each number can be checked against them.

Method:
* "Simultaneous calls" at a moment = calls that the agent accepted and that are connected at that moment.
* A question is "answered" when the agent said that it heard the question and replied with something that is not an apology,
  and what it heard shares a key word with the question. The caller does not judge if the answer is correct.
* A call that the agent refuses with the close code 1013 ("Call limit reached") is not counted as connected.
  If the agent refuses calls, the page reports the limit as the first result.
"""
from __future__ import annotations

import argparse
import array
import bisect
import html
import json
import math
import re
import statistics
import sys
import time
import wave
from collections import Counter
from pathlib import Path

NON_ANSWER = re.compile(r"english only|did not hear|didn.t hear|say it again|please repeat|sorry", re.I)
CATS = ("answered", "apology", "late", "not_heard", "no_reply")
LABEL = {"answered": "Answered", "apology": "Apology (the agent did not understand)",
         "late": "Late reply to an earlier question",
         "not_heard": "Not heard (idle prompt or late greeting)", "no_reply": "No reply in time"}
COLOR = {"answered": "#1a7f37", "apology": "#bf8700", "late": "#8250df", "not_heard": "#cf5c00", "no_reply": "#b42318"}
MIN_SIDE = 12          # questions needed on each side of a failure point
MIN_GAP = 0.2          # smallest drop in the answered share (20 points) that counts as a failure point
STOP = set("what is the in world which of a an by on who was how are does do did to and for as at from it its you your i me my can tell about".split())


def esc(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=True)


def content_words(text: str) -> set:
    return {w for w in re.findall(r"[a-z]+", (text or "").lower()) if w not in STOP and len(w) > 1}


# ------------------------------------------------------------------ data
def load_run(path: str) -> dict:
    p = Path(path).expanduser()
    calls = [json.loads(f.read_text()) for f in sorted(p.glob("calls/c*/transcript.json"))]
    if not calls:
        sys.exit(f"no calls/*/transcript.json under {p}")
    cfg = json.loads((p / "config.json").read_text()) if (p / "config.json").exists() else {}
    return {"path": p, "calls": calls, "config": cfg}


def is_refused(c) -> bool:
    return c.get("close_code") == 1013 or "call limit" in (c.get("reason") or "").lower()


class Load:
    """How many calls were connected at any moment."""

    def __init__(self, calls, t0=None):
        self.t0 = t0 if t0 is not None else min(c["start_wall"] for c in calls)
        iv = [(c["connected_wall"] - self.t0, c["end_wall"] - self.t0) for c in calls if c.get("connected_wall")]
        self.starts = sorted(s for s, _ in iv)
        self.ends = sorted(e for _, e in iv)
        self.t_end = max(self.ends) if self.ends else 0.0

    def at(self, t: float) -> int:
        return bisect.bisect_right(self.starts, t) - bisect.bisect_left(self.ends, t)


def classify(calls, load: Load):
    out = []
    for c in calls:
        if not c.get("connected_wall"):
            continue
        for q in c["questions"]:
            st = q["status"]
            if st in ("cut", "stopped", "call_ended") or not q.get("asked_wall"):
                continue
            t = q["asked_wall"] - load.t0
            if st == "answered":
                cat = "apology" if NON_ANSWER.search(q.get("answer_text") or "") else "answered"
                heard = q.get("understood_text") or ""
                # what the agent heard shares no key word with the question: it answered an earlier question
                if cat == "answered" and heard.strip() and content_words(q["question"]) and not (content_words(q["question"]) & content_words(heard)):
                    cat = "late"
            elif st == "unheard":
                cat = "not_heard"
            else:
                cat = "no_reply"
            out.append({"call": c["call_id"], "t": t, "conc": load.at(t), "cat": cat, "q": q})
    return out


def greetings(calls, load: Load):
    """(calls connected when this call connected, greeting length in s or None, call id)."""
    out = []
    for c in calls:
        if not c.get("connected_wall"):
            continue
        ev = c.get("events") or []
        starts = [e[0] for e in ev if e[1] == "bot_started_speaking"]
        length = None
        if starts:
            stops = [e[0] for e in ev if e[1] == "bot_stopped_speaking" and e[0] > starts[0]]
            if stops:
                length = (stops[0] - starts[0]) / 1000
        out.append((load.at(c["connected_wall"] - load.t0), length, c["call_id"]))
    return out


def change_point(rows):
    best = None
    for c in sorted({r["conc"] for r in rows}):
        lo, hi = [r for r in rows if r["conc"] < c], [r for r in rows if r["conc"] >= c]
        if len(lo) < MIN_SIDE or len(hi) < MIN_SIDE:
            continue
        a = sum(r["cat"] == "answered" for r in lo) / len(lo)
        b = sum(r["cat"] == "answered" for r in hi) / len(hi)
        if best is None or a - b > best["gap"]:
            best = {"gap": a - b, "c": c, "below": lo, "above": hi, "a": a, "b": b}
    # When every split gives the same answered share, "best" is only the first split with enough questions.
    # That is not a failure point, so return none unless the answered share really drops.
    return best if best and best["gap"] >= MIN_GAP else None


def greeting_break(gs, base, min_side=5):
    """The number of simultaneous calls that best separates calls with a normal greeting from calls with a greeting
    that took 2 times longer than for one call alone (or that did not finish): the largest gap in the share of slow calls."""
    if not base:
        return None
    slow = lambda g: g[1] is None or g[1] >= 2 * base
    best = None
    for c in sorted({g[0] for g in gs}):
        above, below = [g for g in gs if g[0] >= c], [g for g in gs if g[0] < c]
        if len(above) < min_side or len(below) < min_side:
            continue
        sa, sb = sum(map(slow, above)), sum(map(slow, below))
        gap = sa / len(above) - sb / len(below)
        if best is None or gap > best["gap"]:
            best = {"gap": gap, "c": c, "slow_above": sa, "n_above": len(above), "slow_below": sb, "n_below": len(below),
                    "first_slow": min((g[0] for g in gs if slow(g)), default=None)}
    return best if best and best["gap"] >= 0.5 else None


def pct(vals, p):
    v = sorted(vals)
    return v[min(len(v) - 1, int(len(v) * p))] if v else None


SLOW_MIN_S = 5.0       # a reply is slow when it takes longer than this, and longer than 3 times the normal reply time
SLOW_SHARE = 0.15      # a 20-second period is slow when this share of its replies is slow
WINDOW_S = 20
WINDOW_MIN = 15        # answered questions needed in a period to judge it
STAGES = (("server_stt_ms", "speech-to-text"), ("server_llm_ms", "language model"), ("server_tts_ms", "text-to-speech"))


def replies(qs):
    """(time asked, reply time in s, row) for each question that the agent replied to, with the reply time measured."""
    return [(r["t"], r["q"]["reply_latency_ms"] / 1000, r) for r in qs
            if r["q"].get("status") == "answered" and r["q"].get("reply_latency_ms") is not None and not r["q"].get("early_reply")]


def reply_windows(qs, load, T, thr=None):
    """One entry for each 20-second period: questions asked, answered share, reply times and the agent's time in each stage."""
    rep = replies(qs)
    out = []
    for w in range(0, int(T), WINDOW_S):
        asked = [r for r in qs if w <= r["t"] < w + WINDOW_S]
        rs = [x for x in rep if w <= x[0] < w + WINDOW_S]
        if not asked:
            continue
        lat = [x[1] for x in rs]
        stage = {k: [x[2]["q"][k] / 1000 for x in rs if x[2]["q"].get(k) is not None] for k, _ in STAGES}
        out.append({"w": w, "load": load.at(w + WINDOW_S / 2), "asked": len(asked), "n": len(rs),
                    "answered": sum(r["cat"] == "answered" for r in asked) / len(asked), "lat": lat, "stage": stage,
                    "slow_share": (sum(v >= thr for v in lat) / len(lat)) if lat and thr else 0.0})
    return out


def reply_slowdown(qs, bqs, load, T):
    """A sustained period in which many replies are slow, and whether the replies became normal again. None when there is none.
    The normal reply time is the median reply of the baseline run, or else of the first tenth of the questions."""
    rep = replies(qs)
    if len(rep) < 30:
        return None
    base_lat = [x[1] for x in replies(bqs)] if bqs else []
    first = sorted(rep, key=lambda x: x[0])[:max(10, len(rep) // 10)]
    ref = statistics.median(base_lat if len(base_lat) >= 3 else [x[1] for x in first])
    thr = max(SLOW_MIN_S, 3 * ref)
    wins = [w for w in reply_windows(qs, load, T, thr) if w["n"] >= WINDOW_MIN]
    bad = {w["w"] for w in wins if w["slow_share"] >= SLOW_SHARE}
    start = next((w for w in sorted(bad) if w + WINDOW_S in bad), None)
    if start is None:
        return None
    last_bad = max(bad)
    onset_row = min((x for x in rep if x[0] >= start - WINDOW_S and x[1] >= thr), key=lambda x: x[0])   # the slowdown can begin in the period before the first slow one
    rec = next((w["w"] for w in wins if w["w"] > last_bad and w["slow_share"] < 0.05), None)
    period = [x[1] for x in rep if onset_row[0] <= x[0] < last_bad + WINDOW_S]
    slow_rows = [x for x in rep if x[1] >= thr]
    stage_n = {name: sum(1 for x in slow_rows if (x[2]["q"].get(k) or 0) > SLOW_MIN_S * 1000) for k, name in STAGES}
    has_stage = any(x[2]["q"].get(k) is not None for x in rep for k, _ in STAGES)
    return {"ref": ref, "thr": thr, "onset": onset_row[0], "onset_load": load.at(onset_row[0]), "last_bad_end": last_bad + WINDOW_S,
            "rec": rec, "rec_load": load.at(rec) if rec is not None else None, "p50": statistics.median(period), "p95": pct(period, .95),
            "n_slow": len(slow_rows), "n_replies": len(rep), "stage_n": stage_n, "has_stage": has_stage,
            "none_n": sum(1 for x in slow_rows if not any((x[2]["q"].get(k) or 0) > SLOW_MIN_S * 1000 for k, _ in STAGES))}


# ------------------------------------------------------------------ charts (inline SVG)
def _ticks(vmax, n=5):
    step = max(1, math.ceil(vmax / n))
    return list(range(0, int(vmax) + 1, step))


def planned_load(cfg):
    """The load that the settings planned: callers join in batches, and each call is hung up on time.
    Returns (function: seconds -> calls, end of the plan in seconds, peak of the plan), or None when the plan is not known."""
    n, b, rate, dur = cfg.get("callers"), cfg.get("ramp_batch") or 1, cfg.get("ramp_per_sec"), cfg.get("call_duration_s")
    if not (n and rate and dur and cfg.get("hang_up_on_time")):
        return None
    step = b / rate
    started = lambda t: 0 if t < 0 else min(n, b * (int(t // step) + 1))
    fn = lambda t: started(t) - started(t - dur)
    end = dur + (math.ceil(n / b) - 1) * step
    return fn, end, max(fn(t / 2) for t in range(0, int(end * 2) + 2))


def timeline_svg(load, qs, T, brk_t, c_star, peak, t_first, t_last, label=None, plan=None):
    with_q = True      # the same two panels for every run; the bottom panel says so when no question was asked
    W, H, L, R = 960, (462 if with_q else 262), 58, 16
    x = lambda t: L + (W - L - R) * t / T
    p1t, p1b, p2t, p2b = 46, 202, 252, 400
    bot = p2b if with_q else p1b
    ymax1 = max(10, math.ceil(max(peak, plan[2] if plan else 0) / 10) * 10)
    y1 = lambda v: p1b - (p1b - p1t) * v / ymax1
    s = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Simultaneous calls over time" style="width:100%;height:auto">']
    wide = t_last - t_first >= 2 and not plan      # with a plan line the run did not hold its peak: no grey band
    if wide:
        s.append(f'<rect x="{x(t_first):.1f}" y="{p1t}" width="{max(1, x(t_last) - x(t_first)):.1f}" height="{bot - p1t}" fill="#eef2f7"/>')
    for v in _ticks(ymax1):
        s.append(f'<line x1="{L}" x2="{W - R}" y1="{y1(v):.1f}" y2="{y1(v):.1f}" stroke="#e3e6ea"/>'
                 f'<text x="{L - 8}" y="{y1(v) + 4:.1f}" text-anchor="end" font-size="11" fill="#57606a">{v}</text>')
    pts = " ".join(f"{x(t):.1f},{y1(load.at(t)):.1f}" for t in range(0, int(T) + 1))
    s.append(f'<polygon points="{x(0):.1f},{p1b} {pts} {x(T):.1f},{p1b}" fill="#0969da" fill-opacity=".14"/>'
             f'<polyline points="{pts}" fill="none" stroke="#0969da" stroke-width="2.2"/>')
    s.append(f'<text x="{W - R}" y="{p1t - 12}" text-anchor="end" font-size="12" font-weight="600" fill="#24292f">Simultaneous calls</text>')
    if plan:
        ppts = " ".join(f"{x(t):.1f},{y1(plan[0](t)):.1f}" for t in range(0, int(T) + 1))
        s.append(f'<polyline points="{ppts}" fill="none" stroke="#57606a" stroke-width="1.6" stroke-dasharray="6 4"/>'
                 f'<text x="{L + 6}" y="{p1t - 12}" font-size="12" fill="#57606a">dashed line: the load that the settings planned ({plan[2]} calls at the peak)</text>')
    if with_q:
        wins = [(w, Counter(r["cat"] for r in qs if w <= r["t"] < w + 10)) for w in range(0, int(T), 10)]
        ymax2 = max([sum(c.values()) for _, c in wins] + [4])
        y2 = lambda v: p2b - (p2b - p2t) * v / ymax2
        for v in _ticks(ymax2, 4):
            s.append(f'<line x1="{L}" x2="{W - R}" y1="{y2(v):.1f}" y2="{y2(v):.1f}" stroke="#e3e6ea"/>'
                     f'<text x="{L - 8}" y="{y2(v) + 4:.1f}" text-anchor="end" font-size="11" fill="#57606a">{v}</text>')
        s.append(f'<text x="{W - R}" y="{p2t - 12}" text-anchor="end" font-size="12" font-weight="600" fill="#24292f">Questions asked in each 10-second period, by result</text>')
        bw = (W - L - R) * 10 / T - 2
        for w, cnt in wins:
            base = 0
            for cat in CATS:
                n = cnt.get(cat, 0)
                if n:
                    s.append(f'<rect x="{x(w) + 1:.1f}" y="{y2(base + n):.1f}" width="{bw:.1f}" height="{y2(base) - y2(base + n):.1f}" '
                             f'fill="{COLOR[cat]}"><title>{w}-{w + 10} s: {n} {esc(LABEL[cat])}</title></rect>')
                    base += n
        if not qs:
            s.append(f'<text x="{(L + W - R) / 2:.0f}" y="{(p2t + p2b) / 2:.0f}" text-anchor="middle" font-size="14" fill="#57606a">'
                     f'No question was asked in this run.</text>')
    for t in range(0, int(T) + 1, 30):
        s.append(f'<text x="{x(t):.1f}" y="{bot + 18}" text-anchor="middle" font-size="11" fill="#57606a">{t}</text>')
    s.append(f'<text x="{(L + W - R) / 2:.0f}" y="{bot + 38}" text-anchor="middle" font-size="12" fill="#57606a">seconds since the start of the test</text>')
    if brk_t is not None:
        s.append(f'<line x1="{x(brk_t):.1f}" x2="{x(brk_t):.1f}" y1="14" y2="{bot}" stroke="#b42318" stroke-width="1.6" stroke-dasharray="5 4"/>'
                 f'<text x="{x(brk_t) + 6:.1f}" y="22" font-size="12" font-weight="700" fill="#b42318">{esc(label or f"failure point: about {c_star} calls")}</text>')
    if wide:
        s.append(f'<text x="{(x(t_first) + x(t_last)) / 2:.1f}" y="{p1t + 22}" text-anchor="middle" font-size="11" fill="#57606a">all {peak} calls connected</text>')
    s.append('</svg>')
    return "".join(s)


def bucket_svg(qs, peak, note=None):
    nb = max(1, math.ceil(peak / 10))
    W, H, L, R, top, bot = 960, 360, 52, 16, 52, 290
    gw = (W - L - R) / nb
    bw = gw * 0.36
    y = lambda f: bot - (bot - top) * f
    s = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Share of questions answered at each number of simultaneous calls" style="width:100%;height:auto">']
    for f in (0, .25, .5, .75, 1):
        s.append(f'<line x1="{L}" x2="{W - R}" y1="{y(f):.1f}" y2="{y(f):.1f}" stroke="#e3e6ea"/>'
                 f'<text x="{L - 8}" y="{y(f) + 4:.1f}" text-anchor="end" font-size="11" fill="#57606a">{int(f * 100)}%</text>')
    for b in range(nb):
        gx = L + b * gw
        for k, phase in enumerate(("up", "down")):
            rows = [r for r in qs if (r["conc"] - 1) // 10 == b and r["phase"] == phase]
            bx = gx + gw * 0.12 + k * (bw + gw * 0.04)
            if not rows:
                s.append(f'<text x="{bx + bw / 2:.1f}" y="{bot - 6}" text-anchor="middle" font-size="11" fill="#8c959f">-</text>')
            else:
                c, base = Counter(r["cat"] for r in rows), 0.0
                for cat in CATS:
                    f = c.get(cat, 0) / len(rows)
                    if f:
                        s.append(f'<rect x="{bx:.1f}" y="{y(base + f):.1f}" width="{bw:.1f}" height="{y(base) - y(base + f):.1f}" '
                                 f'fill="{COLOR[cat]}" fill-opacity="{1 if phase == "up" else .55}"><title>{b * 10 + 1}-{b * 10 + 10} calls, '
                                 f'{"number of calls going up or at peak" if phase == "up" else "number of calls going down"}: {c.get(cat, 0)} of {len(rows)} {esc(LABEL[cat])}</title></rect>')
                        base += f
                s.append(f'<text x="{bx + bw / 2:.1f}" y="{top - 8}" text-anchor="middle" font-size="10" fill="#57606a">n={len(rows)}</text>')
            if nb <= 10:      # with many columns the small labels run into each other
                s.append(f'<text x="{bx + bw / 2:.1f}" y="{bot + 14}" text-anchor="middle" font-size="10" fill="#57606a">{"up" if phase == "up" else "down"}</text>')
        if nb <= 12 or b % 2 == 0:
            s.append(f'<text x="{gx + gw / 2:.1f}" y="{bot + 32}" text-anchor="middle" font-size="12" fill="#24292f">{b * 10 + 1}-{b * 10 + 10}</text>')
    s.append(f'<text x="{(L + W - R) / 2:.0f}" y="{bot + 54}" text-anchor="middle" font-size="12" fill="#57606a">simultaneous calls when the question was asked</text>')
    if note:
        s.append(f'<text x="{(L + W - R) / 2:.0f}" y="{(top + bot) / 2:.0f}" text-anchor="middle" font-size="14" fill="#57606a">{esc(note)}</text>')
    s.append('</svg>')
    return "".join(s)


def greeting_svg(gs, peak, base, brk=None, label=None):
    W, H, L, R, top, bot = 960, 330, 52, 16, 40, 290
    done = [g for g in gs if g[1] is not None]
    ymax = max([40] + [math.ceil(g[1] / 10) * 10 for g in done] + ([math.ceil(base * 2.5 / 10) * 10] if base else []))
    x = lambda c: L + (W - L - R) * c / max(peak, 1)
    y = lambda v: bot - (bot - top) * v / ymax
    s = [f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="Length of the greeting against simultaneous calls" style="width:100%;height:auto">']
    for v in _ticks(ymax):
        s.append(f'<line x1="{L}" x2="{W - R}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#e3e6ea"/>'
                 f'<text x="{L - 8}" y="{y(v) + 4:.1f}" text-anchor="end" font-size="11" fill="#57606a">{v}</text>')
    if base:
        for mult, col, lab in ((1, "#1a7f37", "one call alone"), (2, "#bf8700", "2 times longer")):
            s.append(f'<line x1="{L}" x2="{W - R}" y1="{y(base * mult):.1f}" y2="{y(base * mult):.1f}" stroke="{col}" stroke-dasharray="6 4"/>'
                     f'<text x="{W - R - 4}" y="{y(base * mult) - 5:.1f}" text-anchor="end" font-size="11" fill="{col}">{lab} ({base * mult:.1f} s)</text>')
    if brk:
        s.append(f'<line x1="{x(brk):.1f}" x2="{x(brk):.1f}" y1="{top - 30}" y2="{bot}" stroke="#b42318" stroke-width="1.6" stroke-dasharray="5 4"/>'
                 f'<text x="{x(brk) + 6:.1f}" y="{top - 20}" font-size="12" font-weight="700" fill="#b42318">{esc(label or f"failure point: about {brk} calls")}</text>')
    for c, v, cid in done:
        s.append(f'<circle cx="{x(c):.1f}" cy="{y(v):.1f}" r="3.4" fill="#0969da" fill-opacity=".75"><title>{esc(cid)}: connected with {c} calls up, greeting {v:.1f} s</title></circle>')
    for c, v, cid in gs:
        if v is None:
            s.append(f'<circle cx="{x(c):.1f}" cy="{top - 14}" r="3.6" fill="none" stroke="#b42318" stroke-width="1.5"><title>{esc(cid)}: connected with {c} calls up, greeting did not finish</title></circle>')
    s.append(f'<text x="{W - R}" y="{top - 20}" text-anchor="end" font-size="11" fill="#b42318">red rings: the greeting did not finish before the call ended</text>')
    for c in range(0, int(peak) + 1, 10):
        s.append(f'<text x="{x(c):.1f}" y="{bot + 18}" text-anchor="middle" font-size="11" fill="#57606a">{c}</text>')
    s.append(f'<text x="{(L + W - R) / 2:.0f}" y="{bot + 40}" text-anchor="middle" font-size="12" fill="#57606a">simultaneous calls when this call connected</text>')
    s.append(f'<text x="14" y="{(top + bot) / 2:.0f}" font-size="12" fill="#57606a" transform="rotate(-90 14 {(top + bot) / 2:.0f})" text-anchor="middle">greeting length (s)</text>')
    s.append('</svg>')
    return "".join(s)


# ------------------------------------------------------------------ page
CSS = """
body{font:15px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;color:#24292f;background:#f6f8fa;margin:0}
main{max-width:1020px;margin:0 auto;padding:28px 20px 60px}
h1{font-size:26px;margin:0 0 4px}h2{font-size:19px;margin:34px 0 8px}
.sub{color:#57606a;margin:0 0 18px}
.card{background:#fff;border:1px solid #d0d7de;border-radius:10px;padding:18px 20px;margin:14px 0}
.verdict{border-left:6px solid #b42318}.verdict .big{font-size:30px;font-weight:700;color:#b42318;margin:0 0 6px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}
.stat b{display:block;font-size:22px}.stat span{color:#57606a;font-size:13px}
table{border-collapse:collapse;width:100%;font-size:13.5px}th,td{padding:6px 8px;border-bottom:1px solid #e3e6ea;text-align:left;vertical-align:top}
th{background:#f6f8fa}td.n,th.n{text-align:right}
.legend span{display:inline-block;margin:0 14px 4px 0;font-size:13px}.legend i{display:inline-block;width:12px;height:12px;border-radius:2px;margin-right:5px;vertical-align:-1px}
.muted{color:#57606a;font-size:13px}code{background:#eef1f4;padding:1px 5px;border-radius:4px;font-size:12.5px}
"""


def legend():
    return '<div class="legend">' + "".join(f'<span><i style="background:{COLOR[c]}"></i>{esc(LABEL[c])}</span>' for c in CATS) + '</div>'


def audio_check(run: dict):
    """Did the caller speak, and did the agent hear it?  Counts, over all questions that the caller started to ask:
    - questions with speech in the caller channel (left) of the recording in the 3 s after the question starts
      (None when the run has no recordings)
    - questions for which the agent returned text (its own RTVI events), and how many of them share a key word with the question."""
    asked = spoken = heard = match = judgeable = 0
    have_wav = True
    for c in run["calls"]:
        if not c.get("connected_wall"):
            continue
        wav = run["path"] / "calls" / c["call_id"] / "call.wav"
        w = None
        if wav.exists():
            try:
                w = wave.open(str(wav), "rb")
            except (wave.Error, EOFError):
                w = None
        for q in c["questions"]:
            if not q.get("asked_wall"):
                continue
            asked += 1
            text = (q.get("understood_text") or "").strip()
            if text:
                heard += 1
                if content_words(q["question"]):
                    judgeable += 1
                    if content_words(q["question"]) & content_words(text):
                        match += 1
            if w is None:
                have_wav = False
                continue
            sr, nch = w.getframerate(), w.getnchannels()
            w.setpos(max(0, min(w.getnframes(), int((q["asked_wall"] - c["connected_wall"]) * sr))))
            a = array.array("h")
            a.frombytes(w.readframes(3 * sr))
            if sys.byteorder == "big":
                a.byteswap()
            left = a[0::nch]
            if left and math.sqrt(sum(x * x for x in left) / len(left)) > 200:
                spoken += 1
        if w is not None:
            w.close()
    return {"asked": asked, "spoken": spoken if have_wav else None, "heard": heard, "match": match, "judgeable": judgeable}


def build(run: dict, baseline: dict | None) -> str:
    all_calls, cfg = run["calls"], run["config"]
    t0 = min(c["start_wall"] for c in all_calls)
    refused = [c for c in all_calls if is_refused(c)]
    calls = [c for c in all_calls if not is_refused(c) and c.get("connected_wall")]
    if not calls:
        sys.exit("the agent accepted no call in this run")
    load = Load(calls, t0)
    qs = classify(calls, load)
    T = max(60, math.ceil(load.t_end / 30) * 30)
    ticks = [t / 2 for t in range(0, int(load.t_end * 2) + 1)]
    peak = max(load.at(t) for t in ticks)
    # When the run did not follow its plan (the agent ended calls early or refused them), the page also shows the planned
    # taper as a dashed line, so that the plan and what happened can be seen together. A run that followed its plan needs no second line.
    plan = planned_load(cfg)
    if plan and not (peak < 0.9 * plan[2] or load.t_end < 0.8 * plan[1]):
        plan = None
    if plan:
        T = max(T, math.ceil((plan[1] + 5) / 30) * 30)
    at_peak = [t for t in ticks if load.at(t) == peak]
    t_first, t_last = at_peak[0], at_peak[-1]
    hold = t_last - t_first
    for r in qs:
        r["phase"] = "down" if r["t"] > t_last else "up"
    up = [r for r in qs if r["phase"] == "up"]
    down = [r for r in qs if r["phase"] == "down"]
    bp = change_point(up)
    gs = greetings(calls, load)
    base = None
    bqs = []
    if baseline:
        bcalls = [c for c in baseline["calls"] if c.get("connected_wall") and not is_refused(c)]
        bload = Load(bcalls)
        bl = greetings(bcalls, bload)
        base = next((g[1] for g in bl if g[1] is not None), None)
        bqs = classify(bcalls, bload)
    gb = greeting_break(gs, base)
    slow = reply_slowdown(qs, bqs, load, T)
    clean = bool(bp and bp["a"] >= 0.6 and bp["b"] <= 0.3)
    head_c = bp["c"] if (clean or not gb) and bp else (gb["c"] if gb else None)
    brk_t = next((t for t in ticks if head_c and load.at(t) >= head_c), None)
    low_q = [r for r in up if gb and r["conc"] < gb["c"]]
    early_fail = bool(gb and not clean and len(low_q) >= 8 and sum(r["cat"] == "answered" for r in low_q) / len(low_q) < 0.5)
    brk_label = f"greeting 2 times longer from {head_c} calls" if early_fail else None

    # The agent answered while the number of calls went up or stayed at the peak, and failed only after the peak.
    # No split by the number of calls shows this, so it is found by the phase (up or down) and by the time.
    down_fail = None
    if not bp and not gb and len(up) >= MIN_SIDE and len(down) >= MIN_SIDE:
        share = lambda rows_: sum(r["cat"] == "answered" for r in rows_) / len(rows_)
        if share(up) >= 0.9 and share(up) - share(down) >= MIN_GAP:
            bad_t = [r["t"] for r in qs if r["cat"] != "answered"]
            last_ok = max(r["t"] for r in qs if r["cat"] == "answered")
            by_level = {}
            for r in qs:
                by_level.setdefault((r["conc"] - 1) // 10, {"up": [], "down": []})[r["phase"]].append(r)
            down_fail = {"first_bad": min(bad_t), "first_end": min(c["end_wall"] for c in calls) - t0, "last_ok": last_ok,
                         "after_ok": [r for r in qs if r["t"] > last_ok], "by_level": by_level,
                         "same": [b for b, d in sorted(by_level.items()) if len(d["up"]) >= 5 and len(d["down"]) >= 5]}
            brk_t = down_fail["first_bad"]
            brk_label = f'first question that the agent did not answer: {brk_t:.0f} s'
    # A collapse after a healthy stretch: the answered share of the 10-second periods was high, then fell below half and never came back.
    collapse = None
    wins_ = [(w, [r for r in qs if w <= r["t"] < w + 10]) for w in range(0, int(T), 10)]
    wins_ = [(w, rs) for w, rs in wins_ if len(rs) >= 10]
    share_w = lambda rs: sum(r["cat"] == "answered" for r in rs) / len(rs)
    for i in range(3, len(wins_)):
        before = sorted(share_w(rs) for _, rs in wins_[i - 3:i])
        if before[1] >= 0.85 and share_w(wins_[i][1]) < 0.5 and all(share_w(rs) < 0.5 for _, rs in wins_[i:]):
            w_ = wins_[i][0]
            onset = min((r["t"] for r in qs if r["t"] >= w_ - 10 and r["cat"] != "answered"), default=w_)
            hang = min((c["end_wall"] - t0 for c in calls if c["outcome"] == "completed"), default=None)
            collapse = {"onset": onset, "active": load.at(onset), "before": before[1], "after": share_w(wins_[i][1]), "first_hang": hang}
            break
    if refused:
        brk_t = None          # the refusal limit is the result; no failure line
    n = Counter(r["cat"] for r in qs)
    outcome = Counter(c["outcome"] for c in all_calls)
    step_s = cfg.get("ramp_batch", 1) / (cfg.get("ramp_per_sec") or 1)
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(t0))
    def show_pct(x):
        """Percent text that never rounds up to 100% while something is missing: 99.85 is shown as 99.8%."""
        if x >= 100:
            return "100%"
        return f"{math.floor(x * 10) / 10:.1f}%" if x >= 99 else f"{x:.0f}%"
    answered_pct = lambda rows: 100 * sum(r["cat"] == "answered" for r in rows) / len(rows) if rows else 0
    ok = lambda rows: sum(r["cat"] == "answered" for r in rows)

    # calls that the agent ended long before the planned hang-up time
    planned = cfg.get("call_duration_s")
    length = lambda c: c["end_wall"] - c["connected_wall"]
    early_calls = [c for c in calls if c["outcome"] == "hung_up" and planned and length(c) < 0.6 * planned]
    early_ended = bool(early_calls) and len(early_calls) >= 0.5 * len(calls)
    early_ended_pre = early_ended

    # calls that the agent refused: how many calls were connected at that time?
    limit = lo_r = hi_r = None
    if refused:
        at_refusal = [load.at((c.get("connected_wall") or c["start_wall"]) - t0) for c in refused]
        limit = Counter(at_refusal).most_common(1)[0][0]
        lo_r, hi_r = min(at_refusal), max(at_refusal)

    h = [f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
         f'<title>Load test report - {esc(run["path"].name)}</title><style>{CSS}</style></head><body><main>']
    h.append(f'<h1>Load test report: where the calls failed</h1><p class="sub">Run <code>{esc(run["path"].name)}</code> &middot; {esc(when)} &middot; '
             f'agent <code>{esc(cfg.get("url", ""))}</code></p>')

    # ---- slow replies, dropped calls and slow greetings (these are not "unanswered", so the answered share does not show them)
    slow_paras = []
    if slow:
        sl = slow
        slow_paras.append(f'<p><b>{sl["n_slow"]} of {sl["n_replies"]}</b> replies took more than {sl["thr"]:.1f} s. A normal reply took about {sl["ref"]:.1f} s '
                          f'({"one call alone" if bqs else "the start of this test"}).</p>')
        slow_paras.append(f'<p>The first slow reply was asked at <b>{sl["onset"]:.0f} s</b>, when <b>{sl["onset_load"]}</b> calls were connected. '
                          f'Until {sl["last_bad_end"]:.0f} s, the median reply took {sl["p50"]:.1f} s and the slowest 5% took more than {sl["p95"]:.0f} s.</p>')
        slow_paras.append(f'<p>The replies were normal again from <b>{sl["rec"]:.0f} s</b>, when {sl["rec_load"]} calls were connected.</p>' if sl["rec"] is not None
                          else '<p>The replies did not become normal again before the end of the test.</p>')
        if sl["has_stage"]:
            st = sl["stage_n"]
            slow_paras.append('<p>The agent reports its own time for each step of a reply. Of the slow replies, ' + ", ".join(
                f'<b>{st[name]}</b> had a {name} time over {SLOW_MIN_S:.0f} s' for _, name in STAGES) +
                f'. {sl["none_n"]} slow replies had no step over {SLOW_MIN_S:.0f} s. The table "Reply time and the steps of the agent over time" shows each step for each period.</p>')
        slow_paras.append('<p>This page does not show why. Use the server logs and the limits of the speech services of the agent for the time of the run.</p>')
    health_paras = []
    dropped = [c for c in calls if c["outcome"] == "dropped"]
    if dropped:
        why = Counter((c.get("reason") or "no reason").strip() for c in dropped).most_common(2)
        times = sorted(c["end_wall"] - t0 for c in dropped)
        health_paras.append(f'<p><b>{len(dropped)} calls were dropped</b> (the connection broke) at {times[0]:.0f} to {times[-1]:.0f} s. Reason: '
                            + "; ".join(f'{esc(r_)} ({n_})' for r_, n_ in why)
                            + ('. A keepalive ping timeout means that the agent did not answer the connection check for about 20 s.' if any("keepalive" in r_ for r_, _ in why) else '.') + '</p>')
    if not gb:
        g_ms = [c.get("greeting_ms") for c in calls]
        no_g = sum(1 for v in g_ms if v is None)
        slow_g = sum(1 for v in g_ms if v is not None and v > 5000)
        if no_g + slow_g >= 3 and not early_ended_pre:
            med_g = statistics.median([v for v in g_ms if v is not None]) / 1000 if any(v is not None for v in g_ms) else None
            health_paras.append(f'<p><b>{no_g}</b> calls got no greeting and <b>{slow_g}</b> greetings took more than 5 s'
                                + (f' (the median greeting started after {med_g:.1f} s).' if med_g is not None else '.') + '</p>')

    # ---- result
    ans = ""
    slow_headline = False
    if bp:
        ans = (f'{100 * bp["a"]:.0f}% of the questions asked with fewer than {bp["c"]} calls connected were answered '
               f'({ok(bp["below"])} of {len(bp["below"])}). At {bp["c"]} calls or more, {100 * bp["b"]:.0f}% were answered '
               f'({ok(bp["above"])} of {len(bp["above"])}).')
    if refused:
        rng = f"{lo_r}" if lo_r == hi_r else f"{lo_r} to {hi_r}"
        h.append(f'<div class="card verdict"><p class="big">The agent refuses calls above {limit} simultaneous calls</p>'
                 f'<p><b>{len(refused)}</b> calls got the close code 1013 ("Call limit reached"). Each call came when {rng} other calls were connected.</p>'
                 f'<p>This is a set limit. It is not a speed limit. The test cannot show what the agent does above {limit} calls.</p>'
                 f'<p>To find the speed limit, raise the call limit of the organization (setting: <code>concurrent_call_limit</code>). Then run the test again.</p>'
                 f'<p>The {len(calls)} calls that the agent accepted answered {ok(qs)} of {len(qs)} questions.</p>')
    elif early_ended:
        lens = [length(c) for c in early_calls]
        heard = sum(1 for c in early_calls if any((q.get("understood_text") or "").strip() for q in c["questions"]))
        want = cfg.get("callers", "?")
        h.append(f'<div class="card verdict"><p class="big">The agent ended {len(early_calls)} of {len(calls)} calls early</p>'
                 f'<p>The plan was {planned:.0f} s for each call. The median call was {statistics.median(lens):.0f} s long '
                 f'(shortest {min(lens):.0f} s, longest {max(lens):.0f} s). The agent ended each of these calls. The caller did not.</p>'
                 + (f'<p>The agent returned text for the first question in {heard} of these calls. It gave no reply to it.</p>'
                    if any(q.get("asked_wall") for c in early_calls for q in c["questions"])
                    else '<p>No caller asked a question in these calls. The agent ended each call before the first question.</p>')
                 + f'<p>The calls were short. At most <b>{peak}</b> calls were connected at the same time. The plan was {want}. '
                 f'The test cannot show how the agent works at {want} simultaneous calls.</p>'
                 + (f'<p>The greeting has the same text on each call. From {gb["c"]} simultaneous calls, <b>{gb["slow_above"]} of {gb["n_above"]}</b> greetings took 2 times longer '
                    f'than the greeting of one call alone ({base:.1f} s). Below {gb["c"]} calls, {gb["slow_below"]} of {gb["n_below"]} greetings took 2 times longer.</p>' if gb else '')
                 + f'<p>This page does not show why the agent ended the calls. Use the server logs of the agent for the time of the run.</p>'
                 + (f'<p>The agent kept the call open after {len(qs)} questions. It answered {ok(qs)} of them.</p>' if qs else ''))
    elif down_fail:
        df = down_fail
        h.append(f'<div class="card verdict"><p class="big">The calls did not fail while the number of calls went up. They failed after the peak.</p>'
                 f'<p><b>{ok(up)} of {len(up)}</b> questions ({show_pct(answered_pct(up))}) were answered while the number of calls went up or stayed at the peak. '
                 f'{peak} calls were connected at the same time for {hold:.0f} s.</p>')
        if df["first_bad"] >= df["first_end"]:
            h.append(f'<p>The first call ended at {df["first_end"]:.0f} s. The first question that the agent did not answer was asked at '
                     f'{df["first_bad"]:.0f} s, {df["first_bad"] - df["first_end"]:.0f} s later.</p>')
        if len(df["after_ok"]) >= 5:
            h.append(f'<p>The last answered question was asked at {df["last_ok"]:.0f} s, when {load.at(df["last_ok"])} calls were connected. '
                     f'After it, the agent answered none of the {len(df["after_ok"])} questions, also when only '
                     f'{min(r["conc"] for r in df["after_ok"])} calls were connected. The agent did not recover.</p>')
        if df["same"]:
            u_ = [r for b in df["same"] for r in df["by_level"][b]["up"]]
            d_ = [r for b in df["same"] for r in df["by_level"][b]["down"]]
            contiguous = df["same"] == list(range(min(df["same"]), max(df["same"]) + 1))
            levels = (f'{min(df["same"]) * 10 + 1} to {max(df["same"]) * 10 + 10}' if contiguous
                      else ", ".join(f'{b * 10 + 1}-{b * 10 + 10}' for b in df["same"]))
            h.append(f'<p>At the same number of calls ({levels}), the agent answered <b>{ok(u_)} of {len(u_)}</b> questions while the number of calls went up, '
                     f'and <b>{ok(d_)} of {len(d_)}</b> while the number of calls went down. So the number of calls alone does not explain the failure.</p>')
        h.append(f'<p>This page does not show why. Use the server logs of the agent for the time of the run, from {df["first_end"]:.0f} s on.</p>')
    elif head_c and (clean or not gb):
        h.append(f'<div class="card verdict"><p class="big">The calls failed from about {head_c} simultaneous calls</p><p>{esc(ans)}</p>')
        if gb:
            h.append(f'<p>The speech also got slow at this point. From {gb["c"]} simultaneous calls, {gb["slow_above"]} of {gb["n_above"]} greetings took 2 times longer '
                     f'than the greeting of one call alone ({base:.1f} s). Below {gb["c"]} calls, {gb["slow_below"]} of {gb["n_below"]} greetings took 2 times longer.</p>')
    elif gb:
        early = [g[1] for g in gs if g[1] is not None and g[0] < gb["c"]]
        stretch = (f' The greetings were already longer before this point. The median length was {statistics.median(early):.1f} s '
                   f'for calls that connected with fewer than {gb["c"]} calls connected.' if early else "")
        slow_line = (f'The greeting has the same text on each call. From {gb["c"]} simultaneous calls, <b>{gb["slow_above"]} of {gb["n_above"]}</b> greetings took 2 times longer '
                     f'than the greeting of one call alone ({base:.1f} s). Below {gb["c"]} calls, {gb["slow_below"]} of {gb["n_below"]} greetings took 2 times longer. '
                     f'The first long greeting came when {gb["first_slow"]} calls were connected.{esc(stretch)}')
        if early_fail:
            lowest = min(r["conc"] for r in up)
            alone = f' One call alone answered {ok(bqs)} of {len(bqs)} questions.' if baseline else ""
            h.append(f'<div class="card verdict"><p class="big">The calls were failing at {gb["c"] - 1} simultaneous calls or fewer</p>'
                     f'<p><b>{ok(low_q)}</b> of {len(low_q)} questions were answered when fewer than {gb["c"]} calls were connected.{esc(alone)}</p>'
                     f'<p>The test cannot show the load below {lowest} calls. The first question comes after the greeting. The callers also join {cfg.get("ramp_batch", 1)} at a time. '
                     f'The failure point can be below {lowest} calls. Run steady loads of 2 to 10 calls to find it.</p><p>{slow_line}</p>')
        else:
            h.append(f'<div class="card verdict"><p class="big">The calls failed from about {gb["c"]} simultaneous calls</p><p>{slow_line}</p>')
            lo_g = [r for r in up if r["conc"] < gb["c"]]
            hi_g = [r for r in up if r["conc"] >= gb["c"]]
            if len(lo_g) >= 5 and hi_g:
                h.append(f'<p>The answers show the same point. <b>{ok(lo_g)} of {len(lo_g)}</b> questions asked with fewer than {gb["c"]} calls connected were answered. '
                         f'At {gb["c"]} calls or more, <b>{ok(hi_g)} of {len(hi_g)}</b> were answered (while the number of calls went up or stayed at the peak). '
                         f'Only {len(lo_g)} questions were asked below {gb["c"]} calls, because the callers ask the first question after the greeting.</p>')
            elif ans:
                why = "the test asked few questions at low load" if len(bp["below"]) < 60 else "the answered share changes from one level to the next"
                h.append(f'<p>The answers alone do not give a clear point ({esc(why)}). {esc(ans)}</p>')
    elif qs and hold >= 30 and answered_pct(qs) < 30:
        first_sound = lambda cs_: [min(e[0] for e in c["events"] if e[1] == "bot_started_speaking") / 1000
                                   for c in cs_ if any(e[1] == "bot_started_speaking" for e in c["events"])]
        delay = first_sound(calls)
        bdelay = first_sound([c for c in baseline["calls"] if c.get("connected_wall") and not is_refused(c)]) if baseline else []
        glen = [g[1] for g in gs if g[1] is not None]
        heard_calls = sum(1 for c in calls if any(e[1] in ("user_transcript", "user_llm_text", "transcript_user") for e in c["events"]))
        h.append(f'<div class="card verdict"><p class="big">The calls failed at {peak} simultaneous calls</p>'
                 f'<p><b>{ok(qs)} of {len(qs)}</b> questions were answered ({show_pct(answered_pct(qs))}). '
                 f'{peak} calls were connected at the same time for {hold:.0f} s.</p>')
        if glen and base:
            h.append(f'<p>The greeting has the same text on each call. It took a median of <b>{statistics.median(glen):.1f} s</b>. One call alone took {base:.1f} s. '
                     f'That is {statistics.median(glen) / base:.1f} times longer.'
                     + (f' The first sound of the agent came {statistics.median(delay):.1f} s after the call connected. One call alone: {statistics.median(bdelay):.1f} s.' if delay and bdelay else '')
                     + '</p>')
        h.append(f'<p>The agent returned text for a question in only <b>{heard_calls} of {len(calls)}</b> calls. '
                 f'After {n["not_heard"]} questions, the agent spoke an idle prompt or the greeting. It did not answer the question.</p>'
                 f'<p>The test starts the callers {"at the same time" if cfg.get("ramp_batch", 1) >= cfg.get("callers", 0) else "in steps"}. The failure point is at {peak} calls or below. '
                 f'The test cannot show a lower point. Run steady loads of fewer calls to find it.</p>')
    elif slow and not bp and not gb:
        h.append(f'<div class="card verdict"><p class="big">The agent answered the questions, but the replies became slow from about {slow["onset_load"]} simultaneous calls</p>'
                 f'<p><b>{ok(qs)} of {len(qs)}</b> questions ({show_pct(answered_pct(qs))}) were answered. At most {peak} calls were connected at the same time, for {hold:.0f} s.</p>'
                 + "".join(slow_paras))
        slow_headline = True
    elif qs and not bp and not gb and answered_pct(qs) >= 95:
        h.append(f'<div class="card verdict"><p class="big">The test found no failure</p>'
                 f'<p><b>{ok(qs)} of {len(qs)}</b> questions ({show_pct(answered_pct(qs))}) were answered. '
                 f'At most {peak} call{"" if peak == 1 else "s"} {"was" if peak == 1 else "were"} connected at the same time'
                 + (f', for {hold:.0f} s.</p>' if hold >= 2 else '.</p>'))
    elif not qs:
        lens_ = [length(c) for c in calls]
        ended = sum(1 for c in calls if c["outcome"] == "hung_up")
        h.append(f'<div class="card verdict"><p class="big">No caller asked a question</p>'
                 f'<p>The agent ended <b>{ended} of {len(calls)}</b> calls before the first question. The median call was {statistics.median(lens_):.0f} s long. '
                 f'The test cannot judge the agent. This page does not show why the agent ended the calls. Use the server logs of the agent for the time of the run.</p>')
    else:
        h.append('<div class="card verdict"><p class="big">The test cannot find one failure point</p>'
                 f'<p>Each possible point has fewer than {MIN_SIDE} questions on one side, or there is no baseline run for the greeting test. The data is too thin. {esc(ans)}</p>')
    if collapse and not down_fail:
        cl = collapse
        hang = ("" if cl["first_hang"] is None else
                (f' This was {cl["first_hang"] - cl["onset"]:.0f} s before the first planned hang-up ({cl["first_hang"]:.0f} s).' if cl["first_hang"] > cl["onset"]
                 else f' The first planned hang-up came at {cl["first_hang"]:.0f} s, {cl["onset"] - cl["first_hang"]:.0f} s earlier.'))
        h.append(f'<p><b>The agent also stopped answering later.</b> The answered share was about {100 * cl["before"]:.0f}% in the 10-second periods before '
                 f'{cl["onset"]:.0f} s. From {cl["onset"]:.0f} s it fell below 50% and did not come back for the rest of the test. '
                 f'{cl["active"]} calls were connected at {cl["onset"]:.0f} s.{hang}</p>')
    if slow and not slow_headline and not refused and not early_ended:
        h.append('<p><b>The replies also became slow.</b></p>' + "".join(slow_paras))
    if not refused and not early_ended:
        h.append("".join(health_paras))
    if down:
        h.append(f'<p class="muted">After the peak, the number of calls went down. In this period, {ok(down)} of {len(down)} questions were answered ({show_pct(answered_pct(down))}).</p>')
    h.append('</div>')

    # ---- numbers
    sn = iter(range(1, 30))
    H2 = lambda title: f'<h2>{next(sn)}. {esc(title)}</h2>'
    hold = t_last - t_first
    peak_note = f"most calls connected at the same time" + (f" (for {hold:.0f} s)" if hold >= 2 else "")
    h.append('<div class="grid">')
    if qs:
        tiles = [(f"{peak}", peak_note),
                 (f"{n['answered']} of {len(qs)}", f"questions answered ({show_pct(answered_pct(qs))})"),
                 (f"{n['not_heard'] + n['apology'] + n['late']}", "replies that are not answers (idle prompt, late greeting, apology or late reply)"),
                 (f"{n['no_reply']}", f"questions with no reply in {cfg.get('answer_timeout_s', '?')} s")]
    else:
        lens_all = [length(c) for c in calls]
        tiles = [(f"{peak}", peak_note),
                 (f"{statistics.median(lens_all):.0f} s", f"median call length (the plan was {planned:.0f} s)" if planned else "median call length"),
                 ("0", "questions that got a reply")]
    if refused:
        tiles.insert(1, (f"{len(refused)}", "calls that the agent refused (close code 1013)"))
    if early_ended:
        tiles.insert(1, (f"{len(early_calls)} of {len(calls)}", f"calls that the agent ended before {planned:.0f} s"))
    for big, small in tiles:
        h.append(f'<div class="card stat"><b>{esc(big)}</b><span>{esc(small)}</span></div>')
    h.append('</div>')

    ac = audio_check(run)
    if ac["asked"]:
        rows_ = [("Questions that the caller started to ask", f'{ac["asked"]}'),
                 ("Questions with caller speech in the recording", f'{ac["spoken"]} of {ac["asked"]}' if ac["spoken"] is not None else "no recordings in this run"),
                 ("Questions for which the agent returned text", f'{ac["heard"]} of {ac["asked"]}'),
                 ("Of these, text that has a key word of the question",
                  f'{ac["match"]} of {ac["judgeable"]}' if ac["judgeable"] else "not checked (the key word check works for Latin script only, not for Hindi)")]
        h.append(H2("Did the caller speak, and did the agent hear it?") + '<div class="card"><table>'
                 + "".join(f'<tr><td>{esc(a_)}</td><td class="n"><b>{esc(b_)}</b></td></tr>' for a_, b_ in rows_)
                 + '<tr></tr></table><p class="muted">Caller speech: the left channel of each <code>call.wav</code>, in the 3 s after the question starts. '
                   'Agent text: the text that the agent sends during the call (its own events). The caller does not make this text. '
                   'If the agent returns the text of the question, the agent heard the question.</p></div>')

    h.append(H2("Calls over time, and what happened to the questions") + '<div class="card">' + (legend() if qs else '')
             + timeline_svg(load, qs, T, brk_t, head_c, peak, t_first, t_last, brk_label, plan)
             + '<p class="muted">Top: the number of connected calls at each second. The chart does not count calls that the agent refused. '
               + 'Bottom: the questions asked in each 10-second period. The color shows the result. '
               + ('The dashed line is the load that the settings planned: the callers that join in steps, and the hang-up time of each call. ' if plan else '')
               + (f'The grey area shows the time when all {peak} calls were connected.' if hold >= 2 and not plan else '')
               + ((' The red line shows the first question that the agent did not answer.' if down_fail
                   else ' The red line shows the first moment when the shown number of calls was connected.') if brk_t is not None else '') + '</p></div>')

    h.append(H2("The share of questions answered at each number of simultaneous calls") + '<div class="card">' + (legend() if qs else '')
             + bucket_svg(qs, max(peak, plan[2] if plan else 0), None if qs else "No question was asked in this run.")
             + ('<p class="muted">Solid bars: the number of calls went up or stayed at the peak. Light bars: the number of calls went down. '
                'A light bar that stays red or orange means that the agent did not recover. n is the number of questions in the bar. '
                'A small bar is not reliable.</p></div>' if qs else
                '<p class="muted">No caller asked a question, so there are no bars. The columns go up to the number of calls that the plan reached.</p></div>'))

    h.append(H2("Greeting length for each call") + '<div class="card">'
             + greeting_svg(gs, peak, base, None if refused else (gb["c"] if gb else None), brk_label)
             + '<p class="muted">Each call has the same greeting text. The length of the greeting shows how fast the agent speaks. '
               + ('The green line shows one call alone. It was tested just before this run.' if base else 'There was no baseline run.') + '</p></div>')

    rwin = [w for w in reply_windows(qs, load, T, slow["thr"] if slow else None) if w["n"] >= 5]
    if rwin:
        med = lambda v: f"{statistics.median(v):.1f}" if v else "-"
        p95 = lambda v: f"{pct(v, .95):.1f}" if v else "-"
        h.append(H2("Reply time and the steps of the agent over time") + '<div class="card"><table><tr><th>Period</th><th class="n">Calls connected</th>'
                 '<th class="n">Questions asked</th><th class="n">Answered %</th><th class="n">Reply, median / p95</th>'
                 '<th class="n">Speech-to-text, p95</th><th class="n">Language model, p95</th><th class="n">Text-to-speech, median / p95</th></tr>')
        for w in rwin:
            slow_w = slow and w["slow_share"] >= SLOW_SHARE
            row_style = ' style="background:#fff4e5"' if slow_w else ""
            h.append(f'<tr{row_style}><td>{w["w"]}-{w["w"] + WINDOW_S} s</td><td class="n">{w["load"]}</td><td class="n">{w["asked"]}</td>'
                     f'<td class="n">{show_pct(100 * w["answered"])}</td><td class="n">{med(w["lat"])} / {p95(w["lat"])} s</td>'
                     f'<td class="n">{p95(w["stage"]["server_stt_ms"])} s</td><td class="n">{p95(w["stage"]["server_llm_ms"])} s</td>'
                     f'<td class="n">{med(w["stage"]["server_tts_ms"])} / {p95(w["stage"]["server_tts_ms"])} s</td></tr>')
        h.append('</table><p class="muted">Each row is 20 seconds. Reply: from the end of the question to the first sound of the answer. '
                 'The steps are the times that the agent reports for itself. Shaded rows: 15% or more of the replies were slow.</p></div>')

    if qs:
        h.append(H2("The numbers behind the charts") + '<div class="card"><table><tr><th>Simultaneous calls</th><th>Load</th><th class="n">Asked</th>'
                 '<th class="n">Answered</th><th class="n">Apology</th><th class="n">Late reply</th><th class="n">Not heard</th><th class="n">No reply</th>'
                 '<th class="n">Answered %</th><th class="n">Reply time, median / p95 (answered)</th></tr>')
        for b in range(max(1, math.ceil(peak / 10))):
            for phase, label in (("up", "going up or at peak"), ("down", "going down")):
                rows = [r for r in qs if (r["conc"] - 1) // 10 == b and r["phase"] == phase]
                if not rows:
                    continue
                c = Counter(r["cat"] for r in rows)
                lat = [r["q"]["reply_latency_ms"] / 1000 for r in rows if r["cat"] == "answered" and r["q"].get("reply_latency_ms") is not None and not r["q"].get("early_reply")]
                lt = f"{statistics.median(lat):.1f} / {pct(lat, .95):.1f} s" if lat else "-"
                h.append(f'<tr><td>{b * 10 + 1}-{b * 10 + 10}</td><td>{label}</td><td class="n">{len(rows)}</td><td class="n">{c["answered"]}</td>'
                         f'<td class="n">{c["apology"]}</td><td class="n">{c["late"]}</td><td class="n">{c["not_heard"]}</td><td class="n">{c["no_reply"]}</td>'
                         f'<td class="n">{show_pct(answered_pct(rows))}</td><td class="n">{lt}</td></tr>')
        h.append('</table></div>')
    else:
        # no question got a reply: show how the calls behaved at each load instead
        by = {}
        for (cn, gl, cid), c in zip(greetings(calls, load), [c for c in calls if c.get("connected_wall")]):
            by.setdefault((cn - 1) // 10, []).append((gl, length(c), c))
        h.append(H2("The numbers behind the charts") + '<div class="card"><table><tr><th>Calls connected when the call connected</th>'
                 '<th class="n">Calls</th><th class="n">Greeting, median</th><th class="n">Call length, median</th>'
                 '<th class="n">Call length, shortest to longest</th><th class="n">Ended by the agent</th></tr>')
        for k in sorted(by):
            rows = by[k]
            gl = [r[0] for r in rows if r[0] is not None]
            ll = [r[1] for r in rows]
            h.append(f'<tr><td>{k * 10 + 1}-{k * 10 + 10}</td><td class="n">{len(rows)}</td>'
                     f'<td class="n">{statistics.median(gl):.1f} s</td>' if gl else f'<tr><td>{k * 10 + 1}-{k * 10 + 10}</td><td class="n">{len(rows)}</td><td class="n">-</td>')
            h.append(f'<td class="n">{statistics.median(ll):.1f} s</td><td class="n">{min(ll):.0f} to {max(ll):.0f} s</td>'
                     f'<td class="n">{sum(r[2]["outcome"] == "hung_up" for r in rows)} of {len(rows)}</td></tr>')
        if base:
            h.append(f'<tr><td><i>One call alone (baseline run)</i></td><td class="n">1</td><td class="n">{base:.1f} s</td><td class="n" colspan="3"></td></tr>')
        h.append('</table><p class="muted">The agent ended each call a few seconds after it returned text for the first question. '
                 'The call length follows the greeting length. The result was the same at each load: the agent ended every call.</p></div>')

    h.append(H2('How the calls ended') + '<div class="card"><table><tr><th>Result</th><th class="n">Calls</th><th>Meaning</th><th class="n">Median length</th></tr>')
    meaning = {"completed": "the call ran to the planned hang-up time", "hung_up": "the agent ended the call (normal close)",
               "dropped": "the connection broke or the agent refused the call", "unresponsive": "the caller stopped the call because the agent was silent",
               "connect_failed": "the call did not connect"}
    for k, v in outcome.most_common():
        rs = Counter(c.get("reason") or "" for c in all_calls if c["outcome"] == k).most_common(1)[0][0]
        ln = [c["end_wall"] - c["connected_wall"] for c in all_calls if c["outcome"] == k and c.get("connected_wall")]
        med = f"{statistics.median(ln):.0f} s" if ln else "-"
        h.append(f'<tr><td>{esc(k)}</td><td class="n">{v}</td><td>{esc(meaning.get(k, ""))}' + (f' ({esc(rs)})' if rs else '') + f'</td><td class="n">{med}</td></tr>')
    h.append('</table></div>')

    def ex(title, rows):
        if not rows:
            return ""
        out = [f'<h3 style="font-size:15px;margin:16px 0 6px">{esc(title)}</h3><table><tr><th class="n">Time</th><th class="n">Calls connected</th><th>Call</th>'
               '<th>Question</th><th>The agent heard</th><th>The agent said</th><th>Result</th></tr>']
        for r in rows:
            q = r["q"]
            out.append(f'<tr><td class="n">{r["t"]:.0f} s</td><td class="n">{r["conc"]}</td><td>{esc(r["call"])}</td><td>{esc(q["question"])}</td>'
                       f'<td>{esc((q.get("understood_text") or "")[:70])}</td><td>{esc((q.get("answer_text") or "")[:80])}</td>'
                       f'<td style="color:{COLOR[r["cat"]]}">{esc(LABEL[r["cat"]])}</td></tr>')
        return "".join(out) + '</table>'
    c_star = head_c if head_c else peak + 1
    good = [r for r in up if r["cat"] == "answered" and r["conc"] < c_star][:4]
    bad = [r for r in up if r["cat"] != "answered" and r["conc"] >= c_star]
    bad_pick = sorted({id(r): r for r in (bad[:2] + [r for r in bad if r["cat"] == "not_heard"][:2] + [r for r in bad if r["cat"] == "no_reply"][:2]
                                          + [r for r in bad if r["cat"] == "apology"][:1] + [r for r in bad if r["cat"] == "late"][:1])}.values(), key=lambda r: r["t"])
    after = [r for r in down if r["cat"] != "answered"][:3]

    def early_table():
        if not early_ended:
            return ""
        picks = sorted(early_calls, key=lambda c: c["connected_wall"])
        picks = [picks[i] for i in sorted({0, len(picks) // 4, len(picks) // 2, 3 * len(picks) // 4, len(picks) - 1})]
        out = ['<h3 style="font-size:15px;margin:16px 0 6px">Calls that the agent ended early</h3><table><tr><th>Call</th>'
               '<th class="n">Calls connected</th><th class="n">Call length</th><th>Question</th><th>The agent returned text</th><th>The agent said</th></tr>']
        for c in picks:
            q = next((q for q in c["questions"] if q.get("asked_wall")), None)
            out.append(f'<tr><td>{esc(c["call_id"])}</td><td class="n">{load.at(c["connected_wall"] - t0)}</td><td class="n">{length(c):.1f} s</td>'
                       f'<td>{esc(q["question"] if q else "")}</td><td>{esc((q.get("understood_text") or "")[:70] if q else "")}</td>'
                       f'<td>{esc((q.get("answer_text") or "")[:80] if q else "")}</td></tr>')
        return "".join(out) + '</table>'
    h.append(H2('Sample exchanges') + '<div class="card">' + early_table() + ex(f"Fewer than {c_star} calls connected" if head_c else "The number of calls went up or stayed at the peak", good)
             + ex(f"{c_star} calls or more connected (the number of calls went up or stayed at the peak)", bad_pick)
             + ex("The number of calls went down", after) + '</div>')

    first, mid, last = (calls[0]["call_id"], calls[len(calls) // 2]["call_id"], calls[-1]["call_id"])
    h.append(H2('Files behind this page') + '<div class="card"><p class="muted">The links work when this page is in the run folder.</p><ul>'
             '<li><a href="report.md">report.md</a>: the summary from the test tool. Its "answered" count includes apologies and late replies.</li>'
             '<li><a href="answers.csv">answers.csv</a>: each question, what the agent heard and said, and the times.</li>'
             '<li><a href="calls.jsonl">calls.jsonl</a>: one line for each call.</li>'
             + "".join(f'<li><a href="calls/{esc(c)}/call.wav">calls/{esc(c)}/call.wav</a>: recording (left: caller, right: agent).</li>' for c in (first, mid, last))
             + '</ul></div>')

    h.append(H2('How to read this page') + '<div class="card"><ul>'
             '<li><b>Simultaneous calls.</b> The number of calls that are connected at one moment. The test counts it from the connect time and the hang-up time of each call. '
             'It does not count calls that the agent refused.</li>'
             '<li><b>Load plan.</b> ' + (f'The test starts all {cfg.get("callers", "?")} callers at the same time. ' if cfg.get("ramp_batch", 1) >= cfg.get("callers", 0) > 0
                                          else f'The test adds {cfg.get("ramp_batch", 1)} callers every {step_s:.0f} s, up to {cfg.get("callers", "?")} callers. ') +

             f'Each call ends {cfg.get("call_duration_s", "?")} s after its start. The oldest calls end first. '
             'Each caller waits for the greeting to end, then asks the questions of a script of 100 questions, one after the other.</li>'
             '<li><b>Answered.</b> The agent said that it heard the question. It replied with something that is not an apology. '
             'The test tool does not judge if the answer is correct.</li>'
             '<li><b>Apology.</b> The reply has words such as "sorry", "English only", "did not hear" or "say it again".</li>'
             '<li><b>Late reply.</b> What the agent heard has no key word of the question. The reply is for an earlier question. '
             'These replies increase when the agent falls behind. The test tool counts them as answered, but this page does not.</li>'
             '<li><b>Not heard.</b> The agent spoke after the question, but it did not say that it heard the question. An example is "Are you still there?" or a late greeting.</li>'
             '<li><b>Failure point, from greetings.</b> The number of simultaneous calls that best separates normal greetings from greetings that took 2 times longer than for one call alone (or did not finish). '
             'The test finds the largest gap in the share of slow greetings. Each side has at least 5 calls.</li>'
             f'<li><b>Failure point, from answers.</b> The number that best separates good questions from failed questions while the number of calls went up. Each side has at least {MIN_SIDE} questions. '
             'The page uses it only when 60% or more of the questions below it were answered and 30% or less above it. A failure point is an estimate. It is not an exact limit.</li>'
             f'<li><b>Slow reply.</b> A reply that took more than {SLOW_MIN_S:.0f} s and more than 3 times the normal reply time (the baseline run, or else the start of the test). '
             f'A slow period is 2 periods of {WINDOW_S} s in a row in which {100 * SLOW_SHARE:.0f}% or more of the replies are slow. The page counts a slow reply as answered. It shows it separately.</li>'
             '<li><b>Calls that the agent ended early.</b> The agent closed the call (close code 1000) before 60% of the planned call time. '
             'The page shows this result first when half of the calls or more end this way. The questions that were in progress when the call ended are not counted.</li>'
             '<li><b>Cause.</b> This page shows when the calls failed. It does not show why. Use the server logs of the agent for the time of the run to find the cause.</li>'
             '</ul></div></main></body></html>')
    return "".join(h)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("run", help="a loadtest run folder")
    ap.add_argument("--baseline", help="a run folder with one call, to compare the greeting length")
    ap.add_argument("--out", help="output file (default: proof.html in the run folder)")
    a = ap.parse_args(argv)
    run = load_run(a.run)
    page = build(run, load_run(a.baseline) if a.baseline else None)
    out = Path(a.out).expanduser() if a.out else run["path"] / "proof.html"
    out.write_text(page, encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
