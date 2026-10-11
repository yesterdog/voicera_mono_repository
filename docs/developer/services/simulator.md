---
title: Simulator (apps/simulator)
description: A testbot that calls an agent like a telephony provider and produces verifiable evidence about interruptions, latency, and call quality.
---

`apps/simulator` is a test client, not a container. It connects to the runtime's simulator WebSocket, plays the part of a telephony provider's media stream, talks to any agent, and records everything. Its purpose is to check call quality: does the agent stop when the caller interrupts, how long does it take, does it recover, and what did the call sound like.

<Note>
Status: the connection layer, evidence model, and runtime support are built and tested. The scenario runner (glue from scenario files to a finished run report), the LLM/ASR/TTS caller brain, and the real UI are not built yet. `apps/simulator/ui/mock/index.html` is a static mock with fabricated data.
</Note>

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

Simulator sessions do not create a CallLog. They never appear in call history, never touch campaigns, and write nothing to MinIO. The testbot keeps its own recording.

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

1. **The agent was audibly speaking** when the caller started talking. If it was silent, the result is `invalid`, not a pass.
2. **The agent's audio stopped.** The testbot models what the caller would hear: the runtime sends TTS faster than real time and `clearAudio` discards what has not yet played. Stop latency is the end of the last audible audio minus the moment the caller started.
3. **The agent signalled it.** A `clearAudio` or an `interruption` event arrived in the window. Audio that merely ends because the sentence ended does not count.
4. **The next reply addressed the interruption.** Judged by the caller brain; a missing judgment is reported as `unverified`, never as a pass.

A short backchannel ("hmm") is run as a negative control: the agent must not stop. If the agent has `ignore_user_speech_before_greeting` enabled, a barge-in during the greeting is reported as a warning, not a failure.

## Running the tests

```bash
python -m pytest apps/simulator/tests apps/runtime/tests -q
```

Run from the repository root. The suite covers the codec (checked against the standard library's G.711), the playout model, the verifier, scenario validation, the session against an in-process fake, and a wire-level end-to-end test that runs a `Session` against the real runtime route, Pipecat transport, and Vobiz/Plivo serializer with a scripted bot in place of STT, LLM, and TTS.

## Not covered yet

- A run against a live agent with real STT, LLM, and TTS providers.
- The scenario runner, caller brain (LLM, ASR, TTS in Hindi and Marathi), and the real UI.
- The `vi` provider's wire protocol, and the browser protobuf/RTVI protocol (browser agents are driven over a telephony wire format instead).
