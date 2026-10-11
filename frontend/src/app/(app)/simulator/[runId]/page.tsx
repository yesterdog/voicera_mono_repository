"use client";

import { use } from "react";
import { RunDetail } from "@/components/simulator/RunDetail";
import { useToast } from "@/components/ui/useToast";

export default function SimulatorRunPage({ params }: { params: Promise<{ runId: string }> }) {
  const { runId } = use(params);
  const { notify, toastNode } = useToast();

  return (
    <main className="flex w-full flex-col gap-6">
      <RunDetail runId={runId} onNotify={notify} />
      {toastNode}
    </main>
  );
}
