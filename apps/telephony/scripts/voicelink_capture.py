"""TEMPORARY standalone WS-frame logger for VoiceLink schema discovery.

VoiceLink's WS audio-frame JSON schema (event names, audio encoding, field
names) is not available from public docs — see the "VoiceLink CPaaS
integration" task brief. Rather than guess and repeat the mistake that cost
days on NeuraCX (docs/frames disagreed on minimum payload size and the
outbound envelope shape), this captures real frames from an actual
VoiceLink-originated call before ``apps/telephony/providers/voicelink/`` is
written. Modeled directly on the capture route from commit 38917a3
("feat(voice_server): temporary NeuraCX WS-frame capture route"), which is
what actually settled the NeuraCX schema.

Deliberately **not** a route in ``apps/runtime/routes/`` and **not**
imported by ``apps/runtime/app.py``: it must not become reachable through
the deployed app just by existing in the tree. It is a standalone FastAPI
app with its own entrypoint, run manually:

    PYTHONPATH="$PWD" python apps/telephony/scripts/voicelink_capture.py [--port 8899]

It listens on ws://127.0.0.1:<port>/voicelink-capture/{session_id} and does
nothing else — no bot, no pipecat, no registry interaction. It does not know
VoiceLink's envelope in advance; it logs whatever arrives, verbatim, as
newline-delimited JSON under ./voicelink-captures/ (gitignored).

Getting a real VoiceLink call to reach this process requires exposing it
publicly (e.g. ngrok, or an nginx/wss rule on the production box like
voice.bindit.in's for NeuraCX) and pointing VoiceLink's dashboard/test-call
config at that URL. That exposure step is Amar's call, not assumed or
performed here — this script only prepares the listener.

REMOVE THIS SCRIPT once the real voicelink/serializers.py is written from
its output.
"""

from __future__ import annotations

import argparse
import json
import traceback
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, WebSocket
from loguru import logger

app = FastAPI(title="voicelink-capture (temporary, not for deploy)")

CAPTURE_DIR = Path(__file__).parent / "voicelink-captures"


@app.websocket("/voicelink-capture/{session_id}")
async def voicelink_capture_endpoint(websocket: WebSocket, session_id: str) -> None:
    """Accept any WS connection and log every frame verbatim, unparsed-schema."""
    await websocket.accept()
    logger.info(f"VoiceLink capture: session={session_id} ACCEPTED")

    CAPTURE_DIR.mkdir(exist_ok=True)
    ts_slug = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = CAPTURE_DIR / f"{session_id}-{ts_slug}.jsonl"

    frame_count = 0
    try:
        with log_path.open("a") as f:
            f.write(
                json.dumps(
                    {
                        "ts": datetime.now(timezone.utc).isoformat(),
                        "event": "session_open",
                        "session_id": session_id,
                        "client_headers": dict(websocket.headers),
                    }
                )
                + "\n"
            )
            f.flush()

            while True:
                msg = await websocket.receive()
                ts = datetime.now(timezone.utc).isoformat()

                if msg["type"] == "websocket.disconnect":
                    f.write(
                        json.dumps({"ts": ts, "event": "disconnect", "code": msg.get("code")})
                        + "\n"
                    )
                    f.flush()
                    logger.info(
                        f"VoiceLink capture: session={session_id} DISCONNECTED "
                        f"code={msg.get('code')} after {frame_count} frames"
                    )
                    break

                frame_count += 1
                if msg.get("text") is not None:
                    text = msg["text"]
                    try:
                        parsed = json.loads(text)
                        record = {
                            "ts": ts,
                            "frame": frame_count,
                            "type": "text",
                            "len": len(text),
                            "json_parse": True,
                            "payload": parsed,
                        }
                    except json.JSONDecodeError:
                        record = {
                            "ts": ts,
                            "frame": frame_count,
                            "type": "text",
                            "len": len(text),
                            "json_parse": False,
                            "payload_preview": text[:500],
                        }
                    logger.info(
                        f"VoiceLink capture: session={session_id} frame#{frame_count} "
                        f"TEXT len={len(text)} json={record['json_parse']}"
                    )
                elif msg.get("bytes") is not None:
                    data = msg["bytes"]
                    record = {
                        "ts": ts,
                        "frame": frame_count,
                        "type": "bytes",
                        "len": len(data),
                        "hex_head": data[:32].hex(),
                    }
                    logger.info(
                        f"VoiceLink capture: session={session_id} frame#{frame_count} "
                        f"BYTES len={len(data)}"
                    )
                else:
                    record = {
                        "ts": ts,
                        "frame": frame_count,
                        "type": "unknown",
                        "raw_keys": list(msg.keys()),
                    }
                    logger.warning(
                        f"VoiceLink capture: session={session_id} frame#{frame_count} "
                        f"UNKNOWN keys={list(msg.keys())}"
                    )

                f.write(json.dumps(record, default=str) + "\n")
                f.flush()
    except Exception as exc:  # noqa: BLE001 - this is a diagnostic dump-everything tool
        logger.error(f"VoiceLink capture: session={session_id} ERROR {exc}")
        logger.debug(traceback.format_exc())
    finally:
        logger.info(
            f"VoiceLink capture: session={session_id} DONE — "
            f"{frame_count} frames captured to {log_path}"
        )


if __name__ == "__main__":
    import uvicorn

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8899)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    logger.info(
        f"VoiceLink capture listening on ws://{args.host}:{args.port}"
        f"/voicelink-capture/{{session_id}} — captures written to {CAPTURE_DIR}"
    )
    uvicorn.run(app, host=args.host, port=args.port)
