import { API_BASE_URL, apiFetch, apiFetchBlob } from "@/lib/api/http";
import { socketUrl } from "@/lib/live-audio";
import type { CallerKind, LiveWire } from "@/lib/simulator-live";
import type { Catalogue, WirePlan } from "@/lib/simulator-plan";

export type RunStatus = "queued" | "running" | "completed" | "failed";
export type VerdictStatus = "pass" | "fail" | "warn" | "invalid" | "unverified";
export type AudioTrack = "mixed" | "bot" | "testbot";

export interface SimulatorCheck {
  name: string;
  passed: boolean | null;
  detail: string;
}

export interface SimulatorVerdict {
  status: VerdictStatus;
  verified: boolean;
  failure_reason: string | null;
  stop_latency_ms: number | null;
  signal_latency_ms: number | null;
  checks: SimulatorCheck[];
}

export interface SimulatorEvent {
  t_ms: number;
  source: "bot" | "testbot";
  name: string;
  text?: string;
  label?: string;
}

export interface SimulatorTranscript {
  t_ms: number;
  role: string;
  content: string;
}

export interface SimulatorCaller {
  text: string;
  language: string;
  fire_ms: number | null;
  end_ms: number | null;
}

export interface SimulatorInjection {
  kind: CallerKind;
  source?: "auto" | "human";
  text: string;
  t_ms: number;
  agent_speaking: boolean;
  /** The languages the line was spoken in, in order of first use (a mixed line has several). */
  languages?: string[];
  segments?: { language: string; text: string }[];
}

export interface SimulatorWaveform {
  bins: number;
  bin_ms: number;
  bot: number[];
  testbot: number[];
}

export interface SimulatorMetrics {
  stop_latency_ms?: number | null;
  signal_latency_ms?: number | null;
  reply_started?: boolean;
  reply_latency_ms?: number | null;
  caller_utterance_ms?: number | null;
  agent_speech_before_ms?: number | null;
  interrupted?: boolean;
  duration_ms?: number | null;
}

export interface SimulatorRunSummary {
  run_id: string;
  agent_id: string;
  agent_name: string;
  created_by: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  status: RunStatus;
  preset_id: string;
  preset_label: string;
  kind: "barge_in" | "backchannel" | "steered" | "call";
  language: string;
  verdict_status: VerdictStatus | null;
  failure_reason: string | null;
  error: string | null;
  stop_latency_ms: number | null;
  signal_latency_ms: number | null;
  duration_ms: number | null;
  /** What the call tested (empty for a smooth call). */
  tests: string[];
  /** Assisted calls only: how long the call may last, before any extension. */
  max_duration_s: number | null;
  can_manage: boolean;
}

export interface SimulatorRunDetail extends SimulatorRunSummary {
  provider: string | null;
  codec: string | null;
  sample_rate: number | null;
  verdict: SimulatorVerdict | null;
  metrics: SimulatorMetrics;
  events: SimulatorEvent[];
  transcripts: SimulatorTranscript[];
  waveform: SimulatorWaveform | null;
  caller: SimulatorCaller | null;
  audio_tracks: AudioTrack[];
  injections: SimulatorInjection[];
  results: SimulatorResult[];
  plan: WirePlan | null;
  ended_reason: "finished" | "idle" | "max_duration" | "hung_up" | null;
}

/** One test's outcome in a call. */
export interface SimulatorResult {
  test: string;
  source: "auto" | "human";
  status: string;
  verified: boolean;
  failure_reason: string | null;
  stop_latency_ms: number | null;
  signal_latency_ms: number | null;
  checks: SimulatorCheck[];
  fire_ms: number | null;
  manual_overlap: boolean;
  metrics: SimulatorMetrics;
  /** For a follow-up: what the caller asked, and its place among the questions of the call. */
  question?: string;
  index?: number;
}

export interface SimulatorRunList {
  runs: SimulatorRunSummary[];
  total: number;
  limit: number;
  offset: number;
}

export interface SimulatorPreset {
  id: string;
  label: string;
  description: string;
  kind: "barge_in" | "backchannel" | "steered";
  languages: string[];
  trigger_after_ms: number;
}

export interface SimulatorCreator {
  email: string;
  count: number;
}

export interface RunsFilter {
  dateFrom?: string;
  dateTo?: string;
  createdBy?: string;
  agentId?: string;
  languages?: string[];
  statuses?: string[];
  verdicts?: string[];
  limit?: number;
  offset?: number;
}

/** Query string for GET /simulator/runs. Order is fixed so URLs are stable and testable. */
export function buildRunsQuery(filter: RunsFilter): string {
  const params = new URLSearchParams();
  if (filter.dateFrom) params.set("date_from", filter.dateFrom);
  if (filter.dateTo) params.set("date_to", filter.dateTo);
  if (filter.createdBy) params.set("created_by", filter.createdBy);
  if (filter.agentId) params.set("agent_id", filter.agentId);
  for (const v of filter.languages ?? []) if (v) params.append("language", v);
  for (const v of filter.statuses ?? []) if (v) params.append("status", v);
  for (const v of filter.verdicts ?? []) if (v) params.append("verdict", v);
  if (filter.limit !== undefined) params.set("limit", String(filter.limit));
  if (filter.offset !== undefined) params.set("offset", String(filter.offset));
  const query = params.toString();
  return query ? `?${query}` : "";
}

/** Local day bounds from the date filter -> the UTC instants the API compares against. */
export function rangeToParams(
  range: { from: Date | null; to: Date | null } | null,
): Pick<RunsFilter, "dateFrom" | "dateTo"> {
  if (!range || !range.from || !range.to) return {};
  return { dateFrom: range.from.toISOString(), dateTo: range.to.toISOString() };
}

export async function listPresets(): Promise<SimulatorPreset[]> {
  const res = await apiFetch<{ presets: SimulatorPreset[] }>("/simulator/presets");
  return res.presets;
}

export async function getCatalogue(): Promise<Catalogue> {
  return apiFetch<Catalogue>("/simulator/catalogue");
}

/** Start a call from a plan. */
export async function createRun(payload: {
  agent_id: string;
  plan: WirePlan;
}): Promise<SimulatorRunSummary> {
  return apiFetch<SimulatorRunSummary>("/simulator/runs", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function listRuns(filter: RunsFilter = {}): Promise<SimulatorRunList> {
  return apiFetch<SimulatorRunList>(`/simulator/runs${buildRunsQuery(filter)}`);
}

export async function listCreators(): Promise<SimulatorCreator[]> {
  const res = await apiFetch<{ creators: SimulatorCreator[] }>("/simulator/runs/creators");
  return res.creators;
}

export async function getRun(runId: string): Promise<SimulatorRunDetail> {
  return apiFetch<SimulatorRunDetail>(`/simulator/runs/${encodeURIComponent(runId)}`);
}

export async function deleteRun(runId: string): Promise<void> {
  return apiFetch<void>(`/simulator/runs/${encodeURIComponent(runId)}`, { method: "DELETE" });
}

export type SimulatorCommand =
  | { type: "say"; text: string }
  | { type: "interrupt"; text?: string }
  | { type: "barge_in"; on: boolean; after_ms?: number; text?: string }
  | { type: "follow_up"; on: boolean; questions?: string[] }
  | { type: "respond"; on: boolean }
  | { type: "extend"; seconds: number }
  | { type: "finish" };

export interface SimulatorLiveBatch {
  status: RunStatus;
  events: LiveWire[];
  next: number;
}

/** Tell the simulated caller of a running, assisted call what to do. */
export async function sendCommand(runId: string, command: SimulatorCommand): Promise<void> {
  await apiFetch<unknown>(`/simulator/runs/${encodeURIComponent(runId)}/commands`, {
    method: "POST",
    body: JSON.stringify(command),
  });
}

/** What has happened on a call since position ``after``. */
export async function getLive(runId: string, after: number): Promise<SimulatorLiveBatch> {
  return apiFetch<SimulatorLiveBatch>(`/simulator/runs/${encodeURIComponent(runId)}/live?after=${after}`);
}

/** A one-minute ticket for the audio stream of a running call, and the URL to open with it. */
export async function openListenSocket(runId: string): Promise<WebSocket> {
  const { ticket } = await apiFetch<{ ticket: string }>(
    `/simulator/runs/${encodeURIComponent(runId)}/listen-ticket`,
    { method: "POST" },
  );
  const path = `/simulator/runs/${encodeURIComponent(runId)}/listen?ticket=${encodeURIComponent(ticket)}`;
  const socket = new WebSocket(socketUrl(API_BASE_URL, path, window.location));
  socket.binaryType = "arraybuffer";
  return socket;
}

/** The recorded audio needs the Bearer token, so it is fetched as a blob for an <audio> element. */
export async function fetchRunAudio(runId: string, track: AudioTrack): Promise<Blob> {
  return apiFetchBlob(`/simulator/runs/${encodeURIComponent(runId)}/audio/${track}`);
}
