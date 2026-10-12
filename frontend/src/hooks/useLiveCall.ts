"use client";

import { useEffect, useState } from "react";
import { getLive } from "@/lib/api/simulator";
import { applyLive, emptyLive, type LiveState } from "@/lib/simulator-live";

const POLL_MS = 700;

/**
 * Follows a call a person is steering: asks the API for events it has not seen yet and
 * folds them into the conversation. Stops once the run is no longer queued or running.
 */
export function useLiveCall(runId: string, enabled: boolean) {
  const [live, setLive] = useState<{ runId: string; state: LiveState }>({ runId, state: emptyLive });
  const [error, setError] = useState("");

  useEffect(() => {
    if (!enabled) return;
    let cancelled = false;
    let timer: number | undefined;
    let cursor = 0;

    async function poll() {
      try {
        const batch = await getLive(runId, cursor);
        if (cancelled) return;
        cursor = batch.next;
        setError("");
        if (batch.events.length > 0) {
          setLive((prev) => ({
            runId,
            state: applyLive(prev.runId === runId ? prev.state : emptyLive, batch.events, performance.now()),
          }));
        }
        if (batch.status !== "queued" && batch.status !== "running") return;
      } catch (err) {
        if (cancelled) return;
        setError(err instanceof Error ? err.message : "Lost the live connection.");
      }
      timer = window.setTimeout(poll, POLL_MS);
    }
    void poll();
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [runId, enabled]);

  return { state: live.runId === runId ? live.state : emptyLive, error };
}
