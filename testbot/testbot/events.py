import bisect
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


class Clock:
    """The single reference clock (ms since creation) every testbot timestamp uses."""

    def __init__(self, now: Callable[[], float] = time.monotonic):
        self._now = now
        self._t0 = now()

    def ms(self) -> float:
        return (self._now() - self._t0) * 1000.0


@dataclass
class Event:
    t_ms: float
    source: str
    name: str
    data: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self):
        return {"t_ms": self.t_ms, "source": self.source, "name": self.name, "data": self.data}


class EventLog:
    def __init__(self):
        self.events: List[Event] = []
        self._keys: List[float] = []

    def add(self, t_ms: float, source: str, name: str, **data) -> Event:
        e = Event(t_ms, source, name, data)
        i = bisect.bisect_right(self._keys, t_ms)
        self._keys.insert(i, t_ms)
        self.events.insert(i, e)
        return e

    def find(self, name: str, after_ms: Optional[float] = None, source: Optional[str] = None):
        return [e for e in self.events if e.name == name
                and (after_ms is None or e.t_ms >= after_ms)
                and (source is None or e.source == source)]

    def first(self, name: str, **kw) -> Optional[Event]:
        f = self.find(name, **kw)
        return f[0] if f else None

    def write_jsonl(self, path) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            for e in self.events:
                fh.write(json.dumps(e.to_dict(), ensure_ascii=False) + "\n")

    @classmethod
    def read_jsonl(cls, path) -> "EventLog":
        log = cls()
        for n, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            try:
                d = json.loads(line)
                log.add(d["t_ms"], d["source"], d["name"], **d.get("data", {}))
            except (ValueError, KeyError, TypeError) as exc:
                raise ValueError(f"corrupt event log line {n}: {exc}") from exc
        return log
