"""RN-9 load ramp, the pure core: start offsets, level summaries and decisions."""

from __future__ import annotations

import pytest

from apps.evals.common.config import Thresholds, load_config
from apps.evals.runs.load import (
    CallOutcome,
    LevelSummary,
    highest_passing_level,
    judge_level,
    start_offsets,
    stop_reason,
    summarise_level,
)

THRESHOLDS = load_config().thresholds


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


def ok(*replies: float, greeting: float | None = 1.0) -> CallOutcome:
    return CallOutcome("completed", greeting_delay_s=greeting, reply_latencies_s=replies)


def bad(error: str = "timeout") -> CallOutcome:
    return CallOutcome("failed", error=error)


def test_summary_counts_calls_started_completed_and_failed_with_errors() -> None:
    outcomes = [ok(), ok(), bad("timeout"), bad("timeout"), bad("ws closed 1011")]

    summary = summarise_level(5, outcomes, client_limited=False)

    assert summary.level == 5
    assert summary.started == 5
    assert summary.completed == 2
    assert summary.failed == 3
    assert summary.errors == {"timeout": 2, "ws closed 1011": 1}


def test_a_call_refused_by_the_targets_call_limit_is_blocked_not_failed() -> None:
    refused = CallOutcome("blocked", error="concurrent call limit reached")

    summary = summarise_level(5, [ok(), bad("timeout"), refused], client_limited=False)

    assert summary.started == 3
    assert summary.blocked == 1
    assert summary.completed == 1
    assert summary.failed == 1
    assert summary.errors == {"timeout": 1}


def test_greeting_and_reply_percentiles_use_nearest_rank_over_all_measured_calls() -> (
    None
):
    # 10 reply times, unordered. Nearest rank: p50 is the 5th, p90 the 9th.
    outcomes = [ok(9.0, 2.0, 7.0, greeting=3.0), ok(4.0, 1.0, 10.0, greeting=1.0)]
    outcomes.append(ok(6.0, 3.0, 8.0, greeting=2.0))
    # A call that failed after a reply still measured it; dropping it would flatter.
    outcomes.append(
        CallOutcome("failed", "dropped", greeting_delay_s=4.0, reply_latencies_s=(5.0,))
    )

    summary = summarise_level(5, outcomes, client_limited=False)

    assert summary.reply_p50_s == 5.0
    assert summary.reply_p90_s == 9.0
    assert summary.greeting_p50_s == 2.0
    assert summary.greeting_p90_s == 4.0


def test_percentiles_are_none_when_nothing_was_measured() -> None:
    summary = summarise_level(1, [bad()], client_limited=False)

    assert summary.reply_p50_s is None
    assert summary.reply_p90_s is None
    assert summary.greeting_p50_s is None
    assert summary.greeting_p90_s is None


@pytest.mark.parametrize("marker", [True, False])
def test_summary_carries_the_client_limited_marker(marker: bool) -> None:
    assert summarise_level(1, [ok()], client_limited=marker).client_limited is marker


def ran(*one_round: CallOutcome, client_limited: bool = False) -> LevelSummary:
    """A level of ``len(one_round)`` calls whose every configured round went the same."""
    outcomes = list(one_round) * THRESHOLDS.load.rounds_per_level
    return summarise_level(len(one_round), outcomes, client_limited)


def with_thresholds(**updates: dict) -> Thresholds:
    """The shipped thresholds with some values changed, e.g. ``load={...}``."""
    return THRESHOLDS.model_copy(
        update={
            name: getattr(THRESHOLDS, name).model_copy(update=values)
            for name, values in updates.items()
        }
    )


def test_level_passes_only_within_both_the_failed_ratio_and_the_p90_limit() -> None:
    limit = THRESHOLDS.latency.reply_p90_max_s
    one_in_five_failed = ran(*[ok(1.0)] * 4, bad())

    assert judge_level(ran(*[ok(limit)] * 5), THRESHOLDS) == "pass"  # "at most"
    assert judge_level(ran(*[ok(limit + 0.1)] * 5), THRESHOLDS) == "fail"
    assert judge_level(one_in_five_failed, THRESHOLDS) == "fail"

    # Both limits come from config.
    lenient = with_thresholds(load={"pass_failed_ratio": 0.2})
    assert judge_level(one_in_five_failed, lenient) == "pass"
    strict = with_thresholds(latency={"reply_p90_max_s": 0.5})
    assert judge_level(ran(*[ok(1.0)] * 5), strict) == "fail"


def test_a_client_limited_level_is_never_the_targets_pass_or_fail() -> None:
    clean = ran(*[ok(1.0)] * 5, client_limited=True)
    broken = ran(*[bad()] * 4, ok(99.0), client_limited=True)

    assert judge_level(clean, THRESHOLDS) == "client_limited"
    assert judge_level(broken, THRESHOLDS) == "client_limited"


def test_a_level_with_refused_calls_is_blocked_not_a_target_pass_or_fail() -> None:
    refused = CallOutcome("blocked", error="concurrent call limit reached")

    within = ran(*[ok(1.0)] * 4, refused)
    also_slow = ran(*[ok(99.0)] * 4, refused)
    all_refused = ran(*[refused] * 5)

    assert judge_level(within, THRESHOLDS) == "blocked"
    assert judge_level(also_slow, THRESHOLDS) == "blocked"
    assert judge_level(all_refused, THRESHOLDS) == "blocked"


def test_a_level_without_enough_evidence_is_inconclusive_not_passed() -> None:
    no_replies = ran(*[ok()] * 5)
    nothing_placed = summarise_level(5, [], client_limited=False)
    one_round_only = summarise_level(5, [ok(1.0)] * 5, client_limited=False)

    assert judge_level(no_replies, THRESHOLDS) == "inconclusive"
    assert judge_level(nothing_placed, THRESHOLDS) == "inconclusive"
    assert judge_level(one_round_only, THRESHOLDS) == "inconclusive"
    # How many rounds make a level complete comes from config.
    one = with_thresholds(load={"rounds_per_level": 1})
    assert judge_level(one_round_only, one) == "pass"
    # Failures already seen still count, however short the level was.
    assert judge_level(summarise_level(5, [bad()] * 5, False), THRESHOLDS) == "fail"


def test_ramp_stops_only_when_failures_pass_the_configured_share() -> None:
    refused = CallOutcome("blocked", error="concurrent call limit reached")

    assert stop_reason(ran(*[ok()] * 4, bad()), THRESHOLDS) is None  # 20 %, not over
    reason = stop_reason(ran(*[ok()] * 3, *[bad()] * 2), THRESHOLDS)
    assert reason == "level 5: 6 of 15 calls failed, over stop_failed_ratio 0.2"

    # A refused call is not a failure, and does not water down the failures.
    assert stop_reason(ran(*[refused] * 5), THRESHOLDS) is None
    mixed = ran(*[refused] * 3, ok(), bad())
    assert stop_reason(mixed, THRESHOLDS) == (
        "level 5: 3 of 6 calls failed, over stop_failed_ratio 0.2"
    )

    # The share comes from config.
    lenient = with_thresholds(load={"stop_failed_ratio": 0.5})
    assert stop_reason(ran(*[ok()] * 3, *[bad()] * 2), lenient) is None


def test_a_client_limited_stop_does_not_blame_the_target() -> None:
    summary = ran(*[ok()] * 3, *[bad()] * 2, client_limited=True)

    assert stop_reason(summary, THRESHOLDS) == (
        "level 5: 6 of 15 calls failed, over stop_failed_ratio 0.2; "
        "the eval agent was client-limited, so these failures cannot be attributed "
        "to the target"
    )


def test_highest_passing_level() -> None:
    good = lambda n: ran(*[ok(1.0)] * n)  # noqa: E731
    slow = ran(*[ok(99.0)] * 20)
    unclean = ran(*[ok(1.0)] * 40, client_limited=True)

    ramp = [good(10), good(1), slow, unclean]
    assert highest_passing_level(ramp, THRESHOLDS).level == 10
    assert highest_passing_level([slow, unclean], THRESHOLDS).level is None
    assert highest_passing_level([], THRESHOLDS).level is None


def test_a_completed_call_without_a_reply_keeps_the_level_from_passing() -> None:
    one_silent = ran(*[ok(1.0)] * 4, ok())
    silent_and_slow = ran(*[ok(99.0)] * 4, ok())
    silent_and_failed = ran(*[ok(1.0)] * 3, ok(), bad())

    assert judge_level(one_silent, THRESHOLDS) == "inconclusive"
    # A level that fails on other grounds still fails.
    assert judge_level(silent_and_slow, THRESHOLDS) == "fail"
    assert judge_level(silent_and_failed, THRESHOLDS) == "fail"


def test_a_failure_on_the_eval_agents_side_is_not_counted_against_the_target() -> None:
    ours = CallOutcome("client_error", error="too many open files")

    summary = ran(*[ok(1.0)] * 2, bad(), *[ours] * 2)

    assert summary.started == 15
    assert summary.failed == 3
    assert summary.errors == {"timeout": 3}
    assert summary.client_errors == {"too many open files": 6}
    assert summary.client_limited
    # Never the target's pass or fail, however the other calls went.
    assert judge_level(summary, THRESHOLDS) == "client_limited"
    assert judge_level(ran(*[ok(1.0)] * 4, ours), THRESHOLDS) == "client_limited"
    # The stop share is over the calls that reached the target: 3 of 9.
    assert stop_reason(summary, THRESHOLDS).startswith("level 5: 3 of 9 calls failed")
    assert stop_reason(ran(*[ok()] * 4, ours), THRESHOLDS) is None
    assert stop_reason(ran(*[ours] * 5), THRESHOLDS) is None


def test_an_unknown_call_status_is_refused() -> None:
    with pytest.raises(ValueError, match="errored"):
        CallOutcome("errored")  # would otherwise count as neither pass nor failure


def test_highest_passing_level_names_the_higher_levels_without_a_verdict() -> None:
    refused = CallOutcome("blocked", error="concurrent call limit reached")
    ramp = [
        ran(ok(1.0), ok()),  # 2: inconclusive, below the pass: not listed
        ran(*[ok(1.0)] * 5),  # 5: pass
        ran(*[ok(99.0)] * 10),  # 10: fail is a verdict on the target
        ran(*[ok(1.0)] * 20, client_limited=True),
        ran(*[ok(1.0)] * 39, refused),
        ran(*[ok(1.0)] * 49, ok()),
    ]

    result = highest_passing_level(ramp, THRESHOLDS)

    assert result.level == 5
    assert result.no_verdict_above == {
        20: "client_limited",
        40: "blocked",
        50: "inconclusive",
    }
    # With no pass at all, every level without a verdict counts as higher.
    none_passed = highest_passing_level(ramp[:1], THRESHOLDS)
    assert none_passed.no_verdict_above == {2: "inconclusive"}


def test_the_pass_rule_judges_reply_p90_not_p50() -> None:
    # 15 replies: 12 at 1 s and 3 at 9 s, so p50 is within the limit and p90 is not.
    slow_tail = ran(*[ok(1.0)] * 4, ok(9.0))

    assert (slow_tail.reply_p50_s, slow_tail.reply_p90_s) == (1.0, 9.0)
    assert judge_level(slow_tail, THRESHOLDS) == "fail"


def test_highest_passing_level_is_the_largest_not_the_first_in_the_ramp() -> None:
    ramp = [ran(*[ok(1.0)] * n) for n in (1, 5, 10)]  # the order a ramp runs in

    assert highest_passing_level(ramp, THRESHOLDS).level == 10


def test_an_inconclusive_level_never_counts_as_the_highest_passing() -> None:
    silent = ran(*[ok()] * 10)

    result = highest_passing_level([ran(*[ok(1.0)] * 5), silent], THRESHOLDS)

    assert result.level == 5


def test_blocked_is_reported_ahead_of_client_limited() -> None:
    # A refusal by the target's limit is a fact whatever state the eval agent was in.
    refused = CallOutcome("blocked", error="concurrent call limit reached")
    both = ran(*[ok(1.0)] * 4, refused, client_limited=True)

    assert judge_level(both, THRESHOLDS) == "blocked"


def test_percentile_rank_is_rounded_up_never_to_the_nearest() -> None:
    # 16 values: p90 is rank 14.4, so the 15th. 5 values: p50 is rank 2.5, so the 3rd.
    sixteen = summarise_level(1, [ok(*range(16, 0, -1))], client_limited=False)
    five = summarise_level(1, [ok(5.0, 4.0, 3.0, 2.0, 1.0)], client_limited=False)

    assert sixteen.reply_p90_s == 15
    assert five.reply_p50_s == 3.0


def test_greeting_p90_is_not_the_slowest_greeting() -> None:
    outcomes = [ok(1.0, greeting=float(s)) for s in range(1, 11)]

    assert summarise_level(10, outcomes, client_limited=False).greeting_p90_s == 9.0


def test_a_greeting_delay_of_zero_is_a_measurement() -> None:
    summary = summarise_level(1, [ok(1.0, greeting=0.0)], client_limited=False)

    assert (summary.greeting_p50_s, summary.greeting_p90_s) == (0.0, 0.0)


def test_a_failure_without_an_error_is_still_listed() -> None:
    summary = summarise_level(1, [CallOutcome("failed")], client_limited=False)

    assert summary.failed == 1
    assert summary.errors == {"no error recorded": 1}


def test_random_starts_really_spread_over_the_whole_second() -> None:
    offsets = start_offsets(40, "random", seed=7)

    assert offsets[0] < 0.1
    assert offsets[-1] > 0.9
