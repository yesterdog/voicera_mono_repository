# Voicera load test

Find out how many calls one Voicera agent (the **callee**) can handle at once.

> In a hurry? `HOWTO.md` has the short steps for a ramp-up, ramp-down test and its HTML report.

A **master** starts N **slave callers** progressively. Every caller opens a WSS connection to
the callee, speaks the same question script (text-to-speech, no speech recognition and no LLM on
the caller side), waits for each answer, and keeps the callee's **answer, transcript and a
recording**. Callers never judge whether an answer is right; the test measures how the callee
copes with concurrency.

- **No phone numbers and no telephony.** Callers speak only the WSS media stream. Nothing is
  provisioned with Vobiz or Plivo.
- **The callee runs as configured, with its real providers.** Numbers therefore include the
  speech and LLM providers' own concurrency limits, and the calls use (and bill) those providers.
- Built on the low-level modules of `apps/simulator` (codec, audio). Nothing in `apps/simulator`
  was changed.

## Two ways to dial the callee

| | **`/agent/<org>/<agent>`** (default) | `/simulator/agent/<org>/<agent>` |
|---|---|---|
| What it is | The browser "test call" entrance, open on a normal deployment | A developer test entrance |
| Needs on the callee | Nothing. Works on a deployed sandbox as it is | `SIMULATOR_ENABLED=1`, the route forwarded to the runtime (the web frontend does **not** forward it) |
| Agent type | Browser (web) agents. A phone agent waits for a JSON start message and never speaks, so the probe fails with a clear message | Any agent |
| Wire format | Pipecat protobuf frames, 16 kHz PCM, plus RTVI messages | JSON events, 8 kHz mu-law or 16 kHz L16 |
| Call records | **Every caller (and the probe) creates a real web call record** on the callee, with its own recording and transcript | None |
| Extra data | The callee's own time to first byte for speech-to-text, the language model and text-to-speech, per question | `GET /simulator/stats`: callee CPU, memory, event-loop lag |
| Token | Not used | `X-Simulator-Token` if the callee sets one |

The route is chosen from the URL path. With `--base/--org/--agent` the `/agent` route is used
unless you add `--route simulator`.

## Prerequisites

1. **A callee to dial.** For the `/agent` route nothing needs to be changed on it. For the
   simulator route set `SIMULATOR_ENABLED=1` (and, optionally, `SIMULATOR_TOKEN=...`) on the
   runtime and make sure the path reaches it. **Keep it off in production.**
2. On the machine that generates load: Python 3.11, `pip install -r apps/loadtest/requirements.txt`,
   and a Sarvam key for the caller's voice: `export SARVAM_API_KEY=...` (only needed for questions
   whose speech is not cached yet). The simulator token, if the callee needs one:
   `export SIMULATOR_TOKEN=...`. Secrets are read from the environment only and are never written
   to the results.
3. A question script (`.txt` one question per line, `.csv` with `question[,language]`, or `.json`).
   `examples/world_facts_100.txt` is a ready set of 100 English world-fact questions.

## Quick start

Run everything from the repository root.

```bash
# 1. Does the agent answer, and at what sample rate? (one short real call)
python -m apps.loadtest probe --url wss://<host>/agent/<org>/<agent>

# 2. Check settings, probe the callee and prepare the speech, but make no calls
python -m apps.loadtest run --url wss://<host>/agent/<org>/<agent> --language en \
    --script apps/loadtest/examples/world_facts_100.txt --callers 20 --dry-run

# 3. A small run first: 1 caller, 3 questions
python -m apps.loadtest run --url ... --language en --script ... --callers 1 --questions-per-call 3

# 4. The real thing: 100 callers, one more every 2 s, 4 worker processes
python -m apps.loadtest run --url ... --language en --script ... --callers 100 --ramp-per-sec 0.5 --workers 4
```

Instead of `--url` you can give `--base https://<host> --org <org> --agent <agent>`. Press Ctrl-C
once to hang every call up and still get the report (twice aborts at once). `python -m apps.loadtest
run --help` lists every option; they can also be put in a JSON file (`--config`), but secrets cannot.

To try the tool without a real callee, start a mock one and use its URL:
`python -m apps.loadtest.tests.mock_callee --port 8765` (simulator route,
`ws://127.0.0.1:8765/simulator/agent/org/mock`).

## How a call goes

1. Connect. On the simulator route, send `start` and wait for the callee's `simulator_start`
   (it arrives only after the callee has loaded the agent, so **handshake time is the agent-config
   fetch**). On the `/agent` route there is no handshake: the greeting starts by itself, and the
   time until its first audio (`greeting`) includes the callee loading the agent.
2. Wait for the greeting to finish.
3. For each question, in script order: pause (`--think-time`), speak it, wait for the agent to
   start answering (`--answer-timeout`) and finish (`--answer-max`), then collect the agent's
   words and what it understood. A question with no answer is recorded as `no_answer` and the
   call goes on; `--abort-after-no-answers` (default 3) ends a call that has gone silent.
   With `--call-duration 120` a call keeps asking until it has lasted about that long, starting
   over from the first question when the script runs out; the question in flight is finished first.
   If the callee sends nothing at all for `--answer-stall` seconds (default 30) in the middle of an
   answer, the call has **stalled**: that question is recorded as `stalled` (it counts as unanswered,
   never as answered), and the call ends as `unresponsive` so it stops holding a slot.
4. Hang up. The recording is written as it goes (stereo WAV, caller left, agent right), so memory
   does not grow with the length of the call.

Every caller asks the same questions in the same order (`--shuffle-seed` gives one shuffled order
to all of them; `--questions-per-call` asks only the first N). Each distinct question is
synthesised **once** and cached in `<out>/_speech`, then replayed by every caller, so 100
callers cost 200 TTS requests, not 20 000.

## What you get (`loadtest-runs/run-<time>/`)

| File | Content |
|---|---|
| `report.md`, `report.json` | Capacity verdict, call outcomes and errors, timings, latency by number of concurrent calls and by question number, generator health, callee figures |
| `answers.csv`, `answers.jsonl` | One row per question: question, the agent's answer text, what the agent understood, timings (UTF-8 with BOM so Hindi opens in a spreadsheet) |
| `calls/<id>/call.wav`, `transcript.json` | The recording and the full per-call record (with event timeline) |
| `calls.jsonl` | Every call's full result, written as calls finish |
| `timeline.csv` | One row per second: active calls, started/finished/failed, generator lag and CPU, callee sessions/CPU/memory/loop lag |
| `config.json`, `run.json`, `worker-N.log` | Settings (secrets masked), run facts, worker logs |

Rebuild a report (for example with another SLO) without calling anything:
`python -m apps.loadtest report loadtest-runs/run-... --slo-p95-ms 3000`.

### Reading the report

- **Callee stage timings** (`/agent` route): the callee reports its own time to first byte for
  speech-to-text, the language model and text-to-speech. When reply latency rises under load, the
  stage whose number rises with it is the one that is saturating.
- **Reply latency** is measured from the end of the caller's question to the moment the agent
  starts speaking. It includes the agent's own end-of-speech wait, so compare it with a
  1-caller baseline run rather than with zero.
- **Latency by concurrent calls** shows where the callee degrades. **Latency by question
  number** shows the callee's conversation context growing over a long script; if latency rises
  with question number even at low load, that is context growth, not concurrency.
- **Capacity** is the highest concurrency range that met the SLO (`--slo-p95-ms`, default 4000, and
  `--slo-error-rate`, default 0.05). A range needs at least 5 operations to be judged.
- **Generator health.** If the load generator itself fell behind (loop lag, CPU, late audio ticks),
  the report warns. Add `--workers` and rerun; do not trust latencies measured through a saturated
  generator. As a starting point use about 100 callers per worker and check the warning.
- **Where it breaks first** (watch, do not assume): handshake time (the callee fetches the agent
  and provider credentials from the API on every connection), then the runtime's single event
  loop (one uvicorn process), then provider limits. The first sign of an overloaded runtime is
  usually dropped calls (`1011`/`1006`) or a rising `callee loop lag`.
- **Refused calls.** Close code `1013` "Call limit reached" means the callee admitted no more
  calls: Voicera limits concurrent calls per organisation (default 10). Calls beyond the limit are
  refused immediately, so a run that hits it measures the limit, not the callee's capacity. Raise the
  organisation's limit before looking for the real knee. The report adds a note when it sees this.
- `hung_up` (the callee ended the call politely), `stopped` and `time_limit` are not failures.
  `dropped`, `unresponsive`, `connect_failed` and `handshake_failed` are.

`--stop-ramp-at-error-rate 0.3` stops adding callers once 30% of those started have failed, so a
struggling callee is not hammered further; the report says where the ramp stopped.

## Use it from your own script

```python
import asyncio
from apps.loadtest import LoadTestConfig, run_load_test

cfg = LoadTestConfig(url="wss://<host>/agent/<org>/<agent>", language="en",
                     script="questions.csv", callers=50, ramp_per_sec=1, workers=2)
summary = asyncio.run(run_load_test(cfg, progress=print))
print(summary.run_dir, summary.report["capacity"]["verdict"])
```

`examples/hit_callee.py` is a complete runnable version. For a single call without the master,
build a `SpeechBank` and run a `LoadCaller` (see `tests/test_caller.py`).

## Workers (the slaves)

The master starts `python -m apps.loadtest.worker` processes (own session, so Ctrl-C reaches only
the master) and splits the callers round-robin so each worker's share of the ramp is smooth. A
worker reads one JSON line (its spec), prepares the speech, prints `ready`, waits for
`{"cmd":"go","t0":...}`, then reports `call_start`, `call_connected`, `question`, `call_end`, `tick`
and `done` as JSON lines on stdout. Closing its stdin or sending `{"cmd":"stop"}` hangs up every
call. The protocol is plain lines on a pipe, so running workers on other machines later (over SSH
or in containers) needs no change to it. A worker that dies loses only its own calls
(`worker_crashed`, not counted against the callee).

## Cautions

- **Cost and quota.** Each call is a real conversation with the callee's STT, LLM and TTS
  providers for as long as it runs. A 200-question script is about an hour of speech per caller.
- **Disk.** A stereo recording at 8 kHz is about 115 MB per hour of call. `--max-record-gb` (default
  20) is shared between callers and each recording stops at its share; `--record none` turns recording
  off (answers and transcripts are still kept).
- **Call records (`/agent` route).** Every caller creates a real web call in the callee's org, and
  so does the probe (and each `--dry-run`). They show up in its call history with the callee's own
  recording and transcript, which is useful for cross-checking, but 100 callers leave 100 records
  to clean up.
- Caller and agent audio run in real time, so a test of N callers takes at least as long as one
  caller's whole script plus the ramp.
- The default cap is 2000 callers (`--allow-large` to exceed).

## Tests

```bash
PYTHONPATH=$PWD .venv-runtime/bin/python -m pytest apps/loadtest/tests -q
```

`tests/mock_callee.py` is a per-connection mock of the simulator route (it can slow down with load
or refuse callers, and serves `GET /simulator/stats`). `tests/mock_browser_callee.py` mocks the
`/agent` route with Pipecat protobuf frames and RTVI messages, modelled on a capture of a real
agent. `tests/test_real_route.py` runs the caller against the real simulator route and Pipecat
serializers with a scripted bot (skipped without Pipecat).
