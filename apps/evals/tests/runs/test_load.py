"""RN-9 load ramp, the pure core: start offsets, level summaries and decisions."""

from __future__ import annotations

import pytest

from apps.evals.runs.load import start_offsets


def test_same_instant_starts_every_call_at_zero() -> None:
    assert start_offsets(3, "same_instant", seed=1) == [0.0, 0.0, 0.0]


def test_random_starts_fall_inside_one_second_and_repeat_with_the_seed() -> None:
    offsets = start_offsets(40, "random", seed=7)

    assert len(offsets) == 40
    assert all(0 <= t < 1 for t in offsets)
    assert len(set(offsets)) == 40  # spread out, not one instant
    assert offsets == sorted(offsets)  # call i starts at offsets[i]
    assert start_offsets(40, "random", seed=7) == offsets
    assert start_offsets(40, "random", seed=8) != offsets


def test_an_unknown_start_mode_is_refused() -> None:
    with pytest.raises(ValueError, match="same-instant"):
        start_offsets(3, "same-instant", seed=1)  # typo: must not run as random
