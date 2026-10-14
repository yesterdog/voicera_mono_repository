import type { RunStatus, SimulatorRunSummary } from "@/lib/api/simulator";

export type Tone = "neutral" | "accent" | "live" | "draft" | "danger" | "warn";

export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || Number.isNaN(ms)) return "–";
  if (ms >= 1000) return `${(ms / 1000).toFixed(1)} s`;
  return `${Math.round(ms)} ms`;
}

export const LANGUAGES: Record<string, string> = {
  hi: "Hindi", mr: "Marathi", en: "English", ta: "Tamil", te: "Telugu", bn: "Bengali", gu: "Gujarati",
  kn: "Kannada", ml: "Malayalam", pa: "Punjabi", or: "Odia", ur: "Urdu", as: "Assamese",
};

export function languageLabel(code: string): string {
  return LANGUAGES[code] ?? code;
}

export function runIsActive(status: string): boolean {
  return status === "queued" || status === "running";
}

export function verdictMeta(
  status: RunStatus | string,
  verdict: string | null | undefined,
): { label: string; tone: Tone } {
  if (status === "failed") return { label: "Run failed", tone: "danger" };
  if (status === "queued") return { label: "Queued", tone: "neutral" };
  if (status === "running") return { label: "Running", tone: "accent" };
  switch (verdict) {
    case "pass":
      return { label: "Passed", tone: "live" };
    case "fail":
      return { label: "Failed", tone: "danger" };
    case "warn":
      return { label: "Warning", tone: "warn" };
    case "invalid":
      return { label: "Invalid test", tone: "draft" };
    case "unverified":
      return { label: "Unverified", tone: "warn" };
    case null:
    case undefined:
      return { label: "Completed", tone: "neutral" };
    default:
      return { label: verdict, tone: "neutral" };
  }
}

const CHECK_LABELS: Record<string, string> = {
  speaking_at_fire: "Agent was speaking when the caller started",
  audio_stopped: "Agent's audio stopped",
  bot_signal: "Agent signalled the interruption",
  content_addressed: "Agent's reply addressed what the caller said",
  not_interrupted: "Agent kept going through the acknowledgement",
  interruption_made: "The caller interrupted the agent",
  agent_replied: "Agent answered the question",
};

export function checkLabel(name: string): string {
  return CHECK_LABELS[name] ?? name.replace(/_/g, " ");
}

const EVENT_LABELS: Record<string, string> = {
  simulator_start: "Connected to the agent",
  bot_started_speaking: "Agent starts speaking",
  bot_stopped_speaking: "Agent stops speaking",
  tts_started: "Agent speech generation starts",
  tts_stopped: "Agent speech generation ends",
  user_started_speaking: "Agent hears the caller",
  user_stopped_speaking: "Agent decides the caller finished",
  user_transcript: "Agent understood the caller",
  interruption: "Agent interrupts itself",
  clear_received: "Line cut (clearAudio)",
  barge_in_fired: "Caller starts talking",
  human_say: "Caller says a line you typed",
  testbot_audio_start: "Caller audio starts",
  testbot_audio_end: "Caller audio ends",
};

export function eventLabel(name: string): string {
  return EVENT_LABELS[name] ?? name.replace(/_/g, " ");
}

export interface HeadlineInput {
  status: string;
  kind: string;
  verdict_status: string | null;
  failure_reason: string | null;
  error: string | null;
  stop_latency_ms?: number | null;
  signal_latency_ms?: number | null;
  reply_started?: boolean;
}

export interface ResultLike {
  test: string;
  status: string;
  failure_reason: string | null;
  source?: string;
  stop_latency_ms?: number | null;
}

function followUpSummary(status: string, reason: string | null): string {
  if (status === "pass") return "The agent answered the follow-up question.";
  if (status === "skipped") return "Skipped: the call ended before the agent had given an answer to follow up on.";
  if (reason === "hung_up") return "The agent hung up instead of answering the follow-up question.";
  if (reason === "no_reply") return "The agent did not answer the follow-up question.";
  return "The test finished without a clear result.";
}

/** One sentence for one test's result. */
export function resultSummary(result: ResultLike, replyStarted?: boolean): string {
  const { status, failure_reason: reason } = result;
  if (result.test === "follow_up") return followUpSummary(status, reason);
  if (status === "skipped") {
    return reason === "manually_steered"
      ? "Skipped: you stepped into the call before this test ran."
      : "Skipped: the call ended before this test could run.";
  }
  if (result.test === "backchannel") {
    if (status === "pass") return "The agent kept talking through a short acknowledgement, as it should.";
    if (reason === "wrongly_interrupted") return "The agent stopped for a short acknowledgement it should have ignored.";
  }
  if (status === "pass") {
    const stop = result.stop_latency_ms;
    const head =
      stop === null || stop === undefined
        ? "The agent stopped for the caller"
        : `The agent stopped ${formatMs(stop)} after the caller started talking`;
    return replyStarted ? `${head}, then replied.` : `${head}, but did not reply in time.`;
  }
  switch (reason) {
    case "did_not_stop":
      return status === "warn"
        ? "The agent kept talking, which is expected while its greeting protection is on."
        : "The agent kept talking over the caller.";
    case "no_bot_signal":
      return "The agent's audio ended, but it never signalled an interruption, so this is not a real stop.";
    case "too_slow":
      return `The agent did stop, but too slowly (${formatMs(result.stop_latency_ms)}).`;
    case "ignored_content":
      return "The agent stopped, but its reply did not address what the caller said.";
    case "content_unchecked":
      return "The agent stopped, but its reply has not been judged yet.";
    case "no_interruption":
      return "You did not interrupt the agent, so there was nothing to verify.";
    case "not_speaking":
      return "The agent was not speaking when the caller started, so nothing was interrupted.";
    default:
      return "The test finished without a clear result.";
  }
}

/** One sentence that says what happened, for the top of a run made before calls had plans. */
export function headline(run: HeadlineInput): string {
  if (run.status === "failed") return run.error || "The run failed.";
  if (run.status === "queued") return "Waiting for a worker to pick this run up.";
  if (run.status === "running") return "Simulation in progress…";
  return resultSummary(
    {
      test: run.kind === "backchannel" ? "backchannel" : "barge_in",
      status: run.verdict_status ?? "unverified",
      failure_reason: run.failure_reason,
      stop_latency_ms: run.stop_latency_ms,
    },
    run.reply_started,
  );
}

export interface OverallInput {
  status: string;
  error: string | null;
  results: ResultLike[];
}

/** One sentence for a whole call: what it tested and how that went. */
export function overallHeadline(run: OverallInput, replyStarted?: boolean): string {
  if (run.status === "failed") return run.error || "The call failed.";
  if (run.status === "queued") return "Waiting for a worker to pick this call up.";
  if (run.status === "running") return "The call is in progress…";
  const results = run.results;
  if (results.length === 0) return "The call ran to its end. Nothing was tested.";
  if (results.length === 1) return resultSummary(results[0], replyStarted);

  const passed = results.filter((r) => r.status === "pass").length;
  const skipped = results.filter((r) => r.status === "skipped").length;
  if (passed === results.length) return results.length === 2 ? "Both tests passed." : `All ${results.length} tests passed.`;
  if (skipped === results.length) return "None of the tests ran.";

  const names = (statuses: string[]) =>
    [...new Set(results.filter((r) => statuses.includes(r.status)).map((r) => testLabel(r.test)))].join(", ");
  const parts = [`${passed} of ${results.length} tests passed.`];
  const failed = names(["fail", "invalid"]);
  const unclear = names(["warn", "unverified"]);
  if (failed) parts.push(`${failed} failed.`);
  if (unclear) parts.push(`${unclear} ${unclear.includes(",") ? "need" : "needs"} a look.`);
  if (skipped) parts.push(`${skipped} ${skipped === 1 ? "was" : "were"} skipped.`);
  return parts.join(" ");
}

const TEST_LABELS: Record<string, string> = {
  barge_in: "Barge-in",
  backchannel: "Backchannel",
  manual_barge_in: "Your barge-in",
  follow_up: "Follow-up questions",
};

export function testLabel(id: string): string {
  if (TEST_LABELS[id]) return TEST_LABELS[id];
  const words = id.replace(/_/g, " ");
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** What a call tested, for a list row; a call with nothing ticked is a smooth call. */
export function testsLabel(ids: string[]): string {
  return ids.length === 0 ? "Smooth call" : ids.map(testLabel).join(", ");
}

/** The small heading above a line the caller spoke. */
export function callerLineLabel(line: { kind?: string; source?: string }): string {
  switch (line.kind) {
    case "barge_in":
      return "Caller · barge-in test";
    case "backchannel":
      return "Caller · acknowledgement test";
    case "priming":
      return "Caller · asked the agent for more";
    case "reply":
      return "Caller · replied";
    case "follow_up":
      return "Caller · follow-up question";
    case "interrupt":
      return "Caller · you, barging in";
    case "say":
      return "Caller · you";
    default:
      return "Caller";
  }
}

export function summaryHeadline(run: SimulatorRunSummary, replyStarted?: boolean): string {
  return headline({ ...run, reply_started: replyStarted });
}

const TRACK_WORD: Record<string, string> = { mixed: "call", bot: "agent", testbot: "caller" };

function fileBase(run: { agent_name: string; created_at: string }): string[] {
  const agent =
    run.agent_name
      .toLowerCase()
      .replace(/[^\p{L}\p{M}\p{N}]+/gu, "-")
      .replace(/^-+|-+$/g, "") || "agent";
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})/.exec(run.created_at);
  const when = m ? `${m[1]}${m[2]}${m[3]}-${m[4]}${m[5]}${m[6]}` : "";
  return ["simulator", agent, when].filter(Boolean);
}

/** A file name for a downloaded recording: agent, start of the call, and which track it is. */
export function audioFileName(run: { agent_name: string; created_at: string }, track: string): string {
  return [...fileBase(run), TRACK_WORD[track] ?? track].join("-") + ".wav";
}

/** A file name for a downloaded transcript: agent, start of the call, and the format. */
export function transcriptFileName(run: { agent_name: string; created_at: string }, format: string): string {
  return [...fileBase(run), "transcript"].join("-") + `.${format}`;
}

export interface CallerLanguageChoice {
  code: string;
  label: string;
  /** Whether the simulated caller can speak it. */
  supported: boolean;
  /** Whether the agent is configured for it. */
  agentLanguage: boolean;
}

type AgentLanguages = { primary?: string; secondary?: string[] } | undefined;

function agentLanguageCodes(agent: AgentLanguages): string[] {
  return [...new Set([agent?.primary, ...(agent?.secondary ?? [])].filter((c): c is string => Boolean(c)))];
}

/**
 * The languages offered for the simulated caller: the agent's own first (primary first; one the
 * caller cannot speak is shown but not allowed), then every other language the caller can speak,
 * so an agent can also be tried with a caller it was not built for.
 */
export function callerLanguageChoices(
  agent: AgentLanguages,
  supported: string[],
): { options: CallerLanguageChoice[]; defaultCode: string | null } {
  const own = agentLanguageCodes(agent);
  const codes = [...own, ...supported.filter((code) => !own.includes(code))];
  const options = codes.map((code) => ({
    code,
    label: languageLabel(code),
    supported: supported.includes(code),
    agentLanguage: own.includes(code),
  }));
  const usable = options.filter((o) => o.supported);
  const defaultCode = (usable.find((o) => o.agentLanguage) ?? usable[0])?.code ?? null;
  return { options, defaultCode };
}

/** A caution when the caller will speak a language the agent is not configured for. */
export function agentLanguageWarning(agent: AgentLanguages, code: string): string | null {
  const own = agentLanguageCodes(agent);
  if (own.length === 0 || own.includes(code)) return null;
  return `This agent is not configured for ${languageLabel(code)}, so it may not understand the caller.`;
}

/** "Hindi + English" for a line that mixed languages; null for one language or no information. */
export function languageMixLabel(codes: string[] | undefined): string | null {
  return codes && codes.length > 1 ? codes.map(languageLabel).join(" + ") : null;
}
