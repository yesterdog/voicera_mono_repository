import pytest

from apps.simulator.assertions import evaluate
from apps.simulator.metrics import longest_dead_air_ms, percentile


def test_percentile_nearest_rank():
    assert percentile([10, 20, 30, 40, 50], 50) == 30
    assert percentile([10, 20, 30, 40, 50], 95) == 50
    assert percentile([7], 95) == 7
    assert percentile([5, 1, 3], 100) == 5       # unsorted input
    assert percentile([], 95) is None
    with pytest.raises(ValueError):
        percentile([1], 101)


def test_dead_air_gap_between_speakers():
    assert longest_dead_air_ms([(0, 1000)], [(1500, 2000)], 2000) == 500


def test_dead_air_includes_leading_and_trailing():
    assert longest_dead_air_ms([(1000, 1200)], [], 3000) == 1800  # trailing
    assert longest_dead_air_ms([(2000, 2100)], [], 2100) == 2000  # leading


def test_overlap_means_no_gap():
    assert longest_dead_air_ms([(0, 1500)], [(1000, 2000)], 2000) == 0


def test_no_speech_is_all_dead_air():
    assert longest_dead_air_ms([], [], 4000) == 4000


def test_intervals_clipped_to_call_bounds():
    assert longest_dead_air_ms([(0, 9000)], [], 2000) == 0


M = {"barge_in_stop_ms": 440, "turn_latency_p95_ms": 1900, "dead_air_ms": 800,
     "reasks": 0, "goal_completed": True}


def test_all_pass():
    res = evaluate(M, {"barge_in_stop_ms_max": 500, "turn_latency_p95_ms_max": 2000,
                       "dead_air_ms_max": 1000, "reasks_max": 2, "goal_completed": True})
    assert all(r.passed for r in res) and len(res) == 5


def test_boundary_inclusive():
    assert evaluate(M, {"barge_in_stop_ms_max": 440})[0].passed
    assert not evaluate(M, {"barge_in_stop_ms_max": 439})[0].passed


def test_failures_report_actual_and_limit():
    r = evaluate(M, {"dead_air_ms_max": 500})[0]
    assert (r.name, r.passed, r.actual, r.limit) == ("dead_air_ms_max", False, 800, 500)


def test_missing_metric_fails_not_passes():
    r = evaluate({}, {"barge_in_stop_ms_max": 500})[0]
    assert not r.passed and r.actual is None


def test_goal_completed_false_fails():
    assert not evaluate({"goal_completed": False}, {"goal_completed": True})[0].passed


def test_no_thresholds_no_results():
    assert evaluate(M, {}) == []


def test_unknown_threshold_rejected():
    with pytest.raises(ValueError):
        evaluate(M, {"typo_max": 1})
