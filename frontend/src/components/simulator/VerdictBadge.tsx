import { Badge } from "@/components/ui/Badge";
import { verdictMeta } from "@/lib/simulator-view";

export function VerdictBadge({
  status,
  verdict,
}: {
  status: string;
  verdict: string | null | undefined;
}) {
  const meta = verdictMeta(status, verdict);
  return <Badge tone={meta.tone}>{meta.label}</Badge>;
}
