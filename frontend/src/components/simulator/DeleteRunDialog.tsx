"use client";

import { useState } from "react";
import { Button } from "@/components/ui/Button";
import { Dialog, DialogHeader } from "@/components/ui/Dialog";
import { Spinner } from "@/components/ui/Spinner";
import { deleteRun, type SimulatorRunSummary } from "@/lib/api/simulator";

interface Props {
  run: SimulatorRunSummary | null;
  onClose: () => void;
  onDeleted: (run: SimulatorRunSummary) => void;
  onError: (message: string) => void;
}

export function DeleteRunDialog({ run, onClose, onDeleted, onError }: Props) {
  const [deleting, setDeleting] = useState(false);

  async function confirm() {
    if (!run) return;
    setDeleting(true);
    try {
      await deleteRun(run.run_id);
      onDeleted(run);
    } catch (err) {
      onError(err instanceof Error ? err.message : "Try again.");
    } finally {
      setDeleting(false);
    }
  }

  return (
    <Dialog open={run !== null} onClose={onClose} widthClassName="max-w-md">
      <DialogHeader
        title="Delete this simulation?"
        subtitle={run ? `${run.preset_label} on ${run.agent_name}` : undefined}
        onClose={onClose}
      />
      <div className="flex flex-col gap-4 p-5">
        <p className="text-sm font-light leading-relaxed text-v-muted-2">
          The result, timeline and recorded audio are removed. This can&apos;t be undone.
        </p>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" onClick={onClose}>
            Cancel
          </Button>
          <Button variant="dark" onClick={confirm} disabled={deleting}>
            {deleting ? <Spinner /> : null}
            Delete
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
