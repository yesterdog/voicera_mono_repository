/** Turning a call's conversation into a file: plain text, a spreadsheet, or structured data. */
import type { ConversationLine } from "@/lib/simulator-timeline";
import { callerLineLabel, languageLabel } from "@/lib/simulator-view";

export interface ExportRun {
  run_id: string;
  agent_name: string;
  language: string;
  created_at: string;
  tests: string[];
  plan: unknown;
  results: { test: string; source: string; status: string; failure_reason: string | null }[];
}

/** m:ss.s, so a time in the file matches the one on the page. */
export function formatTimestamp(ms: number): string {
  const tenths = Math.max(0, Math.round(ms / 100));
  const minutes = Math.floor(tenths / 600);
  const seconds = Math.floor((tenths % 600) / 10);
  return `${minutes}:${String(seconds).padStart(2, "0")}.${tenths % 10}`;
}

/** "Agent", or "Caller (barge-in test)" and the like for the caller's different kinds of line. */
function speaker(line: ConversationLine): string {
  if (line.speaker === "agent") return "Agent";
  return callerLineLabel(line).replace(/^Caller · (.*)$/, "Caller ($1)");
}

export function toText(run: ExportRun, lines: ConversationLine[]): string {
  const started = run.created_at.replace(/\.\d+Z$/, "Z");
  const out = [
    "Simulator call transcript",
    `Agent: ${run.agent_name}`,
    `Language: ${languageLabel(run.language)}`,
    `Started: ${started}`,
    "",
  ];
  for (const line of lines) {
    out.push(`[${formatTimestamp(line.t_ms)}] ${speaker(line)}: ${line.text ?? "(transcript not available)"}`);
    if (line.speaker === "caller" && line.heard) out.push(`    Agent understood: ${line.heard}`);
  }
  return out.join("\n") + "\n";
}

function csvCell(value: string): string {
  return /[",\r\n]/.test(value) ? `"${value.replace(/"/g, '""')}"` : value;
}

/** UTF-8 with a byte-order mark, because a spreadsheet otherwise garbles Hindi. */
export function toCsv(lines: ConversationLine[]): string {
  const rows = [["time_s", "speaker", "kind", "text", "agent_understood", "languages"]];
  for (const line of lines) {
    rows.push([
      (line.t_ms / 1000).toFixed(1),
      line.speaker,
      line.kind ?? "",
      line.text ?? "",
      line.heard ?? "",
      (line.languages ?? []).join("+"),
    ]);
  }
  return "﻿" + rows.map((r) => r.map(csvCell).join(",")).join("\r\n") + "\r\n";
}

export function toJson(run: ExportRun, lines: ConversationLine[]): string {
  return JSON.stringify(
    {
      run: {
        run_id: run.run_id,
        agent: run.agent_name,
        language: run.language,
        started_at: run.created_at,
        tests: run.tests,
        plan: run.plan,
      },
      lines: lines.map((l) => ({
        t_ms: l.t_ms,
        speaker: l.speaker,
        kind: l.kind ?? null,
        source: l.source ?? null,
        text: l.text,
        agent_understood: l.heard ?? null,
        languages: l.languages ?? [],
      })),
      results: run.results.map((r) => ({
        test: r.test,
        source: r.source,
        status: r.status,
        failure_reason: r.failure_reason,
      })),
    },
    null,
    2,
  );
}

/** Save ``content`` as a file in the browser. */
export function downloadTextFile(name: string, content: string, mime: string): void {
  const url = URL.createObjectURL(new Blob([content], { type: `${mime};charset=utf-8` }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
