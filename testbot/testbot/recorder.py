import base64
import json
from pathlib import Path
from typing import Any, Dict, List

from . import audio
from .events import EventLog
from .playout import Playout


class RunRecorder:
    """Collects both audio tracks (time-aligned), raw frames and events for a run."""

    def __init__(self, out_dir, sample_rate: int = 16000):
        self.dir = Path(out_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.sr = sample_rate
        self.bot_playout = Playout(sample_rate)
        self.testbot_playout = Playout(sample_rate)
        self.events = EventLog()
        self._frames: List[Dict[str, Any]] = []

    def bot_audio(self, t_ms: float, pcm: bytes) -> None:
        self.bot_playout.on_audio(t_ms, pcm)
        self._frames.append({"dir": "bot", "t_ms": t_ms, "pcm_b64": base64.b64encode(pcm).decode()})

    def testbot_audio(self, t_ms: float, pcm: bytes) -> None:
        self.testbot_playout.on_audio(t_ms, pcm)
        self._frames.append({"dir": "testbot", "t_ms": t_ms, "pcm_b64": base64.b64encode(pcm).decode()})

    def clear(self, t_ms: float) -> None:
        self.bot_playout.on_clear(t_ms)
        self._frames.append({"dir": "clear", "t_ms": t_ms})

    def event(self, t_ms: float, source: str, name: str, **data) -> None:
        self.events.add(t_ms, source, name, **data)

    def finalize(self, duration_ms: float, meta: Dict[str, Any]) -> None:
        bot = self.bot_playout.render(duration_ms)
        tb = self.testbot_playout.render(duration_ms)
        audio.write_wav(self.dir / "bot.wav", bot, self.sr)
        audio.write_wav(self.dir / "testbot.wav", tb, self.sr)
        audio.write_wav(self.dir / "mixed.wav", audio.mix(bot, tb), self.sr)
        self.events.write_jsonl(self.dir / "events.jsonl")
        with open(self.dir / "frames.jsonl", "w", encoding="utf-8") as fh:
            for row in self._frames:
                fh.write(json.dumps(row) + "\n")
        (self.dir / "summary.json").write_text(json.dumps({
            "duration_ms": duration_ms, "sample_rate": self.sr, "meta": meta,
            "files": ["bot.wav", "testbot.wav", "mixed.wav", "events.jsonl", "frames.jsonl"],
        }, ensure_ascii=False, indent=2), encoding="utf-8")
