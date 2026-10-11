import math
from typing import List, Optional, Sequence, Tuple


def percentile(values: Sequence[float], p: float) -> Optional[float]:
    if not 0 <= p <= 100:
        raise ValueError("p must be within 0..100")
    if not values:
        return None
    s = sorted(values)
    idx = max(0, math.ceil(p / 100 * len(s)) - 1)
    return s[idx]


def longest_dead_air_ms(a: Sequence[Tuple[float, float]], b: Sequence[Tuple[float, float]],
                        end_ms: float, start_ms: float = 0) -> float:
    """Longest stretch in [start, end] where neither side is speaking."""
    ivs = sorted((max(s, start_ms), min(e, end_ms)) for s, e in list(a) + list(b))
    ivs = [(s, e) for s, e in ivs if e > s]
    longest, cursor = 0.0, start_ms
    for s, e in ivs:
        if s > cursor:
            longest = max(longest, s - cursor)
        cursor = max(cursor, e)
    return max(longest, end_ms - cursor if end_ms > cursor else 0.0)
