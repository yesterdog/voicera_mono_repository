"use client";

import { useEffect, useState, type ReactNode } from "react";
import { useRouter } from "next/navigation";
import { ArrowLeft, FlaskConical } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { Select } from "@/components/ui/Select";
import { Spinner } from "@/components/ui/Spinner";
import { listAgents } from "@/lib/api-client";
import type { AgentApiResponse } from "@/lib/api-types";
import { ApiError } from "@/lib/api/http";
import { createRun, getCatalogue } from "@/lib/api/simulator";
import {
  draftProblems,
  draftToPlan,
  emptyDraft,
  setTestOn,
  setValue,
  type Catalogue,
  type CatalogueField,
  type PlanDraft,
} from "@/lib/simulator-plan";
import { lengthLabel } from "@/lib/simulator-live";
import { agentLanguageWarning, callerLanguageChoices } from "@/lib/simulator-view";

interface Loaded {
  agents: AgentApiResponse[];
  catalogue: Catalogue;
}

/** Start a call: pick the agent, tick what to test, press Start. Nothing ticked is a smooth call. */
export function NewCall() {
  const router = useRouter();
  const [data, setData] = useState<Loaded | null>(null);
  const [loadError, setLoadError] = useState("");
  const [agentChoice, setAgentChoice] = useState<string | null>(null);
  const [languageChoice, setLanguageChoice] = useState<string | null>(null);
  const [lengthChoice, setLengthChoice] = useState<number | null>(null);
  const [ticks, setTicks] = useState<PlanDraft["tests"] | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    Promise.all([listAgents(), getCatalogue()])
      .then(([agents, catalogue]) => {
        if (!cancelled) setData({ agents: agents.filter((a) => !a.archived), catalogue });
      })
      .catch((err) => {
        if (!cancelled) setLoadError(err instanceof Error ? err.message : "Couldn't load the page.");
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const catalogue = data?.catalogue;
  const agents = data?.agents ?? [];
  const agentId = agentChoice ?? agents[0]?.agent_id ?? "";
  const agent = agents.find((a) => a.agent_id === agentId);

  const choices = callerLanguageChoices(agent?.config.language, catalogue?.call.languages ?? []);
  const picked = choices.options.find((o) => o.code === languageChoice && o.supported);
  const language = picked?.code ?? choices.defaultCode;
  const hasAgentLanguages = choices.options.some((o) => o.agentLanguage);
  const languageWarning = language ? agentLanguageWarning(agent?.config.language, language) : null;

  const base = catalogue && language ? emptyDraft(catalogue, language) : null;
  const draft: PlanDraft | null = base
    ? { ...base, lengthS: lengthChoice ?? base.lengthS, tests: ticks ?? base.tests }
    : null;
  const problems = draft && catalogue ? draftProblems(draft, catalogue) : {};
  const ticked = draft ? Object.values(draft.tests).filter((t) => t.on).length : 0;

  async function start() {
    if (!draft || !catalogue || !agentId || Object.keys(problems).length > 0) return;
    setSubmitting(true);
    setError("");
    try {
      const run = await createRun({ agent_id: agentId, plan: draftToPlan(draft, catalogue) });
      router.push(`/simulator/${run.run_id}`);
    } catch (err) {
      setError(err instanceof ApiError || err instanceof Error ? err.message : "Couldn't start the call.");
      setSubmitting(false);
    }
  }

  return (
    <div className="flex max-w-3xl flex-col gap-6">
      <div className="flex flex-col gap-4 border-b border-v-line pb-6">
        <button
          type="button"
          onClick={() => router.push("/simulator")}
          className="flex w-fit cursor-pointer items-center gap-1.5 text-xs text-v-muted transition-colors hover:text-v-accent"
        >
          <ArrowLeft className="size-3.5" strokeWidth={2} />
          All simulations
        </button>
        <div className="flex flex-col gap-2">
          <h1 className="text-3xl font-semibold tracking-tight">New call</h1>
          <p className="max-w-[70ch] text-sm font-light leading-relaxed text-v-muted-2">
            A simulated caller phones your agent. By default it just listens, so the call is smooth. Tick what
            you want tested, and step in yourself at any time while the call runs.
          </p>
        </div>
      </div>

      {!data && !loadError ? (
        <div className="flex items-center gap-2 text-sm text-v-muted">
          <Spinner light={false} /> Loading…
        </div>
      ) : loadError ? (
        <div role="alert" className="rounded-v-md border border-v-danger-line bg-v-danger-pale px-4 py-3 text-sm text-v-danger">
          {loadError}
        </div>
      ) : agents.length === 0 ? (
        <div className="rounded-v-md border border-dashed border-v-line p-6 text-center text-sm text-v-muted">
          You have no active agents to call. Create one first.
        </div>
      ) : catalogue && draft ? (
        <>
          <Card className="grid gap-5 p-5 sm:grid-cols-3">
            <Field label="Agent">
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
            </Field>
            <Field label="Caller language">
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
            </Field>
            <Field label="Call length">
              <Select
                aria-label="Call length"
                value={String(draft.lengthS)}
                onChange={(e) => setLengthChoice(Number(e.target.value))}
              >
                {catalogue.call.length_s.options.map((seconds) => (
                  <option key={seconds} value={seconds}>
                    {lengthLabel(seconds)}
                  </option>
                ))}
              </Select>
            </Field>
            <p className="text-xs font-light text-v-muted sm:col-span-3">
              The agent&apos;s own languages come first; pick another to see how it copes with a caller it was not
              built for. You can add time while the call runs, up to {catalogue.call.length_s.max / 60} minutes in all.
            </p>
            {language && languageWarning ? (
              <p role="note" className="text-xs text-v-warning-deep sm:col-span-3">
                {languageWarning}
              </p>
            ) : null}
          </Card>

          <fieldset className="flex flex-col gap-3">
            <legend className="mb-1 text-sm font-semibold">What to test</legend>
            {catalogue.tests.map((test) => {
              const state = draft.tests[test.id];
              return (
                <Card key={test.id} className={`flex flex-col gap-3 p-4 ${state.on ? "border-v-accent bg-v-pale" : ""}`}>
                  <label className="flex cursor-pointer items-start gap-3">
                    <input
                      type="checkbox"
                      className="mt-1 accent-[var(--v-accent)]"
                      checked={state.on}
                      onChange={(e) => setTicks(setTestOn(draft, test.id, e.target.checked).tests)}
                    />
                    <span className="flex flex-col gap-0.5">
                      <span className="text-sm font-semibold">{test.label}</span>
                      <span className="text-xs font-light leading-relaxed text-v-muted-2">{test.description}</span>
                    </span>
                  </label>
                  {state.on && test.settings.length > 0 ? (
                    <details className="ml-7">
                      <summary className="cursor-pointer text-xs text-v-muted hover:text-v-accent">Settings</summary>
                      <div className="mt-3 flex flex-col gap-3">
                        {test.settings.map((field) => (
                          <SettingInput
                            key={field.key}
                            field={field}
                            value={state.values[field.key] ?? ""}
                            problem={problems[`${test.id}.${field.key}`]}
                            onChange={(value) => setTicks(setValue(draft, test.id, field.key, value).tests)}
                          />
                        ))}
                      </div>
                    </details>
                  ) : null}
                </Card>
              );
            })}
            <p className="text-xs font-light text-v-muted">
              {ticked === 0
                ? "Nothing ticked: a smooth call. The caller listens and never interrupts."
                : `${ticked} ${ticked === 1 ? "test" : "tests"} ticked. They run by themselves; stepping in yourself pauses the ones that have not run yet.`}
            </p>
          </fieldset>

          <p className="rounded-v-md bg-v-pale px-3.5 py-2.5 text-xs font-light leading-relaxed text-v-muted-2">
            The caller&apos;s voice uses your organisation&apos;s Sarvam key (Integrations), and the agent runs with its
            own providers, so a call uses a little of both quotas.
          </p>

          {error ? (
            <div role="alert" className="rounded-v-md border border-v-danger-line bg-v-danger-pale px-4 py-3 text-sm text-v-danger">
              {error}
            </div>
          ) : null}

          <div className="flex gap-2">
            <Button onClick={start} disabled={submitting || !agentId || !language || Object.keys(problems).length > 0}>
              {submitting ? <Spinner /> : <FlaskConical className="size-4" strokeWidth={1.9} />}
              Start call
            </Button>
            <Button variant="ghost" onClick={() => router.push("/simulator")}>
              Cancel
            </Button>
          </div>
        </>
      ) : null}
    </div>
  );
}

function Field({ label, children }: { label: string; children: ReactNode }) {
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-[13px] font-medium text-v-body">{label}</span>
      {children}
    </label>
  );
}

/** One setting of a test, drawn from the catalogue, so a new test needs no page code. */
function SettingInput({
  field,
  value,
  problem,
  onChange,
}: {
  field: CatalogueField;
  value: string;
  problem?: string;
  onChange: (value: string) => void;
}) {
  const seconds = field.type === "milliseconds";
  return (
    <label className="flex flex-col gap-1.5">
      <span className="text-xs font-medium text-v-body">
        {field.label}
        {seconds ? " (seconds)" : ""}
      </span>
      <input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        inputMode={seconds ? "decimal" : undefined}
        maxLength={field.max_length}
        aria-invalid={problem ? true : undefined}
        className="rounded-v-md border border-v-line bg-white px-3 py-2 text-sm"
      />
      {field.help ? <span className="text-xs font-light text-v-muted">{field.help}</span> : null}
      {problem ? <span className="text-xs text-v-danger">{problem}</span> : null}
    </label>
  );
}
