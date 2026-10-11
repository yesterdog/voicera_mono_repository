# Voicera Simulator (testbot) — Handoff

Branch: `simulator`, which now **contains `origin/main` (6467128)** merged in. Status: connection layer, evidence model and runtime support are built and tested; the scenario runner, caller "brain" and real UI are not.

Canonical docs: `docs/developer/services/simulator.md` (protocol, security, verification model) and `apps/simulator/README.md` (layout and usage). This file is the status and decision log.

## Goal
Simulate a human caller (bot-to-bot) against a Voicera agent, in **Hindi and Marathi**, to test call **quality** (not load). v1 behaviours: barge-in, follow-up questions, re-ask on invalid answers. Roadmap: noise/telephony degradation, accents, disfluencies, topic switches, personas, code-switching, real PSTN calls via Vobiz.

## What happened to the repo (important)
`origin/main` was restructured into `apps/` (`apps/runtime`, `apps/api`, `apps/telephony`, `apps/providers`) and **deleted `voice_2_voice_server/`**. The merge was done properly rather than around it:
- README/CONTRIBUTING: took upstream (no local edits had been made).
- `voice_2_voice_server/api/{bot,server}.py`: accepted upstream's deletion. The earlier edits (still in commit `84ebf9e`) were **re-implemented** on the new pipeline, not carried over.
- The testbot moved to `apps/simulator/` (the repo's `apps/<name>/` convention) in a pure-move commit.
- The old `TESTBOT_*` / `/test/agent` / `test_start` names became `SIMULATOR_*` / `/simulator/agent/...` / `simulator_start`; this also avoids pytest collecting `test_*.py` modules under `services/`.

Commits since the merge base (oldest first): merge `d4f7d2f`, bot-side port `6b040e3`, move `70ba4b1`, wire support `56b1bfa`, e2e tests `7d2c055`, then docs.

## Where things live
**Runtime (`apps/runtime`)**
- `services/simulator_session.py`: `SIMULATOR_ENABLED` gate, optional `X-Simulator-Token` header (never the URL), supported providers (`vobiz`, `plivo`), `wire_format()`, `simulator_start` handshake.
- `services/pipecat/simulator_events.py`: `SimulatorEventObserver` (bot_event stream, one event per frame, bounded memory) and transcript-turn forwarding.
- `routes/simulator.py`: `WS /simulator/agent/{org_id}/{agent_id}`. **Creates no CallLog** (no call_id), so nothing reaches call history, campaigns or MinIO.
- `run_pipeline` / `run_telephony_bot`: optional `event_sink`.

**Simulator (`apps/simulator`)**: `protocol`, `codec` (numpy G.711 mu-law, bit-exact with `audioop`), `session`, `playout`, `verifier`, `behaviors`, `scenario`, `assertions`, `metrics`, `events`, `recorder`; `ui/mock/index.html`; `tests/`.

## Decisions
- Transport (phase 1): the testbot connects directly to the runtime's simulator WebSocket and acts as the provider's media stream. Real PSTN via Vobiz outbound is a later phase using the same Session logic.
- **Default wire format is mu-law 8 kHz** (the runtime default for telephony), with L16 16 kHz for Vobiz at 16 kHz. The server announces the format in `simulator_start`; the Session adopts it and can assert an expectation. So quality tests exercise the same codec loss callers experience.
- Supported agents: **any**. The wire protocol is `?provider=` if given, else the agent's own telephony provider, else `vobiz`. Reason: creating a telephony agent through the API provisions an application in the real Vobiz/Plivo account, which a test must not do. A `websocket`-category agent needs no provisioning. The `vi` provider and the browser protobuf protocol are not spoken by the simulator.
- Interruption proof: independent evidence (audible-at-fire, audio stopped on the playout model, `clearAudio`/`interruption` signal, reply addresses it), plus a backchannel negative control. See the docs page.
- RBAC (UI mock only): org-scoped via JWT `org_id`; owner vs member. Owners manage all org runs; members see org runs but only re-run/delete/steer their own. This mirrors the existing meetings behaviour and is an **assumption to confirm**.
- Steering modes (UI mock only): Auto (brain decides, reproducible), Assisted (brain proposes, human approves), Manual (human drives).

## Verified
Run from the repo root with the project venv (`.venv-runtime`, pipecat 1.8.1, which matches `apps/runtime/requirements.txt`):

```bash
.venv-runtime/bin/python -m pytest apps/runtime/tests apps/telephony/tests apps/simulator/tests -q
```
- **416 passed** = 180 upstream + 60 new bot-side (`apps/runtime/tests/test_simulator_*.py`, `test_pipeline_event_sink.py`) + 176 simulator. Upstream tests were run before any change as a baseline (180/180).
- Wire-level end-to-end (`apps/simulator/tests/test_wire_e2e.py`): `Session` against the **real** route, Pipecat FastAPI transport, Vobiz/Plivo serializer and observer, with a scripted bot in place of STT/LLM/TTS, over mu-law and L16. Mutation-checked: a bot that never interrupts fails the barge-in tests.
- Flakiness was measured, not assumed: the integration file went from 4/20 failing to 0/30 after two real fixes (one shared "speech run" definition for timing and verifying, and a 40 ms arrival-jitter tolerance in the playout model). E2E: 0/10.

## NOT verified
- **A real call**: real STT/LLM/TTS providers with a real agent. No `bot_event`/`clearAudio` has been seen from a live agent, nor the greeting-guard (`ignore_user_speech_before_greeting`) and `interruption_min_words` behaviour.
- The scripted bot proves the wire contract and the observer; it does not prove how the real agent's VAD/turn strategies behave under a real caller.

## Environment notes
- The Docker stack currently running was started from a different checkout, `/Users/amarchandra/jam_ve/voicera_mono_repository` (branch `jambonz`), with the frontend/nginx from this repo on a **separate Docker network**. That is why UI login returns a 500 (`getaddrinfo ENOTFOUND backend`). Fix by bringing everything up from one directory. Neither stack contains the simulator route.
- Provider credentials exist on disk (Sarvam; OpenRouter stored under `VLLM_API_KEY`/`VLLM_BASE_URL` in the old `voice_2_voice_server/.env`, also listed in `~/Desktop/keys`). The new layout reads the **root `.env`**; nothing was copied. **Those two keys were printed in full once in a Claude session transcript; rotate them if that matters.** Do not commit `.env`.
- Untracked and intentionally not committed: `.env`, `.venv-runtime/`, `frontend/`, `.DS_Store`, `voice_2_voice_server/.env`.

## Next steps (in order)
1. **Real-stack run**: one directory, one compose project (root `docker-compose.yaml`), root `.env` with the provider keys and `SIMULATOR_ENABLED=1`. Create or pick a vobiz/plivo telephony agent that uses Sarvam (STT/TTS) and OpenRouter (LLM), then run a `Session` against `/simulator/agent/{org}/{agent}`. Record what the real agent does on barge-in and tune.
2. **Scenario runner**: scenario file -> policies (`BargeInPolicy.should_fire` fed by `Session.bot_speech_ms()` and bot transcript) -> `Session` -> `verify_*` -> `assertions.evaluate` -> JSON report and CI exit code.
3. **Caller brain**: audio for the caller (pre-recorded/TTS clips first, then VAD + ASR + LLM + TTS in Hindi/Marathi); LLM judge for "valid answer" with a human-labelled calibration set; feeds `next_reply_ok` and `ReAskPolicy`.
4. **API + real UI**: replace the mock; enforce RBAC server-side (JWT `org_id`, owner vs member) with `date_from`/`date_to`, `created_by` and multi-value `language` filters like `/meetings`. Decide how simulator runs are stored (they are deliberately not CallLogs today).
5. **Human steering**: pre-call edits; live auto/assisted/manual, inject utterance, force barge-in/re-ask; log as `human_intervention` events.
6. **Telephony phase**: same logic over Vobiz outbound; avoid Vobiz-to-Vobiz hairpin; CLI/TRAI rules, concurrency, cost.
7. Optional hardening: no CI exists upstream (Makefile declares `test*` targets without recipes); consider wiring `python -m pytest apps/...` into one.

## Risks / open questions
- Clock alignment: arrival timestamps include network jitter; in a loopback test it is small, over real networks it must be measured and reported.
- Echo: mute the testbot's ASR while it speaks unless deliberately simulating overlap.
- Hindi/Marathi ASR errors on the testbot side can create false failures; flag low-confidence segments.
- Judge reliability, and data handling for recordings (PII, retention).
- `SIMULATOR_ENABLED` has no user auth; keep it off in production and use `SIMULATOR_TOKEN` anywhere reachable.
- Requirements checklist: 1 websocket test (done on the wire, not yet on a real agent) · 2 behaviours (policy logic done; runner not wired) · 3 capture (recorder done) · 4 UI (mock only) · 5 telemetry (observer, event log done) · 6 interruption proof (done, tested incl. negative control) · 7 human steering (mock only) · 8 regression config (scenario schema and assertions done; runner not wired).
