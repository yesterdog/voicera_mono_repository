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


---

# v0.2 plan: one call, a plan, and what to test (agreed in discussion; step 1 built, see "Step 1 status")

Everything below was agreed in conversation and has not been built. It replaces the "pick a scenario in a dialog" model. Items marked **Open** still need a decision.

## 1. One kind of call, driven by a plan
- The Run simulation dialog goes away. A **New call** page replaces it; starting a call opens the live call page.
- There is no separate Barge-in, Backchannel or Assisted (human) call any more. Every run is the same kind of call. With nothing ticked it is a **smooth call**: the caller listens and nothing interrupts. Old runs stay viewable, and the old scenarios stay in the API for later CI use, but the UI no longer offers them.
- A call is described by a **plan**: structured data (YAML/JSON) with four parts: `call` (language, length), `behaviours` (barge-in, backchannel, follow-up, mash, switcher, noise), `caller` (the structured prompt, section 4) and `checks` (expected answers, judge). The create page is a form over this schema; the same plan can be viewed, edited and exported as text, and the API accepts a plan directly (for nightly runs and CI). Every run stores the **resolved plan it actually ran with**, so editing a plan later never rewrites old results. Secrets never go in plans.
- A plan can `extend` a named base plan; anything changed on the create page is an override recorded in the snapshot. One validator serves the file and the form.
- Grow `scenario.py` / `assertions.py` (a schema and assertions that exist but are not connected to the runner) into this schema instead of starting again.
- **Open:** where plan files live: in the repo (git, CI) or in an in-app organisation library, or both. Leaning to both, with the same schema. Saved profiles (a named plan) wait until someone has typed the same settings three times.

## 2. What to test: tick boxes, each with sensible defaults
Each tick box has a "settings" fold-out. A bare tick must work.

| Test | Default when ticked |
|---|---|
| **Barge-in** | Interrupt once after 2.5 s of agent speech, with a short question in the caller's language. Verified by the existing three-part proof. |
| **Backchannel** | One short "yes" while the agent talks; the agent must not stop. |
| **Follow-up questions** | One follow-up after the agent's first full answer, depth 1, a generic "can you explain that?" (or custom text). |
| **Answer accuracy** | No default: ticking it asks for a question and the expected answer. Checked by keywords, optionally an LLM judge (section 7). |
| **Mash** | Mixed-language speech: the caller's language plus English, 70/30, English used for nouns and short phrases (section 5). |
| **Switcher** | The caller asks the agent to change language (section 6). Only offered when the agent has two or more languages. |
| **Noise** | Low-level street noise, 15 dB below the caller's speech (section 8). |

Results are **per test**, one line each on the run page; the list shows the worst one. A call with nothing ticked shows "Call completed", not "Unverified".

## 3. Human intervention on every call
- The live panel (say a line, **Barge in**, add time, end call, plus noise on/off and level) appears on every running call, not only a special mode.
- A barge-in from the panel can use a typed message; with an empty box it uses the default interruption line.
- **Any manual action pauses the automatic tests** for the rest of the call, and the result says "manually steered", so a test is never counted for a call the person changed. The person's actions are logged as events.

## 4. The caller's structured prompt
Fields, not free text: `persona` (cooperative, impatient, confused, terse, chatty, hostile, plus an optional note), `goal` (what it wants and what counts as success), `opening` (the first thing it asks, optional), `knows` (facts it reveals only when asked), `language style` (pure, or mixed: second language and share), `wording` (model, temperature 0). The system assembles the final prompt: a fixed contract (one short sentence at a time, never reveals it is a test, right script per language, length cap) + the fields + the conversation so far. Every generated line goes through a **validator** (script rule, one language at a time where required, length) and is rejected or regenerated if it fails. Each run stores the resolved prompt, the model and the exact lines spoken. The *when* of each behaviour stays in code; the prompt supplies only the words. Interruption wording can respond to earlier turns, not to the agent's current sentence (its text is not available until the turn ends). Scripted lines (the current canned lines) are the fallback when the prompt is empty.
- **Open:** which LLM. Leaning to the organisation's OpenRouter key (the same one the agent uses) with a small fast default, changeable in the plan. Hindi and Marathi quality of that model is untested.

## 5. Mash: mixed languages inside a sentence
Example: "I can come, लेकिन पक्का बता नहीं सकता". Settings: the languages, the share of each, where mixing happens (nouns, fillers, phrases). Output contract: Hindi words in Devanagari, English words in Latin, so the existing script-based splitter (`mixed_speech.py`) voices each part; a transliteration step handles Hindi a person typed in Latin letters. Prompting alone writes the sentence but cannot voice it correctly, so it is prompt + output contract + validator. **To decide with real audio before building:** voice a mixed line as separate runs per language (current) or as one call to the TTS. Proof: the agent's recognised text against what was said (a match score), and whether the meaning survived (judge).

## 6. Switcher: the caller asks the agent to change language
The runtime switches pipelines through an LLM tool, `switch_language`, which the model calls when the caller clearly asks. The caller is in **one language at a time** and changes at a switch point.
```yaml
switcher:
  on: true
  visit: [en, mr]        # default: every other configured language once
  order: sequence        # sequence | random (seeded) | all_pairs
  return_to_start: false
  request_in: current    # current | new  (default current)
  asks: 2                # maximum times the caller asks for one switch before recording a failure
  wait_s: 6              # how long to wait for a switch after each ask; the second ask rephrases
```
- **Several targets:** the agent may have three or more languages. `all_pairs` covers every ordered pair (six for three languages) in one chained call of seven stops. Per-pair separate runs come later via a run matrix. The create page suggests a minimum call length (about 30 to 40 s per switch plus extra asks).
- **How the caller knows it worked** (see the layered evidence): a new runtime event "active language is now X" (instant, the only signal fast enough to decide to re-ask), the voice-language setting, the reply's script (late, and cannot separate Hindi from Marathi), the agent's recognition of the caller's next line, and optionally language detection on the agent's audio (works for any bot, slower, untested for Hindi vs Marathi). A switch passes only when the event, the reply language and the next recognition agree; failures are told apart (no switch, pipelines switched but reply still in the old language, reply right but the caller misheard).
- **Checks:** wrong target (asked for Marathi, got English), a language the agent does not have (should decline), speaking the other language without asking (should not switch). One short caller line in each new phase also checks context is kept. The results show a grid of from-language by to-language.
- Request lines: ten short sentences, each with its own language's name, for requests spoken in the new language; a small seeded table of language names per script for requests in the current language (English, Hindi, Marathi targets first), the rest written by the caller LLM under the same one-language validator.
- Needs a **runtime change**: report `language_switched` (from, to) and the voice language to the simulator channel. Needs a test agent with two or three configured languages (mine is Hindi-only).

## 7. Answer accuracy and the judge
The caller asks the plan's question; the reply is checked against the expected answer: keywords or phrases (cheap, predictable) and optionally an LLM judge. Judge results are shown as "judge-assisted" until a small human-labelled calibration set exists for Hindi and Marathi. The judge is a separate prompt from the caller.

## 8. Noise
Noise goes into the caller's audio (what the agent hears), continuously including silences, mixed under the caller's speech at a level relative to it. Built-in sources are generated, honest approximations, with no licences: white, pink, low-rumble traffic, and speech-like babble from modulated noise; an organisation can also upload its own noise file. It can be turned on or off and adjusted during the call. Most useful result: a check for the agent interrupting itself or reacting when the caller said nothing. Detail: the caller's own track will contain noise, so the waveform and any silence-based logic must account for it.

## 9. Telemetry (new)
The agent's pipeline already measures its own timings (for example text-to-speech time to first byte, seen in the runtime log) but they are not captured. Add a metrics observer to the runtime event stream.
- **Per turn:** end-of-speech decision, speech-recognition delay, LLM time to first token (TTFT) and total, token counts, text-to-speech time to first byte and first audio, characters synthesised, and the response latency the caller measured on the wire.
- **Per call:** p50 and p95 for each stage, interruption counts, totals. Reported separately **per phase and language**, since each language uses its own configuration (this is the comparison between pipelines).
- **Speech-recognition accuracy:** what was said against what the agent understood, as a match score; most useful with noise and Mash.
- Anything a provider does not report is shown as "not reported", never guessed.

## 10. Build order (one commit each, tests first, then a real run)
1. The New call page, the plan as data, the single call type, test selection with defaults, human intervention on every call, per-test results. Mostly rewiring what exists.
2. Telemetry.
3. Noise, with the self-interruption check.
4. Runtime language-switch events, then Switcher, then Mash (after the TTS A/B).
5. The caller prompt with LLM-written lines and the validator, then follow-up questions and answer accuracy with the judge.
6. Plan files and profiles: import/export, API submission, the library.

## 11. Decisions
**Settled:**
- Plan files live in **both** places (repo files for CI, an in-app organisation library), with one schema.
- The caller's LLM runs through **OpenRouter** (the organisation's key); the judge uses the default model.
- `all_pairs` is **one chained call**; per-pair runs come later via a run matrix.
- Dropped: the earlier "configure the bot's languages" item.

**Failed switch, defined.** An ask starts when the caller finishes the request audio and waits `wait_s` for the runtime's "switched to X" event. Passed: the event arrives in time and names the requested language. Another ask (rephrased): no event, up to `asks`. Failed: no event after every ask. Further failure reasons even when an event arrives: *wrong target* (event names another language), *reply in the old language*, *not understood* (the agent's recognition of the caller's next line in the new language is badly off), plus a *slow* warning above a limit. Switch events only count after an ask (one with no ask fails the speak-without-asking check). For agents outside our runtime there is no event, so the result is "unverified" (judged late from the reply language), not "failed".

**Still open:**
- **Mixed-speech voicing:** decided to voice a mixed line as **one TTS call** by default (`voicing: single`); `split` (separate runs per language, built today, audible seams) stays as an option. The listening comparison of both is deferred until Mash is set up.
- **After a failed switch:** `after_failure: probe | stop`. Default `probe` (speak one more line in the new language to see whether the agent adapts anyway); to be confirmed.


## Step 1 status (built)
Built, tested and checked against the real stack: the **New call page** (no modal; the form is drawn from `GET /simulator/catalogue`), the **plan** as validated data (`apps/simulator/plan.py`), one plan-driven call path (`calls.py`; `runner.py` is now only connection and result assembly; `record.py`, `observe.py`, `live.py` hold the rest), tick boxes for **Barge-in** and **Backchannel**, **human intervention on every call** (Barge in with optional typed words, Say it, +time, End call; stepping in pauses the tests that have not run), per-test **results** and an overall verdict (the worst), the list's **Tests** column, and the old scenarios kept as plans in the API.
- Real runs: barge-in + backchannel in one call, 3 of 3 passed on the real Hindi agent; a smooth call ran its 30 s and ended with no verdict; an invalid plan was refused with every problem listed; a person's barge-in with their own mixed Hindi/English words was spoken and recorded.
- A real bug found and fixed on the way: a backchannel fired during a pause between the agent's sentences was reported "invalid: agent was silent". The caller now prepares its line while it waits and fires only while the agent is audible (as the verifier judges it).
- Not yet in the plan: follow-up, answer accuracy, noise, Mash, Switcher, the structured caller prompt, telemetry, plan files, profiles (steps 2 to 6 above). The plan parser refuses those keys until they exist.
- Behaviour changes to know about: a smooth call has no verdict (shown as "Completed"); every call now accepts commands; the idle timeout applies only after a person took part; calls end with reason `tests_complete` when their tests are done.


## Step 1b status (built): behaviours are switched on during the call
Direction changed after step 1: the create page has **no "What to test"**. A call is agent + language + length; the caller listens to the whole call; behaviours are ticked **on the live page after the call has started**; and the person can barge in at any moment. Decisions: the ticked barge-in **repeats on every agent turn** until unticked; the language switch takes a **sequence** of languages (not built yet, see below); Backchannel leaves the page but plans in the API keep it; **one result per activation** (every automatic and every manual barge-in).
- Built and checked on the real agent: tick during the call, 5 barge-ins in ~32 s (4 passed; the 5th was not reacted to by the agent at all: no transcript, no interruption event, a real finding), untick, end. In the browser: the simplified New call page, the live Automatic barge-in box, and the caller's results/lines appearing.
- Mechanics: `barge_in` command (`on`, `after_ms`, `text`), `armed`/`result`/`notice` live events, `Call.run_live_barge_in` (prepares the line while waiting, fires only while the agent is audible, measures without waiting for the whole reply so the reply can be interrupted in turn), every manual barge-in measured in the background.
- Removed on purpose: stepping in no longer pauses a plan's tests (the person chose them); `skipped` now only means the call ended first.
- **Switcher is next and needs the runtime event first** (`language_switched`), a test agent with two or three languages, and the caller's language becoming a timeline. Not started.


## Fix: the caller now replies to the agent (default on)
Symptom: a plain call "started but the caller sends nothing". Cause: the caller said nothing, so the agent's idle handler (`apps/runtime/services/pipecat/idle.py`, `on_user_turn_idle`) ended the call about 30 s after its greeting (38 s in a 60 s call). Fix: `call.respond` (default true, the plan; `{"type":"respond","on":..}` live; a tick box on the live panel) makes the caller reply after each agent turn that ended on its own, alternating "please tell me in detail" and "okay, please go on" (all ten languages; the new lines are drafts, each synthesised and transcribed back word for word). The reply is never over the agent, never right after an interruption, and a one-word reply is not enough (the agent ignored "हाँ"). With replies on, the automatic barge-in no longer asks the agent for more itself. The old scripted scenarios keep `respond: false`. Checked on the real agent: a 75 s call with the caller replying at 9, 34 and 58 s and the agent answering each time (before: hung up at 38 s).


## Transcript download (added)
The Conversation card has Text, CSV and JSON download buttons (`lib/simulator-export.ts`, tested; CSV has a BOM for Hindi in spreadsheets). Checked in the browser on a finished 76 s call: the Text and CSV files it would save were correct (agent, language, start, timed turns, "Agent understood" lines). The file save itself was intercepted, not performed.


## Follow-up questions (built, calls only)
Scope agreed: the caller asks and we record whether the agent answers; whether the answer is *right* needs the judge and is not built. A `follow_up` behaviour (plan: `{"on": true, "questions": [...]}`; live: `{"type":"follow_up","on":..,"questions":[..]}`, a tick box on the live panel) makes the caller ask after the agent's first real answer (the first agent turn that ends on its own after the caller has spoken; the greeting is not an answer), then one question after each further answer. Empty questions mean one general question per language (`presets.followup_line`, drafts for eight languages). Needs replies on (plan refused / live command rejected otherwise). One result per question (`pass` = the agent started answering; `fail` `no_reply` or `hung_up`; `skipped` `call_ended`), with `question`, `index` and `metrics.reply_latency_ms`. The page ticks the box off by itself after the last question (`armed … on: false`).
- Decisions I made without asking, to confirm: depth is the list length (no "ask a follow-up to the follow-up" chain); the pass rule is only "the agent answered" (no length or relevance rule); questions go in a text box, one per line, up to 5.
- Code: `plan.py` (`FollowUp`, `timed_tests()` vs `enabled_tests()`), `channel.py` (`questions_problem`, command), `calls.py` (`_ask_follow_up`, `_observe_follow_up`, the responder asks the question instead of its ordinary reply), tests `test_follow_ups.py`, `test_plan.py`; frontend `LiveBehaviours`, `TestResults`, `simulator-plan.ts` (`lines` field), `simulator-live.ts`, `simulator-view.ts`.
