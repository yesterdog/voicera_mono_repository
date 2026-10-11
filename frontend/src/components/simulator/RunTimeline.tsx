"use client";

import { formatMs } from "@/lib/simulator-view";
import type { SimulatorWaveform } from "@/lib/api/simulator";
import {
  clamp,
  labelRows,
  tickStep,
  xToTime,
  type MarkerKind,
  type TimelineMarker,
} from "@/lib/simulator-timeline";

const VIEW_W = 1000;
const VIEW_H = 220;
const AGENT_Y = 100;
const CALLER_Y = 178;
const HALF = 34;

const MARKER_COLOR: Record<MarkerKind, string> = {
  agent_starts: "var(--v-accent)",
  agent_replies: "var(--v-accent)",
  caller_starts: "var(--v-warning)",
  caller_ends: "var(--v-warning)",
  agent_reacts: "var(--v-success)",
  line_cut: "var(--v-success-deep)",
};

interface Props {
  waveform: SimulatorWaveform;
  durationMs: number;
  markers: TimelineMarker[];
  span: { fromMs: number; toMs: number } | null;
  playheadMs: number;
  onSeek: (ms: number) => void;
}

function Bars({ peaks, centreY, colour }: { peaks: number[]; centreY: number; colour: string }) {
  const step = VIEW_W / Math.max(peaks.length, 1);
  return (
    <g fill={colour}>
      {peaks.map((p, i) => {
        if (p <= 0) return null;
        const h = Math.max(p * HALF, 0.9);
        return <rect key={i} x={i * step} y={centreY - h} width={step * 0.78} height={h * 2} rx={0.4} />;
      })}
    </g>
  );
}

/** Two aligned waveforms (agent above, caller below) with the moments that matter marked on top. */
export function RunTimeline({ waveform, durationMs, markers, span, playheadMs, onSeek }: Props) {
  const pct = (ms: number) => (durationMs > 0 ? clamp((ms / durationMs) * 100, 0, 100) : 0);
  const rows = labelRows(markers, durationMs, VIEW_W);
  const step = tickStep(durationMs);
  const ticks: number[] = [];
  for (let t = 0; t <= durationMs; t += step) ticks.push(t);

  function seekFromPointer(e: React.MouseEvent<HTMLDivElement>) {
    const rect = e.currentTarget.getBoundingClientRect();
    onSeek(xToTime(e.clientX - rect.left, durationMs, rect.width));
  }

  function onKeyDown(e: React.KeyboardEvent<HTMLDivElement>) {
    const nudge = { ArrowLeft: -1000, ArrowRight: 1000 }[e.key as "ArrowLeft" | "ArrowRight"];
    if (nudge !== undefined) {
      e.preventDefault();
      onSeek(clamp(playheadMs + nudge, 0, durationMs));
    } else if (e.key === "Home") {
      e.preventDefault();
      onSeek(0);
    } else if (e.key === "End") {
      e.preventDefault();
      onSeek(durationMs);
    }
  }

  return (
    <div className="flex flex-col gap-1.5">
      <div
        role="slider"
        tabIndex={0}
        aria-label="Call timeline"
        aria-valuemin={0}
        aria-valuemax={Math.round(durationMs)}
        aria-valuenow={Math.round(playheadMs)}
        aria-valuetext={`${formatMs(playheadMs)} of ${formatMs(durationMs)}`}
        onClick={seekFromPointer}
        onKeyDown={onKeyDown}
        className="relative h-[220px] cursor-pointer overflow-hidden rounded-v-md border border-v-line bg-v-surface-sunk focus-visible:outline focus-visible:outline-2 focus-visible:outline-v-accent"
      >
        <svg
          viewBox={`0 0 ${VIEW_W} ${VIEW_H}`}
          preserveAspectRatio="none"
          className="absolute inset-0 size-full"
          aria-hidden="true"
        >
          <line x1="0" x2={VIEW_W} y1={AGENT_Y} y2={AGENT_Y} stroke="var(--v-line)" strokeWidth="1" vectorEffect="non-scaling-stroke" />
          <line x1="0" x2={VIEW_W} y1={CALLER_Y} y2={CALLER_Y} stroke="var(--v-line)" strokeWidth="1" vectorEffect="non-scaling-stroke" />
          <Bars peaks={waveform.bot} centreY={AGENT_Y} colour="var(--v-accent)" />
          <Bars peaks={waveform.testbot} centreY={CALLER_Y} colour="var(--v-warning)" />
        </svg>

        <span className="pointer-events-none absolute left-2.5 top-[64px] font-mono text-[9.5px] uppercase tracking-[.14em] text-v-muted">
          Agent
        </span>
        <span className="pointer-events-none absolute left-2.5 top-[142px] font-mono text-[9.5px] uppercase tracking-[.14em] text-v-muted">
          Caller
        </span>

        {span ? (
          <div
            className="pointer-events-none absolute bottom-0 top-14 border-x border-dashed border-v-warning bg-v-warn-tint/70"
            style={{ left: `${pct(span.fromMs)}%`, width: `${pct(span.toMs) - pct(span.fromMs)}%` }}
          >
            <span className="absolute inset-x-0 bottom-1.5 text-center font-mono text-[10px] font-semibold text-v-warn-ink">
              {formatMs(span.toMs - span.fromMs)}
            </span>
          </div>
        ) : null}

        {markers.map((m, i) => (
          <div
            key={`${m.kind}-${m.t_ms}`}
            className="pointer-events-none absolute bottom-0 top-0"
            style={{ left: `${pct(m.t_ms)}%` }}
          >
            <span className="absolute inset-y-0 w-px" style={{ background: MARKER_COLOR[m.kind] }} />
            <span
              className="absolute -translate-x-1/2 whitespace-nowrap rounded-v-sm border bg-white px-1.5 py-0.5 font-mono text-[9px] font-semibold uppercase tracking-[.08em]"
              style={{
                top: 3 + (rows[i] ?? 0) * 17,
                color: MARKER_COLOR[m.kind],
                borderColor: MARKER_COLOR[m.kind],
                left: pct(m.t_ms) < 7 ? "2.5rem" : pct(m.t_ms) > 93 ? "-2.5rem" : 0,
              }}
            >
              {m.label}
            </span>
          </div>
        ))}

        <div
          className="pointer-events-none absolute bottom-0 top-0 w-0.5 bg-v-fg"
          style={{ left: `${pct(playheadMs)}%` }}
        />
      </div>

      <div className="relative h-4 text-v-muted" aria-hidden="true">
        {ticks.map((t) => (
          <span
            key={t}
            className="absolute -translate-x-1/2 font-mono text-[9.5px] tabular-nums"
            style={{ left: `${pct(t)}%` }}
          >
            {t / 1000}s
          </span>
        ))}
      </div>
    </div>
  );
}
