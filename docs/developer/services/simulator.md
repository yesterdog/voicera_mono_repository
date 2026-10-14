---
title: Simulator (apps/simulator)
description: A testbot that calls an agent like a telephony provider and produces verifiable evidence about interruptions, latency, and call quality.
---

`apps/simulator` is a test client, not a container. It connects to the runtime's simulator WebSocket, plays the part of a telephony provider's media stream, talks to any agent, and records everything. Its purpose is to check call quality: does the agent stop when the caller interrupts, how long does it take, does it recover, and what did the call sound like.

<Note>
Status: the testbot, the runtime support, the API, the background job and the **Simulator page** (`/simulator` in the app) are built and tested. A call is described by a plan (see *The call plan*); barge-in and backchannel tests, stepping in by hand, listening live, call length and mixed languages are built. Follow-up questions are built (the caller asks more after the agent's answer and checks the agent answers it). Not built yet: a judge for the agent's reply, answer accuracy, noise, telemetry, the Mash and Switcher language features, and plan files.
</Note>

## The Simulator page

Open **Simulator** in the sidebar and press **New call**. This opens a page (there is no pop-up): pick the agent, the caller's language, and the call length, then **Start call**. The language dropdown lists the agent's own languages first, then every other language the caller can speak, so an agent can also be tried with a caller it was not built for; choosing one the agent is not configured for shows a caution.

**The caller replies to the agent.** After each agent turn that ends on its own the caller says a short reply (alternating "please tell me in detail" and "okay, please go on", in the call's language), a second after the agent has finished and its speech has been heard, never over the agent and never after an interruption (the agent answers that itself). Without replies a silent caller makes the agent's idle handling hang up after about half a minute, so a call would end long before its length. The **Reply to the agent** tick box on the live panel turns this off for a call that only listens. A reply must be a sentence: a one-word "हाँ" was ignored by the agent and did not count as a turn. Everything else is switched on during the call, from the live panel on the run page:

- **Automatic barge-in** (a tick box with its settings: how long the agent must have spoken, and optionally the caller's own words). While it is ticked, the caller interrupts **every** agent turn that lasts long enough, and each interruption gets its own result. If the agent stops short of the set time, the caller asks it to say more so there is a turn to interrupt. Untick it to stop; change a setting and press *Update settings* to apply it.
- **Barge in** (a button) at any moment, with your own words or, with an empty box, a short question. Every barge-in you make is measured and gets its own result.
- **Say it**, **+1 min / +5 min** and **End call**.

Each interruption's result appears in the live panel as it is known, and in the **Tests** card on the run page; the call's verdict is the worst result, and a call with none has no verdict (shown as *Completed*).

**List.** Filter by date range, who created the run, language (multi-select), result, status and agent. Rows refresh by themselves while a run is in progress.

**Run detail.** A headline sentence says what happened ("The agent stopped 957 ms after the caller started talking, then replied."), with the numbers behind it: when the agent reacted, when the line went quiet, how long the reply took. The timeline shows the agent and the caller on one clock with the key moments marked, and the measured gap highlighted. Press **Play** to hear the call (both sides, or either one) and click the timeline or a line of the conversation to jump there. The conversation shows what each side said and what the agent actually understood. **Tests** lists each test's result with the independent checks behind it, and the event log lists every event.

**Who can do what.** Everything is scoped to your organisation. Anyone in it can start and view runs. Admins and super admins can delete any run; members can delete only their own.

## Requirements to run a simulation

- The runtime has `SIMULATOR_ENABLED=1` (see below).
- The organisation has a **Sarvam** key under Integrations. The simulated caller speaks with Bulbul using it, so each run uses a little of that quota.
- The API worker can reach the runtime: it uses `SIMULATOR_RUNTIME_URL` (default `http://runtime:7860`) and `SIMULATOR_TOKEN`, which must match the runtime's token if one is set.

## API

All routes are under `/api/v1/simulator`, authenticated with the user's token and scoped to its organisation.

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/presets` | Available scenarios and the languages each supports. |
| GET | `/catalogue` | What a plan can contain: the tests with their settings and defaults, the languages and the allowed lengths. The New call page is drawn from it. |
| POST | `/runs` | Start a call: `{agent_id, plan}` (see *The call plan*), or an old scenario `{agent_id, preset, language}`. Returns 202 with the new run, or 422 listing every problem with the plan. |
| GET | `/runs` | List runs, newest first. Filters: `date_from`, `date_to` (a date or an ISO timestamp, both inclusive), `created_by`, `agent_id`, `language` (repeatable), `status` (repeatable), `verdict` (repeatable), `limit`, `offset`. |
| GET | `/runs/creators` | Who has created runs, with counts (for the filter). |
| GET | `/runs/{run_id}` | The full run: verdict, metrics, timeline events, transcripts and waveform. `can_manage` says whether the caller may delete it. |
| GET | `/runs/{run_id}/audio/{track}` | The recorded audio as WAV; `track` is `mixed`, `bot` or `testbot`. |
| POST | `/runs/{run_id}/commands` | Step into a running call: `{type: "say", text}` (at most 300 characters), `{type: "interrupt"}` (optionally with `text`), `{type: "barge_in", on, after_ms?, text?}` (switch the automatic barge-in on or off), `{type: "extend", seconds}` (10–600) or `{type: "finish"}`. The creator or an admin only; 409 if the run is not a running assisted call, 429 if 20 commands are already waiting. |
| GET | `/runs/{run_id}/live?after=N` | What is happening on a queued or running call: events from position `N`, the position to ask for next, and the run's status. Anyone in the organisation can watch. |
| POST | `/runs/{run_id}/listen-ticket` | A one-minute ticket for the audio stream of a queued or running call (409 once it has ended). The ticket names one run and carries no `sub`, so it is not a login token. |
| WS | `/runs/{run_id}/listen?ticket=` | The call's audio, live (see *Listening live*). |
| DELETE | `/runs/{run_id}` | Delete a run and its stored audio. Admins: any run. Members: their own. |

Runs are stored in the `SimulatorRuns` collection and the audio in MinIO under `simulator/{org_id}/{run_id}/`. Executing a run is an ARQ job (`run_simulation`) on the existing worker.

## The call plan

A call is described by a **plan**, a small document. The New call page sends only the call part (language, length) and switches behaviours on during the call by sending commands; the API also accepts a plan with `behaviours` that run from the start (once each), which is how a scripted or CI run works. `GET /simulator/catalogue` lists the behaviours, their settings and which can be switched on during a call (`live`) (`apps/simulator/plan.py` validates it and `GET /simulator/catalogue` describes everything it can hold, so the page draws its form from the catalogue and a new test needs no page code):

```json
{
  "version": 1,
  "call": { "language": "hi", "length_s": 300, "respond": true },
  "behaviours": {
    "barge_in":    { "on": true, "after_ms": 2500, "text": null },
    "backchannel": { "on": true },
    "follow_up":   { "on": true, "questions": [] }
  }
}
```

An empty `behaviours` is a plain call (the caller still replies to the agent unless `call.respond` is `false`; the old scripted scenarios keep a silent caller, so their measurements are unchanged). Unknown keys and out-of-range values are refused with every problem listed, so a setting never silently does nothing. The run stores the resolved plan it ran with. The old scenarios (`preset` + `language`) are still accepted by the API and are converted to plans.

A plan's own tests run in order (backchannel, then barge-in), once each, and end the call when they are done; if the agent's greeting is too short, the caller first asks it to say more. A line is prepared while the caller waits and is fired only while the agent can be heard, so the result measures the agent and not the caller's timing. Each test ends in a result (`pass`, `fail`, `warn`, `invalid`, `unverified` or `skipped`); the call's verdict is the worst.

## Follow-up questions

`follow_up` makes the caller ask something more after the agent's first real answer, and checks that the agent answers that too. It is **not** a timed test like barge-in: it lives in the conversation, so it needs `call.respond` (a plan with `follow_up` and `respond: false` is refused, and the live command is rejected with that reason).

- **When.** The caller replies to the greeting as usual (that is not an answer). The first agent turn that ends on its own *after the caller has said something* is the answer; the caller then waits as long as a reply normally takes, checks the agent has stopped and been heard, and asks the question instead of its ordinary reply. Never over the agent, never after an interrupted turn.
- **What.** `questions` is a list (at most 5, each 1 to 300 characters). They are asked in turn, one after each answer, each with its own result. Empty means one general question in the call's language ("can you explain that again in simple words?", `presets.followup_line`; the eight non-Hindi/Marathi lines are drafts for a native speaker to review). Questions may mix languages like any typed line.
- **Result.** One per question, `test: "follow_up"`, with `question` and `index`. `pass`: the agent started speaking after the question (`checks`: `agent_replied`; `metrics.reply_latency_ms` is the wait from the end of the question). `fail` with `no_reply` (silence for `reply_wait_s`) or `hung_up` (the line closed first). `skipped` with `call_ended`: no answer was given before the call ended. **The answer's content is not judged** (that is the judge, not built); the page shows what the agent understood and said.
- **Live.** `{"type":"follow_up","on":true,"questions":[...]}` starts a round (ticking again restarts it), `"on":false` drops the questions not yet asked, and switching replies off drops them too. The worker publishes `armed` (`behaviour: "follow_up"`, `on`, `questions`) when it starts and `on: false` when the last question has been asked, so the tick box clears itself.
- **Plan-driven calls** end with `tests_complete` once every question has a result and nothing else is running.

## Stepping into a call

You can step into any call while it runs, whatever was ticked. The run page of a running call shows the conversation as it happens, a box to say a line as the caller, **Interrupt now**, and **End call and verify**.

- *Say it* speaks the typed message as a normal turn. *Barge in* speaks over the agent right now, using the typed message or, with an empty box, a short question in the call's language. *End call* stops the call. Each barge-in you make is verified with the same checks as an automatic one (it appears as "Your barge-in"); one made while the agent was not speaking is recorded as such and does not pass. A measurement during which you or the automatic barge-in said something else is marked as possibly affected. The call is not ended for being quiet unless you took part and then went quiet for two minutes.
- Every line the person made the caller say is stored in `injections` and drawn in the conversation and the event log. The call ends when its time is up, when nobody sends a command for 120 s, or when the agent hangs up (`ended_reason`).
- **Length.** The creator chooses the length before the call (1, 2, 5, 10, 15 or 30 minutes; 5 by default) and the live panel shows the time left, with **+1 min** and **+5 min** to add time while the call runs. A call can be at most 30 minutes long, extensions included; a longer extension is refused. The worker publishes the time remaining at the start, on every extension and every 5 s, and the page counts down locally between reports. Automatic runs end by themselves, so they have no length to set.
- Mechanism: the API pushes commands onto a Redis list and the page polls `/live` (about every 0.7 s); the worker reads the commands through `RedisChannel` and publishes live events to a second list. Both lists expire after an hour and are deleted when the run ends. Polling was chosen over a WebSocket to keep authentication on the ordinary Bearer token; a WebSocket can replace it without changing the runner, which only sees the `CommandChannel` interface (`apps/simulator/channel.py`).

## Languages and mixed speech

The caller speaks Hindi, Marathi, English, Bengali, Tamil, Telugu, Gujarati, Kannada, Malayalam and Punjabi (`apps/simulator/languages.py` is the catalogue: Sarvam voice code and script for each). Every scenario has a line in each language, plus the priming line. Hindi and Marathi were written for native speakers; **the other eight are drafts that a native speaker should review**. Each was checked by synthesising it with Sarvam and transcribing it back, and every one came back word for word (a round trip proves it is intelligible, not that it is idiomatic).

In an assisted call, a typed line may mix languages. It is split into runs by script and each run is spoken in the language of its script (`mixed_speech.py`): "मुझे अपनी EMI की due date बताइए" is Hindi, English, Hindi, English, Hindi. Digits and punctuation stay with the words beside them; where two languages share a script (Hindi and Marathi) the call's language decides. The runs are synthesised together and joined in order, and a line is only spoken if every run could be synthesised. The result records the `languages` and `segments` of each line. Limits: Hindi typed in Latin letters ("mujhe EMI batao") is treated as English; there is no way to override the language of a run by hand.

## Listening live

Any queued or running call — automatic or assisted — can be heard from its run page with **Listen live**, with the agent and the caller switchable separately. You hear about a second behind the call.

- The worker publishes both sides' audio (PCM16 mono at the call's rate, in chunks of at most 100 ms) to a Redis list, and the API streams it over a WebSocket: a JSON `format` message, then binary frames (one kind byte — 0 agent, 1 caller, 2 the agent's queued speech was cut — followed by PCM), then `end`. A listener hears the call from the moment it connects; nothing is replayed.
- The browser plays each side as a queue, like a phone's speaker: the agent's audio arrives faster than real time and waits its turn; when the agent is interrupted the queue is dropped (`clear`) so you hear the line go quiet when the caller would. Pure scheduling logic: `frontend/src/lib/live-audio.ts`.
- A WebSocket cannot send the Bearer header, so the page first asks for a ticket and opens the stream with it. The same-origin `/api/v1/…` path works through the Next.js proxy; if the API is on another host, set `NEXT_PUBLIC_API_URL` to its absolute URL.
- Audio lists expire after an hour and are deleted when the run ends. Anyone in the organisation can listen.

## How it fits together

```text
apps/simulator (Session)  ──WS──▶  runtime  /simulator/agent/{org_id}/{agent_id}
   plays the provider                  │  same Pipecat pipeline as a real call
   records both directions             │  + SimulatorEventObserver telemetry
   verifies what happened              ▼
                                  Vobiz/Plivo frame serializer (mu-law 8 kHz or L16 16 kHz)
```

The route runs the agent's normal pipeline through the same telephony serializer a real call uses, so the audio the testbot hears is what a phone caller would hear. It adds a telemetry stream that a real call does not have.

## Enabling the route

The route is off by default.

| Variable | Default | Purpose |
| --- | --- | --- |
| `SIMULATOR_ENABLED` | unset | Set to `1`, `true`, `yes`, or `on` to accept simulator connections. When unset, the WebSocket is closed with code 1008 before any backend call. |
| `SIMULATOR_TOKEN` | unset | Optional shared secret. When set, clients must send it in the `X-Simulator-Token` header. It is not accepted in the URL, so it never lands in access logs. |

Any agent can be driven. The simulator needs a media-stream protocol, not a provisioned phone application, so a `websocket`-category agent works without any telephony account. The wire protocol is chosen in this order:

1. `?provider=vobiz` or `?provider=plivo` in the URL, if present.
2. The agent's own telephony provider, for telephony agents.
3. `vobiz`, for agents with no telephony provider.

A telephony agent on an unsupported provider (such as `vi`) needs the `?provider=` override. Anything unsupported is closed with code 1008 and a reason.

<Warning>
The route has no user authentication. Enable it only on development or staging runtimes, and set `SIMULATOR_TOKEN` anywhere the runtime is reachable by others.
</Warning>

Simulator sessions do not create a CallLog. They never appear in call history, never touch campaigns, and the runtime writes nothing to MinIO for them. The simulator stores its own recording (see the API section).

## Protocol

The testbot connects to `ws://{host}/simulator/agent/{org_id}/{agent_id}[?provider=...]` and sends the provider `start` event, exactly as Vobiz or Plivo would:

```json
{ "event": "start", "start": { "callSid": "c1", "streamSid": "s1" } }
```

The runtime answers with a handshake that announces the audio format, so the client never has to guess:

```json
{ "event": "simulator_start", "server_t_ms": 1760000000000.0, "observer": true,
  "provider": "vobiz", "codec": "mulaw", "sample_rate": 8000 }
```

| Direction | Event | Content |
| --- | --- | --- |
| client → server | `media` | Caller audio, base64, in the announced codec. |
| server → client | `playAudio` | Agent audio, base64, in the announced codec. |
| server → client | `clearAudio` | The provider's "flush buffered audio" signal, sent on interruption. |
| server → client | `bot_event` | `name` is one of `user_started_speaking`, `user_stopped_speaking`, `bot_started_speaking`, `bot_stopped_speaking`, `tts_started`, `tts_stopped`, `interruption`, `user_transcript`. `t_ms` is server-monotonic. |
| server → client | `transcript` | A finished turn: `role`, `content`, `timestamp`, `interrupted`. |

### Wire format

| Provider and `SAMPLE_RATE` | Codec | Sample rate |
| --- | --- | --- |
| `vobiz`, 16000 | `l16` (raw PCM) | 16 kHz |
| `vobiz`, 8000 (default) | `mulaw` | 8 kHz |
| `plivo`, any | `mulaw` | `SAMPLE_RATE` |

The default is mu-law at 8 kHz, which is also what real telephony delivers, so quality testing exercises the same codec loss callers experience.

## How an interruption is proven

A transcript alone cannot show that the agent stopped. The verifier requires independent evidence, all measured on one clock in the testbot:

1. **The agent was audibly speaking** when the caller started talking. Real speech has 150–500 ms pauses between phrases, so "speaking" is judged over a whole utterance (pauses up to 600 ms are bridged), and the testbot times a barge-in from the agent's own `bot_started_speaking` event. If the agent was silent, the result is `invalid`, not a pass.
2. **The agent signalled it.** A `clearAudio` or an `interruption` event arrived in the window, and the earliest one counts. Audio that merely ends because the sentence ended does not count.
3. **The agent's audio stopped.** The testbot models what the caller would hear: the runtime sends TTS faster than real time and `clearAudio` discards what has not yet played. The `interruption` event is observed slightly before the `clearAudio` reaches the wire (about 130 ms in the real pipeline), so the cut is the `clearAudio` when one follows within 500 ms. Audio must be quiet shortly after the cut. Stop latency is the end of the last audible audio minus the moment the caller started.
4. **The next reply addressed the interruption.** Judged by the caller brain. A missing judgment is reported as `unverified`, never as a pass.

The result also carries `signal_latency_ms` (the caller starts talking until the agent reacts) next to `stop_latency_ms` (until the line goes silent).

When the agent gives no signal at all, a reply cannot be told apart from a phrase pause, so the verdict assumes a reply takes longer than 600 ms to start. A real STT, LLM and TTS round trip comfortably does.

The caller interrupts once the agent has spoken for the preset's `trigger_after_ms` (2.5 s). If the agent's greeting ends sooner, the caller first asks it to say more (a fixed line per language, shown as `caller.primed` in the result), then interrupts the longer answer. If the agent still does not speak long enough, the run fails and the error gives the greeting length and the time needed.

A short backchannel ("hmm") is run as a negative control: the agent must not stop. If the agent has `ignore_user_speech_before_greeting` enabled, a barge-in during the greeting is reported as a warning, not a failure.

## Behaving like a phone line

The testbot streams audio continuously, sending silence whenever the caller is quiet, as a provider does. The agent's voice-activity detection needs that trailing silence to decide the caller has finished, so a testbot that only sent audio while talking would leave the agent waiting. Pass `keepalive=False` to `Session` to turn it off.

## Running the tests

```bash
python -m pytest apps/simulator/tests apps/runtime/tests -q
```

Run from the repository root. The suite covers the codec (checked against the standard library's G.711), the playout model, the verifier, scenario validation, the session against an in-process fake, and a wire-level end-to-end test that runs a `Session` against the real runtime route, Pipecat transport, and Vobiz/Plivo serializer with a scripted bot in place of STT, LLM, and TTS.

## Downloading the transcript

The **Conversation** card has **Download transcript** buttons in three formats, all built in the browser from what the page shows (so they match it, including the times):

- **Text**: a header (agent, language, start time) and one line per turn, `[0:03.4] Caller (barge-in test): …`, with *Agent understood* under each caller line.
- **CSV**: `time_s, speaker, kind, text, agent_understood, languages`, UTF-8 with a byte-order mark so a spreadsheet reads Hindi correctly.
- **JSON**: the run (id, agent, language, start, tests, plan), every turn with its time, kind, source, text, what the agent understood and the languages, and the results.

Files are named like `simulator-<agent>-<yyyymmdd-hhmmss UTC>-transcript.<ext>`. As on the page, the agent's text is what it generated; see *What was said versus what was heard*.

## Downloading the audio

A finished run's recording can be downloaded from its Timeline card (**Download**): the track currently selected (both sides, the agent or the caller) as a WAV named like `simulator-<agent>-<yyyymmdd-hhmmss UTC>-call.wav`. The file is the stored recording, served by `GET /runs/{run_id}/audio/{track}`.

## What was said versus what was heard

The agent's transcript is the text it *generated*, and speech is generated several times faster than it is spoken, so the transcript can be ahead of the audio. Two things follow:
- A run does not end until the agent's reply has finished **playing** (up to 45 s after it was generated; `playout_wait_s`), so the recording and the live stream contain the whole reply. An assisted call ended by the person waits for the same thing unless the agent is still generating, in which case it hangs up at once. Before this was fixed, every long reply was cut out of the end of the recording as soon as the agent reported it had stopped.
- Listening live keeps playing audio already received after the stream ends ("playing the rest of what was said").
- When the agent is **interrupted**, the line is cut on purpose and what the caller heard is shorter than the text the agent generated; that is not a recording fault, and the transcript of an interrupted turn can include words that were never heard. The recording and the timeline show what was actually audible.

## Not covered yet

- A judge for the agent's reply. The result says plainly that the reply is "not judged yet"; the page shows what the agent said so you can read it.
- Scenario files with expected answers and pass/fail thresholds, and a scheduled or CI regression run.
- Manual mode (the person drives every caller turn, with no automatic caller), and steering over a WebSocket rather than polling (the audio already uses a WebSocket).
- Audible playback in a real browser tab is unverified in automated runs: the stream was checked end to end through the Next.js proxy, but a hidden automation tab never decodes audio.
- After *End call and verify*, the agent's final reply is waited for at most 8 s, so a very long reply can be missing its transcript (it was visible live).
- A broad set of live-agent runs. Barge-in and backchannel have been run against a real Hindi agent; VAD-only interruption (`interruption_min_words=0`), the greeting guard and Marathi have not.
- The `vi` provider's wire protocol, and the browser protobuf/RTVI protocol (browser agents are driven over a telephony wire format instead).
