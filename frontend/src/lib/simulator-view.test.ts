import { describe, expect, it } from "vitest";
import {
  agentLanguageWarning,
  callerLineLabel,
  audioFileName,
  callerLanguageChoices,
  languageMixLabel,
  overallHeadline,
  resultSummary,
  testLabel,
  testsLabel,
  transcriptFileName,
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
    expect(verdictMeta("completed", null).label).toBe("Completed");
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
  const supported = ["hi", "mr", "en", "ta"];

  it("lists the agent's languages first, primary first, then the other languages the caller can speak", () => {
    const c = callerLanguageChoices({ primary: "mr", secondary: ["hi"] }, supported);
    expect(c.options).toEqual([
      { code: "mr", label: "Marathi", supported: true, agentLanguage: true },
      { code: "hi", label: "Hindi", supported: true, agentLanguage: true },
      { code: "en", label: "English", supported: true, agentLanguage: false },
      { code: "ta", label: "Tamil", supported: true, agentLanguage: false },
    ]);
    expect(c.defaultCode).toBe("mr");
  });

  it("still offers every other language, so an agent can be tested with a caller it was not built for", () => {
    const c = callerLanguageChoices({ primary: "hi", secondary: [] }, supported);
    expect(c.options.map((o) => o.code)).toEqual(["hi", "mr", "en", "ta"]);
    expect(c.options.filter((o) => o.agentLanguage).map((o) => o.code)).toEqual(["hi"]);
  });

  it("shows an agent language the caller cannot speak, but does not allow it", () => {
    const c = callerLanguageChoices({ primary: "or", secondary: ["hi"] }, supported);
    expect(c.options[0]).toEqual({ code: "or", label: "Odia", supported: false, agentLanguage: true });
    expect(c.defaultCode).toBe("hi");
  });

  it("defaults to the first language the caller can speak when the agent has none of them", () => {
    expect(callerLanguageChoices({ primary: "or", secondary: [] }, supported).defaultCode).toBe("hi");
  });

  it("ignores repeats and empty codes", () => {
    const c = callerLanguageChoices({ primary: "hi", secondary: ["hi", "", "mr", "mr"] }, ["hi", "mr"]);
    expect(c.options.map((o) => o.code)).toEqual(["hi", "mr"]);
  });

  it("offers what the caller can speak when the agent's languages are unknown", () => {
    const c = callerLanguageChoices(undefined, supported);
    expect(c.options.map((o) => o.code)).toEqual(["hi", "mr", "en", "ta"]);
    expect(c.options.every((o) => !o.agentLanguage)).toBe(true);
    expect(c.defaultCode).toBe("hi");
  });

  it("has no default only when the caller can speak nothing", () => {
    expect(callerLanguageChoices({ primary: "hi", secondary: [] }, []).defaultCode).toBeNull();
  });
});

describe("agentLanguageWarning", () => {
  const agent = { primary: "hi", secondary: ["mr"] };
  it("is silent for the agent's own languages", () => {
    expect(agentLanguageWarning(agent, "hi")).toBeNull();
    expect(agentLanguageWarning(agent, "mr")).toBeNull();
  });
  it("warns when the caller will speak a language the agent is not configured for", () => {
    expect(agentLanguageWarning(agent, "en")).toBe(
      "This agent is not configured for English, so it may not understand the caller.",
    );
  });
  it("is silent when the agent's languages are unknown", () => {
    expect(agentLanguageWarning(undefined, "en")).toBeNull();
    expect(agentLanguageWarning({ primary: "", secondary: [] }, "en")).toBeNull();
  });
});

describe("languageMixLabel", () => {
  it("names the languages a mixed line used", () => {
    expect(languageMixLabel(["hi", "en"])).toBe("Hindi + English");
    expect(languageMixLabel(["hi", "en", "mr"])).toBe("Hindi + English + Marathi");
  });
  it("says nothing for a single language or no information", () => {
    expect(languageMixLabel(["hi"])).toBeNull();
    expect(languageMixLabel([])).toBeNull();
    expect(languageMixLabel(undefined)).toBeNull();
  });
});


describe("tests and results", () => {
  const pass = { test: "barge_in", status: "pass", failure_reason: null, source: "auto", stop_latency_ms: 2100 };

  it("names the tests", () => {
    expect(testLabel("barge_in")).toBe("Barge-in");
    expect(testLabel("backchannel")).toBe("Backchannel");
    expect(testLabel("manual_barge_in")).toBe("Your barge-in");
    expect(testLabel("follow_up")).toBe("Follow-up questions");
    expect(testLabel("something_new")).toBe("Something new");
  });

  it("lists the tests of a call, or calls it smooth when there are none", () => {
    expect(testsLabel(["backchannel", "barge_in"])).toBe("Backchannel, Barge-in");
    expect(testsLabel([])).toBe("Smooth call");
  });

  it("summarises one result in a sentence", () => {
    expect(resultSummary({ ...pass }, true)).toBe("The agent stopped 2.1 s after the caller started talking, then replied.");
    expect(resultSummary({ ...pass }, false)).toBe(
      "The agent stopped 2.1 s after the caller started talking, but did not reply in time.",
    );
    expect(resultSummary({ test: "backchannel", status: "pass", failure_reason: null, source: "auto" }, true)).toBe(
      "The agent kept talking through a short acknowledgement, as it should.",
    );
    expect(
      resultSummary({ test: "backchannel", status: "fail", failure_reason: "wrongly_interrupted", source: "auto" }, false),
    ).toBe("The agent stopped for a short acknowledgement it should have ignored.");
    expect(resultSummary({ test: "barge_in", status: "fail", failure_reason: "did_not_stop", source: "auto" }, false)).toBe(
      "The agent kept talking over the caller.",
    );
  });

  it("explains a test that did not run", () => {
    expect(
      resultSummary({ test: "barge_in", status: "skipped", failure_reason: "manually_steered", source: "auto" }, false),
    ).toBe("Skipped: you stepped into the call before this test ran.");
    expect(
      resultSummary({ test: "barge_in", status: "skipped", failure_reason: "call_ended", source: "auto" }, false),
    ).toBe("Skipped: the call ended before this test could run.");
  });

  it("says how a whole call went", () => {
    const base = { status: "completed", error: null };
    expect(overallHeadline({ ...base, results: [] })).toBe("The call ran to its end. Nothing was tested.");
    expect(overallHeadline({ ...base, results: [pass] }, true)).toBe(
      "The agent stopped 2.1 s after the caller started talking, then replied.",
    );
    const two = [pass, { test: "backchannel", status: "fail", failure_reason: "wrongly_interrupted", source: "auto" }];
    expect(overallHeadline({ ...base, results: two })).toBe("1 of 2 tests passed. Backchannel failed.");
    expect(overallHeadline({ ...base, results: [pass, { ...pass, test: "backchannel" }] })).toBe("Both tests passed.");
    const skipped = [pass, { test: "backchannel", status: "skipped", failure_reason: "manually_steered", source: "auto" }];
    expect(overallHeadline({ ...base, results: skipped })).toBe("1 of 2 tests passed. 1 was skipped.");
  });

  it("labels each line the caller spoke", () => {
    expect(callerLineLabel({ kind: "barge_in", source: "auto" })).toBe("Caller · barge-in test");
    expect(callerLineLabel({ kind: "backchannel", source: "auto" })).toBe("Caller · acknowledgement test");
    expect(callerLineLabel({ kind: "priming", source: "auto" })).toBe("Caller · asked the agent for more");
    expect(callerLineLabel({ kind: "reply", source: "auto" })).toBe("Caller · replied");
    expect(callerLineLabel({ kind: "say", source: "human" })).toBe("Caller · you");
    expect(callerLineLabel({ kind: "interrupt", source: "human" })).toBe("Caller · you, barging in");
    expect(callerLineLabel({})).toBe("Caller");
  });
});


describe("transcriptFileName", () => {
  const run = { agent_name: "Simulator Hindi EMI", created_at: "2026-10-12T15:29:07.123456Z" };
  it("names the file like the audio, with the format", () => {
    expect(transcriptFileName(run, "txt")).toBe("simulator-simulator-hindi-emi-20261012-152907-transcript.txt");
    expect(transcriptFileName(run, "csv")).toBe("simulator-simulator-hindi-emi-20261012-152907-transcript.csv");
    expect(transcriptFileName(run, "json")).toBe("simulator-simulator-hindi-emi-20261012-152907-transcript.json");
  });
});


describe("follow-up results", () => {
  const follow = { test: "follow_up", source: "auto", status: "pass", failure_reason: null as string | null };

  it("says in a sentence whether the agent answered the question", () => {
    expect(resultSummary(follow)).toBe("The agent answered the follow-up question.");
    expect(resultSummary({ ...follow, status: "fail", failure_reason: "no_reply" })).toBe(
      "The agent did not answer the follow-up question.",
    );
    expect(resultSummary({ ...follow, status: "fail", failure_reason: "hung_up" })).toBe(
      "The agent hung up instead of answering the follow-up question.",
    );
    expect(resultSummary({ ...follow, status: "skipped", failure_reason: "call_ended" })).toBe(
      "Skipped: the call ended before the agent had given an answer to follow up on.",
    );
  });

  it("does not depend on whether a barge-in was replied to", () => {
    expect(resultSummary(follow, false)).toBe("The agent answered the follow-up question.");
  });

  it("names the check that the agent answered", () => {
    expect(checkLabel("agent_replied")).toBe("Agent answered the question");
  });

  it("labels the caller's question", () => {
    expect(callerLineLabel({ kind: "follow_up" })).toBe("Caller · follow-up question");
  });

  it("counts follow-ups in the headline of a call", () => {
    const base = { status: "completed", error: null };
    expect(overallHeadline({ ...base, results: [follow, { ...follow }] })).toBe("Both tests passed.");
    expect(
      overallHeadline({ ...base, results: [follow, { ...follow, status: "fail", failure_reason: "no_reply" }] }),
    ).toBe("1 of 2 tests passed. Follow-up questions failed.");
  });
});
