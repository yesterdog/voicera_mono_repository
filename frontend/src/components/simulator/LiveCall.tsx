"use client";

import { useEffect, useRef, useState, type FormEvent } from "react";
import { Hand, Headphones, Mic, PhoneOff, Send, Square, Timer } from "lucide-react";
import { Button } from "@/components/ui/Button";
import { Card } from "@/components/ui/Card";
import { LiveBehaviours } from "@/components/simulator/LiveBehaviours";
import { Spinner } from "@/components/ui/Spinner";
import { useLiveAudio } from "@/hooks/useLiveAudio";
import { useLiveCall } from "@/hooks/useLiveCall";
import { useNow } from "@/hooks/useNow";
import { sendCommand, type SimulatorCommand, type SimulatorRunDetail } from "@/lib/api/simulator";
import {
  EXTENSIONS,
  canExtend,
  endedLabel,
  formatClock,
  isRunningLow,
  sayProblem,
  timeLeft,
} from "@/lib/simulator-live";
import { callerLineLabel, languageLabel, languageMixLabel } from "@/lib/simulator-view";

interface Props {
  run: SimulatorRunDetail;
}

/** A call in progress: watch and hear it, and step in whenever you like (say a line, barge in, add time, end it). */
export function LiveCall({ run }: Props) {
  const { state, error: connectionError } = useLiveCall(run.run_id, true);
  const audio = useLiveAudio(run.run_id);
  const now = useNow(500);
  const remaining = state.ended ? null : timeLeft(state.time, now);
  const [text, setText] = useState("");
  const [problem, setProblem] = useState("");
  const [sending, setSending] = useState(false);
  const [sendError, setSendError] = useState("");
  const listRef = useRef<HTMLOListElement>(null);

  useEffect(() => {
    const el = listRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [state.lines.length]);

  const steerable = run.can_manage && run.status === "running" && state.started && !state.ended;

  async function send(command: SimulatorCommand) {
    setSending(true);
    setSendError("");
    try {
      await sendCommand(run.run_id, command);
    } catch (err) {
      setSendError(err instanceof Error ? err.message : "The command was not sent.");
    } finally {
      setSending(false);
    }
  }

  async function bargeIn() {
    const issue = text.trim() ? sayProblem(text) : null;
    setProblem(issue ?? "");
    if (issue) return;
    await send(text.trim() ? { type: "interrupt", text: text.trim() } : { type: "interrupt" });
    setText("");
  }

  async function submitSay(event: FormEvent) {
    event.preventDefault();
    const issue = sayProblem(text);
    setProblem(issue ?? "");
    if (issue) return;
    await send({ type: "say", text: text.trim() });
    setText("");
  }

  const status = state.ended
    ? endedLabel(state.ended)
    : run.status === "queued"
      ? "Waiting for a worker to pick this call up…"
      : !state.started
        ? "Connecting to the agent…"
        : state.agentSpeaking
          ? "The agent is speaking."
          : "The agent is listening.";

  return (
    <Card className="flex flex-col gap-4 p-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <span className="flex items-center gap-3">
          <span className="text-sm font-semibold">Live call</span>
          {remaining !== null && state.time ? (
            <span
              className={`flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 font-mono text-xs tabular-nums ${
                isRunningLow(remaining)
                  ? "border-v-danger-line bg-v-danger-pale text-v-danger"
                  : "border-v-line bg-white text-v-body"
              }`}
              role="timer"
              aria-label="Time remaining"
            >
              <Timer className="size-3.5" strokeWidth={1.9} />
              {formatClock(remaining)} left
              <span className="text-v-muted">of {formatClock(state.time.limitS)}</span>
            </span>
          ) : null}
        </span>
        <span className="flex items-center gap-2 text-xs text-v-muted" role="status">
          {!state.started || state.ended ? null : (
            <span
              className={`size-2 rounded-full ${state.agentSpeaking ? "bg-v-accent" : "bg-v-faint"}`}
              aria-hidden
            />
          )}
          {!state.started && !state.ended ? <Spinner light={false} /> : null}
          {status}
        </span>
      </div>

      <div className="flex flex-wrap items-center gap-3 rounded-v-md border border-v-line bg-v-soft px-3 py-2">
        {audio.state === "listening" || audio.state === "connecting" || audio.state === "finishing" ? (
          <Button size="sm" variant="outline" onClick={audio.stop}>
            <Square className="size-3.5" strokeWidth={1.9} />
            Stop listening
          </Button>
        ) : (
          <Button size="sm" variant="outline" onClick={() => void audio.start()} disabled={state.ended !== null}>
            <Headphones className="size-3.5" strokeWidth={1.9} />
            Listen live
          </Button>
        )}
        {audio.state === "connecting" ? <Spinner light={false} /> : null}
        {audio.state === "listening" ? (
          <>
            {(["agent", "caller"] as const).map((side) => (
              <label key={side} className="flex cursor-pointer items-center gap-1.5 text-xs text-v-muted">
                <input
                  type="checkbox"
                  checked={!audio.muted[side]}
                  onChange={(e) => audio.setSideMuted(side, !e.target.checked)}
                />
                Hear the {side}
              </label>
            ))}
          </>
        ) : null}
        <span className="text-xs text-v-muted" role="status">
          {audio.state === "off" ? "You hear the call about a second behind." : null}
          {audio.state === "listening" ? "Listening — about a second behind the call." : null}
          {audio.state === "finishing" ? "The call ended; playing the rest of what was said…" : null}
          {audio.state === "ended" ? "The audio stream ended." : null}
        </span>
        {audio.error ? <span className="text-xs text-v-danger">{audio.error}</span> : null}
      </div>

      <ol ref={listRef} className="flex max-h-80 min-h-24 flex-col gap-2 overflow-y-auto" aria-label="Live conversation">
        {state.lines.length === 0 ? (
          <li className="text-sm text-v-muted">Nothing has been said yet.</li>
        ) : (
          state.lines.map((line) => (
            <li
              key={`${line.speaker}-${line.t_ms}`}
              className={`flex flex-col gap-1 rounded-v-md border border-l-[3px] border-v-line bg-white px-3.5 py-2.5 ${
                line.speaker === "agent" ? "border-l-v-accent" : "border-l-v-warning"
              }`}
            >
              <span className="font-mono text-[10px] uppercase tracking-[.12em] text-v-muted">
                {line.speaker === "agent" ? "Agent" : callerLineLabel(line)} · {(line.t_ms / 1000).toFixed(1)} s
                {languageMixLabel(line.languages) ? ` · ${languageMixLabel(line.languages)}` : ""}
              </span>
              {line.text ? (
                <span className="text-sm leading-relaxed">{line.text}</span>
              ) : (
                <span className="text-sm italic text-v-faint">Speaking…</span>
              )}
              {line.speaker === "caller" ? (
                <span className="text-xs font-light text-v-muted">
                  {(line.kind === "interrupt" || line.kind === "barge_in") && !line.agentSpeaking
                    ? "The agent was not speaking. "
                    : ""}
                  {line.heard ? `Agent understood: “${line.heard}”` : "Waiting to hear what the agent understood…"}
                </span>
              ) : null}
            </li>
          ))
        )}
      </ol>

      {state.notice ? (
        <p role="alert" className="rounded-v-md border border-v-danger-line bg-v-danger-pale px-3 py-2 text-sm text-v-danger">
          {state.notice}
        </p>
      ) : null}
      {sendError || connectionError ? (
        <p role="alert" className="text-xs text-v-danger">
          {sendError || `Live connection problem: ${connectionError}`}
        </p>
      ) : null}

      {run.can_manage ? (
        <>
          <LiveBehaviours language={run.language} state={state} enabled={steerable && !sending} send={send} />

          <form onSubmit={submitSay} className="flex flex-col gap-1.5">
            <label htmlFor="say-line" className="text-xs text-v-muted">
              Your message as the caller ({languageLabel(run.language)})
            </label>
            <div className="flex flex-wrap gap-2">
              <input
                id="say-line"
                value={text}
                onChange={(e) => {
                  setText(e.target.value);
                  setProblem("");
                }}
                disabled={!steerable}
                placeholder="e.g. मुझे अपनी EMI की due date बताइए"
                lang={run.language}
                className="min-w-0 flex-1 rounded-v-md border border-v-line bg-white px-3 py-2 text-sm disabled:bg-v-soft"
              />
              <Button onClick={() => void bargeIn()} disabled={!steerable || sending}>
                <Hand className="size-3.5" strokeWidth={1.9} />
                Barge in
              </Button>
              <Button type="submit" variant="outline" disabled={!steerable || sending || !text.trim()}>
                <Send className="size-3.5" strokeWidth={1.9} />
                Say it
              </Button>
            </div>
            <span className="text-xs font-light text-v-muted">
              <strong className="font-medium">Barge in</strong> speaks over the agent right now, using your message
              or, if the box is empty, a short question. <strong className="font-medium">Say it</strong> speaks your
              message as a normal turn. You can mix languages in one line: words written in another script are spoken
              in that language.
            </span>
            {problem ? <span className="text-xs text-v-danger">{problem}</span> : null}
          </form>

          <div className="flex flex-wrap items-center gap-2">
            {EXTENSIONS.map((extension) => (
              <Button
                key={extension.seconds}
                variant="outline"
                onClick={() => send({ type: "extend", seconds: extension.seconds })}
                disabled={!steerable || sending || !canExtend(state.time, extension.seconds)}
                aria-label={`Add ${extension.seconds / 60} minute${extension.seconds === 60 ? "" : "s"} to the call`}
              >
                <Timer className="size-3.5" strokeWidth={1.9} />
                {extension.label}
              </Button>
            ))}
            <Button variant="outline" onClick={() => send({ type: "finish" })} disabled={!steerable || sending}>
              <PhoneOff className="size-3.5" strokeWidth={1.9} />
              End call
            </Button>
            <span className="flex items-center gap-1.5 text-xs text-v-muted">
              <Mic className="size-3.5" strokeWidth={1.9} />
              Every barge-in you make is measured, and gets its own result.
            </span>
          </div>
        </>
      ) : (
        <p className="text-xs text-v-muted">
          Only {run.created_by} or an admin can step into this call.
        </p>
      )}
    </Card>
  );
}
