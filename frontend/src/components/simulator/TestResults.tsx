import { CheckCircle2, MinusCircle, XCircle } from "lucide-react";
import { Card } from "@/components/ui/Card";
import { VerdictBadge } from "@/components/simulator/VerdictBadge";
import type { SimulatorCheck, SimulatorResult, SimulatorVerdict } from "@/lib/api/simulator";
import { checkLabel, resultSummary, testLabel } from "@/lib/simulator-view";

interface Props {
  results: SimulatorResult[];
  /** A run from before calls had plans has one verdict instead of results. */
  legacyVerdict: SimulatorVerdict | null;
  replyStarted?: boolean;
}

/** What each test found, with the evidence behind it. */
export function TestResults({ results, legacyVerdict, replyStarted }: Props) {
  if (results.length === 0 && !legacyVerdict) {
    return (
      <Card className="flex flex-col gap-2 p-5">
        <span className="text-sm font-semibold">Tests</span>
        <p className="text-sm text-v-muted">Nothing was tested: this was a smooth call.</p>
      </Card>
    );
  }
  const rows =
    results.length > 0
      ? results
      : legacyVerdict
        ? [
            {
              test: "barge_in",
              source: "auto" as const,
              status: legacyVerdict.status,
              verified: legacyVerdict.verified,
              failure_reason: legacyVerdict.failure_reason,
              stop_latency_ms: legacyVerdict.stop_latency_ms,
              signal_latency_ms: legacyVerdict.signal_latency_ms,
              checks: legacyVerdict.checks,
              fire_ms: null,
              manual_overlap: false,
              metrics: {},
            },
          ]
        : [];
  const seen: Record<string, number> = {};
  const counts: Record<string, number> = {};
  for (const r of rows) counts[r.test] = (counts[r.test] ?? 0) + 1;
  const nameOf = (test: string) => {
    seen[test] = (seen[test] ?? 0) + 1;
    return counts[test] > 1 ? `${testLabel(test)} ${seen[test]}` : testLabel(test);
  };
  return (
    <Card className="flex flex-col gap-4 p-5">
      <span className="text-sm font-semibold">Tests</span>
      <ul className="flex flex-col gap-5">
        {rows.map((r, i) => (
          <li key={`${r.test}-${i}`} className="flex flex-col gap-2.5">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-medium">{nameOf(r.test)}</span>
              <VerdictBadge status="completed" verdict={r.status} />
              {r.source === "human" ? <span className="text-[11px] text-v-faint">made by you</span> : null}
            </div>
            {r.question ? <p className="text-xs text-v-body">Asked: “{r.question}”</p> : null}
            <p className="text-xs font-light text-v-muted">{resultSummary(r, replyStarted)}</p>
            {r.manual_overlap ? (
              <p className="text-xs text-v-warning-deep">
                You spoke while this test was being measured, so the result may be affected.
              </p>
            ) : null}
            {r.checks.length > 0 ? <Checks checks={r.checks} /> : null}
          </li>
        ))}
      </ul>
    </Card>
  );
}

function Checks({ checks }: { checks: SimulatorCheck[] }) {
  return (
    <ul className="flex flex-col gap-3">
      {checks.map((c) => (
        <li key={c.name} className="flex items-start gap-2.5">
          {c.passed === true ? (
            <CheckCircle2 className="mt-0.5 size-4 shrink-0 text-v-ok" strokeWidth={2} aria-label="Passed" />
          ) : c.passed === false ? (
            <XCircle className="mt-0.5 size-4 shrink-0 text-v-danger" strokeWidth={2} aria-label="Failed" />
          ) : (
            <MinusCircle className="mt-0.5 size-4 shrink-0 text-v-faint" strokeWidth={2} aria-label="Not evaluated" />
          )}
          <span className="flex flex-col gap-0.5">
            <span className="text-sm font-medium">{checkLabel(c.name)}</span>
            <span className="text-xs font-light text-v-muted">
              {c.name === "content_addressed" && c.passed === null ? "Not judged yet" : c.detail}
            </span>
          </span>
        </li>
      ))}
    </ul>
  );
}
