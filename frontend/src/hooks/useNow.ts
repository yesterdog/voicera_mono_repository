"use client";

import { useEffect, useState } from "react";

/** The page clock (``performance.now()``), refreshed every ``intervalMs``, for countdowns. */
export function useNow(intervalMs: number): number {
  const [now, setNow] = useState(() => performance.now());
  useEffect(() => {
    const id = window.setInterval(() => setNow(performance.now()), intervalMs);
    return () => window.clearInterval(id);
  }, [intervalMs]);
  return now;
}
