/** Live state of a call a person is steering, built from the events the API relays. */

export const MAX_SAY_CHARS = 300;
/** Longest call, extensions included. The API enforces the same limit. */
export const MAX_CALL_S = 1800;
export const DEFAULT_LENGTH_S = 300;
export const LENGTH_OPTIONS_S = [60, 120, 300, 600, 900, 1800];
export const EXTENSIONS = [
  { seconds: 60, label: "+1 min" },
  { seconds: 300, label: "+5 min" },
];
const RUNNING_LOW_S = 30;

/** Everything the caller can say: its own tests, or what a person typed. */
export type CallerKind = "say" | "interrupt" | "barge_in" | "backchannel" | "priming" | "reply" | "follow_up";

/** One test's outcome, as published the moment it is known. */
export interface LiveResult {
  test: string;
  source: "auto" | "human";
  status: string;
  failure_reason: string | null;
  stop_latency_ms?: number | null;
  /** For a follow-up: the question asked, and its place in the round. */
  question?: string;
  index?: number;
}

export type LiveWire =
  | { type: "started"; language?: string }
  | { type: "event"; t_ms: number; source: "bot" | "testbot"; name: string; text?: string; label?: string }
  | { type: "transcript"; t_ms: number; role: string; content: string }
  | {
      type: "injected";
      kind: CallerKind;
      source?: "auto" | "human";
      text: string;
      t_ms: number;
      agent_speaking: boolean;
      languages?: string[];
    }
  | { type: "rejected"; reason: string }
  | {
      type: "armed";
      behaviour: string;
      on: boolean;
      after_ms?: number;
      text?: string | null;
      questions?: string[];
    }
  | { type: "result"; result: LiveResult }
  | { type: "notice"; text: string }
  | { type: "time"; remaining_s: number; limit_s: number }
  | { type: "extended"; seconds: number; limit_s: number }
  | { type: "ended"; reason: string }
  | { type: "unreadable" };

export interface LiveLine {
  speaker: "agent" | "caller";
  t_ms: number;
  /** null while the agent is still speaking and its transcript has not arrived. */
  text: string | null;
  kind?: CallerKind;
  source?: "auto" | "human";
  /** For the caller: what the agent's speech recogniser understood. */
  heard?: string | null;
  agentSpeaking?: boolean;
  /** For a caller line: the languages it was spoken in (several if the person mixed them). */
  languages?: string[];
}

/** The time left on the call, as last reported, and when (on the page's clock) it was received. */
export interface CallTime {
  remainingS: number;
  limitS: number;
  atMs: number;
}

/** The settings of a behaviour that is switched on during the call. */
export interface ArmedBargeIn {
  after_ms: number;
  text: string | null;
}

/** The follow-up questions waiting to be asked; empty means one general question. */
export interface ArmedFollowUp {
  questions: string[];
}

export interface LiveState {
  lines: LiveLine[];
  agentSpeaking: boolean;
  started: boolean;
  ended: string | null;
  notice: string | null;
  time: CallTime | null;
  /** Behaviours the person has switched on during the call. */
  armed: { barge_in: ArmedBargeIn | null; respond: boolean; follow_up: ArmedFollowUp | null };
  results: LiveResult[];
}

export const emptyLive: LiveState = {
  lines: [], agentSpeaking: false, started: false, ended: null, notice: null, time: null,
  armed: { barge_in: null, respond: true, follow_up: null }, results: [],
};

function byTime(lines: LiveLine[]): LiveLine[] {
  return [...lines].sort((a, b) => a.t_ms - b.t_ms);
}

/** Fold new events into the state. Pure: the given state is never modified. */
export function applyLive(state: LiveState, events: LiveWire[], nowMs = 0): LiveState {
  let { agentSpeaking, started, ended, notice, time, armed } = state;
  let results = state.results;
  let lines = state.lines.map((l) => ({ ...l }));

  for (const e of events) {
    switch (e.type) {
      case "started":
        started = true;
        break;
      case "event":
        if (e.name === "bot_started_speaking") {
          agentSpeaking = true;
          lines.push({ speaker: "agent", t_ms: e.t_ms, text: null });
        } else if (e.name === "bot_stopped_speaking") {
          agentSpeaking = false;
        } else if (e.name === "user_transcript" && e.text) {
          const target = [...lines]
            .reverse()
            .find((l) => l.speaker === "caller" && !l.heard && l.t_ms <= e.t_ms);
          if (target) target.heard = e.text;
        }
        break;
      case "transcript":
        if (e.role === "assistant") {
          const open = lines.find((l) => l.speaker === "agent" && l.text === null);
          if (open) open.text = e.content;
          else lines.push({ speaker: "agent", t_ms: e.t_ms, text: e.content });
        }
        break;
      case "injected":
        notice = null;
        lines.push({
          speaker: "caller", t_ms: e.t_ms, text: e.text, kind: e.kind, source: e.source,
          agentSpeaking: e.agent_speaking, heard: null, languages: e.languages,
        });
        break;
      case "rejected":
        notice = e.reason;
        break;
      case "armed":
        if (e.behaviour === "respond") {
          armed = { ...armed, respond: e.on };
        } else if (e.behaviour === "barge_in") {
          armed = {
            ...armed,
            barge_in: e.on ? { after_ms: e.after_ms ?? 0, text: e.text ?? null } : null,
          };
        } else if (e.behaviour === "follow_up") {
          armed = { ...armed, follow_up: e.on ? { questions: e.questions ?? [] } : null };
        }
        break;
      case "result":
        results = [...results, e.result];
        break;
      case "notice":
        notice = e.text;
        break;
      case "time":
        time = { remainingS: e.remaining_s, limitS: e.limit_s, atMs: nowMs };
        break;
      case "ended":
        ended = e.reason;
        agentSpeaking = false;
        break;
      default:
        break;
    }
  }
  lines = byTime(lines);
  return { lines, agentSpeaking, started, ended, notice, time, armed, results };
}

export function endedLabel(reason: string): string {
  switch (reason) {
    case "finished":
      return "You ended the call.";
    case "idle":
      return "The call ended because no commands were sent for a while.";
    case "max_duration":
      return "The call reached its time limit.";
    case "hung_up":
      return "The agent hung up.";
    case "tests_complete":
      return "The tests finished, so the call ended.";
    default:
      return "The call ended.";
  }
}

/** Why a typed line cannot be sent, or null if it can. */
export function sayProblem(text: string): string | null {
  const trimmed = text.trim();
  if (!trimmed) return "Type what the caller should say.";
  if (trimmed.length > MAX_SAY_CHARS) return `Keep it to ${MAX_SAY_CHARS} characters or fewer.`;
  return null;
}

/** Seconds left now: the last reported figure minus the time since it arrived. */
export function timeLeft(time: CallTime | null, nowMs: number): number | null {
  if (!time) return null;
  return Math.max(0, time.remainingS - (nowMs - time.atMs) / 1000);
}

/** m:ss, rounded up so the final second is shown rather than skipped. */
export function formatClock(seconds: number): string {
  const total = Math.max(0, Math.ceil(seconds));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

export function isRunningLow(seconds: number | null): boolean {
  return seconds !== null && seconds <= RUNNING_LOW_S;
}

export function lengthLabel(seconds: number): string {
  if (seconds % 60 !== 0) return `${seconds} seconds`;
  const minutes = seconds / 60;
  return minutes === 1 ? "1 minute" : `${minutes} minutes`;
}

/** Whether ``extraS`` more seconds still keeps the call within the longest allowed. */
export function canExtend(time: CallTime | null, extraS: number): boolean {
  return time !== null && time.limitS + extraS <= MAX_CALL_S;
}
