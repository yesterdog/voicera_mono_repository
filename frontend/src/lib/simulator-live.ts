/** Live state of a call a person is steering, built from the events the API relays. */

export const MAX_SAY_CHARS = 300;

export type LiveWire =
  | { type: "started"; language?: string }
  | { type: "event"; t_ms: number; source: "bot" | "testbot"; name: string; text?: string; label?: string }
  | { type: "transcript"; t_ms: number; role: string; content: string }
  | { type: "injected"; kind: "say" | "interrupt"; text: string; t_ms: number; agent_speaking: boolean }
  | { type: "rejected"; reason: string }
  | { type: "ended"; reason: string }
  | { type: "unreadable" };

export interface LiveLine {
  speaker: "agent" | "caller";
  t_ms: number;
  /** null while the agent is still speaking and its transcript has not arrived. */
  text: string | null;
  kind?: "say" | "interrupt";
  /** For the caller: what the agent's speech recogniser understood. */
  heard?: string | null;
  agentSpeaking?: boolean;
}

export interface LiveState {
  lines: LiveLine[];
  agentSpeaking: boolean;
  started: boolean;
  ended: string | null;
  notice: string | null;
}

export const emptyLive: LiveState = { lines: [], agentSpeaking: false, started: false, ended: null, notice: null };

function byTime(lines: LiveLine[]): LiveLine[] {
  return [...lines].sort((a, b) => a.t_ms - b.t_ms);
}

/** Fold new events into the state. Pure: the given state is never modified. */
export function applyLive(state: LiveState, events: LiveWire[]): LiveState {
  let { agentSpeaking, started, ended, notice } = state;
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
          speaker: "caller", t_ms: e.t_ms, text: e.text, kind: e.kind,
          agentSpeaking: e.agent_speaking, heard: null,
        });
        break;
      case "rejected":
        notice = e.reason;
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
  return { lines, agentSpeaking, started, ended, notice };
}

export function endedLabel(reason: string): string {
  switch (reason) {
    case "finished":
      return "You ended the call.";
    case "idle":
      return "The call ended because no commands were sent for a while.";
    case "max_duration":
      return "The call reached the longest time a call may last.";
    case "hung_up":
      return "The agent hung up.";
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
