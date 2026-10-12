/** Playing a running call's audio live, from the PCM chunks the API streams. */

/** How far ahead of "now" a chunk is scheduled, to absorb network jitter. */
export const PLAYBACK_BUFFER_S = 0.2;

export type AudioKind = "agent" | "caller";

export interface PlaybackState {
  /** When the audio already scheduled for each side finishes, on the audio clock (seconds). */
  agentEnd: number;
  callerEnd: number;
}

export const initialPlayback: PlaybackState = { agentEnd: 0, callerEnd: 0 };

/** PCM16 little-endian mono -> Web Audio samples in -1..1. A dangling odd byte is ignored. */
export function decodePcm16(bytes: Uint8Array): Float32Array {
  const count = Math.floor(bytes.byteLength / 2);
  const view = new DataView(bytes.buffer, bytes.byteOffset, count * 2);
  const out = new Float32Array(count);
  for (let i = 0; i < count; i += 1) out[i] = view.getInt16(i * 2, true) / 32768;
  return out;
}

export function chunkSeconds(byteLength: number, sampleRate: number): number {
  return byteLength / 2 / sampleRate;
}

/**
 * When to start a chunk. Chunks of one side play back to back, like a phone's speaker: the agent's
 * audio arrives faster than real time and queues up, the caller's arrives in real time. If a side
 * ran dry, it restarts a little ahead of the clock. Pure: returns the new state.
 */
export function planChunk(
  state: PlaybackState,
  kind: AudioKind,
  durationS: number,
  nowS: number,
): { startAt: number; state: PlaybackState } {
  const queued = kind === "agent" ? state.agentEnd : state.callerEnd;
  const startAt = Math.max(queued, nowS + PLAYBACK_BUFFER_S);
  const end = startAt + durationS;
  return {
    startAt,
    state: kind === "agent" ? { ...state, agentEnd: end } : { ...state, callerEnd: end },
  };
}

/** The agent's line was cut: whatever it had queued is gone. The caller's audio is unaffected. */
export function planClear(state: PlaybackState): PlaybackState {
  return { ...state, agentEnd: 0 };
}

/**
 * How long audio that is already queued will keep playing. The agent's speech arrives faster than
 * it is spoken, so when the stream ends there can be many seconds still to play; closing the audio
 * context at once would cut them off while the transcript shows them in full.
 */
export function drainSeconds(state: PlaybackState, nowS: number): number {
  return Math.max(0, state.agentEnd - nowS, state.callerEnd - nowS);
}

export type Frame = { kind: AudioKind | "clear"; pcm: Uint8Array };

const KINDS: Record<number, Frame["kind"]> = { 0: "agent", 1: "caller", 2: "clear" };

/** A binary message: one kind byte, then PCM16. */
export function parseFrame(data: ArrayBuffer): Frame | null {
  const bytes = new Uint8Array(data);
  if (bytes.byteLength === 0) return null;
  const kind = KINDS[bytes[0]];
  return kind ? { kind, pcm: bytes.subarray(1) } : null;
}

export type Control = { type: "format"; sampleRate: number; codec: string } | { type: "end" };

/** A text message from the stream, or null if it is not one we understand. */
export function parseControl(text: string): Control | null {
  try {
    const m = JSON.parse(text) as { type?: string; sample_rate?: unknown; codec?: unknown };
    if (m.type === "end") return { type: "end" };
    if (m.type === "format" && typeof m.sample_rate === "number" && m.sample_rate > 0) {
      return { type: "format", sampleRate: m.sample_rate, codec: typeof m.codec === "string" ? m.codec : "" };
    }
  } catch {
    /* not JSON */
  }
  return null;
}

/** ws(s):// URL for an API path: a relative base stays on the page's host. */
export function socketUrl(apiBase: string, path: string, page: { protocol: string; host: string }): string {
  const base = apiBase.replace(/\/$/, "");
  if (/^https?:\/\//.test(base)) return base.replace(/^http/, "ws") + path;
  return `${page.protocol === "https:" ? "wss" : "ws"}://${page.host}${base}${path}`;
}
