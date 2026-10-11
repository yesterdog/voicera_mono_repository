"use client";

import { useEffect, useState } from "react";
import { fetchRunAudio, type AudioTrack } from "@/lib/api/simulator";

interface RunAudioState {
  key: string;
  url: string | null;
  error: string;
}

/**
 * The recording needs the Bearer token, so it is fetched as a blob and played from an
 * object URL (revoked when the track changes or the page goes away).
 */
export function useRunAudio(runId: string | null, track: AudioTrack, enabled: boolean) {
  const key = `${runId}:${track}`;
  const [state, setState] = useState<RunAudioState>({ key: "", url: null, error: "" });

  useEffect(() => {
    if (!enabled || !runId) return;
    let cancelled = false;
    let objectUrl: string | null = null;
    fetchRunAudio(runId, track)
      .then((blob) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setState({ key, url: objectUrl, error: "" });
      })
      .catch((err) => {
        if (!cancelled) {
          setState({ key, url: null, error: err instanceof Error ? err.message : "Couldn't load the audio." });
        }
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [runId, track, enabled, key]);

  const current = state.key === key;
  return {
    url: enabled && current ? state.url : null,
    error: enabled && current ? state.error : "",
    loading: enabled && !current,
  };
}
