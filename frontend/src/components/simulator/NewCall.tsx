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
import { draftToPlan, emptyDraft, type Catalogue, type PlanDraft } from "@/lib/simulator-plan";
import { lengthLabel } from "@/lib/simulator-live";
import { agentLanguageWarning, callerLanguageChoices } from "@/lib/simulator-view";

interface Loaded {
  agents: AgentApiResponse[];
  catalogue: Catalogue;
}

/** Start a call: pick the agent, the caller's language and the length, press Start. Everything else happens during the call. */
export function NewCall() {
  const router = useRouter();
  const [data, setData] = useState<Loaded | null>(null);
  const [loadError, setLoadError] = useState("");
  const [agentChoice, setAgentChoice] = useState<string | null>(null);
  const [languageChoice, setLanguageChoice] = useState<string | null>(null);
  const [lengthChoice, setLengthChoice] = useState<number | null>(null);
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
  const draft: PlanDraft | null = base ? { ...base, lengthS: lengthChoice ?? base.lengthS } : null;

  async function start() {
    if (!draft || !catalogue || !agentId) return;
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
            A simulated caller phones your agent and listens to the whole call. While it runs you can barge in
            yourself at any time, or switch on an automatic barge-in.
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
            <Button onClick={start} disabled={submitting || !agentId || !language}>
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
