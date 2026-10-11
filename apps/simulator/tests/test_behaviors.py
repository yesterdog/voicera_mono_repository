import pytest

from apps.simulator.behaviors import BargeInPolicy, FollowUpPolicy, ReAskPolicy


# ---------------- barge-in ----------------
def test_after_ms_fires_at_threshold_only_while_bot_speaks():
    p = BargeInPolicy({"type": "after_ms", "ms": 800})
    assert not p.should_fire(True, 799.9)
    assert p.should_fire(True, 800)
    assert not p.should_fire(False, 5000)  # bot silent: never fire


def test_max_per_call_enforced():
    p = BargeInPolicy({"type": "after_ms", "ms": 100}, max_per_call=1)
    assert p.should_fire(True, 200)
    p.mark_fired()
    assert not p.should_fire(True, 200)
    p2 = BargeInPolicy({"type": "after_ms", "ms": 100}, max_per_call=2)
    p2.mark_fired()
    assert p2.should_fire(True, 200)
    p2.mark_fired()
    assert not p2.should_fire(True, 200)


@pytest.mark.parametrize("bot_text,expected", [
    ("आपकी EMI की तारीख 15 अक्टूबर है", True),
    ("आपकी  emi  की", True),          # case + whitespace insensitive
    ("आपका बैलेंस", False),
    ("", False),
])
def test_at_phrase(bot_text, expected):
    p = BargeInPolicy({"type": "at_phrase", "phrase": "EMI की"})
    assert p.should_fire(True, 10, bot_text) is expected


def test_at_phrase_marathi():
    p = BargeInPolicy({"type": "at_phrase", "phrase": "मोबाईल नंबर"})
    assert p.should_fire(True, 10, "कृपया तुमचा मोबाईल नंबर सांगा")


def test_random_is_deterministic_per_seed_and_in_bounds():
    def thresholds(seed):
        p = BargeInPolicy({"type": "random", "min_ms": 300, "max_ms": 1500}, seed=seed, max_per_call=99)
        out = []
        for _ in range(20):
            p.new_bot_turn()
            out.append(p.current_threshold_ms)
        return out
    a, b, c = thresholds(42), thresholds(42), thresholds(43)
    assert a == b and a != c
    assert all(300 <= t <= 1500 for t in a)
    assert len(set(a)) > 1


def test_random_fires_at_drawn_threshold():
    p = BargeInPolicy({"type": "random", "min_ms": 500, "max_ms": 500}, seed=1)
    p.new_bot_turn()
    assert not p.should_fire(True, 499) and p.should_fire(True, 500)


@pytest.mark.parametrize("bad", [
    {}, {"type": "nope"}, {"type": "after_ms"}, {"type": "after_ms", "ms": -1},
    {"type": "at_phrase", "phrase": ""}, {"type": "random", "min_ms": 900, "max_ms": 100},
])
def test_bad_trigger_rejected(bad):
    with pytest.raises(ValueError):
        BargeInPolicy(bad)


def test_content_kind_validated():
    BargeInPolicy({"type": "after_ms", "ms": 1}, content="backchannel")
    with pytest.raises(ValueError):
        BargeInPolicy({"type": "after_ms", "ms": 1}, content="shout")


# ---------------- re-ask ----------------
PH = ["फिर से बताइए", "मैं समझा नहीं", "सीधा जवाब दीजिए"]


def test_valid_answer_proceeds_and_resets_counter():
    p = ReAskPolicy(max_retries=2, phrasings=PH)
    assert p.decide(False).kind == "reask"
    assert p.retries == 1
    assert p.decide(True).kind == "proceed"
    assert p.retries == 0


def test_reasks_use_distinct_phrasings_then_fail():
    p = ReAskPolicy(max_retries=2, phrasings=PH)
    a, b, c = p.decide(False), p.decide(False), p.decide(False)
    assert (a.kind, b.kind, c.kind) == ("reask", "reask", "fail")
    assert a.text != b.text and {a.text, b.text} <= set(PH)
    assert c.text is None


def test_fail_is_sticky_until_valid():
    p = ReAskPolicy(max_retries=1, phrasings=PH)
    p.decide(False)
    assert p.decide(False).kind == "fail"
    assert p.decide(False).kind == "fail"


def test_zero_retries_fails_immediately():
    assert ReAskPolicy(max_retries=0, phrasings=[]).decide(False).kind == "fail"


def test_not_enough_phrasings_rejected():
    with pytest.raises(ValueError):
        ReAskPolicy(max_retries=3, phrasings=PH[:2])


def test_total_reasks_tracked_across_turns():
    p = ReAskPolicy(max_retries=2, phrasings=PH)
    p.decide(False); p.decide(True); p.decide(False)
    assert p.total_reasks == 2


# ---------------- follow-up ----------------
def test_followup_only_after_valid_answer_in_order():
    f = FollowUpPolicy(["और पिछले महीने?", "यानी बढ़ा?"])
    assert f.next_after(False) is None
    assert f.next_after(True) == "और पिछले महीने?"
    assert f.next_after(True) == "यानी बढ़ा?"
    assert f.next_after(True) is None


def test_followup_empty():
    assert FollowUpPolicy([]).next_after(True) is None
