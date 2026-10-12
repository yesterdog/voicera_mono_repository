import { describe, expect, it } from "vitest";
import {
  audioFileName,
  callerLanguageChoices,
  checkLabel,
  eventLabel,
  formatMs,
  headline,
  languageLabel,
  runIsActive,
  verdictMeta,
} from "@/lib/simulator-view";

describe("formatMs", () => {
  it("uses ms below a second and seconds above", () => {
    expect(formatMs(957.4)).toBe("957 ms");
    expect(formatMs(2204.4)).toBe("2.2 s");
    expect(formatMs(1000)).toBe("1.0 s");
    expect(formatMs(0)).toBe("0 ms");
  });
  it("shows a dash when there is no value", () => {
    expect(formatMs(null)).toBe("–");
    expect(formatMs(undefined)).toBe("–");
    expect(formatMs(Number.NaN)).toBe("–");
  });
});

describe("verdictMeta", () => {
  it("covers every verdict", () => {
    expect(verdictMeta("completed", "pass")).toMatchObject({ label: "Passed", tone: "live" });
    expect(verdictMeta("completed", "fail")).toMatchObject({ label: "Failed", tone: "danger" });
    expect(verdictMeta("completed", "warn")).toMatchObject({ label: "Warning", tone: "warn" });
    expect(verdictMeta("completed", "invalid")).toMatchObject({ label: "Invalid test", tone: "draft" });
    expect(verdictMeta("completed", "unverified")).toMatchObject({ label: "Unverified", tone: "warn" });
  });
  it("shows the run state when there is no verdict yet", () => {
    expect(verdictMeta("queued", null)).toMatchObject({ label: "Queued", tone: "neutral" });
    expect(verdictMeta("running", null)).toMatchObject({ label: "Running", tone: "accent" });
    expect(verdictMeta("failed", null)).toMatchObject({ label: "Run failed", tone: "danger" });
  });
  it("a run that errored beats any stale verdict", () => {
    expect(verdictMeta("failed", "pass").label).toBe("Run failed");
  });
  it("unknown verdicts degrade gracefully", () => {
    expect(verdictMeta("completed", "mystery").label).toBe("mystery");
    expect(verdictMeta("completed", null).label).toBe("No verdict");
  });
});

describe("runIsActive", () => {
  it("is true only while queued or running", () => {
    expect(runIsActive("queued")).toBe(true);
    expect(runIsActive("running")).toBe(true);
    expect(runIsActive("completed")).toBe(false);
    expect(runIsActive("failed")).toBe(false);
  });
});

describe("languageLabel", () => {
  it("names the supported languages", () => {
    expect(languageLabel("hi")).toBe("Hindi");
    expect(languageLabel("mr")).toBe("Marathi");
    expect(languageLabel("xx")).toBe("xx");
  });
});

describe("checkLabel", () => {
  it("explains each proof check in plain words", () => {
    expect(checkLabel("speaking_at_fire")).toMatch(/speaking when the caller started/i);
    expect(checkLabel("audio_stopped")).toMatch(/audio stopped/i);
    expect(checkLabel("bot_signal")).toMatch(/signalled/i);
    expect(checkLabel("content_addressed")).toMatch(/reply/i);
    expect(checkLabel("not_interrupted")).toMatch(/kept (talking|going)/i);
    expect(checkLabel("something_else")).toBe("something else");
  });
});

describe("headline", () => {
  const base = { status: "completed", kind: "barge_in", error: null, failure_reason: null } as const;

  it("barge-in pass states the numbers", () => {
    expect(
      headline({ ...base, verdict_status: "pass", stop_latency_ms: 957.4, signal_latency_ms: 855.3, reply_started: true }),
    ).toBe("The agent stopped 957 ms after the caller started talking, then replied.");
  });
  it("barge-in pass without a reply says so", () => {
    expect(
      headline({ ...base, verdict_status: "pass", stop_latency_ms: 2204, signal_latency_ms: 2074, reply_started: false }),
    ).toBe("The agent stopped 2.2 s after the caller started talking, but did not reply in time.");
  });
  it("failures say what went wrong", () => {
    expect(headline({ ...base, verdict_status: "fail", failure_reason: "did_not_stop" })).toBe(
      "The agent kept talking over the caller.",
    );
    expect(headline({ ...base, verdict_status: "fail", failure_reason: "no_bot_signal" })).toMatch(/never signalled/);
    expect(headline({ ...base, verdict_status: "fail", failure_reason: "too_slow", stop_latency_ms: 3100 })).toMatch(/3\.1 s/);
    expect(headline({ ...base, verdict_status: "fail", failure_reason: "ignored_content" })).toMatch(/did not address/);
  });
  it("an invalid test explains why nothing was tested", () => {
    expect(headline({ ...base, verdict_status: "invalid", failure_reason: "not_speaking" })).toMatch(/not speaking/);
  });
  it("backchannel outcomes", () => {
    const bc = { ...base, kind: "backchannel" } as const;
    expect(headline({ ...bc, verdict_status: "pass" })).toBe(
      "The agent kept talking through a short acknowledgement, as it should.",
    );
    expect(headline({ ...bc, verdict_status: "fail", failure_reason: "wrongly_interrupted" })).toBe(
      "The agent stopped for a short acknowledgement it should have ignored.",
    );
  });
  it("run states and errors", () => {
    expect(headline({ ...base, status: "queued", verdict_status: null })).toMatch(/waiting/i);
    expect(headline({ ...base, status: "running", verdict_status: null })).toMatch(/in progress/i);
    expect(headline({ ...base, status: "failed", verdict_status: null, error: "pipeline 1011" })).toBe("pipeline 1011");
    expect(headline({ ...base, status: "failed", verdict_status: null, error: null })).toBe("The run failed.");
  });
});

describe("eventLabel", () => {
  it("names the telemetry events in plain words", () => {
    expect(eventLabel("bot_started_speaking")).toBe("Agent starts speaking");
    expect(eventLabel("bot_stopped_speaking")).toBe("Agent stops speaking");
    expect(eventLabel("barge_in_fired")).toBe("Caller starts talking");
    expect(eventLabel("interruption")).toBe("Agent interrupts itself");
    expect(eventLabel("clear_received")).toBe("Line cut (clearAudio)");
    expect(eventLabel("user_transcript")).toBe("Agent understood the caller");
  });
  it("falls back to readable text for events it does not know", () => {
    expect(eventLabel("some_new_event")).toBe("some new event");
  });
});

describe("steered runs", () => {
  it("explains a call where nothing was interrupted", () => {
    expect(
      headline({
        status: "completed", kind: "steered", verdict_status: "unverified",
        failure_reason: "no_interruption", error: null,
      }),
    ).toBe("You did not interrupt the agent, so there was nothing to verify.");
  });
  it("labels what a person does", () => {
    expect(eventLabel("human_say")).toBe("Caller says a line you typed");
    expect(checkLabel("interruption_made")).toBe("The caller interrupted the agent");
  });
});


describe("audioFileName", () => {
  const run = { agent_name: "Simulator Hindi EMI", created_at: "2026-10-12T15:29:07.123456Z" };
  it("names the file after the agent, the start of the call and the track", () => {
    expect(audioFileName(run, "mixed")).toBe("simulator-simulator-hindi-emi-20261012-152907-call.wav");
    expect(audioFileName(run, "bot")).toBe("simulator-simulator-hindi-emi-20261012-152907-agent.wav");
    expect(audioFileName(run, "testbot")).toBe("simulator-simulator-hindi-emi-20261012-152907-caller.wav");
  });
  it("keeps letters of any script and drops anything a file system dislikes", () => {
    expect(audioFileName({ ...run, agent_name: "शिकायत / Intake: #1" }, "mixed")).toBe(
      "simulator-शिकायत-intake-1-20261012-152907-call.wav",
    );
  });
  it("falls back when the name has nothing usable", () => {
    expect(audioFileName({ ...run, agent_name: "///" }, "mixed")).toBe("simulator-agent-20261012-152907-call.wav");
  });
  it("copes with a timestamp it cannot read", () => {
    expect(audioFileName({ ...run, created_at: "nonsense" }, "mixed")).toBe("simulator-simulator-hindi-emi-call.wav");
  });
});


describe("callerLanguageChoices", () => {
  const supported = ["hi", "mr"];
  it("offers the languages the agent is configured for, primary first", () => {
    const c = callerLanguageChoices({ primary: "mr", secondary: ["hi"] }, supported);
    expect(c.options).toEqual([
      { code: "mr", label: "Marathi", supported: true },
      { code: "hi", label: "Hindi", supported: true },
    ]);
    expect(c.defaultCode).toBe("mr");
  });

  it("does not offer a language the agent has not been given", () => {
    const c = callerLanguageChoices({ primary: "hi", secondary: [] }, supported);
    expect(c.options.map((o) => o.code)).toEqual(["hi"]);
  });

  it("shows a language the simulator cannot speak yet, but does not allow it", () => {
    const c = callerLanguageChoices({ primary: "en", secondary: ["hi", "ta"] }, supported);
    expect(c.options).toEqual([
      { code: "en", label: "English", supported: false },
      { code: "hi", label: "Hindi", supported: true },
      { code: "ta", label: "Tamil", supported: false },
    ]);
    expect(c.defaultCode).toBe("hi");
  });

  it("has no default when the agent has nothing the simulator can speak", () => {
    expect(callerLanguageChoices({ primary: "en", secondary: [] }, supported).defaultCode).toBeNull();
  });

  it("ignores repeats and empty codes", () => {
    const c = callerLanguageChoices({ primary: "hi", secondary: ["hi", "", "mr", "mr"] }, supported);
    expect(c.options.map((o) => o.code)).toEqual(["hi", "mr"]);
  });

  it("falls back to what the simulator speaks when the agent's languages are unknown", () => {
    expect(callerLanguageChoices(undefined, supported).options.map((o) => o.code)).toEqual(["hi", "mr"]);
    expect(callerLanguageChoices({ primary: "", secondary: [] }, supported).defaultCode).toBe("hi");
  });
});
