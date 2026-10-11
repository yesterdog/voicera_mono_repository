# Voicera Simulator (testbot) — Handoff

Branch: `simulator` (from `main` @ 9a8bdee). Status: **early; requirements agreed, first bot-side code written, UI mocked.**

## Goal
Automatically simulate a human caller (bot-to-bot) against the Voicera bot, in **Hindi and Marathi**, to test call quality. Focus is quality/regression, not load.

## Decisions made
- **Transport (phase 1):** testbot connects directly over the voice server's websocket. Telephony (testbot dials via Vobiz, streams audio over bidirectional websocket) is a later phase; same caller "brain" is reused.
- **Proof of interruption:** add a bot-side event stream (option 2 in discussion) so evidence comes from the bot itself, not only from audio.
- **UI:** new standalone app (`testbot-ui/`), not part of `voicera_frontend`.
- ASR/TTS for the testbot come from this repo (`ai4bharat_stt_server`, `ai4bharat_tts_server`, Bhashini services).

## v1 caller behaviours
1. **Barge-in** — configurable trigger (after N ms / at phrase / random), content (backchannel = should NOT interrupt, interjection, full utterance).
2. **Follow-up question** — depends on bot's last answer.
3. **Re-ask on invalid answer** — LLM judge scores reply; rephrase/repeat up to N times, then fail.

Roadmap: noise/telephony degradation, accents, disfluencies, topic switches, personas, code-switching, real PSTN mode.

## How an interruption is proven (req. 6)
Mark a barge-in **verified** only if all hold:
1. Testbot logs exact send time of the interrupting audio, and bot was mid-speech then (bot `bot_started_speaking` with no `bot_stopped_speaking` yet).
2. Bot's downlink audio actually goes silent; report interruption-to-silence latency (last non-silent frame − interruption start).
3. Bot emits its interruption signal (`clearAudio` on the wire + `interruption` bot_event) and its next reply addresses the new content (judge).

Controls: negative control (backchannel must NOT stop the bot) and a no-interruption baseline run. Failure reasons: `not speaking at the time`, `didn't stop`, `stopped but ignored content`.

## Findings about the existing bot (`voice_2_voice_server/`)
- Endpoints: `/agent/{agent_id}` (Vobiz), `/plivo/agent/{agent_id}`, `/browser/agent/{agent_id}` (sends `transcript` events).
- Uplink: JSON `start` first, then `media` frames: base64 L16, 16 kHz, mono. `stop` on hangup.
- **Docs are wrong about downlink event names.** `docs/reference/websocket-api.md` says `media`/`clear`; the real serializer (pipecat Plivo serializer + `serializer/vobiz_serializer.py`) emits **`playAudio`** and **`clearAudio`**. The testbot client must handle these.
- Interruption stack: `BargeInInterruptionProcessor` + `MinWordsInterruptionStrategy` (per-agent `interruption_min_words`, default 1) + Silero VAD (`api/bot.py` ~L450-480) + greeting guard (`utils/audio/greeting_interruption_filter.py`) that **blocks interruptions during the greeting** (expected, so barge-in during greeting should be WARN not FAIL when `ignore_user_speech_before_greeting` is on).
- Existing telemetry: `utils/metrics/call_metrics_observer.py` (per-turn STT/LLM/TTS TTFB). Recording goes to MinIO; a meeting record is created in the backend.
- Outbound calling exists: `/outbound/call/`, `make_outbound_call_vobiz` in `api/server.py` (for the telephony phase).

## Work done on this branch (all uncommitted)

### Testbot package: `testbot/` (Python, 144 tests passing)
Built test-first: the tests were written and confirmed failing (10 collection errors) before any implementation.

| Module | Role |
|---|---|
| `protocol.py` | Parse downlink (`playAudio`/`media`, `clearAudio`/`clear`, `transcript`, `bot_event`, `test_start`); build `start`/`media`/`stop`. Garbage never raises. |
| `audio.py` | L16 helpers: tone/silence/rms/chunk/mix/wav. |
| `events.py` | `Clock` (single reference clock), `EventLog` (ordered, JSONL, UTF-8, rejects corrupt lines). |
| `playout.py` | Models what the caller actually *hears*: bot TTS arrives faster than real time, frames play serially, `clearAudio` discards unplayed audio. Interruption analysis runs on this, not on arrival time. |
| `verifier.py` | `verify_barge_in` (4 checks: speaking_at_fire, audio_stopped, bot_signal, content_addressed; statuses pass/fail/warn/invalid/unverified; failure reasons not_speaking, did_not_stop, no_bot_signal, too_slow, ignored_content, content_unchecked) and `verify_backchannel` (negative control). |
| `behaviors.py` | `BargeInPolicy` (after_ms / at_phrase / random with seed), `ReAskPolicy`, `FollowUpPolicy`. Pure logic. |
| `scenario.py` | Strict YAML/dict loader (unknown keys rejected, hi/mr only, int seed, validated behaviours/turns/thresholds, stable `config_hash`). |
| `assertions.py`, `metrics.py` | Threshold evaluation (missing metric = fail), nearest-rank percentile, longest dead air. |
| `recorder.py` | Time-aligned `bot.wav`/`testbot.wav`/`mixed.wav`, `events.jsonl`, replayable `frames.jsonl`, `summary.json`. |
| `session.py` | Live websocket caller: handshake, receive loop into recorder/events, real-time-paced `send_audio`, `wait_for`. |

`tests/fake_bot.py` is an in-process fake Voicera websocket with knobs (interruptible, min_interrupt_ms, send_clear, send_events) used by `test_session_integration.py` to reach every verdict end to end.

Run: `cd testbot && ../.venv-runtime/bin/python -m pytest` (about 10 s).

### Bot side: `voice_2_voice_server/` (33 tests passing on pinned pipecat 0.0.98; 27 + 6 skipped/n.a. on the 1.8.1 project venv)
- `utils/metrics/test_event_observer.py`: `TestEventObserver` emits `{"event":"bot_event","name":...,"t_ms":...}`. Tolerates both pipecat 0.0.98 (`StartInterruptionFrame`) and 1.x.
- `utils/test_session.py`: `TestSessionGate` (endpoint off unless `TESTBOT_ENABLED`; optional `TESTBOT_TOKEN` via `?token=`, constant-time compare) and `build_test_start`.
- `api/bot.py`: optional `event_callback` on `bot()`/`run_bot()`; attaches the observer only when given.
- `api/server.py`: new `/test/agent/{agent_id}` websocket (browser protocol plus `test_start` handshake and `bot_event` stream; meeting recorded with `call_type="test"`).
- Tests: `voice_2_voice_server/tests/` (run from `voice_2_voice_server/`: `../.venv-runtime/bin/python -m pytest tests -p no:cacheprovider`).

Verified in the pinned environment (pipecat 0.0.98, `requirements.txt`):
- `import api.server` works; the `/test/agent` endpoint is covered by `tests/test_test_endpoint.py` using Starlette's TestClient with `bot`, the backend config fetch and meeting creation stubbed: disabled-by-default rejection, token handling, `test_start` handshake, `bot_event` and `transcript` forwarding, meeting tagged `call_type="test"`, unknown agent, and non-`start` first message.
- `tests/test_observer_in_pipeline.py` runs `TestEventObserver` inside a real pipecat `Pipeline`/`PipelineTask`: each of the four speaking events is reported exactly once across a 3-hop pipeline.
- A bug found and fixed by the endpoint test: a non-`start` first message returned without closing the socket (client would hang). The existing browser endpoint has the same pattern; left as is.

**Not verified yet (needs the full stack and credentials):** a real call through `bot()` with real STT/TTS/LLM. So we have not yet seen real `bot_started_speaking`/`interruption` events fire from a live pipeline, nor `clearAudio` from the real serializer on a real barge-in, nor the greeting-guard behaviour. The `api/bot.py` change is only exercised via `py_compile` and the stubbed endpoint test.

Recreate the pinned test env (the project `.venv-runtime` has pipecat 1.8.1 and cannot import `api`):
`uv venv --python 3.11 .venv-098 && uv pip install --python .venv-098/bin/python -r voice_2_voice_server/requirements.txt pytest pytest-timeout`
then, from `voice_2_voice_server/`: `../.venv-098/bin/python -m pytest tests -p no:cacheprovider --timeout=30`.
(macOS has no `timeout` command; use `--timeout` from pytest-timeout.)

Other caveats:
- The observer and gate module were written before their tests, so those tests are retroactive, not test-first.
- A design bug was found by the integration test and fixed: bot replies starting within the merge gap of interrupted speech were merged into the same run and distorted the stop time. Verifier merge gap is now 100 ms, with a regression test.

### UI mock: `testbot-ui/mock/index.html`
Static clickable mock, all data fabricated. Includes a global filter bar (From/To dates with presets, Created by, multiselect Language) and Voicera-style RBAC: org-scoped, owner vs member. Owners manage all org runs; members can view org runs but only re-run, delete, or steer their own (assumption mirroring the existing meetings behaviour; confirm). Steering modes: Auto (brain decides, reproducible), Assisted (brain proposes, human approves), Manual (human drives, brain off).

## Next steps (in order)
1. **Run against the real stack** (backend + Mongo/FerretDB + STT/TTS/LLM keys, pinned pipecat): start the voice server with `TESTBOT_ENABLED=1`, connect a `testbot.session.Session` to `/test/agent/<agent_id>`, and confirm real `test_start`, `bot_event`s, `playAudio`, and `clearAudio` on a real barge-in, including the greeting-guard case and `interruption_min_words` > 1. Needs a real agent id; the stubbed tests cannot show this.
2. **Speaker:** pre-recorded WAV / TTS (ai4bharat) clips so barge-in is deterministic; then VAD + ASR + LLM brain + TTS for free-form calls.
3. **Scenario runner:** glue scenario -> policies -> `Session` -> `verify_*` -> `assertions.evaluate` -> run report (JSON) with exit code for CI. Wire `BargeInPolicy.should_fire` to `Session.bot_speech_ms()` and the bot transcript.
4. **Judge:** LLM validity check for Hindi/Marathi (`llm_server/`), with a human-labelled calibration set. Feeds `next_reply_ok` and `ReAskPolicy.decide`.
5. **API + real UI:** FastAPI for scenarios/runs/results/live control websocket; replace the mock. Enforce RBAC server-side (JWT `org_id` scoping, owner vs member), with `date_from`/`date_to`, `created_by`, and multi-value `language` filters like `/meetings`.
6. **Human steering:** pre-call edits plus live modes (auto/assisted/manual), inject utterance, force barge-in/re-ask, replay-and-branch; log all as `human_intervention` events.
7. **Telephony phase:** same Session logic over Vobiz outbound; avoid Vobiz-to-Vobiz hairpin; watch CLI/TRAI rules, concurrency, cost.

## Open questions / risks
- Does the bot send anything else useful? Currently only `clearAudio` and `transcript`; the new observer adds the rest.
- Clock alignment: testbot timestamps on frame arrival include network jitter; record and report it.
- Echo: mute testbot ASR while it speaks except when deliberately simulating overlap.
- Hindi/Marathi ASR errors on the testbot side can cause false failures; flag low-confidence segments.
- TTS naturalness (Parler-TTS) for the caller; check quality before relying on it.
- Judge reliability and data handling (recordings, PII, retention).
- Repo has untracked `.env`, `.venv-runtime/`, `frontend/`, `.DS_Store`; do not commit them. Python for local runs: `.venv-runtime/bin/python` (3.11).

## Requirements checklist (from the draft)
1 websocket test: Session + fake-bot tests done, real endpoint unverified · 2 behaviours: policy logic done and tested, runner not wired · 3 capture: recorder done and tested · 4 UI: mock only · 5 telemetry: bot-side observer and event log done · 6 interruption proof: verifier done and tested (incl. negative control) · 7 human steering: mock only · 8 regression config: scenario schema and assertions done, runner not wired.
Gaps flagged earlier: testbot self-tests, judge calibration, single reference clock, data retention, cost caps, flake handling, roles/access, alerting and trend reports.
