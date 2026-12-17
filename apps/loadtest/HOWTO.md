# How to run a load test (short guide)

This guide shows the steps for a ramp-up, ramp-down test. The full manual is in `README.md`.

## What the test does

- The tool starts many callers. Each caller is a plain Python bot, not a Voicera agent.
- Each caller speaks world-fact questions to one Voicera agent over WSS. Sarvam TTS makes the voice.
- The tool keeps the agent's answers, transcripts and a recording of each call.
- It shows at how many simultaneous calls the agent starts to fail.

## Before you start

1. Use Python 3.11 and run all commands from the repository root.
2. Install the packages: `pip install -r apps/loadtest/requirements.txt`
3. Set the Sarvam key. The key is only for the caller's voice.
   `export SARVAM_API_KEY=...`
4. Get the agent's WSS address. It has this form:
   `wss://<host>/agent/<org-id>/<agent-id>`
   The org ID and agent ID are in the agent's edit page address.
5. Make sure the agent can take the calls. A deployment can limit the number of simultaneous calls
   (the default is 10). Over the limit, calls close at once with code 1013. Raise the limit first.

Each caller makes a real call record in the agent's organisation. 100 callers leave 100 records.

## Step 1: one call alone

Run one call first. It checks the address and gives a baseline for the greeting time.

```bash
python -m apps.loadtest run \
  --url wss://<host>/agent/<org>/<agent> --language en \
  --script apps/loadtest/examples/world_facts_100.txt \
  --callers 1 --call-duration 150 --hang-up-on-time
```

The tool prints the path of the run folder, for example `loadtest-runs/run-20261216-174116`.
Look at `report.md`. All questions must have an answer before you continue.

## Step 2: the ramp test (100 callers)

```bash
python -m apps.loadtest run \
  --url wss://<host>/agent/<org>/<agent> --language en \
  --script apps/loadtest/examples/world_facts_100.txt \
  --callers 100 --ramp-batch 10 --ramp-per-sec 1 \
  --call-duration 150 --hang-up-on-time \
  --workers 4 --max-duration 400
```

What the options do:

| Option | Meaning |
|---|---|
| `--callers 100` | The number of callers in the test. |
| `--ramp-batch 10 --ramp-per-sec 1` | 10 new callers every 10 seconds (the step is batch ÷ rate). |
| `--call-duration 150` | Each call lasts about 150 seconds. The caller keeps asking questions. |
| `--hang-up-on-time` | The caller hangs up at 150 seconds, also in the middle of a question. |
| `--workers 4` | 4 worker processes make the calls (about 100 callers for each worker at most). |
| `--max-duration 400` | Safety stop for the whole test. |

Because every call lasts 150 seconds, the calls leave in the same order as they came. So the load
goes up in steps of 10, reaches 100, and goes down in steps of 10. You do not need a separate
ramp-down option.

Press Ctrl-C one time to hang up all calls and still get the report.

## Step 3: make the HTML report

```bash
python apps/loadtest/examples/proof_html.py loadtest-runs/run-<time of the ramp> \
  --baseline loadtest-runs/run-<time of the one-call test>
```

This writes `proof.html` in the ramp run folder. It is one file. Open it in a browser or send it
as it is. The text is in short, simple sentences (ASD-STE100 style).

The report shows:

- the verdict: at how many simultaneous calls the agent failed, or that the agent refused calls;
- a check that the caller's speech was in the recordings and that the agent heard it;
- the greeting length, the answer rate and the reply time for each load level;
- the length of every call, and which calls the agent ended early.

A question counts as answered only if the agent heard it and replied to it. The tool does not redial.

## Files in the run folder

| File | Content |
|---|---|
| `proof.html` | The report for people (from step 3). |
| `report.md`, `report.json` | The tool's own summary and numbers. |
| `answers.csv` | One row for each question: the question, the agent's answer, what the agent heard. |
| `calls/<id>/call.wav` | The recording of the call. Left channel is the caller, right channel is the agent. |
| `calls/<id>/transcript.json` | The full record of one call, with all events. |
| `timeline.csv` | One row for each second: calls that were active, finished and failed. |
| `worker-N.log` | The log of each worker. |

Run folders are in `loadtest-runs/`. Git ignores this folder. One 100-call run takes about 1 GB.
Use `--record none` to save disk space (answers and transcripts stay).

## Other commands

- `python -m apps.loadtest probe --url wss://...` makes one short call and shows the wire format.
- `python -m apps.loadtest run ... --dry-run` checks the settings, makes one short probe call and makes the caller speech. It starts no test calls.
- `python -m apps.loadtest report loadtest-runs/run-<time>` builds `report.md` again from a finished run.
- `python -m apps.loadtest run --help` lists all options.

## Tests for the tool

```bash
PYTHONPATH=$PWD python -m pytest apps/loadtest/tests apps/runtime/tests/test_simulator_stats.py -q
```
