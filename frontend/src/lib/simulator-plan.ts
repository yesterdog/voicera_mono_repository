/** The call plan as the create page edits it, and its conversion to what the API accepts. */

export interface CatalogueField {
  key: string;
  label: string;
  /** ``lines``: several short texts, typed one per line. */
  type: "milliseconds" | "text" | "lines";
  default: number | string | string[] | null;
  min?: number;
  max?: number;
  optional?: boolean;
  max_length?: number;
  /** For ``lines``: how many lines at most. */
  max_items?: number;
  help?: string;
}

export interface CatalogueTest {
  id: string;
  /** Whether it can be switched on during a call. */
  live: boolean;
  label: string;
  description: string;
  settings: CatalogueField[];
}

export interface Catalogue {
  version: number;
  call: {
    languages: string[];
    length_s: { default: number; min: number; max: number; options: number[] };
  };
  tests: CatalogueTest[];
}

export interface TestDraft {
  on: boolean;
  /** What each input shows: seconds for a time, as text for the rest. */
  values: Record<string, string>;
}

export interface PlanDraft {
  language: string;
  lengthS: number;
  tests: Record<string, TestDraft>;
}

export interface WirePlan {
  version: number;
  call: { language: string; length_s: number };
  behaviours: Record<string, Record<string, unknown>>;
}

function initial(field: CatalogueField): string {
  if (field.default === null || field.default === undefined) return "";
  if (Array.isArray(field.default)) return field.default.join("\n");
  return field.type === "milliseconds" ? String(Number(field.default) / 1000) : String(field.default);
}

/** The non-empty, trimmed lines of a text box. */
function linesOf(text: string): string[] {
  return text.split("\n").map((line) => line.trim()).filter((line) => line !== "");
}

/** A smooth call: nothing ticked, every setting at its default. */
export function emptyDraft(catalogue: Catalogue, language: string): PlanDraft {
  const tests: Record<string, TestDraft> = {};
  for (const test of catalogue.tests) {
    tests[test.id] = {
      on: false,
      values: Object.fromEntries(test.settings.map((f) => [f.key, initial(f)])),
    };
  }
  return { language, lengthS: catalogue.call.length_s.default, tests };
}

export function setTestOn(draft: PlanDraft, id: string, on: boolean): PlanDraft {
  return { ...draft, tests: { ...draft.tests, [id]: { ...draft.tests[id], on } } };
}

export function setValue(draft: PlanDraft, id: string, key: string, value: string): PlanDraft {
  const test = draft.tests[id];
  return { ...draft, tests: { ...draft.tests, [id]: { ...test, values: { ...test.values, [key]: value } } } };
}

function parseSeconds(text: string): number | null {
  if (text.trim() === "") return null;
  const n = Number(text);
  return Number.isFinite(n) ? n : null;
}

/** What is wrong with the ticked tests' settings, keyed ``test.setting``; empty if all is well. */
export function draftProblems(draft: PlanDraft, catalogue: Catalogue): Record<string, string> {
  const problems: Record<string, string> = {};
  for (const test of catalogue.tests) {
    const state = draft.tests[test.id];
    if (!state?.on) continue;
    for (const field of test.settings) {
      const value = state.values[field.key] ?? "";
      const where = `${test.id}.${field.key}`;
      if (field.type === "milliseconds") {
        const seconds = parseSeconds(value);
        const low = (field.min ?? 0) / 1000;
        const high = (field.max ?? 0) / 1000;
        if (seconds === null || seconds < low || seconds > high) {
          problems[where] = `Enter a time from ${low} to ${high} seconds.`;
        }
      } else if (field.type === "lines") {
        const lines = linesOf(value);
        if (field.max_items !== undefined && lines.length > field.max_items) {
          problems[where] = `Ask at most ${field.max_items}: put one per line.`;
        } else if (field.max_length !== undefined && lines.some((line) => line.length > field.max_length!)) {
          problems[where] = `Keep each one to ${field.max_length} characters or fewer.`;
        }
      } else if (field.max_length !== undefined && value.trim().length > field.max_length) {
        problems[where] = `Keep it to ${field.max_length} characters or fewer.`;
      }
    }
  }
  return problems;
}

/** The plan the API takes. Unticked tests are left out; empty optional text is left out. */
export function draftToPlan(draft: PlanDraft, catalogue: Catalogue): WirePlan {
  const behaviours: WirePlan["behaviours"] = {};
  for (const test of catalogue.tests) {
    const state = draft.tests[test.id];
    if (!state?.on) continue;
    const block: Record<string, unknown> = { on: true };
    for (const field of test.settings) {
      const value = state.values[field.key] ?? "";
      if (field.type === "milliseconds") {
        const seconds = parseSeconds(value);
        if (seconds !== null) block[field.key] = Math.round(seconds * 1000);
      } else if (field.type === "lines") {
        const lines = linesOf(value);
        if (lines.length > 0) block[field.key] = lines;
      } else if (value.trim() !== "") {
        block[field.key] = value.trim();
      }
    }
    behaviours[test.id] = block;
  }
  return {
    version: catalogue.version,
    call: { language: draft.language, length_s: draft.lengthS },
    behaviours,
  };
}

const LEGACY_BEHAVIOURS: Record<string, string> = { barge_in: "barge_in", backchannel: "backchannel" };

/** The plan to run again: the stored one, or, for a run from before plans, one rebuilt from its scenario. */
export function planForRun(run: {
  plan: WirePlan | null;
  language: string;
  kind: string;
  max_duration_s: number | null;
}): WirePlan {
  if (run.plan) return run.plan;
  const behaviour = LEGACY_BEHAVIOURS[run.kind];
  return {
    version: 1,
    call: { language: run.language, length_s: run.max_duration_s ?? 300 },
    behaviours: behaviour ? { [behaviour]: { on: true } } : {},
  };
}

export function liveBehaviours(catalogue: Catalogue): CatalogueTest[] {
  return catalogue.tests.filter((t) => t.live);
}

export interface ArmCommand {
  type: "barge_in" | "follow_up";
  on: boolean;
  after_ms?: number;
  text?: string;
  questions?: string[];
}

/** The command that switches a live behaviour on (with the settings shown) or off. */
export function armCommand(draft: PlanDraft, catalogue: Catalogue, id: string, on: boolean): ArmCommand {
  const test = liveBehaviours(catalogue).find((t) => t.id === id);
  if (!test) throw new Error(`${id} cannot be switched on during a call`);
  const command: ArmCommand = { type: id as ArmCommand["type"], on };
  if (!on) return command;
  const values = draft.tests[id]?.values ?? {};
  for (const field of test.settings) {
    const value = values[field.key] ?? "";
    if (field.type === "milliseconds") {
      const seconds = parseSeconds(value);
      if (seconds !== null) command.after_ms = Math.round(seconds * 1000);
    } else if (field.type === "lines") {
      const lines = linesOf(value);
      if (lines.length > 0) command.questions = lines;
    } else if (value.trim() !== "") {
      command.text = value.trim();
    }
  }
  return command;
}
