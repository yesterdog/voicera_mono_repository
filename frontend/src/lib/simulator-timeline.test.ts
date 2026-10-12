import { describe, expect, it } from "vitest";
import {
  activeLineIndex,
  buildConversation,
  clamp,
  labelRows,
  measuredSpan,
  timeToX,
  tickStep,
  timelineMarkers,
  xToTime,
} from "@/lib/simulator-timeline";
import type { SimulatorEvent } from "@/lib/api/simulator";

const ev = (t_ms: number, name: string, extra: Partial<SimulatorEvent> = {}): SimulatorEvent => ({
  t_ms,
  source: name.startsWith("barge") || name.startsWith("testbot") ? "testbot" : "bot",
  name,
  ...extra,
});

describe("geometry", () => {
  it("clamps", () => {
    expect(clamp(5, 0, 3)).toBe(3);
    expect(clamp(-1, 0, 3)).toBe(0);
    expect(clamp(2, 0, 3)).toBe(2);
  });
  it("maps time to x and back", () => {
    expect(timeToX(5000, 10000, 800)).toBe(400);
    expect(xToTime(400, 10000, 800)).toBe(5000);
  });
  it("stays inside the track", () => {
    expect(timeToX(-5, 10000, 800)).toBe(0);
    expect(timeToX(99999, 10000, 800)).toBe(800);
    expect(xToTime(-10, 10000, 800)).toBe(0);
    expect(xToTime(9999, 10000, 800)).toBe(10000);
  });
  it("is safe with a zero-length run or width", () => {
    expect(timeToX(100, 0, 800)).toBe(0);
    expect(xToTime(100, 10000, 0)).toBe(0);
  });
});

describe("timelineMarkers", () => {
  const events = [
    ev(100, "simulator_start"),
    ev(650, "bot_started_speaking"),
    ev(3150, "barge_in_fired"),
    ev(3200, "testbot_audio_start"),
    ev(4770, "testbot_audio_end"),
    ev(5226, "interruption"),
    ev(5357, "clear_received"),
    ev(5357, "bot_stopped_speaking"),
    ev(7491, "bot_started_speaking"),
  ];
  const markers = timelineMarkers(events);
  const byKind = Object.fromEntries(markers.map((m) => [m.kind, m]));

  it("keeps only the moments that tell the story, in time order", () => {
    expect(markers.map((m) => m.kind)).toEqual([
      "agent_starts", "caller_starts", "caller_ends", "agent_reacts", "line_cut", "agent_replies",
    ]);
    expect(markers.map((m) => m.t_ms)).toEqual([...markers.map((m) => m.t_ms)].sort((a, b) => a - b));
  });
  it("labels them for people", () => {
    expect(byKind.caller_starts.label).toBe("Caller starts");
    expect(byKind.agent_reacts.label).toBe("Agent reacts");
    expect(byKind.line_cut.label).toBe("Line cut");
    expect(byKind.agent_replies.label).toBe("Agent replies");
  });
  it("the first bot start is the greeting, not a reply", () => {
    expect(markers.filter((m) => m.kind === "agent_starts")).toHaveLength(1);
    expect(markers.filter((m) => m.kind === "agent_replies")).toHaveLength(1);
  });
  it("copes with a run that never got a reaction", () => {
    const m = timelineMarkers([ev(500, "bot_started_speaking"), ev(3000, "barge_in_fired")]);
    expect(m.map((x) => x.kind)).toEqual(["agent_starts", "caller_starts"]);
  });
  it("copes with no events", () => {
    expect(timelineMarkers([])).toEqual([]);
  });
});

describe("measuredSpan", () => {
  it("runs from the caller starting to the line being cut", () => {
    const span = measuredSpan([ev(3150, "barge_in_fired"), ev(5226, "interruption"), ev(5357, "clear_received")]);
    expect(span).toEqual({ fromMs: 3150, toMs: 5357 });
  });
  it("falls back to the interruption event when no clearAudio arrived", () => {
    expect(measuredSpan([ev(100, "barge_in_fired"), ev(900, "interruption")])).toEqual({ fromMs: 100, toMs: 900 });
  });
  it("uses the measured stop latency so the span agrees with the headline number", () => {
    const events = [ev(3150, "barge_in_fired"), ev(5226, "interruption"), ev(5357, "clear_received")];
    expect(measuredSpan(events, 957.4)).toEqual({ fromMs: 3150, toMs: 4107.4 });
  });
  it("falls back to the events when no latency was measured", () => {
    const events = [ev(3150, "barge_in_fired"), ev(5357, "clear_received")];
    expect(measuredSpan(events, null)).toEqual({ fromMs: 3150, toMs: 5357 });
    expect(measuredSpan(events, undefined)).toEqual({ fromMs: 3150, toMs: 5357 });
  });
  it("shows nothing when there was no fire event, even with a latency", () => {
    expect(measuredSpan([], 500)).toBeNull();
  });
  it("is null without a reaction", () => {
    expect(measuredSpan([ev(100, "barge_in_fired")])).toBeNull();
    expect(measuredSpan([])).toBeNull();
  });
  it("ignores reactions that happened before the caller started", () => {
    expect(measuredSpan([ev(50, "clear_received"), ev(100, "barge_in_fired")])).toBeNull();
  });
});

describe("conversation", () => {
  const events = [
    ev(650, "bot_started_speaking"),
    ev(3150, "barge_in_fired"),
    ev(5226, "user_transcript", { text: "रुकिए। मुझे कुछ पूछना है।" }),
    ev(7491, "bot_started_speaking"),
  ];
  const lines = buildConversation(
    [
      { t_ms: 5357, role: "assistant", content: "नमस्ते, मैं Voicera से बोल रही हूँ।" },
      { t_ms: 9000, role: "user", content: "रुकिए। मुझे कुछ पूछना है।" },
    ],
    { text: "रुकिए, मुझे कुछ पूछना है।", language: "hi", fire_ms: 3150, end_ms: 4770 },
    events,
  );

  it("orders lines by when they were spoken", () => {
    expect(lines.map((l) => l.speaker)).toEqual(["agent", "caller", "agent"]);
    expect(lines.map((l) => l.t_ms)).toEqual([650, 3150, 7491]);
  });
  it("anchors agent turns to when the agent started speaking, not when the turn ended", () => {
    expect(lines[0]).toMatchObject({ speaker: "agent", t_ms: 650, text: "नमस्ते, मैं Voicera से बोल रही हूँ।" });
  });
  it("shows what the caller said and what the agent heard", () => {
    expect(lines[1]).toMatchObject({ speaker: "caller", text: "रुकिए, मुझे कुछ पूछना है।", heard: "रुकिए। मुझे कुछ पूछना है।" });
  });
  it("marks an agent turn whose transcript has not arrived", () => {
    expect(lines[2]).toMatchObject({ speaker: "agent", text: null });
  });
  it("copes with no caller (run failed early)", () => {
    expect(buildConversation([], null, [])).toEqual([]);
  });
});

describe("activeLineIndex", () => {
  const lines = [{ t_ms: 650 }, { t_ms: 3150 }, { t_ms: 7491 }];
  it("is the last line that has started", () => {
    expect(activeLineIndex(lines, 0)).toBe(-1);
    expect(activeLineIndex(lines, 650)).toBe(0);
    expect(activeLineIndex(lines, 5000)).toBe(1);
    expect(activeLineIndex(lines, 99999)).toBe(2);
  });
  it("handles an empty list", () => {
    expect(activeLineIndex([], 100)).toBe(-1);
  });
});

describe("tickStep", () => {
  it("picks a readable step with at most 12 ticks", () => {
    expect(tickStep(8000)).toBe(1000);
    expect(tickStep(30000)).toBe(5000);
    expect(tickStep(120000)).toBe(10000);
    for (const d of [1000, 4500, 8111, 25000, 61000, 300000]) {
      expect(d / tickStep(d)).toBeLessThanOrEqual(12);
    }
  });
  it("is safe with no duration", () => {
    expect(tickStep(0)).toBe(1000);
    expect(tickStep(-5)).toBe(1000);
  });
});

describe("labelRows", () => {
  const m = (kind: string, t_ms: number, label = "Label") =>
    ({ kind, label, t_ms }) as unknown as import("@/lib/simulator-timeline").TimelineMarker;

  it("keeps well-separated labels on the first row", () => {
    expect(labelRows([m("a", 0), m("b", 5000), m("c", 10000)], 10000, 1000)).toEqual([0, 0, 0]);
  });
  it("stacks labels that would overlap", () => {
    const rows = labelRows([m("a", 4000), m("b", 4100), m("c", 4200)], 10000, 1000);
    expect(new Set(rows).size).toBe(3);
  });
  it("reuses a row once the earlier label is out of the way", () => {
    expect(labelRows([m("a", 1000), m("b", 1050), m("c", 9000)], 10000, 1000)).toEqual([0, 1, 0]);
  });
  it("never needs more rows than the cap, even for a pile-up", () => {
    const pile = Array.from({ length: 8 }, (_, i) => m(`k${i}`, 5000 + i * 10));
    const rows = labelRows(pile, 10000, 1000, 3);
    expect(Math.max(...rows)).toBeLessThanOrEqual(2);
  });
  it("accounts for longer labels being wider", () => {
    // 80 px apart: enough room for two short labels, not for two long ones
    const narrow = labelRows([m("a", 1000, "Hi"), m("b", 1800, "Hi")], 10000, 1000);
    const wide = labelRows([m("a", 1000, "Agent reacts"), m("b", 1800, "Agent reacts")], 10000, 1000);
    expect(narrow).toEqual([0, 0]);
    expect(wide).toEqual([0, 1]);
  });
  it("copes with no markers and a zero-length run", () => {
    expect(labelRows([], 10000, 1000)).toEqual([]);
    expect(labelRows([m("a", 0)], 0, 1000)).toEqual([0]);
  });
});

describe("buildConversation for a steered call", () => {
  const injections = [
    { kind: "say" as const, text: "आपका नाम?", t_ms: 1000, agent_speaking: false },
    { kind: "interrupt" as const, text: "रुकिए", t_ms: 6000, agent_speaking: true },
  ];
  const events = [
    ev(300, "bot_started_speaking"),
    ev(1800, "user_transcript", { text: "आपका नाम" }),
    ev(6900, "user_transcript", { text: "रुकिए" }),
  ];
  it("uses every line the person made the caller say, in order, with what the agent understood", () => {
    const lines = buildConversation([], { text: "रुकिए", language: "hi", fire_ms: 6000, end_ms: 6300 }, events, injections);
    const callers = lines.filter((l) => l.speaker === "caller");
    expect(callers.map((l) => [l.t_ms, l.text, l.kind, l.heard])).toEqual([
      [1000, "आपका नाम?", "say", "आपका नाम"],
      [6000, "रुकिए", "interrupt", "रुकिए"],
    ]);
  });
  it("carries the languages a mixed line used", () => {
    const mixed = [{ kind: "say" as const, text: "मुझे EMI बताइए", t_ms: 1000, agent_speaking: false, languages: ["hi", "en"] }];
    const lines = buildConversation([], null, [], mixed);
    expect(lines.find((l) => l.speaker === "caller")?.languages).toEqual(["hi", "en"]);
  });
  it("does not draw the single automatic line as well", () => {
    const lines = buildConversation([], { text: "रुकिए", language: "hi", fire_ms: 6000, end_ms: 6300 }, events, injections);
    expect(lines.filter((l) => l.speaker === "caller")).toHaveLength(2);
  });
  it("is unchanged for automatic runs", () => {
    const lines = buildConversation([], { text: "रुकिए", language: "hi", fire_ms: 6000, end_ms: 6300 }, events, []);
    expect(lines.filter((l) => l.speaker === "caller")).toHaveLength(1);
  });
});
