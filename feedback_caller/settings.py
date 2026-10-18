"""Runtime-adjustable callback settings.

Defaults come from the environment (.env); overrides set with ``fbctl.py``
are stored in DATA_DIR/settings.json and read on every use, so changes apply
to the next call without a restart.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", "/data"))
SETTINGS_FILE = DATA_DIR / "settings.json"

# name: (env var, default, type, min, max, description)
SPEC: dict[str, tuple[str, str, type, float, float, str]] = {
    "enabled": ("CALLBACKS_ENABLED", "true", bool, 0, 1,
                "Place feedback callbacks at all (true/false)"),
    "delay_seconds": ("CALLBACK_DELAY_SECONDS", "10", float, 0, 600,
                      "Wait after the inbound call hangs up before requesting the callback"),
    "max_call_seconds": ("MAX_FEEDBACK_CALL_SECONDS", "150", int, 20, 1800,
                         "Longest a feedback call may last before we hang up"),
    "cooldown_seconds": ("CALLBACK_COOLDOWN_SECONDS", "0", float, 0, 86400,
                         "Minimum gap between callbacks to the same number (0 = callback after every call)"),
    "min_inbound_seconds": ("MIN_INBOUND_CALL_SECONDS", "0", float, 0, 600,
                            "Skip callbacks for inbound calls shorter than this"),
}


def _parse(name: str, raw: str):
    _env, _default, typ, lo, hi, _desc = SPEC[name]
    if typ is bool:
        value = str(raw).strip().lower()
        if value not in ("true", "false", "1", "0", "yes", "no", "on", "off"):
            raise ValueError(f"{name} must be true or false")
        return value in ("true", "1", "yes", "on")
    value = typ(float(raw))
    if not lo <= value <= hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    return value


def _overrides() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def get(name: str):
    env, default, *_ = SPEC[name]
    overrides = _overrides()
    if name in overrides:
        return _parse(name, str(overrides[name]))
    return _parse(name, os.environ.get(env, default))


def all_settings() -> dict:
    return {name: get(name) for name in SPEC}


def update(changes: dict[str, str]) -> dict:
    overrides = _overrides()
    for name, raw in changes.items():
        if name not in SPEC:
            raise ValueError(f"unknown setting {name!r}; known: {', '.join(SPEC)}")
        overrides[name] = _parse(name, raw)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    SETTINGS_FILE.write_text(json.dumps(overrides, indent=2))
    return all_settings()


def reset(names: list[str] | None = None) -> dict:
    overrides = _overrides()
    for name in names or list(overrides):
        overrides.pop(name, None)
    SETTINGS_FILE.write_text(json.dumps(overrides, indent=2))
    return all_settings()
