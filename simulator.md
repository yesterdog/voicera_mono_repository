# Voicera Simulator — Handoff

Branch: `simulator`, which contains `origin/main` (6467128) merged in. The simulator now has a working end-to-end path: a **Simulator page** in the app starts a simulated call against any agent, a worker runs it, and the page shows the verdict, timeline, audio and conversation.

Canonical docs: `docs/developer/services/simulator.md` (page, API, protocol, verification model) and `apps/simulator/README.md` (layout). This file is the status and decision log.

## What exists

| Layer | Where | What |
|---|---|---|
| Testbot | `apps/simulator/` | Protocol, mu-law/L16 codec, session (handshake, silence keepalive), playout model, verifier, presets, caller speech (Sarvam Bulbul), run executor, waveform peaks, behaviours, scenario schema, assertions |
| Runtime | `apps/runtime/…/simulator_*`, `routes/simulator.py` | `WS /simulator/agent/{org}/{agent}`, gated by `SIMULATOR_ENABLED` (+ optional `X-Simulator-Token`); telemetry observer; no CallLog is created |
| API | `apps/api/app/{routers,services,tasks}/simulator*` | Org-scoped runs: create/list/detail/audio/delete, filters, RBAC; `SimulatorRuns` collection; ARQ job `run_simulation` |
| Frontend | `frontend/src/components/simulator/`, `src/app/(app)/simulator/` | List with filters, run detail (timeline, audio, conversation, proof, event log), "Run simulation" dialog, live call panel for assisted runs |

## Decisions
- **Any agent can be simulated.** The wire protocol is `?provider=` if given, else the agent's telephony provider, else `vobiz`. Reason: creating a telephony agent through the API provisions an application in the real Vobiz/Plivo account, which a test must not do.
- **Default wire format is mu-law 8 kHz** (what real telephony delivers); L16 16 kHz for Vobiz at 16 kHz. The server announces it in `simulator_start`.
- **Simulator traffic is not call history.** No CallLog, so nothing reaches campaigns or the History page. Runs live in `SimulatorRuns`; audio in MinIO under `simulator/{org}/{run}/`.
- **RBAC** (mirrors the existing meetings/calls behaviour): everything scoped to the token's org; everyone in the org can start and view runs; `super_admin`/`admin` delete any run, members only their own (`can_manage` is computed by the API and drives the UI).
- **The caller speaks with the organisation's own Sarvam key** (Integrations). A run therefore uses a little of that org's Sarvam and the agent's provider quotas.
- **Reply content is not judged.** The verdict says "not judged yet" rather than guessing; the page shows what the agent actually said.
- Interruption proof = independent evidence (agent audible at fire, `clearAudio`/`interruption` signal, audio stopped on the playout model, reply), anchored on the agent's own reaction; a backchannel scenario is the negative control.

## Verified
Run from the repo root with the project venv (`.venv-runtime`, pipecat 1.8.1):

```bash
.venv-runtime/bin/python -m pytest apps/runtime/tests apps/telephony/tests apps/simulator/tests apps/api/tests -q
cd frontend && npm test && npx tsc --noEmit
```
- Python: runtime+telephony **252** (180 upstream + 72 simulator-related), simulator **244**, API **305** of which **84** are simulator. Frontend: **56** (vitest, the repo's first test runner), type-check clean, ESLint clean for the files added here.
- **2 failures are upstream and pre-existing** on `main` (`test_tts_setting_includes_scoped_tree`, `test_sarvam_voice_options_split_by_model`, both Sarvam voice options). They failed before any API change.
- **Against the live stack:** barge-in and backchannel runs on a real Hindi agent (Sarvam STT/TTS, OpenRouter LLM) started from the UI dialog, polled while running, completed, with the conversation including the agent's actual reply. Filters (inclusive day bounds, multi-language, status, verdict, creator, pagination, 422 on bad dates) checked against **real FerretDB**. Deleting a run removed its three audio objects from **real MinIO**.
- Wire-level end-to-end test (`apps/simulator/tests/test_wire_e2e.py`) against the real runtime route, Pipecat transport and serializer with a scripted bot; mutation-checked.

## NOT verified
- **Audible playback in a browser.** The automation tab reports `document.visibilityState = "hidden"`, so Chrome never decodes media (a fresh `new Audio(blobUrl)` behaves the same). The WAV is valid and seeking/playhead logic was verified, but nobody has heard it play through the page. Please press Play once.
- The page under a **member** login (the API enforces it and is tested; the UI just reads `can_manage`).
- The user's own organisation's agent through the page (no login for that org); my test org was used.
- VAD-only interruption (`interruption_min_words=0`), the greeting guard, and Marathi against a real agent.

## Assisted calls (added)
A person can steer a running call: type a line, **Interrupt now**, **End call and verify**. Runner `_steer` in `apps/simulator/runner.py`; commands and live events go through Redis (`app/services/simulator_live.py`); API routes `POST /runs/{id}/commands` and `GET /runs/{id}/live`; UI `LiveCall.tsx`. Creator or admin steers; everyone in the org may watch. Tests: 11 steering (runner), 7 channel, 21 route, 6 job, 19 frontend. Run live against the stack: typed line, interrupt and finish passed through the real agent, and the same flow was driven by clicking in the browser. Known gaps: polling (not WebSocket), the final reply's transcript can be missing after *End call* (reply wait capped at 8 s), the agent's greeting can be interrupted by a typed line if it is sent too early (that is allowed, and recorded).

## Listening live (added)
Any running call can be heard from its run page (**Listen live**, agent and caller muted independently, about one second behind). Worker `_LivePump` (runner.py) publishes both sides' PCM through `RedisChannel.publish_audio`; API `POST /runs/{id}/listen-ticket` + `WS /runs/{id}/listen`; browser `useLiveAudio` + `lib/live-audio.ts` (agent queue, cut on `clear`). Every run now gets a channel, so every run also publishes live events. Verified through the Next.js proxy with a real run (format, 11 s of agent audio, 1.9 s of caller audio, a cut, clean end). **Not verified: hearing it.** The automation tab is hidden and never decodes audio, so please press Listen live once on a running call.

## Call length and download (added)
Assisted calls take a length (30 s to 30 min, default 5 min) when created (`max_duration_s`), show the time left in the live panel (worker `time` events; page counts down locally) and can be extended with `+1 min` / `+5 min` (`extend` command, runner `_steer`; refused beyond 30 min in all). Job timeout is 2400 s. The run page has a **Download** button for the selected audio track (`audioFileName` in `simulator-view.ts`). Verified live: a 30 s call ended on its own at 30 s; an extension raised the limit to 90 s; the dialog, countdown (5:45 left of 6:00 after +1 min) and download filename were checked in the browser (the file save itself was intercepted, not performed).

## Languages and mixed speech (added)
The caller speaks 10 languages (`apps/simulator/languages.py`): hi, mr, en, bn, ta, te, gu, kn, ml, pa; the dropdown lists the agent's own languages first, then the rest (a caution is shown for one the agent lacks). The API no longer requires the agent to be configured for the chosen language. In assisted calls a typed line may mix languages: runs are split by script and each is spoken in its language (`mixed_speech.py`; hi+en tested for real: the agent understood "मुझे अपनी ईएमआई की ड्यू डेट बताइए।"). **The eight new languages' lines are my drafts: have native speakers review them.** All were synthesised and transcribed back for real (word for word). Not tested: a real agent configured for another language (my test agent is Hindi-only), Latin-script Hindi.

## Said vs heard (fixed)
A user saw a full agent transcript but did not hear all of it. Cause: runs ended when the agent reported it had stopped (TTS finishes generating long before it finishes playing), cutting long replies out of the recording and the live stream; the listener also closed its audio context at once when the stream ended. Fixed test-first (`_await_playout_end` in runner.py, bounded by `playout_wait_s`=45 s; `drainSeconds` in live-audio.ts). Real check: a barge-in run's recording now ends with the reply (last audible 16.1 s, final transcript 16.2 s). Not reproduced on the user's own org. Interrupted turns still show generated text beyond what was heard (runtime transcript behaviour, not simulator).

## Findings worth knowing
- Real agents vary run to run: the same agent reacted after 855 ms in one barge-in and 2.0 s in another (it waits for the STT transcript when `interruption_min_words ≥ 1`). Regression thresholds need a distribution, not one run.
- A one-word "हाँ" did **not** interrupt an agent with `interruption_min_words=1`.
- Upstream, not fixed: the Sarvam catalog offers STT model `saarika:v2.5` but the installed Pipecat only accepts `saaras:v3`/`saaras:v4` (the agent fails to start, code 1011); Sarvam STT needs `hi-IN` (plain `hi` yields no transcripts).

## Environment notes
- The stack runs from this repo under compose project `voicera_oss`: `docker compose -p voicera_oss -f docker-compose.yaml up --build -d`. UI :3000, API :8000, runtime :7860, MinIO :9000/:9001. The old `jam_ve` and jambonz stacks were stopped at the owner's request (volumes kept).
- `.env` (untracked) has `SIMULATOR_ENABLED=1` and a generated `SIMULATOR_TOKEN`. A throwaway org "Simulator Lab" (`simulator@example.com`) holds the Sarvam and OpenRouter keys and the agent "Simulator Hindi EMI".
- Two provider keys were printed once in an earlier session transcript; rotate them if that matters.
- **A bad commit was made and undone** (`git add -A` swept in `.venv-runtime/`, ~15k files; `.env` was not included). It was never pushed and is no longer on the branch, but the objects remain in the local git store until `git gc`. `.venv-runtime/` is now listed in `.git/info/exclude`.
- `frontend/vitest.config.mts` and `npm test` are new; `vitest@4` was chosen because 5.x needs `@types/node` ≥ 22 and the project pins 20.

## Next steps (in order)
1. **Judge the reply** (LLM, Hindi/Marathi) and feed it to the verifier's `next_reply_ok`; build a small human-labelled calibration set.
2. **Scenario files and thresholds**: wire `scenario.py` / `assertions.py` to the runner, add repeat runs (seeds) for a latency distribution, and a CI/scheduled regression run with an exit code.
3. **More scenarios**: follow-up question, re-ask on invalid answer (policies exist in `behaviors.py`), a long-running interruption, and Marathi runs against a real Marathi agent.
4. **Steering, next slices**: manual mode (the person drives every caller turn), a WebSocket instead of polling, scripted follow-up questions and re-asks that a person can trigger.
5. **Telephony phase**: the same session over a real Vobiz outbound call; avoid Vobiz-to-Vobiz hairpin; CLI/TRAI rules, concurrency, cost.
6. Report the upstream Sarvam catalog/language issues; consider wiring `pytest` and `vitest` into CI (the Makefile declares `test*` targets without recipes).

## Risks / open questions
- Clock alignment: arrival timestamps include network jitter; fine on loopback, to be measured over real networks.
- `SIMULATOR_ENABLED` has no user auth: keep it off in production and set `SIMULATOR_TOKEN` anywhere reachable.
- Data handling for recordings (PII, retention): runs and audio are kept until deleted; no retention policy yet.
- Cost control: any member can start runs; there is no per-org limit yet.
