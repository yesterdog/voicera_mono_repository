"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/Button";
import { VerdictBadge } from "@/components/simulator/VerdictBadge";
import { getCatalogue, type SimulatorCommand } from "@/lib/api/simulator";
import type { LiveState } from "@/lib/simulator-live";
import {
  armCommand,
  draftProblems,
  emptyDraft,
  liveBehaviours,
  setTestOn,
  setValue,
  type Catalogue,
  type CatalogueField,
  type PlanDraft,
} from "@/lib/simulator-plan";
import { resultSummary, testLabel } from "@/lib/simulator-view";

interface Props {
  language: string;
  state: LiveState;
  /** Whether the person can send commands right now. */
  enabled: boolean;
  send: (command: SimulatorCommand) => Promise<void>;
}

/** Behaviours that can be switched on during the call, each with its settings, and what they found so far. */
export function LiveBehaviours({ language, state, enabled, send }: Props) {
  const [catalogue, setCatalogue] = useState<Catalogue | null>(null);
  const [draft, setDraft] = useState<PlanDraft | null>(null);

  useEffect(() => {
    let cancelled = false;
    getCatalogue()
      .then((c) => {
        if (cancelled) return;
        setCatalogue(c);
        setDraft(emptyDraft(c, language));
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [language]);

  if (!catalogue || !draft) return null;
  const behaviours = liveBehaviours(catalogue);

  return (
    <div className="flex flex-col gap-4">
      <label className="flex cursor-pointer items-start gap-3 rounded-v-md border border-v-line p-3.5">
        <input
          type="checkbox"
          className="mt-1 accent-[var(--v-accent)]"
          checked={state.armed.respond}
          disabled={!enabled}
          onChange={(e) => void send({ type: "respond", on: e.target.checked })}
        />
        <span className="flex flex-col gap-0.5">
          <span className="text-sm font-semibold">Reply to the agent</span>
          <span className="text-xs font-light leading-relaxed text-v-muted-2">
            After each agent turn the caller says a short reply, never over the agent, so the call goes on. Untick it to
            listen in silence; an agent usually hangs up on a silent line after about half a minute.
          </span>
        </span>
      </label>
      {behaviours.map((test) => {
        const armed = test.id === "barge_in" ? state.armed.barge_in : null;
        const problems = draftProblems(setTestOn(draft, test.id, true), catalogue);
        const apply = (on: boolean) => send(armCommand(draft, catalogue, test.id, on));
        return (
          <div
            key={test.id}
            className={`flex flex-col gap-3 rounded-v-md border p-3.5 ${armed ? "border-v-accent bg-v-pale" : "border-v-line"}`}
          >
            <label className="flex cursor-pointer items-start gap-3">
              <input
                type="checkbox"
                className="mt-1 accent-[var(--v-accent)]"
                checked={armed !== null}
                disabled={!enabled || (!armed && Object.keys(problems).length > 0)}
                onChange={(e) => void apply(e.target.checked)}
              />
              <span className="flex flex-col gap-0.5">
                <span className="text-sm font-semibold">Automatic {test.label.toLowerCase()}</span>
                <span className="text-xs font-light leading-relaxed text-v-muted-2">
                  {test.id === "barge_in"
                    ? "While ticked, the caller interrupts every agent turn that lasts long enough, and each one gets its own result."
                    : test.description}
                </span>
              </span>
            </label>
            {test.settings.length > 0 ? (
              <div className="ml-7 flex flex-col gap-3">
                {test.settings.map((field) => (
                  <SettingInput
                    key={field.key}
                    field={field}
                    value={draft.tests[test.id].values[field.key] ?? ""}
                    problem={problems[`${test.id}.${field.key}`]}
                    onChange={(value) => setDraft(setValue(draft, test.id, field.key, value))}
                  />
                ))}
                {armed ? (
                  <div className="flex items-center gap-3">
                    <Button
                      size="sm"
                      variant="outline"
                      disabled={!enabled || Object.keys(problems).length > 0}
                      onClick={() => void apply(true)}
                    >
                      Update settings
                    </Button>
                    <span className="text-xs text-v-muted">
                      Armed: interrupting after {armed.after_ms / 1000} s of the agent speaking.
                    </span>
                  </div>
                ) : null}
              </div>
            ) : null}
          </div>
        );
      })}

      {state.results.length > 0 ? (
        <div className="flex flex-col gap-2">
          <span className="text-xs font-medium text-v-body">Results so far</span>
          <ul className="flex flex-col gap-1.5">
            {state.results.map((r, i) => (
              <li key={`${r.test}-${i}`} className="flex flex-wrap items-center gap-2 text-xs">
                <VerdictBadge status="completed" verdict={r.status} />
                <span className="font-medium">{testLabel(r.test)}</span>
                <span className="font-light text-v-muted">{resultSummary(r, true)}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
    </div>
  );
}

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
