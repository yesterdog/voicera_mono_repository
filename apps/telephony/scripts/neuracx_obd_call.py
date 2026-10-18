"""Place one NeuraCX outbound (OBD) call that streams into a Voicera agent.

Standalone, stdlib-only, run manually — not imported by the runtime or API.
This is the stop-gap for outbound until a proper NeuraCX ``client.py`` is
built (see ``apps/telephony/providers/neuracx/__init__.py``):

    python3 apps/telephony/scripts/neuracx_obd_call.py +91XXXXXXXXXX            # dry run
    python3 apps/telephony/scripts/neuracx_obd_call.py +91XXXXXXXXXX --send

NeuraCX dials ``to_number`` from ``--from``; once answered it opens the same
WS stream an inbound call would, so the agent behind ``--stream-url`` handles
the conversation unchanged. Defaults target the BSNL instance and the
``bsnl neura`` agent (nginx route ``/server/neuracx/agent/bsnl-neura``).

Credentials: a file (default ``~/neura_bsnl_api``, keep it chmod 600) with
one labelled value per line — a line containing "client" holds the client
id, a line containing "key" holds the API key, e.g. ``api key: <value>``.

API facts confirmed against the live BSNL instance on 2026-10-18, where they
differ from https://neuracx.io/developer-docs:
- Base URL is the portal's ``obdProductionUrl`` from ``<portal>/assets/config.json``.
- The status-callback field is ``call_events_webhook`` (as in their GitHub
  SDK); the docs' ``pingback_url`` is rejected when ``call_events`` is set.
- ``ref_id`` must be alphanumeric only.
- The callback URL must be whitelisted in the portal's Webhook Config, else
  403 "call events webhook URL not whitelisted or inactive". Until it is,
  pass ``--no-events``.
- ``start_phase: answered`` so the greeting isn't spent on the ringing phase;
  ``stream_direction: bidirectional`` so the caller hears the bot.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_BASE_URL = "https://bsnl.neuracx.io:8443"
DEFAULT_FROM = "+919188921002"
DEFAULT_STREAM_URL = "wss://voice.bindit.in/server/neuracx/agent/bsnl-neura"
DEFAULT_STATUS_URL = "https://voice.bindit.in/server/neuracx/bsnl-neura/status"
DEFAULT_CREDS = Path.home() / "neura_bsnl_api"


def load_creds(path: Path) -> tuple[str, str]:
    client_id = api_key = None
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        label, _, value = line.replace("=", ":", 1).partition(":")
        if not value:  # "client id <value>" with no separator
            label, value = line.rsplit(None, 1)
        label, value = label.strip().lower(), value.strip()
        if "client" in label:
            client_id = value
        elif "key" in label:
            api_key = value
    if not client_id or not api_key:
        sys.exit(f"could not find client id / api key in {path}")
    return client_id, api_key


def build_payload(args: argparse.Namespace) -> dict:
    payload = {
        "from_number": args.from_number,
        "to_number": args.to_number,
        "dial_request_expiry": 30,
        "timeout": 30,
        "ref_id": f"voicera{int(time.time())}",
        "next_action_by_api": False,
        "recording": False,
        "stream": {
            "enabled": True,
            "record": False,
            "stream_url": args.stream_url,
            "stream_direction": "bidirectional",
            "start_phase": "answered",
            "chunk_size": 1600,
            "duration": args.duration,
            # Echoed back in the WS start event; the runtime's call-end webhook
            # skips calls tagged outbound (no feedback callback for our own calls).
            "custom_param": {"voicera_direction": "outbound"},
        },
    }
    if not args.no_events:
        payload["call_events_webhook"] = args.status_url
        payload["call_events"] = {
            k: True for k in ("initiated", "ringing", "answered", "completed", "failed", "expired")
        }
    return payload


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("to_number", help="destination in E.164, e.g. +919821444300")
    parser.add_argument("--send", action="store_true", help="place the call (default: dry run)")
    parser.add_argument("--no-events", action="store_true", help="omit status callbacks")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--from", dest="from_number", default=DEFAULT_FROM)
    parser.add_argument("--stream-url", default=DEFAULT_STREAM_URL)
    parser.add_argument("--status-url", default=DEFAULT_STATUS_URL)
    parser.add_argument("--duration", type=int, default=600, help="max stream seconds")
    parser.add_argument("--creds", type=Path, default=DEFAULT_CREDS)
    args = parser.parse_args()

    client_id, api_key = load_creds(args.creds)
    payload = build_payload(args)
    url = f"{args.base_url.rstrip('/')}/api/obd/calls"

    print(f"POST {url}")
    print(f"x-client-id: {client_id[:4]}…  x-api-key: {api_key[:4]}…")
    print(json.dumps(payload, indent=2))
    if not args.send:
        print("\n(dry run — pass --send to place the call)")
        return

    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={"Content-Type": "application/json", "x-client-id": client_id, "x-api-key": api_key},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(resp.status, resp.read().decode())
    except urllib.error.HTTPError as exc:
        print(exc.code, exc.read().decode())
        sys.exit(1)


if __name__ == "__main__":
    main()
