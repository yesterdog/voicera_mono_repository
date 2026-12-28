# Usage monitoring (Prometheus + Grafana)

Read-only view of how much each organisation used: **ASR minutes** (audio streamed to
speech-to-text), **TTS characters** and **LLM tokens**, plus call counts. No prices.

```
runtime ──PUT /calls/{id}/metrics──▶ API (CallMetrics) ◀──scrape /metrics── Prometheus ◀── Grafana
```

The API computes the counters from the database at scrape time, so they survive
restarts and agree across workers.

## Start

1. Enable the endpoint: set `METRICS_TOKEN` in the API's `.env` to a long random string
   (empty = `/metrics` answers 404) and restart the API.
2. Put the same token in a file, nothing else in it:
   ```bash
   cd monitoring
   mkdir -p secrets && printf '%s' "<the METRICS_TOKEN>" > secrets/metrics_token
   chmod 700 secrets && chmod 600 secrets/metrics_token
   ```
   `secrets/` is git-ignored. Use `METRICS_TOKEN_FILE=/other/path` to keep it elsewhere.
   `600` works with Docker Desktop. On a Linux host Prometheus runs as an unprivileged user
   (`nobody`) inside the container and cannot read a `600` file owned by you: use
   `chmod 644 secrets/metrics_token` there. The `700` directory still keeps other users of the
   host away from it, and the file stays out of git.
3. Point Prometheus at the API in `prometheus/targets.yml` (default
   `host.docker.internal:8000`, the API's published port; edited live, no restart).
4. Start:
   ```bash
   GRAFANA_ADMIN_PASSWORD='choose-one' docker compose -f docker-compose.monitoring.yaml up -d
   ```
   Grafana: <http://127.0.0.1:13000> (user `admin`), Prometheus: <http://127.0.0.1:19090>.
   Both bind to localhost only; change with `GRAFANA_PORT` / `PROMETHEUS_PORT`.
   There is no anonymous access and no default password. Stop with `docker compose -f docker-compose.monitoring.yaml down` (add `-v` to delete the stored data).

## Dashboard: "VoicERA usage per organisation"

Variables: **Organisation** (listed by name, filtered and grouped by `org_id`, so two organisations with the same name stay separate and a rename does not split history), **Provider**, **Model** (multi-select, default All). Time range
default 30 days.

| Panel | Shows |
|---|---|
| ASR minutes / TTS characters / LLM tokens / Calls (stats) | Exact totals over the selected time range: the counter now minus its value at the start of the range (`X - X offset $__range`); a series that did not exist at the start counts from 0, and a negative result (a deleted call lowered the lifetime total) is clamped to 0. LLM tokens reads "not reported" when no provider returned usage. Calls ignores provider/model. |
| Prometheus scrape, Usage data freshness | Whether `/metrics` is reachable, and whether the API is serving stale numbers because its database refresh failed. |
| ASR minutes per day, TTS characters per day, Calls per day | One stacked bar per day per organisation (`increase(...[1d])`, UTC). A bar dated D is the usage in the 24 h up to midnight D, so a day appears once it has ended: today is in the stats and the table, not yet in the bars. |
| LLM tokens per day | Prompt vs completion. Empty ("not reported") when no series exists. |
| Usage per org over the selected range | One row per organisation: ASR minutes, TTS characters, LLM tokens, calls. An empty cell means not reported. |

## Things to know

- **Series:** `voicera_usage_asr_seconds_total`, `voicera_usage_tts_characters_total`,
  `voicera_usage_llm_tokens_total{kind="prompt|completion"}` (labels `org_id`, `org_name`,
  `provider`, `model`), and `voicera_calls_total{org_id,org_name}`. A stage nobody reported has
  no series: "not reported" is never shown as 0.
- **Cardinality:** orgs × provider × model per metric (50 orgs × 3 providers × 2 models is a
  few hundred series each). Labels carry no transcripts, phone numbers, call ids or user names.
  Renaming an organisation starts a new `org_name` series; the dashboard keys on `org_id` and only borrows the current name for display, so for the few minutes (Prometheus' 5 min staleness) when both names exist, the name lookup in the per-day panels and the table can show an error until the old series expires.
- **Range totals are exact, per-day bars are approximate:** the stats and the table use the
  counter's current value minus its value at the start of the range, so the first call of a new
  org/provider/model is visible straight away (a series new in the range counts from 0). If the
  range reaches back before Prometheus started scraping there is no earlier sample, so the total
  is the lifetime total. The per-day bars still use `increase(...[1d])`, which extrapolates to the
  window edges and ignores the first sample of a new series, so a brand-new series shows in the
  bars only once it changes again. Use the API (`GET /api/v1/usage`) for exact per-day figures.
- **What ASR minutes means:** audio seconds submitted to the STT service (silence included),
  counted by the runtime when the audio is handed over, not as measured by the provider.
- Scrape interval is 30 s. The API sums the database on every scrape (`METRICS_CACHE_SECS=0`),
  so all API workers report the same value. Do not raise `METRICS_CACHE_SECS` with several
  workers: each keeps its own cache, counters can then dip between scrapes and Prometheus
  reads that as a reset.
