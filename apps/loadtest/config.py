"""Settings for one load test, validated once so a bad run fails before any call is made."""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

MAX_CALLERS = 2000        # raise only on purpose (allow_large)
MAX_WORKERS = 64
CALLERS_PER_WORKER = 100  # a starting guess: tune from the loop lag the report shows
SECRET_FIELDS = ("token", "sarvam_api_key", "bodhan_api_key")
TTS_PROVIDERS = ("sarvam", "bodhan")


class ConfigError(ValueError):
    """The load-test settings cannot be used; the message says what to change."""


@dataclass
class LoadTestConfig:
    url: str                                   # ws(s)://host/agent/{org}/{agent}  or  .../simulator/agent/{org}/{agent}
    script: str                                # question file: .txt, .csv or .json
    callers: int = 10
    token: Optional[str] = field(default=None, repr=False)          # X-Simulator-Token
    provider: Optional[str] = None             # vobiz | plivo, sent as ?provider= (simulator route only)
    language: str = "hi"
    speaker: str = "shubh"                     # voice name: Sarvam default shubh; with bodhan, "shubh" means the language default
    tts_provider: str = "sarvam"               # who speaks for the callers: sarvam | bodhan
    sarvam_api_key: Optional[str] = field(default=None, repr=False)
    bodhan_api_key: Optional[str] = field(default=None, repr=False)   # key made for IndicSpeak-v2
    sample_rate: Optional[int] = None          # skip the probe call when you already know it
    # shape of the load
    ramp_per_sec: float = 1.0                  # new callers started per second
    ramp_batch: int = 1                        # callers started together at each step (step = batch / ramp_per_sec)
    workers: Optional[int] = None              # slave processes; default from callers
    stop_ramp_at_error_rate: Optional[float] = None
    max_duration_s: Optional[float] = None     # stop the whole test after this long
    # what each caller does
    questions_per_call: Optional[int] = None   # default: every question in the script
    shuffle_seed: Optional[int] = None         # same shuffled order for every caller
    think_time_s: float = 1.0                  # pause after an answer, before the next question
    greeting_timeout_s: float = 40.0
    answer_timeout_s: float = 60.0             # the answer must START within this
    answer_max_s: float = 120.0                # and finish within this
    answer_settle_s: float = 0.8               # quiet time that confirms the answer is over
    answer_stall_s: float = 30.0               # the callee sending nothing for this long mid-answer = stalled call
    abort_after_no_answers: int = 3            # consecutive unanswered questions that end a call (0 = never)
    max_call_s: float = 7200.0
    call_duration_s: Optional[float] = None    # keep asking, cycling through the script, until the call is this long
    hang_up_on_time: bool = False              # with call_duration_s: hang up exactly then, even in the middle of a question
    connect_timeout_s: float = 10.0
    handshake_timeout_s: float = 30.0
    # output
    out_dir: str = "loadtest-runs"
    record: str = "stereo"                     # stereo | none
    max_record_gb: float = 20.0
    stats: bool = True                         # poll GET /simulator/stats (simulator route only)
    slo_p95_ms: float = 4000.0
    slo_error_rate: float = 0.05
    allow_large: bool = False
    cache_dir: Optional[str] = None            # caller speech cache (default: <out_dir>/_speech)

    # ---- derived ----
    def start_offsets(self) -> List[float]:
        """Seconds after the start at which each caller dials: ``ramp_batch`` callers per step."""
        step = self.ramp_batch / self.ramp_per_sec
        return [(i // self.ramp_batch) * step for i in range(self.callers)]

    def worker_count(self) -> int:
        if self.workers:
            return self.workers
        wanted = math.ceil(self.callers / CALLERS_PER_WORKER)
        return max(1, min(wanted, max(1, (os.cpu_count() or 2) - 1), self.callers))

    def dialect(self) -> str:
        """``simulator`` for ``/simulator/agent/..``; ``pipecat`` for the browser-call route ``/agent/..``."""
        return "simulator" if "/simulator/agent/" in urlsplit(self.url).path else "pipecat"

    def wire_url(self) -> str:
        """The URL to dial: ``url`` plus ``?provider=`` when one was chosen."""
        if not self.provider:
            return self.url
        parts = urlsplit(self.url)
        query = [(k, v) for k, v in parse_qsl(parts.query) if k != "provider"]
        query.append(("provider", self.provider))
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))

    def stats_url(self) -> str:
        parts = urlsplit(self.url)
        scheme = {"ws": "http", "wss": "https"}.get(parts.scheme, parts.scheme)
        return urlunsplit((scheme, parts.netloc, "/simulator/stats", "", ""))

    def speech_cache_dir(self) -> Path:
        return Path(self.cache_dir) if self.cache_dir else Path(self.out_dir) / "_speech"

    def per_call_record_cap_bytes(self) -> int:
        if self.record == "none":
            return 0
        return int(self.max_record_gb * 1024 ** 3 / max(1, self.callers))

    def public_dict(self) -> Dict[str, Any]:
        """The settings with every secret removed (safe to write next to the results)."""
        out = asdict(self)
        for name in SECRET_FIELDS:
            out[name] = "***" if out.get(name) else None
        return out

    @property
    def speech_voice(self) -> str:
        """The caller's voice as the speech cache sees it (Sarvam: the speaker, unchanged; Bodhan: provider-qualified)."""
        if self.tts_provider != "bodhan":
            return self.speaker
        from .speech import bodhan_voice
        return "bodhan:" + bodhan_voice(self.language, None if self.speaker == "shubh" else self.speaker)

    def validate(self) -> "LoadTestConfig":
        parts = urlsplit(self.url)
        if parts.scheme not in ("ws", "wss") or not parts.netloc:
            raise ConfigError(f"url must be ws:// or wss://host/agent/<org>/<agent>, got {self.url!r}")
        segments = [p for p in parts.path.split("/") if p]
        if not (len(segments) == 3 and segments[0] == "agent"
                or len(segments) == 4 and segments[:2] == ["simulator", "agent"]):
            raise ConfigError("url path should look like /agent/<org>/<agent> "
                              "(or /simulator/agent/<org>/<agent>)")
        if self.provider is not None and self.dialect() != "simulator":
            raise ConfigError("provider applies to the /simulator/agent route only")
        if self.callers < 1:
            raise ConfigError("callers must be at least 1")
        if self.callers > MAX_CALLERS and not self.allow_large:
            raise ConfigError(f"callers={self.callers} is above {MAX_CALLERS}; pass allow_large to confirm")
        if self.workers is not None and not 1 <= self.workers <= MAX_WORKERS:
            raise ConfigError(f"workers must be between 1 and {MAX_WORKERS}")
        if self.workers is not None and self.workers > self.callers:
            raise ConfigError("workers cannot be more than callers")
        if self.ramp_per_sec <= 0:
            raise ConfigError("ramp_per_sec must be greater than 0")
        if not isinstance(self.ramp_batch, int) or self.ramp_batch < 1:
            raise ConfigError("ramp_batch must be a whole number, at least 1")
        if self.hang_up_on_time and self.call_duration_s is None:
            raise ConfigError("hang_up_on_time needs call_duration_s")
        if self.tts_provider not in TTS_PROVIDERS:
            raise ConfigError("tts_provider must be one of: " + ", ".join(TTS_PROVIDERS))
        if self.record not in ("stereo", "none"):
            raise ConfigError("record must be 'stereo' or 'none'")
        if self.provider is not None and self.provider not in ("vobiz", "plivo"):
            raise ConfigError("provider must be 'vobiz' or 'plivo'")
        for name in ("think_time_s", "answer_settle_s"):
            if getattr(self, name) < 0:
                raise ConfigError(f"{name} cannot be negative")
        for name in ("greeting_timeout_s", "answer_timeout_s", "answer_max_s", "answer_stall_s", "max_call_s",
                     "connect_timeout_s", "handshake_timeout_s", "max_record_gb"):
            if getattr(self, name) <= 0:
                raise ConfigError(f"{name} must be greater than 0")
        if self.call_duration_s is not None and not 0 < self.call_duration_s < self.max_call_s:
            raise ConfigError("call_duration_s must be greater than 0 and less than max_call_s")
        if self.answer_max_s < self.answer_timeout_s:
            raise ConfigError("answer_max_s must not be smaller than answer_timeout_s")
        if self.abort_after_no_answers < 0:
            raise ConfigError("abort_after_no_answers cannot be negative")
        if self.questions_per_call is not None and self.questions_per_call < 1:
            raise ConfigError("questions_per_call must be at least 1")
        if self.sample_rate is not None and self.sample_rate not in (8000, 16000):
            raise ConfigError("sample_rate must be 8000 or 16000")
        if self.stop_ramp_at_error_rate is not None and not 0 < self.stop_ramp_at_error_rate <= 1:
            raise ConfigError("stop_ramp_at_error_rate must be within (0, 1]")
        if not 0 <= self.slo_error_rate <= 1:
            raise ConfigError("slo_error_rate must be within [0, 1]")
        if self.max_duration_s is not None and self.max_duration_s <= 0:
            raise ConfigError("max_duration_s must be greater than 0")
        return self


def load_config_file(path: str) -> Dict[str, Any]:
    """Read a JSON settings file (secrets stay in the environment, not in the file)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read settings file {path}: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must hold a JSON object")
    known = {f.name for f in fields(LoadTestConfig)}
    unknown = sorted(set(data) - known)
    if unknown:
        raise ConfigError(f"unknown settings in {path}: {', '.join(unknown)}")
    for name in SECRET_FIELDS:
        if name in data:
            raise ConfigError(f"keep {name} out of the settings file; use the environment")
    return data
