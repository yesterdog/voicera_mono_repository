import type {
  SimulatorCaller,
  SimulatorEvent,
  SimulatorInjection,
  SimulatorTranscript,
} from "@/lib/api/simulator";
import type { CallerKind } from "@/lib/simulator-live";

export function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

export function timeToX(tMs: number, durationMs: number, width: number): number {
  if (durationMs <= 0 || width <= 0) return 0;
  return clamp((tMs / durationMs) * width, 0, width);
}

export function xToTime(x: number, durationMs: number, width: number): number {
  if (width <= 0 || durationMs <= 0) return 0;
  return clamp((x / width) * durationMs, 0, durationMs);
}

export type MarkerKind =
  | "agent_starts"
  | "caller_starts"
  | "caller_ends"
  | "agent_reacts"
  | "line_cut"
  | "agent_replies";

export interface TimelineMarker {
  kind: MarkerKind;
  label: string;
  t_ms: number;
}

const LABELS: Record<MarkerKind, string> = {
  agent_starts: "Agent starts",
  caller_starts: "Caller starts",
  caller_ends: "Caller done",
  agent_reacts: "Agent reacts",
  line_cut: "Line cut",
  agent_replies: "Agent replies",
};

const firstAfter = (events: SimulatorEvent[], name: string, after: number, source?: string) =>
  events.find((e) => e.name === name && e.t_ms >= after && (!source || e.source === source));

/** The few moments that tell the story of a run, in time order. */
export function timelineMarkers(events: SimulatorEvent[]): TimelineMarker[] {
  const sorted = [...events].sort((a, b) => a.t_ms - b.t_ms);
  const out: TimelineMarker[] = [];
  const add = (kind: MarkerKind, e: SimulatorEvent | undefined) => {
    if (e) out.push({ kind, label: LABELS[kind], t_ms: e.t_ms });
  };

  add("agent_starts", sorted.find((e) => e.name === "bot_started_speaking"));
  const fire = sorted.find((e) => e.name === "barge_in_fired");
  add("caller_starts", fire);
  if (fire) {
    add("caller_ends", firstAfter(sorted, "testbot_audio_end", fire.t_ms, "testbot"));
    const reacts = firstAfter(sorted, "interruption", fire.t_ms, "bot");
    const cut = firstAfter(sorted, "clear_received", fire.t_ms, "bot");
    add("agent_reacts", reacts);
    add("line_cut", cut);
    const reaction = Math.min(reacts?.t_ms ?? Infinity, cut?.t_ms ?? Infinity);
    if (Number.isFinite(reaction)) {
      add("agent_replies", firstAfter(sorted, "bot_started_speaking", reaction + 1, "bot"));
    }
  }
  return out.sort((a, b) => a.t_ms - b.t_ms);
}

/**
 * The interval the page highlights: the caller starting -> the line going quiet.
 * When the run measured a stop latency, that number defines the interval so it always
 * agrees with the headline; otherwise it is read from the reaction events.
 */
export function measuredSpan(
  events: SimulatorEvent[],
  stopLatencyMs?: number | null,
): { fromMs: number; toMs: number } | null {
  const fire = events.find((e) => e.name === "barge_in_fired");
  if (!fire) return null;
  if (stopLatencyMs !== null && stopLatencyMs !== undefined) {
    return { fromMs: fire.t_ms, toMs: fire.t_ms + stopLatencyMs };
  }
  const after = (name: string) =>
    events
      .filter((e) => e.name === name && e.source === "bot" && e.t_ms >= fire.t_ms)
      .sort((a, b) => a.t_ms - b.t_ms)[0];
  const end = after("clear_received") ?? after("interruption");
  return end ? { fromMs: fire.t_ms, toMs: end.t_ms } : null;
}

export interface ConversationLine {
  speaker: "agent" | "caller";
  t_ms: number;
  /** What was said; null when the transcript for this turn is not available. */
  text: string | null;
  /** For the caller: what the agent's speech recogniser understood. */
  heard?: string | null;
  /** For a steered call: whether the person typed the line or pressed "interrupt". */
  kind?: CallerKind;
  source?: "auto" | "human";
  /** For a steered call: the languages the line was spoken in. */
  languages?: string[];
}

/**
 * Agent turns are anchored to when the agent *started* speaking (the transcript
 * only lands when the turn ends), paired with transcripts in order.
 */
export function buildConversation(
  transcripts: SimulatorTranscript[],
  caller: SimulatorCaller | null,
  events: SimulatorEvent[],
  injections: SimulatorInjection[] = [],
): ConversationLine[] {
  const lines: ConversationLine[] = [];
  const agentTurns = transcripts.filter((t) => t.role === "assistant");
  const starts = events
    .filter((e) => e.name === "bot_started_speaking" && e.source === "bot")
    .sort((a, b) => a.t_ms - b.t_ms);

  starts.forEach((start, i) => {
    lines.push({ speaker: "agent", t_ms: start.t_ms, text: agentTurns[i]?.content ?? null });
  });
  for (let i = starts.length; i < agentTurns.length; i += 1) {
    lines.push({ speaker: "agent", t_ms: agentTurns[i].t_ms, text: agentTurns[i].content });
  }

  const heardBetween = (from: number, until: number) =>
    events
      .filter((e) => e.name === "user_transcript" && e.t_ms >= from && e.t_ms < until)
      .sort((a, b) => a.t_ms - b.t_ms)[0]?.text ?? null;

  if (injections.length > 0) {
    const ordered = [...injections].sort((a, b) => a.t_ms - b.t_ms);
    ordered.forEach((inj, i) => {
      const until = ordered[i + 1]?.t_ms ?? Number.POSITIVE_INFINITY;
      lines.push({
        speaker: "caller", t_ms: inj.t_ms, text: inj.text, kind: inj.kind, source: inj.source,
        languages: inj.languages,
        heard: heardBetween(inj.t_ms, until),
      });
    });
  } else if (caller && caller.fire_ms !== null) {
    const fire = caller.fire_ms;
    const heardEvent = events
      .filter((e) => e.name === "user_transcript" && e.t_ms >= fire)
      .sort((a, b) => a.t_ms - b.t_ms)[0];
    const heard = heardEvent?.text ?? transcripts.find((t) => t.role === "user")?.content ?? null;
    lines.push({ speaker: "caller", t_ms: fire, text: caller.text, heard });
  }
  return lines.sort((a, b) => a.t_ms - b.t_ms);
}

export function activeLineIndex(lines: { t_ms: number }[], tMs: number): number {
  let active = -1;
  lines.forEach((line, i) => {
    if (line.t_ms <= tMs) active = i;
  });
  return active;
}

const STEPS = [500, 1000, 2000, 5000, 10000, 15000, 30000, 60000, 120000, 300000];

/** Axis tick spacing (ms): the smallest nice step that keeps the axis to 12 ticks or fewer. */
export function tickStep(durationMs: number): number {
  if (durationMs <= 0) return 1000;
  return STEPS.find((step) => durationMs / step <= 12) ?? STEPS[STEPS.length - 1];
}

const LABEL_CHAR_PX = 6.4; // average width of a 9px uppercase mono label character, incl. tracking
const LABEL_PAD_PX = 16;

/**
 * Which row each marker label sits on, so labels from events that happen close together
 * stack instead of hiding each other. Greedy by time: the first row with room wins.
 */
export function labelRows(
  markers: TimelineMarker[],
  durationMs: number,
  trackWidthPx: number,
  maxRows = 3,
): number[] {
  const rightEdge: number[] = Array(maxRows).fill(-Infinity);
  return markers.map((m) => {
    const x = durationMs > 0 ? (m.t_ms / durationMs) * trackWidthPx : 0;
    const half = (m.label.length * LABEL_CHAR_PX + LABEL_PAD_PX) / 2;
    let row = rightEdge.findIndex((edge) => x - half >= edge);
    if (row === -1) {
      // Everything is occupied: use the row whose label ends earliest.
      row = rightEdge.indexOf(Math.min(...rightEdge));
    }
    rightEdge[row] = x + half;
    return row;
  });
}
