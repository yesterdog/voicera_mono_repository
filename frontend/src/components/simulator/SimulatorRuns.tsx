"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { Eye, FlaskConical, RefreshCw, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { MultiSelect } from "@/components/ui/MultiSelect";
import { Select } from "@/components/ui/Select";
import { Spinner } from "@/components/ui/Spinner";
import { useAuth } from "@/components/AuthProvider";
import { HistoryDateFilter } from "@/components/dashboard/HistoryDateFilter";
import { DeleteRunDialog } from "@/components/simulator/DeleteRunDialog";
import { RunSimulationDialog } from "@/components/simulator/RunSimulationDialog";
import { VerdictBadge } from "@/components/simulator/VerdictBadge";
import { listAgents } from "@/lib/api-client";
import type { AgentApiResponse } from "@/lib/api-types";
import {
  listCreators,
  listRuns,
  rangeToParams,
  type SimulatorCreator,
  type SimulatorRunSummary,
} from "@/lib/api/simulator";
import { formatDateTime } from "@/lib/format";
import { formatMs, languageLabel, runIsActive } from "@/lib/simulator-view";
import { useDateRangeFilter } from "@/lib/use-date-range-filter";

const PAGE_SIZE = 20;
const POLL_MS = 3000;
const LANGUAGE_OPTIONS = [
  { value: "hi", label: "Hindi" },
  { value: "mr", label: "Marathi" },
];

interface Props {
  onNotify: (title: string, note: string) => void;
}

export function SimulatorRuns({ onNotify }: Props) {
  const router = useRouter();
  const { session } = useAuth();
  const myEmail = session?.email ?? "";

  const dateFilter = useDateRangeFilter();
  const [createdBy, setCreatedBy] = useState(""); // "" = everyone, "me" = my runs, else an email
  const [languages, setLanguages] = useState<string[]>([]);
  const [verdict, setVerdict] = useState("");
  const [status, setStatus] = useState("");
  const [agentId, setAgentId] = useState("");
  const [offset, setOffset] = useState(0);

  const [runs, setRuns] = useState<SimulatorRunSummary[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [reloadToken, setReloadToken] = useState(0);
  const [creators, setCreators] = useState<SimulatorCreator[]>([]);
  const [agents, setAgents] = useState<AgentApiResponse[]>([]);

  const [runOpen, setRunOpen] = useState(false);
  const [toDelete, setToDelete] = useState<SimulatorRunSummary | null>(null);

  const hasRows = useRef(false);
  const applied = dateFilter.applied;

  useEffect(() => {
    listCreators().then(setCreators).catch(() => setCreators([]));
    listAgents().then(setAgents).catch(() => setAgents([]));
  }, [reloadToken]);

  const query = useMemo(
    () => ({
      ...rangeToParams(applied),
      createdBy: createdBy === "me" ? myEmail : createdBy,
      agentId,
      languages,
      statuses: status ? [status] : [],
      verdicts: verdict ? [verdict] : [],
      limit: PAGE_SIZE,
      offset,
    }),
    [applied, createdBy, myEmail, agentId, languages, status, verdict, offset],
  );

  useEffect(() => {
    let cancelled = false;
    // Only the first load of a view shows the spinner; polling refreshes quietly.
    if (!hasRows.current) setLoading(true);
    listRuns(query)
      .then((res) => {
        if (cancelled) return;
        setRuns(res.runs);
        setTotal(res.total);
        setLoadError("");
        hasRows.current = true;
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : "Couldn't load simulations.");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [query, reloadToken]);

  // Keep in-progress runs fresh.
  const anyActive = runs.some((r) => runIsActive(r.status));
  useEffect(() => {
    if (!anyActive) return;
    const id = window.setTimeout(() => setReloadToken((n) => n + 1), POLL_MS);
    return () => window.clearTimeout(id);
  }, [anyActive, runs, reloadToken]);

  const resetPaging = useCallback(() => {
    hasRows.current = false;
    setOffset(0);
  }, []);

  const filtersActive = Boolean(
    applied || createdBy || languages.length || verdict || status || agentId,
  );

  const rangeEnd = offset + runs.length;

  return (
    <div className="flex flex-col gap-6">
      <div className="flex flex-wrap items-end justify-between gap-4 border-b border-v-line pb-6">
        <div className="flex flex-col gap-2">
          <span className="font-mono text-[10px] uppercase tracking-[.16em] text-v-muted">Quality</span>
          <h1 className="text-3xl font-semibold tracking-tight">Simulator</h1>
          <p className="max-w-[70ch] text-sm font-light leading-relaxed text-v-muted-2">
            A simulated caller talks to your agent and checks how it behaves when interrupted: does it stop,
            how fast, and does it answer. The caller speaks nine Indian languages and English, and can mix them.
          </p>
        </div>
        <Button onClick={() => setRunOpen(true)}>
          <FlaskConical className="size-4" strokeWidth={1.9} />
          Run simulation
        </Button>
      </div>

      <div className="sticky top-0 z-30 flex flex-wrap items-center gap-x-4 gap-y-3 rounded-v-md border border-v-line bg-white p-3.5 shadow-[var(--v-shadow-card)]">
        <HistoryDateFilter
          preset={dateFilter.preset}
          draftFrom={dateFilter.draftFrom}
          draftTo={dateFilter.draftTo}
          canApply={dateFilter.canApply}
          onPresetChange={(p) => {
            dateFilter.selectPreset(p);
            resetPaging();
          }}
          onDraftFromChange={dateFilter.setDraftFrom}
          onDraftToChange={dateFilter.setDraftTo}
          onApply={() => {
            dateFilter.applyCustom();
            resetPaging();
          }}
        />

        <div className="flex shrink-0 items-center gap-2">
          <span className="text-[13px] font-medium text-v-body">Created by</span>
          <Select
            size="sm"
            aria-label="Created by"
            className="!h-9 !py-0"
            value={createdBy}
            onChange={(e) => {
              setCreatedBy(e.target.value);
              resetPaging();
            }}
          >
            <option value="">Everyone</option>
            <option value="me">Me</option>
            {creators
              .filter((c) => c.email.toLowerCase() !== myEmail.toLowerCase())
              .map((c) => (
                <option key={c.email} value={c.email}>
                  {c.email} ({c.count})
                </option>
              ))}
          </Select>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <span className="text-[13px] font-medium text-v-body">Language</span>
          <MultiSelect
            label="Language"
            options={LANGUAGE_OPTIONS}
            value={languages}
            allLabel="All languages"
            onChange={(next) => {
              setLanguages(next);
              resetPaging();
            }}
          />
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <span className="text-[13px] font-medium text-v-body">Result</span>
          <Select
            size="sm"
            aria-label="Result"
            className="!h-9 !py-0"
            value={verdict}
            onChange={(e) => {
              setVerdict(e.target.value);
              resetPaging();
            }}
          >
            <option value="">All</option>
            <option value="pass">Passed</option>
            <option value="fail">Failed</option>
            <option value="warn">Warning</option>
            <option value="invalid">Invalid test</option>
          </Select>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          <span className="text-[13px] font-medium text-v-body">Status</span>
          <Select
            size="sm"
            aria-label="Status"
            className="!h-9 !py-0"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              resetPaging();
            }}
          >
            <option value="">All</option>
            <option value="queued">Queued</option>
            <option value="running">Running</option>
            <option value="completed">Completed</option>
            <option value="failed">Run failed</option>
          </Select>
        </div>

        {agents.length > 0 ? (
          <div className="flex shrink-0 items-center gap-2">
            <span className="text-[13px] font-medium text-v-body">Agent</span>
            <Select
              size="sm"
              aria-label="Agent"
              className="!h-9 !py-0"
              value={agentId}
              onChange={(e) => {
                setAgentId(e.target.value);
                resetPaging();
              }}
            >
              <option value="">All agents</option>
              {agents.map((a) => (
                <option key={a.agent_id} value={a.agent_id}>
                  {a.name}
                </option>
              ))}
            </Select>
          </div>
        ) : null}

        <button
          type="button"
          aria-label="Refresh"
          onClick={() => setReloadToken((n) => n + 1)}
          className="ml-auto flex size-9 cursor-pointer items-center justify-center rounded-full border border-v-line bg-white text-v-muted transition-colors hover:border-v-accent hover:text-v-accent"
        >
          <RefreshCw className="size-3.5" strokeWidth={2} />
        </button>
      </div>

      {loadError ? (
        <div role="alert" className="rounded-v-md border border-v-danger-line bg-v-danger-pale px-4 py-3 text-sm text-v-danger">
          {loadError}
        </div>
      ) : null}

      {loading ? (
        <div className="flex items-center gap-2 text-sm text-v-muted">
          <Spinner light={false} /> Loading simulations…
        </div>
      ) : runs.length === 0 ? (
        <div className="flex flex-col items-center gap-1 rounded-v-md border border-dashed border-v-line bg-white p-12 text-center">
          <span className="text-sm font-semibold">
            {filtersActive ? "No matching simulations" : "No simulations yet"}
          </span>
          <span className="text-xs font-light text-v-muted">
            {filtersActive
              ? "Try a wider date range or clear some filters."
              : "Run one to see how your agent handles being interrupted."}
          </span>
        </div>
      ) : (
        <div className="overflow-x-auto rounded-v-md border border-v-line bg-white">
          <table className="w-full min-w-[980px] border-collapse text-sm">
            <thead>
              <tr className="border-b border-v-line text-left font-mono text-[10px] uppercase tracking-[.1em] text-v-muted">
                <th className="px-4 py-3 font-medium">Result</th>
                <th className="px-4 py-3 font-medium">Scenario</th>
                <th className="px-4 py-3 font-medium">Agent</th>
                <th className="px-4 py-3 font-medium">Language</th>
                <th className="px-4 py-3 font-medium">Agent reacted</th>
                <th className="px-4 py-3 font-medium">Line quiet</th>
                <th className="px-4 py-3 font-medium">Created by</th>
                <th className="px-4 py-3 font-medium">When</th>
                <th className="px-4 py-3 font-medium" />
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => {
                const mine = r.created_by.toLowerCase() === myEmail.toLowerCase();
                return (
                  <tr
                    key={r.run_id}
                    className="cursor-pointer border-b border-v-line transition-colors last:border-b-0 hover:bg-v-surface-sunk"
                    onClick={() => router.push(`/simulator/${r.run_id}`)}
                  >
                    <td className="px-4 py-3">
                      <VerdictBadge status={r.status} verdict={r.verdict_status} />
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 font-medium">{r.preset_label}</td>
                    <td className="px-4 py-3">{r.agent_name}</td>
                    <td className="px-4 py-3 text-v-muted">{languageLabel(r.language)}</td>
                    <td className="whitespace-nowrap px-4 py-3 tabular-nums text-v-muted">{formatMs(r.signal_latency_ms)}</td>
                    <td className="whitespace-nowrap px-4 py-3 tabular-nums text-v-muted">{formatMs(r.stop_latency_ms)}</td>
                    <td className="px-4 py-3 text-v-muted">
                      {r.created_by}
                      {mine ? <span className="ml-1.5 text-[11px] text-v-faint">(you)</span> : null}
                    </td>
                    <td className="whitespace-nowrap px-4 py-3 text-v-muted">{formatDateTime(r.created_at)}</td>
                    <td className="px-4 py-3" onClick={(e) => e.stopPropagation()}>
                      <span className="flex justify-end gap-2">
                        <Button variant="outline" size="sm" onClick={() => router.push(`/simulator/${r.run_id}`)}>
                          <Eye className="size-3.5" strokeWidth={1.9} />
                          View
                        </Button>
                        {r.can_manage ? (
                          <Button
                            variant="danger-outline"
                            size="sm"
                            aria-label={`Delete ${r.preset_label} on ${r.agent_name}`}
                            onClick={() => setToDelete(r)}
                          >
                            <Trash2 className="size-3.5" strokeWidth={1.9} />
                          </Button>
                        ) : null}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {!loading && total > PAGE_SIZE ? (
        <div className="flex items-center justify-between gap-3 text-xs text-v-muted">
          <span>
            {offset + 1}–{rangeEnd} of {total}
          </span>
          <div className="flex gap-2">
            <Button variant="ghost" size="sm" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}>
              Previous
            </Button>
            <Button variant="ghost" size="sm" disabled={rangeEnd >= total} onClick={() => setOffset(offset + PAGE_SIZE)}>
              Next
            </Button>
          </div>
        </div>
      ) : null}

      <RunSimulationDialog
        open={runOpen}
        onClose={() => setRunOpen(false)}
        onCreated={(run) => {
          setRunOpen(false);
          router.push(`/simulator/${run.run_id}`);
        }}
      />

      <DeleteRunDialog
        run={toDelete}
        onClose={() => setToDelete(null)}
        onDeleted={(run) => {
          onNotify("Simulation deleted", `${run.preset_label} on ${run.agent_name} was removed.`);
          setToDelete(null);
          setReloadToken((n) => n + 1);
        }}
        onError={(message) => onNotify("Couldn't delete", message)}
      />
    </div>
  );
}
