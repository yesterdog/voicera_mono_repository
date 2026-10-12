import { describe, expect, it } from "vitest";
import {
  applyLive,
  emptyLive,
  endedLabel,
  MAX_SAY_CHARS,
  sayProblem,
  type LiveWire,
} from "@/lib/simulator-live";

const start = (t: number): LiveWire => ({ type: "event", t_ms: t, source: "bot", name: "bot_started_speaking" });
const stop = (t: number): LiveWire => ({ type: "event", t_ms: t, source: "bot", name: "bot_stopped_speaking" });
const said = (t: number, text: string): LiveWire => ({ type: "transcript", t_ms: t, role: "assistant", content: text });
const injected = (t: number, kind: "say" | "interrupt", text: string, speaking = true): LiveWire => ({
  type: "injected", kind, text, t_ms: t, agent_speaking: speaking,
});

describe("applyLive", () => {
  it("starts empty", () => {
    expect(emptyLive).toEqual({
      lines: [], agentSpeaking: false, started: false, ended: null, notice: null,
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
    });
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
    expect(endedLabel("max_duration")).toMatch(/time limit|longest/i);
    expect(endedLabel("hung_up")).toMatch(/agent hung up/i);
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
