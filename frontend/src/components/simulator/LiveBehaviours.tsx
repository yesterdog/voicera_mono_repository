"use client";

import { useEffect, useState } from "react";
import { Button } from "@/components/ui/Button";
import { VerdictBadge } from "@/components/simulator/VerdictBadge";
import { getCatalogue, type SimulatorCommand } from "@/lib/api/simulator";
import type { ArmedBargeIn, ArmedFollowUp, LiveState } from "@/lib/simulator-live";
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

const TITLES: Record<string, string> = {
  barge_in: "Automatic barge-in",
  follow_up: "Ask follow-up questions",
};

const BLURBS: Record<string, string> = {
  barge_in:
    "While ticked, the caller interrupts every agent turn that lasts long enough, and each one gets its own result.",
  follow_up:
    "After the agent's next answer the caller asks the question, then the next one after the following answer. " +
    "Each question gets its own result: did the agent answer it? Ticks itself off after the last question.",
};

/** What a ticked behaviour is waiting to do, in a sentence. */
function armedLine(id: string, armed: ArmedBargeIn | ArmedFollowUp): string {
  if (id === "barge_in") return `Armed: interrupting after ${(armed as ArmedBargeIn).after_ms / 1000} s of the agent speaking.`;
  const questions = (armed as ArmedFollowUp).questions;
  return questions.length === 0
    ? "Armed: will ask one general question after the agent's next answer."
    : `Armed: will ask ${questions.length} question${questions.length === 1 ? "" : "s"}, one after each answer.`;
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
        const armed =
          test.id === "barge_in" ? state.armed.barge_in : test.id === "follow_up" ? state.armed.follow_up : null;
        const problems = draftProblems(setTestOn(draft, test.id, true), catalogue);
        const apply = (on: boolean) => send(armCommand(draft, catalogue, test.id, on));
        const needsReplies = test.id === "follow_up" && !state.armed.respond;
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
                disabled={!enabled || (!armed && (needsReplies || Object.keys(problems).length > 0))}
                onChange={(e) => void apply(e.target.checked)}
              />
              <span className="flex flex-col gap-0.5">
                <span className="text-sm font-semibold">{TITLES[test.id] ?? `Automatic ${test.label.toLowerCase()}`}</span>
                <span className="text-xs font-light leading-relaxed text-v-muted-2">
                  {BLURBS[test.id] ?? test.description}
                </span>
                {needsReplies && !armed ? (
                  <span className="text-xs text-v-warning-deep">
                    Tick &ldquo;Reply to the agent&rdquo; first: a follow-up question follows an answer.
                  </span>
                ) : null}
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
                    <span className="text-xs text-v-muted">{armedLine(test.id, armed)}</span>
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
      {field.type === "lines" ? (
        <textarea
          value={value}
          onChange={(e) => onChange(e.target.value)}
          rows={3}
          aria-invalid={problem ? true : undefined}
          className="rounded-v-md border border-v-line bg-white px-3 py-2 text-sm"
        />
      ) : (
        <input
          value={value}
          onChange={(e) => onChange(e.target.value)}
          inputMode={seconds ? "decimal" : undefined}
          maxLength={field.max_length}
          aria-invalid={problem ? true : undefined}
          className="rounded-v-md border border-v-line bg-white px-3 py-2 text-sm"
        />
      )}
      {field.help ? <span className="text-xs font-light text-v-muted">{field.help}</span> : null}
      {problem ? <span className="text-xs text-v-danger">{problem}</span> : null}
    </label>
  );
}
