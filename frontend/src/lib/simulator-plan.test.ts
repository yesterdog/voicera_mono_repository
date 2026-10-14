import { describe, expect, it } from "vitest";
import {
  draftProblems,
  armCommand,
  draftToPlan,
  liveBehaviours,
  emptyDraft,
  planForRun,
  setTestOn,
  setValue,
  type Catalogue,
} from "@/lib/simulator-plan";

const catalogue: Catalogue = {
  version: 1,
  call: {
    languages: ["hi", "mr", "en"],
    length_s: { default: 300, min: 30, max: 1800, options: [60, 300, 1800] },
  },
  tests: [
    {
      id: "barge_in",
      live: true,
      label: "Barge-in",
      description: "The caller interrupts.",
      settings: [
        { key: "after_ms", label: "After", type: "milliseconds", default: 2500, min: 500, max: 60000 },
        { key: "text", label: "Words", type: "text", default: null, optional: true, max_length: 300 },
      ],
    },
    {
      id: "follow_up",
      live: true,
      label: "Follow-up questions",
      description: "The caller asks more after an answer.",
      settings: [
        {
          key: "questions", label: "Questions", type: "lines", default: [], optional: true, max_items: 5, max_length: 300,
        },
      ],
    },
    { id: "backchannel", live: false, label: "Backchannel", description: "A short yes.", settings: [] },
  ],
};

describe("emptyDraft", () => {
  it("is a smooth call: nothing ticked, defaults in place", () => {
    const d = emptyDraft(catalogue, "hi");
    expect(d.language).toBe("hi");
    expect(d.lengthS).toBe(300);
    expect(d.tests.barge_in).toEqual({ on: false, values: { after_ms: "2.5", text: "" } });
    expect(d.tests.backchannel).toEqual({ on: false, values: {} });
  });
});

describe("draftToPlan", () => {
  it("a smooth call has no behaviours", () => {
    expect(draftToPlan(emptyDraft(catalogue, "hi"), catalogue)).toEqual({
      version: 1,
      call: { language: "hi", length_s: 300 },
      behaviours: {},
    });
  });

  it("a bare tick sends the defaults, with seconds turned into milliseconds", () => {
    const d = setTestOn(emptyDraft(catalogue, "mr"), "barge_in", true);
    expect(draftToPlan(d, catalogue).behaviours).toEqual({ barge_in: { on: true, after_ms: 2500 } });
  });

  it("sends the settings the person changed, and only for ticked tests", () => {
    let d = emptyDraft(catalogue, "hi");
    d = setTestOn(d, "barge_in", true);
    d = setValue(d, "barge_in", "after_ms", "4");
    d = setValue(d, "barge_in", "text", "  फ़ीस कितनी है?  ");
    d = setTestOn(d, "backchannel", true);
    expect(draftToPlan(d, catalogue).behaviours).toEqual({
      barge_in: { on: true, after_ms: 4000, text: "फ़ीस कितनी है?" },
      backchannel: { on: true },
    });
    d = setTestOn(d, "barge_in", false);
    expect(draftToPlan(d, catalogue).behaviours).toEqual({ backchannel: { on: true } });
  });

  it("carries the call's language and length", () => {
    const d = { ...emptyDraft(catalogue, "en"), lengthS: 600 };
    expect(draftToPlan(d, catalogue).call).toEqual({ language: "en", length_s: 600 });
  });

  it("rounds fractional seconds to whole milliseconds", () => {
    const d = setValue(setTestOn(emptyDraft(catalogue, "hi"), "barge_in", true), "barge_in", "after_ms", "1.2345");
    expect(draftToPlan(d, catalogue).behaviours.barge_in).toEqual({ on: true, after_ms: 1235 });
  });

  it("does not change the draft it was given", () => {
    const d = emptyDraft(catalogue, "hi");
    const before = JSON.stringify(d);
    setValue(setTestOn(d, "barge_in", true), "barge_in", "after_ms", "9");
    expect(JSON.stringify(d)).toBe(before);
  });
});

describe("draftProblems", () => {
  it("has none for a draft the API will accept", () => {
    expect(draftProblems(setTestOn(emptyDraft(catalogue, "hi"), "barge_in", true), catalogue)).toEqual({});
  });

  it("flags a number outside the range, or not a number, for a ticked test", () => {
    const base = setTestOn(emptyDraft(catalogue, "hi"), "barge_in", true);
    expect(draftProblems(setValue(base, "barge_in", "after_ms", "0.1"), catalogue)["barge_in.after_ms"]).toMatch(
      /0\.5.*60/,
    );
    expect(draftProblems(setValue(base, "barge_in", "after_ms", "100"), catalogue)["barge_in.after_ms"]).toBeDefined();
    expect(draftProblems(setValue(base, "barge_in", "after_ms", "abc"), catalogue)["barge_in.after_ms"]).toBeDefined();
    expect(draftProblems(setValue(base, "barge_in", "after_ms", ""), catalogue)["barge_in.after_ms"]).toBeDefined();
  });

  it("flags text that is too long", () => {
    const d = setValue(setTestOn(emptyDraft(catalogue, "hi"), "barge_in", true), "barge_in", "text", "x".repeat(301));
    expect(draftProblems(d, catalogue)["barge_in.text"]).toMatch(/300/);
  });

  it("ignores settings of tests that are not ticked", () => {
    const d = setValue(emptyDraft(catalogue, "hi"), "barge_in", "after_ms", "abc");
    expect(draftProblems(d, catalogue)).toEqual({});
  });
});


describe("planForRun", () => {
  const stored = { version: 1, call: { language: "mr", length_s: 120 }, behaviours: { barge_in: { on: true } } };

  it("uses the plan the run was made with", () => {
    expect(planForRun({ plan: stored, language: "hi", kind: "call", max_duration_s: 120 })).toBe(stored);
  });

  it("rebuilds the plan of a run from before plans from its scenario", () => {
    expect(planForRun({ plan: null, language: "hi", kind: "barge_in", max_duration_s: null })).toEqual({
      version: 1, call: { language: "hi", length_s: 300 }, behaviours: { barge_in: { on: true } },
    });
    expect(planForRun({ plan: null, language: "mr", kind: "backchannel", max_duration_s: null }).behaviours).toEqual({
      backchannel: { on: true },
    });
    expect(planForRun({ plan: null, language: "hi", kind: "steered", max_duration_s: 90 })).toEqual({
      version: 1, call: { language: "hi", length_s: 90 }, behaviours: {},
    });
  });
});


describe("behaviours switched on during a call", () => {
  it("offers only the behaviours that can be switched on during a call", () => {
    expect(liveBehaviours(catalogue).map((t) => t.id)).toEqual(["barge_in", "follow_up"]);
  });

  it("builds the command that switches a behaviour on, with the settings shown", () => {
    let d = emptyDraft(catalogue, "hi");
    d = setValue(d, "barge_in", "after_ms", "4");
    d = setValue(d, "barge_in", "text", "  फ़ीस कितनी है?  ");
    expect(armCommand(d, catalogue, "barge_in", true)).toEqual({
      type: "barge_in", on: true, after_ms: 4000, text: "फ़ीस कितनी है?",
    });
  });

  it("leaves out empty words, and a bare tick sends the defaults", () => {
    expect(armCommand(emptyDraft(catalogue, "hi"), catalogue, "barge_in", true)).toEqual({
      type: "barge_in", on: true, after_ms: 2500,
    });
  });

  it("switching off sends no settings", () => {
    expect(armCommand(emptyDraft(catalogue, "hi"), catalogue, "barge_in", false)).toEqual({
      type: "barge_in", on: false,
    });
  });

  it("refuses to build a command for something that is not a live behaviour", () => {
    expect(() => armCommand(emptyDraft(catalogue, "hi"), catalogue, "backchannel", true)).toThrow();
  });
});


describe("follow-up questions", () => {
  const ticked = (text: string) => setValue(setTestOn(emptyDraft(catalogue, "hi"), "follow_up", true), "follow_up", "questions", text);

  it("starts with no questions, which means one general question", () => {
    expect(emptyDraft(catalogue, "hi").tests.follow_up).toEqual({ on: false, values: { questions: "" } });
    expect(draftToPlan(ticked(""), catalogue).behaviours).toEqual({ follow_up: { on: true } });
  });

  it("sends the questions typed one per line, trimmed, without the empty lines", () => {
    expect(draftToPlan(ticked("  फ़ीस कितनी है?  \n\n कब तक?\n"), catalogue).behaviours).toEqual({
      follow_up: { on: true, questions: ["फ़ीस कितनी है?", "कब तक?"] },
    });
  });

  it("says when there are too many questions or one is too long", () => {
    expect(draftProblems(ticked("1\n2\n3\n4\n5"), catalogue)).toEqual({});
    expect(draftProblems(ticked("1\n2\n3\n4\n5\n6"), catalogue)["follow_up.questions"]).toMatch(/5/);
    expect(draftProblems(ticked("x".repeat(301)), catalogue)["follow_up.questions"]).toMatch(/300/);
  });

  it("does not check the questions of a test that is not ticked", () => {
    const d = setValue(emptyDraft(catalogue, "hi"), "follow_up", "questions", "1\n2\n3\n4\n5\n6");
    expect(draftProblems(d, catalogue)).toEqual({});
  });

  it("builds the command that switches the questions on or off during a call", () => {
    expect(armCommand(ticked("फ़ीस?\nकब?"), catalogue, "follow_up", true)).toEqual({
      type: "follow_up", on: true, questions: ["फ़ीस?", "कब?"],
    });
    expect(armCommand(ticked(""), catalogue, "follow_up", true)).toEqual({ type: "follow_up", on: true });
    expect(armCommand(ticked("फ़ीस?"), catalogue, "follow_up", false)).toEqual({ type: "follow_up", on: false });
  });
});
