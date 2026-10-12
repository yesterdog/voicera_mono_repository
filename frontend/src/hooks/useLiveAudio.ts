"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { openListenSocket } from "@/lib/api/simulator";
import {
  chunkSeconds,
  decodePcm16,
  drainSeconds,
  initialPlayback,
  parseControl,
  parseFrame,
  planChunk,
  planClear,
  type AudioKind,
  type PlaybackState,
} from "@/lib/live-audio";

export type ListenState = "off" | "connecting" | "listening" | "finishing" | "ended" | "error";

interface Graph {
  ctx: AudioContext;
  gains: Record<AudioKind, GainNode>;
  sources: Record<AudioKind, Set<AudioBufferSourceNode>>;
}

/**
 * Plays a running call's audio. ``start`` must be called from a user gesture (a click), which is
 * what lets the browser create the audio context. Each side can be muted on its own.
 */
export function useLiveAudio(runId: string) {
  const [state, setState] = useState<ListenState>("off");
  const [error, setError] = useState("");
  const [muted, setMuted] = useState<Record<AudioKind, boolean>>({ agent: false, caller: false });
  const socketRef = useRef<WebSocket | null>(null);
  const graphRef = useRef<Graph | null>(null);
  const playbackRef = useRef<PlaybackState>(initialPlayback);
  const rateRef = useRef(0);
  const mutedRef = useRef(muted);
  const drainTimerRef = useRef<number | undefined>(undefined);

  const teardown = useCallback(() => {
    window.clearTimeout(drainTimerRef.current);
    const socket = socketRef.current;
    socketRef.current = null;
    if (socket) {
      socket.onmessage = null;
      socket.onclose = null;
      socket.onerror = null;
      socket.close();
    }
    const graph = graphRef.current;
    graphRef.current = null;
    if (graph) void graph.ctx.close().catch(() => undefined);
    playbackRef.current = initialPlayback;
    rateRef.current = 0;
  }, []);

  useEffect(() => teardown, [teardown]);

  /** The call is over: stop receiving, but let the audio already queued finish playing. */
  const finishPlaying = useCallback(() => {
    const socket = socketRef.current;
    const graph = graphRef.current;
    if (!socket || !graph) return;
    socketRef.current = null;
    socket.onmessage = null;
    socket.onclose = null;
    socket.onerror = null;
    socket.close();
    const wait = drainSeconds(playbackRef.current, graph.ctx.currentTime);
    setState("finishing");
    drainTimerRef.current = window.setTimeout(() => {
      teardown();
      setState("ended");
    }, (wait + 0.4) * 1000);
  }, [teardown]);

  const play = useCallback((kind: AudioKind, pcm: Uint8Array) => {
    const graph = graphRef.current;
    const rate = rateRef.current;
    if (!graph || !rate || pcm.byteLength < 2) return;
    const samples = decodePcm16(pcm);
    const buffer = graph.ctx.createBuffer(1, samples.length, rate);
    buffer.copyToChannel(new Float32Array(samples), 0);
    const source = graph.ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(graph.gains[kind]);
    const plan = planChunk(playbackRef.current, kind, chunkSeconds(pcm.byteLength, rate), graph.ctx.currentTime);
    playbackRef.current = plan.state;
    graph.sources[kind].add(source);
    source.onended = () => graph.sources[kind].delete(source);
    source.start(plan.startAt);
  }, []);

  const start = useCallback(async () => {
    if (socketRef.current) return;
    setError("");
    setState("connecting");
    const ctx = new AudioContext(); // created inside the click, so it is allowed to play
    const gain = (kind: AudioKind) => {
      const node = ctx.createGain();
      node.gain.value = mutedRef.current[kind] ? 0 : 1;
      node.connect(ctx.destination);
      return node;
    };
    graphRef.current = {
      ctx,
      gains: { agent: gain("agent"), caller: gain("caller") },
      sources: { agent: new Set(), caller: new Set() },
    };
    try {
      await ctx.resume();
      const socket = await openListenSocket(runId);
      socketRef.current = socket;
      socket.onmessage = (event: MessageEvent) => {
        if (typeof event.data === "string") {
          const control = parseControl(event.data);
          if (control?.type === "format") {
            rateRef.current = control.sampleRate;
            setState("listening");
          } else if (control?.type === "end") {
            finishPlaying();
          }
          return;
        }
        const frame = parseFrame(event.data as ArrayBuffer);
        if (!frame) return;
        if (frame.kind === "clear") {
          graphRef.current?.sources.agent.forEach((source) => {
            try {
              source.stop();
            } catch {
              /* already finished */
            }
          });
          graphRef.current?.sources.agent.clear();
          playbackRef.current = planClear(playbackRef.current);
        } else {
          play(frame.kind, frame.pcm);
        }
      };
      socket.onclose = () => {
        if (socketRef.current === socket) finishPlaying();
      };
      socket.onerror = () => {
        teardown();
        setError("The audio connection failed.");
        setState("error");
      };
    } catch (err) {
      teardown();
      setError(err instanceof Error ? err.message : "Could not start listening.");
      setState("error");
    }
  }, [runId, play, teardown, finishPlaying]);

  const stop = useCallback(() => {
    teardown();
    setState("off");
  }, [teardown]);

  const setSideMuted = useCallback((kind: AudioKind, value: boolean) => {
    mutedRef.current = { ...mutedRef.current, [kind]: value };
    setMuted(mutedRef.current);
    const graph = graphRef.current;
    if (graph) graph.gains[kind].gain.value = value ? 0 : 1;
  }, []);

  return { state, error, muted, start, stop, setSideMuted };
}
