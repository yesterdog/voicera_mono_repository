import { describe, expect, it } from "vitest";
import {
  formatTimestamp,
  toCsv,
  toJson,
  toText,
  type ExportRun,
} from "@/lib/simulator-export";
import type { ConversationLine } from "@/lib/simulator-timeline";

const run: ExportRun = {
  run_id: "r1",
  agent_name: "Simulator Hindi EMI",
  language: "hi",
  created_at: "2026-10-12T15:29:07.123456Z",
  tests: ["barge_in"],
  plan: { version: 1, call: { language: "hi", length_s: 300 }, behaviours: {} },
  results: [{ test: "barge_in", source: "auto", status: "pass", failure_reason: null }],
};

const lines: ConversationLine[] = [
  { speaker: "agent", t_ms: 500, text: "नमस्ते, मैं Voicera से बोल रही हूँ।" },
  { speaker: "caller", t_ms: 3400, text: "रुकिए, मुझे कुछ पूछना है।", kind: "barge_in", source: "auto",
    heard: "रुकिए, मुझे कुछ पूछना है।", languages: ["hi"] },
  { speaker: "agent", t_ms: 7700, text: null },
  { speaker: "caller", t_ms: 9000, text: "मेरी EMI की due date क्या है?", kind: "interrupt", source: "human",
    heard: null, languages: ["hi", "en"] },
];

describe("formatTimestamp", () => {
  it("is minutes, seconds and tenths", () => {
    expect(formatTimestamp(0)).toBe("0:00.0");
    expect(formatTimestamp(3400)).toBe("0:03.4");
    expect(formatTimestamp(65432)).toBe("1:05.4");
    expect(formatTimestamp(3600000)).toBe("60:00.0");
    expect(formatTimestamp(-5)).toBe("0:00.0");
  });
});

describe("toText", () => {
  const text = toText(run, lines);
  it("starts with what the call was", () => {
    expect(text.split("\n").slice(0, 5)).toEqual([
      "Simulator call transcript",
      "Agent: Simulator Hindi EMI",
      "Language: Hindi",
      "Started: 2026-10-12T15:29:07Z",
      "",
    ]);
  });
  it("has one line per turn with its time and speaker", () => {
    expect(text).toContain("[0:00.5] Agent: नमस्ते, मैं Voicera से बोल रही हूँ।");
    expect(text).toContain("[0:03.4] Caller (barge-in test): रुकिए, मुझे कुछ पूछना है।");
    expect(text).toContain("[0:09.0] Caller (you, barging in): मेरी EMI की due date क्या है?");
  });
  it("shows what the agent understood under a caller line, when it is known", () => {
    expect(text).toContain("    Agent understood: रुकिए, मुझे कुछ पूछना है।");
    expect(text.match(/Agent understood/g)).toHaveLength(1);
  });
  it("says so when a turn has no text", () => {
    expect(text).toContain("[0:07.7] Agent: (transcript not available)");
  });
  it("ends with a newline and keeps the turns in order", () => {
    expect(text.endsWith("\n")).toBe(true);
    expect(text.indexOf("[0:00.5]")).toBeLessThan(text.indexOf("[0:03.4]"));
  });
});

describe("toCsv", () => {
  const csv = toCsv(lines);
  it("starts with a byte-order mark so a spreadsheet reads Hindi correctly, then the header", () => {
    expect(csv.startsWith("﻿time_s,speaker,kind,text,agent_understood,languages\r\n")).toBe(true);
  });
  it("has one row per turn", () => {
    const rows = csv.replace("﻿", "").trimEnd().split("\r\n");
    expect(rows).toHaveLength(5);
    expect(rows[1]).toBe('0.5,agent,,"नमस्ते, मैं Voicera से बोल रही हूँ।",,');
    expect(rows[2]).toBe('3.4,caller,barge_in,"रुकिए, मुझे कुछ पूछना है।","रुकिए, मुझे कुछ पूछना है।",hi');
  });
  it("quotes values with commas, quotes or line breaks", () => {
    const tricky = toCsv([{ speaker: "agent", t_ms: 0, text: 'He said "hi"\nthen, left' }]);
    expect(tricky).toContain('"He said ""hi""\nthen, left"');
  });
  it("lists the languages of a mixed line", () => {
    expect(csv).toContain("hi+en");
  });
});

describe("toJson", () => {
  const data = JSON.parse(toJson(run, lines));
  it("carries the run, every turn and the results", () => {
    expect(data.run).toEqual({
      run_id: "r1", agent: "Simulator Hindi EMI", language: "hi",
      started_at: "2026-10-12T15:29:07.123456Z", tests: ["barge_in"], plan: run.plan,
    });
    expect(data.lines).toHaveLength(4);
    expect(data.lines[1]).toEqual({
      t_ms: 3400, speaker: "caller", kind: "barge_in", source: "auto", text: "रुकिए, मुझे कुछ पूछना है।",
      agent_understood: "रुकिए, मुझे कुछ पूछना है।", languages: ["hi"],
    });
    expect(data.lines[0]).toEqual({
      t_ms: 500, speaker: "agent", kind: null, source: null, text: "नमस्ते, मैं Voicera से बोल रही हूँ।",
      agent_understood: null, languages: [],
    });
    expect(data.results).toEqual([{ test: "barge_in", source: "auto", status: "pass", failure_reason: null }]);
  });
  it("keeps Hindi readable rather than escaping it", () => {
    expect(toJson(run, lines)).toContain("नमस्ते");
  });
});
