"use client";

import { Suspense } from "react";
import { SimulatorRuns } from "@/components/simulator/SimulatorRuns";
import { useToast } from "@/components/ui/useToast";

export default function SimulatorPage() {
  const { notify, toastNode } = useToast();

  return (
    <main className="flex w-full flex-col gap-6">
      <Suspense fallback={null}>
        <SimulatorRuns onNotify={notify} />
      </Suspense>
      {toastNode}
    </main>
  );
}
