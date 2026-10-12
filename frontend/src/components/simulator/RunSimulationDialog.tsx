"use client";

import { useEffect, useState } from "react";
import { FlaskConical } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Dialog, DialogHeader } from "@/components/ui/Dialog";
import { Select } from "@/components/ui/Select";
import { Spinner } from "@/components/ui/Spinner";
import { listAgents } from "@/lib/api-client";
import { ApiError } from "@/lib/api/http";
import { createRun, listPresets, type SimulatorPreset, type SimulatorRunSummary } from "@/lib/api/simulator";
import type { AgentApiResponse } from "@/lib/api-types";
import { DEFAULT_LENGTH_S, LENGTH_OPTIONS_S, MAX_CALL_S, lengthLabel } from "@/lib/simulator-live";
import { agentLanguageWarning, callerLanguageChoices, languageLabel } from "@/lib/simulator-view";

interface Props {
  open: boolean;
  onClose: () => void;
  onCreated: (run: SimulatorRunSummary) => void;
}

/** Pick an agent, a scenario and a language, then queue a simulated call. */
export function RunSimulationDialog({ open, onClose, onCreated }: Props) {
  return (
    <Dialog open={open} onClose={onClose} widthClassName="max-w-xl">
      <DialogHeader
        title="Run a simulation"
        subtitle="A simulated caller talks to your agent and we check how it behaves."
        onClose={onClose}
      />
      {/* Mounted only while open, so every opening starts fresh and loads current agents. */}
      <RunSimulationForm onClose={onClose} onCreated={onCreated} />
    </Dialog>
  );
}

interface Loaded {
  agents: AgentApiResponse[];
  presets: SimulatorPreset[];
}

function RunSimulationForm({ onClose, onCreated }: Omit<Props, "open">) {
  const [data, setData] = useState<Loaded | null>(null);
  const [loadError, setLoadError] = useState("");
  const [agentChoice, setAgentChoice] = useState<string | null>(null);
  const [presetChoice, setPresetChoice] = useState<string | null>(null);
  const [languageChoice, setLanguageChoice] = useState<string | null>(null);
  const [lengthChoice, setLengthChoice] = useState<number | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    Promise.all([listAgents(), listPresets()])
      .then(([agents, presets]) => {
        if (!cancelled) setData({ agents: agents.filter((a) => !a.archived), presets });
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : "Couldn't load agents.");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const loading = data === null && !loadError;
  const agents = data?.agents ?? [];
  const presets = data?.presets ?? [];
  const agentId = agentChoice ?? agents[0]?.agent_id ?? "";
  const presetId = presetChoice ?? presets[0]?.id ?? "";
  const agent = agents.find((a) => a.agent_id === agentId);
  const preset = presets.find((p) => p.id === presetId);

  // The caller speaks one of the languages the agent is configured for (its primary one if the
  // simulator can speak it); the others stay visible but cannot be chosen.
  const supported = preset?.languages ?? ["hi", "mr"];
  const choices = callerLanguageChoices(agent?.config.language, supported);
  const picked = choices.options.find((o) => o.code === languageChoice && o.supported);
  const language = picked?.code ?? choices.defaultCode;
  const hasAgentLanguages = choices.options.some((o) => o.agentLanguage);
  const languageWarning = language ? agentLanguageWarning(agent?.config.language, language) : null;

  const steered = preset?.kind === "steered";
  const lengthS = lengthChoice ?? DEFAULT_LENGTH_S;

  async function submit() {
    if (!agentId || !presetId || !language) return;
    setSubmitting(true);
    setError("");
    try {
      onCreated(
        await createRun({
          agent_id: agentId,
          preset: presetId,
          language,
          ...(steered ? { max_duration_s: lengthS } : {}),
        }),
      );
    } catch (err) {
      setError(err instanceof ApiError || err instanceof Error ? err.message : "Couldn't start the run.");
      setSubmitting(false);
    }
  }

  return (
    <div className="flex flex-col gap-5 p-5">
      {loading ? (
        <div className="flex items-center gap-2 text-sm text-v-muted">
          <Spinner light={false} /> Loading…
        </div>
      ) : loadError ? (
        <div role="alert" className="rounded-v-md border border-v-danger-line bg-v-danger-pale px-4 py-3 text-sm text-v-danger">
          {loadError}
        </div>
      ) : agents.length === 0 ? (
        <div className="rounded-v-md border border-dashed border-v-line p-6 text-center text-sm text-v-muted">
          You have no active agents to simulate. Create one first.
        </div>
      ) : (
        <>
          <label className="flex flex-col gap-1.5">
            <span className="text-[13px] font-medium text-v-body">Agent</span>
            <Select
              aria-label="Agent"
              value={agentId}
              onChange={(e) => {
                setAgentChoice(e.target.value);
                setLanguageChoice(null);
              }}
            >
              {agents.map((a) => (
                <option key={a.agent_id} value={a.agent_id}>
                  {a.name}
                </option>
              ))}
            </Select>
          </label>

          <fieldset className="flex flex-col gap-2">
            <legend className="mb-1 text-[13px] font-medium text-v-body">Scenario</legend>
            {presets.map((p) => (
              <label
                key={p.id}
                className={`flex cursor-pointer items-start gap-3 rounded-v-md border p-3.5 transition-colors ${
                  p.id === presetId ? "border-v-accent bg-v-pale" : "border-v-line hover:border-v-line-strong"
                }`}
              >
                <input
                  type="radio"
                  name="preset"
                  className="mt-1 accent-[var(--v-accent)]"
                  checked={p.id === presetId}
                  onChange={() => {
                    setPresetChoice(p.id);
                    setLanguageChoice(null);
                  }}
                />
                <span className="flex flex-col gap-0.5">
                  <span className="text-sm font-semibold">{p.label}</span>
                  <span className="text-xs font-light leading-relaxed text-v-muted-2">{p.description}</span>
                </span>
              </label>
            ))}
          </fieldset>

          <label className="flex flex-col gap-1.5">
            <span className="text-[13px] font-medium text-v-body">Caller language</span>
            <Select aria-label="Caller language" value={language ?? ""} onChange={(e) => setLanguageChoice(e.target.value)}>
              {choices.options.map((o) => (
                <option key={o.code} value={o.code} disabled={!o.supported}>
                  {!o.supported
                    ? `${o.label} (not available yet)`
                    : o.agentLanguage || !hasAgentLanguages
                      ? o.label
                      : `${o.label} (not configured on this agent)`}
                </option>
              ))}
            </Select>
            {language === null ? (
              <span role="alert" className="text-xs text-v-danger">
                None of this agent&apos;s languages can be simulated yet. Supported:{" "}
                {supported.map(languageLabel).join(", ")}.
              </span>
            ) : (
              <span className="text-xs font-light text-v-muted">
                The agent&apos;s own languages come first. You can also pick another one to see how the agent
                copes with a caller it was not built for.
              </span>
            )}
            {language && languageWarning ? (
              <span role="note" className="text-xs text-v-warning-deep">
                {languageWarning}
              </span>
            ) : null}
          </label>

          {steered ? (
            <label className="flex flex-col gap-1.5">
              <span className="text-[13px] font-medium text-v-body">Call length</span>
              <Select aria-label="Call length" value={String(lengthS)} onChange={(e) => setLengthChoice(Number(e.target.value))}>
                {LENGTH_OPTIONS_S.map((seconds) => (
                  <option key={seconds} value={seconds}>
                    {lengthLabel(seconds)}
                  </option>
                ))}
              </Select>
              <span className="text-xs font-light text-v-muted">
                The call ends when this time is up. You can add time while it is running, up to{" "}
                {MAX_CALL_S / 60} minutes in all.
              </span>
            </label>
          ) : null}

          <p className="rounded-v-md bg-v-pale px-3.5 py-2.5 text-xs font-light leading-relaxed text-v-muted-2">
            The caller&apos;s voice uses your organisation&apos;s Sarvam key (Integrations), and the agent runs
            with its own providers, so a run uses a little of both quotas.{" "}
            {steered
              ? "An assisted call lasts until you end it or its time runs out."
              : "It takes about 10–30 seconds."}
          </p>
        </>
      )}

      {error ? (
        <div role="alert" className="rounded-v-md border border-v-danger-line bg-v-danger-pale px-4 py-3 text-sm text-v-danger">
          {error}
        </div>
      ) : null}

      <div className="flex justify-end gap-2">
        <Button variant="ghost" onClick={onClose}>
          Cancel
        </Button>
        <Button onClick={submit} disabled={submitting || loading || !agentId || !presetId || !language}>
          {submitting ? <Spinner /> : <FlaskConical className="size-4" strokeWidth={1.9} />}
          Start simulation
        </Button>
      </div>
    </div>
  );
}
