"""Feedback caller: rings inbound callers back after their call and records their feedback.

Flow:
1. Voicera's runtime POSTs /trigger when an inbound NeuraCX call ends
   (CALL_END_WEBHOOK_URL in the runtime's env). Internal-only; nginx does not
   expose it.
2. We wait a few seconds, then ask NeuraCX (OBD API) to dial the caller from
   the DID they called, streaming the answered call to /ws/{session_id}.
3. /ws bridges the call to Gemini Live (see bridge.py), which asks for
   feedback, listens, thanks them and hangs up.
4. What both sides said is saved verbatim under DATA_DIR/<session_id>/ —
   feedback.json plus the callee's raw audio (caller.wav). No analysis.

Independent of Voicera's pipeline by design: no pipecat, no Voicera agents.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
import uuid
import wave
from pathlib import Path

from fastapi import FastAPI, Header, HTTPException, Request, WebSocket
from pydantic import BaseModel

import neuracx
import settings
from bridge import FeedbackBridge

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("feedback.app")


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if value is None:
        raise RuntimeError(f"{name} is required")
    return value


def _read_secret_token(path: str) -> str:
    raw = Path(path).read_text().strip()
    return re.split(r"[=:\s]+", raw)[-1].strip("\"'")


DATA_DIR = Path(_env("DATA_DIR", "/data"))
PUBLIC_BASE = _env("PUBLIC_BASE_URL", "wss://voice.bindit.in/feedback").rstrip("/")
STATUS_URL = os.environ.get("FEEDBACK_STATUS_URL", "https://voice.bindit.in/feedback/status") or None
TRIGGER_TOKEN = _env("TRIGGER_TOKEN")
GEMINI_MODEL = _env("GEMINI_LIVE_MODEL", "gemini-3.8-live")
GEMINI_VOICE = os.environ.get("GEMINI_VOICE") or None
GEMINI_KEY = _read_secret_token(_env("GEMINI_API_KEY_FILE", "/run/secrets/gem_api_key"))
NEURACX_BASE_URL = _env("NEURACX_BASE_URL", "https://bsnl.neuracx.io:8443")
NEURACX_CREDS = neuracx.load_creds(Path(_env("NEURACX_CREDS_FILE", "/run/secrets/neura_bsnl_api")))
# Only calls to these DIDs get a callback, dialled from that same DID.
CALLBACK_DIDS = {d.strip() for d in _env("CALLBACK_DIDS", "+919188921002").split(",") if d.strip()}
# Delay, max call length, cooldown, min inbound length and the on/off switch
# live in settings.py and can be changed at runtime with fbctl.py.

app = FastAPI(title="Voicera feedback caller")
_last_called: dict[str, float] = {}
_sessions: dict[str, dict] = {}


def _e164(number: str | None) -> str | None:
    """Normalise Indian numbers to +91XXXXXXXXXX; leave others as +<digits>."""
    digits = re.sub(r"\D", "", number or "")
    if len(digits) == 10:
        return "+91" + digits
    if len(digits) == 12 and digits.startswith("91"):
        return "+" + digits
    if len(digits) == 11 and digits.startswith("0"):
        return "+91" + digits[1:]
    return "+" + digits if digits else None


def _session_dir(session_id: str) -> Path:
    d = DATA_DIR / session_id
    d.mkdir(parents=True, exist_ok=True)
    return d


def _save(session_id: str) -> None:
    rec = _sessions[session_id]
    (_session_dir(session_id) / "feedback.json").write_text(json.dumps(rec, indent=2, ensure_ascii=False))


class CallEnded(BaseModel):
    provider: str
    agent_id: str | None = None
    call_sid: str | None = None
    caller: str | None = None  # NeuraCX start.cli
    called: str | None = None  # NeuraCX start.dni
    duration_seconds: float | None = None


@app.get("/health")
async def health() -> dict:
    return {"ok": True}


@app.post("/trigger")
async def trigger(body: CallEnded, x_trigger_token: str = Header(default="")) -> dict:
    if x_trigger_token != TRIGGER_TOKEN:
        raise HTTPException(status_code=401)
    caller, called = _e164(body.caller), _e164(body.called)
    reason = None
    if not settings.get("enabled"):
        reason = "callbacks disabled (fbctl.py set enabled=true to resume)"
    elif body.provider != "neuracx":
        reason = "not a NeuraCX call"
    elif not caller:
        reason = "no caller number"
    elif called not in CALLBACK_DIDS:
        reason = f"called number {called} not in CALLBACK_DIDS"
    elif caller in CALLBACK_DIDS:
        reason = "caller is our own DID"
    elif body.duration_seconds is not None and body.duration_seconds < settings.get("min_inbound_seconds"):
        reason = f"inbound call too short ({body.duration_seconds:.1f}s)"
    elif time.time() - _last_called.get(caller, 0) < settings.get("cooldown_seconds"):
        reason = "caller already called back recently"
    if reason:
        log.info("No callback for %s (%s): %s", caller, body.call_sid, reason)
        return {"scheduled": False, "reason": reason}

    _last_called[caller] = time.time()
    session_id = uuid.uuid4().hex
    _sessions[session_id] = {
        "session_id": session_id,
        "to": caller,
        "from": called,
        "source_call_sid": body.call_sid,
        "source_agent_id": body.agent_id,
        "source_call_seconds": body.duration_seconds,
        "status_events": [],
        "created_at": time.time(),
    }
    _save(session_id)
    asyncio.create_task(_place_call(session_id))
    log.info("Scheduled feedback callback session=%s to=%s after inbound call %s", session_id, caller, body.call_sid)
    return {"scheduled": True, "session_id": session_id}


async def _place_call(session_id: str) -> None:
    rec = _sessions[session_id]
    # One attempt per inbound call: no retries if it isn't answered or no
    # feedback is given.
    await asyncio.sleep(settings.get("delay_seconds"))
    try:
        resp = await neuracx.initiate_call(
            base_url=NEURACX_BASE_URL,
            creds=NEURACX_CREDS,
            from_number=rec["from"],
            to_number=rec["to"],
            ref_id=f"fb{session_id[:24]}",
            # One fixed URL (NeuraCX requires stream URLs to be whitelisted in
            # the portal); the session travels in custom_param instead.
            stream_url=f"{PUBLIC_BASE}/ws",
            status_url=STATUS_URL,
            max_stream_seconds=settings.get("max_call_seconds") + 30,
            custom_param={"voicera_direction": "outbound", "purpose": "feedback", "session_id": session_id},
        )
        rec["obd_request_id"] = resp.get("request_id")
        log.info("NeuraCX accepted feedback call session=%s request_id=%s", session_id, resp.get("request_id"))
    except Exception as exc:
        rec["error"] = str(exc)
        log.error("Feedback call session=%s could not be placed: %s", session_id, exc)
    _save(session_id)


async def _read_until_start(ws: WebSocket) -> dict | None:
    """Consume NeuraCX's ``connected`` preamble; return the ``start`` event (None if it stops first)."""
    while True:
        data = json.loads(await ws.receive_text())
        event = data.get("event")
        if event == "start":
            return data
        if event == "stop":
            return None
        if event != "connected":
            log.warning("Unexpected pre-start event %r", event)


def _session_for_start(start: dict) -> str | None:
    """Find the session: custom_param.session_id, else the newest open session for this number."""
    custom = start.get("custom_parameters") or start.get("custom_param") or {}
    sid = str(custom.get("session_id") or "") if isinstance(custom, dict) else ""
    if not re.fullmatch(r"[0-9a-f]{32}", sid):
        numbers = {_e164(start.get("cli")), _e164(start.get("dni"))}
        open_recs = [r for r in _sessions.values() if r["to"] in numbers and "ended_at" not in r]
        sid = max(open_recs, key=lambda r: r["created_at"])["session_id"] if open_recs else ""
        if sid:
            log.info("Matched stream to session %s by phone number (no session_id in custom params)", sid)
    if sid and sid not in _sessions:
        saved = DATA_DIR / sid / "feedback.json"
        if saved.exists():
            _sessions[sid] = json.loads(saved.read_text())  # survived a restart
    return sid if sid in _sessions else None


@app.websocket("/ws")
async def media_stream(ws: WebSocket) -> None:
    await ws.accept()
    start_message = await _read_until_start(ws)
    if start_message is None:
        await ws.close()
        return
    session_id = _session_for_start(start_message.get("start") or {})
    if session_id is None:
        log.warning("No feedback session for stream start %s; closing", start_message.get("start"))
        await ws.close(code=1008)
        return
    rec = _sessions[session_id]
    log.info("Feedback stream connected session=%s", session_id)
    bridge = FeedbackBridge(ws, api_key=GEMINI_KEY, model=GEMINI_MODEL, voice=GEMINI_VOICE, max_seconds=settings.get("max_call_seconds"))
    try:
        result = await bridge.run(start_message)
    except Exception as exc:
        log.exception("Feedback bridge failed session=%s", session_id)
        result = bridge.result
        result.end_reason = result.end_reason or f"error: {exc!r}"
    turns = result.transcript.turns
    rec.update({
        "neuracx_call_id": result.neuracx_call_id,
        "room_id": result.room_id,
        "answered_at": result.started_at,
        "ended_at": result.ended_at,
        "end_reason": result.end_reason,
        "model": GEMINI_MODEL,
        "conversation": turns,
        # Verbatim, unanalysed: everything the callee said, in order.
        "feedback_text": " ".join(t["text"] for t in turns if t["role"] == "caller"),
        # Whether the callee said anything at all — not a judgement of content.
        "feedback_given": any(t["role"] == "caller" for t in turns),
    })
    if result.caller_audio:
        with wave.open(str(_session_dir(session_id) / "caller.wav"), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(neuracx.WIRE_RATE)
            w.writeframes(bytes(result.caller_audio))
    _save(session_id)
    log.info("Feedback session=%s done (%s): %r", session_id, result.end_reason, rec["feedback_text"])


@app.post("/status")
async def status(request: Request) -> dict:
    try:
        body = await request.json()
    except Exception:
        body = {"raw": (await request.body()).decode("utf-8", "replace")}
    log.info("NeuraCX status: %s", body)
    ref = str(body.get("ref_id") or "")
    for rec in _sessions.values():
        if ref and ref == f"fb{rec['session_id'][:24]}" or (
            rec.get("obd_request_id") and str(body.get("request_id")) == str(rec["obd_request_id"])
        ):
            rec["status_events"].append(body)
            _save(rec["session_id"])
            break
    return {"ok": True}


@app.get("/feedback")
async def list_feedback(x_trigger_token: str = Header(default="")) -> list[dict]:
    """Internal: every stored feedback record, newest first."""
    if x_trigger_token != TRIGGER_TOKEN:
        raise HTTPException(status_code=401)
    recs = []
    for f in DATA_DIR.glob("*/feedback.json"):
        try:
            recs.append(json.loads(f.read_text()))
        except Exception:
            pass
    return sorted(recs, key=lambda r: r.get("created_at", 0), reverse=True)
