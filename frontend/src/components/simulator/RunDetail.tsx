"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { ArrowLeft, Download, Pause, Play, RotateCcw, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Card, StatCard } from "@/components/ui/Card";
import { Spinner } from "@/components/ui/Spinner";
import { DeleteRunDialog } from "@/components/simulator/DeleteRunDialog";
import { LiveCall } from "@/components/simulator/LiveCall";
import { RunTimeline } from "@/components/simulator/RunTimeline";
import { TestResults } from "@/components/simulator/TestResults";
import { VerdictBadge } from "@/components/simulator/VerdictBadge";
import { useRunAudio } from "@/hooks/useRunAudio";
import { formatDateTime } from "@/lib/format";
import {
  createRun,
  getRun,
  type AudioTrack,
  type SimulatorRunDetail,
} from "@/lib/api/simulator";
import {
  audioFileName,
  callerLineLabel,
  eventLabel,
  formatMs,
  headline,
  languageLabel,
  languageMixLabel,
  overallHeadline,
  runIsActive,
  testsLabel,
  transcriptFileName,
} from "@/lib/simulator-view";
import { downloadTextFile, toCsv, toJson, toText } from "@/lib/simulator-export";
import { planForRun } from "@/lib/simulator-plan";
import {
  activeLineIndex,
  buildConversation,
  measuredSpan,
  timelineMarkers,
} from "@/lib/simulator-timeline";

const POLL_MS = 2000;
const TRACKS: { id: AudioTrack; label: string }[] = [
  { id: "mixed", label: "Both" },
  { id: "bot", label: "Agent" },
  { id: "testbot", label: "Caller" },
];

interface Props {
  runId: string;
  onNotify: (title: string, note: string) => void;
}

export function RunDetail({ runId, onNotify }: Props) {
  const router = useRouter();
  const [run, setRun] = useState<SimulatorRunDetail | null>(null);
  const [error, setError] = useState("");
  const [rerunning, setRerunning] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const [track, setTrack] = useState<AudioTrack>("mixed");
  const [playheadMs, setPlayheadMs] = useState(0);
  const [playing, setPlaying] = useState(false);
  const audioRef = useRef<HTMLAudioElement>(null);
  const resumeRef = useRef({ at: 0, play: false });

  // Load, and keep refreshing while the run is in progress.
  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;
    async function load() {
      try {
        const next = await getRun(runId);
        if (cancelled) return;
        setRun(next);
        setError("");
        if (runIsActive(next.status)) timer = window.setTimeout(load, POLL_MS);
      } catch (err) {
        if (!cancelled) setError(err instanceof Error ? err.message : "Couldn't load this simulation.");
      }
    }
    void load();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [runId]);

  const hasAudio = Boolean(run?.audio_tracks.length);
  const available = run?.audio_tracks ?? [];
  const activeTrack = available.includes(track) ? track : (available[0] ?? "mixed");
  const audio = useRunAudio(run?.run_id ?? null, activeTrack, hasAudio);

  // Smooth playhead while playing.
  useEffect(() => {
    if (!playing) return;
    let raf = 0;
    const tick = () => {
      const el = audioRef.current;
      if (el) setPlayheadMs(el.currentTime * 1000);
      raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [playing]);

  const seek = useCallback((ms: number) => {
    setPlayheadMs(ms);
    const el = audioRef.current;
    if (el && el.readyState > 0) el.currentTime = ms / 1000;
  }, []);

  function togglePlay() {
    const el = audioRef.current;
    if (!el) return;
    if (el.paused) {
      void el.play().catch(() => setPlaying(false));
    } else {
      el.pause();
    }
  }

  function downloadAudio() {
    if (!run || !audio.url) return;
    const link = document.createElement("a");
    link.href = audio.url;
    link.download = audioFileName(run, activeTrack);
    document.body.appendChild(link);
    link.click();
    link.remove();
  }

  function changeTrack(next: AudioTrack) {
    // Switching the source restarts playback; remember where we were.
    resumeRef.current = { at: playheadMs, play: playing };
    setTrack(next);
  }

  const durationMs = run?.metrics.duration_ms ?? 0;
  const markers = useMemo(() => timelineMarkers(run?.events ?? []), [run]);
  const span = useMemo(() => measuredSpan(run?.events ?? [], run?.metrics.stop_latency_ms), [run]);
  const lines = useMemo(
    () => buildConversation(run?.transcripts ?? [], run?.caller ?? null, run?.events ?? [], run?.injections ?? []),
    [run],
  );
  const activeLine = activeLineIndex(lines, playheadMs);

  function downloadTranscript(format: "txt" | "csv" | "json") {
    if (!run) return;
    const exportRun = {
      run_id: run.run_id,
      agent_name: run.agent_name,
      language: run.language,
      created_at: run.created_at,
      tests: run.tests,
      plan: run.plan,
      results: run.results,
    };
    const content =
      format === "txt" ? toText(exportRun, lines) : format === "csv" ? toCsv(lines) : toJson(exportRun, lines);
    const mime = format === "txt" ? "text/plain" : format === "csv" ? "text/csv" : "application/json";
    downloadTextFile(transcriptFileName(run, format), content, mime);
  }

  async function rerun() {
    if (!run) return;
    setRerunning(true);
    try {
      const next = await createRun({ agent_id: run.agent_id, plan: planForRun(run) });
      router.push(`/simulator/${next.run_id}`);
    } catch (err) {
      onNotify("Couldn't start the run", err instanceof Error ? err.message : "Try again.");
      setRerunning(false);
    }
  }

  if (error && !run) {
    return (
      <div className="flex flex-col gap-4">
        <BackLink onClick={() => router.push("/simulator")} />
        <div role="alert" className="rounded-v-md border border-v-danger-line bg-v-danger-pale px-4 py-3 text-sm text-v-danger">
          {error}
        </div>
      </div>
    );
  }
  if (!run) {
    return (
      <div className="flex items-center gap-2 text-sm text-v-muted">
        <Spinner light={false} /> Loading simulation…
      </div>
    );
  }

  const active = runIsActive(run.status);
  const m = run.metrics;
  const text = run.plan
    ? overallHeadline({ status: run.status, error: run.error, results: run.results }, m.reply_started)
    : headline({
        status: run.status,
        kind: run.kind,
        verdict_status: run.verdict_status,
        failure_reason: run.failure_reason,
        error: run.error,
        stop_latency_ms: m.stop_latency_ms,
        signal_latency_ms: m.signal_latency_ms,
        reply_started: m.reply_started,
      });
  const tested = run.results.length > 0 || (!run.plan && run.verdict !== null);
  const quietNote = run.results.some((r) => r.test === "backchannel" && r.status === "pass") ? "agent kept going" : undefined;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-col gap-4 border-b border-v-line pb-6">
        <BackLink onClick={() => router.push("/simulator")} />
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex min-w-0 flex-col gap-2">
            <div className="flex flex-wrap items-center gap-3">
              <h1 className="text-3xl font-semibold tracking-tight">{run.kind === "call" ? "Call" : run.preset_label}</h1>
              <VerdictBadge status={run.status} verdict={run.verdict_status} />
            </div>
            <p className="text-sm font-light text-v-muted-2">
              {run.agent_name} · {languageLabel(run.language)} · {testsLabel(run.tests)} · started by {run.created_by} ·{" "}
              {formatDateTime(run.created_at)}
              {run.provider ? ` · ${run.provider} ${run.codec === "mulaw" ? "µ-law" : "L16"} ${(run.sample_rate ?? 0) / 1000} kHz` : ""}
            </p>
          </div>
          <div className="flex shrink-0 gap-2">
            <Button variant="outline" onClick={rerun} disabled={rerunning || active}>
              {rerunning ? <Spinner light={false} /> : <RotateCcw className="size-3.5" strokeWidth={1.9} />}
              Run again
            </Button>
            {run.can_manage ? (
              <Button variant="danger-outline" onClick={() => setConfirmDelete(true)} aria-label="Delete simulation">
                <Trash2 className="size-3.5" strokeWidth={1.9} />
                Delete
              </Button>
            ) : null}
          </div>
        </div>
      </div>

      <Card className="flex items-start gap-3 p-5">
        {active ? <Spinner light={false} /> : null}
        <p className="text-[17px] font-medium leading-snug tracking-tight" role="status">
          {text}
        </p>
      </Card>

      {active ? <LiveCall run={run} /> : null}

      {run.status === "completed" ? (
        <>
          {tested ? (
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-5">
            <StatCard label="Agent reacted" value={formatMs(m.signal_latency_ms)} note="after the caller started" />
            <StatCard label="Line went quiet" value={formatMs(m.stop_latency_ms)} note={quietNote ?? "after the caller started"} />
            <StatCard label="Reply began" value={formatMs(m.reply_latency_ms)} note="after the caller finished" />
            <StatCard label="Caller spoke for" value={formatMs(m.caller_utterance_ms)} />
            <StatCard label="Agent had spoken" value={formatMs(m.agent_speech_before_ms)} note="before the caller" />
          </div>
          ) : null}

          {run.waveform ? (
            <Card className="flex flex-col gap-4 p-5">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="text-sm font-semibold">Timeline</span>
                <div className="flex items-center gap-3">
                  <div role="group" aria-label="Audio track" className="flex overflow-hidden rounded-v-md border border-v-line">
                    {TRACKS.filter((t) => available.includes(t.id)).map((t) => (
                      <button
                        key={t.id}
                        type="button"
                        aria-pressed={activeTrack === t.id}
                        onClick={() => changeTrack(t.id)}
                        className={`cursor-pointer px-3 py-1.5 text-xs transition-colors ${
                          activeTrack === t.id ? "bg-v-fg text-white" : "bg-white text-v-muted-2 hover:bg-v-soft"
                        }`}
                      >
                        {t.label}
                      </button>
                    ))}
                  </div>
                  <Button size="sm" variant="outline" onClick={togglePlay} disabled={!audio.url}>
                    {playing ? <Pause className="size-3.5" strokeWidth={2} /> : <Play className="size-3.5" strokeWidth={2} />}
                    {playing ? "Pause" : "Play"}
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={downloadAudio}
                    disabled={!audio.url}
                    aria-label={activeTrack === "mixed" ? "Download the full call audio" : `Download the ${activeTrack === "bot" ? "agent" : "caller"} audio`}
                  >
                    <Download className="size-3.5" strokeWidth={2} />
                    Download
                  </Button>
                  <span className="font-mono text-xs tabular-nums text-v-muted">
                    {(playheadMs / 1000).toFixed(1)} / {(durationMs / 1000).toFixed(1)} s
                  </span>
                </div>
              </div>

              <RunTimeline
                waveform={run.waveform}
                durationMs={durationMs}
                markers={markers}
                span={span}
                playheadMs={playheadMs}
                onSeek={seek}
              />

              {audio.error ? <p className="text-xs text-v-danger">Audio unavailable: {audio.error}</p> : null}
              {audio.loading ? <p className="text-xs text-v-muted">Loading audio…</p> : null}
              <audio
                ref={audioRef}
                src={audio.url ?? undefined}
                preload="auto"
                onPlay={() => setPlaying(true)}
                onPause={() => setPlaying(false)}
                onEnded={() => setPlaying(false)}
                onLoadedMetadata={(e) => {
                  const { at, play } = resumeRef.current;
                  if (at > 0) e.currentTarget.currentTime = at / 1000;
                  if (play) void e.currentTarget.play().catch(() => setPlaying(false));
                  resumeRef.current = { at: 0, play: false };
                }}
              />
            </Card>
          ) : null}

          <div className="grid items-start gap-6 lg:grid-cols-[1.35fr_1fr]">
            <Card className="flex flex-col gap-3 p-5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="text-sm font-semibold">Conversation</span>
                <div role="group" aria-label="Download the transcript" className="flex items-center gap-1.5">
                  <span className="text-xs text-v-muted">Download transcript</span>
                  {(
                    [
                      ["txt", "Text"],
                      ["csv", "CSV"],
                      ["json", "JSON"],
                    ] as const
                  ).map(([format, label]) => (
                    <Button
                      key={format}
                      size="sm"
                      variant="outline"
                      disabled={lines.length === 0}
                      onClick={() => downloadTranscript(format)}
                      aria-label={`Download the transcript as ${label}`}
                    >
                      <Download className="size-3.5" strokeWidth={2} />
                      {label}
                    </Button>
                  ))}
                </div>
              </div>
              {lines.length === 0 ? (
                <p className="text-sm text-v-muted">No conversation was captured.</p>
              ) : (
                <ol className="flex flex-col gap-2">
                  {lines.map((line, i) => (
                    <li key={`${line.speaker}-${line.t_ms}`}>
                      <button
                        type="button"
                        onClick={() => seek(line.t_ms)}
                        aria-current={i === activeLine}
                        className={`flex w-full cursor-pointer flex-col gap-1 rounded-v-md border border-l-[3px] px-3.5 py-2.5 text-left transition-colors ${
                          line.speaker === "agent" ? "border-l-v-accent" : "border-l-v-warning"
                        } ${i === activeLine ? "border-v-line-strong bg-v-soft" : "border-v-line bg-white hover:bg-v-surface-sunk"}`}
                      >
                        <span className="font-mono text-[10px] uppercase tracking-[.12em] text-v-muted">
                          {line.speaker === "agent" ? "Agent" : callerLineLabel(line)} · {(line.t_ms / 1000).toFixed(1)} s
                          {languageMixLabel(line.languages) ? ` · ${languageMixLabel(line.languages)}` : ""}
                        </span>
                        {line.text ? (
                          <span className="text-sm leading-relaxed">{line.text}</span>
                        ) : (
                          <span className="text-sm italic text-v-faint">Transcript not available for this turn</span>
                        )}
                        {line.speaker === "caller" ? (
                          <span className="text-xs font-light text-v-muted">

                            Agent understood: {line.heard ? `“${line.heard}”` : "nothing (no speech recognised)"}
                          </span>
                        ) : null}
                      </button>
                    </li>
                  ))}
                </ol>
              )}
            </Card>

            <div className="flex flex-col gap-6">
              <TestResults results={run.results} legacyVerdict={run.plan ? null : run.verdict} replyStarted={m.reply_started} />

              <Card className="flex flex-col gap-3 p-5">
                <span className="text-sm font-semibold">Event log</span>
                <div className="max-h-72 overflow-y-auto rounded-v-md border border-v-line">
                  <table className="w-full border-collapse text-xs">
                    <tbody>
                      {run.events.map((e, i) => (
                        <tr key={`${e.t_ms}-${e.name}-${i}`} className="border-b border-v-hairline last:border-b-0">
                          <td className="w-16 px-3 py-1.5 text-right font-mono tabular-nums text-v-muted">
                            {(e.t_ms / 1000).toFixed(2)}
                          </td>
                          <td className="px-2 py-1.5 text-v-faint">{e.source === "bot" ? "Agent" : "Caller"}</td>
                          <td className="px-2 py-1.5">
                            {eventLabel(e.name)}
                            {e.text ? <span className="text-v-muted"> — “{e.text}”</span> : null}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </Card>
            </div>
          </div>
        </>
      ) : null}

      <DeleteRunDialog
        run={confirmDelete ? run : null}
        onClose={() => setConfirmDelete(false)}
        onDeleted={() => router.push("/simulator")}
        onError={(message) => onNotify("Couldn't delete", message)}
      />
    </div>
  );
}

function BackLink({ onClick }: { onClick: () => void }) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="flex w-fit cursor-pointer items-center gap-1.5 text-xs text-v-muted transition-colors hover:text-v-accent"
    >
      <ArrowLeft className="size-3.5" strokeWidth={2} />
      All simulations
    </button>
  );
}
