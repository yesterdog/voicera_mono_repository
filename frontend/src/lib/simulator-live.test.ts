import { describe, expect, it } from "vitest";
import {
  applyLive,
  canExtend,
  DEFAULT_LENGTH_S,
  emptyLive,
  endedLabel,
  EXTENSIONS,
  formatClock,
  isRunningLow,
  LENGTH_OPTIONS_S,
  lengthLabel,
  MAX_CALL_S,
  MAX_SAY_CHARS,
  sayProblem,
  timeLeft,
  type LiveWire,
} from "@/lib/simulator-live";

const start = (t: number): LiveWire => ({ type: "event", t_ms: t, source: "bot", name: "bot_started_speaking" });
const stop = (t: number): LiveWire => ({ type: "event", t_ms: t, source: "bot", name: "bot_stopped_speaking" });
const said = (t: number, text: string): LiveWire => ({ type: "transcript", t_ms: t, role: "assistant", content: text });
const injected = (
  t: number, kind: "say" | "interrupt", text: string, speaking = true, languages: string[] = ["hi"],
): LiveWire => ({ type: "injected", kind, text, t_ms: t, agent_speaking: speaking, languages, source: "human" });

describe("applyLive", () => {
  it("starts empty", () => {
    expect(emptyLive).toEqual({
      lines: [], agentSpeaking: false, started: false, ended: null, notice: null, time: null,
      armed: { barge_in: null, respond: true, follow_up: null }, results: [],
    });
  });

  it("tracks whether the agent is speaking", () => {
    let s = applyLive(emptyLive, [{ type: "started" }, start(100)]);
    expect(s.started).toBe(true);
    expect(s.agentSpeaking).toBe(true);
    s = applyLive(s, [stop(900)]);
    expect(s.agentSpeaking).toBe(false);
  });

  it("shows an agent turn as soon as it starts and fills in the text when it ends", () => {
    let s = applyLive(emptyLive, [start(100)]);
    expect(s.lines).toEqual([{ speaker: "agent", t_ms: 100, text: null }]);
    s = applyLive(s, [stop(900), said(950, "नमस्ते")]);
    expect(s.lines).toEqual([{ speaker: "agent", t_ms: 100, text: "नमस्ते" }]);
  });

  it("pairs agent transcripts with turns in order", () => {
    const s = applyLive(emptyLive, [start(100), stop(500), said(520, "एक"), start(3000), stop(3500), said(3520, "दो")]);
    expect(s.lines.map((l) => l.text)).toEqual(["एक", "दो"]);
  });

  it("shows what the person made the caller say", () => {
    const s = applyLive(emptyLive, [start(100), injected(1200, "interrupt", "रुकिए")]);
    expect(s.lines[1]).toEqual({
      speaker: "caller", t_ms: 1200, text: "रुकिए", kind: "interrupt", agentSpeaking: true, heard: null,
      languages: ["hi"], source: "human",
    });
  });

  it("keeps the languages a mixed line used", () => {
    const s = applyLive(emptyLive, [injected(10, "say", "मुझे EMI बताइए", false, ["hi", "en"])]);
    expect(s.lines[0].languages).toEqual(["hi", "en"]);
  });

  it("shows what the agent understood next to the caller line it answers", () => {
    const s = applyLive(emptyLive, [
      injected(1200, "say", "आपका नाम?", false),
      { type: "event", t_ms: 2100, source: "bot", name: "user_transcript", text: "आपका नाम" },
    ]);
    expect(s.lines[0].heard).toBe("आपका नाम");
  });

  it("does not attach an understood line to a caller line that has not been spoken yet", () => {
    const s = applyLive(emptyLive, [
      { type: "event", t_ms: 100, source: "bot", name: "user_transcript", text: "x" },
      injected(1200, "say", "जी", false),
    ]);
    expect(s.lines[0].heard).toBeNull();
  });

  it("keeps lines in time order", () => {
    const s = applyLive(emptyLive, [injected(500, "say", "b", false), start(100)]);
    expect(s.lines.map((l) => l.t_ms)).toEqual([100, 500]);
  });

  it("reports a rejected command and clears it once something goes through", () => {
    let s = applyLive(emptyLive, [{ type: "rejected", reason: "Sarvam said no" }]);
    expect(s.notice).toBe("Sarvam said no");
    s = applyLive(s, [injected(10, "say", "ok", false)]);
    expect(s.notice).toBeNull();
  });

  it("records how the call ended and that the agent is no longer speaking", () => {
    const s = applyLive(applyLive(emptyLive, [start(1)]), [{ type: "ended", reason: "idle" }]);
    expect(s.ended).toBe("idle");
    expect(s.agentSpeaking).toBe(false);
  });

  it("ignores events it does not draw and unreadable ones", () => {
    const s = applyLive(emptyLive, [
      { type: "event", t_ms: 1, source: "bot", name: "tts_started" },
      { type: "unreadable" },
    ]);
    expect(s).toEqual(emptyLive);
  });

  it("does not change the state it was given", () => {
    const before = applyLive(emptyLive, [start(100)]);
    const snapshot = JSON.stringify(before);
    applyLive(before, [said(200, "x"), injected(300, "say", "y")]);
    expect(JSON.stringify(before)).toBe(snapshot);
  });
});

describe("endedLabel", () => {
  it("says why a call ended in plain words", () => {
    expect(endedLabel("finished")).toMatch(/ended the call/i);
    expect(endedLabel("idle")).toMatch(/no commands|inactiv|idle/i);
    expect(endedLabel("max_duration")).toBe("The call reached its time limit.");
    expect(endedLabel("hung_up")).toMatch(/agent hung up/i);
    expect(endedLabel("tests_complete")).toBe("The tests finished, so the call ended.");
    expect(endedLabel("something_new")).toBe("The call ended.");
  });
});

describe("sayProblem", () => {
  it("rejects empty and over-long lines before they are sent", () => {
    expect(sayProblem("   ")).toMatch(/type/i);
    expect(sayProblem("x".repeat(MAX_SAY_CHARS + 1))).toMatch(String(MAX_SAY_CHARS));
    expect(sayProblem("x".repeat(MAX_SAY_CHARS))).toBeNull();
    expect(sayProblem("नमस्ते")).toBeNull();
  });
});


describe("call length", () => {
  it("remembers the latest time remaining and when it was received", () => {
    const s = applyLive(emptyLive, [{ type: "time", remaining_s: 120, limit_s: 300 }], 5000);
    expect(s.time).toEqual({ remainingS: 120, limitS: 300, atMs: 5000 });
    const later = applyLive(s, [{ type: "time", remaining_s: 100, limit_s: 300 }], 25000);
    expect(later.time).toEqual({ remainingS: 100, limitS: 300, atMs: 25000 });
  });

  it("keeps the time when other events arrive", () => {
    const s = applyLive(emptyLive, [{ type: "time", remaining_s: 120, limit_s: 300 }], 1000);
    expect(applyLive(s, [{ type: "started" }], 2000).time).toEqual(s.time);
  });

  it("counts down from the moment the figure was received", () => {
    const time = { remainingS: 120, limitS: 300, atMs: 5000 };
    expect(timeLeft(time, 5000)).toBe(120);
    expect(timeLeft(time, 15000)).toBe(110);
    expect(timeLeft(time, 999999)).toBe(0);
    expect(timeLeft(null, 0)).toBeNull();
  });

  it("shows whole seconds as m:ss, rounding up so the last second is not skipped", () => {
    expect(formatClock(272)).toBe("4:32");
    expect(formatClock(0)).toBe("0:00");
    expect(formatClock(0.2)).toBe("0:01");
    expect(formatClock(59.4)).toBe("1:00");
    expect(formatClock(1800)).toBe("30:00");
    expect(formatClock(-3)).toBe("0:00");
  });

  it("warns when little time is left", () => {
    expect(isRunningLow(30)).toBe(true);
    expect(isRunningLow(31)).toBe(false);
    expect(isRunningLow(null)).toBe(false);
  });

  it("offers sensible lengths, with a default among them, within the longest allowed", () => {
    expect(LENGTH_OPTIONS_S).toContain(DEFAULT_LENGTH_S);
    expect(DEFAULT_LENGTH_S).toBe(300);
    expect(Math.max(...LENGTH_OPTIONS_S)).toBe(MAX_CALL_S);
    expect(Math.min(...LENGTH_OPTIONS_S)).toBeGreaterThanOrEqual(30);
    expect(lengthLabel(60)).toBe("1 minute");
    expect(lengthLabel(300)).toBe("5 minutes");
    expect(lengthLabel(30)).toBe("30 seconds");
  });

  it("only offers an extension that keeps the call within the longest allowed", () => {
    expect(EXTENSIONS.map((e) => e.seconds)).toEqual([60, 300]);
    expect(canExtend({ remainingS: 100, limitS: 300, atMs: 0 }, 300)).toBe(true);
    expect(canExtend({ remainingS: 100, limitS: 1600, atMs: 0 }, 300)).toBe(false);
    expect(canExtend({ remainingS: 100, limitS: 1740, atMs: 0 }, 60)).toBe(true);
    expect(canExtend({ remainingS: 100, limitS: 1741, atMs: 0 }, 60)).toBe(false);
    expect(canExtend(null, 60)).toBe(false);
  });
});


describe("behaviours switched on during the call", () => {
  it("knows when the automatic barge-in is armed, with its settings, and when it is switched off", () => {
    let s = applyLive(emptyLive, [{ type: "armed", behaviour: "barge_in", on: true, after_ms: 2500, text: null }]);
    expect(s.armed.barge_in).toEqual({ after_ms: 2500, text: null });
    s = applyLive(s, [{ type: "armed", behaviour: "barge_in", on: true, after_ms: 4000, text: "फ़ीस?" }]);
    expect(s.armed.barge_in).toEqual({ after_ms: 4000, text: "फ़ीस?" });
    s = applyLive(s, [{ type: "armed", behaviour: "barge_in", on: false }]);
    expect(s.armed.barge_in).toBeNull();
  });

  it("collects each result as it is known", () => {
    const result = { test: "barge_in", source: "auto" as const, status: "pass", failure_reason: null, stop_latency_ms: 2100 };
    const s = applyLive(emptyLive, [{ type: "result", result }, { type: "result", result: { ...result, status: "fail" } }]);
    expect(s.results.map((r) => r.status)).toEqual(["pass", "fail"]);
  });

  it("shows a notice from the caller, such as waiting for the agent to speak", () => {
    const s = applyLive(emptyLive, [{ type: "notice", text: "The agent did not start speaking" }]);
    expect(s.notice).toBe("The agent did not start speaking");
  });
});


describe("the caller replying to the agent", () => {
  it("replies by default, and follows the switch the person flips", () => {
    expect(emptyLive.armed.respond).toBe(true);
    let s = applyLive(emptyLive, [{ type: "armed", behaviour: "respond", on: false }]);
    expect(s.armed.respond).toBe(false);
    s = applyLive(s, [{ type: "armed", behaviour: "respond", on: true }]);
    expect(s.armed.respond).toBe(true);
  });

  it("leaves the barge-in alone when only the replies change", () => {
    let s = applyLive(emptyLive, [{ type: "armed", behaviour: "barge_in", on: true, after_ms: 2500, text: null }]);
    s = applyLive(s, [{ type: "armed", behaviour: "respond", on: false }]);
    expect(s.armed.barge_in).toEqual({ after_ms: 2500, text: null });
  });
});


describe("follow-up questions switched on during the call", () => {
  it("knows the questions that are waiting, and when they are switched off", () => {
    let s = applyLive(emptyLive, [{ type: "armed", behaviour: "follow_up", on: true, questions: ["फ़ीस?", "कब?"] }]);
    expect(s.armed.follow_up).toEqual({ questions: ["फ़ीस?", "कब?"] });
    s = applyLive(s, [{ type: "armed", behaviour: "follow_up", on: true, questions: [] }]);
    expect(s.armed.follow_up).toEqual({ questions: [] });          // on, with the general question
    s = applyLive(s, [{ type: "armed", behaviour: "follow_up", on: false }]);
    expect(s.armed.follow_up).toBeNull();
  });

  it("leaves the other behaviours alone", () => {
    let s = applyLive(emptyLive, [{ type: "armed", behaviour: "barge_in", on: true, after_ms: 2500, text: null }]);
    s = applyLive(s, [{ type: "armed", behaviour: "follow_up", on: true, questions: [] }]);
    expect(s.armed.barge_in).toEqual({ after_ms: 2500, text: null });
    expect(s.armed.respond).toBe(true);
  });

  it("shows the question the caller asked as a caller line of its own kind", () => {
    const s = applyLive(emptyLive, [
      { type: "injected", kind: "follow_up", text: "फ़ीस?", t_ms: 900, agent_speaking: false, source: "auto" },
    ]);
    expect(s.lines[0]).toMatchObject({ speaker: "caller", kind: "follow_up", text: "फ़ीस?" });
  });

  it("keeps which question a result is about", () => {
    const result = { test: "follow_up", source: "auto" as const, status: "pass", failure_reason: null, question: "फ़ीस?", index: 0 };
    expect(applyLive(emptyLive, [{ type: "result", result }]).results[0]).toMatchObject({ question: "फ़ीस?", index: 0 });
  });
});
