# VoicEra Simulator

> A testbot that calls a VoicEra telephony agent the way a provider would, then
> produces verifiable evidence about interruptions, latency and call quality.

Full documentation: [Simulator service page](../../docs/developer/services/simulator.md).

## Layout

| Module | Role |
|--------|------|
| `protocol.py`, `codec.py` | Plivo/Vobiz JSON wire protocol; mu-law (8 kHz) and L16 (16 kHz) audio |
| `session.py` | Live websocket caller: handshake, recording, real-time paced `send_audio`, silence keepalive |
| `playout.py` | Models what the caller actually *hears* (TTS arrives faster than real time; `clearAudio` flushes) |
| `verifier.py` | `verify_barge_in` / `verify_backchannel` with independent evidence |
| `presets.py`, `caller_speech.py` | Built-in scenarios (ten languages), the caller's voice (Sarvam Bulbul) and mixed-language speech; `languages.py` is the language catalogue |
| `runner.py`, `waveform.py` | One simulated call -> a JSON-ready result with timeline, transcripts and waveform peaks |
| `behaviors.py`, `scenario.py`, `assertions.py`, `metrics.py` | Behaviour policies, strict scenario files, threshold checks (not wired to the runner yet) |
| `events.py`, `recorder.py` | One reference clock, event log, time-aligned WAVs, replayable frames |

The API (`apps/api`: `routers/simulator.py`, `services/simulator_service.py`, `tasks/simulator_tasks.py`)
stores and serves runs; the page lives in `frontend/src/components/simulator/`.

## Use

Enable the route on a development runtime (see `.env.example`):

```bash
SIMULATOR_ENABLED=1        # SIMULATOR_TOKEN=... optional, sent as X-Simulator-Token
```

```python
from apps.simulator import audio
from apps.simulator.session import Session, simulator_url
from apps.simulator.verifier import verify_barge_in

url = simulator_url("http://localhost:7860", org_id, agent_id)
async with Session(url, "call-1", "stream-1", token=None) as s:
    await s.wait_for(lambda: s.bot_speech_ms() >= 600)
    fire = await s.send_audio(audio.tone(400, s.sr), label="barge_in")
    ...
    verdict = verify_barge_in(fire, s.playout, s.events, next_reply_ok=True,
                              observed_until_ms=s.now_ms())
```

## Test

From the repository root:

```bash
python -m pytest apps/simulator/tests apps/runtime/tests -q
```

`requirements.txt` lists what the client needs beyond the runtime image
(`websockets`, `numpy`, `pyyaml`).
